"""Pydantic Settings loader — reads `.env` at the repo root (plan §2).

v1 subset only; voice/TTS/STT and memory-RAG vars are phase-2 and are
ignored on load (`extra="ignore"`).
"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# .env lives at the repo root: backend/app/config.py -> parents[2]
REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Server & network
    HOST: str = "0.0.0.0"
    PORT: int = 8000

    # Databases (runtime storage under data/, git-ignored)
    DB_PATH: str = "./data/campaigns.db"
    CONTENT_DB_PATH: str = "./data/content.db"

    # Local LLM (OpenAI-compatible endpoint — strata)
    LLM_BASE_URL: str = "http://127.0.0.1:9999/v1"
    LLM_MODEL: str = "qwen4-35b-a3b-ud-q4_k_xl"
    LLM_TIMEOUT_SECONDS: int = 120

    # Grid defaults (plan §2, "Grid & Memory Budgets")
    DEFAULT_GRID_WIDTH: int = 10
    DEFAULT_GRID_HEIGHT: int = 10
    DEFAULT_VISION_RADIUS: int = 2


settings = Settings()
