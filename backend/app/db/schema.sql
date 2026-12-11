-- Campaign state schema (plan §4A) — `data/campaigns.db`.
-- Runtime saves only; reusable reference data lives in content_schema.sql.
-- Both DBs run SQLite in WAL mode with PRAGMA foreign_keys=ON (applied per
-- connection in app/db/database.py, R6).
--
-- V1 deviations from the plan listing (both additive, flagged in PROGRESS/Notes):
--   * campaigns.host_token_hash — OQ1 (docs/contract-freeze.md §Risks): the
--     frozen auth handshake needs a server-side host credential; V1 adds the
--     column (nullable) so V4 can store a hash without a migration.
--   * quests.status CHECK constraint — contract-freeze.md §Risks: "QuestStatus
--     values must be kept in sync with V1's quests.status CHECK constraint".
--     Values mirror app.ws.protocol.QuestStatus (frozen).

CREATE TABLE IF NOT EXISTS campaigns (
    id TEXT PRIMARY KEY,
    room_code TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    setting_summary TEXT NOT NULL,
    gm_secret_plot TEXT NOT NULL DEFAULT '',         -- SERVER-ONLY: hidden overarching twist/conspiracy
    tone TEXT NOT NULL DEFAULT 'heroic_fantasy',
    lore_pack_id TEXT,
    oracle_seeds_json TEXT NOT NULL DEFAULT '{}',
    world_day INTEGER NOT NULL DEFAULT 1,            -- Living story clock
    time_of_day TEXT NOT NULL DEFAULT 'morning',     -- 'morning' | 'afternoon' | 'dusk' | 'midnight'
    weather TEXT NOT NULL DEFAULT 'clear',           -- 'clear' | 'rain' | 'fog' | 'storm' | 'snow'
    pending_director_note TEXT NOT NULL DEFAULT '',  -- One-turn private OOC Host nudge (cleared after use)
    current_phase TEXT NOT NULL DEFAULT 'LOBBY',
    current_turn INTEGER NOT NULL DEFAULT 0,
    current_location_id TEXT,
    narrate_player_actions INTEGER NOT NULL DEFAULT 1,
    host_token_hash TEXT,                            -- V1/OQ1: server-only host credential hash (nullable pre-V4)
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS characters (
    id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    player_token TEXT NOT NULL,
    player_name TEXT NOT NULL,
    name TEXT NOT NULL,
    race TEXT NOT NULL,
    char_class TEXT NOT NULL,
    level INTEGER NOT NULL DEFAULT 1,
    hp_current INTEGER NOT NULL,
    hp_max INTEGER NOT NULL,
    armor_class INTEGER NOT NULL DEFAULT 12,
    pos_x INTEGER NOT NULL DEFAULT 1,
    pos_y INTEGER NOT NULL DEFAULT 1,
    move_range INTEGER NOT NULL DEFAULT 4,
    stats_json TEXT NOT NULL,
    abilities_json TEXT NOT NULL,
    inventory_json TEXT NOT NULL,
    conditions_json TEXT NOT NULL DEFAULT '[]',
    backstory_facts_json TEXT NOT NULL DEFAULT '[]',
    voice_id TEXT NOT NULL,
    sprite_id TEXT NOT NULL DEFAULT 'hero_knight',
    portrait_id TEXT NOT NULL DEFAULT 'portrait_fighter',
    token_color TEXT NOT NULL DEFAULT '#3b82f6',
    is_alive INTEGER NOT NULL DEFAULT 1,
    UNIQUE(campaign_id, player_token)
);

CREATE TABLE IF NOT EXISTS locations (
    id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    region TEXT NOT NULL,
    biome TEXT NOT NULL DEFAULT 'dungeon',
    mood TEXT NOT NULL DEFAULT 'calm',
    backdrop_id TEXT NOT NULL DEFAULT 'dungeon_corridor_tense',
    description TEXT NOT NULL,
    connected_location_ids_json TEXT NOT NULL DEFAULT '[]',
    grid_width INTEGER NOT NULL DEFAULT 10,
    grid_height INTEGER NOT NULL DEFAULT 10,
    grid_tiles_json TEXT NOT NULL DEFAULT '[]',      -- tile shape owned by engine/grid.py (V2/M2)
    interactables_json TEXT NOT NULL DEFAULT '[]',
    state_flags_json TEXT NOT NULL DEFAULT '{}',
    discovered INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS grid_entities (
    id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    location_id TEXT NOT NULL REFERENCES locations(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,                              -- 'enemy' | 'npc'
    srd_slug TEXT,
    npc_id TEXT REFERENCES npcs(id) ON DELETE SET NULL,
    name TEXT NOT NULL,
    sprite_id TEXT NOT NULL DEFAULT 'monster_goblin',
    pos_x INTEGER NOT NULL,
    pos_y INTEGER NOT NULL,
    hp_current INTEGER NOT NULL,
    hp_max INTEGER NOT NULL,
    armor_class INTEGER NOT NULL DEFAULT 12,
    is_hostile INTEGER NOT NULL DEFAULT 1,
    is_hidden INTEGER NOT NULL DEFAULT 0,
    is_alive INTEGER NOT NULL DEFAULT 1,             -- dead entities lose grid collision (plan §9)
    conditions_json TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS factions (
    id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    goal TEXT NOT NULL,
    reputation INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS npcs (
    id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    faction_id TEXT REFERENCES factions(id) ON DELETE SET NULL,
    location_id TEXT REFERENCES locations(id) ON DELETE SET NULL,
    disposition INTEGER NOT NULL DEFAULT 0,          -- Overall party baseline (-100 to +100)
    player_dispositions_json TEXT NOT NULL DEFAULT '{}', -- Per-character feelings: {"char_1": 40, "char_2": -25}
    is_alive INTEGER NOT NULL DEFAULT 1,
    personality TEXT NOT NULL,
    secrets_json TEXT NOT NULL DEFAULT '[]',         -- GM-facing, server-only (R3 family)
    known_facts_json TEXT NOT NULL DEFAULT '[]',
    voice_id TEXT NOT NULL,
    portrait_id TEXT NOT NULL DEFAULT 'portrait_merchant'
);

CREATE TABLE IF NOT EXISTS quests (
    id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    quest_type TEXT NOT NULL DEFAULT 'side',
    -- Mirrors frozen app.ws.protocol.QuestStatus (contract-freeze §Risks).
    status TEXT NOT NULL DEFAULT 'available'
        CHECK (status IN ('available', 'active', 'completed', 'failed')),
    current_stage_id TEXT NOT NULL,
    stages_json TEXT NOT NULL,
    rewards_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS world_clocks (
    id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    faction_id TEXT REFERENCES factions(id) ON DELETE SET NULL,
    segments_filled INTEGER NOT NULL DEFAULT 0,
    segments_total INTEGER NOT NULL DEFAULT 6,
    trigger_description TEXT NOT NULL,               -- GM-facing: Pass 2 injection only (plan §9)
    is_triggered INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    turn_number INTEGER NOT NULL,
    location_id TEXT,
    pre_turn_snapshot_json TEXT NOT NULL DEFAULT '{}', -- Receipt for atomic Rewind / Regenerate
    player_actions_json TEXT NOT NULL,
    dice_rolls_json TEXT NOT NULL DEFAULT '[]',
    mutations_json TEXT NOT NULL DEFAULT '[]',
    gm_narration TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chapter_summaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    start_turn INTEGER NOT NULL,
    end_turn INTEGER NOT NULL,
    summary_text TEXT NOT NULL,
    key_consequences_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_embeddings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    source_type TEXT NOT NULL,
    source_id TEXT NOT NULL,
    entity_tags_json TEXT NOT NULL DEFAULT '[]',
    content TEXT NOT NULL,
    embedding BLOB NOT NULL,
    turn_number INTEGER NOT NULL
);

-- V1 operational indexes (additive; plan §4A lists none for campaigns.db).
-- Hot paths: "latest turn(s) of a campaign" (time machine + memory window) and
-- "entities of the active location" (grid/occupancy per turn).
CREATE INDEX IF NOT EXISTS idx_turns_campaign ON turns(campaign_id, turn_number);
CREATE INDEX IF NOT EXISTS idx_grid_entities_location ON grid_entities(location_id);
CREATE INDEX IF NOT EXISTS idx_memory_embeddings_turn ON memory_embeddings(campaign_id, turn_number);