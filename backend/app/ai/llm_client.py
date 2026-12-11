"""Slot-aware strata LLM client (V7/M5) — the real ``llm_seam.LLMClient``.

Implements the frozen ``app/ai/llm_seam.py`` protocol against the local
strata server (OpenAI-compatible, ``http://localhost:9999/v1``, single slot
shared with the orchestrator). Wire facts come from the V0.4 probe report
(``docs/strata-capabilities.md``) — every choice below cites its probe:

* **Slot-aware queue** (§1.2/§1.3/§3.5): poll ``GET /slots`` (+ ``GET /status``
  for observability) and wait for an idle slot before dispatch. Strata QUEUES
  under contention instead of 503ing — queueing is never treated as failure;
  on ``slot_wait_timeout`` the request dispatches anyway. ``503`` keeps a
  single-retry policy (never observed; policy per contract-freeze §4).
* **Thinking knobs** (§2.1/§2.4/§3.1): ``thinking_budget_tokens`` is
  INTEGER-only (strings → 400); ``0`` means *no cap*, not *off*. So:
  ``"none"`` → ``reasoning_effort: "none"`` (C5: reasoning_tokens=0 proven),
  ``"low"`` → ``thinking_budget_tokens: 256`` (seam table: low → 128–256),
  ``"default"`` (worldgen "high") → both omitted (model thinks by default).
* **JSON mode** (§2.5–§2.7/§3.4): grammar-enforced, all-or-nothing —
  truncation surfaces as a loud ``502 structured_output_failed``, never
  partial JSON. Strict-JSON calls set ``response_format`` and run the frozen
  ``app/ai/schemas.py`` models through: parse → trim-to-last-complete-object →
  validate → ONE repair retry feeding Pydantic errors back → never trust raw.
* **Doubling ladder** (§2.8/§3.3/§4.3): thinking tokens count against
  ``max_tokens``. Empty content + ``finish_reason=length`` (plain mode quirk)
  or 502 ``structured_output_failed`` → double ``max_tokens``, ≤3 retries,
  cap 4096 (client policy; server ceiling is 131072). ``400`` fails fast.
  Truncation persisting through the ladder WITH thinking on falls back to
  ``reasoning_effort: "none"`` + repair retry (probe §4.3 prescription).
* **Streaming narrator** (§2.4/§4.4): ``stream: true`` with effort=none —
  only ``delta.content`` arrives; ``: keep-alive`` comment lines while queued
  are skipped; usage rides the final chunk (no ``stream_options`` needed);
  terminator ``data: [DONE]``. Headers/TTFB are NOT a generation-start signal.
* **Timeouts** (§3.5/§4.4): read timeout ≥60 s (queue waits hit ~40 s on the
  shared slot); cancellation propagates (streams close via ``finally``).

Baselines: narration ``max_tokens=1200`` (task constraint), adjudication 768
(256 thinking budget + output headroom; C7b needed 61 thinking-off), worldgen
2048 (probe rec §4.3: 2048–4096).

Observability (§4.6): every attempt appends a :class:`CallAudit` (wall time,
queue wait, ``reasoning_tokens``, ``timings.predicted_per_second``) to
``client.call_log`` — wall-clock latency is queue-contaminated on the shared
slot, so ``timings`` is the truth; the proof script renders both.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel, TypeAdapter, ValidationError

from app.ai import prompts, worldgen
from app.ai.llm_seam import (
    AdjudicationContext,
    LLMClient,
    NarrationContext,
    ThinkingLevel,
    WorldGenBundle,
    WorldGenContext,
)
from app.ai.schemas import AdjudicationResult, WorldGen0A, WorldGen0B, WorldGen0C
from app.config import settings

log = logging.getLogger("app.ai.llm_client")

# -- per-call baselines (docs/strata-capabilities.md §4.3) -------------------

WORLDGEN_MAX_TOKENS = 2048
ADJUDICATION_MAX_TOKENS = 768
NARRATION_MAX_TOKENS = 1200

#: ThinkingLevel → strata wire fields (§3.1 knob matrix; strings → 400).
LOW_THINKING_BUDGET_TOKENS = 256  # seam table: low → 128–256 (integer-only)


# -- errors -------------------------------------------------------------------


class LLMError(Exception):
    """Base for every strata-client failure."""


class LLMRequestError(LLMError):
    """HTTP 400 — fail fast, never retried (§3.3)."""


class LLMUnavailableError(LLMError):
    """Strata unreachable / 503 ladder exhausted / non-truncation 5xx."""


class LLMTimeoutError(LLMError):
    """Request exceeded the configured timeout (queue waits included)."""


class LLMGenerationError(LLMError):
    """Generation kept truncating (empty+length / 502) through the doubling
    ladder or hit the 4096 cap."""


class LLMValidationError(LLMError):
    """Strict-JSON output still invalid after the single repair retry —
    raw output is never trusted through to the engine."""


class _Truncated(LLMError):
    """Internal ladder signal: 502 structured_output_failed or empty+length."""


# -- audit ---------------------------------------------------------------------


@dataclass(frozen=True)
class CallAudit:
    """One logical generation's observability record (per attempt appended)."""

    call: str
    attempt: int
    max_tokens: int
    status: str  # "ok" | "error"
    wall_s: float
    queue_wait_s: float | None
    finish_reason: str | None
    reasoning_tokens: int | None
    gen_tps: float | None  # timings.predicted_per_second (true throughput)
    error: str | None


# -- JSON helpers ----------------------------------------------------------------


def _extract_last_json_object(text: str) -> str | None:
    """Trim to the LAST complete top-level ``{...}`` (string/escape-aware
    brace matching). Returns None when no complete object exists."""
    spans: list[tuple[int, int]] = []
    depth = 0
    start = -1
    in_string = False
    escaped = False
    for i, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    spans.append((start, i + 1))
                    start = -1
    if not spans:
        return None
    lo, hi = spans[-1]
    return text[lo:hi]


def _parse_json(content: str) -> tuple[Any, str | None]:
    """json.loads with a trim-to-last-object fallback. Returns (value, error)."""
    try:
        return json.loads(content), None
    except ValueError:
        trimmed = _extract_last_json_object(content)
        if trimmed is not None:
            try:
                return json.loads(trimmed), None
            except ValueError:
                pass
        return None, "output was not parseable JSON"


def _truncate_for_length_errors(value: Any, errors: list[dict[str, Any]]) -> tuple[Any, bool]:
    """Deterministic schema repair for ``string_too_long`` violations: truncate
    the flagged strings to their frozen ``max_length``. The model cannot count
    characters reliably (live-verified: verbose faction goals survive a repair
    round-trip), so the client normalizes — probe §4.2 “normalize model
    formatting choices client-side”. The repaired value is STILL re-validated
    against the frozen schema; nothing raw is trusted through."""
    changed = False
    for err in errors:
        if err.get("type") != "string_too_long":
            continue
        max_len = (err.get("ctx") or {}).get("max_length")
        loc = err.get("loc") or ()
        if not isinstance(max_len, int) or not loc:
            continue
        node = value
        try:
            for part in loc[:-1]:
                node = node[part]
            last = loc[-1]
            current = node[last]
            if isinstance(current, str) and len(current) > max_len:
                node[last] = current[:max_len].rstrip()
                changed = True
        except (KeyError, IndexError, TypeError):
            continue
    return value, changed


def _validate_json(
    content: str, validator: type[BaseModel] | TypeAdapter[Any]
) -> tuple[BaseModel | None, str | None]:
    """Parse → validate against a frozen model. Returns (model, error_text).
    ``string_too_long`` violations get one deterministic truncation repair
    (re-validated against the frozen schema); other errors become text the
    repair retry can act on."""
    value, parse_error = _parse_json(content)
    if value is None:
        return None, parse_error
    try:
        if isinstance(validator, TypeAdapter):
            return validator.validate_python(value), None
        return validator.model_validate(value), None
    except ValidationError as exc:
        repaired, changed = _truncate_for_length_errors(value, exc.errors())
        if changed:
            try:
                if isinstance(validator, TypeAdapter):
                    return validator.validate_python(repaired), None
                return validator.model_validate(repaired), None
            except ValidationError as exc2:
                exc = exc2
        lines = [f"{'.'.join(str(loc) for loc in e['loc']) or '(root)'}: {e['msg']}"
                 for e in exc.errors()[:12]]
        return None, "; ".join(lines)


def _thinking_fields(thinking: ThinkingLevel) -> dict[str, Any]:
    """Frozen ``ThinkingLevel`` → strata request fields (probe §3.1)."""
    if thinking == "none":
        return {"reasoning_effort": "none"}  # C5: thinking disabled, proven
    if thinking == "low":
        return {"thinking_budget_tokens": LOW_THINKING_BUDGET_TOKENS}  # integer-only (C1/C2)
    return {}  # "default": omit both — the model thinks by default (worldgen high)


# -- the client -------------------------------------------------------------------


class StrataLLMClient(LLMClient):
    """Slot-aware OpenAI-compatible client for strata.

    Injection points: ``transport=``/``httpx_client=`` (tests — MockTransport,
    no live calls ever), ``content_conn=``/``corpus_root=`` (worldgen SRD
    grounding via :mod:`app.ai.worldgen`). ``call_log`` accumulates
    :class:`CallAudit` records for the proof/observability path.
    """

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        httpx_client: httpx.AsyncClient | None = None,
        content_conn: Any | None = None,
        corpus_root: str | Any | None = None,
        slot_poll_interval: float = 2.0,
        slot_wait_timeout: float = 180.0,
        max_doublings: int = 3,
        max_tokens_cap: int = 4096,
        retry_backoff_s: float = 2.0,
    ) -> None:
        self._base = (base_url or settings.LLM_BASE_URL).rstrip("/")
        # /slots + /status + /health live at the server root, not under /v1.
        self._root = self._base[: -len("/v1")] if self._base.endswith("/v1") else self._base
        self._model = model or settings.LLM_MODEL
        self._timeout = timeout if timeout is not None else float(settings.LLM_TIMEOUT_SECONDS)
        self._content_conn = content_conn
        self._corpus_root = corpus_root
        self._slot_poll_interval = slot_poll_interval
        self._slot_wait_timeout = slot_wait_timeout
        self._max_doublings = max_doublings
        self._max_tokens_cap = max_tokens_cap
        self._retry_backoff_s = retry_backoff_s
        self._srd_reference: str | None = None
        self.call_log: deque[CallAudit] = deque(maxlen=500)
        self._client = httpx_client or httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(self._timeout, connect=10.0),
        )

    # -- lifecycle ---------------------------------------------------------------

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "StrataLLMClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def health(self) -> dict[str, Any]:
        """GET /health — startup readiness gate (probe rec §4.6, R7)."""
        try:
            resp = await self._client.get(f"{self._root}/health")
        except httpx.HTTPError as exc:
            raise LLMUnavailableError(f"/health unreachable: {exc}") from exc
        if resp.status_code >= 400:
            raise LLMUnavailableError(f"/health HTTP {resp.status_code}: {resp.text[:200]}")
        return resp.json()

    # -- slot-aware queue (§3.5) ---------------------------------------------------

    async def _await_idle_slot(self, call: str) -> float | None:
        """Poll ``GET /slots`` until some slot is idle; ``GET /status`` rides
        along for observability. NEVER fails the dispatch: strata queues under
        contention (waits of 10–40 s observed), so on timeout we dispatch
        anyway — queueing is not failure. Returns queue-wait seconds (None
        when polling is unavailable, e.g. mocked transport without /slots)."""
        if self._slot_wait_timeout <= 0:
            return 0.0
        start = time.monotonic()
        deadline = start + self._slot_wait_timeout
        status_logged = False
        while True:
            try:
                resp = await self._client.get(f"{self._root}/slots")
                if resp.status_code != 200:
                    # Polling unavailable (unexpected shape) — dispatch anyway.
                    return None
                slots = resp.json()
            except (httpx.HTTPError, ValueError):
                return None
            if isinstance(slots, list) and any(
                isinstance(s, dict) and not s.get("is_processing") for s in slots
            ):
                return time.monotonic() - start
            if not status_logged:
                try:
                    status = (await self._client.get(f"{self._root}/status")).json()
                    log.info(
                        "%s: slot busy — strata phase=%r queued=%s (waiting ≤%.0fs)",
                        call, status.get("phase"), status.get("queued"),
                        self._slot_wait_timeout,
                    )
                except (httpx.HTTPError, ValueError):
                    pass
                status_logged = True
            if time.monotonic() >= deadline:
                log.warning(
                    "%s: slot still busy after %.0fs — dispatching anyway (strata queues)",
                    call, self._slot_wait_timeout,
                )
                return time.monotonic() - start
            await asyncio.sleep(self._slot_poll_interval)

    # -- transport core ---------------------------------------------------------------

    async def _post_chat(self, body: dict[str, Any]) -> httpx.Response:
        """POST /chat/completions with the 503 single-retry + error taxonomy.
        Raises :class:`_Truncated` for the doubling-ladder signals."""
        url = f"{self._base}/chat/completions"
        last_503: httpx.Response | None = None
        for attempt in range(2):  # 1 retry on 503 (never observed; policy kept)
            try:
                resp = await self._client.post(url, json=body)
            except httpx.TimeoutException as exc:
                raise LLMTimeoutError(f"strata timeout after {self._timeout}s: {exc}") from exc
            except httpx.HTTPError as exc:
                raise LLMUnavailableError(f"strata unreachable: {exc}") from exc
            if resp.status_code == 503:
                last_503 = resp
                await asyncio.sleep(self._retry_backoff_s)
                continue
            if resp.status_code == 400:
                raise LLMRequestError(f"400 fail-fast (no retry): {resp.text[:300]}")
            if resp.status_code == 502:
                text = resp.text
                if "structured_output_failed" in text:
                    raise _Truncated(f"502 structured_output_failed: {text[:200]}")
                raise LLMUnavailableError(f"502: {text[:300]}")
            if resp.status_code >= 400:
                raise LLMUnavailableError(f"HTTP {resp.status_code}: {resp.text[:300]}")
            return resp
        raise LLMUnavailableError(f"503 twice — strata slot unavailable: {last_503 and last_503.text[:200]}")

    async def _open_stream(self, body: dict[str, Any]) -> httpx.Response:
        """Streaming POST with the same 503/400/502 taxonomy (status checked
        before any body iteration; caller owns ``aclose``)."""
        url = f"{self._base}/chat/completions"
        for attempt in range(2):
            request = self._client.build_request("POST", url, json=body)
            try:
                resp = await self._client.send(request, stream=True)
            except httpx.TimeoutException as exc:
                raise LLMTimeoutError(f"strata timeout after {self._timeout}s: {exc}") from exc
            except httpx.HTTPError as exc:
                raise LLMUnavailableError(f"strata unreachable: {exc}") from exc
            if resp.status_code == 503 and attempt == 0:
                await resp.aclose()
                await asyncio.sleep(self._retry_backoff_s)
                continue
            if resp.status_code == 400:
                text = (await resp.aread()).decode("utf-8", "replace")
                await resp.aclose()
                raise LLMRequestError(f"400 fail-fast (no retry): {text[:300]}")
            if resp.status_code == 502:
                text = (await resp.aread()).decode("utf-8", "replace")
                await resp.aclose()
                if "structured_output_failed" in text:
                    raise _Truncated(f"502 structured_output_failed: {text[:200]}")
                raise LLMUnavailableError(f"502: {text[:300]}")
            if resp.status_code >= 400:
                text = (await resp.aread()).decode("utf-8", "replace")
                await resp.aclose()
                raise LLMUnavailableError(f"HTTP {resp.status_code}: {text[:300]}")
            return resp
        raise LLMUnavailableError("503 twice — strata slot unavailable")  # pragma: no cover

    @staticmethod
    def _audit(resp_body: dict[str, Any]) -> tuple[int | None, float | None]:
        """(reasoning_tokens, predicted_per_second) from usage/timings."""
        reasoning: int | None = None
        usage = resp_body.get("usage") or {}
        details = usage.get("completion_tokens_details") or {}
        if isinstance(details.get("reasoning_tokens"), int):
            reasoning = details["reasoning_tokens"]
        timings = resp_body.get("timings") or {}
        tps = timings.get("predicted_per_second")
        return reasoning, (float(tps) if isinstance(tps, (int, float)) else None)

    async def _plain_completion(self, body: dict[str, Any]) -> tuple[str, str | None, int | None, float | None]:
        resp = await self._post_chat(body)
        data = resp.json()
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content = message.get("content") or ""
        finish = choice.get("finish_reason")
        reasoning, tps = self._audit(data)
        if not content.strip() and finish == "length":
            # §2.8 quirk: thinking ate the whole cap — client-side doubling.
            raise _Truncated(f"empty content + finish_reason=length at max_tokens={body['max_tokens']}")
        return content, finish, reasoning, tps

    async def _stream_completion(self, body: dict[str, Any]) -> tuple[str, str | None, int | None, float | None]:
        """Collect an SSE stream (§2.4): skip ``: keep-alive`` comments, take
        ``delta.content`` only (effort=none ⇒ no reasoning noise), read
        finish_reason + usage from the final chunk, stop at ``[DONE]``.
        Cancellation-safe: ``finally`` closes the stream."""
        body = {**body, "stream": True}
        parts: list[str] = []
        finish_reason: str | None = None
        reasoning: int | None = None
        tps: float | None = None
        resp = await self._open_stream(body)
        try:
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line or line.startswith(":"):  # keep-alive comment / blank
                    continue
                if not line.startswith("data:"):
                    continue
                payload = line[len("data:"):].strip()
                if payload == "[DONE]":
                    break
                try:
                    chunk = json.loads(payload)
                except ValueError:
                    continue
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    piece = delta.get("content")
                    if piece:
                        parts.append(piece)
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]
                usage = chunk.get("usage")
                if isinstance(usage, dict):
                    details = usage.get("completion_tokens_details") or {}
                    if isinstance(details.get("reasoning_tokens"), int):
                        reasoning = details["reasoning_tokens"]
                if isinstance(chunk.get("timings"), dict):
                    value = chunk["timings"].get("predicted_per_second")
                    if isinstance(value, (int, float)):
                        tps = float(value)
        finally:
            await resp.aclose()
        content = "".join(parts)
        if not content.strip() and finish_reason == "length":
            raise _Truncated(f"empty stream + finish_reason=length at max_tokens={body['max_tokens']}")
        return content, finish_reason, reasoning, tps

    # -- the doubling ladder (§3.3/§4.3) ------------------------------------------------

    async def _complete(
        self,
        messages: list[dict[str, str]],
        *,
        call: str,
        max_tokens: int,
        thinking: ThinkingLevel,
        json_mode: bool,
        stream: bool,
    ) -> str:
        """One logical generation behind the slot queue + doubling ladder.
        Returns raw content (validation/repair is ``_complete_strict_json``'s
        job). Raises on ladder exhaustion — never returns truncated output."""
        queue_wait = await self._await_idle_slot(call)
        mt = max_tokens
        for attempt in range(self._max_doublings + 1):
            body: dict[str, Any] = {
                "model": self._model,
                "messages": messages,
                "max_tokens": mt,
                "stream": stream,
                **_thinking_fields(thinking),
            }
            if json_mode:
                body["response_format"] = {"type": "json_object"}
            t0 = time.monotonic()
            try:
                if stream:
                    content, finish, reasoning, tps = await self._stream_completion(body)
                else:
                    content, finish, reasoning, tps = await self._plain_completion(body)
            except _Truncated as exc:
                wall = time.monotonic() - t0
                self.call_log.append(CallAudit(call, attempt, mt, "error", wall, queue_wait,
                                               None, None, None, str(exc)))
                if attempt < self._max_doublings and mt < self._max_tokens_cap:
                    prev = mt
                    mt = min(mt * 2, self._max_tokens_cap)
                    log.warning(
                        "%s truncated (attempt %d, max_tokens=%d) — doubling to %d",
                        call, attempt, prev, mt,
                    )
                    continue
                raise LLMGenerationError(
                    f"{call}: generation truncated through the doubling ladder "
                    f"(last max_tokens={mt}): {exc}"
                ) from exc
            self.call_log.append(CallAudit(call, attempt, mt, "ok", time.monotonic() - t0,
                                           queue_wait, finish, reasoning, tps, None))
            if reasoning:
                log.debug("%s: reasoning_tokens=%s (attempt %d)", call, reasoning, attempt)
            return content
        raise LLMGenerationError(f"{call}: ladder exhausted")  # pragma: no cover

    async def _complete_strict_json(
        self,
        messages: list[dict[str, str]],
        *,
        call: str,
        max_tokens: int,
        thinking: ThinkingLevel,
        validator: type[BaseModel] | TypeAdapter[Any],
    ) -> BaseModel:
        """JSON-mode generation → frozen-schema validation → ONE repair retry
        (errors fed back; trim-to-last-complete-object on parse failure).
        Truncation persisting through the doubling ladder WITH thinking on
        falls back to ``reasoning_effort: "none"`` (probe §4.3: “fall back to
        reasoning_effort: none + repair retry rather than raising the cap
        further”). Never returns unvalidated output (REVIEW R2 / seam
        obligations)."""
        effective_thinking: ThinkingLevel = thinking
        try:
            content = await self._complete(
                messages, call=call, max_tokens=max_tokens, thinking=thinking,
                json_mode=True, stream=False,
            )
        except LLMGenerationError:
            if thinking == "none":
                raise
            log.warning(
                "%s: still truncating at the %d-token cap with thinking on — "
                "falling back to effort-none (probe §4.3)",
                call, self._max_tokens_cap,
            )
            effective_thinking = "none"
            content = await self._complete(
                messages, call=f"{call}:effort-none", max_tokens=max_tokens,
                thinking="none", json_mode=True, stream=False,
            )
        model, error = _validate_json(content, validator)
        if model is not None:
            return model
        log.warning("%s: first output invalid (%s) — repair retry", call, (error or "")[:160])
        # Repair once: feed the validation errors + the rejected output back.
        repair_messages = [
            *messages,
            {"role": "assistant", "content": content[:2000]},
            {"role": "user", "content": prompts.repair_instruction(error or "invalid JSON", content)},
        ]
        content2 = await self._complete(
            repair_messages, call=f"{call}:repair", max_tokens=max_tokens,
            thinking=effective_thinking, json_mode=True, stream=False,
        )
        model2, error2 = _validate_json(content2, validator)
        if model2 is not None:
            return model2
        raise LLMValidationError(
            f"{call}: output still invalid after the repair retry: {error2}"
        )

    # -- the frozen LLMClient protocol --------------------------------------------------

    async def generate_worldgen(
        self, context: WorldGenContext, *, thinking: ThinkingLevel = "default"
    ) -> WorldGenBundle:
        """Pass 0A+0B+0C as three sequential strict-JSON calls (the plan's
        three calls; 0B/0C prompts embed the validated 0A/0B output so index
        cross-references stay consistent). SRD-grounded via ``content_conn``
        or the offline corpus (``app.ai.worldgen``)."""
        if self._srd_reference is None:
            self._srd_reference = await worldgen.build_srd_reference(
                self._content_conn, corpus_root=self._corpus_root
            )
        srd = self._srd_reference
        gen0a = await self._complete_strict_json(
            prompts.worldgen_messages_0a(context, srd_reference=srd),
            call="worldgen_0A", max_tokens=WORLDGEN_MAX_TOKENS, thinking=thinking,
            validator=WorldGen0A,
        )
        gen0b = await self._complete_strict_json(
            prompts.worldgen_messages_0b(context, gen0a, srd_reference=srd),  # type: ignore[arg-type]
            call="worldgen_0B", max_tokens=WORLDGEN_MAX_TOKENS, thinking=thinking,
            validator=WorldGen0B,
        )
        gen0c = await self._complete_strict_json(
            prompts.worldgen_messages_0c(context, gen0a, gen0b),  # type: ignore[arg-type]
            call="worldgen_0C", max_tokens=WORLDGEN_MAX_TOKENS, thinking=thinking,
            validator=WorldGen0C,
        )
        return WorldGenBundle(pass_0a=gen0a, pass_0b=gen0b, pass_0c=gen0c)  # type: ignore[arg-type]

    async def generate_adjudication(
        self, context: AdjudicationContext, *, thinking: ThinkingLevel = "low"
    ) -> AdjudicationResult:
        """Pass 1: strict JSON, ``thinking_budget_tokens`` integer budget
        (low → 256), repair loop inside (seam docstring)."""
        result = await self._complete_strict_json(
            prompts.adjudication_messages(context),
            call="adjudication", max_tokens=ADJUDICATION_MAX_TOKENS, thinking=thinking,
            validator=AdjudicationResult,
        )
        return result  # type: ignore[return-value]

    async def generate_narration(
        self, context: NarrationContext, *, thinking: ThinkingLevel = "none"
    ) -> str:
        """Pass 2: pure prose, ``reasoning_effort: "none"``, streamed SSE
        collected into the full text (the protocol returns completed text;
        chunking is the hub's broadcast concern)."""
        return await self._complete(
            prompts.narration_messages(context),
            call="narration", max_tokens=NARRATION_MAX_TOKENS, thinking=thinking,
            json_mode=False, stream=True,
        )


__all__ = [
    "ADJUDICATION_MAX_TOKENS",
    "CallAudit",
    "LLMError",
    "LLMGenerationError",
    "LLMRequestError",
    "LLMTimeoutError",
    "LLMUnavailableError",
    "LLMValidationError",
    "NARRATION_MAX_TOKENS",
    "StrataLLMClient",
    "WORLDGEN_MAX_TOKENS",
    "_extract_last_json_object",
]