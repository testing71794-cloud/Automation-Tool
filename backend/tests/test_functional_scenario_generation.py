"""Focused regressions for evidence-driven non-input functional case generation."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Element, GeneratedScript, Locator, NavFlow, Project, QAClarification, RequirementMapping, Screen, TestCase
from app.services.projects import project_platform_dir
from app.services.requirement_scenario_resolver import (
    SCENARIO_FAMILIES,
    _evidence_sources,
    _source_applies_to_screen,
    build_requirement_driven_non_input_candidates,
    build_scenario_coverage_clarification,
    persist_scenario_clarifications,
)
from app.services.script_generator import _script_kind
from app.services.test_case_export import test_case_scenario_type as get_scenario_type
from app.services.test_coverage_inventory import CATEGORIES
from app.services.test_generator import generate_candidates
from app.services.qa_clarifications import compute_clarification_impact, reconcile_clarification_impacts


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    with Session() as session:
        yield session
    engine.dispose()


def _screen(db, platform="android"):
    project = Project(name="Functional Scenario Fixture", slug="functional-scenario-fixture")
    db.add(project)
    db.flush()
    screen = Screen(
        project_id=project.id, screen_code="S1", figma_node_id="1:10", name="Account",
        design_notes=json.dumps({"platform": platform}),
    )
    db.add(screen)
    db.flush()
    return project, screen


def _spec(category="business_logic", **kwargs):
    return {
        "scenario_id": "account-save-v1", "scenario_type": category,
        "title": "Save the confirmed account preference",
        "steps": ["Set the confirmed preference", "Save the account"],
        "expected_results": ["The saved preference matches the approved requirement"],
        **kwargs,
    }


def _resolve(db, project, screen, reqs, **overrides):
    return build_requirement_driven_non_input_candidates(
        db=db, project_id=project.id, screen=screen, elements=[], requirements=reqs,
        flows=[], module="Account", target_screen="Account", nav_lines=["Launch application"],
        nav_struct=[], has_nav=True, nav_clarify=None, blocked_reason=None,
        flow_id=None, flow_sequence=None, next_id_fn=lambda: "AUTO-FUNC-0001",
        **overrides,
    )


def test_approved_requirement_generates_manual_case_without_device_or_locator(db):
    project, screen = _screen(db)
    req = RequirementMapping(
        project_id=project.id, requirement_code="REQ-1", category="business_logic",
        mapping_status="approved", rule_details=json.dumps({"scenario_cases": [_spec(platforms=["android"])]}),
    )
    db.add(req)
    db.flush()

    cases = _resolve(db, project, screen, [req])
    assert len(cases) == 1
    case = cases[0]
    assert case["test_type"] == "Functional"
    assert case["automation_feasible"] == "Manual Only"
    assert case["metadata"]["generation_evidence"] == "approved_source_spec"
    assert case["metadata"]["locator_availability"] == "missing"
    assert case["android"] is True and case["ios"] is False
    assert case["actions"] == [] and case["assertions"] == []


@pytest.mark.parametrize("excluded", ["accessibility", "performance", "security", "usability"])
def test_unapproved_and_explicitly_excluded_categories_never_generate(db, excluded):
    project, screen = _screen(db)
    unapproved = RequirementMapping(
        project_id=project.id, requirement_code="REQ-2", category="network",
        mapping_status="draft", rule_details=json.dumps({"scenario_cases": [_spec("network")] }),
    )
    excluded = RequirementMapping(
        project_id=project.id, requirement_code="REQ-3", category=excluded,
        mapping_status="approved", rule_details=json.dumps({"scenario_cases": [_spec(excluded)]}),
    )
    db.add_all([unapproved, excluded])
    db.flush()
    assert _resolve(db, project, screen, [unapproved, excluded]) == []


def test_platform_specific_approved_locator_enables_only_matching_platform(db):
    project, screen = _screen(db, "ios")
    db.add(Locator(
        project_id=project.id, screen_id=screen.id, element_key="save_button", platform="ios",
        strategy="ACCESSIBILITY_ID", value="save.preference", source="developer_provided",
        provenance_status="developer_locator_document", verification_status="unverified",
    ))
    req = RequirementMapping(
        project_id=project.id, requirement_code="REQ-4", category="functional",
        mapping_status="approved", rule_details=json.dumps({"scenario_cases": [_spec(
            "functional", platforms=["ios"], automation_recipe={
                "actions": [{"kind": "tap", "locator_key": "save_button"}],
                "assertions": [{"kind": "visible", "locator_key": "save_button"}],
            }
        )]}),
    )
    db.add(req)
    db.flush()
    cases = _resolve(db, project, screen, [req])
    assert len(cases) == 1
    assert cases[0]["ios"] is True and cases[0]["android"] is False
    assert cases[0]["automation_feasible"] == "Automatable"
    assert cases[0]["actions"][0]["automation_id"] == "save.preference"


def test_wrong_platform_locator_keeps_case_manual(db):
    project, screen = _screen(db, "android")
    db.add(Locator(
        project_id=project.id, screen_id=screen.id, element_key="save_button", platform="ios",
        strategy="ACCESSIBILITY_ID", value="save.preference", source="developer_provided",
        provenance_status="developer_locator_document", verification_status="unverified",
    ))
    req = RequirementMapping(
        project_id=project.id, requirement_code="REQ-5", category="functional",
        mapping_status="approved", rule_details=json.dumps({"scenario_cases": [_spec(
            "functional", platforms=["android"], automation_recipe={
                "actions": [{"kind": "tap", "locator_key": "save_button"}],
                "assertions": [{"kind": "visible", "locator_key": "save_button"}],
            }
        )]}),
    )
    db.add(req)
    db.flush()
    cases = _resolve(db, project, screen, [req])
    assert len(cases) == 1 and cases[0]["automation_feasible"] == "Manual Only"
    assert cases[0]["actions"] == []


def test_semantic_duplicates_collapse_and_conflicts_request_qa(db):
    project, screen = _screen(db)
    first_spec = _spec("network")
    first = RequirementMapping(
        project_id=project.id, requirement_code="REQ-6A", category="network",
        mapping_status="approved", rule_details=json.dumps({"scenario_cases": [first_spec]}),
    )
    duplicate = RequirementMapping(
        project_id=project.id, requirement_code="REQ-6B", category="network",
        mapping_status="approved", rule_details=json.dumps({"scenario_cases": [first_spec]}),
    )
    db.add_all([first, duplicate])
    db.flush()
    seen, definitions, clarifications = set(), {}, []
    cases = _resolve(
        db, project, screen, [first, duplicate], seen_scenario_ids=seen,
        scenario_definitions=definitions, clarifications=clarifications,
    )
    assert len(cases) == 1 and not clarifications

    conflict = RequirementMapping(
        project_id=project.id, requirement_code="REQ-6C", category="network",
        mapping_status="approved", rule_details=json.dumps({"scenario_cases": [
            {**first_spec, "expected_results": ["A conflicting approved outcome"]}
        ]}),
    )
    db.add(conflict)
    db.flush()
    more = _resolve(
        db, project, screen, [conflict], seen_scenario_ids=seen,
        scenario_definitions=definitions, clarifications=clarifications,
    )
    assert more == [] and any("conflicting approved scenario evidence" in x["question"] for x in clarifications)


def test_requested_scenario_family_is_scoped_and_supported_through_case_conversion(db):
    project, screen = _screen(db)
    req = RequirementMapping(
        project_id=project.id, requirement_code="REQ-SCOPED", screen="S1", category="network",
        mapping_status="approved", rule_details=json.dumps({"scenario_cases": [
            _spec("network"), _spec("business_logic", scenario_id="account-rule-v1"),
        ]}),
    )
    db.add(req)
    db.flush()
    candidates = _resolve(db, project, screen, [req], requested_families={"network"})
    assert len(candidates) == 1
    assert candidates[0]["metadata"]["scenario_type"] == "network"
    assert {"network", "integration", "compatibility", "recovery", "multi_step"}.issubset(CATEGORIES)

    integrated = generate_candidates(db, project.id, categories=["network"])
    assert integrated["candidate_count"] == 1
    assert integrated["candidates"][0]["metadata"]["scenario_type"] == "network"
    assert integrated["candidates"][0]["metadata"]["source_evidence"]["reference"] == "requirement:REQ-SCOPED"

    case = TestCase(
        project_id=project.id, case_id="TC-NET-1", test_type="Functional",
        test_data=json.dumps({"metadata": {"scenario_type": "network"}}),
    )
    assert get_scenario_type(case) == "network"
    assert _script_kind(case) == "functional"

    legacy_transition = TestCase(
        project_id=project.id, case_id="TC-TRANSITION-1", test_type="Transition",
        test_data=json.dumps({"metadata": {"scenario_type": "navigation"}}),
    )
    assert get_scenario_type(legacy_transition) == "transition"


def test_existing_screen_case_does_not_suppress_evidence_scenario_without_elements_or_locators(db):
    project, screen = _screen(db)
    db.add(TestCase(
        project_id=project.id, screen_id=screen.id, case_id="TC-EXISTING-FUNC",
        title="Existing functional overview", test_type="Functional", approval_status="approved",
    ))
    db.add(RequirementMapping(
        project_id=project.id, requirement_code="REQ-NO-LOCATOR", screen="S1",
        category="business_logic", mapping_status="approved",
        rule_details=json.dumps({"scenario_cases": [_spec("business_logic", scenario_id="persist-preference")]}),
    ))
    db.flush()

    result = generate_candidates(db, project.id, categories=["functional"])
    assert result["candidate_count"] == 1
    candidate = result["candidates"][0]
    assert candidate["metadata"]["scenario_type"] == "business_logic"
    assert candidate["metadata"]["locator_availability"] == "missing"
    assert candidate["automation_feasible"] == "Manual Only"
    assert candidate["source_trace"].find("REQ-NO-LOCATOR") >= 0


def test_extended_scenario_families_map_to_their_existing_script_kinds():
    expected = {"error_handling": "negative", "boundary": "boundary", "permission": "permission", "recovery": "recovery"}
    for scenario_type, kind in expected.items():
        case = TestCase(
            project_id=1, case_id=f"TC-{scenario_type}", test_type="Functional",
            test_data=json.dumps({"metadata": {"scenario_type": scenario_type}}),
        )
        assert _script_kind(case) == kind


def test_missing_family_coverage_asks_qa_idempotently_and_accepts_na(db):
    project, _screen_row = _screen(db)
    gap = build_scenario_coverage_clarification(db, project.id)
    assert gap and set(gap["evidence"]["missing_scenario_types"]) == set(SCENARIO_FAMILIES)
    assert persist_scenario_clarifications(db, project.id, [gap]) == 1
    assert persist_scenario_clarifications(db, project.id, [gap]) == 0

    row = db.scalar(select(QAClarification).where(QAClarification.question_key == gap["question_key"]))
    row.status = "approved"
    row.answer = json.dumps({"not_applicable": list(SCENARIO_FAMILIES)})
    db.flush()
    assert build_scenario_coverage_clarification(db, project.id) is None


def test_global_approved_qa_is_reused_only_for_relevant_project_screen(db):
    project, target = _screen(db)
    target.screen_code = "ON_02A"
    target.name = "ON_02A Sign Up Options (iOS)"
    other = Screen(project_id=project.id, screen_code="CR_07A", name="Print Queue", figma_node_id="7:70")
    other_project = Project(name="Other Project", slug="other-project")
    db.add_all([other, other_project])
    db.flush()
    db.add(Element(project_id=project.id, screen_id=target.id, element_key="auth_signup_btn_google", name="Google sign up"))
    foreign_screen = Screen(project_id=other_project.id, screen_code="LEAVLY_HOME", name="LEAVLY Home", figma_node_id="src:leavly:home")
    db.add(foreign_screen)
    db.flush()
    foreign_element = Element(project_id=other_project.id, screen_id=foreign_screen.id,
        element_key="leavly_transfer_button", name="Transfer")
    foreign_requirement = RequirementMapping(project_id=other_project.id, requirement_code="LEAVLY-REQ",
        category="functional", mapping_status="approved", rule_details=json.dumps({"scenario_cases": [_spec()]}))
    foreign_flow = NavFlow(project_id=other_project.id, flow_key="leavly-flow", from_screen_id=foreign_screen.id,
        steps_json=json.dumps({"approved": True, "steps": ["Transfer"]}))
    db.add_all([foreign_element, foreign_requirement, foreign_flow])
    db.add_all([
        QAClarification(project_id=project.id, question_key="qa:global-auth", category="navigation", status="approved",
            question="Social Sign Up and Log In providers", answer="Cancelled auth returns to originating options."),
        QAClarification(project_id=project.id, question_key="qa:other-screen", category="functional", status="approved",
            question="ON_03C login email behavior", answer="Invalid email shows feedback."),
        QAClarification(project_id=other_project.id, question_key="qa:other-project", category="functional", status="approved",
            question="Sign Up Options Google", answer="Other project secret behavior."),
    ])
    db.flush()

    sources = _evidence_sources(db, project.id, target, list(db.scalars(
        select(Element).where(Element.project_id == project.id, Element.screen_id == target.id)
    ).all()), [], [])
    target_elements = list(db.scalars(select(Element).where(
        Element.project_id == project.id, Element.screen_id == target.id
    )).all())
    qa_refs = {ref for kind, ref, raw, _family in sources if kind == "approved_qa"
        and (raw.get("_bound_screen_id") == target.id or _source_applies_to_screen(
            raw=raw, reference=ref, screen=target, elements=target_elements,
            project_screens=[target, other],
        ))}
    assert "qa_clarification:qa:global-auth" in qa_refs
    assert "qa_clarification:qa:other-screen" not in qa_refs
    assert "qa_clarification:qa:other-project" not in qa_refs
    isolated_sources = _evidence_sources(db, project.id, target,
        [foreign_element], [foreign_requirement], [foreign_flow])
    assert all("LEAVLY" not in reference and "Transfer" not in json.dumps(raw)
        for _kind, reference, raw, _family in isolated_sources)


def test_scenario_qa_impact_uses_only_explicit_project_owned_references(db):
    project, screen = _screen(db)
    case = TestCase(project_id=project.id, screen_id=screen.id, case_id="TC-A", has_script=True)
    flow = NavFlow(project_id=project.id, flow_key="flow-a", from_screen_id=screen.id, steps_json="{}")
    db.add_all([case, flow])
    db.flush()
    script = GeneratedScript(project_id=project.id, case_id=case.case_id, platform="android", file_path="a.py", content_hash="hash")
    db.add(script)
    db.flush()
    other = Project(name="Other", slug="other")
    db.add(other)
    db.flush()
    foreign_case = TestCase(project_id=other.id, case_id="FOREIGN")
    db.add(foreign_case)
    db.flush()

    before = {"case_ids": [case.case_id], "nav_flow_ids": [flow.id], "script_ids": [script.id]}
    assert compute_clarification_impact(db, project.id, screen_id=screen.id,
        question_key="scenario-evidence-qa:one", evidence={}, existing_impacted=before) == {
            "nav_flow_ids": [], "case_ids": [], "script_ids": []}
    scoped = compute_clarification_impact(db, project.id, screen_id=screen.id,
        question_key="scenario-evidence-qa:two",
        evidence={"case_ids": [case.case_id, foreign_case.case_id], "flow_id": flow.id,
                  "nav_flow_ids": [flow.id], "script_ids": [script.id]}, existing_impacted=before)
    assert scoped == {"nav_flow_ids": [flow.id], "case_ids": [case.case_id], "script_ids": [script.id]}


def test_reconciling_scenario_impact_preserves_previous_links_as_history(db):
    project, screen = _screen(db)
    row = QAClarification(project_id=project.id, screen_id=screen.id, question_key="scenario-evidence-qa:history",
        category="functional", question="Optional scenario question", status="open",
        evidence_json=json.dumps({"screen_code": screen.screen_code}),
        impacted_json=json.dumps({"nav_flow_ids": [12], "case_ids": ["TC-OLD"], "script_ids": [4]}))
    db.add(row)
    db.flush()

    assert reconcile_clarification_impacts(db, project.id, clarification_ids=[row.id]) == 1
    db.refresh(row)
    assert json.loads(row.impacted_json) == {"nav_flow_ids": [], "case_ids": [], "script_ids": []}
    history = json.loads(row.answer_meta_json)["impact_link_history"]
    assert history[0]["previous"] == {"nav_flow_ids": [12], "case_ids": ["TC-OLD"], "script_ids": [4]}
    assert reconcile_clarification_impacts(db, project.id, clarification_ids=[row.id]) == 0
    db.refresh(row)
    assert len(json.loads(row.answer_meta_json)["impact_link_history"]) == 1


def test_project_script_output_roots_are_distinct_for_project_slugs(tmp_path, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "scripts_dir", tmp_path)
    sense = Project(name="Sense", slug="test-demo-new-sprocket-live")
    leavly = Project(name="LEAVLY", slug="leavly")
    assert project_platform_dir(sense, "android") == tmp_path / "projects" / sense.slug / "android"
    assert project_platform_dir(leavly, "android") == tmp_path / "projects" / leavly.slug / "android"
    assert project_platform_dir(sense, "android") != project_platform_dir(leavly, "android")
