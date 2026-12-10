#!/usr/bin/env bash
# pi-game.sh — start pi for the ai-dnd-dm build session with the curated skill allowlist.
#
# Why: pi auto-discovers EVERY skill in ~/.agents/skills, and the project settings
# `skills` array does NOT restrict discovery (verified against pi 1.9.0 source,
# dist/core/resource-loader.js: with --no-skills, only explicit --skill entries remain).
# This launcher is the deterministic allowlist mechanism. See HANDOFF §3 / REVIEW §7.
#
# Usage:  bin/pi-game.sh [pi args...]        e.g. bin/pi-game.sh -p "status"
#         PI_GAME_DRY_RUN=1 bin/pi-game.sh   print the assembled command, do not exec
set -euo pipefail

# Always launch from the repo root so project settings + trust apply.
cd "$(dirname "${BASH_SOURCE[0]}")/.."

SKILLS=(
  # D&D domain
  dnd5e-srd
  # planning & workflow
  brainstorming
  concise-planning
  find-skills
  skill-token-optimizer
  # build quality
  test-driven-development
  systematic-debugging
  lint-and-validate
  deslop
  commit
  # environment
  linux-troubleshooting
  # backend — FastAPI + SQLite + local-LLM orchestration
  fastapi
  python-design-patterns
  database-architect
  auth-implementation-patterns
  # frontend — Vite + React + Playwright
  vite
  frontend-design
  react-testing
  vercel-react-best-practices
  playwright-best-practices
  playwright-cli
)

args=(--no-skills)
for s in "${SKILLS[@]}"; do
  dir="$HOME/.agents/skills/$s"
  if [[ -d "$dir" ]]; then
    args+=(--skill "$dir")
  else
    echo "pi-game: WARNING missing skill dir, skipping: $dir" >&2
  fi
done

dryrun="$(printenv PI_GAME_DRY_RUN 2>/dev/null || true)"
if [[ -n "$dryrun" ]]; then
  printf '%q ' pi "${args[@]}" "$@"
  printf '\n'
  exit 0
fi

exec pi "${args[@]}" "$@"
