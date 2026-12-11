"""Deterministic notice-grounded Q&A engine for /api/chat.

Answers structured placement-notice questions strictly from stored PostgreSQL
notice records, eligibility evaluations, action tasks, and source citations —
continuing to work with 0 Groq API calls even when Groq is unavailable.
"""

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.database.notice_models import (
    ActionTaskRecord,
    NoticeEligibilityEvaluationRecord,
    PlacementNoticeRecord,
)
from app.database.placement_models import StudentProfileRecord
from app.services.notice_eligibility import (
    evaluate_notice_against_profile,
    get_visible_notices_query,
)
from app.tools.eligibility_engine import extract_branch_from_query


def _f(notice: PlacementNoticeRecord, section: str, key: str) -> Dict[str, Any]:
    val = ((notice.structured_data or {}).get(section) or {}).get(key)
    return val if isinstance(val, dict) else {"value": None, "status": "Missing"}


def _cite(notice: PlacementNoticeRecord, field_dict: Dict[str, Any]) -> str:
    doc_name = (
        notice.document.original_filename
        if notice.document and notice.document.original_filename
        else notice.title
    )
    page = field_dict.get("page")
    status = field_dict.get("status", "Unverified")
    src = field_dict.get("source_text")
    parts = [f"Source: {doc_name}"]
    if page:
        parts.append(f"Page {page}")
    parts.append(f"Status: {status}")
    citation = " | ".join(parts)
    if src:
        citation += f'\n  Passage: "{src[:180]}"'
    return citation


_GENERIC_COMPANY_STOPWORDS = frozenset(
    {
        "campus",
        "college",
        "company",
        "drive",
        "global",
        "group",
        "india",
        "intern",
        "internship",
        "labs",
        "limited",
        "notice",
        "placement",
        "private",
        "services",
        "software",
        "solutions",
        "systems",
        "tech",
        "technologies",
        "the",
    }
)


def _match_companies_in_query(
    text: str,
    notices: List[PlacementNoticeRecord],
) -> List[PlacementNoticeRecord]:
    lower = text.lower()
    matched: List[PlacementNoticeRecord] = []
    for n in notices:
        cname = (n.company_name or "").strip()
        if not cname:
            continue
        cname_lower = cname.lower()
        if cname_lower in lower:
            matched.append(n)
            continue
        # Match distinct leading company token (e.g. "Emergent" for "Emergent Labs")
        tokens = re.findall(r"[a-z0-9]+", cname_lower)
        if tokens:
            primary = tokens[0]
            if (
                len(primary) >= 4
                and primary not in _GENERIC_COMPANY_STOPWORDS
                and re.search(rf"\b{re.escape(primary)}\b", lower)
            ):
                matched.append(n)
    # Prefer human-approved notices first, then most recently updated
    matched.sort(key=lambda n: (0 if n.status == "approved" else 1))
    return matched


def _distinct_company_notices(notices: List[PlacementNoticeRecord]) -> List[PlacementNoticeRecord]:
    seen = set()
    out: List[PlacementNoticeRecord] = []
    for n in notices:
        key = (n.company_name or n.title or "").strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(n)
    return out


def _pick_field_from_company_notices(
    candidates: List[PlacementNoticeRecord],
    section: str,
    key: str,
) -> Tuple[PlacementNoticeRecord, Dict[str, Any]]:
    # Surface any conflicting notice first so conflicts are never silently hidden
    for n in candidates:
        f = _f(n, section, key)
        if f.get("status") == "Conflicting":
            return n, f
    # Otherwise prefer the first notice (approved-first) that has a populated value
    for n in candidates:
        f = _f(n, section, key)
        val = f.get("value")
        if val is not None and val != [] and val != "":
            return n, f
    return candidates[0], _f(candidates[0], section, key)


def _load_notices(
    db: Session,
    *,
    scope_key: str = "default",
    user_id: Optional[int] = None,
    institution_id: Optional[int] = None,
    is_officer: bool = False,
) -> List[PlacementNoticeRecord]:
    if user_id is not None and institution_id is not None:
        return (
            get_visible_notices_query(
                db,
                user_id=user_id,
                institution_id=institution_id,
                is_officer=is_officer,
            )
            .order_by(PlacementNoticeRecord.updated_at.desc())
            .all()
        )
    return (
        db.query(PlacementNoticeRecord)
        .filter(
            PlacementNoticeRecord.scope_key == scope_key,
            PlacementNoticeRecord.status != "archived",
        )
        .order_by(PlacementNoticeRecord.updated_at.desc())
        .all()
    )


def _load_profile(
    db: Session,
    *,
    profile_key: str = "default",
    user_id: Optional[int] = None,
) -> Optional[StudentProfileRecord]:
    if user_id is not None:
        return (
            db.query(StudentProfileRecord)
            .filter(StudentProfileRecord.user_id == user_id)
            .first()
        )
    return (
        db.query(StudentProfileRecord)
        .filter(StudentProfileRecord.profile_key == profile_key)
        .first()
    )


def try_answer_notice_question(
    db: Session,
    *,
    message: str,
    scope_key: str = "default",
    user_id: Optional[int] = None,
    institution_id: Optional[int] = None,
    is_officer: bool = False,
) -> Optional[Dict[str, Any]]:
    """Deterministically answer notice-grounded placement questions strictly within the user's tenant scope."""
    text = (message or "").strip()
    lower = text.lower()
    if not text:
        return None

    notices = _load_notices(
        db,
        scope_key=scope_key,
        user_id=user_id,
        institution_id=institution_id,
        is_officer=is_officer,
    )
    if not notices:
        return None

    profile = _load_profile(db, profile_key=scope_key, user_id=user_id)
    matched_notices = _match_companies_in_query(text, notices)

    # ------------------------------------------------------------------
    # 1. Compare eligibility of two companies from uploaded notices
    # ------------------------------------------------------------------
    distinct_matched = _distinct_company_notices(matched_notices)
    if "compare" in lower and "eligib" in lower and len(distinct_matched) >= 2:
        n1, n2 = distinct_matched[0], distinct_matched[1]
        lines = [
            f"Eligibility comparison between {n1.company_name} and {n2.company_name} (grounded in uploaded notices):"
        ]
        for n in (n1, n2):
            br = _f(n, "eligibility", "eligible_branches")
            cgpa = _f(n, "eligibility", "cgpa_cutoff")
            gy = _f(n, "eligibility", "graduation_year")
            bk = _f(n, "eligibility", "max_active_backlogs")
            deg = _f(n, "eligibility", "degree_requirements")
            dl = _f(n, "recruitment", "application_deadline")
            lines.append(
                f"\n• {n.company_name} — {n.role_title or 'Role not specified'} (Notice: {n.title}, v{n.current_version}, {n.status})\n"
                f"  - Degrees: {deg.get('value') or 'Not available in notice'} ({deg.get('status')})\n"
                f"  - Branches: {br.get('value') or 'Not available in notice'} ({br.get('status')})\n"
                f"  - Min CGPA: {cgpa.get('value') if cgpa.get('value') is not None else 'Not available in notice'} ({cgpa.get('status')})\n"
                f"  - Graduation Year: {gy.get('value') or 'Not available in notice'} ({gy.get('status')})\n"
                f"  - Max Backlogs: {bk.get('value') if bk.get('value') is not None else 'Not available in notice'} ({bk.get('status')})\n"
                f"  - Deadline: {dl.get('value') or 'Not available in notice'} ({dl.get('status')})"
            )
        return {"intent": "notice_compare_eligibility", "reply": "\n".join(lines), "notices_used": [n1.notice_id, n2.notice_id]}

    # ------------------------------------------------------------------
    # 2. "Which companies have not disclosed their CGPA criteria?"
    # ------------------------------------------------------------------
    if re.search(r"\b(not\s+disclosed|missing|without|haven't\s+disclosed|no)\b.*\bcgpa\b", lower):
        undisclosed = [
            n for n in notices if _f(n, "eligibility", "cgpa_cutoff").get("value") is None
        ]
        if not undisclosed:
            return {
                "intent": "notice_missing_cgpa",
                "reply": "All uploaded notices currently have a CGPA cutoff recorded.",
                "notices_used": [n.notice_id for n in notices],
            }
        lines = [f"{len(undisclosed)} uploaded notice(s) do not disclose a CGPA cutoff:"]
        for n in undisclosed:
            lines.append(
                f"• {n.company_name or n.title} — {n.role_title or 'Role not specified'} "
                f"(Notice: {n.title}, Status: {n.status})"
            )
        return {"intent": "notice_missing_cgpa", "reply": "\n".join(lines), "notices_used": [n.notice_id for n in undisclosed]}

    # ------------------------------------------------------------------
    # 3. "Which companies am I eligible for?"
    # ------------------------------------------------------------------
    if re.search(r"\bwhich\s+(?:companies|drives|notices|roles)\s+am\s+i\s+eligible\s+for\b", lower):
        grouped: Dict[str, List[Tuple[PlacementNoticeRecord, Dict[str, Any]]]] = {
            "eligible": [],
            "conditionally_eligible": [],
            "needs_clarification": [],
            "not_eligible": [],
            "unknown": [],
        }
        for n in notices:
            ev = evaluate_notice_against_profile(n, profile)
            grouped.setdefault(ev["verdict"], []).append((n, ev))

        lines = [f"Evaluated {len(notices)} uploaded placement notice(s) against your saved profile:"]
        for label, key in (
            ("Eligible (Confirmed)", "eligible"),
            ("Conditionally Eligible", "conditionally_eligible"),
            ("Needs Clarification (missing/conflicting notice criteria)", "needs_clarification"),
            ("Not Eligible", "not_eligible"),
            ("Unknown", "unknown"),
        ):
            items = grouped.get(key) or []
            if items:
                lines.append(f"\n{label} ({len(items)}):")
                for n, ev in items:
                    lines.append(
                        f"  • {n.company_name or n.title} — {n.role_title or 'Role'} "
                        f"(v{n.current_version}): {ev['explanation']}"
                    )
        return {"intent": "notice_eligible_companies", "reply": "\n".join(lines), "notices_used": [n.notice_id for n in notices]}

    # ------------------------------------------------------------------
    # 4. Upcoming deadlines / tomorrow's drive / immediate action
    # ------------------------------------------------------------------
    if re.search(
        r"\b(upcoming\s+deadlines?|deadline\s+for\s+tomorrow|tomorrow(?:'s)?\s+drive|immediate\s+action)\b",
        lower,
    ):
        today = datetime.now(timezone.utc).date()
        tomorrow_iso = (today + timedelta(days=1)).isoformat()
        with_dl = [n for n in notices if n.deadline_iso]
        with_dl.sort(key=lambda n: n.deadline_iso or "9999-99-99")

        if "tomorrow" in lower:
            tom = [n for n in with_dl if n.deadline_iso == tomorrow_iso]
            if not tom:
                lines = [f"No uploaded notice has a confirmed deadline for tomorrow ({tomorrow_iso})."]
                if with_dl:
                    lines.append("Nearest upcoming confirmed deadlines:")
                    for n in with_dl[:5]:
                        dl_f = _f(n, "recruitment", "application_deadline")
                        lines.append(f"  • {n.company_name or n.title}: {n.deadline_iso} ({_cite(n, dl_f)})")
                return {"intent": "notice_deadlines", "reply": "\n".join(lines), "notices_used": [n.notice_id for n in with_dl[:5]]}
            lines = [f"Drive(s) with deadline tomorrow ({tomorrow_iso}):"]
            for n in tom:
                dl_f = _f(n, "recruitment", "application_deadline")
                lines.append(f"• {n.company_name or n.title} — {n.role_title or 'Role'}: {dl_f.get('value')}\n  {_cite(n, dl_f)}")
            return {"intent": "notice_deadlines", "reply": "\n".join(lines), "notices_used": [n.notice_id for n in tom]}

        tasks_q = db.query(ActionTaskRecord).filter(ActionTaskRecord.status != "Completed")
        if user_id is not None:
            tasks_q = tasks_q.filter(ActionTaskRecord.user_id == user_id)
        else:
            tasks_q = tasks_q.filter(ActionTaskRecord.scope_key == scope_key)
        pending_tasks = (
            tasks_q.order_by(ActionTaskRecord.due_date.asc().nulls_last())
            .limit(8)
            .all()
        )
        lines = ["Upcoming notice deadlines & priority actions (grounded in uploaded notices):"]
        if with_dl:
            for n in with_dl[:8]:
                dl_f = _f(n, "recruitment", "application_deadline")
                lines.append(
                    f"• {n.company_name or n.title} — {n.role_title or 'Role'}: Deadline {n.deadline_iso} "
                    f"[{dl_f.get('status')}] (Notice: {n.title}, Page {dl_f.get('page') or 1})"
                )
        else:
            lines.append("• No uploaded notices currently have a confirmed deadline date.")
        if pending_tasks:
            lines.append("\nImmediate pending action tasks:")
            for t in pending_tasks[:5]:
                lines.append(
                    f"  - [{t.priority.upper()}] {t.title}"
                    + (f" (Due: {t.due_date})" if t.due_date else " (No due date)")
                )
        return {"intent": "notice_deadlines", "reply": "\n".join(lines), "notices_used": [n.notice_id for n in with_dl[:8]]}

    # ------------------------------------------------------------------
    # 5. Single-notice specific questions (by matched company OR latest notice if phrasing says "this company" / "the notice")
    # ------------------------------------------------------------------
    refers_to_notice = bool(
        matched_notices
        or re.search(r"\b(this\s+company|uploaded\s+notice|the\s+notice|this\s+drive|what\s+are\s+the\s+interview\s+rounds|which\s+documents?\s+are\s+required|what\s+is\s+the\s+minimum\s+cgpa)\b", lower)
    )
    if not refers_to_notice:
        return None

    target = matched_notices[0] if matched_notices else notices[0]
    related_same_company = [
        n for n in notices if target.company_name and (n.company_name or "").lower() == target.company_name.lower()
    ]
    related_same_company.sort(key=lambda n: (0 if n.status == "approved" else 1))
    if not related_same_company:
        related_same_company = [target]

    # 5a. "Am I eligible for <Company>, why, and what should I do next?" or branch question
    queried_branch = extract_branch_from_query(text)
    if re.search(r"\b(am\s+i\s+eligible|eligible\s+for|accept\w*|what\s+should\s+i\s+do\s+next)\b", lower):
        ev = evaluate_notice_against_profile(
            target,
            profile,
            override_branch=queried_branch if ("accept" in lower and queried_branch) else None,
        )
        lines = [
            f"Company: {target.company_name or target.title} — {target.role_title or 'Role not specified'}",
            f"Notice: {target.title} (v{target.current_version}, status: {target.status})",
            f"Eligibility: {ev['verdict'].replace('_', ' ').title()}",
            "",
            "Criterion-by-criterion evidence:",
        ]
        for row in ev["checked_criteria"]:
            pg = f" (Page {row['source_page']})" if row.get("source_page") else ""
            lines.append(
                f"• {row['criterion']}: Notice={row['requirement']} | Profile={row['student_value']} → {row['result']}{pg}"
            )
        lines.append(f"\nExplanation: {ev['explanation']}")

        all_conflicts = [c for n in related_same_company for c in (n.conflicts or [])]
        if all_conflicts:
            lines.append("\nConflicting information flagged across sources:")
            for c in all_conflicts:
                lines.append(f"• {c.get('label')}: {c.get('reason')}")
                for src in c.get("sources") or []:
                    lines.append(
                        f"  - Value '{src.get('value')}' (Notice: {src.get('notice_title') or target.title}, Page {src.get('page') or '?'})"
                    )

        # Include next steps from action tasks if asked "what should I do next"
        if "next" in lower or "should i do" in lower:
            task_q = db.query(ActionTaskRecord).filter(
                ActionTaskRecord.notice_pk == target.id,
                ActionTaskRecord.status != "Completed",
            )
            if user_id is not None:
                task_q = task_q.filter(ActionTaskRecord.user_id == user_id)
            tasks = (
                task_q.order_by(ActionTaskRecord.due_date.asc().nulls_last())
                .limit(5)
                .all()
            )
            if tasks:
                lines.append("\nRecommended next steps:")
                for t in tasks:
                    lines.append(f"  - {t.title}" + (f" (Due: {t.due_date})" if t.due_date else ""))
            else:
                dl_f = _f(target, "recruitment", "application_deadline")
                lines.append(
                    "\nRecommended next steps: Review and approve the notice in Notice Intelligence Hub to generate your tailored checklist"
                    + (f" before deadline {dl_f.get('value')}." if dl_f.get("value") else ".")
                )

        return {"intent": "notice_eligibility_qa", "reply": "\n".join(lines), "notices_used": [target.notice_id]}

    # 5b. Minimum CGPA
    if "cgpa" in lower:
        cgpa_notice, cgpa_f = _pick_field_from_company_notices(related_same_company, "eligibility", "cgpa_cutoff")
        if cgpa_f.get("status") == "Conflicting":
            lines = [f"Conflicting CGPA criteria found for {cgpa_notice.company_name or cgpa_notice.title}:"]
            for c in cgpa_notice.conflicts or []:
                if "cgpa" in str(c.get("field") or "").lower():
                    for src in c.get("sources") or []:
                        lines.append(
                            f"• CGPA {src.get('value')} — {src.get('notice_title') or cgpa_notice.title}, Page {src.get('page') or '?'}: \"{src.get('source_text')}\""
                        )
            return {"intent": "notice_cgpa_qa", "reply": "\n".join(lines), "notices_used": [n.notice_id for n in related_same_company]}
        if cgpa_f.get("value") is None:
            return {
                "intent": "notice_cgpa_qa",
                "reply": f"Minimum CGPA for {cgpa_notice.company_name or cgpa_notice.title} is not available in the uploaded notice ({cgpa_notice.title}).",
                "notices_used": [cgpa_notice.notice_id],
            }
        return {
            "intent": "notice_cgpa_qa",
            "reply": (
                f"Minimum CGPA for {cgpa_notice.company_name or cgpa_notice.title} ({cgpa_notice.role_title or 'Role'}): "
                f"{cgpa_f['value']}\n{_cite(cgpa_notice, cgpa_f)}"
            ),
            "notices_used": [cgpa_notice.notice_id],
        }

    # 5c. Required documents
    if "document" in lower:
        docs_notice, docs_f = _pick_field_from_company_notices(related_same_company, "recruitment", "required_documents")
        docs = docs_f.get("value")
        if not docs:
            return {
                "intent": "notice_documents_qa",
                "reply": f"Required documents for {docs_notice.company_name or docs_notice.title} are not available in the uploaded notice ({docs_notice.title}).",
                "notices_used": [docs_notice.notice_id],
            }
        return {
            "intent": "notice_documents_qa",
            "reply": (
                f"Required documents for {docs_notice.company_name or docs_notice.title}: {', '.join(docs)}\n"
                f"{_cite(docs_notice, docs_f)}"
            ),
            "notices_used": [docs_notice.notice_id],
        }

    # 5d. Interview / selection rounds
    if "round" in lower or "interview" in lower or "selection process" in lower:
        rounds_notice, rounds_f = _pick_field_from_company_notices(related_same_company, "recruitment", "selection_rounds")
        rounds = rounds_f.get("value")
        if not rounds:
            return {
                "intent": "notice_rounds_qa",
                "reply": f"Selection/interview rounds for {rounds_notice.company_name or rounds_notice.title} are not available in the uploaded notice ({rounds_notice.title}).",
                "notices_used": [rounds_notice.notice_id],
            }
        return {
            "intent": "notice_rounds_qa",
            "reply": (
                f"Selection rounds for {rounds_notice.company_name or rounds_notice.title} ({len(rounds)} round(s)):\n"
                + "\n".join(f"{i}. {r}" for i, r in enumerate(rounds, start=1))
                + f"\n{_cite(rounds_notice, rounds_f)}"
            ),
            "notices_used": [rounds_notice.notice_id],
        }

    # 5e. Deadline for specific company
    if "deadline" in lower or "last date" in lower:
        dl_notice, dl_f = _pick_field_from_company_notices(related_same_company, "recruitment", "application_deadline")
        if dl_f.get("status") == "Conflicting":
            lines = [f"Conflicting deadlines found for {dl_notice.company_name or dl_notice.title}:"]
            for c in dl_notice.conflicts or []:
                if "deadline" in str(c.get("field") or "").lower():
                    for src in c.get("sources") or []:
                        lines.append(
                            f"• {src.get('value')} — {src.get('notice_title') or dl_notice.title}, Page {src.get('page') or '?'}"
                        )
            return {"intent": "notice_deadline_qa", "reply": "\n".join(lines), "notices_used": [n.notice_id for n in related_same_company]}
        if not dl_f.get("value"):
            return {
                "intent": "notice_deadline_qa",
                "reply": f"Application deadline for {dl_notice.company_name or dl_notice.title} is not available in the uploaded notice ({dl_notice.title}).",
                "notices_used": [dl_notice.notice_id],
            }
        return {
            "intent": "notice_deadline_qa",
            "reply": (
                f"Application deadline for {dl_notice.company_name or dl_notice.title}: {dl_f['value']}\n"
                f"{_cite(dl_notice, dl_f)}"
            ),
            "notices_used": [dl_notice.notice_id],
        }

    # 5f. General eligibility criteria / requirements for a matched company or referenced notice
    if re.search(r"\b(criteria|criterion|requirements?|qualifications?|cutoffs?|eligibility)\b", lower):
        deg_n, deg_f = _pick_field_from_company_notices(related_same_company, "eligibility", "degree_requirements")
        br_n, br_f = _pick_field_from_company_notices(related_same_company, "eligibility", "eligible_branches")
        all_eng_n, all_eng_f = _pick_field_from_company_notices(related_same_company, "eligibility", "all_engineering_branches")
        circ_n, circ_f = _pick_field_from_company_notices(related_same_company, "eligibility", "circuital_only")
        cgpa_n, cgpa_f = _pick_field_from_company_notices(related_same_company, "eligibility", "cgpa_cutoff")
        cgpa_scale_n, cgpa_scale_f = _pick_field_from_company_notices(related_same_company, "eligibility", "cgpa_scale")
        pct_n, pct_f = _pick_field_from_company_notices(related_same_company, "eligibility", "min_percentage_cutoff")
        gy_n, gy_f = _pick_field_from_company_notices(related_same_company, "eligibility", "graduation_year")
        bk_n, bk_f = _pick_field_from_company_notices(related_same_company, "eligibility", "max_active_backlogs")
        hbk_n, hbk_f = _pick_field_from_company_notices(related_same_company, "eligibility", "max_historical_backlogs")
        c10_n, c10_f = _pick_field_from_company_notices(related_same_company, "eligibility", "min_class_10_percentage")
        c12_n, c12_f = _pick_field_from_company_notices(related_same_company, "eligibility", "min_class_12_percentage")
        gap_n, gap_f = _pick_field_from_company_notices(related_same_company, "eligibility", "max_education_gap_years")
        other_n, other_f = _pick_field_from_company_notices(related_same_company, "eligibility", "other_conditions")
        dl_n, dl_f = _pick_field_from_company_notices(related_same_company, "recruitment", "application_deadline")

        def _fmt_list_or_val(val: Any) -> str:
            if isinstance(val, list):
                return ", ".join(str(x) for x in val) if val else "Not disclosed in notice"
            if val is None or val == "":
                return "Not disclosed in notice"
            return str(val)

        if br_f.get("value"):
            branches_str = _fmt_list_or_val(br_f.get("value"))
            branches_meta = br_f
        elif all_eng_f.get("value"):
            branches_str = "All engineering branches"
            branches_meta = all_eng_f
        elif circ_f.get("value"):
            branches_str = "Circuital branches only"
            branches_meta = circ_f
        else:
            branches_str = "Not disclosed in notice"
            branches_meta = br_f

        cgpa_str = "Not disclosed in notice"
        if cgpa_f.get("value") is not None:
            scale_val = cgpa_scale_f.get("value")
            cgpa_str = f"{cgpa_f['value']}" + (f" / {scale_val}" if scale_val else "")
        elif pct_f.get("value") is not None:
            cgpa_str = f"{pct_f['value']}%"

        lines = [
            f"Eligibility criteria for {target.company_name or target.title} — {target.role_title or 'Role not specified'} "
            f"(Notice: {target.title}, v{target.current_version}, status: {target.status}):",
            f"• Degree: {_fmt_list_or_val(deg_f.get('value'))} [{deg_f.get('status', 'Missing')}]",
            f"• Branches: {branches_str} [{branches_meta.get('status', 'Missing')}]",
            f"• Minimum CGPA / Percentage: {cgpa_str} [{cgpa_f.get('status', 'Missing') if cgpa_f.get('value') is not None else pct_f.get('status', 'Missing')}]",
            f"• Graduation Year: {_fmt_list_or_val(gy_f.get('value'))} [{gy_f.get('status', 'Missing')}]",
            f"• Max Active Backlogs: {_fmt_list_or_val(bk_f.get('value'))} [{bk_f.get('status', 'Missing')}]",
        ]
        if hbk_f.get("value") is not None:
            lines.append(f"• Max Historical Backlogs: {hbk_f['value']} [{hbk_f.get('status', 'Unverified')}]")
        if c10_f.get("value") is not None:
            lines.append(f"• Class 10 Minimum: {c10_f['value']}% [{c10_f.get('status', 'Unverified')}]")
        if c12_f.get("value") is not None:
            lines.append(f"• Class 12 Minimum: {c12_f['value']}% [{c12_f.get('status', 'Unverified')}]")
        if gap_f.get("value") is not None:
            lines.append(f"• Max Education Gap: {gap_f['value']} year(s) [{gap_f.get('status', 'Unverified')}]")
        if other_f.get("value"):
            lines.append(f"• Additional Conditions: {_fmt_list_or_val(other_f.get('value'))} [{other_f.get('status', 'Unverified')}]")
        if dl_f.get("value"):
            lines.append(f"• Application Deadline: {dl_f['value']} [{dl_f.get('status', 'Unverified')}]")

        # Include primary source citation from the first populated criterion
        cited_pair = next(
            (
                (n_ref, f_ref)
                for n_ref, f_ref in (
                    (cgpa_n, cgpa_f),
                    (br_n, br_f),
                    (deg_n, deg_f),
                    (gy_n, gy_f),
                    (bk_n, bk_f),
                    (dl_n, dl_f),
                )
                if f_ref.get("value") not in (None, "", [])
            ),
            (target, cgpa_f),
        )
        lines.append(_cite(cited_pair[0], cited_pair[1]))

        all_conflicts = [c for n in related_same_company for c in (n.conflicts or [])]
        if all_conflicts:
            lines.append("\nConflicting criteria flagged across notices:")
            for c in all_conflicts:
                lines.append(f"• {c.get('label')}: {c.get('reason')}")

        return {
            "intent": "notice_criteria_qa",
            "reply": "\n".join(lines),
            "notices_used": [n.notice_id for n in related_same_company],
        }

    return None
