"""V8 (M8-lite): single-origin LAN serve — the BUILT frontend mounts at ``/``.

``create_app(static_dir=...)`` (or the ``STATIC_DIR`` env knob) serves
``frontend/dist`` next to REST + WS so phones need ONE origin (no vite
proxy, no CORS). These tests pin the contract the serve stack + the
served-stack E2E depend on:

  * app shell + hashed assets served from the mount
  * SPA deep links (/host/X, /play/X) fall back to the shell (phone refresh)
  * API surface keeps precedence and its JSON error shape (no HTML 404s)
  * absent static dir ⇒ API-only serve (every pre-V8 test path unchanged)
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


def _fake_dist(tmp_path: Path) -> Path:
    """Minimal vite-style build output: index.html + one hashed asset."""
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><html><div id='root'></div></html>")
    (dist / "assets" / "app-abc123.js").write_text("console.log('served')")
    return dist


def test_static_mount_serves_app_assets_and_spa_fallback(tmp_path) -> None:
    app = create_app(campaigns_db_path=tmp_path / "campaigns.db", static_dir=_fake_dist(tmp_path))
    with TestClient(app) as client:
        # app shell at the root + the built asset
        r = client.get("/")
        assert r.status_code == 200
        assert "root" in r.text
        r = client.get("/assets/app-abc123.js")
        assert r.status_code == 200
        assert "served" in r.text

        # SPA deep links (history routing) → shell, so a phone refresh on
        # /play/CODE or a shared /host/CODE link keeps working.
        for deep in ("/play/ABC123", "/host/XYZ789"):
            r = client.get(deep)
            assert r.status_code == 200, deep
            assert "root" in r.text, deep

        # API surface keeps precedence — health + JSON 404 shape (not HTML).
        r = client.get("/health")
        assert r.status_code == 200 and r.json() == {"status": "ok"}
        r = client.get("/api/campaigns/NOPE99")
        assert r.status_code == 404
        assert r.json()["detail"]  # FastAPI's JSON detail shape preserved
        assert "text/html" not in r.headers.get("content-type", "")


def test_rest_still_works_with_mount(tmp_path) -> None:
    """The mount must not shadow the real lifecycle: create → 201 with a code."""
    app = create_app(campaigns_db_path=tmp_path / "campaigns.db", static_dir=_fake_dist(tmp_path))
    with TestClient(app) as client:
        r = client.post("/api/campaigns", json={"title": "Served Stack"})
        assert r.status_code == 201
        body = r.json()
        assert body["room_code"] and body["host_token"]


def test_no_static_dir_is_api_only(tmp_path) -> None:
    """Pre-V8 behavior unchanged: no mount ⇒ GET / is a JSON 404, not HTML."""
    app = create_app(campaigns_db_path=tmp_path / "campaigns.db")
    with TestClient(app) as client:
        r = client.get("/")
        assert r.status_code == 404
        assert "text/html" not in r.headers.get("content-type", "")


def test_static_dir_env_knob(tmp_path, monkeypatch) -> None:
    """``STATIC_DIR`` env (what serve_game.sh exports) mounts without a kwarg."""
    monkeypatch.setenv("STATIC_DIR", str(_fake_dist(tmp_path)))
    app = create_app(campaigns_db_path=tmp_path / "campaigns.db")
    with TestClient(app) as client:
        r = client.get("/host/ABC123")
        assert r.status_code == 200
        assert "root" in r.text


def test_static_dir_without_index_is_ignored(tmp_path, monkeypatch) -> None:
    """A stale/empty STATIC_DIR must not break boot — API-only fallback."""
    monkeypatch.setenv("STATIC_DIR", str(tmp_path / "nowhere"))
    app = create_app(campaigns_db_path=tmp_path / "campaigns.db")
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        r = client.get("/")
        assert r.status_code == 404