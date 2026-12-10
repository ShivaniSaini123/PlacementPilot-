"""Institution-scoped Placement Officer operations: dashboard analytics, student directory, notice management, applications, and announcements.

Security invariants:
- Every /api/officer/* route requires require_placement_officer and strictly filters by auth.institution_id.
- Never exposes password hashes, refresh tokens, or private student conversations.
- Cross-institution resource access is rejected with 403/404.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_auth, require_placement_officer, require_same_institution
from app.database.auth_models import (
    InstitutionAnnouncementRecord,
    InstitutionMembershipRecord,
    InstitutionRole,
    MembershipStatus,
    UserRecord,
)
from app.database.notice_models import PlacementNoticeRecord
from app.database.placement_models import ApplicationRecord, StudentProfileRecord
from app.database.session import get_db
from app.services.notice_eligibility import evaluate_notice_against_profile

router = APIRouter(tags=["Placement Officer Operations"])


class AnnouncementCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=3, max_length=255)
    body: str = Field(..., min_length=5, max_length=4000)
    priority: str = Field(default="normal", pattern="^(normal|high|urgent)$")


def _load_institution_students(
    db: Session,
    institution_id: int,
) -> List[tuple]:
    """Return active student (UserRecord, StudentProfileRecord | None) pairs strictly within one institution."""
    rows = (
        db.query(UserRecord, StudentProfileRecord)
        .join(
            InstitutionMembershipRecord,
            InstitutionMembershipRecord.user_id == UserRecord.id,
        )
        .outerjoin(
            StudentProfileRecord,
            StudentProfileRecord.user_id == UserRecord.id,
        )
        .filter(
            InstitutionMembershipRecord.institution_id == institution_id,
            InstitutionMembershipRecord.role == InstitutionRole.STUDENT.value,
            InstitutionMembershipRecord.membership_status == MembershipStatus.ACTIVE.value,
            UserRecord.is_active.is_(True),
        )
        .order_by(UserRecord.full_name.asc())
        .all()
    )
    return rows


@router.get(
    "/api/officer/dashboard",
    summary="Institution-wide placement analytics strictly scoped to the officer's institution",
)
def get_officer_dashboard(
    auth: AuthContext = Depends(require_placement_officer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    student_rows = _load_institution_students(db, auth.institution_id)
    total_students = len(student_rows)

    notices = (
        db.query(PlacementNoticeRecord)
        .filter(
            PlacementNoticeRecord.institution_id == auth.institution_id,
            PlacementNoticeRecord.visibility.in_(["officer_draft", "institution_published"]),
        )
        .order_by(PlacementNoticeRecord.updated_at.desc())
        .all()
    )
    active_published = [
        n for n in notices if n.visibility == "institution_published" and n.status == "approved"
    ]
    draft_notices = [n for n in notices if n.status == "draft_review"]
    notices_with_issues = [
        n for n in notices if (n.conflicts or n.missing_fields) and n.status != "archived"
    ]

    apps = (
        db.query(ApplicationRecord)
        .filter(ApplicationRecord.institution_id == auth.institution_id)
        .all()
    )
    stage_distribution: Dict[str, int] = {}
    applied_user_ids = set()
    apps_by_notice: Dict[int, set] = {}
    apps_by_company: Dict[str, set] = {}
    for a in apps:
        stage_distribution[a.status] = stage_distribution.get(a.status, 0) + 1
        if a.user_id is not None:
            applied_user_ids.add(a.user_id)
            if a.notice_id is not None:
                apps_by_notice.setdefault(a.notice_id, set()).add(a.user_id)
            apps_by_company.setdefault((a.company or "").strip().lower(), set()).add(a.user_id)

    opportunity_eligibility: List[Dict[str, Any]] = []
    students_eligible_any = set()
    students_awaiting_action = set()

    for n in active_published[:25]:
        elig_count = 0
        cond_count = 0
        clarify_count = 0
        not_elig_count = 0
        applied_for_notice = set(apps_by_notice.get(n.id, set()))
        if n.company_name:
            applied_for_notice |= apps_by_company.get(n.company_name.strip().lower(), set())

        for user, profile in student_rows:
            ev = evaluate_notice_against_profile(n, profile)
            v = ev["verdict"]
            if v == "eligible":
                elig_count += 1
                students_eligible_any.add(user.id)
                if user.id not in applied_for_notice:
                    students_awaiting_action.add(user.id)
            elif v == "conditionally_eligible":
                cond_count += 1
                students_eligible_any.add(user.id)
                if user.id not in applied_for_notice:
                    students_awaiting_action.add(user.id)
            elif v == "needs_clarification":
                clarify_count += 1
            elif v == "not_eligible":
                not_elig_count += 1

        opportunity_eligibility.append(
            {
                "notice_id": n.notice_id,
                "title": n.title,
                "company_name": n.company_name or n.title,
                "role_title": n.role_title,
                "deadline_iso": n.deadline_iso,
                "eligible_students": elig_count,
                "conditionally_eligible_students": cond_count,
                "needs_clarification_students": clarify_count,
                "not_eligible_students": not_elig_count,
                "applied_students": len(applied_for_notice),
                "conflicts_count": len(n.conflicts or []),
                "missing_fields_count": len(n.missing_fields or []),
            }
        )

    upcoming_drives = sorted(
        [
            {
                "notice_id": n.notice_id,
                "company_name": n.company_name or n.title,
                "role_title": n.role_title,
                "deadline_iso": n.deadline_iso,
                "status": n.status,
            }
            for n in active_published
            if n.deadline_iso
        ],
        key=lambda x: x["deadline_iso"],
    )[:10]

    return {
        "institution": {
            "institution_id": auth.institution.institution_id,
            "institution_name": auth.institution.institution_name,
            "institution_code": auth.institution.institution_code,
        },
        "total_students": total_students,
        "active_notices_count": len(active_published),
        "draft_notices_count": len(draft_notices),
        "notices_needing_review_count": len(notices_with_issues),
        "students_who_applied_count": len(applied_user_ids),
        "students_eligible_any_count": len(students_eligible_any),
        "students_awaiting_action_count": len(students_awaiting_action),
        "total_applications": len(apps),
        "application_stage_distribution": stage_distribution,
        "opportunity_eligibility": opportunity_eligibility,
        "upcoming_drives": upcoming_drives,
    }


@router.get(
    "/api/officer/students",
    summary="Paginated, filtered student directory scoped strictly to the officer's institution",
)
def list_officer_students(
    search: Optional[str] = Query(default=None, max_length=120),
    branch: Optional[str] = Query(default=None, max_length=120),
    graduation_year: Optional[int] = Query(default=None, ge=2020, le=2035),
    min_cgpa: Optional[float] = Query(default=None, ge=0.0, le=10.0),
    max_backlogs: Optional[int] = Query(default=None, ge=0, le=50),
    page: int = Query(default=1, ge=1, le=200),
    page_size: int = Query(default=20, ge=1, le=50),
    auth: AuthContext = Depends(require_placement_officer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    student_rows = _load_institution_students(db, auth.institution_id)
    apps = (
        db.query(ApplicationRecord)
        .filter(ApplicationRecord.institution_id == auth.institution_id)
        .all()
    )
    app_counts: Dict[int, int] = {}
    latest_stage: Dict[int, str] = {}
    for a in apps:
        if a.user_id is not None:
            app_counts[a.user_id] = app_counts.get(a.user_id, 0) + 1
            if a.user_id not in latest_stage:
                latest_stage[a.user_id] = a.status

    q_search = search.strip().lower() if search and search.strip() else None
    q_branch = branch.strip().lower() if branch and branch.strip() else None

    filtered: List[Dict[str, Any]] = []
    for user, profile in student_rows:
        if q_search:
            haystack = " ".join(
                [
                    (user.full_name or "").lower(),
                    (user.email or "").lower(),
                    (profile.student_identifier or "").lower() if profile else "",
                ]
            )
            if q_search not in haystack:
                continue
        if q_branch and (not profile or q_branch not in (profile.branch or "").lower()):
            continue
        if graduation_year is not None and (not profile or profile.graduation_year != graduation_year):
            continue
        if min_cgpa is not None and (not profile or float(profile.cgpa) < min_cgpa):
            continue
        if max_backlogs is not None and (not profile or int(profile.active_backlogs) > max_backlogs):
            continue

        # Only authorized placement profile fields — never passwords, tokens, or private chat history
        filtered.append(
            {
                "user_id": user.user_id,
                "full_name": (profile.full_name if profile and profile.full_name else user.full_name),
                "email": user.email,
                "student_identifier": profile.student_identifier if profile else None,
                "degree": profile.degree if profile else None,
                "branch": profile.branch if profile else None,
                "graduation_year": profile.graduation_year if profile else None,
                "cgpa": profile.cgpa if profile else None,
                "active_backlogs": profile.active_backlogs if profile else None,
                "applications_count": app_counts.get(user.id, 0),
                "latest_application_status": latest_stage.get(user.id),
                "is_email_verified": user.is_email_verified,
            }
        )

    total = len(filtered)
    start = (page - 1) * page_size
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max((total + page_size - 1) // page_size, 1),
        "items": filtered[start : start + page_size],
    }


@router.get(
    "/api/officer/students/{student_user_id}",
    summary="Authorized student placement detail with eligibility against institution notices",
)
def get_officer_student_detail(
    student_user_id: str,
    auth: AuthContext = Depends(require_placement_officer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    row = (
        db.query(UserRecord, StudentProfileRecord)
        .join(InstitutionMembershipRecord, InstitutionMembershipRecord.user_id == UserRecord.id)
        .outerjoin(StudentProfileRecord, StudentProfileRecord.user_id == UserRecord.id)
        .filter(
            UserRecord.user_id == student_user_id,
            InstitutionMembershipRecord.institution_id == auth.institution_id,
            InstitutionMembershipRecord.role == InstitutionRole.STUDENT.value,
        )
        .first()
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Student not found in your institution.",
        )
    user, profile = row

    published_notices = (
        db.query(PlacementNoticeRecord)
        .filter(
            PlacementNoticeRecord.institution_id == auth.institution_id,
            PlacementNoticeRecord.visibility == "institution_published",
            PlacementNoticeRecord.status == "approved",
        )
        .order_by(PlacementNoticeRecord.updated_at.desc())
        .all()
    )
    eligibility_overview = []
    for n in published_notices:
        ev = evaluate_notice_against_profile(n, profile)
        eligibility_overview.append(
            {
                "notice_id": n.notice_id,
                "company_name": n.company_name or n.title,
                "role_title": n.role_title,
                "deadline_iso": n.deadline_iso,
                "verdict": ev["verdict"],
                "explanation": ev["explanation"],
            }
        )

    apps = (
        db.query(ApplicationRecord)
        .filter(
            ApplicationRecord.user_id == user.id,
            ApplicationRecord.institution_id == auth.institution_id,
        )
        .order_by(ApplicationRecord.updated_at.desc())
        .all()
    )

    return {
        "student": {
            "user_id": user.user_id,
            "full_name": profile.full_name if profile and profile.full_name else user.full_name,
            "email": user.email,
            "student_identifier": profile.student_identifier if profile else None,
            "degree": profile.degree if profile else None,
            "branch": profile.branch if profile else None,
            "graduation_year": profile.graduation_year if profile else None,
            "cgpa": profile.cgpa if profile else None,
            "active_backlogs": profile.active_backlogs if profile else None,
        },
        "eligibility_overview": eligibility_overview,
        "applications": [
            {
                "id": a.id,
                "company": a.company,
                "role": a.role,
                "status": a.status,
                "deadline": a.deadline,
                "updated_at": a.updated_at.isoformat() if a.updated_at else None,
            }
            for a in apps
        ],
    }


@router.get(
    "/api/officer/notices",
    summary="List institution placement notices (draft, published, archived) with student eligibility counts",
)
def list_officer_notices(
    status_filter: Optional[str] = Query(default=None, alias="status", max_length=32),
    auth: AuthContext = Depends(require_placement_officer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    q = db.query(PlacementNoticeRecord).filter(
        PlacementNoticeRecord.institution_id == auth.institution_id,
        PlacementNoticeRecord.visibility.in_(["officer_draft", "institution_published"]),
    )
    if status_filter:
        q = q.filter(PlacementNoticeRecord.status == status_filter)
    notices = q.order_by(PlacementNoticeRecord.updated_at.desc()).all()
    student_rows = _load_institution_students(db, auth.institution_id)

    items = []
    for n in notices:
        eligible_cnt = 0
        for _, prof in student_rows:
            ev = evaluate_notice_against_profile(n, prof)
            if ev["verdict"] in ("eligible", "conditionally_eligible"):
                eligible_cnt += 1
        items.append(
            {
                "notice_id": n.notice_id,
                "title": n.title,
                "company_name": n.company_name,
                "role_title": n.role_title,
                "status": n.status,
                "visibility": n.visibility,
                "extraction_status": n.extraction_status,
                "current_version": n.current_version,
                "deadline_iso": n.deadline_iso,
                "conflicts_count": len(n.conflicts or []),
                "missing_fields_count": len(n.missing_fields or []),
                "eligible_students_count": eligible_cnt,
                "updated_at": n.updated_at.isoformat() if n.updated_at else None,
            }
        )
    return {"total": len(items), "items": items}


@router.post(
    "/api/officer/notices/{notice_id}/archive",
    summary="Archive an institution placement notice",
)
def archive_officer_notice(
    notice_id: str,
    auth: AuthContext = Depends(require_placement_officer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    notice = (
        db.query(PlacementNoticeRecord)
        .filter(PlacementNoticeRecord.notice_id == notice_id)
        .first()
    )
    if notice is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notice not found.")
    require_same_institution(auth, notice.institution_id, resource_label="placement_notice")
    if notice.visibility == "private_student":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cannot archive a student's private notice.")
    notice.status = "archived"
    notice.updated_at = datetime.now(timezone.utc)
    db.commit()
    return {"notice_id": notice.notice_id, "status": notice.status}


@router.get(
    "/api/officer/applications",
    summary="List institution-wide student application progress (paginated, filtered)",
)
def list_officer_applications(
    company: Optional[str] = Query(default=None, max_length=120),
    status_filter: Optional[str] = Query(default=None, alias="status", max_length=60),
    page: int = Query(default=1, ge=1, le=200),
    page_size: int = Query(default=25, ge=1, le=50),
    auth: AuthContext = Depends(require_placement_officer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    q = (
        db.query(ApplicationRecord, UserRecord, StudentProfileRecord)
        .outerjoin(UserRecord, UserRecord.id == ApplicationRecord.user_id)
        .outerjoin(StudentProfileRecord, StudentProfileRecord.user_id == ApplicationRecord.user_id)
        .filter(ApplicationRecord.institution_id == auth.institution_id)
    )
    if company and company.strip():
        q = q.filter(ApplicationRecord.company.ilike(f"%{company.strip()}%"))
    if status_filter:
        q = q.filter(ApplicationRecord.status == status_filter)
    rows = q.order_by(ApplicationRecord.updated_at.desc()).all()

    total = len(rows)
    start = (page - 1) * page_size
    page_rows = rows[start : start + page_size]
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max((total + page_size - 1) // page_size, 1),
        "items": [
            {
                "id": app_rec.id,
                "student_user_id": user.user_id if user else None,
                "student_name": (prof.full_name if prof and prof.full_name else (user.full_name if user else "Unknown")),
                "student_branch": prof.branch if prof else None,
                "student_cgpa": prof.cgpa if prof else None,
                "company": app_rec.company,
                "role": app_rec.role,
                "status": app_rec.status,
                "deadline": app_rec.deadline,
                "updated_at": app_rec.updated_at.isoformat() if app_rec.updated_at else None,
            }
            for app_rec, user, prof in page_rows
        ],
    }


@router.post(
    "/api/officer/announcements",
    status_code=status.HTTP_201_CREATED,
    summary="Publish an institution-wide placement announcement",
)
def create_announcement(
    payload: AnnouncementCreateRequest,
    auth: AuthContext = Depends(require_placement_officer),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    rec = InstitutionAnnouncementRecord(
        announcement_id=str(uuid4()),
        institution_id=auth.institution_id,
        created_by_user_id=auth.user_id,
        title=payload.title.strip(),
        body=payload.body.strip(),
        priority=payload.priority,
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)
    return {
        "announcement_id": rec.announcement_id,
        "title": rec.title,
        "body": rec.body,
        "priority": rec.priority,
        "created_at": rec.created_at.isoformat() if rec.created_at else None,
    }


@router.get(
    "/api/announcements",
    summary="List placement announcements for the authenticated user's institution",
)
def list_announcements(
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    rows = (
        db.query(InstitutionAnnouncementRecord)
        .filter(InstitutionAnnouncementRecord.institution_id == auth.institution_id)
        .order_by(InstitutionAnnouncementRecord.created_at.desc())
        .limit(30)
        .all()
    )
    return {
        "total": len(rows),
        "items": [
            {
                "announcement_id": r.announcement_id,
                "title": r.title,
                "body": r.body,
                "priority": r.priority,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ],
    }
