"""Deterministic navigation resolution & QA auto-resolution (zero AI tokens).

Priority: (1) Figma prototype connections, (2) approved project DFD, (3) approved project
requirements (project knowledge, kb_category ``project_requirements``), (4) previous QA answers,
(5) global Approved Knowledge Base Rules (NAV-ERROR-STAY-001, NAV-PATH-001),
(6) AI suggestions — never auto-applied (QA approval required).

A question is auto-resolved only with clear, applicable, authoritative evidence; the resolution
source is recorded on the clarification. Idempotent: approved/dismissed rows are never touched and
rows explicitly reopened by QA are left for QA.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import DfdNavigationEdge, DfdScreenMapping, KnowledgeRecord, NavFlow, QAClarification, Screen
from app.services.dfd_navigation import (
    MAPPING_QUESTION_PREFIX,
    RESOLUTION_SOURCE_DFD,
    _tokens,
    approved_version,
    label_matches_trigger,
)
from app.services.knowledge import RESOLUTION_SOURCE_KB_RULE

SOURCE_FIGMA = "Figma"
SOURCE_DFD = RESOLUTION_SOURCE_DFD
SOURCE_REQUIREMENTS = "Approved Project Requirement"
SOURCE_KB_RULE = RESOLUTION_SOURCE_KB_RULE
SOURCE_PREVIOUS_QA = "Previous QA Resolution"
SOURCE_MANUAL = "Manual QA Approval"
RESOLUTION_SOURCES = (SOURCE_FIGMA, SOURCE_DFD, SOURCE_REQUIREMENTS, SOURCE_KB_RULE, SOURCE_PREVIOUS_QA, SOURCE_MANUAL)
AUTO_SOURCES = (SOURCE_FIGMA, SOURCE_DFD, SOURCE_REQUIREMENTS, SOURCE_KB_RULE, SOURCE_PREVIOUS_QA)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        val = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default
    return val if isinstance(val, type(default)) else default


def _dumps(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False, default=str)


def question_hash(text: str | None) -> str:
    norm = re.sub(r"\s+", " ", (text or "").strip().lower())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]


def _was_reopened(row: QAClarification) -> bool:
    hist = _loads(row.history_json, [])
    return bool(hist) and isinstance(hist[-1], dict) and hist[-1].get("action") == "reopened"


def _approve(
    db: Session,
    row: QAClarification,
    *,
    answer: str,
    source: str,
    evidence: dict[str, Any],
    actor: str,
    to_screen_id: int | None = None,
) -> None:
    from app.services.kb_lifecycle import record_qa_answer_knowledge
    from app.services.qa_clarifications import _append_history

    meta = _loads(row.answer_meta_json, {})
    meta.update({"resolution_source": source, "auto_resolved": True, "resolution_evidence": evidence})
    if to_screen_id is not None:
        meta["to_screen_id"] = int(to_screen_id)
    row.answer = answer
    row.answer_meta_json = _dumps(meta)
    row.status = "approved"
    row.approved_by = actor
    row.approved_at = _utcnow()
    _append_history(row, "auto_resolved", actor, f"{source}: {answer[:200]}")
    db.flush()
    record_qa_answer_knowledge(db, row, actor=actor)


def _approved_dfd_edges(db: Session, project_id: int) -> list[DfdNavigationEdge]:
    v = approved_version(db, project_id)
    if v is None:
        return []
    return list(
        db.scalars(
            select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == v.id, DfdNavigationEdge.status == "approved")
        ).all()
    )


def _resolve_unresolved_nav(db: Session, row: QAClarification, screens: dict[int, Screen], dfd_edges: list[DfdNavigationEdge], actor: str) -> str | None:
    from app.services.nav_flows import clarify_nav_flow

    ev = _loads(row.evidence_json, {})
    flow_id = ev.get("flow_id")
    flow = db.get(NavFlow, int(flow_id)) if flow_id is not None else None
    if flow is None or flow.project_id != row.project_id:
        return None
    payload = _loads(flow.steps_json, {})
    clarified_key = payload.get("clarified_edge")
    if payload.get("resolution") == "clarified" and clarified_key:
        edge = db.scalar(select(NavFlow).where(NavFlow.project_id == row.project_id, NavFlow.flow_key == clarified_key))
        src_label = str(payload.get("resolution_source") or "")
        source = {RESOLUTION_SOURCE_DFD: SOURCE_DFD, RESOLUTION_SOURCE_KB_RULE: SOURCE_KB_RULE}.get(src_label)
        if edge is not None and edge.to_screen_id in screens and source:
            _approve(db, row, answer=screens[edge.to_screen_id].name or str(edge.to_screen_id), source=source,
                     evidence={"nav_flow_id": edge.id, "flow_key": edge.flow_key}, actor=actor, to_screen_id=edge.to_screen_id)
            return source
        return None
    if flow.from_screen_id is None:
        return None
    trig = payload.get("trigger") if isinstance(payload.get("trigger"), dict) else {}
    toks = _tokens(trig.get("locatorId")) | _tokens(trig.get("label")) | _tokens(trig.get("name")) | _tokens(ev.get("locator_id"))
    is_gesture = str(trig.get("type") or "").upper() in ("ON_DRAG", "SWIPE", "ON_SWIPE") or "swipe" in toks
    cands = []
    for e in dfd_edges:
        if e.source_screen_id != flow.from_screen_id or e.target_screen_id is None or e.is_start:
            continue
        if is_gesture:
            want_dir = (trig.get("direction") or "").lower()
            if e.action in ("swipe", "swipe_or_tap") and e.direction and (not want_dir or want_dir == e.direction):
                if want_dir or ({e.direction} & toks):
                    cands.append(e)
        elif label_matches_trigger(e.label, {**trig, "locatorId": trig.get("locatorId") or ev.get("locator_id")}):
            cands.append(e)
    targets = {e.target_screen_id for e in cands}
    if len(targets) != 1:
        return None
    e = cands[0]
    dst = e.target_screen_id
    extra = {"dfd_edge_id": e.id, "dfd_label": e.label, "dfd_confirmed": True}
    if is_gesture and e.direction:
        extra["swipe_direction"] = e.direction
    edge = clarify_nav_flow(
        db, row.project_id, flow.id, to_screen_id=dst, from_screen_id=flow.from_screen_id,
        trigger_locator=trig.get("locatorId"), user=actor, allow_same_screen=dst == flow.from_screen_id,
        evidence="approved_dfd", resolution_source=RESOLUTION_SOURCE_DFD, extra_steps=extra,
    )
    _approve(db, row, answer=screens[dst].name or str(dst), source=SOURCE_DFD,
             evidence={"dfd_edge_id": e.id, "dfd_label": e.label, "nav_flow_id": edge.id}, actor=actor, to_screen_id=dst)
    return SOURCE_DFD


def _resolve_launch(db: Session, row: QAClarification, screens: dict[int, Screen], dfd_edges: list[DfdNavigationEdge], actor: str) -> str | None:
    for f in db.scalars(select(NavFlow).where(NavFlow.project_id == row.project_id)).all():
        p = _loads(f.steps_json, {})
        if p.get("kind") == "flow_starting_point" and f.from_screen_id in screens:
            _approve(db, row, answer=screens[f.from_screen_id].name or "", source=SOURCE_FIGMA,
                     evidence={"nav_flow_id": f.id, "kind": "flow_starting_point"}, actor=actor, to_screen_id=f.from_screen_id)
            return SOURCE_FIGMA
    starts = {e.target_screen_id for e in dfd_edges if e.is_start and e.target_screen_id in screens}
    if len(starts) == 1:
        sid = starts.pop()
        _approve(db, row, answer=screens[sid].name or str(sid), source=SOURCE_DFD,
                 evidence={"dfd_start_edges": [e.id for e in dfd_edges if e.is_start]}, actor=actor, to_screen_id=sid)
        return SOURCE_DFD
    return None


def _resolve_onboarding(db: Session, row: QAClarification, dfd_edges: list[DfdNavigationEdge], actor: str) -> str | None:
    sid = row.screen_id
    forward = [e for e in dfd_edges if e.source_screen_id == sid and e.target_screen_id not in (None, sid)
               and e.edge_type not in ("alternative", "error") and not e.is_start]
    swipe_left = any(e.action in ("swipe", "swipe_or_tap") and e.direction == "left" for e in forward)
    next_tap = any(e.action in ("tap", "swipe_or_tap") and "next" in (e.label or "").lower() for e in forward)
    if not forward or not (swipe_left or next_tap):
        return None
    answer = "both_swipe_left_and_tap" if swipe_left and next_tap else ("swipe_left" if swipe_left else "button_tap")
    _approve(db, row, answer=answer, source=SOURCE_DFD, evidence={"dfd_edge_ids": [e.id for e in forward]}, actor=actor)
    return SOURCE_DFD


def _resolve_mapping(db: Session, row: QAClarification, actor: str) -> str | None:
    norm = row.question_key[len(MAPPING_QUESTION_PREFIX):]
    m = db.scalar(
        select(DfdScreenMapping)
        .where(DfdScreenMapping.project_id == row.project_id, DfdScreenMapping.normalized_name == norm,
               DfdScreenMapping.status.in_(("confirmed", "pseudo")), DfdScreenMapping.confirmed_by.is_not(None))
        .order_by(DfdScreenMapping.id.desc())
    )
    if m is None:
        return None
    _approve(db, row, answer=str(m.screen_id) if m.screen_id else "Not a Figma screen", source=SOURCE_PREVIOUS_QA,
             evidence={"dfd_mapping_id": m.id, "match_rule": m.match_rule}, actor=actor, to_screen_id=m.screen_id)
    return SOURCE_PREVIOUS_QA


def _knowledge_answer(db: Session, row: QAClarification) -> tuple[KnowledgeRecord, str] | None:
    """Approved project requirement or previous QA answer that applies to exactly this question."""
    qh = question_hash(row.question)
    recs = db.scalars(
        select(KnowledgeRecord).where(
            or_(KnowledgeRecord.project_id == row.project_id, KnowledgeRecord.project_id.is_(None)),
            KnowledgeRecord.kb_category.in_(("project_requirements", "qa_answers")),
            KnowledgeRecord.approval_status.in_(("approved", "verified")),
        )
    ).all()
    hits: list[tuple[KnowledgeRecord, str]] = []
    for r in recs:
        if (r.revalidation_status or "current") != "current":
            continue
        app = _loads(r.applicability_json, {})
        same_key = app.get("question_key") == row.question_key and app.get("question_hash") == qh
        if r.project_id is None:
            # Global records never carry project-specific screen answers into other projects.
            if app.get("to_screen_id") is not None or app.get("question_hash") != qh:
                continue
        elif not same_key:
            continue
        ans = _loads(r.evidence_json, {}).get("answer")
        if ans:
            hits.append((r, str(ans)))
    answers = {a for _, a in hits}
    if len(answers) != 1:
        return None
    req = [h for h in hits if h[0].kb_category == "project_requirements"]
    return (req or hits)[0]


def auto_resolve_clarifications(db: Session, project_id: int, *, actor: str = "system:auto-resolver") -> dict[str, Any]:
    from app.services.nav_error_kb_rule import apply_kb_error_navigation_rule
    from app.services.navigation_completeness import LAUNCH_SCREEN_QUESTION_KEY

    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    dfd_edges = _approved_dfd_edges(db, project_id)
    by_source: dict[str, int] = {}
    resolved_ids: list[int] = []
    rows = list(
        db.scalars(
            select(QAClarification)
            .where(QAClarification.project_id == project_id, QAClarification.status.in_(("open", "answered")))
            .order_by(QAClarification.id)
        ).all()
    )
    for row in rows:
        if _was_reopened(row):
            continue
        source: str | None = None
        key = row.question_key or ""
        if key.startswith("nav:unresolved:"):
            source = _resolve_unresolved_nav(db, row, screens, dfd_edges, actor)
        elif key == LAUNCH_SCREEN_QUESTION_KEY:
            source = _resolve_launch(db, row, screens, dfd_edges, actor)
        elif key.startswith("behavior:onboarding:") and dfd_edges:
            source = _resolve_onboarding(db, row, dfd_edges, actor)
        elif key.startswith(MAPPING_QUESTION_PREFIX):
            source = _resolve_mapping(db, row, actor)
        if source is None and row.status != "approved":
            hit = _knowledge_answer(db, row)
            if hit is not None:
                rec, ans = hit
                src = SOURCE_REQUIREMENTS if rec.kb_category == "project_requirements" else SOURCE_PREVIOUS_QA
                if key.startswith("nav:unresolved:") or key == LAUNCH_SCREEN_QUESTION_KEY:
                    from app.services.qa_clarifications import answer_clarification

                    meta = {"resolution_source": src, "auto_resolved": True, "knowledge_record_id": rec.id}
                    to_sid = _loads(rec.applicability_json, {}).get("to_screen_id")
                    if to_sid is not None:
                        meta["to_screen_id"] = to_sid
                    out = answer_clarification(db, project_id, row.id, answer=ans, answer_meta=meta, approve=True, actor=actor)
                    source = src if out.get("status") == "approved" else None
                else:
                    _approve(db, row, answer=ans, source=src, evidence={"knowledge_record_id": rec.id}, actor=actor)
                    source = src
        if source:
            by_source[source] = by_source.get(source, 0) + 1
            resolved_ids.append(row.id)
    db.commit()
    kb = apply_kb_error_navigation_rule(db, project_id, regenerate_impacted=False)
    kb_count = int(kb.get("resolved_clarification_count", 0) or 0)
    if kb_count:
        by_source[SOURCE_KB_RULE] = by_source.get(SOURCE_KB_RULE, 0) + kb_count
    open_left = db.query(QAClarification).filter(
        QAClarification.project_id == project_id, QAClarification.status == "open"
    ).count()
    return {
        "project_id": project_id,
        "resolved": sum(by_source.values()),
        "by_source": by_source,
        "resolved_clarification_ids": resolved_ids,
        "open_remaining": open_left,
        "ai_tokens_used": 0,
    }
