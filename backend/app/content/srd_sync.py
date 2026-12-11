"""Open5e SRD sync → ``content.db`` (plan §7, REVIEW §5).

Network facts (verified live against the API before this module was written):

* Base ``https://api.open5e.com/v2/`` — the v1 API is gone (404).
* The SRD 5.1 OGL document's key in v2 is ``srd-2014`` (v1's ``wotc-srd``
  key does not exist in v2 — a ``document__key__in=wotc-srd`` filter silently
  matches nothing). Endpoints: ``creatures/`` (325), ``spells/`` (319),
  ``magicitems/`` (499) under that filter; note ``magicitems`` only honours
  the ``__in`` filter form, so it is used uniformly for all three.
* Pagination is DRF-style: follow the absolute ``next`` URL until ``null``.

Design constraints honoured here:

* **Network at sync time only** — nothing in this module runs during play;
  the populated ``content.db`` is the offline artifact (REVIEW §5).
* **Reproducible/idempotent** — upserts key on the record ``key`` (slug);
  re-running converges to the same rows (changes upstream are applied).
* **Resumable** — each endpoint commits per page, so an interrupted sync
  loses at most the in-flight page; a re-run fills the gaps.
* **Respectful** — configurable inter-page rate-limit sleep (default 0.5 s),
  retry with exponential backoff on 429/5xx/timeouts, hard page cap.

Tests inject ``httpx.MockTransport`` + a sleeping fake — no live calls.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import aiosqlite
import httpx

logger = logging.getLogger(__name__)

OPEN5E_BASE = "https://api.open5e.com/v2/"
#: SRD 5.1 (OGL) document key in the v2 API (v1's "wotc-srd" is gone).
SRD_DOCUMENT_KEY = "srd-2014"
USER_AGENT = "ai-dnd-dm/0.1 content-sync (local; plan sec. 7)"

#: Statuses worth retrying (everything else fails fast).
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})

SleepFunc = Callable[[float], Awaitable[None]]


class Open5eSyncError(RuntimeError):
    """A non-retryable (or exhausted) Open5e fetch failure."""


@dataclass
class SyncOptions:
    rate_limit_seconds: float = 0.5
    max_retries: int = 4
    backoff_base: float = 1.5
    timeout: float = 30.0
    page_size: int = 100
    max_pages: int = 200
    #: Injectable sleeper (tests record delays instead of sleeping).
    sleep: SleepFunc = field(default=asyncio.sleep)


@dataclass
class SyncReport:
    creatures: int = 0
    spells: int = 0
    items: int = 0


# ---------------------------------------------------------------------------
# HTTP client
# ---------------------------------------------------------------------------


class Open5eClient:
    """Thin paginating client over the Open5e v2 API (injectable transport)."""

    def __init__(
        self,
        http: httpx.AsyncClient | None = None,
        *,
        base_url: str = OPEN5E_BASE,
        options: SyncOptions | None = None,
    ) -> None:
        self._options = options or SyncOptions()
        self._base = base_url
        self._http = http or httpx.AsyncClient(
            timeout=self._options.timeout, headers={"User-Agent": USER_AGENT}
        )
        self._owns_http = http is None

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def _get_json(self, url: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """GET ``url`` with retry+backoff; raises :class:`Open5eSyncError`."""
        attempt = 0
        while True:
            try:
                response = await self._http.get(url, params=params)
                if response.status_code in RETRYABLE_STATUSES:
                    raise httpx.HTTPStatusError(
                        f"server returned {response.status_code}",
                        request=response.request,
                        response=response,
                    )
                response.raise_for_status()
                return response.json()
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                retryable = status is None or status in RETRYABLE_STATUSES
                if not retryable or attempt >= self._options.max_retries:
                    raise Open5eSyncError(f"Open5e request failed: {url} ({exc!r})") from exc
                delay = self._options.backoff_base * (2**attempt)
                logger.warning(
                    "Open5e %s on %s — retry %d/%d in %.1fs",
                    exc.__class__.__name__,
                    url,
                    attempt + 1,
                    self._options.max_retries,
                    delay,
                )
                await self._options.sleep(delay)
                attempt += 1

    async def iter_pages(
        self, endpoint: str, *, params: Mapping[str, Any] | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield each page payload of ``endpoint``, following ``next`` links.

        ``params`` apply to the first request only — ``next`` URLs already
        carry the full query string.
        """
        url: str | None = self._base + endpoint
        query: Mapping[str, Any] | None = params
        pages = 0
        while url:
            if pages:
                await self._options.sleep(self._options.rate_limit_seconds)
            data = await self._get_json(url, params=query)
            query = None
            pages += 1
            yield data
            url = data.get("next")
            if pages >= self._options.max_pages:
                logger.warning("Open5e: page cap (%d) reached on %s — stopping", self._options.max_pages, endpoint)
                break

    async def iter_records(
        self, endpoint: str, *, params: Mapping[str, Any] | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield individual records across all pages of ``endpoint``."""
        async for page in self.iter_pages(endpoint, params=params):
            for record in page.get("results") or []:
                yield record


def srd_params(page_size: int) -> dict[str, Any]:
    """Query params selecting the SRD 5.1 OGL document (all three endpoints)."""
    return {"document__key__in": SRD_DOCUMENT_KEY, "limit": page_size}


# ---------------------------------------------------------------------------
# record → row mappers (pure; unit-tested)
# ---------------------------------------------------------------------------


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default


def _nested_name(value: Any, default: str = "") -> str:
    """v2 nests type/size/school/rarity/category as ``{"name": ..., "key": ...}``."""
    if isinstance(value, Mapping):
        return str(value.get("name") or default)
    if value is None:
        return default
    return str(value)


def map_creature(rec: Mapping[str, Any]) -> dict[str, Any] | None:
    """Open5e v2 creature record → ``srd_creatures`` row (None if keyless)."""
    slug = str(rec.get("key") or rec.get("slug") or "")
    if not slug:
        return None
    document = rec.get("document") or {}
    environments = rec.get("environments") or []
    env_tags = [
        str(e.get("name"))
        for e in environments
        if isinstance(e, Mapping) and e.get("name")
    ] or [str(e) for e in environments if isinstance(e, str)]
    stats = {
        key: rec[key]
        for key in (
            "ability_scores",
            "modifiers",
            "saving_throws",
            "saving_throws_all",
            "hit_dice",
            "alignment",
            "experience_points",
            "languages",
            "skill_bonuses",
            "traits",
            "armor_detail",
        )
        if rec.get(key) is not None
    }
    return {
        "slug": slug,
        "name": str(rec.get("name") or slug),
        "source_doc": str(document.get("key") or document.get("name") or ""),
        "creature_type": _nested_name(rec.get("type"), "unknown") or "unknown",
        "size": _nested_name(rec.get("size"), "medium") or "medium",
        "cr": float(rec.get("challenge_rating") or 0.0),
        "ac": _as_int(rec.get("armor_class")),
        "hp": _as_int(rec.get("hit_points")),
        "speed_json": json.dumps(rec.get("speed") or rec.get("speed_all") or {}, ensure_ascii=False),
        "stats_json": json.dumps(stats, ensure_ascii=False),
        "actions_json": json.dumps(rec.get("actions") or [], ensure_ascii=False),
        "environment_tags_json": json.dumps(env_tags, ensure_ascii=False),
    }


def map_spell(rec: Mapping[str, Any]) -> dict[str, Any] | None:
    """Open5e v2 spell record → ``srd_spells`` row (None if keyless)."""
    slug = str(rec.get("key") or rec.get("slug") or "")
    if not slug:
        return None
    classes = rec.get("classes") or []
    class_names = [
        str(c.get("name")) for c in classes if isinstance(c, Mapping) and c.get("name")
    ] or [str(c) for c in classes if isinstance(c, str)]
    description = str(rec.get("desc") or "")
    higher_level = str(rec.get("higher_level") or "").strip()
    if higher_level:
        description = f"{description}\n\nAt higher levels: {higher_level}" if description else higher_level
    return {
        "slug": slug,
        "name": str(rec.get("name") or slug),
        "level": _as_int(rec.get("level")),
        "school": _nested_name(rec.get("school")),
        "casting_time": str(rec.get("casting_time") or ""),
        "range_text": str(rec.get("range_text") or ""),
        "duration": str(rec.get("duration") or ""),
        "classes_json": json.dumps(class_names, ensure_ascii=False),
        "description": description,
    }


def map_magic_item(rec: Mapping[str, Any]) -> dict[str, Any] | None:
    """Open5e v2 magic-item record → ``srd_items`` row (None if keyless)."""
    slug = str(rec.get("key") or rec.get("slug") or "")
    if not slug:
        return None
    properties = {
        key: rec[key]
        for key in (
            "armor",
            "weapon",
            "requires_attunement",
            "attunement_detail",
            "cost",
            "weight",
            "weight_unit",
            "size",
        )
        if rec.get(key) is not None
    }
    return {
        "slug": slug,
        "name": str(rec.get("name") or slug),
        "category": _nested_name(rec.get("category")),
        "rarity": _nested_name(rec.get("rarity"), "common") or "common",
        "properties_json": json.dumps(properties, ensure_ascii=False),
        "description": str(rec.get("desc") or ""),
    }


# ---------------------------------------------------------------------------
# persistence
# ---------------------------------------------------------------------------


def _upsert_sql(table: str, columns: Sequence[str]) -> str:
    cols = ", ".join(columns)
    placeholders = ", ".join("?" for _ in columns)
    updates = ", ".join(f"{c}=excluded.{c}" for c in columns if c != "slug")
    return (
        f"INSERT INTO {table} ({cols}) VALUES ({placeholders}) "
        f"ON CONFLICT(slug) DO UPDATE SET {updates}"
    )


async def upsert_rows(
    conn: aiosqlite.Connection, table: str, columns: Sequence[str], rows: Sequence[Mapping[str, Any]]
) -> int:
    """Upsert mapped rows (one transaction). Returns the row count."""
    if not rows:
        return 0
    sql = _upsert_sql(table, columns)
    payload = [tuple(row.get(c) for c in columns) for row in rows]
    await conn.execute("BEGIN")
    try:
        await conn.executemany(sql, payload)
        await conn.execute("COMMIT")
    except Exception:
        await conn.execute("ROLLBACK")
        raise
    return len(rows)


_CREATURE_COLUMNS = (
    "slug",
    "name",
    "source_doc",
    "creature_type",
    "size",
    "cr",
    "ac",
    "hp",
    "speed_json",
    "stats_json",
    "actions_json",
    "environment_tags_json",
)
_SPELL_COLUMNS = (
    "slug",
    "name",
    "level",
    "school",
    "casting_time",
    "range_text",
    "duration",
    "classes_json",
    "description",
)
_ITEM_COLUMNS = ("slug", "name", "category", "rarity", "properties_json", "description")


async def _sync_endpoint(
    conn: aiosqlite.Connection,
    client: Open5eClient,
    endpoint: str,
    mapper: Callable[[Mapping[str, Any]], dict[str, Any] | None],
    table: str,
    columns: Sequence[str],
) -> int:
    """Stream one endpoint page-by-page, mapping + upserting as we go."""
    total = 0
    skipped = 0
    async for page in client.iter_pages(endpoint, params=srd_params(client._options.page_size)):
        rows: list[dict[str, Any]] = []
        for record in page.get("results") or []:
            mapped = mapper(record)
            if mapped is None:
                skipped += 1
                continue
            rows.append(mapped)
        total += await upsert_rows(conn, table, columns, rows)
    if skipped:
        logger.warning("Open5e %s: skipped %d keyless records", endpoint, skipped)
    return total


async def sync_srd(
    conn: aiosqlite.Connection,
    *,
    client: Open5eClient | None = None,
    options: SyncOptions | None = None,
) -> SyncReport:
    """Sync creatures + spells + magic items from Open5e into ``content.db``.

    Idempotent (upsert by slug) and resumable (per-page commits). Raises
    :class:`Open5eSyncError` if a non-retryable failure exhausts retries.
    """
    options = options or SyncOptions()
    owns_client = client is None
    if client is None:
        client = Open5eClient(options=options)
    try:
        creatures = await _sync_endpoint(conn, client, "creatures/", map_creature, "srd_creatures", _CREATURE_COLUMNS)
        spells = await _sync_endpoint(conn, client, "spells/", map_spell, "srd_spells", _SPELL_COLUMNS)
        items = await _sync_endpoint(conn, client, "magicitems/", map_magic_item, "srd_items", _ITEM_COLUMNS)
    finally:
        if owns_client:
            await client.aclose()
    report = SyncReport(creatures=creatures, spells=spells, items=items)
    logger.info(
        "SRD sync complete: %d creatures, %d spells, %d items",
        report.creatures,
        report.spells,
        report.items,
    )
    return report
