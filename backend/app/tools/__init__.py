"""Agent tool abstractions, registry, and deterministic placement tools."""

from app.tools.base import BaseTool, ToolInput, ToolResult
from app.tools.placement_tools import (
    CheckEligibilityInput,
    CheckEligibilityTool,
    GetPlacementOverviewInput,
    GetPlacementOverviewTool,
    SAMPLE_OPPORTUNITIES,
    create_default_tool_registry,
)
from app.tools.registry import ToolRegistry

__all__ = [
    "BaseTool",
    "ToolInput",
    "ToolResult",
    "ToolRegistry",
    "GetPlacementOverviewInput",
    "GetPlacementOverviewTool",
    "CheckEligibilityInput",
    "CheckEligibilityTool",
    "SAMPLE_OPPORTUNITIES",
    "create_default_tool_registry",
]
