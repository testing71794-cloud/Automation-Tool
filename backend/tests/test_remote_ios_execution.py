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


def test_ios_smoke_without_udid_asks_for_selected_iphone(monkeypatch) -> None:
    monkeypatch.setattr(preflight_reconcile, "_probe_appium_status", lambda _url: (True, "2.19.0", {}))

    result = script_execution_adapter.run_device_smoke_test(
        platform="ios",
        device_udid=None,
        appium_url="http://100.73.70.14:4723/wd/hub",
    )

    assert result["ok"] is False
    assert "Select a connected iPhone UDID" in result["detail"]
    assert "Settings & Administration" not in result["detail"]


def test_ios_preflight_connected_device_mentions_auto_session_on_start(monkeypatch) -> None:
    class _Resp:
        status_code = 200
        headers = {"content-type": "application/json"}

        @staticmethod
        def json():
            return {"value": {"ready": True, "build": {"version": "2.11.5"}}}

    monkeypatch.setattr(remote_ios.httpx, "get", lambda *a, **k: _Resp())
    pf = remote_ios.preflight_remote_ios(
        appium_url="http://100.73.70.14:4723/wd/hub",
        device_udid="00008030-000A0D3A222A802E",
        configured_device_udid="00008030-000A0D3A222A802E",
        connected_udids=["00008030-000A0D3A222A802E"],
        case_ids=["AUTO-UI-0083"],
        locator_ready=True,
    )
    by_name = {c.name: c for c in pf.checks}
    assert pf.ok is True
    assert by_name["iOS selected device"].ok is True
    assert "automatically on Start Execution" in by_name["iOS selected device"].detail
    assert "Remote Mac Appium" in by_name["Appium server"].detail


def test_ios_app_config_rejects_android_package_reuse() -> None:
    """iOS must not auto-populate bundle_id from the Android package / default package."""
    from app.services.script_execution_adapter import resolve_execution_app_config

    with SessionLocal() as db:
        row = Project(
            name="Sprocket Live Bundle Isolation",
            slug=f"sprocket-bundle-{uuid4().hex[:8]}",
            is_active=True,
            app_package="com.caglobal.hp.sprocket",
            bundle_id="com.caglobal.hp.sprocket",
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        cfg = resolve_execution_app_config(db, row, platform="ios")
        assert cfg["bundle_id"] is None
        assert cfg["app_package"] is None
        assert cfg["android_package_collision"] is True
        assert cfg["sources"].get("bundle_id") == "rejected_android_package_reuse"

        cfg_and = resolve_execution_app_config(db, row, platform="android")
        assert cfg_and["app_package"] == "com.caglobal.hp.sprocket"
        assert cfg_and["bundle_id"] is None


def test_match_installed_ios_bundle_uses_device_evidence_only() -> None:
    apps = [
        {"bundle_id": "com.other.app", "name": "Other"},
        {"bundle_id": "com.sprocket.panoramas", "name": "HP Sprocket Panorama"},
    ]
    hit = remote_ios.match_installed_ios_bundle(
        apps,
        configured_bundle_id=None,
        project_name_hint="Test demo New Sprocket Live",
    )
    assert hit["matched"] is True
    assert hit["bundle_id"] == "com.sprocket.panoramas"

    missing = remote_ios.match_installed_ios_bundle(
        apps,
        configured_bundle_id="com.caglobal.hp.sprocket",
        project_name_hint="Test demo New Sprocket Live",
    )
    assert missing["matched"] is False
    assert missing["reason"] == "configured_missing"


def test_empty_ios_app_listing_is_inconclusive_when_bundle_configured(monkeypatch) -> None:
    """devicectl often returns [] — do not hard-fail as 'not installed' when Bundle ID is set."""
    project = _project()
    project.bundle_id = "com.sprocket.panoramas"
    monkeypatch.setattr(
        remote_ios,
        "list_installed_ios_apps_via_ssh",
        lambda **_k: {
            "ok": True,
            "apps": [],
            "count": 0,
            "raw_listed_count": 0,
            "method": "devicectl",
            "error": None,
        },
    )
    monkeypatch.setattr(remote_ios, "get_global_ios_ssh_user", lambda _db: "pratima")
    with SessionLocal() as db:
        out = remote_ios.validate_ios_app_on_device(
            db,
            project=project,
            appium_url="http://100.73.70.14:4723/wd/hub",
            device_udid="00008030-000A0D3A222A802E",
            bundle_id="com.sprocket.panoramas",
        )
    assert out["ok"] is True
    assert out["installed"] is None
    assert "incomplete listing" in (out["detail"] or "").lower() or "0 apps" in (out["detail"] or "")


def test_empty_ios_app_listing_requires_bundle_id_when_missing(monkeypatch) -> None:
    project = _project()
    project.app_package = "com.caglobal.hp.sprocket"
    project.bundle_id = None
    monkeypatch.setattr(
        remote_ios,
        "list_installed_ios_apps_via_ssh",
        lambda **_k: {
            "ok": True,
            "apps": [],
            "count": 0,
            "raw_listed_count": 0,
            "method": "devicectl",
            "error": None,
        },
    )
    monkeypatch.setattr(remote_ios, "get_global_ios_ssh_user", lambda _db: "pratima")
    with SessionLocal() as db:
        out = remote_ios.validate_ios_app_on_device(
            db,
            project=project,
            appium_url="http://100.73.70.14:4723/wd/hub",
            device_udid="00008030-000A0D3A222A802E",
            bundle_id=None,
        )
    assert out["ok"] is False
    assert out["installed"] is None
    assert "Bundle ID is not configured" in (out["detail"] or "")


def test_ssh_xctrace_offline_section_not_marked_connected(monkeypatch) -> None:
    sample = """
== Devices ==
CA's iPhone 11 pro max (26.5.2) (00008030-000A0D3A222A802E)
iPhone 12 Mini Cyan (18.6) (00008101-001621D414E0001E)

== Devices Offline ==
Ca's iPhone Xr (18.7.12) (00008020-000275D0220B002E)
iPhone 14 White (18.6.2) (00008110-0012644802F8401E)

== Simulators ==
iPhone 16 Simulator (18.0) (12ACF581-4A61-493B-9EE8-9CCC424674B9)
"""

    class _Proc:
        returncode = 0
        stdout = sample
        stderr = ""

    def _fake_run(argv, **_kwargs):
        # First command idevice_id fails; second xctrace succeeds.
        if argv and argv[-1] == "devices":
            return _Proc()
        return type("P", (), {"returncode": 1, "stdout": "", "stderr": "missing"})()

    monkeypatch.setattr(remote_ios.subprocess, "run", _fake_run)
    rows = remote_ios._ssh_list_ios_udids(host="100.73.70.14", user="pratima")
    by_udid = {r["udid"]: r for r in rows}
    assert by_udid["00008030-000A0D3A222A802E"]["status"] == "connected"
    assert by_udid["00008101-001621D414E0001E"]["status"] == "connected"
    assert by_udid["00008020-000275D0220B002E"]["status"] == "offline"
    assert by_udid["00008110-0012644802F8401E"]["status"] == "offline"
    assert "12ACF581-4A61-493B-9EE8-9CCC424674B9" not in by_udid


def test_unified_preflight_message_leads_with_failed_checks() -> None:
    msg = script_execution_adapter._format_unified_preflight_message(
        preflight_ok=False,
        preflight_by_device={
            "udid-1": {
                "ok": False,
                "checks": [
                    {"name": "Appium", "ok": True, "detail": "ready"},
                    {
                        "name": "iOS app installed",
                        "ok": False,
                        "detail": "iOS Bundle ID is not configured for this project.",
                        "remediation": "Enter the exact iOS bundle ID.",
                    },
                ],
            }
        },
        executable_count=8,
        blocked_count=0,
        manual_excluded=0,
        target_count=1,
    )
    assert "iOS Bundle ID is not configured" in msg
    assert "Plan: 8 executable, 0 blocked" in msg
    assert not msg.startswith("Preflight reported issues")
