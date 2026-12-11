"""Prompt builders for the three LLM call types (V7/M5, plan §9).

Pure functions: context dataclass → OpenAI-style ``messages`` list. The wire
knobs (thinking fields, ``response_format``, ``max_tokens``) live in
``llm_client.py`` — this module owns only the text.

Contract discipline (docs/contract-freeze.md §"Consumer obligations"):

* Pass 1 (adjudicator) and Pass 0 (worldgen) outputs are validated against the
  FROZEN ``app/ai/schemas.py`` models — the prompt states the exact JSON shape
  so the model's first attempt is as close as possible, and ``repair_instruction``
  feeds Pydantic errors back for the single repair retry.
* Pass 2 (narrator) is plain prose; ``gm_secret_plot`` rides the prompt as
  DIRECTION ONLY — the prompt forbids quoting it (R3: the secret must never
  reach a wire frame; narration chunks are wire frames).
* Enum literals are rendered from the frozen protocol types (single source —
  no drift between prompt text and ``app/ws/protocol.py``).
"""

from __future__ import annotations

from typing import get_args

from app.ai.llm_seam import (
    AdjudicationContext,
    NarrationContext,
    WorldGenContext,
)
from app.ai.schemas import WorldGen0A, WorldGen0B
from app.ws.protocol import QuestStatus, TimeOfDay, Weather

Messages = list[dict[str, str]]

_QUEST_STATUSES = " | ".join(get_args(QuestStatus))
_TIME_OF_DAY = " | ".join(get_args(TimeOfDay))
_WEATHER = " | ".join(get_args(Weather))

Message = dict[str, str]


# ---------------------------------------------------------------------------
# Pass 1 — Rules Adjudicator (strict JSON; thinking=low)
# ---------------------------------------------------------------------------

ADJUDICATOR_SYSTEM = f"""You are the rules adjudicator for a D&D 5e session, running \
server-side between the players' actions and the narrator. You decide what dice \
rolls and world-state changes a turn requires.

Respond with ONE JSON object and nothing else — no prose, no markdown fences, \
no comments. Exact schema (all keys required at top level; unknown keys are \
rejected):

{{
  "required_checks": [
    {{"check_id": "chk_t<TURN>_1", "character_id": "<party id>", "ability": "STR|DEX|CON|INT|WIS|CHA", \
"skill": "<optional skill name or null>", "dc": <int 1-30>, "reason": "<one sentence, max 500 chars>"}}
  ],
  "immediate_mutations": [ <mutation objects, see below> ],
  "post_roll_guidance": {{"on_success": "<1 sentence>", "on_failure": "<1 sentence>"}} or null,
  "new_world_facts": ["<short fact strings>"]
}}

Mutation rules (discriminated by "type"; NO extra keys beyond those listed; \
nullable keys may be omitted entirely):
- {{"type": "hp_delta", "target_id": "<party character_id>", "delta": <int>, "vfx": <str|null>, "reason": <str|null>}}
- {{"type": "entity_hp_delta", "entity_id": "<grid entity id>", "delta": <int>, "vfx": <str|null>, "reason": <str|null>}}
- {{"type": "entity_move", "entity_id": "<grid entity id>", "to_x": <int>=0>, "to_y": <int>=0>, "reason": <str|null>}}
- {{"type": "interactable_update", "interactable_id": "<id>", "new_state": "<str>", "vfx": <str|null>, "reason": <str|null>}}
- {{"type": "inventory_add", "target_id": "<party character_id>", "item": {{"name": "<str>", "qty": <int 1-99>, "tags": ["<str>"]}}, "reason": <str|null>}}
- {{"type": "npc_disposition", "npc_id": "<id>", "character_id": "<party id|null>", "delta": <int -100..100>, "new_fact": <str|null>, "reason": <str|null>}}
- {{"type": "quest_advance", "quest_id": "<id>", "new_stage_id": "<id>", "status": "{_QUEST_STATUSES}", "reason": <str|null>}}
- {{"type": "clock_tick", "clock_id": "<id>", "delta": <int -20..20>, "reason": <str|null>}}
- {{"type": "world_environment", "time_of_day": "{_TIME_OF_DAY}"|null, "weather": "{_WEATHER}"|null, "mood": <str>|null, "reason": <str|null>}} — at least ONE of time_of_day/weather/mood must be non-null
- {{"type": "move_party", "location_id": "<id>", "reason": <str|null>}}

Hard rules:
- "character_id" in checks MUST be one of the party ids listed below (the engine \
rolls for that character; an unknown id stalls the turn).
- "check_id" values MUST be unique within the response; prefer chk_t<TURN>_1, \
chk_t<TURN>_2, ...
- Only reference entity/interactable/npc/quest/clock/location ids that appear \
in the spatial digest or world state below. If an id is not listed, OMIT that \
mutation — an invented id is a rejected mutation.
- ability MUST be one of STR, DEX, CON, INT, WIS, CHA (uppercase codes).
- dc MUST be an integer in 1..30.
- Empty lists and null guidance are VALID answers — do not invent checks or \
mutations the fiction does not call for.
- gm_secret_plot and director_note are server-side GM context: use them to \
steer DCs and mutations, but NEVER reproduce their text in any output field.
- Keep every string field within its stated length bounds."""


def adjudication_messages(context: AdjudicationContext) -> Messages:
    """Pass 1: spatial digest + lore + world state + player actions → checks \
    + mutations (plan §9 Tier-1/Tier-2 budget ~2.2K tokens)."""
    user_parts: list[str] = [f"Turn {context.turn_number}."]

    if context.spatial_digest:
        user_parts.append("SPATIAL DIGEST (the only entity/interactable ids you may use):\n"
                          + context.spatial_digest)

    if context.party:
        party_lines = [
            f"- id={p.character_id} name={p.name} hp={p.hp_current}/{p.hp_max} "
            f"position=({p.position[0]},{p.position[1]}) "
            f"stats={dict(sorted(p.stats.items()))}"
            for p in context.party
        ]
        user_parts.append("PARTY (these character_ids are the only legal check/mutation targets):\n"
                          + "\n".join(party_lines))

    if context.recent_actions:
        user_parts.append("PLAYER ACTIONS THIS TURN:\n"
                          + "\n".join(f"- {a}" for a in context.recent_actions))

    if context.lore_context:
        user_parts.append("LORE CONTEXT (world facts matched to this scene):\n"
                          + "\n".join(f"- {entry}" for entry in context.lore_context))

    if context.fired_clock_descriptions:
        user_parts.append("FIRED WORLD CLOCKS (consequences already in motion):\n"
                          + "\n".join(f"- {d}" for d in context.fired_clock_descriptions))

    if context.crit_fail_twist:
        user_parts.append(f"CRIT-FAIL TWIST (oracle text already rolled; honor it in mutations): {context.crit_fail_twist}")

    if context.post_roll_guidance is not None:
        user_parts.append("POST-ROLL GUIDANCE ALREADY DRAFTED (reuse or tighten):\n"
                          f"- on_success: {context.post_roll_guidance.on_success}\n"
                          f"- on_failure: {context.post_roll_guidance.on_failure}")

    if context.gm_secret_plot:
        user_parts.append("GM SECRET PLOT (server-side; steer by it, never quote it): "
                          + context.gm_secret_plot)

    if context.director_note:
        user_parts.append("DIRECTOR NOTE (GM live steering; obey over the secret plot): "
                          + context.director_note)

    user_parts.append("Decide the required checks and immediate mutations for this turn. "
                      "Respond with the JSON object only.")
    return [
        {"role": "system", "content": ADJUDICATOR_SYSTEM},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


# ---------------------------------------------------------------------------
# Pass 2 — Narrator (pure prose; thinking=none; streaming)
# ---------------------------------------------------------------------------

NARRATOR_SYSTEM = """You are the narrator (the GM's voice) of a D&D 5e campaign. \
Write the turn's narration as flowing second-person prose addressed to the party.

Rules:
- Plain prose ONLY. No JSON, no markdown, no bullet lists, no dice notation, \
no out-of-character commentary.
- 120-300 words. Present tense, vivid but restrained; end on a hook or pressure.
- The scene summary states what mechanically happened (including dice outcomes). \
Narrate it — do not contradict it, do not re-roll or re-adjudicate anything.
- If outcome guidance is provided, weave in ONLY the outcome that matches the \
scene summary's stated result.
- Fired-clock consequences and any twist text given to you are canon: weave \
them into the scene naturally.
- The GM secret plot is DIRECTION ONLY: let it shape subtext and foreshadowing, \
but NEVER quote it, name it, or let a character state it.
- In dream mode, write a dream sequence: surreal but tied to the given backstory \
fact, and it must end with the party waking."""


def narration_messages(context: NarrationContext) -> Messages:
    """Pass 2: what the narrator must weave in (plan §9 injections)."""
    user_parts: list[str] = [
        f"Turn {context.turn_number}.",
        f"SCENE SUMMARY (mechanical truth — narrate exactly this):\n{context.scene_summary}",
    ]

    if context.dream:
        user_parts.append(
            "DREAM MODE (long rest): write the dream sequence, tied to this \
backstory fact:\n" + (context.backstory_fact or "the party's shared past.")
        )
    else:
        if context.post_roll_guidance is not None:
            user_parts.append(
                "OUTCOME GUIDANCE (weave in the branch matching the scene summary):\n"
                f"- on_success: {context.post_roll_guidance.on_success}\n"
                f"- on_failure: {context.post_roll_guidance.on_failure}"
            )
        if context.fired_clock_descriptions:
            user_parts.append("FIRED CLOCK CONSEQUENCES (canon — weave in):\n"
                              + "\n".join(f"- {d}" for d in context.fired_clock_descriptions))
        if context.crit_fail_twist:
            user_parts.append(f"TWIST OF FATE (oracle text — weave in): {context.crit_fail_twist}")

    if context.lore_context:
        user_parts.append("LORE CONTEXT (facts to color the scene, never info-dump):\n"
                          + "\n".join(f"- {entry}" for entry in context.lore_context))

    if context.gm_secret_plot:
        user_parts.append("GM SECRET PLOT (direction only — NEVER quote or reveal): "
                          + context.gm_secret_plot)

    user_parts.append("Write the narration prose now.")
    return [
        {"role": "system", "content": NARRATOR_SYSTEM},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


# ---------------------------------------------------------------------------
# Pass 0 — Session-zero worldgen (three strict-JSON calls; thinking=default)
# ---------------------------------------------------------------------------

_WORLDGEN_JSON_RULE = (
    "Respond with ONE JSON object and nothing else — no prose, no markdown \
fences. Unknown keys are rejected; every listed key is required unless marked \
optional/nullable."
)

WORLDGEN_0A_SYSTEM = f"""You are the session-zero world builder for a D&D 5e \
campaign. Call 0A creates the world, its factions, and the GM's secret plot.

{_WORLDGEN_JSON_RULE}

Schema (EXACTLY 3 factions, EXACTLY 5 locations):

{{
  "title": "<campaign title>",
  "setting_summary": "<20+ chars: the setting in 2-3 sentences>",
  "gm_secret_plot": "<1-2000 chars: a truth only the GM knows; it must recontextualize the setting and give the party a reason to act; server-side — players never see it>",
  "factions": [
    {{"name": "<1-80 chars>", "goal": "<1-300 chars: what the faction wants and how far it will go>"}}
    // exactly 3, mutually opposed or competitive
  ],
  "locations": [
    {{"name": "<1-80 chars>", "region": "<1-80 chars>", "biome": "<1-60 chars, e.g. crypt/city/forest/ruins/dungeon/coast/mountain>", \
"mood": "<1-60 chars>", "backdrop_id": "<1-60 chars, snake_case visual theme id>", \
"description": "<1-1000 chars: sensory, playable, hints at a hook>", \
"connected_location_indices": [<ints in [0,5), other locations this one connects to>]}}
    // exactly 5; the graph should be connected (every location reachable from some other)
}}

Design rules:
- The three factions must pull the party in different directions.
- Location 0 is the starting location: make it playable and hook-bearing.
- If an SRD creature/spell reference list is provided, you MAY name those \
creatures/spells in descriptions and plot (grounding); do not invent stat \
blocks, just use names for flavor and threats."""


WORLDGEN_0B_SYSTEM = f"""You are the session-zero world builder for a D&D 5e \
campaign. Call 0B creates the NPCs and the quest graph, referencing the \
already-built factions and locations BY INDEX.

{_WORLDGEN_JSON_RULE}

Schema (6-8 NPCs; EXACTLY 3 quests with EXACTLY one "main"):

{{
  "npcs": [
    {{"name": "<1-80 chars>", "role": "<1-100 chars>", "faction_index": <int in [0,3) or null>, \
"location_index": <int in [0,5) or null>, "disposition": <int -100..100, default 0>, \
"personality": "<1 sentence, ≤120 chars: how they speak and act>", "secrets": ["<GM-facing truth, ≤100 chars each; 1-2 max>"], \
"known_facts": ["<short phrase, ≤80 chars each>"], "portrait_id": "<snake_case id or null>"}}
  ],
  "quests": [
    {{"title": "<1-120 chars>", "quest_type": "main" | "side", "summary": "<1-2 sentences, ≤200 chars: what the party must do>", \
"stages": [
      {{"stage_id": "<unique within this quest, e.g. main_1>", "title": "<1-120 chars>", \
"description": "<1 sentence, ≤150 chars: what happens at this stage>", \
"on_success_stage": "<stage_id within THIS quest or null>", \
"on_failure_stage": "<stage_id within THIS quest or null>"}}
      // at least 2 stages; FAIL-FORWARD: no dead ends — every failure transition \
leads to another stage of the same quest (or null only on the final stage)
    ],
    "reward_text": "<1 sentence, ≤120 chars, or null>"}}
  ]
}}

Hard rules:
- faction_index / location_index MUST be valid indices into the lists provided \
in the user message; null means unaffiliated / unattached.
- At least half the NPCs should carry a secret or a faction tie.
- The main quest must converge the three factions' goals into one confrontation; \
side quests should be completable independently and reference NPCs/locations \
by name.
- stage_id values must be unique per quest; transition targets must be stage \
ids OF THE SAME QUEST (cross-quest references are rejected).
- Respect EVERY stated length cap — stay compact; the whole JSON must fit in \
one emission."""


WORLDGEN_0C_SYSTEM = f"""You are the session-zero world builder for a D&D 5e \
campaign. Call 0C creates the world clocks and the opening narration.

{_WORLDGEN_JSON_RULE}

Schema (EXACTLY 3 clocks):

{{
  "clocks": [
    {{"name": "<1-80 chars>", "segments_total": <int 4-12, default 6>, \
"trigger_description": "<1-500 chars: what visibly happens in the world when this clock completes; GM-facing>", \
"faction_index": <int in [0,3) or null>}}
  ],
  "opening_narration": "<50-4000 chars: second-person prose dropping the party into location 0 at the story's opening beat; end on a hook; never mention the gm_secret_plot explicitly>"
}}

Design rules:
- Each clock is a different pressure: one faction-driven, one environment/event-driven, \
one NPC-driven where possible.
- Clocks must be tickable by ordinary player actions over ~10-20 turns.
- The opening narration establishes place, mood, and the first question — and \
must be playable text (the players read it as the campaign begins)."""


def _faction_index_block(gen0a: WorldGen0A) -> str:
    return "\n".join(f"- [{i}] {f.name}: {f.goal}" for i, f in enumerate(gen0a.factions))


def _location_index_block(gen0a: WorldGen0A) -> str:
    return "\n".join(
        f"- [{i}] {loc.name} ({loc.region}, biome={loc.biome}, mood={loc.mood}): {loc.description[:220]}"
        for i, loc in enumerate(gen0a.locations)
    )


def worldgen_messages_0a(context: WorldGenContext, *, srd_reference: str = "") -> Messages:
    user_parts: list[str] = []
    if context.theme_prompt:
        user_parts.append("HOST THEME / PREMISE (obey it):\n" + context.theme_prompt)
    else:
        user_parts.append("No host theme given — choose a compelling D&D 5e premise "
                          "and state it in setting_summary.")
    if srd_reference:
        user_parts.append("SRD REFERENCE (grounding pool — prefer these names for "
                          "creatures/threats/spells):\n" + srd_reference)
    if context.lore_pack_id:
        user_parts.append(f"Lore pack in use: {context.lore_pack_id} — weave its themes in "
                          "where natural.")
    user_parts.append("Build the world now (call 0A). JSON only.")
    return [
        {"role": "system", "content": WORLDGEN_0A_SYSTEM},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


def worldgen_messages_0b(
    context: WorldGenContext, gen0a: WorldGen0A, *, srd_reference: str = ""
) -> Messages:
    user_parts: list[str] = [
        f"Campaign: {gen0a.title} — {gen0a.setting_summary}",
        "FACTIONS (reference by index):\n" + _faction_index_block(gen0a),
        "LOCATIONS (reference by index):\n" + _location_index_block(gen0a),
    ]
    if srd_reference:
        user_parts.append("SRD REFERENCE (grounding pool):\n" + srd_reference)
    if context.theme_prompt:
        user_parts.append("HOST THEME (still in force):\n" + context.theme_prompt)
    user_parts.append("Build the NPCs and quest graph now (call 0B). JSON only.")
    return [
        {"role": "system", "content": WORLDGEN_0B_SYSTEM},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


def worldgen_messages_0c(context: WorldGenContext, gen0a: WorldGen0A, gen0b: WorldGen0B) -> Messages:
    npc_names = ", ".join(n.name for n in gen0b.npcs)
    quest_titles = "; ".join(f"{q.title} ({q.quest_type})" for q in gen0b.quests)
    user_parts: list[str] = [
        f"Campaign: {gen0a.title} — {gen0a.setting_summary}",
        "FACTIONS (reference by index):\n" + _faction_index_block(gen0a),
        "LOCATIONS (starting location is [0]):\n" + _location_index_block(gen0a),
        f"NPCS already created: {npc_names}",
        f"QUESTS already created: {quest_titles}",
    ]
    if context.theme_prompt:
        user_parts.append("HOST THEME (still in force):\n" + context.theme_prompt)
    user_parts.append("Build the clocks and opening narration now (call 0C). JSON only.")
    return [
        {"role": "system", "content": WORLDGEN_0C_SYSTEM},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


# ---------------------------------------------------------------------------
# Repair loop (1 retry; errors fed back — REVIEW R2 / seam obligations)
# ---------------------------------------------------------------------------


def repair_instruction(error_text: str, last_output: str) -> str:
    """Tightening instruction for the single strict-JSON repair retry."""
    trimmed = last_output.strip()
    if len(trimmed) > 1500:
        trimmed = trimmed[:1500] + "...(truncated)"
    return (
        "Your previous response failed validation. Validation errors:\n"
        f"{error_text}\n\n"
        "Your previous (rejected) output was:\n"
        f"{trimmed}\n\n"
        "Re-emit the COMPLETE corrected JSON object only — same schema, every "
        "required key present, no extra keys, no prose, no markdown fences. "
        "Fix exactly the listed errors and change nothing else."
    )

