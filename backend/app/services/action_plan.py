"""Personalized placement action-plan generator grounded strictly in notice evidence.

Never fabricates deadlines: due dates are scheduled relative to a notice's
confirmed ISO deadline ONLY when one exists.
"""

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from uuid import uuid4

from sqlalchemy.orm import Session

from app.database.notice_models import (
    ActionTaskRecord,
    NoticeEligibilityEvaluationRecord,
    PlacementNoticeRecord,
)


def _relative_date(deadline_iso: Optional[str], days_before: int) -> Optional[str]:
    if not deadline_iso:
        return None
    try:
        dt = datetime.strptime(deadline_iso[:10], "%Y-%m-%d")
        return (dt - timedelta(days=days_before)).strftime("%Y-%m-%d")
    except ValueError:
        return None


def _fval(structured: Dict[str, Any], section: str, key: str) -> Any:
    item = (structured.get(section) or {}).get(key)
    return item.get("value") if isinstance(item, dict) else item


def generate_action_plan_for_notice(
    db: Session,
    *,
    notice: PlacementNoticeRecord,
    evaluation: Optional[NoticeEligibilityEvaluationRecord] = None,
    scope_key: str = "default",
    user_id: Optional[int] = None,
    institution_id: Optional[int] = None,
) -> List[ActionTaskRecord]:
    """Generate personalized, non-duplicate action tasks from an uploaded/approved notice."""
    structured = notice.structured_data or {}
    company = notice.company_name or notice.title
    role = notice.role_title or "Placement Role"
    deadline_iso = notice.deadline_iso

    # Only use confirmed/non-conflicting deadline for task scheduling — NEVER invent deadlines!
    dl_field = (structured.get("recruitment") or {}).get("application_deadline") or {}
    safe_deadline = (
        deadline_iso
        if deadline_iso and dl_field.get("status") not in ("Conflicting", "Missing")
        else None
    )

    rounds = _fval(structured, "recruitment", "selection_rounds") or []
    docs = _fval(structured, "recruitment", "required_documents") or []
    reg_link = _fval(structured, "recruitment", "registration_link")

    planned_specs: List[Dict[str, Any]] = []

    # 1. Clarification task if verdict needs clarification or conflicts exist
    if evaluation is not None and evaluation.verdict == "needs_clarification":
        planned_specs.append(
            {
                "title": f"Clarify missing/conflicting eligibility criteria for {company}",
                "description": evaluation.explanation,
                "due_date": _relative_date(safe_deadline, 2),
                "priority": "high",
            }
        )

    # 2. Resume & project review
    planned_specs.append(
        {
            "title": f"Tailor resume & project highlights for {company} ({role})",
            "description": f"Review role details and align key technical projects and skills for {company} — {role}.",
            "due_date": _relative_date(safe_deadline, 2),
            "priority": "high" if safe_deadline else "medium",
        }
    )

    # 3. Required documents prep
    docs_text = ", ".join(docs) if isinstance(docs, list) and docs else "updated resume, academic transcripts, and college ID"
    planned_specs.append(
        {
            "title": f"Prepare required documents for {company}",
            "description": f"Keep ready: {docs_text}.",
            "due_date": _relative_date(safe_deadline, 1),
            "priority": "high" if docs else "medium",
        }
    )

    # 4. Registration / submission before confirmed deadline
    link_note = f" Registration link: {reg_link}" if reg_link else ""
    planned_specs.append(
        {
            "title": f"Complete registration & application form for {company}",
            "description": (
                f"Submit application before the notice deadline ({safe_deadline}).{link_note}"
                if safe_deadline
                else f"Complete the application form once the registration deadline is confirmed.{link_note}"
            ),
            "due_date": safe_deadline,
            "priority": "high",
        }
    )

    # 5. Round-specific preparation (OA / Technical / HR)
    rounds_lower = " ".join(str(r).lower() for r in rounds) if isinstance(rounds, list) else ""
    if "assessment" in rounds_lower or "coding" in rounds_lower or not rounds:
        planned_specs.append(
            {
                "title": f"Revise DSA & coding assessment topics for {company}",
                "description": "Practice arrays, trees, graphs, DP, SQL, and timed online coding questions.",
                "due_date": None,
                "priority": "medium",
            }
        )
    if "technical" in rounds_lower or "interview" in rounds_lower or "system design" in rounds_lower:
        planned_specs.append(
            {
                "title": f"Prepare technical interview & CS fundamentals for {company}",
                "description": f"Prepare project deep-dives, OS/DBMS/CN basics, and problem-solving explanations for rounds: {', '.join(rounds) if rounds else 'Technical Interview'}.",
                "due_date": None,
                "priority": "medium",
            }
        )

    existing_q = db.query(ActionTaskRecord).filter(ActionTaskRecord.notice_pk == notice.id)
    if user_id is not None:
        existing_q = existing_q.filter(ActionTaskRecord.user_id == user_id)
    else:
        existing_q = existing_q.filter(ActionTaskRecord.scope_key == scope_key)
    existing_titles = {t.title.lower() for t in existing_q.all()}

    created: List[ActionTaskRecord] = []
    for spec in planned_specs:
        if spec["title"].lower() in existing_titles:
            continue
        task = ActionTaskRecord(
            task_id=str(uuid4()),
            scope_key=scope_key,
            user_id=user_id,
            institution_id=institution_id if institution_id is not None else notice.institution_id,
            notice_pk=notice.id,
            company_name=company[:255],
            role_title=role[:255] if role else None,
            title=spec["title"][:255],
            description=spec["description"],
            due_date=spec["due_date"],
            priority=spec["priority"],
            status="Pending",
        )
        db.add(task)
        created.append(task)

    db.flush()
    return created
