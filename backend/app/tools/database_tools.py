"""Safe PostgreSQL-backed placement tracking tools and deterministic job filtering."""

import hashlib
import re
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional, Tuple

from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agents.exceptions import ToolExecutionError
from app.database.notice_models import ApplicationStatusEventRecord
from app.database.placement_models import (
    ApplicationRecord,
    ApplicationStatus,
    SavedOpportunityRecord,
    StudentProfileRecord,
)
from app.tools.base import BaseTool, ToolInput, ToolResult
from app.tools.job_enrichment import enrich_job_dict, parse_compensation
from app.services.search_history import (
    list_search_runs,
    make_opportunity_key,
    query_discovered_opportunities,
)

_SALARY_NUMBER_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(k|lpa|lac|lakh|lakhs)?", re.IGNORECASE)


def _extract_monthly_inr_estimate(salary_text: Optional[str]) -> Optional[float]:
    """Deterministically estimate a monthly INR figure from a salary/stipend string.

    Returns None when salary is missing or cannot be reliably parsed.
    """
    if not salary_text or not salary_text.strip():
        return None
    lower = salary_text.lower()
    matches = _SALARY_NUMBER_RE.findall(salary_text)
    if not matches:
        return None

    values: List[float] = []
    for raw_num, unit in matches:
        try:
            num = float(raw_num.replace(",", ""))
        except ValueError:
            continue
        unit_lower = (unit or "").lower()
        if unit_lower == "k":
            num *= 1_000
        elif unit_lower in ("lpa", "lac", "lakh", "lakhs"):
            # Convert annual lakhs to monthly INR
            num = (num * 100_000) / 12.0
        elif any(token in lower for token in ("per year", "annum", "/year", "yearly", "p.a")):
            num = num / 12.0
        values.append(num)

    if not values:
        return None
    # Use the highest stated figure in a range (e.g. "25,000 - 35,000/month")
    return max(values)


def _make_opportunity_key(company: str, title: str, url: Optional[str]) -> str:
    return make_opportunity_key(company, title, url)


class ListSavedOpportunitiesInput(ToolInput):
    """Input schema for listing saved opportunities from PostgreSQL."""

    company: Optional[str] = Field(default=None, max_length=120)
    keyword: Optional[str] = Field(default=None, max_length=120)
    limit: int = Field(default=20, ge=1, le=50)


class ListSavedOpportunitiesTool(BaseTool):
    """Query saved job/placement opportunities persisted in PostgreSQL."""

    name = "list_saved_opportunities"
    description = (
        "List the user's real saved job and internship opportunities from PostgreSQL. "
        "Optionally filter by company or keyword. Never fabricates records."
    )
    input_schema = ListSavedOpportunitiesInput

    def __init__(
        self,
        db: Session,
        *,
        user_id: Optional[int] = None,
        institution_id: Optional[int] = None,
    ) -> None:
        self._db = db
        self._user_id = user_id
        self._institution_id = institution_id

    def execute(self, arguments: BaseModel) -> ToolResult:
        assert isinstance(arguments, ListSavedOpportunitiesInput)
        try:
            query = self._db.query(SavedOpportunityRecord)
            if self._user_id is not None:
                query = query.filter(SavedOpportunityRecord.user_id == self._user_id)
            if self._institution_id is not None:
                query = query.filter(SavedOpportunityRecord.institution_id == self._institution_id)
            if arguments.company and arguments.company.strip():
                pattern = f"%{arguments.company.strip()}%"
                query = query.filter(SavedOpportunityRecord.company.ilike(pattern))
            if arguments.keyword and arguments.keyword.strip():
                pattern = f"%{arguments.keyword.strip()}%"
                query = query.filter(
                    SavedOpportunityRecord.title.ilike(pattern)
                    | SavedOpportunityRecord.company.ilike(pattern)
                    | SavedOpportunityRecord.description.ilike(pattern)
                )
            rows = (
                query.order_by(SavedOpportunityRecord.saved_at.desc())
                .limit(arguments.limit)
                .all()
            )
        except SQLAlchemyError:
            raise ToolExecutionError(
                "Could not query saved opportunities from the database."
            ) from None

        items = [
            {
                "id": row.id,
                "opportunity_key": row.opportunity_key,
                "title": row.title,
                "company": row.company,
                "location": row.location,
                "description": row.description,
                "salary": row.salary,
                "employment_type": row.employment_type,
                "source": row.source,
                "url": row.url,
                "application_deadline": row.application_deadline,
                "eligibility_criteria": row.eligibility_criteria,
                "criteria_source": row.criteria_source,
                "is_live_data": row.is_live_data,
                "saved_at": row.saved_at.isoformat() if row.saved_at else None,
            }
            for row in rows
        ]
        return ToolResult(
            tool_name=self.name,
            success=True,
            data={
                "is_live_database": True,
                "count": len(items),
                "opportunities": items,
            },
        )


class SaveOpportunityInput(ToolInput):
    """Input schema for persisting an opportunity into PostgreSQL."""

    title: str = Field(..., min_length=2, max_length=255)
    company: str = Field(..., min_length=1, max_length=255)
    location: Optional[str] = Field(default=None, max_length=255)
    description: Optional[str] = Field(default=None, max_length=2000)
    salary: Optional[str] = Field(default=None, max_length=255)
    employment_type: Optional[str] = Field(default=None, max_length=100)
    source: Optional[str] = Field(default=None, max_length=120)
    url: Optional[str] = Field(default=None, max_length=1000)
    application_deadline: Optional[str] = Field(default=None, max_length=50)


class SaveOpportunityTool(BaseTool):
    """Save a job or internship opportunity into PostgreSQL."""

    name = "save_opportunity"
    description = (
        "Save a job or internship opportunity into PostgreSQL so the user can "
        "review or track it later. Deduplicates by company, title, and URL."
    )
    input_schema = SaveOpportunityInput

    def __init__(
        self,
        db: Session,
        *,
        user_id: Optional[int] = None,
        institution_id: Optional[int] = None,
    ) -> None:
        self._db = db
        self._user_id = user_id
        self._institution_id = institution_id

    def execute(self, arguments: BaseModel) -> ToolResult:
        assert isinstance(arguments, SaveOpportunityInput)
        url = arguments.url.strip() if arguments.url else None
        if url and not url.startswith(("http://", "https://")):
            raise ToolExecutionError("Opportunity URL must start with http:// or https://.")

        key = _make_opportunity_key(arguments.company, arguments.title, url)
        try:
            existing_q = self._db.query(SavedOpportunityRecord).filter(
                SavedOpportunityRecord.opportunity_key == key
            )
            if self._user_id is not None:
                existing_q = existing_q.filter(SavedOpportunityRecord.user_id == self._user_id)
            existing = existing_q.first()
            if existing is not None:
                record = existing
                created = False
            else:
                record = SavedOpportunityRecord(
                    user_id=self._user_id,
                    institution_id=self._institution_id,
                    opportunity_key=key,
                    title=arguments.title.strip(),
                    company=arguments.company.strip(),
                    location=arguments.location.strip() if arguments.location else None,
                    description=arguments.description.strip() if arguments.description else None,
                    salary=arguments.salary.strip() if arguments.salary else None,
                    employment_type=(
                        arguments.employment_type.strip()
                        if arguments.employment_type
                        else None
                    ),
                    source=arguments.source.strip() if arguments.source else None,
                    url=url,
                    application_deadline=(
                        arguments.application_deadline.strip()
                        if arguments.application_deadline
                        else None
                    ),
                    is_live_data=True,
                )
                self._db.add(record)
                self._db.commit()
                self._db.refresh(record)
                created = True
        except SQLAlchemyError:
            self._db.rollback()
            raise ToolExecutionError(
                "Could not save the opportunity to the database."
            ) from None

        return ToolResult(
            tool_name=self.name,
            success=True,
            data={
                "is_live_database": True,
                "created": created,
                "opportunity": {
                    "id": record.id,
                    "opportunity_key": record.opportunity_key,
                    "title": record.title,
                    "company": record.company,
                    "location": record.location,
                    "salary": record.salary,
                    "url": record.url,
                    "application_deadline": record.application_deadline,
                },
            },
        )


class RemoveSavedOpportunityInput(ToolInput):
    """Input schema for removing a saved opportunity after explicit user confirmation."""

    opportunity_id: Optional[int] = Field(default=None, ge=1)
    company: Optional[str] = Field(default=None, max_length=120)
    title: Optional[str] = Field(default=None, max_length=255)
    confirmed: bool = Field(
        default=False,
        description="Must be true to delete a saved opportunity from PostgreSQL.",
    )


class RemoveSavedOpportunityTool(BaseTool):
    """Remove a saved opportunity from PostgreSQL only after confirmation."""

    name = "remove_saved_opportunity"
    description = (
        "Remove a saved opportunity from PostgreSQL after explicit user confirmation "
        "(confirmed=true). Identifies the record by opportunity_id, title, or company."
    )
    input_schema = RemoveSavedOpportunityInput

    def __init__(
        self,
        db: Session,
        *,
        user_id: Optional[int] = None,
        institution_id: Optional[int] = None,
    ) -> None:
        self._db = db
        self._user_id = user_id
        self._institution_id = institution_id

    def execute(self, arguments: BaseModel) -> ToolResult:
        assert isinstance(arguments, RemoveSavedOpportunityInput)
        if not arguments.confirmed:
            return ToolResult(
                tool_name=self.name,
                success=True,
                data={
                    "is_live_database": True,
                    "deleted": False,
                    "confirmation_required": True,
                    "message": "Please confirm removal before deleting a saved opportunity.",
                },
            )
        try:
            query = self._db.query(SavedOpportunityRecord)
            if self._user_id is not None:
                query = query.filter(SavedOpportunityRecord.user_id == self._user_id)
            if self._institution_id is not None:
                query = query.filter(SavedOpportunityRecord.institution_id == self._institution_id)
            if arguments.opportunity_id is not None:
                record = query.filter(SavedOpportunityRecord.id == arguments.opportunity_id).first()
            else:
                if arguments.company and arguments.company.strip():
                    query = query.filter(SavedOpportunityRecord.company.ilike(f"%{arguments.company.strip()}%"))
                if arguments.title and arguments.title.strip():
                    query = query.filter(SavedOpportunityRecord.title.ilike(f"%{arguments.title.strip()}%"))
                record = query.order_by(SavedOpportunityRecord.saved_at.desc()).first()

            if record is None:
                return ToolResult(
                    tool_name=self.name,
                    success=True,
                    data={
                        "is_live_database": True,
                        "deleted": False,
                        "message": "No matching saved opportunity was found to remove.",
                    },
                )
            removed = {
                "id": record.id,
                "title": record.title,
                "company": record.company,
                "url": record.url,
            }
            self._db.delete(record)
            self._db.commit()
        except SQLAlchemyError:
            self._db.rollback()
            raise ToolExecutionError(
                "Could not remove the saved opportunity from the database."
            ) from None

        return ToolResult(
            tool_name=self.name,
            success=True,
            data={
                "is_live_database": True,
                "deleted": True,
                "opportunity": removed,
            },
        )


class SearchHistoryInput(ToolInput):
    """Input schema for cross-conversation search history retrieval from PostgreSQL."""

    keyword: Optional[str] = Field(default=None, max_length=120)
    company: Optional[str] = Field(default=None, max_length=120)
    location: Optional[str] = Field(default=None, max_length=120)
    role_type: Optional[str] = Field(default=None, max_length=40)
    work_mode: Optional[str] = Field(default=None, max_length=40)
    min_stipend_inr: Optional[int] = Field(default=None, ge=0)
    days_ago: Optional[int] = Field(default=None, ge=0, le=365)
    yesterday_only: bool = Field(default=False)
    page: int = Field(default=1, ge=1, le=100)
    page_size: int = Field(default=15, ge=1, le=50)


class SearchHistoryTool(BaseTool):
    """Retrieve previously discovered jobs and search runs across all conversations."""

    name = "search_job_history"
    description = (
        "Query persistent cross-conversation job search history from PostgreSQL by "
        "keyword, company, location, role type, work mode, stipend, or timeframe "
        "(e.g. yesterday or last N days). Works independently of live search and LLM."
    )
    input_schema = SearchHistoryInput

    def __init__(
        self,
        db: Session,
        *,
        user_id: Optional[int] = None,
        institution_id: Optional[int] = None,
    ) -> None:
        self._db = db
        self._user_id = user_id
        self._institution_id = institution_id

    def execute(self, arguments: BaseModel) -> ToolResult:
        assert isinstance(arguments, SearchHistoryInput)
        try:
            discovered = query_discovered_opportunities(
                self._db,
                user_id=self._user_id,
                institution_id=self._institution_id,
                keyword=arguments.keyword,
                company=arguments.company,
                location=arguments.location,
                role_type=arguments.role_type,
                work_mode=arguments.work_mode,
                min_stipend_inr=arguments.min_stipend_inr,
                days_ago=arguments.days_ago,
                yesterday_only=arguments.yesterday_only,
                page=arguments.page,
                page_size=arguments.page_size,
            )
            runs = list_search_runs(
                self._db,
                user_id=self._user_id,
                institution_id=self._institution_id,
                keyword=arguments.keyword,
                location=arguments.location,
                days_ago=arguments.days_ago,
                page=1,
                page_size=10,
            )
        except SQLAlchemyError:
            raise ToolExecutionError(
                "Could not query persistent job search history from PostgreSQL."
            ) from None

        return ToolResult(
            tool_name=self.name,
            success=True,
            data={
                "is_live_database": True,
                "is_historical": True,
                "total": discovered["total"],
                "page": discovered["page"],
                "page_size": discovered["page_size"],
                "total_pages": discovered["total_pages"],
                "jobs": discovered["items"],
                "search_runs": runs["items"],
            },
        )


class ListApplicationsInput(ToolInput):
    """Input schema for listing student applications from PostgreSQL."""

    status: Optional[ApplicationStatus] = Field(default=None)
    company: Optional[str] = Field(default=None, max_length=120)
    limit: int = Field(default=25, ge=1, le=50)


class ListApplicationsTool(BaseTool):
    """Query the user's saved job and campus placement applications."""

    name = "list_applications"
    description = (
        "Retrieve the user's real application tracking records from PostgreSQL. "
        "Optionally filter by status (Interested, Saved, Applied, Online Assessment, "
        "Interview, Offer, Rejected, Withdrawn) or company."
    )
    input_schema = ListApplicationsInput

    def __init__(
        self,
        db: Session,
        *,
        user_id: Optional[int] = None,
        institution_id: Optional[int] = None,
    ) -> None:
        self._db = db
        self._user_id = user_id
        self._institution_id = institution_id

    def execute(self, arguments: BaseModel) -> ToolResult:
        assert isinstance(arguments, ListApplicationsInput)
        try:
            query = self._db.query(ApplicationRecord)
            status_q = self._db.query(ApplicationRecord.status, func.count(ApplicationRecord.id))
            if self._user_id is not None:
                query = query.filter(ApplicationRecord.user_id == self._user_id)
                status_q = status_q.filter(ApplicationRecord.user_id == self._user_id)
            if self._institution_id is not None:
                query = query.filter(ApplicationRecord.institution_id == self._institution_id)
                status_q = status_q.filter(ApplicationRecord.institution_id == self._institution_id)
            if arguments.status is not None:
                query = query.filter(ApplicationRecord.status == arguments.status.value)
            if arguments.company and arguments.company.strip():
                pattern = f"%{arguments.company.strip()}%"
                query = query.filter(ApplicationRecord.company.ilike(pattern))

            rows = (
                query.order_by(ApplicationRecord.updated_at.desc())
                .limit(arguments.limit)
                .all()
            )
            status_rows = status_q.group_by(ApplicationRecord.status).all()
        except SQLAlchemyError:
            raise ToolExecutionError(
                "Could not query application records from the database."
            ) from None

        items = [
            {
                "id": row.id,
                "company": row.company,
                "role": row.role,
                "status": row.status,
                "application_url": row.application_url,
                "deadline": row.deadline,
                "notes": row.notes,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            }
            for row in rows
        ]
        return ToolResult(
            tool_name=self.name,
            success=True,
            data={
                "is_live_database": True,
                "count": len(items),
                "status_counts": {st: int(cnt) for st, cnt in status_rows},
                "applications": items,
            },
        )


class UpsertApplicationInput(ToolInput):
    """Input schema for creating or updating an application status record."""

    company: str = Field(..., min_length=1, max_length=255)
    role: str = Field(..., min_length=2, max_length=255)
    status: ApplicationStatus = Field(default=ApplicationStatus.APPLIED)
    application_url: Optional[str] = Field(default=None, max_length=1000)
    deadline: Optional[str] = Field(default=None, max_length=50)
    notes: Optional[str] = Field(default=None, max_length=1000)


TERMINAL_APPLICATION_STATUSES = frozenset(
    {
        ApplicationStatus.ACCEPTED.value,
        ApplicationStatus.REJECTED.value,
        ApplicationStatus.WITHDRAWN.value,
    }
)
PRE_OFFER_APPLICATION_STATUSES = frozenset(
    {
        ApplicationStatus.INTERESTED.value,
        ApplicationStatus.SAVED.value,
        ApplicationStatus.APPLIED.value,
        ApplicationStatus.ASSESSMENT_SCHEDULED.value,
        ApplicationStatus.ASSESSMENT_COMPLETED.value,
        ApplicationStatus.ONLINE_ASSESSMENT.value,
        ApplicationStatus.SHORTLISTED.value,
        ApplicationStatus.INTERVIEW_SCHEDULED.value,
        ApplicationStatus.INTERVIEW_COMPLETED.value,
        ApplicationStatus.INTERVIEW.value,
    }
)

_app_locks_guard = threading.Lock()
_app_locks: Dict[Tuple[Optional[int], Optional[int]], Tuple[threading.Lock, int]] = {}


def normalize_application_text(value: str) -> str:
    """Collapse internal and surrounding whitespace for consistent deduplication."""
    return " ".join((value or "").strip().split())


def validate_application_status_transition(
    current_status: str,
    next_status: str,
) -> Optional[str]:
    """Validate transitions using canonical ApplicationStatus values without inventing statuses.

    Returns an error message string if invalid, otherwise None.
    """
    if current_status == next_status:
        return None
    if current_status in TERMINAL_APPLICATION_STATUSES:
        return (
            f"Cannot transition application from terminal status "
            f"'{current_status}' to '{next_status}'."
        )
    if (
        current_status in PRE_OFFER_APPLICATION_STATUSES
        and next_status == ApplicationStatus.ACCEPTED.value
    ):
        return (
            "Cannot mark an application as 'Accepted' before receiving an "
            "'Offered' or 'Offer' status."
        )
    return None


@contextmanager
def acquire_application_lock(
    user_id: Optional[int],
    institution_id: Optional[int],
) -> Iterator[None]:
    """Serialize in-process concurrent application upserts for the same student & institution."""
    lock_key = (user_id, institution_id)
    with _app_locks_guard:
        entry = _app_locks.get(lock_key)
        if entry is None:
            lock = threading.Lock()
            _app_locks[lock_key] = (lock, 1)
        else:
            lock, refcount = entry
            _app_locks[lock_key] = (lock, refcount + 1)
    acquired = False
    try:
        lock.acquire()
        acquired = True
        yield
    finally:
        if acquired:
            lock.release()
        with _app_locks_guard:
            entry = _app_locks.get(lock_key)
            if entry is not None:
                cur_lock, refcount = entry
                if refcount <= 1:
                    _app_locks.pop(lock_key, None)
                else:
                    _app_locks[lock_key] = (cur_lock, refcount - 1)


class UpsertApplicationTool(BaseTool):
    """Create or update a tracked application record in PostgreSQL."""

    name = "upsert_application"
    description = (
        "Create a new application tracking entry or update the status of an existing "
        "company/role application in PostgreSQL. Valid statuses: Interested, Saved, "
        "Applied, Online Assessment, Interview, Offer, Rejected, Withdrawn."
    )
    input_schema = UpsertApplicationInput

    def __init__(
        self,
        db: Session,
        *,
        user_id: Optional[int] = None,
        institution_id: Optional[int] = None,
    ) -> None:
        self._db = db
        self._user_id = user_id
        self._institution_id = institution_id

    def execute(self, arguments: BaseModel) -> ToolResult:
        assert isinstance(arguments, UpsertApplicationInput)
        url = arguments.application_url.strip() if arguments.application_url else None
        if url and not url.startswith(("http://", "https://")):
            raise ToolExecutionError("application_url must start with http:// or https://.")

        company = normalize_application_text(arguments.company)
        role = normalize_application_text(arguments.role)
        if not company or len(role) < 2:
            raise ToolExecutionError("Company and role must not be blank.")

        existing: Optional[ApplicationRecord] = None
        try:
            with acquire_application_lock(self._user_id, self._institution_id):
                existing_q = self._db.query(ApplicationRecord).filter(
                    func.lower(ApplicationRecord.company) == company.lower(),
                    func.lower(ApplicationRecord.role) == role.lower(),
                )
                if self._user_id is not None:
                    existing_q = existing_q.filter(ApplicationRecord.user_id == self._user_id)
                if self._institution_id is not None:
                    existing_q = existing_q.filter(ApplicationRecord.institution_id == self._institution_id)
                existing = existing_q.first()
                if existing is not None:
                    transition_err = validate_application_status_transition(
                        existing.status,
                        arguments.status.value,
                    )
                    if transition_err is not None:
                        raise ToolExecutionError(transition_err)
                    existing.status = arguments.status.value
                    if url is not None:
                        existing.application_url = url
                    if arguments.deadline is not None:
                        existing.deadline = arguments.deadline.strip() or None
                    if arguments.notes is not None:
                        existing.notes = arguments.notes.strip() or None
                    existing.updated_at = datetime.now(timezone.utc)
                    record = existing
                    action = "updated"
                else:
                    record = ApplicationRecord(
                        user_id=self._user_id,
                        institution_id=self._institution_id,
                        company=company,
                        role=role,
                        status=arguments.status.value,
                        application_url=url,
                        deadline=arguments.deadline.strip() if arguments.deadline else None,
                        notes=arguments.notes.strip() if arguments.notes else None,
                    )
                    self._db.add(record)
                    action = "created"
                self._db.flush()
                self._db.add(
                    ApplicationStatusEventRecord(
                        application_pk=record.id,
                        actor_user_id=self._user_id,
                        status=arguments.status.value,
                        notes=arguments.notes.strip() if arguments.notes else f"Application {action} via agent",
                        source="agent",
                    )
                )
                self._db.commit()
                self._db.refresh(record)
        except ToolExecutionError:
            raise
        except SQLAlchemyError:
            self._db.rollback()
            if existing is not None:
                self._db.expire(existing)
            raise ToolExecutionError(
                "Could not persist the application update to the database."
            ) from None

        return ToolResult(
            tool_name=self.name,
            success=True,
            data={
                "is_live_database": True,
                "action": action,
                "application": {
                    "id": record.id,
                    "company": record.company,
                    "role": record.role,
                    "status": record.status,
                    "application_url": record.application_url,
                    "deadline": record.deadline,
                    "notes": record.notes,
                    "updated_at": record.updated_at.isoformat() if record.updated_at else None,
                },
            },
        )


class GetPlacementStatusInput(ToolInput):
    """Input schema for fetching real placement & application status summary."""


class GetPlacementStatusTool(BaseTool):
    """Summarize actual PostgreSQL placement records, saved jobs, and applications."""

    name = "get_placement_status"
    description = (
        "Retrieve the user's real placement status summary from PostgreSQL: "
        "saved opportunities count, application counts by status, upcoming deadlines, "
        "and saved student profile. Never presents demo data as actual placement statistics."
    )
    input_schema = GetPlacementStatusInput

    def __init__(
        self,
        db: Session,
        *,
        user_id: Optional[int] = None,
        institution_id: Optional[int] = None,
    ) -> None:
        self._db = db
        self._user_id = user_id
        self._institution_id = institution_id

    def execute(self, arguments: BaseModel) -> ToolResult:
        assert isinstance(arguments, GetPlacementStatusInput)
        try:
            saved_q = self._db.query(func.count(SavedOpportunityRecord.id))
            apps_count_q = self._db.query(func.count(ApplicationRecord.id))
            status_q = self._db.query(ApplicationRecord.status, func.count(ApplicationRecord.id))
            recent_q = self._db.query(ApplicationRecord)
            prof_q = self._db.query(StudentProfileRecord)
            if self._user_id is not None:
                saved_q = saved_q.filter(SavedOpportunityRecord.user_id == self._user_id)
                apps_count_q = apps_count_q.filter(ApplicationRecord.user_id == self._user_id)
                status_q = status_q.filter(ApplicationRecord.user_id == self._user_id)
                recent_q = recent_q.filter(ApplicationRecord.user_id == self._user_id)
                prof_q = prof_q.filter(StudentProfileRecord.user_id == self._user_id)
            else:
                prof_q = prof_q.filter(StudentProfileRecord.profile_key == "default")
            if self._institution_id is not None:
                saved_q = saved_q.filter(SavedOpportunityRecord.institution_id == self._institution_id)
                apps_count_q = apps_count_q.filter(ApplicationRecord.institution_id == self._institution_id)
                status_q = status_q.filter(ApplicationRecord.institution_id == self._institution_id)
                recent_q = recent_q.filter(ApplicationRecord.institution_id == self._institution_id)

            saved_count = saved_q.scalar() or 0
            total_apps = apps_count_q.scalar() or 0
            status_rows = status_q.group_by(ApplicationRecord.status).all()
            recent_apps = recent_q.order_by(ApplicationRecord.updated_at.desc()).limit(10).all()
            profile = prof_q.first()
        except SQLAlchemyError:
            raise ToolExecutionError(
                "Could not query placement status from the database."
            ) from None

        status_counts = {st: int(cnt) for st, cnt in status_rows}
        has_records = bool(saved_count or total_apps)
        return ToolResult(
            tool_name=self.name,
            success=True,
            data={
                "is_live_database": True,
                "is_sample_data": False,
                "has_records": has_records,
                "saved_opportunities_count": int(saved_count),
                "total_applications": int(total_apps),
                "applications_by_status": status_counts,
                "recent_applications": [
                    {
                        "id": row.id,
                        "company": row.company,
                        "role": row.role,
                        "status": row.status,
                        "deadline": row.deadline,
                    }
                    for row in recent_apps
                ],
                "student_profile": (
                    {
                        "full_name": profile.full_name,
                        "cgpa": profile.cgpa,
                        "degree": profile.degree,
                        "branch": profile.branch,
                        "graduation_year": profile.graduation_year,
                        "active_backlogs": profile.active_backlogs,
                    }
                    if profile is not None
                    else None
                ),
            },
        )


class FilterRecentJobsInput(ToolInput):
    """Input schema for deterministic filtering over previously retrieved live jobs."""

    min_stipend_inr: Optional[int] = Field(
        default=None,
        ge=0,
        description=(
            "Minimum monthly stipend/monthly pay in INR (e.g., 30000). "
            "Separates annual salary listings and unknown compensation instead of mislabeling them."
        ),
    )
    min_salary_inr: Optional[int] = Field(
        default=None,
        ge=0,
        description="Minimum monthly-equivalent salary or stipend in INR (e.g., 30000).",
    )
    strict_above: bool = Field(
        default=False,
        description="When true, require compensation strictly greater than the threshold (> instead of >=).",
    )
    disclosed_compensation_only: bool = Field(
        default=False,
        description="When true, return only jobs with disclosed compensation.",
    )
    experience_level: Optional[str] = Field(
        default=None,
        max_length=40,
        description="Filter by experience classification: 'entry_or_internship', 'graduate_suitable', 'unknown', or 'experienced'.",
    )
    role_type: Optional[str] = Field(
        default=None,
        max_length=40,
        description="Filter by role type: 'Internship', 'Full-Time', or 'Contract'.",
    )
    company: Optional[str] = Field(default=None, max_length=120)
    location: Optional[str] = Field(default=None, max_length=120)
    keyword: Optional[str] = Field(default=None, max_length=120)
    employment_type: Optional[str] = Field(default=None, max_length=80)
    branch: Optional[str] = Field(default=None, max_length=80)
    graduation_year: Optional[int] = Field(default=None, ge=2020, le=2035)
    max_cgpa_cutoff: Optional[float] = Field(default=None, ge=0.0, le=10.0)


class FilterRecentJobsTool(BaseTool):
    """Deterministically filter jobs retrieved earlier in the conversation without re-fetching."""

    name = "filter_recent_jobs"
    description = (
        "Filter previously retrieved live job search results from the current conversation "
        "by monthly stipend (min_stipend_inr), salary (min_salary_inr), disclosed compensation, "
        "experience level, role type, company, location, keyword, or employment type. "
        "Distinguishes monthly stipends from annual salaries and clearly separates unknown compensation."
    )
    input_schema = FilterRecentJobsInput

    def __init__(
        self,
        recent_jobs: Optional[List[Dict[str, Any]]] = None,
        retrieved_at: Optional[str] = None,
    ) -> None:
        self._recent_jobs = list(recent_jobs or [])
        self._retrieved_at = retrieved_at

    def update_jobs(
        self,
        jobs: List[Dict[str, Any]],
        retrieved_at: Optional[str] = None,
    ) -> None:
        """Update the cached list of recent jobs from a fresh live search."""
        self._recent_jobs = list(jobs)
        self._retrieved_at = retrieved_at

    def execute(self, arguments: BaseModel) -> ToolResult:
        assert isinstance(arguments, FilterRecentJobsInput)
        if not self._recent_jobs:
            return ToolResult(
                tool_name=self.name,
                success=True,
                data={
                    "is_live_result": True,
                    "retrieved_at": self._retrieved_at,
                    "total_evaluated": 0,
                    "matched_count": 0,
                    "annual_salary_count": 0,
                    "below_threshold_count": 0,
                    "missing_salary_count": 0,
                    "matching_jobs": [],
                    "annual_salary_jobs": [],
                    "below_threshold_jobs": [],
                    "missing_salary_jobs": [],
                    "message": "No previous job search results are available in this conversation. Call search_live_jobs first.",
                },
            )

        matching: List[Dict[str, Any]] = []
        annual_salary_jobs: List[Dict[str, Any]] = []
        below_threshold_jobs: List[Dict[str, Any]] = []
        missing_salary: List[Dict[str, Any]] = []

        company_q = arguments.company.strip().lower() if arguments.company else None
        location_q = arguments.location.strip().lower() if arguments.location else None
        keyword_q = arguments.keyword.strip().lower() if arguments.keyword else None
        type_q = (
            arguments.employment_type.strip().lower()
            if arguments.employment_type
            else None
        )
        exp_q = (
            arguments.experience_level.strip().lower()
            if arguments.experience_level
            else None
        )
        role_q = arguments.role_type.strip().lower() if arguments.role_type else None
        branch_q = arguments.branch.strip().lower() if arguments.branch else None

        threshold = (
            arguments.min_stipend_inr
            if arguments.min_stipend_inr is not None
            else arguments.min_salary_inr
        )
        stipend_only_mode = arguments.min_stipend_inr is not None

        def _passes_threshold(value: float, limit: int) -> bool:
            return value > limit if arguments.strict_above else value >= limit

        for raw_job in self._recent_jobs:
            job = (
                raw_job
                if "compensation_type" in raw_job and "experience_level" in raw_job
                else enrich_job_dict(raw_job)
            )
            title = str(job.get("title") or "").lower()
            company = str(job.get("company") or "").lower()
            location = str(job.get("location") or "").lower()
            description = str(job.get("description") or "").lower()
            emp_type = str(job.get("employment_type") or "").lower()
            role_type = str(job.get("role_type") or "").lower()
            exp_level = str(job.get("experience_level") or "unknown").lower()
            grad_elig = str(job.get("graduation_year_eligibility") or "").lower()
            branch_elig = str(job.get("branch_cgpa_eligibility") or "").lower()
            techs_text = " ".join(str(t).lower() for t in (job.get("technologies") or []))

            if company_q and company_q not in company and company_q not in title:
                continue
            if location_q and location_q not in location and location_q not in description:
                continue
            if keyword_q and not any(
                keyword_q in field
                for field in (title, company, description, emp_type, techs_text)
            ):
                continue
            if type_q and type_q not in emp_type and type_q not in title and type_q not in role_type:
                continue
            if role_q and role_q not in role_type and role_q not in emp_type and role_q not in title:
                continue
            if exp_q:
                if exp_q == "graduate_suitable":
                    if exp_level == "experienced":
                        continue
                elif exp_level != exp_q:
                    continue
            if arguments.graduation_year is not None:
                yr_str = str(arguments.graduation_year)
                if yr_str not in grad_elig and yr_str not in title and yr_str not in description:
                    continue
            if branch_q and branch_q not in branch_elig and branch_q not in description:
                continue

            comp_type = job.get("compensation_type") or "unknown"
            monthly_max = job.get("monthly_inr_max")
            if monthly_max is None and job.get("salary"):
                reparsed = parse_compensation(
                    job.get("salary"),
                    job.get("description"),
                    is_internship=(role_type == "internship"),
                )
                comp_type = reparsed["compensation_type"]
                monthly_max = reparsed["monthly_inr_max"]

            if arguments.disclosed_compensation_only and comp_type == "unknown":
                missing_salary.append(job)
                continue

            if threshold is not None:
                if comp_type == "unknown" or monthly_max is None:
                    missing_salary.append(job)
                    continue
                if comp_type == "annual_salary":
                    if stipend_only_mode:
                        # Never mislabel an annual salary as a monthly stipend; surface separately
                        annual_salary_jobs.append(job)
                        continue
                    if _passes_threshold(float(monthly_max), threshold):
                        matching.append(job)
                    else:
                        below_threshold_jobs.append(job)
                    continue
                if _passes_threshold(float(monthly_max), threshold):
                    matching.append(job)
                else:
                    below_threshold_jobs.append(job)
                continue

            matching.append(job)

        return ToolResult(
            tool_name=self.name,
            success=True,
            data={
                "is_live_result": True,
                "retrieved_at": self._retrieved_at,
                "total_evaluated": len(self._recent_jobs),
                "matched_count": len(matching),
                "annual_salary_count": len(annual_salary_jobs),
                "below_threshold_count": len(below_threshold_jobs),
                "missing_salary_count": len(missing_salary),
                "matching_jobs": matching,
                "annual_salary_jobs": annual_salary_jobs,
                "below_threshold_jobs": below_threshold_jobs,
                "missing_salary_jobs": missing_salary,
                "stipend_only_mode": stipend_only_mode,
                "threshold_inr": threshold,
                "strict_above": arguments.strict_above,
            },
        )
