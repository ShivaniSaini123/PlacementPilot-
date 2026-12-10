"""Shared Pytest fixtures ensuring isolated, offline-safe database sessions."""

from collections.abc import Generator
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import AuthContext, get_current_auth
from app.core.security import auth_rate_limiter, hash_password
from app.database.agent_run import AgentRun  # noqa: F401 - registers table on Base.metadata
from app.database.auth_models import (  # noqa: F401 - registers auth & institution tables
    InstitutionAnnouncementRecord,
    InstitutionMembershipRecord,
    InstitutionRecord,
    InstitutionRole,
    InstitutionStatus,
    MembershipStatus,
    OfficerInvitationRecord,
    PasswordResetTokenRecord,
    RefreshSessionRecord,
    UserRecord,
)
from app.database.notice_models import (  # noqa: F401 - registers notice intelligence tables
    ActionTaskRecord,
    ApplicationStatusEventRecord,
    NoticeDocumentRecord,
    NoticeEligibilityEvaluationRecord,
    NoticeVersionRecord,
    PlacementNoticeRecord,
)
from app.database.placement_models import (  # noqa: F401 - registers placement tables
    ApplicationRecord,
    ChatMessageRecord,
    ConversationRecord,
    DiscoveredOpportunityRecord,
    JobSearchRunRecord,
    SavedOpportunityRecord,
    StudentProfileRecord,
)
from app.database.base import Base
from app.database.session import get_db
from app.main import app
from app.services.email_service import get_mock_email_provider, set_email_provider_override

_TEST_USER_PASSWORD_HASH = hash_password("TestPass#1234")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "real_auth: run test with full un-overridden JWT, cookie, CSRF, RBAC, and tenant isolation",
    )


@pytest.fixture(autouse=True)
def isolated_test_db(request: pytest.FixtureRequest) -> Generator[Session, None, None]:
    """Override FastAPI's get_db with a fresh in-memory SQLite session per test.

    Guarantees that running pytest never requires a live PostgreSQL connection
    and never writes test rows into the user's real placementpilot database.
    Tests marked with @pytest.mark.real_auth run with zero auth overrides so
    full JWT, cookie, CSRF, RBAC, and tenant isolation enforcement is exercised.
    """
    auth_rate_limiter.reset()
    mock_email = get_mock_email_provider()
    mock_email.clear()
    set_email_provider_override(mock_email)
    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=test_engine)
    TestingSessionLocal = sessionmaker(
        bind=test_engine,
        class_=Session,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )

    def _override_get_db() -> Generator[Session, None, None]:
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    db_session = TestingSessionLocal()

    use_real_auth = bool(request.node.get_closest_marker("real_auth"))
    if not use_real_auth:
        # Seed a clean test institution + authenticated student for legacy regression suites
        inst = InstitutionRecord(
            institution_id=str(uuid4()),
            institution_name="Test Campus Institute",
            institution_code="TEST-INST",
            status=InstitutionStatus.ACTIVE.value,
            is_legacy=False,
        )
        user = UserRecord(
            user_id=str(uuid4()),
            full_name="Test Student",
            email="test-student@test-inst.edu",
            password_hash=_TEST_USER_PASSWORD_HASH,
            is_active=True,
            is_email_verified=True,
        )
        db_session.add_all([inst, user])
        db_session.flush()
        membership = InstitutionMembershipRecord(
            user_id=user.id,
            institution_id=inst.id,
            role=InstitutionRole.STUDENT.value,
            membership_status=MembershipStatus.ACTIVE.value,
        )
        db_session.add(membership)
        db_session.commit()
        user_pk = user.id
        inst_pk = inst.id

        def _override_auth() -> AuthContext:
            s = TestingSessionLocal()
            try:
                u = s.query(UserRecord).filter(UserRecord.id == user_pk).first()
                i = s.query(InstitutionRecord).filter(InstitutionRecord.id == inst_pk).first()
                m = (
                    s.query(InstitutionMembershipRecord)
                    .filter(
                        InstitutionMembershipRecord.user_id == user_pk,
                        InstitutionMembershipRecord.institution_id == inst_pk,
                    )
                    .first()
                )
                return AuthContext(user=u, institution=i, membership=m, role=m.role)
            finally:
                s.close()

        app.dependency_overrides[get_current_auth] = _override_auth

        # For legacy pre-auth tests that directly seed ORM models without user_id/institution_id,
        # bind those test-seeded rows to the fixture's test student (never enabled in real_auth tests).
        def _bind_legacy_test_owner(session: Session, flush_context, instances) -> None:
            for obj in session.new:
                if hasattr(obj, "user_id") and getattr(obj, "user_id", None) is None and not isinstance(obj, InstitutionMembershipRecord):
                    setattr(obj, "user_id", user_pk)
                if hasattr(obj, "institution_id") and getattr(obj, "institution_id", None) is None:
                    setattr(obj, "institution_id", inst_pk)

        event.listen(TestingSessionLocal, "before_flush", _bind_legacy_test_owner)

    try:
        yield db_session
    finally:
        db_session.close()
        set_email_provider_override(None)
        mock_email.clear()
        app.dependency_overrides.pop(get_current_auth, None)
        app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(bind=test_engine)
        test_engine.dispose()
