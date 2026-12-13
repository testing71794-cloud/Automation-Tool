"""Platform pipeline readiness gates — deterministic DB evidence only."""
from __future__ import annotations

from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Element,
    FigmaVersion,
    GeneratedScript,
    Locator,
    NavFlow,
    Project,
    Screen,
    TestCase,
)
from app.services.dashboard import _is_manual_only

GateStatus = Literal["ready", "blocked", "pending"]

STAGE_KEYS: tuple[str, ...] = (
    "figma_snapshot",
    "nav_graph",
    "test_cases",
    "locators_verified",
    "scripts_ready",
    "execution_allowed",
)


def _gate(status: GateStatus, reasons: list[str]) -> dict[str, Any]:
    return {"status": status, "reasons": [r for r in reasons if r]}


def _eligible_needing_locators(db: Session, project_id: int) -> int:
    rows = db.execute(
        select(TestCase.automation_tag, TestCase.automation_readiness).where(
            TestCase.project_id == project_id
        )
    ).all()
    count = 0
    for tag, readiness in rows:
        if _is_manual_only(tag, readiness):
            continue
        if "hardware" in (readiness or "").lower():
            continue
        count += 1
    return count


def build_readiness_gates(db: Session, project: Project) -> dict[str, Any]:
    pid = project.id
    screen_count = db.scalar(select(func.count()).select_from(Screen).where(Screen.project_id == pid)) or 0
    element_count = (
        db.scalar(select(func.count()).select_from(Element).where(Element.project_id == pid)) or 0
    )
    figma_version_count = (
        db.scalar(select(func.count()).select_from(FigmaVersion).where(FigmaVersion.project_id == pid)) or 0
    )
    nav_flow_count = db.scalar(select(func.count()).select_from(NavFlow).where(NavFlow.project_id == pid)) or 0
    case_count = db.scalar(select(func.count()).select_from(TestCase).where(TestCase.project_id == pid)) or 0
    locator_verified = (
        db.scalar(
            select(func.count(func.distinct(Locator.case_id))).where(
                Locator.project_id == pid,
                Locator.verification_status == "verified",
                Locator.case_id.is_not(None),
                Locator.case_id != "",
            )
        )
        or 0
    )
    scripts_syntax = (
        db.scalar(
            select(func.count(func.distinct(GeneratedScript.case_id))).where(
                GeneratedScript.project_id == pid,
                GeneratedScript.syntax_valid.is_(True),
            )
        )
        or 0
    )
    scripts_total = (
        db.scalar(
            select(func.count(func.distinct(GeneratedScript.case_id))).where(
                GeneratedScript.project_id == pid,
            )
        )
        or 0
    )
    eligible_loc = _eligible_needing_locators(db, pid)

    gates: dict[str, dict[str, Any]] = {}

    if screen_count > 0:
        gates["figma_snapshot"] = _gate(
            "ready",
            [f"{screen_count} screen(s), {element_count} element(s), {figma_version_count} Figma version row(s)"],
        )
    elif project.figma_file_key or project.figma_file_url:
        gates["figma_snapshot"] = _gate(
            "blocked",
            ["Figma file configured but no ingested screens in database — run ingest/fetch"],
        )
    else:
        gates["figma_snapshot"] = _gate(
            "blocked",
            ["No Figma screens in database — configure Figma and ingest an export"],
        )

    figma_ready = gates["figma_snapshot"]["status"] == "ready"

    if not figma_ready:
        gates["nav_graph"] = _gate("pending", ["Waiting for figma_snapshot"])
    elif nav_flow_count > 0:
        gates["nav_graph"] = _gate("ready", [f"{nav_flow_count} navigation flow row(s)"])
    else:
        gates["nav_graph"] = _gate(
            "blocked",
            ["Screens present but no nav_flows — seed DFD map or create flows"],
        )

    if not figma_ready:
        gates["test_cases"] = _gate("pending", ["Waiting for figma_snapshot"])
    elif case_count > 0:
        gates["test_cases"] = _gate("ready", [f"{case_count} test case row(s) in project"])
    elif element_count > 0:
        gates["test_cases"] = _gate(
            "blocked",
            ["Design elements exist but no test cases — generate or import suite"],
        )
    else:
        gates["test_cases"] = _gate("blocked", ["No test cases in database"])

    cases_ready = gates["test_cases"]["status"] == "ready"

    from app.services.locator_coverage import build_locator_coverage
    from app.services.nav_flows import build_nav_flow_graph
    from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness

    nav_graph = build_nav_flow_graph(db, pid)
    resolved_nav = len(nav_graph.get("edges") or [])
    unresolved_nav = len(nav_graph.get("unresolved_connections") or [])
    nav_total = resolved_nav + unresolved_nav

    loc_cov = build_locator_coverage(db, pid, platform="android")
    cases_mapped = int(loc_cov.get("cases_with_locators", 0))
    cases_manual_or_gesture = int(loc_cov.get("cases_manual_or_gesture", 0))
    total_loc_records = int(loc_cov.get("total", 0))
    unique_loc_ids = int(loc_cov.get("unique_locator_ids", 0))
    runtime_verified_locs = int(loc_cov.get("verified", 0))
    missing_mandatory = int(loc_cov.get("missing_element_count", 0))

    approved_cases = (
        db.scalar(
            select(func.count())
            .select_from(TestCase)
            .where(TestCase.project_id == pid, TestCase.approval_status == "approved")
        )
        or 0
    )

    script_rows = list(
        db.scalars(
            select(GeneratedScript).where(
                GeneratedScript.project_id == pid, GeneratedScript.platform == "android"
            )
        ).all()
    )
    design_ready_scripts = 0
    exec_ready_scripts = 0
    runtime_verified_scripts = 0
    blocked_scripts = 0
    no_ui_coverage_scripts = 0
    for sr in script_rows:
        st = compute_script_readiness(db, sr)
        if st == ScriptReadinessStatus.RUNTIME_VERIFIED:
            runtime_verified_scripts += 1
            exec_ready_scripts += 1
            design_ready_scripts += 1
        elif st == ScriptReadinessStatus.READY_FOR_EXECUTION:
            exec_ready_scripts += 1
            design_ready_scripts += 1
        elif st == ScriptReadinessStatus.DESIGN_READY:
            design_ready_scripts += 1
        elif st == ScriptReadinessStatus.NO_AUTOMATED_UI_COVERAGE:
            no_ui_coverage_scripts += 1
        elif st in (ScriptReadinessStatus.BLOCKED, ScriptReadinessStatus.PENDING_DEVELOPER_ID):
            blocked_scripts += 1  # not runnable until the developer/Figma Automation ID exists

    if not cases_ready:
        gates["locators_verified"] = _gate("pending", ["Waiting for test_cases"])
    elif eligible_loc == 0:
        gates["locators_verified"] = _gate(
            "ready",
            ["No automation-eligible cases require locators (manual/hardware only or empty suite)"],
        )
    elif total_loc_records > 0 and (cases_mapped + cases_manual_or_gesture) >= case_count and missing_mandatory == 0:
        gates["locators_verified"] = _gate(
            "ready",
            [
                f"{cases_mapped} mapped + {cases_manual_or_gesture} gesture/splash of {case_count} case(s) "
                f"({total_loc_records} Figma/developer IDs; runtime validation is optional and runs automatically during execution)",
            ],
        )
    elif total_loc_records > 0 and cases_mapped > 0:
        gates["locators_verified"] = _gate(
            "ready",
            [
                f"{cases_mapped}/{case_count} case(s) mapped to authoritative Figma/developer IDs "
                f"({missing_mandatory} missing mandatory element ID(s))",
            ],
        )
    else:
        gates["locators_verified"] = _gate(
            "blocked",
            [
                f"0/{eligible_loc} automation-eligible case(s) have mapped Figma/developer locators",
                "Extract Figma automation IDs or upload a developer locator document",
            ],
        )

    if not cases_ready:
        gates["scripts_ready"] = _gate("pending", ["Waiting for test_cases"])
    elif eligible_loc == 0 and scripts_total == 0:
        gates["scripts_ready"] = _gate(
            "ready",
            ["No automation-eligible cases — script generation not required"],
        )
    elif design_ready_scripts > 0 or (scripts_syntax >= eligible_loc and eligible_loc > 0):
        gates["scripts_ready"] = _gate(
            "ready",
            [
                f"{design_ready_scripts or scripts_syntax} design-ready syntax-valid Appium Python script(s) "
                f"({blocked_scripts} blocked on missing Figma IDs or hardware)",
            ],
        )
    elif scripts_total > 0:
        gates["scripts_ready"] = _gate(
            "blocked",
            [
                f"{scripts_syntax}/{eligible_loc or scripts_total} eligible case(s) have syntax-valid scripts",
                "Generate or fix scripts before execution",
            ],
        )
    else:
        gates["scripts_ready"] = _gate(
            "blocked",
            [f"0 scripts for {eligible_loc} automation-eligible case(s)"],
        )

    upstream_ready = all(
        gates[k]["status"] == "ready"
        for k in ("locators_verified", "scripts_ready")
    )
    if not cases_ready:
        gates["execution_allowed"] = _gate("pending", ["Waiting for test_cases"])
    elif upstream_ready:
        gates["execution_allowed"] = _gate(
            "ready",
            [
                "Design-ready Appium Python scripts available — device/Appium connectivity and locator availability "
                "are validated automatically during authorized execution"
            ],
        )
    else:
        reasons: list[str] = []
        for key in ("locators_verified", "scripts_ready"):
            if gates[key]["status"] != "ready":
                reasons.extend(gates[key]["reasons"])
        gates["execution_allowed"] = _gate("blocked", reasons or ["Upstream design readiness gates not satisfied"])

    overall: GateStatus = "ready"
    if any(gates[k]["status"] == "blocked" for k in STAGE_KEYS):
        overall = "blocked"
    elif any(gates[k]["status"] == "pending" for k in STAGE_KEYS):
        overall = "pending"

    def _pct(a: int, b: int) -> float:
        return round((a / b) * 100.0, 1) if b else 0.0

    dimensions: dict[str, dict[str, Any]] = {
        "figma_extraction_completeness": {
            "label": "Figma Extraction Completeness",
            "phase": "design_time",
            "status": "ready" if screen_count > 0 and element_count > 0 else "blocked",
            "ready_count": screen_count,
            "total_count": screen_count,
            "pct": 100.0 if screen_count > 0 else 0.0,
            "detail": f"{screen_count} screen(s), {element_count} element(s), {total_loc_records} Figma locator record(s) ({unique_loc_ids} unique IDs)",
        },
        "navigation_resolution": {
            "label": "Navigation Resolution",
            "phase": "design_time",
            "status": (
                "ready"
                if nav_total > 0 and unresolved_nav == 0
                else ("partial" if resolved_nav > 0 else "blocked")
            ),
            "ready_count": resolved_nav,
            "total_count": nav_total,
            "pct": _pct(resolved_nav, nav_total),
            "detail": f"{resolved_nav} resolved edge(s), {unresolved_nav} unresolved",
        },
        "design_time_locator_mapping": {
            "label": "Design-Time Locator Mapping",
            "phase": "design_time",
            "status": (
                "ready"
                if case_count > 0 and (cases_mapped + cases_manual_or_gesture) >= case_count
                else ("partial" if cases_mapped > 0 else "blocked")
            ),
            "ready_count": cases_mapped + cases_manual_or_gesture,
            "total_count": case_count,
            "pct": _pct(cases_mapped + cases_manual_or_gesture, case_count),
            "detail": f"{cases_mapped} mapped + {cases_manual_or_gesture} gesture/splash of {case_count} case(s) (no device required)",
        },
        "test_case_completeness": {
            "label": "Test Case Completeness",
            "phase": "design_time",
            "status": (
                "ready"
                if case_count > 0 and approved_cases >= case_count
                else ("partial" if case_count > 0 else "blocked")
            ),
            "ready_count": int(approved_cases),
            "total_count": case_count,
            "pct": _pct(int(approved_cases), case_count),
            "detail": f"{approved_cases}/{case_count} approved case(s)",
        },
        "script_generation_readiness": {
            "label": "Script Generation Readiness",
            "phase": "design_time",
            "status": (
                "ready"
                if len(script_rows) > 0 and blocked_scripts == 0 and design_ready_scripts > 0
                else ("partial" if design_ready_scripts > 0 else "blocked")
            ),
            "ready_count": design_ready_scripts,
            "total_count": len(script_rows) or eligible_loc,
            "pct": _pct(design_ready_scripts, len(script_rows) or eligible_loc),
            "detail": (
                f"{design_ready_scripts}/{len(script_rows)} Design Ready / Pending Runtime Validation "
                f"({blocked_scripts} blocked on missing Figma IDs or path)"
            ),
        },
        "runtime_verification": {
            "label": "Optional Runtime Diagnostics",
            "phase": "runtime",
            "optional": True,
            "status": (
                "ready"
                if total_loc_records > 0 and runtime_verified_locs >= total_loc_records
                else ("partial" if runtime_verified_locs > 0 else "optional")
            ),
            "ready_count": runtime_verified_locs,
            "total_count": total_loc_records,
            "pct": _pct(runtime_verified_locs, total_loc_records),
            "detail": (
                f"{runtime_verified_locs}/{total_loc_records} locator(s) pre-verified on device "
                "(optional diagnostic only — locators are validated automatically during execution)"
            ),
        },
        "execution_readiness": {
            "label": "Runtime Execution Results",
            "phase": "runtime",
            "optional": False,
            "status": (
                "ready"
                if len(script_rows) > 0 and runtime_verified_scripts >= design_ready_scripts and design_ready_scripts > 0
                else ("partial" if runtime_verified_scripts > 0 else "pending")
            ),
            "ready_count": runtime_verified_scripts,
            "total_count": design_ready_scripts or len(script_rows) or eligible_loc,
            "pct": _pct(runtime_verified_scripts, design_ready_scripts or len(script_rows) or eligible_loc),
            "detail": (
                f"{design_ready_scripts} design-ready script(s) executable on connected device · "
                f"{runtime_verified_scripts} passed in live runs"
            ),
        },
    }

    design_dims = [d["status"] for d in dimensions.values() if d["phase"] == "design_time"]
    if all(s == "ready" for s in design_dims):
        design_readiness_status = "ready"
    elif any(s in {"ready", "partial"} for s in design_dims):
        design_readiness_status = "partial"
    else:
        design_readiness_status = "blocked"

    runtime_dims = [d["status"] for d in dimensions.values() if d["phase"] == "runtime"]
    if all(s == "ready" for s in runtime_dims):
        runtime_readiness_status = "ready"
    elif any(s == "partial" for s in runtime_dims):
        runtime_readiness_status = "partial"
    else:
        runtime_readiness_status = "pending_runtime_validation"

    return {
        "project_id": pid,
        "project_name": project.name,
        "overall_status": overall,
        "design_readiness_status": design_readiness_status,
        "runtime_readiness_status": runtime_readiness_status,
        "dimensions": dimensions,
        "gates": gates,
        "counts": {
            "figma_versions": figma_version_count,
            "screens": screen_count,
            "elements": element_count,
            "nav_flows": nav_flow_count,
            "nav_resolved": resolved_nav,
            "nav_unresolved": unresolved_nav,
            "test_cases": case_count,
            "approved_test_cases": int(approved_cases),
            "automation_eligible": eligible_loc,
            "cases_mapped": cases_mapped,
            "locators_total": total_loc_records,
            "locators_runtime_verified": runtime_verified_locs,
            "locators_verified_cases": locator_verified,
            "scripts_total_cases": scripts_total,
            "scripts_syntax_valid_cases": scripts_syntax,
            "scripts_design_ready": design_ready_scripts,
            "scripts_execution_ready": exec_ready_scripts,
            "scripts_runtime_verified": runtime_verified_scripts,
            "scripts_blocked": blocked_scripts,
            "scripts_no_ui_coverage": no_ui_coverage_scripts,
        },
    }