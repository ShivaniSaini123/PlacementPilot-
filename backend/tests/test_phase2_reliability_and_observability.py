"""Phase 2 reliability, observability, job relevance, and 12-workflow end-to-end tests."""

import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, List, Optional, Union
from unittest.mock import MagicMock

import groq
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.agents.agent import PlacementPilotAgent
from app.agents.state import AgentStatus
from app.api.routes.chat import get_chat_llm_client
from app.core.config import _parse_cors_origins, get_settings
from app.database.agent_run import AgentRun
from app.main import app
from app.models.groq_client import GroqLLMClient
from app.models.llm_base import (
    BaseLLMClient,
    LLMConnectionError,
    LLMRateLimitError,
    LLMResponse,
    LLMResponseError,
    LLMUsage,
)
from app.tools.job_enrichment import (
    assess_job_link_and_freshness,
    enrich_job_dict,
    score_job_relevance,
)
from app.tools.job_search_tool import JoobleJobSearchTool
from app.tools.placement_tools import create_default_tool_registry

client = TestClient(app)


class _ScriptedLLM(BaseLLMClient):
    provider = "groq"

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
        self.calls.append({"system_prompt": system_prompt, "user_message": user_message})
        assert self._script, "Scripted LLM ran out of responses."
        nxt = self._script.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return LLMResponse(
            content=nxt,
            model="openai/gpt-oss-120b",
            provider=self.provider,
            finish_reason="stop",
            usage=LLMUsage(prompt_tokens=420, completion_tokens=85, total_tokens=505),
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


def _http_response(status_code: int, *, headers: Optional[dict] = None) -> httpx.Response:
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return httpx.Response(status_code, headers=headers or {}, request=req)


def _completion(content: str) -> Any:
    msg = SimpleNamespace(content=content, reasoning=None)
    choice = SimpleNamespace(message=msg, finish_reason="stop")
    usage = SimpleNamespace(prompt_tokens=300, completion_tokens=60, total_tokens=360)
    return SimpleNamespace(model="openai/gpt-oss-120b", choices=[choice], usage=usage)


# ---------------------------------------------------------------------------
# Task 1: CORS loopback pairing for localhost <-> 127.0.0.1
# ---------------------------------------------------------------------------


def test_cors_origins_auto_pairs_localhost_and_127_0_0_1_in_development() -> None:
    origins = _parse_cors_origins("http://localhost:5173", include_loopback_pairs=True)
    assert "http://localhost:5173" in origins
    assert "http://127.0.0.1:5173" in origins

    origins_rev = _parse_cors_origins("http://127.0.0.1:5173", include_loopback_pairs=True)
    assert "http://127.0.0.1:5173" in origins_rev
    assert "http://localhost:5173" in origins_rev

    prod_origins = _parse_cors_origins("https://app.example.com", include_loopback_pairs=False)
    assert prod_origins == ["https://app.example.com"]


# ---------------------------------------------------------------------------
# Task 2: Groq retry with Retry-After, exponential backoff, daily quota, 413, 503
# ---------------------------------------------------------------------------


def test_groq_transient_429_respects_retry_after_and_recovers() -> None:
    rate_err = groq.RateLimitError(
        message="Rate limit reached on RPM",
        response=_http_response(429, headers={"Retry-After": "3"}),
        body={"error": {"message": "Rate limit reached on requests per minute (RPM)"}},
    )
    sdk = MagicMock()
    sdk.chat.completions.create.side_effect = [rate_err, _completion('{"ok": true}')]
    sleeps: List[float] = []

    llm = GroqLLMClient(
        api_key="gsk_retry_after_test_secret",
        model="openai/gpt-oss-120b",
        client=sdk,
        max_retries=2,
        base_backoff_seconds=1.0,
        max_retry_wait_seconds=10.0,
        sleep_fn=sleeps.append,
    )
    resp = llm.generate("System", "User")
    assert resp.content == '{"ok": true}'
    assert sdk.chat.completions.create.call_count == 2
    assert sleeps == [3.0]


def test_groq_daily_quota_429_does_not_retry_and_flags_daily_quota(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "gsk_daily_quota_never_expose"
    daily_err = groq.RateLimitError(
        message="Rate limit reached on tokens per day (TPD): Limit 200000, Used 199500. Please try again in 18m0s.",
        response=_http_response(429),
        body={
            "error": {
                "message": "Rate limit reached for model `openai/gpt-oss-120b` on tokens per day (TPD): Limit 200000. Please try again in 18m0s."
            }
        },
    )
    sdk = MagicMock()
    sdk.chat.completions.create.side_effect = daily_err
    sleeps: List[float] = []

    llm = GroqLLMClient(
        api_key=secret,
        model="openai/gpt-oss-120b",
        client=sdk,
        max_retries=3,
        sleep_fn=sleeps.append,
    )
    with caplog.at_level(logging.WARNING):
        with pytest.raises(LLMRateLimitError) as exc_info:
            llm.generate("System", "User")

    assert exc_info.value.is_daily_quota is True
    assert sdk.chat.completions.create.call_count == 1  # Never retried!
    assert sleeps == []
    assert secret not in caplog.text
    assert secret not in str(exc_info.value)


def test_groq_503_outage_and_timeout_use_exponential_backoff_and_413_never_retries() -> None:
    outage = groq.APIStatusError(
        message="Service Unavailable",
        response=_http_response(503),
        body={"error": {"message": "Temporarily unavailable"}},
    )
    sdk_503 = MagicMock()
    sdk_503.chat.completions.create.side_effect = [outage, outage, _completion("recovered")]
    sleeps_503: List[float] = []
    llm_503 = GroqLLMClient(
        api_key="gsk_outage_test",
        model="llama-3.3-70b-versatile",
        client=sdk_503,
        max_retries=2,
        base_backoff_seconds=1.0,
        sleep_fn=sleeps_503.append,
    )
    assert llm_503.generate("System", "User").content == "recovered"
    assert sleeps_503 == [1.0, 2.0]

    # HTTP 413 must never retry
    too_large = groq.APIStatusError(
        message="Request Entity Too Large",
        response=_http_response(413),
        body={"error": {"message": "Request too large"}},
    )
    sdk_413 = MagicMock()
    sdk_413.chat.completions.create.side_effect = too_large
    sleeps_413: List[float] = []
    llm_413 = GroqLLMClient(
        api_key="gsk_413_test",
        model="openai/gpt-oss-120b",
        client=sdk_413,
        max_retries=2,
        sleep_fn=sleeps_413.append,
    )
    with pytest.raises(LLMResponseError) as exc_413:
        llm_413.generate("System", "User")
    assert exc_413.value.error_category == "payload_too_large"
    assert sdk_413.chat.completions.create.call_count == 1
    assert sleeps_413 == []

    # Timeout retries and sets is_timeout=True when exhausted
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    sdk_to = MagicMock()
    sdk_to.chat.completions.create.side_effect = groq.APITimeoutError(request=req)
    sleeps_to: List[float] = []
    llm_to = GroqLLMClient(
        api_key="gsk_timeout_test",
        model="llama-3.3-70b-versatile",
        client=sdk_to,
        max_retries=1,
        base_backoff_seconds=0.5,
        sleep_fn=sleeps_to.append,
    )
    with pytest.raises(LLMConnectionError) as exc_to:
        llm_to.generate("System", "User")
    assert exc_to.value.is_timeout is True
    assert sdk_to.chat.completions.create.call_count == 2
    assert sleeps_to == [0.5]


# ---------------------------------------------------------------------------
# Task 4: Link freshness/validity assessment & deterministic relevance ranking
# ---------------------------------------------------------------------------


def test_job_link_assessment_and_relevance_ranking() -> None:
    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    old_ts = (now - timedelta(days=180)).isoformat()
    fresh_ts = (now - timedelta(days=3)).isoformat()

    assert assess_job_link_and_freshness("https://example.com/j1", updated_at=fresh_ts, now=now)["link_status"] == "valid"
    assert assess_job_link_and_freshness("https://example.com/j2", updated_at=old_ts, now=now)["link_status"] == "possibly_expired"
    assert assess_job_link_and_freshness("https://example.com/j3", description="Applications are closed.", now=now)["link_status"] == "expired"
    assert assess_job_link_and_freshness("not-a-url", now=now)["link_status"] == "broken"
    assert assess_job_link_and_freshness(None, now=now)["link_status"] == "unavailable"

    intern_2027 = enrich_job_dict(
        {
            "title": "SDE Intern — 2027 Batch",
            "company": "TopTech",
            "salary": "₹45,000 / month",
            "employment_type": "Internship",
            "description": "Python backend internship for 2027 graduates.",
            "url": "https://example.com/intern",
            "updated_at": fresh_ts,
        }
    )
    generic_old = enrich_job_dict(
        {
            "title": "Developer",
            "company": "OldCorp",
            "description": "General software role.",
            "url": "https://example.com/old",
            "updated_at": old_ts,
        }
    )
    assert score_job_relevance(intern_2027, "SDE internship 2027") > score_job_relevance(generic_old, "SDE internship 2027")


# ---------------------------------------------------------------------------
# Task 3 & Task 5: All 12 End-to-End Workflows + Persisted Observability
# ---------------------------------------------------------------------------


def test_all_12_workflows_and_observability_persistence(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
) -> None:
    """Verify workflows 1–12 end-to-end and confirm Run History & Inspector telemetry."""
    # Seed student profile
    prof_res = client.put(
        "/api/profile",
        json={
            "full_name": "Student EE",
            "degree": "B.Tech",
            "branch": "Electrical Engineering",
            "graduation_year": 2027,
            "cgpa": 8.29,
            "active_backlogs": 0,
        },
    )
    assert prof_res.status_code == 200

    # Also seed a legacy AgentRun row with run_metadata=None to confirm backward compatibility
    isolated_test_db.add(
        AgentRun(
            run_id="legacy-run-0001",
            goal="Legacy run before observability column",
            status="completed",
            plan=[],
            execution_trace=[],
            observations=[],
            final_response="ok",
            iteration_count=1,
            max_iterations=5,
            errors=[],
            error_code=None,
            run_metadata=None,
        )
    )
    isolated_test_db.commit()

    def jooble_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        kw = body.get("keywords", "").lower()
        if "full" in kw:
            return httpx.Response(
                200,
                json={
                    "totalCount": 3,
                    "jobs": [
                        {
                            "id": "fs1",
                            "title": "Full-Stack Intern (2027)",
                            "company": "WebCraft",
                            "location": "Bangalore, India",
                            "snippet": "React, FastAPI, PostgreSQL. Stipend ₹40,000/month.",
                            "salary": "₹40,000 / month",
                            "type": "Internship",
                            "source": "jooble",
                            "link": "https://example.com/fs1",
                        },
                        {
                            "id": "fs2",
                            "title": "Remote Full-Stack Developer Intern",
                            "company": "CloudRemote",
                            "location": "Remote, India",
                            "snippet": "TypeScript, Node.js. Fully remote 6-month internship.",
                            "salary": None,
                            "type": "Internship",
                            "source": "jooble",
                            "link": "https://example.com/fs2",
                        },
                        {
                            "id": "fs3",
                            "title": "Senior Principal Engineer",
                            "company": "OldTech",
                            "location": "Pune",
                            "snippet": "Requires 11+ years of experience.",
                            "salary": "40 LPA",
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
                "totalCount": 3,
                "jobs": [
                    {
                        "id": "s1",
                        "title": "SDE Intern — 2027 Batch",
                        "company": "ApexCloud",
                        "location": "Bangalore, India",
                        "snippet": "Python, Docker, AWS. Stipend ₹50,000/month.",
                        "salary": "₹50,000 / month",
                        "type": "Internship",
                        "source": "jooble",
                        "link": "https://example.com/s1",
                    },
                    {
                        "id": "s2",
                        "title": "Remote Software Engineering Intern",
                        "company": "DistroLabs",
                        "location": "Remote, India",
                        "snippet": "Go, PostgreSQL. Work from home internship.",
                        "salary": "₹25,000 / month",
                        "type": "Internship",
                        "source": "jooble",
                        "link": "https://example.com/s2",
                    },
                    {
                        "id": "s3",
                        "title": "Graduate Software Engineer",
                        "company": "FinCore",
                        "location": "Hyderabad, India",
                        "snippet": "Entry-level SDE for 2027 graduates.",
                        "salary": "12 LPA",
                        "type": "Full-Time",
                        "source": "jooble",
                        "link": "https://example.com/s3",
                    },
                ],
            },
        )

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
    monkeypatch.setenv("JOOBLE_API_KEY", "jooble_phase2_offline_key")
    get_settings.cache_clear()

    mock_llm = _ScriptedLLM(
        [
            # Workflow 1: Fresh SDE internship search
            _decision(
                "call_tool",
                "Search live SDE internships.",
                tool_name="search_live_jobs",
                arguments={"keywords": "SDE internship 2027", "location": "India", "exclude_experienced": True},
            ),
            _decision(
                "final_answer",
                "Summarize SDE results.",
                final_answer="Found 3 graduate-suitable SDE openings: ApexCloud, DistroLabs, and FinCore.",
            ),
            # Workflow 2: Full-stack internship search
            _decision(
                "call_tool",
                "Search live full-stack internships.",
                tool_name="search_live_jobs",
                arguments={"keywords": "full-stack internship 2027", "location": "India", "exclude_experienced": True},
            ),
            _decision(
                "final_answer",
                "Summarize full-stack results.",
                final_answer="Found 2 full-stack internships: WebCraft and CloudRemote (senior role excluded).",
            ),
            # Workflow 9: Show saved opportunities
            _decision(
                "call_tool",
                "Query saved opportunities from PostgreSQL.",
                tool_name="list_saved_opportunities",
                arguments={},
            ),
            _decision(
                "final_answer",
                "Report saved opportunities.",
                final_answer="You have 1 saved opportunity: CloudRemote — Remote Full-Stack Developer Intern.",
            ),
            # Workflow 10: Application status update
            _decision(
                "call_tool",
                "Update application status to Applied.",
                tool_name="upsert_application",
                arguments={"company": "WebCraft", "role": "Full-Stack Intern (2027)", "status": "Applied"},
            ),
            _decision(
                "final_answer",
                "Confirm application saved.",
                final_answer="Tracked your WebCraft Full-Stack Intern application with status Applied.",
            ),
            # Workflow 12: Graceful LLM failure (daily quota!) after successful tool execution
            _decision(
                "call_tool",
                "Search live SDE internships.",
                tool_name="search_live_jobs",
                arguments={"keywords": "SDE internship 2027", "location": "India"},
            ),
            LLMRateLimitError("Groq daily token quota reached.", is_daily_quota=True),
        ]
    )

    app.dependency_overrides[get_chat_llm_client] = lambda: mock_llm
    try:
        # 1. Fresh SDE internship search
        r1 = client.post("/api/chat", json={"message": "Find SDE internships for 2027 graduates."})
        assert r1.status_code == 200
        b1 = r1.json()
        conv_id = b1["conversation_id"]
        assert b1["status"] == "completed"
        assert len(b1["jobs"]) == 3

        # 3. Stipend filtering (monthly stipend > 30k vs annual 12 LPA)
        r3 = client.post("/api/chat", json={"conversation_id": conv_id, "message": "Which of these offer a monthly stipend above ₹30,000?"})
        assert r3.status_code == 200
        b3 = r3.json()
        assert b3["tools_used"] == ["filter_recent_jobs"]
        assert len(b3["jobs"]) == 1
        assert b3["jobs"][0]["company"] == "ApexCloud"
        assert "Annual salary listings" in b3["reply"]

        # 4. Location filtering (Bangalore)
        r4 = client.post("/api/chat", json={"conversation_id": conv_id, "message": "Which of these are in Bangalore?"})
        assert r4.status_code == 200
        b4 = r4.json()
        assert b4["tools_used"] == ["filter_recent_jobs"]
        assert len(b4["jobs"]) == 1
        assert b4["jobs"][0]["company"] == "ApexCloud"

        # 5. Remote-only filtering
        r5 = client.post("/api/chat", json={"conversation_id": conv_id, "message": "Which of these are remote?"})
        assert r5.status_code == 200
        b5 = r5.json()
        assert b5["tools_used"] == ["filter_recent_jobs"]
        assert len(b5["jobs"]) == 1
        assert b5["jobs"][0]["company"] == "DistroLabs"

        # 6. Electrical Engineering eligibility
        r6 = client.post("/api/chat", json={"conversation_id": conv_id, "message": "Which of these accept Electrical Engineering students?"})
        assert r6.status_code == 200
        assert r6.json()["eligibility"]["verdict"] == "unknown"

        # 2. Full-stack internship search
        r2 = client.post("/api/chat", json={"conversation_id": conv_id, "message": "Find full-stack internships suitable for 2027 graduates."})
        assert r2.status_code == 200
        assert len(r2.json()["jobs"]) == 2

        # 7. Comparison of previous results
        r7 = client.post("/api/chat", json={"conversation_id": conv_id, "message": "Compare the opportunities found earlier."})
        assert r7.status_code == 200
        assert "WebCraft" in r7.json()["reply"] and "CloudRemote" in r7.json()["reply"]

        # 8. Save the second opportunity (CloudRemote)
        r8 = client.post("/api/chat", json={"conversation_id": conv_id, "message": "Save the second opportunity."})
        assert r8.status_code == 200
        assert r8.json()["saved_opportunities"][0]["company"] == "CloudRemote"

        # 9. Show saved opportunities
        r9 = client.post("/api/chat", json={"conversation_id": conv_id, "message": "Show my saved opportunities."})
        assert r9.status_code == 200
        assert len(r9.json()["saved_opportunities"]) == 1
        assert r9.json()["saved_opportunities"][0]["company"] == "CloudRemote"

        # 10. Application status updates
        r10 = client.post("/api/chat", json={"conversation_id": conv_id, "message": "Mark WebCraft Full-Stack Intern as Applied."})
        assert r10.status_code == 200
        assert r10.json()["applications"][0]["status"] == "Applied"

        # 11. Browser refresh & conversation recovery
        reloaded = client.get(f"/api/chat/{conv_id}")
        assert reloaded.status_code == 200
        assert len(reloaded.json()["messages"]) == 20
        r11 = client.post("/api/chat", json={"conversation_id": conv_id, "message": "Which of these are remote?"})
        assert r11.status_code == 200
        assert r11.json()["jobs"][0]["company"] == "CloudRemote"

        # 12. Graceful LLM daily-quota failure after successful tool execution
        r12 = client.post("/api/chat", json={"conversation_id": conv_id, "message": "Find SDE internships again."})
        assert r12.status_code == 200
        b12 = r12.json()
        assert b12["status"] == "completed"
        assert len(b12["jobs"]) == 3
        assert any("LLM_DAILY_QUOTA_ERROR" in e for e in b12["errors"])

        # Verify persisted Run History & Inspector observability telemetry (Task 3)
        runs_resp = client.get("/api/agent/runs?limit=50")
        assert runs_resp.status_code == 200
        runs_list = runs_resp.json()
        assert any(r["run_id"] == "legacy-run-0001" for r in runs_list)

        # Inspect Workflow 1 run detail (LLM mode with tokens + tool duration)
        d1 = client.get(f"/api/agent/runs/{b1['run_id']}").json()
        obs1 = d1["observability"]
        assert obs1["conversation_id"] == conv_id
        assert obs1["provider"] == "groq"
        assert obs1["model"] == "openai/gpt-oss-120b"
        assert obs1["llm_call_count"] == 2
        assert obs1["prompt_tokens"] == 840
        assert obs1["completion_tokens"] == 170
        assert obs1["total_tokens"] == 1010
        assert obs1["selected_tools"] == ["search_live_jobs"]
        assert obs1["total_duration_ms"] >= 0
        assert obs1["deterministic_fallback_used"] is False
        assert isinstance(d1["execution_trace"][0]["duration_ms"], float)

        # Inspect Workflow 12 run detail (LLM with deterministic fallback preserved results)
        d12 = client.get(f"/api/agent/runs/{b12['run_id']}").json()
        obs12 = d12["observability"]
        assert obs12["deterministic_fallback_used"] is True
        assert obs12["execution_mode"] == "llm_with_fallback"
        assert obs12["error_classification"] == "daily_quota_exceeded"
        assert obs12["selected_tools"] == ["search_live_jobs"]

        # Inspect legacy run detail (graceful fallback when run_metadata is NULL)
        d_legacy = client.get("/api/agent/runs/legacy-run-0001").json()
        assert d_legacy["observability"]["execution_mode"] == "legacy"
    finally:
        app.dependency_overrides.pop(get_chat_llm_client, None)
        get_settings.cache_clear()
