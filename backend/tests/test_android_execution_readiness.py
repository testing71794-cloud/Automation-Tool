from __future__ import annotations

import pytest

from app.services import appium_session_manager, preflight_reconcile
from app.services import adb_transport
from app.services.script_execution_adapter import prepare_android_start_preflight


def test_android_start_preflight_checks_transport_and_cleans_target_device(monkeypatch):
    stable = {"ok": True, "detail": "2 consecutive probes passed", "recovered": False}
    monkeypatch.setattr(adb_transport, "verify_android_device_transport_stable", lambda *a, **k: stable)
    monkeypatch.setattr(appium_session_manager, "resolve_adb_binary", lambda: {"adb_path": "adb"})
    monkeypatch.setattr(appium_session_manager.GLOBAL_SLOT_MANAGER, "list_active_slots", lambda: [])
    monkeypatch.setattr(preflight_reconcile, "_probe_appium_sessions", lambda _url: (True, []))
    cleanups = []
    monkeypatch.setattr(
        appium_session_manager,
        "cleanup_device_uiautomation",
        lambda udid, **kwargs: cleanups.append((udid, kwargs)) or {"ok": True},
    )

    result = prepare_android_start_preflight(
        appium_url="http://127.0.0.1:4723",
        device_udid="DEVICE-A",
        app_package="com.example.app",
    )

    assert result["ok"] is True
    assert result["device_udid"] == "DEVICE-A"
    assert len(cleanups) == 1
    assert cleanups[0][0] == "DEVICE-A"
    assert cleanups[0][1]["remove_all_worker_forwards"] is True


def test_android_start_preflight_fails_closed_for_active_target_session(monkeypatch):
    stable = {"ok": True, "detail": "transport stable"}
    monkeypatch.setattr(adb_transport, "verify_android_device_transport_stable", lambda *a, **k: stable)
    monkeypatch.setattr(appium_session_manager, "resolve_adb_binary", lambda: {"adb_path": "adb"})
    monkeypatch.setattr(appium_session_manager.GLOBAL_SLOT_MANAGER, "list_active_slots", lambda: [])
    monkeypatch.setattr(
        preflight_reconcile,
        "_probe_appium_sessions",
        lambda _url: (True, [{"capabilities": {"appium:udid": "DEVICE-A"}}]),
    )
    cleanup_called = []
    monkeypatch.setattr(
        appium_session_manager,
        "cleanup_device_uiautomation",
        lambda *_a, **_k: cleanup_called.append(True) or {"ok": True},
    )

    with pytest.raises(RuntimeError, match="already active"):
        prepare_android_start_preflight(
            appium_url="http://127.0.0.1:4723",
            device_udid="DEVICE-A",
        )

    assert cleanup_called == []
