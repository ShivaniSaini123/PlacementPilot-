"""Branch-agnostic deterministic placement eligibility engine.

Supports arbitrary engineering and non-engineering branches, circuital/non-circuital
groupings, explicit branch exclusions, all-engineering rules, degree/CGPA/backlog/
graduation-year/experience criteria, and strict four-state verdicts:
- eligible
- not_eligible
- conditionally_eligible
- unknown

Truthfulness guarantees:
- Never infers branch eligibility from B.Tech / B.E. alone.
- Never assumes all engineering branches are eligible unless explicitly stated.
- Distinguishes "<Branch> accepted" from "Only <Branch> allowed".
- Always preserves exact criteria_source evidence.
"""

import re
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

BRANCH_ALIASES: Dict[str, str] = {
    # Computer Science & Computing
    "cs": "computer science",
    "cse": "computer science",
    "cs&e": "computer science",
    "comp sci": "computer science",
    "computer science": "computer science",
    "computer science and engineering": "computer science",
    "computer science & engineering": "computer science",
    "computer engineering": "computer science",
    "software engineering": "software engineering",
    "swe": "software engineering",
    "it": "information technology",
    "information technology": "information technology",
    "ise": "information technology",
    "information science": "information technology",
    "information science and engineering": "information technology",
    "ai": "artificial intelligence and data science",
    "aiml": "artificial intelligence and data science",
    "ai/ml": "artificial intelligence and data science",
    "ai & ml": "artificial intelligence and data science",
    "artificial intelligence": "artificial intelligence and data science",
    "data science": "artificial intelligence and data science",
    "ds": "artificial intelligence and data science",
    "mnc": "mathematics and computing",
    "m&c": "mathematics and computing",
    "mathematics and computing": "mathematics and computing",
    # Electrical & Electronics (Circuital)
    "ece": "electronics and communication",
    "etc": "electronics and communication",
    "ect": "electronics and communication",
    "electronics and communication": "electronics and communication",
    "electronics and communication engineering": "electronics and communication",
    "electronics & communication": "electronics and communication",
    "electronics & communication engineering": "electronics and communication",
    "ee": "electrical engineering",
    "electrical": "electrical engineering",
    "electrical engineering": "electrical engineering",
    "eee": "electrical and electronics engineering",
    "electrical and electronics": "electrical and electronics engineering",
    "electrical and electronics engineering": "electrical and electronics engineering",
    "electrical & electronics engineering": "electrical and electronics engineering",
    "eie": "electronics and instrumentation",
    "ei": "electronics and instrumentation",
    "ice": "electronics and instrumentation",
    "instrumentation": "electronics and instrumentation",
    "electronics and instrumentation": "electronics and instrumentation",
    "instrumentation and control": "electronics and instrumentation",
    # Non-circuital Engineering
    "me": "mechanical engineering",
    "mech": "mechanical engineering",
    "mechanical": "mechanical engineering",
    "mechanical engineering": "mechanical engineering",
    "ce": "civil engineering",
    "civil": "civil engineering",
    "civil engineering": "civil engineering",
    "che": "chemical engineering",
    "chem": "chemical engineering",
    "chemical": "chemical engineering",
    "chemical engineering": "chemical engineering",
    "mme": "metallurgical engineering",
    "meta": "metallurgical engineering",
    "metallurgy": "metallurgical engineering",
    "metallurgical engineering": "metallurgical engineering",
    "materials engineering": "metallurgical engineering",
    "ae": "aerospace engineering",
    "aero": "aerospace engineering",
    "aerospace": "aerospace engineering",
    "aerospace engineering": "aerospace engineering",
    "aeronautical engineering": "aerospace engineering",
    "bt": "biotechnology",
    "biotech": "biotechnology",
    "biotechnology": "biotechnology",
    "biomedical engineering": "biomedical engineering",
    "ie": "industrial engineering",
    "ipe": "industrial engineering",
    "industrial engineering": "industrial engineering",
    "production engineering": "production engineering",
    "mining engineering": "mining engineering",
    "textile engineering": "textile engineering",
    # Non-engineering disciplines
    "mca": "mca",
    "bca": "bca",
    "mba": "mba",
    "bba": "bba",
    "bsc": "bsc",
    "b.sc": "bsc",
    "msc": "msc",
    "m.sc": "msc",
}

CIRCUITAL_BRANCHES: FrozenSet[str] = frozenset(
    {
        "computer science",
        "software engineering",
        "information technology",
        "artificial intelligence and data science",
        "mathematics and computing",
        "electronics and communication",
        "electrical engineering",
        "electrical and electronics engineering",
        "electronics and instrumentation",
    }
)

NON_CIRCUITAL_BRANCHES: FrozenSet[str] = frozenset(
    {
        "mechanical engineering",
        "civil engineering",
        "chemical engineering",
        "metallurgical engineering",
        "aerospace engineering",
        "biotechnology",
        "biomedical engineering",
        "industrial engineering",
        "production engineering",
        "mining engineering",
        "textile engineering",
    }
)

ALL_ENGINEERING_BRANCHES: FrozenSet[str] = CIRCUITAL_BRANCHES | NON_CIRCUITAL_BRANCHES

_ALL_ENG_TOKENS = frozenset(
    {
        "all",
        "all branches",
        "all engineering",
        "all engineering branches",
        "any engineering branch",
        "open to all branches",
        "open to all engineering branches",
    }
)
_CIRCUITAL_TOKENS = frozenset(
    {
        "circuital",
        "circuital branches",
        "circuit branches",
        "circuital only",
        "circuital engineering branches",
    }
)
_NON_CIRCUITAL_TOKENS = frozenset(
    {
        "non-circuital",
        "non circuital",
        "non-circuital branches",
        "non circuital branches",
    }
)

_DEGREE_ALIASES: Dict[str, str] = {
    "btech": "b.tech",
    "b.tech": "b.tech",
    "b tech": "b.tech",
    "be": "b.e.",
    "b.e": "b.e.",
    "b.e.": "b.e.",
    "b e": "b.e.",
    "mtech": "m.tech",
    "m.tech": "m.tech",
    "m tech": "m.tech",
    "me": "m.e.",
    "m.e.": "m.e.",
    "mca": "mca",
    "bca": "bca",
    "bsc": "b.sc",
    "b.sc": "b.sc",
    "msc": "m.sc",
    "m.sc": "m.sc",
    "dual degree": "dual degree",
}

_QUERY_BRANCH_PATTERNS: Tuple[Tuple[re.Pattern, str], ...] = (
    (re.compile(r"\b(?:computer\s+science(?:\s+and\s+engineering)?|cse)\b", re.IGNORECASE), "Computer Science"),
    (re.compile(r"\b(?:information\s+technology|information\s+science|\bit\s+students?|\bit\s+branch)\b", re.IGNORECASE), "Information Technology"),
    (re.compile(r"\b(?:electronics\s+and\s+communication(?:\s+engineering)?|ece)\b", re.IGNORECASE), "Electronics and Communication"),
    (re.compile(r"\b(?:electrical\s+and\s+electronics(?:\s+engineering)?|eee)\b", re.IGNORECASE), "Electrical and Electronics Engineering"),
    (re.compile(r"\b(?:electrical\s+engineering|\bee\b)\b", re.IGNORECASE), "Electrical Engineering"),
    (re.compile(r"\b(?:electronics\s+and\s+instrumentation|eie)\b", re.IGNORECASE), "Electronics and Instrumentation"),
    (re.compile(r"\b(?:mechanical\s+engineering|\bmech\b|\bme\s+students?)\b", re.IGNORECASE), "Mechanical Engineering"),
    (re.compile(r"\b(?:civil\s+engineering|\bcivil\s+students?)\b", re.IGNORECASE), "Civil Engineering"),
    (re.compile(r"\b(?:chemical\s+engineering|\bchem\b)\b", re.IGNORECASE), "Chemical Engineering"),
    (re.compile(r"\b(?:metallurg(?:y|ical)\s*(?:engineering)?|\bmme\b)\b", re.IGNORECASE), "Metallurgical Engineering"),
    (re.compile(r"\b(?:aerospace\s+engineering|aeronautical\s+engineering)\b", re.IGNORECASE), "Aerospace Engineering"),
    (re.compile(r"\b(?:biotech(?:nology)?)\b", re.IGNORECASE), "Biotechnology"),
    (re.compile(r"\b(?:mathematics\s+and\s+computing|\bmnc\b)\b", re.IGNORECASE), "Mathematics and Computing"),
    (re.compile(r"\b(?:industrial\s+engineering)\b", re.IGNORECASE), "Industrial Engineering"),
    (re.compile(r"\b(?:non[- ]?cs|non[- ]?cse)\b", re.IGNORECASE), "Non-CS"),
    (re.compile(r"\b(?:non[- ]?circuital)\b", re.IGNORECASE), "Non-Circuital"),
    (re.compile(r"\b(?:circuital)\b", re.IGNORECASE), "Circuital"),
)


def normalize_branch_name(branch: str) -> str:
    """Normalize whitespace, punctuation, and case, then resolve known branch aliases."""
    cleaned = " ".join(branch.strip().lower().replace("-", " ").split())
    return BRANCH_ALIASES.get(cleaned, cleaned)


def normalize_degree_name(degree: str) -> str:
    """Normalize academic degree strings such as B.Tech / BTech / B.E."""
    cleaned = " ".join(degree.strip().lower().split())
    return _DEGREE_ALIASES.get(cleaned, cleaned)


def extract_branch_from_query(text: str) -> Optional[str]:
    """Detect an explicitly mentioned branch in a user query without altering saved profile."""
    for pattern, canonical_label in _QUERY_BRANCH_PATTERNS:
        if pattern.search(text or ""):
            return canonical_label
    return None


def evaluate_branch_rule(
    student_branch: str,
    *,
    eligible_branches: Optional[Sequence[str]] = None,
    excluded_branches: Optional[Sequence[str]] = None,
    all_engineering_branches: bool = False,
    circuital_only: bool = False,
    non_circuital_allowed: Optional[bool] = None,
) -> Tuple[Optional[bool], str, str]:
    """Evaluate branch eligibility with full transparency.

    Returns (passed_or_none, required_value_display, explanation).
    - passed_or_none is None when no branch rule is provided (Unknown; never inferred from B.Tech alone).
    """
    cleaned_student = " ".join(student_branch.strip().split())
    norm_student = normalize_branch_name(cleaned_student)

    norm_excluded = {normalize_branch_name(b) for b in (excluded_branches or []) if b and b.strip()}
    raw_eligible = [b.strip() for b in (eligible_branches or []) if b and b.strip()]
    norm_eligible = {normalize_branch_name(b) for b in raw_eligible}

    has_all_eng = all_engineering_branches or bool(norm_eligible & _ALL_ENG_TOKENS)
    has_circuital = circuital_only or bool(norm_eligible & _CIRCUITAL_TOKENS)
    has_non_circuital_token = bool(norm_eligible & _NON_CIRCUITAL_TOKENS)
    explicit_branches = [
        b for b in raw_eligible if normalize_branch_name(b) not in (_ALL_ENG_TOKENS | _CIRCUITAL_TOKENS | _NON_CIRCUITAL_TOKENS)
    ]
    norm_explicit = {normalize_branch_name(b) for b in explicit_branches}

    required_parts: List[str] = []
    if has_all_eng:
        required_parts.append("All Engineering Branches")
    if has_circuital:
        required_parts.append("Circuital Branches")
    if has_non_circuital_token or non_circuital_allowed is True:
        required_parts.append("Non-Circuital Branches")
    if explicit_branches:
        required_parts.append(", ".join(explicit_branches))
    if excluded_branches:
        required_parts.append(f"Excluding: {', '.join(excluded_branches)}")
    required_display = "; ".join(required_parts) if required_parts else "Not specified"

    # Rule 0: Explicit exclusion always wins
    if norm_student in norm_excluded:
        return (
            False,
            required_display,
            f"Student branch '{cleaned_student}' is explicitly excluded ({', '.join(excluded_branches or [])}).",
        )

    # Rule 1: Non-circuital explicitly disallowed
    if non_circuital_allowed is False and norm_student in NON_CIRCUITAL_BRANCHES:
        return (
            False,
            required_display,
            f"Student branch '{cleaned_student}' is a non-circuital branch, which is not permitted by this rule.",
        )

    # If no positive allowance rule exists at all, return Unknown (never infer from B.Tech alone)
    if not (has_all_eng or has_circuital or has_non_circuital_token or norm_explicit or non_circuital_allowed is True):
        return (
            None,
            "Not specified",
            "No verified eligible branch list was specified (B.Tech/B.E. alone does not confirm branch eligibility).",
        )

    # Rule 2: Explicit branch list match
    if norm_student in norm_explicit:
        if len(norm_explicit) == 1 and not (has_all_eng or has_circuital or has_non_circuital_token):
            expl = (
                f"Student branch '{cleaned_student}' matches the exclusive eligible branch "
                f"(Only {explicit_branches[0]} allowed)."
            )
        else:
            expl = (
                f"Student branch '{cleaned_student}' is included in the eligible branches "
                f"({required_display})."
            )
        return True, required_display, expl

    # Rule 3: Circuital group match
    if has_circuital and norm_student in CIRCUITAL_BRANCHES:
        return (
            True,
            required_display,
            f"Student branch '{cleaned_student}' is accepted under Circuital Branches ({required_display}).",
        )

    # Rule 4: Non-circuital group match
    if (has_non_circuital_token or non_circuital_allowed is True) and norm_student in NON_CIRCUITAL_BRANCHES:
        return (
            True,
            required_display,
            f"Student branch '{cleaned_student}' is accepted under Non-Circuital Branches ({required_display}).",
        )

    # Rule 5: All engineering branches match
    if has_all_eng:
        if norm_student in ALL_ENGINEERING_BRANCHES:
            return (
                True,
                required_display,
                f"Student branch '{cleaned_student}' is accepted under All Engineering Branches.",
            )
        return (
            False,
            required_display,
            f"Student branch '{cleaned_student}' is not recognized as an eligible engineering branch ({required_display}).",
        )

    # Otherwise not in allowed set
    if len(norm_explicit) == 1 and not (has_circuital or has_non_circuital_token):
        return (
            False,
            required_display,
            f"Student branch '{cleaned_student}' is not eligible: only '{explicit_branches[0]}' is allowed.",
        )
    return (
        False,
        required_display,
        f"Student branch '{cleaned_student}' is not in the eligible branches ({required_display}).",
    )


def evaluate_comprehensive_eligibility(
    *,
    student_branch: str,
    student_cgpa: Optional[float] = None,
    student_grading_scale: str = "10.0",
    student_percentage: Optional[float] = None,
    active_backlogs: Optional[int] = None,
    student_historical_backlogs: Optional[int] = None,
    student_class_10_percentage: Optional[float] = None,
    student_class_12_percentage: Optional[float] = None,
    student_education_gap_years: Optional[int] = None,
    student_degree: Optional[str] = None,
    student_graduation_year: Optional[int] = None,
    student_experience_years: Optional[float] = None,
    required_min_cgpa: Optional[float] = None,
    required_grading_scale: Optional[str] = None,
    required_min_percentage: Optional[float] = None,
    eligible_branches: Optional[Sequence[str]] = None,
    excluded_branches: Optional[Sequence[str]] = None,
    all_engineering_branches: bool = False,
    circuital_only: bool = False,
    non_circuital_allowed: Optional[bool] = None,
    max_allowed_backlogs: Optional[int] = None,
    max_historical_backlogs: Optional[int] = None,
    min_class_10_percentage: Optional[float] = None,
    min_class_12_percentage: Optional[float] = None,
    max_education_gap_years: Optional[int] = None,
    eligible_degrees: Optional[Sequence[str]] = None,
    eligible_graduation_years: Optional[Sequence[int]] = None,
    max_required_experience_years: Optional[float] = None,
    additional_conditions: Optional[Sequence[str]] = None,
    criteria_source: Optional[str] = None,
) -> Dict[str, Any]:
    """Deterministically evaluate all supplied placement rules and preserve exact evidence.

    Grading scale truthfulness:
    - Treats CGPA and CPI as equivalent ONLY when they share the same grading scale.
    - NEVER applies a universal CGPA-to-percentage conversion formula.
    - NEVER silently treats missing profile fields as eligible.
    """
    checked_conditions: List[Dict[str, Any]] = []
    rejection_reasons: List[str] = []
    missing_information: List[str] = []
    unconfirmed_conditions: List[str] = []

    norm_student_scale = (student_grading_scale or "10.0").strip().lower()
    norm_req_scale = (required_grading_scale or "10.0").strip().lower()

    # 1. CGPA / CPI (only compare directly on matching grading scale)
    if required_min_cgpa is not None:
        if student_cgpa is None:
            missing_information.append(
                f"Needs profile update: Student CGPA/CPI is missing (required: >= {required_min_cgpa:.2f} on {norm_req_scale} scale)."
            )
        elif norm_student_scale != norm_req_scale:
            missing_information.append(
                f"Needs clarification: Opportunity specifies CGPA/CPI >= {required_min_cgpa:.2f} on {norm_req_scale} scale, "
                f"while student profile uses {norm_student_scale} scale (scales are not converted automatically)."
            )
        else:
            passed = student_cgpa >= required_min_cgpa
            expl = (
                f"Student CGPA/CPI ({student_cgpa:.2f}) meets or exceeds the minimum required ({required_min_cgpa:.2f})."
                if passed
                else f"Required CGPA {required_min_cgpa:.2f}, student's CGPA {student_cgpa:.2f}."
            )
            checked_conditions.append(
                {
                    "rule": "minimum_cgpa",
                    "passed": passed,
                    "student_value": f"{student_cgpa:.2f} ({norm_student_scale} scale)",
                    "required_value": f">= {required_min_cgpa:.2f} ({norm_req_scale} scale)",
                    "explanation": expl,
                }
            )
            if not passed:
                rejection_reasons.append(expl)

    # 1b. Degree percentage cutoff (never convert CGPA to percentage)
    if required_min_percentage is not None:
        if student_percentage is None:
            missing_information.append(
                f"Needs clarification: Opportunity requires >= {required_min_percentage:g}% aggregate in degree; "
                "CGPA is not automatically converted to percentage."
            )
        else:
            passed = student_percentage >= required_min_percentage
            expl = (
                f"Student degree percentage ({student_percentage:g}%) meets the cutoff (>= {required_min_percentage:g}%)."
                if passed
                else f"Required degree percentage {required_min_percentage:g}%, student's percentage {student_percentage:g}%."
            )
            checked_conditions.append(
                {
                    "rule": "minimum_percentage",
                    "passed": passed,
                    "student_value": f"{student_percentage:g}%",
                    "required_value": f">= {required_min_percentage:g}%",
                    "explanation": expl,
                }
            )
            if not passed:
                rejection_reasons.append(expl)

    # 2. Branch (generic, alias-normalized, circuital/non-circuital, exclusions)
    branch_passed, branch_req_display, branch_expl = evaluate_branch_rule(
        student_branch,
        eligible_branches=eligible_branches,
        excluded_branches=excluded_branches,
        all_engineering_branches=all_engineering_branches,
        circuital_only=circuital_only,
        non_circuital_allowed=non_circuital_allowed,
    )
    if branch_passed is None:
        missing_information.append(branch_expl)
    else:
        checked_conditions.append(
            {
                "rule": "eligible_branch",
                "passed": branch_passed,
                "student_value": " ".join(student_branch.strip().split()),
                "required_value": branch_req_display,
                "explanation": branch_expl,
            }
        )
        if not branch_passed:
            rejection_reasons.append(branch_expl)

    # 3. Active backlogs
    if max_allowed_backlogs is not None:
        if active_backlogs is None:
            missing_information.append(
                f"Student active backlog count is not provided (allowed: <= {max_allowed_backlogs})."
            )
        else:
            passed = active_backlogs <= max_allowed_backlogs
            expl = (
                f"Student active backlogs ({active_backlogs}) are within the allowed limit (<= {max_allowed_backlogs})."
                if passed
                else f"Student has {active_backlogs} active backlog(s), exceeding the maximum allowed ({max_allowed_backlogs})."
            )
            checked_conditions.append(
                {
                    "rule": "active_backlogs",
                    "passed": passed,
                    "student_value": str(active_backlogs),
                    "required_value": f"<= {max_allowed_backlogs}",
                    "explanation": expl,
                }
            )
            if not passed:
                rejection_reasons.append(expl)

    # 4. Degree
    if eligible_degrees:
        req_deg_text = ", ".join(eligible_degrees)
        if not student_degree or not student_degree.strip():
            missing_information.append(
                f"Student degree is not provided (required: {req_deg_text})."
            )
        else:
            cleaned_deg = " ".join(student_degree.strip().split())
            norm_student_deg = normalize_degree_name(cleaned_deg)
            norm_allowed_degs = {normalize_degree_name(d) for d in eligible_degrees}
            passed = norm_student_deg in norm_allowed_degs
            expl = (
                f"Student degree '{cleaned_deg}' is included in eligible degrees ({req_deg_text})."
                if passed
                else f"Student degree '{cleaned_deg}' is not in eligible degrees ({req_deg_text})."
            )
            checked_conditions.append(
                {
                    "rule": "eligible_degree",
                    "passed": passed,
                    "student_value": cleaned_deg,
                    "required_value": req_deg_text,
                    "explanation": expl,
                }
            )
            if not passed:
                rejection_reasons.append(expl)

    # 5. Graduation year
    if eligible_graduation_years:
        years_text = ", ".join(str(y) for y in eligible_graduation_years)
        if student_graduation_year is None:
            missing_information.append(
                f"Student graduation year is not provided (required: {years_text})."
            )
        else:
            passed = student_graduation_year in eligible_graduation_years
            expl = (
                f"Student graduation year ({student_graduation_year}) matches eligible batch ({years_text})."
                if passed
                else f"Student graduation year ({student_graduation_year}) is not in eligible batch ({years_text})."
            )
            checked_conditions.append(
                {
                    "rule": "graduation_year",
                    "passed": passed,
                    "student_value": str(student_graduation_year),
                    "required_value": years_text,
                    "explanation": expl,
                }
            )
            if not passed:
                rejection_reasons.append(expl)

    # 6. Experience requirement
    if max_required_experience_years is not None:
        if student_experience_years is None:
            missing_information.append(
                f"Student experience years not provided (role requires {max_required_experience_years}+ years)."
            )
        else:
            passed = student_experience_years >= max_required_experience_years
            expl = (
                f"Student experience ({student_experience_years:g} yrs) meets the requirement ({max_required_experience_years:g}+ yrs)."
                if passed
                else f"Student experience ({student_experience_years:g} yrs) is below the required experience ({max_required_experience_years:g}+ yrs)."
            )
            checked_conditions.append(
                {
                    "rule": "experience_requirement",
                    "passed": passed,
                    "student_value": f"{student_experience_years:g} yrs",
                    "required_value": f">= {max_required_experience_years:g} yrs",
                    "explanation": expl,
                }
            )
            if not passed:
                rejection_reasons.append(expl)

    # 7. Historical backlogs
    if max_historical_backlogs is not None:
        if student_historical_backlogs is None:
            missing_information.append(
                f"Needs profile update: Historical backlog count missing (allowed: <= {max_historical_backlogs})."
            )
        else:
            passed = student_historical_backlogs <= max_historical_backlogs
            expl = (
                f"Student historical backlogs ({student_historical_backlogs}) are within the allowed limit (<= {max_historical_backlogs})."
                if passed
                else f"Student has {student_historical_backlogs} historical backlog(s), exceeding the maximum allowed ({max_historical_backlogs})."
            )
            checked_conditions.append(
                {
                    "rule": "historical_backlogs",
                    "passed": passed,
                    "student_value": str(student_historical_backlogs),
                    "required_value": f"<= {max_historical_backlogs}",
                    "explanation": expl,
                }
            )
            if not passed:
                rejection_reasons.append(expl)

    # 8. Class 10 percentage
    if min_class_10_percentage is not None:
        if student_class_10_percentage is None:
            missing_information.append(
                f"Needs profile update: Class 10 percentage missing (required: >= {min_class_10_percentage:g}%)."
            )
        else:
            passed = student_class_10_percentage >= min_class_10_percentage
            expl = (
                f"Class 10 percentage ({student_class_10_percentage:g}%) meets the cutoff (>= {min_class_10_percentage:g}%)."
                if passed
                else f"Required Class 10 percentage {min_class_10_percentage:g}%, student's Class 10 percentage {student_class_10_percentage:g}%."
            )
            checked_conditions.append(
                {
                    "rule": "class_10_percentage",
                    "passed": passed,
                    "student_value": f"{student_class_10_percentage:g}%",
                    "required_value": f">= {min_class_10_percentage:g}%",
                    "explanation": expl,
                }
            )
            if not passed:
                rejection_reasons.append(expl)

    # 9. Class 12 percentage
    if min_class_12_percentage is not None:
        if student_class_12_percentage is None:
            missing_information.append(
                f"Needs profile update: Class 12 percentage missing (required: >= {min_class_12_percentage:g}%)."
            )
        else:
            passed = student_class_12_percentage >= min_class_12_percentage
            expl = (
                f"Class 12 percentage ({student_class_12_percentage:g}%) meets the cutoff (>= {min_class_12_percentage:g}%)."
                if passed
                else f"Required Class 12 percentage {min_class_12_percentage:g}%, student's Class 12 percentage {student_class_12_percentage:g}%."
            )
            checked_conditions.append(
                {
                    "rule": "class_12_percentage",
                    "passed": passed,
                    "student_value": f"{student_class_12_percentage:g}%",
                    "required_value": f">= {min_class_12_percentage:g}%",
                    "explanation": expl,
                }
            )
            if not passed:
                rejection_reasons.append(expl)

    # 10. Education gap years
    if max_education_gap_years is not None:
        if student_education_gap_years is None:
            missing_information.append(
                f"Needs profile update: Education gap years missing (allowed: <= {max_education_gap_years} year(s))."
            )
        else:
            passed = student_education_gap_years <= max_education_gap_years
            expl = (
                f"Education gap ({student_education_gap_years} yr(s)) is within the allowed limit (<= {max_education_gap_years} yr(s))."
                if passed
                else f"Student education gap ({student_education_gap_years} yr(s)) exceeds maximum allowed ({max_education_gap_years} yr(s))."
            )
            checked_conditions.append(
                {
                    "rule": "education_gap_years",
                    "passed": passed,
                    "student_value": f"{student_education_gap_years} yr(s)",
                    "required_value": f"<= {max_education_gap_years} yr(s)",
                    "explanation": expl,
                }
            )
            if not passed:
                rejection_reasons.append(expl)

    # 11. Additional company-specific unconfirmed conditions (e.g., service bond / relocation)
    for cond in (additional_conditions or []):
        text_cond = str(cond or "").strip()
        if text_cond:
            unconfirmed_conditions.append(text_cond)

    # Verdict resolution: eligible / not_eligible / conditionally_eligible / needs_clarification / unknown
    if rejection_reasons:
        is_eligible: Optional[bool] = False
        verdict = "not_eligible"
        summary = f"Student is not eligible: {len(rejection_reasons)} criterion/criteria failed."
    elif not checked_conditions and not missing_information:
        is_eligible = None
        verdict = "unknown"
        summary = "Eligibility is unknown: no verified structured eligibility criteria are available."
    elif not checked_conditions and missing_information:
        is_eligible = None
        verdict = "unknown"
        summary = "Eligibility is unknown: no verified structured eligibility criteria could be checked."
    elif missing_information:
        is_eligible = None
        verdict = "conditionally_eligible"
        summary = (
            f"Conditionally eligible: {len(checked_conditions)} checked criterion/criteria passed, "
            f"but {len(missing_information)} criterion/criteria still require verification."
        )
    elif unconfirmed_conditions:
        is_eligible = None
        verdict = "conditionally_eligible"
        summary = (
            f"Conditionally eligible: all {len(checked_conditions)} mandatory criteria passed, "
            "subject to confirming stated company-specific conditions."
        )
    else:
        is_eligible = True
        verdict = "eligible"
        summary = "Student is eligible: all checked placement criteria passed."

    return {
        "eligible": is_eligible,
        "verdict": verdict,
        "rejection_reasons": rejection_reasons,
        "missing_information": missing_information,
        "unconfirmed_conditions": unconfirmed_conditions,
        "checked_conditions": checked_conditions,
        "criteria_source": criteria_source,
        "summary": summary,
    }
