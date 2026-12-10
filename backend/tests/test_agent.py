"""End-to-end and unit tests for the PlacementPilot agent engine and FastAPI route."""

from typing import List, Optional

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.agents.agent import PlacementPilotAgent
from app.agents.exceptions import ToolExecutionError, UnsupportedGoalError
from app.agents.planner import DeterministicPlanner
from app.agents.state import AgentStatus, PlanStep, StepStatus, StudentProfile
from app.api.routes.agent import get_agent
from app.main import app
from app.tools.base import BaseTool, ToolResult
from app.tools.placement_tools import CheckEligibilityTool
from app.tools.registry import ToolRegistry
@pytest.fixture(autouse=True)
def use_deterministic_agent():
    """Keep API tests independent of external LLM credentials."""
    app.dependency_overrides[get_agent] = lambda: PlacementPilotAgent()
    yield
    app.dependency_overrides.pop(get_agent, None)


client = TestClient(app)
class _AlwaysFailingInput(BaseModel):
    opportunity_id: str = "demo-swe-2026"


class _AlwaysFailingOverviewTool(BaseTool):
    name = "get_placement_overview"
    description = "Test tool that simulates a deterministic runtime failure."
    input_schema = _AlwaysFailingInput

    def execute(self, arguments: BaseModel) -> ToolResult:
        raise ToolExecutionError("Simulated upstream failure reading sample opportunity.")


class _UnknownToolPlanner(DeterministicPlanner):
    """Test planner that references an unregistered tool."""

    def create_plan(
        self,
        goal: str,
        student_profile: Optional[StudentProfile] = None,
    ) -> List[PlanStep]:
        return [
            PlanStep(
                step_id=1,
                tool_name="nonexistent_tool",
                tool_arguments={},
                purpose="Attempt to invoke an unregistered tool.",
            )
        ]


def test_valid_agent_execution_eligible_student() -> None:
    """Agent should plan, execute overview, replan eligibility args, and complete."""
    agent = PlacementPilotAgent()
    profile = StudentProfile(
        cgpa=8.29,
        branch="Electrical Engineering",
        active_backlogs=0,
    )

    state = agent.run(
        goal="Check whether a student is eligible for the sample placement opportunity",
        student_profile=profile,
    )

    assert state.status == AgentStatus.COMPLETED
    assert state.iteration_count == 2
    assert state.errors == []
    assert len(state.plan) == 2
    assert len(state.observations) == 2
    assert len(state.execution_trace) == 2

    # Verify execution trace structure and values
    step1_trace = state.execution_trace[0]
    assert step1_trace.step_number == 1
    assert step1_trace.tool_name == "get_placement_overview"
    assert step1_trace.status == StepStatus.SUCCESS
    assert step1_trace.error is None
    assert step1_trace.result is not None
    assert step1_trace.result["is_sample_data"] is True

    step2_trace = state.execution_trace[1]
    assert step2_trace.step_number == 2
    assert step2_trace.tool_name == "check_eligibility"
    assert step2_trace.status == StepStatus.SUCCESS
    assert step2_trace.error is None
    assert step2_trace.tool_arguments["student_cgpa"] == 8.29
    assert step2_trace.tool_arguments["required_min_cgpa"] == 7.5
    assert step2_trace.result is not None
    assert step2_trace.result["eligible"] is True

    assert state.final_response is not None
    assert "ELIGIBLE" in state.final_response
    assert "Sample Data" in state.final_response


def test_valid_agent_execution_overview_only_goal() -> None:
    """Overview-only goal should complete in 1 iteration without student_profile."""
    agent = PlacementPilotAgent()

    state = agent.run(goal="Show the sample placement opportunity overview")

    assert state.status == AgentStatus.COMPLETED
    assert state.iteration_count == 1
    assert len(state.execution_trace) == 1
    assert state.execution_trace[0].tool_name == "get_placement_overview"
    assert state.execution_trace[0].status == StepStatus.SUCCESS
    assert state.final_response is not None
    assert "ApexGrid Systems" in state.final_response


def test_unsupported_goal_rejected_by_planner_and_agent() -> None:
    """Unsupported goals must raise in planner and produce clear FAILED state in agent."""
    planner = DeterministicPlanner()
    with pytest.raises(UnsupportedGoalError, match="Unsupported goal"):
        planner.create_plan("Book me a flight to Tokyo")

    agent = PlacementPilotAgent()
    state = agent.run(goal="Book me a flight to Tokyo")

    assert state.status == AgentStatus.FAILED
    assert state.error_code == "UNSUPPORTED_GOAL"
    assert state.plan == []
    assert state.execution_trace == []
    assert state.iteration_count == 0
    assert len(state.errors) == 1
    assert "Unsupported goal" in state.errors[0]


def test_tool_execution_failure_handled_gracefully() -> None:
    """Tool execution failure must be recorded accurately and never claim success."""
    registry = ToolRegistry()
    registry.register(_AlwaysFailingOverviewTool())
    registry.register(CheckEligibilityTool())

    agent = PlacementPilotAgent(tool_registry=registry)
    profile = StudentProfile(cgpa=8.5, branch="Computer Science", active_backlogs=0)

    state = agent.run(
        goal="Check whether a student is eligible for the sample placement opportunity",
        student_profile=profile,
    )

    assert state.status == AgentStatus.FAILED
    assert state.error_code == "TOOL_FAILURE"
    assert state.iteration_count == 1
    assert len(state.execution_trace) == 1
    assert state.execution_trace[0].status == StepStatus.FAILED
    assert state.execution_trace[0].result is None
    assert "Simulated upstream failure" in (state.execution_trace[0].error or "")
    assert len(state.observations) == 1
    assert state.observations[0].success is False
    assert len(state.errors) == 1


def test_unknown_tool_in_plan_fails_safely() -> None:
    """If a planner requests an unregistered tool, executor must fail cleanly."""
    agent = PlacementPilotAgent(planner=_UnknownToolPlanner())

    state = agent.run(goal="Any goal routed through custom test planner")

    assert state.status == AgentStatus.FAILED
    assert state.error_code == "TOOL_FAILURE"
    assert len(state.execution_trace) == 1
    assert state.execution_trace[0].status == StepStatus.FAILED
    assert "Unknown tool 'nonexistent_tool'" in (state.execution_trace[0].error or "")


def test_maximum_iteration_limit_protection() -> None:
    """Agent must halt safely if max_iterations is reached before completion."""
    agent = PlacementPilotAgent()
    profile = StudentProfile(
        cgpa=8.29,
        branch="Electrical Engineering",
        active_backlogs=0,
    )

    # Eligibility goal needs 2 iterations, so max_iterations=1 must stop safely after step 1.
    state = agent.run(
        goal="Check whether a student is eligible for the sample placement opportunity",
        student_profile=profile,
        max_iterations=1,
    )

    assert state.status == AgentStatus.FAILED
    assert state.error_code == "MAX_ITERATIONS_EXCEEDED"
    assert state.iteration_count == 1
    assert len(state.execution_trace) == 1
    assert any("Maximum iteration limit (1)" in err for err in state.errors)


def test_fastapi_agent_run_endpoint_eligible() -> None:
    """POST /api/agent/run returns structured data without exposing internal details."""
    response = client.post(
        "/api/agent/run",
        json={
            "goal": "Check whether a student is eligible for the sample placement opportunity",
            "student_profile": {
                "cgpa": 8.29,
                "branch": "Electrical Engineering",
                "active_backlogs": 0,
            },
        },
    )

    assert response.status_code == 200
    body = response.json()

    assert body["run_id"]
    assert body["status"] == "completed"
    assert body["iteration_count"] == 2
    assert len(body["plan"]) == 2
    assert len(body["execution_trace"]) == 2
    assert len(body["observations"]) == 2

    # Preserve the successful eligibility result.
    assert body["execution_trace"][1]["result"]["eligible"] is True
    assert "ELIGIBLE" in body["final_response"]
    assert body["errors"] == []

    # Security: internal execution details must not appear in public API output.
    assert "tool_arguments" not in str(body)
    assert "decision_reasoning" not in str(body)

    for entry in body["execution_trace"]:
        assert "tool_arguments" not in entry
        assert "decision_reasoning" not in entry


def test_fastapi_agent_run_endpoint_ineligible() -> None:
    """POST /api/agent/run should accurately report ineligibility with failure reasons."""
    response = client.post(
        "/api/agent/run",
        json={
            "goal": "Check whether a student is eligible for the sample placement opportunity",
            "student_profile": {
                "cgpa": 6.5,
                "branch": "Mechanical Engineering",
                "active_backlogs": 1,
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "completed"
    eligibility_result = body["execution_trace"][1]["result"]
    assert eligibility_result["eligible"] is False
    assert len(eligibility_result["rejection_reasons"]) == 3
    assert "NOT ELIGIBLE" in body["final_response"]


def test_fastapi_agent_run_endpoint_unsupported_goal_returns_400() -> None:
    """POST /api/agent/run should return HTTP 400 for unsupported goals."""
    response = client.post(
        "/api/agent/run",
        json={"goal": "Tell me a random joke about Python"},
    )

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["error_code"] == "UNSUPPORTED_GOAL"
    assert detail["message"] == "The requested goal is not supported by this agent."


def test_fastapi_agent_run_endpoint_validation_error_returns_422() -> None:
    """Invalid request schema fields must return HTTP 422."""
    response = client.post(
        "/api/agent/run",
        json={
            "goal": "Check whether a student is eligible for the sample placement opportunity",
            "student_profile": {
                "cgpa": 14.0,
                "branch": "Electrical Engineering",
                "active_backlogs": 0,
            },
        },
    )

    assert response.status_code == 422


def test_fastapi_agent_run_endpoint_handles_tool_failure_without_crashing() -> None:
    """Tool runtime failures should return sanitized FAILED response without a 500 crash."""
    failing_registry = ToolRegistry()
    failing_registry.register(_AlwaysFailingOverviewTool())
    failing_registry.register(CheckEligibilityTool())

    app.dependency_overrides[get_agent] = lambda: PlacementPilotAgent(
        tool_registry=failing_registry
    )
    try:
        response = client.post(
            "/api/agent/run",
            json={
                "goal": "Check whether a student is eligible for the sample placement opportunity",
                "student_profile": {
                    "cgpa": 8.29,
                    "branch": "Electrical Engineering",
                    "active_backlogs": 0,
                },
            },
        )
    finally:
        app.dependency_overrides.pop(get_agent, None)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "failed"
    assert len(body["execution_trace"]) == 1
    assert body["execution_trace"][0]["status"] == "failed"

    # Public API must not expose internal tool exception details.
    assert body["errors"] == [
        "The agent could not complete the requested operation."
    ]
    assert "Simulated upstream failure" not in str(body)


def test_fastapi_agent_run_endpoint_with_branch_alias() -> None:
    """POST /api/agent/run should evaluate branch aliases (e.g. 'EE') deterministically."""
    response = client.post(
        "/api/agent/run",
        json={
            "goal": "Check whether a student is eligible for the sample placement opportunity",
            "student_profile": {
                "cgpa": 8.29,
                "branch": "EE",
                "active_backlogs": 0,
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "completed"
    assert body["execution_trace"][0]["result"]["application_deadline"] == "2027-09-15"
    assert body["execution_trace"][1]["result"]["eligible"] is True
    assert body["errors"] == []
