"""Offline validation & failure-injection tests for Phases 2, 4, 5, 6 & Parallel Workers."""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from app.services.appium_session_manager import (
    DeviceBusyError,
    DeviceSlotManager,
    partition_cases_for_parallel_workers,
    resolve_adb_binary,
)
from app.services.execution_recovery import (
    CAT_APP_ASSERTION,
    CAT_DEVICE_DISCONNECT,
    CAT_INSTRUMENTATION_CRASH,
    CAT_LOCATOR_NOT_FOUND,
    CAT_RECOVERY_EXHAUSTED,
    classify_execution_failure,
    collect_independent_adb_artifacts,
    evaluate_clean_state_policy,
    is_case_replay_safe,
    redact_capabilities,
    run_with_automatic_recovery,
)
from app.services.script_execution_adapter import _default_pytest_runner, _parse_junit_case
from app.services.script_generator import _validate_syntax
from app.services.script_helpers_v2 import EXTENDED_HELPERS_MODULE


def test_junit_reports_failure_after_a_passing_parameter(tmp_path):
    report = tmp_path / "junit.xml"
    report.write_text(
        '<testsuite><testcase time="1"/><testcase time="2">'
        '<failure message="wrong outcome"/></testcase></testsuite>',
        encoding="utf-8",
    )
    assert _parse_junit_case(report) == ("failed", "assertion", "wrong outcome", 3.0)


def test_static_validation_rejects_uncompilable_control_flow():
    valid, message = _validate_syntax("return 1")
    assert not valid
    assert "line 1" in message


def test_android_adapter_resets_before_pytest_and_blocks_failed_reset(monkeypatch, tmp_path):
    from app.services import clean_state_lifecycle
    from app.services.appium_session_manager import GLOBAL_SLOT_MANAGER

    events = []
    clean_ok = True

    def reset(**kwargs):
        assert kwargs["device_udid"] == "test-device"
        assert kwargs["app_package"] == "com.example.test"
        events.append("reset")
        return {"ok": clean_ok, "executed": True, "detail": "Reset result"}

    def popen(cmd, **kwargs):
        import io
        events.append("pytest")
        assert kwargs["env"]["MAP_PRE_SESSION_CLEAN_STATE"] == "1"
        assert any(arg.startswith("--system-port=") for arg in cmd)

        class _Proc:
            stdout = io.StringIO("")
            returncode = 0

            def wait(self, timeout=None):
                return 0

            def kill(self):
                pass

        return _Proc()

    monkeypatch.setattr(clean_state_lifecycle, "prepare_clean_app_state", reset)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(
        "app.services.adb_transport.verify_android_device_transport_stable",
        lambda *a, **k: {"ok": True, "detail": "mocked stable"},
    )
    args = {
        "platform": "android", "appium_url": "http://localhost:4723", "device_udid": "test-device",
        "app_package": "com.example.test", "app_activity": None, "app_build_path": None, "bundle_id": None,
    }
    _default_pytest_runner(tmp_path / "tests" / "test_example.py", tmp_path / "junit.xml", **args)
    assert events == ["reset", "pytest"]
    clean_ok = False
    with pytest.raises(RuntimeError, match="Reset result"):
        _default_pytest_runner(tmp_path / "tests" / "test_example.py", tmp_path / "junit.xml", **args)
    assert events == ["reset", "pytest", "reset"]
    assert all(slot["udid"] != "test-device" for slot in GLOBAL_SLOT_MANAGER.list_active_slots())


@pytest.mark.parametrize("actual", ["", "Invalid"])
def test_generated_text_assertion_rejects_missing_or_partial_text(actual):
    from unittest.mock import Mock

    namespace = {}
    exec(EXTENDED_HELPERS_MODULE, namespace)
    namespace["assert_visible"] = Mock(return_value=Mock(text=actual, get_attribute=Mock(return_value=None)))
    with pytest.raises(AssertionError, match="Text mismatch"):
        namespace["assert_text_contains"](None, "ID", "message", "Invalid email")


def test_parallel_worker_udid_exclusivity_and_unique_ports():
    mgr = DeviceSlotManager()
    s1 = mgr.acquire_slot(udid="ZA222RFQ75", run_id="run-1", platform="android", worker_id="win-slot-0")
    s2 = mgr.acquire_slot(udid="PIXEL9PRO02", run_id="run-1", platform="android", worker_id="win-slot-1")
    s3 = mgr.acquire_slot(udid="IOS-UDID-01", run_id="run-1", platform="ios", worker_id="mac-slot-0")

    assert s1.port == 8201
    assert s2.port == 8202
    assert s3.port == 8101
    assert s1.port != s2.port

    # Duplicate UDID reservation must be rejected atomically
    with pytest.raises(DeviceBusyError):
        mgr.acquire_slot(udid="ZA222RFQ75", run_id="run-2", platform="android", worker_id="rogue-worker")

    # Releasing Device 1 frees its port while Device 2 stays isolated & owned
    released = mgr.release_slot("ZA222RFQ75", "run-1")
    assert released is not None and released.port == 8201
    active = mgr.list_active_slots()
    assert {a["udid"] for a in active} == {"PIXEL9PRO02", "IOS-UDID-01"}


def test_stale_worker_slot_reaping():
    mgr = DeviceSlotManager()
    slot = mgr.acquire_slot(udid="STALE-UDID", run_id="run-dead", platform="android", worker_id="dead-worker")
    slot.last_heartbeat = time.time() - 400.0
    reaped = mgr.reap_stale_slots(stale_ttl_s=120.0)
    assert len(reaped) == 1 and reaped[0].udid == "STALE-UDID"
    # Now a healthy worker can acquire the UDID cleanly
    fresh = mgr.acquire_slot(udid="STALE-UDID", run_id="run-fresh", platform="android", worker_id="healthy-worker")
    assert fresh.run_id == "run-fresh"


def test_parallel_worker_partitioning_matrix_and_sharded():
    cases = ["AUTO-UI-0001", "AUTO-UI-0002", "AUTO-UI-0003", "AUTO-UI-0004", "AUTO-UI-0005"]
    udids = ["DEV-A", "DEV-B"]

    matrix = partition_cases_for_parallel_workers(cases, udids, mode="matrix")
    assert matrix["DEV-A"] == cases
    assert matrix["DEV-B"] == cases

    sharded = partition_cases_for_parallel_workers(cases, udids, mode="sharded")
    assert sharded["DEV-A"] == ["AUTO-UI-0001", "AUTO-UI-0003", "AUTO-UI-0005"]
    assert sharded["DEV-B"] == ["AUTO-UI-0002", "AUTO-UI-0004"]


def test_adb_resolution_reports_metadata():
    info = resolve_adb_binary()
    assert "adb_path" in info and "has_conflict" in info and isinstance(info["all_candidates"], list)


def test_mandatory_clean_state_policy_enforcement():
    # Connectivity & script generation never reset devices
    assert evaluate_clean_state_policy(operation="connectivity_check")["required"] is False
    assert evaluate_clean_state_policy(operation="script_generation")["required"] is False

    # Unauthorized preserve_state is overridden to mandatory clean_run_start
    forced = evaluate_clean_state_policy(operation="new_run", requested_policy="preserve_state", qa_authorized_preserve=False)
    assert forced["required"] is True
    assert forced["policy"] == "clean_run_start"
    assert forced["enforced_override"] is True

    # Dependent journey step may preserve state
    journey = evaluate_clean_state_policy(operation="dependent_journey_step", requested_policy="preserve_state")
    assert journey["required"] is False and journey["policy"] == "preserve_state"

    # iOS reports honest limitation
    ios_pol = evaluate_clean_state_policy(operation="new_run", platform="ios")
    assert ios_pol["required"] is True and ios_pol["ios_limitation"] is not None


def test_failure_classification_and_figma_locator_protection():
    crash = classify_execution_failure(
        "POST /element cannot be proxied to UiAutomator2 server because the instrumentation process is not running (probably crashed)"
    )
    assert crash["category"] == CAT_INSTRUMENTATION_CRASH
    assert crash["is_infrastructure_failure"] is True
    assert crash["recoverable"] is True
    assert crash["invalidate_figma_locators"] is False

    disc = classify_execution_failure("adb error: device offline")
    assert disc["category"] == CAT_DEVICE_DISCONNECT and disc["recoverable"] is True

    loc = classify_execution_failure("NoSuchElementException: unable to locate element")
    assert loc["category"] == CAT_LOCATOR_NOT_FOUND and loc["recoverable"] is False

    app_fail = classify_execution_failure("AssertionError: expected title 'Sign Up' got 'Welcome'")
    assert app_fail["category"] == CAT_APP_ASSERTION and app_fail["recoverable"] is False


def test_replay_safety_blocks_non_idempotent_operations():
    safe, _ = is_case_replay_safe("Verify UI presentation on ON_06B_Onboarding Step 1")
    assert safe is True

    unsafe, reason = is_case_replay_safe("Submit Sign Up and Create Account", "Tap Create Account button")
    assert unsafe is False and "Non-idempotent" in reason


def test_independent_adb_artifact_collection_and_redaction(tmp_path: Path):
    def fake_runner(cmd, **kwargs):
        if "screencap" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"\x89PNG\r\n\x1a\nFAKEPNG", stderr=b"")
        if "logcat" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="E/AndroidRuntime: Instrumentation crash\n", stderr="")
        if "dumpsys" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="ACTIVITY com.caglobal.hp.sprocket/.SplashScreen\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unknown")

    art = collect_independent_adb_artifacts(
        udid="ZA222RFQ75",
        artifact_dir=tmp_path,
        case_id="AUTO-UI-0003",
        failed_step="verify_screen ON_06A",
        failed_locator="onboarding_splash_logo",
        capabilities={"appium:udid": "ZA222RFQ75", "figma_token": "secret-123"},
        adb_path="adb",
        runner=fake_runner,
    )
    assert Path(art["screenshot_path"]).exists()
    assert Path(art["logcat_path"]).exists()
    assert Path(art["instrumentation_path"]).exists()
    meta = json.loads(Path(art["metadata_path"]).read_text(encoding="utf-8"))
    assert meta["capabilities"]["figma_token"] == "***REDACTED***"
    assert meta["capabilities"]["appium:udid"] == "ZA222RFQ75"


def test_automatic_recovery_success_and_exhaustion():
    # 1. Recoverable crash succeeds on retry 1
    calls = {"n": 0, "recovered": 0}

    def exec_flaky(attempt: int):
        calls["n"] += 1
        if attempt == 0:
            return {"status": "failed", "error": "UiAutomator2 instrumentation process is not running (probably crashed)"}
        return {"status": "passed"}

    res = run_with_automatic_recovery(
        execute_fn=exec_flaky,
        capture_artifacts_fn=lambda a, r: {"screenshot_path": f"shot_{a}.png"},
        recover_device_fn=lambda a: (calls.__setitem__("recovered", calls["recovered"] + 1) or True),
        case_title="Verify Onboarding Step 1 UI",
        max_recovery_attempts=2,
    )
    assert res["final_result"] == "passed"
    assert res["recovery_attempts"] == 1
    assert calls["recovered"] == 1
    assert len(res["artifacts"]) == 1


def test_skip_splash_verification_reversible(monkeypatch):
    from unittest.mock import Mock
    import pytest as _pytest

    namespace = {}
    exec(EXTENDED_HELPERS_MODULE, namespace)
    splash_only_path = [
        {"kind": "clean_state_init"},
        {"kind": "launch"},
        {
            "kind": "verify_screen",
            "screen_name": "ON_06A_Splash Screen (Sense)",
            "anchors": [["ID", "launch_splash_logo_sense", "launch_splash_logo_sense"]],
            "is_transient": True,
            "observation_window_s": 7.0,
        },
    ]
    downstream_path = [
        {"kind": "clean_state_init"},
        {"kind": "launch"},
        {
            "kind": "verify_screen",
            "screen_name": "ON_06A_Splash Screen (Sense)",
            "anchors": [["ID", "launch_splash_logo_sense", "launch_splash_logo_sense"]],
            "is_transient": True,
            "observation_window_s": 7.0,
        },
        {"kind": "auto", "observation_window_s": 7.0},
        {
            "kind": "verify_screen",
            "screen_name": "ON_06B_Onboarding Step 1 (Sense)",
            "anchors": [["ID", "onboarding_step_1_title", "onboarding_step_1_title"]],
            "is_transient": False,
        },
    ]
    drv = Mock(capabilities={"platformName": "Android", "appPackage": "com.example.app"})
    namespace["clean_state_init"] = Mock()
    namespace["launch_app"] = Mock()
    namespace["assert_screen_loaded"] = Mock()
    namespace["_probe_any_anchor_visible"] = lambda _d, anchors: any(a[1] == "onboarding_step_1_title" for a in anchors)

    monkeypatch.setenv("SKIP_SPLASH_VERIFICATION", "true")
    with _pytest.raises(_pytest.skip.Exception, match="SKIP_SPLASH_VERIFICATION=true"):
        namespace["run_navigation_path"](drv, splash_only_path)
    namespace["run_navigation_path"](drv, downstream_path)
    namespace["assert_screen_loaded"].assert_called_once()

    monkeypatch.setenv("SKIP_SPLASH_VERIFICATION", "false")
    namespace["assert_screen_loaded"].reset_mock()
    namespace["run_navigation_path"](drv, splash_only_path)
    namespace["assert_screen_loaded"].assert_called_once()


    # 2. Persistent crash exhausts after 2 attempts
    res_exh = run_with_automatic_recovery(
        execute_fn=lambda a: {"status": "failed", "error": "UiAutomator2 instrumentation process is not running"},
        capture_artifacts_fn=lambda a, r: {"screenshot_path": f"exh_{a}.png"},
        recover_device_fn=lambda a: True,
        case_title="Verify Onboarding Step 1 UI",
        max_recovery_attempts=2,
    )
    assert res_exh["final_result"] == "error_infra"
    assert res_exh["failure_category"] == CAT_RECOVERY_EXHAUSTED
    assert res_exh["recovery_attempts"] == 2
