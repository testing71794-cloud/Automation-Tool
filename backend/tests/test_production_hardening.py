"""Production-hardening regressions; no live Figma, AI or device requests."""
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

from app.services.figma_fetch_strategy import fetch_selected_node
from app.services.figma_rate_limit import FigmaHttpResponse
from app.services.figma_locator_sync import extract_exact_figma_locator
from app.services.screen_naming import classify_screen_name
from app.services.test_coverage_inventory import build_coverage_report
from app.services.apk_inventory import inspect_apk
from app.services.worker_registry import effective_device_status
from app.services import unified_connectivity


def test_selected_node_exactly_one_request_and_cache(tmp_path):
    class Client:
        calls = []
        def request(self, method, path, **kwargs):
            self.calls.append((method, path, kwargs["params"]))
            return FigmaHttpResponse(200, {}, b"{}", {
                "name": "Fixture", "version": "v1", "nodes": {"5458:34167": {
                    "document": {"id": "5458:34167", "type": "FRAME", "name": "Screen/Login", "children": []}
                }}
            })
    client = Client()
    args = dict(file_key="FIXTUREFILEKEY", node_id="5458:34167", scope_key="FIXTUREFILEKEY_node_5458-34167",
                project_slug="demo", data_dir=tmp_path, db=None, project_id=1)
    payload, progress, outcome = fetch_selected_node(client, **args)
    assert outcome == "live" and progress["tier1_calls"] == 1
    assert payload["_portal_scope_node_id"] == "5458:34167"
    assert client.calls == [("GET", "/files/FIXTUREFILEKEY/nodes", {"ids":"5458:34167"})]
    payload2, progress2, outcome2 = fetch_selected_node(client, **args)
    assert outcome2 == "not_modified" and progress2["tier1_calls"] == 0 and payload2 == payload
    assert len(client.calls) == 1


def test_annotation_exact_id_with_duplicate_suffix():
    el = SimpleNamespace(element_key="auth_login_btn_submit#2", name="CTA",
                         bounds=json.dumps({"_portal":{"automationId":"auth_login_btn_submit"}}))
    assert extract_exact_figma_locator(el) == ("ACCESSIBILITY_ID", "auth_login_btn_submit")
    el.bounds = json.dumps({"_portal":{"automationId":"123:456"}})
    assert extract_exact_figma_locator(el) is None


def test_function_beats_parent_and_prefix():
    for name, parent, expected in [
        ("ON_02C_Sign Up with Email", "Onboarding", "Sign Up"),
        ("CR_03B_Collage - No Photos Selected", "Create", "Collage"),
        ("ON_01C_Onboarding Step 2", "Onboarding", "Onboarding"),
        ("CR_01A_Quick Print", "Create", "Quick Print"),
    ]:
        assert classify_screen_name(name, page_name=parent)["functional_module"] == expected


def test_blocked_is_not_covered_even_when_proposed():
    inventory = {"items":[{"item_id":"ui:1:el:2","category":"ui","screen_id":1,
                           "status":"covered","clarification_required":True}],"metrics":{}}
    report = build_coverage_report(inventory, [{"inventory_item_id":"ui:1:el:2","metadata":{"nav_path_status":"blocked"}}])
    assert not report["covered"]
    assert report["clarification_required"] == ["ui:1:el:2"]
    assert report["dimension_metrics"]["ui"]["covered"] == 0


def test_apk_inventory_does_not_claim_runtime(monkeypatch,tmp_path):
    monkeypatch.setattr("app.services.apk_inventory.shutil.which", lambda name: None)
    apk = tmp_path/"test.apk"
    with zipfile.ZipFile(apk,"w") as z:
        z.writestr("AndroidManifest.xml",b"binary manifest fixture")
        z.writestr("classes.dex",b"fixture")
        z.writestr("lib/arm64-v8a/libflutter.so",b"fixture")
    info = inspect_apk(apk)
    assert info["dex_count"] == 1 and info["flutter_detected"]
    assert info["package"] is None and info["runtime_discovery_status"] == "not_run"


def test_stale_worker_not_reported_as_available():
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    worker = SimpleNamespace(status="online", last_heartbeat=now-timedelta(hours=1))
    device = SimpleNamespace(status="busy", reserved_holder="job", worker=worker)
    assert effective_device_status(device, now) == "offline"


def test_connectivity_uses_single_snapshot(monkeypatch):
    from types import SimpleNamespace
    from app.services import adb_transport, appium_session_manager

    calls = {"refresh": 0}

    def _single_refresh(app_package=None):
        calls["refresh"] += 1
        assert calls["refresh"] == 1, "duplicate ADB enumeration"
        return {
            "adb_path": "adb",
            "devices": [
                SimpleNamespace(
                    udid="X",
                    status="connected",
                    platform="android",
                    name="Pixel",
                    os_version="14",
                    app_installed=True,
                )
            ],
        }

    monkeypatch.setattr(unified_connectivity, "adb_available", lambda: True)
    monkeypatch.setattr(unified_connectivity, "_devices_run", lambda cmd: SimpleNamespace(stdout="Android Debug Bridge version 1.0.41"))
    monkeypatch.setattr(unified_connectivity, "_probe_appium_fast", lambda url, timeout=2.0, **kw: {"reachable": False, "ready": False, "detail": "unreachable"})
    monkeypatch.setattr(unified_connectivity, "list_workers", lambda db: [])
    monkeypatch.setattr(adb_transport, "refresh_live_android_devices", _single_refresh)
    monkeypatch.setattr(
        appium_session_manager,
        "probe_android_device_health",
        lambda udid, **kw: {"ok": True, "state": "ready", "detail": "ok", "checks": {"responsive": True}},
    )
    monkeypatch.setattr(appium_session_manager.GLOBAL_SLOT_MANAGER, "list_active_slots", lambda: [])
    monkeypatch.setattr(appium_session_manager, "resolve_adb_binary", lambda: {"adb_path": "adb", "has_conflict": False})
    unified_connectivity.invalidate_connectivity_cache()
    result = unified_connectivity.get_unified_connectivity(None, force_refresh=True)
    assert calls["refresh"] == 1
    assert result["device_counts"]["connected"] == 1
    assert result["execution_mode"]["local_ready"] is False
