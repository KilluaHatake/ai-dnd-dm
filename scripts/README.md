# scripts/

Operational scripts for the AI D&D DM monorepo. Planned per
`docs/local_ai_dnd_architecture_plan.md` §3, landing with their waves:

- `sync_content_packs.py` — fetch Open5e SRD 5.1 + Datasworn JSON → `data/content.db` (V3; network at sync time only, output committed/reproducible)
- `ingest_module.py` — ingest user `.md`/`.pdf` modules & SillyTavern Lorebook `.json` (V3)
- `dev_start.sh` — start FastAPI backend + Vite dev server (V5+)
- `setup_certs.sh` — generate LAN HTTPS certs via mkcert for `certs/` (V8, Q10)

(`start_voice_services.sh` from the plan is phase-2 — voice is out of v1 scope, REVIEW.md §2c Q3.)

This README is the V0.1 placeholder; the directory is otherwise empty until those waves.
