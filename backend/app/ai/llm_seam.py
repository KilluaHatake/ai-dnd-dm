"""LLM seam (V5/M4): the ``LLMClient`` protocol + a deterministic fake.

Design of record: task V5 item 6 + docs/strata-capabilities.md (V0.4 probes) +
docs/contract-freeze.md §"Consumer obligations". The V5 hub and the turn state
machine take an ``LLMClient`` **by injection** — nothing here talks to the
network. V7 (M5) swaps in the real slot-aware client (``llm_client.py``:
``GET /slots``/``GET /status`` polling, queue-when-busy, 503 retry,
max_tokens doubling-retry ≤3 cap 4096, 1-retry strict-JSON repair) against
EXACTLY this protocol; this module is the contract V7 must honor.

Thinking-knob mapping for the V7 implementation (strata probe facts, C1–C8):

===========================================  ==========================================
``ThinkingLevel``                             strata request fields
===========================================  ==========================================
``"default"`` (worldgen 0A/0B/0C)            omit both (model thinks by default)
``"low"`` (Pass 1 adjudication)              ``thinking_budget_tokens``: int 128–256
``"none"`` (Pass 2 narration)                ``reasoning_effort: "none"`` (C5: off)
===========================================  ==========================================

Strict-JSON calls (worldgen, Pass 1) additionally set
``response_format={"type": "json_object"}`` (C6/C7: grammar-enforced) and run
the frozen ``app/ai/schemas.py`` models through the repair loop — a validation
error is fed back to the model once before giving up. Narration (Pass 2) is
plain text with ``stream=True`` in the real client; the protocol here keeps a
single call returning the full text so V5 can stay synchronous (chunking is
the hub's broadcast concern).

GM/narration calls use ``max_tokens=1200`` (task constraint); empty-content +
``finish_reason=length`` triggers the doubling-retry ladder in V7 — the seam
carries no retry logic itself, the real client owns it behind the protocol.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from app.ai.schemas import (
    AdjudicationResult,
    PostRollGuidance,
    RequiredCheck,
    WorldGen0A,
    WorldGen0B,
    WorldGen0C,
)

#: How much the model may think for one call (V7 maps these to strata fields —
#: see module docstring table). Frozen naming: the wire never sees these.
ThinkingLevel = Literal["default", "low", "none"]


# ---------------------------------------------------------------------------
# Context payloads (server-internal — never WS-serialized; R3 family)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PartySnapshot:
    """One party member as Pass 1/Pass 2 see them (GM-side prompt input)."""

    character_id: str
    name: str
    hp_current: int
    hp_max: int
    stats: dict[str, Any]  # {"STR": 10, "DEX": 14, ...} — repo-parsed shape
    position: tuple[int, int]


@dataclass(frozen=True)
class WorldGenContext:
    """Pass 0 inputs: host theme + optional lore pack (plan §9 Pass 0)."""

    theme_prompt: str | None = None
    lore_pack_id: str | None = None


@dataclass(frozen=True)
class AdjudicationContext:
    """Pass 1 inputs (plan §9 Tier-1/Tier-2 budget ~2.2K tokens).

    Carries the SERVER-ONLY fields (``gm_secret_plot``, ``director_note``) —
    this structure feeds the LLM prompt, never a client payload (decision D7).
    """

    turn_number: int
    spatial_digest: str
    party: list[PartySnapshot] = field(default_factory=list)
    gm_secret_plot: str = ""
    director_note: str | None = None
    lore_context: list[str] = field(default_factory=list)
    recent_actions: list[str] = field(default_factory=list)
    fired_clock_descriptions: list[str] = field(default_factory=list)
    crit_fail_twist: str | None = None
    post_roll_guidance: PostRollGuidance | None = None


@dataclass(frozen=True)
class NarrationContext:
    """Pass 2 inputs: what the narrator must weave in (plan §9 injections)."""

    turn_number: int
    scene_summary: str
    gm_secret_plot: str = ""
    lore_context: list[str] = field(default_factory=list)
    fired_clock_descriptions: list[str] = field(default_factory=list)
    crit_fail_twist: str | None = None
    post_roll_guidance: PostRollGuidance | None = None
    #: Long-rest dream mode (plan §8): tied to a backstory fact or the plot.
    dream: bool = False
    backstory_fact: str | None = None


@dataclass(frozen=True)
class WorldGenBundle:
    """The three Pass-0 calls bundled (V7 may pipeline them; the protocol
    exposes one call because worldgen is offline and latency-free)."""

    pass_0a: WorldGen0A
    pass_0b: WorldGen0B
    pass_0c: WorldGen0C


# ---------------------------------------------------------------------------
# The protocol V7 implements
# ---------------------------------------------------------------------------


@runtime_checkable
class LLMClient(Protocol):
    """Structured-generation seam. Implementations: :class:`FakeLLMClient`
    (tests, V5) and the V7 slot-aware strata client (production)."""

    async def generate_worldgen(
        self, context: WorldGenContext, *, thinking: ThinkingLevel = "default"
    ) -> WorldGenBundle:
        """Pass 0A+0B+0C: world, factions, secret plot, NPCs, quests, clocks,
        opening narration. Strict JSON; offline (latency-free)."""
        ...

    async def generate_adjudication(
        self, context: AdjudicationContext, *, thinking: ThinkingLevel = "low"
    ) -> AdjudicationResult:
        """Pass 1: required checks + immediate mutations for one turn.
        Strict JSON with the 1-retry repair loop inside the implementation."""
        ...

    async def generate_narration(
        self, context: NarrationContext, *, thinking: ThinkingLevel = "none"
    ) -> str:
        """Pass 2: full narration text for the turn (the hub chunks it into
        ``narration_text_chunk`` frames). Streaming is a V7 implementation
        detail; the protocol returns the completed text."""
        ...


# ---------------------------------------------------------------------------
# Deterministic fake (V5 tests; no network, ever)
# ---------------------------------------------------------------------------


def _fake_worldgen() -> WorldGenBundle:
    """Canned but schema-valid Pass 0 output (counts/indices per the frozen
    validators: 3 factions, 5 locations, 6 NPCs, exactly 3 quests/1 main,
    3 clocks, opening narration ≥ 50 chars)."""
    pass_0a = WorldGen0A(
        title="The Shattered Crown",
        setting_summary=(
            "A kingdom split by a broken crown, where three factions race to "
            "reassemble the shards before the eclipse wolf moons align."
        ),
        gm_secret_plot=(
            "The crown was never shattered — the late king hid it inside the "
            "party's own starting location to keep the eclipse wolf from "
            "claiming it."
        ),
        factions=[
            {"name": "Order of the Ashen Veil", "goal": "Restore the crown by any means."},
            {"name": "Free Houses Compact", "goal": "Keep the shards scattered and free."},
            {"name": "The Umbral Choir", "goal": "Use the eclipse to wake the wolf god."},
        ],
        locations=[
            {
                "name": "The Sunken Crypt",
                "region": "Lowlands",
                "biome": "crypt",
                "mood": "ominous",
                "backdrop_id": "crypt_tomb_quiet",
                "description": "A flooded crypt where the crown's first shard glimmers.",
                "connected_location_indices": [1, 2],
            },
            {
                "name": "Grendel's Market",
                "region": "Lowlands",
                "biome": "city",
                "mood": "bustling",
                "backdrop_id": "city_market_day",
                "description": "A smuggler's market built inside a drained fountain.",
                "connected_location_indices": [0, 3],
            },
            {
                "name": "The Howling Hollow",
                "region": "Marches",
                "biome": "forest",
                "mood": "wild",
                "backdrop_id": "forest_dense_gloom",
                "description": "A wolf-haunted forest where the veil runs thin.",
                "connected_location_indices": [0, 4],
            },
            {
                "name": "Ashen Keep",
                "region": "Marches",
                "biome": "ruins",
                "mood": "forbidding",
                "backdrop_id": "ruins_keep_overgrown",
                "description": "The Veil's fortress-library, half-swallowed by ivy.",
                "connected_location_indices": [1, 4],
            },
            {
                "name": "The Drowned Spire",
                "region": "Coast",
                "biome": "dungeon",
                "mood": "dread",
                "backdrop_id": "dungeon_corridor_tense",
                "description": "A lighthouse spire sunk knee-deep in black water.",
                "connected_location_indices": [2, 3],
            },
        ],
    )
    pass_0b = WorldGen0B(
        npcs=[
            {"name": "Sister Maren", "role": "Veil inquisitor", "faction_index": 0,
             "location_index": 3, "disposition": 10,
             "personality": "zealous, precise, secretly doubting", "secrets": ["she wore the crown once"]},
            {"name": "Old Corvin", "role": "fence", "faction_index": 1,
             "location_index": 1, "disposition": -5,
             "personality": "jovial, slippery", "secrets": ["sold a shard to the Choir"]},
            {"name": "Warden Lys", "role": "forest ranger", "faction_index": None,
             "location_index": 2, "disposition": 25,
             "personality": "gruff, loyal to the land", "secrets": []},
            {"name": "The Choir's Cantor", "role": "cult leader", "faction_index": 2,
             "location_index": 4, "disposition": -40,
             "personality": "serene, terrible", "secrets": ["plans the eclipse ritual"]},
            {"name": "Beda of the Ford", "role": "ferrywoman", "faction_index": None,
             "location_index": 0, "disposition": 0,
             "personality": "quiet, observant", "secrets": ["saw the king's last boat"]},
            {"name": "Grendel", "role": "market prince", "faction_index": 1,
             "location_index": 1, "disposition": 5,
             "personality": "generous, possessive", "secrets": ["bought the fountain itself"]},
        ],
        quests=[
            {
                "title": "The Shattered Crown",
                "quest_type": "main",
                "summary": "Find the crown shards before the eclipse aligns.",
                "stages": [
                    {"stage_id": "main_1", "title": "The First Shard",
                     "description": "Recover the shard from the Sunken Crypt.",
                     "on_success_stage": "main_2", "on_failure_stage": "main_1b"},
                    {"stage_id": "main_1b", "title": "Setback at the Crypt",
                     "description": "The shard is gone — track the Choir instead.",
                     "on_success_stage": "main_2", "on_failure_stage": "main_1b"},
                    {"stage_id": "main_2", "title": "The Eclipse Rises",
                     "description": "Reach the Drowned Spire before the ritual.",
                     "on_success_stage": None, "on_failure_stage": None},
                ],
                "reward_text": "The crown reforged — and its debt owed.",
            },
            {
                "title": "Whispers in the Market",
                "quest_type": "side",
                "summary": "An inquisitor asks who sold Veil relics in Grendel's Market.",
                "stages": [
                    {"stage_id": "side_1", "title": "Ask Around",
                     "description": "Question three merchants.",
                     "on_success_stage": "side_2", "on_failure_stage": None},
                    {"stage_id": "side_2", "title": "The Seller Revealed",
                     "description": "Confront the fence who sold the relic.",
                     "on_success_stage": None, "on_failure_stage": None},
                ],
                "reward_text": "A favor from the Ashen Veil.",
            },
            {
                "title": "The Wolf-Tamer's Debt",
                "quest_type": "side",
                "summary": "Warden Lys owes the forest a life; the party can pay it.",
                "stages": [
                    {"stage_id": "side_b1", "title": "Hear Lys Out",
                     "description": "Learn why the wolves spare her.",
                     "on_success_stage": "side_b2", "on_failure_stage": None},
                    {"stage_id": "side_b2", "title": "The Hollow's Bargain",
                     "description": "Strike a deal at the Howling Hollow.",
                     "on_success_stage": None, "on_failure_stage": None},
                ],
                "reward_text": "Safe passage through the Marches.",
            },
        ],
    )
    pass_0c = WorldGen0C(
        clocks=[
            {"name": "The Eclipse Wolf", "segments_total": 6,
             "trigger_description": "The eclipse wolf howls — the ritual at the Drowned Spire begins.",
             "faction_index": 2},
            {"name": "Veil Inquisition", "segments_total": 6,
             "trigger_description": "The Ashen Veil marches on the market, torches lit.",
             "faction_index": 0},
            {"name": "The Rising Water", "segments_total": 6,
             "trigger_description": "The black water surges — the Sunken Crypt floods anew.",
             "faction_index": None},
        ],
        opening_narration=(
            "Cold rain needles the Sunken Crypt as your boots find the drowned stair. "
            "Somewhere below, water moves against the current — and a shard of the "
            "shattered crown hums where no shard should be. The kingdom is watching, "
            "and none of what it wants will ask politely."
        ),
    )
    return WorldGenBundle(pass_0a=pass_0a, pass_0b=pass_0b, pass_0c=pass_0c)


def _default_adjudication(context: AdjudicationContext) -> AdjudicationResult:
    """Deterministic default Pass 1: one Perception-style check on the first
    living party member + one environment mutation. Built from the context so
    the ``character_id`` always exists (the frozen schema can't know that)."""
    if not context.party:
        return AdjudicationResult(
            immediate_mutations=[],
            new_world_facts=["The party presses on without incident."],
        )
    target = context.party[0]
    check = RequiredCheck(
        check_id=f"chk_t{context.turn_number}_1",
        character_id=target.character_id,
        ability="WIS",
        skill="Insight",
        dc=13,
        reason=f"Sense the hidden danger around {target.name} at ({target.position[0]},{target.position[1]})",
    )
    return AdjudicationResult(
        required_checks=[check],
        immediate_mutations=[],
        post_roll_guidance=PostRollGuidance(
            on_success="The moment passes; the way ahead is clear.",
            on_failure="A chill runs down your spine — something knows you are here.",
        ),
        new_world_facts=[f"Turn {context.turn_number}: the party ventured deeper."],
    )


class FakeLLMClient:
    """Deterministic, network-free :class:`LLMClient` for tests and dev runs.

    * ``generate_worldgen`` — the canned schema-valid bundle above.
    * ``generate_adjudication`` — scripted responses (a queue); when the queue
      empties it falls back to :func:`_default_adjudication` built from the
      context. Regenerate tests enqueue a second, different response to prove
      "same actions, NEW adjudication".
    * ``generate_narration`` — composes text from the context (fired clocks,
      crit-fail twist, post-roll guidance, dream flag) so hub-level assertions
      can trace what was injected WITHOUT the fake ever quoting
      ``gm_secret_plot`` (a leak would be a fake bug, not a feature).
    """

    def __init__(self, *, adjudications: list[AdjudicationResult] | None = None) -> None:
        self._adjudications: list[AdjudicationResult] = list(adjudications or [])
        self.adjudication_calls: list[AdjudicationContext] = []
        self.narration_calls: list[NarrationContext] = []
        self.worldgen_calls: list[WorldGenContext] = []

    async def generate_worldgen(
        self, context: WorldGenContext, *, thinking: ThinkingLevel = "default"
    ) -> WorldGenBundle:
        self.worldgen_calls.append(context)
        return _fake_worldgen()

    async def generate_adjudication(
        self, context: AdjudicationContext, *, thinking: ThinkingLevel = "low"
    ) -> AdjudicationResult:
        self.adjudication_calls.append(context)
        if self._adjudications:
            return self._adjudications.pop(0)
        return _default_adjudication(context)

    async def generate_narration(
        self, context: NarrationContext, *, thinking: ThinkingLevel = "none"
    ) -> str:
        self.narration_calls.append(context)
        parts: list[str] = []
        if context.dream:
            parts.append(
                "You dream by the dying fire: "
                + (context.backstory_fact or "a crown of broken light, calling your name.")
            )
        else:
            parts.append(f"Turn {context.turn_number} resolves. {context.scene_summary}")
        if context.post_roll_guidance is not None:
            parts.append(context.post_roll_guidance.on_success)
        for description in context.fired_clock_descriptions:
            parts.append(description)
        if context.crit_fail_twist:
            parts.append(f"A twist of fate: {context.crit_fail_twist}")
        return " ".join(parts)