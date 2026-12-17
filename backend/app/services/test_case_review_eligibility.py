"""Central review / approval eligibility (portal-wide, deterministic).

Distributes: ready_for_approval, blocked_by_qa, technical_blocker, not_applicable,
excluded_automated_coverage, approved — without weakening genuine QA gates.
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import QAClarification, TestCase
from app.services.navigation_completeness import (
    STATUS_BLOCKED,
    STATUS_COMPLETE,
    STATUS_INCOMPLETE,
    STATUS_NOT_APPLICABLE,
    validate_case,
)
from app.services.test_case_sequence import STATUS_BLOCKED as SEQ_BLOCKED
from app.services.test_case_sequence import STATUS_COMPLETE as SEQ_COMPLETE
from app.services.test_case_sequence import (
    build_sequence_context,
    element_coverage_breakdown,
    validate_sequence_case,
)
from app.services.ui_verification_rules import UI_LOC_RULE_ID

REVIEW_APPROVED = "approved"
REVIEW_DRAFT = "draft"
REVIEW_READY = "ready_for_approval"
REVIEW_BLOCKED_QA = "blocked_by_qa"
REVIEW_TECHNICAL = "technical_blocker"
REVIEW_NOT_APPLICABLE = "not_applicable"
REVIEW_EXCLUDED_UI = "excluded_automated_coverage"
REVIEW_SUPERSEDED = "superseded"


def _loads(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _is_ui_case(tc: TestCase) -> bool:
    td = _loads(tc.test_data)
    cat = str(td.get("category") or (td.get("metadata") or {}).get("category") or "").strip().lower()
    ttype = (tc.test_type or "").strip().lower()
    return cat == "ui" or ttype in {"ui", "ui verification"}


def _qa_rows(db: Session, project_id: int, ids: list[int]) -> list[QAClarification]:
    if not ids:
        return []
    return list(
        db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.id.in_(ids),
            )
        ).all()
    )


def evaluate_test_case_review(
    db: Session,
    project_id: int,
    case: TestCase,
    *,
    platform: str = "android",
    ctx: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Single-case review envelope for API + Test Case Details dialog."""
    from app.services.universal_tc_rules import is_active_case

    plat = (platform or "android").strip().lower()
    if not is_active_case(case):
        return {
            "case_id": case.case_id,
            "review_status": REVIEW_SUPERSEDED,
            "platform": plat,
            "can_approve": False,
            "can_resolve_qa": False,
            "can_revalidate": False,
            "rule_ids": ["TC-GEN-UNIV-001"],
            "reasons": ["Superseded historical test case — excluded from active approval & execution."],
            "blocking_clarification_ids": [],
            "qa_clarifications": [],
        }
    approval = (case.approval_status or "draft").strip().lower()
    if approval == "approved":
        return {
            "case_id": case.case_id,
            "review_status": REVIEW_APPROVED,
            "platform": plat,
            "can_approve": False,
            "can_resolve_qa": False,
            "can_revalidate": True,
            "rule_ids": [],
            "reasons": [],
            "blocking_clarification_ids": [],
            "qa_clarifications": [],
        }

    seq_ctx = ctx if ctx is not None else build_sequence_context(db, project_id, platform=plat)
    nav_v = validate_case(seq_ctx, case)
    seq_v = validate_sequence_case(seq_ctx, case)

    rule_ids: list[str] = []
    reasons: list[str] = []
    blocking_ids: list[int] = list(dict.fromkeys(
        [*(nav_v.get("blocking_clarification_ids") or []), *(seq_v.get("blocking_clarification_ids") or [])]
    ))

    if nav_v["status"] == STATUS_NOT_APPLICABLE:
        return {
            "case_id": case.case_id,
            "review_status": REVIEW_NOT_APPLICABLE,
            "platform": plat,
            "can_approve": False,
            "can_resolve_qa": False,
            "can_revalidate": True,
            "rule_ids": ["PLAT-APPLIC-001"],
            "reasons": [(nav_v.get("platform_applicability") or {}).get("reason") or "Not applicable on this platform."],
            "blocking_clarification_ids": [],
            "qa_clarifications": [],
            "validation": {"nav_path": nav_v, "sequence": seq_v},
        }

    from app.services.case_quality import evaluate_case_quality

    quality = evaluate_case_quality(db, project_id, case, platform=plat)
    if not quality["eligible"]:
        blocked_by_qa = quality.get("status") == "blocked_by_qa"
        return {
            "case_id": case.case_id,
            "review_status": REVIEW_BLOCKED_QA if blocked_by_qa else REVIEW_TECHNICAL,
            "platform": plat,
            "can_approve": False,
            "can_resolve_qa": False,
            "can_revalidate": True,
            "rule_ids": [quality.get("rule") or "TC-GEN-UNIV-001"],
            "reasons": [quality.get("reason") or "Test-case quality validation failed."],
            "blocking_clarification_ids": [],
            "qa_clarifications": [],
            "validation": {"nav_path": nav_v, "sequence": seq_v, "quality": quality},
        }

    if _is_ui_case(case):
        meta = _loads(case.test_data).get("metadata") or {}
        cov = meta.get("coverage_status")
        if cov == "no_automated_ui_coverage":
            br = element_coverage_breakdown(seq_ctx, case.screen_id)
            if len(br.get("eligible") or []) == 0:
                return {
                    "case_id": case.case_id,
                    "review_status": REVIEW_EXCLUDED_UI,
                    "platform": plat,
                    "can_approve": nav_v["status"] == STATUS_COMPLETE and seq_v["status"] == SEQ_COMPLETE,
                    "can_resolve_qa": False,
                    "can_revalidate": True,
                    "rule_ids": [UI_LOC_RULE_ID],
                    "reasons": [
                        "No applicable elements with valid verification locators — excluded from automated UI coverage."
                    ],
                    "blocking_clarification_ids": [],
                    "qa_clarifications": [],
                    "validation": {"nav_path": nav_v, "sequence": seq_v, "ui_coverage": br},
                }

    nav_blocked = nav_v["status"] == STATUS_BLOCKED
    nav_incomplete = nav_v["status"] == STATUS_INCOMPLETE
    seq_blocked = seq_v["status"] == SEQ_BLOCKED
    seq_incomplete = seq_v["status"] != SEQ_COMPLETE and not seq_blocked

    if nav_blocked or seq_blocked:
        rule_ids.extend(filter(None, ["NAV-PATH-001" if nav_blocked else None, "TC-SEQ-001" if seq_blocked else None]))
        if nav_blocked:
            reasons.extend(list(nav_v.get("missing") or [])[:3])
        if seq_blocked:
            from app.services import test_case_sequence as tc_seq

            reasons.extend(tc_seq.reasons_for(seq_ctx, seq_v)[:3])
        qa_rows = _qa_rows(db, project_id, blocking_ids)
        return {
            "case_id": case.case_id,
            "review_status": REVIEW_BLOCKED_QA,
            "platform": plat,
            "can_approve": False,
            "can_resolve_qa": bool(qa_rows),
            "can_revalidate": True,
            "rule_ids": rule_ids or ["NAV-PATH-001"],
            "reasons": reasons or ["Blocked by pending QA clarification."],
            "blocking_clarification_ids": blocking_ids,
            "qa_clarifications": [
                {
                    "id": q.id,
                    "question_key": q.question_key,
                    "status": q.status,
                    "question": q.question,
                    "answer": q.answer,
                    "category": q.category,
                }
                for q in qa_rows
            ],
            "validation": {"nav_path": nav_v, "sequence": seq_v},
        }

    if nav_incomplete or seq_incomplete:
        rule_ids.append("NAV-PATH-001" if nav_incomplete else "TC-SEQ-001")
        if nav_incomplete:
            reasons.append("Navigation path incomplete — run Revalidate or Apply NAV-PATH.")
        if seq_incomplete:
            reasons.append("Sequence or objective-scoped verification incomplete.")
        return {
            "case_id": case.case_id,
            "review_status": REVIEW_TECHNICAL,
            "platform": plat,
            "can_approve": False,
            "can_resolve_qa": False,
            "can_revalidate": True,
            "rule_ids": rule_ids,
            "reasons": reasons,
            "blocking_clarification_ids": [],
            "qa_clarifications": [],
            "validation": {"nav_path": nav_v, "sequence": seq_v},
        }

    return {
        "case_id": case.case_id,
        "review_status": REVIEW_READY,
        "platform": plat,
        "can_approve": True,
        "can_resolve_qa": False,
        "can_revalidate": True,
        "rule_ids": [],
        "reasons": [],
        "blocking_clarification_ids": [],
        "qa_clarifications": [],
        "validation": {"nav_path": nav_v, "sequence": seq_v},
    }


def approval_eligibility_summary(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    case_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Counts for bulk approval UI (SQLite-backed; strictly separates active vs superseded)."""
    from app.services.universal_tc_rules import is_active_case

    stmt = select(TestCase).where(TestCase.project_id == project_id)
    if case_ids:
        stmt = stmt.where(TestCase.case_id.in_(case_ids))
    all_rows = list(db.scalars(stmt).all())
    rows = [tc for tc in all_rows if is_active_case(tc)]
    superseded_count = len(all_rows) - len(rows)
    ctx = build_sequence_context(db, project_id, platform=platform)
    counts = {
        REVIEW_APPROVED: 0,
        REVIEW_DRAFT: 0,
        REVIEW_READY: 0,
        REVIEW_BLOCKED_QA: 0,
        REVIEW_TECHNICAL: 0,
        REVIEW_NOT_APPLICABLE: 0,
        REVIEW_EXCLUDED_UI: 0,
        REVIEW_SUPERSEDED: superseded_count,
    }
    ready_ids: list[str] = []
    draft_ready_ids: list[str] = []
    blocked_ids: list[str] = []
    platform_applicable_draft = 0
    for tc in rows:
        ev = evaluate_test_case_review(db, project_id, tc, platform=platform, ctx=ctx)
        st = ev["review_status"]
        counts[st] = counts.get(st, 0) + 1
        is_draft = (tc.approval_status or "draft").strip().lower() != "approved"
        if is_draft and st != REVIEW_NOT_APPLICABLE:
            platform_applicable_draft += 1
        if st == REVIEW_READY:
            ready_ids.append(tc.case_id)
            if is_draft:
                draft_ready_ids.append(tc.case_id)
        if st == REVIEW_BLOCKED_QA and is_draft:
            blocked_ids.append(tc.case_id)
    counts[REVIEW_DRAFT] = platform_applicable_draft
    return {
        "platform": platform,
        "total": len(rows),
        "active_total": len(rows),
        "superseded_total": superseded_count,
        "counts": counts,
        "ready_for_approval_case_ids": ready_ids,
        "draft_ready_for_approval_case_ids": draft_ready_ids,
        "draft_ready_for_approval_count": len(draft_ready_ids),
        "platform_applicable_draft_count": platform_applicable_draft,
        "not_applicable_on_platform_count": counts.get(REVIEW_NOT_APPLICABLE, 0),
        "blocked_by_qa_case_ids": blocked_ids,
    }
