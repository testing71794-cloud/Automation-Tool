"""Navigation-Driven Automation Execution Plan Builder (§7).

Dynamically builds ordered execution journeys from confirmed Figma navigation, approved DFD,
and QA clarifications — never executes test cases in arbitrary database order and never
hardcodes any specific application flow.
"""
from __future__ import annotations

import json
import re
import uuid
from collections import deque
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ExecutionPlan, GeneratedScript, Locator, QAClarification, Screen, TestCase
from app.services.clean_state_lifecycle import validate_reset_strategy
from app.services.nav_flows import build_nav_flow_graph

_HARDWARE_RE = re.compile(r"\b(printer|bluetooth|ble|pair|print photo|paper jam|firmware|usb|hardware)\b", re.I)
_STATE_CHANGING_RE = re.compile(
    r"\b(logout|sign out|delete account|create account|register|sign up|login|sign in|reset password|permission|allow|deny|skip)\b",
    re.I,
)
_NEGATIVE_RE = re.compile(r"\b(invalid|error|empty|missing|wrong|boundary|max length|negative|expired|fail)\b", re.I)
_MANUAL_RE = re.compile(r"\b(manual|visual only|non[- ]?automatable)\b", re.I)


def classify_test_case(tc: TestCase) -> str:
    """Classify case for navigation-driven grouping & state safety."""
    blob = " ".join(
        str(x or "")
        for x in (tc.case_id, tc.module, tc.title, tc.test_type, tc.automation_tag, tc.automation_readiness, tc.steps)
    )
    low_type = (tc.test_type or "").strip().lower()
    if _MANUAL_RE.search(tc.automation_tag or "") or _MANUAL_RE.search(tc.automation_readiness or ""):
        return "manual_only"
    if _HARDWARE_RE.search(blob):
        return "hardware_dependent"
    if low_type == "ui" or "comprehensive ui" in (tc.title or "").lower() or "-ui-" in (tc.case_id or "").lower():
        if not _NEGATIVE_RE.search(tc.title or "") and not _STATE_CHANGING_RE.search(tc.title or ""):
            return "screen_ui_verification"
    if low_type == "navigation" or "navigat" in (tc.title or "").lower():
        return "navigation_transition"
    if _NEGATIVE_RE.search(tc.title or "") or low_type in {"negative", "boundary"}:
        return "negative_boundary"
    if _STATE_CHANGING_RE.search(tc.title or "") or _STATE_CHANGING_RE.search(tc.steps or ""):
        return "functional_state_changing"
    return "functional_state_preserving"


def _find_root_screens(screens: dict[int, Screen], adj: dict[int, list[dict[str, Any]]], in_deg: dict[int, int]) -> list[int]:
    """Order entry points dynamically: Splash -> Onboarding -> zero in-degree screens -> remaining."""
    roots: list[int] = []
    splash = [sid for sid, s in screens.items() if "splash" in (s.name or "").lower()]
    onboarding = [
        sid
        for sid, s in screens.items()
        if "onboarding" in (s.name or "").lower() and sid not in splash
    ]
    zero_in = [sid for sid in screens if in_deg.get(sid, 0) == 0 and sid not in splash and sid not in onboarding]
    for group in (sorted(splash), sorted(onboarding), sorted(zero_in)):
        for sid in group:
            if sid not in roots:
                roots.append(sid)
    if not roots and screens:
        roots.append(sorted(screens.keys())[0])
    return roots


def build_execution_plan(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    case_ids: list[str] | None = None,
    module: str | None = None,
    reset_strategy: str = "clean_run_start",
    preserve_state_authorized: bool = False,
    persist: bool = True,
    actor: str | None = None,
) -> dict[str, Any]:
    """Build a dynamic, loop-safe, navigation-driven execution plan grouped by screen and branch."""
    strategy = validate_reset_strategy(reset_strategy, preserve_authorized=preserve_state_authorized)
    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    graph = build_nav_flow_graph(db, project_id)
    edges = graph.get("edges") or []

    # Load candidate test cases
    tc_stmt = select(TestCase).where(TestCase.project_id == project_id)
    if case_ids:
        tc_stmt = tc_stmt.where(TestCase.case_id.in_(case_ids))
    if module:
        tc_stmt = tc_stmt.where(TestCase.module == module)
    # TC-SEQ-001 stored navigation sequence first (unsequenced cases last), then legacy DFD/serial order.
    cases = list(
        db.scalars(
            tc_stmt.order_by(
                TestCase.sequence_index.is_(None), TestCase.sequence_index,
                TestCase.dfd_order, TestCase.serial_no, TestCase.case_id,
            )
        ).all()
    )

    # Map scripts, locators, and open clarifications for honest readiness checks
    scripts_by_case = {
        s.case_id: s
        for s in db.scalars(
            select(GeneratedScript).where(GeneratedScript.project_id == project_id, GeneratedScript.platform == platform)
        ).all()
    }
    verified_cases = {
        loc.case_id
        for loc in db.scalars(
            select(Locator).where(
                Locator.project_id == project_id,
                Locator.platform == platform,
                Locator.verification_status == "verified",
                Locator.case_id.is_not(None),
            )
        ).all()
    }
    open_clarifs_by_screen: dict[int, list[str]] = {}
    for q in db.scalars(
        select(QAClarification).where(QAClarification.project_id == project_id, QAClarification.status == "open")
    ).all():
        if q.screen_id is not None:
            open_clarifs_by_screen.setdefault(q.screen_id, []).append(f"QA-{q.id:04d}")

    # Group cases by screen_id and classify
    cases_by_screen: dict[int | None, list[dict[str, Any]]] = {}
    classifications: dict[str, str] = {}
    blocked_cases: list[dict[str, Any]] = []
    platform_mismatched_cases: list[dict[str, Any]] = []
    manual_cases: list[str] = []

    from app.services.navigation_completeness import STATUS_COMPLETE, STATUS_NOT_APPLICABLE, validate_case
    from app.services.test_case_sequence import build_sequence_context, reasons_for, validate_sequence_case

    nav_ctx = build_sequence_context(db, project_id, platform=platform)
    nav_path_counts: dict[str, int] = {}
    tc_seq_counts: dict[str, int] = {}
    screen_by_name = {(s.name or "").strip().lower(): s.id for s in screens.values()}
    from app.services.universal_tc_rules import is_active_case

    for tc in cases:
        if not is_active_case(tc):
            blocked_cases.append(
                {
                    "case_id": tc.case_id,
                    "title": tc.title,
                    "module": tc.module,
                    "blockers": ["Superseded historical test case — excluded from execution."],
                }
            )
            continue
        cls = classify_test_case(tc)
        classifications[tc.case_id] = cls
        sid = tc.screen_id
        if sid is None and tc.module:
            sid = screen_by_name.get(tc.module.strip().lower())
        script = scripts_by_case.get(tc.case_id)
        blockers: list[str] = []
        if cls == "manual_only":
            manual_cases.append(tc.case_id)
            continue
        if cls == "hardware_dependent":
            blockers.append("Hardware/printer prerequisite required")
        if (tc.approval_status or "draft") != "approved":
            blockers.append("Test case not yet QA-approved")
        if not script or not script.syntax_valid:
            blockers.append("No syntax-valid Appium Python script generated")
        else:
            try:
                sem = json.loads(script.semantic_json or "{}")
            except Exception:
                sem = {}
            if isinstance(sem, dict) and sem.get("coverage_status") == "no_automated_ui_coverage":
                blockers.append(
                    "No Automated UI Coverage (0 applicable elements with valid locators — excluded from executable suites)"
                )
            elif isinstance(sem, dict) and sem.get("blocked"):
                reasons = sem.get("blocked_reasons") or []
                blockers.append(
                    reasons[0] if reasons else "Script blocked on missing Figma Automation ID or unsupported step"
                )
        # Runtime pre-verification is optional diagnostic only — never blocks design-ready execution plans.
        if sid is not None and open_clarifs_by_screen.get(sid) and not (
            script and script.syntax_valid and not (json.loads(script.semantic_json or "{}") or {}).get("blocked")
        ):
            blockers.append(f"Pending QA clarifications: {', '.join(open_clarifs_by_screen[sid][:3])}")
        nav_v = validate_case(nav_ctx, tc)
        nav_path_counts[nav_v["status"]] = nav_path_counts.get(nav_v["status"], 0) + 1
        if nav_v["status"] == STATUS_NOT_APPLICABLE:
            platform_mismatched_cases.append(
                {
                    "case_id": tc.case_id,
                    "title": tc.title,
                    "module": tc.module,
                    "screen_id": sid,
                    "skip_reason": "PLATFORM_MISMATCH",
                    "reason": (nav_v.get("platform_applicability") or {}).get("reason")
                    or f"PLATFORM_MISMATCH: Not applicable on {platform}",
                }
            )
            continue
        if nav_v["status"] != STATUS_COMPLETE:
            refs = ", ".join(f"QA-{c:04d}" for c in nav_v["blocking_clarification_ids"][:3])
            blockers.append(
                f"NAV-PATH-001 navigation path {nav_v['status']}" + (f" ({refs})" if refs else "")
            )
        seq_v = validate_sequence_case(nav_ctx, tc)
        tc_seq_counts[seq_v["status"]] = tc_seq_counts.get(seq_v["status"], 0) + 1
        if seq_v["status"] != STATUS_COMPLETE:
            blockers.extend(reasons_for(nav_ctx, seq_v)[:2])

        entry = {
            "case_id": tc.case_id,
            "title": tc.title,
            "module": tc.module,
            "screen_id": sid,
            "classification": cls,
            "approval_status": tc.approval_status or "draft",
            "has_valid_script": bool(script and script.syntax_valid),
            "script_id": script.id if script else None,
            "runtime_verified_locators": tc.case_id in verified_cases,
            "nav_path_status": nav_v["status"],
            "sequence_index": tc.sequence_index,
            "sequence_source": seq_v["sequence_source"],
            "tc_seq_status": seq_v["status"],
            "element_extracted_total": seq_v.get("element_extracted_total", seq_v["element_total"]),
            "element_total": seq_v["element_total"],
            "elements_excluded_without_locator": seq_v.get("elements_excluded_without_locator", 0),
            "elements_blocked_for_automation": seq_v["elements_blocked_for_automation"],
            "blockers": blockers,
            "executable_ready": len(blockers) == 0,
        }
        if blockers:
            blocked_cases.append(entry)
        cases_by_screen.setdefault(sid, []).append(entry)

    # Build adjacency graph from confirmed NavFlows (loop-safe; track same-screen error validations separately)
    adj: dict[int, list[dict[str, Any]]] = {}
    same_screen_rules: dict[int, list[dict[str, Any]]] = {}
    in_deg: dict[int, int] = {sid: 0 for sid in screens}
    for e in edges:
        src = e.get("from_screen_id")
        dst = e.get("to_screen_id")
        if src in screens and dst in screens:
            if src != dst:
                adj.setdefault(src, []).append(e)
                in_deg[dst] = in_deg.get(dst, 0) + 1
            elif e.get("evidence") == "approved_kb_rule":
                same_screen_rules.setdefault(src, []).append(
                    {
                        "flow_id": e.get("id"),
                        "trigger_locator": e.get("trigger_locator"),
                        "action": e.get("action"),
                        "resolution_source": "Approved Knowledge Base Rule",
                        "expected_behavior": "Verify error message and confirm no unintended navigation occurs",
                    }
                )

    # Traverse continuous primary journey + alternative branch journeys (loop-safe)
    roots = _find_root_screens(screens, adj, in_deg)
    seq_entry = nav_ctx["sequence"]["entry_screen_id"]
    if seq_entry in screens:
        roots = [seq_entry] + [r for r in roots if r != seq_entry]
    visited_global: set[int] = set()
    journeys: list[dict[str, Any]] = []

    def _build_screen_unit(sid: int, via_edge: dict[str, Any] | None = None) -> dict[str, Any]:
        sc = screens[sid]
        sc_cases = cases_by_screen.get(sid, [])
        ui_cases = [c for c in sc_cases if c["classification"] == "screen_ui_verification"]
        preserving = [c for c in sc_cases if c["classification"] == "functional_state_preserving"]
        nav_cases = [c for c in sc_cases if c["classification"] == "navigation_transition"]
        state_changing = [c for c in sc_cases if c["classification"] in {"functional_state_changing", "negative_boundary"}]
        hardware = [c for c in sc_cases if c["classification"] == "hardware_dependent"]
        return {
            "screen_id": sid,
            "screen_name": sc.name,
            "screen_code": sc.screen_code,
            "is_transient_splash": "splash" in (sc.name or "").lower(),
            "arrived_via": (
                {
                    "flow_id": via_edge.get("id"),
                    "action": via_edge.get("action"),
                    "trigger_locator": via_edge.get("trigger_locator"),
                    "evidence": via_edge.get("evidence"),
                }
                if via_edge
                else {"flow_id": None, "action": "clean_app_launch", "trigger_locator": None, "evidence": "entry_point"}
            ),
            "execution_groups": {
                "1_screen_ui_verification": ui_cases,
                "2_functional_state_preserving": preserving,
                "3_navigation_transitions": nav_cases,
                "4_state_changing_or_branch": state_changing,
                "5_hardware_dependent": hardware,
            },
            "total_cases": len(sc_cases),
            "ready_cases": sum(1 for c in sc_cases if c["executable_ready"]),
            "same_screen_error_validations": same_screen_rules.get(sid, []),
            "state_restore_required_after": bool(state_changing),
        }

    # Primary continuous journeys from each root via BFS/chain without infinite loops
    for root in roots:
        if root in visited_global:
            continue
        journey_steps: list[dict[str, Any]] = []
        queue: deque[tuple[int, dict[str, Any] | None]] = deque([(root, None)])
        local_visited: set[int] = set()
        branch_triggers: list[tuple[int, dict[str, Any]]] = []

        while queue:
            sid, incoming = queue.popleft()
            if sid in local_visited:
                continue
            local_visited.add(sid)
            visited_global.add(sid)
            journey_steps.append(_build_screen_unit(sid, incoming))
            outgoing = adj.get(sid) or []
            if outgoing:
                # Follow primary edge on main journey; record alternative edges as separate branch journeys
                primary = outgoing[0]
                if primary["to_screen_id"] not in local_visited:
                    queue.append((primary["to_screen_id"], primary))
                for alt in outgoing[1:]:
                    branch_triggers.append((sid, alt))

        journeys.append(
            {
                "journey_id": f"J-{len(journeys) + 1:02d}",
                "kind": "primary_continuous",
                "name": f"Primary Journey from {screens[root].name}",
                "requires_clean_state": strategy in {"clean_run_start", "clean_per_journey"} or len(journeys) == 0,
                "preserves_state_between_steps": True,
                "reuse_verified_state": True,
                "steps": journey_steps,
            }
        )

        # Create explicit alternative branch journeys
        for src_id, alt_edge in branch_triggers:
            dst_id = alt_edge["to_screen_id"]
            if dst_id not in screens:
                continue
            visited_global.add(dst_id)
            journeys.append(
                {
                    "journey_id": f"J-{len(journeys) + 1:02d}",
                    "kind": "alternative_branch",
                    "name": f"Branch: {screens[src_id].name} → {screens[dst_id].name}",
                    "requires_clean_state": strategy == "clean_per_journey",
                    "replay_prerequisite_screen_id": src_id,
                    "preserves_state_between_steps": True,
                    "steps": [_build_screen_unit(dst_id, alt_edge)],
                }
            )

    # Unconnected screens that still have test cases
    unconnected_steps = [
        _build_screen_unit(sid, None)
        for sid in sorted(screens.keys())
        if sid not in visited_global and cases_by_screen.get(sid)
    ]
    if unconnected_steps:
        journeys.append(
            {
                "journey_id": f"J-{len(journeys) + 1:02d}",
                "kind": "unconnected_screens_pending_nav",
                "name": "Screens Awaiting Confirmed Navigation",
                "requires_clean_state": True,
                "preserves_state_between_steps": False,
                "steps": unconnected_steps,
            }
        )

    unmapped_cases = cases_by_screen.get(None, [])
    summary = {
        "total_cases_considered": len(cases),
        "automated_candidates": len(cases) - len(manual_cases),
        "manual_only_cases": len(manual_cases),
        "executable_ready_cases": sum(1 for c in (x for lst in cases_by_screen.values() for x in lst) if c["executable_ready"]),
        "blocked_cases": len(blocked_cases),
        "platform_mismatched_cases": len(platform_mismatched_cases),
        "unmapped_screen_cases": len(unmapped_cases),
        "journey_count": len(journeys),
        "resolved_nav_edges_used": len(edges),
        "unresolved_nav_edges": len(graph.get("unresolved_connections") or []),
        "reset_strategy": strategy,
        "nav_path_rule": "NAV-PATH-001",
        "nav_path_status_counts": nav_path_counts,
        "tc_seq_rule": "TC-SEQ-001",
        "tc_seq_status_counts": tc_seq_counts,
        "by_classification": {
            cls: sum(1 for v in classifications.values() if v == cls)
            for cls in sorted(set(classifications.values()))
        },
    }

    plan_id = f"plan-{uuid.uuid4().hex[:10]}"
    if persist:
        row = ExecutionPlan(
            plan_id=plan_id,
            project_id=project_id,
            platform=platform,
            reset_strategy=strategy,
            journeys_json=json.dumps(journeys, ensure_ascii=False),
            classifications_json=json.dumps(classifications, ensure_ascii=False),
            blocked_cases_json=json.dumps(blocked_cases, ensure_ascii=False),
            summary_json=json.dumps(summary, ensure_ascii=False),
            created_by=actor,
        )
        db.add(row)
        db.commit()

    return {
        "plan_id": plan_id,
        "project_id": project_id,
        "platform": platform,
        "reset_strategy": strategy,
        "summary": summary,
        "journeys": journeys,
        "blocked_cases": blocked_cases,
        "platform_mismatched_cases": platform_mismatched_cases,
        "manual_only_cases": manual_cases,
        "unmapped_cases": unmapped_cases,
    }


def list_execution_plans(db: Session, project_id: int, limit: int = 15) -> list[dict[str, Any]]:
    rows = list(
        db.scalars(
            select(ExecutionPlan)
            .where(ExecutionPlan.project_id == project_id)
            .order_by(ExecutionPlan.created_at.desc())
            .limit(limit)
        ).all()
    )
    out = []
    for r in rows:
        out.append(
            {
                "plan_id": r.plan_id,
                "project_id": r.project_id,
                "platform": r.platform,
                "reset_strategy": r.reset_strategy,
                "summary": json.loads(r.summary_json) if r.summary_json else {},
                "journeys": json.loads(r.journeys_json) if r.journeys_json else [],
                "blocked_cases": json.loads(r.blocked_cases_json) if r.blocked_cases_json else [],
                "created_by": r.created_by,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
        )
    return out
