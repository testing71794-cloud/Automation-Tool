"""Additive preflight reconciliation helper — keeps protected devices.py untouched.

Ensures:
1. Appium version detection reconciles against a healthy running Appium server (/status)
   and local binary/filesystem discovery instead of falsely failing when `appium --version`
   exits non-zero or times out while printing a valid version (e.g. `2.11.5`).
2. Never recommends reinstalling Appium when a compatible version is already detected.
3. Missing UiAutomator2 driver check (skipped by devices.py when CLI returned non-zero) is
   discovered from APPIUM_HOME / ~/.appium or running server metadata without slow CLI spam.
4. Overall PreflightResult.ok is ALWAYS consistent with every mandatory check.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

import httpx

from app.config import settings
from app.schemas import DeviceInfo, HealthCheckItem, PreflightResult

_SEMVER_RE = re.compile(r"\b(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)\b")

_MANDATORY_CHECKS = {
    "ADB bridge",
    "Android device",
    "Selected Android UDID",
    "Device health & lockscreen",
    "Application installed",
    "Appium server",
    "Appium",
    "UiAutomator2 driver",
    "Appium session slot",
    "iOS Appium host",
    "iOS configured device",
    "iOS selected device",
    "Locator readiness",
    "Selected tests",
}


def _probe_appium_status(url: str) -> tuple[bool, str | None, dict[str, Any]]:
    """Query {url}/status and return (reachable, version, raw_value)."""
    target = url.rstrip("/")
    try:
        with httpx.Client(timeout=3.0) as client:
            resp = client.get(f"{target}/status")
            if resp.status_code != 200:
                return False, None, {}
            data = resp.json() if resp.headers.get("content-type", "").lower().startswith("application/json") else {}
            value = data.get("value") if isinstance(data, dict) else {}
            if not isinstance(value, dict):
                value = {}
            build = value.get("build") if isinstance(value.get("build"), dict) else {}
            ver = str(build.get("version") or "").strip() or None
            return True, ver, value
    except Exception:  # noqa: BLE001
        return False, None, {}


def _discover_installed_uiautomator2() -> tuple[bool, str]:
    """Fast filesystem check for installed UiAutomator2 driver respecting APPIUM_HOME."""
    candidates: list[Path] = []
    appium_home = os.environ.get("APPIUM_HOME")
    if appium_home:
        candidates.append(Path(appium_home))
    candidates.append(Path.home() / ".appium")
    for root in candidates:
        pkg_json = root / "node_modules" / "appium-uiautomator2-driver" / "package.json"
        if pkg_json.is_file():
            try:
                meta = json.loads(pkg_json.read_text(encoding="utf-8"))
                ver = meta.get("version") or "installed"
                return True, f"uiautomator2@{ver} (detected in {root})"
            except Exception:  # noqa: BLE001
                return True, f"uiautomator2 installed (detected in {root})"
        ext_yaml = root / "node_modules" / ".cache" / "appium" / "extensions.yaml"
        if ext_yaml.is_file():
            try:
                text = ext_yaml.read_text(encoding="utf-8")
                if "uiautomator2" in text.lower():
                    return True, f"uiautomator2 listed in {ext_yaml}"
            except Exception:  # noqa: BLE001
                pass
    return False, "UiAutomator2 driver not detected in APPIUM_HOME or ~/.appium"


def _probe_appium_sessions(url: str) -> tuple[bool, list[dict[str, Any]]]:
    """Query {url}/sessions safely without mutating state."""
    target = url.rstrip("/")
    try:
        with httpx.Client(timeout=2.5) as client:
            resp = client.get(f"{target}/sessions")
            if resp.status_code != 200:
                return False, []
            data = resp.json() if resp.headers.get("content-type", "").lower().startswith("application/json") else {}
            val = data.get("value") if isinstance(data, dict) else []
            return True, (val if isinstance(val, list) else [])
    except Exception:  # noqa: BLE001
        return False, []


def reconcile_preflight_result(
    pf: PreflightResult,
    *,
    platform: str,
    appium_url: str | None = None,
    device_udid: str | None = None,
    app_package: str | None = None,
    app_activity: str | None = None,
    configured_device_udid: str | None = None,
) -> PreflightResult:
    """Reconcile Appium/driver checks, ADB binary pinning, and deep device health without modifying devices.py."""
    from app.services.appium_session_manager import (
        GLOBAL_SLOT_MANAGER,
        probe_android_device_health,
        resolve_adb_binary,
    )

    url = (
        appium_url
        or (settings.default_appium_url if platform == "android" else settings.ios_appium_url)
    ).rstrip("/")

    server_check = next((c for c in pf.checks if c.name == "Appium server"), None)
    server_ok = bool(server_check and server_check.ok)
    server_version: str | None = None
    if server_ok:
        _ok, server_version, _raw = _probe_appium_status(url)

    appium_bin = shutil.which("appium")
    has_uia2_check = any(c.name == "UiAutomator2 driver" for c in pf.checks)
    updated_checks: list[HealthCheckItem] = []
    appium_reconciled_ok = False

    for chk in pf.checks:
        if platform == "ios" and chk.name in {
            "ADB",
            "ADB bridge",
            "Android device",
            "Selected Android UDID",
            "Device health & lockscreen",
            "Application installed",
            "UiAutomator2 driver",
        }:
            continue
        if platform == "ios" and chk.name == "Appium":
            updated_checks.append(
                HealthCheckItem(
                    name="Appium",
                    ok=server_ok,
                    detail=(
                        f"Remote Appium {server_version} reachable at {url}"
                        if server_ok and server_version
                        else (f"Remote Appium reachable at {url}" if server_ok else f"Remote Appium unavailable at {url}")
                    ),
                    remediation=None if server_ok else "Check the configured remote Mac Appium URL and server status.",
                )
            )
            appium_reconciled_ok = server_ok
            continue
        if chk.name == "Appium" and not chk.ok:
            m = _SEMVER_RE.search(chk.detail or "")
            cli_ver = m.group(1) if m else None
            detected_ver = server_version or cli_ver
            if server_ok and detected_ver:
                updated_checks.append(
                    HealthCheckItem(
                        name="Appium",
                        ok=True,
                        detail=f"{detected_ver} (verified via running Appium server at {url})",
                        remediation=None,
                    )
                )
                appium_reconciled_ok = True
                continue
            if server_ok:
                updated_checks.append(
                    HealthCheckItem(
                        name="Appium",
                        ok=True,
                        detail=f"Running at {url} (CLI check exited non-zero; binary={'found' if appium_bin else 'not on PATH'})",
                        remediation=None,
                    )
                )
                appium_reconciled_ok = True
                continue
            if detected_ver and appium_bin:
                updated_checks.append(
                    HealthCheckItem(
                        name="Appium",
                        ok=False,
                        detail=f"{detected_ver} detected at {appium_bin}, but CLI exited non-zero and server {url} is unreachable",
                        remediation=(
                            f"Verify APPIUM_HOME/PATH and start the existing Appium {detected_ver} server "
                            f"at {url} (reinstallation is not required)."
                        ),
                    )
                )
                continue
        updated_checks.append(chk)

    # If devices.py skipped UiAutomator2 check because CLI exited non-zero, check filesystem directly.
    if platform == "android" and not has_uia2_check and (appium_reconciled_ok or server_ok):
        u_ok, u_detail = _discover_installed_uiautomator2()
        updated_checks.append(
            HealthCheckItem(
                name="UiAutomator2 driver",
                ok=u_ok,
                detail=u_detail,
                remediation=None if u_ok else "Install UiAutomator2 driver: appium driver install uiautomator2",
            )
        )

    # Android deep runtime health: ADB resolution, device responsiveness/lockscreen, and slot ownership
    reconciled_devices = list(pf.devices)
    if platform == "ios":
        reconciled_devices = [d for d in reconciled_devices if d.udid != "configured-host"]
    if platform == "android":
        from app.services.adb_transport import (
            ADB_COMMAND_LOCK,
            probe_android_device_health_with_recovery,
            refresh_live_android_devices,
        )

        adb_info = resolve_adb_binary()
        adb_path = adb_info.get("adb_path")
        updated_checks.append(
            HealthCheckItem(
                name="ADB bridge",
                ok=bool(adb_path),
                detail=(
                    f"Pinned ADB: {adb_path}" + (" (conflict warning: multiple adb binaries detected)" if adb_info.get("has_conflict") else "")
                    if adb_path
                    else "ADB executable not found on PATH or standard SDK directories"
                ),
                remediation=adb_info.get("warning") or (None if adb_path else "Install Android SDK Platform Tools and set ANDROID_HOME/MAP_ADB_PATH."),
            )
        )
        eff_udid = device_udid or next((d.udid for d in reconciled_devices if d.status == "connected"), None)
        if eff_udid and adb_path:
            with ADB_COMMAND_LOCK:
                already_listed = any(d.udid == eff_udid and d.status == "connected" for d in reconciled_devices)
                if not already_listed:
                    snap = refresh_live_android_devices(app_package=app_package)
                    if snap.get("devices"):
                        reconciled_devices = list(snap["devices"])
                dev_health = probe_android_device_health_with_recovery(
                    eff_udid,
                    app_package=app_package,
                    app_activity=app_activity,
                    adb_path=adb_path,
                )
            hc = dev_health.get("checks") or {}
            if dev_health.get("ok"):
                # Reconcile stale transient check failures ONLY when verified fresh health checks passed
                reconciled_list: list[HealthCheckItem] = []
                for c in updated_checks:
                    if c.name == "Android device" and not c.ok:
                        reconciled_list.append(
                            HealthCheckItem(
                                name="Android device",
                                ok=True,
                                detail=f"1 connected ({eff_udid} verified via bounded ADB recovery)",
                                remediation=None,
                            )
                        )
                    elif c.name == "Selected Android UDID" and not c.ok and str(device_udid or "") == eff_udid:
                        reconciled_list.append(
                            HealthCheckItem(
                                name="Selected Android UDID",
                                ok=True,
                                detail=eff_udid,
                                remediation=None,
                            )
                        )
                    elif c.name == "Application installed" and not c.ok and hc.get("package_installed") is True:
                        reconciled_list.append(
                            HealthCheckItem(
                                name="Application installed",
                                ok=True,
                                detail=f"{app_package} installed on {eff_udid}",
                                remediation=None,
                            )
                        )
                    else:
                        reconciled_list.append(c)
                updated_checks = reconciled_list
            elif dev_health.get("state") in {"disconnected", "offline", "unauthorized"}:
                # Never leave stale 'green' Application/Device checks contradicting a hard transport loss
                updated_checks = [
                    HealthCheckItem(
                        name=c.name,
                        ok=False,
                        detail=str(dev_health.get("detail") or c.detail),
                        remediation=c.remediation or "Reconnect USB cable or run Retry Device Check.",
                    )
                    if c.name == "Selected Android UDID" and str(device_udid or "") == eff_udid
                    else c
                    for c in updated_checks
                ]

            act_info = f" · launch={hc['resolved_activity']}" if hc.get("resolved_activity") else ""
            updated_checks.append(
                HealthCheckItem(
                    name="Device health & lockscreen",
                    ok=bool(dev_health.get("ok")),
                    detail=f"{dev_health.get('detail')}{act_info}",
                    remediation=(
                        None
                        if dev_health.get("ok")
                        else (
                            "Unlock the device screen, confirm USB debugging authorization, or click Retry Device Check / Reconnect Device."
                            if dev_health.get("state") in {"screen_locked", "disconnected", "offline", "unauthorized", "unresponsive"}
                            else f"Install package '{app_package}' on {eff_udid} before running."
                        )
                    ),
                )
            )
            active_slots = {s["udid"]: s for s in GLOBAL_SLOT_MANAGER.list_active_slots()}
            slot_owner = active_slots.get(eff_udid)
            _sess_ok, active_sessions = _probe_appium_sessions(url) if server_ok else (False, [])
            conflicting_sessions = [
                s for s in active_sessions
                if isinstance(s, dict) and str(((s.get("capabilities") or {}).get("udid") or "")).strip() == eff_udid
            ]
            slot_ok = (slot_owner is None) and (len(conflicting_sessions) == 0)
            slot_detail = (
                f"No conflicting automation session owns '{eff_udid}' ({len(active_sessions)} active Appium session(s))"
                if slot_ok
                else (
                    f"Device '{eff_udid}' is currently reserved by run '{slot_owner['run_id']}'"
                    if slot_owner
                    else f"Conflicting active Appium session detected for '{eff_udid}' on {url}"
                )
            )
            updated_checks.append(
                HealthCheckItem(
                    name="Appium session slot",
                    ok=slot_ok,
                    detail=slot_detail,
                    remediation=None if slot_ok else "Wait for the active run to finish or stop/clean the conflicting session first.",
                )
            )

    if platform == "ios":
        # Drop legacy "must match configured project UDID" check if present.
        updated_checks = [c for c in updated_checks if c.name != "iOS configured device"]
        target = (device_udid or "").strip()
        preferred = (configured_device_udid or "").strip()
        target_ok = bool(target)
        hint = f" (preferred was {preferred})" if preferred and preferred != target else ""
        updated_checks.append(
            HealthCheckItem(
                name="iOS selected device",
                ok=target_ok,
                detail=(
                    f"Selected iPhone UDID: {target}{hint} (session verification still required)"
                    if target_ok
                    else "No iPhone selected — choose a connected device in Automation Execution"
                ),
                remediation=None if target_ok else "Select any connected iPhone from the Execution device list.",
            )
        )
        if target_ok and not any(d.udid == target for d in reconciled_devices):
            reconciled_devices.append(
                DeviceInfo(
                    platform="ios",
                    udid=target,
                    name="Selected iPhone (session verification pending)",
                    status="selected",
                    details={
                        "device_state": "selected_not_verified",
                        "session_verified": False,
                        "preferred_udid": preferred or None,
                    },
                )
            )

    # Honest overall readiness: NEVER report ok=True when any mandatory check failed.
    overall_ok = all(c.ok for c in updated_checks if c.name in _MANDATORY_CHECKS)
    return PreflightResult(ok=overall_ok, checks=updated_checks, devices=reconciled_devices)
