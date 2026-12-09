"""LLM-driven agent execution controller built on the strict decision protocol."""

from typing import Any, Dict, Optional, Tuple

from app.agents.decision_protocol import DecisionAction, LLMDecisionParser
from app.agents.exceptions import (
    DecisionParseError,
    DecisionProtocolError,
    InvalidDecisionError,
)
from app.agents.executor import StepExecutor
from app.agents.planner import ELIGIBILITY_KEYWORDS
from app.agents.prompt_builder import DecisionPromptBuilder
from app.agents.state import (
    AgentState,
    AgentStatus,
    ExecutionTraceEntry,
    PlanStep,
    StepStatus,
    StudentProfile,
    validate_max_iterations,
)
from app.models.groq_client import GroqLLMClient
from app.models.llm_base import (
    BaseLLMClient,
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMConnectionError,
    LLMError,
    LLMRateLimitError,
    LLMResponseError,
)
from app.tools.placement_tools import create_default_tool_registry
from app.tools.registry import ToolRegistry


class LLMAgentController:
    """Executes an iterative LLM decision loop under strict Python enforcement.

    The LLM only proposes structured JSON decisions. Python owns tool lookup,
    trusted argument binding for eligibility checks, Pydantic argument
    validation, execution via StepExecutor, observation recording, iteration
    limits, and sanitized failure handling.
    """

    def __init__(
        self,
        llm_client: Optional[BaseLLMClient] = None,
        tool_registry: Optional[ToolRegistry] = None,
        executor: Optional[StepExecutor] = None,
        prompt_builder: Optional[DecisionPromptBuilder] = None,
        decision_parser: Optional[LLMDecisionParser] = None,
        default_max_iterations: int = 5,
    ) -> None:
        self._llm_client = llm_client
        self.tool_registry = (
            tool_registry
            if tool_registry is not None
            else create_default_tool_registry()
        )
        self.executor = (
            executor if executor is not None else StepExecutor(self.tool_registry)
        )
        self.prompt_builder = (
            prompt_builder
            if prompt_builder is not None
            else DecisionPromptBuilder(self.tool_registry)
        )
        self.decision_parser = (
            decision_parser if decision_parser is not None else LLMDecisionParser()
        )
        self.default_max_iterations = validate_max_iterations(
            default_max_iterations,
            field_name="default_max_iterations",
        )

    def run(
        self,
        goal: str,
        student_profile: Optional[StudentProfile] = None,
        max_iterations: Optional[int] = None,
    ) -> AgentState:
        """Run the bounded LLM decision loop and return the final AgentState."""
        effective_max_iterations = validate_max_iterations(
            max_iterations if max_iterations is not None else self.default_max_iterations,
            field_name="max_iterations",
        )

        state = AgentState(
            goal=goal,
            student_profile=student_profile,
            max_iterations=effective_max_iterations,
            status=AgentStatus.RUNNING,
        )

        # Lazily construct GroqLLMClient when no client was injected so configuration
        # errors are captured cleanly in AgentState instead of crashing callers.
        try:
            llm_client = (
                self._llm_client if self._llm_client is not None else GroqLLMClient()
            )
        except LLMConfigurationError as exc:
            return self._fail_run(
                state=state,
                error_code="LLM_CONFIGURATION_ERROR",
                error_message=str(exc),
                record_trace=False,
            )
        except Exception:
            return self._fail_run(
                state=state,
                error_code="UNEXPECTED_ERROR",
                error_message="Unexpected internal error while initializing the LLM client.",
                record_trace=False,
            )

        try:
            while state.status == AgentStatus.RUNNING:
                if state.iteration_count >= state.max_iterations:
                    error_message = (
                        f"Maximum iteration limit ({state.max_iterations}) reached "
                        "before the goal could be completed."
                    )
                    return self._fail_run(
                        state=state,
                        error_code="MAX_ITERATIONS_EXCEEDED",
                        error_message=error_message,
                        final_response=f"Execution stopped safely: {error_message}",
                        record_trace=False,
                    )

                state.iteration_count += 1
                iteration = state.iteration_count

                # 1. Build delimiter-safe prompt from goal, profile, and prior observations
                try:
                    prompt = self.prompt_builder.build(
                        goal=state.goal,
                        student_profile=state.student_profile,
                        observations=state.observations,
                    )
                except DecisionProtocolError as exc:
                    return self._fail_run(
                        state=state,
                        error_code="PROMPT_BUILD_ERROR",
                        error_message=str(exc),
                        iteration=iteration,
                    )
                except Exception:
                    return self._fail_run(
                        state=state,
                        error_code="UNEXPECTED_ERROR",
                        error_message=(
                            "Unexpected internal error while building the agent prompt."
                        ),
                        iteration=iteration,
                    )

                # 2. Request the next decision from the configured LLM client
                try:
                    llm_response = llm_client.generate(
                        system_prompt=prompt.system_prompt,
                        user_message=prompt.user_message,
                    )
                except LLMConfigurationError as exc:
                    return self._fail_run(
                        state=state,
                        error_code="LLM_CONFIGURATION_ERROR",
                        error_message=str(exc),
                        iteration=iteration,
                    )
                except LLMAuthenticationError as exc:
                    return self._fail_run(
                        state=state,
                        error_code="LLM_AUTHENTICATION_ERROR",
                        error_message=str(exc),
                        iteration=iteration,
                    )
                except LLMRateLimitError as exc:
                    return self._fail_run(
                        state=state,
                        error_code="LLM_RATE_LIMIT_ERROR",
                        error_message=str(exc),
                        iteration=iteration,
                    )
                except LLMConnectionError as exc:
                    return self._fail_run(
                        state=state,
                        error_code="LLM_CONNECTION_ERROR",
                        error_message=str(exc),
                        iteration=iteration,
                    )
                except LLMResponseError as exc:
                    return self._fail_run(
                        state=state,
                        error_code="LLM_RESPONSE_ERROR",
                        error_message=str(exc),
                        iteration=iteration,
                    )
                except LLMError as exc:
                    return self._fail_run(
                        state=state,
                        error_code="LLM_ERROR",
                        error_message=str(exc),
                        iteration=iteration,
                    )
                except Exception:
                    return self._fail_run(
                        state=state,
                        error_code="UNEXPECTED_ERROR",
                        error_message=(
                            "Unexpected internal error while generating an LLM decision."
                        ),
                        iteration=iteration,
                    )

                # 3. Strictly parse & validate the JSON decision against registered tools
                try:
                    decision = self.decision_parser.parse(
                        llm_response,
                        allowed_tools=self.tool_registry.list_names(),
                    )
                except DecisionParseError as exc:
                    return self._fail_run(
                        state=state,
                        error_code="DECISION_PARSE_ERROR",
                        error_message=str(exc),
                        iteration=iteration,
                    )
                except InvalidDecisionError as exc:
                    return self._fail_run(
                        state=state,
                        error_code="INVALID_DECISION",
                        error_message=str(exc),
                        iteration=iteration,
                    )
                except Exception:
                    return self._fail_run(
                        state=state,
                        error_code="UNEXPECTED_ERROR",
                        error_message=(
                            "Unexpected internal error while validating the LLM decision."
                        ),
                        iteration=iteration,
                    )

                # 4. Handle final_answer (enforcing deterministic eligibility guard)
                if decision.action == DecisionAction.FINAL_ANSWER:
                    if self._is_eligibility_request(
                        state.goal
                    ) and not self._has_successful_eligibility_observation(state):
                        return self._fail_run(
                            state=state,
                            error_code="ELIGIBILITY_CHECK_REQUIRED",
                            error_message=(
                                "Cannot finalize an eligibility request before a "
                                "successful deterministic 'check_eligibility' tool "
                                "evaluation has been completed."
                            ),
                            iteration=iteration,
                            decision_action=decision.action.value,
                            decision_reasoning=decision.reasoning,
                        )

                    state.execution_trace.append(
                        ExecutionTraceEntry(
                            step_number=iteration,
                            iteration=iteration,
                            decision_action=decision.action.value,
                            decision_reasoning=decision.reasoning,
                            tool_name=None,
                            tool_arguments={},
                            status=StepStatus.SUCCESS,
                            result={"final_answer": decision.final_answer},
                            error=None,
                        )
                    )
                    state.status = AgentStatus.COMPLETED
                    state.final_response = decision.final_answer
                    break

                # 5. Handle call_tool via ToolRegistry + trusted args + StepExecutor
                assert decision.tool_name is not None
                if not self.tool_registry.has(decision.tool_name):
                    return self._fail_run(
                        state=state,
                        error_code="INVALID_DECISION",
                        error_message=(
                            f"Tool '{decision.tool_name}' is not in the registered tool set."
                        ),
                        iteration=iteration,
                        decision_action=decision.action.value,
                        decision_reasoning=decision.reasoning,
                        tool_name=decision.tool_name,
                        tool_arguments=dict(decision.arguments),
                    )

                # Security boundary: for check_eligibility, NEVER trust LLM-supplied
                # student or placement criteria values. Build arguments strictly from
                # validated AgentState.student_profile and the latest successful
                # get_placement_overview observation.
                if decision.tool_name == "check_eligibility":
                    trusted_args, error_pair = self._build_trusted_eligibility_arguments(
                        state
                    )
                    if error_pair is not None:
                        err_code, err_msg = error_pair
                        return self._fail_run(
                            state=state,
                            error_code=err_code,
                            error_message=err_msg,
                            iteration=iteration,
                            decision_action=decision.action.value,
                            decision_reasoning=decision.reasoning,
                            tool_name=decision.tool_name,
                            tool_arguments={},
                        )
                    assert trusted_args is not None
                    tool_arguments = trusted_args
                else:
                    tool_arguments = dict(decision.arguments)

                step = PlanStep(
                    step_id=iteration,
                    tool_name=decision.tool_name,
                    tool_arguments=tool_arguments,
                    purpose=decision.reasoning,
                )
                state.plan.append(step)

                trace_entry, observation = self.executor.execute_step(step)
                trace_entry.iteration = iteration
                trace_entry.decision_action = decision.action.value
                trace_entry.decision_reasoning = decision.reasoning

                state.execution_trace.append(trace_entry)
                state.observations.append(observation)

                if observation.success:
                    state.current_step_index += 1
                else:
                    error_message = (
                        observation.error
                        or f"Tool '{step.tool_name}' failed at iteration {iteration}."
                    )
                    state.status = AgentStatus.FAILED
                    state.error_code = "TOOL_FAILURE"
                    state.errors.append(error_message)
                    state.final_response = (
                        f"Agent execution failed at iteration {iteration} "
                        f"({step.tool_name}): {error_message}"
                    )
                    break
        except Exception:
            # Final controller-level safety boundary; does not catch
            # KeyboardInterrupt or SystemExit (BaseException subclasses).
            return self._fail_run(
                state=state,
                error_code="UNEXPECTED_ERROR",
                error_message="An unexpected internal error occurred during agent execution.",
                iteration=state.iteration_count if state.iteration_count > 0 else None,
                record_trace=state.iteration_count > 0,
            )

        return state

    @staticmethod
    def _build_trusted_eligibility_arguments(
        state: AgentState,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Tuple[str, str]]]:
        """Build check_eligibility arguments solely from trusted state and observations."""
        if state.student_profile is None:
            return None, (
                "STUDENT_PROFILE_REQUIRED",
                "Cannot evaluate eligibility without a validated student_profile.",
            )

        overview_obs = next(
            (
                obs
                for obs in reversed(state.observations)
                if obs.tool_name == "get_placement_overview" and obs.success
            ),
            None,
        )
        if overview_obs is None:
            return None, (
                "PLACEMENT_OVERVIEW_REQUIRED",
                "Cannot evaluate eligibility before retrieving a successful "
                "'get_placement_overview' observation.",
            )

        criteria = overview_obs.data.get("eligibility_criteria")
        required_keys = ("min_cgpa", "eligible_branches", "max_active_backlogs")
        if not isinstance(criteria, dict) or any(key not in criteria for key in required_keys):
            return None, (
                "PLACEMENT_OVERVIEW_REQUIRED",
                "Latest placement overview observation does not contain complete "
                "eligibility_criteria.",
            )

        trusted_arguments: Dict[str, Any] = {
            "student_cgpa": state.student_profile.cgpa,
            "required_min_cgpa": criteria["min_cgpa"],
            "student_branch": state.student_profile.branch,
            "eligible_branches": list(criteria["eligible_branches"]),
            "active_backlogs": state.student_profile.active_backlogs,
            "max_allowed_backlogs": criteria["max_active_backlogs"],
        }
        return trusted_arguments, None

    @staticmethod
    def _is_eligibility_request(goal: str) -> bool:
        """Deterministic keyword heuristic identifying student eligibility requests.

        Limitation: keyword matching is intentionally simple and auditable, not a
        full natural-language classifier. Indirect phrasing without these keywords
        may bypass this guard, while meta-questions containing these keywords may
        trigger it conservatively.
        """
        normalized_goal = goal.strip().lower()
        return any(keyword in normalized_goal for keyword in ELIGIBILITY_KEYWORDS)

    @staticmethod
    def _has_successful_eligibility_observation(state: AgentState) -> bool:
        """Return True if a successful deterministic check_eligibility observation exists."""
        return any(
            obs.tool_name == "check_eligibility" and obs.success
            for obs in state.observations
        )

    @staticmethod
    def _fail_run(
        *,
        state: AgentState,
        error_code: str,
        error_message: str,
        final_response: Optional[str] = None,
        iteration: Optional[int] = None,
        record_trace: bool = True,
        decision_action: Optional[str] = None,
        decision_reasoning: Optional[str] = None,
        tool_name: Optional[str] = None,
        tool_arguments: Optional[dict] = None,
    ) -> AgentState:
        """Record a structured failure on AgentState without leaking sensitive data."""
        if record_trace and iteration is not None:
            state.execution_trace.append(
                ExecutionTraceEntry(
                    step_number=iteration,
                    iteration=iteration,
                    decision_action=decision_action,
                    decision_reasoning=decision_reasoning,
                    tool_name=tool_name,
                    tool_arguments=tool_arguments or {},
                    status=StepStatus.FAILED,
                    result=None,
                    error=error_message,
                )
            )
        state.status = AgentStatus.FAILED
        state.error_code = error_code
        state.errors.append(error_message)
        state.final_response = (
            final_response
            if final_response is not None
            else f"Agent run failed ({error_code}): {error_message}"
        )
        return state
