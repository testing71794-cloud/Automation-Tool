import json

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Project, Screen
from app.services.coverage_gap_analysis import classify_reference, portal_case_rows


def _case(*, case_id="AUTO-UI-1", title="Verify session is restored after app interruption", platform_scope=None, screen_codes=None):
    title_tokens = {x.lower() for x in title.split()}
    return {
        "case_id": case_id,
        "title": title,
        "expected": title,
        "test_type": "Functional",
        "screen_codes": screen_codes or ["ON_01A"],
        "platform_scope": platform_scope or ["android", "ios"],
        "source_evidence_refs": ["figma_node:1:2", "qa_clarification:qa:3"],
        "_tok_title": title_tokens,
        "_tok_blob": title_tokens,
        "_tok_exp": title_tokens,
    }


def _reference(*, title="Verify session restored after app interruption", platform="Android", test_type="Functional", screen_codes=None, module="Account"):
    return {
        "title": title,
        "expected": title,
        "steps": "",
        "module": module,
        "test_type": test_type,
        "platform": platform,
        "screen_codes": screen_codes or ["ON_01A"],
        "blob": f"{title} {module}",
    }


def test_network_interruption_scenarios_are_out_of_scope():
    ref = _reference(title="Recover after network interruption", screen_codes=[])
    verdict = classify_reference(ref, [], portal_portal_path="db")
    assert verdict["classification"] == "Out of Scope"


def test_explicit_specialist_test_type_is_out_of_scope():
    ref = _reference(title="Check screen state", test_type="Security", screen_codes=[])
    verdict = classify_reference(ref, [], portal_portal_path="db")
    assert verdict["classification"] == "Out of Scope"


def test_weak_similarity_is_not_mislabeled_duplicate():
    ref = _reference(title="Verify email recovery link opens the reset form")
    verdict = classify_reference(ref, [_case()], portal_portal_path="db")
    assert verdict["classification"] != "Duplicate"
    assert verdict["classification"] in {"Possible Overlap", "Missing"}


def test_opposite_platform_case_does_not_count_as_coverage():
    ref = _reference(title="Verify session is restored after app interruption", platform="iOS")
    verdict = classify_reference(ref, [_case(platform_scope=["android"])], portal_portal_path="db")
    assert verdict["classification"] == "Platform Gap"
    assert verdict["reference_platforms"] == ["ios"]
    assert verdict["matched_platforms"] == ["android"]


def test_case_evidence_is_attached_to_match():
    ref = _reference()
    verdict = classify_reference(ref, [_case()], portal_portal_path="db")
    assert verdict["classification"] == "Fully Covered"
    assert verdict["supporting_case_evidence"] == ["figma_node:1:2", "qa_clarification:qa:3"]


def test_e2e_matching_uses_composed_source_case_titles():
    reference = _reference(
        title="Onboarding Privacy Policy Back Get Started Register successfully",
        test_type="E2E",
        screen_codes=["ON_06E", "ON_02G", "ON_02C", "CR_01A"],
    )
    path = _case(
        case_id="AUTO-UI-0357",
        title="Navigate through the confirmed onboarding and Privacy Policy flow to email sign-up",
        screen_codes=["ON_06E", "ON_02G", "ON_02C"],
    )
    operation = _case(
        case_id="AUTO-UI-0100",
        title="Verify successful email sign-up reaches logged-in Home",
        screen_codes=["ON_02C", "CR_01A"],
    )
    composed = _case(
        case_id="AUTO-UI-0530",
        title="Complete approved launch-to-registration flow through the confirmed navigation path",
        screen_codes=["ON_06E", "ON_02G", "ON_02C", "CR_01A"],
    )
    composed["test_type"] = "E2E"
    composed["composed_from_case_ids"] = [path["case_id"], operation["case_id"]]
    composed["composed_component_text"] = f"{path['title']} {operation['title']}"

    verdict = classify_reference(reference, [path, operation, composed], portal_portal_path="db")

    assert verdict["best_match"] == "AUTO-UI-0530"
    assert verdict["classification"] == "Partially Covered"


def test_reference_qa_flag_is_reported_separately_from_portal_coverage():
    ref = _reference()
    ref["requirement_review"] = "QA confirmation required"
    verdict = classify_reference(ref, [_case()], portal_portal_path="db")
    assert verdict["classification"] == "Fully Covered"
    assert verdict["explicit_qa_review_flag"] is True
    assert "not treated as a live portal QA blocker" in verdict["notes"]


def test_portal_case_coverage_includes_platform_navigation_and_action_evidence():
    from app.models import TestCase

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            project = Project(name="coverage", slug="coverage")
            db.add(project)
            db.flush()
            home = Screen(project_id=project.id, screen_code="ON_06E", figma_node_id="1:1", name="Onboarding Step 4")
            policy = Screen(project_id=project.id, screen_code="ON_02G", figma_node_id="1:2", name="Privacy Policy")
            db.add_all([home, policy])
            db.flush()
            case = TestCase(
                project_id=project.id,
                screen_id=home.id,
                case_id="AUTO-UI-COVERAGE",
                title="Navigate through privacy and return",
                test_type="E2E",
                steps=("Navigation:\n1. From ON_06E, tap Privacy Policy to open ON_02G.\n"
                       "2. Press Back to return to ON_06E.\n\nExecution:\n1. Register."),
                expected_result="Return to ON_06E.",
                test_data=json.dumps({
                    "actions": [{"kind": "tap", "label": "Privacy Policy"}],
                    "metadata": {
                        "required_navigation_screen_ids_by_platform": {"android": [policy.id]},
                        "navigation_paths_by_platform": {"android": {
                            "screen_ids": [home.id, policy.id],
                            "steps": [{"text": "Back from ON_02G to ON_06E"}],
                        }},
                    },
                }),
            )
            db.add(case)
            db.flush()

            row = portal_case_rows(db, project.id)[0]

            assert {"ON_06E", "ON_02G"}.issubset(set(row["screen_codes"]))
            assert "Privacy Policy" in row["blob"]
            assert "Back" in row["blob"]
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
