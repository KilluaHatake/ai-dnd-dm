"""REST gate (V5/M4): campaign lifecycle + player-safe bootstrap (R3 over HTTP).

No network, no real LLM: every test builds an isolated app on a throwaway
``campaigns.db`` (``create_app(campaigns_db_path=tmp_path/...)``) and talks to
it through ``TestClient`` (in-process ASGI). DB-level assertions read the
SQLite file with the stdlib ``sqlite3`` — WAL readers are safe alongside the
aiosqlite connection the app holds (autocommit mode → committed on execute).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

from fastapi.testclient import TestClient

from app.api.campaigns import ROOM_ALPHABET
from app.api.sessions import JoinTokenStore
from app.main import create_app
from app.ws.protocol import PROTOCOL_VERSION

PLOT_SENTINEL = "PLOT_SENTINEL_REST_XYZ"
#: Keys/fragments that must NEVER appear in any REST/WS player payload (R3).
FORBIDDEN_KEY_FRAGMENTS = (
    "gm_secret_plot",
    "pending_director_note",
    "oracle_seeds",
    "trigger_description",
    "host_token_hash",
    "player_token",
)


@contextmanager
def _client(tmp_path) -> Iterator[TestClient]:
    app = create_app(campaigns_db_path=tmp_path / "campaigns.db")
    with TestClient(app) as client:
        yield client


def _conn(tmp_path) -> sqlite3.Connection:
    return sqlite3.connect(tmp_path / "campaigns.db")


def _create(client: TestClient, **body: Any) -> dict[str, Any]:
    r = client.post("/api/campaigns", json=body)
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------------------
# health + creation (OQ1: room code + hashed host token)
# ---------------------------------------------------------------------------


def test_health_returns_ok(tmp_path) -> None:
    with _client(tmp_path) as client:
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json() == {"status": "ok"}


def test_create_campaign_returns_room_code_and_host_token(tmp_path) -> None:
    with _client(tmp_path) as client:
        body = _create(client, title="The Sunken King", gm_secret_plot=PLOT_SENTINEL)
        assert body["phase"] == "LOBBY"
        assert body["ws_path"] == f"/ws/{body['room_code']}"
        room, token = body["room_code"], body["host_token"]
        # Room code: secrets-backed, unambiguous alphabet, fixed length.
        assert len(room) == 6
        assert set(room) <= set(ROOM_ALPHABET)
        # OQ1: only the SHA-256 hash is stored — the plaintext never persists.
        con = _conn(tmp_path)
        try:
            row = con.execute(
                "SELECT host_token_hash, gm_secret_plot FROM campaigns WHERE room_code = ?",
                (room,),
            ).fetchone()
        finally:
            con.close()
        assert row is not None
        assert row[0] == hashlib.sha256(token.encode("utf-8")).hexdigest()
        assert row[1] == PLOT_SENTINEL  # server-only column keeps the plot
        assert token not in str(row)


def test_create_campaign_defaults(tmp_path) -> None:
    with _client(tmp_path) as client:
        body = _create(client)
        con = _conn(tmp_path)
        try:
            row = con.execute(
                "SELECT title, current_phase FROM campaigns WHERE id = ?",
                (body["campaign_id"],),
            ).fetchone()
        finally:
            con.close()
        assert row == ("New Campaign", "LOBBY")


def test_create_campaign_validation(tmp_path) -> None:
    with _client(tmp_path) as client:
        assert client.post("/api/campaigns", json={"title": ""}).status_code == 422
        assert client.post("/api/campaigns", json={"tone": "x" * 65}).status_code == 422


# ---------------------------------------------------------------------------
# join (OQ2: pre-creation player token)
# ---------------------------------------------------------------------------


def test_join_issues_token_and_validates_in_store(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client)["room_code"]
        r = client.post(f"/api/campaigns/{room}/join", json={"player_name": "Ada"})
        assert r.status_code == 200
        body = r.json()
        assert body["room_code"] == room
        assert body["player_name"] == "Ada"
        assert len(body["player_token"]) >= 32
        # The ticket is live in the store the hub will validate against.
        store: JoinTokenStore = client.app.state.join_tokens
        ticket = store.validate(body["player_token"], room)
        assert ticket is not None
        assert ticket.player_name == "Ada"
        assert store.validate(body["player_token"], "ZZZZZZ") is None  # wrong room
        assert store.validate("bogus-token", room) is None


def test_join_unknown_room_404(tmp_path) -> None:
    with _client(tmp_path) as client:
        r = client.post("/api/campaigns/ZZZZZZ/join", json={"player_name": "Ada"})
        assert r.status_code == 404
        assert r.json()["detail"] == "unknown_room"


def test_join_validation(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client)["room_code"]
        assert client.post(f"/api/campaigns/{room}/join", json={"player_name": ""}).status_code == 422


def test_join_token_store_unit() -> None:
    store = JoinTokenStore()
    t1 = store.issue("ROOM01", "Ada")
    t2 = store.issue("ROOM01", "Bob")
    assert len(store) == 2
    assert store.validate(t1, "ROOM01").player_name == "Ada"
    assert store.validate(t2, "ROOM01").player_name == "Bob"
    assert store.validate(t1, "ROOM02") is None
    store.discard(t1)
    assert store.validate(t1, "ROOM01") is None
    assert len(store) == 1


# ---------------------------------------------------------------------------
# bootstrap (R3: the whitelist path over HTTP)
# ---------------------------------------------------------------------------


def test_bootstrap_is_player_safe(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client, gm_secret_plot=PLOT_SENTINEL)["room_code"]
        r = client.get(f"/api/campaigns/{room}/bootstrap")
        assert r.status_code == 200
        body = r.json()
        assert body["protocol_version"] == PROTOCOL_VERSION
        snap = body["snapshot"]
        assert snap["campaign"]["phase"] == "LOBBY"
        assert snap["grid"] is None  # nullable pre-WORLD_GEN (frozen deviation)
        assert snap["campaign"]["room_code"] == room
        blob = json.dumps(body)
        # R3: the sentinel plot and every GM-facing key/fragment are absent.
        assert PLOT_SENTINEL not in blob
        for fragment in FORBIDDEN_KEY_FRAGMENTS:
            assert fragment not in blob


def test_bootstrap_unknown_room_404(tmp_path) -> None:
    with _client(tmp_path) as client:
        r = client.get("/api/campaigns/ZZZZZZ/bootstrap")
        assert r.status_code == 404
        assert r.json()["detail"] == "unknown_room"
