"""Central registry for discovering, validating, and retrieving agent tools."""

import re
from typing import Any, Dict, List

from app.agents.exceptions import (
    DuplicateToolError,
    ToolNotFoundError,
    ToolValidationError,
)
from app.tools.base import BaseTool

VALID_TOOL_NAME_PATTERN = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]*$")


class ToolRegistry:
    """Stores and manages all tools available to the agent engine."""

    def __init__(self) -> None:
        self._tools: Dict[str, BaseTool] = {}

    def register(self, tool: BaseTool) -> None:
        """Register a tool under its unique, validated name."""
        if not isinstance(tool, BaseTool):
            raise ToolValidationError(
                f"Expected a BaseTool instance, received {type(tool).__name__}."
            )

        raw_name = getattr(tool, "name", None)
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ToolValidationError(
                "Tool must define a non-empty string 'name'."
            )

        if not VALID_TOOL_NAME_PATTERN.match(raw_name):
            raise ToolValidationError(
                f"Invalid tool name '{raw_name}'. Tool names must start with a "
                "letter and contain only letters, digits, underscores, or hyphens "
                "without spaces."
            )

        if raw_name in self._tools:
            raise DuplicateToolError(
                f"Tool '{raw_name}' is already registered."
            )
        self._tools[raw_name] = tool

    def get(self, tool_name: str) -> BaseTool:
        """Retrieve a registered tool by name or raise ToolNotFoundError."""
        if tool_name not in self._tools:
            available = ", ".join(self.list_names()) or "none"
            raise ToolNotFoundError(
                f"Unknown tool '{tool_name}'. Available tools: {available}."
            )
        return self._tools[tool_name]

    def has(self, tool_name: str) -> bool:
        """Return True if a tool with the given name is registered."""
        return tool_name in self._tools

    def list_tools(self) -> List[BaseTool]:
        """Return all registered tool instances in registration order."""
        return list(self._tools.values())

    def list_names(self) -> List[str]:
        """Return the names of all registered tools."""
        return list(self._tools.keys())

    def describe_tools(self) -> List[Dict[str, Any]]:
        """Return structured metadata for every registered tool."""
        return [tool.to_metadata() for tool in self._tools.values()]
