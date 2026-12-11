"""Groq-independent deterministic intent router for placement operations.

Handles database-backed operations (saved opportunities, cross-conversation search
history, applications, student profile, placement status), cached-result follow-ups
(skills, graduation year, top-N comparisons, saved comparisons), and generic
arbitrary-branch eligibility checks without consuming LLM quota.
"""

import re
import time
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.agents.executor import StepExecutor
from app.agents.followup_handler import (
    _extract_inr_threshold,
    _format_job_brief,
    _format_profile_summary,
    try_handle_contextual_followup,
)
from app.agents.planner import (
    OVERVIEW_KEYWORDS,
    is_personal_eligibility_request,
)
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
)
from app.services.notice_qa import try_answer_notice_question
from app.services.search_history import query_discovered_opportunities
from app.tools.eligibility_engine import (
    evaluate_comprehensive_eligibility,
    extract_branch_from_query,
)
from app.tools.job_enrichment import enrich_job_dict, extract_technologies
from app.tools.registry import ToolRegistry

_SAMPLE_DEMO_RE = re.compile(r"\b(sample|demo|demonstration)\b", re.IGNORECASE)
_SAMPLE_OPPORTUNITY_CONTEXT_RE = re.compile(
    r"\b(placement|opportunity|overview|drive|demo-swe-2026|apexgrid)\b",
    re.IGNORECASE,
)
_SAMPLE_OVERVIEW_ACTION_RE = re.compile(
    r"\b(show|view|get|display|tell|what\s+is|describe|overview|details|summary|criteria|rounds|requirements)\b",
    re.IGNORECASE,
)
_THIRD_PERSON_BRANCH_RE = re.compile(
    r"\b(?:can|are|is|do|does|would)\s+(?:a|an)?\s*[a-z0-9 &/.-]{1,40}\s+students?\b",
    re.IGNORECASE,
)
_FIRST_PERSON_PROFILE_RE = re.compile(
    r"\b(?:am\s+i|do\s+i|can\s+i|my\s+eligibility|for\s+me)\b",
    re.IGNORECASE,
)

# Profile intent
_PROFILE_QUERY_RE = re.compile(
    r"\b(show|view|what\s+is|get|display)\b.*\b(my\s+profile|student\s+profile|academic\s+profile)\b",
    re.IGNORECASE,
)

# Cross-conversation search history intents
_HISTORY_QUERY_RE = re.compile(
    r"\b("
    r"found\s+yesterday|searched\s+yesterday|yesterday(?:'s)?\s+(?:jobs|internships|searches)|"
    r"previous\s+(?:sde|software|full[- ]?stack|backend|frontend|internship|job)?\s*search(?:es)?|"
    r"previous\s+conversations?|past\s+conversations?|earlier\s+conversations?|"
    r"searched\s+for\s+in\s+[a-z]+|companies\s+did\s+we\s+find\s+last\s+time|"
    r"jobs\s+you\s+showed\s+me\s+earlier|previously\s+discovered\s+opportunities|"
    r"search\s+history|past\s+searches"
    r")\b",
    re.IGNORECASE,
)

# Saved opportunities intents
_SAVED_LIST_RE = re.compile(
    r"\b(saved\s+(?:opportunit(?:y|ies)|jobs?|internships?|roles?|listings?)|job\s+i\s+saved\s+earlier)\b",
    re.IGNORECASE,
)
_REMOVE_SAVED_RE = re.compile(
    r"\b(remove|delete|unsave)\b.*\b(saved|opportunity|job|internship)\b",
    re.IGNORECASE,
)
_CONFIRM_REMOVE_RE = re.compile(
    r"\b(confirm|yes)\b.*\b(remove|delete|unsave)\b|\b(confirm\s+removal)\b",
    re.IGNORECASE,
)
_COMPARE_WITH_SAVED_RE = re.compile(
    r"\bcompare\b.*\b(saved|my\s+saved)\b",
    re.IGNORECASE,
)
_COMPARE_SAVED_RE = re.compile(
    r"\bcompare\s+(?:my\s+)?saved\b",
    re.IGNORECASE,
)
_COMPARE_CURRENT_WITH_PREVIOUS_RE = re.compile(
    r"\bcompare\b.*\b(current|these)\b.*\b(previously\s+discovered|previous|earlier|history)\b",
    re.IGNORECASE,
)
_COMPARE_FIRST_N_RE = re.compile(
    r"\bcompare\b.*?\b(?:first|top)\s+(two|three|four|five|2|3|4|5)\b",
    re.IGNORECASE,
)
_SMALL_NUM_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5}

# Applications & placement status (read-only)
_APPLICATIONS_LIST_RE = re.compile(
    r"\b(my\s+applications?|application\s+status|companies\s+have\s+i\s+applied\s+to|show\s+applications?)\b",
    re.IGNORECASE,
)
_PLACEMENT_STATUS_RE = re.compile(
    r"\b(current\s+placement\s+status|placement\s+status|placement\s+summary|placement\s+stats)\b",
    re.IGNORECASE,
)

# Follow-up skill / grad-year / combined internship+location / save-by-name
_SKILL_FOLLOWUP_RE = re.compile(
    r"\b(require|requiring|using|with|mentioning)\s+([A-Za-z0-9\.\+#]+(?:\s*(?:,|and)\s*[A-Za-z0-9\.\+#]+)*)",
    re.IGNORECASE,
)
_GRAD_YEAR_FOLLOWUP_RE = re.compile(
    r"\b(which|show|filter)\b.*\b(202[5-9])\s*(?:grad|grads|graduates?|batch)\b",
    re.IGNORECASE,
)
_INTERN_IN_LOC_FOLLOWUP_RE = re.compile(
    r"\b(?:only|just|filter|show)\b.*\binternships?\b.*\bin\s+([A-Za-z][A-Za-z\s\-]{1,30}?)(?:\?|\.|!|$)",
    re.IGNORECASE,
)
_SAVE_BY_NAME_RE = re.compile(
    r"^\s*save\s+(?:the\s+)?(?:opportunity\s+|job\s+|internship\s+)?(.+?)(?:\s+to\s+my\s+saved.*)?\.?\s*$",
    re.IGNORECASE,
)
_PRIOR_CONTEXT_HINT_RE = re.compile(
    r"\b(these|those|them|earlier|previous|above|opportunities|jobs|listings)\b",
    re.IGNORECASE,
)


def _attach_obs(
    state: AgentState,
    *,
    started: float,
    intent: str,
    mode: str = "deterministic_router",
) -> AgentState:
    tools: List[str] = []
    for obs in state.observations:
        if obs.tool_name not in tools:
            tools.append(obs.tool_name)
    state.observability = RunObservability(
        provider="deterministic",
        model="deterministic-router",
        execution_mode=mode,
        user_intent=intent,
        selected_tools=tools,
        llm_call_count=0,
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        total_duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
        error_classification=(
            (state.error_code or "failed").lower()
            if state.status == AgentStatus.FAILED
            else None
        ),
        deterministic_fallback_used=False,
    )
    return state


def _run_single_tool(
    *,
    goal: str,
    student_profile: Optional[StudentProfile],
    max_iterations: int,
    registry: ToolRegistry,
    tool_name: str,
    tool_args: Dict[str, Any],
    purpose: str,
) -> Tuple[AgentState, Observation]:
    state = AgentState(
        goal=goal,
        student_profile=student_profile,
        max_iterations=max_iterations,
        status=AgentStatus.RUNNING,
        iteration_count=1,
    )
    step = PlanStep(
        step_id=1,
        tool_name=tool_name,
        tool_arguments=tool_args,
        purpose=purpose,
    )
    state.plan.append(step)
    executor = StepExecutor(registry)
    trace, obs = executor.execute_step(step)
    trace.iteration = 1
    trace.decision_action = "call_tool"
    state.execution_trace.append(trace)
    state.observations.append(obs)
    return state, obs


def _extract_location_hint(text: str) -> Optional[str]:
    m = re.search(r"\bin\s+([A-Za-z][A-Za-z\s\-]{1,30}?)(?:\s+only|\s+jobs|\s+internships|\?|\.|!|$)", text, re.IGNORECASE)
    if not m:
        return None
    candidate = m.group(1).strip()
    if candidate.lower() in {"india", "the", "my", "previous", "earlier", "these", "those"}:
        return None
    return candidate


def _extract_history_keyword(text: str) -> Optional[str]:
    lower = text.lower()
    for kw in ("full-stack", "full stack", "fullstack", "backend", "frontend", "sde", "software", "python", "react", "node", "internship", "intern"):
        if kw in lower:
            return kw
    return None


def _route_sample_demo_query(
    *,
    text: str,
    student_profile: Optional[StudentProfile],
    registry: ToolRegistry,
    max_iterations: int,
    started: float,
) -> Optional[AgentState]:
    """Deterministically execute sample/demo overview or 2-step eligibility pipeline."""
    if not _SAMPLE_OPPORTUNITY_CONTEXT_RE.search(text):
        return None

    lower = text.lower()
    asks_eligibility = is_personal_eligibility_request(text)
    asks_overview = bool(
        _SAMPLE_OVERVIEW_ACTION_RE.search(text)
        or any(kw in lower for kw in OVERVIEW_KEYWORDS)
    )

    if not asks_eligibility and not asks_overview:
        return None
    if not registry.has("get_placement_overview"):
        return None

    if asks_eligibility:
        if not registry.has("check_eligibility"):
            return None
        if student_profile is None:
            state = AgentState(
                goal=text,
                student_profile=None,
                max_iterations=max_iterations,
                status=AgentStatus.FAILED,
                iteration_count=1,
                error_code="STUDENT_PROFILE_REQUIRED",
                errors=["Cannot evaluate eligibility without a validated student_profile."],
                final_response=(
                    "A student profile (CGPA, branch, and active backlogs) is required to "
                    "evaluate placement eligibility."
                ),
            )
            return _attach_obs(state, started=started, intent="sample_eligibility_check")

        state = AgentState(
            goal=text,
            student_profile=student_profile,
            max_iterations=max_iterations,
            status=AgentStatus.RUNNING,
        )
        executor = StepExecutor(registry)

        # Step 1: Retrieve sample placement overview & verified demo criteria
        step1 = PlanStep(
            step_id=1,
            tool_name="get_placement_overview",
            tool_arguments={"opportunity_id": "demo-swe-2026"},
            purpose="Retrieve the sample placement opportunity overview and criteria.",
        )
        state.plan.append(step1)
        trace1, obs1 = executor.execute_step(step1)
        trace1.iteration = 1
        trace1.decision_action = "call_tool"
        state.execution_trace.append(trace1)
        state.observations.append(obs1)
        state.iteration_count = 1
        if not obs1.success:
            err_msg = obs1.error or "Failed to retrieve sample placement overview."
            state.status = AgentStatus.FAILED
            state.error_code = "TOOL_FAILURE"
            state.errors.append(err_msg)
            state.final_response = err_msg
            return _attach_obs(state, started=started, intent="sample_eligibility_check")
        state.current_step_index = 1

        criteria = obs1.data.get("eligibility_criteria")
        if not isinstance(criteria, dict):
            state.status = AgentStatus.FAILED
            state.error_code = "PLACEMENT_OVERVIEW_REQUIRED"
            state.errors.append("Sample placement overview is missing eligibility_criteria.")
            state.final_response = "Placement opportunity criteria must be retrieved before evaluating eligibility."
            return _attach_obs(state, started=started, intent="sample_eligibility_check")

        override_branch = (
            extract_branch_from_query(text)
            if not _FIRST_PERSON_PROFILE_RE.search(text)
            and _THIRD_PERSON_BRANCH_RE.search(text)
            else None
        )
        source_label = (
            f"{obs1.data.get('company_name', 'Sample Opportunity')} "
            f"(Demo ID: {obs1.data.get('opportunity_id', 'demo-swe-2026')})"
        )
        elig_args: Dict[str, Any] = {
            "student_cgpa": student_profile.cgpa,
            "required_min_cgpa": criteria["min_cgpa"],
            "student_branch": override_branch or student_profile.branch,
            "eligible_branches": list(criteria["eligible_branches"]),
            "active_backlogs": student_profile.active_backlogs,
            "max_allowed_backlogs": criteria.get("max_active_backlogs", 0),
            "criteria_source": source_label,
        }
        if student_profile.degree is not None:
            elig_args["student_degree"] = student_profile.degree
        if student_profile.graduation_year is not None:
            elig_args["student_graduation_year"] = student_profile.graduation_year

        # Step 2: Run deterministic eligibility evaluation against retrieved criteria
        step2 = PlanStep(
            step_id=2,
            tool_name="check_eligibility",
            tool_arguments=elig_args,
            purpose="Evaluate the student profile against the sample opportunity criteria.",
        )
        state.plan.append(step2)
        trace2, obs2 = executor.execute_step(step2)
        trace2.iteration = 2
        trace2.decision_action = "call_tool"
        state.execution_trace.append(trace2)
        state.observations.append(obs2)
        state.iteration_count = 2
        if not obs2.success:
            err_msg = obs2.error or "Failed to evaluate eligibility."
            state.status = AgentStatus.FAILED
            state.error_code = "TOOL_FAILURE"
            state.errors.append(err_msg)
            state.final_response = err_msg
            return _attach_obs(state, started=started, intent="sample_eligibility_check")
        state.current_step_index = 2

        elig_data = obs2.data or {}
        is_eligible = elig_data.get("eligible")
        verdict_label = (
            "Eligible"
            if is_eligible is True
            else "Not Eligible"
            if is_eligible is False
            else "Unknown"
        )
        company_name = obs1.data.get("company_name", "ApexGrid Systems (Sample Demo)")
        role_name = obs1.data.get("role", "Graduate Software Engineer")
        lines = [
            f"Sample Demo Opportunity: {company_name} — {role_name}",
            f"Eligibility Verdict: {verdict_label}",
            f"Criteria: Min CGPA {criteria['min_cgpa']} | Branches: {', '.join(criteria['eligible_branches'])} | Max active backlogs: {criteria.get('max_active_backlogs', 0)}",
        ]
        summary = elig_data.get("summary")
        if summary:
            lines.append(str(summary))
        reasons = elig_data.get("rejection_reasons") or []
        if reasons:
            lines.append("Reasons:")
            for reason in reasons:
                lines.append(f"• {reason}")
        lines.append("Note: Demonstration sample placement data only — not a live campus notice.")

        state.status = AgentStatus.COMPLETED
        state.final_response = "\n".join(lines)
        return _attach_obs(state, started=started, intent="sample_eligibility_check")

    # Overview-only sample placement query
    state, obs = _run_single_tool(
        goal=text,
        student_profile=student_profile,
        max_iterations=max_iterations,
        registry=registry,
        tool_name="get_placement_overview",
        tool_args={"opportunity_id": "demo-swe-2026"},
        purpose="Retrieve the sample placement opportunity overview.",
    )
    if not obs.success:
        err_msg = obs.error or "Failed to retrieve sample placement overview."
        state.status = AgentStatus.FAILED
        state.error_code = "TOOL_FAILURE"
        state.errors.append(err_msg)
        state.final_response = err_msg
        return _attach_obs(state, started=started, intent="sample_overview")

    data = obs.data or {}
    criteria = data.get("eligibility_criteria") or {}
    rounds = data.get("selection_rounds") or []
    lines = [
        f"Sample Demo Opportunity: {data.get('company_name', 'ApexGrid Systems (Sample Demo)')} — {data.get('role', 'Graduate Software Engineer')}",
        f"• Location: {data.get('location', 'Not specified')} | CTC: {data.get('ctc_lpa', 'N/A')} LPA | Deadline: {data.get('application_deadline', 'Not specified')}",
        f"• Eligibility Criteria: Min CGPA {criteria.get('min_cgpa', 'N/A')} | Branches: {', '.join(criteria.get('eligible_branches') or [])} | Max active backlogs: {criteria.get('max_active_backlogs', 0)}",
    ]
    if rounds:
        lines.append(f"• Selection Rounds: {', '.join(rounds)}")
    lines.append("Note: Demonstration sample placement data only — not a live campus notice.")
    state.status = AgentStatus.COMPLETED
    state.final_response = "\n".join(lines)
    return _attach_obs(state, started=started, intent="sample_overview")


def try_route_deterministically(
    *,
    message: str,
    conversation_id: Optional[str],
    prior_context: Optional[Dict[str, Any]],
    student_profile: Optional[StudentProfile],
    registry: ToolRegistry,
    db: Session,
    max_iterations: int,
    route_basic_db_reads: bool = True,
    user_id: Optional[int] = None,
    institution_id: Optional[int] = None,
    is_officer: bool = False,
) -> Optional[AgentState]:
    """Route placement operations deterministically without calling Groq when possible.

    Parameters
    ----------
    route_basic_db_reads:
        When True (default in production and whenever Groq is unavailable), simple
        read queries like 'Show my saved opportunities', 'Show my applications',
        and 'Show me the placement status' execute directly against PostgreSQL
        with 0 LLM calls.
    """
    text = message.strip()
    if not text:
        return None

    started = time.perf_counter()

    if _SAMPLE_DEMO_RE.search(text):
        if route_basic_db_reads:
            return _route_sample_demo_query(
                text=text,
                student_profile=student_profile,
                registry=registry,
                max_iterations=max_iterations,
                started=started,
            )
        return None
    recent_jobs: List[Dict[str, Any]] = []
    retrieved_at: Optional[str] = None
    if prior_context and isinstance(prior_context.get("recent_jobs"), list):
        recent_jobs = [
            enrich_job_dict(j) if isinstance(j, dict) and "work_mode" not in j else j
            for j in prior_context["recent_jobs"]
            if isinstance(j, dict)
        ]
        retrieved_at = prior_context.get("recent_jobs_retrieved_at")

    # ------------------------------------------------------------------
    # 1. Student profile retrieval (always Groq-independent)
    # ------------------------------------------------------------------
    if _PROFILE_QUERY_RE.search(text):
        state = AgentState(
            goal=text,
            student_profile=student_profile,
            max_iterations=max_iterations,
            status=AgentStatus.COMPLETED,
            iteration_count=1,
            final_response=(
                f"Your saved student profile in PostgreSQL:\n• {_format_profile_summary(student_profile)}"
                if student_profile is not None
                else "No student profile is currently saved in PostgreSQL. Use the Student Profile panel to add your CGPA, branch, degree, graduation year, and active backlogs."
            ),
        )
        return _attach_obs(state, started=started, intent="profile_retrieval")

    # ------------------------------------------------------------------
    # 2. Compare current results with previously discovered opportunities
    # ------------------------------------------------------------------
    if _COMPARE_CURRENT_WITH_PREVIOUS_RE.search(text) and registry.has("search_job_history"):
        hist = query_discovered_opportunities(
            db,
            user_id=user_id,
            institution_id=institution_id,
            exclude_conversation_id=conversation_id,
            page=1,
            page_size=20,
        )
        prev_items = hist["items"]
        cur_keys = {str(j.get("opportunity_key") or j.get("url") or j.get("title")) for j in recent_jobs}
        prev_keys = {str(j.get("opportunity_key") or j.get("url") or j.get("title")) for j in prev_items}
        overlap = [j for j in recent_jobs if str(j.get("opportunity_key") or j.get("url") or j.get("title")) in prev_keys]
        new_only = [j for j in recent_jobs if str(j.get("opportunity_key") or j.get("url") or j.get("title")) not in prev_keys]

        state, obs = _run_single_tool(
            goal=text,
            student_profile=student_profile,
            max_iterations=max_iterations,
            registry=registry,
            tool_name="search_job_history",
            tool_args={"page": 1, "page_size": 15},
            purpose="Retrieve historical discovered opportunities for comparison.",
        )
        lines = [
            f"Comparison between current search ({len(recent_jobs)} listing(s)) and earlier persisted searches ({len(prev_items)} unique listing(s)):",
            f"• New in current search: {len(new_only)}",
            f"• Previously discovered earlier: {len(overlap)}",
        ]
        if new_only:
            lines.append("\nNew listings:")
            for i, j in enumerate(new_only[:6], start=1):
                lines.append("  " + _format_job_brief(i, j))
        if prev_items:
            lines.append("\nEarlier discovered opportunities from PostgreSQL history:")
            for i, j in enumerate(prev_items[:6], start=1):
                lines.append("  " + _format_job_brief(i, j))
        state.status = AgentStatus.COMPLETED
        state.final_response = "\n".join(lines)
        return _attach_obs(state, started=started, intent="compare_history")

    # ------------------------------------------------------------------
    # 3. Cross-conversation persistent search history queries
    # ------------------------------------------------------------------
    if _HISTORY_QUERY_RE.search(text) and registry.has("search_job_history"):
        yesterday_only = "yesterday" in text.lower()
        loc_hint = _extract_location_hint(text)
        kw_hint = _extract_history_keyword(text)
        args: Dict[str, Any] = {"page": 1, "page_size": 15}
        if yesterday_only:
            args["yesterday_only"] = True
        if loc_hint:
            args["location"] = loc_hint
        if kw_hint and kw_hint not in ("internship", "intern"):
            args["keyword"] = kw_hint
        if "intern" in text.lower():
            args["role_type"] = "Internship"

        state, obs = _run_single_tool(
            goal=text,
            student_profile=student_profile,
            max_iterations=max_iterations,
            registry=registry,
            tool_name="search_job_history",
            tool_args=args,
            purpose="Retrieve previously discovered opportunities from PostgreSQL search history.",
        )
        if not obs.success:
            state.status = AgentStatus.FAILED
            state.error_code = "TOOL_FAILURE"
            state.errors.append(obs.error or "Failed to query search history.")
            state.final_response = obs.error or "Could not query search history."
            return _attach_obs(state, started=started, intent="search_history")

        data = obs.data
        jobs = data.get("jobs") or []
        runs = data.get("search_runs") or []
        if not jobs:
            state.status = AgentStatus.COMPLETED
            state.final_response = (
                "No matching historical job opportunities were found in PostgreSQL search history "
                "for that timeframe or filter. Run a live search first to build persistent history."
            )
            return _attach_obs(state, started=started, intent="search_history")

        companies = sorted({str(j.get("company")) for j in jobs if j.get("company")})
        lines = [
            f"Found {data.get('total', len(jobs))} historical opportunity/opportunities in PostgreSQL "
            f"(across {len(runs)} recent search run(s)):"
        ]
        if "companies" in text.lower() and companies:
            lines.append("Companies discovered: " + ", ".join(companies[:15]))
        for i, job in enumerate(jobs[:10], start=1):
            ts = job.get("retrieved_at") or ""
            saved_tag = " [Saved]" if job.get("is_saved") else ""
            lines.append("  " + _format_job_brief(i, job) + f"{saved_tag}" + (f" (found {ts[:10]})" if ts else ""))
        state.status = AgentStatus.COMPLETED
        state.final_response = "\n".join(lines)
        return _attach_obs(state, started=started, intent="search_history")

    # ------------------------------------------------------------------
    # 4. Remove saved opportunity (requires explicit confirmation)
    # ------------------------------------------------------------------
    if _REMOVE_SAVED_RE.search(text) and registry.has("remove_saved_opportunity"):
        confirmed = bool(_CONFIRM_REMOVE_RE.search(text))
        # Extract target company/title snippet after remove/delete/unsave
        cleaned_target = re.sub(
            r"\b(please|confirm|yes|remove|delete|unsave|the|my|saved|opportunity|job|internship|from|list)\b",
            " ",
            text,
            flags=re.IGNORECASE,
        )
        cleaned_target = " ".join(cleaned_target.split()).strip(" .?!\"'")
        if not confirmed:
            state, obs = _run_single_tool(
                goal=text,
                student_profile=student_profile,
                max_iterations=max_iterations,
                registry=registry,
                tool_name="list_saved_opportunities",
                tool_args={"keyword": cleaned_target} if cleaned_target else {},
                purpose="Inspect saved opportunities before confirming removal.",
            )
            opps = (obs.data or {}).get("opportunities") or []
            if not opps:
                state.status = AgentStatus.COMPLETED
                state.final_response = (
                    f"No saved opportunity matched '{cleaned_target}'."
                    if cleaned_target
                    else "You have no saved opportunities to remove."
                )
                return _attach_obs(state, started=started, intent="remove_saved_opportunity")
            target = opps[0]
            state.status = AgentStatus.COMPLETED
            state.final_response = (
                f"Please confirm removal of saved opportunity:\n"
                f"• {target.get('title')} at {target.get('company')} (ID #{target.get('id')})\n"
                f"Reply with: \"Confirm remove {target.get('company')}\" to permanently delete it."
            )
            return _attach_obs(state, started=started, intent="remove_saved_opportunity")

        remove_args: Dict[str, Any] = {"confirmed": True}
        id_match = re.search(r"#\s*(\d+)", text)
        if id_match:
            remove_args["opportunity_id"] = int(id_match.group(1))
        elif cleaned_target:
            remove_args["company"] = cleaned_target
        state, obs = _run_single_tool(
            goal=text,
            student_profile=student_profile,
            max_iterations=max_iterations,
            registry=registry,
            tool_name="remove_saved_opportunity",
            tool_args=remove_args,
            purpose="Remove confirmed saved opportunity from PostgreSQL.",
        )
        if obs.success and obs.data.get("deleted"):
            opp = obs.data.get("opportunity") or {}
            state.status = AgentStatus.COMPLETED
            state.final_response = (
                f"Removed saved opportunity: {opp.get('title')} at {opp.get('company')}."
            )
        else:
            state.status = AgentStatus.COMPLETED
            state.final_response = (obs.data or {}).get(
                "message", "No matching saved opportunity was removed."
            )
        return _attach_obs(state, started=started, intent="remove_saved_opportunity")

    # ------------------------------------------------------------------
    # 5. Compare current jobs with saved jobs OR compare saved jobs
    # ------------------------------------------------------------------
    if (_COMPARE_WITH_SAVED_RE.search(text) or _COMPARE_SAVED_RE.search(text)) and registry.has("list_saved_opportunities"):
        state, obs = _run_single_tool(
            goal=text,
            student_profile=student_profile,
            max_iterations=max_iterations,
            registry=registry,
            tool_name="list_saved_opportunities",
            tool_args={"limit": 20},
            purpose="Load saved opportunities from PostgreSQL for comparison.",
        )
        saved_opps = (obs.data or {}).get("opportunities") or []
        if not saved_opps:
            state.status = AgentStatus.COMPLETED
            state.final_response = (
                "You currently have no saved opportunities in PostgreSQL to compare against."
            )
            return _attach_obs(state, started=started, intent="compare_saved")

        lines = [f"Saved Opportunities ({len(saved_opps)}):"]
        for i, opp in enumerate(saved_opps[:8], start=1):
            enr = enrich_job_dict(opp)
            lines.append("  " + _format_job_brief(i, enr))
        if _COMPARE_WITH_SAVED_RE.search(text) and recent_jobs:
            lines.append(f"\nCurrent Search Results ({len(recent_jobs)}):")
            for i, job in enumerate(recent_jobs[:8], start=1):
                lines.append("  " + _format_job_brief(i, job))
        state.status = AgentStatus.COMPLETED
        state.final_response = "\n".join(lines)
        return _attach_obs(state, started=started, intent="compare_saved")

    # ------------------------------------------------------------------
    # 6. Compare the first N cached opportunities ("Compare the first three")
    # ------------------------------------------------------------------
    first_n_match = _COMPARE_FIRST_N_RE.search(text)
    if first_n_match and registry.has("filter_recent_jobs"):
        if not recent_jobs:
            state = AgentState(
                goal=text,
                student_profile=student_profile,
                max_iterations=max_iterations,
                status=AgentStatus.COMPLETED,
                iteration_count=1,
                final_response="No cached job listings exist in this conversation yet. Run a search first.",
            )
            return _attach_obs(state, started=started, intent="compare_opportunities")
        tok = first_n_match.group(1).lower()
        count = _SMALL_NUM_WORDS.get(tok) or int(tok)
        subset = recent_jobs[:count]
        state, obs = _run_single_tool(
            goal=text,
            student_profile=student_profile,
            max_iterations=max_iterations,
            registry=registry,
            tool_name="filter_recent_jobs",
            tool_args={},
            purpose=f"Retrieve cached opportunities to compare the first {count}.",
        )
        lines = [f"Side-by-side comparison of the first {len(subset)} opportunity/opportunities:"]
        for i, job in enumerate(subset, start=1):
            techs = ", ".join(job.get("technologies") or []) or "Not specified"
            lines.append(
                f"\n#{i} {job.get('title')} — {job.get('company') or 'Company not listed'}\n"
                f"  • Location: {job.get('location') or 'Not specified'} ({job.get('work_mode') or 'Not specified'})\n"
                f"  • Type: {job.get('role_type') or 'Not specified'} | Experience: {job.get('experience_requirement')}\n"
                f"  • Compensation: {job.get('compensation_display') or 'Not disclosed'}\n"
                f"  • Skills: {techs} | Eligibility: {'Verified' if job.get('eligibility_verified') else 'Unknown / Not verified'}\n"
                f"  • Link: {job.get('url') or 'Not provided'}"
            )
        state.status = AgentStatus.COMPLETED
        state.final_response = "\n".join(lines)
        return _attach_obs(state, started=started, intent="compare_opportunities")

    # ------------------------------------------------------------------
    # 7. Follow-up skill / grad-year / internship-in-city filtering on cached jobs
    # ------------------------------------------------------------------
    if recent_jobs and registry.has("filter_recent_jobs"):
        # 7a. "Show only internships in Bangalore"
        intern_loc = _INTERN_IN_LOC_FOLLOWUP_RE.search(text)
        if intern_loc:
            city = intern_loc.group(1).strip()
            state, obs = _run_single_tool(
                goal=text,
                student_profile=student_profile,
                max_iterations=max_iterations,
                registry=registry,
                tool_name="filter_recent_jobs",
                tool_args={"role_type": "Internship", "location": city},
                purpose=f"Filter cached results for internships in {city}.",
            )
            matched = (obs.data or {}).get("matching_jobs") or []
            lines = [f"Filtered {len(recent_jobs)} cached listing(s) for internships in {city}:"]
            if matched:
                for i, job in enumerate(matched, start=1):
                    lines.append("  " + _format_job_brief(i, job))
            else:
                lines.append(f"No cached internships matched location '{city}'.")
            state.status = AgentStatus.COMPLETED
            state.final_response = "\n".join(lines)
            return _attach_obs(state, started=started, intent="location_filter")

        # 7b. "Which opportunities accept 2027 graduates?"
        grad_m = _GRAD_YEAR_FOLLOWUP_RE.search(text)
        if grad_m and _PRIOR_CONTEXT_HINT_RE.search(text):
            yr = int(grad_m.group(2))
            state, obs = _run_single_tool(
                goal=text,
                student_profile=student_profile,
                max_iterations=max_iterations,
                registry=registry,
                tool_name="filter_recent_jobs",
                tool_args={"graduation_year": yr},
                purpose=f"Filter cached opportunities mentioning {yr} graduates.",
            )
            matched = (obs.data or {}).get("matching_jobs") or []
            lines = [
                f"Checked {len(recent_jobs)} cached listing(s) for explicit {yr} graduate eligibility mentions:"
            ]
            if matched:
                lines.append(f"Explicitly mentioning {yr} (unverified — confirm on official posting) ({len(matched)}):")
                for i, job in enumerate(matched, start=1):
                    lines.append("  " + _format_job_brief(i, job))
            else:
                lines.append(
                    f"0 listings explicitly state '{yr} graduates' in their snippet. "
                    "Listings that omit graduation year are marked 'Not specified' (never assumed ineligible)."
                )
            state.status = AgentStatus.COMPLETED
            state.final_response = "\n".join(lines)
            return _attach_obs(state, started=started, intent="graduation_year_filter")

        # 7c. "Show jobs that require React" (when referencing cached results)
        skill_m = _SKILL_FOLLOWUP_RE.search(text)
        if skill_m and not text.lower().startswith("find "):
            mentioned_techs = extract_technologies("", skill_m.group(2))
            kw_target = mentioned_techs[0] if mentioned_techs else skill_m.group(2).strip().split()[0]
            if kw_target and len(kw_target) >= 2 and kw_target.lower() not in ("a", "an", "the", "stipend", "salary"):
                state, obs = _run_single_tool(
                    goal=text,
                    student_profile=student_profile,
                    max_iterations=max_iterations,
                    registry=registry,
                    tool_name="filter_recent_jobs",
                    tool_args={"keyword": kw_target},
                    purpose=f"Filter cached results requiring {kw_target}.",
                )
                matched = (obs.data or {}).get("matching_jobs") or []
                lines = [f"Filtered {len(recent_jobs)} cached listing(s) mentioning '{kw_target}':"]
                if matched:
                    for i, job in enumerate(matched, start=1):
                        lines.append("  " + _format_job_brief(i, job))
                else:
                    lines.append(f"No cached listings explicitly mention '{kw_target}'.")
                state.status = AgentStatus.COMPLETED
                state.final_response = "\n".join(lines)
                return _attach_obs(state, started=started, intent="skill_filter")

    # ------------------------------------------------------------------
    # 8. Arbitrary branch eligibility follow-up ("Which of these accept ECE students?")
    #    Handled BEFORE generic followup_handler so any branch works without
    #    mutating the user's saved profile.
    # ------------------------------------------------------------------
    queried_branch = extract_branch_from_query(text)
    if (
        queried_branch is not None
        and _PRIOR_CONTEXT_HINT_RE.search(text)
        and not text.lower().startswith("find ")
        and recent_jobs
    ):
        state = AgentState(
            goal=text,
            student_profile=student_profile,
            max_iterations=max_iterations,
            status=AgentStatus.RUNNING,
            iteration_count=1,
        )
        # Check if any cached job actually carries verified structured criteria
        verified_results: List[Dict[str, Any]] = []
        unverified_count = 0
        for job in recent_jobs:
            criteria = job.get("eligibility_criteria")
            if job.get("eligibility_verified") and isinstance(criteria, dict):
                ev = evaluate_comprehensive_eligibility(
                    student_branch=queried_branch,
                    student_cgpa=student_profile.cgpa if student_profile else None,
                    active_backlogs=student_profile.active_backlogs if student_profile else None,
                    student_degree=student_profile.degree if student_profile else None,
                    student_graduation_year=student_profile.graduation_year if student_profile else None,
                    required_min_cgpa=criteria.get("min_cgpa"),
                    eligible_branches=criteria.get("eligible_branches"),
                    excluded_branches=criteria.get("excluded_branches"),
                    all_engineering_branches=bool(criteria.get("all_engineering_branches")),
                    circuital_only=bool(criteria.get("circuital_only")),
                    max_allowed_backlogs=criteria.get("max_active_backlogs"),
                    eligible_degrees=criteria.get("eligible_degrees"),
                    eligible_graduation_years=criteria.get("eligible_graduation_years"),
                    criteria_source=job.get("criteria_source") or f"{job.get('company')} — {job.get('title')}",
                )
                verified_results.append({"job": job, "evaluation": ev})
            else:
                unverified_count += 1

        if verified_results:
            first_eval = verified_results[0]["evaluation"]
            payload = first_eval
            lines = [
                f"Deterministic branch eligibility for {queried_branch} (without modifying your saved profile):"
            ]
            for item in verified_results:
                j = item["job"]
                ev = item["evaluation"]
                lines.append(
                    f"• {j.get('title')} — {j.get('company')}: {ev['verdict'].upper()} — {ev['summary']} "
                    f"(Source: {ev.get('criteria_source')})"
                )
        else:
            payload = {
                "eligible": None,
                "verdict": "unknown",
                "rejection_reasons": [],
                "missing_information": [
                    f"Verified eligible branch list confirming '{queried_branch}' is not published in these live listings.",
                    "Verified minimum CGPA cutoff is not published in these live listings.",
                    "Verified active backlog policy is not published in these live listings.",
                ],
                "checked_conditions": [],
                "criteria_source": "Live Job Search Results (Unverified — structured campus criteria unavailable)",
                "summary": (
                    f"Eligibility for {queried_branch} is Unknown / Not verified across all "
                    f"{unverified_count} cached live listing(s): none publish verified branch, CGPA, or backlog cutoffs."
                ),
            }
            ts_note = f" (retrieved {retrieved_at})" if retrieved_at else ""
            lines = [
                f"Evaluated {len(recent_jobs)} previously retrieved live listing(s){ts_note} "
                f"for branch '{queried_branch}' (your saved profile: {_format_profile_summary(student_profile)} — unchanged):",
                "",
                "Verdict: Unknown / Not verified.",
                f"None of these external live listings publish verified structured branch rules confirming whether {queried_branch} is accepted "
                "(and B.Tech/B.E. wording alone is never used to infer branch eligibility).",
                "\nNext step: Open the official listing link or save verified campus criteria to run a deterministic PASS/FAIL evaluation.",
            ]

        step = PlanStep(
            step_id=1,
            tool_name="check_eligibility",
            tool_arguments={},
            purpose=f"Evaluate branch eligibility for {queried_branch} deterministically.",
            status=StepStatus.SUCCESS,
        )
        state.plan.append(step)
        state.execution_trace.append(
            ExecutionTraceEntry(
                step_number=1,
                iteration=1,
                decision_action="call_tool",
                tool_name="check_eligibility",
                tool_arguments={},
                status=StepStatus.SUCCESS,
                duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
                result=payload,
                error=None,
            )
        )
        state.observations.append(
            Observation(
                step_number=1,
                tool_name="check_eligibility",
                success=True,
                summary=payload["summary"],
                data=payload,
                error=None,
            )
        )
        state.status = AgentStatus.COMPLETED
        state.final_response = "\n".join(lines)
        return _attach_obs(state, started=started, intent="branch_eligibility_check")

    # ------------------------------------------------------------------
    # 9. Existing contextual follow-ups (ordinal save, stipend, remote, location, compare)
    # ------------------------------------------------------------------
    followup_state = try_handle_contextual_followup(
        message=text,
        prior_context=prior_context,
        student_profile=student_profile,
        registry=registry,
        max_iterations=max_iterations,
    )
    if followup_state is not None:
        return followup_state

    # ------------------------------------------------------------------
    # 10. Save by company/title name from cached or historical jobs (0 Groq calls)
    # ------------------------------------------------------------------
    save_name_m = _SAVE_BY_NAME_RE.match(text)
    if save_name_m and registry.has("save_opportunity"):
        query_frag = save_name_m.group(1).strip(" \"'").lower()
        candidates = list(recent_jobs)
        if not candidates:
            candidates = query_discovered_opportunities(
                db,
                user_id=user_id,
                institution_id=institution_id,
                keyword=query_frag,
                page=1,
                page_size=5,
            )["items"]
        matched_job = next(
            (
                j
                for j in candidates
                if query_frag in str(j.get("company") or "").lower()
                or query_frag in str(j.get("title") or "").lower()
                or all(tok in f"{j.get('company', '')} {j.get('title', '')}".lower() for tok in query_frag.split()[:3])
            ),
            None,
        )
        if matched_job is not None:
            save_args: Dict[str, Any] = {
                "title": str(matched_job.get("title") or "Untitled Role")[:255],
                "company": str(matched_job.get("company") or "Company not listed")[:255],
            }
            for key, max_len in (
                ("location", 255),
                ("description", 2000),
                ("salary", 255),
                ("employment_type", 100),
                ("source", 120),
                ("url", 1000),
            ):
                val = matched_job.get(key)
                if isinstance(val, str) and val.strip():
                    save_args[key] = val.strip()[:max_len]
            state, obs = _run_single_tool(
                goal=text,
                student_profile=student_profile,
                max_iterations=max_iterations,
                registry=registry,
                tool_name="save_opportunity",
                tool_args=save_args,
                purpose=f"Save matched opportunity '{save_args['title']}' to PostgreSQL.",
            )
            if obs.success:
                opp = obs.data.get("opportunity") or {}
                verb = "Saved" if obs.data.get("created") else "Already saved"
                state.status = AgentStatus.COMPLETED
                state.final_response = (
                    f"{verb}: {opp.get('title')} at {opp.get('company')}"
                    + (f"\nLink: {opp['url']}" if opp.get("url") else "")
                )
            else:
                state.status = AgentStatus.FAILED
                state.error_code = "TOOL_FAILURE"
                state.errors.append(obs.error or "Failed to save opportunity.")
                state.final_response = obs.error or "Failed to save opportunity."
            return _attach_obs(state, started=started, intent="save_opportunity")

    # ------------------------------------------------------------------
    # 10.5. Notice-grounded deterministic Q&A (0 Groq calls)
    # ------------------------------------------------------------------
    notice_qa = try_answer_notice_question(
        db,
        message=text,
        scope_key="default",
        user_id=user_id,
        institution_id=institution_id,
        is_officer=is_officer,
    )
    if notice_qa is not None:
        state = AgentState(
            goal=text,
            student_profile=student_profile,
            max_iterations=max_iterations,
            status=AgentStatus.COMPLETED,
            iteration_count=1,
            final_response=notice_qa["reply"],
        )
        state.observations.append(
            Observation(
                step_number=1,
                tool_name="notice_qa",
                success=True,
                summary=f"Answered notice question from {len(notice_qa.get('notices_used') or [])} stored notice(s).",
                data={"notices_used": notice_qa.get("notices_used") or []},
                error=None,
            )
        )
        return _attach_obs(state, started=started, intent=notice_qa.get("intent") or "notice_qa")

    # ------------------------------------------------------------------
    # 11. Basic PostgreSQL read queries (saved opportunities, applications,
    #     placement status) — 100% Groq-independent when route_basic_db_reads=True!
    # ------------------------------------------------------------------
    if route_basic_db_reads:
        # 11a. Saved opportunities (with optional internship/company/location/stipend filter)
        if _SAVED_LIST_RE.search(text) and registry.has("list_saved_opportunities"):
            loc_hint = _extract_location_hint(text)
            stipend_min = _extract_inr_threshold(text) if "stipend" in text.lower() or "salary" in text.lower() else None
            intern_only = "intern" in text.lower()
            state, obs = _run_single_tool(
                goal=text,
                student_profile=student_profile,
                max_iterations=max_iterations,
                registry=registry,
                tool_name="list_saved_opportunities",
                tool_args={"limit": 30},
                purpose="List permanently saved opportunities from PostgreSQL.",
            )
            opps = (obs.data or {}).get("opportunities") or []
            filtered_opps = []
            for opp in opps:
                enr = enrich_job_dict(opp)
                if intern_only and enr.get("role_type") != "Internship":
                    continue
                if loc_hint and loc_hint.lower() not in str(opp.get("location") or "").lower():
                    continue
                if stipend_min is not None:
                    mmax = enr.get("monthly_inr_max")
                    if enr.get("compensation_type") not in ("stipend", "monthly_salary") or mmax is None or float(mmax) < stipend_min:
                        continue
                filtered_opps.append({**enr, **opp})

            if not filtered_opps:
                state.status = AgentStatus.COMPLETED
                state.final_response = "You currently have no matching saved opportunities in PostgreSQL."
            else:
                obs.data["opportunities"] = filtered_opps
                obs.data["count"] = len(filtered_opps)
                lines = [f"You have {len(filtered_opps)} saved opportunity/opportunities in PostgreSQL:"]
                for i, opp in enumerate(filtered_opps[:12], start=1):
                    lines.append("  " + _format_job_brief(i, opp))
                state.status = AgentStatus.COMPLETED
                state.final_response = "\n".join(lines)
            return _attach_obs(state, started=started, intent="saved_opportunities")

        # 11b. Applications list
        if _APPLICATIONS_LIST_RE.search(text) and registry.has("list_applications"):
            state, obs = _run_single_tool(
                goal=text,
                student_profile=student_profile,
                max_iterations=max_iterations,
                registry=registry,
                tool_name="list_applications",
                tool_args={"limit": 25},
                purpose="Retrieve tracked applications from PostgreSQL.",
            )
            apps = (obs.data or {}).get("applications") or []
            if not apps:
                state.status = AgentStatus.COMPLETED
                state.final_response = "You currently have no tracked applications in PostgreSQL."
            else:
                lines = [f"You have {len(apps)} tracked application(s) in PostgreSQL:"]
                for i, a in enumerate(apps[:12], start=1):
                    lines.append(
                        f"  {i}. {a.get('company')} — {a.get('role')} [{a.get('status')}]"
                        + (f" (Deadline: {a['deadline']})" if a.get("deadline") else "")
                    )
                state.status = AgentStatus.COMPLETED
                state.final_response = "\n".join(lines)
            return _attach_obs(state, started=started, intent="application_tracking")

        # 11c. Placement status summary
        if _PLACEMENT_STATUS_RE.search(text) and registry.has("get_placement_status"):
            state, obs = _run_single_tool(
                goal=text,
                student_profile=student_profile,
                max_iterations=max_iterations,
                registry=registry,
                tool_name="get_placement_status",
                tool_args={},
                purpose="Retrieve real placement status counts from PostgreSQL.",
            )
            data = obs.data or {}
            saved_cnt = data.get("saved_opportunities_count", 0)
            app_cnt = data.get("total_applications", 0)
            by_status = data.get("applications_by_status") or {}
            breakdown = ", ".join(f"{k}: {v}" for k, v in by_status.items()) if by_status else "none"
            state.status = AgentStatus.COMPLETED
            state.final_response = (
                f"Live PostgreSQL placement status:\n"
                f"• Saved opportunities: {saved_cnt}\n"
                f"• Tracked applications: {app_cnt} (breakdown: {breakdown})"
            )
            return _attach_obs(state, started=started, intent="placement_status")

    return None
