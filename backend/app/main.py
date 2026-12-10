"""FastAPI application entrypoint.

v1 scaffold (V0.1): minimal app with a health endpoint only. The WS hub
router, static mount and lifespan hooks land with later waves (M4/V5,
M8-lite/V8) per docs/local_ai_dnd_architecture_plan.md §3.
"""

from fastapi import FastAPI

app = FastAPI(title="AI D&D DM", version="0.1.0")


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness probe (used by scripts/ and the V9 orchestrator proof)."""
    return {"status": "ok"}
