"""Offline SRD queries + local-corpus fallback (plan §7, REVIEW Q2=c).

All queries run against the synced ``content.db`` (no network — the sync is
the only networked step, at sync time only). When the database has no hit,
callers may pass ``corpus_root=`` to fall back to the local ``dnd5e-srd``
corpus (``~/.agents/skills/dnd5e-srd/references``, CC-BY-4.0): minimal
stat-block info is parsed straight from the markdown (creature AC/HP/CR/
abilities, spell level/school/casting time, item category/rarity).

Name matching is "fuzzy-ish": exact (case-insensitive) → prefix → substring
→ ``difflib`` ratio (cutoff 0.6). Results carry ``source`` ("db" |
"corpus") so callers can weigh trust.
"""

from __future__ import annotations

import difflib
import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Sequence

import aiosqlite

logger = logging.getLogger(__name__)

#: Default local corpus root (overridable via ``DND5E_SRD_CORPUS``).
DEFAULT_CORPUS_ROOT = Path.home() / ".agents" / "skills" / "dnd5e-srd" / "references"

#: Fuzzy-match ratio cutoff (0..1) below which a name is "not found".
FUZZY_CUTOFF = 0.6

_CREATURE_DIRS = ("10_Monsters/Monsters_Each",)
_SPELL_DIRS = ("07_Spells/Spells_Each",)
_ITEM_DIRS = ("09_Magic_Items/Magic_Items_Each",)


def corpus_root() -> Path:
    """Resolve the local SRD corpus root (env ``DND5E_SRD_CORPUS`` wins)."""
    configured = os.environ.get("DND5E_SRD_CORPUS")
    return Path(configured) if configured else DEFAULT_CORPUS_ROOT


# ---------------------------------------------------------------------------
# name matching (fuzzy-ish)
# ---------------------------------------------------------------------------


def _match_score(query: str, name: str) -> int:
    q, n = query.strip().lower(), name.strip().lower()
    if not q or not n:
        return 0
    if n == q:
        return 100
    if n.startswith(q):
        return 80
    if q in n:
        return 60
    ratio = difflib.SequenceMatcher(None, q, n).ratio()
    return int(ratio * 50) if ratio >= FUZZY_CUTOFF else 0


def rank_by_name(query: str, names: Sequence[str]) -> list[int]:
    """Indices of ``names`` matching ``query``, best match first."""
    scored = [(score, i) for i, name in enumerate(names) if (score := _match_score(query, name))]
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [i for _, i in scored]


# ---------------------------------------------------------------------------
# markdown stat-block parsers (local-corpus fallback, Q2=c)
# ---------------------------------------------------------------------------

_CR_FRACTIONS = {"1/8": 0.125, "1/4": 0.25, "1/2": 0.5}


def _parse_cr(text: str) -> float:
    """'21', '1/4', '1/2 (100 XP)' → float; unparseable → 0.0."""
    match = re.search(r"\*\*Challenge\*\*\s*([0-9]+(?:/[0-9]+)?|\d+(?:\.\d+)?)", text, re.IGNORECASE)
    if not match:
        return 0.0
    token = match.group(1)
    if token in _CR_FRACTIONS:
        return _CR_FRACTIONS[token]
    try:
        return float(token)
    except ValueError:
        return 0.0


def parse_creature_md(text: str) -> dict[str, Any] | None:
    """Parse a minimal creature stat block from corpus markdown.

    Extracts name, size, type, AC, HP, CR and the six ability scores.
    Returns None when the text has no usable ``## Name`` heading.
    """
    heading = re.search(r"^#{2,3}\s+(.+?)\s*$", text, re.MULTILINE)
    if not heading:
        return None
    name = heading.group(1).strip()

    size = creature_type = ""
    type_line = re.search(r"^\*([A-Z][a-z]+)\s+([a-z][^\n*]+?)\s*(?:\(|,|$)", text, re.MULTILINE)
    if type_line:
        size = type_line.group(1)
        creature_type = type_line.group(2).split(",")[0].strip()

    ac_match = re.search(r"\*\*Armor Class\*\*\s*(\d+)", text)
    hp_match = re.search(r"\*\*Hit Points\*\*\s*(\d+)", text)

    ability_scores: dict[str, int] = {}
    abilities = ("strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma")
    for row in re.finditer(r"^\|\s*(\d+)\s*\([+-]\d+\)\s*\|(?:\s*(\d+)\s*\([+-]\d+\)\s*\|){5}\s*$", text, re.MULTILINE):
        numbers = re.findall(r"(\d+)\s*\([+-]\d+\)", row.group(0))
        if len(numbers) == 6:
            ability_scores = dict(zip(abilities, (int(n) for n in numbers)))
        break

    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return {
        "slug": f"corpus_{slug}",
        "name": name,
        "source": "corpus",
        "source_doc": "dnd5e-srd-corpus",
        "creature_type": creature_type or "unknown",
        "size": size or "Medium",
        "cr": _parse_cr(text),
        "ac": int(ac_match.group(1)) if ac_match else 0,
        "hp": int(hp_match.group(1)) if hp_match else 0,
        "ability_scores": ability_scores,
        "speed_json": "{}",
        "stats_json": "{}",
        "actions_json": "[]",
        "environment_tags_json": "[]",
    }


_LEVEL_SCHOOL_RE = re.compile(r"^\*(\d)(?:st|nd|rd|th)-level\s+([a-z]+)\*", re.MULTILINE | re.IGNORECASE)


def parse_spell_md(text: str) -> dict[str, Any] | None:
    """Parse a minimal spell entry from corpus markdown (level/school/etc.)."""
    heading = re.search(r"^#{2,3}\s+(.+?)\s*$", text, re.MULTILINE)
    if not heading:
        return None
    name = heading.group(1).strip()

    level, school = 0, ""
    level_school = _LEVEL_SCHOOL_RE.search(text)
    if level_school:
        level = int(level_school.group(1))
        school = level_school.group(2).lower()

    def field(pattern: str) -> str:
        match = re.search(pattern, text, re.IGNORECASE)
        return match.group(1).strip() if match else ""

    casting_time = field(r"\*\*Casting Time:?\*\*\s*([^\n]+)")
    range_text = field(r"\*\*Range:?\*\*\s*([^\n]+)")
    duration = field(r"\*\*Duration:?\*\*\s*([^\n]+)")

    # description: first non-field paragraph after the header block
    body_parts: list[str] = []
    for paragraph in re.split(r"\n\s*\n", text):
        stripped = paragraph.strip()
        if not stripped or stripped.startswith(("*", "#", "|", "**Casting", "**Range", "**Components", "**Duration")):
            continue
        body_parts.append(stripped)
        if body_parts:
            break
    description = body_parts[0] if body_parts else ""

    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return {
        "slug": f"corpus_{slug}",
        "name": name,
        "source": "corpus",
        "level": level,
        "school": school,
        "casting_time": casting_time,
        "range_text": range_text,
        "duration": duration,
        "classes_json": "[]",
        "description": description,
    }


def parse_item_md(text: str) -> dict[str, Any] | None:
    """Parse a minimal magic-item entry from corpus markdown."""
    heading = re.search(r"^#{2,3}\s+(.+?)\s*$", text, re.MULTILINE)
    if not heading:
        return None
    name = heading.group(1).strip()

    category, rarity, attunement = "", "common", False
    # first single-asterisk line, e.g. "*Wondrous item, uncommon (requires attunement)*"
    rarity_line = re.search(r"^\*(?!\*)(.+?)\**[^\S\n]*$", text, re.MULTILINE)
    if rarity_line:
        line = rarity_line.group(1)
        rarity_match = re.search(
            r"\b(common|uncommon|rare|very rare|legendary|artifact)\b", line, re.IGNORECASE
        )
        if rarity_match:
            rarity = rarity_match.group(1).lower()
        attunement = "requires attunement" in line.lower()
        category = re.split(r",|\(", line)[0].strip()

    body_parts = [
        p.strip()
        for p in re.split(r"\n\s*\n", text)
        if p.strip() and not p.strip().startswith(("*", "#"))
    ]
    description = body_parts[0] if body_parts else ""

    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return {
        "slug": f"corpus_{slug}",
        "name": name,
        "source": "corpus",
        "category": category or "Wondrous item",
        "rarity": rarity,
        "requires_attunement": attunement,
        "properties_json": "{}",
        "description": description,
    }


def _scan_corpus_dir(root: Path, relative: str, parser) -> list[dict[str, Any]]:
    directory = root / relative
    if not directory.is_dir():
        return []
    parsed: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.md")):
        try:
            result = parser(path.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:
            logger.warning("Corpus: unreadable %s (%s)", path, exc)
            continue
        if result:
            parsed.append(result)
    return parsed


def scan_corpus_creatures(root: str | Path | None = None) -> list[dict[str, Any]]:
    root = Path(root) if root else corpus_root()
    creatures: list[dict[str, Any]] = []
    for relative in _CREATURE_DIRS:
        creatures.extend(_scan_corpus_dir(root, relative, parse_creature_md))
    return creatures


def scan_corpus_spells(root: str | Path | None = None) -> list[dict[str, Any]]:
    root = Path(root) if root else corpus_root()
    spells: list[dict[str, Any]] = []
    for relative in _SPELL_DIRS:
        spells.extend(_scan_corpus_dir(root, relative, parse_spell_md))
    return spells


def scan_corpus_items(root: str | Path | None = None) -> list[dict[str, Any]]:
    root = Path(root) if root else corpus_root()
    items: list[dict[str, Any]] = []
    for relative in _ITEM_DIRS:
        items.extend(_scan_corpus_dir(root, relative, parse_item_md))
    return items


# ---------------------------------------------------------------------------
# DB row helpers
# ---------------------------------------------------------------------------


def _parse_json_fields(row: Any, fields: Sequence[str]) -> dict[str, Any]:
    data = dict(row)
    for field in fields:
        raw = data.get(field)
        if isinstance(raw, str):
            try:
                data[field] = json.loads(raw)
            except ValueError:
                pass
    data.setdefault("source", "db")
    return data


def _creature_row(row: Any) -> dict[str, Any]:
    return _parse_json_fields(row, ("speed_json", "stats_json", "actions_json", "environment_tags_json"))


def _spell_row(row: Any) -> dict[str, Any]:
    return _parse_json_fields(row, ("classes_json",))


def _item_row(row: Any) -> dict[str, Any]:
    return _parse_json_fields(row, ("properties_json",))


_CREATURE_SELECT = (
    "SELECT slug, name, source_doc, creature_type, size, cr, ac, hp, "
    "speed_json, stats_json, actions_json, environment_tags_json FROM srd_creatures"
)
_SPELL_SELECT = "SELECT slug, name, level, school, casting_time, range_text, duration, classes_json, description FROM srd_spells"
_ITEM_SELECT = "SELECT slug, name, category, rarity, properties_json, description FROM srd_items"


# ---------------------------------------------------------------------------
# creature queries
# ---------------------------------------------------------------------------


async def creatures_by_cr(
    conn: aiosqlite.Connection, min_cr: float, max_cr: float, *, limit: int = 20
) -> list[dict[str, Any]]:
    """Creatures with ``min_cr <= cr <= max_cr`` (CR-balanced encounter prep)."""
    cur = await conn.execute(
        f"{_CREATURE_SELECT} WHERE cr BETWEEN ? AND ? ORDER BY cr, name LIMIT ?",
        (min_cr, max_cr, limit),
    )
    return [_creature_row(row) for row in await cur.fetchall()]


async def creatures_by_type(
    conn: aiosqlite.Connection, type_or_tag: str, *, limit: int = 20
) -> list[dict[str, Any]]:
    """Creatures whose type matches, or whose environment tags contain the term."""
    needle = f"%{type_or_tag.lower()}%"
    cur = await conn.execute(
        f"{_CREATURE_SELECT} "
        "WHERE LOWER(creature_type) LIKE ? OR LOWER(environment_tags_json) LIKE ? "
        "ORDER BY cr, name LIMIT ?",
        (needle, needle, limit),
    )
    return [_creature_row(row) for row in await cur.fetchall()]


async def find_creature(
    conn: aiosqlite.Connection,
    name: str,
    *,
    limit: int = 5,
    corpus_root: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Find creatures by (fuzzy) name in the DB; optionally fall back to corpus."""
    cur = await conn.execute(_CREATURE_SELECT)
    rows = [_creature_row(row) for row in await cur.fetchall()]
    order = rank_by_name(name, [row["name"] for row in rows])
    if order:
        return [rows[i] for i in order[:limit]]
    if corpus_root is not None:
        corpus = scan_corpus_creatures(corpus_root)
        order = rank_by_name(name, [entry["name"] for entry in corpus])
        if order:
            return [corpus[i] for i in order[:limit]]
    return []


# ---------------------------------------------------------------------------
# spell queries
# ---------------------------------------------------------------------------


async def spells_by_level(
    conn: aiosqlite.Connection, level: int, *, limit: int = 50
) -> list[dict[str, Any]]:
    cur = await conn.execute(
        f"{_SPELL_SELECT} WHERE level = ? ORDER BY name LIMIT ?", (level, limit)
    )
    return [_spell_row(row) for row in await cur.fetchall()]


async def spells_by_school(
    conn: aiosqlite.Connection, school: str, *, limit: int = 50
) -> list[dict[str, Any]]:
    cur = await conn.execute(
        f"{_SPELL_SELECT} WHERE LOWER(school) = LOWER(?) ORDER BY name LIMIT ?",
        (school, limit),
    )
    return [_spell_row(row) for row in await cur.fetchall()]


async def find_spell(
    conn: aiosqlite.Connection,
    name: str,
    *,
    limit: int = 5,
    corpus_root: str | Path | None = None,
) -> list[dict[str, Any]]:
    cur = await conn.execute(_SPELL_SELECT)
    rows = [_spell_row(row) for row in await cur.fetchall()]
    order = rank_by_name(name, [row["name"] for row in rows])
    if order:
        return [rows[i] for i in order[:limit]]
    if corpus_root is not None:
        corpus = scan_corpus_spells(corpus_root)
        order = rank_by_name(name, [entry["name"] for entry in corpus])
        if order:
            return [corpus[i] for i in order[:limit]]
    return []


# ---------------------------------------------------------------------------
# item queries
# ---------------------------------------------------------------------------


async def items_by_rarity(
    conn: aiosqlite.Connection, rarity: str, *, limit: int = 50
) -> list[dict[str, Any]]:
    """Items of a rarity (case-insensitive; loot tables)."""
    cur = await conn.execute(
        f"{_ITEM_SELECT} WHERE LOWER(rarity) = LOWER(?) ORDER BY name LIMIT ?",
        (rarity, limit),
    )
    return [_item_row(row) for row in await cur.fetchall()]


async def find_item(
    conn: aiosqlite.Connection,
    name: str,
    *,
    limit: int = 5,
    corpus_root: str | Path | None = None,
) -> list[dict[str, Any]]:
    cur = await conn.execute(_ITEM_SELECT)
    rows = [_item_row(row) for row in await cur.fetchall()]
    order = rank_by_name(name, [row["name"] for row in rows])
    if order:
        return [rows[i] for i in order[:limit]]
    if corpus_root is not None:
        corpus = scan_corpus_items(corpus_root)
        order = rank_by_name(name, [entry["name"] for entry in corpus])
        if order:
            return [corpus[i] for i in order[:limit]]
    return []
