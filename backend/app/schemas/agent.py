"""Pydantic v2 request and response schemas for the agent HTTP API."""

from typing import List, Optional

from pydantic import BaseModel, Field

from app.agents.state import (
    AgentState,
    AgentStatus,
    ExecutionTraceEntry,
    Observation,
    PlanStep,
    StudentProfile,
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
        ge=1,
        le=20,
        description="Maximum number of agent loop iterations permitted.",
    )


class AgentRunResponse(BaseModel):
    """Structured response payload returned by POST /api/agent/run."""

    run_id: str
    goal: str
    status: AgentStatus
    plan: List[PlanStep]
    execution_trace: List[ExecutionTraceEntry]
    observations: List[Observation]
    final_response: str
    iteration_count: int
    errors: List[str] = Field(default_factory=list)

    @classmethod
    def from_state(cls, state: AgentState) -> "AgentRunResponse":
        """Build an API response directly from the final AgentState."""
        return cls(
            run_id=state.run_id,
            goal=state.goal,
            status=state.status,
            plan=state.plan,
            execution_trace=state.execution_trace,
            observations=state.observations,
            final_response=state.final_response or "",
            iteration_count=state.iteration_count,
            errors=state.errors,
        )
