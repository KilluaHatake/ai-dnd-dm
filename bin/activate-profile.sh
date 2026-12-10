#!/usr/bin/env bash
# activate-profile.sh {256k|128k|game}
# Syncs pi's models.json contextWindow to a strata launch profile and prints the
# launch command. strata has NO systemd service: it never auto-starts after boot —
# run the printed command manually after activating a profile.
set -euo pipefail
case "${1:-}" in
  256k) CTX=262144; PRESET=dnd-dev-256k ;;
  128k) CTX=131072; PRESET=dnd-dev-128k ;;
  game) CTX=65536; PRESET=dnd-game; SOAK=1 ;;
  *) echo "usage: $0 {256k|128k|game}" >&2; exit 2 ;;
esac

CTX="$CTX" python3 - <<'EOF'
import json, os
p = os.path.expanduser("~/.pi/agent/models.json")
d = json.load(open(p))
m = d["providers"]["strata"]["models"][0]
old = m["contextWindow"]
m["contextWindow"] = int(os.environ["CTX"])
with open(p, "w") as f:
    json.dump(d, f, indent=2)
print(f"models.json: providers.strata.models[0].contextWindow  {old} -> {m['contextWindow']}")
EOF

echo
echo "strata is not auto-started (no systemd service). Launch with:"
echo "  strata launch --preset $PRESET --no-tui"

if [ "${SOAK:-}" = 1 ]; then
  echo
  echo "WARNING: dnd-game runs --parallel 2. Soak-test before trusting it:"
  echo "  15-30 min concurrent load; watch /metrics (vram_free_mib, KV hit rate)"
  echo "  and journalctl -k -f for amdgpu resets. Abort if vram_free < 1.5 GiB,"
  echo "  hit rate < 90%, or any GPU Hang."
fi