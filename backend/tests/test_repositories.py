"""V1/M1 gate tests — DB layer: schemas, connection helpers, time-machine receipts.

Covers plan §4A/§4B (schema), §8 time machine (``pre_turn_snapshot_json`` save +
atomic restore, R5) and REVIEW R6 (WAL + busy_timeout + foreign_keys + small
page cache). Every test runs against a throwaway SQLite file under ``tmp_path``
— the real ``data/*.db`` files are never touched.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from app.db import database, repositories as repos

EXPECTED_CAMPAIGN_TABLES = {
    "campaigns",
    "characters",
    "locations",
    "grid_entities",
    "factions",
    "npcs",
    "quests",
    "world_clocks",
    "turns",
    "chapter_summaries",
    "memory_embeddings",
}

EXPECTED_CONTENT_TABLES = {
    "srd_creatures",
    "srd_spells",
    "srd_items",
    "oracle_tables",
    "lore_packs",
    "lore_chunks",
    "lorebook_entries",
}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


async def _campaign_conn(tmp_path):
    return await database.init_campaigns_db(tmp_path / "campaigns.db")


async def _seed_world(conn, *, campaign_id: str = "camp_1") -> None:
    """Minimal but FK-complete campaign world (one row of every mutable table)."""
    await repos.create_campaign(
        conn,
        id=campaign_id,
        room_code="ROOM01",
        title="The Sunken King",
        setting_summary="A flooded port city under a dying moon.",
        gm_secret_plot="PLOT_SENTINEL",
    )
    await repos.create_faction(conn, faction_id="fac_1", campaign_id=campaign_id, name="Blood Guild", goal="Control the docks")
    await repos.create_location(
        conn,
        location_id="loc_1",
        campaign_id=campaign_id,
        name="Cellar Vault",
        region="Dockside",
        description="A flooded cellar.",
        grid_tiles=[{"x": 0, "y": 0, "walkable": True, "revealed": True}],
    )
    await repos.create_character(
        conn,
        character_id="char_1",
        campaign_id=campaign_id,
        player_token="tok_1",
        player_name="Alice",
        name="Kael",
        race="Human",
        char_class="Rogue",
        hp_max=20,
        stats={"STR": 10, "DEX": 16},
    )
    await repos.create_npc(
        conn,
        npc_id="npc_1",
        campaign_id=campaign_id,
        name="Old Maren",
        role="Fence",
        personality="Wary but greedy.",
    )
    await repos.create_grid_entity(
        conn,
        entity_id="ent_1",
        campaign_id=campaign_id,
        location_id="loc_1",
        kind="enemy",
        name="Goblin",
        pos_x=3,
        pos_y=4,
        hp_current=7,
        hp_max=7,
        npc_id=None,
    )
    await repos.create_quest(
        conn,
        quest_id="quest_1",
        campaign_id=campaign_id,
        title="The Coded Map",
        current_stage_id="stage_1",
        stages=[{"stage_id": "stage_1", "title": "Find the map"}],
    )
    await repos.create_world_clock(
        conn,
        clock_id="clock_1",
        campaign_id=campaign_id,
        name="Blood Guild Ritual",
        trigger_description="The ritual completes and the docks flood.",
        segments_total=6,
    )


async def _snapshot_tables(conn, turn_id: int) -> dict:
    turn = await repos.get_turn(conn, turn_id)
    return json.loads(turn["pre_turn_snapshot_json"])["tables"]


# ---------------------------------------------------------------------------
# schema + connection helpers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_campaigns_schema_has_all_plan_tables_and_pragmas(tmp_path):
    conn = await _campaign_conn(tmp_path)
    try:
        cur = await conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        names = {row[0] for row in await cur.fetchall()}
        assert EXPECTED_CAMPAIGN_TABLES <= names

        cur = await conn.execute("PRAGMA journal_mode")
        assert (await cur.fetchone())[0] == "wal"
        cur = await conn.execute("PRAGMA foreign_keys")
        assert (await cur.fetchone())[0] == 1
        cur = await conn.execute("PRAGMA busy_timeout")
        assert (await cur.fetchone())[0] >= 1000
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_content_schema_has_all_plan_tables_and_indexes(tmp_path):
    conn = await database.init_content_db(tmp_path / "content.db")
    try:
        cur = await conn.execute("SELECT name, type FROM sqlite_master")
        entries = {row[0]: row[1] for row in await cur.fetchall()}
        assert EXPECTED_CONTENT_TABLES <= set(entries)
        assert "idx_creatures_cr" in entries and "idx_creatures_type" in entries
        assert "idx_lore_chunks_pack" in entries and "idx_lorebook_pack" in entries
        cur = await conn.execute("PRAGMA journal_mode")
        assert (await cur.fetchone())[0] == "wal"
        cur = await conn.execute("PRAGMA foreign_keys")
        assert (await cur.fetchone())[0] == 1
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_foreign_keys_enforced_on_insert(tmp_path):
    conn = await _campaign_conn(tmp_path)
    try:
        await repos.create_campaign(conn, id="c", room_code="R", title="t", setting_summary="s")
        with pytest.raises(sqlite3.IntegrityError):
            await repos.create_grid_entity(
                conn,
                entity_id="e",
                campaign_id="c",
                location_id="does_not_exist",  # FK violation
                kind="enemy",
                name="X",
                pos_x=0,
                pos_y=0,
                hp_current=1,
                hp_max=1,
            )
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_database_pool_bounded_acquire_release(tmp_path):
    pool = database.DatabasePool(tmp_path / "pooled.db", max_connections=2)
    try:
        async with pool.connection() as conn1:
            cur = await conn1.execute("SELECT 1")
            assert (await cur.fetchone())[0] == 1
        async with pool.connection() as conn2, pool.connection() as conn3:
            assert conn2 is not conn3
        # after release, pool reuse works and stays bounded
        async with pool.connection() as conn4:
            cur = await conn4.execute("SELECT 2")
            assert (await cur.fetchone())[0] == 2
    finally:
        await pool.close()


# ---------------------------------------------------------------------------
# time machine: capture / restore (R5)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_capture_turn_snapshot_stores_receipt(tmp_path):
    conn = await _campaign_conn(tmp_path)
    try:
        await _seed_world(conn)
        turn_id = await repos.capture_turn_snapshot(
            conn, campaign_id="camp_1", turn_number=7, location_id="loc_1",
            player_actions=[{"character_id": "char_1", "text": "search for traps"}],
        )
        turn = await repos.get_turn(conn, turn_id)
        assert turn["turn_id"] == turn_id
        assert turn["turn_number"] == 7
        snap = json.loads(turn["pre_turn_snapshot_json"])
        assert snap["campaign_id"] == "camp_1"
        assert set(snap["tables"]) == set(repos.SNAPSHOT_TABLES)
        assert len(snap["tables"]["characters"]) == 1
        assert snap["tables"]["characters"][0]["hp_current"] == 20
        # player actions are recorded alongside the receipt
        assert json.loads(turn["player_actions_json"])[0]["text"] == "search for traps"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_restore_round_trip_exact_pre_turn_state(tmp_path):
    conn = await _campaign_conn(tmp_path)
    try:
        await _seed_world(conn)
        turn_id = await repos.capture_turn_snapshot(conn, campaign_id="camp_1", turn_number=1)

        # --- the "turn": mutate everything the snapshot covers ---
        await repos.update_character_hp(conn, "char_1", 7)
        await repos.update_character_position(conn, "char_1", 6, 2)
        await repos.update_grid_entity_hp(conn, "ent_1", 0)  # goblin dies
        await repos.update_grid_entity_position(conn, "ent_1", 9, 9)
        await repos.update_npc_disposition(conn, "npc_1", disposition=-30,
                                           player_dispositions={"char_1": -25})
        await repos.update_world_clock(conn, "clock_1", segments_filled=5)
        await repos.update_campaign(conn, "camp_1", world_day=4, time_of_day="dusk", weather="storm")
        await repos.update_quest(conn, "quest_1", status="active", current_stage_id="stage_2")

        # sanity: mutations landed
        char = await repos.get_character(conn, "char_1")
        assert (char["hp_current"], char["pos_x"], char["pos_y"]) == (7, 6, 2)

        # --- rewind ---
        result = await repos.restore_turn_snapshot(conn, turn_id=turn_id)
        assert result["turn_number"] == 1

        char = await repos.get_character(conn, "char_1")
        assert char["hp_current"] == 20 and char["hp_max"] == 20
        assert (char["pos_x"], char["pos_y"]) == (1, 1)  # exact pre-turn coords
        assert char["is_alive"] is True

        ent = await repos.get_grid_entity(conn, "ent_1")
        assert (ent["pos_x"], ent["pos_y"]) == (3, 4)
        assert ent["hp_current"] == 7 and ent["is_alive"] is True

        npc = await repos.get_npc(conn, "npc_1")
        assert npc["disposition"] == 0
        assert npc["player_dispositions"] == {}

        clock = await repos.get_world_clock(conn, "clock_1")
        assert clock["segments_filled"] == 0 and clock["is_triggered"] is False

        camp = await repos.get_campaign(conn, "camp_1")
        assert camp["world_day"] == 1 and camp["time_of_day"] == "morning" and camp["weather"] == "clear"

        quest = await repos.get_quest(conn, "quest_1")
        assert quest["status"] == "available" and quest["current_stage_id"] == "stage_1"

        # raw snapshot equality: re-capture a receipt post-restore and compare
        # normalized table contents byte-for-byte against the original capture
        captured = json.loads(
            (await repos.get_turn(conn, turn_id))["pre_turn_snapshot_json"]
        )["tables"]
        # re-capture a fresh receipt post-restore to compare normalized state
        turn_id2 = await repos.capture_turn_snapshot(conn, campaign_id="camp_1", turn_number=2)
        tables_after = await _snapshot_tables(conn, turn_id2)
        for table in repos.SNAPSHOT_TABLES:
            assert tables_after[table] == captured[table], f"mismatch in {table}"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_restore_deletes_memory_embeddings_for_turn_only(tmp_path):
    conn = await _campaign_conn(tmp_path)
    try:
        await _seed_world(conn)
        turn_id = await repos.capture_turn_snapshot(conn, campaign_id="camp_1", turn_number=5)
        await repos.add_memory_embedding(
            conn, campaign_id="camp_1", source_type="turn", source_id="t5",
            content="Kael picked the lock", embedding=b"\x00\x01", turn_number=5,
        )
        await repos.add_memory_embedding(
            conn, campaign_id="camp_1", source_type="turn", source_id="t6",
            content="A later turn memory", embedding=b"\x02\x03", turn_number=6,
        )
        await repos.add_memory_embedding(
            conn, campaign_id="camp_1", source_type="lore", source_id="l1",
            content="Older lore", embedding=b"\x04", turn_number=3,
        )

        await repos.restore_turn_snapshot(conn, turn_id=turn_id)

        cur = await conn.execute(
            "SELECT source_id FROM memory_embeddings WHERE campaign_id='camp_1' ORDER BY source_id"
        )
        remaining = sorted(row[0] for row in await cur.fetchall())
        assert remaining == ["l1", "t6"]  # turn-5 receipt deleted; others untouched
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_restore_is_atomic_rolls_back_partial_state(tmp_path, monkeypatch):
    """R5: a failure mid-restore must leave the DB exactly as it was (one tx)."""
    conn = await _campaign_conn(tmp_path)
    try:
        await _seed_world(conn)
        turn_id = await repos.capture_turn_snapshot(conn, campaign_id="camp_1", turn_number=1)

        # mutate
        await repos.update_character_hp(conn, "char_1", 3)
        await repos.update_grid_entity_position(conn, "ent_1", 8, 8)

        calls: list[str] = []
        real_restore = repos._restore_table

        async def exploding_restore(conn_, campaign_id, table, rows):
            calls.append(table)
            if table == "grid_entities":
                raise RuntimeError("boom mid-restore")
            await real_restore(conn_, campaign_id, table, rows)

        monkeypatch.setattr(repos, "_restore_table", exploding_restore)
        with pytest.raises(RuntimeError, match="boom mid-restore"):
            await repos.restore_turn_snapshot(conn, turn_id=turn_id)
        assert "characters" in calls  # some tables were restored before the boom

        # rollback: NOTHING changed — the mutated (post-turn) state survives intact
        char = await repos.get_character(conn, "char_1")
        assert char["hp_current"] == 3
        ent = await repos.get_grid_entity(conn, "ent_1")
        assert (ent["pos_x"], ent["pos_y"]) == (8, 8)
        # and the connection is still usable (no dangling transaction)
        assert conn.in_transaction is False
        cur = await conn.execute("SELECT 1")
        assert (await cur.fetchone())[0] == 1
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_restore_unknown_turn_raises(tmp_path):
    conn = await _campaign_conn(tmp_path)
    try:
        with pytest.raises(repos.TurnNotFoundError):
            await repos.restore_turn_snapshot(conn, turn_id=999)
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_restore_ignores_snapshot_keys_outside_schema(tmp_path, monkeypatch):
    """Defense: snapshot JSON columns not in the real table are dropped, not interpolated."""
    conn = await _campaign_conn(tmp_path)
    try:
        await _seed_world(conn)
        turn_id = await repos.capture_turn_snapshot(conn, campaign_id="camp_1", turn_number=1)
        # tamper: inject a bogus column + bogus table into the stored receipt
        cur = await conn.execute(
            "SELECT pre_turn_snapshot_json FROM turns WHERE id = ?", (turn_id,)
        )
        snap = json.loads((await cur.fetchone())[0])
        snap["tables"]["characters"][0]["evil_column"] = "x"
        snap["tables"]["evil_table"] = [{"id": "x"}]
        await conn.execute(
            "UPDATE turns SET pre_turn_snapshot_json = ? WHERE id = ?",
            (json.dumps(snap), turn_id),
        )
        result = await repos.restore_turn_snapshot(conn, turn_id=turn_id)
        assert result["skipped_tables"] == ["evil_table"]
        char = await repos.get_character(conn, "char_1")
        assert char["hp_current"] == 20
    finally:
        await conn.close()


# ---------------------------------------------------------------------------
# CRUD behaviors the state machine (V4) builds on
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hp_and_clock_writes_clamp_defensively(tmp_path):
    conn = await _campaign_conn(tmp_path)
    try:
        await _seed_world(conn)
        await repos.update_character_hp(conn, "char_1", 999)
        char = await repos.get_character(conn, "char_1")
        assert char["hp_current"] == 20  # clamped to hp_max
        await repos.update_character_hp(conn, "char_1", -5)
        char = await repos.get_character(conn, "char_1")
        assert char["hp_current"] == 0 and char["is_alive"] is False

        await repos.update_world_clock(conn, "clock_1", segments_filled=99)
        clock = await repos.get_world_clock(conn, "clock_1")
        # clamp to segments_total; is_triggered is NOT auto-derived (firing is
        # owned by engine/clocks.fire_due_clocks — plan §9).
        assert clock["segments_filled"] == 6 and clock["is_triggered"] is False
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_quest_status_rejected_outside_queststatus_enum(tmp_path):
    conn = await _campaign_conn(tmp_path)
    try:
        await _seed_world(conn)
        with pytest.raises(ValueError):
            await repos.update_quest(conn, "quest_1", status="bogus")
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_campaign_oracle_seeds_alias_is_not_a_write_path(tmp_path):
    """V9 hygiene (V5 flag): ``update_campaign`` has NO ``oracle_seeds``
    friendly alias — the column whitelist raises first, so callers must write
    ``oracle_seeds_json`` directly (the state machine does). Pins the behavior
    that made the old alias block in ``update_campaign`` unreachable."""
    conn = await _campaign_conn(tmp_path)
    try:
        await _seed_world(conn)
        with pytest.raises(ValueError, match="unsupported field"):
            await repos.update_campaign(conn, "camp_1", oracle_seeds={"datasworn_seed": 7})
        # The JSON column remains the single write path.
        await repos.update_campaign(conn, "camp_1", oracle_seeds_json=json.dumps({"datasworn_seed": 7}))
        camp = await repos.get_campaign(conn, "camp_1")
        assert camp["oracle_seeds"] == {"datasworn_seed": 7}
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_inventory_add_merges_and_remove_checks_ownership(tmp_path):
    conn = await _campaign_conn(tmp_path)
    try:
        await _seed_world(conn)
        await repos.add_inventory_item(conn, "char_1", "Potion of Healing", qty=2)
        await repos.add_inventory_item(conn, "char_1", "Potion of Healing", qty=1)  # merges
        char = await repos.get_character(conn, "char_1")
        inv = {item["name"]: item["qty"] for item in char["inventory"]}
        assert inv == {"Potion of Healing": 3}

        assert await repos.remove_inventory_item(conn, "char_1", "Potion of Healing", 2) is True
        char = await repos.get_character(conn, "char_1")
        inv = {item["name"]: item["qty"] for item in char["inventory"]}
        assert inv == {"Potion of Healing": 1}

        assert await repos.remove_inventory_item(conn, "char_1", "Luckstone", 1) is False
        assert await repos.remove_inventory_item(conn, "char_1", "Potion of Healing", 5) is False
        char = await repos.get_character(conn, "char_1")
        assert len(char["inventory"]) == 1  # untouched after failed removals
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_npc_disposition_per_player_roundtrip(tmp_path):
    conn = await _campaign_conn(tmp_path)
    try:
        await _seed_world(conn)
        await repos.update_npc_disposition(
            conn, "npc_1", disposition=10, player_dispositions={"char_1": 40, "char_2": -5}
        )
        npc = await repos.get_npc(conn, "npc_1")
        assert npc["disposition"] == 10
        assert npc["player_dispositions"] == {"char_1": 40, "char_2": -5}
        # known facts persist (new_fact target)
        await repos.update_npc_disposition(conn, "npc_1", add_known_fact="Caught Kael picking the lock")
        npc = await repos.get_npc(conn, "npc_1")
        assert "Caught Kael picking the lock" in npc["known_facts"]
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_turn_helpers_last_list_delete(tmp_path):
    conn = await _campaign_conn(tmp_path)
    try:
        await _seed_world(conn)
        t1 = await repos.capture_turn_snapshot(conn, campaign_id="camp_1", turn_number=1)
        t2 = await repos.capture_turn_snapshot(conn, campaign_id="camp_1", turn_number=2)
        await repos.update_turn_record(conn, t2, gm_narration="The goblin hisses...",
                                       mutations=[{"type": "hp_delta", "target_id": "char_1", "delta": -3}])
        last = await repos.get_last_turn(conn, "camp_1")
        assert last["turn_id"] == t2
        assert last["gm_narration"] == "The goblin hisses..."
        assert len(last["mutations"]) == 1
        turns = await repos.list_turns(conn, "camp_1", limit=10)
        assert [t["turn_id"] for t in turns] == [t1, t2]
        await repos.delete_turn(conn, t1)
        turns = await repos.list_turns(conn, "camp_1", limit=10)
        assert [t["turn_id"] for t in turns] == [t2]
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_public_getter_keys_match_snapshot_builder(tmp_path):
    """The ws/snapshot.py whitelist builder consumes repo dicts — keys must line up."""
    conn = await _campaign_conn(tmp_path)
    try:
        await _seed_world(conn)
        char = await repos.get_character(conn, "char_1")
        for key in ("character_id", "name", "player_name", "race", "char_class", "level",
                    "hp_current", "hp_max", "armor_class", "pos_x", "pos_y", "stats",
                    "token_color", "sprite_id", "portrait_id", "conditions", "is_alive"):
            assert key in char, f"missing {key}"
        ent = await repos.get_grid_entity(conn, "ent_1")
        for key in ("entity_id", "name", "kind", "x", "y", "hp_current", "hp_max",
                    "sprite_id", "is_hostile", "is_alive", "is_hidden"):
            assert key in ent, f"missing {key}"
        clock = await repos.get_world_clock(conn, "clock_1")
        for key in ("clock_id", "name", "segments_filled", "segments_total", "is_triggered"):
            assert key in clock, f"missing {key}"
        quest = await repos.get_quest(conn, "quest_1")
        for key in ("quest_id", "title", "quest_type", "status", "current_stage_id"):
            assert key in quest, f"missing {key}"
        camp = await repos.get_campaign(conn, "camp_1")
        for key in ("room_code", "title", "setting_summary", "tone", "world_day",
                    "time_of_day", "weather", "phase", "turn_number"):
            assert key in camp, f"missing {key}"
        loc = await repos.get_location(conn, "loc_1")
        for key in ("location_id", "name", "biome", "mood", "backdrop_id"):
            assert key in loc, f"missing {key}"
    finally:
        await conn.close()