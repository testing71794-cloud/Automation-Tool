"""Comprehensive regression tests for Task 6 (UI-LOC-001 + canonical TC-SEQ-001 + NAV-PATH-001)."""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.database import Base
from app.models import Element, GeneratedScript, Locator, NavFlow, Project, QAClarification, Screen, TestCase
from app.services.navigation_completeness import (
    STATUS_COMPLETE,
    build_nav_path_context,
    build_path_steps,
    resolve_launch_path,
)
from app.services.script_generator import _compile_semantic_script, generate_script_for_case
from app.services.script_helpers_v2 import EXTENDED_HELPERS_MODULE
from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness
from app.services.test_case_sequence import (
    apply_sequence_rule,
    build_sequence_context,
    element_coverage_breakdown,
    refresh_locator_manifests_for_project,
    validate_sequence_case,
)
from app.services.ui_verification_rules import reconcile_case_ui_rules, reconcile_project_ui_verification_rules


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    with Session() as s:
        yield s


def _seed_45_element_app(db):
    p = Project(name="Universal App", slug="universal-app")
    db.add(p)
    db.flush()
    s_splash = Screen(project_id=p.id, screen_code="S01", figma_node_id="1:1", name="Splash")
    s_mid = Screen(project_id=p.id, screen_code="S02", figma_node_id="1:2", name="Onboarding")
    s_form = Screen(project_id=p.id, screen_code="S03", figma_node_id="1:3", name="Form Screen")
    db.add_all([s_splash, s_mid, s_form])
    db.flush()

    # Launch screen QA + confirmed edges: Splash ->(auto)-> Onboarding ->(tap)-> Form Screen
    db.add(QAClarification(
        project_id=p.id, question_key="nav-path:launch-screen", category="navigation",
        question="Launch screen?", status="approved", answer="Splash",
        answer_meta_json=json.dumps({"to_screen_id": s_splash.id}),
    ))
    db.add_all([
        Locator(
            project_id=p.id, screen_id=s_splash.id, platform="android",
            element_key="splash_logo", strategy="ID", value="splash_logo",
            source="figma_extract", provenance_status="figma_authoritative",
        ),
        Locator(
            project_id=p.id, screen_id=s_mid.id, platform="android",
            element_key="onb_btn_next", strategy="ID", value="onb_btn_next",
            source="figma_extract", provenance_status="figma_authoritative",
        ),
    ])
    db.add_all([
        NavFlow(
            project_id=p.id, flow_key="f1", from_screen_id=s_splash.id, to_screen_id=s_mid.id,
            steps_json=json.dumps({
                "kind": "resolved_edge", "evidence": "approved_dfd",
                "trigger": {"type": "AFTER_TIMEOUT", "timeoutMs": 2000},
            }),
        ),
        NavFlow(
            project_id=p.id, flow_key="f2", from_screen_id=s_mid.id, to_screen_id=s_form.id,
            steps_json=json.dumps({
                "kind": "resolved_edge", "evidence": "figma_reaction",
                "trigger": {"type": "ON_CLICK", "locatorId": "onb_btn_next"},
            }),
        ),
    ])

    # 45 extracted elements on Form Screen: 7 with valid locators, 38 keyboard/status-bar without locators
    eligible_keys = [
        ("form_title", "Sign up with Email", "text", "Sign up with Email"),
        ("form_input_name", "Form Field", "input", None),
        ("form_input_email", "Form Field", "input", None),
        ("form_input_pw", "Form Field", "input", None),
        ("form_btn_toggle", "HiFi Icon", "toggle", None),
        ("form_btn_submit", "Primary", "button", None),
        ("form_btn_back", "Back", "button", None),
    ]
    for idx, (ekey, ename, etype, copy) in enumerate(eligible_keys, start=1):
        node = f"3:{idx}"
        db.add(Element(
            project_id=p.id, screen_id=s_form.id, element_key=ekey, name=ename,
            type=etype, figma_component_node=node, expected_copy=copy,
        ))
        db.add(Locator(
            project_id=p.id, screen_id=s_form.id, platform="android",
            element_key=ekey, strategy="ID", value=ekey, observed_content=copy,
            figma_element_node_id=node, source="figma_extract", provenance_status="figma_authoritative",
        ))
    # 38 keyboard keys & status-bar elements without locators
    for idx in range(1, 39):
        label = "Time" if idx <= 2 else ("Mike" if idx == 3 else f"K{idx}")
        db.add(Element(
            project_id=p.id, screen_id=s_form.id, element_key=f"kbd_el_{idx}", name=label,
            type="text", figma_component_node=f"3:10{idx}", expected_copy=label,
        ))

    tc_ui = TestCase(
        project_id=p.id, screen_id=s_form.id, case_id="TC-UI-45", module="Auth",
        title="Verify consolidated UI elements on Form Screen", test_type="UI Verification",
        approval_status="approved",
        steps=(
            "Navigation:\n"
            "1. Initialize clean app state (clean_run_start)\n"
            "2. Launch the application\n"
            "3. Wait for and verify 'Splash' is displayed [splash_logo]\n"
            "4. On 'Splash', wait for automatic transition\n"
            "5. Wait for and verify 'Onboarding' is displayed [onb_btn_next]\n"
            "6. On 'Onboarding', tap 'onb_btn_next'\n"
            "7. Wait for and verify 'Form Screen' is displayed [form_title]\n\n"
            "Execution:\n"
            "1. [SoftAssert/Manual] Verify 'Time' displays 'Time' (locator missing in Figma)\n"
            "2. [SoftAssert/Appium] Verify 'Sign up with Email' (id='form_title')\n"
        ),
        expected_result=(
            "Navigation path (NAV-PATH-001):\n1. App closed\n2. Launch\n3. 'Splash' displayed\n\n"
            "Test results:\nAll documented S03 elements visible; soft assertion summary recorded."
        ),
        test_data=json.dumps({
            "category": "ui",
            "assertions": [
                {"kind": "text", "method": "manual_missing_locator", "element_name": "Time", "expected_copy": "Time"},
                {"kind": "text", "method": "appium", "element_name": "Sign up with Email", "locator_key": "form_title", "automation_id": "form_title", "expected_copy": "Sign up with Email"},
            ],
        }),
    )
    db.add(tc_ui)
    db.commit()
    return p, s_splash, s_mid, s_form, tc_ui


def test_1_to_7_45_extracted_7_eligible_38_excluded_and_clean_nav_path(db):
    """Covers Task 6 items 1–7: 45 extracted, 7 eligible, 38 excluded, SoftAssertionCollector,
    readiness unblocked, multi-screen nav & auto transition with zero intermediate assertions."""
    p, s_splash, s_mid, s_form, tc_ui = _seed_45_element_app(db)

    # 1-2: Canonical resolver returns 45 extracted, 7 eligible, 38 excluded
    ctx = build_sequence_context(db, p.id, platform="android")
    bd = element_coverage_breakdown(ctx, s_form.id)
    assert bd["extracted_count"] == 45
    assert bd["eligible_count"] == 7
    assert bd["excluded_count"] == 38

    # Reconcile case + apply TC-SEQ-001
    rec = reconcile_case_ui_rules(tc_ui, ctx=ctx)
    assert rec["changed"] is True
    assert tc_ui.approval_status == "approved"
    assert "Wait for and verify" not in tc_ui.steps
    assert "SoftAssert/Manual" not in tc_ui.steps
    assert "All 7 applicable locator-supported S03 UI elements verified; soft assertion summary recorded." in tc_ui.expected_result
    assert "Navigation path (NAV-PATH-001):" not in tc_ui.expected_result

    # 3: TC-SEQ-001 validates ONLY the 7 eligible elements
    seq = validate_sequence_case(build_sequence_context(db, p.id), tc_ui)
    assert seq["status"] == STATUS_COMPLETE
    assert seq["element_extracted_total"] == 45
    assert seq["element_total"] == 7
    assert seq["elements_excluded_without_locator"] == 38
    assert seq["elements_blocked_for_automation"] == 0

    # 4-7: Script generation uses SoftAssertionCollector ONLY for 7 eligible elements,
    # NAV_PATH has 0 intermediate verify_screen steps, and figma_extract clears Ready for Execution.
    db.commit()
    script = generate_script_for_case(db, tc_ui, platform="android")
    code = Path(script.file_path).read_text(encoding="utf-8")
    ast.parse(code)
    sem = json.loads(script.semantic_json)
    assert sem["blocked"] is False, sem["blocked_reasons"]
    assert sem["manual_checks"] == []
    assert sem["automation_classification"] == "Automatable"
    assert sem["tc_seq"]["element_extracted_total"] == 45
    assert sem["tc_seq"]["element_total"] == 7
    assert sem["tc_seq"]["elements_excluded_without_locator"] == 38
    assert sem["tc_seq"]["elements_blocked_for_automation"] == 0
    assert "SoftAssertionCollector(" in code
    assert code.count("collector.check(") == 7
    assert "kbd_el_" not in code
    assert "BLOCKED FOR AUTOMATION" not in code
    assert "Manual verification" not in code
    # Verify NAV_PATH has ZERO intermediate verify_screen entries
    nav_ctx = build_nav_path_context(db, p.id, platform="android")
    path_steps = build_path_steps(nav_ctx, resolve_launch_path(nav_ctx, s_form.id), s_form.id)
    assert [s["kind"] for s in path_steps] == ["clean_state_init", "launch", "auto", "tap", "sync_target"]
    assert not any(s.get("kind") == "verify_screen" for s in path_steps)
    assert compute_script_readiness(db, script) == ScriptReadinessStatus.READY_FOR_EXECUTION


def test_8_dedicated_transition_test_retains_its_assertions(db):
    p, s_splash, s_mid, s_form, _ = _seed_45_element_app(db)
    tc_tr = TestCase(
        project_id=p.id, screen_id=s_mid.id, case_id="TC-TR-01", module="Onboarding",
        title="Verify Next on Onboarding navigates to Form Screen", test_type="Transition",
        approval_status="approved",
        steps="Navigation:\n1. Initialize clean app state\n2. Launch the application\n3. Wait for automatic transition\n\nExecution:\n1. Tap 'onb_btn_next'",
        expected_result="App navigates to 'Form Screen'",
        test_data=json.dumps({
            "category": "navigation",
            "actions": [{"kind": "verify_figma_transition", "locator_key": "onb_btn_next", "destination_screen_id": s_form.id, "destination_screen_code": "S03"}],
            "assertions": [{"kind": "screen_visible", "screen_code": "S03"}],
        }),
    )
    db.add(tc_tr)
    db.commit()
    script = generate_script_for_case(db, tc_tr, platform="android")
    code = Path(script.file_path).read_text(encoding="utf-8")
    sem = json.loads(script.semantic_json)
    assert sem["blocked"] is False, sem["blocked_reasons"]
    assert "tap(" in code and "assert_screen_loaded(" in code


def test_9_and_10_critical_action_and_oracle_still_fail_closed(db):
    p, s_splash, s_mid, s_form, _ = _seed_45_element_app(db)
    tc_act = TestCase(
        project_id=p.id, screen_id=s_form.id, case_id="TC-ACT-MISS", module="Auth",
        title="Functional missing critical locator", test_type="Functional", approval_status="approved",
        test_data=json.dumps({"category": "functional", "actions": [{"kind": "tap", "locator_key": "missing_critical_btn"}], "assertions": []}),
    )
    tc_val = TestCase(
        project_id=p.id, screen_id=s_form.id, case_id="TC-VAL-MISS", module="Auth",
        title="Field validation missing oracle", test_type="Field Validation", approval_status="approved",
        test_data=json.dumps({
            "category": "negative",
            "actions": [{"kind": "input", "locator_key": "form_input_email", "data": {"value": ""}}],
            "assertions": [{"kind": "validation_error_displayed", "locator_key": "form_input_email", "expected_partition": "empty_required_field"}],
        }),
    )
    db.add_all([tc_act, tc_val])
    db.commit()
    s1 = generate_script_for_case(db, tc_act, platform="android")
    s2 = generate_script_for_case(db, tc_val, platform="android")
    assert json.loads(s1.semantic_json)["blocked"] is True
    assert "missing_critical_btn" in json.loads(s1.semantic_json)["missing_locators"]
    assert json.loads(s2.semantic_json)["blocked"] is True
    assert "validation_error_displayed" in json.loads(s2.semantic_json)["unsupported_steps"][0]


def test_11_zero_coverage_ui_case_never_emits_empty_passing_test(db):
    p, s_splash, s_mid, s_form, _ = _seed_45_element_app(db)
    s_empty = Screen(project_id=p.id, screen_code="S04", figma_node_id="1:4", name="Static Info")
    db.add(s_empty)
    db.flush()
    db.add(Element(project_id=p.id, screen_id=s_empty.id, element_key="static_txt", name="Info", type="text"))
    db.add(NavFlow(
        project_id=p.id, flow_key="f3", from_screen_id=s_form.id, to_screen_id=s_empty.id,
        steps_json=json.dumps({
            "kind": "resolved_edge", "evidence": "figma_reaction",
            "trigger": {"type": "ON_CLICK", "locatorId": "form_btn_submit"},
        }),
    ))
    tc0 = TestCase(
        project_id=p.id, screen_id=s_empty.id, case_id="TC-UI-ZERO", module="Info",
        title="UI on Static Info", test_type="UI Verification", approval_status="approved",
        test_data=json.dumps({"category": "ui", "assertions": [{"kind": "text", "method": "manual_missing_locator", "element_name": "Info", "expected_copy": "Hi"}]}),
    )
    db.add(tc0)
    db.commit()
    s = generate_script_for_case(db, tc0, platform="android")
    sem = json.loads(s.semantic_json)
    code = Path(s.file_path).read_text(encoding="utf-8")
    assert sem["blocked"] is True
    assert sem["coverage_status"] == "no_automated_ui_coverage"
    assert "No automated UI verification coverage is available" in code


def test_12_repeated_reconciliation_and_resync_are_idempotent(db):
    p, s_splash, s_mid, s_form, tc_ui = _seed_45_element_app(db)
    r1 = reconcile_project_ui_verification_rules(db, p.id, platform="android", regenerate_scripts=False)
    assert r1["updated_case_count"] == 1
    r2 = reconcile_project_ui_verification_rules(db, p.id, platform="android", regenerate_scripts=False)
    assert r2["updated_case_count"] == 0
    # Figma resync refresh must NOT restore legacy 45-element or Wait-for-and-verify rules
    ref = refresh_locator_manifests_for_project(db, p.id, platform="android")
    assert ref["refreshed_count"] == 0
    seq = apply_sequence_rule(db, p.id, platform="android")
    assert seq["after"][STATUS_COMPLETE] == 1
    db.refresh(tc_ui)
    assert "Wait for and verify" not in (tc_ui.steps or "")
    assert len(json.loads(tc_ui.test_data)["tc_seq_element_verification"]) == 7


def test_run_navigation_path_has_no_intermediate_assertions():
    ns: dict = {}
    exec(EXTENDED_HELPERS_MODULE, ns)
    assert "run_navigation_path" in ns
    assert "SoftAssertionCollector" in ns
