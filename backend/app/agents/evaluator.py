"""Step evaluator that decides whether the agent should continue, replan, complete, or fail."""

from app.agents.state import AgentState, EvaluationDecision, EvaluationResult


class StepEvaluator:
    """Inspects agent state and observations to guide the execution loop."""

    def evaluate(self, state: AgentState) -> EvaluationResult:
        """Evaluate the latest observation and remaining plan steps."""
        if state.observations:
            latest_observation = state.observations[-1]
            if not latest_observation.success:
                return EvaluationResult(
                    decision=EvaluationDecision.FAIL,
                    reason=(
                        f"Step {latest_observation.step_number} "
                        f"({latest_observation.tool_name}) failed: "
                        f"{latest_observation.error}"
                    ),
                )

        if state.current_step_index >= len(state.plan):
            return EvaluationResult(
                decision=EvaluationDecision.COMPLETE,
                reason="All planned steps executed successfully.",
            )

        next_step = state.current_step
        if next_step is not None and next_step.requires_replan:
            return EvaluationResult(
                decision=EvaluationDecision.REPLAN,
                reason=(
                    f"Step {next_step.step_id} ({next_step.tool_name}) requires "
                    "replanning to populate arguments from prior observations."
                ),
            )

        return EvaluationResult(
            decision=EvaluationDecision.CONTINUE,
            reason=(
                f"Continuing execution with step {next_step.step_id} "
                f"({next_step.tool_name})."
                if next_step is not None
                else "Continuing execution."
            ),
        )
