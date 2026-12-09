"""Step executor responsible for tool lookup, argument validation, and execution."""

from typing import Tuple

from app.agents.exceptions import ToolError
from app.agents.state import ExecutionTraceEntry, Observation, PlanStep, StepStatus
from app.tools.registry import ToolRegistry


class StepExecutor:
    """Executes individual plan steps against a ToolRegistry and records traces."""

    def __init__(self, tool_registry: ToolRegistry) -> None:
        self.tool_registry = tool_registry

    def execute_step(self, step: PlanStep) -> Tuple[ExecutionTraceEntry, Observation]:
        """Validate tool existence and arguments, execute the tool, and record results."""
        recorded_arguments = dict(step.tool_arguments)

        try:
            tool = self.tool_registry.get(step.tool_name)
            result = tool.run(recorded_arguments)
        except ToolError as exc:
            error_message = str(exc)
            step.status = StepStatus.FAILED
            trace = ExecutionTraceEntry(
                step_number=step.step_id,
                tool_name=step.tool_name,
                tool_arguments=recorded_arguments,
                status=StepStatus.FAILED,
                result=None,
                error=error_message,
            )
            observation = Observation(
                step_number=step.step_id,
                tool_name=step.tool_name,
                success=False,
                summary=f"Step {step.step_id} ({step.tool_name}) failed: {error_message}",
                data={},
                error=error_message,
            )
            return trace, observation
        except Exception:
            error_message = (
                f"Tool '{step.tool_name}' encountered an unexpected execution error."
            )
            step.status = StepStatus.FAILED
            trace = ExecutionTraceEntry(
                step_number=step.step_id,
                tool_name=step.tool_name,
                tool_arguments=recorded_arguments,
                status=StepStatus.FAILED,
                result=None,
                error=error_message,
            )
            observation = Observation(
                step_number=step.step_id,
                tool_name=step.tool_name,
                success=False,
                summary=f"Step {step.step_id} ({step.tool_name}) failed: {error_message}",
                data={},
                error=error_message,
            )
            return trace, observation

        step.status = StepStatus.SUCCESS
        trace = ExecutionTraceEntry(
            step_number=step.step_id,
            tool_name=step.tool_name,
            tool_arguments=recorded_arguments,
            status=StepStatus.SUCCESS,
            result=result.data,
            error=None,
        )
        observation = Observation(
            step_number=step.step_id,
            tool_name=step.tool_name,
            success=True,
            summary=self._summarize_observation(step.tool_name, result.data),
            data=result.data,
            error=None,
        )
        return trace, observation

    @staticmethod
    def _summarize_observation(tool_name: str, data: dict) -> str:
        """Produce a concise, deterministic summary of a tool's output."""
        if tool_name == "get_placement_overview":
            company = data.get("company_name", "Unknown Company")
            role = data.get("role", "Unknown Role")
            return f"Retrieved sample placement overview for {company} — {role}."
        if tool_name == "check_eligibility":
            return str(data.get("summary", "Completed eligibility check."))
        return f"Tool '{tool_name}' executed successfully."
