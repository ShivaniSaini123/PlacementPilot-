"""Structured LLM agent decision schema and strict JSON decision parser."""

import json
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from app.agents.exceptions import DecisionParseError, InvalidDecisionError
from app.models.llm_base import LLMResponse


class DecisionAction(str, Enum):
    """Permitted next actions an LLM decision may propose."""

    CALL_TOOL = "call_tool"
    FINAL_ANSWER = "final_answer"


class AgentDecision(BaseModel):
    """Strictly validated decision proposed by an LLM (never auto-executed)."""

    model_config = ConfigDict(extra="forbid")

    action: DecisionAction = Field(
        ...,
        description="Next action: either 'call_tool' or 'final_answer'.",
    )
    tool_name: Optional[str] = Field(
        default=None,
        description="Registered tool name to invoke when action is 'call_tool'.",
    )
    arguments: Dict[str, Any] = Field(
        default_factory=dict,
        description="Dictionary of arguments for the selected tool.",
    )
    final_answer: Optional[str] = Field(
        default=None,
        description="Final user-facing answer when action is 'final_answer'.",
    )
    reasoning: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="Short explanation of why this decision was chosen.",
    )

    @field_validator("arguments", mode="before")
    @classmethod
    def _validate_arguments_is_dict(cls, value: Any) -> Dict[str, Any]:
        """Reject any non-dictionary arguments payload (including lists or None)."""
        if not isinstance(value, dict):
            raise ValueError(
                f"arguments must be a dictionary, received {type(value).__name__}."
            )
        return value

    @field_validator("reasoning", mode="before")
    @classmethod
    def _validate_reasoning(cls, value: Any) -> str:
        """Require reasoning to be a non-empty string."""
        if not isinstance(value, str) or not value.strip():
            raise ValueError("reasoning must be a non-empty string.")
        return value.strip()

    @field_validator("tool_name", "final_answer", mode="before")
    @classmethod
    def _validate_optional_text_fields(cls, value: Any) -> Optional[str]:
        """Allow None or string values; reject non-string types such as numbers or lists."""
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError(
                f"Expected a string or null, received {type(value).__name__}."
            )
        return value.strip()

    @model_validator(mode="after")
    def _validate_action_constraints(self) -> "AgentDecision":
        """Enforce cross-field invariants for tool-call vs final-answer decisions."""
        if self.action == DecisionAction.CALL_TOOL:
            if not self.tool_name:
                raise ValueError(
                    "tool_name must be a non-empty string when action is 'call_tool'."
                )
            if self.final_answer is not None:
                raise ValueError(
                    "final_answer must be null when action is 'call_tool'."
                )
        elif self.action == DecisionAction.FINAL_ANSWER:
            if not self.final_answer:
                raise ValueError(
                    "final_answer must be a non-empty string when action is 'final_answer'."
                )
            if self.tool_name is not None:
                raise ValueError(
                    "tool_name must be null when action is 'final_answer'."
                )
            if self.arguments:
                raise ValueError(
                    "arguments must be empty when action is 'final_answer'."
                )
        return self


def _reject_duplicate_json_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    """Build a dict from JSON key-value pairs while rejecting duplicate keys at any depth."""
    obj: Dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise DecisionParseError(
                "Model output contains duplicate JSON object keys."
            )
        obj[key] = value
    return obj


def _reject_non_standard_json_constant(constant: str) -> Any:
    """Reject non-standard JSON constants (NaN, Infinity, -Infinity)."""
    raise DecisionParseError(
        "Model output contains non-standard JSON numeric constants (NaN or Infinity)."
    )


class LLMDecisionParser:
    """Strictly parses and validates JSON decisions produced by a BaseLLMClient.

    This parser never silently repairs malformed output and never executes tools.
    Security enforcement for tool calls relies on strict JSON parsing, Pydantic
    validation, and an explicit registered-tool allow-list.
    """

    def parse(
        self,
        raw_output: Union[str, LLMResponse],
        *,
        allowed_tools: Optional[Iterable[str]] = None,
    ) -> AgentDecision:
        """Parse an LLMResponse or raw JSON string into a validated AgentDecision."""
        if isinstance(raw_output, LLMResponse):
            text = raw_output.content
        elif isinstance(raw_output, str):
            text = raw_output
        else:
            raise DecisionParseError(
                f"Expected LLMResponse or str, received {type(raw_output).__name__}."
            )

        stripped = text.strip()
        if not stripped:
            raise DecisionParseError("Model output is empty; expected a JSON object.")

        try:
            payload = json.loads(
                stripped,
                object_pairs_hook=_reject_duplicate_json_keys,
                parse_constant=_reject_non_standard_json_constant,
            )
        except DecisionParseError:
            raise
        except json.JSONDecodeError:
            raise DecisionParseError(
                "Model output is not valid JSON. Malformed output is rejected without repair."
            ) from None

        if not isinstance(payload, dict):
            raise DecisionParseError(
                f"Model output must be a single JSON object, received {type(payload).__name__}."
            )

        try:
            decision = AgentDecision.model_validate(payload)
        except ValidationError as exc:
            details = "; ".join(
                f"{'.'.join(str(part) for part in err['loc']) or 'decision'}: {err['msg']}"
                for err in exc.errors()
            )
            raise InvalidDecisionError(f"Invalid agent decision: {details}") from None

        if decision.action == DecisionAction.CALL_TOOL:
            if allowed_tools is None:
                raise InvalidDecisionError(
                    "A 'call_tool' decision requires an explicit allowed_tools allow-list."
                )
            allowed_set = set(allowed_tools)
            if decision.tool_name not in allowed_set:
                raise InvalidDecisionError(
                    f"Tool '{decision.tool_name}' is not in the registered tool set."
                )

        return decision
