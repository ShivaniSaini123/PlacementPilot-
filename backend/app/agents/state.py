"""Typed Pydantic v2 models representing agent state, plans, observations, and traces."""

from enum import Enum
from typing import Any, Dict, List, Optional
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

MIN_ITERATIONS = 1
MAX_ITERATIONS = 20


def validate_max_iterations(
    value: Any,
    *,
    field_name: str = "max_iterations",
) -> int:
    """Strictly validate max_iterations as an int in [1, 20], rejecting bool/float/str."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(
            f"{field_name} must be an integer between {MIN_ITERATIONS} and "
            f"{MAX_ITERATIONS}, got {type(value).__name__}."
        )
    if not (MIN_ITERATIONS <= value <= MAX_ITERATIONS):
        raise ValueError(
            f"{field_name} must be between {MIN_ITERATIONS} and {MAX_ITERATIONS}, "
            f"got {value}."
        )
    return value


def validate_iteration_count(value: Any) -> int:
    """Strictly validate iteration_count as a non-negative integer (no bool/float/str)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(
            f"iteration_count must be a non-negative integer, got {type(value).__name__}."
        )
    if value < 0:
        raise ValueError(f"iteration_count must be >= 0, got {value}.")
    return value


class AgentStatus(str, Enum):
    """Lifecycle status of an agent execution run."""

    PENDING = "pending"
    PLANNING = "planning"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class StepStatus(str, Enum):
    """Execution status of an individual plan step or tool invocation."""

    PENDING = "pending"
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"


class EvaluationDecision(str, Enum):
    """Decision returned by the evaluator after observing a step result."""

    CONTINUE = "continue"
    REPLAN = "replan"
    COMPLETE = "complete"
    FAIL = "fail"


class StudentProfile(BaseModel):
    """Structured student academic profile used for eligibility checks."""

    cgpa: float = Field(..., ge=0.0, le=10.0, description="Student CGPA (0.0 to 10.0).")
    branch: str = Field(..., min_length=1, description="Student academic branch.")
    active_backlogs: int = Field(
        default=0,
        ge=0,
        description="Count of active academic backlogs.",
    )


class PlanStep(BaseModel):
    """A single structured step produced by the planner."""

    step_id: int = Field(..., ge=1, description="1-based sequential identifier of the step.")
    tool_name: str = Field(..., min_length=1, description="Registered tool to invoke.")
    tool_arguments: Dict[str, Any] = Field(
        default_factory=dict,
        description="Arguments to validate and pass to the tool.",
    )
    purpose: str = Field(..., min_length=1, description="Why this step is needed.")
    status: StepStatus = Field(default=StepStatus.PENDING)
    requires_replan: bool = Field(
        default=False,
        description="True if tool arguments must be populated from earlier observations before execution.",
    )


class Observation(BaseModel):
    """Structured observation recorded after attempting a step."""

    step_number: int = Field(..., ge=1)
    tool_name: str
    success: bool
    summary: str
    data: Dict[str, Any] = Field(default_factory=dict)
    error: Optional[str] = None


class ExecutionTraceEntry(BaseModel):
    """Structured record of one agent iteration or tool execution attempt."""

    step_number: int = Field(..., ge=1)
    iteration: Optional[int] = Field(default=None, ge=1)
    decision_action: Optional[str] = Field(default=None)
    decision_reasoning: Optional[str] = Field(default=None)
    tool_name: Optional[str] = Field(default=None)
    tool_arguments: Dict[str, Any] = Field(default_factory=dict)
    status: StepStatus
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


class EvaluationResult(BaseModel):
    """Output of the evaluator explaining what the agent loop should do next."""

    decision: EvaluationDecision
    reason: str


class AgentState(BaseModel):
    """Complete typed state tracked throughout a single agent run."""

    run_id: str = Field(default_factory=lambda: str(uuid4()))
    goal: str = Field(..., min_length=1)
    student_profile: Optional[StudentProfile] = None
    plan: List[PlanStep] = Field(default_factory=list)
    current_step_index: int = Field(default=0, ge=0)
    status: AgentStatus = Field(default=AgentStatus.PENDING)
    execution_trace: List[ExecutionTraceEntry] = Field(default_factory=list)
    observations: List[Observation] = Field(default_factory=list)
    final_response: Optional[str] = None
    iteration_count: int = Field(default=0, ge=0)
    max_iterations: int = Field(default=5, ge=MIN_ITERATIONS, le=MAX_ITERATIONS)
    errors: List[str] = Field(default_factory=list)
    error_code: Optional[str] = None

    @field_validator("max_iterations", mode="before")
    @classmethod
    def _validate_max_iterations_field(cls, value: Any) -> int:
        return validate_max_iterations(value, field_name="max_iterations")

    @field_validator("iteration_count", mode="before")
    @classmethod
    def _validate_iteration_count_field(cls, value: Any) -> int:
        return validate_iteration_count(value)

    @property
    def current_step(self) -> Optional[PlanStep]:
        """Return the active step if one remains in the plan."""
        if 0 <= self.current_step_index < len(self.plan):
            return self.plan[self.current_step_index]
        return None
