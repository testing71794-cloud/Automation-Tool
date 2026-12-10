"""Direction-related QA answers (swipe direction, back/forward, which screen follows which) with strict source order.

Order: (a) Approved DFD -> (b) Figma (prototype interactions/reactions, flow starting points, transitions, stored
Figma reference exports) -> (c) Device Navigation Observation (targeted, user-authorized). The first source that
gives an unambiguous, non-conflicting answer is recorded as ``resolution_source``; later sources are kept as
corroboration. Device observations are never auto-approved (status ``answered`` = pending QA approval).
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import QAClarification

SOURCE_DFD = "Approved DFD"
SOURCE_FIGMA = "Figma"
SOURCE_DEVICE = "Device Navigation Observation"
DIRECTION_SOURCE_ORDER = (SOURCE_DFD, SOURCE_FIGMA, SOURCE_DEVICE)


def choose_direction_answer(candidates: dict[str, dict[str, Any] | None]) -> tuple[str, dict[str, Any]] | None:
    """First source (in strict order) with an answer that is not flagged ambiguous/conflicting."""
    for src in DIRECTION_SOURCE_ORDER:
        c = candidates.get(src)
        if c and c.get("answer") and not c.get("conflict") and not c.get("ambiguous"):
            return src, c
    return None


def record_direction_answer(
    db: Session,
    project_id: int,
    question_key: str,
    candidates: dict[str, dict[str, Any] | None],
    *,
    approve: bool = False,
    actor: str = "system:direction-answers",
) -> dict[str, Any]:
    """Record the chosen answer on an OPEN question; device-sourced answers stay ``answered`` (pending QA)."""
    from app.services.qa_clarifications import answer_clarification

    row = db.scalar(select(QAClarification).where(QAClarification.project_id == project_id,
                                                  QAClarification.question_key == question_key))
    if row is None:
        return {"question_key": question_key, "status": "not_found"}
    if row.status not in {"open", "answered"}:
        return {"question_key": question_key, "qa_id": row.id, "status": "skipped", "reason": f"already {row.status}"}
    picked = choose_direction_answer(candidates)
    if picked is None:
        return {"question_key": question_key, "qa_id": row.id, "status": "unanswered",
                "tried": [s for s in DIRECTION_SOURCE_ORDER if candidates.get(s)]}
    source, chosen = picked
    corroboration = {s: c for s, c in candidates.items() if c and s != source}
    meta = {
        "resolution_source": source,
        "direction_source_order": list(DIRECTION_SOURCE_ORDER),
        "direction_evidence": chosen.get("evidence"),
        "direction_corroboration": corroboration,
        "pending_qa_approval": not (approve and source != SOURCE_DEVICE),
    }
    for k in ("to_screen_id", "swipe_direction", "trigger"):
        if chosen.get(k) is not None:
            meta[k] = chosen[k]
    out = answer_clarification(db, project_id, row.id, answer=str(chosen["answer"]), answer_meta=meta,
                               approve=bool(approve and source != SOURCE_DEVICE), actor=actor)
    return {"question_key": question_key, "qa_id": row.id, "status": out["status"], "source": source,
            "answer": chosen["answer"]}
