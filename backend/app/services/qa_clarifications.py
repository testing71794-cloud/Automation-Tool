"""Mandatory QA Clarification Workflow service.

Never assumes undocumented navigation, swipe directions, business logic, input validation,
locator conflicts, or hardware requirements. Persists structured clarification records,
auto-generates deduplicated questions from unresolved Figma/nav/locator gaps, and propagates
approved QA resolutions back into NavFlow and impacted regeneration tracking.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Element, GeneratedScript, Locator, NavFlow, QAClarification, Screen, TestCase
from app.services.dashboard_cache import invalidate_dashboard_cache
from app.services.locator_management import detect_locator_conflicts, discover_missing_locators
from app.services.nav_flows import build_nav_flow_graph, clarify_nav_flow


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _dumps(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False, default=str)


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def _append_history(row: QAClarification, action: str, actor: str, detail: str | None = None) -> None:
    hist = _loads(row.history_json, [])
    if not isinstance(hist, list):
        hist = []
    hist.append(
        {
            "ts": _utcnow().isoformat(),
            "action": action,
            "actor": actor,
            "detail": detail or "",
        }
    )
    row.history_json = _dumps(hist)


def serialize_clarification(row: QAClarification, screen_name: str | None = None) -> dict[str, Any]:
    answer_meta = _loads(row.answer_meta_json, {})
    return {
        "id": row.id,
        "question_id": f"QA-{row.id:04d}",
        "project_id": row.project_id,
        "question_key": row.question_key,
        "module": row.module,
        "screen_id": row.screen_id,
        "screen_name": screen_name,
        "figma_node_id": row.figma_node_id,
        "requirement_ref": row.requirement_ref,
        "category": row.category,
        "question": row.question,
        "reason": row.reason,
        "evidence": _loads(row.evidence_json, {}),
        "options": _loads(row.options_json, []),
        "assigned_to": row.assigned_to,
        "priority": row.priority,
        "status": row.status,
        "answer": row.answer,
        "answer_meta": answer_meta,
        "resolution_source": answer_meta.get("resolution_source") if isinstance(answer_meta, dict) else None,
        "revalidation_required": bool(answer_meta.get("revalidation_required")) if isinstance(answer_meta, dict) else False,
        "approved_by": row.approved_by,
        "approved_at": row.approved_at.isoformat() if row.approved_at else None,
        "impacted": _loads(row.impacted_json, {"nav_flow_ids": [], "case_ids": [], "script_ids": []}),
        "history": _loads(row.history_json, []),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def sync_qa_clarifications(db: Session, project_id: int) -> dict[str, Any]:
    """Deterministically discover unresolved navigation, swipe direction, missing/duplicate locator,
    and screen-behavior ambiguities and upsert open clarification questions without overwriting
    existing answered/approved records.
    """
    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    screen_options = [
        {"label": s.name, "value": str(s.id), "screen_id": s.id, "screen_code": s.screen_code}
        for s in sorted(screens.values(), key=lambda x: (x.name or "").lower())
    ]
    cases_by_screen: dict[int, list[str]] = {}
    for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all():
        if tc.screen_id is not None:
            cases_by_screen.setdefault(tc.screen_id, []).append(tc.case_id)
    scripts_by_case: dict[str, list[int]] = {}
    for sc in db.scalars(select(GeneratedScript).where(GeneratedScript.project_id == project_id)).all():
        scripts_by_case.setdefault(sc.case_id, []).append(sc.id)

    existing_rows = {
        r.question_key: r
        for r in db.scalars(select(QAClarification).where(QAClarification.project_id == project_id)).all()
    }
    created = 0
    updated = 0

    def _upsert(
        key: str,
        *,
        category: str,
        question: str,
        reason: str,
        screen_id: int | None = None,
        figma_node_id: str | None = None,
        module: str | None = None,
        requirement_ref: str | None = None,
        evidence: dict[str, Any] | None = None,
        options: list[dict[str, Any]] | None = None,
        priority: str = "high",
        nav_flow_ids: list[int] | None = None,
        case_ids: list[str] | None = None,
    ) -> None:
        nonlocal created, updated
        cids = list(case_ids or [])
        if not cids and screen_id is not None:
            cids = list(cases_by_screen.get(screen_id, []))
        sids: list[int] = []
        for cid in cids:
            sids.extend(scripts_by_case.get(cid, []))
        impacted = {
            "nav_flow_ids": sorted(set(nav_flow_ids or [])),
            "case_ids": sorted(set(cids)),
            "script_ids": sorted(set(sids)),
        }
        existing = existing_rows.get(key)
        if existing:
            # Preserve QA answers & approvals; only refresh impacted/evidence metadata if still open
            if existing.status == "open":
                existing.evidence_json = _dumps(evidence or {})
                existing.options_json = _dumps(options or [])
                existing.impacted_json = _dumps(impacted)
                updated += 1
            return
        row = QAClarification(
            project_id=project_id,
            question_key=key,
            module=module or (screens[screen_id].name if screen_id in screens else None),
            screen_id=screen_id,
            figma_node_id=figma_node_id,
            requirement_ref=requirement_ref,
            category=category,
            question=question,
            reason=reason,
            evidence_json=_dumps(evidence or {}),
            options_json=_dumps(options or []),
            priority=priority,
            status="open",
            impacted_json=_dumps(impacted),
        )
        _append_history(row, "created", "system", "Auto-detected from Figma/Navigation/Locator audit")
        db.add(row)
        existing_rows[key] = row
        created += 1

    # 1. Unresolved navigation flows
    graph = build_nav_flow_graph(db, project_id)
    for item in graph.get("unresolved_connections") or []:
        fid = item.get("id")
        from_sid = item.get("from_screen_id")
        from_name = screens[from_sid].name if from_sid in screens else "Unknown screen"
        loc_id = item.get("locator_id") or item.get("flow_key")
        kind = str(item.get("kind") or "unresolved")
        is_gesture = "swipe" in str(loc_id).lower() or "drag" in str(loc_id).lower() or "gesture" in kind.lower()
        q_text = (
            f"On '{from_name}', what is the confirmed destination screen and required swipe direction for '{loc_id}'?"
            if is_gesture
            else f"On '{from_name}', what is the confirmed destination screen after activating '{loc_id}'?"
        )
        _upsert(
            f"nav:unresolved:{item.get('flow_key')}",
            category="navigation",
            question=q_text,
            reason=item.get("message") or "Figma/DFD lacks an explicit resolved destination for this trigger.",
            screen_id=from_sid,
            figma_node_id=screens[from_sid].figma_node_id if from_sid in screens else None,
            requirement_ref=item.get("flow_key"),
            evidence={"flow_id": fid, "flow_key": item.get("flow_key"), "kind": kind, "locator_id": loc_id},
            options=screen_options[:25],
            priority="high",
            nav_flow_ids=[int(fid)] if fid is not None else [],
        )

    # 2. Locator conflicts
    conflicts = detect_locator_conflicts(db, project_id, platform="android")
    for c in conflicts.get("conflicts") or []:
        cid = c.get("conflict_id")
        locs = c.get("locators") or []
        opts = [
            {"label": f"#{l['id']} [{l['tier']}] {l['strategy']}={l['value']}", "value": str(l["id"])}
            for l in locs
        ]
        _upsert(
            f"locator:conflict:{cid}",
            category="locator",
            question=f"Which locator is authoritative for conflicting mapping '{cid}'?",
            reason=c.get("message") or "Duplicate or conflicting locators exist for the same key.",
            evidence=c,
            options=opts,
            priority="high",
        )

    # 3. Missing identifiers on interactive elements (grouped per screen to avoid noise)
    missing = discover_missing_locators(db, project_id, platform="android")
    missing_by_screen: dict[int, list[dict[str, Any]]] = {}
    for m in missing.get("missing_elements") or []:
        sid = m.get("screen_id")
        if sid is not None:
            missing_by_screen.setdefault(int(sid), []).append(m)
    for sid, els in missing_by_screen.items():
        sname = screens[sid].name if sid in screens else f"Screen #{sid}"
        sample_names = ", ".join(str(e.get("element_name") or e.get("element_key")) for e in els[:5])
        _upsert(
            f"locator:missing_screen:{sid}",
            category="locator",
            question=f"On '{sname}', {len(els)} element(s) lack TestID/accessibility IDs ({sample_names}). Which elements are testable vs decorative, and what are their app locators?",
            reason="Figma node IDs cannot be used as verified Appium locators.",
            screen_id=sid,
            figma_node_id=screens[sid].figma_node_id if sid in screens else None,
            evidence={"missing_count": len(els), "elements": els[:10]},
            options=[
                {"label": "Provide accessibility IDs for testable controls", "value": "provide_locators"},
                {"label": "Mark remaining unlabelled layers as decorative", "value": "mark_decorative"},
            ],
            priority="medium",
        )

    # 4. Splash / onboarding / auth behavior questions when matching screens exist
    for s in screens.values():
        low = (s.name or "").lower()
        if "splash" in low:
            _upsert(
                f"behavior:splash:{s.id}",
                category="business_logic",
                question=f"How long does '{s.name}' remain visible, and what is the exact next screen after automatic transition?",
                reason="Transient splash timing and destination must be QA-confirmed for clean-state launch observation.",
                screen_id=s.id,
                figma_node_id=s.figma_node_id,
                evidence={"screen_name": s.name},
                options=screen_options[:10],
                priority="medium",
            )
        elif "onboarding" in low and ("1" in low or "page" not in low):
            _upsert(
                f"behavior:onboarding:{s.id}",
                category="navigation",
                question=f"On '{s.name}', does onboarding advance via swipe, Next button tap, or both? If swipe, confirm exact swipe direction.",
                reason="Generic drag/swipe regions require explicit QA confirmation of direction and trigger.",
                screen_id=s.id,
                figma_node_id=s.figma_node_id,
                evidence={"screen_name": s.name},
                options=[
                    {"label": "Button tap (Next)", "value": "button_tap"},
                    {"label": "Swipe left to advance", "value": "swipe_left"},
                    {"label": "Both swipe left and Next button tap", "value": "both_swipe_left_and_tap"},
                ],
                priority="medium",
            )

    # 5. NAV-PATH-001 launch screen: every case starts from it, so it must always be askable
    from app.services.navigation_completeness import (
        LAUNCH_SCREEN_QUESTION_KEY,
        build_nav_path_context,
        ensure_launch_screen_clarification,
    )

    had_launch_question = LAUNCH_SCREEN_QUESTION_KEY in existing_rows
    launch_row = ensure_launch_screen_clarification(db, build_nav_path_context(db, project_id))
    if launch_row is not None and not had_launch_question:
        existing_rows[LAUNCH_SCREEN_QUESTION_KEY] = launch_row
        created += 1

    db.commit()

    # Apply permanent Approved Knowledge Base Rule automatically so error/unsuccessful
    # navigation scenarios are resolved without asking QA again across any project.
    from app.services.nav_error_kb_rule import apply_kb_error_navigation_rule

    kb_summary = apply_kb_error_navigation_rule(db, project_id, regenerate_impacted=False)

    invalidate_dashboard_cache(project_id)
    total_open = (
        db.query(QAClarification)
        .filter(QAClarification.project_id == project_id, QAClarification.status == "open")
        .count()
    )
    return {
        "project_id": project_id,
        "created": created,
        "updated": updated,
        "auto_resolved_by_kb_rule": kb_summary.get("resolved_clarification_count", 0),
        "open_count": total_open,
        "total": len(existing_rows),
    }


def list_clarifications(
    db: Session,
    project_id: int,
    *,
    status: str | None = None,
    category: str | None = None,
    priority: str | None = None,
    q: str | None = None,
    resolution_source: str | None = None,
    screen_id: int | None = None,
    module: str | None = None,
) -> dict[str, Any]:
    screens = {s.id: s.name for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    stmt = select(QAClarification).where(QAClarification.project_id == project_id)
    if status:
        stmt = stmt.where(QAClarification.status == status)
    if category:
        stmt = stmt.where(QAClarification.category == category)
    if priority:
        stmt = stmt.where(QAClarification.priority == priority)
    if screen_id is not None:
        stmt = stmt.where(QAClarification.screen_id == screen_id)
    if module:
        stmt = stmt.where(QAClarification.module == module)
    rows = list(db.scalars(stmt.order_by(QAClarification.status, QAClarification.id)).all())
    if resolution_source:
        rows = [r for r in rows if (_loads(r.answer_meta_json, {}).get("resolution_source") or "") == resolution_source]
    if q and q.strip():
        needle = q.strip().lower()
        rows = [
            r
            for r in rows
            if needle in (r.question or "").lower()
            or needle in (r.module or "").lower()
            or needle in (r.answer or "").lower()
            or needle in (r.question_key or "").lower()
        ]
    all_rows = list(db.scalars(select(QAClarification).where(QAClarification.project_id == project_id)).all())
    by_status: dict[str, int] = {}
    for r in all_rows:
        by_status[r.status] = by_status.get(r.status, 0) + 1
    return {
        "project_id": project_id,
        "total": len(rows),
        "summary": {
            "total": len(all_rows),
            "open": by_status.get("open", 0),
            "answered": by_status.get("answered", 0),
            "approved": by_status.get("approved", 0),
            "dismissed": by_status.get("dismissed", 0),
        },
        "items": [serialize_clarification(r, screens.get(r.screen_id) if r.screen_id else None) for r in rows],
    }


def create_clarification(
    db: Session,
    project_id: int,
    *,
    question: str,
    category: str = "business_logic",
    reason: str | None = None,
    module: str | None = None,
    screen_id: int | None = None,
    figma_node_id: str | None = None,
    requirement_ref: str | None = None,
    priority: str = "medium",
    assigned_to: str | None = None,
    options: list[dict[str, Any]] | None = None,
    actor: str = "qa",
) -> dict[str, Any]:
    key = f"manual:{category}:{int(_utcnow().timestamp() * 1000)}"
    row = QAClarification(
        project_id=project_id,
        question_key=key,
        module=module,
        screen_id=screen_id,
        figma_node_id=figma_node_id,
        requirement_ref=requirement_ref,
        category=category,
        question=question.strip(),
        reason=reason,
        options_json=_dumps(options or []),
        assigned_to=assigned_to,
        priority=priority,
        status="open",
        impacted_json=_dumps({"nav_flow_ids": [], "case_ids": [], "script_ids": []}),
    )
    _append_history(row, "created", actor, "Created manually in portal")
    db.add(row)
    db.commit()
    db.refresh(row)
    invalidate_dashboard_cache(project_id)
    screen = db.get(Screen, row.screen_id) if row.screen_id else None
    return serialize_clarification(row, screen.name if screen else None)


def answer_clarification(
    db: Session,
    project_id: int,
    clarification_id: int,
    *,
    answer: str,
    answer_meta: dict[str, Any] | None = None,
    approve: bool = False,
    actor: str = "qa",
) -> dict[str, Any]:
    row = db.scalar(
        select(QAClarification).where(QAClarification.project_id == project_id, QAClarification.id == clarification_id)
    )
    if not row:
        raise LookupError("Clarification not found")
    from app.services.navigation_completeness import LAUNCH_SCREEN_QUESTION_KEY

    row.answer = answer.strip()
    if answer_meta is not None:
        row.answer_meta_json = _dumps(answer_meta)
    meta = _loads(row.answer_meta_json, {})
    ev = _loads(row.evidence_json, {})
    flow_id = ev.get("flow_id")
    needs_screen = row.category == "navigation" and (flow_id is not None or row.question_key == LAUNCH_SCREEN_QUESTION_KEY)

    dest_sid = meta.get("to_screen_id")
    if dest_sid is None and row.answer.isdigit():
        dest_sid = int(row.answer)
    if dest_sid is None and needs_screen:
        low = row.answer.lower()
        labelled = [o.get("screen_id") for o in _loads(row.options_json, []) if isinstance(o, dict) and o.get("screen_id") is not None and str(o.get("label") or "").strip().lower() == low]
        named = [s.id for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all() if (s.name or "").strip().lower() == low]
        candidates = labelled or named
        dest_sid = candidates[0] if len(candidates) == 1 else None
    src_sid = row.screen_id or meta.get("from_screen_id")

    # An approved navigation answer must actually resolve navigation; otherwise keep it answered and say why.
    propagation: dict[str, Any] = {"status": "not_applicable", "message": None}
    if approve and needs_screen:
        if dest_sid is None:
            propagation = {"status": "failed", "message": "Pick the destination screen from Supported Options (free-text answer did not match exactly one screen)."}
        elif flow_id is None:
            dest_screen = db.get(Screen, int(dest_sid))
            if dest_screen is None or dest_screen.project_id != project_id:
                propagation = {"status": "failed", "message": f"Screen {dest_sid} is not part of this project."}
            else:
                propagation = {"status": "applied", "message": "Launch screen confirmed for NAV-PATH-001."}
        elif src_sid is None:
            propagation = {"status": "failed", "message": "This connection has no source screen in Figma — select the source screen before approving."}
        else:
            try:
                edge = clarify_nav_flow(
                    db,
                    project_id,
                    flow_id=int(flow_id),
                    to_screen_id=int(dest_sid),
                    from_screen_id=int(src_sid),
                    trigger_locator=ev.get("locator_id"),
                    allow_same_screen=int(dest_sid) == int(src_sid),
                    user=actor,
                )
                propagation = {"status": "applied", "message": f"Navigation flow updated ({edge.flow_key})."}
            except (LookupError, ValueError) as exc:
                propagation = {"status": "failed", "message": str(exc)}

    approved = approve and propagation["status"] != "failed"
    if dest_sid is not None and needs_screen:
        meta["to_screen_id"] = int(dest_sid)
        if src_sid is not None and row.screen_id is None:
            meta["from_screen_id"] = int(src_sid)
        row.answer_meta_json = _dumps(meta)
    row.status = "approved" if approved else "answered"
    if approved:
        row.approved_by = actor
        row.approved_at = _utcnow()
    detail = row.answer[:240]
    if propagation["status"] == "failed":
        detail = f"{detail} — not approved: {propagation['message']}"
    _append_history(row, "approved" if approved else "answered", actor, detail)
    if approved:
        from app.services.kb_lifecycle import record_qa_answer_knowledge

        meta = _loads(row.answer_meta_json, {})
        meta.setdefault("resolution_source", "Manual QA Approval")
        meta.pop("revalidation_required", None)
        meta.pop("revalidation_reasons", None)
        row.answer_meta_json = _dumps(meta)
        record_qa_answer_knowledge(db, row, actor=actor)

    db.commit()
    db.refresh(row)
    invalidate_dashboard_cache(project_id)
    screen = db.get(Screen, row.screen_id) if row.screen_id else None
    out = serialize_clarification(row, screen.name if screen else None)
    out["propagation"] = propagation
    return out


def update_clarification_state(
    db: Session,
    project_id: int,
    clarification_id: int,
    *,
    action: str,
    assigned_to: str | None = None,
    priority: str | None = None,
    actor: str = "qa",
) -> dict[str, Any]:
    row = db.scalar(
        select(QAClarification).where(QAClarification.project_id == project_id, QAClarification.id == clarification_id)
    )
    if not row:
        raise LookupError("Clarification not found")
    if action == "approve":
        if not (row.answer or "").strip():
            raise ValueError("Cannot approve a clarification without an answer")
        return answer_clarification(
            db,
            project_id,
            clarification_id,
            answer=row.answer or "",
            answer_meta=_loads(row.answer_meta_json, {}),
            approve=True,
            actor=actor,
        )
    if action == "reopen":
        row.status = "open"
        row.approved_by = None
        row.approved_at = None
        _append_history(row, "reopened", actor, "Reopened for further QA review")
    elif action == "assign":
        row.assigned_to = (assigned_to or "").strip() or None
        if priority:
            row.priority = priority
        _append_history(row, "assigned", actor, f"Assigned to {row.assigned_to or 'unassigned'}")
    elif action == "dismiss":
        row.status = "dismissed"
        _append_history(row, "dismissed", actor, "Dismissed as not applicable")
    db.commit()
    db.refresh(row)
    invalidate_dashboard_cache(project_id)
    screen = db.get(Screen, row.screen_id) if row.screen_id else None
    return serialize_clarification(row, screen.name if screen else None)


def resolve_selected_clarifications(
    db: Session,
    project_id: int,
    *,
    ids: list[int],
    actor: str = "qa",
) -> dict[str, Any]:
    approved = 0
    skipped = 0
    not_approved: list[dict[str, Any]] = []
    for cid in ids:
        row = db.scalar(
            select(QAClarification).where(QAClarification.project_id == project_id, QAClarification.id == cid)
        )
        if not row or not (row.answer or "").strip():
            skipped += 1
            continue
        out = answer_clarification(
            db,
            project_id,
            cid,
            answer=row.answer or "",
            answer_meta=_loads(row.answer_meta_json, {}),
            approve=True,
            actor=actor,
        )
        if out["status"] == "approved":
            approved += 1
        else:
            not_approved.append({"question_id": out["question_id"], "reason": out["propagation"]["message"]})
    return {"approved": approved, "skipped_unanswered": skipped, "not_approved": not_approved}


def export_clarifications_csv(db: Session, project_id: int) -> str:
    data = list_clarifications(db, project_id)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Question ID",
            "Category",
            "Priority",
            "Status",
            "Module / Screen",
            "Figma Node",
            "Question",
            "Reason",
            "Assigned To",
            "QA Answer",
            "Resolution Source",
            "Approved By",
            "Approved At",
        ]
    )
    for item in data["items"]:
        writer.writerow(
            [
                item["question_id"],
                item["category"],
                item["priority"],
                item["status"],
                item["screen_name"] or item["module"] or "",
                item["figma_node_id"] or "",
                item["question"],
                item["reason"] or "",
                item["assigned_to"] or "",
                item["answer"] or "",
                item.get("resolution_source") or "",
                item["approved_by"] or "",
                item["approved_at"] or "",
            ]
        )
    return buf.getvalue()
