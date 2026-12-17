"""Targeted P0 framework regressions for platform independence, runtime failures, popup, splash, fixtures, prerequisites, and reporting."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from app.models import Element, Execution, ExecutionResult, Locator, NavFlow, QAClarification, Screen, TestCase
from app.services.execution_recovery import CAT_LOCATOR_NOT_FOUND, CAT_NAVIGATION_FAILURE, classify_execution_failure
from app.services.fixture_resolver import (
    preflight_script_fixtures,
    redact_fixture_values,
    resolve_fixture_values,
)
from app.services.navigation_completeness import (
    STATUS_NOT_APPLICABLE,
    apply_nav_path_rule,
    build_nav_path_context,
    validate_case,
)
from app.services.projects import create_project
from app.services.reports import _classify_run_metrics, generate_all_reports
from app.services.script_execution_adapter import (
    _default_pytest_runner,
    _parse_junit_case,
    prepare_execution_handoff,
    resolve_execution_app_config,
    start_script_adapter_execution,
    validate_script_run_plan,
)
from app.services.script_generator import generate_script_for_case, generate_scripts
from app.services.script_helpers_v2 import EXTENDED_HELPERS_MODULE
from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness
from app.services.test_generator import build_independent_scenario_candidates, generate_candidates
from app.services.universal_tc_rules import input_test_data_profile
from app.database import SessionLocal


def _load_helpers_ns():
    ns: dict = {}
    exec(compile(EXTENDED_HELPERS_MODULE, "support/helpers.py", "exec"), ns)
    return ns


def _seed_auth_project(db, *, include_ios_only: bool = True, include_uncontrolled: bool = True):
    proj = create_project(
        db,
        name=f"FrameworkTest_{id(db)}",
        app_package="com.example.app",
        bundle_id="com.example.iosapp",
    )
    splash = Screen(project_id=proj.id, screen_code="ON_06A", figma_node_id="1:1", name="ON_06A_Splash Screen")
    onb1 = Screen(project_id=proj.id, screen_code="ON_06B", figma_node_id="1:2", name="ON_06B_Onboarding Step 1")
    login = Screen(project_id=proj.id, screen_code="ON_03C", figma_node_id="1:3", name="ON_03C_Log In with Email")
    login_err = Screen(project_id=proj.id, screen_code="ON_05D", figma_node_id="1:7", name="ON_05D_Log In - Error Toast")
    home = Screen(project_id=proj.id, screen_code="CR_01A", figma_node_id="1:4", name="CR_01A_Home - Logged In")
    db.add_all([splash, onb1, login, login_err, home])
    screens_to_add = [splash, onb1, login, login_err, home]
    ios_only = None
    uncontrolled = None
    if include_ios_only:
        ios_only = Screen(project_id=proj.id, screen_code="ON_02A", figma_node_id="1:5", name="ON_02A_Sign Up Options (iOS)")
        screens_to_add.append(ios_only)
        db.add(ios_only)
    if include_uncontrolled:
        uncontrolled = Screen(project_id=proj.id, screen_code="ON_05G", figma_node_id="1:6", name="ON_05G_Log In - Error Toast")
        screens_to_add.append(uncontrolled)
        db.add(uncontrolled)
    db.flush()

    def _add_el_loc(scr, key, val, etype="text", copy="", plat="android", node="n1"):
        el = db.query(Element).filter_by(project_id=proj.id, screen_id=scr.id, element_key=key).first()
        if el is None:
            el = Element(
                project_id=proj.id,
                screen_id=scr.id,
                name=key,
                element_key=key,
                type=etype,
                expected_copy=copy,
                figma_component_node=node,
            )
            db.add(el)
            db.flush()
        loc = Locator(
            project_id=proj.id,
            screen_id=scr.id,
            element_key=key,
            platform=plat,
            strategy="ID" if plat == "android" else "ACCESSIBILITY_ID",
            value=val,
            source="figma_extract",
            verification_status="figma_extracted",
            provenance_status="figma_authoritative",
            figma_element_node_id=node,
            figma_screen_node_id=scr.figma_node_id,
            observed_content=copy or None,
        )
        db.add(loc)
        return el, loc

    for plat in ("android", "ios"):
        _add_el_loc(splash, "launch_splash_logo_sense", "launch_splash_logo_sense", etype="image", plat=plat, node="s1")
        _add_el_loc(onb1, "onboarding_step_1_title", "onboarding_step_1_title", copy="Welcome", plat=plat, node="o1")
        _add_el_loc(onb1, "onboarding_btn_login", "onboarding_btn_login", etype="button", copy="Log In", plat=plat, node="o2")
        _add_el_loc(login, "auth_login_email_title", "auth_login_email_title", copy="Log In with Email", plat=plat, node="l0")
        _add_el_loc(login, "auth_login_input_email", "auth_login_input_email", etype="input", copy="Email", plat=plat, node="l1")
        _add_el_loc(login, "auth_login_input_password", "auth_login_input_password", etype="input", copy="Password", plat=plat, node="l2")
        _add_el_loc(login, "auth_login_btn_submit", "auth_login_btn_submit", etype="button", copy="Log In", plat=plat, node="l3")
        _add_el_loc(login_err, "auth_login_error_invalid_credentials", "auth_login_error_invalid_credentials", copy="Wrong email and/or password entered", plat=plat, node="l4")
        _add_el_loc(home, "home_screen", "home_screen", etype="container", plat=plat, node="h0")
        _add_el_loc(home, "home_sprocket_ai_title", "home_sprocket_ai_title", copy="Sprocket AI", plat=plat, node="h1")

    if ios_only is not None:
        _add_el_loc(ios_only, "auth_signup_btn_apple", "auth_signup_btn_apple", etype="button", copy="Sign up with Apple", plat="ios", node="i1")

    if uncontrolled is not None:
        _add_el_loc(uncontrolled, "auth_login_email_title", "auth_login_email_title", copy="Log In with Email", plat="android", node="u1")
        _add_el_loc(uncontrolled, "auth_login_error_submit_toast", "auth_login_error_submit_toast", copy="Something went wrong.", plat="android", node="u2")

    # Flows: Splash (start) -> Onb1 -> Login -> Home; Login -> Uncontrolled ('Other log in failure'); Onb1 -> iOS-only (iOS)
    db.add_all([
        NavFlow(
            project_id=proj.id,
            flow_key="f_entry",
            from_screen_id=splash.id,
            to_screen_id=splash.id,
            steps_json=json.dumps({"kind": "flow_starting_point"}),
        ),
        NavFlow(
            project_id=proj.id,
            flow_key="f_start",
            from_screen_id=splash.id,
            to_screen_id=onb1.id,
            steps_json=json.dumps({
                "evidence": "approved_dfd",
                "flow_starting_point": True,
                "trigger": {"type": "AFTER_TIMEOUT", "timeout": 2000, "name": "Splash completes"},
            }),
        ),
        NavFlow(
            project_id=proj.id,
            flow_key="f_onb_login",
            from_screen_id=onb1.id,
            to_screen_id=login.id,
            steps_json=json.dumps({
                "evidence": "approved_dfd",
                "trigger": {"type": "ON_CLICK", "locatorId": "onboarding_btn_login", "name": "Log In"},
            }),
        ),
        NavFlow(
            project_id=proj.id,
            flow_key="f_login_home",
            from_screen_id=login.id,
            to_screen_id=home.id,
            steps_json=json.dumps({
                "evidence": "approved_dfd",
                "dfd_semantic_role": "state_change",
                "trigger": {"type": "STATE_CHANGE", "name": "Log In succeeds"},
            }),
        ),
    ])
    if ios_only is not None:
        db.add(
            NavFlow(
                project_id=proj.id,
                flow_key="f_onb_ios",
                from_screen_id=onb1.id,
                to_screen_id=ios_only.id,
                steps_json=json.dumps({
                    "evidence": "approved_dfd",
                    "platform": "ios",
                    "trigger": {"type": "ON_CLICK", "locatorId": "onboarding_btn_login", "name": "Log In"},
                }),
            )
        )
    if uncontrolled is not None:
        db.add(
            NavFlow(
                project_id=proj.id,
                flow_key="f_login_other_err",
                from_screen_id=login.id,
                to_screen_id=uncontrolled.id,
                steps_json=json.dumps({
                    "evidence": "approved_dfd",
                    "dfd_semantic_role": "validation_outcome",
                    "trigger": {"type": "VALIDATION_OUTCOME", "name": "Other log in failure"},
                }),
            )
        )
    db.commit()
    return proj, {"splash": splash, "onb1": onb1, "login": login, "home": home, "ios_only": ios_only, "uncontrolled": uncontrolled}


def test_platform_independence_and_platform_mismatch_skipping():
    """1 & 2: Android/iOS generation independence + PLATFORM_MISMATCH never marked Blocked."""
    with SessionLocal() as db:
        proj, scr = _seed_auth_project(db)
        # Generate test cases independently with 0 connected devices / 0 Appium
        built = generate_candidates(db, proj.id, categories=["ui"])
        titles = [c["title"] for c in built["candidates"]]
        assert any("ON_02A" in t for t in titles), "iOS-only UI candidate must generate even with android locators absent"

        tc_login = TestCase(
            project_id=proj.id,
            case_id="AUTO-PLAT-001",
            screen_id=scr["login"].id,
            module="Auth",
            title="Verify Login screen elements",
            test_type="Functional",
            approval_status="approved",
            steps="1. Init\n2. Launch",
            expected_result="Loaded",
            test_data=json.dumps({"category": "functional", "assertions": [{"kind": "visible", "locator_key": "auth_login_email_title"}]}),
        )
        tc_ios = TestCase(
            project_id=proj.id,
            case_id="AUTO-PLAT-002",
            screen_id=scr["ios_only"].id,
            module="Auth",
            title="Verify iOS-only Sign Up Options",
            test_type="UI Verification",
            approval_status="approved",
            steps="1. Init\n2. Launch",
            expected_result="Loaded",
            test_data=json.dumps({"category": "ui", "assertions": [{"kind": "visible", "locator_key": "auth_signup_btn_apple"}]}),
        )
        db.add_all([tc_login, tc_ios])
        db.commit()

        apply_nav_path_rule(db, proj.id, platform="android", correct=True, create_clarifications=False)
        apply_nav_path_rule(db, proj.id, platform="ios", correct=True, create_clarifications=False)

        s_and_cross = generate_script_for_case(db, tc_login, platform="android")
        s_ios_cross = generate_script_for_case(db, tc_login, platform="ios")
        s_and_iosonly = generate_script_for_case(db, tc_ios, platform="android")
        s_ios_iosonly = generate_script_for_case(db, tc_ios, platform="ios")

        assert compute_script_readiness(db, s_and_cross) == ScriptReadinessStatus.READY_FOR_EXECUTION
        assert compute_script_readiness(db, s_ios_cross) == ScriptReadinessStatus.READY_FOR_EXECUTION
        assert compute_script_readiness(db, s_and_iosonly) == ScriptReadinessStatus.NOT_APPLICABLE
        assert compute_script_readiness(db, s_ios_iosonly) == ScriptReadinessStatus.READY_FOR_EXECUTION

        plan_and = validate_script_run_plan(db, proj.id, platform="android", case_ids=["AUTO-PLAT-001", "AUTO-PLAT-002"])
        assert [x["case_id"] for x in plan_and["executable"]] == ["AUTO-PLAT-001"]
        assert plan_and["blocked_count"] == 0
        assert [x["case_id"] for x in plan_and["platform_mismatched"]] == ["AUTO-PLAT-002"]
        assert "PLATFORM_MISMATCH" in plan_and["platform_mismatched"][0]["reason"]

        handoff = prepare_execution_handoff(db, proj.id, scope="selected", platform="android", case_ids=["AUTO-PLAT-001", "AUTO-PLAT-002"])
        assert handoff["platform_mismatch_case_ids"] == ["AUTO-PLAT-002"]

        def _fake_runner(script_path, junit_path, **kwargs):
            junit_path.write_text("<testsuite><testcase name='ok' time='0.1'/></testsuite>", encoding="utf-8")
            return 0, "ok", ""

        res = start_script_adapter_execution(
            db,
            project_id=proj.id,
            platform="android",
            case_ids=["AUTO-PLAT-001", "AUTO-PLAT-002"],
            authorize_device=True,
            run_async=False,
            runner=_fake_runner,
        )
        ex = db.get(Execution, res["execution_id"])
        assert ex.passed == 1 and ex.blocked == 0 and ex.skipped == 1
        er_ios = db.query(ExecutionResult).filter_by(execution_id=ex.id, case_id="AUTO-PLAT-002").one()
        assert er_ios.status == "skipped"
        assert er_ios.failure_kind == "platform_mismatch"
        assert "PLATFORM_MISMATCH" in (er_ios.message or "")


def test_home_permission_popup_and_non_sole_home_anchor():
    """3: Verified OS permission popup handled cleanly; arbitrary dialogs untouched; Home arrival works without home_screen."""
    ns = _load_helpers_ns()

    class FakeEl:
        def __init__(self, *, displayed=True, pkg="", text="", clickable="true", enabled=True):
            self._displayed = displayed
            self._pkg = pkg
            self.text = text
            self._clickable = clickable
            self._enabled = enabled
            self.clicked = False

        def is_displayed(self):
            return self._displayed

        def is_enabled(self):
            return self._enabled

        def get_attribute(self, name):
            if name == "package":
                return self._pkg
            if name == "clickable":
                return self._clickable
            return ""

        def click(self):
            self.clicked = True

    class FakeDriver:
        def __init__(self, *, with_os_popup=True, with_arbitrary_popup=False):
            self.capabilities = {"platformName": "Android"}
            self.current_package = "com.google.android.permissioncontroller" if with_os_popup else "com.caglobal.hp.sprocket"
            self.popup_open = with_os_popup
            self.arbitrary_open = with_arbitrary_popup
            self.allow_btn = FakeEl(pkg="com.google.android.permissioncontroller", text="Allow")
            self.arb_btn = FakeEl(pkg="com.caglobal.hp.sprocket", text="Allow")
            self.home_title = FakeEl(pkg="com.caglobal.hp.sprocket", text="Sprocket AI")

        def find_elements(self, by_type, value):
            if value == "com.android.permissioncontroller:id/permission_allow_button":
                if self.popup_open:
                    return [self.allow_btn]
                if self.arbitrary_open:
                    return [self.arb_btn]
                return []
            if value == "com.android.permissioncontroller:id/grant_dialog":
                return [FakeEl(pkg="com.google.android.permissioncontroller")] if (self.popup_open and not self.allow_btn.clicked) else []
            if value == "home_sprocket_ai_title" and (not self.popup_open or self.allow_btn.clicked):
                self.popup_open = False
                return [self.home_title]
            return []

        def update_settings(self, *_a, **_kw):
            pass

    # Case A: OS permission popup present -> Allow tapped, dismissed, Home anchor establishes arrival without home_screen
    drv1 = FakeDriver(with_os_popup=True)
    ns["assert_screen_loaded"](
        drv1,
        [("ID", "home_screen", "home_screen"), ("ACCESSIBILITY_ID", "home_sprocket_ai_title", "home_sprocket_ai_title")],
        timeout=2.0,
        label="CR_01A",
        handle_os_permissions=True,
    )
    assert drv1.allow_btn.clicked is True

    # Case B: Arbitrary app dialog (package != permissioncontroller) is NEVER accepted
    drv2 = FakeDriver(with_os_popup=False, with_arbitrary_popup=True)
    assert ns["handle_os_permission_dialog_if_present"](drv2, timeout=0.5, allow_permission_handling=True) is False
    assert drv2.arb_btn.clicked is False

    # Case C: Permission-specific objective disables OS auto-allow
    drv3 = FakeDriver(with_os_popup=True)
    assert ns["handle_os_permission_dialog_if_present"](drv3, timeout=0.5, allow_permission_handling=False) is False
    assert drv3.allow_btn.clicked is False

    # Case D: Popup absent -> immediate pass
    drv4 = FakeDriver(with_os_popup=False)
    ns["assert_screen_loaded"](
        drv4,
        [("ID", "home_screen", "home_screen"), ("ACCESSIBILITY_ID", "home_sprocket_ai_title", "home_sprocket_ai_title")],
        timeout=1.0,
        label="CR_01A",
        handle_os_permissions=True,
    )


def test_disabled_button_generation_and_flutter_android_disabled_check():
    """4: Disabled-button oracle suppresses tap(submit) while preserving session health & no-unintended-nav, and recognizes clickable='false'."""
    ns = _load_helpers_ns()

    class DisabledFlutterEl:
        def is_displayed(self):
            return True

        def is_enabled(self):
            return True  # Flutter Semantics sets enabled=true on Android even when onPressed=null

        def get_attribute(self, name):
            if name == "clickable":
                return "false"
            return ""

        def find_elements(self, *_a, **_kw):
            return []

    class EnabledFlutterEl(DisabledFlutterEl):
        def get_attribute(self, name):
            if name == "clickable":
                return "true"
            return ""

    class MockDriver:
        def __init__(self, el):
            self.capabilities = {"platformName": "Android"}
            self.el = el

        def find_element(self, *_a, **_kw):
            return self.el

        def update_settings(self, *_a, **_kw):
            pass

    assert ns["assert_disabled"](MockDriver(DisabledFlutterEl()), "ID", "auth_login_btn_submit", timeout=1.0) is not None
    with pytest.raises(AssertionError):
        ns["assert_disabled"](MockDriver(EnabledFlutterEl()), "ID", "auth_login_btn_submit", timeout=1.0)

    with SessionLocal() as db:
        proj, scr = _seed_auth_project(db, include_ios_only=False, include_uncontrolled=False)
        qa = QAClarification(
            project_id=proj.id,
            question_key="validation:empty_required_field:auth_login",
            category="business_logic",
            question="Empty field behavior?",
            status="approved",
            answer="Log In button (auth_login_btn_submit) stays disabled",
            answer_meta_json=json.dumps({"oracle_kind": "disabled_control", "locator_value": "auth_login_btn_submit"}),
        )
        tc = TestCase(
            project_id=proj.id,
            case_id="AUTO-DIS-001",
            screen_id=scr["login"].id,
            module="Auth",
            title="Verify empty input rejected for 'Password' on ON_03C",
            test_type="Field Validation",
            approval_status="approved",
            steps="1. Init\n2. Launch",
            expected_result="Stays disabled",
            test_data=json.dumps({
                "actions": [
                    {"kind": "input", "locator_key": "auth_login_input_password", "data": {"value": ""}},
                    {"kind": "tap", "locator_key": "auth_login_btn_submit", "label": "Log In"},
                ],
                "assertions": [
                    {"kind": "validation_error_displayed", "locator_key": "auth_login_input_password", "expected_partition": "empty_required_field"},
                    {"kind": "stays_on_screen", "screen_code": "ON_03C"},
                ],
            }),
        )
        db.add_all([qa, tc])
        db.commit()
        apply_nav_path_rule(db, proj.id, platform="android", correct=True, create_clarifications=False)
        script = generate_script_for_case(db, tc, platform="android")
        code = Path(script.file_path).read_text(encoding="utf-8")
        assert "assert_disabled(driver, 'ID', 'auth_login_btn_submit'" in code
        assert "tap(driver, 'ID', 'auth_login_btn_submit'" not in code
        assert "assert getattr(driver, 'session_id', None)" in code
        assert "assert_no_unintended_navigation(" in code


def test_keyboard_obstruction_field_only_vs_submission_semantics():
    """5: Field-only valid cases omit Submit; submission cases populate sibling fields & hide keyboard; valid email avoids '+'."""
    with SessionLocal() as db:
        proj, scr = _seed_auth_project(db, include_ios_only=False, include_uncontrolled=False)
        email_el = db.query(Element).filter_by(project_id=proj.id, screen_id=scr["login"].id, element_key="auth_login_input_email").one()
        prof = input_test_data_profile(email_el)
        assert "+" not in prof["positive"]["value"]

        cands = build_independent_scenario_candidates(
            screen=scr["login"],
            elements=db.query(Element).filter_by(project_id=proj.id, screen_id=scr["login"].id).all(),
            flows=db.query(NavFlow).filter_by(project_id=proj.id).all(),
            screen_by_id={s.id: s for s in scr.values() if s is not None},
            flow=None,
            flow_sequence=1,
            verified_keys=set(),
            next_id_fn=lambda: "AUTO-FV-TMP",
        )
        valid_cands = [c for c in cands if (c.get("metadata") or {}).get("validation_kind") == "valid_input"]
        assert valid_cands and all(not any(a.get("kind") == "tap" for a in c["actions"]) for c in valid_cands)

        # Submission negative case (e.g. QA-1751 invalid credentials) populates missing sibling password & hides keyboard
        qa_inv = QAClarification(
            project_id=proj.id,
            question_key="validation:missing_at_and_domain:auth_login",
            category="business_logic",
            question="Invalid email?",
            status="approved",
            answer="Shows auth_login_error_invalid_credentials ('Wrong email and/or password entered')",
        )
        tc_sub = TestCase(
            project_id=proj.id,
            case_id="AUTO-SUB-001",
            screen_id=scr["login"].id,
            module="Auth",
            title="Verify invalid input rejected for 'Email' on ON_03C",
            test_type="Field Validation",
            approval_status="approved",
            steps="1. Init\n2. Launch",
            expected_result="Error shown",
            test_data=json.dumps({
                "actions": [
                    {"kind": "input", "locator_key": "auth_login_input_email", "data": {"value": "bad-email"}},
                    {"kind": "tap", "locator_key": "auth_login_btn_submit", "label": "Log In"},
                ],
                "assertions": [
                    {"kind": "validation_error_displayed", "locator_key": "auth_login_input_email", "expected_partition": "missing_at_and_domain"},
                    {"kind": "stays_on_screen", "screen_code": "ON_03C"},
                ],
            }),
        )
        db.add_all([qa_inv, tc_sub])
        db.commit()
        apply_nav_path_rule(db, proj.id, platform="android", correct=True, create_clarifications=False)
        script = generate_script_for_case(db, tc_sub, platform="android")
        code = Path(script.file_path).read_text(encoding="utf-8")
        assert "auth_login_input_password" in code
        assert "hide_keyboard(driver)" in code
        assert "tap(driver, 'ID', 'auth_login_btn_submit'" in code


def test_transient_splash_capture_avoids_second_lookup_and_downstream_independent():
    """6: Splash observed once during launch window (no second lookup); downstream nav ignores splash disappearance."""
    ns = _load_helpers_ns()

    class SplashDriver:
        def __init__(self, *, expose_splash: bool, package_qualified_only: bool = False):
            self.capabilities = {
                "platformName": "Android",
                "appPackage": "com.example.app",
                "appActivity": ".Splash",
            }
            self.expose_splash = expose_splash
            self.package_qualified_only = package_qualified_only
            self.calls = 0
            self.activate_calls = 0

        def terminate_app(self, *_a):
            pass

        def execute_script(self, *_a):
            pass

        def activate_app(self, *_a):
            self.activate_calls += 1

        def update_settings(self, *_a):
            pass

        def find_elements(self, _by, value):
            self.calls += 1
            el = SimpleNamespace(is_displayed=lambda: True)
            bare_splash = "launch_splash_logo_sense"
            qual_splash = "com.example.app:id/launch_splash_logo_sense"
            if value in {bare_splash, qual_splash}:
                if self.package_qualified_only and value == bare_splash:
                    return []
                # Visible only on very first polls; disappears immediately after!
                if self.expose_splash and self.calls <= 4:
                    return [el]
                return []
            if value == "onboarding_step_1_title":
                return [el] if self.calls > 4 or not self.expose_splash else []
            return []

    nav_splash = [
        {"kind": "clean_state_init"},
        {"kind": "launch"},
        {
            "kind": "sync_target",
            "screen_name": "ON_06A_Splash Screen",
            "anchors": [("ID", "launch_splash_logo_sense", "launch_splash_logo_sense")],
            "is_transient": True,
            "observation_window_s": 2.0,
            "auto_destination_anchors": [("ID", "onboarding_step_1_title", "onboarding_step_1_title")],
        },
    ]
    drv_ok = SplashDriver(expose_splash=True)
    ns["run_navigation_path"](drv_ok, nav_splash, dedicated_objective=True)
    calls_after_nav = drv_ok.calls
    # Second check uses captured evidence and must pass without issuing extra lookups even after splash disappeared
    assert ns["assert_transient_captured"](drv_ok, "ID", "launch_splash_logo_sense", label="launch_splash_logo_sense") is True
    ns["assert_screen_loaded"](drv_ok, [("ID", "launch_splash_logo_sense", "launch_splash_logo_sense")], label="ON_06A", is_transient=True)
    assert drv_ok.calls == calls_after_nav

    # Native Android splash exposes package-qualified resource-id under disableIdLocatorAutocompletion
    drv_qual = SplashDriver(expose_splash=True, package_qualified_only=True)
    ns["run_navigation_path"](drv_qual, nav_splash, dedicated_objective=True)
    assert ns["assert_transient_captured"](drv_qual, "ID", "launch_splash_logo_sense", label="launch_splash_logo_sense") is True

    # If splash never appeared before downstream appeared, dedicated objective fails honestly
    drv_miss = SplashDriver(expose_splash=False)
    with pytest.raises(AssertionError, match="Transient|splash"):
        ns["run_navigation_path"](drv_miss, nav_splash, dedicated_objective=True)

    # Downstream navigation succeeds without splash visibility
    nav_down = [
        {"kind": "clean_state_init"},
        {"kind": "launch"},
        {"kind": "auto", "source_anchors": [("ID", "launch_splash_logo_sense", "launch_splash_logo_sense")], "destination_anchors": [("ID", "onboarding_step_1_title", "onboarding_step_1_title")], "observation_window_s": 2.0},
        {"kind": "sync_target", "screen_name": "ON_06B", "anchors": [("ID", "onboarding_step_1_title", "onboarding_step_1_title")], "is_transient": False},
    ]
    ns["run_navigation_path"](SplashDriver(expose_splash=False), nav_down)


def test_fixture_preflight_resolution_and_redaction(tmp_path: Path):
    """7: Reusable fixture preflight lists ALL missing dependencies and never exposes secrets."""
    s1 = tmp_path / "test_a.py"
    s2 = tmp_path / "test_b.py"
    s1.write_text("import os\na = os.getenv('FIXTURE_EXISTING_EMAIL')\nb = os.getenv('FIXTURE_VALID_PASSWORD')\n", encoding="utf-8")
    s2.write_text("import os\nc = os.getenv('FIXTURE_UNREGISTERED_EMAIL')\nd = os.getenv('FIXTURE_INVALID_PASSWORD')\n", encoding="utf-8")

    # Missing config file & empty env -> FIXTURE_EXISTING_EMAIL & FIXTURE_VALID_PASSWORD listed as missing (never invented!)
    empty_cfg = tmp_path / "missing.json"
    pf_missing = preflight_script_fixtures(
        None,
        None,
        [{"case_id": "C1", "file_path": str(s1)}, {"case_id": "C2", "file_path": str(s2)}],
        local_config_path=empty_cfg,
        environ={},
    )
    assert pf_missing["ok"] is False
    assert set(pf_missing["missing_fixtures"]) == {
        "FIXTURE_EXISTING_EMAIL", "FIXTURE_VALID_PASSWORD", "FIXTURE_UNREGISTERED_EMAIL"
    }
    assert pf_missing["sources"]["FIXTURE_UNREGISTERED_EMAIL"] == "missing"
    assert pf_missing["sources"]["FIXTURE_INVALID_PASSWORD"] == "synthetic_approved"

    # Configured local file resolves credentials and redacts secrets cleanly; synthetic signup uses Date.now()-style epoch ms
    from app.services.fixture_resolver import format_synthetic_signup_email

    s_dyn = tmp_path / "test_signup.py"
    s_dyn.write_text("import os\ne = os.getenv('FIXTURE_SIGNUP_EMAIL')\n", encoding="utf-8")
    cfg = tmp_path / "auth_fixtures.local.json"
    cfg.write_text(
        json.dumps({"login": {"email": "qa@example.com", "password": "SuperSecretPassword!"}, "signup": {"email_template": "appium.signup.{suffix}@yopmail.com"}}),
        encoding="utf-8",
    )
    e1 = format_synthetic_signup_email("appium.signup.{suffix}@yopmail.com", device_udid="ZA222RFQ75", run_id="run-a", case_id="AUTO-UI-0100")
    e2 = format_synthetic_signup_email("appium.signup.{suffix}@yopmail.com", device_udid="16091FDD4004N6", run_id="run-b", case_id="AUTO-UI-0100")
    assert e1 != e2
    assert re.match(r"^appium\.signup\.[a-z0-9]{1,8}\.[a-z0-9]{1,8}\.[a-z0-9]{1,10}\.\d{12,}\.[a-f0-9]{10}@yopmail\.com$", e1)
    res = resolve_fixture_values(None, None, ["FIXTURE_EXISTING_EMAIL", "FIXTURE_VALID_PASSWORD", "FIXTURE_SIGNUP_EMAIL"], local_config_path=cfg, environ={})
    assert res["missing"] == []
    assert res["resolved_env"]["FIXTURE_EXISTING_EMAIL"] == "qa@example.com"
    assert res["resolved_env"]["FIXTURE_VALID_PASSWORD"] == "SuperSecretPassword!"
    redacted = redact_fixture_values("Error typing SuperSecretPassword!", res["resolved_env"])
    assert "SuperSecretPassword!" not in redacted
    assert "***REDACTED***" in redacted


def test_controlled_vs_uncontrolled_prerequisites():
    """8: Uncontrolled prerequisites stay genuinely Blocked (never faked); controlled resolve cleanly."""
    with SessionLocal() as db:
        proj, scr = _seed_auth_project(db, include_ios_only=False, include_uncontrolled=True)
        tc_ctrl = TestCase(
            project_id=proj.id,
            case_id="AUTO-PR-001",
            screen_id=scr["home"].id,
            module="Home",
            title="Reach Home via Login",
            test_type="Transition",
            approval_status="approved",
            steps="1. Init\n2. Launch",
            expected_result="Home loaded",
            test_data=json.dumps({"category": "navigation", "assertions": [{"kind": "screen_visible", "screen_code": "CR_01A"}]}),
        )
        tc_unctrl = TestCase(
            project_id=proj.id,
            case_id="AUTO-PR-002",
            screen_id=scr["uncontrolled"].id,
            module="Errors",
            title="Verify Other log in failure toast",
            test_type="UI Verification",
            approval_status="approved",
            steps="1. Init\n2. Launch",
            expected_result="Toast shown",
            test_data=json.dumps({"category": "ui", "assertions": [{"kind": "visible", "locator_key": "auth_login_error_submit_toast"}]}),
        )
        db.add_all([tc_ctrl, tc_unctrl])
        db.commit()
        apply_nav_path_rule(db, proj.id, platform="android", correct=True, create_clarifications=False)

        s_ctrl = generate_script_for_case(db, tc_ctrl, platform="android")
        s_unctrl = generate_script_for_case(db, tc_unctrl, platform="android")
        assert compute_script_readiness(db, s_ctrl) == ScriptReadinessStatus.READY_FOR_EXECUTION
        assert compute_script_readiness(db, s_unctrl) == ScriptReadinessStatus.BLOCKED
        assert "Other log in failure" in Path(s_unctrl.file_path).read_text(encoding="utf-8")


def test_android_and_remote_ios_routing_and_reporting_classification(tmp_path: Path, monkeypatch):
    """9: Android local + iOS remote Mac Appium routing preserved; pass-rate excludes navigation failures."""
    with SessionLocal() as db:
        proj, _scr = _seed_auth_project(db, include_ios_only=False, include_uncontrolled=False)
        cfg_and = resolve_execution_app_config(db, proj, platform="android")
        cfg_ios = resolve_execution_app_config(db, proj, platform="ios")
        assert cfg_and["app_package"] == "com.example.app"
        assert cfg_ios["bundle_id"] == "com.example.iosapp"
        assert cfg_ios["appium_url"]

        # Verify _default_pytest_runner routes iOS with --platform=ios, --wda-local-port, --bundle-id
        captured_cmds: list[list[str]] = []

        class FakeProc:
            stdout = None

            def wait(self, timeout=None):
                return 0

        def fake_popen(cmd, **kwargs):
            captured_cmds.append(cmd)
            return FakeProc()

        monkeypatch.setattr("app.services.script_execution_adapter.subprocess.Popen", fake_popen)
        monkeypatch.setattr("app.services.clean_state_lifecycle.prepare_clean_app_state", lambda **kw: {"ok": True, "executed": True})
        script_f = tmp_path / "ios" / "tests" / "test_ios_dummy.py"
        script_f.parent.mkdir(parents=True, exist_ok=True)
        (script_f.parent.parent / "support").mkdir(parents=True, exist_ok=True)
        script_f.write_text("def test_x(): pass\n", encoding="utf-8")
        junit_f = tmp_path / "run-ios" / "CASE1" / "junit.xml"
        junit_f.parent.mkdir(parents=True, exist_ok=True)
        _default_pytest_runner(
            script_f,
            junit_f,
            platform="ios",
            appium_url="http://mac-host.local:4723",
            device_udid="00008110-IOSUDID",
            app_package=None,
            app_activity=None,
            app_build_path=None,
            bundle_id="com.example.iosapp",
        )
        cmd = captured_cmds[0]
        assert "--platform=ios" in cmd
        assert "--appium-url=http://mac-host.local:4723" in cmd
        assert "--bundle-id=com.example.iosapp" in cmd
        assert any(a.startswith("--wda-local-port=") for a in cmd)

        # Verify JUnit skip classification
        j_plat = tmp_path / "j_plat.xml"
        j_plat.write_text("<testsuite><testcase><skipped message='PLATFORM_MISMATCH: iOS only'/></testcase></testsuite>", encoding="utf-8")
        assert _parse_junit_case(j_plat)[:2] == ("skipped", "platform_mismatch")
        j_fix = tmp_path / "j_fix.xml"
        j_fix.write_text("<testsuite><testcase><skipped message='Missing approved fixture env var FIXTURE_VALID_PASSWORD'/></testcase></testsuite>", encoding="utf-8")
        assert _parse_junit_case(j_fix)[:2] == ("skipped", "missing_fixture")

        # Verify navigation_failure excluded from product_pass_rate in reports
        db.add_all([
            TestCase(project_id=proj.id, case_id=f"C{i}", module="Auth", title=f"Case {i}")
            for i in range(1, 7)
        ])
        db.flush()
        ex = Execution(
            project_id=proj.id,
            run_id=f"run-class-{proj.id}",
            platform="android",
            status="completed",
            total=6,
            passed=2,
            failed=2,  # 1 product assertion fail + 1 navigation failure
            blocked=1,
            skipped=1,
            error_infra=0,
        )
        db.add(ex)
        db.flush()
        db.add_all([
            ExecutionResult(project_id=proj.id, execution_id=ex.id, case_id="C1", status="passed"),
            ExecutionResult(project_id=proj.id, execution_id=ex.id, case_id="C2", status="passed"),
            ExecutionResult(project_id=proj.id, execution_id=ex.id, case_id="C3", status="failed", failure_kind="assertion", message="Expected disabled"),
            ExecutionResult(project_id=proj.id, execution_id=ex.id, case_id="C4", status="failed", failure_kind="navigation_failure", message="NAV-PATH-001"),
            ExecutionResult(project_id=proj.id, execution_id=ex.id, case_id="C5", status="blocked", failure_kind="blocked", message="Blocked"),
            ExecutionResult(project_id=proj.id, execution_id=ex.id, case_id="C6", status="skipped", failure_kind="platform_mismatch", message="PLATFORM_MISMATCH"),
        ])
        db.commit()
        db.refresh(ex)
        generate_all_reports(db, ex)
        wb = load_workbook(ex.report_excel)
        summary = dict(wb["Execution Summary"].iter_rows(values_only=True))
        assert summary["Navigation Failed"] == 1
        assert summary["Product Assertion Failed"] == 1
        assert summary["Skipped (Platform Mismatch)"] == 1
        assert summary["Overall Run Rate % (this run)"] == 40.0
        # Product pass rate excludes navigation_failure -> 2 / (2 + 1) = 66.67% (NOT 2/4 = 50%)
        assert summary["Product Pass Rate % (completed valid checks)"] == 66.67


def test_bundle_compatibility_timeout_never_crashes_execution_start(tmp_path: Path, monkeypatch):
    """10: subprocess.TimeoutExpired in pytest --collect-only returns structured defect, never HTTP 500."""
    import subprocess
    from app.services.script_generator import ensure_helpers, validate_script_bundle_compatibility

    proot = tmp_path / "android"
    ensure_helpers(proot)
    tdir = proot / "tests"
    tdir.mkdir(parents=True, exist_ok=True)
    sp = tdir / "test_sample.py"
    sp.write_text("from support.helpers import tap\ndef test_ok():\n    pass\n", encoding="utf-8")

    def fake_run(*_a, **_kw):
        raise subprocess.TimeoutExpired(cmd="pytest", timeout=30)

    monkeypatch.setattr("app.services.script_generator.subprocess.run", fake_run)
    res = validate_script_bundle_compatibility(proot, [sp], sync_helpers=True, run_collect_only=True, timeout_s=30)
    assert res["ok"] is False
    assert res["collection_ok"] is False
    assert any("timed out" in str(e.get("detail") or "").lower() for e in res["errors"])


def test_execution_start_api_duplicate_guard_orphan_cleanup_and_actionable_errors(tmp_path: Path, monkeypatch):
    """11: Duplicate active run -> 409, startup failure leaves 0 orphaned rows, API returns actionable detail."""
    from fastapi.testclient import TestClient
    from tests.conftest import login_test_client
    from app.main import create_app
    from app.services.script_execution_adapter import _ACTIVE_PROCS_LOCK, _ACTIVE_WORKERS

    with SessionLocal() as db:
        proj, scr = _seed_auth_project(db, include_ios_only=True, include_uncontrolled=True)
        # Seed mixed Ready (Functional), Blocked (Uncontrolled), iOS-only (PLATFORM_MISMATCH)
        tc_ready = TestCase(
            project_id=proj.id,
            case_id="MIX-READY-1",
            screen_id=scr["login"].id,
            module="Auth",
            title="Login button enabled check",
            test_type="Functional",
            approval_status="approved",
            steps="1. Init\n2. Launch",
            expected_result="Enabled",
            test_data=json.dumps({"category": "functional", "assertions": [{"kind": "visible", "locator_key": "auth_login_btn_submit"}]}),
        )
        tc_ios = TestCase(
            project_id=proj.id,
            case_id="MIX-IOS-1",
            screen_id=scr["ios_only"].id,
            module="Auth",
            title="iOS-only Sign Up Options",
            test_type="UI Verification",
            approval_status="approved",
            steps="1. Init\n2. Launch",
            expected_result="Loaded",
            test_data=json.dumps({"category": "ui", "assertions": [{"kind": "visible", "locator_key": "auth_signup_btn_apple"}]}),
        )
        tc_blk = TestCase(
            project_id=proj.id,
            case_id="MIX-BLK-1",
            screen_id=scr["uncontrolled"].id,
            module="Errors",
            title="Other log in failure toast",
            test_type="UI Verification",
            approval_status="approved",
            steps="1. Init\n2. Launch",
            expected_result="Toast shown",
            test_data=json.dumps({"category": "ui", "assertions": [{"kind": "visible", "locator_key": "auth_login_error_submit_toast"}]}),
        )
        db.add_all([tc_ready, tc_ios, tc_blk])
        db.commit()
        apply_nav_path_rule(db, proj.id, platform="android", correct=True, create_clarifications=False)
        for tc in (tc_ready, tc_ios, tc_blk):
            tc.approval_status = "approved"
        db.commit()
        for tc in (tc_ready, tc_ios, tc_blk):
            generate_script_for_case(db, tc, platform="android")
        db.commit()
        pid = proj.id

    client = TestClient(create_app(), raise_server_exceptions=False)
    login_test_client(client)

    # A) Unexpected exception returns actionable detail (never bare Starlette 'Internal Server Error')
    def boom(*_a, **_k):
        raise RuntimeError("Simulated bundle failure on device ZA222RFQ75")

    with monkeypatch.context() as mp:
        mp.setattr("app.api.routes.start_unified_execution", boom)
        r_err = client.post(
            "/api/execution/unified/start",
            params={"project_id": pid},
            json={"platform": "android", "run_all": True, "device_udid": "ZA222RFQ75", "authorize_device": True},
        )
        assert r_err.status_code == 500
        assert "RuntimeError" in r_err.json()["detail"] and "ZA222RFQ75" in r_err.json()["detail"]

    # B) Worker launch crash cleans up orphaned Execution & ExecutionResult rows
    fake_dev = SimpleNamespace(udid="ZA222RFQ75", name="Motorola ZA222RFQ75", os_version="16", status="connected")
    with monkeypatch.context() as mp:
        mp.setattr("app.services.script_execution_adapter.preflight", lambda **_k: SimpleNamespace(ok=True, devices=[fake_dev], checks=[], model_dump=lambda: {"ok": True, "checks": [], "devices": []}))
        mp.setattr("app.services.preflight_reconcile.reconcile_preflight_result", lambda pf, **_k: pf)
        mp.setattr("app.services.script_execution_adapter.validate_script_bundle_compatibility", lambda *_a, **_k: {"ok": True, "checked_scripts": 1, "errors": [], "collection_ok": True, "helper_version": "test"})
        mp.setattr("app.services.adb_transport.refresh_live_android_devices", lambda **_k: {"devices": [fake_dev]})
        mp.setattr("app.services.script_execution_adapter.run_device_smoke_test", lambda **_k: {"ok": True, "detail": "ok", "runs": [{"duration_s": 0.1}]})
        mp.setattr("app.services.clean_state_lifecycle.prepare_clean_app_state", lambda **_k: {"ok": True, "executed": True})

        def fail_thread_start(*_a, **_kw):
            raise OSError("Cannot spawn worker thread")

        mp.setattr("app.services.script_execution_adapter._start_execution_worker_thread", fail_thread_start)
        r_orphan = client.post(
            "/api/execution/unified/start",
            params={"project_id": pid},
            json={"platform": "android", "run_all": True, "device_udid": "ZA222RFQ75", "authorize_device": True},
        )
        assert r_orphan.status_code == 500, r_orphan.text
        assert "OSError" in r_orphan.json()["detail"]
    with SessionLocal() as db:
        assert db.query(Execution).filter(Execution.project_id == pid).count() == 0
        assert db.query(ExecutionResult).filter(ExecutionResult.project_id == pid).count() == 0

    # C) Duplicate active execution returns 409 Conflict instead of launching a second run
    with SessionLocal() as db:
        active_ex = Execution(project_id=pid, run_id="run-active-dup", platform="android", device_udid="ZA222RFQ75", status="running", total=1)
        db.add(active_ex)
        db.commit()
    with _ACTIVE_PROCS_LOCK:
        _ACTIVE_WORKERS.add("run-active-dup")
    try:
        r_dup = client.post(
            "/api/execution/unified/start",
            params={"project_id": pid},
            json={"platform": "android", "run_all": True, "device_udid": "ZA222RFQ75", "authorize_device": True},
        )
        assert r_dup.status_code == 409
        assert "run-active-dup" in r_dup.json()["detail"]
    finally:
        with _ACTIVE_PROCS_LOCK:
            _ACTIVE_WORKERS.discard("run-active-dup")
        with SessionLocal() as db:
            ex_row = db.query(Execution).filter_by(run_id="run-active-dup").first()
            if ex_row:
                ex_row.status = "completed"
                db.commit()

    # D) Mixed Ready + Blocked + Platform Mismatched executes Ready & skips iOS cleanly
    from app.services.script_execution_adapter import start_unified_execution

    def mock_runner(sp: Path, jp: Path, **_kw):
        jp.write_text("<testsuite tests='1'><testcase name='test_ok' time='0.05'/></testsuite>", encoding="utf-8")
        return 0, "1 passed", ""

    with SessionLocal() as db:
        res_mix = start_unified_execution(
            db,
            project_id=pid,
            platform="android",
            run_all=True,
            device_udid="ZA222RFQ75",
            authorize_device=True,
            run_async=False,
            runner=mock_runner,
        )
        assert res_mix["started"] is True
        ex_m = db.query(Execution).filter_by(run_id=res_mix["run_id"]).one()
        assert ex_m.status == "completed"
        rows_by_case = {r.case_id: r for r in db.query(ExecutionResult).filter_by(execution_id=ex_m.id).all()}
        assert rows_by_case["MIX-READY-1"].status == "passed"
        assert rows_by_case["MIX-IOS-1"].status == "skipped"
        assert rows_by_case["MIX-IOS-1"].failure_kind == "platform_mismatch"
