#!/usr/bin/env bash
# serve_game.sh — V8 (M8-lite): SERVE-AND-PLAY, one process, one origin.
#
# Builds the frontend, then serves the BUILT app + REST + WS from FastAPI on
# 0.0.0.0 — phones join via http://<lan-ip>:<port> with no proxy, no CORS,
# no dev mode. Runbook: docs/LAN_TEST.md.
#
# Env knobs (all optional):
#   HOST       bind address            (default 0.0.0.0)
#   PORT       bind port               (default 8000)
#   DATA_DIR   campaigns.db/content.db (default ./data)
#   LLM_MODE   live (strata, default) | fake (deterministic offline demo)
#   SERVE_TLS  1 → HTTPS via certs/    (needs scripts/setup_certs.sh; v1
#              default is HTTP — see docs/LAN_TEST.md "TLS decision")
#   SKIP_BUILD 1 → serve the existing frontend/dist as-is
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8000}"
DATA_DIR="${DATA_DIR:-$ROOT/data}"
export HOST PORT DATA_DIR

if [[ "${SKIP_BUILD:-0}" != "1" ]]; then
  command -v npm >/dev/null 2>&1 || { echo "serve_game.sh: npm required for the frontend build" >&2; exit 1; }
  echo "== building frontend (tsc + vite) =="
  (cd frontend && npm run build)
fi

[[ -f frontend/dist/index.html ]] || {
  echo "serve_game.sh: frontend/dist/index.html missing — build failed or skipped?" >&2
  exit 1
}
export STATIC_DIR="$ROOT/frontend/dist"

VENV_PY="$ROOT/backend/.venv/bin/python"
[[ -x "$VENV_PY" ]] || {
  echo "serve_game.sh: backend venv missing — run: cd backend && uv venv --python 3.12 && uv pip install -e ." >&2
  exit 1
}

LAN_IP="$(ip route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i <= NF; i++) if ($i == "src") print $(i + 1)}' || true)"
SCHEME="http"
if [[ "${SERVE_TLS:-0}" == "1" ]]; then SCHEME="https"; fi
echo "== serving: ${SCHEME}://${HOST}:${PORT}  (phones on the LAN: ${SCHEME}://${LAN_IP:-<lan-ip>}:${PORT}) =="

exec "$VENV_PY" "$ROOT/scripts/serve_game.py"