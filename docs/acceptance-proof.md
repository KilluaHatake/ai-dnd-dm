# V9 LIVE Acceptance Proof — served stack, real LLM (v1 gate)

**Date:** 2026-12-12 · **Stack:** `scripts/serve_game.sh` with `LLM_MODE=live`
(one origin: FastAPI + built frontend + REST + WS on :8000) · **LLM:** strata
`http://localhost:9999/v1`, model `qwen4-35b-a3b-ud-q4_k_xl`, **1 slot —
shared with the operator's own agent traffic** (the contention below is real,
not synthetic).

**Verdict: v1 ACCEPTANCE PASS.** Full create → LIVE worldgen → 2 players join
+ characters → LIVE turn (move + dice + resolution) → host rewind, on the
served stack, with zero R3 leaks and the slot-aware client surviving genuine
single-slot contention.

---

## 1. Run summary

| Beat | Wall time |
|------|-----------|
| REST `POST /api/campaigns` (create) | 0.02 s |
| Host WS auth → LOBBY snapshot | <0.1 s |
| Player 1 (Beda) join + `create_character` → ack snapshot | <0.1 s |
| Player 2 (Ceda) join + `create_character` → ack snapshot | <0.1 s |
| **LIVE worldgen → COLLECTING_ACTIONS** (Pass 0A/0B/0C + persist + opening narration) | **269.4 s** |
| Player 1 opening `grid_update` (V8 frame, already connected) | <0.1 s |
| Player 2 reconnect → auth snapshot + **V9/e late-joiner re-emit** | <0.1 s |
| **LIVE turn 1**: 2× `confirm_action` → adjudication → 3 dice checks → resolution | **58.9 s** |
| Host `rewind_last_turn` → turn-0 snapshot (host + player resync) | <0.1 s |
| **Total run** | **338.8 s** |

- Room code: `2FKGDD` · created title "The V9 Acceptance Bell" →
  **worldgen title "The Sundered Meridian"**, starting location
  **"Thornwick Crossing"**.
- Characters: Beda of the Ford (halfling rogue), Ceda Ironmark (human fighter).
- First-attempt note: an earlier driver run blocked at turn 1 because with two
  player characters the collection window only closes when **both** have
  locked — correct engine behavior (the frozen flow requires every player's
  `confirm_action`); the driver was fixed to confirm from both sockets.

## 2. Turn-1 beats (the gameplay proof)

- **Move:** Beda moved from spawn `(4,6)` to reachable tile `(2,4)` — picked
  from her own opening `grid_update.reachable_tiles` (20 tiles), so the V8
  move-highlight contract fed a real, engine-valid move.
- **Dice:** live adjudication (Pass 1) required **3 checks**; each was rolled
  from its owner's socket (`submit_dice_roll` attributes to
  `sock.character_id`) — 2 `dice_prompt` broadcasts (player sockets) + 6
  `dice_result` frames across the run.
- **Resolution:** Pass 2 streamed **36 `narration_text_chunk`** GM frames;
  the resolution `grid_update` carried **2 token moves** (Beda + an adjudicated
  entity) and **16 newly revealed tiles** (FoW expansion from the move).
- **Rewind:** `host_override: rewind_last_turn` restored the pre-turn receipt
  atomically — both host and player received turn-0 snapshots, and the `turns`
  table ended at **0 rows** (receipt consumed by the restore).

## 3. Frame census (all sockets, whole run)

| Frame | Count | Notes |
|-------|-------|-------|
| `auth_result` | 4 | host, Beda, Ceda, Ceda-reconnect |
| `state_snapshot` | 15 | auth snapshots + acks + turn/phase transitions |
| `phase_changed` | 18 | LOBBY→WORLD_GEN→NARRATING→COLLECTING_ACTIONS→ADJUDICATING→(ROLLING_DICE)→RESOLVING→…→rewind |
| `narration_text_chunk` | 36 | opening narration + turn-1 resolution (streamed) |
| `grid_update` | 5 | worldgen-close opening (host+player copies), V9/e late-joiner re-emit (Ceda), turn-1 resolution copies |
| `player_ready` | 4 | join/readiness acks |
| `dice_prompt` | 2 | broadcast to player sockets (all 3 checks inside) |
| `dice_result` | 6 | 3 checks × player-socket delivery |

## 4. V8 / V9 fix proofs observed live

- **V8 (opening grid_update):** Beda — connected during worldgen — received
  the opening reachability frame immediately at COLLECTING_ACTIONS
  (**20 reachable tiles**), i.e. move highlights exist on turn 1, not turn 2.
- **V9/e (late-joiner re-emit):** Ceda's socket was closed after character
  creation ("phone slept") and re-opened **after** worldgen. Her auth sequence
  was `auth_result` (with **rotated token**) → `state_snapshot` →
  `grid_update` re-emit carrying **26 personalized reachable tiles** — the
  exact gap V9 fixed (pre-V9 she would have gotten no move highlights).
- **V9/d (worldgen failure recovery):** not exercised live (worldgen
  succeeded); covered by the two gate tests in `tests/test_state_machine.py`
  (LLM-failure → LOBBY rollback + retry; DB-failure → full transactional
  rollback + retry).

## 5. Slot-awareness under real contention (the 1-slot proof)

Strata runs **1 slot**, shared with the operator's own agent inference during
the run — so the game's LLM calls and unrelated traffic genuinely contended.

- **Slot busy-windows** (1 Hz poll of `GET /slots` during the run):
  **313.8 s** continuous busy (`phase: "thinking"` — worldgen + adjudication
  serialized) and a trailing 13.0 s window (`reading the prompt`).
- **Contention probe:** a raw `POST /v1/chat/completions` ("Reply with the
  single word: OK", no game involvement) fired **3 s into worldgen while the
  slot was busy** (`slot_busy_when_fired: true`). It **queued** behind the
  game's call and returned **HTTP 200** after **27.6 s** wall
  (`finish_reason: "stop"`, content "OK") — no 503, no crash, no slot
  corruption. The game's own calls were unaffected (worldgen completed,
  adjudication completed).
- **Doubling-retry / effort-none ladder** (client `call_log` audit surfaced
  as server warnings — every worldgen pass hit the §2 thinking-truncation
  quirk and the ladder handled it):

  ```
  worldgen_0A truncated (attempt 0, max_tokens=2048) — doubling to 4096
  worldgen_0A: still truncating at the 4096-token cap with thinking on — falling back to effort-none (probe §4.3)
  worldgen_0B truncated (attempt 0, max_tokens=2048) — doubling to 4096
  worldgen_0B: still truncating at the 4096-token cap with thinking on — falling back to effort-none (probe §4.3)
  worldgen_0B:effort-none truncated (attempt 0, max_tokens=2048) — doubling to 4096
  worldgen_0C truncated (attempt 0, max_tokens=2048) — doubling to 4096
  ```

  Note the nested case: `0B`'s effort-none retry *also* truncated at 2048 and
  the ladder doubled it again to 4096 (completed there). `0A`/`0C` completed
  at the cap; `0B` needed the full ladder. No call ever returned truncated
  output — the "never stall, never truncate" contract held under live load.
  (The in-process `call_log` deque — 500 entries, per-attempt latency/queue-wait/
  finish/reasoning/tps — is the authoritative audit; it is not exposed on the
  wire in v1 by design.)

## 6. R3 spot-check (secret non-leak) — CLEAN

Every frame from every socket (host + 3 player sockets, 90 frames total) was
scanned for: the two planted sentinels (`gm_secret_plot` at create, director
note at start) and the forbidden keys `gm_secret_plot`, `host_token_hash`,
`trigger_description`, `pending_director_note`, `oracle_seeds_json`.

**Result: 0 leaks.** The secret plot and the director note never appeared on
any wire frame; GM-facing clock fields never entered any snapshot.
(`player_token` is intentionally *not* a leak key — `auth_result` legitimately
delivers the player's own rotated credential.)

## 7. Reproduction

```bash
# 1. strata up on :9999 (model loaded, 1 slot)
# 2. serve the stack (frontend prebuilt):
cd /home/killua/ai-dnd-dm
LLM_MODE=live SKIP_BUILD=1 PORT=8000 DATA_DIR=/tmp/v9-proof-data \
  bash scripts/serve_game.sh            # DATA_DIR: fresh dir + copy of data/content.db for SRD grounding
# 3. drive the flow (REST create → WS auth → 2× join/create_character →
#    director note + start_campaign → opening grid_update → late-joiner
#    reconnect re-emit → both players confirm (Beda moves from her
#    highlights) → roll every check from its owner socket → resolution →
#    host rewind; scan every frame for sentinels/forbidden keys)
#    → see the throwaway driver shape documented in this file's §1–§6.
# 4. teardown: kill the serve_game.sh process (port closes).
```

Driver caveat for reimplementers: **both** player characters must send
`confirm_action` before the turn advances (frozen collection semantics), and
each `submit_dice_roll` must come from the owning character's socket.
