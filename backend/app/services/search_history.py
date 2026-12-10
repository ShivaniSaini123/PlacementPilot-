"""PostgreSQL service for persistent job search history and cross-conversation retrieval."""

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from uuid import uuid4

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database.placement_models import (
    DiscoveredOpportunityRecord,
    JobSearchRunRecord,
    SavedOpportunityRecord,
)
from app.tools.job_enrichment import enrich_job_dict, normalize_job_url


def make_opportunity_key(
    company: Optional[str],
    title: str,
    url: Optional[str],
) -> str:
    """Deterministic key matching SaveOpportunityTool deduplication semantics."""
    norm_url = normalize_job_url(url) or ""
    raw = f"{(company or '').strip().lower()}|{title.strip().lower()}|{norm_url}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def _get_saved_keys_and_urls(
    db: Session,
    *,
    user_id: Optional[int] = None,
    institution_id: Optional[int] = None,
) -> Tuple[Set[str], Set[str]]:
    q = db.query(
        SavedOpportunityRecord.opportunity_key,
        SavedOpportunityRecord.url,
        SavedOpportunityRecord.company,
        SavedOpportunityRecord.title,
    )
    if user_id is not None:
        q = q.filter(SavedOpportunityRecord.user_id == user_id)
    if institution_id is not None:
        q = q.filter(SavedOpportunityRecord.institution_id == institution_id)
    rows = q.all()
    keys: Set[str] = set()
    urls: Set[str] = set()
    for opp_key, url, company, title in rows:
        if opp_key:
            keys.add(opp_key)
        keys.add(make_opportunity_key(company, title, url))
        nu = normalize_job_url(url)
        if nu:
            urls.add(nu)
    return keys, urls


def _get_previously_discovered_keys(
    db: Session,
    *,
    user_id: Optional[int] = None,
    institution_id: Optional[int] = None,
) -> Set[str]:
    q = db.query(DiscoveredOpportunityRecord.opportunity_key)
    if user_id is not None:
        q = q.filter(DiscoveredOpportunityRecord.user_id == user_id)
    if institution_id is not None:
        q = q.filter(DiscoveredOpportunityRecord.institution_id == institution_id)
    rows = q.distinct().all()
    return {r[0] for r in rows if r[0]}


def persist_search_run(
    db: Session,
    *,
    query: str,
    conversation_id: Optional[str],
    run_id: Optional[str],
    search_data: Dict[str, Any],
    duration_ms: Optional[float] = None,
    user_id: Optional[int] = None,
    institution_id: Optional[int] = None,
) -> Tuple[Optional[JobSearchRunRecord], List[Dict[str, Any]]]:
    """Persist a live search run and its opportunities, annotating discovery_status.

    Returns (JobSearchRunRecord, annotated_jobs). Does not commit the outer transaction
    if the caller manages atomic commits; uses flush() cleanly.
    """
    jobs = search_data.get("jobs")
    if not isinstance(jobs, list):
        return None, []

    saved_keys, saved_urls = _get_saved_keys_and_urls(
        db, user_id=user_id, institution_id=institution_id
    )
    prior_keys = _get_previously_discovered_keys(
        db, user_id=user_id, institution_id=institution_id
    )

    now = datetime.now(timezone.utc)
    raw_checked = search_data.get("checked_at")
    retrieved_dt = now
    if isinstance(raw_checked, str):
        try:
            retrieved_dt = datetime.fromisoformat(raw_checked.replace("Z", "+00:00"))
        except ValueError:
            retrieved_dt = now

    dups_removed = int(search_data.get("duplicates_removed") or 0)
    filtered_exp = int(search_data.get("filtered_out_experienced_count") or 0)
    filtered_non_sw = int(search_data.get("filtered_out_non_software_count") or 0)
    relevant_count = len(jobs)
    unique_count = relevant_count + filtered_exp + filtered_non_sw
    total_retrieved = unique_count + dups_removed

    search_run = JobSearchRunRecord(
        user_id=user_id,
        institution_id=institution_id,
        search_id=str(uuid4()),
        conversation_id=conversation_id,
        run_id=run_id,
        query=query or str(search_data.get("keywords") or "Job search"),
        filters={
            "keywords": search_data.get("keywords"),
            "location": search_data.get("location"),
            "page": search_data.get("page"),
        },
        provider=str(search_data.get("source_provider") or "Jooble"),
        total_retrieved=total_retrieved,
        unique_count=unique_count,
        relevant_count=relevant_count,
        duration_ms=duration_ms,
        created_at=retrieved_dt,
    )
    db.add(search_run)
    db.flush()

    annotated_jobs: List[Dict[str, Any]] = []
    for raw_job in jobs:
        if not isinstance(raw_job, dict):
            continue
        job = (
            raw_job
            if "work_mode" in raw_job and "compensation_type" in raw_job
            else enrich_job_dict(raw_job)
        )
        title = str(job.get("title") or "Untitled")[:255]
        company = (str(job.get("company"))[:255]) if job.get("company") else None
        url = job.get("url")
        opp_key = make_opportunity_key(company, title, url)
        norm_url = normalize_job_url(url)

        is_saved = opp_key in saved_keys or (norm_url is not None and norm_url in saved_urls)
        if is_saved:
            status_label = "saved"
        elif opp_key in prior_keys:
            status_label = "previously_discovered"
        else:
            status_label = "new"

        annotated = dict(job)
        annotated["opportunity_key"] = opp_key
        annotated["discovery_status"] = status_label
        annotated["is_saved"] = is_saved
        annotated_jobs.append(annotated)

        record = DiscoveredOpportunityRecord(
            user_id=user_id,
            institution_id=institution_id,
            search_run_pk=search_run.id,
            opportunity_key=opp_key,
            conversation_id=conversation_id,
            title=title,
            company=company,
            location=(str(job.get("location"))[:255]) if job.get("location") else None,
            work_mode=str(job.get("work_mode") or "Not specified")[:40],
            role_type=str(job.get("role_type") or "Not specified")[:40],
            experience_level=str(job.get("experience_level") or "unknown")[:40],
            experience_requirement=str(job.get("experience_requirement") or "Experience not specified")[:120],
            salary=(str(job.get("salary"))[:255]) if job.get("salary") else None,
            compensation_type=str(job.get("compensation_type") or "unknown")[:40],
            compensation_period=str(job.get("compensation_period") or "unknown")[:40],
            monthly_inr_max=job.get("monthly_inr_max"),
            annual_inr_max=job.get("annual_inr_max"),
            compensation_display=str(job.get("compensation_display") or "Not disclosed")[:255],
            technologies=list(job.get("technologies") or []),
            description=job.get("description"),
            eligibility_evidence={
                "eligibility_verified": bool(job.get("eligibility_verified")),
                "graduation_year_eligibility": job.get("graduation_year_eligibility") or "Not specified",
                "branch_cgpa_eligibility": job.get("branch_cgpa_eligibility") or "Not specified (Unverified)",
            },
            link_status=str(job.get("link_status") or "valid")[:40],
            relevance_score=job.get("relevance_score"),
            source=(str(job.get("source"))[:120]) if job.get("source") else None,
            provider=(str(job.get("provider") or search_run.provider)[:120]),
            opportunity_type="OFF_CAMPUS",
            url=url,
            posted_at=(str(job.get("updated_at"))[:64]) if job.get("updated_at") else None,
            retrieved_at=retrieved_dt,
        )
        db.add(record)

    return search_run, annotated_jobs


def serialize_discovered_record(
    row: DiscoveredOpportunityRecord,
    *,
    is_saved: bool = False,
) -> Dict[str, Any]:
    """Serialize a DiscoveredOpportunityRecord into a rich frontend-compatible job dict."""
    elig = row.eligibility_evidence or {}
    return {
        "id": row.id,
        "opportunity_key": row.opportunity_key,
        "conversation_id": row.conversation_id,
        "title": row.title,
        "company": row.company,
        "location": row.location,
        "work_mode": row.work_mode,
        "role_type": row.role_type,
        "employment_type": row.role_type if row.role_type != "Not specified" else None,
        "experience_level": row.experience_level,
        "experience_requirement": row.experience_requirement,
        "salary": row.salary,
        "compensation_type": row.compensation_type,
        "compensation_period": row.compensation_period,
        "monthly_inr_max": row.monthly_inr_max,
        "annual_inr_max": row.annual_inr_max,
        "compensation_display": row.compensation_display,
        "technologies": list(row.technologies or []),
        "description": row.description,
        "graduation_year_eligibility": elig.get("graduation_year_eligibility", "Not specified"),
        "branch_cgpa_eligibility": elig.get("branch_cgpa_eligibility", "Not specified (Unverified)"),
        "eligibility_verified": bool(elig.get("eligibility_verified")),
        "link_status": row.link_status,
        "relevance_score": row.relevance_score,
        "source": row.source,
        "provider": row.provider,
        "opportunity_type": getattr(row, "opportunity_type", None) or "OFF_CAMPUS",
        "url": row.url,
        "updated_at": row.posted_at,
        "retrieved_at": row.retrieved_at.isoformat() if row.retrieved_at else None,
        "is_live_result": True,
        "is_historical": True,
        "is_saved": is_saved,
        "discovery_status": "saved" if is_saved else "previously_discovered",
    }


def list_search_runs(
    db: Session,
    *,
    user_id: Optional[int] = None,
    institution_id: Optional[int] = None,
    keyword: Optional[str] = None,
    location: Optional[str] = None,
    days_ago: Optional[int] = None,
    page: int = 1,
    page_size: int = 20,
) -> Dict[str, Any]:
    """Return paginated persistent search runs scoped to the authenticated user."""
    query = db.query(JobSearchRunRecord)
    if user_id is not None:
        query = query.filter(JobSearchRunRecord.user_id == user_id)
    if institution_id is not None:
        query = query.filter(JobSearchRunRecord.institution_id == institution_id)
    if keyword and keyword.strip():
        pat = f"%{keyword.strip()}%"
        query = query.filter(JobSearchRunRecord.query.ilike(pat))
    if days_ago is not None and days_ago >= 0:
        since = datetime.now(timezone.utc) - timedelta(days=days_ago)
        query = query.filter(JobSearchRunRecord.created_at >= since)

    rows = query.order_by(JobSearchRunRecord.created_at.desc()).all()
    if location and location.strip():
        loc_q = location.strip().lower()
        rows = [
            r
            for r in rows
            if loc_q in str((r.filters or {}).get("location") or "").lower()
            or loc_q in (r.query or "").lower()
        ]

    total = len(rows)
    start = (max(page, 1) - 1) * page_size
    page_rows = rows[start : start + page_size]

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max((total + page_size - 1) // page_size, 1),
        "items": [
            {
                "id": r.id,
                "search_id": r.search_id,
                "conversation_id": r.conversation_id,
                "run_id": r.run_id,
                "query": r.query,
                "filters": r.filters or {},
                "provider": r.provider,
                "total_retrieved": r.total_retrieved,
                "unique_count": r.unique_count,
                "relevant_count": r.relevant_count,
                "duration_ms": r.duration_ms,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in page_rows
        ],
    }


def query_discovered_opportunities(
    db: Session,
    *,
    user_id: Optional[int] = None,
    institution_id: Optional[int] = None,
    keyword: Optional[str] = None,
    company: Optional[str] = None,
    location: Optional[str] = None,
    role_type: Optional[str] = None,
    work_mode: Optional[str] = None,
    min_stipend_inr: Optional[int] = None,
    disclosed_only: bool = False,
    days_ago: Optional[int] = None,
    yesterday_only: bool = False,
    conversation_id: Optional[str] = None,
    exclude_conversation_id: Optional[str] = None,
    search_id: Optional[str] = None,
    sort_by: str = "newest",
    page: int = 1,
    page_size: int = 20,
) -> Dict[str, Any]:
    """Query, deduplicate, filter, sort, and paginate historical opportunities scoped per user."""
    query = db.query(DiscoveredOpportunityRecord)
    if user_id is not None:
        query = query.filter(DiscoveredOpportunityRecord.user_id == user_id)
    if institution_id is not None:
        query = query.filter(DiscoveredOpportunityRecord.institution_id == institution_id)

    if search_id and search_id.strip():
        run_q = db.query(JobSearchRunRecord).filter(
            JobSearchRunRecord.search_id == search_id.strip()
        )
        if user_id is not None:
            run_q = run_q.filter(JobSearchRunRecord.user_id == user_id)
        if institution_id is not None:
            run_q = run_q.filter(JobSearchRunRecord.institution_id == institution_id)
        run_rec = run_q.first()
        if run_rec is None:
            return {
                "total": 0,
                "page": page,
                "page_size": page_size,
                "total_pages": 1,
                "items": [],
            }
        query = query.filter(DiscoveredOpportunityRecord.search_run_pk == run_rec.id)

    if conversation_id:
        query = query.filter(DiscoveredOpportunityRecord.conversation_id == conversation_id)
    if exclude_conversation_id:
        query = query.filter(
            (DiscoveredOpportunityRecord.conversation_id != exclude_conversation_id)
            | (DiscoveredOpportunityRecord.conversation_id.is_(None))
        )
    if company and company.strip():
        query = query.filter(DiscoveredOpportunityRecord.company.ilike(f"%{company.strip()}%"))
    if location and location.strip():
        loc_pat = f"%{location.strip()}%"
        query = query.filter(
            DiscoveredOpportunityRecord.location.ilike(loc_pat)
            | DiscoveredOpportunityRecord.work_mode.ilike(loc_pat)
        )
    if role_type and role_type.strip():
        query = query.filter(DiscoveredOpportunityRecord.role_type.ilike(f"%{role_type.strip()}%"))
    if work_mode and work_mode.strip():
        query = query.filter(DiscoveredOpportunityRecord.work_mode.ilike(f"%{work_mode.strip()}%"))

    now = datetime.now(timezone.utc)
    if yesterday_only:
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        yesterday_start = today_start - timedelta(days=1)
        query = query.filter(
            DiscoveredOpportunityRecord.retrieved_at >= yesterday_start,
            DiscoveredOpportunityRecord.retrieved_at < today_start,
        )
    elif days_ago is not None and days_ago >= 0:
        since = now - timedelta(days=days_ago)
        query = query.filter(DiscoveredOpportunityRecord.retrieved_at >= since)

    rows = query.order_by(
        DiscoveredOpportunityRecord.retrieved_at.desc(),
        DiscoveredOpportunityRecord.id.asc(),
    ).all()

    saved_keys, saved_urls = _get_saved_keys_and_urls(
        db, user_id=user_id, institution_id=institution_id
    )
    kw_lower = keyword.strip().lower() if keyword and keyword.strip() else None

    seen_keys: Set[str] = set()
    items: List[Dict[str, Any]] = []
    for row in rows:
        if row.opportunity_key in seen_keys:
            continue
        if kw_lower:
            haystack = " ".join(
                [
                    (row.title or "").lower(),
                    (row.company or "").lower(),
                    (row.location or "").lower(),
                    (row.description or "").lower(),
                    " ".join(str(t).lower() for t in (row.technologies or [])),
                ]
            )
            if kw_lower not in haystack:
                continue
        if disclosed_only and row.compensation_type == "unknown":
            continue
        if min_stipend_inr is not None:
            if (
                row.compensation_type not in ("stipend", "monthly_salary")
                or row.monthly_inr_max is None
                or float(row.monthly_inr_max) < min_stipend_inr
            ):
                continue

        seen_keys.add(row.opportunity_key)
        norm_url = normalize_job_url(row.url)
        is_saved = row.opportunity_key in saved_keys or (norm_url is not None and norm_url in saved_urls)
        items.append(serialize_discovered_record(row, is_saved=is_saved))

    if sort_by == "relevance":
        items.sort(key=lambda x: -(x.get("relevance_score") or 0.0))
    elif sort_by == "compensation":
        items.sort(key=lambda x: -(x.get("monthly_inr_max") or -1.0))

    total = len(items)
    start = (max(page, 1) - 1) * page_size
    page_items = items[start : start + page_size]

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max((total + page_size - 1) // page_size, 1),
        "items": page_items,
    }
