"""Regression tests for generic validation-oracle QA clarification lifecycle."""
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
from app.models import GeneratedScript, Locator, Project, QAClarification, Screen, TestCase
from app.services.qa_clarifications import answer_clarification
from app.services.script_generator import _compile_semantic_script
from app.services.validation_oracles import (
    ensure_validation_oracle_clarifications,
    find_approved_validation_oracle,
    flow_group_for_case,
    parse_validation_oracle_answer,
)


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    with Session() as db:
        yield db


def _seed_project(db):
    project = Project(name="Demo Generic App", slug="demo-generic-app")
    db.add(project)
    db.flush()
    sc = Screen(project_id=project.id, screen_code="F01", figma_node_id="1:1", name="Sample Form Screen")
    db.add(sc)
    db.flush()
    inp = Locator(
        project_id=project.id,
        screen_id=sc.id,
        platform="android",
        element_key="form_account_input_name",
        strategy="ID",
        value="form_account_input_name",
        source="figma_extract",
        provenance_status="figma_authoritative",
    )
    btn = Locator(
        project_id=project.id,
        screen_id=sc.id,
        platform="android",
        element_key="form_account_btn_submit",
        strategy="ID",
        value="form_account_btn_submit",
        source="figma_extract",
        provenance_status="figma_authoritative",
    )
    err = Locator(
        project_id=project.id,
        screen_id=sc.id,
        platform="android",
        element_key="form_account_error_invalid",
        strategy="ACCESSIBILITY_ID",
        value="form_account_error_invalid",
        observed_content="Invalid account value",
        source="figma_extract",
        provenance_status="figma_authoritative",
    )
    db.add_all([inp, btn, err])
    tc = TestCase(
        project_id=project.id,
        screen_id=sc.id,
        case_id="TC-VAL-001",
        module="Account",
        title="Verify empty input rejected for Name",
        test_type="Field Validation",
        approval_status="approved",
        test_data=json.dumps({
            "actions": [
                {"kind": "input", "locator_key": "form_account_input_name", "data": {"value": "", "partition": "empty_required_field"}},
                {"kind": "tap", "locator_key": "form_account_btn_submit"},
            ],
            "assertions": [
                {"kind": "validation_error_displayed", "locator_key": "form_account_input_name", "expected_partition": "empty_required_field"},
                {"kind": "stays_on_screen", "screen_code": "F01"},
            ],
        }),
    )
    db.add(tc)
    db.flush()
    script = GeneratedScript(
        project_id=project.id,
        case_id=tc.case_id,
        platform="android",
        script_kind="negative",
        file_path="tmp/test_tc_val_001.py",
        content_hash="abc",
        syntax_valid=True,
        syntax_message="OK",
        semantic_json=json.dumps({
            "blocked": True,
            "blocked_reasons": ["1 unsupported/manual step(s): Behavioral assertion 'validation_error_displayed' (empty_required_field) requires approved expected oracle/validation message locator for automated execution"],
            "unsupported_steps": ["Behavioral assertion 'validation_error_displayed' (empty_required_field) requires approved expected oracle/validation message locator for automated execution"],
        }),
    )
    db.add(script)
    db.commit()
    return project, sc, [inp, btn, err], tc, script


def test_ensure_validation_oracle_clarifications_groups_and_is_idempotent(db_session):
    project, sc, locs, tc, script = _seed_project(db_session)

    first = ensure_validation_oracle_clarifications(db_session, project.id, platform="android")
    db_session.commit()
    assert first["created_count"] == 1
    assert first["resolved_by_existing_qa_count"] == 0

    row = db_session.get(QAClarification, first["created_ids"][0])
    assert row is not None
    assert row.question_key == "validation:empty_required_field:form_account"
    assert row.status == "open"
    evidence = json.loads(row.evidence_json)
    assert evidence["validation_rule"] == "empty_required_field"
    assert "form_account_input_name" in evidence["affected_fields"]
    assert "Sample Form Screen" in evidence["affected_screens"]
    assert "TC-VAL-001" in evidence["affected_case_ids"]
    assert script.id in evidence["linked_script_ids"]

    # Repeated call is completely idempotent — zero duplicate questions
    second = ensure_validation_oracle_clarifications(db_session, project.id, platform="android")
    db_session.commit()
    assert second["created_count"] == 0
    assert second["updated_count"] == 0


def test_approved_disabled_submit_resolves_script_assertion(db_session):
    project, sc, locs, tc, script = _seed_project(db_session)
    ensure_validation_oracle_clarifications(db_session, project.id, platform="android")
    db_session.commit()

    row = db_session.query(QAClarification).filter_by(project_id=project.id).one()
    res = answer_clarification(
        db_session,
        project.id,
        row.id,
        answer="Submit button (form_account_btn_submit) stays disabled",
        approve=True,
        actor="qa@test.local",
    )
    assert res["status"] == "approved"
    assert res["propagation"]["status"] == "applied"

    no_err_locs = [l for l in locs if "error" not in l.element_key]
    content, semantic = _compile_semantic_script(
        tc,
        no_err_locs,
        [],
        kind="negative",
        nav_gate={
            "status": "complete",
            "validation": {"path": [{"kind": "verify_screen", "screen_id": sc.id, "locators": [["ID", "form_account_input_name", "form_account_input_name"]]}]},
            "reasons": [],
        },
        seq_gate={"status": "complete", "elements": [], "reasons": []},
        screen_locs_by_id={sc.id: no_err_locs},
        approved_validation_rows=[row],
        platform="android",
    )
    assert not semantic["blocked"]
    assert "assert_disabled(" in content
    assert "'form_account_btn_submit'" in content
    assert semantic["validation_oracles_used"][0]["kind"] == "disabled_control"


def test_inline_error_without_real_locator_never_fabricates(db_session):
    project, sc, locs, tc, script = _seed_project(db_session)
    row = QAClarification(
        project_id=project.id,
        question_key="validation:empty_required_field:form_account",
        category="business_logic",
        question="What happens?",
        status="approved",
        answer="Inline error message is displayed (specify exact text / locator ID)",
        options_json=json.dumps([
            {"label": "Inline error message is displayed (specify exact text / locator ID)", "value": "inline_error"},
        ]),
    )
    db_session.add(row)
    db_session.commit()

    parsed = parse_validation_oracle_answer(row, own_screen_locs=locs, all_active_by_value={})
    assert parsed is None


def test_approved_error_locator_resolves_with_copy(db_session):
    project, sc, locs, tc, script = _seed_project(db_session)
    row = QAClarification(
        project_id=project.id,
        question_key="validation:missing_at_and_domain:form_account",
        category="business_logic",
        question="What happens?",
        status="approved",
        answer="Shows form_account_error_invalid ('Invalid account value')",
        options_json=json.dumps([
            {"label": "Shows form_account_error_invalid ('Invalid account value')", "value": "form_account_error_invalid"},
        ]),
    )
    db_session.add(row)
    db_session.commit()
    by_val = {l.value.lower(): [l] for l in locs}
    fg = flow_group_for_case(locator_key="form_account_input_name", screen_locs=locs, screen=sc, module="Account")
    oracle = find_approved_validation_oracle(
        approved_rows=[row],
        case_id=tc.case_id,
        partition="missing_at_and_domain",
        flow_group=fg,
        own_screen_locs=locs,
        all_active_by_value=by_val,
    )
    assert oracle is not None
    assert oracle["kind"] == "error_locator"
    assert oracle["locator_value"] == "form_account_error_invalid"
    assert oracle["expected_copy"] == "Invalid account value"
