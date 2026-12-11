"""REST campaign lifecycle (V5/M4 — plan §8 lobby entry, OQ1/OQ2).

* ``POST /api/campaigns`` — host creates a campaign. The server generates the
  room code and the host token; the token is returned ONCE and only its
  SHA-256 hash is stored (``campaigns.host_token_hash`` — OQ1). The WS hub
  re-derives the hash on every host auth (constant-time compare).
* ``POST /api/campaigns/{room_code}/join`` — player join: issues the
  pre-creation player token via the OQ2 join-ticket store (``app/api/sessions``).
* ``GET  /api/campaigns/{room_code}/bootstrap`` — player-safe initial state for
  clients before (or instead of) a WS connect. Built EXCLUSIVELY through
  ``ws/snapshot.build_state_snapshot`` + ``filter_snapshot_for_player`` — the
  same whitelist path the hub broadcasts (R3 structural guarantee; REST never
  grows a second serialization route).

This module also owns ``build_room_snapshot`` / ``campaign_by_room_code`` /
``character_rows`` — the row-fetch + snapshot assembly the WS hub reuses for
``state_snapshot`` emission (single source of truth for wire state).
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from typing import Any, Mapping

import aiosqlite
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.db import repositories as repos
from app.ws.protocol import PROTOCOL_VERSION, StateSnapshotMessage
from app.ws.snapshot import build_state_snapshot, filter_snapshot_for_player

#: Room-code alphabet: uppercase, unambiguous (no 0/O/1/I — read over voice/LAN).
ROOM_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
ROOM_CODE_LENGTH = 6
#: Attempts before giving up on a room-code collision (UNIQUE constraint).
ROOM_CODE_ATTEMPTS = 8

router = APIRouter(prefix="/api/campaigns", tags=["campaigns"])


# ---------------------------------------------------------------------------
# request / response models (REST-only — the WS contract stays frozen/untouched)
# ---------------------------------------------------------------------------


class CreateCampaignRequest(BaseModel):
    """Host-provided campaign seed. Everything is optional: worldgen (Pass 0)
    overwrites title/setting/plot at ``start_campaign`` anyway."""

    title: str = Field(default="New Campaign", min_length=1, max_length=120)
    tone: str = Field(default="heroic_fantasy", min_length=1, max_length=64)
    gm_secret_plot: str = Field(default="", max_length=2000)  # SERVER-ONLY (R3)


class CreateCampaignResponse(BaseModel):
    campaign_id: str
    room_code: str
    #: Shown ONCE — only the SHA-256 hash is persisted (campaigns.host_token_hash).
    host_token: str
    ws_path: str  # connect here (frozen D3: path param only, auth = first frame)
    phase: str = "LOBBY"


class JoinRequest(BaseModel):
    player_name: str = Field(min_length=1, max_length=64)


class JoinResponse(BaseModel):
    room_code: str
    player_name: str
    #: Shown ONCE — validated by the hub WS auth handshake (OQ2 join ticket).
    player_token: str


# ---------------------------------------------------------------------------
# shared helpers (the WS hub imports these — single source of truth)
# ---------------------------------------------------------------------------


def generate_room_code() -> str:
    """Secrets-backed room code (never ``random`` — room codes gate the room)."""
    return "".join(secrets.choice(ROOM_ALPHABET) for _ in range(ROOM_CODE_LENGTH))


def hash_host_token(token: str) -> str:
    """SHA-256 hex digest — the only host credential form that is ever stored."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def campaign_by_room_code(
    conn: aiosqlite.Connection, room_code: str
) -> dict[str, Any] | None:
    """Raw campaigns row by room code (None when unknown). Parsed shape comes
    from :func:`app.db.repositories.get_campaign` once the id is known."""
    return await repos._fetch_one(
        conn, "SELECT * FROM campaigns WHERE room_code = ?", (room_code,)
    )


async def character_rows(
    conn: aiosqlite.Connection, campaign_id: str
) -> list[dict[str, Any]]:
    """Full party rows in snapshot-builder shape — deliberately WITHOUT
    ``player_token`` (auth secret: never rides a snapshot input)."""
    rows = await repos._fetch_all(
        conn,
        "SELECT * FROM characters WHERE campaign_id = ? ORDER BY rowid",
        (campaign_id,),
    )
    return [
        {
            "character_id": r["id"],
            "name": r["name"],
            "player_name": r["player_name"],
            "race": r["race"],
            "char_class": r["char_class"],
            "level": r["level"],
            "hp_current": r["hp_current"],
            "hp_max": r["hp_max"],
            "armor_class": r["armor_class"],
            "pos_x": r["pos_x"],
            "pos_y": r["pos_y"],
            "stats": repos._parse_json(r["stats_json"], {}),
            "token_color": r["token_color"],
            "sprite_id": r["sprite_id"],
            "portrait_id": r["portrait_id"],
            "conditions": repos._parse_json(r["conditions_json"], []),
            "is_alive": bool(r["is_alive"]),
        }
        for r in rows
    ]


async def grid_entity_rows(
    conn: aiosqlite.Connection, location_id: str
) -> list[dict[str, Any]]:
    """Grid entity rows in ``GridEntityPublic`` shape (whitelist columns)."""
    rows = await repos._fetch_all(
        conn,
        "SELECT * FROM grid_entities WHERE location_id = ? ORDER BY rowid",
        (location_id,),
    )
    return [
        {
            "entity_id": r["id"],
            "name": r["name"],
            "kind": r["kind"],
            "x": r["pos_x"],
            "y": r["pos_y"],
            "hp_current": r["hp_current"],
            "hp_max": r["hp_max"],
            "sprite_id": r["sprite_id"],
            "is_hostile": bool(r["is_hostile"]),
            "is_alive": bool(r["is_alive"]),
            "is_hidden": bool(r["is_hidden"]),
        }
        for r in rows
    ]


async def build_room_snapshot(
    conn: aiosqlite.Connection, campaign: Mapping[str, Any]
) -> StateSnapshotMessage:
    """Assemble the player-safe ``state_snapshot`` from live rows.

    ``campaign`` is the PARSED ``get_campaign`` shape (carries ``gm_secret_plot``
    / ``host_token_hash`` — the whitelist builder structurally cannot read
    them). Pre-``WORLD_GEN``: location/grid are null/empty by contract.
    """
    campaign_id = str(campaign["campaign_id"])
    location_id = campaign.get("current_location_id")
    location = await repos.get_location(conn, location_id) if location_id else None
    grid_tiles = list((location or {}).get("grid_tiles") or [])
    interactables = list((location or {}).get("interactables") or [])
    grid_entities = (
        await grid_entity_rows(conn, str(location["location_id"])) if location else []
    )
    return build_state_snapshot(
        campaign=campaign,
        location=location,
        grid_tiles=grid_tiles,
        grid_entities=grid_entities,
        interactables=interactables,
        characters=await character_rows(conn, campaign_id),
        quests=await repos.list_quests(conn, campaign_id),
        world_clocks=await repos.list_world_clocks(conn, campaign_id),
    )


async def parsed_campaign_by_room_code(
    conn: aiosqlite.Connection, room_code: str
) -> dict[str, Any] | None:
    """Parsed campaign row (``get_campaign`` shape) by room code, or None."""
    raw = await campaign_by_room_code(conn, room_code)
    if raw is None:
        return None
    return await repos.get_campaign(conn, str(raw["id"]))


# ---------------------------------------------------------------------------
# endpoints
# ---------------------------------------------------------------------------


def _conn(request: Request) -> aiosqlite.Connection:
    conn = getattr(request.app.state, "campaigns_conn", None)
    if conn is None:  # pragma: no cover — lifespan always runs under TestClient
        raise HTTPException(status_code=503, detail="database not initialized")
    return conn


def _join_store(request: Request):
    store = getattr(request.app.state, "join_tokens", None)
    if store is None:  # pragma: no cover
        raise HTTPException(status_code=503, detail="session store not initialized")
    return store


@router.post("", response_model=CreateCampaignResponse, status_code=201)
async def create_campaign_endpoint(body: CreateCampaignRequest, request: Request) -> CreateCampaignResponse:
    """Host creates a campaign: room code + host token (hash stored, OQ1)."""
    conn = _conn(request)
    host_token = secrets.token_urlsafe(32)
    campaign_id = str(uuid.uuid4())
    for _ in range(ROOM_CODE_ATTEMPTS):
        room_code = generate_room_code()
        try:
            await repos.create_campaign(
                conn,
                id=campaign_id,
                room_code=room_code,
                title=body.title,
                setting_summary="pending",  # worldgen Pass 0A replaces it
                gm_secret_plot=body.gm_secret_plot,
                tone=body.tone,
                host_token_hash=hash_host_token(host_token),
            )
            break
        except Exception as exc:  # pragma: no cover — UNIQUE race on room_code
            if "UNIQUE" not in str(exc).upper():
                raise
    else:  # pragma: no cover — 8 collisions in a row is not a v1 problem
        raise HTTPException(status_code=500, detail="room code generation failed")
    return CreateCampaignResponse(
        campaign_id=campaign_id,
        room_code=room_code,
        host_token=host_token,
        ws_path=f"/ws/{room_code}",
    )


@router.post("/{room_code}/join", response_model=JoinResponse)
async def join_campaign_endpoint(room_code: str, body: JoinRequest, request: Request) -> JoinResponse:
    """Player join: issues the pre-creation player token (OQ2 join ticket)."""
    conn = _conn(request)
    campaign = await parsed_campaign_by_room_code(conn, room_code)
    if campaign is None:
        raise HTTPException(status_code=404, detail="unknown_room")
    token = _join_store(request).issue(room_code, body.player_name)
    return JoinResponse(room_code=room_code, player_name=body.player_name, player_token=token)


@router.get("/{room_code}/bootstrap")
async def bootstrap_campaign_endpoint(room_code: str, request: Request) -> dict[str, Any]:
    """Player-safe initial state (whitelist builder + player filter — R3)."""
    conn = _conn(request)
    campaign = await parsed_campaign_by_room_code(conn, room_code)
    if campaign is None:
        raise HTTPException(status_code=404, detail="unknown_room")
    snap = filter_snapshot_for_player(await build_room_snapshot(conn, campaign))
    return {"protocol_version": PROTOCOL_VERSION, "snapshot": snap.model_dump(mode="json")}
