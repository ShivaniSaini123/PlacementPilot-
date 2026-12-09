"""Base tool abstraction and structured tool execution result model."""

from abc import ABC, abstractmethod
from typing import Any, Dict, Optional, Type

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents.exceptions import ToolExecutionError, ToolValidationError


class ToolInput(BaseModel):
    """Base Pydantic schema for tool inputs; strictly forbids unexpected extra fields."""

    model_config = ConfigDict(extra="forbid")


class ToolResult(BaseModel):
    """Structured result returned by every tool execution."""

    tool_name: str = Field(..., min_length=1)
    success: bool
    data: Dict[str, Any] = Field(default_factory=dict)
    error: Optional[str] = None


class BaseTool(ABC):
    """Abstract base class for all tools executable by the PlacementPilot agent."""

    name: str
    description: str
    input_schema: Type[BaseModel]

    def validate_arguments(self, raw_arguments: Dict[str, Any]) -> BaseModel:
        """Validate raw keyword arguments against the tool's Pydantic input schema."""
        if not isinstance(raw_arguments, dict):
            raise ToolValidationError(
                f"Tool '{self.name}' expects a dictionary of arguments, "
                f"received {type(raw_arguments).__name__}."
            )

        # Defense-in-depth: reject unexpected extra keys even if a custom tool schema
        # inherits from BaseModel directly instead of ToolInput.
        if self.input_schema.model_config.get("extra") != "allow":
            allowed_keys = set(self.input_schema.model_fields.keys())
            for field_info in self.input_schema.model_fields.values():
                if field_info.alias:
                    allowed_keys.add(field_info.alias)
            extra_keys = sorted(set(raw_arguments.keys()) - allowed_keys)
            if extra_keys:
                raise ToolValidationError(
                    f"Invalid arguments for tool '{self.name}': "
                    f"unexpected extra field(s): {', '.join(extra_keys)}."
                )

        try:
            return self.input_schema.model_validate(raw_arguments)
        except ValidationError as exc:
            error_details = "; ".join(
                f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}"
                for err in exc.errors()
            )
            raise ToolValidationError(
                f"Invalid arguments for tool '{self.name}': {error_details}"
            ) from exc

    def run(self, raw_arguments: Dict[str, Any]) -> ToolResult:
        """Validate arguments and execute the tool safely."""
        validated_args = self.validate_arguments(raw_arguments)
        try:
            result = self.execute(validated_args)
        except (ToolValidationError, ToolExecutionError):
            raise
        except Exception:
            raise ToolExecutionError(
                f"Tool '{self.name}' encountered an unexpected execution error."
            ) from None

        if not result.success:
            raise ToolExecutionError(
                result.error or f"Tool '{self.name}' reported an unsuccessful result."
            )
        return result

    @abstractmethod
    def execute(self, arguments: BaseModel) -> ToolResult:
        """Execute the tool with validated arguments and return a ToolResult."""

    def to_metadata(self) -> Dict[str, Any]:
        """Return tool metadata and JSON schema for introspection or future LLM binding."""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema.model_json_schema(),
        }
