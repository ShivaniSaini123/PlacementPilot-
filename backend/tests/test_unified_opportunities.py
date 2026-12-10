"""Comprehensive tests for the Unified Personalized Opportunities Hub.

Covers:
- Off-campus classification for Jooble / Remotive discovered jobs
- Evidence-based ON_CAMPUS / POOL_CAMPUS / OFF_CAMPUS / UNKNOWN classification for notices
- Deterministic profile eligibility across arbitrary branches, degrees, CGPA/CPI scales,
  active & historical backlogs, Class 10/12 percentages, education gaps, and missing profile data
- Personalized For You ranking & ineligible/expired exclusion vs All Opportunities transparency
- Cross-provider duplicate deduplication
- Multi-tenant / cross-institution & private-notice isolation
- Automatic eligibility recalculation on student profile update & officer notice publication
- Saved opportunities & application tracking integration
"""

from datetime import datetime, timedelta, timezone
from typing import Dict, Tuple
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import create_access_token, hash_password
from app.database.auth_models import (
    InstitutionMembershipRecord,
    InstitutionRecord,
    InstitutionRole,
    MembershipStatus,
    UserRecord,
)
from app.database.placement_models import (
    DiscoveredOpportunityRecord,
    JobSearchRunRecord,
    StudentProfileRecord,
)
from app.main import app
from app.services.notice_extractor import extract_text_document, parse_notice_pages
from app.services.search_history import make_opportunity_key
from app.tools.eligibility_engine import evaluate_comprehensive_eligibility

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


def _seed_user(
    db: Session,
    *,
    institution: InstitutionRecord,
    email: str,
    full_name: str,
    role: str,
    branch: str = "Electrical Engineering",
    degree: str = "B.Tech",
    grad_year: int = 2027,
    cgpa: float = 8.4,
    active_backlogs: int = 0,
    grading_scale: str = "10.0",
    historical_backlogs=None,
    class_10_percentage=None,
    class_12_percentage=None,
    education_gap_years=None,
) -> Tuple[UserRecord, str]:
    user = UserRecord(
        user_id=str(uuid4()),
        full_name=full_name,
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
            institution_id=institution.id,
            role=role,
            membership_status=MembershipStatus.ACTIVE.value,
        )
    )
    if role == InstitutionRole.STUDENT.value:
        db.add(
            StudentProfileRecord(
                profile_key=f"user:{user.user_id}",
                user_id=user.id,
                institution_id=institution.id,
                full_name=full_name,
                degree=degree,
                branch=branch,
                graduation_year=grad_year,
                cgpa=cgpa,
                grading_scale=grading_scale,
                active_backlogs=active_backlogs,
                historical_backlogs=historical_backlogs,
                class_10_percentage=class_10_percentage,
                class_12_percentage=class_12_percentage,
                education_gap_years=education_gap_years,
                is_completed=True,
            )
        )
    db.commit()
    db.refresh(user)
    tok, _ = create_access_token(
        user_uuid=user.user_id,
        user_pk=user.id,
        institution_pk=institution.id,
        institution_uuid=institution.institution_id,
        role=role,
    )
    return user, tok


def _auth(tok: str) -> Dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


def _seed_discovered_job(
    db: Session,
    *,
    user: UserRecord,
    institution: InstitutionRecord,
    title: str,
    company: str,
    provider: str,
    url: str,
    location: str = "Bengaluru",
    work_mode: str = "Remote",
    role_type: str = "Internship",
    experience_level: str = "entry_or_internship",
    experience_requirement: str = "Internship / Fresher",
    compensation_display: str = "₹40,000/month",
    compensation_type: str = "stipend",
    monthly_inr_max: float = 40000.0,
    annual_inr_max=None,
    grad_year_elig: str = "2027 batch",
    link_status: str = "valid",
    retrieved_offset_minutes: int = 0,
) -> DiscoveredOpportunityRecord:
    now = datetime.now(timezone.utc) - timedelta(minutes=retrieved_offset_minutes)
    run = JobSearchRunRecord(
        user_id=user.id,
        institution_id=institution.id,
        search_id=str(uuid4()),
        query=f"{title} {company}",
        filters={},
        provider=provider,
        total_retrieved=1,
        unique_count=1,
        relevant_count=1,
        created_at=now,
    )
    db.add(run)
    db.flush()
    rec = DiscoveredOpportunityRecord(
        user_id=user.id,
        institution_id=institution.id,
        search_run_pk=run.id,
        opportunity_key=make_opportunity_key(company, title, url),
        title=title,
        company=company,
        location=location,
        work_mode=work_mode,
        role_type=role_type,
        experience_level=experience_level,
        experience_requirement=experience_requirement,
        compensation_type=compensation_type,
        compensation_period="monthly" if monthly_inr_max else "yearly",
        monthly_inr_max=monthly_inr_max,
        annual_inr_max=annual_inr_max,
        compensation_display=compensation_display,
        technologies=["Python", "React"],
        description=f"{title} opening at {company}.",
        eligibility_evidence={
            "eligibility_verified": False,
            "graduation_year_eligibility": grad_year_elig,
            "branch_cgpa_eligibility": "Not specified (Unverified)",
        },
        link_status=link_status,
        source=provider,
        provider=provider,
        opportunity_type="OFF_CAMPUS",
        url=url,
        retrieved_at=now,
    )
    db.add(rec)
    db.commit()
    return rec


# ---------------------------------------------------------------------------
# 1. Source Classification & Extended Eligibility Unit Verification
# ---------------------------------------------------------------------------


def test_notice_source_classification_strictly_evidence_based() -> None:
    """Verify ON_CAMPUS, POOL_CAMPUS, OFF_CAMPUS, and UNKNOWN classification without assumptions."""
    on_campus_doc = extract_text_document(
        "Training and Placement Cell Notice\nCompany: NovaTech\nRole: SDE Intern\n"
        "On-Campus Placement Drive for B.Tech 2027 batch. Min CGPA: 7.5. Branches: CSE, EE, ME. No active backlogs."
    )
    assert parse_notice_pages(on_campus_doc["pages"])["opportunity_type"] == "ON_CAMPUS"

    pool_doc = extract_text_document(
        "Company: AeroCore Systems\nRole: Embedded Engineer\n"
        "Pool Campus Drive for nearby engineering colleges. B.Tech ECE, EE, Mechanical Engineering. Min CGPA 7.0."
    )
    assert parse_notice_pages(pool_doc["pages"])["opportunity_type"] == "POOL_CAMPUS"

    off_campus_doc = extract_text_document(
        "Company: CloudWave\nRole: Backend Engineer\n"
        "Off-Campus Open Recruitment Drive open to all colleges across India. 2027 batch. Min CGPA 7.0."
    )
    assert parse_notice_pages(off_campus_doc["pages"])["opportunity_type"] == "OFF_CAMPUS"

    # Generic JD without drive-type evidence MUST be UNKNOWN (never assumed ON_CAMPUS!)
    unknown_doc = extract_text_document(
        "Company: MysteryCorp\nRole: Software Developer\n"
        "Responsibilities: Build APIs in Python and PostgreSQL. Minimum CGPA: 7.5. B.Tech CSE, IT."
    )
    parsed_unknown = parse_notice_pages(unknown_doc["pages"])
    assert parsed_unknown["opportunity_type"] == "UNKNOWN"
    assert parsed_unknown["structured_data"]["opportunity"]["opportunity_type"]["status"] == "Missing"


def test_eligibility_engine_extended_rules_and_scale_safety() -> None:
    """Verify arbitrary branches/degrees, scale safety (no CGPA->% conversion),
    historical backlogs, Class 10/12 percentages, education gaps, and missing profile data."""
    # 1. Arbitrary non-CS branch + non-B.Tech degree (M.Tech Biotechnology)
    res_biotech = evaluate_comprehensive_eligibility(
        student_branch="Biotechnology",
        student_degree="M.Tech",
        student_cgpa=8.1,
        active_backlogs=0,
        student_graduation_year=2027,
        required_min_cgpa=7.5,
        eligible_branches=["All Engineering Branches"],
        eligible_degrees=["B.Tech", "M.Tech"],
        eligible_graduation_years=[2027],
        max_allowed_backlogs=0,
    )
    assert res_biotech["verdict"] == "eligible"

    # 2. Grading scale mismatch (4.0 vs 10.0) -> NEVER blindly compares or converts
    res_scale = evaluate_comprehensive_eligibility(
        student_branch="Mechanical Engineering",
        student_cgpa=3.6,
        student_grading_scale="4.0",
        required_min_cgpa=7.5,
        required_grading_scale="10.0",
        eligible_branches=["Mechanical Engineering"],
    )
    assert res_scale["verdict"] != "eligible"
    assert any("scale" in m.lower() for m in res_scale["missing_information"])

    # 3. Percentage cutoff without student percentage -> NEVER converts CGPA to %
    res_pct = evaluate_comprehensive_eligibility(
        student_branch="Civil Engineering",
        student_cgpa=8.5,
        required_min_percentage=65.0,
        eligible_branches=["Civil Engineering"],
    )
    assert res_pct["verdict"] != "eligible"
    assert any("not automatically converted" in m.lower() for m in res_pct["missing_information"])

    # 4. Missing Class 12 % & historical backlogs -> NEVER silently treated as eligible!
    res_missing = evaluate_comprehensive_eligibility(
        student_branch="EE",
        student_cgpa=8.3,
        active_backlogs=0,
        required_min_cgpa=7.0,
        eligible_branches=["Electrical Engineering"],
        max_allowed_backlogs=0,
        max_historical_backlogs=0,
        min_class_12_percentage=75.0,
        max_education_gap_years=1,
    )
    assert res_missing["verdict"] != "eligible"
    assert any("class 12 percentage missing" in m.lower() for m in res_missing["missing_information"])
    assert any("historical backlog" in m.lower() for m in res_missing["missing_information"])
    assert any("education gap" in m.lower() for m in res_missing["missing_information"])

    # 5. Violated Class 10 % or historical backlogs -> definitively not_eligible
    res_fail = evaluate_comprehensive_eligibility(
        student_branch="CSE",
        student_cgpa=8.9,
        active_backlogs=0,
        student_historical_backlogs=2,
        student_class_10_percentage=72.0,
        student_class_12_percentage=85.0,
        student_education_gap_years=0,
        required_min_cgpa=7.0,
        eligible_branches=["Computer Science"],
        max_allowed_backlogs=0,
        max_historical_backlogs=0,
        min_class_10_percentage=75.0,
        min_class_12_percentage=75.0,
        max_education_gap_years=1,
    )
    assert res_fail["verdict"] == "not_eligible"
    assert len(res_fail["rejection_reasons"]) == 2


# ---------------------------------------------------------------------------
# 2. Full End-to-End Unified Personalized Feed, Privacy, Dedup & Recalc
# ---------------------------------------------------------------------------


def test_unified_personalized_opportunities_feed_e2e(isolated_test_db: Session) -> None:
    """End-to-end API test for Unified Opportunities Hub across multi-institution tenants."""
    inst_a = _seed_institution(isolated_test_db, "Institute Alpha", "UNI-ALPHA")
    inst_b = _seed_institution(isolated_test_db, "Institute Beta", "UNI-BETA")

    off_a, tok_off_a = _seed_user(
        isolated_test_db,
        institution=inst_a,
        email="officer.a@alpha.edu",
        full_name="Officer Alpha",
        role=InstitutionRole.PLACEMENT_OFFICER.value,
    )
    off_b, tok_off_b = _seed_user(
        isolated_test_db,
        institution=inst_b,
        email="officer.b@beta.edu",
        full_name="Officer Beta",
        role=InstitutionRole.PLACEMENT_OFFICER.value,
    )
    stu_a1, tok_a1 = _seed_user(
        isolated_test_db,
        institution=inst_a,
        email="stu.a1@alpha.edu",
        full_name="Student EE",
        role=InstitutionRole.STUDENT.value,
        branch="Electrical Engineering",
        degree="B.Tech",
        grad_year=2027,
        cgpa=7.2,
        active_backlogs=0,
        historical_backlogs=0,
        class_10_percentage=88.0,
        class_12_percentage=None,  # Intentionally missing to test Needs Profile Update!
        education_gap_years=0,
    )
    stu_a2, tok_a2 = _seed_user(
        isolated_test_db,
        institution=inst_a,
        email="stu.a2@alpha.edu",
        full_name="Student Mech",
        role=InstitutionRole.STUDENT.value,
        branch="Mechanical Engineering",
        degree="B.Tech",
        grad_year=2027,
        cgpa=8.8,
        active_backlogs=0,
        historical_backlogs=0,
        class_10_percentage=91.0,
        class_12_percentage=89.0,
        education_gap_years=0,
    )
    stu_b1, tok_b1 = _seed_user(
        isolated_test_db,
        institution=inst_b,
        email="stu.b1@beta.edu",
        full_name="Student Beta",
        role=InstitutionRole.STUDENT.value,
        branch="Computer Science",
        degree="B.Tech",
        grad_year=2027,
        cgpa=9.0,
        active_backlogs=0,
    )

    client = TestClient(app)

    # --- Officer A publishes 4 notices: ON_CAMPUS (eligible), ON_CAMPUS (not eligible due to CGPA 8.5),
    #     POOL_CAMPUS (needs Class 12 % on profile), and UNKNOWN (no drive type stated) ---
    n1 = client.post(
        "/api/notices/text",
        headers=_auth(tok_off_a),
        json={
            "title": "ApexGrid On-Campus SDE",
            "text": (
                "Training and Placement Cell Notice — On-Campus Placement Drive\n"
                "Company: ApexGrid Systems\nRole: Graduate Software Engineer\n"
                "Employment: Full-Time\nLocation: Bengaluru (Hybrid)\n"
                "Eligibility: B.Tech CSE, IT, ECE, EE. Batch: 2027. Min CGPA: 7.0. No active backlogs.\n"
                "CTC: 14 LPA. Application Deadline: 2027-10-20\n"
                "Apply: https://careers.apexgrid.example/campus"
            ),
        },
    ).json()["notice"]
    assert n1["opportunity_type"] == "ON_CAMPUS"
    assert client.put(
        f"/api/notices/{n1['notice_id']}/review",
        headers=_auth(tok_off_a),
        json={"approve": True, "change_summary": "Officer published ON_CAMPUS drive"},
    ).status_code == 200

    n2 = client.post(
        "/api/notices/text",
        headers=_auth(tok_off_a),
        json={
            "title": "QuantPeak High-CGPA Drive",
            "text": (
                "On-Campus Placement Drive\nCompany: QuantPeak Labs\nRole: Quant Software Engineer\n"
                "Eligibility: B.Tech CSE, IT only. Batch: 2027. Min CGPA: 8.5. No active backlogs.\n"
                "CTC: 28 LPA. Application Deadline: 2027-10-25"
            ),
        },
    ).json()["notice"]
    assert client.put(
        f"/api/notices/{n2['notice_id']}/review",
        headers=_auth(tok_off_a),
        json={"approve": True, "change_summary": "Officer published strict notice"},
    ).status_code == 200

    n3 = client.post(
        "/api/notices/text",
        headers=_auth(tok_off_a),
        json={
            "title": "AeroCore Pool Campus Drive",
            "text": (
                "Pool Campus Drive for regional engineering colleges\n"
                "Company: AeroCore Systems\nRole: Systems Engineer\n"
                "Eligibility: B.Tech All Engineering Branches. Batch: 2027. Min CGPA: 7.0. No active backlogs. "
                "No historical backlogs. Minimum 75% in Class 12. Max 1 year education gap.\n"
                "Stipend: ₹35,000/month. CTC: 11 LPA. Application Deadline: 2027-11-05"
            ),
        },
    ).json()["notice"]
    assert n3["opportunity_type"] == "POOL_CAMPUS"
    assert client.put(
        f"/api/notices/{n3['notice_id']}/review",
        headers=_auth(tok_off_a),
        json={"approve": True, "change_summary": "Officer published POOL_CAMPUS drive"},
    ).status_code == 200

    # Officer A keeps a draft UNPUBLISHED notice -> MUST NOT appear in student feeds!
    client.post(
        "/api/notices/text",
        headers=_auth(tok_off_a),
        json={
            "title": "Secret Draft Notice",
            "text": "On-Campus Placement Drive\nCompany: SecretCorp\nRole: SDE\nB.Tech EE. Min CGPA 6.0. Batch 2027.",
        },
    )

    # Officer B publishes a notice in Institution Beta -> MUST NEVER leak to Institution Alpha students!
    nb = client.post(
        "/api/notices/text",
        headers=_auth(tok_off_b),
        json={
            "title": "Beta-Only Campus Drive",
            "text": "On-Campus Placement Drive\nCompany: BetaExclusive\nRole: SDE\nB.Tech All Engineering Branches. Min CGPA 6.0. Batch 2027. No active backlogs.",
        },
    ).json()["notice"]
    assert client.put(
        f"/api/notices/{nb['notice_id']}/review",
        headers=_auth(tok_off_b),
        json={"approve": True, "change_summary": "Beta officer publish"},
    ).status_code == 200

    # Student A2 uploads a PRIVATE notice (UNKNOWN drive type) -> MUST NEVER appear for Student A1!
    n_priv_a2 = client.post(
        "/api/notices/text",
        headers=_auth(tok_a2),
        json={
            "title": "Private A2 JD",
            "text": "Company: PrivateOnlyCo\nRole: Robotics Engineer\nB.Tech Mechanical Engineering. Batch 2027. Min CGPA 7.0. No active backlogs.",
        },
    ).json()["notice"]
    assert n_priv_a2["opportunity_type"] == "UNKNOWN"

    # --- Seed internet-discovered jobs for Student A1:
    #     1. Duplicate SDE Intern across Jooble AND Remotive -> must deduplicate into ONE card!
    #     2. Expired external job -> must be flagged & excluded from For You! ---
    _seed_discovered_job(
        isolated_test_db,
        user=stu_a1,
        institution=inst_a,
        title="Backend SDE Intern",
        company="Stripe India",
        provider="Jooble",
        url="https://jobs.stripe.example/sde-intern?utm_source=jooble",
        compensation_display="₹50,000/month",
        monthly_inr_max=50000.0,
        grad_year_elig="2027 batch",
    )
    _seed_discovered_job(
        isolated_test_db,
        user=stu_a1,
        institution=inst_a,
        title="Backend SDE Intern",
        company="Stripe India",
        provider="Remotive",
        url="https://jobs.stripe.example/sde-intern?utm_source=remotive",
        compensation_display="₹50,000/month",
        monthly_inr_max=50000.0,
        grad_year_elig="2027 batch",
        retrieved_offset_minutes=5,
    )
    _seed_discovered_job(
        isolated_test_db,
        user=stu_a1,
        institution=inst_a,
        title="Closed Old Intern",
        company="OldCo",
        provider="Jooble",
        url="https://oldco.example/closed",
        link_status="expired",
    )

    # --- Verify Student A1 Personalized "For You" Feed ---
    r_for_you = client.get("/api/opportunities/unified?feed=for_you", headers=_auth(tok_a1))
    assert r_for_you.status_code == 200, r_for_you.text
    fy = r_for_you.json()
    companies_fy = [it["company"] for it in fy["items"]]

    # Privacy checks: NO BetaExclusive, NO SecretCorp (draft), NO PrivateOnlyCo (A2's private notice)
    assert "BetaExclusive" not in companies_fy
    assert "SecretCorp" not in companies_fy
    assert "PrivateOnlyCo" not in companies_fy

    # Definitively ineligible (QuantPeak) and expired (OldCo) excluded from default For You!
    assert "QuantPeak Labs" not in companies_fy
    assert "OldCo" not in companies_fy
    assert fy["excluded_not_eligible_count"] == 1
    assert fy["excluded_expired_count"] == 1

    # Duplicate Stripe India job across Jooble + Remotive deduplicated into ONE OFF_CAMPUS card!
    stripe_cards = [it for it in fy["items"] if it["company"] == "Stripe India"]
    assert len(stripe_cards) == 1
    assert stripe_cards[0]["opportunity_type"] == "OFF_CAMPUS"
    assert set(stripe_cards[0]["sources_seen"]) == {"Jooble", "Remotive"}
    assert fy["counts"]["duplicates_merged"] >= 1

    # Eligible ON_CAMPUS notice (ApexGrid) ranks FIRST!
    assert fy["items"][0]["company"] == "ApexGrid Systems"
    assert fy["items"][0]["opportunity_type"] == "ON_CAMPUS"
    assert fy["items"][0]["eligibility"]["verdict"] == "eligible"

    # Pool-Campus AeroCore requires Class 12 % (missing on A1) -> needs_clarification with clear reason!
    aero_card = next(it for it in fy["items"] if it["company"] == "AeroCore Systems")
    assert aero_card["opportunity_type"] == "POOL_CAMPUS"
    assert aero_card["eligibility"]["verdict"] == "needs_clarification"
    assert any("class 12" in r.lower() for r in aero_card["eligibility"]["reasons"])

    # --- Verify "All Opportunities" shows excluded QuantPeak with exact rejection reasons ---
    r_all = client.get("/api/opportunities/unified?feed=all", headers=_auth(tok_a1))
    assert r_all.status_code == 200
    all_items = r_all.json()["items"]
    quant_card = next(it for it in all_items if it["company"] == "QuantPeak Labs")
    assert quant_card["eligibility"]["verdict"] == "not_eligible"
    assert any("8.50" in r and "7.20" in r for r in quant_card["eligibility"]["reasons"])

    # --- Verify Source Tabs & Filters ---
    assert [it["company"] for it in client.get("/api/opportunities/unified?feed=pool_campus", headers=_auth(tok_a1)).json()["items"]] == ["AeroCore Systems"]
    off_items = client.get("/api/opportunities/unified?feed=off_campus", headers=_auth(tok_a1)).json()["items"]
    assert all(it["opportunity_type"] == "OFF_CAMPUS" for it in off_items)
    assert len(client.get("/api/opportunities/unified?feed=all&min_stipend_inr=45000", headers=_auth(tok_a1)).json()["items"]) == 1

    # --- Verify Profile Update Triggers Eligibility Recalculation! ---
    # Student A1 fills in missing Class 12 % = 86.0 -> AeroCore immediately becomes ELIGIBLE!
    r_prof = client.put(
        "/api/students/me",
        headers=_auth(tok_a1),
        json={
            "full_name": "Student EE",
            "degree": "B.Tech",
            "branch": "Electrical Engineering",
            "graduation_year": 2027,
            "cgpa": 7.2,
            "grading_scale": "10.0",
            "active_backlogs": 0,
            "historical_backlogs": 0,
            "class_10_percentage": 88.0,
            "class_12_percentage": 86.0,
            "education_gap_years": 0,
        },
    )
    assert r_prof.status_code == 200
    r_fy_after = client.get("/api/opportunities/unified?feed=for_you", headers=_auth(tok_a1))
    aero_after = next(it for it in r_fy_after.json()["items"] if it["company"] == "AeroCore Systems")
    assert aero_after["eligibility"]["verdict"] == "eligible"

    # --- Verify Saved Opportunities & Application Tracking Integration ---
    r_save = client.post(
        "/api/saved-opportunities",
        headers=_auth(tok_a1),
        json={
            "title": "Backend SDE Intern",
            "company": "Stripe India",
            "opportunity_type": "OFF_CAMPUS",
            "url": "https://jobs.stripe.example/sde-intern?utm_source=jooble",
            "salary": "₹50,000/month",
        },
    )
    assert r_save.status_code == 200
    r_saved_feed = client.get("/api/opportunities/unified?feed=saved", headers=_auth(tok_a1))
    assert r_saved_feed.status_code == 200
    assert any(it["company"] == "Stripe India" and it["is_saved"] for it in r_saved_feed.json()["items"])

    r_app = client.post(
        "/api/applications",
        headers=_auth(tok_a1),
        json={
            "company": "ApexGrid Systems",
            "role": "Graduate Software Engineer",
            "status": "Applied",
            "notice_id": n1["notice_id"],
        },
    )
    assert r_app.status_code == 200
    r_applied_feed = client.get("/api/opportunities/unified?feed=applied", headers=_auth(tok_a1))
    assert r_applied_feed.status_code == 200
    applied_cards = r_applied_feed.json()["items"]
    assert any(it["company"] == "ApexGrid Systems" and it["application_status"] == "Applied" for it in applied_cards)

    # --- Cross-Institution Privacy Verification for Institution Beta Student ---
    r_b1 = client.get("/api/opportunities/unified?feed=all", headers=_auth(tok_b1))
    assert r_b1.status_code == 200
    b1_companies = [it["company"] for it in r_b1.json()["items"]]
    assert "BetaExclusive" in b1_companies
    assert "ApexGrid Systems" not in b1_companies
    assert "AeroCore Systems" not in b1_companies
    assert "Stripe India" not in b1_companies
