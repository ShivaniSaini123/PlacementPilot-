"""Comprehensive offline end-to-end tests for conversational chat, DB tools, and scenarios A-F."""

import json
from typing import List, Optional, Union

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.agents.agent import PlacementPilotAgent
from app.agents.state import AgentStatus, StudentProfile
from app.api.routes.chat import get_chat_llm_client
from app.core.config import get_settings
from app.database.placement_models import (
    ApplicationRecord,
    ApplicationStatus,
    SavedOpportunityRecord,
)
from app.main import app
from app.models.llm_base import BaseLLMClient, LLMResponse, LLMResponseError
from app.tools.database_tools import (
    FilterRecentJobsTool,
    GetPlacementStatusTool,
    ListApplicationsTool,
    ListSavedOpportunitiesTool,
    SaveOpportunityTool,
    UpsertApplicationTool,
)
from app.tools.job_search_tool import JoobleJobSearchTool
from app.tools.placement_tools import (
    CheckEligibilityTool,
    create_default_tool_registry,
)

client = TestClient(app)


class _ScriptedChatLLM(BaseLLMClient):
    """Offline scripted BaseLLMClient capturing all prompts and returning JSON decisions."""

    provider = "mock"

    def __init__(self, script: List[Union[str, Exception]]) -> None:
        self._script = list(script)
        self.calls: List[dict] = []

    def generate(
        self,
        system_prompt: str,
        user_message: str,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        self.calls.append(
            {"system_prompt": system_prompt, "user_message": user_message}
        )
        assert self._script, "Scripted LLM ran out of responses."
        nxt = self._script.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return LLMResponse(
            content=nxt,
            model="mock-gpt-oss-120b",
            provider=self.provider,
            finish_reason="stop",
        )


def _decision(
    action: str,
    reasoning: str,
    *,
    tool_name: Optional[str] = None,
    arguments: Optional[dict] = None,
    final_answer: Optional[str] = None,
) -> str:
    return json.dumps(
        {
            "action": action,
            "tool_name": tool_name,
            "arguments": arguments or {},
            "final_answer": final_answer,
            "reasoning": reasoning,
        }
    )


# ---------------------------------------------------------------------------
# Database tools tests (Applications, Saved Opportunities, Placement Status)
# ---------------------------------------------------------------------------


def test_database_tools_save_list_and_track_applications(
    isolated_test_db: Session,
) -> None:
    """PostgreSQL-compatible tools persist, deduplicate, filter, and summarize real data."""
    status_tool = GetPlacementStatusTool(db=isolated_test_db)
    empty_status = status_tool.run({})
    assert empty_status.data["is_live_database"] is True
    assert empty_status.data["is_sample_data"] is False
    assert empty_status.data["has_records"] is False
    assert empty_status.data["total_applications"] == 0

    # Save opportunity + deduplication
    save_tool = SaveOpportunityTool(db=isolated_test_db)
    first_save = save_tool.run(
        {
            "title": "SDE Intern",
            "company": "Amazon",
            "location": "Bengaluru",
            "salary": "₹80,000 / month",
            "url": "https://example.com/amazon-sde",
        }
    )
    assert first_save.data["created"] is True
    dup_save = save_tool.run(
        {
            "title": "SDE Intern",
            "company": "Amazon",
            "url": "https://example.com/amazon-sde",
        }
    )
    assert dup_save.data["created"] is False

    list_saved = ListSavedOpportunitiesTool(db=isolated_test_db)
    saved_res = list_saved.run({"company": "Amazon"})
    assert saved_res.data["count"] == 1

    # Upsert application & update status
    upsert_tool = UpsertApplicationTool(db=isolated_test_db)
    created_app = upsert_tool.run(
        {
            "company": "Amazon",
            "role": "SDE Intern",
            "status": ApplicationStatus.APPLIED.value,
            "deadline": "2027-01-15",
        }
    )
    assert created_app.data["action"] == "created"

    updated_app = upsert_tool.run(
        {
            "company": "amazon",
            "role": "sde intern",
            "status": ApplicationStatus.INTERVIEW.value,
            "notes": "Cleared OA",
        }
    )
    assert updated_app.data["action"] == "updated"
    assert updated_app.data["application"]["status"] == "Interview"

    list_apps = ListApplicationsTool(db=isolated_test_db)
    interview_apps = list_apps.run({"status": "Interview"})
    assert interview_apps.data["count"] == 1
    assert interview_apps.data["status_counts"]["Interview"] == 1

    # Verify placement status reflects real counts
    populated_status = status_tool.run({})
    assert populated_status.data["has_records"] is True
    assert populated_status.data["saved_opportunities_count"] == 1
    assert populated_status.data["total_applications"] == 1
    assert populated_status.data["applications_by_status"]["Interview"] == 1


def test_filter_recent_jobs_separates_matching_and_missing_salary() -> None:
    """FilterRecentJobsTool filters by INR stipend and clearly separates undisclosed salaries."""
    jobs = [
        {"title": "Backend Intern", "company": "Alpha", "salary": "₹45,000 / month"},
        {"title": "SDE Intern", "company": "Beta", "salary": "₹20,000 / month"},
        {"title": "SWE Intern", "company": "Gamma", "salary": None},
    ]
    tool = FilterRecentJobsTool(recent_jobs=jobs, retrieved_at="2026-12-09T12:00:00Z")
    res = tool.run({"min_salary_inr": 30000})

    assert res.data["matched_count"] == 1
    assert res.data["matching_jobs"][0]["company"] == "Alpha"
    assert res.data["missing_salary_count"] == 1
    assert res.data["missing_salary_jobs"][0]["company"] == "Gamma"
    assert res.data["retrieved_at"] == "2026-12-09T12:00:00Z"


# ---------------------------------------------------------------------------
# Eligibility extensions (degree, graduation_year, and unknown live-job verdict)
# ---------------------------------------------------------------------------


def test_eligibility_tool_supports_degree_and_graduation_year_and_unknown_missing_profile() -> None:
    """CheckEligibilityTool evaluates degree & graduation year and returns unknown if profile lacks them."""
    tool = CheckEligibilityTool()

    # All criteria pass
    ok = tool.run(
        {
            "student_cgpa": 8.29,
            "required_min_cgpa": 7.5,
            "student_branch": "EE",
            "eligible_branches": ["Electrical Engineering", "Computer Science"],
            "active_backlogs": 0,
            "student_degree": "B.Tech",
            "eligible_degrees": ["B.Tech", "M.Tech"],
            "student_graduation_year": 2027,
            "eligible_graduation_years": [2027],
            "criteria_source": "Verified Notice #1",
        }
    )
    assert ok.data["eligible"] is True
    assert ok.data["verdict"] == "eligible"
    assert ok.data["criteria_source"] == "Verified Notice #1"
    assert len(ok.data["checked_conditions"]) == 5

    # Missing graduation year on profile -> unknown verdict (not falsely eligible)
    unknown = tool.run(
        {
            "student_cgpa": 8.29,
            "required_min_cgpa": 7.5,
            "student_branch": "EE",
            "eligible_branches": ["Electrical Engineering"],
            "active_backlogs": 0,
            "eligible_graduation_years": [2027],
        }
    )
    assert unknown.data["eligible"] is None
    assert unknown.data["verdict"] == "unknown"
    assert len(unknown.data["missing_information"]) == 1


def test_llm_agent_live_job_search_and_unverified_eligibility_returns_unknown(
    isolated_test_db: Session,
) -> None:
    """When live Jooble jobs lack verified criteria, check_eligibility returns verdict='unknown'."""
    mock_transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "totalCount": 1,
                "jobs": [
                    {
                        "id": "j1",
                        "title": "SDE Intern 2027",
                        "company": "CloudScale",
                        "location": "Bengaluru",
                        "snippet": "Work on distributed backend systems.",
                        "salary": "₹50,000 / month",
                        "link": "https://example.com/cloudscale",
                    }
                ],
            },
        )
    )
    registry = create_default_tool_registry(db=isolated_test_db, include_filter_tool=True)
    registry.register(JoobleJobSearchTool(api_key="jooble_test_key", transport=mock_transport))

    llm = _ScriptedChatLLM(
        [
            _decision(
                "call_tool",
                "Search live SDE internships in India.",
                tool_name="search_live_jobs",
                arguments={"keywords": "SDE intern 2027", "location": "India"},
            ),
            _decision(
                "call_tool",
                "Attempt deterministic eligibility check against retrieved live jobs.",
                tool_name="check_eligibility",
                arguments={},
            ),
            _decision(
                "final_answer",
                "Summarize live listing and clearly explain eligibility is unverified.",
                final_answer=(
                    "Found CloudScale SDE Intern 2027 (Bengaluru, ₹50,000/month). "
                    "Eligibility for EE is currently unknown / unverified because the "
                    "live Jooble listing does not provide structured campus cutoffs."
                ),
            ),
        ]
    )

    agent = PlacementPilotAgent(tool_registry=registry, llm_client=llm)
    state = agent.run(
        goal="Find SDE internships for 2027 graduates and check if EE students are eligible",
        student_profile=StudentProfile(cgpa=8.29, branch="EE", active_backlogs=0),
    )

    assert state.status == AgentStatus.COMPLETED
    assert len(state.observations) == 2
    assert state.observations[0].tool_name == "search_live_jobs"
    assert state.observations[1].tool_name == "check_eligibility"
    assert state.observations[1].data["verdict"] == "unknown"
    assert state.observations[1].data["eligible"] is None
    assert len(state.observations[1].data["missing_information"]) == 3


# ---------------------------------------------------------------------------
# End-to-end Conversational Chat API, Follow-ups, Isolation, & Profile API
# ---------------------------------------------------------------------------


def test_chat_api_multi_turn_follow_up_and_session_isolation(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
) -> None:
    """POST /api/chat persists multi-turn context, filters prior jobs, and isolates sessions."""
    # Seed a saved opportunity & application so DB tools return real rows when queried
    isolated_test_db.add(
        ApplicationRecord(
            company="Microsoft",
            role="SWE Intern",
            status=ApplicationStatus.ONLINE_ASSESSMENT.value,
            deadline="2027-02-01",
        )
    )
    isolated_test_db.commit()

    # Turn 1 (Conv A): user asks for placement status -> LLM calls get_placement_status
    # Turn 2 (Conv A): user asks for applications -> LLM calls list_applications
    mock_llm = _ScriptedChatLLM(
        [
            _decision(
                "call_tool",
                "Query real PostgreSQL placement status.",
                tool_name="get_placement_status",
                arguments={},
            ),
            _decision(
                "final_answer",
                "Summarize real DB placement counts.",
                final_answer="You currently have 1 tracked application (Microsoft — Online Assessment) and 0 saved opportunities.",
            ),
            _decision(
                "call_tool",
                "List tracked applications.",
                tool_name="list_applications",
                arguments={},
            ),
            _decision(
                "final_answer",
                "Report application list.",
                final_answer="You applied to Microsoft for SWE Intern (status: Online Assessment).",
            ),
        ]
    )

    monkeypatch.delenv("JOOBLE_API_KEY", raising=False)
    get_settings.cache_clear()
    app.dependency_overrides[get_chat_llm_client] = lambda: mock_llm
    try:
        # Turn 1 creates a new conversation
        r1 = client.post(
            "/api/chat",
            json={"message": "Show me the placement status"},
        )
        assert r1.status_code == 200
        body1 = r1.json()
        conv_id = body1["conversation_id"]
        assert body1["status"] == "completed"
        assert "get_placement_status" in body1["tools_used"]
        assert body1["placement_status"]["total_applications"] == 1
        assert body1["placement_status"]["is_sample_data"] is False

        # Turn 2 continues the same conversation with history passed to LLM
        r2 = client.post(
            "/api/chat",
            json={
                "conversation_id": conv_id,
                "message": "Which companies have I applied to?",
            },
        )
        assert r2.status_code == 200
        body2 = r2.json()
        assert body2["conversation_id"] == conv_id
        assert body2["applications"][0]["company"] == "Microsoft"
        # Turn 2 LLM prompt received Turn 1 conversation history
        assert "Show me the placement status" in mock_llm.calls[2]["user_message"]

        # List & fetch conversation
        list_resp = client.get("/api/chat")
        assert list_resp.status_code == 200
        assert len(list_resp.json()) == 1
        assert list_resp.json()[0]["message_count"] == 4

        detail_resp = client.get(f"/api/chat/{conv_id}")
        assert detail_resp.status_code == 200
        assert len(detail_resp.json()["messages"]) == 4

        # Delete conversation cleanly (and confirm 404 afterward)
        del_resp = client.delete(f"/api/chat/{conv_id}")
        assert del_resp.status_code == 200
        assert client.get(f"/api/chat/{conv_id}").status_code == 404
        assert client.delete(f"/api/chat/{conv_id}").status_code == 404
    finally:
        app.dependency_overrides.pop(get_chat_llm_client, None)
        get_settings.cache_clear()


def test_chat_api_validation_and_student_profile_endpoints() -> None:
    """Empty chat messages return 422; /api/profile persists and loads student profiles."""
    assert client.post("/api/chat", json={"message": "   "}).status_code == 422
    assert client.post("/api/chat", json={"message": "hi", "max_iterations": 0}).status_code == 422
    assert (
        client.post(
            "/api/chat",
            json={"message": "hi", "conversation_id": "missing-conv-id"},
        ).status_code
        == 404
    )

    # Profile initially unset
    assert client.get("/api/profile").status_code == 200
    assert client.get("/api/profile").json() is None

    # Save profile
    put_resp = client.put(
        "/api/profile",
        json={
            "full_name": "Shivani",
            "cgpa": 8.29,
            "branch": "EE",
            "degree": "B.Tech",
            "graduation_year": 2027,
            "active_backlogs": 0,
        },
    )
    assert put_resp.status_code == 200
    assert put_resp.json()["cgpa"] == 8.29
    assert put_resp.json()["graduation_year"] == 2027

    # Retrieve persisted profile
    get_resp = client.get("/api/profile")
    assert get_resp.status_code == 200
    assert get_resp.json()["branch"] == "EE"
    assert get_resp.json()["degree"] == "B.Tech"


def test_chat_short_question_succeeds_with_compact_prompt_and_distinct_provider_errors() -> None:
    """Short questions succeed with compact system prompts; 413/400/empty/503/bad-JSON surface distinct safe messages."""
    short_llm = _ScriptedChatLLM(
        [
            _decision(
                "final_answer",
                "Answer directly when no uploaded notice or verified listing exists.",
                final_answer=(
                    "No verified placement notice for Emergent 2027 is currently uploaded. "
                    "Please check the official Emergent 2027 posting or upload the campus notice."
                ),
            )
        ]
    )
    app.dependency_overrides[get_chat_llm_client] = lambda: short_llm
    try:
        resp = client.post(
            "/api/chat",
            json={"message": "what is the criteria for emergent 2027"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "completed"
        assert body["error_code"] is None
        assert "Emergent 2027" in body["reply"]
        # Verify prompt/tool-schema overhead stays compact (<7,500 chars on Turn 1)
        assert len(short_llm.calls) == 1
        assert len(short_llm.calls[0]["system_prompt"]) < 7000
    finally:
        app.dependency_overrides.pop(get_chat_llm_client, None)

    cases = [
        (
            LLMResponseError("Too large", error_category="payload_too_large", status_code=413),
            "LLM_RESPONSE_ERROR",
            "payload_too_large",
            "HTTP 413",
        ),
        (
            LLMResponseError("Bad request", error_category="invalid_request", status_code=400),
            "LLM_RESPONSE_ERROR",
            "invalid_request",
            "HTTP 400",
        ),
        (
            LLMResponseError("Model not found", error_category="model_not_found", status_code=404),
            "LLM_RESPONSE_ERROR",
            "model_not_found",
            "HTTP 404",
        ),
        (
            LLMResponseError("Empty", error_category="empty_content"),
            "LLM_RESPONSE_ERROR",
            "empty_content",
            "empty response",
        ),
        (
            LLMResponseError("Outage", error_category="provider_outage", status_code=503),
            "LLM_RESPONSE_ERROR",
            "provider_outage",
            "temporarily unavailable",
        ),
        (
            "not valid json at all",
            "DECISION_PARSE_ERROR",
            "invalid_json",
            "could not complete",
        ),
    ]
    for scripted_outcome, expected_code, expected_classification, expected_phrase in cases:
        err_llm = _ScriptedChatLLM([scripted_outcome])
        app.dependency_overrides[get_chat_llm_client] = lambda llm=err_llm: llm
        try:
            r = client.post(
                "/api/chat",
                json={"message": "what is the criteria for emergent 2027"},
            )
            assert r.status_code == 200
            data = r.json()
            assert data["status"] == "failed"
            assert data["error_code"] == expected_code
            assert expected_phrase.lower() in data["reply"].lower()
            run_detail = client.get(f"/api/agent/runs/{data['run_id']}").json()
            assert run_detail["observability"]["error_classification"] == expected_classification
        finally:
            app.dependency_overrides.pop(get_chat_llm_client, None)


def test_sample_placement_eligibility_fresh_multiturn_and_missing_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sample opportunity eligibility works deterministically in fresh & multi-turn chats and requires a profile."""
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    get_settings.cache_clear()
    try:
        # 1. Missing student profile -> STUDENT_PROFILE_REQUIRED (never PLACEMENT_OVERVIEW_REQUIRED)
        missing_resp = client.post(
            "/api/chat",
            json={"message": "Check whether I am eligible for the sample placement opportunity"},
        )
        assert missing_resp.status_code == 200
        missing_body = missing_resp.json()
        assert missing_body["status"] == "failed"
        assert missing_body["error_code"] == "STUDENT_PROFILE_REQUIRED"
        assert "student profile" in missing_body["reply"].lower()

        # Save a valid student profile
        put_resp = client.put(
            "/api/profile",
            json={
                "full_name": "Shivani",
                "cgpa": 8.29,
                "branch": "EE",
                "degree": "B.Tech",
                "graduation_year": 2027,
                "active_backlogs": 0,
            },
        )
        assert put_resp.status_code == 200

        # 2. Fresh chat sample eligibility -> 2-step deterministic pipeline succeeds
        fresh_resp = client.post(
            "/api/chat",
            json={"message": "Check whether I am eligible for the sample placement opportunity"},
        )
        assert fresh_resp.status_code == 200
        fresh_body = fresh_resp.json()
        assert fresh_body["status"] == "completed"
        assert fresh_body["error_code"] is None
        assert fresh_body["tools_used"] == ["get_placement_overview", "check_eligibility"]
        assert fresh_body["eligibility"] is not None
        assert fresh_body["eligibility"]["eligible"] is True
        assert "ApexGrid Systems" in fresh_body["reply"]

        # 3. Multi-turn chat: overview first, then eligibility check in the same conversation
        turn1_resp = client.post(
            "/api/chat",
            json={"message": "Show me the sample placement opportunity overview"},
        )
        assert turn1_resp.status_code == 200
        turn1_body = turn1_resp.json()
        assert turn1_body["status"] == "completed"
        assert turn1_body["tools_used"] == ["get_placement_overview"]
        assert "ApexGrid Systems" in turn1_body["reply"]
        conv_id = turn1_body["conversation_id"]

        turn2_resp = client.post(
            "/api/chat",
            json={
                "conversation_id": conv_id,
                "message": "Check whether I am eligible for the sample placement opportunity",
            },
        )
        assert turn2_resp.status_code == 200
        turn2_body = turn2_resp.json()
        assert turn2_body["conversation_id"] == conv_id
        assert turn2_body["status"] == "completed"
        assert turn2_body["error_code"] is None
        assert turn2_body["tools_used"] == ["get_placement_overview", "check_eligibility"]
        assert turn2_body["eligibility"] is not None
        assert turn2_body["eligibility"]["eligible"] is True
    finally:
        get_settings.cache_clear()
