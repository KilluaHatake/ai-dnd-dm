# REVIEW.md — Architecture Plan Review

> **STATUS (2026-12-12): CLOSED — all waves P0–P6 executed; v1 COMPLETE & acceptance-proven.** This review is done; do NOT re-derive it in new sessions. Current state: `PROGRESS.md` + `HANDOFF.md` §0 (handoff #2). Next work: `docs/PHASE2_BACKLOG.md`.

**Session type:** plan review ONLY — no code, no dispatches, no installs.
**Reviewed:** `docs/local_ai_dnd_architecture_plan.md` (moved here this session from
`/home/killua/Downloads/` per user instruction; the plan's own §13.1 suggestion to rename it
`docs/ARCHITECTURE.md` is optional and not done).
**Reviewed against:** `HANDOFF.md` §2–4 (handoff supersedes all prior history), repo state
verified 2026-12-11: `.pi/settings.json` holds exactly the 19 allowlisted skills; no git repo;
no `src/`/`backend/`/`frontend/` yet; `demos/` + `bin/` present.
**Purpose:** satisfies HANDOFF §7.2 / §7.2b. Future sessions read this file, confirm the open
questions below are answered, and do NOT re-derive the review.

---

## 0. Verdict

The plan is architecturally sound and mostly congruent with the handoff's core invariants:
server-owns-truth, runtime agents as plain API clients of the game server (HANDOFF §4-D1 ✓),
CPU-only side services so the GPU stays LLM-exclusive (§2 constraint ✓), and a 3-tier memory
budget of ~8.7K tokens/turn — far inside the 64K game context (§4-D4 ✓).

However it conflicts with or silently omits **8 handoff items** (C1–C8 below), and **10 open
questions (Q1–Q10) need user answers** before the affected build tasks can run. None of the
conflicts is fatal; all are resolvable by decision or by folding handoff patterns into the
build spec. Nothing blocks starting Phase 0 (scaffold/contracts) once Q1 is answered.

**UPDATE (2026-12-11, post-review Q&A):** user answered all 10 questions (§2c); environment pre-verified read-only (§2d). v1 = **MVP cut** (Q8): M1–M5 + text-only mobile grid; voice, memory RAG, PixiJS VFX/weather, and M9 hardening deferred to phase 2. ComfyUI art is a user-owned separate track; build ships placeholder SVGs (Q5). HANDOFF §4-D5 amendment applied per Q2=c. **v1 execution order: §4bis. All blockers cleared — build may start.**

---

## 1. Conflicts with HANDOFF §2–4 (explicit list)

| # | Handoff ref | Plan ref | Conflict | Resolution |
|---|-------------|----------|----------|------------|
| C1 | §7 workflow + §4-D3 (concurrency 2, subagent dispatch, HANDOFF is master) | §13.1–13.2 ("save as docs/ARCHITECTURE.md + AGENTS.md + PROGRESS.md"; "1 fresh chat session per milestone") | Plan's execution model (fresh chat per milestone, AGENTS.md as agent spec) contradicts the handoff's build workflow (one orchestrated session, subagent dispatch at concurrency 2, agents live in `~/.pi/agent/agents/`). | **Handoff wins.** Keep the plan's `PROGRESS.md` idea (useful cross-session state); skip `AGENTS.md`; §7.4 agent rewrite covers task definitions. Task breakdown in §4 below replaces §13. |
| C2 | §4-D5: "SRD rules grounding goes through RAG retrieval, never pasted whole into context" + §3 (local `dnd5e-srd` corpus: 1021 md files, RAG-indexed, CC-BY-4.0) | §7, §4B: SRD via **Open5e API → content.db structured lookups** (`srd_sync`/`srd_lookup`); separate ONNX RAG only for lore/memory | Wording conflict (structured DB lookup ≠ "RAG retrieval") **and** the plan ignores the existing local SRD corpus, adding a network dependency + a second source of truth. Spirit of D5 (targeted retrieval, never whole-SRD paste) IS preserved. | User decision (Q2). Recommendation: Open5e as primary (structured JSON fits `srd_*` tables directly), local corpus as offline fallback, and **amend D5 wording** to "targeted retrieval (RAG or structured DB), never whole-SRD paste". |
| C3 | §4-D2 (settled): orchestrator is slot-aware — poll `GET /slots` (`is_processing`) + `GET /status`, fire concurrently only when a slot is free, queue otherwise, retry on 503 | §3/§9 `ai/llm_client.py`: "async OpenAI-compatible client (streaming + JSON mode)" — **no slot-awareness, queueing, or 503 retry specified** | Plan omits the settled orchestration decision. | Fold into T7 spec: llm_client polls `/slots` before dispatch, queues when busy, retries 503. Also fulfills §6's stated next step for `demos/demo_game.py` ("upgrade into the slot-aware orchestrator"). |
| C4 | §2 model quirk: model **thinks by default**; low `max_tokens` → empty content with `finish_reason=length`; proven pattern = retry up to 3× doubling max_tokens (cap 4096), GM calls `max_tokens=1200` | `.env`: `LLM_ADJUDICATOR_THINKING=low` / `NARRATOR=none` / `WORLDGEN=high` (per-request thinking control — **unverified on strata**); no `max_tokens` policy anywhere; only a "1-retry JSON repair loop" (§13.3) | Plan assumes thinking-budget request params strata may not support, and omits the empty-content retry pattern that the demo proved necessary. WorldGen calls 0A/0B/0C emit large JSON needing generous budgets. | Probe strata first (T0.4 / Q7). llm_client must implement the doubling-retry pattern; thinking control via `chat_template_kwargs` only if the probe confirms support, else prompt-level control. |
| C5 | §2 memory lessons: headroom thin (~1.5 GiB available under load), **never raise the memory caps**, historic GPU hang from RAM starvation; §5: no heavy local jobs while strata is under load | §2 stack table + §10: adds whisper.cpp (`distil-large-v3`/`large-v3-turbo`, ≈1.5–2 GB+ RAM), Kokoro-FastAPI, fastembed, ffmpeg — **no RAM budget stated**; plus ComfyUI bulk asset generation on the same GPU that drives the monitor | Voice stack + strata under load risks exactly the RAM-starvation regime the caps were built to prevent. ComfyUI gen is a heavy GPU job on a monitor-wired inference GPU. | Voice: measure RAM with strata idle before enabling; prefer smaller whisper model for v1 (Q3). ComfyUI: only with strata stopped, or defer (Q5). |
| C6 | §4-D6 (settled): `dnd-game` (64K, parallel-2) requires soak test first — 15–30 min concurrent load, watch `/metrics` + `journalctl -k`, abort if vram_free < 1.5 GiB, hit rate < 90%, or any GPU Hang | Plan never mentions the soak; M8's LAN/voice multi-client test would be the first real parallel-2 game load | Missing gate before the first parallel-2 runtime use. | Schedule soak (T12 / pre-T10) per D6 criteria; develop and integration-test on dev profiles (congruent with §4-D4). Q4. |
| C7 | §2 hardware: **RX 9070** (Navi 48) 16 GB, 31 GB RAM | §1.4/§2: "RX 9070 **XT** + Ryzen 7 9700X"; latency claims (whisper 0.5–1.0 s, TTS audio in 2–3 s) | Cosmetic hardware mismatch; plan's latency figures were never measured on this box. | Treat all latency numbers as hypotheses; measure at M7 gate. No design change. |
| C8 | §3: agents in `~/.pi/agent/agents/` are generic drafts to be rewritten (§7.4); HANDOFF.md is the master doc | §13.1: bootstrap with `AGENTS.md` as the agent-spec file | Duplicate/competing agent-spec mechanism. | Use §7.4 rewrite of the 4 existing agents (architect, backend-worker, frontend-worker, tester) from this plan; no AGENTS.md. |

**Verified congruent (no action):** §4-D1 (runtime = API clients — plan's FastAPI server talks to
`/v1` directly ✓); §4-D3 (breakdown below sized for concurrency 2 ✓); §4-D4 (per-turn prompt
budget ~8.7K ≪ 64K ✓); invariant 6 CPU-only side services ✓ (subject to C5 RAM caveat); port map
(8000/5173/8082/8880/8081) does not collide with strata :9999; SearXNG :8081 likely the existing
pi instance (confirm, Q9).

---

## 2. Risks & open questions

### 2a. Open questions — NEED USER ANSWERS before build (status: **ANSWERED 2026-12-11 — see §2c**)

| # | Question | Blocks | Recommendation |
|---|----------|--------|----------------|
| Q1 | **Repo layout & git.** Plan §3 says scaffold `local-ai-dnd/` monorepo; project dir has no git repo. Options: (A) `git init` at `ai-dnd-dm` root, game dirs at root (`backend/`, `frontend/`, `scripts/`, `data/`, `content_packs/`; `docs/`, `bin/`, `demos/`, `HANDOFF.md` stay); (B) subdir `ai-dnd-dm/local-ai-dnd/` exactly per plan. Plan §13 also wants per-milestone `git commit` — requires git either way. | T0.1 (everything) | **A** — single repo, HANDOFF.md stays at root, `docs/` already exists. Adopt `PROGRESS.md` at root; skip AGENTS.md (C1/C8). |
| Q2 | **SRD source + D5 amendment** (see C2): Open5e API only / local `dnd5e-srd` corpus only / both? Approve rewording D5 to "targeted retrieval (RAG or structured DB)"? | T3, T7 | Open5e primary (structured, offline-after-sync) + local corpus as fallback; amend D5 wording. |
| Q3 | **Voice scope & resources.** Include M7 voice in v1? If yes: approve installing whisper.cpp + Kokoro-FastAPI + ffmpeg (+ mkcert) during the build session, and a whisper model size subject to a RAM measurement with strata idle (C5). | T9, T10 | Defer voice to Wave P5 (plan order already does); start with the smallest acceptable whisper model, measure, then upgrade. |
| Q4 | **Profile plan & soak timing.** Confirm: build/integration on `dnd-dev-128k`/`256k`; runtime target `dnd-game` (64K, parallel-2) **only after** the D6 soak passes; until then runtime runs serialized on a dev profile (D2 explicitly allows 1-slot operation). When to run the soak — before T10 LAN test, or earlier? | T10, T12 | Soak before first parallel-2 game test (T10/T12); default to serialized dev-profile runs until it passes. |
| Q5 | **ComfyUI.** Is it installed/allowed? Bulk backdrop/portrait generation needs the GPU with strata stopped (monitor is wired to it). Alternative: ship v1 with the plan's procedural fallback + 0x72/LPC sprite packs, defer ComfyUI art. | T4/T6 art, T10 polish | Defer ComfyUI; procedural fallback + sprite packs are sufficient for v1 gates. |
| Q6 | **Asset licensing.** Confirm acceptable: 0x72 DungeonTileset II, LPC collection, game-icons.net (CC-BY) — attribution requirements OK to carry in `manifest.json`/README? | T4, T6 | Verify licenses before bundling; keep attribution file. |
| Q7 | **Strata capability probes.** Authorize a tiny probe script (few requests: `/health`, `/slots`, `/status`; `stream=true`; `response_format={"type":"json_object"}`; thinking control via `chat_template_kwargs`; max_tokens-with-thinking behavior) before M5? Results shape T5/T7/T9 specs and de-risk C4/R1. | T0.4, T7 | Yes — run early (P0), cheap, and the handoff's own trap list warns about mid-run overflow being worse than early verification. |
| Q8 | **Scope/MVP.** 9 milestones incl. voice, PixiJS stage, PWA, worldgen, RAG, time machine is a large campaign. Full scope in one build, or MVP cut (e.g. M1–M5 + text-only mobile grid, no voice/ComfyUI) with the rest as phase 2? | Overall sequencing | MVP-first (Q3/Q5 recommendations already assume this); confirm. |
| Q9 | **SearXNG.** Is `127.0.0.1:8081` the same local SearXNG instance pi's `web_search` uses (shared, read-only use)? | T3 (`--from-searxng`) | Confirm; treat as shared/optional. |
| Q10 | **LAN test hardware.** How many phones are available for the M8/T10 gate, and mkcert-vs-Tailscale HTTPS preference (mic access requires trusted TLS)? | T10, T12 | User provides ≥2 phones; mkcert simplest for LAN-only. |

### 2b. Build-time risks (mitigations already placed in the §4 task table)

| # | Risk | Mitigation |
|---|------|------------|
| R1 | Strata support for streaming, JSON mode (`response_format`), and per-request thinking control is **unverified** | T0.4 probe before any LLM-dependent task; JSON-repair loop as fallback (plan §13.3 already mandates it) |
| R2 | Pass-1 strict JSON from a thinking 35B MoE can malformed-stall the table | Pydantic validation + 1-retry repair feeding validation errors back; never stall (host `force_end_input` override exists in protocol) |
| R3 | `gm_secret_plot` leak to clients (plan says excluded from `state_snapshot`; narration stream could still quote it) | Server-side filter on outbound narration + explicit test in T5 gate |
| R4 | Protocol drift between `ws/protocol.py` and `frontend/types/protocol.ts` | T0.2 parity test (single mirrored contract, checked in CI/pytest) |
| R5 | Snapshot/rollback atomicity across tables + `memory_embeddings` deletion | Single-transaction restore; M1/M4 gates already test exact pre-turn restore |
| R6 | SQLite WAL + two DBs + aiosqlite pools on thin RAM (C5) | Keep WAL + `busy_timeout`, small page cache; measure during T1; never touch strata caps |
| R7 | Voice-service + strata both non-autostart; launch order undocumented | T9 extends `bin/activate-profile.sh` notes / `scripts/README` with startup order |
| R8 | Build-session context growth (HANDOFF §5/§8: compact at phase boundaries, ≤~100K, `rag_index` src after scaffold) | Orchestrator checklist below; `/smart-compact` between waves; index `backend/`+`frontend/` after T0.1 |

### 2c. Answers (user, 2026-12-11) — status: ANSWERED

| Q | Answer | Build impact |
|---|--------|--------------|
| Q1 | **A** — `git init` at `ai-dnd-dm` root; game dirs at root (`backend/`, `frontend/`, `scripts/`, `data/`, `content_packs/`); HANDOFF/docs/bin/demos stay at root. Git init approved. | V0.1 scaffold |
| Q2 | **c** — Open5e API primary SRD source + local `dnd5e-srd` corpus (1021 files) as offline fallback. **D5 amended** (applied in HANDOFF §4). | V3 content packs; V7 worldgen |
| Q3 | **Voice DEFERRED to phase 2.** User's future plan: limit strata RAM usage or use a smaller model for actual gameplay — voice work waits on that decision. | T9 → phase 2; no voice installs in v1 |
| Q4 | As recommended: build/integration on dev profiles (256k active now); `dnd-game` (parallel-2) runtime only after the D6 soak passes; serialized single-slot until then; soak before first parallel-2 test. | V8/V9 run serialized on dev profile; soak = phase-2 gate |
| Q5 | ComfyUI exists: locally built at `/home/killua/Documents/GitHub/ComfyUI/start.sh`. **Art generation is a separate user-owned track.** Build uses placeholder values + sample SVGs we create; user swaps in real art later. | V4 ships manifest + placeholder SVG set; user note: run ComfyUI with strata stopped (monitor is on the GPU) |
| Q6 | Accepted: LPC (CC-BY-SA 3.0/GPL-3.0) + game-icons (CC-BY 3.0) attribution in README; 0x72 DungeonTileset II is CC0 (no attribution needed). | V4 attribution file |
| Q7 | Probes authorized; run at build-session start. | V0.4 → `docs/strata-capabilities.md` |
| Q8 | **MVP cut**: v1 = M1–M5 + text-only mobile grid; M6 (memory RAG), M7 (voice), M8-full (PixiJS stage/VFX/weather/sprites), M9 (hardening/export) → phase 2. Execution order: §4bis. | overall scope |
| Q9 | Confirmed: game server may use the existing SearXNG :8081 (pi's instance) read-only, optional for session-zero sync. | V3 `--from-searxng` |
| Q10 | ≥2 phones; **mkcert** (install approved for certs/HTTPS infra — needed for PWA/service-worker context; mic testing waits for phase-2 voice). | V8 certs + LAN test |

Still undecided (optional, non-blocking): §3 skill-allowlist additions (`database-architect`, `auth-implementation-patterns`) remain PROPOSED; `.pi/settings.json` untouched.

### 2d. Environment verification snapshot (2026-12-11, read-only checks)

- **strata**: UP, active profile `dnd-dev-256k` (`/health`: max_context 262144, model `qwen4-35b-a3b-ud-q4_k_xl` loaded). `models.json` contextWindow 262144 — consistent.
- **C4 largely defused**: `models.json` already configures `thinkingTokenBudgetField: "thinking_budget_tokens"`, `thinkingFormat: "openai"`, `thinkingLevelMap` (off→none, low→low, high→high, xhigh→xhigh) + `samplingParamsByThinkingLevel` — the plan's `LLM_*_THINKING` levels map onto the existing pi↔strata channel. Remaining unknowns (actual effect, `response_format` JSON mode, streaming) → V0.4 probes.
- **Ports**: 9999 (strata) + 8081 (SearXNG, pi's `pi-searxng-search-turbo`) listening; 8000/5173/8082/8880 free.
- **Installed**: ffmpeg, git, node v24.17.0 (nvm), npm, uv, rocm-smi. **Missing**: mkcert (install approved via Q10), tailscale, whisper.cpp, Kokoro, pipx; ComfyUI not in PATH but user has a local build (Q5).
- **Python 3.14.10** system-wide (plan says 3.12) — pin via uv at V0.1 (3.14 acceptable if all deps support it; decide at scaffold).
- **RAM**: only **1.4 GiB available** with strata loaded (30 GiB total) → voice stack (~2–3 GB) infeasible alongside an active strata session; supports Q3 deferral. VRAM ~14.9/15.9 GiB used (model + KV resident; normal under caps).
- **Licenses**: 0x72 DungeonTileset II = CC0 (code MIT); LPC = CC-BY-SA 3.0 / GPL-3.0 dual (attribution + share-alike on assets; fine for local non-distributed use; credit in README per Q6); game-icons.net = CC-BY 3.0 (credit).
- **Git**: no repo anywhere up the tree → Q1=A applies (`git init` at root).

---

## 3. Skill-allowlist changes (proposal — SUPERSEDED: applied via launcher in the setup session; record in §7)

Current `.pi/settings.json` verified: exactly the 19 paths listed in HANDOFF §3.

**Strictly required by the plan: none** — the 19 cover the stack (TDD, python-design-patterns,
systematic-debugging, lint-and-validate, deslop, frontend-design, playwright-*, commit/git flow,
dnd5e-srd, game-facilitator, linux-troubleshooting). HANDOFF §7.3 says change the allowlist only
if the plan needs a skill outside the 19.

**Recommended additions** (map to the plan's riskiest surfaces; user decides):

| Skill | Why |
|-------|-----|
| `database-architect` | M1/M3/M4 are schema-heavy: two SQLite DBs, snapshot/rollback receipts, JSON-blob columns |
| `auth-implementation-patterns` | `player_token`/host-role boundaries and `gm_secret_plot` isolation are token/access-boundary work (R3) |
| `python-performance-optimization` *(optional)* | M7 voice-pipeline latency profiling (STT <1.5 s, TTS first-audio 2–3 s goals) |

Proposed edit to `.pi/settings.json` (add a comma to the last entry, append paths; 19 → 21, or
22 with the optional one):

```json
    "~/.agents/skills/linux-troubleshooting",
    "~/.agents/skills/database-architect",
    "~/.agents/skills/auth-implementation-patterns"
  ]
```

**Status (setup session, same day): RESOLVED & APPLIED — see §7.** The caveat is settled: the
plain-name project list does NOT restrict auto-discovery (project was trusted; all 53
well-formed skills loaded; confirmed in pi 1.9.0 source `resource-loader.js`). The allowlist is
now enforced at launch via `bin/pi-game.sh` (`--no-skills` + explicit `--skill` flags);
`.pi/settings.json` was updated to the 21 kept paths as documentation.
`python-performance-optimization` stayed out (phase-2 voice candidate);
`react-testing` + `vercel-react-best-practices` were added.

---

## 4. Task-breakdown draft (for the LATER build session — concurrency 2)

> **Scope note (post-answers):** the table below is the full-scope (9-milestone) reference. v1 ships only the MVP cut — see **§4bis**. Phase-2 deferrals: T8 (M6 memory), T9 (M7 voice), T6's PixiJS VFX/weather/sprite layers, T11 (M9).

Dispatch rules: max **2** concurrent subagent tasks (HANDOFF §4-D3); tests first where possible
(§7.5); tasks touching live strata (T7, T12) are serialized with explicit profile management;
`/smart-compact` at every wave boundary (§8); `rag_index` on `backend/`+`frontend/` after T0.1 (§8.3).

| Wave | ID | Task (plan milestone) | Agent | Depends | Acceptance gate |
|------|----|----------------------|-------|---------|-----------------|
| P0 | T0.1 | Repo decision (Q1), git init, monorepo scaffold per plan §3 (backend pyproject+pytest, frontend Vite/TS/Tailwind/PixiJS, `scripts/`, `data/` gitignored, `content_packs/`, `PROGRESS.md`) | backend-worker | Q1 | empty backend/frontend builds pass |
| P0 | T0.2 | **Contract freeze**: `ws/protocol.py` envelopes + `ai/schemas.py` Pass-1 JSON + mirrored `frontend/types/protocol.ts` + parity test | architect → backend-worker | T0.1 | parity test green; unblocks all parallelism |
| P0 | T0.3 | Rewrite the 4 generic agents (`~/.pi/agent/agents/`) into task definitions from this plan (HANDOFF §7.4) | orchestrator + user | — | defs committed |
| P0 | T0.4 | Strata capability probes (Q7): stream / JSON mode / thinking control / max_tokens behavior → `docs/strata-capabilities.md` | tester | Q7 | probe report; shapes T5/T7/T9 |
| P1 | T1 | M1: `schema.sql`, `content_schema.sql`, `database.py`, `repositories.py` (snapshot/rollback), `rules.py`, `clocks.py` | backend-worker | T0.1, T0.2 | `test_rules.py`: crit success/fail, dead-NPC reject, HP clamps, per-player dispositions, clock trigger, atomic rollback |
| P1 | T2 | M2: `grid.py` — procedural generation, BFS reachable tiles, FoW, trap/ambush interruption, Spatial Digest | backend-worker | T0.2 | `test_grid.py`: wall blocking, move range, FoW radius, hidden-trap early stop |
| P2 | T3 | M3: content packs — `srd_sync`, `srd_lookup`, `oracles`, `lorebook`, `module_ingest`, `lore_retriever` + CLI scripts | backend-worker | T0.2, **Q2** | `test_content_packs.py` + populated `content.db` (sample module + lorebook) |
| P2 | T4 | M8a: frontend foundation — `manifest.json`, `assetLoader` procedural fallback, `useGameSocket` vs mock feed, Landing skeleton | frontend-worker | T0.2 | Vite build + Playwright smoke |
| P3 | T5 | M4: `ws/hub.py`, `ws/protocol.py`, `engine/state_machine.py`, time machine (rewind/regenerate), `host_director_note`, `trigger_long_rest` | backend-worker | T1, T2 | `test_state_machine.py`: 2-player cycle + exact pre-turn rewind restore; **incl. secret-plot non-leak test (R3)** |
| P3 | T6 | M8b: Host stage — `HostCanvasStage`, `vfxEngine`, `spriteAnimator`, `HostScreen` + HUD rails vs simulated feed | frontend-worker | T4 | Playwright visual checks; sprite tween + weather/VFX render |
| P4 | T7 | M5: `llm_client.py` (**slot-aware queue per D2 + doubling-retry per §2 quirk + JSON repair**), `prompts.py`, `worldgen.py` (Pass 0 A/B/C + hidden plot) | backend-worker | T5, T3, T0.4 | Live integration on dev profile: campaign w/ 10×10 grid + secret plot, 3 real turns, 1 Long Rest dream |
| P4 | T8 | M6: `engine/memory.py` — 3-tier assembly, fastembed CPU embeddings, keyword lorebook scan, chapter summaries | backend-worker | T1, T3 | `test_memory.py`: deterministic keyword triggers; turn-2 event retrieved Top-3 at turn 21 |
| P5 | T9 | M7: voice — `start_voice_services.sh`, `stt.py`, `tts.py` (SentenceStreamBuffer), `voices.py`; **RAM budget measured first (C5/Q3)** | backend-worker | T5, T0.4, **Q3** | `test_tts_parser.py`; measured STT/TTS latency on this box (replaces C7's assumed numbers) |
| P5 | T10 | M8c: mobile PWA — `GridMap`, `TileActionSheet`, `DiceRoller`, `ActionInputBar`, voice hooks, `setup_certs.sh`, FastAPI static/HTTPS serve | frontend-worker | T6, T7, **Q4, Q5, Q10** | 2 phones over LAN HTTPS: move, action sheet, voice action, d20, rewind, OOC note, streamed narration |
| P6 | T11 | M9: save/resume via `player_token`, offline voice fallback, Campaign Chronicle export (+ optional Secret Plot Reveal) | backend-worker + tester | T7–T10 | Restart backend mid-campaign → exact state restore, 2 more turns played |
| P6 | T12 | **Acceptance** (HANDOFF §7.5): D6 soak on `dnd-game` if parallel-2 chosen (Q4); re-run parallel proof as slot-aware orchestrator against the game server (upgrades `demos/demo_game.py` artifact, §6); final transcript artifact | orchestrator + tester | T11, soak | Soak within D6 abort criteria OR serialized fallback; parallel wall-time proof recorded |

Dependency summary: `T0.1 → {T1,T2,T3,T4}`; `T0.2 → all`; `T1+T2 → T5 → {T7,T9}`; `T3 → {T7,T8}`;
`T4 → T6 → T10`; `T7 → T10`; everything → `T11 → T12`. Waves respect concurrency 2; each task is
one subagent dispatch sized to a milestone slice.

**Orchestrator-owned (not dispatchable):** profile management (`bin/activate-profile.sh`, strata
has no autostart), soak execution, user-consent gates (Q1–Q10, installs), compaction at wave
boundaries, `rag_index` after T0.1, final acceptance sign-off.

---

## 4bis. v1 MVP execution plan (post-answers — THIS is the build start order)

Scope per Q8: M1–M5 + text-only mobile grid (M8-lite). No voice, no memory RAG, no PixiJS VFX/weather, no ComfyUI art (placeholder SVGs instead). Same dispatch rules (concurrency 2, tests first, compact at wave boundaries). Live-strata tasks run serialized on a dev profile (Q4).

| Wave | ID | Task | Agent | Depends | Acceptance gate |
|------|----|------|-------|---------|-----------------|
| P0 | V0.1 | `git init` at repo root (Q1=A); scaffold at root: `backend/` (pyproject + pytest; pin Python via uv — system is 3.14.10 vs plan's 3.12), `frontend/` (Vite/TS/Tailwind; PixiJS optional dep, unused in v1), `scripts/`, `data/` + `certs/` + `node_modules` gitignored, `content_packs/`, `PROGRESS.md` | backend-worker | — | empty backend/frontend builds pass; initial commit |
| P0 | V0.2 | Contract freeze: `ws/protocol.py` + `ai/schemas.py` Pass-1 JSON + `frontend/types/protocol.ts` mirror + parity test | architect → backend-worker | V0.1 | parity test green; unblocks all parallelism |
| P0 | V0.3 | Rewrite the 4 agents (`~/.pi/agent/agents/`) into task definitions from plan + this REVIEW (HANDOFF §7.4) | orchestrator + user | — | defs committed |
| P0 | V0.4 | Strata probes (Q7): `/health` `/slots` `/status`; `stream=true`; `response_format json_object`; `thinking_budget_tokens` effect (field pi already uses per models.json); max_tokens-with-thinking behavior → `docs/strata-capabilities.md` | tester | build-session start | probe report; shapes V5/V7 specs |
| P1 | V1 ∥ V2 | M1: schemas + repositories (snapshot/rollback) + rules + clocks ∥ M2: grid gen/BFS/FoW/trap-interruption/Spatial Digest | backend-worker ∥ backend-worker | V0.1, V0.2 | `test_rules.py` ∥ `test_grid.py` (gates per §4) |
| P2 | V3 ∥ V4 | M3: content packs — Open5e primary + local-corpus fallback (Q2), oracles, lorebook parser, module ingest, retriever + CLIs (SearXNG optional, Q9) ∥ M8-lite foundation: `manifest.json` + **sample SVG placeholder set** (Q5) + assetLoader fallback + `useGameSocket` (mock feed) + Landing + attribution file (Q6) | backend-worker ∥ frontend-worker | V0.2; Q2 | `test_content_packs.py` + populated `content.db` ∥ Vite build + Playwright smoke |
| P3 | V5 ∥ V6 | M4: ws hub + state machine + time machine + director note + long rest (incl. secret-plot non-leak test R3) ∥ M8-lite screens vs mock feed: text-first Host view (backdrop crossfade + subtitles + simple grid render), PlayerScreen mobile grid, character builder, dice UI, action sheet, director drawer — no VFX/weather/sprites | backend-worker ∥ frontend-worker | V1,V2 / V4 | `test_state_machine.py` (2-player cycle + exact rewind) ∥ Playwright flow test |
| P4 | V7 ∥ V6b | M5: `llm_client.py` (slot-aware queue D2 + doubling-retry §2 + JSON repair; thinking levels via channel confirmed by V0.4) + `prompts.py` + `worldgen.py` — live strata, dev profile ∥ frontend polish not needing V7 (character sheet, quest + clock panels vs mock) | backend-worker ∥ frontend-worker | V5,V3,V0.4 / V6 | live: campaign gen (grid + secret plot), 3 real turns, 1 Long Rest dream ∥ Playwright |
| P5 | V8 | M8-lite integration: real backend + mkcert certs (`scripts/setup_certs.sh`, Q10) + FastAPI static/HTTPS serve; 2-phone LAN test — text-only actions (no mic), serialized profile (Q4) | frontend-worker + tester | V6/V6b, V7 | 2 phones: join, move, action sheet, d20, rewind, OOC note, narration subtitles |
| P6 | V9 | v1 acceptance: serialized slot-aware orchestrator proof against the game server (upgrades `demos/demo_game.py` artifact, HANDOFF §6/§7.5); phase-2 backlog into `PROGRESS.md` | orchestrator + tester | V8 | proof artifact recorded; backlog committed |

**v1 dependency summary:** V0.1 → {V1,V2,V3,V4}; V0.2 → all; V1+V2 → V5 → V7; V3 → V7; V4 → V6 → V8; V7 → V8; all → V9. Waves P1–P4 each run two tasks (concurrency 2).

**Phase-2 backlog (out of v1):** T8 = M6 hybrid memory (lorebook scan + fastembed RAG + summaries); T9 = M7 voice (prerequisite: user limits strata RAM or picks a smaller gameplay model — Q3); M8-full = PixiJS host stage, weather/VFX, sprite animation (T6 remainder); T11 = M9 hardening + chronicle export; real-art swap via user's ComfyUI at `/home/killua/Documents/GitHub/ComfyUI/start.sh` (run with strata stopped — monitor is on the GPU); `dnd-game` soak (D6) before any parallel-2 runtime.

---

## 5. Minor findings (no handoff conflict; fix during build)

- Plan §8 `submit_dice_roll` says "cryptographic `random.randint`" — `random` is not
  cryptographic; use `secrets`/`SystemRandom` for player-facing rolls.
- `player_token` travels in the WS query string (`?token=*** → visible in server/proxy logs;
  prefer auth in first WS message or header, with rotation on reconnect.
- Open5e sync needs network at sync-time only (plan says offline during play ✓) — make
  `sync_content_packs.py` output reproducible/committable so builds don't depend on network.
- Plan hardware text says RX 9070 **XT** / Ryzen 7 9700X; handoff says RX 9070 (Navi 48), 31 GB
  RAM — correct the plan doc if it's ever used as a spec source (C7).

---

## 6. Actions taken this session

1. Moved plan: `/home/killua/Downloads/local_ai_dnd_architecture_plan.md` →
   `/home/killua/ai-dnd-dm/docs/local_ai_dnd_architecture_plan.md` (user instruction; item 6).
2. Wrote this file (only file created; no settings edits applied, no code, no dispatches,
   no installs — per session constraint).
3. (Follow-up, same day) Recorded user answers to Q1–Q10 → §2c; added environment verification snapshot → §2d; added v1 MVP execution plan → §4bis.
5. `.pi/settings.json` untouched at review time — **superseded**: the setup session applied the curation (items 6–8, §7).
6. (Setup session) Curated the skill allowlist to 21: installed `fastapi` (official fastapi/fastapi) + `vite` (antfu/skills) via find-skills; kept database-architect, auth-implementation-patterns, react-testing, vercel-react-best-practices from the global pool; disabled 34 (the settings array is documentation only — discovery ignores it, verified in source). Created `bin/pi-game.sh` launcher (`--no-skills` + 21 explicit `--skill` flags; `PI_GAME_DRY_RUN=1` prints the command); updated `.pi/settings.json` to the 21 kept paths.
7. (Setup session) Extensions/tooling: installed LSP servers `ruff 0.17.7` + `ty 1.4.0` (uv tool) and `@biomejs/biome 2.6.10` (npm -g) for the pi-lsp built-in catalog (no `pi-lsp.json` needed); smoke-tested end-to-end via `lsp_diagnostics` (ty caught str→int, ruff caught F401, biome caught `noDebugger`). Installed `mkcert v1.4.4` → `~/.local/bin` (Q10 approval; `mkcert -install` still needs sudo at V8). Verified: git identity set, sqlite3 present, uv has CPython 3.12.13 (V0.1 pins `--python 3.12`), Open5e reachable at `https://api.open5e.com/v1/` (root `/1/…` 404s — V3 sync must use `/v1/`), strata `/slots` = 1 slot on dnd-dev-256k (2 concurrent subagents queue server-side — waves serialize, not fail).
8. (Setup session) Updated HANDOFF §3 (curation resolved, launcher, subagent caveat) + §7.0b (launch via `bin/pi-game.sh`).

---

## 7. Setup record — skills & extensions (2026-12-11, post-review session)

User directive: make the skill changes for the project (add missing via find-skills, disable
unneeded) and add required extensions so the build session starts fully configured. **All applied.**

### 7a. Mechanism (verified against pi 1.9.0 source, not just docs)

- Project `.pi/settings.json` `skills` array does **not** restrict auto-discovery: project is
  trusted (`~/.pi/agent/trust.json`), the old 19-path array loaded, yet all 53 well-formed
  skills were available this session. `dist/core/resource-loader.js`: with `noSkills`, skill
  paths = CLI `--skill` entries only; otherwise discovery + settings + CLI merge. `-path`/`!`
  entries are the package-resource mechanism and do not prune `~/.agents/skills` discovery
  (matches HANDOFF §3's earlier caveat — now proven, not assumed).
- **Decision (user-proposed, source-confirmed):** deterministic allowlist = `--no-skills` +
  explicit `--skill <dir>` flags, wrapped in **`bin/pi-game.sh`** (21 skills; always `cd` to
  repo root; missing dirs warn+skip; `PI_GAME_DRY_RUN=1` prints the command). Build sessions
  must start pi through this script; plain `pi` still loads all 57.
- Subagents: the extension spawns `pi` with fixed argv (no skill-flag forwarding) → subagents
  see the full discovered set (~3k extra prompt tokens each; harmless). A local extension patch
  could curate them — deferred, not needed for v1.

### 7b. The 21 kept

dnd5e-srd · brainstorming · concise-planning · find-skills · skill-token-optimizer ·
test-driven-development · systematic-debugging · lint-and-validate · deslop · commit ·
linux-troubleshooting · **fastapi** (new) · python-design-patterns · **database-architect** ·
**auth-implementation-patterns** · **vite** (new) · frontend-design · **react-testing** ·
**vercel-react-best-practices** · playwright-best-practices · playwright-cli.

Dropped from the old 19: game-facilitator (phase-2 playtest candidate; its generator
scripts/references remain on disk as `prompts.py` material), create-branch, create-pr,
git-pushing (no remote/PR flow in v1 — re-enable via `bin/pi-game.sh` if that changes).
Disabled (34, still installed): alerting-irm, create-branch, create-pr, dashboarding,
docker-patterns, documentation-generation-doc-generate, game-facilitator, gguf-quantization,
git-pushing, gradle-best-practices, hip-rocm, intellikit-linex-profiling,
java-coding-standards, kafka-python-client, kafka-shadowtraffic, kafka-shadowtraffic-java,
llama-params-optimizer, magpie-kernel-evaluator, moat-cuda-to-rocm, openapi-spec-generation,
prefect, prometheus-cardinality-troubleshooter, prometheus-configuration,
prometheus-label-strategy, promql, python-performance-optimization (phase-2 voice candidate),
react-hook-form, rocprof-compute-kernel-bottleneck, spring-webflux, springboot-patterns,
springboot-security, tanstack-query, typespec-api-operations, wine-proton-expert.

Considered & skipped: `websocket-engineer` (jeffallan, 7.6K — Redis/clustering/sticky-session
guidance, wrong fit for a single-process LAN hub; FastAPI skill + plan cover WS),
`tailwind-4-docs` (lombiq, 20.4K — requires a user-initialized, license-ambiguous docs
snapshot; `frontend-design` covers Tailwind), SQLite skills (all ≤3.5K installs /
auto-generated repos; `database-architect` suffices), PixiJS (phase 2 — search then).

### 7c. Extensions & tooling

- **LSP**: pi-lsp's built-in catalog needs no config file — installed its three relevant
  defaults: `ruff 0.17.7` + `ty 1.4.0` (`uv tool install`) and `@biomejs/biome 2.6.10`
  (`npm -g`). Smoke-tested end-to-end through `lsp_diagnostics`: ty flagged a str→int
  assignment, ruff flagged F401, biome flagged `noDebugger`. Routing: `.py` → ty+ruff;
  `.ts/.tsx/.json/.css/…` → biome. Unavailable catalog defaults are skipped silently.
  Authoritative checks still come from the repo's own pytest/biome/ruff/tsc commands.
- **mkcert v1.4.4** → `~/.local/bin/mkcert` (Q10 approval). Remaining user step:
  `mkcert -install` (sudo) before V8 phone LAN testing.
- **Python pin settled**: uv already has CPython **3.12.13** → V0.1 scaffolds with
  `uv venv --python 3.12` (plan's 3.12; system 3.14.10 untouched).
- **Verified present**: git identity (Abhishek Singh / KilluaHatake noreply — commits will
  work), sqlite3 CLI, network to skills.sh / npmjs / github / open5e.
- **strata**: `/slots` = **1 slot** on dnd-dev-256k (parallel-1). Two concurrent subagents
  still dispatch — the second queues server-side (waves serialize, not fail). Parallel-2
  (`dnd-game`) remains soak-pending (D6); not needed for v1.
- Existing extensions unchanged: subagent, pi-local-rag, pi-smart-compact,
  pi-searxng-search-turbo, pi-chrome-devtools, pi-lsp, pi-hashline-readmap, pi-llama-swap
  (pi-rtk-optimizer: config only, not loaded — per HANDOFF §3).

### 7d. Remaining user steps (the complete list)

1. Start build sessions with **`bin/pi-game.sh`** (not plain `pi`); on first launch confirm
   the skill set is the curated 21 (e.g., ask "do you have a kafka skill?" → should be no).
2. `mkcert -install` (sudo) — once, before V8 LAN/phone testing.
3. Optional, only if parallel-2 runtime is ever wanted: `dnd-game` soak (D6) first.

**Nothing else is open — implementation can start.**
5. `.pi/settings.json` untouched — §3 allowlist additions remain PROPOSED (user undecided; not a blocker).

**Next step:** all blockers cleared and the environment is fully configured (§7). Build session: HANDOFF §7 checklist (strata already up on 256k; start pi via **`bin/pi-game.sh`**) → V0.3 agent rewrite → waves per §4bis. This file is the review of record per HANDOFF §7.2b — do not re-derive.
