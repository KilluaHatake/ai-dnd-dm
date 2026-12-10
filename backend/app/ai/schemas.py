"""LLM-facing JSON contracts — Pass 1 adjudication + Pass 0 worldgen (V0.2).

SERVER-ONLY (decision D8): these models validate LLM output consumed server-side
and must NEVER be WS-serialized. Clients only ever see the derivatives
(``dice_prompt``, ``state_delta_applied``, ``state_snapshot`` from
``app.ws.protocol``). This file is deliberately NOT mirrored in
``frontend/src/types/protocol.ts`` — keeping the drift surface small (R4).

Strictness policy (decision D9):

* **Pass 1 (online; shared parallel-1 LLM slot): lenient top-level, strict
  internals.** ``AdjudicationResult`` top-level lists default to ``[]`` and
  guidance to ``None`` so a chatty-but-valid turn never pays a repair-retry round
  trip (seconds-to-minutes of queue on the single slot). Every check/mutation is
  structurally strict: ``extra="forbid"``, bounds, enums — with value
  normalizers for the drift observed in strata probes (C7b: lowercase ability
  ``"dexterity"``, snake_case skill ``"sleight_of_hand"``).
* **Pass 0 worldgen (offline; latency irrelevant): strict** — exact plan counts
  (3 factions, 5 locations, 6–8 NPCs, 1 main + 2 side quests, 3 clocks) and
  graph integrity (stage transitions, cross-reference indices).

All models are ``extra="forbid"``: the V5/V7 repair loop feeds Pydantic's error
messages back to the model (1 retry); error text lists allowed values so the
repair is actionable.

Consumer obligations (V5/V7 ``llm_client.py`` — continuity notes, not V0.2):
slot-aware dispatch (``GET /slots`` ``is_processing`` + ``GET /status``, queue
when busy, 1 retry on 503); doubling-retry (≤3, cap 4096) on empty content +
``finish_reason=length`` / 502 ``structured_output_failed``; 1-retry JSON repair
feeding validation errors back. Pass 1: ``thinking_budget_tokens`` integer
(low → 128–256) or ``reasoning_effort: "none"`` + repair; worldgen: default
thinking (docs/strata-capabilities.md §4).
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

# QuestStatus/TimeOfDay/Weather are imported from the frozen WS contract so the
# LLM-facing and wire-facing enums can never drift apart (single definition).
from app.ws.protocol import QuestStatus, TimeOfDay, Weather

# ---------------------------------------------------------------------------
# Value normalizers (module level; wired via field_validator(mode="before")).
# Evidence: strata C7b emitted "dexterity" / "sleight_of_hand" (C7b drift).
# ---------------------------------------------------------------------------

#: Lowercase/full-name/abbreviation drift → canonical ability codes.
_ABILITY_ALIASES: dict[str, str] = {
    "strength": "STR",
    "str": "STR",
    "dexterity": "DEX",
    "dex": "DEX",
    "constitution": "CON",
    "con": "CON",
    "intelligence": "INT",
    "int": "INT",
    "wisdom": "WIS",
    "wis": "WIS",
    "charisma": "CHA",
    "cha": "CHA",
}

#: Canonical ability codes (the wire/enum values — D2: codes are enum VALUES).
Ability = Literal["STR", "DEX", "CON", "INT", "WIS", "CHA"]

#: Words kept lowercase in the middle of a skill name ("Sleight of Hand").
_SKILL_SMALL_WORDS: frozenset[str] = frozenset(
    {"of", "the", "and", "a", "an", "in", "on", "at", "to", "for", "or"}
)

_SKILL_SPLIT_RE = re.compile(r"[_\s\-]+")


def normalize_ability(v: Any) -> str:
    """Map LLM ability drift to a canonical code (``"dexterity"``/``" Dex "`` → ``"DEX"``).

    Raises:
        ValueError: with the allowed values listed, so the repair loop can act.
    """
    if not isinstance(v, str):
        raise ValueError(f"ability must be a string, got {type(v).__name__}")
    code = _ABILITY_ALIASES.get(v.strip().lower())
    if code is None:
        allowed = ", ".join(sorted(set(_ABILITY_ALIASES.values())))
        raise ValueError(
            f"unknown ability {v!r}; expected one of: {allowed} "
            "(full names or 3-letter abbreviations, case-insensitive)"
        )
    return code


def normalize_skill(v: Any) -> str:
    """Normalize skill-name drift to display form (``"sleight_of_hand"`` → ``"Sleight of Hand"``).

    Idempotent. DISPLAY-ONLY: engine mechanics use ability + DC, never the skill
    string, so a wrong display form is cosmetic and must never fail a turn.
    """
    if not isinstance(v, str):
        raise ValueError(f"skill must be a string, got {type(v).__name__}")
    words = [w for w in _SKILL_SPLIT_RE.split(v.strip()) if w]
    if not words:
        raise ValueError("skill must not be empty")
    out: list[str] = []
    for i, word in enumerate(words):
        lowered = word.lower()
        if i > 0 and lowered in _SKILL_SMALL_WORDS:
            out.append(lowered)
        else:
            out.append(word.capitalize())
    return " ".join(out)


def _normalize_optional_skill(v: Any) -> Any:
    return None if v is None else normalize_skill(v)


# ---------------------------------------------------------------------------
# Pass 1 — Rules Adjudicator (plan §9).
# ---------------------------------------------------------------------------


class RequiredCheck(BaseModel):
    """One d20 check the engine must roll for a character."""

    model_config = ConfigDict(extra="forbid")

    check_id: str = Field(min_length=1)
    character_id: str = Field(min_length=1)
    ability: Ability
    skill: str | None = None
    dc: int = Field(ge=1, le=30)
    reason: str = Field(min_length=1, max_length=500)

    _skill_before = field_validator("skill", mode="before")(_normalize_optional_skill)
    _ability_before = field_validator("ability", mode="before")(normalize_ability)


class ItemSpec(BaseModel):
    """An inventory item inside ``inventory_add``."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    qty: int = Field(ge=1, le=99)
    tags: list[str] = []


class HpDeltaMutation(BaseModel):
    """HP change on a party character (engine clamps 0..hp_max — plan §9 rules)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["hp_delta"] = "hp_delta"
    target_id: str = Field(min_length=1)
    delta: int
    vfx: str | None = None
    reason: str | None = None


class EntityHpDeltaMutation(BaseModel):
    """HP change on a grid entity (enemy/NPC)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["entity_hp_delta"] = "entity_hp_delta"
    entity_id: str = Field(min_length=1)
    delta: int
    vfx: str | None = None
    reason: str | None = None


class EntityMoveMutation(BaseModel):
    """Move a grid entity. Walkability/occupancy validation is engine/rules.py's
    job (snap to nearest valid adjacent) — the schema only bounds coordinates."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["entity_move"] = "entity_move"
    entity_id: str = Field(min_length=1)
    to_x: int = Field(ge=0)
    to_y: int = Field(ge=0)
    reason: str | None = None


class InteractableUpdateMutation(BaseModel):
    """Change an interactable's state (e.g. chest ``looted``)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["interactable_update"] = "interactable_update"
    interactable_id: str = Field(min_length=1)
    new_state: str = Field(min_length=1)
    vfx: str | None = None
    reason: str | None = None


class InventoryAddMutation(BaseModel):
    """Add an item to a character's inventory."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["inventory_add"] = "inventory_add"
    target_id: str = Field(min_length=1)
    item: ItemSpec
    reason: str | None = None


class NpcDispositionMutation(BaseModel):
    """Per-player or baseline NPC disposition shift (engine clamps -100..+100)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["npc_disposition"] = "npc_disposition"
    npc_id: str = Field(min_length=1)
    character_id: str | None = None
    delta: int = Field(ge=-100, le=100)
    new_fact: str | None = None
    reason: str | None = None


class QuestAdvanceMutation(BaseModel):
    """Advance a quest to a new stage (stage ids come from Pass 0 0B)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["quest_advance"] = "quest_advance"
    quest_id: str = Field(min_length=1)
    new_stage_id: str = Field(min_length=1)
    status: QuestStatus
    reason: str | None = None


class ClockTickMutation(BaseModel):
    """Tick a world clock forward (or back, for regenerate-style fixes)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["clock_tick"] = "clock_tick"
    clock_id: str = Field(min_length=1)
    delta: int = Field(ge=-20, le=20)
    reason: str | None = None


class WorldEnvironmentMutation(BaseModel):
    """Change time of day / weather / mood. At least one field must be set
    (a no-op environment mutation is a hallucination signal for the repair loop)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["world_environment"] = "world_environment"
    time_of_day: TimeOfDay | None = None
    weather: Weather | None = None
    mood: str | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def _at_least_one_field(self) -> WorldEnvironmentMutation:
        if self.time_of_day is None and self.weather is None and self.mood is None:
            raise ValueError(
                "world_environment mutation must set at least one of "
                "time_of_day, weather, mood"
            )
        return self


class MovePartyMutation(BaseModel):
    """Move the whole party to another location."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["move_party"] = "move_party"
    location_id: str = Field(min_length=1)
    reason: str | None = None


#: The 10-mutation discriminated union (exact plan §9 example set).
Mutation = Annotated[
    Union[
        HpDeltaMutation,
        EntityHpDeltaMutation,
        EntityMoveMutation,
        InteractableUpdateMutation,
        InventoryAddMutation,
        NpcDispositionMutation,
        QuestAdvanceMutation,
        ClockTickMutation,
        WorldEnvironmentMutation,
        MovePartyMutation,
    ],
    Field(discriminator="type"),
]


class PostRollGuidance(BaseModel):
    """Narrator guidance for the two dice outcomes (Pass 2 consumes it)."""

    model_config = ConfigDict(extra="forbid")

    on_success: str = Field(min_length=1, max_length=1000)
    on_failure: str = Field(min_length=1, max_length=1000)


class AdjudicationResult(BaseModel):
    """Pass 1 output (plan §9). Lenient top-level (D9), strict internals."""

    model_config = ConfigDict(extra="forbid")

    required_checks: list[RequiredCheck] = []
    immediate_mutations: list[Mutation] = []
    post_roll_guidance: PostRollGuidance | None = None
    new_world_facts: list[str] = []

    @model_validator(mode="after")
    def _check_ids_unique(self) -> AdjudicationResult:
        ids = [c.check_id for c in self.required_checks]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate check_id(s) in required_checks: {dupes}")
        return self


# ---------------------------------------------------------------------------
# Pass 0 — Session-Zero World Builder (plan §9). Offline → exact counts, strict.
#
# The LLM references factions/locations by INDEX (it never sees server UUIDs);
# V7 maps indices → ids after generation.
# ---------------------------------------------------------------------------


class FactionGen(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    goal: str = Field(min_length=1, max_length=300)


class LocationGen(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    region: str = Field(min_length=1, max_length=80)
    biome: str = Field(min_length=1, max_length=60)
    mood: str = Field(min_length=1, max_length=60)
    backdrop_id: str = Field(min_length=1, max_length=60)
    description: str = Field(min_length=1, max_length=1000)
    connected_location_indices: list[int] = []


class WorldGen0A(BaseModel):
    """Call 0A — world, factions & secret plot. Exactly 3 factions, 5 locations."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    setting_summary: str = Field(min_length=20)
    #: ⚠️ SERVER-ONLY (R3): stored in campaigns.gm_secret_plot, injected into
    #: Pass 1/Pass 2 prompts; NEVER WS-serialized (see app/ws/protocol.py).
    gm_secret_plot: str = Field(min_length=1, max_length=2000)
    factions: list[FactionGen] = Field(min_length=3, max_length=3)
    locations: list[LocationGen] = Field(min_length=5, max_length=5)

    @model_validator(mode="after")
    def _location_indices_in_range(self) -> WorldGen0A:
        n = len(self.locations)
        for loc in self.locations:
            for idx in loc.connected_location_indices:
                if not 0 <= idx < n:
                    raise ValueError(
                        f"location {loc.name!r}: connected_location_indices must be "
                        f"in [0, {n}); got {idx}"
                    )
        return self


class NpcGen(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    role: str = Field(min_length=1, max_length=100)
    faction_index: int | None = None
    location_index: int | None = None
    disposition: int = Field(default=0, ge=-100, le=100)
    personality: str = Field(min_length=1)
    #: GM-facing, server-only (R3 family): never included in player-facing output.
    secrets: list[str] = []
    known_facts: list[str] = []
    portrait_id: str | None = None


class QuestStageGen(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage_id: str = Field(min_length=1)
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1)
    on_success_stage: str | None = None
    on_failure_stage: str | None = None


class QuestGen(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)
    quest_type: Literal["main", "side"]
    summary: str = Field(min_length=1)
    stages: list[QuestStageGen] = Field(min_length=2)
    reward_text: str | None = None


class WorldGen0B(BaseModel):
    """Call 0B — NPCs & quest graph. 6–8 NPCs; exactly 3 quests with exactly
    one ``main``; fail-forward stage graphs."""

    model_config = ConfigDict(extra="forbid")

    npcs: list[NpcGen] = Field(min_length=6, max_length=8)
    quests: list[QuestGen] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def _graph_integrity(self) -> WorldGen0B:
        mains = [q for q in self.quests if q.quest_type == "main"]
        if len(mains) != 1:
            raise ValueError(f"expected exactly one 'main' quest, got {len(mains)}")
        # Cross-references into 0A's output (3 factions, 5 locations).
        for npc in self.npcs:
            if npc.faction_index is not None and not 0 <= npc.faction_index < 3:
                raise ValueError(
                    f"npc {npc.name!r}: faction_index must be in [0, 3); got {npc.faction_index}"
                )
            if npc.location_index is not None and not 0 <= npc.location_index < 5:
                raise ValueError(
                    f"npc {npc.name!r}: location_index must be in [0, 5); got {npc.location_index}"
                )
        # Fail-forward integrity: transitions may only target this quest's stages.
        for quest in self.quests:
            stage_ids = [s.stage_id for s in quest.stages]
            if len(set(stage_ids)) != len(stage_ids):
                raise ValueError(f"quest {quest.title!r}: duplicate stage_id values")
            known = set(stage_ids)
            for stage in quest.stages:
                for target in (stage.on_success_stage, stage.on_failure_stage):
                    if target is not None and target not in known:
                        raise ValueError(
                            f"quest {quest.title!r} stage {stage.stage_id!r}: "
                            f"transition target {target!r} is not a stage of this quest"
                        )
        return self


class WorldClockGen(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    segments_total: int = Field(default=6, ge=4, le=12)
    #: GM-facing: injected into Pass 2 when the clock fires (plan §9 rules).
    trigger_description: str = Field(min_length=1, max_length=500)
    faction_index: int | None = None


class WorldGen0C(BaseModel):
    """Call 0C — world clocks & opening scene. Exactly 3 clocks; full opening
    narration text (streaming is V5's concern)."""

    model_config = ConfigDict(extra="forbid")

    clocks: list[WorldClockGen] = Field(min_length=3, max_length=3)
    opening_narration: str = Field(min_length=50, max_length=4000)

    @model_validator(mode="after")
    def _faction_indices_in_range(self) -> WorldGen0C:
        for clock in self.clocks:
            if clock.faction_index is not None and not 0 <= clock.faction_index < 3:
                raise ValueError(
                    f"clock {clock.name!r}: faction_index must be in [0, 3); "
                    f"got {clock.faction_index}"
                )
        return self
