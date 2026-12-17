"""Authoritative unified device, ADB, Appium & worker connectivity service.

Reads from protected devices.py helpers without modifying them, probes only the active platform
to avoid multi-second cross-platform timeouts (e.g. Windows probing unreachable macOS iOS host
on Android calls), parses Appium /status JSON into readable driver/version fields, and surfaces
actionable diagnostics for missing ADB, offline Appium, and unauthorized/offline USB devices.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.services.devices import (
    adb_available,
    list_android_devices,
    list_ios_devices_via_host,
    _run as _devices_run,
)
from app.services.worker_registry import list_workers


def _probe_appium_fast(
    url: str, timeout: float = 2.0, *, expected_driver: str = "UiAutomator2"
) -> dict[str, Any]:
    """Read-only GET /status probe with short timeout. Never creates an Appium session."""
    base = (url or "").rstrip("/")
    if not base:
        return {
            "url": "",
            "reachable": False,
            "detail": "Appium URL not configured",
            "version": None,
            "driver": expected_driver,
            "ready": False,
        }
    status_url = f"{base}/status"
    try:
        req = urllib.request.Request(status_url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            parsed = _parse_appium_detail(raw, resp.status == 200, expected_driver=expected_driver)
            return {
                "url": base,
                "reachable": resp.status == 200 and parsed["ready"],
                "detail": parsed["summary"],
                "readable_status": parsed["summary"],
                "version": parsed["version"],
                "driver": parsed["driver"],
                "ready": parsed["ready"],
            }
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        return {
            "url": base,
            "reachable": False,
            "detail": f"Appium unreachable at {base} ({reason}). Start Appium server on port 4723.",
            "readable_status": f"Offline ({base})",
            "version": None,
            "driver": expected_driver,
            "ready": False,
        }
    except Exception as exc:
        return {
            "url": base,
            "reachable": False,
            "detail": f"Appium probe failed for {base}: {exc}",
            "readable_status": f"Offline ({base})",
            "version": None,
            "driver": expected_driver,
            "ready": False,
        }


def _parse_appium_detail(
    raw_detail: str | None, reachable: bool, *, expected_driver: str = "UiAutomator2"
) -> dict[str, Any]:
    """Turn raw Appium /status JSON or text into clean human-readable status & driver info."""
    text = (raw_detail or "").strip()
    if not text:
        return {
            "summary": "Reachable" if reachable else "Unreachable",
            "version": None,
            "driver": expected_driver,
            "ready": reachable,
        }

    parsed: dict[str, Any] | None = None
    json_match = re.search(r"\{.*\}", text, re.DOTALL)
    if json_match:
        try:
            obj = json.loads(json_match.group(0))
            if isinstance(obj, dict):
                parsed = obj
        except json.JSONDecodeError:
            parsed = None

    if parsed:
        val = parsed.get("value") if isinstance(parsed.get("value"), dict) else parsed
        build = val.get("build") if isinstance(val.get("build"), dict) else {}
        version = build.get("version") or val.get("version")
        ready = bool(val.get("ready", reachable))
        msg = str(val.get("message") or ("Appium server ready" if ready else "Appium server not ready"))
        drivers = val.get("drivers") or {}
        driver_str = expected_driver
        if isinstance(drivers, dict) and drivers:
            names = []
            for k, info in drivers.items():
                ver = info.get("version") if isinstance(info, dict) else None
                names.append(f"{k} {ver}".strip() if ver else str(k))
            driver_str = ", ".join(names[:3])
        return {
            "summary": f"Appium {version} · Ready" if version and ready else msg,
            "version": str(version) if version else None,
            "driver": driver_str,
            "ready": ready,
        }

    clean = re.sub(r"\s+", " ", text)
    if len(clean) > 120:
        clean = clean[:117] + "..."
    return {
        "summary": clean,
        "version": None,
        "driver": expected_driver,
        "ready": reachable,
    }


def _device_action_hint(status: str | None) -> str | None:
    st = (status or "").lower()
    if st == "unauthorized":
        return "Device is unauthorized — unlock phone and accept the 'Allow USB debugging' prompt."
    if st == "offline":
        return "Device is offline — reconnect the USB cable or toggle USB debugging."
    if st not in {"connected", "host_ready"}:
        return f"Device status '{status}' is not ready for execution."
    return None


_CONN_CACHE_LOCK = threading.Lock()
_CONN_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}


def invalidate_connectivity_cache() -> None:
    with _CONN_CACHE_LOCK:
        _CONN_CACHE.clear()


def get_unified_connectivity(
    db: Session,
    *,
    platform: str = "android",
    appium_url: str | None = None,
    app_package: str | None = None,
    device_udid: str | None = None,
    bundle_id: str | None = None,
    project_id: int | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Single authoritative connectivity snapshot shared by Dashboard, Workflow, Execution & Settings.

    Probes only the requested platform so Android checks on Windows complete cleanly, serializes
    ADB calls to prevent background-poll races, and skips intrusive device dumps while an active
    Appium execution slot owns the device.
    """
    plat = (platform or "android").strip().lower()
    ios_config: dict[str, Any] = {}
    if plat == "ios":
        from app.services.remote_ios import get_ios_execution_config, resolve_ios_appium_url

        # Portal-wide Mac Appium by default; optional per-project override still resolved here.
        ios_config = get_ios_execution_config(db, project_id) or {}
        resolved_appium = resolve_ios_appium_url(
            db,
            project_id=project_id,
            explicit_url=appium_url,
        )
    else:
        resolved_appium = (appium_url or "").strip() or settings.default_appium_url
    cache_key = (
        plat,
        resolved_appium.rstrip("/"),
        (app_package or "").strip(),
        project_id,
        device_udid or "",
        bundle_id or "",
    )
    if not force_refresh:
        with _CONN_CACHE_LOCK:
            cached = _CONN_CACHE.get(cache_key)
            if cached and (time.monotonic() - cached[0]) < 1.5:
                return cached[1]

    adb_ok = adb_available() if plat == "android" else False
    from app.services.appium_session_manager import GLOBAL_SLOT_MANAGER, resolve_adb_binary
    from app.services.host_platform import ios_inventory_mode

    ios_host_kind = ios_inventory_mode(resolved_appium) if plat == "ios" else None
    adb_info = resolve_adb_binary() if plat == "android" else {"adb_path": None, "has_conflict": False}
    adb_bin = adb_info.get("adb_path")
    adb_detail = "adb not found on PATH — install Android Platform Tools and add adb to PATH."
    if plat != "android":
        adb_detail = (
            "Not applicable for iOS — XCUITest and WebDriverAgent run on this Mac host."
            if ios_host_kind == "local_mac"
            else "Not applicable for iOS — XCUITest and WebDriverAgent run on the remote Mac host."
        )
    elif adb_ok or adb_bin:
        try:
            ver = _devices_run([adb_bin or "adb", "version"])
            first_line = (ver.stdout or "").splitlines()[0].strip() if ver.stdout else ""
            adb_detail = first_line or "adb available"
            if adb_info.get("has_conflict"):
                adb_detail += f" (pinned {adb_bin}; multiple adb installs detected)"
        except Exception as exc:
            adb_detail = f"adb available (version check warning: {exc})"

    android_payload: list[dict[str, Any]] = []
    ios_payload: list[dict[str, Any]] = []
    ios_host_ready = False
    configured_udid: str | None = None
    ios_message = "Switch platform to iOS to probe macOS Appium / Xcode host."

    if plat == "android":
        from app.services.adb_transport import refresh_live_android_devices
        from app.services.appium_session_manager import probe_android_device_health

        active_udids = {str(s.get("udid") or "").strip() for s in GLOBAL_SLOT_MANAGER.list_active_slots()}
        # Fail-fast connectivity snapshot: inventory without deep package retries, and
        # single-pass health without reconnect waits. Deep recovery belongs on
        # Reconnect Device / Start Execution preflight — not the GET probe.
        # Do not hold ADB_COMMAND_LOCK across health probes (blocks concurrent polls).
        snap = refresh_live_android_devices(app_package=None)
        android_rows = snap.get("devices") or [] if (adb_ok or adb_bin) else []
        for d in android_rows:
            if d.udid in active_udids and d.status == "connected":
                health = {
                    "ok": True,
                    "state": "ready",
                    "detail": f"Device '{d.udid}' active in running session; live ADB dumps deferred.",
                    "checks": {"device_state": "device", "responsive": True, "package_installed": d.app_installed},
                }
            elif d.status == "connected":
                # No transport_retries / reconnect_wait — return honest fail-fast status.
                health = probe_android_device_health(
                    d.udid, app_package=app_package, adb_path=adb_bin
                )
            else:
                health = {"ok": False, "state": d.status, "detail": _device_action_hint(d.status), "checks": {}}
            android_payload.append(
                {
                    "udid": d.udid,
                    "name": d.name or d.udid,
                    "model": d.name or d.udid,
                    "platform": d.platform or "android",
                    "os_version": d.os_version or "Unknown",
                    "status": d.status,
                    "is_emulator": str(d.udid).startswith("emulator-"),
                    "app_installed": d.app_installed if d.app_installed is not None else (health.get("checks") or {}).get("package_installed"),
                    "execution_mode": "local_usb",
                    "action_hint": _device_action_hint(d.status) or (None if health.get("ok") else health.get("detail")),
                    "health": health,
                }
            )
        android_appium = _probe_appium_fast(resolved_appium, timeout=2.0)
        ios_appium = {
            "url": settings.ios_appium_url.rstrip("/"),
            "reachable": False,
            "detail": "Not probed while Android platform is selected",
            "readable_status": "Not probed (Android active)",
            "version": None,
            "driver": "XCUITest",
            "ready": False,
        }
        active_rows = android_payload
        active_appium = android_appium
    else:
        from app.services.remote_ios import ios_device_inventory

        preferred_udid = device_udid or ios_config.get("preferred_device_udid") or ios_config.get("device_udid")
        # Tailscale/LAN Mac hosts can be slower than local Appium; keep probe read-only.
        ios_appium = _probe_appium_fast(resolved_appium, timeout=4.0, expected_driver="XCUITest")
        ios_host_ready = bool(ios_appium.get("reachable"))
        ios_payload = ios_device_inventory(
            db,
            appium_url=resolved_appium,
            configured_udid=preferred_udid,
            bundle_id=bundle_id,
        )
        for row in ios_payload:
            row["action_hint"] = row.get("action_hint") or _device_action_hint(row.get("status"))
        android_appium = {
            "url": settings.default_appium_url.rstrip("/"),
            "reachable": False,
            "detail": "Not probed while iOS platform is selected",
            "readable_status": "Not probed (iOS active)",
            "version": None,
            "driver": "UiAutomator2",
            "ready": False,
        }
        connected_ios = [d for d in ios_payload if d.get("status") == "connected"]
        host_label = "Local Mac Appium" if ios_host_kind == "local_mac" else "Remote Mac Appium"
        if ios_host_ready and connected_ios:
            ios_message = (
                f"{len(connected_ios)} connected iPhone(s) reported from the Mac host — "
                "select any in Execution; XCUITest/WDA session verifies the device."
            )
        elif ios_host_ready and ios_payload:
            ios_message = (
                f"{host_label} is reachable; no live connected inventory yet. "
                + (
                    "Connect a trusted iPhone via USB and refresh devices."
                    if ios_host_kind == "local_mac"
                    else "Select a device when connected, or enable SSH inventory in Settings."
                )
            )
        elif ios_host_ready:
            ios_message = (
                f"{host_label} is reachable; connect a trusted iPhone "
                + (
                    "via USB then refresh devices."
                    if ios_host_kind == "local_mac"
                    else "to the Mac (or enable SSH / worker inventory) then refresh devices."
                )
            )
        else:
            ios_message = (
                f"{host_label} is unavailable. "
                + (
                    "Start Appium on this Mac (`appium --port 4723`) with XCUITest/Xcode."
                    if ios_host_kind == "local_mac"
                    else "Check the portal-wide Appium URL and Mac Appium/Xcode service."
                )
            )
        active_rows = ios_payload
        active_appium = ios_appium
        configured_udid = preferred_udid

    connected_devices = [d for d in active_rows if d["status"] == "connected"]
    unauthorized_devices = [d for d in active_rows if d["status"] == "unauthorized"]
    offline_devices = [d for d in active_rows if d["status"] == "offline"]
    physical_devices = [d for d in active_rows if not d["is_emulator"]]
    physical_connected = [d for d in physical_devices if d["status"] == "connected"]

    workers = list_workers(db)
    reservations = []
    for w in workers:
        for dev in w.get("devices") or []:
            if dev.get("reserved_holder"):
                reservations.append(
                    {
                        "udid": dev.get("udid"),
                        "worker_id": w.get("id"),
                        "holder": dev.get("reserved_holder"),
                        "status": dev.get("status"),
                    }
                )

    appium_reachable = bool(active_appium.get("reachable")) and bool(active_appium.get("ready", True))
    local_ready = (
        (adb_ok and appium_reachable and bool(connected_devices))
        if plat == "android"
        else (ios_host_ready and appium_reachable and (bool(connected_devices) or bool(configured_udid)))
    )
    workers_online = sum(1 for w in workers if w.get("status") in ("online", "busy"))

    # Actionable connectivity diagnostics
    diagnostics: list[str] = []
    if plat == "android" and not adb_ok:
        diagnostics.append("ADB executable not found on PATH. Install Android Platform Tools.")
    if plat == "ios" and not connected_devices and not (device_udid or (ios_config or {}).get("preferred_device_udid") or (ios_config or {}).get("device_udid")):
        diagnostics.append(
            "No connected iPhone in inventory. Connect a trusted iPhone to the Mac Appium host, "
            "then select it on Automation Execution (portal-wide Appium URL is set in Settings → Devices & Workers)."
        )
    if not appium_reachable:
        if plat == "ios":
            if ios_host_kind == "local_mac":
                diagnostics.append(
                    f"Local Mac Appium is not reachable at {resolved_appium}. "
                    "Start Appium on this Mac (`appium --address 127.0.0.1 --port 4723`), "
                    "install the XCUITest driver, and ensure the iPhone is trusted/connected via USB."
                )
            else:
                diagnostics.append(
                    f"Remote Mac Appium is not reachable at {resolved_appium}. "
                    "Confirm the Mac is online on Tailscale/VPN, start Appium listening on that host "
                    "(preserve any path such as /wd/hub), and ensure the iPhone is trusted/connected to the Mac."
                )
        else:
            diagnostics.append(
                f"Appium server is not reachable at {resolved_appium}. Start Appium (`appium --port 4723`)."
            )
    if unauthorized_devices:
        diagnostics.append(
            f"{len(unauthorized_devices)} device(s) unauthorized ({', '.join(d['udid'] for d in unauthorized_devices)}): accept the USB debugging prompt on the phone."
        )
    if offline_devices:
        diagnostics.append(
            f"{len(offline_devices)} device(s) offline ({', '.join(d['udid'] for d in offline_devices)}): reconnect USB cable."
        )
    if not active_rows and plat == "android" and adb_ok:
        diagnostics.append("No USB devices detected by ADB. Connect an Android device with USB debugging enabled.")

    summary_text = (
        f"Local USB execution ready ({len(physical_connected)} physical device(s) connected)"
        if plat == "android" and physical_connected and local_ready
        else (
            (
                (
                    f"Local Mac Appium reachable; {len(connected_devices)} connected iPhone(s) — select any for the run."
                    if connected_devices
                    else "Local Mac Appium reachable; connect a trusted iPhone via USB — verify XCUITest/WDA session."
                )
                if ios_host_kind == "local_mac"
                else (
                    f"Remote Mac Appium reachable; {len(connected_devices)} connected iPhone(s) — select any for the run."
                    if connected_devices
                    else "Remote Mac Appium reachable; select a connected iPhone when inventory reports one — verify XCUITest/WDA session."
                )
            )
            if plat == "ios" and local_ready
            else (
                f"Device(s) connected ({len(connected_devices)}); "
                + ("execution ready" if local_ready else "Appium/host not ready")
                if connected_devices
                else (diagnostics[0] if diagnostics else "Local execution supported — connect a device or register a remote worker")
            )
        )
    )

    # Derive canonical runtime health state (Task 11)
    active_slots = GLOBAL_SLOT_MANAGER.list_active_slots()
    primary_dev = connected_devices[0] if connected_devices else (active_rows[0] if active_rows else None)
    primary_health = (primary_dev or {}).get("health") or {}
    if plat == "android" and not (adb_ok or adb_bin):
        runtime_health_state = "ADB Unavailable"
    elif not appium_reachable:
        runtime_health_state = "Appium Unavailable"
    elif plat == "ios" and local_ready and not connected_devices:
        runtime_health_state = "Device Configured — Session Not Verified"
    elif unauthorized_devices and not connected_devices:
        runtime_health_state = "Unauthorized"
    elif not connected_devices:
        runtime_health_state = "Device Disconnected"
    elif plat == "android" and primary_health and not primary_health.get("ok"):
        st_code = str(primary_health.get("state") or "")
        runtime_health_state = {
            "screen_locked": "Screen Locked",
            "app_missing": "Application Missing",
            "unresponsive": "Device Unresponsive",
            "offline": "Device Disconnected",
            "unauthorized": "Unauthorized",
        }.get(st_code, "Session Initialization Failed")
    elif active_slots:
        runtime_health_state = "Executing"
    else:
        runtime_health_state = "Ready"

    payload_out = {
        "platform": plat,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "runtime_health_state": runtime_health_state,
        "preflight_ready": bool(local_ready and (plat != "android" or not primary_health or primary_health.get("ok", True))),
        "active_slots": active_slots,
        "adb": {
            "available": bool(adb_ok or adb_bin) if plat == "android" else False,
            "not_applicable": plat == "ios",
            "path": adb_bin,
            "has_conflict": bool(adb_info.get("has_conflict")),
            "warning": adb_info.get("warning"),
            "detail": adb_detail,
        },
        "android": {
            "connected_count": len([d for d in android_payload if d["status"] == "connected"]),
            "devices": android_payload,
            "usb_note": "After USB disconnect or reconnect, use Refresh Devices to update the ADB list.",
        },
        "ios": {
            "host_ready": ios_host_ready,
            "host_kind": ios_host_kind or "remote_mac",
            "connected_count": len([d for d in ios_payload if d["status"] == "connected"]),
            "devices": ios_payload,
            "message": ios_message,
            "configured_device_udid": (ios_config or {}).get("device_udid") if plat == "ios" else None,
            "session_verified": False,
        },
        "appium": {
            "android": android_appium,
            "ios": ios_appium,
        },
        "driver_info": {
            "summary": active_appium.get("readable_status") or active_appium.get("detail"),
            "version": active_appium.get("version"),
            "driver": active_appium.get("driver") or ("UiAutomator2" if plat == "android" else "XCUITest"),
            "ready": appium_reachable,
        },
        "appium_ready": appium_reachable,
        "devices": active_rows,
        "device_counts": {
            "total": len(active_rows),
            "connected": len(connected_devices),
            "unauthorized": len(unauthorized_devices),
            "offline": len(offline_devices),
            "physical_total": len(physical_devices),
            "physical_connected": len(physical_connected),
        },
        "diagnostics": diagnostics,
        "execution_mode": {
            "local_supported": True,
            "local_ready": local_ready,
            "remote_workers_required": False,
            "summary": summary_text,
        },
        "workers": {
            "total": len(workers),
            "online": workers_online,
            "optional": True,
            "mode_label": "Optional (local USB active)" if len(workers) == 0 else f"{workers_online}/{len(workers)} online",
            "items": [
                {
                    "id": w.get("id"),
                    "display_name": w.get("display_name"),
                    "status": w.get("status"),
                    "last_heartbeat": w.get("last_heartbeat"),
                    "device_count": len(w.get("devices") or []),
                }
                for w in workers
            ],
            "reservations": reservations,
        },
    }
    with _CONN_CACHE_LOCK:
        _CONN_CACHE[cache_key] = (time.monotonic(), payload_out)
    return payload_out
