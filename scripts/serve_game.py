"""V8 (M8-lite) single-process LAN serve entrypoint — serve-AND-PLAY.

Boots the REAL app (``app.main.create_app``) as ONE origin for phones:

  * the BUILT frontend mounted at ``/`` (``STATIC_DIR``, default
    ``frontend/dist``) — app shell + REST + WS, no vite proxy, no CORS,
    no dev mode (scripts/serve_game.sh builds first);
  * ``campaigns.db`` + ``content.db`` under ``DATA_DIR`` (default ``./data``);
  * LLM via ``LLM_MODE``:
      ``live`` (default) — slot-aware :class:`StrataLLMClient` against strata
        (the V9 proof upgrades the orchestration on top of this);
      ``fake`` — deterministic :class:`FakeLLMClient` (offline flow demos).

Env knobs: HOST (0.0.0.0), PORT (8000), DATA_DIR (./data), STATIC_DIR,
LLM_MODE (live|fake), SERVE_TLS (0|1 — needs ``scripts/setup_certs.sh``).

Run through ``scripts/serve_game.sh`` (it builds the frontend and exports
the knobs); direct invocation works too when ``STATIC_DIR`` is set.
"""

from __future__ import annotations

import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))


def main() -> None:
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    data_dir = Path(os.environ.get("DATA_DIR", str(REPO_ROOT / "data")))
    data_dir.mkdir(parents=True, exist_ok=True)
    static_dir = os.environ.get("STATIC_DIR") or str(REPO_ROOT / "frontend" / "dist")
    llm_mode = os.environ.get("LLM_MODE", "live").strip().lower()

    import uvicorn

    from app.main import create_app

    llm = None
    if llm_mode == "fake":
        from app.ai.llm_seam import FakeLLMClient

        llm = FakeLLMClient()
    elif llm_mode == "live":
        from app.ai.llm_client import StrataLLMClient

        # ``content_conn`` is bound inside the serving event loop below (SRD
        # grounding, V7 path); the offline corpus fallback covers the rest.
        llm = StrataLLMClient()
    else:
        sys.exit(f"LLM_MODE must be 'live' or 'fake' (got {llm_mode!r})")

    app = create_app(
        campaigns_db_path=data_dir / "campaigns.db",
        content_db_path=data_dir / "content.db",
        llm_client=llm,
        static_dir=static_dir,
    )

    if llm_mode == "live":
        # Bind the app's content.db connection to the LLM client for SRD
        # grounding INSIDE the serving event loop — aiosqlite connections are
        # loop-bound and ``create_app`` opens it during lifespan. The client
        # reads ``_content_conn`` at call time (worldgen), so post-lifespan
        # binding is safe. Absent content.db ⇒ ``content_conn`` stays None ⇒
        # corpus fallback (the V7 offline path), never a boot failure.
        inner_lifespan = app.router.lifespan_context

        @asynccontextmanager
        async def lifespan(bound_app):  # noqa: ANN001 — ASGI-shaped wrapper
            async with inner_lifespan(bound_app):
                conn = getattr(bound_app.state, "content_conn", None)
                if conn is not None and getattr(llm, "_content_conn", None) is None:
                    llm._content_conn = conn  # noqa: SLF001 — ops-script binding
                yield

        app.router.lifespan_context = lifespan

    tls = os.environ.get("SERVE_TLS", "0") == "1"
    cert = REPO_ROOT / "certs" / "lan-cert.pem"
    key = REPO_ROOT / "certs" / "lan-key.pem"
    ssl_kwargs: dict[str, str] = {}
    if tls:
        if not (cert.is_file() and key.is_file()):
            sys.exit(
                "SERVE_TLS=1 but certs/lan-cert.pem|lan-key.pem missing — "
                "run scripts/setup_certs.sh first"
            )
        ssl_kwargs = {"ssl_certfile": str(cert), "ssl_keyfile": str(key)}

    scheme = "https" if tls else "http"
    print(
        f"serving {scheme}://{host}:{port} (static={static_dir} LLM={llm_mode} data={data_dir})",
        flush=True,
    )
    # No explicit client aclose on shutdown: the httpx client binds to
    # uvicorn's loop, which is already gone by the time we could close it —
    # process exit reclaims it (same pattern as the e2e dev-stack runner).
    uvicorn.run(app, host=host, port=port, log_level="info", **ssl_kwargs)


if __name__ == "__main__":
    main()