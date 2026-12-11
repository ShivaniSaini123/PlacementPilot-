"""LLM-driven agent execution controller built on the strict decision protocol."""

import logging
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.agents.decision_protocol import DecisionAction, LLMDecisionParser
from app.agents.exceptions import (
    DecisionParseError,
    DecisionProtocolError,
    InvalidDecisionError,
)
from app.agents.executor import StepExecutor
from app.agents.planner import ELIGIBILITY_KEYWORDS, is_personal_eligibility_request
from app.agents.prompt_builder import DecisionPromptBuilder
from app.agents.state import (
    AgentState,
    AgentStatus,
    ExecutionTraceEntry,
    Observation,
    PlanStep,
    RunObservability,
    StepStatus,
    StudentProfile,
    classify_user_intent,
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
from app.tools.database_tools import FilterRecentJobsTool
from app.tools.eligibility_engine import extract_branch_from_query
from app.tools.placement_tools import create_default_tool_registry
from app.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

# Matches explicit third-person branch questions such as
# "Can an ECE student apply for..." or "Are EE students eligible for..."
# without treating first-person queries ("Am I eligible...") as overrides.
_THIRD_PERSON_BRANCH_QUERY_RE = re.compile(
    r"\b(?:can|are|is|do|does|would)\s+(?:a|an)?\s*[a-z0-9 &/.-]{1,40}\s+students?\b",
    re.IGNORECASE,
)
_FIRST_PERSON_PROFILE_RE = re.compile(
    r"\b(?:am\s+i|do\s+i|can\s+i|my\s+eligibility|for\s+me)\b",
    re.IGNORECASE,
)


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
        conversation_history: Optional[Sequence[Dict[str, Any]]] = None,
        prior_context: Optional[Dict[str, Any]] = None,
    ) -> AgentState:
        """Run the bounded LLM decision loop and return the final AgentState."""
        effective_max_iterations = validate_max_iterations(
            max_iterations if max_iterations is not None else self.default_max_iterations,
            field_name="max_iterations",
        )

        run_started = time.perf_counter()
        state = AgentState(
            goal=goal,
            student_profile=student_profile,
            max_iterations=effective_max_iterations,
            status=AgentStatus.RUNNING,
            observability=RunObservability(
                execution_mode="llm",
                user_intent=classify_user_intent(goal),
            ),
        )

        # Lazily construct GroqLLMClient when no client was injected so configuration
        # errors are captured cleanly in AgentState instead of crashing callers.
        try:
            llm_client = (
                self._llm_client if self._llm_client is not None else GroqLLMClient()
            )
            state.observability.provider = getattr(llm_client, "provider", "unknown")
            config_obj = getattr(llm_client, "config", None)
            if config_obj is not None and getattr(config_obj, "model", None):
                state.observability.model = str(config_obj.model)
        except LLMConfigurationError as exc:
            state.observability.total_duration_ms = round(
                (time.perf_counter() - run_started) * 1000.0, 2
            )
            state.observability.error_classification = "configuration_error"
            return self._fail_run(
                state=state,
                error_code="LLM_CONFIGURATION_ERROR",
                error_message=str(exc),
                record_trace=False,
            )
        except Exception:
            state.observability.total_duration_ms = round(
                (time.perf_counter() - run_started) * 1000.0, 2
            )
            state.observability.error_classification = "unexpected_init_error"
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
                    build_kwargs: Dict[str, Any] = {
                        "goal": state.goal,
                        "student_profile": state.student_profile,
                        "observations": state.observations,
                    }
                    if conversation_history is not None:
                        build_kwargs["conversation_history"] = conversation_history
                    if prior_context is not None:
                        build_kwargs["prior_context"] = prior_context
                    prompt = self.prompt_builder.build(**build_kwargs)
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
                    state.observability.llm_call_count += 1
                    llm_response = llm_client.generate(
                        system_prompt=prompt.system_prompt,
                        user_message=prompt.user_message,
                    )
                    if llm_response.provider:
                        state.observability.provider = llm_response.provider
                    if llm_response.model:
                        state.observability.model = llm_response.model
                    if llm_response.usage is not None:
                        state.observability.prompt_tokens += llm_response.usage.prompt_tokens
                        state.observability.completion_tokens += llm_response.usage.completion_tokens
                        state.observability.total_tokens += llm_response.usage.total_tokens
                except LLMConfigurationError as exc:
                    logger.error(
                        "LLM configuration failure | iteration=%d | error_code=LLM_CONFIGURATION_ERROR | exc=%s",
                        iteration,
                        type(exc).__name__,
                    )
                    state.observability.error_classification = "configuration_error"
                    state.observability.total_duration_ms = round(
                        (time.perf_counter() - run_started) * 1000.0, 2
                    )
                    return self._fail_run(
                        state=state,
                        error_code="LLM_CONFIGURATION_ERROR",
                        error_message=str(exc),
                        iteration=iteration,
                    )
                except LLMAuthenticationError as exc:
                    logger.error(
                        "LLM authentication failure | iteration=%d | error_code=LLM_AUTHENTICATION_ERROR | exc=%s",
                        iteration,
                        type(exc).__name__,
                    )
                    state.observability.error_classification = "authentication_error"
                    state.observability.total_duration_ms = round(
                        (time.perf_counter() - run_started) * 1000.0, 2
                    )
                    return self._fail_run(
                        state=state,
                        error_code="LLM_AUTHENTICATION_ERROR",
                        error_message=str(exc),
                        iteration=iteration,
                    )
                except LLMRateLimitError as exc:
                    is_daily = getattr(exc, "is_daily_quota", False)
                    err_code = "LLM_DAILY_QUOTA_ERROR" if is_daily else "LLM_RATE_LIMIT_ERROR"
                    state.observability.error_classification = (
                        "daily_quota_exceeded" if is_daily else "rate_limit"
                    )
                    state.observability.total_duration_ms = round(
                        (time.perf_counter() - run_started) * 1000.0, 2
                    )
                    return self._recover_or_fail_after_llm_error(
                        state=state,
                        error_code=err_code,
                        error_message=str(exc),
                        iteration=iteration,
                        exc=exc,
                    )
                except LLMConnectionError as exc:
                    state.observability.error_classification = (
                        "timeout" if getattr(exc, "is_timeout", False) else "connection_error"
                    )
                    state.observability.total_duration_ms = round(
                        (time.perf_counter() - run_started) * 1000.0, 2
                    )
                    return self._recover_or_fail_after_llm_error(
                        state=state,
                        error_code="LLM_CONNECTION_ERROR",
                        error_message=str(exc),
                        iteration=iteration,
                        exc=exc,
                    )
                except LLMResponseError as exc:
                    state.observability.error_classification = getattr(
                        exc, "error_category", "response_error"
                    )
                    state.observability.total_duration_ms = round(
                        (time.perf_counter() - run_started) * 1000.0, 2
                    )
                    return self._recover_or_fail_after_llm_error(
                        state=state,
                        error_code="LLM_RESPONSE_ERROR",
                        error_message=str(exc),
                        iteration=iteration,
                        exc=exc,
                    )
                except LLMError as exc:
                    state.observability.error_classification = "llm_error"
                    state.observability.total_duration_ms = round(
                        (time.perf_counter() - run_started) * 1000.0, 2
                    )
                    return self._recover_or_fail_after_llm_error(
                        state=state,
                        error_code="LLM_ERROR",
                        error_message=str(exc),
                        iteration=iteration,
                        exc=exc,
                    )
                except Exception as exc:
                    logger.exception(
                        "Unexpected LLM generation failure | iteration=%d | exc=%s",
                        iteration,
                        type(exc).__name__,
                    )
                    state.observability.error_classification = "unexpected_llm_error"
                    state.observability.total_duration_ms = round(
                        (time.perf_counter() - run_started) * 1000.0, 2
                    )
                    return self._recover_or_fail_after_llm_error(
                        state=state,
                        error_code="UNEXPECTED_ERROR",
                        error_message=(
                            "Unexpected internal error while generating an LLM decision."
                        ),
                        iteration=iteration,
                        exc=exc,
                    )

                # 3. Strictly parse & validate the JSON decision against registered tools
                try:
                    decision = self.decision_parser.parse(
                        llm_response,
                        allowed_tools=self.tool_registry.list_names(),
                    )
                except DecisionParseError as exc:
                    state.observability.error_classification = "invalid_json"
                    state.observability.total_duration_ms = round(
                        (time.perf_counter() - run_started) * 1000.0, 2
                    )
                    return self._recover_or_fail_after_llm_error(
                        state=state,
                        error_code="DECISION_PARSE_ERROR",
                        error_message=str(exc),
                        iteration=iteration,
                        exc=exc,
                    )
                except InvalidDecisionError as exc:
                    state.observability.error_classification = "invalid_decision"
                    state.observability.total_duration_ms = round(
                        (time.perf_counter() - run_started) * 1000.0, 2
                    )
                    return self._recover_or_fail_after_llm_error(
                        state=state,
                        error_code="INVALID_DECISION",
                        error_message=str(exc),
                        iteration=iteration,
                        exc=exc,
                    )
                except Exception as exc:
                    logger.exception(
                        "Unexpected decision parser failure | iteration=%d | exc=%s",
                        iteration,
                        type(exc).__name__,
                    )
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
                    has_live_search_only = (
                        self._has_successful_live_search_observation(state)
                        and not self._has_successful_overview_observation(state)
                    )
                    if (
                        self._is_eligibility_request(state.goal)
                        and not self._has_successful_eligibility_observation(state)
                        and not has_live_search_only
                    ):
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
                # validated AgentState.student_profile and trusted verified observations.
                if decision.tool_name == "check_eligibility":
                    trusted_args, unknown_payload, error_pair = (
                        self._build_trusted_eligibility_arguments(
                            state,
                            prior_context=prior_context,
                        )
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
                    if unknown_payload is not None:
                        step = PlanStep(
                            step_id=iteration,
                            tool_name=decision.tool_name,
                            tool_arguments={},
                            purpose=decision.reasoning,
                            status=StepStatus.SUCCESS,
                        )
                        state.plan.append(step)
                        state.execution_trace.append(
                            ExecutionTraceEntry(
                                step_number=iteration,
                                iteration=iteration,
                                decision_action=decision.action.value,
                                decision_reasoning=decision.reasoning,
                                tool_name=decision.tool_name,
                                tool_arguments={},
                                status=StepStatus.SUCCESS,
                                result=unknown_payload,
                                error=None,
                            )
                        )
                        state.observations.append(
                            Observation(
                                step_number=iteration,
                                tool_name=decision.tool_name,
                                success=True,
                                summary=unknown_payload["summary"],
                                data=unknown_payload,
                                error=None,
                            )
                        )
                        state.current_step_index += 1
                        continue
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
                if decision.tool_name not in state.observability.selected_tools:
                    state.observability.selected_tools.append(decision.tool_name)

                trace_entry, observation = self.executor.execute_step(step)
                trace_entry.iteration = iteration
                trace_entry.decision_action = decision.action.value
                trace_entry.decision_reasoning = decision.reasoning

                state.execution_trace.append(trace_entry)
                state.observations.append(observation)

                if observation.success:
                    state.current_step_index += 1
                    # Keep FilterRecentJobsTool synchronized if a live search succeeded
                    if (
                        step.tool_name == "search_live_jobs"
                        and self.tool_registry.has("filter_recent_jobs")
                    ):
                        filter_tool = self.tool_registry.get("filter_recent_jobs")
                        if isinstance(filter_tool, FilterRecentJobsTool):
                            filter_tool.update_jobs(
                                observation.data.get("jobs", []),
                                retrieved_at=observation.data.get("checked_at"),
                            )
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
            state.observability.error_classification = "unexpected_controller_error"
            state.observability.total_duration_ms = round(
                (time.perf_counter() - run_started) * 1000.0, 2
            )
            return self._fail_run(
                state=state,
                error_code="UNEXPECTED_ERROR",
                error_message="An unexpected internal error occurred during agent execution.",
                iteration=state.iteration_count if state.iteration_count > 0 else None,
                record_trace=state.iteration_count > 0,
            )

        state.observability.total_duration_ms = round(
            (time.perf_counter() - run_started) * 1000.0, 2
        )
        if state.status == AgentStatus.FAILED and not state.observability.error_classification:
            state.observability.error_classification = (state.error_code or "failed").lower()
        return state

    @staticmethod
    def _build_trusted_eligibility_arguments(
        state: AgentState,
        *,
        prior_context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[
        Optional[Dict[str, Any]],
        Optional[Dict[str, Any]],
        Optional[Tuple[str, str]],
    ]:
        """Build check_eligibility arguments solely from trusted state and verified observations.

        Returns a 3-tuple: (trusted_args, unknown_verdict_payload, error_pair).
        - If reliable criteria exist (from get_placement_overview or a saved opportunity
          with verified structured criteria), returns (trusted_args, None, None).
        - If only unverified live search results exist, returns (None, unknown_payload, None)
          so the agent reports eligibility honestly as 'unknown / insufficient information'.
        - If student_profile or any opportunity source is missing, returns (None, None, error_pair).
        """
        if state.student_profile is None:
            return (
                None,
                None,
                (
                    "STUDENT_PROFILE_REQUIRED",
                    "Cannot evaluate eligibility without a validated student_profile.",
                ),
            )

        required_keys = ("min_cgpa", "eligible_branches", "max_active_backlogs")

        # Priority 1: Latest successful get_placement_overview observation
        overview_obs = next(
            (
                obs
                for obs in reversed(state.observations)
                if obs.tool_name == "get_placement_overview" and obs.success
            ),
            None,
        )
        if overview_obs is not None:
            criteria = overview_obs.data.get("eligibility_criteria")
            if not isinstance(criteria, dict) or any(
                key not in criteria for key in required_keys
            ):
                return (
                    None,
                    None,
                    (
                        "PLACEMENT_OVERVIEW_REQUIRED",
                        "Latest placement overview observation does not contain complete "
                        "eligibility_criteria.",
                    ),
                )
            source_label = (
                f"{overview_obs.data.get('company_name', 'Sample Opportunity')} "
                f"(Demo ID: {overview_obs.data.get('opportunity_id', 'unknown')})"
            )
            queried_branch = LLMAgentController._extract_hypothetical_branch(state.goal)
            return (
                LLMAgentController._assemble_eligibility_args(
                    state.student_profile,
                    criteria,
                    criteria_source=source_label,
                    override_branch=queried_branch,
                ),
                None,
                None,
            )

        # Priority 2: Latest successful list_saved_opportunities with verified criteria
        saved_obs = next(
            (
                obs
                for obs in reversed(state.observations)
                if obs.tool_name == "list_saved_opportunities" and obs.success
            ),
            None,
        )
        if saved_obs is not None:
            for opp in saved_obs.data.get("opportunities", []):
                criteria = opp.get("eligibility_criteria") if isinstance(opp, dict) else None
                if isinstance(criteria, dict) and all(
                    key in criteria for key in required_keys
                ):
                    source_label = opp.get("criteria_source") or (
                        f"Saved Opportunity: {opp.get('company')} — {opp.get('title')}"
                    )
                    queried_branch = LLMAgentController._extract_hypothetical_branch(state.goal)
                    return (
                        LLMAgentController._assemble_eligibility_args(
                            state.student_profile,
                            criteria,
                            criteria_source=source_label,
                            override_branch=queried_branch,
                        ),
                        None,
                        None,
                    )

        # Priority 3: Live job search exists (in current run or prior conversation context)
        # without verified structured eligibility criteria -> report honest 'unknown'.
        has_live_jobs = any(
            obs.tool_name in ("search_live_jobs", "filter_recent_jobs") and obs.success
            for obs in state.observations
        ) or bool(prior_context and prior_context.get("recent_jobs"))
        if has_live_jobs:
            unknown_payload: Dict[str, Any] = {
                "eligible": None,
                "verdict": "unknown",
                "rejection_reasons": [],
                "missing_information": [
                    "Verified minimum CGPA cutoff is not provided in live job search listings.",
                    "Verified eligible branch list is not provided in live job search listings.",
                    "Verified active backlog policy is not provided in live job search listings.",
                ],
                "checked_conditions": [],
                "criteria_source": "Live Job Search (Unverified — structured campus criteria unavailable)",
                "summary": (
                    "Eligibility is unknown / insufficient information: live job listings "
                    "do not include verified structured campus eligibility criteria "
                    "(minimum CGPA, eligible branches, or active backlog limits)."
                ),
            }
            return None, unknown_payload, None

        return (
            None,
            None,
            (
                "PLACEMENT_OVERVIEW_REQUIRED",
                "Cannot evaluate eligibility before retrieving a successful "
                "'get_placement_overview' observation.",
            ),
        )

    @staticmethod
    def _extract_hypothetical_branch(goal: str) -> Optional[str]:
        """Extract an explicit third-person branch query without mutating saved profile.

        Only triggers on third-person questions like 'Can an ECE student apply...'
        and never overrides first-person checks ('Am I eligible...').
        """
        text = (goal or "").strip()
        if not text or _FIRST_PERSON_PROFILE_RE.search(text):
            return None
        if not _THIRD_PERSON_BRANCH_QUERY_RE.search(text):
            return None
        return extract_branch_from_query(text)

    @staticmethod
    def _assemble_eligibility_args(
        profile: StudentProfile,
        criteria: Dict[str, Any],
        *,
        criteria_source: str,
        override_branch: Optional[str] = None,
    ) -> Dict[str, Any]:
        args: Dict[str, Any] = {
            "student_cgpa": profile.cgpa,
            "required_min_cgpa": criteria["min_cgpa"],
            "student_branch": override_branch or profile.branch,
            "eligible_branches": list(criteria["eligible_branches"]),
            "active_backlogs": profile.active_backlogs,
            "max_allowed_backlogs": criteria["max_active_backlogs"],
            "criteria_source": criteria_source,
        }
        if profile.degree is not None:
            args["student_degree"] = profile.degree
        if criteria.get("eligible_degrees"):
            args["eligible_degrees"] = list(criteria["eligible_degrees"])
        if profile.graduation_year is not None:
            args["student_graduation_year"] = profile.graduation_year
        if criteria.get("eligible_graduation_years"):
            args["eligible_graduation_years"] = list(criteria["eligible_graduation_years"])
        return args

    @staticmethod
    def _has_successful_live_search_observation(state: AgentState) -> bool:
        """Return True if a successful search_live_jobs or filter_recent_jobs observation exists."""
        return any(
            obs.tool_name in ("search_live_jobs", "filter_recent_jobs") and obs.success
            for obs in state.observations
        )

    @staticmethod
    def _has_successful_overview_observation(state: AgentState) -> bool:
        """Return True if a successful get_placement_overview observation exists."""
        return any(
            obs.tool_name == "get_placement_overview" and obs.success
            for obs in state.observations
        )

    @staticmethod
    def _is_eligibility_request(goal: str) -> bool:
        """Deterministic classifier distinguishing personal/opportunity eligibility checks
        from general interview, coding, and career-preparation queries.

        Delegates to planner.is_personal_eligibility_request so both deterministic
        and LLM execution modes enforce consistent, auditable eligibility boundaries.
        """
        return is_personal_eligibility_request(goal)

    @staticmethod
    def _has_successful_eligibility_observation(state: AgentState) -> bool:
        """Return True if a successful deterministic check_eligibility observation exists."""
        return any(
            obs.tool_name == "check_eligibility" and obs.success
            for obs in state.observations
        )

    def _recover_or_fail_after_llm_error(
        self,
        *,
        state: AgentState,
        error_code: str,
        error_message: str,
        iteration: int,
        exc: Exception,
    ) -> AgentState:
        """Log LLM failure and preserve verified tool results when already collected."""
        successful_observations = [obs for obs in state.observations if obs.success]
        logger.warning(
            "LLM controller error | iteration=%d | error_code=%s | classification=%s | exc=%s | successful_observations=%d",
            iteration,
            error_code,
            state.observability.error_classification,
            type(exc).__name__,
            len(successful_observations),
        )

        # Do not bypass deterministic eligibility verification if only the demo
        # overview ran for an eligibility query.
        eligibility_blocked = (
            self._is_eligibility_request(state.goal)
            and self._has_successful_overview_observation(state)
            and not self._has_successful_eligibility_observation(state)
        )

        if successful_observations and not eligibility_blocked:
            fallback_text = self._build_deterministic_fallback_response(state)
            if fallback_text:
                state.execution_trace.append(
                    ExecutionTraceEntry(
                        step_number=iteration,
                        iteration=iteration,
                        decision_action="llm_fallback",
                        decision_reasoning=None,
                        tool_name=None,
                        tool_arguments={},
                        status=StepStatus.FAILED,
                        result={"fallback_used": True, "error_code": error_code},
                        error=error_message,
                    )
                )
                state.errors.append(
                    f"Returned verified tool results directly because the follow-up LLM step failed ({error_code})."
                )
                state.observability.deterministic_fallback_used = True
                state.observability.execution_mode = "llm_with_fallback"
                state.status = AgentStatus.COMPLETED
                state.error_code = None
                state.final_response = fallback_text
                return state

        return self._fail_run(
            state=state,
            error_code=error_code,
            error_message=error_message,
            iteration=iteration,
        )

    @staticmethod
    def _build_deterministic_fallback_response(state: AgentState) -> Optional[str]:
        """Synthesize a clean, grounded response from successful tool observations."""
        successful = [obs for obs in state.observations if obs.success and isinstance(obs.data, dict)]
        if not successful:
            return None

        latest = successful[-1]
        data = latest.data
        tool = latest.tool_name

        if tool == "search_live_jobs":
            jobs = data.get("jobs") or []
            checked_at = data.get("checked_at") or "unknown time"
            provider = data.get("source_provider") or "Jooble"
            filtered_exp = int(data.get("filtered_out_experienced_count") or 0)
            if not jobs:
                msg = (
                    f"No live openings matched '{data.get('keywords', '')}' in "
                    f"{data.get('location', 'India')} via {provider} (retrieved {checked_at})."
                )
                if filtered_exp > 0:
                    msg += (
                        f" {filtered_exp} experienced/senior listing(s) were excluded "
                        "as unsuitable for internships/graduate roles."
                    )
                return msg

            lines: List[str] = [
                f"Found {len(jobs)} live listing(s) via {provider} (retrieved {checked_at}):"
            ]
            if filtered_exp > 0:
                lines.append(
                    f"Excluded {filtered_exp} senior/experienced role(s) requiring multi-year experience."
                )
            for idx, job in enumerate(jobs[:10], start=1):
                comp = job.get("compensation_display") or job.get("salary") or "Compensation not disclosed"
                exp = job.get("experience_requirement") or "Experience not specified"
                loc = job.get("location") or "Location not specified"
                url = job.get("url")
                link_part = f" | {url}" if url else ""
                lines.append(
                    f"{idx}. {job.get('title', 'Untitled')} — {job.get('company') or 'Company not listed'} "
                    f"({loc}) | {exp} | {comp}{link_part}"
                )
            lines.append(
                "Note: Live job listings do not include verified campus CGPA/branch cutoffs (marked Unverified)."
            )
            return "\n".join(lines)

        if tool == "filter_recent_jobs":
            matched = data.get("matching_jobs") or []
            annual = data.get("annual_salary_jobs") or []
            missing = data.get("missing_salary_jobs") or []
            retrieved_at = data.get("retrieved_at") or "previous search"
            lines = [
                f"Filtered {data.get('total_evaluated', 0)} previously retrieved job(s) (retrieved {retrieved_at}):"
            ]
            if matched:
                lines.append(f"Confirmed matches ({len(matched)}):")
                for idx, job in enumerate(matched[:10], start=1):
                    comp = job.get("compensation_display") or job.get("salary") or "Not disclosed"
                    lines.append(
                        f"  {idx}. {job.get('title', 'Untitled')} — {job.get('company') or 'Company not listed'} ({comp})"
                    )
            else:
                lines.append("Confirmed matches: 0.")
            if annual:
                lines.append(
                    f"Annual salary roles shown separately (not monthly stipends): {len(annual)}."
                )
            if missing:
                lines.append(
                    f"Unknown / undisclosed compensation ({len(missing)} listing(s) excluded from confirmed matches)."
                )
            return "\n".join(lines)

        if tool == "check_eligibility":
            verdict = data.get("verdict", "unknown")
            summary = data.get("summary") or f"Eligibility verdict: {verdict}."
            missing_info = data.get("missing_information") or []
            if missing_info:
                return f"{summary}\nMissing information:\n- " + "\n- ".join(str(x) for x in missing_info)
            return str(summary)

        if tool == "list_saved_opportunities":
            opps = data.get("opportunities") or []
            if not opps:
                return "You currently have no saved opportunities in PostgreSQL."
            lines = [f"You have {len(opps)} saved opportunity/opportunities in PostgreSQL:"]
            for idx, opp in enumerate(opps[:10], start=1):
                lines.append(
                    f"{idx}. {opp.get('title', 'Untitled')} — {opp.get('company', 'Unknown')} "
                    f"({opp.get('location') or 'Location not listed'})"
                )
            return "\n".join(lines)

        if tool == "save_opportunity":
            opp = data.get("opportunity") or {}
            verb = "Saved" if data.get("created") else "Already saved"
            return (
                f"{verb}: {opp.get('title', 'Untitled')} at {opp.get('company', 'Unknown')} "
                "in your saved opportunities."
            )

        if tool == "list_applications":
            apps = data.get("applications") or []
            if not apps:
                return "You currently have no tracked applications in PostgreSQL."
            lines = [f"You have {len(apps)} tracked application(s):"]
            for idx, app_item in enumerate(apps[:10], start=1):
                lines.append(
                    f"{idx}. {app_item.get('company', 'Unknown')} — {app_item.get('role', 'Role')} "
                    f"[{app_item.get('status', 'Unknown')}]"
                )
            return "\n".join(lines)

        if tool == "upsert_application":
            app_item = data.get("application") or {}
            action = data.get("action", "updated")
            return (
                f"Application {action}: {app_item.get('company', 'Unknown')} — "
                f"{app_item.get('role', 'Role')} ({app_item.get('status', 'Unknown')})."
            )

        if tool == "get_placement_status":
            saved_cnt = data.get("saved_opportunities_count", 0)
            app_cnt = data.get("total_applications", 0)
            by_status = data.get("applications_by_status") or {}
            status_part = (
                ", ".join(f"{k}: {v}" for k, v in by_status.items())
                if by_status
                else "none"
            )
            return (
                f"Live PostgreSQL placement status: {saved_cnt} saved opportunity/opportunities, "
                f"{app_cnt} tracked application(s) (breakdown: {status_part})."
            )

        if tool == "get_placement_overview":
            return (
                f"Sample Demo Opportunity: {data.get('company_name', 'Demo')} — "
                f"{data.get('role', 'Role')} (Note: demonstration data, not a live notice)."
            )

        return latest.summary or "Tool execution completed."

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
        if not state.observability.error_classification:
            state.observability.error_classification = error_code.lower()
        state.final_response = (
            final_response
            if final_response is not None
            else f"Agent run failed ({error_code}): {error_message}"
        )
        return state
