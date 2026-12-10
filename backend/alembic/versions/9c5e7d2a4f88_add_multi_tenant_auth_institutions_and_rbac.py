"""add multi-tenant institutions, users, memberships, auth sessions, invitations, announcements, and tenant ownership columns

Revision ID: 9c5e7d2a4f88
Revises: 8b4f2c6a9d11
Create Date: 2026-12-10 02:40:00.000000
"""

from typing import Sequence, Union
from uuid import uuid4

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "9c5e7d2a4f88"
down_revision: Union[str, Sequence[str], None] = "8b4f2c6a9d11"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _drop_saved_opportunity_global_unique() -> None:
    """Safely replace global uniqueness on saved_opportunities.opportunity_key with per-user uniqueness."""
    bind = op.get_bind()
    insp = sa.inspect(bind)
    for idx in insp.get_indexes("saved_opportunities"):
        if idx.get("unique") and idx.get("column_names") == ["opportunity_key"]:
            op.drop_index(idx["name"], table_name="saved_opportunities")
    for uc in insp.get_unique_constraints("saved_opportunities"):
        if uc.get("column_names") == ["opportunity_key"] and uc.get("name"):
            op.drop_constraint(uc["name"], "saved_opportunities", type_="unique")
    # Ensure non-unique lookup index exists
    existing_idx_names = {idx["name"] for idx in insp.get_indexes("saved_opportunities")}
    if "ix_saved_opportunities_opportunity_key" not in existing_idx_names:
        op.create_index(
            "ix_saved_opportunities_opportunity_key",
            "saved_opportunities",
            ["opportunity_key"],
            unique=False,
        )


def upgrade() -> None:
    # ------------------------------------------------------------------
    # 1. Create multi-tenant identity, auth, invitation, and announcement tables
    # ------------------------------------------------------------------
    op.create_table(
        "institutions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("institution_id", sa.String(length=36), nullable=False),
        sa.Column("institution_name", sa.String(length=255), nullable=False),
        sa.Column("institution_code", sa.String(length=64), nullable=False),
        sa.Column("email_domain", sa.String(length=120), nullable=True),
        sa.Column("website", sa.String(length=255), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("is_legacy", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_institutions_institution_id", "institutions", ["institution_id"], unique=True)
    op.create_index("ix_institutions_institution_code", "institutions", ["institution_code"], unique=True)
    op.create_index("ix_institutions_status", "institutions", ["status"], unique=False)

    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("full_name", sa.String(length=160), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("is_email_verified", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("email_verification_token_hash", sa.String(length=64), nullable=True),
        sa.Column("email_verification_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_login_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_users_user_id", "users", ["user_id"], unique=True)
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_index("ix_users_is_active", "users", ["is_active"], unique=False)
    op.create_index(
        "ix_users_email_verification_token_hash",
        "users",
        ["email_verification_token_hash"],
        unique=False,
    )

    op.create_table(
        "institution_memberships",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("institution_id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=40), nullable=False, server_default="STUDENT"),
        sa.Column("membership_status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["institution_id"], ["institutions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "institution_id", name="uq_membership_user_institution"),
    )
    op.create_index("ix_institution_memberships_user_id", "institution_memberships", ["user_id"], unique=False)
    op.create_index(
        "ix_institution_memberships_institution_id",
        "institution_memberships",
        ["institution_id"],
        unique=False,
    )
    op.create_index("ix_institution_memberships_role", "institution_memberships", ["role"], unique=False)
    op.create_index(
        "ix_institution_memberships_membership_status",
        "institution_memberships",
        ["membership_status"],
        unique=False,
    )

    op.create_table(
        "refresh_sessions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("session_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("institution_id", sa.Integer(), nullable=False),
        sa.Column("token_family_id", sa.String(length=36), nullable=False),
        sa.Column("refresh_token_hash", sa.String(length=64), nullable=False),
        sa.Column("user_agent", sa.String(length=255), nullable=True),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replaced_by_session_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["institution_id"], ["institutions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_refresh_sessions_session_id", "refresh_sessions", ["session_id"], unique=True)
    op.create_index("ix_refresh_sessions_user_id", "refresh_sessions", ["user_id"], unique=False)
    op.create_index("ix_refresh_sessions_institution_id", "refresh_sessions", ["institution_id"], unique=False)
    op.create_index("ix_refresh_sessions_token_family_id", "refresh_sessions", ["token_family_id"], unique=False)
    op.create_index(
        "ix_refresh_sessions_refresh_token_hash",
        "refresh_sessions",
        ["refresh_token_hash"],
        unique=True,
    )

    op.create_table(
        "password_reset_tokens",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_password_reset_tokens_user_id", "password_reset_tokens", ["user_id"], unique=False)
    op.create_index("ix_password_reset_tokens_token_hash", "password_reset_tokens", ["token_hash"], unique=True)

    op.create_table(
        "officer_invitations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("invitation_id", sa.String(length=36), nullable=False),
        sa.Column("institution_id", sa.Integer(), nullable=False),
        sa.Column("invited_email", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=40), nullable=False, server_default="PLACEMENT_OFFICER"),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("invited_by_user_id", sa.Integer(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["institution_id"], ["institutions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["invited_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_officer_invitations_invitation_id", "officer_invitations", ["invitation_id"], unique=True)
    op.create_index("ix_officer_invitations_institution_id", "officer_invitations", ["institution_id"], unique=False)
    op.create_index("ix_officer_invitations_invited_email", "officer_invitations", ["invited_email"], unique=False)
    op.create_index("ix_officer_invitations_token_hash", "officer_invitations", ["token_hash"], unique=True)

    op.create_table(
        "institution_announcements",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("announcement_id", sa.String(length=36), nullable=False),
        sa.Column("institution_id", sa.Integer(), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("priority", sa.String(length=20), nullable=False, server_default="normal"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["institution_id"], ["institutions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_institution_announcements_announcement_id",
        "institution_announcements",
        ["announcement_id"],
        unique=True,
    )
    op.create_index(
        "ix_institution_announcements_institution_id",
        "institution_announcements",
        ["institution_id"],
        unique=False,
    )
    op.create_index(
        "ix_institution_announcements_created_at",
        "institution_announcements",
        ["created_at"],
        unique=False,
    )

    # ------------------------------------------------------------------
    # 2. Add nullable multi-tenant ownership columns to existing tables
    # ------------------------------------------------------------------
    # student_profiles
    op.add_column("student_profiles", sa.Column("user_id", sa.Integer(), nullable=True))
    op.add_column("student_profiles", sa.Column("institution_id", sa.Integer(), nullable=True))
    op.add_column("student_profiles", sa.Column("student_identifier", sa.String(length=64), nullable=True))
    op.create_index("ix_student_profiles_user_id", "student_profiles", ["user_id"], unique=True)
    op.create_index("ix_student_profiles_institution_id", "student_profiles", ["institution_id"], unique=False)
    op.create_index("ix_student_profiles_student_identifier", "student_profiles", ["student_identifier"], unique=False)
    op.create_foreign_key(
        "fk_student_profiles_user_id", "student_profiles", "users", ["user_id"], ["id"], ondelete="CASCADE"
    )
    op.create_foreign_key(
        "fk_student_profiles_institution_id",
        "student_profiles",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    # saved_opportunities
    op.add_column("saved_opportunities", sa.Column("user_id", sa.Integer(), nullable=True))
    op.add_column("saved_opportunities", sa.Column("institution_id", sa.Integer(), nullable=True))
    op.create_index("ix_saved_opportunities_user_id", "saved_opportunities", ["user_id"], unique=False)
    op.create_index("ix_saved_opportunities_institution_id", "saved_opportunities", ["institution_id"], unique=False)
    op.create_foreign_key(
        "fk_saved_opportunities_user_id", "saved_opportunities", "users", ["user_id"], ["id"], ondelete="CASCADE"
    )
    op.create_foreign_key(
        "fk_saved_opportunities_institution_id",
        "saved_opportunities",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    _drop_saved_opportunity_global_unique()
    op.create_unique_constraint("uq_saved_opp_user_key", "saved_opportunities", ["user_id", "opportunity_key"])

    # applications
    op.add_column("applications", sa.Column("user_id", sa.Integer(), nullable=True))
    op.add_column("applications", sa.Column("institution_id", sa.Integer(), nullable=True))
    op.create_index("ix_applications_user_id", "applications", ["user_id"], unique=False)
    op.create_index("ix_applications_institution_id", "applications", ["institution_id"], unique=False)
    op.create_foreign_key(
        "fk_applications_user_id", "applications", "users", ["user_id"], ["id"], ondelete="CASCADE"
    )
    op.create_foreign_key(
        "fk_applications_institution_id",
        "applications",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    # application_status_events
    op.add_column("application_status_events", sa.Column("actor_user_id", sa.Integer(), nullable=True))
    op.create_index(
        "ix_application_status_events_actor_user_id",
        "application_status_events",
        ["actor_user_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_app_events_actor_user_id",
        "application_status_events",
        "users",
        ["actor_user_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # conversations
    op.add_column("conversations", sa.Column("user_id", sa.Integer(), nullable=True))
    op.add_column("conversations", sa.Column("institution_id", sa.Integer(), nullable=True))
    op.create_index("ix_conversations_user_id", "conversations", ["user_id"], unique=False)
    op.create_index("ix_conversations_institution_id", "conversations", ["institution_id"], unique=False)
    op.create_foreign_key(
        "fk_conversations_user_id", "conversations", "users", ["user_id"], ["id"], ondelete="CASCADE"
    )
    op.create_foreign_key(
        "fk_conversations_institution_id",
        "conversations",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    # job_search_runs
    op.add_column("job_search_runs", sa.Column("user_id", sa.Integer(), nullable=True))
    op.add_column("job_search_runs", sa.Column("institution_id", sa.Integer(), nullable=True))
    op.create_index("ix_job_search_runs_user_id", "job_search_runs", ["user_id"], unique=False)
    op.create_index("ix_job_search_runs_institution_id", "job_search_runs", ["institution_id"], unique=False)
    op.create_foreign_key(
        "fk_job_search_runs_user_id", "job_search_runs", "users", ["user_id"], ["id"], ondelete="CASCADE"
    )
    op.create_foreign_key(
        "fk_job_search_runs_institution_id",
        "job_search_runs",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    # discovered_opportunities
    op.add_column("discovered_opportunities", sa.Column("user_id", sa.Integer(), nullable=True))
    op.add_column("discovered_opportunities", sa.Column("institution_id", sa.Integer(), nullable=True))
    op.create_index("ix_discovered_opportunities_user_id", "discovered_opportunities", ["user_id"], unique=False)
    op.create_index(
        "ix_discovered_opportunities_institution_id",
        "discovered_opportunities",
        ["institution_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_discovered_opportunities_user_id",
        "discovered_opportunities",
        "users",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_discovered_opportunities_institution_id",
        "discovered_opportunities",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    # agent_runs
    op.add_column("agent_runs", sa.Column("user_id", sa.Integer(), nullable=True))
    op.add_column("agent_runs", sa.Column("institution_id", sa.Integer(), nullable=True))
    op.create_index("ix_agent_runs_user_id", "agent_runs", ["user_id"], unique=False)
    op.create_index("ix_agent_runs_institution_id", "agent_runs", ["institution_id"], unique=False)
    op.create_foreign_key("fk_agent_runs_user_id", "agent_runs", "users", ["user_id"], ["id"], ondelete="CASCADE")
    op.create_foreign_key(
        "fk_agent_runs_institution_id",
        "agent_runs",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    # notice_documents
    op.add_column("notice_documents", sa.Column("institution_id", sa.Integer(), nullable=True))
    op.add_column("notice_documents", sa.Column("uploaded_by_user_id", sa.Integer(), nullable=True))
    op.create_index("ix_notice_documents_institution_id", "notice_documents", ["institution_id"], unique=False)
    op.create_index(
        "ix_notice_documents_uploaded_by_user_id",
        "notice_documents",
        ["uploaded_by_user_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_notice_documents_institution_id",
        "notice_documents",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_notice_documents_uploaded_by_user_id",
        "notice_documents",
        "users",
        ["uploaded_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # placement_notices
    op.add_column("placement_notices", sa.Column("institution_id", sa.Integer(), nullable=True))
    op.add_column("placement_notices", sa.Column("created_by_user_id", sa.Integer(), nullable=True))
    op.add_column("placement_notices", sa.Column("approved_by_user_id", sa.Integer(), nullable=True))
    op.add_column(
        "placement_notices",
        sa.Column("visibility", sa.String(length=32), nullable=False, server_default="private_student"),
    )
    op.create_index("ix_placement_notices_institution_id", "placement_notices", ["institution_id"], unique=False)
    op.create_index(
        "ix_placement_notices_created_by_user_id", "placement_notices", ["created_by_user_id"], unique=False
    )
    op.create_index("ix_placement_notices_visibility", "placement_notices", ["visibility"], unique=False)
    op.create_foreign_key(
        "fk_placement_notices_institution_id",
        "placement_notices",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_placement_notices_created_by_user_id",
        "placement_notices",
        "users",
        ["created_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_placement_notices_approved_by_user_id",
        "placement_notices",
        "users",
        ["approved_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # notice_eligibility_evaluations
    op.add_column("notice_eligibility_evaluations", sa.Column("user_id", sa.Integer(), nullable=True))
    op.add_column("notice_eligibility_evaluations", sa.Column("institution_id", sa.Integer(), nullable=True))
    op.create_index(
        "ix_notice_eligibility_evaluations_user_id",
        "notice_eligibility_evaluations",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "ix_notice_eligibility_evaluations_institution_id",
        "notice_eligibility_evaluations",
        ["institution_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_notice_eval_user_id",
        "notice_eligibility_evaluations",
        "users",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_notice_eval_institution_id",
        "notice_eligibility_evaluations",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    # action_tasks
    op.add_column("action_tasks", sa.Column("user_id", sa.Integer(), nullable=True))
    op.add_column("action_tasks", sa.Column("institution_id", sa.Integer(), nullable=True))
    op.create_index("ix_action_tasks_user_id", "action_tasks", ["user_id"], unique=False)
    op.create_index("ix_action_tasks_institution_id", "action_tasks", ["institution_id"], unique=False)
    op.create_foreign_key(
        "fk_action_tasks_user_id", "action_tasks", "users", ["user_id"], ["id"], ondelete="CASCADE"
    )
    op.create_foreign_key(
        "fk_action_tasks_institution_id",
        "action_tasks",
        "institutions",
        ["institution_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    # ------------------------------------------------------------------
    # 3. Safe legacy data backfill (idempotent; preserves all existing rows;
    #    user_id stays NULL so legacy private data is NEVER exposed to new users
    #    until explicitly claimed via backend/scripts/bootstrap_institution.py)
    # ------------------------------------------------------------------
    bind = op.get_bind()
    legacy_id = bind.execute(
        sa.text("SELECT id FROM institutions WHERE institution_code = :code"),
        {"code": "LEGACY-DEMO"},
    ).scalar()
    if legacy_id is None:
        legacy_id = bind.execute(
            sa.text(
                "INSERT INTO institutions (institution_id, institution_name, institution_code, status, is_legacy) "
                "VALUES (:iid, :name, :code, 'inactive', true) RETURNING id"
            ),
            {
                "iid": str(uuid4()),
                "name": "Legacy Pre-Auth Workspace (Unclaimed)",
                "code": "LEGACY-DEMO",
            },
        ).scalar()

    # Ensure at least one active onboarding institution exists for student registration
    active_inst_count = bind.execute(
        sa.text("SELECT COUNT(*) FROM institutions WHERE status = 'active' AND is_legacy = false")
    ).scalar()
    if not active_inst_count:
        bind.execute(
            sa.text(
                "INSERT INTO institutions (institution_id, institution_name, institution_code, email_domain, status, is_legacy) "
                "VALUES (:iid, :name, :code, :domain, 'active', false)"
            ),
            {
                "iid": str(uuid4()),
                "name": "PlacementPilot Demo Institute",
                "code": "PP-DEMO",
                "domain": "demo.edu",
            },
        )

    for tbl in (
        "student_profiles",
        "saved_opportunities",
        "applications",
        "conversations",
        "job_search_runs",
        "discovered_opportunities",
        "agent_runs",
        "notice_documents",
        "placement_notices",
        "notice_eligibility_evaluations",
        "action_tasks",
    ):
        bind.execute(
            sa.text(f'UPDATE "{tbl}" SET institution_id = :lid WHERE institution_id IS NULL'),
            {"lid": legacy_id},
        )


def downgrade() -> None:
    # Drop additive columns in reverse order (does NOT delete pre-existing rows)
    for tbl, fks, idxs, cols in (
        (
            "action_tasks",
            ["fk_action_tasks_institution_id", "fk_action_tasks_user_id"],
            ["ix_action_tasks_institution_id", "ix_action_tasks_user_id"],
            ["institution_id", "user_id"],
        ),
        (
            "notice_eligibility_evaluations",
            ["fk_notice_eval_institution_id", "fk_notice_eval_user_id"],
            ["ix_notice_eligibility_evaluations_institution_id", "ix_notice_eligibility_evaluations_user_id"],
            ["institution_id", "user_id"],
        ),
        (
            "placement_notices",
            [
                "fk_placement_notices_approved_by_user_id",
                "fk_placement_notices_created_by_user_id",
                "fk_placement_notices_institution_id",
            ],
            [
                "ix_placement_notices_visibility",
                "ix_placement_notices_created_by_user_id",
                "ix_placement_notices_institution_id",
            ],
            ["visibility", "approved_by_user_id", "created_by_user_id", "institution_id"],
        ),
        (
            "notice_documents",
            ["fk_notice_documents_uploaded_by_user_id", "fk_notice_documents_institution_id"],
            ["ix_notice_documents_uploaded_by_user_id", "ix_notice_documents_institution_id"],
            ["uploaded_by_user_id", "institution_id"],
        ),
        (
            "agent_runs",
            ["fk_agent_runs_institution_id", "fk_agent_runs_user_id"],
            ["ix_agent_runs_institution_id", "ix_agent_runs_user_id"],
            ["institution_id", "user_id"],
        ),
        (
            "discovered_opportunities",
            ["fk_discovered_opportunities_institution_id", "fk_discovered_opportunities_user_id"],
            ["ix_discovered_opportunities_institution_id", "ix_discovered_opportunities_user_id"],
            ["institution_id", "user_id"],
        ),
        (
            "job_search_runs",
            ["fk_job_search_runs_institution_id", "fk_job_search_runs_user_id"],
            ["ix_job_search_runs_institution_id", "ix_job_search_runs_user_id"],
            ["institution_id", "user_id"],
        ),
        (
            "conversations",
            ["fk_conversations_institution_id", "fk_conversations_user_id"],
            ["ix_conversations_institution_id", "ix_conversations_user_id"],
            ["institution_id", "user_id"],
        ),
        (
            "application_status_events",
            ["fk_app_events_actor_user_id"],
            ["ix_application_status_events_actor_user_id"],
            ["actor_user_id"],
        ),
        (
            "applications",
            ["fk_applications_institution_id", "fk_applications_user_id"],
            ["ix_applications_institution_id", "ix_applications_user_id"],
            ["institution_id", "user_id"],
        ),
    ):
        for fk in fks:
            op.drop_constraint(fk, tbl, type_="foreignkey")
        for idx in idxs:
            op.drop_index(idx, table_name=tbl)
        for col in cols:
            op.drop_column(tbl, col)

    op.drop_constraint("uq_saved_opp_user_key", "saved_opportunities", type_="unique")
    op.drop_constraint("fk_saved_opportunities_institution_id", "saved_opportunities", type_="foreignkey")
    op.drop_constraint("fk_saved_opportunities_user_id", "saved_opportunities", type_="foreignkey")
    op.drop_index("ix_saved_opportunities_institution_id", table_name="saved_opportunities")
    op.drop_index("ix_saved_opportunities_user_id", table_name="saved_opportunities")
    op.drop_column("saved_opportunities", "institution_id")
    op.drop_column("saved_opportunities", "user_id")

    op.drop_constraint("fk_student_profiles_institution_id", "student_profiles", type_="foreignkey")
    op.drop_constraint("fk_student_profiles_user_id", "student_profiles", type_="foreignkey")
    op.drop_index("ix_student_profiles_student_identifier", table_name="student_profiles")
    op.drop_index("ix_student_profiles_institution_id", table_name="student_profiles")
    op.drop_index("ix_student_profiles_user_id", table_name="student_profiles")
    op.drop_column("student_profiles", "student_identifier")
    op.drop_column("student_profiles", "institution_id")
    op.drop_column("student_profiles", "user_id")

    op.drop_table("institution_announcements")
    op.drop_table("officer_invitations")
    op.drop_table("password_reset_tokens")
    op.drop_table("refresh_sessions")
    op.drop_table("institution_memberships")
    op.drop_table("users")
    op.drop_table("institutions")
