"""SQLAlchemy ORM models for Notice Intelligence, Eligibility Evaluations, Action Plans, and Application Memory."""

from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.agent_run import JSONColumn
from app.database.base import Base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class NoticeDocumentRecord(Base):
    """Uploaded PDF or pasted notice document metadata stored separately from structured notice fields."""

    __tablename__ = "notice_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[str] = mapped_column(
        String(36),
        unique=True,
        nullable=False,
        index=True,
    )
    scope_key: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        index=True,
        default="default",
    )
    institution_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("institutions.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    uploaded_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    source_type: Mapped[str] = mapped_column(String(40), nullable=False, default="pdf")
    original_filename: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    mime_type: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sha256_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    storage_key: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    page_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_scanned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ocr_used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    extracted_pages: Mapped[list] = mapped_column(JSONColumn, nullable=False, default=list)
    raw_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        index=True,
    )

    notices: Mapped[List["PlacementNoticeRecord"]] = relationship(
        back_populates="document",
    )


class PlacementNoticeRecord(Base):
    """Structured placement notice with evidence-backed fields, conflicts, and human approval workflow."""

    __tablename__ = "placement_notices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    notice_id: Mapped[str] = mapped_column(
        String(36),
        unique=True,
        nullable=False,
        index=True,
    )
    scope_key: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        index=True,
        default="default",
    )
    institution_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("institutions.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    created_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    approved_by_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    visibility: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        index=True,
        default="private_student",
    )
    document_pk: Mapped[int] = mapped_column(
        ForeignKey("notice_documents.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    company_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    role_title: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    opportunity_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="UNKNOWN",
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        index=True,
        default="draft_review",
    )
    extraction_status: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        default="needs_review",
    )
    current_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    structured_data: Mapped[dict] = mapped_column(JSONColumn, nullable=False, default=dict)
    conflicts: Mapped[list] = mapped_column(JSONColumn, nullable=False, default=list)
    missing_fields: Mapped[list] = mapped_column(JSONColumn, nullable=False, default=list)
    ambiguous_fields: Mapped[list] = mapped_column(JSONColumn, nullable=False, default=list)
    deadline_iso: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    approved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        index=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )

    document: Mapped[NoticeDocumentRecord] = relationship(back_populates="notices")
    versions: Mapped[List["NoticeVersionRecord"]] = relationship(
        back_populates="notice",
        cascade="all, delete-orphan",
        order_by="NoticeVersionRecord.version_number.desc()",
    )
    evaluations: Mapped[List["NoticeEligibilityEvaluationRecord"]] = relationship(
        back_populates="notice",
        cascade="all, delete-orphan",
        order_by="NoticeEligibilityEvaluationRecord.created_at.desc()",
    )
    tasks: Mapped[List["ActionTaskRecord"]] = relationship(
        back_populates="notice",
    )


class NoticeVersionRecord(Base):
    """Immutable version history snapshot for every notice extraction, edit, and approval."""

    __tablename__ = "notice_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    notice_pk: Mapped[int] = mapped_column(
        ForeignKey("placement_notices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    structured_data: Mapped[dict] = mapped_column(JSONColumn, nullable=False, default=dict)
    conflicts: Mapped[list] = mapped_column(JSONColumn, nullable=False, default=list)
    change_summary: Mapped[str] = mapped_column(String(255), nullable=False, default="Initial extraction")
    approved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
    )

    notice: Mapped[PlacementNoticeRecord] = relationship(back_populates="versions")


class NoticeEligibilityEvaluationRecord(Base):
    """Versioned, evidence-backed eligibility decision linking notice version to student profile version."""

    __tablename__ = "notice_eligibility_evaluations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    evaluation_id: Mapped[str] = mapped_column(
        String(36),
        unique=True,
        nullable=False,
        index=True,
    )
    notice_pk: Mapped[int] = mapped_column(
        ForeignKey("placement_notices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    notice_version: Mapped[int] = mapped_column(Integer, nullable=False)
    profile_key: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        index=True,
        default="default",
    )
    user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    institution_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("institutions.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    profile_updated_at: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    profile_snapshot: Mapped[Optional[dict]] = mapped_column(JSONColumn, nullable=True)
    verdict: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    checked_criteria: Mapped[list] = mapped_column(JSONColumn, nullable=False, default=list)
    missing_criteria: Mapped[list] = mapped_column(JSONColumn, nullable=False, default=list)
    conflicts: Mapped[list] = mapped_column(JSONColumn, nullable=False, default=list)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        index=True,
    )

    notice: Mapped[PlacementNoticeRecord] = relationship(back_populates="evaluations")


class ActionTaskRecord(Base):
    """Personalized placement action-plan task linked to a company/notice."""

    __tablename__ = "action_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(36),
        unique=True,
        nullable=False,
        index=True,
    )
    scope_key: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        index=True,
        default="default",
    )
    user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    institution_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("institutions.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    notice_pk: Mapped[Optional[int]] = mapped_column(
        ForeignKey("placement_notices.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    company_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    role_title: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    due_date: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    priority: Mapped[str] = mapped_column(String(20), nullable=False, default="medium")
    status: Mapped[str] = mapped_column(String(30), nullable=False, index=True, default="Pending")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        index=True,
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    notice: Mapped[Optional[PlacementNoticeRecord]] = relationship(back_populates="tasks")


class ApplicationStatusEventRecord(Base):
    """Append-only timestamped application status timeline event."""

    __tablename__ = "application_status_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    application_pk: Mapped[int] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    actor_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    round_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    round_date: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="user")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        index=True,
    )
