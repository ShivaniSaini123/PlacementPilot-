"""Add opportunity source classification and extended student academic profile fields.

Revision ID: b4c8d2f1a903
Revises: a7f3e1c92b04
Create Date: 2026-12-10 06:30:00.000000

Additive migration only — preserves 100% of existing PostgreSQL records.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "b4c8d2f1a903"
down_revision: Union[str, Sequence[str], None] = "a7f3e1c92b04"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Extended optional academic profile fields for comprehensive eligibility evaluation
    op.add_column(
        "student_profiles",
        sa.Column("grading_scale", sa.String(length=20), nullable=False, server_default="10.0"),
    )
    op.add_column(
        "student_profiles",
        sa.Column("historical_backlogs", sa.Integer(), nullable=True),
    )
    op.add_column(
        "student_profiles",
        sa.Column("class_10_percentage", sa.Float(), nullable=True),
    )
    op.add_column(
        "student_profiles",
        sa.Column("class_12_percentage", sa.Float(), nullable=True),
    )
    op.add_column(
        "student_profiles",
        sa.Column("education_gap_years", sa.Integer(), nullable=True),
    )

    # 2. Explicit evidence-based opportunity source classification
    op.add_column(
        "placement_notices",
        sa.Column("opportunity_type", sa.String(length=32), nullable=False, server_default="UNKNOWN"),
    )
    op.create_index(
        "ix_placement_notices_opportunity_type",
        "placement_notices",
        ["opportunity_type"],
        unique=False,
    )

    op.add_column(
        "discovered_opportunities",
        sa.Column("opportunity_type", sa.String(length=32), nullable=False, server_default="OFF_CAMPUS"),
    )
    op.create_index(
        "ix_discovered_opportunities_opportunity_type",
        "discovered_opportunities",
        ["opportunity_type"],
        unique=False,
    )

    op.add_column(
        "saved_opportunities",
        sa.Column("opportunity_type", sa.String(length=32), nullable=False, server_default="OFF_CAMPUS"),
    )
    op.create_index(
        "ix_saved_opportunities_opportunity_type",
        "saved_opportunities",
        ["opportunity_type"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_saved_opportunities_opportunity_type", table_name="saved_opportunities")
    op.drop_column("saved_opportunities", "opportunity_type")

    op.drop_index("ix_discovered_opportunities_opportunity_type", table_name="discovered_opportunities")
    op.drop_column("discovered_opportunities", "opportunity_type")

    op.drop_index("ix_placement_notices_opportunity_type", table_name="placement_notices")
    op.drop_column("placement_notices", "opportunity_type")

    op.drop_column("student_profiles", "education_gap_years")
    op.drop_column("student_profiles", "class_12_percentage")
    op.drop_column("student_profiles", "class_10_percentage")
    op.drop_column("student_profiles", "historical_backlogs")
    op.drop_column("student_profiles", "grading_scale")
