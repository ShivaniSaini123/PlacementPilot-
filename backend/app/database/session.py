"""PostgreSQL engine and SQLAlchemy session management."""

from collections.abc import Generator
from functools import lru_cache
from typing import Any, Dict

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings


def normalize_database_url(raw_url: str) -> str:
    """Normalize plain postgres:// or postgresql:// URLs to psycopg v3 (postgresql+psycopg://).

    Preserves credentials, host, port, database name, and all query/SSL parameters
    verbatim. Leaves explicit drivers (e.g. postgresql+psycopg://) and SQLite URLs untouched.
    """
    cleaned = (raw_url or "").strip()
    if cleaned.startswith("postgres://"):
        return "postgresql+psycopg://" + cleaned[len("postgres://") :]
    if cleaned.startswith("postgresql://"):
        return "postgresql+psycopg://" + cleaned[len("postgresql://") :]
    return cleaned


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Lazily construct and cache the SQLAlchemy database engine."""
    settings = get_settings()
    if settings.database_url is None:
        raise RuntimeError(
            "DATABASE_URL is not configured. Set DATABASE_URL in your environment "
            "or project-root .env file."
        )
    normalized_url = normalize_database_url(settings.database_url.get_secret_value())
    engine_kwargs: Dict[str, Any] = {
        "pool_pre_ping": True,
    }
    if not normalized_url.startswith("sqlite"):
        engine_kwargs.update(
            {
                "pool_size": 5,
                "max_overflow": 5,
                "pool_recycle": 300,
            }
        )
    return create_engine(normalized_url, **engine_kwargs)


@lru_cache(maxsize=1)
def get_session_factory() -> sessionmaker:
    """Lazily construct and cache the SQLAlchemy sessionmaker."""
    return sessionmaker(
        bind=get_engine(),
        class_=Session,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )


def get_db() -> Generator[Session, None, None]:
    """Provide a database session and always close it after the request."""
    session_factory = get_session_factory()
    db = session_factory()
    try:
        yield db
    finally:
        db.close()
