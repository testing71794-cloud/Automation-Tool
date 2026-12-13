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


def _probe_appium_fast(url: str, timeout: float = 2.0) -> dict[str, Any]:
    """Read-only GET /status probe with short timeout. Never creates an Appium session."""
    base = (url or "").rstrip("/")
    if not base:
        return {
            "url": "",
            "reachable": False,
            "detail": "Appium URL not configured",
            "version": None,
            "driver": "UiAutomator2",
            "ready": False,
        }
    status_url = f"{base}/status"
    try:
        req = urllib.request.Request(status_url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            parsed = _parse_appium_detail(raw, resp.status == 200)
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
            "driver": "UiAutomator2",
            "ready": False,
        }
    except Exception as exc:
        return {
            "url": base,
            "reachable": False,
            "detail": f"Appium probe failed for {base}: {exc}",
            "readable_status": f"Offline ({base})",
            "version": None,
            "driver": "UiAutomator2",
            "ready": False,
        }


def _parse_appium_detail(raw_detail: str | None, reachable: bool) -> dict[str, Any]:
    """Turn raw Appium /status JSON or text into clean human-readable status & driver info."""
    text = (raw_detail or "").strip()
    if not text:
        return {
            "summary": "Reachable" if reachable else "Unreachable",
            "version": None,
            "driver": "UiAutomator2",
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
        driver_str = "UiAutomator2"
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
        "driver": "UiAutomator2",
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
_CONN_CACHE: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}


def invalidate_connectivity_cache() -> None:
    with _CONN_CACHE_LOCK:
        _CONN_CACHE.clear()


def get_unified_connectivity(
    db: Session,
    *,
    platform: str = "android",
    appium_url: str | None = None,
    app_package: str | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Single authoritative connectivity snapshot shared by Dashboard, Workflow, Execution & Settings.

    Probes only the requested platform so Android checks on Windows complete cleanly, serializes
    ADB calls to prevent background-poll races, and skips intrusive device dumps while an active
    Appium execution slot owns the device.
    """
    plat = (platform or "android").strip().lower()
    resolved_appium = appium_url or (
        settings.default_appium_url if plat == "android" else settings.ios_appium_url
    )
    cache_key = (plat, resolved_appium.rstrip("/"), (app_package or "").strip())
    if not force_refresh:
        with _CONN_CACHE_LOCK:
            cached = _CONN_CACHE.get(cache_key)
            if cached and (time.monotonic() - cached[0]) < 1.5:
                return cached[1]

    adb_ok = adb_available()
    from app.services.adb_transport import probe_android_device_health_with_recovery
    from app.services.appium_session_manager import GLOBAL_SLOT_MANAGER, resolve_adb_binary

    adb_info = resolve_adb_binary()
    adb_bin = adb_info.get("adb_path")
    adb_detail = "adb not found on PATH — install Android Platform Tools and add adb to PATH."
    if adb_ok or adb_bin:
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
    ios_message = "Switch platform to iOS to probe macOS Appium / Xcode host."

    if plat == "android":
        from app.services.adb_transport import ADB_COMMAND_LOCK, refresh_live_android_devices

        active_udids = {str(s.get("udid") or "").strip() for s in GLOBAL_SLOT_MANAGER.list_active_slots()}
        with ADB_COMMAND_LOCK:
            snap = refresh_live_android_devices(app_package=app_package)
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
                    health = probe_android_device_health_with_recovery(
                        d.udid, app_package=app_package, adb_path=adb_bin, transport_retries=2, reconnect_wait_s=8.0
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
        ios_rows = list_ios_devices_via_host(appium_url=resolved_appium)
        ios_host_ready = bool(ios_rows)
        ios_payload = [
            {
                "udid": d.udid,
                "name": d.name or d.udid,
                "model": d.name or d.udid,
                "platform": d.platform or "ios",
                "os_version": d.os_version or "Unknown",
                "status": d.status,
                "is_emulator": False,
                "app_installed": d.app_installed,
                "execution_mode": "ios_host",
                "action_hint": _device_action_hint(d.status),
            }
            for d in ios_rows
            if d.status != "host_ready"
        ]
        ios_appium = _probe_appium_fast(resolved_appium, timeout=2.0)
        android_appium = _probe_appium_fast(settings.default_appium_url, timeout=1.5)
        if ios_host_ready and not ios_payload:
            ios_message = "iOS Appium host reachable; connect an iOS device or simulator on macOS host."
        elif ios_payload:
            ios_message = f"{len(ios_payload)} iOS device(s) reported from host."
        else:
            ios_message = "iOS host unavailable from this portal machine (requires macOS Appium + Xcode)."
        active_rows = ios_payload
        active_appium = ios_appium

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
        else (ios_host_ready and appium_reachable and bool(connected_devices))
    )
    workers_online = sum(1 for w in workers if w.get("status") in ("online", "busy"))

    # Actionable connectivity diagnostics
    diagnostics: list[str] = []
    if plat == "android" and not adb_ok:
        diagnostics.append("ADB executable not found on PATH. Install Android Platform Tools.")
    if not appium_reachable:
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
        if physical_connected and local_ready
        else (
            f"Device(s) connected ({len(connected_devices)}); "
            + ("execution ready" if local_ready else "Appium/host not ready")
            if connected_devices
            else (
                diagnostics[0]
                if diagnostics
                else "Local execution supported — connect a USB device or register a remote worker"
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
            "available": bool(adb_ok or adb_bin),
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
            "connected_count": len([d for d in ios_payload if d["status"] == "connected"]),
            "devices": ios_payload,
            "message": ios_message,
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
