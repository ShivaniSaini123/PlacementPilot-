"""Tests for pre-deployment database URL compatibility, pooling, and Vercel routing config."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from pydantic import SecretStr

from app.database import session as db_session
from app.database.session import normalize_database_url


def test_normalize_database_url_preserves_ssl_and_query_params() -> None:
    """postgres:// and postgresql:// URLs normalize to postgresql+psycopg:// verbatim."""
    assert (
        normalize_database_url(
            "postgres://user:p%40ss@ep-demo.neon.tech:5432/placementpilot?sslmode=require&channel_binding=require"
        )
        == "postgresql+psycopg://user:p%40ss@ep-demo.neon.tech:5432/placementpilot?sslmode=require&channel_binding=require"
    )
    assert (
        normalize_database_url(
            "postgresql://user:pass@db.host.internal:5432/appdb?sslmode=verify-full"
        )
        == "postgresql+psycopg://user:pass@db.host.internal:5432/appdb?sslmode=verify-full"
    )
    already_psycopg = "postgresql+psycopg://user:pass@localhost:5432/placementpilot?sslmode=prefer"
    assert normalize_database_url(already_psycopg) == already_psycopg
    assert normalize_database_url("sqlite:///:memory:") == "sqlite:///:memory:"


def test_get_engine_postgres_normalization_and_pool_options() -> None:
    """PostgreSQL engine normalizes scheme and applies conservative pool_pre_ping/pool_recycle settings."""
    fake_settings = SimpleNamespace(
        database_url=SecretStr("postgres://u:p@host:5432/db?sslmode=require")
    )
    fake_engine = MagicMock()
    db_session.get_engine.cache_clear()
    try:
        with patch.object(db_session, "get_settings", return_value=fake_settings), patch.object(
            db_session, "create_engine", return_value=fake_engine
        ) as mock_create:
            eng = db_session.get_engine()
            assert eng is fake_engine
            mock_create.assert_called_once_with(
                "postgresql+psycopg://u:p@host:5432/db?sslmode=require",
                pool_pre_ping=True,
                pool_size=5,
                max_overflow=5,
                pool_recycle=300,
            )
    finally:
        db_session.get_engine.cache_clear()


def test_get_engine_sqlite_compatibility() -> None:
    """SQLite test configurations construct a valid engine without unsupported pool_size kwargs."""
    fake_settings = SimpleNamespace(database_url=SecretStr("sqlite:///:memory:"))
    db_session.get_engine.cache_clear()
    try:
        with patch.object(db_session, "get_settings", return_value=fake_settings):
            eng = db_session.get_engine()
            assert str(eng.url) == "sqlite:///:memory:"
            with eng.connect() as conn:
                assert conn.exec_driver_sql("SELECT 1").scalar() == 1
            eng.dispose()
    finally:
        db_session.get_engine.cache_clear()


def test_vercel_json_syntax_and_rewrite_precedence() -> None:
    """frontend/vercel.json must be valid JSON with /api and /health rewrites before SPA fallback."""
    vercel_path = Path(__file__).resolve().parents[2] / "frontend" / "vercel.json"
    assert vercel_path.is_file()
    raw_text = vercel_path.read_text(encoding="utf-8")
    assert "REPLACE_WITH_YOUR_BACKEND_URL" not in raw_text

    data = json.loads(raw_text)
    rewrites = data.get("rewrites")
    assert isinstance(rewrites, list) and len(rewrites) >= 3

    sources = [r["source"] for r in rewrites]
    assert "/api/:path*" in sources
    assert "/health" in sources
    assert "/(.*)" in sources

    api_idx = sources.index("/api/:path*")
    health_idx = sources.index("/health")
    spa_idx = sources.index("/(.*)")
    assert api_idx < spa_idx
    assert health_idx < spa_idx
    assert spa_idx == len(rewrites) - 1

    expected_origin = "https://placementpilot-1-oyxz.onrender.com"
    assert rewrites[api_idx]["destination"] == f"{expected_origin}/api/:path*"
    assert rewrites[health_idx]["destination"] == f"{expected_origin}/health"
    assert rewrites[spa_idx]["destination"] == "/index.html"
