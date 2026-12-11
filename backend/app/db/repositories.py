"""Typed CRUD + the time-machine receipt (plan §4A, §8, §9; risk R5).

Two responsibilities:

1. **Typed CRUD** over the ``campaigns.db`` tables. Read helpers return
   *public-view* dicts: ``id`` renamed to ``<entity>_id`` (``character_id``,
   ``entity_id``, …), ``*_json`` columns parsed into native structures
   (``stats``, ``conditions``, …), 0/1 columns coerced to ``bool``. Those keys
   are exactly what ``app/ws/snapshot.py``'s whitelist builder consumes, so the
   V4 hub can hand repo rows straight to ``build_state_snapshot``.

2. **Time machine** (plan §8): ``capture_turn_snapshot`` serializes every
   mutable row (``campaigns``, ``characters``, ``locations``, ``grid_entities``,
   ``npcs``, ``quests``, ``world_clocks`` — the plan's exact set) into
   ``turns.pre_turn_snapshot_json`` BEFORE a turn commits;
   ``restore_turn_snapshot`` puts the DB back atomically in ONE transaction and
   deletes the turn's ``memory_embeddings`` rows (R5). Raw column names are
   stored in the receipt (not the public view) so restore is byte-exact.

GM-secret policy: ``campaigns.gm_secret_plot`` and ``npcs.secrets_json`` live
here (server-side). They are NEVER wire-serialized — ``ws/snapshot.py``
whitelists columns on the way out (R3); nothing in this module may splat a row
into a client-bound payload.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Sequence, get_args

import aiosqlite

from app.ws.protocol import GamePhase, QuestStatus, TimeOfDay, Weather

# ---------------------------------------------------------------------------
# errors
# ---------------------------------------------------------------------------


class RepositoryError(Exception):
    """Base for repository-layer failures."""


class NotFoundError(RepositoryError):
    """Referenced row does not exist."""


class TurnNotFoundError(NotFoundError):
    """``turns.id`` not found (restore/delete/list on a missing receipt)."""


# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

#: The plan §8 mutable-row set serialized into ``pre_turn_snapshot_json``.
SNAPSHOT_TABLES: tuple[str, ...] = (
    "campaigns",
    "characters",
    "locations",
    "grid_entities",
    "npcs",
    "quests",
    "world_clocks",
)

#: Restore order: parents before children (FK enforcement is immediate).
#: ``campaigns`` is restored by UPDATE (deleting it would CASCADE-wipe the
#: turns receipts and memory_embeddings mid-restore).
_SNAPSHOT_RESTORE_ORDER: tuple[str, ...] = (
    "campaigns",
    "factions",
    "locations",
    "npcs",
    "characters",
    "grid_entities",
    "quests",
    "world_clocks",
)

#: Child tables captured per campaign (campaigns handled separately, by id).
_SNAPSHOT_CHILD_TABLES: tuple[str, ...] = tuple(t for t in SNAPSHOT_TABLES if t != "campaigns")

#: Frozen wire enums (single source of truth: app/ws/protocol.py).
_QUEST_STATUSES = frozenset(getattr(QuestStatus, "__args__", ()) or ("available", "active", "completed", "failed"))
_TIME_OF_DAY = frozenset(getattr(TimeOfDay, "__args__", ()) or ())
_WEATHER = frozenset(getattr(Weather, "__args__", ()) or ())
_GAME_PHASES = frozenset(getattr(GamePhase, "__args__", ()) or ())

_CAMPAIGN_UPDATABLE = {
    "world_day", "time_of_day", "weather", "current_phase", "current_turn",
    "current_location_id", "gm_secret_plot", "pending_director_note", "title",
    "setting_summary", "tone", "lore_pack_id", "narrate_player_actions",
    "host_token_hash", "oracle_seeds_json",
}


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row_dict(row: aiosqlite.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def _parse_json(text: Any, default: Any) -> Any:
    """Parse a stored JSON column defensively (schema defaults keep it clean)."""
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return default


async def _fetch_one(conn: aiosqlite.Connection, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
    cur = await conn.execute(sql, tuple(params))
    row = await cur.fetchone()
    return _row_dict(row) if row is not None else None


async def _fetch_all(conn: aiosqlite.Connection, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
    cur = await conn.execute(sql, tuple(params))
    return [_row_dict(row) for row in await cur.fetchall()]


async def _table_columns(conn: aiosqlite.Connection, table: str) -> list[str]:
    """Real column names for ``table`` (PRAGMA-derived; safe for SQL assembly)."""
    rows = await _fetch_all(conn, f"PRAGMA table_info({table})")
    return [r["name"] for r in rows]


async def _update_columns(
    conn: aiosqlite.Connection, table: str, row_id: Any, updates: dict[str, Any], *, where: str = "id"
) -> int:
    """UPDATE non-None ``updates`` on one row; raise ``NotFoundError`` if absent."""
    if not updates:
        return 0
    cols = await _table_columns(conn, table)
    safe = {k: v for k, v in updates.items() if k in cols and v is not None}
    if not safe:
        return 0
    set_clause = ", ".join(f"{col} = ?" for col in safe)
    cur = await conn.execute(
        f"UPDATE {table} SET {set_clause} WHERE {where} = ?",
        [*safe.values(), row_id],
    )
    if cur.rowcount == 0:
        raise NotFoundError(f"{table} row {row_id!r} not found")
    return cur.rowcount


# ---------------------------------------------------------------------------
# campaigns
# ---------------------------------------------------------------------------


async def create_campaign(
    conn: aiosqlite.Connection,
    *,
    id: str,
    room_code: str,
    title: str,
    setting_summary: str,
    gm_secret_plot: str = "",
    tone: str = "heroic_fantasy",
    lore_pack_id: str | None = None,
    oracle_seeds: dict[str, Any] | None = None,
    world_day: int = 1,
    time_of_day: str = "morning",
    weather: str = "clear",
    current_phase: str = "LOBBY",
    current_turn: int = 0,
    current_location_id: str | None = None,
    narrate_player_actions: int = 1,
    host_token_hash: str | None = None,
) -> None:
    now = _utcnow()
    await conn.execute(
        """INSERT INTO campaigns (
               id, room_code, title, setting_summary, gm_secret_plot, tone, lore_pack_id,
               oracle_seeds_json, world_day, time_of_day, weather, pending_director_note,
               current_phase, current_turn, current_location_id, narrate_player_actions,
               host_token_hash, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?)""",
        (
            id, room_code, title, setting_summary, gm_secret_plot, tone, lore_pack_id,
            json.dumps(oracle_seeds or {}), world_day, time_of_day, weather,
            current_phase, current_turn, current_location_id, narrate_player_actions,
            host_token_hash, now, now,
        ),
    )


async def get_campaign(conn: aiosqlite.Connection, campaign_id: str) -> dict[str, Any] | None:
    row = await _fetch_one(conn, "SELECT * FROM campaigns WHERE id = ?", (campaign_id,))
    if row is None:
        return None
    return {
        "campaign_id": row["id"],
        "room_code": row["room_code"],
        "title": row["title"],
        "setting_summary": row["setting_summary"],
        # SERVER-ONLY (R3): never splat into a WS payload — ws/snapshot.py whitelists.
        "gm_secret_plot": row["gm_secret_plot"],
        "tone": row["tone"],
        "lore_pack_id": row["lore_pack_id"],
        "oracle_seeds": _parse_json(row["oracle_seeds_json"], {}),
        "world_day": row["world_day"],
        "time_of_day": row["time_of_day"],
        "weather": row["weather"],
        "pending_director_note": row["pending_director_note"],
        "phase": row["current_phase"],
        "turn_number": row["current_turn"],
        "current_location_id": row["current_location_id"],
        "narrate_player_actions": bool(row["narrate_player_actions"]),
        "host_token_hash": row["host_token_hash"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


async def update_campaign(conn: aiosqlite.Connection, campaign_id: str, **fields: Any) -> None:
    """Update whitelisted campaign columns (friendly aliases: ``phase``, ``turn_number``)."""
    aliases = {"phase": "current_phase", "turn_number": "current_turn"}
    updates: dict[str, Any] = {}
    for key, value in fields.items():
        col = aliases.get(key, key)
        if col not in _CAMPAIGN_UPDATABLE:
            raise ValueError(f"update_campaign: unsupported field {key!r}")
        updates[col] = value
    if "time_of_day" in updates and updates["time_of_day"] is not None and _TIME_OF_DAY:
        if updates["time_of_day"] not in _TIME_OF_DAY:
            raise ValueError(f"invalid time_of_day {updates['time_of_day']!r}")
    if "weather" in updates and updates["weather"] is not None and _WEATHER:
        if updates["weather"] not in _WEATHER:
            raise ValueError(f"invalid weather {updates['weather']!r}")
    if "current_phase" in updates and updates["current_phase"] is not None and _GAME_PHASES:
        if updates["current_phase"] not in _GAME_PHASES:
            raise ValueError(f"invalid current_phase {updates['current_phase']!r}")
    if "oracle_seeds" in fields:  # friendly alias for the JSON column
        updates.pop("oracle_seeds", None)
        updates["oracle_seeds_json"] = json.dumps(fields["oracle_seeds"] or {})
        fields.pop("oracle_seeds", None)
    updates["updated_at"] = _utcnow()
    await _update_columns(conn, "campaigns", campaign_id, updates)


# ---------------------------------------------------------------------------
# characters
# ---------------------------------------------------------------------------


async def create_character(
    conn: aiosqlite.Connection,
    *,
    character_id: str,
    campaign_id: str,
    player_token: str,
    player_name: str,
    name: str,
    race: str,
    char_class: str,
    hp_max: int,
    hp_current: int | None = None,
    level: int = 1,
    armor_class: int = 12,
    pos_x: int = 1,
    pos_y: int = 1,
    move_range: int = 4,
    stats: dict[str, Any] | None = None,
    abilities: dict[str, Any] | None = None,
    inventory: list[dict[str, Any]] | None = None,
    conditions: list[str] | None = None,
    backstory_facts: list[str] | None = None,
    voice_id: str = "default",
    sprite_id: str = "hero_knight",
    portrait_id: str = "portrait_fighter",
    token_color: str = "#3b82f6",
    is_alive: int = 1,
) -> None:
    await conn.execute(
        """INSERT INTO characters (
               id, campaign_id, player_token, player_name, name, race, char_class, level,
               hp_current, hp_max, armor_class, pos_x, pos_y, move_range, stats_json,
               abilities_json, inventory_json, conditions_json, backstory_facts_json,
               voice_id, sprite_id, portrait_id, token_color, is_alive)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            character_id, campaign_id, player_token, player_name, name, race, char_class, level,
            hp_max if hp_current is None else hp_current, hp_max, armor_class, pos_x, pos_y,
            move_range, json.dumps(stats or {}), json.dumps(abilities or {}),
            json.dumps(inventory or []), json.dumps(conditions or []),
            json.dumps(backstory_facts or []), voice_id, sprite_id, portrait_id, token_color,
            is_alive,
        ),
    )


async def get_character(conn: aiosqlite.Connection, character_id: str) -> dict[str, Any] | None:
    row = await _fetch_one(conn, "SELECT * FROM characters WHERE id = ?", (character_id,))
    if row is None:
        return None
    return {
        "character_id": row["id"],
        "campaign_id": row["campaign_id"],
        "player_token": row["player_token"],
        "player_name": row["player_name"],
        "name": row["name"],
        "race": row["race"],
        "char_class": row["char_class"],
        "level": row["level"],
        "hp_current": row["hp_current"],
        "hp_max": row["hp_max"],
        "armor_class": row["armor_class"],
        "pos_x": row["pos_x"],
        "pos_y": row["pos_y"],
        "move_range": row["move_range"],
        "stats": _parse_json(row["stats_json"], {}),
        "abilities": _parse_json(row["abilities_json"], {}),
        "inventory": _parse_json(row["inventory_json"], []),
        "conditions": _parse_json(row["conditions_json"], []),
        "backstory_facts": _parse_json(row["backstory_facts_json"], []),
        "voice_id": row["voice_id"],
        "sprite_id": row["sprite_id"],
        "portrait_id": row["portrait_id"],
        "token_color": row["token_color"],
        "is_alive": bool(row["is_alive"]),
    }


async def list_characters(conn: aiosqlite.Connection, campaign_id: str) -> list[dict[str, Any]]:
    rows = await _fetch_all(
        conn, "SELECT * FROM characters WHERE campaign_id = ? ORDER BY rowid", (campaign_id,)
    )
    return [
        {
            "character_id": r["id"],
            "campaign_id": r["campaign_id"],
            "name": r["name"],
            "hp_current": r["hp_current"],
            "hp_max": r["hp_max"],
            "pos_x": r["pos_x"],
            "pos_y": r["pos_y"],
            "is_alive": bool(r["is_alive"]),
        }
        for r in rows
    ]


async def update_character_hp(conn: aiosqlite.Connection, character_id: str, hp_current: int) -> None:
    """Set HP, defensively clamped to ``0..hp_max``; ``is_alive`` follows HP (plan §9)."""
    row = await _fetch_one(conn, "SELECT hp_max FROM characters WHERE id = ?", (character_id,))
    if row is None:
        raise NotFoundError(f"character {character_id!r} not found")
    clamped = max(0, min(int(row["hp_max"]), int(hp_current)))
    await _update_columns(
        conn, "characters", character_id,
        {"hp_current": clamped, "is_alive": 1 if clamped > 0 else 0},
    )


async def update_character_position(conn: aiosqlite.Connection, character_id: str, x: int, y: int) -> None:
    await _update_columns(conn, "characters", character_id, {"pos_x": int(x), "pos_y": int(y)})


async def add_inventory_item(
    conn: aiosqlite.Connection, character_id: str, name: str, *, qty: int = 1, tags: Sequence[str] = ()
) -> None:
    """Add (or merge into) an inventory item: ``{"name", "qty", "tags"}`` (ItemSpec shape)."""
    row = await _fetch_one(conn, "SELECT inventory_json FROM characters WHERE id = ?", (character_id,))
    if row is None:
        raise NotFoundError(f"character {character_id!r} not found")
    inventory: list[dict[str, Any]] = _parse_json(row["inventory_json"], [])
    for item in inventory:
        if item.get("name") == name:
            item["qty"] = int(item.get("qty", 0)) + int(qty)
            break
    else:
        inventory.append({"name": name, "qty": int(qty), "tags": list(tags)})
    await _update_columns(conn, "characters", character_id, {"inventory_json": json.dumps(inventory)})


async def remove_inventory_item(
    conn: aiosqlite.Connection, character_id: str, name: str, qty: int = 1
) -> bool:
    """Remove ``qty`` of ``name``; ``False`` when not owned / insufficient (ownership check)."""
    row = await _fetch_one(conn, "SELECT inventory_json FROM characters WHERE id = ?", (character_id,))
    if row is None:
        raise NotFoundError(f"character {character_id!r} not found")
    inventory: list[dict[str, Any]] = _parse_json(row["inventory_json"], [])
    for item in inventory:
        if item.get("name") == name:
            have = int(item.get("qty", 0))
            if have < qty:
                return False
            item["qty"] = have - qty
            if item["qty"] <= 0:
                inventory.remove(item)
            await _update_columns(conn, "characters", character_id, {"inventory_json": json.dumps(inventory)})
            return True
    return False


# ---------------------------------------------------------------------------
# locations
# ---------------------------------------------------------------------------


async def create_location(
    conn: aiosqlite.Connection,
    *,
    location_id: str,
    campaign_id: str,
    name: str,
    region: str,
    description: str,
    biome: str = "dungeon",
    mood: str = "calm",
    backdrop_id: str = "dungeon_corridor_tense",
    connected_location_ids: Sequence[str] = (),
    grid_width: int = 10,
    grid_height: int = 10,
    grid_tiles: Sequence[dict[str, Any]] | None = None,
    interactables: Sequence[dict[str, Any]] | None = None,
    state_flags: dict[str, Any] | None = None,
    discovered: int = 0,
) -> None:
    await conn.execute(
        """INSERT INTO locations (
               id, campaign_id, name, region, biome, mood, backdrop_id, description,
               connected_location_ids_json, grid_width, grid_height, grid_tiles_json,
               interactables_json, state_flags_json, discovered)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            location_id, campaign_id, name, region, biome, mood, backdrop_id, description,
            json.dumps(list(connected_location_ids)), grid_width, grid_height,
            json.dumps(list(grid_tiles or [])), json.dumps(list(interactables or [])),
            json.dumps(state_flags or {}), discovered,
        ),
    )


async def get_location(conn: aiosqlite.Connection, location_id: str) -> dict[str, Any] | None:
    row = await _fetch_one(conn, "SELECT * FROM locations WHERE id = ?", (location_id,))
    if row is None:
        return None
    return {
        "location_id": row["id"],
        "campaign_id": row["campaign_id"],
        "name": row["name"],
        "region": row["region"],
        "biome": row["biome"],
        "mood": row["mood"],
        "backdrop_id": row["backdrop_id"],
        "description": row["description"],
        "connected_location_ids": _parse_json(row["connected_location_ids_json"], []),
        "grid_width": row["grid_width"],
        "grid_height": row["grid_height"],
        "grid_tiles": _parse_json(row["grid_tiles_json"], []),
        "interactables": _parse_json(row["interactables_json"], []),
        "state_flags": _parse_json(row["state_flags_json"], {}),
        "discovered": bool(row["discovered"]),
    }


async def update_location(conn: aiosqlite.Connection, location_id: str, **fields: Any) -> None:
    """Update location columns (JSON fields accepted as native structures)."""
    json_cols = {
        "connected_location_ids": "connected_location_ids_json",
        "grid_tiles": "grid_tiles_json",
        "interactables": "interactables_json",
        "state_flags": "state_flags_json",
    }
    updates: dict[str, Any] = {}
    for key, value in fields.items():
        if value is None:
            continue
        if key in json_cols:
            updates[json_cols[key]] = json.dumps(value)
        elif key in {"name", "region", "biome", "mood", "backdrop_id", "description",
                     "grid_width", "grid_height", "discovered"}:
            updates[key] = value
        else:
            raise ValueError(f"update_location: unsupported field {key!r}")
    if updates:
        await _update_columns(conn, "locations", location_id, updates)


# ---------------------------------------------------------------------------
# grid entities
# ---------------------------------------------------------------------------


async def create_grid_entity(
    conn: aiosqlite.Connection,
    *,
    entity_id: str,
    campaign_id: str,
    location_id: str,
    kind: str,
    name: str,
    pos_x: int,
    pos_y: int,
    hp_current: int,
    hp_max: int,
    srd_slug: str | None = None,
    npc_id: str | None = None,
    sprite_id: str = "monster_goblin",
    armor_class: int = 12,
    is_hostile: int = 1,
    is_hidden: int = 0,
    is_alive: int = 1,
    conditions: Sequence[str] = (),
) -> None:
    await conn.execute(
        """INSERT INTO grid_entities (
               id, campaign_id, location_id, kind, srd_slug, npc_id, name, sprite_id,
               pos_x, pos_y, hp_current, hp_max, armor_class, is_hostile, is_hidden,
               is_alive, conditions_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            entity_id, campaign_id, location_id, kind, srd_slug, npc_id, name, sprite_id,
            pos_x, pos_y, hp_current, hp_max, armor_class, is_hostile, is_hidden,
            is_alive, json.dumps(list(conditions)),
        ),
    )


async def get_grid_entity(conn: aiosqlite.Connection, entity_id: str) -> dict[str, Any] | None:
    row = await _fetch_one(conn, "SELECT * FROM grid_entities WHERE id = ?", (entity_id,))
    if row is None:
        return None
    return {
        "entity_id": row["id"],
        "campaign_id": row["campaign_id"],
        "location_id": row["location_id"],
        "kind": row["kind"],
        "srd_slug": row["srd_slug"],
        "npc_id": row["npc_id"],
        "name": row["name"],
        "sprite_id": row["sprite_id"],
        "x": row["pos_x"],
        "y": row["pos_y"],
        "pos_x": row["pos_x"],
        "pos_y": row["pos_y"],
        "hp_current": row["hp_current"],
        "hp_max": row["hp_max"],
        "armor_class": row["armor_class"],
        "is_hostile": bool(row["is_hostile"]),
        "is_hidden": bool(row["is_hidden"]),
        "is_alive": bool(row["is_alive"]),
        "conditions": _parse_json(row["conditions_json"], []),
    }


async def list_grid_entities(conn: aiosqlite.Connection, location_id: str) -> list[dict[str, Any]]:
    rows = await _fetch_all(
        conn, "SELECT * FROM grid_entities WHERE location_id = ? ORDER BY rowid", (location_id,)
    )
    return [
        {
            "entity_id": r["id"],
            "kind": r["kind"],
            "name": r["name"],
            "x": r["pos_x"],
            "y": r["pos_y"],
            "hp_current": r["hp_current"],
            "hp_max": r["hp_max"],
            "is_alive": bool(r["is_alive"]),
            "is_hidden": bool(r["is_hidden"]),
        }
        for r in rows
    ]


async def update_grid_entity_hp(conn: aiosqlite.Connection, entity_id: str, hp_current: int) -> None:
    """Set entity HP, defensively clamped ``0..hp_max``; death at 0 drops grid collision (§9)."""
    row = await _fetch_one(conn, "SELECT hp_max FROM grid_entities WHERE id = ?", (entity_id,))
    if row is None:
        raise NotFoundError(f"grid entity {entity_id!r} not found")
    clamped = max(0, min(int(row["hp_max"]), int(hp_current)))
    await _update_columns(
        conn, "grid_entities", entity_id,
        {"hp_current": clamped, "is_alive": 1 if clamped > 0 else 0},
    )


async def update_grid_entity_position(conn: aiosqlite.Connection, entity_id: str, x: int, y: int) -> None:
    await _update_columns(conn, "grid_entities", entity_id, {"pos_x": int(x), "pos_y": int(y)})


# ---------------------------------------------------------------------------
# npcs
# ---------------------------------------------------------------------------


async def create_npc(
    conn: aiosqlite.Connection,
    *,
    npc_id: str,
    campaign_id: str,
    name: str,
    role: str,
    personality: str,
    voice_id: str = "default",
    disposition: int = 0,
    player_dispositions: dict[str, int] | None = None,
    is_alive: int = 1,
    faction_id: str | None = None,
    location_id: str | None = None,
    secrets: Sequence[str] = (),
    known_facts: Sequence[str] = (),
    portrait_id: str = "portrait_merchant",
) -> None:
    await conn.execute(
        """INSERT INTO npcs (
               id, campaign_id, name, role, faction_id, location_id, disposition,
               player_dispositions_json, is_alive, personality, secrets_json,
               known_facts_json, voice_id, portrait_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            npc_id, campaign_id, name, role, faction_id, location_id, disposition,
            json.dumps(player_dispositions or {}), is_alive, personality,
            json.dumps(list(secrets)), json.dumps(list(known_facts)), voice_id, portrait_id,
        ),
    )


async def get_npc(conn: aiosqlite.Connection, npc_id: str) -> dict[str, Any] | None:
    row = await _fetch_one(conn, "SELECT * FROM npcs WHERE id = ?", (npc_id,))
    if row is None:
        return None
    return {
        "npc_id": row["id"],
        "campaign_id": row["campaign_id"],
        "name": row["name"],
        "role": row["role"],
        "faction_id": row["faction_id"],
        "location_id": row["location_id"],
        "disposition": row["disposition"],
        "player_dispositions": _parse_json(row["player_dispositions_json"], {}),
        "is_alive": bool(row["is_alive"]),
        "personality": row["personality"],
        # GM-facing, server-only (R3 family): never wire-serialized.
        "secrets": _parse_json(row["secrets_json"], []),
        "known_facts": _parse_json(row["known_facts_json"], []),
        "voice_id": row["voice_id"],
        "portrait_id": row["portrait_id"],
    }


async def list_npcs(conn: aiosqlite.Connection, campaign_id: str) -> list[dict[str, Any]]:
    rows = await _fetch_all(conn, "SELECT * FROM npcs WHERE campaign_id = ? ORDER BY rowid", (campaign_id,))
    return [
        {
            "npc_id": r["id"],
            "name": r["name"],
            "role": r["role"],
            "disposition": r["disposition"],
            "player_dispositions": _parse_json(r["player_dispositions_json"], {}),
            "is_alive": bool(r["is_alive"]),
            "location_id": r["location_id"],
        }
        for r in rows
    ]


def _clamp_disposition(value: int) -> int:
    return max(-100, min(100, int(value)))


async def update_npc_disposition(
    conn: aiosqlite.Connection,
    npc_id: str,
    *,
    disposition: int | None = None,
    player_dispositions: dict[str, int] | None = None,
    add_known_fact: str | None = None,
) -> None:
    """Persist disposition changes computed by ``engine/rules.apply_npc_disposition``.

    ``player_dispositions`` REPLACES the map (rules merges + clamps -100..+100);
    ``add_known_fact`` appends to ``known_facts_json`` when not already present.
    """
    updates: dict[str, Any] = {}
    if disposition is not None:
        updates["disposition"] = _clamp_disposition(disposition)
    if player_dispositions is not None:
        updates["player_dispositions_json"] = json.dumps(
            {str(k): _clamp_disposition(v) for k, v in player_dispositions.items()}
        )
    if add_known_fact is not None:
        row = await _fetch_one(conn, "SELECT known_facts_json FROM npcs WHERE id = ?", (npc_id,))
        if row is None:
            raise NotFoundError(f"npc {npc_id!r} not found")
        facts: list[str] = _parse_json(row["known_facts_json"], [])
        if add_known_fact not in facts:
            facts.append(add_known_fact)
        updates["known_facts_json"] = json.dumps(facts)
    if updates:
        await _update_columns(conn, "npcs", npc_id, updates)


# ---------------------------------------------------------------------------
# factions (not part of the §8 snapshot set — see Notes; kept for CRUD completeness)
# ---------------------------------------------------------------------------


async def create_faction(
    conn: aiosqlite.Connection,
    *,
    faction_id: str,
    campaign_id: str,
    name: str,
    goal: str,
    reputation: int = 0,
    notes: str = "",
) -> None:
    await conn.execute(
        "INSERT INTO factions (id, campaign_id, name, goal, reputation, notes) VALUES (?, ?, ?, ?, ?, ?)",
        (faction_id, campaign_id, name, goal, reputation, notes),
    )


async def list_factions(conn: aiosqlite.Connection, campaign_id: str) -> list[dict[str, Any]]:
    rows = await _fetch_all(
        conn, "SELECT * FROM factions WHERE campaign_id = ? ORDER BY rowid", (campaign_id,)
    )
    return [
        {"faction_id": r["id"], "name": r["name"], "goal": r["goal"],
         "reputation": r["reputation"], "notes": r["notes"]}
        for r in rows
    ]


# ---------------------------------------------------------------------------
# quests
# ---------------------------------------------------------------------------


async def create_quest(
    conn: aiosqlite.Connection,
    *,
    quest_id: str,
    campaign_id: str,
    title: str,
    current_stage_id: str,
    stages: Sequence[dict[str, Any]],
    quest_type: str = "side",
    status: str = "available",
    rewards: dict[str, Any] | None = None,
) -> None:
    if quest_type not in ("main", "side"):
        raise ValueError(f"quest_type must be 'main' or 'side', got {quest_type!r}")
    if status not in _QUEST_STATUSES:
        raise ValueError(f"invalid quest status {status!r}")
    await conn.execute(
        """INSERT INTO quests (id, campaign_id, title, quest_type, status,
                               current_stage_id, stages_json, rewards_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (quest_id, campaign_id, title, quest_type, status, current_stage_id,
         json.dumps(list(stages)), json.dumps(rewards or {})),
    )


async def get_quest(conn: aiosqlite.Connection, quest_id: str) -> dict[str, Any] | None:
    row = await _fetch_one(conn, "SELECT * FROM quests WHERE id = ?", (quest_id,))
    if row is None:
        return None
    return {
        "quest_id": row["id"],
        "campaign_id": row["campaign_id"],
        "title": row["title"],
        "quest_type": row["quest_type"],
        "status": row["status"],
        "current_stage_id": row["current_stage_id"],
        "stages": _parse_json(row["stages_json"], []),
        "rewards": _parse_json(row["rewards_json"], {}),
    }


async def list_quests(conn: aiosqlite.Connection, campaign_id: str) -> list[dict[str, Any]]:
    rows = await _fetch_all(conn, "SELECT * FROM quests WHERE campaign_id = ? ORDER BY rowid", (campaign_id,))
    return [
        {"quest_id": r["id"], "title": r["title"], "quest_type": r["quest_type"],
         "status": r["status"], "current_stage_id": r["current_stage_id"]}
        for r in rows
    ]


async def update_quest(
    conn: aiosqlite.Connection, quest_id: str, *, current_stage_id: str | None = None, status: str | None = None
) -> None:
    if status is not None and status not in _QUEST_STATUSES:
        raise ValueError(
            f"invalid quest status {status!r}; expected one of {sorted(_QUEST_STATUSES)}"
        )
    updates = {k: v for k, v in {"current_stage_id": current_stage_id, "status": status}.items() if v is not None}
    if updates:
        await _update_columns(conn, "quests", quest_id, updates)


# ---------------------------------------------------------------------------
# world clocks
# ---------------------------------------------------------------------------


async def create_world_clock(
    conn: aiosqlite.Connection,
    *,
    clock_id: str,
    campaign_id: str,
    name: str,
    trigger_description: str,
    segments_total: int = 6,
    segments_filled: int = 0,
    is_triggered: int = 0,
    faction_id: str | None = None,
) -> None:
    if segments_total < 1:
        raise ValueError(f"segments_total must be >= 1, got {segments_total}")
    await conn.execute(
        """INSERT INTO world_clocks (id, campaign_id, name, faction_id, segments_filled,
                                     segments_total, trigger_description, is_triggered)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (clock_id, campaign_id, name, faction_id,
         max(0, min(segments_total, segments_filled)), segments_total, trigger_description, is_triggered),
    )


async def get_world_clock(conn: aiosqlite.Connection, clock_id: str) -> dict[str, Any] | None:
    row = await _fetch_one(conn, "SELECT * FROM world_clocks WHERE id = ?", (clock_id,))
    if row is None:
        return None
    return {
        "clock_id": row["id"],
        "campaign_id": row["campaign_id"],
        "name": row["name"],
        "faction_id": row["faction_id"],
        "segments_filled": row["segments_filled"],
        "segments_total": row["segments_total"],
        # GM-facing: Pass 2 injection only (plan §9) — never on the wire.
        "trigger_description": row["trigger_description"],
        "is_triggered": bool(row["is_triggered"]),
    }


async def list_world_clocks(conn: aiosqlite.Connection, campaign_id: str) -> list[dict[str, Any]]:
    rows = await _fetch_all(
        conn, "SELECT * FROM world_clocks WHERE campaign_id = ? ORDER BY rowid", (campaign_id,)
    )
    return [
        {"clock_id": r["id"], "name": r["name"], "segments_filled": r["segments_filled"],
         "segments_total": r["segments_total"], "is_triggered": bool(r["is_triggered"]),
         "trigger_description": r["trigger_description"], "faction_id": r["faction_id"]}
        for r in rows
    ]


async def update_world_clock(
    conn: aiosqlite.Connection,
    clock_id: str,
    *,
    segments_filled: int | None = None,
    is_triggered: int | None = None,
) -> None:
    """Tick a clock; ``segments_filled`` is clamped ``0..segments_total``.

    When ``segments_filled`` is given without an explicit ``is_triggered``,
    triggered state follows fill (``filled >= total``) — a rewind that lowers
    fill un-triggers the clock, which is what regenerate wants.
    """
    row = await _fetch_one(conn, "SELECT segments_total, is_triggered FROM world_clocks WHERE id = ?", (clock_id,))
    if row is None:
        raise NotFoundError(f"world clock {clock_id!r} not found")
    updates: dict[str, Any] = {}
    if segments_filled is not None:
        clamped = max(0, min(int(row["segments_total"]), int(segments_filled)))
        updates["segments_filled"] = clamped
        if is_triggered is None:
            updates["is_triggered"] = 1 if clamped >= int(row["segments_total"]) else 0
    if is_triggered is not None:
        updates["is_triggered"] = int(bool(is_triggered))
    if updates:
        await _update_columns(conn, "world_clocks", clock_id, updates)


# ---------------------------------------------------------------------------
# turns — the time-machine receipt (plan §8, R5)
# ---------------------------------------------------------------------------


async def _capture_tables(conn: aiosqlite.Connection, campaign_id: str) -> dict[str, list[dict[str, Any]]]:
    """RAW rows (column names as stored; JSON stays text) for byte-exact restore."""
    tables: dict[str, list[dict[str, Any]]] = {}
    tables["campaigns"] = await _fetch_all(conn, "SELECT * FROM campaigns WHERE id = ?", (campaign_id,))
    for table in _SNAPSHOT_CHILD_TABLES:
        tables[table] = await _fetch_all(
            conn, f"SELECT * FROM {table} WHERE campaign_id = ? ORDER BY rowid", (campaign_id,)
        )
    return tables


async def capture_turn_snapshot(
    conn: aiosqlite.Connection,
    *,
    campaign_id: str,
    turn_number: int,
    location_id: str | None = None,
    player_actions: Sequence[dict[str, Any]] | None = None,
    dice_rolls: Sequence[dict[str, Any]] | None = None,
    mutations: Sequence[dict[str, Any]] | None = None,
    gm_narration: str = "",
) -> int:
    """Serialize all mutable rows into ``turns.pre_turn_snapshot_json`` (BEFORE the
    turn commits — plan §8 ADJUDICATING) and insert the turn record. Returns the
    new ``turns.id`` (the receipt handle for rewind/regenerate)."""
    now = _utcnow()
    await conn.execute("BEGIN IMMEDIATE")
    try:
        tables = await _capture_tables(conn, campaign_id)
        snapshot = {
            "version": 1,
            "campaign_id": campaign_id,
            "turn_number": turn_number,
            "captured_at": now,
            "tables": tables,
        }
        cur = await conn.execute(
            """INSERT INTO turns (campaign_id, turn_number, location_id, pre_turn_snapshot_json,
                                  player_actions_json, dice_rolls_json, mutations_json,
                                  gm_narration, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (campaign_id, turn_number, location_id, json.dumps(snapshot),
             json.dumps(list(player_actions or [])), json.dumps(list(dice_rolls or [])),
             json.dumps(list(mutations or [])), gm_narration, now),
        )
        turn_id = cur.lastrowid
    except Exception:
        await conn.execute("ROLLBACK")
        raise
    await conn.execute("COMMIT")
    assert turn_id is not None
    return int(turn_id)


async def _restore_campaign_row(conn: aiosqlite.Connection, row: dict[str, Any]) -> None:
    columns = await _table_columns(conn, "campaigns")
    cols = [c for c in row if c in columns and c != "id"]
    set_clause = ", ".join(f"{col} = ?" for col in cols)
    await conn.execute(
        f"UPDATE campaigns SET {set_clause} WHERE id = ?",
        [*(row[c] for c in cols), row["id"]],
    )


async def _restore_table(conn: aiosqlite.Connection, campaign_id: str, table: str, rows: Sequence[dict[str, Any]]) -> int:
    """Delete the campaign's current rows in ``table`` and re-insert snapshot rows.

    Column names are filtered against ``PRAGMA table_info`` (receipt JSON is data,
    never trusted as SQL identifiers). Module-level so tests can fault-inject it.
    """
    if table not in SNAPSHOT_TABLES or table == "campaigns":
        raise ValueError(f"_restore_table: unsupported table {table!r}")
    columns = set(await _table_columns(conn, table))
    await conn.execute(f"DELETE FROM {table} WHERE campaign_id = ?", (campaign_id,))
    inserted = 0
    for row in rows:
        cols = [c for c in row if c in columns]
        if not cols:
            continue
        placeholders = ",".join("?" for _ in cols)
        await conn.execute(
            f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})",
            [row[c] for c in cols],
        )
        inserted += 1
    return inserted


async def restore_turn_snapshot(conn: aiosqlite.Connection, *, turn_id: int) -> dict[str, Any]:
    """Atomically restore the pre-turn state stored in a turn receipt (R5).

    ONE ``BEGIN IMMEDIATE`` transaction: delete the turn's ``memory_embeddings``
    rows, UPDATE the campaigns row in place (deleting it would CASCADE-wipe the
    receipts), then delete+re-insert every child table parent-first. Any failure
    rolls the WHOLE restore back — the DB stays exactly as it was. The turn
    receipt itself is kept (the state machine decides whether to delete it via
    ``delete_turn``).
    """
    await conn.execute("BEGIN IMMEDIATE")
    try:
        receipt = await _fetch_one(
            conn,
            "SELECT campaign_id, turn_number, pre_turn_snapshot_json FROM turns WHERE id = ?",
            (turn_id,),
        )
        if receipt is None:
            raise TurnNotFoundError(f"turn {turn_id} not found")
        campaign_id: str = receipt["campaign_id"]
        turn_number: int = receipt["turn_number"]
        snapshot = json.loads(receipt["pre_turn_snapshot_json"])
        tables: dict[str, list[dict[str, Any]]] = snapshot.get("tables", {})

        # (1) plan §8: a rewound turn's memories must not survive the rewind.
        await conn.execute(
            "DELETE FROM memory_embeddings WHERE campaign_id = ? AND turn_number = ?",
            (campaign_id, turn_number),
        )

        restored: dict[str, int] = {}
        skipped: list[str] = []

        # (2) campaigns: UPDATE in place — never delete (CASCADE would wipe turns).
        campaign_rows = tables.get("campaigns") or []
        if campaign_rows:
            await _restore_campaign_row(conn, campaign_rows[0])
            restored["campaigns"] = 1

        # (3) child tables, parents before children (immediate FK checks).
        for table in _SNAPSHOT_RESTORE_ORDER:
            if table == "campaigns" or table not in tables:
                continue
            restored[table] = await _restore_table(conn, campaign_id, table, tables[table])

        # (4) anything in the receipt outside the schema is reported, not applied.
        for name in tables:
            if name not in SNAPSHOT_TABLES:
                skipped.append(name)

        result = {
            "turn_id": turn_id,
            "campaign_id": campaign_id,
            "turn_number": turn_number,
            "restored": restored,
            "skipped_tables": sorted(skipped),
        }
    except Exception:
        await conn.execute("ROLLBACK")
        raise
    await conn.execute("COMMIT")
    return result


def _turn_public(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "turn_id": row["id"],
        "campaign_id": row["campaign_id"],
        "turn_number": row["turn_number"],
        "location_id": row["location_id"],
        "pre_turn_snapshot_json": row["pre_turn_snapshot_json"],
        "pre_turn_snapshot": _parse_json(row["pre_turn_snapshot_json"], {}),
        "player_actions_json": row["player_actions_json"],
        "player_actions": _parse_json(row["player_actions_json"], []),
        "dice_rolls_json": row["dice_rolls_json"],
        "dice_rolls": _parse_json(row["dice_rolls_json"], []),
        "mutations_json": row["mutations_json"],
        "mutations": _parse_json(row["mutations_json"], []),
        "gm_narration": row["gm_narration"],
        "created_at": row["created_at"],
    }


async def get_turn(conn: aiosqlite.Connection, turn_id: int) -> dict[str, Any] | None:
    row = await _fetch_one(conn, "SELECT * FROM turns WHERE id = ?", (turn_id,))
    return _turn_public(row) if row is not None else None


async def get_last_turn(conn: aiosqlite.Connection, campaign_id: str) -> dict[str, Any] | None:
    row = await _fetch_one(
        conn,
        "SELECT * FROM turns WHERE campaign_id = ? ORDER BY turn_number DESC, id DESC LIMIT 1",
        (campaign_id,),
    )
    return _turn_public(row) if row is not None else None


async def list_turns(conn: aiosqlite.Connection, campaign_id: str, *, limit: int = 10) -> list[dict[str, Any]]:
    """Chronological turns (the Pass 2 rolling-window input, plan §9 Tier 3)."""
    rows = await _fetch_all(
        conn,
        "SELECT * FROM turns WHERE campaign_id = ? ORDER BY turn_number ASC, id ASC LIMIT ?",
        (campaign_id, int(limit)),
    )
    return [_turn_public(r) for r in rows]


async def update_turn_record(
    conn: aiosqlite.Connection,
    turn_id: int,
    *,
    player_actions: Sequence[dict[str, Any]] | None = None,
    dice_rolls: Sequence[dict[str, Any]] | None = None,
    mutations: Sequence[dict[str, Any]] | None = None,
    gm_narration: str | None = None,
) -> None:
    """Fill in the turn record as the turn progresses (actions → rolls → mutations → narration)."""
    updates: dict[str, Any] = {}
    if player_actions is not None:
        updates["player_actions_json"] = json.dumps(list(player_actions))
    if dice_rolls is not None:
        updates["dice_rolls_json"] = json.dumps(list(dice_rolls))
    if mutations is not None:
        updates["mutations_json"] = json.dumps(list(mutations))
    if gm_narration is not None:
        updates["gm_narration"] = gm_narration
    if updates:
        await _update_columns(conn, "turns", turn_id, updates)


async def delete_turn(conn: aiosqlite.Connection, turn_id: int) -> None:
    cur = await conn.execute("DELETE FROM turns WHERE id = ?", (turn_id,))
    if cur.rowcount == 0:
        raise TurnNotFoundError(f"turn {turn_id} not found")


# ---------------------------------------------------------------------------
# memory embeddings (table created now; phase-2 M6 writes them — plan §12)
# ---------------------------------------------------------------------------


async def add_memory_embedding(
    conn: aiosqlite.Connection,
    *,
    campaign_id: str,
    source_type: str,
    source_id: str,
    content: str,
    embedding: bytes,
    turn_number: int,
    entity_tags: Sequence[str] = (),
) -> int:
    cur = await conn.execute(
        """INSERT INTO memory_embeddings (campaign_id, source_type, source_id,
                                          entity_tags_json, content, embedding, turn_number)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (campaign_id, source_type, source_id, json.dumps(list(entity_tags)),
         content, embedding, turn_number),
    )
    assert cur.lastrowid is not None
    return int(cur.lastrowid)


async def delete_memory_embeddings_for_turn(conn: aiosqlite.Connection, campaign_id: str, turn_number: int) -> int:
    cur = await conn.execute(
        "DELETE FROM memory_embeddings WHERE campaign_id = ? AND turn_number = ?",
        (campaign_id, turn_number),
    )
    return cur.rowcount or 0