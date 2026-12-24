"""Central settings.

Values come from real environment variables first (Render), then from
backend/.env (local dev). Nothing secret is ever committed.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values

_env_file = Path(__file__).resolve().parents[1] / ".env"
# real env vars override .env so production config always wins
_env = {**dotenv_values(_env_file), **{k: v for k, v in os.environ.items() if v}}


def _get(key: str, default: str | None = None) -> str | None:
    val = _env.get(key)
    return val if val not in (None, "") else default


def _database_url() -> str:
    url = _get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is missing (set it in backend/.env)")
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+psycopg://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


class Settings:
    DATABASE_URL: str = _database_url()
    JWT_SECRET: str = _get("JWT_SECRET", "dev-only-secret")  
    GEMINI_API_KEY: str = _get("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = _get("GEMINI_MODEL", "gemini-3.8-flash")
    GEMINI_MODEL_FALLBACKS: str = _get("GEMINI_MODEL_FALLBACKS", "")
    ALLOWED_ORIGINS: list[str] = [
        o.strip() for o in _get("ALLOWED_ORIGINS", "http://localhost:5173").split(",") if o.strip()
    ]

    # business rules
    CONFIRMATION_TTL_MIN: int = 10      # preview_order -> place_order window
    HIGH_VALUE_RUPEES: int = 2000       # carts above this need a second explicit "yes"


settings = Settings()
