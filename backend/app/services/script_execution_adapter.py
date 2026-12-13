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
    cleanup_stale_and_duplicate_scripts,
    generate_script_for_case,
    is_case_manual_only,
    is_script_stale,
)
from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness

_PROGRESS_LOCK = threading.Lock()
_PROGRESS: dict[str, dict[str, Any]] = {}
_UDID_LOCKS_GUARD = threading.Lock()
_UDID_LOCKS: dict[str, threading.Lock] = {}
_ACTIVE_PROCS_LOCK = threading.Lock()
_ACTIVE_PROCS: dict[str, subprocess.Popen[str]] = {}
_CANCELLED_RUNS: set[str] = set()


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
            db.commit()
    _set_progress(run_id, status="cancelled")
    return killed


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


def get_script_metrics_summary(db: Session, project_id: int) -> dict[str, Any]:
    """Return accurate separated script metrics (unique cases vs Android vs iOS vs total files)."""
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    valid_ids = {c.case_id for c in cases}
    scripts = list(db.scalars(select(GeneratedScript).where(GeneratedScript.project_id == project_id)).all())

    seen_pairs: set[tuple[str, str]] = set()
    duplicates = 0
    orphans = 0
    android_cases: set[str] = set()
    ios_cases: set[str] = set()
    unique_cases: set[str] = set()
    for s in scripts:
        if s.case_id not in valid_ids:
            orphans += 1
            continue
        pair = (s.case_id, s.platform)
        if pair in seen_pairs:
            duplicates += 1
            continue
        seen_pairs.add(pair)
        unique_cases.add(s.case_id)
        if s.platform == "android":
            android_cases.add(s.case_id)
        elif s.platform == "ios":
            ios_cases.add(s.case_id)

    manual_only_count = sum(1 for c in cases if is_case_manual_only(c))
    approved_count = sum(1 for c in cases if (c.approval_status or "").lower() == "approved")
    eligible_count = sum(
        1 for c in cases if (c.approval_status or "").lower() == "approved" and not is_case_manual_only(c)
    )
    return {
        "project_id": project_id,
        "total_cases": len(cases),
        "approved_cases": approved_count,
        "eligible_cases": eligible_count,
        "manual_only_cases": manual_only_count,
        "unique_cases_with_scripts": len(unique_cases),
        "android_scripts": len(android_cases),
        "ios_scripts": len(ios_cases),
        "total_script_files": len(scripts),
        "duplicates_found": duplicates,
        "orphans_found": orphans,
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
        if project.bundle_id:
            eff_bundle = project.bundle_id.strip()
            sources["bundle_id"] = "project_config"
        elif settings.default_project_app_package and _project_evidence_matches_package(
            db, project, settings.default_project_app_package
        ):
            eff_bundle = settings.default_project_app_package.strip()
            sources["bundle_id"] = "project_evidence_default"

    return {
        "project_id": project.id,
        "project_name": project.name,
        "platform": platform,
        "app_package": eff_package,
        "app_activity": eff_activity,
        "bundle_id": eff_bundle,
        "app_build_path": eff_build_path,
        "appium_url": settings.default_appium_url if platform == "android" else settings.ios_appium_url,
        "sources": sources,
        "builds": platform_builds,
        "installed_candidates": installed_candidates,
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
    excluded_manual: list[dict[str, Any]] = []
    for s in scripts:
        tc = tc_map.get(s.case_id)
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
        if tc and (tc.automation_readiness or "").startswith("superseded|"):
            blocked.append(
                {
                    "script_id": s.id,
                    "case_id": s.case_id,
                    "module": tc.module,
                    "case_title": tc.title,
                    "sequence_index": tc.sequence_index,
                    "reason": "Source test case was superseded by TC-GEN-UNIV-001; regenerate before execution",
                }
            )
            continue
        if (s.syntax_message or "").startswith("stale_superseded:"):
            blocked.append(
                {
                    "script_id": s.id,
                    "case_id": s.case_id,
                    "module": tc.module if tc else None,
                    "case_title": tc.title if tc else None,
                    "sequence_index": tc.sequence_index if tc else None,
                    "reason": "Script is semantically outdated (stale_superseded); regenerate before execution",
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
        elif readiness == ScriptReadinessStatus.DRAFT and not allow_draft:
            item["reason"] = "Script is Draft; regenerate or authorize execution with allow_draft"
            blocked.append(item)
        else:
            # Design Ready / Ready for Execution / Runtime Verified scripts are directly executable;
            # actual locator availability is validated automatically during Appium execution.
            item["runtime_locator_validation"] = (
                "pre_verified"
                if readiness in {ScriptReadinessStatus.READY_FOR_EXECUTION, ScriptReadinessStatus.RUNTIME_VERIFIED}
                else "automatic_during_execution"
            )
            executable.append(item)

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
        "total_selected": len(executable) + len(blocked),
        "executable_count": len(executable),
        "blocked_count": len(blocked),
        "excluded_manual_count": len(excluded_manual),
        "executable": executable,
        "blocked": blocked,
        "excluded_manual": excluded_manual,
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

    eligible_cases: list[TestCase] = []
    excluded_manual: list[dict[str, Any]] = []
    excluded_unapproved: list[dict[str, Any]] = []
    for tc in matched_cases:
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

    eligible_ids = [tc.case_id for tc in eligible_cases]
    plan = (
        validate_script_run_plan(db, project_id, platform=platform, case_ids=eligible_ids)
        if eligible_ids
        else validate_script_run_plan(db, project_id, platform=platform, case_ids=["__none__"])
    )

    executable_case_ids = [item["case_id"] for item in plan["executable"]]
    executable_script_ids = [item["script_id"] for item in plan["executable"]]
    blocked_case_ids = [item["case_id"] for item in plan["blocked"]]

    parts = [f"{len(executable_case_ids)} executable"]
    if auto_generated_case_ids:
        parts.append(f"{len(auto_generated_case_ids)} auto-generated/refreshed")
    if blocked_case_ids:
        parts.append(f"{len(blocked_case_ids)} blocked")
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
                message = (outcome.attrib.get("message") or outcome.text or fallback)[:2000]
                if tag == "skipped" and "blocked" in message.lower():
                    return "blocked", "blocked", message, duration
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
    log_cb: Callable[[str], None] | None = None,
) -> tuple[int, str, str]:
    from app.services.appium_session_manager import GLOBAL_SLOT_MANAGER
    from app.services.clean_state_lifecycle import prepare_clean_app_state

    if not device_udid:
        raise ValueError("An explicit device UDID is required for execution")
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
        if skip_splash_verification is not None:
            env["SKIP_SPLASH_VERIFICATION"] = "true" if skip_splash_verification else "false"
        with _ACTIVE_PROCS_LOCK:
            if run_id in _CANCELLED_RUNS:
                return -1, "", f"Run {run_id} cancelled before pytest launch"
        proc = subprocess.Popen(
            cmd,
            cwd=str(script_path.parent.parent),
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
        try:
            while True:
                rc_poll = proc.poll()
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
                time.sleep(0.25)
        finally:
            with _ACTIVE_PROCS_LOCK:
                if _ACTIVE_PROCS.get(run_id) is proc:
                    _ACTIVE_PROCS.pop(run_id, None)
        reader.join(timeout=3)
    finally:
        GLOBAL_SLOT_MANAGER.release_slot(device_udid, run_id)
    return rc, "".join(out_lines), ""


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
) -> dict[str, Any]:
    """Execute actual validated generated Appium Python scripts via compatible pytest adapter.

    Requires authorize_device=True (unless dry-preview) and never mutates protected engine files.
    """
    from app.services.clean_state_lifecycle import validate_reset_strategy

    strategy = validate_reset_strategy(reset_strategy, preserve_authorized=preserve_state_authorized)
    project = db.get(Project, project_id)
    if not project:
        raise LookupError(f"Project {project_id} not found")

    eff_package = app_package or (project.app_package if platform == "android" else None)
    eff_bundle = bundle_id or (project.bundle_id if platform == "ios" else None)
    eff_appium = appium_url or (settings.default_appium_url if platform == "android" else settings.ios_appium_url)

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

    # Preflight gate when running real devices (skipped only when custom test runner injected)
    pf_dict: dict[str, Any] = {"ok": True, "checks": []}
    device_name = device_udid
    os_version: str | None = None
    if runner is None:
        pf = preflight(
            platform=platform,
            device_udid=device_udid,
            appium_url=eff_appium,
            app_package=eff_package,
            bundle_id=eff_bundle,
            case_ids=[x["case_id"] for x in plan["executable"]],
            locator_ready=plan["executable_count"] > 0,
        )
        pf_dict = pf.model_dump()
        if not pf.ok:
            raise ValueError(
                "Preflight failed: "
                + "; ".join(c.detail for c in pf.checks if c.status == "fail")
            )
        devs = list_android_devices(app_package=eff_package) if platform == "android" else list_ios_devices_via_host(appium_url=eff_appium)
        chosen = next((d for d in devs if d.udid == device_udid), None) if device_udid else next(iter(devs), None)
        if not chosen and device_udid:
            raise ValueError(f"Requested device {device_udid} is no longer available")
        if chosen:
            device_udid = chosen.udid
            device_name = chosen.name or chosen.udid
            os_version = chosen.os_version

    if plan["total_selected"] == 0:
        raise ValueError("No generated scripts matched the selection for this project/platform")

    run_id = f"run-{uuid.uuid4().hex[:12]}"
    run_dir = settings.reports_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    log_path = run_dir / "adapter.log"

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
    )
    db.add(execution)
    db.flush()

    for item in [*plan["executable"], *plan["blocked"]]:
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
        runner or partial(_default_pytest_runner, preserve_state=strategy == "preserve_state", skip_splash_verification=skip_splash),
        runner is None,
        strategy,
    )
    if run_async:
        t = threading.Thread(
            target=_execute_adapter_run,
            args=worker_args,
            daemon=True,
            name=f"script-adapter-{run_id}",
        )
        t.start()
    else:
        _execute_adapter_run(*worker_args, external_db=db)
        db.refresh(execution)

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
    *,
    external_db: Session | None = None,
) -> None:
    import inspect

    from app.services.clean_state_lifecycle import prepare_clean_app_state
    from app.services.execution_recovery import (
        CAT_LOCATOR_NOT_FOUND,
        CAT_NAVIGATION_FAILURE,
        classify_execution_failure,
        collect_independent_adb_artifacts,
        run_with_automatic_recovery,
    )

    own_session = external_db is None
    db = external_db or SessionLocal()
    started = time.monotonic()
    try:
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
            except (TypeError, ValueError):
                _runner_accepts_preserve = False
                _runner_accepts_log_cb = False
                _runner_accepts_run_id = False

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
                        rc_local, stdout, stderr = runner(Path(item["file_path"]), junit_path, **run_kwargs)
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
                    _append_log(run_id, f"[RECOVERY] {cid}: attempting bounded clean-state recovery #{next_attempt}")
                    if collect_device_artifacts and execution.device_udid:
                        try:
                            clean_r = prepare_clean_app_state(
                                platform=execution.platform,
                                device_udid=execution.device_udid,
                                app_package=app_package,
                                bundle_id=bundle_id,
                                authorize_device=True,
                            )
                            return bool(clean_r.get("ok"))
                        except Exception:
                            return False
                    return True

                try:
                    recovery = run_with_automatic_recovery(
                        execute_fn=_exec_attempt,
                        capture_artifacts_fn=_capture_attempt_artifacts,
                        recover_device_fn=_recover_attempt,
                        case_title=(tc.title if tc else cid) or cid,
                        case_steps=(tc.steps if tc else "") or "",
                        max_recovery_attempts=2,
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
                if final_res == "passed":
                    status = "passed"
                    fkind = None
                    msg = last_attempt.get("error") or ""
                elif final_res == "blocked_non_idempotent":
                    status = "blocked"
                    fkind = "non_idempotent_retry_blocked"
                    msg = recovery.get("replay_safety_reason") or last_attempt.get("error") or "Blocked non-idempotent retry"
                elif final_res == "error_infra":
                    status = "error"
                    fkind = recovery.get("failure_category") or "recovery_exhausted"
                    msg = last_attempt.get("error") or "Infrastructure recovery exhausted"
                else:
                    raw_st = (last_attempt.get("status") or "failed").lower()
                    if raw_st == "skipped":
                        status = "skipped"
                        fkind = last_attempt.get("failure_kind")
                        msg = last_attempt.get("error") or ""
                    else:
                        status = "failed"
                        cat = recovery.get("failure_category")
                        fkind = cat if cat in {CAT_LOCATOR_NOT_FOUND, CAT_NAVIGATION_FAILURE} else (last_attempt.get("failure_kind") or cat)
                        msg = last_attempt.get("error") or ""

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
        execution.status = "cancelled" if was_cancelled else "completed"
        done_msg = f"[{execution.status.upper()}] Completed {completed} case(s): {passed} passed, {failed} failed, {blocked} blocked, {skipped} skipped, {error_infra} infra."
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
    eff_bundle = (bundle_id or "").strip() or app_cfg.get("bundle_id") if platform == "ios" else None
    eff_build = (app_build_path or "").strip() or app_cfg.get("app_build_path")
    eff_appium = (appium_url or "").strip() or app_cfg.get("appium_url")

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
            detected = (
                list_android_devices(app_package=eff_package)
                if platform == "android"
                else list_ios_devices_via_host(appium_url=eff_appium)
            )
            connected = [d.udid for d in detected if d.status == "connected"]
            if connected:
                target_devices = [connected[0]]
        except Exception:
            pass

    # Run automatic preflight per target device (or once for auto-detect if 0 connected)
    probe_targets: list[str | None] = list(target_devices) if target_devices else [None]
    preflight_by_device: dict[str, dict[str, Any]] = {}
    all_preflight_ok = True
    exec_case_ids = [x["case_id"] for x in plan["executable"]]
    for tgt in probe_targets:
        key = tgt or "auto"
        dev_appium = (appium_urls_by_device or {}).get(tgt or "") or eff_appium
        if runner is not None:
            preflight_by_device[key] = {"ok": True, "device_udid": tgt, "appium_url": dev_appium, "checks": []}
        else:
            from app.services.preflight_reconcile import reconcile_preflight_result

            pf = preflight(
                platform=platform,
                device_udid=tgt,
                appium_url=dev_appium,
                app_package=eff_package,
                bundle_id=eff_bundle,
                case_ids=exec_case_ids,
                locator_ready=plan["executable_count"] > 0,
            )
            pf = reconcile_preflight_result(pf, platform=platform, appium_url=dev_appium)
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
                "excluded_manual_count": len(handoff["excluded_manual_cases"]),
                "excluded_unapproved_count": len(handoff["excluded_unapproved_cases"]),
                "auto_generated_case_ids": handoff["auto_generated_case_ids"],
                "excluded_manual_cases": handoff["excluded_manual_cases"],
            },
            "plan": plan,
            "target_devices": target_devices,
            "preflight_ok": all_preflight_ok,
            "preflight_by_device": preflight_by_device,
            "message": (
                f"Preflight {'passed' if all_preflight_ok else 'reported issues'} · "
                f"{plan['executable_count']} executable, {plan['blocked_count']} blocked"
                + (
                    f", {len(handoff['excluded_manual_cases'])} manual-only excluded"
                    if handoff["excluded_manual_cases"]
                    else ""
                )
                + f" across {len(target_devices) or 1} target device(s)."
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
                if chk.get("status") == "fail":
                    failing.append(f"[{dev_key}] {chk.get('detail')}")
        raise ValueError("Automatic preflight failed: " + "; ".join(failing))

    # Persist explicitly confirmed app config to project when currently blank
    changed_cfg = False
    if platform == "android" and eff_package and not project.app_package:
        project.app_package = eff_package
        changed_cfg = True
    if platform == "ios" and eff_bundle and not project.bundle_id:
        project.bundle_id = eff_bundle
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
    partitions = (
        partition_cases_for_parallel_workers(handoff["eligible_case_ids"], clean_udids, mode=eff_parallel_mode)
        if clean_udids
        else {}
    )
    batch_id = f"batch-{uuid.uuid4().hex[:10]}" if len(dispatch_targets) > 1 else None
    runs: list[dict[str, Any]] = []
    for tgt in dispatch_targets:
        dev_appium = (appium_urls_by_device or {}).get(tgt or "") or eff_appium
        device_cases = partitions.get(tgt, handoff["eligible_case_ids"]) if tgt else handoff["eligible_case_ids"]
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
        )
        runs.append(
            {
                "run_id": started_run["run_id"],
                "execution_id": started_run["execution_id"],
                "device_udid": tgt,
                "appium_url": dev_appium,
                "status": started_run["status"],
                "assigned_cases": len(device_cases),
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
