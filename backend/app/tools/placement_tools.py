"""Deterministic demonstration tools for PlacementPilot Phase 2."""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agents.exceptions import ToolExecutionError
from app.tools.base import BaseTool, ToolInput, ToolResult
from app.tools.database_tools import (
    FilterRecentJobsTool,
    GetPlacementStatusTool,
    ListApplicationsTool,
    ListSavedOpportunitiesTool,
    RemoveSavedOpportunityTool,
    SaveOpportunityTool,
    SearchHistoryTool,
    UpsertApplicationTool,
)
from app.tools.eligibility_engine import (
    BRANCH_ALIASES,
    evaluate_branch_rule,
    is_degree_eligible,
    normalize_branch_name,
    normalize_degree_name,
)
from app.tools.job_search_tool import JoobleJobSearchTool
from app.tools.registry import ToolRegistry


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
    excluded_branches: Optional[List[str]] = Field(default=None)
    all_engineering_branches: bool = Field(default=False)
    circuital_only: bool = Field(default=False)
    active_backlogs: int = Field(..., ge=0)
    max_allowed_backlogs: int = Field(default=0, ge=0)
    student_degree: Optional[str] = Field(default=None, max_length=80)
    eligible_degrees: Optional[List[str]] = Field(default=None)
    student_graduation_year: Optional[int] = Field(default=None, ge=2020, le=2035)
    eligible_graduation_years: Optional[List[int]] = Field(default=None)
    criteria_source: Optional[str] = Field(default=None, max_length=255)


class ConditionCheck(BaseModel):
    """Result and human-readable explanation for one eligibility rule."""

    rule: str
    passed: bool
    student_value: str
    required_value: str
    explanation: str


class EligibilityDecision(BaseModel):
    """Structured deterministic output of the check_eligibility tool."""

    eligible: Optional[bool] = None
    verdict: str = Field(
        default="not_eligible",
        description="One of: 'eligible', 'not_eligible', or 'unknown'.",
    )
    rejection_reasons: List[str] = Field(default_factory=list)
    missing_information: List[str] = Field(default_factory=list)
    checked_conditions: List[ConditionCheck] = Field(default_factory=list)
    criteria_source: Optional[str] = None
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

        # Rule 2: Eligible academic branch (normalized aliases, circuital/all-engineering, exclusions)
        cleaned_student_branch = " ".join(arguments.student_branch.strip().split())
        branch_passed_opt, branch_required_display, branch_explanation = evaluate_branch_rule(
            cleaned_student_branch,
            eligible_branches=arguments.eligible_branches,
            excluded_branches=arguments.excluded_branches,
            all_engineering_branches=arguments.all_engineering_branches,
            circuital_only=arguments.circuital_only,
        )
        branch_passed = bool(branch_passed_opt)
        checked_conditions.append(
            ConditionCheck(
                rule="eligible_branch",
                passed=branch_passed,
                student_value=cleaned_student_branch,
                required_value=branch_required_display,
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

        # Rule 4 (optional): Degree requirement when specified by opportunity criteria
        missing_information: List[str] = []
        if arguments.eligible_degrees:
            required_degrees_text = ", ".join(arguments.eligible_degrees)
            if not arguments.student_degree or not arguments.student_degree.strip():
                missing_information.append(
                    f"Student degree is not provided (required: {required_degrees_text})."
                )
            else:
                cleaned_degree = " ".join(arguments.student_degree.strip().split())
                degree_passed, via_equiv = is_degree_eligible(cleaned_degree, arguments.eligible_degrees)
                if degree_passed and via_equiv:
                    degree_explanation = (
                        f"Student degree '{cleaned_degree}' is accepted as equivalent to eligible degrees ({required_degrees_text})."
                    )
                elif degree_passed:
                    degree_explanation = (
                        f"Student degree '{cleaned_degree}' is included in eligible degrees ({required_degrees_text})."
                    )
                else:
                    degree_explanation = (
                        f"Student degree '{cleaned_degree}' is not in eligible degrees ({required_degrees_text})."
                    )
                checked_conditions.append(
                    ConditionCheck(
                        rule="eligible_degree",
                        passed=degree_passed,
                        student_value=cleaned_degree,
                        required_value=required_degrees_text,
                        explanation=degree_explanation,
                    )
                )
                if not degree_passed:
                    rejection_reasons.append(degree_explanation)

        # Rule 5 (optional): Graduation year requirement when specified by criteria
        if arguments.eligible_graduation_years:
            years_text = ", ".join(str(y) for y in arguments.eligible_graduation_years)
            if arguments.student_graduation_year is None:
                missing_information.append(
                    f"Student graduation year is not provided (required: {years_text})."
                )
            else:
                year_passed = (
                    arguments.student_graduation_year
                    in arguments.eligible_graduation_years
                )
                year_explanation = (
                    f"Student graduation year ({arguments.student_graduation_year}) matches eligible batch ({years_text})."
                    if year_passed
                    else f"Student graduation year ({arguments.student_graduation_year}) is not in eligible batch ({years_text})."
                )
                checked_conditions.append(
                    ConditionCheck(
                        rule="graduation_year",
                        passed=year_passed,
                        student_value=str(arguments.student_graduation_year),
                        required_value=years_text,
                        explanation=year_explanation,
                    )
                )
                if not year_passed:
                    rejection_reasons.append(year_explanation)

        if rejection_reasons:
            is_eligible: Optional[bool] = False
            verdict = "not_eligible"
            summary = (
                f"Student is not eligible: {len(rejection_reasons)} criterion/criteria failed."
            )
        elif missing_information:
            is_eligible = None
            verdict = "unknown"
            summary = (
                "Eligibility cannot be fully verified: missing required student "
                "information for one or more criteria."
            )
        else:
            is_eligible = True
            verdict = "eligible"
            summary = "Student is eligible: all checked placement criteria passed."

        decision = EligibilityDecision(
            eligible=is_eligible,
            verdict=verdict,
            rejection_reasons=rejection_reasons,
            missing_information=missing_information,
            checked_conditions=checked_conditions,
            criteria_source=arguments.criteria_source,
            summary=summary,
        )

        return ToolResult(
            tool_name=self.name,
            success=True,
            data=decision.model_dump(),
        )


def create_default_tool_registry(
    jooble_api_key: Optional[str] = None,
    *,
    jooble_base_url: str = "https://in.jooble.org/api",
    db: Optional[Session] = None,
    user_id: Optional[int] = None,
    institution_id: Optional[int] = None,
    recent_jobs: Optional[List[Dict[str, Any]]] = None,
    recent_jobs_retrieved_at: Optional[str] = None,
    include_filter_tool: bool = False,
) -> ToolRegistry:
    """Create the tool registry with optional live job search and tenant-scoped PostgreSQL tools."""
    registry = ToolRegistry()

    # Core deterministic tools (always preserved).
    registry.register(GetPlacementOverviewTool())
    registry.register(CheckEligibilityTool())

    # Register live job search only when a valid API key is provided.
    if jooble_api_key and jooble_api_key.strip():
        registry.register(
            JoobleJobSearchTool(
                api_key=jooble_api_key,
                base_url=jooble_base_url,
            )
        )

    # Register deterministic job filtering tool when enabled or recent jobs exist.
    if include_filter_tool or recent_jobs is not None:
        registry.register(
            FilterRecentJobsTool(
                recent_jobs=recent_jobs,
                retrieved_at=recent_jobs_retrieved_at,
            )
        )

    # Register tenant-scoped PostgreSQL-backed tracking tools when a DB session is supplied.
    if db is not None:
        registry.register(GetPlacementStatusTool(db=db, user_id=user_id, institution_id=institution_id))
        registry.register(ListSavedOpportunitiesTool(db=db, user_id=user_id, institution_id=institution_id))
        registry.register(SaveOpportunityTool(db=db, user_id=user_id, institution_id=institution_id))
        registry.register(RemoveSavedOpportunityTool(db=db, user_id=user_id, institution_id=institution_id))
        registry.register(SearchHistoryTool(db=db, user_id=user_id, institution_id=institution_id))
        registry.register(ListApplicationsTool(db=db, user_id=user_id, institution_id=institution_id))
        registry.register(UpsertApplicationTool(db=db, user_id=user_id, institution_id=institution_id))

    return registry