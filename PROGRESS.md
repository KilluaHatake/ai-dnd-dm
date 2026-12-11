# PROGRESS

_Last updated: 2026-12-11 (**P0–P3 complete** — backend 303 tests green (hub/state machine/time machine/REST), frontend build+111 vitest+10 Playwright green; **P4 V7 COMPLETE** — slot-aware strata LLM client + prompts + session-zero worldgen, backend **332 tests green**, LIVE proof artifact `docs/worldgen-proof.md`; **V6b next** — sequential mode, box at ~1.2–1.4 GB free RAM)._

## v1 scope (MVP cut — REVIEW.md §4bis / §2c Q8)

v1 = **M1–M5 + text-only mobile grid (M8-lite)**:

- **M1** — schemas + repositories (snapshot/rollback) + rules + clocks
- **M2** — grid generation / BFS pathing / FoW / trap interruption / Spatial Digest
- **M3** — content packs: Open5e API primary + local dnd5e-srd corpus fallback (Q2=c), oracles, lorebook parser, module ingest, retriever (SearXNG optional, Q9)
- **M4** — WS hub + turn state machine + time machine (rewind) + director notes + long rest
- **M5** — LLM client (slot-aware queue, max_tokens doubling-retry, strict-JSON repair) + prompts + session-zero worldgen
- **M8-lite** — `manifest.json` + sample placeholder SVG set (Q5) + assetLoader fallback + `useGameSocket` (mock feed) + Landing + text-first Host view + mobile PlayerScreen

**Out of v1 (phase-2 backlog):** M6 hybrid memory RAG, M7 voice (Q3), M8-full (PixiJS host stage, weather/VFX, sprites), M9 hardening + chronicle export, real-art swap via ComfyUI.

## Wave table (REVIEW.md §4bis)

| Wave | ID | Task | Gate | Status |
|------|----|------|------|--------|
| P0 | V0.1 | `git init` + monorepo scaffold (backend/frontend/scripts/content_packs) | builds pass; initial commit | ✅ done (2026-12-11) |
| P0 | V0.2 | Contract freeze: `ws/protocol.py` + `ai/schemas.py` + `frontend/types/protocol.ts` + parity test | parity test green | ✅ done (2026-12-11) — frozen wire: 8 C2S + 9 S2C messages + 15 shared models + 8 enum aliases (`backend/app/ws/protocol.py`, `extra="ignore"` except `StateSnapshotMessage` `extra="forbid"`); parity mechanism: committed `docs/protocol-manifest.json` (regenerated from the registries) + regex-parsed TS mirror (`frontend/src/types/protocol.ts`) compared in `test_protocol_parity.py` — backend drift fails the manifest-freshness test, TS drift fails the field/enum/member tests; `ai/schemas.py` = server-only LLM contracts (ability/skill normalizers, 10 mutations, adjudication, worldgen 0A/0B/0C); snapshot whitelist builder emits `grid=null` pre-`WORLD_GEN` and structurally cannot carry `gm_secret_plot` |
| P0 | V0.3 | Rewrite the 4 agents (`~/.pi/agent/agents/`) into task definitions | defs committed | ✅ done (2026-12-11) — live defs at `~/.pi/agent/agents/`: architect `1e3e76762344`, backend-worker `84028ac413af`, frontend-worker `c30a59aa5635`, tester `986287f8f6ae` (sha256 prefixes) |
| P0 | V0.4 | Strata probes (`/health` `/slots` `/status`, streaming, JSON mode, thinking) → `docs/strata-capabilities.md` | probe report | ✅ done (2026-12-11, commit `bb3813c`) — key: `reasoning_effort:"none"` = thinking off; `thinking_budget_tokens` int-only (0 = no cap); JSON mode grammar-enforced (502 on truncation); queuing not 503 under contention |
| P1 | V1 ∥ V2 | M1 schemas/repos/rules/clocks ∥ M2 grid/BFS/FoW/digest | `test_rules.py` ∥ `test_grid.py` | ✅ done (2026-12-11) — V1: schema.sql/content_schema.sql/database.py/repositories.py/rules.py/clocks.py + 46 tests (f8eabc6/451ea28/a154873); V2: grid.py (1544 lines: seed-deterministic gen/BFS/FoW/trap-stop/digest) + 57 tests (fe39161); full suite **196 passed** |
| P2 | V3 ∥ V4 | M3 content packs ∥ M8-lite foundation (manifest + SVGs + socket mock) | `test_content_packs.py` + populated content.db ∥ Vite build + Playwright smoke | **V3 ✅ done (2026-12-11)** — `app/content/{lorebook,module_ingest,oracles,srd_sync,srd_lookup}.py` + CLI `scripts/{sync_content_packs,ingest_module}.py`; 58 gate tests green, full suite **254 passed**; content.db populated live (325 creatures / 319 spells / 499 items via Open5e v2 `srd-2014`, 86 Datasworn oracle tables); ∥ **V4 ✅ done (2026-12-11)** — manifest + 34 original placeholder SVGs + assetLoader w/ procedural fallback + useGameSocket/mock feed + Landing + Host/Player screens (959415a…0550ae9); build ✓ 252.73 kB, Vitest 51/51, Playwright 7/7 |
| P3 | V5 ∥ V6 | M4 ws hub/state machine/time machine ∥ M8-lite screens vs mock feed | `test_state_machine.py` ∥ Playwright flow test | ✅ done (2026-12-11) — V5: state_machine.py + ws/hub.py (frozen D3 handshake, token rotation, R3 wire non-leak) + REST create/join/bootstrap + llm_seam.py (injectable LLMClient + Fake); 303 tests green (926a110/585d55b/51857e4); ∥ V6: TileActionSheet/ActionInputBar/LockInTurnButton/DiceRoller wired + host drawer + causal rewind splice + e2e flow spec; build ✓ 269 kB, Vitest 111/111, Playwright 10/10 (06b99d4…5d94abf) |
| P4 | V7 ∥ V6b | M5 LLM client + worldgen (live strata) ∥ frontend polish | live campaign-gen proof ∥ Playwright | ✅ **V7 done (2026-12-11)** — `ai/llm_client.py` (slot-aware `StrataLLMClient`: `/slots`+`/status` polling, integer thinking knobs, JSON-mode + validate/repair-once, doubling ladder cap 4096 + probe §4.3 effort-none fallback, deterministic `string_too_long` truncation repair, SSE narrator, `call_log` audit) + `ai/prompts.py` (0A/0B/0C + adjudication + narrator; 0B compactness caps) + `ai/worldgen.py` (SRD grounding content.db→corpus fallback; `creature_specs_from_srd` mapping) + hub/main wiring (optional content.db, worldgen backgrounded off socket loop, oracle roller re-seeded post-worldgen); 28 new mocked-HTTP tests → **332 green**; LIVE proof `docs/worldgen-proof.md` (314b2bd…1bbfda0): 3 factions/5 locations/7 NPCs/3 quests/3 clocks, 10×10 grid, SRD-grounded entities, non-leak PASS, 254s wall, 0B prompt caps + effort-none fallback live-verified; ∥ V6b next |
| P5 | V8 | M8-lite integration: mkcert certs + HTTPS serve + 2-phone LAN test | 2-phone join/move/d20/rewind flow | ⏳ pending |
| P6 | V9 | v1 acceptance: slot-aware orchestrator proof vs game server; phase-2 backlog | proof artifact; backlog committed | ⏳ pending |

Dependency summary: V0.1 → {V1,V2,V3,V4}; V0.2 → all; V1+V2 → V5 → V7; V3 → V7; V4 → V6 → V8; V7 → V8; all → V9. Waves P1–P4 run two tasks each (concurrency 2).

## Deferred flags (carry into later waves)

- **V1 → V5**: state machine composes `capture_turn_snapshot` → rules-validated mutations → `restore_turn_snapshot`; crit-fail twist text comes from V3 oracles (rules hook accepts text); avoid mid-turn faction creation (factions excluded from snapshot set); long rest heals living only (no resurrection); no spell-slot column in v1 schema.
- **V1 interpretation (accepted default)**: `npc_disposition` shifts BOTH baseline and per-player tracks by delta (each clamped ±100) — plan §9 "alongside" reading; one-line change in `rules.apply_npc_disposition` if ever reversed.
- **V2 → V5**: ambush interruption applies to HIDDEN hostiles only (visible ones are Pass 1's job); FoW source of truth = `FoWState.to_state_flags()` → `locations.state_flags_json` (`TileRow.revealed` derived); V5 maps `confirm_action` → `MovementOrder`, commits `final_x/final_y`, builds `GridUpdateMessage` from `MovementResult.path/newly_revealed`.
- **V2 → V1/V7**: repos consume `grid.persistence_bundle()` (re-key `ent_{seed}_{i}` placeholders to UUIDs at insert); V7 worldgen should pass CR-matched `CreatureSpec`s (current roster = SRD-approximate placeholders). **V7 status**: mapping delivered (`app/ai/worldgen.py::creature_specs_from_srd`, tested) + SRD-grounded prompt digest; injection into the FROZEN `start_campaign` grid call still deferred (V5 signature frozen — flag for a contract change if ever wanted).
- **V3 → V5/V7**: crit-fail/twist text = `oracles.load_roller(conn, seed=…)` + `roll_in_category(…)` (seed-injectable, deterministic); lore injection into M5 prompts = `lorebook.scan_recent_context(…)` keyword scanner; V7 worldgen creature picks = `srd_lookup.creatures_by_cr(conn, min, max)` (325 live-synced SRD creatures), spells = `spells_by_level`/`find_spell`, offline fallback via `corpus_root=` (Q2=c). **V7 status**: all three WIRED — hub builds each room machine with `oracle_roller` (seeded from `campaigns.oracle_seeds`, re-seeded post-worldgen with the persisted `datasworn_seed`) + `lore_conn`; worldgen SRD grounding live-proven (content.db → corpus fallback). Phase-2 M6: `lore_chunks` rows carry stable ~450/60-token boundaries + empty-BLOB embedding placeholders reserved for the indexer (schema frozen for v1).

- **Observed flake (during V7, NOT caused by it)**: `test_state_machine.py::test_full_turn_cycle_two_players` failed once on the movement assertion (`(1,4)` vs expected `(1,3)`); passed in 5+ subsequent full-suite runs. V7 touched no movement/grid code. Follow-up: check determinism of entity-occupancy ordering in that test.
- **V7 live-run findings (inform V8/V9)**: default thinking (server budget 65536) starves the 4096 client cap on worldgen 0A/0B — the probe §4.3 effort-none fallback fires as prescribed (0C completed thinking-on at 4096 with 2581 reasoning tokens). The model cannot count characters: verbose faction goals survived a repair round-trip, hence the deterministic `string_too_long` truncation repair + 0B prompt compactness caps. A failed worldgen leaves the campaign in `WORLD_GEN` (v1 persist non-transactional — rollback/retry is a V9 concern).

## Pointers

- [`HANDOFF.md`](HANDOFF.md) — session handoff context (project facts, agent setup)
- [`REVIEW.md`](REVIEW.md) — review findings; §2c = user answers; §4bis = authoritative build order
- [`docs/local_ai_dnd_architecture_plan.md`](docs/local_ai_dnd_architecture_plan.md) — architecture (schemas §4, grid §6, content §7, protocol §8, AI contracts §9)
- [`docs/strata-capabilities.md`](docs/strata-capabilities.md) — V0.4 probe report; shapes V5/V7 `llm_client.py` spec
- Open5e live-verified 2026-12-11: base `https://api.open5e.com/v2/` (v1 → 404); SRD 5.1 OGL doc key in v2 is **`srd-2014`** — the v1 key `wotc-srd` silently matches 0 rows in v2 (task brief was wrong here; V3 used `srd-2014`, verified 325/319/499); `document__key__in=` filter form required (magicitems ignores plain `document__key=`); `srd-2024` does not exist on Open5e
