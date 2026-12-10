"""Tests for the LLM-facing contracts (design §7 / §4): normalizers for the
observed strata drift (C7b: lowercase ability ``"dexterity"``, snake_case skill
``"sleight_of_hand"``), the full plan §9 Pass-1 sample, mutation-union
discrimination, duplicate check_id rejection, and the strict Pass-0 worldgen
counts + graph validators.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.ai.schemas import (
    AdjudicationResult,
    WorldGen0A,
    WorldGen0B,
    WorldGen0C,
    normalize_ability,
    normalize_skill,
)
from app.ws.protocol import C2S_MODELS, SHARED_MODELS, S2C_MODELS

# ---------------------------------------------------------------------------
# Normalizers (drift evidence: docs/strata-capabilities.md C7b)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("dexterity", "DEX"),  # strata C7b verbatim drift
        ("DEX", "DEX"),
        (" Dex ", "DEX"),
        ("strength", "STR"),
        ("str", "STR"),
        ("constitution", "CON"),
        ("con", "CON"),
        ("intelligence", "INT"),
        ("int", "INT"),
        ("wisdom", "WIS"),
        ("wis", "WIS"),
        ("charisma", "CHA"),
        ("cha", "CHA"),
    ],
)
def test_normalize_ability(raw: str, expected: str) -> None:
    assert normalize_ability(raw) == expected


def test_normalize_ability_invalid_raises_with_allowed_values() -> None:
    with pytest.raises(ValueError) as excinfo:
        normalize_ability("luck")
    message = str(excinfo.value)
    for code in ("STR", "DEX", "CON", "INT", "WIS", "CHA"):
        assert code in message  # repair loop needs actionable text


def test_normalize_ability_non_string_raises() -> None:
    with pytest.raises(ValueError):
        normalize_ability(7)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("sleight_of_hand", "Sleight of Hand"),  # strata C7b verbatim drift
        ("Sleight of Hand", "Sleight of Hand"),  # idempotent
        ("sleight of hand", "Sleight of Hand"),
        ("SLEIGHT-OF-HAND", "Sleight of Hand"),
        ("armour_of_sharpness", "Armour of Sharpness"),
        ("Armour of Sharpness", "Armour of Sharpness"),
        ("perception", "Perception"),
        ("quest_for_the_hollow", "Quest for the Hollow"),  # small words stay lower
        ("atlas_of_the_stars_and_moons", "Atlas of the Stars and Moons"),
    ],
)
def test_normalize_skill(raw: str, expected: str) -> None:
    assert normalize_skill(raw) == expected
    assert normalize_skill(expected) == expected  # idempotent on the output too


def test_normalize_skill_invalid_raises() -> None:
    with pytest.raises(ValueError):
        normalize_skill("   ")
    with pytest.raises(ValueError):
        normalize_skill(None)


# ---------------------------------------------------------------------------
# Pass 1 — AdjudicationResult
# ---------------------------------------------------------------------------

PLAN_SAMPLE = {
    "required_checks": [
        {
            "check_id": "chk_1",
            "character_id": "char_uuid",
            "ability": "DEX",
            "skill": "Sleight of Hand",
            "dc": 13,
            "reason": "Disarming the needle trap on the iron chest at (5,4)",
        }
    ],
    "immediate_mutations": [
        {"type": "hp_delta", "target_id": "char_uuid", "delta": -3, "vfx": "trap", "reason": "Poisoned needle"},
        {"type": "entity_hp_delta", "entity_id": "ent_uuid", "delta": -6, "vfx": "slash", "reason": "Kael's shortsword"},
        {"type": "entity_move", "entity_id": "ent_uuid", "to_x": 6, "to_y": 4, "reason": "Goblin retreats behind pillar"},
        {"type": "interactable_update", "interactable_id": "obj_1", "new_state": "looted", "vfx": "loot"},
        {"type": "inventory_add", "target_id": "char_uuid", "item": {"name": "Potion of Healing", "qty": 1, "tags": ["consumable"]}},
        {"type": "npc_disposition", "npc_id": "npc_uuid", "character_id": "char_uuid", "delta": -20, "new_fact": "Caught Kael picking the cellar lock"},
        {"type": "quest_advance", "quest_id": "quest_uuid", "new_stage_id": "stage_2b", "status": "active"},
        {"type": "clock_tick", "clock_id": "clock_uuid", "delta": 1, "reason": "Combat noise echoed up the stairs"},
        {"type": "world_environment", "time_of_day": "dusk", "weather": "rain", "mood": "combat"},
        {"type": "move_party", "location_id": "loc_uuid"},
    ],
    "post_roll_guidance": {
        "on_success": "Chest clicks open safely, revealing a Potion of Healing and a coded map.",
        "on_failure": "Poisoned needle springs out (-3 HP, poisoned) and alerts nearby goblins.",
    },
    "new_world_facts": ["The iron chest in the cellar vault has been opened by the party."],
}


def test_plan_sample_parses() -> None:
    result = AdjudicationResult.model_validate(PLAN_SAMPLE)
    assert len(result.required_checks) == 1
    assert len(result.immediate_mutations) == 10
    assert result.post_roll_guidance.on_success.startswith("Chest clicks open")
    assert result.new_world_facts[0].startswith("The iron chest")


def test_lenient_top_level_defaults() -> None:
    # D9: a chatty-but-empty turn must never fail top-level validation.
    result = AdjudicationResult.model_validate({})
    assert result.required_checks == []
    assert result.immediate_mutations == []
    assert result.post_roll_guidance is None
    assert result.new_world_facts == []


def test_observed_drift_normalized_inside_validation() -> None:
    result = AdjudicationResult.model_validate(
        {
            "required_checks": [
                {
                    "check_id": "chk_1",
                    "character_id": "char_1",
                    "ability": "dexterity",  # C7b drift
                    "skill": "sleight_of_hand",  # C7b drift
                    "dc": 13,
                    "reason": "r",
                }
            ]
        }
    )
    check = result.required_checks[0]
    assert check.ability == "DEX"
    assert check.skill == "Sleight of Hand"


def test_duplicate_check_id_rejected() -> None:
    with pytest.raises(ValidationError) as excinfo:
        AdjudicationResult.model_validate(
            {
                "required_checks": [
                    {"check_id": "dup", "character_id": "a", "ability": "STR", "dc": 10, "reason": "r"},
                    {"check_id": "dup", "character_id": "b", "ability": "STR", "dc": 10, "reason": "r"},
                ]
            }
        )
    assert "duplicate check_id" in str(excinfo.value)


def test_required_check_strictness() -> None:
    base = {"check_id": "c1", "character_id": "x", "ability": "STR", "dc": 10, "reason": "r"}
    with pytest.raises(ValidationError):  # dc out of bounds
        AdjudicationResult.model_validate({"required_checks": [{**base, "dc": 0}]})
    with pytest.raises(ValidationError):
        AdjudicationResult.model_validate({"required_checks": [{**base, "dc": 31}]})
    with pytest.raises(ValidationError):  # unknown ability even after normalization
        AdjudicationResult.model_validate({"required_checks": [{**base, "ability": "luck"}]})
    with pytest.raises(ValidationError):  # extra="forbid"
        AdjudicationResult.model_validate({"required_checks": [{**base, "bonus_dice": 1}]})
    with pytest.raises(ValidationError):  # top-level extra="forbid"
        AdjudicationResult.model_validate({"required_checks": [], "oops": 1})


MUTATION_SAMPLES = [
    {"type": "hp_delta", "target_id": "char_1", "delta": -3, "vfx": "trap", "reason": "Poisoned needle"},
    {"type": "entity_hp_delta", "entity_id": "ent_1", "delta": -6, "vfx": "slash", "reason": "Kael's shortsword"},
    {"type": "entity_move", "entity_id": "ent_1", "to_x": 6, "to_y": 4, "reason": "retreat"},
    {"type": "interactable_update", "interactable_id": "obj_1", "new_state": "looted", "vfx": "loot"},
    {"type": "inventory_add", "target_id": "char_1", "item": {"name": "Potion of Healing", "qty": 1, "tags": ["consumable"]}},
    {"type": "npc_disposition", "npc_id": "npc_1", "character_id": "char_1", "delta": -20, "new_fact": "Caught picking locks"},
    {"type": "quest_advance", "quest_id": "quest_1", "new_stage_id": "stage_2b", "status": "active"},
    {"type": "clock_tick", "clock_id": "clock_1", "delta": 1, "reason": "Combat noise"},
    {"type": "world_environment", "time_of_day": "dusk", "weather": "rain", "mood": "combat"},
    {"type": "move_party", "location_id": "loc_1"},
]


@pytest.mark.parametrize("mutation", MUTATION_SAMPLES, ids=[m["type"] for m in MUTATION_SAMPLES])
def test_each_mutation_type_parses(mutation: dict) -> None:
    result = AdjudicationResult.model_validate({"immediate_mutations": [mutation]})
    assert len(result.immediate_mutations) == 1


def test_mutation_discriminator_rejects_unknown_and_mismatched() -> None:
    with pytest.raises(ValidationError):  # unknown mutation type
        AdjudicationResult.model_validate({"immediate_mutations": [{"type": "teleport_party"}]})
    with pytest.raises(ValidationError):  # right discriminator, wrong fields
        AdjudicationResult.model_validate(
            {"immediate_mutations": [{"type": "hp_delta", "entity_id": "ent_1"}]}
        )


def test_mutation_bounds() -> None:
    # npc_disposition clamps -100..+100
    with pytest.raises(ValidationError):
        AdjudicationResult.model_validate(
            {"immediate_mutations": [{"type": "npc_disposition", "npc_id": "n", "delta": -101}]}
        )
    AdjudicationResult.model_validate(
        {"immediate_mutations": [{"type": "npc_disposition", "npc_id": "n", "delta": 100}]}
    )
    # clock_tick clamps -20..+20
    with pytest.raises(ValidationError):
        AdjudicationResult.model_validate(
            {"immediate_mutations": [{"type": "clock_tick", "clock_id": "c", "delta": 21}]}
        )
    # entity_move coordinates are unsigned
    with pytest.raises(ValidationError):
        AdjudicationResult.model_validate(
            {"immediate_mutations": [{"type": "entity_move", "entity_id": "e", "to_x": -1, "to_y": 0}]}
        )
    # world_environment needs at least one field
    with pytest.raises(ValidationError):
        AdjudicationResult.model_validate({"immediate_mutations": [{"type": "world_environment"}]})
    AdjudicationResult.model_validate(
        {"immediate_mutations": [{"type": "world_environment", "mood": "combat"}]}
    )
    # inventory qty bounds
    with pytest.raises(ValidationError):
        AdjudicationResult.model_validate(
            {"immediate_mutations": [{"type": "inventory_add", "target_id": "t", "item": {"name": "x", "qty": 0}}]}
        )


# ---------------------------------------------------------------------------
# Pass 0 — worldgen (strict counts + graph integrity)
# ---------------------------------------------------------------------------


def _faction(i: int) -> dict:
    return {"name": f"Faction {i}", "goal": f"Goal {i}"}


def _location(i: int, connected: list[int] | None = None) -> dict:
    return {
        "name": f"Location {i}",
        "region": "The Drowned Coast",
        "biome": "urban",
        "mood": "tense",
        "backdrop_id": f"backdrop_{i}",
        "description": "A location description.",
        "connected_location_indices": connected if connected is not None else [],
    }


def _worldgen_0a(factions: int = 3, locations: int = 5, connected: list[int] | None = None) -> dict:
    return {
        "title": "The Sunken King",
        "setting_summary": "A flooded port city slowly reclaimed by the sea and its gods.",
        "gm_secret_plot": "The harbor master is a avatar of the drowned king.",
        "factions": [_faction(i) for i in range(factions)],
        "locations": [_location(i, connected) for i in range(locations)],
    }


def test_worldgen_0a_valid() -> None:
    gen = WorldGen0A.model_validate(_worldgen_0a())
    assert len(gen.factions) == 3 and len(gen.locations) == 5
    assert gen.gm_secret_plot  # server-only field present on the LLM contract


def test_worldgen_0a_count_violations() -> None:
    with pytest.raises(ValidationError):  # 4 factions
        WorldGen0A.model_validate(_worldgen_0a(factions=4))
    with pytest.raises(ValidationError):  # 2 factions
        WorldGen0A.model_validate(_worldgen_0a(factions=2))
    with pytest.raises(ValidationError):  # 4 locations
        WorldGen0A.model_validate(_worldgen_0a(locations=4))


def test_worldgen_0a_location_index_violation() -> None:
    with pytest.raises(ValidationError):  # index 5 out of [0, 5)
        WorldGen0A.model_validate(_worldgen_0a(connected=[5]))
    WorldGen0A.model_validate(_worldgen_0a(connected=[0, 4]))  # in range: ok


def _npc(i: int, **overrides: object) -> dict:
    npc = {"name": f"Npc {i}", "role": "keeper", "personality": "guarded but warm"}
    npc.update(overrides)
    return npc


def _quest(quest_type: str, title: str, transition: str | None = None, stages: int = 2) -> dict:
    stage_list = [
        {"stage_id": f"stage_{j}", "title": f"Stage {j}", "description": "Do the thing."}
        for j in range(stages)
    ]
    if transition is not None:
        stage_list[0]["on_success_stage"] = transition
    return {
        "title": title,
        "quest_type": quest_type,
        "summary": "A short quest summary.",
        "stages": stage_list,
        "reward_text": "50 gp",
    }


def _worldgen_0b(npcs: int = 6, quests: list[dict] | None = None) -> dict:
    if quests is None:
        quests = [_quest("main", "The Sunken King"), _quest("side", "Rats in the Hold"), _quest("side", "Lost Ledger")]
    return {"npcs": [_npc(i) for i in range(npcs)], "quests": quests}


def test_worldgen_0b_valid_counts() -> None:
    assert len(WorldGen0B.model_validate(_worldgen_0b(npcs=6)).npcs) == 6
    assert len(WorldGen0B.model_validate(_worldgen_0b(npcs=8)).npcs) == 8  # 7 would also be ok; 6-8 allowed


def test_worldgen_0b_npc_count_violations() -> None:
    with pytest.raises(ValidationError):  # 9 NPCs
        WorldGen0B.model_validate(_worldgen_0b(npcs=9))
    with pytest.raises(ValidationError):  # 5 NPCs
        WorldGen0B.model_validate(_worldgen_0b(npcs=5))


def test_worldgen_0b_quest_violations() -> None:
    with pytest.raises(ValidationError):  # 2 quests
        WorldGen0B.model_validate(_worldgen_0b(quests=[_quest("main", "A"), _quest("side", "B")]))
    with pytest.raises(ValidationError):  # 2 mains
        WorldGen0B.model_validate(
            _worldgen_0b(quests=[_quest("main", "A"), _quest("main", "B"), _quest("side", "C")])
        )
    with pytest.raises(ValidationError):  # 0 mains
        WorldGen0B.model_validate(
            _worldgen_0b(quests=[_quest("side", "A"), _quest("side", "B"), _quest("side", "C")])
        )


def test_worldgen_0b_bad_stage_transition_rejected() -> None:
    with pytest.raises(ValidationError):  # target not a stage of this quest
        WorldGen0B.model_validate(
            _worldgen_0b(
                quests=[
                    _quest("main", "A", transition="stage_99"),
                    _quest("side", "B"),
                    _quest("side", "C"),
                ]
            )
        )
    # valid self-consistent transition: ok
    WorldGen0B.model_validate(
        _worldgen_0b(
            quests=[
                _quest("main", "A", transition="stage_1"),
                _quest("side", "B"),
                _quest("side", "C"),
            ]
        )
    )


def test_worldgen_0b_npc_index_violations() -> None:
    with pytest.raises(ValidationError):  # faction_index 3 out of [0, 3)
        WorldGen0B.model_validate(_worldgen_0b(npcs=6)) if False else WorldGen0B.model_validate(
            {"npcs": [_npc(0, faction_index=3)] + [_npc(i) for i in range(1, 6)],
             "quests": _worldgen_0b()["quests"]}
        )
    with pytest.raises(ValidationError):  # location_index 5 out of [0, 5)
        WorldGen0B.model_validate(
            {"npcs": [_npc(0, location_index=5)] + [_npc(i) for i in range(1, 6)],
             "quests": _worldgen_0b()["quests"]}
        )


def _clock(i: int, **overrides: object) -> dict:
    clock = {"name": f"Clock {i}", "trigger_description": "When the clock fills, the riot starts."}
    clock.update(overrides)
    return clock


def _worldgen_0c(clocks: int = 3, narration: str | None = None) -> dict:
    if narration is None:
        narration = "Rain hammers the drowned streets as the party washes ashore..." + ("x" * 20)
    return {"clocks": [_clock(i) for i in range(clocks)], "opening_narration": narration}


def test_worldgen_0c_valid() -> None:
    gen = WorldGen0C.model_validate(_worldgen_0c())
    assert len(gen.clocks) == 3
    assert gen.clocks[0].segments_total == 6  # default


def test_worldgen_0c_violations() -> None:
    with pytest.raises(ValidationError):  # 2 clocks
        WorldGen0C.model_validate(_worldgen_0c(clocks=2))
    with pytest.raises(ValidationError):  # 4 clocks
        WorldGen0C.model_validate(_worldgen_0c(clocks=4))
    with pytest.raises(ValidationError):  # segments_total below bound
        WorldGen0C.model_validate(_worldgen_0c(clocks=3)) if False else WorldGen0C.model_validate(
            {"clocks": [_clock(0, segments_total=3), _clock(1), _clock(2)],
             "opening_narration": _worldgen_0c()["opening_narration"]}
        )
    with pytest.raises(ValidationError):  # opening narration too short
        WorldGen0C.model_validate(_worldgen_0c(narration="too short"))


# ---------------------------------------------------------------------------
# R3 boundary: gm_secret_plot lives ONLY on the server-side LLM contract
# ---------------------------------------------------------------------------


def test_gm_secret_plot_present_on_worldgen0a_absent_from_every_ws_model() -> None:
    assert "gm_secret_plot" in WorldGen0A.model_fields
    ws_models = set(C2S_MODELS.values()) | set(S2C_MODELS.values()) | set(SHARED_MODELS.values())
    for model in ws_models:
        assert "gm_secret_plot" not in model.model_fields, model.__name__
