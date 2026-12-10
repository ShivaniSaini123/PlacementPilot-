"""add notice intelligence, action tasks, and application timeline event tables

Revision ID: 8b4f2c6a9d11
Revises: 5d2e9a1c8b44
Create Date: 2026-12-10 02:05:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "8b4f2c6a9d11"
down_revision: Union[str, Sequence[str], None] = "5d2e9a1c8b44"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json_type():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    """Create additive notice intelligence, action task, and application event tables."""
    op.create_table(
        "notice_documents",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("document_id", sa.String(length=36), nullable=False),
        sa.Column("scope_key", sa.String(length=64), nullable=False),
        sa.Column("source_type", sa.String(length=40), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=True),
        sa.Column("mime_type", sa.String(length=120), nullable=True),
        sa.Column("file_size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256_hash", sa.String(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=255), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("is_scanned", sa.Boolean(), nullable=False),
        sa.Column("ocr_used", sa.Boolean(), nullable=False),
        sa.Column("extracted_pages", _json_type(), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_notice_documents_document_id", "notice_documents", ["document_id"], unique=True)
    op.create_index("ix_notice_documents_scope_key", "notice_documents", ["scope_key"], unique=False)
    op.create_index("ix_notice_documents_sha256_hash", "notice_documents", ["sha256_hash"], unique=False)
    op.create_index("ix_notice_documents_created_at", "notice_documents", ["created_at"], unique=False)

    op.create_table(
        "placement_notices",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("notice_id", sa.String(length=36), nullable=False),
        sa.Column("scope_key", sa.String(length=64), nullable=False),
        sa.Column("document_pk", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("company_name", sa.String(length=255), nullable=True),
        sa.Column("role_title", sa.String(length=255), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("extraction_status", sa.String(length=40), nullable=False),
        sa.Column("current_version", sa.Integer(), nullable=False),
        sa.Column("structured_data", _json_type(), nullable=False),
        sa.Column("conflicts", _json_type(), nullable=False),
        sa.Column("missing_fields", _json_type(), nullable=False),
        sa.Column("ambiguous_fields", _json_type(), nullable=False),
        sa.Column("deadline_iso", sa.String(length=64), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["document_pk"], ["notice_documents.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_placement_notices_notice_id", "placement_notices", ["notice_id"], unique=True)
    op.create_index("ix_placement_notices_scope_key", "placement_notices", ["scope_key"], unique=False)
    op.create_index("ix_placement_notices_document_pk", "placement_notices", ["document_pk"], unique=False)
    op.create_index("ix_placement_notices_company_name", "placement_notices", ["company_name"], unique=False)
    op.create_index("ix_placement_notices_status", "placement_notices", ["status"], unique=False)
    op.create_index("ix_placement_notices_deadline_iso", "placement_notices", ["deadline_iso"], unique=False)
    op.create_index("ix_placement_notices_created_at", "placement_notices", ["created_at"], unique=False)

    op.create_table(
        "notice_versions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("notice_pk", sa.Integer(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("structured_data", _json_type(), nullable=False),
        sa.Column("conflicts", _json_type(), nullable=False),
        sa.Column("change_summary", sa.String(length=255), nullable=False),
        sa.Column("approved", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["notice_pk"], ["placement_notices.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_notice_versions_notice_pk", "notice_versions", ["notice_pk"], unique=False)

    op.create_table(
        "notice_eligibility_evaluations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("evaluation_id", sa.String(length=36), nullable=False),
        sa.Column("notice_pk", sa.Integer(), nullable=False),
        sa.Column("notice_version", sa.Integer(), nullable=False),
        sa.Column("profile_key", sa.String(length=64), nullable=False),
        sa.Column("profile_updated_at", sa.String(length=64), nullable=True),
        sa.Column("profile_snapshot", _json_type(), nullable=True),
        sa.Column("verdict", sa.String(length=40), nullable=False),
        sa.Column("checked_criteria", _json_type(), nullable=False),
        sa.Column("missing_criteria", _json_type(), nullable=False),
        sa.Column("conflicts", _json_type(), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["notice_pk"], ["placement_notices.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_notice_elig_eval_id", "notice_eligibility_evaluations", ["evaluation_id"], unique=True)
    op.create_index("ix_notice_elig_notice_pk", "notice_eligibility_evaluations", ["notice_pk"], unique=False)
    op.create_index("ix_notice_elig_profile_key", "notice_eligibility_evaluations", ["profile_key"], unique=False)
    op.create_index("ix_notice_elig_verdict", "notice_eligibility_evaluations", ["verdict"], unique=False)
    op.create_index("ix_notice_elig_created_at", "notice_eligibility_evaluations", ["created_at"], unique=False)

    op.create_table(
        "action_tasks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=False),
        sa.Column("scope_key", sa.String(length=64), nullable=False),
        sa.Column("notice_pk", sa.Integer(), nullable=True),
        sa.Column("company_name", sa.String(length=255), nullable=False),
        sa.Column("role_title", sa.String(length=255), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("due_date", sa.String(length=64), nullable=True),
        sa.Column("priority", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["notice_pk"], ["placement_notices.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_action_tasks_task_id", "action_tasks", ["task_id"], unique=True)
    op.create_index("ix_action_tasks_scope_key", "action_tasks", ["scope_key"], unique=False)
    op.create_index("ix_action_tasks_notice_pk", "action_tasks", ["notice_pk"], unique=False)
    op.create_index("ix_action_tasks_company_name", "action_tasks", ["company_name"], unique=False)
    op.create_index("ix_action_tasks_due_date", "action_tasks", ["due_date"], unique=False)
    op.create_index("ix_action_tasks_status", "action_tasks", ["status"], unique=False)
    op.create_index("ix_action_tasks_created_at", "action_tasks", ["created_at"], unique=False)

    op.create_table(
        "application_status_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("application_pk", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=60), nullable=False),
        sa.Column("round_name", sa.String(length=120), nullable=True),
        sa.Column("round_date", sa.String(length=64), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["application_pk"], ["applications.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_app_status_events_app_pk", "application_status_events", ["application_pk"], unique=False)
    op.create_index("ix_app_status_events_status", "application_status_events", ["status"], unique=False)
    op.create_index("ix_app_status_events_created_at", "application_status_events", ["created_at"], unique=False)

    # Additive nullable columns on existing applications table (preserves all existing rows)
    op.add_column("applications", sa.Column("notice_id", sa.Integer(), nullable=True))
    op.add_column("applications", sa.Column("application_date", sa.DateTime(timezone=True), nullable=True))
    op.add_column("applications", sa.Column("interview_rounds", _json_type(), nullable=True))
    op.add_column("applications", sa.Column("round_dates", _json_type(), nullable=True))
    op.create_index("ix_applications_notice_id", "applications", ["notice_id"], unique=False)
    op.create_foreign_key(
        "fk_applications_notice_id",
        "applications",
        "placement_notices",
        ["notice_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    """Revert additive notice intelligence tables and columns."""
    op.drop_constraint("fk_applications_notice_id", "applications", type_="foreignkey")
    op.drop_index("ix_applications_notice_id", table_name="applications")
    op.drop_column("applications", "round_dates")
    op.drop_column("applications", "interview_rounds")
    op.drop_column("applications", "application_date")
    op.drop_column("applications", "notice_id")

    op.drop_table("application_status_events")
    op.drop_table("action_tasks")
    op.drop_table("notice_eligibility_evaluations")
    op.drop_table("notice_versions")
    op.drop_table("placement_notices")
    op.drop_table("notice_documents")
