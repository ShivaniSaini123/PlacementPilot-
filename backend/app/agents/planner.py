"""Deterministic rule-based planner for Phase 2 PlacementPilot agent runs."""

from typing import List, Optional

from app.agents.exceptions import AgentError, UnsupportedGoalError
from app.agents.state import AgentState, PlanStep, StudentProfile

ELIGIBILITY_KEYWORDS = (
    "eligible",
    "eligibility",
    "qualify",
    "qualified",
    "can apply",
    "shortlist",
)

OVERVIEW_KEYWORDS = (
    "overview",
    "details",
    "summary",
    "info",
    "information",
    "criteria",
    "rounds",
    "requirements",
)

PLACEMENT_CONTEXT_KEYWORDS = (
    "placement",
    "opportunity",
    "sample",
    "company",
    "role",
    "drive",
    "job",
    "internship",
)


class DeterministicPlanner:
    """Converts supported placement goals into structured executable plan steps."""

    def __init__(self, default_opportunity_id: str = "demo-swe-2026") -> None:
        self.default_opportunity_id = default_opportunity_id

    def create_plan(
        self,
        goal: str,
        student_profile: Optional[StudentProfile] = None,
    ) -> List[PlanStep]:
        """Build a structured plan for a supported goal or raise UnsupportedGoalError."""
        normalized_goal = goal.strip().lower()
        if not normalized_goal:
            raise UnsupportedGoalError("User goal cannot be empty.")

        has_context = any(
            keyword in normalized_goal for keyword in PLACEMENT_CONTEXT_KEYWORDS
        )
        asks_eligibility = any(
            keyword in normalized_goal for keyword in ELIGIBILITY_KEYWORDS
        )
        asks_overview = any(
            keyword in normalized_goal for keyword in OVERVIEW_KEYWORDS
        )

        if asks_eligibility and has_context:
            if student_profile is None:
                raise UnsupportedGoalError(
                    "Checking eligibility requires a 'student_profile' containing "
                    "cgpa, branch, and active_backlogs."
                )
            return [
                PlanStep(
                    step_id=1,
                    tool_name="get_placement_overview",
                    tool_arguments={"opportunity_id": self.default_opportunity_id},
                    purpose=(
                        "Retrieve the demonstration placement opportunity overview "
                        "and its eligibility criteria."
                    ),
                    requires_replan=False,
                ),
                PlanStep(
                    step_id=2,
                    tool_name="check_eligibility",
                    tool_arguments={},
                    purpose=(
                        "Evaluate the student's profile against the retrieved "
                        "eligibility criteria using deterministic rules."
                    ),
                    requires_replan=True,
                ),
            ]

        if asks_overview and has_context:
            return [
                PlanStep(
                    step_id=1,
                    tool_name="get_placement_overview",
                    tool_arguments={"opportunity_id": self.default_opportunity_id},
                    purpose="Retrieve the demonstration placement opportunity overview.",
                    requires_replan=False,
                )
            ]

        raise UnsupportedGoalError(
            f"Unsupported goal: '{goal}'. Phase 2 supports deterministic goals "
            "for retrieving the sample placement opportunity overview or checking "
            "student eligibility for the sample placement opportunity."
        )

    def replan(self, state: AgentState) -> List[PlanStep]:
        """Update pending plan steps using structured observations from earlier steps."""
        updated_plan = [step.model_copy(deep=True) for step in state.plan]
        if state.current_step_index >= len(updated_plan):
            return updated_plan

        next_step = updated_plan[state.current_step_index]
        if not next_step.requires_replan:
            return updated_plan

        if next_step.tool_name == "check_eligibility":
            if state.student_profile is None:
                raise AgentError(
                    "Cannot replan 'check_eligibility' without a student_profile."
                )

            overview_obs = next(
                (
                    obs
                    for obs in reversed(state.observations)
                    if obs.tool_name == "get_placement_overview" and obs.success
                ),
                None,
            )
            if overview_obs is None:
                raise AgentError(
                    "Cannot replan 'check_eligibility': no successful "
                    "'get_placement_overview' observation is available."
                )

            criteria = overview_obs.data.get("eligibility_criteria")
            if not isinstance(criteria, dict):
                raise AgentError(
                    "Cannot replan 'check_eligibility': 'eligibility_criteria' "
                    "missing from placement overview observation."
                )

            next_step.tool_arguments = {
                "student_cgpa": state.student_profile.cgpa,
                "required_min_cgpa": criteria["min_cgpa"],
                "student_branch": state.student_profile.branch,
                "eligible_branches": criteria["eligible_branches"],
                "active_backlogs": state.student_profile.active_backlogs,
                "max_allowed_backlogs": criteria.get("max_active_backlogs", 0),
            }
            next_step.requires_replan = False
            return updated_plan

        raise AgentError(
            f"No replanning rule defined for step {next_step.step_id} "
            f"('{next_step.tool_name}')."
        )
