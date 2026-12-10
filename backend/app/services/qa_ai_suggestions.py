"""AI-assisted QA suggestions for genuinely unresolved clarifications (via ``app.services.ai``:
Cursor primary, Gemini optional fallback).

* Deterministic auto-resolution always runs first; only still-open questions reach AI.
* Questions are batched; each suggestion is cached by a hash of the question + evidence, so an
  unchanged question is never sent to AI twice.
* Confidence is computed from the deterministic evidence that supports the suggested answer (the
  model's self-reported confidence is only a small capped term).
* Suggestions are never applied automatically — QA must accept, edit or reject them.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    AiSuggestion,
    DfdNavigationEdge,
    DfdVersion,
    Element,
    KnowledgeRecord,
    NavFlow,
    QAClarification,
    Screen,
)
from app.services.dfd_navigation import _tokens, approved_version
from app.services.knowledge import NAV_PATH_RULE_KEY, PERMANENT_NAV_ERROR_RULE_KEY

AI_LABEL = "AI suggestion — needs QA approval"
BATCH_SIZE = 8
AI_MAX_OPTIONS = 12
AI_MAX_EDGES = 15
_PROMPT = (
    "You assist QA engineers for a mobile test-automation portal. For each question below, suggest the "
    "most likely answer using ONLY the supplied evidence (Figma, DFD, knowledge-base rules, previous QA "
    "answers). Never invent screens, UI element identifiers or locators. If the evidence is insufficient, "
    "answer 'INSUFFICIENT_EVIDENCE'. When options are provided, answer with one option label exactly. "
    'Return JSON: {"suggestions": [{"id": number, "answer": string, "screen_id": number|null, '
    '"reasoning": string, "model_confidence": number}]}.\n\nQUESTIONS:\n'
)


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


def _dfd_edges_for_screen(db: Session, project_id: int, screen_id: int | None) -> tuple[list[dict[str, Any]], str]:
    if screen_id is None:
        return [], "none"
    v = approved_version(db, project_id)
    status = "approved"
    if v is None:
        v = db.scalar(
            select(DfdVersion)
            .where(DfdVersion.project_id == project_id, DfdVersion.extraction_status == "extracted")
            .order_by(DfdVersion.id.desc())
        )
        status = "extracted_unapproved"
    if v is None:
        return [], "none"
    rows = db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == v.id)).all()
    out = [
        {"edge_id": e.id, "from": e.source_name, "to": e.target_name, "to_screen_id": e.target_screen_id,
         "from_screen_id": e.source_screen_id, "label": e.label, "action": e.action, "direction": e.direction,
         "edge_type": e.edge_type, "outcome": e.outcome}
        for e in rows
        if e.source_screen_id == screen_id or e.target_screen_id == screen_id
    ]
    return out, status


def _dfd_name_context(db: Session, project_id: int, row: QAClarification, qev: dict[str, Any]) -> list[dict[str, Any]]:
    """Approved-DFD edges touching the DFD node a mapping/launch question is about (bounded)."""
    from app.services.navigation_completeness import LAUNCH_SCREEN_QUESTION_KEY

    v = approved_version(db, project_id)
    if v is None:
        return []
    stmt = select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == v.id)
    name = qev.get("dfd_screen_name")
    if row.category == "screen_mapping" and name:
        stmt = stmt.where((DfdNavigationEdge.source_name == name) | (DfdNavigationEdge.target_name == name))
    elif row.question_key == LAUNCH_SCREEN_QUESTION_KEY:
        stmt = stmt.where(DfdNavigationEdge.is_start.is_(True))
    else:
        return []
    return [
        {"from": e.source_name, "to": e.target_name, "label": e.label, "action": e.action, "direction": e.direction,
         "is_start": bool(e.is_start)}
        for e in db.scalars(stmt.order_by(DfdNavigationEdge.seq).limit(AI_MAX_EDGES)).all()
    ]


def _rank_options(options: list[Any], tokens: set[str]) -> list[Any]:
    """Keep options without a screen reference; rank the rest by token overlap with the question context."""
    def screen_bound(o: Any) -> bool:
        return isinstance(o, dict) and (o.get("screen_id") is not None or o.get("from_screen_id") is not None)

    fixed = [o for o in options if not screen_bound(o)][: AI_MAX_OPTIONS // 2]
    scored = [(len(_tokens(str(o.get("label") or "")) & tokens), -i, o) for i, o in enumerate(options) if screen_bound(o)]
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    keep = max(AI_MAX_OPTIONS - len(fixed), 0)
    return [o for _, _, o in scored[:keep]] + fixed


def _trim_lists(val: Any) -> Any:
    if isinstance(val, dict):
        return {k: _trim_lists(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_trim_lists(v) for v in val[:AI_MAX_OPTIONS]]
    return val


def build_evidence(db: Session, project_id: int, row: QAClarification, screens: dict[int, Screen]) -> dict[str, Any]:
    sid = row.screen_id
    screen = screens.get(sid) if sid else None
    elements = []
    flows = []
    if screen is not None:
        elements = [
            {"name": el.name, "type": el.type, "key": el.element_key}
            for el in db.scalars(select(Element).where(Element.project_id == project_id, Element.screen_id == sid).limit(20)).all()
        ]
        for f in db.scalars(select(NavFlow).where(NavFlow.project_id == project_id, NavFlow.from_screen_id == sid)).all():
            p = _loads(f.steps_json, {})
            if p.get("superseded_by"):
                continue
            trig = p.get("trigger") if isinstance(p.get("trigger"), dict) else {}
            flows.append({"flow_id": f.id, "to_screen": screens[f.to_screen_id].name if f.to_screen_id in screens else None,
                          "trigger": trig.get("locatorId") or trig.get("label") or trig.get("name"), "evidence": p.get("evidence")})
    dfd, dfd_status = _dfd_edges_for_screen(db, project_id, sid)
    kb_rules = []
    for key in (PERMANENT_NAV_ERROR_RULE_KEY, NAV_PATH_RULE_KEY):
        rec = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == key))
        if rec is not None and row.category in ("navigation", "screen_mapping"):
            kb_rules.append({"key": key, "title": rec.title, "summary": rec.summary})
    prev = []
    for q in db.scalars(
        select(QAClarification).where(
            QAClarification.project_id == project_id,
            QAClarification.status == "approved",
            QAClarification.id != row.id,
        )
    ).all():
        if (sid and q.screen_id == sid) or q.category == row.category:
            prev.append({"question_id": f"QA-{q.id:04d}", "question": q.question, "answer": q.answer,
                         "resolution_source": _loads(q.answer_meta_json, {}).get("resolution_source")})
    impacted = _loads(row.impacted_json, {"nav_flow_ids": [], "case_ids": [], "script_ids": []})
    qev = _loads(row.evidence_json, {})
    dfd_context = _dfd_name_context(db, project_id, row, qev)
    options = _loads(row.options_json, [])
    ctx_tokens = _tokens(row.question) | set().union(set(), *(_tokens(f"{e['from']} {e['to']} {e['label'] or ''}") for e in dfd_context))
    if row.category == "screen_mapping" and not qev.get("candidates"):
        options = [{"label": s.name, "value": str(s.id), "screen_id": s.id, "screen_code": s.screen_code}
                   for s in sorted(screens.values(), key=lambda s: s.name or "")] + [
                   o for o in options if not (isinstance(o, dict) and o.get("screen_id") is not None)]
    if len(options) > AI_MAX_OPTIONS:
        options = _rank_options(options, ctx_tokens)
    return {
        "question": row.question,
        "question_id": f"QA-{row.id:04d}",
        "category": row.category,
        "screen": {"id": screen.id, "name": screen.name, "figma_node_id": screen.figma_node_id,
                   "preview_url": f"/api/screens/{screen.id}/preview"} if screen else None,
        "options": options,
        "figma": {"elements": elements[:AI_MAX_OPTIONS], "navigation_from_screen": flows[:AI_MAX_EDGES],
                  "question_evidence": _trim_lists(qev)},
        "dfd": {"status": dfd_status, "edges": dfd[:AI_MAX_EDGES], "context": dfd_context},
        "kb_rules": kb_rules,
        "previous_answers": prev[:6],
        "impacted": impacted,
    }


def _cache_key(row: QAClarification, evidence: dict[str, Any]) -> str:
    core = {k: evidence[k] for k in ("question", "options", "figma", "dfd", "kb_rules", "previous_answers")}
    return hashlib.sha256(_dumps({"key": row.question_key, **core}).encode("utf-8")).hexdigest()


def _match_screen(answer: str, screen_id: Any, options: list[dict[str, Any]], screens: dict[int, Screen]) -> int | None:
    try:
        if screen_id is not None and int(screen_id) in screens:
            return int(screen_id)
    except (TypeError, ValueError):
        pass
    low = (answer or "").strip().lower()
    for o in options:
        if isinstance(o, dict) and str(o.get("label") or "").strip().lower() == low and o.get("screen_id") in screens:
            return int(o["screen_id"])
    named = [s.id for s in screens.values() if (s.name or "").strip().lower() == low]
    return named[0] if len(named) == 1 else None


def evidence_confidence(evidence: dict[str, Any], answer: str, screen_id: int | None, model_conf: Any) -> tuple[float, list[str]]:
    """Confidence from supporting deterministic evidence (not from the model)."""
    basis: list[str] = []
    score = 0.0
    if not answer or answer.strip().upper() == "INSUFFICIENT_EVIDENCE":
        return 0.0, ["Model reported insufficient evidence"]
    labels = {str(o.get("label") or "").strip().lower() for o in evidence.get("options") or [] if isinstance(o, dict)}
    if answer.strip().lower() in labels:
        score += 0.15
        basis.append("Answer is one of the supported options (+0.15)")
    sid = (evidence.get("screen") or {}).get("id")
    if screen_id is not None:
        dfd_hit = [e for e in evidence["dfd"]["edges"] if e.get("from_screen_id") == sid and e.get("to_screen_id") == screen_id]
        if dfd_hit:
            w = 0.35 if evidence["dfd"]["status"] == "approved" else 0.2
            score += w
            basis.append(f"DFD ({evidence['dfd']['status']}) has an edge to the suggested screen (+{w})")
        if sid == screen_id and any(r["key"] == PERMANENT_NAV_ERROR_RULE_KEY for r in evidence["kb_rules"]):
            score += 0.25
            basis.append("Same-screen outcome matches NAV-ERROR-STAY-001 (+0.25)")
        trig_tokens = _tokens(str((evidence["figma"].get("question_evidence") or {}).get("locator_id") or ""))
        target_name = next((o.get("label") for o in evidence.get("options") or [] if isinstance(o, dict) and o.get("screen_id") == screen_id), "")
        if trig_tokens and trig_tokens & _tokens(str(target_name)):
            score += 0.15
            basis.append("Figma trigger name overlaps the suggested screen name (+0.15)")
    if any((p.get("answer") or "").strip().lower() == answer.strip().lower() for p in evidence.get("previous_answers") or []):
        score += 0.2
        basis.append("A previous approved QA answer matches (+0.2)")
    try:
        mc = max(0.0, min(float(model_conf), 1.0)) * 0.1
    except (TypeError, ValueError):
        mc = 0.0
    if mc:
        score += mc
        basis.append(f"Model self-reported confidence (capped, +{mc:.2f})")
    if not basis:
        basis.append("No deterministic evidence supports this answer")
    return round(min(score, 0.95), 2), basis


def serialize_suggestion(s: AiSuggestion, row: QAClarification | None, screens: dict[int, Screen]) -> dict[str, Any]:
    return {
        "id": s.id,
        "label": AI_LABEL,
        "clarification_id": s.clarification_id,
        "question_id": f"QA-{s.clarification_id:04d}",
        "question": row.question if row else None,
        "clarification_status": row.status if row else None,
        "status": s.status,
        "suggested_answer": s.suggested_answer,
        "suggested_screen_id": s.suggested_screen_id,
        "suggested_screen": screens[s.suggested_screen_id].name if s.suggested_screen_id in screens else None,
        "reasoning": s.reasoning,
        "confidence": s.confidence,
        "confidence_basis": _loads(s.confidence_basis_json, []),
        "evidence": _loads(s.evidence_json, {}),
        "model": s.model,
        "provider": s.provider,
        "tokens_in": s.tokens_in or 0,
        "tokens_out": s.tokens_out or 0,
        "batch_id": s.batch_id,
        "final_answer": s.final_answer,
        "decided_by": s.decided_by,
        "decided_at": s.decided_at.isoformat() if s.decided_at else None,
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }


def list_suggestions(db: Session, project_id: int, *, status: str | None = None) -> dict[str, Any]:
    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    stmt = select(AiSuggestion).where(AiSuggestion.project_id == project_id, AiSuggestion.clarification_id.is_not(None))
    if status:
        stmt = stmt.where(AiSuggestion.status == status)
    rows = list(db.scalars(stmt.order_by(AiSuggestion.id.desc())).all())
    qs = {q.id: q for q in db.scalars(select(QAClarification).where(QAClarification.project_id == project_id)).all()}
    return {"project_id": project_id, "total": len(rows), "usage": ai_usage(db, project_id),
            "items": [serialize_suggestion(s, qs.get(s.clarification_id), screens) for s in rows]}


def ai_usage(db: Session, project_id: int) -> dict[str, int]:
    s_in, s_out = db.execute(
        select(func.coalesce(func.sum(AiSuggestion.tokens_in), 0), func.coalesce(func.sum(AiSuggestion.tokens_out), 0))
        .where(AiSuggestion.project_id == project_id)
    ).one()
    d_in, d_out = db.execute(
        select(func.coalesce(func.sum(DfdVersion.ai_tokens_in), 0), func.coalesce(func.sum(DfdVersion.ai_tokens_out), 0))
        .where(DfdVersion.project_id == project_id)
    ).one()
    from app.models import AiRequest

    r_in, r_out = db.execute(
        select(func.coalesce(func.sum(AiRequest.tokens_in), 0), func.coalesce(func.sum(AiRequest.tokens_out), 0))
        .where(AiRequest.project_id == project_id, AiRequest.module == "dfd_analysis", AiRequest.cache_hit.is_(False))
    ).one()
    if int(r_in) + int(r_out) > int(d_in) + int(d_out):
        d_in, d_out = r_in, r_out
    return {"qa_suggestion_tokens_in": int(s_in), "qa_suggestion_tokens_out": int(s_out),
            "dfd_analysis_tokens_in": int(d_in), "dfd_analysis_tokens_out": int(d_out),
            "total_tokens": int(s_in) + int(s_out) + int(d_in) + int(d_out)}


def generate_suggestions(
    db: Session,
    project_id: int,
    *,
    clarification_ids: list[int] | None = None,
    actor: str = "qa",
    job_id: int | None = None,
    skip_pending: bool = False,
    max_batches: int | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Batched AI suggestions for open questions. ``skip_pending`` skips questions that already have a
    pending suggestion awaiting QA; ``max_batches`` bounds live AI calls; ``cancel_check`` stops between batches."""
    from app.services.ai.config_store import module_availability
    from app.services.ai.modules import figma_locator_values
    from app.services.ai.schemas import QaSuggestionBatchOut
    from app.services.ai.service import run_ai_task
    from app.services.gemini_client import gemini_status
    from app.services.navigation_resolver import auto_resolve_clarifications

    auto = auto_resolve_clarifications(db, project_id, actor="system:auto-resolver")
    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    stmt = select(QAClarification).where(QAClarification.project_id == project_id, QAClarification.status == "open")
    if clarification_ids:
        stmt = stmt.where(QAClarification.id.in_(clarification_ids))
    open_rows = list(db.scalars(stmt.order_by(QAClarification.id)).all())
    existing = {s.cache_key: s for s in db.scalars(select(AiSuggestion).where(AiSuggestion.project_id == project_id)).all()}
    todo: list[tuple[QAClarification, dict[str, Any], str]] = []
    reused = 0
    pending_ids = {
        s.clarification_id for s in existing.values() if s.status == "pending" and s.clarification_id is not None
    } if skip_pending else set()
    for row in open_rows:
        if row.id in pending_ids:
            reused += 1
            continue
        ev = build_evidence(db, project_id, row, screens)
        key = _cache_key(row, ev)
        if key in existing:
            reused += 1
            continue
        todo.append((row, ev, key))
    avail = module_availability(db, "qa_suggestions")
    base = {"auto_resolution": auto, "open_questions": len(open_rows), "cached_reused": reused, "gemini": gemini_status(),
            "ai": avail}
    if not todo:
        return {**base, "status": "ok", "created": 0, "batches": 0, "tokens_in": 0, "tokens_out": 0,
                "message": ("No open questions remain after deterministic auto-resolution." if not open_rows else
                            "No new AI suggestions needed (all open questions already have cached suggestions).")}
    if not avail["available"]:
        return {**base, "status": "ai_not_configured", "created": 0, "batches": 0, "tokens_in": 0, "tokens_out": 0,
                "pending_without_suggestion": len(todo),
                "message": f"{avail['reason']}. No AI suggestions were generated; answer manually."}
    created = 0
    t_in = t_out = 0
    batches = 0
    errors: list[str] = []
    quota = False
    providers: set[str] = set()
    allowed = figma_locator_values(db, project_id)
    skipped_by_limit = 0
    cancelled = False
    for i in range(0, len(todo), BATCH_SIZE):
        if cancel_check is not None and cancel_check():
            cancelled = True
            break
        if max_batches is not None and batches + len(errors) >= max_batches:
            skipped_by_limit = len(todo) - i
            break
        chunk = todo[i : i + BATCH_SIZE]
        payload = [
            {"id": row.id, "question": row.question,
             "options": [{k: o[k] for k in ("label", "screen_id", "screen_code") if o.get(k) is not None}
                         for o in ev["options"] if isinstance(o, dict)],
             "screen": ev["screen"], "figma": ev["figma"], "dfd": ev["dfd"], "kb_rules": ev["kb_rules"],
             "previous_answers": ev["previous_answers"]}
            for row, ev, _ in chunk
        ]
        outcome = run_ai_task(
            db, project_id=project_id, module="qa_suggestions", task="qa_answer_batch", instruction=_PROMPT.replace("\n\nQUESTIONS:\n", ""),
            payload={"questions": payload}, schema=QaSuggestionBatchOut, allowed_locators=allowed, actor=actor, job_id=job_id,
        )
        if outcome.status == "quota_exhausted":
            errors.append(outcome.message)
            quota = True
            break
        if not outcome.ok:
            errors.append(outcome.message)
            if outcome.status in ("not_configured", "disabled", "blocked"):
                break
            continue
        batches += 1
        providers.add(f"{outcome.provider}:{outcome.model}")
        batch_id = uuid.uuid4().hex[:16]
        items = {int(s["id"]): s for s in (outcome.data or {}).get("suggestions") or []}
        n = max(len(chunk), 1)
        tin, tout = int(outcome.tokens_in or 0), int(outcome.tokens_out or 0)
        share_in, share_out = divmod(tin, n), divmod(tout, n)
        t_in += tin
        t_out += tout
        for j, (row, ev, key) in enumerate(chunk):
            item = items.get(row.id) or {}
            answer = str(item.get("answer") or "INSUFFICIENT_EVIDENCE").strip()
            sid = _match_screen(answer, item.get("screen_id"), ev["options"], screens)
            conf, basis = evidence_confidence(ev, answer, sid, item.get("model_confidence"))
            db.add(AiSuggestion(
                project_id=project_id, clarification_id=row.id, cache_key=key, status="pending",
                suggested_answer=answer, suggested_screen_id=sid, reasoning=str(item.get("reasoning") or "")[:4000],
                confidence=conf, confidence_basis_json=_dumps(basis), evidence_json=_dumps(ev), model=outcome.model,
                tokens_in=share_in[0] + (share_in[1] if j == 0 else 0), tokens_out=share_out[0] + (share_out[1] if j == 0 else 0),
                batch_id=batch_id, module="qa_suggestions", kind="qa_answer", target_type="clarification",
                target_ref=f"QA-{row.id:04d}", provider=outcome.provider, ai_request_id=outcome.request_id,
            ))
            created += 1
        db.commit()
    status = "quota_exhausted" if quota and created == 0 else ("ok" if not errors else "partial")
    if cancelled:
        status = "cancelled"
    return {**base, "status": status, "created": created, "batches": batches,
            "tokens_in": t_in, "tokens_out": t_out, "errors": errors, "providers": sorted(providers),
            "skipped_by_batch_limit": skipped_by_limit,
            "message": f"Generated {created} AI suggestion(s) in {batches} batch(es) via {', '.join(sorted(providers)) or 'no provider'}; QA approval required."}


def decide_suggestion(
    db: Session,
    project_id: int,
    suggestion_id: int,
    *,
    action: str,
    answer: str | None = None,
    screen_id: int | None = None,
    actor: str = "qa",
) -> dict[str, Any]:
    from app.services.qa_clarifications import _append_history, answer_clarification

    s = db.get(AiSuggestion, suggestion_id)
    if s is None or s.project_id != project_id:
        raise LookupError("AI suggestion not found")
    if s.clarification_id is None:
        from app.services.ai.modules import decide_module_suggestion

        return decide_module_suggestion(db, project_id, suggestion_id, action=action,
                                        payload={"answer": answer} if action == "edit" else None, actor=actor)
    if s.status != "pending":
        raise ValueError(f"Suggestion already {s.status}")
    row = db.get(QAClarification, s.clarification_id)
    if action == "reject":
        s.status, s.decided_by, s.decided_at = "rejected", actor, _utcnow()
        if row is not None:
            _append_history(row, "ai_suggestion_rejected", actor, (s.suggested_answer or "")[:200])
        db.commit()
        return {"suggestion_id": s.id, "status": s.status}
    if action not in ("accept", "edit"):
        raise ValueError("action must be accept, edit or reject")
    final = (answer if action == "edit" else s.suggested_answer) or ""
    if not final.strip() or final.strip().upper() == "INSUFFICIENT_EVIDENCE":
        raise ValueError("Provide an answer (the AI reported insufficient evidence).")
    sid = screen_id if action == "edit" else s.suggested_screen_id
    meta: dict[str, Any] = {"resolution_source": "Manual QA Approval", "ai_assisted": True, "ai_suggestion_id": s.id,
                            "ai_decision": "accepted" if action == "accept" else "edited"}
    if sid is not None:
        meta["to_screen_id"] = int(sid)
    out = answer_clarification(db, project_id, s.clarification_id, answer=final.strip(), answer_meta=meta, approve=True, actor=actor)
    if out.get("status") != "approved":
        return {"suggestion_id": s.id, "status": s.status, "clarification": out}
    s.status = "accepted" if action == "accept" else "edited"
    s.final_answer = final.strip()
    s.decided_by, s.decided_at = actor, _utcnow()
    db.commit()
    return {"suggestion_id": s.id, "status": s.status, "clarification": out}
