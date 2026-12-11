
"""Application configuration loaded from environment variables."""

import os
from functools import lru_cache
from pathlib import Path
from typing import List, Optional

from dotenv import load_dotenv
from pydantic import BaseModel, Field, SecretStr


# Load .env from the project root without overriding existing environment variables.
PROJECT_ROOT = Path(__file__).resolve().parents[3]
load_dotenv(PROJECT_ROOT / ".env")


def _parse_cors_origins(raw_origins: str, *, include_loopback_pairs: bool = False) -> List[str]:
    """Parse a comma-separated CORS origins string into a deduplicated clean list."""
    origins = [origin.strip().rstrip("/") for origin in raw_origins.split(",") if origin.strip()]
    if not include_loopback_pairs:
        return list(dict.fromkeys(origins))

    expanded: List[str] = []
    for origin in origins:
        if origin not in expanded:
            expanded.append(origin)
        if origin.startswith("http://localhost:"):
            pair = origin.replace("http://localhost:", "http://127.0.0.1:", 1)
            if pair not in expanded:
                expanded.append(pair)
        elif origin.startswith("http://127.0.0.1:"):
            pair = origin.replace("http://127.0.0.1:", "http://localhost:", 1)
            if pair not in expanded:
                expanded.append(pair)
    return expanded


DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"


def _get_optional_env(name: str) -> Optional[str]:
    """Return a trimmed environment variable value, or None if unset/blank."""
    raw_value = os.getenv(name)
    if raw_value is None:
        return None
    stripped = raw_value.strip()
    return stripped or None


def _sanitize_model_name(raw_value: Optional[str]) -> Optional[str]:
    """Trim whitespace and accidental wrapping quotes from a configured model ID."""
    if raw_value is None:
        return None
    cleaned = raw_value.strip()
    while len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
        cleaned = cleaned[1:-1].strip()
    return cleaned or None


def _get_float_env(name: str, default: float) -> float:
    """Parse a float environment variable, returning default if unset or blank."""
    raw_value = _get_optional_env(name)
    if raw_value is None:
        return default
    try:
        return float(raw_value)
    except ValueError as exc:
        raise ValueError(
            f"Environment variable '{name}' must be a valid float, "
            f"got '{raw_value}'."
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
            f"Environment variable '{name}' must be a valid integer, "
            f"got '{raw_value}'."
        ) from exc


class Settings(BaseModel):
    """Typed application settings for PlacementPilot."""

    app_name: str = Field(default="PlacementPilot")
    app_version: str = Field(default="0.1.0")
    environment: str = Field(default="development")
    cors_origins: List[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ]
    )

    # PostgreSQL database connection
    database_url: Optional[SecretStr] = Field(default=None, repr=False)

    # Groq LLM inference settings
    groq_api_key: Optional[SecretStr] = Field(default=None, repr=False)
    groq_model: str = Field(
        default=DEFAULT_GROQ_MODEL,
        min_length=1,
    )
    groq_temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    groq_max_tokens: int = Field(default=1024, ge=1, le=32768)

    # Jooble live job search API
    jooble_api_key: Optional[SecretStr] = Field(default=None, repr=False)
    jooble_api_base_url: str = Field(
        default="https://in.jooble.org/api",
        min_length=1,
    )

    # Authentication & session settings
    auth_secret_key: Optional[SecretStr] = Field(default=None, repr=False)
    jwt_access_token_expire_minutes: int = Field(default=15, ge=1, le=120)
    refresh_token_expire_days: int = Field(default=14, ge=1, le=90)
    cookie_secure: bool = Field(default=False)
    cookie_samesite: str = Field(default="lax")
    auth_rate_limit_max_attempts: int = Field(default=20, ge=3, le=500)
    auth_rate_limit_window_seconds: int = Field(default=300, ge=10, le=3600)

    # Transactional email delivery settings (Brevo / Resend / SMTP / mock fallback)
    email_provider: str = Field(default="auto")
    email_from: str = Field(default="no-reply@placementpilot.local")
    brevo_api_key: Optional[SecretStr] = Field(default=None, repr=False)
    resend_api_key: Optional[SecretStr] = Field(default=None, repr=False)
    smtp_host: Optional[str] = Field(default=None)
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: Optional[str] = Field(default=None)
    smtp_password: Optional[SecretStr] = Field(default=None, repr=False)
    smtp_use_tls: bool = Field(default=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings loaded from environment variables."""

    raw_groq_api_key = _get_optional_env("GROQ_API_KEY")
    raw_jooble_api_key = _get_optional_env("JOOBLE_API_KEY")
    raw_database_url = _get_optional_env("DATABASE_URL")
    raw_auth_secret_key = _get_optional_env("AUTH_SECRET_KEY")
    raw_brevo_api_key = _get_optional_env("BREVO_API_KEY")
    raw_resend_api_key = _get_optional_env("RESEND_API_KEY")
    raw_smtp_password = _get_optional_env("SMTP_PASSWORD")
    raw_smtp_tls = _get_optional_env("SMTP_USE_TLS")
    smtp_use_tls = (raw_smtp_tls.lower() not in ("0", "false", "no")) if raw_smtp_tls is not None else True

    environment = os.getenv("ENVIRONMENT", "development")
    env_is_prod = environment.strip().lower() == "production"
    raw_cookie_secure = _get_optional_env("COOKIE_SECURE")
    cookie_secure = (
        raw_cookie_secure.lower() in ("1", "true", "yes")
        if raw_cookie_secure is not None
        else env_is_prod
    )
    cookie_samesite = (_get_optional_env("COOKIE_SAMESITE") or "lax").lower()
    if cookie_samesite not in ("lax", "strict", "none"):
        cookie_samesite = "lax"

    return Settings(
        app_name=os.getenv("APP_NAME", "PlacementPilot"),
        app_version=os.getenv("APP_VERSION", "0.1.0"),
        environment=environment,
        cors_origins=_parse_cors_origins(
            os.getenv(
                "CORS_ORIGINS",
                "http://localhost:5173,http://127.0.0.1:5173",
            ),
            include_loopback_pairs=(environment.strip().lower() == "development"),
        ),
        database_url=(
            SecretStr(raw_database_url)
            if raw_database_url is not None
            else None
        ),
        groq_api_key=(
            SecretStr(raw_groq_api_key)
            if raw_groq_api_key is not None
            else None
        ),
        jooble_api_key=(
            SecretStr(raw_jooble_api_key)
            if raw_jooble_api_key is not None
            else None
        ),
        jooble_api_base_url=(
            _get_optional_env("JOOBLE_API_BASE_URL")
            or "https://in.jooble.org/api"
        ).rstrip("/"),
        groq_model=_sanitize_model_name(_get_optional_env("GROQ_MODEL"))
        or DEFAULT_GROQ_MODEL,
        groq_temperature=_get_float_env("GROQ_TEMPERATURE", 0.2),
        groq_max_tokens=_get_int_env("GROQ_MAX_TOKENS", 1024),
        auth_secret_key=(
            SecretStr(raw_auth_secret_key)
            if raw_auth_secret_key is not None
            else None
        ),
        jwt_access_token_expire_minutes=_get_int_env("JWT_ACCESS_TOKEN_EXPIRE_MINUTES", 15),
        refresh_token_expire_days=_get_int_env("REFRESH_TOKEN_EXPIRE_DAYS", 14),
        cookie_secure=cookie_secure,
        cookie_samesite=cookie_samesite,
        auth_rate_limit_max_attempts=_get_int_env("AUTH_RATE_LIMIT_MAX_ATTEMPTS", 20),
        auth_rate_limit_window_seconds=_get_int_env("AUTH_RATE_LIMIT_WINDOW_SECONDS", 300),
        email_provider=(_get_optional_env("EMAIL_PROVIDER") or "auto").lower(),
        email_from=_get_optional_env("EMAIL_FROM") or "no-reply@placementpilot.local",
        brevo_api_key=(
            SecretStr(raw_brevo_api_key) if raw_brevo_api_key is not None else None
        ),
        resend_api_key=(
            SecretStr(raw_resend_api_key) if raw_resend_api_key is not None else None
        ),
        smtp_host=_get_optional_env("SMTP_HOST"),
        smtp_port=_get_int_env("SMTP_PORT", 587),
        smtp_username=_get_optional_env("SMTP_USERNAME"),
        smtp_password=(
            SecretStr(raw_smtp_password) if raw_smtp_password is not None else None
        ),
        smtp_use_tls=smtp_use_tls,
    )
