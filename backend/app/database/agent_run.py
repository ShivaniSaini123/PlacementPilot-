
"""SQLAlchemy model for persisting PlacementPilot agent runs."""

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

# Uses native PostgreSQL JSONB in production and standard JSON on SQLite for isolated tests.
JSONColumn = JSON().with_variant(JSONB(), "postgresql")

class AgentRun(Base):
    """Persist the complete result of an agent execution."""

    __tablename__ = "agent_runs"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=True,
    )

    run_id: Mapped[str] = mapped_column(
        String(36),
        unique=True,
        nullable=False,
        index=True,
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

    goal: Mapped[str] = mapped_column(Text, nullable=False)

    student_profile: Mapped[Optional[dict]] = mapped_column(
        JSONColumn,
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    plan: Mapped[list] = mapped_column(
        JSONColumn,
        nullable=False,
        default=list,
    )

    execution_trace: Mapped[list] = mapped_column(
        JSONColumn,
        nullable=False,
        default=list,
    )

    observations: Mapped[list] = mapped_column(
        JSONColumn,
        nullable=False,
        default=list,
    )

    final_response: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
    )

    iteration_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    max_iterations: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    errors: Mapped[list] = mapped_column(
        JSONColumn,
        nullable=False,
        default=list,
    )

    error_code: Mapped[Optional[str]] = mapped_column(
        String(100),
        nullable=True,
    )

    run_metadata: Mapped[Optional[dict]] = mapped_column(
        JSONColumn,
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
