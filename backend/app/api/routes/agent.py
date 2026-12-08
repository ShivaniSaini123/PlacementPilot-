"""HTTP routes exposing the PlacementPilot custom agent engine."""

from fastapi import APIRouter, Depends, HTTPException, status

from app.agents.agent import PlacementPilotAgent
from app.schemas.agent import AgentRunRequest, AgentRunResponse

router = APIRouter(prefix="/api/agent", tags=["Agent"])


def get_agent() -> PlacementPilotAgent:
    """Dependency provider returning a configured PlacementPilotAgent instance."""
    return PlacementPilotAgent()


@router.post(
    "/run",
    response_model=AgentRunResponse,
    status_code=status.HTTP_200_OK,
    summary="Execute the PlacementPilot agent for a user goal",
)
def run_agent(
    request: AgentRunRequest,
    agent: PlacementPilotAgent = Depends(get_agent),
) -> AgentRunResponse:
    """Run the deterministic agent lifecycle and return plan, trace, and final response."""
    state = agent.run(
        goal=request.goal,
        student_profile=request.student_profile,
        max_iterations=request.max_iterations,
    )

    if state.error_code == "UNSUPPORTED_GOAL":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "error_code": state.error_code,
                "message": state.errors[0] if state.errors else "Unsupported goal.",
                "run_id": state.run_id,
            },
        )

    return AgentRunResponse.from_state(state)
