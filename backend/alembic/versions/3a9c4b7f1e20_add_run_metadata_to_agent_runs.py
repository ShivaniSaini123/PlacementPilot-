"""add run_metadata observability column to agent_runs

Revision ID: 3a9c4b7f1e20
Revises: 1dd0e049e813
Create Date: 2026-12-10 01:05:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "3a9c4b7f1e20"
down_revision: Union[str, Sequence[str], None] = "1dd0e049e813"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add nullable run_metadata JSONB column for agent observability."""
    op.add_column(
        "agent_runs",
        sa.Column(
            "run_metadata",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    """Remove run_metadata column."""
    op.drop_column("agent_runs", "run_metadata")
