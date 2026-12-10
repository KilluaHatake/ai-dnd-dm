/**
 * FROZEN WebSocket contract mirror (V0.2) — frontend/types/protocol.ts
 *
 * Generated in lockstep with backend/app/ws/protocol.py (design of record:
 * docs/contract-freeze.md). Cross-side equality is enforced by
 * backend/tests/test_protocol_parity.py against docs/protocol-manifest.json;
 * `tsc --noEmit` guarantees TS validity. Do not drift.
 *
 * PARSER-ENFORCED CONVENTIONS (violating any of these fails the parity test
 * loudly — that is the point; keep them when editing):
 *   - One `export interface Xxx { ... }` per message/shared shape; names are
 *     IDENTICAL to the Python class names.
 *   - One field per line: `field_name: type_string;` — no inline object
 *     literals, no `?` optionals (optional wire fields are `Type | null`;
 *     Pydantic emits the key with `null`, never omits it).
 *   - String-literal unions inline on ONE line; type aliases as
 *     `export type GamePhase = "LOBBY" | ...;` (single line or leading-`|`
 *     multiline; the parser captures up to the first `;`).
 *   - `export type ClientMessage = ...;` (8 members) and
 *     `export type ServerMessage = ...;` (9 members), one member per line.
 *   - Wire fields are snake_case exactly as on the Python side.
 *
 * SCOPE (decision D8): WS envelopes ONLY. backend/app/ai/schemas.py
 * (Pass 0/Pass 1 LLM contracts) is server-internal and deliberately NOT
 * mirrored here — clients only see its derivatives (dice_prompt,
 * state_delta_applied, state_snapshot).
 *
 * PHASE-2 EXCLUSIONS (voice deferred, REVIEW §2c Q3 — decisions D5/D6):
 * there are NO TS types for `submit_audio_action`, `audio_chunk`,
 * `transcript_preview`, and `HostOverrideAction` has no `skip_audio` member.
 * Reviving them later is an additive change: edit protocol.py + this file +
 * regenerate docs/protocol-manifest.json (`uv run python
 * scripts/export_protocol_manifest.py`) + parity green + tsc green.
 */

// ---------------------------------------------------------------------------
// Type aliases (mirror of app/ws/protocol.py ENUM_TYPES)
// ---------------------------------------------------------------------------

export type GamePhase = "LOBBY" | "WORLD_GEN" | "NARRATING" | "COLLECTING_ACTIONS" | "ADJUDICATING" | "ROLLING_DICE" | "RESOLVING";
export type TimeOfDay = "morning" | "afternoon" | "dusk" | "midnight";
export type Weather = "clear" | "rain" | "fog" | "storm" | "snow";
export type QuestStatus = "available" | "active" | "completed" | "failed";
export type DiceOutcome = "critical_success" | "success" | "failure" | "critical_failure";
export type HostOverrideAction = "force_end_input" | "pause" | "rewind_last_turn" | "regenerate_last_turn" | "trigger_long_rest";
export type AuthRole = "host" | "player";
export type AuthErrorCode = "unknown_room" | "invalid_token" | "role_mismatch" | "timeout" | "internal";

// ---------------------------------------------------------------------------
// Shared shapes (mirror of app/ws/protocol.py SHARED_MODELS)
// ---------------------------------------------------------------------------

export interface Point {
  x: number;
  y: number;
}

export interface AbilityScores {
  str: number;
  dex: number;
  con: number;
  int: number;
  wis: number;
  cha: number;
}

export interface CampaignPublicState {
  room_code: string;
  title: string;
  setting_summary: string;
  tone: string;
  world_day: number;
  time_of_day: "morning" | "afternoon" | "dusk" | "midnight";
  weather: "clear" | "rain" | "fog" | "storm" | "snow";
  phase: "LOBBY" | "WORLD_GEN" | "NARRATING" | "COLLECTING_ACTIONS" | "ADJUDICATING" | "ROLLING_DICE" | "RESOLVING";
  turn_number: number;
}

export interface ActiveLocation {
  location_id: string;
  name: string;
  biome: string;
  mood: string;
  backdrop_id: string;
}

export interface GridTile {
  x: number;
  y: number;
  walkable: boolean;
  revealed: boolean;
}

export interface GridEntityPublic {
  entity_id: string;
  name: string;
  kind: "enemy" | "npc";
  x: number;
  y: number;
  hp_current: number;
  hp_max: number;
  sprite_id: string;
  is_hostile: boolean;
  is_alive: boolean;
  is_hidden: boolean;
}

export interface InteractablePublic {
  interactable_id: string;
  name: string;
  state: string;
  x: number;
  y: number;
}

export interface GridSnapshot {
  tiles: GridTile[];
  entities: GridEntityPublic[];
  interactables: InteractablePublic[];
}

export interface PartyMemberHUD {
  character_id: string;
  name: string;
  player_name: string;
  race: string;
  char_class: string;
  level: number;
  hp_current: number;
  hp_max: number;
  armor_class: number;
  pos_x: number;
  pos_y: number;
  stats: AbilityScores;
  token_color: string;
  sprite_id: string;
  portrait_id: string;
  conditions: string[];
  is_alive: boolean;
}

export interface QuestPublic {
  quest_id: string;
  title: string;
  quest_type: "main" | "side";
  status: "available" | "active" | "completed" | "failed";
  current_stage_id: string | null;
}

export interface WorldClockPublic {
  clock_id: string;
  name: string;
  segments_filled: number;
  segments_total: number;
  is_triggered: boolean;
}

export interface DiceCheck {
  check_id: string;
  character_id: string;
  skill: string;
  dc: number;
  reason: string;
  modifier: number;
}

export interface TokenMove {
  entity_id: string;
  path: Point[];
}

export interface InteractableUpdate {
  interactable_id: string;
  new_state: string;
}

export interface DeltaBadge {
  label: string;
  target_x: number;
  target_y: number;
  source_x: number | null;
  source_y: number | null;
  vfx: string | null;
}

// ---------------------------------------------------------------------------
// Client -> Server messages (mirror of C2S_MODELS; 8 in v1)
// ---------------------------------------------------------------------------

export interface AuthMessage {
  type: "auth";
  role: "host" | "player";
  host_token: string | null;
  player_token: string | null;
}

export interface CreateCharacterMessage {
  type: "create_character";
  name: string;
  race: string;
  char_class: string;
  stats: AbilityScores;
  backstory: string;
  sprite_id: string | null;
  portrait_id: string | null;
}

export interface StartCampaignMessage {
  type: "start_campaign";
  theme_prompt: string | null;
  lore_pack_id: string | null;
}

export interface ConfirmActionMessage {
  type: "confirm_action";
  move_to: Point | null;
  target_kind: string | null;
  target_id: string | null;
  quick_action: string | null;
  text: string | null;
  is_whisper: boolean;
}

export interface SubmitDiceRollMessage {
  type: "submit_dice_roll";
  check_id: string;
}

export interface NarrationPlaybackDoneMessage {
  type: "narration_playback_done";
  turn_number: number;
}

export interface HostDirectorNoteMessage {
  type: "host_director_note";
  note: string;
}

export interface HostOverrideMessage {
  type: "host_override";
  action: "force_end_input" | "pause" | "rewind_last_turn" | "regenerate_last_turn" | "trigger_long_rest";
}

// ---------------------------------------------------------------------------
// Server -> Client messages (mirror of S2C_MODELS; 9 in v1)
// ---------------------------------------------------------------------------

export interface AuthResultMessage {
  type: "auth_result";
  ok: boolean;
  role: "host" | "player" | null;
  error: "unknown_room" | "invalid_token" | "role_mismatch" | "timeout" | "internal" | null;
  character_id: string | null;
  player_token: string | null;
}

export interface StateSnapshotMessage {
  type: "state_snapshot";
  campaign: CampaignPublicState;
  location: ActiveLocation | null;
  grid: GridSnapshot | null;
  party: PartyMemberHUD[];
  quests: QuestPublic[];
  world_clocks: WorldClockPublic[];
}

export interface GridUpdateMessage {
  type: "grid_update";
  turn_number: number;
  token_moves: TokenMove[];
  revealed_tiles: Point[];
  interactables_updated: InteractableUpdate[];
  reachable_tiles: Point[];
}

export interface PhaseChangedMessage {
  type: "phase_changed";
  phase: "LOBBY" | "WORLD_GEN" | "NARRATING" | "COLLECTING_ACTIONS" | "ADJUDICATING" | "ROLLING_DICE" | "RESOLVING";
  turn_number: number;
  timer_seconds: number | null;
}

export interface PlayerReadyMessage {
  type: "player_ready";
  character_id: string;
  character_name: string;
  planned_move: Point | null;
  ready_count: number;
  total_count: number;
}

export interface DicePromptMessage {
  type: "dice_prompt";
  checks: DiceCheck[];
}

export interface DiceResultMessage {
  type: "dice_result";
  check_id: string;
  character_id: string;
  natural_roll: number;
  modifier: number;
  total: number;
  dc: number;
  outcome: "critical_success" | "success" | "failure" | "critical_failure";
}

export interface NarrationTextChunkMessage {
  type: "narration_text_chunk";
  turn_number: number;
  speaker: string;
  portrait_id: string | null;
  text_delta: string;
}

export interface StateDeltaAppliedMessage {
  type: "state_delta_applied";
  badges: DeltaBadge[];
}

// ---------------------------------------------------------------------------
// Envelope unions (mirror of CLIENT_ENVELOPE / SERVER_ENVELOPE)
// ---------------------------------------------------------------------------

export type ClientMessage =
  | AuthMessage
  | CreateCharacterMessage
  | StartCampaignMessage
  | ConfirmActionMessage
  | SubmitDiceRollMessage
  | NarrationPlaybackDoneMessage
  | HostDirectorNoteMessage
  | HostOverrideMessage;

export type ServerMessage =
  | AuthResultMessage
  | StateSnapshotMessage
  | GridUpdateMessage
  | PhaseChangedMessage
  | PlayerReadyMessage
  | DicePromptMessage
  | DiceResultMessage
  | NarrationTextChunkMessage
  | StateDeltaAppliedMessage;
