"""Whitelist builder for ``state_snapshot`` — the structural R3 guard (decision D7).

``build_state_snapshot`` copies NAMED safe columns out of repository row
Mappings into the frozen WS models. It never splats a row (``**row``), never
reads GM-facing columns (``gm_secret_plot``, ``pending_director_note``,
``oracle_seeds_json``, ``world_clocks.trigger_description``, ...) and parses no
JSON itself — the V4 repository hands back already-parsed structures (e.g.
``stats`` dicts, ``conditions`` lists, tile rows).

``StateSnapshotMessage`` is ``extra="forbid"``, so even an accidental splat
somewhere else raises loudly instead of leaking. Non-leakage is proven by
``backend/tests/test_snapshot_leak.py`` (sentinel test).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.ws.protocol import (
    ActiveLocation,
    CampaignPublicState,
    GridEntityPublic,
    GridSnapshot,
    GridTile,
    InteractablePublic,
    PartyMemberHUD,
    QuestPublic,
    StateSnapshotMessage,
    WorldClockPublic,
)


def build_state_snapshot(
    *,
    campaign: Mapping[str, Any],
    location: Mapping[str, Any] | None,
    grid_tiles: Sequence[Mapping[str, Any]],
    grid_entities: Sequence[Mapping[str, Any]],
    interactables: Sequence[Mapping[str, Any]],
    characters: Sequence[Mapping[str, Any]],
    quests: Sequence[Mapping[str, Any]],
    world_clocks: Sequence[Mapping[str, Any]],
) -> StateSnapshotMessage:
    """Assemble the player-safe ``state_snapshot`` from repository rows.

    Every column is extracted by name (whitelist); anything not listed below is
    structurally incapable of reaching the wire. ``location``/``grid`` may be
    empty pre-``WORLD_GEN`` (pass ``location=None`` and empty sequences).
    """
    campaign_public = CampaignPublicState(
        room_code=campaign["room_code"],
        title=campaign["title"],
        setting_summary=campaign["setting_summary"],
        tone=campaign["tone"],
        world_day=campaign["world_day"],
        time_of_day=campaign["time_of_day"],
        weather=campaign["weather"],
        phase=campaign["phase"],
        turn_number=campaign["turn_number"],
    )

    location_public: ActiveLocation | None = None
    if location is not None:
        location_public = ActiveLocation(
            location_id=location["location_id"],
            name=location["name"],
            biome=location["biome"],
            mood=location["mood"],
            backdrop_id=location["backdrop_id"],
        )

    # Pre-WORLD_GEN: no grid rows at all -> grid is null on the wire (design: the
    # snapshot must stay constructible before worldgen produced anything).
    grid_public: GridSnapshot | None = None
    if grid_tiles or grid_entities or interactables:
        grid_public = GridSnapshot(
            tiles=[
                GridTile(x=t["x"], y=t["y"], walkable=t["walkable"], revealed=t["revealed"])
                for t in grid_tiles
            ],
            entities=[
                GridEntityPublic(
                    entity_id=e["entity_id"],
                    name=e["name"],
                    kind=e["kind"],
                    x=e["x"],
                    y=e["y"],
                    hp_current=e["hp_current"],
                    hp_max=e["hp_max"],
                    sprite_id=e["sprite_id"],
                    is_hostile=e["is_hostile"],
                    is_alive=e["is_alive"],
                    is_hidden=e["is_hidden"],
                )
                for e in grid_entities
            ],
            interactables=[
                InteractablePublic(
                    interactable_id=i["interactable_id"],
                    name=i["name"],
                    state=i["state"],
                    x=i["x"],
                    y=i["y"],
                )
                for i in interactables
            ],
        )

    party = [
        PartyMemberHUD(
            character_id=c["character_id"],
            name=c["name"],
            player_name=c["player_name"],
            race=c["race"],
            char_class=c["char_class"],
            level=c["level"],
            hp_current=c["hp_current"],
            hp_max=c["hp_max"],
            armor_class=c["armor_class"],
            pos_x=c["pos_x"],
            pos_y=c["pos_y"],
            stats=c["stats"],  # parsed dict from the V4 repo; validated into AbilityScores
            token_color=c["token_color"],
            sprite_id=c["sprite_id"],
            portrait_id=c["portrait_id"],
            conditions=c["conditions"],
            is_alive=c["is_alive"],
        )
        for c in characters
    ]

    quests_public = [
        QuestPublic(
            quest_id=q["quest_id"],
            title=q["title"],
            quest_type=q["quest_type"],
            status=q["status"],
            current_stage_id=q["current_stage_id"],
        )
        for q in quests
    ]

    # NOTE: world_clocks.trigger_description is deliberately NOT read (GM-facing;
    # injected into Pass 2 only when a clock fires — plan §9).
    clocks_public = [
        WorldClockPublic(
            clock_id=w["clock_id"],
            name=w["name"],
            segments_filled=w["segments_filled"],
            segments_total=w["segments_total"],
            is_triggered=w["is_triggered"],
        )
        for w in world_clocks
    ]

    return StateSnapshotMessage(
        campaign=campaign_public,
        location=location_public,
        grid=grid_public,
        party=party,
        quests=quests_public,
        world_clocks=clocks_public,
    )


def filter_snapshot_for_player(snap: StateSnapshotMessage) -> StateSnapshotMessage:
    """Per-recipient player copy: drop ``is_hidden`` entities (decision D7 /
    GridUpdateMessage docstring). The host TV may receive the unfiltered
    snapshot; tiles and interactables are identical for everyone."""
    if snap.grid is None:
        return snap
    visible_grid = GridSnapshot(
        tiles=snap.grid.tiles,
        entities=[e for e in snap.grid.entities if not e.is_hidden],
        interactables=snap.grid.interactables,
    )
    return snap.model_copy(update={"grid": visible_grid})
