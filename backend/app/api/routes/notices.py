"""REST API routes for Notice Intelligence, Action Plans, and Application Timeline Memory."""

import copy
import logging
import os
import re
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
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
from app.services import notice_extractor as _notice_extractor
from app.services.notice_extractor import (
    VALID_OPPORTUNITY_TYPES,
    NoticeProcessingError,
    detect_cross_notice_conflicts,
    extract_pdf_document,
    extract_text_document,
    parse_notice_pages,
    summarize_field_gaps,
)
from app.tools.database_tools import (
    acquire_application_lock,
    normalize_application_text,
    validate_application_status_transition,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Notice Intelligence, Tasks & Applications"])

VALID_TASK_STATUSES = frozenset({"Pending", "In Progress", "Completed"})
VALID_TASK_PRIORITIES = frozenset({"high", "medium", "low"})
UPLOAD_READ_CHUNK_BYTES = 256 * 1024  # 256 KB bounded read chunk

_upload_locks_guard = threading.Lock()
_upload_locks: Dict[Tuple[Any, ...], Tuple[threading.Lock, int]] = {}


@contextmanager
def _acquire_upload_dedup_lock(lock_key: Tuple[Any, ...]) -> Iterator[None]:
    """Serialize concurrent in-process uploads sharing the same tenant/scope/SHA-256 key."""
    with _upload_locks_guard:
        entry = _upload_locks.get(lock_key)
        if entry is None:
            lock = threading.Lock()
            _upload_locks[lock_key] = (lock, 1)
        else:
            lock, refcount = entry
            _upload_locks[lock_key] = (lock, refcount + 1)
    lock.acquire()
    try:
        yield
    finally:
        lock.release()
        with _upload_locks_guard:
            entry = _upload_locks.get(lock_key)
            if entry is not None:
                cur_lock, refcount = entry
                if refcount <= 1:
                    _upload_locks.pop(lock_key, None)
                else:
                    _upload_locks[lock_key] = (cur_lock, refcount - 1)


async def _read_upload_bounded(
    file: UploadFile,
    *,
    max_bytes: Optional[int] = None,
    chunk_size: int = UPLOAD_READ_CHUNK_BYTES,
) -> bytes:
    """Read an uploaded file stream in bounded chunks, rejecting oversized or empty payloads early."""
    limit = max_bytes if max_bytes is not None else _notice_extractor.MAX_UPLOAD_BYTES
    buf = bytearray()
    try:
        while True:
            chunk = await file.read(chunk_size)
            if not chunk:
                break
            if len(buf) + len(chunk) > limit:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail={
                        "error_code": "FILE_TOO_LARGE",
                        "message": f"Uploaded file exceeds the maximum allowed size of {limit // (1024 * 1024)} MB.",
                    },
                )
            buf.extend(chunk)
    except HTTPException:
        raise
    except Exception:
        logger.warning("Failed to read uploaded notice file stream.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error_code": "UPLOAD_READ_ERROR",
                "message": "Failed to read the uploaded file stream. Please try uploading again.",
            },
        ) from None
    finally:
        try:
            await file.close()
        except Exception:
            logger.warning("Failed to close uploaded file handle cleanly.")

    if len(buf) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error_code": "EMPTY_FILE",
                "message": "Uploaded PDF file is empty.",
            },
        )
    return bytes(buf)


def _save_uploaded_bytes_atomic(data: bytes, extension: str) -> str:
    """Atomically write raw upload bytes to isolated uploads/notices/ using a temp file + rename."""
    safe_ext = extension.lower() if extension.lower() in _notice_extractor.ALLOWED_EXTENSIONS else ".bin"
    uploads_root = _notice_extractor.UPLOADS_DIR.resolve()
    uploads_root.mkdir(parents=True, exist_ok=True)
    storage_key = f"{uuid4().hex}{safe_ext}"
    target = (uploads_root / storage_key).resolve()
    tmp_path = (uploads_root / f".{storage_key}.tmp").resolve()
    if uploads_root not in target.parents or uploads_root not in tmp_path.parents:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Invalid upload storage path.",
        )
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, target)
    except OSError:
        logger.exception("Failed to write uploaded notice file atomically.")
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                logger.warning("Failed to remove temporary upload file after write error.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not store uploaded notice file.",
        ) from None
    return storage_key


def _cleanup_uploaded_file(db: Session, storage_key: Optional[str]) -> bool:
    """Safely delete an uploaded file created by the current request if unreferenced by DB records."""
    if not storage_key:
        return False
    if "/" in storage_key or "\\" in storage_key or ".." in storage_key:
        logger.warning("Refusing cleanup for invalid storage_key pattern.")
        return False
    uploads_root = _notice_extractor.UPLOADS_DIR.resolve()
    target = (uploads_root / storage_key).resolve()
    if uploads_root not in target.parents:
        logger.warning("Refusing cleanup outside uploads root directory.")
        return False
    try:
        still_referenced = (
            db.query(NoticeDocumentRecord.id)
            .filter(NoticeDocumentRecord.storage_key == storage_key)
            .first()
            is not None
        )
    except SQLAlchemyError:
        logger.warning("Refusing cleanup because DB reference check failed for uploaded file.")
        return False
    if still_referenced:
        logger.warning("Refusing cleanup because storage_key is still referenced by a database record.")
        return False
    if target.exists() and target.is_file():
        try:
            target.unlink()
            return True
        except OSError:
            logger.warning("Failed to remove orphaned uploaded notice file during rollback cleanup.")
            return False
    return False


def _find_duplicate_notice(
    db: Session,
    *,
    auth: AuthContext,
    sha256_hash: str,
) -> Optional[PlacementNoticeRecord]:
    """Find an existing duplicate notice strictly within the caller's institution and visibility scope."""
    q = (
        db.query(PlacementNoticeRecord)
        .join(NoticeDocumentRecord, PlacementNoticeRecord.document_pk == NoticeDocumentRecord.id)
        .filter(
            NoticeDocumentRecord.institution_id == auth.institution_id,
            NoticeDocumentRecord.sha256_hash == sha256_hash,
            PlacementNoticeRecord.institution_id == auth.institution_id,
            PlacementNoticeRecord.status != "archived",
        )
    )
    if auth.is_officer:
        q = q.filter(PlacementNoticeRecord.visibility.in_(["officer_draft", "institution_published"]))
    else:
        q = q.filter(
            NoticeDocumentRecord.uploaded_by_user_id == auth.user_id,
            PlacementNoticeRecord.visibility == "private_student",
            PlacementNoticeRecord.created_by_user_id == auth.user_id,
        )
    return q.first()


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
    storage_key: Optional[str] = None,
    raw_bytes_to_store: Optional[bytes] = None,
    file_extension: Optional[str] = None,
    title_override: Optional[str] = None,
) -> Dict[str, Any]:
    visibility = "officer_draft" if auth.is_officer else "private_student"
    derived_scope_key = auth.institution_scope_key if auth.is_officer else auth.profile_key
    lock_key = (
        auth.institution_id,
        "officer" if auth.is_officer else f"user:{auth.user_id}",
        extracted_doc["sha256_hash"],
    )

    with _acquire_upload_dedup_lock(lock_key):
        # Duplicate upload detection BEFORE any disk write, strictly scoped to institution & visibility
        dup_notice = _find_duplicate_notice(
            db,
            auth=auth,
            sha256_hash=extracted_doc["sha256_hash"],
        )
        if dup_notice is not None:
            profile = (
                db.query(StudentProfileRecord).filter(StudentProfileRecord.user_id == auth.user_id).first()
                if auth.is_student
                else None
            )
            return {
                "duplicate": True,
                "message": "This exact notice document was already uploaded.",
                "warnings": extracted_doc.get("warnings") or [],
                "notice": _serialize_notice(dup_notice, auth=auth, student_profile=profile, include_detail=True),
            }

        parsed = parse_notice_pages(extracted_doc["pages"], filename=original_filename)

        existing_notices = (
            get_visible_notices_query(
                db,
                user_id=auth.user_id,
                institution_id=auth.institution_id,
                is_officer=auth.is_officer,
            )
            .filter(PlacementNoticeRecord.status == "approved")
            .all()
        )
        cross_conflicts = detect_cross_notice_conflicts(
            new_company=parsed["company_name"],
            new_structured=parsed["structured_data"],
            existing_notices=existing_notices,
        )
        all_conflicts = list(parsed["conflicts"]) + cross_conflicts
        missing_fields, ambiguous_fields = summarize_field_gaps(parsed["structured_data"])
        extraction_status = "conflict_detected" if all_conflicts else parsed["extraction_status"]

        created_storage_key: Optional[str] = None
        effective_storage_key = storage_key
        if effective_storage_key is None and raw_bytes_to_store is not None:
            created_storage_key = _save_uploaded_bytes_atomic(raw_bytes_to_store, file_extension or ".pdf")
            effective_storage_key = created_storage_key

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
                storage_key=effective_storage_key,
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
            if created_storage_key:
                _cleanup_uploaded_file(db, created_storage_key)
            logger.exception("Database error while persisting uploaded placement notice.")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Could not persist uploaded notice to PostgreSQL.",
            ) from None
        except Exception:
            db.rollback()
            if created_storage_key:
                _cleanup_uploaded_file(db, created_storage_key)
            raise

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
    raw_bytes = await _read_upload_bounded(file)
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
    return _create_notice_from_extracted(
        db,
        auth=auth,
        extracted_doc=extracted,
        original_filename=file.filename,
        mime_type=file.content_type,
        storage_key=None,
        raw_bytes_to_store=raw_bytes,
        file_extension=ext,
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


def _get_structured_str(sd: Dict[str, Any], section: str, key: str) -> Optional[str]:
    sec = sd.get(section)
    if not isinstance(sec, dict):
        return None
    item = sec.get(key)
    val = item.get("value") if isinstance(item, dict) else item
    if val is None:
        return None
    text = str(val).strip()
    return text or None


def _set_structured_field(
    sd: Dict[str, Any],
    section: str,
    key: str,
    value: Optional[str],
    *,
    approve: bool,
    fallback_source: str = "Updated during manual review.",
) -> None:
    sec = sd.setdefault(section, {})
    if not isinstance(sec, dict):
        sec = {}
        sd[section] = sec
    prev = sec.get(key) if isinstance(sec.get(key), dict) else {}
    if value is None or not str(value).strip():
        sec[key] = {
            **prev,
            "value": None,
            "status": "Missing",
            "confidence": 0.0,
        }
        return
    next_status = "Confirmed" if approve else (
        prev.get("status")
        if prev.get("status") in ("Unverified", "Confirmed", "Ambiguous")
        else "Unverified"
    )
    sec[key] = {
        "value": value,
        "source_text": prev.get("source_text") or fallback_source,
        "page": prev.get("page"),
        "paragraph": prev.get("paragraph"),
        "confidence": max(float(prev.get("confidence") or 0.0), 1.0 if approve else 0.9),
        "status": next_status,
    }


def _sync_review_structured_data(
    notice: PlacementNoticeRecord,
    payload: NoticeReviewRequest,
) -> Tuple[str, Optional[str], Optional[str], str, Optional[str], Dict[str, Any], List[Dict[str, Any]]]:
    """Build synchronized SQL column values, structured JSON, and conflicts without mutating ORM state."""
    fields_set = payload.model_fields_set
    updated_structured: Dict[str, Any] = (
        copy.deepcopy(payload.structured_data)
        if payload.structured_data is not None
        else copy.deepcopy(notice.structured_data or {})
    )

    resolved_title = (
        payload.title.strip()[:255]
        if ("title" in fields_set and payload.title and payload.title.strip())
        else notice.title
    )

    # 1. Opportunity type validation & bidirectional sync
    if "opportunity_type" in fields_set and payload.opportunity_type is not None:
        norm_type = payload.opportunity_type.strip().upper().replace("-", "_")
        if norm_type not in VALID_OPPORTUNITY_TYPES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="opportunity_type must be ON_CAMPUS, POOL_CAMPUS, OFF_CAMPUS, or UNKNOWN.",
            )
        resolved_opp_type = norm_type
        _set_structured_field(
            updated_structured,
            "opportunity",
            "opportunity_type",
            resolved_opp_type,
            approve=payload.approve,
            fallback_source="Reviewed and confirmed by Placement Officer.",
        )
    else:
        sd_ot_val = _get_structured_str(updated_structured, "opportunity", "opportunity_type")
        if sd_ot_val is not None:
            cand_ot = sd_ot_val.upper().replace("-", "_")
            if cand_ot not in VALID_OPPORTUNITY_TYPES:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="opportunity_type must be ON_CAMPUS, POOL_CAMPUS, OFF_CAMPUS, or UNKNOWN.",
                )
            resolved_opp_type = cand_ot
            _set_structured_field(
                updated_structured,
                "opportunity",
                "opportunity_type",
                resolved_opp_type,
                approve=payload.approve,
                fallback_source="Reviewed and confirmed by Placement Officer.",
            )
        else:
            resolved_opp_type = getattr(notice, "opportunity_type", "UNKNOWN") or "UNKNOWN"

    # 2. Company name bidirectional sync
    if "company_name" in fields_set:
        resolved_company = (
            (payload.company_name.strip()[:255] or None)
            if payload.company_name is not None
            else None
        )
        _set_structured_field(
            updated_structured,
            "company",
            "company_name",
            resolved_company,
            approve=payload.approve,
        )
    elif payload.structured_data is not None:
        sd_company = _get_structured_str(updated_structured, "company", "company_name")
        resolved_company = sd_company[:255] if sd_company else None
    else:
        resolved_company = notice.company_name

    # 3. Role title & role_titles bidirectional sync
    opp_sec = updated_structured.setdefault("opportunity", {})
    if not isinstance(opp_sec, dict):
        opp_sec = {}
        updated_structured["opportunity"] = opp_sec

    def _clean_role_list(raw_val: Any) -> List[str]:
        if not isinstance(raw_val, list):
            return []
        out: List[str] = []
        seen = set()
        for item in raw_val:
            txt = str(item or "").strip(" .,;")
            if txt and txt.lower() not in seen:
                out.append(txt[:120])
                seen.add(txt.lower())
        return out

    def _split_role_summary(text: str) -> List[str]:
        if not text:
            return []
        parts = [p.strip(" .,;") for p in re.split(r"[,;\n•]+", text) if p.strip(" .,;")]
        out: List[str] = []
        seen = set()
        for p in parts:
            if p.lower() not in seen:
                out.append(p[:120])
                seen.add(p.lower())
        return out

    raw_sd_roles = opp_sec.get("role_titles")
    sd_roles_val = raw_sd_roles.get("value") if isinstance(raw_sd_roles, dict) else raw_sd_roles
    sd_roles_list = _clean_role_list(sd_roles_val)

    if "role_title" in fields_set:
        resolved_role = (
            (payload.role_title.strip()[:255] or None)
            if payload.role_title is not None
            else None
        )
        _set_structured_field(
            updated_structured,
            "opportunity",
            "role_title",
            resolved_role,
            approve=payload.approve,
        )
        if resolved_role is None:
            synced_roles: List[str] = []
        elif sd_roles_list and ", ".join(sd_roles_list)[:255].lower() == resolved_role.lower():
            synced_roles = sd_roles_list
        elif len(sd_roles_list) == 1 and sd_roles_list[0].lower() == resolved_role.lower():
            synced_roles = sd_roles_list
        else:
            synced_roles = _split_role_summary(resolved_role)
        prev_rt_meta = opp_sec.get("role_titles") if isinstance(opp_sec.get("role_titles"), dict) else {}
        if synced_roles:
            opp_sec["role_titles"] = {
                "value": synced_roles,
                "source_text": prev_rt_meta.get("source_text") or "Updated during manual review.",
                "page": prev_rt_meta.get("page"),
                "paragraph": prev_rt_meta.get("paragraph"),
                "confidence": max(float(prev_rt_meta.get("confidence") or 0.0), 1.0 if payload.approve else 0.9),
                "status": "Confirmed" if payload.approve else (
                    prev_rt_meta.get("status")
                    if prev_rt_meta.get("status") in ("Unverified", "Confirmed", "Ambiguous")
                    else "Unverified"
                ),
            }
        else:
            opp_sec["role_titles"] = {
                **prev_rt_meta,
                "value": None,
                "status": "Missing",
                "confidence": 0.0,
            }
    elif payload.structured_data is not None:
        sd_role = _get_structured_str(updated_structured, "opportunity", "role_title")
        if sd_roles_list and not sd_role:
            resolved_role = ", ".join(sd_roles_list)[:255]
            _set_structured_field(
                updated_structured,
                "opportunity",
                "role_title",
                resolved_role,
                approve=payload.approve,
            )
        elif sd_role:
            resolved_role = sd_role[:255]
            if not sd_roles_list or ", ".join(sd_roles_list)[:255].lower() != resolved_role.lower():
                synced_roles = _split_role_summary(resolved_role)
                prev_rt_meta = opp_sec.get("role_titles") if isinstance(opp_sec.get("role_titles"), dict) else {}
                opp_sec["role_titles"] = {
                    "value": synced_roles,
                    "source_text": prev_rt_meta.get("source_text") or "Updated during manual review.",
                    "page": prev_rt_meta.get("page"),
                    "paragraph": prev_rt_meta.get("paragraph"),
                    "confidence": max(float(prev_rt_meta.get("confidence") or 0.0), 1.0 if payload.approve else 0.9),
                    "status": "Confirmed" if payload.approve else "Unverified",
                }
        else:
            resolved_role = None
    else:
        resolved_role = notice.role_title

    # 3b. Salary range <-> scalar CTC consistency
    comp_sec = updated_structured.get("compensation")
    if isinstance(comp_sec, dict):
        def _num_val(field_key: str) -> Optional[float]:
            meta = comp_sec.get(field_key)
            raw = meta.get("value") if isinstance(meta, dict) else meta
            if raw is None or str(raw).strip() == "":
                return None
            try:
                return float(raw)
            except (TypeError, ValueError):
                return None

        c_min = _num_val("annual_ctc_min_lpa")
        c_max = _num_val("annual_ctc_max_lpa")
        c_scalar = _num_val("annual_ctc_lpa")
        for ctc_field_key, ctc_field_val in (
            ("annual_ctc_lpa", c_scalar),
            ("annual_ctc_min_lpa", c_min),
            ("annual_ctc_max_lpa", c_max),
        ):
            if ctc_field_val is not None and ctc_field_val < 0:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"{ctc_field_key} must be a non-negative number.",
                )
        if (c_min is not None) != (c_max is not None):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Both annual_ctc_min_lpa and annual_ctc_max_lpa must be provided together for a salary range.",
            )
        if c_min is not None and c_max is not None and c_min > c_max:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="annual_ctc_min_lpa cannot be greater than annual_ctc_max_lpa.",
            )
        if c_min is not None and c_max is not None and c_scalar is not None and c_scalar != c_min:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="annual_ctc_lpa must match annual_ctc_min_lpa when a salary range is set, or clear annual_ctc_min_lpa and annual_ctc_max_lpa to save a single Annual CTC.",
            )
        if c_min is not None and c_max is not None and c_min < c_max:
            # Keep annual_ctc_lpa aligned with guaranteed minimum floor
            prev_ctc = comp_sec.get("annual_ctc_lpa") if isinstance(comp_sec.get("annual_ctc_lpa"), dict) else {}
            comp_sec["annual_ctc_lpa"] = {
                **prev_ctc,
                "value": c_min,
                "status": "Confirmed" if payload.approve else (
                    prev_ctc.get("status") if prev_ctc.get("status") in ("Unverified", "Confirmed", "Ambiguous", "Conflicting") else "Unverified"
                ),
                "confidence": max(float(prev_ctc.get("confidence") or 0.0), 1.0 if payload.approve else 0.9),
            }
            c_scalar = c_min
        elif c_min is not None and c_max is not None and c_min == c_max:
            # Collapse equal min/max range to a single scalar Annual CTC
            prev_ctc = comp_sec.get("annual_ctc_lpa") if isinstance(comp_sec.get("annual_ctc_lpa"), dict) else {}
            comp_sec["annual_ctc_lpa"] = {
                **prev_ctc,
                "value": c_min,
                "status": "Confirmed" if payload.approve else (
                    prev_ctc.get("status") if prev_ctc.get("status") in ("Unverified", "Confirmed", "Ambiguous", "Conflicting") else "Unverified"
                ),
                "confidence": max(float(prev_ctc.get("confidence") or 0.0), 1.0 if payload.approve else 0.9),
            }
            for range_key in ("annual_ctc_min_lpa", "annual_ctc_max_lpa"):
                prev_r = comp_sec.get(range_key) if isinstance(comp_sec.get(range_key), dict) else {}
                comp_sec[range_key] = {
                    **prev_r,
                    "value": None,
                    "status": "Missing",
                    "confidence": 0.0,
                }
            c_min = None
            c_max = None
            c_scalar = c_min if c_min is not None else _num_val("annual_ctc_lpa")
        if c_scalar is not None or (c_min is not None and c_max is not None):
            parts: List[str] = []
            st_val = _num_val("monthly_stipend_inr")
            base_val = _num_val("base_salary_lpa")
            if st_val is not None:
                parts.append(f"₹{int(round(st_val)):,}/month (Internship Stipend)")
            if c_min is not None and c_max is not None and c_min < c_max:
                parts.append(f"₹{c_min:g}–{c_max:g} LPA (Annual CTC)")
            elif c_scalar is not None:
                parts.append(f"₹{c_scalar:g} LPA (Annual CTC)")
            if base_val is not None:
                parts.append(f"₹{base_val:g} LPA (Annual Base)")
            if parts:
                _set_structured_field(
                    updated_structured,
                    "compensation",
                    "package_summary",
                    " | ".join(parts),
                    approve=payload.approve,
                    fallback_source="Synchronized from compensation fields during review.",
                )

    # 4. Deadline ISO bidirectional sync
    if "deadline_iso" in fields_set:
        resolved_deadline = (
            (payload.deadline_iso.strip()[:64] or None)
            if payload.deadline_iso is not None
            else None
        )
        rec_sec = updated_structured.setdefault("recruitment", {})
        if isinstance(rec_sec, dict):
            rec_sec["deadline_iso"] = resolved_deadline
            app_dl = rec_sec.get("application_deadline")
            if resolved_deadline:
                if (
                    not isinstance(app_dl, dict)
                    or app_dl.get("value") is None
                    or app_dl.get("status") in ("Missing", "Ambiguous")
                ):
                    _set_structured_field(
                        updated_structured,
                        "recruitment",
                        "application_deadline",
                        resolved_deadline,
                        approve=payload.approve,
                        fallback_source="Confirmed ISO deadline from manual review.",
                    )
    elif payload.structured_data is not None:
        rec_sec = updated_structured.get("recruitment") or {}
        raw_dl_iso = rec_sec.get("deadline_iso") if isinstance(rec_sec, dict) else None
        if raw_dl_iso is not None and str(raw_dl_iso).strip():
            resolved_deadline = str(raw_dl_iso).strip()[:64]
        else:
            app_dl_meta = rec_sec.get("application_deadline") if isinstance(rec_sec, dict) else None
            if (
                isinstance(app_dl_meta, dict)
                and app_dl_meta.get("value") is not None
                and app_dl_meta.get("status") not in ("Missing", "Conflicting")
            ):
                resolved_deadline = _notice_extractor._try_parse_date_iso(str(app_dl_meta["value"]))
            else:
                resolved_deadline = None
        if isinstance(rec_sec, dict):
            rec_sec["deadline_iso"] = resolved_deadline
    else:
        resolved_deadline = notice.deadline_iso

    # 4b. Selection rounds <-> round_count consistency
    if payload.structured_data is not None:
        rec_sec = updated_structured.get("recruitment")
        if isinstance(rec_sec, dict) and "selection_rounds" in rec_sec:
            rounds_meta = rec_sec.get("selection_rounds")
            raw_rounds = rounds_meta.get("value") if isinstance(rounds_meta, dict) else rounds_meta
            if isinstance(raw_rounds, list):
                cleaned_rounds = [str(r).strip() for r in raw_rounds if str(r).strip()]
            else:
                cleaned_rounds = []
            prev_rc = rec_sec.get("round_count") if isinstance(rec_sec.get("round_count"), dict) else {}
            if cleaned_rounds:
                rec_sec["round_count"] = {
                    **prev_rc,
                    "value": len(cleaned_rounds),
                    "source_text": prev_rc.get("source_text") or "Synchronized from selection rounds during review.",
                    "confidence": max(float(prev_rc.get("confidence") or 0.0), 1.0 if payload.approve else 0.9),
                    "status": "Confirmed" if payload.approve else (
                        prev_rc.get("status")
                        if prev_rc.get("status") in ("Unverified", "Confirmed")
                        else "Unverified"
                    ),
                }
            else:
                rec_sec["round_count"] = {
                    **prev_rc,
                    "value": None,
                    "status": "Missing",
                    "confidence": 0.0,
                }

    # 5. Conflict reconciliation (consistent with Batch 2's manually Confirmed rules)
    updated_conflicts: List[Dict[str, Any]] = (
        copy.deepcopy(payload.conflicts)
        if payload.conflicts is not None
        else copy.deepcopy(notice.conflicts or [])
    )
    if payload.conflicts is not None:
        remaining_conflict_fields = {str(c.get("field") or "") for c in updated_conflicts}
        for sec_name, sec_dict in updated_structured.items():
            if not isinstance(sec_dict, dict):
                continue
            for field_name, item in sec_dict.items():
                if (
                    isinstance(item, dict)
                    and item.get("status") == "Conflicting"
                    and item.get("value") is not None
                    and f"{sec_name}.{field_name}" not in remaining_conflict_fields
                ):
                    item["status"] = "Confirmed" if payload.approve else "Unverified"
    else:
        filtered_conflicts: List[Dict[str, Any]] = []
        for c in updated_conflicts:
            field_path = str(c.get("field") or "")
            if "." in field_path:
                sec_name, field_name = field_path.split(".", 1)
                meta = (updated_structured.get(sec_name) or {}).get(field_name)
                if isinstance(meta, dict) and meta.get("status") == "Confirmed":
                    continue
            filtered_conflicts.append(c)
        updated_conflicts = filtered_conflicts

    # 6. Mark reviewed non-missing, non-conflicting fields Confirmed on human approval
    if payload.approve:
        for section in updated_structured.values():
            if not isinstance(section, dict):
                continue
            for item in section.values():
                if (
                    isinstance(item, dict)
                    and item.get("value") is not None
                    and item.get("status") not in ("Missing", "Conflicting")
                ):
                    item["status"] = "Confirmed"

    return (
        resolved_title,
        resolved_company,
        resolved_role,
        resolved_opp_type,
        resolved_deadline,
        updated_structured,
        updated_conflicts,
    )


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

    # Validate & synchronize BEFORE mutating ORM state
    (
        resolved_title,
        resolved_company,
        resolved_role,
        resolved_opp_type,
        resolved_deadline,
        updated_structured,
        updated_conflicts,
    ) = _sync_review_structured_data(notice, payload)

    missing_fields, ambiguous_fields = summarize_field_gaps(updated_structured)
    next_version = notice.current_version + 1
    now = datetime.now(timezone.utc)

    try:
        notice.title = resolved_title
        notice.company_name = resolved_company
        notice.role_title = resolved_role
        notice.opportunity_type = resolved_opp_type
        notice.deadline_iso = resolved_deadline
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
        db.expire(notice)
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

    try:
        ev = persist_notice_evaluation(
            db,
            notice=notice,
            profile=profile,
            user_id=auth.user_id,
            institution_id=auth.institution_id,
        )
        db.commit()
        db.refresh(ev)
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not persist eligibility evaluation.",
        ) from None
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
    try:
        created = generate_action_plan_for_notice(
            db,
            notice=notice,
            evaluation=latest_eval,
            scope_key=auth.profile_key,
            user_id=auth.user_id,
            institution_id=auth.institution_id,
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not generate action-plan tasks.",
        ) from None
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
    company = normalize_application_text(payload.company)
    role = normalize_application_text(payload.role)
    if not company or len(role) < 2:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Company and role must not be blank.",
        )

    notice_pk: Optional[int] = None
    if payload.notice_id:
        n = db.query(PlacementNoticeRecord).filter(PlacementNoticeRecord.notice_id == payload.notice_id).first()
        if n is not None:
            _assert_notice_readable(n, auth)
            notice_pk = n.id

    existing: Optional[ApplicationRecord] = None
    with acquire_application_lock(auth.user_id, auth.institution_id):
        if notice_pk is not None:
            existing = (
                db.query(ApplicationRecord)
                .filter(
                    ApplicationRecord.user_id == auth.user_id,
                    ApplicationRecord.institution_id == auth.institution_id,
                    ApplicationRecord.notice_id == notice_pk,
                )
                .first()
            )
        if existing is None:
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

        if existing is not None:
            transition_err = validate_application_status_transition(
                existing.status,
                payload.status.value,
            )
            if transition_err is not None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=transition_err,
                )

        now = datetime.now(timezone.utc)
        try:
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
        except SQLAlchemyError:
            db.rollback()
            if existing is not None:
                db.expire(existing)
            logger.exception("Database error while persisting application record.")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Could not persist application update.",
            ) from None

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

    transition_err = validate_application_status_transition(
        app_rec.status,
        payload.status.value,
    )
    if transition_err is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=transition_err,
        )

    now = datetime.now(timezone.utc)
    try:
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
    except SQLAlchemyError:
        db.rollback()
        db.expire(app_rec)
        logger.exception("Database error while appending application status event.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not append application status event.",
        ) from None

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
