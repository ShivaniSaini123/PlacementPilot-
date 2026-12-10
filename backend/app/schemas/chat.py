"""Pydantic v2 schemas for the PlacementPilot conversational chat and profile APIs."""

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.agents.state import (
    AgentStatus,
    MAX_ITERATIONS,
    MIN_ITERATIONS,
    StudentProfile,
    validate_max_iterations,
)
from app.schemas.agent import PublicObservation


class ChatMessageRequest(BaseModel):
    """Request payload for POST /api/chat."""

    message: str = Field(
        ...,
        min_length=1,
        max_length=2000,
        description="Natural-language user message about jobs, internships, eligibility, or applications.",
    )
    conversation_id: Optional[str] = Field(
        default=None,
        max_length=36,
        description="Existing conversation UUID to continue; omitted to start a new session.",
    )
    student_profile: Optional[StudentProfile] = Field(
        default=None,
        description="Optional inline student profile overriding any saved profile for this turn.",
    )
    max_iterations: int = Field(
        default=6,
        ge=MIN_ITERATIONS,
        le=MAX_ITERATIONS,
        description="Maximum agent reasoning/tool iterations allowed (1-20).",
    )

    @field_validator("message", mode="before")
    @classmethod
    def _strip_message(cls, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("message must be a non-empty string.")
        return value.strip()

    @field_validator("max_iterations", mode="before")
    @classmethod
    def _validate_iterations(cls, value: Any) -> int:
        return validate_max_iterations(value, field_name="max_iterations")


class ChatMessageItem(BaseModel):
    """Persisted user or assistant message in a conversation."""

    id: int
    role: str
    content: str
    run_id: Optional[str] = None
    structured_data: Optional[Dict[str, Any]] = None
    created_at: datetime


class ChatResponse(BaseModel):
    """Structured response returned by POST /api/chat."""

    conversation_id: str
    run_id: str
    status: AgentStatus
    reply: str
    tools_used: List[str] = Field(default_factory=list)
    jobs: List[Dict[str, Any]] = Field(default_factory=list)
    jobs_retrieved_at: Optional[str] = None
    eligibility: Optional[Dict[str, Any]] = None
    applications: List[Dict[str, Any]] = Field(default_factory=list)
    saved_opportunities: List[Dict[str, Any]] = Field(default_factory=list)
    placement_status: Optional[Dict[str, Any]] = None
    observations: List[PublicObservation] = Field(default_factory=list)
    iteration_count: int = 0
    error_code: Optional[str] = None
    errors: List[str] = Field(default_factory=list)
    created_at: datetime


class ConversationSummary(BaseModel):
    """Compact metadata for listing saved conversations."""

    conversation_id: str
    title: str
    message_count: int
    created_at: datetime
    updated_at: datetime


class ConversationDetail(BaseModel):
    """Complete conversation history returned by GET /api/chat/{conversation_id}."""

    conversation_id: str
    title: str
    created_at: datetime
    updated_at: datetime
    messages: List[ChatMessageItem] = Field(default_factory=list)


class StudentProfilePayload(StudentProfile):
    """Request/response schema for persistent student profile management."""

    model_config = ConfigDict(extra="forbid")

    full_name: Optional[str] = Field(default=None, max_length=120)
    student_identifier: Optional[str] = Field(default=None, max_length=64)
    phone_number: Optional[str] = Field(default=None, max_length=24)
    grading_scale: str = Field(default="10.0", max_length=20)
    historical_backlogs: Optional[int] = Field(default=None, ge=0, le=100)
    class_10_percentage: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    class_12_percentage: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    education_gap_years: Optional[int] = Field(default=None, ge=0, le=20)
