# Strata Capability Probe Report (V0.4)

Task: V0.4 (REVIEW.md §4bis wave P0; probes authorized by REVIEW §2c Q7).
Date: 2026-12-11. Target: `http://localhost:9999`, model `qwen4-35b-a3b-ud-q4_k_xl`,
active profile `dnd-dev-256k` (ctx 262144, parallel 1 — single slot shared with the
probe-driving agent loop and a parallel build task; one retry on 503 per policy).
Probe budget: ≤ ~10 chat-completion requests, max_tokens ≤ 200 each (doubling-retry
ladder exempted per task spec). Only this file was written; no git commands run.

Method note: every probe below records the exact request JSON and a truncated response
snippet. `/status` was polled during chat probes (free GET) to observe server-side state
(`thinking_budget`, `phase`, `reasoning_recoveries`) while each request was in flight.

## 1. Operational endpoints (GET, no chat budget)

### 1.1 GET /health

```json
{"status": "ok", "max_context": 262144, "model": "qwen4-35b-a3b-ud-q4_k_xl",
 "family": "qwen4", "images": true, "api_key": false, "image_generation": false,
 "loaded": true, "service": "strata"}
```

Fields: `status`, `max_context`, `model`, `family`, `images`, `api_key`,
`image_generation`, `loaded`, `service`.

### 1.2 GET /slots

```json
[{"id": 0, "n_ctx": 262144, "is_processing": true, "n_prompt_tokens": 30339}]
```

Array of slot objects: `id`, `n_ctx`, `is_processing`, `n_prompt_tokens`.
Snapshot taken while the probe-driving agent's own turn was in flight (30,339 prompt
tokens = the agent context), i.e. single slot, concurrency 1 confirmed at runtime.

### 1.3 GET /status

```json
{"busy": true, "queued": 0, "phase": "reading the prompt", "prompt_tokens": 30339,
 "generated": 0, "max_tokens": 131072, "reasoning_recoveries": 0,
 "thinking_budget": 65536, "tool": null, "tail": "", "elapsed_s": 0.1}
```

Fields: `busy`, `queued`, `phase`, `prompt_tokens`, `generated`, `max_tokens`,
`reasoning_recoveries`, `thinking_budget`, `tool`, `tail`, `elapsed_s`.
Notable for the client: `thinking_budget` tracks the in-flight request's thinking
budget (65536 observed for the agent's own high-level request) and
`reasoning_recoveries` is a server-side counter — both usable for observability in
llm_client.py.

## 2. Chat-completion probes

Probe ledger (chat requests sent, in order):

| # | Probe | Key request fields | Outcome |
|---|-------|--------------------|---------|
| C1 | thinking_budget_tokens="none" | string level value | **400 rejected** |
| C2 | thinking_budget_tokens="high", stream | string level value | **400 rejected** |
| C3 | thinking_budget_tokens=0 | integer zero, non-stream | 200 — thinking still occurred (reasoning_tokens=20) |
| C4 | thinking_budget_tokens=65536, stream | integer budget, SSE | 200 — full SSE shape captured |
| C5 | reasoning_effort="none" | OpenAI effort field | 200 — **thinking disabled** (reasoning_tokens=0) |
| C6 | response_format=json_object, prose prompt, budget=0, mt=96 | JSON mode | **502 structured_output_failed** |
| C7 | adjudication prompt, json_object, budget=128, mt=200 | JSON + thinking | **502** (first run's stdout lost to terminal truncation; identical rerun also 502) |
| C7b | adjudication prompt, json_object, effort=none, mt=200 | JSON, no thinking | 200 — valid `required_checks` JSON, parses |
| C8 | prose-leaning prompt, json_object, effort=none, mt=200 | JSON strictness | 200 — valid JSON, parses; `timings` captured |
| L16 | ladder step: mt=16, default thinking, plain chat | quirk check | empty content + finish=length |
| L32 | ladder step: mt=32 | recovery check | '42', finish=stop — recovered |

Accounting: 12 requests sent — 2×400 fast rejects (no generation: C1, C2),
3×502 structured_output_failed (generated, then rejected: C6, C7, C7-rerun),
7×HTTP 200 (C3, C4, C5, C7b, C8, L16, L32); ladder steps are exempt from the
≤200 max_tokens rule per task
spec. No 503 was encountered — the single-slot server **queued** requests instead
(`queued: 1`, waits of 10–40 s behind a parallel task's agent generation). All
wall-clock times below are queue-contaminated; per-request truth comes from response
`usage`/`timings`. Method caveat: `/status` polling reflects whatever the slot is
processing, so under contention it cannot attribute state to a specific probe; it is
reported as server-side context only.

### 2.1 Knob discovery — `thinking_budget_tokens` is integer-only (C1, C2)

C1 request:

```json
{"model": "qwen4-35b-a3b-ud-q4_k_xl", "messages": [{"role": "user", "content": "What is 17+25? Reply with only the number."}], "max_tokens": 128, "stream": false, "thinking_budget_tokens": "none"}
```

C1 response — HTTP 400:

```json
{"error": {"type": "invalid_request_error", "message": "reasoning_budget_tokens='none': expected a whole number of tokens (0: no budget)"}}
```

C2 (same, `"thinking_budget_tokens": "high"`, `stream: true`, `max_tokens: 200`):
identical 400 echoing `reasoning_budget_tokens='high'`.

Facts:
- The extra body field `thinking_budget_tokens` **is recognized** (error cites it;
  internal name `reasoning_budget_tokens`) — not ignored, not an unknown-field error.
- Values **must be whole numbers of tokens**; pi's `thinkingLevelMap` strings
  ("none"/"low"/"high") are rejected with 400.
- The error documents `0: no budget` — but see C3: zero does **not** disable thinking.

### 2.2 C3 — `thinking_budget_tokens: 0`, non-stream baseline

Request: C1's body with `"thinking_budget_tokens": 0`.
Response 200 (latency_s=13.79 wall, queue-contaminated):

```
finish_reason=stop
usage={"prompt_tokens": 37, "completion_tokens": 23, "total_tokens": 60,
       "prompt_tokens_details": {"cached_tokens": 0},
       "completion_tokens_details": {"reasoning_tokens": 20}}
top-level keys: ['choices','created','id','model','object','timings','usage']
message keys:   ['content','reasoning_content','role']
content: '42'
reasoning_content: len=49 'Thinking: 17+25 = 42. Reply with only the number.'
```

Facts:
- Integer `0` accepted, but **thinking still ran** (reasoning_tokens=20,
  `reasoning_content` present). "0: no budget" means *no cap*, not *no thinking*.
- Non-stream responses include `message.reasoning_content` whenever thinking
  occurred, plus a non-OpenAI `timings` object (contents in C8).
- `usage.completion_tokens_details.reasoning_tokens` is authoritative per-request
  thinking-cost accounting.

### 2.3 C4 — streaming SSE shape (`thinking_budget_tokens: 65536`, `stream: true`, mt=200)

Request:

```json
{"model": "qwen4-35b-a3b-ud-q4_k_xl", "messages": [{"role": "user", "content": "What is 17+25? Reply with only the number."}], "max_tokens": 200, "stream": true, "thinking_budget_tokens": 65536}
```

Wire behavior (78 SSE lines; headers ttfb 0.00 s; total_s=41.11 — ~40 s of it queued
behind the parallel task):
- Response **headers arrive immediately even while the request is queued** — TTFB is
  not a generation-start signal.
- While waiting: SSE comment lines `: keep-alive` roughly every 10 s
  (`[10.00s] : keep-alive`, `[20.00s]`, `[30.00s]`), each followed by a blank line.
- Parsed delta stream: first chunk carries `delta.role`; then **28 chunks with
  `delta.reasoning_content`** (64 chars total); then **3 chunks with `delta.content`**
  ("4","2",… — 2 chars); finish_reason appears only in the final chunk.
- Final chunk (verbatim, truncated at 240 chars by the probe printer):

```
data: {"id": "chatcmpl-9328780f984c4519ae5552ee", "object": "chat.completion.chunk", "created": 1796941483, "model": "qwen4-35b-a3b-ud-q4_k_xl", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": {"prompt_to…
data: [DONE]
```

- **Usage is delivered in the final chunk alongside `finish_reason` without any
  `stream_options` request** (observed: prompt_tokens=37, completion_tokens=32,
  reasoning_tokens=29). Stream terminator: `data: [DONE]`.
- Delta keys observed across the stream: `role`, `reasoning_content`, `content`.

### 2.4 C5 — `reasoning_effort: "none"` disables thinking

Request:

```json
{"model": "qwen4-35b-a3b-ud-q4_k_xl", "messages": [{"role": "user", "content": "What is 17+25? Reply with only the number."}], "max_tokens": 128, "stream": false, "reasoning_effort": "none"}
```

Response 200 (latency_s=12.22 wall):

```
finish_reason=stop
usage={..., "completion_tokens": 3, ..., "completion_tokens_details": {"reasoning_tokens": 0}}
message keys: ['content','role']        <- reasoning_content key absent entirely
content: '42'
```

Facts: `reasoning_effort: "none"` is accepted and **suppresses thinking**
(reasoning_tokens=0; `reasoning_content` omitted from the message). Other effort
levels (low/high) were not probed (budget). Working control surface:
**integer `thinking_budget_tokens` for budgeting; `reasoning_effort` for on/off**.

### 2.5 C6 / C7 — JSON-mode failure mode: 502 on truncation, never partial JSON

C6 request (prose-leaning prompt, JSON mode, `thinking_budget_tokens: 0`, mt=96):

```json
{"model": "qwen4-35b-a3b-ud-q4_k_xl", "messages": [{"role": "user", "content": "Describe a haunted forest in two sentences. Then say whether you personally found it scary."}], "max_tokens": 96, "stream": false, "response_format": {"type": "json_object"}, "thinking_budget_tokens": 0}
```

Response — HTTP 502:

```json
{"error": {"type": "structured_output_failed", "code": "structured_output_failed", "message": "structured output was incomplete (finish_reason=length); increase the output budget"}}
```

C7 / C7-rerun (adjudication prompt — system "rules adjudicator, strict JSON only" +
user spatial digest asking for `{"required_checks": [{check_id, character_id, ability,
skill, dc, reason}]}` — with `response_format: {"type": "json_object"}`,
`thinking_budget_tokens: 128`, `max_tokens: 200`): **identical 502 on both runs**.

Facts:
- `response_format: {"type": "json_object"}` is accepted as a field (no 400).
- When a valid JSON document cannot complete within max_tokens — **thinking tokens
count against the same cap** — strata returns **502 `structured_output_failed`; it
never emits partial/malformed JSON as content**. The error text itself prescribes
increasing the output budget.
- Headroom sensitivity demonstrated twice: budget=0 (uncapped thinking) + mt=96 →
  502; budget=128 + mt=200 → 502. The same prompts succeeded with more headroom
  (C7b, C8 below).

### 2.6 C7b — adjudication-style prompt, JSON mode, thinking off: strict valid JSON

Request: C7's messages with `reasoning_effort: "none"` (no `thinking_budget_tokens`),
`max_tokens: 200`, `stream: false`.
Response 200 (latency_s=12.60 wall):

```
finish_reason=stop
usage={"prompt_tokens": 218, "completion_tokens": 61, "total_tokens": 279,
       "prompt_tokens_details": {"cached_tokens": 0},
       "completion_tokens_details": {"reasoning_tokens": 0}}
message keys: ['content','role']        (no reasoning_content)
content: '{"required_checks":[{"check_id":"chk_001","character_id":"char_kael","ability":"dexterity","skill":"sleight_of_hand","dc":13,"reason":"Kael attempts to disarm the needle trap on the iron chest in the…'
json.loads(content): True
```

Facts:
- JSON-mode output **parses cleanly** and follows the requested `required_checks`
  shape (check_id/character_id/ability/skill/dc/reason all present).
- Model normalization choices to expect downstream: `ability` lowercased
  ("dexterity"), `skill` snake_cased ("sleight_of_hand") → Pydantic-side
  normalization needed (consistent with REVIEW R2's validate-and-repair stance).
- reasoning_tokens=0 confirms effort="none" also applies inside JSON mode.

### 2.7 C8 — prose-leaning prompt under JSON mode with adequate budget: parses; `timings` + speculative-decoding stats

Request: C6's messages with `reasoning_effort: "none"`, `max_tokens: 200`.
Response 200 (latency_s=23.49 wall):

```
finish_reason=stop
usage={"prompt_tokens": 111, "completion_tokens": 83, "total_tokens": 194,
       "prompt_tokens_details": {"cached_tokens": 0},
       "completion_tokens_details": {"reasoning_tokens": 0}}
timings={"cache_n": 0, "prompt_n": 111, "prompt_ms": 347.0, "prompt_per_token_ms": 3.126,
         "prompt_per_second": 319.9, "predicted_n": 83, "predicted_ms": 1175.3,
         "predicted_per_token_ms": 14.16, "predicted_per_second": 70.6,
         "draft_n": 68, "draft_n_accepted": 30}
content: '{"description":"The trees twisted together like skeletal fingers, their bark peeled in long strips that hung and swayed without wind, while a thin mist coiled between roots that seemed to pulse with some slow, buried heartbeat. Every sound——a snapped twig, a distant whisper, the rustle of nothing at all——came from a direction you hadn't just looked.","personally_scary":false}'
json.loads(content): True; top-level keys: ['description','personally_scary']
```

Facts:
- Under prose pressure with **no schema specified**, JSON mode still returned a
  complete parseable JSON object (the model invented a fitting schema).
  Successful JSON-mode completions parsed **2/2** (C7b adjudication shape, C8 prose).
- `timings` (llama.cpp-style) exposes true per-request performance: generation
  70.6 tok/s (`predicted_per_second`), cold 111-token prefill at 319.9 tok/s
  (`cache_n=0`).
- **Speculative decoding is active**: `draft_n=68`, `draft_n_accepted=30` (~44%
  acceptance) — part of why decode exceeds the bare-model rate.
- Wall 23.49 s vs `predicted_ms` 1.175 s → **~22 s of the wall time was queue
  wait**. Wall-clock latency is unusable as a perf metric on the shared slot;
  read `timings`.
- `prompt_tokens_details.cached_tokens=0` in every probe (all short/cold prompts);
  long-context prefix caching (HANDOFF reports ~99% reuse) was not probed.

### 2.8 Ladder — max_tokens with thinking: quirk confirmed, recovery at first doubling (task 2d)

Plain chat (no `response_format`, **no thinking field → default thinking on**),
prompt "What is 17+25? Reply with only the number.", non-stream:

| max_tokens | finish_reason | completion_tokens | reasoning_tokens | content | latency_s (wall, queue-contaminated) |
|-----------:|---------------|------------------:|-----------------:|---------|-------------------------------------:|
| 16 | length | 16 | 16 | `''` (empty) | 13.86 |
| 32 | stop | 26 | 23 | `'42'` | 24.44 |

- **Quirk confirmed**: mt=16 → all 16 tokens consumed by thinking → empty content +
  `finish_reason=length` (HTTP 200). The server did **not** auto-recover:
  `/status.reasoning_recoveries` stayed 0 in every sample, including during this
  request — client-side doubling is required.
- **Recovered at mt=32** (first doubling): 23 reasoning + 3 content tokens.
- Default-thinking volume on this trivial prompt was 16–29 tokens across probes
  (C3: 20 @budget 0, C4: 29 @budget 65536, L16: 16, L32: 23) — the budget field acts
  as a cap, not a floor; real adjudication/narration prompts will think more (the
  502s at mt=96/200 show headroom sensitivity).
- Throughput: wall-clock ladder math is meaningless under contention (L32: 26 tok in
  24.4 s ≈ 1.1 tok/s wall). True rates: `timings.predicted_per_second` = 70.6 tok/s
  (C8, speculative); `/status.generated` counter deltas during the parallel task's
  generations gave ~83–98 tok/s (27→526 over 6.0 s; 11→3076 over 31.3 s) —
  consistent with HANDOFF's ~84 tok/s benchmark.

## 3. Observed-facts summary

### 3.1 Thinking-control knob matrix

| Field / value | Accepted | Observed effect |
|---|---|---|
| `thinking_budget_tokens: "none"` / `"high"` (strings) | **No — HTTP 400** | `invalid_request_error: expected a whole number of tokens (0: no budget)` |
| `thinking_budget_tokens: 0` | Yes | Thinking **not** disabled (reasoning_tokens=20); 0 = no cap |
| `thinking_budget_tokens: 128` | Yes | Thinking occurs and consumes max_tokens; with mt=200 + JSON mode → 502 |
| `thinking_budget_tokens: 65536` | Yes | Thinking occurs (reasoning_tokens=29 trivial prompt); `/status.thinking_budget` shows 65536-scale budgets for such requests |
| `reasoning_effort: "none"` | Yes | **Thinking disabled** (reasoning_tokens=0; `reasoning_content` key omitted) — in plain and JSON mode |
| `chat_template_kwargs` | untested | Out of budget; first-class fields proven sufficient |

### 3.2 Response shapes

- Non-stream top level: `choices, created, id, model, object, timings, usage`.
  `timings` is llama.cpp-style: `cache_n, prompt_n, prompt_ms, prompt_per_second,
  predicted_n, predicted_ms, predicted_per_second, draft_n, draft_n_accepted`
  (speculative decoding stats).
- `message`: `role, content` + `reasoning_content` **only when thinking occurred**.
- `usage.completion_tokens_details.reasoning_tokens`: authoritative thinking cost
  (present in both stream and non-stream).
- Stream: `data: {"object": "chat.completion.chunk", …}` with
  `delta.role` → `delta.reasoning_content`* → `delta.content`*; final chunk
  `delta: {}` + `finish_reason` + **`usage` included by default (no
  `stream_options` needed)**; terminator `data: [DONE]`; `: keep-alive` comment
  lines (~10 s cadence) while queued/waiting; blank line between events.

### 3.3 Error taxonomy (observed)

- **400 `invalid_request_error`** — invalid field value (string thinking budget).
  Fail-fast; never retry.
- **502 `structured_output_failed`** — JSON mode truncated at max_tokens
  ("increase the output budget"). Retry with doubled max_tokens; content is never
  partial JSON.
- **HTTP 200 + empty content + `finish_reason=length`** — plain-mode thinking ate
  the cap. Doubling retry recovers (observed 16→32). No server-side auto-recovery
  (`reasoning_recoveries` stayed 0).
- **503** — not observed; the server queued instead (`/status.queued: 1`, waits
  10–40 s). Keep the one-retry-on-503 policy anyway.

### 3.4 JSON mode verdict

Accepted and grammar-enforced all-or-nothing: 2/2 completed JSON-mode outputs parsed
(`json.loads` → True), including under a prose-leaning prompt with no schema given;
truncation surfaces as 502, never as malformed JSON. Residual risk moves from syntax
to schema/semantics (model casing/formatting choices) → Pydantic validation +
1-retry repair (REVIEW R2) is the right fallback shape.

### 3.5 Contention & latency (single shared slot)

- Every probe queued behind the parallel task's agent generation: waits of 10–40 s;
  wall-clock latency is queue-dominated (C8: 23.5 s wall vs 1.2 s generation).
- Stream TTFB (headers) = 0.00 s even while queued → headers ≠ generation start;
  keep-alive comments follow until data begins.
- `/status` cannot be attributed to a specific request under contention (it showed
  the parallel task's phases, incl. "writing a tool call: write", and budgets 65536
  and 100 from other clients); per-request truth = response `usage`/`timings`.
- Decode ≈ 70–98 tok/s (timings 70.6 with draft acceptance 30/68; `/status`
  deltas 83–98). Server-side `max_tokens` ceiling observed at 131072 in `/status`;
  any 4096 ladder cap is client policy.

## 4. Recommendations for V5/V7 llm_client.py

1. **Thinking knobs — what actually works:**
   - Narrator / Pass-2 (streaming, plan says thinking=none): send
     **`reasoning_effort: "none"`** — proven to zero out reasoning_tokens and omit
     `reasoning_content` from the stream. Do **not** use
     `thinking_budget_tokens: 0` to mean "off" — it means *no cap*.
   - Adjudicator / Pass-1 and worldgen / Pass-0 (plan says thinking=low/high):
     send **`thinking_budget_tokens: <integer>`** — never pi-style level strings
     (400). Level→integer is a client-side table (start: low→128–256, high→4096–8192;
     see 3; treat as advisory cap — hard enforcement was inferred, not isolated).
   - Per-call-type defaults per the plan's .env: narrator `reasoning_effort: "none"`
     + `stream: true`; adjudicator small integer budget **or** effort-none + repair
     loop (both evidence-backed, see 2); worldgen large integer budget or omit the
     field (default thinking) — offline phase, latency irrelevant.
2. **JSON mode: use it; repair schema, not syntax.**
   `response_format: {"type": "json_object"}` never yields partial JSON; truncation
   is a loud 502. Pipeline: JSON-mode request → Pydantic validate → on validation
   failure, 1 repair retry feeding errors back (R2); on 502, double max_tokens and
   retry (server's own error text prescribes this). No prose-extraction/regex-repair
   loop is needed for parse failures. Normalize model formatting choices client-side
   (observed: lowercase ability, snake_case skill).
3. **max_tokens schedule + doubling.** Thinking tokens count against max_tokens
   (total cap) — size as `max_tokens ≥ thinking_budget + expected_output` with
   headroom. On empty content + `finish_reason=length` **or** 502
   `structured_output_failed`: double and retry, ≤3 tries, cap 4096 (validates
   `demos/demo_game.py::ask()`; trivial-prompt recovery observed at the first
   doubling, 16→32). Suggested initial values: adjudicator 512 (C7b needed only 61
   completion tokens thinking-off), narrator 1200 (demo GM value), worldgen 2048–4096.
   If the cap is still hit with thinking on, fall back to `reasoning_effort: "none"`
   + repair retry rather than raising the cap further.
4. **Streaming is production-usable for the narrator.** With effort=none the stream
   carries only `delta.content` (no reasoning noise to filter); the final chunk
   delivers `finish_reason` + `usage` without `stream_options`; handle `: keep-alive`
   comment lines as non-data; set a generous read timeout (≥60 s — queue waits hit
   ~40 s on the shared slot); do not treat headers/TTFB as generation start.
5. **503/retry & contention.** No 503s observed (server queues: `/status.queued`),
   but keep the one-retry policy. Optionally poll `GET /status` (`busy`, `queued`,
   `phase`, `generated`) before dispatch and while waiting to surface a "GM is
   thinking…" state to players and to decide queue-vs-fail-fast. Never use
   wall-clock latency as a perf signal; read `timings.predicted_per_second`.
6. **Observability hooks.** Log `usage.completion_tokens_details.reasoning_tokens`
   per call type (thinking-cost accounting per Pass), `timings` (true throughput +
   speculative draft acceptance), `/status.phase`/`generated` (liveness), and
   `/health` (`loaded`, `model`, `max_context`) as the startup readiness gate
   (launch-order risk R7).
7. **Untested / follow-ups (do not assume):** `reasoning_effort` levels other than
   "none" (their budget mapping); hard enforcement semantics of positive
   `thinking_budget_tokens` (C7 is consistent with a 128-cap, not isolated);
   long-context prefix caching (`cached_tokens=0` in all probes — short cold
   prompts only); a clean none-vs-high latency delta (unmeasurable under contention;
   benchmark via `timings` in V5); `chat_template_kwargs` acceptance; whether pi's
   own channel (which yields `thinking_budget: 65536` in `/status` without 400s)
   sends integers or `reasoning_effort` — inspect pi's wire body at V5 before
   copying its models.json level map verbatim.