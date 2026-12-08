"""Unit tests for PlacementPilot deterministic tools."""

import pytest
from pydantic import BaseModel, ValidationError

from app.agents.exceptions import ToolExecutionError, ToolValidationError
from app.tools.base import BaseTool, ToolResult
from app.tools.placement_tools import (
    CheckEligibilityInput,
    CheckEligibilityTool,
    GetPlacementOverviewInput,
    GetPlacementOverviewTool,
)


def test_get_placement_overview_returns_sample_data() -> None:
    """get_placement_overview should return clearly labeled demonstration data."""
    tool = GetPlacementOverviewTool()
    result = tool.run({"opportunity_id": "demo-swe-2026"})

    assert result.success is True
    assert result.tool_name == "get_placement_overview"
    assert result.data["is_sample_data"] is True
    assert "Demonstration" in result.data["sample_notice"]
    assert result.data["application_deadline"] == "2027-09-15"
    assert result.data["eligibility_criteria"]["min_cgpa"] == 7.5
    assert "Electrical Engineering" in result.data["eligibility_criteria"]["eligible_branches"]
    assert result.data["eligibility_criteria"]["max_active_backlogs"] == 0


def test_get_placement_overview_rejects_unknown_opportunity_id() -> None:
    """Unknown sample opportunity IDs must raise ToolExecutionError."""
    tool = GetPlacementOverviewTool()

    with pytest.raises(ToolExecutionError, match="not found"):
        tool.run({"opportunity_id": "unknown-opportunity"})


def test_check_eligibility_valid_student() -> None:
    """Student satisfying CGPA, branch (case-insensitive), and backlog rules is eligible."""
    tool = CheckEligibilityTool()
    result = tool.run(
        {
            "student_cgpa": 8.29,
            "required_min_cgpa": 7.5,
            "student_branch": "  electrical engineering ",
            "eligible_branches": ["Computer Science", "Electrical Engineering"],
            "active_backlogs": 0,
        }
    )

    assert result.success is True
    assert result.data["eligible"] is True
    assert result.data["rejection_reasons"] == []
    assert len(result.data["checked_conditions"]) == 3
    assert all(cond["passed"] is True for cond in result.data["checked_conditions"])


def test_check_eligibility_invalid_single_criterion() -> None:
    """Student failing CGPA criterion must be marked ineligible with a clear reason."""
    tool = CheckEligibilityTool()
    result = tool.run(
        {
            "student_cgpa": 6.8,
            "required_min_cgpa": 7.5,
            "student_branch": "Computer Science",
            "eligible_branches": ["Computer Science", "Electrical Engineering"],
            "active_backlogs": 0,
        }
    )

    assert result.success is True
    assert result.data["eligible"] is False
    assert len(result.data["rejection_reasons"]) == 1
    assert "below the minimum required CGPA" in result.data["rejection_reasons"][0]

    conditions_by_rule = {
        c["rule"]: c for c in result.data["checked_conditions"]
    }
    assert conditions_by_rule["minimum_cgpa"]["passed"] is False
    assert conditions_by_rule["eligible_branch"]["passed"] is True
    assert conditions_by_rule["active_backlogs"]["passed"] is True


def test_check_eligibility_multiple_failure_reasons() -> None:
    """Student failing CGPA, branch, and backlogs must receive all three rejection reasons."""
    tool = CheckEligibilityTool()
    result = tool.run(
        {
            "student_cgpa": 6.2,
            "required_min_cgpa": 7.5,
            "student_branch": "Civil Engineering",
            "eligible_branches": ["Computer Science", "Electrical Engineering"],
            "active_backlogs": 2,
        }
    )

    assert result.success is True
    assert result.data["eligible"] is False
    assert len(result.data["rejection_reasons"]) == 3
    assert len(result.data["checked_conditions"]) == 3
    assert all(cond["passed"] is False for cond in result.data["checked_conditions"])
    assert "3 criterion/criteria failed" in result.data["summary"]


def test_check_eligibility_rejects_invalid_arguments() -> None:
    """Invalid argument types or out-of-range values must raise ToolValidationError."""
    tool = CheckEligibilityTool()

    with pytest.raises(ToolValidationError, match="Invalid arguments"):
        tool.run(
            {
                "student_cgpa": 11.5,
                "required_min_cgpa": 7.5,
                "student_branch": "Computer Science",
                "eligible_branches": ["Computer Science"],
                "active_backlogs": -1,
            }
        )


@pytest.mark.parametrize(
    ("alias_input", "eligible_branches"),
    [
        ("EE", ["Electrical Engineering"]),
        ("  ee  ", ["Electrical Engineering"]),
        ("ECE", ["Electronics and Communication"]),
        (" eCe ", ["Electronics and Communication"]),
        ("CSE", ["Computer Science"]),
        ("IT", ["Information Technology"]),
        ("Electrical   Engineering", ["EE"]),
        ("Computer Science", ["CSE"]),
    ],
)
def test_check_eligibility_supports_branch_aliases(
    alias_input: str,
    eligible_branches: list,
) -> None:
    """Common branch aliases with arbitrary case/whitespace should match deterministically."""
    tool = CheckEligibilityTool()
    result = tool.run(
        {
            "student_cgpa": 8.0,
            "required_min_cgpa": 7.5,
            "student_branch": alias_input,
            "eligible_branches": eligible_branches,
            "active_backlogs": 0,
        }
    )

    assert result.success is True
    assert result.data["eligible"] is True
    assert result.data["rejection_reasons"] == []
    conditions_by_rule = {c["rule"]: c for c in result.data["checked_conditions"]}
    assert conditions_by_rule["eligible_branch"]["passed"] is True


@pytest.mark.parametrize("ineligible_branch", ["ME", "CE", "Mechanical Engineering", "Biotech"])
def test_check_eligibility_rejects_invalid_or_ineligible_branches(
    ineligible_branch: str,
) -> None:
    """Unlisted branch aliases and unknown branch names must be rejected."""
    tool = CheckEligibilityTool()
    result = tool.run(
        {
            "student_cgpa": 8.5,
            "required_min_cgpa": 7.5,
            "student_branch": ineligible_branch,
            "eligible_branches": [
                "Computer Science",
                "Information Technology",
                "Electronics and Communication",
                "Electrical Engineering",
            ],
            "active_backlogs": 0,
        }
    )

    assert result.success is True
    assert result.data["eligible"] is False
    assert len(result.data["rejection_reasons"]) == 1
    conditions_by_rule = {c["rule"]: c for c in result.data["checked_conditions"]}
    assert conditions_by_rule["eligible_branch"]["passed"] is False


def test_tools_reject_unexpected_extra_arguments() -> None:
    """Unexpected extra arguments must be rejected with ToolValidationError."""
    overview_tool = GetPlacementOverviewTool()
    with pytest.raises(ToolValidationError, match="unexpected extra|Extra inputs"):
        overview_tool.run({"opportunity_id": "demo-swe-2026", "unexpected_flag": True})

    eligibility_tool = CheckEligibilityTool()
    with pytest.raises(ToolValidationError, match="unexpected extra|Extra inputs"):
        eligibility_tool.run(
            {
                "student_cgpa": 8.0,
                "required_min_cgpa": 7.5,
                "student_branch": "CSE",
                "eligible_branches": ["Computer Science"],
                "active_backlogs": 0,
                "extra_param": "should_fail",
            }
        )


def test_input_schemas_forbid_extra_fields_directly() -> None:
    """Pydantic input schemas themselves must reject extra fields."""
    with pytest.raises(ValidationError):
        GetPlacementOverviewInput.model_validate(
            {"opportunity_id": "demo-swe-2026", "unknown": "value"}
        )

    with pytest.raises(ValidationError):
        CheckEligibilityInput.model_validate(
            {
                "student_cgpa": 8.0,
                "required_min_cgpa": 7.5,
                "student_branch": "CSE",
                "eligible_branches": ["Computer Science"],
                "active_backlogs": 0,
                "unknown": "value",
            }
        )


def test_base_tool_rejects_extra_arguments_for_plain_basemodel_schema() -> None:
    """BaseTool.validate_arguments should reject unexpected keys even on plain BaseModel schemas."""

    class _PlainInput(BaseModel):
        query: str

    class _PlainTool(BaseTool):
        name = "plain_tool"
        description = "Test tool with plain BaseModel schema."
        input_schema = _PlainInput

        def execute(self, arguments: BaseModel) -> ToolResult:
            return ToolResult(tool_name=self.name, success=True, data={})

    tool = _PlainTool()
    with pytest.raises(ToolValidationError, match="unexpected extra"):
        tool.run({"query": "ok", "extra_key": 123})
