"""V5/M4 GATE — turn state machine + time machine (plan §8, REVIEW §4bis P3).

The full turn cycle runs against a throwaway ``campaigns.db`` under ``tmp_path``
with the deterministic :class:`~app.ai.llm_seam.FakeLLMClient` (NO network, NO
real LLM — V7 swaps in the slot-aware client behind the same protocol).

Coverage (task V5 item 7):
  * full 2-player turn cycle: collect → adjudicate → roll → resolve → commit
  * worldgen persistence (Pass 0 seam → DB)
  * rewind: exact HP/coords/clock/quest/turn restore + receipt/embedding cleanup
  * rewind fault injection mid-restore → atomic, no partial state (R5)
  * regenerate: same player actions, NEW adjudication
  * machine-level non-leak: every emitted frame is free of GM-only keys/values
  * dead-NPC guard, dead-character guard, HP clamps through the flow
  * clock fires mid-turn → trigger_description reaches the narration
  * crit-fail twist from the (seed-injectable) V3 oracles
  * long rest: heals living only, world_day+1, morning, fresh weather, clocks
  * director note: stored, consumed by Pass 1, cleared, never emitted
  * phase guards, force_end_input, pause, narration_playback_done
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

import pytest
import pytest_asyncio

from app.ai.llm_seam import FakeLLMClient
from app.ai.schemas import (
    AdjudicationResult,
    ClockTickMutation,
    EntityMoveMutation,
    HpDeltaMutation,
    InventoryAddMutation,
    ItemSpec,
    MovePartyMutation,
    NpcDispositionMutation,
    PostRollGuidance,
    QuestAdvanceMutation,
    RequiredCheck,
    WorldEnvironmentMutation,
)
from app.content import oracles
from app.db import database, repositories as repos
from app.engine import grid as grid_mod
from app.engine.state_machine import (
    _LockedAction,
    CharacterNotFoundError,
    InvalidPhaseError,
    TurnStateMachine,
)
from app.ws.protocol import (
    DicePromptMessage,
    DiceResultMessage,
    GridUpdateMessage,
    NarrationTextChunkMessage,
    PhaseChangedMessage,
    PlayerReadyMessage,
    StateDeltaAppliedMessage,
)

PLOT_SENTINEL = "PLOT_SENTINEL_XYZ"
NOTE_SENTINEL = "NOTE_SENTINEL_XYZ"
TWIST_SENTINEL = "TWIST_SENTINEL_XYZ"

#: Connections opened by :func:`_make_env`; the autouse fixture below closes
#: them in teardown. aiosqlite >=0.22 spawns NON-daemon worker threads, so a
#: connection left open hangs interpreter exit AFTER the pytest summary.
_OPEN_CONNS: list[Any] = []


@pytest_asyncio.fixture(autouse=True)
async def _close_campaign_conns():
    """Close every throwaway ``campaigns.db`` a test opened (exit hygiene)."""
    yield
    for conn in _OPEN_CONNS:
        try:
            await conn.close()
        except Exception:  # pragma: no cover — best-effort teardown
            pass
    _OPEN_CONNS.clear()

FORBIDDEN_KEYS = (
    "gm_secret_plot",
    "pending_director_note",
    "oracle_seeds_json",
    "oracle_seeds",
    "host_token_hash",
    "player_token",
    "trigger_description",
    "secrets",
)


# ---------------------------------------------------------------------------
# test doubles
# ---------------------------------------------------------------------------


class FixedRng:
    """Deterministic d20 source (the NORMATIVE default stays secrets-backed —
    injection is the test/replay seam, REVIEW §5)."""

    def __init__(self, value: int) -> None:
        self.value = value

    def randint(self, _lo: int, _hi: int) -> int:
        return self.value


class FixedChoice:
    """Deterministic ``rng.choice`` source (weather)."""

    def __init__(self, value: str) -> None:
        self.value = value

    def choice(self, seq: Any) -> str:
        return self.value


@dataclass
class RecordingSink:
    """TurnSink that records every frame instead of broadcasting."""

    frames: list[Any] = field(default_factory=list)
    grid_updates: list[tuple[GridUpdateMessage, dict]] = field(default_factory=list)
    snapshot_calls: int = 0

    async def emit_all(self, message: Any) -> None:
        self.frames.append(message)

    async def emit_grid_update(self, update: GridUpdateMessage, *, reachable: Any) -> None:
        self.grid_updates.append((update, dict(reachable)))

    async def emit_snapshot(self) -> None:
        self.snapshot_calls += 1

    # -- query helpers ----------------------------------------------------------

    def of_type(self, model: type) -> list[Any]:
        return [f for f in self.frames if isinstance(f, model)]

    def phases(self) -> list[str]:
        return [f.phase for f in self.of_type(PhaseChangedMessage)]

    def narration_text(self) -> str:
        return " ".join(f.text_delta for f in self.of_type(NarrationTextChunkMessage))


@dataclass
class Env:
    conn: Any
    machine: TurnStateMachine
    sink: RecordingSink
    llm: Any
    campaign_id: str
    char1: str
    char2: str


async def _make_env(tmp_path, *, llm=None, dice_rng=None, weather_rng=None,
                    oracle_roller=None) -> Env:
    conn = await database.init_campaigns_db(tmp_path / "campaigns.db")
    _OPEN_CONNS.append(conn)
    campaign_id = "camp_v5"
    await repos.create_campaign(
        conn, id=campaign_id, room_code="ROOMV5", title="Pre-world",
        setting_summary="pending", gm_secret_plot="",
    )
    sink = RecordingSink()
    machine = TurnStateMachine(
        conn,
        campaign_id=campaign_id,
        sink=sink,
        llm=llm or FakeLLMClient(),
        dice_rng=dice_rng,
        weather_rng=weather_rng,
        oracle_roller=oracle_roller,
    )
    # Two characters through the real LOBBY path (also exercises add_character).
    await machine.add_character(
        character_id="char1", player_token="tok1", player_name="Ada",
        name="Kael", race="Human", char_class="Rogue",
        stats={"str": 16, "dex": 14, "con": 13, "int": 10, "wis": 12, "cha": 8},
        backstory="Swore vengeance at the drowned ford.",
    )
    await machine.add_character(
        character_id="char2", player_token="tok2", player_name="Bo",
        name="Bora", race="Elf", char_class="Fighter",
        stats={"str": 10, "dex": 12, "con": 14, "int": 13, "wis": 10, "cha": 15},
        backstory="Owes the market a debt.",
    )
    return Env(conn=conn, machine=machine, sink=sink, llm=machine.llm,
               campaign_id=campaign_id, char1="char1", char2="char2")


async def _worldgen(env: Env) -> None:
    await env.machine.start_campaign()


def _twist_roller() -> oracles.OracleRoller:
    table = oracles.OracleTable(
        id="twist_table", category="twist", name="Test Twists",
        entries=(oracles.OracleEntry(label=TWIST_SENTINEL, weight=1),),
    )
    return oracles.OracleRoller([table], seed=7)


async def _location_row(env: Env) -> dict[str, Any]:
    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    return await repos.get_location(env.conn, campaign["current_location_id"])


async def _neutralize_hazards(env: Env) -> None:
    """Make movement deterministic for the cycle tests: no hidden ambushers,
    no armed traps (white-box test hygiene — the generator places both)."""
    loc = await _location_row(env)
    for item in loc["interactables"]:
        if item.get("kind") == "trap":
            item["state"] = "disarmed"
            item["is_hidden"] = False
    await repos.update_location(env.conn, loc["location_id"], interactables=loc["interactables"])
    await env.conn.execute("UPDATE grid_entities SET is_hidden = 0")


async def _pick_move_target(env: Env, character_id: str) -> tuple[int, int]:
    """A reachable tile 1–2 steps from the character (post-neutralization).

    Occupancy matches the engine's resolution model: ``resolve_player_movement``
    pre-claims EVERY order's start tile (its ``claimed`` set), so a target
    equal to another LIVING character's spawn is rejected ``rejected_occupied``
    at resolution. Excluding party tiles keeps the pick committable on any
    layout — root cause of the V7 (1,4)-vs-(1,3) flake (the secrets-backed
    worldgen seed made the collision layout-dependent).
    """
    loc = await _location_row(env)
    char = await repos.get_character(env.conn, character_id)
    grid = await env.machine._load_grid(loc)  # white-box: same loader the machine uses
    reachable = grid_mod.get_reachable_tiles(
        grid, (char["pos_x"], char["pos_y"]), char["move_range"]
    )
    start = (char["pos_x"], char["pos_y"])
    party = await env.machine._living_characters()
    occupied = grid.living_entity_tiles() | (
        {(int(c["pos_x"]), int(c["pos_y"])) for c in party} - {start}
    )
    candidates = sorted(p for p in reachable if p != start and p not in occupied)
    assert candidates, "grid must offer at least one free move"
    return candidates[0]


async def _confirm(
    env: Env, character_id: str, move_to: tuple[int, int] | None = None, text: str | None = None
) -> None:
    action = _LockedAction(
        character_id=character_id,
        move_to=move_to,
        text=text or f"{character_id} acts",
    )
    assert await env.machine.submit_action(character_id, action) is True


def _script_no_checks(mutations: list[Any] | None = None) -> AdjudicationResult:
    return AdjudicationResult(immediate_mutations=mutations or [], new_world_facts=["fact"])


def _script_check_and_mutations(char_id: str, clock_id: str) -> AdjudicationResult:
    return AdjudicationResult(
        required_checks=[
            RequiredCheck(check_id="chk_1", character_id=char_id, ability="WIS",
                          skill="Insight", dc=13, reason="Sense the danger"),
        ],
        immediate_mutations=[
            HpDeltaMutation(target_id=char_id, delta=-3, vfx=None, reason="scrape"),
            ClockTickMutation(clock_id=clock_id, delta=1, reason="noise"),
        ],
        post_roll_guidance=PostRollGuidance(on_success="Clear.", on_failure="Chill."),
        new_world_facts=["fact"],
    )


async def _first_clock_id(env: Env) -> str:
    clocks = await repos.list_world_clocks(env.conn, env.campaign_id)
    return str(clocks[0]["clock_id"])


# ---------------------------------------------------------------------------
# worldgen
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_worldgen_persists_full_world(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)

    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["title"] == "The Shattered Crown"
    assert campaign["gm_secret_plot"]  # server-only, stored (never on the wire)
    assert campaign["phase"] == "COLLECTING_ACTIONS"
    assert campaign["turn_number"] == 0
    seeds = campaign["oracle_seeds"]
    assert isinstance(seeds.get("datasworn_seed"), int)

    factions = await repos.list_factions(env.conn, env.campaign_id)
    assert len(factions) == 3
    locs = await repos._fetch_all(
        env.conn, "SELECT * FROM locations WHERE campaign_id = ? ORDER BY rowid",
        (env.campaign_id,),
    )
    assert len(locs) == 5
    npcs = await repos.list_npcs(env.conn, env.campaign_id)
    assert 6 <= len(npcs) <= 8
    quests = await repos.list_quests(env.conn, env.campaign_id)
    assert len(quests) == 3
    assert sum(1 for q in quests if q["quest_type"] == "main") == 1
    clocks = await repos.list_world_clocks(env.conn, env.campaign_id)
    assert len(clocks) == 3

    loc0 = locs[0]
    tiles = json.loads(loc0["grid_tiles_json"])
    assert len(tiles) == loc0["grid_width"] * loc0["grid_height"]
    entities = await repos.list_grid_entities(env.conn, loc0["id"])
    assert entities, "starting grid must carry tokens"
    # V2→V1 flag: placeholder entity ids were re-keyed to UUIDs.
    assert all(not e["entity_id"].startswith("ent_") for e in entities)

    # Characters stand on the generator's spawns; opening FoW revealed around them.
    state_flags = json.loads(loc0["state_flags_json"])
    fow = state_flags.get("fow_revealed", {})
    assert "char1" in fow and "char2" in fow
    char1 = await repos.get_character(env.conn, "char1")
    assert f"{char1['pos_x']},{char1['pos_y']}" in fow["char1"]

    # Opening narration streamed + collection opened.
    assert "Cold rain needles the Sunken Crypt" in env.sink.narration_text()
    assert env.sink.phases() == [
        "WORLD_GEN", "NARRATING", "COLLECTING_ACTIONS",
    ]
    assert env.sink.snapshot_calls >= 1


class _WorldgenFailLLM(FakeLLMClient):
    """FakeLLMClient whose worldgen raises while ``fail`` is set (V9 gate)."""

    def __init__(self) -> None:
        super().__init__()
        self.fail = True

    async def generate_worldgen(self, context, *, thinking="default"):
        self.worldgen_calls.append(context)
        if self.fail:
            raise RuntimeError("strata: slot lease expired")
        return await super().generate_worldgen(context, thinking=thinking)


async def _count_rows(conn, table: str, campaign_id: str) -> int:
    rows = await repos._fetch_all(
        conn, f"SELECT COUNT(*) AS n FROM {table} WHERE campaign_id = ?", (campaign_id,)
    )
    return int(rows[0]["n"])


@pytest.mark.asyncio
async def test_worldgen_llm_failure_reverts_to_lobby_and_allows_retry(tmp_path):
    """V9 (V7 flag): a failed worldgen LLM call must not strand the campaign
    in WORLD_GEN — the phase reverts to LOBBY and no world rows are written,
    so the host can retry start_campaign."""
    llm = _WorldgenFailLLM()
    env = await _make_env(tmp_path, llm=llm)
    with pytest.raises(RuntimeError, match="slot lease expired"):
        await env.machine.start_campaign()

    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["phase"] == "LOBBY"
    assert campaign["title"] == "Pre-world"  # untouched
    for table in ("factions", "locations", "grid_entities", "npcs", "quests", "world_clocks"):
        assert await _count_rows(env.conn, table, env.campaign_id) == 0

    # Retry after the seam recovers: worldgen completes normally.
    llm.fail = False
    await env.machine.start_campaign()
    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["phase"] == "COLLECTING_ACTIONS"
    assert campaign["title"] == "The Shattered Crown"
    assert await _count_rows(env.conn, "factions", env.campaign_id) == 3


@pytest.mark.asyncio
async def test_worldgen_persistence_failure_rolls_back_cleanly(tmp_path, monkeypatch):
    """V9 (V7 flag): worldgen persistence is transactional — a mid-write DB
    failure ROLLBACKs every world row (no partial factions/locations/grid) and
    the phase reverts to LOBBY, so retry starts from a clean campaign."""
    env = await _make_env(tmp_path)
    real_create_faction = repos.create_faction
    calls = {"n": 0}

    async def flaky(conn, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("disk I/O error")
        return await real_create_faction(conn, **kwargs)

    monkeypatch.setattr(repos, "create_faction", flaky)
    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        await env.machine.start_campaign()

    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["phase"] == "LOBBY"
    assert campaign["title"] == "Pre-world"  # title write rolled back too
    for table in ("factions", "locations", "grid_entities", "npcs", "quests", "world_clocks"):
        assert await _count_rows(env.conn, table, env.campaign_id) == 0

    # Retry with the DB healthy: full worldgen, exactly one set of rows.
    monkeypatch.undo()
    await env.machine.start_campaign()
    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["phase"] == "COLLECTING_ACTIONS"
    assert await _count_rows(env.conn, "factions", env.campaign_id) == 3
    assert await _count_rows(env.conn, "locations", env.campaign_id) == 5


@pytest.mark.asyncio
async def test_opening_grid_update_carries_reachables(tmp_path):
    """V8 (V6b gap #1): worldgen must close with an opening ``grid_update``
    carrying each player's reachable tiles. Turn resolution is the ONLY other
    ``grid_update`` source — without this the FIRST collection window has no
    move highlights, so move is unplayable on phones until turn 1 resolves."""
    env = await _make_env(tmp_path)
    await _worldgen(env)

    # Exactly one grid_update by now: the opening one (nothing resolved yet).
    assert env.sink.grid_updates, "opening grid_update must be emitted after worldgen"
    assert len(env.sink.grid_updates) == 1
    update, reachable = env.sink.grid_updates[0]
    assert update.turn_number == 0
    # Pure reachability frame: no moves/reveals/interactables happened yet.
    assert update.token_moves == []
    assert update.revealed_tiles == []
    assert update.interactables_updated == []

    # Every living player gets their OWN reachable set (hub personalization
    # keys off character_id), non-empty, and spawn included (BFS start).
    assert set(reachable) == {env.char1, env.char2}
    for char_id, tiles in reachable.items():
        char = await repos.get_character(env.conn, char_id)
        points = {(p.x, p.y) for p in tiles}
        assert len(points) >= 2, f"{char_id}: first window needs real move options"
        assert (int(char["pos_x"]), int(char["pos_y"])) in points

    # The frame is engine-consistent: same BFS the turn resolution uses.
    loc = await _location_row(env)
    grid = await env.machine._load_grid(loc)
    for char_id, tiles in reachable.items():
        char = await repos.get_character(env.conn, char_id)
        expected = grid_mod.get_reachable_tiles(
            grid, (int(char["pos_x"]), int(char["pos_y"])), int(char["move_range"])
        )
        assert {(p.x, p.y) for p in tiles} == expected


# ---------------------------------------------------------------------------
# THE full turn cycle (2 players)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_full_turn_cycle_two_players(tmp_path):
    env = await _make_env(tmp_path, dice_rng=FixedRng(15))
    await _worldgen(env)
    await _neutralize_hazards(env)

    clock_id = await _first_clock_id(env)
    env.llm._adjudications = [_script_check_and_mutations(env.char1, clock_id)]

    target = await _pick_move_target(env, env.char1)
    char1_before = await repos.get_character(env.conn, env.char1)
    char2_before = await repos.get_character(env.conn, env.char2)

    await _confirm(env, env.char1, move_to=target)
    assert env.sink.of_type(PlayerReadyMessage)[0].ready_count == 1
    await _confirm(env, env.char2)  # triggers adjudication (all living ready)
    # The prompted player rolls (frozen protocol: submit_dice_roll is THE roll
    # path — see test_dice_roll_requires_prompted_character; FixedRng(15)
    # injected → deterministic natural 15).
    assert await env.machine.submit_dice_roll(env.char1, "chk_1") is True

    # Phase walk: collect → adjudicate → dice → resolve → narrate → collect.
    assert env.sink.phases() == [
        "WORLD_GEN", "NARRATING", "COLLECTING_ACTIONS",
        "ADJUDICATING", "ROLLING_DICE", "RESOLVING", "NARRATING", "COLLECTING_ACTIONS",
    ]

    # Dice frames (secrets-default overridden by the injected FixedRng(15)).
    prompts = env.sink.of_type(DicePromptMessage)
    assert len(prompts) == 1
    check = prompts[0].checks[0]
    assert check.character_id == env.char1
    assert check.skill == "Insight" and check.dc == 13
    results = env.sink.of_type(DiceResultMessage)
    assert len(results) == 1
    assert results[0].natural_roll == 15
    assert results[0].outcome in {"success", "critical_success"}

    # Movement committed (no hazards → full path walked).
    char1_after = await repos.get_character(env.conn, env.char1)
    assert (char1_after["pos_x"], char1_after["pos_y"]) == target
    # char2 passed — position untouched.
    char2_after = await repos.get_character(env.conn, env.char2)
    assert (char2_after["pos_x"], char2_after["pos_y"]) == (char2_before["pos_x"], char2_before["pos_y"])

    # Mutations committed through rules.py: HP clamped, clock ticked.
    assert char1_after["hp_current"] == char1_before["hp_current"] - 3
    clocks = {c["clock_id"]: c for c in await repos.list_world_clocks(env.conn, env.campaign_id)}
    assert clocks[clock_id]["segments_filled"] == 1
    assert clocks[clock_id]["is_triggered"] is False

    # Turn committed: current_turn bumped, receipt holds actions/rolls/mutations.
    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["turn_number"] == 1
    last = await repos.get_last_turn(env.conn, env.campaign_id)
    assert last is not None and last["turn_number"] == 1
    assert len(last["player_actions"]) == 2
    assert len(last["dice_rolls"]) == 1
    assert len(last["mutations"]) == 2
    assert all(m["status"] == "applied" for m in last["mutations"])
    assert last["gm_narration"]

    # grid_update: char1's walked path + revealed fog + per-player reachable.
    assert env.sink.grid_updates, "grid_update must be emitted at RESOLVING"
    update, reachable = env.sink.grid_updates[-1]
    assert update.turn_number == 1
    move_ids = {m.entity_id for m in update.token_moves}
    assert env.char1 in move_ids
    path = next(m.path for m in update.token_moves if m.entity_id == env.char1)
    assert (path[-1].x, path[-1].y) == target
    assert update.revealed_tiles, "walking reveals fog"
    assert env.char1 in reachable and env.char2 in reachable

    # FoW persisted via FoWState.to_state_flags() → locations.state_flags_json.
    loc = await _location_row(env)
    # get_location returns the PARSED shape (state_flags dict ← state_flags_json).
    assert env.char1 in loc["state_flags"]["fow_revealed"]

    # Delta badges for the committed HP mutation.
    deltas = env.sink.of_type(StateDeltaAppliedMessage)
    assert deltas and any("-3 HP" == b.label for b in deltas[0].badges)

    # Snapshot re-emitted after the turn (reconnect catch-up path).
    assert env.sink.snapshot_calls >= 2


@pytest.mark.asyncio
async def test_move_target_picker_respects_party_claims(tmp_path):
    """V9 flake root-cause guard (V7 flag): the picker must exclude party
    spawn tiles, because ``resolve_player_movement`` pre-claims every order's
    start tile and rejects a destination landed on there. Pre-fix, a target
    equal to char2's spawn was rejected ``rejected_occupied`` → char1 stuck at
    spawn (the intermittent (1,4)-vs-(1,3) failure; layout-dependent because
    the worldgen seed is secrets-backed)."""
    env = await _make_env(tmp_path)
    await _worldgen(env)
    await _neutralize_hazards(env)

    first = await _pick_move_target(env, env.char1)
    # Force the collision layout: park char2 exactly on the tile the picker
    # would choose (walkable + reachable by construction).
    await repos.update_character_position(env.conn, env.char2, first[0], first[1])

    target = await _pick_move_target(env, env.char1)
    assert target != first, "picker must avoid party-claimed tiles"

    # The turn then commits: char1 walks to the new pick; char2 held.
    env.llm._adjudications = [_script_no_checks([])]
    await _confirm(env, env.char1, move_to=target)
    await _confirm(env, env.char2)
    char1_after = await repos.get_character(env.conn, env.char1)
    assert (char1_after["pos_x"], char1_after["pos_y"]) == target


@pytest.mark.asyncio
async def test_turn_without_checks_skips_rolling_dice(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)
    env.llm._adjudications = [_script_no_checks()]
    await _confirm(env, env.char1)
    await _confirm(env, env.char2)
    assert "ROLLING_DICE" not in env.sink.phases()
    assert env.sink.phases()[-4:] == ["ADJUDICATING", "RESOLVING", "NARRATING", "COLLECTING_ACTIONS"]


# ---------------------------------------------------------------------------
# time machine: rewind (exact restore) + atomicity under fault injection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rewind_restores_exact_state(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)
    clock_id = await _first_clock_id(env)
    await repos.update_world_clock(env.conn, clock_id, segments_filled=5)

    char1_before = await repos.get_character(env.conn, env.char1)
    env.llm._adjudications = [
        _script_no_checks([
            HpDeltaMutation(target_id=env.char1, delta=-5, vfx=None, reason="trap"),
            ClockTickMutation(clock_id=clock_id, delta=1, reason="noise"),
        ])
    ]
    await repos.add_memory_embedding(
        env.conn, campaign_id=env.campaign_id, source_type="narration",
        source_id="turn1", content="mem", embedding=b"\x00", turn_number=1,
    )

    await _confirm(env, env.char1)
    await _confirm(env, env.char2)
    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["turn_number"] == 1
    char1_mid = await repos.get_character(env.conn, env.char1)
    assert char1_mid["hp_current"] == char1_before["hp_max"] - 5
    clock_mid = await repos.get_world_clock(env.conn, clock_id)
    assert clock_mid["segments_filled"] == 6 and clock_mid["is_triggered"] is True

    # REWIND: everything back to the pre-turn receipt.
    assert await env.machine.rewind_last_turn() is True

    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["turn_number"] == 0
    assert campaign["phase"] == "COLLECTING_ACTIONS"
    char1_after = await repos.get_character(env.conn, env.char1)
    assert char1_after["hp_current"] == char1_before["hp_max"]
    assert (char1_after["pos_x"], char1_after["pos_y"]) == (
        char1_before["pos_x"], char1_before["pos_y"]
    )
    clock_after = await repos.get_world_clock(env.conn, clock_id)
    assert clock_after["segments_filled"] == 5 and clock_after["is_triggered"] is False
    assert await repos.get_last_turn(env.conn, env.campaign_id) is None
    # The rewound turn's memories must not survive (plan §8).
    mems = await repos._fetch_all(
        env.conn, "SELECT id FROM memory_embeddings WHERE campaign_id = ?", (env.campaign_id,)
    )
    assert mems == []
    assert env.sink.snapshot_calls >= 2


@pytest.mark.asyncio
async def test_rewind_fault_injection_leaves_no_partial_state(tmp_path, monkeypatch):
    """R5: a failure MID-restore rolls the whole receipt back."""
    env = await _make_env(tmp_path)
    await _worldgen(env)
    clock_id = await _first_clock_id(env)
    await repos.update_world_clock(env.conn, clock_id, segments_filled=5)
    char1_before = await repos.get_character(env.conn, env.char1)
    env.llm._adjudications = [
        _script_no_checks([
            HpDeltaMutation(target_id=env.char1, delta=-5, vfx=None, reason=None),
            ClockTickMutation(clock_id=clock_id, delta=1, reason=None),
        ])
    ]
    await repos.add_memory_embedding(
        env.conn, campaign_id=env.campaign_id, source_type="narration",
        source_id="turn1", content="mem", embedding=b"\x00", turn_number=1,
    )
    await _confirm(env, env.char1)
    await _confirm(env, env.char2)

    original = repos._restore_table
    calls = {"n": 0}

    async def faulty_restore(conn, campaign_id, table, rows):
        calls["n"] += 1
        if calls["n"] == 3:  # mid-restore (campaigns+locations+... already "done")
            raise RuntimeError("simulated power-cut mid-restore")
        return await original(conn, campaign_id, table, rows)

    monkeypatch.setattr(repos, "_restore_table", faulty_restore)
    with pytest.raises(RuntimeError, match="power-cut"):
        await env.machine.rewind_last_turn()

    # NOTHING changed: the failed restore rolled back entirely.
    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["turn_number"] == 1
    char1 = await repos.get_character(env.conn, env.char1)
    assert char1["hp_current"] == char1_before["hp_max"] - 5  # still the damaged value
    clock = await repos.get_world_clock(env.conn, clock_id)
    assert clock["segments_filled"] == 6 and clock["is_triggered"] is True
    assert await repos.get_last_turn(env.conn, env.campaign_id) is not None  # receipt kept
    mems = await repos._fetch_all(
        env.conn, "SELECT id FROM memory_embeddings WHERE campaign_id = ?", (env.campaign_id,)
    )
    assert len(mems) == 1  # embedding delete rolled back too

    # With the fault gone, the rewind now succeeds cleanly.
    monkeypatch.setattr(repos, "_restore_table", original)
    assert await env.machine.rewind_last_turn() is True
    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["turn_number"] == 0


@pytest.mark.asyncio
async def test_rewind_and_regenerate_without_turns_are_noops(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)
    assert await env.machine.rewind_last_turn() is False
    assert await env.machine.regenerate_last_turn() is False


@pytest.mark.asyncio
async def test_regenerate_same_actions_new_adjudication(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)
    char1_before = await repos.get_character(env.conn, env.char1)
    env.llm._adjudications = [
        _script_no_checks([HpDeltaMutation(target_id=env.char1, delta=-5, vfx=None, reason=None)]),
        _script_no_checks([HpDeltaMutation(target_id=env.char1, delta=-2, vfx=None, reason=None)]),
    ]
    await _confirm(env, env.char1, text="Kael probes the door")
    await _confirm(env, env.char2, text="Bora stands guard")

    char1_mid = await repos.get_character(env.conn, env.char1)
    assert char1_mid["hp_current"] == char1_before["hp_max"] - 5

    assert await env.machine.regenerate_last_turn() is True

    # Same player actions (receipt-driven), NEW adjudication outcome.
    char1_after = await repos.get_character(env.conn, env.char1)
    assert char1_after["hp_current"] == char1_before["hp_max"] - 2
    assert (char1_after["pos_x"], char1_after["pos_y"]) == (
        char1_before["pos_x"], char1_before["pos_y"]
    )
    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["turn_number"] == 1  # still turn 1 — regenerated, not advanced
    assert campaign["phase"] == "COLLECTING_ACTIONS"

    assert len(env.llm.adjudication_calls) == 2
    assert env.llm.adjudication_calls[0].turn_number == env.llm.adjudication_calls[1].turn_number == 1
    last = await repos.get_last_turn(env.conn, env.campaign_id)
    assert [a["text"] for a in last["player_actions"]] == ["Kael probes the door", "Bora stands guard"]
    assert last["mutations"][0]["after"] == char1_after["hp_current"]


# ---------------------------------------------------------------------------
# R3 at the machine level: no GM-only key/value in ANY emitted frame
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_machine_frames_never_carry_gm_secrets(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)
    await repos.update_campaign(env.conn, env.campaign_id, gm_secret_plot=PLOT_SENTINEL)
    await env.machine.set_director_note(NOTE_SENTINEL)
    env.llm._adjudications = [_script_no_checks()]
    await _confirm(env, env.char1)
    await _confirm(env, env.char2)

    payloads = [f.model_dump(mode="json") for f in env.sink.frames]
    payloads += [u.model_dump(mode="json") for u, _ in env.sink.grid_updates]
    assert payloads, "frames were emitted"
    for payload in payloads:
        blob = json.dumps(payload)
        assert PLOT_SENTINEL not in blob
        assert NOTE_SENTINEL not in blob
        for key in FORBIDDEN_KEYS:
            assert key not in blob, f"forbidden key {key!r} on the wire"
    # The machine never builds snapshots itself (hub-only, whitelist path).
    assert not any(f.type == "state_snapshot" for f in env.sink.frames)
    assert env.sink.snapshot_calls >= 1


# ---------------------------------------------------------------------------
# mutation validation through rules.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dead_npc_rejected_and_disposition_clamped(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)
    npcs = await repos.list_npcs(env.conn, env.campaign_id)
    # rowid order: npcs[0] = Sister Maren (baseline disposition 10), npcs[1] =
    # Old Corvin (-5). The clamp assertions below need the baseline-10 NPC as
    # the LIVE one (frozen schema caps wire delta at ±100, so 10+100=110→100 is
    # the only reachable baseline clamp with the fake worldgen).
    dead_npc, live_npc = npcs[1], npcs[0]
    await env.conn.execute("UPDATE npcs SET is_alive = 0 WHERE id = ?", (dead_npc["npc_id"],))

    env.llm._adjudications = [
        _script_no_checks([
            NpcDispositionMutation(npc_id=dead_npc["npc_id"], character_id=env.char1,
                                   delta=50, new_fact=None),
            NpcDispositionMutation(npc_id=live_npc["npc_id"], character_id=env.char1,
                                   delta=100, new_fact="FACT_X"),
        ])
    ]
    await _confirm(env, env.char1)
    await _confirm(env, env.char2)

    last = await repos.get_last_turn(env.conn, env.campaign_id)
    records = [m for m in last["mutations"] if m["type"] == "npc_disposition"]
    assert len(records) == 2
    dead_record = next(m for m in last["mutations"] if m["status"] == "rejected")
    assert "dead" in dead_record["reason"]

    live = await repos.get_npc(env.conn, live_npc["npc_id"])
    # baseline 10 (fake worldgen) + 100 → 110 clamped +100; per-player 0+100.
    assert live["disposition"] == 100
    assert live["player_dispositions"][env.char1] == 100
    assert "FACT_X" in live["known_facts"]
    assert dead_record  # rejected, turn still committed (no stall)
    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["turn_number"] == 1


@pytest.mark.asyncio
async def test_hp_clamps_and_dead_guard_through_flow(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)
    char1 = await repos.get_character(env.conn, env.char1)
    char2 = await repos.get_character(env.conn, env.char2)

    env.llm._adjudications = [
        _script_no_checks([
            HpDeltaMutation(target_id=env.char1, delta=-999, vfx="trap", reason=None),
            HpDeltaMutation(target_id=env.char1, delta=+999, vfx=None, reason=None),  # dead → rejected
            HpDeltaMutation(target_id=env.char2, delta=+999, vfx=None, reason=None),
        ])
    ]
    await _confirm(env, env.char1)
    await _confirm(env, env.char2)

    char1_after = await repos.get_character(env.conn, env.char1)
    assert char1_after["hp_current"] == 0
    assert char1_after["is_alive"] is False
    char2_after = await repos.get_character(env.conn, env.char2)
    assert char2_after["hp_current"] == char2["hp_max"]  # clamped up, not beyond

    last = await repos.get_last_turn(env.conn, env.campaign_id)
    hp_records = [m for m in last["mutations"] if m["type"] == "hp_delta"]
    assert len(hp_records) == 3
    assert hp_records[0]["after"] == 0 and hp_records[0]["died"] is True
    assert hp_records[1]["status"] == "rejected" and "dead" in hp_records[1]["reason"]
    assert hp_records[2]["after"] == char2["hp_max"]


@pytest.mark.asyncio
async def test_invalid_mutations_rejected_turn_never_stalls(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)
    quests = await repos.list_quests(env.conn, env.campaign_id)
    enemies = await repos.list_grid_entities(
        env.conn, (await _location_row(env))["location_id"]
    )
    enemy = next(e for e in enemies if e["is_alive"])

    env.llm._adjudications = [
        _script_no_checks([
            InventoryAddMutation(target_id="ghost_char",
                                 item=ItemSpec(name="X", qty=1, tags=[])),
            QuestAdvanceMutation(quest_id=quests[0]["quest_id"], new_stage_id="no_such_stage",
                                 status="active"),
            EntityMoveMutation(entity_id=enemy["entity_id"], to_x=999, to_y=999,
                               reason=None),  # schema-valid ints (ge=0), off-grid → engine refusal
            ClockTickMutation(clock_id="no_such_clock", delta=1, reason=None),
            NpcDispositionMutation(npc_id="no_such_npc", delta=5, new_fact=None),
            MovePartyMutation(location_id="no_such_location"),
            WorldEnvironmentMutation(time_of_day="dusk", weather=None, mood=None),
        ])
    ]
    await _confirm(env, env.char1)
    await _confirm(env, env.char2)

    last = await repos.get_last_turn(env.conn, env.campaign_id)
    statuses = [m["status"] for m in last["mutations"]]
    assert statuses.count("rejected") == 6
    assert statuses.count("applied") == 1  # the world_environment mutation
    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["time_of_day"] == "dusk"
    assert campaign["turn_number"] == 1  # committed despite the garbage


@pytest.mark.asyncio
async def test_valid_entity_move_committed(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)
    loc = await _location_row(env)
    enemies = await repos.list_grid_entities(env.conn, loc["location_id"])
    grid = await env.machine._load_grid(loc)
    # Worldgen seed is secrets-backed (random per run) — pick the first living
    # entity that actually HAS a walkable, unoccupied neighbour, or the
    # selection below can StopIteration on a random grid layout.
    enemy = target = None
    for candidate in enemies:
        if not candidate["is_alive"]:
            continue
        for p in grid.neighbors4(candidate["x"], candidate["y"]):
            if grid.is_walkable(*p) and p not in grid.living_entity_tiles():
                enemy, target = candidate, p
                break
        if enemy is not None:
            break
    assert enemy is not None and target is not None, "generator must offer a movable enemy"

    env.llm._adjudications = [
        _script_no_checks([
            EntityMoveMutation(entity_id=enemy["entity_id"], to_x=target[0], to_y=target[1],
                               reason="retreat"),
        ])
    ]
    await _confirm(env, env.char1)
    await _confirm(env, env.char2)

    moved = await repos.get_grid_entity(env.conn, enemy["entity_id"])
    assert (moved["x"], moved["y"]) == target
    update, _ = env.sink.grid_updates[-1]
    assert enemy["entity_id"] in {m.entity_id for m in update.token_moves}


# ---------------------------------------------------------------------------
# clocks + oracles + director notes + long rest
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_clock_fires_mid_turn_and_reaches_narration(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)
    clock_id = await _first_clock_id(env)
    await repos.update_world_clock(env.conn, clock_id, segments_filled=5)
    clock_row = await repos.get_world_clock(env.conn, clock_id)

    env.llm._adjudications = [
        _script_no_checks([ClockTickMutation(clock_id=clock_id, delta=1, reason="noise")])
    ]
    await _confirm(env, env.char1)
    await _confirm(env, env.char2)

    fired = await repos.get_world_clock(env.conn, clock_id)
    assert fired["segments_filled"] == 6
    assert fired["is_triggered"] is True
    # GM-facing trigger_description rides the narration (plan §9), never a HUD field.
    assert clock_row["trigger_description"] in env.sink.narration_text()


@pytest.mark.asyncio
async def test_crit_fail_rolls_oracle_twist(tmp_path):
    env = await _make_env(tmp_path, dice_rng=FixedRng(1), oracle_roller=_twist_roller())
    await _worldgen(env)
    # Default fake adjudication: one WIS check on char1 → natural 1 → crit fail.
    await _confirm(env, env.char1)
    await _confirm(env, env.char2)
    prompt = env.sink.of_type(DicePromptMessage)[0]
    assert await env.machine.submit_dice_roll(env.char1, prompt.checks[0].check_id) is True

    results = env.sink.of_type(DiceResultMessage)
    assert results and results[0].outcome == "critical_failure" and results[0].natural_roll == 1
    assert TWIST_SENTINEL in env.sink.narration_text()


@pytest.mark.asyncio
async def test_director_note_consumed_by_pass1_then_cleared(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)
    await env.machine.set_director_note(NOTE_SENTINEL)
    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["pending_director_note"] == NOTE_SENTINEL

    env.llm._adjudications = [_script_no_checks()]
    await _confirm(env, env.char1)
    await _confirm(env, env.char2)

    assert env.llm.adjudication_calls[0].director_note == NOTE_SENTINEL
    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["pending_director_note"] == ""  # consumed → cleared
    assert NOTE_SENTINEL not in env.sink.narration_text()


@pytest.mark.asyncio
async def test_long_rest_heals_living_only_and_advances_world(tmp_path):
    env = await _make_env(tmp_path, weather_rng=FixedChoice("rain"))
    await _worldgen(env)
    clock_id = await _first_clock_id(env)
    await repos.update_world_clock(env.conn, clock_id, segments_filled=2)
    await repos.update_character_hp(env.conn, env.char1, 3)
    await repos.update_character_hp(env.conn, env.char2, 0)  # dead — must stay dead

    result = await env.machine.long_rest()

    char1 = await repos.get_character(env.conn, env.char1)
    char2 = await repos.get_character(env.conn, env.char2)
    assert char1["hp_current"] == char1["hp_max"] and char1["is_alive"] is True
    assert char2["hp_current"] == 0 and char2["is_alive"] is False  # no resurrection
    assert env.char1 in result.healed and env.char2 not in result.healed

    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["world_day"] == 2
    assert campaign["time_of_day"] == "morning"
    assert campaign["weather"] == "rain"  # freshly rolled (injected here)
    clock = await repos.get_world_clock(env.conn, clock_id)
    assert clock["segments_filled"] == 3
    assert campaign["phase"] == "COLLECTING_ACTIONS"

    # Campfire dream tied to the dreamer's backstory fact.
    assert "dream" in env.sink.narration_text().lower()
    assert "drowned ford" in env.sink.narration_text()


# ---------------------------------------------------------------------------
# guards + host controls
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dead_character_cannot_act(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)
    await repos.update_character_hp(env.conn, env.char2, 0)
    env.sink.frames.clear()

    action = _LockedAction(character_id=env.char2, text="ghost speaks")
    assert await env.machine.submit_action(env.char2, action) is False
    assert env.sink.of_type(PlayerReadyMessage) == []
    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["phase"] == "COLLECTING_ACTIONS"  # turn did not start


@pytest.mark.asyncio
async def test_phase_guards(tmp_path):
    env = await _make_env(tmp_path)
    # LOBBY: no actions, no dice.
    with pytest.raises(InvalidPhaseError):
        await env.machine.submit_action(env.char1, _LockedAction(character_id=env.char1))
    with pytest.raises(InvalidPhaseError):
        await env.machine.submit_dice_roll(env.char1, "chk_x")
    # start_campaign twice → second rejected.
    await _worldgen(env)
    with pytest.raises(InvalidPhaseError):
        await env.machine.start_campaign()
    # Unknown character identity rejected.
    with pytest.raises(CharacterNotFoundError):
        await env.machine.submit_action("intruder", _LockedAction(character_id="intruder"))


@pytest.mark.asyncio
async def test_force_end_input_proceeds_with_partial_party(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)
    env.llm._adjudications = [_script_no_checks()]
    await _confirm(env, env.char1)  # char2 never confirms
    await env.machine.force_end_input()
    campaign = await repos.get_campaign(env.conn, env.campaign_id)
    assert campaign["turn_number"] == 1
    last = await repos.get_last_turn(env.conn, env.campaign_id)
    assert len(last["player_actions"]) == 1  # only the confirmed action


@pytest.mark.asyncio
async def test_pause_gates_action_collection(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)
    assert env.machine.toggle_pause() is True
    assert await env.machine.submit_action(env.char1, _LockedAction(character_id=env.char1)) is False
    assert env.machine.toggle_pause() is False
    assert await env.machine.submit_action(env.char1, _LockedAction(character_id=env.char1)) is True


@pytest.mark.asyncio
async def test_narration_playback_done_is_idempotent(tmp_path):
    env = await _make_env(tmp_path)
    await _worldgen(env)
    assert await env.machine.narration_playback_done(0) is True
    assert await env.machine.narration_playback_done(99) is False


@pytest.mark.asyncio
async def test_dice_roll_requires_prompted_character(tmp_path):
    env = await _make_env(tmp_path, dice_rng=FixedRng(10))
    await _worldgen(env)
    env.llm._adjudications = [
        AdjudicationResult(
            required_checks=[RequiredCheck(check_id="chk_only1", character_id=env.char1,
                                           ability="WIS", dc=13, reason="r")],
            new_world_facts=["f"],
        )
    ]
    await _confirm(env, env.char1)
    await _confirm(env, env.char2)
    assert env.sink.of_type(DicePromptMessage)
    # Wrong character cannot roll someone else's check.
    assert await env.machine.submit_dice_roll(env.char2, "chk_only1") is False
    assert await env.machine.submit_dice_roll(env.char1, "chk_only1") is True