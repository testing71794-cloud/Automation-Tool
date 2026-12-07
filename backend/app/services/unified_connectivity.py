"""Authoritative unified device, ADB, Appium & worker connectivity service.

Reads from protected devices.py helpers without modifying them, parses raw Appium /status JSON
into readable driver/version fields, and clearly separates local USB execution from optional
remote workers so Dashboard, Workflow, Execution, and Settings never show contradictory counts.
"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.services.devices import (
    device_connectivity_summary,
    list_android_devices,
    list_ios_devices_via_host,
)
from app.services.worker_registry import list_workers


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

    # Attempt to extract embedded JSON payload if raw /status JSON was included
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

    # Plain-text response (e.g. "HTTP 200 (ready=true)" or connection error)
    clean = re.sub(r"\s+", " ", text)
    if len(clean) > 120:
        clean = clean[:117] + "..."
    return {
        "summary": clean,
        "version": None,
        "driver": "UiAutomator2",
        "ready": reachable,
    }


def get_unified_connectivity(
    db: Session,
    *,
    platform: str = "android",
    appium_url: str | None = None,
    app_package: str | None = None,
) -> dict[str, Any]:
    """Single authoritative connectivity snapshot shared by Dashboard, Workflow, Execution & Settings."""
    resolved_appium = appium_url or (
        settings.default_appium_url if platform == "android" else settings.ios_appium_url
    )
    snapshot = device_connectivity_summary(
        appium_url=resolved_appium,
        android_app_package=app_package,
    )

    android_devices = list_android_devices(app_package=app_package)
    ios_devices = list_ios_devices_via_host(appium_url=settings.ios_appium_url) if platform == "ios" else []
    active_devices = android_devices if platform == "android" else ios_devices

    device_rows = [
        {
            "udid": d.udid,
            "name": d.name or d.udid,
            "model": d.name or d.udid,
            "platform": d.platform,
            "os_version": d.os_version or "Unknown",
            "status": d.status,
            "is_emulator": str(d.udid).startswith("emulator-"),
            "app_installed": d.app_installed,
            "execution_mode": "local_usb",
        }
        for d in active_devices
    ]
    connected_devices = [d for d in device_rows if d["status"] == "connected"]
    physical_devices = [d for d in device_rows if not d["is_emulator"]]
    physical_connected = [d for d in physical_devices if d["status"] == "connected"]

    # Readable Appium info (never dump raw UiAutomator2 JSON to UI)
    appium_raw = snapshot.get("appium") if isinstance(snapshot.get("appium"), dict) else {}
    android_appium = appium_raw.get("android") if isinstance(appium_raw.get("android"), dict) else {}
    parsed_appium = _parse_appium_detail(
        android_appium.get("detail"),
        bool(android_appium.get("reachable")),
    )
    if isinstance(android_appium, dict):
        android_appium["readable_status"] = parsed_appium["summary"]
        android_appium["version"] = parsed_appium["version"]
        android_appium["driver"] = parsed_appium["driver"]
        android_appium["detail"] = parsed_appium["summary"]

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

    adb_available = bool((snapshot.get("adb") or {}).get("available"))
    appium_reachable = bool(android_appium.get("reachable"))
    workers_online = sum(1 for w in workers if w.get("status") in ("online", "busy"))

    snapshot["execution_mode"] = {
        "local_supported": True,
        "local_ready": adb_available and len(connected_devices) > 0,
        "remote_workers_required": False,
        "summary": (
            f"Local USB execution ready ({len(physical_connected)} physical device(s) connected)"
            if physical_connected
            else (
                f"Local emulator connected ({len(connected_devices)})"
                if connected_devices
                else "Local execution supported — connect a USB device or register a remote worker"
            )
        ),
    }
    snapshot["devices"] = device_rows
    snapshot["device_counts"] = {
        "total": len(device_rows),
        "connected": len(connected_devices),
        "physical_total": len(physical_devices),
        "physical_connected": len(physical_connected),
    }
    snapshot["driver_info"] = parsed_appium
    snapshot["appium_ready"] = appium_reachable
    snapshot["workers"] = {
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
    }
    return snapshot
