"""Regression tests for decoupled design-time Figma automation preparation pipeline.

Validates (with zero physical devices, zero APK, zero Appium server, zero live Figma API):
1. Android strategy persistence across repeated Figma locator syncs (ID + disableIdLocatorAutocompletion).
2. Complete offline script generation & static validation producing Design Ready / Pending Runtime Validation.
3. Gesture (swipe) and automatic Splash (AFTER_TIMEOUT) script compilation without fabricating IDs.
4. Honest blocking ONLY for controls genuinely missing Figma Automation IDs.
5. Redundant visual-route deduplication & human-readable QA clarifications (no raw internal keys).
6. Separate Design-Time vs Runtime Readiness metrics (7 dimensions; never conflating design with runtime).
"""
from __future__ import annotations

import ast
import json
import uuid

from sqlalchemy import select

from app.database import SessionLocal
from app.models import Element, Locator, NavFlow, QAClarification, Screen, TestCase
from app.services.figma_locator_sync import extract_exact_figma_locator, sync_locators_strict_from_figma
from app.services.nav_flows import build_nav_flow_graph, reconcile_redundant_navigation_flows
from app.services.navigation_completeness import STATUS_COMPLETE, apply_nav_path_rule, nav_path_status_for_case
from app.services.projects import create_project
from app.services.qa_clarifications import sync_qa_clarifications
from app.services.readiness import build_readiness_gates
from app.services.script_execution_adapter import validate_script_run_plan
from app.services.script_generator import generate_script_for_case, read_script_content
from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness
from app.services.test_case_locator_mapper import remap_project_test_case_locators
from app.services.test_case_sequence import apply_sequence_rule


def _new_project(db, label: str):
    return create_project(db, name=f"{label}-{uuid.uuid4().hex[:6]}", activate=False)


def test_android_strategy_persists_across_figma_sync_and_preserves_verified() -> None:
    with SessionLocal() as db:
        proj = _new_project(db, "AndroidStratPersist")
        sc = Screen(project_id=proj.id, screen_code="ON_03C", figma_node_id="10:1", name="ON_03C · Log In")
        db.add(sc)
        db.flush()
        el_bare = Element(
            project_id=proj.id,
            screen_id=sc.id,
            element_key="auth_login_btn_submit",
            name="auth_login_btn_submit",
            type="button",
            expected_copy="Log In",
            figma_component_node="10:2",
        )
        el_tid = Element(
            project_id=proj.id,
            screen_id=sc.id,
            element_key="tid:legacy_btn",
            name="tid:legacy_btn",
            type="button",
            expected_copy="Legacy",
            figma_component_node="10:3",
        )
        db.add_all([el_bare, el_tid])
        db.commit()

        # Backward compat when platform omitted vs platform-aware extraction
        assert extract_exact_figma_locator(el_bare) == ("ACCESSIBILITY_ID", "auth_login_btn_submit")
        assert extract_exact_figma_locator(el_bare, platform="android") == ("ID", "auth_login_btn_submit")
        assert extract_exact_figma_locator(el_bare, platform="ios") == ("ACCESSIBILITY_ID", "auth_login_btn_submit")
        assert extract_exact_figma_locator(el_tid, platform="android") == ("ACCESSIBILITY_ID", "tid:legacy_btn")

        # Sync Android twice — strategy must STAY ID and second sync must report 0 modified!
        r1 = sync_locators_strict_from_figma(db, proj.id, platform="android")
        assert r1["added_count"] == 2
        loc_bare = db.scalar(
            select(Locator).where(
                Locator.project_id == proj.id,
                Locator.platform == "android",
                Locator.value == "auth_login_btn_submit",
            )
        )
        assert loc_bare is not None
        assert loc_bare.strategy == "ID"
        assert "disable_id_autocompletion=1" in (loc_bare.notes or "")
        assert "figma_id=auth_login_btn_submit" in (loc_bare.notes or "")

        r2 = sync_locators_strict_from_figma(db, proj.id, platform="android")
        assert r2["modified_count"] == 0
        db.refresh(loc_bare)
        assert loc_bare.strategy == "ID"

        # If a runtime-verified locator confirmed ACCESSIBILITY_ID on device, Figma sync must NEVER revert or mark stale
        loc_bare.verification_status = "verified"
        loc_bare.strategy = "ACCESSIBILITY_ID"
        db.commit()
        r3 = sync_locators_strict_from_figma(db, proj.id, platform="android")
        assert r3["marked_stale_count"] == 0
        db.refresh(loc_bare)
        assert loc_bare.verification_status == "verified"
        assert loc_bare.strategy == "ACCESSIBILITY_ID"


def test_offline_design_time_script_generation_and_separate_readiness_metrics() -> None:
    with SessionLocal() as db:
        proj = _new_project(db, "OfflineDesignPipeline")
        pid = proj.id

        # 3 screens: transient Splash (0 locators) -> Onboarding (swipe + button) -> Sign Up Options
        s_splash = Screen(project_id=pid, screen_code="ON_06A", figma_node_id="1:1", name="ON_06A · Splash screen")
        s_ob1 = Screen(project_id=pid, screen_code="ON_06B", figma_node_id="1:2", name="ON_06B · Onboarding 1")
        s_ob2 = Screen(project_id=pid, screen_code="ON_06E", figma_node_id="1:3", name="ON_06E · Onboarding Final")
        s_signup = Screen(project_id=pid, screen_code="ON_02B", figma_node_id="1:4", name="ON_02B · Sign Up Options")
        s_privacy = Screen(project_id=pid, screen_code="ON_02G", figma_node_id="1:5", name="ON_02G · Privacy Policy")
        db.add_all([s_splash, s_ob1, s_ob2, s_signup, s_privacy])
        db.flush()

        # Elements with exact developer Figma IDs (notice Privacy Policy has NO developer ID!)
        db.add_all(
            [
                Element(project_id=pid, screen_id=s_splash.id, element_key="auth_splash_screen", name="auth_splash_screen", type="screen", figma_component_node="2:6"),
                Element(project_id=pid, screen_id=s_ob1.id, element_key="auth_onboarding_screen", name="auth_onboarding_screen", type="screen", figma_component_node="2:1"),
                Element(project_id=pid, screen_id=s_ob2.id, element_key="auth_onboarding_screen", name="auth_onboarding_screen", type="screen", figma_component_node="2:2"),
                Element(project_id=pid, screen_id=s_ob2.id, element_key="auth_onboarding_btn_get_started", name="auth_onboarding_btn_get_started", type="button", expected_copy="Get Started!", figma_component_node="2:3"),
                Element(project_id=pid, screen_id=s_signup.id, element_key="auth_signup_options_screen", name="auth_signup_options_screen", type="screen", figma_component_node="2:4"),
                Element(project_id=pid, screen_id=s_privacy.id, element_key="auth_privacy_policy_screen", name="auth_privacy_policy_screen", type="screen", figma_component_node="2:5"),
            ]
        )
        db.flush()

        sync_locators_strict_from_figma(db, pid, platform="android")

        # Flow starting point + explicit Figma reactions
        db.add_all(
            [
                NavFlow(
                    project_id=pid,
                    flow_key="fsp.splash",
                    from_screen_id=s_splash.id,
                    to_screen_id=None,
                    steps_json=json.dumps({"kind": "flow_starting_point", "name": "Launch"}),
                ),
                NavFlow(
                    project_id=pid,
                    flow_key="e.splash.ob1",
                    from_screen_id=s_splash.id,
                    to_screen_id=s_ob1.id,
                    steps_json=json.dumps({"kind": "resolved_edge", "evidence": "figma_reaction", "trigger": {"type": "AFTER_TIMEOUT", "name": "ON_06A · Splash screen"}}),
                ),
                NavFlow(
                    project_id=pid,
                    flow_key="e.ob1.ob2",
                    from_screen_id=s_ob1.id,
                    to_screen_id=s_ob2.id,
                    steps_json=json.dumps({"kind": "resolved_edge", "evidence": "figma_reaction", "trigger": {"type": "DRAG", "name": "Prototype · Swipe left · Next page"}}),
                ),
                NavFlow(
                    project_id=pid,
                    flow_key="e.ob2.signup",
                    from_screen_id=s_ob2.id,
                    to_screen_id=s_signup.id,
                    steps_json=json.dumps({"kind": "resolved_edge", "evidence": "figma_reaction", "trigger": {"type": "ON_CLICK", "name": "Prototype · Get Started!"}}),
                ),
                NavFlow(
                    project_id=pid,
                    flow_key="e.ob2.privacy",
                    from_screen_id=s_ob2.id,
                    to_screen_id=s_privacy.id,
                    steps_json=json.dumps({"kind": "resolved_edge", "evidence": "figma_reaction", "trigger": {"type": "ON_CLICK", "name": "Prototype · Privacy Policy"}}),
                ),
            ]
        )
        db.flush()

        # 3 test cases:
        # 1) Splash auto-transition (automatable without element locator)
        # 2) Sign Up Options arrival via Swipe + Get Started button (exact Figma IDs, ZERO runtime verification!)
        # 3) Privacy Policy arrival via unlabelled Privacy Policy link (must stay honestly Blocked!)
        tc_splash = TestCase(
            project_id=pid,
            case_id="DT-0001",
            screen_id=s_splash.id,
            title="Verify automatic transition from ON_06A · Splash screen to ON_06B",
            test_type="Functional",
            approval_status="approved",
            steps="1. Launch app",
            expected_result="Transitions to ON_06B",
            test_data=json.dumps(
                {
                    "actions": [
                        {
                            "kind": "verify_figma_transition",
                            "trigger_type": "AFTER_TIMEOUT",
                            "trigger_name": "ON_06A · Splash screen",
                            "destination_screen_id": s_ob1.id,
                            "destination_screen_code": "ON_06B",
                        }
                    ],
                    "assertions": [{"kind": "screen_visible", "screen_code": "ON_06A"}],
                }
            ),
        )
        tc_signup = TestCase(
            project_id=pid,
            case_id="DT-0002",
            screen_id=s_signup.id,
            title="Verify Sign Up Options loads after onboarding Get Started",
            test_type="Screen Verification",
            approval_status="approved",
            steps="1. Launch app",
            expected_result="Sign Up Options displayed",
            test_data=json.dumps(
                {
                    "required_locator_keys": ["auth_signup_options_screen", "screen_name", "time"],
                    "assertions": [
                        {"kind": "screen_visible", "screen_code": "ON_02B"},
                        {"kind": "text", "locator_key": "time", "expected_copy": "9:41"},
                    ],
                }
            ),
        )
        tc_privacy = TestCase(
            project_id=pid,
            case_id="DT-0003",
            screen_id=s_privacy.id,
            title="Verify Privacy Policy screen loads",
            test_type="Navigation",
            approval_status="approved",
            steps="1. Launch app",
            expected_result="Privacy Policy displayed",
            test_data=json.dumps({"assertions": [{"kind": "screen_visible", "screen_code": "ON_02G"}]}),
        )
        db.add_all([tc_splash, tc_signup, tc_privacy])
        db.commit()

        # Remap + apply NAV-PATH-001 & TC-SEQ-001 deterministically
        remap = remap_project_test_case_locators(db, pid, platform="android")
        assert remap["fabricated_keys_removed"] >= 2  # screen_name and time removed!
        apply_nav_path_rule(db, pid, platform="android")
        apply_sequence_rule(db, pid, platform="android")

        # Generate scripts offline with 0 connected devices and 0 runtime verification!
        s1 = generate_script_for_case(db, db.get(TestCase, tc_splash.id), platform="android")
        s2 = generate_script_for_case(db, db.get(TestCase, tc_signup.id), platform="android")
        s3 = generate_script_for_case(db, db.get(TestCase, tc_privacy.id), platform="android")

        for s in (s1, s2, s3):
            assert s.syntax_valid is True
            ast.parse(read_script_content(s))

        # DT-0001 (Splash auto-transition) & DT-0002 (Sign Up Options via Figma IDs) -> Ready for Execution
        assert compute_script_readiness(db, s1) == ScriptReadinessStatus.READY_FOR_EXECUTION
        assert compute_script_readiness(db, s2) == ScriptReadinessStatus.READY_FOR_EXECUTION
        code2 = read_script_content(s2)
        assert "configure_android_locator_settings(driver)" in code2
        assert "auth_onboarding_btn_get_started" in code2
        assert "auth_signup_options_screen" in code2
        assert "'ID'" in code2

        # DT-0003 (Privacy Policy link genuinely missing Figma Automation ID) -> Pending Developer ID Implementation (never Blocked by navigation)
        assert compute_script_readiness(db, s3) == ScriptReadinessStatus.PENDING_DEVELOPER_ID
        sem3 = json.loads(s3.semantic_json or "{}")
        assert sem3["blocked"] is True
        assert any("Privacy Policy" in r for r in sem3["blocked_reasons"])

        # A stale generated file must not hide a genuine required-ID dependency.
        # Keep the case visible as Pending Developer ID until the approved Figma
        # mapping arrives; execution is still blocked by the locator gate.
        s3.syntax_message = "outdated:case_revised"
        db.commit()
        assert compute_script_readiness(db, s3) == ScriptReadinessStatus.PENDING_DEVELOPER_ID

        # Execution preflight must allow Design Ready scripts directly without pre-run runtime locator verification
        # (actual locator availability is validated automatically during Appium execution; real runs still require authorize_device + live preflight)
        plan = validate_script_run_plan(db, pid, platform="android", case_ids=["DT-0002", "DT-0003"])
        assert plan["executable_count"] == 1
        assert plan["executable"][0]["case_id"] == "DT-0002"
        assert plan["executable"][0]["runtime_locator_validation"] == "automatic_during_execution"
        assert plan["blocked_count"] == 1
        assert plan["blocked"][0]["case_id"] == "DT-0003"

        # Readiness gates must NOT block on missing runtime locator verification; design readiness stays separated from runtime
        readiness = build_readiness_gates(db, proj)
        assert readiness["gates"]["locators_verified"]["status"] == "ready"
        assert readiness["gates"]["scripts_ready"]["status"] == "ready"
        assert readiness["gates"]["execution_allowed"]["status"] == "ready"
        assert set(readiness["dimensions"].keys()) == {
            "figma_extraction_completeness",
            "navigation_resolution",
            "design_time_locator_mapping",
            "test_case_completeness",
            "script_generation_readiness",
            "runtime_verification",
            "execution_readiness",
        }
        assert readiness["dimensions"]["script_generation_readiness"]["ready_count"] == 2
        assert readiness["dimensions"]["runtime_verification"]["optional"] is True
        assert readiness["dimensions"]["runtime_verification"]["ready_count"] == 0
        assert readiness["dimensions"]["execution_readiness"]["ready_count"] == 0
        assert readiness["runtime_readiness_status"] == "pending_runtime_validation"
        assert readiness["design_readiness_status"] in {"ready", "partial"}


def test_redundant_visual_route_dedupe_and_human_readable_clarifications() -> None:
    with SessionLocal() as db:
        proj = _new_project(db, "VisualRouteDedupe")
        pid = proj.id

        s_login = Screen(project_id=pid, screen_code="ON_03C", figma_node_id="10:1", name="ON_03C · Log In with Email")
        s_err = Screen(project_id=pid, screen_code="ON_05F", figma_node_id="10:2", name="ON_05F · Log In · Invalid credentials")
        s_home = Screen(project_id=pid, screen_code="CR_01B", figma_node_id="10:3", name="CR_01B · Home · Logged out")
        db.add_all([s_login, s_err, s_home])
        db.flush()

        # Native figma_reaction covers ON_03C -> ON_05F
        f_native = NavFlow(
            project_id=pid,
            flow_key="figma.nav.edge.ON_03C->ON_05F.figma_reaction.abc",
            from_screen_id=s_login.id,
            to_screen_id=s_err.id,
            steps_json=json.dumps(
                {
                    "kind": "resolved_edge",
                    "evidence": "figma_reaction",
                    "trigger": {"type": "ON_CLICK", "name": "Prototype · Log In"},
                }
            ),
        )
        # Redundant unresolved visual_navigation_route (like QA-1339!)
        f_vis_dup = NavFlow(
            project_id=pid,
            flow_key="figma.nav.unresolved.visual_navigation_route.dup123",
            from_screen_id=None,
            to_screen_id=None,
            steps_json=json.dumps(
                {
                    "kind": "unresolved",
                    "evidence": "visual_navigation_route",
                    "to_screen_id": s_err.id,
                    "candidates": [s_home.id, s_login.id],
                    "label_text": "Invalid credentials",
                    "connector_name": "Invalid credentials feedback",
                    "trigger": {"label": "Invalid credentials", "direction": "down"},
                    "reason": "Visual navigation route endpoints could not be unambiguously resolved",
                }
            ),
        )
        # Genuine unresolved route (should generate a human-readable business question, NO raw flow_key!)
        f_gen_unres = NavFlow(
            project_id=pid,
            flow_key="figma.nav.unresolved.visual_navigation_route.real999",
            from_screen_id=s_login.id,
            to_screen_id=None,
            steps_json=json.dumps(
                {
                    "kind": "unresolved",
                    "evidence": "visual_navigation_route",
                    "candidates": [s_home.id],
                    "label_text": "Successful authentication",
                    "trigger": {"label": "Successful authentication", "direction": "right"},
                    "reason": "Destination screen for successful login is not in imported scope.",
                }
            ),
        )
        db.add_all([f_native, f_vis_dup, f_gen_unres])
        db.flush()

        # Seed a stale legacy clarification for the redundant visual route (like QA-1339)
        q_stale = QAClarification(
            project_id=pid,
            question_key="nav:unresolved:figma.nav.unresolved.visual_navigation_route.dup123",
            category="navigation",
            question="On 'Unknown screen', what is the confirmed destination screen after activating 'figma.nav.unresolved.visual_navigation_route.dup123'?",
            reason="Legacy technical question",
            status="answered",
        )
        # Seed an already-approved QA clarification (must NEVER be modified!)
        q_approved = QAClarification(
            project_id=pid,
            question_key="nav:unresolved:figma.nav.unresolved.keep_approved",
            category="navigation",
            question="Previously approved question",
            answer="Keep me",
            status="approved",
        )
        db.add_all([q_stale, q_approved])
        db.commit()

        rec = reconcile_redundant_navigation_flows(db, pid)
        assert rec["superseded_count"] == 1
        assert f_vis_dup.id in rec["superseded_flow_ids"]

        graph = build_nav_flow_graph(db, pid)
        assert len(graph["edges"]) == 1
        assert len(graph["unresolved_connections"]) == 1
        assert graph["unresolved_connections"][0]["action_label"] == "Successful authentication"

        sync_qa_clarifications(db, pid)
        db.refresh(q_stale)
        db.refresh(q_approved)
        assert q_stale.status == "dismissed"
        assert q_approved.status == "approved"

        q_real = db.scalar(
            select(QAClarification).where(
                QAClarification.project_id == pid,
                QAClarification.question_key == "nav:unresolved:figma.nav.unresolved.visual_navigation_route.real999",
            )
        )
        assert q_real is not None
        assert "Unknown screen" not in q_real.question
        assert "figma.nav.unresolved." not in q_real.question
        assert "ON_03C · Log In with Email" in q_real.question
        assert "Successful authentication" in q_real.question
