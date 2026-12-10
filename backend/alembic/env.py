
"""Alembic migration environment for PlacementPilot."""

import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context

# Add backend/ to Python's import path.
BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from app.database.base import Base
from app.database.agent_run import AgentRun
from app.database.auth_models import (
    InstitutionAnnouncementRecord,
    InstitutionMembershipRecord,
    InstitutionRecord,
    OfficerInvitationRecord,
    PasswordResetTokenRecord,
    RefreshSessionRecord,
    UserRecord,
)
from app.database.notice_models import (
    ActionTaskRecord,
    ApplicationStatusEventRecord,
    NoticeDocumentRecord,
    NoticeEligibilityEvaluationRecord,
    NoticeVersionRecord,
    PlacementNoticeRecord,
)
from app.database.placement_models import (
    ApplicationRecord,
    ChatMessageRecord,
    ConversationRecord,
    DiscoveredOpportunityRecord,
    JobSearchRunRecord,
    SavedOpportunityRecord,
    StudentProfileRecord,
)
from app.database.session import get_engine

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# SQLAlchemy metadata used by Alembic autogenerate.
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations without creating a database connection."""
    engine = get_engine()
    context.configure(
        url=engine.url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations using the configured PostgreSQL engine."""
    engine = get_engine()
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
