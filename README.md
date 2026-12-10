# AI D&D DM

Local-first Dungeon Master for text-based D&D 5e campaigns: a FastAPI backend (SQLite campaign state, rules engine, turn state machine, content packs) plus a React/Vite frontend (text-only mobile grid for players, host view), all driven by a local LLM served through strata's OpenAI-compatible API. v1 is the MVP cut defined in `REVIEW.md` §4bis — see `PROGRESS.md` for the wave plan and current status.

- Architecture plan: [`docs/local_ai_dnd_architecture_plan.md`](docs/local_ai_dnd_architecture_plan.md)
- Session handoff context: [`HANDOFF.md`](HANDOFF.md)
- Review, answers & build order: [`REVIEW.md`](REVIEW.md) (§2c, §4bis)
- Progress & wave table: [`PROGRESS.md`](PROGRESS.md)

## Asset attribution (placeholder art)

v1 ships placeholder SVG art (no ComfyUI, no PixiJS VFX). Planned/free asset sources and their licenses, per REVIEW.md §2c Q6:

- **LPC** (Liberated Pixel Cup) — CC-BY-SA 3.0 / GPL-3.0
- **game-icons.net** — CC-BY 3.0
- **0x72 DungeonTileset II** — CC0 (no attribution required)

The full attribution file ships with the V4 placeholder-asset wave.
