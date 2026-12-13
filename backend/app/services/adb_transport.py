"""ADB transport helpers — single pinned binary, bounded recovery, state classification."""
from __future__ import annotations

import subprocess
import time
from typing import Any

from app.services.appium_session_manager import (
    probe_android_device_health,
    resolve_adb_binary,
    wait_for_device_reconnect,
)

_MAX_TRANSPORT_RETRIES = 3
_RETRY_DELAY_S = 0.5


def pinned_adb_path() -> str | None:
    return resolve_adb_binary().get("adb_path")


def classify_adb_transport_error(text: str) -> str:
    low = (text or "").lower()
    if "unauthorized" in low:
        return "unauthorized"
    if "offline" in low:
        return "offline"
    if "device not found" in low or "no devices/emulators" in low or "device '" in low and "not found" in low:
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
) -> subprocess.CompletedProcess[str]:
    adb = adb_path or pinned_adb_path() or "adb"
    cmd = [adb]
    if udid:
        cmd.extend(["-s", udid])
    cmd.extend(args)
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, returncode=127, stdout="", stderr=f"{adb} not found")
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(cmd, returncode=124, stdout=exc.stdout or "", stderr=str(exc))


def probe_android_device_health_with_recovery(
    udid: str,
    *,
    app_package: str | None = None,
    app_activity: str | None = None,
    adb_path: str | None = None,
    transport_retries: int = _MAX_TRANSPORT_RETRIES,
    reconnect_wait_s: float = 12.0,
) -> dict[str, Any]:
    """Deep device health with bounded transport retries (no global ``adb kill-server``)."""
    adb = adb_path or pinned_adb_path() or "adb"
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
    if not last.get("ok") and str(last.get("state")) == "disconnected":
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


def refresh_live_android_devices(app_package: str | None = None) -> dict[str, Any]:
    """Immediate ADB device list using the same pinned binary as execution."""
    from app.services.devices import list_android_devices

    adb_info = resolve_adb_binary()
    path = adb_info.get("adb_path")
    list_proc = run_adb(["devices", "-l"], timeout=8, adb_path=path)
    devices = list_android_devices(app_package=app_package) if list_proc.returncode == 0 else []
    return {
        "adb_path": path,
        "adb_conflict": bool(adb_info.get("has_conflict")),
        "adb_warning": adb_info.get("warning"),
        "devices_list_rc": list_proc.returncode,
        "devices": devices,
    }