"""Unit tests for the ToolRegistry."""

import pytest
from pydantic import BaseModel

from app.agents.exceptions import (
    DuplicateToolError,
    ToolNotFoundError,
    ToolValidationError,
)
from app.tools.base import BaseTool, ToolResult
from app.tools.placement_tools import (
    CheckEligibilityTool,
    GetPlacementOverviewTool,
    create_default_tool_registry,
)
from app.tools.registry import ToolRegistry


class _EmptyNameInput(BaseModel):
    value: str = "test"


class _EmptyNameTool(BaseTool):
    name = "   "
    description = "Invalid tool with blank name."
    input_schema = _EmptyNameInput

    def execute(self, arguments: BaseModel) -> ToolResult:
        return ToolResult(tool_name=self.name, success=True, data={})


def test_register_and_retrieve_tools() -> None:
    """Registered tools should be retrievable by name and listed in order."""
    registry = ToolRegistry()
    overview_tool = GetPlacementOverviewTool()
    eligibility_tool = CheckEligibilityTool()

    registry.register(overview_tool)
    registry.register(eligibility_tool)

    assert registry.has("get_placement_overview") is True
    assert registry.has("check_eligibility") is True
    assert registry.has("nonexistent_tool") is False
    assert registry.get("get_placement_overview") is overview_tool
    assert registry.get("check_eligibility") is eligibility_tool
    assert registry.list_names() == ["get_placement_overview", "check_eligibility"]
    assert len(registry.list_tools()) == 2

    metadata = registry.describe_tools()
    assert len(metadata) == 2
    assert metadata[0]["name"] == "get_placement_overview"
    assert "input_schema" in metadata[0]


def test_duplicate_tool_registration_raises_error() -> None:
    """Registering two tools with the same name must raise DuplicateToolError."""
    registry = ToolRegistry()
    registry.register(GetPlacementOverviewTool())

    with pytest.raises(DuplicateToolError, match="already registered"):
        registry.register(GetPlacementOverviewTool())


def test_unknown_tool_lookup_raises_clear_error() -> None:
    """Looking up an unregistered tool name must raise ToolNotFoundError."""
    registry = create_default_tool_registry()

    with pytest.raises(ToolNotFoundError, match="Unknown tool 'missing_tool'"):
        registry.get("missing_tool")


def test_blank_tool_name_is_rejected() -> None:
    """Tools without a non-empty name must raise ToolValidationError on registration."""
    registry = ToolRegistry()

    with pytest.raises(ToolValidationError, match="non-empty"):
        registry.register(_EmptyNameTool())


@pytest.mark.parametrize(
    "invalid_name",
    ["", "   ", "my tool", " get_overview ", "123_tool", "check@eligibility"],
)
def test_invalid_tool_names_are_rejected(invalid_name: str) -> None:
    """Tool names with spaces, symbols, or invalid prefixes must raise ToolValidationError."""

    class _InvalidNameTool(BaseTool):
        name = invalid_name
        description = "Tool with invalid name."
        input_schema = _EmptyNameInput

        def execute(self, arguments: BaseModel) -> ToolResult:
            return ToolResult(tool_name=self.name, success=True, data={})

    registry = ToolRegistry()

    with pytest.raises(ToolValidationError):
        registry.register(_InvalidNameTool())


def test_register_non_tool_object_raises_tool_validation_error() -> None:
    """Passing a non-BaseTool object to register() must raise ToolValidationError."""
    registry = ToolRegistry()

    with pytest.raises(ToolValidationError, match="Expected a BaseTool"):
        registry.register("not_a_tool")  # type: ignore[arg-type]
