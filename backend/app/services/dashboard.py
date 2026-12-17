from __future__ import annotations

import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from threading import Lock, Thread
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Element, Execution, ExecutionResult, GeneratedScript, Locator, NavFlow, Project, Screen, TestCase, WorkflowJob
from app.schemas import DashboardStats, ExecutionOut, LastRunStats
from app.services.devices import list_android_devices, list_ios_devices_via_host
from app.services.locator_management import summarize_locator_tiers
from app.services.nav_flows import build_nav_flow_graph

# Dashboard only needs a snapshot of connected devices. Probe ADB/Appium in the
# background so an unavailable device host cannot hold Dashboard/Workflow open.
_DASHBOARD_DEVICE_CACHE: dict[str, Any] = {
    "at": 0.0,
    "devices": [],
    "status": "not_checked",
    "checked_at": None,
    "refreshing": False,
}
_DASHBOARD_DEVICE_TTL_S = 20.0
_DASHBOARD_DEVICE_LOCK = Lock()


def _dashboard_connected_devices() -> list[Any]:
    now = time.monotonic()
    start_refresh = False
    with _DASHBOARD_DEVICE_LOCK:
        cached_at = float(_DASHBOARD_DEVICE_CACHE.get("at") or 0.0)
        if now - cached_at >= _DASHBOARD_DEVICE_TTL_S and not _DASHBOARD_DEVICE_CACHE["refreshing"]:
            _DASHBOARD_DEVICE_CACHE["refreshing"] = True
            _DASHBOARD_DEVICE_CACHE["status"] = "refreshing" if _DASHBOARD_DEVICE_CACHE["checked_at"] else "checking"
            start_refresh = True
        snapshot = list(_DASHBOARD_DEVICE_CACHE["devices"])

    if start_refresh:
        def refresh_inventory() -> None:
            try:
                devices = list_android_devices() + list_ios_devices_via_host()
                status = "checked"
            except Exception:
                devices = []
                status = "check_failed"
            with _DASHBOARD_DEVICE_LOCK:
                _DASHBOARD_DEVICE_CACHE.update(
                    at=time.monotonic(),
                    devices=devices,
                    status=status,
                    checked_at=datetime.now(timezone.utc).isoformat(),
                    refreshing=False,
                )
            # Refresh cached dashboard snapshots after device discovery completes.
            from app.services.dashboard_cache import invalidate_dashboard_cache

            invalidate_dashboard_cache()

        try:
            Thread(target=refresh_inventory, name="dashboard-device-inventory", daemon=True).start()
        except RuntimeError:
            with _DASHBOARD_DEVICE_LOCK:
                _DASHBOARD_DEVICE_CACHE["refreshing"] = False
                _DASHBOARD_DEVICE_CACHE["status"] = "check_failed"
    return snapshot


def _dashboard_device_inventory_state() -> dict[str, Any]:
    with _DASHBOARD_DEVICE_LOCK:
        status = _DASHBOARD_DEVICE_CACHE["status"]
        return {"status": status, "checked_at": _DASHBOARD_DEVICE_CACHE["checked_at"]}

_MANUAL_TAG_RE = re.compile(
    r"(?:^|[\s|,;|/_\-])manual(?:[\s\-_]*(?:qa|hardware|e2e|only))?(?:$|[\s|,;|/_\-])",
    re.IGNORECASE,
)


def _is_manual_only(tag: str | None, readiness: str | None) -> bool:
    """True when suite marks the case as manual-only (not Appium-eligible)."""
    for raw in (tag, readiness):
        text = (raw or "").strip()
        if not text:
            continue
        # Tokenize so readiness pipes like "smoke|locators_present" are checked per segment.
        for part in re.split(r"[|,;/]+", text):
            piece = part.strip()
            if not piece:
                continue
            if _MANUAL_TAG_RE.search(f" {piece} "):
                return True
    return False


def _pct(num: int, den: int) -> float:
    return round((num / den) * 100, 2) if den else 0.0


def build_dashboard(db: Session, project: Project, platform: str = "android") -> DashboardStats:
    pid = project.id
    in_project = TestCase.project_id == pid
    from app.services.universal_tc_rules import is_active_case

    all_tc_rows = list(db.scalars(select(TestCase).where(in_project)).all())
    active_tc_rows = [r for r in all_tc_rows if is_active_case(r)]
    active_ids = {r.case_id for r in active_tc_rows}
    total_cases = len(active_tc_rows)

    # Automation-eligible: exclude explicit Manual* tags/readiness (active only).
    automation_eligible = sum(
        1 for r in active_tc_rows if not _is_manual_only(r.automation_tag, r.automation_readiness)
    )

    automated = sum(1 for r in active_tc_rows if bool(r.has_script))

    active_scripts_stmt = (
        GeneratedScript.case_id.in_(active_ids) if active_ids else GeneratedScript.case_id.in_(["__none__"])
    )
    scripts_generated = (
        db.scalar(
            select(func.count(func.distinct(GeneratedScript.case_id))).where(
                GeneratedScript.project_id == pid,
                GeneratedScript.platform == platform,
                active_scripts_stmt,
            )
        )
        or 0
    )
    scripts_syntax_valid = (
        db.scalar(
            select(func.count(func.distinct(GeneratedScript.case_id))).where(
                GeneratedScript.project_id == pid,
                GeneratedScript.platform == platform,
                GeneratedScript.syntax_valid.is_(True),
                active_scripts_stmt,
            )
        )
        or 0
    )

    from app.services.locator_coverage import build_locator_coverage

    _loc_cov = build_locator_coverage(db, pid, platform=platform)
    cases_with_locators = int(_loc_cov.get("cases_with_locators", 0))
    locators_verified_cases = int(_loc_cov.get("cases_with_verified_locators", 0))

    figma_screens = db.scalar(select(func.count()).select_from(Screen).where(Screen.project_id == pid)) or 0
    figma_elements = (
        db.scalar(select(func.count()).select_from(Element).where(Element.project_id == pid)) or 0
    )
    nav_flows = db.scalar(select(func.count()).select_from(NavFlow).where(NavFlow.project_id == pid)) or 0

    status_col = TestCase.android_status if platform == "android" else TestCase.ios_status
    counts = dict(
        db.execute(select(status_col, func.count()).where(in_project).group_by(status_col)).all()
    )
    pending = int(counts.get("pending", 0))
    passed = int(counts.get("passed", 0))
    failed = int(counts.get("failed", 0))
    blocked = int(counts.get("blocked", 0))
    skipped = int(counts.get("skipped", 0)) + int(counts.get("not_executed", 0))

    executed = passed + failed + blocked + skipped
    # coverage_pct = script generation among eligible only (NOT verified automation).
    coverage_pct = _pct(scripts_generated, automation_eligible or total_cases)
    last_exec = db.scalar(
        select(Execution)
        .where(Execution.project_id == pid)
        .order_by(Execution.created_at.desc())
        .limit(1)
    )
    nav_failed_latest = 0
    if last_exec is not None:
        from app.models import ExecutionResult

        nav_failed_latest = int(
            db.scalar(
                select(func.count())
                .select_from(ExecutionResult)
                .where(
                    ExecutionResult.execution_id == last_exec.id,
                    ExecutionResult.status == "failed",
                    ExecutionResult.failure_kind.in_(("navigation_failure", "navigation")),
                )
            )
            or 0
        )
    product_valid = passed + max(0, failed - nav_failed_latest)
    pass_rate_pct = _pct(passed, product_valid) if product_valid else 0.0
    if last_exec:
        last_run = LastRunStats(
            run_id=last_exec.run_id,
            status=last_exec.status,
            platform=last_exec.platform,
            passed=int(last_exec.passed or 0),
            failed=int(last_exec.failed or 0),
            blocked=int(last_exec.blocked or 0),
            skipped=int(last_exec.skipped or 0),
            infra=int(last_exec.error_infra or 0),
            total=int(last_exec.total or 0),
            created_at=last_exec.created_at,
        )
        platform_skips = int(db.scalar(select(func.count()).select_from(ExecutionResult).where(
            ExecutionResult.execution_id == last_exec.id,
            ExecutionResult.status == "skipped",
            ExecutionResult.failure_kind == "platform_mismatch",
        )) or 0)
        last_run_den = max(0,
            last_run.passed + last_run.failed + last_run.blocked + last_run.skipped + last_run.infra - platform_skips
        )
        last_run_pass_pct = _pct(last_run.passed, last_run_den)
    else:
        last_run = LastRunStats()
        last_run_pass_pct = 0.0

    ratios = {
        "script_generation_pct": coverage_pct,
        "syntax_valid_pct": _pct(scripts_syntax_valid, scripts_generated),
        "locator_mapped_pct": _pct(cases_with_locators, total_cases),
        "locators_verified_pct": _pct(locators_verified_cases, total_cases),
        "verified_of_mapped_pct": _pct(locators_verified_cases, cases_with_locators),
        "suite_pass_rate_pct": pass_rate_pct,
        "last_run_pass_pct": last_run_pass_pct,
        # Explicitly NOT equal to has_script / scripts_generated:
        "runtime_passed_pct": _pct(passed, total_cases),
    }

    nav_graph = build_nav_flow_graph(db, pid)
    tiers_summary = summarize_locator_tiers(db, pid, platform=platform)
    approved_cases = sum(1 for r in active_tc_rows if (r.approval_status or "").strip().lower() == "approved")
    script_rows = list(
        db.scalars(
            select(GeneratedScript).where(
                GeneratedScript.project_id == pid,
                GeneratedScript.platform == platform,
                active_scripts_stmt,
            )
        ).all()
    )
    from app.services.script_readiness import compute_script_readiness

    script_readiness_counts = {
        "Design Ready / Pending Runtime Validation": 0,
        "Pending Developer ID Implementation": 0,
        "Draft": 0,
        "Blocked": 0,
        "Ready for Execution": 0,
        "Runtime Verified": 0,
        "No Automated UI Coverage": 0,
    }
    for sr in script_rows:
        st_val = compute_script_readiness(db, sr).value
        script_readiness_counts[st_val] = script_readiness_counts.get(st_val, 0) + 1
    active_jobs = (
        db.scalar(
            select(func.count())
            .select_from(WorkflowJob)
            .where(WorkflowJob.project_id == pid, WorkflowJob.status.in_(("running", "paused", "pending")))
        )
        or 0
    )
    total_executions = (
        db.scalar(select(func.count()).select_from(Execution).where(Execution.project_id == pid)) or 0
    )
    from app.models import QAClarification

    open_clarifications = (
        db.scalar(
            select(func.count())
            .select_from(QAClarification)
            .where(QAClarification.project_id == pid, QAClarification.status == "open")
        )
        or 0
    )
    total_clarifications = (
        db.scalar(select(func.count()).select_from(QAClarification).where(QAClarification.project_id == pid)) or 0
    )

    meta = {
        "device_inventory": _dashboard_device_inventory_state(),
        "workflow_counts": {
            "resolved_nav_edges": len(nav_graph["edges"]),
            "unresolved_nav_connections": len(nav_graph["unresolved_connections"]),
            "open_clarifications": int(open_clarifications),
            "total_clarifications": int(total_clarifications),
            "approved_test_cases": int(approved_cases),
            "draft_test_cases": int(max(0, total_cases - approved_cases)),
            "superseded_test_cases": int(len(all_tc_rows) - len(active_tc_rows)),
            "locator_tiers": tiers_summary["tiers"],
            "script_readiness": script_readiness_counts,
            "active_workflow_jobs": int(active_jobs),
            "total_executions": int(total_executions),
        },
        "definitions": {
            "total_cases": "Count of test_cases for the project.",
            "automation_eligible": (
                "Cases whose automation_tag/readiness is not Manual / Manual-QA / "
                "Manual-Hardware / Manual-E2E."
            ),
            "scripts_generated": (
                f"Distinct case_ids in generated_scripts for platform={platform}. "
                "Not runtime-verified."
            ),
            "scripts_syntax_valid": (
                f"Distinct case_ids in generated_scripts with syntax_valid=True "
                f"for platform={platform}."
            ),
            "cases_with_locators": "Distinct case_ids that have any locator row.",
            "locators_verified_cases": (
                "Distinct case_ids with ≥1 locator marked verification_status=verified. "
                "Not the same as has_script or android_status=passed."
            ),
            "figma_screens": "Count of screens rows.",
            "figma_elements": "Count of elements rows.",
            "nav_flows": "Count of nav_flows rows.",
            "last_run": "Most recent executions row counts (passed/failed/blocked/skipped/infra).",
            "automated": "Legacy: test_cases.has_script=True count. Do not treat as runtime-verified.",
            "passed": f"Suite-wide {platform}_status == passed (cumulative), not last-run only.",
            "coverage_pct": "Alias of ratios.script_generation_pct — not verified automation coverage.",
        },
        "denominators": {
            "script_generation_pct": "automation_eligible (fallback total_cases if eligible=0)",
            "syntax_valid_pct": "scripts_generated",
            "locator_mapped_pct": "total_cases",
            "locators_verified_pct": "total_cases",
            "verified_of_mapped_pct": "cases_with_locators",
            "suite_pass_rate_pct": "passed+failed+blocked+skipped (excludes pending)",
            "last_run_pass_pct": "last_run passed+failed+blocked+skipped+infra",
            "runtime_passed_pct": "total_cases",
            "coverage_pct": "same as script_generation_pct",
            "pass_rate_pct": "same as suite_pass_rate_pct",
        },
        "warnings": [
            "Do not treat scripts_generated or has_script as runtime-verified.",
            "Do not treat suite-wide passed as locator-verified automation.",
            "coverage_pct is script generation only — not overall automation coverage.",
        ],
    }

    module_rows = db.execute(
        select(TestCase.module, status_col, func.count())
        .where(in_project)
        .group_by(TestCase.module, status_col)
    ).all()
    module_map: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for module, status, count in module_rows:
        key = module or "Unassigned"
        module_map[key][status or "pending"] += count
    module_results = [
        {"module": module, "counts": dict(counts_)}
        for module, counts_ in sorted(module_map.items(), key=lambda x: x[0])
    ]

    recent = list(
        db.scalars(
            select(Execution)
            .where(Execution.project_id == pid)
            .order_by(Execution.created_at.desc())
            .limit(10)
        ).all()
    )
    trends = [
        {
            "run_id": e.run_id,
            "platform": e.platform,
            "passed": e.passed,
            "failed": e.failed,
            "blocked": e.blocked,
            "skipped": e.skipped,
            "infra": e.error_infra,
            "created_at": e.created_at.isoformat() if e.created_at else None,
            "status": e.status,
        }
        for e in reversed(recent)
    ]

    locator_rows = db.execute(
        select(Locator.verification_status, func.count())
        .where(Locator.project_id == pid)
        .group_by(Locator.verification_status)
    ).all()
    locator_summary = {status or "unknown": count for status, count in locator_rows}

    devices = _dashboard_connected_devices()
    return DashboardStats(
        project_id=pid,
        project_name=project.name,
        total=total_cases,
        automated=automated,
        pending=pending,
        passed=passed,
        failed=failed,
        blocked=blocked,
        skipped=skipped,
        coverage_pct=coverage_pct,
        pass_rate_pct=pass_rate_pct,
        total_cases=total_cases,
        automation_eligible=automation_eligible,
        scripts_generated=int(scripts_generated),
        scripts_syntax_valid=int(scripts_syntax_valid),
        locators_verified_cases=int(locators_verified_cases),
        cases_with_locators=int(cases_with_locators),
        figma_screens=int(figma_screens),
        figma_elements=int(figma_elements),
        nav_flows=int(nav_flows),
        last_run=last_run,
        ratios=ratios,
        meta=meta,
        connected_devices=[d.model_dump() for d in devices],
        recent_executions=[ExecutionOut.model_validate(e) for e in recent],
        module_results=module_results,
        trends=trends,
        locator_summary=locator_summary,
        last_updated=datetime.now(timezone.utc),
    )
