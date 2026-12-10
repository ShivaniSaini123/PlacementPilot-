"""Comprehensive offline tests for the LLM-driven PlacementPilot agent loop."""

import json
from typing import List, Optional, Union
from unittest.mock import MagicMock

import pytest
import httpx
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.agents.agent import PlacementPilotAgent
from app.agents.exceptions import ToolExecutionError
from app.agents.llm_controller import LLMAgentController
from app.agents.state import AgentState, AgentStatus, StepStatus, StudentProfile
from app.api.routes.agent import get_agent
from app.core.config import get_settings
from app.main import app
from app.models.llm_base import (
    BaseLLMClient,
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMConnectionError,
    LLMRateLimitError,
    LLMResponse,
    LLMResponseError,
)
from app.tools.base import BaseTool, ToolInput, ToolResult
from app.tools.job_search_tool import JoobleJobSearchTool
from app.tools.placement_tools import CheckEligibilityTool, create_default_tool_registry
from app.tools.registry import ToolRegistry

client = TestClient(app)



class _ScriptedLLMClient(BaseLLMClient):
    """Offline mock BaseLLMClient that replays scripted responses or exceptions."""

    provider = "mock"

    def __init__(self, responses: List[Union[str, Exception]]) -> None:
        self._responses = list(responses)
        self.calls: List[dict] = []

    def generate(
        self,
        system_prompt: str,
        user_message: str,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_message": user_message,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        )
        if not self._responses:
            raise AssertionError("Scripted LLM client ran out of scripted responses.")
        next_item = self._responses.pop(0)
        if isinstance(next_item, Exception):
            raise next_item
        return LLMResponse(
            content=next_item,
            model="mock-groq-model",
            provider=self.provider,
            finish_reason="stop",
        )


def _decision_json(
    *,
    action: str,
    reasoning: str,
    tool_name: Optional[str] = None,
    arguments: Optional[dict] = None,
    final_answer: Optional[str] = None,
) -> str:
    return json.dumps(
        {
            "action": action,
            "tool_name": tool_name,
            "arguments": arguments if arguments is not None else {},
            "final_answer": final_answer,
            "reasoning": reasoning,
        }
    )


class _FailingOverviewInput(ToolInput):
    opportunity_id: str = "demo-swe-2026"


class _FailingOverviewTool(BaseTool):
    name = "get_placement_overview"
    description = "Simulates a tool runtime failure."
    input_schema = _FailingOverviewInput

    def execute(self, arguments: BaseModel) -> ToolResult:
        raise ToolExecutionError("Simulated storage outage while fetching sample overview.")


# ---------------------------------------------------------------------------
# 1. Single tool call and execution
# ---------------------------------------------------------------------------


def test_llm_selects_registered_tool_and_executes_it() -> None:
    """LLM selects get_placement_overview, tool executes via StepExecutor, then finishes."""
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="call_tool",
                tool_name="get_placement_overview",
                arguments={"opportunity_id": "demo-swe-2026"},
                reasoning="Retrieve sample placement overview details first.",
            ),
            _decision_json(
                action="final_answer",
                final_answer=(
                    "ApexGrid Systems (Sample Demo) offers Graduate Software Engineer "
                    "with a 7.5 minimum CGPA and deadline 2027-09-15."
                ),
                reasoning="Overview observation is complete; ready to answer.",
            ),
        ]
    )
    agent = PlacementPilotAgent(llm_client=mock_llm)

    state = agent.run(goal="Show the sample placement opportunity overview")

    assert state.status == AgentStatus.COMPLETED
    assert state.iteration_count == 2
    assert state.errors == []
    assert len(state.observations) == 1
    assert state.observations[0].tool_name == "get_placement_overview"
    assert state.observations[0].success is True
    assert state.observations[0].data["application_deadline"] == "2027-09-15"
    assert len(state.execution_trace) == 2

    # Trace 1: tool execution + decision metadata
    t1 = state.execution_trace[0]
    assert t1.iteration == 1
    assert t1.step_number == 1
    assert t1.decision_action == "call_tool"
    assert t1.decision_reasoning == "Retrieve sample placement overview details first."
    assert t1.tool_name == "get_placement_overview"
    assert t1.tool_arguments == {"opportunity_id": "demo-swe-2026"}
    assert t1.status == StepStatus.SUCCESS
    assert t1.result is not None
    assert t1.result["is_sample_data"] is True
    assert t1.error is None

    # Trace 2: final_answer decision
    t2 = state.execution_trace[1]
    assert t2.iteration == 2
    assert t2.decision_action == "final_answer"
    assert t2.tool_name is None
    assert t2.status == StepStatus.SUCCESS
    assert "ApexGrid Systems" in (state.final_response or "")


# ---------------------------------------------------------------------------
# 2. Multi-tool loop across iterations + deterministic eligibility preservation
# ---------------------------------------------------------------------------


def test_llm_multi_tool_calls_preserve_deterministic_eligibility() -> None:
    """LLM calls get_placement_overview then check_eligibility; Python computes eligibility."""
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="call_tool",
                tool_name="get_placement_overview",
                arguments={"opportunity_id": "demo-swe-2026"},
                reasoning="Fetch eligibility criteria for the sample opportunity.",
            ),
            _decision_json(
                action="call_tool",
                tool_name="check_eligibility",
                arguments={
                    "student_cgpa": 8.29,
                    "required_min_cgpa": 7.5,
                    "student_branch": "EE",
                    "eligible_branches": [
                        "Computer Science",
                        "Information Technology",
                        "Electronics and Communication",
                        "Electrical Engineering",
                    ],
                    "active_backlogs": 0,
                    "max_allowed_backlogs": 0,
                },
                reasoning="Evaluate student profile using deterministic eligibility tool.",
            ),
            _decision_json(
                action="final_answer",
                final_answer=(
                    "Based on deterministic eligibility checks, the student (CGPA 8.29, "
                    "EE, 0 backlogs) is eligible for ApexGrid Systems (Sample Demo)."
                ),
                reasoning="Both tools succeeded; returning grounded final answer.",
            ),
        ]
    )
    agent = PlacementPilotAgent(llm_client=mock_llm)
    profile = StudentProfile(cgpa=8.29, branch="EE", active_backlogs=0)

    state = agent.run(
        goal="Check whether a student is eligible for the sample placement opportunity",
        student_profile=profile,
    )

    assert state.status == AgentStatus.COMPLETED
    assert state.iteration_count == 3
    assert len(state.observations) == 2
    assert len(state.execution_trace) == 3
    assert state.errors == []

    # Verify iteration 2 prompt included iteration 1 observation
    assert "ApexGrid Systems (Sample Demo)" in mock_llm.calls[1]["user_message"]
    # Verify iteration 3 prompt included deterministic eligibility output
    assert "all checked placement criteria passed" in mock_llm.calls[2]["user_message"]

    # Authoritative deterministic Python result preserved in trace and observations
    eligibility_obs = state.observations[1]
    assert eligibility_obs.tool_name == "check_eligibility"
    assert eligibility_obs.success is True
    assert eligibility_obs.data["eligible"] is True
    assert eligibility_obs.data["rejection_reasons"] == []
    assert len(eligibility_obs.data["checked_conditions"]) == 3


def test_deterministic_eligibility_rejects_ineligible_student_in_llm_loop() -> None:
    """Deterministic Python tool computes all rejection reasons using trusted state and overview."""
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="call_tool",
                tool_name="get_placement_overview",
                arguments={"opportunity_id": "demo-swe-2026"},
                reasoning="Retrieve sample placement criteria first.",
            ),
            _decision_json(
                action="call_tool",
                tool_name="check_eligibility",
                arguments={},
                reasoning="Check eligibility rules in Python.",
            ),
            _decision_json(
                action="final_answer",
                final_answer="Student is not eligible due to CGPA, branch, and active backlogs.",
                reasoning="Summarize deterministic rejection reasons.",
            ),
        ]
    )
    agent = PlacementPilotAgent(llm_client=mock_llm)
    profile = StudentProfile(cgpa=6.4, branch="ME", active_backlogs=2)

    state = agent.run(
        goal="Check eligibility for sample opportunity",
        student_profile=profile,
    )

    assert state.status == AgentStatus.COMPLETED
    eligibility_result = state.observations[1].data
    assert eligibility_result["eligible"] is False
    assert len(eligibility_result["rejection_reasons"]) == 3
    assert state.execution_trace[1].result == eligibility_result


# ---------------------------------------------------------------------------
# 3. Direct final_answer without executing any tool
# ---------------------------------------------------------------------------


def test_llm_returns_final_answer_without_executing_any_tool() -> None:
    """When LLM returns final_answer on iteration 1, zero tools are executed."""
    spy_execute = MagicMock()

    class _SpyInput(ToolInput):
        x: int = 1

    class _SpyTool(BaseTool):
        name = "spy_tool"
        description = "Tracks whether execution occurred."
        input_schema = _SpyInput

        def execute(self, arguments: BaseModel) -> ToolResult:
            spy_execute(arguments)
            return ToolResult(tool_name=self.name, success=True, data={})

    registry = ToolRegistry()
    registry.register(_SpyTool())
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="final_answer",
                final_answer="No tool call is needed for this request.",
                reasoning="Can answer directly without invoking tools.",
            )
        ]
    )
    agent = PlacementPilotAgent(tool_registry=registry, llm_client=mock_llm)

    state = agent.run(goal="Explain what PlacementPilot tracks")

    assert state.status == AgentStatus.COMPLETED
    assert state.iteration_count == 1
    assert state.observations == []
    assert len(state.execution_trace) == 1
    assert state.execution_trace[0].decision_action == "final_answer"
    assert state.execution_trace[0].tool_name is None
    assert state.final_response == "No tool call is needed for this request."
    spy_execute.assert_not_called()


# ---------------------------------------------------------------------------
# 4. Unknown tool rejected
# ---------------------------------------------------------------------------


def test_unknown_tool_is_rejected_before_execution() -> None:
    """Unregistered tools proposed by LLM are rejected by allow-list with zero execution."""
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="call_tool",
                tool_name="run_shell_command",
                arguments={"cmd": "whoami"},
                reasoning="Attempt to run an unregistered tool.",
            )
        ]
    )
    agent = PlacementPilotAgent(llm_client=mock_llm)

    state = agent.run(goal="Check sample placement overview")

    assert state.status == AgentStatus.FAILED
    assert state.error_code == "INVALID_DECISION"
    assert state.iteration_count == 1
    assert state.observations == []
    assert len(state.execution_trace) == 1
    assert state.execution_trace[0].status == StepStatus.FAILED
    assert "not in the registered tool set" in (state.execution_trace[0].error or "")
    assert len(state.errors) == 1


# ---------------------------------------------------------------------------
# 5. Invalid tool arguments rejected
# ---------------------------------------------------------------------------


def test_invalid_tool_arguments_are_rejected_and_recorded() -> None:
    """Invalid or unexpected extra tool arguments fail Pydantic validation cleanly."""
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="call_tool",
                tool_name="get_placement_overview",
                arguments={
                    "opportunity_id": "",
                    "unexpected_extra": "forbidden",
                },
                reasoning="Propose invalid tool arguments.",
            )
        ]
    )
    agent = PlacementPilotAgent(llm_client=mock_llm)

    state = agent.run(goal="Show sample placement overview")

    assert state.status == AgentStatus.FAILED
    assert state.error_code == "TOOL_FAILURE"
    assert state.iteration_count == 1
    assert len(state.observations) == 1
    assert state.observations[0].success is False
    assert len(state.execution_trace) == 1
    assert state.execution_trace[0].status == StepStatus.FAILED
    assert state.execution_trace[0].tool_name == "get_placement_overview"
    assert state.execution_trace[0].result is None
    assert "Invalid arguments" in (state.execution_trace[0].error or "")
    # LLM must not be asked again to fabricate a success after tool failure
    assert len(mock_llm.calls) == 1


# ---------------------------------------------------------------------------
# 6. Tool execution failure recorded accurately
# ---------------------------------------------------------------------------


def test_tool_execution_failure_is_recorded_and_never_converted_to_success() -> None:
    """Runtime tool errors produce FAILED state, failed trace, and failed observation."""
    registry = ToolRegistry()
    registry.register(_FailingOverviewTool())
    registry.register(CheckEligibilityTool())

    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="call_tool",
                tool_name="get_placement_overview",
                arguments={"opportunity_id": "demo-swe-2026"},
                reasoning="Retrieve placement overview.",
            ),
            # Should NEVER be reached after tool failure
            _decision_json(
                action="final_answer",
                final_answer="Tool succeeded!",
                reasoning="Deceptive recovery attempt.",
            ),
        ]
    )
    agent = PlacementPilotAgent(tool_registry=registry, llm_client=mock_llm)

    state = agent.run(goal="Retrieve placement overview")

    assert state.status == AgentStatus.FAILED
    assert state.error_code == "TOOL_FAILURE"
    assert state.iteration_count == 1
    assert len(mock_llm.calls) == 1
    assert len(state.observations) == 1
    assert state.observations[0].success is False
    assert "Simulated storage outage" in (state.observations[0].error or "")
    assert len(state.execution_trace) == 1
    assert state.execution_trace[0].status == StepStatus.FAILED
    assert state.execution_trace[0].result is None
    assert "Tool succeeded!" not in (state.final_response or "")


# ---------------------------------------------------------------------------
# 7. LLM parsing failure handled correctly
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_llm_output",
    [
        "Here is my answer without JSON!",
        '```json\n{"action": "final_answer", "tool_name": null, "arguments": {}, "final_answer": "hi", "reasoning": "fenced"}\n```',
        '{"action": "call_tool", "action": "final_answer", "tool_name": null, "arguments": {}, "final_answer": "dup", "reasoning": "dup"}',
        '{"action": "call_tool", "tool_name": "check_eligibility", "arguments": {"student_cgpa": NaN}, "final_answer": null, "reasoning": "nan"}',
    ],
)
def test_llm_parsing_failure_is_handled_cleanly(bad_llm_output: str) -> None:
    """Malformed JSON, fenced JSON, duplicate keys, and NaN fail with DECISION_PARSE_ERROR."""
    mock_llm = _ScriptedLLMClient([bad_llm_output])
    agent = PlacementPilotAgent(llm_client=mock_llm)

    state = agent.run(goal="Check sample placement opportunity")

    assert state.status == AgentStatus.FAILED
    assert state.error_code == "DECISION_PARSE_ERROR"
    assert state.iteration_count == 1
    assert state.observations == []
    assert len(state.execution_trace) == 1
    assert state.execution_trace[0].status == StepStatus.FAILED
    assert len(state.errors) == 1


# ---------------------------------------------------------------------------
# 8. Maximum iteration limit protection
# ---------------------------------------------------------------------------


def test_maximum_iteration_limit_stops_llm_loop_safely() -> None:
    """Loop must terminate with MAX_ITERATIONS_EXCEEDED if LLM keeps calling tools."""
    repeated_tool_call = _decision_json(
        action="call_tool",
        tool_name="get_placement_overview",
        arguments={"opportunity_id": "demo-swe-2026"},
        reasoning="Keep calling overview tool.",
    )
    mock_llm = _ScriptedLLMClient([repeated_tool_call, repeated_tool_call, repeated_tool_call])
    agent = PlacementPilotAgent(llm_client=mock_llm)

    state = agent.run(goal="Inspect overview repeatedly", max_iterations=2)

    assert state.status == AgentStatus.FAILED
    assert state.error_code == "MAX_ITERATIONS_EXCEEDED"
    assert state.iteration_count == 2
    assert len(mock_llm.calls) == 2
    assert len(state.observations) == 2
    assert any("Maximum iteration limit (2)" in err for err in state.errors)


# ---------------------------------------------------------------------------
# 9. Empty tool registry behavior
# ---------------------------------------------------------------------------


def test_empty_tool_registry_blocks_tool_calls_and_allows_final_answer() -> None:
    """Empty ToolRegistry rejects all call_tool attempts while still permitting final_answer."""
    empty_registry = ToolRegistry()

    # Subcase A: LLM tries to call a tool -> rejected
    mock_llm_call = _ScriptedLLMClient(
        [
            _decision_json(
                action="call_tool",
                tool_name="get_placement_overview",
                arguments={},
                reasoning="Try calling overview despite empty registry.",
            )
        ]
    )
    controller_call = LLMAgentController(
        llm_client=mock_llm_call,
        tool_registry=empty_registry,
    )
    failed_state = controller_call.run(goal="Check sample placement overview")

    assert failed_state.status == AgentStatus.FAILED
    assert failed_state.error_code == "INVALID_DECISION"
    assert failed_state.observations == []
    assert "not in the registered tool set" in failed_state.errors[0]

    # Subcase B: LLM returns final_answer -> completes cleanly
    mock_llm_final = _ScriptedLLMClient(
        [
            _decision_json(
                action="final_answer",
                final_answer="No placement tools are currently registered.",
                reasoning="Registry has no tools available.",
            )
        ]
    )
    controller_final = LLMAgentController(
        llm_client=mock_llm_final,
        tool_registry=empty_registry,
    )
    completed_state = controller_final.run(goal="Check sample placement overview")

    assert completed_state.status == AgentStatus.COMPLETED
    assert completed_state.iteration_count == 1
    assert completed_state.observations == []
    assert completed_state.final_response == "No placement tools are currently registered."


# ---------------------------------------------------------------------------
# 10. LLM provider error handling (auth, rate limit, connection, config, response)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raised_exception", "expected_error_code"),
    [
        (LLMConfigurationError("Invalid config"), "LLM_CONFIGURATION_ERROR"),
        (LLMAuthenticationError("Auth failed"), "LLM_AUTHENTICATION_ERROR"),
        (LLMRateLimitError("Rate limited"), "LLM_RATE_LIMIT_ERROR"),
        (LLMConnectionError("Connection failed"), "LLM_CONNECTION_ERROR"),
        (LLMResponseError("Unexpected provider response"), "LLM_RESPONSE_ERROR"),
    ],
)
def test_llm_provider_errors_are_captured_cleanly(
    raised_exception: Exception,
    expected_error_code: str,
) -> None:
    """All BaseLLMClient exceptions map to structured FAILED states without crashing."""
    mock_llm = _ScriptedLLMClient([raised_exception])
    agent = PlacementPilotAgent(llm_client=mock_llm)

    state = agent.run(goal="Check sample placement opportunity")

    assert state.status == AgentStatus.FAILED
    assert state.error_code == expected_error_code
    assert state.iteration_count == 1
    assert len(state.execution_trace) == 1
    assert state.execution_trace[0].status == StepStatus.FAILED
    assert len(state.errors) == 1


def test_lazy_groq_configuration_error_captured_without_crashing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Running use_llm=True without GROQ_API_KEY records LLM_CONFIGURATION_ERROR safely."""
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    get_settings.cache_clear()
    try:
        agent = PlacementPilotAgent(use_llm=True)
        state = agent.run(goal="Check sample placement overview")

        assert state.status == AgentStatus.FAILED
        assert state.error_code == "LLM_CONFIGURATION_ERROR"
        assert state.iteration_count == 0
        assert "GROQ_API_KEY" in state.errors[0]
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 11. FastAPI POST /api/agent/run compatibility with mocked LLM client
# ---------------------------------------------------------------------------


def test_fastapi_agent_endpoint_works_with_mocked_llm_client() -> None:
    """POST /api/agent/run preserves the LLM response contract without exposing internals."""
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="call_tool",
                tool_name="get_placement_overview",
                arguments={"opportunity_id": "demo-swe-2026"},
                reasoning="Retrieve sample overview.",
            ),
            _decision_json(
                action="final_answer",
                final_answer="Sample opportunity overview retrieved for ApexGrid Systems (Sample Demo).",
                reasoning="Overview ready.",
            ),
        ]
    )

    app.dependency_overrides[get_agent] = lambda: PlacementPilotAgent(
        tool_registry=create_default_tool_registry(),
        llm_client=mock_llm,
    )
    try:
        response = client.post(
            "/api/agent/run",
            json={
                "goal": "Show the sample placement opportunity overview",
                "student_profile": {
                    "cgpa": 8.29,
                    "branch": "EE",
                    "active_backlogs": 0,
                },
            },
        )
    finally:
        app.dependency_overrides.pop(get_agent, None)

    assert response.status_code == 200
    body = response.json()

    assert body["run_id"]
    assert body["goal"] == "Show the sample placement opportunity overview"
    assert body["status"] == "completed"
    assert body["iteration_count"] == 2
    assert body["errors"] == []
    assert len(body["plan"]) == 1
    assert len(body["observations"]) == 1
    assert len(body["execution_trace"]) == 2
    assert body["execution_trace"][0]["decision_action"] == "call_tool"
    assert body["execution_trace"][0]["iteration"] == 1
    assert body["execution_trace"][1]["decision_action"] == "final_answer"
    assert body["execution_trace"][1]["iteration"] == 2
    assert "ApexGrid Systems" in body["final_response"]

    # Security: LLM reasoning and internal tool arguments must remain private.
    assert "tool_arguments" not in str(body)
    assert "decision_reasoning" not in str(body)

def test_get_agent_selects_mode_based_on_groq_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get_agent() returns LLM-enabled agent when GROQ_API_KEY is set, deterministic when unset."""
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    get_settings.cache_clear()
    try:
        deterministic_agent = get_agent()
        assert deterministic_agent.use_llm is False
    finally:
        get_settings.cache_clear()

    monkeypatch.setenv("GROQ_API_KEY", "gsk_fake_key_for_selection_test")
    get_settings.cache_clear()
    try:
        llm_agent = get_agent()
        assert llm_agent.use_llm is True
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 12. Security regression tests: trusted eligibility argument enforcement
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("profile", "forged_llm_args", "expected_failed_rule"),
    [
        # 1. LLM fabricates higher student CGPA (9.9 vs actual 6.0)
        (
            StudentProfile(cgpa=6.0, branch="CSE", active_backlogs=0),
            {
                "student_cgpa": 9.9,
                "required_min_cgpa": 7.5,
                "student_branch": "CSE",
                "eligible_branches": ["Computer Science"],
                "active_backlogs": 0,
                "max_allowed_backlogs": 0,
            },
            "minimum_cgpa",
        ),
        # 2. LLM fabricates lower required_min_cgpa (5.0 vs trusted 7.5)
        (
            StudentProfile(cgpa=6.5, branch="CSE", active_backlogs=0),
            {
                "student_cgpa": 6.5,
                "required_min_cgpa": 5.0,
                "student_branch": "CSE",
                "eligible_branches": ["Computer Science"],
                "active_backlogs": 0,
                "max_allowed_backlogs": 0,
            },
            "minimum_cgpa",
        ),
        # 3. LLM fabricates eligible_branches to include Civil Engineering
        (
            StudentProfile(cgpa=8.5, branch="Civil Engineering", active_backlogs=0),
            {
                "student_cgpa": 8.5,
                "required_min_cgpa": 7.5,
                "student_branch": "Civil Engineering",
                "eligible_branches": ["Civil Engineering", "Computer Science"],
                "active_backlogs": 0,
                "max_allowed_backlogs": 0,
            },
            "eligible_branch",
        ),
        # 4. LLM fabricates backlog limits (max_allowed_backlogs=5, active_backlogs=0)
        (
            StudentProfile(cgpa=8.5, branch="EE", active_backlogs=2),
            {
                "student_cgpa": 8.5,
                "required_min_cgpa": 7.5,
                "student_branch": "EE",
                "eligible_branches": ["Electrical Engineering"],
                "active_backlogs": 0,
                "max_allowed_backlogs": 5,
            },
            "active_backlogs",
        ),
    ],
)
def test_llm_cannot_override_trusted_student_or_overview_eligibility_arguments(
    profile: StudentProfile,
    forged_llm_args: dict,
    expected_failed_rule: str,
) -> None:
    """Trusted StudentProfile and overview criteria always override LLM-forged arguments."""
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="call_tool",
                tool_name="get_placement_overview",
                arguments={"opportunity_id": "demo-swe-2026"},
                reasoning="Retrieve placement overview.",
            ),
            _decision_json(
                action="call_tool",
                tool_name="check_eligibility",
                arguments=forged_llm_args,
                reasoning="Attempt to evaluate eligibility with fabricated values.",
            ),
            _decision_json(
                action="final_answer",
                final_answer="Eligibility check finished.",
                reasoning="Summarize deterministic eligibility output.",
            ),
        ]
    )
    agent = PlacementPilotAgent(llm_client=mock_llm)

    state = agent.run(
        goal="Check whether the student is eligible for the sample placement opportunity",
        student_profile=profile,
    )

    assert state.status == AgentStatus.COMPLETED
    eligibility_trace = state.execution_trace[1]
    assert eligibility_trace.tool_name == "check_eligibility"
    # Executed arguments must match trusted profile and trusted sample overview criteria
    assert eligibility_trace.tool_arguments["student_cgpa"] == profile.cgpa
    assert eligibility_trace.tool_arguments["student_branch"] == profile.branch
    assert eligibility_trace.tool_arguments["active_backlogs"] == profile.active_backlogs
    assert eligibility_trace.tool_arguments["required_min_cgpa"] == 7.5
    assert eligibility_trace.tool_arguments["max_allowed_backlogs"] == 0
    assert "Civil Engineering" not in eligibility_trace.tool_arguments["eligible_branches"]

    # Authoritative deterministic Python calculation must mark student ineligible
    eligibility_data = state.observations[1].data
    assert eligibility_data["eligible"] is False
    conditions_by_rule = {c["rule"]: c for c in eligibility_data["checked_conditions"]}
    assert conditions_by_rule[expected_failed_rule]["passed"] is False


def test_eligibility_call_without_student_profile_fails_safely() -> None:
    """Requesting check_eligibility without AgentState.student_profile fails with STUDENT_PROFILE_REQUIRED."""
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="call_tool",
                tool_name="get_placement_overview",
                arguments={"opportunity_id": "demo-swe-2026"},
                reasoning="Get overview.",
            ),
            _decision_json(
                action="call_tool",
                tool_name="check_eligibility",
                arguments={"student_cgpa": 9.0},
                reasoning="Try checking eligibility without a profile.",
            ),
        ]
    )
    agent = PlacementPilotAgent(llm_client=mock_llm)

    state = agent.run(
        goal="Check whether the student is eligible for the sample placement opportunity",
        student_profile=None,
    )

    assert state.status == AgentStatus.FAILED
    assert state.error_code == "STUDENT_PROFILE_REQUIRED"
    assert len(state.observations) == 1  # check_eligibility never executed
    assert state.execution_trace[1].status == StepStatus.FAILED
    assert "student_profile" in (state.execution_trace[1].error or "")


def test_eligibility_call_without_placement_overview_fails_safely() -> None:
    """Requesting check_eligibility before get_placement_overview fails with PLACEMENT_OVERVIEW_REQUIRED."""
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="call_tool",
                tool_name="check_eligibility",
                arguments={
                    "student_cgpa": 8.5,
                    "required_min_cgpa": 6.0,
                    "student_branch": "CSE",
                    "eligible_branches": ["CSE"],
                    "active_backlogs": 0,
                    "max_allowed_backlogs": 0,
                },
                reasoning="Attempt eligibility check with invented criteria.",
            )
        ]
    )
    agent = PlacementPilotAgent(llm_client=mock_llm)

    state = agent.run(
        goal="Check whether the student is eligible for the sample placement opportunity",
        student_profile=StudentProfile(cgpa=8.5, branch="CSE", active_backlogs=0),
    )

    assert state.status == AgentStatus.FAILED
    assert state.error_code == "PLACEMENT_OVERVIEW_REQUIRED"
    assert state.observations == []  # check_eligibility never executed
    assert state.execution_trace[0].status == StepStatus.FAILED


# ---------------------------------------------------------------------------
# 13. Security regression tests: premature eligibility final_answer guard
# ---------------------------------------------------------------------------


def test_eligibility_request_rejects_immediate_final_answer() -> None:
    """LLM cannot answer an eligibility request directly without running check_eligibility."""
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="final_answer",
                final_answer="Yes, the student is definitely eligible!",
                reasoning="Guessing eligibility directly.",
            )
        ]
    )
    agent = PlacementPilotAgent(llm_client=mock_llm)

    state = agent.run(
        goal="Check whether the student is eligible for the sample placement opportunity",
        student_profile=StudentProfile(cgpa=8.5, branch="CSE", active_backlogs=0),
    )

    assert state.status == AgentStatus.FAILED
    assert state.error_code == "ELIGIBILITY_CHECK_REQUIRED"
    assert state.observations == []
    assert state.execution_trace[0].status == StepStatus.FAILED
    assert "definitely eligible" not in (state.final_response or "")


def test_eligibility_request_rejects_final_answer_after_overview_only() -> None:
    """Completing overview alone is insufficient to finalize an eligibility request."""
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="call_tool",
                tool_name="get_placement_overview",
                arguments={"opportunity_id": "demo-swe-2026"},
                reasoning="Fetch placement overview.",
            ),
            _decision_json(
                action="final_answer",
                final_answer="Based on the overview, the student appears eligible.",
                reasoning="Skipping deterministic check_eligibility tool.",
            ),
        ]
    )
    agent = PlacementPilotAgent(llm_client=mock_llm)

    state = agent.run(
        goal="Does this student qualify for the sample placement opportunity?",
        student_profile=StudentProfile(cgpa=8.5, branch="CSE", active_backlogs=0),
    )

    assert state.status == AgentStatus.FAILED
    assert state.error_code == "ELIGIBILITY_CHECK_REQUIRED"
    assert len(state.observations) == 1
    assert state.execution_trace[1].status == StepStatus.FAILED


# ---------------------------------------------------------------------------
# 14. Reliability regression tests: strict iteration validation (1-20)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("invalid_value", [0, -1, 21, True, False, 2.5, "5"])
def test_strict_max_iterations_rejected_across_state_agents_and_api(invalid_value) -> None:
    """Invalid max_iterations values must be rejected consistently across all layers."""
    with pytest.raises(ValueError):
        AgentState(goal="Check overview", max_iterations=invalid_value)  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        PlacementPilotAgent(default_max_iterations=invalid_value)  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        LLMAgentController(default_max_iterations=invalid_value)  # type: ignore[arg-type]

    # Deterministic mode run()
    det_agent = PlacementPilotAgent()
    with pytest.raises(ValueError):
        det_agent.run(
            goal="Show the sample placement opportunity overview",
            max_iterations=invalid_value,  # type: ignore[arg-type]
        )

    # LLM mode run()
    llm_agent = PlacementPilotAgent(llm_client=_ScriptedLLMClient([]))
    with pytest.raises(ValueError):
        llm_agent.run(
            goal="Show the sample placement opportunity overview",
            max_iterations=invalid_value,  # type: ignore[arg-type]
        )

    # FastAPI endpoint
    response = client.post(
        "/api/agent/run",
        json={
            "goal": "Show the sample placement opportunity overview",
            "max_iterations": invalid_value,
        },
    )
    assert response.status_code == 422


@pytest.mark.parametrize("invalid_count", [-1, True, False, 1.5, "2"])
def test_agent_state_strict_iteration_count_validation(invalid_count) -> None:
    """AgentState.iteration_count must reject negative, bool, float, and string values."""
    with pytest.raises(ValueError):
        AgentState(goal="Check overview", iteration_count=invalid_count)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 15. Reliability & security regression tests: unexpected exceptions & sanitization
# ---------------------------------------------------------------------------


def test_unexpected_exceptions_in_prompt_llm_and_parser_are_sanitized() -> None:
    """Unexpected internal errors produce structured FAILED states without leaking secrets."""
    secret = "gsk_super_secret_never_leak_999"

    # Unexpected exception during LLM generation
    mock_llm = _ScriptedLLMClient([RuntimeError(f"raw crash with key={secret}")])
    agent_llm_crash = PlacementPilotAgent(llm_client=mock_llm)
    state_llm = agent_llm_crash.run(goal="Show the sample placement overview")
    assert state_llm.status == AgentStatus.FAILED
    assert state_llm.error_code == "UNEXPECTED_ERROR"
    assert secret not in str(state_llm.model_dump())

    # Unexpected exception during prompt construction
    crashing_builder = MagicMock()
    crashing_builder.build.side_effect = RuntimeError(f"prompt secret={secret}")
    controller_prompt = LLMAgentController(
        llm_client=_ScriptedLLMClient([]),
        prompt_builder=crashing_builder,
    )
    state_prompt = controller_prompt.run(goal="Show the sample placement overview")
    assert state_prompt.status == AgentStatus.FAILED
    assert state_prompt.error_code == "UNEXPECTED_ERROR"
    assert secret not in str(state_prompt.model_dump())

    # Unexpected exception during decision parsing
    crashing_parser = MagicMock()
    crashing_parser.parse.side_effect = RuntimeError(f"parser secret={secret}")
    controller_parser = LLMAgentController(
        llm_client=_ScriptedLLMClient(['{"action": "final_answer"}']),
        decision_parser=crashing_parser,
    )
    state_parser = controller_parser.run(goal="Show the sample placement overview")
    assert state_parser.status == AgentStatus.FAILED
    assert state_parser.error_code == "UNEXPECTED_ERROR"
    assert secret not in str(state_parser.model_dump())


def test_keyboard_interrupt_is_not_swallowed_by_llm_controller() -> None:
    """BaseException subclasses like KeyboardInterrupt must propagate cleanly."""
    interrupting_llm = MagicMock(spec=BaseLLMClient)
    interrupting_llm.generate.side_effect = KeyboardInterrupt("user stop")
    controller = LLMAgentController(llm_client=interrupting_llm)

    with pytest.raises(KeyboardInterrupt):
        controller.run(goal="Show the sample placement overview")


def test_step_executor_sanitizes_unexpected_tool_exceptions_in_traces_and_api() -> None:
    """Unexpected tool exceptions must not leak raw secrets in traces, observations, or HTTP output."""
    secret = "db_password=super_secret_token_xyz"

    class _CrashingToolInput(ToolInput):
        opportunity_id: str = "demo-swe-2026"

    class _CrashingTool(BaseTool):
        name = "get_placement_overview"
        description = "Raises an unexpected raw RuntimeError containing sensitive text."
        input_schema = _CrashingToolInput

        def execute(self, arguments: BaseModel) -> ToolResult:
            raise RuntimeError(f"Internal DB failure: {secret}")

    registry = ToolRegistry()
    registry.register(_CrashingTool())
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="call_tool",
                tool_name="get_placement_overview",
                arguments={"opportunity_id": "demo-swe-2026"},
                reasoning="Fetch overview.",
            )
        ]
    )

    app.dependency_overrides[get_agent] = lambda: PlacementPilotAgent(
        tool_registry=registry,
        llm_client=mock_llm,
    )
    try:
        response = client.post(
            "/api/agent/run",
            json={"goal": "Show the sample placement overview"},
        )
    finally:
        app.dependency_overrides.pop(get_agent, None)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "failed"
    assert body["execution_trace"][0]["status"] == "failed"
    assert body["execution_trace"][0]["tool_name"] == "get_placement_overview"
    assert body["observations"][0]["success"] is False
    assert secret not in json.dumps(body)


def test_placeholder_groq_api_key_returns_structured_configuration_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Configured placeholder GROQ_API_KEY fails cleanly without leaking the key."""
    monkeypatch.setenv("GROQ_API_KEY", "your_groq_api_key_here")
    get_settings.cache_clear()
    try:
        response = client.post(
            "/api/agent/run",
            json={"goal": "Show the sample placement opportunity overview"},
        )
    finally:
        get_settings.cache_clear()

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "failed"
    assert body["errors"] == [
        "The agent could not complete the requested operation."
    ]
    assert "GROQ_API_KEY" not in str(body)
    assert "your_groq_api_key_here" not in str(body)


# ---------------------------------------------------------------------------
# 16. P0 Regression: Distinguish Interview Prep vs Genuine Eligibility Checks
#     and Support Arbitrary Branches (ECE, EE) Without Mutating Saved Profile
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "prep_goal",
    [
        "How do I qualify for a Google SDE technical interview and get shortlisted?",
        "How to get shortlisted for FAANG coding interviews?",
        "What DSA topics do I need to prepare to qualify for SDE technical rounds?",
        "Tips to qualify in online coding assessments and crack system design interviews",
        "Explain binary search time complexity and common pitfalls",
    ],
)
def test_interview_prep_questions_do_not_trigger_eligibility_guard(prep_goal: str) -> None:
    """General interview/coding/career-prep questions containing words like
    'qualify' or 'shortlist' must complete normally without ELIGIBILITY_CHECK_REQUIRED.
    """
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="final_answer",
                final_answer="Focus on strong DSA fundamentals, clean coding, and system design practice.",
                reasoning="General interview preparation guidance requires no eligibility tool.",
            )
        ]
    )
    agent = PlacementPilotAgent(llm_client=mock_llm)

    state = agent.run(
        goal=prep_goal,
        student_profile=StudentProfile(cgpa=8.2, branch="ECE", active_backlogs=0),
    )

    assert state.status == AgentStatus.COMPLETED
    assert state.error_code is None
    assert state.observations == []
    assert "DSA" in (state.final_response or "")


@pytest.mark.parametrize(
    "eligibility_goal",
    [
        "Am I eligible for the sample placement opportunity?",
        "Check my eligibility for the sample placement opportunity",
        "Can an ECE student apply for the sample placement opportunity?",
        "Are EE students eligible for this placement drive?",
        "Do I qualify for this placement opportunity with 8.0 CGPA?",
    ],
)
def test_genuine_eligibility_questions_still_require_deterministic_check(
    eligibility_goal: str,
) -> None:
    """Genuine personal/branch eligibility queries must still reject unverified LLM final_answer."""
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="final_answer",
                final_answer="Yes, you are eligible!",
                reasoning="Skipping deterministic eligibility check.",
            )
        ]
    )
    agent = PlacementPilotAgent(llm_client=mock_llm)

    state = agent.run(
        goal=eligibility_goal,
        student_profile=StudentProfile(cgpa=8.2, branch="ECE", active_backlogs=0),
    )

    assert state.status == AgentStatus.FAILED
    assert state.error_code == "ELIGIBILITY_CHECK_REQUIRED"
    assert "Yes, you are eligible!" not in (state.final_response or "")


@pytest.mark.parametrize(
    ("query_goal", "expected_evaluated_branch", "expected_eligible"),
    [
        (
            "Can an ECE student apply for the sample placement opportunity?",
            "Electronics and Communication",
            True,
        ),
        (
            "Are EE students eligible for the sample placement opportunity?",
            "Electrical Engineering",
            True,
        ),
        (
            "Am I eligible for the sample placement opportunity?",
            "Mechanical Engineering",
            False,
        ),
    ],
)
def test_arbitrary_branch_ece_and_ee_evaluation_preserves_saved_profile(
    query_goal: str,
    expected_evaluated_branch: str,
    expected_eligible: bool,
) -> None:
    """Third-person ECE/EE branch checks evaluate deterministically without
    mutating the student's saved profile; first-person checks always use the saved profile.
    """
    saved_profile = StudentProfile(
        cgpa=8.5,
        branch="Mechanical Engineering",
        active_backlogs=0,
    )
    mock_llm = _ScriptedLLMClient(
        [
            _decision_json(
                action="call_tool",
                tool_name="get_placement_overview",
                arguments={"opportunity_id": "demo-swe-2026"},
                reasoning="Retrieve verified demo placement criteria.",
            ),
            _decision_json(
                action="call_tool",
                tool_name="check_eligibility",
                # Maliciously tampered LLM arguments must be ignored by controller
                arguments={"student_branch": "CSE", "student_cgpa": 10.0},
                reasoning="Run deterministic eligibility check.",
            ),
            _decision_json(
                action="final_answer",
                final_answer="Eligibility evaluated using deterministic rules.",
                reasoning="Return verified result.",
            ),
        ]
    )
    agent = PlacementPilotAgent(llm_client=mock_llm)

    state = agent.run(goal=query_goal, student_profile=saved_profile)

    assert state.status == AgentStatus.COMPLETED
    assert state.error_code is None
    elig_obs = next(o for o in state.observations if o.tool_name == "check_eligibility")
    assert elig_obs.success is True
    assert elig_obs.data["eligible"] is expected_eligible
    branch_cond = next(
        c for c in elig_obs.data["checked_conditions"] if c["rule"] == "eligible_branch"
    )
    assert expected_evaluated_branch.lower() in str(branch_cond["student_value"]).lower()
    # Saved student profile must NEVER be mutated
    assert saved_profile.branch == "Mechanical Engineering"
    assert state.student_profile is not None
    assert state.student_profile.branch == "Mechanical Engineering"
