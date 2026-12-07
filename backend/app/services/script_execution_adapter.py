"""Compatible additive execution adapter for validated generated Appium Python scripts.

Preserves the protected execution engine (executor.py, session.py, nav.py, devices.py) untouched.
Reuses devices.preflight, devices.parse_installed_packages, and reports.generate_all_reports.
Never launches apps or device sessions unless authorize_device=True and preflight passes.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal
from app.models import Execution, ExecutionResult, GeneratedScript, Project, TestCase
from app.services.devices import (
    list_android_devices,
    list_ios_devices_via_host,
    parse_installed_packages,
    preflight,
)
from app.services.reports import generate_all_reports
from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness

_PROGRESS_LOCK = threading.Lock()
_PROGRESS: dict[str, dict[str, Any]] = {}
_UDID_LOCKS_GUARD = threading.Lock()
_UDID_LOCKS: dict[str, threading.Lock] = {}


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
        entry = _PROGRESS.setdefault(run_id, {"run_id": run_id})
        entry.update(fields)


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
    """Validate selected generated scripts, readiness statuses, and optional APK installation status."""
    stmt = select(GeneratedScript).where(
        GeneratedScript.project_id == project_id,
        GeneratedScript.platform == platform,
    )
    if script_ids:
        stmt = stmt.where(GeneratedScript.id.in_(script_ids))
    elif case_ids:
        stmt = stmt.where(GeneratedScript.case_id.in_(case_ids))
    scripts = list(db.scalars(stmt.order_by(GeneratedScript.case_id)).all())

    executable: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    for s in scripts:
        readiness = compute_script_readiness(db, s)
        file_exists = Path(s.file_path).is_file()
        item = {
            "script_id": s.id,
            "case_id": s.case_id,
            "file_path": s.file_path,
            "syntax_valid": s.syntax_valid,
            "readiness": readiness.value,
            "file_exists": file_exists,
        }
        if not file_exists or not s.syntax_valid or readiness == ScriptReadinessStatus.BLOCKED:
            item["reason"] = (
                "Script file missing on disk"
                if not file_exists
                else (s.syntax_message if not s.syntax_valid else "Script readiness is Blocked (unsupported steps or missing locators)")
            )
            blocked.append(item)
        elif readiness == ScriptReadinessStatus.DRAFT and not allow_draft:
            item["reason"] = "Script is Draft (locators are not runtime-verified); verify locators first"
            blocked.append(item)
        else:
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
        "total_selected": len(scripts),
        "executable_count": len(executable),
        "blocked_count": len(blocked),
        "executable": executable,
        "blocked": blocked,
        "app_package": app_package,
        "app_installed": app_installed,
        "app_build_path": app_build_path,
        "app_build_exists": build_exists,
    }


def _parse_junit_case(junit_path: Path) -> tuple[str, str | None, str | None, float]:
    """Return (status, failure_kind, message, duration_s) from a pytest JUnit XML file."""
    if not junit_path.is_file():
        return "error", "infra", "Pytest did not produce JUnit XML output", 0.0
    try:
        root = ET.parse(junit_path).getroot()
    except ET.ParseError as exc:
        return "error", "infra", f"Malformed JUnit XML: {exc}", 0.0
    tc = root.find(".//testcase")
    if tc is None:
        return "error", "infra", "No testcase entry recorded in JUnit XML", 0.0
    duration = float(tc.attrib.get("time") or 0.0)
    failure = tc.find("failure")
    if failure is not None:
        return "failed", "assertion", (failure.attrib.get("message") or failure.text or "Assertion failed")[:2000], duration
    error = tc.find("error")
    if error is not None:
        return "error", "infra", (error.attrib.get("message") or error.text or "Runtime error")[:2000], duration
    skipped = tc.find("skipped")
    if skipped is not None:
        msg = (skipped.attrib.get("message") or skipped.text or "Skipped")[:2000]
        kind = "blocked" if "blocked" in msg.lower() else "skipped"
        return kind, kind, msg, duration
    return "passed", None, "Passed", duration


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
) -> tuple[int, str, str]:
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        str(script_path),
        "-v",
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
    proc = subprocess.run(
        cmd,
        cwd=str(script_path.parent.parent),
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )
    return proc.returncode, proc.stdout or "", proc.stderr or ""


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
) -> dict[str, Any]:
    """Execute actual validated generated Appium Python scripts via compatible pytest adapter.

    Requires authorize_device=True (unless dry-preview) and never mutates protected engine files.
    """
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
        chosen = next((d for d in devs if d.udid == device_udid), devs[0] if devs else None)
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

    worker_args = (
        execution.id,
        run_id,
        plan,
        eff_appium,
        eff_package,
        app_activity,
        app_build_path,
        eff_bundle,
        runner or _default_pytest_runner,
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
    *,
    external_db: Session | None = None,
) -> None:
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
        log_lines: list[str] = [f"[{_utcnow().isoformat()}] Starting generated script adapter run {run_id}"]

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
                log_lines.append(f"[BLOCKED] {item['case_id']}: {r.message}")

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

            for item in plan["executable"]:
                db.refresh(execution)
                if execution.cancel_requested:
                    log_lines.append(f"[CANCELLED] Run {run_id} cancelled before {item['case_id']}")
                    break
                cid = item["case_id"]
                _set_progress(run_id, current_case=cid)
                r = results_by_case.get(cid)
                if not r:
                    continue
                r.started_at = _utcnow()
                case_dir = run_dir / cid
                case_dir.mkdir(parents=True, exist_ok=True)
                junit_path = case_dir / "junit.xml"
                t0 = time.monotonic()
                try:
                    rc, stdout, stderr = runner(
                        Path(item["file_path"]),
                        junit_path,
                        platform=execution.platform,
                        appium_url=appium_url,
                        device_udid=execution.device_udid,
                        app_package=app_package,
                        app_activity=app_activity,
                        app_build_path=app_build_path,
                        bundle_id=bundle_id,
                    )
                    (case_dir / "pytest.log").write_text(
                        f"EXIT={rc}\n--- STDOUT ---\n{stdout}\n--- STDERR ---\n{stderr}\n",
                        encoding="utf-8",
                    )
                    status, fkind, msg, j_dur = _parse_junit_case(junit_path)
                    dur = j_dur or round(time.monotonic() - t0, 3)
                except Exception as exc:  # noqa: BLE001
                    status, fkind, msg, dur = "error", "infra", str(exc)[:2000], round(time.monotonic() - t0, 3)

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
                        }
                    ],
                    ensure_ascii=False,
                )
                # Update TestCase status on DB
                tc = db.scalar(
                    select(TestCase).where(
                        TestCase.project_id == execution.project_id, TestCase.case_id == cid
                    )
                )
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
                log_lines.append(f"[{status.upper()}] {cid} ({dur:.2f}s): {msg}")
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
        execution.status = "cancelled" if execution.cancel_requested else "completed"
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
        ex = db.get(Execution, execution_id)
        if ex:
            ex.status = "failed"
            ex.finished_at = _utcnow()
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
