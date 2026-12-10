"""Controlled admin bootstrap utility for institutions, Placement Officers, and legacy data assignment.

Usage examples (run from repository root with backend/.venv/Scripts/python.exe):
  1. List existing active institutions and codes:
     backend\\.venv\\Scripts\\python.exe backend/scripts/bootstrap_institution.py list-institutions

  2. Create a new institution & generate its first one-time Placement Officer invitation token:
     backend\\.venv\\Scripts\\python.exe backend/scripts/bootstrap_institution.py create-institution --name "NIT Surathkal" --code "NITK" --domain "nitk.edu.in" --invite-officer "tpo@nitk.edu.in"

  3. Generate a one-time Placement Officer invitation token for an EXISTING institution:
     backend\\.venv\\Scripts\\python.exe backend/scripts/bootstrap_institution.py invite-officer --code "PP-DEMO" --email "tpo@campus.edu" --expires-days 7

  4. List or safely revoke a pending Placement Officer invitation (never prints tokens/hashes):
     backend\\.venv\\Scripts\\python.exe backend/scripts/bootstrap_institution.py list-officer-invites --code "PP-DEMO"
     backend\\.venv\\Scripts\\python.exe backend/scripts/bootstrap_institution.py revoke-officer-invite --code "PP-DEMO" --email "old-officer@example.com"

  5. Provision a Placement Officer account directly (interactive password prompt):
     backend\\.venv\\Scripts\\python.exe backend/scripts/bootstrap_institution.py create-officer --code "PP-DEMO" --email "officer@demo.edu" --name "Placement Officer"

  6. Provision the pre-configured Demo Placement Officer & clearly labeled [Sample Demo]
     institutional data for independent assignment evaluation (idempotent, strictly PP-DEMO):
     backend\\.venv\\Scripts\\python.exe backend/scripts/bootstrap_institution.py seed-demo-officer

  7. Explicitly claim unclaimed LEGACY-DEMO records for an authorized registered user:
     backend\\.venv\\Scripts\\python.exe backend/scripts/bootstrap_institution.py claim-legacy --email "student@demo.edu"
"""

import argparse
import getpass
import hashlib
import os
import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional
from uuid import uuid4

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.security import generate_opaque_token, hash_password, hash_token, normalize_email, validate_password_strength
from app.database.agent_run import AgentRun
from app.database.auth_models import (
    InstitutionAnnouncementRecord,
    InstitutionMembershipRecord,
    InstitutionRecord,
    InstitutionRole,
    InstitutionStatus,
    MembershipStatus,
    OfficerInvitationRecord,
    UserRecord,
)
from app.database.notice_models import (
    ActionTaskRecord,
    NoticeDocumentRecord,
    NoticeEligibilityEvaluationRecord,
    NoticeVersionRecord,
    PlacementNoticeRecord,
)
from app.database.placement_models import (
    ApplicationRecord,
    ConversationRecord,
    DiscoveredOpportunityRecord,
    JobSearchRunRecord,
    SavedOpportunityRecord,
    StudentProfileRecord,
)
from app.database.session import get_session_factory


def _issue_bootstrap_officer_invitation(
    db,
    *,
    institution: InstitutionRecord,
    invited_email: str,
    expires_days: int = 7,
) -> tuple:
    """Create a one-time, institution-scoped Placement Officer invitation (hash stored only)."""
    if institution.is_legacy or institution.status != InstitutionStatus.ACTIVE.value:
        raise SystemExit(
            f"Institution '{institution.institution_code}' is inactive or legacy and cannot accept officer invitations."
        )
    if expires_days < 1 or expires_days > 30:
        raise SystemExit("expires_days must be between 1 and 30.")

    email = normalize_email(invited_email)
    existing_user = db.query(UserRecord).filter(UserRecord.email == email).first()
    if existing_user is not None:
        raise SystemExit(
            f"An account already exists for '{email}'. Use a new officer email or sign in directly."
        )

    now = datetime.now(timezone.utc)
    raw_token = generate_opaque_token(32)
    expires_at = now + timedelta(days=expires_days)
    inv = OfficerInvitationRecord(
        invitation_id=str(uuid4()),
        institution_id=institution.id,
        invited_email=email,
        role=InstitutionRole.PLACEMENT_OFFICER.value,
        token_hash=hash_token(raw_token),
        expires_at=expires_at,
    )
    db.add(inv)
    return inv, raw_token


def cmd_list_institutions(args: argparse.Namespace) -> None:
    del args
    session_factory = get_session_factory()
    db = session_factory()
    try:
        rows = (
            db.query(InstitutionRecord)
            .order_by(InstitutionRecord.is_legacy.asc(), InstitutionRecord.institution_name.asc())
            .all()
        )
        if not rows:
            print("No institutions found. Run 'create-institution' first.")
            return
        print(f"Institutions ({len(rows)}):")
        for r in rows:
            tag = " [LEGACY]" if r.is_legacy else ""
            print(f"  - {r.institution_code}: {r.institution_name} (status={r.status}){tag}")
    finally:
        db.close()


def cmd_invite_officer(args: argparse.Namespace) -> None:
    """Generate a one-time Placement Officer invitation token for an existing active institution."""
    session_factory = get_session_factory()
    db = session_factory()
    try:
        code = args.code.strip().upper()
        inst = db.query(InstitutionRecord).filter(InstitutionRecord.institution_code == code).first()
        if inst is None:
            raise SystemExit(f"Institution with code '{code}' not found.")

        inv, raw_token = _issue_bootstrap_officer_invitation(
            db,
            institution=inst,
            invited_email=args.email,
            expires_days=args.expires_days,
        )
        db.commit()
        print(f"Created one-time Placement Officer invitation for {inv.invited_email}")
        print(f"  Institution : {inst.institution_name} ({inst.institution_code})")
        print(f"  Expires at  : {inv.expires_at.isoformat()}")
        print("  Token (displayed ONCE; only its SHA-256 hash is stored in PostgreSQL):")
        print(f"  {raw_token}")
        print("Next step: Open PlacementPilot -> 'Officer Invite', paste this token, enter Full Name & Password.")
    finally:
        db.close()


def _revoke_bootstrap_officer_invitations(
    db,
    *,
    institution: InstitutionRecord,
    invitation_id: str = None,
    email: str = None,
) -> list:
    """Safely soft-revoke pending officer invitation(s) strictly scoped to one institution.

    Sets `revoked_at` without deleting any user, institution, student, or audit record,
    and never reads or exposes any token hash or raw token.
    """
    if not invitation_id and not email:
        raise SystemExit("Specify at least one target: --invitation-id or --email.")

    q = db.query(OfficerInvitationRecord).filter(
        OfficerInvitationRecord.institution_id == institution.id
    )
    if invitation_id:
        q = q.filter(OfficerInvitationRecord.invitation_id == invitation_id.strip())
    if email:
        norm_email = normalize_email(email)
        q = q.filter(OfficerInvitationRecord.invited_email == norm_email)

    matches = q.order_by(OfficerInvitationRecord.created_at.desc()).all()
    if not matches:
        raise SystemExit(
            f"No matching officer invitation found for institution '{institution.institution_code}'."
        )

    pending = [m for m in matches if m.accepted_at is None and m.revoked_at is None]
    if not pending:
        if any(m.accepted_at is not None for m in matches):
            raise SystemExit(
                "Matching invitation was already accepted and cannot be revoked through this command."
            )
        return []

    now = datetime.now(timezone.utc)
    revoked_items = []
    for inv in pending:
        inv.revoked_at = now
        revoked_items.append(
            {
                "invitation_id": inv.invitation_id,
                "invited_email": inv.invited_email,
                "institution_code": institution.institution_code,
                "revoked_at": now.isoformat(),
            }
        )
    return revoked_items


def cmd_list_officer_invites(args: argparse.Namespace) -> None:
    """List officer invitation metadata for an institution (never exposes tokens or hashes)."""
    session_factory = get_session_factory()
    db = session_factory()
    try:
        code = args.code.strip().upper()
        inst = db.query(InstitutionRecord).filter(InstitutionRecord.institution_code == code).first()
        if inst is None:
            raise SystemExit(f"Institution with code '{code}' not found.")

        rows = (
            db.query(OfficerInvitationRecord)
            .filter(OfficerInvitationRecord.institution_id == inst.id)
            .order_by(OfficerInvitationRecord.created_at.desc())
            .all()
        )
        if not rows:
            print(f"No officer invitations found for institution '{inst.institution_code}'.")
            return

        now = datetime.now(timezone.utc)
        print(f"Officer invitations for {inst.institution_name} ({inst.institution_code}) [{len(rows)}]:")
        for r in rows:
            exp = r.expires_at
            if exp is not None and exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if r.accepted_at is not None:
                st = "ACCEPTED"
            elif r.revoked_at is not None:
                st = "REVOKED"
            elif exp is not None and exp <= now:
                st = "EXPIRED"
            else:
                st = "PENDING"
            print(
                f"  - id={r.invitation_id} | email={r.invited_email} | status={st} | "
                f"expires={r.expires_at.isoformat() if r.expires_at else 'n/a'}"
            )
    finally:
        db.close()


def cmd_revoke_officer_invite(args: argparse.Namespace) -> None:
    """Soft-revoke a pending officer invitation by invitation ID and/or email, scoped to one institution."""
    session_factory = get_session_factory()
    db = session_factory()
    try:
        code = args.code.strip().upper()
        inst = db.query(InstitutionRecord).filter(InstitutionRecord.institution_code == code).first()
        if inst is None:
            raise SystemExit(f"Institution with code '{code}' not found.")

        revoked = _revoke_bootstrap_officer_invitations(
            db,
            institution=inst,
            invitation_id=args.invitation_id,
            email=args.email,
        )
        if not revoked:
            print(
                f"Matching invitation(s) for institution '{inst.institution_code}' are already revoked. No changes made."
            )
            return

        db.commit()
        print(
            f"Revoked {len(revoked)} pending officer invitation(s) for {inst.institution_name} ({inst.institution_code}):"
        )
        for item in revoked:
            print(
                f"  - invitation_id={item['invitation_id']} | email={item['invited_email']} | revoked_at={item['revoked_at']}"
            )
    finally:
        db.close()


def cmd_create_institution(args: argparse.Namespace) -> None:
    session_factory = get_session_factory()
    db = session_factory()
    try:
        code = args.code.strip().upper()
        inst = db.query(InstitutionRecord).filter(InstitutionRecord.institution_code == code).first()
        if inst is None:
            inst = InstitutionRecord(
                institution_id=str(uuid4()),
                institution_name=args.name.strip(),
                institution_code=code,
                email_domain=args.domain.strip().lower() if args.domain else None,
                website=args.website.strip() if args.website else None,
                status=InstitutionStatus.ACTIVE.value,
                is_legacy=False,
            )
            db.add(inst)
            db.flush()
            print(f"Created institution: {inst.institution_name} ({inst.institution_code})")
        else:
            print(f"Institution already exists: {inst.institution_name} ({inst.institution_code})")

        if args.invite_officer:
            inv, raw_token = _issue_bootstrap_officer_invitation(
                db,
                institution=inst,
                invited_email=args.invite_officer,
                expires_days=args.expires_days,
            )
            db.commit()
            print(f"Created one-time Placement Officer invitation for {inv.invited_email}")
            print(f"  Institution : {inst.institution_name} ({inst.institution_code})")
            print(f"  Expires at  : {inv.expires_at.isoformat()}")
            print("  Token (displayed ONCE; only its SHA-256 hash is stored in PostgreSQL):")
            print(f"  {raw_token}")
            print("Next step: Open PlacementPilot -> 'Officer Invite', paste this token, enter Full Name & Password.")
        else:
            db.commit()
    finally:
        db.close()


def cmd_create_officer(args: argparse.Namespace) -> None:
    session_factory = get_session_factory()
    db = session_factory()
    try:
        code = args.code.strip().upper()
        inst = db.query(InstitutionRecord).filter(InstitutionRecord.institution_code == code).first()
        if inst is None:
            raise SystemExit(f"Institution with code '{code}' not found.")
        email = normalize_email(args.email)
        password = args.password or getpass.getpass("Officer password (min 8 chars, mixed case, digit, symbol): ")
        validate_password_strength(password)

        user = db.query(UserRecord).filter(UserRecord.email == email).first()
        if user is None:
            user = UserRecord(
                user_id=str(uuid4()),
                full_name=args.name.strip(),
                email=email,
                password_hash=hash_password(password),
                is_active=True,
                is_email_verified=True,
            )
            db.add(user)
            db.flush()

        mem = (
            db.query(InstitutionMembershipRecord)
            .filter(
                InstitutionMembershipRecord.user_id == user.id,
                InstitutionMembershipRecord.institution_id == inst.id,
            )
            .first()
        )
        if mem is None:
            mem = InstitutionMembershipRecord(
                user_id=user.id,
                institution_id=inst.id,
                role=InstitutionRole.PLACEMENT_OFFICER.value,
                membership_status=MembershipStatus.ACTIVE.value,
            )
            db.add(mem)
        else:
            mem.role = InstitutionRole.PLACEMENT_OFFICER.value
            mem.membership_status = MembershipStatus.ACTIVE.value
        db.commit()
        print(f"Placement Officer '{email}' is active for institution '{inst.institution_code}'.")
    finally:
        db.close()


DEFAULT_DEMO_INSTITUTION_CODE = "PP-DEMO"
DEFAULT_DEMO_INSTITUTION_NAME = "PlacementPilot Demo Campus"
DEFAULT_DEMO_OFFICER_EMAIL = "demo.officer@placementpilot.demo"
DEFAULT_DEMO_OFFICER_NAME = "Dr. Priya Nair (Demo Placement Officer)"
DEFAULT_DEMO_OFFICER_PASSWORD = "DemoOfficer#2026"


def seed_demo_officer_environment(
    db,
    *,
    institution_code: str = DEFAULT_DEMO_INSTITUTION_CODE,
    institution_name: str = DEFAULT_DEMO_INSTITUTION_NAME,
    officer_email: str = DEFAULT_DEMO_OFFICER_EMAIL,
    officer_name: str = DEFAULT_DEMO_OFFICER_NAME,
    officer_password: Optional[str] = None,
    reset_password: bool = False,
) -> Dict[str, Any]:
    """Idempotently provision the designated Demo Placement Officer and clearly labeled [Sample Demo] data.

    Security & preservation guarantees:
    - Strictly scoped to the designated demo institution (never touches real institutions).
    - Preserves all existing users, invitations, student records, notices, and applications.
    - Hashes the demo officer password with Argon2id (standard authentication; no backdoor).
    - Uses synthetic @pp-demo.local sample students with random unguessable password hashes
      so no real student data or weak sample accounts are introduced.
    """
    code = institution_code.strip().upper()
    if code != DEFAULT_DEMO_INSTITUTION_CODE:
        raise SystemExit(
            f"Demo seeding is strictly restricted to the designated demo institution '{DEFAULT_DEMO_INSTITUTION_CODE}'."
        )

    email = normalize_email(officer_email)
    resolved_password = (
        officer_password
        or os.getenv("DEMO_OFFICER_PASSWORD")
        or DEFAULT_DEMO_OFFICER_PASSWORD
    )
    validate_password_strength(resolved_password)

    now = datetime.now(timezone.utc)
    summary: Dict[str, Any] = {
        "institution_code": code,
        "officer_email": email,
        "institution_created": False,
        "officer_created": False,
        "sample_students_created": 0,
        "sample_notices_created": 0,
        "sample_applications_created": 0,
        "sample_announcements_created": 0,
    }

    # 1. Ensure active PP-DEMO institution exists without altering existing institutions
    inst = db.query(InstitutionRecord).filter(InstitutionRecord.institution_code == code).first()
    if inst is None:
        inst = InstitutionRecord(
            institution_id=str(uuid4()),
            institution_name=institution_name.strip(),
            institution_code=code,
            email_domain="pp-demo.local",
            website="https://placementpilot.demo.local",
            status=InstitutionStatus.ACTIVE.value,
            is_legacy=False,
        )
        db.add(inst)
        db.flush()
        summary["institution_created"] = True
    elif inst.is_legacy or inst.status != InstitutionStatus.ACTIVE.value:
        raise SystemExit(
            f"Institution '{code}' exists but is inactive or legacy; refusing to seed demo data."
        )

    # 2. Ensure Demo Placement Officer exists and belongs ONLY to PP-DEMO
    officer = db.query(UserRecord).filter(UserRecord.email == email).first()
    if officer is None:
        officer = UserRecord(
            user_id=str(uuid4()),
            full_name=officer_name.strip(),
            email=email,
            password_hash=hash_password(resolved_password),
            is_active=True,
            is_email_verified=True,
        )
        db.add(officer)
        db.flush()
        summary["officer_created"] = True
    else:
        if reset_password:
            officer.password_hash = hash_password(resolved_password)
        officer.is_active = True
        officer.is_email_verified = True
        officer.failed_login_attempts = 0
        officer.locked_until = None

    officer_mem = (
        db.query(InstitutionMembershipRecord)
        .filter(
            InstitutionMembershipRecord.user_id == officer.id,
            InstitutionMembershipRecord.institution_id == inst.id,
        )
        .first()
    )
    if officer_mem is None:
        officer_mem = InstitutionMembershipRecord(
            user_id=officer.id,
            institution_id=inst.id,
            role=InstitutionRole.PLACEMENT_OFFICER.value,
            membership_status=MembershipStatus.ACTIVE.value,
        )
        db.add(officer_mem)
    else:
        officer_mem.role = InstitutionRole.PLACEMENT_OFFICER.value
        officer_mem.membership_status = MembershipStatus.ACTIVE.value
    db.flush()

    # 3. Provision clearly labeled synthetic [Sample Demo] students strictly inside PP-DEMO
    sample_students_spec = [
        {
            "email": "sample.aarav@pp-demo.local",
            "full_name": "Aarav Verma (Sample Demo)",
            "student_identifier": "DEMO-2027-CS01",
            "degree": "B.Tech",
            "branch": "Computer Science and Engineering",
            "graduation_year": 2027,
            "cgpa": 8.9,
            "active_backlogs": 0,
            "historical_backlogs": 0,
            "class_10_percentage": 94.0,
            "class_12_percentage": 92.5,
        },
        {
            "email": "sample.diya@pp-demo.local",
            "full_name": "Diya Kulkarni (Sample Demo)",
            "student_identifier": "DEMO-2027-EC02",
            "degree": "B.Tech",
            "branch": "Electronics and Communication Engineering",
            "graduation_year": 2027,
            "cgpa": 8.1,
            "active_backlogs": 0,
            "historical_backlogs": 0,
            "class_10_percentage": 91.0,
            "class_12_percentage": 89.0,
        },
        {
            "email": "sample.rohan@pp-demo.local",
            "full_name": "Rohan Iyer (Sample Demo)",
            "student_identifier": "DEMO-2027-EE03",
            "degree": "B.Tech",
            "branch": "Electrical Engineering",
            "graduation_year": 2027,
            "cgpa": 7.4,
            "active_backlogs": 0,
            "historical_backlogs": 1,
            "class_10_percentage": 88.0,
            "class_12_percentage": 86.5,
        },
        {
            "email": "sample.kabir@pp-demo.local",
            "full_name": "Kabir Mehta (Sample Demo)",
            "student_identifier": "DEMO-2027-ME04",
            "degree": "B.Tech",
            "branch": "Mechanical Engineering",
            "graduation_year": 2027,
            "cgpa": 6.7,
            "active_backlogs": 1,
            "historical_backlogs": 2,
            "class_10_percentage": 82.0,
            "class_12_percentage": 80.0,
        },
    ]

    sample_users: Dict[str, UserRecord] = {}
    for spec in sample_students_spec:
        u = db.query(UserRecord).filter(UserRecord.email == spec["email"]).first()
        if u is None:
            # Synthetic sample student accounts receive random unguessable passwords
            random_pw = f"Smpl#{secrets.token_urlsafe(18)}9aA!"
            u = UserRecord(
                user_id=str(uuid4()),
                full_name=spec["full_name"],
                email=spec["email"],
                password_hash=hash_password(random_pw),
                is_active=True,
                is_email_verified=True,
            )
            db.add(u)
            db.flush()
            db.add(
                InstitutionMembershipRecord(
                    user_id=u.id,
                    institution_id=inst.id,
                    role=InstitutionRole.STUDENT.value,
                    membership_status=MembershipStatus.ACTIVE.value,
                )
            )
            db.add(
                StudentProfileRecord(
                    profile_key=f"user:{u.user_id}",
                    user_id=u.id,
                    institution_id=inst.id,
                    student_identifier=spec["student_identifier"],
                    full_name=spec["full_name"],
                    degree=spec["degree"],
                    branch=spec["branch"],
                    graduation_year=spec["graduation_year"],
                    cgpa=spec["cgpa"],
                    grading_scale="10.0",
                    active_backlogs=spec["active_backlogs"],
                    historical_backlogs=spec["historical_backlogs"],
                    class_10_percentage=spec["class_10_percentage"],
                    class_12_percentage=spec["class_12_percentage"],
                    education_gap_years=0,
                    is_completed=True,
                )
            )
            db.flush()
            summary["sample_students_created"] += 1
        sample_users[spec["email"]] = u

    # 4. Provision clearly labeled [Sample Demo] Placement Notices (published + pending draft for review)
    scope_key = f"inst:{inst.institution_id}"
    sample_notices_spec = [
        {
            "key": "pp-demo-notice-vertex-cloud-v1",
            "title": "[Sample Demo] Vertex Cloud Systems — Software Engineer (On-Campus Drive)",
            "company_name": "Vertex Cloud Systems (Sample Demo)",
            "role_title": "Software Development Engineer",
            "opportunity_type": "ON_CAMPUS",
            "status": "approved",
            "visibility": "institution_published",
            "extraction_status": "verified",
            "deadline_iso": "2027-02-15",
            "missing_fields": [],
            "ambiguous_fields": [],
            "raw_text": (
                "[Sample Demo Campus Placement Notice]\n"
                "Company: Vertex Cloud Systems (Sample Demo)\n"
                "Role: Software Development Engineer (Full-Time, On-Campus Drive)\n"
                "Eligible Degrees: B.Tech\n"
                "Eligible Branches: Computer Science and Engineering, IT, Electronics and Communication Engineering, Electrical Engineering\n"
                "Minimum CGPA: 7.5 (10-point scale)\n"
                "Active Backlogs: 0 allowed\n"
                "Graduation Batch: 2027\n"
                "Compensation: 18 LPA Annual CTC\n"
                "Location: Bengaluru (Hybrid)\n"
                "Deadline: 2027-02-15\n"
            ),
            "structured_data": {
                "is_sample_data": True,
                "company_name": {"value": "Vertex Cloud Systems (Sample Demo)", "evidence": "Page 1: Company: Vertex Cloud Systems (Sample Demo)"},
                "role_title": {"value": "Software Development Engineer", "evidence": "Page 1: Role: Software Development Engineer"},
                "opportunity_type": {"value": "ON_CAMPUS", "evidence": "Page 1: On-Campus Drive"},
                "employment_type": {"value": "Full-Time", "evidence": "Page 1: Full-Time"},
                "location": {"value": "Bengaluru", "evidence": "Page 1: Bengaluru (Hybrid)"},
                "work_mode": {"value": "Hybrid", "evidence": "Page 1: Hybrid"},
                "ctc_annual": {"value": "18 LPA", "evidence": "Page 1: 18 LPA Annual CTC"},
                "eligible_degrees": {"value": ["B.Tech"], "evidence": "Page 1: Eligible Degrees: B.Tech"},
                "eligible_branches": {
                    "value": ["CSE", "IT", "ECE", "EE"],
                    "evidence": "Page 1: Eligible Branches: CSE, IT, ECE, EE",
                },
                "min_cgpa": {"value": 7.5, "evidence": "Page 1: Minimum CGPA: 7.5"},
                "max_active_backlogs": {"value": 0, "evidence": "Page 1: Active Backlogs: 0 allowed"},
                "graduation_year": {"value": 2027, "evidence": "Page 1: Graduation Batch: 2027"},
                "application_deadline": {"value": "2027-02-15", "evidence": "Page 1: Deadline: 2027-02-15"},
                "selection_rounds": {
                    "value": ["Online Coding Assessment", "Technical Interview 1", "System Design & HR Interview"],
                    "evidence": "Page 1: 3-round campus selection process",
                },
            },
        },
        {
            "key": "pp-demo-notice-novagrid-semi-v1",
            "title": "[Sample Demo] NovaGrid Semiconductors — Embedded Systems Intern (Pool-Campus)",
            "company_name": "NovaGrid Semiconductors (Sample Demo)",
            "role_title": "Embedded & Firmware Engineering Intern",
            "opportunity_type": "POOL_CAMPUS",
            "status": "approved",
            "visibility": "institution_published",
            "extraction_status": "verified",
            "deadline_iso": "2027-03-01",
            "missing_fields": [],
            "ambiguous_fields": [],
            "raw_text": (
                "[Sample Demo Pool-Campus Placement Notice]\n"
                "Company: NovaGrid Semiconductors (Sample Demo)\n"
                "Role: Embedded & Firmware Engineering Intern (6-Month Internship, Pool-Campus Drive)\n"
                "Eligible Degrees: B.Tech\n"
                "Eligible Branches: Electronics and Communication Engineering, Electrical Engineering, Mechanical Engineering\n"
                "Minimum CGPA: 7.0\n"
                "Active Backlogs: 0 allowed\n"
                "Graduation Batch: 2027\n"
                "Monthly Stipend: INR 45,000 / month\n"
                "Location: Hyderabad (On-Site)\n"
                "Deadline: 2027-03-01\n"
            ),
            "structured_data": {
                "is_sample_data": True,
                "company_name": {"value": "NovaGrid Semiconductors (Sample Demo)", "evidence": "Page 1: Company: NovaGrid Semiconductors (Sample Demo)"},
                "role_title": {"value": "Embedded & Firmware Engineering Intern", "evidence": "Page 1: Role: Embedded & Firmware Engineering Intern"},
                "opportunity_type": {"value": "POOL_CAMPUS", "evidence": "Page 1: Pool-Campus Drive"},
                "employment_type": {"value": "Internship", "evidence": "Page 1: 6-Month Internship"},
                "location": {"value": "Hyderabad", "evidence": "Page 1: Hyderabad (On-Site)"},
                "work_mode": {"value": "On-Site", "evidence": "Page 1: On-Site"},
                "monthly_stipend": {"value": "₹45,000/month", "evidence": "Page 1: Monthly Stipend: INR 45,000 / month"},
                "eligible_degrees": {"value": ["B.Tech"], "evidence": "Page 1: Eligible Degrees: B.Tech"},
                "eligible_branches": {
                    "value": ["ECE", "EE", "Mechanical"],
                    "evidence": "Page 1: Eligible Branches: ECE, EE, Mechanical",
                },
                "min_cgpa": {"value": 7.0, "evidence": "Page 1: Minimum CGPA: 7.0"},
                "max_active_backlogs": {"value": 0, "evidence": "Page 1: Active Backlogs: 0 allowed"},
                "graduation_year": {"value": 2027, "evidence": "Page 1: Graduation Batch: 2027"},
                "application_deadline": {"value": "2027-03-01", "evidence": "Page 1: Deadline: 2027-03-01"},
            },
        },
        {
            "key": "pp-demo-notice-aurora-fintech-draft-v1",
            "title": "[Sample Demo] Aurora FinTech Labs — Backend Intern (Pending Officer Review)",
            "company_name": "Aurora FinTech Labs (Sample Demo)",
            "role_title": "Backend Engineering Intern",
            "opportunity_type": "UNKNOWN",
            "status": "draft_review",
            "visibility": "officer_draft",
            "extraction_status": "needs_review",
            "deadline_iso": "2027-03-20",
            "missing_fields": ["max_active_backlogs"],
            "ambiguous_fields": ["opportunity_type"],
            "raw_text": (
                "[Sample Demo Draft Notice — Pending Officer Classification & Publishing]\n"
                "Company: Aurora FinTech Labs (Sample Demo)\n"
                "Role: Backend Engineering Intern (Python / FastAPI / PostgreSQL)\n"
                "Eligible Degrees: B.Tech\n"
                "Eligible Branches: Computer Science and Engineering, Information Technology, ECE\n"
                "Minimum CGPA: 7.2\n"
                "Graduation Batch: 2027\n"
                "Monthly Stipend: INR 50,000 / month\n"
                "Location: Remote / Pune\n"
                "Deadline: 2027-03-20\n"
                "Note: Placement Officer should confirm drive type (ON_CAMPUS / POOL_CAMPUS / OFF_CAMPUS) before publishing.\n"
            ),
            "structured_data": {
                "is_sample_data": True,
                "company_name": {"value": "Aurora FinTech Labs (Sample Demo)", "evidence": "Page 1: Company: Aurora FinTech Labs (Sample Demo)"},
                "role_title": {"value": "Backend Engineering Intern", "evidence": "Page 1: Role: Backend Engineering Intern"},
                "opportunity_type": {"value": "UNKNOWN", "evidence": "Pending officer classification"},
                "employment_type": {"value": "Internship", "evidence": "Page 1: Backend Engineering Intern"},
                "location": {"value": "Remote / Pune", "evidence": "Page 1: Remote / Pune"},
                "work_mode": {"value": "Remote", "evidence": "Page 1: Remote / Pune"},
                "monthly_stipend": {"value": "₹50,000/month", "evidence": "Page 1: Monthly Stipend: INR 50,000 / month"},
                "eligible_degrees": {"value": ["B.Tech"], "evidence": "Page 1: Eligible Degrees: B.Tech"},
                "eligible_branches": {
                    "value": ["CSE", "IT", "ECE"],
                    "evidence": "Page 1: Eligible Branches: CSE, IT, ECE",
                },
                "min_cgpa": {"value": 7.2, "evidence": "Page 1: Minimum CGPA: 7.2"},
                "graduation_year": {"value": 2027, "evidence": "Page 1: Graduation Batch: 2027"},
                "application_deadline": {"value": "2027-03-20", "evidence": "Page 1: Deadline: 2027-03-20"},
            },
        },
    ]

    sample_notices_by_key: Dict[str, PlacementNoticeRecord] = {}
    for nspec in sample_notices_spec:
        doc_hash = hashlib.sha256(nspec["key"].encode("utf-8")).hexdigest()
        existing_doc = (
            db.query(NoticeDocumentRecord)
            .filter(
                NoticeDocumentRecord.institution_id == inst.id,
                NoticeDocumentRecord.sha256_hash == doc_hash,
            )
            .first()
        )
        if existing_doc is not None:
            existing_notice = (
                db.query(PlacementNoticeRecord)
                .filter(PlacementNoticeRecord.document_pk == existing_doc.id)
                .first()
            )
            if existing_notice is not None:
                sample_notices_by_key[nspec["key"]] = existing_notice
                continue

        doc = NoticeDocumentRecord(
            document_id=str(uuid4()),
            scope_key=scope_key,
            institution_id=inst.id,
            uploaded_by_user_id=officer.id,
            source_type="text",
            original_filename=f"{nspec['key']}.txt",
            mime_type="text/plain",
            file_size_bytes=len(nspec["raw_text"].encode("utf-8")),
            sha256_hash=doc_hash,
            page_count=1,
            is_scanned=False,
            ocr_used=False,
            extracted_pages=[{"page": 1, "text": nspec["raw_text"]}],
            raw_text=nspec["raw_text"],
        )
        db.add(doc)
        db.flush()

        notice = PlacementNoticeRecord(
            notice_id=str(uuid4()),
            scope_key=scope_key,
            institution_id=inst.id,
            created_by_user_id=officer.id,
            approved_by_user_id=officer.id if nspec["status"] == "approved" else None,
            visibility=nspec["visibility"],
            document_pk=doc.id,
            title=nspec["title"],
            company_name=nspec["company_name"],
            role_title=nspec["role_title"],
            opportunity_type=nspec["opportunity_type"],
            status=nspec["status"],
            extraction_status=nspec["extraction_status"],
            current_version=1,
            structured_data=nspec["structured_data"],
            conflicts=[],
            missing_fields=nspec["missing_fields"],
            ambiguous_fields=nspec["ambiguous_fields"],
            deadline_iso=nspec["deadline_iso"],
            approved_at=now if nspec["status"] == "approved" else None,
        )
        db.add(notice)
        db.flush()

        db.add(
            NoticeVersionRecord(
                notice_pk=notice.id,
                version_number=1,
                structured_data=nspec["structured_data"],
                conflicts=[],
                change_summary="Sample demo notice seeded for evaluation",
                approved=(nspec["status"] == "approved"),
            )
        )
        db.flush()
        sample_notices_by_key[nspec["key"]] = notice
        summary["sample_notices_created"] += 1

    # 5. Provision clearly labeled [Sample Demo] student applications across stages for analytics & interviews
    vertex_notice = sample_notices_by_key.get("pp-demo-notice-vertex-cloud-v1")
    novagrid_notice = sample_notices_by_key.get("pp-demo-notice-novagrid-semi-v1")
    sample_apps_spec = [
        (
            "sample.aarav@pp-demo.local",
            vertex_notice,
            "Vertex Cloud Systems (Sample Demo)",
            "Software Development Engineer",
            "Offered",
            "2027-02-15",
        ),
        (
            "sample.diya@pp-demo.local",
            vertex_notice,
            "Vertex Cloud Systems (Sample Demo)",
            "Software Development Engineer",
            "Interview Scheduled",
            "2027-02-15",
        ),
        (
            "sample.diya@pp-demo.local",
            novagrid_notice,
            "NovaGrid Semiconductors (Sample Demo)",
            "Embedded & Firmware Engineering Intern",
            "Shortlisted",
            "2027-03-01",
        ),
        (
            "sample.rohan@pp-demo.local",
            novagrid_notice,
            "NovaGrid Semiconductors (Sample Demo)",
            "Embedded & Firmware Engineering Intern",
            "Online Assessment",
            "2027-03-01",
        ),
        (
            "sample.aarav@pp-demo.local",
            novagrid_notice,
            "NovaGrid Semiconductors (Sample Demo)",
            "Embedded & Firmware Engineering Intern",
            "Applied",
            "2027-03-01",
        ),
    ]
    for student_email, notice_obj, company_name, role_title, app_status, deadline in sample_apps_spec:
        stu = sample_users.get(student_email)
        if stu is None:
            continue
        exists = (
            db.query(ApplicationRecord)
            .filter(
                ApplicationRecord.user_id == stu.id,
                ApplicationRecord.institution_id == inst.id,
                ApplicationRecord.company == company_name,
                ApplicationRecord.role == role_title,
            )
            .first()
        )
        if exists is None:
            db.add(
                ApplicationRecord(
                    user_id=stu.id,
                    institution_id=inst.id,
                    notice_id=notice_obj.id if notice_obj is not None else None,
                    company=company_name,
                    role=role_title,
                    status=app_status,
                    application_date=now - timedelta(days=2),
                    deadline=deadline,
                    notes="[Sample Demo] Synthetic application record for Placement Officer analytics evaluation.",
                )
            )
            summary["sample_applications_created"] += 1

    # 6. Provision clearly labeled [Sample Demo] institutional announcements
    sample_announcements = [
        (
            "[Sample Demo] Spring Campus Placement Orientation & Verification Checklist",
            "Sample demo announcement: Students in the 2027 batch should keep their CGPA, branch, and backlog profiles updated before applying to upcoming On-Campus and Pool-Campus drives.",
            "high",
        ),
        (
            "[Sample Demo] Vertex Cloud Systems Pre-Placement Talk Reminder",
            "Sample demo announcement: Eligible CSE, IT, ECE, and EE students (CGPA >= 7.5, 0 active backlogs) are invited to attend the sample demo pre-placement briefing.",
            "normal",
        ),
    ]
    for ann_title, ann_body, ann_priority in sample_announcements:
        existing_ann = (
            db.query(InstitutionAnnouncementRecord)
            .filter(
                InstitutionAnnouncementRecord.institution_id == inst.id,
                InstitutionAnnouncementRecord.title == ann_title,
            )
            .first()
        )
        if existing_ann is None:
            db.add(
                InstitutionAnnouncementRecord(
                    announcement_id=str(uuid4()),
                    institution_id=inst.id,
                    created_by_user_id=officer.id,
                    title=ann_title,
                    body=ann_body,
                    priority=ann_priority,
                )
            )
            summary["sample_announcements_created"] += 1

    db.flush()
    return summary


def cmd_seed_demo_officer(args: argparse.Namespace) -> None:
    """Provision the PP-DEMO Placement Officer account and clearly labeled [Sample Demo] institutional data."""
    session_factory = get_session_factory()
    db = session_factory()
    try:
        summary = seed_demo_officer_environment(
            db,
            institution_code=args.code,
            institution_name=args.name,
            officer_email=args.officer_email,
            officer_name=args.officer_name,
            officer_password=args.officer_password,
            reset_password=bool(args.reset_password),
        )
        db.commit()
        print("Demo Placement Officer workspace is ready (idempotent, existing records preserved):")
        print(f"  Institution       : {summary['institution_code']} (created={summary['institution_created']})")
        print(f"  Demo Officer Email: {summary['officer_email']} (created={summary['officer_created']})")
        print(f"  Sample Students   : +{summary['sample_students_created']}")
        print(f"  Sample Notices    : +{summary['sample_notices_created']} (includes published + draft for review)")
        print(f"  Sample Apps       : +{summary['sample_applications_created']}")
        print(f"  Sample Announces  : +{summary['sample_announcements_created']}")
        print("Sign in via PlacementPilot -> 'Continue as Placement Officer (Demo)' or '/login' using the README credentials.")
    finally:
        db.close()


def cmd_claim_legacy(args: argparse.Namespace) -> None:
    """Explicitly transfer unclaimed LEGACY-DEMO records (user_id IS NULL) to an authorized user."""
    session_factory = get_session_factory()
    db = session_factory()
    try:
        email = normalize_email(args.email)
        user = db.query(UserRecord).filter(UserRecord.email == email, UserRecord.is_active.is_(True)).first()
        if user is None:
            raise SystemExit(f"Active user '{email}' not found.")
        mem = (
            db.query(InstitutionMembershipRecord)
            .filter(
                InstitutionMembershipRecord.user_id == user.id,
                InstitutionMembershipRecord.membership_status == MembershipStatus.ACTIVE.value,
            )
            .first()
        )
        if mem is None:
            raise SystemExit(f"User '{email}' has no active institution membership.")
        legacy = db.query(InstitutionRecord).filter(InstitutionRecord.institution_code == "LEGACY-DEMO").first()
        if legacy is None:
            raise SystemExit("LEGACY-DEMO institution not found; nothing to claim.")

        counts = {}
        for model in (
            SavedOpportunityRecord,
            ApplicationRecord,
            ConversationRecord,
            JobSearchRunRecord,
            DiscoveredOpportunityRecord,
            AgentRun,
            NoticeEligibilityEvaluationRecord,
            ActionTaskRecord,
        ):
            updated = (
                db.query(model)
                .filter(model.institution_id == legacy.id, model.user_id.is_(None))
                .update(
                    {"user_id": user.id, "institution_id": mem.institution_id},
                    synchronize_session=False,
                )
            )
            counts[model.__tablename__] = updated

        # Legacy student profile: only assign if the target user doesn't already have a profile
        existing_prof = db.query(StudentProfileRecord).filter(StudentProfileRecord.user_id == user.id).first()
        if existing_prof is None:
            counts["student_profiles"] = (
                db.query(StudentProfileRecord)
                .filter(StudentProfileRecord.institution_id == legacy.id, StudentProfileRecord.user_id.is_(None))
                .update(
                    {
                        "user_id": user.id,
                        "institution_id": mem.institution_id,
                        "profile_key": f"user:{user.user_id}",
                    },
                    synchronize_session=False,
                )
            )
        else:
            counts["student_profiles"] = 0

        counts["notice_documents"] = (
            db.query(NoticeDocumentRecord)
            .filter(NoticeDocumentRecord.institution_id == legacy.id, NoticeDocumentRecord.uploaded_by_user_id.is_(None))
            .update(
                {"uploaded_by_user_id": user.id, "institution_id": mem.institution_id},
                synchronize_session=False,
            )
        )
        counts["placement_notices"] = (
            db.query(PlacementNoticeRecord)
            .filter(PlacementNoticeRecord.institution_id == legacy.id, PlacementNoticeRecord.created_by_user_id.is_(None))
            .update(
                {"created_by_user_id": user.id, "institution_id": mem.institution_id},
                synchronize_session=False,
            )
        )
        db.commit()
        print(f"Claimed unclaimed LEGACY-DEMO rows for {email} (institution_id={mem.institution_id}):")
        for k, v in counts.items():
            print(f"  {k}: {v}")
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="PlacementPilot institution & legacy bootstrap CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p0 = sub.add_parser("list-institutions", help="List institutions and their codes")
    p0.set_defaults(func=cmd_list_institutions)

    p1 = sub.add_parser("create-institution", help="Create an active institution and optionally invite its first officer")
    p1.add_argument("--name", required=True)
    p1.add_argument("--code", required=True)
    p1.add_argument("--domain", default=None)
    p1.add_argument("--website", default=None)
    p1.add_argument("--invite-officer", default=None)
    p1.add_argument("--expires-days", type=int, default=7)
    p1.set_defaults(func=cmd_create_institution)

    p_inv = sub.add_parser("invite-officer", help="Generate a one-time Placement Officer invitation token for an existing institution")
    p_inv.add_argument("--code", required=True, help="Existing active institution code")
    p_inv.add_argument("--email", required=True, help="Email address of the invited Placement Officer")
    p_inv.add_argument("--expires-days", type=int, default=7, help="Validity in days (1-30, default 7)")
    p_inv.set_defaults(func=cmd_invite_officer)

    p_list_inv = sub.add_parser("list-officer-invites", help="List officer invitation metadata for an institution (never exposes tokens)")
    p_list_inv.add_argument("--code", required=True, help="Existing institution code")
    p_list_inv.set_defaults(func=cmd_list_officer_invites)

    p_rev = sub.add_parser("revoke-officer-invite", help="Safely revoke a pending officer invitation by ID or email, scoped to an institution")
    p_rev.add_argument("--code", required=True, help="Existing institution code")
    p_rev.add_argument("--invitation-id", default=None, help="Specific invitation_id UUID to revoke")
    p_rev.add_argument("--email", default=None, help="Invited email address whose pending invitation(s) should be revoked")
    p_rev.set_defaults(func=cmd_revoke_officer_invite)

    p2 = sub.add_parser("create-officer", help="Provision an active Placement Officer for an institution")
    p2.add_argument("--code", required=True)
    p2.add_argument("--email", required=True)
    p2.add_argument("--name", required=True)
    p2.add_argument("--password", default=None)
    p2.set_defaults(func=cmd_create_officer)

    p_demo = sub.add_parser(
        "seed-demo-officer",
        help="Idempotently provision the PP-DEMO Placement Officer account and [Sample Demo] data for evaluation",
    )
    p_demo.add_argument("--code", default=DEFAULT_DEMO_INSTITUTION_CODE, help="Designated demo institution code (PP-DEMO)")
    p_demo.add_argument("--name", default=DEFAULT_DEMO_INSTITUTION_NAME, help="Demo institution display name")
    p_demo.add_argument("--officer-email", default=DEFAULT_DEMO_OFFICER_EMAIL, help="Demo Placement Officer email")
    p_demo.add_argument("--officer-name", default=DEFAULT_DEMO_OFFICER_NAME, help="Demo Placement Officer display name")
    p_demo.add_argument("--officer-password", default=None, help="Optional custom strong password (or set DEMO_OFFICER_PASSWORD)")
    p_demo.add_argument("--reset-password", action="store_true", help="Reset the demo officer password if account already exists")
    p_demo.set_defaults(func=cmd_seed_demo_officer)

    p3 = sub.add_parser("claim-legacy", help="Assign unclaimed LEGACY-DEMO records to an authorized user")
    p3.add_argument("--email", required=True)
    p3.set_defaults(func=cmd_claim_legacy)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
