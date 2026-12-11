"""Session-zero worldgen support (V7/M5): SRD grounding + CreatureSpec mapping.

Two artifacts, both implementing the PROGRESS.md deferred flags:

* :func:`build_srd_reference` — a compact creature/spell digest for the Pass-0
  prompts, selected via ``srd_lookup.creatures_by_cr`` over content.db's
  live-synced SRD creatures and ``srd_lookup.spells_by_level`` (Q2=c: when no
  content.db is wired — or it holds no SRD rows — fall back to the local
  ``dnd5e-srd`` corpus via ``corpus_root=``; network is never touched here).
* :func:`creature_specs_from_srd` — srd_lookup rows → ``grid.CreatureSpec``
  (the V2→V7 flag: "V7 worldgen should pass CR-matched CreatureSpecs"). The
  V5 ``start_campaign`` grid call is frozen, so injecting the specs is a
  flagged follow-up; the mapping + proof-script path are delivered here.

Pure support module — no LLM calls, no networking, hermetic in tests (empty
DB → corpus fallback → "" when neither exists).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

import aiosqlite

from app.content import srd_lookup
from app.engine import grid as grid_mod

log = logging.getLogger("app.ai.worldgen")

#: CR bands queried from ``srd_creatures`` (BETWEEN is inclusive — a CR falling
#: on a boundary may appear in two bands; the digest de-dupes by name).
CR_BANDS: tuple[tuple[float, float], ...] = ((0.0, 1.0), (1.5, 5.0), (5.5, 11.0), (11.5, 31.0))

#: Spell levels sampled for the narrator/adjudicator-flavor pool (cantrips → 3).
SPELL_LEVELS: tuple[int, ...] = (0, 1, 2, 3)

_PER_BAND_LIMIT = 8
_SPELL_LEVEL_LIMIT = 12


def _fmt_cr(cr: Any) -> str:
    try:
        value = float(cr)
    except (TypeError, ValueError):
        return str(cr)
    return f"{value:g}"


async def build_srd_reference(
    content_conn: aiosqlite.Connection | None,
    *,
    corpus_root: str | Any | None = None,
    creature_limit_per_band: int = _PER_BAND_LIMIT,
    spell_levels: Sequence[int] = SPELL_LEVELS,
) -> str:
    """Compact SRD digest (creatures by CR band + spell names) for the worldgen
    prompt. Returns ``""`` when neither content.db nor the offline corpus has
    data — the prompt simply omits the grounding block (graceful, never fails
    worldgen)."""
    if content_conn is not None:
        try:
            digest = await _digest_from_db(
                content_conn,
                creature_limit_per_band=creature_limit_per_band,
                spell_levels=spell_levels,
            )
        except Exception:  # pragma: no cover — a broken content.db must never kill worldgen
            log.exception("SRD reference query failed — falling back to corpus")
            digest = ""
        if digest:
            return digest

    return _digest_from_corpus(corpus_root)


async def _digest_from_db(
    conn: aiosqlite.Connection,
    *,
    creature_limit_per_band: int,
    spell_levels: Sequence[int],
) -> str:
    seen: set[str] = set()
    creature_lines: list[str] = []
    for min_cr, max_cr in CR_BANDS:
        rows = await srd_lookup.creatures_by_cr(conn, min_cr, max_cr, limit=creature_limit_per_band)
        for row in rows:
            name = str(row.get("name") or "").strip()
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            creature_lines.append(
                f"- {name} (CR {_fmt_cr(row.get('cr'))}, {row.get('creature_type') or 'creature'}, "
                f"hp {row.get('hp')}, AC {row.get('ac')})"
            )
    spell_names: list[str] = []
    for level in spell_levels:
        rows = await srd_lookup.spells_by_level(conn, int(level), limit=_SPELL_LEVEL_LIMIT)
        spell_names.extend(str(row.get("name")) for row in rows if row.get("name"))

    if not creature_lines and not spell_names:
        return ""
    parts = ["(SRD 5.1 — live-synced content.db)"]
    if creature_lines:
        parts.append("Creatures:\n" + "\n".join(creature_lines))
    if spell_names:
        parts.append("Spells: " + ", ".join(spell_names))
    return "\n".join(parts)


def _digest_from_corpus(corpus_root: str | Any | None) -> str:
    """Offline fallback (Q2=c): parse the local ``dnd5e-srd`` corpus. Only runs
    when content.db is absent/empty — name+CR only to keep the prompt lean."""
    try:
        creatures = srd_lookup.scan_corpus_creatures(corpus_root)
        spells = srd_lookup.scan_corpus_spells(corpus_root)
    except Exception:  # pragma: no cover — unreadable corpus → no grounding
        log.exception("corpus scan failed — worldgen proceeds without SRD reference")
        return ""
    if not creatures and not spells:
        return ""
    parts = ["(SRD 5.1 — offline corpus fallback)"]
    if creatures:
        lines = [
            f"- {c.get('name')} (CR {_fmt_cr(c.get('cr'))})"
            for c in creatures
            if c.get("name")
        ]
        parts.append("Creatures:\n" + "\n".join(lines[:80]))
    if spells:
        names = [str(s["name"]) for s in spells if s.get("name")]
        parts.append("Spells: " + ", ".join(names[:60]))
    return "\n".join(parts)


def creature_specs_from_srd(rows: Sequence[Mapping[str, Any]]) -> list[grid_mod.CreatureSpec]:
    """Map ``srd_lookup`` creature rows (e.g. from ``creatures_by_cr``) to
    :class:`grid.CreatureSpec` — CR-matched hostiles for
    ``generate_location_grid(creature_specs=...)`` (V2→V7 deferred flag)."""
    specs: list[grid_mod.CreatureSpec] = []
    for row in rows:
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        try:
            hp = int(row.get("hp") or 7)
        except (TypeError, ValueError):
            hp = 7
        try:
            ac = int(row.get("ac") or 12)
        except (TypeError, ValueError):
            ac = 12
        slug = row.get("slug")
        specs.append(
            grid_mod.CreatureSpec(
                name=name,
                srd_slug=str(slug) if slug else None,
                hp=max(1, hp),
                armor_class=max(1, ac),
                is_hostile=True,
            )
        )
    return specs