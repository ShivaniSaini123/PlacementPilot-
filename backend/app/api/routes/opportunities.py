"""REST API routes for persistent search history, discovered jobs, and saved opportunities.

All endpoints in this module operate directly against PostgreSQL and are 100%
independent of Groq LLM availability.
"""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_current_auth
from app.database.placement_models import SavedOpportunityRecord
from app.database.session import get_db
from app.services.notice_extractor import VALID_OPPORTUNITY_TYPES
from app.services.search_history import (
    list_search_runs,
    make_opportunity_key,
    query_discovered_opportunities,
)
from app.services.unified_opportunities import build_unified_opportunities_feed
from app.tools.job_enrichment import enrich_job_dict

router = APIRouter(tags=["Opportunities & Search History"])


class SaveOpportunityRequest(BaseModel):
    """Direct API payload for saving an opportunity into PostgreSQL."""

    title: str = Field(..., min_length=2, max_length=255)
    company: str = Field(..., min_length=1, max_length=255)
    location: Optional[str] = Field(default=None, max_length=255)
    description: Optional[str] = Field(default=None, max_length=2000)
    salary: Optional[str] = Field(default=None, max_length=255)
    employment_type: Optional[str] = Field(default=None, max_length=100)
    source: Optional[str] = Field(default=None, max_length=120)
    opportunity_type: Optional[str] = Field(default="OFF_CAMPUS", max_length=32)
    url: Optional[str] = Field(default=None, max_length=1000)
    application_deadline: Optional[str] = Field(default=None, max_length=50)
    eligibility_criteria: Optional[Dict[str, Any]] = None
    criteria_source: Optional[str] = Field(default=None, max_length=255)


def _serialize_saved_record(row: SavedOpportunityRecord) -> Dict[str, Any]:
    enriched = enrich_job_dict(
        {
            "title": row.title,
            "company": row.company,
            "location": row.location,
            "description": row.description,
            "salary": row.salary,
            "employment_type": row.employment_type,
            "source": row.source,
            "url": row.url,
        }
    )
    enriched.update(
        {
            "id": row.id,
            "opportunity_key": row.opportunity_key,
            "opportunity_type": getattr(row, "opportunity_type", None) or "OFF_CAMPUS",
            "application_deadline": row.application_deadline,
            "eligibility_criteria": row.eligibility_criteria,
            "criteria_source": row.criteria_source,
            "eligibility_verified": bool(row.eligibility_criteria),
            "is_live_data": row.is_live_data,
            "is_live_result": row.is_live_data,
            "is_saved": True,
            "discovery_status": "saved",
            "saved_at": row.saved_at.isoformat() if row.saved_at else None,
        }
    )
    return enriched


@router.get(
    "/api/opportunities/unified",
    summary="Unified personalized opportunities feed combining off-campus discovered jobs and college placement notices",
)
def get_unified_opportunities(
    feed: str = Query(
        default="for_you",
        pattern="^(for_you|all|off_campus|on_campus|pool_campus|saved|applied)$",
    ),
    opportunity_type: Optional[str] = Query(
        default=None,
        pattern="^(ON_CAMPUS|POOL_CAMPUS|OFF_CAMPUS|UNKNOWN)$",
    ),
    eligibility: Optional[str] = Query(
        default=None,
        pattern="^(eligible|conditionally_eligible|needs_clarification|unknown|not_eligible)$",
    ),
    keyword: Optional[str] = Query(default=None, max_length=120),
    branch: Optional[str] = Query(default=None, max_length=120),
    graduation_year: Optional[int] = Query(default=None, ge=2020, le=2035),
    work_mode: Optional[str] = Query(default=None, max_length=40),
    role_type: Optional[str] = Query(default=None, max_length=40),
    compensation_type: Optional[str] = Query(
        default=None,
        pattern="^(stipend|annual_ctc|disclosed)$",
    ),
    min_stipend_inr: Optional[int] = Query(default=None, ge=0),
    min_ctc_lpa: Optional[float] = Query(default=None, ge=0.0),
    location: Optional[str] = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1, le=200),
    page_size: int = Query(default=20, ge=1, le=50),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Return a single institution-scoped, profile-personalized feed of campus and off-campus opportunities."""
    return build_unified_opportunities_feed(
        db,
        auth=auth,
        feed=feed,
        opportunity_type=opportunity_type,
        eligibility=eligibility,
        keyword=keyword,
        branch=branch,
        graduation_year=graduation_year,
        work_mode=work_mode,
        role_type=role_type,
        compensation_type=compensation_type,
        min_stipend_inr=min_stipend_inr,
        min_ctc_lpa=min_ctc_lpa,
        location=location,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/api/jobs/history",
    summary="List persistent job search runs across all conversations",
)
def get_job_search_history(
    keyword: Optional[str] = Query(default=None, max_length=120),
    location: Optional[str] = Query(default=None, max_length=120),
    days_ago: Optional[int] = Query(default=None, ge=0, le=365),
    page: int = Query(default=1, ge=1, le=200),
    page_size: int = Query(default=20, ge=1, le=50),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return list_search_runs(
        db,
        user_id=auth.user_id,
        institution_id=auth.institution_id,
        keyword=keyword,
        location=location,
        days_ago=days_ago,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/api/jobs/discovered",
    summary="Browse and filter discovered opportunities across all past searches",
)
def get_discovered_opportunities(
    keyword: Optional[str] = Query(default=None, max_length=120),
    company: Optional[str] = Query(default=None, max_length=120),
    location: Optional[str] = Query(default=None, max_length=120),
    role_type: Optional[str] = Query(default=None, max_length=40),
    work_mode: Optional[str] = Query(default=None, max_length=40),
    min_stipend_inr: Optional[int] = Query(default=None, ge=0),
    disclosed_only: bool = Query(default=False),
    days_ago: Optional[int] = Query(default=None, ge=0, le=365),
    search_id: Optional[str] = Query(default=None, max_length=36),
    sort_by: str = Query(default="newest", pattern="^(newest|relevance|compensation)$"),
    page: int = Query(default=1, ge=1, le=200),
    page_size: int = Query(default=20, ge=1, le=50),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return query_discovered_opportunities(
        db,
        user_id=auth.user_id,
        institution_id=auth.institution_id,
        keyword=keyword,
        company=company,
        location=location,
        role_type=role_type,
        work_mode=work_mode,
        min_stipend_inr=min_stipend_inr,
        disclosed_only=disclosed_only,
        days_ago=days_ago,
        search_id=search_id,
        sort_by=sort_by,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/api/saved-opportunities",
    summary="List and filter permanently saved opportunities (LLM-independent)",
)
def list_saved_opportunities_api(
    keyword: Optional[str] = Query(default=None, max_length=120),
    company: Optional[str] = Query(default=None, max_length=120),
    location: Optional[str] = Query(default=None, max_length=120),
    role_type: Optional[str] = Query(default=None, max_length=40),
    work_mode: Optional[str] = Query(default=None, max_length=40),
    min_stipend_inr: Optional[int] = Query(default=None, ge=0),
    sort_by: str = Query(default="newest", pattern="^(newest|company|compensation)$"),
    page: int = Query(default=1, ge=1, le=200),
    page_size: int = Query(default=20, ge=1, le=50),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    rows = (
        db.query(SavedOpportunityRecord)
        .filter(
            SavedOpportunityRecord.user_id == auth.user_id,
            SavedOpportunityRecord.institution_id == auth.institution_id,
        )
        .order_by(SavedOpportunityRecord.saved_at.desc())
        .all()
    )
    items: List[Dict[str, Any]] = []
    kw_q = keyword.strip().lower() if keyword and keyword.strip() else None
    comp_q = company.strip().lower() if company and company.strip() else None
    loc_q = location.strip().lower() if location and location.strip() else None
    role_q = role_type.strip().lower() if role_type and role_type.strip() else None
    wm_q = work_mode.strip().lower() if work_mode and work_mode.strip() else None

    for row in rows:
        item = _serialize_saved_record(row)
        if comp_q and comp_q not in (item.get("company") or "").lower():
            continue
        if loc_q and loc_q not in (item.get("location") or "").lower():
            continue
        if role_q and role_q not in (item.get("role_type") or "").lower():
            continue
        if wm_q and wm_q not in (item.get("work_mode") or "").lower():
            continue
        if kw_q:
            haystack = " ".join(
                [
                    str(item.get("title") or "").lower(),
                    str(item.get("company") or "").lower(),
                    str(item.get("description") or "").lower(),
                    " ".join(str(t).lower() for t in (item.get("technologies") or [])),
                ]
            )
            if kw_q not in haystack:
                continue
        if min_stipend_inr is not None:
            mmax = item.get("monthly_inr_max")
            if item.get("compensation_type") not in ("stipend", "monthly_salary") or mmax is None or float(mmax) < min_stipend_inr:
                continue
        items.append(item)

    if sort_by == "company":
        items.sort(key=lambda x: (x.get("company") or "").lower())
    elif sort_by == "compensation":
        items.sort(key=lambda x: -(x.get("monthly_inr_max") or -1.0))

    total = len(items)
    start = (page - 1) * page_size
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max((total + page_size - 1) // page_size, 1),
        "items": items[start : start + page_size],
    }


@router.post(
    "/api/saved-opportunities",
    status_code=status.HTTP_200_OK,
    summary="Save an opportunity permanently into PostgreSQL (deduplicated)",
)
def create_saved_opportunity_api(
    payload: SaveOpportunityRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    url = payload.url.strip() if payload.url else None
    if url and not url.startswith(("http://", "https://")):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Opportunity URL must start with http:// or https://.",
        )

    key = make_opportunity_key(payload.company, payload.title, url)
    try:
        existing = (
            db.query(SavedOpportunityRecord)
            .filter(
                SavedOpportunityRecord.user_id == auth.user_id,
                SavedOpportunityRecord.opportunity_key == key,
            )
            .first()
        )
        if existing is not None:
            return {"created": False, "opportunity": _serialize_saved_record(existing)}

        norm_opp_type = (payload.opportunity_type or "OFF_CAMPUS").strip().upper().replace("-", "_")
        if norm_opp_type not in VALID_OPPORTUNITY_TYPES:
            norm_opp_type = "OFF_CAMPUS"

        record = SavedOpportunityRecord(
            user_id=auth.user_id,
            institution_id=auth.institution_id,
            opportunity_key=key,
            title=payload.title.strip(),
            company=payload.company.strip(),
            location=payload.location.strip() if payload.location else None,
            description=payload.description.strip() if payload.description else None,
            salary=payload.salary.strip() if payload.salary else None,
            employment_type=payload.employment_type.strip() if payload.employment_type else None,
            source=payload.source.strip() if payload.source else None,
            opportunity_type=norm_opp_type,
            url=url,
            application_deadline=payload.application_deadline.strip() if payload.application_deadline else None,
            eligibility_criteria=payload.eligibility_criteria,
            criteria_source=payload.criteria_source.strip() if payload.criteria_source else None,
            is_live_data=True,
        )
        db.add(record)
        db.commit()
        db.refresh(record)
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not save the opportunity to PostgreSQL.",
        ) from None

    return {"created": True, "opportunity": _serialize_saved_record(record)}


@router.delete(
    "/api/saved-opportunities/{opportunity_id}",
    status_code=status.HTTP_200_OK,
    summary="Remove a saved opportunity by ID",
)
def delete_saved_opportunity_api(
    opportunity_id: int,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    record = (
        db.query(SavedOpportunityRecord)
        .filter(
            SavedOpportunityRecord.id == opportunity_id,
            SavedOpportunityRecord.user_id == auth.user_id,
            SavedOpportunityRecord.institution_id == auth.institution_id,
        )
        .first()
    )
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Saved opportunity not found.",
        )
    deleted_summary = {"id": record.id, "title": record.title, "company": record.company}
    try:
        db.delete(record)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not delete the saved opportunity.",
        ) from None
    return {"deleted": True, "opportunity": deleted_summary}
