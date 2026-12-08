"""Application configuration loaded from environment variables."""

import os
from functools import lru_cache
from typing import List, Optional

from pydantic import BaseModel, Field, SecretStr


def _parse_cors_origins(raw_origins: str) -> List[str]:
    """Parse a comma-separated CORS origins string into a clean list."""
    return [origin.strip() for origin in raw_origins.split(",") if origin.strip()]


def _get_optional_env(name: str) -> Optional[str]:
    """Return a trimmed environment variable value, or None if unset/blank."""
    raw_value = os.getenv(name)
    if raw_value is None:
        return None
    stripped = raw_value.strip()
    return stripped or None


def _get_float_env(name: str, default: float) -> float:
    """Parse a float environment variable, returning default if unset or blank."""
    raw_value = _get_optional_env(name)
    if raw_value is None:
        return default
    try:
        return float(raw_value)
    except ValueError as exc:
        raise ValueError(
            f"Environment variable '{name}' must be a valid float, got '{raw_value}'."
        ) from exc


def _get_int_env(name: str, default: int) -> int:
    """Parse an integer environment variable, returning default if unset or blank."""
    raw_value = _get_optional_env(name)
    if raw_value is None:
        return default
    try:
        return int(raw_value)
    except ValueError as exc:
        raise ValueError(
            f"Environment variable '{name}' must be a valid integer, got '{raw_value}'."
        ) from exc


class Settings(BaseModel):
    """Typed application settings for PlacementPilot."""

    app_name: str = Field(default="PlacementPilot")
    app_version: str = Field(default="0.1.0")
    environment: str = Field(default="development")
    cors_origins: List[str] = Field(default_factory=lambda: ["http://localhost:5173"])

    # Groq LLM inference settings (secrets loaded strictly from environment)
    groq_api_key: Optional[SecretStr] = Field(default=None, repr=False)
    groq_model: str = Field(default="llama-3.3-70b-versatile", min_length=1)
    groq_temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    groq_max_tokens: int = Field(default=1024, ge=1, le=32768)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings loaded from environment variables."""
    raw_groq_api_key = _get_optional_env("GROQ_API_KEY")
    return Settings(
        app_name=os.getenv("APP_NAME", "PlacementPilot"),
        app_version=os.getenv("APP_VERSION", "0.1.0"),
        environment=os.getenv("ENVIRONMENT", "development"),
        cors_origins=_parse_cors_origins(
            os.getenv("CORS_ORIGINS", "http://localhost:5173")
        ),
        groq_api_key=SecretStr(raw_groq_api_key) if raw_groq_api_key is not None else None,
        groq_model=_get_optional_env("GROQ_MODEL") or "llama-3.3-70b-versatile",
        groq_temperature=_get_float_env("GROQ_TEMPERATURE", 0.2),
        groq_max_tokens=_get_int_env("GROQ_MAX_TOKENS", 1024),
    )
