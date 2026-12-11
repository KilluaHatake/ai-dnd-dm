"""World clock ticking + story time/weather progression (plan §4A, §8).

Owns the *firing* side of world clocks (plan §9: "clocks.py owns firing" —
``engine/rules.py`` only builds the Pass-2 injection text):

* ``tick_clock``      — pure segments_filled vs segments_total math (clamped
  ``0..segments_total``; ``just_triggered`` fires exactly once).
* ``fire_due_clocks`` — persists ``is_triggered=1`` for filled, un-fired clocks
  and returns them (with the GM-facing ``trigger_description``) for Pass 2
  injection. Idempotent: a fired clock never re-fires.
* ``next_time_of_day`` / ``roll_weather`` — story-time rotation
  (morning → afternoon → dusk → midnight → new day) and weather progression.
* ``apply_long_rest`` — the §8 long-rest helper: heal the living party, advance
  ``world_day``, reset time to morning with freshly rolled weather, tick active
  clocks +1, fire whatever completes. One transaction; failures roll back.

Randomness policy: weather rolls take an injected ``rng`` (tests use fixed
seeds); the default is ``secrets.SystemRandom`` — never ``random`` (REVIEW §5).
Weather is world state, not a player-facing die roll, but the same policy
keeps one rule for the whole engine.

Interpretation notes (flagged for the orchestrator):
* "Restore party HP" heals LIVING characters only — a long rest is not a
  resurrection (death stays consequential; revive spells are GM adjudication).
* "Limited-use abilities" have no v1 schema columns (no spell-slot table in
  plan §4A), so nothing to reset here; if M4+ adds slots, extend this module.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Any, Sequence, get_args

import aiosqlite

from app.db import repositories as repos
from app.ws.protocol import TimeOfDay, Weather

#: Story-time rotation (plan §4A campaigns comment); mirrors frozen ``TimeOfDay``.
TIME_OF_DAY_ORDER: tuple[str, ...] = ("morning", "afternoon", "dusk", "midnight")

#: Weather progression options (plan §4A); mirrors frozen ``Weather``.
WEATHER_OPTIONS: tuple[str, ...] = ("clear", "rain", "fog", "storm", "snow")

# Import-time drift guard: the story enums above ARE the frozen wire enums.
assert set(TIME_OF_DAY_ORDER) == set(get_args(TimeOfDay)), "TIME_OF_DAY_ORDER drifted from protocol.TimeOfDay"
assert set(WEATHER_OPTIONS) == set(get_args(Weather)), "WEATHER_OPTIONS drifted from protocol.Weather"


# ---------------------------------------------------------------------------
# pure helpers
# ---------------------------------------------------------------------------


def next_time_of_day(current: str) -> tuple[str, bool]:
    """Return ``(next_time_of_day, day_rolled_over)``. ``midnight`` wraps to a new day."""
    try:
        idx = TIME_OF_DAY_ORDER.index(current)
    except ValueError:
        raise ValueError(
            f"unknown time_of_day {current!r}; expected one of {list(TIME_OF_DAY_ORDER)}"
        ) from None
    if idx == len(TIME_OF_DAY_ORDER) - 1:
        return TIME_OF_DAY_ORDER[0], True
    return TIME_OF_DAY_ORDER[idx + 1], False


def roll_weather(rng: Any | None = None) -> str:
    """Roll the next weather (long rest / director override). Default: secrets-backed."""
    r = rng if rng is not None else secrets.SystemRandom()
    return str(r.choice(WEATHER_OPTIONS))


@dataclass(frozen=True)
class ClockTickResult:
    """Outcome of ticking one world clock (pure math; persistence is the caller's)."""

    clock_id: str
    name: str
    before: int
    after: int
    segments_total: int
    is_triggered: bool
    #: True only on the tick that fills the last segment of an un-fired clock.
    just_triggered: bool


def _row_id(row: Sequence[Any] | dict[str, Any], *keys: str) -> str:
    for key in keys:
        if key in row:
            return str(row[key])
    raise KeyError(f"row has none of keys {keys}")


def tick_clock(clock: dict[str, Any], delta: int = 1) -> ClockTickResult:
    """Tick a world clock row by ``delta`` segments (negative = rewind-safe fix).

    ``segments_filled`` clamps to ``0..segments_total``. ``just_triggered`` is
    True only when this tick is the one that fills the clock and it had not
    fired before — Pass 2 injection happens exactly once per clock.
    """
    clock_id = _row_id(clock, "clock_id", "id")
    total = int(clock["segments_total"])
    before = int(clock["segments_filled"])
    after = max(0, min(total, before + delta))
    was_triggered = bool(clock.get("is_triggered", 0))
    is_triggered = was_triggered or after >= total
    just_triggered = (not was_triggered) and before < total <= after
    return ClockTickResult(
        clock_id=clock_id,
        name=str(clock.get("name", "")),
        before=before,
        after=after,
        segments_total=total,
        is_triggered=is_triggered,
        just_triggered=just_triggered,
    )


# ---------------------------------------------------------------------------
# DB-backed: firing + long rest
# ---------------------------------------------------------------------------


async def fire_due_clocks(conn: aiosqlite.Connection, campaign_id: str) -> list[dict[str, Any]]:
    """Mark filled-but-unfired clocks ``is_triggered=1``; return them for Pass 2.

    The returned dicts carry ``trigger_description`` (GM-facing, plan §9 — never
    wire-serialized) plus identity/fill fields. Idempotent: already-triggered
    clocks are skipped, so re-running never re-injects the same event.
    """
    rows = await repos._fetch_all(
        conn,
        """SELECT * FROM world_clocks
            WHERE campaign_id = ? AND segments_filled >= segments_total AND is_triggered = 0
            ORDER BY rowid""",
        (campaign_id,),
    )
    fired: list[dict[str, Any]] = []
    for row in rows:
        await conn.execute("UPDATE world_clocks SET is_triggered = 1 WHERE id = ?", (row["id"],))
        fired.append(
            {
                "clock_id": row["id"],
                "name": row["name"],
                "segments_filled": row["segments_filled"],
                "segments_total": row["segments_total"],
                "trigger_description": row["trigger_description"],
            }
        )
    return fired


@dataclass(frozen=True)
class LongRestResult:
    """What a long rest changed (plan §8 ``trigger_long_rest``)."""

    world_day: int
    time_of_day: str
    weather: str
    #: Characters healed to full HP (living only — death is not undone by rest).
    healed: list[str] = field(default_factory=list)
    #: Clock ticks applied during the rest (active clocks only).
    clock_results: list[ClockTickResult] = field(default_factory=list)
    #: Clocks that fired during the rest — Pass 2 dream/omen injection input.
    fired: list[dict[str, Any]] = field(default_factory=list)


async def apply_long_rest(
    conn: aiosqlite.Connection, campaign_id: str, *, rng: Any | None = None
) -> LongRestResult:
    """Apply a long rest atomically (plan §8).

    Heals living characters to ``hp_max``, advances ``world_day`` by 1, resets
    ``time_of_day`` to morning with freshly rolled weather, ticks every ACTIVE
    (un-fired) world clock by +1, and fires whatever completes. One transaction:
    any failure rolls the whole rest back.
    """
    campaign = await repos.get_campaign(conn, campaign_id)
    if campaign is None:
        raise repos.NotFoundError(f"campaign {campaign_id!r} not found")

    weather = roll_weather(rng)
    characters = await repos.list_characters(conn, campaign_id)
    clock_rows = await repos.list_world_clocks(conn, campaign_id)

    await conn.execute("BEGIN IMMEDIATE")
    try:
        new_day = int(campaign["world_day"]) + 1
        await repos.update_campaign(
            conn, campaign_id, world_day=new_day, time_of_day="morning", weather=weather
        )

        healed: list[str] = []
        for char in characters:
            if char["is_alive"]:
                await repos.update_character_hp(conn, char["character_id"], char["hp_max"])
                healed.append(char["character_id"])

        clock_results: list[ClockTickResult] = []
        for clock in clock_rows:
            if clock["is_triggered"]:
                continue  # already-fired clocks stay fired (their event happened)
            result = tick_clock(clock, delta=1)
            await repos.update_world_clock(conn, result.clock_id, segments_filled=result.after)
            clock_results.append(result)

        fired = await fire_due_clocks(conn, campaign_id)
    except Exception:
        await conn.execute("ROLLBACK")
        raise
    await conn.execute("COMMIT")

    return LongRestResult(
        world_day=new_day,
        time_of_day="morning",
        weather=weather,
        healed=healed,
        clock_results=clock_results,
        fired=fired,
    )