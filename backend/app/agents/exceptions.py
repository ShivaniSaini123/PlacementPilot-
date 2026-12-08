"""Custom exception hierarchy for the PlacementPilot agent engine."""


class AgentError(Exception):
    """Base exception for all agent engine errors."""


class ToolError(AgentError):
    """Base exception for tool registration, validation, and execution errors."""


class DuplicateToolError(ToolError):
    """Raised when attempting to register a tool with a name already in use."""


class ToolNotFoundError(ToolError):
    """Raised when a requested tool does not exist in the tool registry."""


class ToolValidationError(ToolError):
    """Raised when arguments passed to a tool fail schema validation."""


class ToolExecutionError(ToolError):
    """Raised when a tool encounters an error during execution."""


class UnsupportedGoalError(AgentError):
    """Raised when the planner cannot generate a valid plan for the user goal."""


class MaxIterationsExceededError(AgentError):
    """Raised when an agent run reaches its configured maximum iteration limit."""


class DecisionProtocolError(AgentError):
    """Base exception for LLM agent decision protocol errors."""


class DecisionParseError(DecisionProtocolError):
    """Raised when raw LLM output cannot be parsed as a single JSON object."""


class InvalidDecisionError(DecisionProtocolError):
    """Raised when a parsed LLM decision violates protocol schema or rules."""
