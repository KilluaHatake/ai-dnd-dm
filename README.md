# AI D&D DM

**Local-first Dungeon Master for D&D 5e.** A self-hosted web game where a local LLM runs the table: session-zero world generation, turn adjudication, dice, and streaming narration — with a text-first tactical grid for players and a director console for the host. No cloud services, no accounts, no API bills. Your campaign, your machine, your model.

v1 status: **complete & acceptance-proven** — live end-to-end proof in [`docs/acceptance-proof.md`](docs/acceptance-proof.md) (345 backend tests, 145 frontend unit tests, 13 Playwright specs incl. a served-stack 2-client gate).

## What you get

- **Host + player web app** — host console (`/host/CODE`) and player view (`/play/CODE`), mobile-friendly, text-first 10×10 tactical grid with fog of war, reachable-tile movement, and trap interruption.
- **AI session-zero worldgen** — one prompt premise in; locations, NPCs, factions, quests, clocks, and SRD-grounded grid entities out (creatures/spells drawn from the synced SRD dataset).
- **Turn loop** — players draft actions on the grid → lock in → server-side dice rolls (no client-side math) → AI adjudication + streamed narration → resolution.
- **Host powers** — time machine (rewind to any turn, regenerate a turn), long rest, force-end input, director notes (never broadcast to players).
- **GM secret-plot protection** — the secret plot lives server-side only; player-bound snapshots are built through a whitelist filter. Acceptance-probed: 0 leaks across 90 wire frames.
- **Content packs** — Open5e SRD sync (325 creatures / 319 spells / 499 items) or an offline corpus fallback; 86 Datasworn oracle tables power crit-fail twists.
- **Any OpenAI-compatible LLM endpoint** — built and proven against a single-slot llama.cpp-class server: slot-aware queueing, `max_tokens` doubling-retry on truncation, grammar-enforced JSON mode with schema validation + one repair round. Never trusts raw model output.
- **Offline demo mode** — `LLM_MODE=fake` runs the entire game deterministically with no LLM at all. Great for a first look.

## Architecture

```
┌─────────────┐   REST (create/join/bootstrap)   ┌──────────────────────────────┐
│  Browser /  │─────────────────────────────────▶│  FastAPI backend (Python)    │
│  phone      │   WS /ws/{room_code} (frozen     │  · turn state machine        │
│  (React +   │    protocol: auth-first handshake,│  · rules engine (5e SRD)     │
│  Vite + TS) │    token rotation, resync)       │  · SQLite WAL (campaigns)    │
└─────────────┘◀─────────────────────────────────│  · WS hub (per-room)         │
        single origin: static + API + WS         │  · content packs (SRD/oracles)│
                                                 │  · LLM seam (injectable)     │
                                                 └──────────────┬───────────────┘
                                                                │ OpenAI-compatible
                                                                ▼
                                                 ┌──────────────────────────────┐
                                                 │  local LLM endpoint (strata /│
                                                 │  llama-server, any model)    │
                                                 └──────────────────────────────┘
```

Key docs: [`docs/contract-freeze.md`](docs/contract-freeze.md) (the frozen wire protocol), [`docs/local_ai_dnd_architecture_plan.md`](docs/local_ai_dnd_architecture_plan.md) (full design), [`PROGRESS.md`](PROGRESS.md) (build log + wave table).

## Requirements

| Component | Need |
|---|---|
| OS | Linux or macOS (Windows via WSL — untested) |
| Python | 3.12+ — install [uv](https://docs.astral.sh/uv/) (`curl -LsSf https://astral.sh/uv/install.sh \| sh`); uv fetches the right Python itself |
| Node.js | 20.19+ (22 LTS recommended) for the frontend build |
| LLM | Any OpenAI-compatible endpoint serving an instruct model. Proven config: Qwen4-35B-A3B UD Q4_K_XL (~25 GB) on a single-slot llama.cpp-class server. A 7–8B model fits in ~8 GB and is much faster (worldgen ~4.5 min → well under a minute) at lower quality |
| Optional | Internet for the one-time SRD content sync (Open5e is keyless/public); [mkcert](https://github.com/FiloSottile/mkcert) if you want HTTPS (v1 defaults to HTTP — no secure-context features are used) |

## Setup

### 1. Clone & configure the LLM

```bash
git clone https://github.com/KilluaHatake/ai-dnd-dm.git
cd ai-dnd-dm
cp .env.example .env
```

Edit `.env` — at minimum point it at your model server:

```bash
LLM_BASE_URL=http://127.0.0.1:9999/v1   # your OpenAI-compatible endpoint
LLM_MODEL=your-model-name               # exactly what GET /v1/models reports
LLM_ADJUDICATOR_THINKING=low            # per-role reasoning effort (none|low|high)
LLM_NARRATOR_THINKING=none
LLM_WORLDGEN_THINKING=high
LLM_TIMEOUT_SECONDS=120
```

Start your model server (e.g. `llama-server -m <model>.gguf --port 9999`, or your llama.cpp-class manager of choice). The client waits for a free slot instead of failing under contention.

### 2. Backend

```bash
cd backend
uv sync                 # creates .venv with Python 3.12 + deps
uv run pytest -q        # sanity: 345 passed
```

### 3. Content (one-time, needs internet)

```bash
uv run python ../scripts/sync_content_packs.py   # populates data/content.db
```

Pulls the SRD 5.1 dataset from Open5e (`srd-2014`) and loads the Datasworn oracle tables bundled in `content_packs/oracles/datasworn/`. Flags: `--skip-srd`, `--skip-oracles`, `-v`. No offline SRD corpus on hand? The game still runs — worldgen falls back to model-internal knowledge, and `LLM_MODE=fake` works with zero content. See [`scripts/README.md`](scripts/README.md) for the module-ingest tooling too.

### 4. Frontend

```bash
cd ../frontend
npm install
npm run build           # tsc + vite → frontend/dist
```

### 5. Play

```bash
./scripts/serve_game.sh
# → prints http://<your-lan-ip>:8000
```

Single origin serves the built app, REST, and WebSocket — phones on the same Wi-Fi just open the URL.

- **Host**: open the site → create a campaign → share the room code.
- **Players**: open the site → enter the room code → join → create a character (must happen in the lobby, before the host starts the campaign).
- **Solo play**: two tabs on one machine — `/host/CODE` (director console) + `/play/CODE` (your character). The turn window closes when every living character has locked in, so one player works fine.
- **No LLM nearby?** `LLM_MODE=fake ./scripts/serve_game.sh` — deterministic offline demo of the full flow.

Runbook for the physical-phone test: [`docs/LAN_TEST.md`](docs/LAN_TEST.md). HTTPS is opt-in: `./scripts/setup_certs.sh` then `SERVE_TLS=1 ./scripts/serve_game.sh`.

Server knobs (env): `HOST` (default `0.0.0.0`), `PORT` (8000), `DATA_DIR` (`./data`), `LLM_MODE` (`live`|`fake`), `SERVE_TLS` (`1`/off), `SKIP_BUILD` (`1` = serve existing `dist/`).

## Tests

```bash
cd backend && uv run pytest -q                                  # 345 passed
cd frontend && npx vitest run                                   # 145 passed
cd frontend && npx playwright install chromium                  # first time only
cd frontend && npx playwright test                              # 11 passed (mock-feed stack)
cd frontend && npx playwright test --config playwright.served.config.ts   # 2 passed (served stack, 2 clients)
```

## Project layout

```
backend/          FastAPI app: app/ws (hub + frozen protocol), app/engine (state machine,
                  rules, grid), app/db (SQLite WAL + repositories), app/ai (LLM client,
                  prompts, worldgen), app/content (SRD sync, oracles, lorebook), tests/
frontend/         React 19 + Vite 8 + TS: src/pages, src/components (grid, action sheets,
                  dice, host drawer), src/hooks (useGameSocket), e2e/ (Playwright specs)
scripts/          serve_game.sh|py, setup_certs.sh, sync_content_packs.py, ingest_module.py
content_packs/    Datasworn oracle tables (CC-BY 4.0) + attribution
docs/             architecture plan, contract freeze, proofs, runbooks, phase-2 backlog
data/             runtime SQLite DBs (gitignored; created by sync + first campaign)
```

## Known limitations (v1, by design)

- Character creation is **lobby-only** — players who join after start can't create a new character (frozen-protocol constraint; mid-session join is phase-2 backlog).
- Text-first grid — no sprites/VFX/animated stage (M8-full is phase-2); placeholder SVG art ships with the app.
- No long-term AI memory (hybrid RAG over campaign history is phase-2 M6).
- Join tickets are in-process — a server restart invalidates pre-join tickets (campaign data survives).
- GM model/thinking changes need a `.env` edit + restart (a host settings page is the planned v1.1).
- Encounters don't scale to party size; single-process server; HTTP by default. **LAN/house use only — do not port-forward to the internet** (no rate limiting, no TLS by default).

## Attribution & license

- **D&D 5e SRD** — System Reference Document 5.1 by Wizards of the Coast, used under the OGL v1.0a / CC-BY-4.0 (via Open5e's `srd-2014` dataset). This project is not affiliated with Wizards of the Coast.
- **Datasworn oracle tables** — CC-BY 4.0, see `content_packs/oracles/datasworn/ATTRIBUTIONS`.
- **Placeholder art sources** — LPC (CC-BY-SA 3.0 / GPL-3.0), game-icons.net (CC-BY 3.0), 0x72 DungeonTileset II (CC0); see `frontend/public/assets/ATTRIBUTIONS.md`.
- **Code license**: not yet selected by the author — all rights reserved until a LICENSE file is added.

## Security model (v1)

Host actions authenticate with a one-shot host token issued at campaign creation; player sockets authenticate with rotating tokens over the WS handshake (4401/4402/4408/4409 close codes). The GM secret plot and host token hash are structurally excluded from every player-bound frame by a snapshot whitelist. Treat the server as trusted-LAN software: no TLS by default, no rate limiting, no multi-tenant isolation.
