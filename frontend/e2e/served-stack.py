"""Test-owned SERVED stack for the V8 served-stack E2E (playwright.served.config.ts).

The V8 gate serves-and-plays: ONE origin — the REAL ``create_app`` with the
BUILT frontend mounted (StaticFiles, SPA fallback), a throwaway
``campaigns.db`` and the deterministic ``FakeLLMClient`` — bound to
``0.0.0.0`` so the spec can also prove the LAN bind (it fetches ``/health``
via the machine's LAN IP, like a phone would). No vite proxy, no dev mode,
no network, no live LLM.

Run (the playwright config does this for you — never start it by hand for
the gate):

    ../backend/.venv/bin/python e2e/served-stack.py

Env:
    SERVED_PORT      bind port            (default 8124)
    SERVED_HOST      bind host            (default 0.0.0.0 — the LAN bind)
    SERVED_DB_PATH   throwaway campaigns.db (default /tmp/ai-dnd-dm-served/campaigns.db)
    SERVED_STATIC    frontend dist dir    (default <repo>/frontend/dist)

The DB (plus WAL sidecars) is wiped at startup so every run begins from a
pristine lobby. This file lives in frontend/ and imports the backend as a
library — read-only wiring facts only.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

DB_PATH = Path(os.environ.get("SERVED_DB_PATH", "/tmp/ai-dnd-dm-served/campaigns.db"))
PORT = int(os.environ.get("SERVED_PORT", "8124"))
HOST = os.environ.get("SERVED_HOST", "0.0.0.0")
STATIC = Path(os.environ.get("SERVED_STATIC", str(REPO_ROOT / "frontend" / "dist")))


def main() -> None:
    # Disposable DB: remove any previous run (and WAL sidecars) so the spec
    # always starts from a pristine lobby.
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        Path(f"{DB_PATH}{suffix}").unlink(missing_ok=True)

    import uvicorn

    from app.main import create_app

    app = create_app(
        campaigns_db_path=DB_PATH,
        static_dir=STATIC,
        # llm_client omitted → FakeLLMClient (deterministic, network-free).
    )
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()