"""Typed Pydantic v2 models representing agent state, plans, observations, and traces."""

from enum import Enum
from typing import Any, Dict, List, Optional
from uuid import uuid4

from pydantic import BaseModel, Field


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
    """Structured record of one tool execution attempt for auditability and UI display."""

    step_number: int = Field(..., ge=1)
    tool_name: str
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
    max_iterations: int = Field(default=5, ge=1)
    errors: List[str] = Field(default_factory=list)
    error_code: Optional[str] = None

    @property
    def current_step(self) -> Optional[PlanStep]:
        """Return the active step if one remains in the plan."""
        if 0 <= self.current_step_index < len(self.plan):
            return self.plan[self.current_step_index]
        return None
