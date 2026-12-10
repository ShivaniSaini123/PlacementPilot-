"""Add OTP verification support columns on password_reset_tokens.

Revision ID: c9d4e8a2f715
Revises: b4c8d2f1a903
Create Date: 2026-12-10 16:30:00.000000

Additive migration only — preserves 100% of existing PostgreSQL records.
Adds `token_type`, `nonce`, and `attempts` to `password_reset_tokens` so
password-reset 6-digit OTPs and post-OTP reset authorization records can
coexist cleanly with durable attempt limiting and collision-free salted hashes,
without overloading student signup email verification columns on `users`.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "c9d4e8a2f715"
down_revision: Union[str, Sequence[str], None] = "b4c8d2f1a903"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "password_reset_tokens",
        sa.Column(
            "token_type",
            sa.String(length=24),
            nullable=False,
            server_default="reset_token",
        ),
    )
    op.add_column(
        "password_reset_tokens",
        sa.Column("nonce", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "password_reset_tokens",
        sa.Column(
            "attempts",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.create_index(
        "ix_password_reset_tokens_token_type",
        "password_reset_tokens",
        ["token_type"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_password_reset_tokens_token_type", table_name="password_reset_tokens")
    op.drop_column("password_reset_tokens", "attempts")
    op.drop_column("password_reset_tokens", "nonce")
    op.drop_column("password_reset_tokens", "token_type")
