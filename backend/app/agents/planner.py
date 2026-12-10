"""Deterministic rule-based planner for Phase 2 PlacementPilot agent runs."""

import re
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

# Interview, coding, and general career-preparation phrasing that should NOT
# falsely trigger the deterministic campus placement eligibility guard.
_INTERVIEW_PREP_RE = re.compile(
    r"\b("
    r"how\s+(?:do\s+i|to|can\s+i)\s+(?:qualify|get\s+shortlisted|crack|prepare|pass|clear)"
    r"|technical\s+interview|coding\s+interview|system\s+design|mock\s+interview"
    r"|interview\s+(?:prep|preparation|tips|questions|rounds?)"
    r"|coding\s+(?:round|assessment|test|practice)"
    r"|prepare\s+for\b|preparation\s+(?:plan|roadmap|tips|guide)"
    r"|study\s+plan|resume\s+tips|\bdsa\b|data\s+structures|algorithms?"
    r")\b",
    re.IGNORECASE,
)

# Unambiguous explicit eligibility-evaluation requests.
_EXPLICIT_ELIGIBILITY_COMMAND_RE = re.compile(
    r"\b("
    r"check\s+(?:my|the\s+student'?s?|this\s+student'?s?|student)?\s*eligibility"
    r"|evaluate\s+(?:my|the\s+student'?s?|this\s+student'?s?|student)?\s*eligibility"
    r"|am\s+i\s+eligible"
    r"|check\s+whether\b.{0,80}\b(?:eligible|qualify|qualified)"
    r")\b",
    re.IGNORECASE,
)

_ELIGIBILITY_WORD_RE = re.compile(r"\b(?:eligible|eligibility|ineligible)\b", re.IGNORECASE)

# Explicit campus-criteria / specific-opportunity target signals.
_ELIGIBILITY_TARGET_RE = re.compile(
    r"\b("
    r"opportunity|opportunities|placement|sample|drive|notice"
    r"|cgpa|cpi|backlog|backlogs|branch|branches|cutoff|criteria"
    r"|this\s+(?:role|position|internship|job|company|opening|drive|notice)"
    r"|these\s+(?:roles|positions|internships|jobs|opportunities|openings)"
    r"|for\s+this"
    r")\b",
    re.IGNORECASE,
)

# Personal or student-scoped framing for eligibility verdicts.
_PERSONAL_OR_STUDENT_FRAMING_RE = re.compile(
    r"\b("
    r"am\s+i|do\s+i|can\s+i|will\s+i|my\s+|for\s+me"
    r"|student|students|branch|cgpa|cpi|backlog|backlogs|check\s+whether"
    r"|can\s+(?:a|an)\s+[a-z0-9 &/.-]{1,40}\s+(?:student|candidate|graduate)"
    r"|is\s+(?:a|an)\s+[a-z0-9 &/.-]{1,40}\s+(?:student|candidate|graduate)"
    r"|are\s+[a-z0-9 &/.-]{1,40}\s+students"
    r")\b",
    re.IGNORECASE,
)

# Strict personal/student verdict forms for ambiguous words ("qualify", "apply", "shortlist").
_QUALIFY_OR_APPLY_VERDICT_RE = re.compile(
    r"\b("
    r"do\s+i\s+qualify|am\s+i\s+qualified"
    r"|does\s+(?:this|the)\s+student\s+qualify|is\s+(?:this|the)\s+student\s+qualified"
    r"|can\s+i\s+apply"
    r"|can\s+(?:a|an)\s+[a-z0-9 &/.-]{1,40}\s+(?:student|candidate|graduate)s?\s+(?:apply|qualify)"
    r"|are\s+[a-z0-9 &/.-]{1,40}\s+students?\s+(?:allowed|eligible|qualified)"
    r"|will\s+i\s+(?:qualify|be\s+shortlisted)|eligible\s+to\s+be\s+shortlisted"
    r")\b",
    re.IGNORECASE,
)

_EXPLICIT_CRITERIA_SIGNALS_RE = re.compile(
    r"\b(?:cgpa|cpi|backlog|backlogs|branch\s+eligibility|sample\s+placement|placement\s+notice|eligibility\s+criteria)\b",
    re.IGNORECASE,
)


def is_personal_eligibility_request(goal: str) -> bool:
    """Distinguish genuine student/opportunity eligibility checks from interview prep.

    Returns True only when the user asks to evaluate personal or student-branch
    placement eligibility for a specific opportunity, notice, or explicit academic
    criteria — never for general interview, DSA, coding, or career-prep questions
    that happen to contain words such as 'qualify' or 'shortlist'.
    """
    normalized = " ".join((goal or "").strip().lower().split())
    if not normalized:
        return False

    if _EXPLICIT_ELIGIBILITY_COMMAND_RE.search(normalized):
        return True

    # Exclude general interview/coding/career preparation queries unless the user
    # also explicitly asks for an academic-criteria eligibility check.
    if _INTERVIEW_PREP_RE.search(normalized):
        return bool(
            _EXPLICIT_CRITERIA_SIGNALS_RE.search(normalized)
            and (
                _ELIGIBILITY_WORD_RE.search(normalized)
                or _QUALIFY_OR_APPLY_VERDICT_RE.search(normalized)
            )
        )

    if _ELIGIBILITY_WORD_RE.search(normalized) and (
        _ELIGIBILITY_TARGET_RE.search(normalized)
        or _PERSONAL_OR_STUDENT_FRAMING_RE.search(normalized)
    ):
        return True

    if _QUALIFY_OR_APPLY_VERDICT_RE.search(normalized) and _ELIGIBILITY_TARGET_RE.search(
        normalized
    ):
        return True

    return False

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
        asks_eligibility = is_personal_eligibility_request(normalized_goal)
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
