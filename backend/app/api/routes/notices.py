"""REST API routes for Notice Intelligence, Action Plans, and Application Timeline Memory."""

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.deps import (
    AuthContext,
    get_current_auth,
    require_resource_ownership,
    require_same_institution,
)
from app.database.notice_models import (
    ActionTaskRecord,
    ApplicationStatusEventRecord,
    NoticeDocumentRecord,
    NoticeEligibilityEvaluationRecord,
    NoticeVersionRecord,
    PlacementNoticeRecord,
)
from app.database.placement_models import (
    ApplicationRecord,
    ApplicationStatus,
    StudentProfileRecord,
)
from app.database.session import get_db
from app.services.action_plan import generate_action_plan_for_notice
from app.services.notice_eligibility import (
    evaluate_notice_against_profile,
    get_visible_notices_query,
    persist_notice_evaluation,
    recalculate_notice_for_institution_students,
)
from app.services.notice_extractor import (
    VALID_OPPORTUNITY_TYPES,
    NoticeProcessingError,
    detect_cross_notice_conflicts,
    extract_pdf_document,
    extract_text_document,
    parse_notice_pages,
    save_uploaded_bytes,
    summarize_field_gaps,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Notice Intelligence, Tasks & Applications"])

VALID_TASK_STATUSES = frozenset({"Pending", "In Progress", "Completed"})
VALID_TASK_PRIORITIES = frozenset({"high", "medium", "low"})


# ---------------------------------------------------------------------------
# Request Schemas
# ---------------------------------------------------------------------------


class NoticeTextUploadRequest(BaseModel):
    text: str = Field(..., min_length=10, max_length=200000)
    source_type: str = Field(default="pasted_text", max_length=40)
    title: Optional[str] = Field(default=None, max_length=255)
    scope_key: str = Field(default="default", max_length=64)


class NoticeReviewRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=255)
    company_name: Optional[str] = Field(default=None, max_length=255)
    role_title: Optional[str] = Field(default=None, max_length=255)
    opportunity_type: Optional[str] = Field(default=None, max_length=32)
    deadline_iso: Optional[str] = Field(default=None, max_length=64)
    structured_data: Optional[Dict[str, Any]] = None
    conflicts: Optional[List[Dict[str, Any]]] = None
    change_summary: str = Field(default="Human review update", max_length=255)
    approve: bool = Field(default=False)


class NoticeEvaluateRequest(BaseModel):
    override_branch: Optional[str] = Field(default=None, max_length=120)
    profile_key: str = Field(default="default", max_length=64)


class TaskCreateRequest(BaseModel):
    company_name: str = Field(..., min_length=1, max_length=255)
    role_title: Optional[str] = Field(default=None, max_length=255)
    notice_id: Optional[str] = Field(default=None, max_length=36)
    title: str = Field(..., min_length=2, max_length=255)
    description: Optional[str] = Field(default=None, max_length=2000)
    due_date: Optional[str] = Field(default=None, max_length=64)
    priority: str = Field(default="medium")
    scope_key: str = Field(default="default", max_length=64)


class TaskUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, min_length=2, max_length=255)
    description: Optional[str] = Field(default=None, max_length=2000)
    due_date: Optional[str] = Field(default=None, max_length=64)
    priority: Optional[str] = None
    status: Optional[str] = None


class ApplicationCreateRequest(BaseModel):
    company: str = Field(..., min_length=1, max_length=255)
    role: str = Field(..., min_length=2, max_length=255)
    status: ApplicationStatus = Field(default=ApplicationStatus.INTERESTED)
    notice_id: Optional[str] = Field(default=None, max_length=36)
    application_url: Optional[str] = Field(default=None, max_length=1000)
    deadline: Optional[str] = Field(default=None, max_length=50)
    interview_rounds: Optional[List[str]] = None
    round_dates: Optional[Dict[str, str]] = None
    notes: Optional[str] = Field(default=None, max_length=2000)


class ApplicationEventRequest(BaseModel):
    status: ApplicationStatus
    round_name: Optional[str] = Field(default=None, max_length=120)
    round_date: Optional[str] = Field(default=None, max_length=64)
    notes: Optional[str] = Field(default=None, max_length=2000)


# ---------------------------------------------------------------------------
# Serializers (never expose internal storage_key or local filesystem paths)
# ---------------------------------------------------------------------------


def _serialize_evaluation(ev: Optional[NoticeEligibilityEvaluationRecord]) -> Optional[Dict[str, Any]]:
    if ev is None:
        return None
    return {
        "evaluation_id": ev.evaluation_id,
        "notice_version": ev.notice_version,
        "profile_key": ev.profile_key,
        "profile_updated_at": ev.profile_updated_at,
        "profile_snapshot": ev.profile_snapshot,
        "verdict": ev.verdict,
        "checked_criteria": ev.checked_criteria or [],
        "missing_criteria": ev.missing_criteria or [],
        "conflicts": ev.conflicts or [],
        "explanation": ev.explanation,
        "created_at": ev.created_at.isoformat() if ev.created_at else None,
    }


def _assert_notice_readable(notice: PlacementNoticeRecord, auth: AuthContext) -> None:
    require_same_institution(auth, notice.institution_id, resource_label="placement_notice")
    if auth.is_officer:
        if notice.visibility in ("officer_draft", "institution_published") or notice.created_by_user_id == auth.user_id:
            return
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You do not have access to this private notice.")
    # Student visibility check
    if notice.visibility == "institution_published" and notice.status == "approved":
        return
    if notice.visibility == "private_student" and notice.created_by_user_id == auth.user_id:
        return
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You do not have access to this notice.")


def _assert_notice_editable(notice: PlacementNoticeRecord, auth: AuthContext) -> None:
    require_same_institution(auth, notice.institution_id, resource_label="placement_notice")
    if notice.visibility in ("officer_draft", "institution_published"):
        if not auth.is_officer:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only Placement Officers can edit, approve, or publish institution notices.",
            )
        return
    if notice.visibility == "private_student" and notice.created_by_user_id == auth.user_id:
        return
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You do not have permission to edit this notice.")


def _serialize_notice(
    notice: PlacementNoticeRecord,
    *,
    auth: Optional[AuthContext] = None,
    student_profile: Optional[StudentProfileRecord] = None,
    include_detail: bool = False,
) -> Dict[str, Any]:
    doc = notice.document
    latest_eval_dict: Optional[Dict[str, Any]] = None
    if auth is not None:
        user_evals = [e for e in (notice.evaluations or []) if e.user_id == auth.user_id]
        if user_evals:
            latest_eval_dict = _serialize_evaluation(user_evals[0])
        elif auth.is_student and student_profile is not None:
            latest_eval_dict = evaluate_notice_against_profile(notice, student_profile)
    else:
        latest_eval = notice.evaluations[0] if notice.evaluations else None
        latest_eval_dict = _serialize_evaluation(latest_eval)

    out: Dict[str, Any] = {
        "notice_id": notice.notice_id,
        "scope_key": notice.scope_key,
        "visibility": notice.visibility,
        "title": notice.title,
        "company_name": notice.company_name,
        "role_title": notice.role_title,
        "opportunity_type": getattr(notice, "opportunity_type", "UNKNOWN") or "UNKNOWN",
        "status": notice.status,
        "extraction_status": notice.extraction_status,
        "current_version": notice.current_version,
        "deadline_iso": notice.deadline_iso,
        "conflicts_count": len(notice.conflicts or []),
        "missing_fields_count": len(notice.missing_fields or []),
        "ambiguous_fields_count": len(notice.ambiguous_fields or []),
        "latest_evaluation": latest_eval_dict,
        "document": {
            "document_id": doc.document_id,
            "source_type": doc.source_type,
            "original_filename": doc.original_filename,
            "mime_type": doc.mime_type,
            "file_size_bytes": doc.file_size_bytes,
            "page_count": doc.page_count,
            "is_scanned": doc.is_scanned,
            "ocr_used": doc.ocr_used,
            "sha256_hash": doc.sha256_hash,
            "created_at": doc.created_at.isoformat() if doc.created_at else None,
        }
        if doc
        else None,
        "approved_at": notice.approved_at.isoformat() if notice.approved_at else None,
        "created_at": notice.created_at.isoformat() if notice.created_at else None,
        "updated_at": notice.updated_at.isoformat() if notice.updated_at else None,
    }
    if include_detail:
        out["structured_data"] = notice.structured_data or {}
        out["conflicts"] = notice.conflicts or []
        out["missing_fields"] = notice.missing_fields or []
        out["ambiguous_fields"] = notice.ambiguous_fields or []
        out["versions"] = [
            {
                "version_number": v.version_number,
                "change_summary": v.change_summary,
                "approved": v.approved,
                "created_at": v.created_at.isoformat() if v.created_at else None,
            }
            for v in (notice.versions or [])
        ]
    return out


def _serialize_task(task: ActionTaskRecord) -> Dict[str, Any]:
    today_iso = datetime.now(timezone.utc).date().isoformat()
    is_overdue = bool(
        task.due_date
        and task.status != "Completed"
        and task.due_date[:10] < today_iso
    )
    return {
        "task_id": task.task_id,
        "scope_key": task.scope_key,
        "notice_id": task.notice.notice_id if task.notice else None,
        "company_name": task.company_name,
        "role_title": task.role_title,
        "title": task.title,
        "description": task.description,
        "due_date": task.due_date,
        "priority": task.priority,
        "status": task.status,
        "is_overdue": is_overdue,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "completed_at": task.completed_at.isoformat() if task.completed_at else None,
    }


def _serialize_application(app_rec: ApplicationRecord, events: List[ApplicationStatusEventRecord]) -> Dict[str, Any]:
    return {
        "id": app_rec.id,
        "company": app_rec.company,
        "role": app_rec.role,
        "status": app_rec.status,
        "notice_id": app_rec.notice_id,
        "opportunity_id": app_rec.opportunity_id,
        "application_url": app_rec.application_url,
        "application_date": app_rec.application_date.isoformat() if app_rec.application_date else None,
        "deadline": app_rec.deadline,
        "interview_rounds": app_rec.interview_rounds or [],
        "round_dates": app_rec.round_dates or {},
        "notes": app_rec.notes,
        "created_at": app_rec.created_at.isoformat() if app_rec.created_at else None,
        "updated_at": app_rec.updated_at.isoformat() if app_rec.updated_at else None,
        "events": [
            {
                "id": e.id,
                "status": e.status,
                "round_name": e.round_name,
                "round_date": e.round_date,
                "notes": e.notes,
                "source": e.source,
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in events
        ],
    }


def _create_notice_from_extracted(
    db: Session,
    *,
    auth: AuthContext,
    extracted_doc: Dict[str, Any],
    original_filename: Optional[str],
    mime_type: Optional[str],
    storage_key: Optional[str],
    title_override: Optional[str] = None,
) -> Dict[str, Any]:
    visibility = "officer_draft" if auth.is_officer else "private_student"
    derived_scope_key = auth.institution_scope_key if auth.is_officer else auth.profile_key

    # Duplicate upload detection strictly within the caller's own upload scope
    dup_q = db.query(NoticeDocumentRecord).filter(
        NoticeDocumentRecord.institution_id == auth.institution_id,
        NoticeDocumentRecord.sha256_hash == extracted_doc["sha256_hash"],
    )
    if not auth.is_officer:
        dup_q = dup_q.filter(NoticeDocumentRecord.uploaded_by_user_id == auth.user_id)
    dup_doc = dup_q.first()
    if dup_doc is not None and dup_doc.notices:
        profile = (
            db.query(StudentProfileRecord).filter(StudentProfileRecord.user_id == auth.user_id).first()
            if auth.is_student
            else None
        )
        return {
            "duplicate": True,
            "message": "This exact notice document was already uploaded.",
            "warnings": extracted_doc.get("warnings") or [],
            "notice": _serialize_notice(dup_doc.notices[0], auth=auth, student_profile=profile, include_detail=True),
        }

    parsed = parse_notice_pages(extracted_doc["pages"], filename=original_filename)

    existing_notices = get_visible_notices_query(
        db,
        user_id=auth.user_id,
        institution_id=auth.institution_id,
        is_officer=auth.is_officer,
    ).all()
    cross_conflicts = detect_cross_notice_conflicts(
        new_company=parsed["company_name"],
        new_structured=parsed["structured_data"],
        existing_notices=existing_notices,
    )
    all_conflicts = list(parsed["conflicts"]) + cross_conflicts
    missing_fields, ambiguous_fields = summarize_field_gaps(parsed["structured_data"])
    extraction_status = "conflict_detected" if all_conflicts else parsed["extraction_status"]

    try:
        doc_rec = NoticeDocumentRecord(
            document_id=str(uuid4()),
            scope_key=derived_scope_key,
            institution_id=auth.institution_id,
            uploaded_by_user_id=auth.user_id,
            source_type=extracted_doc["source_type"],
            original_filename=original_filename[:255] if original_filename else None,
            mime_type=mime_type[:120] if mime_type else None,
            file_size_bytes=extracted_doc["file_size_bytes"],
            sha256_hash=extracted_doc["sha256_hash"],
            storage_key=storage_key,
            page_count=extracted_doc["page_count"],
            is_scanned=extracted_doc["is_scanned"],
            ocr_used=extracted_doc["ocr_used"],
            extracted_pages=extracted_doc["pages"],
            raw_text=extracted_doc["raw_text"],
        )
        db.add(doc_rec)
        db.flush()

        notice_rec = PlacementNoticeRecord(
            notice_id=str(uuid4()),
            scope_key=derived_scope_key,
            institution_id=auth.institution_id,
            created_by_user_id=auth.user_id,
            visibility=visibility,
            document_pk=doc_rec.id,
            title=(title_override or parsed["title"])[:255],
            company_name=parsed["company_name"],
            role_title=parsed["role_title"],
            opportunity_type=parsed.get("opportunity_type", "UNKNOWN"),
            status="draft_review",
            extraction_status=extraction_status,
            current_version=1,
            structured_data=parsed["structured_data"],
            conflicts=all_conflicts,
            missing_fields=missing_fields,
            ambiguous_fields=ambiguous_fields,
            deadline_iso=parsed["deadline_iso"],
        )
        db.add(notice_rec)
        db.flush()

        db.add(
            NoticeVersionRecord(
                notice_pk=notice_rec.id,
                version_number=1,
                structured_data=parsed["structured_data"],
                conflicts=all_conflicts,
                change_summary="Initial automated extraction (pending human review)",
                approved=False,
            )
        )

        profile = (
            db.query(StudentProfileRecord)
            .filter(StudentProfileRecord.user_id == auth.user_id)
            .first()
            if auth.is_student
            else None
        )
        if auth.is_student:
            persist_notice_evaluation(
                db,
                notice=notice_rec,
                profile=profile,
                user_id=auth.user_id,
                institution_id=auth.institution_id,
            )
        db.commit()
        db.refresh(notice_rec)
    except SQLAlchemyError:
        db.rollback()
        logger.exception("Database error while persisting uploaded placement notice.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not persist uploaded notice to PostgreSQL.",
        ) from None

    return {
        "duplicate": False,
        "warnings": extracted_doc.get("warnings") or [],
        "notice": _serialize_notice(notice_rec, auth=auth, student_profile=profile, include_detail=True),
    }


# ---------------------------------------------------------------------------
# Notice Upload, Review, Approval & Eligibility Routes
# ---------------------------------------------------------------------------


@router.post("/api/notices/upload", status_code=status.HTTP_200_OK)
async def upload_notice_file(
    file: UploadFile = File(...),
    scope_key: str = Form(default="default"),
    title: Optional[str] = Form(default=None),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Upload a PDF or plain-text placement notice (officer draft for officers; private notice for students)."""
    del scope_key  # Server derives scope strictly from authenticated identity
    raw_bytes = await file.read()
    try:
        extracted = extract_pdf_document(
            raw_bytes,
            filename=file.filename,
            mime_type=file.content_type,
        )
    except NoticeProcessingError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error_code": exc.code, "message": exc.message},
        ) from None

    ext = Path(file.filename or "notice.pdf").suffix.lower() or ".pdf"
    storage_key = save_uploaded_bytes(raw_bytes, ext)
    return _create_notice_from_extracted(
        db,
        auth=auth,
        extracted_doc=extracted,
        original_filename=file.filename,
        mime_type=file.content_type,
        storage_key=storage_key,
        title_override=title,
    )


@router.post("/api/notices/text", status_code=status.HTTP_200_OK)
def upload_notice_text(
    payload: NoticeTextUploadRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Ingest pasted notice, email, WhatsApp announcement, or job description text."""
    try:
        extracted = extract_text_document(
            payload.text,
            source_type=payload.source_type,
            filename=payload.title,
        )
    except NoticeProcessingError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error_code": exc.code, "message": exc.message},
        ) from None

    return _create_notice_from_extracted(
        db,
        auth=auth,
        extracted_doc=extracted,
        original_filename=payload.title or f"{payload.source_type}.txt",
        mime_type="text/plain",
        storage_key=None,
        title_override=payload.title,
    )


@router.get("/api/notices")
def list_notices(
    scope_key: Optional[str] = Query(default=None, max_length=64),
    status_filter: Optional[str] = Query(default=None, alias="status", max_length=32),
    company: Optional[str] = Query(default=None, max_length=120),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    del scope_key  # Never allow client to escape tenant visibility via query parameter
    query = get_visible_notices_query(
        db,
        user_id=auth.user_id,
        institution_id=auth.institution_id,
        is_officer=auth.is_officer,
    )
    if status_filter:
        query = query.filter(PlacementNoticeRecord.status == status_filter)
    if company and company.strip():
        query = query.filter(PlacementNoticeRecord.company_name.ilike(f"%{company.strip()}%"))
    rows = query.order_by(PlacementNoticeRecord.updated_at.desc()).all()
    profile = (
        db.query(StudentProfileRecord).filter(StudentProfileRecord.user_id == auth.user_id).first()
        if auth.is_student
        else None
    )
    return {
        "total": len(rows),
        "items": [_serialize_notice(n, auth=auth, student_profile=profile, include_detail=False) for n in rows],
    }


@router.get("/api/notices/{notice_id}")
def get_notice_detail(
    notice_id: str,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    notice = (
        db.query(PlacementNoticeRecord)
        .filter(PlacementNoticeRecord.notice_id == notice_id)
        .first()
    )
    if notice is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notice not found.")
    _assert_notice_readable(notice, auth)
    profile = (
        db.query(StudentProfileRecord).filter(StudentProfileRecord.user_id == auth.user_id).first()
        if auth.is_student
        else None
    )
    return _serialize_notice(notice, auth=auth, student_profile=profile, include_detail=True)


@router.put("/api/notices/{notice_id}/review")
def review_and_approve_notice(
    notice_id: str,
    payload: NoticeReviewRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Save human corrections, resolve conflicts, bump version, and approve/publish within RBAC rules."""
    notice = (
        db.query(PlacementNoticeRecord)
        .filter(PlacementNoticeRecord.notice_id == notice_id)
        .first()
    )
    if notice is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notice not found.")
    _assert_notice_editable(notice, auth)

    updated_structured = (
        payload.structured_data
        if payload.structured_data is not None
        else dict(notice.structured_data or {})
    )
    updated_conflicts = (
        payload.conflicts if payload.conflicts is not None else list(notice.conflicts or [])
    )

    if payload.approve:
        # Mark reviewed non-missing, non-conflicting fields Confirmed on human approval
        for section in updated_structured.values():
            if not isinstance(section, dict):
                continue
            for item in section.values():
                if isinstance(item, dict) and item.get("value") is not None and item.get("status") not in ("Missing", "Conflicting"):
                    item["status"] = "Confirmed"

    missing_fields, ambiguous_fields = summarize_field_gaps(updated_structured)
    next_version = notice.current_version + 1
    now = datetime.now(timezone.utc)

    try:
        if payload.title:
            notice.title = payload.title.strip()[:255]
        if payload.company_name is not None:
            notice.company_name = payload.company_name.strip()[:255] or None
        if payload.role_title is not None:
            notice.role_title = payload.role_title.strip()[:255] or None
        if payload.opportunity_type is not None:
            norm_type = payload.opportunity_type.strip().upper().replace("-", "_")
            if norm_type not in VALID_OPPORTUNITY_TYPES:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="opportunity_type must be ON_CAMPUS, POOL_CAMPUS, OFF_CAMPUS, or UNKNOWN.",
                )
            notice.opportunity_type = norm_type
            opp_sec = updated_structured.setdefault("opportunity", {})
            if isinstance(opp_sec, dict):
                existing_ot = opp_sec.get("opportunity_type")
                if isinstance(existing_ot, dict):
                    existing_ot["value"] = norm_type
                    existing_ot["status"] = "Confirmed" if payload.approve else "Unverified"
                else:
                    opp_sec["opportunity_type"] = {
                        "value": norm_type,
                        "source_text": "Reviewed and confirmed by Placement Officer.",
                        "page": None,
                        "paragraph": None,
                        "confidence": 1.0,
                        "status": "Confirmed" if payload.approve else "Unverified",
                    }
        else:
            # Keep column synced if caller edited structured_data.opportunity.opportunity_type
            sd_ot = ((updated_structured.get("opportunity") or {}).get("opportunity_type") or {})
            if isinstance(sd_ot, dict) and sd_ot.get("value"):
                cand_ot = str(sd_ot["value"]).strip().upper().replace("-", "_")
                if cand_ot in VALID_OPPORTUNITY_TYPES:
                    notice.opportunity_type = cand_ot
        if payload.deadline_iso is not None:
            notice.deadline_iso = payload.deadline_iso.strip()[:64] or None
        notice.structured_data = updated_structured
        notice.conflicts = updated_conflicts
        notice.missing_fields = missing_fields
        notice.ambiguous_fields = ambiguous_fields
        notice.current_version = next_version
        notice.updated_at = now

        if payload.approve:
            notice.status = "approved"
            notice.extraction_status = "conflict_detected" if updated_conflicts else "approved"
            notice.approved_at = now
            notice.approved_by_user_id = auth.user_id
            # Officers publish institution-wide; students can only approve their own private notice
            if auth.is_officer and notice.visibility in ("officer_draft", "institution_published"):
                notice.visibility = "institution_published"
        else:
            notice.extraction_status = "conflict_detected" if updated_conflicts else "needs_review"

        db.add(
            NoticeVersionRecord(
                notice_pk=notice.id,
                version_number=next_version,
                structured_data=updated_structured,
                conflicts=updated_conflicts,
                change_summary=payload.change_summary,
                approved=payload.approve,
            )
        )

        profile = (
            db.query(StudentProfileRecord)
            .filter(StudentProfileRecord.user_id == auth.user_id)
            .first()
            if auth.is_student
            else None
        )
        generated_tasks: List[ActionTaskRecord] = []
        if auth.is_student:
            evaluation = persist_notice_evaluation(
                db,
                notice=notice,
                profile=profile,
                user_id=auth.user_id,
                institution_id=auth.institution_id,
            )
            if payload.approve:
                generated_tasks = generate_action_plan_for_notice(
                    db,
                    notice=notice,
                    evaluation=evaluation,
                    scope_key=auth.profile_key,
                    user_id=auth.user_id,
                    institution_id=auth.institution_id,
                )
        elif auth.is_officer and notice.visibility == "institution_published" and notice.status == "approved":
            # Recalculate eligibility for all students in this institution whenever an officer publishes/updates criteria
            recalculate_notice_for_institution_students(db, notice)
        db.commit()
        db.refresh(notice)
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not save notice review updates.",
        ) from None

    return {
        "notice": _serialize_notice(notice, auth=auth, student_profile=profile, include_detail=True),
        "tasks_generated": len(generated_tasks),
    }


@router.post("/api/notices/{notice_id}/evaluate")
def evaluate_notice_endpoint(
    notice_id: str,
    payload: NoticeEvaluateRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Evaluate a visible notice strictly against the authenticated student's own profile."""
    notice = (
        db.query(PlacementNoticeRecord)
        .filter(PlacementNoticeRecord.notice_id == notice_id)
        .first()
    )
    if notice is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notice not found.")
    _assert_notice_readable(notice, auth)

    # Always resolve the authenticated user's profile; ignore client-supplied profile_key
    profile = (
        db.query(StudentProfileRecord)
        .filter(StudentProfileRecord.user_id == auth.user_id)
        .first()
    )

    if payload.override_branch:
        # Ad-hoc arbitrary branch query: evaluate without mutating profile or overwriting stored personal eval
        res = evaluate_notice_against_profile(
            notice,
            profile,
            override_branch=payload.override_branch,
        )
        return res

    ev = persist_notice_evaluation(
        db,
        notice=notice,
        profile=profile,
        user_id=auth.user_id,
        institution_id=auth.institution_id,
    )
    db.commit()
    db.refresh(ev)
    return _serialize_evaluation(ev) or {}


@router.post("/api/notices/{notice_id}/action-plan/generate")
def generate_notice_tasks_endpoint(
    notice_id: str,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    notice = (
        db.query(PlacementNoticeRecord)
        .filter(PlacementNoticeRecord.notice_id == notice_id)
        .first()
    )
    if notice is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notice not found.")
    _assert_notice_readable(notice, auth)

    user_evals = [e for e in (notice.evaluations or []) if e.user_id == auth.user_id]
    latest_eval = user_evals[0] if user_evals else None
    created = generate_action_plan_for_notice(
        db,
        notice=notice,
        evaluation=latest_eval,
        scope_key=auth.profile_key,
        user_id=auth.user_id,
        institution_id=auth.institution_id,
    )
    db.commit()
    return {
        "created_count": len(created),
        "tasks": [_serialize_task(t) for t in created],
    }


# ---------------------------------------------------------------------------
# Action Plan Task Endpoints (Strictly User-Owned)
# ---------------------------------------------------------------------------


@router.get("/api/tasks")
def list_tasks(
    scope_key: Optional[str] = Query(default=None, max_length=64),
    company: Optional[str] = Query(default=None, max_length=120),
    status_filter: Optional[str] = Query(default=None, alias="status", max_length=32),
    overdue_only: bool = Query(default=False),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    del scope_key
    query = db.query(ActionTaskRecord).filter(
        ActionTaskRecord.user_id == auth.user_id,
        ActionTaskRecord.institution_id == auth.institution_id,
    )
    if company and company.strip():
        query = query.filter(ActionTaskRecord.company_name.ilike(f"%{company.strip()}%"))
    if status_filter and status_filter in VALID_TASK_STATUSES:
        query = query.filter(ActionTaskRecord.status == status_filter)

    rows = query.order_by(
        ActionTaskRecord.due_date.asc().nulls_last(),
        ActionTaskRecord.created_at.desc(),
    ).all()
    items = [_serialize_task(r) for r in rows]
    if overdue_only:
        items = [i for i in items if i["is_overdue"]]
    return {"total": len(items), "items": items}


@router.post("/api/tasks", status_code=status.HTTP_201_CREATED)
def create_task(
    payload: TaskCreateRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    if payload.priority not in VALID_TASK_PRIORITIES:
        raise HTTPException(status_code=422, detail="Priority must be high, medium, or low.")
    notice_pk = None
    if payload.notice_id:
        n = db.query(PlacementNoticeRecord).filter(PlacementNoticeRecord.notice_id == payload.notice_id).first()
        if n is not None:
            _assert_notice_readable(n, auth)
            notice_pk = n.id
    task = ActionTaskRecord(
        task_id=str(uuid4()),
        scope_key=auth.profile_key,
        user_id=auth.user_id,
        institution_id=auth.institution_id,
        notice_pk=notice_pk,
        company_name=payload.company_name.strip(),
        role_title=payload.role_title.strip() if payload.role_title else None,
        title=payload.title.strip(),
        description=payload.description.strip() if payload.description else None,
        due_date=payload.due_date.strip() if payload.due_date else None,
        priority=payload.priority,
        status="Pending",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return _serialize_task(task)


@router.patch("/api/tasks/{task_id}")
def update_task(
    task_id: str,
    payload: TaskUpdateRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    task = db.query(ActionTaskRecord).filter(ActionTaskRecord.task_id == task_id).first()
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")
    require_resource_ownership(
        auth,
        owner_user_id=task.user_id,
        owner_institution_id=task.institution_id,
        resource_label="action_task",
    )
    if payload.title is not None:
        task.title = payload.title.strip()
    if payload.description is not None:
        task.description = payload.description.strip() or None
    if payload.due_date is not None:
        task.due_date = payload.due_date.strip() or None
    if payload.priority is not None:
        if payload.priority not in VALID_TASK_PRIORITIES:
            raise HTTPException(status_code=422, detail="Invalid priority.")
        task.priority = payload.priority
    if payload.status is not None:
        if payload.status not in VALID_TASK_STATUSES:
            raise HTTPException(status_code=422, detail="Invalid task status.")
        task.status = payload.status
        task.completed_at = datetime.now(timezone.utc) if payload.status == "Completed" else None
    db.commit()
    db.refresh(task)
    return _serialize_task(task)


@router.delete("/api/tasks/{task_id}")
def delete_task(
    task_id: str,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    task = db.query(ActionTaskRecord).filter(ActionTaskRecord.task_id == task_id).first()
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")
    require_resource_ownership(
        auth,
        owner_user_id=task.user_id,
        owner_institution_id=task.institution_id,
        resource_label="action_task",
    )
    db.delete(task)
    db.commit()
    return {"deleted": True, "task_id": task_id}


# ---------------------------------------------------------------------------
# Application Memory & Append-Only Status Timeline Endpoints (Strictly User-Owned)
# ---------------------------------------------------------------------------


@router.get("/api/applications")
def list_applications_with_timeline(
    company: Optional[str] = Query(default=None, max_length=120),
    status_filter: Optional[str] = Query(default=None, alias="status", max_length=60),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    query = db.query(ApplicationRecord).filter(
        ApplicationRecord.user_id == auth.user_id,
        ApplicationRecord.institution_id == auth.institution_id,
    )
    if company and company.strip():
        query = query.filter(ApplicationRecord.company.ilike(f"%{company.strip()}%"))
    if status_filter:
        query = query.filter(ApplicationRecord.status == status_filter)
    rows = query.order_by(ApplicationRecord.updated_at.desc()).all()
    items = []
    for r in rows:
        events = (
            db.query(ApplicationStatusEventRecord)
            .filter(ApplicationStatusEventRecord.application_pk == r.id)
            .order_by(ApplicationStatusEventRecord.created_at.asc(), ApplicationStatusEventRecord.id.asc())
            .all()
        )
        items.append(_serialize_application(r, events))
    return {"total": len(items), "items": items}


@router.post("/api/applications")
def create_or_update_application_memory(
    payload: ApplicationCreateRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Create or update an application owned by the authenticated user without creating duplicates."""
    company = payload.company.strip()
    role = payload.role.strip()
    notice_pk: Optional[int] = None
    if payload.notice_id:
        n = db.query(PlacementNoticeRecord).filter(PlacementNoticeRecord.notice_id == payload.notice_id).first()
        if n is not None:
            _assert_notice_readable(n, auth)
            notice_pk = n.id

    existing = (
        db.query(ApplicationRecord)
        .filter(
            ApplicationRecord.user_id == auth.user_id,
            ApplicationRecord.institution_id == auth.institution_id,
            func.lower(ApplicationRecord.company) == company.lower(),
            func.lower(ApplicationRecord.role) == role.lower(),
        )
        .first()
    )
    now = datetime.now(timezone.utc)
    if existing is not None:
        existing.status = payload.status.value
        if notice_pk is not None:
            existing.notice_id = notice_pk
        if payload.application_url is not None:
            existing.application_url = payload.application_url.strip() or None
        if payload.deadline is not None:
            existing.deadline = payload.deadline.strip() or None
        if payload.interview_rounds is not None:
            existing.interview_rounds = payload.interview_rounds
        if payload.round_dates is not None:
            existing.round_dates = payload.round_dates
        if payload.notes is not None:
            existing.notes = payload.notes.strip() or None
        if payload.status == ApplicationStatus.APPLIED and existing.application_date is None:
            existing.application_date = now
        existing.updated_at = now
        app_rec = existing
        created = False
    else:
        app_rec = ApplicationRecord(
            user_id=auth.user_id,
            institution_id=auth.institution_id,
            company=company,
            role=role,
            status=payload.status.value,
            notice_id=notice_pk,
            application_url=payload.application_url.strip() if payload.application_url else None,
            application_date=now if payload.status == ApplicationStatus.APPLIED else None,
            deadline=payload.deadline.strip() if payload.deadline else None,
            interview_rounds=payload.interview_rounds,
            round_dates=payload.round_dates,
            notes=payload.notes.strip() if payload.notes else None,
        )
        db.add(app_rec)
        db.flush()
        created = True

    db.add(
        ApplicationStatusEventRecord(
            application_pk=app_rec.id,
            actor_user_id=auth.user_id,
            status=payload.status.value,
            notes=payload.notes.strip() if payload.notes else ("Application created" if created else "Status updated"),
            source="user",
            created_at=now,
        )
    )
    db.commit()
    db.refresh(app_rec)
    events = (
        db.query(ApplicationStatusEventRecord)
        .filter(ApplicationStatusEventRecord.application_pk == app_rec.id)
        .order_by(ApplicationStatusEventRecord.created_at.asc(), ApplicationStatusEventRecord.id.asc())
        .all()
    )
    return {"created": created, "application": _serialize_application(app_rec, events)}


@router.post("/api/applications/{application_id}/events")
def append_application_status_event(
    application_id: int,
    payload: ApplicationEventRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Append a new timestamped stage/round event to an application owned by the authenticated user."""
    app_rec = db.query(ApplicationRecord).filter(ApplicationRecord.id == application_id).first()
    if app_rec is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Application not found.")
    require_resource_ownership(
        auth,
        owner_user_id=app_rec.user_id,
        owner_institution_id=app_rec.institution_id,
        resource_label="application",
    )

    now = datetime.now(timezone.utc)
    app_rec.status = payload.status.value
    if payload.status == ApplicationStatus.APPLIED and app_rec.application_date is None:
        app_rec.application_date = now
    if payload.round_name:
        rounds = list(app_rec.interview_rounds or [])
        if payload.round_name not in rounds:
            rounds.append(payload.round_name)
        app_rec.interview_rounds = rounds
        if payload.round_date:
            rd = dict(app_rec.round_dates or {})
            rd[payload.round_name] = payload.round_date
            app_rec.round_dates = rd
    if payload.notes:
        app_rec.notes = payload.notes.strip()
    app_rec.updated_at = now

    db.add(
        ApplicationStatusEventRecord(
            application_pk=app_rec.id,
            actor_user_id=auth.user_id,
            status=payload.status.value,
            round_name=payload.round_name.strip() if payload.round_name else None,
            round_date=payload.round_date.strip() if payload.round_date else None,
            notes=payload.notes.strip() if payload.notes else None,
            source="user",
            created_at=now,
        )
    )
    db.commit()
    db.refresh(app_rec)
    events = (
        db.query(ApplicationStatusEventRecord)
        .filter(ApplicationStatusEventRecord.application_pk == app_rec.id)
        .order_by(ApplicationStatusEventRecord.created_at.asc(), ApplicationStatusEventRecord.id.asc())
        .all()
    )
    return _serialize_application(app_rec, events)


@router.get("/api/applications/{application_id}/timeline")
def get_application_timeline(
    application_id: int,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    app_rec = db.query(ApplicationRecord).filter(ApplicationRecord.id == application_id).first()
    if app_rec is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Application not found.")
    require_resource_ownership(
        auth,
        owner_user_id=app_rec.user_id,
        owner_institution_id=app_rec.institution_id,
        resource_label="application",
    )
    events = (
        db.query(ApplicationStatusEventRecord)
        .filter(ApplicationStatusEventRecord.application_pk == app_rec.id)
        .order_by(ApplicationStatusEventRecord.created_at.asc(), ApplicationStatusEventRecord.id.asc())
        .all()
    )
    return _serialize_application(app_rec, events)
