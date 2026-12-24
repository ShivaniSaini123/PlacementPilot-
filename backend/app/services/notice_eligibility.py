"""Evidence-based eligibility evaluation for placement notices.

Reuses PlacementPilot's existing deterministic eligibility engine in
app.tools.eligibility_engine without duplicating rule logic.
"""

from typing import Any, Dict, List, Optional, Sequence
from uuid import uuid4

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.database.notice_models import (
    NoticeEligibilityEvaluationRecord,
    PlacementNoticeRecord,
)
from app.database.placement_models import StudentProfileRecord
from app.tools.eligibility_engine import evaluate_comprehensive_eligibility


def _field_val(section: Dict[str, Any], key: str) -> Any:
    item = section.get(key)
    if isinstance(item, dict):
        return item.get("value")
    return item


def _field_meta(section: Dict[str, Any], key: str) -> Dict[str, Any]:
    item = section.get(key)
    return item if isinstance(item, dict) else {"value": None, "status": "Missing"}


def _criterion_row(
    *,
    criterion: str,
    requirement: str,
    student_value: str,
    result: str,
    explanation: str,
    meta: Dict[str, Any],
) -> Dict[str, Any]:
    return {
        "criterion": criterion,
        "requirement": requirement,
        "student_value": student_value,
        "result": result,
        "explanation": explanation,
        "source_page": meta.get("page"),
        "source_text": meta.get("source_text"),
        "verification_status": meta.get("status", "Missing"),
    }


def _resolve_active_eligibility_conflicts(
    elig_sec: Dict[str, Any],
    raw_conflicts: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Return unresolved eligibility conflicts, respecting manually Confirmed field reviews."""
    active: List[Dict[str, Any]] = []
    seen_fields = set()
    for conflict in raw_conflicts:
        field_path = str(conflict.get("field") or "")
        if not field_path.startswith("eligibility."):
            continue
        field_key = field_path.split(".", 1)[1]
        meta = elig_sec.get(field_key)
        if isinstance(meta, dict) and meta.get("status") == "Confirmed":
            continue
        active.append(conflict)
        seen_fields.add(field_path)

    for field_key, meta in elig_sec.items():
        field_path = f"eligibility.{field_key}"
        if isinstance(meta, dict) and meta.get("status") == "Conflicting" and field_path not in seen_fields:
            active.append(
                {
                    "field": field_path,
                    "label": field_key.replace("_", " ").title(),
                    "reason": f"Conflicting values detected for {field_key.replace('_', ' ')}.",
                    "sources": [],
                }
            )
    return active


def evaluate_notice_against_profile(
    notice: PlacementNoticeRecord,
    profile: Optional[StudentProfileRecord],
    *,
    override_branch: Optional[str] = None,
) -> Dict[str, Any]:
    """Deterministically evaluate a placement notice against a student profile.

    Returns a rich evidence-backed verdict:
    - eligible
    - not_eligible
    - conditionally_eligible
    - needs_clarification
    - unknown
    """
    structured = notice.structured_data or {}
    elig_sec = structured.get("eligibility") or {}
    conflicts = list(notice.conflicts or [])
    elig_conflicts = _resolve_active_eligibility_conflicts(elig_sec, conflicts)

    if profile is None and not override_branch:
        return {
            "verdict": "unknown",
            "checked_criteria": [],
            "missing_criteria": ["Student profile (CGPA, branch, degree, graduation year, active backlogs) is not set."],
            "conflicts": elig_conflicts,
            "explanation": "Cannot evaluate eligibility because no student profile is saved yet. Save your academic profile first.",
            "notice_version": notice.current_version,
            "profile_key": "default",
            "profile_updated_at": None,
            "profile_snapshot": None,
        }

    student_branch = override_branch or (profile.branch if profile else "")
    student_cgpa = profile.cgpa if profile else None
    student_grading_scale = (getattr(profile, "grading_scale", None) or "10.0") if profile else "10.0"
    student_backlogs = profile.active_backlogs if profile else None
    student_hist_backlogs = getattr(profile, "historical_backlogs", None) if profile else None
    student_class_10 = getattr(profile, "class_10_percentage", None) if profile else None
    student_class_12 = getattr(profile, "class_12_percentage", None) if profile else None
    student_edu_gap = getattr(profile, "education_gap_years", None) if profile else None
    student_degree = profile.degree if profile else None
    student_grad_year = profile.graduation_year if profile else None

    branch_meta = _field_meta(elig_sec, "eligible_branches")
    excl_meta = _field_meta(elig_sec, "excluded_branches")
    all_eng_meta = _field_meta(elig_sec, "all_engineering_branches")
    circ_meta = _field_meta(elig_sec, "circuital_only")
    cgpa_meta = _field_meta(elig_sec, "cgpa_cutoff")
    cgpa_scale_meta = _field_meta(elig_sec, "cgpa_scale")
    deg_pct_meta = _field_meta(elig_sec, "min_percentage_cutoff")
    grad_meta = _field_meta(elig_sec, "graduation_year")
    backlog_meta = _field_meta(elig_sec, "max_active_backlogs")
    hist_backlog_meta = _field_meta(elig_sec, "max_historical_backlogs")
    class_10_meta = _field_meta(elig_sec, "min_class_10_percentage")
    class_12_meta = _field_meta(elig_sec, "min_class_12_percentage")
    edu_gap_meta = _field_meta(elig_sec, "max_education_gap_years")
    degree_meta = _field_meta(elig_sec, "degree_requirements")
    other_cond_meta = _field_meta(elig_sec, "other_conditions")

    branch_conflicting = branch_meta.get("status") == "Conflicting"
    degree_conflicting = degree_meta.get("status") == "Conflicting"
    grad_conflicting = grad_meta.get("status") == "Conflicting"
    cgpa_conflicting = (
        cgpa_meta.get("status") == "Conflicting" or cgpa_scale_meta.get("status") == "Conflicting"
    )
    backlog_conflicting = backlog_meta.get("status") == "Conflicting"

    eligible_branches = (
        branch_meta.get("value")
        if isinstance(branch_meta.get("value"), list) and not branch_conflicting
        else None
    )
    excluded_branches = (
        excl_meta.get("value")
        if isinstance(excl_meta.get("value"), list) and excl_meta.get("status") != "Conflicting"
        else None
    )
    all_eng = bool(all_eng_meta.get("value")) and not branch_conflicting and all_eng_meta.get("status") != "Conflicting"
    circuital_only = bool(circ_meta.get("value")) and not branch_conflicting and circ_meta.get("status") != "Conflicting"

    raw_cgpa = cgpa_meta.get("value")
    req_cgpa = float(raw_cgpa) if raw_cgpa is not None and not cgpa_conflicting else None
    if cgpa_scale_meta.get("status") == "Conflicting":
        req_scale: Optional[str] = "conflicting"
    else:
        raw_req_scale = cgpa_scale_meta.get("value")
        req_scale = str(raw_req_scale) if raw_req_scale is not None else None

    raw_deg_pct = deg_pct_meta.get("value")
    req_deg_pct = float(raw_deg_pct) if raw_deg_pct is not None and deg_pct_meta.get("status") != "Conflicting" else None

    raw_backlogs = backlog_meta.get("value")
    req_backlogs = int(raw_backlogs) if raw_backlogs is not None and not backlog_conflicting else None

    raw_hist_bl = hist_backlog_meta.get("value")
    req_hist_bl = int(raw_hist_bl) if raw_hist_bl is not None and hist_backlog_meta.get("status") != "Conflicting" else None

    raw_c10 = class_10_meta.get("value")
    req_c10 = float(raw_c10) if raw_c10 is not None and class_10_meta.get("status") != "Conflicting" else None

    raw_c12 = class_12_meta.get("value")
    req_c12 = float(raw_c12) if raw_c12 is not None and class_12_meta.get("status") != "Conflicting" else None

    raw_gap = edu_gap_meta.get("value")
    req_gap = int(raw_gap) if raw_gap is not None and edu_gap_meta.get("status") != "Conflicting" else None

    raw_degrees = degree_meta.get("value")
    req_degrees = (
        raw_degrees if isinstance(raw_degrees, list) and raw_degrees and not degree_conflicting else None
    )

    raw_years = grad_meta.get("value")
    req_years = (
        [int(y) for y in raw_years]
        if isinstance(raw_years, list) and raw_years and not grad_conflicting
        else None
    )

    raw_other_conds = other_cond_meta.get("value")
    extra_conds = [
        str(c)
        for c in (raw_other_conds if isinstance(raw_other_conds, list) else [])
        if any(k in str(c).lower() for k in ("bond", "service agreement", "relocat", "shift", "medical", "citizenship"))
    ]

    # Delegate core rule evaluation to the EXISTING branch-agnostic eligibility engine
    engine_res = evaluate_comprehensive_eligibility(
        student_branch=student_branch,
        student_cgpa=student_cgpa,
        student_grading_scale=student_grading_scale,
        active_backlogs=student_backlogs,
        student_historical_backlogs=student_hist_backlogs,
        student_class_10_percentage=student_class_10,
        student_class_12_percentage=student_class_12,
        student_education_gap_years=student_edu_gap,
        student_degree=student_degree,
        student_graduation_year=student_grad_year,
        required_min_cgpa=req_cgpa,
        required_grading_scale=req_scale,
        required_min_percentage=req_deg_pct,
        eligible_branches=eligible_branches,
        excluded_branches=excluded_branches,
        all_engineering_branches=all_eng,
        circuital_only=circuital_only,
        max_allowed_backlogs=req_backlogs,
        max_historical_backlogs=req_hist_bl,
        min_class_10_percentage=req_c10,
        min_class_12_percentage=req_c12,
        max_education_gap_years=req_gap,
        eligible_degrees=req_degrees,
        eligible_graduation_years=req_years,
        additional_conditions=extra_conds,
        criteria_source=f"Notice: {notice.title} (v{notice.current_version})",
    )

    by_rule = {c["rule"]: c for c in engine_res.get("checked_conditions", [])}
    criteria_rows: List[Dict[str, Any]] = []
    missing_core: List[str] = []

    # 1. Branch row
    if branch_conflicting:
        missing_core.append("Conflicting eligible branch rules found in notice.")
        criteria_rows.append(
            _criterion_row(
                criterion="Branch",
                requirement="Conflicting values in notice",
                student_value=student_branch or "Not provided",
                result="Conflicting",
                explanation="Multiple conflicting branch rules were found; human clarification is required.",
                meta=branch_meta,
            )
        )
    elif "eligible_branch" in by_rule:
        c = by_rule["eligible_branch"]
        criteria_rows.append(
            _criterion_row(
                criterion="Branch",
                requirement=c["required_value"],
                student_value=c["student_value"],
                result="Passed" if c["passed"] else "Failed",
                explanation=c["explanation"],
                meta=branch_meta if branch_meta.get("source_text") else (all_eng_meta if all_eng else circ_meta),
            )
        )
    elif all_eng or circuital_only or eligible_branches:
        branch_missing_msgs = [
            m for m in engine_res.get("missing_information", []) if "branch" in m.lower()
        ]
        branch_expl = (
            branch_missing_msgs[0]
            if branch_missing_msgs
            else f"Needs clarification: Student branch '{student_branch or 'Not provided'}' could not be matched conclusively."
        )
        req_branch_label = (
            "All Engineering Branches"
            if all_eng
            else ("Circuital Branches" if circuital_only else ", ".join(eligible_branches or []))
        )
        missing_core.append(branch_expl)
        criteria_rows.append(
            _criterion_row(
                criterion="Branch",
                requirement=req_branch_label,
                student_value=student_branch or "Not provided",
                result="Unknown",
                explanation=branch_expl,
                meta=branch_meta if branch_meta.get("source_text") else (all_eng_meta if all_eng else circ_meta),
            )
        )
    else:
        missing_core.append("Eligible branches not specified in the notice.")
        criteria_rows.append(
            _criterion_row(
                criterion="Branch",
                requirement="Not specified",
                student_value=student_branch or "Not provided",
                result="Unknown",
                explanation="Notice does not specify eligible branches (never inferred from degree alone).",
                meta=branch_meta,
            )
        )

    # 2. Degree row
    if degree_conflicting:
        missing_core.append("Conflicting degree requirements found in notice.")
        criteria_rows.append(
            _criterion_row(
                criterion="Degree",
                requirement="Conflicting values in notice",
                student_value=student_degree or "Not set on profile",
                result="Conflicting",
                explanation="Multiple conflicting degree requirements were found; human clarification is required.",
                meta=degree_meta,
            )
        )
    elif "eligible_degree" in by_rule:
        c = by_rule["eligible_degree"]
        criteria_rows.append(
            _criterion_row(
                criterion="Degree",
                requirement=c["required_value"],
                student_value=c["student_value"],
                result="Passed" if c["passed"] else "Failed",
                explanation=c["explanation"],
                meta=degree_meta,
            )
        )
    elif req_degrees:
        criteria_rows.append(
            _criterion_row(
                criterion="Degree",
                requirement=", ".join(req_degrees),
                student_value="Not set on profile",
                result="Unknown",
                explanation="Notice specifies degree requirements, but your profile degree is not set.",
                meta=degree_meta,
            )
        )

    # 3. Graduation Year row
    if grad_conflicting:
        missing_core.append("Conflicting graduation year rules found in notice.")
        criteria_rows.append(
            _criterion_row(
                criterion="Graduation year",
                requirement="Conflicting values in notice",
                student_value=str(student_grad_year) if student_grad_year else "Not set",
                result="Conflicting",
                explanation="Multiple conflicting graduation years were found; human clarification is required.",
                meta=grad_meta,
            )
        )
    elif "graduation_year" in by_rule:
        c = by_rule["graduation_year"]
        criteria_rows.append(
            _criterion_row(
                criterion="Graduation year",
                requirement=c["required_value"],
                student_value=c["student_value"],
                result="Passed" if c["passed"] else "Failed",
                explanation=c["explanation"],
                meta=grad_meta,
            )
        )
    elif req_years:
        criteria_rows.append(
            _criterion_row(
                criterion="Graduation year",
                requirement=", ".join(str(y) for y in req_years),
                student_value="Not set on profile",
                result="Unknown",
                explanation="Notice specifies graduation batch, but your profile graduation year is not set.",
                meta=grad_meta,
            )
        )
    else:
        missing_core.append("Eligible graduation year not specified in the notice.")
        criteria_rows.append(
            _criterion_row(
                criterion="Graduation year",
                requirement="Not specified",
                student_value=str(student_grad_year) if student_grad_year else "Not set",
                result="Unknown",
                explanation="The notice does not specify an eligible graduation year.",
                meta=grad_meta,
            )
        )

    # 4. CGPA row
    if cgpa_conflicting:
        missing_core.append("Conflicting CGPA cutoffs found across notice sources.")
        criteria_rows.append(
            _criterion_row(
                criterion="CGPA",
                requirement="Conflicting values in notice",
                student_value=f"{student_cgpa:.2f} ({student_grading_scale} scale)" if student_cgpa is not None else "Not set",
                result="Conflicting",
                explanation="Multiple conflicting CGPA cutoffs or grading scales were found; human clarification is required.",
                meta=cgpa_meta if cgpa_meta.get("status") == "Conflicting" else cgpa_scale_meta,
            )
        )
    elif "minimum_cgpa" in by_rule:
        c = by_rule["minimum_cgpa"]
        criteria_rows.append(
            _criterion_row(
                criterion="CGPA",
                requirement=c["required_value"],
                student_value=c["student_value"],
                result="Passed" if c["passed"] else "Failed",
                explanation=c["explanation"],
                meta=cgpa_meta,
            )
        )
    elif req_cgpa is not None:
        cgpa_missing_msgs = [
            m for m in engine_res.get("missing_information", []) if "cgpa" in m.lower() or "scale" in m.lower()
        ]
        scale_note = f" ({req_scale} scale)" if req_scale else " (scale unspecified)"
        cgpa_expl = (
            cgpa_missing_msgs[0]
            if cgpa_missing_msgs
            else f"Needs clarification: Opportunity specifies CGPA >= {req_cgpa:.2f}{scale_note}, but comparison could not be completed safely."
        )
        criteria_rows.append(
            _criterion_row(
                criterion="CGPA",
                requirement=f">= {req_cgpa:.2f}{scale_note}",
                student_value=f"{student_cgpa:.2f} ({student_grading_scale} scale)" if student_cgpa is not None else "Not set",
                result="Unknown",
                explanation=cgpa_expl,
                meta=cgpa_meta,
            )
        )
    else:
        missing_core.append("Minimum CGPA cutoff is not specified in the notice.")
        criteria_rows.append(
            _criterion_row(
                criterion="CGPA",
                requirement="Not specified",
                student_value=f"{student_cgpa:.2f} ({student_grading_scale} scale)" if student_cgpa is not None else "Not set",
                result="Unknown",
                explanation="The notice does not specify a CGPA cutoff, so CGPA eligibility cannot be confirmed.",
                meta=cgpa_meta,
            )
        )

    # 5. Backlogs row
    if backlog_conflicting:
        missing_core.append("Conflicting backlog rules found in notice.")
        criteria_rows.append(
            _criterion_row(
                criterion="Backlogs",
                requirement="Conflicting values in notice",
                student_value=str(student_backlogs) if student_backlogs is not None else "Not set",
                result="Conflicting",
                explanation="Multiple conflicting backlog rules were found; clarification is required.",
                meta=backlog_meta,
            )
        )
    elif "active_backlogs" in by_rule:
        c = by_rule["active_backlogs"]
        criteria_rows.append(
            _criterion_row(
                criterion="Backlogs",
                requirement="No active backlogs" if req_backlogs == 0 else c["required_value"],
                student_value="None (0)" if student_backlogs == 0 else c["student_value"],
                result="Passed" if c["passed"] else "Failed",
                explanation=c["explanation"],
                meta=backlog_meta,
            )
        )
    elif req_backlogs is not None:
        criteria_rows.append(
            _criterion_row(
                criterion="Backlogs",
                requirement="No active backlogs" if req_backlogs == 0 else f"<= {req_backlogs}",
                student_value="Not set on profile",
                result="Unknown",
                explanation=f"Needs profile update: Student active backlog count is missing (allowed: <= {req_backlogs}).",
                meta=backlog_meta,
            )
        )
    elif student_backlogs == 0:
        criteria_rows.append(
            _criterion_row(
                criterion="Backlogs",
                requirement="Not specified",
                student_value="None (0)",
                result="Not Required",
                explanation="The notice does not specify an active backlog limit, and the student has 0 active backlogs.",
                meta=backlog_meta,
            )
        )
    elif student_backlogs is not None and student_backlogs > 0:
        missing_core.append(
            f"Active backlog policy is not specified in the notice, and student currently has {student_backlogs} active backlog(s)."
        )
        criteria_rows.append(
            _criterion_row(
                criterion="Backlogs",
                requirement="Not specified",
                student_value=str(student_backlogs),
                result="Unknown",
                explanation="The notice does not specify whether active backlogs are permitted; clarification is required.",
                meta=backlog_meta,
            )
        )
    else:
        missing_core.append(
            "Active backlog policy is not specified in the notice and student active backlog count is not set."
        )
        criteria_rows.append(
            _criterion_row(
                criterion="Backlogs",
                requirement="Not specified",
                student_value="Not set",
                result="Unknown",
                explanation="Neither the notice backlog policy nor student active backlog count is provided.",
                meta=backlog_meta,
            )
        )

    # 6. Extended academic rules (Historical backlogs, Class 10 %, Class 12 %, Education gap, Degree %)
    extended_rule_specs = (
        ("historical_backlogs", "Historical backlogs", req_hist_bl, student_hist_backlogs, hist_backlog_meta, lambda r: f"<= {r}"),
        ("class_10_percentage", "Class 10 percentage", req_c10, student_class_10, class_10_meta, lambda r: f">= {r:g}%"),
        ("class_12_percentage", "Class 12 percentage", req_c12, student_class_12, class_12_meta, lambda r: f">= {r:g}%"),
        ("education_gap_years", "Education gap", req_gap, student_edu_gap, edu_gap_meta, lambda r: f"<= {r} yr(s)"),
        ("minimum_percentage", "Degree percentage", req_deg_pct, None, deg_pct_meta, lambda r: f">= {r:g}%"),
    )
    for rule_key, label, req_val, stu_val, meta_obj, fmt_req in extended_rule_specs:
        if meta_obj.get("status") == "Conflicting":
            missing_core.append(f"Conflicting {label.lower()} rules found in notice.")
            criteria_rows.append(
                _criterion_row(
                    criterion=label,
                    requirement="Conflicting values in notice",
                    student_value="Not set on profile" if stu_val is None else str(stu_val),
                    result="Conflicting",
                    explanation=f"Multiple conflicting {label.lower()} values were found; human clarification is required.",
                    meta=meta_obj,
                )
            )
        elif rule_key in by_rule:
            c = by_rule[rule_key]
            criteria_rows.append(
                _criterion_row(
                    criterion=label,
                    requirement=c["required_value"],
                    student_value=c["student_value"],
                    result="Passed" if c["passed"] else "Failed",
                    explanation=c["explanation"],
                    meta=meta_obj,
                )
            )
        elif req_val is not None:
            criteria_rows.append(
                _criterion_row(
                    criterion=label,
                    requirement=fmt_req(req_val),
                    student_value="Not set on profile" if stu_val is None else str(stu_val),
                    result="Unknown",
                    explanation=f"Needs profile update: {label} missing (required: {fmt_req(req_val)}).",
                    meta=meta_obj,
                )
            )

    # Determine final 5-state verdict strictly without guessing
    failed_rows = [r for r in criteria_rows if r["result"] == "Failed"]
    passed_rows = [r for r in criteria_rows if r["result"] == "Passed"]
    profile_missing = [
        m
        for m in engine_res.get("missing_information", [])
        if m.startswith("Student ") or m.startswith("Needs profile update:") or m.startswith("Needs clarification:")
    ]
    unconfirmed_conds = list(engine_res.get("unconfirmed_conditions", []))
    all_missing = list(dict.fromkeys(missing_core + profile_missing))

    if failed_rows:
        verdict = "not_eligible"
        reasons = "; ".join(r["explanation"] for r in failed_rows)
        explanation = f"Not eligible: {reasons}"
    elif elig_conflicts:
        verdict = "needs_clarification"
        explanation = (
            "Needs clarification: conflicting eligibility criteria exist in the notice and must "
            "be resolved before confirming eligibility."
        )
    elif not passed_rows:
        verdict = "unknown"
        explanation = (
            "Eligibility is unknown because the notice does not contain verifiable structured "
            "eligibility criteria (branch, CGPA, graduation year, or backlog policy)."
        )
    elif missing_core or profile_missing:
        verdict = "needs_clarification"
        gap_details = "; ".join(all_missing[:4])
        explanation = (
            "Needs clarification: the student meets all checked requirements, but "
            f"{len(all_missing)} item(s) need confirmation or profile update ({gap_details})."
        )
    elif unconfirmed_conds or notice.status != "approved":
        verdict = "conditionally_eligible"
        extra_note = (
            "Notice extraction has not yet been human-approved."
            if notice.status != "approved"
            else f"Confirm company condition: {unconfirmed_conds[0]}"
        )
        explanation = (
            f"Conditionally eligible: all mandatory checked criteria passed, pending confirmation ({extra_note})."
        )
    else:
        verdict = "eligible"
        explanation = (
            f"Eligible: all {len(passed_rows)} confirmed eligibility criteria in "
            f"{notice.title} (v{notice.current_version}) passed against your saved profile."
        )

    profile_snapshot = (
        {
            "cgpa": profile.cgpa,
            "grading_scale": student_grading_scale,
            "branch": student_branch,
            "degree": profile.degree,
            "graduation_year": profile.graduation_year,
            "active_backlogs": profile.active_backlogs,
            "historical_backlogs": student_hist_backlogs,
            "class_10_percentage": student_class_10,
            "class_12_percentage": student_class_12,
            "education_gap_years": student_edu_gap,
            "override_branch_used": bool(override_branch),
        }
        if profile is not None
        else {"branch": student_branch, "override_branch_used": True}
    )

    return {
        "verdict": verdict,
        "checked_criteria": criteria_rows,
        "missing_criteria": all_missing,
        "conflicts": elig_conflicts,
        "explanation": explanation,
        "notice_version": notice.current_version,
        "profile_key": profile.profile_key if profile is not None else "default",
        "profile_updated_at": (
            profile.updated_at.isoformat() if profile is not None and profile.updated_at else None
        ),
        "profile_snapshot": profile_snapshot,
    }


def get_visible_notices_query(
    db: Session,
    *,
    user_id: Optional[int],
    institution_id: Optional[int],
    is_officer: bool = False,
    include_archived: bool = False,
):
    """Canonical tenant-isolated notice visibility query.

    - Officers see institution-wide notices (officer_draft + institution_published) in their institution.
    - Students see approved institution_published notices in their institution PLUS their own private_student notices.
    - Cross-institution notices and other students' private notices are NEVER returned.
    """
    q = db.query(PlacementNoticeRecord)
    if institution_id is not None:
        q = q.filter(PlacementNoticeRecord.institution_id == institution_id)
    if not include_archived:
        q = q.filter(PlacementNoticeRecord.status != "archived")

    if is_officer:
        q = q.filter(
            or_(
                PlacementNoticeRecord.visibility.in_(["officer_draft", "institution_published"]),
                PlacementNoticeRecord.created_by_user_id == user_id,
            )
        )
    else:
        q = q.filter(
            or_(
                and_(
                    PlacementNoticeRecord.visibility == "institution_published",
                    PlacementNoticeRecord.status == "approved",
                ),
                and_(
                    PlacementNoticeRecord.visibility == "private_student",
                    PlacementNoticeRecord.created_by_user_id == user_id,
                ),
            )
        )
    return q


def persist_notice_evaluation(
    db: Session,
    *,
    notice: PlacementNoticeRecord,
    profile: Optional[StudentProfileRecord],
    user_id: Optional[int] = None,
    institution_id: Optional[int] = None,
    override_branch: Optional[str] = None,
) -> NoticeEligibilityEvaluationRecord:
    """Evaluate and persist a versioned, student-specific eligibility decision for a notice."""
    res = evaluate_notice_against_profile(notice, profile, override_branch=override_branch)
    resolved_user_id = user_id if user_id is not None else (profile.user_id if profile is not None else None)
    resolved_inst_id = (
        institution_id
        if institution_id is not None
        else (profile.institution_id if profile is not None else notice.institution_id)
    )
    record = NoticeEligibilityEvaluationRecord(
        evaluation_id=str(uuid4()),
        notice_pk=notice.id,
        notice_version=res["notice_version"],
        profile_key=res["profile_key"],
        user_id=resolved_user_id,
        institution_id=resolved_inst_id,
        profile_updated_at=res["profile_updated_at"],
        profile_snapshot=res["profile_snapshot"],
        verdict=res["verdict"],
        checked_criteria=res["checked_criteria"],
        missing_criteria=res["missing_criteria"],
        conflicts=res["conflicts"],
        explanation=res["explanation"],
    )
    db.add(record)
    db.flush()
    return record


def recalculate_notices_for_profile(
    db: Session,
    profile: StudentProfileRecord,
    *,
    scope_key: str = "default",
    user_id: Optional[int] = None,
    institution_id: Optional[int] = None,
) -> int:
    """Recalculate stored student-specific eligibility evaluations when a student updates their profile."""
    uid = user_id if user_id is not None else profile.user_id
    iid = institution_id if institution_id is not None else profile.institution_id
    if uid is not None and iid is not None:
        notices = get_visible_notices_query(
            db, user_id=uid, institution_id=iid, is_officer=False
        ).all()
    else:
        notices = (
            db.query(PlacementNoticeRecord)
            .filter(
                PlacementNoticeRecord.scope_key == scope_key,
                PlacementNoticeRecord.status != "archived",
            )
            .all()
        )
    count = 0
    for notice in notices:
        persist_notice_evaluation(
            db,
            notice=notice,
            profile=profile,
            user_id=uid,
            institution_id=iid,
        )
        count += 1
    return count


def recalculate_notice_for_institution_students(
    db: Session,
    notice: PlacementNoticeRecord,
) -> int:
    """Recalculate persisted eligibility evaluations for all active students in the notice's institution."""
    if notice.institution_id is None:
        return 0
    profiles = (
        db.query(StudentProfileRecord)
        .filter(StudentProfileRecord.institution_id == notice.institution_id)
        .all()
    )
    count = 0
    for profile in profiles:
        if profile.user_id is None:
            continue
        persist_notice_evaluation(
            db,
            notice=notice,
            profile=profile,
            user_id=profile.user_id,
            institution_id=notice.institution_id,
        )
        count += 1
    return count
