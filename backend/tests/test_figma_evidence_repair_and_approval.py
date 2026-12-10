"""Regression tests for deterministic Figma evidence extraction, independent branching,
suite-level TC-SEQ-001 traceability, automatic case repair/splitting, and granular approval."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import Base
from app.models import Element, NavFlow, Project, QAClarification, Screen, TestCase
from app.services.figma_screen_evidence import (
    extract_screen_design_evidence,
    format_test_data_summary,
)
from app.services.test_case_repair import repair_project_cases
from app.services.test_case_sequence import build_sequence_context, validate_sequence_case
from app.services.test_generator import approve_test_cases


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    db = Session()
    try:
        yield db
    finally:
        db.close()


def _seed_sprocket_subset(db):
    p = Project(name="Sprocket Regression", slug="sprocket-reg")
    db.add(p)
    db.flush()

    s_splash = Screen(project_id=p.id, screen_code="ON_06A", figma_node_id="1:1", name="ON_06A · Splash screen")
    s_onb1 = Screen(project_id=p.id, screen_code="ON_06B", figma_node_id="1:2", name="ON_06B · Welcome")
    s_login = Screen(project_id=p.id, screen_code="ON_03C", figma_node_id="1:3", name="ON_03C · Log In with Email")
    s_forgot = Screen(project_id=p.id, screen_code="ON_04A", figma_node_id="1:4", name="ON_04A · Forgot Password")
    s_inv_cred = Screen(project_id=p.id, screen_code="ON_05F", figma_node_id="1:5", name="ON_05F · Log In · Invalid credentials")
    s_home_in = Screen(project_id=p.id, screen_code="CR_01A", figma_node_id="1:6", name="CR_01A · Home · Logged in")
    s_inv_email = Screen(project_id=p.id, screen_code="ON_05A", figma_node_id="1:7", name="ON_05A · Sign Up · Invalid email")
    db.add_all([s_splash, s_onb1, s_login, s_forgot, s_inv_cred, s_home_in, s_inv_email])
    db.flush()

    # Elements for ON_05A (invalid email)
    db.add_all([
        Element(project_id=p.id, screen_id=s_inv_email.id, element_key="screen_name", name="Screen Name", type="text", expected_copy="05A_Sign Up - Invalid Email"),
        Element(project_id=p.id, screen_id=s_inv_email.id, element_key="full_name", name="Text", type="text", expected_copy="John Smith"),
        Element(project_id=p.id, screen_id=s_inv_email.id, element_key="email", name="Text", type="text", expected_copy="mysprocket@g"),
        Element(project_id=p.id, screen_id=s_inv_email.id, element_key="invalid_email", name="Invalid Email", type="text", expected_copy="Please enter valid email address"),
        Element(project_id=p.id, screen_id=s_inv_email.id, element_key="notes", name="Notes", type="text", expected_copy="Invalid email has been entered.\nSign Up button remains disabled."),
    ])
    # Elements for ON_05F (invalid credentials)
    db.add_all([
        Element(project_id=p.id, screen_id=s_inv_cred.id, element_key="screen_name", name="Screen Name", type="text", expected_copy="05F_Log In - Invalid Email and/or Password"),
        Element(project_id=p.id, screen_id=s_inv_cred.id, element_key="email", name="Text", type="text", expected_copy="mysprocket@gmail.com"),
        Element(project_id=p.id, screen_id=s_inv_cred.id, element_key="password", name="Text", type="text", expected_copy="**********"),
        Element(project_id=p.id, screen_id=s_inv_cred.id, element_key="invalid_cred", name="Invalid Email", type="text", expected_copy="Wrong email and/or password entered"),
        Element(project_id=p.id, screen_id=s_inv_cred.id, element_key="notes", name="Notes", type="text", expected_copy="Once all of the form fields are filled in, the Log In button becomes enabled."),
    ])
    # Elements for CR_01A (logged in home)
    db.add_all([
        Element(project_id=p.id, screen_id=s_home_in.id, element_key="ai_btn", name="Home Screen AI Button", type="button"),
        Element(project_id=p.id, screen_id=s_home_in.id, element_key="welcome", name="Welcome,", type="text", expected_copy="Welcome,"),
        Element(project_id=p.id, screen_id=s_home_in.id, element_key="quick_print", name="Quick Print", type="text", expected_copy="Quick Print"),
    ])
    # Minimal elements on other screens
    for sc in (s_splash, s_onb1, s_login, s_forgot):
        db.add(Element(project_id=p.id, screen_id=sc.id, element_key="title", name="Title", type="text", expected_copy=sc.name))

    # Launch screen QA approval
    db.add(QAClarification(
        project_id=p.id,
        question_key="nav-path:launch-screen",
        category="navigation",
        question="Launch screen?",
        status="approved",
        answer=s_splash.name,
        answer_meta_json=json.dumps({"screen_id": s_splash.id}),
    ))

    # Explicit nav graph with 3 independent branches from ON_03C
    flows = [
        NavFlow(project_id=p.id, flow_key="f1", from_screen_id=s_splash.id, to_screen_id=s_onb1.id, steps_json=json.dumps({
            "kind": "resolved_edge", "evidence": "figma_reaction",
            "trigger": {"type": "AFTER_TIMEOUT", "name": s_splash.name},
        })),
        NavFlow(project_id=p.id, flow_key="f2", from_screen_id=s_onb1.id, to_screen_id=s_login.id, steps_json=json.dumps({
            "kind": "resolved_edge", "evidence": "figma_reaction",
            "trigger": {"type": "ON_CLICK", "name": "Prototype · Log In with Email"},
        })),
        NavFlow(project_id=p.id, flow_key="f3", from_screen_id=s_login.id, to_screen_id=s_forgot.id, steps_json=json.dumps({
            "kind": "resolved_edge", "evidence": "figma_reaction",
            "trigger": {"type": "ON_CLICK", "name": "Prototype · Forgot password?"},
        })),
        NavFlow(project_id=p.id, flow_key="f4", from_screen_id=s_login.id, to_screen_id=s_inv_cred.id, steps_json=json.dumps({
            "kind": "resolved_edge", "evidence": "figma_reaction",
            "trigger": {"type": "ON_CLICK", "name": "Prototype · Log In · Show invalid credentials"},
        })),
        NavFlow(project_id=p.id, flow_key="f5", from_screen_id=s_login.id, to_screen_id=s_home_in.id, steps_json=json.dumps({
            "kind": "resolved_edge", "evidence": "qa_clarification",
            "condition": "after successful authentication",
            "test_data": {"credentials_state": "valid", "email_state": "valid"},
            "trigger": {"type": "ON_CLICK", "name": "Login"},
        })),
    ]
    db.add_all(flows)
    db.flush()
    return p, {
        "splash": s_splash, "onb1": s_onb1, "login": s_login,
        "forgot": s_forgot, "inv_cred": s_inv_cred, "home_in": s_home_in, "inv_email": s_inv_email,
    }


def test_figma_evidence_extracts_exact_test_data_and_validation_messages(db_session):
    p, sc = _seed_sprocket_subset(db_session)
    els_5a = db_session.query(Element).filter_by(screen_id=sc["inv_email"].id).all()
    ev_5a = extract_screen_design_evidence(sc["inv_email"], els_5a)
    td_5a = format_test_data_summary(ev_5a)
    assert td_5a["full_name"] == "John Smith"
    assert td_5a["email"] == "mysprocket@g"
    assert td_5a["email_format_valid"] is False
    assert td_5a["expected_validation_message"] == "Please enter valid email address"
    assert any("disabled" in r.lower() for r in td_5a["expected_button_states"])

    els_5f = db_session.query(Element).filter_by(screen_id=sc["inv_cred"].id).all()
    ev_5f = extract_screen_design_evidence(sc["inv_cred"], els_5f)
    td_5f = format_test_data_summary(ev_5f)
    assert td_5f["email"] == "mysprocket@gmail.com"
    assert td_5f["password_masked_in_figma"] is True
    assert "fixture" in td_5f["password_fixture_policy"].lower()
    assert td_5f["expected_validation_message"] == "Wrong email and/or password entered"


def test_independent_branches_never_raise_branch_order_blocker(db_session):
    p, sc = _seed_sprocket_subset(db_session)
    ctx = build_sequence_context(db_session, p.id)
    seq = ctx["sequence"]
    assert seq["ambiguities"] == []
    # ON_03C branches (ON_04A, ON_05F, CR_01A) must all resolve without branch_order blockers
    for key in ("forgot", "inv_cred", "home_in"):
        info = seq["screens"][sc[key].id]
        assert info["blockers"] == []
    # Execution order places recovery/negative before logged-in home
    order = seq["order"]
    assert order.index(sc["forgot"].id) < order.index(sc["home_in"].id)
    assert order.index(sc["inv_cred"].id) < order.index(sc["home_in"].id)


def test_repair_and_approve_all_splits_branches_and_passes_suite_coverage(db_session):
    p, sc = _seed_sprocket_subset(db_session)

    # Seed approved UI Verification cases for ON_03C and CR_01A
    for idx, s in enumerate((sc["login"], sc["home_in"], sc["inv_cred"]), start=101):
        db_session.add(TestCase(
            project_id=p.id,
            case_id=f"AUTO-UI-{idx:04d}",
            title=f"Verify UI presentation on {s.name}",
            test_type="UI Verification",
            screen_id=s.id,
            approval_status="approved",
            steps="Execution:\n1. Verify UI",
            expected_result="UI verified",
            test_data=json.dumps({"metadata": {"category": "ui"}}),
        ))

    # Seed legacy speculative Additional case on ON_03C and unconfirmed Screen Verification on CR_01A
    db_session.add(TestCase(
        project_id=p.id,
        case_id="AUTO-UI-0028",
        title=f"Additional coverage on {sc['login'].name} (positive, negative, interruption, platform)",
        test_type="Additional",
        screen_id=sc["login"].id,
        approval_status="draft",
        steps="Execution:\n1. BLOCKED — confirm individual actions",
        expected_result="Pending approved expected behavior",
        test_data=json.dumps({"metadata": {"generation_evidence": "unconfirmed_behavior", "category": "additional"}}),
    ))
    db_session.add(TestCase(
        project_id=p.id,
        case_id="AUTO-UI-0002",
        title=f"Verify interactive elements on {sc['home_in'].name}",
        test_type="Screen Verification",
        screen_id=sc["home_in"].id,
        approval_status="draft",
        steps="Execution:\n1. BLOCKED — confirm individual actions",
        expected_result="Pending approved expected behavior",
        test_data=json.dumps({"metadata": {"generation_evidence": "unconfirmed_behavior", "category": "functional"}}),
    ))
    db_session.commit()

    res = approve_test_cases(db_session, p.id, approve_all_drafts=True, status="approved", user_email="qa@test.local")
    assert res["nav_path_rejected"] == []
    assert res["repair_summary"]["repaired_count"] == 2
    # ON_03C had 3 independent branches: 1 repaired in place (AUTO-UI-0028) + 2 split child cases
    assert res["repair_summary"]["created_count"] == 2
    assert res["updated"] == 4
    assert "AUTO-UI-0028" in res["case_ids"]
    assert "AUTO-UI-0002" in res["case_ids"]

    # Verify suite-level TC-SEQ-001 scope on focused functional cases
    ctx = build_sequence_context(db_session, p.id)
    tc28 = db_session.query(TestCase).filter_by(case_id="AUTO-UI-0028").one()
    sv = validate_sequence_case(ctx, tc28)
    assert sv["status"] == "complete"
    assert sv["element_coverage_scope"] == "suite_level_ui_case"
    # Verify automation remains unverified/needs_locators
    assert tc28.automation_readiness == "draft|needs_locators"
