# Phase-2 Backlog (committed at v1 completion — REVIEW §4bis / §2c)

v1 shipped M1–M5 + M8-lite (text-only mobile grid). Everything below is
**out of v1 scope** by design (REVIEW §2c answers Q3/Q4/Q8, §4bis wave table).
Anchors point at the exact seams v1 left behind so phase-2 work starts from
committed code, not archaeology.

---

## v1.1 candidates (small, pre-designed — not started)

- **Host settings page** (user-deferred: "keep v1 as is"): GM model + per-role thinking knobs switchable from the host drawer instead of `.env` + restart. Agreed design: `GET /api/settings` (current config + models proxied from `{LLM_BASE_URL}/models`, API key never exposed) + `PUT /api/settings` (host-token auth, same as lobby ops); runtime mutation of the live `StrataLLMClient` (takes model/knobs per call — no restart); "GM Settings" section in `DirectorDrawer` (model dropdown + 3 thinking selects + timeout); in-memory override first, optional `data/settings.json` persistence; **no WS protocol change → contract freeze untouched**. ~1 worker task (backend + frontend + tests).
- **LICENSE file**: repo is public; README currently states all rights reserved. User picks (MIT / Apache-2.0 / other) → add `LICENSE` + one README line.
- **Optional hygiene**: commit `bin/pi-game.sh` (user's `pi --resume` launcher tweak; uncommitted since the V0 era).
- **User-side verification**: physical 2-phone LAN run (`docs/LAN_TEST.md`) — the automated served gate is its equivalent; the real-hardware run is still pending.

---

## M6 — Hybrid memory RAG (REVIEW T8)

**What v1 left ready:**

- `content_schema.sql` → `lore_chunks` table with `embedding BLOB NOT NULL`;
  `content/module_ingest.py` writes **empty-BLOB placeholders (`b""`)** and
  documents the handoff ("flags the row for the M6 indexer"). Live
  `data/content.db` currently holds 3 sample chunks (LENGTH(embedding)=0).
- Chunking heuristic already committed: **~450-token chunks, 60-token overlap**
  (plan §4 — `module_ingest.py` docstring; boundaries stable so re-ingest
  doesn't churn vectors).
- `campaigns.db` → `memory_embeddings` table exists and is **snapshot-covered**
  (`SNAPSHOT_TABLES` — rewind deletes the turn's embedding rows, see
  `repositories.restore_turn_snapshot`).
- Keyword lore injection into Pass 1/2 prompts is already wired
  (`lorebook.scan_recent_context` → `_adjudication_context`); M6 upgrades
  keyword → semantic.

**Phase-2 work:** CPU indexer for the placeholder rows (fastembed
`BAAI/bge-small-en-v1.5` per plan §4 — deliberately NOT in v1, thin-RAM box),
hybrid retrieval (BM25 + vector) for lore/memory context, chapter/memory
summaries feeding `chapter_summaries`. Note REVIEW T9's prerequisite pattern:
any new embedding workload needs a RAM budget agreed with the strata owner
before it shares the box.

## M7 — Voice (REVIEW T9; REVIEW §2c Q3 = deferred)

**What v1 left ready:** the frozen protocol already carries the phase-2
comments — `app/ws/protocol.py` module docstring (lines ~17–22:
`submit_audio_action` C2S binary/base64 voice input for whisper.cpp; the
`GamePhase` note that a `"skip_audio"` enum member is intentionally NOT a v1
member, decision D5; `narration_playback_done` exists but v1 text-only
unlocks collection immediately). `characters.voice_id` column + default
`"default"` are persisted from day one.

**Phase-2 work:** whisper.cpp STT in, TTS out + audio queue (the frozen
`narration_playback_done` becomes meaningful), offline voice fallback,
`skip_audio` enum addition (new contract freeze version), and the strata RAM
prerequisite from Q3 (user limits strata RAM or picks a smaller gameplay
model). **Contract impact: frozen-file changes → new freeze + parity regen.**

## M8-full — PixiJS host stage (REVIEW T6 remainder)

**What v1 left ready:** `manifest.json` + placeholder SVG set + assetLoader
fallback chain (M8-lite). The **real-art swap via ComfyUI is a manifest file
change only** — no code: regenerate assets at
`/home/killua/Documents/GitHub/ComfyUI/start.sh` (run with strata stopped;
the monitor is on the GPU), repoint `manifest.json` entries, assetLoader
falls back gracefully when an asset is missing.

**Phase-2 work:** PixiJS host stage (v1 = text-only grid per Q8), weather +
VFX layers, sprite animation, tile-art upgrade pass. `GridUpdateMessage`
already carries `token_moves` paths, `revealed_tiles`, `interactable_updates`
+ per-player `reachable_tiles` — the render contract exists; only the
renderer is missing.

## M9 — Hardening (REVIEW T11) + D6 soak

- **Rate limiting** — REST create/join + WS auth have none (v1 trust boundary
  = LAN). Add per-IP/per-token limits before any non-LAN exposure.
- **Auth hardening** — host token is sha256-hashed, player tokens are
  `secrets.token_urlsafe(32)` with rotation on first post-creation auth; add
  TTLs + revocation UI. TLS: v1 decision = HTTP-default + TLS opt-in
  (`scripts/setup_certs.sh`, mkcert) — revisit for non-LAN.
- **Chronicle export** — turn receipts (`turns` table: actions/rolls/
  mutations/narration) are complete and rewind-verified; export = renderer,
  optional Secret Plot Reveal gated behind host auth.
- **Save/resume gate (T11)** — restart backend mid-campaign → exact state
  restore via `player_token`, then 2 more turns played. (v1 proves state
  persistence via the WS resync path; the process-restart proof is phase-2.)
- **D6 parallel-2 soak (REVIEW §4-D6, Q4)** — `dnd-game` (64K, parallel-2)
  profile requires the soak BEFORE any parallel-2 runtime: 15–30 min
  concurrent load, watch `/metrics` + `journalctl -k`, abort if
  `vram_free < 1.5 GiB`, hit rate < 90%, or any GPU Hang. v1 ran serialized
  on the dev profile (1 slot) — the slot-aware client
  (`ai/llm_client.py`: `/slots`+`/status` polling, queue-when-busy, 503
  retry, doubling-retry ladder cap 4096, effort-none fallback, `call_log`
  audit) is already contention-proof by design; the soak validates the
  profile, not the client.

---

## Open flags triaged at v1 close (V9)

| Flag | Status at v1 close | Phase-2 need |
|------|--------------------|--------------|
| **Late-joiner character creation** — `create_character` is LOBBY-only (frozen OQ3 guard: `CreateCharacterMessage` docstring, hub enforces via `add_character` phase check). A player joining after worldgen is a spectator. V9 fixed the *grid_update* half (mid-session joiners now get move highlights); the *character* half needs a product decision. | **open — by design** | Mid-session creation flow: new protocol message or LOBBY-phase relaxation = frozen-contract change → new freeze version + parity regen. |
| **No `character_id` ack** — `create_character` has no ack frame carrying the new `character_id`; the frontend derives it by matching `player_name` against the snapshot party (OQ3: the snapshot IS the ack). Two players sharing a `player_name` = ambiguous match. | **open — collision risk** | Either enforce unique `player_name` per campaign, or add a "your character" marker to the snapshot party entry (frozen-file change → freeze bump). |
| **`JoinTokenStore` in-process** — join tickets live in memory (`app/api/sessions.py`); a backend restart invalidates issued-but-unused tickets (players holding a ticket get `invalid_token` and must re-join via REST). | **open — restart fragility** | Persist tickets (SQLite table w/ TTL) or document the re-join path as expected UX. Pairs with M9 save/resume gate. |
| **GM secret plot has no wire field** — `gm_secret_plot` is server-only by invariant (R3; non-leak tests at every gate). The host UI's DirectorDrawer shows a placeholder because there is no GM-authenticated channel to fetch/edit it. | **open — R3 invariant holds** | Host-token-gated REST endpoint or GM-only WS frame; must keep R3 non-leak tests green (player payloads unchanged). |
| **`protocol_version` bootstrap int vs "0.2"** — RESOLVED in V9: the frozen manifest (`docs/protocol-manifest.json`) and frozen `protocol.py` (`PROTOCOL_VERSION: int = 1`) agree on **int 1**; the frontend `BootstrapResult` type wrongly said `string` (test mocked `"0.2"`). Fixed in `frontend/src/lib/api.ts` (+ test) — `api.ts` is not a frozen file. No contract drift. | **done (V9)** | — |

## Resolved v1 flags that used to live here (carry-forward context)

- Worldgen failure recovery (V7 flag "persist non-transactional") — **fixed V9**:
  `_persist_worldgen` runs in one `BEGIN IMMEDIATE` transaction; LLM or DB
  failure rolls the phase back to LOBBY, retry works (gate tests in
  `tests/test_state_machine.py`).
- Late-joiner opening `grid_update` (V8 flag) — **fixed V9**: hub re-emits the
  personalized opening frame after a mid-session player's auth snapshot when
  phase ≥ COLLECTING_ACTIONS (gate tests in `tests/test_hub.py`).
- `test_full_turn_cycle_two_players` intermittent flake (V7 flag) — **fixed
  V9**: root cause was the test's move-target picker ignoring the engine's
  order-start-tile claim model; helper aligned + deterministic repro test.
- V7 live-run prompt finding (model cannot count characters → verbose faction
  goals survived repair): deterministic `string_too_long` truncation repair +
  0B compactness caps handle it in v1; a counting-aware repair (or post-hoc
  truncation pass in `prompts.py`) is a cheap M5/M6-era improvement.
