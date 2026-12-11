"""V1/M1 gate tests — deterministic rules engine (plan §9) + time-machine rollback.

Covers the REVIEW §4bis M1 gate: crit success AND crit-fail paths, dead-NPC
rejection, HP clamps, per-player NPC disposition updates, clock trigger firing,
and atomic snapshot rollback (exact pre-turn HP/coords restore).

Randomness policy test (REVIEW §5): player-facing rolls must come from
``secrets.SystemRandom`` — proven by AST static analysis of the module source
(not by distribution) plus injected fixed-value rngs.
"""

from __future__ import annotations

import ast
import inspect
import secrets as pysecrets
from typing import get_args

import pytest

from app.ai.schemas import RequiredCheck  # frozen contract — reused, not redefined
from app.db import database, repositories as repos
from app.engine import clocks, grid as grid_mod, rules
from app.ws.protocol import DiceOutcome


# ---------------------------------------------------------------------------
# randomness policy (REVIEW §5: secrets/SystemRandom, never `random`)
# ---------------------------------------------------------------------------


def test_rules_module_never_imports_or_uses_bare_random():
    """AST static check: no ``import random`` and no ``random.<attr>`` anywhere."""
    src = inspect.getsource(rules)
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(alias.name != "random" for alias in node.names), "rules.py imports random"
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "random", "rules.py imports from random"
        elif isinstance(node, ast.Attribute):
            owner = node.value
            assert not (isinstance(owner, ast.Name) and owner.id == "random"), \
                "rules.py accesses random.<attr>"


def test_system_random_is_secrets_backed():
    assert isinstance(rules.SYSTEM_RANDOM, pysecrets.SystemRandom)


class _FakeRng:
    """Records calls; returns a fixed value (fixed-seed determinism stand-in)."""

    def __init__(self, value: int):
        self.value = value
        self.calls: list[tuple[int, int]] = []

    def randint(self, a: int, b: int) -> int:
        self.calls.append((a, b))
        return self.value


def test_roll_d20_routes_through_rng_and_stays_in_range():
    fake = _FakeRng(17)
    assert rules.roll_d20(rng=fake) == 17
    assert fake.calls == [(1, 20)]  # d20, not d100/d%
    # default (secrets-backed) rng: bounded, not distribution-tested
    assert all(1 <= rules.roll_d20() <= 20 for _ in range(50))


# ---------------------------------------------------------------------------
# dice math
# ---------------------------------------------------------------------------


def test_ability_modifier_floor_division():
    assert rules.ability_modifier(10) == 0
    assert rules.ability_modifier(16) == 3
    assert rules.ability_modifier(8) == -1
    assert rules.ability_modifier(1) == -5  # floor((1-10)/2)
    assert rules.ability_modifier(28) == 9


def test_crit_success_wins_even_below_dc():
    r = rules.resolve_check(natural=20, modifier=-5, dc=30)
    assert r.outcome == "critical_success"
    assert r.total == 15  # 15 < 30, yet nat 20 crits


def test_crit_fail_wins_even_above_dc():
    r = rules.resolve_check(natural=1, modifier=10, dc=5)
    assert r.outcome == "critical_failure"
    assert r.total == 11  # 11 >= 5, yet nat 1 fumbles


def test_success_and_failure_paths():
    assert rules.resolve_check(natural=15, modifier=3, dc=18).outcome == "success"   # total == dc
    assert rules.resolve_check(natural=10, modifier=0, dc=12).outcome == "failure"   # total < dc


def test_outcomes_match_frozen_dice_outcome_enum():
    seen = {
        rules.resolve_check(natural=n, modifier=m, dc=d).outcome
        for n, m, d in [(20, 0, 5), (1, 99, 1), (18, 0, 18), (5, 0, 18)]
    }
    assert seen == {"critical_success", "critical_failure", "success", "failure"}
    assert seen <= set(get_args(DiceOutcome))  # no drift from the frozen contract


def test_roll_ability_check_uses_frozen_required_check_contract():
    check = RequiredCheck(check_id="chk_1", character_id="char_1", ability="dexterity",
                          dc=13, reason="Disarm the needle trap")
    assert check.ability == "DEX"  # frozen normalizer did its job
    result = rules.roll_ability_check(check, stats={"STR": 10, "DEX": 16}, rng=_FakeRng(12))
    assert result.check_id == "chk_1" and result.character_id == "char_1"
    assert result.natural_roll == 12 and result.modifier == 3  # DEX 16 → +3
    assert result.total == 15 and result.dc == 13
    assert result.outcome == "success"


# ---------------------------------------------------------------------------
# HP clamps + death (plan §9)
# ---------------------------------------------------------------------------


def test_hp_delta_clamps_and_marks_death():
    char = {"character_id": "char_1", "hp_current": 5, "hp_max": 20, "is_alive": True}
    r = rules.apply_hp_delta(char, -10)
    assert (r.after, r.is_alive, r.died, r.clamped) == (0, False, True, True)

    r = rules.apply_hp_delta({**char, "hp_current": 3}, 50)
    assert r.after == 20 and r.clamped and not r.died and r.is_alive  # heal clamps at hp_max

    ent = {"entity_id": "ent_1", "hp_current": 7, "hp_max": 7, "is_alive": True}
    r = rules.apply_hp_delta(ent, -7)
    # dead entities lose grid collision: grid.py derives blocking from is_alive
    assert r.after == 0 and r.is_alive is False and r.died is True


def test_dead_npc_guard_rejects_actions():
    dead = {"npc_id": "npc_1", "is_alive": False}
    with pytest.raises(rules.DeadNPCError):
        rules.ensure_npc_alive(dead)
    rules.ensure_npc_alive({"npc_id": "npc_1", "is_alive": True})  # no raise
    assert rules.npc_can_act({"npc_id": "npc_1", "is_alive": 0}) is False   # raw DB int
    assert rules.npc_can_act({"npc_id": "npc_1", "is_alive": 1}) is True


# ---------------------------------------------------------------------------
# per-player NPC dispositions (plan §9)
# ---------------------------------------------------------------------------


def test_npc_disposition_per_player_update():
    npc = {"npc_id": "npc_1", "disposition": 0, "player_dispositions": {}, "known_facts": []}
    r = rules.apply_npc_disposition(npc, character_id="char_1", delta=40,
                                    new_fact="Caught Kael picking the cellar lock")
    assert r.per_player_before == 0 and r.per_player_after == 40
    assert r.player_dispositions == {"char_1": 40}
    assert r.baseline_after == 40  # interpretation: baseline shifts alongside (see Notes)
    assert r.new_fact_added and r.known_facts == ["Caught Kael picking the cellar lock"]


def test_npc_disposition_clamps_both_tracks():
    npc = {"npc_id": "npc_1", "disposition": 90,
           "player_dispositions": {"char_1": 95}, "known_facts": []}
    r = rules.apply_npc_disposition(npc, character_id="char_1", delta=20)
    assert r.per_player_after == 100 and r.baseline_after == 100 and r.clamped

    npc_lo = {"npc_id": "npc_1", "disposition": -95,
              "player_dispositions": {"char_1": -90}, "known_facts": []}
    r = rules.apply_npc_disposition(npc_lo, character_id="char_1", delta=-20)
    assert r.per_player_after == -100 and r.baseline_after == -100 and r.clamped


def test_npc_disposition_baseline_only_and_fact_dedup():
    npc = {"npc_id": "npc_1", "disposition": 10, "player_dispositions": {"char_1": 5},
           "known_facts": []}
    r = rules.apply_npc_disposition(npc, delta=-15)  # no character_id → baseline only
    assert r.baseline_after == -5 and r.per_player_after is None
    assert r.player_dispositions == {"char_1": 5}  # per-player map untouched

    r = rules.apply_npc_disposition({**npc, "known_facts": ["Already known"]},
                                    character_id="char_1", delta=5, new_fact="Already known")
    assert r.new_fact_added is False and r.known_facts == ["Already known"]


def test_npc_disposition_accepts_raw_db_row():
    raw = {"id": "npc_1", "disposition": 0,
           "player_dispositions_json": '{"char_2": 10}', "known_facts_json": "[]"}
    r = rules.apply_npc_disposition(raw, character_id="char_2", delta=5)
    assert r.npc_id == "npc_1"
    assert r.per_player_before == 10 and r.per_player_after == 15


# ---------------------------------------------------------------------------
# inventory ownership (plan §9)
# ---------------------------------------------------------------------------


def test_inventory_remove_ownership_check():
    char = {"character_id": "char_1",
            "inventory": [{"name": "Potion of Healing", "qty": 2, "tags": ["consumable"]}]}
    assert rules.check_inventory_remove(char, "Potion of Healing", 1).ok is True
    too_many = rules.check_inventory_remove(char, "Potion of Healing", 3)
    assert too_many.ok is False and "Potion of Healing" in (too_many.reason or "")
    missing = rules.check_inventory_remove(char, "Luckstone", 1)
    assert missing.ok is False and "Luckstone" in (missing.reason or "")

    assert rules.apply_inventory_remove(char["inventory"], "Potion of Healing", 2) == []
    once = rules.apply_inventory_remove(
        [{"name": "Potion of Healing", "qty": 3}], "Potion of Healing", 1)
    assert once == [{"name": "Potion of Healing", "qty": 2}]


# ---------------------------------------------------------------------------
# entity move validation + snap (plan §9)
# ---------------------------------------------------------------------------


def _entity(x: int = 2, y: int = 2) -> dict:
    return {"entity_id": "ent_1", "x": x, "y": y}


def test_entity_move_valid_target():
    r = rules.validate_entity_move(_entity(), 2, 3, is_walkable=lambda x, y: True)
    assert r.valid_target and not r.snapped and r.moved
    assert r.resolved == (2, 3)


def test_entity_move_snaps_to_nearest_valid_adjacent():
    # wall at (5,5): deterministic snap order N,W,E,S → (5,4)
    r = rules.validate_entity_move(_entity(), 5, 5, is_walkable=lambda x, y: (x, y) != (5, 5))
    assert r.snapped and r.resolved == (5, 4)

    # occupied (3,3): snap to first valid adjacent → (3,2)
    r = rules.validate_entity_move(_entity(), 3, 3, is_walkable=lambda x, y: True,
                                   occupied={(3, 3)})
    assert r.snapped and r.resolved == (3, 2)


def test_entity_move_no_valid_adjacent_stays_put():
    blocked = {(5, 5), (5, 4), (4, 5), (6, 5), (5, 6)}
    r = rules.validate_entity_move(_entity(), 5, 5, is_walkable=lambda x, y: (x, y) not in blocked)
    assert not r.valid_target and not r.moved and r.resolved == (2, 2)

    # out of bounds (10x10 grid): (12,12) and all its adjacent are outside
    r = rules.validate_entity_move(_entity(), 12, 12, is_walkable=lambda x, y: True,
                                   bounds=(10, 10))
    assert not r.moved and r.resolved == (2, 2)


def test_entity_move_accepts_grid_bound_method_directly():
    """V9 (V5 flag — arity alignment): ``validate_entity_move`` calls
    ``is_walkable(x, y)`` — the exact signature of ``LocationGrid.is_walkable``
    — so the state machine passes the bound method with no adapter lambda."""
    grid = grid_mod.generate_location_grid(seed=12345, party_size=1)
    target = next(
        (x, y)
        for y in range(grid.height)
        for x in range(grid.width)
        if grid.is_walkable(x, y) and (x, y) != (2, 2)
    )
    r = rules.validate_entity_move(
        _entity(), target[0], target[1],
        is_walkable=grid.is_walkable, occupied=set(),
        bounds=(grid.width, grid.height),
    )
    assert r.valid_target and r.resolved == target


# ---------------------------------------------------------------------------
# clock trigger injection hook (firing itself: clocks.py — tested in test_clocks)
# ---------------------------------------------------------------------------


def _clock_rows():
    return [
        {"clock_id": "c1", "name": "Ritual", "segments_filled": 6, "segments_total": 6,
         "is_triggered": False, "trigger_description": "The docks flood."},
        {"clock_id": "c2", "name": "Hunt", "segments_filled": 3, "segments_total": 6,
         "is_triggered": False, "trigger_description": "The hunt closes in."},
        {"clock_id": "c3", "name": "Done", "segments_filled": 6, "segments_total": 6,
         "is_triggered": True, "trigger_description": "Already fired."},
    ]


def test_collect_triggered_clocks_and_pass2_injection():
    triggers = rules.collect_triggered_clocks(_clock_rows())
    assert [t.clock_id for t in triggers] == ["c1"]  # filled + not yet fired only
    assert triggers[0].trigger_description == "The docks flood."

    injections = rules.build_pass2_injections(
        clock_triggers=triggers,
        crit_fail_twist="The goblin's arrow finds a powder keg — explosion!",
    )
    assert [i.kind for i in injections] == ["clock_trigger", "crit_fail_twist"]
    assert injections[0].text == "The docks flood."
    assert injections[1].text.startswith("The goblin's arrow")


def test_clock_trigger_fires_via_clocks_module():
    """Gate item: a filled clock fires exactly once (DB path, clocks.py owns it)."""
    row = {"clock_id": "c1", "name": "Ritual", "segments_filled": 5, "segments_total": 6,
           "is_triggered": 0}
    t1 = clocks.tick_clock(row, delta=1)
    assert t1.just_triggered and t1.is_triggered
    t2 = clocks.tick_clock({**row, "segments_filled": 6, "is_triggered": 1}, delta=1)
    assert not t2.just_triggered  # no double-fire injection


# ---------------------------------------------------------------------------
# REVIEW §4 gate: atomic snapshot rollback — exact pre-turn HP/coords restore
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_atomic_snapshot_rollback_restores_exact_pre_turn_state(tmp_path):
    conn = await database.init_campaigns_db(tmp_path / "campaigns.db")
    try:
        await repos.create_campaign(conn, id="camp_1", room_code="ROOM01",
                                    title="T", setting_summary="s")
        await repos.create_location(conn, location_id="loc_1", campaign_id="camp_1",
                                    name="Cellar", region="Dockside", description="d")
        await repos.create_character(conn, character_id="char_1", campaign_id="camp_1",
                                     player_token="t1", player_name="A", name="Kael",
                                     race="Human", char_class="Rogue", hp_max=20)
        await repos.create_npc(conn, npc_id="npc_1", campaign_id="camp_1", name="Maren",
                               role="Fence", personality="Wary.")
        await repos.create_grid_entity(conn, entity_id="ent_1", campaign_id="camp_1",
                                       location_id="loc_1", kind="enemy", name="Goblin",
                                       pos_x=3, pos_y=4, hp_current=7, hp_max=7)
        await repos.create_world_clock(conn, clock_id="clock_1", campaign_id="camp_1",
                                       name="Ritual", trigger_description="Flood.",
                                       segments_total=6)

        # --- capture the receipt BEFORE the turn commits (plan §8) ---
        turn_id = await repos.capture_turn_snapshot(conn, campaign_id="camp_1", turn_number=1)

        # --- the turn, applied through rules (validation) + repos (persistence) ---
        char = await repos.get_character(conn, "char_1")
        hp = rules.apply_hp_delta(char, -13)
        await repos.update_character_hp(conn, "char_1", hp.after)

        ent = await repos.get_grid_entity(conn, "ent_1")
        mv = rules.validate_entity_move(ent, 4, 4, is_walkable=lambda x, y: True, occupied=set())
        await repos.update_grid_entity_position(conn, "ent_1", *mv.resolved)
        ent_hp = rules.apply_hp_delta(ent, -7)  # goblin dies
        await repos.update_grid_entity_hp(conn, "ent_1", ent_hp.after)

        npc = await repos.get_npc(conn, "npc_1")
        disp = rules.apply_npc_disposition(npc, character_id="char_1", delta=-25)
        await repos.update_npc_disposition(conn, "npc_1", disposition=disp.baseline_after,
                                           player_dispositions=disp.player_dispositions)

        clock = await repos.get_world_clock(conn, "clock_1")
        tick = clocks.tick_clock(clock, delta=2)
        await repos.update_world_clock(conn, "clock_1", segments_filled=tick.after)
        await repos.update_campaign(conn, "camp_1", weather="rain")

        # sanity: the turn's mutations landed
        assert (await repos.get_character(conn, "char_1"))["hp_current"] == 7
        assert (await repos.get_grid_entity(conn, "ent_1"))["is_alive"] is False

        # --- rewind: exact pre-turn state, one transaction ---
        await repos.restore_turn_snapshot(conn, turn_id=turn_id)

        char = await repos.get_character(conn, "char_1")
        assert char["hp_current"] == 20 and char["is_alive"] is True
        assert (char["pos_x"], char["pos_y"]) == (1, 1)  # exact pre-turn coords

        ent = await repos.get_grid_entity(conn, "ent_1")
        assert (ent["x"], ent["y"]) == (3, 4)
        assert ent["hp_current"] == 7 and ent["is_alive"] is True

        npc = await repos.get_npc(conn, "npc_1")
        assert npc["disposition"] == 0 and npc["player_dispositions"] == {}

        clock = await repos.get_world_clock(conn, "clock_1")
        assert clock["segments_filled"] == 0 and clock["is_triggered"] is False

        camp = await repos.get_campaign(conn, "camp_1")
        assert camp["weather"] == "clear"
    finally:
        await conn.close()