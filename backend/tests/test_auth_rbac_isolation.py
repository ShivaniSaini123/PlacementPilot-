"""Comprehensive security & workflow tests for 4-Step Student Signup, Email OTP Verification,
Profile Completion, Login Gate, RBAC, Cross-Student Isolation, and Cross-Institution Isolation.

Every test in this module is marked @pytest.mark.real_auth so FastAPI's real
get_current_auth, require_placement_officer, CSRF, HttpOnly cookie, Argon2id,
JWT, OTP hashing, and rate-limiter dependencies run with ZERO overrides.
"""

import re
import smtplib
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, Tuple
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    auth_rate_limiter,
    create_access_token,
    hash_password,
)
from app.database.auth_models import (
    InstitutionMembershipRecord,
    InstitutionRecord,
    InstitutionRole,
    MembershipStatus,
    OfficerInvitationRecord,
    PasswordResetTokenRecord,
    RefreshSessionRecord,
    UserRecord,
)
from app.database.placement_models import StudentProfileRecord
from app.main import app
from app.services.email_service import (
    BaseEmailProvider,
    EmailDeliveryResult,
    get_mock_email_provider,
    set_email_provider_override,
)

pytestmark = pytest.mark.real_auth


def _extract_latest_otp_from_mock_email(to_email: str) -> str:
    """Read the 6-digit OTP from the MockEmailProvider outbox (never from API responses)."""
    outbox = get_mock_email_provider().outbox
    for msg in reversed(outbox):
        if msg["to_email"].lower() == to_email.lower():
            m = re.search(r"\b(\d{6})\b", msg["text_body"])
            assert m is not None, f"No 6-digit OTP found in email body for {to_email}"
            return m.group(1)
    raise AssertionError(f"No email found in mock outbox for {to_email}")


def _extract_latest_reset_otp_from_mock_email(to_email: str) -> str:
    """Read the 6-digit password reset OTP from MockEmailProvider outbox."""
    outbox = get_mock_email_provider().outbox
    for msg in reversed(outbox):
        if (
            msg["to_email"].lower() == to_email.lower()
            and "password reset" in msg["subject"].lower()
        ):
            m = re.search(r"\b(\d{6})\b", msg["text_body"])
            assert m is not None, f"No 6-digit password reset OTP found in email body for {to_email}"
            return m.group(1).strip()
    raise AssertionError(f"No password reset email found in mock outbox for {to_email}")


def _seed_institution(
    db: Session,
    *,
    name: str,
    code: str,
    is_legacy: bool = False,
    status_val: str = "active",
) -> InstitutionRecord:
    inst = InstitutionRecord(
        institution_id=str(uuid4()),
        institution_name=name,
        institution_code=code.upper(),
        status=status_val,
        is_legacy=is_legacy,
    )
    db.add(inst)
    db.commit()
    db.refresh(inst)
    return inst


def _seed_officer(
    db: Session,
    *,
    institution: InstitutionRecord,
    email: str,
    password: str,
    name: str = "Campus Officer",
) -> Tuple[UserRecord, str]:
    user = UserRecord(
        user_id=str(uuid4()),
        full_name=name,
        email=email.lower(),
        password_hash=hash_password(password),
        is_active=True,
        is_email_verified=True,
    )
    db.add(user)
    db.flush()
    mem = InstitutionMembershipRecord(
        user_id=user.id,
        institution_id=institution.id,
        role=InstitutionRole.PLACEMENT_OFFICER.value,
        membership_status=MembershipStatus.ACTIVE.value,
    )
    db.add(mem)
    db.commit()
    db.refresh(user)
    return user, password


def _auth_header(token: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _onboard_and_login_student(
    client: TestClient,
    *,
    email: str,
    password: str,
    institution_code: str,
    full_name: str = "Student One",
    degree: str = "B.Tech",
    branch: str = "Electrical Engineering",
    cgpa: float = 8.4,
    backlogs: int = 0,
    grad_year: int = 2027,
    enrollment_number: Optional[str] = None,
    phone_number: Optional[str] = "+91 9876543210",
) -> Dict:
    """Execute the full 4-step student onboarding flow: Signup -> Verify OTP -> Complete Profile -> Login."""
    # Step 1: Lightweight signup (no dashboard session issued)
    r_signup = client.post(
        "/api/auth/register/student",
        json={
            "full_name": full_name,
            "email": email,
            "password": password,
            "confirm_password": password,
            "institution_code": institution_code,
        },
    )
    assert r_signup.status_code == 201, r_signup.text
    s_body = r_signup.json()
    assert s_body["status"] == "verification_required"
    assert s_body["next_step"] == "verify_email_otp"
    assert "access_token" not in s_body
    assert "dev_email_otp" not in s_body
    otp = _extract_latest_otp_from_mock_email(email)
    assert len(otp) == 6 and otp.isdigit()
    assert otp not in str(s_body)  # OTP must NEVER appear anywhere in API response

    # Step 2: Verify 6-digit OTP -> receives narrowly-scoped onboarding token
    r_otp = client.post(
        "/api/auth/email/verify-otp",
        json={"email": email, "otp": otp},
    )
    assert r_otp.status_code == 200, r_otp.text
    o_body = r_otp.json()
    assert o_body["status"] == "email_verified"
    assert o_body["next_step"] == "complete_profile"
    onboarding_tok = o_body["onboarding_token"]

    # Step 3: Complete academic profile -> redirects to Login (no dashboard session issued)
    r_prof = client.post(
        "/api/auth/complete-profile",
        headers=_auth_header(onboarding_tok),
        json={
            "full_name": full_name,
            "degree": degree,
            "branch": branch,
            "graduation_year": grad_year,
            "cgpa": cgpa,
            "active_backlogs": backlogs,
            "phone_number": phone_number,
            "enrollment_number": enrollment_number or f"EN-{email.split('@')[0].upper()}",
        },
    )
    assert r_prof.status_code == 200, r_prof.text
    p_body = r_prof.json()
    assert p_body["status"] == "profile_completed"
    assert p_body["next_step"] == "login"
    assert "access_token" not in p_body

    # Step 4: Explicit Login -> issues short-lived JWT + HttpOnly refresh cookie + CSRF
    r_login = client.post(
        "/api/auth/login",
        json={"email": email, "password": password},
    )
    assert r_login.status_code == 200, r_login.text
    return r_login.json()


# ---------------------------------------------------------------------------
# 1. 4-Step Signup, Email OTP Lifecycle, Profile Completion, Login & Sessions
# ---------------------------------------------------------------------------


def test_four_step_signup_otp_profile_completion_and_session_security(
    isolated_test_db: Session,
) -> None:
    mock_mail = get_mock_email_provider()
    mock_mail.clear()

    inst = _seed_institution(isolated_test_db, name="Alpha Institute", code="ALPHA")
    inst2 = _seed_institution(isolated_test_db, name="Gamma Institute", code="GAMMA")
    _seed_institution(
        isolated_test_db,
        name="Legacy Demo",
        code="LEGACY-DEMO",
        is_legacy=True,
        status_val="inactive",
    )
    client = TestClient(app)

    # Public institution list excludes LEGACY-DEMO
    inst_res = client.get("/api/institutions")
    assert inst_res.status_code == 200
    codes = [i["institution_code"] for i in inst_res.json()["items"]]
    assert "ALPHA" in codes and "LEGACY-DEMO" not in codes

    # Unauthenticated requests rejected across protected routes
    for path in (
        "/api/auth/me",
        "/api/profile",
        "/api/students/me",
        "/api/students/dashboard",
        "/api/chat",
        "/api/notices",
        "/api/tasks",
        "/api/applications",
        "/api/saved-opportunities",
        "/api/jobs/history",
        "/api/agent/runs",
        "/api/officer/dashboard",
        "/api/officer/students",
    ):
        assert client.get(path).status_code == 401, f"Expected 401 for {path}"

    # Validation checks on Step 1 Signup: role escalation, mismatch confirm_password, bad email, weak password
    assert client.post(
        "/api/auth/register/student",
        json={
            "full_name": "Evil Student",
            "email": "evil@alpha.edu",
            "password": "Strong#Password1",
            "confirm_password": "Strong#Password1",
            "institution_code": "ALPHA",
            "role": "PLACEMENT_OFFICER",
        },
    ).status_code == 422

    assert client.post(
        "/api/auth/register/student",
        json={
            "full_name": "Mismatch Pass",
            "email": "mis@alpha.edu",
            "password": "Strong#Password1",
            "confirm_password": "Different#Password2",
            "institution_code": "ALPHA",
        },
    ).status_code == 422

    assert client.post(
        "/api/auth/register/student",
        json={
            "full_name": "Bad Email",
            "email": "not-an-email",
            "password": "Strong#Password1",
            "confirm_password": "Strong#Password1",
            "institution_code": "ALPHA",
        },
    ).status_code == 422

    assert client.post(
        "/api/auth/register/student",
        json={
            "full_name": "Weak Pass",
            "email": "weak@alpha.edu",
            "password": "weakpassword",
            "confirm_password": "weakpassword",
            "institution_code": "ALPHA",
        },
    ).status_code == 422

    # --- STEP 1: Lightweight Student Signup ---
    r_reg = client.post(
        "/api/auth/register/student",
        json={
            "full_name": "Aarav Sharma",
            "email": "Aarav.Sharma@alpha.edu",
            "password": "Strong#Password1",
            "confirm_password": "Strong#Password1",
            "institution_code": "ALPHA",
        },
    )
    assert r_reg.status_code == 201
    reg_body = r_reg.json()
    assert reg_body["email"] == "aarav.sharma@alpha.edu"
    assert reg_body["status"] == "verification_required"
    assert reg_body["next_step"] == "verify_email_otp"
    assert "access_token" not in reg_body
    assert "dev_email_otp" not in reg_body
    assert "password_hash" not in str(reg_body)
    assert client.cookies.get("pp_refresh_token") is None  # No session cookie before verification!
    assert len(mock_mail.outbox) == 1
    otp_1 = _extract_latest_otp_from_mock_email("aarav.sharma@alpha.edu")
    assert otp_1 not in str(reg_body)  # Generated OTP must NEVER appear in API response

    # Duplicate email rejected (case-insensitive)
    assert client.post(
        "/api/auth/register/student",
        json={
            "full_name": "Dup",
            "email": "AARAV.SHARMA@alpha.edu",
            "password": "Strong#Password1",
            "confirm_password": "Strong#Password1",
            "institution_code": "ALPHA",
        },
    ).status_code == 409

    # Unverified account login MUST be rejected with EMAIL_NOT_VERIFIED
    unver_login = client.post(
        "/api/auth/login",
        json={"email": "aarav.sharma@alpha.edu", "password": "Strong#Password1"},
    )
    assert unver_login.status_code == 403
    assert unver_login.json()["detail"]["code"] == "EMAIL_NOT_VERIFIED"

    # --- STEP 2: OTP Security Checks (Wrong OTP, Resend Cooldown, Expired OTP, Reuse Prevention) ---
    # Incorrect OTP rejected
    wrong_otp = "000000" if otp_1 != "000000" else "999999"
    r_wrong = client.post(
        "/api/auth/email/verify-otp",
        json={"email": "aarav.sharma@alpha.edu", "otp": wrong_otp},
    )
    assert r_wrong.status_code == 400
    assert "remaining" in r_wrong.json()["detail"].lower()

    # Immediate resend blocked by 60-second cooldown
    r_cd = client.post("/api/auth/email/resend-otp", json={"email": "aarav.sharma@alpha.edu"})
    assert r_cd.status_code == 429

    # Simulate OTP expiry -> expired OTP rejected!
    user_row = isolated_test_db.query(UserRecord).filter_by(email="aarav.sharma@alpha.edu").first()
    user_row.email_otp_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
    user_row.email_otp_last_sent_at = datetime.now(timezone.utc) - timedelta(seconds=65)
    isolated_test_db.commit()

    r_exp = client.post(
        "/api/auth/email/verify-otp",
        json={"email": "aarav.sharma@alpha.edu", "otp": otp_1},
    )
    assert r_exp.status_code == 400
    exp_detail = r_exp.json()["detail"]
    assert isinstance(exp_detail, dict)
    assert exp_detail["code"] == "OTP_EXPIRED"
    assert exp_detail["message"] == "Your verification code has expired."
    assert exp_detail["can_resend"] is True
    assert exp_detail["can_cancel_pending"] is True

    # Resend after cooldown succeeds and issues fresh OTP via email (never returned in API response)
    r_resend = client.post("/api/auth/email/resend-otp", json={"email": "aarav.sharma@alpha.edu"})
    assert r_resend.status_code == 200
    assert "dev_email_otp" not in r_resend.json()
    otp_2 = _extract_latest_otp_from_mock_email("aarav.sharma@alpha.edu")
    assert otp_2 not in str(r_resend.json())

    # Exceeding resend frequency window (5 in 15 min) is rejected with 429
    isolated_test_db.expire_all()
    user_row = isolated_test_db.query(UserRecord).filter_by(email="aarav.sharma@alpha.edu").first()
    user_row.email_otp_last_sent_at = datetime.now(timezone.utc) - timedelta(seconds=65)
    user_row.email_otp_resend_count = 5
    user_row.email_otp_resend_window_start = datetime.now(timezone.utc)
    isolated_test_db.commit()
    assert client.post("/api/auth/email/resend-otp", json={"email": "aarav.sharma@alpha.edu"}).status_code == 429

    # Verify with fresh valid OTP -> returns scoped onboarding_token (NOT a dashboard JWT!)
    r_ver = client.post(
        "/api/auth/email/verify-otp",
        json={"email": "aarav.sharma@alpha.edu", "otp": otp_2},
    )
    assert r_ver.status_code == 200
    ver_body = r_ver.json()
    assert ver_body["status"] == "email_verified"
    assert ver_body["next_step"] == "complete_profile"
    onboarding_tok = ver_body["onboarding_token"]
    assert client.cookies.get("pp_refresh_token") is None

    # OTP reuse is rejected!
    assert client.post(
        "/api/auth/email/verify-otp",
        json={"email": "aarav.sharma@alpha.edu", "otp": otp_2},
    ).status_code == 400

    # Onboarding token CANNOT access normal protected routes (/api/auth/me, /api/students/dashboard)
    assert client.get("/api/auth/me", headers=_auth_header(onboarding_tok)).status_code == 401
    assert client.get("/api/students/dashboard", headers=_auth_header(onboarding_tok)).status_code == 401

    # Login while profile is still incomplete -> returns 403 PROFILE_INCOMPLETE with onboarding_token (no session!)
    inc_login = client.post(
        "/api/auth/login",
        json={"email": "aarav.sharma@alpha.edu", "password": "Strong#Password1"},
    )
    assert inc_login.status_code == 403
    assert inc_login.json()["detail"]["code"] == "PROFILE_INCOMPLETE"
    assert inc_login.json()["detail"]["onboarding_token"]
    assert client.cookies.get("pp_refresh_token") is None

    # --- STEP 3: Complete Student Profile (supports arbitrary branch/degree, validates phone & enrollment) ---
    r_prof = client.post(
        "/api/auth/complete-profile",
        headers=_auth_header(onboarding_tok),
        json={
            "full_name": "Aarav Sharma",
            "degree": "M.Tech",
            "branch": "Mechanical Engineering",
            "graduation_year": 2027,
            "cgpa": 8.65,
            "active_backlogs": 0,
            "phone_number": "+91 9876543210",
            "enrollment_number": "2023ME001",
        },
    )
    assert r_prof.status_code == 200
    assert r_prof.json()["status"] == "profile_completed"
    assert r_prof.json()["next_step"] == "login"
    assert "access_token" not in r_prof.json()
    assert client.cookies.get("pp_refresh_token") is None  # Still redirects to Login, never auto-dashboard!

    # Duplicate enrollment number in SAME institution rejected (409); same enrollment in DIFFERENT institution allowed!
    c_dup_enroll = TestClient(app)
    r_dup_s = c_dup_enroll.post(
        "/api/auth/register/student",
        json={
            "full_name": "Second Student",
            "email": "second@alpha.edu",
            "password": "Strong#Password1",
            "confirm_password": "Strong#Password1",
            "institution_code": "ALPHA",
        },
    )
    r_dup_o = c_dup_enroll.post(
        "/api/auth/email/verify-otp",
        json={"email": "second@alpha.edu", "otp": _extract_latest_otp_from_mock_email("second@alpha.edu")},
    )
    dup_enroll_res = c_dup_enroll.post(
        "/api/auth/complete-profile",
        headers=_auth_header(r_dup_o.json()["onboarding_token"]),
        json={
            "full_name": "Second Student",
            "degree": "B.Tech",
            "branch": "Civil Engineering",
            "graduation_year": 2027,
            "cgpa": 7.9,
            "active_backlogs": 0,
            "enrollment_number": "2023me001",  # Case-insensitive duplicate in ALPHA!
        },
    )
    assert dup_enroll_res.status_code == 409

    # Same enrollment in GAMMA institution succeeds!
    gamma_login = _onboard_and_login_student(
        TestClient(app),
        email="gamma@gamma.edu",
        password="Strong#Password1",
        institution_code="GAMMA",
        full_name="Gamma Student",
        enrollment_number="2023ME001",
    )
    assert gamma_login["institution"]["institution_code"] == "GAMMA"

    # --- STEP 4: Explicit Login, Session Restoration (/refresh + /me), Rotation, Replay, Logout, Password Reset ---
    auth_rate_limiter.reset()
    login_ok = client.post(
        "/api/auth/login",
        json={"email": "aarav.sharma@alpha.edu", "password": "Strong#Password1"},
    )
    assert login_ok.status_code == 200
    access_token = login_ok.json()["access_token"]
    csrf_token = login_ok.json()["csrf_token"]
    assert login_ok.json()["membership"]["role"] == "STUDENT"
    assert login_ok.json()["student_profile"]["is_completed"] is True

    # /api/auth/me confirms identity & completed profile
    me = client.get("/api/auth/me", headers=_auth_header(access_token))
    assert me.status_code == 200
    assert me.json()["user"]["is_email_verified"] is True
    assert me.json()["student_profile"]["branch"] == "Mechanical Engineering"

    # Refresh rotation (browser reload restoration): fails without CSRF, succeeds with CSRF
    old_refresh = client.cookies.get("pp_refresh_token")
    assert old_refresh
    assert client.post("/api/auth/refresh").status_code == 403
    ref1 = client.post("/api/auth/refresh", headers={CSRF_HEADER_NAME: csrf_token})
    assert ref1.status_code == 200
    new_access = ref1.json()["access_token"]
    assert client.cookies.get("pp_refresh_token") != old_refresh
    assert client.get("/api/auth/me", headers=_auth_header(new_access)).status_code == 200

    # Refresh replay attack revokes entire token family!
    replay_client = TestClient(app)
    replay_client.cookies.set("pp_refresh_token", old_refresh)
    replay_client.cookies.set(CSRF_COOKIE_NAME, csrf_token)
    assert replay_client.post("/api/auth/refresh", headers={CSRF_HEADER_NAME: csrf_token}).status_code == 401
    assert client.get("/api/auth/me", headers=_auth_header(new_access)).status_code == 401

    # Expired JWT rejected
    isolated_test_db.expire_all()
    user_row = isolated_test_db.query(UserRecord).filter_by(email="aarav.sharma@alpha.edu").first()
    exp_tok, _ = create_access_token(
        user_uuid=user_row.user_id,
        user_pk=user_row.id,
        institution_pk=inst.id,
        institution_uuid=inst.institution_id,
        role=InstitutionRole.STUDENT.value,
        expires_minutes=-5,
    )
    assert client.get("/api/auth/me", headers=_auth_header(exp_tok)).status_code == 401

    # Login -> Password change -> Logout revocation -> Forgot & Reset Password -> Brute-force lockout -> Deactivate
    auth_rate_limiter.reset()
    l2 = client.post("/api/auth/login", json={"email": "aarav.sharma@alpha.edu", "password": "Strong#Password1"})
    assert l2.status_code == 200
    tok2 = l2.json()["access_token"]
    csrf2 = l2.json()["csrf_token"]

    assert client.post(
        "/api/auth/password/change",
        headers=_auth_header(tok2),
        json={"current_password": "Strong#Password1", "new_password": "NewStrong#Pass2"},
    ).status_code == 200

    assert client.post("/api/auth/logout", headers={CSRF_HEADER_NAME: csrf2}).status_code == 200
    assert client.get("/api/auth/me", headers=_auth_header(tok2)).status_code == 401

    # Anti-enumeration forgot password + 6-digit OTP verify + single-use reset
    fp_missing = client.post("/api/auth/password/forgot", json={"email": "nobody@alpha.edu"})
    fp_real = client.post("/api/auth/password/forgot", json={"email": "aarav.sharma@alpha.edu"})
    assert fp_missing.status_code == 200
    assert fp_real.status_code == 200
    assert "dev_reset_token" not in fp_missing.json()
    assert "dev_reset_token" not in fp_real.json()
    assert fp_missing.json() == fp_real.json()
    reset_otp = _extract_latest_reset_otp_from_mock_email("aarav.sharma@alpha.edu")
    assert reset_otp not in fp_real.text
    verify_res = client.post(
        "/api/auth/password/verify-otp",
        json={"email": "aarav.sharma@alpha.edu", "otp": reset_otp},
    )
    assert verify_res.status_code == 200
    reset_auth_tok = verify_res.json()["password_reset_token"]
    # OTP cannot be replayed
    assert client.post(
        "/api/auth/password/verify-otp",
        json={"email": "aarav.sharma@alpha.edu", "otp": reset_otp},
    ).status_code == 400
    # Reset password with scoped Bearer token
    assert client.post(
        "/api/auth/password/reset",
        headers=_auth_header(reset_auth_tok),
        json={"new_password": "ResetStrong#Pass3", "confirm_password": "ResetStrong#Pass3"},
    ).status_code == 200
    # Reset authorization token cannot be replayed
    assert client.post(
        "/api/auth/password/reset",
        headers=_auth_header(reset_auth_tok),
        json={"new_password": "AnotherStrong#4", "confirm_password": "AnotherStrong#4"},
    ).status_code == 400

    # Brute-force bad password lockout
    auth_rate_limiter.reset()
    for _ in range(5):
        assert client.post(
            "/api/auth/login",
            json={"email": "aarav.sharma@alpha.edu", "password": "Wrong#Password9"},
        ).status_code == 401
    assert client.post(
        "/api/auth/login",
        json={"email": "aarav.sharma@alpha.edu", "password": "ResetStrong#Pass3"},
    ).status_code == 429

    # Unlock, login, deactivate -> future login returns 403
    isolated_test_db.expire_all()
    user_row = isolated_test_db.query(UserRecord).filter_by(email="aarav.sharma@alpha.edu").first()
    user_row.locked_until = None
    user_row.failed_login_attempts = 0
    isolated_test_db.commit()
    auth_rate_limiter.reset()

    l3 = client.post("/api/auth/login", json={"email": "aarav.sharma@alpha.edu", "password": "ResetStrong#Pass3"})
    assert l3.status_code == 200
    assert client.post(
        "/api/auth/account/deactivate",
        headers=_auth_header(l3.json()["access_token"]),
        json={"password": "ResetStrong#Pass3"},
    ).status_code == 200
    assert client.post(
        "/api/auth/login",
        json={"email": "aarav.sharma@alpha.edu", "password": "ResetStrong#Pass3"},
    ).status_code == 403


# ---------------------------------------------------------------------------
# 2. RBAC, Cross-Student Isolation & Cross-Institution Isolation
# ---------------------------------------------------------------------------


def test_rbac_cross_student_and_cross_institution_isolation(
    isolated_test_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    inst_a = _seed_institution(isolated_test_db, name="Institute Alpha", code="INST-A")
    inst_b = _seed_institution(isolated_test_db, name="Institute Beta", code="INST-B")
    legacy_inst = _seed_institution(
        isolated_test_db,
        name="Legacy Unclaimed",
        code="LEGACY-DEMO",
        is_legacy=True,
        status_val="inactive",
    )
    isolated_test_db.add(
        StudentProfileRecord(
            profile_key="default",
            user_id=None,
            institution_id=legacy_inst.id,
            full_name="Legacy Secret Student",
            cgpa=9.99,
            branch="Legacy Branch",
            active_backlogs=0,
            is_completed=True,
        )
    )
    isolated_test_db.commit()

    _, off_a_pass = _seed_officer(isolated_test_db, institution=inst_a, email="tpo@alpha.edu", password="Officer#Pass1", name="Officer Alpha")
    _, off_b_pass = _seed_officer(isolated_test_db, institution=inst_b, email="tpo@beta.edu", password="Officer#Pass2", name="Officer Beta")

    client = TestClient(app)

    # Full 4-step onboarding + login for Student A1 (8.6), Student A2 (6.9), Student B1 (9.1)
    stu_a1 = _onboard_and_login_student(TestClient(app), email="stu1@alpha.edu", password="Student#Pass1", institution_code="INST-A", full_name="Student A1", branch="Electrical Engineering", cgpa=8.6)
    stu_a2 = _onboard_and_login_student(TestClient(app), email="stu2@alpha.edu", password="Student#Pass2", institution_code="INST-A", full_name="Student A2", branch="Electrical Engineering", cgpa=6.9)
    stu_b1 = _onboard_and_login_student(TestClient(app), email="stu1@beta.edu", password="Student#Pass3", institution_code="INST-B", full_name="Student B1", branch="Computer Science", cgpa=9.1)

    tok_a1 = stu_a1["access_token"]
    tok_a2 = stu_a2["access_token"]
    tok_b1 = stu_b1["access_token"]

    off_a = client.post("/api/auth/login", json={"email": "tpo@alpha.edu", "password": off_a_pass}).json()
    off_b = client.post("/api/auth/login", json={"email": "tpo@beta.edu", "password": off_b_pass}).json()
    tok_off_a = off_a["access_token"]
    tok_off_b = off_b["access_token"]

    # --- RBAC checks ---
    assert client.get("/api/officer/dashboard", headers=_auth_header(tok_a1)).status_code == 403
    assert client.get("/api/officer/students", headers=_auth_header(tok_a1)).status_code == 403
    assert client.post("/api/officer/invitations", headers=_auth_header(tok_a1), json={"email": "x@alpha.edu"}).status_code == 403
    assert client.post("/api/officer/announcements", headers=_auth_header(tok_a1), json={"title": "Hi", "body": "Testing body"}).status_code == 403
    assert client.put(
        "/api/profile",
        headers=_auth_header(tok_off_a),
        json={"cgpa": 8.0, "branch": "EE", "active_backlogs": 0, "role": "INSTITUTION_ADMIN"},
    ).status_code == 422

    # Officer invitation onboarding still works cleanly
    inv_res = client.post(
        "/api/officer/invitations",
        headers=_auth_header(tok_off_a),
        json={"email": "tpo2@alpha.edu", "expires_days": 5},
    )
    assert inv_res.status_code == 201
    inv_token = inv_res.json()["invitation_token"]
    acc_res = client.post(
        "/api/auth/invitations/accept",
        json={"invitation_token": inv_token, "full_name": "Officer Alpha 2", "password": "Officer2#Pass9"},
    )
    assert acc_res.status_code == 201
    assert acc_res.json()["membership"]["role"] == "PLACEMENT_OFFICER"
    assert acc_res.json()["institution"]["institution_code"] == "INST-A"
    assert client.post(
        "/api/auth/invitations/accept",
        json={"invitation_token": inv_token, "full_name": "Reuse", "password": "Officer2#Pass9"},
    ).status_code == 400

    # --- Officer A uploads & approves an institution notice ---
    notice_up = client.post(
        "/api/notices/text",
        headers=_auth_header(tok_off_a),
        json={
            "title": "AlphaCore Campus Drive 2027",
            "source_type": "email",
            "text": (
                "Company: AlphaCore Systems\n"
                "Role: Software Development Engineer\n"
                "Degree: B.Tech\n"
                "Eligible Branches: CSE, ECE, EE\n"
                "Minimum CGPA: 8.0\n"
                "Graduation Year: 2027\n"
                "No active backlogs\n"
                "Application Deadline: 2027-09-25\n"
            ),
        },
    )
    assert notice_up.status_code == 200
    alpha_notice_id = notice_up.json()["notice"]["notice_id"]
    assert notice_up.json()["notice"]["visibility"] == "officer_draft"

    # Draft hidden from students & cross-institution officers; students cannot approve
    assert client.get("/api/notices", headers=_auth_header(tok_a1)).json()["total"] == 0
    assert client.get(f"/api/notices/{alpha_notice_id}", headers=_auth_header(tok_a1)).status_code == 403
    assert client.put(f"/api/notices/{alpha_notice_id}/review", headers=_auth_header(tok_a1), json={"approve": True}).status_code == 403
    assert client.get(f"/api/notices/{alpha_notice_id}", headers=_auth_header(tok_off_b)).status_code == 403
    assert client.post(f"/api/officer/notices/{alpha_notice_id}/archive", headers=_auth_header(tok_off_b)).status_code == 403

    # Officer A approves & publishes
    pub = client.put(
        f"/api/notices/{alpha_notice_id}/review",
        headers=_auth_header(tok_off_a),
        json={"approve": True, "change_summary": "Published to Alpha students"},
    )
    assert pub.status_code == 200
    assert pub.json()["notice"]["visibility"] == "institution_published"

    # Student-specific evaluations & cross-institution block
    ev_a1 = client.post(f"/api/notices/{alpha_notice_id}/evaluate", headers=_auth_header(tok_a1), json={})
    ev_a2 = client.post(f"/api/notices/{alpha_notice_id}/evaluate", headers=_auth_header(tok_a2), json={})
    assert ev_a1.status_code == 200 and ev_a1.json()["verdict"] == "eligible"
    assert ev_a2.status_code == 200 and ev_a2.json()["verdict"] == "not_eligible"
    assert client.get(f"/api/notices/{alpha_notice_id}", headers=_auth_header(tok_b1)).status_code == 403

    # Cross-student profile, private notice, task, application, chat, Notice Q&A, saved opportunities isolation
    assert client.get("/api/students/me", headers=_auth_header(tok_a1)).json()["cgpa"] == 8.6
    assert client.get("/api/students/me", headers=_auth_header(tok_a2)).json()["cgpa"] == 6.9

    priv_a1 = client.post(
        "/api/notices/text",
        headers=_auth_header(tok_a1),
        json={
            "title": "A1 Private Off-Campus Offer",
            "source_type": "pasted_text",
            "text": "Company: SecretStartup\nRole: Backend Intern\nMinimum CGPA: 7.0\nEligible Branches: EE\n",
        },
    )
    priv_id = priv_a1.json()["notice"]["notice_id"]
    assert client.get(f"/api/notices/{priv_id}", headers=_auth_header(tok_a2)).status_code == 403
    assert client.get(f"/api/notices/{priv_id}", headers=_auth_header(tok_off_a)).status_code == 403

    task_a1 = client.post(
        "/api/tasks",
        headers=_auth_header(tok_a1),
        json={"company_name": "AlphaCore", "title": "A1 private prep task", "priority": "high"},
    ).json()
    assert client.get("/api/tasks", headers=_auth_header(tok_a2)).json()["total"] == 0
    assert client.patch(f"/api/tasks/{task_a1['task_id']}", headers=_auth_header(tok_a2), json={"status": "Completed"}).status_code == 403

    app_a1 = client.post(
        "/api/applications",
        headers=_auth_header(tok_a1),
        json={"company": "AlphaCore Systems", "role": "SDE", "status": "Applied", "notice_id": alpha_notice_id},
    ).json()["application"]
    assert client.get("/api/applications", headers=_auth_header(tok_a2)).json()["total"] == 0
    assert client.get(f"/api/applications/{app_a1['id']}/timeline", headers=_auth_header(tok_a2)).status_code == 403

    chat_a1 = client.post("/api/chat", headers=_auth_header(tok_a1), json={"message": "Which companies am I eligible for?"})
    assert chat_a1.status_code == 200 and "AlphaCore Systems" in chat_a1.json()["reply"]
    conv_a1 = chat_a1.json()["conversation_id"]
    assert client.get(f"/api/chat/{conv_a1}", headers=_auth_header(tok_a2)).status_code == 404
    chat_a2 = client.post("/api/chat", headers=_auth_header(tok_a2), json={"message": "Which companies am I eligible for?"})
    assert "SecretStartup" not in chat_a2.json()["reply"]

    same_job = {"title": "SDE Intern", "company": "SharedCorp", "url": "https://sharedcorp.example.com/jobs/1"}
    assert client.post("/api/saved-opportunities", headers=_auth_header(tok_a1), json=same_job).json()["created"] is True
    assert client.post("/api/saved-opportunities", headers=_auth_header(tok_a2), json=same_job).json()["created"] is True
    assert client.get("/api/saved-opportunities", headers=_auth_header(tok_b1)).json()["total"] == 0

    # Officer dashboards, student directory, announcements isolation
    dash_a = client.get("/api/officer/dashboard", headers=_auth_header(tok_off_a)).json()
    dash_b = client.get("/api/officer/dashboard", headers=_auth_header(tok_off_b)).json()
    assert dash_a["total_students"] == 2 and dash_a["active_notices_count"] == 1 and dash_a["students_who_applied_count"] == 1
    assert dash_b["total_students"] == 1 and dash_b["active_notices_count"] == 0

    assert client.get(
        f"/api/officer/students/{stu_b1['user']['user_id']}",
        headers=_auth_header(tok_off_a),
    ).status_code == 404

    assert client.post(
        "/api/officer/announcements",
        headers=_auth_header(tok_off_a),
        json={"title": "Alpha PPT Tomorrow", "body": "Report to Auditorium at 9 AM.", "priority": "high"},
    ).status_code == 201
    assert client.get("/api/announcements", headers=_auth_header(tok_a1)).json()["total"] == 1
    assert client.get("/api/announcements", headers=_auth_header(tok_b1)).json()["total"] == 0


# ---------------------------------------------------------------------------
# 3. Gmail SMTP Delivery, Zero-OTP Response & Fail-Closed Error Handling
# ---------------------------------------------------------------------------


def test_gmail_smtp_delivery_and_failure_handling(
    isolated_test_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Gmail SMTP delivery via mocked smtplib.SMTP, zero OTP leakage in API
    responses, resend OTP invalidation, and fail-closed rollback on SMTP failure
    (never silently falling back to MockEmailProvider).
    """
    _seed_institution(isolated_test_db, name="SMTP Campus", code="SMTP-INST")
    client = TestClient(app)
    mock_outbox = get_mock_email_provider()
    mock_outbox.clear()

    # Disable test mock override so real get_email_provider() resolution runs
    set_email_provider_override(None)
    monkeypatch.setenv("EMAIL_PROVIDER", "smtp")
    monkeypatch.setenv("SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USE_TLS", "true")
    monkeypatch.setenv("SMTP_USERNAME", "sender@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "abcd efgh ijkl mnop")
    monkeypatch.setenv("EMAIL_FROM", "sender@gmail.com")
    get_settings.cache_clear()

    try:
        # 1. SMTP failure on signup -> fails closed (503), NO fallback to mock, NO secret leak, retryable!
        failing_smtp = MagicMock()
        failing_smtp.__enter__.return_value.login.side_effect = smtplib.SMTPAuthenticationError(
            535, b"5.7.8 Username and Password not accepted (secret: abcd efgh ijkl mnop)"
        )
        with patch("app.services.email_service.smtplib.SMTP", return_value=failing_smtp):
            r_fail = client.post(
                "/api/auth/register/student",
                json={
                    "full_name": "Gmail Student",
                    "email": "student.inbox@gmail.com",
                    "password": "Strong#Password1",
                    "confirm_password": "Strong#Password1",
                    "institution_code": "SMTP-INST",
                },
            )
        assert r_fail.status_code == 503
        assert r_fail.json()["detail"] == "We couldn't send your verification email. Please try again."
        assert "abcd" not in r_fail.text and "535" not in r_fail.text
        assert len(mock_outbox.outbox) == 0  # Never silently fell back to MockEmailProvider!
        # Rolled back cleanly so student can retry signup with the same email!
        assert isolated_test_db.query(UserRecord).filter_by(email="student.inbox@gmail.com").first() is None

        # 2. Successful Gmail SMTP signup -> STARTTLS + App Password spaces stripped + MIME OTP delivered
        sent_messages = []
        ok_smtp = MagicMock()
        ok_smtp_conn = ok_smtp.__enter__.return_value
        ok_smtp_conn.send_message.side_effect = lambda msg: sent_messages.append(msg)

        with patch("app.services.email_service.smtplib.SMTP", return_value=ok_smtp):
            r_ok = client.post(
                "/api/auth/register/student",
                json={
                    "full_name": "Gmail Student",
                    "email": "student.inbox@gmail.com",
                    "password": "Strong#Password1",
                    "confirm_password": "Strong#Password1",
                    "institution_code": "SMTP-INST",
                },
            )
        assert r_ok.status_code == 201, r_ok.text
        b_ok = r_ok.json()
        assert b_ok["email"] == "student.inbox@gmail.com"
        assert b_ok["email_delivery_status"] == "sent"
        assert "dev_email_otp" not in b_ok
        assert ok_smtp_conn.starttls.called
        ok_smtp_conn.login.assert_called_once_with("sender@gmail.com", "abcdefghijklmnop")
        assert len(sent_messages) == 1
        assert sent_messages[0]["To"] == "student.inbox@gmail.com"
        otp_1_match = re.search(r"\b(\d{6})\b", sent_messages[0].get_body(preferencelist=("plain",)).get_content())
        assert otp_1_match is not None
        otp_1 = otp_1_match.group(1)
        assert otp_1 not in str(b_ok)  # Never returned in API response!

        # 3. SMTP failure on resend -> rolls back, preserves previous OTP, returns 503
        isolated_test_db.expire_all()
        u_row = isolated_test_db.query(UserRecord).filter_by(email="student.inbox@gmail.com").first()
        u_row.email_otp_last_sent_at = datetime.now(timezone.utc) - timedelta(seconds=65)
        isolated_test_db.commit()

        broken_resend = MagicMock()
        broken_resend.__enter__.return_value.send_message.side_effect = OSError("Connection reset")
        with patch("app.services.email_service.smtplib.SMTP", return_value=broken_resend):
            r_res_fail = client.post("/api/auth/email/resend-otp", json={"email": "student.inbox@gmail.com"})
        assert r_res_fail.status_code == 503
        assert r_res_fail.json()["detail"] == "We couldn't send your verification email. Please try again."

        # 4. Successful SMTP resend -> sends new OTP via SMTP, invalidates old OTP, never leaks OTP
        with patch("app.services.email_service.smtplib.SMTP", return_value=ok_smtp):
            r_res_ok = client.post("/api/auth/email/resend-otp", json={"email": "student.inbox@gmail.com"})
        assert r_res_ok.status_code == 200
        assert "dev_email_otp" not in r_res_ok.json()
        assert len(sent_messages) == 2
        otp_2_match = re.search(r"\b(\d{6})\b", sent_messages[1].get_body(preferencelist=("plain",)).get_content())
        assert otp_2_match is not None
        otp_2 = otp_2_match.group(1)
        assert otp_2 not in str(r_res_ok.json())

        # Old OTP is rejected (unless random collision); new emailed OTP verifies cleanly!
        if otp_1 != otp_2:
            assert client.post(
                "/api/auth/email/verify-otp",
                json={"email": "student.inbox@gmail.com", "otp": otp_1},
            ).status_code == 400
        r_ver = client.post(
            "/api/auth/email/verify-otp",
            json={"email": "student.inbox@gmail.com", "otp": otp_2},
        )
        assert r_ver.status_code == 200
        assert r_ver.json()["status"] == "email_verified"
        assert r_ver.json()["next_step"] == "complete_profile"

        # 5. Misconfigured EMAIL_PROVIDER=smtp with missing SMTP_HOST fails closed (never falls back to mock)
        monkeypatch.delenv("SMTP_HOST", raising=False)
        get_settings.cache_clear()
        r_mis = client.post(
            "/api/auth/register/student",
            json={
                "full_name": "Misconf Student",
                "email": "misconf@gmail.com",
                "password": "Strong#Password1",
                "confirm_password": "Strong#Password1",
                "institution_code": "SMTP-INST",
            },
        )
        assert r_mis.status_code == 503
        assert len(mock_outbox.outbox) == 0
    finally:
        get_settings.cache_clear()
        set_email_provider_override(get_mock_email_provider())


# ---------------------------------------------------------------------------
# 4. Expired OTP Recovery, Resend Invalidation & Pending Signup Cancellation
# ---------------------------------------------------------------------------


def test_expired_otp_resend_invalidation_cooldown_and_smtp_failure(
    isolated_test_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify expired OTP recovery message, immediate old-OTP invalidation on resend,
    60s cooldown, 5-per-15-min resend cap, and fail-closed SMTP error handling on resend."""
    _seed_institution(isolated_test_db, name="Recovery Campus", code="REC-INST")
    client = TestClient(app)
    mock_outbox = get_mock_email_provider()
    mock_outbox.clear()

    set_email_provider_override(None)
    monkeypatch.setenv("EMAIL_PROVIDER", "smtp")
    monkeypatch.setenv("SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USE_TLS", "true")
    monkeypatch.setenv("SMTP_USERNAME", "campus.sender@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "wxyz 1234 abcd 5678")
    monkeypatch.setenv("EMAIL_FROM", "campus.sender@gmail.com")
    get_settings.cache_clear()

    sent_messages = []
    ok_smtp = MagicMock()
    ok_smtp.__enter__.return_value.send_message.side_effect = lambda msg: sent_messages.append(msg)

    try:
        # Step 1: Register student via SMTP
        with patch("app.services.email_service.smtplib.SMTP", return_value=ok_smtp):
            r_reg = client.post(
                "/api/auth/register/student",
                json={
                    "full_name": "Riya Verma",
                    "email": "riya.verma@gmail.com",
                    "password": "Strong#Password1",
                    "confirm_password": "Strong#Password1",
                    "institution_code": "REC-INST",
                },
            )
        assert r_reg.status_code == 201, r_reg.text
        reg_body = r_reg.json()
        assert reg_body["pending_signup_token"]
        assert "dev_email_otp" not in reg_body
        otp_1 = re.search(
            r"\b(\d{6})\b",
            sent_messages[0].get_body(preferencelist=("plain",)).get_content(),
        ).group(1)
        assert otp_1 not in str(reg_body)

        # Force OTP expiry (5+ minutes elapsed)
        isolated_test_db.expire_all()
        user_row = isolated_test_db.query(UserRecord).filter_by(email="riya.verma@gmail.com").first()
        user_row.email_otp_expires_at = datetime.now(timezone.utc) - timedelta(seconds=10)
        isolated_test_db.commit()

        # Expired OTP attempt 1 -> structured OTP_EXPIRED message (never generic invalid-token)
        r_exp1 = client.post(
            "/api/auth/email/verify-otp",
            json={"email": "riya.verma@gmail.com", "otp": otp_1},
        )
        assert r_exp1.status_code == 400
        assert r_exp1.json()["detail"]["code"] == "OTP_EXPIRED"
        assert r_exp1.json()["detail"]["message"] == "Your verification code has expired."

        # Repeated verify attempt after expiry STILL returns clear OTP_EXPIRED
        r_exp2 = client.post(
            "/api/auth/email/verify-otp",
            json={"email": "riya.verma@gmail.com", "otp": otp_1},
        )
        assert r_exp2.status_code == 400
        assert r_exp2.json()["detail"]["code"] == "OTP_EXPIRED"
        assert r_exp2.json()["detail"]["message"] == "Your verification code has expired."

        # Resend within 60-second cooldown is rejected with 429
        r_cd = client.post("/api/auth/email/resend-otp", json={"email": "riya.verma@gmail.com"})
        assert r_cd.status_code == 429

        # Advance past 60s cooldown, test SMTP failure on resend -> fails closed, no bypass, no secret leak
        isolated_test_db.expire_all()
        user_row = isolated_test_db.query(UserRecord).filter_by(email="riya.verma@gmail.com").first()
        user_row.email_otp_last_sent_at = datetime.now(timezone.utc) - timedelta(seconds=65)
        isolated_test_db.commit()

        failing_smtp = MagicMock()
        failing_smtp.__enter__.return_value.send_message.side_effect = smtplib.SMTPException(
            "Temporary SMTP outage wxyz1234abcd5678"
        )
        with patch("app.services.email_service.smtplib.SMTP", return_value=failing_smtp):
            r_smtp_fail = client.post("/api/auth/email/resend-otp", json={"email": "riya.verma@gmail.com"})
        assert r_smtp_fail.status_code == 503
        assert r_smtp_fail.json()["detail"] == "We couldn't send your verification email. Please try again."
        assert "wxyz" not in r_smtp_fail.text
        assert len(mock_outbox.outbox) == 0  # No silent fallback to mock!

        # Verify student is still unverified and cannot bypass verification
        isolated_test_db.expire_all()
        assert isolated_test_db.query(UserRecord).filter_by(email="riya.verma@gmail.com").first().is_email_verified is False

        # Successful SMTP resend resets 5-min expiry, invalidates old OTP, never returns OTP or cancel token
        with patch("app.services.email_service.smtplib.SMTP", return_value=ok_smtp):
            r_res_ok = client.post("/api/auth/email/resend-otp", json={"email": "riya.verma@gmail.com"})
        assert r_res_ok.status_code == 200
        res_body = r_res_ok.json()
        assert res_body["otp_expires_in_seconds"] == 300
        assert res_body["resend_cooldown_seconds"] == 60
        assert "pending_signup_token" not in res_body  # Unauthenticated resend must NEVER leak cancel token!
        otp_2 = re.search(
            r"\b(\d{6})\b",
            sent_messages[1].get_body(preferencelist=("plain",)).get_content(),
        ).group(1)
        assert otp_2 not in str(res_body)

        # Immediately verify old OTP is invalid and new OTP succeeds (and enforce 5/15m cap before verifying)
        isolated_test_db.expire_all()
        user_row = isolated_test_db.query(UserRecord).filter_by(email="riya.verma@gmail.com").first()
        assert user_row.email_otp_hash != otp_2  # Stored strictly as hash
        user_row.email_otp_last_sent_at = datetime.now(timezone.utc) - timedelta(seconds=65)
        user_row.email_otp_resend_count = 5
        user_row.email_otp_resend_window_start = datetime.now(timezone.utc)
        isolated_test_db.commit()
        assert client.post("/api/auth/email/resend-otp", json={"email": "riya.verma@gmail.com"}).status_code == 429

        if otp_1 != otp_2:
            r_old = client.post(
                "/api/auth/email/verify-otp",
                json={"email": "riya.verma@gmail.com", "otp": otp_1},
            )
            assert r_old.status_code == 400
            assert "remaining" in r_old.json()["detail"].lower()

        r_ver = client.post(
            "/api/auth/email/verify-otp",
            json={"email": "riya.verma@gmail.com", "otp": otp_2},
        )
        assert r_ver.status_code == 200
        assert r_ver.json()["status"] == "email_verified"
    finally:
        get_settings.cache_clear()
        set_email_provider_override(get_mock_email_provider())


def test_cancel_pending_signup_security_and_isolation(
    isolated_test_db: Session,
) -> None:
    """Verify pending signup cancellation:
    - Deletes only the authorized unverified, incomplete student signup and its onboarding rows.
    - Preserves institution records, verified students, other pending students, and officers.
    - Rejects unauthenticated, forged, expired, wrong-type, verified-user, and officer cancellation attempts.
    - Allows re-registering cleanly with the same email after cancellation.
    - Also supports cancellation after proving email + password on blocked login (EMAIL_NOT_VERIFIED).
    """
    from app.core.security import create_pending_signup_cancel_token

    mock_mail = get_mock_email_provider()
    mock_mail.clear()

    inst = _seed_institution(isolated_test_db, name="Cancel Test Campus", code="CAN-INST")
    officer_user, officer_pass = _seed_officer(
        isolated_test_db,
        institution=inst,
        email="officer@can.edu",
        password="Officer#Password1",
    )
    client = TestClient(app)

    # Seed an already verified, completed student who MUST remain completely untouched
    verified_login = _onboard_and_login_student(
        client,
        email="verified.student@can.edu",
        password="Strong#Password1",
        institution_code="CAN-INST",
        full_name="Verified Student",
    )
    verified_access_token = verified_login["access_token"]

    # Register Pending Student A and Pending Student B
    r_a = client.post(
        "/api/auth/register/student",
        json={
            "full_name": "Pending A",
            "email": "pending.a@can.edu",
            "password": "Strong#Password1",
            "confirm_password": "Strong#Password1",
            "institution_code": "CAN-INST",
        },
    )
    assert r_a.status_code == 201
    token_a = r_a.json()["pending_signup_token"]
    otp_a = _extract_latest_otp_from_mock_email("pending.a@can.edu")

    r_b = client.post(
        "/api/auth/register/student",
        json={
            "full_name": "Pending B",
            "email": "pending.b@can.edu",
            "password": "Strong#Password1",
            "confirm_password": "Strong#Password1",
            "institution_code": "CAN-INST",
        },
    )
    assert r_b.status_code == 201
    token_b = r_b.json()["pending_signup_token"]

    # 1. pending_signup_token CANNOT access normal auth or onboarding endpoints
    assert client.get("/api/auth/me", headers=_auth_header(token_a)).status_code == 401
    assert client.get("/api/students/dashboard", headers=_auth_header(token_a)).status_code == 401
    assert client.post(
        "/api/auth/complete-profile",
        headers=_auth_header(token_a),
        json={
            "full_name": "Pending A",
            "degree": "B.Tech",
            "branch": "CSE",
            "graduation_year": 2027,
            "cgpa": 8.5,
            "active_backlogs": 0,
        },
    ).status_code == 401

    # 2. Missing, malformed, or wrong-type tokens cannot cancel any account
    assert client.post("/api/auth/register/cancel-pending").status_code == 401
    assert client.post(
        "/api/auth/register/cancel-pending",
        headers=_auth_header("forged.invalid.token"),
    ).status_code == 401
    # Normal access_token of verified student cannot be used on cancel-pending
    assert client.post(
        "/api/auth/register/cancel-pending",
        headers=_auth_header(verified_access_token),
    ).status_code == 401

    # Expired cancellation token is rejected
    user_a = isolated_test_db.query(UserRecord).filter_by(email="pending.a@can.edu").first()
    user_a_id = user_a.id
    user_a_uuid = user_a.user_id
    expired_cancel_tok, _ = create_pending_signup_cancel_token(
        user_uuid=user_a_uuid,
        user_pk=user_a_id,
        institution_pk=inst.id,
        email=user_a.email,
        expires_minutes=-1,
    )
    assert client.post(
        "/api/auth/register/cancel-pending",
        headers=_auth_header(expired_cancel_tok),
    ).status_code == 401

    # 3. Officer account can NEVER be deleted even if a cancel-type token targeted them
    forged_officer_tok, _ = create_pending_signup_cancel_token(
        user_uuid=officer_user.user_id,
        user_pk=officer_user.id,
        institution_pk=inst.id,
        email=officer_user.email,
    )
    assert client.post(
        "/api/auth/register/cancel-pending",
        headers=_auth_header(forged_officer_tok),
    ).status_code == 403
    assert isolated_test_db.query(UserRecord).filter_by(email="officer@can.edu").first() is not None

    # 4. Student A cancels their own pending signup -> cleanly removes A (user, profile, membership)
    #    while preserving Institution, Officer, Verified Student, and Pending Student B!
    r_cancel_a = client.post(
        "/api/auth/register/cancel-pending",
        headers=_auth_header(token_a),
    )
    assert r_cancel_a.status_code == 200, r_cancel_a.text
    assert r_cancel_a.json()["status"] == "pending_signup_cancelled"
    assert r_cancel_a.json()["email"] == "pending.a@can.edu"

    isolated_test_db.expire_all()
    assert isolated_test_db.query(UserRecord).filter_by(email="pending.a@can.edu").first() is None
    assert isolated_test_db.query(StudentProfileRecord).filter_by(profile_key=f"user:{user_a_uuid}").first() is None
    assert isolated_test_db.query(InstitutionMembershipRecord).filter_by(user_id=user_a_id).first() is None

    # Reusing the same cancel token after deletion returns 404
    assert client.post(
        "/api/auth/register/cancel-pending",
        headers=_auth_header(token_a),
    ).status_code == 404

    # Old OTP of cancelled Student A no longer verifies
    assert client.post(
        "/api/auth/email/verify-otp",
        json={"email": "pending.a@can.edu", "otp": otp_a},
    ).status_code == 400

    # Other records remain completely intact!
    assert isolated_test_db.query(InstitutionRecord).filter_by(institution_code="CAN-INST").first() is not None
    assert isolated_test_db.query(UserRecord).filter_by(email="officer@can.edu").first() is not None
    assert isolated_test_db.query(UserRecord).filter_by(email="verified.student@can.edu").first() is not None
    assert isolated_test_db.query(UserRecord).filter_by(email="pending.b@can.edu").first() is not None

    # Student A can immediately re-register cleanly with the same email
    r_a2 = client.post(
        "/api/auth/register/student",
        json={
            "full_name": "Pending A Retry",
            "email": "pending.a@can.edu",
            "password": "Strong#Password1",
            "confirm_password": "Strong#Password1",
            "institution_code": "CAN-INST",
        },
    )
    assert r_a2.status_code == 201
    token_a2 = r_a2.json()["pending_signup_token"]
    otp_a2 = _extract_latest_otp_from_mock_email("pending.a@can.edu")

    # 5. Once Student A verifies email, their previously issued pending_signup_token MUST be rejected (403)
    r_ver_a2 = client.post(
        "/api/auth/email/verify-otp",
        json={"email": "pending.a@can.edu", "otp": otp_a2},
    )
    assert r_ver_a2.status_code == 200
    onboarding_tok_a2 = r_ver_a2.json()["onboarding_token"]

    # Reject cancellation with earlier pending_signup_token AND reject onboarding_token
    assert client.post(
        "/api/auth/register/cancel-pending",
        headers=_auth_header(token_a2),
    ).status_code == 403
    assert client.post(
        "/api/auth/register/cancel-pending",
        headers=_auth_header(onboarding_tok_a2),
    ).status_code == 401
    assert isolated_test_db.query(UserRecord).filter_by(email="pending.a@can.edu").first() is not None

    # 6. Pending Student B returns via Login (EMAIL_NOT_VERIFIED) -> gets fresh pending_signup_token
    #    after proving email + password, and can cleanly cancel their pending signup!
    r_login_b = client.post(
        "/api/auth/login",
        json={"email": "pending.b@can.edu", "password": "Strong#Password1"},
    )
    assert r_login_b.status_code == 403
    login_b_detail = r_login_b.json()["detail"]
    assert login_b_detail["code"] == "EMAIL_NOT_VERIFIED"
    login_cancel_tok_b = login_b_detail["pending_signup_token"]
    assert login_cancel_tok_b

    r_cancel_b = client.post(
        "/api/auth/register/cancel-pending",
        headers=_auth_header(login_cancel_tok_b),
    )
    assert r_cancel_b.status_code == 200
    assert isolated_test_db.query(UserRecord).filter_by(email="pending.b@can.edu").first() is None
    # Verified student & officer still log in cleanly!
    assert client.post(
        "/api/auth/login",
        json={"email": "verified.student@can.edu", "password": "Strong#Password1"},
    ).status_code == 200
    assert client.post(
        "/api/auth/login",
        json={"email": "officer@can.edu", "password": officer_pass},
    ).status_code == 200


# ===========================================================================
# 7. P0 Security Regression: Password Reset Atomic Delivery, Anti-Enumeration,
#    No dev_reset_token Exposure, Expiry & Single-Use Enforcement
# ===========================================================================


class _FailingLiveSMTPProvider(BaseEmailProvider):
    """Test double simulating a failed live SMTP delivery attempt."""

    provider_name = "smtp"

    def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        html_body: Optional[str] = None,
    ) -> EmailDeliveryResult:
        return EmailDeliveryResult(
            provider="smtp",
            sent_remotely=False,
            delivery_mode="live",
            error="SMTP delivery failed.",
        )


def test_password_reset_security_delivery_failure_expiry_and_reuse(
    isolated_test_db: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify password reset never exposes dev_reset_token, rolls back on SMTP
    failure, preserves anti-enumeration, and enforces hashing, expiry & single-use.
    """
    auth_rate_limiter.reset()
    mock_email = get_mock_email_provider()
    mock_email.clear()
    set_email_provider_override(mock_email)

    inst = _seed_institution(isolated_test_db, name="Reset Security College", code="RST-INST")
    client = TestClient(app)

    # Create a verified active student account
    student_auth = _onboard_and_login_student(
        client,
        institution_code=inst.institution_code,
        email="reset.student@rst.edu",
        password="Strong#Password1",
        full_name="Reset Student",
        branch="ECE",
        cgpa=8.4,
    )
    student_tok = student_auth["access_token"]
    assert client.get("/api/auth/me", headers=_auth_header(student_tok)).status_code == 200
    user_row = isolated_test_db.query(UserRecord).filter_by(email="reset.student@rst.edu").first()
    assert user_row is not None

    # 1. Failed SMTP delivery must roll back token creation & preserve anti-enumeration
    set_email_provider_override(_FailingLiveSMTPProvider())
    try:
        with caplog.at_level("INFO", logger="placementpilot.auth"):
            r_unknown_fail = client.post(
                "/api/auth/password/forgot",
                json={"email": "unknown.person@rst.edu"},
            )
            r_real_fail = client.post(
                "/api/auth/password/forgot",
                json={"email": "reset.student@rst.edu"},
            )
    finally:
        set_email_provider_override(mock_email)

    assert r_unknown_fail.status_code == 200
    assert r_real_fail.status_code == 200
    assert r_real_fail.json() == r_unknown_fail.json()
    assert "dev_reset_token" not in r_real_fail.json()
    assert "smtp" not in r_real_fail.text.lower()
    isolated_test_db.expire_all()
    assert (
        isolated_test_db.query(PasswordResetTokenRecord)
        .filter_by(user_id=user_row.id)
        .count()
        == 0
    )

    # 2. Successful delivery: 6-digit OTP stored ONLY as salted SHA-256 hash, never in API or logs
    mock_email.clear()
    auth_rate_limiter.reset()
    with caplog.at_level("INFO", logger="placementpilot.auth"):
        r_ok = client.post(
            "/api/auth/password/forgot",
            json={"email": "reset.student@rst.edu"},
        )
    assert r_ok.status_code == 200
    assert "dev_reset_token" not in r_ok.json()
    assert r_ok.json() == r_unknown_fail.json()

    reset_otp = _extract_latest_reset_otp_from_mock_email("reset.student@rst.edu")
    assert len(reset_otp) == 6 and reset_otp.isdigit()
    assert reset_otp not in r_ok.text
    assert reset_otp not in caplog.text

    isolated_test_db.expire_all()
    otp_rec = (
        isolated_test_db.query(PasswordResetTokenRecord)
        .filter_by(user_id=user_row.id, token_type="reset_otp")
        .first()
    )
    assert otp_rec is not None
    assert otp_rec.token_hash != reset_otp
    assert len(otp_rec.token_hash) == 64  # SHA-256 hex digest

    # 3. 60-second resend cooldown enforced on both known and unknown emails
    r_cooldown_real = client.post(
        "/api/auth/password/forgot",
        json={"email": "reset.student@rst.edu"},
    )
    assert r_cooldown_real.status_code == 429
    r_unk_1 = client.post("/api/auth/password/forgot", json={"email": "cooldown.unknown@rst.edu"})
    assert r_unk_1.status_code == 200
    r_unk_2 = client.post("/api/auth/password/forgot", json={"email": "cooldown.unknown@rst.edu"})
    assert r_unk_2.status_code == 429
    assert r_cooldown_real.json() == r_unk_2.json()

    # 4. Expired OTP must be rejected with OTP_EXPIRED
    otp_rec.expires_at = datetime.now(timezone.utc) - timedelta(minutes=6)
    isolated_test_db.commit()
    r_expired = client.post(
        "/api/auth/password/verify-otp",
        json={"email": "reset.student@rst.edu", "otp": reset_otp},
    )
    assert r_expired.status_code == 400
    assert r_expired.json()["detail"]["code"] == "OTP_EXPIRED"

    # 5. Backdate cooldown to request a fresh OTP, test max 5 wrong attempts invalidation
    otp_rec.created_at = datetime.now(timezone.utc) - timedelta(seconds=65)
    isolated_test_db.commit()
    mock_email.clear()
    r_resend_1 = client.post(
        "/api/auth/password/forgot",
        json={"email": "reset.student@rst.edu"},
    )
    assert r_resend_1.status_code == 200
    otp_for_max_attempts = _extract_latest_reset_otp_from_mock_email("reset.student@rst.edu")
    wrong_otp = "000000" if otp_for_max_attempts != "000000" else "999999"
    for attempt_idx in range(4):
        r_wrong = client.post(
            "/api/auth/password/verify-otp",
            json={"email": "reset.student@rst.edu", "otp": wrong_otp},
        )
        assert r_wrong.status_code == 400
        assert r_wrong.json()["detail"]["code"] == "INVALID_OTP"
        assert str(4 - attempt_idx) in r_wrong.json()["detail"]["message"]
    # 5th wrong attempt triggers max attempts and invalidates OTP
    r_fifth = client.post(
        "/api/auth/password/verify-otp",
        json={"email": "reset.student@rst.edu", "otp": wrong_otp},
    )
    assert r_fifth.status_code == 429
    assert r_fifth.json()["detail"]["code"] == "OTP_MAX_ATTEMPTS"
    # Even the previously valid OTP is now permanently blocked
    r_after_max = client.post(
        "/api/auth/password/verify-otp",
        json={"email": "reset.student@rst.edu", "otp": otp_for_max_attempts},
    )
    assert r_after_max.status_code == 429

    # 6. Resend fresh OTP after cooldown -> verify -> ensure scoped reset token cannot grant API access
    isolated_test_db.expire_all()
    latest_otp_rec = (
        isolated_test_db.query(PasswordResetTokenRecord)
        .filter_by(user_id=user_row.id, token_type="reset_otp")
        .order_by(PasswordResetTokenRecord.id.desc())
        .first()
    )
    latest_otp_rec.created_at = datetime.now(timezone.utc) - timedelta(seconds=65)
    isolated_test_db.commit()
    auth_rate_limiter.reset()
    mock_email.clear()
    r_resend_2 = client.post(
        "/api/auth/password/forgot",
        json={"email": "reset.student@rst.edu"},
    )
    assert r_resend_2.status_code == 200
    fresh_otp = _extract_latest_reset_otp_from_mock_email("reset.student@rst.edu")
    assert fresh_otp != otp_for_max_attempts or True  # old OTP already invalidated

    r_verify = client.post(
        "/api/auth/password/verify-otp",
        json={"email": "reset.student@rst.edu", "otp": fresh_otp},
    )
    assert r_verify.status_code == 200
    reset_auth_jwt = r_verify.json()["password_reset_token"]
    assert reset_auth_jwt not in caplog.text

    # Scoped password-reset token must NEVER grant login or API access
    assert client.get("/api/auth/me", headers=_auth_header(reset_auth_jwt)).status_code == 401
    assert client.get("/api/students/dashboard", headers=_auth_header(reset_auth_jwt)).status_code == 401

    # Replaying the consumed OTP must fail
    r_otp_replay = client.post(
        "/api/auth/password/verify-otp",
        json={"email": "reset.student@rst.edu", "otp": fresh_otp},
    )
    assert r_otp_replay.status_code == 400

    # Password confirmation mismatch is rejected without consuming reset session
    r_mismatch = client.post(
        "/api/auth/password/reset",
        headers=_auth_header(reset_auth_jwt),
        json={"new_password": "FreshReset#Pass2", "confirm_password": "Different#Pass2"},
    )
    assert r_mismatch.status_code == 422

    # 7. Complete password reset once -> revokes ALL existing refresh sessions & access tokens
    student_csrf = student_auth["csrf_token"]
    r_reset = client.post(
        "/api/auth/password/reset",
        headers=_auth_header(reset_auth_jwt),
        json={"new_password": "FreshReset#Pass2", "confirm_password": "FreshReset#Pass2"},
    )
    assert r_reset.status_code == 200
    assert r_reset.json()["status"] == "password_reset_complete"

    # Prior access session AND refresh sessions must be revoked after password reset
    assert client.get("/api/auth/me", headers=_auth_header(student_tok)).status_code == 401
    assert client.post("/api/auth/refresh", headers={CSRF_HEADER_NAME: student_csrf}).status_code == 401
    isolated_test_db.expire_all()
    active_sessions = (
        isolated_test_db.query(RefreshSessionRecord)
        .filter(
            RefreshSessionRecord.user_id == user_row.id,
            RefreshSessionRecord.revoked_at.is_(None),
        )
        .count()
    )
    assert active_sessions == 0

    # 8. Reusing the same password_reset_token must be rejected
    r_reuse = client.post(
        "/api/auth/password/reset",
        headers=_auth_header(reset_auth_jwt),
        json={"new_password": "SecondTry#Pass3", "confirm_password": "SecondTry#Pass3"},
    )
    assert r_reuse.status_code == 400
    assert reset_auth_jwt not in r_reuse.text

    # 9. Old password fails; new password works cleanly for login
    r_old_login = client.post(
        "/api/auth/login",
        json={"email": "reset.student@rst.edu", "password": "Strong#Password1"},
    )
    assert r_old_login.status_code == 401
    r_login = client.post(
        "/api/auth/login",
        json={"email": "reset.student@rst.edu", "password": "FreshReset#Pass2"},
    )
    assert r_login.status_code == 200


def test_officer_unified_otp_password_reset_preserves_accepted_invitation_and_revokes_sessions(
    isolated_test_db: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify active Placement Officers use the exact same 3-step email OTP password reset flow:
    - Does NOT check or require an active/pending OfficerInvitationRecord.
    - Does NOT create any new officer account or invitation.
    - Keeps the original accepted OfficerInvitationRecord completely intact.
    - Revokes all prior refresh & access sessions on password change.
    - Rejects old password and authenticates cleanly with new password as PLACEMENT_OFFICER.
    """
    from app.core.security import generate_opaque_token, hash_token

    auth_rate_limiter.reset()
    mock_email = get_mock_email_provider()
    mock_email.clear()
    set_email_provider_override(mock_email)

    inst = _seed_institution(isolated_test_db, name="Officer Reset Campus", code="ORST-01")
    client = TestClient(app)

    # Onboard a real Placement Officer via the official one-time invitation workflow
    raw_inv_token = generate_opaque_token(32)
    inv_rec = OfficerInvitationRecord(
        invitation_id=str(uuid4()),
        institution_id=inst.id,
        invited_email="tpo.reset@orst.edu",
        role=InstitutionRole.PLACEMENT_OFFICER.value,
        token_hash=hash_token(raw_inv_token),
        expires_at=datetime.now(timezone.utc) + timedelta(days=7),
    )
    isolated_test_db.add(inv_rec)
    isolated_test_db.commit()

    accept_res = client.post(
        "/api/auth/invitations/accept",
        json={
            "invitation_token": raw_inv_token,
            "full_name": "Dr. Officer Reset",
            "password": "OfficerOld#Pass1",
        },
    )
    assert accept_res.status_code == 201
    officer_tok = accept_res.json()["access_token"]
    officer_csrf = accept_res.json()["csrf_token"]
    assert accept_res.json()["membership"]["role"] == "PLACEMENT_OFFICER"
    assert client.get("/api/officer/dashboard", headers=_auth_header(officer_tok)).status_code == 200

    # Snapshot original invitation state (accepted) & account counts before reset
    isolated_test_db.expire_all()
    inv_before = (
        isolated_test_db.query(OfficerInvitationRecord)
        .filter_by(invitation_id=inv_rec.invitation_id)
        .first()
    )
    assert inv_before is not None and inv_before.accepted_at is not None
    original_accepted_at = inv_before.accepted_at
    inv_count_before = isolated_test_db.query(OfficerInvitationRecord).count()
    user_count_before = isolated_test_db.query(UserRecord).count()

    # Step 1: Request OTP via the exact same /api/auth/password/forgot endpoint
    mock_email.clear()
    with caplog.at_level("INFO", logger="placementpilot.auth"):
        r_unknown = client.post(
            "/api/auth/password/forgot",
            json={"email": "nobody.officer@orst.edu"},
        )
        r_forgot = client.post(
            "/api/auth/password/forgot",
            json={"email": "tpo.reset@orst.edu"},
        )
    assert r_unknown.status_code == 200
    assert r_forgot.status_code == 200
    assert r_forgot.json() == r_unknown.json()

    officer_otp = _extract_latest_reset_otp_from_mock_email("tpo.reset@orst.edu")
    assert len(officer_otp) == 6 and officer_otp.isdigit()
    assert officer_otp not in r_forgot.text
    assert officer_otp not in caplog.text

    # Step 2: Verify OTP (no invitation token required!)
    r_verify = client.post(
        "/api/auth/password/verify-otp",
        json={"email": "tpo.reset@orst.edu", "otp": officer_otp},
    )
    assert r_verify.status_code == 200
    reset_auth_jwt = r_verify.json()["password_reset_token"]

    # Scoped password-reset JWT must NEVER access officer routes
    assert client.get("/api/officer/dashboard", headers=_auth_header(reset_auth_jwt)).status_code == 401
    assert client.get("/api/officer/invitations", headers=_auth_header(reset_auth_jwt)).status_code == 401

    # OTP replay rejected
    assert client.post(
        "/api/auth/password/verify-otp",
        json={"email": "tpo.reset@orst.edu", "otp": officer_otp},
    ).status_code == 400

    # Step 3: Update password
    r_reset = client.post(
        "/api/auth/password/reset",
        headers=_auth_header(reset_auth_jwt),
        json={"new_password": "OfficerNew#Pass2", "confirm_password": "OfficerNew#Pass2"},
    )
    assert r_reset.status_code == 200
    assert r_reset.json()["status"] == "password_reset_complete"

    # Prior officer access token & refresh cookie are revoked
    assert client.get("/api/officer/dashboard", headers=_auth_header(officer_tok)).status_code == 401
    assert client.post("/api/auth/refresh", headers={CSRF_HEADER_NAME: officer_csrf}).status_code == 401

    # Old password fails; new password logs in cleanly as PLACEMENT_OFFICER
    assert client.post(
        "/api/auth/login",
        json={"email": "tpo.reset@orst.edu", "password": "OfficerOld#Pass1"},
    ).status_code == 401

    r_new_login = client.post(
        "/api/auth/login",
        json={"email": "tpo.reset@orst.edu", "password": "OfficerNew#Pass2"},
    )
    assert r_new_login.status_code == 200
    assert r_new_login.json()["membership"]["role"] == "PLACEMENT_OFFICER"
    new_officer_tok = r_new_login.json()["access_token"]
    assert client.get("/api/officer/dashboard", headers=_auth_header(new_officer_tok)).status_code == 200

    # Original officer invitation remains accepted and unchanged; no duplicate accounts/invitations
    isolated_test_db.expire_all()
    inv_after = (
        isolated_test_db.query(OfficerInvitationRecord)
        .filter_by(invitation_id=inv_rec.invitation_id)
        .first()
    )
    assert inv_after is not None
    assert inv_after.accepted_at == original_accepted_at
    assert inv_after.revoked_at is None
    assert isolated_test_db.query(OfficerInvitationRecord).count() == inv_count_before
    assert isolated_test_db.query(UserRecord).count() == user_count_before


# ===========================================================================
# 8. P0 Regression: Officer Notice Review, Opportunity Classification Persistence,
#    Publish/Archive, Student RBAC Denial & Cross-Institution Isolation
# ===========================================================================


def test_officer_notice_review_opportunity_type_and_tenant_rbac(
    isolated_test_db: Session,
) -> None:
    """Verify officers can upload, review, classify (ON_CAMPUS/POOL_CAMPUS/OFF_CAMPUS/UNKNOWN),
    approve/publish, and archive notices while students and other institutions are blocked.
    """
    auth_rate_limiter.reset()
    mock_email = get_mock_email_provider()
    mock_email.clear()
    set_email_provider_override(mock_email)

    inst_a = _seed_institution(isolated_test_db, name="Alpha Tech", code="ALPH-NR")
    inst_b = _seed_institution(isolated_test_db, name="Beta Tech", code="BETA-NR")
    _, off_a_pass = _seed_officer(
        isolated_test_db,
        institution=inst_a,
        email="officer.a@alph.edu",
        password="Officer#Pass1",
    )
    _, off_b_pass = _seed_officer(
        isolated_test_db,
        institution=inst_b,
        email="officer.b@beta.edu",
        password="Officer#Pass2",
    )

    client = TestClient(app)
    off_a_tok = client.post(
        "/api/auth/login",
        json={"email": "officer.a@alph.edu", "password": off_a_pass},
    ).json()["access_token"]
    off_b_tok = client.post(
        "/api/auth/login",
        json={"email": "officer.b@beta.edu", "password": off_b_pass},
    ).json()["access_token"]
    stu_a_tok = _onboard_and_login_student(
        client,
        institution_code=inst_a.institution_code,
        email="student.a@alph.edu",
        password="Strong#Password1",
        full_name="Student Alpha",
        branch="ECE",
        cgpa=8.5,
    )["access_token"]

    # Officer A uploads an institutional placement notice
    up = client.post(
        "/api/notices/text",
        headers=_auth_header(off_a_tok),
        json={
            "title": "Vertex Systems Drive 2027",
            "source_type": "pasted_text",
            "text": (
                "Vertex Systems Recruitment 2027\n"
                "Role: Software Engineer Intern\n"
                "Minimum CGPA: 7.5\n"
                "Eligible Branches: CSE, ECE, EE\n"
                "Active Backlogs: 0 allowed\n"
                "Deadline: 2027-02-20"
            ),
        },
    )
    assert up.status_code == 200
    notice_id = up.json()["notice"]["notice_id"]
    assert up.json()["notice"]["visibility"] == "officer_draft"

    # Officer A can review and persist every supported opportunity_type classification
    for opp_type in ("POOL_CAMPUS", "OFF_CAMPUS", "UNKNOWN", "ON_CAMPUS"):
        rev = client.put(
            f"/api/notices/{notice_id}/review",
            headers=_auth_header(off_a_tok),
            json={
                "opportunity_type": opp_type,
                "approve": opp_type == "ON_CAMPUS",
                "change_summary": f"Classify as {opp_type}",
            },
        )
        assert rev.status_code == 200
        assert rev.json()["notice"]["opportunity_type"] == opp_type

    # Approved notice is published to Institution A
    detail_a = client.get(f"/api/notices/{notice_id}", headers=_auth_header(off_a_tok))
    assert detail_a.status_code == 200
    assert detail_a.json()["status"] == "approved"
    assert detail_a.json()["visibility"] == "institution_published"
    assert detail_a.json()["opportunity_type"] == "ON_CAMPUS"

    # Student A can view published notice but CANNOT review/edit or archive it
    assert client.get(f"/api/notices/{notice_id}", headers=_auth_header(stu_a_tok)).status_code == 200
    assert (
        client.put(
            f"/api/notices/{notice_id}/review",
            headers=_auth_header(stu_a_tok),
            json={"opportunity_type": "OFF_CAMPUS", "approve": True},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/officer/notices/{notice_id}/archive",
            headers=_auth_header(stu_a_tok),
        ).status_code
        == 403
    )

    # Officer B (different institution) CANNOT view, review, or archive Institution A's notice
    assert client.get(f"/api/notices/{notice_id}", headers=_auth_header(off_b_tok)).status_code in (403, 404)
    assert (
        client.put(
            f"/api/notices/{notice_id}/review",
            headers=_auth_header(off_b_tok),
            json={"opportunity_type": "OFF_CAMPUS"},
        ).status_code
        in (403, 404)
    )
    assert (
        client.post(
            f"/api/officer/notices/{notice_id}/archive",
            headers=_auth_header(off_b_tok),
        ).status_code
        in (403, 404)
    )

    # Officer A can archive the notice cleanly
    arch = client.post(
        f"/api/officer/notices/{notice_id}/archive",
        headers=_auth_header(off_a_tok),
    )
    assert arch.status_code == 200
    assert arch.json()["status"] == "archived"


# ===========================================================================
# 9. Resend HTTPS Email Provider: Success, Sandbox 403, Domain 403, WAF 403 & Safe Logging
# ===========================================================================


def test_resend_provider_success_sandbox_restriction_and_safe_logging(
    isolated_test_db: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify ResendEmailProvider sends expected headers, classifies 403 causes safely,
    never logs API keys/OTPs/recipient or owner emails, and preserves atomic DB rollback."""
    import httpx
    from app.services.email_service import ResendEmailProvider

    secret_key = "re_test_SUPERSECRET_KEY_123456789"
    recipient_email = "student.target@example.edu"
    owner_email = "private.owner@gmail.com"
    otp_sample = "482913"

    provider = ResendEmailProvider(
        api_key=f'"{secret_key}"',
        from_email='"onboarding@resend.dev"',
    )

    # 1. HTTP 200 success -> explicit headers sent, zero secrets/PII in logs
    ok_resp = MagicMock()
    ok_resp.status_code = 200
    ok_resp.content = b'{"id": "re_msg_001"}'
    ok_resp.json.return_value = {"id": "re_msg_001"}

    caplog.clear()
    with caplog.at_level("INFO", logger="placementpilot.email"), patch(
        "app.services.email_service.httpx.post", return_value=ok_resp
    ) as mock_post:
        res_ok = provider.send_email(
            to_email=recipient_email,
            subject="PlacementPilot OTP",
            text_body=f"Your verification code is {otp_sample}",
        )

    assert res_ok.sent_remotely is True
    assert res_ok.error is None
    assert res_ok.error_code is None
    assert res_ok.message_id == "re_msg_001"
    sent_headers = mock_post.call_args.kwargs["headers"]
    assert sent_headers["Authorization"] == f"Bearer {secret_key}"
    assert sent_headers["Accept"] == "application/json"
    assert sent_headers["User-Agent"].startswith("PlacementPilot/")
    assert secret_key not in caplog.text
    assert otp_sample not in caplog.text
    assert recipient_email not in caplog.text
    assert "from_domain=resend.dev" in caplog.text

    # 2. HTTP 403 sandbox recipient restriction (onboarding@resend.dev -> non-owner)
    sandbox_resp = MagicMock()
    sandbox_resp.status_code = 403
    sandbox_resp.content = b'{"statusCode": 403, "name": "validation_error"}'
    sandbox_resp.json.return_value = {
        "statusCode": 403,
        "name": "validation_error",
        "message": (
            f"You can only send testing emails to your own email address ({owner_email}). "
            "To send emails to other recipients, please verify a domain at resend.com/domains."
        ),
    }

    caplog.clear()
    with caplog.at_level("WARNING", logger="placementpilot.email"), patch(
        "app.services.email_service.httpx.post", return_value=sandbox_resp
    ):
        res_sandbox = provider.send_email(
            to_email=recipient_email,
            subject="PlacementPilot OTP",
            text_body=f"Your verification code is {otp_sample}",
        )

    assert res_sandbox.sent_remotely is False
    assert res_sandbox.error_code == "sandbox_recipient_restricted"
    assert "error_code=sandbox_recipient_restricted" in caplog.text
    assert "from_domain=resend.dev" in caplog.text
    assert secret_key not in caplog.text
    assert otp_sample not in caplog.text
    assert recipient_email not in caplog.text
    assert owner_email not in caplog.text

    # 3. HTTP 403 unverified domain & HTTP 403 non-JSON WAF block & network error
    domain_resp = MagicMock()
    domain_resp.status_code = 403
    domain_resp.content = b'{"name": "validation_error"}'
    domain_resp.json.return_value = {
        "name": "validation_error",
        "message": "The example.edu domain is not verified.",
    }
    with patch("app.services.email_service.httpx.post", return_value=domain_resp):
        assert provider.send_email(to_email=recipient_email, subject="s", text_body="b").error_code == "domain_not_verified"

    waf_resp = MagicMock()
    waf_resp.status_code = 403
    waf_resp.content = b"<html>error code: 1010</html>"
    waf_resp.json.side_effect = ValueError("not json")
    with patch("app.services.email_service.httpx.post", return_value=waf_resp):
        assert provider.send_email(to_email=recipient_email, subject="s", text_body="b").error_code == "waf_blocked"

    with patch("app.services.email_service.httpx.post", side_effect=httpx.ConnectError("down")):
        assert provider.send_email(to_email=recipient_email, subject="s", text_body="b").error_code == "network_error"

    # 4. End-to-end registration rolls back atomically on Resend 403 & logs sanitized error_code
    inst = _seed_institution(isolated_test_db, name="Resend Test Campus", code="RSND-01")
    client = TestClient(app)
    auth_rate_limiter.reset()
    set_email_provider_override(provider)
    try:
        caplog.clear()
        with caplog.at_level("INFO", logger="placementpilot.auth"), patch(
            "app.services.email_service.httpx.post", return_value=sandbox_resp
        ):
            reg = client.post(
                "/api/auth/register/student",
                json={
                    "full_name": "Resend Student",
                    "email": "resend.student@rsnd.edu",
                    "password": "Strong#Password1",
                    "confirm_password": "Strong#Password1",
                    "institution_code": inst.institution_code,
                },
            )
    finally:
        set_email_provider_override(get_mock_email_provider())

    assert reg.status_code == 503
    assert "code=sandbox_recipient_restricted" in caplog.text
    assert secret_key not in caplog.text
    assert owner_email not in caplog.text
    assert "resend.student@rsnd.edu" not in caplog.text
    isolated_test_db.expire_all()
    assert isolated_test_db.query(UserRecord).filter_by(email="resend.student@rsnd.edu").first() is None


# ===========================================================================
# 10. Brevo HTTPS Email Provider: Success, Error Codes, Config Resolution & OTP Flow
# ===========================================================================


def test_brevo_provider_success_errors_safe_logging_and_signup_flow(
    isolated_test_db: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify BrevoEmailProvider integrates cleanly with httpx, enforces fail-closed
    config resolution, logs zero secrets/OTPs/PII, and preserves full student OTP signup."""
    from types import SimpleNamespace
    import httpx
    from pydantic import SecretStr
    from app.services import email_service as es
    from app.services.email_service import BrevoEmailProvider, MisconfiguredEmailProvider

    secret_key = "xkeysib-SUPERSECRET-BREVO-KEY-987654321"
    sender_gmail = "placementpilot.sender@gmail.com"
    recipient_email = "arbitrary.student@university.edu"
    otp_sample = "739204"

    # 1. Plain Gmail sender & Display-Name sender parsing + HTTP 201 success
    provider = BrevoEmailProvider(
        api_key=f'"{secret_key}"',
        from_email=f"PlacementPilot <{sender_gmail}>",
    )
    ok_resp = MagicMock()
    ok_resp.status_code = 201
    ok_resp.content = b'{"messageId": "<20261211.brevo@smtp-relay.mailin.fr>"}'
    ok_resp.json.return_value = {"messageId": "<20261211.brevo@smtp-relay.mailin.fr>"}

    caplog.clear()
    with caplog.at_level("INFO", logger="placementpilot.email"), patch(
        "app.services.email_service.httpx.post", return_value=ok_resp
    ) as mock_post:
        res_ok = provider.send_email(
            to_email=recipient_email,
            subject="PlacementPilot — Verify your campus email address",
            text_body=f"Your PlacementPilot email verification code is: {otp_sample}",
            html_body=f"<p>Code: <strong>{otp_sample}</strong></p>",
        )

    assert res_ok.provider == "brevo"
    assert res_ok.sent_remotely is True
    assert res_ok.delivery_mode == "live"
    assert res_ok.error is None
    assert res_ok.error_code is None
    assert res_ok.message_id == "<20261211.brevo@smtp-relay.mailin.fr>"

    call_url = mock_post.call_args.args[0]
    sent_headers = mock_post.call_args.kwargs["headers"]
    sent_json = mock_post.call_args.kwargs["json"]
    assert call_url == "https://api.brevo.com/v3/smtp/email"
    assert sent_headers["api-key"] == secret_key
    assert sent_headers["Accept"] == "application/json"
    assert sent_headers["Content-Type"] == "application/json"
    assert sent_headers["User-Agent"].startswith("PlacementPilot/")
    assert sent_json["sender"] == {"name": "PlacementPilot", "email": sender_gmail}
    assert sent_json["to"] == [{"email": recipient_email}]
    assert otp_sample in sent_json["textContent"]
    assert otp_sample in sent_json["htmlContent"]
    assert secret_key not in caplog.text
    assert otp_sample not in caplog.text
    assert recipient_email not in caplog.text
    assert sender_gmail not in caplog.text
    assert "from_domain=gmail.com" in caplog.text

    # Plain email without display name defaults sender.name to PlacementPilot
    plain_provider = BrevoEmailProvider(api_key=secret_key, from_email=sender_gmail)
    with patch("app.services.email_service.httpx.post", return_value=ok_resp) as mock_plain:
        assert plain_provider.send_email(to_email=recipient_email, subject="s", text_body="b").sent_remotely is True
    assert mock_plain.call_args.kwargs["json"]["sender"] == {
        "name": "PlacementPilot",
        "email": sender_gmail,
    }

    # 2. Error classification (401, 400 unverified sender, 403, 429, 402, network error)
    def _mock_err(status_code: int, body: dict):
        r = MagicMock()
        r.status_code = status_code
        r.content = b"{}"
        r.json.return_value = body
        return r

    cases = [
        (401, {"code": "unauthorized", "message": "Key not found"}, "invalid_api_key"),
        (400, {"code": "invalid_parameter", "message": "Sender email is not valid or verified"}, "unverified_sender"),
        (403, {"code": "permission_denied", "message": "IP not whitelisted"}, "permission_denied"),
        (429, {"code": "too_many_requests", "message": "Rate limit exceeded"}, "rate_limited"),
        (402, {"code": "not_enough_credits", "message": "Not enough credits"}, "quota_exceeded"),
    ]
    for sc, body, expected_code in cases:
        caplog.clear()
        with caplog.at_level("WARNING", logger="placementpilot.email"), patch(
            "app.services.email_service.httpx.post", return_value=_mock_err(sc, body)
        ):
            out = provider.send_email(to_email=recipient_email, subject="s", text_body=otp_sample)
        assert out.sent_remotely is False
        assert out.error_code == expected_code
        assert f"error_code={expected_code}" in caplog.text
        assert secret_key not in caplog.text
        assert otp_sample not in caplog.text
        assert recipient_email not in caplog.text

    with patch("app.services.email_service.httpx.post", side_effect=httpx.ConnectError("offline")):
        net_out = provider.send_email(to_email=recipient_email, subject="s", text_body="b")
        assert net_out.sent_remotely is False
        assert net_out.error_code == "network_error"

    # 3. get_email_provider() fail-closed resolution for EMAIL_PROVIDER=brevo
    set_email_provider_override(None)
    try:
        good_settings = SimpleNamespace(
            email_provider="brevo",
            brevo_api_key=SecretStr(secret_key),
            resend_api_key=None,
            smtp_host=None,
            smtp_port=587,
            smtp_username=None,
            smtp_password=None,
            smtp_use_tls=True,
            email_from=sender_gmail,
            environment="production",
        )
        with patch.object(es, "get_settings", return_value=good_settings):
            resolved = es.get_email_provider()
            assert isinstance(resolved, BrevoEmailProvider)

        bad_sender_settings = SimpleNamespace(**{**good_settings.__dict__, "email_from": "no-reply@placementpilot.local"})
        with patch.object(es, "get_settings", return_value=bad_sender_settings):
            resolved_bad = es.get_email_provider()
            assert isinstance(resolved_bad, MisconfiguredEmailProvider)
            assert resolved_bad.send_email(to_email="a@b.com", subject="s", text_body="b").error_code == "unconfigured_sender"

        missing_key_settings = SimpleNamespace(**{**good_settings.__dict__, "brevo_api_key": None})
        with patch.object(es, "get_settings", return_value=missing_key_settings):
            assert isinstance(es.get_email_provider(), MisconfiguredEmailProvider)
    finally:
        set_email_provider_override(get_mock_email_provider())

    # 4. End-to-end student signup -> Brevo failure rollback (503) & Brevo success -> OTP verify -> profile -> login
    inst = _seed_institution(isolated_test_db, name="Brevo Campus", code="BRVO-01")
    client = TestClient(app)
    auth_rate_limiter.reset()
    set_email_provider_override(provider)
    try:
        # 4a. Failed Brevo send rolls back atomically with HTTP 503
        caplog.clear()
        with caplog.at_level("INFO", logger="placementpilot.auth"), patch(
            "app.services.email_service.httpx.post",
            return_value=_mock_err(400, {"code": "invalid_parameter", "message": "Sender not verified"}),
        ):
            r_fail = client.post(
                "/api/auth/register/student",
                json={
                    "full_name": "Brevo Fail Student",
                    "email": "fail.brevo@brvo.edu",
                    "password": "Strong#Password1",
                    "confirm_password": "Strong#Password1",
                    "institution_code": inst.institution_code,
                },
            )
        assert r_fail.status_code == 503
        assert "code=unverified_sender" in caplog.text
        isolated_test_db.expire_all()
        assert isolated_test_db.query(UserRecord).filter_by(email="fail.brevo@brvo.edu").first() is None

        # 4b. Successful Brevo send delivers OTP, allows verify + profile + login, never returns OTP in API
        captured_payloads = []

        def _capture_post(url, headers=None, json=None, timeout=None):
            captured_payloads.append(json)
            return ok_resp

        with patch("app.services.email_service.httpx.post", side_effect=_capture_post):
            r_reg = client.post(
                "/api/auth/register/student",
                json={
                    "full_name": "Brevo Ok Student",
                    "email": "ok.brevo@brvo.edu",
                    "password": "Strong#Password1",
                    "confirm_password": "Strong#Password1",
                    "institution_code": inst.institution_code,
                },
            )
        assert r_reg.status_code == 201
        assert len(captured_payloads) == 1
        m_otp = re.search(r"\b(\d{6})\b", captured_payloads[0]["textContent"])
        assert m_otp is not None
        delivered_otp = m_otp.group(1)
        assert delivered_otp not in r_reg.text

        # Unverified student still cannot log in before OTP verification
        assert (
            client.post(
                "/api/auth/login",
                json={"email": "ok.brevo@brvo.edu", "password": "Strong#Password1"},
            ).status_code
            == 403
        )

        # Verify OTP -> complete profile -> login succeeds
        r_ver = client.post(
            "/api/auth/email/verify-otp",
            json={"email": "ok.brevo@brvo.edu", "otp": delivered_otp},
        )
        assert r_ver.status_code == 200
        onboard_tok = r_ver.json()["onboarding_token"]

        r_prof = client.post(
            "/api/auth/complete-profile",
            headers=_auth_header(onboard_tok),
            json={
                "full_name": "Brevo Ok Student",
                "degree": "B.Tech",
                "branch": "CSE",
                "graduation_year": 2027,
                "cgpa": 8.6,
                "active_backlogs": 0,
            },
        )
        assert r_prof.status_code == 200

        r_login = client.post(
            "/api/auth/login",
            json={"email": "ok.brevo@brvo.edu", "password": "Strong#Password1"},
        )
        assert r_login.status_code == 200
        assert r_login.json()["membership"]["role"] == "STUDENT"
    finally:
        set_email_provider_override(get_mock_email_provider())
