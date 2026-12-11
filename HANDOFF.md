# AI D&D Dungeon Master — Project Handoff

State snapshot: 2026-12-11. Read this FIRST in any new session; it supersedes old chat history.
Project dir: `/home/killua/ai-dnd-dm` (demo POC in `demos/`).

## 0. HANDOFF #2 — v1 COMPLETE (2026-12-12) — READ THIS FIRST

**Status:** v1 shipped and acceptance-proven. All REVIEW §4bis waves P0–P6 complete. Public repo: **https://github.com/KilluaHatake/ai-dnd-dm** (gh CLI authenticated as KilluaHatake; `main` tracks `origin`; push after doc commits). README.md is the stranger-proof setup guide.

**Gates (all green):** `cd backend && uv run pytest -q` → **345** · `cd frontend && npm run build` ✓ · `npx vitest run` → **145** · `npx playwright test` → **11** · served gate `npx playwright test --config playwright.served.config.ts` → **2** · live proof `docs/acceptance-proof.md` (real strata: worldgen 269 s, live turn 59 s, rewind <0.1 s, 0 R3 leaks/90 frames, slot contention queued→200 no 503s).

**Run/serve:** `scripts/serve_game.sh` (knobs: `HOST`/`PORT`/`DATA_DIR`/`LLM_MODE=live|fake`/`SERVE_TLS`/`SKIP_BUILD`) → http://<lan-ip>:8000 · phone runbook `docs/LAN_TEST.md` · HTTPS opt-in: `scripts/setup_certs.sh` + `SERVE_TLS=1`.

**Pending at handoff:**
1. User's physical 2-phone LAN run (`docs/LAN_TEST.md`) — the only unproven v1 step.
2. LICENSE file — repo is public, README says all-rights-reserved; user picks (MIT / Apache-2.0).
3. v1.1 candidate: host settings page (GM model/thinking from UI) — design in `docs/PHASE2_BACKLOG.md` §"v1.1 candidates"; user deferred ("keep v1 as is").
4. Phase-2 feature work: `docs/PHASE2_BACKLOG.md` (M6 RAG memory, M7 voice, M8-full visuals, M9 hardening, D6 soak, frozen-contract items) — **the backlog to continue in a new session**.
5. `bin/pi-game.sh` uncommitted (user's `pi --resume` launcher tweak).

**New-session protocol:**
- Read order: this §0 → `PROGRESS.md` (wave log/final state) → `docs/PHASE2_BACKLOG.md` → `docs/contract-freeze.md` (frozen wire protocol — flag gaps, NEVER edit frozen files).
- Build via pi subagents (defs: `~/.pi/agent/agents/{architect,backend-worker,frontend-worker,tester}.md`); the game RUNTIME talks to strata directly, not via pi (§1).
- Hard-won lessons: RAM headroom is thin (~1.5 GiB under load; §2 memory lessons binding — never raise strata caps) → dispatch ONE worker at a time under pressure; workers commit in SMALL increments (engine crashes mid-run expected; uncommitted WIP survives disk, and orphaned test servers holding SQLite locks cause "hung pytest" — `pkill -f "uvicorn|vite|playwright"` clears them); lane discipline (disjoint file ownership; PROGRESS.md orchestrator-owned during waves); tests use throwaway DBs (`/tmp/ai-dnd-dm-e2e`).
- Strata facts (§2 below still current): 1 slot shared with the orchestrator → queue, never 503; default thinking starves the 4096 cap → effort-none fallback is the working path; JSON mode grammar-enforced (502 on truncation → doubling retry).
- Telegram: status bot `qwen35b_pi_bot`, chat 166343260, token `~/.pi/agent/.telegram-token` (curl sendMessage works; final v1 status sent 2026-12-12).
- §1–§7 below = the ORIGINAL pre-build handoff (2026-12-11). §2 (inference infrastructure) remains the current source of truth for strata/hardware; its review era is CLOSED — do not re-derive (see REVIEW.md status banner + PROGRESS.md).

## 1. Goal

A D&D-style game where a local LLM acts as Dungeon Master. The **runtime** game (GM agent,
player agents, game server) talks to strata's OpenAI-compatible API directly — it is NOT built
on pi subagents. Pi + subagents are only used to **build** the game (parallel dev tasks in
isolated contexts).

## 2. Inference infrastructure (verified 2026-12-11)

- Server: strata (engine 0.1.76 HIP / control 0.1.78), model `qwen4-35b-a3b-ud-q4_k_xl`,
  `http://localhost:9999/v1`. Endpoints used: `/health`, `/v1/models`, `/v1/chat/completions`,
  `/props`, `/status`, `/slots`, `/metrics`.
- Hardware: AMD RX 9070 (Navi 48) 16 GB VRAM, 31 GB RAM, monitor wired to the inference GPU.
  A GPU hang garbles/kills the display — VRAM headroom matters.
- Launch configs (named) in `~/.local/state/strata/launch/`:
  | preset | context | parallel | kv-resident | memory-limit-mib | status |
  |---|---|---|---|---|---|
  | dnd-dev-256k | 262144 | 1 | 65536 | 21500 | **active** |
  | dnd-dev-128k | 131072 | 1 | 32768 | 21000 | daily-driver candidate |
  | dnd-game | 65536 | 2 | 20480 | 19000 | **soak test pending** |
- `~/.pi/agent/models.json` provider `strata`: `contextWindow` must be ≤ active profile's
  max-context (currently 262144). Patch it when switching profiles.
- Pinned K/V RAM ≈ 10 KiB/token/slot (262144 → 2.58 GiB). Unused context costs reservation,
  not speed; prompt-prefix caching makes long contexts cheap per turn (~99% reuse observed).
- **Memory lessons (do not regress):**
  - Historic GPU Hang crash: two ~46K-token prompts on parallel-2 with NO RAM cap.
  - Fixes now in place: `--memory-limit-mib` caps (engine parks its own RAM experts instead
    of starving the desktop), smaller contexts, `vm.swappiness=40`
    (`/etc/sysctl.d/99-gaming-llm-vm.conf` + udev `/etc/udev/rules.d/99-zram-tuning.rules`
    overrides CachyOS's 150 — keep lexical order 30- before 99-).
  - Swap: zram zstd 15.4 GiB (prio 100) + 32 GiB NVMe swapfile (prio 10). Headroom is thin
    (~1.5 GiB available under load) — **never raise the memory caps**.
  - Engine RSS > cap is normal: RSS includes mmap'd GGUF file pages (clean/reclaimable);
    the guard's anon accounting is what the cap bounds.
- **Model quirk:** it thinks by default; low `max_tokens` returns empty content with
  `finish_reason=length`. Working pattern (see `demos/demo_game.py`): `ask()` retries up to
  3× doubling max_tokens (cap 4096); GM calls use `max_tokens=1200`.
- Health benchmarks under caps: expert cache hit 94%, KV VRAM hit 99%, decode ~84 tok/s,
  prefill ~1200 tok/s. Caps are not hurting throughput.

## 3. Installed assets

- **Subagent extension**: `~/.pi/agent/extensions/subagent/` (symlinked from pi release
  examples). Limits: 8 parallel tasks, concurrency 4 — **cap game/dev LLM concurrency at 2**
  (useful slot count on this hardware).
- **Agents** in `~/.pi/agent/agents/`: `architect` (read-only: read/grep/find/ls),
  `backend-worker`, `frontend-worker`, `tester` (all inherit the strata qwen4 model).
  They are still GENERIC drafts — rewrite into real task definitions once the plan lands.
- **Skills** (global, `~/.agents/skills/`):
  - `game-facilitator` — complete + security-scanned (MIT; 3 read-only Deno scripts:
    npc/complication generators, session notes). Backbone material for the GM system prompt.
  - `dnd5e-srd` — SKILL.md patched (upstream shipped without its corpus). Real SRD 5.1 corpus:
    1021 md files in `references/` (CC-BY-4.0, keep `references/Legal.md` for attribution),
    indexed into local RAG (2282 chunks). Search via `rag_query`/`grep`, cite `[topic/file.md]`.
    The Python search scripts its SKILL.md mentions do NOT exist — ignore them.
- **Extension**: `pi-rtk-optimizer` (global) — review necessity in the new session.
- **Skills — curation resolved 2026-12-11 (setup session; record in REVIEW.md §7)**: all 57
  skills remain installed in `~/.agents/skills/` (nothing archived). The project
  `.pi/settings.json` → `skills` array (21 paths) is **additive documentation, NOT an
  allowlist** — verified against pi 1.9.0 source (`dist/core/resource-loader.js`): discovery
  and settings-listed skills all load unless `--no-skills` is passed, in which case only
  explicit `--skill` entries remain.
- **Launch mechanism (use this)**: `bin/pi-game.sh` wraps
  `pi --no-skills --skill ~/.agents/skills/<name> …` for the 21-skill curated set
  (`PI_GAME_DRY_RUN=1 bin/pi-game.sh` prints the command; missing dirs warn+skip).
  Start build sessions through it. Keep: dnd5e-srd, brainstorming, concise-planning,
  find-skills, skill-token-optimizer, test-driven-development, systematic-debugging,
  lint-and-validate, deslop, commit, linux-troubleshooting, fastapi,
  python-design-patterns, database-architect, auth-implementation-patterns, vite,
  frontend-design, react-testing, vercel-react-best-practices, playwright-best-practices,
  playwright-cli. Newly installed via find-skills: `fastapi` (official fastapi/fastapi
  repo, 17.8K installs) and `vite` (antfu/skills, 44K). Disabled (34 — kafka-*,
  prometheus-*/promql, spring*, java-*, ROCm/GPU-profiling, gguf-quantization,
  llama-params-optimizer, prefect, gradle, typespec, openapi-spec-generation,
  docker-patterns, dashboarding, alerting-irm, documentation-generation, game-facilitator,
  create-branch, create-pr, git-pushing, react-hook-form, tanstack-query,
  python-performance-optimization, wine-proton-expert): still installed, just not loaded
  via the launcher; edit `bin/pi-game.sh` to change the set.
- **Subagent caveat**: the subagent extension spawns `pi` with fixed argv
  (`--mode json -p --no-session [--model] [--thinking] [--tools]`) — launcher skill flags
  do NOT propagate; subagents see the full discovered set (~3k extra prompt tokens,
  harmless). Curating them would need a local extension patch — deferred, not needed for v1.
- **Project trust**: already granted — `~/.pi/agent/trust.json` lists
  `/home/killua/ai-dnd-dm: true`; no re-prompt expected.
- `game-facilitator` is disabled as a pi skill during the build (phase-2 playtest candidate);
  its generator scripts/references stay on disk as `prompts.py` material (§3 above).
- `pi-rtk-optimizer` extension dir has no entry point (config.json only) — not loaded; ignore.
- **strata has no systemd service** — it never auto-starts after a boot. Use
  `~/ai-dnd-dm/bin/activate-profile.sh {256k|128k|game}`: patches models.json
  contextWindow for the profile and prints the launch command.

## 4. Decisions (settled — do not relitigate)

1. Runtime game agents are API clients of a game server, not pi subagents.
2. Orchestrator is **slot-aware**: poll `GET /slots` (`is_processing`) + `GET /status`;
   fire concurrently only when a slot is free; queue otherwise; retry on 503.
   Game logic works on 1 slot (serialized turns); 2 slots ≈ 2× throughput.
3. Subagent/dev concurrency capped at 2.
4. Game runtime context 64K is sufficient; dev uses 128k/256k profiles.
5. SRD rules grounding goes through targeted retrieval — RAG or structured DB lookup — never pasted whole into context. *(Amended 2026-12-11 per REVIEW.md Q2=c: Open5e content.db primary + local dnd5e-srd corpus fallback.)*
6. Parallel-2 (`dnd-game`) requires a soak test first: 15–30 min concurrent load, watch
   `/metrics` (`vram_free_mib`, KV hit rate) + `journalctl -k -f` for amdgpu resets.
   Abort if vram_free < 1.5 GiB, hit rate < 90%, or any `GPU Hang`.

## 5. Known traps

- The assistant session's own context is the single biggest KV consumer — compact
  (`/smart-compact`) at phase boundaries; don't let a session grow past ~100K.
- Don't run heavy local jobs (big clones, index builds) while strata is under load.
- VIPS-WARNING toast about `vips-openslide.so` / `libopenslide.so.1` is cosmetic (Arch
  libvips ships the plugin without its runtime dep). Fix: `sudo pacman -S openslide`
  or disable the module file. Not a system problem.
- `edit` tool anchors go stale after any mutation — re-grep/re-read before editing.
- While the assistant is mid-turn, its own request occupies a slot; keep prompts lean.

## 6. Proof artifacts so far

- `demos/demo_game.py` — GM + 2 players (Grimjaw fighter, Sylvie rogue), ThreadPoolExecutor
  2 workers; scenario "The Crypt of the Ashen Bell".
- `demos/demo_transcript.txt` — parallel proof: player turns 4.7s+4.9s in 4.9s wall
  (sequential would be 9.6s); round 2: 5.1s vs 9.7s.
- Next step for this artifact: upgrade into the slot-aware orchestrator.

## 7. Build-session workflow

Prep was completed 2026-12-11 (skill triage, agent drafts, helper script, this doc).
The build session starts here and does NOT redo prep:

**Opening prompt for a new session** (paste as the first message after starting pi
via `bin/pi-game.sh` from the repo root):

```text
Read HANDOFF.md first — it supersedes everything — then REVIEW.md
(§2c answers, §4bis = the v1 build order, §7 = environment setup record).
Do not redo prep or re-derive the review; do not relitigate HANDOFF §4.

Verify the environment (read-only): curl -s localhost:9999/health and /slots —
if strata is down, ask me to run bin/activate-profile.sh 256k and launch it.
Check your own skill list: is any disabled skill present (e.g. kafka or
promql)? It must be NO — if present, stop and relaunch via bin/pi-game.sh.
Confirm the subagent tool is present.

Scope: v1 = the MVP cut in REVIEW §4bis — M1–M5 + text-only mobile grid
(FastAPI + SQLite + WebSocket backend; Vite/TS/React frontend; placeholder SVG
art). Voice, memory RAG, PixiJS VFX, M9 hardening = phase-2 backlog. Python 3.12
via uv; Open5e API base https://api.open5e.com/v1/; plan doc:
docs/local_ai_dnd_architecture_plan.md (targeted sections only, never bulk-read).

Rules: subagent dispatch max 2 concurrent; tests first; /smart-compact at wave
boundaries; never bulk-read the file tree; zero live image generation; never
replace the default LLM endpoint without A/B evidence.

Start now: (1) report the environment verification; (2) V0.3 — propose rewritten
definitions for the 4 agents in ~/.pi/agent/agents/ (architect, backend-worker,
frontend-worker, tester) from the plan + REVIEW; I will confirm before you
commit them; (3) then run the waves P0→P6 per REVIEW §4bis, dispatching
subagents per the wave table.
```

0. **Post-restart checklist** (strata does not auto-start):
   a. `~/ai-dnd-dm/bin/activate-profile.sh 128k` (or `256k`) — patches models.json,
      prints the launch command; then run it (`strata launch --preset dnd-dev-128k --no-tui`).
   b. Start pi in `/home/killua/ai-dnd-dm` via **`bin/pi-game.sh`** (curated 21-skill
      allowlist, §3 — plain `pi` loads all 57). First launch only: confirm the loaded
      skill set is the curated 21 (ask the agent to name a disabled one, e.g. kafka).
   c. Verify: `curl -s localhost:9999/health` ok; `/slots` shows the expected n_ctx;
      `subagent` tool present (extension loaded).
1. Read this file + skim `demos/`.
2. User pastes the game plan/spec → **review it against sections 2–4 above** (slot-aware
   orchestrator, runtime-vs-build agents, RAG rules grounding, memory caps) before any code.
2b. If the review already happened in a separate session, `/home/killua/ai-dnd-dm/REVIEW.md`
   exists: read it, confirm its open questions are answered, do not re-derive the review.
3. Adjust the skill allowlist in `.pi/settings.json` only if the plan needs a skill outside
   the 19 (all 55 stay installed; add a plain path entry).
4. Rewrite the 4 generic agent definitions in `~/.pi/agent/agents/` into real task
   definitions derived from the plan.
5. Build via subagent dispatch (concurrency 2), tests first where possible; re-run the demo
   as the acceptance proof on the active profile.

## 8. Context & navigation efficiency (build session)

### Compaction thresholds (verified from docs + live settings)

- Auto-compaction triggers when `contextTokens > contextWindow - reserveTokens`.
  Strata model override: `reserveTokens 65536`, `keepRecentTokens 32000` (recent turns kept
  verbatim). So on the **128k profile it fires at 50% used**, on **256k at 75% used**.
  The "~50%" observation matches the 128k profile, not a fixed rule.
- `/smart-compact` is manual/staged (settings: mode thorough, `minContextPercent 50`,
  profile keepRecent/summary budgets) — no auto trigger of its own; run it at phase
  boundaries to control WHAT gets summarized instead of letting auto-compaction choose.
- Recommendation: do NOT lower `reserveTokens` (the 65536 margin absorbs tool-output bursts;
  a mid-run overflow recovery is worse than an early compact). Instead: long build sessions
  on the 256k profile (75% trigger), short ones on 128k, manual compaction at phase edges.

### Code navigation (never bulk-read the tree)

1. **Structural maps first**: `read` with `map: true` / symbol lookup returns a file's symbol
   skeleton with line anchors; then read only the needed ranges (`offset`/`limit`).
2. **Targeted search for edits**: `grep` (LINE:HASH anchors) and `ast_search` (ast-grep
   structural patterns). Edits apply via anchors — no whole-file rewrites.
3. **Semantic code search**: once `src/` exists, `rag_index` the source tree (same pipeline
   as the SRD: ~2 min for 1021 files); `rag_query` to locate relevant regions, then read
   those line ranges only. Re-index after big refactors.
4. **LSP**: configure the game stack's language server (pi-lsp.json); `lsp_diagnostics` per
   changed file for symbol/type truth without reading the tree; `lsp_fix` for mechanical fixes.
5. **Optional symbol graph**: `ctags -R` (or tree-sitter dump) committed at repo root for
   grep-able "who defines X" lookups; regenerate after scaffolding.
6. **Subagent isolation**: exploration workers sweep with grep/read-maps and return only
   summaries; the orchestrator never holds raw file contents.
7. **Full-read fallback**: only when a file is small (<~300 lines) or when it is being edited
   (edits need fresh anchors anyway).

## 9. Considered & deferred: harness-hub Qwen4-35B-A3B pi-adapted LoRA

- What it is: PEFT LoRA r=32/alpha=64 on q/k/v/o_proj of the 10 full-attention layers of
  Qwen4-35B-A3B (experts/linear-attn/vision frozen); model-soup of two AsyncGRPO checkpoints;
  tuned for pi-harness tool discipline at low/high/xhigh effort. Apache-2.0.
- Measured gains are marginal and noisy (0.87–0.98× output tokens per solve; pass^3 mixed,
  ±10-pt intervals), evaluated under **vLLM + pi 1.8.0**, not strata.
- **strata engine 0.1.76 has no generic PEFT LoRA loading** (only its niche `--loop-adapter`
  for Qwen3.8/Qwen4-Loop recurrent adapters — different feature, different model).
  Official routes don't fit this box: vLLM runtime-LoRA needs bf16 base (~70 GB) vs 16 GB VRAM /
  31 GB RAM; merge-into-base needs ~70 GB+ host memory and strata's custom pack layout
  (trunk/PLE shards + expert profile) can't be rebuilt locally without strata tooling.
- Decision: **defer**. Current evidence says tool-calling already works (this project's sessions
  and demos run tool calls on strata without format failures); the real bottlenecks are RAM/VRAM
  headroom and context discipline, which the handoff stack addresses.
- Revisit trigger: observed malformed tool-call JSON from the GM/runtime agents in the built game.
  Safe experiment then: sidecar endpoint (llama.cpp + GGUF-converted adapter, or merged quant via
  strata tooling if offered) on a separate port, A/B against strata with a tool-call probe script;
  never replace the default endpoint without A/B evidence.