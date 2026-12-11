#!/usr/bin/env python3
"""V7/M5 LIVE proof: session-zero worldgen against the real strata server.

Drives the REAL engine path — ``TurnStateMachine.start_campaign`` with the
real slot-aware ``StrataLLMClient`` (no fakes, no mocks) — and commits the
resulting artifact to ``docs/worldgen-proof.md`` (task gate: live proof).

Run from the repo with strata up (ONE shared slot — the client polls /slots
and waits like production does):

    cd backend && uv run python scripts/proof_worldgen.py [--theme "..."]

What it proves end-to-end:
  * slot-aware queueing (pre/post /slots+/status snapshots + per-call
    queue-wait from the client audit log),
  * the three Pass-0 strict-JSON calls against the live grammar-enforced
    JSON mode (parse → validate → repair-once),
  * SRD grounding from ``data/content.db`` (live-synced) with the offline
    corpus fallback when content.db is absent,
  * world persistence + the deterministic starting grid,
  * the R3 non-leak invariant: ``gm_secret_plot`` never appears in any
    emitted frame (checked live; the artifact masks it).

Security: ``gm_secret_plot`` and NPC ``secrets`` are server-only (R3) — this
script NEVER writes them to the artifact and asserts no emitted frame leaks
the plot before writing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Make `app` importable regardless of the caller's cwd (script lives in
# backend/scripts/; the package root is backend/).
_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

import httpx  # noqa: E402

from app.ai.llm_client import StrataLLMClient  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import database, repositories as repos  # noqa: E402
from app.engine.state_machine import TurnStateMachine  # noqa: E402
from app.ws.protocol import (  # noqa: E402
    NarrationTextChunkMessage,
    PhaseChangedMessage,
)

# Repo root: backend/scripts/proof_worldgen.py -> parents[2].
_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_THEME = (
    "A fog-shrouded port city where the tide has begun returning the dead — "
    "something below the harbor is counting them."
)


@dataclass
class RecordingSink:
    """Minimal TurnSink: records emitted frames (the script checks the R3
    non-leak invariant over them) and counts snapshots."""

    frames: list[Any] = field(default_factory=list)
    snapshot_calls: int = 0

    async def emit_all(self, message: Any) -> None:
        self.frames.append(message)

    async def emit_grid_update(self, update: Any, *, reachable: Any) -> None:  # pragma: no cover
        self.frames.append(update)

    async def emit_snapshot(self) -> None:
        self.snapshot_calls += 1


async def _fetch_slot_state(client: httpx.AsyncClient, root: str) -> dict[str, Any]:
    """Best-effort /slots + /status snapshot (observability only)."""
    out: dict[str, Any] = {}
    try:
        resp = await client.get(f"{root}/slots")
        out["slots"] = resp.json() if resp.status_code == 200 else resp.text[:200]
    except httpx.HTTPError as exc:
        out["slots"] = f"unreachable: {exc}"
    try:
        resp = await client.get(f"{root}/status")
        out["status"] = resp.json() if resp.status_code == 200 else resp.text[:200]
    except httpx.HTTPError as exc:
        out["status"] = f"unreachable: {exc}"
    return out


async def run_proof(args: argparse.Namespace) -> int:
    base_url = args.base_url.rstrip("/")
    root = base_url[: -len("/v1")] if base_url.endswith("/v1") else base_url

    # -- readiness FIRST: no DB connections exist yet, so a failed probe
    #    can't leak aiosqlite worker threads past the event loop --------------
    async with httpx.AsyncClient(timeout=10.0) as probe:
        try:
            resp = await probe.get(f"{root}/health")
            resp.raise_for_status()
            health = resp.json()
        except Exception as exc:
            print(f"strata unreachable at {base_url}: {exc}", file=sys.stderr)
            return 2
        pre_slots = await _fetch_slot_state(probe, root)

    # -- databases: throwaway campaigns.db + the live content.db (if synced) --
    tmp_dir = Path(tempfile.mkdtemp(prefix="proof-worldgen-"))
    campaigns_path = tmp_dir / "campaigns.db"
    content_path = _REPO_ROOT / "data" / "content.db"

    campaigns_conn = await database.init_campaigns_db(campaigns_path)
    content_conn = None
    if content_path.exists():
        content_conn = await database.init_content_db(content_path)

    client = StrataLLMClient(
        base_url=base_url,
        model=args.model,
        timeout=args.timeout,
        content_conn=content_conn,
    )

    # -- campaign + party (the real engine path needs a party) ----------------
    campaign_id = str(uuid.uuid4())
    room_code = f"PRf{uuid.uuid4().hex[:4].upper()}"
    await repos.create_campaign(
        campaigns_conn,
        id=campaign_id,
        room_code=room_code,
        title="Session Zero (V7 proof)",
        setting_summary="pending worldgen",
    )
    for i, (name, char_class) in enumerate((("Proofbearer", "fighter"), ("Scribe", "wizard"))):
        await repos.create_character(
            campaigns_conn,
            character_id=f"char_{i}",
            campaign_id=campaign_id,
            player_token=f"tok_{i}",
            player_name=f"player_{i}",
            name=name,
            race="human",
            char_class=char_class,
            hp_max=10 + i,
            stats={"STR": 10, "DEX": 10, "CON": 10, "INT": 10, "WIS": 10, "CHA": 10},
        )

    sink = RecordingSink()
    machine = TurnStateMachine(
        campaigns_conn,
        campaign_id=campaign_id,
        sink=sink,
        llm=client,
        lore_conn=content_conn,
    )

    # -- the live run ----------------------------------------------------------
    t0 = time.monotonic()
    try:
        await machine.start_campaign(theme_prompt=args.theme)
    except Exception as exc:
        print(f"worldgen FAILED: {exc}", file=sys.stderr)
        for audit in client.call_log:
            print(f"  audit: {audit}", file=sys.stderr)
        # Close everything BEFORE the loop exits (aiosqlite worker threads
        # otherwise raise 'Event loop is closed' noise during GC).
        await client.aclose()
        await campaigns_conn.close()
        if content_conn is not None:
            await content_conn.close()
        print(f"temp dir kept for inspection: {tmp_dir}", file=sys.stderr)
        return 1
    wall_s = time.monotonic() - t0

    async with httpx.AsyncClient(timeout=10.0) as probe:
        post_slots = await _fetch_slot_state(probe, root)

    # -- persisted world + counts ----------------------------------------------
    campaign = await repos.get_campaign(campaigns_conn, campaign_id)
    factions = await repos.list_factions(campaigns_conn, campaign_id)
    async with campaigns_conn.execute(
        "SELECT * FROM locations WHERE campaign_id = ? ORDER BY rowid", (campaign_id,)
    ) as cur:
        locations = [dict(r) for r in await cur.fetchall()]
    npcs = await repos.list_npcs(campaigns_conn, campaign_id)
    quests = await repos.list_quests(campaigns_conn, campaign_id)
    clocks = await repos.list_world_clocks(campaigns_conn, campaign_id)
    characters = await repos.list_characters(campaigns_conn, campaign_id)
    start_location = next(
        (loc for loc in locations if loc["id"] == campaign.get("current_location_id")), None
    )
    grid_entities = (
        await repos.list_grid_entities(campaigns_conn, start_location["id"])
        if start_location
        else []
    )

    # -- R3 non-leak check (live, at the worldgen gate) -------------------------
    plot = campaign.get("gm_secret_plot") or ""
    leaked = [
        f"frame#{i}"
        for i, frame in enumerate(sink.frames)
        if plot and plot in repr(frame)
    ]
    narration = "".join(
        f.text_delta for f in sink.frames if isinstance(f, NarrationTextChunkMessage)
    )
    phases = [f.phase for f in sink.frames if isinstance(f, PhaseChangedMessage)]

    # -- render the artifact ----------------------------------------------------
    audits = list(client.call_log)
    total_queue_wait = sum(a.queue_wait_s or 0.0 for a in audits if a.status == "ok")
    audit_rows = "\n".join(
        f"| {a.call} | {a.attempt} | {a.max_tokens} | {a.status} | {a.wall_s:.1f} | "
        f"{(a.queue_wait_s if a.queue_wait_s is not None else float('nan')):.1f} | "
        f"{a.finish_reason} | {a.reasoning_tokens if a.reasoning_tokens is not None else '—'} | "
        f"{(f'{a.gen_tps:.1f}' if a.gen_tps is not None else '—')} |"
        for a in audits
    )
    faction_lines = "\n".join(f"- **{f['name']}** — {f['goal']}" for f in factions) or "- (none)"
    location_lines = "\n".join(
        f"- **{loc['name']}** ({loc.get('biome') or '?'}, {loc.get('region') or '?'})"
        for loc in locations
    ) or "- (none)"
    npc_lines = "\n".join(
        f"- **{npc['name']}** ({npc.get('role') or '?'}, disposition {npc.get('disposition')})"
        for npc in npcs
    ) or "- (none)"
    quest_lines = "\n".join(
        f"- **{q['title']}** [{q.get('quest_type') or '?'}]" for q in quests
    ) or "- (none)"
    clock_lines = "\n".join(
        f"- **{c['name']}** ({c.get('segments_filled', 0)}/{c.get('segments_total')} segments)"
        for c in clocks
    ) or "- (none)"
    entity_lines = "\n".join(
        f"- {e['name']} ({e.get('kind')}, {e.get('x')},{e.get('y')}, "
        f"hp {e.get('hp_current')}/{e.get('hp_max')})"
        for e in grid_entities
    ) or "- (none)"
    oracle_seeds = campaign.get("oracle_seeds") or {}  # get_campaign parses the JSON column

    artifact = f"""# V7/M5 live proof — session-zero worldgen against strata

> Generated by `backend/scripts/proof_worldgen.py` — real engine path
> (`TurnStateMachine.start_campaign`), real slot-aware `StrataLLMClient`,
> no fakes. Re-run: `cd backend && uv run python scripts/proof_worldgen.py`

## Environment

| | |
|---|---|
| strata | `{base_url}` (model `{args.model}`) |
| health | `{json.dumps(health)}` |
| theme | {args.theme} |
| SRD grounding | `data/content.db` {'(live-synced)' if content_conn is not None else '(absent — offline corpus fallback)'} |
| total wall time | **{wall_s:.1f}s** for 3 strict-JSON calls + grid generation |

## Slot / queue behavior (observed live)

Pre-run `/slots`: `{json.dumps(pre_slots.get('slots'))}`
Pre-run `/status`: `{json.dumps(pre_slots.get('status'))}`
Post-run `/slots`: `{json.dumps(post_slots.get('slots'))}`
Post-run `/status`: `{json.dumps(post_slots.get('status'))}`

The client polls `/slots` (+ `/status` for observability) and waits for an
idle slot before each dispatch; total queue wait across the run:
**{total_queue_wait:.1f}s**. Strata queues under contention instead of 503ing,
so the wait is never treated as failure (on `slot_wait_timeout` the request
dispatches anyway).

### Per-call audit (client `call_log`)

| call | attempt | max_tokens | status | wall_s | queue_wait_s | finish | reasoning_tokens | gen tok/s |
|---|---|---|---|---|---|---|---|---|
{audit_rows}

Wall-clock latency is queue-contaminated on the shared slot — `gen tok/s`
(`timings.predicted_per_second`) is the true generation throughput.

## Persisted world (campaign counts)

| entity | count |
|---|---|
| factions | {len(factions)} |
| locations | {len(locations)} |
| NPCs | {len(npcs)} |
| quests | {len(quests)} |
| world clocks | {len(clocks)} |
| grid entities (start location) | {len(grid_entities)} |
| party characters | {len(characters)} |

Campaign title: **{campaign.get('title')}** — phase `{campaign.get('phase')}`,
turn {campaign.get('turn_number')}, oracle seed `{oracle_seeds.get('datasworn_seed')}` (persisted → deterministic crit-fail twists).
Starting grid: {start_location.get('grid_width') if start_location else '?'}×{start_location.get('grid_height') if start_location else '?'}
at location `{campaign.get('current_location_id')}`.
Phase frames emitted: {' → '.join(phases)}.

### Factions
{faction_lines}

### Locations
{location_lines}

### NPCs
{npc_lines}

### Quests
{quest_lines}

### World clocks
{clock_lines}

### Starting-grid entities
{entity_lines}

### Opening narration (first 400 chars)

> {narration[:400].replace(chr(10), ' ')}…

## Security invariants (checked live)

* `gm_secret_plot`: **{len(plot)} chars persisted server-side** — MASKED here
  (server-only, R3); this artifact never contains it.
* Non-leak assertion over all {len(sink.frames)} emitted frames:
  **{'PASS — plot absent from every frame' if not leaked else 'FAIL: ' + ', '.join(leaked)}**.
* NPC `secrets` are GM-facing server-only and are not rendered here.

## Gate

Mocked-HTTP suite: `cd backend && uv run pytest -q` (test_llm_client.py —
slot queue, doubling ladder, repair loop, knob bodies, SSE narrator).
This artifact is the LIVE half of the V7/M5 gate.
"""

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(artifact, encoding="utf-8")
    print(f"artifact written: {out_path}")
    print(f"counts: factions={len(factions)} locations={len(locations)} npcs={len(npcs)} "
          f"quests={len(quests)} clocks={len(clocks)} grid_entities={len(grid_entities)}")
    print(f"non-leak: {'PASS' if not leaked else 'FAIL ' + str(leaked)}")
    print(f"wall: {wall_s:.1f}s, queue wait total: {total_queue_wait:.1f}s")

    # -- teardown ---------------------------------------------------------------
    await client.aclose()
    await campaigns_conn.close()
    if content_conn is not None:
        await content_conn.close()
    if not args.keep_db:
        for f in tmp_dir.iterdir():
            f.unlink(missing_ok=True)
        tmp_dir.rmdir()
    else:
        print(f"kept temp campaigns.db at {campaigns_path}")

    return 0 if not leaked else 3


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--theme", default=_DEFAULT_THEME)
    parser.add_argument("--base-url", default=settings.LLM_BASE_URL)
    parser.add_argument("--model", default=settings.LLM_MODEL)
    parser.add_argument("--timeout", type=float, default=600.0,
                        help="per-request timeout s (shared slot + thinking can be slow)")
    parser.add_argument("--out", default=str(_REPO_ROOT / "docs" / "worldgen-proof.md"))
    parser.add_argument("--keep-db", action="store_true",
                        help="keep the throwaway campaigns.db for inspection")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_proof(args)))


if __name__ == "__main__":
    main()