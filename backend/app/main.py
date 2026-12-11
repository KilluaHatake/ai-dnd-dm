"""FastAPI application entrypoint.

V5/M4: the REST campaign lifecycle (``app/api/campaigns.py``) and the WS hub
(``app/ws/hub.py``) wire over ONE shared ``campaigns.db`` connection (v1 is
single-process — plan §3; SQLite WAL + busy_timeout covers contention). The
The LLM is INJECTED: ``FakeLLMClient`` by default (deterministic, network-free).
V7/M5 adds the real slot-aware strata client (``app/ai/llm_client.py``) behind
the ``llm_seam.LLMClient`` protocol, and ``create_app(content_db_path=...)``
opens the optional ``content.db`` (SRD creatures/spells, oracle tables, lore
packs) — absent file ⇒ graceful ``None`` (hermetic gate, bootable pre-sync).

``app = create_app()`` at module bottom keeps the V0.1 module-level handle
(scripts/, the V9 orchestrator proof, ``tests/test_smoke.py``). Tests build
isolated apps via ``create_app(campaigns_db_path=tmp_path/...)`` — no shared
state, no network, no real LLM.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request

from app.ai.llm_seam import FakeLLMClient, LLMClient
from app.api.campaigns import router as campaigns_router
from app.api.sessions import JoinTokenStore
from app.config import settings
from app.db import database

log = logging.getLogger("app.main")


def create_app(
    *,
    campaigns_db_path: str | Path | None = None,
    llm_client: LLMClient | None = None,
    content_db_path: str | Path | None = None,
    static_dir: str | Path | None = None,
) -> FastAPI:
    """Build the app. ``campaigns_db_path=None`` → ``settings.DB_PATH``
    (``./data/campaigns.db``, repo-root relative). ``content_db_path`` is the
    optional SRD/oracles/lore connection — opened only when the file exists;
    everything downstream treats ``None`` gracefully. ``static_dir`` (or the
    ``STATIC_DIR`` env knob) mounts a BUILT frontend at ``/`` for the V8
    single-origin LAN serve — absent ⇒ API-only (all test paths unchanged)."""
    db_path = campaigns_db_path if campaigns_db_path is not None else settings.DB_PATH

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        conn = await database.init_campaigns_db(db_path)
        app.state.campaigns_conn = conn
        # V7/M5: content.db (SRD creatures/spells, oracle tables, lore packs) —
        # opened only when a sync has produced it; absent ⇒ None everywhere.
        app.state.content_conn = None
        if content_db_path is not None and Path(content_db_path).exists():
            app.state.content_conn = await database.init_content_db(Path(content_db_path))
        else:
            log.info(
                "content.db not present (%s) — running without SRD/oracle/lore content",
                content_db_path,
            )
        app.state.join_tokens = JoinTokenStore()
        # Imported lazily: the hub pulls in the engine + snapshot layers;
        # keeping the import inside the factory keeps `create_app` cheap and
        # avoids any import cycle between app.api and app.ws.
        from app.ws.hub import Hub

        app.state.hub = Hub(
            conn,
            join_tokens=app.state.join_tokens,
            llm=llm_client if llm_client is not None else FakeLLMClient(),
            content_conn=app.state.content_conn,
        )
        try:
            yield
        finally:
            await app.state.hub.shutdown()
            await conn.close()
            if app.state.content_conn is not None:
                await app.state.content_conn.close()

    app = FastAPI(title="AI D&D DM", version="0.5.0", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, str]:
        """Liveness probe (used by scripts/ and the V9 orchestrator proof)."""
        return {"status": "ok"}

    app.include_router(campaigns_router)

    from app.ws.hub import websocket_endpoint

    app.add_api_websocket_route("/ws/{room_code}", websocket_endpoint)

    # V8 (M8-lite): single-origin LAN serve. When the BUILT frontend is
    # available (``frontend/dist`` via ``static_dir=`` or the ``STATIC_DIR``
    # env knob — scripts/serve_game.sh sets it), mount it at ``/`` LAST so
    # REST (``/api/*``), ``/health`` and the WS route keep precedence; phones
    # then need ONE origin for app + API + WS (no vite proxy, no CORS).
    static = Path(static_dir) if static_dir is not None else None
    if static is None and os.environ.get("STATIC_DIR"):
        static = Path(os.environ["STATIC_DIR"])
    if static is not None and (static / "index.html").is_file():
        from fastapi.responses import FileResponse, JSONResponse
        from fastapi.staticfiles import StaticFiles
        from starlette.exceptions import HTTPException as StarletteHTTPException

        index_html = static / "index.html"

        @app.exception_handler(StarletteHTTPException)
        async def _spa_fallback(request: Request, exc: StarletteHTTPException):
            """SPA deep links (/host/XXXXXX, /play/XXXXXX) 404 on a plain
            static mount — answer them with the app shell for GETs outside
            the API surface; real API errors keep FastAPI's JSON shape."""
            path = request.url.path
            if (
                exc.status_code == 404
                and request.method == "GET"
                and not path.startswith(("/api", "/ws", "/health", "/docs", "/openapi.json", "/redoc"))
            ):
                return FileResponse(index_html)
            return JSONResponse(
                {"detail": exc.detail},
                status_code=exc.status_code,
                headers=getattr(exc, "headers", None),
            )

        app.mount("/", StaticFiles(directory=str(static), html=True), name="frontend")
        log.info("frontend mounted from %s — single-origin serve", static)

    return app


app = create_app(content_db_path=settings.CONTENT_DB_PATH)
