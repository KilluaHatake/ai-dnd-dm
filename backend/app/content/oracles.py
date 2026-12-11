"""Datasworn oracle tables: loader, DB store, and weighted roller (plan §7).

Source data: the compiled Datasworn JSON collections from ``rsek/datasworn``
(``ironsworn-classic`` + ``delve``), fetched by ``scripts/sync_content_packs.py``
into ``content_packs/oracles/datasworn/`` and loaded into ``oracle_tables``.

**Graceful degradation is a hard requirement** (task V3 §3): if the network
fetch fails, :func:`fetch_datasworn_packs` logs a warning and returns an
empty report — it never raises into the caller, and the test gate does not
depend on the fetch (the committed sample collection under
``content_packs/testdata/datasworn/`` covers the loader/roller paths offline).

The roller is **seed-injectable**: ``OracleRoller(tables, seed=N)`` (or an
explicit ``rng=``) makes rolls deterministic for tests and replays. Rolls are
weighted by each row's ``min..max`` range width, so 1d100 tables with mixed
range sizes roll correctly.
"""

from __future__ import annotations

import json
import logging
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import aiosqlite
import httpx

logger = logging.getLogger(__name__)

#: Upstream compiled collections (raw.githubusercontent, ``main`` branch).
DATASWORN_RAW_BASE = "https://raw.githubusercontent.com/rsek/datasworn/main/"
DATASWORN_PACK_PATHS: dict[str, str] = {
    "classic": "datasworn/classic/classic.json",
    "delve": "datasworn/delve/delve.json",
}

_USER_AGENT = "ai-dnd-dm/0.1 content-sync (local; plan sec. 7)"


class OracleRollError(Exception):
    """Raised for unknown tables / tables with nothing to roll."""


@dataclass(frozen=True)
class OracleEntry:
    """One rollable row: a label covering dice range ``min_roll..max_roll``."""

    label: str
    weight: int
    min_roll: int = 1
    max_roll: int = 1


@dataclass(frozen=True)
class OracleTable:
    id: str
    category: str
    name: str
    entries: tuple[OracleEntry, ...]

    @property
    def total_weight(self) -> int:
        return sum(e.weight for e in self.entries if e.weight > 0)


@dataclass(frozen=True)
class FetchReport:
    fetched: tuple[str, ...]
    warnings: tuple[str, ...]


# ---------------------------------------------------------------------------
# parsing / loading
# ---------------------------------------------------------------------------


def parse_datasworn_collection(doc: Mapping[str, Any]) -> list[OracleTable]:
    """Extract rollable oracle tables from one compiled Datasworn collection.

    Shape (rsek/datasworn compiled JSON):
    ``oracles → <group> → contents → <table> → rows[{min, max, text}]``.
    Groups may also bundle ``collections`` (``oracle_collection`` objects with
    their own ``contents`` — e.g. classic's Ask-the-Oracle columns and the
    name generators); those are walked too, sharing the group's category.
    Tables with no usable rows are dropped (nothing to roll); ``category``
    comes from the group's display name.
    """
    tables: list[OracleTable] = []
    oracles_root = doc.get("oracles") or {}
    if not isinstance(oracles_root, Mapping):
        return tables

    def extract(contents: Any, category: str, id_prefix: str) -> None:
        if not isinstance(contents, Mapping):
            return
        for table_key, rollable in contents.items():
            if not isinstance(rollable, Mapping):
                continue
            if rollable.get("type") not in (None, "oracle_rollable"):
                continue
            entries: list[OracleEntry] = []
            for row in rollable.get("rows") or []:
                if not isinstance(row, Mapping):
                    continue
                text = str(row.get("text") or "").strip()
                if not text:
                    continue
                try:
                    lo = int(row.get("min", 1))
                    hi = int(row.get("max", lo))
                except (TypeError, ValueError):
                    lo, hi = 1, 1
                if hi < lo:
                    hi = lo
                entries.append(
                    OracleEntry(label=text, weight=hi - lo + 1, min_roll=lo, max_roll=hi)
                )
            if not entries:
                logger.debug("Datasworn: skipping empty oracle table %r", table_key)
                continue
            tables.append(
                OracleTable(
                    id=str(rollable.get("_id") or f"{id_prefix}/{table_key}"),
                    category=category,
                    name=str(rollable.get("name") or table_key),
                    entries=tuple(entries),
                )
            )

    for group_key, group in oracles_root.items():
        if not isinstance(group, Mapping):
            continue
        category = str(group.get("name") or group_key)
        extract(group.get("contents"), category, group_key)
        # Nested collections (oracle_collection objects) carry their own contents.
        collections = group.get("collections")
        if isinstance(collections, Mapping):
            for collection in collections.values():
                if isinstance(collection, Mapping):
                    extract(collection.get("contents"), category, group_key)
    return tables


def load_oracle_tables_from_dir(directory: str | Path) -> list[OracleTable]:
    """Parse every ``*.json`` collection under ``directory`` (sorted, stable)."""
    directory = Path(directory)
    tables: list[OracleTable] = []
    for path in sorted(directory.glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("Datasworn: unreadable collection %s (%s) — skipped", path.name, exc)
            continue
        tables.extend(parse_datasworn_collection(doc))
    return tables


# ---------------------------------------------------------------------------
# persistence (oracle_tables)
# ---------------------------------------------------------------------------


def _entry_to_dict(entry: OracleEntry) -> dict[str, Any]:
    return {"label": entry.label, "weight": entry.weight, "min": entry.min_roll, "max": entry.max_roll}


def _entry_from_dict(data: Mapping[str, Any]) -> OracleEntry:
    return OracleEntry(
        label=str(data.get("label", "")),
        weight=int(data.get("weight", 1)),
        min_roll=int(data.get("min", 1)),
        max_roll=int(data.get("max", data.get("min", 1))),
    )


async def store_oracle_tables(conn: aiosqlite.Connection, tables: Iterable[OracleTable]) -> int:
    """Upsert tables into ``oracle_tables`` (idempotent by ``id``)."""
    rows = [
        (
            table.id,
            table.category,
            table.name,
            json.dumps([_entry_to_dict(e) for e in table.entries], ensure_ascii=False),
        )
        for table in tables
    ]
    if not rows:
        return 0
    await conn.execute("BEGIN")
    try:
        await conn.executemany(
            "INSERT OR REPLACE INTO oracle_tables (id, category, name, entries_json) "
            "VALUES (?, ?, ?, ?)",
            rows,
        )
        await conn.execute("COMMIT")
    except Exception:
        await conn.execute("ROLLBACK")
        raise
    logger.info("Stored %d oracle tables", len(rows))
    return len(rows)


async def load_roller(
    conn: aiosqlite.Connection,
    *,
    seed: int | None = None,
    rng: random.Random | None = None,
) -> "OracleRoller":
    """Build an :class:`OracleRoller` from every table in ``oracle_tables``."""
    cur = await conn.execute(
        "SELECT id, category, name, entries_json FROM oracle_tables ORDER BY id"
    )
    rows = await cur.fetchall()
    tables = [
        OracleTable(
            id=row["id"],
            category=row["category"],
            name=row["name"],
            entries=tuple(_entry_from_dict(d) for d in json.loads(row["entries_json"])),
        )
        for row in rows
    ]
    return OracleRoller(tables, seed=seed, rng=rng)


# ---------------------------------------------------------------------------
# rolling
# ---------------------------------------------------------------------------


def roll_table(table: OracleTable, *, rng: random.Random | None = None) -> OracleEntry:
    """Weighted pick over ``table`` (weight = row range width). Pure given rng."""
    rand = rng.random if rng is not None else random.random
    positive = [e for e in table.entries if e.weight > 0]
    if not positive:
        raise OracleRollError(f"oracle table {table.id!r} has no rollable entries")
    total = sum(e.weight for e in positive)
    tick = rand() * total
    acc = 0
    for entry in positive:
        acc += entry.weight
        if tick < acc:
            return entry
    return positive[-1]  # float-rounding safety net


class OracleRoller:
    """Seed-injectable weighted roller over a set of :class:`OracleTable`.

    ``OracleRoller(tables, seed=N)`` is deterministic (tests/replays);
    ``OracleRoller(tables, rng=my_random)`` honors an explicit source.
    """

    def __init__(
        self,
        tables: Iterable[OracleTable] | Mapping[str, OracleTable],
        *,
        seed: int | None = None,
        rng: random.Random | None = None,
    ) -> None:
        if isinstance(tables, Mapping):
            self._tables: dict[str, OracleTable] = dict(tables)
        else:
            self._tables = {t.id: t for t in tables}
        self._rng = rng if rng is not None else random.Random(seed)

    @property
    def table_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._tables))

    def roll(self, table_id: str) -> OracleEntry:
        table = self._tables.get(table_id)
        if table is None:
            raise OracleRollError(f"unknown oracle table {table_id!r}")
        return roll_table(table, rng=self._rng)

    def roll_in_category(self, category: str) -> tuple[OracleTable, OracleEntry]:
        """Pick a random table in ``category``, then roll it (Session-Zero seeds)."""
        candidates = [t for t in self._tables.values() if t.category == category]
        if not candidates:
            raise OracleRollError(f"no oracle tables in category {category!r}")
        table = candidates[self._rng.randrange(len(candidates))]
        return table, roll_table(table, rng=self._rng)


# ---------------------------------------------------------------------------
# fetching (network at sync time only; graceful on failure)
# ---------------------------------------------------------------------------


async def fetch_datasworn_packs(
    dest_dir: str | Path,
    *,
    client: httpx.AsyncClient | None = None,
    packs: Sequence[str] = tuple(DATASWORN_PACK_PATHS),
    timeout: float = 60.0,
) -> FetchReport:
    """Download compiled Datasworn collections into ``dest_dir``.

    Graceful by contract: any network/HTTP/JSON failure is logged and
    collected into ``FetchReport.warnings`` — the caller (and the test
    gate) must not depend on this succeeding. Written files use sorted keys
    + fixed indent so re-fetches are byte-reproducible (REVIEW §5).
    """
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    own_client = client is None
    if own_client:
        client = httpx.AsyncClient(timeout=timeout, headers={"User-Agent": _USER_AGENT})

    fetched: list[str] = []
    warnings: list[str] = []
    try:
        for name in packs:
            rel = DATASWORN_PACK_PATHS.get(name)
            if rel is None:
                msg = f"Datasworn: unknown pack {name!r} — skipped"
                logger.warning(msg)
                warnings.append(msg)
                continue
            url = DATASWORN_RAW_BASE + rel
            try:
                response = await client.get(url)
                response.raise_for_status()
                data = response.json()
                out_path = dest / f"{name}.json"
                out_path.write_text(
                    json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True),
                    encoding="utf-8",
                )
                fetched.append(name)
                logger.info("Datasworn: fetched %s -> %s", name, out_path)
            except (httpx.HTTPError, ValueError) as exc:
                msg = (
                    f"Datasworn oracle pack {name!r} unavailable "
                    f"({exc.__class__.__name__}) — oracle tables left as-is "
                    "(graceful degradation; plan §7)"
                )
                logger.warning(msg)
                warnings.append(msg)
    finally:
        if own_client:
            await client.aclose()
    return FetchReport(fetched=tuple(fetched), warnings=tuple(warnings))
