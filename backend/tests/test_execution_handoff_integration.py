"""End-to-end regression tests for Test Cases -> Scripts -> Unified Automation Execution integration.

Zero physical devices, zero Appium sessions, zero live Figma calls, zero AI tokens.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.models import Element, GeneratedScript, NavFlow, Screen, TestCase
from tests.conftest import login_test_client
from app.services.figma_locator_sync import sync_locators_strict_from_figma
from app.services.navigation_completeness import apply_nav_path_rule
from app.services.projects import create_project, project_counts
from app.services.script_execution_adapter import (
    get_adapter_progress,
    get_script_metrics_summary,
    prepare_execution_handoff,
    resolve_execution_app_config,
    start_unified_execution,
)
from app.services.script_generator import (
    cleanup_stale_and_duplicate_scripts,
    generate_script_for_case,
)
from app.services.test_case_locator_mapper import remap_project_test_case_locators
from app.services.test_case_sequence import apply_sequence_rule


def _seed_project_with_cases(db, *, name: str, app_package: str | None = None, bundle_id: str | None = None):
    proj = create_project(
        db,
        name=f"{name}-{uuid.uuid4().hex[:6]}",
        app_package=app_package,
        bundle_id=bundle_id,
        activate=True,
    )
    pid = proj.id
    s_splash = Screen(project_id=pid, screen_code="ON_06A", figma_node_id="1:1", name="ON_06A · Splash screen")
    s_ob1 = Screen(project_id=pid, screen_code="ON_06B", figma_node_id="1:2", name="ON_06B · Welcome to Sprocket Sense")
    s_signup = Screen(project_id=pid, screen_code="ON_02B", figma_node_id="1:3", name="ON_02B · Sign Up Options")
    db.add_all([s_splash, s_ob1, s_signup])
    db.flush()

    db.add_all(
        [
            Element(
                project_id=pid,
                screen_id=s_ob1.id,
                element_key="auth_onboarding_screen",
                name="auth_onboarding_screen",
                type="screen",
                figma_component_node="2:1",
            ),
            Element(
                project_id=pid,
                screen_id=s_ob1.id,
                element_key="auth_onboarding_btn_get_started",
                name="auth_onboarding_btn_get_started",
                type="button",
                expected_copy="Get Started!",
                figma_component_node="2:2",
            ),
            Element(
                project_id=pid,
                screen_id=s_signup.id,
                element_key="auth_signup_options_screen",
                name="auth_signup_options_screen",
                type="screen",
                figma_component_node="2:3",
            ),
        ]
    )
    db.flush()

    sync_locators_strict_from_figma(db, pid, platform="android")
    sync_locators_strict_from_figma(db, pid, platform="ios")

    db.add_all(
        [
            NavFlow(
                project_id=pid,
                flow_key="fsp.splash",
                from_screen_id=s_splash.id,
                to_screen_id=None,
                steps_json=json.dumps({"kind": "flow_starting_point", "name": "Launch"}),
            ),
            NavFlow(
                project_id=pid,
                flow_key="e.splash.ob1",
                from_screen_id=s_splash.id,
                to_screen_id=s_ob1.id,
                steps_json=json.dumps(
                    {
                        "kind": "resolved_edge",
                        "evidence": "figma_reaction",
                        "trigger": {"type": "AFTER_TIMEOUT", "name": "ON_06A · Splash screen"},
                    }
                ),
            ),
            NavFlow(
                project_id=pid,
                flow_key="e.ob1.signup",
                from_screen_id=s_ob1.id,
                to_screen_id=s_signup.id,
                steps_json=json.dumps(
                    {
                        "kind": "resolved_edge",
                        "evidence": "figma_reaction",
                        "trigger": {"type": "ON_CLICK", "name": "Prototype · Get Started!"},
                    }
                ),
            ),
        ]
    )
    db.flush()

    # 1) Automatable Splash auto-transition (sequence #1) — MUST be executable
    tc_splash_auto = TestCase(
        project_id=pid,
        screen_id=s_splash.id,
        case_id="INT-UI-0001",
        module="Splash",
        title="Verify automatic transition from ON_06A · Splash screen to ON_06B",
        test_type="Functional",
        steps="1. Launch app cleanly.\n2. Wait for automatic transition.",
        expected_result="Transitions to ON_06B.",
        approval_status="approved",
        automation_tag="Automatable",
        test_data=json.dumps(
            {
                "actions": [
                    {
                        "kind": "verify_figma_transition",
                        "trigger_type": "AFTER_TIMEOUT",
                        "destination_screen_id": s_ob1.id,
                        "destination_screen_code": s_ob1.screen_code,
                    }
                ]
            }
        ),
    )
    # 2) Manual-only visual Splash check — MUST be excluded from automation execution
    tc_splash_manual = TestCase(
        project_id=pid,
        screen_id=s_splash.id,
        case_id="INT-UI-0002",
        module="Splash",
        title="Verify Splash logo visual branding",
        test_type="UI",
        steps="1. Inspect Splash visual branding.",
        expected_result="Logo renders cleanly.",
        approval_status="approved",
        automation_tag="Manual",
        test_data=json.dumps({"locator_mapping_status": "manual_or_gesture_no_locator_required"}),
    )
    # 3) Onboarding case (alphabetically LAST case_id INT-ZZ-0004, but EARLIER in navigation graph than Sign Up!)
    tc_onb = TestCase(
        project_id=pid,
        screen_id=s_ob1.id,
        case_id="INT-ZZ-0004",
        module="Onboarding",
        title="Verify Onboarding UI elements",
        test_type="UI",
        steps="1. Verify Onboarding elements.",
        expected_result="Onboarding elements visible.",
        approval_status="approved",
        automation_tag="Automatable",
        test_data=json.dumps({"assertions": ["auth_onboarding_screen", "auth_onboarding_btn_get_started"]}),
    )
    # 4) Sign Up Options case (alphabetically EARLIER case_id INT-AA-0003, but LATER in navigation graph!)
    tc_signup = TestCase(
        project_id=pid,
        screen_id=s_signup.id,
        case_id="INT-AA-0003",
        module="Sign Up",
        title="Navigate to ON_02B · Sign Up Options",
        test_type="Navigation",
        steps="1. Tap Get Started to open Sign Up Options.",
        expected_result="Sign Up Options is visible.",
        approval_status="approved",
        automation_tag="Automatable",
        test_data=json.dumps({"assertions": ["auth_signup_options_screen"]}),
    )
    db.add_all([tc_splash_auto, tc_splash_manual, tc_onb, tc_signup])
    db.commit()

    apply_nav_path_rule(db, pid)
    apply_sequence_rule(db, pid)
    remap_project_test_case_locators(db, pid, platform="android")
    # Ensure all seeded cases remain approved after rule enrichment
    for tc in [tc_splash_auto, tc_splash_manual, tc_onb, tc_signup]:
        db.refresh(tc)
        tc.approval_status = "approved"
    # Keep visual-only Splash check marked Manual explicitly
    tc_splash_manual.automation_tag = "Manual"
    td_man = json.loads(tc_splash_manual.test_data or "{}")
    td_man["locator_mapping_status"] = "manual_or_gesture_no_locator_required"
    tc_splash_manual.test_data = json.dumps(td_man)
    db.commit()
    return proj, [tc_splash_auto, tc_splash_manual, tc_onb, tc_signup]


def test_separated_script_counts_and_deduplication():
    db = SessionLocal()
    try:
        proj, cases = _seed_project_with_cases(db, name="IntCounts", app_package="com.example.demo")
        tc_onb = cases[2]

        # Generate Android + iOS for same case -> 1 unique case, 1 Android, 1 iOS, 2 total files
        s_and = generate_script_for_case(db, tc_onb, platform="android")
        s_ios = generate_script_for_case(db, tc_onb, platform="ios")
        assert s_and.id != s_ios.id

        # Regenerate after changing script_kind directly in DB -> must NOT duplicate (project, case, platform)
        s_and.script_kind = "legacy_kind"
        db.commit()
        s_and2 = generate_script_for_case(db, tc_onb, platform="android")
        assert s_and2.id == s_and.id

        # Inject a legacy duplicate script row (different script_kind for same case+platform) -> cleanup removes it
        dup_path = str(Path(s_and.file_path).with_name("test_int_zz_0004_legacy.py"))
        db.add(
            GeneratedScript(
                project_id=proj.id,
                case_id=tc_onb.case_id,
                platform="android",
                script_kind="legacy_duplicate",
                file_path=dup_path,
                content_hash="abc",
                syntax_valid=True,
                syntax_message="OK",
            )
        )
        db.commit()
        cleaned = cleanup_stale_and_duplicate_scripts(db, proj.id)
        assert cleaned["removed_duplicates"] == 1

        counts = project_counts(db, proj.id)
        assert counts["cases_with_scripts"] == 1
        assert counts["scripts"] == 1
        assert counts["android_scripts"] == 1
        assert counts["ios_scripts"] == 1
        assert counts["total_script_files"] == 2

        summary = get_script_metrics_summary(db, proj.id)
        assert summary["unique_cases_with_scripts"] == 1
        assert summary["android_scripts"] == 1
        assert summary["ios_scripts"] == 1
        assert summary["total_script_files"] == 2
        assert summary["manual_only_cases"] == 1
        assert summary["eligible_cases"] == 3
    finally:
        db.close()


def test_prepare_handoff_auto_generates_orders_by_sequence_and_excludes_manual():
    db = SessionLocal()
    try:
        proj, _ = _seed_project_with_cases(db, name="IntHandoff", app_package="com.example.handoff")

        # Full-suite prepare with ZERO scripts generated yet -> auto-generates eligible only
        res_all = prepare_execution_handoff(db, proj.id, scope="all", platform="android", auto_generate_missing=True)
        assert set(res_all["auto_generated_case_ids"]) == {"INT-UI-0001", "INT-ZZ-0004", "INT-AA-0003"}
        # Sequence order MUST follow Figma/DFD navigation order (Splash -> Onboarding -> Sign Up), NOT alphabetical!
        assert res_all["eligible_case_ids"] == ["INT-UI-0001", "INT-ZZ-0004", "INT-AA-0003"]
        # Manual-only case excluded cleanly while automatable gesture/wait case INT-UI-0001 is kept
        assert [m["case_id"] for m in res_all["excluded_manual_cases"]] == ["INT-UI-0002"]
        assert res_all["executable_case_ids"] == ["INT-UI-0001", "INT-ZZ-0004", "INT-AA-0003"]

        # Module-wise handoff
        res_mod = prepare_execution_handoff(
            db, proj.id, scope="module", module="Onboarding", platform="android", auto_generate_missing=True
        )
        assert res_mod["executable_case_ids"] == ["INT-ZZ-0004"]

        # Individual script handoff
        res_one = prepare_execution_handoff(
            db,
            proj.id,
            scope="selected",
            script_ids=res_mod["executable_script_ids"],
            platform="android",
            auto_generate_missing=False,
        )
        assert res_one["executable_case_ids"] == ["INT-ZZ-0004"]
    finally:
        db.close()


def test_app_config_auto_population_and_project_isolation():
    db = SessionLocal()
    try:
        proj_sprocket, _ = _seed_project_with_cases(db, name="ESTClone", app_package=None, bundle_id=None)
        cfg_sprocket = resolve_execution_app_config(db, proj_sprocket, platform="android")
        # Matches Sprocket screen evidence -> auto-populates package + known launch activity
        assert cfg_sprocket["app_package"] == "com.caglobal.hp.sprocket"
        assert cfg_sprocket["app_activity"] == "com.hp.impulse.sprocket.SplashScreen"

        # Unrelated project with NO Sprocket screens and NO package -> must NOT leak Sprocket package!
        proj_other = create_project(db, name=f"UnrelatedBank-{uuid.uuid4().hex[:6]}", activate=False)
        db.add(Screen(project_id=proj_other.id, screen_code="BNK_01", name="Account Balance", figma_node_id="9:1"))
        db.commit()
        cfg_other = resolve_execution_app_config(db, proj_other, platform="android")
        assert cfg_other["app_package"] is None
    finally:
        db.close()


def test_unified_multi_device_execution_and_api_endpoints():
    db = SessionLocal()
    try:
        proj, _ = _seed_project_with_cases(db, name="IntMultiDev", app_package="com.example.multi")

        # Mock pytest runner — ZERO physical devices touched
        invocations: list[tuple[str | None, str]] = []

        def fake_runner(script_path: Path, junit_path: Path, **kwargs):
            invocations.append((kwargs.get("device_udid"), script_path.name))
            junit_path.write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                '<testsuite tests="1"><testcase name="test_ok" time="0.15"/></testsuite>',
                encoding="utf-8",
            )
            return 0, "1 passed", ""

        # Dry preview (authorize_device=False) must NOT start runs
        preview = start_unified_execution(
            db,
            project_id=proj.id,
            platform="android",
            run_all=True,
            device_udids=["dev-a", "dev-b"],
            authorize_device=False,
            run_async=False,
            runner=fake_runner,
        )
        assert preview["started"] is False
        assert preview["requires_device_authorization"] is True
        assert preview["plan"]["executable_count"] == 3
        assert preview["handoff"]["excluded_manual_count"] == 1
        assert preview["target_devices"] == ["dev-a", "dev-b"]
        assert invocations == []

        # Authorized simultaneous multi-device run (with mocked runner)
        started = start_unified_execution(
            db,
            project_id=proj.id,
            platform="android",
            run_all=True,
            device_udids=["dev-a", "dev-b"],
            authorize_device=True,
            run_async=False,
            runner=fake_runner,
        )
        assert started["started"] is True
        assert started["batch_id"] is not None
        assert started["device_count"] == 2
        assert len(started["runs"]) == 2
        # Both devices executed all 3 eligible scripts in exact Figma/DFD navigation sequence order
        dev_a_scripts = [name for udid, name in invocations if udid == "dev-a"]
        dev_b_scripts = [name for udid, name in invocations if udid == "dev-b"]
        assert dev_a_scripts == ["test_int_ui_0001.py", "test_int_zz_0004.py", "test_int_aa_0003.py"]
        assert dev_b_scripts == dev_a_scripts

        # Live logs & progress populated + reports generated for each run
        for r in started["runs"]:
            prog = get_adapter_progress(r["run_id"])
            assert prog is not None
            assert prog["status"] == "completed"
            assert prog["passed"] == 3
            assert len(prog.get("logs") or []) >= 4
            assert prog.get("report_excel")
            assert prog.get("report_html")

        # Authenticated HTTP API smoke check for new endpoints
        client = TestClient(app)
        login_test_client(client)
        pid = proj.id
        r_sum = client.get(f"/api/scripts/summary?project_id={pid}")
        assert r_sum.status_code == 200
        assert r_sum.json()["unique_cases_with_scripts"] == 3
        r_plat = client.get(f"/api/scripts/summary?project_id={pid}&platform=android")
        assert r_plat.status_code == 200
        readiness = r_plat.json().get("readiness") or {}
        assert readiness.get("total") == 3
        assert readiness.get("platform") == "android"

        r_cfg = client.get(f"/api/execution/app-config?project_id={pid}&platform=android")
        assert r_cfg.status_code == 200
        assert r_cfg.json()["app_package"] == "com.example.multi"

        r_prep = client.post(
            f"/api/execution/prepare?project_id={pid}",
            json={"scope": "module", "module": "Sign Up", "platform": "android"},
        )
        assert r_prep.status_code == 200
        assert r_prep.json()["executable_case_ids"] == ["INT-AA-0003"]

        r_scripts = client.get(f"/api/scripts?project_id={pid}&platform=android")
        assert r_scripts.status_code == 200
        script_ids_in_order = [s["case_id"] for s in r_scripts.json()]
        assert script_ids_in_order == ["INT-UI-0001", "INT-ZZ-0004", "INT-AA-0003"]
    finally:
        db.close()
