"""Pydantic v2 request and response schemas for the agent HTTP API."""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

from app.agents.state import (
    AgentState,
    AgentStatus,
    MAX_ITERATIONS,
    MIN_ITERATIONS,
    StepStatus,
    validate_max_iterations,
    StudentProfile,
)


PUBLIC_OPERATION_ERROR = "The requested operation could not be completed."
PUBLIC_AGENT_ERROR = "The agent could not complete the requested operation."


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
    """Safe plan metadata exposed by the HTTP API."""

    step_id: int
    tool_name: str
    purpose: str
    requires_replan: bool = False


class PublicExecutionTraceEntry(BaseModel):
    """Sanitized execution trace entry exposed by the HTTP API."""

    step_number: int
    iteration: Optional[int] = None
    decision_action: Optional[str] = None
    tool_name: Optional[str] = None
    status: StepStatus
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


class PublicObservation(BaseModel):
    """Sanitized tool observation exposed by the HTTP API."""

    step_number: int
    tool_name: str
    success: bool
    summary: str
    data: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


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

    @classmethod
    def from_state(cls, state: AgentState) -> "AgentRunResponse":
        """Convert internal agent state into a sanitized public response."""

        failed = state.status == AgentStatus.FAILED

        public_plan = [
            PublicPlanStep(
                step_id=step.step_id,
                tool_name=step.tool_name,
                purpose=step.purpose,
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
                result=(
                    entry.result
                    if entry.status == StepStatus.SUCCESS
                    else None
                ),
                error=(
                    None
                    if entry.status == StepStatus.SUCCESS
                    else PUBLIC_OPERATION_ERROR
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
                    else PUBLIC_OPERATION_ERROR
                ),
                data=observation.data if observation.success else None,
                error=(
                    None
                    if observation.success
                    else PUBLIC_OPERATION_ERROR
                ),
            )
            for observation in state.observations
        ]

        return cls(
            run_id=state.run_id,
            goal=state.goal,
            status=state.status,
            plan=public_plan,
            execution_trace=public_trace,
            observations=public_observations,
            final_response=(
                PUBLIC_AGENT_ERROR
                if failed
                else state.final_response or ""
            ),
            iteration_count=state.iteration_count,
            errors=[PUBLIC_AGENT_ERROR] if failed else [],
            error_code=state.error_code,
        )
