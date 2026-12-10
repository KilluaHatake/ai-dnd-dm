"""FROZEN WebSocket contract (V0.2) — the single source of truth for wire messages.

Design of record: ``docs/contract-freeze.md`` (architect, 2026-12-11). Mirrored by
``frontend/src/types/protocol.ts``; cross-side equality is enforced by
``backend/tests/test_protocol_parity.py`` against the committed
``docs/protocol-manifest.json``. Do not drift: any change goes through
protocol.py + TS mirror + manifest re-export + parity green (additive changes only
in v1; see "Re-freeze policy" below).

Envelope shape (decision D1): flat tagged union — every field, including the
``type`` discriminator, lives at the top level. Wire names are native snake_case
Pydantic field names (D2): no alias generator. Unknown extra keys are ignored
(``extra="ignore"``) for forward compatibility, EXCEPT ``StateSnapshotMessage``
which is ``extra="forbid"`` — the structural R3 guarantee that no secret column
can ever ride a snapshot by accident.

PHASE-2 (deferred per REVIEW §2c Q3 — voice is out of v1 scope; these are
deliberately ABSENT from the v1 registries and from the TS mirror; a parity test
asserts their absence so they cannot sneak back in. Reviving them later is an
additive Literal-union extension, i.e. backward-compatible):

  * ``submit_audio_action`` (C2S) — binary/base64 voice input for whisper.cpp
  * ``audio_chunk`` (S2C) — streamed TTS audio for the host TV / opted-in phones
  * ``transcript_preview`` (S2C) — STT transcript echo to the speaking player
  * ``HostOverrideAction "skip_audio"`` — with no audio queue in v1 there is
    nothing to skip; ``narration_playback_done`` already unlocks
    ``COLLECTING_ACTIONS`` (decision D5).

AUTH HANDSHAKE (frozen behavior spec — implemented in the V4/V5 hub, frozen here
as wire shapes + close codes; decision D3):

  1. Client connects ``wss://<ip>:8000/ws/{room_code}`` — path param only, NO
     query-string secrets. Hub accepts the upgrade, marks the socket
     unauthenticated, starts a ``AUTH_TIMEOUT_SECONDS`` timer.
  2. First message MUST be ``auth``. Any other message while unauthenticated →
     close ``CLOSE_AUTH_REQUIRED`` ("auth_required").
  3. Validation: ``role="player"`` → look up the room's ``player_token``
     (source of truth: V1/V4 player-session store, open question OQ2; compare
     with ``secrets.compare_digest``). ``role="host"`` → compare against the
     campaign host-token hash (V1 adds ``host_token_hash`` — open question OQ1).
  4. Success → bind identity, send ``AuthResultMessage(ok=True, ...)``.
     PLAYER TOKEN ROTATION: generate ``secrets.token_urlsafe(32)``, persist to
     ``characters.player_token``, return it in ``auth_result.player_token``; the
     hub closes any older socket for that character with ``CLOSE_REPLACED``.
     Host token is static (LAN; delivered out-of-band at campaign creation).
  5. Failure → ``AuthResultMessage(ok=False, error=<code>)`` then close
     ``CLOSE_AUTH_FAILED``; timeout → close ``CLOSE_AUTH_TIMEOUT`` (no result).
  6. On every successful (re)auth the hub sends a fresh ``state_snapshot`` to
     that socket — this doubles as reconnect catch-up (plan §8 "Reconnecting
     client").

NORMATIVE DICE RULE (REVIEW §5): the ``submit_dice_roll`` handler MUST draw with
``secrets.SystemRandom().randint(1, 20)`` — never ``random`` (player-facing dice
must be cryptographically secure). Enforced in V4; the schema only carries the
``check_id``.

RE-FREEZE POLICY (additive changes only, through this exact pipeline):
  1. edit this file (+ ``frontend/src/types/protocol.ts`` mirror)
  2. ``cd backend && uv run python scripts/export_protocol_manifest.py``
  3. ``uv run pytest tests/test_protocol_parity.py`` green
  4. ``cd frontend && npx tsc --noEmit`` green
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

# ---------------------------------------------------------------------------
# Type aliases (decision D2: ability codes etc. are enum VALUES, never field
# names). Mirrored 1:1 as TS type aliases in frontend/src/types/protocol.ts.
# ---------------------------------------------------------------------------

#: Exact plan §8 turn-lifecycle phases.
GamePhase = Literal[
    "LOBBY", "WORLD_GEN", "NARRATING", "COLLECTING_ACTIONS", "ADJUDICATING", "ROLLING_DICE", "RESOLVING"
]
#: plan §4A campaigns comments.
TimeOfDay = Literal["morning", "afternoon", "dusk", "midnight"]
Weather = Literal["clear", "rain", "fog", "storm", "snow"]
#: V1 must keep these in sync with the quests.status CHECK constraint (plan §4A).
QuestStatus = Literal["available", "active", "completed", "failed"]
#: Server-computed: natural 20 → critical_success; natural 1 → critical_failure;
#: total >= dc → success; else failure.
DiceOutcome = Literal["critical_success", "success", "failure", "critical_failure"]
#: PHASE-2 would add "skip_audio" here (voice deferred, REVIEW §2c Q3, decision D5).
HostOverrideAction = Literal[
    "force_end_input", "pause", "rewind_last_turn", "regenerate_last_turn", "trigger_long_rest"
]
AuthRole = Literal["host", "player"]
AuthErrorCode = Literal["unknown_room", "invalid_token", "role_mismatch", "timeout", "internal"]

# ---------------------------------------------------------------------------
# Shared models (all extra="ignore"; StateSnapshotMessage is the forbid exception).
# ---------------------------------------------------------------------------


class Point(BaseModel):
    """Grid coordinate."""

    model_config = ConfigDict(extra="ignore")

    x: int
    y: int


class AbilityScores(BaseModel):
    """The six ability scores; lowercase wire keys (D2).

    NOTE (implementation deviation from the design text, see
    docs/contract-freeze.md §"Implementation deviation"): the design proposed
    ``int: int = Field(ge=1, le=30)`` claiming "annotate before shadowing".
    CPython does the opposite for ``x: T = v`` in a class body — it evaluates
    and STORES ``v`` under the name ``x`` BEFORE evaluating the annotation
    ``T`` (verified via ``dis``), so ``int: int = Field(...)`` resolves its own
    annotation to the FieldInfo and pydantic rejects the class. Bare
    ``Annotated[int, Field(...)]`` annotations (no ``= value`` → no class
    namespace binding → no shadowing, for ANY field) realize the identical
    wire shape: keys str/dex/con/int/wis/cha, all required ints in 1..30.
    """

    model_config = ConfigDict(extra="ignore")

    str: Annotated[int, Field(ge=1, le=30)]
    dex: Annotated[int, Field(ge=1, le=30)]
    con: Annotated[int, Field(ge=1, le=30)]
    int: Annotated[int, Field(ge=1, le=30)]
    wis: Annotated[int, Field(ge=1, le=30)]
    cha: Annotated[int, Field(ge=1, le=30)]


class CampaignPublicState(BaseModel):
    """Player-safe campaign summary for ``state_snapshot``.

    NEVER carries ``gm_secret_plot``, ``pending_director_note`` or
    ``oracle_seeds_json`` (R3 / decision D7). Server-internal state that feeds
    LLM prompts lives in a different type domain (ai/schemas.py + V4 repos)
    and is never WS-serialized.
    """

    model_config = ConfigDict(extra="ignore")

    room_code: str
    title: str
    setting_summary: str
    tone: str
    world_day: int
    time_of_day: TimeOfDay
    weather: Weather
    phase: GamePhase
    turn_number: int


class ActiveLocation(BaseModel):
    """Current location summary (player-safe fields only)."""

    model_config = ConfigDict(extra="ignore")

    location_id: str
    name: str
    biome: str
    mood: str
    backdrop_id: str


class GridTile(BaseModel):
    """One grid tile. Likeliest re-freeze point: the DB tile-row shape is V2's
    (M2) to define; additive fields may land here through the re-freeze policy."""

    model_config = ConfigDict(extra="ignore")

    x: int
    y: int
    walkable: bool
    revealed: bool


class GridEntityPublic(BaseModel):
    """Player-safe view of a grid entity (enemy/NPC token)."""

    model_config = ConfigDict(extra="ignore")

    entity_id: str
    name: str
    kind: Literal["enemy", "npc"]
    x: int
    y: int
    hp_current: int
    hp_max: int
    sprite_id: str
    is_hostile: bool
    is_alive: bool
    is_hidden: bool


class InteractablePublic(BaseModel):
    """Player-safe view of an interactable object."""

    model_config = ConfigDict(extra="ignore")

    interactable_id: str
    name: str
    state: str
    x: int
    y: int


class GridSnapshot(BaseModel):
    """Full 2D grid state (null in ``state_snapshot`` pre-``WORLD_GEN``)."""

    model_config = ConfigDict(extra="ignore")

    tiles: list[GridTile]
    entities: list[GridEntityPublic]
    interactables: list[InteractablePublic]


class PartyMemberHUD(BaseModel):
    """One party member as shown on every player's HUD."""

    model_config = ConfigDict(extra="ignore")

    character_id: str
    name: str
    player_name: str
    race: str
    char_class: str
    level: int
    hp_current: int
    hp_max: int
    armor_class: int
    pos_x: int
    pos_y: int
    stats: AbilityScores
    token_color: str
    sprite_id: str
    portrait_id: str
    conditions: list[str]
    is_alive: bool


class QuestPublic(BaseModel):
    """Player-visible quest state (no GM-only internals)."""

    model_config = ConfigDict(extra="ignore")

    quest_id: str
    title: str
    quest_type: Literal["main", "side"]
    status: QuestStatus
    current_stage_id: str | None = None


class WorldClockPublic(BaseModel):
    """World clock HUD state. ``trigger_description`` is deliberately EXCLUDED
    (GM-facing; injected into Pass 2 only when a clock fires — plan §9)."""

    model_config = ConfigDict(extra="ignore")

    clock_id: str
    name: str
    segments_filled: int
    segments_total: int
    is_triggered: bool


class DiceCheck(BaseModel):
    """One pending check inside ``dice_prompt``. Plan §8 exact field set — no
    ``ability`` field (UI maps skill→ability client-side; additive later if
    wanted)."""

    model_config = ConfigDict(extra="ignore")

    check_id: str
    character_id: str
    skill: str
    dc: int
    reason: str
    modifier: int


class TokenMove(BaseModel):
    """A token's walked path (grid_update diff)."""

    model_config = ConfigDict(extra="ignore")

    entity_id: str
    path: list[Point]


class InteractableUpdate(BaseModel):
    """State change of an interactable (grid_update diff)."""

    model_config = ConfigDict(extra="ignore")

    interactable_id: str
    new_state: str


class DeltaBadge(BaseModel):
    """Floating badge / visual trigger inside ``state_delta_applied``."""

    model_config = ConfigDict(extra="ignore")

    label: str
    target_x: int
    target_y: int
    source_x: int | None = None
    source_y: int | None = None
    vfx: str | None = None


# ---------------------------------------------------------------------------
# Client -> Server messages (C2S): 8 in v1.
# ---------------------------------------------------------------------------


class AuthMessage(BaseModel):
    """First frame on every socket (decision D3 / auth handshake above).

    Exactly one token per role; the hub cross-checks (host_token for role
    "host", player_token for role "player").
    """

    model_config = ConfigDict(extra="ignore")

    type: Literal["auth"] = "auth"
    role: AuthRole
    host_token: str | None = None
    player_token: str | None = None


class CreateCharacterMessage(BaseModel):
    """Character creation during LOBBY.

    The server assigns the ``player_token`` binding, starter gear and
    ``token_color``. There is NO ack message in the frozen v1 set (plan-faithful;
    open question OQ3): the client learns the outcome via the subsequent
    ``state_snapshot`` / ``player_ready`` frames.
    """

    model_config = ConfigDict(extra="ignore")

    type: Literal["create_character"] = "create_character"
    name: str = Field(min_length=1, max_length=64)
    race: str = Field(min_length=1, max_length=64)
    char_class: str = Field(min_length=1, max_length=64)
    stats: AbilityScores
    backstory: str = Field(max_length=2000)
    sprite_id: str | None = None
    portrait_id: str | None = None


class StartCampaignMessage(BaseModel):
    """Host-only trigger for ``LOBBY -> WORLD_GEN`` (plan §8; decision D4)."""

    model_config = ConfigDict(extra="ignore")

    type: Literal["start_campaign"] = "start_campaign"
    theme_prompt: str | None = Field(default=None, max_length=500)
    lore_pack_id: str | None = None


class ConfirmActionMessage(BaseModel):
    """A player's locked-in turn action.

    All-null payload = pass/wait (the engine decides what that means; the schema
    stays permissive).
    """

    model_config = ConfigDict(extra="ignore")

    type: Literal["confirm_action"] = "confirm_action"
    move_to: Point | None = None
    target_kind: str | None = Field(default=None, max_length=40)
    target_id: str | None = None
    quick_action: str | None = Field(default=None, max_length=64)
    text: str | None = Field(default=None, max_length=500)
    is_whisper: bool = False


class SubmitDiceRollMessage(BaseModel):
    """Player taps "Roll d20" for a pending check.

    NORMATIVE (REVIEW §5): the V4 handler MUST draw the natural roll with
    ``secrets.SystemRandom().randint(1, 20)`` — never ``random``; player-facing
    dice are security-relevant. The schema carries only the ``check_id``.
    """

    model_config = ConfigDict(extra="ignore")

    type: Literal["submit_dice_roll"] = "submit_dice_roll"
    check_id: str = Field(min_length=1)


class NarrationPlaybackDoneMessage(BaseModel):
    """Host audio queue finished → unlocks ``COLLECTING_ACTIONS``."""

    model_config = ConfigDict(extra="ignore")

    type: Literal["narration_playback_done"] = "narration_playback_done"
    turn_number: int = Field(ge=0)


class HostDirectorNoteMessage(BaseModel):
    """Private one-turn GM director note.

    Stored in ``campaigns.pending_director_note`` (consumed by the next Pass 1
    call, then cleared); NEVER broadcast and — per decision D7 — never part of
    ``state_snapshot``.
    """

    model_config = ConfigDict(extra="ignore")

    type: Literal["host_director_note"] = "host_director_note"
    note: str = Field(min_length=1, max_length=1000)


class HostOverrideMessage(BaseModel):
    """Host table management & Time Machine controls (plan §8).

    PHASE-2 note: "skip_audio" is intentionally not a v1 member (decision D5).
    """

    model_config = ConfigDict(extra="ignore")

    type: Literal["host_override"] = "host_override"
    action: HostOverrideAction


# ---------------------------------------------------------------------------
# Server -> Client messages (S2C): 9 in v1.
# ---------------------------------------------------------------------------


class AuthResultMessage(BaseModel):
    """Auth outcome. On successful player auth carries the FRESH rotated token
    (decision D3 step 4); on failure carries the error code and is followed by
    a ``CLOSE_AUTH_FAILED`` close."""

    model_config = ConfigDict(extra="ignore")

    type: Literal["auth_result"] = "auth_result"
    ok: bool
    role: AuthRole | None = None
    error: AuthErrorCode | None = None
    character_id: str | None = None
    player_token: str | None = None


class StateSnapshotMessage(BaseModel):
    """Full player-safe state; sent on every successful (re)auth (reconnect
    catch-up) and after rewind/regenerate.

    STRUCTURAL R3 GUARANTEE (decision D7): this model has NO ``gm_secret_plot``
    field and is ``extra="forbid"`` — a splat-construction that accidentally
    includes a secret column raises instead of leaking. Build it exclusively via
    ``app.ws.snapshot.build_state_snapshot`` (whitelist column extraction).
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["state_snapshot"] = "state_snapshot"
    campaign: CampaignPublicState
    location: ActiveLocation | None = None
    grid: GridSnapshot | None = None
    party: list[PartyMemberHUD]
    quests: list[QuestPublic]
    world_clocks: list[WorldClockPublic]


class GridUpdateMessage(BaseModel):
    """Turn diff: moved tokens, newly revealed fog, interactable changes.

    The hub sends PER-RECIPIENT personalized copies: each player gets their own
    ``reachable_tiles`` (host receives ``[]``); ``is_hidden`` entities are
    filtered from player copies (see ``snapshot.filter_snapshot_for_player``).
    """

    model_config = ConfigDict(extra="ignore")

    type: Literal["grid_update"] = "grid_update"
    turn_number: int
    token_moves: list[TokenMove]
    revealed_tiles: list[Point]
    interactables_updated: list[InteractableUpdate]
    reachable_tiles: list[Point] = []


class PhaseChangedMessage(BaseModel):
    """Turn-state-machine phase transition (plan §8)."""

    model_config = ConfigDict(extra="ignore")

    type: Literal["phase_changed"] = "phase_changed"
    phase: GamePhase
    turn_number: int
    timer_seconds: int | None = None


class PlayerReadyMessage(BaseModel):
    """Broadcast ready-status while ``COLLECTING_ACTIONS``."""

    model_config = ConfigDict(extra="ignore")

    type: Literal["player_ready"] = "player_ready"
    character_id: str
    character_name: str
    planned_move: Point | None = None
    ready_count: int
    total_count: int


class DicePromptMessage(BaseModel):
    """``ROLLING_DICE``: checks the prompted players must roll."""

    model_config = ConfigDict(extra="ignore")

    type: Literal["dice_prompt"] = "dice_prompt"
    checks: list[DiceCheck]


class DiceResultMessage(BaseModel):
    """Broadcast result of one rolled check (server-computed outcome)."""

    model_config = ConfigDict(extra="ignore")

    type: Literal["dice_result"] = "dice_result"
    check_id: str
    character_id: str
    natural_roll: int = Field(ge=1, le=20)
    modifier: int
    total: int
    dc: int
    outcome: DiceOutcome


class NarrationTextChunkMessage(BaseModel):
    """Streaming narration text (Pass 2). ``speaker`` is "GM" or an NPC name."""

    model_config = ConfigDict(extra="ignore")

    type: Literal["narration_text_chunk"] = "narration_text_chunk"
    turn_number: int
    speaker: str
    portrait_id: str | None = None
    text_delta: str = Field(min_length=1)


class StateDeltaAppliedMessage(BaseModel):
    """``RESOLVING``: badges + visual triggers for committed mutations."""

    model_config = ConfigDict(extra="ignore")

    type: Literal["state_delta_applied"] = "state_delta_applied"
    badges: list[DeltaBadge]


# ---------------------------------------------------------------------------
# Registries, envelopes, parse helper, frozen constants.
# ---------------------------------------------------------------------------

#: wire type value -> C2S model (8 entries, v1).
C2S_MODELS: dict[str, type[BaseModel]] = {
    "auth": AuthMessage,
    "create_character": CreateCharacterMessage,
    "start_campaign": StartCampaignMessage,
    "confirm_action": ConfirmActionMessage,
    "submit_dice_roll": SubmitDiceRollMessage,
    "narration_playback_done": NarrationPlaybackDoneMessage,
    "host_director_note": HostDirectorNoteMessage,
    "host_override": HostOverrideMessage,
}

#: wire type value -> S2C model (9 entries, v1).
S2C_MODELS: dict[str, type[BaseModel]] = {
    "auth_result": AuthResultMessage,
    "state_snapshot": StateSnapshotMessage,
    "grid_update": GridUpdateMessage,
    "phase_changed": PhaseChangedMessage,
    "player_ready": PlayerReadyMessage,
    "dice_prompt": DicePromptMessage,
    "dice_result": DiceResultMessage,
    "narration_text_chunk": NarrationTextChunkMessage,
    "state_delta_applied": StateDeltaAppliedMessage,
}

#: shared (non-envelope) models — exported for the manifest/parity tooling.
SHARED_MODELS: dict[str, type[BaseModel]] = {
    "Point": Point,
    "AbilityScores": AbilityScores,
    "CampaignPublicState": CampaignPublicState,
    "ActiveLocation": ActiveLocation,
    "GridTile": GridTile,
    "GridEntityPublic": GridEntityPublic,
    "InteractablePublic": InteractablePublic,
    "GridSnapshot": GridSnapshot,
    "PartyMemberHUD": PartyMemberHUD,
    "QuestPublic": QuestPublic,
    "WorldClockPublic": WorldClockPublic,
    "DiceCheck": DiceCheck,
    "TokenMove": TokenMove,
    "InteractableUpdate": InteractableUpdate,
    "DeltaBadge": DeltaBadge,
}

#: Literal type aliases (names mirrored as TS type aliases).
ENUM_TYPES: dict[str, Any] = {
    "GamePhase": GamePhase,
    "TimeOfDay": TimeOfDay,
    "Weather": Weather,
    "QuestStatus": QuestStatus,
    "DiceOutcome": DiceOutcome,
    "HostOverrideAction": HostOverrideAction,
    "AuthRole": AuthRole,
    "AuthErrorCode": AuthErrorCode,
}

CLIENT_ENVELOPE = Annotated[Union[tuple(C2S_MODELS.values())], Field(discriminator="type")]
SERVER_ENVELOPE = Annotated[Union[tuple(S2C_MODELS.values())], Field(discriminator="type")]

#: Frozen wire protocol version (bump only via the re-freeze policy).
PROTOCOL_VERSION: int = 1

#: Hub auth timer (decision D3 step 1).
AUTH_TIMEOUT_SECONDS: float = 10.0

#: WebSocket close codes (frozen constants — decision D3).
CLOSE_AUTH_REQUIRED: int = 4401  # first message wasn't auth
CLOSE_AUTH_FAILED: int = 4402  # bad token / role mismatch (after auth_result ok=false)
CLOSE_AUTH_TIMEOUT: int = 4408  # no auth within AUTH_TIMEOUT_SECONDS
CLOSE_REPLACED: int = 4409  # same character authenticated elsewhere; old socket closed


class ProtocolError(ValueError):
    """An incoming C2S frame could not be parsed or validated."""


_C2S_ADAPTER: TypeAdapter = TypeAdapter(CLIENT_ENVELOPE)


def parse_c2s(raw: dict[str, Any]) -> BaseModel:
    """Validate a decoded client frame against the frozen C2S union.

    Raises:
        ProtocolError: unknown/missing ``type`` discriminator or any field
            validation failure (the hub replies per its error policy; the
            frozen set has no generic error channel — OQ3).
    """
    try:
        return _C2S_ADAPTER.validate_python(raw)
    except ValidationError as exc:
        raise ProtocolError(f"invalid client->server frame: {exc}") from exc
