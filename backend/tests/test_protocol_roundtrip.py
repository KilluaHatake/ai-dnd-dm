"""Roundtrip + shape tests for the frozen V0.2 WS contract (design §7).

Covers: valid sample for all 17 message types through the discriminated
envelope unions (validate → dump → re-validate → equal), the auth-handshake
wire shapes (decision D3), and the frozen negative cases: unknown/missing
discriminator, phase-2 ``skip_audio`` rejection (decision D5), and
extra-field tolerance (``extra="ignore"``).
"""

from __future__ import annotations

import pytest
from pydantic import TypeAdapter, ValidationError

from app.ws.protocol import (
    AUTH_TIMEOUT_SECONDS,
    C2S_MODELS,
    CLOSE_AUTH_FAILED,
    CLOSE_AUTH_REQUIRED,
    CLOSE_AUTH_TIMEOUT,
    CLOSE_REPLACED,
    PROTOCOL_VERSION,
    S2C_MODELS,
    AuthResultMessage,
    CLIENT_ENVELOPE,
    ProtocolError,
    SERVER_ENVELOPE,
    parse_c2s,
)

_C2S_ADAPTER: TypeAdapter = TypeAdapter(CLIENT_ENVELOPE)
_S2C_ADAPTER: TypeAdapter = TypeAdapter(SERVER_ENVELOPE)

_STATS = {"str": 10, "dex": 16, "con": 12, "int": 10, "wis": 8, "cha": 13}

C2S_SAMPLES: dict[str, dict] = {
    "auth": {"type": "auth", "role": "player", "player_token": "tok_rotated_1"},
    "create_character": {
        "type": "create_character",
        "name": "Kael",
        "race": "human",
        "char_class": "rogue",
        "stats": _STATS,
        "backstory": "Grew up picking pockets in the lower district.",
        "sprite_id": "rogue_red",
        "portrait_id": "kael",
    },
    "start_campaign": {
        "type": "start_campaign",
        "theme_prompt": "nautical horror in a flooded port city",
        "lore_pack_id": "crystal_squeeze",
    },
    "confirm_action": {
        "type": "confirm_action",
        "move_to": {"x": 3, "y": 4},
        "target_kind": "interactable",
        "target_id": "obj_1",
        "quick_action": "search",
        "text": "I search the iron chest carefully.",
        "is_whisper": True,
    },
    "submit_dice_roll": {"type": "submit_dice_roll", "check_id": "chk_1"},
    "narration_playback_done": {"type": "narration_playback_done", "turn_number": 3},
    "host_director_note": {"type": "host_director_note", "note": "Make the goblin leader panic."},
    "host_override": {"type": "host_override", "action": "rewind_last_turn"},
}

S2C_SAMPLES: dict[str, dict] = {
    "auth_result": {
        "type": "auth_result",
        "ok": True,
        "role": "player",
        "character_id": "char_1",
        "player_token": "tok_rotated_2",
    },
    "state_snapshot": {
        "type": "state_snapshot",
        "campaign": {
            "room_code": "ABCD12",
            "title": "The Sunken King",
            "setting_summary": "A flooded port city slowly reclaimed by the sea.",
            "tone": "gritty",
            "world_day": 3,
            "time_of_day": "dusk",
            "weather": "rain",
            "phase": "NARRATING",
            "turn_number": 4,
        },
        "location": {
            "location_id": "loc_1",
            "name": "Cellar Vault",
            "biome": "urban",
            "mood": "tense",
            "backdrop_id": "cellar",
        },
        "grid": {
            "tiles": [
                {"x": 0, "y": 0, "walkable": True, "revealed": True},
                {"x": 1, "y": 0, "walkable": False, "revealed": False},
            ],
            "entities": [
                {
                    "entity_id": "ent_1",
                    "name": "Goblin Snarer",
                    "kind": "enemy",
                    "x": 2,
                    "y": 2,
                    "hp_current": 7,
                    "hp_max": 7,
                    "sprite_id": "goblin",
                    "is_hostile": True,
                    "is_alive": True,
                    "is_hidden": False,
                }
            ],
            "interactables": [
                {"interactable_id": "obj_1", "name": "Iron chest", "state": "closed", "x": 5, "y": 4}
            ],
        },
        "party": [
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
                "stats": _STATS,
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
            }
        ],
    },
    "grid_update": {
        "type": "grid_update",
        "turn_number": 4,
        "token_moves": [{"entity_id": "ent_1", "path": [{"x": 2, "y": 2}, {"x": 3, "y": 2}]}],
        "revealed_tiles": [{"x": 3, "y": 2}, {"x": 3, "y": 3}],
        "interactables_updated": [{"interactable_id": "obj_1", "new_state": "looted"}],
        "reachable_tiles": [{"x": 1, "y": 1}, {"x": 2, "y": 1}],
    },
    "phase_changed": {
        "type": "phase_changed",
        "phase": "COLLECTING_ACTIONS",
        "turn_number": 4,
        "timer_seconds": 90,
    },
    "player_ready": {
        "type": "player_ready",
        "character_id": "char_1",
        "character_name": "Kael",
        "planned_move": {"x": 2, "y": 2},
        "ready_count": 1,
        "total_count": 2,
    },
    "dice_prompt": {
        "type": "dice_prompt",
        "checks": [
            {
                "check_id": "chk_1",
                "character_id": "char_1",
                "skill": "Sleight of Hand",
                "dc": 13,
                "reason": "Disarming the needle trap on the iron chest",
                "modifier": 5,
            }
        ],
    },
    "dice_result": {
        "type": "dice_result",
        "check_id": "chk_1",
        "character_id": "char_1",
        "natural_roll": 17,
        "modifier": 5,
        "total": 22,
        "dc": 13,
        "outcome": "success",
    },
    "narration_text_chunk": {
        "type": "narration_text_chunk",
        "turn_number": 4,
        "speaker": "GM",
        "portrait_id": None,
        "text_delta": "The chest creaks open, rust flaking off the lid...",
    },
    "state_delta_applied": {
        "type": "state_delta_applied",
        "badges": [
            {
                "label": "-3",
                "target_x": 3,
                "target_y": 4,
                "source_x": 3,
                "source_y": 4,
                "vfx": "trap",
            }
        ],
    },
}


def _roundtrip(adapter: TypeAdapter, wire: str, sample: dict) -> None:
    """validate → model_dump → re-validate → dumps must be identical."""
    first = adapter.validate_python(sample)
    assert type(first) is (C2S_MODELS if wire in C2S_MODELS else S2C_MODELS)[wire]
    dumped = first.model_dump(mode="json")
    second = adapter.validate_python(dumped)
    assert second.model_dump(mode="json") == dumped


@pytest.mark.parametrize("wire", sorted(C2S_SAMPLES))
def test_c2s_sample_roundtrips(wire: str) -> None:
    _roundtrip(_C2S_ADAPTER, wire, C2S_SAMPLES[wire])


@pytest.mark.parametrize("wire", sorted(S2C_SAMPLES))
def test_s2c_sample_roundtrips(wire: str) -> None:
    _roundtrip(_S2C_ADAPTER, wire, S2C_SAMPLES[wire])


def test_registry_covers_all_samples_and_counts() -> None:
    assert len(C2S_MODELS) == 8 and len(S2C_MODELS) == 9
    assert set(C2S_SAMPLES) == set(C2S_MODELS)
    assert set(S2C_SAMPLES) == set(S2C_MODELS)
    # every registry key equals its model's own `type` literal default
    for reg in (C2S_MODELS, S2C_MODELS):
        for wire, model in reg.items():
            assert model.model_fields["type"].default == wire


# ---------------------------------------------------------------------------
# Auth handshake wire shapes (decision D3)
# ---------------------------------------------------------------------------


def test_auth_message_role_token_shapes() -> None:
    host = parse_c2s({"type": "auth", "role": "host", "host_token": "ht_static"})
    assert host.role == "host" and host.host_token == "ht_static" and host.player_token is None
    player = parse_c2s({"type": "auth", "role": "player", "player_token": "pt_join"})
    assert player.role == "player" and player.player_token == "pt_join" and player.host_token is None


def test_auth_result_success_carries_rotated_token() -> None:
    ok = AuthResultMessage(ok=True, role="player", character_id="char_1", player_token="tok_rotated_new")
    assert ok.ok is True and ok.error is None and ok.player_token == "tok_rotated_new"


def test_auth_result_failure_shape() -> None:
    fail = AuthResultMessage(ok=False, error="invalid_token")
    assert fail.ok is False and fail.role is None and fail.character_id is None and fail.player_token is None


def test_frozen_constants() -> None:
    assert PROTOCOL_VERSION == 1
    assert AUTH_TIMEOUT_SECONDS == 10.0
    assert (CLOSE_AUTH_REQUIRED, CLOSE_AUTH_FAILED, CLOSE_AUTH_TIMEOUT, CLOSE_REPLACED) == (
        4401,
        4402,
        4408,
        4409,
    )


# ---------------------------------------------------------------------------
# Negatives
# ---------------------------------------------------------------------------


def test_unknown_type_rejected() -> None:
    with pytest.raises(ProtocolError):
        parse_c2s({"type": "teleport_party", "location_id": "loc_1"})


def test_missing_discriminator_rejected() -> None:
    with pytest.raises(ProtocolError):
        parse_c2s({"role": "host", "host_token": "ht"})


def test_phase2_skip_audio_rejected() -> None:
    # Decision D5: "skip_audio" is phase-2; the frozen v1 enum must reject it.
    with pytest.raises(ProtocolError):
        parse_c2s({"type": "host_override", "action": "skip_audio"})


def test_extra_unknown_fields_tolerated() -> None:
    msg = parse_c2s({**C2S_SAMPLES["auth"], "future_field_v2": {"nested": True}})
    assert msg.type == "auth"
    assert "future_field_v2" not in msg.model_dump()


def test_state_snapshot_forbids_extra_keys() -> None:
    # Structural R3 guard: splatting a secret column into a snapshot raises.
    with pytest.raises(ValidationError):
        _S2C_ADAPTER.validate_python({**S2C_SAMPLES["state_snapshot"], "gm_secret_plot": "x"})


def test_dice_roll_bounds() -> None:
    with pytest.raises(ValidationError):
        _S2C_ADAPTER.validate_python({**S2C_SAMPLES["dice_result"], "natural_roll": 21})
    with pytest.raises(ValidationError):
        _S2C_ADAPTER.validate_python({**S2C_SAMPLES["dice_result"], "natural_roll": 0})
