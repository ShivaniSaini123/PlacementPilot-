
"""Pydantic v2 request and sanitized response schemas for the agent HTTP API."""

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

from app.agents.state import (
    AgentState,
    AgentStatus,
    MAX_ITERATIONS,
    MIN_ITERATIONS,
    StepStatus,
    StudentProfile,
    validate_max_iterations,
)


class AgentRunRequest(BaseModel):
    """Request payload for POST /api/agent/run."""

    goal: str = Field(
        ...,
        min_length=3,
        description="The placement-related goal for the agent to execute.",
        examples=[
            "Check whether a student is eligible for the sample placement opportunity"
        ],
    )
    student_profile: Optional[StudentProfile] = Field(
        default=None,
        description="Student academic details required for eligibility checks.",
    )
    max_iterations: int = Field(
        default=5,
        ge=MIN_ITERATIONS,
        le=MAX_ITERATIONS,
        description="Maximum number of agent loop iterations permitted (1-20).",
    )

    @field_validator("max_iterations", mode="before")
    @classmethod
    def _validate_request_max_iterations(cls, value: Any) -> int:
        return validate_max_iterations(value, field_name="max_iterations")


class PublicPlanStep(BaseModel):
    """Plan metadata safe to expose through the HTTP API."""

    step_id: int
    tool_name: str
    purpose: str
    status: StepStatus
    requires_replan: bool


class PublicExecutionTraceEntry(BaseModel):
    """Execution metadata without internal reasoning or raw tool arguments."""

    step_number: int
    iteration: Optional[int] = None
    decision_action: Optional[str] = None
    tool_name: Optional[str] = None
    status: StepStatus
    duration_ms: Optional[float] = None
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


class PublicObservation(BaseModel):
    """Sanitized observation returned to API clients."""

    step_number: int
    tool_name: str
    success: bool
    summary: str
    data: Dict[str, Any] = Field(default_factory=dict)
    error: Optional[str] = None


_SAFE_PUBLIC_ERROR_MESSAGES: Dict[str, str] = {
    "STUDENT_PROFILE_REQUIRED": (
        "A student profile (CGPA, branch, and active backlogs) is required to "
        "evaluate placement eligibility."
    ),
    "PLACEMENT_OVERVIEW_REQUIRED": (
        "Placement opportunity criteria must be retrieved before evaluating eligibility."
    ),
    "ELIGIBILITY_CHECK_REQUIRED": (
        "Eligibility could not be confirmed because a deterministic eligibility "
        "evaluation did not complete."
    ),
    "MAX_ITERATIONS_EXCEEDED": (
        "The agent reached its maximum iteration limit before completing the goal."
    ),
    "LLM_RATE_LIMIT_ERROR": (
        "The AI provider rate limit was reached. Please wait briefly and try again."
    ),
    "LLM_DAILY_QUOTA_ERROR": (
        "The daily AI token quota has been reached for the configured Groq account. "
        "Saved opportunities, profile tools, and follow-up filters on cached results remain available."
    ),
    "LLM_CONNECTION_ERROR": (
        "Could not reach the AI provider. Please try again shortly."
    ),
    "LLM_RESPONSE_ERROR": (
        "The AI provider returned an invalid or unexpected response. Please retry or start a fresh chat."
    ),
}

_SAFE_LLM_RESPONSE_CLASSIFICATION_MESSAGES: Dict[str, str] = {
    "payload_too_large": (
        "The request exceeded the AI provider's per-request token limit (HTTP 413). "
        "Please start a fresh chat or shorten your message."
    ),
    "provider_outage": (
        "The AI provider is temporarily unavailable. Please retry in a moment."
    ),
    "empty_content": (
        "The AI provider returned an empty response before completing the answer. "
        "Please retry or rephrase your question."
    ),
    "invalid_request": (
        "The AI provider rejected the model request configuration (HTTP 400). "
        "Please retry or ask an administrator to verify the configured Groq model."
    ),
    "model_not_found": (
        "The configured AI model is unavailable for this provider account (HTTP 404). "
        "Please ask an administrator to update GROQ_MODEL."
    ),
    "missing_choices": (
        "The AI provider returned an incomplete response. Please retry."
    ),
    "malformed_usage": (
        "The AI provider returned malformed response metadata. Please retry."
    ),
}

_DEFAULT_PUBLIC_ERROR_MESSAGE = "The agent could not complete the requested operation."


def build_run_observability_dict(
    *,
    run_metadata: Optional[Dict[str, Any]],
    execution_trace: List[Dict[str, Any]],
    observations: List[Dict[str, Any]],
    error_code: Optional[str],
) -> Dict[str, Any]:
    """Return sanitized observability metadata, deriving safe defaults for legacy runs."""
    if isinstance(run_metadata, dict) and run_metadata:
        return dict(run_metadata)

    tools: List[str] = []
    for obs in observations or []:
        tname = obs.get("tool_name") if isinstance(obs, dict) else None
        if tname and tname not in tools:
            tools.append(tname)
    for entry in execution_trace or []:
        tname = entry.get("tool_name") if isinstance(entry, dict) else None
        if tname and tname not in tools:
            tools.append(tname)

    return {
        "conversation_id": None,
        "provider": None,
        "model": None,
        "execution_mode": "legacy",
        "user_intent": "recorded_run",
        "selected_tools": tools,
        "llm_call_count": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "total_duration_ms": None,
        "error_classification": error_code.lower() if error_code else None,
        "deterministic_fallback_used": False,
    }


class AgentRunResponse(BaseModel):
    """Sanitized response payload returned by POST /api/agent/run."""

    run_id: str
    goal: str
    status: AgentStatus
    plan: List[PublicPlanStep]
    execution_trace: List[PublicExecutionTraceEntry]
    observations: List[PublicObservation]
    final_response: str
    iteration_count: int
    errors: List[str] = Field(default_factory=list)
    error_code: Optional[str] = None
    observability: Optional[Dict[str, Any]] = None

    @classmethod
    def from_state(cls, state: AgentState) -> "AgentRunResponse":
        """Build a sanitized public response without changing internal state."""

        public_plan = [
            PublicPlanStep(
                step_id=step.step_id,
                tool_name=step.tool_name,
                purpose=step.purpose,
                status=step.status,
                requires_replan=step.requires_replan,
            )
            for step in state.plan
        ]

        public_trace = [
            PublicExecutionTraceEntry(
                step_number=entry.step_number,
                iteration=entry.iteration,
                decision_action=entry.decision_action,
                tool_name=entry.tool_name,
                status=entry.status,
                duration_ms=entry.duration_ms,
                result=entry.result if entry.status == StepStatus.SUCCESS else None,
                error=(
                    None
                    if entry.status != StepStatus.FAILED
                    else "The requested operation could not be completed."
                ),
            )
            for entry in state.execution_trace
        ]

        public_observations = [
            PublicObservation(
                step_number=observation.step_number,
                tool_name=observation.tool_name,
                success=observation.success,
                summary=(
                    observation.summary
                    if observation.success
                    else "The requested operation could not be completed."
                ),
                data=observation.data if observation.success else {},
                error=(
                    None
                    if observation.success
                    else "The requested operation could not be completed."
                ),
            )
            for observation in state.observations
        ]

        if state.error_code == "LLM_RESPONSE_ERROR":
            classification = (
                state.observability.error_classification
                if state.observability is not None
                else None
            ) or ""
            public_failure_message = _SAFE_LLM_RESPONSE_CLASSIFICATION_MESSAGES.get(
                classification,
                _SAFE_PUBLIC_ERROR_MESSAGES["LLM_RESPONSE_ERROR"],
            )
        else:
            public_failure_message = _SAFE_PUBLIC_ERROR_MESSAGES.get(
                state.error_code or "",
                _DEFAULT_PUBLIC_ERROR_MESSAGE,
            )

        public_errors = (
            list(state.errors)
            if state.status != AgentStatus.FAILED
            else [public_failure_message]
        )

        public_final_response = (
            state.final_response or ""
            if state.status != AgentStatus.FAILED
            else public_failure_message
        )

        return cls(
            run_id=state.run_id,
            goal=state.goal,
            status=state.status,
            plan=public_plan,
            execution_trace=public_trace,
            observations=public_observations,
            final_response=public_final_response,
            iteration_count=state.iteration_count,
            errors=public_errors,
            error_code=state.error_code,
            observability=state.observability.model_dump(mode="json"),
        )


class AgentRunHistoryItem(BaseModel):
    """Compact representation of a previously stored agent run."""

    run_id: str
    goal: str
    status: AgentStatus
    iteration_count: int
    max_iterations: int
    error_code: Optional[str] = None
    observability: Optional[Dict[str, Any]] = None
    created_at: datetime


class AgentRunDetail(AgentRunHistoryItem):
    """Full persisted agent run returned by the history API."""

    student_profile: Optional[Dict[str, Any]] = None
    plan: List[Dict[str, Any]] = Field(default_factory=list)
    execution_trace: List[Dict[str, Any]] = Field(default_factory=list)
    observations: List[Dict[str, Any]] = Field(default_factory=list)
    final_response: Optional[str] = None
    errors: List[str] = Field(default_factory=list)
