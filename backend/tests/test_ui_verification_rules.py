"""Regression tests for UI-LOC-001 (permanent global locator-driven UI verification rules)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.database import Base
from app.models import Element, Locator, Project, Screen, TestCase
from app.services.script_generator import _compile_semantic_script
from app.services.test_case_sequence import build_sequence_context
from app.services.ui_verification_rules import reconcile_case_ui_rules


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    with Session() as db:
        yield db


def _seed_ui_project(db, *, include_locator: bool = True):
    p = Project(name="Generic UI App", slug="generic-ui-app")
    db.add(p)
    db.flush()
    s1 = Screen(project_id=p.id, screen_code="S01", figma_node_id="1:1", name="Launch")
    s2 = Screen(project_id=p.id, screen_code="S02", figma_node_id="1:2", name="Welcome")
    db.add_all([s1, s2])
    db.flush()
    el_with_loc = Element(
        project_id=p.id, screen_id=s2.id, element_key="welcome_title", name="Title", type="text",
        figma_component_node="1:10", expected_copy="Hello World",
    )
    el_no_loc = Element(
        project_id=p.id, screen_id=s2.id, element_key="static_badge", name="Badge", type="text",
        figma_component_node="1:11", expected_copy="Badge",
    )
    db.add_all([el_with_loc, el_no_loc])
    locs = []
    if include_locator:
        l1 = Locator(
            project_id=p.id, screen_id=s2.id, platform="android",
            element_key="welcome_title", strategy="ID", value="welcome_title",
            observed_content="Hello World", figma_element_node_id="1:10",
            source="figma_extract", provenance_status="figma_authoritative",
        )
        db.add(l1)
        locs.append(l1)
    tc = TestCase(
        project_id=p.id,
        screen_id=s2.id,
        case_id="TC-UI-001",
        module="Onboarding",
        title="Verify consolidated UI elements on Welcome",
        test_type="UI Verification",
        approval_status="approved",
        steps=(
            "Navigation:\n"
            "1. Initialize clean app state (clean_run_start)\n"
            "2. Launch the application\n"
            "3. Wait for and verify 'Launch' is displayed [launch_logo]\n"
            "4. Wait for and verify 'Welcome' is displayed [welcome_title]\n\n"
            "Execution:\n"
            "1. Confirm screen 'Welcome' is displayed (soft assertions enabled via SoftAssertionCollector)\n"
            "2. [SoftAssert/Manual] Verify 'Badge' (text) displays text 'Badge' (locator missing in Figma)\n"
            "3. [SoftAssert/Appium] Verify 'Title' (id='welcome_title') is visible with text 'Hello World'\n"
            "4. [TC-SEQ-001] Verify all 2 Figma elements of 'Welcome' with SoftAssertionCollector (1 with Figma locator, 1 locator missing in Figma — blocked for automation; see element verification list)"
        ),
        expected_result=(
            "Navigation path (NAV-PATH-001):\n"
            "1. App is closed\n"
            "2. App starts\n"
            "3. 'Launch' is displayed\n"
            "4. 'Welcome' is displayed\n\n"
            "Test results:\n"
            "1. All mandatory documented UI elements on 'Welcome' match design evidence; record PASS/FAIL/SKIP per element before overall result\n"
            "2. 'Badge' displays exact text 'Badge'\n"
            "3. 'Title' displays exact text 'Hello World'"
        ),
        test_data=json.dumps({
            "category": "ui",
            "assertions": [
                {"kind": "text", "method": "manual_missing_locator", "element_name": "Badge", "expected_copy": "Badge"},
                {"kind": "text", "method": "appium", "element_name": "Title", "locator_key": "welcome_title", "automation_id": "welcome_title", "expected_copy": "Hello World"},
            ],
            "metadata": {"category": "ui"},
        }),
    )
    db.add(tc)
    db.commit()
    return p, s2, locs, tc


def test_reconcile_ui_case_drops_missing_locator_and_nav_expected(db_session):
    p, s2, locs, tc = _seed_ui_project(db_session, include_locator=True)
    ctx = build_sequence_context(db_session, p.id, platform="android")
    res = reconcile_case_ui_rules(tc, ctx=ctx)
    assert res["changed"] is True
    assert tc.approval_status == "approved"
    # RULE 1 & RULE 2: no manual missing-locator steps or comments
    assert "SoftAssert/Manual" not in tc.steps
    assert "locator missing in Figma — blocked for automation" not in tc.steps
    assert "welcome_title" in tc.steps
    # RULE 3: no intermediate NAV-PATH-001 verification in Expected Results
    assert "Navigation path (NAV-PATH-001):" not in tc.expected_result
    assert "'Launch' is displayed" not in tc.expected_result
    assert "'Badge' displays exact text 'Badge'" not in tc.expected_result
    assert "'Title' displays exact text 'Hello World'" in tc.expected_result
    # Informational metadata preserved
    meta = json.loads(tc.test_data)["metadata"]
    assert meta["excluded_without_locator_count"] == 1
    assert meta["coverage_status"] == "locators_available"

    # Script generation: Design Ready, 0 manual checks, 0 BLOCKED FOR AUTOMATION comments
    content, sem = _compile_semantic_script(
        tc,
        locs,
        [],
        kind="screen_verification",
        nav_gate={"status": "complete", "validation": {"path": [{"kind": "verify_screen", "screen_id": s2.id, "anchors": [["ID", "welcome_title", "welcome_title"]]}]}, "reasons": []},
        seq_gate={"status": "complete", "elements": [], "reasons": []},
        screen_locs_by_id={s2.id: locs},
        platform="android",
    )
    assert not sem["blocked"]
    assert sem["manual_checks"] == []
    assert sem["automation_classification"] == "Automatable"
    assert "BLOCKED FOR AUTOMATION" not in content
    assert "Manual verification" not in content
    assert "Navigation path (NAV-PATH-001):" not in content


def test_zero_locatable_ui_elements_never_emits_empty_passing_test(db_session):
    p, s2, locs, tc = _seed_ui_project(db_session, include_locator=False)
    td = json.loads(tc.test_data)
    td["assertions"] = [a for a in td["assertions"] if a["method"] == "manual_missing_locator"]
    tc.test_data = json.dumps(td)
    db_session.commit()

    content, sem = _compile_semantic_script(
        tc,
        [],
        [],
        kind="screen_verification",
        nav_gate={"status": "complete", "validation": {"path": []}, "reasons": []},
        seq_gate={"status": "complete", "elements": [], "reasons": []},
        screen_locs_by_id={s2.id: []},
        platform="android",
    )
    assert sem["blocked"] is True
    assert sem["coverage_status"] == "no_automated_ui_coverage"
    assert "No automated UI verification coverage is available" in content
    assert sem["excluded_ui_elements"][0]["target"] == "Badge"


def test_critical_non_ui_missing_locator_still_fails_closed(db_session):
    p, s2, locs, tc = _seed_ui_project(db_session, include_locator=False)
    tc.test_type = "Functional"
    tc.test_data = json.dumps({
        "category": "functional",
        "actions": [{"kind": "tap", "locator_key": "missing_action_btn"}],
        "assertions": [{"kind": "visible", "locator_key": "missing_result_label"}],
    })
    db_session.commit()

    content, sem = _compile_semantic_script(
        tc,
        [],
        [],
        kind="functional",
        nav_gate={"status": "complete", "validation": {"path": []}, "reasons": []},
        seq_gate={"status": "complete", "elements": [], "reasons": []},
        screen_locs_by_id={s2.id: []},
        platform="android",
    )
    assert sem["blocked"] is True
    assert "missing_action_btn" in sem["missing_locators"] or "missing_result_label" in sem["missing_locators"]
