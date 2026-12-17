"""Regression: destination QA reconcile must not attach Home oracles to pre-input state cases."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Project, Screen, TestCase
from app.services.test_case_rule_reconcile import (
    _is_pre_submit_control_state_case,
    repair_pre_submit_destination_misapplication,
    reconcile_approved_destination_clarifications,
)


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    with Session() as session:
        yield session
    engine.dispose()


def test_pre_submit_state_case_detected(db):
    project = Project(name="P", slug="p-pre-submit")
    db.add(project)
    db.flush()
    screen = Screen(project_id=project.id, screen_code="ON_02C__1:2", name="Sign Up Email", figma_node_id="1:2")
    db.add(screen)
    db.flush()
    td = {
        "assertions": [{"kind": "visible_and_disabled", "locator_key": "auth_signup_btn_submit"}],
        "actions": [],
        "expected_screens": ["CR_01A__26:16263"],
        "metadata": {
            "qa_destination_rule_id": 1767,
            "qa_destination_resolution_source": "Manual QA Approval",
            "permission_handling_required": True,
        },
    }
    case = TestCase(
        project_id=project.id,
        case_id="AUTO-UI-0347",
        screen_id=screen.id,
        title="Verify Sign Up Button state before name, email and password have input",
        expected_result="1. Sign Up Button is inactive until input.\n- App navigates to CR_01A.",
        steps=(
            "Navigation:\n1. Initialize clean app state\n2. Launch\nExecution:\n"
            "1. If a native permission popup appears, handle the user choice.\n"
            "2. If a system permission popup appears before reaching Home, tap Allow and verify logged-in Home."
        ),
        test_data=json.dumps(td),
        test_type="Functional",
        approval_status="approved",
    )
    db.add(case)
    db.flush()
    assert _is_pre_submit_control_state_case(case, td)
    result = repair_pre_submit_destination_misapplication(db, project.id)
    assert result["updated_cases"] == ["AUTO-UI-0347"]
    db.refresh(case)
    repaired = json.loads(case.test_data)
    assert repaired["expected_screens"] == ["ON_02C__1:2"]
    assert all(a.get("kind") != "screen_visible" for a in repaired.get("assertions") or [])
    assert "CR_01A" not in (case.expected_result or "")
    meta = repaired.get("metadata") or {}
    assert "qa_destination_rule_id" not in meta
    assert "qa_destination_resolution_source" not in meta
    assert meta["permission_handling_required"] is True
    assert "native permission popup appears, handle the user choice" in case.steps.lower()
    assert "system permission popup appears before reaching home" not in case.steps.lower()


def test_explicit_qa_case_id_skips_pre_submit_state(db):
    project = Project(name="P2", slug="p2-pre-submit")
    db.add(project)
    db.flush()
    screen = Screen(project_id=project.id, screen_code="ON_02C__1:2", name="Sign Up", figma_node_id="1:2")
    home = Screen(project_id=project.id, screen_code="CR_01A__26:16263", name="Home", figma_node_id="3:3")
    db.add_all([screen, home])
    db.flush()
    td = {"assertions": [{"kind": "visible_and_disabled", "locator_key": "auth_signup_btn_submit"}], "actions": []}
    case = TestCase(
        project_id=project.id,
        case_id="AUTO-UI-0347",
        screen_id=screen.id,
        title="Verify Sign Up Button state before name, email and password have input",
        expected_result="Button inactive until input.",
        test_data=json.dumps(td),
        test_type="Functional",
        approval_status="approved",
    )
    db.add(case)
    from app.models import QAClarification

    db.add(
        QAClarification(
            project_id=project.id,
            screen_id=screen.id,
            question_key="scenario-evidence-conflict:test",
            category="business_logic",
            status="approved",
            question="?",
            answer=(
                "When the user taps Sign Up and passes checks, navigate to CR_01A_Home - Logged In. "
                "Revise AUTO-UI-0347 accordingly."
            ),
        )
    )
    db.flush()
    reconcile_approved_destination_clarifications(db, project.id)
    db.refresh(case)
    data = json.loads(case.test_data)
    assert "CR_01A" not in (case.expected_result or "")
    assert all(a.get("kind") != "screen_visible" for a in data.get("assertions") or [])
