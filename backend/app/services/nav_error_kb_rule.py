"""Permanent Approved Knowledge Base Rule engine for error/unsuccessful navigation.

Permanent cross-project navigation rules:
- For validation errors, negative scenarios, or unsuccessful actions, the destination screen
  must remain the same as the source screen by default.
- Verify the expected error message and confirm that no unintended navigation occurs.
- Successful actions must follow the destination defined in Figma.
- If an exception is explicitly documented, follow the documented behavior.
  If unclear, ask QA instead of assuming.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Element, GeneratedScript, NavFlow, QAClarification, Screen, TestCase
from app.services.dashboard_cache import invalidate_dashboard_cache
from app.services.knowledge import (
    PERMANENT_NAV_ERROR_RULE_KEY,
    RESOLUTION_SOURCE_KB_RULE,
    ensure_permanent_navigation_kb_rules,
)

# Error/validation/negative/unsuccessful indicators on a known source screen or flow step
_ERROR_SCREEN_RE = re.compile(
    r"\b(error|invalid|fail|failed|failure|denied|rejected|unauthorized|forbidden|"
    r"timeout|bad\s+(email|password|input|credentials)|empty\s+error|validation\s+error)\b",
    re.IGNORECASE,
)

_ERROR_FLOW_RE = re.compile(
    r"\b(error|invalid|fail|failed|failure|bad\s+email|bad\s+password|bad\s+input|"
    r"credentials\s+error|email\s+error|signup\s+error|login\s+error|signup\s+fail|"
    r"retry\s+email|retry\s+password|signup\s+retry|validation\s+error|negative|"
    r"unsuccessful|rejected|denied|wrong\s+(password|email|code|otp))\b",
    re.IGNORECASE,
)

_POSITIVE_OR_SUCCESS_RE = re.compile(
    r"\b(valid\s+input|success|after\s+signup|home\s+login|home\s+logout|return\s+login|"
    r"login\s+destination|last\s+page|page\s+\d+|onboarding|skip|logout)\b",
    re.IGNORECASE,
)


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


def is_error_or_unsuccessful_navigation(
    *,
    source_screen_name: str | None,
    source_screen_code: str | None = None,
    destination_screen_id: int | None = None,
    payload: dict[str, Any] | None = None,
    question: str | None = None,
    reason: str | None = None,
) -> tuple[bool, str]:
    """Deterministically check whether an unresolved navigation item is governed by the
    Approved Knowledge Base Rule (validation error / negative / unsuccessful action → stay on source screen).

    Strict safety checks:
    - Source screen MUST be known (non-empty); unknown/ambiguous source screens stay pending for QA.
    - Destination MUST NOT already be explicitly documented to a different screen.
    - Positive/success paths never match unless the source screen itself is an explicit error/invalid state.
    """
    src_blob = " ".join(filter(None, [source_screen_name, source_screen_code])).strip()
    if not src_blob:
        return False, "Source screen is unknown/ambiguous; must remain pending for QA."

    if destination_screen_id is not None:
        return False, "Destination screen is already explicitly documented."

    data = payload or {}
    # Documented candidate destinations that exclude the source screen are an explicit exception.
    candidates = [c for c in (data.get("candidates") or []) if c is not None]
    source_id = data.get("from_screen_id")
    if candidates and source_id is not None and source_id not in candidates:
        return False, "Documented destination candidates exclude the source screen; ask QA."

    raw_path = data.get("path")
    if isinstance(raw_path, dict):
        path_name = str(raw_path.get("name") or "").strip()
    elif isinstance(raw_path, list):
        path_name = " ".join(
            str(item.get("name") if isinstance(item, dict) else item or "").strip()
            for item in raw_path
        ).strip()
    else:
        path_name = str(raw_path or "").strip()
    map_nodes = " ".join(str(x) for x in (data.get("map_nodes") or []) if x)
    trigger = data.get("trigger") if isinstance(data.get("trigger"), dict) else {}
    trigger_blob = " ".join(
        str(trigger.get(k) or "") for k in ("label", "locatorId", "name")
    ).strip()

    # 1. Source screen itself is an explicit Figma error/invalid/failure state
    if _ERROR_SCREEN_RE.search(src_blob):
        # Respect explicitly documented positive-transition paths out of an error state only if clear
        if path_name and _POSITIVE_OR_SUCCESS_RE.search(path_name) and not _ERROR_FLOW_RE.search(path_name):
            return False, f"Explicit positive/success path '{path_name}' requires Figma/QA confirmation."
        return (
            True,
            f"Source screen '{source_screen_name or source_screen_code}' is a validation/error state; "
            f"unsuccessful action remains on the same screen per {RESOLUTION_SOURCE_KB_RULE}.",
        )

    # 2. Source screen is a standard screen, check if the flow/path/reason unambiguously denotes an error/negative outcome
    flow_blob = " | ".join(filter(None, [path_name, map_nodes, trigger_blob, reason or "", question or ""]))
    if _ERROR_FLOW_RE.search(flow_blob) and not _POSITIVE_OR_SUCCESS_RE.search(path_name or map_nodes):
        return (
            True,
            f"Flow context denotes a validation error or unsuccessful action on '{source_screen_name}'; "
            f"destination remains on the same screen per {RESOLUTION_SOURCE_KB_RULE}.",
        )

    return False, "Not an unambiguous error/validation/unsuccessful scenario; keep pending for QA."


def _ensure_case_error_stay_assertions(
    db: Session,
    tc: TestCase,
    screen: Screen,
    error_elements: list[Element],
) -> bool:
    """Update an impacted test case in-place (preserving case_id and approval_status!) so it
    explicitly verifies the expected error message and confirms no unintended navigation occurs.
    """
    raw_td = _loads(tc.test_data, {})
    if not isinstance(raw_td, dict):
        raw_td = {}

    is_relevant = (
        (tc.test_type or "").strip().lower() in {"additional", "negative", "navigation", "functional", "screen verification"}
        or "error" in (screen.name or "").lower()
        or "invalid" in (screen.name or "").lower()
    )
    if not is_relevant:
        return False

    changed = False

    # 1. Ensure structured assertions include error message verification + no_unintended_navigation
    assertions = list(raw_td.get("assertions") or [])
    has_no_nav = any(isinstance(a, dict) and a.get("kind") == "no_unintended_navigation" for a in assertions)
    if not has_no_nav:
        assertions.append(
            {
                "kind": "no_unintended_navigation",
                "screen_code": screen.screen_code,
                "screen_name": screen.name,
                "resolution_source": RESOLUTION_SOURCE_KB_RULE,
            }
        )
        changed = True

    existing_keys = {
        str(a.get("locator_key") or a.get("element_key") or "")
        for a in assertions
        if isinstance(a, dict)
    }
    for el in error_elements:
        key = (el.element_key or "").strip()
        if not key or key in existing_keys:
            continue
        if el.expected_copy:
            assertions.append(
                {
                    "kind": "text",
                    "locator_key": key,
                    "expected_copy": el.expected_copy,
                    "error_validation": True,
                    "resolution_source": RESOLUTION_SOURCE_KB_RULE,
                }
            )
        else:
            assertions.append(
                {
                    "kind": "error_visible",
                    "locator_key": key,
                    "resolution_source": RESOLUTION_SOURCE_KB_RULE,
                }
            )
        existing_keys.add(key)
        changed = True

    raw_td["assertions"] = assertions
    expected_screens = list(raw_td.get("expected_screens") or [])
    if screen.screen_code and screen.screen_code not in expected_screens:
        expected_screens.append(screen.screen_code)
        raw_td["expected_screens"] = expected_screens
        changed = True

    meta = dict(raw_td.get("metadata") or {})
    if meta.get("error_navigation_rule") != RESOLUTION_SOURCE_KB_RULE:
        meta["error_navigation_rule"] = RESOLUTION_SOURCE_KB_RULE
        meta["kb_rule_key"] = PERMANENT_NAV_ERROR_RULE_KEY
        meta["same_screen_on_error"] = True
        raw_td["metadata"] = meta
        changed = True

    # 2. Ensure human-readable expected_result explicitly mentions error message + no unintended navigation
    stay_note = (
        f"Destination remains on '{screen.name}' (same as source screen); "
        f"verify expected error message and confirm no unintended navigation occurs "
        f"[{RESOLUTION_SOURCE_KB_RULE}]."
    )
    if RESOLUTION_SOURCE_KB_RULE not in (tc.expected_result or ""):
        base_exp = (tc.expected_result or "").strip()
        tc.expected_result = f"{base_exp}\n{stay_note}".strip() if base_exp else stay_note
        if (tc.approval_status or "").lower() == "approved":
            log = list(meta.get("approval_change_log") or [])
            log.append(
                {
                    "ts": _utcnow().isoformat(),
                    "field": "expected_result",
                    "previous": base_exp,
                    "source": RESOLUTION_SOURCE_KB_RULE,
                    "kb_rule_key": PERMANENT_NAV_ERROR_RULE_KEY,
                    "approval_preserved": True,
                }
            )
            meta["approval_change_log"] = log
            raw_td["metadata"] = meta
        changed = True

    if changed:
        tc.test_data = _dumps(raw_td)
    return changed


def apply_kb_error_navigation_rule(
    db: Session,
    project_id: int,
    *,
    regenerate_impacted: bool = True,
    platform: str = "android",
) -> dict[str, Any]:
    """Apply the Approved Knowledge Base Rule to all applicable unresolved error/unsuccessful
    navigation items and pending QA clarifications for a project.

    - Resolves applicable error scenarios with destination = source screen.
    - Records resolution source as 'Approved Knowledge Base Rule'.
    - Keeps unrelated, positive-path, and genuinely ambiguous questions pending for QA.
    - When regenerate_impacted=True, updates ONLY impacted test cases (preserving case IDs and
      existing approvals) and regenerates ONLY impacted Appium Python scripts.
    """
    from app.services.nav_flows import clarify_nav_flow
    from app.services.script_generator import generate_script_for_case

    ensure_permanent_navigation_kb_rules(db, commit=False)

    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    nav_flows = {
        nf.id: nf
        for nf in db.scalars(select(NavFlow).where(NavFlow.project_id == project_id)).all()
    }
    clarifs = list(
        db.scalars(
            select(QAClarification)
            .where(QAClarification.project_id == project_id)
            .order_by(QAClarification.id)
        ).all()
    )

    resolved_clarification_ids: list[int] = []
    resolved_nav_flow_ids: list[int] = []
    impacted_screen_ids: set[int] = set()
    kept_pending_ids: list[int] = []

    # 1. Review all currently open navigation clarifications
    for row in clarifs:
        if row.status != "open":
            continue
        if row.category != "navigation" or (row.question_key or "").startswith(("nav-path:", "tc-seq:")):
            # NAV-PATH-001 / TC-SEQ-001 questions ask how a screen is reached or the branch order;
            # an error-destination rule cannot answer them.
            kept_pending_ids.append(row.id)
            continue

        ev = _loads(row.evidence_json, {})
        flow_id = ev.get("flow_id")
        flow = nav_flows.get(int(flow_id)) if flow_id is not None and int(flow_id) in nav_flows else None
        flow_payload = _loads(flow.steps_json, {}) if flow else {}

        src_id = row.screen_id or (flow.from_screen_id if flow else None)
        dst_id = flow.to_screen_id if flow else None
        src_screen = screens.get(src_id) if src_id is not None else None

        applies, match_reason = is_error_or_unsuccessful_navigation(
            source_screen_name=src_screen.name if src_screen else None,
            source_screen_code=src_screen.screen_code if src_screen else None,
            destination_screen_id=dst_id,
            payload=flow_payload,
            question=row.question,
            reason=row.reason,
        )
        if not applies or src_screen is None:
            kept_pending_ids.append(row.id)
            continue

        # Resolve underlying NavFlow (destination = source screen)
        created_edge_id: int | None = None
        if flow is not None:
            edge = clarify_nav_flow(
                db,
                project_id,
                flow_id=flow.id,
                to_screen_id=src_screen.id,
                from_screen_id=src_screen.id,
                trigger_locator=ev.get("locator_id"),
                user=RESOLUTION_SOURCE_KB_RULE,
                allow_same_screen=True,
                evidence="approved_kb_rule",
                resolution_source=RESOLUTION_SOURCE_KB_RULE,
                extra_steps={
                    "same_screen_stay": True,
                    "verify_error_message": True,
                    "confirm_no_unintended_navigation": True,
                    "kb_rule_key": PERMANENT_NAV_ERROR_RULE_KEY,
                    "rule_reason": match_reason,
                },
            )
            created_edge_id = edge.id
            resolved_nav_flow_ids.append(flow.id)

        # Resolve & approve the QA Clarification with explicit Resolution Source
        row.answer = (
            f"Destination remains on '{src_screen.name}' (same as source screen). "
            f"Verify the expected error message and confirm no unintended navigation occurs. "
            f"[Resolution Source: {RESOLUTION_SOURCE_KB_RULE}]"
        )
        row.answer_meta_json = _dumps(
            {
                "to_screen_id": src_screen.id,
                "from_screen_id": src_screen.id,
                "destination_screen_name": src_screen.name,
                "same_screen_stay": True,
                "verify_error_message": True,
                "confirm_no_unintended_navigation": True,
                "resolution_source": RESOLUTION_SOURCE_KB_RULE,
                "kb_rule_key": PERMANENT_NAV_ERROR_RULE_KEY,
                "resolved_edge_id": created_edge_id,
                "rule_reason": match_reason,
                "resolved_at": _utcnow().isoformat(),
            }
        )
        row.status = "approved"
        row.approved_by = RESOLUTION_SOURCE_KB_RULE
        row.approved_at = _utcnow()

        hist = _loads(row.history_json, [])
        if not isinstance(hist, list):
            hist = []
        hist.append(
            {
                "ts": _utcnow().isoformat(),
                "action": "auto_resolved_by_kb_rule",
                "actor": RESOLUTION_SOURCE_KB_RULE,
                "detail": match_reason,
            }
        )
        row.history_json = _dumps(hist)

        resolved_clarification_ids.append(row.id)
        impacted_screen_ids.add(src_screen.id)

    # 2. Also sweep any remaining unresolved error NavFlows that didn't have an open clarification yet
    for flow in list(nav_flows.values()):
        if flow.id in resolved_nav_flow_ids:
            continue
        payload = _loads(flow.steps_json, {})
        if payload.get("superseded_by") or payload.get("resolution") in {"clarified", "approved_kb_rule"}:
            continue
        if flow.from_screen_id is None or flow.to_screen_id is not None:
            continue
        src_screen = screens.get(flow.from_screen_id)
        if not src_screen:
            continue
        applies, match_reason = is_error_or_unsuccessful_navigation(
            source_screen_name=src_screen.name,
            source_screen_code=src_screen.screen_code,
            destination_screen_id=flow.to_screen_id,
            payload=payload,
            reason=payload.get("reason"),
        )
        if not applies:
            continue
        trigger = payload.get("trigger") if isinstance(payload.get("trigger"), dict) else {}
        clarify_nav_flow(
            db,
            project_id,
            flow_id=flow.id,
            to_screen_id=src_screen.id,
            from_screen_id=src_screen.id,
            trigger_locator=trigger.get("locatorId"),
            user=RESOLUTION_SOURCE_KB_RULE,
            allow_same_screen=True,
            evidence="approved_kb_rule",
            resolution_source=RESOLUTION_SOURCE_KB_RULE,
            extra_steps={
                "same_screen_stay": True,
                "verify_error_message": True,
                "confirm_no_unintended_navigation": True,
                "kb_rule_key": PERMANENT_NAV_ERROR_RULE_KEY,
                "rule_reason": match_reason,
            },
        )
        resolved_nav_flow_ids.append(flow.id)
        impacted_screen_ids.add(src_screen.id)

    db.commit()

    # 3. Regenerate ONLY impacted test cases & automation scripts (preserving approvals & case IDs!)
    updated_case_ids: list[str] = []
    regenerated_script_ids: list[int] = []

    if regenerate_impacted and impacted_screen_ids:
        elements_by_screen: dict[int, list[Element]] = {}
        for el in db.scalars(
            select(Element).where(
                Element.project_id == project_id,
                Element.screen_id.in_(impacted_screen_ids),
            )
        ).all():
            if el.screen_id is not None:
                elements_by_screen.setdefault(el.screen_id, []).append(el)

        impacted_cases = list(
            db.scalars(
                select(TestCase)
                .where(
                    TestCase.project_id == project_id,
                    TestCase.screen_id.in_(impacted_screen_ids),
                )
                .order_by(TestCase.id)
            ).all()
        )
        existing_script_cases = {
            s.case_id
            for s in db.scalars(
                select(GeneratedScript).where(
                    GeneratedScript.project_id == project_id,
                    GeneratedScript.platform == platform,
                )
            ).all()
        }

        for tc in impacted_cases:
            sc = screens.get(tc.screen_id) if tc.screen_id is not None else None
            if not sc:
                continue
            sc_els = elements_by_screen.get(sc.id, [])
            err_els = [
                el
                for el in sc_els
                if any(
                    tok in f"{el.element_key or ''} {el.name or ''} {el.type or ''}".lower()
                    for tok in ("error", "validation", "invalid", "alert", "helper")
                )
            ]
            if _ensure_case_error_stay_assertions(db, tc, sc, err_els):
                updated_case_ids.append(tc.case_id)
                if tc.case_id in existing_script_cases:
                    gen = generate_script_for_case(db, tc, platform=platform)
                    regenerated_script_ids.append(gen.id)

        db.commit()

    invalidate_dashboard_cache(project_id)
    return {
        "project_id": project_id,
        "resolution_source": RESOLUTION_SOURCE_KB_RULE,
        "kb_rule_key": PERMANENT_NAV_ERROR_RULE_KEY,
        "resolved_clarification_count": len(resolved_clarification_ids),
        "resolved_clarification_ids": resolved_clarification_ids,
        "kept_pending_count": len(kept_pending_ids),
        "resolved_nav_flow_count": len(resolved_nav_flow_ids),
        "resolved_nav_flow_ids": resolved_nav_flow_ids,
        "impacted_screen_ids": sorted(impacted_screen_ids),
        "updated_case_count": len(updated_case_ids),
        "updated_case_ids": updated_case_ids,
        "regenerated_script_count": len(regenerated_script_ids),
        "regenerated_script_ids": regenerated_script_ids,
        "message": (
            f"Applied {RESOLUTION_SOURCE_KB_RULE}: resolved {len(resolved_clarification_ids)} error clarification(s) "
            f"and {len(resolved_nav_flow_ids)} nav flow(s) (kept {len(kept_pending_ids)} unrelated/ambiguous pending); "
            f"updated {len(updated_case_ids)} impacted case(s) and regenerated {len(regenerated_script_ids)} script(s)."
        ),
    }
