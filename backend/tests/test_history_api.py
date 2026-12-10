"""Tests for PostgreSQL-compatible run persistence, history API, and DB isolation."""

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agents.agent import PlacementPilotAgent
from app.api.routes.agent import get_agent
from app.core.config import get_settings
from app.database.agent_run import AgentRun
from app.database.session import get_db, get_engine, get_session_factory
from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def _use_deterministic_agent_for_history_tests():
    """Keep history API tests deterministic and independent of external LLM keys."""
    app.dependency_overrides[get_agent] = lambda: PlacementPilotAgent()
    yield
    app.dependency_overrides.pop(get_agent, None)


def test_list_agent_runs_returns_empty_list_initially() -> None:
    """GET /api/agent/runs should return an empty list on a clean database."""
    response = client.get("/api/agent/runs")

    assert response.status_code == 200
    assert response.json() == []


def test_successful_run_persists_and_is_retrievable_via_history_endpoints(
    isolated_test_db: Session,
) -> None:
    """POST /api/agent/run persists the run and exposes it via /runs and /runs/{run_id}."""
    run_response = client.post(
        "/api/agent/run",
        json={
            "goal": "Check whether a student is eligible for the sample placement opportunity",
            "student_profile": {
                "cgpa": 8.29,
                "branch": "EE",
                "active_backlogs": 0,
            },
            "max_iterations": 5,
        },
    )

    assert run_response.status_code == 200
    created = run_response.json()
    run_id = created["run_id"]
    assert created["status"] == "completed"

    # Verify directly in the isolated test DB session
    stored = (
        isolated_test_db.query(AgentRun)
        .filter(AgentRun.run_id == run_id)
        .first()
    )
    assert stored is not None
    assert stored.status == "completed"
    assert stored.student_profile == {
        "cgpa": 8.29,
        "branch": "EE",
        "active_backlogs": 0,
    }
    assert stored.iteration_count == 2
    assert stored.max_iterations == 5
    assert len(stored.observations) == 2

    # Verify list endpoint
    list_response = client.get("/api/agent/runs")
    assert list_response.status_code == 200
    history_items = list_response.json()
    assert len(history_items) == 1
    assert history_items[0]["run_id"] == run_id
    assert history_items[0]["status"] == "completed"
    assert history_items[0]["iteration_count"] == 2
    assert history_items[0]["max_iterations"] == 5
    assert history_items[0]["created_at"]

    # Verify detail endpoint
    detail_response = client.get(f"/api/agent/runs/{run_id}")
    assert detail_response.status_code == 200
    detail = detail_response.json()
    assert detail["run_id"] == run_id
    assert detail["goal"] == created["goal"]
    assert detail["student_profile"] == {
        "cgpa": 8.29,
        "branch": "EE",
        "active_backlogs": 0,
    }
    assert len(detail["plan"]) == 2
    assert len(detail["execution_trace"]) == 2
    assert len(detail["observations"]) == 2
    assert detail["observations"][1]["data"]["eligible"] is True
    assert "ELIGIBLE" in detail["final_response"]
    assert detail["errors"] == []


def test_list_agent_runs_respects_ordering_and_limit() -> None:
    """GET /api/agent/runs returns newest runs first and enforces limit bounds (1-100)."""
    r1 = client.post(
        "/api/agent/run",
        json={"goal": "Show the sample placement opportunity overview"},
    )
    r2 = client.post(
        "/api/agent/run",
        json={
            "goal": "Check whether a student is eligible for the sample placement opportunity",
            "student_profile": {
                "cgpa": 6.4,
                "branch": "ME",
                "active_backlogs": 1,
            },
        },
    )
    assert r1.status_code == 200
    assert r2.status_code == 200

    limited = client.get("/api/agent/runs?limit=1")
    assert limited.status_code == 200
    items = limited.json()
    assert len(items) == 1
    assert items[0]["run_id"] == r2.json()["run_id"]

    # Invalid limit query bounds must return HTTP 422
    assert client.get("/api/agent/runs?limit=0").status_code == 422
    assert client.get("/api/agent/runs?limit=101").status_code == 422


def test_get_agent_run_returns_404_for_missing_run() -> None:
    """GET /api/agent/runs/{run_id} returns HTTP 404 when the run does not exist."""
    response = client.get("/api/agent/runs/nonexistent-run-id")

    assert response.status_code == 404
    assert response.json()["detail"] == "Agent run not found."


def test_failed_database_commit_triggers_rollback_and_persists_nothing(
    isolated_test_db: Session,
) -> None:
    """A commit error in POST /api/agent/run must rollback the session cleanly."""
    failing_session = MagicMock(spec=Session)
    failing_session.commit.side_effect = SQLAlchemyError("simulated commit failure")

    def _override_failing_db():
        yield failing_session

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _override_failing_db
    try:
        failing_client = TestClient(app, raise_server_exceptions=False)
        response = failing_client.post(
            "/api/agent/run",
            json={"goal": "Show the sample placement opportunity overview"},
        )
    finally:
        if previous_override is not None:
            app.dependency_overrides[get_db] = previous_override
        else:
            app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 500
    failing_session.add.assert_called_once()
    failing_session.commit.assert_called_once()
    failing_session.rollback.assert_called_once()
    # Isolated database must remain untouched (0 persisted rows)
    assert isolated_test_db.query(AgentRun).count() == 0


def test_session_engine_initializes_lazily_without_database_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing DATABASE_URL must not fail until get_engine() is explicitly called."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    try:
        settings = get_settings()
        assert settings.database_url is None
        with pytest.raises(RuntimeError, match="DATABASE_URL is not configured"):
            get_engine()
    finally:
        get_settings.cache_clear()
        get_engine.cache_clear()
        get_session_factory.cache_clear()
