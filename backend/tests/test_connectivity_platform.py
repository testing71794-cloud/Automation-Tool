from __future__ import annotations

from fastapi.testclient import TestClient

from app.database import Base, engine, init_db
from app.main import create_app
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def test_figma_connection_status_dry_without_token() -> None:
    client = TestClient(create_app())
    login_test_client(client)
    resp = client.get("/api/figma/connection-status")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body.get("configured") is False
    assert body.get("ok") is False
    assert "ping_mode" in body


def test_devices_connectivity_no_sessions() -> None:
    client = TestClient(create_app())
    login_test_client(client)
    resp = client.get("/api/devices/connectivity")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "adb" in body
    assert "appium" in body
    assert "ios" in body
    assert "workers" in body
    assert "android" in body
    assert "usb_note" in body["android"]


def test_android_connectivity_uses_fail_fast_health_not_recovery(monkeypatch) -> None:
    """GET connectivity must not block on reconnect waits / deep recovery."""
    from types import SimpleNamespace

    from app.services import adb_transport, appium_session_manager, unified_connectivity

    recovery_calls: list[object] = []
    health_calls: list[str] = []

    def _fake_refresh(app_package=None):
        assert app_package is None, "connectivity inventory must skip deep package retries"
        return {
            "adb_path": "adb",
            "devices": [
                SimpleNamespace(
                    udid="ZA222RFQ75",
                    name="moto",
                    platform="android",
                    os_version="14",
                    status="connected",
                    app_installed=True,
                )
            ],
        }

    def _fake_health(udid, **kwargs):
        health_calls.append(udid)
        return {
            "ok": True,
            "state": "ready",
            "detail": f"Device '{udid}' online",
            "checks": {"device_state": "device", "responsive": True, "package_installed": True},
        }

    def _fake_recovery(*args, **kwargs):
        recovery_calls.append(kwargs)
        raise AssertionError("connectivity must not call probe_android_device_health_with_recovery")

    monkeypatch.setattr(unified_connectivity, "adb_available", lambda: True)
    monkeypatch.setattr(unified_connectivity, "_devices_run", lambda cmd: SimpleNamespace(stdout="Android Debug Bridge version 1.0.41"))
    monkeypatch.setattr(unified_connectivity, "_probe_appium_fast", lambda url, timeout=2.0, **kw: {
        "url": url, "reachable": True, "ready": True, "detail": "ready", "readable_status": "ready",
        "version": "2.11.5", "driver": "UiAutomator2",
    })
    monkeypatch.setattr(unified_connectivity, "list_workers", lambda db: [])
    monkeypatch.setattr(adb_transport, "refresh_live_android_devices", _fake_refresh)
    monkeypatch.setattr(appium_session_manager, "probe_android_device_health", _fake_health)
    monkeypatch.setattr(adb_transport, "probe_android_device_health_with_recovery", _fake_recovery)
    monkeypatch.setattr(appium_session_manager.GLOBAL_SLOT_MANAGER, "list_active_slots", lambda: [])
    monkeypatch.setattr(appium_session_manager, "resolve_adb_binary", lambda: {"adb_path": "adb", "has_conflict": False})

    unified_connectivity.invalidate_connectivity_cache()
    out = unified_connectivity.get_unified_connectivity(
        None,
        platform="android",
        appium_url="http://127.0.0.1:4723",
        app_package="com.caglobal.hp.sprocket",
        force_refresh=True,
    )
    assert recovery_calls == []
    assert health_calls == ["ZA222RFQ75"]
    assert out["devices"][0]["udid"] == "ZA222RFQ75"
    assert out["preflight_ready"] is True
    assert out["runtime_health_state"] == "Ready"