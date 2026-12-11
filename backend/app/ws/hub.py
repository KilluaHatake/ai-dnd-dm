"""WS hub (V5/M4) — the frozen contract's server side (docs/contract-freeze.md §1–§3).

Owns the ``/ws/{room_code}`` endpoint and every runtime obligation the V0.2
freeze lists but does not implement:

* **Auth-first handshake** (decision D3, frozen steps 1–6): upgrade → mark
  unauthenticated → ``AUTH_TIMEOUT_SECONDS`` watchdog (close ``4408``); first
  frame MUST be ``auth`` (anything else → ``4401``); failure →
  ``auth_result(ok=False)`` then ``4402``; success → ``auth_result(ok=True)``
  + a fresh ``state_snapshot`` (reconnect resync).
* **Player-token rotation** (D3 step 4): every successful character-path
  player auth mints ``secrets.token_urlsafe(32)``, persists it to
  ``characters.player_token`` and returns it; older sockets for the same
  character close with ``4409``. Join tickets (OQ2, ``app/api/sessions``) are
  superseded on character binding / rotation.
* **Broadcasts through the snapshot whitelist path** (R3/D7): ``state_snapshot``
  is built EXCLUSIVELY via ``api/campaigns.build_room_snapshot`` (which calls
  ``ws/snapshot.build_state_snapshot``) — players receive
  ``filter_snapshot_for_player`` copies (hidden entities dropped), the host TV
  the unfiltered one. The machine never constructs snapshots itself.
* **Per-recipient ``grid_update``**: each player gets their own
  ``reachable_tiles`` (host gets ``[]``); moves of ``is_hidden`` entities are
  filtered from player copies (ambushers stay hidden until Pass 1 reveals them).
* **Role gates** (OQ3 — no generic error channel): host-only
  (``start_campaign``, ``host_director_note``, ``host_override``,
  ``narration_playback_done``) and player-only (``create_character``,
  ``confirm_action``, ``submit_dice_roll``) messages are SWALLOWED (logged)
  from the wrong role — the frozen set has no error frame to answer with.
* **Director notes** are GM-only by construction: stored via the machine into
  ``campaigns.pending_director_note``, consumed by the next Pass 1 call,
  cleared — never broadcast, never in a snapshot (D7).
* **Time machine + long rest** ride ``host_override``: ``rewind_last_turn`` /
  ``regenerate_last_turn`` / ``trigger_long_rest`` / ``force_end_input`` /
  ``pause`` delegate to ``TurnStateMachine`` (V1 ``restore_turn_snapshot`` is
  atomic; the machine's fault-injection test proves R5).

V7 obligations (IMPLEMENTED): the injected ``LLMClient`` can be the slot-aware
strata client (``app/ai/llm_client.py``); ``oracle_roller`` (``oracles.load_roller``
seeded from ``campaigns.oracle_seeds``) and ``lore_conn``
(``lorebook.scan_recent_context``) are wired into every per-room machine
(``content.db`` optional — graceful ``None``); ``start_campaign`` worldgen runs
as a tracked background task off the socket receive loop (phase frames cover
the wait). Flags carried forward: a failed worldgen leaves the campaign in
``WORLD_GEN`` (the v1 world persist is not transactional — rollback/retry is a
V9 concern); CR-matched ``CreatureSpec`` injection into the frozen
``start_campaign`` grid call (mapping lives in ``app/ai/worldgen.py``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import sqlite3
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import aiosqlite
from fastapi import WebSocket
from pydantic import BaseModel
from starlette.websockets import WebSocketDisconnect

from app.ai.llm_seam import LLMClient
from app.api.campaigns import build_room_snapshot, parsed_campaign_by_room_code
from app.api.sessions import JoinTokenStore
from app.content import oracles
from app.db import repositories as repos
from app.engine.state_machine import (
    StateMachineError,
    TurnStateMachine,
    _LockedAction,
)
from app.ws.protocol import (
    AUTH_TIMEOUT_SECONDS,
    CLOSE_AUTH_FAILED,
    CLOSE_AUTH_REQUIRED,
    CLOSE_AUTH_TIMEOUT,
    CLOSE_REPLACED,
    AuthMessage,
    AuthResultMessage,
    ConfirmActionMessage,
    CreateCharacterMessage,
    GridUpdateMessage,
    HostDirectorNoteMessage,
    HostOverrideMessage,
    NarrationPlaybackDoneMessage,
    ProtocolError,
    StartCampaignMessage,
    SubmitDiceRollMessage,
    parse_c2s,
)
from app.ws.snapshot import filter_snapshot_for_player

log = logging.getLogger("app.ws.hub")

#: Message types restricted to the host role (wrong role → swallowed, OQ3).
HOST_ONLY_TYPES = frozenset(
    {
        "start_campaign",
        "host_director_note",
        "host_override",
        "narration_playback_done",
    }
)
#: Message types restricted to player role.
PLAYER_ONLY_TYPES = frozenset({"create_character", "confirm_action", "submit_dice_roll"})
#: V9 (V8 flag): phases from COLLECTING_ACTIONS onward — a player authing in
#: any of these still needs move highlights (the opening grid_update already
#: fired without them). LOBBY/WORLD_GEN/NARRATING: no grid yet or actions not
#: open — the auth snapshot suffices.
_LATE_JOIN_PHASES = frozenset(
    {"COLLECTING_ACTIONS", "ADJUDICATING", "ROLLING_DICE", "RESOLVING"}
)


def _oracle_seed(campaign: Mapping[str, Any] | None) -> int | None:
    """``datasworn_seed`` from ``campaigns.oracle_seeds_json`` (None pre-worldgen)."""
    raw = (campaign or {}).get("oracle_seeds_json")
    if not raw:
        return None
    try:
        seed = json.loads(raw).get("datasworn_seed")
    except (ValueError, TypeError, AttributeError):
        return None
    try:
        return int(seed) if seed is not None else None
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# sockets + rooms
# ---------------------------------------------------------------------------


@dataclass
class ClientSocket:
    """One authenticated-or-not WS connection bound to a room."""

    websocket: WebSocket
    room_code: str
    authenticated: bool = False
    role: str | None = None
    character_id: str | None = None
    player_name: str | None = None
    #: Plaintext credential the socket authenticated with (join ticket or the
    #: pre-rotation character token) — needed to bind ``create_character``.
    auth_token: str | None = None
    dead: bool = False

    async def send(self, model: BaseModel) -> None:
        if self.dead:
            return
        try:
            await self.websocket.send_json(model.model_dump(mode="json"))
        except (WebSocketDisconnect, RuntimeError):
            self.dead = True

    async def close(self, code: int, reason: str = "") -> None:
        if self.dead:
            return
        self.dead = True
        try:
            await self.websocket.close(code=code, reason=reason)
        except Exception:  # pragma: no cover — client already gone
            pass


@dataclass
class Room:
    """One campaign room: machine + live sockets (state lives in the DB, so
    rooms survive socket churn — reconnect resync just works)."""

    room_code: str
    campaign_id: str
    machine: TurnStateMachine
    sockets: list[ClientSocket] = field(default_factory=list)
    sockets_by_character: dict[str, ClientSocket] = field(default_factory=dict)
    #: Serializes state-mutating dispatch (double-adjudication guard: two
    #: simultaneous confirms must not both see "all living ready").
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    #: V7: the tracked background worldgen task (double-start guard).
    start_task: asyncio.Task[None] | None = None


# ---------------------------------------------------------------------------
# the sink the machine broadcasts through
# ---------------------------------------------------------------------------


class HubBroadcastSink:
    """``TurnSink`` implementation: every frame leaves through here, and
    player-bound state goes through the snapshot whitelist path (R3)."""

    def __init__(self, hub: "Hub", room: Room) -> None:
        self._hub = hub
        self._room = room

    async def emit_all(self, message: Any) -> None:
        for sock in list(self._room.sockets):
            if sock.authenticated and not sock.dead:
                await sock.send(message)

    async def emit_grid_update(
        self, update: GridUpdateMessage, *, reachable: Mapping[str, Sequence[Any]]
    ) -> None:
        hidden = await self._hub.hidden_entity_ids(self._room)
        for sock in list(self._room.sockets):
            if not sock.authenticated or sock.dead:
                continue
            await sock.send(self._personalized_copy(sock, update, hidden, reachable))

    async def emit_grid_update_to(
        self, sock: ClientSocket, update: GridUpdateMessage,
        *, reachable: Mapping[str, Sequence[Any]],
    ) -> None:
        """Single-socket personalized copy — V9 late-joiner re-emit."""
        if not sock.authenticated or sock.dead:
            return
        hidden = await self._hub.hidden_entity_ids(self._room)
        await sock.send(self._personalized_copy(sock, update, hidden, reachable))

    def _personalized_copy(
        self, sock: ClientSocket, update: GridUpdateMessage,
        hidden: set[str], reachable: Mapping[str, Sequence[Any]],
    ) -> GridUpdateMessage:
        if sock.role == "host":
            return update.model_copy(update={"reachable_tiles": []})
        # Player copy: own reachable tiles; hidden-entity moves dropped.
        own = reachable.get(sock.character_id or "", [])
        visible = [m for m in update.token_moves if m.entity_id not in hidden]
        return update.model_copy(
            update={"reachable_tiles": list(own), "token_moves": visible}
        )

    async def emit_snapshot(self) -> None:
        for sock in list(self._room.sockets):
            if not sock.authenticated or sock.dead:
                continue
            await self.emit_snapshot_to(sock)

    async def emit_snapshot_to(self, sock: ClientSocket) -> None:
        """Single-socket snapshot delivery (auth handshake step 6: fresh
        snapshot on every successful (re)auth). Player copies go through the
        whitelist filter; the host TV gets the unfiltered snapshot."""
        snap = await build_room_snapshot(
            self._hub.conn, await self._hub.campaign_row(self._room)
        )
        view = snap if sock.role == "host" else filter_snapshot_for_player(snap)
        await sock.send(view)


# ---------------------------------------------------------------------------
# the hub
# ---------------------------------------------------------------------------


class Hub:
    """Room registry + auth handshake + dispatch. One instance per app
    (``app.state.hub``), shared ``campaigns.db`` connection, injected LLM,
    optional ``content.db`` connection (lore + oracles; graceful None)."""

    def __init__(
        self,
        conn: aiosqlite.Connection,
        *,
        join_tokens: JoinTokenStore,
        llm: LLMClient,
        content_conn: aiosqlite.Connection | None = None,
    ) -> None:
        self.conn = conn
        self.join_tokens = join_tokens
        self.llm = llm
        self.content_conn = content_conn
        self._rooms: dict[str, Room] = {}
        self._background_tasks: set[asyncio.Task[None]] = set()
        self._closed = False

    # -- room resolution ------------------------------------------------------

    async def campaign_row(self, room: Room) -> dict[str, Any] | None:
        return await repos.get_campaign(self.conn, room.campaign_id)

    async def resolve_room(self, room_code: str) -> Room | None:
        """Room for ``room_code`` (created on first sight) or None (unknown)."""
        room = self._rooms.get(room_code)
        if room is not None:
            return room
        campaign = await parsed_campaign_by_room_code(self.conn, room_code)
        if campaign is None:
            return None
        # V7 seams (V5 note #3): lore context + seed-injectable oracle roller,
        # both optional — content.db absent ⇒ graceful None (hermetic gate).
        roller: oracles.OracleRoller | None = None
        if self.content_conn is not None:
            try:
                roller = await oracles.load_roller(self.content_conn, seed=_oracle_seed(campaign))
            except Exception:
                log.exception("oracle roller load failed — crit-fail twists stay off")
        room = Room(
            room_code=room_code,
            campaign_id=str(campaign["campaign_id"]),
            machine=TurnStateMachine(  # placeholder sink, rebound right after
                self.conn,
                campaign_id=str(campaign["campaign_id"]),
                sink=_NullSink(),
                llm=self.llm,
                lore_conn=self.content_conn,
                oracle_roller=roller,
            ),
        )
        room.machine.sink = HubBroadcastSink(self, room)
        self._rooms[room_code] = room
        return room

    async def hidden_entity_ids(self, room: Room) -> set[str]:
        campaign = await self.campaign_row(room)
        location_id = campaign.get("current_location_id") if campaign else None
        if not location_id:
            return set()
        rows = await repos._fetch_all(
            self.conn,
            "SELECT id FROM grid_entities WHERE location_id = ? AND is_hidden = 1",
            (location_id,),
        )
        return {str(r["id"]) for r in rows}

    # -- auth (frozen D3 steps 2–6) --------------------------------------------

    async def authenticate(self, sock: ClientSocket, msg: AuthMessage) -> bool:
        """Validate the first frame; True on success (socket stays open).
        Failures send ``auth_result(ok=False)`` and close ``4402``."""
        room = await self.resolve_room(sock.room_code)
        if room is None:
            await sock.send(AuthResultMessage(ok=False, error="unknown_room"))
            await sock.close(CLOSE_AUTH_FAILED, "unknown_room")
            return False

        if msg.role == "host":
            return await self._auth_host(room, sock, msg)
        return await self._auth_player(room, sock, msg)

    async def _auth_host(self, room: Room, sock: ClientSocket, msg: AuthMessage) -> bool:
        if msg.player_token is not None:
            await self._auth_fail(sock, "role_mismatch")
            return False
        if not msg.host_token:
            await self._auth_fail(sock, "invalid_token")
            return False
        campaign = await self.campaign_row(room)
        stored = (campaign or {}).get("host_token_hash")
        if not stored or not secrets.compare_digest(
            hashlib.sha256(msg.host_token.encode("utf-8")).hexdigest(), str(stored)
        ):
            await self._auth_fail(sock, "invalid_token")
            return False

        sock.authenticated = True
        sock.role = "host"
        room.sockets.append(sock)
        await sock.send(AuthResultMessage(ok=True, role="host"))
        # Step 6: fresh snapshot on every successful (re)auth (resync).
        sink = HubBroadcastSink(self, room)
        await sink.emit_snapshot_to(sock)
        return True

    async def _auth_player(self, room: Room, sock: ClientSocket, msg: AuthMessage) -> bool:
        if msg.host_token is not None:
            await self._auth_fail(sock, "role_mismatch")
            return False
        if not msg.player_token:
            await self._auth_fail(sock, "invalid_token")
            return False

        character = await self._find_character(room, msg.player_token)
        if character is not None:
            await self._auth_character(room, sock, msg.player_token, character)
            return True

        ticket = self.join_tokens.validate(msg.player_token, room.room_code)
        if ticket is None:
            await self._auth_fail(sock, "invalid_token")
            return False

        # Pre-creation join ticket: bind identity, no rotation (the persisted
        # character token rotates on the first post-creation auth instead).
        sock.authenticated = True
        sock.role = "player"
        sock.player_name = ticket.player_name
        sock.auth_token = msg.player_token
        room.sockets.append(sock)
        await sock.send(AuthResultMessage(ok=True, role="player"))
        sink = HubBroadcastSink(self, room)
        await sink.emit_snapshot_to(sock)
        await self._late_join_grid_update(room, sock)
        return True

    async def _find_character(
        self, room: Room, token: str
    ) -> dict[str, Any] | None:
        rows = await repos._fetch_all(
            self.conn,
            "SELECT id, player_token, player_name, name FROM characters WHERE campaign_id = ?",
            (room.campaign_id,),
        )
        for row in rows:
            if secrets.compare_digest(str(row["player_token"]), token):
                return dict(row)
        return None

    async def _auth_character(
        self, room: Room, sock: ClientSocket, token: str, character: dict[str, Any]
    ) -> None:
        character_id = str(character["id"])
        # Rotation (D3 step 4): fresh token persisted + returned; the old one
        # (and any join ticket for it) is dead from here on.
        new_token = secrets.token_urlsafe(32)
        await repos._update_columns(
            self.conn, "characters", character_id, {"player_token": new_token}
        )
        self.join_tokens.discard(token)

        old = room.sockets_by_character.get(character_id)
        sock.authenticated = True
        sock.role = "player"
        sock.character_id = character_id
        sock.player_name = str(character["player_name"])
        sock.auth_token = new_token
        room.sockets.append(sock)
        room.sockets_by_character[character_id] = sock
        await sock.send(
            AuthResultMessage(
                ok=True, role="player", character_id=character_id, player_token=new_token
            )
        )
        if old is not None and old is not sock and not old.dead:
            await old.close(CLOSE_REPLACED, "replaced")
        sink = HubBroadcastSink(self, room)
        await sink.emit_snapshot_to(sock)
        await self._late_join_grid_update(room, sock)

    async def _auth_fail(self, sock: ClientSocket, error: str) -> None:
        await sock.send(AuthResultMessage(ok=False, error=error))  # type: ignore[arg-type]
        await sock.close(CLOSE_AUTH_FAILED, error)

    async def _late_join_grid_update(self, room: Room, sock: ClientSocket) -> None:
        """V9 (V8 flag): a player authing mid-session (phase ≥ COLLECTING_ACTIONS)
        would otherwise miss the opening ``grid_update`` — it fires at worldgen
        close and turn resolution only — and never see move highlights.
        Re-emit the opening reachability frame to THAT socket only."""
        campaign = await self.campaign_row(room)
        if not campaign or campaign.get("phase") not in _LATE_JOIN_PHASES:
            return
        update, reachable = await room.machine.build_opening_grid_update()
        await HubBroadcastSink(self, room).emit_grid_update_to(
            sock, update, reachable=reachable
        )

    # -- dispatch (authenticated frames) ----------------------------------------

    async def dispatch(self, sock: ClientSocket, msg: BaseModel) -> None:
        room = self._rooms.get(sock.room_code)
        if room is None:  # pragma: no cover — auth resolved the room already
            return
        msg_type = msg.type
        if msg_type in HOST_ONLY_TYPES and sock.role != "host":
            log.warning("host-only frame %r from player socket — ignored (OQ3)", msg_type)
            return
        if msg_type in PLAYER_ONLY_TYPES and sock.role != "player":
            log.warning("player-only frame %r from host socket — ignored (OQ3)", msg_type)
            return
        try:
            if isinstance(msg, CreateCharacterMessage):
                await self._on_create_character(room, sock, msg)
            elif isinstance(msg, StartCampaignMessage):
                if room.start_task is not None and not room.start_task.done():
                    log.warning(
                        "start_campaign ignored — worldgen already running (%s)", room.room_code
                    )
                    return
                # V7: worldgen is a slow LLM call — run it OFF the receive
                # loop (phase frames cover the wait; V5 note).
                room.start_task = self._spawn_background(
                    self._run_start_campaign(room, msg),
                    name=f"start_campaign:{room.room_code}",
                )
            elif isinstance(msg, ConfirmActionMessage):
                await self._on_confirm_action(room, sock, msg)
            elif isinstance(msg, SubmitDiceRollMessage):
                async with room.lock:
                    await room.machine.submit_dice_roll(
                        sock.character_id or "", msg.check_id
                    )
            elif isinstance(msg, NarrationPlaybackDoneMessage):
                await room.machine.narration_playback_done(msg.turn_number)
            elif isinstance(msg, HostDirectorNoteMessage):
                await room.machine.set_director_note(msg.note)
            elif isinstance(msg, HostOverrideMessage):
                await self._on_host_override(room, msg)
        except StateMachineError as exc:
            # Frozen set has no error channel (OQ3): log + swallow so one bad
            # frame never kills a socket mid-campaign.
            log.warning("state machine rejected %r: %s", msg_type, exc)

    async def _on_create_character(self, room: Room, sock: ClientSocket, msg: CreateCharacterMessage) -> None:
        if sock.character_id is None and not sock.auth_token:
            log.warning("create_character without a bound token — ignored")
            return
        if sock.character_id is not None:
            log.warning("duplicate create_character on one socket — ignored")
            return
        stats = msg.stats.model_dump()
        async with room.lock:
            character_id = str(uuid.uuid4())
            try:
                await room.machine.add_character(
                    character_id=character_id,
                    player_token=sock.auth_token or "",
                    player_name=sock.player_name or "player",
                    name=msg.name,
                    race=msg.race,
                    char_class=msg.char_class,
                    stats=stats,
                    backstory=msg.backstory,
                    sprite_id=msg.sprite_id,
                    portrait_id=msg.portrait_id,
                )
            except sqlite3.IntegrityError:
                # Two sockets racing the same token (v1: one device per
                # player) — UNIQUE(campaign_id, player_token) catches it.
                # OQ3: no error frame exists; the client sees no new snapshot.
                log.warning("create_character token race — ignored (UNIQUE)")
                return
        sock.character_id = character_id
        room.sockets_by_character[character_id] = sock
        if sock.auth_token:
            self.join_tokens.discard(sock.auth_token)  # ticket superseded by the row
        # add_character already emitted a state_snapshot via the sink (OQ3 ack).

    async def _on_confirm_action(self, room: Room, sock: ClientSocket, msg: ConfirmActionMessage) -> None:
        if sock.character_id is None:
            log.warning("confirm_action before character creation — ignored")
            return
        action = _LockedAction(
            character_id=sock.character_id,
            move_to=(msg.move_to.x, msg.move_to.y) if msg.move_to else None,
            target_kind=msg.target_kind,
            target_id=msg.target_id,
            quick_action=msg.quick_action,
            text=msg.text,
            is_whisper=msg.is_whisper,
        )
        async with room.lock:
            await room.machine.submit_action(sock.character_id, action)

    async def _on_host_override(self, room: Room, msg: HostOverrideMessage) -> None:
        machine = room.machine
        async with room.lock:
            if msg.action == "force_end_input":
                await machine.force_end_input()
            elif msg.action == "pause":
                machine.toggle_pause()
            elif msg.action == "rewind_last_turn":
                await machine.rewind_last_turn()
            elif msg.action == "regenerate_last_turn":
                await machine.regenerate_last_turn()
            elif msg.action == "trigger_long_rest":
                await machine.long_rest()

    # -- lifecycle ---------------------------------------------------------------

    def detach(self, sock: ClientSocket) -> None:
        room = self._rooms.get(sock.room_code)
        if room is None:
            return
        if sock in room.sockets:
            room.sockets.remove(sock)
        for char_id, other in list(room.sockets_by_character.items()):
            if other is sock:
                del room.sockets_by_character[char_id]

    async def shutdown(self) -> None:
        """Lifespan teardown: cancel background worldgen tasks, then close
        every live socket (idempotent)."""
        self._closed = True
        for task in list(self._background_tasks):
            task.cancel()
        if self._background_tasks:
            await asyncio.gather(*self._background_tasks, return_exceptions=True)
        for room in list(self._rooms.values()):
            for sock in list(room.sockets):
                await sock.close(1001, "server_shutdown")

    # -- V7 background worldgen ---------------------------------------------------

    def _spawn_background(self, coro: Any, *, name: str) -> asyncio.Task[None]:
        """Own a background task (tracked so ``shutdown`` can cancel it)."""
        task: asyncio.Task[None] = asyncio.create_task(coro, name=name)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def _run_start_campaign(self, room: Room, msg: StartCampaignMessage) -> None:
        """V7: worldgen OFF the host socket's receive loop (V5 note — the
        ``WORLD_GEN``/``NARRATING`` phase frames already cover the wait).
        ``room.lock`` keeps it serialized against other machine mutations.
        Failures are logged and swallowed (the frozen set has no error
        channel — OQ3); since V9 the machine rolls a failed worldgen back
        to LOBBY (phase revert + transactional world persist), so the host
        can simply retry ``start_campaign``."""
        async with room.lock:
            try:
                await room.machine.start_campaign(
                    theme_prompt=msg.theme_prompt, lore_pack_id=msg.lore_pack_id
                )
            except StateMachineError as exc:
                log.warning("start_campaign rejected: %s", exc)
                return
            except Exception:
                log.exception(
                    "start_campaign failed — rolled back to LOBBY; host may retry (no frozen error channel)"
                )
                return
            await self._rebind_oracle_roller(room)

    async def _rebind_oracle_roller(self, room: Room) -> None:
        """Re-seed the crit-fail roller from ``campaigns.oracle_seeds`` now
        that ``start_campaign`` has persisted ``datasworn_seed``
        (deterministic replays; PROGRESS deferred flag V3→V5/V7). The machine
        reads the roller attribute at roll time and no turn is in flight right
        after worldgen, so rebinding is safe (documented private seam)."""
        if self.content_conn is None:
            return
        try:
            campaign = await self.campaign_row(room)
            room.machine._oracle_roller = await oracles.load_roller(
                self.content_conn, seed=_oracle_seed(campaign)
            )
        except Exception:
            log.exception("oracle roller rebind failed — twists stay unseeded")


class _NullSink:
    """Placeholder sink so ``resolve_room`` can build the machine before the
    Room exists (the sink is rebound to a real ``HubBroadcastSink`` right after)."""

    async def emit_all(self, message: Any) -> None: ...

    async def emit_grid_update(self, update: Any, *, reachable: Any) -> None: ...

    async def emit_snapshot(self) -> None: ...


# ---------------------------------------------------------------------------
# the endpoint
# ---------------------------------------------------------------------------


async def _auth_timeout_watchdog(sock: ClientSocket) -> None:
    """Close ``4408`` when no auth lands within AUTH_TIMEOUT_SECONDS (frozen
    step 1/5 — no result frame on timeout). Reads the module global so tests
    can shorten it."""
    try:
        await asyncio.sleep(AUTH_TIMEOUT_SECONDS)
        if not sock.authenticated:
            await sock.close(CLOSE_AUTH_TIMEOUT, "auth_timeout")
    except asyncio.CancelledError:
        pass


async def websocket_endpoint(websocket: WebSocket, room_code: str) -> None:
    """``/ws/{room_code}`` — path param ONLY (frozen D3: no query-string secrets)."""
    hub: Hub = websocket.app.state.hub
    await websocket.accept()
    sock = ClientSocket(websocket=websocket, room_code=room_code)
    watchdog = asyncio.create_task(_auth_timeout_watchdog(sock))
    try:
        while True:
            try:
                raw = await websocket.receive_json()
            except (WebSocketDisconnect, RuntimeError):
                break
            if not isinstance(raw, dict):
                await sock.close(1002, "protocol_error")
                break
            try:
                msg = parse_c2s(raw)
            except ProtocolError:
                await sock.close(1002, "protocol_error")
                break
            if not sock.authenticated:
                if msg.type != "auth":
                    await sock.close(CLOSE_AUTH_REQUIRED, "auth_required")
                    break
                ok = await hub.authenticate(sock, msg)
                if ok:
                    watchdog.cancel()
                else:
                    break  # authenticate() already sent auth_result + closed
                continue
            await hub.dispatch(sock, msg)
    finally:
        watchdog.cancel()
        hub.detach(sock)
