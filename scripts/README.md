# scripts/

Operational scripts for the AI D&D DM monorepo. Planned per
`docs/local_ai_dnd_architecture_plan.md` §3, landing with their waves:

- `sync_content_packs.py` — fetch Open5e SRD 5.1 + Datasworn JSON → `data/content.db` (V3; network at sync time only, output committed/reproducible)
- `ingest_module.py` — ingest user `.md`/`.pdf` modules & SillyTavern Lorebook `.json` (V3)
- `dev_start.sh` — start FastAPI backend + Vite dev server (V5+)
- `setup_certs.sh` — generate LAN HTTPS certs via mkcert for `certs/` (V8, Q10)
- `serve_game.sh` / `serve_game.py` — V8 serve-and-play: build the frontend, then serve the BUILT app + REST + WS single-origin on 0.0.0.0 (knobs HOST/PORT/DATA_DIR/LLM_MODE/SERVE_TLS/SKIP_BUILD); runbook `docs/LAN_TEST.md`

(`start_voice_services.sh` from the plan is phase-2 — voice is out of v1 scope, REVIEW.md §2c Q3.)

V3 scripts run against the backend venv from the repo root, e.g.:

```
cd backend && uv run python ../scripts/sync_content_packs.py --skip-srd   # offline oracles-only
cd backend && uv run python ../scripts/ingest_module.py ../content_packs/modules/sample_one_page_dungeon.md
```

Both are idempotent; `sync_content_packs.py` degrades gracefully when the
Datasworn fetch fails offline (warning + tables left as-is).
