"""ADB transport helpers — single pinned binary, serialized transport lock, bounded recovery."""
from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from app.services.appium_session_manager import (
    probe_android_device_health,
    resolve_adb_binary,
    wait_for_device_reconnect,
)

_MAX_TRANSPORT_RETRIES = 3
_RETRY_DELAY_S = 0.5
ADB_COMMAND_LOCK = threading.RLock()


def pinned_adb_path() -> str | None:
    return resolve_adb_binary().get("adb_path")


def adb_server_port() -> str | None:
    raw = (os.getenv("ANDROID_ADB_SERVER_PORT") or "").strip()
    return raw if raw.isdigit() else None


def adb_subprocess_env(adb_path: str | None = None) -> dict[str, str]:
    """Return consistent ADB subprocess environment using the single pinned executable."""
    env = os.environ.copy()
    pinned = adb_path or pinned_adb_path()
    if pinned:
        env["MAP_ADB_PATH"] = pinned
        env["ADB_PATH"] = pinned
        adb_dir = str(Path(pinned).parent)
        cur_path = env.get("PATH") or ""
        parts = cur_path.split(os.pathsep) if cur_path else []
        if adb_dir and (not parts or parts[0].lower() != adb_dir.lower()):
            env["PATH"] = adb_dir + os.pathsep + cur_path if cur_path else adb_dir
    port = adb_server_port()
    if port:
        env["ANDROID_ADB_SERVER_PORT"] = port
    return env


def classify_adb_transport_error(text: str) -> str:
    low = (text or "").lower()
    if "unauthorized" in low:
        return "unauthorized"
    if "offline" in low:
        return "offline"
    if "device not found" in low or "no devices/emulators" in low or ("device '" in low and "not found" in low):
        return "disconnected"
    if "closed" in low or "connection reset" in low or "broken pipe" in low:
        return "disconnected"
    if "error:" in low and "not found" in low:
        return "disconnected"
    return "unknown"


def run_adb(
    args: list[str],
    *,
    udid: str | None = None,
    timeout: int = 12,
    adb_path: str | None = None,
    transport_retries: int = 0,
) -> subprocess.CompletedProcess[str]:
    """Execute a serialized ADB command via the single pinned binary and consistent server config."""
    adb = adb_path or pinned_adb_path() or "adb"
    cmd = [adb]
    port = adb_server_port()
    if port and "-P" not in args:
        cmd.extend(["-P", port])
    if udid:
        cmd.extend(["-s", udid])
    cmd.extend(args)

    run_kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "check": False,
    }
    if getattr(subprocess.run, "__module__", "") == "subprocess":
        run_kwargs["env"] = adb_subprocess_env(adb)

    max_tries = max(1, int(transport_retries) + 1)
    with ADB_COMMAND_LOCK:
        last_proc: subprocess.CompletedProcess[str] | None = None
        for attempt in range(max_tries):
            try:
                proc = subprocess.run(cmd, **run_kwargs)
            except FileNotFoundError:
                return subprocess.CompletedProcess(cmd, returncode=127, stdout="", stderr=f"{adb} not found")
            except subprocess.TimeoutExpired as exc:
                proc = subprocess.CompletedProcess(cmd, returncode=124, stdout=exc.stdout or "", stderr=str(exc))
            last_proc = proc
            if proc.returncode == 0 or attempt + 1 >= max_tries:
                return proc
            err_kind = classify_adb_transport_error(f"{proc.stdout or ''}\n{proc.stderr or ''}")
            if err_kind not in {"disconnected", "offline"} and proc.returncode != 255:
                return proc
            time.sleep(0.35 * (attempt + 1))
        return last_proc  # pragma: no cover


def probe_android_device_health_with_recovery(
    udid: str,
    *,
    app_package: str | None = None,
    app_activity: str | None = None,
    adb_path: str | None = None,
    transport_retries: int = _MAX_TRANSPORT_RETRIES,
    reconnect_wait_s: float = 12.0,
) -> dict[str, Any]:
    """Deep device health with serialized access and bounded transport retries (no ``adb kill-server``)."""
    adb = adb_path or pinned_adb_path() or "adb"
    with ADB_COMMAND_LOCK:
        last = probe_android_device_health(
            udid, app_package=app_package, app_activity=app_activity, adb_path=adb
        )
        attempts = 0
        while not last.get("ok") and attempts < max(1, int(transport_retries)):
            state = str(last.get("state") or "")
            if state not in {"disconnected", "unresponsive", "offline"}:
                break
            attempts += 1
            time.sleep(_RETRY_DELAY_S * attempts)
            last = probe_android_device_health(
                udid, app_package=app_package, app_activity=app_activity, adb_path=adb
            )
            if last.get("ok"):
                last["recovered"] = True
                last["recovery_attempts"] = attempts
                return last
        if not last.get("ok") and str(last.get("state") or "") in {"disconnected", "unresponsive", "offline"}:
            reconn = wait_for_device_reconnect(
                udid,
                timeout_s=reconnect_wait_s,
                poll_s=1.0,
                app_package=app_package,
                adb_path=adb,
            )
            reconn["recovery_attempts"] = attempts + 1
            reconn["reconnect_wait_s"] = reconnect_wait_s
            if reconn.get("ok"):
                reconn["recovered"] = True
            return reconn
        last["recovery_attempts"] = attempts
        return last


def verify_android_device_transport_stable(
    udid: str,
    *,
    app_package: str | None = None,
    app_activity: str | None = None,
    adb_path: str | None = None,
    samples: int = 3,
    sample_interval_s: float = 0.25,
    reconnect_wait_s: float = 15.0,
) -> dict[str, Any]:
    """Require several consecutive ADB round trips before starting Android automation.

    A single ``adb devices`` snapshot is insufficient for USB transports that briefly
    disappear during Appium startup. This check is device-scoped, never restarts the
    shared ADB server, and waits for the same UDID before one bounded sample retry.
    """
    adb = adb_path or pinned_adb_path() or "adb"
    health = probe_android_device_health_with_recovery(
        udid,
        app_package=app_package,
        app_activity=app_activity,
        adb_path=adb,
        transport_retries=2,
        reconnect_wait_s=reconnect_wait_s,
    )
    if not health.get("ok"):
        return {
            **health,
            "checks": {**(health.get("checks") or {}), "adb_stability_samples": 0},
        }

    sample_count = max(2, min(5, int(samples)))

    def _sample_transport() -> tuple[bool, int, str]:
        completed = 0
        for index in range(sample_count):
            state = run_adb(
                ["get-state"], udid=udid, timeout=5, adb_path=adb, transport_retries=1
            )
            shell = run_adb(
                ["shell", "echo", "__map_transport_ready__"],
                udid=udid,
                timeout=5,
                adb_path=adb,
                transport_retries=1,
            )
            state_ok = state.returncode == 0 and (state.stdout or "").strip().lower() == "device"
            shell_ok = shell.returncode == 0 and "__map_transport_ready__" in (shell.stdout or "")
            if not state_ok or not shell_ok:
                detail = (state.stderr or state.stdout or shell.stderr or shell.stdout or "ADB transport probe failed").strip()
                return False, completed, detail
            completed += 1
            if index + 1 < sample_count:
                time.sleep(max(0.0, min(2.0, float(sample_interval_s))))
        return True, completed, f"{completed} consecutive ADB get-state/shell probes passed"

    stable, completed, detail = _sample_transport()
    recovered = bool(health.get("recovered"))
    if not stable:
        reconnect = wait_for_device_reconnect(
            udid,
            timeout_s=reconnect_wait_s,
            poll_s=1.0,
            app_package=app_package,
            adb_path=adb,
        )
        if not reconnect.get("ok"):
            return {
                "ok": False,
                "state": reconnect.get("state") or "disconnected",
                "detail": f"ADB transport unstable for '{udid}': {detail}; {reconnect.get('detail') or 'same device did not recover'}",
                "recovered": False,
                "recovery_attempts": int(health.get("recovery_attempts") or 0) + 1,
                "checks": {**(health.get("checks") or {}), "adb_stability_samples": completed},
            }
        stable, completed, detail = _sample_transport()
        recovered = True

    return {
        **health,
        "ok": stable,
        "state": "ready" if stable else "unresponsive",
        "detail": detail if stable else f"ADB transport remained unstable for '{udid}': {detail}",
        "recovered": recovered,
        "checks": {**(health.get("checks") or {}), "adb_stability_samples": completed},
    }


def refresh_live_android_devices(app_package: str | None = None) -> dict[str, Any]:
    """Immediate single-pass ADB device list using the same serialized pinned binary as execution."""
    from app.services.devices import list_android_devices

    with ADB_COMMAND_LOCK:
        adb_info = resolve_adb_binary()
        path = adb_info.get("adb_path")
        devices = list_android_devices(app_package=app_package) if path else []
        if path and not any(d.status == "connected" for d in devices):
            # Single bounded retry on empty/transient device scan during brief USB re-enumeration
            time.sleep(0.4)
            retry_devices = list_android_devices(app_package=app_package)
            if retry_devices:
                devices = retry_devices
        return {
            "adb_path": path,
            "adb_conflict": bool(adb_info.get("has_conflict")),
            "adb_warning": adb_info.get("warning"),
            "devices_list_rc": 0 if (devices or path) else 1,
            "devices": devices,
        }
