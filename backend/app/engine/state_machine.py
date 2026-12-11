"""Deterministic turn state machine (V5/M4 — plan §8, REVIEW §4bis P3 gate).

Owns the campaign lifecycle as a phase machine over the FROZEN ``GamePhase``
enum (``app/ws/protocol.py`` — those names, not the task's placeholders):

    LOBBY → WORLD_GEN → NARRATING → COLLECTING_ACTIONS
        → ADJUDICATING → (ROLLING_DICE) → RESOLVING → NARRATING → ...

plus the time machine (``capture_turn_snapshot`` BEFORE any commit; atomic
``restore_turn_snapshot`` + turn-record rewind for ``rewind_last_turn`` /
``regenerate_last_turn`` — R5), director notes (``campaigns.pending_director_note``,
consumed by the next Pass 1 call, never broadcast — D7) and the long rest
(``clocks.apply_long_rest`` + dream narration).

Composition rules (PROGRESS.md deferred flags):

* ``confirm_action`` → ``grid.MovementOrder``; commit ``MovementResult.
  final_x/final_y`` via ``repos.update_character_position``; build
  ``GridUpdateMessage`` from ``MovementResult.path/newly_revealed`` (V2 flag).
* FoW source of truth = ``FoWState.to_state_flags()`` → ``locations.
  state_flags_json`` (V2 flag).
* Mutations validated through ``engine/rules.py`` (HP clamps, dead-NPC guard,
  inventory ownership, per-player dispositions clamped ±100, entity-move snap).
* Clock firing through ``clocks.fire_due_clocks``; crit-fail twist text from
  V3 ``content/oracles.py`` (seed-injectable roller; ``rules.
  build_pass2_injections`` takes the text).
* Lore context via ``lorebook.scan_recent_context`` for the adjudication seam.

Everything client-bound leaves through the injected :class:`TurnSink` (the WS
hub implements it). The machine NEVER constructs player-bound snapshot dicts —
snapshots are built exclusively by ``app/ws/snapshot.build_state_snapshot``
whitelist + ``filter_snapshot_for_player`` inside the hub (R3). The LLM is an
injected ``app.ai.llm_seam.LLMClient`` (fake in tests; V7 swaps in the real
slot-aware client).
"""

from __future__ import annotations

import json
import re
import secrets
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

import aiosqlite

from app.ai.llm_seam import (
    AdjudicationContext,
    LLMClient,
    NarrationContext,
    PartySnapshot,
    WorldGenContext,
)
from app.ai.schemas import (
    AdjudicationResult,
    Mutation,
    RequiredCheck,
    WorldGen0A,
    WorldGen0B,
    WorldGen0C,
)
from app.content import lorebook, oracles
from app.db import repositories as repos
from app.engine import clocks as clocks_mod
from app.engine import grid as grid_mod
from app.engine import rules
from app.ws.protocol import (
    DeltaBadge,
    DiceCheck,
    DicePromptMessage,
    DiceResultMessage,
    GridUpdateMessage,
    InteractableUpdate,
    NarrationTextChunkMessage,
    PhaseChangedMessage,
    PlayerReadyMessage,
    Point,
    StateDeltaAppliedMessage,
    TokenMove,
)

#: Token-color palette for ``create_character`` (server-assigned, D3).
TOKEN_COLORS: tuple[str, ...] = (
    "#3b82f6", "#22c55e", "#f59e0b", "#a855f7", "#ef4444", "#14b8a6",
)

#: Starter gear handed out at character creation (plan §8 create_character:
#: "assigns starter gear/voice/token color").
STARTER_GEAR: tuple[dict[str, Any], ...] = (
    {"name": "Soldier's Kit", "qty": 1, "tags": ["gear"]},
    {"name": "Torch", "qty": 5, "tags": ["light"]},
)


class StateMachineError(RuntimeError):
    """Base class for state-machine rejections (the hub swallows these — the
    frozen protocol has no generic error channel, OQ3)."""


class InvalidPhaseError(StateMachineError):
    """Action arrived in a phase that does not allow it."""


class CharacterNotFoundError(StateMachineError):
    """Acting identity is not a character of this campaign (or is dead)."""


# ---------------------------------------------------------------------------
# Sink: the hub's broadcast hooks (per-recipient filtering stays in the hub)
# ---------------------------------------------------------------------------


@runtime_checkable
class TurnSink(Protocol):
    """Broadcast surface the state machine pushes wire frames through.

    * ``emit_all`` — identical frame to every authenticated socket.
    * ``emit_grid_update`` — personalized ``grid_update``: the hub copies the
      frame per recipient (each player's own ``reachable_tiles``; host ``[]``).
    * ``emit_snapshot`` — the hub reloads world rows and builds the
      ``state_snapshot`` through the whitelist builder + player filter (R3:
      the machine never touches snapshot construction).
    """

    async def emit_all(self, message: Any) -> None: ...

    async def emit_grid_update(self, update: GridUpdateMessage, *, reachable: Mapping[str, Sequence[Point]]) -> None: ...

    async def emit_snapshot(self) -> None: ...


# ---------------------------------------------------------------------------
# In-flight turn bookkeeping
# ---------------------------------------------------------------------------


@dataclass
class _LockedAction:
    """One confirmed turn action (``confirm_action`` dump + identity)."""

    character_id: str
    move_to: tuple[int, int] | None = None
    target_kind: str | None = None
    target_id: str | None = None
    quick_action: str | None = None
    text: str | None = None
    is_whisper: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "character_id": self.character_id,
            "move_to": {"x": self.move_to[0], "y": self.move_to[1]} if self.move_to else None,
            "target_kind": self.target_kind,
            "target_id": self.target_id,
            "quick_action": self.quick_action,
            "text": self.text,
            "is_whisper": self.is_whisper,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> _LockedAction:
        move = data.get("move_to")
        return cls(
            character_id=str(data["character_id"]),
            move_to=(int(move["x"]), int(move["y"])) if move else None,
            target_kind=data.get("target_kind"),
            target_id=data.get("target_id"),
            quick_action=data.get("quick_action"),
            text=data.get("text"),
            is_whisper=bool(data.get("is_whisper", False)),
        )


@dataclass
class _InflightTurn:
    """State carried across the ROLLING_DICE pause (one per room)."""

    turn_id: int
    turn_number: int
    location_id: str
    adjudication: AdjudicationResult
    movement_results: list[grid_mod.MovementResult]
    grid: grid_mod.LocationGrid
    locked_actions: list[_LockedAction] = field(default_factory=list)
    pending_checks: dict[str, RequiredCheck] = field(default_factory=dict)
    dice_results: list[rules.DiceRollResult] = field(default_factory=list)
    auto_failed_checks: list[dict[str, Any]] = field(default_factory=list)


def _stats_for_rules(stats: Mapping[str, Any]) -> dict[str, int]:
    """Map the repo's wire-shaped stats (``str/dex/con/...``) onto the rules
    engine's ability codes (``STR/DEX/...``)."""
    return {code: int(stats[code.lower()]) for code in ("STR", "DEX", "CON", "INT", "WIS", "CHA")}


def _chunk_text(text: str, *, max_chars: int = 240) -> list[str]:
    """Split narration into ``narration_text_chunk`` deltas (sentence-aware,
    hard-capped so one runaway sentence cannot monopolize the stream)."""
    text = text.strip()
    if not text:
        return []
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        if len(current) + len(sentence) + 1 > max_chars and current:
            chunks.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        chunks.append(current)
    return chunks


# ---------------------------------------------------------------------------
# The machine
# ---------------------------------------------------------------------------


class TurnStateMachine:
    """One instance per campaign room (the hub owns the lifecycle).

    Parameters
    ----------
    conn:
        ``campaigns.db`` connection (aiosqlite, autocommit; the V1 repos own
        their transactions).
    sink:
        broadcast hooks (see :class:`TurnSink`).
    llm:
        injected :class:`~app.ai.llm_seam.LLMClient` — fake in tests, V7's
        slot-aware strata client in production.
    oracle_roller:
        optional V3 ``OracleRoller`` for crit-fail twist text (seed-
        injectable ⇒ deterministic replays). ``None`` ⇒ no twist injection.
    dice_rng / weather_rng:
        injectable randomness (tests fix seeds). Defaults: ``secrets``-backed
        via ``rules.roll_d20`` / ``clocks.roll_weather`` — never ``random``
        for player-facing dice (REVIEW §5).
    lore_conn:
        optional ``content.db`` connection for ``lorebook.scan_recent_context``.
    twist_category:
        oracle category rolled for crit-fail twists (default ``"twist"``;
        V7 points this at the Datasworn category it loads).
    """

    def __init__(
        self,
        conn: aiosqlite.Connection,
        *,
        campaign_id: str,
        sink: TurnSink,
        llm: LLMClient,
        oracle_roller: oracles.OracleRoller | None = None,
        dice_rng: Any | None = None,
        weather_rng: Any | None = None,
        lore_conn: aiosqlite.Connection | None = None,
        twist_category: str = "twist",
    ) -> None:
        self.conn = conn
        self.campaign_id = campaign_id
        self.sink = sink
        self.llm = llm
        self._oracle_roller = oracle_roller
        self._dice_rng = dice_rng
        self._weather_rng = weather_rng
        self._lore_conn = lore_conn
        self._twist_category = twist_category

        self._locked: dict[str, _LockedAction] = {}
        self._inflight: _InflightTurn | None = None
        self._paused = False

    # -- helpers ---------------------------------------------------------------

    async def _campaign(self) -> dict[str, Any]:
        campaign = await repos.get_campaign(self.conn, self.campaign_id)
        if campaign is None:
            raise repos.NotFoundError(f"campaign {self.campaign_id!r} not found")
        return campaign

    @property
    def paused(self) -> bool:
        return self._paused

    async def phase(self) -> str:
        return str((await self._campaign())["phase"])

    def _clear_collection(self) -> None:
        self._locked.clear()
        self._inflight = None

    async def _set_phase(self, phase: str) -> None:
        """Persist + broadcast one phase transition (plan §8)."""
        campaign = await self._campaign()
        await repos.update_campaign(self.conn, self.campaign_id, current_phase=phase)
        await self.sink.emit_all(
            PhaseChangedMessage(
                phase=phase, turn_number=int(campaign["turn_number"]), timer_seconds=None
            )
        )

    async def _living_characters(self) -> list[dict[str, Any]]:
        return [c for c in await self._party_rows() if c["is_alive"]]

    async def _party_rows(self) -> list[dict[str, Any]]:
        """Full character rows (whitelist-compatible) ordered by rowid."""
        rows = await repos._fetch_all(
            self.conn,
            "SELECT * FROM characters WHERE campaign_id = ? ORDER BY rowid",
            (self.campaign_id,),
        )
        return [
            {
                "character_id": r["id"],
                "campaign_id": r["campaign_id"],
                "player_token": r["player_token"],
                "player_name": r["player_name"],
                "name": r["name"],
                "race": r["race"],
                "char_class": r["char_class"],
                "level": r["level"],
                "hp_current": r["hp_current"],
                "hp_max": r["hp_max"],
                "armor_class": r["armor_class"],
                "pos_x": r["pos_x"],
                "pos_y": r["pos_y"],
                "move_range": r["move_range"],
                "stats": repos._parse_json(r["stats_json"], {}),
                "inventory": repos._parse_json(r["inventory_json"], []),
                "conditions": repos._parse_json(r["conditions_json"], []),
                "backstory_facts": repos._parse_json(r["backstory_facts_json"], []),
                "sprite_id": r["sprite_id"],
                "portrait_id": r["portrait_id"],
                "token_color": r["token_color"],
                "is_alive": bool(r["is_alive"]),
            }
            for r in rows
        ]

    async def _load_grid(self, location_row: Mapping[str, Any]) -> grid_mod.LocationGrid:
        """Rebuild a ``LocationGrid`` from persisted location rows (V2 shapes)."""
        grid = grid_mod.LocationGrid(
            width=int(location_row["grid_width"]),
            height=int(location_row["grid_height"]),
            biome=str(location_row["biome"]),
            seed=0,
        )
        for tile in location_row.get("grid_tiles") or []:
            x, y = int(tile["x"]), int(tile["y"])
            if grid.in_bounds(x, y):
                grid.tiles[y * grid.width + x] = grid_mod.TileRow(
                    x=x,
                    y=y,
                    kind=tile.get("kind", "floor"),
                    walkable=bool(tile["walkable"]),
                    revealed=bool(tile.get("revealed", False)),
                    hidden_trap_id=tile.get("hidden_trap_id"),
                    interactable_id=tile.get("interactable_id"),
                )
        for item in location_row.get("interactables") or []:
            grid.interactables.append(
                grid_mod.InteractableRow(
                    interactable_id=item["interactable_id"],
                    kind=item.get("kind", "item"),
                    name=item["name"],
                    x=int(item["x"]),
                    y=int(item["y"]),
                    state=item.get("state", "pristine"),
                    is_hidden=bool(item.get("is_hidden", False)),
                )
            )
        entity_rows = await repos._fetch_all(
            self.conn,
            "SELECT * FROM grid_entities WHERE location_id = ? ORDER BY rowid",
            (location_row["location_id"],),
        )
        for row in entity_rows:
            grid.add_entity(
                grid_mod.GridEntityRow(
                    entity_id=row["id"],
                    kind=row["kind"],
                    name=row["name"],
                    pos_x=row["pos_x"],
                    pos_y=row["pos_y"],
                    hp_current=row["hp_current"],
                    hp_max=row["hp_max"],
                    armor_class=row["armor_class"],
                    srd_slug=row["srd_slug"],
                    npc_id=row["npc_id"],
                    sprite_id=row["sprite_id"],
                    is_hostile=bool(row["is_hostile"]),
                    is_hidden=bool(row["is_hidden"]),
                    is_alive=bool(row["is_alive"]),
                    conditions=repos._parse_json(row["conditions_json"], []),
                )
            )
        grid.fow = grid_mod.FoWState.from_state_flags(location_row.get("state_flags") or {})
        return grid

    async def _persist_grid(self, grid: grid_mod.LocationGrid, location_id: str) -> None:
        """FoW + tile revealed flags + interactable states back to the DB
        (V2 flag: ``FoWState.to_state_flags()`` → ``locations.state_flags_json``)."""
        await repos.update_location(
            self.conn,
            location_id,
            grid_tiles=[t.to_dict() for t in grid.tiles],
            interactables=[i.to_dict() for i in grid.interactables],
            state_flags=grid.fow.to_state_flags(),
        )

    def _build_orders(
        self, locked: Sequence[_LockedAction], characters: Mapping[str, Mapping[str, Any]]
    ) -> list[grid_mod.MovementOrder]:
        orders: list[grid_mod.MovementOrder] = []
        for action in locked:
            char = characters.get(action.character_id)
            if char is None or not char["is_alive"]:
                continue  # dead characters lost their turn (plan §9 guard family)
            orders.append(
                grid_mod.MovementOrder(
                    character_id=action.character_id,
                    name=str(char["name"]),
                    x=int(char["pos_x"]),
                    y=int(char["pos_y"]),
                    move_range=int(char["move_range"]),
                    move_to=action.move_to,
                    target_kind=action.target_kind,
                    target_id=action.target_id,
                )
            )
        return orders

    # -- director notes (GM-only; D7: never broadcast, never in snapshots) ----------

    async def set_director_note(self, note: str) -> None:
        """Host ``host_director_note``: store the one-turn private OOC nudge in
        ``campaigns.pending_director_note``. Consumed (and cleared) by the next
        Pass 1 call. Never broadcast, never part of ``state_snapshot`` (D7)."""
        await repos.update_campaign(self.conn, self.campaign_id, pending_director_note=note)

    # -- lobby / characters ------------------------------------------------------

    async def add_character(
        self,
        *,
        character_id: str,
        player_token: str,
        player_name: str,
        name: str,
        race: str,
        char_class: str,
        stats: Mapping[str, Any],
        backstory: str = "",
        sprite_id: str | None = None,
        portrait_id: str | None = None,
    ) -> str:
        """LOBBY-only character creation (``create_character`` C2S). Server
        assigns ``token_color`` + starter gear (plan §8). Returns the color."""
        campaign = await self._campaign()
        if campaign["phase"] != "LOBBY":
            raise InvalidPhaseError("create_character is only allowed in LOBBY")
        existing = await _party_rows_safe(self.conn, self.campaign_id)
        token_color = TOKEN_COLORS[len(existing) % len(TOKEN_COLORS)]
        stats_map = _stats_for_rules(dict(stats))
        hp_max = max(1, 12 + rules.ability_modifier(stats_map["CON"]))
        await repos.create_character(
            self.conn,
            character_id=character_id,
            campaign_id=self.campaign_id,
            player_token=player_token,
            player_name=player_name,
            name=name,
            race=race,
            char_class=char_class,
            hp_max=hp_max,
            hp_current=hp_max,
            stats={k.lower(): v for k, v in stats_map.items()},
            inventory=[dict(item) for item in STARTER_GEAR],
            voice_id="default",
            sprite_id=sprite_id or "hero_knight",
            portrait_id=portrait_id or "portrait_fighter",
            token_color=token_color,
            backstory_facts=[backstory] if backstory else [],
        )
        await self.sink.emit_snapshot()
        return token_color

    # -- worldgen (LOBBY → WORLD_GEN → NARRATING → COLLECTING_ACTIONS) -----------
    async def _persist_worldgen(
        self, gen0a: WorldGen0A, gen0b: WorldGen0B, gen0c: WorldGen0C, seed: int
    ) -> None:
        """ALL worldgen persistence (V9 — extracted verbatim from
        ``start_campaign`` so the caller can run it inside ONE transaction)."""
        await repos.update_campaign(
            self.conn,
            self.campaign_id,
            title=gen0a.title,
            setting_summary=gen0a.setting_summary,
            gm_secret_plot=gen0a.gm_secret_plot,  # SERVER-ONLY (R3) — prompt input, never wire
            # NB: write the JSON column directly — ``oracle_seeds`` is not a
            # whitelisted field (V9 removed the unreachable alias block).
            oracle_seeds_json=json.dumps({"datasworn_seed": seed}),
        )

        faction_ids = [str(uuid.uuid4()) for _ in gen0a.factions]
        for faction_id, faction in zip(faction_ids, gen0a.factions):
            await repos.create_faction(
                self.conn,
                faction_id=faction_id,
                campaign_id=self.campaign_id,
                name=faction.name,
                goal=faction.goal,
            )

        location_ids = [str(uuid.uuid4()) for _ in gen0a.locations]
        for index, (location_id, location) in enumerate(zip(location_ids, gen0a.locations)):
            connected = [location_ids[i] for i in location.connected_location_indices]
            await repos.create_location(
                self.conn,
                location_id=location_id,
                campaign_id=self.campaign_id,
                name=location.name,
                region=location.region,
                description=location.description,
                biome=location.biome,
                mood=location.mood,
                backdrop_id=location.backdrop_id,
                connected_location_ids=connected,
            )

        # Starting grid for location 0 (V2 generator; deterministic per seed).
        characters = await self._party_rows()
        grid = grid_mod.generate_location_grid(
            biome=gen0a.locations[0].biome,
            seed=seed,
            party_size=max(1, len(characters)),
        )
        bundle_p = grid.persistence_bundle()
        start_location_id = location_ids[0]

        # V2→V1 flag: re-key ``ent_{seed}_{i}`` placeholders to UUIDs at insert.
        entity_id_map: dict[str, str] = {}
        for entity in bundle_p["grid_entities"]:
            new_id = str(uuid.uuid4())
            entity_id_map[entity["entity_id"]] = new_id
            await repos.create_grid_entity(
                self.conn,
                entity_id=new_id,
                campaign_id=self.campaign_id,
                location_id=start_location_id,
                kind=entity["kind"],
                name=entity["name"],
                pos_x=entity["pos_x"],
                pos_y=entity["pos_y"],
                hp_current=entity["hp_current"],
                hp_max=entity["hp_max"],
                srd_slug=entity.get("srd_slug"),
                sprite_id=entity["sprite_id"],
                armor_class=entity.get("armor_class", 12),
                is_hostile=1 if entity["is_hostile"] else 0,
                is_hidden=1 if entity["is_hidden"] else 0,
                is_alive=1 if entity["is_alive"] else 0,
                conditions=entity.get("conditions", []),
            )

        await repos.update_location(
            self.conn,
            start_location_id,
            grid_width=bundle_p["grid_width"],
            grid_height=bundle_p["grid_height"],
            grid_tiles=bundle_p["grid_tiles_json"],
            interactables=bundle_p["interactables_json"],
            state_flags=bundle_p["state_flags_json"],
        )
        await repos.update_campaign(
            self.conn, self.campaign_id, current_location_id=start_location_id
        )

        # Party placement on the generator's verified-reachable spawns +
        # opening FoW reveal around each spawn (v1 usability: players see
        # their starting disc before the first move).
        spawns = [(int(s["x"]), int(s["y"])) for s in bundle_p["spawns"]]
        if spawns:
            for index, char in enumerate(characters):
                spawn = spawns[index % len(spawns)]
                await repos.update_character_position(
                    self.conn, char["character_id"], spawn[0], spawn[1]
                )
                grid.reveal_around(char["character_id"], spawn[0], spawn[1])
            await self._persist_grid(grid, start_location_id)

        for npc in gen0b.npcs:
            await repos.create_npc(
                self.conn,
                npc_id=str(uuid.uuid4()),
                campaign_id=self.campaign_id,
                name=npc.name,
                role=npc.role,
                personality=npc.personality,
                disposition=npc.disposition,
                is_alive=1,
                faction_id=(
                    faction_ids[npc.faction_index]
                    if npc.faction_index is not None and npc.faction_index < len(faction_ids)
                    else None
                ),
                location_id=(
                    location_ids[npc.location_index]
                    if npc.location_index is not None and npc.location_index < len(location_ids)
                    else None
                ),
                secrets=npc.secrets,  # GM-facing, server-only (R3 family)
                known_facts=npc.known_facts,
                portrait_id=npc.portrait_id or "portrait_merchant",
            )

        for quest in gen0b.quests:
            await repos.create_quest(
                self.conn,
                quest_id=str(uuid.uuid4()),
                campaign_id=self.campaign_id,
                title=quest.title,
                current_stage_id=quest.stages[0].stage_id,
                stages=[stage.model_dump() for stage in quest.stages],
                quest_type=quest.quest_type,
                status="active" if quest.quest_type == "main" else "available",
                rewards={"text": quest.reward_text} if quest.reward_text else {},
            )

        for clock in gen0c.clocks:
            await repos.create_world_clock(
                self.conn,
                clock_id=str(uuid.uuid4()),
                campaign_id=self.campaign_id,
                name=clock.name,
                trigger_description=clock.trigger_description,
                segments_total=clock.segments_total,
                faction_id=(
                    faction_ids[clock.faction_index]
                    if clock.faction_index is not None and clock.faction_index < len(faction_ids)
                    else None
                ),
            )

    async def start_campaign(self, *, theme_prompt: str | None = None,
                             lore_pack_id: str | None = None) -> None:
        """Host ``start_campaign``: run the Pass-0 seam, persist the world,
        generate the starting grid, stream the opening narration (plan §8/§9)."""
        campaign = await self._campaign()
        if campaign["phase"] != "LOBBY":
            raise InvalidPhaseError("start_campaign is only allowed from LOBBY")

        await self._set_phase("WORLD_GEN")
        try:
            bundle = await self.llm.generate_worldgen(
                WorldGenContext(theme_prompt=theme_prompt, lore_pack_id=lore_pack_id)
            )
        except Exception:
            # V9 (V7 flag): a worldgen failure must not strand the campaign in
            # WORLD_GEN — roll the phase back so the host can retry
            # start_campaign. No world rows exist yet: the LLM call is the
            # only thing that has run (the phase write is the only persist).
            await self._set_phase("LOBBY")
            raise

        seed = secrets.randbelow(2**31)
        gen0a, gen0b, gen0c = bundle.pass_0a, bundle.pass_0b, bundle.pass_0c

        # V9 (V7 flag): ALL world persistence runs inside ONE transaction
        # (same pattern as the time machine — repositories.
        # capture_turn_snapshot/restore_turn_snapshot): a mid-write failure
        # ROLLBACKs to the pre-worldgen row — no partial factions/locations/
        # grid/NPCs/quests/clocks — and the phase rolls back to LOBBY, so a
        # retry starts from a clean campaign.
        await self.conn.execute("BEGIN IMMEDIATE")
        try:
            await self._persist_worldgen(gen0a, gen0b, gen0c, seed)
        except Exception:
            try:
                await self.conn.execute("ROLLBACK")
            except Exception:  # pragma: no cover — only if BEGIN itself failed
                pass
            await self._set_phase("LOBBY")
            raise
        await self.conn.execute("COMMIT")

        # Opening narration (Pass 0C) streams as GM chunks, then collection
        # opens. v1 is text-only: no audio queue exists, so NARRATING unlocks
        # COLLECTING_ACTIONS as soon as the chunks are emitted (the frozen
        # ``narration_playback_done`` stays accepted idempotently — see Notes).
        await self._set_phase("NARRATING")
        await self._emit_narration(gen0c.opening_narration, turn_number=0)
        await self._set_phase("COLLECTING_ACTIONS")
        await self.sink.emit_snapshot()
        # V8 (V6b gap #1): the FIRST collection window must carry move
        # highlights — ``grid_update`` otherwise only exists at turn
        # resolution, so emit the opening reachability frame right after the
        # snapshot (players see their move tiles on turn 1, not turn 2).
        await self._emit_opening_grid_update()

    # -- action collection (COLLECTING_ACTIONS) -----------------------------------

    async def submit_action(self, character_id: str, action: _LockedAction) -> bool:
        """Lock one player's turn action (``confirm_action``). Returns False
        when rejected (wrong phase / unknown-or-dead character)."""
        if self._paused:
            return False
        campaign = await self._campaign()
        if campaign["phase"] != "COLLECTING_ACTIONS":
            raise InvalidPhaseError(
                f"confirm_action rejected in phase {campaign['phase']!r}"
            )
        char = await repos.get_character(self.conn, character_id)
        if char is None or char["campaign_id"] != self.campaign_id:
            raise CharacterNotFoundError(f"character {character_id!r} not in campaign")
        if not char["is_alive"]:
            return False  # dead characters cannot act (dead-guard family, plan §9)
        if character_id in self._locked:
            return False  # one lock per character per turn (first wins)

        self._locked[character_id] = action
        living = await self._living_characters()
        await self.sink.emit_all(
            PlayerReadyMessage(
                character_id=character_id,
                character_name=str(char["name"]),
                planned_move=Point(x=action.move_to[0], y=action.move_to[1])
                if action.move_to
                else None,
                ready_count=len(self._locked),
                total_count=len(living),
            )
        )
        if all(char["character_id"] in self._locked for char in living):
            await self._adjudicate()
        return True

    async def force_end_input(self) -> None:
        """Host ``force_end_input``: stop collection NOW; unlocked players
        pass/wait this turn."""
        campaign = await self._campaign()
        if campaign["phase"] != "COLLECTING_ACTIONS":
            raise InvalidPhaseError("force_end_input only allowed in COLLECTING_ACTIONS")
        await self._adjudicate()

    def toggle_pause(self) -> bool:
        """Host ``pause``: freeze action collection (no frozen PAUSED phase —
        v1 interpretation: a gate on ``submit_action``; flagged in Notes)."""
        self._paused = not self._paused
        return self._paused

    async def narration_playback_done(self, turn_number: int) -> bool:
        """Host audio-queue-finished signal. v1 text-only auto-advances after
        narration emission, so this is accepted idempotently (turn_number is
        validated but never blocks collection)."""
        campaign = await self._campaign()
        return int(campaign["turn_number"]) >= int(turn_number)

    # -- dice (ROLLING_DICE) -------------------------------------------------------

    async def submit_dice_roll(self, character_id: str, check_id: str) -> bool:
        """Player tapped "Roll d20" for a pending check. NORMATIVE (REVIEW §5):
        the natural roll is drawn with ``secrets.SystemRandom`` (via
        ``rules.roll_d20``'s default) — never ``random``. Injectable rng is for
        tests/replays only."""
        campaign = await self._campaign()
        if campaign["phase"] != "ROLLING_DICE":
            raise InvalidPhaseError(f"submit_dice_roll rejected in phase {campaign['phase']!r}")
        inflight = self._inflight
        if inflight is None or check_id not in inflight.pending_checks:
            return False
        check = inflight.pending_checks[check_id]
        if check.character_id != character_id:
            return False  # only the prompted character may roll their check

        char = await repos.get_character(self.conn, character_id)
        if char is None:
            raise CharacterNotFoundError(f"character {character_id!r} not found")
        stats = _stats_for_rules(char["stats"])
        result = rules.roll_ability_check(check, stats=stats, rng=self._dice_rng)
        inflight.dice_results.append(result)
        inflight.pending_checks.pop(check_id)

        await self.sink.emit_all(
            DiceResultMessage(
                check_id=result.check_id,
                character_id=result.character_id,
                natural_roll=result.natural_roll,
                modifier=result.modifier,
                total=result.total,
                dc=result.dc,
                outcome=result.outcome,
            )
        )
        if not inflight.pending_checks:
            await self._set_phase("RESOLVING")
            await self._finish_turn()
        return True

    # -- the turn pipeline (ADJUDICATING → ROLLING_DICE? → RESOLVING → commit) ----

    async def _adjudicate(self, locked_actions: Sequence[_LockedAction] | None = None) -> None:
        """Plan §8 ADJUDICATING: receipt FIRST, then movement, then Pass 1.

        ``locked_actions`` override (time-machine regenerate) re-runs the same
        pipeline with the receipt's stored actions — same player actions, NEW
        adjudication (the injected LLM decides what differs).
        """
        campaign = await self._campaign()
        turn_number = int(campaign["turn_number"]) + 1
        location_id = campaign["current_location_id"]
        actions = list(locked_actions) if locked_actions is not None else list(self._locked.values())

        # (1) Receipt BEFORE any mutation (plan §8; R5). Captured while the
        # campaigns row still reads COLLECTING_ACTIONS/pre-turn turn_number so
        # a restore lands the room exactly where collection restarts.
        turn_id = await repos.capture_turn_snapshot(
            self.conn,
            campaign_id=self.campaign_id,
            turn_number=turn_number,
            location_id=location_id,
            player_actions=[a.to_dict() for a in actions],
        )

        await self._set_phase("ADJUDICATING")

        # (2) Movement resolution (V2 engine) + position/FoW commit.
        characters = {c["character_id"]: c for c in await self._party_rows()}
        grid: grid_mod.LocationGrid | None = None
        results: list[grid_mod.MovementResult] = []
        if location_id is not None:
            location_row = await repos.get_location(self.conn, location_id)
            if location_row is not None:
                grid = await self._load_grid(location_row)
                orders = self._build_orders(actions, characters)
                results = grid_mod.resolve_player_movement(grid, orders)
                for result in results:
                    if (result.final_x, result.final_y) != (result.start_x, result.start_y):
                        await repos.update_character_position(
                            self.conn, result.character_id, result.final_x, result.final_y
                        )
                await self._persist_grid(grid, location_id)

        # (3) Pass 1 through the seam (server-only context: secret plot,
        # director note, lore, spatial digest).
        director_note = str(campaign["pending_director_note"] or "") or None
        adjudication = await self.llm.generate_adjudication(
            await self._adjudication_context(turn_number, grid, results, actions, director_note)
        )
        if director_note is not None:
            await repos.update_campaign(
                self.conn, self.campaign_id, pending_director_note=""
            )  # consumed → cleared (D7)

        inflight = _InflightTurn(
            turn_id=turn_id,
            turn_number=turn_number,
            location_id=location_id or "",
            adjudication=adjudication,
            movement_results=results,
            grid=grid or grid_mod.LocationGrid(4, 4),
            locked_actions=actions,
        )

        # (4) Checks? → ROLLING_DICE and wait for the dice frames.
        if await self._prompt_checks(inflight):
            self._inflight = inflight
            return

        # No checks: resolve immediately.
        self._inflight = inflight
        await self._set_phase("RESOLVING")
        await self._finish_turn()

    async def _adjudication_context(
        self,
        turn_number: int,
        grid: grid_mod.LocationGrid | None,
        results: Sequence[grid_mod.MovementResult],
        actions: Sequence[_LockedAction],
        director_note: str | None,
    ) -> AdjudicationContext:
        campaign = await self._campaign()
        party: list[PartySnapshot] = []
        for char in await self._living_characters():
            party.append(
                PartySnapshot(
                    character_id=char["character_id"],
                    name=str(char["name"]),
                    hp_current=int(char["hp_current"]),
                    hp_max=int(char["hp_max"]),
                    stats=_stats_for_rules(char["stats"]),
                    position=(int(char["pos_x"]), int(char["pos_y"])),
                )
            )
        digest = (
            grid_mod.build_spatial_digest(grid, results, turn_number=turn_number)
            if grid is not None
            else ""
        )
        return AdjudicationContext(
            turn_number=turn_number,
            spatial_digest=digest,
            party=party,
            gm_secret_plot=str(campaign["gm_secret_plot"]),  # SERVER-ONLY prompt input
            director_note=director_note,
            lore_context=await self._lore_context(actions),
            recent_actions=[a.text for a in actions if a.text],
        )

    async def _lore_context(self, actions: Sequence[_LockedAction]) -> list[str]:
        """V3 lorebook keyword scan over recent turns + this turn's actions
        (adjudication-seam enrichment; empty when no content DB is wired)."""
        if self._lore_conn is None:
            return []
        recent = await repos.list_turns(self.conn, self.campaign_id, limit=5)
        recent_turns = [t["gm_narration"] for t in recent if t["gm_narration"]]
        player_actions = [a.text for a in actions if a.text]
        entries = await lorebook.scan_recent_context(self._lore_conn, recent_turns, player_actions)
        return [entry.content for entry in entries]

    async def _prompt_checks(self, inflight: _InflightTurn) -> bool:
        """Project Pass-1 checks onto the wire ``dice_prompt``. Checks aimed at
        dead/unknown characters are auto-failed (they cannot tap Roll) instead
        of stalling the turn. Returns True when a prompt was emitted."""
        checks: list[DiceCheck] = []
        for check in inflight.adjudication.required_checks:
            char = await repos.get_character(self.conn, check.character_id)
            if char is None or char["campaign_id"] != self.campaign_id or not char["is_alive"]:
                inflight.auto_failed_checks.append(
                    {"check_id": check.check_id, "character_id": check.character_id,
                     "outcome": "failure", "skipped": True}
                )
                continue
            stats = _stats_for_rules(char["stats"])
            checks.append(
                DiceCheck(
                    check_id=check.check_id,
                    character_id=check.character_id,
                    skill=check.skill or check.ability,
                    dc=check.dc,
                    reason=check.reason,
                    modifier=rules.ability_modifier(stats[check.ability]),
                )
            )
            inflight.pending_checks[check.check_id] = check
        if not checks:
            return False
        await self._set_phase("ROLLING_DICE")
        await self.sink.emit_all(DicePromptMessage(checks=checks))
        return True

    async def _finish_turn(self) -> None:
        """RESOLVING → commit: mutations, clock firing, crit-fail twist, Pass 2,
        turn-record fill, ``current_turn`` bump, narration, back to collection."""
        inflight = self._inflight
        if inflight is None:
            raise StateMachineError("_finish_turn called without an in-flight turn")
        campaign = await self._campaign()
        location_id = inflight.location_id or campaign["current_location_id"]

        # (1) Mutations through rules.py validation (HP clamps, dead-NPC guard,
        # inventory ownership, disposition clamps, entity-move snap).
        badges: list[DeltaBadge] = []
        applied_records: list[dict[str, Any]] = []
        interactable_updates: list[dict[str, Any]] = []
        token_moves: list[dict[str, Any]] = []
        revealed: set[tuple[int, int]] = set()
        for result in inflight.movement_results:
            if result.path:
                token_moves.append(
                    {"entity_id": result.character_id,
                     "path": [{"x": x, "y": y} for x, y in result.path]}
                )
            revealed.update(result.newly_revealed)
            if result.triggered_trap_id:
                interactable_updates.append(
                    {"interactable_id": result.triggered_trap_id, "new_state": "triggered"}
                )
        for mutation in inflight.adjudication.immediate_mutations:
            outcome = await self._apply_mutation(
                mutation, inflight, badges, interactable_updates, token_moves
            )
            applied_records.append(outcome)

        # (2) Crit-fail twist from the V3 oracles (seed-injectable).
        twist = None
        if any(r.outcome == "critical_failure" for r in inflight.dice_results):
            twist = self._roll_crit_fail_twist()

        # (3) Clock firing (clocks.py owns firing; plan §9).
        fired = await clocks_mod.fire_due_clocks(self.conn, self.campaign_id)
        clock_triggers = [
            rules.ClockTrigger(
                clock_id=row["clock_id"], name=row["name"],
                trigger_description=row["trigger_description"],
            )
            for row in fired
        ]
        injections = rules.build_pass2_injections(
            clock_triggers=clock_triggers, crit_fail_twist=twist
        )

        # (4) Post-roll guidance: any failed check ⇒ on_failure branch.
        guidance = None
        outcomes = {r.outcome for r in inflight.dice_results}
        if outcomes and inflight.adjudication.post_roll_guidance is not None:
            if outcomes & {"failure", "critical_failure"}:
                guidance = inflight.adjudication.post_roll_guidance.on_failure
            else:
                guidance = inflight.adjudication.post_roll_guidance.on_success

        # (5) Pass 2 narration through the seam.
        narration = await self.llm.generate_narration(
            NarrationContext(
                turn_number=inflight.turn_number,
                scene_summary=(inflight.adjudication.new_world_facts or ["The turn resolves."])[0],
                gm_secret_plot=str(campaign["gm_secret_plot"]),  # SERVER-ONLY
                fired_clock_descriptions=[row["trigger_description"] for row in fired],
                crit_fail_twist=twist,
                post_roll_guidance=None,
            )
        )
        if guidance:
            narration = f"{narration} {guidance}".strip()

        # (6) Wire frames: delta badges (RESOLVING) + personalized grid_update.
        if badges:
            await self.sink.emit_all(StateDeltaAppliedMessage(badges=badges))
        await self._emit_grid_update(
            inflight,
            token_moves=token_moves,
            revealed_tiles=revealed,
            interactable_updates=interactable_updates,
        )

        # (7) Commit: turn record + current_turn bump.
        await repos.update_turn_record(
            self.conn,
            inflight.turn_id,
            player_actions=[a.to_dict() for a in inflight.locked_actions],
            dice_rolls=[
                {"check_id": r.check_id, "character_id": r.character_id,
                 "natural_roll": r.natural_roll, "modifier": r.modifier,
                 "total": r.total, "dc": r.dc, "outcome": r.outcome}
                for r in inflight.dice_results
            ] + inflight.auto_failed_checks,
            mutations=applied_records,
            gm_narration=narration,
        )
        await repos.update_campaign(
            self.conn, self.campaign_id, current_turn=inflight.turn_number
        )

        # (8) NARRATING: stream the resolution, then reopen collection.
        self._clear_collection()
        await self._set_phase("NARRATING")
        await self._emit_narration(narration, turn_number=inflight.turn_number)
        await self._set_phase("COLLECTING_ACTIONS")
        await self.sink.emit_snapshot()

    async def _emit_grid_update(
        self,
        inflight: _InflightTurn,
        *,
        token_moves: Sequence[dict[str, Any]],
        revealed_tiles: set[tuple[int, int]],
        interactable_updates: Sequence[dict[str, Any]],
    ) -> None:
        """Build the turn diff (V2 flag: from ``MovementResult.path`` /
        ``newly_revealed``) and hand per-recipient reachable tiles to the hub."""
        grid = inflight.grid
        reachable: dict[str, list[Point]] = {}
        for char in await self._living_characters():
            char_id = str(char["character_id"])
            tiles = grid_mod.get_reachable_tiles(
                grid, (int(char["pos_x"]), int(char["pos_y"])), int(char["move_range"])
            )
            reachable[char_id] = [Point(x=x, y=y) for x, y in sorted(tiles)]
        # Enemy/NPC moves from entity_move mutations ride token_moves too.
        update = GridUpdateMessage(
            turn_number=inflight.turn_number,
            token_moves=[
                TokenMove(
                    entity_id=m["entity_id"],
                    path=[Point(x=int(p["x"]), y=int(p["y"])) for p in m["path"]],
                )
                for m in token_moves
            ],
            revealed_tiles=[Point(x=x, y=y) for x, y in sorted(revealed_tiles)],
            interactables_updated=[
                InteractableUpdate(interactable_id=m["interactable_id"], new_state=m["new_state"])
                for m in interactable_updates
            ],
        )
        await self.sink.emit_grid_update(update, reachable=reachable)

    async def build_opening_grid_update(self) -> tuple[GridUpdateMessage, dict[str, list[Point]]]:
        """V9: build the opening reachability frame WITHOUT emitting.

        The hub uses this for the late-joiner re-emit (one personalized
        socket); ``_emit_opening_grid_update`` broadcasts it after worldgen.
        Pure reachability signal: no token moves, reveals or interactable
        changes (turn_number 0)."""
        campaign = await self._campaign()
        loc = await repos.get_location(self.conn, campaign["current_location_id"])
        grid = await self._load_grid(loc)
        reachable: dict[str, list[Point]] = {}
        for char in await self._living_characters():
            tiles = grid_mod.get_reachable_tiles(
                grid, (int(char["pos_x"]), int(char["pos_y"])), int(char["move_range"])
            )
            reachable[str(char["character_id"])] = [Point(x=x, y=y) for x, y in sorted(tiles)]
        update = GridUpdateMessage(
            turn_number=0,
            token_moves=[],
            revealed_tiles=[],
            interactables_updated=[],
        )
        return update, reachable

    async def _emit_opening_grid_update(self) -> None:
        """V8 (V6b gap #1): opening reachability frame after worldgen.

        Each living player gets their own BFS reachables through the SAME
        personalized sink path as turn resolution (host copy gets ``[]``,
        hidden entities filtered)."""
        update, reachable = await self.build_opening_grid_update()
        await self.sink.emit_grid_update(update, reachable=reachable)

    async def _emit_narration(self, text: str, *, turn_number: int) -> None:
        for chunk in _chunk_text(text):
            await self.sink.emit_all(
                NarrationTextChunkMessage(
                    turn_number=turn_number, speaker="GM", portrait_id=None, text_delta=chunk
                )
            )

    def _roll_crit_fail_twist(self) -> str | None:
        """V3 oracle twist text for a natural-1 crit fail (seed-injectable ⇒
        deterministic in tests; graceful None when no roller/tables)."""
        if self._oracle_roller is None:
            return None
        try:
            _table, entry = self._oracle_roller.roll_in_category(self._twist_category)
        except oracles.OracleRollError:
            return None
        return entry.label

    # -- mutation validation + application (plan §9 rules) --------------------------

    async def _apply_mutation(
        self,
        mutation: Mutation,
        inflight: _InflightTurn,
        badges: list[DeltaBadge],
        interactable_updates: list[dict[str, Any]],
        token_moves: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Apply ONE frozen mutation after rules.py validation. Never raises on
        a rejected mutation — the rejection is recorded (``status: rejected``)
        so the turn never stalls (D9 family) and audits stay honest."""
        kind = mutation.type
        record: dict[str, Any] = {"type": kind, "status": "applied"}
        try:
            if kind == "hp_delta":
                char = await repos.get_character(self.conn, mutation.target_id)
                if char is None or char["campaign_id"] != self.campaign_id:
                    return self._reject(record, "unknown character target")
                if not char["is_alive"]:
                    # Dead characters are not healed/damaged by adjudication —
                    # revival is GM adjudication / long-rest territory (plan §8).
                    return self._reject(record, "target is dead")
                result = rules.apply_hp_delta(char, mutation.delta)
                await repos.update_character_hp(self.conn, char["character_id"], result.after)
                badges.append(
                    DeltaBadge(
                        label=f"{result.after - result.before:+d} HP",
                        target_x=char["pos_x"], target_y=char["pos_y"],
                        source_x=None, source_y=None, vfx=mutation.vfx,
                    )
                )
                record.update(before=result.before, after=result.after, died=result.died)

            elif kind == "entity_hp_delta":
                entity = await repos.get_grid_entity(self.conn, mutation.entity_id)
                if entity is None:
                    return self._reject(record, "unknown entity target")
                if not entity["is_alive"]:
                    return self._reject(record, "target is dead (dead-guard)")
                result = rules.apply_hp_delta(entity, mutation.delta)
                await repos.update_grid_entity_hp(self.conn, entity["entity_id"], result.after)
                badges.append(
                    DeltaBadge(
                        label=f"{result.after - result.before:+d} HP",
                        target_x=entity["x"], target_y=entity["y"], vfx=mutation.vfx,
                    )
                )
                record.update(before=result.before, after=result.after, died=result.died)

            elif kind == "entity_move":
                entity_row = await repos.get_grid_entity(self.conn, mutation.entity_id)
                if entity_row is None:
                    return self._reject(record, "unknown entity")
                grid = inflight.grid
                resolution = rules.validate_entity_move(
                    entity_row, mutation.to_x, mutation.to_y,
                    # V9 (V5 flag): rules and grid now share the is_walkable(x, y)
                    # signature — pass the bound method, no adapter lambda.
                    is_walkable=grid.is_walkable,
                    occupied=grid.living_entity_tiles()
                    - {(entity_row["x"], entity_row["y"])},
                    bounds=(grid.width, grid.height),
                )
                if not resolution.moved:
                    return self._reject(record, resolution.reason or "move refused")
                await repos.update_grid_entity_position(
                    self.conn, entity_row["entity_id"], *resolution.resolved
                )
                for ent in grid.entities:
                    if ent.entity_id == entity_row["entity_id"]:
                        ent.pos_x, ent.pos_y = resolution.resolved
                token_moves.append(
                    {"entity_id": entity_row["entity_id"],
                     "path": [{"x": resolution.origin[0], "y": resolution.origin[1]},
                              {"x": resolution.resolved[0], "y": resolution.resolved[1]}]}
                )
                record.update(snapped=resolution.snapped, resolved=list(resolution.resolved))

            elif kind == "interactable_update":
                grid = inflight.grid
                row = next(
                    (i for i in grid.interactables if i.interactable_id == mutation.interactable_id),
                    None,
                )
                if row is None:
                    return self._reject(record, "unknown interactable")
                row.state = mutation.new_state
                if mutation.new_state in {"triggered", "disarmed", "looted"}:
                    row.is_hidden = False
                interactable_updates.append(
                    {"interactable_id": row.interactable_id, "new_state": row.state}
                )
                badges.append(
                    DeltaBadge(
                        label=row.state, target_x=row.x, target_y=row.y, vfx=mutation.vfx,
                    )
                )
                await self._persist_grid(grid, inflight.location_id)

            elif kind == "inventory_add":
                char = await repos.get_character(self.conn, mutation.target_id)
                if char is None or char["campaign_id"] != self.campaign_id:
                    return self._reject(record, "inventory target must be a party character")
                if not char["is_alive"]:
                    return self._reject(record, "dead characters cannot receive items")
                await repos.add_inventory_item(
                    self.conn, char["character_id"], mutation.item.name,
                    qty=mutation.item.qty, tags=mutation.item.tags,
                )

            elif kind == "npc_disposition":
                npc = await repos.get_npc(self.conn, mutation.npc_id)
                if npc is None:
                    return self._reject(record, "unknown npc")
                try:
                    rules.ensure_npc_alive(npc)  # dead-NPC guard (plan §9)
                except rules.DeadNPCError:
                    return self._reject(record, "npc is dead — dialogue/actions rejected")
                result = rules.apply_npc_disposition(
                    npc, character_id=mutation.character_id,
                    delta=mutation.delta, new_fact=mutation.new_fact,
                )
                await repos.update_npc_disposition(
                    self.conn, npc["npc_id"],
                    disposition=result.baseline_after,
                    player_dispositions=result.player_dispositions,
                    add_known_fact=mutation.new_fact if result.new_fact_added else None,
                )
                record.update(baseline=result.baseline_after, clamped=result.clamped)

            elif kind == "quest_advance":
                quest = await repos.get_quest(self.conn, mutation.quest_id)
                if quest is None:
                    return self._reject(record, "unknown quest")
                stage_ids = {s.get("stage_id") for s in quest.get("stages", [])}
                if mutation.new_stage_id not in stage_ids:
                    return self._reject(record, "stage_id not in quest graph")
                await repos.update_quest(
                    self.conn, quest["quest_id"],
                    current_stage_id=mutation.new_stage_id, status=mutation.status,
                )

            elif kind == "clock_tick":
                clock = await repos.get_world_clock(self.conn, mutation.clock_id)
                if clock is None:
                    return self._reject(record, "unknown clock")
                result = clocks_mod.tick_clock(clock, delta=mutation.delta)
                await repos.update_world_clock(
                    self.conn, result.clock_id, segments_filled=result.after
                )
                record.update(before=result.before, after=result.after)

            elif kind == "world_environment":
                fields: dict[str, Any] = {}
                if mutation.time_of_day is not None:
                    fields["time_of_day"] = mutation.time_of_day
                if mutation.weather is not None:
                    fields["weather"] = mutation.weather
                if fields:
                    await repos.update_campaign(self.conn, self.campaign_id, **fields)
                if mutation.mood is not None and inflight.location_id:
                    await repos.update_location(
                        self.conn, inflight.location_id, mood=mutation.mood
                    )

            elif kind == "move_party":
                loc = await repos.get_location(self.conn, mutation.location_id)
                if loc is None or loc["campaign_id"] != self.campaign_id:
                    return self._reject(record, "unknown location")
                # v1: pointer swap only (no cross-location grid transition yet —
                # flagged for V7; the starting grid remains authoritative).
                await repos.update_campaign(
                    self.conn, self.campaign_id, current_location_id=mutation.location_id
                )

            else:  # pragma: no cover — frozen union is exhaustive
                return self._reject(record, f"unknown mutation type {kind!r}")
        except repos.NotFoundError:
            return self._reject(record, "target row vanished")
        except rules.DeadNPCError:
            return self._reject(record, "npc is dead — dialogue/actions rejected")
        return record

    @staticmethod
    def _reject(record: dict[str, Any], reason: str) -> dict[str, Any]:
        record["status"] = "rejected"
        record["reason"] = reason
        return record

    # -- time machine (plan §8, R5) -------------------------------------------------

    async def rewind_last_turn(self) -> bool:
        """Host ``rewind_last_turn``: atomically restore the last turn receipt
        (V1 repos: ONE transaction incl. the turn's ``memory_embeddings``
        delete), drop the receipt (turn-record rewind), reopen collection.
        Returns False when no receipt exists."""
        last = await repos.get_last_turn(self.conn, self.campaign_id)
        if last is None:
            return False
        await repos.restore_turn_snapshot(self.conn, turn_id=last["turn_id"])
        await repos.delete_turn(self.conn, last["turn_id"])
        self._clear_collection()
        await self._set_phase("COLLECTING_ACTIONS")
        await self.sink.emit_snapshot()
        return True

    async def regenerate_last_turn(self) -> bool:
        """Host ``regenerate_last_turn``: same player actions (from the
        receipt), NEW adjudication — restore, drop the receipt, re-run the
        pipeline. The injected LLM client decides what differs (tests script a
        second response to prove it)."""
        last = await repos.get_last_turn(self.conn, self.campaign_id)
        if last is None:
            return False
        stored_actions = [_LockedAction.from_dict(a) for a in last["player_actions"]]
        await repos.restore_turn_snapshot(self.conn, turn_id=last["turn_id"])
        await repos.delete_turn(self.conn, last["turn_id"])
        self._clear_collection()
        await self._adjudicate(locked_actions=stored_actions)
        return True

    # -- long rest (plan §8) ----------------------------------------------------------

    async def long_rest(self) -> clocks_mod.LongRestResult:
        """Host ``trigger_long_rest``: ``clocks.apply_long_rest`` (heals living
        only, world_day+1, morning, fresh weather, ticks+fires clocks) + a
        campfire-dream narration tied to a backstory fact / the secret plot."""
        campaign = await self._campaign()
        if campaign["phase"] not in {"COLLECTING_ACTIONS", "NARRATING"}:
            raise InvalidPhaseError("long rest only allowed while the party is idle")
        result = await clocks_mod.apply_long_rest(self.conn, self.campaign_id, rng=self._weather_rng)

        backstory_fact: str | None = None
        living = await self._living_characters()
        if living:
            dreamer = living[0]
            facts = dreamer.get("backstory_facts") or []
            if facts:
                backstory_fact = str(facts[0])

        dream = await self.llm.generate_narration(
            NarrationContext(
                turn_number=int(campaign["turn_number"]),
                scene_summary="The party makes camp and rests.",
                gm_secret_plot=str(campaign["gm_secret_plot"]),  # SERVER-ONLY
                fired_clock_descriptions=[row["trigger_description"] for row in result.fired],
                dream=True,
                backstory_fact=backstory_fact,
            )
        )
        self._clear_collection()
        await self._set_phase("NARRATING")
        await self._emit_narration(dream, turn_number=int(campaign["turn_number"]))
        await self._set_phase("COLLECTING_ACTIONS")
        await self.sink.emit_snapshot()
        return result


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


async def _party_rows_safe(conn: aiosqlite.Connection, campaign_id: str) -> list[dict[str, Any]]:
    return await repos._fetch_all(
        conn, "SELECT id FROM characters WHERE campaign_id = ?", (campaign_id,)
    )