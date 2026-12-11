"""Throwaway backend for the V6b integration E2E (Playwright webServer).

Boots the REAL FastAPI app (``app.main.create_app``) against a disposable
``campaigns.db`` with the DEFAULT ``FakeLLMClient`` — deterministic,
network-free, no live LLM. The fake worldgen is canned and fast; the default
adjudication always prompts exactly ONE check, which is the dice beat
integration.spec.ts asserts. No scripted adjudication queue is needed.

Run (the playwright config does this for you — never start it by hand for
the gate):
    ../backend/.venv/bin/python e2e/dev-stack.py

Env:
    E2E_PORT        bind port            (default 8123)
    E2E_DB_PATH     throwaway campaigns.db (default /tmp/ai-dnd-dm-e2e/campaigns.db)
    E2E_CONTENT_DB  optional content.db  (default: unset → content_conn None,
                    which the app treats gracefully — hermetic gate)

The DB (plus WAL sidecars) is wiped at startup so every run begins from a
pristine lobby. Backend access is read-only wiring facts only — this file
lives in frontend/ and imports the backend as a library.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

DB_PATH = Path(os.environ.get("E2E_DB_PATH", "/tmp/ai-dnd-dm-e2e/campaigns.db"))
PORT = int(os.environ.get("E2E_PORT", "8123"))
CONTENT_DB = os.environ.get("E2E_CONTENT_DB", "")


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
        content_db_path=CONTENT_DB or None,
        # llm_client omitted → FakeLLMClient (deterministic, network-free).
    )
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
