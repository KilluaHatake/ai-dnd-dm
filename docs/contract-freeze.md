# V0.2 Contract Freeze — FROZEN WS + AI Contracts (design of record)

_Provenance: architect design for task V0.2 (part 2/2), saved verbatim as the
spec of record before implementation. Implemented by backend-worker 2026-12-11.
Gates: `cd backend && uv run pytest` (incl. parity + R3 leak tests) and
`cd frontend && npx tsc --noEmit && npm run build`._

All inputs gathered: plan §8/§9, REVIEW R2–R4 + §5, strata probe findings (C7b drift evidence), DB schema §4A, scaffold state (V0.1 stub `protocol.ts` with `export {}`, no manifest yet, pydantic v2 + pytest in place). The RAG hits were irrelevant SRD content and are excluded.

## Plan

### Decisions summary (with rationale)

| # | Decision | Choice & rationale |
|---|----------|--------------------|
| D1 | Envelope shape | **Flat tagged union**: every field (incl. `type`) at top level. Pydantic v2 `Field(discriminator="type")` works natively with zero glue; nested `payload` would need a wrapper + custom re-validation. Matches plan §8 tables literally (they list payload fields *of* the event). Forward-compat via `extra="ignore"` on all envelope models. |
| D2 | Wire naming | Native snake_case Pydantic field names → **no alias generator needed** (task's "Pydantic alias" concern is moot; document this). Exception: ability *codes* `STR/DEX/...` are enum **values**, not field names. |
| D3 | Auth | First-message `auth` C2S + `auth_result` S2C; URL becomes `wss://<ip>:8000/ws/{room_code}` (path param only, **no query-string secrets**). Player token **rotates on every successful auth**; old sockets for the same character get closed. Close codes frozen as constants. |
| D4 | `start_campaign` | **Included** in C2S despite being absent from the task's enumeration — plan §8 line 515, non-voice, and `LOBBY → WORLD_GEN` is untriggerable without it (V5 depends on it). Flagged for dispatcher confirmation. |
| D5 | `skip_audio` | **Phase-2, excluded from v1 enum** (comment-marked in both files). With voice deferred there is no audio queue to skip; `narration_playback_done` already unlocks `COLLECTING_ACTIONS`. A dead enum member with no handler is worse than an additive phase-2 change (extending a Literal union is backward-compatible). |
| D6 | Voice messages | `submit_audio_action`, `audio_chunk`, `transcript_preview` excluded; `PHASE-2` comment block in `protocol.py` (and a TS-side comment). A parity test asserts their absence so they can't sneak back. |
| D7 | `gm_secret_plot` (R3) | Structural: `StateSnapshotMessage` is a **distinct model with no such field** and `extra="forbid"`; a whitelist builder (`build_state_snapshot`) copies only named safe columns from row Mappings; a leak test with a sentinel proves non-leakage. Server-internal full state (with the plot, for LLM prompts) lives in a *different* type domain (`ai/schemas.py` / V4 repos) that is never WS-serialized. |
| D8 | TS mirror scope | Mirror **WS envelopes only** (`frontend/src/types/protocol.ts`). `ai/schemas.py` Pass 0/Pass 1 are LLM-facing server internals — clients only ever see their *derivatives* (`dice_prompt`, `state_delta_applied`, snapshot). The V0.1 stub's TODO suggesting mirroring `ai/schemas.py` is superseded; worker replaces the stub header accordingly. Smaller drift surface (R4). |
| D9 | Strictness split | **Worldgen (offline, latency-free): strict** — exact plan counts, graph integrity. **Pass 1 (online, shared 1-slot LLM): lenient top-level, strict internals** — top-level lists default to `[]`/guidance `None` so a chatty-but-valid turn never pays a repair-retry round trip (~seconds–minutes of queue on the parallel-1 slot); per-check/per-mutation structure is strict (`extra="forbid"`, bounds, enums) with value normalizers for observed drift. |
| D10 | Parity mechanism | Committed `docs/protocol-manifest.json` generated from the backend registries + `backend/tests/test_protocol_parity.py` that parses the TS file with strict formatting conventions (regex, no TS compiler in pytest) and asserts exact set/field equality both directions. `tsc --noEmit` independently guarantees TS validity. |

### File layout (all new/changed in V0.2)

```
backend/app/ws/protocol.py            # FROZEN: 17 message models + enums + registries + envelopes + parse_c2s + close codes
backend/app/ws/snapshot.py            # build_state_snapshot() whitelist builder + filter_snapshot_for_player()
backend/app/ws/protocol_manifest.py   # build_manifest() -> dict (single derivation point for TS type strings)
backend/scripts/export_protocol_manifest.py  # thin CLI → writes docs/protocol-manifest.json
backend/app/ai/schemas.py             # normalizers + Pass 1 (AdjudicationResult) + Pass 0 (WorldGen0A/0B/0C)
backend/tests/test_protocol_roundtrip.py
backend/tests/test_snapshot_leak.py
backend/tests/test_ai_schemas.py
backend/tests/test_protocol_parity.py
frontend/src/types/protocol.ts        # replaces V0.1 stub
docs/protocol-manifest.json           # committed artifact
```

### 1. `backend/app/ws/protocol.py` — WS contract (v1 = 8 C2S + 9 S2C)

Type aliases (Literal, mirrored as TS unions):

- `GamePhase = Literal["LOBBY","WORLD_GEN","NARRATING","COLLECTING_ACTIONS","ADJUDICATING","ROLLING_DICE","RESOLVING"]` (exact plan §8 phases)
- `TimeOfDay = Literal["morning","afternoon","dusk","midnight"]`, `Weather = Literal["clear","rain","fog","storm","snow"]` (§4A campaigns comments)
- `QuestStatus = Literal["available","active","completed","failed"]` (V1 must match its `quests.status` CHECK)
- `DiceOutcome = Literal["critical_success","success","failure","critical_failure"]` (server computes: nat 20 / nat 1 / total≥DC / else)
- `HostOverrideAction = Literal["force_end_input","pause","rewind_last_turn","regenerate_last_turn","trigger_long_rest"]` — `# PHASE-2: "skip_audio" (voice deferred, REVIEW §2c Q3)`
- `AuthRole = Literal["host","player"]`
- `AuthErrorCode = Literal["unknown_room","invalid_token","role_mismatch","timeout","internal"]`

Shared models (all `extra="ignore"` except where noted):

| Model | Fields (name: type = default) |
|---|---|
| `Point` | `x: int`, `y: int` |
| `AbilityScores` | `str/dex/con/int/wis/cha: int = Field(ge=1, le=30)` (lowercase wire keys; `int: int` annotation is legal — annotate before shadowing) |
| `CampaignPublicState` | `room_code: str`, `title: str`, `setting_summary: str`, `tone: str`, `world_day: int`, `time_of_day: TimeOfDay`, `weather: Weather`, `phase: GamePhase`, `turn_number: int` — docstring: **never** `gm_secret_plot`, `pending_director_note`, `oracle_seeds_json` |
| `ActiveLocation` | `location_id: str`, `name: str`, `biome: str`, `mood: str`, `backdrop_id: str` |
| `GridTile` | `x: int`, `y: int`, `walkable: bool`, `revealed: bool` |
| `GridEntityPublic` | `entity_id: str`, `name: str`, `kind: Literal["enemy","npc"]`, `x: int`, `y: int`, `hp_current: int`, `hp_max: int`, `sprite_id: str`, `is_hostile: bool`, `is_alive: bool`, `is_hidden: bool` |
| `InteractablePublic` | `interactable_id: str`, `name: str`, `state: str`, `x: int`, `y: int` |
| `GridSnapshot` | `tiles: list[GridTile]`, `entities: list[GridEntityPublic]`, `interactables: list[InteractablePublic]` |
| `PartyMemberHUD` | `character_id`, `name`, `player_name`, `race`, `char_class: str`; `level`, `hp_current`, `hp_max`, `armor_class`, `pos_x`, `pos_y: int`; `stats: AbilityScores`; `token_color`, `sprite_id`, `portrait_id: str`; `conditions: list[str]`; `is_alive: bool` |
| `QuestPublic` | `quest_id: str`, `title: str`, `quest_type: Literal["main","side"]`, `status: QuestStatus`, `current_stage_id: str \| None` |
| `WorldClockPublic` | `clock_id: str`, `name: str`, `segments_filled: int`, `segments_total: int`, `is_triggered: bool` — `trigger_description` **excluded** (GM-facing) |
| `DiceCheck` | `check_id: str`, `character_id: str`, `skill: str`, `dc: int`, `reason: str`, `modifier: int` (plan §8 exact; no `ability` — see risks) |
| `TokenMove` | `entity_id: str`, `path: list[Point]` |
| `InteractableUpdate` | `interactable_id: str`, `new_state: str` |
| `DeltaBadge` | `label: str`, `target_x: int`, `target_y: int`, `source_x: int \| None`, `source_y: int \| None`, `vfx: str \| None` |

C2S messages (each `type: Literal["<value>"] = "<value>"`; all `extra="ignore"`):

1. `AuthMessage` — `type="auth"`, `role: AuthRole`, `host_token: str | None = None`, `player_token: str | None = None` (exactly one token per role; hub cross-checks).
2. `CreateCharacterMessage` — `name: str (1..64)`, `race: str (1..64)`, `char_class: str (1..64)`, `stats: AbilityScores`, `backstory: str (0..2000)`, `sprite_id: str | None = None`, `portrait_id: str | None = None`. Docstring: server assigns `player_token` binding, starter gear, `token_color`; no ack message in v1 — client learns via subsequent `state_snapshot`/`player_ready` (open question OQ3).
3. `StartCampaignMessage` — `theme_prompt: str | None = None (≤500)`, `lore_pack_id: str | None = None`. Host only.
4. `ConfirmActionMessage` — `move_to: Point | None = None`, `target_kind: str | None = None (≤40)`, `target_id: str | None = None`, `quick_action: str | None = None (≤64)`, `text: str | None = None (≤500)`, `is_whisper: bool = False`. All-null = pass/wait (engine decides; schema stays permissive).
5. `SubmitDiceRollMessage` — `check_id: str (min_length=1)`. **Normative docstring**: handler MUST use `secrets.SystemRandom().randint(1, 20)` — never `random` (REVIEW §5); V4 enforcement note.
6. `NarrationPlaybackDoneMessage` — `turn_number: int = Field(ge=0)`.
7. `HostDirectorNoteMessage` — `note: str (1..1000)`. Docstring: stored in `campaigns.pending_director_note`, never broadcast (also excluded from snapshot, D7).
8. `HostOverrideMessage` — `action: HostOverrideAction`.

S2C messages:

1. `AuthResultMessage` — `type="auth_result"`, `ok: bool`, `role: AuthRole | None = None`, `error: AuthErrorCode | None = None`, `character_id: str | None = None`, `player_token: str | None = None` (fresh rotated token on successful player auth).
2. `StateSnapshotMessage` — `extra="forbid"`; `type="state_snapshot"`, `campaign: CampaignPublicState`, `location: ActiveLocation | None = None`, `grid: GridSnapshot | None = None` (null pre-`WORLD_GEN`), `party: list[PartyMemberHUD]`, `quests: list[QuestPublic]`, `world_clocks: list[WorldClockPublic]`. **No `gm_secret_plot` field exists — structural R3 guarantee.**
3. `GridUpdateMessage` — `turn_number: int`, `token_moves: list[TokenMove]`, `revealed_tiles: list[Point]`, `interactables_updated: list[InteractableUpdate]`, `reachable_tiles: list[Point] = []`. Docstring: hub sends **per-recipient personalized copies** (each player gets their own `reachable_tiles`; host gets `[]`); hidden entities filtered from player copies.
4. `PhaseChangedMessage` — `phase: GamePhase`, `turn_number: int`, `timer_seconds: int | None = None`.
5. `PlayerReadyMessage` — `character_id: str`, `character_name: str`, `planned_move: Point | None = None`, `ready_count: int`, `total_count: int`.
6. `DicePromptMessage` — `checks: list[DiceCheck]`.
7. `DiceResultMessage` — `check_id: str`, `character_id: str`, `natural_roll: int (ge=1, le=20)`, `modifier: int`, `total: int`, `dc: int`, `outcome: DiceOutcome`.
8. `NarrationTextChunkMessage` — `turn_number: int`, `speaker: str` (`"GM"` or NPC name), `portrait_id: str | None = None`, `text_delta: str (min_length=1)`.
9. `StateDeltaAppliedMessage` — `badges: list[DeltaBadge]`.

Registries & helpers:

```python
C2S_MODELS: dict[str, type[BaseModel]]   # {"auth": AuthMessage, ...} — 8 entries
S2C_MODELS: dict[str, type[BaseModel]]   # 9 entries
SHARED_MODELS: dict[str, type[BaseModel]]  # 15 shared, for manifest export
ENUM_TYPES: dict[str, type]              # {"GamePhase": GamePhase, ...} — 8 Literal aliases
CLIENT_ENVELOPE = Annotated[Union[tuple(C2S_MODELS.values())], Field(discriminator="type")]
SERVER_ENVELOPE = Annotated[Union[tuple(S2C_MODELS.values())], Field(discriminator="type")]
def parse_c2s(raw: dict) -> BaseModel    # TypeAdapter validate; raises ProtocolError(ValueError) on unknown/bad type
PROTOCOL_VERSION: int = 1
AUTH_TIMEOUT_SECONDS: float = 10.0
CLOSE_AUTH_REQUIRED = 4401   # first message wasn't auth
CLOSE_AUTH_FAILED   = 4402   # bad token / role mismatch (after auth_result ok=false)
CLOSE_AUTH_TIMEOUT  = 4408   # no auth within AUTH_TIMEOUT_SECONDS
CLOSE_REPLACED      = 4409   # same character authenticated elsewhere; old socket closed
```

Module docstring carries the **PHASE-2 block** (`submit_audio_action`, `audio_chunk`, `transcript_preview`, `HostOverrideAction "skip_audio"` — deferred per REVIEW §2c Q3; additive when revived) and the auth-flow contract (below).

### 2. Auth handshake (frozen behavior spec, implemented in V4/V5 hub)

1. Client connects `wss://<ip>:8000/ws/{room_code}` — **no query params**. Hub accepts upgrade, marks socket unauthenticated, starts 10 s timer.
2. First message MUST be `auth`. Any other message while unauthenticated → close `4401 "auth_required"`.
3. Validation: `role="player"` → look up `player_token` for the room (source of truth: V1/V4 player-session store — see OQ2; constant-time `secrets.compare_digest`); `role="host"` → compare against campaign host-token hash (V1 adds `host_token_hash` column — OQ1).
4. Success → bind identity; send `AuthResultMessage(ok=True, role=..., character_id=...)`. **Player rotation**: generate `secrets.token_urlsafe(32)`, persist to `characters.player_token`, include in `auth_result.player_token`; hub closes any older socket for that character (`4409`). Host token: static (LAN, delivered out-of-band at campaign creation).
5. Failure → `AuthResultMessage(ok=False, error=<code>)` then close (`4402`); timeout → close `4408` (no result frame).
6. On every successful (re)auth the hub sends a fresh `state_snapshot` to that socket — doubles as reconnect catch-up (plan line 527 "Reconnecting client").

### 3. `backend/app/ws/snapshot.py` — whitelist builder

```python
def build_state_snapshot(*, campaign: Mapping[str, Any], location: Mapping[str, Any] | None,
    grid_tiles: Sequence[Mapping[str, Any]], grid_entities: Sequence[Mapping[str, Any]],
    interactables: Sequence[Mapping[str, Any]], characters: Sequence[Mapping[str, Any]],
    quests: Sequence[Mapping[str, Any]], world_clocks: Sequence[Mapping[str, Any]]) -> StateSnapshotMessage
```

Extracts **named columns only** (`campaign.get("world_day")`, never row splat); parses no JSON itself (V4 repository hands back parsed structures; `grid_tiles` maps DB tile rows → `GridTile{x,y,walkable,revealed}`). Also `filter_snapshot_for_player(snap) -> StateSnapshotMessage` (drops `is_hidden` entities) for the hub. `extra="forbid"` on `StateSnapshotMessage` makes accidental splat-construction raise loudly.

### 4. `backend/app/ai/schemas.py` — LLM contracts (server-only, NOT TS-mirrored)

Module docstring: these models validate LLM output consumed server-side; they must never be WS-serialized. All models `extra="forbid"` (structure strict; repair loop handles).

**Normalizers** (module-level, used via `field_validator(mode="before")`; error messages list allowed values so the repair loop is actionable):

- `normalize_ability(v)`: strip/lower → `{"strength","str"}→"STR"`, `dexterity/dex→DEX`, `constitution/con→CON`, `intelligence/int→INT`, `wisdom/wis→WIS`, `charisma/cha→CHA`; unknown → `ValueError`. (`Ability = Literal["STR","DEX","CON","INT","WIS","CHA"]`.) Evidence: strata C7b emitted `"dexterity"`.
- `normalize_skill(v)`: split on `[_\s-]+`, capitalize words except small words `{of,the,and,a,an,in,on,at,to,for,or}` → `"sleight_of_hand"` → `"Sleight of Hand"`, idempotent. Display-only (engine mechanics use ability+dc) — documented.

**Pass 1** (plan §9 lines 548–584):

- `RequiredCheck`: `check_id: str (≥1)`, `character_id: str (≥1)`, `ability: Ability` (normalized), `skill: str | None = None` (normalized when present), `dc: int = Field(ge=1, le=30)`, `reason: str (1..500)`.
- 10 mutation models, discriminated on `type` (exact plan example set):
  1. `HpDeltaMutation` `"hp_delta"`: `target_id`, `delta: int`, `vfx: str | None`, `reason: str | None`
  2. `EntityHpDeltaMutation` `"entity_hp_delta"`: `entity_id`, `delta: int`, `vfx`, `reason`
  3. `EntityMoveMutation` `"entity_move"`: `entity_id`, `to_x: int (ge=0)`, `to_y: int (ge=0)` (walkability = engine/rules.py), `reason`
  4. `InteractableUpdateMutation` `"interactable_update"`: `interactable_id`, `new_state: str (≥1)`, `vfx`
  5. `InventoryAddMutation` `"inventory_add"`: `target_id`, `item: ItemSpec{name: str (1..100), qty: int (ge=1, le=99), tags: list[str] = []}`
  6. `NpcDispositionMutation` `"npc_disposition"`: `npc_id`, `character_id: str | None = None`, `delta: int (ge=-100, le=100)`, `new_fact: str | None = None`
  7. `QuestAdvanceMutation` `"quest_advance"`: `quest_id`, `new_stage_id: str (≥1)`, `status: QuestStatus`
  8. `ClockTickMutation` `"clock_tick"`: `clock_id`, `delta: int (ge=-20, le=20)`, `reason`
  9. `WorldEnvironmentMutation` `"world_environment"`: `time_of_day: TimeOfDay | None`, `weather: Weather | None`, `mood: str | None` — `model_validator`: ≥1 non-null
  10. `MovePartyMutation` `"move_party"`: `location_id: str (≥1)`
  - `Mutation = Annotated[Union[...10...], Field(discriminator="type")]`; `reason` optional uniformly.
- `PostRollGuidance`: `on_success: str (1..1000)`, `on_failure: str (1..1000)`.
- `AdjudicationResult`: `required_checks: list[RequiredCheck] = []`, `immediate_mutations: list[Mutation] = []`, `post_roll_guidance: PostRollGuidance | None = None`, `new_world_facts: list[str] = []`; `model_validator(mode="after")`: `check_id` uniqueness. (D9 leniency rationale: each spurious repair retry = one extra generation on the shared parallel-1 slot.)

**Pass 0** (plan §9 lines 542–547; offline → exact plan counts, strict):

- **0A** `WorldGen0A`: `title: str`, `setting_summary: str (≥20)`, `gm_secret_plot: str (1..2000)` ⚠️ **SERVER-ONLY**, `factions: list[FactionGen]` exactly 3 (`FactionGen{name: str (1..80), goal: str (1..300)}`), `locations: list[LocationGen]` exactly 5 (`LocationGen{name, region, biome, mood, backdrop_id, description: str bounded, connected_location_indices: list[int] = []}`); validator: indices ∈ `[0,5)`. LLM references by **index** — it never sees server UUIDs; V7 maps indices→ids.
- **0B** `WorldGen0B`: `npcs: list[NpcGen]` 6–8 (`NpcGen{name, role, faction_index: int | None, location_index: int | None, disposition: int (-100..100, default 0), personality: str, secrets: list[str] = []  # GM-facing server-only, known_facts: list[str] = [], portrait_id: str | None = None}`), `quests: list[QuestGen]` exactly 3 with exactly one `"main"` (`QuestGen{title, quest_type: Literal["main","side"], summary, stages: list[QuestStageGen] (≥2), reward_text: str | None}`; `QuestStageGen{stage_id, title, description, on_success_stage: str | None, on_failure_stage: str | None}`); validator: every transition target ∈ stage_ids ∪ {None} (fail-forward integrity).
- **0C** `WorldGen0C`: `clocks: list[WorldClockGen]` exactly 3 (`{name, segments_total: int (ge=4, le=12, default 6), trigger_description: str, faction_index: int | None}`), `opening_narration: str (50..4000)` (streaming is V5's concern; schema takes full text).
- `backdrop_id`/`portrait_id`/`sprite_id` stay free strings; manifest-validated fallback mapping is V5/V7 job (out of schema scope).

Consumer obligations (V5/V7 `llm_client.py`, noted for continuity, not V0.2): slot-aware dispatch (`GET /slots` `is_processing` + `GET /status`, queue when busy, 1 retry on 503), doubling-retry (≤3, cap 4096) on empty+`finish_reason=length` / 502 `structured_output_failed`, 1-retry JSON repair feeding Pydantic errors back. Pass 1: `thinking_budget_tokens` integer (low→128–256) or `reasoning_effort:"none"` + repair; worldgen: default thinking.

### 5. `frontend/src/types/protocol.ts` — mirror + machine-parseable conventions

Replaces the stub. Header comment states the **parser-enforced conventions** (violation fails the parity test loudly — that's the point):

- One `export interface XxxMessage { ... }` per message and `export interface Xxx { ... }` per shared shape; names **identical** to Python classes.
- One field per line: `field_name: type_string;` — no inline object literals, no `?` optionals (optional wire fields are `Type | null`; Pydantic emits the key with `null`).
- String-literal unions inline on one line; aliases `export type GamePhase = "LOBBY" | ...;` (single line or leading-`|` multiline).
- `export type ClientMessage = AuthMessage | CreateCharacterMessage | ... ;` (8 members) and `export type ServerMessage = AuthResultMessage | ... ;` (9 members), one member per line.
- snake_case wire fields exactly; TS unions: `GamePhase, TimeOfDay, Weather, DiceOutcome, HostOverrideAction, QuestStatus, AuthRole, AuthErrorCode`; shared: the 15 models above; `ClientMessage`/`ServerMessage` unions. A comment marks the phase-2 exclusions (no TS types for voice messages).

### 6. Manifest + parity test (R4)

`backend/app/ws/protocol_manifest.py`: `build_manifest() -> dict` walks `C2S_MODELS/S2C_MODELS/SHARED_MODELS/ENUM_TYPES`; **single derivation point** `py_type_to_ts()`: `int→number`, `str→string`, `bool→boolean`, `Literal[a,b]→"a" | "b"` (declaration order), `X | None→"<ts> | null"`, `list[X]→<ts>X[]`, `dict[str,X]→Record<string, <ts>X>`, model refs→class name. Output shape:

```json
{"protocol_version": 1,
 "c2s": {"auth": {"interface": "AuthMessage", "fields": {"type": "\"auth\"", "role": "\"host\" | \"player\"", "host_token": "string | null", "player_token": "string | null"}}, ...},
 "s2c": {...}, "enums": {"GamePhase": "\"LOBBY\" | ..."}, "shared": {"Point": {"fields": {"x": "number", "y": "number"}}, ...}}
```

`backend/scripts/export_protocol_manifest.py` writes it to `docs/protocol-manifest.json` (repo root via `Path(__file__).resolve().parents[2]`); committed.

`backend/tests/test_protocol_parity.py` — parsing strategy: pure-regex, no TS compiler dependency. Interface blocks: `re.finditer(r"^export interface (\w+) \{(.*?)^\}", src, re.M | re.S)`; field lines `^\s*(\w+): (.+);` (strip `//` and `/* */` first); type aliases: capture `export type (\w+) =` up to first `;`, join, split on `|`. Tests:

1. `test_manifest_is_current` — regenerate in-memory == committed JSON (fails on backend drift since last export).
2. `test_message_sets_match` — TS `ClientMessage`/`ServerMessage` member sets == manifest `c2s`/`s2c` key sets, **both directions** (no missing/extra).
3. `test_fields_match` — per message: parsed field dict == manifest fields dict (name+type-string equality; union members compared as sets, order-insensitive; field order-insensitive).
4. `test_shared_and_enums_match` — shared interfaces and enum alias strings == manifest.
5. `test_phase2_absent` — neither side contains `submit_audio_action|audio_chunk|transcript_preview|skip_audio`.
6. `test_no_forbidden_fields` — recursive walk of all WS model fields: none named `gm_secret_plot`, `pending_director_note`, `trigger_description`, `oracle_seeds_json`, `voice_id`, `secrets`, `host_token_hash`.

`tsc --noEmit` (gate) guarantees TS-side validity; pytest guarantees cross-side equality; either side drifting fails the suite.

### 7. Other tests

- `test_protocol_roundtrip.py`: valid sample dict for all 17 types → `TypeAdapter` validate → `model_dump` → re-validate equals; negatives: unknown `type` → `ProtocolError`; `host_override action="skip_audio"` → validation error (D5 testable); missing discriminator → error; extra unknown field tolerated (`extra="ignore"`).
- `test_snapshot_leak.py`: fake campaign row with `gm_secret_plot="PLOT_SENTINEL_XYZ"` + `pending_director_note` + `oracle_seeds_json` → built snapshot JSON contains neither the field names nor the sentinel; `StateSnapshotMessage` has no such `model_fields`; extra-key construction raises (`extra="forbid"`); `filter_snapshot_for_player` drops `is_hidden` entities.
- `test_ai_schemas.py`: `normalize_ability("dexterity"|"DEX"|" Dex ")=="DEX"`, invalid raises; `normalize_skill("sleight_of_hand")=="Sleight of Hand"` (idempotent, `"Armour of..."`-style small-words check); full `AdjudicationResult` sample from plan §9 parses; duplicate `check_id` rejected; each of the 10 mutation types parses + wrong-type discriminated rejection; `WorldGen0A/0B/0C` valid samples + count violations (4 factions, 7 NPCs→ok/9→reject, 2 quests→reject, 2 mains→reject, bad stage transition→reject); `gm_secret_plot` present on `WorldGen0A` but absent from every WS model.

## Risks / Open questions

- **OQ1 (dispatcher/V1):** host-token storage — `campaigns` has no host-token column; V1 must add `host_token_hash` (or equivalent). V0.2 freezes only the wire shape.
- **OQ2 (V4):** pre-creation player-token issuance — `characters.player_token` only exists after `create_character`, but auth precedes it. V4 needs a join-token mechanism (REST-issued, separate session store or placeholder row). Contract only assumes "server can validate a player_token for the room".
- **OQ3 (V4/V5):** no `create_character` ack and no generic error channel in the frozen set (plan-faithful); clients rely on follow-up `state_snapshot`/`player_ready`. If UX needs explicit errors, add an S2C message via the parity-update process.
- **GridTile is the likeliest re-freeze point** — DB `grid_tiles_json` shape is V2's (M2) to define; the wire `GridTile{x,y,walkable,revealed}` may need additive fields. Additive changes are allowed only through: edit `protocol.py` + TS + regenerate manifest + parity green (documented in the TS header).
- `DicePromptMessage.checks` carries no `ability` (plan-exact); UI can map skill→ability client-side. Additive later if wanted.
- R3 second half: narration *content* leaking the plot is not structurally preventable by the contract — the outbound narration filter is a V5 hub obligation; the snapshot/WS-model guards here cover the structural surface.
- Worldgen exact-count strictness may cost repair retries — accepted: worldgen is offline (strata §4.1: latency irrelevant). Pass-1 top-level leniency is the inverse trade (slot latency).
- `QuestStatus` values must be kept in sync with V1's `quests.status` CHECK constraint (same file lineage; parity test can't catch SQL drift).
- Task-text path `frontend/types/protocol.ts` vs scaffold reality `frontend/src/types/protocol.ts` — using the latter (tsconfig `include: ["src"]`; the stub lives there).
- Pydantic unpinned in pyproject; v2 semantics assumed (uv.lock resolves current 2.x). `AbilityScores` field literally named `int` works but is visually odd — accepted, TS mirrors it.

## Implementation checklist

- [ ] **1.** Create `backend/app/ws/protocol.py`: enums/type-aliases (D-list above), 15 shared models, 17 message models (`extra="ignore"` except `StateSnapshotMessage` `extra="forbid"`), `C2S_MODELS`/`S2C_MODELS`/`SHARED_MODELS`/`ENUM_TYPES` registries, `CLIENT_ENVELOPE`/`SERVER_ENVELOPE` discriminated unions, `parse_c2s`, `PROTOCOL_VERSION`, close-code constants, `AUTH_TIMEOUT_SECONDS`, PHASE-2 comment block (voice msgs + `skip_audio`), auth-flow + `secrets.SystemRandom` normative docstrings. Verify: `cd backend && uv run python -c "from app.ws.protocol import CLIENT_ENVELOPE, SERVER_ENVELOPE, C2S_MODELS, S2C_MODELS; assert len(C2S_MODELS) == 8 and len(S2C_MODELS) == 9"`
- [ ] **2.** Create `backend/app/ws/snapshot.py`: `build_state_snapshot()` (whitelist column extraction per signature in §3) + `filter_snapshot_for_player()`. Verify: `cd backend && uv run python -c "from app.ws.snapshot import build_state_snapshot, filter_snapshot_for_player"`
- [ ] **3.** Create `backend/app/ai/schemas.py`: `normalize_ability`, `normalize_skill`, `Ability`, `RequiredCheck`, `ItemSpec`, 10 mutation models + `Mutation` union, `PostRollGuidance`, `AdjudicationResult` (dup-check_id validator), `FactionGen`, `LocationGen`, `WorldGen0A`, `QuestStageGen`, `QuestGen`, `NpcGen`, `WorldGen0B`, `WorldClockGen`, `WorldGen0C` — all `extra="forbid"`, worldgen counts strict per §4. Verify: `cd backend && uv run python -c "from app.ai.schemas import AdjudicationResult, WorldGen0A, WorldGen0B, WorldGen0C, normalize_ability, normalize_skill; assert normalize_ability('dexterity') == 'DEX' and normalize_skill('sleight_of_hand') == 'Sleight of Hand'"`
- [ ] **4.** Replace `frontend/src/types/protocol.ts` stub with the full mirror per §5 conventions (17 `*Message` interfaces, 15 shared interfaces, 8 type aliases, `ClientMessage`/`ServerMessage` unions, conventions header, phase-2 exclusion comment; **no** ai/schemas types). Verify: `cd frontend && npx tsc --noEmit`
- [ ] **5.** Create `backend/app/ws/protocol_manifest.py` (`build_manifest`, `py_type_to_ts`, `write_manifest`) and `backend/scripts/export_protocol_manifest.py` (CLI writing `docs/protocol-manifest.json` via `parents[2]`). Run it, then verify: `cd backend && uv run python scripts/export_protocol_manifest.py && python3 -m json.tool ../docs/protocol-manifest.json > /dev/null && echo MANIFEST_OK`
- [ ] **6.** Create `backend/tests/test_protocol_roundtrip.py` (samples for all 17 types; negatives: unknown type, `skip_audio` rejection, missing `type`, extra-field tolerance). Verify: `cd backend && uv run pytest tests/test_protocol_roundtrip.py -q`
- [ ] **7.** Create `backend/tests/test_snapshot_leak.py` (sentinel non-leak, forbidden `model_fields`, `extra="forbid"` splat rejection, hidden-entity filter). Verify: `cd backend && uv run pytest tests/test_snapshot_leak.py -q`
- [ ] **8.** Create `backend/tests/test_ai_schemas.py` (normalizer drift cases incl. `"dexterity"`/`"sleight_of_hand"` from strata C7b; plan §9 sample parses; all 10 mutation types; duplicate check_id; worldgen count/graph validators). Verify: `cd backend && uv run pytest tests/test_ai_schemas.py -q`
- [ ] **9.** Create `backend/tests/test_protocol_parity.py` (6 tests per §6, regex parser + both-direction set/field comparison + manifest freshness + phase-2 absence + forbidden-field walk). Verify: `cd backend && uv run pytest tests/test_protocol_parity.py -q` — must fail if either side is edited out of sync (sanity-check by temporarily adding a field to one side, confirm red, revert).
- [ ] **10.** Full gates: `cd backend && uv run pytest` and `cd frontend && npx tsc --noEmit && npm run build` — both green.
- [ ] **11.** Commit: `git add backend/app/ws/protocol.py backend/app/ws/snapshot.py backend/app/ws/protocol_manifest.py backend/scripts/export_protocol_manifest.py backend/app/ai/schemas.py backend/tests frontend/src/types/protocol.ts docs/protocol-manifest.json && git commit -m "V0.2: freeze WS + AI contracts with TS mirror and parity tests"` (message per repo convention; orchestrator updates PROGRESS.md separately).

## Implementation deviation (backend-worker, 2026-12-11)

- **`AbilityScores.int` field**: the design's "`int: int` annotation is legal — annotate before shadowing" does not hold under CPython: for `x: T = v` in a class body, CPython evaluates and *stores* `v` under the name `x` **before** evaluating the annotation `T` (verified via `dis`). `int: int = Field(...)` therefore resolves its own annotation to the FieldInfo and pydantic raises `unevaluable-type-annotation`. Realization with identical wire shape (keys, types, `ge=1, le=30`, required, declaration order `str/dex/con/int/wis/cha`): bare `Annotated[int, Field(ge=1, le=30)]` annotations (no `= value` → no class-namespace binding → no shadowing). Documented in `protocol.py` code comments.
- **`build_state_snapshot` grid nullability (completion, 2026-12-11)**: the committed builder always emitted an empty `GridSnapshot`; the frozen contract (§1 S2C #2) specifies `grid: GridSnapshot | None` — **null pre-`WORLD_GEN`**. The builder now emits `None` when no grid rows exist (mirrors the §3 `location=None` handling; `filter_snapshot_for_player` guards `None`). TS mirror and committed manifest were already nullable (`GridSnapshot | null`) — no TS/manifest change needed; parity green.
