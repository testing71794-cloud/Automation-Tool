"""Deterministic P0 regression suite for DFD semantic interpretation,
state-aware test generation, canonical DFD coverage audit, and execution script fixes.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import (
    DfdDocument,
    DfdNavigationEdge,
    DfdVersion,
    Element,
    Locator,
    NavFlow,
    Project,
    Screen,
    TestCase,
)
from app.services.dfd_canonical import parse_canonical_action
from app.services.dfd_coverage_audit import audit_dfd_coverage, reconcile_project_dfd_cases
from app.services.dfd_navigation import reclassify_version_edges
from app.services.navigation_completeness import build_nav_path_context, resolve_launch_path, build_path_steps
from app.services.script_generator import generate_script_for_case, read_script_content
from app.services.test_generator import generate_test_cases
from app.services.universal_tc_rules import canonical_logical_form_key, classify_screen_state


def test_invalid_email_does_not_submit_when_approved_screen_evidence_disables_send():
    from app.services.navigation_completeness import _resolve_semantic_prerequisite

    source = Screen(project_id=1, screen_code="FORM", name="Email Form", figma_node_id="1:1")
    target = Screen(
        project_id=1,
        screen_code="INVALID",
        name="Invalid Email",
        figma_node_id="1:2",
        design_notes="On invalid email format, show the error. Send Recovery Email should remain disabled.",
    )
    input_locator = SimpleNamespace(
        strategy="ACCESSIBILITY_ID", value="auth_recovery_input_email",
        element_key="auth_recovery_input_email", figma_element_name="Email field", observed_content="Email",
    )
    submit_locator = SimpleNamespace(
        strategy="ID", value="auth_recovery_btn_send_email",
        element_key="auth_recovery_btn_send_email", figma_element_name="Primary",
        observed_content="Send Recovery Email",
    )
    ctx = {
        "screens": {1: source, 2: target},
        "locators_by_screen": {1: {
            "auth_recovery_input_email": input_locator,
            "auth_recovery_btn_send_email": submit_locator,
        }},
    }
    edge = {
        "from_screen_id": 1,
        "to_screen_id": 2,
        "payload": {
            "trigger": {"type": "VALIDATION_OUTCOME", "label": "Invalid email format"},
            "dfd_semantic_role": "validation_outcome",
            "dfd_edge_type": "error",
        },
    }
    action = _resolve_semantic_prerequisite(ctx, edge, edge["payload"], "Invalid email format")

    assert action is not None
    assert action["kind"] == "input"
    assert action["input_fields"][0]["test_value"] == "invalid-email-format"
    assert action["submit_suppressed_by_evidence"] is True


def _fresh_db(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'dfd_sem_p0.db'}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def test_dfd_connector_semantic_classification_never_turns_conditions_into_taps():
    """Conditions and validation outcomes MUST never be classified as clickable 'tap' actions."""
    for lbl in (
        "Email already in use",
        "Invalid email format",
        "Email not tied to an account",
        "Invalid email",
        "Invalid password",
        "Other sign up failure",
        "Other log in failure",
    ):
        res = parse_canonical_action(label=lbl, raw_action="tap")
        assert res["semantic_role"] == "validation_outcome", f"{lbl} -> {res}"
        assert res["action"] != "tap", f"{lbl} converted into tap!"

    c_fill = parse_canonical_action(label="All fields filled", raw_action="tap")
    assert c_fill["semantic_role"] == "condition"
    assert c_fill["action"] != "tap"

    c_inp = parse_canonical_action(label="Change email", raw_action="tap")
    assert c_inp["semantic_role"] == "input"
    assert c_inp["action"] == "input"

    c_succ = parse_canonical_action(label="Sign Up succeeds", raw_action="tap")
    assert c_succ["semantic_role"] == "state_change"
    assert c_succ["action"] != "tap"

    c_btn = parse_canonical_action(label="Send Recovery Email", raw_action="tap")
    assert c_btn["semantic_role"] == "user_action"
    assert c_btn["action"] == "tap"


def test_state_aware_generation_skips_keyboard_filled_and_error_states(tmp_path: Path):
    """Field Validation & Positive tests are emitted ONLY for editable_form source states."""
    db = _fresh_db(tmp_path)
    proj = Project(slug="state-aware-test", name="State Aware Test App")
    db.add(proj)
    db.flush()

    s_splash = Screen(project_id=proj.id, screen_code="ON_06A", name="ON_06A_Splash Screen (Sense)", figma_node_id="1:1")
    s_edit = Screen(project_id=proj.id, screen_code="ON_04A", name="ON_04A_Forgot Password", figma_node_id="1:2")
    s_kbd = Screen(project_id=proj.id, screen_code="ON_04B", name="ON_04B_Forgot Password - Entering Password", figma_node_id="1:3")
    s_filled = Screen(project_id=proj.id, screen_code="ON_04C", name="ON_04C_Forgot Password Email Input", figma_node_id="1:4")
    s_err = Screen(project_id=proj.id, screen_code="ON_05H", name="ON_05H_Forgot Password Invalid Email", figma_node_id="1:5")
    s_nd = Screen(project_id=proj.id, screen_code="EXT_1", name="Social provider authorization Not designed", figma_node_id="1:6")
    db.add_all([s_splash, s_edit, s_kbd, s_filled, s_err, s_nd])
    db.flush()

    els = [
        Element(project_id=proj.id, screen_id=s_splash.id, element_key="launch_splash_logo_sense", name="Logo", type="image"),
        Element(project_id=proj.id, screen_id=s_edit.id, element_key="auth_recovery_input_email", name="Form Field", type="input", expected_copy="Email"),
        Element(project_id=proj.id, screen_id=s_edit.id, element_key="auth_recovery_btn_send_email", name="Primary", type="button", expected_copy="Send Recovery Email"),
        Element(project_id=proj.id, screen_id=s_kbd.id, element_key="auth_recovery_input_email", name="Form Field", type="input", expected_copy="Email"),
        Element(project_id=proj.id, screen_id=s_kbd.id, element_key="auth_recovery_btn_send_email", name="Primary", type="button", expected_copy="Send Recovery Email"),
        Element(project_id=proj.id, screen_id=s_filled.id, element_key="auth_recovery_input_email", name="Form Field", type="input", expected_copy="mysprocket@gmail.com"),
        Element(project_id=proj.id, screen_id=s_filled.id, element_key="auth_recovery_btn_send_email", name="Primary", type="button", expected_copy="Send Recovery Email"),
        Element(project_id=proj.id, screen_id=s_err.id, element_key="auth_recovery_input_email", name="Form Field", type="input", expected_copy="mysprocket@gmail.com"),
        Element(project_id=proj.id, screen_id=s_err.id, element_key="auth_recovery_error_not_found", name="Error", type="validation", expected_copy="No account found"),
        Element(project_id=proj.id, screen_id=s_err.id, element_key="auth_recovery_btn_send_email", name="Primary", type="button", expected_copy="Send Recovery Email"),
    ]
    db.add_all(els)
    db.flush()
    for el in els:
        db.add(
            Locator(
                project_id=proj.id, screen_id=el.screen_id, element_key=el.element_key,
                figma_element_name=el.name, figma_element_node_id=f"n:{el.id}",
                platform="android", strategy="ACCESSIBILITY_ID", value=el.element_key,
                observed_content=el.expected_copy, provenance_status="figma_authoritative", source="figma_extracted",
            )
        )

    # Confirm 8-state classifier distinguishes states properly including underscore names
    assert classify_screen_state(s_splash, [els[0]])["state"] == "transient"
    assert classify_screen_state(s_edit, els[1:3])["state"] == "editable_form"
    assert classify_screen_state(s_kbd, els[3:5])["state"] == "keyboard_input"
    assert classify_screen_state(s_filled, els[5:7])["state"] == "filled_form"
    assert classify_screen_state(s_err, els[7:10])["state"] == "error"
    assert classify_screen_state(s_nd, [])["state"] == "not_designed"

    # Form key collapses sibling visual states
    assert canonical_logical_form_key(s_edit)[0] == canonical_logical_form_key(s_filled)[0] == "forgot password"

    db.commit()
    res = generate_test_cases(db, proj.id, dry_run=False)
    assert res["inserted"] > 0
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == proj.id)).all())
    fv_screens = {c.screen_id for c in cases if (c.test_type or "").lower() == "field validation"}
    pos_screens = {c.screen_id for c in cases if (c.test_type or "").lower() == "positive"}
    assert fv_screens == {s_edit.id}, f"Field validation leaked to non-editable screens: {fv_screens}"
    assert pos_screens <= {s_edit.id}, f"Positive leaked to non-editable screens: {pos_screens}"


def test_dfd_prerequisite_resolution_coverage_audit_and_script_fixes(tmp_path: Path):
    """End-to-end verification:
    - Corrupted DFD action='tap' on error outcome edges gets reclassified and resolved as input_and_submit
    - DFD edge coverage matrix distinguishes covered, missing, unsupported, non-applicable
    - Script generation fixes placeholder assertion (edge_behavior_verified) and UI Verification input parsing
    """
    db = _fresh_db(tmp_path)
    proj = Project(slug="sem-p0-e2e", name="Semantic P0 E2E")
    db.add(proj)
    db.flush()

    s_04a = Screen(project_id=proj.id, screen_code="ON_04A", name="ON_04A_Forgot Password", figma_node_id="10:1")
    s_04d = Screen(project_id=proj.id, screen_code="ON_04D", name="ON_04D_Forgot Password Email Input", figma_node_id="10:2")
    s_05i = Screen(project_id=proj.id, screen_code="ON_05I", name="ON_05I_Invalid Email Format", figma_node_id="10:3")
    db.add_all([s_04a, s_04d, s_05i])
    db.flush()

    e_email = Element(project_id=proj.id, screen_id=s_04a.id, element_key="auth_recovery_input_email", name="Form Field", type="input", expected_copy="Email")
    e_btn = Element(project_id=proj.id, screen_id=s_04a.id, element_key="auth_recovery_btn_send_email", name="Primary", type="button", expected_copy="Send Recovery Email")
    e_title_4d = Element(project_id=proj.id, screen_id=s_04d.id, element_key="auth_recovery_sent_title", name="Got it!", type="text", expected_copy="Got it!")
    e_err_5i = Element(project_id=proj.id, screen_id=s_05i.id, element_key="auth_recovery_error_invalid_email", name="Invalid Email", type="validation", expected_copy="Invalid email address format")
    db.add_all([e_email, e_btn, e_title_4d, e_err_5i])
    db.flush()

    for el in (e_email, e_btn, e_title_4d, e_err_5i):
        db.add(
            Locator(
                project_id=proj.id, screen_id=el.screen_id, element_key=el.element_key,
                figma_element_name=el.name, figma_element_node_id=f"fn:{el.id}",
                platform="android", strategy="ACCESSIBILITY_ID", value=el.element_key,
                observed_content=el.expected_copy, provenance_status="figma_authoritative", source="figma_extracted",
            )
        )

    doc = DfdDocument(project_id=proj.id, name="Test DFD")
    db.add(doc)
    db.flush()
    ver = DfdVersion(
        project_id=proj.id, document_id=doc.id, version_no=1, filename="dfd.json", file_type="json",
        mime_type="application/json", size_bytes=10, sha256="abc", storage_path="dfd.json",
        extraction_status="extracted", approval_status="approved",
    )
    db.add(ver)
    db.flush()
    doc.approved_version_id = ver.id

    nf_start = NavFlow(
        project_id=proj.id, flow_key="start.on04a", from_screen_id=s_04a.id, to_screen_id=s_04a.id,
        steps_json=json.dumps({"kind": "flow_starting_point"}),
    )
    nf_err = NavFlow(
        project_id=proj.id, flow_key="dfd.err.05i", from_screen_id=s_04a.id, to_screen_id=s_05i.id,
        steps_json=json.dumps({
            "kind": "resolved_edge", "evidence": "approved_dfd",
            "trigger": {"type": "ON_CLICK", "label": "Invalid email format", "locatorId": None},
            "dfd_action": "tap", "dfd_edge_type": "error", "dfd_outcome": "negative",
        }),
    )
    db.add_all([nf_start, nf_err])
    db.flush()

    de_start = DfdNavigationEdge(
        project_id=proj.id, version_id=ver.id, seq=1, source_name="start", target_name=s_04a.name,
        action="unspecified", label="Launch", edge_type="navigation", is_start=True, status="approved", target_screen_id=s_04a.id,
    )
    de_err = DfdNavigationEdge(
        project_id=proj.id, version_id=ver.id, seq=2, source_name=s_04a.name, target_name=s_05i.name,
        action="tap", label="Invalid email format", edge_type="error", outcome="negative", status="approved",
        source_screen_id=s_04a.id, target_screen_id=s_05i.id, nav_flow_id=nf_err.id,
    )
    db.add_all([de_start, de_err])
    db.commit()

    # Reclassify stored DFD edge & reapply: MUST change action from 'tap' to 'validation_outcome'
    changed = reclassify_version_edges(db, ver)
    assert changed >= 1
    assert de_err.action == "validation_outcome"

    # Ensure build_nav_path_context resolves ON_04A -> ON_05I as 'input_and_submit', NEVER as 'tap'
    ctx = build_nav_path_context(db, proj.id, platform="android")
    path = resolve_launch_path(ctx, s_05i.id)
    assert path is not None and len(path) == 1
    steps = build_path_steps(ctx, path, s_05i.id)
    err_step = next(s for s in steps if s.get("to_screen_id") == s_05i.id)
    assert err_step["kind"] == "input_and_submit"
    assert err_step["input_fields"][0]["locator_key"] == "auth_recovery_input_email"
    assert err_step["input_fields"][0]["test_value"] == "invalid-email-format"

    # Script generation:
    # 1) UI verification on ON_04D_Forgot Password Email Input must NOT parse 'Input' from screen title into enter_text
    tc_ui_4d = TestCase(
        project_id=proj.id, case_id="AUTO-T-04D", module="Auth", screen_id=s_04d.id,
        scenario=s_04d.name, title="Verify consolidated UI elements on ON_04D_Forgot Password Email Input [ON_04D]",
        test_type="UI Verification", approval_status="approved",
        steps="1. Confirm ON_04D",
        expected_result="1. All applicable locator-supported UI elements on 'ON_04D_Forgot Password Email Input [ON_04D]' match design evidence",
        test_data=json.dumps({
            "actions": [],
            "assertions": [{"kind": "text", "locator_key": "auth_recovery_sent_title", "expected_copy": "Got it!"}],
        }),
    )
    # 2) Whitespace edge case on input must NOT assert Figma placeholder 'Email' via assert_text_contains
    tc_edge = TestCase(
        project_id=proj.id, case_id="AUTO-T-EDGE", module="Auth", screen_id=s_04a.id,
        scenario=s_04a.name, title="Verify whitespace edge handling for 'Email' on ON_04A",
        test_type="Field Validation", approval_status="approved",
        steps="Execution:\n1. Enter '   ' into Email\n2. Tap Submit",
        expected_result="1. Rejects whitespace",
        test_data=json.dumps({
            "actions": [
                {"kind": "input", "locator_key": "auth_recovery_input_email", "data": {"value": "   ", "partition": "whitespace_only_trim_check"}},
                {"kind": "tap", "locator_key": "auth_recovery_btn_send_email"},
            ],
            "assertions": [
                {"kind": "edge_behavior_verified", "locator_key": "auth_recovery_input_email", "expected_partition": "whitespace_only_trim_check"},
                {"kind": "no_crash_or_unexpected_nav", "screen_code": "ON_04A"},
            ],
        }),
    )
    db.add_all([tc_ui_4d, tc_edge])
    db.commit()

    sc_4d = generate_script_for_case(db, tc_ui_4d, platform="android")
    code_4d = read_script_content(sc_4d)
    assert sc_4d.syntax_valid is True
    assert "enter_text(" not in code_4d

    sc_edge = generate_script_for_case(db, tc_edge, platform="android")
    code_edge = read_script_content(sc_edge)
    assert sc_edge.syntax_valid is True
    assert "assert_text_contains(driver, 'ACCESSIBILITY_ID', 'auth_recovery_input_email', 'Email'" not in code_edge

    # Coverage audit returns real per-platform edge & requirement matrices without claiming 100%
    audit = audit_dfd_coverage(db, proj.id, version_id=ver.id)
    assert audit["dfd_edge_matrix"]["android"]["summary"]["applicable_documented_denominator"] == 1
    assert audit["dfd_edge_matrix"]["android"]["summary"]["missing"] == 1
