"""Compatible additive execution adapter for validated generated Appium Python scripts.

Preserves the protected execution engine (executor.py, session.py, nav.py, devices.py) untouched.
Reuses devices.preflight, devices.parse_installed_packages, and reports.generate_all_reports.
Never launches apps or device sessions unless authorize_device=True and preflight passes.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any, Callable, Iterator

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal
from app.models import AppConfig, Execution, ExecutionResult, GeneratedScript, KnowledgeRecord, Project, Screen, TestCase
from app.services.devices import (
    list_android_devices,
    list_ios_devices_via_host,
    parse_installed_packages,
    preflight,
    resolve_android_launch_activity,
)
from app.services.reports import generate_all_reports
from app.services.script_generator import (
    _write_conftest,
    cleanup_stale_and_duplicate_scripts,
    ensure_helpers,
    generate_script_for_case,
    is_case_manual_only,
    is_script_stale,
    validate_script_bundle_compatibility,
)
from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness

_PROGRESS_LOCK = threading.Lock()
_PROGRESS: dict[str, dict[str, Any]] = {}
_UDID_LOCKS_GUARD = threading.Lock()
_UDID_LOCKS: dict[str, threading.Lock] = {}
_ACTIVE_PROCS_LOCK = threading.Lock()
_ACTIVE_PROCS: dict[str, subprocess.Popen[str]] = {}
_ACTIVE_WORKERS: set[str] = set()
_CANCELLED_RUNS: set[str] = set()


class ExecutionConflictError(RuntimeError):
    """Raised when a duplicate execution is initiated for an already-active run."""


def _ensure_no_duplicate_active_execution(
    db: Session,
    *,
    project_id: int | None = None,
    platform: str | None = None,
    device_udid: str | None = None,
) -> None:
    """Device-level exclusivity only — never a global or project/platform lock.

    Concurrent Android+iOS runs and multi-device same-platform runs are allowed.
    A second run is refused only when the same physical UDID is already owned.
    """
    if not device_udid:
        # Without a concrete UDID there is no device ownership to conflict with.
        # Slot acquisition later still requires an explicit UDID before Appium launch.
        return

    from app.services.appium_session_manager import GLOBAL_SLOT_MANAGER

    active_slot = next(
        (s for s in GLOBAL_SLOT_MANAGER.list_active_slots() if s.get("udid") == device_udid),
        None,
    )
    if active_slot:
        raise ExecutionConflictError(
            f"Device '{device_udid}' is exclusively owned by run '{active_slot.get('run_id')}' "
            f"(platform={active_slot.get('platform')}, port={active_slot.get('port')}). "
            "Wait for completion or stop that run before starting another on this device."
        )

    q = (
        select(Execution)
        .where(
            Execution.device_udid == device_udid,
            Execution.status.in_(("queued", "pending", "running", "cancelling")),
        )
        .order_by(Execution.id.desc())
    )
    now = datetime.now(timezone.utc)
    for row in db.scalars(q).all():
        with _ACTIVE_PROCS_LOCK:
            in_worker = row.run_id in _ACTIVE_WORKERS or row.run_id in _ACTIVE_PROCS
        created = row.created_at
        if created is not None and created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        fresh_queued = (
            row.status in {"queued", "pending", "running", "cancelling"}
            and created is not None
            and (now - created).total_seconds() <= 45.0
        )
        if in_worker or fresh_queued:
            raise ExecutionConflictError(
                f"Execution run '{row.run_id}' is already {row.status} on device '{device_udid}'. "
                "Wait for completion or stop that run before starting another on this device."
            )


def _start_execution_worker_thread(run_id: str, worker_args: tuple[Any, ...]) -> None:
    """Spawn the daemon execution worker thread for a queued run."""
    t = threading.Thread(
        target=_execute_adapter_run,
        args=worker_args,
        daemon=True,
        name=f"script-adapter-{run_id}",
    )
    t.start()


def _cleanup_orphaned_execution(
    db: Session,
    *,
    execution_id: int | None,
    run_id: str,
    run_dir: Path | None = None,
) -> None:
    """Remove an unstarted queued Execution & its ExecutionResult rows if initiation fails."""
    if execution_id is None:
        return
    try:
        db.rollback()
        ex = db.get(Execution, execution_id)
        if ex and ex.status == "queued":
            db.query(ExecutionResult).where(ExecutionResult.execution_id == ex.id).delete()
            db.delete(ex)
            db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
    with _PROGRESS_LOCK:
        _PROGRESS.pop(run_id, None)
    if run_dir is not None:
        try:
            if run_dir.is_dir() and not any(run_dir.iterdir()):
                run_dir.rmdir()
        except Exception:  # noqa: BLE001
            pass


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    """Force-terminate a running pytest/Appium subprocess and its children."""
    try:
        if proc.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        else:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def cancel_active_adapter_run(run_id: str, db: Session | None = None) -> bool:
    """Immediately mark a run cancelled and terminate any active pytest/Appium subprocess."""
    with _ACTIVE_PROCS_LOCK:
        _CANCELLED_RUNS.add(run_id)
        proc = _ACTIVE_PROCS.get(run_id)
    killed = False
    if proc is not None:
        _kill_process_tree(proc)
        _append_log(run_id, f"[CANCELLED] Force-stopped active test process (pid={proc.pid})")
        killed = True
    # Also ensure DB status transitions immediately even if no subprocess is currently registered
    if db is not None:
        ex = db.scalar(select(Execution).where(Execution.run_id == run_id))
        if ex is not None and ex.status in {"queued", "pending", "running", "cancelling"}:
            ex.cancel_requested = True
            ex.status = "cancelled"
            ex.finished_at = _utcnow()
            for rem in db.scalars(
                select(ExecutionResult).where(
                    ExecutionResult.execution_id == ex.id,
                    ExecutionResult.status.in_(["pending", "queued", "running"]),
                )
            ).all():
                rem.status = "skipped"
                rem.message = "Cancelled by user"
                rem.finished_at = _utcnow()
            # Reconcile execution summary totals from persisted result rows so every selected case is accounted for.
            all_rows = list(
                db.scalars(select(ExecutionResult).where(ExecutionResult.execution_id == ex.id)).all()
            )
            if all_rows:
                ex.passed = sum(1 for row in all_rows if row.status == "passed")
                ex.failed = sum(1 for row in all_rows if row.status == "failed")
                ex.blocked = sum(1 for row in all_rows if row.status == "blocked")
                ex.skipped = sum(1 for row in all_rows if row.status in {"skipped", "aborted", "cancelled"})
                ex.error_infra = sum(1 for row in all_rows if row.status in {"error", "error_infra"})
            # Release device slot so another parallel run can acquire this UDID immediately.
            if ex.device_udid:
                try:
                    from app.services.appium_session_manager import GLOBAL_SLOT_MANAGER

                    GLOBAL_SLOT_MANAGER.release_slot(ex.device_udid, run_id)
                except Exception:  # noqa: BLE001
                    pass
            db.commit()
    _set_progress(run_id, status="cancelled")
    return killed


ACTIVE_EXECUTION_STATUSES = ("queued", "pending", "running", "cancelling")


def list_active_parallel_runs(
    db: Session,
    *,
    project_id: int | None = None,
    include_all_projects: bool = False,
) -> dict[str, Any]:
    """List independent active adapter/engine runs with progress, elapsed time, and slot ports.

    Portal navigation (platform/page/project) must not interrupt these workers — this is
    a read-only snapshot for the Active Runs panel and Stop controls.
    """
    from app.services.appium_session_manager import GLOBAL_SLOT_MANAGER

    q = (
        select(Execution)
        .where(Execution.status.in_(ACTIVE_EXECUTION_STATUSES))
        .order_by(Execution.created_at.desc())
    )
    if project_id is not None and not include_all_projects:
        q = q.where(Execution.project_id == project_id)
    rows = list(db.scalars(q.limit(100)).all())
    slots_by_run = {s.get("run_id"): s for s in GLOBAL_SLOT_MANAGER.list_active_slots()}
    now = datetime.now(timezone.utc)
    items: list[dict[str, Any]] = []
    with _ACTIVE_PROCS_LOCK:
        workers = set(_ACTIVE_WORKERS)
        procs = set(_ACTIVE_PROCS.keys())
    for ex in rows:
        prog = get_adapter_progress(ex.run_id) or {}
        started = ex.started_at or ex.created_at
        if started is not None and started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        elapsed_s = None
        if started is not None:
            elapsed_s = max(0.0, (now - started).total_seconds())
        total = int(ex.total or 0)
        completed = int(
            prog.get("completed")
            if prog.get("completed") is not None
            else (ex.passed or 0) + (ex.failed or 0) + (ex.blocked or 0) + (ex.skipped or 0) + (ex.error_infra or 0)
        )
        slot = slots_by_run.get(ex.run_id) or next(
            (s for s in slots_by_run.values() if s.get("udid") and s.get("udid") == ex.device_udid),
            None,
        )
        items.append(
            {
                "run_id": ex.run_id,
                "execution_id": ex.id,
                "project_id": ex.project_id,
                "platform": ex.platform,
                "device_udid": ex.device_udid,
                "device_name": ex.device_name,
                "batch_id": getattr(ex, "batch_id", None),
                "status": ex.status,
                "total": total,
                "completed": completed,
                "passed": int(prog.get("passed") if prog.get("passed") is not None else (ex.passed or 0)),
                "failed": int(prog.get("failed") if prog.get("failed") is not None else (ex.failed or 0)),
                "blocked": int(prog.get("blocked") if prog.get("blocked") is not None else (ex.blocked or 0)),
                "skipped": int(prog.get("skipped") if prog.get("skipped") is not None else (ex.skipped or 0)),
                "error_infra": int(
                    prog.get("error_infra") if prog.get("error_infra") is not None else (ex.error_infra or 0)
                ),
                "current_case": prog.get("current_case"),
                "elapsed_s": elapsed_s,
                "progress_pct": round((100.0 * completed / total), 1) if total > 0 else 0.0,
                "worker_alive": ex.run_id in workers or ex.run_id in procs,
                "cancel_requested": bool(ex.cancel_requested),
                "slot_port": (slot or {}).get("port"),
                "derived_data_path": (slot or {}).get("derived_data_path"),
                "appium_url": ex.appium_url,
                "started_at": started.isoformat() if started else None,
                "report_excel": ex.report_excel,
                "report_html": ex.report_html,
            }
        )
    return {
        "total_active": len(items),
        "items": items,
        "active_device_slots": GLOBAL_SLOT_MANAGER.list_active_slots(),
    }


@contextmanager
def _device_run_lock(udid: str) -> Iterator[None]:
    with _UDID_LOCKS_GUARD:
        lock = _UDID_LOCKS.setdefault(udid, threading.Lock())
    with lock:
        yield


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def get_adapter_progress(run_id: str) -> dict[str, Any] | None:
    with _PROGRESS_LOCK:
        snap = _PROGRESS.get(run_id)
        return dict(snap) if snap else None


def _set_progress(run_id: str, **fields: Any) -> None:
    with _PROGRESS_LOCK:
        entry = _PROGRESS.setdefault(run_id, {"run_id": run_id, "logs": []})
        entry.update(fields)


def _append_log(run_id: str, message: str) -> None:
    with _PROGRESS_LOCK:
        entry = _PROGRESS.setdefault(run_id, {"run_id": run_id, "logs": []})
        logs = entry.setdefault("logs", [])
        logs.append({"ts": _utcnow().strftime("%H:%M:%S"), "message": message})
        if len(logs) > 400:
            del logs[:-400]


def _case_sequence_sort_key(tc: TestCase | None, fallback_case_id: str) -> tuple[int, int, int, int, str]:
    """Deterministic approved Figma/DFD navigation sequence sort key (TC-SEQ-001)."""
    if tc is None:
        return (1, 10**9, 10**9, 10**9, fallback_case_id)
    has_seq = 0 if tc.sequence_index is not None else 1
    seq = int(tc.sequence_index) if tc.sequence_index is not None else 10**9
    dfd = int(tc.dfd_order) if tc.dfd_order is not None else 10**9
    serial = int(tc.serial_no) if tc.serial_no is not None else 10**9
    return (has_seq, seq, dfd, serial, tc.case_id or fallback_case_id)


def get_script_metrics_summary(db: Session, project_id: int, platform: str | None = None) -> dict[str, Any]:
    """Return accurate separated script metrics (active vs superseded, Android vs iOS, outdated)."""
    from app.services.universal_tc_rules import is_active_case

    all_cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    cases = [c for c in all_cases if is_active_case(c)]
    superseded_cases = len(all_cases) - len(cases)
    valid_ids = {c.case_id for c in cases}
    superseded_ids = {c.case_id for c in all_cases if c.case_id not in valid_ids}
    scripts = list(db.scalars(select(GeneratedScript).where(GeneratedScript.project_id == project_id)).all())

    seen_pairs: set[tuple[str, str]] = set()
    duplicates = 0
    orphans = 0
    superseded_scripts = 0
    outdated_scripts = 0
    android_cases: set[str] = set()
    ios_cases: set[str] = set()
    unique_cases: set[str] = set()
    for s in scripts:
        if s.case_id in superseded_ids:
            superseded_scripts += 1
            continue
        if s.case_id not in valid_ids:
            orphans += 1
            continue
        pair = (s.case_id, s.platform)
        if pair in seen_pairs:
            duplicates += 1
            continue
        seen_pairs.add(pair)
        unique_cases.add(s.case_id)
        try:
            sem = json.loads(s.semantic_json or "{}")
        except Exception:
            sem = {}
        if (s.syntax_message or "").startswith(("stale_superseded:", "outdated:")) or (
            isinstance(sem, dict) and sem.get("outdated") is True
        ):
            outdated_scripts += 1
        if s.platform == "android":
            android_cases.add(s.case_id)
        elif s.platform == "ios":
            ios_cases.add(s.case_id)

    approved_count = sum(1 for c in cases if (c.approval_status or "").lower() == "approved")
    from app.services.automation_eligibility import evaluate_platform_locator_eligibility

    eligibility_platforms = (str(platform).lower(),) if platform else ("android", "ios")
    eligible_by_platform = {plat: 0 for plat in eligibility_platforms}
    manual_only_count = 0
    eligible_any_platform = 0
    for case in cases:
        if (case.approval_status or "").lower() != "approved":
            continue
        statuses = {
            plat: evaluate_platform_locator_eligibility(db, case, platform=plat).get("status")
            for plat in eligibility_platforms
        }
        for plat, status in statuses.items():
            if status == "Automatable":
                eligible_by_platform[plat] += 1
        if any(status == "Automatable" for status in statuses.values()):
            eligible_any_platform += 1
        applicable_statuses = [status for status in statuses.values() if status != "Not Applicable"]
        if applicable_statuses and all(status == "Manual Only" for status in applicable_statuses):
            manual_only_count += 1
    eligible_count = eligible_by_platform.get(str(platform).lower(), eligible_any_platform) if platform else eligible_any_platform
    return {
        "project_id": project_id,
        "total_cases": len(cases),
        "superseded_cases": superseded_cases,
        "approved_cases": approved_count,
        "eligible_cases": eligible_count,
        "eligible_cases_by_platform": eligible_by_platform if platform is None else {str(platform).lower(): eligible_by_platform[str(platform).lower()]},
        "manual_only_cases": manual_only_count,
        "unique_cases_with_scripts": len(unique_cases),
        "android_scripts": len(android_cases),
        "ios_scripts": len(ios_cases),
        "total_script_files": len(seen_pairs),
        "outdated_scripts": outdated_scripts,
        "superseded_scripts": superseded_scripts,
        "duplicates_found": duplicates,
        "orphans_found": orphans,
    }


def get_script_readiness_platform_summary(db: Session, project_id: int, platform: str) -> dict[str, Any]:
    """Per-platform script readiness counts for Scripts page KPIs (SQLite-sourced, active-only)."""
    from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness
    from app.services.universal_tc_rules import is_active_case

    plat = str(platform or "android").lower()
    active_ids = {
        c.case_id
        for c in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all()
        if is_active_case(c)
    }
    all_script_rows = list(
        db.scalars(
            select(GeneratedScript).where(
                GeneratedScript.project_id == project_id,
                GeneratedScript.platform == plat,
            )
        ).all()
    )
    script_rows = [row for row in all_script_rows if row.case_id in active_ids]
    outdated_count = 0
    by_status: dict[str, int] = {}
    for row in script_rows:
        st_val = compute_script_readiness(db, row).value
        by_status[st_val] = by_status.get(st_val, 0) + 1
        try:
            sem = json.loads(row.semantic_json or "{}")
        except Exception:
            sem = {}
        if (row.syntax_message or "").startswith(("stale_superseded:", "outdated:")) or (
            isinstance(sem, dict) and sem.get("outdated") is True
        ):
            outdated_count += 1
    return {
        "platform": plat,
        "total": len(script_rows),
        "superseded_excluded": len(all_script_rows) - len(script_rows),
        "outdated_scripts": outdated_count,
        "design_ready": by_status.get(ScriptReadinessStatus.DESIGN_READY.value, 0),
        "ready_for_execution": by_status.get(ScriptReadinessStatus.READY_FOR_EXECUTION.value, 0),
        "runtime_verified": by_status.get(ScriptReadinessStatus.RUNTIME_VERIFIED.value, 0),
        "pending_developer_id": by_status.get(ScriptReadinessStatus.PENDING_DEVELOPER_ID.value, 0),
        "blocked": by_status.get(ScriptReadinessStatus.BLOCKED.value, 0),
        "not_applicable": by_status.get(ScriptReadinessStatus.NOT_APPLICABLE.value, 0),
        "no_ui_coverage": by_status.get(ScriptReadinessStatus.NO_AUTOMATED_UI_COVERAGE.value, 0),
        "draft": by_status.get(ScriptReadinessStatus.DRAFT.value, 0),
        "by_status": by_status,
    }


def _project_evidence_matches_package(db: Session, project: Project, candidate_pkg: str) -> bool:
    """True only when project name, screens, or KB records explicitly match the package brand token."""
    tokens = [t.lower() for t in candidate_pkg.split(".") if len(t) >= 4 and t.lower() not in {"com", "org", "net", "app", "android", "mobile", "global", "caglobal"}]
    if not tokens:
        return False
    corpus_parts = [project.name or "", project.slug or "", project.description or ""]
    corpus_parts.extend(
        s.name or "" for s in db.scalars(select(Screen).where(Screen.project_id == project.id).limit(25)).all()
    )
    corpus_parts.extend(
        k.title or "" for k in db.scalars(select(KnowledgeRecord).where(KnowledgeRecord.project_id == project.id).limit(25)).all()
    )
    corpus = " ".join(corpus_parts).lower()
    return any(tok in corpus for tok in tokens)


def _ios_bundle_collides_with_android_package(project: Project, bundle_id: str | None) -> bool:
    """True when an iOS bundle incorrectly reuses the project's Android package name."""
    bid = (bundle_id or "").strip()
    android_pkg = (project.app_package or "").strip()
    if not bid or not android_pkg:
        return False
    return bid == android_pkg


def _sanitize_ios_bundle_candidate(project: Project, bundle_id: str | None) -> str | None:
    """Drop iOS bundle values that are clearly Android package reuse — never invent a replacement."""
    bid = (bundle_id or "").strip() or None
    if not bid:
        return None
    if _ios_bundle_collides_with_android_package(project, bid):
        return None
    default_android = (settings.default_project_app_package or "").strip()
    if default_android and bid == default_android and (project.app_package or "").strip() == default_android:
        # Same Android default package string must not become the iOS bundle by coincidence of config reuse.
        return None
    return bid


def resolve_execution_app_config(
    db: Session,
    project: Project,
    *,
    platform: str = "android",
    device_udid: str | None = None,
    app_build_path: str | None = None,
) -> dict[str, Any]:
    """Auto-populate package, bundle ID, and launch activity from project config, build, or device.

    Read-only: inspects uploaded APK manifest and installed packages without launching any app.
    """
    from app.services.apk_inventory import inspect_apk
    from app.services.executor import _KNOWN_ANDROID_ACTIVITIES

    builds = list_project_app_builds(project.slug)
    platform_builds = [b for b in builds if b.get("platform") == platform]
    eff_build_path = app_build_path or (platform_builds[0]["path"] if platform_builds else None)

    apk_pkg: str | None = None
    apk_activity: str | None = None
    if platform == "android" and eff_build_path and Path(eff_build_path).is_file() and eff_build_path.lower().endswith(".apk"):
        try:
            inv = inspect_apk(Path(eff_build_path))
            apk_pkg = inv.get("package") or None
            apk_activity = inv.get("launch_activity") or None
        except Exception:
            pass

    saved_activity_cfg = db.scalar(
        select(AppConfig).where(AppConfig.project_id == project.id, AppConfig.key == "app_activity")
    )
    saved_activity = (saved_activity_cfg.value or "").strip() if saved_activity_cfg else None

    eff_package: str | None = None
    eff_activity: str | None = None
    eff_bundle: str | None = None
    sources: dict[str, str | None] = {
        "app_package": None,
        "app_activity": None,
        "bundle_id": None,
    }
    installed_candidates: list[str] = []

    if platform == "android":
        if app_build_path and apk_pkg:
            eff_package = apk_pkg
            sources["app_package"] = "uploaded_build"
        elif project.app_package:
            eff_package = project.app_package.strip()
            sources["app_package"] = "project_config"
        elif apk_pkg:
            eff_package = apk_pkg
            sources["app_package"] = "uploaded_build"

        # Read-only device package detection only when a connected device_udid is explicitly supplied
        # (keeps GET /api/execution/app-config instant when no device is connected or selected yet).
        probe_udid = (device_udid or "").strip() or None

        if probe_udid:
            try:
                installed = parse_installed_packages(probe_udid)
                proj_tokens = [
                    t.lower()
                    for t in (project.slug or "").replace("-", " ").split()
                    if len(t) >= 3
                ]
                default_pkg = (settings.default_project_app_package or "").strip()
                for pkg in installed:
                    low = pkg.lower()
                    if (eff_package and pkg == eff_package) or (default_pkg and pkg == default_pkg):
                        installed_candidates.insert(0, pkg)
                    elif proj_tokens and any(tok in low for tok in proj_tokens):
                        installed_candidates.append(pkg)
                installed_candidates = list(dict.fromkeys(installed_candidates))[:10]
                if not eff_package and installed_candidates:
                    if default_pkg and default_pkg in installed_candidates and _project_evidence_matches_package(db, project, default_pkg):
                        eff_package = default_pkg
                        sources["app_package"] = "installed_device"
                    elif proj_tokens:
                        eff_package = installed_candidates[0]
                        sources["app_package"] = "installed_device"
            except Exception:
                pass

        # Project-evidence matched default package (never leaks across unrelated projects)
        if not eff_package:
            default_pkg = (settings.default_project_app_package or "").strip()
            if default_pkg and _project_evidence_matches_package(db, project, default_pkg):
                eff_package = default_pkg
                sources["app_package"] = "project_evidence_default"

        # Resolve launch activity deterministically
        if app_build_path and apk_activity:
            eff_activity = apk_activity
            sources["app_activity"] = "uploaded_build"
        elif saved_activity:
            eff_activity = saved_activity
            sources["app_activity"] = "project_config"
        elif apk_activity:
            eff_activity = apk_activity
            sources["app_activity"] = "uploaded_build"
        elif eff_package and probe_udid:
            try:
                resolved = resolve_android_launch_activity(probe_udid, eff_package)
                if resolved:
                    eff_activity = resolved
                    sources["app_activity"] = "installed_device"
            except Exception:
                pass
        if not eff_activity and eff_package and eff_package in _KNOWN_ANDROID_ACTIVITIES:
            eff_activity = _KNOWN_ANDROID_ACTIVITIES[eff_package]
            sources["app_activity"] = "known_package"
    else:
        # iOS bundle ID is project-scoped and independent from Android package/activity.
        # Never fall back to settings.default_project_app_package (Android).
        cleaned = _sanitize_ios_bundle_candidate(project, project.bundle_id)
        if cleaned:
            eff_bundle = cleaned
            sources["bundle_id"] = "project_config"
        elif project.bundle_id and _ios_bundle_collides_with_android_package(project, project.bundle_id):
            sources["bundle_id"] = "rejected_android_package_reuse"

        probe_udid = (device_udid or "").strip() or None
        if probe_udid and not eff_bundle:
            try:
                from app.services.remote_ios import (
                    get_global_ios_ssh_user,
                    list_installed_ios_apps_via_ssh,
                    match_installed_ios_bundle,
                    resolve_ios_appium_url,
                )

                ios_url = resolve_ios_appium_url(db, project_id=project.id)
                listing = list_installed_ios_apps_via_ssh(
                    appium_url=ios_url,
                    device_udid=probe_udid,
                    ssh_user=get_global_ios_ssh_user(db),
                )
                apps = listing.get("apps") or []
                installed_candidates = [
                    str(a.get("bundle_id"))
                    for a in apps
                    if isinstance(a, dict) and a.get("bundle_id")
                ][:20]
                match = match_installed_ios_bundle(
                    apps,
                    configured_bundle_id=None,
                    project_name_hint=project.name or project.slug or "",
                )
                if match.get("matched") and match.get("bundle_id"):
                    eff_bundle = str(match["bundle_id"]).strip()
                    sources["bundle_id"] = "installed_device"
            except Exception:
                pass

    ios_remote_config = None
    if platform == "ios":
        from app.services.remote_ios import get_ios_execution_config

        ios_remote_config = get_ios_execution_config(db, project.id)

    return {
        "project_id": project.id,
        "project_name": project.name,
        "platform": platform,
        "app_package": eff_package if platform == "android" else None,
        "app_activity": eff_activity if platform == "android" else None,
        "bundle_id": eff_bundle if platform == "ios" else None,
        "app_build_path": eff_build_path,
        "appium_url": settings.default_appium_url if platform == "android" else (
            (ios_remote_config or {}).get("appium_url") or settings.ios_appium_url
        ),
        # Preferred hint only — Execution UI selection drives the actual run target.
        "device_udid": (
            (ios_remote_config or {}).get("preferred_device_udid")
            or (ios_remote_config or {}).get("device_udid")
        )
        if platform == "ios"
        else None,
        "url_scope": (ios_remote_config or {}).get("url_scope") if platform == "ios" else None,
        "sources": sources,
        "builds": platform_builds,
        "installed_candidates": installed_candidates,
        "android_package_collision": (
            _ios_bundle_collides_with_android_package(project, project.bundle_id)
            if platform == "ios"
            else False
        ),
    }


def list_project_app_builds(project_slug: str) -> list[dict[str, Any]]:
    """List uploaded APK/IPA builds stored under data/uploads/<project_slug>/."""
    base = settings.artifacts_dir.parent / "uploads" / project_slug
    if not base.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(base.iterdir(), key=lambda f: f.stat().st_mtime, reverse=True):
        if p.is_file() and p.suffix.lower() in {".apk", ".ipa", ".app", ".zip"}:
            st = p.stat()
            out.append(
                {
                    "filename": p.name,
                    "path": str(p),
                    "size_bytes": st.st_size,
                    "platform": "ios" if p.suffix.lower() in {".ipa", ".app"} else "android",
                    "uploaded_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                }
            )
    return out


def save_project_app_build(project_slug: str, filename: str, content: bytes) -> dict[str, Any]:
    safe_name = Path(filename or "app.apk").name
    if Path(safe_name).suffix.lower() not in {".apk", ".ipa", ".zip"}:
        raise ValueError("Unsupported build artifact; expected .apk, .ipa, or .zip")
    base = settings.artifacts_dir.parent / "uploads" / project_slug
    base.mkdir(parents=True, exist_ok=True)
    dest = base / safe_name
    dest.write_bytes(content)
    return {
        "filename": dest.name,
        "path": str(dest),
        "size_bytes": len(content),
        "platform": "ios" if dest.suffix.lower() == ".ipa" else "android",
        "uploaded_at": _utcnow().isoformat(),
    }


def validate_script_run_plan(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    case_ids: list[str] | None = None,
    script_ids: list[int] | None = None,
    device_udid: str | None = None,
    app_package: str | None = None,
    app_build_path: str | None = None,
    allow_draft: bool = False,
) -> dict[str, Any]:
    """Validate selected generated scripts in approved Figma/DFD sequence, excluding manual-only cases."""
    stmt = select(GeneratedScript).where(
        GeneratedScript.project_id == project_id,
        GeneratedScript.platform == platform,
    )
    if script_ids:
        stmt = stmt.where(GeneratedScript.id.in_(script_ids))
    elif case_ids:
        stmt = stmt.where(GeneratedScript.case_id.in_(case_ids))
    raw_scripts = list(db.scalars(stmt).all())

    tc_map: dict[str, TestCase] = {
        tc.case_id: tc
        for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all()
    }
    scripts = sorted(raw_scripts, key=lambda s: _case_sequence_sort_key(tc_map.get(s.case_id), s.case_id))

    executable: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    platform_mismatched: list[dict[str, Any]] = []
    excluded_manual: list[dict[str, Any]] = []

    from app.services.portal_platform import evaluate_case_platform_applicability

    screens_by_id = {
        s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
    }
    matched_case_ids: set[str] = set()
    for s in scripts:
        matched_case_ids.add(s.case_id)
        tc = tc_map.get(s.case_id)
        if tc is not None:
            plat_ev = evaluate_case_platform_applicability(tc, screens_by_id.get(tc.screen_id), platform=platform)
            if plat_ev.get("status") == "not_applicable":
                platform_mismatched.append(
                    {
                        "script_id": s.id,
                        "case_id": s.case_id,
                        "module": tc.module,
                        "case_title": tc.title,
                        "sequence_index": tc.sequence_index,
                        "skip_reason": "PLATFORM_MISMATCH",
                        "reason": f"PLATFORM_MISMATCH: {plat_ev.get('reason') or f'Not applicable on {platform}'}",
                    }
                )
                continue
            from app.services.automation_eligibility import evaluate_platform_locator_eligibility
            locator_ev = evaluate_platform_locator_eligibility(db, tc, platform=platform, screen=screens_by_id.get(tc.screen_id))
            if locator_ev.get("status") in {"Pending Locators", "Pending Automation Recipe"}:
                pending_recipe = locator_ev.get("status") == "Pending Automation Recipe"
                blocked.append({
                    "script_id": s.id,
                    "case_id": s.case_id,
                    "module": tc.module,
                    "case_title": tc.title,
                    "sequence_index": tc.sequence_index,
                    "skip_reason": "PENDING_AUTOMATION_RECIPE" if pending_recipe else "PENDING_LOCATORS",
                    "reason": locator_ev.get("reason"),
                })
                continue
        if tc is not None and is_case_manual_only(tc):
            excluded_manual.append(
                {
                    "script_id": s.id,
                    "case_id": s.case_id,
                    "module": tc.module,
                    "case_title": tc.title,
                    "sequence_index": tc.sequence_index,
                    "reason": "Manual-only verification case (excluded from Appium automation execution)",
                }
            )
            continue
        from app.services.universal_tc_rules import is_active_case

        if tc and not is_active_case(tc):
            blocked.append(
                {
                    "script_id": s.id,
                    "case_id": s.case_id,
                    "module": tc.module,
                    "case_title": tc.title,
                    "sequence_index": tc.sequence_index,
                    "reason": "Source test case was superseded; excluded from execution",
                }
            )
            continue
        if (s.syntax_message or "").startswith(("stale_superseded:", "outdated:")):
            blocked.append(
                {
                    "script_id": s.id,
                    "case_id": s.case_id,
                    "module": tc.module if tc else None,
                    "case_title": tc.title if tc else None,
                    "sequence_index": tc.sequence_index if tc else None,
                    "reason": "Script is outdated relative to revised test case or QA rule; regenerate before execution",
                }
            )
            continue
        readiness = compute_script_readiness(db, s)
        file_exists = Path(s.file_path).is_file()
        item = {
            "script_id": s.id,
            "case_id": s.case_id,
            "module": tc.module if tc else None,
            "case_title": tc.title if tc else None,
            "sequence_index": tc.sequence_index if tc else None,
            "file_path": s.file_path,
            "syntax_valid": s.syntax_valid,
            "readiness": readiness.value,
            "file_exists": file_exists,
        }
        if (
            not file_exists
            or not s.syntax_valid
            or readiness in {
                ScriptReadinessStatus.BLOCKED,
                ScriptReadinessStatus.PENDING_DEVELOPER_ID,
                ScriptReadinessStatus.NO_AUTOMATED_UI_COVERAGE,
            }
        ):
            item["reason"] = (
                "Script file missing on disk"
                if not file_exists
                else (
                    s.syntax_message
                    if not s.syntax_valid
                    else (
                        "No Automated UI Coverage: 0 applicable elements with valid locators (excluded from executable suites)"
                        if readiness == ScriptReadinessStatus.NO_AUTOMATED_UI_COVERAGE
                        else (
                            "Pending Developer ID Implementation: Figma Automation ID missing for a navigation trigger or screen anchor"
                            if readiness == ScriptReadinessStatus.PENDING_DEVELOPER_ID
                            else "Script readiness is Blocked (unsupported steps or missing locators)"
                        )
                    )
                )
            )
            blocked.append(item)
        elif readiness == ScriptReadinessStatus.NOT_APPLICABLE:
            platform_mismatched.append(
                {
                    **item,
                    "skip_reason": "PLATFORM_MISMATCH",
                    "reason": f"PLATFORM_MISMATCH: Case is not applicable on {platform}",
                }
            )
        elif readiness == ScriptReadinessStatus.DRAFT and not allow_draft:
            item["reason"] = "Script is Draft; regenerate or authorize execution with allow_draft"
            blocked.append(item)
        else:
            # Design Ready / Ready for Execution / Runtime Verified scripts are directly executable;
            # actual locator availability is validated automatically during Appium execution.
            # Ready for Execution clears controlled first-run validation with design-time
            # Figma/dev locators; only Runtime Verified means device evidence already exists.
            item["runtime_locator_validation"] = (
                "pre_verified"
                if readiness == ScriptReadinessStatus.RUNTIME_VERIFIED
                else "automatic_during_execution"
            )
            executable.append(item)

    # Also flag any explicitly requested case_ids that lack a script for `platform` solely due to platform mismatch
    if case_ids:
        for req_cid in case_ids:
            if req_cid in matched_case_ids:
                continue
            tc = tc_map.get(req_cid)
            if tc is None:
                continue
            plat_ev = evaluate_case_platform_applicability(tc, screens_by_id.get(tc.screen_id), platform=platform)
            if plat_ev.get("status") == "not_applicable":
                platform_mismatched.append(
                    {
                        "script_id": None,
                        "case_id": tc.case_id,
                        "module": tc.module,
                        "case_title": tc.title,
                        "sequence_index": tc.sequence_index,
                        "skip_reason": "PLATFORM_MISMATCH",
                        "reason": f"PLATFORM_MISMATCH: {plat_ev.get('reason') or f'Not applicable on {platform}'}",
                    }
                )

    from app.services.fixture_resolver import preflight_script_fixtures

    fix_pf = preflight_script_fixtures(db, project_id, executable)
    fix_pf_public = {k: v for k, v in fix_pf.items() if k != "resolved_env"}

    app_installed: bool | None = None
    if platform == "android" and device_udid and app_package:
        try:
            installed_pkgs = parse_installed_packages(device_udid)
            app_installed = app_package in installed_pkgs
        except Exception:
            app_installed = None

    build_exists = bool(app_build_path and Path(app_build_path).is_file())
    return {
        "project_id": project_id,
        "platform": platform,
        "total_selected": len(executable) + len(blocked) + len(platform_mismatched),
        "executable_count": len(executable),
        "blocked_count": len(blocked),
        "platform_mismatch_count": len(platform_mismatched),
        "excluded_manual_count": len(excluded_manual),
        "executable": executable,
        "blocked": blocked,
        "platform_mismatched": platform_mismatched,
        "excluded_manual": excluded_manual,
        "fixture_preflight": fix_pf_public,
        "app_package": app_package,
        "app_installed": app_installed,
        "app_build_path": app_build_path,
        "app_build_exists": build_exists,
    }


def prepare_execution_handoff(
    db: Session,
    project_id: int,
    *,
    scope: str = "selected",
    platform: str = "android",
    case_ids: list[str] | None = None,
    script_ids: list[int] | None = None,
    module: str | None = None,
    auto_generate_missing: bool = True,
    require_approved: bool = True,
) -> dict[str, Any]:
    """Validate eligible cases/scripts in approved Figma/DFD sequence, auto-generating missing/stale scripts.

    Never launches devices or Appium sessions. Excludes manual-only cases while keeping automatable gestures.
    """
    cleanup_stats = cleanup_stale_and_duplicate_scripts(db, project_id)

    resolved_case_ids: list[str] = list(dict.fromkeys(c.strip() for c in (case_ids or []) if c and c.strip()))
    if script_ids:
        script_rows = list(
            db.scalars(
                select(GeneratedScript).where(
                    GeneratedScript.project_id == project_id,
                    GeneratedScript.id.in_(script_ids),
                )
            ).all()
        )
        for sr in script_rows:
            if sr.case_id not in resolved_case_ids:
                resolved_case_ids.append(sr.case_id)

    tc_query = select(TestCase).where(TestCase.project_id == project_id)
    if scope == "selected":
        if not resolved_case_ids:
            return {
                "project_id": project_id,
                "platform": platform,
                "scope": scope,
                "module": module,
                "eligible_case_ids": [],
                "executable_case_ids": [],
                "executable_script_ids": [],
                "blocked_case_ids": [],
                "excluded_manual_cases": [],
                "excluded_unapproved_cases": [],
                "auto_generated_case_ids": [],
                "cleanup": cleanup_stats,
                "plan": validate_script_run_plan(db, project_id, platform=platform, case_ids=["__none__"]),
                "message": "No test cases or scripts were selected.",
            }
        tc_query = tc_query.where(TestCase.case_id.in_(resolved_case_ids))
    elif scope == "module":
        if not (module or "").strip():
            raise ValueError("Module name is required for module execution scope")
        tc_query = tc_query.where(TestCase.module == module.strip())
    elif scope == "all":
        pass
    else:
        raise ValueError(f"Unsupported execution scope: {scope!r}")

    matched_cases = sorted(
        list(db.scalars(tc_query).all()),
        key=lambda tc: _case_sequence_sort_key(tc, tc.case_id),
    )

    from app.services.portal_platform import evaluate_case_platform_applicability

    screens_by_id = {
        s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
    }
    eligible_cases: list[TestCase] = []
    excluded_manual: list[dict[str, Any]] = []
    excluded_unapproved: list[dict[str, Any]] = []
    platform_mismatched_cases: list[dict[str, Any]] = []
    for tc in matched_cases:
        plat_ev = evaluate_case_platform_applicability(tc, screens_by_id.get(tc.screen_id), platform=platform)
        if plat_ev.get("status") == "not_applicable":
            platform_mismatched_cases.append(
                {
                    "case_id": tc.case_id,
                    "module": tc.module,
                    "title": tc.title,
                    "skip_reason": "PLATFORM_MISMATCH",
                    "reason": f"PLATFORM_MISMATCH: {plat_ev.get('reason') or f'Not applicable on {platform}'}",
                }
            )
            continue
        if is_case_manual_only(tc):
            excluded_manual.append(
                {
                    "case_id": tc.case_id,
                    "module": tc.module,
                    "title": tc.title,
                    "reason": "Manual-only case (excluded from automated execution)",
                }
            )
            continue
        if require_approved and (tc.approval_status or "").lower() != "approved":
            excluded_unapproved.append(
                {
                    "case_id": tc.case_id,
                    "module": tc.module,
                    "title": tc.title,
                    "approval_status": tc.approval_status,
                    "reason": "Test case is not approved yet",
                }
            )
            continue
        eligible_cases.append(tc)

    existing_by_case: dict[str, GeneratedScript] = {
        s.case_id: s
        for s in db.scalars(
            select(GeneratedScript).where(
                GeneratedScript.project_id == project_id,
                GeneratedScript.platform == platform,
            )
        ).all()
    }

    auto_generated_case_ids: list[str] = []
    if auto_generate_missing:
        for tc in eligible_cases:
            existing = existing_by_case.get(tc.case_id)
            if is_script_stale(tc, existing):
                new_script = generate_script_for_case(db, tc, platform=platform)
                existing_by_case[tc.case_id] = new_script
                auto_generated_case_ids.append(tc.case_id)

    eligible_ids = [c.case_id for c in eligible_cases]
    all_handoff_ids = eligible_ids + [m["case_id"] for m in platform_mismatched_cases]
    plan = (
        validate_script_run_plan(db, project_id, platform=platform, case_ids=all_handoff_ids)
        if all_handoff_ids
        else validate_script_run_plan(db, project_id, platform=platform, case_ids=["__none__"])
    )

    executable_case_ids = [item["case_id"] for item in plan["executable"]]
    executable_script_ids = [item["script_id"] for item in plan["executable"]]
    blocked_case_ids = [item["case_id"] for item in plan["blocked"]]
    platform_mismatch_case_ids = [item["case_id"] for item in plan.get("platform_mismatched") or []]

    parts = [f"{len(executable_case_ids)} executable"]
    if auto_generated_case_ids:
        parts.append(f"{len(auto_generated_case_ids)} auto-generated/refreshed")
    if blocked_case_ids:
        parts.append(f"{len(blocked_case_ids)} blocked")
    if platform_mismatch_case_ids:
        parts.append(f"{len(platform_mismatch_case_ids)} skipped (PLATFORM_MISMATCH)")
    if excluded_manual:
        parts.append(f"{len(excluded_manual)} manual-only excluded")
    if excluded_unapproved:
        parts.append(f"{len(excluded_unapproved)} unapproved excluded")

    return {
        "project_id": project_id,
        "platform": platform,
        "scope": scope,
        "module": module,
        "eligible_case_ids": eligible_ids,
        "executable_case_ids": executable_case_ids,
        "executable_script_ids": executable_script_ids,
        "blocked_case_ids": blocked_case_ids,
        "platform_mismatch_case_ids": platform_mismatch_case_ids,
        "platform_mismatched_cases": plan.get("platform_mismatched") or [],
        "excluded_manual_cases": excluded_manual,
        "excluded_unapproved_cases": excluded_unapproved,
        "auto_generated_case_ids": auto_generated_case_ids,
        "cleanup": cleanup_stats,
        "plan": plan,
        "message": f"Prepared {platform.upper()} execution handoff: " + " · ".join(parts) + ".",
    }


def _parse_junit_case(junit_path: Path) -> tuple[str, str | None, str | None, float]:
    """Return (status, failure_kind, message, duration_s) from a pytest JUnit XML file."""
    if not junit_path.is_file():
        return "error", "infra", "Pytest did not produce JUnit XML output", 0.0
    try:
        root = ET.parse(junit_path).getroot()
    except ET.ParseError as exc:
        return "error", "infra", f"Malformed JUnit XML: {exc}", 0.0
    cases = [root] if root.tag == "testcase" else root.findall(".//testcase")
    if not cases:
        return "error", "infra", "No testcase entry recorded in JUnit XML", 0.0
    duration = sum(float(tc.attrib.get("time") or 0.0) for tc in cases)
    for tag, status, kind, fallback in (
        ("error", "error", "infra", "Runtime error"),
        ("failure", "failed", "assertion", "Assertion failed"),
        ("skipped", "skipped", "skipped", "Skipped"),
    ):
        for tc in cases:
            outcome = tc.find(tag)
            if outcome is not None:
                attr_msg = (outcome.attrib.get("message") or "").strip()
                body_msg = (outcome.text or "").strip()
                if attr_msg and body_msg and attr_msg.lower() not in body_msg.lower():
                    message = f"{attr_msg}: {body_msg}"[:2000]
                else:
                    message = (body_msg or attr_msg or fallback)[:2000]
                if tag == "skipped" and "platform_mismatch" in message.lower():
                    return "skipped", "platform_mismatch", message, duration
                if tag == "skipped" and (
                    "missing approved fixture" in message.lower()
                    or "missing controlled test fixture" in message.lower()
                ):
                    return "skipped", "missing_fixture", message, duration
                if tag == "skipped" and "blocked" in message.lower():
                    return "blocked", "blocked", message, duration
                if tag == "error" and any(
                    tok in message.lower()
                    for tok in (
                        "collection failure",
                        "error collecting",
                        "importerror",
                        "cannot import name",
                        "modulenotfounderror",
                        "syntaxerror",
                        "indentationerror",
                    )
                ):
                    return "error", "script_bundle", message, duration
                return status, kind, message, duration
    return "passed", None, "Passed", duration


def get_project_skip_splash_verification(db: Session, project_id: int) -> bool:
    row = db.scalar(
        select(AppConfig).where(
            AppConfig.project_id == project_id,
            AppConfig.key == "SKIP_SPLASH_VERIFICATION",
        )
    )
    if row is None or row.value is None:
        return False
    return str(row.value).strip().lower() in {"1", "true", "yes", "on"}


def set_project_skip_splash_verification(db: Session, project_id: int, enabled: bool) -> dict[str, Any]:
    project = db.get(Project, project_id)
    if not project:
        raise LookupError(f"Project {project_id} not found")
    row = db.scalar(
        select(AppConfig).where(
            AppConfig.project_id == project_id,
            AppConfig.key == "SKIP_SPLASH_VERIFICATION",
        )
    )
    val = "true" if enabled else "false"
    if row is None:
        db.add(AppConfig(project_id=project_id, key="SKIP_SPLASH_VERIFICATION", value=val))
    else:
        row.value = val
    db.commit()
    synced_files: list[str] = []
    for plat in ("android", "ios"):
        plat_dir = settings.scripts_dir / "projects" / project.slug / plat
        if plat_dir.is_dir():
            cfg_file = plat_dir / "project_settings.json"
            existing: dict[str, Any] = {}
            if cfg_file.is_file():
                try:
                    existing = json.loads(cfg_file.read_text(encoding="utf-8"))
                    if not isinstance(existing, dict):
                        existing = {}
                except Exception:
                    existing = {}
            existing["SKIP_SPLASH_VERIFICATION"] = bool(enabled)
            cfg_file.write_text(json.dumps(existing, indent=2), encoding="utf-8")
            synced_files.append(str(cfg_file))
    return {"project_id": project_id, "SKIP_SPLASH_VERIFICATION": bool(enabled), "synced_files": synced_files}


def _classify_session_smoke_error(platform: str, raw: str) -> str:
    """Map raw driver/session failures to actionable portal messages (no false success)."""
    text = (raw or "").strip() or "unknown error"
    low = text.lower()
    plat = (platform or "").strip().lower()
    if plat == "ios":
        if "requires a development team" in low or ("signing for" in low and "webdriveragent" in low):
            return (
                "WebDriverAgent signing is not configured on the Mac host: "
                'Signing for "WebDriverAgentRunner" requires a development team. '
                "Open the Appium WebDriverAgent Xcode project on the Mac, set a Development Team "
                "under Signing & Capabilities for WebDriverAgentRunner (and WebDriverAgentLib), "
                "then retry Start Execution. Raw detail: "
                + text
            )
        if "xcodebuild failed with code 70" in low or "code 70" in low:
            return (
                "XCUITest/WDA xcodebuild failed with code 70 on the Mac host "
                "(destination/pairing/signing). Confirm the selected UDID appears in "
                "`xcodebuild -showdestinations` for WebDriverAgentRunner (xctrace alone is not enough), "
                "that the phone is trusted/unlocked with Developer Mode on, and that a Development Team "
                "is set for WebDriverAgentRunner. Raw detail: "
                + text
            )
        if any(tok in low for tok in ("webdriveragent", "wda", "xcodebuild", "iproxy", "tidevice")):
            return (
                f"XCUITest/WDA failed on the Mac host: {text}. "
                "Confirm WebDriverAgent signing (team/profile), that WDA installs on the selected UDID, "
                "and that the remote Appium XCUITest driver is installed."
            )
        if any(tok in low for tok in ("bundle", "is not installed", "application not installed", "unknown bundle")):
            return (
                f"iOS app installation/bundle check failed: {text}. "
                "Set the correct bundle ID and install the app on the selected iPhone, then click Start Execution again."
            )
        if any(tok in low for tok in ("could not connect", "econnrefused", "timed out", "connection refused", "max retries")):
            return (
                f"Remote Mac Appium connectivity failed: {text}. "
                "Verify the Appium URL, Mac host reachability, and that Appium is listening."
            )
        if "unknown device or simulator udid" in low or "unknown device" in low:
            return (
                f"Appium XCUITest does not currently recognize UDID on the Mac host: {text}. "
                "xctrace inventory can list a phone that Appium still cannot open a session for. "
                "On the Mac: confirm the phone is trusted/Developer Mode on, unlock it, "
                "check `xcrun xctrace list devices` under Devices (not Offline), "
                "and ensure WebDriverAgent can build/sign for that UDID (xcodebuild development team). "
                "Then Refresh Devices and Start again."
            )
        if "udid" in low or ("device" in low and "not found" in low):
            return (
                f"Selected iPhone UDID was not usable for XCUITest: {text}. "
                "Re-select a connected device from inventory and click Start Execution again."
            )
    return text


def run_device_smoke_test(
    *,
    platform: str = "android",
    device_udid: str | None = None,
    appium_url: str | None = None,
    app_package: str | None = None,
    app_activity: str | None = None,
    bundle_id: str | None = None,
    app_name_hint: str | None = None,
    repeat: int = 1,
) -> dict[str, Any]:
    """Run 1..N consecutive independent Appium session smoke tests against a real device.

    Verifies Appium /status & driver, ADB responsiveness & unlock state, session creation,
    app activation, current package/activity, page_source retrieval, screenshot capture,
    harmless element query, and clean session teardown + port-forward cleanup.
    """
    from app.services.appium_session_manager import (
        GLOBAL_SLOT_MANAGER,
        cleanup_device_uiautomation,
        resolve_adb_binary,
    )
    from app.services.preflight_reconcile import _discover_installed_uiautomator2, _probe_appium_sessions, _probe_appium_status

    plat = (platform or "android").strip().lower()
    url = (appium_url or (settings.default_appium_url if plat == "android" else settings.ios_appium_url)).rstrip("/")
    eff_repeat = max(1, min(int(repeat or 1), 10))
    runs: list[dict[str, Any]] = []
    adb_info = resolve_adb_binary() if plat == "android" else {"adb_path": None}
    adb_bin = adb_info.get("adb_path") or "adb"

    srv_ok, srv_ver, _srv_raw = _probe_appium_status(url)
    if not srv_ok:
        return {
            "ok": False,
            "platform": plat,
            "device_udid": device_udid,
            "appium_url": url,
            "appium_version": srv_ver,
            "detail": f"Appium server is unreachable at {url}. Start Appium first.",
            "runs": [],
        }

    if plat == "android":
        drv_ok, drv_detail = _discover_installed_uiautomator2()
        if not drv_ok:
            return {
                "ok": False,
                "platform": plat,
                "device_udid": device_udid,
                "appium_url": url,
                "appium_version": srv_ver,
                "detail": drv_detail,
                "runs": [],
            }
        if not device_udid:
            devs = list_android_devices(app_package=app_package)
            connected = [d.udid for d in devs if d.status == "connected"]
            device_udid = connected[0] if connected else None
        if not device_udid:
            return {
                "ok": False,
                "platform": plat,
                "device_udid": None,
                "appium_url": url,
                "appium_version": srv_ver,
                "detail": "No connected Android device detected by ADB.",
                "runs": [],
            }
    elif not device_udid:
        return {
            "ok": False,
            "platform": plat,
            "device_udid": None,
            "appium_url": url,
            "appium_version": srv_ver,
            "detail": "Select a connected iPhone UDID before XCUITest/WDA session verification.",
            "runs": [],
        }

    from appium import webdriver
    from appium.options.android import UiAutomator2Options
    from appium.options.ios import XCUITestOptions
    from appium.webdriver.appium_connection import AppiumConnection
    from appium.webdriver.common.appiumby import AppiumBy
    from selenium.webdriver.remote.client_config import ClientConfig

    all_ok = True
    first_error: str | None = None
    for idx in range(1, eff_repeat + 1):
        t0 = time.monotonic()
        attempt_info: dict[str, Any] = {
            "iteration": idx,
            "ok": False,
            "steps": [],
            "duration_s": 0.0,
            "current_package": None,
            "current_activity": None,
            "page_source_bytes": 0,
            "screenshot_bytes": 0,
            "element_count": 0,
            "error": None,
        }
        drv = None
        slot = None
        try:
            if plat == "android":
                from app.services.adb_transport import probe_android_device_health_with_recovery

                health = probe_android_device_health_with_recovery(
                    device_udid,  # type: ignore[arg-type]
                    app_package=app_package,
                    app_activity=app_activity,
                    adb_path=adb_bin,
                )
                attempt_info["steps"].append({"step": "adb_health", "ok": bool(health.get("ok")), "detail": health.get("detail")})
                if not health.get("ok"):
                    raise RuntimeError(str(health.get("detail") or "Android device health check failed"))
                _sess_ok, active_sessions = _probe_appium_sessions(url)
                if not active_sessions:
                    cleanup_device_uiautomation(device_udid, adb_path=adb_bin, remove_all_worker_forwards=True)  # type: ignore[arg-type]
                resolved_pkg = app_package
                resolved_act = app_activity or (
                    resolve_android_launch_activity(device_udid, resolved_pkg) if resolved_pkg else None  # type: ignore[arg-type]
                )
                if not resolved_act and isinstance((health.get("checks") or {}).get("resolved_activity"), str):
                    ra = str((health.get("checks") or {})["resolved_activity"])
                    if "/" in ra:
                        resolved_act = ra.split("/", 1)[1]
                slot = GLOBAL_SLOT_MANAGER.acquire_slot(
                    udid=device_udid,  # type: ignore[arg-type]
                    run_id=f"smoke-{uuid.uuid4().hex[:8]}",
                    platform="android",
                )
                options = UiAutomator2Options()
                options.set_capability("platformName", "Android")
                options.set_capability("appium:automationName", "UiAutomator2")
                options.set_capability("appium:udid", device_udid)
                if resolved_pkg:
                    options.set_capability("appium:appPackage", resolved_pkg)
                if resolved_act:
                    options.set_capability("appium:appActivity", resolved_act)
                options.set_capability("appium:systemPort", slot.port)
                options.set_capability("appium:autoLaunch", False)
                options.set_capability("appium:forceAppLaunch", False)
                options.set_capability("appium:noReset", True)
                options.set_capability("appium:autoGrantPermissions", True)
                options.set_capability("appium:newCommandTimeout", 120)
                options.set_capability("appium:uiautomator2ServerLaunchTimeout", 90000)
                options.set_capability("appium:uiautomator2ServerInstallTimeout", 90000)
                options.set_capability("appium:uiautomator2ServerReadTimeout", 60000)
                options.set_capability("appium:adbExecTimeout", 45000)
                options.set_capability("appium:disableWindowAnimation", True)
            else:
                slot = GLOBAL_SLOT_MANAGER.acquire_slot(
                    udid=device_udid or "ios-target",
                    run_id=f"smoke-{uuid.uuid4().hex[:8]}",
                    platform="ios",
                )
                options = XCUITestOptions()
                options.set_capability("platformName", "iOS")
                options.set_capability("appium:automationName", "XCUITest")
                if device_udid:
                    options.set_capability("appium:udid", device_udid)
                # Do not set appium:bundleId on session create for smoke: Appium/WDA may
                # reject unknown identifiers before the session exists. activate_app below
                # validates the bundle and can list installed candidates on failure.
                options.set_capability("appium:wdaLocalPort", slot.port)
                if slot.derived_data_path:
                    options.set_capability("appium:derivedDataPath", slot.derived_data_path)
                options.set_capability("appium:wdaLaunchTimeout", 120000)
                options.set_capability("appium:wdaConnectionTimeout", 120000)
                options.set_capability("appium:useNewWDA", False)
                options.set_capability("appium:autoLaunch", False)
                options.set_capability("appium:noReset", True)

            conn = AppiumConnection(client_config=ClientConfig(remote_server_addr=url))
            try:
                drv = webdriver.Remote(conn, options=options)
            except Exception as sess_exc:
                from app.services.adb_transport import classify_adb_transport_error, wait_for_device_reconnect

                if plat == "android" and device_udid and (
                    classify_adb_transport_error(str(sess_exc)) in {"disconnected", "offline"}
                    or any(
                        tok in str(sess_exc).lower()
                        for tok in ("socket hang up", "instrumentation process cannot be initialized", "instrumentation process is not running")
                    )
                ):
                    reconn = wait_for_device_reconnect(
                        device_udid,
                        timeout_s=10.0,
                        poll_s=1.0,
                        app_package=app_package,
                        adb_path=adb_bin,
                    )
                    if not reconn.get("ok"):
                        raise
                    cleanup_device_uiautomation(device_udid, slot.port, adb_path=adb_bin)
                    conn = AppiumConnection(client_config=ClientConfig(remote_server_addr=url))
                    drv = webdriver.Remote(conn, options=options)
                else:
                    raise
            attempt_info["steps"].append({"step": "create_session", "ok": True, "detail": f"Session {drv.session_id}"})

            target_id = app_package if plat == "android" else bundle_id
            if plat == "ios" and not target_id:
                apps = drv.execute_script("mobile: listApps", {})
                app_rows = apps if isinstance(apps, dict) else {}
                if isinstance(app_rows.get("apps"), (dict, list)):
                    raw_apps = app_rows["apps"]
                    if isinstance(raw_apps, dict):
                        app_rows = raw_apps
                    else:
                        app_rows = {
                            str(item.get("bundleId") or item.get("bundle_id") or ""): item
                            for item in raw_apps
                            if isinstance(item, dict) and (item.get("bundleId") or item.get("bundle_id"))
                        }
                hint_tokens = [
                    t.lower() for t in re.findall(r"[a-z0-9]+", app_name_hint or "") if len(t) >= 4
                ]
                candidates: list[tuple[str, str]] = []
                for app_id, meta in app_rows.items():
                    if not isinstance(meta, dict):
                        continue
                    label = " ".join(
                        str(meta.get(k) or "") for k in ("CFBundleDisplayName", "CFBundleName", "name", "displayName")
                    ).lower()
                    if app_name_hint and any(token in f"{app_id} {label}".lower() for token in hint_tokens):
                        candidates.append((str(app_id), label.strip()))
                attempt_info["installed_app_candidate_count"] = len(candidates)
                if len(candidates) != 1:
                    attempt_info["installed_app_candidates"] = [
                        {"bundle_id": app_id, "name": label} for app_id, label in candidates[:10]
                    ]
                    raise RuntimeError(
                        "Could not uniquely match an installed iOS app to the project name. "
                        "Set the verified bundle ID in the project before launching the app."
                    )
                target_id = candidates[0][0]
                attempt_info["discovered_bundle_id"] = target_id
                bundle_id = target_id
            if target_id:
                try:
                    drv.activate_app(target_id)
                except Exception as activate_exc:
                    # Surface installed-app candidates so QA can correct the bundle ID —
                    # never invent or auto-switch to an unverified identifier.
                    hint = ""
                    if plat == "ios":
                        try:
                            apps = drv.execute_script("mobile: listApps", {})
                            app_rows = apps if isinstance(apps, dict) else {}
                            raw_apps = app_rows.get("apps", app_rows)
                            rows: list[dict[str, Any]] = []
                            if isinstance(raw_apps, dict):
                                for app_id, meta in raw_apps.items():
                                    if not isinstance(meta, dict):
                                        continue
                                    label = " ".join(
                                        str(meta.get(k) or "")
                                        for k in ("CFBundleDisplayName", "CFBundleName", "name", "displayName")
                                    )
                                    rows.append({"bundle_id": str(app_id), "name": label.strip()})
                            elif isinstance(raw_apps, list):
                                for item in raw_apps:
                                    if not isinstance(item, dict):
                                        continue
                                    app_id = str(item.get("bundleId") or item.get("bundle_id") or "")
                                    if not app_id:
                                        continue
                                    label = " ".join(
                                        str(item.get(k) or "")
                                        for k in ("CFBundleDisplayName", "CFBundleName", "name", "displayName")
                                    )
                                    rows.append({"bundle_id": app_id, "name": label.strip()})
                            tokens = [
                                t.lower()
                                for t in re.findall(r"[a-z0-9]+", f"{app_name_hint or ''} {target_id}")
                                if len(t) >= 4
                            ]
                            matched = [
                                r
                                for r in rows
                                if any(tok in f"{r['bundle_id']} {r['name']}".lower() for tok in tokens)
                            ][:8]
                            attempt_info["installed_app_candidates"] = matched or rows[:8]
                            if matched:
                                hint = " Installed candidates: " + "; ".join(
                                    f"{r['bundle_id']}" + (f" ({r['name']})" if r["name"] else "")
                                    for r in matched
                                )
                            elif rows:
                                hint = f" Device reports {len(rows)} installed app(s); none matched project/bundle tokens."
                            else:
                                hint = " No installed app list was returned by XCUITest."
                        except Exception as list_exc:  # noqa: BLE001
                            hint = f" Could not list installed apps after activate failure: {list_exc}"
                    raise RuntimeError(f"{activate_exc}.{hint}" if hint else str(activate_exc)) from activate_exc
                time.sleep(0.8)
                attempt_info["steps"].append({"step": "activate_app", "ok": True, "detail": target_id})

            if plat == "android":
                attempt_info["current_package"] = getattr(drv, "current_package", None)
                attempt_info["current_activity"] = getattr(drv, "current_activity", None)
                attempt_info["steps"].append(
                    {
                        "step": "read_package_activity",
                        "ok": bool(attempt_info["current_package"]),
                        "detail": f"{attempt_info['current_package']}/{attempt_info['current_activity']}",
                    }
                )

            xml = drv.page_source or ""
            attempt_info["page_source_bytes"] = len(xml)
            attempt_info["steps"].append({"step": "page_source", "ok": len(xml) > 0, "detail": f"{len(xml)} chars"})

            png = drv.get_screenshot_as_png() or b""
            attempt_info["screenshot_bytes"] = len(png)
            attempt_info["steps"].append({"step": "screenshot", "ok": len(png) > 0, "detail": f"{len(png)} bytes"})

            if plat == "ios":
                safe_udid = re.sub(r"[^A-Za-z0-9._-]", "_", device_udid or "ios-device")
                artifact_dir = settings.artifacts_dir / "ios_smoke" / f"{safe_udid}_{uuid.uuid4().hex[:8]}"
                artifact_dir.mkdir(parents=True, exist_ok=True)
                xml_path = artifact_dir / "page_source.xml"
                screenshot_path = artifact_dir / "screenshot.png"
                xml_path.write_text(xml, encoding="utf-8")
                screenshot_path.write_bytes(png)
                attempt_info["page_source_path"] = str(xml_path)
                attempt_info["screenshot_path"] = str(screenshot_path)

            elems = drv.find_elements(AppiumBy.XPATH, "/*/*")
            attempt_info["element_count"] = len(elems or [])
            attempt_info["steps"].append({"step": "element_query", "ok": True, "detail": f"{len(elems or [])} top element(s)"})

            drv.quit()
            drv = None
            attempt_info["steps"].append({"step": "close_session", "ok": True, "detail": "Closed cleanly"})
            attempt_info["ok"] = True
        except Exception as exc:  # noqa: BLE001
            all_ok = False
            classified = _classify_session_smoke_error(plat, str(exc))
            attempt_info["error"] = classified
            if first_error is None:
                first_error = classified
            attempt_info["steps"].append({"step": "smoke_error", "ok": False, "detail": classified})
        finally:
            if drv is not None:
                try:
                    drv.quit()
                except Exception:
                    pass
            if plat == "android" and device_udid:
                cleanup_device_uiautomation(device_udid, slot.port if slot else None, adb_path=adb_bin)
            if slot is not None:
                GLOBAL_SLOT_MANAGER.release_slot(slot.udid, slot.run_id)
            attempt_info["duration_s"] = round(time.monotonic() - t0, 3)
            runs.append(attempt_info)
        if not attempt_info["ok"]:
            break

    return {
        "ok": all_ok and len(runs) == eff_repeat,
        "platform": plat,
        "device_udid": device_udid,
        "bundle_id": bundle_id if plat == "ios" else None,
        "appium_url": url,
        "appium_version": srv_ver,
        "repeat": eff_repeat,
        "completed": len(runs),
        "passed": sum(1 for r in runs if r["ok"]),
        "detail": (
            f"All {eff_repeat} consecutive real-device smoke test(s) passed on '{device_udid}'."
            if all_ok and len(runs) == eff_repeat
            else f"Smoke test failed on attempt {len(runs)}/{eff_repeat}: {first_error or 'unknown error'}"
        ),
        "runs": runs,
    }


def prepare_android_start_preflight(
    *,
    appium_url: str,
    device_udid: str,
    app_package: str | None = None,
    app_activity: str | None = None,
) -> dict[str, Any]:
    """Check stable ADB and clear target-device leftovers without creating a duplicate session."""
    from app.services.adb_transport import verify_android_device_transport_stable
    from app.services.appium_session_manager import (
        GLOBAL_SLOT_MANAGER,
        cleanup_device_uiautomation,
        resolve_adb_binary,
    )
    from app.services.preflight_reconcile import _probe_appium_sessions

    adb_bin = resolve_adb_binary().get("adb_path") or "adb"
    transport = verify_android_device_transport_stable(
        device_udid,
        app_package=app_package,
        app_activity=app_activity,
        adb_path=adb_bin,
    )
    if not transport.get("ok"):
        raise RuntimeError(f"Android ADB readiness failed: {transport.get('detail')}")

    active_slot = next(
        (s for s in GLOBAL_SLOT_MANAGER.list_active_slots() if s.get("udid") == device_udid),
        None,
    )
    if active_slot:
        raise RuntimeError(
            f"Android device '{device_udid}' is reserved by run '{active_slot.get('run_id')}'."
        )

    sessions_ok, active_sessions = _probe_appium_sessions(appium_url)
    if not sessions_ok:
        raise RuntimeError("Could not confirm Appium session state before Android execution.")
    conflicts = [
        session
        for session in active_sessions
        if isinstance(session, dict)
        and str(
            (session.get("capabilities") or {}).get("udid")
            or (session.get("capabilities") or {}).get("appium:udid")
            or ""
        ).strip() == device_udid
    ]
    if conflicts:
        raise RuntimeError(f"An Appium session is already active on Android device '{device_udid}'.")

    cleanup = cleanup_device_uiautomation(
        device_udid,
        adb_path=adb_bin,
        remove_all_worker_forwards=True,
    )
    transport_after_cleanup = verify_android_device_transport_stable(
        device_udid,
        app_package=app_package,
        app_activity=app_activity,
        adb_path=adb_bin,
        samples=2,
    )
    if not transport_after_cleanup.get("ok"):
        raise RuntimeError(
            "Android ADB transport dropped during targeted UiAutomator2 cleanup: "
            f"{transport_after_cleanup.get('detail')}"
        )

    return {
        "ok": True,
        "device_udid": device_udid,
        "transport": transport_after_cleanup.get("detail"),
        "transport_recovered": bool(transport.get("recovered") or transport_after_cleanup.get("recovered")),
        "active_appium_sessions": len(active_sessions),
        "stale_uiautomator_cleanup": cleanup,
        "session_validation": "deferred to the actual generated script session to avoid duplicate UIA2 startup",
    }


def reconcile_historical_infra_results(
    db: Session,
    *,
    project_id: int | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Reconcile stored ExecutionResult/Execution rows where infrastructure errors were previously tallied as 'failed'."""
    from app.services.execution_recovery import classify_execution_failure

    q = select(Execution)
    if project_id is not None:
        q = q.where(Execution.project_id == project_id)
    if run_id is not None:
        q = q.where(Execution.run_id == run_id)
    executions = list(db.scalars(q).all())
    updated_runs: list[str] = []
    updated_rows = 0
    for ex in executions:
        rows = list(db.scalars(select(ExecutionResult).where(ExecutionResult.execution_id == ex.id)).all())
        if not rows:
            continue
        changed_run = False
        for row in rows:
            cls = classify_execution_failure(row.message or row.actual or "")
            is_infra = row.status in {"error", "error_infra"} or (row.failure_kind == "infra") or bool(cls.get("is_infrastructure_failure"))
            if is_infra and row.status == "failed":
                row.status = "error"
                row.failure_kind = "infra"
                changed_run = True
                updated_rows += 1
        passed = sum(1 for r in rows if r.status == "passed")
        failed = sum(1 for r in rows if r.status == "failed")
        blocked = sum(1 for r in rows if r.status == "blocked")
        skipped = sum(1 for r in rows if r.status in {"skipped", "aborted", "cancelled"})
        error_infra = sum(1 for r in rows if r.status in {"error", "error_infra"})
        if changed_run or ex.passed != passed or ex.failed != failed or ex.blocked != blocked or ex.skipped != skipped or ex.error_infra != error_infra:
            ex.passed = passed
            ex.failed = failed
            ex.blocked = blocked
            ex.skipped = skipped
            ex.error_infra = error_infra
            changed_run = True
        if changed_run:
            db.commit()
            db.refresh(ex)
            generate_all_reports(db, ex)
            updated_runs.append(ex.run_id)
    return {"updated_runs": updated_runs, "updated_rows": updated_rows}


def _default_pytest_runner(
    script_path: Path,
    junit_path: Path,
    *,
    platform: str,
    appium_url: str,
    device_udid: str | None,
    app_package: str | None,
    app_activity: str | None,
    app_build_path: str | None,
    bundle_id: str | None,
    timeout_s: int = 180,
    preserve_state: bool = False,
    skip_splash_verification: bool | None = None,
    fixture_env: dict[str, str] | None = None,
    log_cb: Callable[[str], None] | None = None,
) -> tuple[int, str, str]:
    from app.services.appium_session_manager import (
        GLOBAL_SLOT_MANAGER,
        cleanup_device_uiautomation,
        cleanup_stale_port_forwards,
        resolve_adb_binary,
    )
    from app.services.clean_state_lifecycle import prepare_clean_app_state

    if not device_udid:
        raise ValueError("An explicit device UDID is required for execution")
    platform_root = script_path.parent.parent
    try:
        ensure_helpers(platform_root)
        _write_conftest(platform_root)
    except Exception:
        pass
    adb_info = resolve_adb_binary()
    adb_bin = adb_info.get("adb_path") or "adb"
    cmd = [
        sys.executable,
        "-u",
        "-m",
        "pytest",
        str(script_path),
        "-v",
        "-s",
        "--tb=short",
        f"--junitxml={junit_path}",
        f"--platform={platform}",
        f"--appium-url={appium_url}",
    ]
    if device_udid:
        cmd.append(f"--udid={device_udid}")
    if app_package:
        cmd.append(f"--app-package={app_package}")
    if app_activity:
        cmd.append(f"--app-activity={app_activity}")
    if app_build_path:
        cmd.append(f"--app-path={app_build_path}")
    if bundle_id:
        cmd.append(f"--bundle-id={bundle_id}")
    run_id = junit_path.parent.parent.name
    slot = GLOBAL_SLOT_MANAGER.acquire_slot(udid=device_udid, run_id=run_id, platform=platform)
    try:
        env = os.environ.copy()
        for key in ("MAP_PRE_SESSION_CLEAN_STATE", "MAP_PRESERVE_APP_STATE", "MAP_REUSE_VERIFIED_STATE"):
            env.pop(key, None)
        if preserve_state:
            helpers = script_path.parent.parent / "support" / "helpers.py"
            if not helpers.is_file() or "MAP_PRESERVE_APP_STATE" not in helpers.read_text(encoding="utf-8"):
                raise RuntimeError("Regenerate the generated framework before using QA-authorized preserve state")
            env["MAP_PRESERVE_APP_STATE"] = "1"
        if platform == "android":
            cmd.append(f"--system-port={slot.port}")
            from app.services.adb_transport import verify_android_device_transport_stable

            transport = verify_android_device_transport_stable(
                device_udid,
                app_package=app_package,
                app_activity=app_activity,
                adb_path=adb_bin,
            )
            if not transport.get("ok"):
                raise RuntimeError(f"Android ADB readiness failed before Appium session: {transport.get('detail')}")
            if not preserve_state:
                clean = prepare_clean_app_state(
                    platform=platform, device_udid=device_udid, app_package=app_package, authorize_device=True,
                )
                (junit_path.parent / "clean-state.json").write_text(json.dumps(clean, indent=2), encoding="utf-8")
                if not clean["ok"] or not clean["executed"]:
                    raise RuntimeError(clean.get("detail") or "Android pre-session clean state could not be verified")
                env["MAP_PRE_SESSION_CLEAN_STATE"] = "1"
            else:
                env["MAP_REUSE_VERIFIED_STATE"] = "1"
        else:
            cmd.append(f"--wda-local-port={slot.port}")
            if slot.derived_data_path:
                cmd.append(f"--derived-data-path={slot.derived_data_path}")
                env["MAP_DERIVED_DATA_PATH"] = slot.derived_data_path
            if not preserve_state:
                clean = prepare_clean_app_state(
                    platform="ios", device_udid=device_udid, bundle_id=bundle_id, authorize_device=True,
                )
                (junit_path.parent / "clean-state.json").write_text(json.dumps(clean, indent=2), encoding="utf-8")
                if not clean["ok"] or not clean["executed"]:
                    raise RuntimeError(clean.get("detail") or "iOS pre-session clean state could not be verified")
                env["MAP_PRE_SESSION_CLEAN_STATE"] = "1"
            else:
                env["MAP_REUSE_VERIFIED_STATE"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        env["MAP_ADB_PATH"] = adb_bin
        env["ADB_PATH"] = adb_bin
        adb_dir = str(Path(adb_bin).parent) if adb_bin and Path(adb_bin).exists() else None
        if adb_dir:
            env["PATH"] = adb_dir + os.pathsep + env.get("PATH", "")
        if skip_splash_verification is not None:
            env["SKIP_SPLASH_VERIFICATION"] = "true" if skip_splash_verification else "false"
        if fixture_env:
            _always_override = frozenset(
                {"FIXTURE_SIGNUP_EMAIL", "MAP_DEVICE_UDID", "MAP_RUN_ID", "MAP_CASE_ID", "MAP_SIGNUP_EMAIL_TEMPLATE"}
            )
            for fk, fv in fixture_env.items():
                if not fk or fv is None or str(fv) == "":
                    continue
                if fk in _always_override or not env.get(fk):
                    env[str(fk)] = str(fv)
        with _ACTIVE_PROCS_LOCK:
            if run_id in _CANCELLED_RUNS:
                return -1, "", f"Run {run_id} cancelled before pytest launch"
        proc = subprocess.Popen(
            cmd,
            cwd=str(platform_root),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
        )
        with _ACTIVE_PROCS_LOCK:
            _ACTIVE_PROCS[run_id] = proc
            if run_id in _CANCELLED_RUNS:
                _kill_process_tree(proc)
        out_lines: list[str] = []

        def _drain() -> None:
            if proc.stdout is None:
                return
            for line in iter(proc.stdout.readline, ""):
                out_lines.append(line)
                if log_cb is not None:
                    stripped = line.rstrip("\r\n")
                    if stripped:
                        try:
                            log_cb(stripped)
                        except Exception:
                            pass

        reader = threading.Thread(target=_drain, daemon=True)
        reader.start()
        deadline = time.monotonic() + timeout_s
        last_slot_beat = time.monotonic()
        try:
            poll_fn = getattr(proc, "poll", None)
            if not callable(poll_fn):
                rc = int(proc.wait(timeout=max(1, int(timeout_s))))
            else:
                while True:
                    rc_poll = poll_fn()
                    if rc_poll is not None:
                        rc = rc_poll
                        break
                    with _ACTIVE_PROCS_LOCK:
                        is_cancelled = run_id in _CANCELLED_RUNS
                    if is_cancelled:
                        _kill_process_tree(proc)
                        reader.join(timeout=2)
                        return -1, "".join(out_lines), f"Run {run_id} cancelled by user"
                    if time.monotonic() >= deadline:
                        _kill_process_tree(proc)
                        reader.join(timeout=3)
                        return -1, "".join(out_lines), f"Pytest timed out after {timeout_s}s"
                    # Refresh slot lease while pytest holds the device (long suites / WDA builds).
                    if device_udid and (time.monotonic() - last_slot_beat) >= 30.0:
                        GLOBAL_SLOT_MANAGER.heartbeat(device_udid, run_id)
                        last_slot_beat = time.monotonic()
                    time.sleep(0.25)
        finally:
            with _ACTIVE_PROCS_LOCK:
                if _ACTIVE_PROCS.get(run_id) is proc:
                    _ACTIVE_PROCS.pop(run_id, None)
        reader.join(timeout=3)
    finally:
        if platform == "android" and device_udid:
            cleanup_stale_port_forwards(device_udid, slot.port, adb_path=adb_bin)
            if locals().get("rc", -1) != 0:
                cleanup_device_uiautomation(device_udid, slot.port, adb_path=adb_bin)
        GLOBAL_SLOT_MANAGER.release_slot(device_udid, run_id)
    out_txt = "".join(out_lines)
    if fixture_env:
        from app.services.fixture_resolver import redact_fixture_values
        out_txt = redact_fixture_values(out_txt, fixture_env)
    return rc, out_txt, ""


def start_script_adapter_execution(
    db: Session,
    *,
    project_id: int,
    platform: str = "android",
    case_ids: list[str] | None = None,
    script_ids: list[int] | None = None,
    device_udid: str | None = None,
    appium_url: str | None = None,
    app_package: str | None = None,
    app_activity: str | None = None,
    app_build_path: str | None = None,
    bundle_id: str | None = None,
    allow_draft: bool = False,
    authorize_device: bool = False,
    retry_of_run_id: str | None = None,
    run_async: bool = True,
    runner: Callable[..., tuple[int, str, str]] | None = None,
    reset_strategy: str = "clean_run_start",
    preserve_state_authorized: bool = False,
    batch_id: str | None = None,
) -> dict[str, Any]:
    """Execute actual validated generated Appium Python scripts via compatible pytest adapter.

    Requires authorize_device=True (unless dry-preview) and never mutates protected engine files.
    Independent of other project/platform runs — exclusivity is device-UDID only.
    """
    from app.services.clean_state_lifecycle import validate_reset_strategy

    strategy = validate_reset_strategy(reset_strategy, preserve_authorized=preserve_state_authorized)
    project = db.get(Project, project_id)
    if not project:
        raise LookupError(f"Project {project_id} not found")

    eff_package = app_package or (project.app_package if platform == "android" else None)
    if platform == "ios":
        eff_bundle = _sanitize_ios_bundle_candidate(
            project, (bundle_id or "").strip() or project.bundle_id
        )
    else:
        eff_bundle = None
    if platform == "ios":
        from app.services.remote_ios import get_ios_execution_config, resolve_ios_appium_url

        ios_config = get_ios_execution_config(db, project_id)
        # Do not force preferred UDID when the caller selected a connected device.
        device_udid = device_udid or ios_config.get("preferred_device_udid") or ios_config.get("device_udid")
        eff_appium = resolve_ios_appium_url(db, project_id=project_id, explicit_url=appium_url)
        if (bundle_id or project.bundle_id) and not eff_bundle:
            raise ValueError(
                "iOS Bundle ID incorrectly reuses the Android package name. "
                "Set a verified iOS bundle ID for this project (separate from Android package/activity)."
            )
    else:
        ios_config = {}
        eff_appium = appium_url or settings.default_appium_url

    plan = validate_script_run_plan(
        db,
        project_id,
        platform=platform,
        case_ids=case_ids,
        script_ids=script_ids,
        device_udid=device_udid,
        app_package=eff_package,
        app_build_path=app_build_path,
        allow_draft=allow_draft,
    )

    if not authorize_device:
        return {
            "started": False,
            "requires_device_authorization": True,
            "plan": plan,
            "message": (
                "Device execution authorization is required before launching Appium scripts. "
                f"Plan: {plan['executable_count']} executable, {plan['blocked_count']} blocked."
            ),
        }

    _ensure_no_duplicate_active_execution(db, device_udid=device_udid)

    # Preflight ALL fixture dependencies across executable scripts before launching device runs
    from app.services.fixture_resolver import preflight_script_fixtures

    fix_pf = preflight_script_fixtures(db, project_id, plan.get("executable") or [])
    fixture_env = dict(fix_pf.get("resolved_env") or {})
    pf_dict: dict[str, Any] = {
        "ok": True,
        "checks": [],
        "fixture_preflight": {k: v for k, v in fix_pf.items() if k != "resolved_env"},
    }
    device_name = device_udid
    os_version: str | None = None
    if runner is None and plan["executable"]:
        by_root: dict[Path, list[Path]] = {}
        for item in plan["executable"]:
            sp = Path(item["file_path"])
            by_root.setdefault(sp.parent.parent, []).append(sp)
        bundle_checks: list[dict[str, Any]] = []
        bundle_errs: list[str] = []
        for proot, spaths in by_root.items():
            try:
                _write_conftest(proot)
            except Exception:
                pass
            chk = validate_script_bundle_compatibility(
                proot, spaths, sync_helpers=True, run_collect_only=True
            )
            bundle_checks.append(chk)
            if not chk.get("ok"):
                for err_row in chk.get("errors") or []:
                    bundle_errs.append(str(err_row.get("detail") or err_row))
        pf_dict["script_bundle_compatibility"] = {
            "ok": not bundle_errs,
            "checked_scripts": sum(int(c.get("checked_scripts") or 0) for c in bundle_checks),
            "helper_versions": [c.get("helper_version") for c in bundle_checks if c.get("helper_version")],
            "errors": bundle_errs[:10],
        }
        if bundle_errs:
            raise ValueError(
                "Script/bundle compatibility preflight failed (script_bundle_defect): "
                + "; ".join(bundle_errs[:3])
            )
    if runner is None:
        if platform == "ios":
            from app.services.remote_ios import ios_device_inventory, preflight_remote_ios

            inventory = ios_device_inventory(
                db,
                appium_url=eff_appium,
                configured_udid=ios_config.get("preferred_device_udid") or ios_config.get("device_udid"),
                bundle_id=eff_bundle,
                include_preferred_stub=False,
            )
            connected = [str(d.get("udid")) for d in inventory if d.get("status") == "connected" and d.get("udid")]
            pf = preflight_remote_ios(
                appium_url=eff_appium,
                device_udid=device_udid,
                configured_device_udid=ios_config.get("preferred_device_udid") or ios_config.get("device_udid"),
                connected_udids=connected,
                case_ids=[x["case_id"] for x in plan["executable"]],
                locator_ready=plan["executable_count"] > 0,
            )
        else:
            from app.services.adb_transport import ADB_COMMAND_LOCK
            from app.services.preflight_reconcile import reconcile_preflight_result

            with ADB_COMMAND_LOCK:
                pf = preflight(
                    platform=platform,
                    device_udid=device_udid,
                    appium_url=eff_appium,
                    app_package=eff_package,
                    bundle_id=eff_bundle,
                    case_ids=[x["case_id"] for x in plan["executable"]],
                    locator_ready=plan["executable_count"] > 0,
                )
                pf = reconcile_preflight_result(
                    pf,
                    platform=platform,
                    appium_url=eff_appium,
                    device_udid=device_udid,
                    app_package=eff_package,
                    app_activity=app_activity,
                )
        pf_dict = {**pf.model_dump(), "fixture_preflight": pf_dict.get("fixture_preflight")}
        if not pf.ok:
            raise ValueError("Preflight failed: " + "; ".join(c.detail for c in pf.checks if not c.ok))
        devs = list(pf.devices or [])
        chosen = next((d for d in devs if d.udid == device_udid), None) if device_udid else next(iter(devs), None)
        if not chosen:
            devs = (
                refresh_live_android_devices(app_package=eff_package).get("devices") or []
                if platform == "android"
                else list_ios_devices_via_host(appium_url=eff_appium)
            )
            chosen = next((d for d in devs if d.udid == device_udid), None) if device_udid else next(iter(devs), None)
        if not chosen and device_udid:
            raise ValueError(f"Requested device {device_udid} is no longer available")
        if chosen:
            device_udid = chosen.udid
            device_name = chosen.name or chosen.udid
            os_version = chosen.os_version
        # Android must not create and tear down a second UIAutomator2 session immediately
        # before the script's own session. Some OEM Android builds fail the next
        # instrumentation launch after that preflight cycle. Validate transport and
        # stale-session state here; the script's actual session is the session check.
        if platform == "android" and device_udid:
            pf_dict["android_start_precheck"] = prepare_android_start_preflight(
                appium_url=eff_appium,
                device_udid=device_udid,
                app_package=eff_package,
                app_activity=app_activity,
            )
        elif platform == "ios" and device_udid:
            from app.services.remote_ios import validate_ios_app_on_device

            app_check = validate_ios_app_on_device(
                db,
                project=project,
                appium_url=eff_appium,
                device_udid=device_udid,
                bundle_id=eff_bundle,
            )
            pf_dict["ios_app_validation"] = {
                k: v for k, v in app_check.items() if k != "listing"
            } | {"listing": app_check.get("listing")}
            if app_check.get("android_package_collision") or not app_check.get("ok"):
                raise ValueError(
                    f"iOS app validation failed: {app_check.get('detail')} "
                    f"Remediation: {app_check.get('remediation')}"
                )
            if app_check.get("installed") is False:
                raise ValueError(
                    f"iOS app validation failed: {app_check.get('detail')} "
                    f"Remediation: {app_check.get('remediation')}"
                )
            if app_check.get("bundle_id") and not eff_bundle:
                eff_bundle = str(app_check["bundle_id"]).strip()
            if not (eff_bundle or "").strip():
                raise ValueError(
                    "iOS Bundle ID is required before Start Execution. "
                    "Enter the verified iOS bundle identifier (not the Android package name)."
                )
            # Preserve the existing remote XCUITest/WDA session preflight behavior.
            smoke = run_device_smoke_test(
                platform=platform,
                device_udid=device_udid,
                appium_url=eff_appium,
                app_package=eff_package,
                app_activity=app_activity,
                bundle_id=eff_bundle,
                app_name_hint=project.name if platform == "ios" else None,
                repeat=1,
            )
            pf_dict["session_smoke_probe"] = {
                "ok": smoke["ok"],
                "detail": smoke["detail"],
                "duration_s": (smoke.get("runs") or [{}])[0].get("duration_s"),
            }
            if not smoke["ok"]:
                raise ValueError(f"Runtime session preflight failed: {smoke['detail']}")

    if plan["total_selected"] == 0:
        raise ValueError("No generated scripts matched the selection for this project/platform")

    run_id = f"run-{uuid.uuid4().hex[:12]}"
    run_dir = settings.reports_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    log_path = run_dir / "adapter.log"

    execution_id: int | None = None
    try:
        execution = Execution(
            project_id=project_id,
            run_id=run_id,
            platform=platform,
            device_udid=device_udid,
            device_name=device_name,
            os_version=os_version,
            app_package=eff_package or eff_bundle,
            appium_url=eff_appium,
            status="queued",
            total=plan["total_selected"],
            preflight_json=json.dumps(pf_dict, ensure_ascii=False),
            log_path=str(log_path),
            app_build_path=app_build_path,
            execution_mode="generated_script_adapter",
            retry_of_run_id=retry_of_run_id,
            batch_id=batch_id,
        )
        db.add(execution)
        db.flush()
        execution_id = execution.id

        for item in [*plan["executable"], *plan["blocked"], *(plan.get("platform_mismatched") or [])]:
            db.add(
                ExecutionResult(
                    project_id=project_id,
                    execution_id=execution.id,
                    case_id=item["case_id"],
                    status="pending",
                )
            )
        db.commit()
        db.refresh(execution)

        _set_progress(
            run_id,
            status="queued",
            total=plan["total_selected"],
            completed=0,
            passed=0,
            failed=0,
            blocked=0,
            skipped=0,
            error_infra=0,
            current_case=None,
        )

        skip_splash = get_project_skip_splash_verification(db, project_id)
        worker_args = (
            execution.id,
            run_id,
            plan,
            eff_appium,
            eff_package,
            app_activity,
            app_build_path,
            eff_bundle,
            runner or partial(
                _default_pytest_runner,
                preserve_state=strategy == "preserve_state",
                skip_splash_verification=skip_splash,
                fixture_env=fixture_env,
            ),
            runner is None,
            strategy,
            fixture_env,
        )
        if run_async:
            _start_execution_worker_thread(run_id, worker_args)
        else:
            _execute_adapter_run(*worker_args, external_db=db)
            db.refresh(execution)
    except Exception:
        _cleanup_orphaned_execution(db, execution_id=execution_id, run_id=run_id, run_dir=run_dir)
        raise

    return {
        "started": True,
        "requires_device_authorization": False,
        "run_id": run_id,
        "execution_id": execution.id,
        "status": execution.status,
        "plan": plan,
    }


def _execute_adapter_run(
    execution_id: int,
    run_id: str,
    plan: dict[str, Any],
    appium_url: str,
    app_package: str | None,
    app_activity: str | None,
    app_build_path: str | None,
    bundle_id: str | None,
    runner: Callable[..., tuple[int, str, str]],
    collect_device_artifacts: bool = False,
    reset_strategy: str = "clean_run_start",
    fixture_env: dict[str, str] | None = None,
    *,
    external_db: Session | None = None,
) -> None:
    import inspect

    from app.services.clean_state_lifecycle import prepare_clean_app_state
    from app.services.execution_recovery import (
        CAT_LOCATOR_NOT_FOUND,
        CAT_NAVIGATION_FAILURE,
        CAT_SCRIPT_BUNDLE_DEFECT,
        classify_execution_failure,
        collect_independent_adb_artifacts,
        run_with_automatic_recovery,
    )

    own_session = external_db is None
    db = external_db or SessionLocal()
    started = time.monotonic()
    with _ACTIVE_PROCS_LOCK:
        _ACTIVE_WORKERS.add(run_id)
    try:
        from app.services.appium_session_manager import GLOBAL_SLOT_MANAGER

        GLOBAL_SLOT_MANAGER.protect_run(run_id)
        execution = db.get(Execution, execution_id)
        if not execution:
            return
        execution.status = "running"
        execution.started_at = _utcnow()
        db.commit()

        run_dir = settings.reports_dir / run_id
        start_msg = f"[{_utcnow().isoformat()}] Starting unified Appium Python execution {run_id} ({execution.platform}, device={execution.device_udid or 'auto'})"
        log_lines: list[str] = [start_msg]
        _append_log(run_id, start_msg)

        lock_key = execution.device_udid or f"adapter-{run_id}"
        with _device_run_lock(lock_key):
            results_by_case = {
                r.case_id: r
                for r in db.scalars(
                    select(ExecutionResult).where(ExecutionResult.execution_id == execution.id)
                ).all()
            }
            passed = failed = blocked = skipped = error_infra = completed = 0

            fix_pf = plan.get("fixture_preflight") or {}
            if fix_pf.get("missing_fixtures"):
                miss_msg = (
                    f"[PREFLIGHT] Missing fixture dependencies ({len(fix_pf['missing_fixtures'])}): "
                    + ", ".join(fix_pf["missing_fixtures"])
                )
                log_lines.append(miss_msg)
                _append_log(run_id, miss_msg)

            # Record pre-blocked scripts immediately without faking execution
            for item in plan["blocked"]:
                r = results_by_case.get(item["case_id"])
                if not r:
                    continue
                r.status = "blocked"
                r.failure_kind = "readiness_blocked"
                r.message = item.get("reason") or "Script blocked before execution"
                r.started_at = _utcnow()
                r.finished_at = _utcnow()
                r.duration_s = 0.0
                r.step_results_json = json.dumps(
                    [{"step": "readiness_check", "status": "blocked", "detail": r.message}]
                )
                blocked += 1
                completed += 1
                msg_line = f"[BLOCKED] {item['case_id']}: {r.message}"
                log_lines.append(msg_line)
                _append_log(run_id, msg_line)

            # Record platform-mismatched cases explicitly as PLATFORM_MISMATCH skips (never blocked)
            for item in plan.get("platform_mismatched") or []:
                r = results_by_case.get(item["case_id"])
                if not r:
                    continue
                r.status = "skipped"
                r.failure_kind = "platform_mismatch"
                r.message = item.get("reason") or f"PLATFORM_MISMATCH: Case not applicable on {execution.platform}"
                r.started_at = _utcnow()
                r.finished_at = _utcnow()
                r.duration_s = 0.0
                r.step_results_json = json.dumps(
                    [{"step": "platform_check", "status": "skipped", "skip_reason": "PLATFORM_MISMATCH", "detail": r.message}]
                )
                skipped += 1
                completed += 1
                msg_line = f"[SKIPPED:PLATFORM_MISMATCH] {item['case_id']}: {r.message}"
                log_lines.append(msg_line)
                _append_log(run_id, msg_line)

            db.commit()
            _set_progress(
                run_id,
                status="running",
                completed=completed,
                passed=passed,
                failed=failed,
                blocked=blocked,
                skipped=skipped,
                error_infra=error_infra,
            )

            # Inspect whether the supplied runner accepts `preserve_state` / `log_cb` kwargs
            try:
                _runner_sig = inspect.signature(runner)
                _has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in _runner_sig.parameters.values())
                _runner_accepts_preserve = "preserve_state" in _runner_sig.parameters or _has_varkw
                _runner_accepts_log_cb = "log_cb" in _runner_sig.parameters or _has_varkw
                _runner_accepts_run_id = "run_id" in _runner_sig.parameters or _has_varkw
                _runner_accepts_fixture_env = "fixture_env" in _runner_sig.parameters or _has_varkw
            except (TypeError, ValueError):
                _runner_accepts_preserve = False
                _runner_accepts_log_cb = False
                _runner_accepts_run_id = False
                _runner_accepts_fixture_env = False

            last_screen_id: int | None = None
            last_case_passed = False

            for item in plan["executable"]:
                db.refresh(execution)
                with _ACTIVE_PROCS_LOCK:
                    is_cancelled_now = bool(execution.cancel_requested) or (run_id in _CANCELLED_RUNS)
                if is_cancelled_now:
                    cancel_msg = f"[CANCELLED] Run {run_id} cancelled before {item['case_id']}"
                    log_lines.append(cancel_msg)
                    _append_log(run_id, cancel_msg)
                    for rem_r in results_by_case.values():
                        if rem_r.status in {"pending", "queued", "running"}:
                            rem_r.status = "skipped"
                            rem_r.message = "Cancelled by user"
                            rem_r.finished_at = _utcnow()
                    db.commit()
                    break
                cid = item["case_id"]
                r = results_by_case.get(cid)
                if not r:
                    continue
                r.status = "running"
                r.started_at = _utcnow()
                db.commit()
                _set_progress(run_id, current_case=cid, status="running")
                # Keep DeviceSlotManager lease fresh for long multi-device suites (prevents stale port reassignment).
                if execution.device_udid:
                    try:
                        from app.services.appium_session_manager import GLOBAL_SLOT_MANAGER

                        GLOBAL_SLOT_MANAGER.heartbeat(execution.device_udid, run_id)
                    except Exception:  # noqa: BLE001
                        pass
                run_line = f"[RUNNING] {cid} ({Path(item['file_path']).name})"
                log_lines.append(run_line)
                _append_log(run_id, run_line)
                tc = db.scalar(
                    select(TestCase).where(
                        TestCase.project_id == execution.project_id, TestCase.case_id == cid
                    )
                )
                case_dir = run_dir / cid
                case_dir.mkdir(parents=True, exist_ok=True)
                junit_path = case_dir / "junit.xml"

                # Retain verified state within compatible dependent journeys; reset independent/state-changing scenarios
                case_type_l = ((tc.test_type if tc else "") or "").lower()
                is_non_state_changing = case_type_l in {"ui verification", "screen verification", "ui"}
                can_retain_journey_state = bool(
                    reset_strategy == "preserve_state"
                    or (
                        reset_strategy == "clean_per_journey"
                        and last_case_passed
                        and tc is not None
                        and tc.screen_id is not None
                        and tc.screen_id == last_screen_id
                        and is_non_state_changing
                    )
                )

                def _exec_attempt(attempt_idx: int) -> dict[str, Any]:
                    t0 = time.monotonic()
                    use_preserve = can_retain_journey_state and attempt_idx == 0
                    rc_local: int | None = None
                    try:
                        junit_path.unlink(missing_ok=True)
                        run_kwargs: dict[str, Any] = {
                            "platform": execution.platform,
                            "appium_url": appium_url,
                            "device_udid": execution.device_udid,
                            "app_package": app_package,
                            "app_activity": app_activity,
                            "app_build_path": app_build_path,
                            "bundle_id": bundle_id,
                        }
                        if _runner_accepts_preserve and runner is _default_pytest_runner:
                            run_kwargs["preserve_state"] = use_preserve
                        elif _runner_accepts_preserve and use_preserve:
                            run_kwargs["preserve_state"] = True
                        if _runner_accepts_log_cb:
                            run_kwargs["log_cb"] = lambda ln, _cid=cid: _append_log(run_id, f"[{_cid}] {ln}")
                        if _runner_accepts_run_id:
                            run_kwargs["run_id"] = run_id
                        case_fixture_env = dict(fixture_env or {})
                        # Always stamp device/run/case identity so runtime signup email
                        # generation stays unique across parallel devices and retries.
                        if execution.device_udid:
                            case_fixture_env["MAP_DEVICE_UDID"] = str(execution.device_udid)
                        case_fixture_env["MAP_RUN_ID"] = str(run_id)
                        case_fixture_env["MAP_CASE_ID"] = str(cid)
                        try:
                            pf_meta = json.loads(execution.preflight_json or "{}")
                            fx_src = ((pf_meta.get("fixture_preflight") or {}).get("sources") or {})
                        except Exception:
                            fx_src = {}
                        signup_src = str(fx_src.get("FIXTURE_SIGNUP_EMAIL") or "")
                        uses_signup = False
                        script_text = ""
                        try:
                            script_text = Path(item["file_path"]).read_text(encoding="utf-8", errors="ignore")
                        except Exception:
                            script_text = ""
                        uses_signup = (
                            "resolve_signup_email" in script_text
                            or "FIXTURE_SIGNUP_EMAIL" in script_text
                            or "synthetic_unique_email" in script_text
                        )
                        # Never overwrite dedicated env/local/project signup pins or existing-email
                        # / duplicate-account fixtures. Fresh device+run+case+uuid per attempt otherwise.
                        if uses_signup and signup_src not in {"env", "project_config", "local_fixture_config"}:
                            from app.services.fixture_resolver import format_synthetic_signup_email

                            case_fixture_env["FIXTURE_SIGNUP_EMAIL"] = format_synthetic_signup_email(
                                case_fixture_env.get("MAP_SIGNUP_EMAIL_TEMPLATE"),
                                device_udid=execution.device_udid,
                                run_id=run_id,
                                case_id=cid,
                            )
                        if _runner_accepts_fixture_env and case_fixture_env:
                            run_kwargs["fixture_env"] = case_fixture_env
                        if uses_signup and case_fixture_env.get("FIXTURE_SIGNUP_EMAIL"):
                            try:
                                stamp = {
                                    "case_id": cid,
                                    "device_udid": execution.device_udid,
                                    "run_id": run_id,
                                    "signup_email_domain": (case_fixture_env["FIXTURE_SIGNUP_EMAIL"].split("@")[-1]),
                                    "signup_email_fingerprint": case_fixture_env["FIXTURE_SIGNUP_EMAIL"][:6]
                                    + "…"
                                    + case_fixture_env["FIXTURE_SIGNUP_EMAIL"][-12:],
                                }
                                (case_dir / "signup_email_stamp.json").write_text(
                                    json.dumps(stamp, indent=2),
                                    encoding="utf-8",
                                )
                            except Exception:
                                pass
                        rc_local, stdout, stderr = runner(Path(item["file_path"]), junit_path, **run_kwargs)
                        if case_fixture_env:
                            from app.services.fixture_resolver import redact_fixture_values
                            stdout = redact_fixture_values(stdout, case_fixture_env)
                            stderr = redact_fixture_values(stderr, case_fixture_env)
                        (case_dir / f"pytest_attempt_{attempt_idx}.log").write_text(
                            f"EXIT={rc_local}\n--- STDOUT ---\n{stdout}\n--- STDERR ---\n{stderr}\n",
                            encoding="utf-8",
                        )
                        (case_dir / "pytest.log").write_text(
                            f"EXIT={rc_local}\n--- STDOUT ---\n{stdout}\n--- STDERR ---\n{stderr}\n",
                            encoding="utf-8",
                        )
                        st_l, fk_l, msg_l, j_dur = _parse_junit_case(junit_path)
                        if rc_local != 0 and st_l == "passed":
                            st_l, fk_l, msg_l = (
                                "error",
                                "infra",
                                f"Pytest exited with code {rc_local} despite passing JUnit entries",
                            )
                        dur_l = j_dur or round(time.monotonic() - t0, 3)
                    except Exception as exc:  # noqa: BLE001
                        st_l, fk_l, msg_l, dur_l = "error", "infra", str(exc)[:2000], round(time.monotonic() - t0, 3)
                    return {
                        "status": st_l,
                        "failure_kind": fk_l,
                        "error": msg_l,
                        "exit_code": rc_local,
                        "duration_s": dur_l,
                    }

                def _capture_attempt_artifacts(attempt_idx: int, attempt_res: dict[str, Any]) -> dict[str, Any]:
                    if collect_device_artifacts and execution.platform == "android" and execution.device_udid:
                        try:
                            return collect_independent_adb_artifacts(
                                udid=execution.device_udid,
                                artifact_dir=case_dir,
                                case_id=f"case-{r.id}-a{attempt_idx}",
                                failed_step=cid,
                                failed_locator=str(attempt_res.get("error") or "")[:300] or None,
                                failure_category=(attempt_res.get("failure_kind") or "error"),
                            )
                        except Exception as exc:  # noqa: BLE001
                            return {"errors": [str(exc)]}
                    return {}

                def _recover_attempt(next_attempt: int) -> bool:
                    with _ACTIVE_PROCS_LOCK:
                        if run_id in _CANCELLED_RUNS:
                            return False
                    _append_log(run_id, f"[RECOVERY] {cid}: attempting bounded clean-state & session recovery #{next_attempt}")
                    if collect_device_artifacts and execution.device_udid:
                        try:
                            if execution.platform == "android":
                                from app.services.appium_session_manager import (
                                    cleanup_device_uiautomation,
                                    resolve_adb_binary,
                                    wait_for_device_reconnect,
                                )

                                adb_bin = resolve_adb_binary().get("adb_path") or "adb"
                                reconn = wait_for_device_reconnect(
                                    execution.device_udid,
                                    timeout_s=15.0,
                                    poll_s=1.0,
                                    app_package=app_package,
                                    adb_path=adb_bin,
                                )
                                if not reconn.get("ok"):
                                    _append_log(
                                        run_id,
                                        f"[RECOVERY] {cid}: device '{execution.device_udid}' did not recover cleanly ({reconn.get('detail')})",
                                    )
                                    return False
                                cleanup_device_uiautomation(
                                    execution.device_udid,
                                    adb_path=adb_bin,
                                    remove_all_worker_forwards=True,
                                )
                            clean_r = prepare_clean_app_state(
                                platform=execution.platform,
                                device_udid=execution.device_udid,
                                app_package=app_package,
                                bundle_id=bundle_id,
                                authorize_device=True,
                            )
                            return bool(clean_r.get("ok"))
                        except Exception as rec_exc:  # noqa: BLE001
                            _append_log(run_id, f"[RECOVERY] {cid}: exception during recovery: {rec_exc}")
                            return False
                    return True

                try:
                    recovery = run_with_automatic_recovery(
                        execute_fn=_exec_attempt,
                        capture_artifacts_fn=_capture_attempt_artifacts,
                        recover_device_fn=_recover_attempt,
                        case_title=(tc.title if tc else cid) or cid,
                        case_steps=(tc.steps if tc else "") or "",
                        max_recovery_attempts=1 if execution.platform == "android" else 2,
                    )
                    last_attempt = recovery["attempts"][-1]
                    dur = round(sum(float(a.get("duration_s") or 0.0) for a in recovery["attempts"]), 3)
                    diagnostics = (recovery.get("artifacts") or [{}])[-1] if recovery.get("artifacts") else {}
                    if isinstance(diagnostics, dict):
                        if diagnostics.get("screenshot_path"):
                            r.screenshot_path = diagnostics.get("screenshot_path")
                        if diagnostics.get("xml_path"):
                            r.page_source_path = diagnostics.get("xml_path")
                except Exception as case_exc:  # noqa: BLE001
                    diagnostics = _capture_attempt_artifacts(0, {"failure_kind": "infra", "error": str(case_exc)})
                    if isinstance(diagnostics, dict):
                        if diagnostics.get("screenshot_path"):
                            r.screenshot_path = diagnostics.get("screenshot_path")
                        if diagnostics.get("xml_path"):
                            r.page_source_path = diagnostics.get("xml_path")
                    recovery = {
                        "final_result": "error_infra",
                        "failure_category": "adapter_exception",
                        "recovery_attempts": 0,
                        "attempts": [{"status": "error", "failure_kind": "infra", "error": str(case_exc), "duration_s": 0.0}],
                        "artifacts": [diagnostics] if diagnostics else [],
                    }
                    last_attempt = recovery["attempts"][0]
                    dur = 0.0

                final_res = recovery["final_result"]
                raw_st = (last_attempt.get("status") or "failed").lower()
                cls_info = last_attempt.get("classification") or {}
                is_script_defect = bool(
                    last_attempt.get("failure_kind") == "script_bundle"
                    or cls_info.get("category") == CAT_SCRIPT_BUNDLE_DEFECT
                    or recovery.get("failure_category") == CAT_SCRIPT_BUNDLE_DEFECT
                )
                is_infra_failure = (not is_script_defect) and bool(
                    final_res == "error_infra"
                    or raw_st == "error"
                    or last_attempt.get("failure_kind") == "infra"
                    or cls_info.get("is_infrastructure_failure")
                )
                if is_script_defect:
                    status = "blocked"
                    fkind = "script_bundle"
                    raw_msg = last_attempt.get("error") or "Pytest collection/import failure"
                    msg = raw_msg if raw_msg.startswith("Script/bundle defect") else f"Script/bundle defect: {raw_msg}"
                elif final_res == "passed":
                    status = "passed"
                    fkind = None
                    msg = last_attempt.get("error") or ""
                elif final_res == "skipped" or raw_st == "skipped":
                    status = "skipped"
                    fkind = last_attempt.get("failure_kind") or "skipped"
                    msg = last_attempt.get("error") or ""
                elif final_res == "blocked" or raw_st == "blocked":
                    status = "blocked"
                    fkind = last_attempt.get("failure_kind") or "blocked"
                    msg = last_attempt.get("error") or ""
                elif final_res == "blocked_non_idempotent":
                    status = "blocked"
                    fkind = "non_idempotent_retry_blocked"
                    msg = recovery.get("replay_safety_reason") or last_attempt.get("error") or "Blocked non-idempotent retry"
                elif is_infra_failure:
                    status = "error"
                    fkind = "infra"
                    cat_note = recovery.get("failure_category") or cls_info.get("category") or "recovery_exhausted"
                    msg = last_attempt.get("error") or f"Infrastructure failure ({cat_note})"
                else:
                    status = "failed"
                    cat = recovery.get("failure_category")
                    fkind = cat if cat in {CAT_LOCATOR_NOT_FOUND, CAT_NAVIGATION_FAILURE} else (last_attempt.get("failure_kind") or cat)
                    msg = last_attempt.get("error") or ""

                if fixture_env:
                    from app.services.fixture_resolver import redact_fixture_values
                    msg = redact_fixture_values(msg, fixture_env)
                r.status = status
                r.failure_kind = fkind
                r.message = msg
                r.actual = msg
                r.duration_s = dur
                r.finished_at = _utcnow()
                r.step_results_json = json.dumps(
                    [
                        {
                            "step": f"pytest:{Path(item['file_path']).name}",
                            "status": status,
                            "duration_s": dur,
                            "detail": msg,
                            "recovery_attempts": recovery.get("recovery_attempts", 0),
                            "failure_category": recovery.get("failure_category"),
                            "diagnostics": diagnostics,
                        }
                    ],
                    ensure_ascii=False,
                )
                last_case_passed = status == "passed"
                last_screen_id = tc.screen_id if (tc is not None and status == "passed") else None
                if tc:
                    if execution.platform == "android":
                        tc.android_status = status
                        tc.last_android_run_at = r.finished_at
                    else:
                        tc.ios_status = status
                        tc.last_ios_run_at = r.finished_at

                if status == "passed":
                    passed += 1
                elif status == "failed":
                    failed += 1
                elif status == "blocked":
                    blocked += 1
                elif status == "skipped":
                    skipped += 1
                else:
                    error_infra += 1
                completed += 1
                res_line = f"[{status.upper()}] {cid} ({dur:.2f}s): {msg}"
                log_lines.append(res_line)
                _append_log(run_id, res_line)
                db.commit()
                _set_progress(
                    run_id,
                    completed=completed,
                    passed=passed,
                    failed=failed,
                    blocked=blocked,
                    skipped=skipped,
                    error_infra=error_infra,
                )
                if status == "error":
                    abort_reason = (
                        f"Execution paused/aborted on device {execution.device_udid or 'target'} after unrecovered "
                        f"infrastructure failure on {cid}: {msg[:240]}"
                    )
                    abort_line = f"[ABORTED] {abort_reason}"
                    log_lines.append(abort_line)
                    _append_log(run_id, abort_line)
                    for rem_r in results_by_case.values():
                        if rem_r.status in {"pending", "queued", "running"}:
                            rem_r.status = "not_executed"
                            rem_r.failure_kind = "infrastructure_aborted"
                            rem_r.message = abort_reason
                            rem_r.actual = abort_reason
                            rem_r.duration_s = 0.0
                            rem_r.finished_at = _utcnow()
                    db.commit()
                    break

        execution.passed = passed
        execution.failed = failed
        execution.blocked = blocked
        execution.skipped = skipped
        execution.error_infra = error_infra
        execution.finished_at = _utcnow()
        execution.duration_s = round(time.monotonic() - started, 3)
        with _ACTIVE_PROCS_LOCK:
            was_cancelled = bool(execution.cancel_requested) or (run_id in _CANCELLED_RUNS)
            _CANCELLED_RUNS.discard(run_id)
        has_not_executed = any(row.status == "not_executed" for row in results_by_case.values())
        execution.status = "cancelled" if was_cancelled else ("failed" if (error_infra > 0 and has_not_executed) else "completed")
        not_exec_cnt = sum(1 for row in results_by_case.values() if row.status == "not_executed")
        done_msg = (
            f"[{execution.status.upper()}] Completed {completed} case(s): {passed} passed, {failed} test failed, "
            f"{blocked} blocked, {skipped} skipped, {error_infra} infra error(s), {not_exec_cnt} not executed."
        )
        log_lines.append(done_msg)
        _append_log(run_id, done_msg)
        if execution.log_path:
            Path(execution.log_path).write_text("\n".join(log_lines) + "\n", encoding="utf-8")
        db.commit()
        db.refresh(execution)
        generate_all_reports(db, execution)
        _set_progress(
            run_id,
            status=execution.status,
            current_case=None,
            completed=completed,
            passed=passed,
            failed=failed,
            blocked=blocked,
            skipped=skipped,
            error_infra=error_infra,
            report_html=execution.report_html,
            report_excel=execution.report_excel,
            report_junit=execution.report_junit,
        )
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        err_line = f"[ERROR] Execution aborted: {exc}"
        try:
            _append_log(run_id, err_line)
        except Exception:
            pass
        ex = db.get(Execution, execution_id)
        if ex:
            ex.status = "failed"
            ex.finished_at = _utcnow()
            if ex.log_path:
                try:
                    Path(ex.log_path).parent.mkdir(parents=True, exist_ok=True)
                    Path(ex.log_path).write_text(err_line + "\n", encoding="utf-8")
                except Exception:
                    pass
            db.commit()
        _set_progress(run_id, status="failed", error=str(exc))
    finally:
        with _ACTIVE_PROCS_LOCK:
            _ACTIVE_WORKERS.discard(run_id)
        try:
            from app.services.appium_session_manager import GLOBAL_SLOT_MANAGER

            GLOBAL_SLOT_MANAGER.unprotect_run(run_id)
        except Exception:  # noqa: BLE001
            pass
        if own_session:
            db.close()


def retry_failed_execution(
    db: Session,
    *,
    project_id: int,
    run_id: str,
    statuses: tuple[str, ...] = ("failed", "blocked", "error"),
    authorize_device: bool = False,
    allow_draft: bool = False,
    run_async: bool = True,
    runner: Callable[..., tuple[int, str, str]] | None = None,
) -> dict[str, Any]:
    """Create a retry run targeting failed/blocked/error cases from a prior run_id."""
    orig = db.scalar(
        select(Execution).where(Execution.project_id == project_id, Execution.run_id == run_id)
    )
    if not orig:
        raise LookupError(f"Execution {run_id} not found in project")
    retry_cases = [
        r.case_id
        for r in db.scalars(
            select(ExecutionResult).where(
                ExecutionResult.execution_id == orig.id,
                ExecutionResult.status.in_(statuses),
            )
        ).all()
    ]
    if not retry_cases:
        return {
            "started": False,
            "retry_of_run_id": run_id,
            "retry_case_count": 0,
            "message": f"No cases with status in {list(statuses)} found in {run_id}",
        }
    return start_script_adapter_execution(
        db,
        project_id=project_id,
        platform=orig.platform,
        case_ids=retry_cases,
        device_udid=orig.device_udid,
        appium_url=orig.appium_url,
        app_package=orig.app_package if orig.platform == "android" else None,
        bundle_id=orig.app_package if orig.platform == "ios" else None,
        app_build_path=orig.app_build_path,
        allow_draft=allow_draft,
        authorize_device=authorize_device,
        retry_of_run_id=run_id,
        run_async=run_async,
        runner=runner,
    )


def _format_unified_preflight_message(
    *,
    preflight_ok: bool,
    preflight_by_device: dict[str, Any],
    executable_count: int,
    blocked_count: int,
    manual_excluded: int,
    target_count: int,
) -> str:
    """Human-readable preview message: lead with failing checks, then plan counts."""
    plan_part = f"{executable_count} executable, {blocked_count} blocked"
    if manual_excluded:
        plan_part += f", {manual_excluded} manual-only excluded"
    plan_part += f" across {target_count} target device(s)"
    if preflight_ok:
        return f"Preflight passed · {plan_part}."

    failing: list[str] = []
    for _dev_key, pfd in (preflight_by_device or {}).items():
        for chk in pfd.get("checks") or []:
            if chk.get("ok"):
                continue
            name = str(chk.get("name") or "check").strip()
            detail = str(chk.get("detail") or "").strip()
            rem = str(chk.get("remediation") or "").strip()
            piece = f"{name}: {detail}" if detail else name
            if rem:
                piece = f"{piece} Remediation: {rem}"
            failing.append(piece)
    if failing:
        # Keep the banner actionable; plan counts are secondary context.
        return f"{'; '.join(failing[:3])} · Plan: {plan_part}."
    return f"Preflight reported issues · {plan_part}."


def start_unified_execution(
    db: Session,
    *,
    project_id: int,
    platform: str = "android",
    case_ids: list[str] | None = None,
    script_ids: list[int] | None = None,
    module: str | None = None,
    run_all: bool = False,
    device_udid: str | None = None,
    device_udids: list[str] | None = None,
    appium_url: str | None = None,
    appium_urls_by_device: dict[str, str] | None = None,
    app_package: str | None = None,
    app_activity: str | None = None,
    app_build_path: str | None = None,
    bundle_id: str | None = None,
    reset_strategy: str = "clean_run_start",
    preserve_state_authorized: bool = False,
    auto_generate_scripts: bool = True,
    allow_draft: bool = False,
    authorize_device: bool = False,
    run_async: bool = True,
    runner: Callable[..., tuple[int, str, str]] | None = None,
) -> dict[str, Any]:
    """Unified execution orchestrator: auto-resolves app config, prepares/generates missing scripts
    in approved Figma/DFD sequence, runs automatic preflight, and supports simultaneous multi-device execution.

    Preserves protected execution engine (executor.py, session.py, nav.py, devices.py) untouched.
    """
    from app.services.clean_state_lifecycle import validate_reset_strategy

    project = db.get(Project, project_id)
    if not project:
        raise LookupError(f"Project {project_id} not found")

    # Validate clean-state strategy deterministically
    strategy_info = validate_reset_strategy(reset_strategy, preserve_authorized=preserve_state_authorized)

    # Resolve target devices (multi-device or single-device)
    raw_targets: list[str] = []
    for u in device_udids or []:
        if u and u.strip() and u.strip() not in raw_targets:
            raw_targets.append(u.strip())
    if device_udid and device_udid.strip() and device_udid.strip() not in raw_targets:
        raw_targets.append(device_udid.strip())

    if authorize_device:
        for tgt in (raw_targets or [None]):
            _ensure_no_duplicate_active_execution(db, device_udid=tgt)

    # Auto-resolve package, bundle ID, and launch activity when omitted
    app_cfg = resolve_execution_app_config(
        db,
        project,
        platform=platform,
        device_udid=raw_targets[0] if raw_targets else None,
        app_build_path=app_build_path,
    )
    eff_package = (app_package or "").strip() or app_cfg.get("app_package") if platform == "android" else None
    eff_activity = (app_activity or "").strip() or app_cfg.get("app_activity") if platform == "android" else None
    if platform == "ios":
        requested_bundle = (bundle_id or "").strip() or app_cfg.get("bundle_id")
        eff_bundle = _sanitize_ios_bundle_candidate(project, requested_bundle)
        if requested_bundle and not eff_bundle:
            raise ValueError(
                "iOS Bundle ID incorrectly reuses the Android package name "
                f"'{project.app_package}'. Set a verified iOS bundle ID separately from Android package/activity."
            )
    else:
        eff_bundle = None
    eff_build = (app_build_path or "").strip() or app_cfg.get("app_build_path")
    if platform == "ios":
        from app.services.remote_ios import resolve_ios_appium_url

        eff_appium = resolve_ios_appium_url(db, project_id=project_id, explicit_url=appium_url or app_cfg.get("appium_url"))
    else:
        eff_appium = (appium_url or "").strip() or app_cfg.get("appium_url")
    # Preferred UDID is a hint only — never force it over an empty selection when inventory can auto-pick.

    # Determine selection scope deterministically
    if script_ids or case_ids:
        scope = "selected"
    elif module:
        scope = "module"
    else:
        scope = "all"

    handoff = prepare_execution_handoff(
        db,
        project_id,
        scope=scope,
        platform=platform,
        case_ids=case_ids,
        script_ids=script_ids,
        module=module,
        auto_generate_missing=auto_generate_scripts,
        require_approved=not allow_draft,
    )
    plan = handoff["plan"]

    # Auto-detect connected device(s) if none explicitly passed
    target_devices = list(raw_targets)
    if not target_devices and runner is None:
        try:
            if platform == "android":
                from app.services.adb_transport import ADB_COMMAND_LOCK, refresh_live_android_devices

                with ADB_COMMAND_LOCK:
                    detected = refresh_live_android_devices(app_package=eff_package).get("devices") or []
                connected = [d.udid for d in detected if d.status == "connected"]
            else:
                from app.services.remote_ios import ios_device_inventory

                inventory = ios_device_inventory(
                    db,
                    appium_url=eff_appium,
                    configured_udid=app_cfg.get("device_udid"),
                    bundle_id=eff_bundle,
                    include_preferred_stub=False,
                )
                connected = [str(d.get("udid")) for d in inventory if d.get("status") == "connected" and d.get("udid")]
            if connected:
                target_devices = [connected[0]]
        except Exception:
            pass

    # Run automatic preflight per target device (or once for auto-detect if 0 connected)
    probe_targets: list[str | None] = list(target_devices) if target_devices else [None]
    preflight_by_device: dict[str, dict[str, Any]] = {}
    all_preflight_ok = True
    exec_case_ids = [x["case_id"] for x in plan["executable"]]
    ios_connected_cache: list[str] | None = None
    for tgt in probe_targets:
        key = tgt or "auto"
        dev_appium = (appium_urls_by_device or {}).get(tgt or "") or eff_appium
        if runner is not None:
            preflight_by_device[key] = {"ok": True, "device_udid": tgt, "appium_url": dev_appium, "checks": []}
        elif platform == "ios":
            from app.services.remote_ios import (
                ios_device_inventory,
                preflight_remote_ios,
                validate_ios_app_on_device,
            )

            if ios_connected_cache is None:
                inventory = ios_device_inventory(
                    db,
                    appium_url=dev_appium,
                    configured_udid=app_cfg.get("device_udid"),
                    bundle_id=eff_bundle,
                    include_preferred_stub=False,
                )
                ios_connected_cache = [
                    str(d.get("udid")) for d in inventory if d.get("status") == "connected" and d.get("udid")
                ]
            pf = preflight_remote_ios(
                appium_url=dev_appium,
                device_udid=tgt,
                configured_device_udid=app_cfg.get("device_udid"),
                connected_udids=ios_connected_cache,
                case_ids=exec_case_ids,
                locator_ready=plan["executable_count"] > 0,
            )
            pf_dump = pf.model_dump()
            pf_dump["device_udid"] = tgt
            pf_dump["appium_url"] = dev_appium
            if tgt:
                app_check = validate_ios_app_on_device(
                    db,
                    project=project,
                    appium_url=dev_appium,
                    device_udid=tgt,
                    bundle_id=eff_bundle,
                )
                pf_dump["ios_app_validation"] = app_check
                checks = list(pf_dump.get("checks") or [])
                app_ok = bool(app_check.get("ok")) and app_check.get("installed") is not False
                if app_check.get("android_package_collision"):
                    app_ok = False
                checks.append(
                    {
                        "name": "iOS app installed",
                        "ok": app_ok,
                        "detail": app_check.get("detail") or "App validation incomplete",
                        "remediation": app_check.get("remediation"),
                    }
                )
                pf_dump["checks"] = checks
                if app_check.get("bundle_id") and not eff_bundle and app_check.get("installed") is True:
                    eff_bundle = str(app_check["bundle_id"]).strip()
                if not app_ok:
                    pf_dump["ok"] = False
                    all_preflight_ok = False
            preflight_by_device[key] = pf_dump
            if not pf_dump.get("ok"):
                all_preflight_ok = False
        else:
            from app.services.adb_transport import ADB_COMMAND_LOCK
            from app.services.preflight_reconcile import reconcile_preflight_result

            with ADB_COMMAND_LOCK:
                pf = preflight(
                    platform=platform,
                    device_udid=tgt,
                    appium_url=dev_appium,
                    app_package=eff_package,
                    bundle_id=eff_bundle,
                    case_ids=exec_case_ids,
                    locator_ready=plan["executable_count"] > 0,
                )
                pf = reconcile_preflight_result(
                    pf,
                    platform=platform,
                    appium_url=dev_appium,
                    device_udid=tgt,
                    app_package=eff_package,
                    app_activity=eff_activity,
                )
            pf_dump = pf.model_dump()
            pf_dump["device_udid"] = tgt
            pf_dump["appium_url"] = dev_appium
            preflight_by_device[key] = pf_dump
            if not pf.ok:
                all_preflight_ok = False

    if not authorize_device:
        return {
            "started": False,
            "requires_device_authorization": True,
            "batch_id": None,
            "project_id": project_id,
            "platform": platform,
            "scope": scope,
            "reset_strategy": strategy_info,
            "app_config": {
                **app_cfg,
                "app_package": eff_package,
                "app_activity": eff_activity,
                "bundle_id": eff_bundle,
                "app_build_path": eff_build,
                "appium_url": eff_appium,
            },
            "handoff": {
                "eligible_count": len(handoff["eligible_case_ids"]),
                "executable_count": len(handoff["executable_case_ids"]),
                "blocked_count": len(handoff["blocked_case_ids"]),
                "platform_mismatch_count": len(handoff.get("platform_mismatch_case_ids") or []),
                "excluded_manual_count": len(handoff["excluded_manual_cases"]),
                "excluded_unapproved_count": len(handoff["excluded_unapproved_cases"]),
                "auto_generated_case_ids": handoff["auto_generated_case_ids"],
                "platform_mismatched_cases": handoff.get("platform_mismatched_cases") or [],
                "excluded_manual_cases": handoff["excluded_manual_cases"],
            },
            "plan": plan,
            "target_devices": target_devices,
            "preflight_ok": all_preflight_ok,
            "preflight_by_device": preflight_by_device,
            "message": _format_unified_preflight_message(
                preflight_ok=all_preflight_ok,
                preflight_by_device=preflight_by_device,
                executable_count=plan["executable_count"],
                blocked_count=plan["blocked_count"],
                manual_excluded=len(handoff["excluded_manual_cases"]),
                target_count=len(target_devices) or 1,
            ),
        }

    if plan["executable_count"] == 0:
        raise ValueError(
            f"0 executable scripts matched the selection ({plan['blocked_count']} blocked, "
            f"{len(handoff['excluded_manual_cases'])} manual-only excluded)."
        )

    if runner is None and not all_preflight_ok:
        failing = []
        for dev_key, pfd in preflight_by_device.items():
            for chk in pfd.get("checks") or []:
                if not chk.get("ok"):
                    failing.append(f"[{dev_key}] {chk.get('detail')}")
        raise ValueError("Automatic preflight failed: " + "; ".join(failing))

    for tgt in (target_devices or [None]):
        _ensure_no_duplicate_active_execution(db, device_udid=tgt)

    # Persist explicitly confirmed app config to project when currently blank.
    # Keep Android package/activity and iOS bundle ID separate; never copy Android → iOS.
    # iOS: only clear Android collisions here. Do NOT write an unverified runtime bundle
    # override into the project before XCUITest/WDA session success (install listing on
    # recent CoreDevice hosts is often empty/incomplete).
    changed_cfg = False
    if platform == "android" and eff_package and not project.app_package:
        project.app_package = eff_package
        changed_cfg = True
    if platform == "ios":
        if project.bundle_id and _ios_bundle_collides_with_android_package(project, project.bundle_id):
            project.bundle_id = None
            changed_cfg = True
    if platform == "android" and eff_activity:
        cfg_row = db.scalar(
            select(AppConfig).where(AppConfig.project_id == project_id, AppConfig.key == "app_activity")
        )
        if not cfg_row:
            db.add(AppConfig(project_id=project_id, key="app_activity", value=eff_activity))
            changed_cfg = True
    if changed_cfg:
        db.commit()

    # Dispatch simultaneous per-device execution runs (supports matrix or sharded parallel worker partitioning)
    from app.services.appium_session_manager import partition_cases_for_parallel_workers

    dispatch_targets: list[str | None] = list(target_devices) if target_devices else [None]
    eff_parallel_mode = "sharded" if (len(target_devices) > 1 and str(reset_strategy or "").lower() == "sharded") else "matrix"
    clean_udids = [d for d in dispatch_targets if d]
    all_handoff_dispatch_ids = list(handoff["eligible_case_ids"]) + list(
        handoff.get("platform_mismatch_case_ids") or []
    )
    partitions = (
        partition_cases_for_parallel_workers(all_handoff_dispatch_ids, clean_udids, mode=eff_parallel_mode)
        if clean_udids
        else {}
    )
    # Always assign a batch id for multi-device; also for single-device so later
    # Android+iOS consolidations can still group related portal launches if provided.
    batch_id = f"batch-{uuid.uuid4().hex[:10]}" if len(dispatch_targets) > 1 else None
    runs: list[dict[str, Any]] = []
    for tgt in dispatch_targets:
        dev_appium = (appium_urls_by_device or {}).get(tgt or "") or eff_appium
        device_cases = partitions.get(tgt, all_handoff_dispatch_ids) if tgt else all_handoff_dispatch_ids
        if not device_cases:
            continue
        started_run = start_script_adapter_execution(
            db,
            project_id=project_id,
            platform=platform,
            case_ids=device_cases,
            device_udid=tgt,
            appium_url=dev_appium,
            app_package=eff_package,
            app_activity=eff_activity,
            app_build_path=eff_build,
            bundle_id=eff_bundle,
            allow_draft=allow_draft,
            authorize_device=True,
            run_async=run_async,
            runner=runner,
            reset_strategy=strategy_info,
            preserve_state_authorized=preserve_state_authorized,
            batch_id=batch_id,
        )
        runs.append(
            {
                "run_id": started_run["run_id"],
                "execution_id": started_run["execution_id"],
                "device_udid": tgt,
                "platform": platform,
                "appium_url": dev_appium,
                "status": started_run["status"],
                "assigned_cases": len(device_cases),
                "batch_id": batch_id,
            }
        )

    primary = runs[0]
    return {
        "started": True,
        "requires_device_authorization": False,
        "batch_id": batch_id,
        "run_id": primary["run_id"],
        "execution_id": primary["execution_id"],
        "status": primary["status"],
        "runs": runs,
        "device_count": len(runs),
        "plan": plan,
        "handoff": {
            "eligible_count": len(handoff["eligible_case_ids"]),
            "executable_count": len(handoff["executable_case_ids"]),
            "blocked_count": len(handoff["blocked_case_ids"]),
            "platform_mismatch_count": len(handoff.get("platform_mismatch_case_ids") or []),
            "excluded_manual_count": len(handoff["excluded_manual_cases"]),
            "auto_generated_case_ids": handoff["auto_generated_case_ids"],
        },
        "preflight_by_device": preflight_by_device,
        "app_config": {
            "app_package": eff_package,
            "app_activity": eff_activity,
            "bundle_id": eff_bundle,
            "app_build_path": eff_build,
            "appium_url": eff_appium,
        },
    }
