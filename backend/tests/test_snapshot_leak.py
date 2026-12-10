"""R3 leak tests: ``state_snapshot`` structurally cannot carry GM secrets.

Design decisions D7 / §7: a fake campaign row loaded with sentinel values for
every GM-facing column must produce a snapshot whose serialized form contains
neither the sentinel values nor the forbidden field names; the model itself
must have no such ``model_fields``; splat-construction must raise
(``extra="forbid"``); and ``filter_snapshot_for_player`` must drop hidden
entities.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from app.ws.protocol import StateSnapshotMessage
from app.ws.snapshot import build_state_snapshot, filter_snapshot_for_player

PLOT_SENTINEL = "PLOT_SENTINEL_XYZ"
NOTE_SENTINEL = "NOTE_SENTINEL_AAA"
ORACLE_SENTINEL = "ORACLE_SENTINEL_BBB"
TRIGGER_SENTINEL = "TRIGGER_SENTINEL_CCC"

FORBIDDEN_NAMES = {
    "gm_secret_plot",
    "pending_director_note",
    "oracle_seeds_json",
    "trigger_description",
}


def _fake_campaign() -> dict:
    """A campaigns row with every GM-facing column poisoned with sentinels."""
    return {
        # --- whitelisted, player-safe columns ---
        "room_code": "ABCD12",
        "title": "The Sunken King",
        "setting_summary": "A flooded port city.",
        "tone": "gritty",
        "world_day": 3,
        "time_of_day": "dusk",
        "weather": "rain",
        "phase": "NARRATING",
        "turn_number": 4,
        # --- GM-facing columns: must NEVER reach the wire ---
        "gm_secret_plot": PLOT_SENTINEL,
        "pending_director_note": NOTE_SENTINEL,
        "oracle_seeds_json": json.dumps({"seed": ORACLE_SENTINEL}),
    }


def _fake_rows() -> dict:
    return {
        "location": {
            "location_id": "loc_1",
            "name": "Cellar Vault",
            "biome": "urban",
            "mood": "tense",
            "backdrop_id": "cellar",
        },
        "grid_tiles": [{"x": 0, "y": 0, "walkable": True, "revealed": True}],
        "grid_entities": [
            {
                "entity_id": "ent_1",
                "name": "Visible Goblin",
                "kind": "enemy",
                "x": 2,
                "y": 2,
                "hp_current": 7,
                "hp_max": 7,
                "sprite_id": "goblin",
                "is_hostile": True,
                "is_alive": True,
                "is_hidden": False,
            },
            {
                "entity_id": "ent_2",
                "name": "Hidden Sniper",
                "kind": "enemy",
                "x": 9,
                "y": 9,
                "hp_current": 1,
                "hp_max": 1,
                "sprite_id": "sniper",
                "is_hostile": True,
                "is_alive": True,
                "is_hidden": True,
            },
        ],
        "interactables": [
            {"interactable_id": "obj_1", "name": "Iron chest", "state": "closed", "x": 5, "y": 4}
        ],
        "characters": [
            {
                "character_id": "char_1",
                "name": "Kael",
                "player_name": "alice",
                "race": "human",
                "char_class": "rogue",
                "level": 1,
                "hp_current": 9,
                "hp_max": 10,
                "armor_class": 15,
                "pos_x": 1,
                "pos_y": 1,
                "stats": {"str": 10, "dex": 16, "con": 12, "int": 10, "wis": 8, "cha": 13},
                "token_color": "#e0573c",
                "sprite_id": "rogue_red",
                "portrait_id": "kael",
                "conditions": [],
                "is_alive": True,
            }
        ],
        "quests": [
            {
                "quest_id": "quest_1",
                "title": "The Sunken King",
                "quest_type": "main",
                "status": "active",
                "current_stage_id": "stage_2",
            }
        ],
        "world_clocks": [
            {
                "clock_id": "clock_1",
                "name": "Riot in the Fish District",
                "segments_filled": 2,
                "segments_total": 6,
                "is_triggered": False,
                "trigger_description": TRIGGER_SENTINEL,  # GM-facing: never read
            }
        ],
    }


def _build() -> StateSnapshotMessage:
    rows = _fake_rows()
    return build_state_snapshot(campaign=_fake_campaign(), **rows)


def _walk_strings(node):
    """Yield every string anywhere in a JSON-ish structure (recursive walk)."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield key
            yield from _walk_strings(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_strings(item)


def test_snapshot_json_contains_no_sentinels_or_forbidden_names() -> None:
    dumped = _build().model_dump_json()
    for sentinel in (PLOT_SENTINEL, NOTE_SENTINEL, ORACLE_SENTINEL, TRIGGER_SENTINEL):
        assert sentinel not in dumped
    parsed = json.loads(dumped)
    for text in _walk_strings(parsed):
        for forbidden in FORBIDDEN_NAMES:
            assert forbidden not in text


def test_state_snapshot_model_has_no_forbidden_fields() -> None:
    assert not FORBIDDEN_NAMES & set(StateSnapshotMessage.model_fields)
    # also absent from every nested WS model reachable from the snapshot
    from app.ws.protocol import SHARED_MODELS

    for name, model in SHARED_MODELS.items():
        assert not FORBIDDEN_NAMES & set(model.model_fields), name


def test_splat_construction_with_secret_raises() -> None:
    # extra="forbid": an accidental `StateSnapshotMessage(**row_splat)`-style
    # construction that includes a secret column must raise, not leak.
    valid = _build().model_dump()
    with pytest.raises(ValidationError):
        StateSnapshotMessage(**valid, gm_secret_plot=PLOT_SENTINEL)
    with pytest.raises(ValidationError):
        StateSnapshotMessage(**valid, pending_director_note=NOTE_SENTINEL)


def test_filter_snapshot_for_player_drops_hidden_entities() -> None:
    snap = _build()
    assert [e.name for e in snap.grid.entities] == ["Visible Goblin", "Hidden Sniper"]

    player_snap = filter_snapshot_for_player(snap)
    assert [e.name for e in player_snap.grid.entities] == ["Visible Goblin"]
    # everything else is untouched, and the original snapshot is not mutated
    assert player_snap.campaign == snap.campaign
    assert player_snap.grid.tiles == snap.grid.tiles
    assert player_snap.grid.interactables == snap.grid.interactables
    assert len(snap.grid.entities) == 2


def test_filter_snapshot_for_player_handles_null_grid() -> None:
    snap = build_state_snapshot(
        campaign=_fake_campaign(),
        location=None,
        grid_tiles=[],
        grid_entities=[],
        interactables=[],
        characters=[],
        quests=[],
        world_clocks=[],
    )
    assert snap.grid is None
    assert filter_snapshot_for_player(snap).grid is None
