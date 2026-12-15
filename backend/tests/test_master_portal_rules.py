"""Master portal rule regression tests (UI-LOC-001, NAV-PATH-001, explicit exclusions, zero-coverage, unified fix-coverage-gaps)."""
from __future__ import annotations

import ast
import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.database import SessionLocal, engine
from app.main import create_app
from app.migrations import ensure_figma_pipeline_schema
from app.models import Element, GeneratedScript, Locator, NavFlow, Project, QAClarification, Screen, TestCase
from app.services.ai.modules import fix_coverage_gaps, improve_test_cases, review_test_cases
from app.services.execution_plan_builder import build_execution_plan
from app.services.figma_ingest import ingest_figma_export
from app.services.navigation_completeness import LAUNCH_SCREEN_QUESTION_KEY
from app.services.portal_reports import script_validation_report
from app.services.script_generator import generate_script_for_case, read_script_content
from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness
from app.services.test_case_export import test_case_to_excel_row as tc_to_excel
from app.services.test_case_sequence import ORDER_QUESTION_PREFIX, build_sequence_context, element_coverage_breakdown
from app.services.ui_verification_rules import reconcile_project_ui_verification_rules
from tests.conftest import login_test_client


def _seed_project_with_screens(db, name: str = "MasterPortalTest"):
    ensure_figma_pipeline_schema(engine)
    p = Project(name=name, slug=f"{name.lower().replace(' ', '-')}-{id(db)}")
    db.add(p)
    db.flush()
    s1 = Screen(project_id=p.id, screen_code="S01", figma_node_id="1:1", name="Splash")
    s2 = Screen(project_id=p.id, screen_code="S02", figma_node_id="1:2", name="Onboarding Step 1")
    s3 = Screen(project_id=p.id, screen_code="S03", figma_node_id="1:3", name="Static Legal")
    s4 = Screen(project_id=p.id, screen_code="S04", figma_node_id="1:4", name="Sign Up Options (iOS)")
    db.add_all([s1, s2, s3, s4])
    db.flush()

    _b = lambda aid: json.dumps({"_portal": {"automationId": aid, "locatorId": aid, "locatorScope": "figma_extract"}})
    db.add_all([
        Element(project_id=p.id, screen_id=s1.id, element_key="splash_logo", name="Logo", type="image", bounds=_b("splash_logo")),
        Element(project_id=p.id, screen_id=s2.id, element_key="prog_ind", name="Progression", type="indicator", bounds=_b("prog_ind")),
        Element(project_id=p.id, screen_id=s2.id, element_key="step_title", name="Title", type="text", expected_copy="Welcome!", bounds=_b("step_title")),
        Element(project_id=p.id, screen_id=s2.id, element_key="step_desc", name="Description", type="text", expected_copy="Long description copy", bounds=_b("step_desc")),
        Element(project_id=p.id, screen_id=s2.id, element_key="swipe_hint", name="Description", type="text", expected_copy="Swipe to continue.", bounds=_b("swipe_hint")),
        Element(project_id=p.id, screen_id=s2.id, element_key="status_time", name="Time", type="text", expected_copy="9:41"),
        Element(project_id=p.id, screen_id=s3.id, element_key="legal_body", name="Body", type="text", expected_copy="Terms"),
        Element(project_id=p.id, screen_id=s4.id, element_key="btn_apple", name="Apple", type="button", expected_copy="Sign up with Apple", bounds=_b("btn_apple")),
    ])
    db.flush()

    for sid, key, strat, val, copy, plat in [
        (s1.id, "splash_logo", "ID", "splash_logo", None, "android"),
        (s2.id, "prog_ind", "ID", "prog_ind", None, "android"),
        (s2.id, "step_title", "ID", "step_title", "Welcome!", "android"),
        (s2.id, "step_desc", "ID", "step_desc", "Long description copy", "android"),
        (s2.id, "swipe_hint", "ID", "swipe_hint", "Swipe to continue.", "android"),
        (s4.id, "btn_apple", "ACCESSIBILITY_ID", "btn_apple", "Sign up with Apple", "ios"),
    ]:
        db.add(Locator(
            project_id=p.id, screen_id=sid, element_key=key, platform=plat, strategy=strat, value=val,
            observed_content=copy, source="figma_extract", provenance_status="figma_authoritative",
            verification_status="figma_extracted",
        ))
    db.add_all([
        NavFlow(project_id=p.id, flow_key=f"f1.{p.id}", from_screen_id=s1.id, to_screen_id=s2.id,
                steps_json=json.dumps({"kind": "resolved_edge", "evidence": "approved_dfd", "trigger": {"type": "AFTER_TIMEOUT"}})),
        NavFlow(project_id=p.id, flow_key=f"f2.{p.id}", from_screen_id=s2.id, to_screen_id=s3.id,
                steps_json=json.dumps({"kind": "resolved_edge", "evidence": "approved_dfd", "trigger": {"type": "ON_CLICK", "locatorId": "step_title"}})),
        NavFlow(project_id=p.id, flow_key=f"f3.{p.id}", from_screen_id=s2.id, to_screen_id=s4.id,
                steps_json=json.dumps({"kind": "resolved_edge", "evidence": "approved_dfd", "trigger": {"type": "ON_CLICK", "locatorId": "swipe_hint"}})),
        QAClarification(
            project_id=p.id, question_key=LAUNCH_SCREEN_QUESTION_KEY, screen_id=s1.id,
            category="navigation", question="Entry screen?", status="approved", answer=s1.name,
            answer_meta_json=json.dumps({"screen_id": s1.id, "screen_name": s1.name}),
        ),
        QAClarification(
            project_id=p.id, question_key=f"{ORDER_QUESTION_PREFIX}{s2.id}", screen_id=s2.id,
            category="navigation", question="Order?", status="approved", answer=f"{s3.id},{s4.id}",
            answer_meta_json=json.dumps({"order": [s3.id, s4.id]}),
        ),
    ])
    db.commit()
    return p, s1, s2, s3, s4


def test_explicit_element_exclusion_persists_across_reconcile_and_resync(tmp_path: Path) -> None:
    client = TestClient(create_app())
    login_test_client(client)
    with SessionLocal() as db:
        p, _, s2, _, _ = _seed_project_with_screens(db, "ExclProj")
        desc_el = db.query(Element).filter_by(project_id=p.id, screen_id=s2.id, element_key="step_desc").one()
        desc_id = desc_el.id
        tc_ui = TestCase(
            project_id=p.id, screen_id=s2.id, case_id="UI-EX-1", module=s2.name,
            title="Consolidated UI on Step 1", test_type="UI Verification", approval_status="approved",
            steps="Navigation:\n1. Initialize clean app state\n2. Launch the application\n3. Wait for and verify 'Splash' is displayed [splash_logo]\n\nExecution:\n1. Confirm screen",
            expected_result="Navigation path (NAV-PATH-001):\n1. App closed\n\nTest results:\n1. 'Title' displays exact text 'Welcome!'\n2. 'Description' displays exact text 'Long description copy'\n3. 'Description' displays exact text 'Swipe to continue.'",
            test_data=json.dumps({"category": "ui", "assertions": []}),
        )
        db.add(tc_ui)
        db.commit()
        pid, pslug, sid = p.id, p.slug, s2.id

    r = client.post(
        f"/api/elements/{desc_id}/exclusion",
        params={"project_id": pid},
        json={"excluded_from_ui": True, "exclusion_reason": "Excluded long description copy"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["excluded_from_ui"] is True

    resync_file = tmp_path / "resync.json"
    resync_file.write_text(json.dumps({
        "fileKey": "fkey1",
        "screens": [{
            "id": "1:2",
            "name": "Onboarding Step 1",
            "components": [
                {"id": "n1", "automationId": "step_desc", "name": "Description", "expectedCopy": "Long description copy"},
            ],
        }],
    }), encoding="utf-8")

    with SessionLocal() as db:
        reconcile_project_ui_verification_rules(db, pid, platform="android", regenerate_scripts=True)
        ctx = build_sequence_context(db, pid, platform="android")
        bd = element_coverage_breakdown(ctx, sid)
        assert bd["eligible_count"] == 3
        assert bd["excluded_count"] == 2
        tc = db.query(TestCase).filter_by(project_id=pid, case_id="UI-EX-1").one()
        assert "Wait for and verify" not in (tc.steps or "")
        assert "Navigation path (NAV-PATH-001):" not in (tc.expected_result or "")
        assert "step_desc" not in (tc.steps or "")
        assert "Swipe to continue." in (tc.expected_result or "")
        ingest_figma_export(db, project_id=pid, project_slug=pslug, path=resync_file)
        refreshed_desc = db.query(Element).filter_by(id=desc_id).one()
        assert refreshed_desc.excluded_from_ui is True
        assert refreshed_desc.exclusion_reason == "Excluded long description copy"


def test_zero_coverage_ui_classifies_readiness_and_excludes_from_execution() -> None:
    with SessionLocal() as db:
        p, _, _, s3, _ = _seed_project_with_screens(db, "ZeroCovProj")
        tc_zero = TestCase(
            project_id=p.id, screen_id=s3.id, case_id="UI-ZERO-99", module=s3.name,
            title="Verify Static Legal UI", test_type="UI Verification", approval_status="approved",
            steps="Navigation:\n1. Initialize clean app state\n2. Launch the application\n3. Wait for automatic transition\n4. On 'Onboarding Step 1', tap 'step_title' to navigate to 'Static Legal'\n\nExecution:\n1. Confirm screen 'Static Legal' layout is displayed",
            expected_result="No automated UI coverage",
            test_data=json.dumps({"category": "ui", "assertions": []}),
        )
        db.add(tc_zero)
        db.commit()
        reconcile_project_ui_verification_rules(db, p.id, platform="android", regenerate_scripts=True)
        sc = db.query(GeneratedScript).filter_by(project_id=p.id, case_id="UI-ZERO-99", platform="android").one()
        assert compute_script_readiness(db, sc) == ScriptReadinessStatus.NO_AUTOMATED_UI_COVERAGE
        code = read_script_content(sc)
        ast.parse(code)
        assert "pytest.skip(" in code
        assert "No automated UI verification coverage" in code
        val = script_validation_report(db, p.id, platform="android")
        assert val["validation_summary"]["no_automated_ui_coverage"] == 1
        assert val["validation_summary"]["design_ready"] == 0
        plan = build_execution_plan(db, p.id, platform="android", persist=False)
        assert plan["blocked_cases"]
        row = tc_to_excel(db.query(TestCase).filter_by(project_id=p.id, case_id="UI-ZERO-99").one())
        assert row[15] == "No Automated UI Coverage"


def test_unified_fix_coverage_gaps_and_review_improve_isolation() -> None:
    with SessionLocal() as db:
        p, _, _, _, s4 = _seed_project_with_screens(db, "UnifiedFixProj")
        pid = p.id
        r1 = fix_coverage_gaps(db, pid, use_ai=False, platform="android")
        assert r1["inserted_count"] >= 1
        r2 = fix_coverage_gaps(db, pid, use_ai=False, platform="android")
        assert r2["inserted_count"] == 0
        assert r2["updated_count"] == 0
        assert r2["message"] == "No coverage gaps found. Existing test coverage is up to date."
        rev = review_test_cases(db, pid)
        assert not any("status_time" in str(f) for f in rev["deterministic"]["findings"])
        imp = improve_test_cases(db, pid)
        assert imp["deterministic"]["normalized_count"] == 0
        tc_ios = TestCase(
            project_id=pid, screen_id=s4.id, case_id="FUNC-APPLE-1", module=s4.name,
            title="Verify Sign up with Apple initiates Apple flow on iOS", test_type="Positive", approval_status="approved",
            steps="Navigation:\n1. Initialize clean app state\n2. Launch\n\nExecution:\n1. Tap Apple.\n2. Verify Apple sheet per DFD.",
            expected_result="Apple sheet opens.",
            test_data=json.dumps({"category": "positive", "actions": [{"kind": "tap", "locator_key": "btn_apple"}], "assertions": []}),
        )
        db.add(tc_ios)
        db.commit()
        sc_ios = generate_script_for_case(db, tc_ios, platform="ios")
        sem_ios = json.loads(sc_ios.semantic_json)
        assert sem_ios["blocked"] is True
        assert compute_script_readiness(db, sc_ios) == ScriptReadinessStatus.BLOCKED


def test_review_improve_and_ui_reconcile_leave_superseded_cases_untouched() -> None:
    with SessionLocal() as db:
        p, _, _, _, screen = _seed_project_with_screens(db, "SupersededReviewIsolation")
        historical = TestCase(
            project_id=p.id, screen_id=screen.id, case_id="HIST-SUPERSEDED-001",
            title="Historical case", test_type="Functional", approval_status="approved",
            automation_readiness="superseded|TC-GEN-UNIV-001",
            steps="Execution:\n1. Wait for and verify 'Home' is displayed",
            expected_result="Navigation path (NAV-PATH-001): Home\n\nTest results:\nThe historical outcome.",
            test_data=json.dumps({"metadata": {"superseded_by_rule": "TC-GEN-UNIV-001"}}),
        )
        db.add(historical)
        db.commit()
        before = (historical.steps, historical.expected_result, historical.test_data)
        pid, case_id = p.id, historical.case_id

        reviewed = review_test_cases(db, pid, case_ids=[case_id])
        improved = improve_test_cases(db, pid, case_ids=[case_id])
        reconciled = reconcile_project_ui_verification_rules(db, pid, regenerate_scripts=False)

        db.refresh(historical)
        assert reviewed["cases_analyzed"] == 0
        assert improved["cases_analyzed"] == 0
        assert improved["deterministic"]["normalized_count"] == 0
        assert reconciled["total_cases"] == 0
        assert (historical.steps, historical.expected_result, historical.test_data) == before
        assert historical.automation_readiness.startswith("superseded|")


def test_fix_coverage_gaps_http_endpoint_not_405_and_idempotent() -> None:
    with SessionLocal() as db:
        p, _, _, _, _ = _seed_project_with_screens(db, "FixGapsHttpProj")
        pid = p.id
    client = TestClient(create_app())
    login_test_client(client)
    r1 = client.post(f"/api/test-cases/fix-coverage-gaps?project_id={pid}", json={"use_ai": False, "platform": "android"})
    assert r1.status_code == 200, f"Expected 200, got {r1.status_code}: {r1.text}"
    d1 = r1.json()
    assert d1["inserted_count"] >= 1
    r2 = client.post(f"/api/test-cases/fix-coverage-gaps?project_id={pid}", json={})
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["inserted_count"] == 0 and d2["updated_count"] == 0
    assert d2["message"] == "No coverage gaps found. Existing test coverage is up to date."


def test_review_improve_structured_payload_cache_invalidation_and_apply(monkeypatch) -> None:
    from types import SimpleNamespace

    from app.models import AiSetting
    from app.services.ai import config_store, service as ai_service
    from app.services.ai.modules import decide_module_suggestion
    from app.services.ai.providers import ProviderResult

    cursor_key = "crsr_" + "f1e2d3c4b5a697887766554433221100"
    calls: list[str] = []
    responses: list[Any] = []

    class _FakeProvider:
        name = "cursor"

        def configured(self) -> bool:
            return True

        def list_models(self):
            return [{"id": "composer-2.5"}]

        def generate(self, prompt, *, model=None, images=None):
            calls.append(prompt)
            r = responses.pop(0) if responses else "{}"
            return ProviderResult("cursor", model or "composer-2.5", text=r, tokens_in=20, tokens_out=15, tokens_total=35, usage_reported=True)

    monkeypatch.setattr(ai_service, "provider_factory", lambda db: (_FakeProvider(), None, [cursor_key]))
    monkeypatch.setattr(ai_service, "_sleep", lambda s: None)
    try:
        with SessionLocal() as db:
            config_store.save_provider_key(db, "cursor", cursor_key, "test")
            config_store.update_config(
                db,
                {"ai_enabled": True, "cursor_model": "composer-2.5", "modules": {k: True for k in config_store.AI_MODULES}},
                "test",
            )
            p, _, s2, _, _ = _seed_project_with_screens(db, "AiReviewImproveProj")
            pid = p.id
            tc = TestCase(
                project_id=pid, screen_id=s2.id, case_id="REV-IMP-01", module=s2.name,
                title="Verify step 1 title", test_type="UI", approval_status="approved",
                steps="Navigation:\n1. Launch\n\nExecution:\n1. Check screen title.",
                expected_result="Navigation path (NAV-PATH-001):\nOld bloat\n\nTest results:\nTitle matches.",
                test_data=json.dumps({"category": "ui", "assertions": [{"element_id": 1, "automation_id": "step_title", "locator_key": "step_title", "method": "verify_exact_text", "expected_copy": "Welcome!"}]}),
            )
            db.add(tc)
            db.commit()

            # 1) Invalid AI JSON surfaces explicit non-ok status and never an empty clean message
            responses.append("NOT VALID JSON")
            responses.append("STILL INVALID")
            bad = review_test_cases(db, pid)
            assert bad["ai"] is not None and bad["ai"]["status"] == "invalid_output"
            assert bad["no_issues_message"] is None

            # 2) Valid AI improvement payload returns full diff & persists when accepted
            imp_payload = {
                "summary": "Clarified step assertion for step_title",
                "findings": [
                    {
                        "case_id": "REV-IMP-01",
                        "issue_type": "improvement",
                        "severity": "medium",
                        "description": "Use explicit exact-text check against approved Figma copy.",
                        "recommendation": "Assert step_title equals 'Welcome!'.",
                        "original_objective": "Verify step 1 title",
                        "original_steps": ["Check screen title."],
                        "improved_steps": ["Assert step_title text equals 'Welcome!'."],
                        "original_expected": "Title matches.",
                        "improved_expected": "step_title displays exact text 'Welcome!'.",
                        "evidence": "Figma element step_title",
                        "approval_impact": "none",
                    }
                ],
                "gap_cases": [],
            }
            responses.append(json.dumps(imp_payload))
            imp1 = improve_test_cases(db, pid)
            assert imp1["cases_analyzed"] == 1
            assert len(imp1["suggestions"]) == 1
            sug = imp1["suggestions"][0]
            assert sug["payload"]["improved_expected"] == "step_title displays exact text 'Welcome!'."
            assert len(calls) == 3  # 2 retries for bad JSON + 1 call for imp1

            # 3) Repeat call still shows pending suggestion without making another AI call
            imp2 = improve_test_cases(db, pid)
            assert len(imp2["suggestions"]) == 1 and imp2["suggestions"][0]["id"] == sug["id"]
            assert len(calls) == 3

            # 4) Rejecting another suggestion leaves case unchanged; accepting imp1 updates case cleanly
            decided = decide_module_suggestion(db, pid, sug["id"], action="accept", actor="qa")
            assert decided["affected_records"][0]["change"] == "improved_case"
            updated_tc = db.query(TestCase).filter_by(project_id=pid, case_id="REV-IMP-01").one()
            assert "step_title displays exact text 'Welcome!'." in (updated_tc.expected_result or "")
            assert "Navigation path (NAV-PATH-001):" not in (updated_tc.expected_result or "")

            # 5) Test case update invalidates cache key for next review; clean project returns explicit no_issues_message
            responses.append(json.dumps({"summary": "All compliant.", "findings": [], "gap_cases": []}))
            rev_after = review_test_cases(db, pid)
            assert len(calls) == 4
            assert rev_after["ai_summary"] == "All compliant."
            assert rev_after["deterministic"]["findings"]  # surfaced when deterministic findings exist

            p_clean, _, cs2, _, _ = _seed_project_with_screens(db, "CleanReviewProj")
            fix_coverage_gaps(db, p_clean.id, use_ai=False, platform="android")
            rev_clean = review_test_cases(db, p_clean.id, screen_id=cs2.id)
            assert rev_clean["no_issues_message"] == "No issues found. The selected test cases comply with the current portal rules."
    finally:
        with SessionLocal() as db:
            for row in db.query(AiSetting).all():
                db.delete(row)
            db.commit()


def test_generated_script_imports_os_and_preserves_transient_transition_assert() -> None:
    with SessionLocal() as db:
        p, s1, _, _, _ = _seed_project_with_screens(db, "ScriptGenGuardsProj")
        db.add(Locator(project_id=p.id, screen_id=s1.id, element_key="inp_pwd", platform="android", strategy="ID", value="inp_pwd", verification_status="figma_extracted", source="figma"))
        db.add(Locator(project_id=p.id, screen_id=s1.id, element_key="btn_go", platform="android", strategy="ID", value="btn_go", verification_status="figma_extracted", source="figma"))
        db.add(Locator(project_id=p.id, screen_id=s1.id, element_key="err_msg", platform="android", strategy="ID", value="err_msg", verification_status="figma_extracted", source="figma"))
        tc_fix = TestCase(
            project_id=p.id, screen_id=s1.id, case_id="FIX-OS-1", module=s1.name,
            title="Invalid password error", test_type="Field Validation", approval_status="approved",
            steps="Navigation:\n1. Initialize clean app state\n2. Launch\n\nExecution:\n1. Enter invalid password.\n2. Tap Go.",
            expected_result="Validation error displayed.",
            test_data=json.dumps({
                "category": "validation",
                "navigation_path": [{"kind": "clean_state_init"}, {"kind": "launch"}, {"kind": "sync_target", "screen_id": s1.id, "anchors": [["ID", "splash_logo", "splash_logo"]], "is_transient": False}],
                "actions": [
                    {"kind": "input", "locator_key": "inp_pwd", "data": {"fixture_ref": "FIXTURE_INVALID_PASSWORD"}},
                    {"kind": "tap", "locator_key": "btn_go"},
                ],
                "assertions": [{"kind": "validation_error_displayed", "locator_key": "err_msg", "expected_copy": "Invalid password"}],
            }),
        )
        tc_tr = TestCase(
            project_id=p.id, screen_id=s1.id, case_id="TR-SPLASH-1", module=s1.name,
            title="Navigate to Splash", test_type="Transition", approval_status="approved",
            steps="Navigation:\n1. Initialize clean app state\n2. Launch\n\nExecution:\n1. Reach Splash.",
            expected_result="Splash screen visible.",
            test_data=json.dumps({
                "category": "navigation",
                "navigation_path": [{"kind": "clean_state_init"}, {"kind": "launch"}, {"kind": "sync_target", "screen_id": s1.id, "anchors": [["ID", "splash_logo", "splash_logo"]], "is_transient": True}],
                "actions": [{"kind": "navigate", "target_screen_id": s1.id, "steps": [{"kind": "nav", "text": "Entry"}]}],
                "assertions": [{"kind": "screen_visible", "screen_code": "S01"}],
            }),
        )
        db.add_all([tc_fix, tc_tr])
        db.commit()
        sc_fix = generate_script_for_case(db, tc_fix, platform="android")
        sc_tr = generate_script_for_case(db, tc_tr, platform="android")
        code_fix = read_script_content(sc_fix)
        code_tr = read_script_content(sc_tr)
        assert "import os\n" in code_fix and "os.getenv('FIXTURE_INVALID_PASSWORD')" in code_fix
        assert "assert_screen_loaded(" in code_tr
