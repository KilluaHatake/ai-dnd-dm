"""Deterministic rules engine — server-side validation rules (plan §9).

Everything here is pure (no DB, no I/O) except where noted; persistence is the
state machine's job via ``app.db.repositories``. The engine's contracts:

* **Dice** — player-facing rolls use ``secrets.SystemRandom`` (``SYSTEM_RANDOM``),
  NEVER the ``random`` module (REVIEW §5). ``rng`` injection points exist so
  tests run on fixed values; production code paths default to the secrets rng.
  Natural 20 → ``critical_success`` and natural 1 → ``critical_failure`` win
  over the DC comparison (frozen ``DiceOutcome`` semantics).
* **HP clamps** — ``0 <= hp_current <= hp_max``; HP 0 ⇒ ``is_alive=False``.
  Dead entities lose grid collision (``engine/grid.py`` derives blocking from
  ``is_alive``).
* **Per-player NPC dispositions** — ``player_dispositions_json[character_id]``
  clamped ``-100..+100`` alongside the baseline ``disposition`` (also clamped).
  Interpretation note: the plan's "alongside the NPC's baseline disposition" is
  read as *both tracks shift by the same delta* — flagged for the orchestrator.
* **Dead-NPC guard** — ``ensure_npc_alive`` rejects dialogue/actions from dead
  NPCs (``DeadNPCError``).
* **Inventory ownership** — ``check_inventory_remove`` verifies the character
  actually carries the item in sufficient quantity before removal.
* **Entity movement** — ``validate_entity_move`` requires a walkable,
  unoccupied, in-bounds tile; invalid targets snap to the nearest valid
  adjacent tile (deterministic N,W,E,S order); no valid adjacent ⇒ stay put.
* **Clock trigger injection hook** — ``collect_triggered_clocks`` +
  ``build_pass2_injections`` assemble the Pass-2 injection text (filled clocks
  + optional crit-fail Datasworn twist). Firing/persistence is owned by
  ``engine/clocks.py`` (plan §9).

Frozen contracts reused, never redefined: ``RequiredCheck`` from
``app.ai.schemas``; outcome strings match ``app.ws.protocol.DiceOutcome``.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.ai.schemas import RequiredCheck

# ---------------------------------------------------------------------------
# randomness policy (REVIEW §5)
# ---------------------------------------------------------------------------

#: The ONLY random source for player-facing rolls — ``secrets.SystemRandom``.
#: ``random`` is deliberately never imported in this module (AST-enforced by
#: ``tests/test_rules.py``).
SYSTEM_RANDOM: "secrets.SystemRandom" = secrets.SystemRandom()


# ---------------------------------------------------------------------------
# errors
# ---------------------------------------------------------------------------


class RulesError(Exception):
    """Base for rules-engine rejections."""


class DeadNPCError(RulesError):
    """Attempted dialogue/action involving a dead NPC (plan §9 guard)."""


# ---------------------------------------------------------------------------
# row helpers (public-view dicts and raw DB rows both accepted)
# ---------------------------------------------------------------------------

_ID_KEYS = ("id", "character_id", "entity_id", "npc_id", "clock_id", "quest_id",
            "location_id", "campaign_id")


def _row_id(row: Mapping[str, Any]) -> str:
    for key in _ID_KEYS:
        if key in row:
            return str(row[key])
    raise KeyError(f"row has none of keys {_ID_KEYS}")


def _json_field(row: Mapping[str, Any], name: str, default: Any) -> Any:
    """Accept parsed keys (``stats``) or raw DB columns (``stats_json``)."""
    if name in row:
        return row[name]
    raw = row.get(f"{name}_json")
    if raw is None or raw == "":
        return default
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default


def _clamp(value: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, value))


# ---------------------------------------------------------------------------
# dice (plan §8 ROLLING_DICE; frozen DiceOutcome semantics)
# ---------------------------------------------------------------------------


def ability_modifier(score: int) -> int:
    """D&D 5e ability modifier: floor((score - 10) / 2)."""
    return (int(score) - 10) // 2


def roll_d20(rng: Any | None = None) -> int:
    """Player-facing d20 roll — secrets-backed by default, injectable for tests."""
    r = rng if rng is not None else SYSTEM_RANDOM
    return int(r.randint(1, 20))


@dataclass(frozen=True)
class CheckResult:
    """Pure dice math outcome (no identity — ``roll_ability_check`` adds that)."""

    natural: int
    modifier: int
    total: int
    dc: int
    outcome: str  # one of the frozen DiceOutcome values


def resolve_check(*, natural: int, modifier: int = 0, dc: int) -> CheckResult:
    """Resolve a d20 check. Natural 20/1 override the DC comparison (frozen
    ``DiceOutcome`` docstring in ``app/ws/protocol.py``)."""
    natural = int(natural)
    modifier = int(modifier)
    total = natural + modifier
    if natural == 20:
        outcome = "critical_success"
    elif natural == 1:
        outcome = "critical_failure"
    elif total >= int(dc):
        outcome = "success"
    else:
        outcome = "failure"
    return CheckResult(natural=natural, modifier=modifier, total=total, dc=int(dc), outcome=outcome)


@dataclass(frozen=True)
class DiceRollResult:
    """One resolved check with identity — field names match the frozen
    ``DiceResultMessage`` wire shape (``check_id`` … ``outcome``)."""

    check_id: str
    character_id: str
    natural_roll: int
    modifier: int
    total: int
    dc: int
    outcome: str


def roll_ability_check(
    check: RequiredCheck,
    *,
    stats: Mapping[str, Any] | Any,
    rng: Any | None = None,
) -> DiceRollResult:
    """Roll one frozen-contract ``RequiredCheck`` against a character's stats.

    ``stats`` accepts the repo's parsed ``stats`` dict (``{"STR": 10, ...}``) or
    an ``AbilityScores`` model. Player-facing roll ⇒ secrets rng by default.
    """
    if isinstance(stats, Mapping):
        if check.ability not in stats:
            raise KeyError(f"stats missing ability {check.ability!r}")
        score = int(stats[check.ability])
    else:
        score = int(getattr(stats, check.ability))
    modifier = ability_modifier(score)
    natural = roll_d20(rng=rng)
    resolved = resolve_check(natural=natural, modifier=modifier, dc=check.dc)
    return DiceRollResult(
        check_id=check.check_id,
        character_id=check.character_id,
        natural_roll=resolved.natural,
        modifier=resolved.modifier,
        total=resolved.total,
        dc=resolved.dc,
        outcome=resolved.outcome,
    )


# ---------------------------------------------------------------------------
# HP clamps + death (plan §9)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class HpApplyResult:
    target_id: str
    before: int
    after: int
    delta: int
    clamped: bool
    is_alive: bool
    #: True when this delta killed the target (was alive, now at 0 HP).
    died: bool


def apply_hp_delta(target: Mapping[str, Any], delta: int) -> HpApplyResult:
    """Apply an HP delta to a character or grid entity, clamped ``0..hp_max``.

    HP 0 ⇒ ``is_alive=False``; dead entities lose grid collision because
    ``engine/grid.py`` derives blocking from ``is_alive`` (plan §9).
    """
    target_id = _row_id(target)
    hp_max = int(target["hp_max"])
    before = int(target["hp_current"])
    raw_after = before + int(delta)
    after = _clamp(raw_after, 0, hp_max)
    return HpApplyResult(
        target_id=target_id,
        before=before,
        after=after,
        delta=int(delta),
        clamped=after != raw_after,
        is_alive=after > 0,
        died=before > 0 and after == 0,
    )


# ---------------------------------------------------------------------------
# dead-NPC guard (plan §9)
# ---------------------------------------------------------------------------


def npc_can_act(npc: Mapping[str, Any]) -> bool:
    """``True`` when an NPC may speak/act (alive). Accepts bool or raw 0/1."""
    return bool(int(npc.get("is_alive", 1)))


def ensure_npc_alive(npc: Mapping[str, Any]) -> None:
    """Reject dialogue/actions from dead NPCs (plan §9 dead-NPC guard)."""
    if not npc_can_act(npc):
        raise DeadNPCError(f"NPC {_row_id(npc)!r} is dead — dialogue/actions rejected")


# ---------------------------------------------------------------------------
# NPC dispositions — per-player + baseline (plan §9)
# ---------------------------------------------------------------------------

DISPOSITION_MIN = -100
DISPOSITION_MAX = 100


@dataclass(frozen=True)
class DispositionResult:
    npc_id: str
    character_id: str | None
    delta: int
    baseline_before: int
    baseline_after: int
    per_player_before: int | None
    per_player_after: int | None
    #: New per-player map (persist via ``repositories.update_npc_disposition``).
    player_dispositions: dict[str, int]
    #: New known-facts list (``new_fact`` appended when not already present).
    known_facts: list[str]
    clamped: bool
    new_fact_added: bool


def apply_npc_disposition(
    npc: Mapping[str, Any],
    *,
    character_id: str | None = None,
    delta: int,
    new_fact: str | None = None,
) -> DispositionResult:
    """Shift an NPC's disposition(s) by ``delta``, clamped ``-100..+100``.

    With ``character_id``: updates ``player_dispositions_json[character_id]``
    AND shifts the baseline ``disposition`` by the same delta (plan §9 "alongside
    the NPC's baseline disposition" — interpretation flagged in Notes). Without
    it: baseline only. ``new_fact`` is appended to ``known_facts`` when not
    already known (dedup). Pure: persist via ``repositories.update_npc_disposition``.
    """
    npc_id = _row_id(npc)
    delta = int(delta)

    baseline_before = int(npc.get("disposition", 0))
    baseline_after = _clamp(baseline_before + delta, DISPOSITION_MIN, DISPOSITION_MAX)
    clamped = baseline_after != baseline_before + delta

    existing_map: dict[str, Any] = dict(_json_field(npc, "player_dispositions", {}) or {})
    per_player_before: int | None = None
    per_player_after: int | None = None
    if character_id is not None:
        per_player_before = int(existing_map.get(character_id, 0))
        per_player_after = _clamp(per_player_before + delta, DISPOSITION_MIN, DISPOSITION_MAX)
        if per_player_after != per_player_before + delta:
            clamped = True
        existing_map[character_id] = per_player_after

    known_facts: list[str] = list(_json_field(npc, "known_facts", []) or [])
    new_fact_added = False
    if new_fact is not None and new_fact not in known_facts:
        known_facts.append(new_fact)
        new_fact_added = True

    return DispositionResult(
        npc_id=npc_id,
        character_id=character_id,
        delta=delta,
        baseline_before=baseline_before,
        baseline_after=baseline_after,
        per_player_before=per_player_before,
        per_player_after=per_player_after,
        player_dispositions={str(k): int(v) for k, v in existing_map.items()},
        known_facts=known_facts,
        clamped=clamped,
        new_fact_added=new_fact_added,
    )


# ---------------------------------------------------------------------------
# inventory ownership (plan §9)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InventoryCheck:
    ok: bool
    reason: str | None = None


def _find_item(inventory: Sequence[Mapping[str, Any]], name: str) -> Mapping[str, Any] | None:
    for item in inventory:
        if item.get("name") == name:
            return item
    return None


def check_inventory_remove(
    character: Mapping[str, Any], name: str, qty: int = 1
) -> InventoryCheck:
    """Ownership check: the character must carry ``name`` in sufficient quantity."""
    inventory = _json_field(character, "inventory", []) or []
    item = _find_item(inventory, name)
    if item is None:
        return InventoryCheck(False, f"{name!r} is not in the inventory")
    have = int(item.get("qty", 0))
    if have < qty:
        return InventoryCheck(False, f"only {have} x {name!r} carried (need {qty})")
    return InventoryCheck(True)


def apply_inventory_remove(
    inventory: Sequence[Mapping[str, Any]], name: str, qty: int = 1
) -> list[dict[str, Any]]:
    """Pure removal returning a NEW inventory list.

    Raises ``ValueError`` when ownership is insufficient — callers must run
    ``check_inventory_remove`` (or ``repositories.remove_inventory_item``, which
    re-checks) first; a silent no-op would hide adjudication bugs.
    """
    new_inventory = [dict(item) for item in inventory]
    item = _find_item(new_inventory, name)
    if item is None:
        raise ValueError(f"{name!r} is not in the inventory")
    have = int(item.get("qty", 0))
    if have < qty:
        raise ValueError(f"only {have} x {name!r} carried (need {qty})")
    item["qty"] = have - qty
    if item["qty"] <= 0:
        new_inventory.remove(item)
    return new_inventory


# ---------------------------------------------------------------------------
# entity movement validation (plan §9)
# ---------------------------------------------------------------------------

#: Deterministic snap order around the requested tile: N, W, E, S.
ADJACENT_OFFSETS: tuple[tuple[int, int], ...] = ((0, -1), (-1, 0), (1, 0), (0, 1))


@dataclass(frozen=True)
class MoveResolution:
    entity_id: str
    origin: tuple[int, int]
    requested: tuple[int, int]
    resolved: tuple[int, int]
    valid_target: bool
    snapped: bool
    moved: bool
    reason: str | None = None


def validate_entity_move(
    entity: Mapping[str, Any],
    to_x: int,
    to_y: int,
    *,
    is_walkable: Any,
    occupied: Any = frozenset(),
    bounds: tuple[int, int] | None = None,
) -> MoveResolution:
    """Validate an ``entity_move`` target (plan §9).

    A target is valid when in-bounds (``bounds=(width, height)``, ``None`` =
    unbounded), ``is_walkable(x, y)`` is true, and the tile is not in
    ``occupied`` (caller supplies other tokens; dead entities should be
    excluded — they lose collision). Invalid targets snap to the nearest valid
    adjacent tile (deterministic N,W,E,S order — all adjacent tiles are
    equidistant from the request); when none is valid the entity stays put.

    ``is_walkable``/``occupied`` are injected so this module stays decoupled
    from ``engine/grid.py``'s tile representation — ``is_walkable(x, y)``
    matches ``LocationGrid.is_walkable``'s signature exactly (V9 arity
    alignment), so callers can pass the bound method directly.
    """
    entity_id = _row_id(entity)
    origin = (
        int(entity.get("x", entity.get("pos_x", 0))),
        int(entity.get("y", entity.get("pos_y", 0))),
    )
    requested = (int(to_x), int(to_y))

    def valid(point: tuple[int, int]) -> bool:
        x, y = point
        if bounds is not None:
            width, height = bounds
            if not (0 <= x < width and 0 <= y < height):
                return False
        return bool(is_walkable(x, y)) and point not in occupied

    if valid(requested):
        resolved, snapped, reason = requested, False, None
    else:
        resolved = None
        reason = None
        for dx, dy in ADJACENT_OFFSETS:
            candidate = (requested[0] + dx, requested[1] + dy)
            if valid(candidate):
                resolved = candidate
                break
        if resolved is None:
            resolved, reason = origin, "no valid adjacent tile — move refused"
            snapped = False
        else:
            snapped = True

    return MoveResolution(
        entity_id=entity_id,
        origin=origin,
        requested=requested,
        resolved=resolved,
        valid_target=resolved == requested,
        snapped=snapped,
        moved=resolved != origin,
        reason=reason,
    )


# ---------------------------------------------------------------------------
# clock trigger injection hook (firing owned by engine/clocks.py — plan §9)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ClockTrigger:
    clock_id: str
    name: str
    trigger_description: str  # GM-facing: Pass 2 only, never on the wire


def collect_triggered_clocks(clocks: Sequence[Mapping[str, Any]]) -> list[ClockTrigger]:
    """Filled (``segments_filled >= segments_total``) and not-yet-fired clocks."""
    triggers: list[ClockTrigger] = []
    for clock in clocks:
        filled = int(clock["segments_filled"])
        total = int(clock["segments_total"])
        if filled >= total and not bool(clock.get("is_triggered", 0)):
            triggers.append(
                ClockTrigger(
                    clock_id=str(_row_id(clock)),
                    name=str(clock.get("name", "")),
                    trigger_description=str(clock.get("trigger_description", "")),
                )
            )
    return triggers


@dataclass(frozen=True)
class Pass2Injection:
    kind: str  # "clock_trigger" | "crit_fail_twist"
    text: str
    clock_id: str | None = None


def build_pass2_injections(
    *,
    clock_triggers: Sequence[ClockTrigger] = (),
    crit_fail_twist: str | None = None,
) -> list[Pass2Injection]:
    """Assemble Pass-2 injection blocks (plan §9 "Clock & Crit-Fail Twist
    Injection").

    Filled clocks inject their ``trigger_description``; a natural-1 crit-fail
    injects the rolled Datasworn twist (the roll itself is V3
    ``content/oracles.py`` — this hook takes the text). Order: clock triggers
    first, then the crit-fail twist.
    """
    injections = [
        Pass2Injection(kind="clock_trigger", text=t.trigger_description, clock_id=t.clock_id)
        for t in clock_triggers
    ]
    if crit_fail_twist:
        injections.append(Pass2Injection(kind="crit_fail_twist", text=crit_fail_twist))
    return injections