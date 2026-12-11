"""Comprehensive offline tests for Groq reasoning handling, job enrichment,
stipend/salary filtering, experience relevance, deduplication, partial-result
preservation, and multi-turn conversational follow-ups (Scenarios A-H).
"""

import json
import logging
from types import SimpleNamespace
from typing import Any, List, Optional, Union
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.agents.agent import PlacementPilotAgent
from app.agents.state import AgentStatus, StudentProfile
from app.api.routes.chat import get_chat_llm_client
from app.core.config import get_settings
from app.main import app
from app.models.groq_client import GroqLLMClient
from app.models.llm_base import BaseLLMClient, LLMResponse, LLMResponseError
from app.tools.database_tools import FilterRecentJobsTool
from app.tools.job_enrichment import (
    deduplicate_jobs,
    enrich_job_dict,
    extract_experience_info,
    extract_technologies,
    parse_compensation,
)
from app.tools.job_search_tool import JoobleJobSearchTool
from app.tools.placement_tools import create_default_tool_registry

client = TestClient(app)


class _ScriptedLLM(BaseLLMClient):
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
            model="openai/gpt-oss-120b",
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


def _mock_groq_sdk(responses: List[Any]) -> MagicMock:
    sdk = MagicMock()
    sdk.chat.completions.create.side_effect = responses
    return sdk


def _completion_obj(content: Optional[str], *, finish_reason: str = "stop", reasoning: Optional[str] = None) -> Any:
    msg = SimpleNamespace(content=content, reasoning=reasoning)
    choice = SimpleNamespace(message=msg, finish_reason=finish_reason)
    usage = SimpleNamespace(prompt_tokens=100, completion_tokens=50, total_tokens=150)
    return SimpleNamespace(model="openai/gpt-oss-120b", choices=[choice], usage=usage)


# ---------------------------------------------------------------------------
# 1. Groq reasoning-model parsing, retry on empty content, & safe logging
# ---------------------------------------------------------------------------


def test_groq_reasoning_model_sets_low_effort_raises_min_tokens_and_retries_empty_content(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """openai/gpt-oss-120b receives reasoning_effort='low', min max_tokens=2048, and retries once on empty content."""
    secret = "gsk_super_secret_reasoning_test_key"
    first_empty = _completion_obj("", finish_reason="stop", reasoning="long internal thought")
    second_valid = _completion_obj('{"action":"final_answer","tool_name":null,"arguments":{},"final_answer":"ok","reasoning":"done"}')
    sdk = _mock_groq_sdk([first_empty, second_valid])

    llm = GroqLLMClient(
        api_key=secret,
        model="openai/gpt-oss-120b",
        temperature=0.2,
        max_tokens=1024,
        client=sdk,
    )
    with caplog.at_level(logging.WARNING):
        resp = llm.generate("system", "user")

    assert resp.content.startswith('{"action":"final_answer"')
    assert sdk.chat.completions.create.call_count == 2
    first_kwargs = sdk.chat.completions.create.call_args_list[0].kwargs
    second_kwargs = sdk.chat.completions.create.call_args_list[1].kwargs
    assert first_kwargs["reasoning_effort"] == "low"
    assert first_kwargs["max_completion_tokens"] == 1536
    assert "max_tokens" not in first_kwargs
    assert second_kwargs["reasoning_effort"] == "low"
    assert second_kwargs["max_completion_tokens"] == 2560
    assert "max_tokens" not in second_kwargs
    assert secret not in caplog.text


def test_groq_reasoning_model_raises_llm_response_error_when_retry_also_empty(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If both attempts return empty content, GroqLLMClient logs diagnostics safely and raises LLMResponseError."""
    secret = "gsk_never_log_me_empty_retry"
    sdk = _mock_groq_sdk(
        [
            _completion_obj("", finish_reason="stop", reasoning="thought 1"),
            _completion_obj("", finish_reason="length", reasoning="thought 2"),
        ]
    )
    llm = GroqLLMClient(
        api_key=secret,
        model="openai/gpt-oss-120b",
        max_tokens=1024,
        client=sdk,
    )
    with caplog.at_level(logging.WARNING):
        with pytest.raises(LLMResponseError):
            llm.generate("system", "user")

    assert sdk.chat.completions.create.call_count == 2
    assert "empty completion content" in caplog.text
    assert "has_reasoning=True" in caplog.text
    assert secret not in caplog.text


def test_groq_reasoning_model_enables_json_object_mode_on_empty_content_retry() -> None:
    """When a JSON prompt returns empty content on attempt 1, retry enables response_format=json_object."""
    empty = _completion_obj("", finish_reason="stop", reasoning="internal thought")
    valid = _completion_obj(
        '{"action":"final_answer","tool_name":null,"arguments":{},"final_answer":"ok","reasoning":"done"}'
    )
    sdk = _mock_groq_sdk([empty, valid])
    llm = GroqLLMClient(
        api_key="gsk_json_mode_test_key",
        model="openai/gpt-oss-120b",
        max_tokens=1024,
        client=sdk,
    )
    resp = llm.generate("Return EXACTLY ONE valid JSON object.", "user goal")
    assert resp.content.startswith("{")
    assert sdk.chat.completions.create.call_count == 2
    first_kwargs = sdk.chat.completions.create.call_args_list[0].kwargs
    second_kwargs = sdk.chat.completions.create.call_args_list[1].kwargs
    assert first_kwargs["reasoning_effort"] == "low"
    assert "response_format" not in first_kwargs
    assert second_kwargs["reasoning_effort"] == "low"
    assert second_kwargs["response_format"] == {"type": "json_object"}


# ---------------------------------------------------------------------------
# 2. Experience classification, compensation parsing, & deduplication
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "desc", "expected_level"),
    [
        ("SDE Intern — 2027 Batch", "Build Python & React apps.", "entry_or_internship"),
        ("Graduate Software Engineer", "Entry-level role for 2027 graduates.", "entry_or_internship"),
        ("Software Engineer", "Work on cloud services and REST APIs.", "unknown"),
        ("Senior Backend Engineer", "Design scalable systems.", "experienced"),
        ("Full Stack Developer", "Requires 3+ years of experience in Node.js.", "experienced"),
        ("Software Engineer", "Minimum 4-6 years experience in Java.", "experienced"),
        ("Staff Software Engineer", "8+ years of hands-on engineering.", "experienced"),
        ("Principal Architect", "11-14 years experience leading teams.", "experienced"),
        # Company age must not falsely mark an internship as experienced
        ("Software Engineering Intern", "Our company has over 14 years of excellence building SaaS.", "entry_or_internship"),
    ],
)
def test_experience_classification_for_graduate_relevance(
    title: str,
    desc: str,
    expected_level: str,
) -> None:
    info = extract_experience_info(title, desc)
    assert info["experience_level"] == expected_level


def test_compensation_parsing_distinguishes_stipend_annual_salary_and_unknown() -> None:
    stipend = parse_compensation("₹45,000 / month", is_internship=True)
    assert stipend["compensation_type"] == "stipend"
    assert stipend["compensation_period"] == "monthly"
    assert stipend["monthly_inr_max"] == 45000.0
    assert "Stipend" in stipend["compensation_display"]

    annual = parse_compensation("12 LPA", is_internship=False)
    assert annual["compensation_type"] == "annual_salary"
    assert annual["compensation_period"] == "yearly"
    assert annual["annual_inr_max"] == 1200000.0
    assert annual["monthly_inr_max"] == 100000.0
    assert "Annual Salary" in annual["compensation_display"]
    assert "Stipend" not in annual["compensation_display"]

    unknown = parse_compensation(None, "Great work culture for 2027 batch.", is_internship=True)
    assert unknown["compensation_type"] == "unknown"
    assert unknown["monthly_inr_max"] is None
    assert unknown["compensation_display"] == "Not disclosed"


def test_deduplicate_jobs_removes_tracking_url_and_company_title_duplicates() -> None:
    jobs = [
        {
            "title": "SDE Intern",
            "company": "Acme",
            "url": "https://example.com/jobs/101?utm_source=jooble",
            "description": "Short",
        },
        {
            "title": "SDE Intern",
            "company": "Acme",
            "url": "https://example.com/jobs/101?utm_campaign=campus",
            "salary": "₹40,000/month",
            "description": "Longer richer description mentioning Python and FastAPI.",
        },
        {
            "title": "SDE Intern",
            "company": "Acme",
            "url": "https://mirror.example.com/copy",
            "description": "Duplicate company+title",
        },
        {
            "title": "Full-Stack Intern",
            "company": "BetaCorp",
            "url": "https://example.com/jobs/202",
        },
    ]
    deduped, removed = deduplicate_jobs(jobs)
    assert removed == 2
    assert len(deduped) == 2
    # Kept the richer Acme record with disclosed salary
    assert deduped[0]["salary"] == "₹40,000/month"
    assert deduped[1]["company"] == "BetaCorp"


def test_jooble_search_excludes_senior_roles_for_graduate_query_and_keeps_unknown_labeled() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "totalCount": 4,
                "jobs": [
                    {
                        "id": "1",
                        "title": "Senior Staff Engineer",
                        "company": "BigOldCorp",
                        "location": "Bengaluru",
                        "snippet": "Requires 8+ years of experience in Java.",
                        "link": "https://example.com/1",
                    },
                    {
                        "id": "2",
                        "title": "Software Developer",
                        "company": "NeutralLabs",
                        "location": "Hyderabad",
                        "snippet": "Build React and Node.js services.",
                        "link": "https://example.com/2",
                    },
                    {
                        "id": "3",
                        "title": "SDE Intern — 2027 Graduates",
                        "company": "FastTech",
                        "location": "Bengaluru",
                        "snippet": "Python, FastAPI, PostgreSQL. Stipend ₹45,000/month.",
                        "salary": "₹45,000 / month",
                        "type": "Internship",
                        "link": "https://example.com/3",
                    },
                    {
                        "id": "4",
                        "title": "SDE Intern — 2027 Graduates",
                        "company": "FastTech",
                        "location": "Bengaluru",
                        "snippet": "Duplicate posting.",
                        "link": "https://example.com/3?utm_source=feed",
                    },
                ],
            },
        )

    tool = JoobleJobSearchTool(
        api_key="jooble_test_secret",
        transport=httpx.MockTransport(handler),
    )
    res = tool.run({"keywords": "SDE internship 2027 graduates", "location": "India"})
    data = res.data

    assert data["duplicates_removed"] == 1
    assert data["filtered_out_experienced_count"] == 1
    assert data["returned_count"] == 2
    # Internship comes first, unknown experience is preserved and labeled (not discarded)
    assert data["jobs"][0]["company"] == "FastTech"
    assert data["jobs"][0]["experience_level"] == "entry_or_internship"
    assert "Python" in data["jobs"][0]["technologies"]
    assert "FastAPI" in data["jobs"][0]["technologies"]
    assert data["jobs"][1]["company"] == "NeutralLabs"
    assert data["jobs"][1]["experience_level"] == "unknown"
    assert data["jobs"][1]["experience_requirement"] == "Experience not specified"


# ---------------------------------------------------------------------------
# 3. Deterministic stipend vs. annual salary vs. unknown compensation filter
# ---------------------------------------------------------------------------


def test_filter_recent_jobs_stipend_vs_annual_vs_unknown_and_strict_above() -> None:
    raw_jobs = [
        enrich_job_dict(
            {"title": "SDE Intern", "company": "Alpha", "salary": "₹45,000 / month", "employment_type": "Internship"}
        ),
        enrich_job_dict(
            {"title": "Backend Intern", "company": "Borderline", "salary": "₹30,000 / month", "employment_type": "Internship"}
        ),
        enrich_job_dict(
            {"title": "Graduate SDE", "company": "AnnualCo", "salary": "12 LPA", "employment_type": "Full-Time"}
        ),
        enrich_job_dict(
            {"title": "SWE Intern", "company": "LowPay", "salary": "₹20,000 / month", "employment_type": "Internship"}
        ),
        enrich_job_dict(
            {"title": "Full-Stack Intern", "company": "HiddenPay", "salary": None, "employment_type": "Internship"}
        ),
    ]
    tool = FilterRecentJobsTool(recent_jobs=raw_jobs, retrieved_at="2026-12-09T18:00:00Z")
    res = tool.run({"min_stipend_inr": 30000, "strict_above": True})
    data = res.data

    # Only Alpha (> 30,000 monthly stipend) is a confirmed match
    assert data["matched_count"] == 1
    assert data["matching_jobs"][0]["company"] == "Alpha"
    # AnnualCo (12 LPA) is separated and never mislabeled as a stipend
    assert data["annual_salary_count"] == 1
    assert data["annual_salary_jobs"][0]["company"] == "AnnualCo"
    # Borderline (30,000) and LowPay (20,000) are below strict > 30,000
    assert data["below_threshold_count"] == 2
    # HiddenPay is excluded from matches and clearly separated
    assert data["missing_salary_count"] == 1
    assert data["missing_salary_jobs"][0]["company"] == "HiddenPay"


# ---------------------------------------------------------------------------
# 4. Partial-result preservation when a later LLM call fails
# ---------------------------------------------------------------------------


def test_tool_execution_followed_by_llm_failure_preserves_verified_results(
    isolated_test_db: Session,
) -> None:
    """If search_live_jobs succeeds and the next LLM turn raises LLMResponseError,
    the agent preserves the job observations and returns a grounded fallback reply.
    """
    mock_transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "totalCount": 1,
                "jobs": [
                    {
                        "id": "j-99",
                        "title": "SDE Intern 2027",
                        "company": "CloudNine",
                        "location": "Bengaluru",
                        "snippet": "Python & Docker backend internship.",
                        "salary": "₹40,000 / month",
                        "type": "Internship",
                        "link": "https://example.com/cloudnine",
                    }
                ],
            },
        )
    )
    registry = create_default_tool_registry(db=isolated_test_db, include_filter_tool=True)
    registry.register(JoobleJobSearchTool(api_key="jooble_test_key", transport=mock_transport))

    llm = _ScriptedLLM(
        [
            _decision(
                "call_tool",
                "Search live SDE internships.",
                tool_name="search_live_jobs",
                arguments={"keywords": "SDE intern 2027", "location": "India"},
            ),
            LLMResponseError("Groq returned an empty or non-text completion message."),
        ]
    )

    agent = PlacementPilotAgent(tool_registry=registry, llm_client=llm)
    state = agent.run(goal="Find SDE internships in India for 2027 graduates")

    assert state.status == AgentStatus.COMPLETED
    assert state.error_code is None
    assert len(state.observations) == 1
    assert state.observations[0].tool_name == "search_live_jobs"
    assert state.observations[0].data["jobs"][0]["company"] == "CloudNine"
    assert "CloudNine" in state.final_response
    assert "https://example.com/cloudnine" in state.final_response
    assert any("LLM_RESPONSE_ERROR" in err for err in state.errors)


# ---------------------------------------------------------------------------
# 5. End-to-End Scenarios A through H (Multi-turn, Profile, Save, Refresh)
# ---------------------------------------------------------------------------


def test_scenarios_a_through_h_end_to_end_with_persistence_and_refresh(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
) -> None:
    """Verify Scenarios A-H in a single persistent conversation across separate API requests."""
    # Seed the user's test student profile in DB
    put_prof = client.put(
        "/api/profile",
        json={
            "full_name": "Test Student",
            "degree": "B.Tech",
            "branch": "Electrical Engineering",
            "graduation_year": 2027,
            "cgpa": 8.29,
            "active_backlogs": 0,
        },
    )
    assert put_prof.status_code == 200

    # Mock Jooble responses for Scenario A (SDE internships) and Scenario D (Full-stack internships)
    jooble_calls: List[dict] = []

    def jooble_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        jooble_calls.append(body)
        kw = body.get("keywords", "").lower()
        if "full" in kw:
            return httpx.Response(
                200,
                json={
                    "totalCount": 3,
                    "jobs": [
                        {
                            "id": "fs1",
                            "title": "Full-Stack Engineering Intern (2027 Batch)",
                            "company": "WebCraft Labs",
                            "location": "Bengaluru",
                            "snippet": "React, Node.js, PostgreSQL. Stipend ₹35,000/month.",
                            "salary": "₹35,000 / month",
                            "type": "Internship",
                            "source": "jooble",
                            "link": "https://example.com/fs1",
                        },
                        {
                            "id": "fs2",
                            "title": "Full-Stack Developer Intern",
                            "company": "StackFlow India",
                            "location": "Remote, India",
                            "snippet": "TypeScript, Next.js, FastAPI. 6-month internship.",
                            "salary": None,
                            "type": "Internship",
                            "source": "jooble",
                            "link": "https://example.com/fs2",
                        },
                        {
                            "id": "fs3",
                            "title": "Senior Full Stack Architect",
                            "company": "LegacyCorp",
                            "location": "Pune",
                            "snippet": "Requires 11+ years of experience.",
                            "salary": "35 LPA",
                            "type": "Full-Time",
                            "source": "jooble",
                            "link": "https://example.com/fs3",
                        },
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "totalCount": 4,
                "jobs": [
                    {
                        "id": "sde1",
                        "title": "SDE Intern — 2027 Graduates",
                        "company": "HyperScale",
                        "location": "Bengaluru",
                        "snippet": "Python, AWS, distributed systems. Stipend ₹50,000/month.",
                        "salary": "₹50,000 / month",
                        "type": "Internship",
                        "source": "jooble",
                        "link": "https://example.com/sde1",
                    },
                    {
                        "id": "sde2",
                        "title": "Software Engineering Intern",
                        "company": "NovaPay",
                        "location": "Hyderabad",
                        "snippet": "Java, Spring Boot, SQL. 2027 batch welcome.",
                        "salary": None,
                        "type": "Internship",
                        "source": "jooble",
                        "link": "https://example.com/sde2",
                    },
                    {
                        "id": "sde3",
                        "title": "Graduate Software Engineer",
                        "company": "ScaleUp",
                        "location": "Bengaluru",
                        "snippet": "Entry-level SDE for 2027 graduates.",
                        "salary": "14 LPA",
                        "type": "Full-Time",
                        "source": "jooble",
                        "link": "https://example.com/sde3",
                    },
                    {
                        "id": "sde4",
                        "title": "Lead Software Engineer",
                        "company": "EnterpriseCo",
                        "location": "Mumbai",
                        "snippet": "Requires 8+ years of experience.",
                        "salary": "30 LPA",
                        "type": "Full-Time",
                        "source": "jooble",
                        "link": "https://example.com/sde4",
                    },
                ],
            },
        )

    # Patch JoobleJobSearchTool transport cleanly so no network calls occur
    orig_init = JoobleJobSearchTool.__init__

    def patched_init(self, api_key, *, base_url="https://in.jooble.org/api", timeout_seconds=20.0, transport=None):
        orig_init(
            self,
            api_key,
            base_url=base_url,
            timeout_seconds=timeout_seconds,
            transport=transport or httpx.MockTransport(jooble_handler),
        )

    monkeypatch.setattr(JoobleJobSearchTool, "__init__", patched_init)
    monkeypatch.setenv("JOOBLE_API_KEY", "jooble_offline_scenario_key")
    get_settings.cache_clear()

    # Scripted LLM responses ONLY for the open-ended LLM turns (A, D, E)
    # Follow-up turns B, C, F, G, H execute deterministically without LLM calls!
    mock_llm = _ScriptedLLM(
        [
            # Scenario A: Find SDE internships for 2027 graduates
            _decision(
                "call_tool",
                "Search live SDE internships for 2027 graduates.",
                tool_name="search_live_jobs",
                arguments={"keywords": "SDE internship 2027 graduates", "location": "India", "exclude_experienced": True},
            ),
            _decision(
                "final_answer",
                "Summarize live SDE internships.",
                final_answer="Found 3 graduate-suitable SDE listings (excluded 1 senior 8+ yrs role): HyperScale, NovaPay, and ScaleUp.",
            ),
            # Scenario D: Find full-stack internships suitable for 2027 graduates
            _decision(
                "call_tool",
                "Search live full-stack internships for 2027 graduates.",
                tool_name="search_live_jobs",
                arguments={"keywords": "full-stack internship 2027 graduates", "location": "India", "exclude_experienced": True},
            ),
            _decision(
                "final_answer",
                "Summarize full-stack internships.",
                final_answer="Found 2 full-stack internships suitable for 2027 graduates: WebCraft Labs and StackFlow India (excluded 11+ yrs Senior Architect).",
            ),
            # Scenario E: Show my saved opportunities
            _decision(
                "call_tool",
                "Query saved opportunities in PostgreSQL.",
                tool_name="list_saved_opportunities",
                arguments={},
            ),
            _decision(
                "final_answer",
                "Report saved opportunities.",
                final_answer="You currently have 0 saved opportunities in PostgreSQL.",
            ),
        ]
    )

    app.dependency_overrides[get_chat_llm_client] = lambda: mock_llm
    try:
        # Scenario A
        ra = client.post("/api/chat", json={"message": "Find SDE internships for 2027 graduates."})
        assert ra.status_code == 200
        ba = ra.json()
        conv_id = ba["conversation_id"]
        assert ba["status"] == "completed"
        assert "search_live_jobs" in ba["tools_used"]
        assert len(ba["jobs"]) == 3
        assert all(j["experience_level"] != "experienced" for j in ba["jobs"])
        assert len(jooble_calls) == 1

        # Scenario B: Monthly stipend above ₹30,000 (uses prior context, NO extra Jooble call)
        rb = client.post(
            "/api/chat",
            json={
                "conversation_id": conv_id,
                "message": "Which of these offer a monthly stipend above ₹30,000?",
            },
        )
        assert rb.status_code == 200
        bb = rb.json()
        assert bb["status"] == "completed"
        assert bb["tools_used"] == ["filter_recent_jobs"]
        assert len(jooble_calls) == 1  # No re-search!
        assert len(bb["jobs"]) == 1
        assert bb["jobs"][0]["company"] == "HyperScale"
        assert "Annual salary listings" in bb["reply"]
        assert "Unknown / undisclosed compensation" in bb["reply"]

        # Scenario C: EE eligibility on previous results -> Unknown, uses saved profile
        rc = client.post(
            "/api/chat",
            json={
                "conversation_id": conv_id,
                "message": "Which of these accept Electrical Engineering students?",
            },
        )
        assert rc.status_code == 200
        bc = rc.json()
        assert bc["status"] == "completed"
        assert bc["eligibility"]["verdict"] == "unknown"
        assert "Electrical Engineering" in bc["reply"]
        assert "8.29" in bc["reply"]
        assert "Unknown" in bc["reply"]

        # Scenario D: Full-stack internships suitable for 2027 graduates
        rd = client.post(
            "/api/chat",
            json={
                "conversation_id": conv_id,
                "message": "Find full-stack internships suitable for 2027 graduates.",
            },
        )
        assert rd.status_code == 200
        bd = rd.json()
        assert bd["status"] == "completed"
        assert len(bd["jobs"]) == 2
        assert bd["jobs"][0]["company"] == "WebCraft Labs"
        assert bd["jobs"][1]["company"] == "StackFlow India"

        # Scenario E: Show my saved opportunities (initially 0)
        re_resp = client.post(
            "/api/chat",
            json={
                "conversation_id": conv_id,
                "message": "Show my saved opportunities.",
            },
        )
        assert re_resp.status_code == 200
        assert "list_saved_opportunities" in re_resp.json()["tools_used"]

        # Scenario F: Compare the opportunities found earlier (uses Scenario D's 2 full-stack jobs)
        rf = client.post(
            "/api/chat",
            json={
                "conversation_id": conv_id,
                "message": "Compare the opportunities found earlier.",
            },
        )
        assert rf.status_code == 200
        bf = rf.json()
        assert bf["status"] == "completed"
        assert "WebCraft Labs" in bf["reply"]
        assert "StackFlow India" in bf["reply"]
        assert len(jooble_calls) == 2  # Still no extra Jooble call

        # Scenario G: Save the second opportunity (StackFlow India)
        rg = client.post(
            "/api/chat",
            json={
                "conversation_id": conv_id,
                "message": "Save the second opportunity.",
            },
        )
        assert rg.status_code == 200
        bg = rg.json()
        assert bg["status"] == "completed"
        assert bg["tools_used"] == ["save_opportunity"]
        assert bg["saved_opportunities"][0]["company"] == "StackFlow India"
        assert bg["saved_opportunities"][0]["title"] == "Full-Stack Developer Intern"

        # Scenario H: Simulate page refresh (reload conversation from GET /api/chat/{id})
        # and ask a follow-up question referencing previous results
        reloaded = client.get(f"/api/chat/{conv_id}")
        assert reloaded.status_code == 200
        assert len(reloaded.json()["messages"]) == 14  # 7 turns * 2 messages

        rh = client.post(
            "/api/chat",
            json={
                "conversation_id": reloaded.json()["conversation_id"],
                "message": "Which of these offer a monthly stipend above ₹30,000?",
            },
        )
        assert rh.status_code == 200
        bh = rh.json()
        assert bh["status"] == "completed"
        assert bh["tools_used"] == ["filter_recent_jobs"]
        assert len(bh["jobs"]) == 1
        assert bh["jobs"][0]["company"] == "WebCraft Labs"
        assert "StackFlow India" in bh["reply"]  # Listed under unknown compensation
        assert len(jooble_calls) == 2
    finally:
        app.dependency_overrides.pop(get_chat_llm_client, None)
        get_settings.cache_clear()


def test_followup_without_prior_results_explains_clearly() -> None:
    """Follow-ups in a fresh conversation without prior jobs explain clearly instead of failing."""
    resp = client.post(
        "/api/chat",
        json={"message": "Which of these offer a stipend above ₹30,000?"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "completed"
    assert "do not have any previously retrieved job listings" in body["reply"].lower()
