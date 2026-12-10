# Local-AI Multiplayer D&D Engine — Complete Architectural & Implementation Plan

This blueprint specifies an end-to-end, locally hosted, voice-enabled multiplayer tabletop RPG inspired by the phone-controller & grid-movement flow of DungeonBox, combined with the best living-world, memory, and pacing mechanics from modern AI roleplay engines (SillyTavern/SillyBunny, Front Porch AI, and Marinara-Engine).

It is written to be handed directly to an AI coding agent (Antigravity, Pi Coding Agent, or a local LLM) to implement from scratch without architectural ambiguity.

---

## 1. System Overview & Non-Negotiable Design Invariants

### Core Philosophy: Separate Truth from Prose
Naive AI RPGs fail because they treat the LLM's context window as the game database, causing forgotten NPCs, hallucinated HP, broken spatial movement, repetitive tavern clichés, and zero long-term consequences. This system enforces strict separation of concerns:

1. **Deterministic Server Owns State, Grid & Time Machine**: SQLite is the single source of truth for HP, stats, inventory, locations, 2D tile grids, fog of war, enemy positions, per-player NPC dispositions, quest stages, world time/weather, and world clocks. Every turn saves a pre-turn snapshot ("receipt") so the Host can cleanly rewind or regenerate a bad turn without corrupting state.
2. **Two-Pass Turn Resolution + Hidden GM Secret Plot**: Every round separates mechanical adjudication (Pass 1: strict JSON) from creative storytelling (Pass 2: streamed narrative with speaker tags). A server-only `gm_secret_plot` (never sent to client browsers) guides long-term foreshadowing and endgame twists.
3. **Interactive Mobile Grid + Freeform Voice/Text**: Each player sees a touch-friendly 2D grid on their phone showing party positions, fog of war, visible items, doors, NPCs, and enemies. Players tap a tile to move, pick contextual actions (or speak/type custom intent), and the server validates pathing and proximity triggers deterministically.
4. **Zero Live Image Generation (Pre-Built Visuals + PixiJS Stage)**: On a single-GPU host (e.g., Radeon RX 9070 XT 16 GB VRAM + Ryzen 7 9700X CPU on CachyOS Linux), **never swap out the 35B LLM to generate images mid-session**. Pre-generate static biome backdrops and portraits in bulk offline with ComfyUI, pair them with open-source animated sprite sheets (0x72 DungeonTileset II / LPC) via `assets/manifest.json`, and drive live movement, torchlight, weather overlays (rain/fog/night tint), and spell/combat VFX in the Host/TV browser with PixiJS.
5. **Hybrid Memory (Keyword Lorebooks + ONNX Vector RAG)**: Combine deterministic SillyTavern-style keyword-triggered Lorebooks (so exact nouns/factions/artifacts never miss) with local CPU ONNX semantic RAG (for fuzzy past events and ingested Markdown/PDF modules).
6. **Zero VRAM Contention**: The **GPU is reserved exclusively for the local LLM** (`Strata` / `llama.cpp` / `llama-swap`). Speech-to-Text (`whisper.cpp`), Text-to-Speech (`Kokoro-82M`), and embeddings (`ONNX`) run on CPU.
7. **Zero-Install Mobile Clients & LAN HTTPS**: Players join via QR code or 4-letter room code over LAN (or Tailscale). The server runs local TLS (`mkcert` or Tailscale HTTPS) so mobile browsers permit microphone access.
8. **Two-Way Voice Streaming**: Both GM/NPC narration and player actions are voice-enabled. Narration streams sentence-by-sentence into Kokoro TTS so audio begins within 2–3 seconds.

---

## 2. Target Runtime Stack & Port Allocation

| Component | Technology | Compute | Default Port | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| **Game Server** | Python 3.12 + FastAPI + `uvicorn` + WebSockets | CPU | `8000` (HTTPS) | Turn state machine, Grid/BFS, Lorebooks, SQLite, RAG, WS broker |
| **Frontend (Host + Mobile)** | Vite + React + TypeScript + Tailwind CSS + **PixiJS** | Browser | Served by FastAPI (prod) / `5173` (dev) | Animated TV Host stage + Mobile grid & voice PWA |
| **Local LLM GM** | `Strata` / `llama-swap` (`qwen4-35b-a3b-ud-q4_k_xl`) | GPU (RX 9070 XT) | `9999` | OpenAI-compatible `/v1/chat/completions` |
| **Voice Input (STT)** | `whisper.cpp` (`whisper-server`, `distil-large-v3` or `large-v3-turbo`) | CPU (9700X) | `8082` | Fast local transcription of player voice clips |
| **Voice Output (TTS)** | `Kokoro-FastAPI` (Kokoro-82M ONNX) | CPU (9700X) | `8880` | OpenAI-compatible `/v1/audio/speech` multi-voice |
| **Embeddings (RAG)** | `fastembed` or `onnxruntime` (`BAAI/bge-small-en-v1.5`) | CPU (9700X) | In-process | Local vector search for campaign memory & lore packs |
| **Database** | SQLite 3 (WAL mode) + `aiosqlite` | Disk/CPU | Local files | `campaigns.db` (live state) + `content.db` (SRD/oracles/lore) |
| **Visual Assets (Offline)** | ComfyUI bulk `.webp` backdrops/portraits + 0x72/LPC sprites + Game-icons SVGs | Static files | Served via `/assets/` | Zero runtime GPU cost; instant crossfades & 60 FPS Canvas VFX |
| **Optional Lore Fetcher** | Local `SearXNG` (`http://127.0.0.1:8081`) | CPU | `8081` | One-time Session-Zero setting/wiki import (offline during play) |

### Environment Configuration (`.env.example`)

```env
# Server & Network
HOST=0.0.0.0
PORT=8000
SSL_CERTFILE=./certs/lan-cert.pem
SSL_KEYFILE=./certs/lan-key.pem
DB_PATH=./data/campaigns.db
CONTENT_DB_PATH=./data/content.db
LORE_PACKS_DIR=./content_packs/modules

# Local LLM (OpenAI-compatible endpoint)
LLM_BASE_URL=http://127.0.0.1:9999/v1
LLM_API_KEY=local-no-key
LLM_MODEL=qwen4-35b-a3b-ud-q4_k_xl
LLM_ADJUDICATOR_THINKING=low
LLM_NARRATOR_THINKING=none
LLM_WORLDGEN_THINKING=high
LLM_TIMEOUT_SECONDS=120

# Local Voice Services (CPU)
STT_URL=http://127.0.0.1:8082/inference
TTS_URL=http://127.0.0.1:8880/v1/audio/speech
TTS_GM_VOICE=am_adam
TTS_DEFAULT_NPC_VOICES=af_bella,am_michael,bf_emma,bm_george,af_sarah
TTS_PLAYER_VOICES=am_fenrir,af_nova,bm_lewis,bf_alice

# Content Packs & External Seed Sources (Sync-Time Only)
OPEN5E_API_BASE=https://api.open5e.com/v2
DATASWORN_DIR=./content_packs/oracles/datasworn
SEARXNG_URL=http://127.0.0.1:8081

# Grid & Memory Budgets
DEFAULT_GRID_WIDTH=10
DEFAULT_GRID_HEIGHT=10
DEFAULT_VISION_RADIUS=2
ACTIVE_TURN_HISTORY_COUNT=10
LOREBOOK_SCAN_DEPTH=3
RAG_TOP_K=5
LORE_RAG_TOP_K=3
SUMMARY_INTERVAL_TURNS=10
```

---

## 3. Repository & Directory Structure

Scaffold the project using this exact monorepo layout:

```text
local-ai-dnd/
├── .env.example
├── README.md
├── scripts/
│   ├── setup_certs.sh              # Generates LAN HTTPS cert via mkcert
│   ├── sync_content_packs.py       # CLI: fetches Open5e SRD + Datasworn JSON -> content.db
│   ├── ingest_module.py            # CLI: ingests .md/.pdf modules & SillyTavern Lorebook .json
│   ├── start_voice_services.sh     # Launches whisper-server + Kokoro-FastAPI on CPU
│   └── dev_start.sh                # Starts FastAPI backend + Vite dev server
├── data/                           # Git-ignored runtime storage (campaigns.db, content.db)
├── content_packs/                  # Local static & user-supplied RPG data
│   ├── oracles/
│   │   ├── datasworn/              # Cached CC-BY-4.0 Ironsworn & Delve JSON oracle tables
│   │   └── custom_tables.json      # Optional user-authored tavern/rumor/trap tables
│   └── modules/                    # User-dropped .md / .pdf modules & SillyTavern Lorebook .json
├── backend/
│   ├── pyproject.toml
│   ├── app/
│   │   ├── main.py                 # FastAPI app, static mount, WS router, lifespan
│   │   ├── config.py               # Pydantic Settings loader from .env
│   │   ├── db/
│   │   │   ├── schema.sql          # Campaign state, grid, snapshots & memory (campaigns.db)
│   │   │   ├── content_schema.sql  # SRD, Oracles, Lorebooks & Lore Chunks (content.db)
│   │   │   ├── database.py         # Async SQLite connection pools (campaigns + content)
│   │   │   └── repositories.py     # Typed CRUD + atomic turn snapshot/rollback
│   │   ├── content/
│   │   │   ├── srd_sync.py         # Fetches & normalizes Open5e v2 creatures/spells/items
│   │   │   ├── srd_lookup.py       # Fast offline CR/tag/name queries for encounters & loot
│   │   │   ├── oracles.py          # Datasworn JSON loader & weighted random seed roller
│   │   │   ├── lorebook.py         # SillyTavern/Marinara World Info parser + keyword scanner
│   │   │   ├── module_ingest.py    # Markdown, PDF (pypdf) & Lorebook .json ingester
│   │   │   └── lore_retriever.py   # Hybrid keyword Lorebook + ONNX semantic search
│   │   ├── engine/
│   │   │   ├── state_machine.py    # Strict turn phase transitions, Long Rest dreams, rewind
│   │   │   ├── grid.py             # Procedural room/grid generator, BFS pathing, FoW, triggers
│   │   │   ├── rules.py            # Dice math, skill modifiers, mutation validation
│   │   │   ├── clocks.py           # World clock ticking, story time/weather progression
│   │   │   └── memory.py           # 3-tier memory + Keyword Lorebook + ONNX RAG builder
│   │   ├── ai/
│   │   │   ├── llm_client.py       # Async OpenAI-compatible client (streaming + JSON mode)
│   │   │   ├── prompts.py          # Prompt templates (WorldGen, Pass 1, Pass 2, Dreams, Summary)
│   │   │   ├── schemas.py          # Pydantic schemas for LLM JSON outputs
│   │   │   └── worldgen.py         # Multi-step Session-Zero generator (Oracle + SRD + Secret Plot)
│   │   ├── voice/
│   │   │   ├── stt.py              # WebM/Opus -> 16kHz WAV conversion + whisper.cpp call
│   │   │   ├── tts.py              # Sentence splitter, [SPEAKER] parser, Kokoro streamer
│   │   │   └── voices.py           # Deterministic voice assignment for GM, NPCs, Players
│   │   └── ws/
│   │       ├── hub.py              # Room connection manager (host sockets + player sockets)
│   │       └── protocol.py         # Typed WS message envelopes (C2S and S2C)
│   └── tests/
│       ├── test_rules.py
│       ├── test_grid.py
│       ├── test_state_machine.py
│       ├── test_content_packs.py
│       ├── test_memory.py
│       └── test_tts_parser.py
└── frontend/
    ├── package.json
    ├── vite.config.ts
    ├── index.html
    ├── public/
    │   └── assets/
    │       ├── manifest.json       # Maps biomes -> backdrops, classes/monsters -> sprites, icons
    │       ├── backdrops/          # Pre-generated ComfyUI 16:9 .webp scene backdrops
    │       ├── portraits/          # Pre-generated ComfyUI .webp hero & NPC portraits
    │       ├── sprites/            # 0x72 DungeonTileset II / LPC PNG sprite sheets
    │       └── icons/              # Game-icons.net SVGs for spells, loot, action buttons
    └── src/
        ├── App.tsx                 # Routes: /, /host/:code, /play/:code
        ├── types/protocol.ts       # Shared TS types mirroring backend ws/protocol.py
        ├── visual/
        │   ├── assetLoader.ts      # Loads manifest.json + graceful procedural SVG fallback
        │   ├── spriteAnimator.ts   # 4-frame idle/run/attack sprite sheet slicer & tweening
        │   └── vfxEngine.ts        # PixiJS particles (fire/ice/heal/slash), weather & time overlays
        ├── hooks/
        │   ├── useGameSocket.ts    # Reconnecting WebSocket + state store
        │   ├── useAudioQueue.ts    # Sequential Web Audio / HTMLAudio player for TTS chunks
        │   └── useVoiceRecorder.ts # MediaRecorder hold-to-talk hook (Opus/WebM)
        ├── pages/
        │   ├── LandingPage.tsx     # Create Campaign (pick Lore Pack/Oracles) or Join Room
        │   ├── HostScreen.tsx      # TV layout: ComfyUI Backdrop + PixiJS Stage + Subtitles + HUD
        │   └── PlayerScreen.tsx    # Mobile layout: Interactive Grid, Action Sheet, Mic/Dice, Tabs
        └── components/
            ├── HostCanvasStage.tsx # PixiJS animated 2D grid, sprites, torchlight FoW, weather, VFX
            ├── HostDirectorDrawer.tsx # Collapsible private Host controls (Rewind, OOC Nudge, Long Rest)
            ├── GridMap.tsx         # Lightweight mobile touch grid (FoW, tokens, reachable tiles)
            ├── TileActionSheet.tsx # Context popup when tapping an item, door, NPC, or enemy tile
            ├── DiceRoller.tsx      # Interactive d20 roll button + animated result display
            ├── CharacterSheet.tsx  # Stats, HP, Abilities, Inventory, Conditions, Portrait
            ├── QuestClockPanel.tsx # Visual segmented progress circles for World Clocks
            └── ActionInputBar.tsx  # Hold-to-talk mic + transcript confirm + text fallback
```

---

## 4. Database Schemas

Split runtime campaign saves (`campaigns.db`) from reusable reference/module data (`content.db`) so content packs can be updated without touching active saves. Both run SQLite 3 in `WAL` mode with `PRAGMA foreign_keys = ON;`.

### 4A. Campaign State, Grid & Time-Machine Schema (`backend/app/db/schema.sql`)

```sql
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
    grid_tiles_json TEXT NOT NULL DEFAULT '[]',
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
    is_alive INTEGER NOT NULL DEFAULT 1,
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
    secrets_json TEXT NOT NULL DEFAULT '[]',
    known_facts_json TEXT NOT NULL DEFAULT '[]',
    voice_id TEXT NOT NULL,
    portrait_id TEXT NOT NULL DEFAULT 'portrait_merchant'
);

CREATE TABLE IF NOT EXISTS quests (
    id TEXT PRIMARY KEY,
    campaign_id TEXT NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    quest_type TEXT NOT NULL DEFAULT 'side',
    status TEXT NOT NULL DEFAULT 'available',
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
    trigger_description TEXT NOT NULL,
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
```

### 4B. Content Packs, Lorebooks & Reference Schema (`backend/app/db/content_schema.sql`)

```sql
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
```

---

## 5. Visual Asset Manifest & PixiJS Stage Architecture

### 5A. Static Asset Manifest (`frontend/public/assets/manifest.json`)
All artwork is resolved through a single JSON manifest so swapping ComfyUI backdrops or upgrading 0x72 sprites to LPC sheets requires zero code changes.

- **`backdrops`**: Maps the 25 pre-generated ComfyUI 16:9 `.webp` scenes (`tavern_calm`, `dungeon_corridor_tense`, `ruins_boss`, etc.).
- **`portraits`**: Maps the 25 pre-generated ComfyUI 1:1 `.webp` hero & NPC portraits (`portrait_fighter`, `portrait_rogue`, `portrait_blacksmith`, etc.).
- **`sprites`**: Maps hero classes, Open5e SRD creature types/slugs, chests, doors, and torches to 0x72 DungeonTileset II / LPC sprite sheet frame rectangles (`idle`, `run`).
- **Graceful Procedural Fallback (`assetLoader.ts`)**: If any `.webp` or `.png` file is not yet on disk, falls back to crisp Canvas gradients and color-coded geometric/initial tokens so the app works immediately out of the box.

### 5B. Host TV PixiJS Stage, Weather & VFX Engine (`HostCanvasStage.tsx` & `vfxEngine.ts`)
Rendered inside `HostScreen.tsx` at 60 FPS over the crossfading ComfyUI backdrop:
1. **Layer 0 (Backdrop)**: CSS crossfade (`800ms`) of the location's ComfyUI `backdrop_id`.
2. **Layer 1 (Tilemap)**: Renders `grid_width × grid_height` biome floor tiles, walls, doors, and animated torches with nearest-neighbor pixel scaling.
3. **Layer 2 (Animated Sprites)**: Plays 4-frame `idle` loops; tweens tokens tile-by-tile along the BFS path with `run` animation and dust puffs on `grid_update`.
4. **Layer 3 (Combat & Spell VFX)**: Reacts to `state_delta_applied` `vfx` tags (`slash`, `fire`, `ice`, `poison`, `heal`, `trap`, `loot`) with lunge + red flash + 120 ms screen-shake, colored particle bursts, and floating combat text (`-6 HP`, `CRIT!`, `+Loot`).
5. **Layer 4 (Dynamic Fog of War, Torchlight & Living Weather)**:
   - Dark mask over undiscovered tiles with flickering radial torchlight around each alive hero.
   - Procedural **Time & Weather Overlay** driven by `campaigns.time_of_day` and `campaigns.weather`: cool indigo tint for `midnight`, warm amber tint for `dusk`, diagonal rain streaks for `rain`/`storm`, drifting translucent fog banks for `fog`, and falling snowflakes for `snow`.

---

## 6. Tactical & Exploration Grid Engine (`backend/app/engine/grid.py`)

Python owns all 2D coordinates, wall collisions, and Fog of War:
1. **Procedural Grid Generation (`generate_location_grid`)**: Builds a `10x10` biome grid with guaranteed reachable party spawns, `exit` tiles, 2–4 `interactables` (chests, items, traps, shrines), and `grid_entities` (NPCs + CR-matched `srd_creatures`).
2. **Reachable Tile Calculation (`get_reachable_tiles`)**: BFS up to `char.move_range`, blocking walls, water, and hostile tokens.
3. **Deterministic Path Execution & Interruption (`resolve_player_movement`)**: Steps each player along their BFS path before Pass 1 LLM runs, revealing Fog of War (`DEFAULT_VISION_RADIUS=2`), halting movement early on hidden traps or ambush line-of-sight, and validating adjacency/range to targeted interactables or enemies.
4. **Spatial Digest**: Summarizes movement, discoveries, and distances into a ~250-token text block for Pass 1 instead of raw 100-cell JSON.

---

## 7. Local `content_packs/` & Hybrid Lorebook Subsystem

- **Open5e SRD Cache (`content/srd_sync.py` & `srd_lookup.py`)**: `scripts/sync_content_packs.py` caches `https://api.open5e.com/v2/creatures/`, `/v2/spells/`, and `/v2/magicitems/` (`document__key__in=srd-2024,wotc-srd`) into `content.db` for offline CR-balanced encounters, spell validation, and loot.
- **Datasworn Oracle Roller (`content/oracles.py`)**: Loads `CC-BY-4.0` JSON tables from `rsek/datasworn` (`ironsworn-classic` & `delve`) into `oracle_tables`. Rolls anti-cliché seeds at Session Zero and twist prompts on Natural 1s or filled World Clocks.
- **SillyTavern / Marinara Lorebook Importer & Keyword Scanner (`content/lorebook.py`)**:
  - `scripts/ingest_module.py` automatically detects SillyTavern/Marinara World Info `.json` files (parsing `entries` with `key` / `keysecondary` / `content` / `constant`) and inserts them into `lorebook_entries`.
  - Before every LLM call, `lorebook.scan_recent_context(recent_turns, player_actions)` performs case-insensitive keyword/alias matching over the last `LOREBOOK_SCAN_DEPTH=3` turns, guaranteeing exact lore injection for proper nouns, factions, and artifacts.
- **Markdown & PDF Adventure Ingestion (`content/module_ingest.py`)**: Chunks `.md`/`.txt`/`.pdf` (`pypdf`) modules (~450 tokens, 60 overlap) and embeds them on CPU (`BAAI/bge-small-en-v1.5`) into `lore_chunks`. Supports `--from-searxng "<setting>"` for one-time prep scraping.

---

## 8. Deterministic Turn State Machine, Time Machine & WebSocket Protocol

### Turn Lifecycle Phases

| Phase | Trigger to Enter | Allowed Actions | Next Phase |
| :--- | :--- | :--- | :--- |
| `LOBBY` | Campaign created | Players join via room code, build characters (portrait + sprite), host selects optional Lore Pack & tone | `WORLD_GEN` |
| `WORLD_GEN` | Host clicks Start Campaign | Server rolls Datasworn seeds + queries SRD/Lore Pack + runs Pass 0 (incl. hidden `gm_secret_plot`) + builds starting 2D grid | `NARRATING` |
| `NARRATING` | Opening scene, post-resolution, or Long Rest Dream | LLM streams narration + TTS streams to Host TV; PixiJS animates moves/weather/VFX | `COLLECTING_ACTIONS` |
| `COLLECTING_ACTIONS` | Narration audio finishes (or host skips) | Alive players tap destination tile, pick contextual action and/or speak/type custom intent, then confirm; Host may queue a private OOC Director Note or trigger Long Rest | `ADJUDICATING` |
| `ADJUDICATING` | All players locked in (or timer expires) | Server saves `pre_turn_snapshot_json` receipt -> runs `resolve_player_movement` -> plays parallel player-action TTS while LLM runs Pass 1 JSON | `ROLLING_DICE` or `RESOLVING` |
| `ROLLING_DICE` | Pass 1 requests 1+ checks | Prompted players tap **Roll d20** on phone; server computes `d20 + modifier` vs DC | `RESOLVING` |
| `RESOLVING` | All rolls completed | Server validates/commits mutations (HP, loot, enemy moves, per-player NPC dispositions, clocks, time/weather), broadcasts `grid_update` + `state_delta_applied`, indexes RAG | `NARRATING` |

### Time Machine (Undoable Receipts) & Long Rest Dreams
- **Atomic Turn Rewind / Regenerate**: Before committing any turn's movement or Pass 1 mutations, `repositories.py` serializes the mutable rows (`campaigns`, `characters`, `locations`, `grid_entities`, `npcs`, `quests`, `world_clocks`) into `turns.pre_turn_snapshot_json`. If the Host triggers `rewind_last_turn` or `regenerate_last_turn`, Python atomically restores that snapshot, deletes the turn's `memory_embeddings`, broadcasts a fresh `state_snapshot`, and optionally re-runs Pass 1/Pass 2 cleanly.
- **Long Rest & Campfire Dreams (`trigger_long_rest`)**: Restores party HP and limited-use abilities, advances `world_day` and resets `time_of_day` to `morning` (rolling new `weather`), ticks any active time-sensitive World Clocks by `+1`, and runs a short narrated **Campfire Dream / Omen** tied to one player's `backstory_facts_json` or the hidden `gm_secret_plot`.

### WebSocket Message Envelopes (`ws/protocol.py`)

Connect clients to `wss://<lan-ip>:8000/ws/{room_code}?role=host` or `wss://<lan-ip>:8000/ws/{room_code}?role=player&token={player_token}`.

#### Client -> Server Events

| Event `type` | Sender | Payload Fields | Behavior |
| :--- | :--- | :--- | :--- |
| `create_character` | Player | `name`, `race`, `char_class`, `stats`, `backstory`, `sprite_id`, `portrait_id` | Validates stats, assigns starter gear/voice/token color, saves to SQLite |
| `start_campaign` | Host | `theme_prompt` (optional), `lore_pack_id` (optional) | Transitions `LOBBY` -> `WORLD_GEN` |
| `submit_audio_action` | Player | Binary frame or base64 `audio_webm` | Runs `whisper.cpp`, returns `transcript_preview` to that player only |
| `confirm_action` | Player | `move_to: {x, y} \| null`, `target_kind`, `target_id`, `quick_action`, `text`, `is_whisper` | Locks player's grid move + contextual/custom action; broadcasts ready status |
| `submit_dice_roll` | Player | `check_id` | Server generates cryptographic `random.randint(1, 20)`, computes modifier, broadcasts result |
| `narration_playback_done` | Host | `turn_number` | Signals Host audio queue finished; unlocks `COLLECTING_ACTIONS` |
| `host_director_note` | Host | `note: str` | Saves one-turn private `[GM DIRECTOR NOTE]` in `campaigns.pending_director_note` (never broadcast to players) |
| `host_override` | Host | `action` (`force_end_input` \| `skip_audio` \| `pause` \| `rewind_last_turn` \| `regenerate_last_turn` \| `trigger_long_rest`) | Host table management & Time Machine controls |

#### Server -> Client Events

| Event `type` | Recipients | Payload Fields |
| :--- | :--- | :--- |
| `state_snapshot` | All / Reconnecting client | Campaign summary (`world_day`, `time_of_day`, `weather` — **excluding `gm_secret_plot`**), phase, active location (`biome`, `mood`, `backdrop_id`), **2D grid state**, party HUD, quests, World Clocks |
| `grid_update` | All | Diff of moved tokens (`path: [{x,y},...]`), newly revealed fog tiles, updated interactables, reachable tiles per player |
| `phase_changed` | All | `phase`, `turn_number`, `timer_seconds` |
| `transcript_preview` | Requesting Player | `text`, `confidence` |
| `player_ready` | All | `character_id`, `character_name`, `planned_move`, `ready_count`, `total_count` |
| `dice_prompt` | All | `checks: [{check_id, character_id, skill, dc, reason, modifier}]` |
| `dice_result` | All | `check_id`, `character_id`, `natural_roll`, `modifier`, `total`, `dc`, `outcome` |
| `narration_text_chunk` | All | `turn_number`, `speaker`, `portrait_id`, `text_delta` |
| `audio_chunk` | Host (and opted-in phones) | `chunk_id`, `speaker`, `mime_type`, `audio_b64`, `is_final` |
| `state_delta_applied` | All | Badges + visual triggers: `[{label, target_x, target_y, source_x, source_y, vfx}]` |

---

## 9. AI Orchestration, Structured JSON Contracts & Hybrid Memory

### Pass 0: Session-Zero World Builder (`ai/worldgen.py`)
1. **Seed Gathering (Python)**: Rolls Datasworn seeds, samples CR-appropriate SRD creatures and starter loot, and loads overview chunks if a `lore_pack_id` is attached.
2. **Call 0A (World, Factions & Secret Plot)**: Generates setting summary, a hidden **`gm_secret_plot`** (overarching conspiracy/twist stored server-side only), 3 competing factions, and 5 interconnected locations (`biome`, `mood`, `backdrop_id`). Python calls `grid.generate_location_grid()` for the starting location.
3. **Call 0B (NPCs & Quest Graph)**: Generates 6–8 named NPCs (with `portrait_id`) and 1 Main + 2 Side Quests with fail-forward stage graphs (`on_success_stage`, `on_failure_stage`).
4. **Call 0C (World Clocks & Opening Scene)**: Creates 3 initial World Clocks and streams Turn 0 opening narration.

### Pass 1: Rules Adjudicator Contract (`ai/schemas.py`)
Receives the **Spatial Digest**, relevant SRD stat blocks, hidden `gm_secret_plot`, and any `pending_director_note` (cleared immediately after use). Returns strict JSON (`thinking_budget_tokens=low`):

```json
{
  "required_checks": [
    {
      "check_id": "chk_1",
      "character_id": "char_uuid",
      "ability": "DEX",
      "skill": "Sleight of Hand",
      "dc": 13,
      "reason": "Disarming the needle trap on the iron chest at (5,4)"
    }
  ],
  "immediate_mutations": [
    {"type": "hp_delta", "target_id": "char_uuid", "delta": -3, "vfx": "trap", "reason": "Poisoned needle"},
    {"type": "entity_hp_delta", "entity_id": "ent_uuid", "delta": -6, "vfx": "slash", "reason": "Kael's shortsword"},
    {"type": "entity_move", "entity_id": "ent_uuid", "to_x": 6, "to_y": 4, "reason": "Goblin retreats behind pillar"},
    {"type": "interactable_update", "interactable_id": "obj_1", "new_state": "looted", "vfx": "loot"},
    {"type": "inventory_add", "target_id": "char_uuid", "item": {"name": "Potion of Healing", "qty": 1, "tags": ["consumable"]}},
    {"type": "npc_disposition", "npc_id": "npc_uuid", "character_id": "char_uuid", "delta": -20, "new_fact": "Caught Kael picking the cellar lock"},
    {"type": "quest_advance", "quest_id": "quest_uuid", "new_stage_id": "stage_2b", "status": "active"},
    {"type": "clock_tick", "clock_id": "clock_uuid", "delta": 1, "reason": "Combat noise echoed up the stairs"},
    {"type": "world_environment", "time_of_day": "dusk", "weather": "rain", "mood": "combat"},
    {"type": "move_party", "location_id": "loc_uuid"}
  ],
  "post_roll_guidance": {
    "on_success": "Chest clicks open safely, revealing a Potion of Healing and a coded map.",
    "on_failure": "Poisoned needle springs out (-3 HP, poisoned) and alerts nearby goblins."
  },
  "new_world_facts": [
    "The iron chest in the cellar vault has been opened by the party."
  ]
}
```

### Server-Side Validation Rules (`engine/rules.py`)
- **HP & Entity Clamping**: `0 <= hp_current <= hp_max`. Dead enemies (`is_alive = 0`) lose grid collision.
- **Per-Player NPC Dispositions**: When `npc_disposition` includes `character_id`, update `player_dispositions_json[character_id]` (clamped `-100..+100`) alongside the NPC's baseline `disposition`.
- **Entity Movement Validation**: `entity_move` must land on a walkable, unoccupied tile (otherwise Python snaps to nearest valid adjacent tile).
- **Dead NPC Guard & Inventory Check**: Reject dialogue/actions from dead NPCs and verify item ownership on `inventory_remove`.
- **Clock & Crit-Fail Twist Injection**: Filled clocks (`segments_filled >= segments_total`) inject `trigger_description` + a rolled Datasworn twist into Pass 2.

### Pass 2: In-Character Streaming Narrator & Hybrid Memory Budget
Runs with `stream=True` and `thinking_budget_tokens=none`, outputting `[GM]` and `[NPC:ExactName]` tags for multi-voice Kokoro streaming and speaker portrait popups.

| Memory Tier | Approximate Budget | What Gets Injected Every Turn |
| :--- | :--- | :--- |
| **Tier 1: Hard State + Spatial Digest + Secret Plot** | ~2,200 tokens | Current location, `world_day`/`time_of_day`/`weather`, spatial digest, party sheets, present NPCs (with per-player dispositions), active quests, World Clocks, SRD stat blocks, hidden `gm_secret_plot`, and any one-turn `pending_director_note` |
| **Tier 2: Keyword Lorebooks + Hybrid RAG** | ~2,500 tokens | Exact-match `lorebook_entries` triggered by last 3 turns + latest 2–3 chapter summaries + top `RAG_TOP_K=5` campaign memories + top `LORE_RAG_TOP_K=3` semantic `lore_chunks` |
| **Tier 3: Rolling Window** | ~4,000 tokens | Verbatim last 10 turns (player actions, dice outcomes, GM narration) |

---

## 10. Low-Latency Two-Way Voice Pipeline

- **Player Voice Input (`voice/stt.py`)**: Phone captures hold-to-talk audio via `MediaRecorder` -> WebSocket -> `ffmpeg` stdin/stdout to 16 kHz mono WAV -> `whisper.cpp` (CPU, ~0.5–1.0s) -> `transcript_preview` returned to phone for tap-to-confirm alongside their selected grid move/target.
- **Parallel Player Action Playback**: If `narrate_player_actions == 1`, each player's confirmed move + action is spoken aloud on the Host/TV using their character's Kokoro `voice_id` while Pass 1 runs in parallel—hiding adjudication latency.
- **Streaming GM & NPC Narration (`voice/tts.py`)**: `SentenceStreamBuffer` splits streamed LLM tokens on sentence boundaries and `[GM]`/`[NPC:Name]` tags, queues sentences to CPU Kokoro-82M (`http://127.0.0.1:8880/v1/audio/speech`), and pushes `audio_chunk` frames to the Host/TV sequential audio queue.

---

## 11. Frontend UX Specification

### Host / TV View (`/host/:roomCode`)
- **Full-Bleed Atmospheric Backdrop**: Smoothly crossfades the active location's ComfyUI `.webp` backdrop (`biome` + `mood`).
- **Top Status Strip**: Location name, Day / Time-of-Day / Weather icon, Turn counter, and collapsible **Host Director Drawer** (`HostDirectorDrawer.tsx` — hidden by default or opened on a Host tablet/side-window for **Rewind/Regenerate Turn**, **Trigger Long Rest**, and **Private OOC Director Note**).
- **Center Stage (`HostCanvasStage.tsx`)**: PixiJS animated 2D dungeon/biome grid with 0x72/LPC sprites, BFS movement tweening, flickering torchlight Fog of War, dynamic rain/fog/night weather overlays, and combat/spell particle VFX + floating HP/loot popups.
- **Bottom Narration Bar**: High-contrast, speaker-colored live subtitles paired with the speaking NPC's or GM's ComfyUI portrait.
- **Left Rail (Party HUD)** & **Right Rail (Active Quests & World Clocks)**.

### Mobile Controller View (`/play/:roomCode`)
- **Lobby Character Builder**: Pick race, class, stats, voice preset, portrait, and sprite token.
- **Primary Tab (`Map & Action`)**: Touch-friendly `GridMap.tsx` with reachable tile highlights, `TileActionSheet.tsx` with icon-backed quick actions (Item/Chest, Enemy, NPC, Door/Exit, Empty Tile), Hold-to-Talk mic + text input, **Lock In Turn**, and pulsing **Roll d20 (+Modifier)** overlay during `ROLLING_DICE`.
- **Bottom Tabs**: `Map & Action` | `Sheet` | `Bag` | `Quests`.

---

## 12. Phased End-to-End Implementation Roadmap

Implement and verify one milestone at a time. Do not advance until the current verification gate passes.

### Milestone 1: Project Scaffold, SQLite Schemas & Deterministic Rules Engine
- Initialize `backend/` and `frontend/` (including `pixi.js`).
- Implement `db/schema.sql`, `db/content_schema.sql`, `db/database.py`, `db/repositories.py` (including `pre_turn_snapshot_json` save/restore), `engine/rules.py` (including per-player NPC dispositions), and `engine/clocks.py` (including story time/weather progression).
- **Verification Gate**: `pytest backend/tests/test_rules.py` passes (crit success/fail, dead-NPC rejection, HP clamping, per-player NPC disposition updates, clock trigger firing, and atomic snapshot rollback).

### Milestone 2: Tactical & Exploration Grid Engine (`engine/grid.py`)
- Implement procedural biome grid generation, BFS reachable-tile calculation, Fog of War reveal, trap/ambush path interruption, and Spatial Digest formatting.
- **Verification Gate**: `pytest backend/tests/test_grid.py` passes (wall blocking, BFS move range, Fog of War radius reveal, early stop on hidden trap tile).

### Milestone 3: Local `content_packs/` Module (Open5e SRD + Datasworn Oracles + Lorebooks & Module Ingestion)
- Implement `content/srd_sync.py`, `content/srd_lookup.py`, `content/oracles.py`, `content/lorebook.py` (SillyTavern/Marinara World Info JSON parser + keyword scanner), `content/module_ingest.py`, `content/lore_retriever.py`, and CLI scripts `sync_content_packs.py` + `ingest_module.py`.
- **Verification Gate**: Populate `data/content.db`, ingest a sample Markdown One Page Dungeon and a sample SillyTavern Lorebook `.json`, and pass `pytest backend/tests/test_content_packs.py`.

### Milestone 4: WebSocket Room Hub, Turn State Machine & Time Machine
- Implement `ws/protocol.py`, `ws/hub.py`, and `engine/state_machine.py` wired to `grid.resolve_player_movement()`, `rewind_last_turn`, `host_director_note`, and `trigger_long_rest`.
- **Verification Gate**: `pytest backend/tests/test_state_machine.py` simulates a 2-player turn cycle with grid moves, an item discovery, a dice roll, and a clean `rewind_last_turn` restoring exact pre-turn HP/coordinates.

### Milestone 5: Local LLM Client, Seeded WorldGen & Two-Pass Turn Loop
- Implement `ai/llm_client.py` (with 1-retry JSON repair), `ai/worldgen.py` (Datasworn seeds + SRD creatures/loot + hidden `gm_secret_plot` + procedural starting grid + optional `lore_pack_id`), and `ai/prompts.py` (including Long Rest Campfire Dreams and OOC Director Notes).
- **Verification Gate**: Integration test against live `Strata` generates a campaign with a populated 10x10 grid and hidden secret plot, executes 3 turns with real movement/mutations/VFX tags, and triggers 1 Long Rest Dream.

### Milestone 6: Hybrid Memory (Keyword Lorebooks + 3-Tier ONNX RAG)
- Implement `engine/memory.py` combining exact-match `lorebook_entries`, `memory_embeddings`, and `lore_chunks` via CPU `fastembed`, plus chapter summarization every `SUMMARY_INTERVAL_TURNS`.
- **Verification Gate**: `pytest backend/tests/test_memory.py` verifies exact keyword Lorebook triggers fire deterministically and Turn 2's betrayal is retrieved in Top-3 RAG results on Turn 21.

### Milestone 7: Local Voice Pipeline (`whisper.cpp` STT + Streaming Kokoro TTS)
- Write `scripts/start_voice_services.sh` and implement `voice/stt.py` + `voice/tts.py` (including parallel player-action TTS playback during `ADJUDICATING`).
- **Verification Gate**: `pytest backend/tests/test_tts_parser.py` passes; manual test confirms < 1.5s WebM transcription and sentence-level Kokoro MP3 streaming.

### Milestone 8: Frontend PixiJS Host Stage, Weather/VFX, Asset Manifest & Mobile Grid PWA
- Create `frontend/public/assets/manifest.json`, `visual/assetLoader.ts` (with procedural Canvas/SVG fallback), `visual/spriteAnimator.ts`, and `visual/vfxEngine.ts` (combat particles + dynamic time/weather overlays).
- Build `HostCanvasStage.tsx`, `HostDirectorDrawer.tsx`, `GridMap.tsx`, `TileActionSheet.tsx`, `useGameSocket.ts`, `useAudioQueue.ts`, `useVoiceRecorder.ts`, `LandingPage.tsx`, `HostScreen.tsx`, and `PlayerScreen.tsx`.
- Add `scripts/setup_certs.sh` (`mkcert`) and serve `frontend/dist` from FastAPI over HTTPS.
- **Verification Gate**: Join from 2 mobile browsers over LAN HTTPS; tap tiles on the mobile grid to move, trigger a chest/enemy action sheet, submit a voice action, roll a d20, test a Host Rewind & OOC Director Note, and verify PixiJS sprite movement, weather/torchlight, VFX popups, and streamed voice narration on the Host TV.

### Milestone 9: Save/Resume, Offline Voice Fallback & Hardening
- Add campaign resume on `LandingPage.tsx`, graceful text-only fallback if STT/TTS are offline, and Markdown Campaign Chronicle export (including an optional post-campaign **Secret Plot Reveal**).
- **Verification Gate**: Restart the backend mid-campaign, reconnect both phones via `player_token`, verify exact grid positions/FoW/dispositions/time restore, and play 2 more turns.

---

## 13. Execution Instructions for Antigravity / Local Coding Agent

1. **Bootstrap**: Save this file at `docs/ARCHITECTURE.md` alongside `AGENTS.md` and `PROGRESS.md`.
2. **Strict Milestone Gating**: Run **1 fresh chat session per milestone**—read `AGENTS.md` + `PROGRESS.md` + only the current milestone's sections of `docs/ARCHITECTURE.md`, run its verification gate until exit code `0`, update `PROGRESS.md`, `git commit`, and start a fresh chat for the next milestone.
3. **JSON Repair Guardrail**: Wrap Pass 1 JSON parsing in `ai/llm_client.py` with a 1-retry repair loop (passing Pydantic validation errors back to the LLM) so a malformed turn never stalls the table.
4. **Audio Autoplay Policy**: On `HostScreen.tsx`, require one initial user click (**Open Table / Enable Audio**) to unlock `AudioContext` so streamed TTS narration plays automatically.
5. **LAN Testing Checklist**: Allow TCP port `8000` in your CachyOS firewall on the local subnet, and install the `mkcert` root CA on participating phones (or use Tailscale HTTPS) before testing mobile microphones.
