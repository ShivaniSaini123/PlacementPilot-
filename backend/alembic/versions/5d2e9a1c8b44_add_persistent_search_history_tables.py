"""add persistent search history tables job_search_runs and discovered_opportunities

Revision ID: 5d2e9a1c8b44
Revises: 3a9c4b7f1e20
Create Date: 2026-12-10 01:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "5d2e9a1c8b44"
down_revision: Union[str, Sequence[str], None] = "3a9c4b7f1e20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json_type():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    """Create additive persistent search history tables without altering existing records."""
    op.create_table(
        "job_search_runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("search_id", sa.String(length=36), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=True),
        sa.Column("run_id", sa.String(length=36), nullable=True),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("filters", _json_type(), nullable=False),
        sa.Column("provider", sa.String(length=120), nullable=False),
        sa.Column("total_retrieved", sa.Integer(), nullable=False),
        sa.Column("unique_count", sa.Integer(), nullable=False),
        sa.Column("relevant_count", sa.Integer(), nullable=False),
        sa.Column("duration_ms", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_job_search_runs_search_id", "job_search_runs", ["search_id"], unique=True)
    op.create_index("ix_job_search_runs_conversation_id", "job_search_runs", ["conversation_id"], unique=False)
    op.create_index("ix_job_search_runs_run_id", "job_search_runs", ["run_id"], unique=False)
    op.create_index("ix_job_search_runs_created_at", "job_search_runs", ["created_at"], unique=False)

    op.create_table(
        "discovered_opportunities",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("search_run_pk", sa.Integer(), nullable=False),
        sa.Column("opportunity_key", sa.String(length=128), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("company", sa.String(length=255), nullable=True),
        sa.Column("location", sa.String(length=255), nullable=True),
        sa.Column("work_mode", sa.String(length=40), nullable=False),
        sa.Column("role_type", sa.String(length=40), nullable=False),
        sa.Column("experience_level", sa.String(length=40), nullable=False),
        sa.Column("experience_requirement", sa.String(length=120), nullable=False),
        sa.Column("salary", sa.String(length=255), nullable=True),
        sa.Column("compensation_type", sa.String(length=40), nullable=False),
        sa.Column("compensation_period", sa.String(length=40), nullable=False),
        sa.Column("monthly_inr_max", sa.Float(), nullable=True),
        sa.Column("annual_inr_max", sa.Float(), nullable=True),
        sa.Column("compensation_display", sa.String(length=255), nullable=False),
        sa.Column("technologies", _json_type(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("eligibility_evidence", _json_type(), nullable=True),
        sa.Column("link_status", sa.String(length=40), nullable=False),
        sa.Column("relevance_score", sa.Float(), nullable=True),
        sa.Column("source", sa.String(length=120), nullable=True),
        sa.Column("provider", sa.String(length=120), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("posted_at", sa.String(length=64), nullable=True),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["search_run_pk"], ["job_search_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_discovered_opportunities_search_run_pk", "discovered_opportunities", ["search_run_pk"], unique=False)
    op.create_index("ix_discovered_opportunities_opportunity_key", "discovered_opportunities", ["opportunity_key"], unique=False)
    op.create_index("ix_discovered_opportunities_conversation_id", "discovered_opportunities", ["conversation_id"], unique=False)
    op.create_index("ix_discovered_opportunities_company", "discovered_opportunities", ["company"], unique=False)
    op.create_index("ix_discovered_opportunities_location", "discovered_opportunities", ["location"], unique=False)
    op.create_index("ix_discovered_opportunities_retrieved_at", "discovered_opportunities", ["retrieved_at"], unique=False)


def downgrade() -> None:
    """Drop persistent search history tables."""
    op.drop_table("discovered_opportunities")
    op.drop_table("job_search_runs")
