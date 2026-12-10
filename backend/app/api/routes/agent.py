
"""HTTP routes exposing the PlacementPilot custom agent engine."""

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.agents.agent import PlacementPilotAgent
from app.api.deps import AuthContext, get_current_auth
from app.core.config import get_settings
from app.database.agent_run import AgentRun
from app.database.session import get_db
from app.tools.placement_tools import create_default_tool_registry
from app.schemas.agent import (
    AgentRunDetail,
    AgentRunHistoryItem,
    AgentRunRequest,
    AgentRunResponse,
    build_run_observability_dict,
)

router = APIRouter(prefix="/api/agent", tags=["Agent"])



def get_agent() -> PlacementPilotAgent:
    """Configure the agent with available LLM and job-search tools."""
    settings = get_settings()

    has_groq_key = (
        settings.groq_api_key is not None
        and bool(settings.groq_api_key.get_secret_value().strip())
    )

    jooble_api_key = (
        settings.jooble_api_key.get_secret_value().strip()
        if settings.jooble_api_key is not None
        else ""
    )

    jooble_placeholders = {
        "your_jooble_api_key_here",
        "changeme",
        "replace_me",
    }

    valid_jooble_key = (
        jooble_api_key
        if jooble_api_key and jooble_api_key.lower() not in jooble_placeholders
        else None
    )

    registry = create_default_tool_registry(
        jooble_api_key=valid_jooble_key,
        jooble_base_url=settings.jooble_api_base_url,
    )

    return PlacementPilotAgent(
        tool_registry=registry,
        use_llm=has_groq_key,
    )

@router.post(
    "/run",
    response_model=AgentRunResponse,
    status_code=status.HTTP_200_OK,
    summary="Execute the PlacementPilot agent for a user goal",
)
def run_agent(
    request: AgentRunRequest,
    agent: PlacementPilotAgent = Depends(get_agent),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> AgentRunResponse:
    """Execute the agent, persist its result, and return a sanitized response."""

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
                "message": "The requested goal is not supported by this agent.",
                "run_id": state.run_id,
            },
        )

    public_response = AgentRunResponse.from_state(state)

    db_run = AgentRun(
        run_id=public_response.run_id,
        user_id=auth.user_id,
        institution_id=auth.institution_id,
        goal=public_response.goal,
        student_profile=(
            request.student_profile.model_dump(mode="json", exclude_none=True)
            if request.student_profile is not None
            else None
        ),
        status=public_response.status.value,
        plan=[
            item.model_dump(mode="json")
            for item in public_response.plan
        ],
        execution_trace=[
            item.model_dump(mode="json")
            for item in public_response.execution_trace
        ],
        observations=[
            item.model_dump(mode="json")
            for item in public_response.observations
        ],
        final_response=public_response.final_response,
        iteration_count=public_response.iteration_count,
        max_iterations=request.max_iterations,
        errors=public_response.errors,
        error_code=public_response.error_code,
        run_metadata=public_response.observability,
    )

    try:
        db.add(db_run)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return public_response


@router.get(
    "/runs",
    response_model=list[AgentRunHistoryItem],
    summary="List previous agent runs",
)
def list_agent_runs(
    limit: int = Query(default=50, ge=1, le=100),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> list[AgentRunHistoryItem]:
    """Return the most recent saved agent runs belonging to the authenticated user."""

    runs = (
        db.query(AgentRun)
        .filter(
            AgentRun.user_id == auth.user_id,
            AgentRun.institution_id == auth.institution_id,
        )
        .order_by(AgentRun.created_at.desc())
        .limit(limit)
        .all()
    )

    return [
        AgentRunHistoryItem(
            run_id=run.run_id,
            goal=run.goal,
            status=run.status,
            iteration_count=run.iteration_count,
            max_iterations=run.max_iterations,
            error_code=run.error_code,
            observability=build_run_observability_dict(
                run_metadata=run.run_metadata,
                execution_trace=run.execution_trace,
                observations=run.observations,
                error_code=run.error_code,
            ),
            created_at=run.created_at,
        )
        for run in runs
    ]


@router.get(
    "/runs/{run_id}",
    response_model=AgentRunDetail,
    summary="Get details of a saved agent run",
)
def get_agent_run(
    run_id: str,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> AgentRunDetail:
    """Return the complete saved details of one agent run owned by the authenticated user."""

    run = (
        db.query(AgentRun)
        .filter(
            AgentRun.run_id == run_id,
            AgentRun.user_id == auth.user_id,
            AgentRun.institution_id == auth.institution_id,
        )
        .first()
    )

    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent run not found.",
        )

    return AgentRunDetail(
        run_id=run.run_id,
        goal=run.goal,
        status=run.status,
        iteration_count=run.iteration_count,
        max_iterations=run.max_iterations,
        error_code=run.error_code,
        observability=build_run_observability_dict(
            run_metadata=run.run_metadata,
            execution_trace=run.execution_trace,
            observations=run.observations,
            error_code=run.error_code,
        ),
        created_at=run.created_at,
        student_profile=run.student_profile,
        plan=run.plan,
        execution_trace=run.execution_trace,
        observations=run.observations,
        final_response=run.final_response,
        errors=run.errors,
    )
