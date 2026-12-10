"""add email OTP verification fields on users and profile completion / phone / unique enrollment on student_profiles

Revision ID: a7f3e1c92b04
Revises: 9c5e7d2a4f88
Create Date: 2026-12-10 04:50:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a7f3e1c92b04"
down_revision: Union[str, Sequence[str], None] = "9c5e7d2a4f88"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Additive Email OTP columns on users
    op.add_column("users", sa.Column("email_otp_hash", sa.String(length=64), nullable=True))
    op.add_column("users", sa.Column("email_otp_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("email_otp_attempts", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("users", sa.Column("email_otp_last_sent_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("email_otp_resend_count", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("users", sa.Column("email_otp_resend_window_start", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_users_email_otp_hash", "users", ["email_otp_hash"], unique=False)

    # 2. Additive phone_number & is_completed columns on student_profiles
    op.add_column("student_profiles", sa.Column("phone_number", sa.String(length=24), nullable=True))
    op.add_column(
        "student_profiles",
        sa.Column("is_completed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )

    # 3. Safe backfill: mark pre-existing student profiles that already have mandatory fields as completed
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "UPDATE student_profiles "
            "SET is_completed = true "
            "WHERE branch IS NOT NULL AND TRIM(branch) <> '' "
            "AND degree IS NOT NULL AND TRIM(degree) <> '' "
            "AND graduation_year IS NOT NULL"
        )
    )

    # 4. Partial unique index preventing duplicate non-null enrollment numbers within the same institution
    op.execute(
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_student_profiles_inst_enrollment "
            "ON student_profiles (institution_id, LOWER(student_identifier)) "
            "WHERE student_identifier IS NOT NULL AND TRIM(student_identifier) <> ''"
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DROP INDEX IF EXISTS uq_student_profiles_inst_enrollment"))
    op.drop_column("student_profiles", "is_completed")
    op.drop_column("student_profiles", "phone_number")

    op.drop_index("ix_users_email_otp_hash", table_name="users")
    op.drop_column("users", "email_otp_resend_window_start")
    op.drop_column("users", "email_otp_resend_count")
    op.drop_column("users", "email_otp_last_sent_at")
    op.drop_column("users", "email_otp_attempts")
    op.drop_column("users", "email_otp_expires_at")
    op.drop_column("users", "email_otp_hash")
