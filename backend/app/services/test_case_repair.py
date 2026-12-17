"""Automatic repair & independent-action splitting for draft/rejected test cases (zero AI).

Repairs legacy speculative 'Additional' / 'unconfirmed_behavior' cases into concrete,
evidence-backed functional / negative / state-verification cases using:
- Figma screen elements, design notes, validation messages & example test data
- Confirmed navigation graph transitions (Figma reactions, visual routes, approved DFD, approved QA)
- Approved KB rules

Preserves:
- All already-approved test cases and manual edits
- Original case_ids (recording parent_case_id when splitting multiple independent actions)
- Strict separation between manual readiness and automation locator readiness
"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Element, NavFlow, Screen, TestCase
from app.services.figma_screen_evidence import (
    extract_screen_design_evidence,
    format_test_data_summary,
)
from app.services.navigation_completeness import (
    STATUS_COMPLETE,
    _record_status,
    build_nav_path_context,
    correct_case as correct_nav_case,
    validate_case,
)
from app.services.test_case_sequence import (
    apply_sequence_rule,
)

_AUTO_ID_RE = re.compile(r"^AUTO-UI-(\d+)$", re.IGNORECASE)
_EXPLICIT_EVIDENCE = frozenset(
    {"figma_reaction", "visual_navigation_route", "approved_dfd", "qa_clarification", "clarified"}
)


def _loads(raw: str | None, default: Any = None) -> Any:
    if not raw:
        return default
    try:
        val = json.loads(raw)
        return val if val is not None else default
    except (TypeError, ValueError):
        return default


def _clean_trigger_label(name: str | None) -> str:
    txt = (name or "").strip()
    txt = re.sub(r"^Prototype\s*[·•:\-–—]\s*", "", txt, flags=re.IGNORECASE).strip()
    return txt or "documented control"


def _dedupe_explicit_transitions(transitions: list[dict[str, Any]], screen_id: int) -> list[dict[str, Any]]:
    """Keep one best explicit transition per (to_screen_id, semantic_action) — preferring DRAG over ON_CLICK fallback."""
    by_dst: dict[tuple[int, str], dict[str, Any]] = {}
    for tr in transitions:
        dst_id = tr.get("to_screen_id")
        if dst_id is None or dst_id == screen_id:
            continue
        ev = str(tr.get("evidence") or "")
        if ev not in _EXPLICIT_EVIDENCE:
            continue
        ttype = str(tr.get("trigger_type") or "").upper()
        direction = str(tr.get("direction") or "").upper()
        label = _clean_trigger_label(tr.get("trigger_name"))
        # Group swipe-left DRAG and ON_CLICK 'Swipe to continue' for the same destination
        if direction in {"LEFT", "RIGHT", "UP", "DOWN"} and (
            ttype == "DRAG" or "swipe" in label.lower()
        ):
            key = (int(dst_id), f"SWIPE_{direction}")
        else:
            key = (int(dst_id), label.lower())
        existing = by_dst.get(key)
        if existing is None:
            by_dst[key] = tr
        else:
            # Prefer DRAG over ON_CLICK for swipe transitions
            if ttype == "DRAG" and str(existing.get("trigger_type") or "").upper() != "DRAG":
                by_dst[key] = tr
    # Deterministic order: non-back primary/conditional actions first, then back actions
    def _rank(tr: dict[str, Any]) -> tuple[int, int]:
        lbl = _clean_trigger_label(tr.get("trigger_name")).lower()
        is_back = 1 if lbl.startswith("back ") else 0
        return (is_back, int(tr.get("flow_id") or 0))

    return sorted(by_dst.values(), key=_rank)


def _transition_spec(
    screen: Screen,
    tr: dict[str, Any],
    dst_evidence: dict[str, Any] | None,
    src_evidence: dict[str, Any],
) -> dict[str, Any]:
    """Build concrete title, test_type, steps, expected_results, and test_data for one explicit transition."""
    src_name = (screen.name or screen.screen_code or "").strip()
    dst_name = (tr.get("to_screen_name") or tr.get("to_screen_code") or "").strip()
    ttype = str(tr.get("trigger_type") or "").upper()
    direction = str(tr.get("direction") or "").upper()
    label = _clean_trigger_label(tr.get("trigger_name"))
    ev = str(tr.get("evidence") or "figma_reaction")
    cond = (tr.get("condition") or "").strip()
    flow_td = tr.get("test_data") if isinstance(tr.get("test_data"), dict) else {}

    dst_summary = format_test_data_summary(dst_evidence) if dst_evidence else {}
    src_summary = format_test_data_summary(src_evidence)
    is_dst_error = bool(dst_evidence and dst_evidence.get("is_error_screen"))
    is_valid_login = (
        "logged in" in dst_name.lower()
        or bool(re.search(r"\bvalid\b", cond, flags=re.IGNORECASE))
        or flow_td.get("credentials_state") == "valid"
    )

    exec_steps: list[str] = []
    expected: list[str] = []
    assertions: list[dict[str, Any]] = []
    case_td: dict[str, Any] = {}
    clarification_reason = None

    if ttype == "AFTER_TIMEOUT":
        title = f"Verify automatic transition from {src_name} to {dst_name}"
        test_type = "Functional"
        exec_steps.append(f"Observe '{src_name}' and wait for its documented automatic transition")
        expected.append(f"'{src_name}' is displayed initially and transitions automatically to '{dst_name}'")
    elif ttype in {"DRAG", "ON_DRAG", "SWIPE", "ON_SWIPE"} or "swipe" in label.lower():
        explicit_direction = re.search(r"\bswipe\s+(left|right|up|down)\b", label, re.IGNORECASE)
        dir_word = direction.lower() if direction in {"LEFT", "RIGHT", "UP", "DOWN"} else None
        dir_word = dir_word or (explicit_direction.group(1).lower() if explicit_direction else None)
        direction = dir_word or ""
        title = f"Verify swipe from {src_name} to {dst_name}"
        test_type = "Functional"
        if dir_word:
            title = f"Verify swipe {dir_word} from {src_name} to {dst_name}"
            exec_steps.append(f"On '{src_name}', perform a swipe {dir_word} gesture ({label})")
            case_td["gesture"] = f"swipe_{dir_word}"
        else:
            clarification_reason = f"Confirm the swipe direction from '{src_name}' to '{dst_name}'"
            exec_steps.append(f"BLOCKED — {clarification_reason}")
        expected.append(f"App navigates smoothly from '{src_name}' to '{dst_name}'")
    elif is_dst_error:
        title = f"Verify negative validation from {src_name} to {dst_name}"
        test_type = "Negative"
        if dst_summary.get("full_name"):
            exec_steps.append(f"Enter Full Name '{dst_summary['full_name']}' on '{src_name}'")
            case_td["full_name"] = dst_summary["full_name"]
        if dst_summary.get("email"):
            exec_steps.append(f"Enter Email '{dst_summary['email']}' on '{src_name}'")
            case_td["email"] = dst_summary["email"]
        if dst_summary.get("password_masked_in_figma"):
            exec_steps.append(
                "Enter controlled invalid password fixture (password is masked in Figma; use approved test fixture)"
            )
            case_td["password"] = dst_summary["password"]
            case_td["password_fixture_policy"] = dst_summary["password_fixture_policy"]
        exec_steps.append(f"Trigger '{label}' on '{src_name}' (source: {ev})")
        val_msg = dst_summary.get("expected_validation_message") or src_summary.get("expected_validation_message")
        expected.append(f"Error state '{dst_name}' is displayed")
        if val_msg:
            expected.append(f"Validation message '{val_msg}' is displayed")
            exec_steps.append(f"Verify documented validation message '{val_msg}' is displayed")
            case_td["expected_validation_message"] = val_msg
        else:
            exec_steps.append(f"Verify the documented error state '{dst_name}' is displayed")
        assertions.append(
            {
                "kind": "validation_error_displayed",
                "screen_code": tr.get("to_screen_code"),
                "target_screen_id": tr.get("to_screen_id"),
                "expected_copy": val_msg or dst_name,
                "method": "manual_missing_locator",
                "evidence_refs": [f"nav_flow:{tr.get('flow_id')}"],
                "mandatory": True,
            }
        )
        for rule in dst_summary.get("expected_button_states") or []:
            expected.append(f"Button state matches design note: {rule}")
            case_td.setdefault("expected_button_states", []).append(rule)
    elif is_valid_login:
        title = f"Verify successful authentication from {src_name} to {dst_name}"
        test_type = "Positive"
        exec_steps.append(
            f"On '{src_name}', enter valid registered email and password from approved test account fixture"
        )
        exec_steps.append(f"Tap '{label}' on '{src_name}' (source: {ev})")
        expected.append(f"Authentication succeeds and app navigates from '{src_name}' to '{dst_name}'")
        case_td.update(flow_td or {"credentials_state": "valid", "email_state": "valid"})
        if cond:
            case_td["condition"] = cond
    else:
        title = f"Verify '{label}' on {src_name} navigates to {dst_name}"
        test_type = "Functional"
        exec_steps.append(f"On '{src_name}', tap '{label}' (source: {ev})")
        expected.append(f"App navigates from '{src_name}' to '{dst_name}'")

    return {
        "title": title,
        "test_type": test_type,
        "execution_steps": exec_steps,
        "expected_results": expected,
        "assertions": assertions,
        "case_specific_test_data": case_td or None,
        "action_meta": {
            "kind": "verify_figma_transition",
            "flow_id": tr.get("flow_id"),
            "trigger_type": ttype or None,
            "trigger_name": label,
            "direction": direction or None,
            "destination_screen_id": tr.get("to_screen_id"),
            "destination_screen_code": tr.get("to_screen_code"),
            "evidence": ev,
            "connection_kind": "explicit",
        },
        "target_screen_code": tr.get("to_screen_code"),
        "clarification_reason": clarification_reason,
    }


def _error_screen_spec(screen: Screen, evidence: dict[str, Any]) -> dict[str, Any]:
    """Build a dedicated Negative validation test case for an error/validation screen."""
    sname = (screen.name or screen.screen_code or "").strip()
    summary = format_test_data_summary(evidence)
    exec_steps: list[str] = [f"Verify error state screen '{sname}' is displayed"]
    expected: list[str] = [f"'{sname}' displays the documented error state without unintended navigation"]
    if summary.get("full_name"):
        exec_steps.append(f"Verify Full Name field retains '{summary['full_name']}'")
    if summary.get("email"):
        exec_steps.append(f"Verify Email field displays '{summary['email']}'")
    if summary.get("password_masked_in_figma"):
        exec_steps.append(
            "Verify Password field remains masked (controlled invalid-password test fixture; never invent credentials)"
        )
    if summary.get("expected_validation_message"):
        val_msg = summary["expected_validation_message"]
        exec_steps.append(f"Assert validation message '{val_msg}' is visible")
        expected.append(f"Validation message '{val_msg}' is displayed")
    for rule in summary.get("expected_button_states") or []:
        exec_steps.append(f"Verify button state per Figma design note: {rule}")
        expected.append(rule)
    return {
        "title": f"Verify validation state and error messaging on {sname}",
        "test_type": "Negative",
        "execution_steps": exec_steps,
        "expected_results": expected,
        "case_specific_test_data": summary or None,
        "action_meta": {
            "kind": "verify_validation_state",
            "screen_code": screen.screen_code,
            "evidence": "figma_screen_elements",
        },
    }


def _screen_controls_spec(screen: Screen, evidence: dict[str, Any], *, variant: str = "controls") -> dict[str, Any]:
    """Build an evidence-backed state / controls verification case for terminal screens (e.g. Logged-in Home)."""
    sname = (screen.name or screen.screen_code or "").strip()
    controls = evidence.get("visible_controls") or []
    labels = list(dict.fromkeys((c.get("copy") or c.get("name") or "").strip() for c in controls if (c.get("copy") or c.get("name"))))
    sample_str = ", ".join(f"'{x}'" for x in labels[:10])
    if variant == "state":
        title = f"Verify logged-in state and feature entry points on {sname}"
        exec_steps = [
            f"Confirm '{sname}' is displayed after reaching the target screen via documented navigation",
            f"Verify documented feature entry points and greeting labels are visible: {sample_str}"
            if sample_str
            else f"Verify all documented controls on '{sname}' are rendered",
        ]
        expected = [
            f"'{sname}' displays the expected authenticated state and documented feature entry points without layout defects"
        ]
        test_type = "Functional"
    else:
        title = f"Verify interactive controls on {sname}"
        exec_steps = [
            f"Confirm '{sname}' is displayed",
            f"Verify documented interactive controls are visible and accessible: {sample_str}"
            if sample_str
            else f"Verify documented controls on '{sname}' are visible",
        ]
        expected = [f"All applicable locator-supported controls on '{sname}' are visible and match Figma design evidence"]
        test_type = "Screen Verification"
    return {
        "title": title,
        "test_type": test_type,
        "execution_steps": exec_steps,
        "expected_results": expected,
        "case_specific_test_data": {"verified_controls": labels[:15]} if labels else None,
        "action_meta": {
            "kind": "verify_screen_controls",
            "screen_code": screen.screen_code,
            "evidence": "figma_screen_elements",
            "control_count": len(labels),
        },
    }


def _needs_repair(tc: TestCase) -> bool:
    if (tc.approval_status or "").strip().lower() == "approved":
        return False
    td = _loads(tc.test_data, {})
    meta = td.get("metadata") if isinstance(td.get("metadata"), dict) else {}
    if meta.get("generation_evidence") == "unconfirmed_behavior":
        return True
    if (tc.test_type or "").strip().lower() == "additional" and "additional coverage on " in (tc.title or "").lower():
        return True
    if "BLOCKED — confirm individual actions" in (tc.steps or ""):
        return True
    return False


def _next_auto_seq(existing_ids: set[str]) -> int:
    hi = 0
    for cid in existing_ids:
        m = _AUTO_ID_RE.match((cid or "").strip())
        if m:
            hi = max(hi, int(m.group(1)))
    return hi + 1


def _apply_spec_to_case(
    tc: TestCase,
    spec: dict[str, Any],
    screen: Screen,
    *,
    parent_case_id: str | None = None,
) -> None:
    """Update a TestCase row in place with evidence-backed steps, expected results, and metadata."""
    td = _loads(tc.test_data, {})
    if not isinstance(td, dict):
        td = {}
    meta = dict(td.get("metadata") or {}) if isinstance(td.get("metadata"), dict) else {}
    meta["generation_evidence"] = spec["action_meta"].get("evidence") or "figma_screen_elements"
    clarification_reason = spec.get("clarification_reason")
    meta["clarification_required"] = bool(clarification_reason)
    if clarification_reason:
        meta["clarification_reason"] = clarification_reason
    else:
        meta.pop("clarification_reason", None)
    meta.pop("proposed_actions_for_review", None)
    meta["repaired_from_legacy_speculative"] = True
    if parent_case_id:
        meta["parent_case_id"] = parent_case_id
    meta["category"] = "functional" if spec["test_type"] != "Screen Verification" else "functional"

    td["metadata"] = meta
    td["clarification_required"] = bool(clarification_reason)
    td["actions"] = [spec["action_meta"]]
    if spec.get("assertions"):
        td["assertions"] = list(spec["assertions"])
    td["case_specific_test_data"] = spec.get("case_specific_test_data")
    td["automation_feasible"] = (
        "Manual-ready; Automation IDs pending in Figma"
        if not td.get("verified_locator_keys")
        else "Yes"
    )
    td["inventory_item_id"] = f"functional:{screen.id}"

    tc.title = spec["title"]
    tc.test_type = spec["test_type"]
    tc.preconditions = f"App installed; reach '{screen.name or screen.screen_code}' via documented launch-to-target navigation."
    tc.steps = "\n".join(f"{i}. {s}" for i, s in enumerate(spec["execution_steps"], 1))
    tc.expected_result = "\n".join(f"{i}. {e}" for i, e in enumerate(spec["expected_results"], 1))
    tc.test_data = json.dumps(td, ensure_ascii=False)
    tc.automation_readiness = "draft|blocked_by_qa" if clarification_reason else "draft|needs_locators"
    if tc.approval_status == "rejected":
        tc.approval_status = "draft"


def repair_project_cases(
    db: Session,
    project_id: int,
    *,
    case_ids: list[str] | None = None,
    split_independent_transitions: bool = True,
    commit: bool = True,
    correct_draft_nav: bool = True,
) -> dict[str, Any]:
    """Automatically repair legacy speculative / unconfirmed draft & rejected cases for a project.

    correct_draft_nav=False (used by the approval gate) only repairs legacy speculative cases; it never rewrites
    the navigation steps of other draft cases, so QA approves exactly the content that was reviewed.

    - Never modifies already-approved test cases.
    - Preserves original case_ids and records parent_case_id on split child cases.
    - Re-applies NAV-PATH-001 complete launch-to-target navigation paths and TC-SEQ-001 sequencing.
    """
    screens = {
        s.id: s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
        if s.removed_at is None
    }
    flows = list(
        db.scalars(select(NavFlow).where(NavFlow.project_id == project_id).order_by(NavFlow.id)).all()
    )
    elements_by_screen: dict[int, list[Element]] = {sid: [] for sid in screens}
    for el in db.scalars(
        select(Element).where(Element.project_id == project_id).order_by(Element.id)
    ).all():
        if el.screen_id in elements_by_screen:
            elements_by_screen[el.screen_id].append(el)

    evidence_by_screen: dict[int, dict[str, Any]] = {}
    for sid, sc in screens.items():
        evidence_by_screen[sid] = extract_screen_design_evidence(
            sc,
            elements_by_screen.get(sid, []),
            outgoing_flows=[f for f in flows if f.from_screen_id == sid],
            screen_by_id=screens,
        )

    all_cases = list(
        db.scalars(select(TestCase).where(TestCase.project_id == project_id).order_by(TestCase.id)).all()
    )
    existing_ids = {c.case_id for c in all_cases}
    existing_titles_by_screen: dict[int, set[str]] = {}
    for c in all_cases:
        if c.screen_id is not None:
            existing_titles_by_screen.setdefault(c.screen_id, set()).add((c.title or "").strip().lower())

    target_cases = [
        c for c in all_cases
        if _needs_repair(c) and (not case_ids or c.case_id in case_ids)
    ]

    repaired_ids: list[str] = []
    created_ids: list[str] = []
    skipped_ids: list[str] = []
    next_seq = _next_auto_seq(existing_ids)

    # Track how many repairs we've already applied per screen so two cases on the same screen
    # (e.g. AUTO-UI-0002 & AUTO-UI-0004 on CR_01A) get distinct, non-overlapping objectives.
    repaired_count_by_screen: dict[int, int] = {}

    for tc in target_cases:
        sid = tc.screen_id
        if sid is None or sid not in screens:
            skipped_ids.append(tc.case_id)
            continue
        sc = screens[sid]
        ev = evidence_by_screen[sid]
        explicit = _dedupe_explicit_transitions(ev.get("explicit_transitions") or [], sid)
        seen_on_screen = repaired_count_by_screen.get(sid, 0)
        repaired_count_by_screen[sid] = seen_on_screen + 1

        specs_to_emit: list[dict[str, Any]] = []
        if ev.get("is_error_screen") and seen_on_screen == 0:
            specs_to_emit.append(_error_screen_spec(sc, ev))
            if split_independent_transitions:
                for tr in explicit:
                    dst_ev = evidence_by_screen.get(tr.get("to_screen_id"))
                    specs_to_emit.append(_transition_spec(sc, tr, dst_ev, ev))
        elif explicit:
            for tr in explicit:
                dst_ev = evidence_by_screen.get(tr.get("to_screen_id"))
                specs_to_emit.append(_transition_spec(sc, tr, dst_ev, ev))
        else:
            variant = "controls" if seen_on_screen == 0 else "state"
            specs_to_emit.append(_screen_controls_spec(sc, ev, variant=variant))

        # Repair original case with first spec (matching slot if multiple legacy cases on same screen)
        primary_idx = min(seen_on_screen, len(specs_to_emit) - 1)
        primary_spec = specs_to_emit[primary_idx]
        _apply_spec_to_case(tc, primary_spec, sc)
        existing_titles_by_screen.setdefault(sid, set()).add(primary_spec["title"].strip().lower())
        repaired_ids.append(tc.case_id)

        # Split remaining independent transitions into individual functional child cases
        if split_independent_transitions and seen_on_screen == 0 and len(specs_to_emit) > 1:
            for extra_spec in specs_to_emit[1:]:
                norm_t = extra_spec["title"].strip().lower()
                if norm_t in existing_titles_by_screen.get(sid, set()):
                    continue
                while f"AUTO-UI-{next_seq:04d}" in existing_ids:
                    next_seq += 1
                new_cid = f"AUTO-UI-{next_seq:04d}"
                next_seq += 1
                existing_ids.add(new_cid)
                existing_titles_by_screen.setdefault(sid, set()).add(norm_t)

                child = TestCase(
                    project_id=project_id,
                    case_id=new_cid,
                    module=tc.module,
                    scenario=sc.name or sc.screen_code,
                    title=extra_spec["title"],
                    preconditions="",
                    steps="",
                    test_data="{}",
                    expected_result="",
                    test_type=extra_spec["test_type"],
                    priority=tc.priority or "Medium",
                    automation_tag=tc.automation_tag or "regression",
                    dfd_reference=tc.dfd_reference,
                    figma_reference=sc.figma_node_id,
                    scope=tc.scope or "Mobile",
                    automation_readiness="draft|needs_locators",
                    source_trace=f"repaired_split:parent={tc.case_id}|screen_id={sid}",
                    screen_id=sid,
                    approval_status="draft",
                )
                _apply_spec_to_case(child, extra_spec, sc, parent_case_id=tc.case_id)
                db.add(child)
                all_cases.append(child)
                created_ids.append(new_cid)

    db.flush()

    # Re-apply NAV-PATH-001 to repaired & newly created cases (and any draft case missing NAV-PATH)
    from app.services.test_case_canonical import reconcile_case_canonical_mapping

    nav_ctx = build_nav_path_context(db, project_id)
    touched = set(repaired_ids) | set(created_ids)
    nav_updated = 0
    for c in all_cases:
        if c.case_id in touched:
            reconcile_case_canonical_mapping(db, project_id, c, persist=True)
    for c in all_cases:
        if c.case_id in touched or (
            correct_draft_nav
            and (c.approval_status or "draft") == "draft"
            and validate_case(nav_ctx, c)["status"] != STATUS_COMPLETE
        ):
            v = validate_case(nav_ctx, c)
            if v.get("correctable") and v.get("expected_path_steps"):
                correct_nav_case(nav_ctx, c, v, actor="test_case_repair")
                v2 = validate_case(nav_ctx, c)
                _record_status(c, v2)
                nav_updated += 1
            else:
                _record_status(c, v)

    db.flush()

    # Re-apply TC-SEQ-001 ordering across the project; limit content corrections to touched draft cases so
    # already-approved test cases are strictly preserved untouched.
    seq_res = apply_sequence_rule(
        db,
        project_id,
        correct=bool(touched),
        create_clarifications=False,
        case_ids=sorted(touched) if touched else None,
        actor="test_case_repair",
    )

    if commit:
        db.commit()

    return {
        "project_id": project_id,
        "repaired_count": len(repaired_ids),
        "repaired_case_ids": repaired_ids,
        "created_count": len(created_ids),
        "created_case_ids": created_ids,
        "skipped_case_ids": skipped_ids,
        "nav_paths_updated": nav_updated,
        "sequence_summary": seq_res.get("after") if isinstance(seq_res, dict) else None,
    }
