"""Deterministic demonstration tools for PlacementPilot Phase 2."""

from typing import Dict, List

from pydantic import BaseModel, Field

from app.agents.exceptions import ToolExecutionError
from app.tools.base import BaseTool, ToolInput, ToolResult
from app.tools.registry import ToolRegistry

# Deterministic alias table mapping common branch abbreviations/variants to
# canonical lowercase branch names.
BRANCH_ALIASES: Dict[str, str] = {
    "ee": "electrical engineering",
    "ece": "electronics and communication",
    "electronics and communication engineering": "electronics and communication",
    "cse": "computer science",
    "cs": "computer science",
    "computer science and engineering": "computer science",
    "it": "information technology",
    "me": "mechanical engineering",
    "ce": "civil engineering",
}


def normalize_branch_name(branch: str) -> str:
    """Normalize whitespace and case, then resolve known branch aliases."""
    normalized = " ".join(branch.strip().lower().split())
    return BRANCH_ALIASES.get(normalized, normalized)


class EligibilityCriteria(BaseModel):
    """Structured eligibility rules for a placement opportunity."""

    min_cgpa: float = Field(..., ge=0.0, le=10.0)
    eligible_branches: List[str] = Field(..., min_length=1)
    max_active_backlogs: int = Field(default=0, ge=0)


class PlacementOverview(BaseModel):
    """Structured overview of a placement opportunity."""

    opportunity_id: str
    is_sample_data: bool = True
    sample_notice: str
    company_name: str
    role: str
    location: str
    ctc_lpa: float
    application_deadline: str
    eligibility_criteria: EligibilityCriteria
    selection_rounds: List[str]


# Clearly labeled demonstration data — NOT live company notices or database records.
SAMPLE_OPPORTUNITIES: Dict[str, PlacementOverview] = {
    "demo-swe-2026": PlacementOverview(
        opportunity_id="demo-swe-2026",
        is_sample_data=True,
        sample_notice=(
            "Demonstration sample placement data only — not a live company notice."
        ),
        company_name="ApexGrid Systems (Sample Demo)",
        role="Graduate Software Engineer",
        location="Bengaluru (Hybrid)",
        ctc_lpa=12.5,
        application_deadline="2027-09-15",
        eligibility_criteria=EligibilityCriteria(
            min_cgpa=7.5,
            eligible_branches=[
                "Computer Science",
                "Information Technology",
                "Electronics and Communication",
                "Electrical Engineering",
            ],
            max_active_backlogs=0,
        ),
        selection_rounds=[
            "Online Coding Assessment",
            "Technical Interview 1",
            "Technical Interview 2",
            "HR Discussion",
        ],
    )
}


class GetPlacementOverviewInput(ToolInput):
    """Input schema for the get_placement_overview tool."""

    opportunity_id: str = Field(
        default="demo-swe-2026",
        min_length=1,
        description="Identifier of the demonstration placement opportunity.",
    )


class GetPlacementOverviewTool(BaseTool):
    """Returns a structured demonstration overview of a sample placement opportunity."""

    name = "get_placement_overview"
    description = (
        "Retrieve structured details, selection rounds, and eligibility criteria "
        "for a demonstration placement opportunity."
    )
    input_schema = GetPlacementOverviewInput

    def execute(self, arguments: BaseModel) -> ToolResult:
        assert isinstance(arguments, GetPlacementOverviewInput)
        opportunity = SAMPLE_OPPORTUNITIES.get(arguments.opportunity_id)
        if opportunity is None:
            available = ", ".join(SAMPLE_OPPORTUNITIES.keys())
            raise ToolExecutionError(
                f"Sample placement opportunity '{arguments.opportunity_id}' not found. "
                f"Available sample IDs: {available}."
            )
        return ToolResult(
            tool_name=self.name,
            success=True,
            data=opportunity.model_dump(),
        )


class CheckEligibilityInput(ToolInput):
    """Input schema for deterministic student eligibility evaluation."""

    student_cgpa: float = Field(..., ge=0.0, le=10.0)
    required_min_cgpa: float = Field(..., ge=0.0, le=10.0)
    student_branch: str = Field(..., min_length=1)
    eligible_branches: List[str] = Field(..., min_length=1)
    active_backlogs: int = Field(..., ge=0)
    max_allowed_backlogs: int = Field(default=0, ge=0)


class ConditionCheck(BaseModel):
    """Result and human-readable explanation for one eligibility rule."""

    rule: str
    passed: bool
    student_value: str
    required_value: str
    explanation: str


class EligibilityDecision(BaseModel):
    """Structured deterministic output of the check_eligibility tool."""

    eligible: bool
    rejection_reasons: List[str] = Field(default_factory=list)
    checked_conditions: List[ConditionCheck] = Field(default_factory=list)
    summary: str


class CheckEligibilityTool(BaseTool):
    """Deterministically evaluates whether a student meets placement criteria."""

    name = "check_eligibility"
    description = (
        "Evaluate student CGPA, branch, and active backlog count against "
        "placement eligibility rules using deterministic Python logic."
    )
    input_schema = CheckEligibilityInput

    def execute(self, arguments: BaseModel) -> ToolResult:
        assert isinstance(arguments, CheckEligibilityInput)

        checked_conditions: List[ConditionCheck] = []
        rejection_reasons: List[str] = []

        # Rule 1: Minimum CGPA requirement
        cgpa_passed = arguments.student_cgpa >= arguments.required_min_cgpa
        cgpa_explanation = (
            f"Student CGPA ({arguments.student_cgpa:.2f}) meets or exceeds the "
            f"minimum required CGPA ({arguments.required_min_cgpa:.2f})."
            if cgpa_passed
            else f"Student CGPA ({arguments.student_cgpa:.2f}) is below the "
            f"minimum required CGPA ({arguments.required_min_cgpa:.2f})."
        )
        checked_conditions.append(
            ConditionCheck(
                rule="minimum_cgpa",
                passed=cgpa_passed,
                student_value=f"{arguments.student_cgpa:.2f}",
                required_value=f">= {arguments.required_min_cgpa:.2f}",
                explanation=cgpa_explanation,
            )
        )
        if not cgpa_passed:
            rejection_reasons.append(cgpa_explanation)

        # Rule 2: Eligible academic branch (normalized case, whitespace, and aliases)
        cleaned_student_branch = " ".join(arguments.student_branch.strip().split())
        normalized_student_branch = normalize_branch_name(cleaned_student_branch)
        normalized_eligible_branches = {
            normalize_branch_name(branch) for branch in arguments.eligible_branches
        }
        branch_passed = normalized_student_branch in normalized_eligible_branches
        eligible_branches_text = ", ".join(arguments.eligible_branches)
        branch_explanation = (
            f"Student branch '{cleaned_student_branch}' is included in "
            f"the eligible branches ({eligible_branches_text})."
            if branch_passed
            else f"Student branch '{cleaned_student_branch}' is not in "
            f"the eligible branches ({eligible_branches_text})."
        )
        checked_conditions.append(
            ConditionCheck(
                rule="eligible_branch",
                passed=branch_passed,
                student_value=cleaned_student_branch,
                required_value=eligible_branches_text,
                explanation=branch_explanation,
            )
        )
        if not branch_passed:
            rejection_reasons.append(branch_explanation)

        # Rule 3: Maximum allowed active backlogs
        backlogs_passed = arguments.active_backlogs <= arguments.max_allowed_backlogs
        backlogs_explanation = (
            f"Student active backlogs ({arguments.active_backlogs}) are within the "
            f"allowed limit (<= {arguments.max_allowed_backlogs})."
            if backlogs_passed
            else f"Student has {arguments.active_backlogs} active backlog(s), "
            f"exceeding the maximum allowed ({arguments.max_allowed_backlogs})."
        )
        checked_conditions.append(
            ConditionCheck(
                rule="active_backlogs",
                passed=backlogs_passed,
                student_value=str(arguments.active_backlogs),
                required_value=f"<= {arguments.max_allowed_backlogs}",
                explanation=backlogs_explanation,
            )
        )
        if not backlogs_passed:
            rejection_reasons.append(backlogs_explanation)

        is_eligible = len(rejection_reasons) == 0
        summary = (
            "Student is eligible: all checked placement criteria passed."
            if is_eligible
            else f"Student is not eligible: {len(rejection_reasons)} criterion/criteria failed."
        )

        decision = EligibilityDecision(
            eligible=is_eligible,
            rejection_reasons=rejection_reasons,
            checked_conditions=checked_conditions,
            summary=summary,
        )

        return ToolResult(
            tool_name=self.name,
            success=True,
            data=decision.model_dump(),
        )


def create_default_tool_registry() -> ToolRegistry:
    """Create a ToolRegistry populated with the default Phase 2 demonstration tools."""
    registry = ToolRegistry()
    registry.register(GetPlacementOverviewTool())
    registry.register(CheckEligibilityTool())
    return registry
