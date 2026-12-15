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


BLOCKED_FIGMA_NO_TEST_IDS = "figma_no_test_ids"
BLOCKED_FIGMA_MISSING_SOME_TEST_IDS = "figma_missing_some_test_ids"

AI_DRAFT_SOURCE = "AI-drafted (Cursor agent) — pending QA approval"
DRAFT_CONFIDENCES = ("high", "medium", "low")
NOT_A_SCREEN_ANSWERS = {"not_a_screen", "not a figma screen"}


def figma_locator_screen_ids(db: Session, project_id: int) -> set[int]:
    """Screens with at least one Figma-provenance locator (Figma TestID / accessibility ID)."""
    from app.services.developer_locators import SOURCE as DEVELOPER_SOURCE
    from app.services.device_capture import SOURCE as DEVICE_SOURCE
    from app.services.figma_locator_sync import FIGMA_PROVENANCE_SOURCES

    return {
        int(sid)
        for sid, src, node in db.execute(
            select(Locator.screen_id, Locator.source, Locator.figma_element_node_id).where(
                Locator.project_id == project_id, Locator.screen_id.is_not(None)
            )
        ).all()
        if src in FIGMA_PROVENANCE_SOURCES or (node and src not in {DEVELOPER_SOURCE, DEVICE_SOURCE})
    }


def locator_block_evidence(screen_has_figma_locators: bool) -> dict[str, Any]:
    """Queue category for missing-locator questions; locators only ever come from Figma."""
    if screen_has_figma_locators:
        return {"blocked_category": BLOCKED_FIGMA_MISSING_SOME_TEST_IDS,
                "blocked_label": "blocked: some elements have no Figma test IDs"}
    return {
        "blocked_category": BLOCKED_FIGMA_NO_TEST_IDS,
        "blocked_label": "blocked: Figma has no test IDs",
        "recommended_path": "Add tid:/accessibility IDs to these layers in Figma, then refetch or re-import the Figma file.",
    }


def _evidence_dict(row: QAClarification) -> dict[str, Any]:
    ev = _loads(row.evidence_json, {})
    return ev if isinstance(ev, dict) else {}


def compute_clarification_impact(
    db: Session,
    project_id: int,
    *,
    screen_id: int | None = None,
    question_key: str | None = None,
    evidence: dict[str, Any] | None = None,
    existing_impacted: dict[str, Any] | None = None,
) -> dict[str, list[Any]]:
    """Deterministically resolve impacted nav_flow_ids, case_ids, and script_ids for a clarification."""
    from app.services.universal_tc_rules import canonical_logical_form_key, is_active_case

    ev = evidence if isinstance(evidence, dict) else {}
    cur = existing_impacted if isinstance(existing_impacted, dict) else {}
    # Evidence-interpreter questions describe a possible scenario gap, not every action
    # on the screen. Only their explicit case/flow/script references are blocking links.
    # Screen-wide expansion here used to make optional questions block unrelated cases.
    if (question_key or "").startswith("scenario-evidence-qa:"):
        nav_ids = {
            int(x) for x in (ev.get("nav_flow_ids") or [])
            if str(x).isdigit()
        }
        if ev.get("flow_id") is not None and str(ev["flow_id"]).isdigit():
            nav_ids.add(int(ev["flow_id"]))
        case_ids = {str(x) for x in (ev.get("case_ids") or []) if x}
        if ev.get("conflicting_case_id"):
            case_ids.add(str(ev["conflicting_case_id"]))
        explicit_scripts = set(ev.get("script_ids") or [])
        # Validate every referenced artifact against this project before returning links.
        owned_flows = set(db.scalars(select(NavFlow.id).where(
            NavFlow.project_id == project_id, NavFlow.id.in_(nav_ids)
        )).all()) if nav_ids else set()
        owned_cases = set(db.scalars(select(TestCase.case_id).where(
            TestCase.project_id == project_id, TestCase.case_id.in_(case_ids)
        )).all()) if case_ids else set()
        owned_scripts = set(db.scalars(select(GeneratedScript.id).where(
            GeneratedScript.project_id == project_id,
            GeneratedScript.id.in_(explicit_scripts),
        )).all()) if explicit_scripts else set()
        return {
            "nav_flow_ids": sorted(owned_flows),
            "case_ids": sorted(owned_cases),
            "script_ids": sorted(owned_scripts),
        }
    nav_ids: set[int] = {int(x) for x in (cur.get("nav_flow_ids") or []) if str(x).isdigit()}
    case_ids: set[str] = {str(x) for x in (cur.get("case_ids") or []) if x}
    script_ids: set[Any] = set(cur.get("script_ids") or [])

    if ev.get("flow_id") is not None and str(ev.get("flow_id")).isdigit():
        nav_ids.add(int(ev["flow_id"]))
    if ev.get("conflicting_case_id"):
        case_ids.add(str(ev["conflicting_case_id"]))
    for cid in ev.get("case_ids") or []:
        if cid:
            case_ids.add(str(cid))

    active_cases = [
        tc
        for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all()
        if is_active_case(tc)
    ]
    target_screen_ids: set[int] = set()
    if screen_id is not None:
        target_screen_ids.add(int(screen_id))
    sc_code = str(ev.get("screen_code") or "").strip()
    if sc_code:
        for sc in db.scalars(
            select(Screen).where(Screen.project_id == project_id, Screen.removed_at.is_(None))
        ).all():
            if sc.screen_code == sc_code or str(sc.screen_code or "").startswith(f"{sc_code}__"):
                target_screen_ids.add(sc.id)

    loc_key = str(ev.get("locator_key") or "").strip().lower()
    if target_screen_ids:
        screen_objs = {
            s.id: s
            for s in db.scalars(
                select(Screen).where(Screen.project_id == project_id, Screen.id.in_(target_screen_ids))
            ).all()
        }
        form_keys = {canonical_logical_form_key(s) for s in screen_objs.values()}
        sibling_ids: set[int] = set()
        if form_keys:
            for sc in db.scalars(
                select(Screen).where(Screen.project_id == project_id, Screen.removed_at.is_(None))
            ).all():
                if canonical_logical_form_key(sc) in form_keys:
                    sibling_ids.add(sc.id)
        for tc in active_cases:
            if tc.screen_id in target_screen_ids:
                case_ids.add(tc.case_id)
            elif loc_key and tc.screen_id in sibling_ids and loc_key in (tc.test_data or "").lower():
                case_ids.add(tc.case_id)
            elif ev.get("scenario_expected_screens") and tc.screen_id in sibling_ids and (tc.test_type or "").lower() in {"positive", "functional"}:
                case_ids.add(tc.case_id)

        for nf in db.scalars(select(NavFlow).where(NavFlow.project_id == project_id)).all():
            if nf.from_screen_id in target_screen_ids or nf.to_screen_id in target_screen_ids:
                if nf.screen_removed is not True:
                    nav_ids.add(nf.id)

    if case_ids:
        for sc_row in db.scalars(
            select(GeneratedScript).where(
                GeneratedScript.project_id == project_id,
                GeneratedScript.case_id.in_(case_ids),
            )
        ).all():
            script_ids.add(sc_row.id)
        if not script_ids:
            # Include active scripted case markers when DB rows haven't been synced yet.
            for tc in active_cases:
                if tc.case_id in case_ids and tc.has_script:
                    script_ids.add(tc.case_id)

    return {
        "nav_flow_ids": sorted(nav_ids),
        "case_ids": sorted(case_ids),
        "script_ids": sorted(script_ids, key=str),
    }


def reconcile_clarification_impacts(
    db: Session, project_id: int, *, clarification_ids: list[int] | None = None
) -> int:
    """Recompute non-empty impacted_json links for open & approved clarifications."""
    stmt = select(QAClarification).where(
        QAClarification.project_id == project_id,
        QAClarification.status.in_(("open", "answered", "approved", "dismissed")),
    )
    if clarification_ids is not None:
        if not clarification_ids:
            return 0
        stmt = stmt.where(QAClarification.id.in_(clarification_ids))
    rows = list(db.scalars(stmt).all())
    updated = 0
    for row in rows:
        ev = _evidence_dict(row)
        cur = _loads(row.impacted_json, {"nav_flow_ids": [], "case_ids": [], "script_ids": []})
        if not isinstance(cur, dict):
            cur = {"nav_flow_ids": [], "case_ids": [], "script_ids": []}
        comp = compute_clarification_impact(
            db,
            project_id,
            screen_id=row.screen_id,
            question_key=row.question_key,
            evidence=ev,
            existing_impacted=cur,
        )
        if comp != cur:
            if (row.question_key or "").startswith("scenario-evidence-qa:"):
                meta = _loads(row.answer_meta_json, {})
                history = meta.setdefault("impact_link_history", [])
                if not isinstance(history, list):
                    history = []
                    meta["impact_link_history"] = history
                if not history or not isinstance(history[-1], dict) or history[-1].get("previous") != cur:
                    history.append({"updated_at": _utcnow().isoformat(), "previous": cur})
                row.answer_meta_json = _dumps(meta)
            row.impacted_json = _dumps(comp)
            updated += 1
    if updated:
        db.flush()
    return updated


def serialize_clarification(row: QAClarification, screen_name: str | None = None, *, db: Session | None = None) -> dict[str, Any]:
    answer_meta = _loads(row.answer_meta_json, {})
    ev = _evidence_dict(row)
    impacted = _loads(row.impacted_json, {"nav_flow_ids": [], "case_ids": [], "script_ids": []})
    if not isinstance(impacted, dict):
        impacted = {"nav_flow_ids": [], "case_ids": [], "script_ids": []}
    if (
        db is not None
        and not (impacted.get("nav_flow_ids") or impacted.get("case_ids") or impacted.get("script_ids"))
        and (row.screen_id is not None or ev.get("conflicting_case_id") or ev.get("flow_id") is not None)
    ):
        impacted = compute_clarification_impact(
            db,
            row.project_id,
            screen_id=row.screen_id,
            question_key=row.question_key,
            evidence=ev,
            existing_impacted=impacted,
        )
    nav_cnt = len(impacted.get("nav_flow_ids") or [])
    case_cnt = len(impacted.get("case_ids") or [])
    res_ev = answer_meta.get("resolution_evidence") if isinstance(answer_meta, dict) and isinstance(answer_meta.get("resolution_evidence"), dict) else {}
    classification = (
        res_ev.get("classification")
        or (answer_meta.get("classification") if isinstance(answer_meta, dict) else None)
    )
    confidence = res_ev.get("confidence") or (answer_meta.get("confidence") if isinstance(answer_meta, dict) else None)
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
        "classification": classification,
        "confidence": confidence,
        "ai_draft": answer_meta.get("ai_draft") if isinstance(answer_meta, dict) else None,
        "blocked_category": _evidence_dict(row).get("blocked_category"),
        "revalidation_required": bool(answer_meta.get("revalidation_required")) if isinstance(answer_meta, dict) else False,
        "approved_by": row.approved_by,
        "approved_at": row.approved_at.isoformat() if row.approved_at else None,
        "impacted": impacted,
        "affected_paths_count": nav_cnt + case_cnt,
        "history": _loads(row.history_json, []),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def sync_qa_clarifications(db: Session, project_id: int) -> dict[str, Any]:
    """Deterministically discover unresolved navigation, swipe direction, missing/duplicate locator,
    and screen-behavior ambiguities and upsert open clarification questions without overwriting
    existing answered/approved records.
    """
    # Filter out soft-removed Figma screens so obsolete screens never raise spurious questions.
    screens = {
        s.id: s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
        if s.removed_at is None
    }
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
                old_ev = _loads(existing.evidence_json, {})
                new_ev = dict(evidence or {})
                if isinstance(old_ev, dict) and "dfd_diagnosis" in old_ev:
                    new_ev["dfd_diagnosis"] = old_ev["dfd_diagnosis"]
                existing.evidence_json = _dumps(new_ev)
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

    # 1. Unresolved navigation flows (reconcile redundant visual routes first, never expose raw flow_keys)
    from app.services.nav_flows import reconcile_redundant_navigation_flows

    reconcile_redundant_navigation_flows(db, project_id)
    graph = build_nav_flow_graph(db, project_id)
    active_unresolved_keys: set[str] = set()
    for item in graph.get("unresolved_connections") or []:
        fid = item.get("id")
        fk = str(item.get("flow_key") or "")
        from_sid = item.get("from_screen_id")
        to_sid = item.get("to_screen_id")
        from_sc = screens.get(from_sid) if from_sid in screens else None
        to_sc = screens.get(to_sid) if to_sid in screens else None
        cand_screens = [
            {
                "screen_id": screens[int(c)].id,
                "screen_code": screens[int(c)].screen_code,
                "name": screens[int(c)].name,
                "figma_node_id": screens[int(c)].figma_node_id,
            }
            for c in (item.get("candidates") or [])
            if str(c).isdigit() and int(c) in screens
        ]
        raw_action = (
            item.get("action_label")
            or (
                item.get("locator_id")
                if item.get("locator_id") and not str(item.get("locator_id")).startswith("figma.nav.")
                else None
            )
            or item.get("connector_name")
        )
        has_action_ctx = bool(raw_action and str(raw_action).strip() and str(raw_action).strip().lower() != "this user action")
        has_screen_ctx = bool(from_sc or to_sc or cand_screens)
        # Never generate generic unactionable questions without source, destination, action, or connector context.
        if not has_screen_ctx and not has_action_ctx:
            continue
        if fk:
            active_unresolved_keys.add(f"nav:unresolved:{fk}")
        human_action = str(raw_action).strip() if has_action_ctx else str(item.get("trigger_type") or "navigation transition")
        kind = str(item.get("kind") or "unresolved")
        direction = item.get("direction")
        is_gesture = (
            "swipe" in str(human_action).lower()
            or "drag" in str(item.get("trigger_type") or "").lower()
            or "gesture" in kind.lower()
        )
        if from_sc and to_sc:
            q_text = (
                f"Confirm the transition from '{from_sc.name}' to '{to_sc.name}' when performing '{human_action}'"
                + (f" (direction: {direction})" if direction else "")
                + "."
            )
        elif from_sc:
            q_text = (
                f"On '{from_sc.name}', what is the intended destination screen and swipe direction for '{human_action}'?"
                if is_gesture
                else f"On '{from_sc.name}', where should the app navigate when the user activates '{human_action}'?"
            )
        elif to_sc:
            cand_txt = ", ".join(c["name"] for c in cand_screens[:4])
            q_text = (
                f"Which source screen navigates to '{to_sc.name}' via '{human_action}'?"
                + (f" Candidate source screens: {cand_txt}." if cand_txt else "")
            )
        else:
            cand_txt = ", ".join(c["name"] for c in cand_screens[:4])
            q_text = (
                f"Which source and destination screens correspond to the '{human_action}' transition?"
                + (f" Nearby screens: {cand_txt}." if cand_txt else "")
            )

        target_screen_id = from_sc.id if from_sc else (to_sc.id if to_sc else (cand_screens[0]["screen_id"] if cand_screens else None))
        target_node_id = (
            from_sc.figma_node_id
            if from_sc
            else (to_sc.figma_node_id if to_sc else (cand_screens[0]["figma_node_id"] if cand_screens else None))
        )
        _upsert(
            f"nav:unresolved:{fk}",
            category="navigation",
            question=q_text,
            reason=item.get("message") or "Figma prototype/visual connectors lack an unambiguous source or destination screen.",
            screen_id=target_screen_id,
            figma_node_id=target_node_id,
            requirement_ref=human_action,
            evidence={
                "flow_id": fid,
                "flow_key": fk,
                "kind": kind,
                "action_label": human_action,
                "direction": direction,
                "trigger_type": item.get("trigger_type"),
                "locator_id": item.get("locator_id"),
                "source_screen": (
                    {"screen_id": from_sc.id, "screen_code": from_sc.screen_code, "name": from_sc.name, "figma_node_id": from_sc.figma_node_id}
                    if from_sc
                    else None
                ),
                "destination_screen": (
                    {"screen_id": to_sc.id, "screen_code": to_sc.screen_code, "name": to_sc.name, "figma_node_id": to_sc.figma_node_id}
                    if to_sc
                    else None
                ),
                "candidate_screens": cand_screens,
                "specific_reason": item.get("message"),
            },
            options=screen_options[:25],
            priority="high",
            nav_flow_ids=[int(fid)] if fid is not None else [],
        )

    # Auto-dismiss stale non-approved technical clarifications whose unresolved nav flow is now resolved/superseded
    # (never touches already-approved QA clarifications).
    for qk, qrow in existing_rows.items():
        if not qk.startswith("nav:unresolved:"):
            continue
        if qrow.status in {"open", "answered"} and qk not in active_unresolved_keys:
            is_generic = qrow.screen_id is None and "this user action" in (qrow.question or "").lower()
            qrow.status = "dismissed"
            qrow.reason = (
                "Dismissed as invalid generic clarification: lacks identifiable source, destination, action, or connector context (unresolved navigation record retained)."
                if is_generic
                else "Automatically resolved: covered by an explicit resolved Figma prototype reaction or approved navigation edge."
            )
            _append_history(
                qrow,
                "auto_dismissed",
                "system",
                "Invalid generic navigation clarification dismissed; unresolved navigation record retained."
                if is_generic
                else "Underlying unresolved navigation flow is now deterministically covered by Figma/QA navigation evidence.",
            )
            updated += 1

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
    # 3. RULE 2: Ordinary missing UI verification locators must NOT generate unnecessary QA questions.
    # Critical missing action/functional/validation locators still fail closed via script readiness &
    # validation_oracles. Existing approved locator clarifications are preserved untouched.

    # 4. Splash / onboarding behavior questions ONLY when Figma lacks explicit AFTER_TIMEOUT / DRAG evidence
    resolved_edges = graph.get("edges") or []
    screens_with_auto_transition = {
        e.get("from_screen_id")
        for e in resolved_edges
        if str(e.get("trigger_type") or "").upper() == "AFTER_TIMEOUT"
    }
    screens_with_explicit_swipe = {
        e.get("from_screen_id")
        for e in resolved_edges
        if str(e.get("trigger_type") or "").upper() in {"DRAG", "ON_DRAG", "SWIPE", "ON_SWIPE"}
        or "swipe" in str(e.get("action") or "").lower()
    }
    for s in screens.values():
        low = (s.name or "").lower()
        if "splash" in low and s.id not in screens_with_auto_transition:
            _upsert(
                f"behavior:splash:{s.id}",
                category="business_logic",
                question=f"How long does '{s.name}' remain visible, and what is the exact next screen after automatic transition?",
                reason="Transient splash timing and destination must be QA-confirmed when Figma lacks an explicit AFTER_TIMEOUT edge.",
                screen_id=s.id,
                figma_node_id=s.figma_node_id,
                evidence={"screen_name": s.name},
                options=screen_options[:10],
                priority="medium",
            )
        elif "onboarding" in low and ("1" in low or "page" not in low) and s.id not in screens_with_explicit_swipe:
            _upsert(
                f"behavior:onboarding:{s.id}",
                category="navigation",
                question=f"On '{s.name}', does onboarding advance via swipe, Next button tap, or both? If swipe, confirm exact swipe direction.",
                reason="Generic drag/swipe regions require explicit QA confirmation of direction and trigger when Figma lacks directional reactions.",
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

    from app.services.validation_oracles import ensure_validation_oracle_clarifications

    val_oracle_res = ensure_validation_oracle_clarifications(db, project_id, platform="android")
    created += val_oracle_res.get("created_count", 0)
    updated += val_oracle_res.get("updated_count", 0)

    db.commit()

    # Deterministic automatic evidence reconciliation runs immediately (0 AI tokens):
    # applies Approved KB rules, Figma/DFD navigation evidence, and technical locator checks.
    from app.services.navigation_resolver import auto_resolve_clarifications

    auto_res = auto_resolve_clarifications(db, project_id, actor="system:sync-auto-resolver")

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
        "auto_resolved": auto_res.get("resolved", 0),
        "auto_resolved_by_source": auto_res.get("by_source", {}),
        "auto_resolved_by_kb_rule": (auto_res.get("by_source") or {}).get("Approved Knowledge Base Rule", 0),
        "open_count": total_open,
        "total": len(existing_rows),
        "ai_tokens_used": 0,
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
    blocked_category: str | None = None,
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
        if resolution_source == "__knowledge__":
            rows = [
                r
                for r in rows
                if (_loads(r.answer_meta_json, {}).get("resolution_source") or "")
                in {"Approved Knowledge Base Rule", "Previous QA Resolution", "Approved Project Requirement"}
            ]
        else:
            rows = [r for r in rows if (_loads(r.answer_meta_json, {}).get("resolution_source") or "") == resolution_source]
    if blocked_category:
        want_none = blocked_category == "none"
        rows = [r for r in rows if (_evidence_dict(r).get("blocked_category") or "none") == ("none" if want_none else blocked_category)]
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
    by_source: dict[str, int] = {}
    for r in all_rows:
        by_status[r.status] = by_status.get(r.status, 0) + 1
        src = _loads(r.answer_meta_json, {}).get("resolution_source")
        if isinstance(src, str) and src:
            by_source[src] = by_source.get(src, 0) + 1
    return {
        "project_id": project_id,
        "total": len(rows),
        "summary": {
            "total": len(all_rows),
            "open": by_status.get("open", 0),
            "answered": by_status.get("answered", 0),
            "approved": by_status.get("approved", 0),
            "dismissed": by_status.get("dismissed", 0),
            "by_source": by_source,
            "knowledge_resolved": (
                by_source.get("Approved Knowledge Base Rule", 0)
                + by_source.get("Previous QA Resolution", 0)
                + by_source.get("Approved Project Requirement", 0)
            ),
        },
        "items": [serialize_clarification(r, screens.get(r.screen_id) if r.screen_id else None, db=db) for r in rows],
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
    from app.services.dfd_navigation import MAPPING_QUESTION_PREFIX
    from app.services.navigation_completeness import (
        EDGE_ACTION_QUESTION_PREFIX,
        LAUNCH_SCREEN_QUESTION_KEY,
        UNREACHABLE_QUESTION_PREFIX,
    )

    new_answer = answer.strip()
    old_meta = _loads(row.answer_meta_json, {})
    incoming = {k: v for k, v in (answer_meta or {}).items() if v is not None}
    if (
        approve
        and row.status == "approved"
        and new_answer == (row.answer or "").strip()
        and all(old_meta.get(k) == v for k, v in incoming.items())
    ):
        # Re-approving the same answer is a no-op: keep source, evidence and history intact.
        screen = db.get(Screen, row.screen_id) if row.screen_id else None
        out = serialize_clarification(row, screen.name if screen else None)
        out["propagation"] = {
            "status": "unchanged",
            "message": f"Already approved (source: {old_meta.get('resolution_source') or 'Manual QA Approval'}) — nothing changed.",
        }
        return out
    if new_answer != (row.answer or "").strip():
        # A different answer invalidates everything derived from the previous one.
        for k in ("to_screen_id", "from_screen_id", "trigger_locator", "swipe_direction", "resolution_source",
                  "auto_resolved", "resolution_evidence", "knowledge_record_id"):
            old_meta.pop(k, None)
    row.answer = new_answer
    meta = {**old_meta, **incoming}
    if meta.get("resolution_source") and not incoming.get("resolution_source") and approve and row.status != "approved":
        meta.pop("resolution_source", None)
    row.answer_meta_json = _dumps(meta)
    ev = _loads(row.evidence_json, {})
    flow_id = ev.get("flow_id")
    key = row.question_key or ""
    is_nav_path_edge = key.startswith(UNREACHABLE_QUESTION_PREFIX) or key.startswith(EDGE_ACTION_QUESTION_PREFIX)
    needs_screen = row.category == "navigation" and not is_nav_path_edge and (
        flow_id is not None or key == LAUNCH_SCREEN_QUESTION_KEY
    )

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
    mapping_plan: dict[str, Any] | None = None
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
    elif approve and is_nav_path_edge:
        propagation = _apply_nav_path_answer(db, project_id, row, meta, actor)
    elif approve and key.startswith("tc-seq:order:"):
        propagation = {
            "status": "applied",
            "message": "Branch order saved for TC-SEQ-001 — use Test Cases → Apply Sequence to re-sequence the cases.",
        }
    elif approve and key.startswith("validation:"):
        propagation = {
            "status": "applied",
            "message": "Validation oracle approved — regenerate impacted scripts or run Validate/Reconcile Validation Oracles to unblock them.",
        }
    elif approve and key.startswith(MAPPING_QUESTION_PREFIX):
        mapping_plan, propagation = _plan_mapping_answer(db, project_id, row, meta)
        if mapping_plan and mapping_plan["screen_id"] is not None:
            meta["to_screen_id"] = mapping_plan["screen_id"]
    elif approve:
        propagation = {
            "status": "not_applicable",
            "message": "Saved as approved QA knowledge (reused by test generation); this question does not change a navigation flow.",
        }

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
        if meta.get("resolution_source") == AI_DRAFT_SOURCE:
            # The QA approver owns the decision; the AI draft stays as provenance only.
            meta["resolution_source"] = "Manual QA Approval"
        draft = meta.get("ai_draft")
        if isinstance(draft, dict):
            edited = str(draft.get("answer") or draft.get("suggested_answer") or "").strip() != row.answer
            meta["ai_draft"] = {**draft, "status": "edited_by_qa" if edited else "approved_by_qa", "decided_by": actor}
        meta.pop("revalidation_required", None)
        meta.pop("revalidation_reasons", None)
        row.answer_meta_json = _dumps(meta)
        record_qa_answer_knowledge(db, row, actor=actor)

    db.commit()
    revalidation: dict[str, Any] | None = None
    if approved and propagation.get("status") == "applied":
        from app.services.navigation_completeness import (
            EDGE_ACTION_QUESTION_PREFIX,
            LAUNCH_SCREEN_QUESTION_KEY,
            UNREACHABLE_QUESTION_PREFIX,
            apply_nav_path_rule,
        )
        from app.services.test_case_sequence import apply_sequence_rule

        if key.startswith((UNREACHABLE_QUESTION_PREFIX, EDGE_ACTION_QUESTION_PREFIX, LAUNCH_SCREEN_QUESTION_KEY)):
            try:
                nav_reval = apply_nav_path_rule(
                    db, project_id, correct=True, create_clarifications=False, actor=actor
                )
                seq_reval = apply_sequence_rule(
                    db, project_id, correct=True, create_clarifications=False, actor=actor
                )
                revalidation = {
                    "corrected_case_ids": nav_reval.get("corrected_case_ids") or [],
                    "nav_path_after": nav_reval.get("after"),
                    "sequence_after": seq_reval.get("after"),
                }
            except Exception:
                revalidation = None
    if approved and mapping_plan:
        from app.services.dfd_navigation import confirm_mapping

        try:
            confirm_mapping(db, project_id, mapping_plan["mapping_id"], screen_id=mapping_plan["screen_id"], actor=actor,
                            not_a_screen=mapping_plan["not_a_screen"])
        except (LookupError, ValueError) as exc:
            propagation = {"status": "failed", "message": f"Approved, but the DFD mapping could not be updated: {exc}"}
    db.refresh(row)
    invalidate_dashboard_cache(project_id)
    screen = db.get(Screen, row.screen_id) if row.screen_id else None
    out = serialize_clarification(row, screen.name if screen else None)
    out["propagation"] = propagation
    if revalidation is not None:
        out["revalidation"] = revalidation
    return out


def _plan_mapping_answer(
    db: Session, project_id: int, row: QAClarification, meta: dict[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Validate an approved DFD screen-mapping answer before it is confirmed on the DFD mapping row."""
    from app.models import DfdScreenMapping

    mapping_id = _evidence_dict(row).get("dfd_mapping_id")
    mapping = db.get(DfdScreenMapping, int(mapping_id)) if mapping_id is not None else None
    if mapping is None or mapping.project_id != project_id:
        return None, {"status": "failed", "message": "The DFD screen mapping for this question no longer exists — re-run the DFD comparison."}
    low = (row.answer or "").strip().lower()
    if meta.get("not_a_screen") or low in NOT_A_SCREEN_ANSWERS:
        plan = {"mapping_id": mapping.id, "screen_id": None, "not_a_screen": True}
        return plan, {"status": "applied", "message": f"DFD node '{mapping.dfd_screen_name}' marked as not a Figma screen; approved DFD re-applied."}
    sid = meta.get("to_screen_id")
    if sid is None and low.isdigit():
        sid = int(low)
    screen = db.get(Screen, int(sid)) if sid is not None else None
    if screen is None or screen.project_id != project_id:
        return None, {"status": "failed", "message": "Pick the Figma screen (screen id) this DFD node maps to, or 'not_a_screen'."}
    plan = {"mapping_id": mapping.id, "screen_id": screen.id, "not_a_screen": False}
    return plan, {"status": "applied", "message": f"DFD node '{mapping.dfd_screen_name}' mapped to '{screen.name}'; approved DFD re-applied."}


def record_analyst_draft(
    db: Session,
    project_id: int,
    clarification_id: int,
    *,
    answer: str,
    confidence: str,
    reasoning: str,
    evidence: list[str],
    answer_meta: dict[str, Any] | None = None,
    drafted_by: str = "AI-drafted (Cursor agent)",
    actor: str = "ai-draft:cursor-agent",
) -> dict[str, Any]:
    """Store an analyst/AI draft without approving it.

    High/medium drafts become 'answered' (pending approval, still blocking); low-confidence drafts stay
    'open' with the suggestion kept in answer_meta.ai_draft only, so they can never be bulk-approved.
    """
    if confidence not in DRAFT_CONFIDENCES:
        raise ValueError(f"confidence must be one of {DRAFT_CONFIDENCES}")
    row = db.scalar(
        select(QAClarification).where(QAClarification.project_id == project_id, QAClarification.id == clarification_id)
    )
    if not row:
        raise LookupError("Clarification not found")
    if row.status in ("approved", "dismissed"):
        raise ValueError(f"QA-{row.id:04d} is {row.status}; drafts never change decided questions")
    draft = {
        "drafted_by": drafted_by,
        "confidence": confidence,
        "reasoning": reasoning,
        "evidence": list(evidence),
        "status": "pending_qa",
        "drafted_at": _utcnow().isoformat(),
        "ai_tokens_used": 0,
    }
    extra = {k: v for k, v in (answer_meta or {}).items() if v is not None}
    if confidence == "low":
        meta = _loads(row.answer_meta_json, {})
        if not isinstance(meta, dict):
            meta = {}
        meta["ai_draft"] = {**draft, "suggested_answer": answer.strip(), "suggested_meta": extra,
                            "flag": "low confidence — QA must decide"}
        row.answer_meta_json = _dumps(meta)
        _append_history(row, "ai_draft_suggested", actor, f"[low confidence — QA must decide] {answer.strip()[:200]}")
        db.commit()
        db.refresh(row)
        invalidate_dashboard_cache(project_id)
        screen = db.get(Screen, row.screen_id) if row.screen_id else None
        return serialize_clarification(row, screen.name if screen else None)
    out = answer_clarification(
        db,
        project_id,
        clarification_id,
        answer=answer,
        answer_meta={**extra, "resolution_source": AI_DRAFT_SOURCE, "ai_draft": {**draft, "answer": answer.strip()}},
        approve=False,
        actor=actor,
    )
    row = db.get(QAClarification, clarification_id)
    _append_history(row, "ai_drafted", actor, f"{confidence} confidence — pending QA approval")
    db.commit()
    out["history"] = _loads(row.history_json, [])
    return out


def preview_clarification_answer(
    db: Session,
    project_id: int,
    clarification_id: int,
    *,
    answer: str,
    answer_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read-only preview of how a written QA clarification will parse into structured navigation transitions."""
    from app.services.navigation_completeness import UNREACHABLE_QUESTION_PREFIX
    from app.services.qa_answer_parser import parse_written_navigation_answer

    row = db.scalar(
        select(QAClarification).where(QAClarification.project_id == project_id, QAClarification.id == clarification_id)
    )
    if not row:
        raise LookupError("Clarification not found")
    meta = dict(answer_meta or {})
    key = row.question_key or ""
    ev = _loads(row.evidence_json, {})
    default_src = meta.get("from_screen_id")
    default_dst = meta.get("to_screen_id")
    if key.startswith(UNREACHABLE_QUESTION_PREFIX):
        try:
            default_dst = default_dst or int(key[len(UNREACHABLE_QUESTION_PREFIX):])
        except ValueError:
            pass
    elif ev.get("nav_path_flow_id") or ev.get("flow_id"):
        fl = db.get(NavFlow, int(ev.get("nav_path_flow_id") or ev.get("flow_id") or 0))
        if fl and fl.project_id == project_id:
            default_src = default_src or fl.from_screen_id
            default_dst = default_dst or fl.to_screen_id
    elif row.screen_id:
        default_src = default_src or row.screen_id

    return parse_written_navigation_answer(
        db,
        project_id,
        answer,
        default_source_screen_id=int(default_src) if default_src is not None else None,
        default_target_screen_id=int(default_dst) if default_dst is not None else None,
    )


def _apply_nav_path_answer(
    db: Session, project_id: int, row: QAClarification, meta: dict[str, Any], actor: str
) -> dict[str, Any]:
    """Turn an approved NAV-PATH-001 answer (predefined option OR natural-language multi-transition) into nav edge(s)."""
    from app.services.nav_flows import _short_hash, create_nav_flow
    from app.services.navigation_completeness import (
        SWIPE_DIRECTIONS,
        UNREACHABLE_QUESTION_PREFIX,
        build_nav_path_context,
    )
    from app.services.qa_answer_parser import parse_written_navigation_answer

    options = [o for o in _loads(row.options_json, []) if isinstance(o, dict)]
    low = (row.answer or "").strip().lower()
    picked = next((o for o in options if low in (str(o.get("label") or "").lower(), str(o.get("value") or "").lower())), None)
    if picked and not (meta.get("trigger_locator") or meta.get("swipe_direction") or meta.get("trigger_name")):
        for k in ("from_screen_id", "trigger_locator", "swipe_direction", "trigger_name", "trigger_type"):
            if picked.get(k) is not None:
                meta[k] = picked[k]
    key = row.question_key or ""
    ev = _loads(row.evidence_json, {})
    flow = None
    if key.startswith(UNREACHABLE_QUESTION_PREFIX):
        dst_id = int(key[len(UNREACHABLE_QUESTION_PREFIX):])
        src_id = meta.get("from_screen_id")
    else:
        flow = db.get(NavFlow, int(ev.get("nav_path_flow_id") or ev.get("flow_id") or 0))
        if flow is None or flow.project_id != project_id:
            return {"status": "failed", "message": "The navigation flow for this question no longer exists — re-run the NAV-PATH-001 audit."}
        src_id, dst_id = flow.from_screen_id, flow.to_screen_id
    loc, swipe = meta.get("trigger_locator"), meta.get("swipe_direction")
    trigger_name = (meta.get("trigger_name") or "").strip() or None
    trigger_type = (meta.get("trigger_type") or "").strip().upper() or None
    device_desc = (meta.get("device_content_desc") or "").strip() or None

    # Natural-language written answer path (supports single-line, multiline, numbered, multi-transition,
    # and manual tap actions without Automation IDs — never forces predefined syntax!).
    if src_id is None or not (loc or swipe or device_desc or trigger_name or trigger_type == "AFTER_TIMEOUT"):
        parsed = parse_written_navigation_answer(
            db,
            project_id,
            row.answer or "",
            default_source_screen_id=int(src_id) if src_id is not None else None,
            default_target_screen_id=int(dst_id) if dst_id is not None else None,
        )
        if not parsed.get("ok") or not parsed.get("transitions"):
            err_msg = "; ".join(parsed.get("errors") or []) or (
                "Could not extract a valid navigation transition from the written answer — "
                "specify source screen, user action (tap/swipe/auto), and destination screen."
            )
            return {
                "status": "failed",
                "message": err_msg,
                "parsed": parsed,
                "follow_up_questions": parsed.get("follow_up_questions") or [],
            }
        res_source = meta.get("resolution_source") or "Manual QA Approval"
        applied_edges: list[str] = []
        for tr in parsed["transitions"]:
            tr_src = db.get(Screen, int(tr["source_screen_id"]))
            tr_dst = db.get(Screen, int(tr["destination_screen_id"]))
            if not tr_src or not tr_dst:
                continue
            act_kind = tr.get("action_kind")
            if act_kind == "auto":
                trig = {"type": "AFTER_TIMEOUT"}
                act_lbl = "automatic transition"
            elif act_kind == "swipe":
                trig = {"type": "SWIPE", "direction": tr.get("gesture_direction")}
                act_lbl = f"swipe {tr.get('gesture_direction')}"
            elif tr.get("locator_key"):
                trig = {"type": "ON_CLICK", "locatorId": tr["locator_key"], "name": tr.get("target_element")}
                act_lbl = str(tr["locator_key"])
            else:
                trig = {
                    "type": "ON_CLICK",
                    "name": tr.get("target_element"),
                    "nodeId": tr.get("figma_element_node_id"),
                }
                act_lbl = f"tap '{tr.get('target_element')}'"
            body: dict[str, Any] = {
                "kind": "resolved_edge",
                "evidence": "qa_clarification",
                "confidence": "user",
                "resolution": "qa_clarification",
                "resolution_source": res_source,
                "clarified_by": actor,
                "qa_clarification_id": row.id,
                "trigger": trig,
                "from_code": tr_src.screen_code,
                "to_code": tr_dst.screen_code,
                "same_screen_stay": tr_src.id == tr_dst.id,
                "manual_only": bool(tr.get("manual_only")),
                "expected_result": tr.get("expected_result"),
            }
            if tr.get("gesture_direction"):
                body["swipe_direction"] = tr["gesture_direction"]
            if tr.get("condition"):
                body["condition"] = tr["condition"]
            if tr.get("test_data"):
                body["test_data"] = tr["test_data"]
            if flow is not None and len(parsed["transitions"]) == 1 and tr_src.id == flow.from_screen_id and tr_dst.id == flow.to_screen_id:
                payload = _loads(flow.steps_json, {})
                payload.update({k: v for k, v in body.items() if k not in ("kind", "from_code", "to_code")})
                flow.steps_json = _dumps(payload)
                db.flush()
                applied_edges.append(f"'{tr_src.name}' → '{tr_dst.name}' ({act_lbl})")
            else:
                fkey = f"figma.nav.clarified.qa.{tr_src.screen_code}->{tr_dst.screen_code}.{_short_hash(key, tr_src.id, tr_dst.id, act_lbl, tr.get('condition') or '')}"
                create_nav_flow(
                    db,
                    project_id,
                    flow_key=fkey,
                    steps=body,
                    from_screen_id=tr_src.id,
                    to_screen_id=tr_dst.id,
                )
                applied_edges.append(f"'{tr_src.name}' → '{tr_dst.name}' ({act_lbl})")
        meta["parsed_transitions"] = parsed["transitions"]
        meta["manual_only_transitions"] = parsed.get("manual_only_count", 0)
        return {
            "status": "applied",
            "transitions_applied": len(applied_edges),
            "parsed": parsed,
            "message": f"Applied {len(applied_edges)} navigation transition(s): {'; '.join(applied_edges[:5])}.",
        }

    src, dst = db.get(Screen, int(src_id)), db.get(Screen, int(dst_id))
    if src is None or dst is None or src.project_id != project_id or dst.project_id != project_id:
        return {"status": "failed", "message": "Source or destination screen is not part of this project."}
    if loc and str(loc) not in build_nav_path_context(db, project_id)["locators_by_screen"].get(src.id, {}):
        return {"status": "failed", "message": f"'{loc}' is not a Figma/developer locator on '{src.name}'."}
    if swipe and swipe not in SWIPE_DIRECTIONS:
        return {"status": "failed", "message": f"Unsupported swipe direction '{swipe}'."}
    if device_desc and not (loc or swipe):
        # Content-desc taps are only accepted from an authorized Device Navigation Observation.
        if (meta.get("resolution_source") or "") != "Device Navigation Observation":
            return {"status": "failed", "message": "device_content_desc taps require resolution_source 'Device Navigation Observation'."}
    label = str(picked.get("label")) if picked else None
    condition = None if (picked or not row.answer) else row.answer[:240]
    if loc:
        trigger = {"locatorId": str(loc)}
    elif swipe:
        trigger = {"type": "SWIPE", "direction": swipe}
    elif trigger_type == "AFTER_TIMEOUT":
        trigger = {"type": "AFTER_TIMEOUT"}
    elif trigger_name:
        trigger = {"type": "ON_CLICK", "name": trigger_name}
    else:
        trigger = {"type": "ON_CLICK", "name": device_desc, "content_desc": device_desc}
    res_source = meta.get("resolution_source") or "QA Clarification"
    body = {
        "kind": "resolved_edge",
        "evidence": "qa_clarification",
        "confidence": "user",
        "resolution": "qa_clarification",
        "resolution_source": res_source,
        "clarified_by": actor,
        "qa_clarification_id": row.id,
        "trigger": trigger,
        "from_code": src.screen_code,
        "to_code": dst.screen_code,
        "same_screen_stay": src.id == dst.id,
    }
    if swipe:
        body["swipe_direction"] = swipe
    if device_desc:
        body["device_content_desc"] = device_desc
    if condition and condition != label:
        body["condition"] = condition
    action_label = loc or (f"swipe {swipe}" if swipe else (f"tap '{trigger_name}'" if trigger_name else ("auto timeout" if trigger_type == "AFTER_TIMEOUT" else f"content-desc '{device_desc}'")))
    if flow is None:
        edge = create_nav_flow(
            db, project_id,
            flow_key=f"figma.nav.clarified.qa.{src.screen_code}->{dst.screen_code}.{_short_hash(key, loc or swipe or trigger_name or device_desc)}",
            steps=body, from_screen_id=src.id, to_screen_id=dst.id,
        )
        return {"status": "applied", "transitions_applied": 1, "message": f"Navigation edge added: '{src.name}' → '{dst.name}' ({action_label}); flow {edge.flow_key}."}
    payload = _loads(flow.steps_json, {})
    payload.update({k: v for k, v in body.items() if k not in ("kind", "from_code", "to_code")})
    flow.steps_json = _dumps(payload)
    db.flush()
    return {"status": "applied", "transitions_applied": 1, "message": f"Navigation action recorded for '{src.name}' → '{dst.name}' ({action_label})."}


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
    """Process multiple written clarifications independently and report individual outcomes."""
    approved = 0
    skipped = 0
    not_approved: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []
    for cid in ids:
        row = db.scalar(
            select(QAClarification).where(QAClarification.project_id == project_id, QAClarification.id == cid)
        )
        if not row or not (row.answer or "").strip():
            skipped += 1
            results.append({"id": cid, "status": "skipped_unanswered"})
            continue
        try:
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
                results.append({"id": cid, "question_id": out["question_id"], "status": "approved", "propagation": out.get("propagation")})
            else:
                reason = (out.get("propagation") or {}).get("message") or "Could not approve clarification"
                not_approved.append({"id": cid, "question_id": out["question_id"], "reason": reason})
                results.append({"id": cid, "question_id": out["question_id"], "status": "not_approved", "reason": reason})
        except Exception as exc:
            db.rollback()
            qid = f"QA-{cid:04d}"
            not_approved.append({"id": cid, "question_id": qid, "reason": str(exc)})
            results.append({"id": cid, "question_id": qid, "status": "failed", "reason": str(exc)})
    return {"approved": approved, "skipped_unanswered": skipped, "not_approved": not_approved, "results": results}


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
