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

STATUS: probes in progress — sections filled in as probes complete.

## 3. Observed-facts summary

PENDING.

## 4. Recommendations for V5/V7 llm_client.py

PENDING.