"""Figma Readiness Report — post-import validation with ownership (UX / Dev / QA / Portal).

Does not mark incomplete or unverified records as automation-ready. Supported screens
and cases may proceed independently; only affected cases are blocked.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import AppConfig, Element, Locator, NavFlow, Project, Screen, TestCase
from app.models.removal_filter import INCLUDE_REMOVED
from app.services.project_scope import get_scope_config, preview_scope
from app.services.screen_naming import read_naming_from_fingerprint

READINESS_REPORT_KEY = "figma_readiness_report_last"

OWNER_UX = "UX"
OWNER_DEV = "Development"
OWNER_QA = "QA"
OWNER_PORTAL = "Portal"


def _issue(
    *,
    code: str,
    title: str,
    owner: str,
    severity: str,
    count: int,
    items: list[dict[str, Any]] | None = None,
    corrective_action: str,
) -> dict[str, Any]:
    return {
        "code": code,
        "title": title,
        "owner": owner,
        "severity": severity,  # blocker | major | minor | info
        "count": count,
        "items": (items or [])[:50],
        "corrective_action": corrective_action,
        "blocks_automation": severity in {"blocker", "major"},
    }


def build_figma_readiness_report(db: Session, project_id: int) -> dict[str, Any]:
    project = db.get(Project, project_id)
    if project is None:
        raise ValueError(f"Project {project_id} not found")

    screens = list(db.scalars(select(Screen).where(Screen.project_id == project_id)).all())
    removed = list(
        db.scalars(
            select(Screen)
            .where(Screen.project_id == project_id, Screen.removed_at.isnot(None))
            .execution_options(**{INCLUDE_REMOVED: True})
        ).all()
    )
    elements = list(db.scalars(select(Element).where(Element.project_id == project_id)).all())
    locators = list(db.scalars(select(Locator).where(Locator.project_id == project_id)).all())
    nav_flows = list(db.scalars(select(NavFlow).where(NavFlow.project_id == project_id)).all())
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())

    scope_cfg = get_scope_config(db, project_id)
    scope_preview = preview_scope(db, project_id, scope_cfg)

    # --- Screen naming / modules ---
    ambiguous_modules: list[dict[str, Any]] = []
    unclassified: list[dict[str, Any]] = []
    for s in screens:
        naming = read_naming_from_fingerprint(s.fingerprint)
        entry = {
            "screen_id": s.id,
            "screen_code": s.screen_code,
            "name": s.name,
            "display_name": naming.get("display_name"),
            "functional_module": naming.get("functional_module"),
            "module_status": naming.get("module_status"),
        }
        if naming.get("module_status") == "ambiguous" or naming.get("functional_module") in {
            None,
            "Unclassified",
        }:
            ambiguous_modules.append(entry)
        if naming.get("functional_module") in {None, "Unclassified"}:
            unclassified.append(entry)

    # --- Automation IDs / locators ---
    els_by_screen: dict[int, list[Element]] = defaultdict(list)
    for el in elements:
        if el.screen_id is not None:
            els_by_screen[el.screen_id].append(el)

    screens_missing_ids: list[dict[str, Any]] = []
    interactive_missing: list[dict[str, Any]] = []
    all_missing_elements: list[dict[str, Any]] = []
    doc_overlay_screens: list[dict[str, Any]] = []
    _doc_markers = (
        "labeled navigation routes",
        "navigation routes",
        "navigation map",
        "documentation map",
        "flow arrows",
        "navigation overlay",
    )
    for s in screens:
        low_sname = (s.name or "").strip().lower()
        if any(m in low_sname for m in _doc_markers):
            doc_overlay_screens.append(
                {
                    "screen_id": s.id,
                    "screen_code": s.screen_code,
                    "figma_node_id": s.figma_node_id,
                    "name": s.name,
                    "reason": "Selected node is a documentation/navigation-arrow overlay, not a mobile app screen.",
                }
            )
        els = els_by_screen.get(s.id, [])
        with_key = [e for e in els if e.element_key and not _looks_like_node_id(e.element_key)]
        interactive = [
            e
            for e in els
            if (e.type or "").lower()
            in {"button", "link", "input", "checkbox", "toggle", "tab", "dropdown", "gesture_region", "list_item"}
        ]
        missing_ix = [
            e for e in interactive if not e.element_key or _looks_like_node_id(e.element_key)
        ]
        if els and not with_key:
            screens_missing_ids.append(
                {
                    "screen_id": s.id,
                    "screen_code": s.screen_code,
                    "figma_node_id": s.figma_node_id,
                    "name": s.name,
                    "element_count": len(els),
                }
            )
        for e in missing_ix:
            interactive_missing.append(
                {
                    "screen_id": s.id,
                    "screen_code": s.screen_code,
                    "screen_name": s.name,
                    "element_id": e.id,
                    "element_node_id": e.element_key if _looks_like_node_id(e.element_key) else None,
                    "name": e.name,
                    "type": e.type,
                    "element_key": e.element_key,
                    "owner": OWNER_DEV,
                    "reason": "Missing Automation ID annotation / TestID on interactive control.",
                }
            )
        for e in els:
            if not e.element_key or _looks_like_node_id(e.element_key):
                is_ix = e in missing_ix
                all_missing_elements.append(
                    {
                        "screen_id": s.id,
                        "screen_code": s.screen_code,
                        "screen_name": s.name,
                        "element_id": e.id,
                        "element_node_id": e.element_key if _looks_like_node_id(e.element_key) else None,
                        "name": e.name,
                        "type": e.type,
                        "interactive": is_ix,
                        "owner": OWNER_DEV if is_ix else OWNER_UX,
                        "reason": (
                            "Interactive control missing Automation ID / TestID."
                            if is_ix
                            else "Non-interactive element has Figma node ID only (manual verification supported; automation blocked)."
                        ),
                    }
                )

    # Duplicate / conflicting IDs (same value, same screen, different nodes)
    value_map: dict[tuple[int, str], list[Element]] = defaultdict(list)
    for el in elements:
        val = _locator_value(el)
        if val and el.screen_id is not None:
            value_map[(el.screen_id, val)].append(el)
    duplicates: list[dict[str, Any]] = []
    for (sid, val), group in value_map.items():
        if len(group) > 1:
            screen = next((s for s in screens if s.id == sid), None)
            duplicates.append(
                {
                    "screen_id": sid,
                    "screen_code": screen.screen_code if screen else None,
                    "automation_id": val,
                    "element_count": len(group),
                    "element_names": [g.name for g in group[:6]],
                }
            )

    # Nested instances without annotation
    nested_gaps = [
        {
            "screen_id": el.screen_id,
            "element_id": el.id,
            "name": el.name,
            "element_key": el.element_key,
        }
        for el in elements
        if (el.type or "").upper() == "INSTANCE"
        and (not el.element_key or _looks_like_node_id(el.element_key))
    ][:50]

    # --- Navigation ---
    resolved_nav = 0
    unresolved_nav = 0
    visual_route_candidates = 0
    prototype_reactions = 0
    unresolved_items: list[dict[str, Any]] = []
    for flow in nav_flows:
        steps = {}
        try:
            steps = json.loads(flow.steps_json or "{}")
        except Exception:
            steps = {}
        if isinstance(steps, dict) and (steps.get("superseded_by") or steps.get("kind") == "flow_starting_point"):
            continue
        evidence = (steps.get("evidence") or "").lower() if isinstance(steps, dict) else ""
        if evidence == "visual_navigation_route":
            visual_route_candidates += 1
        elif evidence == "figma_reaction":
            prototype_reactions += 1
        status = (steps.get("status") or steps.get("resolution_status") or "").lower() if isinstance(steps, dict) else ""
        has_dest = flow.to_screen_id is not None
        if has_dest and status not in {"unresolved", "ambiguous", "conflict"}:
            resolved_nav += 1
        else:
            unresolved_nav += 1
            if len(unresolved_items) < 40:
                unresolved_items.append(
                    {
                        "flow_key": flow.flow_key,
                        "from_screen_id": flow.from_screen_id,
                        "to_screen_id": flow.to_screen_id,
                        "evidence": evidence or None,
                        "status": status or ("missing_destination" if not has_dest else "unknown"),
                    }
                )

    # Read latest selected-node scope validation if persisted during ingest
    scope_validation: dict[str, Any] | None = None
    sv_row = db.scalar(
        select(AppConfig).where(
            AppConfig.project_id == project_id, AppConfig.key == "figma_scope_validation_last"
        )
    )
    if sv_row and sv_row.value:
        try:
            parsed_sv = json.loads(sv_row.value)
            if isinstance(parsed_sv, dict):
                scope_validation = parsed_sv
        except Exception:
            scope_validation = None

    # Launch-to-target reachability (from case automation_readiness / sequence)
    blocked_cases = [
        c
        for c in cases
        if (c.automation_readiness or "").lower() in {"blocked_by_qa", "blocked", "incomplete"}
        or (c.sequence_status or "").lower() == "blocked_by_qa"
    ]
    complete_cases = [
        c
        for c in cases
        if (c.automation_readiness or "").lower() in {"complete", "ready"}
        or (c.sequence_status or "").lower() == "complete"
    ]

    # Runtime verification
    verified_locs = [
        l
        for l in locators
        if (l.verification_status or "").lower() in {"verified", "runtime_verified", "pass"}
    ]
    extracted_locs = [
        l
        for l in locators
        if (l.source or "").lower() in {"figma_extract", "figma_draft", "developer_provided"}
        or (l.verification_status or "").lower() in {"figma_extracted", "unverified", "duplicate"}
    ]

    issues: list[dict[str, Any]] = []

    is_nav_only_scope = (
        len(screens) == 0
        and (
            visual_route_candidates > 0
            or (scope_validation or {}).get("status") == "navigation_only_scope"
        )
    )

    if is_nav_only_scope:
        issues.append(
            _issue(
                code="NAVIGATION_ONLY_SCOPE",
                title="Navigation-only scope; import actual screen frames",
                owner=OWNER_UX,
                severity="blocker",
                count=max(1, visual_route_candidates),
                items=(
                    [
                        {
                            "scope_node_id": (scope_validation or {}).get("scopeNodeId"),
                            "scope_node_name": (scope_validation or {}).get("scopeNodeName"),
                            "node_classification": "navigation_documentation",
                            "navigation_route_candidates": visual_route_candidates,
                            "reason": (scope_validation or {}).get("warning")
                            or "Navigation-only scope; import actual screen frames.",
                        }
                    ]
                ),
                corrective_action=(
                    "Navigation-only scope; import actual screen frames. "
                    "Select the parent section, flow container, or page containing actual mobile screens "
                    "(full file is not auto-fetched)."
                ),
            )
        )
    elif not screens:
        issues.append(
            _issue(
                code="NO_SCREENS",
                title="No screens imported",
                owner=OWNER_PORTAL,
                severity="blocker",
                count=0,
                corrective_action="Run Figma Import (live REST after rate-limit window, or JSON ingest).",
            )
        )

    if doc_overlay_screens:
        issues.append(
            _issue(
                code="DOCUMENTATION_ONLY_SCOPE",
                title="Documentation / navigation-arrow overlay imported as screen",
                owner=OWNER_UX,
                severity="blocker",
                count=len(doc_overlay_screens),
                items=doc_overlay_screens,
                corrective_action=(
                    "The selected Figma node is a navigation-arrow overlay, not a mobile UI screen. "
                    "Import the parent page or Ready for Dev section containing the actual app screens."
                ),
            )
        )

    if scope_cfg.get("enabled") and scope_preview["excluded_count"] == 0 and scope_preview["included_count"] == 0:
        issues.append(
            _issue(
                code="SCOPE_EMPTY",
                title="Scope enabled but matched zero screens",
                owner=OWNER_QA,
                severity="blocker",
                count=0,
                corrective_action="Review project scope include/exclude patterns or disable scope.",
            )
        )

    issues.append(
        _issue(
            code="AMBIGUOUS_MODULES",
            title="Ambiguous or unclassified functional modules",
            owner=OWNER_UX,
            severity="major" if ambiguous_modules else "info",
            count=len(ambiguous_modules),
            items=ambiguous_modules,
            corrective_action="Confirm functional module / preferred display name on Screen & Navigation Review.",
        )
    )
    issues.append(
        _issue(
            code="MISSING_AUTOMATION_IDS",
            title="Screens with no extractable Automation IDs / TestIDs",
            owner=OWNER_DEV,
            severity="major" if screens_missing_ids else "info",
            count=len(screens_missing_ids),
            items=screens_missing_ids,
            corrective_action=(
                "Add Dev Mode annotations in the format 'Automation ID: <id>', exact snake_case QA layer names, "
                "or a versioned developer locator document."
            ),
        )
    )
    issues.append(
        _issue(
            code="INTERACTIVE_MISSING_IDS",
            title="Interactive elements without Automation IDs",
            owner=OWNER_DEV,
            severity="major" if interactive_missing else "info",
            count=len(interactive_missing),
            items=interactive_missing,
            corrective_action="Annotate interactive controls; nested instances need instance-level or approved mapping.",
        )
    )
    issues.append(
        _issue(
            code="DUPLICATE_IDS_SAME_SCREEN",
            title="Conflicting Automation IDs on the same screen",
            owner=OWNER_DEV,
            severity="blocker" if duplicates else "info",
            count=len(duplicates),
            items=duplicates,
            corrective_action="Resolve so each Automation ID maps to one control in the same runtime view.",
        )
    )
    issues.append(
        _issue(
            code="NESTED_INSTANCE_GAPS",
            title="Nested component instances without Automation IDs",
            owner=OWNER_UX if nested_gaps else OWNER_PORTAL,
            severity="major" if nested_gaps else "info",
            count=len(nested_gaps),
            items=nested_gaps,
            corrective_action="Annotate instances or supply approved mapping — do not detach masters; never AI-invent locators.",
        )
    )
    issues.append(
        _issue(
            code="UNRESOLVED_NAVIGATION",
            title="Unresolved or incomplete navigation edges",
            owner=OWNER_UX,
            severity="major" if unresolved_nav else "info",
            count=unresolved_nav,
            items=unresolved_items,
            corrective_action="Complete prototype links or approve DFD/QA answers; do not assume adjacency.",
        )
    )
    issues.append(
        _issue(
            code="LAUNCH_PATH_BLOCKED",
            title="Test cases blocked on launch-to-target navigation",
            owner=OWNER_QA,
            severity="major" if blocked_cases else "info",
            count=len(blocked_cases),
            items=[
                {"case_id": c.case_id, "readiness": c.automation_readiness, "sequence": c.sequence_status}
                for c in blocked_cases[:40]
            ],
            corrective_action="Resolve NAV-PATH-001 blockers via Clarifications; supported cases may proceed independently.",
        )
    )

    scope_excluded = [
        {
            "screen_id": s.id,
            "screen_code": s.screen_code,
            "name": s.name,
            "reason": s.removed_reason,
        }
        for s in removed
        if (s.removed_reason or "").startswith("scope_exclude:")
    ]

    real_app_screens = [s for s in screens if s.id not in {d["screen_id"] for d in doc_overlay_screens}]
    manual_generation_ready = len(real_app_screens) > 0 and len(elements) > 0
    blocker_count = sum(1 for i in issues if i["severity"] == "blocker" and i["count"] > 0)
    major_count = sum(1 for i in issues if i["severity"] == "major" and i["count"] > 0)
    automation_ready = blocker_count == 0 and len(real_app_screens) > 0 and (
        len(verified_locs) > 0 or len([l for l in extracted_locs if (l.source or "") == "developer_provided"]) > 0
    )
    # Honest: never claim automation-ready solely because screens imported
    overall = "not_ready"
    if is_nav_only_scope or (len(real_app_screens) == 0 and len(doc_overlay_screens) > 0):
        overall = "navigation_only_scope"
    elif len(screens) == 0:
        overall = "not_imported"
    elif blocker_count > 0:
        overall = "blocked"
    elif major_count > 0:
        overall = "partial"
    elif len(complete_cases) > 0 and blocker_count == 0:
        overall = "ready_for_generation"
    else:
        overall = "imported_needs_review"

    import re
    from app.services.figma_api_parse import classify_locator_scope

    locators_by_scope = {"screen_id": 0, "container_id": 0, "element_id": 0}
    for loc in locators:
        notes_txt = loc.notes or ""
        m_sc = re.search(r"locator_scope=(screen_id|container_id|element_id)", notes_txt)
        scope_k = m_sc.group(1) if m_sc else (classify_locator_scope(loc.value) or "element_id")
        locators_by_scope[scope_k] = locators_by_scope.get(scope_k, 0) + 1

    report = {
        "project_id": project_id,
        "project_name": project.name,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "overall_status": overall,
        "design_readiness": {
            "status": "ready" if (len(real_app_screens) > 0 and blocker_count == 0 and unresolved_nav == 0) else ("partial" if len(real_app_screens) > 0 else "blocked"),
            "screens_active": len(real_app_screens),
            "locators_extracted": len(extracted_locs),
            "nav_resolved": resolved_nav,
            "nav_unresolved": unresolved_nav,
            "requires_device": False,
        },
        "runtime_readiness": {
            "status": "ready" if (len(verified_locs) > 0 and len(verified_locs) >= len(extracted_locs) and len(extracted_locs) > 0) else ("partial" if len(verified_locs) > 0 else "pending_runtime_validation"),
            "locators_runtime_verified": len(verified_locs),
            "locators_pending_verification": max(0, len(locators) - len(verified_locs)),
            "requires_device": True,
        },
        "scope_validation": scope_validation,
        "manual_generation_ready": manual_generation_ready,
        "automation_ready": automation_ready,
        "automation_ready_claimed": False,  # explicit: this report never auto-claims runtime readiness
        "missing_element_identifiers": all_missing_elements[:100],
        "missing_element_identifiers_total": len(all_missing_elements),
        "summary": {
            "screens_active": len(screens),
            "screens_removed": len(removed),
            "screens_scope_excluded": len(scope_excluded),
            "elements": len(elements),
            "locators_total": len(locators),
            "locators_extracted": len(extracted_locs),
            "locators_runtime_verified": len(verified_locs),
            "locators_by_scope": locators_by_scope,
            "locators_screen_ids": locators_by_scope["screen_id"],
            "locators_container_ids": locators_by_scope["container_id"],
            "locators_element_ids": locators_by_scope["element_id"],
            "nav_flows": resolved_nav + unresolved_nav,
            "nav_resolved": resolved_nav,
            "nav_unresolved": unresolved_nav,
            "navigation_route_candidates": visual_route_candidates,
            "prototype_interactions": prototype_reactions,
            "test_cases": len(cases),
            "cases_complete_path": len(complete_cases),
            "cases_blocked_path": len(blocked_cases),
            "scope_enabled": bool(scope_cfg.get("enabled")),
            "scope_preset": scope_cfg.get("preset"),
            "scope_included": scope_preview["included_count"],
            "scope_excluded": scope_preview["excluded_count"],
            "blocker_issues": blocker_count,
            "major_issues": major_count,
            "modules_detected": len({s.module_name for s in screens if s.module_name}),
            "flows_detected": len({s.flow_name for s in screens if s.flow_name}),
            "figma_file_key": project.figma_file_key,
        },
        "checks": {
            "project_release_scope": {
                "ok": bool(scope_cfg.get("enabled")) or len(screens) > 0,
                "detail": scope_preview,
            },
            "screen_names_modules": {
                "ok": len(ambiguous_modules) == 0,
                "ambiguous": len(ambiguous_modules),
                "unclassified": len(unclassified),
            },
            "automation_id_availability": {
                "ok": len(screens_missing_ids) == 0,
                "screens_without_ids": len(screens_missing_ids),
                "interactive_missing": len(interactive_missing),
            },
            "duplicate_conflicting_ids": {"ok": len(duplicates) == 0, "count": len(duplicates)},
            "nested_component_extraction": {"ok": len(nested_gaps) == 0, "gaps": len(nested_gaps)},
            "navigation_completeness": {
                "ok": unresolved_nav == 0 and len(nav_flows) > 0,
                "resolved": resolved_nav,
                "unresolved": unresolved_nav,
            },
            "launch_to_target_reachability": {
                "ok": len(blocked_cases) == 0 and len(cases) > 0,
                "complete": len(complete_cases),
                "blocked": len(blocked_cases),
            },
            "runtime_locator_verification": {
                "ok": len(verified_locs) > 0,
                "verified": len(verified_locs),
                "note": "Appium verify-only — never silently replace Figma/dev IDs",
            },
        },
        "issues": [i for i in issues if i["count"] > 0 or i["severity"] == "blocker"],
        "scope_excluded_retained": scope_excluded[:100],
        "owners": {
            OWNER_UX: [i for i in issues if i["owner"] == OWNER_UX and i["count"] > 0],
            OWNER_DEV: [i for i in issues if i["owner"] == OWNER_DEV and i["count"] > 0],
            OWNER_QA: [i for i in issues if i["owner"] == OWNER_QA and i["count"] > 0],
            OWNER_PORTAL: [i for i in issues if i["owner"] == OWNER_PORTAL and i["count"] > 0],
        },
        "notes": [
            "Incomplete or unverified records are never marked automation-ready by this report.",
            "Supported screens/cases may proceed independently; only affected cases are blocked.",
            "Physical device / live Figma validation requires explicit authorization.",
        ],
    }
    # Persist last report for UI resume
    payload = json.dumps(report, ensure_ascii=False)
    row = db.scalar(
        select(AppConfig).where(
            AppConfig.project_id == project_id, AppConfig.key == READINESS_REPORT_KEY
        )
    )
    if row:
        row.value = payload
        row.updated_at = datetime.now(timezone.utc)
    else:
        db.add(AppConfig(project_id=project_id, key=READINESS_REPORT_KEY, value=payload))
    db.commit()
    return report


def get_last_figma_readiness_report(db: Session, project_id: int) -> dict[str, Any] | None:
    row = db.scalar(
        select(AppConfig).where(
            AppConfig.project_id == project_id, AppConfig.key == READINESS_REPORT_KEY
        )
    )
    if not row or not row.value:
        return None
    try:
        data = json.loads(row.value)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _looks_like_node_id(value: str | None) -> bool:
    import re

    if not value:
        return False
    return bool(re.fullmatch(r"I?\d+:\d+(;\d+:\d+)*(#\d+)?", value.strip()))


def _locator_value(el: Element) -> str | None:
    key = (el.element_key or "").strip()
    if not key or _looks_like_node_id(key):
        return None
    if key.lower().startswith("uic-") or key.lower().startswith("scr-"):
        return None
    return key
