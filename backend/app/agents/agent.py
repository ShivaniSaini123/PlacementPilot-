"""Main PlacementPilot custom agent execution loop."""

import time
from typing import Any, Dict, List, Optional, Sequence

from app.agents.decision_protocol import LLMDecisionParser
from app.agents.evaluator import StepEvaluator
from app.agents.exceptions import AgentError, UnsupportedGoalError
from app.agents.executor import StepExecutor
from app.agents.llm_controller import LLMAgentController
from app.agents.planner import DeterministicPlanner
from app.agents.prompt_builder import DecisionPromptBuilder
from app.agents.state import (
    AgentState,
    AgentStatus,
    EvaluationDecision,
    RunObservability,
    StudentProfile,
    classify_user_intent,
    validate_max_iterations,
)
from app.models.llm_base import BaseLLMClient
from app.tools.placement_tools import create_default_tool_registry
from app.tools.registry import ToolRegistry


class PlacementPilotAgent:
    """Orchestrates deterministic or LLM-driven tool execution under Python control."""

    def __init__(
        self,
        tool_registry: Optional[ToolRegistry] = None,
        planner: Optional[DeterministicPlanner] = None,
        executor: Optional[StepExecutor] = None,
        evaluator: Optional[StepEvaluator] = None,
        default_max_iterations: int = 5,
        llm_client: Optional[BaseLLMClient] = None,
        use_llm: bool = False,
        prompt_builder: Optional[DecisionPromptBuilder] = None,
        decision_parser: Optional[LLMDecisionParser] = None,
    ) -> None:
        self.tool_registry = (
            tool_registry
            if tool_registry is not None
            else create_default_tool_registry()
        )
        self.planner = planner or DeterministicPlanner()
        self.executor = executor or StepExecutor(self.tool_registry)
        self.evaluator = evaluator or StepEvaluator()
        self.default_max_iterations = validate_max_iterations(
            default_max_iterations,
            field_name="default_max_iterations",
        )
        self.llm_client = llm_client
        self.use_llm = use_llm or (llm_client is not None)
        self.prompt_builder = prompt_builder
        self.decision_parser = decision_parser

    def run(
        self,
        goal: str,
        student_profile: Optional[StudentProfile] = None,
        max_iterations: Optional[int] = None,
        conversation_history: Optional[Sequence[Dict[str, Any]]] = None,
        prior_context: Optional[Dict[str, Any]] = None,
    ) -> AgentState:
        """Run the agent lifecycle (LLM-driven when configured, otherwise deterministic)."""
        effective_max_iterations = validate_max_iterations(
            max_iterations if max_iterations is not None else self.default_max_iterations,
            field_name="max_iterations",
        )

        if self.use_llm:
            controller = LLMAgentController(
                llm_client=self.llm_client,
                tool_registry=self.tool_registry,
                executor=self.executor,
                prompt_builder=self.prompt_builder,
                decision_parser=self.decision_parser,
                default_max_iterations=self.default_max_iterations,
            )
            return controller.run(
                goal=goal,
                student_profile=student_profile,
                max_iterations=effective_max_iterations,
                conversation_history=conversation_history,
                prior_context=prior_context,
            )

        run_started = time.perf_counter()
        state = AgentState(
            goal=goal,
            student_profile=student_profile,
            max_iterations=effective_max_iterations,
            status=AgentStatus.PLANNING,
            observability=RunObservability(
                provider="deterministic",
                model="deterministic-planner",
                execution_mode="deterministic",
                user_intent=classify_user_intent(goal),
                deterministic_fallback_used=True,
            ),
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
            if step.tool_name not in state.observability.selected_tools:
                state.observability.selected_tools.append(step.tool_name)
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

        state.observability.total_duration_ms = round(
            (time.perf_counter() - run_started) * 1000.0, 2
        )
        if state.status == AgentStatus.FAILED and state.error_code:
            state.observability.error_classification = state.error_code.lower()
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
