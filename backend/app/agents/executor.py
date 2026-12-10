"""Step executor responsible for tool lookup, argument validation, and execution."""

import time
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
        started = time.perf_counter()

        try:
            tool = self.tool_registry.get(step.tool_name)
            result = tool.run(recorded_arguments)
        except ToolError as exc:
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            error_message = str(exc)
            step.status = StepStatus.FAILED
            trace = ExecutionTraceEntry(
                step_number=step.step_id,
                tool_name=step.tool_name,
                tool_arguments=recorded_arguments,
                status=StepStatus.FAILED,
                duration_ms=elapsed_ms,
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
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            error_message = (
                f"Tool '{step.tool_name}' encountered an unexpected execution error."
            )
            step.status = StepStatus.FAILED
            trace = ExecutionTraceEntry(
                step_number=step.step_id,
                tool_name=step.tool_name,
                tool_arguments=recorded_arguments,
                status=StepStatus.FAILED,
                duration_ms=elapsed_ms,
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

        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        step.status = StepStatus.SUCCESS
        trace = ExecutionTraceEntry(
            step_number=step.step_id,
            tool_name=step.tool_name,
            tool_arguments=recorded_arguments,
            status=StepStatus.SUCCESS,
            duration_ms=elapsed_ms,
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
        if tool_name == "search_live_jobs":
            returned = data.get("returned_count", 0)
            total = data.get("total_count", returned)
            provider = data.get("source_provider", "live provider")
            keywords = data.get("keywords", "")
            location = data.get("location", "")
            return (
                f"Retrieved {returned} live job(s) from {provider} "
                f"(total matching: {total}) for '{keywords}' in '{location}'."
            )
        if tool_name == "filter_recent_jobs":
            matched = data.get("matched_count", 0)
            evaluated = data.get("total_evaluated", 0)
            missing_sal = data.get("missing_salary_count", 0)
            return (
                f"Filtered {evaluated} recent job(s): {matched} matched "
                f"({missing_sal} had undisclosed salary)."
            )
        if tool_name == "get_placement_status":
            apps = data.get("total_applications", 0)
            saved = data.get("saved_opportunities_count", 0)
            return (
                f"Queried real placement database: {apps} application(s) and "
                f"{saved} saved opportunity/opportunities."
            )
        if tool_name == "list_applications":
            return f"Retrieved {data.get('count', 0)} application record(s) from PostgreSQL."
        if tool_name == "upsert_application":
            app_info = data.get("application", {})
            action = data.get("action", "saved")
            return (
                f"Successfully {action} application for {app_info.get('company')} — "
                f"{app_info.get('role')} ({app_info.get('status')})."
            )
        if tool_name == "list_saved_opportunities":
            return f"Retrieved {data.get('count', 0)} saved opportunity/opportunities from PostgreSQL."
        if tool_name == "save_opportunity":
            opp = data.get("opportunity", {})
            verb = "Saved" if data.get("created") else "Already saved"
            return f"{verb} opportunity: {opp.get('company')} — {opp.get('title')}."
        return f"Tool '{tool_name}' executed successfully."
