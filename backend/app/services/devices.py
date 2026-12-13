from __future__ import annotations

import json
import shutil
import subprocess
import time
from typing import Any

import httpx

from app.config import settings
from app.schemas import DeviceInfo, HealthCheckItem, PreflightResult


def _resolve_command(cmd: list[str]) -> list[str]:
    if not cmd:
        return cmd
    resolved = shutil.which(cmd[0])
    if not resolved:
        return cmd
    # Windows npm global shims are .cmd/.bat and require cmd.exe when shell=False.
    if resolved.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", resolved, *cmd[1:]]
    return [resolved, *cmd[1:]]


def _pinned_adb_executable() -> str:
    from app.services.appium_session_manager import resolve_adb_binary

    return resolve_adb_binary().get("adb_path") or shutil.which("adb") or "adb"


def _run(cmd: list[str], timeout: int = 20) -> subprocess.CompletedProcess[str]:
    if cmd and cmd[0] == "adb":
        cmd = [_pinned_adb_executable(), *cmd[1:]]
    resolved = _resolve_command(cmd)
    try:
        return subprocess.run(resolved, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, returncode=127, stdout="", stderr=f"{cmd[0]} not found")
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(cmd, returncode=124, stdout=exc.stdout or "", stderr=str(exc))


def adb_available() -> bool:
    from app.services.appium_session_manager import resolve_adb_binary

    if resolve_adb_binary().get("adb_path"):
        return True
    return shutil.which("adb") is not None


def _is_emulator_udid(udid: str | None) -> bool:
    return str(udid or "").startswith("emulator-")


def _package_tokens(app_package: str) -> list[str]:
    """Tokens useful for fuzzy related-package discovery."""
    parts = [p for p in app_package.lower().replace("-", ".").split(".") if p]
    interesting = [p for p in parts if p not in {"com", "org", "io", "net", "android"}]
    # Prefer distinctive tokens such as product/brand names.
    return interesting[-3:] if interesting else parts[-2:]


def probe_android_package(udid: str, app_package: str) -> dict[str, Any]:
    """Check whether ``app_package`` is installed on ``udid``.

    Uses ``pm path`` with retries, then filtered ``pm list packages <pkg>``,
    then a full package list. ADB failures return ``installed=None`` (unknown)
    instead of a false negative ``False``.
    Also reports closely related package ids (debug suffixes, brand variants).
    """
    unknown = {
        "installed": None,
        "matched_package": None,
        "apk_path": None,
        "related_packages": [],
    }
    if not udid or not app_package:
        return unknown

    apk_path: str | None = None
    path_attempts = 0
    from app.services.adb_transport import classify_adb_transport_error

    for _ in range(3):
        path_attempts += 1
        pkg = _run(["adb", "-s", udid, "shell", "pm", "path", app_package], timeout=12)
        combined = f"{pkg.stdout or ''}{pkg.stderr or ''}"
        transport_state = classify_adb_transport_error(combined)
        if transport_state in {"disconnected", "offline", "unauthorized"}:
            time.sleep(0.5 * path_attempts)
            st = _run(["adb", "-s", udid, "get-state"], timeout=5)
            if classify_adb_transport_error(f"{st.stdout}{st.stderr}") in {"disconnected", "offline"}:
                continue
        for line in combined.splitlines():
            line = line.strip()
            if line.lower().startswith("package:"):
                apk_path = line.split(":", 1)[1].strip() or None
                break
        if apk_path:
            return {
                "installed": True,
                "matched_package": app_package,
                "apk_path": apk_path,
                "related_packages": [],
            }
        # Device busy / transport glitch — retry; do not conclude "not installed" yet.
        time.sleep(0.35)

    # Fast filtered list (much cheaper than listing every package).
    filtered = _run(
        ["adb", "-s", udid, "shell", "pm", "list", "packages", app_package],
        timeout=12,
    )
    filtered_packages: list[str] = []
    for line in (filtered.stdout or "").splitlines():
        line = line.strip()
        if line.lower().startswith("package:"):
            filtered_packages.append(line.split(":", 1)[1].strip())
    exact_filtered = next((p for p in filtered_packages if p == app_package), None)
    if exact_filtered:
        return {
            "installed": True,
            "matched_package": exact_filtered,
            "apk_path": None,
            "related_packages": [],
        }
    exact_filtered_ci = next((p for p in filtered_packages if p.lower() == app_package.lower()), None)
    if exact_filtered_ci:
        return {
            "installed": True,
            "matched_package": exact_filtered_ci,
            "apk_path": None,
            "related_packages": [],
        }

    listed = _run(["adb", "-s", udid, "shell", "pm", "list", "packages"], timeout=20)
    packages: list[str] = []
    for line in (listed.stdout or "").splitlines():
        line = line.strip()
        if line.lower().startswith("package:"):
            packages.append(line.split(":", 1)[1].strip())

    # If every listing attempt failed or returned empty, treat as unknown — not "no".
    adb_unreliable = (
        (filtered.returncode not in (0,) and not filtered_packages)
        and (listed.returncode not in (0,) or not packages)
    )
    if adb_unreliable or (not packages and not filtered_packages and path_attempts >= 3):
        # Empty device is rare; empty stdout under load is common. Prefer unknown.
        if listed.returncode != 0 or filtered.returncode != 0 or not (listed.stdout or filtered.stdout):
            return unknown

    exact = next((p for p in packages if p == app_package), None)
    if exact:
        return {
            "installed": True,
            "matched_package": exact,
            "apk_path": None,
            "related_packages": [],
        }

    # Case-insensitive exact match (rare, but cheap).
    exact_ci = next((p for p in packages if p.lower() == app_package.lower()), None)
    if exact_ci:
        return {
            "installed": True,
            "matched_package": exact_ci,
            "apk_path": None,
            "related_packages": [],
        }

    tokens = _package_tokens(app_package)
    related: list[str] = []
    for name in packages:
        low = name.lower()
        if low.startswith(app_package.lower()) or app_package.lower() in low:
            related.append(name)
            continue
        if tokens and all(tok in low for tok in tokens[-2:]):
            related.append(name)
    # De-dupe while preserving order.
    seen: set[str] = set()
    related_unique = []
    for name in related:
        if name not in seen:
            seen.add(name)
            related_unique.append(name)

    return {
        "installed": False,
        "matched_package": None,
        "apk_path": None,
        "related_packages": related_unique[:12],
    }


def list_android_devices(app_package: str | None = None) -> list[DeviceInfo]:
    if not adb_available():
        return []
    result = _run(["adb", "devices", "-l"])
    devices: list[DeviceInfo] = []
    for line in result.stdout.splitlines()[1:]:
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        udid, state = parts[0], parts[1]
        props = {p.split(":")[0]: p.split(":")[1] for p in parts[2:] if ":" in p}
        name = props.get("model") or props.get("device") or udid
        os_version = None
        app_installed = None
        if state == "device":
            ver = _run(["adb", "-s", udid, "shell", "getprop", "ro.build.version.release"])
            os_version = ver.stdout.strip() or None
            if app_package:
                probe = probe_android_package(udid, app_package)
                app_installed = bool(probe.get("installed"))
                props = {
                    **props,
                    "matched_package": probe.get("matched_package"),
                    "apk_path": probe.get("apk_path"),
                    "related_packages": probe.get("related_packages") or [],
                }
        devices.append(
            DeviceInfo(
                platform="android",
                udid=udid,
                name=name,
                os_version=os_version,
                status="connected" if state == "device" else state,
                app_installed=app_installed,
                details=props,
            )
        )
    return devices


def list_ios_devices_via_host(appium_url: str | None = None, bundle_id: str | None = None) -> list[DeviceInfo]:
    """Probe configured macOS Appium host; does not invent devices."""
    url = (appium_url or settings.ios_appium_url).rstrip("/")
    devices: list[DeviceInfo] = []
    try:
        with httpx.Client(timeout=5.0) as client:
            status = client.get(f"{url}/status")
            if status.status_code != 200:
                return devices
            # Prefer Appium device list plugin / custom endpoint if present; otherwise report host ready only.
            try:
                resp = client.get(f"{url}/device-farm/devices")
                if resp.status_code == 200:
                    payload = resp.json()
                    for item in payload if isinstance(payload, list) else payload.get("devices", []):
                        devices.append(
                            DeviceInfo(
                                platform="ios",
                                udid=item.get("udid") or item.get("udidString") or "unknown",
                                name=item.get("name") or item.get("deviceName"),
                                os_version=item.get("os_version") or item.get("sdkVersion"),
                                status=item.get("status", "available"),
                                app_installed=None,
                                details=item,
                            )
                        )
            except Exception:
                pass
            if not devices:
                devices.append(
                    DeviceInfo(
                        platform="ios",
                        udid="configured-host",
                        name="iOS Appium host reachable",
                        os_version=None,
                        status="host_ready",
                        app_installed=None,
                        details={"appium_url": url, "bundle_id": bundle_id},
                    )
                )
    except Exception:
        return []
    return devices


def resolve_android_launch_activity(udid: str | None, app_package: str | None) -> str | None:
    """Resolve the real MAIN/LAUNCHER activity for an installed package via ADB."""
    if not app_package or not adb_available():
        return None
    cmd = ["adb"]
    if udid:
        cmd.extend(["-s", udid])
    cmd.extend(["shell", "cmd", "package", "resolve-activity", "--brief", app_package])
    result = _run(cmd, timeout=15)
    lines = [ln.strip() for ln in (result.stdout or "").splitlines() if ln.strip()]
    if not lines:
        return None
    # Last non-empty line is typically "package/activity".
    candidate = lines[-1]
    if "/" not in candidate:
        return None
    pkg, activity = candidate.split("/", 1)
    if pkg != app_package or not activity:
        return None
    return activity


def pick_android_device(
    devices: list[DeviceInfo],
    *,
    preferred_udid: str | None = None,
    require_app_installed: bool = False,
) -> DeviceInfo | None:
    """Prefer a physical device with the app installed over emulators.

    When no preferred UDID is given, order of preference is:
    1. physical device with app installed
    2. any device with app installed
    3. physical device (even without app)
    4. any connected device
    """
    connected = [d for d in devices if d.status == "connected"]
    if preferred_udid:
        match = next((d for d in connected if d.udid == preferred_udid), None)
        if match:
            return match
        return None

    with_app = [d for d in connected if d.app_installed]
    physical_with_app = [d for d in with_app if not _is_emulator_udid(d.udid)]
    if physical_with_app:
        return physical_with_app[0]
    if with_app:
        return with_app[0]
    if require_app_installed:
        return None

    physical = [d for d in connected if not _is_emulator_udid(d.udid)]
    pool = physical or connected
    return pool[0] if pool else None


def allocate_android_system_port(udid: str) -> int:
    # Deterministic unique port based on UDID hash within a safe range.
    base = settings.android_system_port_base
    digest = sum(ord(c) for c in udid) % 200
    return base + digest


def allocate_ios_wda_port(udid: str) -> int:
    base = settings.ios_wda_local_port_base
    digest = sum(ord(c) for c in udid) % 200
    return base + digest


def dependency_health() -> list[HealthCheckItem]:
    checks: list[HealthCheckItem] = []

    py = _run(["python", "--version"])
    checks.append(
        HealthCheckItem(
            name="Python",
            ok=py.returncode == 0,
            detail=(py.stdout or py.stderr).strip() or "python not found",
            remediation="Install Python 3.11+ and ensure it is on PATH.",
        )
    )

    node = _run(["node", "--version"])
    checks.append(
        HealthCheckItem(
            name="Node.js",
            ok=node.returncode == 0,
            detail=(node.stdout or node.stderr).strip() or "node not found",
            remediation="Install Node.js 20 LTS or newer.",
        )
    )

    java = _run(["java", "-version"])
    java_out = (java.stderr or java.stdout).splitlines()
    checks.append(
        HealthCheckItem(
            name="JDK",
            ok=java.returncode == 0,
            detail=java_out[0] if java_out else "java not found",
            remediation="Install a JDK (Temurin 17+ recommended) and ensure java is on PATH.",
        )
    )

    adb_ok = adb_available()
    adb_detail = "adb found" if adb_ok else "adb not found"
    if adb_ok:
        ver = _run(["adb", "version"])
        adb_detail = ver.stdout.splitlines()[0] if ver.stdout else adb_detail
    checks.append(
        HealthCheckItem(
            name="ADB",
            ok=adb_ok,
            detail=adb_detail,
            remediation="Install Android platform-tools and add to PATH.",
        )
    )

    appium = _run(["appium", "--version"])
    checks.append(
        HealthCheckItem(
            name="Appium",
            ok=appium.returncode == 0,
            detail=(appium.stdout or appium.stderr).strip() or "appium not found",
            remediation="npm install -g appium@2.11.5 && appium driver install uiautomator2",
        )
    )

    if appium.returncode == 0:
        drivers = _run(["appium", "driver", "list", "--installed", "--json"])
        detail = drivers.stdout.strip() or drivers.stderr.strip()
        ok = "uiautomator2" in detail.lower()
        checks.append(
            HealthCheckItem(
                name="UiAutomator2 driver",
                ok=ok,
                detail=detail[:500] if detail else "unable to list drivers",
                remediation="appium driver install uiautomator2",
            )
        )

    return checks


def preflight(
    *,
    platform: str,
    device_udid: str | None = None,
    appium_url: str | None = None,
    app_package: str | None = None,
    bundle_id: str | None = None,
    case_ids: list[str] | None = None,
    locator_ready: bool | None = None,
) -> PreflightResult:
    checks = dependency_health()
    devices: list[DeviceInfo] = []
    if platform == "android":
        devices = list_android_devices(app_package=app_package)
        connected = [d for d in devices if d.status == "connected"]
        physical_connected = [d for d in connected if not _is_emulator_udid(d.udid)]
        checks.append(
            HealthCheckItem(
                name="Android device",
                ok=bool(connected),
                detail=(
                    f"{len(connected)} connected ({len(physical_connected)} physical, "
                    f"{len(connected) - len(physical_connected)} emulator)"
                    if connected
                    else "No Android device detected via ADB"
                ),
                remediation="Connect a USB-debugging-enabled Android device and accept the RSA prompt.",
            )
        )
        # Resolve the same target the executor would use: explicit UDID, else prefer
        # physical device that already has the app (never silently pick an empty emulator
        # when a physical device with the package is also attached).
        target = pick_android_device(
            devices,
            preferred_udid=device_udid or None,
            require_app_installed=False,
        )
        if device_udid:
            checks.append(
                HealthCheckItem(
                    name="Selected Android UDID",
                    ok=target is not None,
                    detail=device_udid if target else f"{device_udid} not connected",
                    remediation="Re-plug the device or choose a connected UDID from the Devices list.",
                )
            )
        elif target:
            checks.append(
                HealthCheckItem(
                    name="Selected Android UDID",
                    ok=True,
                    detail=f"Auto-selected {target.udid} ({target.name or 'device'})",
                    remediation=None,
                )
            )
        if app_package and connected:
            # Re-pick with require_app when auto-detecting so a bare emulator without the
            # APK does not fail preflight while the physical phone has it installed.
            if not device_udid:
                better = pick_android_device(
                    devices,
                    require_app_installed=True,
                )
                if better:
                    target = better
            installed = bool(target and target.app_installed)
            related = []
            if target and isinstance(target.details, dict):
                related = list(target.details.get("related_packages") or [])
            matched = None
            if target and isinstance(target.details, dict):
                matched = target.details.get("matched_package")
            udid_label = target.udid if target else (device_udid or "no device")
            if installed:
                shown = matched or app_package
                detail = f"{shown} installed on {udid_label}"
                remediation = None
            else:
                detail = f"{app_package} missing on {udid_label}"
                if related:
                    detail += f"; related packages found: {', '.join(related[:5])}"
                others_with_app = [
                    d.udid
                    for d in connected
                    if d.app_installed and (not target or d.udid != target.udid)
                ]
                if others_with_app:
                    detail += f"; available with app: {', '.join(others_with_app)}"
                    remediation = (
                        f"Switch Device UDID to {others_with_app[0]} (has {app_package}) "
                        "instead of the currently selected device."
                    )
                elif related:
                    remediation = (
                        f"Update App package to the installed id (e.g. {related[0]}) "
                        "or install the expected APK via adb / portal."
                    )
                else:
                    remediation = (
                        "Install the APK via adb install, select an APK in the portal, "
                        "or choose the physical device UDID that already has the app."
                    )
            checks.append(
                HealthCheckItem(
                    name="Application installed",
                    ok=installed,
                    detail=detail,
                    remediation=remediation,
                )
            )
    else:
        devices = list_ios_devices_via_host(appium_url=appium_url, bundle_id=bundle_id)
        checks.append(
            HealthCheckItem(
                name="iOS Appium host",
                ok=bool(devices),
                detail="Host reachable" if devices else f"Cannot reach {appium_url or settings.ios_appium_url}",
                remediation="Configure a macOS host with Xcode, signed WDA, and Appium XCUITest.",
            )
        )

    url = appium_url or (settings.default_appium_url if platform == "android" else settings.ios_appium_url)
    try:
        with httpx.Client(timeout=3.0) as client:
            resp = client.get(f"{url.rstrip('/')}/status")
            ok = resp.status_code == 200
            detail = "Appium status OK" if ok else f"HTTP {resp.status_code}"
    except Exception as exc:  # noqa: BLE001
        ok = False
        detail = str(exc)
    checks.append(
        HealthCheckItem(
            name="Appium server",
            ok=ok,
            detail=f"{url} → {detail}",
            remediation="Start Appium on the configured URL (portal Start_Portal can launch local Appium).",
        )
    )

    if locator_ready is not None:
        checks.append(
            HealthCheckItem(
                name="Locator readiness",
                ok=locator_ready,
                detail="Required locators present" if locator_ready else "One or more selected cases lack verified/imported locators",
                remediation="Map locators in Locator Repository before claiming automation coverage.",
            )
        )

    if case_ids is not None:
        checks.append(
            HealthCheckItem(
                name="Selected tests",
                ok=len(case_ids) > 0,
                detail=f"{len(case_ids)} case(s) selected",
                remediation="Select at least one test case, module, or suite.",
            )
        )

    # Critical gates for execution; CLI-only warnings should not block a healthy Appium server.
    critical = {
        "Android device",
        "Selected Android UDID",
        "Application installed",
        "Appium server",
        "iOS Appium host",
        "Locator readiness",
        "Selected tests",
    }
    ok = all(c.ok for c in checks if c.name in critical)
    return PreflightResult(ok=ok, checks=checks, devices=devices)


def parse_installed_packages(udid: str) -> list[str]:
    if not adb_available():
        return []
    result = _run(["adb", "-s", udid, "shell", "pm", "list", "packages", "-3"])
    packages = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith("package:"):
            packages.append(line.split("package:", 1)[1])
    return packages


def _appium_status_probe(url: str) -> dict[str, Any]:
    target = url.rstrip("/")
    try:
        with httpx.Client(timeout=3.0) as client:
            resp = client.get(f"{target}/status")
            ok = resp.status_code == 200
            detail = "Appium status OK" if ok else f"HTTP {resp.status_code}"
            return {"url": target, "reachable": ok, "detail": detail}
    except Exception as exc:  # noqa: BLE001
        return {"url": target, "reachable": False, "detail": str(exc)}


def device_connectivity_summary(
    *,
    appium_url: str | None = None,
    android_app_package: str | None = None,
) -> dict[str, Any]:
    """Non-invasive connectivity snapshot (no Appium driver sessions)."""
    adb_ok = adb_available()
    adb_detail = "adb not on PATH"
    if adb_ok:
        ver = _run(["adb", "version"])
        adb_detail = ver.stdout.splitlines()[0] if ver.stdout else "adb available"

    android_rows = list_android_devices(app_package=android_app_package) if adb_ok else []
    connected_android = [d for d in android_rows if d.status == "connected"]
    android_payload = [
        {
            "udid": d.udid,
            "name": d.name,
            "platform": d.platform,
            "os_version": d.os_version,
            "status": d.status,
            "app_installed": d.app_installed,
        }
        for d in android_rows
    ]

    android_appium_url = appium_url or settings.default_appium_url
    android_appium = _appium_status_probe(android_appium_url)

    ios_url = settings.ios_appium_url.rstrip("/")
    ios_rows = list_ios_devices_via_host(appium_url=ios_url)
    ios_host_ready = bool(ios_rows)
    ios_physical = [d for d in ios_rows if d.status != "host_ready"]
    if ios_host_ready and not ios_physical:
        ios_message = "Appium host reachable; enumerate devices on macOS/Xcode host when configured."
    elif ios_host_ready:
        ios_message = f"{len(ios_physical)} iOS device(s) reported from host."
    else:
        ios_message = "iOS host not available from this portal machine (requires macOS Appium + Xcode)."

    ios_payload = [
        {
            "udid": d.udid,
            "name": d.name,
            "platform": d.platform,
            "os_version": d.os_version,
            "status": d.status,
        }
        for d in ios_rows
    ]

    return {
        "adb": {"available": adb_ok, "detail": adb_detail},
        "android": {
            "connected_count": len(connected_android),
            "devices": android_payload,
            "usb_note": "After USB disconnect/reconnect, click Refresh Devices (ADB list only — no session).",
        },
        "appium": {
            "android": android_appium,
        },
        "ios": {
            "host_ready": ios_host_ready,
            "message": ios_message,
            "appium_url": ios_url,
            "devices": ios_payload,
        },
    }
