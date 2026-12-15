"""Batch 4 tests: Semantic Appium script generation, blocked steps, execution adapter & rich reports."""
from __future__ import annotations

import ast
import json
import runpy
from pathlib import Path

from fastapi.testclient import TestClient

from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import Element, Execution, Locator, QAClarification, Screen, TestCase as TestCaseRow
from app.services.navigation_completeness import LAUNCH_SCREEN_QUESTION_KEY
from app.services.projects import create_project
from app.services.script_execution_adapter import retry_failed_execution, start_script_adapter_execution
from app.services.script_generator import _legacy_assertion_bindings, generate_script_for_case, read_script_content, update_script_content
from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def test_legacy_locator_bindings_require_unique_figma_evidence():
    elements = [
        Element(name="Form Field", element_key=key, figma_component_node=node)
        for key, node in [("email", "2:1"), ("password", "2:2")]
    ]
    locators = [
        Locator(element_key=element.element_key, value=element.element_key, strategy="ID",
                figma_element_node_id=element.figma_component_node, source="figma_extract",
                provenance_status="figma_authoritative")
        for element in elements
    ]
    checks = [{"kind": "editable", "figma_element_label": "form_field"}] * 2
    bound, issues = _legacy_assertion_bindings(checks, elements, locators, None)
    assert [v[0].value for v in bound.values()] == ["email", "password"]
    assert not issues
    bound, issues = _legacy_assertion_bindings(checks[:1], elements, locators, None)
    assert not bound and issues[0][0]
    assert "email (2:1)" in issues[0][1] and "password (2:2)" in issues[0][1]
    locators[1].provenance_status = "stale_figma_changed"
    bound, issues = _legacy_assertion_bindings(checks, elements, locators, None)
    assert list(bound) == [0] and issues[1] == (False, "Form Field (Figma node 2:2)")


def _confirm_launch_screen(db, pid: int, screen_id: int) -> None:
    """NAV-PATH-001: QA-approved launch screen so single-screen cases have a complete path."""
    db.add(
        QAClarification(
            project_id=pid,
            question_key=LAUNCH_SCREEN_QUESTION_KEY,
            category="navigation",
            question="Launch screen?",
            status="approved",
            answer=str(screen_id),
            answer_meta_json=json.dumps({"to_screen_id": screen_id}),
        )
    )


def _launch_steps(screen_name: str) -> str:
    return (
        "Navigation:\n1. Initialize clean app state\n2. Launch the application\n"
        f"3. Wait for and verify '{screen_name}' is displayed"
    )


def _fake_junit_runner_factory(outcomes: dict[str, str]):
    def _runner(script_path: Path, junit_path: Path, **kwargs):
        name = script_path.stem
        outcome = outcomes.get(name, "passed")
        if outcome == "failed":
            xml = (
                "<testsuite tests='1' failures='1'>"
                f"<testcase classname='android' name='{name}' time='0.42'>"
                "<failure message='Expected error toast not visible'>AssertionError</failure>"
                "</testcase></testsuite>"
            )
            junit_path.write_text(xml, encoding="utf-8")
            return 1, "FAILED", ""
        xml = f"<testsuite tests='1' failures='0'><testcase classname='android' name='{name}' time='0.25'/></testsuite>"
        junit_path.write_text(xml, encoding="utf-8")
        return 0, "PASSED", ""

    return _runner


def test_semantic_script_generation_and_blocked_detection(monkeypatch) -> None:
    with SessionLocal() as db:
        project = create_project(db, name="Batch4 Scripts", activate=True)
        pid = project.id
        screen = Screen(project_id=pid, screen_code="S_LOGIN", figma_node_id="1:1", name="Login")
        db.add(screen)
        db.flush()
        _confirm_launch_screen(db, pid, screen.id)

        # Verified locators with runtime verification evidence for functional login case
        from app.models import LocatorEvidence

        loc_email = Locator(
            project_id=pid,
            case_id="AUTO-UI-0001",
            screen_id=screen.id,
            element_key="tid:email_input",
            platform="android",
            strategy="ACCESSIBILITY_ID",
            value="tid:email_input",
            verification_status="verified",
            source="figma_extract",
            figma_screen_node_id="1:1",
            figma_element_node_id="1:10",
            provenance_status="figma_authoritative",
        )
        loc_btn = Locator(
            project_id=pid,
            case_id="AUTO-UI-0001",
            screen_id=screen.id,
            element_key="tid:login_btn",
            platform="android",
            strategy="ACCESSIBILITY_ID",
            value="tid:login_btn",
            verification_status="verified",
            source="figma_extract",
            figma_screen_node_id="1:1",
            figma_element_node_id="1:11",
            provenance_status="figma_authoritative",
        )
        db.add_all([loc_email, loc_btn])
        db.flush()
        db.add_all(
            [
                LocatorEvidence(
                    project_id=pid,
                    locator_id=loc_email.id,
                    kind="runtime_verify",
                    result="verified",
                    device_udid="MOCK-UDID-01",
                ),
                LocatorEvidence(
                    project_id=pid,
                    locator_id=loc_btn.id,
                    kind="runtime_verify",
                    result="verified",
                    device_udid="MOCK-UDID-01",
                ),
            ]
        )

        tc_ok = TestCaseRow(
            project_id=pid,
            case_id="AUTO-UI-0001",
            module="Auth",
            screen_id=screen.id,
            title="Login with valid email",
            test_type="Functional",
            steps=_launch_steps("Login"),
            expected_result="Login button enabled and submission succeeds",
            test_data=json.dumps(
                {
                    "category": "functional",
                    "required_locator_keys": ["tid:email_input", "tid:login_btn"],
                    "actions": [
                        {"kind": "type", "locator_key": "tid:email_input", "sample": "qa@example.com"},
                        {"kind": "tap", "locator_key": "tid:login_btn"},
                    ],
                    "assertions": [
                        {"kind": "enabled", "locator_key": "tid:login_btn"},
                    ],
                }
            ),
        )
        tc_blocked = TestCaseRow(
            project_id=pid,
            case_id="AUTO-UI-0002",
            module="Hardware",
            screen_id=screen.id,
            title="Pair physical printer via bluetooth",
            test_type="Functional",
            steps="1. Connect physical printer via bluetooth pair\n2. Flash firmware",
            expected_result="Printer paired",
        )
        db.add_all([tc_ok, tc_blocked])
        db.commit()

        s_ok = generate_script_for_case(db, tc_ok, platform="android")
        code_ok = read_script_content(s_ok)
        assert s_ok.syntax_valid is True
        assert "enter_text(driver, 'ACCESSIBILITY_ID', 'tid:email_input', 'qa@example.com'" in code_ok
        assert "tap(driver, 'ACCESSIBILITY_ID', 'tid:login_btn'" in code_ok
        assert "assert_enabled(driver, 'ACCESSIBILITY_ID', 'tid:login_btn'" in code_ok
        assert "onboarding_title_txt" not in code_ok
        assert compute_script_readiness(db, s_ok) == ScriptReadinessStatus.READY_FOR_EXECUTION
        from unittest.mock import Mock

        import pytest

        monkeypatch.syspath_prepend(str(Path(s_ok.file_path).parent.parent))
        module = runpy.run_path(s_ok.file_path)
        helpers = module["run_navigation_path"].__globals__
        driver = Mock(capabilities={"platformName": "Android", "appPackage": "com.example.test"})
        visible_element = Mock()
        driver.find_elements = Mock(return_value=[])
        monkeypatch.setitem(helpers, "wait_visible", Mock(return_value=visible_element))
        monkeypatch.setitem(helpers, "wait_gone", Mock(return_value=True))
        monkeypatch.setenv("MAP_PRE_SESSION_CLEAN_STATE", "1")
        # Use a real driver attribute so the generated helper can verify reset-state consumption.
        driver._map_pre_clean_consumed = False
        module["test_auto_ui_0001"](driver)
        visible_element.send_keys.assert_called_once_with("qa@example.com")
        visible_element.click.assert_called_once()
        visible_element.is_enabled.return_value = False
        with pytest.raises(AssertionError, match="not enabled"):
            module["test_auto_ui_0001"](driver)
        manually_edited = code_ok + "\n# QA-maintained note\n"
        update_script_content(db, s_ok, manually_edited)
        assert read_script_content(generate_script_for_case(db, tc_ok, platform="android")) == manually_edited
        current_path = Path(s_ok.file_path)
        revisions = current_path.parent.parent / ".revisions" / current_path.stem
        assert any(path.read_text(encoding="utf-8") == code_ok for path in revisions.glob("*.py"))

        s_blk = generate_script_for_case(db, tc_blocked, platform="android")
        sem_blk = json.loads(s_blk.semantic_json or "{}")
        assert sem_blk["blocked"] is True
        assert len(sem_blk["unsupported_steps"]) >= 1
        assert compute_script_readiness(db, s_blk) == ScriptReadinessStatus.BLOCKED
        blocked_module = ast.parse(read_script_content(s_blk))
        blocked_test = next(node for node in blocked_module.body if isinstance(node, ast.FunctionDef))
        assert blocked_test.args.args == []
        with pytest.raises(pytest.skip.Exception, match="Blocked"):
            runpy.run_path(s_blk.file_path)[blocked_test.name]()


def test_execution_adapter_auth_gate_apk_upload_run_reports_and_retry() -> None:
    client = TestClient(create_app())
    login_test_client(client)

    with SessionLocal() as db:
        project = create_project(db, name="Batch4 Adapter", activate=True)
        pid = project.id
        screen = Screen(project_id=pid, screen_code="S_HOME", figma_node_id="2:1", name="Home")
        db.add(screen)
        db.flush()
        _confirm_launch_screen(db, pid, screen.id)
        from app.models import LocatorEvidence

        loc_home = Locator(
            project_id=pid,
            case_id="AUTO-UI-0101",
            screen_id=screen.id,
            element_key="tid:home_btn",
            platform="android",
            strategy="ACCESSIBILITY_ID",
            value="tid:home_btn",
            verification_status="verified",
            source="figma_extract",
            figma_screen_node_id="2:1",
            figma_element_node_id="2:10",
            provenance_status="figma_authoritative",
        )
        db.add(loc_home)
        db.flush()
        db.add(
            LocatorEvidence(
                project_id=pid,
                locator_id=loc_home.id,
                kind="runtime_verify",
                result="verified",
                device_udid="MOCK-UDID-01",
            )
        )
        tc1 = TestCaseRow(
            project_id=pid,
            case_id="AUTO-UI-0101",
            module="Home",
            screen_id=screen.id,
            title="Tap home button",
            test_type="Functional",
            steps=_launch_steps("Home"),
            test_data=json.dumps(
                {
                    "category": "functional",
                    "required_locator_keys": ["tid:home_btn"],
                    "actions": [{"kind": "tap", "locator_key": "tid:home_btn"}],
                    "assertions": [{"kind": "visible", "locator_key": "tid:home_btn"}],
                }
            ),
        )
        db.add(tc1)
        db.commit()
        generate_script_for_case(db, tc1, platform="android")

    # 1. APK upload via API (valid ZIP archive containing AndroidManifest.xml per apk_inventory)
    import io
    import zipfile

    apk_buf = io.BytesIO()
    with zipfile.ZipFile(apk_buf, "w") as zf:
        zf.writestr("AndroidManifest.xml", b"manifest-binary-placeholder")
        zf.writestr("classes.dex", b"dex-placeholder")
    r_up = client.post(
        "/api/execution/apps/upload",
        params={"project_id": pid},
        files={"file": ("demo-build-v1.apk", apk_buf.getvalue(), "application/vnd.android.package-archive")},
    )
    assert r_up.status_code == 200, r_up.text
    apk_path = r_up.json()["path"]
    assert Path(apk_path).is_file()

    r_apps = client.get("/api/execution/apps", params={"project_id": pid})
    assert r_apps.status_code == 200 and r_apps.json()["total"] >= 1

    # 2. Adapter refuses to launch without authorize_device=True
    r_gate = client.post(
        "/api/execution/scripts/start",
        params={"project_id": pid},
        json={"platform": "android", "case_ids": ["AUTO-UI-0101"], "authorize_device": False},
    )
    assert r_gate.status_code == 200, r_gate.text
    assert r_gate.json()["started"] is False
    assert r_gate.json()["requires_device_authorization"] is True

    # 3. Run adapter synchronously with mocked pytest runner (no real device session)
    with SessionLocal() as db:
        res = start_script_adapter_execution(
            db,
            project_id=pid,
            platform="android",
            case_ids=["AUTO-UI-0101"],
            device_udid="MOCK-UDID-01",
            app_package="com.demo.app",
            app_build_path=apk_path,
            authorize_device=True,
            run_async=False,
            runner=_fake_junit_runner_factory({"test_auto_ui_0101": "failed"}),
        )
        assert res["started"] is True
        run_id = res["run_id"]
        ex = db.query(Execution).filter(Execution.run_id == run_id).one()
        assert ex.status == "completed"
        assert ex.failed == 1
        assert ex.execution_mode == "generated_script_adapter"
        assert ex.app_build_path == apk_path
        assert ex.report_html and Path(ex.report_html).is_file()
        assert ex.report_excel and Path(ex.report_excel).is_file()
        html_text = Path(ex.report_html).read_text(encoding="utf-8")
        assert "generated_script_adapter" in html_text
        assert "demo-build-v1.apk" in html_text

        # 4. Retry failed case with passing runner
        retry = retry_failed_execution(
            db,
            project_id=pid,
            run_id=run_id,
            authorize_device=True,
            run_async=False,
            runner=_fake_junit_runner_factory({"test_auto_ui_0101": "passed"}),
        )
        assert retry["started"] is True
        ex2 = db.query(Execution).filter(Execution.run_id == retry["run_id"]).one()
        assert ex2.passed == 1
        assert ex2.retry_of_run_id == run_id

    # Verify HTML & Excel download endpoints
    r_html = client.get(f"/api/execution/{run_id}/report/html", params={"project_id": pid})
    assert r_html.status_code == 200
    r_xlsx = client.get(f"/api/execution/{run_id}/report/excel", params={"project_id": pid})
    assert r_xlsx.status_code == 200
