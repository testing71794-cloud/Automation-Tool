"""ADB transport classification, centralized locking, bounded recovery, and preflight reconciliation."""
from __future__ import annotations

import subprocess
from unittest.mock import patch

from app.schemas import DeviceInfo, HealthCheckItem, PreflightResult
from app.services.adb_transport import (
    classify_adb_transport_error,
    pinned_adb_path,
    probe_android_device_health_with_recovery,
    run_adb,
    verify_android_device_transport_stable,
)
from app.services.appium_session_manager import probe_android_device_health
from app.services.preflight_reconcile import reconcile_preflight_result


def test_classify_device_not_found_as_disconnected() -> None:
    assert classify_adb_transport_error("adb.exe: device 'ZA222RFQ75' not found") == "disconnected"


def test_classify_unauthorized() -> None:
    assert classify_adb_transport_error("device unauthorized") == "unauthorized"


def test_pinned_adb_path_exists_on_dev_machine() -> None:
    path = pinned_adb_path()
    assert path is None or str(path).lower().endswith(("adb", "adb.exe"))


def test_pm_path_transient_drop_recovers_via_get_state_and_pm_list() -> None:
    calls: list[list[str]] = []

    def _fake_run(args, *, udid=None, timeout=12, adb_path=None, transport_retries=0):
        calls.append(list(args))
        if args == ["get-state"]:
            return subprocess.CompletedProcess(args, 0, stdout="device\n", stderr="")
        if args == ["shell", "echo", "__map_ok__"]:
            return subprocess.CompletedProcess(args, 0, stdout="__map_ok__\n", stderr="")
        if args[:2] == ["shell", "dumpsys"]:
            return subprocess.CompletedProcess(args, 0, stdout="mWakefulness=Awake\nisStatusBarKeyguard=false\n", stderr="")
        if args == ["shell", "pm", "path", "com.example.app"]:
            # First two attempts drop transiently, never should return app_missing
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="adb.exe: device 'TEST123' not found")
        if args == ["shell", "pm", "list", "packages", "com.example.app"]:
            return subprocess.CompletedProcess(args, 0, stdout="package:com.example.app\n", stderr="")
        if args[:3] == ["shell", "cmd", "package"]:
            return subprocess.CompletedProcess(args, 0, stdout="com.example.app/.MainActivity\n", stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    with patch("app.services.adb_transport.run_adb", side_effect=_fake_run):
        res = probe_android_device_health("TEST123", app_package="com.example.app", adb_path="C:\\sdk\\adb.exe")
    assert res["ok"] is True
    assert res["state"] == "ready"
    assert res["checks"]["package_installed"] is True
    assert res["checks"]["resolved_activity"] == "com.example.app/.MainActivity"


def test_genuine_unauthorized_never_bypassed_or_switched() -> None:
    def _fake_health(udid, **kwargs):
        return {
            "ok": False,
            "state": "unauthorized",
            "detail": f"Device '{udid}' is unauthorized.",
            "checks": {"device_state": "unauthorized"},
        }

    with patch("app.services.adb_transport.probe_android_device_health", side_effect=_fake_health) as m_probe:
        res = probe_android_device_health_with_recovery("UDID-A", transport_retries=3, reconnect_wait_s=2.0)
    assert res["ok"] is False
    assert res["state"] == "unauthorized"
    assert m_probe.call_count == 1  # Fails closed immediately on unauthorized without waiting or switching UDID


def test_stable_transport_requires_consecutive_round_trips() -> None:
    def _fake_run(args, **kwargs):
        if args == ["get-state"]:
            return subprocess.CompletedProcess(args, 0, stdout="device\n", stderr="")
        if args == ["shell", "echo", "__map_transport_ready__"]:
            return subprocess.CompletedProcess(args, 0, stdout="__map_transport_ready__\n", stderr="")
        raise AssertionError(args)

    with (
        patch(
            "app.services.adb_transport.probe_android_device_health_with_recovery",
            return_value={"ok": True, "state": "ready", "checks": {"device_state": "device"}},
        ),
        patch("app.services.adb_transport.run_adb", side_effect=_fake_run) as adb,
        patch("app.services.adb_transport.time.sleep"),
    ):
        result = verify_android_device_transport_stable("DEVICE-A", samples=3)

    assert result["ok"] is True
    assert result["checks"]["adb_stability_samples"] == 3
    assert "3 consecutive" in result["detail"]
    assert adb.call_count == 6


def test_stable_transport_waits_for_same_udid_after_transient_drop() -> None:
    sample_round = {"n": 0}

    def _fake_run(args, **kwargs):
        if args == ["get-state"]:
            return subprocess.CompletedProcess(args, 0, stdout="device\n", stderr="")
        if args == ["shell", "echo", "__map_transport_ready__"]:
            sample_round["n"] += 1
            if sample_round["n"] == 1:
                return subprocess.CompletedProcess(args, 1, stdout="", stderr="device 'DEVICE-A' not found")
            return subprocess.CompletedProcess(args, 0, stdout="__map_transport_ready__\n", stderr="")
        raise AssertionError(args)

    with (
        patch(
            "app.services.adb_transport.probe_android_device_health_with_recovery",
            return_value={"ok": True, "state": "ready", "checks": {}},
        ),
        patch("app.services.adb_transport.run_adb", side_effect=_fake_run),
        patch(
            "app.services.adb_transport.wait_for_device_reconnect",
            return_value={"ok": True, "state": "ready", "detail": "same UDID reconnected"},
        ) as reconnect,
        patch("app.services.adb_transport.time.sleep"),
    ):
        result = verify_android_device_transport_stable("DEVICE-A", samples=2)

    assert result["ok"] is True
    assert result["recovered"] is True
    reconnect.assert_called_once()
    assert reconnect.call_args.args[0] == "DEVICE-A"


def test_reconcile_preflight_clears_stale_failure_when_recovery_succeeds() -> None:
    raw = PreflightResult(
        ok=False,
        checks=[
            HealthCheckItem(name="ADB", ok=True, detail="Android Debug Bridge version 1.0.41"),
            HealthCheckItem(name="Appium server", ok=True, detail="http://127.0.0.1:4723 -> Appium status OK"),
            HealthCheckItem(name="Appium", ok=True, detail="2.11.5"),
            HealthCheckItem(name="UiAutomator2 driver", ok=True, detail="uiautomator2"),
            HealthCheckItem(name="Android device", ok=False, detail="No Android device detected via ADB"),
            HealthCheckItem(name="Selected Android UDID", ok=False, detail="ZA222RFQ75 not connected"),
            HealthCheckItem(name="Application installed", ok=False, detail="com.example.app missing on ZA222RFQ75"),
        ],
        devices=[],
    )
    recovered_dev = DeviceInfo(
        platform="android",
        udid="ZA222RFQ75",
        name="motorola",
        os_version="16",
        status="connected",
        app_installed=True,
    )
    with (
        patch("app.services.preflight_reconcile._probe_appium_status", return_value=(True, "2.11.5", {})),
        patch("app.services.preflight_reconcile._probe_appium_sessions", return_value=(True, [])),
        patch("app.services.appium_session_manager.resolve_adb_binary", return_value={"adb_path": "C:\\sdk\\adb.exe", "has_conflict": False, "warning": None}),
        patch("app.services.adb_transport.refresh_live_android_devices", return_value={"devices": [recovered_dev]}),
        patch(
            "app.services.adb_transport.probe_android_device_health_with_recovery",
            return_value={
                "ok": True,
                "state": "ready",
                "recovered": True,
                "detail": "Device 'ZA222RFQ75' online, authorized, ADB-responsive, unlocked.",
                "checks": {"device_state": "device", "responsive": True, "package_installed": True, "resolved_activity": "com.example.app/.Main"},
            },
        ),
    ):
        res = reconcile_preflight_result(
            raw,
            platform="android",
            appium_url="http://127.0.0.1:4723",
            device_udid="ZA222RFQ75",
            app_package="com.example.app",
        )
    assert res.ok is True
    assert all(c.ok for c in res.checks)
    assert len(res.devices) == 1 and res.devices[0].udid == "ZA222RFQ75"


def test_run_adb_uses_consistent_port_when_configured(monkeypatch) -> None:
    monkeypatch.setenv("ANDROID_ADB_SERVER_PORT", "5039")
    seen_cmd: list[str] = []

    def _mock_sub(cmd, **kwargs):
        seen_cmd[:] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="device\n", stderr="")

    with patch("subprocess.run", side_effect=_mock_sub):
        p = run_adb(["get-state"], udid="DEV1", adb_path="adb")
    assert p.returncode == 0
    assert seen_cmd == ["adb", "-P", "5039", "-s", "DEV1", "get-state"]
