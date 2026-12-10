#!/usr/bin/env python3
"""Export the frozen WS protocol manifest to docs/protocol-manifest.json.

Run from the repo (network-free, deterministic):

    cd backend && uv run python scripts/export_protocol_manifest.py

Then commit the artifact together with any protocol.py change (re-freeze
policy in app/ws/protocol.py). The parity test fails if the committed file
drifts from ``build_manifest()``.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Make `app` importable regardless of the caller's cwd (script lives in
# backend/scripts/; the package root is backend/).
_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.ws.protocol_manifest import write_manifest  # noqa: E402

# Repo root: backend/scripts/export_protocol_manifest.py -> parents[2].
_REPO_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_PATH = _REPO_ROOT / "docs" / "protocol-manifest.json"


def main() -> int:
    manifest = write_manifest(OUTPUT_PATH)
    n_c2s = len(manifest["c2s"])
    n_s2c = len(manifest["s2c"])
    n_shared = len(manifest["shared"])
    print(
        f"wrote {OUTPUT_PATH} "
        f"(protocol_version={manifest['protocol_version']}, "
        f"c2s={n_c2s}, s2c={n_s2c}, shared={n_shared}, enums={len(manifest['enums'])})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
