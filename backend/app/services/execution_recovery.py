"""Mandatory clean-state policy, failure classification, automatic recovery, and independent ADB artifact capture (Phases 5 & 6).

Guarantees:
  - Every authorized run/scenario starts from a verified clean app state (mandatory, not silently bypassable).
  - Infrastructure failures (UiAutomator2 crash, invalid session, socket hang-up, ADB disconnect, timeout)
    are classified separately from application failures and NEVER invalidate Figma locators.
  - Independent ADB fallback captures screenshots, logcat, crash dumps, and redacted capabilities even
    when UiAutomator2 is completely dead.
  - Automatic recovery (default max 2 attempts) only retries replay-safe/idempotent operations and
    isolates failed devices so parallel devices continue unaffected.
"""
from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.services.appium_session_manager import resolve_adb_binary


# Failure categories (Phase 6)
CAT_APP_ASSERTION = "application_assertion_failure"
CAT_LOCATOR_NOT_FOUND = "locator_not_found"
CAT_NAVIGATION_FAILURE = "navigation_failure"
CAT_APPIUM_SESSION = "appium_session_failure"
CAT_INSTRUMENTATION_CRASH = "instrumentation_crash"
CAT_DEVICE_DISCONNECT = "device_disconnection"
CAT_INFRA_TIMEOUT = "infrastructure_timeout"
CAT_RECOVERY_EXHAUSTED = "recovery_exhausted"
CAT_SCRIPT_BUNDLE_DEFECT = "script_bundle_defect"

RECOVERABLE_INFRA_CATEGORIES = {
    CAT_INSTRUMENTATION_CRASH,
    CAT_APPIUM_SESSION,
    CAT_DEVICE_DISCONNECT,
    CAT_INFRA_TIMEOUT,
}

# Non-idempotent operations that must NEVER be blindly retried after a crash
_NON_IDEMPOTENT_RE = re.compile(
    r"\b(create\s+account|submit\s+sign\s*up|register\s+new\s+user|print\s+photo|send\s+print|checkout|payment|charge|delete\s+account)\b",
    re.IGNORECASE,
)

_SENSITIVE_CAP_KEYS = ("token", "password", "secret", "key", "auth", "cookie")


def redact_capabilities(caps: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(caps, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in caps.items():
        if any(s in str(k).lower() for s in _SENSITIVE_CAP_KEYS):
            out[k] = "***REDACTED***"
        else:
            out[k] = v
    return out


def classify_execution_failure(error_text: str | None, exit_code: int | None = None) -> dict[str, Any]:
    """Distinguish infrastructure failures, script/bundle defects, and application/locator failures."""
    txt = (error_text or "").lower()
    if (
        any(
            tok in txt
            for tok in (
                "script_bundle_defect",
                "collection failure",
                "error collecting",
                "cannot import name",
                "importerror",
                "modulenotfounderror",
                "syntaxerror",
                "indentationerror",
            )
        )
        or ("during collection" in txt and "interrupted" in txt)
    ):
        cat = CAT_SCRIPT_BUNDLE_DEFECT
        return {
            "category": cat,
            "failure_kind": "script_bundle",
            "is_infrastructure_failure": False,
            "recoverable": False,
            "invalidate_figma_locators": False,
            "exit_code": exit_code,
        }
    if (
        "instrumentation process is not running" in txt
        or "instrumentation process cannot be initialized" in txt
        or "cannot be proxied to uiautomator2 server" in txt
        or "uiautomation not connected" in txt
        or "uiautomationservice" in txt
        or ("already registered" in txt and "uiautomation" in txt)
        or ("uiautomator2" in txt and any(tok in txt for tok in ("crashed", "not running", "terminated", "exited")))
    ):
        cat = CAT_INSTRUMENTATION_CRASH
    elif (
        any(
            tok in txt
            for tok in (
                "device offline",
                "device not found",
                "adb error",
                "adb.exe: error",
                "device unauthorized",
                "no devices/emulators",
                "adb returned non-zero",
                "error: closed",
                "error: device",
            )
        )
        or bool(re.search(r"device\s+['\"]?[^'\"\s]+['\"]?\s+not found", txt))
    ):
        cat = CAT_DEVICE_DISCONNECT
    elif any(
        tok in txt
        for tok in (
            "invalid session id",
            "session not created",
            "sessionnotcreatedexception",
            "socket hang up",
            "econnreset",
            "connection refused",
            "could not proxy command to the remote server",
            "cannot proxy",
        )
    ):
        cat = CAT_APPIUM_SESSION
    elif any(
        tok in txt
        for tok in (
            "readtimeouterror",
            "infrastructure timeout",
            "command timed out",
            "adbexectimeout",
            "uiautomator2serverlaunchtimeout",
            "uiautomator2serverinstalltimeout",
            "uiautomator2serverreadtimeout",
            "pytest timed out after",
        )
    ):
        cat = CAT_INFRA_TIMEOUT
    elif "nav-path-001" in txt or "did not load" in txt or ("navigation" in txt and "failed" in txt):
        cat = CAT_NAVIGATION_FAILURE
    elif any(
        tok in txt
        for tok in (
            "nosuchelementexception",
            "locator not found",
            "unable to locate element",
            "runtime locator validation failed",
        )
    ):
        cat = CAT_LOCATOR_NOT_FOUND
    else:
        cat = CAT_APP_ASSERTION

    is_infra = cat in RECOVERABLE_INFRA_CATEGORIES
    return {
        "category": cat,
        "failure_kind": "infra"
        if is_infra
        else (
            CAT_LOCATOR_NOT_FOUND
            if cat == CAT_LOCATOR_NOT_FOUND
            else (CAT_NAVIGATION_FAILURE if cat == CAT_NAVIGATION_FAILURE else "assertion")
        ),
        "is_infrastructure_failure": is_infra,
        "recoverable": is_infra,
        "invalidate_figma_locators": False,  # NEVER invalidate Figma IDs due to runtime/infra failures
        "exit_code": exit_code,
    }


def is_case_replay_safe(title: str | None, steps: str | None = None, test_type: str | None = None) -> tuple[bool, str]:
    """Return (safe, reason). Non-idempotent operations are never blindly retried."""
    blob = f"{title or ''} {steps or ''} {test_type or ''}"
    m = _NON_IDEMPOTENT_RE.search(blob)
    if m:
        return False, f"Non-idempotent operation detected ('{m.group(0)}'); automatic blind retry blocked."
    return True, "Idempotent UI/navigation/validation scenario; safe for clean-state retry."


def evaluate_clean_state_policy(
    *,
    operation: str,
    requested_policy: str | None = None,
    platform: str = "android",
    qa_authorized_preserve: bool = False,
) -> dict[str, Any]:
    """Enforce mandatory clean-state policy (Phase 5)."""
    op = (operation or "new_run").lower()
    if op in {"connectivity_check", "locator_mapping", "script_generation"}:
        return {
            "required": False,
            "policy": "none",
            "reason": f"Operation '{op}' must never reset device or application state.",
        }

    req = (requested_policy or "clean_run_start").lower()
    if op == "dependent_journey_step" and req == "preserve_state":
        return {
            "required": False,
            "policy": "preserve_state",
            "reason": "Dependent step within an approved continuous journey preserves verified state.",
        }
    if req == "preserve_state" and not qa_authorized_preserve:
        return {
            "required": True,
            "policy": "clean_run_start",
            "enforced_override": True,
            "reason": "Clean-state initialization is mandatory; preserve_state requires explicit QA authorization.",
        }

    ios_note = (
        "iOS clean-state requires authorized app reinstall; persistent Keychain/auth data may require backend reset."
        if platform.lower() == "ios"
        else None
    )
    return {
        "required": True,
        "policy": "clean_run_start" if req not in {"clean_per_journey", "clean_run_start"} else req,
        "enforced_override": False,
        "platform": platform.lower(),
        "ios_limitation": ios_note,
        "block_on_failure": True,
        "reason": f"Mandatory clean-state initialization enforced for '{op}'.",
    }


def collect_independent_adb_artifacts(
    *,
    udid: str,
    artifact_dir: Path,
    case_id: str,
    failed_step: str | None = None,
    failed_locator: str | None = None,
    failure_category: str | None = None,
    capabilities: dict[str, Any] | None = None,
    adb_path: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    allow_uiautomator_dump: bool = False,
) -> dict[str, Any]:
    """Capture screenshot, logcat, instrumentation status, and redacted metadata directly via ADB.

    By default skips `adb shell uiautomator dump` so diagnostic capture cannot contend with or
    kill an active UiAutomator2 UiAutomation binder on Android 15/16.
    """
    artifact_dir.mkdir(parents=True, exist_ok=True)
    adb = adb_path or resolve_adb_binary().get("adb_path") or "adb"
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    prefix = f"{case_id}_{udid}_{ts}"
    artifacts: dict[str, Any] = {
        "udid": udid,
        "case_id": case_id,
        "captured_at": ts,
        "screenshot_path": None,
        "xml_path": None,
        "logcat_path": None,
        "instrumentation_path": None,
        "metadata_path": None,
        "errors": [],
    }

    # 1. Screenshot via adb exec-out screencap -p
    shot_file = artifact_dir / f"{prefix}_screenshot.png"
    try:
        res = runner([adb, "-s", udid, "exec-out", "screencap", "-p"], capture_output=True, timeout=10)
        if res.returncode == 0 and res.stdout:
            shot_file.write_bytes(res.stdout)
            artifacts["screenshot_path"] = str(shot_file)
        else:
            artifacts["errors"].append(f"screencap rc={res.returncode}")
    except Exception as exc:
        artifacts["errors"].append(f"screencap error: {exc}")

    # 1b. Optional UI XML hierarchy dump (disabled by default to avoid UiAutomation binder collision)
    if allow_uiautomator_dump:
        xml_file = artifact_dir / f"{prefix}_page_source.xml"
        try:
            runner([adb, "-s", udid, "shell", "uiautomator", "dump", "/sdcard/window_dump.xml"], capture_output=True, text=True, timeout=10)
            res = runner([adb, "-s", udid, "exec-out", "cat", "/sdcard/window_dump.xml"], capture_output=True, text=True, timeout=10)
            if res.returncode == 0 and (res.stdout or "").strip():
                xml_file.write_text(res.stdout, encoding="utf-8", errors="replace")
                artifacts["xml_path"] = str(xml_file)
        except Exception as exc:
            artifacts["errors"].append(f"xml dump error: {exc}")

    # 2. Android logcat (recent 400 lines including crash buffer)
    logcat_file = artifact_dir / f"{prefix}_logcat.txt"
    try:
        res = runner([adb, "-s", udid, "logcat", "-d", "-t", "400"], capture_output=True, text=True, timeout=10)
        if res.returncode == 0:
            logcat_file.write_text(res.stdout or "", encoding="utf-8", errors="replace")
            artifacts["logcat_path"] = str(logcat_file)
        else:
            artifacts["errors"].append(f"logcat rc={res.returncode}")
    except Exception as exc:
        artifacts["errors"].append(f"logcat error: {exc}")

    # 3. Instrumentation & foreground activity status
    inst_file = artifact_dir / f"{prefix}_instrumentation.txt"
    try:
        res = runner([adb, "-s", udid, "shell", "dumpsys", "activity", "top"], capture_output=True, text=True, timeout=10)
        if res.returncode == 0:
            inst_file.write_text((res.stdout or "")[:8000], encoding="utf-8", errors="replace")
            artifacts["instrumentation_path"] = str(inst_file)
    except Exception as exc:
        artifacts["errors"].append(f"dumpsys error: {exc}")

    # 4. Redacted diagnostic metadata JSON (always written)
    meta_file = artifact_dir / f"{prefix}_diagnostics.json"
    meta_payload = {
        "case_id": case_id,
        "udid": udid,
        "captured_at": ts,
        "failed_step": failed_step,
        "failed_locator": failed_locator,
        "failure_category": failure_category,
        "capabilities": redact_capabilities(capabilities),
        "artifacts": {
            "screenshot_path": artifacts["screenshot_path"],
            "xml_path": artifacts["xml_path"],
            "logcat_path": artifacts["logcat_path"],
            "instrumentation_path": artifacts["instrumentation_path"],
        },
        "capture_errors": artifacts["errors"],
    }
    meta_file.write_text(json.dumps(meta_payload, indent=2), encoding="utf-8")
    artifacts["metadata_path"] = str(meta_file)
    return artifacts


def run_with_automatic_recovery(
    *,
    execute_fn: Callable[[int], dict[str, Any]],
    capture_artifacts_fn: Callable[[int, dict[str, Any]], dict[str, Any]],
    recover_device_fn: Callable[[int], bool],
    case_title: str,
    case_steps: str = "",
    max_recovery_attempts: int = 2,
) -> dict[str, Any]:
    """Run a case with bounded automatic recovery for recoverable infrastructure crashes."""
    attempts_log: list[dict[str, Any]] = []
    attempt = 0
    while True:
        res = execute_fn(attempt)
        status = (res.get("status") or "").lower()
        if status in {"passed", "skipped", "blocked"}:
            return {
                "final_result": status,
                "original_result": attempts_log[0]["status"] if attempts_log else status,
                "failure_category": res.get("failure_kind") if status != "passed" else None,
                "recovery_attempts": attempt,
                "attempts": attempts_log + [res],
                "artifacts": [a.get("artifacts") for a in attempts_log if a.get("artifacts")],
            }

        classification = classify_execution_failure(res.get("error"), res.get("exit_code"))
        res_with_kind = {**res, "failure_kind": classification["failure_kind"]}
        artifacts = capture_artifacts_fn(attempt, res_with_kind)
        entry = {**res_with_kind, "classification": classification, "artifacts": artifacts, "attempt": attempt}
        attempts_log.append(entry)

        if not classification["recoverable"]:
            return {
                "final_result": "failed",
                "original_result": attempts_log[0]["status"],
                "failure_category": classification["category"],
                "recovery_attempts": attempt,
                "attempts": attempts_log,
                "artifacts": [a.get("artifacts") for a in attempts_log if a.get("artifacts")],
            }

        safe, safe_reason = is_case_replay_safe(case_title, case_steps)
        if not safe:
            return {
                "final_result": "blocked_non_idempotent",
                "original_result": attempts_log[0]["status"],
                "failure_category": classification["category"],
                "replay_safety_reason": safe_reason,
                "recovery_attempts": attempt,
                "attempts": attempts_log,
                "artifacts": [a.get("artifacts") for a in attempts_log if a.get("artifacts")],
            }

        if attempt >= max_recovery_attempts:
            return {
                "final_result": "error_infra",
                "original_result": attempts_log[0]["status"],
                "failure_category": CAT_RECOVERY_EXHAUSTED,
                "recovery_attempts": attempt,
                "attempts": attempts_log,
                "artifacts": [a.get("artifacts") for a in attempts_log if a.get("artifacts")],
            }

        recovered = recover_device_fn(attempt + 1)
        if not recovered:
            return {
                "final_result": "error_infra",
                "original_result": attempts_log[0]["status"],
                "failure_category": CAT_RECOVERY_EXHAUSTED,
                "recovery_attempts": attempt + 1,
                "attempts": attempts_log,
                "artifacts": [a.get("artifacts") for a in attempts_log if a.get("artifacts")],
            }
        attempt += 1
