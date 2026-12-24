"""Conversational chat and persistent student profile API routes."""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.agents.agent import PlacementPilotAgent
from app.agents.deterministic_router import try_route_deterministically
from app.agents.state import AgentStatus, StudentProfile
from app.api.deps import AuthContext, get_current_auth
from app.core.config import get_settings
from app.database.agent_run import AgentRun
from app.database.auth_models import InstitutionAnnouncementRecord
from app.database.notice_models import ActionTaskRecord, PlacementNoticeRecord
from app.database.placement_models import (
    ApplicationRecord,
    ChatMessageRecord,
    ConversationRecord,
    StudentProfileRecord,
)
from app.database.session import get_db
from app.models.llm_base import BaseLLMClient
from app.schemas.agent import AgentRunResponse
from app.schemas.chat import (
    ChatMessageItem,
    ChatMessageRequest,
    ChatResponse,
    ConversationDetail,
    ConversationSummary,
    StudentProfilePayload,
)
from app.services.notice_eligibility import (
    evaluate_notice_against_profile,
    get_visible_notices_query,
    recalculate_notices_for_profile,
)
from app.services.search_history import persist_search_run
from app.tools.placement_tools import create_default_tool_registry

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Chat & Profile"])

_JOOBLE_PLACEHOLDERS = frozenset(
    {"your_jooble_api_key_here", "changeme", "replace_me"}
)
_MAX_HISTORY_TURNS = 6
_MAX_HISTORY_CHARS = 350


def get_chat_llm_client() -> Optional[BaseLLMClient]:
    """Dependency hook allowing tests to inject a mocked BaseLLMClient cleanly."""
    return None


def _extract_prior_context(
    messages: List[ChatMessageRecord],
) -> Tuple[List[Dict[str, str]], Optional[Dict[str, Any]]]:
    """Build bounded conversation history and latest cached job search context."""
    recent_messages = messages[-_MAX_HISTORY_TURNS:]
    history_payload = [
        {"role": msg.role, "content": msg.content[:_MAX_HISTORY_CHARS]}
        for msg in recent_messages
    ]

    recent_jobs: List[Dict[str, Any]] = []
    retrieved_at: Optional[str] = None
    # Prefer the most recent full search result list ('source_jobs') so a narrow
    # follow-up filter (e.g. 0 stipend matches) never erases earlier search results.
    for msg in reversed(messages):
        data = msg.structured_data or {}
        source_jobs = data.get("source_jobs")
        if isinstance(source_jobs, list) and source_jobs:
            recent_jobs = source_jobs
            retrieved_at = data.get("jobs_retrieved_at")
            break

    if not recent_jobs:
        for msg in reversed(messages):
            data = msg.structured_data or {}
            jobs = data.get("jobs")
            if isinstance(jobs, list) and jobs:
                recent_jobs = jobs
                retrieved_at = data.get("jobs_retrieved_at")
                break

    prior_context: Optional[Dict[str, Any]] = None
    if recent_jobs:
        prior_context = {
            "recent_jobs_count": len(recent_jobs),
            "recent_jobs_retrieved_at": retrieved_at,
            "recent_jobs": recent_jobs[:15],
        }

    return history_payload, prior_context


def _extract_structured_artifacts(
    public_response: AgentRunResponse,
) -> Dict[str, Any]:
    """Extract rich, sanitized structured cards from tool observations for the UI."""
    jobs: List[Dict[str, Any]] = []
    source_jobs: Optional[List[Dict[str, Any]]] = None
    jobs_retrieved_at: Optional[str] = None
    eligibility: Optional[Dict[str, Any]] = None
    applications: List[Dict[str, Any]] = []
    saved_opportunities: List[Dict[str, Any]] = []
    placement_status: Optional[Dict[str, Any]] = None
    tools_used: List[str] = []

    for obs in public_response.observations:
        if obs.tool_name not in tools_used:
            tools_used.append(obs.tool_name)
        if not obs.success or not isinstance(obs.data, dict):
            continue

        if obs.tool_name == "search_live_jobs":
            obs_jobs = obs.data.get("jobs")
            if isinstance(obs_jobs, list):
                jobs = obs_jobs
                source_jobs = obs_jobs
                jobs_retrieved_at = obs.data.get("checked_at")
        elif obs.tool_name == "search_job_history":
            hist_jobs = obs.data.get("jobs")
            if isinstance(hist_jobs, list):
                jobs = hist_jobs
                if hist_jobs:
                    source_jobs = hist_jobs
        elif obs.tool_name == "filter_recent_jobs":
            matched = obs.data.get("matching_jobs")
            if isinstance(matched, list):
                jobs = matched
                jobs_retrieved_at = obs.data.get("retrieved_at")
        elif obs.tool_name == "check_eligibility":
            eligibility = obs.data
        elif obs.tool_name == "list_applications":
            apps = obs.data.get("applications")
            if isinstance(apps, list):
                applications = apps
        elif obs.tool_name == "upsert_application":
            app_obj = obs.data.get("application")
            if isinstance(app_obj, dict):
                applications = [app_obj]
        elif obs.tool_name == "list_saved_opportunities":
            opps = obs.data.get("opportunities")
            if isinstance(opps, list):
                saved_opportunities = opps
        elif obs.tool_name == "save_opportunity":
            opp_obj = obs.data.get("opportunity")
            if isinstance(opp_obj, dict):
                saved_opportunities = [opp_obj]
        elif obs.tool_name == "get_placement_status":
            placement_status = obs.data

    return {
        "tools_used": tools_used,
        "jobs": jobs,
        "source_jobs": source_jobs,
        "jobs_retrieved_at": jobs_retrieved_at,
        "eligibility": eligibility,
        "applications": applications,
        "saved_opportunities": saved_opportunities,
        "placement_status": placement_status,
    }


def _resolve_student_profile(
    request_profile: Optional[StudentProfile],
    db: Session,
    *,
    user_id: int,
) -> Optional[StudentProfile]:
    """Use inline request profile if supplied, else load the authenticated user's profile."""
    if request_profile is not None:
        return request_profile
    record = (
        db.query(StudentProfileRecord)
        .filter(StudentProfileRecord.user_id == user_id)
        .first()
    )
    if record is None:
        return None
    return StudentProfile(
        cgpa=record.cgpa,
        branch=record.branch,
        active_backlogs=record.active_backlogs,
        degree=record.degree,
        graduation_year=record.graduation_year,
    )


@router.post(
    "/api/chat",
    response_model=ChatResponse,
    status_code=status.HTTP_200_OK,
    summary="Send a natural-language message to the PlacementPilot conversational agent",
)
def send_chat_message(
    request: ChatMessageRequest,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
    injected_llm_client: Optional[BaseLLMClient] = Depends(get_chat_llm_client),
) -> ChatResponse:
    """Process one conversational turn strictly scoped to the authenticated user & institution."""
    # 1. Load existing conversation or prepare deferred new conversation metadata
    #    (deferring INSERT until final atomic commit so failed turns never leave orphans).
    is_new_conversation = False
    existing_conv_pk: Optional[int] = None
    title_snippet = "New conversation"
    existing_messages: List[ChatMessageRecord] = []
    if request.conversation_id:
        conversation = (
            db.query(ConversationRecord)
            .filter(
                ConversationRecord.conversation_id == request.conversation_id,
                ConversationRecord.user_id == auth.user_id,
                ConversationRecord.institution_id == auth.institution_id,
            )
            .first()
        )
        if conversation is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Conversation not found.",
            )
        conv_uuid = conversation.conversation_id
        existing_conv_pk = conversation.id
        existing_messages = list(conversation.messages)
    else:
        conv_uuid = str(uuid4())
        title_snippet = request.message[:80].strip() or "New conversation"
        is_new_conversation = True

    history_payload, prior_context = _extract_prior_context(existing_messages)
    recent_jobs = prior_context.get("recent_jobs", []) if prior_context else []
    retrieved_at = (
        prior_context.get("recent_jobs_retrieved_at") if prior_context else None
    )

    # 2. Resolve authenticated user's profile & configure tenant-scoped tool registry
    effective_profile = _resolve_student_profile(
        request.student_profile,
        db,
        user_id=auth.user_id,
    )
    settings = get_settings()

    jooble_raw = (
        settings.jooble_api_key.get_secret_value().strip()
        if settings.jooble_api_key is not None
        else ""
    )
    valid_jooble_key = (
        jooble_raw
        if jooble_raw and jooble_raw.lower() not in _JOOBLE_PLACEHOLDERS
        else None
    )
    has_groq_key = (
        settings.groq_api_key is not None
        and bool(settings.groq_api_key.get_secret_value().strip())
    )

    registry = create_default_tool_registry(
        jooble_api_key=valid_jooble_key,
        jooble_base_url=settings.jooble_api_base_url,
        db=db,
        user_id=auth.user_id,
        institution_id=auth.institution_id,
        recent_jobs=recent_jobs,
        recent_jobs_retrieved_at=retrieved_at,
        include_filter_tool=True,
    )

    # 3. Route Groq-independent placement operations & contextual follow-ups
    # strictly within the authenticated user's & institution's tenant scope.
    state = try_route_deterministically(
        message=request.message,
        conversation_id=conv_uuid,
        prior_context=prior_context,
        student_profile=effective_profile,
        registry=registry,
        db=db,
        max_iterations=request.max_iterations,
        route_basic_db_reads=(injected_llm_client is None),
        user_id=auth.user_id,
        institution_id=auth.institution_id,
        is_officer=auth.is_officer,
    )
    if state is None:
        agent = PlacementPilotAgent(
            tool_registry=registry,
            llm_client=injected_llm_client,
            use_llm=(injected_llm_client is not None) or has_groq_key,
            default_max_iterations=request.max_iterations,
        )
        state = agent.run(
            goal=request.message,
            student_profile=effective_profile,
            max_iterations=request.max_iterations,
            conversation_history=history_payload,
            prior_context=prior_context,
        )
        # If an injected LLM failed due to quota/network on a basic DB read query,
        # gracefully recover via deterministic PostgreSQL routing.
        if state.status == AgentStatus.FAILED and injected_llm_client is not None:
            fallback_db_state = try_route_deterministically(
                message=request.message,
                conversation_id=conv_uuid,
                prior_context=prior_context,
                student_profile=effective_profile,
                registry=registry,
                db=db,
                max_iterations=request.max_iterations,
                route_basic_db_reads=True,
                user_id=auth.user_id,
                institution_id=auth.institution_id,
                is_officer=auth.is_officer,
            )
            if fallback_db_state is not None:
                fallback_db_state.observability.deterministic_fallback_used = True
                state = fallback_db_state

    # Persist optional live job search history inside a nested savepoint so a
    # history failure never rolls back the outer transaction or conversation.
    for obs in state.observations:
        if obs.tool_name == "search_live_jobs" and obs.success and isinstance(obs.data, dict):
            search_dur = next(
                (
                    entry.duration_ms
                    for entry in state.execution_trace
                    if entry.step_number == obs.step_number and entry.tool_name == "search_live_jobs"
                ),
                None,
            )
            try:
                with db.begin_nested():
                    _, annotated_jobs = persist_search_run(
                        db,
                        query=request.message,
                        conversation_id=conv_uuid,
                        run_id=state.run_id,
                        search_data=obs.data,
                        duration_ms=search_dur,
                        user_id=auth.user_id,
                        institution_id=auth.institution_id,
                    )
                if annotated_jobs:
                    obs.data["jobs"] = annotated_jobs
            except SQLAlchemyError:
                logger.warning(
                    "Optional search-history persistence failed for conversation_id=%s run_id=%s; continuing chat persistence.",
                    conv_uuid,
                    state.run_id,
                    exc_info=True,
                )

    state.observability.conversation_id = conv_uuid
    public_response = AgentRunResponse.from_state(state)
    artifacts = _extract_structured_artifacts(public_response)

    reply_text = public_response.final_response
    if state.error_code == "UNSUPPORTED_GOAL":
        reply_text = (
            "Conversational LLM mode is currently inactive (GROQ_API_KEY is not configured). "
            "In deterministic fallback mode, I can retrieve the sample placement overview or "
            "evaluate eligibility for the sample opportunity when a student profile is provided. "
            "Configure GROQ_API_KEY in .env to enable full natural-language job and placement chat."
        )

    now = datetime.now(timezone.utc)
    structured_snapshot = {
        "status": public_response.status.value,
        "error_code": public_response.error_code,
        "errors": public_response.errors,
        "iteration_count": public_response.iteration_count,
        "tools_used": artifacts["tools_used"],
        "jobs": artifacts["jobs"],
        "source_jobs": artifacts["source_jobs"],
        "jobs_retrieved_at": artifacts["jobs_retrieved_at"],
        "eligibility": artifacts["eligibility"],
        "applications": artifacts["applications"],
        "saved_opportunities": artifacts["saved_opportunities"],
        "placement_status": artifacts["placement_status"],
        "observations": [
            obs.model_dump(mode="json") for obs in public_response.observations
        ],
    }

    # 4. Persist conversation (if new), user message, assistant message, and sanitized AgentRun atomically
    db_run = AgentRun(
        run_id=public_response.run_id,
        user_id=auth.user_id,
        institution_id=auth.institution_id,
        goal=public_response.goal,
        student_profile=(
            effective_profile.model_dump(mode="json", exclude_none=True)
            if effective_profile is not None
            else None
        ),
        status=public_response.status.value,
        plan=[item.model_dump(mode="json") for item in public_response.plan],
        execution_trace=[
            item.model_dump(mode="json")
            for item in public_response.execution_trace
        ],
        observations=[
            item.model_dump(mode="json") for item in public_response.observations
        ],
        final_response=reply_text,
        iteration_count=public_response.iteration_count,
        max_iterations=request.max_iterations,
        errors=public_response.errors,
        error_code=public_response.error_code,
        run_metadata=public_response.observability,
    )

    try:
        if is_new_conversation:
            conversation = ConversationRecord(
                user_id=auth.user_id,
                institution_id=auth.institution_id,
                conversation_id=conv_uuid,
                title=title_snippet,
                updated_at=now,
            )
            db.add(conversation)
            db.flush()
            conv_pk = conversation.id
        else:
            conv_pk = existing_conv_pk
            db.query(ConversationRecord).filter(
                ConversationRecord.id == conv_pk,
                ConversationRecord.user_id == auth.user_id,
                ConversationRecord.institution_id == auth.institution_id,
            ).update({"updated_at": now}, synchronize_session=False)

        user_msg = ChatMessageRecord(
            conversation_pk=conv_pk,
            role="user",
            content=request.message,
            created_at=now,
        )
        assistant_msg = ChatMessageRecord(
            conversation_pk=conv_pk,
            role="assistant",
            content=reply_text,
            run_id=public_response.run_id,
            structured_data=structured_snapshot,
            created_at=now,
        )
        db.add(user_msg)
        db.add(assistant_msg)
        db.add(db_run)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        logger.exception(
            "Failed to persist chat turn for conversation_id=%s run_id=%s.",
            conv_uuid,
            public_response.run_id,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not persist chat response to the database.",
        ) from None

    return ChatResponse(
        conversation_id=conv_uuid,
        run_id=public_response.run_id,
        status=public_response.status,
        reply=reply_text,
        tools_used=artifacts["tools_used"],
        jobs=artifacts["jobs"],
        jobs_retrieved_at=artifacts["jobs_retrieved_at"],
        eligibility=artifacts["eligibility"],
        applications=artifacts["applications"],
        saved_opportunities=artifacts["saved_opportunities"],
        placement_status=artifacts["placement_status"],
        observations=public_response.observations,
        iteration_count=public_response.iteration_count,
        error_code=public_response.error_code,
        errors=public_response.errors,
        created_at=now,
    )


@router.get(
    "/api/chat",
    response_model=List[ConversationSummary],
    summary="List saved chat conversations",
)
def list_conversations(
    limit: int = Query(default=25, ge=1, le=50),
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> List[ConversationSummary]:
    """Return recent chat conversations belonging strictly to the authenticated user."""
    rows = (
        db.query(
            ConversationRecord,
            func.count(ChatMessageRecord.id).label("msg_count"),
        )
        .outerjoin(
            ChatMessageRecord,
            ChatMessageRecord.conversation_pk == ConversationRecord.id,
        )
        .filter(
            ConversationRecord.user_id == auth.user_id,
            ConversationRecord.institution_id == auth.institution_id,
        )
        .group_by(ConversationRecord.id)
        .order_by(ConversationRecord.updated_at.desc())
        .limit(limit)
        .all()
    )
    return [
        ConversationSummary(
            conversation_id=conv.conversation_id,
            title=conv.title,
            message_count=int(msg_count),
            created_at=conv.created_at,
            updated_at=conv.updated_at,
        )
        for conv, msg_count in rows
    ]


@router.get(
    "/api/chat/{conversation_id}",
    response_model=ConversationDetail,
    summary="Retrieve full message history for a conversation",
)
def get_conversation(
    conversation_id: str,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> ConversationDetail:
    """Return all saved messages for a conversation owned by the authenticated user."""
    conv = (
        db.query(ConversationRecord)
        .filter(
            ConversationRecord.conversation_id == conversation_id,
            ConversationRecord.user_id == auth.user_id,
            ConversationRecord.institution_id == auth.institution_id,
        )
        .first()
    )
    if conv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        )

    return ConversationDetail(
        conversation_id=conv.conversation_id,
        title=conv.title,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
        messages=[
            ChatMessageItem(
                id=msg.id,
                role=msg.role,
                content=msg.content,
                run_id=msg.run_id,
                structured_data=msg.structured_data,
                created_at=msg.created_at,
            )
            for msg in conv.messages
        ],
    )


@router.delete(
    "/api/chat/{conversation_id}",
    status_code=status.HTTP_200_OK,
    summary="Delete a saved conversation and its messages",
)
def delete_conversation(
    conversation_id: str,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    """Delete a conversation session owned by the authenticated user."""
    conv = (
        db.query(ConversationRecord)
        .filter(
            ConversationRecord.conversation_id == conversation_id,
            ConversationRecord.user_id == auth.user_id,
            ConversationRecord.institution_id == auth.institution_id,
        )
        .first()
    )
    if conv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        )
    try:
        db.delete(conv)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not delete conversation from database.",
        ) from None
    return {"status": "deleted", "conversation_id": conversation_id}


@router.get(
    "/api/profile",
    response_model=Optional[StudentProfilePayload],
    summary="Get the authenticated student's persisted academic profile",
)
@router.get(
    "/api/students/me",
    response_model=Optional[StudentProfilePayload],
    summary="Get the authenticated student's profile",
)
def get_student_profile(
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Optional[StudentProfilePayload]:
    """Return the saved student profile for the authenticated user, or null if unset."""
    record = (
        db.query(StudentProfileRecord)
        .filter(StudentProfileRecord.user_id == auth.user_id)
        .first()
    )
    if record is None:
        return None
    return StudentProfilePayload(
        full_name=record.full_name,
        student_identifier=record.student_identifier,
        phone_number=record.phone_number,
        cgpa=record.cgpa,
        grading_scale=getattr(record, "grading_scale", None) or "10.0",
        branch=record.branch,
        active_backlogs=record.active_backlogs,
        historical_backlogs=getattr(record, "historical_backlogs", None),
        class_10_percentage=getattr(record, "class_10_percentage", None),
        class_12_percentage=getattr(record, "class_12_percentage", None),
        education_gap_years=getattr(record, "education_gap_years", None),
        degree=record.degree,
        graduation_year=record.graduation_year,
    )


@router.put(
    "/api/profile",
    response_model=StudentProfilePayload,
    summary="Create or update the authenticated student's profile",
)
@router.put(
    "/api/students/me",
    response_model=StudentProfilePayload,
    summary="Update the authenticated student's profile",
)
def upsert_student_profile(
    payload: StudentProfilePayload,
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> StudentProfilePayload:
    """Persist the authenticated student's academic profile and recalculate notice eligibility."""
    clean_enroll = (
        payload.student_identifier.strip()[:64]
        if payload.student_identifier and payload.student_identifier.strip()
        else None
    )
    if clean_enroll:
        dup_enroll = (
            db.query(StudentProfileRecord)
            .filter(
                StudentProfileRecord.institution_id == auth.institution_id,
                func.lower(StudentProfileRecord.student_identifier) == clean_enroll.lower(),
                StudentProfileRecord.user_id != auth.user_id,
            )
            .first()
        )
        if dup_enroll is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This enrollment number is already registered in your institution.",
            )

    clean_phone = (
        payload.phone_number.strip()[:24]
        if payload.phone_number and payload.phone_number.strip()
        else None
    )
    completed_flag = bool(payload.branch and payload.branch.strip() and payload.degree and payload.graduation_year)

    record = (
        db.query(StudentProfileRecord)
        .filter(StudentProfileRecord.user_id == auth.user_id)
        .first()
    )
    if record is None:
        record = StudentProfileRecord(
            profile_key=auth.profile_key,
            user_id=auth.user_id,
            institution_id=auth.institution_id,
            full_name=payload.full_name.strip() if payload.full_name else auth.user.full_name,
            student_identifier=clean_enroll,
            phone_number=clean_phone,
            cgpa=payload.cgpa,
            grading_scale=(payload.grading_scale or "10.0").strip()[:20],
            degree=payload.degree.strip() if payload.degree else None,
            branch=payload.branch.strip(),
            graduation_year=payload.graduation_year,
            active_backlogs=payload.active_backlogs,
            historical_backlogs=payload.historical_backlogs,
            class_10_percentage=payload.class_10_percentage,
            class_12_percentage=payload.class_12_percentage,
            education_gap_years=payload.education_gap_years,
            is_completed=completed_flag,
        )
        db.add(record)
    else:
        record.full_name = payload.full_name.strip() if payload.full_name else record.full_name
        if payload.student_identifier is not None:
            record.student_identifier = clean_enroll
        if payload.phone_number is not None:
            record.phone_number = clean_phone
        record.cgpa = payload.cgpa
        if payload.grading_scale:
            record.grading_scale = payload.grading_scale.strip()[:20]
        record.degree = payload.degree.strip() if payload.degree else None
        record.branch = payload.branch.strip()
        record.graduation_year = payload.graduation_year
        record.active_backlogs = payload.active_backlogs
        if payload.historical_backlogs is not None:
            record.historical_backlogs = payload.historical_backlogs
        if payload.class_10_percentage is not None:
            record.class_10_percentage = payload.class_10_percentage
        if payload.class_12_percentage is not None:
            record.class_12_percentage = payload.class_12_percentage
        if payload.education_gap_years is not None:
            record.education_gap_years = payload.education_gap_years
        if completed_flag:
            record.is_completed = True
        record.updated_at = datetime.now(timezone.utc)

    try:
        db.flush()
        recalculate_notices_for_profile(
            db,
            record,
            scope_key=auth.profile_key,
            user_id=auth.user_id,
            institution_id=auth.institution_id,
        )
        db.commit()
        db.refresh(record)
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not save student profile.",
        ) from None

    return StudentProfilePayload(
        full_name=record.full_name,
        student_identifier=record.student_identifier,
        phone_number=record.phone_number,
        cgpa=record.cgpa,
        grading_scale=getattr(record, "grading_scale", None) or "10.0",
        branch=record.branch,
        active_backlogs=record.active_backlogs,
        historical_backlogs=getattr(record, "historical_backlogs", None),
        class_10_percentage=getattr(record, "class_10_percentage", None),
        class_12_percentage=getattr(record, "class_12_percentage", None),
        education_gap_years=getattr(record, "education_gap_years", None),
        degree=record.degree,
        graduation_year=record.graduation_year,
    )


@router.get(
    "/api/students/dashboard",
    summary="Authenticated student placement dashboard summary",
)
def get_student_dashboard(
    auth: AuthContext = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Return personalized dashboard metrics strictly for the authenticated student."""
    profile = (
        db.query(StudentProfileRecord)
        .filter(StudentProfileRecord.user_id == auth.user_id)
        .first()
    )
    completion_fields = [
        bool(profile and profile.full_name),
        bool(profile and profile.degree),
        bool(profile and profile.branch),
        bool(profile and profile.graduation_year),
        bool(profile and profile.cgpa and profile.cgpa > 0),
    ]
    profile_completion_pct = int(round((sum(completion_fields) / len(completion_fields)) * 100))

    visible_notices = (
        get_visible_notices_query(
            db,
            user_id=auth.user_id,
            institution_id=auth.institution_id,
            is_officer=False,
        )
        .order_by(PlacementNoticeRecord.updated_at.desc())
        .all()
    )
    eligible_notices: List[Dict[str, Any]] = []
    upcoming_deadlines: List[Dict[str, Any]] = []
    recent_notices: List[Dict[str, Any]] = []

    for n in visible_notices:
        ev = evaluate_notice_against_profile(n, profile)
        item = {
            "notice_id": n.notice_id,
            "title": n.title,
            "company_name": n.company_name,
            "role_title": n.role_title,
            "visibility": n.visibility,
            "deadline_iso": n.deadline_iso,
            "verdict": ev["verdict"],
            "explanation": ev["explanation"],
        }
        recent_notices.append(item)
        if ev["verdict"] in ("eligible", "conditionally_eligible"):
            eligible_notices.append(item)
        if n.deadline_iso:
            upcoming_deadlines.append(
                {
                    "notice_id": n.notice_id,
                    "company_name": n.company_name or n.title,
                    "role_title": n.role_title,
                    "deadline_iso": n.deadline_iso,
                    "verdict": ev["verdict"],
                }
            )
    upcoming_deadlines.sort(key=lambda x: x["deadline_iso"])

    pending_tasks = (
        db.query(ActionTaskRecord)
        .filter(
            ActionTaskRecord.user_id == auth.user_id,
            ActionTaskRecord.institution_id == auth.institution_id,
            ActionTaskRecord.status != "Completed",
        )
        .order_by(ActionTaskRecord.due_date.asc().nulls_last())
        .limit(10)
        .all()
    )

    apps = (
        db.query(ApplicationRecord)
        .filter(
            ApplicationRecord.user_id == auth.user_id,
            ApplicationRecord.institution_id == auth.institution_id,
        )
        .order_by(ApplicationRecord.updated_at.desc())
        .all()
    )
    stage_counts: Dict[str, int] = {}
    for a in apps:
        stage_counts[a.status] = stage_counts.get(a.status, 0) + 1

    announcements = (
        db.query(InstitutionAnnouncementRecord)
        .filter(InstitutionAnnouncementRecord.institution_id == auth.institution_id)
        .order_by(InstitutionAnnouncementRecord.created_at.desc())
        .limit(6)
        .all()
    )

    return {
        "student": {
            "user_id": auth.user_uuid,
            "full_name": auth.user.full_name,
            "email": auth.user.email,
            "institution_name": auth.institution.institution_name,
            "institution_code": auth.institution.institution_code,
            "role": auth.role,
        },
        "profile_completion_pct": profile_completion_pct,
        "profile": (
            {
                "degree": profile.degree,
                "branch": profile.branch,
                "graduation_year": profile.graduation_year,
                "cgpa": profile.cgpa,
                "grading_scale": getattr(profile, "grading_scale", None) or "10.0",
                "active_backlogs": profile.active_backlogs,
                "historical_backlogs": getattr(profile, "historical_backlogs", None),
                "class_10_percentage": getattr(profile, "class_10_percentage", None),
                "class_12_percentage": getattr(profile, "class_12_percentage", None),
                "education_gap_years": getattr(profile, "education_gap_years", None),
                "student_identifier": profile.student_identifier,
            }
            if profile is not None
            else None
        ),
        "eligible_count": len(eligible_notices),
        "total_visible_notices": len(visible_notices),
        "pending_tasks_count": len(pending_tasks),
        "total_applications": len(apps),
        "application_stage_counts": stage_counts,
        "eligible_opportunities": eligible_notices[:8],
        "upcoming_deadlines": upcoming_deadlines[:8],
        "pending_tasks": [
            {
                "task_id": t.task_id,
                "company_name": t.company_name,
                "title": t.title,
                "due_date": t.due_date,
                "priority": t.priority,
                "status": t.status,
            }
            for t in pending_tasks
        ],
        "recent_notices": recent_notices[:8],
        "announcements": [
            {
                "announcement_id": a.announcement_id,
                "title": a.title,
                "body": a.body,
                "priority": a.priority,
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in announcements
        ],
    }
