"""Main PlacementPilot custom agent execution loop."""

from typing import List, Optional

from app.agents.evaluator import StepEvaluator
from app.agents.exceptions import AgentError, UnsupportedGoalError
from app.agents.executor import StepExecutor
from app.agents.planner import DeterministicPlanner
from app.agents.state import (
    AgentState,
    AgentStatus,
    EvaluationDecision,
    StudentProfile,
)
from app.tools.placement_tools import create_default_tool_registry
from app.tools.registry import ToolRegistry


class PlacementPilotAgent:
    """Orchestrates planning, tool execution, observation, evaluation, and replanning."""

    def __init__(
        self,
        tool_registry: Optional[ToolRegistry] = None,
        planner: Optional[DeterministicPlanner] = None,
        executor: Optional[StepExecutor] = None,
        evaluator: Optional[StepEvaluator] = None,
        default_max_iterations: int = 5,
    ) -> None:
        self.tool_registry = tool_registry or create_default_tool_registry()
        self.planner = planner or DeterministicPlanner()
        self.executor = executor or StepExecutor(self.tool_registry)
        self.evaluator = evaluator or StepEvaluator()
        self.default_max_iterations = default_max_iterations

    def run(
        self,
        goal: str,
        student_profile: Optional[StudentProfile] = None,
        max_iterations: Optional[int] = None,
    ) -> AgentState:
        """Run the full agent lifecycle for a user goal and return the final AgentState."""
        effective_max_iterations = (
            max_iterations if max_iterations is not None else self.default_max_iterations
        )

        state = AgentState(
            goal=goal,
            student_profile=student_profile,
            max_iterations=effective_max_iterations,
            status=AgentStatus.PLANNING,
        )

        # Stage 1: Planning
        try:
            plan = self.planner.create_plan(goal=goal, student_profile=student_profile)
        except UnsupportedGoalError as exc:
            error_message = str(exc)
            state.status = AgentStatus.FAILED
            state.error_code = "UNSUPPORTED_GOAL"
            state.errors.append(error_message)
            state.final_response = error_message
            return state
        except AgentError as exc:
            error_message = str(exc)
            state.status = AgentStatus.FAILED
            state.error_code = "PLANNING_ERROR"
            state.errors.append(error_message)
            state.final_response = f"Planning failed: {error_message}"
            return state

        if not plan:
            error_message = "Planner returned an empty plan."
            state.status = AgentStatus.FAILED
            state.error_code = "EMPTY_PLAN"
            state.errors.append(error_message)
            state.final_response = error_message
            return state

        state.plan = plan
        state.status = AgentStatus.RUNNING

        # Stage 2: Execute -> Observe -> Evaluate -> Replan or Complete
        while state.status == AgentStatus.RUNNING:
            if state.iteration_count >= state.max_iterations:
                error_message = (
                    f"Maximum iteration limit ({state.max_iterations}) reached "
                    "before the goal could be completed."
                )
                state.status = AgentStatus.FAILED
                state.error_code = "MAX_ITERATIONS_EXCEEDED"
                state.errors.append(error_message)
                state.final_response = f"Execution stopped safely: {error_message}"
                break

            step = state.current_step
            if step is None:
                state.status = AgentStatus.COMPLETED
                state.final_response = self._build_final_response(state)
                break

            state.iteration_count += 1

            # Defensive replan check in case step 1 itself requested observation binding
            if step.requires_replan:
                try:
                    state.plan = self.planner.replan(state)
                    step = state.current_step
                except AgentError as exc:
                    error_message = str(exc)
                    state.status = AgentStatus.FAILED
                    state.error_code = "REPLAN_FAILED"
                    state.errors.append(error_message)
                    state.final_response = f"Replanning failed: {error_message}"
                    break

            assert step is not None
            trace_entry, observation = self.executor.execute_step(step)
            state.execution_trace.append(trace_entry)
            state.observations.append(observation)

            if observation.success:
                state.current_step_index += 1
            else:
                state.errors.append(
                    observation.error or f"Step {step.step_id} failed unexpectedly."
                )

            evaluation = self.evaluator.evaluate(state)

            if evaluation.decision == EvaluationDecision.COMPLETE:
                state.status = AgentStatus.COMPLETED
                state.final_response = self._build_final_response(state)
            elif evaluation.decision == EvaluationDecision.FAIL:
                state.status = AgentStatus.FAILED
                state.error_code = "TOOL_FAILURE"
                state.final_response = (
                    f"Agent execution failed at step {step.step_id} "
                    f"({step.tool_name}): {observation.error}"
                )
            elif evaluation.decision == EvaluationDecision.REPLAN:
                try:
                    state.plan = self.planner.replan(state)
                except AgentError as exc:
                    error_message = str(exc)
                    state.status = AgentStatus.FAILED
                    state.error_code = "REPLAN_FAILED"
                    state.errors.append(error_message)
                    state.final_response = f"Replanning failed: {error_message}"
            elif evaluation.decision == EvaluationDecision.CONTINUE:
                continue

        return state

    @staticmethod
    def _build_final_response(state: AgentState) -> str:
        """Synthesize a clear, grounded final response from collected observations."""
        overview_obs = next(
            (
                obs
                for obs in state.observations
                if obs.tool_name == "get_placement_overview" and obs.success
            ),
            None,
        )
        eligibility_obs = next(
            (
                obs
                for obs in state.observations
                if obs.tool_name == "check_eligibility" and obs.success
            ),
            None,
        )

        lines: List[str] = []

        if overview_obs is not None:
            data = overview_obs.data
            lines.append(
                f"Opportunity (Sample Data): {data.get('company_name')} — "
                f"{data.get('role')} ({data.get('location')}, "
                f"CTC: {data.get('ctc_lpa')} LPA, "
                f"Deadline: {data.get('application_deadline')})."
            )

        if eligibility_obs is not None:
            data = eligibility_obs.data
            verdict = "ELIGIBLE" if data.get("eligible") else "NOT ELIGIBLE"
            lines.append(f"Eligibility Verdict: {verdict}. {data.get('summary', '')}")
            checked = data.get("checked_conditions", [])
            for condition in checked:
                status_label = "PASS" if condition.get("passed") else "FAIL"
                lines.append(f"- [{status_label}] {condition.get('explanation')}")
        elif overview_obs is not None:
            criteria = overview_obs.data.get("eligibility_criteria", {})
            rounds = ", ".join(overview_obs.data.get("selection_rounds", []))
            branches = ", ".join(criteria.get("eligible_branches", []))
            lines.append(
                f"Criteria: Min CGPA {criteria.get('min_cgpa')}, "
                f"Eligible Branches: {branches}, "
                f"Max Active Backlogs: {criteria.get('max_active_backlogs')}."
            )
            lines.append(f"Selection Rounds: {rounds}.")

        if not lines:
            return "Agent completed all planned steps."

        return "\n".join(lines)
