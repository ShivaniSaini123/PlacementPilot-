"""Comprehensive offline tests for multi-provider search, generic branch eligibility,
persistent cross-conversation search history, saved opportunities, and Groq quota independence.
"""

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.routes.chat import get_chat_llm_client
from app.core.config import get_settings
from app.database.placement_models import (
    ApplicationRecord,
    ApplicationStatus,
    DiscoveredOpportunityRecord,
    JobSearchRunRecord,
)
from app.main import app
from app.models.llm_base import BaseLLMClient, LLMResponse
from app.tools.eligibility_engine import (
    evaluate_comprehensive_eligibility,
    extract_branch_from_query,
    normalize_branch_name,
)
from app.tools.job_enrichment import enrich_job_dict, extract_work_mode
from app.tools.job_search_tool import (
    BaseJobProvider,
    JoobleJobSearchTool,
    MultiProviderJobSearchService,
    RemotiveJobProvider,
)
from app.agents.exceptions import ToolExecutionError

client = TestClient(app)


class _FakeProvider(BaseJobProvider):
    def __init__(
        self,
        name: str,
        jobs: Optional[List[Dict[str, Any]]] = None,
        error: Optional[str] = None,
    ) -> None:
        self.provider_name = name
        self._jobs = jobs or []
        self._error = error

    def fetch_jobs(
        self,
        *,
        keywords: str,
        location: str,
        page: int = 1,
        result_on_page: int = 10,
        salary: Optional[int] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        if self._error:
            raise ToolExecutionError(self._error)
        return [enrich_job_dict(j) for j in self._jobs], len(self._jobs)


class _ScriptedLLM(BaseLLMClient):
    provider = "mock"

    def __init__(self, script: List[str]) -> None:
        self._script = list(script)

    def generate(
        self,
        system_prompt: str,
        user_message: str,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        assert self._script, "Unexpected LLM call!"
        return LLMResponse(
            content=self._script.pop(0),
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


# ---------------------------------------------------------------------------
# 1. Multi-provider aggregation, cross-source deduplication, non-software exclusion, & Remotive
# ---------------------------------------------------------------------------


def test_multi_provider_search_deduplicates_across_aggregators_and_handles_partial_provider_failure() -> None:
    p_jooble = _FakeProvider(
        "Jooble",
        jobs=[
            {
                "title": "Full-Stack Intern",
                "company": "Acme Labs",
                "location": "Bangalore, India",
                "description": "React, Node.js, MongoDB internship for 2027 graduates.",
                "salary": "₹35,000 / month",
                "employment_type": "Internship",
                "source": "Jooble",
                "provider": "Jooble",
                "url": "https://acme.example.com/jobs/1?utm_source=jooble",
            },
            {
                "title": "Telecaller BPO Executive",
                "company": "CallCenterCo",
                "location": "Delhi",
                "description": "Outbound voice process sales executive.",
                "source": "Jooble",
                "provider": "Jooble",
                "url": "https://callcenter.example.com/1",
            },
            {
                "title": "Senior Staff Software Engineer",
                "company": "OldBank",
                "location": "Mumbai",
                "description": "Requires 10+ years of Java experience.",
                "source": "Jooble",
                "provider": "Jooble",
                "url": "https://oldbank.example.com/sr",
            },
        ],
    )
    p_remotive = _FakeProvider(
        "Remotive",
        jobs=[
            {
                # Duplicate from another aggregator
                "title": "Full-Stack Intern",
                "company": "Acme Labs",
                "location": "Bangalore, India",
                "description": "Short duplicate copy.",
                "source": "Remotive",
                "provider": "Remotive",
                "url": "https://remotive.example.com/mirror/1",
            },
            {
                "title": "Remote Backend Intern",
                "company": "CloudPipe",
                "location": "Remote, India",
                "description": "Python, FastAPI, React, Node.js, MongoDB remote internship.",
                "salary": None,
                "employment_type": "Internship",
                "source": "Remotive",
                "provider": "Remotive",
                "url": "https://cloudpipe.example.com/backend-intern",
            },
        ],
    )
    p_broken = _FakeProvider("BrokenSource", error="Provider temporarily unavailable")

    svc = MultiProviderJobSearchService([p_jooble, p_remotive, p_broken])
    payload = svc.search(
        keywords="full-stack backend internship 2027",
        location="India",
        skills=["React", "Node.js", "MongoDB"],
    )

    assert payload.providers_queried == ["Jooble", "Remotive", "BrokenSource"]
    assert "BrokenSource" in payload.provider_errors
    assert payload.duplicates_removed == 1
    assert payload.filtered_out_experienced_count == 1
    assert payload.filtered_out_non_software_count == 1
    assert payload.returned_count == 2
    assert {j.company for j in payload.jobs} == {"Acme Labs", "CloudPipe"}
    # Unknown compensation stays "Not disclosed"
    cloud_job = next(j for j in payload.jobs if j.company == "CloudPipe")
    assert cloud_job.compensation_display == "Not disclosed"
    assert cloud_job.work_mode == "Remote"
    assert cloud_job.branch_cgpa_eligibility == "Not specified (Unverified)"


def test_remotive_provider_normalizes_remote_jobs_offline() -> None:
    transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            json={
                "job-count": 1,
                "jobs": [
                    {
                        "id": 77,
                        "title": "Backend Developer Intern",
                        "company_name": "RemoteStart",
                        "candidate_required_location": "Worldwide",
                        "description": "<p>Build <b>Node.js</b> &amp; MongoDB APIs.</p>",
                        "salary": "",
                        "job_type": "internship",
                        "url": "https://remotive.com/remote-jobs/77",
                        "publication_date": "2026-12-09T09:00:00Z",
                    }
                ],
            },
        )
    )
    provider = RemotiveJobProvider(transport=transport)
    jobs, total = provider.fetch_jobs(keywords="backend intern", location="Remote")
    assert total == 1
    assert len(jobs) == 1
    assert jobs[0]["company"] == "RemoteStart"
    assert jobs[0]["work_mode"] == "Remote"
    assert "Node.js" in jobs[0]["technologies"]
    assert jobs[0]["compensation_display"] == "Not disclosed"


def test_work_mode_detection_covers_remote_hybrid_onsite_and_unknown() -> None:
    assert extract_work_mode("SDE Intern", "Remote, India", "") == "Remote"
    assert extract_work_mode("SDE Intern", "Bengaluru (Hybrid)", "") == "Hybrid"
    assert extract_work_mode("SDE Intern", "Pune", "Work from office 5 days") == "Onsite"
    assert extract_work_mode("SDE Intern", "Mumbai", "Great team") == "Not specified"


# ---------------------------------------------------------------------------
# 2. Generic Branch & Eligibility Engine (All branches, circuital, exclusions, 4 verdicts)
# ---------------------------------------------------------------------------


def test_generic_branch_eligibility_engine_rules_and_truthfulness() -> None:
    # Normalization across arbitrary engineering & non-engineering branches
    assert normalize_branch_name("CSE") == "computer science"
    assert normalize_branch_name("ECE") == "electronics and communication"
    assert normalize_branch_name("EE") == "electrical engineering"
    assert normalize_branch_name("MECH") == "mechanical engineering"
    assert normalize_branch_name("Civil") == "civil engineering"
    assert normalize_branch_name("Chem") == "chemical engineering"
    assert normalize_branch_name("Biotech") == "biotechnology"

    # 1. Single exclusive branch vs multiple branches wording
    only_cse_fail = evaluate_comprehensive_eligibility(
        student_branch="EE",
        student_cgpa=8.5,
        active_backlogs=0,
        required_min_cgpa=7.0,
        eligible_branches=["CSE"],
        max_allowed_backlogs=0,
        criteria_source="Campus Notice #101",
    )
    assert only_cse_fail["verdict"] == "not_eligible"
    assert "only 'CSE' is allowed" in only_cse_fail["rejection_reasons"][0]
    assert only_cse_fail["criteria_source"] == "Campus Notice #101"

    # 2. Circuital branches accept EE/ECE/CSE/IT and reject Mechanical/Civil
    circ_ee = evaluate_comprehensive_eligibility(
        student_branch="Electrical Engineering",
        student_cgpa=8.29,
        active_backlogs=0,
        required_min_cgpa=7.5,
        circuital_only=True,
        max_allowed_backlogs=0,
        criteria_source="Circuital Drive Notice",
    )
    assert circ_ee["verdict"] == "eligible"

    circ_mech = evaluate_comprehensive_eligibility(
        student_branch="Mechanical Engineering",
        student_cgpa=9.1,
        active_backlogs=0,
        required_min_cgpa=7.5,
        circuital_only=True,
        max_allowed_backlogs=0,
        criteria_source="Circuital Drive Notice",
    )
    assert circ_mech["verdict"] == "not_eligible"

    # 3. All engineering branches with explicit exclusion (Chemical allowed, Civil excluded)
    all_eng_chem = evaluate_comprehensive_eligibility(
        student_branch="Chemical Engineering",
        student_cgpa=8.0,
        active_backlogs=0,
        required_min_cgpa=7.0,
        all_engineering_branches=True,
        excluded_branches=["Civil Engineering"],
        max_allowed_backlogs=0,
        criteria_source="Open Engineering Drive",
    )
    assert all_eng_chem["verdict"] == "eligible"

    all_eng_civil_excluded = evaluate_comprehensive_eligibility(
        student_branch="Civil",
        student_cgpa=9.2,
        active_backlogs=0,
        required_min_cgpa=7.0,
        all_engineering_branches=True,
        excluded_branches=["Civil Engineering"],
        max_allowed_backlogs=0,
        criteria_source="Open Engineering Drive",
    )
    assert all_eng_civil_excluded["verdict"] == "not_eligible"
    assert "explicitly excluded" in all_eng_civil_excluded["rejection_reasons"][0]

    # 4. Never infer branch eligibility from B.Tech alone -> conditionally_eligible (degree passed, branch missing)
    btech_only = evaluate_comprehensive_eligibility(
        student_branch="Mechanical Engineering",
        student_degree="B.Tech",
        eligible_degrees=["B.Tech", "B.E."],
        criteria_source="Unstructured Notice",
    )
    assert btech_only["verdict"] == "conditionally_eligible"
    assert btech_only["eligible"] is None
    assert any("B.Tech/B.E. alone" in m for m in btech_only["missing_information"])

    # 5. Completely unverified criteria -> unknown
    unknown_ev = evaluate_comprehensive_eligibility(student_branch="ECE")
    assert unknown_ev["verdict"] == "unknown"
    assert unknown_ev["eligible"] is None

    # 6. Branch extraction from arbitrary natural-language questions
    assert extract_branch_from_query("Which of these accept ECE students?") == "Electronics and Communication"
    assert extract_branch_from_query("Can a Mechanical Engineering student apply?") == "Mechanical Engineering"
    assert extract_branch_from_query("Are Civil students eligible?") == "Civil Engineering"


# ---------------------------------------------------------------------------
# 3. Cross-Conversation Search History, Saved Independence & Groq Quota Independence
# ---------------------------------------------------------------------------


def test_cross_conversation_history_saved_independence_and_groq_offline_mode(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
) -> None:
    """Verify persistent search history across conversations, saved job independence,
    pagination, and full deterministic operation when GROQ_API_KEY is unset.
    """
    # Seed profile & one application
    assert client.put(
        "/api/profile",
        json={
            "full_name": "Campus Student",
            "degree": "B.Tech",
            "branch": "Electrical Engineering",
            "graduation_year": 2027,
            "cgpa": 8.29,
            "active_backlogs": 0,
        },
    ).status_code == 200
    isolated_test_db.add(
        ApplicationRecord(
            company="Stripe",
            role="Backend Intern",
            status=ApplicationStatus.INTERVIEW.value,
            deadline="2027-03-01",
        )
    )

    # Seed a yesterday search run in an older conversation to verify "found yesterday" + cross-conversation retrieval
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    old_run = JobSearchRunRecord(
        search_id=str(uuid4()),
        conversation_id="old-conv-001",
        run_id="old-run-001",
        query="Find SDE internships in Bangalore",
        filters={"keywords": "SDE internship", "location": "Bangalore"},
        provider="Jooble",
        total_retrieved=3,
        unique_count=3,
        relevant_count=2,
        duration_ms=210.0,
        created_at=yesterday,
    )
    isolated_test_db.add(old_run)
    isolated_test_db.flush()
    isolated_test_db.add_all(
        [
            DiscoveredOpportunityRecord(
                search_run_pk=old_run.id,
                opportunity_key="opp-key-alpha-1",
                conversation_id="old-conv-001",
                title="SDE Intern — React & Node.js",
                company="AlphaCloud",
                location="Bangalore, India",
                work_mode="Hybrid",
                role_type="Internship",
                experience_level="entry_or_internship",
                experience_requirement="Internship / Entry-Level",
                salary="₹42,000 / month",
                compensation_type="stipend",
                compensation_period="monthly",
                monthly_inr_max=42000.0,
                compensation_display="₹42,000 / month (Stipend)",
                technologies=["React", "Node.js", "PostgreSQL"],
                description="Build React and Node.js dashboards for 2027 graduates.",
                eligibility_evidence={
                    "eligibility_verified": False,
                    "graduation_year_eligibility": "Mentions 2027 batch (Unverified)",
                    "branch_cgpa_eligibility": "Not specified (Unverified)",
                },
                link_status="valid",
                relevance_score=18.5,
                source="Jooble",
                provider="Jooble",
                url="https://alphacloud.example.com/sde-intern",
                retrieved_at=yesterday,
            ),
            DiscoveredOpportunityRecord(
                search_run_pk=old_run.id,
                opportunity_key="opp-key-beta-2",
                conversation_id="old-conv-001",
                title="Remote Python Backend Intern",
                company="BetaData",
                location="Remote, India",
                work_mode="Remote",
                role_type="Internship",
                experience_level="entry_or_internship",
                experience_requirement="Internship / Entry-Level",
                salary=None,
                compensation_type="unknown",
                compensation_period="unknown",
                compensation_display="Not disclosed",
                technologies=["Python", "FastAPI"],
                description="Remote Python backend engineering internship.",
                eligibility_evidence={"eligibility_verified": False},
                link_status="valid",
                relevance_score=15.0,
                source="Remotive",
                provider="Remotive",
                url="https://betadata.example.com/backend",
                retrieved_at=yesterday,
            ),
        ]
    )
    isolated_test_db.commit()

    # Disable Groq completely (simulate quota exhaustion / unavailable LLM)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("JOOBLE_API_KEY", raising=False)
    get_settings.cache_clear()

    try:
        # 1. Cross-conversation search history works with ZERO Groq!
        r_yest = client.post("/api/chat", json={"message": "Show jobs I found yesterday."})
        assert r_yest.status_code == 200
        b_yest = r_yest.json()
        conv_id = b_yest["conversation_id"]
        assert b_yest["status"] == "completed"
        assert "search_job_history" in b_yest["tools_used"]
        assert len(b_yest["jobs"]) == 2
        assert "AlphaCloud" in b_yest["reply"]

        # 2. Follow-up skill filter on retrieved history works with ZERO Groq!
        r_react = client.post(
            "/api/chat",
            json={"conversation_id": conv_id, "message": "Show jobs that require React."},
        )
        assert r_react.status_code == 200
        assert len(r_react.json()["jobs"]) == 1
        assert r_react.json()["jobs"][0]["company"] == "AlphaCloud"

        # 3. Arbitrary branch eligibility check (ECE) does NOT mutate saved EE profile!
        r_ece = client.post(
            "/api/chat",
            json={"conversation_id": conv_id, "message": "Which of these accept ECE students?"},
        )
        assert r_ece.status_code == 200
        assert r_ece.json()["eligibility"]["verdict"] == "unknown"
        assert "Electronics and Communication" in r_ece.json()["reply"]
        # Confirm saved profile is still Electrical Engineering!
        assert client.get("/api/profile").json()["branch"] == "Electrical Engineering"

        # 4. Save opportunity by ordinal & confirm it persists even if conversation is deleted!
        r_save = client.post(
            "/api/chat",
            json={"conversation_id": conv_id, "message": "Save the first opportunity."},
        )
        assert r_save.status_code == 200
        assert r_save.json()["saved_opportunities"][0]["company"] == "AlphaCloud"

        # Delete the conversation -> saved opportunity MUST still exist!
        assert client.delete(f"/api/chat/{conv_id}").status_code == 200

        # 5. Saved opportunities, profile, applications, and placement status ALL work with ZERO Groq!
        r_saved = client.post("/api/chat", json={"message": "Show all my saved internships."})
        assert r_saved.status_code == 200
        assert r_saved.json()["status"] == "completed"
        assert r_saved.json()["saved_opportunities"][0]["company"] == "AlphaCloud"

        r_prof = client.post("/api/chat", json={"message": "Show my profile."})
        assert r_prof.status_code == 200
        assert "8.29" in r_prof.json()["reply"]

        r_apps = client.post("/api/chat", json={"message": "Show my application status."})
        assert r_apps.status_code == 200
        assert "Stripe" in r_apps.json()["reply"]

        r_status = client.post("/api/chat", json={"message": "Show me the current placement status."})
        assert r_status.status_code == 200
        assert r_status.json()["placement_status"]["saved_opportunities_count"] == 1
        assert r_status.json()["placement_status"]["total_applications"] == 1

        # 6. Two-step safe removal of saved opportunity (asks confirmation -> deletes on confirm)
        r_rem_ask = client.post("/api/chat", json={"message": "Remove saved opportunity AlphaCloud"})
        assert r_rem_ask.status_code == 200
        assert "confirm removal" in r_rem_ask.json()["reply"].lower()
        assert client.get("/api/saved-opportunities").json()["total"] == 1

        r_rem_confirm = client.post("/api/chat", json={"message": "Confirm remove saved opportunity AlphaCloud"})
        assert r_rem_confirm.status_code == 200
        assert "Removed saved opportunity" in r_rem_confirm.json()["reply"]
        assert client.get("/api/saved-opportunities").json()["total"] == 0

        # 7. Dedicated REST APIs for Search History, Discovered Jobs & Saved Opportunities + Pagination
        hist_api = client.get("/api/jobs/history?page=1&page_size=1")
        assert hist_api.status_code == 200
        assert hist_api.json()["total"] == 1
        assert hist_api.json()["items"][0]["provider"] == "Jooble"

        disc_api = client.get("/api/jobs/discovered?location=Bangalore&page=1&page_size=1")
        assert disc_api.status_code == 200
        assert disc_api.json()["total"] == 1
        assert disc_api.json()["items"][0]["company"] == "AlphaCloud"

        # Direct POST + DELETE on /api/saved-opportunities (LLM-independent)
        post_saved = client.post(
            "/api/saved-opportunities",
            json={
                "title": "Backend SDE Intern",
                "company": "BetaData",
                "location": "Remote, India",
                "salary": "₹38,000 / month",
                "url": "https://betadata.example.com/backend",
            },
        )
        assert post_saved.status_code == 200
        assert post_saved.json()["created"] is True
        saved_id = post_saved.json()["opportunity"]["id"]

        # Duplicate save prevented
        dup_saved = client.post(
            "/api/saved-opportunities",
            json={
                "title": "Backend SDE Intern",
                "company": "BetaData",
                "url": "https://betadata.example.com/backend?utm_source=test",
            },
        )
        assert dup_saved.status_code == 200
        assert dup_saved.json()["created"] is False

        assert client.delete(f"/api/saved-opportunities/{saved_id}").status_code == 200
        assert client.get("/api/saved-opportunities").json()["total"] == 0

        # 8. Open-ended new search when Groq is unavailable fails cleanly without fabricating jobs
        r_new = client.post("/api/chat", json={"message": "Find SDE internships in India for 2027 graduates."})
        assert r_new.status_code == 200
        assert r_new.json()["jobs"] == []
        assert "GROQ_API_KEY" in r_new.json()["reply"] or r_new.json()["status"] == "failed"
    finally:
        get_settings.cache_clear()


def test_live_search_persists_into_search_history_and_marks_previously_discovered(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
) -> None:
    """Running a live search in Conv 1 persists to PostgreSQL and shows up in Conv 2 history."""
    def jooble_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "totalCount": 2,
                "jobs": [
                    {
                        "id": "p1",
                        "title": "SDE Intern 2027",
                        "company": "PersistCorp",
                        "location": "Bangalore",
                        "snippet": "Python, Docker, PostgreSQL internship.",
                        "salary": "₹40,000 / month",
                        "type": "Internship",
                        "source": "Jooble",
                        "link": "https://persistcorp.example.com/intern",
                    }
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
    monkeypatch.setenv("JOOBLE_API_KEY", "jooble_persist_test_key")
    get_settings.cache_clear()

    mock_llm = _ScriptedLLM(
        [
            _decision(
                "call_tool",
                "Search live SDE internships.",
                tool_name="search_live_jobs",
                arguments={"keywords": "SDE intern 2027", "location": "Bangalore"},
            ),
            _decision(
                "final_answer",
                "Summarize live listing.",
                final_answer="Found PersistCorp SDE Intern 2027 in Bangalore.",
            ),
        ]
    )
    app.dependency_overrides[get_chat_llm_client] = lambda: mock_llm
    try:
        # Conversation 1 performs live search
        r1 = client.post("/api/chat", json={"message": "Find SDE internships in Bangalore."})
        assert r1.status_code == 200
        assert r1.json()["jobs"][0]["discovery_status"] == "new"

        # Brand new Conversation 2 (different conversation_id!) retrieves it from PostgreSQL history
        r2 = client.post("/api/chat", json={"message": "Show jobs from my previous conversations."})
        assert r2.status_code == 200
        assert "search_job_history" in r2.json()["tools_used"]
        assert len(r2.json()["jobs"]) == 1
        assert r2.json()["jobs"][0]["company"] == "PersistCorp"
        assert r2.json()["jobs"][0]["discovery_status"] == "previously_discovered"
    finally:
        app.dependency_overrides.pop(get_chat_llm_client, None)
        get_settings.cache_clear()
