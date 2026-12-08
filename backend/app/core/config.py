"""Application configuration loaded from environment variables."""

import os
from functools import lru_cache
from typing import List

from pydantic import BaseModel, Field


def _parse_cors_origins(raw_origins: str) -> List[str]:
    """Parse a comma-separated CORS origins string into a clean list."""
    return [origin.strip() for origin in raw_origins.split(",") if origin.strip()]


class Settings(BaseModel):
    """Typed application settings for PlacementPilot."""

    app_name: str = Field(default="PlacementPilot")
    app_version: str = Field(default="0.1.0")
    environment: str = Field(default="development")
    cors_origins: List[str] = Field(default_factory=lambda: ["http://localhost:5173"])


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings loaded from environment variables."""
    return Settings(
        app_name=os.getenv("APP_NAME", "PlacementPilot"),
        app_version=os.getenv("APP_VERSION", "0.1.0"),
        environment=os.getenv("ENVIRONMENT", "development"),
        cors_origins=_parse_cors_origins(
            os.getenv("CORS_ORIGINS", "http://localhost:5173")
        ),
    )
