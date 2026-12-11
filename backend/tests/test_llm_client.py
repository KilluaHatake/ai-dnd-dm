"""V7/M5 — StrataLLMClient + worldgen-support tests.

ALL HTTP is mocked (``httpx.MockTransport``) — this suite never touches the
live strata server (the live proof lives in ``scripts/proof_worldgen.py`` and
its committed artifact ``docs/worldgen-proof.md``). Covered per the task gate:

* slot polling / queue wait / dispatch-anyway-on-timeout,
* 502 ``structured_output_failed`` doubling-retry + 4096 cap,
* empty-content + ``finish_reason=length`` doubling (probe §2.8 quirk),
* 503 single-retry policy, 400 fail-fast, timeout mapping,
* strict-JSON repair paths (trim-to-last-object, 1-retry error feedback,
  exhaustion → ``LLMValidationError`` — raw output never trusted),
* thinking-knob request bodies (integer ``thinking_budget_tokens`` /
  ``reasoning_effort: "none"`` / both omitted),
* SSE narrator collection (keep-alive comments, ``[DONE]``),
* frozen-protocol conformance + the ``app.ai.worldgen`` SRD helpers.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.ai import worldgen
from app.ai.llm_client import (
    ADJUDICATION_MAX_TOKENS,
    NARRATION_MAX_TOKENS,
    WORLDGEN_MAX_TOKENS,
    LLMGenerationError,
    LLMRequestError,
    LLMTimeoutError,
    LLMUnavailableError,
    LLMValidationError,
    StrataLLMClient,
    _extract_last_json_object,
)
from app.ai.llm_seam import (
    LLMClient,
    AdjudicationContext,
    NarrationContext,
    PartySnapshot,
    WorldGenContext,
    _fake_worldgen,
)
from app.ai.schemas import AdjudicationResult
from app.db import database

# ---------------------------------------------------------------------------
# fixtures / fake strata
# ---------------------------------------------------------------------------

VALID_ADJUDICATION = {
    "required_checks": [
        {
            "check_id": "chk_t1_1",
            "character_id": "char_1",
            "ability": "WIS",
            "skill": "insight",
            "dc": 13,
            "reason": "Sense the hidden danger.",
        }
    ],
    "immediate_mutations": [],
    "post_roll_guidance": {"on_success": "Clear.", "on_failure": "Dread."},
    "new_world_facts": ["The party ventured deeper."],
}

ADJ_CONTEXT = AdjudicationContext(
    turn_number=1,
    spatial_digest="entities: goblin@ent_1 (3,4)",
    party=[PartySnapshot(character_id="char_1", name="Kael", hp_current=10,
                         hp_max=10, stats={"STR": 10}, position=(1, 1))],
    gm_secret_plot="PLOT_SENTINEL",
)

NARR_CONTEXT = NarrationContext(turn_number=1, scene_summary="The scout spot *** danger.")


def chat_ok(content: str, *, finish: str = "stop", reasoning: int = 0,
            tps: float = 70.0) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"role": "assistant", "content": content},
                         "finish_reason": finish}],
            "usage": {"completion_tokens_details": {"reasoning_tokens": reasoning}},
            "timings": {"predicted_per_second": tps},
        },
    )


def sse_response(pieces: list[str], *, finish: str = "stop", reasoning: int = 0) -> httpx.Response:
    """Probe §2.4 wire shape: keep-alive comments, delta.content chunks,
    final chunk with finish_reason + usage (no stream_options), [DONE]."""
    lines = [": keep-alive", ""]
    for piece in pieces:
        lines.append("data: " + json.dumps({"choices": [{"delta": {"content": piece}}]}))
        lines.append("")
    lines.append(
        "data: "
        + json.dumps(
            {
                "choices": [{"delta": {}, "finish_reason": finish}],
                "usage": {"completion_tokens_details": {"reasoning_tokens": reasoning}},
            }
        )
    )
    lines.append("")
    lines.append("data: [DONE]")
    lines.append("")
    return httpx.Response(200, text="\n".join(lines),
                          headers={"content-type": "text/event-stream"})


def truncation_502() -> httpx.Response:
    return httpx.Response(
        502,
        json={"error": {"type": "structured_output_failed", "code": "structured_output_failed",
                        "message": "structured output was incomplete (finish_reason=length); "
                                   "increase the output budget"}},
    )


class FakeStrata:
    """Mock-transport router: /slots (busy for the first N polls), /status,
    /health, and a scripted queue of /v1/chat/completions responses."""

    def __init__(self, *, slots_busy_for: int = 0, chat_responses: list[Any] | None = None):
        self.slots_busy_for = slots_busy_for
        self.slot_polls = 0
        self.status_polls = 0
        self.chat_responses: list[Any] = list(chat_responses or [])
        self.chat_bodies: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/slots":
            self.slot_polls += 1
            busy = self.slot_polls <= self.slots_busy_for
            return httpx.Response(
                200,
                json=[{"id": 0, "n_ctx": 262144, "is_processing": busy, "n_prompt_tokens": 10}],
            )
        if path == "/status":
            self.status_polls += 1
            return httpx.Response(200, json={"busy": True, "queued": 1, "phase": "generating",
                                             "generated": 42, "thinking_budget": 65536})
        if path == "/health":
            return httpx.Response(200, json={"status": "ok", "loaded": True, "model": "m"})
        if path == "/v1/chat/completions":
            self.chat_bodies.append(json.loads(request.content))
            if not self.chat_responses:
                raise AssertionError("FakeStrata: no scripted response left for a chat call")
            item = self.chat_responses.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        return httpx.Response(404, json={"error": "not found"})

    @property
    def chat_max_tokens(self) -> list[int]:
        return [body["max_tokens"] for body in self.chat_bodies]


def make_client(source: Any, **kwargs: Any) -> StrataLLMClient:
    """Client over a MOCKED transport: FakeStrata router, raw async transport,
    or a sync handler callable. Live HTTP is never possible here."""
    kwargs.setdefault("slot_poll_interval", 0.001)
    kwargs.setdefault("slot_wait_timeout", 0.5)
    kwargs.setdefault("retry_backoff_s", 0.001)
    if isinstance(source, FakeStrata):
        transport: httpx.AsyncBaseTransport = httpx.MockTransport(source.handler)
    elif isinstance(source, httpx.AsyncBaseTransport):
        transport = source
    elif callable(source):
        transport = httpx.MockTransport(source)
    else:
        raise TypeError(f"cannot build a mocked transport from {source!r}")
    return StrataLLMClient(transport=transport, **kwargs)


# ---------------------------------------------------------------------------
# protocol conformance + thinking knobs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_conforms_to_frozen_llm_protocol() -> None:
    fake = FakeStrata()
    async with make_client(fake) as client:
        assert isinstance(client, LLMClient)  # runtime_checkable structural check


@pytest.mark.asyncio
async def test_adjudication_request_body_thinking_knobs() -> None:
    fake = FakeStrata(chat_responses=[chat_ok(json.dumps(VALID_ADJUDICATION))])
    async with make_client(fake) as client:
        result = await client.generate_adjudication(ADJ_CONTEXT)
    assert isinstance(result, AdjudicationResult)
    body = fake.chat_bodies[0]
    # low → INTEGER thinking budget (probe C1/C2: strings are rejected 400)
    assert body["thinking_budget_tokens"] == 256
    assert isinstance(body["thinking_budget_tokens"], int)
    assert "reasoning_effort" not in body
    # strict-JSON call → grammar-enforced JSON mode + adjudication baseline
    assert body["response_format"] == {"type": "json_object"}
    assert body["max_tokens"] == ADJUDICATION_MAX_TOKENS
    assert body["stream"] is False
    # the server-only plot rides the PROMPT (decision D7), never the wire body keys
    assert "PLOT_SENTINEL" in body["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_narration_request_body_streaming_effort_none() -> None:
    fake = FakeStrata(chat_responses=[sse_response(["The corridor ", "goes cold."])])
    async with make_client(fake) as client:
        text = await client.generate_narration(NARR_CONTEXT)
    assert text == "The corridor goes cold."
    body = fake.chat_bodies[0]
    # none → reasoning_effort "none" (probe C5: thinking disabled, proven)
    assert body["reasoning_effort"] == "none"
    assert "thinking_budget_tokens" not in body
    assert body["stream"] is True
    assert body["max_tokens"] == NARRATION_MAX_TOKENS
    assert "response_format" not in body  # pure prose, not JSON mode


@pytest.mark.asyncio
async def test_worldgen_request_bodies_omit_thinking_fields() -> None:
    bundle = _fake_worldgen()
    fake = FakeStrata(chat_responses=[
        chat_ok(bundle.pass_0a.model_dump_json()),
        chat_ok(bundle.pass_0b.model_dump_json()),
        chat_ok(bundle.pass_0c.model_dump_json()),
    ])
    async with make_client(fake, content_conn=None, corpus_root="/nonexistent") as client:
        result = await client.generate_worldgen(WorldGenContext(theme_prompt="gloom"))
    assert result.pass_0a.title == bundle.pass_0a.title
    assert len(fake.chat_bodies) == 3
    for body in fake.chat_bodies:
        # "default" (worldgen high) → BOTH knobs omitted; model thinks by default
        assert "thinking_budget_tokens" not in body
        assert "reasoning_effort" not in body
        assert body["response_format"] == {"type": "json_object"}
        assert body["max_tokens"] == WORLDGEN_MAX_TOKENS
    # 0B prompt embeds the validated 0A (index cross-references stay consistent)
    assert bundle.pass_0a.factions[0].name in fake.chat_bodies[1]["messages"][-1]["content"]


@pytest.mark.asyncio
async def test_narration_sse_skips_keepalives_and_reads_done() -> None:
    fake = FakeStrata(chat_responses=[
        sse_response(["Cold rain ", "needles the crypt."], reasoning=0),
    ])
    async with make_client(fake) as client:
        text = await client.generate_narration(NARR_CONTEXT)
    assert text == "Cold rain needles the crypt."
    audit = client.call_log[-1]
    assert audit.status == "ok"
    assert audit.reasoning_tokens == 0


# ---------------------------------------------------------------------------
# slot-aware queue
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_slot_polling_waits_for_idle_slot() -> None:
    fake = FakeStrata(slots_busy_for=2, chat_responses=[chat_ok(json.dumps(VALID_ADJUDICATION))])
    async with make_client(fake) as client:
        await client.generate_adjudication(ADJ_CONTEXT)
    assert fake.slot_polls >= 3  # busy, busy, idle → dispatch
    assert fake.status_polls >= 1  # /status observability rides the first busy poll
    assert len(fake.chat_bodies) == 1
    assert client.call_log[-1].queue_wait_s is not None


@pytest.mark.asyncio
async def test_slot_wait_timeout_dispatches_anyway() -> None:
    # Strata queues rather than 503s under contention — queueing is NOT failure:
    # on timeout the request dispatches anyway (probe §3.5).
    fake = FakeStrata(slots_busy_for=10_000, chat_responses=[chat_ok(json.dumps(VALID_ADJUDICATION))])
    async with make_client(fake, slot_wait_timeout=0.05) as client:
        result = await client.generate_adjudication(ADJ_CONTEXT)
    assert isinstance(result, AdjudicationResult)
    assert len(fake.chat_bodies) == 1


@pytest.mark.asyncio
async def test_slot_poll_failure_does_not_block_dispatch() -> None:
    class NoSlots:
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/chat/completions":
                return chat_ok(json.dumps(VALID_ADJUDICATION))
            return httpx.Response(404, json={"error": "no such endpoint"})

    async with make_client(NoSlots().handler) as client:
        result = await client.generate_adjudication(ADJ_CONTEXT)
    assert isinstance(result, AdjudicationResult)


# ---------------------------------------------------------------------------
# doubling ladder + error taxonomy
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_502_structured_output_failed_doubles_max_tokens() -> None:
    fake = FakeStrata(chat_responses=[truncation_502(), chat_ok(json.dumps(VALID_ADJUDICATION))])
    async with make_client(fake) as client:
        result = await client.generate_adjudication(ADJ_CONTEXT)
    assert isinstance(result, AdjudicationResult)
    assert fake.chat_max_tokens == [ADJUDICATION_MAX_TOKENS, ADJUDICATION_MAX_TOKENS * 2]
    assert [a.status for a in client.call_log] == ["error", "ok"]


@pytest.mark.asyncio
async def test_empty_content_finish_length_doubles() -> None:
    # Probe §2.8 quirk: thinking ate the whole cap → 200 + empty + length.
    fake = FakeStrata(chat_responses=[chat_ok("", finish="length"),
                                      chat_ok(json.dumps(VALID_ADJUDICATION))])
    async with make_client(fake) as client:
        result = await client.generate_adjudication(ADJ_CONTEXT)
    assert isinstance(result, AdjudicationResult)
    assert fake.chat_max_tokens == [ADJUDICATION_MAX_TOKENS, ADJUDICATION_MAX_TOKENS * 2]


@pytest.mark.asyncio
async def test_doubling_ladder_caps_at_4096_then_raises() -> None:
    fake = FakeStrata(chat_responses=[truncation_502()] * 10)
    async with make_client(fake) as client:
        with pytest.raises(LLMGenerationError):
            await client.generate_adjudication(ADJ_CONTEXT)
    # Ladder: initial + ≤3 doublings, capped at 4096 (client policy; server
    # ceiling 131072). Probe §4.3 then falls back to effort-none, which runs
    # the ladder once more before LLMGenerationError surfaces.
    assert fake.chat_max_tokens == [768, 1536, 3072, 4096] * 2
    assert all("reasoning_effort" not in b for b in fake.chat_bodies[:4])
    assert fake.chat_bodies[4]["reasoning_effort"] == "none"


@pytest.mark.asyncio
async def test_effort_none_fallback_after_truncation_ladder() -> None:
    # Probe §4.3: truncation persisting at the 4096 cap WITH thinking on →
    # fall back to reasoning_effort "none" (never raise the cap further),
    # then continue the normal validate/repair pipeline.
    bundle = _fake_worldgen()
    fake = FakeStrata(chat_responses=[
        truncation_502(), truncation_502(),
        chat_ok(bundle.pass_0a.model_dump_json()),
        chat_ok(bundle.pass_0b.model_dump_json()),
        chat_ok(bundle.pass_0c.model_dump_json()),
    ])
    async with make_client(fake, content_conn=None, corpus_root="/nonexistent") as client:
        result = await client.generate_worldgen(WorldGenContext(theme_prompt="gloom"))
    assert result.pass_0a.title == bundle.pass_0a.title
    # 0A ladder: 2048 → 4096 (cap) → raise → effort-none fallback restarts at
    # 2048; 0B/0C then run thinking-on again (the fallback is per-call).
    assert fake.chat_max_tokens == [WORLDGEN_MAX_TOKENS, WORLDGEN_MAX_TOKENS * 2,
                                    WORLDGEN_MAX_TOKENS, WORLDGEN_MAX_TOKENS,
                                    WORLDGEN_MAX_TOKENS]
    # Ladder attempts run thinking-on (knobs omitted); the fallback turns
    # thinking off via reasoning_effort "none".
    assert "reasoning_effort" not in fake.chat_bodies[0]
    assert "reasoning_effort" not in fake.chat_bodies[1]
    assert fake.chat_bodies[2]["reasoning_effort"] == "none"
    assert "thinking_budget_tokens" not in fake.chat_bodies[2]
    # 0B/0C after the fallback: thinking-on again (knobs omitted)
    assert "reasoning_effort" not in fake.chat_bodies[3]
    assert "reasoning_effort" not in fake.chat_bodies[4]


@pytest.mark.asyncio
async def test_overlong_strings_truncated_deterministically() -> None:
    # Live-verified: the model cannot count characters (verbose faction goals
    # survive a repair round-trip). The client normalizes string_too_long
    # violations deterministically and re-validates (probe §4.2) — no repair
    # round-trip needed.
    bundle = _fake_worldgen()
    too_long = bundle.pass_0a.model_dump()
    too_long["factions"][0]["goal"] = "x" * 400
    fake = FakeStrata(chat_responses=[
        chat_ok(json.dumps(too_long)),
        chat_ok(bundle.pass_0b.model_dump_json()),
        chat_ok(bundle.pass_0c.model_dump_json()),
    ])
    async with make_client(fake, content_conn=None, corpus_root="/nonexistent") as client:
        result = await client.generate_worldgen(WorldGenContext(theme_prompt="gloom"))
    assert len(fake.chat_bodies) == 3  # deterministic fix — no repair round-trip
    goal = result.pass_0a.factions[0].goal
    assert len(goal) <= 300
    assert goal.startswith("xxx")


@pytest.mark.asyncio
async def test_503_single_retry_then_success() -> None:
    fake = FakeStrata(chat_responses=[httpx.Response(503, text="busy"),
                                      chat_ok(json.dumps(VALID_ADJUDICATION))])
    async with make_client(fake) as client:
        result = await client.generate_adjudication(ADJ_CONTEXT)
    assert isinstance(result, AdjudicationResult)
    assert len(fake.chat_bodies) == 2  # exactly one 503 retry (policy kept)


@pytest.mark.asyncio
async def test_503_twice_raises_unavailable() -> None:
    fake = FakeStrata(chat_responses=[httpx.Response(503, text="busy")] * 2)
    async with make_client(fake) as client:
        with pytest.raises(LLMUnavailableError):
            await client.generate_adjudication(ADJ_CONTEXT)
    assert len(fake.chat_bodies) == 2


@pytest.mark.asyncio
async def test_400_fails_fast_no_retry() -> None:
    fake = FakeStrata(chat_responses=[httpx.Response(
        400, json={"error": {"type": "invalid_request_error",
                             "message": "reasoning_budget_tokens='none': expected a whole number"}})])
    async with make_client(fake) as client:
        with pytest.raises(LLMRequestError):
            await client.generate_adjudication(ADJ_CONTEXT)
    assert len(fake.chat_bodies) == 1  # never retried (probe §3.3)


@pytest.mark.asyncio
async def test_timeout_maps_to_llm_timeout_error() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/chat/completions":
            raise httpx.ReadTimeout("read timed out", request=request)
        return httpx.Response(200, json=[{"id": 0, "is_processing": False}])

    async with make_client(timeout_handler) as client:  # type: ignore[arg-type]
        with pytest.raises(LLMTimeoutError):
            await client.generate_adjudication(ADJ_CONTEXT)


@pytest.mark.asyncio
async def test_cancellation_propagates() -> None:
    # Cancellation-safe: CancelledError is never swallowed into an LLMError.
    started = asyncio.Event()

    async def hang_handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        if request.url.path == "/v1/chat/completions":
            started.set()
            await asyncio.sleep(3600)
        return httpx.Response(200, json=[{"id": 0, "is_processing": False}])

    transport = _HangingTransport(hang_handler)
    async with make_client(transport) as client:  # type: ignore[arg-type]
        task = asyncio.create_task(client.generate_adjudication(ADJ_CONTEXT))
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


class _HangingTransport(httpx.AsyncBaseTransport):
    """Async transport whose handler may await (MockTransport handlers are sync)."""

    def __init__(self, handler):
        self._handler = handler

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._handler(request)


# ---------------------------------------------------------------------------
# strict-JSON repair paths (frozen schemas; raw output never trusted)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_trailing_junk_trimmed_to_last_complete_object() -> None:
    junk = json.dumps(VALID_ADJUDICATION) + "\n\nLet me know if you need anything else!"
    fake = FakeStrata(chat_responses=[chat_ok(junk)])
    async with make_client(fake) as client:
        result = await client.generate_adjudication(ADJ_CONTEXT)
    assert isinstance(result, AdjudicationResult)
    assert len(fake.chat_bodies) == 1  # trim fixed it — no repair round-trip


@pytest.mark.asyncio
async def test_validation_error_feeds_back_once_for_repair() -> None:
    bad = dict(VALID_ADJUDICATION)
    bad["required_checks"] = [{**VALID_ADJUDICATION["required_checks"][0], "dc": 99}]
    fake = FakeStrata(chat_responses=[chat_ok(json.dumps(bad)),
                                      chat_ok(json.dumps(VALID_ADJUDICATION))])
    async with make_client(fake) as client:
        result = await client.generate_adjudication(ADJ_CONTEXT)
    assert isinstance(result, AdjudicationResult)
    assert len(fake.chat_bodies) == 2
    repair_messages = fake.chat_bodies[1]["messages"]
    # The rejected output rides back as an assistant turn; the tightening
    # instruction (with the Pydantic error text) as the final user turn.
    assert repair_messages[-2]["role"] == "assistant"
    assert "dc" in repair_messages[-2]["content"]
    assert repair_messages[-1]["role"] == "user"
    assert "failed validation" in repair_messages[-1]["content"]
    assert repair_messages[-1]["content"].count("99") >= 1 or "30" in repair_messages[-1]["content"]


@pytest.mark.asyncio
async def test_repair_exhausted_raises_validation_error() -> None:
    bad = dict(VALID_ADJUDICATION)
    bad["required_checks"] = [{**VALID_ADJUDICATION["required_checks"][0], "dc": 99}]
    fake = FakeStrata(chat_responses=[chat_ok(json.dumps(bad)), chat_ok(json.dumps(bad))])
    async with make_client(fake) as client:
        with pytest.raises(LLMValidationError):
            await client.generate_adjudication(ADJ_CONTEXT)
    assert len(fake.chat_bodies) == 2  # exactly ONE repair retry, then give up


@pytest.mark.asyncio
async def test_unparseable_output_without_object_raises() -> None:
    fake = FakeStrata(chat_responses=[chat_ok("Sorry, I cannot help with that."),
                                      chat_ok("Still prose, no JSON.")])
    async with make_client(fake) as client:
        with pytest.raises(LLMValidationError):
            await client.generate_adjudication(ADJ_CONTEXT)


def test_extract_last_json_object_edge_cases() -> None:
    assert _extract_last_json_object('pre {"a": 1} post') == '{"a": 1}'
    assert _extract_last_json_object('{"a": 1} middle {"b": {"c": 2}} tail') == '{"b": {"c": 2}}'
    assert _extract_last_json_object('{"s": "brace } inside"}') == '{"s": "brace } inside"}'
    assert _extract_last_json_object('{"escaped": "quote \\" and brace }"}') is not None
    assert _extract_last_json_object("no braces at all") is None
    assert _extract_last_json_object('{"unclosed": 1') is None


# ---------------------------------------------------------------------------
# observability + health
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_call_audit_records_reasoning_and_throughput() -> None:
    fake = FakeStrata(chat_responses=[chat_ok(json.dumps(VALID_ADJUDICATION), reasoning=17, tps=83.5)])
    async with make_client(fake) as client:
        await client.generate_adjudication(ADJ_CONTEXT)
    audit = client.call_log[-1]
    assert audit.call == "adjudication"
    assert audit.status == "ok"
    assert audit.reasoning_tokens == 17
    assert audit.gen_tps == 83.5
    assert audit.finish_reason == "stop"
    assert audit.max_tokens == ADJUDICATION_MAX_TOKENS


@pytest.mark.asyncio
async def test_health_readiness_probe() -> None:
    fake = FakeStrata()
    async with make_client(fake) as client:
        health = await client.health()
    assert health == {"status": "ok", "loaded": True, "model": "m"}


# ---------------------------------------------------------------------------
# app.ai.worldgen — SRD grounding (hermetic: tmp DB + monkeypatched corpus)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_srd_reference_from_content_db(tmp_path) -> None:
    conn = await database.init_content_db(tmp_path / "content.db")
    try:
        await conn.execute(
            "INSERT INTO srd_creatures (slug, name, source_doc, creature_type, size, cr, ac, hp,"
            " speed_json, stats_json, actions_json) VALUES "
            "('goblin', 'Goblin', 'srd', 'humanoid', 'Small', 0.25, 15, 7, '{}', '{}', '[]')"
        )
        await conn.execute(
            "INSERT INTO srd_spells (slug, name, level, school, casting_time, range_text,"
            " duration, classes_json, description) VALUES "
            "('fire-bolt', 'Fire Bolt', 0, 'evocation', '1 action', '120 feet', 'Instant',"
            " '[]', 'A bolt of fire.')"
        )
        digest = await worldgen.build_srd_reference(conn)
    finally:
        await conn.close()
    assert "Goblin" in digest
    assert "CR 0.25" in digest
    assert "Fire Bolt" in digest


@pytest.mark.asyncio
async def test_srd_reference_falls_back_to_corpus(monkeypatch) -> None:
    # Q2=c offline fallback: no content.db rows → local corpus (monkeypatched
    # here so the suite never depends on the machine's corpus checkout).
    monkeypatch.setattr(
        worldgen.srd_lookup, "scan_corpus_creatures",
        lambda root=None: [{"name": "Rust Monster", "cr": 0.5}],
    )
    monkeypatch.setattr(
        worldgen.srd_lookup, "scan_corpus_spells", lambda root=None: [{"name": "Shillelagh"}],
    )
    digest = await worldgen.build_srd_reference(None, corpus_root="/does/not/exist")
    assert "Rust Monster" in digest
    assert "Shillelagh" in digest
    assert "offline corpus fallback" in digest


@pytest.mark.asyncio
async def test_srd_reference_empty_when_nothing_available(monkeypatch) -> None:
    monkeypatch.setattr(worldgen.srd_lookup, "scan_corpus_creatures", lambda root=None: [])
    monkeypatch.setattr(worldgen.srd_lookup, "scan_corpus_spells", lambda root=None: [])
    assert await worldgen.build_srd_reference(None, corpus_root="/nope") == ""


def test_creature_specs_from_srd_rows() -> None:
    # V2→V7 deferred flag: srd_lookup rows → CR-matched grid CreatureSpecs.
    rows = [
        {"name": "Goblin", "slug": "goblin", "cr": 0.25, "ac": 15, "hp": 7},
        {"name": "Ogre", "slug": "ogre", "cr": 2.0, "ac": 11, "hp": 59},
        {"name": "", "slug": "broken", "cr": 1.0, "ac": 12, "hp": 9},  # skipped
    ]
    specs = worldgen.creature_specs_from_srd(rows)  # type: ignore[arg-type]
    assert [s.name for s in specs] == ["Goblin", "Ogre"]
    assert specs[0].srd_slug == "goblin"
    assert specs[1].hp == 59 and specs[1].armor_class == 11
    assert all(s.is_hostile for s in specs)
    assert specs[0].resolved_sprite_id() == "monster_goblin"