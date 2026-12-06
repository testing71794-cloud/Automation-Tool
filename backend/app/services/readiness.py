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

    if not cases_ready:
        gates["locators_verified"] = _gate("pending", ["Waiting for test_cases"])
    elif eligible_loc == 0:
        gates["locators_verified"] = _gate(
            "ready",
            ["No automation-eligible cases require locator verification (manual/hardware only or empty suite)"],
        )
    elif locator_verified >= eligible_loc:
        gates["locators_verified"] = _gate(
            "ready",
            [f"Verified locators for {locator_verified} case(s); {eligible_loc} automation-eligible"],
        )
    else:
        gates["locators_verified"] = _gate(
            "blocked",
            [
                f"{locator_verified}/{eligible_loc} automation-eligible case(s) have verified locators",
                "Import, discover, or verify locators before script execution",
            ],
        )

    if not cases_ready:
        gates["scripts_ready"] = _gate("pending", ["Waiting for test_cases"])
    elif eligible_loc == 0 and scripts_total == 0:
        gates["scripts_ready"] = _gate(
            "ready",
            ["No automation-eligible cases — script generation not required"],
        )
    elif scripts_syntax >= eligible_loc and eligible_loc > 0:
        gates["scripts_ready"] = _gate(
            "ready",
            [f"{scripts_syntax} case(s) with syntax-valid scripts for {eligible_loc} eligible case(s)"],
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
            ["Locator and script readiness gates satisfied — execution may be started via protected engine"],
        )
    else:
        reasons: list[str] = []
        for key in ("locators_verified", "scripts_ready"):
            if gates[key]["status"] != "ready":
                reasons.extend(gates[key]["reasons"])
        gates["execution_allowed"] = _gate("blocked", reasons or ["Upstream readiness gates not satisfied"])

    overall: GateStatus = "ready"
    if any(gates[k]["status"] == "blocked" for k in STAGE_KEYS):
        overall = "blocked"
    elif any(gates[k]["status"] == "pending" for k in STAGE_KEYS):
        overall = "pending"

    return {
        "project_id": pid,
        "project_name": project.name,
        "overall_status": overall,
        "gates": gates,
        "counts": {
            "figma_versions": figma_version_count,
            "screens": screen_count,
            "elements": element_count,
            "nav_flows": nav_flow_count,
            "test_cases": case_count,
            "automation_eligible": eligible_loc,
            "locators_verified_cases": locator_verified,
            "scripts_total_cases": scripts_total,
            "scripts_syntax_valid_cases": scripts_syntax,
        },
    }