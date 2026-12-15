from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Element, Locator, Project, Screen, TestCase
from app.services.automation_eligibility import evaluate_platform_locator_eligibility, recalculate_project_eligibility
from app.services.requirement_scenario_resolver import _derive_observable_state_recipe, _locator_recipe
from app.services.script_generator import generate_scripts
from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness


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



