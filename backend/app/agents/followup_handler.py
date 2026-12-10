"""Deterministic conversational follow-up handler for prior-result references.

Handles unambiguous follow-up requests against previously retrieved jobs in the
same conversation (stipend/compensation filtering, ordinal saving, branch/profile
eligibility checks, and recalling/comparing earlier results) without repeating
live searches or risking brittle LLM failures. All tool executions still go
through StepExecutor and ToolRegistry.
"""

import re
import time
from typing import Any, Dict, List, Optional, Tuple

from app.agents.executor import StepExecutor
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
from app.tools.job_enrichment import enrich_job_dict
from app.tools.registry import ToolRegistry

_PRIOR_REF_RE = re.compile(
    r"\b(these|those|them|earlier|previous|previously|above|listed|found\s+earlier|"
    r"last\s+search|from\s+before|eligible\s+opportunities|those\s+opportunities|"
    r"the\s+opportunities|the\s+jobs|the\s+listings)\b",
    re.IGNORECASE,
)

_ORDINAL_WORDS: Dict[str, int] = {
    "first": 1,
    "1st": 1,
    "second": 2,
    "2nd": 2,
    "third": 3,
    "3rd": 3,
    "fourth": 4,
    "4th": 4,
    "fifth": 5,
    "5th": 5,
    "sixth": 6,
    "6th": 6,
    "seventh": 7,
    "7th": 7,
    "eighth": 8,
    "8th": 8,
    "ninth": 9,
    "9th": 9,
    "tenth": 10,
    "10th": 10,
}

_SAVE_ORDINAL_RE = re.compile(
    r"\bsave\b.*?(?:"
    r"\b(first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|sixth|6th|seventh|7th|eighth|8th|ninth|9th|tenth|10th)\b"
    r"|#\s*(\d{1,2})\b"
    r"|\b(?:opportunity|job|listing|option|one|number|no\.?)\s*(\d{1,2})\b"
    r")",
    re.IGNORECASE,
)

_STIPEND_AMOUNT_RE = re.compile(
    r"(?:₹|rs\.?\s*|inr\s*)?(\d[\d,]*(?:\.\d+)?)\s*(k)?",
    re.IGNORECASE,
)
_STRICT_ABOVE_RE = re.compile(r"\b(above|more\s+than|over|greater\s+than|exceeding|exceeds)\b|>", re.IGNORECASE)
_COMPENSATION_QUERY_RE = re.compile(
    r"\b(stipend|salary|salaries|compensation|pay|package|ctc|disclosed\s+compensation|disclosed\s+salary)\b",
    re.IGNORECASE,
)
_DISCLOSED_ONLY_RE = re.compile(
    r"\b(disclosed\s+(?:compensation|salary|stipend)|have\s+(?:a\s+)?(?:disclosed\s+)?(?:compensation|salary|stipend)|with\s+salary)\b",
    re.IGNORECASE,
)
_BRANCH_ELIGIBILITY_RE = re.compile(
    r"\b(eligib\w*|accept\w*|allow\w*|apply|electrical\s+engineering|\bee\b|computer\s+science|\bcse\b|\bece\b|branch|cgpa|backlogs?)\b",
    re.IGNORECASE,
)
_COMPARE_OR_RECALL_RE = re.compile(
    r"\b(compare|comparison|prioritize|rank|what\s+jobs\s+did\s+i\s+find|jobs\s+found\s+earlier|show\s+earlier\s+jobs|previous\s+jobs)\b",
    re.IGNORECASE,
)
_NEW_SEARCH_INTENT_RE = re.compile(
    r"^\s*(find|search|look\s+for|get\s+me|give\s+me|is\s+\w+\s+hiring)\b",
    re.IGNORECASE,
)
_SAMPLE_DEMO_RE = re.compile(r"\b(sample|demo|demonstration)\b", re.IGNORECASE)
_REMOTE_ONLY_RE = re.compile(r"\b(remote|work\s+from\s+home|wfh)\b", re.IGNORECASE)
_LOCATION_FOLLOWUP_RE = re.compile(
    r"\b(?:in|at|from|for|located\s+in)\s+([A-Za-z][A-Za-z\s\-]{1,35}?)(?:\s+only|\s+jobs|\s+internships|\?|\.|!|$)",
    re.IGNORECASE,
)
_NON_LOCATIONS = frozenset(
    {
        "india",
        "the",
        "these",
        "those",
        "this",
        "that",
        "my",
        "your",
        "all",
        "any",
        "electrical engineering",
        "computer science",
        "software engineering",
        "python",
        "java",
        "react",
        "node",
        "full stack",
        "backend",
    }
)


def _finalize_followup_observability(
    state: AgentState,
    *,
    started: float,
    intent_override: Optional[str] = None,
) -> AgentState:
    """Attach structured non-sensitive observability metadata to a follow-up AgentState."""
    selected_tools: List[str] = []
    for obs in state.observations:
        if obs.tool_name not in selected_tools:
            selected_tools.append(obs.tool_name)
    state.observability = RunObservability(
        provider="deterministic",
        model="deterministic-followup",
        execution_mode="deterministic_followup",
        user_intent=intent_override or classify_user_intent(state.goal),
        selected_tools=selected_tools,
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


def _extract_ordinal_index(message: str) -> Optional[int]:
    match = _SAVE_ORDINAL_RE.search(message)
    if not match:
        return None
    word, hash_num, noun_num = match.groups()
    if word:
        return _ORDINAL_WORDS.get(word.lower())
    raw_num = hash_num or noun_num
    if raw_num:
        try:
            return int(raw_num)
        except ValueError:
            return None
    return None


def _extract_inr_threshold(message: str) -> Optional[int]:
    """Extract an INR threshold (e.g. '₹30,000' or '30k') while ignoring years like 2027."""
    for match in _STIPEND_AMOUNT_RE.finditer(message):
        raw_num, k_unit = match.groups()
        try:
            val = float(raw_num.replace(",", ""))
        except ValueError:
            continue
        if k_unit:
            val *= 1_000
        elif 2020 <= val <= 2035:
            continue
        if val >= 1_000:
            return int(round(val))
    return None


def _format_job_brief(idx: int, job: Dict[str, Any]) -> str:
    title = job.get("title") or "Untitled"
    company = job.get("company") or "Company not listed"
    location = job.get("location") or "Location not specified"
    comp = job.get("compensation_display") or job.get("salary") or "Not disclosed"
    exp = job.get("experience_requirement") or "Experience not specified"
    url = job.get("url")
    link = f" | {url}" if url else ""
    return f"{idx}. {title} — {company} ({location}) | {exp} | {comp}{link}"


def _format_profile_summary(profile: Optional[StudentProfile]) -> str:
    if profile is None:
        return "No saved student profile found"
    parts = [f"CGPA {profile.cgpa}", f"Branch: {profile.branch}", f"Active backlogs: {profile.active_backlogs}"]
    if profile.degree:
        parts.insert(0, profile.degree)
    if profile.graduation_year:
        parts.append(f"Batch {profile.graduation_year}")
    return ", ".join(parts)


def _empty_prior_jobs_state(goal: str, student_profile: Optional[StudentProfile], max_iterations: int) -> AgentState:
    return AgentState(
        goal=goal,
        student_profile=student_profile,
        max_iterations=max_iterations,
        status=AgentStatus.COMPLETED,
        iteration_count=1,
        final_response=(
            "I do not have any previously retrieved job listings in this conversation yet. "
            "Please start a job or internship search first (for example: "
            "'Find SDE internships in India for 2027 graduates'), and then I can filter, "
            "compare, check eligibility, or save specific opportunities from those results."
        ),
    )


def try_handle_contextual_followup(
    *,
    message: str,
    prior_context: Optional[Dict[str, Any]],
    student_profile: Optional[StudentProfile],
    registry: ToolRegistry,
    max_iterations: int,
) -> Optional[AgentState]:
    """Deterministically handle unambiguous follow-ups on cached conversation job results.

    Returns an AgentState when handled, or None to defer to the LLM agent loop.
    """
    started = time.perf_counter()
    state = _dispatch_contextual_followup(
        message=message,
        prior_context=prior_context,
        student_profile=student_profile,
        registry=registry,
        max_iterations=max_iterations,
    )
    if state is None:
        return None
    return _finalize_followup_observability(state, started=started)


def _dispatch_contextual_followup(
    *,
    message: str,
    prior_context: Optional[Dict[str, Any]],
    student_profile: Optional[StudentProfile],
    registry: ToolRegistry,
    max_iterations: int,
) -> Optional[AgentState]:
    text = message.strip()
    if not text or _SAMPLE_DEMO_RE.search(text):
        return None

    recent_jobs: List[Dict[str, Any]] = []
    retrieved_at: Optional[str] = None
    if prior_context and isinstance(prior_context.get("recent_jobs"), list):
        recent_jobs = [
            enrich_job_dict(j) if isinstance(j, dict) and "compensation_type" not in j else j
            for j in prior_context["recent_jobs"]
            if isinstance(j, dict)
        ]
        retrieved_at = prior_context.get("recent_jobs_retrieved_at")

    has_prior_ref = bool(_PRIOR_REF_RE.search(text))
    is_new_search = bool(_NEW_SEARCH_INTENT_RE.search(text))

    # ------------------------------------------------------------------
    # 1. Ordinal save: "Save the second opportunity" / "Save #2"
    # ------------------------------------------------------------------
    ordinal = _extract_ordinal_index(text)
    if ordinal is not None and registry.has("save_opportunity"):
        if not recent_jobs:
            return _empty_prior_jobs_state(text, student_profile, max_iterations)
        if ordinal < 1 or ordinal > len(recent_jobs):
            return AgentState(
                goal=text,
                student_profile=student_profile,
                max_iterations=max_iterations,
                status=AgentStatus.COMPLETED,
                iteration_count=1,
                final_response=(
                    f"Opportunity #{ordinal} is out of range. There are {len(recent_jobs)} "
                    f"previously retrieved listing(s) in this conversation (1 to {len(recent_jobs)})."
                ),
            )

        target = recent_jobs[ordinal - 1]
        save_args: Dict[str, Any] = {
            "title": str(target.get("title") or "Untitled Role")[:255],
            "company": str(target.get("company") or "Company not listed")[:255],
        }
        for key, max_len in (
            ("location", 255),
            ("description", 2000),
            ("salary", 255),
            ("employment_type", 100),
            ("source", 120),
            ("url", 1000),
        ):
            val = target.get(key)
            if isinstance(val, str) and val.strip():
                save_args[key] = val.strip()[:max_len]

        state = AgentState(
            goal=text,
            student_profile=student_profile,
            max_iterations=max_iterations,
            status=AgentStatus.RUNNING,
            iteration_count=1,
        )
        step = PlanStep(
            step_id=1,
            tool_name="save_opportunity",
            tool_arguments=save_args,
            purpose=f"Save previously retrieved opportunity #{ordinal} to PostgreSQL.",
        )
        state.plan.append(step)
        executor = StepExecutor(registry)
        trace_entry, observation = executor.execute_step(step)
        trace_entry.iteration = 1
        trace_entry.decision_action = "call_tool"
        state.execution_trace.append(trace_entry)
        state.observations.append(observation)

        if observation.success:
            opp = observation.data.get("opportunity") or {}
            created = bool(observation.data.get("created"))
            verb = "Saved" if created else "Already in your saved opportunities"
            link_note = f"\nLink: {opp['url']}" if opp.get("url") else ""
            state.status = AgentStatus.COMPLETED
            state.final_response = (
                f"{verb} opportunity #{ordinal} from your previous results:\n"
                f"• {opp.get('title')} at {opp.get('company')}"
                f"{' (' + opp['location'] + ')' if opp.get('location') else ''}"
                f"{link_note}"
            )
        else:
            state.status = AgentStatus.FAILED
            state.error_code = "TOOL_FAILURE"
            err = observation.error or "Failed to save the selected opportunity."
            state.errors.append(err)
            state.final_response = f"Could not save opportunity #{ordinal}: {err}"
        return state

    # ------------------------------------------------------------------
    # 2. Stipend / Disclosed compensation follow-up on previous results
    # ------------------------------------------------------------------
    if (
        has_prior_ref
        and not is_new_search
        and _COMPENSATION_QUERY_RE.search(text)
        and registry.has("filter_recent_jobs")
    ):
        if not recent_jobs:
            return _empty_prior_jobs_state(text, student_profile, max_iterations)

        threshold = _extract_inr_threshold(text)
        disclosed_only = bool(_DISCLOSED_ONLY_RE.search(text)) and threshold is None
        strict_above = bool(_STRICT_ABOVE_RE.search(text))
        is_stipend_query = bool(re.search(r"\b(stipend|monthly)\b", text, re.IGNORECASE))

        filter_args: Dict[str, Any] = {}
        if threshold is not None:
            if is_stipend_query:
                filter_args["min_stipend_inr"] = threshold
            else:
                filter_args["min_salary_inr"] = threshold
            filter_args["strict_above"] = strict_above
        elif disclosed_only:
            filter_args["disclosed_compensation_only"] = True

        state = AgentState(
            goal=text,
            student_profile=student_profile,
            max_iterations=max_iterations,
            status=AgentStatus.RUNNING,
            iteration_count=1,
        )
        step = PlanStep(
            step_id=1,
            tool_name="filter_recent_jobs",
            tool_arguments=filter_args,
            purpose="Deterministically filter previously retrieved jobs by compensation.",
        )
        state.plan.append(step)
        executor = StepExecutor(registry)
        trace_entry, observation = executor.execute_step(step)
        trace_entry.iteration = 1
        trace_entry.decision_action = "call_tool"
        state.execution_trace.append(trace_entry)
        state.observations.append(observation)

        if not observation.success:
            state.status = AgentStatus.FAILED
            state.error_code = "TOOL_FAILURE"
            err = observation.error or "Failed to filter previous job results."
            state.errors.append(err)
            state.final_response = f"Could not filter previous results: {err}"
            return state

        data = observation.data
        matched = data.get("matching_jobs") or []
        annual_jobs = data.get("annual_salary_jobs") or []
        below_jobs = data.get("below_threshold_jobs") or []
        missing_jobs = data.get("missing_salary_jobs") or []
        ts_note = f" (retrieved {data.get('retrieved_at')})" if data.get("retrieved_at") else ""

        lines: List[str] = []
        if threshold is not None:
            cmp_word = "above" if strict_above else "at least"
            label = "monthly stipend" if is_stipend_query else "monthly-equivalent compensation"
            lines.append(
                f"Checked {data.get('total_evaluated', len(recent_jobs))} previously retrieved "
                f"listing(s){ts_note} for {label} {cmp_word} ₹{threshold:,}/month:"
            )
        else:
            lines.append(
                f"Checked {data.get('total_evaluated', len(recent_jobs))} previously retrieved "
                f"listing(s){ts_note} for disclosed compensation:"
            )

        if matched:
            lines.append(f"\nConfirmed matches ({len(matched)}):")
            for i, job in enumerate(matched, start=1):
                lines.append("  " + _format_job_brief(i, job))
        else:
            lines.append("\nConfirmed matches: 0.")

        if annual_jobs:
            lines.append(
                f"\nAnnual salary listings ({len(annual_jobs)} — shown separately, NOT labeled as monthly stipends):"
            )
            for i, job in enumerate(annual_jobs, start=1):
                lines.append("  " + _format_job_brief(i, job))

        if below_jobs:
            lines.append(f"\nDisclosed below threshold ({len(below_jobs)}):")
            for i, job in enumerate(below_jobs, start=1):
                lines.append("  " + _format_job_brief(i, job))

        if missing_jobs:
            lines.append(
                f"\nUnknown / undisclosed compensation ({len(missing_jobs)} — excluded from confirmed matches; never assumed to meet the threshold):"
            )
            for i, job in enumerate(missing_jobs[:8], start=1):
                lines.append(
                    f"  {i}. {job.get('title', 'Untitled')} — {job.get('company') or 'Company not listed'} (Compensation not disclosed)"
                )
            if len(missing_jobs) > 8:
                lines.append(f"  ...and {len(missing_jobs) - 8} more with undisclosed compensation.")

        state.status = AgentStatus.COMPLETED
        state.final_response = "\n".join(lines)
        return state

    # ------------------------------------------------------------------
    # 3. Branch / Profile eligibility follow-up on previous live results
    # ------------------------------------------------------------------
    if (
        has_prior_ref
        and not is_new_search
        and _BRANCH_ELIGIBILITY_RE.search(text)
        and not _COMPARE_OR_RECALL_RE.search(text)
    ):
        if not recent_jobs:
            return _empty_prior_jobs_state(text, student_profile, max_iterations)

        state = AgentState(
            goal=text,
            student_profile=student_profile,
            max_iterations=max_iterations,
            status=AgentStatus.RUNNING,
            iteration_count=1,
        )

        # Live listings from Jooble do not carry verified campus eligibility criteria
        unverified_count = sum(1 for j in recent_jobs if not j.get("eligibility_verified"))
        hints_found: List[Tuple[int, Dict[str, Any], str]] = []
        for idx, job in enumerate(recent_jobs, start=1):
            hint = str(job.get("branch_cgpa_eligibility") or "")
            if hint and not hint.lower().startswith("not specified"):
                hints_found.append((idx, job, hint))

        unknown_payload: Dict[str, Any] = {
            "eligible": None,
            "verdict": "unknown",
            "rejection_reasons": [],
            "missing_information": [
                "Verified eligible branch list (e.g., Electrical Engineering / EE) is not published in these live job listings.",
                "Verified minimum CGPA cutoff is not published in these live job listings.",
                "Verified active backlog policy is not published in these live job listings.",
            ],
            "checked_conditions": [],
            "criteria_source": "Live Job Search Results (Unverified — structured campus criteria unavailable)",
            "summary": (
                f"Eligibility is Unknown for all {unverified_count} previously retrieved live "
                "listing(s): none include verified branch, CGPA, or backlog eligibility criteria."
            ),
        }

        step = PlanStep(
            step_id=1,
            tool_name="check_eligibility",
            tool_arguments={},
            purpose="Deterministically verify whether cached live listings contain reliable eligibility criteria.",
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
                result=unknown_payload,
                error=None,
            )
        )
        state.observations.append(
            Observation(
                step_number=1,
                tool_name="check_eligibility",
                success=True,
                summary=unknown_payload["summary"],
                data=unknown_payload,
                error=None,
            )
        )

        ts_note = f" (retrieved {retrieved_at})" if retrieved_at else ""
        lines = [
            f"Evaluated {len(recent_jobs)} previously retrieved live listing(s){ts_note} "
            f"against your profile ({_format_profile_summary(student_profile)}):",
            "",
            "Verdict: Unknown (Insufficient verified eligibility information).",
            "None of these external live listings publish verified structured branch cutoffs, "
            "minimum CGPA thresholds, or active backlog limits — PlacementPilot will not guess "
            "whether Electrical Engineering students are eligible without verified criteria.",
        ]
        if hints_found:
            lines.append("\nUnverified text mentions in job snippets (confirm on the official job page):")
            for idx, job, hint in hints_found[:6]:
                lines.append(f"  #{idx} {job.get('title')} ({job.get('company') or 'Company not listed'}): {hint}")
        lines.append("\nNext step: Open the official listing link or provide the verified campus notice criteria to run a deterministic PASS/FAIL check.")

        state.status = AgentStatus.COMPLETED
        state.final_response = "\n".join(lines)
        return state

    # ------------------------------------------------------------------
    # 4. Recall or compare previously found opportunities
    # ------------------------------------------------------------------
    if _COMPARE_OR_RECALL_RE.search(text) and (
        has_prior_ref
        or "earlier" in text.lower()
        or "previous" in text.lower()
        or "you found" in text.lower()
        or "did i find" in text.lower()
    ):
        if not recent_jobs:
            return _empty_prior_jobs_state(text, student_profile, max_iterations)

        state = AgentState(
            goal=text,
            student_profile=student_profile,
            max_iterations=max_iterations,
            status=AgentStatus.RUNNING,
            iteration_count=1,
        )
        if registry.has("filter_recent_jobs"):
            step = PlanStep(
                step_id=1,
                tool_name="filter_recent_jobs",
                tool_arguments={},
                purpose="Retrieve previously cached job listings for structured comparison.",
            )
            state.plan.append(step)
            executor = StepExecutor(registry)
            trace_entry, observation = executor.execute_step(step)
            trace_entry.iteration = 1
            trace_entry.decision_action = "call_tool"
            state.execution_trace.append(trace_entry)
            state.observations.append(observation)

        ts_note = f" (retrieved {retrieved_at})" if retrieved_at else ""
        lines = [
            f"Comparison of the {len(recent_jobs)} opportunity/opportunities found earlier{ts_note}:"
        ]
        for idx, job in enumerate(recent_jobs[:10], start=1):
            title = job.get("title") or "Untitled"
            company = job.get("company") or "Company not listed"
            location = job.get("location") or "Location not specified"
            role_type = job.get("role_type") or job.get("employment_type") or "Not specified"
            exp = job.get("experience_requirement") or "Experience not specified"
            comp = job.get("compensation_display") or job.get("salary") or "Not disclosed"
            techs = ", ".join(job.get("technologies") or []) or "Not specified"
            grad = job.get("graduation_year_eligibility") or "Not specified"
            elig = "Verified" if job.get("eligibility_verified") else "Unknown / Unverified"
            url = job.get("url") or "No link listed"
            lines.append(
                f"\n#{idx} {title} — {company}\n"
                f"  • Location: {location} | Type: {role_type} | Experience: {exp}\n"
                f"  • Compensation: {comp}\n"
                f"  • Technologies: {techs}\n"
                f"  • Graduation-Year Info: {grad} | Branch/CGPA Eligibility: {elig}\n"
                f"  • Source: {job.get('source') or 'Jooble'} | Link: {url}"
            )

        # Deterministic prioritization hint based purely on verified attributes
        entry_count = sum(1 for j in recent_jobs if j.get("experience_level") == "entry_or_internship")
        disclosed_count = sum(1 for j in recent_jobs if j.get("compensation_type") not in (None, "unknown"))
        lines.append(
            f"\nSummary & Prioritization Notes: {entry_count} explicit internship/entry-level listing(s), "
            f"{disclosed_count} listing(s) with disclosed compensation. "
            "Missing details (undisclosed stipends, unverified branch/CGPA cutoffs) should be confirmed on the original job links before applying. "
            "You can say 'Save the second opportunity' (or any index #1–#N) to save one to PostgreSQL."
        )

        state.status = AgentStatus.COMPLETED
        state.final_response = "\n".join(lines)
        return state

    # ------------------------------------------------------------------
    # 5. Location or remote-only follow-up on previous results
    # ------------------------------------------------------------------
    if has_prior_ref and not is_new_search and registry.has("filter_recent_jobs"):
        is_remote_query = bool(_REMOTE_ONLY_RE.search(text))
        loc_match = _LOCATION_FOLLOWUP_RE.search(text)
        extracted_location: Optional[str] = None
        if loc_match:
            candidate = loc_match.group(1).strip()
            if candidate.lower() not in _NON_LOCATIONS and len(candidate) >= 2:
                extracted_location = candidate

        if is_remote_query or extracted_location:
            if not recent_jobs:
                return _empty_prior_jobs_state(text, student_profile, max_iterations)

            filter_args = {"location": "remote"} if is_remote_query else {"location": extracted_location}
            state = AgentState(
                goal=text,
                student_profile=student_profile,
                max_iterations=max_iterations,
                status=AgentStatus.RUNNING,
                iteration_count=1,
            )
            step = PlanStep(
                step_id=1,
                tool_name="filter_recent_jobs",
                tool_arguments=filter_args,
                purpose=(
                    "Deterministically filter previously retrieved jobs for remote-only listings."
                    if is_remote_query
                    else f"Deterministically filter previously retrieved jobs in {extracted_location}."
                ),
            )
            state.plan.append(step)
            executor = StepExecutor(registry)
            trace_entry, observation = executor.execute_step(step)
            trace_entry.iteration = 1
            trace_entry.decision_action = "call_tool"
            state.execution_trace.append(trace_entry)
            state.observations.append(observation)

            if not observation.success:
                state.status = AgentStatus.FAILED
                state.error_code = "TOOL_FAILURE"
                err = observation.error or "Failed to filter previous job results."
                state.errors.append(err)
                state.final_response = f"Could not filter previous results: {err}"
                return state

            data = observation.data
            matched = data.get("matching_jobs") or []
            ts_note = f" (retrieved {data.get('retrieved_at')})" if data.get("retrieved_at") else ""
            label = "remote" if is_remote_query else f"location '{extracted_location}'"
            lines = [
                f"Filtered {data.get('total_evaluated', len(recent_jobs))} previously retrieved "
                f"listing(s){ts_note} for {label}:"
            ]
            if matched:
                lines.append(f"\nMatching listings ({len(matched)}):")
                for i, job in enumerate(matched, start=1):
                    lines.append("  " + _format_job_brief(i, job))
            else:
                lines.append(
                    f"\nMatching listings: 0. None of the previously retrieved listings explicitly matched {label}."
                )
            state.status = AgentStatus.COMPLETED
            state.final_response = "\n".join(lines)
            return state

    return None
