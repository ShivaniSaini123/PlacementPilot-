"""Unified Personalized Opportunities Intelligence service.

Combines:
1. Off-campus internet-discovered jobs (Jooble, Remotive, and any configured provider)
   persisted in `discovered_opportunities` and `saved_opportunities`.
2. College placement opportunities and recruitment notices uploaded by Placement Officers
   (and private student notices) persisted in `placement_notices`.

All eligibility evaluations reuse `app.tools.eligibility_engine` and
`app.services.notice_eligibility` deterministically without fabricating criteria or scores.
"""

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from app.api.deps import AuthContext
from app.database.notice_models import PlacementNoticeRecord
from app.database.placement_models import (
    ApplicationRecord,
    DiscoveredOpportunityRecord,
    SavedOpportunityRecord,
    StudentProfileRecord,
)
from app.services.notice_eligibility import (
    evaluate_notice_against_profile,
    get_visible_notices_query,
)
from app.services.search_history import make_opportunity_key
from app.tools.eligibility_engine import (
    evaluate_branch_rule,
    evaluate_comprehensive_eligibility,
    normalize_branch_name,
)
from app.tools.job_enrichment import (
    assess_job_link_and_freshness,
    enrich_job_dict,
    normalize_job_url,
)

VERDICT_LABELS: Dict[str, str] = {
    "eligible": "ELIGIBLE",
    "conditionally_eligible": "CONDITIONALLY ELIGIBLE",
    "needs_clarification": "NEEDS CLARIFICATION",
    "unknown": "UNKNOWN",
    "not_eligible": "NOT ELIGIBLE",
}

VERDICT_PRIORITY: Dict[str, int] = {
    "eligible": 0,
    "conditionally_eligible": 1,
    "needs_clarification": 2,
    "unknown": 3,
    "not_eligible": 4,
}

OPPORTUNITY_TYPE_LABELS: Dict[str, str] = {
    "ON_CAMPUS": "ON-CAMPUS",
    "POOL_CAMPUS": "POOL-CAMPUS",
    "OFF_CAMPUS": "OFF-CAMPUS",
    "UNKNOWN": "UNKNOWN",
}

_EXP_YEARS_NUM_RE = re.compile(r"\b(\d{1,2})\+?\s*(?:years?|yrs?)\b", re.IGNORECASE)
_YEAR_RE = re.compile(r"\b(202[5-9]|203[0-5])\b")


def _norm_text(val: Optional[str]) -> str:
    return " ".join((val or "").strip().lower().split())


def _dedup_identity_key(company: Optional[str], title: str) -> str:
    """Canonical company + title deduplication key across providers."""
    c = re.sub(r"[^a-z0-9]+", " ", (company or "").lower()).strip()
    t = re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()
    return f"{c}|{t}"


def _field_val(section: Dict[str, Any], key: str) -> Any:
    item = section.get(key)
    if isinstance(item, dict):
        return item.get("value")
    return item


def _field_status(section: Dict[str, Any], key: str) -> str:
    item = section.get(key)
    if isinstance(item, dict):
        return str(item.get("status") or "Missing")
    return "Missing"


def _parse_iso_dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _is_deadline_expired(deadline_iso: Optional[str], now: datetime) -> bool:
    if not deadline_iso:
        return False
    raw = str(deadline_iso).strip()[:10]
    if re.match(r"^\d{4}-\d{2}-\d{2}$", raw):
        return raw < now.date().isoformat()
    dt = _parse_iso_dt(deadline_iso)
    return bool(dt and dt < now)


def _extract_reasons_from_notice_eval(ev: Dict[str, Any]) -> List[str]:
    reasons: List[str] = []
    for row in ev.get("checked_criteria") or []:
        res = row.get("result")
        expl = row.get("explanation")
        if res == "Failed" and expl:
            reasons.append(f"Not eligible: {expl}")
        elif res == "Passed" and expl:
            reasons.append(f"Eligible: {expl}")
        elif res == "Conflicting" and expl:
            reasons.append(f"Needs clarification: {expl}")
    for m in ev.get("missing_criteria") or []:
        m_str = str(m).strip()
        if not m_str:
            continue
        if m_str.startswith(("Needs ", "Not eligible:", "Eligible:")):
            reasons.append(m_str)
        else:
            reasons.append(f"Needs clarification: {m_str}")
    if not reasons and ev.get("explanation"):
        reasons.append(str(ev["explanation"]))
    return list(dict.fromkeys(reasons))[:8]


def evaluate_external_opportunity_against_profile(
    *,
    title: str,
    company: Optional[str],
    experience_level: str,
    experience_requirement: str,
    grad_year_text: Optional[str],
    eligibility_criteria: Optional[Dict[str, Any]],
    criteria_source: Optional[str],
    profile: Optional[StudentProfileRecord],
) -> Dict[str, Any]:
    """Deterministically evaluate an internet-discovered or saved opportunity against a student profile.

    Never invents eligibility criteria and never treats missing information as eligible.
    """
    if profile is None:
        return {
            "verdict": "unknown",
            "label": VERDICT_LABELS["unknown"],
            "explanation": "Save your student academic profile to evaluate eligibility against this opportunity.",
            "reasons": ["Needs profile update: Complete your academic profile to check eligibility."],
            "checked_criteria": [],
            "missing_criteria": ["Student profile is not completed yet."],
            "conflicts": [],
        }

    # Case A: Opportunity carries structured verified eligibility_criteria
    if isinstance(eligibility_criteria, dict) and eligibility_criteria:
        raw_years = eligibility_criteria.get("eligible_graduation_years")
        req_years = [int(y) for y in raw_years] if isinstance(raw_years, list) and raw_years else None
        raw_cgpa = eligibility_criteria.get("min_cgpa")
        req_cgpa = float(raw_cgpa) if raw_cgpa is not None else None
        raw_bl = eligibility_criteria.get("max_active_backlogs")
        req_bl = int(raw_bl) if raw_bl is not None else None
        raw_hbl = eligibility_criteria.get("max_historical_backlogs")
        req_hbl = int(raw_hbl) if raw_hbl is not None else None
        raw_c10 = eligibility_criteria.get("min_class_10_percentage")
        req_c10 = float(raw_c10) if raw_c10 is not None else None
        raw_c12 = eligibility_criteria.get("min_class_12_percentage")
        req_c12 = float(raw_c12) if raw_c12 is not None else None
        raw_gap = eligibility_criteria.get("max_education_gap_years")
        req_gap = int(raw_gap) if raw_gap is not None else None

        res = evaluate_comprehensive_eligibility(
            student_branch=profile.branch or "",
            student_cgpa=profile.cgpa,
            student_grading_scale=getattr(profile, "grading_scale", None) or "10.0",
            active_backlogs=profile.active_backlogs,
            student_historical_backlogs=getattr(profile, "historical_backlogs", None),
            student_class_10_percentage=getattr(profile, "class_10_percentage", None),
            student_class_12_percentage=getattr(profile, "class_12_percentage", None),
            student_education_gap_years=getattr(profile, "education_gap_years", None),
            student_degree=profile.degree,
            student_graduation_year=profile.graduation_year,
            required_min_cgpa=req_cgpa,
            required_grading_scale=eligibility_criteria.get("cgpa_scale") or "10.0",
            required_min_percentage=eligibility_criteria.get("min_percentage"),
            eligible_branches=eligibility_criteria.get("eligible_branches"),
            excluded_branches=eligibility_criteria.get("excluded_branches"),
            all_engineering_branches=bool(eligibility_criteria.get("all_engineering_branches")),
            circuital_only=bool(eligibility_criteria.get("circuital_only")),
            max_allowed_backlogs=req_bl,
            max_historical_backlogs=req_hbl,
            min_class_10_percentage=req_c10,
            min_class_12_percentage=req_c12,
            max_education_gap_years=req_gap,
            eligible_degrees=eligibility_criteria.get("eligible_degrees"),
            eligible_graduation_years=req_years,
            additional_conditions=eligibility_criteria.get("additional_conditions"),
            criteria_source=criteria_source or f"External listing: {company or title}",
        )
        verdict = res["verdict"]
        missing_info = list(res.get("missing_information") or [])
        if verdict == "conditionally_eligible" and missing_info and not res.get("unconfirmed_conditions"):
            verdict = "needs_clarification"

        reasons: List[str] = []
        for r in res.get("rejection_reasons") or []:
            reasons.append(f"Not eligible: {r}")
        for c in res.get("checked_conditions") or []:
            if c.get("passed"):
                reasons.append(f"Eligible: {c['explanation']}")
        for m in missing_info:
            reasons.append(m if m.startswith("Needs ") else f"Needs clarification: {m}")
        for uc in res.get("unconfirmed_conditions") or []:
            reasons.append(f"Condition to confirm: {uc}")

        return {
            "verdict": verdict,
            "label": VERDICT_LABELS.get(verdict, "UNKNOWN"),
            "explanation": res["summary"],
            "reasons": list(dict.fromkeys(reasons))[:8],
            "checked_criteria": [
                {
                    "criterion": c["rule"].replace("_", " ").title(),
                    "requirement": c["required_value"],
                    "student_value": c["student_value"],
                    "result": "Passed" if c["passed"] else "Failed",
                    "explanation": c["explanation"],
                }
                for c in (res.get("checked_conditions") or [])
            ],
            "missing_criteria": missing_info,
            "conflicts": [],
        }

    # Case B: Unverified external listing — check only explicit mandatory incompatibilities
    # (e.g., clearly senior/experienced roles requiring >= 2 years or explicit non-matching batch)
    checked_criteria: List[Dict[str, Any]] = []
    reasons_b: List[str] = []
    missing_b: List[str] = [
        "External listing does not publish verified CGPA, branch, or backlog criteria."
    ]

    # Check explicit senior experience requirement for campus students
    if experience_level == "experienced":
        m_yrs = _EXP_YEARS_NUM_RE.search(experience_requirement or "")
        req_yrs = float(m_yrs.group(1)) if m_yrs else 3.0
        exp_res = evaluate_comprehensive_eligibility(
            student_branch=profile.branch or "",
            student_experience_years=0.0,
            max_required_experience_years=req_yrs,
            criteria_source=f"External listing: {company or title}",
        )
        for c in exp_res.get("checked_conditions") or []:
            checked_criteria.append(
                {
                    "criterion": "Experience",
                    "requirement": c["required_value"],
                    "student_value": c["student_value"],
                    "result": "Passed" if c["passed"] else "Failed",
                    "explanation": c["explanation"],
                }
            )
            if not c["passed"]:
                reasons_b.append(f"Not eligible: {c['explanation']}")
        if reasons_b:
            return {
                "verdict": "not_eligible",
                "label": VERDICT_LABELS["not_eligible"],
                "explanation": reasons_b[0],
                "reasons": reasons_b,
                "checked_criteria": checked_criteria,
                "missing_criteria": missing_b,
                "conflicts": [],
            }

    # Check explicitly mentioned graduation batch on external listing
    mentioned_years = sorted({int(y) for y in _YEAR_RE.findall(grad_year_text or "")})
    if mentioned_years and profile.graduation_year is not None:
        yr_match = profile.graduation_year in mentioned_years
        years_str = ", ".join(str(y) for y in mentioned_years)
        checked_criteria.append(
            {
                "criterion": "Graduation year",
                "requirement": years_str,
                "student_value": str(profile.graduation_year),
                "result": "Passed" if yr_match else "Failed",
                "explanation": (
                    f"Student graduation year ({profile.graduation_year}) matches listing batch ({years_str})."
                    if yr_match
                    else f"Listing specifies batch {years_str}, while student graduation year is {profile.graduation_year}."
                ),
            }
        )
        if not yr_match:
            msg = f"Not eligible: Listing targets {years_str} batch; student graduation year is {profile.graduation_year}."
            return {
                "verdict": "not_eligible",
                "label": VERDICT_LABELS["not_eligible"],
                "explanation": msg,
                "reasons": [msg],
                "checked_criteria": checked_criteria,
                "missing_criteria": missing_b,
                "conflicts": [],
            }
        reasons_b.append(f"Eligible: Batch {profile.graduation_year} matches listing ({years_str}).")
        reasons_b.append(
            "Needs clarification: Branch, CGPA, and backlog criteria are not disclosed on this external listing."
        )
        return {
            "verdict": "needs_clarification",
            "label": VERDICT_LABELS["needs_clarification"],
            "explanation": "Graduation batch matches, but branch, CGPA, and backlog criteria are unverified on this external listing.",
            "reasons": reasons_b,
            "checked_criteria": checked_criteria,
            "missing_criteria": missing_b,
            "conflicts": [],
        }

    reasons_b.append(
        "Eligibility unverified: External job listing does not disclose structured branch, CGPA, or backlog criteria — verify on the source portal."
    )
    return {
        "verdict": "unknown",
        "label": VERDICT_LABELS["unknown"],
        "explanation": "Insufficient verified eligibility criteria on this off-campus listing; check the official application link.",
        "reasons": reasons_b,
        "checked_criteria": checked_criteria,
        "missing_criteria": missing_b,
        "conflicts": [],
    }


def _build_notice_opportunity(
    notice: PlacementNoticeRecord,
    *,
    profile: Optional[StudentProfileRecord],
    saved_by_key: Dict[str, SavedOpportunityRecord],
    apps_by_notice: Dict[int, ApplicationRecord],
    apps_by_company_title: Dict[str, ApplicationRecord],
    now: datetime,
) -> Dict[str, Any]:
    sd = notice.structured_data or {}
    comp_sec = sd.get("company") or {}
    opp_sec = sd.get("opportunity") or {}
    elig_sec = sd.get("eligibility") or {}
    pay_sec = sd.get("compensation") or {}
    rec_sec = sd.get("recruitment") or {}

    company = notice.company_name or _field_val(comp_sec, "company_name") or "Campus Recruiter"
    role = notice.role_title or _field_val(opp_sec, "role_title") or notice.title
    opp_type = (getattr(notice, "opportunity_type", None) or _field_val(opp_sec, "opportunity_type") or "UNKNOWN").upper()
    if opp_type not in OPPORTUNITY_TYPE_LABELS:
        opp_type = "UNKNOWN"
    opp_type_status = _field_status(opp_sec, "opportunity_type")

    location = _field_val(opp_sec, "work_location") or "Not specified"
    work_mode = _field_val(opp_sec, "work_mode") or "Not specified"
    emp_type = _field_val(opp_sec, "employment_type") or "Not specified"
    role_type = (
        "Internship"
        if "intern" in str(emp_type).lower() or "intern" in str(role).lower()
        else ("Full-Time" if "full" in str(emp_type).lower() or "fte" in str(emp_type).lower() else str(emp_type))
    )

    stipend_val = _field_val(pay_sec, "monthly_stipend_inr")
    ctc_val = _field_val(pay_sec, "annual_ctc_lpa")
    ctc_min_val = _field_val(pay_sec, "annual_ctc_min_lpa")
    ctc_max_val = _field_val(pay_sec, "annual_ctc_max_lpa")
    base_val = _field_val(pay_sec, "base_salary_lpa")
    pkg_summary = _field_val(pay_sec, "package_summary")
    role_titles_raw = _field_val(opp_sec, "role_titles")
    role_titles_list = (
        [str(r).strip() for r in role_titles_raw if str(r).strip()]
        if isinstance(role_titles_raw, list) and role_titles_raw
        else ([str(role)] if role else [])
    )

    comp_parts: List[str] = []
    if stipend_val is not None:
        comp_parts.append(f"₹{int(float(stipend_val)):,}/month Stipend")
    if (
        ctc_min_val is not None
        and ctc_max_val is not None
        and float(ctc_min_val) < float(ctc_max_val)
    ):
        comp_parts.append(f"₹{float(ctc_min_val):g}–{float(ctc_max_val):g} LPA CTC")
    elif ctc_val is not None:
        comp_parts.append(f"₹{float(ctc_val):g} LPA CTC")
    if base_val is not None and ctc_val is None and ctc_min_val is None:
        comp_parts.append(f"₹{float(base_val):g} LPA Base")
    comp_display = " · ".join(comp_parts) if comp_parts else (str(pkg_summary) if pkg_summary else "Not disclosed")
    has_ctc = ctc_val is not None or ctc_min_val is not None
    comp_type = (
        "stipend_and_ctc"
        if (stipend_val is not None and has_ctc)
        else ("stipend" if stipend_val is not None else ("annual_ctc" if (has_ctc or base_val is not None) else "unknown"))
    )

    grad_years = _field_val(elig_sec, "graduation_year")
    grad_years_list = [int(y) for y in grad_years] if isinstance(grad_years, list) and grad_years else []
    grad_display = ", ".join(str(y) for y in grad_years_list) if grad_years_list else "Not specified"

    branches = _field_val(elig_sec, "eligible_branches")
    if isinstance(branches, list) and branches:
        branches_display = ", ".join(str(b) for b in branches)
    elif _field_val(elig_sec, "all_engineering_branches"):
        branches_display = "All Engineering Branches"
    elif _field_val(elig_sec, "circuital_only"):
        branches_display = "Circuital Branches"
    else:
        branches_display = "Not specified"

    cgpa_val = _field_val(elig_sec, "cgpa_cutoff")
    cgpa_scale = _field_val(elig_sec, "cgpa_scale") or "10.0"
    deg_pct = _field_val(elig_sec, "min_percentage_cutoff")
    if cgpa_val is not None:
        cgpa_display = f">= {float(cgpa_val):.2f} ({cgpa_scale} scale)"
    elif deg_pct is not None:
        cgpa_display = f">= {float(deg_pct):g}% aggregate"
    else:
        cgpa_display = "Not specified"

    max_bl = _field_val(elig_sec, "max_active_backlogs")
    backlogs_display = (
        "No active backlogs (0)"
        if max_bl == 0
        else (f"<= {int(max_bl)} active backlog(s)" if max_bl is not None else "Not specified")
    )

    deadline_raw = notice.deadline_iso or _field_val(rec_sec, "application_deadline")
    deadline_verified = _field_status(rec_sec, "application_deadline") == "Confirmed" or notice.status == "approved"
    is_expired = _is_deadline_expired(notice.deadline_iso or deadline_raw, now)
    reg_url = _field_val(rec_sec, "registration_link") or _field_val(comp_sec, "company_website")

    # Deterministic eligibility evaluation reusing notice_eligibility + eligibility_engine
    eval_res = evaluate_notice_against_profile(notice, profile)
    verdict = eval_res["verdict"]
    reasons = _extract_reasons_from_notice_eval(eval_res)

    opp_key = make_opportunity_key(company, role, reg_url or f"notice:{notice.notice_id}")
    saved_rec = saved_by_key.get(opp_key)
    app_rec = apps_by_notice.get(notice.id) or apps_by_company_title.get(_dedup_identity_key(company, role))

    doc = notice.document
    source_label = (
        f"Placement Officer Notice ({doc.original_filename})"
        if (doc and doc.original_filename and notice.visibility == "institution_published")
        else (
            "Placement Officer Notice"
            if notice.visibility == "institution_published"
            else "Student Uploaded Notice (Private)"
        )
    )
    published_dt = notice.approved_at or notice.updated_at or notice.created_at

    return {
        "id": f"notice:{notice.notice_id}",
        "opportunity_key": opp_key,
        "origin": "notice",
        "notice_id": notice.notice_id,
        "saved_opportunity_id": saved_rec.id if saved_rec else None,
        "company": company,
        "title": role,
        "role_titles": role_titles_list,
        "notice_title": notice.title,
        "opportunity_type": opp_type,
        "opportunity_type_label": OPPORTUNITY_TYPE_LABELS[opp_type],
        "opportunity_type_status": opp_type_status,
        "needs_type_review": opp_type == "UNKNOWN",
        "visibility": notice.visibility,
        "notice_status": notice.status,
        "location": str(location),
        "work_mode": str(work_mode),
        "role_type": role_type,
        "employment_type": str(emp_type),
        "experience_level": "entry_or_internship",
        "experience_requirement": str(_field_val(elig_sec, "experience_requirements") or "Campus / Entry-Level"),
        "compensation_display": comp_display,
        "compensation_type": comp_type,
        "monthly_stipend_inr": float(stipend_val) if stipend_val is not None else None,
        "annual_ctc_lpa": (
            float(ctc_min_val)
            if ctc_min_val is not None
            else (float(ctc_val) if ctc_val is not None else None)
        ),
        "annual_ctc_min_lpa": float(ctc_min_val) if ctc_min_val is not None else None,
        "annual_ctc_max_lpa": float(ctc_max_val) if ctc_max_val is not None else None,
        "base_salary_lpa": float(base_val) if base_val is not None else None,
        "graduation_years": grad_years_list,
        "graduation_year_display": grad_display,
        "eligible_branches_raw": branches if isinstance(branches, list) else [],
        "all_engineering_branches": bool(_field_val(elig_sec, "all_engineering_branches")),
        "circuital_only": bool(_field_val(elig_sec, "circuital_only")),
        "excluded_branches_raw": _field_val(elig_sec, "excluded_branches") or [],
        "eligible_branches_display": branches_display,
        "min_cgpa_display": cgpa_display,
        "active_backlogs_display": backlogs_display,
        "deadline": str(deadline_raw) if deadline_raw else None,
        "deadline_iso": notice.deadline_iso,
        "deadline_verified": bool(deadline_raw and deadline_verified),
        "is_expired": is_expired,
        "link_status": "expired" if is_expired else ("valid" if reg_url else "unavailable"),
        "link_warning": "Application deadline has passed." if is_expired else None,
        "source": source_label,
        "sources_seen": [source_label],
        "url": reg_url,
        "description": _field_val(opp_sec, "job_description") or _field_val(comp_sec, "company_description"),
        "technologies": [],
        "discovered_at": published_dt.isoformat() if published_dt else None,
        "is_saved": saved_rec is not None,
        "application_id": app_rec.id if app_rec else None,
        "application_status": app_rec.status if app_rec else None,
        "eligibility": {
            "verdict": verdict,
            "label": VERDICT_LABELS.get(verdict, "UNKNOWN"),
            "explanation": eval_res["explanation"],
            "reasons": reasons,
            "checked_criteria": eval_res.get("checked_criteria") or [],
            "missing_criteria": eval_res.get("missing_criteria") or [],
            "conflicts": eval_res.get("conflicts") or [],
        },
        "_sort_dt": published_dt or now,
    }


def _build_discovered_opportunity(
    row: DiscoveredOpportunityRecord,
    *,
    profile: Optional[StudentProfileRecord],
    saved_by_key: Dict[str, SavedOpportunityRecord],
    saved_by_url: Dict[str, SavedOpportunityRecord],
    apps_by_opp_id: Dict[int, ApplicationRecord],
    apps_by_company_title: Dict[str, ApplicationRecord],
    now: datetime,
) -> Dict[str, Any]:
    elig_ev = row.eligibility_evidence or {}
    grad_text = elig_ev.get("graduation_year_eligibility") or "Not specified"
    grad_years_list = sorted({int(y) for y in _YEAR_RE.findall(str(grad_text))})

    link_assess = assess_job_link_and_freshness(
        row.url,
        title=row.title,
        description=row.description,
        updated_at=row.posted_at,
        now=now,
    )
    link_status = row.link_status if row.link_status in ("expired", "broken") else link_assess["link_status"]
    is_expired = link_status == "expired"

    norm_url = normalize_job_url(row.url)
    saved_rec = saved_by_key.get(row.opportunity_key) or (saved_by_url.get(norm_url) if norm_url else None)
    app_rec = (
        (apps_by_opp_id.get(saved_rec.id) if saved_rec else None)
        or apps_by_company_title.get(_dedup_identity_key(row.company, row.title))
    )

    monthly_stipend = (
        float(row.monthly_inr_max)
        if row.monthly_inr_max is not None and row.compensation_type in ("stipend", "monthly_salary")
        else None
    )
    annual_ctc_lpa = (
        round(float(row.annual_inr_max) / 100000.0, 2)
        if row.annual_inr_max is not None and row.compensation_type == "annual_salary"
        else None
    )
    comp_type = (
        "stipend"
        if monthly_stipend is not None
        else ("annual_ctc" if annual_ctc_lpa is not None else "unknown")
    )

    elig = evaluate_external_opportunity_against_profile(
        title=row.title,
        company=row.company,
        experience_level=row.experience_level or "unknown",
        experience_requirement=row.experience_requirement or "Experience not specified",
        grad_year_text=grad_text,
        eligibility_criteria=saved_rec.eligibility_criteria if saved_rec else None,
        criteria_source=saved_rec.criteria_source if saved_rec else (row.provider or row.source),
        profile=profile,
    )

    provider_name = row.provider or row.source or "Internet Job Provider"
    source_display = (
        f"{row.provider} ({row.source})"
        if (row.provider and row.source and row.provider.lower() != row.source.lower())
        else provider_name
    )

    return {
        "id": f"discovered:{row.id}",
        "opportunity_key": row.opportunity_key,
        "origin": "discovered",
        "notice_id": None,
        "saved_opportunity_id": saved_rec.id if saved_rec else None,
        "company": row.company or "Company not listed",
        "title": row.title,
        "opportunity_type": "OFF_CAMPUS",
        "opportunity_type_label": OPPORTUNITY_TYPE_LABELS["OFF_CAMPUS"],
        "opportunity_type_status": "Confirmed",
        "needs_type_review": False,
        "location": row.location or "Not specified",
        "work_mode": row.work_mode or "Not specified",
        "role_type": row.role_type or "Not specified",
        "employment_type": row.role_type or "Not specified",
        "experience_level": row.experience_level or "unknown",
        "experience_requirement": row.experience_requirement or "Experience not specified",
        "compensation_display": row.compensation_display or "Not disclosed",
        "compensation_type": comp_type,
        "monthly_stipend_inr": monthly_stipend,
        "annual_ctc_lpa": annual_ctc_lpa,
        "base_salary_lpa": None,
        "graduation_years": grad_years_list,
        "graduation_year_display": grad_text,
        "eligible_branches_raw": (
            list((saved_rec.eligibility_criteria or {}).get("eligible_branches") or [])
            if saved_rec and isinstance(saved_rec.eligibility_criteria, dict)
            else []
        ),
        "all_engineering_branches": bool(
            saved_rec and isinstance(saved_rec.eligibility_criteria, dict) and saved_rec.eligibility_criteria.get("all_engineering_branches")
        ),
        "circuital_only": bool(
            saved_rec and isinstance(saved_rec.eligibility_criteria, dict) and saved_rec.eligibility_criteria.get("circuital_only")
        ),
        "excluded_branches_raw": [],
        "eligible_branches_display": elig_ev.get("branch_cgpa_eligibility") or "Unknown / Not verified",
        "min_cgpa_display": (
            f">= {float(saved_rec.eligibility_criteria['min_cgpa']):.2f}"
            if (saved_rec and isinstance(saved_rec.eligibility_criteria, dict) and saved_rec.eligibility_criteria.get("min_cgpa") is not None)
            else "Not disclosed"
        ),
        "active_backlogs_display": (
            f"<= {int(saved_rec.eligibility_criteria['max_active_backlogs'])}"
            if (saved_rec and isinstance(saved_rec.eligibility_criteria, dict) and saved_rec.eligibility_criteria.get("max_active_backlogs") is not None)
            else "Not disclosed"
        ),
        "deadline": saved_rec.application_deadline if saved_rec else None,
        "deadline_iso": saved_rec.application_deadline if saved_rec else None,
        "deadline_verified": bool(saved_rec and saved_rec.application_deadline),
        "is_expired": is_expired,
        "link_status": link_status,
        "link_warning": link_assess.get("link_warning"),
        "source": source_display,
        "sources_seen": [provider_name],
        "url": row.url,
        "description": row.description,
        "technologies": list(row.technologies or []),
        "discovered_at": row.retrieved_at.isoformat() if row.retrieved_at else None,
        "posted_at": row.posted_at,
        "is_saved": saved_rec is not None,
        "application_id": app_rec.id if app_rec else None,
        "application_status": app_rec.status if app_rec else None,
        "eligibility": elig,
        "_sort_dt": row.retrieved_at or now,
    }


def _build_saved_only_opportunity(
    row: SavedOpportunityRecord,
    *,
    profile: Optional[StudentProfileRecord],
    apps_by_opp_id: Dict[int, ApplicationRecord],
    apps_by_company_title: Dict[str, ApplicationRecord],
    now: datetime,
) -> Dict[str, Any]:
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
    opp_type = (getattr(row, "opportunity_type", None) or "OFF_CAMPUS").upper()
    if opp_type not in OPPORTUNITY_TYPE_LABELS:
        opp_type = "OFF_CAMPUS"

    grad_text = enriched.get("graduation_year_eligibility") or "Not specified"
    grad_years_list = sorted({int(y) for y in _YEAR_RE.findall(str(grad_text))})
    monthly_stipend = (
        float(enriched["monthly_inr_max"])
        if enriched.get("monthly_inr_max") is not None and enriched.get("compensation_type") in ("stipend", "monthly_salary")
        else None
    )
    annual_ctc_lpa = (
        round(float(enriched["annual_inr_max"]) / 100000.0, 2)
        if enriched.get("annual_inr_max") is not None and enriched.get("compensation_type") == "annual_salary"
        else None
    )
    comp_type = (
        "stipend"
        if monthly_stipend is not None
        else ("annual_ctc" if annual_ctc_lpa is not None else "unknown")
    )

    is_expired = _is_deadline_expired(row.application_deadline, now) or enriched.get("link_status") == "expired"
    app_rec = apps_by_opp_id.get(row.id) or apps_by_company_title.get(_dedup_identity_key(row.company, row.title))

    elig = evaluate_external_opportunity_against_profile(
        title=row.title,
        company=row.company,
        experience_level=enriched.get("experience_level") or "unknown",
        experience_requirement=enriched.get("experience_requirement") or "Experience not specified",
        grad_year_text=grad_text,
        eligibility_criteria=row.eligibility_criteria,
        criteria_source=row.criteria_source or row.source,
        profile=profile,
    )

    ec = row.eligibility_criteria if isinstance(row.eligibility_criteria, dict) else {}
    return {
        "id": f"saved:{row.id}",
        "opportunity_key": row.opportunity_key,
        "origin": "saved",
        "notice_id": None,
        "saved_opportunity_id": row.id,
        "company": row.company,
        "title": row.title,
        "opportunity_type": opp_type,
        "opportunity_type_label": OPPORTUNITY_TYPE_LABELS[opp_type],
        "opportunity_type_status": "Confirmed",
        "needs_type_review": opp_type == "UNKNOWN",
        "location": row.location or "Not specified",
        "work_mode": enriched.get("work_mode") or "Not specified",
        "role_type": enriched.get("role_type") or row.employment_type or "Not specified",
        "employment_type": row.employment_type or enriched.get("role_type") or "Not specified",
        "experience_level": enriched.get("experience_level") or "unknown",
        "experience_requirement": enriched.get("experience_requirement") or "Experience not specified",
        "compensation_display": enriched.get("compensation_display") or row.salary or "Not disclosed",
        "compensation_type": comp_type,
        "monthly_stipend_inr": monthly_stipend,
        "annual_ctc_lpa": annual_ctc_lpa,
        "base_salary_lpa": None,
        "graduation_years": grad_years_list,
        "graduation_year_display": grad_text,
        "eligible_branches_raw": list(ec.get("eligible_branches") or []),
        "all_engineering_branches": bool(ec.get("all_engineering_branches")),
        "circuital_only": bool(ec.get("circuital_only")),
        "excluded_branches_raw": list(ec.get("excluded_branches") or []),
        "eligible_branches_display": (
            ", ".join(ec["eligible_branches"])
            if ec.get("eligible_branches")
            else enriched.get("branch_cgpa_eligibility") or "Unknown / Not verified"
        ),
        "min_cgpa_display": (
            f">= {float(ec['min_cgpa']):.2f}" if ec.get("min_cgpa") is not None else "Not disclosed"
        ),
        "active_backlogs_display": (
            f"<= {int(ec['max_active_backlogs'])}" if ec.get("max_active_backlogs") is not None else "Not disclosed"
        ),
        "deadline": row.application_deadline,
        "deadline_iso": row.application_deadline,
        "deadline_verified": bool(row.application_deadline),
        "is_expired": is_expired,
        "link_status": "expired" if is_expired else enriched.get("link_status", "valid"),
        "link_warning": enriched.get("link_warning"),
        "source": row.source or "Saved Opportunity",
        "sources_seen": [row.source or "Saved Opportunity"],
        "url": row.url,
        "description": row.description,
        "technologies": list(enriched.get("technologies") or []),
        "discovered_at": row.saved_at.isoformat() if row.saved_at else None,
        "is_saved": True,
        "application_id": app_rec.id if app_rec else None,
        "application_status": app_rec.status if app_rec else None,
        "eligibility": elig,
        "_sort_dt": row.saved_at or now,
    }


def _matches_branch_filter(item: Dict[str, Any], branch_query: str) -> bool:
    """Check whether an opportunity accepts or mentions the requested branch."""
    bq = branch_query.strip()
    if not bq:
        return True
    if (
        item.get("eligible_branches_raw")
        or item.get("all_engineering_branches")
        or item.get("circuital_only")
    ):
        passed, _, _ = evaluate_branch_rule(
            bq,
            eligible_branches=item.get("eligible_branches_raw"),
            excluded_branches=item.get("excluded_branches_raw"),
            all_engineering_branches=bool(item.get("all_engineering_branches")),
            circuital_only=bool(item.get("circuital_only")),
        )
        return passed is True
    # Fallback substring match against branch display text (never treats unspecified as matching a specific branch filter)
    norm_q = normalize_branch_name(bq)
    disp = (item.get("eligible_branches_display") or "").lower()
    return norm_q in disp or bq.lower() in disp


def _personalized_sort_key(
    item: Dict[str, Any],
    profile: Optional[StudentProfileRecord],
    now: datetime,
) -> Tuple[int, int, int, float, str]:
    """Deterministic 5-factor personalized ranking (NO fabricated scores):
    1. Eligibility tier (eligible -> conditionally_eligible -> needs_clarification -> unknown -> not_eligible)
    2. Role relevance (internship/entry-level/campus -> unknown -> experienced)
    3. Graduation year compatibility (matches student graduation_year -> unspecified -> mismatch)
    4. Freshness (newest first)
    5. Upcoming application deadline (soonest non-expired deadline first)
    """
    verdict = (item.get("eligibility") or {}).get("verdict", "unknown")
    elig_tier = VERDICT_PRIORITY.get(verdict, 3)

    exp_lvl = item.get("experience_level") or "unknown"
    role_rel = 0 if (item.get("origin") == "notice" or exp_lvl == "entry_or_internship") else (1 if exp_lvl == "unknown" else 2)

    grad_tier = 1
    if profile and profile.graduation_year is not None:
        item_years = item.get("graduation_years") or []
        if item_years:
            grad_tier = 0 if profile.graduation_year in item_years else 2

    sort_dt = item.get("_sort_dt") or now
    if sort_dt.tzinfo is None:
        sort_dt = sort_dt.replace(tzinfo=timezone.utc)
    freshness_key = -sort_dt.timestamp()

    dl = item.get("deadline_iso") or ""
    deadline_key = dl[:10] if (re.match(r"^\d{4}-\d{2}-\d{2}", dl) and not item.get("is_expired")) else "9999-12-31"

    return (elig_tier, role_rel, grad_tier, freshness_key, deadline_key)


def build_unified_opportunities_feed(
    db: Session,
    *,
    auth: AuthContext,
    feed: str = "for_you",
    opportunity_type: Optional[str] = None,
    eligibility: Optional[str] = None,
    keyword: Optional[str] = None,
    branch: Optional[str] = None,
    graduation_year: Optional[int] = None,
    work_mode: Optional[str] = None,
    role_type: Optional[str] = None,
    compensation_type: Optional[str] = None,
    min_stipend_inr: Optional[int] = None,
    min_ctc_lpa: Optional[float] = None,
    location: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
) -> Dict[str, Any]:
    """Assemble, deduplicate, evaluate, filter, rank, and paginate the unified opportunities feed."""
    now = datetime.now(timezone.utc)

    profile = (
        db.query(StudentProfileRecord)
        .filter(StudentProfileRecord.user_id == auth.user_id)
        .first()
    )

    # Saved opportunities & applications strictly scoped to the authenticated student & institution
    saved_rows = (
        db.query(SavedOpportunityRecord)
        .filter(
            SavedOpportunityRecord.user_id == auth.user_id,
            SavedOpportunityRecord.institution_id == auth.institution_id,
        )
        .order_by(SavedOpportunityRecord.saved_at.desc())
        .all()
    )
    saved_by_key: Dict[str, SavedOpportunityRecord] = {}
    saved_by_url: Dict[str, SavedOpportunityRecord] = {}
    for sr in saved_rows:
        saved_by_key[sr.opportunity_key] = sr
        saved_by_key[make_opportunity_key(sr.company, sr.title, sr.url)] = sr
        nu = normalize_job_url(sr.url)
        if nu:
            saved_by_url[nu] = sr

    app_rows = (
        db.query(ApplicationRecord)
        .filter(
            ApplicationRecord.user_id == auth.user_id,
            ApplicationRecord.institution_id == auth.institution_id,
        )
        .order_by(ApplicationRecord.updated_at.desc())
        .all()
    )
    apps_by_notice: Dict[int, ApplicationRecord] = {}
    apps_by_opp_id: Dict[int, ApplicationRecord] = {}
    apps_by_company_title: Dict[str, ApplicationRecord] = {}
    for ar in app_rows:
        if ar.notice_id is not None and ar.notice_id not in apps_by_notice:
            apps_by_notice[ar.notice_id] = ar
        if ar.opportunity_id is not None and ar.opportunity_id not in apps_by_opp_id:
            apps_by_opp_id[ar.opportunity_id] = ar
        ct_key = _dedup_identity_key(ar.company, ar.role)
        if ct_key not in apps_by_company_title:
            apps_by_company_title[ct_key] = ar

    # 1. Tenant-isolated visible notices (approved institution_published + own private_student)
    notices = (
        get_visible_notices_query(
            db,
            user_id=auth.user_id,
            institution_id=auth.institution_id,
            is_officer=auth.is_officer,
        )
        .order_by(PlacementNoticeRecord.updated_at.desc())
        .all()
    )

    # 2. Persisted internet-discovered opportunities scoped to this student & institution
    discovered_rows = (
        db.query(DiscoveredOpportunityRecord)
        .filter(
            DiscoveredOpportunityRecord.user_id == auth.user_id,
            DiscoveredOpportunityRecord.institution_id == auth.institution_id,
        )
        .order_by(DiscoveredOpportunityRecord.retrieved_at.desc(), DiscoveredOpportunityRecord.id.desc())
        .all()
    )

    unified_items: List[Dict[str, Any]] = []
    seen_external_by_key: Dict[str, Dict[str, Any]] = {}
    seen_external_by_ct: Dict[str, Dict[str, Any]] = {}
    seen_external_by_url: Dict[str, Dict[str, Any]] = {}
    represented_saved_ids = set()

    # Add notices first (richer structured campus evidence takes precedence)
    for notice in notices:
        item = _build_notice_opportunity(
            notice,
            profile=profile,
            saved_by_key=saved_by_key,
            apps_by_notice=apps_by_notice,
            apps_by_company_title=apps_by_company_title,
            now=now,
        )
        if item["saved_opportunity_id"] is not None:
            represented_saved_ids.add(item["saved_opportunity_id"])
        unified_items.append(item)

    # Add deduplicated internet-discovered jobs (merging multi-provider duplicates cleanly)
    duplicates_merged = 0
    for row in discovered_rows:
        item = _build_discovered_opportunity(
            row,
            profile=profile,
            saved_by_key=saved_by_key,
            saved_by_url=saved_by_url,
            apps_by_opp_id=apps_by_opp_id,
            apps_by_company_title=apps_by_company_title,
            now=now,
        )
        norm_url = normalize_job_url(item.get("url"))
        ct_key = _dedup_identity_key(item.get("company"), item.get("title") or "")

        existing = (
            seen_external_by_key.get(item["opportunity_key"])
            or (seen_external_by_url.get(norm_url) if norm_url else None)
            or (seen_external_by_ct.get(ct_key) if ct_key and not ct_key.startswith("|") else None)
        )
        if existing is not None:
            duplicates_merged += 1
            for src in item["sources_seen"]:
                if src not in existing["sources_seen"]:
                    existing["sources_seen"].append(src)
            if item["is_saved"] and not existing["is_saved"]:
                existing["is_saved"] = True
                existing["saved_opportunity_id"] = item["saved_opportunity_id"]
            if item["application_status"] and not existing["application_status"]:
                existing["application_id"] = item["application_id"]
                existing["application_status"] = item["application_status"]
            continue

        if item["saved_opportunity_id"] is not None:
            represented_saved_ids.add(item["saved_opportunity_id"])
        seen_external_by_key[item["opportunity_key"]] = item
        if norm_url:
            seen_external_by_url[norm_url] = item
        if ct_key and not ct_key.startswith("|"):
            seen_external_by_ct[ct_key] = item
        unified_items.append(item)

    # Include any permanently saved opportunities not already covered by notices or discovered records
    for sr in saved_rows:
        if sr.id in represented_saved_ids:
            continue
        item = _build_saved_only_opportunity(
            sr,
            profile=profile,
            apps_by_opp_id=apps_by_opp_id,
            apps_by_company_title=apps_by_company_title,
            now=now,
        )
        unified_items.append(item)

    # Aggregate global counts before feed/tab filtering so badges stay informative
    counts = {
        "all": len(unified_items),
        "for_you": 0,
        "on_campus": 0,
        "pool_campus": 0,
        "off_campus": 0,
        "unknown_source": 0,
        "saved": 0,
        "applied": 0,
        "eligible": 0,
        "conditionally_eligible": 0,
        "needs_clarification": 0,
        "unknown_eligibility": 0,
        "not_eligible": 0,
        "expired": 0,
        "duplicates_merged": duplicates_merged,
    }
    for it in unified_items:
        ot = it["opportunity_type"]
        if ot == "ON_CAMPUS":
            counts["on_campus"] += 1
        elif ot == "POOL_CAMPUS":
            counts["pool_campus"] += 1
        elif ot == "OFF_CAMPUS":
            counts["off_campus"] += 1
        else:
            counts["unknown_source"] += 1
        if it["is_saved"]:
            counts["saved"] += 1
        if it["application_status"]:
            counts["applied"] += 1
        if it["is_expired"]:
            counts["expired"] += 1

        v = it["eligibility"]["verdict"]
        if v == "eligible":
            counts["eligible"] += 1
        elif v == "conditionally_eligible":
            counts["conditionally_eligible"] += 1
        elif v == "needs_clarification":
            counts["needs_clarification"] += 1
        elif v == "not_eligible":
            counts["not_eligible"] += 1
        else:
            counts["unknown_eligibility"] += 1

        if v != "not_eligible" and not it["is_expired"]:
            counts["for_you"] += 1

    # Feed selection
    norm_feed = (feed or "for_you").strip().lower()
    excluded_not_eligible_count = 0
    excluded_expired_count = 0

    filtered: List[Dict[str, Any]] = []
    kw_q = _norm_text(keyword)
    loc_q = _norm_text(location)
    wm_q = _norm_text(work_mode)
    rt_q = _norm_text(role_type)
    ot_filter = opportunity_type.strip().upper().replace("-", "_") if opportunity_type and opportunity_type.strip() else None
    elig_filter = eligibility.strip().lower() if eligibility and eligibility.strip() else None
    comp_filter = compensation_type.strip().lower() if compensation_type and compensation_type.strip() else None

    for it in unified_items:
        v = it["eligibility"]["verdict"]
        if norm_feed == "for_you":
            if v == "not_eligible":
                excluded_not_eligible_count += 1
                continue
            if it["is_expired"]:
                excluded_expired_count += 1
                continue
        elif norm_feed == "off_campus" and it["opportunity_type"] != "OFF_CAMPUS":
            continue
        elif norm_feed == "on_campus" and it["opportunity_type"] != "ON_CAMPUS":
            continue
        elif norm_feed == "pool_campus" and it["opportunity_type"] != "POOL_CAMPUS":
            continue
        elif norm_feed == "saved" and not it["is_saved"]:
            continue
        elif norm_feed == "applied" and not it["application_status"]:
            continue

        if ot_filter and it["opportunity_type"] != ot_filter:
            continue
        if elig_filter and v != elig_filter:
            continue
        if loc_q and loc_q not in (it.get("location") or "").lower():
            continue
        if wm_q and wm_q not in (it.get("work_mode") or "").lower():
            continue
        if rt_q and rt_q not in (it.get("role_type") or "").lower():
            continue
        if graduation_year is not None:
            yrs = it.get("graduation_years") or []
            if not yrs or graduation_year not in yrs:
                continue
        if branch and branch.strip() and not _matches_branch_filter(it, branch):
            continue
        if comp_filter:
            ct = it.get("compensation_type")
            if comp_filter == "stipend" and it.get("monthly_stipend_inr") is None:
                continue
            elif comp_filter == "annual_ctc" and it.get("annual_ctc_lpa") is None and it.get("base_salary_lpa") is None:
                continue
            elif comp_filter == "disclosed" and ct == "unknown":
                continue
        if min_stipend_inr is not None:
            ms = it.get("monthly_stipend_inr")
            if ms is None or ms < min_stipend_inr:
                continue
        if min_ctc_lpa is not None:
            # Use guaranteed minimum floor (annual_ctc_min_lpa) when a salary range exists
            ctc = (
                it.get("annual_ctc_min_lpa")
                if it.get("annual_ctc_min_lpa") is not None
                else (
                    it.get("annual_ctc_lpa")
                    if it.get("annual_ctc_lpa") is not None
                    else it.get("base_salary_lpa")
                )
            )
            if ctc is None or ctc < min_ctc_lpa:
                continue
        if kw_q:
            haystack = " ".join(
                [
                    str(it.get("company") or "").lower(),
                    str(it.get("title") or "").lower(),
                    str(it.get("location") or "").lower(),
                    str(it.get("description") or "").lower(),
                    str(it.get("eligible_branches_display") or "").lower(),
                    str(it.get("source") or "").lower(),
                    " ".join(str(t).lower() for t in (it.get("technologies") or [])),
                ]
            )
            if kw_q not in haystack:
                continue

        filtered.append(it)

    # Deterministic 5-factor ranking
    filtered.sort(key=lambda x: _personalized_sort_key(x, profile, now))

    total = len(filtered)
    safe_page = max(page, 1)
    start = (safe_page - 1) * page_size
    page_items = []
    for raw_item in filtered[start : start + page_size]:
        clean = dict(raw_item)
        clean.pop("_sort_dt", None)
        page_items.append(clean)

    return {
        "feed": norm_feed,
        "total": total,
        "page": safe_page,
        "page_size": page_size,
        "total_pages": max((total + page_size - 1) // page_size, 1),
        "counts": counts,
        "excluded_not_eligible_count": excluded_not_eligible_count,
        "excluded_expired_count": excluded_expired_count,
        "profile_summary": (
            {
                "degree": profile.degree,
                "branch": profile.branch,
                "graduation_year": profile.graduation_year,
                "cgpa": profile.cgpa,
                "grading_scale": getattr(profile, "grading_scale", None) or "10.0",
                "active_backlogs": profile.active_backlogs,
                "historical_backlogs": getattr(profile, "historical_backlogs", None),
                "class_10_percentage": getattr(profile, "class_10_percentage", None),
                "class_12_percentage": getattr(profile, "class_12_percentage", None),
                "education_gap_years": getattr(profile, "education_gap_years", None),
            }
            if profile is not None
            else None
        ),
        "items": page_items,
    }
