"""SQLAlchemy ORM models for placement tracking, saved opportunities, profiles, and chat."""

from datetime import datetime, timezone
from enum import Enum
from typing import List, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.agent_run import JSONColumn
from app.database.base import Base


class ApplicationStatus(str, Enum):
    """Canonical campus placement and job application statuses."""

    INTERESTED = "Interested"
    SAVED = "Saved"
    APPLIED = "Applied"
    ASSESSMENT_SCHEDULED = "Assessment Scheduled"
    ASSESSMENT_COMPLETED = "Assessment Completed"
    ONLINE_ASSESSMENT = "Online Assessment"
    SHORTLISTED = "Shortlisted"
    INTERVIEW_SCHEDULED = "Interview Scheduled"
    INTERVIEW_COMPLETED = "Interview Completed"
    INTERVIEW = "Interview"
    OFFERED = "Offered"
    OFFER = "Offer"
    ACCEPTED = "Accepted"
    REJECTED = "Rejected"
    WITHDRAWN = "Withdrawn"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class StudentProfileRecord(Base):
    """Persisted student academic profile linked to an authenticated user and institution."""

    __tablename__ = "student_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_key: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        nullable=False,
        index=True,
        default="default",
    )
    user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        unique=True,
        nullable=True,
        index=True,
    )
    institution_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("institutions.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    student_identifier: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
        index=True,
    )
    phone_number: Mapped[Optional[str]] = mapped_column(
        String(24),
        nullable=True,
    )
    is_completed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )
    full_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    cgpa: Mapped[float] = mapped_column(Float, nullable=False)
    grading_scale: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="10.0",
    )
    degree: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    branch: Mapped[str] = mapped_column(String(120), nullable=False)
    graduation_year: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    active_backlogs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    historical_backlogs: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    class_10_percentage: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    class_12_percentage: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    education_gap_years: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )


class SavedOpportunityRecord(Base):
    """Persisted job or campus placement opportunity scoped per user and institution."""

    __tablename__ = "saved_opportunities"
    __table_args__ = (
        UniqueConstraint("user_id", "opportunity_key", name="uq_saved_opp_user_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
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
    opportunity_key: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    company: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    location: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    salary: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    employment_type: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    source: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    opportunity_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="OFF_CAMPUS",
        index=True,
    )
    url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    application_deadline: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    eligibility_criteria: Mapped[Optional[dict]] = mapped_column(
        JSONColumn,
        nullable=True,
    )
    criteria_source: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    is_live_data: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    saved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        index=True,
    )

    applications: Mapped[List["ApplicationRecord"]] = relationship(
        back_populates="opportunity",
    )


class ApplicationRecord(Base):
    """Persisted student job/internship application tracking entry."""

    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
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
    opportunity_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("saved_opportunities.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    notice_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("placement_notices.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    company: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        index=True,
        default=ApplicationStatus.SAVED.value,
    )
    application_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    application_date: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    interview_rounds: Mapped[Optional[list]] = mapped_column(JSONColumn, nullable=True)
    round_dates: Mapped[Optional[dict]] = mapped_column(JSONColumn, nullable=True)
    deadline: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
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

    opportunity: Mapped[Optional[SavedOpportunityRecord]] = relationship(
        back_populates="applications",
    )


class ConversationRecord(Base):
    """Persisted conversational session for multi-turn placement chat."""

    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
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
    conversation_id: Mapped[str] = mapped_column(
        String(36),
        unique=True,
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="New conversation")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
        index=True,
    )

    messages: Mapped[List["ChatMessageRecord"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="ChatMessageRecord.id",
    )


class ChatMessageRecord(Base):
    """Individual user or assistant message persisted within a conversation."""

    __tablename__ = "chat_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_pk: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    run_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)
    structured_data: Mapped[Optional[dict]] = mapped_column(JSONColumn, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
    )

    conversation: Mapped[ConversationRecord] = relationship(
        back_populates="messages",
    )


class JobSearchRunRecord(Base):
    """Persistent record of a live job search execution across conversations."""

    __tablename__ = "job_search_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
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
    search_id: Mapped[str] = mapped_column(
        String(36),
        unique=True,
        nullable=False,
        index=True,
    )
    conversation_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        nullable=True,
        index=True,
    )
    run_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        nullable=True,
        index=True,
    )
    query: Mapped[str] = mapped_column(Text, nullable=False)
    filters: Mapped[dict] = mapped_column(JSONColumn, nullable=False, default=dict)
    provider: Mapped[str] = mapped_column(String(120), nullable=False, default="Jooble")
    total_retrieved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unique_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    relevant_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        index=True,
    )

    opportunities: Mapped[List["DiscoveredOpportunityRecord"]] = relationship(
        back_populates="search_run",
        cascade="all, delete-orphan",
        order_by="DiscoveredOpportunityRecord.id",
    )


class DiscoveredOpportunityRecord(Base):
    """Normalized job listing persisted from a live search for cross-conversation retrieval."""

    __tablename__ = "discovered_opportunities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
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
    search_run_pk: Mapped[int] = mapped_column(
        ForeignKey("job_search_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    opportunity_key: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        index=True,
    )
    conversation_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        nullable=True,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    company: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    location: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    work_mode: Mapped[str] = mapped_column(String(40), nullable=False, default="Not specified")
    role_type: Mapped[str] = mapped_column(String(40), nullable=False, default="Not specified")
    experience_level: Mapped[str] = mapped_column(String(40), nullable=False, default="unknown")
    experience_requirement: Mapped[str] = mapped_column(
        String(120), nullable=False, default="Experience not specified"
    )
    salary: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    compensation_type: Mapped[str] = mapped_column(String(40), nullable=False, default="unknown")
    compensation_period: Mapped[str] = mapped_column(String(40), nullable=False, default="unknown")
    monthly_inr_max: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    annual_inr_max: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    compensation_display: Mapped[str] = mapped_column(
        String(255), nullable=False, default="Not disclosed"
    )
    technologies: Mapped[list] = mapped_column(JSONColumn, nullable=False, default=list)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    eligibility_evidence: Mapped[Optional[dict]] = mapped_column(JSONColumn, nullable=True)
    link_status: Mapped[str] = mapped_column(String(40), nullable=False, default="valid")
    relevance_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    source: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    provider: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    opportunity_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="OFF_CAMPUS",
        index=True,
    )
    url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    posted_at: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    retrieved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        index=True,
    )

    search_run: Mapped[JobSearchRunRecord] = relationship(
        back_populates="opportunities",
    )
