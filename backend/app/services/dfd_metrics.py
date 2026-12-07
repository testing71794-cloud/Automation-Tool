"""DFD & navigation dashboard metrics — SQLite counts only, zero AI tokens; every metric links to records."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    AiSuggestion,
    DfdDocument,
    DfdNavigationEdge,
    DfdVersion,
    GeneratedScript,
    NavFlow,
    QAClarification,
    Screen,
    TestCase,
)
from app.services.dfd_navigation import CONFLICT_QUESTION_PREFIX, FIGMA_EVIDENCE
from app.services.navigation_resolver import AUTO_SOURCES, SOURCE_KB_RULE, SOURCE_PREVIOUS_QA, SOURCE_REQUIREMENTS


def _loads(raw: str | None) -> dict[str, Any]:
    try:
        val = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {}
    return val if isinstance(val, dict) else {}


def _m(value: Any, label: str, link: str, **extra: Any) -> dict[str, Any]:
    return {"value": value, "label": label, "link": link, **extra}


def build_dfd_navigation_metrics(db: Session, project_id: int) -> dict[str, Any]:
    from app.services.navigation_completeness import _reachable, audit_nav_paths, build_nav_path_context

    doc = db.scalar(select(DfdDocument).where(DfdDocument.project_id == project_id).order_by(DfdDocument.id))
    current = db.get(DfdVersion, doc.current_version_id) if doc and doc.current_version_id else None
    approved = db.get(DfdVersion, doc.approved_version_id) if doc and doc.approved_version_id else None

    figma_nav = resolved = 0
    for f in db.scalars(select(NavFlow).where(NavFlow.project_id == project_id)).all():
        p = _loads(f.steps_json)
        if p.get("superseded_by") or f.from_screen_id is None or f.to_screen_id is None:
            continue
        resolved += 1
        if str(p.get("evidence")) in FIGMA_EVIDENCE:
            figma_nav += 1

    dfd_edges = conflicts = 0
    if current is not None:
        dfd_edges = db.scalar(
            select(func.count()).select_from(DfdNavigationEdge).where(
                DfdNavigationEdge.version_id == current.id, DfdNavigationEdge.is_start.is_(False)
            )
        ) or 0
        conflicts = db.scalar(
            select(func.count()).select_from(DfdNavigationEdge).where(
                DfdNavigationEdge.version_id == current.id, DfdNavigationEdge.comparison == "conflict"
            )
        ) or 0

    clar = list(db.scalars(select(QAClarification).where(QAClarification.project_id == project_id)).all())
    sources: dict[str, int] = {}
    for q in clar:
        if q.status == "approved":
            src = _loads(q.answer_meta_json).get("resolution_source") or "Manual QA Approval"
            sources[src] = sources.get(src, 0) + 1
    auto = sum(v for k, v in sources.items() if k in AUTO_SOURCES)
    via_kb = sum(sources.get(k, 0) for k in (SOURCE_KB_RULE, SOURCE_PREVIOUS_QA, SOURCE_REQUIREMENTS))
    open_conflict_q = sum(1 for q in clar if q.status == "open" and (q.question_key or "").startswith(CONFLICT_QUESTION_PREFIX))
    pending_ai_ids = set(
        db.scalars(
            select(AiSuggestion.clarification_id).where(AiSuggestion.project_id == project_id, AiSuggestion.status == "pending")
        ).all()
    )
    manual_required = sum(1 for q in clar if q.status == "open" and q.id not in pending_ai_ids)
    revalidation = sum(1 for q in clar if _loads(q.answer_meta_json).get("revalidation_required"))

    total_screens = db.scalar(select(func.count()).select_from(Screen).where(Screen.project_id == project_id)) or 0
    ctx = build_nav_path_context(db, project_id)
    entry = ctx["entry"]["screen_id"]
    reachable = len(_reachable(ctx, entry)) if entry is not None else 0
    coverage_pct = round(100.0 * reachable / total_screens, 1) if total_screens else 0.0

    cases_total = db.scalar(select(func.count()).select_from(TestCase).where(TestCase.project_id == project_id)) or 0
    nav_counts = audit_nav_paths(db, project_id)["after"] if cases_total else {"complete": 0, "incomplete": 0, "blocked_by_qa": 0}
    approved_cases = db.scalar(
        select(func.count()).select_from(TestCase).where(TestCase.project_id == project_id, TestCase.approval_status == "approved")
    ) or 0
    scripts_total = db.scalar(select(func.count()).select_from(GeneratedScript).where(GeneratedScript.project_id == project_id)) or 0
    scripts_valid = db.scalar(
        select(func.count()).select_from(GeneratedScript).where(GeneratedScript.project_id == project_id, GeneratedScript.syntax_valid.is_(True))
    ) or 0

    dfd_status = "not_uploaded"
    if current is not None:
        dfd_status = current.approval_status if current.approval_status == "approved" else current.extraction_status
    return {
        "project_id": project_id,
        "source": "sqlite",
        "ai_tokens_used": 0,
        "dfd": {
            "status": dfd_status,
            "current_version_no": current.version_no if current else None,
            "current_version_id": current.id if current else None,
            "approved_version_no": approved.version_no if approved else None,
            "filename": current.filename if current else None,
            "link": "/figma-flow?section=dfd",
        },
        "metrics": {
            "figma_navigation": _m(figma_nav, "Figma navigation edges", "/figma-flow?section=diagnostics"),
            "dfd_navigation": _m(int(dfd_edges), "DFD navigation edges", "/figma-flow?section=dfd"),
            "resolved_navigation": _m(resolved, "Resolved navigation edges", "/figma-flow?section=diagnostics"),
            "conflicting_navigation": _m(int(conflicts), "Conflicting navigation (Figma vs DFD)", "/figma-flow?section=dfd&comparison=conflict", open_questions=open_conflict_q),
            "questions_auto_resolved": _m(auto, "Questions auto-resolved", "/clarifications?status=approved&auto=1", by_source=sources),
            "questions_resolved_via_kb": _m(via_kb, "Questions resolved via knowledge base", f"/clarifications?resolution_source={SOURCE_KB_RULE}"),
            "ai_suggestions_pending": _m(len(pending_ai_ids), "AI suggestions awaiting approval", "/clarifications?ai=pending"),
            "manual_qa_required": _m(manual_required, "Questions requiring manual QA", "/clarifications?status=open"),
            "revalidation_required": _m(revalidation, "Answers needing revalidation", "/clarifications?revalidation=1"),
            "navigation_coverage": _m(coverage_pct, "Navigation coverage (% screens reachable from launch)", "/figma-flow?section=dfd",
                                      reachable=reachable, total=int(total_screens), launch_screen_id=entry),
            "cases_complete_paths": _m(int(nav_counts.get("complete", 0)), "Cases with complete navigation paths", "/test-cases",
                                       total=int(cases_total), blocked=int(nav_counts.get("blocked_by_qa", 0))),
            "automation_readiness": _m(int(scripts_valid), "Syntax-valid generated scripts", "/scripts",
                                       scripts_total=int(scripts_total), approved_cases=int(approved_cases)),
        },
    }
