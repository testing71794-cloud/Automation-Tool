from __future__ import annotations
from uuid import uuid4

from fastapi.testclient import TestClient

from app.database import SessionLocal, engine
from app.main import create_app
from app.models import Project
from app.services import preflight_reconcile, remote_ios, unified_connectivity
from app.services import appium_session_manager, script_execution_adapter
from app.schemas import HealthCheckItem, PreflightResult
from tests.conftest import login_test_client


def _project() -> Project:
    with SessionLocal() as db:
        suffix = uuid4().hex
        row = Project(name=f"Remote iOS Test {suffix}", slug=f"remote-ios-test-{suffix}", is_active=True)
        db.add(row)
        db.commit()
        db.refresh(row)
        return row


def test_remote_ios_settings_are_portal_wide_and_keep_wd_hub() -> None:
    assert "portal_test.db" in str(engine.url)
    project = _project()
    other = _project()
    client = TestClient(create_app())
    login_test_client(client)

    saved = client.put(
        f"/api/execution/ios-config?project_id={project.id}",
        json={
            "appium_url": "http://192.168.3.105:4723/wd/hub/",
            "preferred_device_udid": "",
            "ssh_user": "pratima",
            "project_override": False,
        },
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["appium_url"] == "http://192.168.3.105:4723/wd/hub"
    assert body["scope"] == "global"
    assert body["ssh_user"] == "pratima"
    assert body["device_udid"] == ""

    # Same global URL is visible from another project context.
    other_cfg = client.get(f"/api/execution/ios-config?project_id={other.id}")
    assert other_cfg.status_code == 200, other_cfg.text
    assert other_cfg.json()["appium_url"] == "http://192.168.3.105:4723/wd/hub"
    assert other_cfg.json()["scope"] == "global"

    app_cfg = client.get(f"/api/execution/app-config?project_id={other.id}&platform=ios")
    assert app_cfg.status_code == 200, app_cfg.text
    assert app_cfg.json()["appium_url"] == "http://192.168.3.105:4723/wd/hub"


def test_ios_connectivity_uses_global_url_and_never_probes_adb(monkeypatch) -> None:
    project = _project()
    with SessionLocal() as db:
        remote_ios.save_ios_execution_config(
            db,
            project.id,
            appium_url="http://mac-host:4723/wd/hub",
            device_udid=None,
            project_override=False,
        )
        monkeypatch.setattr(unified_connectivity, "adb_available", lambda: (_ for _ in ()).throw(AssertionError("ADB called")))
        monkeypatch.setattr(unified_connectivity, "list_workers", lambda _db: [])
        probed_urls: list[str] = []

        def _fake_probe(url, timeout=2.0, expected_driver="UiAutomator2"):
            probed_urls.append(url)
            return {
                "url": url,
                "reachable": True,
                "ready": True,
                "version": "3.9.1",
                "driver": expected_driver,
                "readable_status": "Appium 3.9.1 · Ready",
                "detail": "ready",
            }

        monkeypatch.setattr(unified_connectivity, "_probe_appium_fast", _fake_probe)
        monkeypatch.setattr(
            remote_ios,
            "ios_device_inventory",
            lambda *_a, **_k: [
                {
                    "udid": "00008020-000275D0220B002E",
                    "name": "iPhone Xr",
                    "status": "connected",
                    "is_emulator": False,
                }
            ],
        )
        unified_connectivity.invalidate_connectivity_cache()
        out = unified_connectivity.get_unified_connectivity(
            db,
            platform="ios",
            project_id=project.id,
        )

    assert probed_urls == ["http://mac-host:4723/wd/hub"]
    assert out["adb"]["not_applicable"] is True
    assert out["adb"]["available"] is False
    assert out["appium"]["ios"]["url"] == "http://mac-host:4723/wd/hub"
    assert out["driver_info"]["driver"] == "XCUITest"
    assert out["device_counts"]["total"] == 1
    assert out["device_counts"]["connected"] == 1
    assert out["runtime_health_state"] == "Ready"
    assert "127.0.0.1" not in str(out["appium"]["ios"]["url"])


def test_ios_preflight_allows_any_selected_connected_udid(monkeypatch) -> None:
    class _Resp:
        status_code = 200
        headers = {"content-type": "application/json"}

        @staticmethod
        def json():
            return {"value": {"ready": True, "build": {"version": "2.19.0"}}}

    monkeypatch.setattr(remote_ios.httpx, "get", lambda *_a, **_k: _Resp())
    monkeypatch.setattr(
        preflight_reconcile,
        "_probe_appium_status",
        lambda _url: (True, "3.9.1", {"drivers": {"xcuitest": {"version": "7.0.0"}}}),
    )
    # Direct remote preflight: selected Xr must pass even when preferred/configured was a different UDID.
    pf = remote_ios.preflight_remote_ios(
        appium_url="http://mac-host:4723/wd/hub",
        device_udid="00008020-000275D0220B002E",
        configured_device_udid="00008030-000A0D3A222A802E",
        connected_udids=["00008020-000275D0220B002E"],
    )
    by_name = {c.name: c for c in pf.checks}
    assert pf.ok is True
    assert by_name["iOS selected device"].ok is True
    assert "00008020-000275D0220B002E" in by_name["iOS selected device"].detail
    assert "iOS configured device" not in by_name

    reconciled = preflight_reconcile.reconcile_preflight_result(
        PreflightResult(
            ok=True,
            checks=[
                HealthCheckItem(name="ADB", ok=True, detail="Android local bridge"),
                HealthCheckItem(name="Appium", ok=True, detail="2.11.5"),
                HealthCheckItem(name="UiAutomator2 driver", ok=True, detail="uiautomator2"),
                HealthCheckItem(name="Appium server", ok=True, detail="remote"),
                HealthCheckItem(name="iOS Appium host", ok=True, detail="remote host reachable"),
            ],
            devices=[],
        ),
        platform="ios",
        appium_url="http://mac-host:4723/wd/hub",
        device_udid="00008020-000275D0220B002E",
        configured_device_udid="00008030-000A0D3A222A802E",
    )
    by_name = {c.name: c for c in reconciled.checks}
    assert reconciled.ok is True
    assert "ADB" not in by_name
    assert "UiAutomator2 driver" not in by_name
    assert "3.9.1" in by_name["Appium"].detail
    assert by_name["iOS selected device"].ok is True
    assert reconciled.devices[0].udid == "00008020-000275D0220B002E"


def test_android_smoke_without_explicit_udid_keeps_adb_discovery(monkeypatch) -> None:
    monkeypatch.setattr(appium_session_manager, "resolve_adb_binary", lambda: {"adb_path": "adb"})
    monkeypatch.setattr(preflight_reconcile, "_probe_appium_status", lambda _url: (True, "2.11.5", {}))
    monkeypatch.setattr(preflight_reconcile, "_discover_installed_uiautomator2", lambda: (True, "ready"))
    monkeypatch.setattr(script_execution_adapter, "list_android_devices", lambda **_kwargs: [])

    result = script_execution_adapter.run_device_smoke_test(platform="android", device_udid=None)

    assert result["ok"] is False
    assert result["detail"] == "No connected Android device detected by ADB."
