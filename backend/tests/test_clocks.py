"""V1/M1 gate tests — world clocks, story time, weather, long-rest helper (plan §4A, §8).

Determinism: every randomness site takes an injected ``rng``; tests use
``random.Random(fixed_seed)`` (fixed seed per task instructions) or assert set
membership. The DB-backed long-rest test runs against a throwaway file under
``tmp_path``.
"""

from __future__ import annotations

import random

import pytest

from typing import get_args

from app.db import database, repositories as repos
from app.engine import clocks
from app.ws.protocol import TimeOfDay, Weather


# ---------------------------------------------------------------------------
# pure helpers
# ---------------------------------------------------------------------------


def test_time_enums_mirror_frozen_protocol():
    """Drift guard: clocks.py story enums must equal the frozen WS enums."""
    assert set(clocks.TIME_OF_DAY_ORDER) == set(get_args(TimeOfDay))
    assert set(clocks.WEATHER_OPTIONS) == set(get_args(Weather))


def test_time_of_day_rotation_and_day_rollover():
    assert clocks.next_time_of_day("morning") == ("afternoon", False)
    assert clocks.next_time_of_day("afternoon") == ("dusk", False)
    assert clocks.next_time_of_day("dusk") == ("midnight", False)
    assert clocks.next_time_of_day("midnight") == ("morning", True)  # new world day


def test_time_of_day_invalid_raises():
    with pytest.raises(ValueError):
        clocks.next_time_of_day("teatime")


def test_roll_weather_deterministic_with_fixed_seed():
    w1 = clocks.roll_weather(rng=random.Random(42))
    w2 = clocks.roll_weather(rng=random.Random(42))
    assert w1 == w2
    assert w1 in clocks.WEATHER_OPTIONS
    # default rng (secrets-backed) still yields a valid weather
    assert clocks.roll_weather() in clocks.WEATHER_OPTIONS


def test_tick_clock_progression_clamp_and_just_triggered():
    clock = {"clock_id": "c1", "name": "Ritual", "segments_filled": 2, "segments_total": 6, "is_triggered": 0}
    r1 = clocks.tick_clock(clock, delta=1)
    assert (r1.after, r1.is_triggered, r1.just_triggered) == (3, False, False)

    r2 = clocks.tick_clock({**clock, "segments_filled": r1.after}, delta=4)
    assert (r2.after, r2.is_triggered, r2.just_triggered) == (6, True, True)  # fires

    r3 = clocks.tick_clock({**clock, "segments_filled": 6, "is_triggered": 1}, delta=1)
    assert (r3.after, r3.is_triggered, r3.just_triggered) == (6, True, False)  # clamped, no re-fire

    r4 = clocks.tick_clock({**clock, "segments_filled": 1}, delta=-5)
    assert (r4.after, r4.is_triggered) == (0, False)  # rewind-safe floor


# ---------------------------------------------------------------------------
# DB-backed: firing + long rest
# ---------------------------------------------------------------------------


async def _seed(tmp_path):
    conn = await database.init_campaigns_db(tmp_path / "campaigns.db")
    await repos.create_campaign(conn, id="camp_1", room_code="ROOM01", title="T", setting_summary="s")
    # living character (wounded) + dead character (must NOT be resurrected)
    await repos.create_character(conn, character_id="char_live", campaign_id="camp_1",
                                 player_token="t1", player_name="A", name="Kael", race="Human",
                                 char_class="Rogue", hp_max=20, hp_current=4)
    await repos.create_character(conn, character_id="char_dead", campaign_id="camp_1",
                                 player_token="t2", player_name="B", name="Boromir", race="Human",
                                 char_class="Fighter", hp_max=15, hp_current=0, is_alive=0)
    # clock A: one segment from firing; clock B: already fired earlier
    await repos.create_world_clock(conn, clock_id="clock_a", campaign_id="camp_1",
                                   name="Ritual", trigger_description="The docks flood.",
                                   segments_total=6, segments_filled=5)
    await repos.create_world_clock(conn, clock_id="clock_b", campaign_id="camp_1",
                                   name="Old Omen", trigger_description="Already happened.",
                                   segments_total=6, segments_filled=6, is_triggered=1)
    return conn


@pytest.mark.asyncio
async def test_fire_due_clocks_marks_and_returns_gm_text(tmp_path):
    conn = await _seed(tmp_path)
    try:
        # clock_a at 5/6 does not fire yet; tick it via the clock_tick path
        await repos.update_world_clock(conn, "clock_a", segments_filled=6)
        fired = await clocks.fire_due_clocks(conn, "camp_1")
        assert [f["clock_id"] for f in fired] == ["clock_a"]
        assert fired[0]["trigger_description"] == "The docks flood."  # GM-facing text for Pass 2
        clock = await repos.get_world_clock(conn, "clock_a")
        assert clock["is_triggered"] is True
        # idempotent: firing twice must not re-inject
        assert await clocks.fire_due_clocks(conn, "camp_1") == []
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_apply_long_rest(tmp_path):
    conn = await _seed(tmp_path)
    try:
        await repos.update_campaign(conn, "camp_1", world_day=2, time_of_day="dusk", weather="storm")
        result = await clocks.apply_long_rest(conn, "camp_1", rng=random.Random(7))

        assert result.world_day == 3
        assert result.time_of_day == "morning"
        assert result.weather in clocks.WEATHER_OPTIONS

        # party healed — living only; the dead stay dead (no resurrection on rest)
        assert sorted(result.healed) == ["char_live"]
        live = await repos.get_character(conn, "char_live")
        assert live["hp_current"] == 20 and live["is_alive"] is True
        dead = await repos.get_character(conn, "char_dead")
        assert dead["hp_current"] == 0 and dead["is_alive"] is False

        # active clock ticked +1 and fired; already-fired clock untouched
        a = await repos.get_world_clock(conn, "clock_a")
        assert a["segments_filled"] == 6 and a["is_triggered"] is True
        b = await repos.get_world_clock(conn, "clock_b")
        assert b["segments_filled"] == 6
        assert [f["clock_id"] for f in result.fired] == ["clock_a"]

        # persisted campaign row agrees with the result
        camp = await repos.get_campaign(conn, "camp_1")
        assert camp["world_day"] == 3 and camp["time_of_day"] == "morning"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_apply_long_rest_is_deterministic_with_fixed_seed(tmp_path):
    """Same rng seed → same weather outcome (fixed-seed requirement)."""
    conn1 = await _seed(tmp_path)
    try:
        r1 = await clocks.apply_long_rest(conn1, "camp_1", rng=random.Random(99))
    finally:
        await conn1.close()
    conn2 = await database.init_campaigns_db(tmp_path / "second.db")
    try:
        # rebuild identical state in a fresh DB, same seed
        await repos.create_campaign(conn2, id="camp_1", room_code="ROOM01", title="T", setting_summary="s")
        r2 = await clocks.apply_long_rest(conn2, "camp_1", rng=random.Random(99))
        assert r1.weather == r2.weather
    finally:
        await conn2.close()