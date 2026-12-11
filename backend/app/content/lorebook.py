"""SillyTavern/Marinara World Info lorebook parser + keyword scanner (plan §7).

Two halves:

* **Parser** — ``parse_world_info`` accepts the SillyTavern character-book
  shape (``{"entries": {"<uid>": {...}}}``), the Marinara/legacy bare-list
  shape, and tolerates the field-name drift between the two ecosystems:
  ``key``/``keysecondary`` (list *or* comma-separated string),
  ``constant``/``always_active``, ``priority``/``order``/``insertion_order``.
  Entries are normalized to :class:`LorebookEntry` (keywords = key +
  keysecondary, de-duplicated, order preserved).
* **Scanner** — ``match_entries`` (pure) and ``scan_recent_context``
  (DB-backed) perform case-insensitive, word-boundary keyword matching over
  the last ``LOREBOOK_SCAN_DEPTH`` (default 3) turns plus player actions,
  guaranteeing exact lore injection for proper nouns, factions, and
  artifacts. Constant/always-active entries always come through. Matches are
  ordered by priority DESC (stable tie-break: title), so higher-priority
  lore wins context budget downstream.

Persistence targets ``lorebook_entries`` (plan §4B). The schema is frozen —
entries are identified by ``title``/rowid, not by their source uid;
``source_key`` on the dataclass is parse-time metadata only.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import aiosqlite

logger = logging.getLogger(__name__)

#: plan §7 ``LOREBOOK_SCAN_DEPTH`` — how many recent turns to scan.
DEFAULT_SCAN_DEPTH = 3

#: Priority applied when a World Info entry carries no explicit order field.
DEFAULT_PRIORITY = 10

#: Title fallback for keyword-less entries (schema requires a non-null title).
_TITLE_FALLBACK = "Entry {key}"


@dataclass(frozen=True)
class LorebookEntry:
    """One normalized World Info entry."""

    title: str
    keywords: tuple[str, ...]
    content: str
    priority: int = DEFAULT_PRIORITY
    always_active: bool = False
    #: Original entry key/uid — parse-time metadata (not persisted; schema frozen).
    source_key: str = ""


# ---------------------------------------------------------------------------
# parsing
# ---------------------------------------------------------------------------


def _as_keyword_list(value: Any) -> list[str]:
    """``key``/``keysecondary`` may be a list, a comma-separated string, or None."""
    if value is None:
        return []
    if isinstance(value, str):
        parts: list[Any] = value.split(",")
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        parts = [value]
    out: list[str] = []
    for part in parts:
        text = str(part).strip()
        if text and text not in out:
            out.append(text)
    return out


def _as_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _first_present(entry: dict[str, Any], names: tuple[str, ...], default: Any = None) -> Any:
    for name in names:
        if name in entry and entry[name] is not None:
            return entry[name]
    return default


def _as_priority(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return DEFAULT_PRIORITY


def parse_world_info(data: Any) -> list[LorebookEntry]:
    """Parse a World Info book (SillyTavern dict or Marinara list) into entries.

    Malformed/empty inputs yield ``[]``; entries without usable ``content``
    are skipped (they would inject nothing).
    """
    if isinstance(data, dict):
        raw_entries: Any = data.get("entries")
    elif isinstance(data, list):
        raw_entries = data
    else:
        raw_entries = None

    if not raw_entries:
        return []

    if isinstance(raw_entries, dict):
        items: list[tuple[str, Any]] = [(str(k), v) for k, v in raw_entries.items()]
    elif isinstance(raw_entries, list):
        items = [(str(i), v) for i, v in enumerate(raw_entries)]
    else:
        logger.warning("World Info 'entries' has unsupported shape %r — skipping", type(raw_entries).__name__)
        return []

    entries: list[LorebookEntry] = []
    for key, raw in items:
        if not isinstance(raw, dict):
            continue
        content = str(_first_present(raw, ("content", "text"), "") or "").strip()
        if not content:
            continue
        keywords_list = _as_keyword_list(_first_present(raw, ("key", "keys"), None))
        keywords_list += [
            k for k in _as_keyword_list(_first_present(raw, ("keysecondary", "key_secondary"), None))
            if k not in keywords_list
        ]
        title = str(
            _first_present(raw, ("title", "name"), "") or ""
        ).strip() or (keywords_list[0] if keywords_list else _TITLE_FALLBACK.format(key=key))
        entries.append(
            LorebookEntry(
                title=title,
                keywords=tuple(keywords_list),
                content=content,
                priority=_as_priority(_first_present(raw, ("priority", "order", "insertion_order"), DEFAULT_PRIORITY)),
                always_active=_as_bool(_first_present(raw, ("constant", "always_active"), False)),
                source_key=key,
            )
        )
    return entries


# ---------------------------------------------------------------------------
# scanning
# ---------------------------------------------------------------------------


def _turn_text(turn: Any) -> str:
    """Recent turns may be dicts (``{"speaker", "text"}``) or bare strings."""
    if isinstance(turn, dict):
        return str(turn.get("text") or turn.get("content") or "")
    return str(turn or "")


def build_context_text(
    recent_turns: Sequence[Any],
    player_actions: Sequence[str],
    *,
    depth: int = DEFAULT_SCAN_DEPTH,
) -> str:
    """Concatenate player actions + the last ``depth`` turns into scan text."""
    parts = [str(a).strip() for a in player_actions if a and str(a).strip()]
    turns = [t for t in recent_turns if t]
    if depth > 0:
        turns = turns[-depth:]
    parts.extend(t for t in (_turn_text(x) for x in turns) if t.strip())
    return "\n".join(parts)


def _keyword_regex(keyword: str) -> re.Pattern[str]:
    """Case-insensitive, word-boundary pattern (so 'Vess' != 'vessel')."""
    body = re.escape(keyword)
    prefix = r"\b" if keyword[:1].isalnum() else ""
    suffix = r"\b" if keyword[-1:].isalnum() else ""
    return re.compile(prefix + body + suffix, re.IGNORECASE)


def entry_matches(entry: LorebookEntry, context_text: str) -> bool:
    """True when the entry is always-active or any keyword hits the context."""
    if entry.always_active:
        return True
    if not context_text or not entry.keywords:
        return False
    return any(_keyword_regex(kw).search(context_text) for kw in entry.keywords)


def match_entries(
    entries: Sequence[LorebookEntry],
    recent_turns: Sequence[Any],
    player_actions: Sequence[str],
    *,
    depth: int = DEFAULT_SCAN_DEPTH,
) -> list[LorebookEntry]:
    """Pure scanner: always-active + keyword-hit entries, priority DESC."""
    context = build_context_text(recent_turns, player_actions, depth=depth)
    matched = [e for e in entries if entry_matches(e, context)]
    matched.sort(key=lambda e: (-e.priority, e.title.lower()))
    return matched


async def scan_recent_context(
    conn: aiosqlite.Connection,
    recent_turns: Sequence[Any],
    player_actions: Sequence[str],
    *,
    depth: int = DEFAULT_SCAN_DEPTH,
    pack_ids: Sequence[str] | None = None,
) -> list[LorebookEntry]:
    """DB-backed :func:`match_entries` over ``lorebook_entries``.

    ``pack_ids`` optionally restricts the scan to specific lore packs
    (e.g. the packs the host selected at campaign creation).
    """
    query = (
        "SELECT title, keywords_json, content, priority, always_active "
        "FROM lorebook_entries"
    )
    params: list[Any] = []
    if pack_ids:
        marks = ",".join("?" for _ in pack_ids)
        query += f" WHERE lore_pack_id IN ({marks})"
        params.extend(pack_ids)
    query += " ORDER BY priority DESC, title"
    cur = await conn.execute(query, params)
    rows = await cur.fetchall()
    entries = [
        LorebookEntry(
            title=row["title"],
            keywords=tuple(json.loads(row["keywords_json"])),
            content=row["content"],
            priority=int(row["priority"]),
            always_active=bool(row["always_active"]),
        )
        for row in rows
    ]
    return match_entries(entries, recent_turns, player_actions, depth=depth)


# ---------------------------------------------------------------------------
# import (lore_packs + lorebook_entries)
# ---------------------------------------------------------------------------


async def import_world_info(
    conn: aiosqlite.Connection,
    data: Any,
    *,
    pack_id: str,
    title: str | None = None,
    source_filename: str = "",
) -> int:
    """Import a parsed-or-raw World Info book; replaces the pack's entries.

    Idempotent: re-importing the same ``pack_id`` updates the pack row and
    rewrites its entries (no duplicates). Returns the number of entries.
    """
    entries = parse_world_info(data)
    if title is None and isinstance(data, dict):
        title = str(data.get("name") or "").strip() or None
    book_title = title or Path(source_filename).stem or pack_id
    summary = ""
    if isinstance(data, dict):
        summary = str(data.get("description") or "").strip()
    if not summary:
        summary = f"{len(entries)} lorebook entries"

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    await conn.execute("BEGIN")
    try:
        await conn.execute(
            "INSERT OR REPLACE INTO lore_packs "
            "(id, title, source_filename, pack_type, summary, chunk_count, ingested_at) "
            "VALUES (?, ?, ?, 'sillytavern_lorebook', ?, 0, ?)",
            (pack_id, book_title, source_filename, summary, now),
        )
        await conn.execute("DELETE FROM lorebook_entries WHERE lore_pack_id = ?", (pack_id,))
        for entry in entries:
            await conn.execute(
                "INSERT INTO lorebook_entries "
                "(lore_pack_id, title, keywords_json, content, priority, always_active) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    pack_id,
                    entry.title,
                    json.dumps(list(entry.keywords), ensure_ascii=False),
                    entry.content,
                    entry.priority,
                    1 if entry.always_active else 0,
                ),
            )
        await conn.execute("COMMIT")
    except Exception:
        await conn.execute("ROLLBACK")
        raise
    logger.info("Imported lorebook %r: %d entries", book_title, len(entries))
    return len(entries)
