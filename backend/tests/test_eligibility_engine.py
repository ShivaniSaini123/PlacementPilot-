"""Batch 2 regression tests for eligibility_engine, CheckEligibilityTool, and notice_eligibility."""

from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from app.services.notice_eligibility import evaluate_notice_against_profile
from app.tools.eligibility_engine import (
    evaluate_branch_rule,
    evaluate_comprehensive_eligibility,
    is_degree_eligible,
    normalize_branch_name,
    normalize_degree_name,
    normalize_grading_scale,
)
from app.tools.placement_tools import CheckEligibilityTool


def _make_profile(
    *,
    branch: str = "Electrical Engineering",
    degree: Optional[str] = "B.Tech",
    cgpa: Optional[float] = 8.2,
    grading_scale: Optional[str] = "10.0",
    graduation_year: Optional[int] = 2027,
    active_backlogs: Optional[int] = 0,
    historical_backlogs: Optional[int] = None,
    class_10_percentage: Optional[float] = None,
    class_12_percentage: Optional[float] = None,
    education_gap_years: Optional[int] = None,
) -> Any:
    return SimpleNamespace(
        profile_key="user:test",
        branch=branch,
        degree=degree,
        cgpa=cgpa,
        grading_scale=grading_scale,
        graduation_year=graduation_year,
        active_backlogs=active_backlogs,
        historical_backlogs=historical_backlogs,
        class_10_percentage=class_10_percentage,
        class_12_percentage=class_12_percentage,
        education_gap_years=education_gap_years,
        updated_at=None,
    )


def _field(
    value: Any,
    *,
    status: str = "Confirmed",
    page: int = 1,
    source_text: Optional[str] = "Verified from placement notice.",
) -> Dict[str, Any]:
    return {
        "value": value,
        "status": status,
        "page": page,
        "paragraph": 1,
        "confidence": 0.95 if status != "Missing" else 0.0,
        "source_text": source_text if value is not None else None,
    }


def _make_notice(
    *,
    title: str = "Northstar Campus Drive 2027",
    status: str = "approved",
    version: int = 2,
    eligibility: Optional[Dict[str, Any]] = None,
    conflicts: Optional[List[Dict[str, Any]]] = None,
) -> Any:
    return SimpleNamespace(
        notice_id="notice-test-1",
        title=title,
        status=status,
        current_version=version,
        structured_data={"eligibility": eligibility or {}},
        conflicts=conflicts or [],
    )


def _base_approved_eligibility(**overrides: Any) -> Dict[str, Any]:
    elig: Dict[str, Any] = {
        "eligible_branches": _field(["CSE", "ECE", "EE"], source_text="Branches: CSE, ECE, EE"),
        "degree_requirements": _field(["B.Tech"], source_text="Degree: B.Tech"),
        "graduation_year": _field([2027], source_text="Batch: 2027"),
        "cgpa_cutoff": _field(7.5, source_text="Min CGPA: 7.5"),
        "cgpa_scale": _field("10.0", source_text="10.0 scale"),
        "max_active_backlogs": _field(0, source_text="No active backlogs"),
    }
    elig.update(overrides)
    return elig


# ---------------------------------------------------------------------------
# 1. CGPA Grading-Scale Normalization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_scale", "expected_canon"),
    [
        (10, "10.0"),
        (10.0, "10.0"),
        ("10", "10.0"),
        ("10.0", "10.0"),
        ("10.00", "10.0"),
        ("10-point", "10.0"),
        ("10 point scale", "10.0"),
        ("out of 10", "10.0"),
        ("/10", "10.0"),
        (4, "4.0"),
        (4.0, "4.0"),
        ("4", "4.0"),
        ("4.0", "4.0"),
        ("4-point scale", "4.0"),
        ("out of 4", "4.0"),
        (None, None),
        ("", None),
        ("unknown", None),
        ("ambiguous", None),
        ("conflicting", None),
        ("letter", None),
    ],
)
def test_normalize_grading_scale_variants(raw_scale: Any, expected_canon: Optional[str]) -> None:
    canon, _ = normalize_grading_scale(raw_scale)
    assert canon == expected_canon


def test_cgpa_equivalent_scale_formatting_passes_and_preserves_original_labels() -> None:
    res = evaluate_comprehensive_eligibility(
        student_branch="CSE",
        student_cgpa=8.2,
        student_grading_scale="10",
        required_min_cgpa=7.5,
        required_grading_scale="10.0",
        eligible_branches=["CSE"],
    )
    assert res["verdict"] == "eligible"
    cgpa_cond = next(c for c in res["checked_conditions"] if c["rule"] == "minimum_cgpa")
    assert cgpa_cond["passed"] is True
    assert "10 scale" in cgpa_cond["student_value"]
    assert "10.0 scale" in cgpa_cond["required_value"]

    res_int = evaluate_comprehensive_eligibility(
        student_branch="EE",
        student_cgpa=8.0,
        student_grading_scale=10,
        required_min_cgpa=7.0,
        required_grading_scale=10.0,
        eligible_branches=["EE"],
    )
    assert res_int["verdict"] == "eligible"

    res_text = evaluate_comprehensive_eligibility(
        student_branch="ECE",
        student_cgpa=8.4,
        student_grading_scale="10-point",
        required_min_cgpa=7.5,
        required_grading_scale="out of 10",
        eligible_branches=["ECE"],
    )
    assert res_text["verdict"] == "eligible"

    res_4 = evaluate_comprehensive_eligibility(
        student_branch="CSE",
        student_cgpa=3.5,
        student_grading_scale="4",
        required_min_cgpa=3.2,
        required_grading_scale="4.0",
        eligible_branches=["CSE"],
    )
    assert res_4["verdict"] == "eligible"


def test_cgpa_different_missing_and_conflicting_scales_never_convert_or_guess() -> None:
    # Genuinely different scales (4.0 vs 10.0) -> must NOT convert or pass
    diff = evaluate_comprehensive_eligibility(
        student_branch="CSE",
        student_cgpa=3.8,
        student_grading_scale="4.0",
        required_min_cgpa=7.5,
        required_grading_scale="10.0",
        eligible_branches=["CSE"],
    )
    assert diff["verdict"] != "eligible"
    assert any("not converted automatically" in m for m in diff["missing_information"])

    # Missing/ambiguous student scale
    missing_stu_scale = evaluate_comprehensive_eligibility(
        student_branch="CSE",
        student_cgpa=8.2,
        student_grading_scale="",
        required_min_cgpa=7.5,
        required_grading_scale="10.0",
        eligible_branches=["CSE"],
    )
    assert missing_stu_scale["verdict"] != "eligible"
    assert any("Student grading scale is missing or ambiguous" in m for m in missing_stu_scale["missing_information"])

    # Missing notice scale when cutoff <= 4.0 is ambiguous between 4.0 and 10.0 scales
    amb_notice = _make_notice(
        eligibility=_base_approved_eligibility(
            cgpa_cutoff=_field(3.5, source_text="Min CGPA: 3.5"),
            cgpa_scale=_field(None, status="Missing"),
        )
    )
    ev_amb = evaluate_notice_against_profile(amb_notice, _make_profile(cgpa=3.8, grading_scale="4.0"))
    assert ev_amb["verdict"] == "needs_clarification"
    cgpa_row = next(r for r in ev_amb["checked_criteria"] if r["criterion"] == "CGPA")
    assert cgpa_row["result"] == "Unknown"
    assert "ambiguous" in cgpa_row["explanation"].lower()
    assert "not specified in the notice" not in cgpa_row["explanation"].lower()

    # Conflicting grading scale on notice
    conflict_notice = _make_notice(
        eligibility=_base_approved_eligibility(
            cgpa_scale=_field("10.0", status="Conflicting", source_text="10.0 scale vs 4.0 scale"),
        ),
        conflicts=[{"field": "eligibility.cgpa_scale", "reason": "Conflicting scales"}],
    )
    ev_conf = evaluate_notice_against_profile(conflict_notice, _make_profile())
    assert ev_conf["verdict"] == "needs_clarification"
    cgpa_conf_row = next(r for r in ev_conf["checked_criteria"] if r["criterion"] == "CGPA")
    assert cgpa_conf_row["result"] == "Conflicting"


# ---------------------------------------------------------------------------
# 2. All-Engineering Branch Evaluation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "branch_input",
    [
        "Electrical Engineering",
        "  ee  ",
        "Electronics and Communication",
        "EC",
        "ECE",
        "Mechanical Engineering",
        "MECH",
        "Civil Engineering",
        "Robotics",
        "Robotics & Automation Engineering",
        "Mechatronics",
        "Mechatronics Engineering",
        "Computer Science",
        "CS&E",
        "Information Technology",
        "ISE",
    ],
)
def test_all_engineering_branches_accepts_recognized_branches_and_aliases(branch_input: str) -> None:
    passed, _, expl = evaluate_branch_rule(
        branch_input,
        all_engineering_branches=True,
        student_degree="B.Tech",
    )
    assert passed is True, f"Expected True for {branch_input!r}, got {passed}: {expl}"


@pytest.mark.parametrize(
    ("branch_input", "degree_input"),
    [
        ("MBA", "MBA"),
        ("Commerce", "B.Com"),
        ("B.Sc", "B.Sc"),
        ("MCA", "MCA"),
        ("Psychology", "B.A."),
        ("Computer Science", "Diploma"),
        ("Electrical Engineering", "MBA"),
    ],
)
def test_all_engineering_branches_rejects_non_engineering_branches_and_degrees(
    branch_input: str,
    degree_input: str,
) -> None:
    passed, _, expl = evaluate_branch_rule(
        branch_input,
        all_engineering_branches=True,
        student_degree=degree_input,
    )
    assert passed is False, f"Expected False for {branch_input!r}/{degree_input!r}, got {expl}"


def test_all_engineering_branches_unknown_branch_triggers_clarification_not_rejection() -> None:
    unknown_branch = "Interdisciplinary Quantum Systems"
    passed, _, expl = evaluate_branch_rule(
        unknown_branch,
        all_engineering_branches=True,
        student_degree="B.Tech",
    )
    assert passed is None
    assert "manual verification" in expl.lower()

    notice = _make_notice(
        eligibility=_base_approved_eligibility(
            eligible_branches=_field(["All Engineering Branches"]),
            all_engineering_branches=_field(True),
        )
    )
    ev = evaluate_notice_against_profile(notice, _make_profile(branch=unknown_branch, degree="B.Tech"))
    assert ev["verdict"] == "needs_clarification"
    branch_row = next(r for r in ev["checked_criteria"] if r["criterion"] == "Branch")
    assert branch_row["result"] == "Unknown"
    assert "not specified in the notice" not in branch_row["explanation"].lower()


def test_circuital_and_explicit_exclusion_precedence_preserved() -> None:
    assert evaluate_branch_rule("Robotics Engineering", circuital_only=True)[0] is False
    assert evaluate_branch_rule("Mechanical Engineering", circuital_only=True)[0] is False
    assert evaluate_branch_rule("Civil Engineering", circuital_only=True)[0] is False
    assert evaluate_branch_rule("EE", circuital_only=True)[0] is True
    assert evaluate_branch_rule("ECE", circuital_only=True)[0] is True
    assert evaluate_branch_rule("CSE", circuital_only=True)[0] is True
    assert evaluate_branch_rule("IT", circuital_only=True)[0] is True

    # Exclusion overrides all_engineering_branches
    assert (
        evaluate_branch_rule(
            "Mechatronics",
            all_engineering_branches=True,
            excluded_branches=["Mechatronics Engineering"],
        )[0]
        is False
    )
    assert normalize_branch_name("Robotics_&_Automation") == "robotics engineering"


# ---------------------------------------------------------------------------
# 3. B.E. and B.Tech Degree Equivalence
# ---------------------------------------------------------------------------


def test_degree_normalization_and_be_btech_equivalence() -> None:
    assert normalize_degree_name("Bachelor of Technology") == "b.tech"
    assert normalize_degree_name("B.Tech (Hons)") == "b.tech"
    assert normalize_degree_name("Bachelor of Engineering") == "b.e."
    assert normalize_degree_name("BTech") == "b.tech"

    assert is_degree_eligible("B.Tech", ["B.Tech"]) == (True, False)
    assert is_degree_eligible("BTech", ["Bachelor of Technology"]) == (True, False)
    assert is_degree_eligible("B.E.", ["B.Tech"]) == (True, True)
    assert is_degree_eligible("Bachelor of Engineering", ["B.Tech"]) == (True, True)
    assert is_degree_eligible("B.Tech", ["B.E."]) == (True, True)
    assert is_degree_eligible("M.E.", ["M.Tech"]) == (True, True)

    # Non-equivalent degrees MUST remain rejected
    for non_equiv in ("MCA", "M.Tech", "B.Sc.", "Diploma", "MBA", "BCA"):
        assert is_degree_eligible(non_equiv, ["B.Tech"]) == (False, False)

    # Comprehensive engine & CheckEligibilityTool both honor equivalence
    eng_res = evaluate_comprehensive_eligibility(
        student_branch="EE",
        student_degree="B.E.",
        student_cgpa=8.1,
        active_backlogs=0,
        required_min_cgpa=7.5,
        eligible_branches=["EE"],
        eligible_degrees=["B.Tech"],
        max_allowed_backlogs=0,
    )
    assert eng_res["verdict"] == "eligible"
    deg_cond = next(c for c in eng_res["checked_conditions"] if c["rule"] == "eligible_degree")
    assert "equivalent" in deg_cond["explanation"].lower()

    tool_res = CheckEligibilityTool().run(
        {
            "student_cgpa": 8.1,
            "required_min_cgpa": 7.5,
            "student_branch": "EE",
            "eligible_branches": ["EE"],
            "active_backlogs": 0,
            "student_degree": "Bachelor of Engineering",
            "eligible_degrees": ["B.Tech"],
        }
    )
    assert tool_res.success is True
    assert tool_res.data["eligible"] is True

    # Missing student degree produces clarification
    missing_deg = evaluate_comprehensive_eligibility(
        student_branch="EE",
        student_degree=None,
        student_cgpa=8.1,
        active_backlogs=0,
        required_min_cgpa=7.5,
        eligible_branches=["EE"],
        eligible_degrees=["B.Tech"],
        max_allowed_backlogs=0,
    )
    assert missing_deg["verdict"] == "conditionally_eligible"
    assert any("degree" in m.lower() for m in missing_deg["missing_information"])


# ---------------------------------------------------------------------------
# 4. Active & Historical Backlog Decision Logic
# ---------------------------------------------------------------------------


def test_backlog_policy_missing_vs_explicit_and_historical_separation() -> None:
    no_backlog_notice = _make_notice(
        eligibility=_base_approved_eligibility(
            max_active_backlogs=_field(None, status="Missing"),
        )
    )

    # Student has 0 active backlogs & notice omits backlog policy -> eligible (NOT flagged as missing!)
    ev_zero = evaluate_notice_against_profile(no_backlog_notice, _make_profile(active_backlogs=0))
    assert ev_zero["verdict"] == "eligible"
    assert ev_zero["missing_criteria"] == []
    bl_row_zero = next(r for r in ev_zero["checked_criteria"] if r["criterion"] == "Backlogs")
    assert bl_row_zero["result"] == "Not Required"

    # Student has positive active backlogs & notice omits backlog policy -> needs_clarification
    ev_pos = evaluate_notice_against_profile(no_backlog_notice, _make_profile(active_backlogs=1))
    assert ev_pos["verdict"] == "needs_clarification"
    bl_row_pos = next(r for r in ev_pos["checked_criteria"] if r["criterion"] == "Backlogs")
    assert bl_row_pos["result"] == "Unknown"

    # Student has None active backlogs & notice omits backlog policy -> needs_clarification (never assume 0)
    ev_none = evaluate_notice_against_profile(no_backlog_notice, _make_profile(active_backlogs=None))
    assert ev_none["verdict"] == "needs_clarification"

    # Empty notice + 0 active backlogs -> MUST remain unknown (never falsely eligible!)
    empty_notice = _make_notice(eligibility={})
    ev_empty = evaluate_notice_against_profile(empty_notice, _make_profile(active_backlogs=0))
    assert ev_empty["verdict"] == "unknown"

    # Explicit 0 active backlogs required
    strict_notice = _make_notice(eligibility=_base_approved_eligibility())
    assert evaluate_notice_against_profile(strict_notice, _make_profile(active_backlogs=0))["verdict"] == "eligible"
    assert evaluate_notice_against_profile(strict_notice, _make_profile(active_backlogs=2))["verdict"] == "not_eligible"
    assert evaluate_notice_against_profile(strict_notice, _make_profile(active_backlogs=None))["verdict"] == "needs_clarification"

    # Historical backlogs ignored when NOT specified in notice; enforced strictly when specified
    ev_hist_ignored = evaluate_notice_against_profile(
        strict_notice, _make_profile(active_backlogs=0, historical_backlogs=3)
    )
    assert ev_hist_ignored["verdict"] == "eligible"

    hist_notice = _make_notice(
        eligibility=_base_approved_eligibility(
            max_historical_backlogs=_field(0, source_text="No historical backlogs"),
        )
    )
    assert (
        evaluate_notice_against_profile(hist_notice, _make_profile(active_backlogs=0, historical_backlogs=2))[
            "verdict"
        ]
        == "not_eligible"
    )
    assert (
        evaluate_notice_against_profile(hist_notice, _make_profile(active_backlogs=0, historical_backlogs=None))[
            "verdict"
        ]
        == "needs_clarification"
    )
    assert (
        evaluate_notice_against_profile(hist_notice, _make_profile(active_backlogs=0, historical_backlogs=0))[
            "verdict"
        ]
        == "eligible"
    )


# ---------------------------------------------------------------------------
# 5. Verdict Precedence, Conflicts, Manual Review & Approval Evidence
# ---------------------------------------------------------------------------


def test_five_verdicts_precedence_conflicts_and_manual_confirmation() -> None:
    profile = _make_profile(branch="EE", degree="B.Tech", cgpa=8.2, graduation_year=2027, active_backlogs=0)

    # 1. eligible (approved + clean)
    n_elig = _make_notice(status="approved", version=3, eligibility=_base_approved_eligibility())
    ev_elig = evaluate_notice_against_profile(n_elig, profile)
    assert ev_elig["verdict"] == "eligible"
    assert ev_elig["notice_version"] == 3
    cgpa_row = next(r for r in ev_elig["checked_criteria"] if r["criterion"] == "CGPA")
    assert cgpa_row["source_page"] == 1
    assert cgpa_row["source_text"] == "Min CGPA: 7.5"

    # 2. conditionally_eligible (unapproved draft notice)
    n_draft = _make_notice(status="draft_review", eligibility=_base_approved_eligibility())
    assert evaluate_notice_against_profile(n_draft, profile)["verdict"] == "conditionally_eligible"

    # 3. needs_clarification (unresolved conflict on notice)
    n_conf = _make_notice(
        status="approved",
        eligibility=_base_approved_eligibility(
            cgpa_cutoff=_field(7.5, status="Conflicting", source_text="7.5 vs 8.5"),
        ),
        conflicts=[{"field": "eligibility.cgpa_cutoff", "reason": "Conflicting CGPA values"}],
    )
    ev_conf = evaluate_notice_against_profile(n_conf, profile)
    assert ev_conf["verdict"] == "needs_clarification"
    assert len(ev_conf["conflicts"]) == 1

    # 4. not_eligible (definite failure overrides unresolved conflict!)
    ev_fail_over_conf = evaluate_notice_against_profile(
        n_conf, _make_profile(branch="Mechanical Engineering", degree="B.Tech", cgpa=8.2, graduation_year=2027, active_backlogs=0)
    )
    assert ev_fail_over_conf["verdict"] == "not_eligible"

    # 5. Manually Confirmed field clears stale conflict and evaluates accurately
    n_resolved = _make_notice(
        status="approved",
        eligibility=_base_approved_eligibility(
            cgpa_cutoff=_field(7.5, status="Confirmed", source_text="Confirmed by officer: 7.5"),
        ),
        conflicts=[{"field": "eligibility.cgpa_cutoff", "reason": "Old unresolved extraction conflict"}],
    )
    ev_resolved = evaluate_notice_against_profile(n_resolved, profile)
    assert ev_resolved["verdict"] == "eligible"
    assert ev_resolved["conflicts"] == []

    # 6. unknown (no verifiable criteria)
    n_unknown = _make_notice(status="approved", eligibility={})
    assert evaluate_notice_against_profile(n_unknown, profile)["verdict"] == "unknown"
