"""Comprehensive security & workflow tests for Placement Officer Bootstrap & Invitation Onboarding.

Verifies:
- First officer invitation bootstrapping via backend/scripts/bootstrap_institution.py
- One-time acceptance, hash-only DB storage, reuse prevention, expiry, and revocation
- Existing officer inviting additional officers via /api/officer/invitations
- Strict RBAC: students and unauthenticated users can NEVER create, list, or revoke invitations
- Strict cross-institution isolation between Institution A and Institution B officers
- Zero raw invitation token leakage in list responses, database rows, or auth logs
"""

import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import CSRF_HEADER_NAME, auth_rate_limiter, create_access_token, hash_password
from app.database.auth_models import (
    InstitutionMembershipRecord,
    InstitutionRecord,
    InstitutionRole,
    MembershipStatus,
    OfficerInvitationRecord,
    UserRecord,
)
from app.database.placement_models import StudentProfileRecord
from app.main import app

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from bootstrap_institution import (  # noqa: E402
    DEFAULT_DEMO_INSTITUTION_CODE,
    DEFAULT_DEMO_OFFICER_EMAIL,
    DEFAULT_DEMO_OFFICER_PASSWORD,
    _issue_bootstrap_officer_invitation,
    _revoke_bootstrap_officer_invitations,
    seed_demo_officer_environment,
)

pytestmark = pytest.mark.real_auth


def _seed_institution(db: Session, name: str, code: str) -> InstitutionRecord:
    inst = InstitutionRecord(
        institution_id=str(uuid4()),
        institution_name=name,
        institution_code=code.upper(),
        status="active",
        is_legacy=False,
    )
    db.add(inst)
    db.commit()
    db.refresh(inst)
    return inst


def _seed_student(db: Session, inst: InstitutionRecord, email: str) -> str:
    user = UserRecord(
        user_id=str(uuid4()),
        full_name="Campus Student",
        email=email.lower(),
        password_hash=hash_password("Strong#Pass1"),
        is_active=True,
        is_email_verified=True,
    )
    db.add(user)
    db.flush()
    db.add(
        InstitutionMembershipRecord(
            user_id=user.id,
            institution_id=inst.id,
            role=InstitutionRole.STUDENT.value,
            membership_status=MembershipStatus.ACTIVE.value,
        )
    )
    db.commit()
    tok, _ = create_access_token(
        user_uuid=user.user_id,
        user_pk=user.id,
        institution_pk=inst.id,
        institution_uuid=inst.institution_id,
        role=InstitutionRole.STUDENT.value,
    )
    return tok


def _auth(tok: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


def test_first_officer_bootstrap_invite_accept_manage_revoke_and_isolation(
    isolated_test_db: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """End-to-end verification of first-officer bootstrap + officer-to-officer invitations + RBAC/isolation."""
    caplog.set_level(logging.INFO, logger="placementpilot.auth")

    inst_a = _seed_institution(isolated_test_db, "Alpha Tech University", "ALPHA-U")
    inst_b = _seed_institution(isolated_test_db, "Beta Engineering College", "BETA-C")
    student_a_tok = _seed_student(isolated_test_db, inst_a, "student@alpha-u.edu")
    client = TestClient(app)

    # 1. Bootstrap first Placement Officer invitation for Institution Alpha
    inv_first, raw_first_token = _issue_bootstrap_officer_invitation(
        isolated_test_db,
        institution=inst_a,
        invited_email="tpo.lead@alpha-u.edu",
        expires_days=7,
    )
    isolated_test_db.commit()

    # DB stores ONLY SHA-256 hash, NEVER plaintext token
    db_inv = (
        isolated_test_db.query(OfficerInvitationRecord)
        .filter_by(invitation_id=inv_first.invitation_id)
        .first()
    )
    assert db_inv is not None
    assert db_inv.token_hash != raw_first_token
    assert len(db_inv.token_hash) == 64

    # 2. First Placement Officer accepts invitation via /api/auth/invitations/accept
    r_accept1 = client.post(
        "/api/auth/invitations/accept",
        json={
            "invitation_token": raw_first_token,
            "full_name": "Dr. Lead TPO",
            "password": "Strong#Officer1",
        },
    )
    assert r_accept1.status_code == 201, r_accept1.text
    b1 = r_accept1.json()
    assert b1["membership"]["role"] == "PLACEMENT_OFFICER"
    assert b1["institution"]["institution_code"] == "ALPHA-U"
    assert b1["user"]["email"] == "tpo.lead@alpha-u.edu"
    officer_a1_tok = b1["access_token"]

    # One-time token reuse MUST be rejected immediately with clear non-reusable + sign-in guidance
    inv_count_before_reuse = isolated_test_db.query(OfficerInvitationRecord).count()
    r_reuse = client.post(
        "/api/auth/invitations/accept",
        json={
            "invitation_token": raw_first_token,
            "full_name": "Attacker Reuse",
            "password": "Strong#Officer1",
        },
    )
    assert r_reuse.status_code == 400
    reuse_detail = r_reuse.json()["detail"].lower()
    assert "already been accepted" in reuse_detail
    assert "cannot be reused" in reuse_detail
    assert "sign in" in reuse_detail
    # Never auto-generate a new invitation on failure
    assert isolated_test_db.query(OfficerInvitationRecord).count() == inv_count_before_reuse

    # Existing Placement Officer signs in via the shared /api/auth/login endpoint (NOT /officer-invite)
    r_off_login = client.post(
        "/api/auth/login",
        json={"email": "tpo.lead@alpha-u.edu", "password": "Strong#Officer1"},
    )
    assert r_off_login.status_code == 200, r_off_login.text
    off_login_body = r_off_login.json()
    assert off_login_body["membership"]["role"] == "PLACEMENT_OFFICER"
    assert off_login_body["institution"]["institution_code"] == "ALPHA-U"
    r_off_me = client.get("/api/auth/me", headers=_auth(off_login_body["access_token"]))
    assert r_off_me.status_code == 200
    assert r_off_me.json()["membership"]["role"] == "PLACEMENT_OFFICER"

    # 3. Unauthenticated users & students can NEVER create, list, or revoke officer invitations
    assert client.post("/api/officer/invitations", json={"email": "x@alpha-u.edu"}).status_code == 401
    assert client.get("/api/officer/invitations").status_code == 401
    assert client.post(f"/api/officer/invitations/{inv_first.invitation_id}/revoke").status_code == 401

    assert (
        client.post(
            "/api/officer/invitations",
            headers=_auth(student_a_tok),
            json={"email": "evil@alpha-u.edu"},
        ).status_code
        == 403
    )
    assert client.get("/api/officer/invitations", headers=_auth(student_a_tok)).status_code == 403
    assert (
        client.post(
            f"/api/officer/invitations/{inv_first.invitation_id}/revoke",
            headers=_auth(student_a_tok),
        ).status_code
        == 403
    )

    # 4. Existing Placement Officer invites an additional officer (token returned ONLY at creation time)
    r_create2 = client.post(
        "/api/officer/invitations",
        headers=_auth(officer_a1_tok),
        json={"email": "co.officer@alpha-u.edu", "expires_days": 5},
    )
    assert r_create2.status_code == 201, r_create2.text
    c2 = r_create2.json()
    raw_second_token = c2["invitation_token"]
    assert raw_second_token and len(raw_second_token) >= 24
    assert c2["institution_code"] == "ALPHA-U"
    assert c2["status"] == "pending"
    assert c2["expires_at"]

    # Inviting an already-registered email is rejected cleanly (409)
    assert (
        client.post(
            "/api/officer/invitations",
            headers=_auth(officer_a1_tok),
            json={"email": "tpo.lead@alpha-u.edu"},
        ).status_code
        == 409
    )

    # Listing invitations NEVER exposes raw tokens or token hashes
    r_list_a = client.get("/api/officer/invitations", headers=_auth(officer_a1_tok))
    assert r_list_a.status_code == 200
    list_text = r_list_a.text
    assert raw_first_token not in list_text
    assert raw_second_token not in list_text
    assert "token_hash" not in list_text
    items_a = r_list_a.json()["items"]
    assert len(items_a) == 2
    by_email = {it["invited_email"]: it for it in items_a}
    assert by_email["tpo.lead@alpha-u.edu"]["status"] == "accepted"
    assert by_email["co.officer@alpha-u.edu"]["status"] == "pending"

    # Cannot revoke an already-accepted invitation
    assert (
        client.post(
            f"/api/officer/invitations/{inv_first.invitation_id}/revoke",
            headers=_auth(officer_a1_tok),
        ).status_code
        == 400
    )

    # 5. Bootstrap Institution Beta's first officer & verify strict cross-institution isolation
    inv_b, raw_b_token = _issue_bootstrap_officer_invitation(
        isolated_test_db,
        institution=inst_b,
        invited_email="tpo@beta-c.edu",
        expires_days=7,
    )
    isolated_test_db.commit()
    r_accept_b = client.post(
        "/api/auth/invitations/accept",
        json={
            "invitation_token": raw_b_token,
            "full_name": "Beta TPO",
            "password": "Strong#Officer1",
        },
    )
    assert r_accept_b.status_code == 201
    officer_b_tok = r_accept_b.json()["access_token"]

    # Beta officer sees ONLY Beta's invitation and CANNOT revoke Alpha's pending invitation!
    list_b = client.get("/api/officer/invitations", headers=_auth(officer_b_tok)).json()["items"]
    assert [it["invited_email"] for it in list_b] == ["tpo@beta-c.edu"]
    assert (
        client.post(
            f"/api/officer/invitations/{c2['invitation_id']}/revoke",
            headers=_auth(officer_b_tok),
        ).status_code
        == 404
    )

    # 6. Alpha officer revokes pending invitation -> subsequent accept MUST fail (400)
    r_rev = client.post(
        f"/api/officer/invitations/{c2['invitation_id']}/revoke",
        headers=_auth(officer_a1_tok),
    )
    assert r_rev.status_code == 200
    assert r_rev.json()["status"] == "revoked"

    r_rev_accept = client.post(
        "/api/auth/invitations/accept",
        json={
            "invitation_token": raw_second_token,
            "full_name": "Revoked Officer",
            "password": "Strong#Officer1",
        },
    )
    assert r_rev_accept.status_code == 400
    rev_detail = r_rev_accept.json()["detail"].lower()
    assert "revoked" in rev_detail
    assert "cannot be reused" in rev_detail

    # 7. Expired invitation is rejected on accept & reported as expired in list
    r_create_exp = client.post(
        "/api/officer/invitations",
        headers=_auth(officer_a1_tok),
        json={"email": "expired.officer@alpha-u.edu", "expires_days": 1},
    )
    assert r_create_exp.status_code == 201
    exp_id = r_create_exp.json()["invitation_id"]
    exp_raw_tok = r_create_exp.json()["invitation_token"]

    isolated_test_db.expire_all()
    exp_row = (
        isolated_test_db.query(OfficerInvitationRecord)
        .filter_by(invitation_id=exp_id)
        .first()
    )
    exp_row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    isolated_test_db.commit()

    inv_count_before_exp = isolated_test_db.query(OfficerInvitationRecord).count()
    r_exp_accept = client.post(
        "/api/auth/invitations/accept",
        json={
            "invitation_token": exp_raw_tok,
            "full_name": "Late Officer",
            "password": "Strong#Officer1",
        },
    )
    assert r_exp_accept.status_code == 400
    exp_detail = r_exp_accept.json()["detail"].lower()
    assert "expired" in exp_detail
    assert "cannot be reused" in exp_detail
    assert isolated_test_db.query(OfficerInvitationRecord).count() == inv_count_before_exp
    refreshed_a = client.get("/api/officer/invitations", headers=_auth(officer_a1_tok)).json()["items"]
    exp_item = next(it for it in refreshed_a if it["invitation_id"] == exp_id)
    assert exp_item["status"] == "expired"
    assert exp_item["is_expired"] is True

    # 8. Audit logs NEVER contain any raw invitation token!
    combined_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert raw_first_token not in combined_logs
    assert raw_second_token not in combined_logs
    assert raw_b_token not in combined_logs
    assert exp_raw_tok not in combined_logs


def test_cli_revoke_pending_officer_invitation_scoped_and_safe(
    isolated_test_db: Session,
) -> None:
    """Verify local CLI revocation revokes ONLY the targeted pending invitation within its institution,
    blocks subsequent acceptance, refuses already-accepted invites, and preserves all other records."""
    inst_demo = _seed_institution(isolated_test_db, "Demo Campus", "PP-DEMO")
    inst_other = _seed_institution(isolated_test_db, "Other Campus", "OTHER-C")
    client = TestClient(app)

    # Create accidental invitation + another valid invitation in PP-DEMO + same email in OTHER-C
    inv_accidental, raw_accidental = _issue_bootstrap_officer_invitation(
        isolated_test_db,
        institution=inst_demo,
        invited_email="your-officer-email@example.com",
        expires_days=7,
    )
    inv_keep, raw_keep = _issue_bootstrap_officer_invitation(
        isolated_test_db,
        institution=inst_demo,
        invited_email="real.tpo@campus.edu",
        expires_days=7,
    )
    inv_other_inst, raw_other_inst = _issue_bootstrap_officer_invitation(
        isolated_test_db,
        institution=inst_other,
        invited_email="your-officer-email@example.com",
        expires_days=7,
    )
    isolated_test_db.commit()

    # Revoke accidental invitation scoped strictly to PP-DEMO by email
    revoked = _revoke_bootstrap_officer_invitations(
        isolated_test_db,
        institution=inst_demo,
        email="your-officer-email@example.com",
    )
    isolated_test_db.commit()
    assert len(revoked) == 1
    assert revoked[0]["invitation_id"] == inv_accidental.invitation_id
    assert raw_accidental not in str(revoked)

    # Exposed token is immediately rejected by /api/auth/invitations/accept
    assert (
        client.post(
            "/api/auth/invitations/accept",
            json={
                "invitation_token": raw_accidental,
                "full_name": "Unauthorized",
                "password": "Strong#Officer1",
            },
        ).status_code
        == 400
    )

    # Other invitation in PP-DEMO and invitation in OTHER-C remain untouched and usable!
    r_ok_keep = client.post(
        "/api/auth/invitations/accept",
        json={
            "invitation_token": raw_keep,
            "full_name": "Real TPO",
            "password": "Strong#Officer1",
        },
    )
    assert r_ok_keep.status_code == 201
    assert r_ok_keep.json()["institution"]["institution_code"] == "PP-DEMO"

    isolated_test_db.expire_all()
    other_row = (
        isolated_test_db.query(OfficerInvitationRecord)
        .filter_by(invitation_id=inv_other_inst.invitation_id)
        .first()
    )
    assert other_row is not None and other_row.revoked_at is None

    # Refuses to revoke an already-accepted invitation
    with pytest.raises(SystemExit):
        _revoke_bootstrap_officer_invitations(
            isolated_test_db,
            institution=inst_demo,
            invitation_id=inv_keep.invitation_id,
        )


def test_demo_officer_access_sample_data_tenant_isolation_and_role_escalation(
    isolated_test_db: Session,
) -> None:
    """Verify Placement Officer Demo Access path for external evaluation:
    - Idempotent provisioning strictly scoped to PP-DEMO (refuses real institutions)
    - Standard Argon2id login -> JWT + HttpOnly refresh cookie + CSRF + PLACEMENT_OFFICER role
    - Clearly labeled [Sample Demo] notices (published + reviewable draft), students, applications, announcements
    - Strict cross-institution tenant isolation against a real institution (REAL-UNI)
    - Student signup cannot escalate to PLACEMENT_OFFICER / INSTITUTION_ADMIN and cannot access officer endpoints
    - Zero demo password or demo email credential hardcoded in frontend/src
    """
    auth_rate_limiter.reset()
    client = TestClient(app)

    # 1. Seed a real separate institution first so we verify preservation & strict tenant isolation
    real_inst = _seed_institution(isolated_test_db, "Real University", "REAL-UNI")
    real_student_user = UserRecord(
        user_id=str(uuid4()),
        full_name="Private Real Student",
        email="private.real@real-uni.edu",
        password_hash=hash_password("RealStudent#1"),
        is_active=True,
        is_email_verified=True,
    )
    isolated_test_db.add(real_student_user)
    isolated_test_db.flush()
    isolated_test_db.add(
        InstitutionMembershipRecord(
            user_id=real_student_user.id,
            institution_id=real_inst.id,
            role=InstitutionRole.STUDENT.value,
            membership_status=MembershipStatus.ACTIVE.value,
        )
    )
    isolated_test_db.add(
        StudentProfileRecord(
            profile_key=f"user:{real_student_user.user_id}",
            user_id=real_student_user.id,
            institution_id=real_inst.id,
            student_identifier="REAL-2027-01",
            full_name="Private Real Student",
            degree="B.Tech",
            branch="CSE",
            graduation_year=2027,
            cgpa=9.5,
            active_backlogs=0,
            is_completed=True,
        )
    )
    real_inv, real_raw_tok = _issue_bootstrap_officer_invitation(
        isolated_test_db,
        institution=real_inst,
        invited_email="tpo@real-uni.edu",
        expires_days=7,
    )
    isolated_test_db.commit()

    # Refuses to seed demo data into a non-demo institution
    with pytest.raises(SystemExit):
        seed_demo_officer_environment(isolated_test_db, institution_code="REAL-UNI")

    # 2. Provision PP-DEMO officer & [Sample Demo] institutional data (and confirm idempotency)
    s1 = seed_demo_officer_environment(isolated_test_db)
    isolated_test_db.commit()
    assert s1["institution_code"] == DEFAULT_DEMO_INSTITUTION_CODE
    assert s1["officer_created"] is True
    assert s1["sample_students_created"] == 4
    assert s1["sample_notices_created"] == 3
    assert s1["sample_applications_created"] == 5
    assert s1["sample_announcements_created"] == 2

    s2 = seed_demo_officer_environment(isolated_test_db)
    isolated_test_db.commit()
    assert s2["officer_created"] is False
    assert s2["sample_students_created"] == 0
    assert s2["sample_notices_created"] == 0
    assert s2["sample_applications_created"] == 0
    assert s2["sample_announcements_created"] == 0

    # Real institution's pending invitation and student remain completely untouched
    isolated_test_db.expire_all()
    assert (
        isolated_test_db.query(OfficerInvitationRecord)
        .filter_by(invitation_id=real_inv.invitation_id)
        .first()
        .revoked_at
        is None
    )

    # 3. Demo Placement Officer MUST authenticate via standard password login (no backdoor)
    bad_login = client.post(
        "/api/auth/login",
        json={
            "email": DEFAULT_DEMO_OFFICER_EMAIL,
            "password": "Wrong#Password99",
            "institution_code": "PP-DEMO",
        },
    )
    assert bad_login.status_code == 401

    # Demo Officer CANNOT log into REAL-UNI
    wrong_inst_login = client.post(
        "/api/auth/login",
        json={
            "email": DEFAULT_DEMO_OFFICER_EMAIL,
            "password": DEFAULT_DEMO_OFFICER_PASSWORD,
            "institution_code": "REAL-UNI",
        },
    )
    assert wrong_inst_login.status_code == 403

    # Valid Demo Officer login -> PLACEMENT_OFFICER role bound strictly to PP-DEMO
    demo_login = client.post(
        "/api/auth/login",
        json={
            "email": DEFAULT_DEMO_OFFICER_EMAIL,
            "password": DEFAULT_DEMO_OFFICER_PASSWORD,
            "institution_code": "PP-DEMO",
        },
    )
    assert demo_login.status_code == 200
    demo_body = demo_login.json()
    assert demo_body["membership"]["role"] == "PLACEMENT_OFFICER"
    assert demo_body["institution"]["institution_code"] == "PP-DEMO"
    demo_tok = demo_body["access_token"]
    demo_csrf = demo_body["csrf_token"]

    # /api/auth/me confirms officer role (drives /officer/dashboard redirect on frontend)
    me_res = client.get("/api/auth/me", headers=_auth(demo_tok))
    assert me_res.status_code == 200
    assert me_res.json()["membership"]["role"] == "PLACEMENT_OFFICER"
    assert me_res.json()["institution"]["institution_code"] == "PP-DEMO"

    # Refresh token rotation + CSRF protection still enforced for demo officer
    assert client.post("/api/auth/refresh").status_code == 403  # missing CSRF header
    r_ref = client.post("/api/auth/refresh", headers={CSRF_HEADER_NAME: demo_csrf})
    assert r_ref.status_code == 200
    demo_tok = r_ref.json()["access_token"]

    # 4. Demo Officer sees realistic clearly labeled [Sample Demo] data and can review/publish notices
    dash_res = client.get("/api/officer/dashboard", headers=_auth(demo_tok))
    assert dash_res.status_code == 200
    dash = dash_res.json()
    assert dash["institution"]["institution_code"] == "PP-DEMO"
    assert dash["total_students"] == 4
    assert dash["active_notices_count"] == 2
    assert dash["draft_notices_count"] == 1
    assert dash["total_applications"] == 5
    assert len(dash["opportunity_eligibility"]) == 2

    students_res = client.get("/api/officer/students", headers=_auth(demo_tok))
    assert students_res.status_code == 200
    stu_items = students_res.json()["items"]
    assert len(stu_items) == 4
    assert all("sample demo" in s["full_name"].lower() for s in stu_items)
    assert all(s["email"] != "private.real@real-uni.edu" for s in stu_items)

    # Demo Officer CANNOT access REAL-UNI's student detail
    assert (
        client.get(
            f"/api/officer/students/{real_student_user.user_id}",
            headers=_auth(demo_tok),
        ).status_code
        == 404
    )

    # Demo Officer sees pending draft notice and can classify + approve + publish it
    notices_res = client.get("/api/officer/notices", headers=_auth(demo_tok))
    assert notices_res.status_code == 200
    draft_notice = next(
        n for n in notices_res.json()["items"] if n["status"] == "draft_review"
    )
    assert "[sample demo]" in draft_notice["title"].lower()
    review_res = client.put(
        f"/api/notices/{draft_notice['notice_id']}/review",
        headers=_auth(demo_tok),
        json={
            "opportunity_type": "ON_CAMPUS",
            "approve": True,
            "publish_to_institution": True,
            "change_summary": "Evaluator approved sample draft notice",
        },
    )
    assert review_res.status_code == 200
    reviewed_notice = review_res.json().get("notice", review_res.json())
    assert reviewed_notice["status"] == "approved"
    assert reviewed_notice["opportunity_type"] == "ON_CAMPUS"

    # Real institution officer sees ZERO PP-DEMO sample data
    real_client = TestClient(app)
    r_real_accept = real_client.post(
        "/api/auth/invitations/accept",
        json={
            "invitation_token": real_raw_tok,
            "full_name": "Real Campus TPO",
            "password": "RealOfficer#1",
        },
    )
    assert r_real_accept.status_code == 201
    real_off_tok = r_real_accept.json()["access_token"]
    real_dash = real_client.get("/api/officer/dashboard", headers=_auth(real_off_tok)).json()
    assert real_dash["institution"]["institution_code"] == "REAL-UNI"
    assert real_dash["total_students"] == 1
    assert real_dash["active_notices_count"] == 0
    assert real_dash["total_applications"] == 0

    # 5. Student role-escalation rejection (cannot self-register as officer or call officer routes)
    for forbidden_role in ("PLACEMENT_OFFICER", "INSTITUTION_ADMIN"):
        esc = client.post(
            "/api/auth/register/student",
            json={
                "full_name": "Attempted Escalation",
                "email": f"esc.{forbidden_role.lower()}@pp-demo.local",
                "password": "Strong#Password1",
                "confirm_password": "Strong#Password1",
                "institution_code": "PP-DEMO",
                "role": forbidden_role,
            },
        )
        assert esc.status_code == 422

    # Active PP-DEMO student token is strictly blocked from all officer endpoints
    demo_inst = (
        isolated_test_db.query(InstitutionRecord)
        .filter_by(institution_code="PP-DEMO")
        .first()
    )
    sample_student = (
        isolated_test_db.query(UserRecord)
        .filter_by(email="sample.aarav@pp-demo.local")
        .first()
    )
    student_tok, _ = create_access_token(
        user_uuid=sample_student.user_id,
        user_pk=sample_student.id,
        institution_pk=demo_inst.id,
        institution_uuid=demo_inst.institution_id,
        role=InstitutionRole.STUDENT.value,
    )
    assert client.get("/api/officer/dashboard", headers=_auth(student_tok)).status_code == 403
    assert client.get("/api/officer/students", headers=_auth(student_tok)).status_code == 403
    assert client.get("/api/officer/invitations", headers=_auth(student_tok)).status_code == 403

    # 6. Security hygiene: Demo officer password/email MUST NOT be hardcoded in frontend/src
    frontend_src = Path(__file__).resolve().parents[2] / "frontend" / "src"
    for fp in frontend_src.rglob("*"):
        if fp.is_file() and fp.suffix in {".js", ".jsx", ".ts", ".tsx"}:
            text = fp.read_text(encoding="utf-8", errors="ignore")
            assert DEFAULT_DEMO_OFFICER_PASSWORD not in text, f"Demo password leaked in {fp}"
            assert DEFAULT_DEMO_OFFICER_EMAIL not in text, f"Demo officer email hardcoded in {fp}"
