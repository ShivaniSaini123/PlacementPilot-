"""Batch 4 regression tests for application tracking reliability and chat transaction persistence."""

import json
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.agents.exceptions import ToolExecutionError
from app.api.deps import AuthContext
from app.api.routes.chat import get_chat_llm_client
from app.api.routes.notices import ApplicationCreateRequest, create_or_update_application_memory
from app.core.security import create_access_token, hash_password
from app.database.agent_run import AgentRun
from app.database.auth_models import (
    InstitutionMembershipRecord,
    InstitutionRecord,
    InstitutionRole,
    InstitutionStatus,
    MembershipStatus,
    UserRecord,
)
from app.database.base import Base
from app.database.notice_models import ApplicationStatusEventRecord
from app.database.placement_models import (
    ApplicationRecord,
    ApplicationStatus,
    ChatMessageRecord,
    ConversationRecord,
    StudentProfileRecord,
)
from app.main import app
from app.models.llm_base import BaseLLMClient, LLMResponse
from app.tools.base import ToolResult
from app.tools.database_tools import UpsertApplicationTool


class _ScriptedLLM(BaseLLMClient):
    provider = "mock"

    def __init__(self, script: List[Union[str, Exception]]) -> None:
        self._script = list(script)

    def generate(
        self,
        system_prompt: str,
        user_message: str,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        assert self._script, "Scripted LLM ran out of responses"
        nxt = self._script.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return LLMResponse(
            content=nxt,
            model="mock-model",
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


def _seed_inst(db: Session, name: str, code: str) -> InstitutionRecord:
    inst = InstitutionRecord(
        institution_id=str(uuid4()),
        institution_name=name,
        institution_code=code,
        email_domain=f"{code.lower()}.edu",
        status=InstitutionStatus.ACTIVE.value,
        is_legacy=False,
    )
    db.add(inst)
    db.flush()
    return inst


def _seed_user(db: Session, inst: InstitutionRecord, email: str, name: str, role: str) -> Dict[str, Any]:
    user = UserRecord(
        user_id=str(uuid4()),
        email=email,
        full_name=name,
        password_hash=hash_password("StrongPass123!"),
        is_active=True,
        is_email_verified=True,
    )
    db.add(user)
    db.flush()
    membership = InstitutionMembershipRecord(
        user_id=user.id,
        institution_id=inst.id,
        role=role,
        membership_status=MembershipStatus.ACTIVE.value,
    )
    db.add(membership)
    db.flush()
    if role == InstitutionRole.STUDENT.value:
        db.add(
            StudentProfileRecord(
                profile_key=f"user:{user.user_id}",
                user_id=user.id,
                institution_id=inst.id,
                full_name=name,
                degree="B.Tech",
                branch="Electrical Engineering",
                graduation_year=2027,
                cgpa=8.2,
                active_backlogs=0,
                is_completed=True,
            )
        )
    db.commit()
    token, _ = create_access_token(
        user_uuid=user.user_id,
        user_pk=user.id,
        institution_pk=inst.id,
        institution_uuid=inst.institution_id,
        role=role,
    )
    return {
        "user": user,
        "institution": inst,
        "membership": membership,
        "headers": {"Authorization": f"Bearer {token}"},
    }


# ---------------------------------------------------------------------------
# Part A — Application Tracking Reliability Tests
# ---------------------------------------------------------------------------


def test_duplicate_application_deduplication_whitespace_and_notice_scope(
    isolated_test_db: Session,
) -> None:
    client = TestClient(app)

    # Whitespace-only company or role rejected cleanly
    assert client.post("/api/applications", json={"company": "   ", "role": "SDE Intern"}).status_code == 422
    assert client.post("/api/applications", json={"company": "Northstar", "role": "   "}).status_code == 422

    # First submission with extra whitespace normalizes cleanly
    r1 = client.post(
        "/api/applications",
        json={"company": "  Northstar   Labs ", "role": " Software   Intern ", "status": "Applied"},
    )
    assert r1.status_code == 200
    assert r1.json()["created"] is True
    app_id = r1.json()["application"]["id"]
    assert r1.json()["application"]["company"] == "Northstar Labs"
    assert r1.json()["application"]["role"] == "Software Intern"

    # Case & whitespace variant updates in place (no duplicate row)
    r2 = client.post(
        "/api/applications",
        json={"company": "northstar labs", "role": "software intern", "status": "Assessment Scheduled"},
    )
    assert r2.status_code == 200
    assert r2.json()["created"] is False
    assert r2.json()["application"]["id"] == app_id
    assert isolated_test_db.query(ApplicationRecord).count() == 1

    # Notice-linked deduplication even if role text has minor variation
    up = client.post(
        "/api/notices/text",
        json={
            "title": "Apex Notice",
            "text": "Company: Apex Systems\nRole: Graduate Engineer\nEligible Branches: EE\nBatch: 2027\n",
        },
    )
    notice_id = up.json()["notice"]["notice_id"]
    rn1 = client.post(
        "/api/applications",
        json={"company": "Apex Systems", "role": "Graduate Engineer", "status": "Interested", "notice_id": notice_id},
    )
    assert rn1.status_code == 200 and rn1.json()["created"] is True
    rn2 = client.post(
        "/api/applications",
        json={"company": "Apex Systems", "role": "Graduate Software Engineer", "status": "Applied", "notice_id": notice_id},
    )
    assert rn2.status_code == 200
    assert rn2.json()["created"] is False
    assert rn2.json()["application"]["id"] == rn1.json()["application"]["id"]
    assert isolated_test_db.query(ApplicationRecord).count() == 2


def test_concurrent_application_submissions_create_single_record(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent_apps.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    setup_db = SessionLocal()
    inst = _seed_inst(setup_db, "App Race Univ", "AR-1")
    seeded = _seed_user(setup_db, inst, "stu@ar-1.edu", "Student", InstitutionRole.STUDENT.value)
    user_id = seeded["user"].id
    inst_id = inst.id
    membership_id = seeded["membership"].id
    setup_db.close()

    barrier = threading.Barrier(2)
    results = []
    errors = []

    def worker() -> None:
        db = SessionLocal()
        try:
            auth_ctx = AuthContext(
                user=db.get(UserRecord, user_id),
                institution=db.get(InstitutionRecord, inst_id),
                membership=db.get(InstitutionMembershipRecord, membership_id),
                role=InstitutionRole.STUDENT.value,
                session_id="race-app",
            )
            payload = ApplicationCreateRequest(
                company="ConcurrentCorp",
                role="Backend Intern",
                status=ApplicationStatus.APPLIED,
            )
            barrier.wait()
            res = create_or_update_application_memory(payload=payload, auth=auth_ctx, db=db)
            results.append(res)
        except Exception as exc:
            errors.append(exc)
        finally:
            db.close()

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert errors == []
    assert len(results) == 2
    assert sorted(r["created"] for r in results) == [False, True]
    assert results[0]["application"]["id"] == results[1]["application"]["id"]

    check_db = SessionLocal()
    assert check_db.query(ApplicationRecord).count() == 1
    check_db.close()


def test_application_status_transitions_reject_invalid_and_preserve_record(
    isolated_test_db: Session,
) -> None:
    client = TestClient(app)

    # Create Applied
    r = client.post(
        "/api/applications",
        json={"company": "StageCorp", "role": "SDE Intern", "status": "Applied"},
    )
    assert r.status_code == 200
    app_id = r.json()["application"]["id"]

    # Invalid jump: Applied -> Accepted before Offered/Offer
    r_jump = client.post(f"/api/applications/{app_id}/events", json={"status": "Accepted"})
    assert r_jump.status_code == 422
    assert client.get(f"/api/applications/{app_id}/timeline").json()["status"] == "Applied"

    # Idempotent same-status update allowed
    assert client.post(
        f"/api/applications/{app_id}/events",
        json={"status": "Applied", "notes": "Added confirmation number"},
    ).status_code == 200

    # Valid progression -> Offered -> Accepted
    assert client.post(f"/api/applications/{app_id}/events", json={"status": "Assessment Scheduled"}).status_code == 200
    assert client.post(f"/api/applications/{app_id}/events", json={"status": "Interview Scheduled"}).status_code == 200
    assert client.post(f"/api/applications/{app_id}/events", json={"status": "Offered"}).status_code == 200
    assert client.post(f"/api/applications/{app_id}/events", json={"status": "Accepted"}).status_code == 200

    # Terminal exit rejected via both event API and upsert API
    assert client.post(f"/api/applications/{app_id}/events", json={"status": "Applied"}).status_code == 422
    assert client.post(
        "/api/applications",
        json={"company": "StageCorp", "role": "SDE Intern", "status": "Rejected"},
    ).status_code == 422
    assert client.get(f"/api/applications/{app_id}/timeline").json()["status"] == "Accepted"

    # Also verify Rejected and Withdrawn terminal guards + UpsertApplicationTool alignment
    r_rej = client.post(
        "/api/applications",
        json={"company": "RejCorp", "role": "Backend Intern", "status": "Rejected"},
    )
    rej_id = r_rej.json()["application"]["id"]
    assert client.post(f"/api/applications/{rej_id}/events", json={"status": "Offered"}).status_code == 422

    r_wd = client.post(
        "/api/applications",
        json={"company": "WdCorp", "role": "Data Intern", "status": "Withdrawn"},
    )
    wd_id = r_wd.json()["application"]["id"]
    assert client.post(f"/api/applications/{wd_id}/events", json={"status": "Interview Scheduled"}).status_code == 422

    tool = UpsertApplicationTool(
        db=isolated_test_db,
        user_id=isolated_test_db.query(ApplicationRecord).filter_by(id=rej_id).first().user_id,
        institution_id=isolated_test_db.query(ApplicationRecord).filter_by(id=rej_id).first().institution_id,
    )
    with pytest.raises(ToolExecutionError, match="terminal status"):
        tool.run({"company": "RejCorp", "role": "Backend Intern", "status": "Interview"})
    assert isolated_test_db.get(ApplicationRecord, rej_id).status == "Rejected"


@pytest.mark.real_auth
def test_application_ownership_rbac_and_institution_isolation(isolated_test_db: Session) -> None:
    inst_a = _seed_inst(isolated_test_db, "Tenant Alpha", "T-ALPHA")
    inst_b = _seed_inst(isolated_test_db, "Tenant Beta", "T-BETA")
    stu_a1 = _seed_user(isolated_test_db, inst_a, "s1@t-alpha.edu", "A1", InstitutionRole.STUDENT.value)
    stu_a2 = _seed_user(isolated_test_db, inst_a, "s2@t-alpha.edu", "A2", InstitutionRole.STUDENT.value)
    off_a = _seed_user(isolated_test_db, inst_a, "o@t-alpha.edu", "OA", InstitutionRole.PLACEMENT_OFFICER.value)
    stu_b1 = _seed_user(isolated_test_db, inst_b, "s1@t-beta.edu", "B1", InstitutionRole.STUDENT.value)
    off_b = _seed_user(isolated_test_db, inst_b, "o@t-beta.edu", "OB", InstitutionRole.PLACEMENT_OFFICER.value)

    client = TestClient(app)
    r_create = client.post(
        "/api/applications",
        headers=stu_a1["headers"],
        json={"company": "PrivateCorp", "role": "SDE Intern", "status": "Applied"},
    )
    assert r_create.status_code == 200
    app_id = r_create.json()["application"]["id"]

    # Cross-student in same institution
    assert client.get("/api/applications", headers=stu_a2["headers"]).json()["total"] == 0
    assert client.get(f"/api/applications/{app_id}/timeline", headers=stu_a2["headers"]).status_code == 403
    assert client.post(
        f"/api/applications/{app_id}/events",
        headers=stu_a2["headers"],
        json={"status": "Interview Scheduled"},
    ).status_code == 403

    # Cross-institution student & officer
    assert client.get(f"/api/applications/{app_id}/timeline", headers=stu_b1["headers"]).status_code == 403
    assert client.get(f"/api/applications/{app_id}/timeline", headers=off_b["headers"]).status_code == 403
    assert client.get("/api/officer/applications", headers=off_b["headers"]).json()["total"] == 0

    # Same-institution officer can READ via officer endpoint, cannot mutate student's app, student blocked from officer endpoint
    assert client.get("/api/officer/applications", headers=off_a["headers"]).json()["total"] == 1
    assert client.post(
        f"/api/applications/{app_id}/events",
        headers=off_a["headers"],
        json={"status": "Rejected"},
    ).status_code == 403
    assert client.get("/api/officer/applications", headers=stu_a1["headers"]).status_code == 403


def test_application_db_failure_rolls_back_cleanly_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
) -> None:
    client = TestClient(app)
    orig_commit = Session.commit

    def fail_commit(self):
        raise OperationalError("INSERT", {}, Exception("simulated app DB failure"))

    # Failure on create
    monkeypatch.setattr(Session, "commit", fail_commit)
    try:
        r_fail = client.post(
            "/api/applications",
            json={"company": "GhostCorp", "role": "SDE Intern", "status": "Applied"},
        )
    finally:
        monkeypatch.setattr(Session, "commit", orig_commit)
    assert r_fail.status_code == 503
    assert isolated_test_db.query(ApplicationRecord).count() == 0
    assert isolated_test_db.query(ApplicationStatusEventRecord).count() == 0

    # Session recovered — create succeeds
    r_ok = client.post(
        "/api/applications",
        json={"company": "ValidCorp", "role": "SDE Intern", "status": "Applied"},
    )
    assert r_ok.status_code == 200
    app_id = r_ok.json()["application"]["id"]

    # Failure on event append rolls back status & event atomically
    monkeypatch.setattr(Session, "commit", fail_commit)
    try:
        r_ev_fail = client.post(
            f"/api/applications/{app_id}/events",
            json={"status": "Interview Scheduled", "round_name": "Tech 1"},
        )
    finally:
        monkeypatch.setattr(Session, "commit", orig_commit)
    assert r_ev_fail.status_code == 503
    tl = client.get(f"/api/applications/{app_id}/timeline").json()
    assert tl["status"] == "Applied"
    assert len(tl["events"]) == 1


# ---------------------------------------------------------------------------
# Part B — Chat Transaction Persistence Tests
# ---------------------------------------------------------------------------


def test_chat_succeeds_when_optional_search_history_persistence_fails_new_and_existing(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
) -> None:
    fake_job = {
        "title": "SDE Intern",
        "company": "HistoryFailCorp",
        "location": "Bengaluru",
        "url": "https://example.com/hf-sde",
        "source_provider": "Remotive",
    }

    class _FakeSearchTool:
        name = "search_live_jobs"

        def __init__(self, *args, **kwargs):
            pass

    def fake_registry(*args, **kwargs):
        from app.tools.base import BaseTool, ToolInput
        from app.tools.registry import ToolRegistry

        class _SearchInput(ToolInput):
            keywords: str
            location: str = "India"

        class _MockSearch(BaseTool):
            name = "search_live_jobs"
            description = "Mock live job search."
            input_schema = _SearchInput

            def execute(self, arguments):
                return ToolResult(
                    tool_name=self.name,
                    success=True,
                    data={
                        "keywords": arguments.keywords,
                        "location": arguments.location,
                        "jobs": [dict(fake_job)],
                        "source_provider": "Remotive",
                    },
                )

        reg = ToolRegistry()
        reg.register(_MockSearch())
        return reg

    def failing_persist_search_run(db, **kwargs):
        # Touch DB inside savepoint before failing to prove savepoint rolls back cleanly
        db.add(
            ConversationRecord(
                user_id=kwargs.get("user_id"),
                institution_id=kwargs.get("institution_id"),
                conversation_id="bad-savepoint-row",
                title="Should roll back",
            )
        )
        raise OperationalError("INSERT", {}, Exception("simulated search history failure"))

    monkeypatch.setattr("app.api.routes.chat.create_default_tool_registry", fake_registry)
    monkeypatch.setattr("app.api.routes.chat.persist_search_run", failing_persist_search_run)

    llm_turn1 = _ScriptedLLM(
        [
            _decision(
                "call_tool",
                "Searching for SDE internships",
                tool_name="search_live_jobs",
                arguments={"keywords": "SDE intern", "location": "India"},
            ),
            _decision("finish", "Returning found job", final_answer="Found SDE Intern at HistoryFailCorp."),
        ]
    )
    app.dependency_overrides[get_chat_llm_client] = lambda: llm_turn1
    client = TestClient(app)
    try:
        # Turn 1: new conversation MUST persist cleanly despite search-history failure
        r1 = client.post("/api/chat", json={"message": "Find SDE internships in India"})
        assert r1.status_code == 200
        body1 = r1.json()
        conv_id = body1["conversation_id"]
        assert "HistoryFailCorp" in body1["reply"]
        assert len(body1["jobs"]) == 1
        assert isolated_test_db.query(ConversationRecord).filter_by(conversation_id=conv_id).count() == 1
        assert isolated_test_db.query(ConversationRecord).filter_by(conversation_id="bad-savepoint-row").count() == 0
        assert isolated_test_db.query(ChatMessageRecord).count() == 2
        assert isolated_test_db.query(AgentRun).count() == 1

        # Turn 2: existing conversation MUST also persist cleanly despite repeated search-history failure
        llm_turn2 = _ScriptedLLM(
            [
                _decision(
                    "call_tool",
                    "Searching again",
                    tool_name="search_live_jobs",
                    arguments={"keywords": "backend intern", "location": "India"},
                ),
                _decision("finish", "Done", final_answer="Found backend role at HistoryFailCorp."),
            ]
        )
        app.dependency_overrides[get_chat_llm_client] = lambda: llm_turn2
        r2 = client.post(
            "/api/chat",
            json={"conversation_id": conv_id, "message": "Find backend internships in India"},
        )
        assert r2.status_code == 200
        assert isolated_test_db.query(ChatMessageRecord).count() == 4
        assert isolated_test_db.query(ConversationRecord).filter_by(conversation_id="bad-savepoint-row").count() == 0
    finally:
        app.dependency_overrides.pop(get_chat_llm_client, None)


def test_chat_failed_message_persistence_rolls_back_without_orphan_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
) -> None:
    llm = _ScriptedLLM(
        [
            _decision("finish", "Answer 1", final_answer="First answer."),
            _decision("finish", "Answer 2", final_answer="Second answer."),
            _decision("finish", "Answer 3", final_answer="Third answer."),
        ]
    )
    app.dependency_overrides[get_chat_llm_client] = lambda: llm
    client = TestClient(app)
    orig_commit = Session.commit

    def fail_commit(self):
        raise OperationalError("INSERT", {}, Exception("simulated message commit failure"))

    try:
        # New conversation commit fails -> ZERO orphan ConversationRecord, ZERO ChatMessageRecord
        monkeypatch.setattr(Session, "commit", fail_commit)
        try:
            r_fail1 = client.post("/api/chat", json={"message": "Hello"})
        finally:
            monkeypatch.setattr(Session, "commit", orig_commit)
        assert r_fail1.status_code == 503
        assert isolated_test_db.query(ConversationRecord).count() == 0
        assert isolated_test_db.query(ChatMessageRecord).count() == 0

        # Session recovered -> new conversation commits atomically
        r_ok = client.post("/api/chat", json={"message": "Hello again"})
        assert r_ok.status_code == 200
        conv_id = r_ok.json()["conversation_id"]
        assert isolated_test_db.query(ConversationRecord).count() == 1
        assert isolated_test_db.query(ChatMessageRecord).count() == 2

        # Existing conversation commit fails -> still exactly 2 messages (no partial user-only message)
        monkeypatch.setattr(Session, "commit", fail_commit)
        try:
            r_fail2 = client.post("/api/chat", json={"conversation_id": conv_id, "message": "Follow up"})
        finally:
            monkeypatch.setattr(Session, "commit", orig_commit)
        assert r_fail2.status_code == 503
        assert isolated_test_db.query(ChatMessageRecord).count() == 2
    finally:
        app.dependency_overrides.pop(get_chat_llm_client, None)


def test_chat_external_search_provider_failure_preserves_truthful_response(
    monkeypatch: pytest.MonkeyPatch,
    isolated_test_db: Session,
) -> None:
    def failing_registry(*args, **kwargs):
        from app.tools.base import BaseTool, ToolInput
        from app.tools.registry import ToolRegistry

        class _SearchInput(ToolInput):
            keywords: str
            location: str = "India"

        class _FailingSearch(BaseTool):
            name = "search_live_jobs"
            description = "Failing live job search."
            input_schema = _SearchInput

            def execute(self, arguments):
                raise ToolExecutionError("External job provider timed out.")

        reg = ToolRegistry()
        reg.register(_FailingSearch())
        return reg

    monkeypatch.setattr("app.api.routes.chat.create_default_tool_registry", failing_registry)
    llm = _ScriptedLLM(
        [
            _decision(
                "call_tool",
                "Searching live jobs",
                tool_name="search_live_jobs",
                arguments={"keywords": "SDE intern", "location": "India"},
            ),
            _decision(
                "finish",
                "Provider failed",
                final_answer="The external job search provider is currently unavailable (timed out). No live jobs were retrieved.",
            ),
        ]
    )
    app.dependency_overrides[get_chat_llm_client] = lambda: llm
    client = TestClient(app)
    try:
        r = client.post("/api/chat", json={"message": "Find live SDE internships"})
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "failed"
        assert body["jobs"] == []
        assert any(o["tool_name"] == "search_live_jobs" and o["success"] is False for o in body["observations"])
        assert "could not complete" in body["reply"].lower() or "unavailable" in body["reply"].lower() or "timed out" in body["reply"].lower()
        assert isolated_test_db.query(ConversationRecord).count() == 1
        assert isolated_test_db.query(ChatMessageRecord).count() == 2

        # Follow-up turn on the same conversation continues cleanly
        llm_followup = _ScriptedLLM([_decision("finish", "Follow-up ok", final_answer="Happy to help once search recovers.")])
        app.dependency_overrides[get_chat_llm_client] = lambda: llm_followup
        r2 = client.post(
            "/api/chat",
            json={"conversation_id": body["conversation_id"], "message": "Okay, thanks"},
        )
        assert r2.status_code == 200
        assert isolated_test_db.query(ChatMessageRecord).count() == 4
    finally:
        app.dependency_overrides.pop(get_chat_llm_client, None)
