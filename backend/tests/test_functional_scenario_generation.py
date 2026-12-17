"""Focused regressions for evidence-driven non-input functional case generation."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Element, GeneratedScript, KnowledgeRecord, Locator, NavFlow, Project, QAClarification, RequirementMapping, Screen, TestCase
from app.services.projects import project_platform_dir
from app.services.requirement_scenario_resolver import (
    SCENARIO_FAMILIES,
    _active_enabled_state_conflict,
    _evidence_sources,
    _scenario_specs,
    _source_applies_to_screen,
    build_requirement_driven_non_input_candidates,
    build_scenario_coverage_clarification,
    persist_scenario_clarifications,
)
from app.services.script_generator import _script_kind
from app.services.test_case_export import test_case_scenario_type as get_scenario_type
from app.services.test_coverage_inventory import CATEGORIES
from app.services.test_generator import _same_logical_scenario, generate_candidates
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


def test_multi_screen_kb_scenarios_respect_explicit_source_screen(db):
    project, first = _screen(db)
    first.screen_code = "CR_01A__26:16263"
    first.figma_node_id = "3326:16263"
    second = Screen(project_id=project.id, screen_code="CR_01B__26:16264",
        figma_node_id="6639:50032", name="Logged Out Home", design_notes='{"platform":"both"}')
    db.add(second)
    db.flush()
    scenarios = []
    for code, node, state in [("CR_01A", first.figma_node_id, "logged-in"),
        ("CR_01B", second.figma_node_id, "logged-out")]:
        scenarios.append({
            "scenario_id": "notification-prompt",
            "scenario_type": "permission",
            "source_screen_code": code,
            "source_figma_node_id": node,
            "target_screen_code": code,
            "title": f"Handle notification permission before {state} check",
            "platforms": ["android", "ios"],
            "steps": [f"Reach {code} using the approved path", "Handle the native prompt", f"Check {state} state"],
            "expected_results": [f"Prompt is handled before the {state} state is checked"],
        })
    db.add(KnowledgeRecord(project_id=project.id, scope="project", source="approved QA source",
        category="permission", title="Project-specific permission scenarios", body="Approved QA evidence",
        approval_status="approved", seed_key="project:permission:screen-scoped",
        applicability_json=json.dumps({"project_id": project.id, "screen_ids": [first.id, second.id]}),
        evidence_json=json.dumps({"scenario_cases": scenarios})))
    db.flush()

    first_cases = _resolve(db, project, first, [])
    second_cases = _resolve(db, project, second, [])
    assert [case["screen_code"] for case in first_cases] == [first.screen_code]
    assert [case["expected_screens"] for case in first_cases] == [[first.screen_code]]
    assert [case["screen_code"] for case in second_cases] == [second.screen_code]
    assert [case["expected_screens"] for case in second_cases] == [[second.screen_code]]


def test_revalidation_flagged_qa_and_kb_answers_are_not_generation_evidence(db):
    project, screen = _screen(db)
    db.add_all([
        QAClarification(project_id=project.id, question_key="qa:stale", category="functional",
            status="approved", question="S1 outcome", answer="Old approved answer",
            answer_meta_json=json.dumps({"revalidation_required": True})),
        KnowledgeRecord(project_id=project.id, scope="project", source="approved QA",
            category="functional", title="Stale KB answer", body="Old approved answer",
            approval_status="approved", seed_key="project:stale:kb",
            revalidation_status="needs_revalidation"),
    ])
    db.flush()

    sources = _evidence_sources(db, project.id, screen, [], [], [])
    assert not any(ref in {"qa_clarification:qa:stale", "knowledge:project:stale:kb"}
        for _kind, ref, _raw, _family_name in sources)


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


def test_evidence_supported_edge_case_stays_valid_manual_without_locator_or_fixture(db):
    project, screen = _screen(db)
    edge = _spec(
        "edge",
        scenario_id="edge-unicode-input-v1",
        title="Handle documented Unicode input without a crash",
        steps=["Enter the approved Unicode value", "Submit the form"],
        expected_results=["The value is handled without a crash or unintended navigation"],
        test_data={"partition": "unicode_boundary", "value": "café"},
    )
    req = RequirementMapping(
        project_id=project.id, requirement_code="REQ-EDGE-NO-LOCATOR", screen="S1",
        category="edge", mapping_status="approved",
        rule_details=json.dumps({"scenario_cases": [edge]}),
    )
    db.add(req)
    db.flush()

    cases = _resolve(db, project, screen, [req], requested_families={"edge"})

    assert len(cases) == 1
    case = cases[0]
    assert case["test_type"] == "Field Validation"
    assert case["automation_feasible"] == "Manual Only"
    assert case["automation_readiness"] == "draft|manual_only"
    assert case["blocked_reason"] is None
    assert case["metadata"]["manual_validity"] == "valid"
    assert case["metadata"]["locator_availability"] == "missing"
    assert case["execution_steps"] and case["expected_results"]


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


def test_approved_conflict_answer_is_not_reinterpreted_as_a_new_scenario(db):
    project, screen = _screen(db)
    screen.screen_code = "ON_02E"
    screen.name = "Sign Up Form Fields Filled"
    conflict = QAClarification(
        project_id=project.id,
        screen_id=screen.id,
        question_key="scenario-evidence-conflict:resolved-destination",
        category="functional",
        status="approved",
        question="Which destination is correct after successful sign up?",
        answer=(
            "After successful registration, navigate to logged-in Home. "
            "If a system permission popup appears before Home, tap Allow and verify Home."
        ),
        answer_meta_json=json.dumps({"resolution_source": "Manual QA Approval"}),
    )
    scenario = QAClarification(
        project_id=project.id,
        screen_id=screen.id,
        question_key="scenario-evidence-qa:empty-field",
        category="business_logic",
        status="approved",
        question="What happens when the required email field is empty?",
        answer="The submit button remains disabled while the required email field is empty.",
    )
    db.add_all([conflict, scenario])
    db.flush()

    sources = _evidence_sources(db, project.id, screen, [], [], [])
    qa_refs = {ref for kind, ref, _payload, _family in sources if kind == "approved_qa"}
    assert "qa_clarification:scenario-evidence-conflict:resolved-destination" not in qa_refs
    assert "qa_clarification:scenario-evidence-qa:empty-field" in qa_refs


def test_non_submission_actions_do_not_conflict_with_signup_success_destination(db):
    from app.services.requirement_scenario_resolver import _active_destination_conflict

    project, form = _screen(db)
    form.screen_code = "ON_02C"
    form.name = "ON_02C Sign Up with Email"
    navigation = TestCase(
        project_id=project.id,
        screen_id=form.id,
        case_id="AUTO-UI-NAV-ONLY",
        test_type="Functional",
        expected_result="Email sign-up form is displayed.",
        test_data=json.dumps({
            "expected_screens": ["ON_02C"],
            "actions": [
                {"kind": "tap", "locator_key": "auth_signup_input_email"},
                {"kind": "tap", "locator_key": "auth_signup_btn_show_password"},
            ],
        }),
    )
    db.add(navigation)
    db.flush()

    candidate = {
        "scenario_type": "functional",
        "subject": "Sign Up submission",
        "target_screen_code": "CR_01A",
    }
    assert _active_destination_conflict(db, project.id, form, candidate) is None


def test_conflicting_destination_requires_an_existing_submit_action(db):
    from app.services.requirement_scenario_resolver import _active_destination_conflict

    project, form = _screen(db)
    form.screen_code = "ON_02C"
    form.name = "ON_02C Sign Up with Email"
    submitted = TestCase(
        project_id=project.id,
        screen_id=form.id,
        case_id="AUTO-UI-SUBMIT",
        test_type="Functional",
        expected_result="The sign-up form remains visible.",
        test_data=json.dumps({
            "expected_screens": ["ON_02C"],
            "actions": [{"kind": "tap", "locator_key": "auth_signup_btn_submit"}],
        }),
    )
    db.add(submitted)
    db.flush()

    candidate = {
        "scenario_type": "functional",
        "subject": "Sign Up submission",
        "target_screen_code": "CR_01A",
    }
    assert _active_destination_conflict(db, project.id, form, candidate) == (
        "AUTO-UI-SUBMIT", "ON_02C"
    )


def test_qa_prose_wrapper_is_interpreted_as_evidence_not_partial_structured_scenario():
    specs, not_applicable = _scenario_specs({
        "question": "When does the Sign Up button become enabled?",
        "answer": "It remains disabled until the required fields have valid input.",
        "category": "business_logic",
    })
    assert specs == []
    assert not_applicable == []

    partial, _ = _scenario_specs({
        "scenario_type": "recovery",
        "title": "Retry after the documented interruption",
    })
    assert partial == [{"scenario_type": "recovery", "title": "Retry after the documented interruption"}]


def test_ui_inventory_enabled_state_does_not_conflict_with_business_state_rule(db):
    project, screen = _screen(db)
    ui_case = TestCase(
        project_id=project.id, screen_id=screen.id, case_id="AUTO-UI-UI-0001",
        title="Verify consolidated UI elements on Account",
        test_type="UI Verification",
        test_data=json.dumps({"assertions": [{
            "kind": "visible_and_enabled", "locator_key": "auth_signup_btn_submit",
        }]}),
    )
    db.add(ui_case)
    db.flush()
    spec = {
        "subject": "Sign Up Button",
        "expected_results": ["Sign Up Button stays disabled until required fields have valid input."],
        "source_quotes": ["Sign Up Button stays disabled until required fields have valid input."],
    }
    assert _active_enabled_state_conflict(db, project.id, screen.id, spec) is None


def test_enabled_case_under_different_input_condition_is_not_a_qa_conflict(db):
    project, screen = _screen(db)
    db.add(QAClarification(
        project_id=project.id, question_key="validation:empty_required_field:auth_login",
        category="business_logic", status="approved",
        question="When Email or Password is left empty, what happens when Submit is tapped?",
        answer="Log In button stays disabled.",
    ))
    filled_case = TestCase(
        project_id=project.id, screen_id=screen.id, case_id="AUTO-UI-FILLED",
        title="Verify Log In button becomes enabled after all fields are filled with valid input",
        test_type="Functional",
        expected_result="Log In button becomes enabled after all fields are filled with valid input.",
        test_data=json.dumps({"assertions": [{
            "kind": "visible_and_enabled", "locator_key": "auth_login_btn_submit",
        }]}),
    )
    empty_case = TestCase(
        project_id=project.id, screen_id=screen.id, case_id="AUTO-UI-EMPTY",
        title="Verify Log In button state when Email is left empty",
        test_type="Functional",
        expected_result="Log In button is enabled when Email is left empty.",
        test_data=json.dumps({"assertions": [{
            "kind": "visible_and_enabled", "locator_key": "auth_login_btn_submit",
        }]}),
    )
    db.add_all([filled_case, empty_case])
    db.flush()
    spec = {
        "subject": "Log In button",
        "expected_results": ["Log In button stays disabled."],
        "source_quotes": ["Log In button stays disabled."],
        "source_refs": ["qa_clarification:validation:empty_required_field:auth_login"],
    }
    assert _active_enabled_state_conflict(db, project.id, screen.id, spec) == (
        "AUTO-UI-EMPTY", "auth_login_btn_submit",
    )


def test_evidence_scenario_dedupe_collapses_same_screen_permission_copy(db):
    project, screen = _screen(db)
    existing = TestCase(
        project_id=project.id, screen_id=screen.id, case_id="AUTO-UI-0354",
        title="Handle the native Notification permission prompt",
        test_type="Permission",
        test_data=json.dumps({"metadata": {
            "scenario_type": "permission",
            "evidence_refs": {"scenario_id": "permission-notification-prompt-cr_01a-2026-12-15"},
        }}),
        expected_result="The user choice is handled and the app remains usable.",
    )
    db.add(existing)
    db.flush()
    candidate = {
        "screen_id": screen.id,
        "scenario_type": "permission",
        "metadata": {"scenario_id": "permission-notification-prompt-cr_01a-2026-12-15"},
        "title": "Handle the native Notification permission prompt before the account screen",
        "expected_results": ["The app remains usable after the permission choice."],
    }
    assert _same_logical_scenario(candidate, existing, {screen.id: screen})


def test_provider_specific_auth_cases_are_not_suppressed_by_generic_or_other_provider_cases(db):
    project, screen = _screen(db)
    generic = TestCase(
        project_id=project.id, screen_id=screen.id, case_id="AUTO-UI-SOCIAL-GENERIC",
        title="Successful social authorization reaches logged-in Home",
        test_type="Functional",
        test_data=json.dumps({"metadata": {"scenario_type": "integration"}}),
        expected_result="Successful authorization reaches the approved logged-in Home state.",
    )
    google = {
        "screen_id": screen.id, "scenario_type": "integration",
        "title": "Complete Sign Up with Google authorization (Android)",
        "objective": "Verify the approved Google sign-up integration outcome.",
        "expected_results": ["Successful Google authorization reaches logged-in Home."],
        "metadata": {"scenario_type": "integration", "platform_variant": "android", "scenario_id": "social-google"},
    }
    facebook = {
        **google,
        "title": "Complete Sign Up with Facebook authorization (Android)",
        "objective": "Verify the approved Facebook sign-up integration outcome.",
        "expected_results": ["Successful Facebook authorization reaches logged-in Home."],
        "metadata": {"scenario_type": "integration", "platform_variant": "android", "scenario_id": "social-facebook"},
    }
    db.add(generic)
    db.flush()

    assert not _same_logical_scenario(google, generic, {screen.id: screen})
    assert not _same_logical_scenario(google, facebook, {screen.id: screen})


def test_composes_e2e_from_approved_path_and_operation_cases_per_platform(db):
    from app.services.test_generator import _compose_approved_path_e2e_candidate

    project, launch = _screen(db)
    launch.screen_code = "ON_06A"
    route_codes = ["ON_06B", "ON_06C", "ON_06D", "ON_06E", "ON_02G", "ON_02B", "ON_02A", "ON_02C"]
    screens = {launch.id: launch}
    for node_number, code in enumerate(route_codes, start=2):
        screen = Screen(project_id=project.id, screen_code=code, figma_node_id=f"1:{node_number}", name=code, design_notes='{"platform":"both"}')
        db.add(screen)
        db.flush()
        screens[screen.id] = screen
    android_options = next(row for row in screens.values() if row.screen_code == "ON_02B")
    ios_options = next(row for row in screens.values() if row.screen_code == "ON_02A")
    form = next(row for row in screens.values() if row.screen_code == "ON_02C")
    home = Screen(project_id=project.id, screen_code="CR_01A", figma_node_id="1:20", name="CR_01A Home - Logged In", design_notes='{"platform":"both"}')
    db.add(home)
    db.flush()
    db.add(Element(project_id=project.id, screen_id=home.id, element_key="home_username", name="User Name", type="text"))
    route_qa = QAClarification(project_id=project.id, question_key="route", category="navigation", status="approved",
        question="Confirm route", answer="Back from policy returns to ON_06E before Get Started and email sign up.")
    outcome_qa = QAClarification(project_id=project.id, question_key="outcome", category="functional", status="approved",
        question="Signup result", answer="After entering Full Name, Email and Password, successful registration reaches CR_01A logged-in Home.")
    db.add_all([route_qa, outcome_qa])
    db.flush()
    path = TestCase(project_id=project.id, case_id="AUTO-UI-PATH", screen_id=form.id, approval_status="approved",
        steps=("Navigation:\n1. Initialize clean app state\n2. Launch the application\n"
               "3. Swipe through ON_06B, ON_06C, ON_06D, and ON_06E\n"
               "4. Tap Privacy Policy to open ON_02G\n5. Press Back to return to ON_06E\n"
               "6. Tap Get Started and Sign Up with Email to reach ON_02C\n\nExecution:\n1. Stop at ON_02C."),
        test_data=json.dumps({"metadata": {"source_evidence": {
            "kind": "user_confirmed_flow_with_approved_figma_dfd", "question_id": f"QA-{route_qa.id}",
            "confirmed_path": ["ON_06A", "ON_06B", "ON_06C", "ON_06D", "ON_06E", "ON_02G", "Back to ON_06E",
                "ON_02B (Android) / ON_02A (iOS)", "ON_02C"],
        }}}))
    operation = TestCase(project_id=project.id, case_id="AUTO-UI-OP", screen_id=form.id, approval_status="approved",
        steps="Execution:\n1. Enter Full Name\n2. Enter Email\n3. Enter Password\n4. Tap Submit",
        test_data=json.dumps({"actions": [
            {"kind": "input", "locator_key": "full_name", "data": {"value": "QA User"}},
            {"kind": "input", "locator_key": "email", "data": {"value": "valid@example.test"}},
            {"kind": "input", "locator_key": "password", "data": {"fixture_ref": "FIXTURE_VALID_PASSWORD"}},
            {"kind": "tap", "locator_key": "submit", "label": "Submit"},
        ], "expected_screens": ["CR_01A"], "metadata": {"scenario_type": "positive", "qa_destination_rule_id": outcome_qa.id}}))
    db.add_all([path, operation])
    db.flush()

    candidate = _compose_approved_path_e2e_candidate(
        db=db, project_id=project.id, path_case=path, operation_case=operation,
        screens_by_id=screens | {home.id: home},
        screens_by_code={row.screen_code.casefold(): row for row in [*screens.values(), home]},
        approved_qa_by_id={route_qa.id: route_qa, outcome_qa.id: outcome_qa}, case_id="AUTO-UI-E2E",
    )

    assert candidate is not None
    assert candidate["category"] == "multi_step"
    assert candidate["navigation_steps"]
    assert any("ON_02G" in step for step in candidate["navigation_steps"])
    assert any("Back" in step and "ON_06E" in step for step in candidate["navigation_steps"])
    assert any("Sign Up with Email" in step for step in candidate["navigation_steps"])
    assert candidate["expected_screens"] == ["CR_01A"]
    assert candidate["metadata"]["manual_validity"] == "valid"
    assert candidate["metadata"]["required_navigation_screen_ids_by_platform"]["android"] == [
        next(row.id for row in screens.values() if row.screen_code == code)
        for code in ["ON_06B", "ON_06C", "ON_06D", "ON_06E", "ON_02G", "ON_06E", "ON_02B"]
    ]
    assert candidate["metadata"]["required_navigation_screen_ids_by_platform"]["ios"][-1] == ios_options.id
    assert candidate["actions"][1]["data"]["fixture_ref"] == "FIXTURE_SIGNUP_EMAIL"
    assert "approved_destination_state" in {assertion.get("behavioral_oracle") for assertion in candidate["assertions"]}


def test_evidence_scenario_dedupe_collapses_visual_form_state_but_keeps_distinct_condition(db):
    project, source = _screen(db)
    source.screen_code = "ON_04A"
    source.name = "ON_04A Forgot Password"
    target = Screen(
        project_id=project.id, screen_code="ON_04C", name="ON_04C Forgot Password - Empty",
        figma_node_id="1:11", design_notes=json.dumps({"platform": "android"}),
    )
    db.add(target)
    db.flush()
    existing = TestCase(
        project_id=project.id, screen_id=source.id, case_id="AUTO-UI-0363",
        title="Empty email keeps Send Recovery Email disabled",
        test_type="Functional",
        test_data=json.dumps({"metadata": {"scenario_type": "business_logic"}}),
        expected_result="Send Recovery Email remains disabled while email is empty.",
    )
    db.add(existing)
    db.flush()
    screens = {source.id: source, target.id: target}
    same = {
        "screen_id": target.id, "scenario_type": "business_logic",
        "title": "Verify Send Recovery Email remains disabled for empty email",
        "expected_results": ["The Send Recovery Email button remains disabled."],
    }
    distinct = {
        "screen_id": target.id, "scenario_type": "business_logic",
        "title": "Verify Send Recovery Email becomes enabled for valid email",
        "expected_results": ["The Send Recovery Email button becomes enabled."],
    }
    assert _same_logical_scenario(same, existing, screens)
    assert not _same_logical_scenario(distinct, existing, screens)


def test_generation_preview_distinguishes_active_from_superseded_history(db):
    from app.services.test_generator import generate_candidates

    project, screen = _screen(db)
    active = TestCase(project_id=project.id, screen_id=screen.id, case_id="AUTO-UI-0001")
    historical = TestCase(
        project_id=project.id, screen_id=screen.id, case_id="AUTO-UI-0002",
        automation_readiness="superseded|TC-GEN-UNIV-001",
    )
    db.add_all([active, historical])
    db.flush()

    preview = generate_candidates(db, project.id, limit=0)
    assert preview["existing_case_count"] == 2
    assert preview["existing_total_case_count"] == 2
    assert preview["existing_active_case_count"] == 1
    assert preview["existing_historical_case_count"] == 1
