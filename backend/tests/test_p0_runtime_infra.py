"""Regression suite for P0 Automation Runtime Infrastructure, Preflight, Session Recovery & Reporting (Task 17)."""
from __future__ import annotations

import json
import subprocess
import warnings
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from openpyxl import load_workbook

from app.database import SessionLocal
from app.models import Execution, ExecutionResult, Project, TestCase
from app.schemas import HealthCheckItem, PreflightResult
from app.services import appium_session_manager, clean_state_lifecycle, execution_recovery
from app.services.preflight_reconcile import reconcile_preflight_result
from app.services.reports import generate_all_reports
from app.services.script_execution_adapter import (
    cancel_active_adapter_run,
    reconcile_historical_infra_results,
    run_device_smoke_test,
    start_script_adapter_execution,
)
from app.services.script_generator import _write_conftest, _write_pytest_ini
from app.services.script_helpers_v2 import EXTENDED_HELPERS_MODULE


def _mk_junit(path: Path, *, outcome: str, message: str = "", testcase_name: str = "test_case") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if outcome == "passed":
        body = f'<testcase classname="android" name="{testcase_name}" time="0.25" />'
    elif outcome == "failed":
        body = (
            f'<testcase classname="android" name="{testcase_name}" time="0.35">'
            f'<failure message="{message or "AssertionError: wrong label"}">{message}</failure>'
            "</testcase>"
        )
    elif outcome == "skipped":
        body = (
            f'<testcase classname="android" name="{testcase_name}" time="0.05">'
            f'<skipped message="{message or "Skipped"}">{message}</skipped>'
            "</testcase>"
        )
    else:
        body = (
            f'<testcase classname="android" name="{testcase_name}" time="0.45">'
            f'<error message="{message or "Infra crash"}">{message}</error>'
            "</testcase>"
        )
    path.write_text(
        f'<?xml version="1.0" encoding="utf-8"?><testsuite tests="1">{body}</testsuite>',
        encoding="utf-8",
    )


def test_classify_all_observed_infra_failures():
    cases = [
        (
            "WebDriverException: The instrumentation process cannot be initialized within 60000ms timeout",
            execution_recovery.CAT_INSTRUMENTATION_CRASH,
        ),
        (
            "adb.exe: device 'ZA222RFQ75' not found",
            execution_recovery.CAT_DEVICE_DISCONNECT,
        ),
        (
            "SessionNotCreatedException: java.lang.IllegalStateException: UiAutomation not connected",
            execution_recovery.CAT_INSTRUMENTATION_CRASH,
        ),
        (
            "UnknownError: Could not proxy command to the remote server. Original error: socket hang up",
            execution_recovery.CAT_APPIUM_SESSION,
        ),
        (
            "SessionNotCreatedException: A new session could not be created",
            execution_recovery.CAT_APPIUM_SESSION,
        ),
        (
            "UiAutomator2ServerLaunchTimeout exceeded",
            execution_recovery.CAT_INFRA_TIMEOUT,
        ),
    ]
    for msg, expected_cat in cases:
        res = execution_recovery.classify_execution_failure(msg, exit_code=1)
        assert res["category"] == expected_cat, f"{msg} -> {res}"
        assert res["is_infrastructure_failure"] is True
        assert res["recoverable"] is True
        assert res["failure_kind"] == "infra"
        assert res["invalidate_figma_locators"] is False


def test_genuine_assertion_failure_is_not_classified_as_infra():
    res = execution_recovery.classify_execution_failure(
        "AssertionError: Expected 'Welcome' to match design text", exit_code=1
    )
    assert res["is_infrastructure_failure"] is False
    assert res["recoverable"] is False
    assert res["failure_kind"] == "assertion"

    calls = 0

    def _fail_assert(_attempt: int):
        nonlocal calls
        calls += 1
        return {"status": "failed", "error": "AssertionError: element label mismatch", "exit_code": 1}

    rec = execution_recovery.run_with_automatic_recovery(
        execute_fn=_fail_assert,
        capture_artifacts_fn=lambda _a, _r: {},
        recover_device_fn=lambda _n: True,
        case_title="Verify Login Title",
        max_recovery_attempts=2,
    )
    assert calls == 1
    assert rec["final_result"] == "failed"


def test_collect_independent_adb_artifacts_skips_uiautomator_dump_by_default(tmp_path: Path):
    invoked: list[list[str]] = []

    def _fake_run(cmd, **_kw):
        invoked.append(list(cmd))
        if "screencap" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"\x89PNG\r\n", stderr=b"")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    execution_recovery.collect_independent_adb_artifacts(
        udid="DEV-01",
        artifact_dir=tmp_path,
        case_id="case-1",
        adb_path="adb",
        runner=_fake_run,
    )
    assert not any("uiautomator" in " ".join(c) for c in invoked)
    assert any("screencap" in c for c in invoked)
    assert any("logcat" in c for c in invoked)


def test_cleanup_device_uiautomation_is_strictly_device_scoped():
    calls: list[list[str]] = []

    def _fake_subproc(cmd, **_kw):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with patch.object(appium_session_manager.subprocess, "run", side_effect=_fake_subproc):
        res = appium_session_manager.cleanup_device_uiautomation("DEV-A", system_port=8205, adb_path="C:\\sdk\\adb.exe")

    assert res["ports_removed"] == [8205]
    assert all("DEV-A" in c for c in calls)
    assert not any("kill-server" in " ".join(c) for c in calls)
    assert any("io.appium.uiautomator2.server" in " ".join(c) for c in calls)
    assert any("tcp:8205" in " ".join(c) for c in calls)


def test_multi_device_slot_isolation():
    mgr = appium_session_manager.DeviceSlotManager()
    s1 = mgr.acquire_slot(udid="DEV-1", run_id="run-1", platform="android")
    s2 = mgr.acquire_slot(udid="DEV-2", run_id="run-2", platform="android")
    assert s1.port != s2.port
    with pytest.raises(appium_session_manager.DeviceBusyError):
        mgr.acquire_slot(udid="DEV-1", run_id="run-3", platform="android")
    mgr.release_slot("DEV-1", "run-1")
    mgr.release_slot("DEV-2", "run-2")


def test_preflight_blocks_when_appium_unavailable_or_device_disconnected():
    raw_pf_down = PreflightResult(
        ok=True,
        checks=[
            HealthCheckItem(name="Appium server", ok=False, detail="Connection refused"),
            HealthCheckItem(name="Android device", ok=False, detail="No devices attached"),
        ],
        devices=[],
    )
    res = reconcile_preflight_result(raw_pf_down, platform="android", appium_url="http://127.0.0.1:4723")
    assert res.ok is False

    smoke_down = run_device_smoke_test(platform="android", device_udid="DEV-X", appium_url="http://127.0.0.1:59999")
    assert smoke_down["ok"] is False
    assert "unreachable" in smoke_down["detail"].lower()


def test_conftest_uses_client_config_and_pytest_ini_registers_markers(tmp_path: Path):
    _write_conftest(tmp_path)
    ini_text = (tmp_path / "pytest.ini").read_text(encoding="utf-8")
    assert "screen_verification:" in ini_text
    assert "functional:" in ini_text
    conftest_text = (tmp_path / "conftest.py").read_text(encoding="utf-8")
    assert "AppiumConnection" in conftest_text
    assert "ClientConfig" in conftest_text
    assert "_cleanup_android_uiautomation" in conftest_text

    # Confirm ClientConfig usage emits zero deprecation warnings
    from appium.webdriver.appium_connection import AppiumConnection
    from selenium.webdriver.remote.client_config import ClientConfig

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        conn = AppiumConnection(client_config=ClientConfig(remote_server_addr="http://127.0.0.1:4723"))
        assert conn is not None
    assert not [w for w in caught if "remote_server_addr" in str(w.message)]


def test_dedicated_splash_preserved_and_socket_hangup_propagated(monkeypatch):
    from selenium.common.exceptions import WebDriverException

    ns: dict = {}
    exec(EXTENDED_HELPERS_MODULE, ns)
    monkeypatch.setenv("SKIP_SPLASH_VERIFICATION", "true")

    drv = Mock(capabilities={"platformName": "Android", "appPackage": "com.demo.app"})
    ns["clean_state_init"] = Mock()
    ns["launch_app"] = Mock()
    ns["assert_screen_loaded"] = Mock()

    # Dedicated splash test keeps its approved objective even when SKIP_SPLASH_VERIFICATION=true
    splash_target_path = [
        {"kind": "clean_state_init"},
        {"kind": "launch"},
        {
            "kind": "sync_target",
            "screen_name": "ON_06A_Splash Screen (Sense)",
            "anchors": [["ID", "launch_splash_logo_sense", "launch_splash_logo_sense"]],
            "is_transient": True,
            "observation_window_s": 7.0,
        },
    ]
    ns["run_navigation_path"](drv, splash_target_path, dedicated_objective=True)
    ns["assert_screen_loaded"].assert_called_once()

    # Transport error (socket hang up / UiAutomation not connected) must raise, not masquerade as missing locator
    bad_drv = Mock(capabilities={"platformName": "Android", "appPackage": "com.demo.app"})
    bad_drv.find_elements.side_effect = WebDriverException("socket hang up")
    with pytest.raises(WebDriverException, match="socket hang up"):
        ns["_probe_any_anchor_visible"](bad_drv, [("ID", "onboarding_step_1_title", "onboarding_step_1_title")])


def _seed_project_with_cases(db_session, tmp_path: Path, count: int = 3) -> tuple[int, list[str]]:
    import uuid
    from app.models import Element, Locator, QAClarification, Screen
    from app.services.navigation_completeness import LAUNCH_SCREEN_QUESTION_KEY
    from app.services.script_generator import generate_script_for_case

    suffix = uuid.uuid4().hex[:6]
    proj = Project(
        name=f"P0 Infra Test App {suffix}",
        slug=f"p0-infra-{suffix}",
        app_package="com.demo.app",
    )
    db_session.add(proj)
    db_session.flush()
    scr = Screen(
        project_id=proj.id,
        screen_code="OB_01",
        name="OB_01_Welcome",
        figma_node_id="1:100",
    )
    db_session.add(scr)
    db_session.flush()
    db_session.add(
        QAClarification(
            project_id=proj.id,
            question_key=LAUNCH_SCREEN_QUESTION_KEY,
            category="navigation",
            question="Launch screen?",
            status="approved",
            answer=str(scr.id),
            answer_meta_json=json.dumps({"to_screen_id": scr.id}),
        )
    )
    case_ids: list[str] = []
    cases_to_gen: list[TestCase] = []
    for i in range(1, count + 1):
        cid = f"AUTO-P0-{i:04d}"
        case_ids.append(cid)
        el = Element(
            project_id=proj.id,
            screen_id=scr.id,
            name=f"Button {i}",
            element_key=f"btn_{i}",
            figma_component_node=f"1:{100 + i}",
        )
        db_session.add(el)
        db_session.flush()
        db_session.add(
            Locator(
                project_id=proj.id,
                screen_id=scr.id,
                case_id=cid,
                platform="android",
                element_key=f"btn_{i}",
                strategy="ID",
                value=f"btn_{i}",
                verification_status="verified",
                source="figma_extract",
                provenance_status="figma_authoritative",
                figma_screen_node_id="1:100",
                figma_element_node_id=f"1:{100 + i}",
            )
        )
        tc = TestCase(
            project_id=proj.id,
            screen_id=scr.id,
            case_id=cid,
            title=f"Tap Button {i} on Welcome",
            module="Onboarding",
            test_type="Functional",
            steps=f"1. Initialize clean app state and launch app\n2. Tap Button {i} ('btn_{i}')",
            expected_result=f"Button {i} responds cleanly",
            approval_status="approved",
            automation_tag="automatable",
            sequence_index=i,
            test_data=json.dumps(
                {
                    "category": "functional",
                    "required_locator_keys": [f"btn_{i}"],
                    "actions": [{"kind": "tap", "locator_key": f"btn_{i}"}],
                    "assertions": [{"kind": "visible", "locator_key": f"btn_{i}"}],
                }
            ),
        )
        db_session.add(tc)
        cases_to_gen.append(tc)
    db_session.commit()
    for tc in cases_to_gen:
        generate_script_for_case(db_session, tc, platform="android")
    db_session.commit()
    return proj.id, case_ids


def test_adapter_bounded_recovery_succeeds_and_fails_honestly(tmp_path: Path):
    with SessionLocal() as db_session:
        pid, case_ids = _seed_project_with_cases(db_session, tmp_path, count=3)

        # 1. Case 1 hits transient socket hang up then recovers cleanly -> all 3 pass
        attempts_case1 = {"n": 0}

        def _recover_then_pass(script_path: Path, junit_path: Path, **_kw):
            if "0001" in script_path.name and attempts_case1["n"] == 0:
                attempts_case1["n"] += 1
                _mk_junit(junit_path, outcome="error", message="Could not proxy command to the remote server. socket hang up")
                return 1, "", ""
            _mk_junit(junit_path, outcome="passed", testcase_name=script_path.stem)
            return 0, "", ""

        res1 = start_script_adapter_execution(
            db_session,
            project_id=pid,
            platform="android",
            case_ids=case_ids,
            device_udid="DEV-MOCK",
            app_package="com.demo.app",
            authorize_device=True,
            run_async=False,
            runner=_recover_then_pass,
        )
        ex1 = db_session.query(Execution).filter(Execution.run_id == res1["run_id"]).one()
        assert res1["plan"]["blocked"] == [], res1["plan"]["blocked"]
        assert ex1.passed == 3
        assert ex1.failed == 0
        assert ex1.error_infra == 0

        # 2. Persistent device disconnect -> case 1 classified error (infra), remaining 2 marked not_executed (0 failed!)
        def _persistent_disconnect(script_path: Path, junit_path: Path, **_kw):
            _mk_junit(junit_path, outcome="error", message="adb.exe: device 'DEV-MOCK' not found")
            return 1, "", ""

        res2 = start_script_adapter_execution(
            db_session,
            project_id=pid,
            platform="android",
            case_ids=case_ids,
            device_udid="DEV-MOCK",
            app_package="com.demo.app",
            authorize_device=True,
            run_async=False,
            runner=_persistent_disconnect,
        )
        ex2 = db_session.query(Execution).filter(Execution.run_id == res2["run_id"]).one()
        assert ex2.passed == 0
        assert ex2.failed == 0
        assert ex2.error_infra == 1
        assert ex2.status == "failed"

        rows2 = {
            r.case_id: r
            for r in db_session.query(ExecutionResult).filter(ExecutionResult.execution_id == ex2.id).all()
        }
        assert rows2[case_ids[0]].status == "error"
        assert rows2[case_ids[0]].failure_kind == "infra"
        assert rows2[case_ids[1]].status == "not_executed"
        assert rows2[case_ids[2]].status == "not_executed"

        # Reports distinguish Product Pass Rate = Not Available and record Infra + Not Executed accurately
        html_txt = Path(ex2.report_html).read_text(encoding="utf-8")
        assert "Not Available" in html_txt
        assert "0/0/0/0/1/2" in html_txt
        junit_root = ET.parse(ex2.report_junit).getroot()
        assert junit_root.attrib["errors"] == "1"
        assert junit_root.attrib["failures"] == "0"
        wb = load_workbook(ex2.report_excel)
        summary_rows = dict(wb["Execution Summary"].iter_rows(values_only=True))
        assert summary_rows["Infrastructure Errors"] == 1
        assert summary_rows["Not Executed"] == 2
        assert summary_rows["Product Pass Rate % (completed valid checks)"] == "Not Available"


def test_reconcile_historical_infra_results_fixes_false_failed_counts(tmp_path: Path):
    with SessionLocal() as db_session:
        pid, case_ids = _seed_project_with_cases(db_session, tmp_path, count=2)
        ex = Execution(
            project_id=pid,
            run_id="run-hist-false-fail",
            platform="android",
            status="completed",
            total=2,
            passed=0,
            failed=1,
            blocked=0,
            skipped=1,
            error_infra=0,
        )
        db_session.add(ex)
        db_session.flush()
        db_session.add(
            ExecutionResult(
                project_id=pid,
                execution_id=ex.id,
                case_id=case_ids[0],
                status="failed",
                failure_kind="infra",
                message="adb.exe: device 'ZA222RFQ75' not found",
            )
        )
        db_session.add(
            ExecutionResult(
                project_id=pid,
                execution_id=ex.id,
                case_id=case_ids[1],
                status="skipped",
                failure_kind="skipped",
                message="Skipped",
            )
        )
        db_session.commit()

        rec = reconcile_historical_infra_results(db_session, project_id=pid, run_id=ex.run_id)
        assert rec["updated_rows"] == 1
        db_session.refresh(ex)
        assert ex.failed == 0
        assert ex.error_infra == 1
        assert ex.skipped == 1


def test_cancel_active_adapter_run_marks_remaining_skipped(tmp_path: Path):
    with SessionLocal() as db_session:
        pid, case_ids = _seed_project_with_cases(db_session, tmp_path, count=2)
        ex = Execution(project_id=pid, run_id="run-cancel-test", platform="android", status="running", total=2)
        db_session.add(ex)
        db_session.flush()
        for cid in case_ids:
            db_session.add(ExecutionResult(project_id=pid, execution_id=ex.id, case_id=cid, status="pending"))
        db_session.commit()

        cancel_active_adapter_run("run-cancel-test", db=db_session)
        db_session.refresh(ex)
        assert ex.status == "cancelled"
        assert ex.skipped == 2
