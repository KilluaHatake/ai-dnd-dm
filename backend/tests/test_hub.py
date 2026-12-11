"""WS hub gate (V5/M4): the frozen auth handshake over a real ASGI socket.

Covers every runtime obligation the V0.2 freeze lists (docs/contract-freeze.md
§1–§3): auth-first (4401), auth timeout (4408), auth failure (4402), player
token rotation + replaced-socket close (4409), reconnect resync via
``state_snapshot``, role gates (OQ3 swallow), R3 at the wire (director note +
secret plot never in any frame), personalized ``grid_update`` (per-player
reachable tiles, hidden-entity move filtering), and the time machine / long
rest through ``host_override``.

All tests run in-process via ``TestClient`` websockets — no network, no real
LLM (``FakeLLMClient``), throwaway DB per test.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.ai.llm_seam import FakeLLMClient
from app.api.sessions import JoinTokenStore
from app.main import create_app
from app.ws import hub as hub_module
from app.ws.hub import Hub, HubBroadcastSink, Room
from app.ws.protocol import (
    CLOSE_AUTH_FAILED,
    CLOSE_AUTH_REQUIRED,
    CLOSE_AUTH_TIMEOUT,
    CLOSE_REPLACED,
    GridUpdateMessage,
    Point,
    TokenMove,
)

NOTE_SENTINEL = "NOTE_SENTINEL_WIRE_ABC"
PLOT_SENTINEL = "PLOT_SENTINEL_WIRE_XYZ"
STATS = {"str": 16, "dex": 14, "con": 13, "int": 12, "wis": 10, "cha": 8}


@contextmanager
def _client(tmp_path, **kwargs: Any) -> Iterator[TestClient]:
    app = create_app(campaigns_db_path=tmp_path / "campaigns.db", **kwargs)
    with TestClient(app) as client:
        yield client


def _conn(tmp_path) -> sqlite3.Connection:
    return sqlite3.connect(tmp_path / "campaigns.db")


def _create(client: TestClient, **body: Any) -> dict[str, Any]:
    r = client.post("/api/campaigns", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _join(client: TestClient, room_code: str, name: str = "Ada") -> dict[str, Any]:
    r = client.post(f"/api/campaigns/{room_code}/join", json={"player_name": name})
    assert r.status_code == 200, r.text
    return r.json()


def _auth_host(ws, host_token: str) -> dict[str, Any]:
    ws.send_json({"type": "auth", "role": "host", "host_token": host_token})
    res = ws.receive_json()
    assert res["type"] == "auth_result" and res["ok"] is True
    assert res["role"] == "host"
    snap = ws.receive_json()  # step 6: fresh snapshot on successful (re)auth
    assert snap["type"] == "state_snapshot"
    return snap


def _auth_player(ws, player_token: str) -> dict[str, Any]:
    ws.send_json({"type": "auth", "role": "player", "player_token": player_token})
    res = ws.receive_json()
    assert res["type"] == "auth_result" and res["ok"] is True
    assert res["role"] == "player"
    ws.receive_json()  # resync snapshot
    return res


def _create_character(ws, name: str = "Thorn") -> None:
    ws.send_json(
        {
            "type": "create_character",
            "name": name,
            "race": "halfling",
            "char_class": "rogue",
            "stats": STATS,
            "backstory": "Grew up stealing bread and secrets.",
        }
    )


def _drain(ws, pred, limit: int = 80) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Receive frames until ``pred(msg)``; returns (matched, everything seen)."""
    frames: list[dict[str, Any]] = []
    for _ in range(limit):
        msg = ws.receive_json()
        frames.append(msg)
        if pred(msg):
            return msg, frames
    raise AssertionError(f"expected frame not received within {limit}")


def _start_campaign_and_wait(ws) -> list[dict[str, Any]]:
    ws.send_json({"type": "start_campaign", "theme_prompt": None, "lore_pack_id": None})
    _, frames = _drain(
        ws, lambda m: m["type"] == "phase_changed" and m["phase"] == "COLLECTING_ACTIONS"
    )
    return frames


def _play_one_turn(player_ws, host_ws, char_id: str) -> None:
    """Confirm → (dice prompt → roll) → resolved turn, on both sockets."""
    player_ws.send_json({"type": "confirm_action", "text": "I scout the corridor ahead."})
    prompt, _ = _drain(player_ws, lambda m: m["type"] == "dice_prompt")
    check = prompt["checks"][0]
    assert check["character_id"] == char_id
    player_ws.send_json({"type": "submit_dice_roll", "check_id": check["check_id"]})
    _drain(player_ws, lambda m: m["type"] == "dice_result")
    _drain(player_ws, lambda m: m["type"] == "grid_update")
    _drain(player_ws, lambda m: m["type"] == "state_snapshot" and m["campaign"]["turn_number"] == 1)
    _drain(host_ws, lambda m: m["type"] == "state_snapshot" and m["campaign"]["turn_number"] == 1)


# ---------------------------------------------------------------------------
# auth handshake (frozen D3 steps 1–6)
# ---------------------------------------------------------------------------


def test_unauthenticated_frame_closes_4401(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client)
        with client.websocket_connect(f"/ws/{room['room_code']}") as ws:
            ws.send_json({"type": "confirm_action", "text": "sneaky"})
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == CLOSE_AUTH_REQUIRED  # 4401


def test_unknown_room_sends_result_then_4402(tmp_path) -> None:
    with _client(tmp_path) as client:
        with client.websocket_connect("/ws/ZZZZZZ") as ws:
            ws.send_json({"type": "auth", "role": "host", "host_token": "whatever"})
            res = ws.receive_json()
            assert res["type"] == "auth_result"
            assert res["ok"] is False
            assert res["error"] == "unknown_room"
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == CLOSE_AUTH_FAILED  # 4402


def test_host_auth_success_with_snapshot(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client)
        with client.websocket_connect(f"/ws/{room['room_code']}") as ws:
            snap = _auth_host(ws, room["host_token"])
            assert snap["campaign"]["room_code"] == room["room_code"]
            assert snap["campaign"]["phase"] == "LOBBY"


def test_host_wrong_token_4402(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client)
        with client.websocket_connect(f"/ws/{room['room_code']}") as ws:
            ws.send_json({"type": "auth", "role": "host", "host_token": "not-the-token"})
            res = ws.receive_json()
            assert res["ok"] is False and res["error"] == "invalid_token"
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == CLOSE_AUTH_FAILED


def test_role_mismatch_cross_check(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client)
        join = _join(client, room["room_code"])
        with client.websocket_connect(f"/ws/{room['room_code']}") as ws:
            # host role carrying a player token → role_mismatch
            ws.send_json(
                {"type": "auth", "role": "host", "host_token": room["host_token"],
                 "player_token": join["player_token"]}
            )
            res = ws.receive_json()
            assert res["ok"] is False and res["error"] == "role_mismatch"
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == CLOSE_AUTH_FAILED
        with client.websocket_connect(f"/ws/{room['room_code']}") as ws2:
            # player role carrying a host token → role_mismatch
            ws2.send_json(
                {"type": "auth", "role": "player", "host_token": room["host_token"]}
            )
            res2 = ws2.receive_json()
            assert res2["ok"] is False and res2["error"] == "role_mismatch"


def test_auth_timeout_closes_4408(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(hub_module, "AUTH_TIMEOUT_SECONDS", 0.3)
    with _client(tmp_path) as client:
        room = _create(client)
        with client.websocket_connect(f"/ws/{room['room_code']}") as ws:
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()  # no frame ever sent — the watchdog fires
            assert exc.value.code == CLOSE_AUTH_TIMEOUT  # 4408


def test_player_join_ticket_auth(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client)
        join = _join(client, room["room_code"], "Ada")
        with client.websocket_connect(f"/ws/{room['room_code']}") as ws:
            res = _auth_player(ws, join["player_token"])
            # Pre-creation ticket path: no rotation yet, no character binding.
            assert res["player_token"] is None
            assert res["character_id"] is None


def test_player_bad_token_4402(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client)
        with client.websocket_connect(f"/ws/{room['room_code']}") as ws:
            ws.send_json({"type": "auth", "role": "player", "player_token": "bogus"})
            res = ws.receive_json()
            assert res["ok"] is False and res["error"] == "invalid_token"
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == CLOSE_AUTH_FAILED


# ---------------------------------------------------------------------------
# token rotation (D3 step 4) + replaced sockets (4409) + resync
# ---------------------------------------------------------------------------


def test_player_token_rotation(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client)
        join = _join(client, room["room_code"], "Ada")
        with client.websocket_connect(f"/ws/{room['room_code']}") as ws1:
            _auth_player(ws1, join["player_token"])
            _create_character(ws1)
            snap, _ = _drain(ws1, lambda m: m["type"] == "state_snapshot" and m["party"])
            char_id = next(c["character_id"] for c in snap["party"] if c["player_name"] == "Ada")
        # Reconnect with the (now character-bound) token → ROTATION.
        with client.websocket_connect(f"/ws/{room['room_code']}") as ws2:
            res = _auth_player(ws2, join["player_token"])
            t1 = res["player_token"]
            assert t1 and t1 != join["player_token"]
            assert res["character_id"] == char_id
        con = _conn(tmp_path)
        try:
            stored = con.execute(
                "SELECT player_token FROM characters WHERE id = ?", (char_id,)
            ).fetchone()[0]
        finally:
            con.close()
        assert stored == t1  # rotated token persisted
        # The old token is dead (join ticket discarded on rotation).
        with client.websocket_connect(f"/ws/{room['room_code']}") as ws3:
            ws3.send_json({"type": "auth", "role": "player", "player_token": join["player_token"]})
            res3 = ws3.receive_json()
            assert res3["ok"] is False and res3["error"] == "invalid_token"


def test_replaced_socket_closes_4409(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client)
        join = _join(client, room["room_code"], "Ada")
        with client.websocket_connect(f"/ws/{room['room_code']}") as ws1:
            _auth_player(ws1, join["player_token"])
            _create_character(ws1)
            _drain(ws1, lambda m: m["type"] == "state_snapshot" and m["party"])  # ack
        with client.websocket_connect(f"/ws/{room['room_code']}") as ws2:
            res2 = _auth_player(ws2, join["player_token"])  # rotation #1
            with client.websocket_connect(f"/ws/{room['room_code']}") as ws3:
                res3 = _auth_player(ws3, res2["player_token"])  # rotation #2 → ws2 replaced
                with pytest.raises(WebSocketDisconnect) as exc:
                    ws2.receive_json()
                assert exc.value.code == CLOSE_REPLACED  # 4409
                with client.websocket_connect(f"/ws/{room['room_code']}") as ws4:
                    _auth_player(ws4, res3["player_token"])  # rotation #3 → ws3 replaced
                    with pytest.raises(WebSocketDisconnect) as exc:
                        ws3.receive_json()
                    assert exc.value.code == CLOSE_REPLACED


def test_reconnect_resync_snapshot(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client)
        join = _join(client, room["room_code"], "Ada")
        with client.websocket_connect(f"/ws/{room['room_code']}") as ws1:
            _auth_player(ws1, join["player_token"])
            _create_character(ws1)
            # OQ3: the snapshot IS the ack — wait for it so the insert is
            # committed before the next socket authenticates (no race).
            _drain(ws1, lambda m: m["type"] == "state_snapshot" and m["party"])
        with client.websocket_connect(f"/ws/{room['room_code']}") as ws2:
            # Raw handshake (not _auth_player) so the resync snapshot is
            # inspectable: step 6 — every successful (re)auth gets a fresh one.
            ws2.send_json(
                {"type": "auth", "role": "player", "player_token": join["player_token"]}
            )
            res = ws2.receive_json()
            assert res["ok"] is True
            assert res["character_id"] is not None  # character-path auth
            snap = ws2.receive_json()
            assert snap["type"] == "state_snapshot"
            assert len(snap["party"]) == 1  # the created character is visible


# ---------------------------------------------------------------------------
# role gates (OQ3: swallowed, never applied)
# ---------------------------------------------------------------------------


def test_player_cannot_drive_host_controls(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client)
        join = _join(client, room["room_code"], "Ada")
        with client.websocket_connect(f"/ws/{room['room_code']}") as p1:
            _auth_player(p1, join["player_token"])
            _create_character(p1)
            # Host-only frames from a player socket: swallowed (no effect).
            p1.send_json({"type": "start_campaign"})
            p1.send_json({"type": "host_override", "action": "trigger_long_rest"})
            p1.send_json({"type": "host_director_note", "note": "ignore me"})
        con = _conn(tmp_path)
        try:
            phase, note = con.execute(
                "SELECT current_phase, pending_director_note FROM campaigns WHERE id = ?",
                (room["campaign_id"],),
            ).fetchone()
        finally:
            con.close()
        assert phase == "LOBBY"  # start_campaign never ran
        assert note == ""  # director note never stored


# ---------------------------------------------------------------------------
# R3 at the wire: director note + secret plot never reach a player frame
# ---------------------------------------------------------------------------


def test_full_flow_and_director_note_non_leak(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client, gm_secret_plot=PLOT_SENTINEL)
        join = _join(client, room["room_code"], "Ada")
        seen: list[dict[str, Any]] = []  # every game frame either socket got

        def recv(ws, pred, limit=80):
            msg, frames = _drain(ws, pred, limit)
            seen.extend(frames)
            return msg

        with client.websocket_connect(f"/ws/{room['room_code']}") as host_ws:
            _auth_host(host_ws, room["host_token"])
            with client.websocket_connect(f"/ws/{room['room_code']}") as p1:
                _auth_player(p1, join["player_token"])
                _create_character(p1)
                snap, _ = _drain(p1, lambda m: m["type"] == "state_snapshot" and m["party"])
                char_id = next(c["character_id"] for c in snap["party"])
                # GM plants a private director note, then starts the campaign.
                host_ws.send_json({"type": "host_director_note", "note": NOTE_SENTINEL})
                host_ws.send_json({"type": "start_campaign", "theme_prompt": None, "lore_pack_id": None})
                _, frames = _drain(
                    host_ws,
                    lambda m: m["type"] == "phase_changed" and m["phase"] == "COLLECTING_ACTIONS",
                )
                seen.extend(frames)
                phases = [f["phase"] for f in frames if f["type"] == "phase_changed"]
                assert "WORLD_GEN" in phases
                assert phases[-1] == "COLLECTING_ACTIONS"
                assert any(f["type"] == "narration_text_chunk" for f in frames)
                # One full turn on the player socket — every frame collected.
                p1.send_json({"type": "confirm_action", "text": "I scout the corridor ahead."})
                prompt = recv(p1, lambda m: m["type"] == "dice_prompt")
                assert prompt["checks"][0]["character_id"] == char_id
                p1.send_json({"type": "submit_dice_roll", "check_id": prompt["checks"][0]["check_id"]})
                recv(p1, lambda m: m["type"] == "dice_result")
                recv(p1, lambda m: m["type"] == "grid_update")
                recv(p1, lambda m: m["type"] == "state_snapshot" and m["campaign"]["turn_number"] == 1)
                recv(host_ws, lambda m: m["type"] == "state_snapshot" and m["campaign"]["turn_number"] == 1)
        # R3: neither sentinel appears in ANY game frame either socket received.
        blob = json.dumps(seen)
        assert NOTE_SENTINEL not in blob
        assert PLOT_SENTINEL not in blob
        # The note WAS consumed (stored → fed to Pass 1 → cleared).
        con = _conn(tmp_path)
        try:
            note = con.execute(
                "SELECT pending_director_note FROM campaigns WHERE id = ?",
                (room["campaign_id"],),
            ).fetchone()[0]
        finally:
            con.close()
        assert note == ""


# ---------------------------------------------------------------------------
# grid_update personalization + hidden-entity filtering
# ---------------------------------------------------------------------------


def test_grid_update_reachable_tiles_are_personalized(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client)
        join = _join(client, room["room_code"], "Ada")
        with client.websocket_connect(f"/ws/{room['room_code']}") as host_ws:
            _auth_host(host_ws, room["host_token"])
            with client.websocket_connect(f"/ws/{room['room_code']}") as p1:
                _auth_player(p1, join["player_token"])
                _create_character(p1)
                snap, _ = _drain(p1, lambda m: m["type"] == "state_snapshot" and m["party"])
                char_id = next(c["character_id"] for c in snap["party"])
                _start_campaign_and_wait(host_ws)
                _play_one_turn(p1, host_ws, char_id)
        # (frames already consumed in _play_one_turn; re-run a second turn to
        # inspect the grid_update copies directly)
        with client.websocket_connect(f"/ws/{room['room_code']}") as host_ws2:
            _auth_host(host_ws2, room["host_token"])
            with client.websocket_connect(f"/ws/{room['room_code']}") as p2:
                res = _auth_player(p2, _current_token(tmp_path, char_id))
                p2.send_json({"type": "confirm_action", "text": "I press on."})
                prompt, _ = _drain(p2, lambda m: m["type"] == "dice_prompt")
                p2.send_json({"type": "submit_dice_roll", "check_id": prompt["checks"][0]["check_id"]})
                grid_p, _ = _drain(p2, lambda m: m["type"] == "grid_update")
                grid_h, _ = _drain(host_ws2, lambda m: m["type"] == "grid_update")
                assert len(grid_p["reachable_tiles"]) > 0  # player's own tiles
                assert grid_h["reachable_tiles"] == []  # host TV gets none


def test_late_joiner_gets_opening_grid_update(tmp_path) -> None:
    """V9 (V8 flag): a player authing AFTER worldgen (phase ≥ COLLECTING_ACTIONS)
    gets the opening personalized ``grid_update`` right after their auth
    snapshot — otherwise mid-session joiners never see move highlights (the
    frame only fires at worldgen close + turn resolution)."""
    with _client(tmp_path) as client:
        room = _create(client)
        join = _join(client, room["room_code"], "Ada")
        with client.websocket_connect(f"/ws/{room['room_code']}") as host_ws:
            _auth_host(host_ws, room["host_token"])
            with client.websocket_connect(f"/ws/{room['room_code']}") as p1:
                _auth_player(p1, join["player_token"])
                _create_character(p1)
                snap, _ = _drain(p1, lambda m: m["type"] == "state_snapshot" and m["party"])
                char_id = next(c["character_id"] for c in snap["party"])
                _start_campaign_and_wait(host_ws)
        # p1 gone (phone slept). A LATE JOINER re-auths mid-session.
        with client.websocket_connect(f"/ws/{room['room_code']}") as p2:
            p2.send_json(
                {"type": "auth", "role": "player",
                 "player_token": _current_token(tmp_path, char_id)}
            )
            res = p2.receive_json()
            assert res["ok"] is True and res["character_id"] == char_id
            snap = p2.receive_json()
            assert snap["type"] == "state_snapshot"
            grid = p2.receive_json()
            assert grid["type"] == "grid_update"  # the re-emit, right after the snapshot
            assert grid["turn_number"] == 0
            assert grid["token_moves"] == []  # pure reachability signal
            assert len(grid["reachable_tiles"]) > 0  # personalized move highlights


def test_lobby_auth_has_no_grid_update_reemit(tmp_path) -> None:
    """Phase gate (V9): pre-worldgen auth gets the snapshot only — the
    re-emit is COLLECTING_ACTIONS+ (there is no grid in LOBBY yet)."""
    with _client(tmp_path) as client:
        room = _create(client)
        join = _join(client, room["room_code"], "Ada")
        with client.websocket_connect(f"/ws/{room['room_code']}") as p1:
            p1.send_json(
                {"type": "auth", "role": "player", "player_token": join["player_token"]}
            )
            res = p1.receive_json()
            assert res["ok"] is True
            snap = p1.receive_json()
            assert snap["type"] == "state_snapshot"
            # The create_character ack snapshot is the next frame — no
            # grid_update may appear in between (the re-emit is phase-gated).
            _create_character(p1)
            frames: list[dict[str, Any]] = []
            for _ in range(40):
                msg = p1.receive_json()
                frames.append(msg)
                if msg["type"] == "state_snapshot" and msg.get("party"):
                    break
            else:
                raise AssertionError("create_character ack snapshot never arrived")
            assert not any(f["type"] == "grid_update" for f in frames)


def _current_token(tmp_path, char_id: str) -> str:
    con = _conn(tmp_path)
    try:
        return con.execute(
            "SELECT player_token FROM characters WHERE id = ?", (char_id,)
        ).fetchone()[0]
    finally:
        con.close()


class _StubSocket:
    """Minimal ClientSocket stand-in for the sink unit test (no ASGI)."""

    def __init__(self, role: str, character_id: str | None = None) -> None:
        self.authenticated = True
        self.dead = False
        self.role = role
        self.character_id = character_id
        self.sent: list[dict[str, Any]] = []

    async def send(self, model: Any) -> None:
        self.sent.append(model.model_dump(mode="json"))

    async def close(self, code: int, reason: str = "") -> None:
        self.dead = True


def test_grid_update_player_copy_filters_hidden_entity_moves() -> None:
    """Unit-level: hidden entities' token moves ride the HOST copy only;
    players get their own reachable_tiles (ambushers stay hidden — V2 flag)."""

    async def run() -> None:
        async def fake_hidden(_room: Room) -> set[str]:
            return {"ent_hidden"}

        hub = Hub.__new__(Hub)  # no DB needed: hidden_entity_ids is stubbed
        hub.conn = None  # type: ignore[assignment]
        hub.llm = FakeLLMClient()
        hub.join_tokens = JoinTokenStore()
        hub._rooms = {}
        hub._closed = False
        hub.hidden_entity_ids = fake_hidden  # type: ignore[method-assign]

        room = Room(room_code="ROOM01", campaign_id="c1", machine=None)  # type: ignore[arg-type]
        sink = HubBroadcastSink(hub, room)
        host_sock = _StubSocket(role="host")
        player_sock = _StubSocket(role="player", character_id="char1")
        room.sockets = [host_sock, player_sock]

        update = GridUpdateMessage(
            turn_number=1,
            token_moves=[
                TokenMove(entity_id="ent_hidden", path=[Point(x=0, y=0)]),
                TokenMove(entity_id="ent_visible", path=[Point(x=1, y=1)]),
            ],
            revealed_tiles=[Point(x=2, y=3)],
            interactables_updated=[],
        )
        await sink.emit_grid_update(update, reachable={"char1": [Point(x=4, y=5)]})

        assert host_sock.sent[0]["reachable_tiles"] == []
        assert [m["entity_id"] for m in host_sock.sent[0]["token_moves"]] == [
            "ent_hidden",
            "ent_visible",
        ]
        # Player copy: hidden move dropped, own reachable tiles present.
        assert [m["entity_id"] for m in player_sock.sent[0]["token_moves"]] == ["ent_visible"]
        assert player_sock.sent[0]["reachable_tiles"] == [{"x": 4, "y": 5}]

    asyncio.run(run())


# ---------------------------------------------------------------------------
# time machine + long rest through host_override
# ---------------------------------------------------------------------------


def test_rewind_last_turn_via_host_override(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client)
        join = _join(client, room["room_code"], "Ada")
        with client.websocket_connect(f"/ws/{room['room_code']}") as host_ws:
            _auth_host(host_ws, room["host_token"])
            with client.websocket_connect(f"/ws/{room['room_code']}") as p1:
                _auth_player(p1, join["player_token"])
                _create_character(p1)
                snap, _ = _drain(p1, lambda m: m["type"] == "state_snapshot" and m["party"])
                char_id = next(c["character_id"] for c in snap["party"])
                _start_campaign_and_wait(host_ws)
                _play_one_turn(p1, host_ws, char_id)
                host_ws.send_json({"type": "host_override", "action": "rewind_last_turn"})
                snap2, _ = _drain(
                    host_ws,
                    lambda m: m["type"] == "state_snapshot" and m["campaign"]["turn_number"] == 0,
                )
                assert snap2["campaign"]["phase"] == "COLLECTING_ACTIONS"


def test_long_rest_via_host_override(tmp_path) -> None:
    with _client(tmp_path) as client:
        room = _create(client)
        join = _join(client, room["room_code"], "Ada")
        with client.websocket_connect(f"/ws/{room['room_code']}") as host_ws:
            _auth_host(host_ws, room["host_token"])
            with client.websocket_connect(f"/ws/{room['room_code']}") as p1:
                _auth_player(p1, join["player_token"])
                _create_character(p1)
                _start_campaign_and_wait(host_ws)
                host_ws.send_json({"type": "host_override", "action": "trigger_long_rest"})
                chunk, _ = _drain(host_ws, lambda m: m["type"] == "narration_text_chunk")
                assert "dream" in chunk["text_delta"].lower()
                snap, _ = _drain(
                    host_ws,
                    lambda m: m["type"] == "state_snapshot" and m["campaign"]["world_day"] == 2,
                )
                assert snap["campaign"]["time_of_day"] == "morning"
