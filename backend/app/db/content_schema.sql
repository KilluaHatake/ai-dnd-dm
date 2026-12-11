-- Content/reference schema (plan §4B) — `data/content.db`.
-- Reusable module data (SRD cache, oracle tables, lore packs) split from
-- runtime saves so content packs can be updated without touching campaigns.
-- Populated by V3 (content_packs/); V1/M1 only creates the schema.
-- WAL + foreign_keys=ON applied per connection in app/db/database.py.

CREATE TABLE IF NOT EXISTS srd_creatures (
    slug TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    source_doc TEXT NOT NULL,
    creature_type TEXT NOT NULL,
    size TEXT NOT NULL,
    cr REAL NOT NULL,
    ac INTEGER NOT NULL,
    hp INTEGER NOT NULL,
    speed_json TEXT NOT NULL,
    stats_json TEXT NOT NULL,
    actions_json TEXT NOT NULL,
    environment_tags_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_creatures_cr ON srd_creatures(cr);
CREATE INDEX IF NOT EXISTS idx_creatures_type ON srd_creatures(creature_type);

CREATE TABLE IF NOT EXISTS srd_spells (
    slug TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    level INTEGER NOT NULL,
    school TEXT NOT NULL,
    casting_time TEXT NOT NULL,
    range_text TEXT NOT NULL,
    duration TEXT NOT NULL,
    classes_json TEXT NOT NULL,
    description TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS srd_items (
    slug TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    rarity TEXT NOT NULL DEFAULT 'common',
    properties_json TEXT NOT NULL,
    description TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oracle_tables (
    id TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    name TEXT NOT NULL,
    entries_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lore_packs (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    source_filename TEXT NOT NULL,
    pack_type TEXT NOT NULL,                         -- 'adventure_module' | 'setting_bible' | 'sillytavern_lorebook'
    summary TEXT NOT NULL,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    ingested_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lore_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lore_pack_id TEXT NOT NULL REFERENCES lore_packs(id) ON DELETE CASCADE,
    section_heading TEXT NOT NULL DEFAULT '',
    chunk_index INTEGER NOT NULL,
    content TEXT NOT NULL,
    embedding BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lore_chunks_pack ON lore_chunks(lore_pack_id);

CREATE TABLE IF NOT EXISTS lorebook_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lore_pack_id TEXT NOT NULL REFERENCES lore_packs(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    keywords_json TEXT NOT NULL,                     -- Exact trigger keywords/aliases ["Ashrot","Blood Guild"]
    content TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 10,
    always_active INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_lorebook_pack ON lorebook_entries(lore_pack_id);