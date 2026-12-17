from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Element, GeneratedScript, Locator, Project, Screen, TestCase
from app.services.automation_eligibility import (
    _case_locator_requirements,
    classify_case_eligibility,
    evaluate_platform_locator_eligibility,
    recalculate_project_eligibility,
)
from app.services.requirement_scenario_resolver import _derive_observable_state_recipe, _locator_recipe
from app.services.script_generator import _case_content_sig, generate_scripts, is_script_stale
from app.services.script_readiness import ScriptReadinessStatus, _missing_required_fixtures, compute_script_readiness


def _db(path: Path):
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _seed(db):
    project = Project(name="Platform Fixture", slug="platform-fixture")
    db.add(project)
    db.flush()
    screen = Screen(project_id=project.id, screen_code="SH_01", name="Shared Screen", figma_node_id="1:1")
    db.add(screen)
    db.flush()
    case = TestCase(
        project_id=project.id,
        screen_id=screen.id,
        case_id="TC-PLATFORM-001",
        title="Submit shared form",
        module="Shared",
        test_type="Functional",
        approval_status="approved",
        automation_tag="Automatable",
        test_data=json.dumps({
            "required_locator_keys": ["submit_button"],
            "actions": [{"kind": "tap", "locator_key": "submit_button"}],
            "assertions": [{"kind": "visible", "locator_key": "submit_button"}],
        }),
    )
    db.add(case)
    for platform, value in (("android", "submit_button"), ("ios", "submit_button")):
        db.add(Locator(
            project_id=project.id,
            screen_id=screen.id,
            case_id=case.case_id,
            element_key="submit_button",
            platform=platform,
            strategy="ACCESSIBILITY_ID",
            value=value,
            source="figma_extract",
            verification_status="figma_extracted",
            provenance_status="figma_authoritative",
        ))
    db.commit()
    return project, screen, case


def test_locator_eligibility_is_independent_by_platform(tmp_path):
    db = _db(tmp_path / "eligibility.db")
    try:
        project, _, case = _seed(db)
        assert evaluate_platform_locator_eligibility(db, case, platform="android")["status"] == "Automatable"
        assert evaluate_platform_locator_eligibility(db, case, platform="ios")["status"] == "Automatable"
        db.query(Locator).filter_by(project_id=project.id, platform="ios").delete()
        db.commit()
        recalc = recalculate_project_eligibility(db, project.id)
        assert evaluate_platform_locator_eligibility(db, case, platform="android")["status"] == "Automatable"
        assert evaluate_platform_locator_eligibility(db, case, platform="ios")["status"] == "Pending Locators"
        assert recalc["by_platform"]["android"]["Automatable"] == 1
        assert recalc["by_platform"]["ios"]["Pending Locators"] == 1
        assert case.automation_tag == "Pending Locators"
    finally:
        db.close()


def test_transition_requires_only_the_final_screen_locator_per_platform(tmp_path):
    db = _db(tmp_path / "transition_target_anchor.db")
    try:
        project, screen, case = _seed(db)
        case.test_type = "Transition"
        db.query(Locator).filter_by(project_id=project.id, platform="ios").delete()
        db.commit()

        android = evaluate_platform_locator_eligibility(db, case, platform="android")
        ios = evaluate_platform_locator_eligibility(db, case, platform="ios")
        assert android["status"] == "Automatable"
        assert ios["status"] == "Pending Locators"
        target = next(
            item for item in ios["missing_locator_targets"]
            if item.get("classification") == "required_target_screen_anchor"
        )
        assert target["screen_id"] == screen.id
        assert target["figma_node_id"] == screen.figma_node_id
        assert "final target screen" in target["reason"]
    finally:
        db.close()


def test_outcome_assertion_locator_is_scoped_to_its_explicit_screen(tmp_path):
    db = _db(tmp_path / "outcome_screen_locator.db")
    try:
        project, source, case = _seed(db)
        outcome = Screen(
            project_id=project.id,
            screen_code="ERR_01",
            name="Error State",
            figma_node_id="1:2",
        )
        db.add(outcome)
        db.flush()
        db.add(Locator(
            project_id=project.id,
            screen_id=outcome.id,
            case_id=case.case_id,
            element_key="error_message",
            platform="android",
            strategy="ACCESSIBILITY_ID",
            value="error_message",
            source="figma_extract",
            verification_status="figma_extracted",
            provenance_status="figma_authoritative",
        ))
        case.test_data = json.dumps({
            "assertions": [{
                "kind": "text",
                "locator_key": "error_message",
                "screen_code": "ERR_01",
                "expected_copy": "Request failed",
            }],
        })
        db.commit()

        from app.services.navigation_completeness import build_nav_path_context

        nav_ctx = build_nav_path_context(db, project.id, platform="android")
        keys, _elements = _case_locator_requirements(
            db, case, "android", nav_ctx=nav_ctx, nav_validation={"expected_path_steps": []}
        )
        result = next(item for item in keys if item["key"] == "error_message")
        assert result["screen_id"] == outcome.id
        assert result["screen_id"] != source.id
    finally:
        db.close()


def test_case_scoped_qa_dependency_is_not_reported_as_locator_ready(tmp_path):
    db = _db(tmp_path / "qa_block.db")
    try:
        _, _, case = _seed(db)
        case.automation_tag = "Blocked by QA"
        case.automation_readiness = "Blocked by QA: QA-1924"
        case.test_data = json.dumps({
            "required_locator_keys": ["submit_button"],
            "actions": [{"kind": "tap", "locator_key": "submit_button"}],
            "assertions": [{"kind": "visible", "locator_key": "submit_button"}],
            "metadata": {"qa_blocking_ids": [1924]},
        })
        db.commit()
        result = evaluate_platform_locator_eligibility(db, case, platform="android")
        assert result["status"] == "Blocked by QA"
        assert result["eligible"] is False
        assert result["qa_blocking_ids"] == [1924]
        assert result["missing_locator_targets"] == []
        classification = classify_case_eligibility(db, case, platform="android")
        assert classification["execution_readiness"] == "Blocked"
        assert classification["missing_dependency"] == "Approved QA clarification(s): QA-1924"
    finally:
        db.close()


def test_explicit_manual_execution_is_not_reported_as_pending_locator(tmp_path):
    db = _db(tmp_path / "manual_only.db")
    try:
        _, _, case = _seed(db)
        case.automation_tag = "Manual Only"
        case.test_data = json.dumps({
            "required_locator_keys": ["submit_button"],
            "actions": [],
            "assertions": [],
            "metadata": {"manual_execution_required": True, "automation_feasibility": "Manual Only"},
        })
        db.commit()
        result = evaluate_platform_locator_eligibility(db, case, platform="android")
        assert result["status"] == "Manual Only"
        assert result["eligible"] is False
        assert result["missing_locator_targets"] == []
    finally:
        db.close()


def test_script_readiness_stays_blocked_for_case_scoped_qa_dependency(tmp_path):
    db = _db(tmp_path / "script_qa_block.db")
    try:
        project, _, case = _seed(db)
        case.test_data = json.dumps({"metadata": {"qa_blocking_ids": [1925]}})
        script = GeneratedScript(
            project_id=project.id,
            case_id=case.case_id,
            platform="android",
            script_kind="functional",
            file_path="pending.py",
            content_hash="0" * 64,
            syntax_valid=True,
            semantic_json="{}",
        )
        db.add(script)
        db.commit()
        # Unknown QA id (no clarification row) remains blocking until metadata is cleared.
        assert compute_script_readiness(db, script) == ScriptReadinessStatus.BLOCKED
    finally:
        db.close()


def test_script_readiness_manual_only_not_counted_as_blocked(tmp_path):
    db = _db(tmp_path / "script_manual_only.db")
    try:
        project, _, case = _seed(db)
        case.automation_tag = "Manual Only"
        case.automation_readiness = "Manual Only"
        script = GeneratedScript(
            project_id=project.id,
            case_id=case.case_id,
            platform="android",
            script_kind="functional",
            file_path="manual.py",
            content_hash="0" * 64,
            syntax_valid=True,
            syntax_message="outdated:case_revised",
            semantic_json="{}",
        )
        db.add(script)
        db.commit()
        assert compute_script_readiness(db, script) == ScriptReadinessStatus.NO_AUTOMATED_UI_COVERAGE
    finally:
        db.close()


def test_open_qa_blocking_ids_ignores_approved_clarifications(tmp_path):
    from app.models import QAClarification
    from app.services.script_readiness import _open_qa_blocking_ids

    db = _db(tmp_path / "script_qa_approved.db")
    try:
        project, _, _case = _seed(db)
        approved = QAClarification(
            project_id=project.id,
            question_key="unit:approved-qa",
            category="integration",
            question="Resolved product gap?",
            status="approved",
            answer="INSUFFICIENT_EVIDENCE",
        )
        open_qa = QAClarification(
            project_id=project.id,
            question_key="unit:open-qa",
            category="integration",
            question="Still open?",
            status="open",
        )
        db.add_all([approved, open_qa])
        db.commit()
        assert _open_qa_blocking_ids(db, project.id, [approved.id]) == []
        assert _open_qa_blocking_ids(db, project.id, [approved.id, open_qa.id]) == [open_qa.id]
        assert _open_qa_blocking_ids(db, project.id, [999999]) == [999999]
    finally:
        db.close()


def test_script_staleness_uses_case_content_signature_before_row_timestamps(tmp_path):
    db = _db(tmp_path / "script_content_signature.db")
    try:
        project, _, case = _seed(db)
        path = tmp_path / "existing.py"
        path.write_text("# valid preserved script\n", encoding="utf-8")
        script = GeneratedScript(
            project_id=project.id,
            case_id=case.case_id,
            platform="android",
            script_kind="functional",
            file_path=str(path),
            content_hash="unused-in-this-staleness-check",
            syntax_valid=True,
            semantic_json=json.dumps({"case_content_sig": _case_content_sig(case)}),
            updated_at=datetime.now(timezone.utc) - timedelta(minutes=10),
        )
        case.updated_at = datetime.now(timezone.utc)
        assert is_script_stale(case, script) is False
        case.expected_result = "A materially different expected result"
        assert is_script_stale(case, script) is True
    finally:
        db.close()


def test_script_generation_can_create_both_platform_bundles_without_device(tmp_path, monkeypatch):
    db = _db(tmp_path / "scripts.db")
    try:
        project, _, _ = _seed(db)
        monkeypatch.setattr("app.services.script_generator.project_platform_dir", lambda _project, platform: tmp_path / platform)
        created = []
        for platform in ("android", "ios"):
            created.extend(generate_scripts(db, project_id=project.id, platform=platform, bulk_all=True))
        assert {row.platform for row in created} == {"android", "ios"}
        assert all(Path(row.file_path).is_file() for row in created)
    finally:
        db.close()


def test_evidence_state_recipe_accepts_must_remain_disabled_wording(tmp_path):
    db = _db(tmp_path / "must_remain.db")
    try:
        project = Project(name="Must Remain", slug="must-remain")
        db.add(project)
        db.flush()
        screen = Screen(project_id=project.id, screen_code="ON_02C", name="Sign Up", figma_node_id="1:2")
        db.add(screen)
        db.flush()
        for platform, value in (("android", "auth_signup_btn_submit"),):
            db.add(Locator(
                project_id=project.id,
                screen_id=screen.id,
                element_key="auth_signup_btn_submit",
                platform=platform,
                strategy="ID",
                value=value,
                source="figma_extract",
                verification_status="figma_extracted",
                provenance_status="figma_authoritative",
            ))
        db.commit()
        spec = {
            "source_quotes": [
                "If any field is empty or contains invalid input, the Sign Up button must remain disabled.",
            ],
            "expected_results": [
                "Sign Up button transitions to / remains disabled when any field is empty or contains invalid input.",
            ],
            "title": "Verify Sign Up button is disabled when any field is empty or contains invalid input",
        }
        recipe = _derive_observable_state_recipe(db, project.id, screen, ["android"], spec)
        assert recipe == {
            "actions": [],
            "assertions": [{"kind": "visible_and_disabled", "locator_key": "auth_signup_btn_submit", "mandatory": True}],
            "locator_keys": ["auth_signup_btn_submit"],
        }
    finally:
        db.close()


def test_evidence_state_recipe_uses_android_locator_without_requiring_ios(tmp_path):
    db = _db(tmp_path / "evidence_recipe.db")
    try:
        project, screen, _ = _seed(db)
        locator = db.query(Locator).filter_by(project_id=project.id, platform="android").one()
        locator.element_key = "submit_button"
        spec = {
            "source_quotes": ["Submit button (submit_button) remains disabled until required values are entered."],
            "expected_results": ["Submit button transitions to / remains disabled when the documented condition applies."],
            "subject": "Submit button",
        }
        db.query(Locator).filter_by(project_id=project.id, platform="ios").delete()
        db.flush()
        recipe = _derive_observable_state_recipe(db, project.id, screen, ["android", "ios"], spec)
        assert recipe == {
            "actions": [],
            "assertions": [{"kind": "visible_and_disabled", "locator_key": "submit_button", "mandatory": True}],
            "locator_keys": ["submit_button"],
        }
        resolved = _locator_recipe(db, project.id, screen.id, ["android", "ios"], recipe)
        assert resolved is not None
        assert resolved[1][0]["automation_id"] == "submit_button"
    finally:
        db.close()


def test_missing_recipe_is_not_misclassified_as_manual_only(tmp_path):
    db = _db(tmp_path / "pending_recipe.db")
    try:
        project, _, case = _seed(db)
        payload = json.loads(case.test_data)
        payload.update({"actions": [], "assertions": [], "automation_feasible": "Manual Only"})
        payload["metadata"] = {
            "automation_feasibility": "Manual Only",
            "automation_recipe_available": False,
        }
        case.test_data = json.dumps(payload)
        db.commit()

        result = evaluate_platform_locator_eligibility(db, case, platform="android")
        assert result["status"] == "Pending Automation Recipe"
        assert "not a Manual Only determination" in result["reason"]
        recalc = recalculate_project_eligibility(db, project.id)
        assert recalc["by_platform"]["android"]["Pending Automation Recipe"] == 1
        assert recalc["by_platform"]["android"].get("Manual Only", 0) == 0
        assert case.automation_tag == "Pending Automation Recipe"
    finally:
        db.close()


def test_unregistered_email_requires_an_explicit_approved_fixture(tmp_path):
    db = _db(tmp_path / "unregistered_fixture.db")
    try:
        _, _, case = _seed(db)
        payload = json.loads(case.test_data)
        payload["case_specific_data"] = {"email": {"fixture_ref": "FIXTURE_UNREGISTERED_EMAIL"}}
        case.test_data = json.dumps(payload)
        db.flush()

        assert _missing_required_fixtures(db, case, SimpleNamespace(semantic_json="{}")) == [
            "FIXTURE_UNREGISTERED_EMAIL"
        ]
        assert db.info["_script_fixture_missing"]
    finally:
        db.close()


def test_unregistered_email_template_resolves_from_local_config(tmp_path):
    from app.services.fixture_resolver import resolve_fixture_values

    cfg = tmp_path / "auth_fixtures.local.json"
    cfg.write_text(
        json.dumps({"login": {"unregistered_email_template": "nitesh.{suffix}@yopmail.com"}}),
        encoding="utf-8",
    )
    res = resolve_fixture_values(
        None,
        None,
        ["FIXTURE_UNREGISTERED_EMAIL"],
        local_config_path=cfg,
        allow_synthetic_validation=False,
    )
    assert res["missing"] == []
    assert res["sources"]["FIXTURE_UNREGISTERED_EMAIL"] == "local_fixture_template"
    email = res["resolved_env"]["FIXTURE_UNREGISTERED_EMAIL"]
    assert email.startswith("nitesh.") and email.endswith("@yopmail.com")


def test_hyperlink_open_policy_skips_target_screen_anchor_requirement(tmp_path):
    db = _db(tmp_path / "hyperlink_open.db")
    try:
        project, screen, case = _seed(db)
        case.test_type = "Transition"
        case.test_data = json.dumps({
            "required_locator_keys": ["submit_button"],
            "actions": [{"kind": "tap", "locator_key": "submit_button"}],
            "assertions": [{"kind": "hyperlink_opened", "label": "Privacy Policy"}],
            "metadata": {"destination_verification": "hyperlink_open_success"},
        })
        # Remove destination-screen locators so only source-action ID remains if mapped to case.
        db.query(Locator).filter_by(project_id=project.id, screen_id=screen.id).delete()
        db.add(Locator(
            project_id=project.id,
            screen_id=screen.id,
            case_id=case.case_id,
            element_key="submit_button",
            platform="android",
            strategy="ACCESSIBILITY_ID",
            value="submit_button",
            source="figma_extract",
            verification_status="figma_extracted",
            provenance_status="figma_authoritative",
        ))
        db.commit()
        result = evaluate_platform_locator_eligibility(db, case, platform="android")
        assert result["status"] == "Automatable"
        assert not any(
            m.get("classification") == "required_target_screen_anchor"
            for m in result.get("missing_locator_targets") or []
        )
    finally:
        db.close()


def test_optional_ui_elements_without_automation_id_do_not_block_eligibility(tmp_path):
    """UI-LOC-001: status-chrome / raw-node elements are informational, not Pending Locators gates."""
    db = _db(tmp_path / "optional_ui.db")
    try:
        project, screen, case = _seed(db)
        time_el = Element(
            project_id=project.id,
            screen_id=screen.id,
            element_key="I1:1;2:3",
            figma_component_node="I1:1;2:3",
            name="Time",
            type="text",
        )
        db.add(time_el)
        db.flush()
        payload = json.loads(case.test_data)
        payload["locator_refs"] = [{"element_id": time_el.id}]
        case.test_data = json.dumps(payload)
        db.commit()

        result = evaluate_platform_locator_eligibility(db, case, platform="android")
        assert result["status"] == "Automatable"
        assert result["missing_locator_targets"] == []
        assert any(g.get("classification") == "no_figma_automation_id" for g in (result.get("informational_locator_gaps") or []))
    finally:
        db.close()


def test_figma_extracted_locators_clear_ready_for_execution_without_prior_run(tmp_path):
    """Authoritative figma_extracted rows satisfy locator clearance (no prior device run required)."""
    db = _db(tmp_path / "ready_gate.db")
    try:
        project, _, case = _seed(db)
        from app.services.script_readiness import _locator_requirement_met

        ok, na = _locator_requirement_met(db, project.id, case.case_id, "android")
        assert ok is True and na is False
    finally:
        db.close()



