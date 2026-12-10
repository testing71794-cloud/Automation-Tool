"""Comprehensive regression tests for natural-language QA clarification approval, multi-transition parsing & Resolve Selected."""
from __future__ import annotations

import json
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import Base, SessionLocal, engine, init_db
from app.main import app
from app.models import Element, KnowledgeRecord, NavFlow, Project, QAClarification, Screen, TestCase
from app.services.figma_readiness import build_figma_readiness_report
from app.services.navigation_completeness import (
    LAUNCH_SCREEN_QUESTION_KEY,
    STATUS_BLOCKED,
    STATUS_COMPLETE,
    UNREACHABLE_QUESTION_PREFIX,
    apply_nav_path_rule,
)
from app.services.qa_answer_parser import parse_written_navigation_answer
from app.services.qa_clarifications import (
    answer_clarification,
    preview_clarification_answer,
    resolve_selected_clarifications,
)
from app.services.test_generator import approve_test_cases
from tests.test_helpers import ensure_test_admin


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()
    ensure_test_admin()


def _seed_poc_project(db, prefix: str) -> tuple[Project, dict[str, Screen]]:
    slug = f"{prefix}-{uuid.uuid4().hex[:8]}"
    project = Project(name=f"{prefix} {slug}", slug=slug, figma_file_key="3OnNqC3qvlFjC5EsxB1rC6")
    db.add(project)
    db.flush()

    specs = [
        ("ON_06A", "400:1", "ON_06A · Splash screen", {"x": 0, "y": 0, "width": 255, "height": 552}),
        ("ON_06B", "400:2", "ON_06B · Welcome to Sprocket Sense", {"x": 400, "y": 0, "width": 255, "height": 552}),
        ("ON_06C", "400:3", "ON_06C · AI Editing & Generation", {"x": 800, "y": 0, "width": 255, "height": 552}),
        ("ON_06D", "400:4", "ON_06D · Inkless & Seamless", {"x": 1200, "y": 0, "width": 255, "height": 552}),
        ("ON_06E", "400:5", "ON_06E · Unleash Your Creativity", {"x": 1600, "y": 0, "width": 255, "height": 552}),
        ("ON_02B", "400:6", "ON_02B · Sign Up Options · Android", {"x": 0, "y": 700, "width": 255, "height": 552}),
        ("ON_03C", "400:7", "ON_03C · Log In with Email", {"x": 400, "y": 700, "width": 255, "height": 552}),
        ("ON_05F", "400:8", "ON_05F · Log In · Invalid credentials", {"x": 800, "y": 700, "width": 255, "height": 552}),
        ("CR_01A", "400:9", "CR_01A · Home · Logged in", {"x": 1200, "y": 700, "width": 255, "height": 646}),
    ]
    screens: dict[str, Screen] = {}
    for code, nid, name, bounds in specs:
        s = Screen(
            project_id=project.id,
            screen_code=code,
            figma_node_id=nid,
            name=name,
            fingerprint=json.dumps({"bounds": bounds, "display_name": name}),
        )
        db.add(s)
        db.flush()
        screens[code] = s

    # Add Figma elements without Automation IDs (0 locators!)
    db.add_all(
        [
            Element(project_id=project.id, screen_id=screens["ON_06E"].id, element_key="400:50", figma_component_node="400:50", name="Get Started", type="button"),
            Element(project_id=project.id, screen_id=screens["ON_03C"].id, element_key="400:70", figma_component_node="400:70", name="Log In", type="button"),
            Element(project_id=project.id, screen_id=screens["CR_01A"].id, element_key="400:90", figma_component_node="400:90", name="Home Header", type="text", expected_copy="Home"),
        ]
    )
    # Seed Splash -> ON_06B -> ON_06E -> ON_02B -> ON_03C so ON_03C is reachable, CR_01A is unreachable
    db.add(
        QAClarification(
            project_id=project.id,
            question_key=LAUNCH_SCREEN_QUESTION_KEY,
            screen_id=screens["ON_06A"].id,
            category="navigation",
            question="Launch screen?",
            status="approved",
            answer="ON_06A · Splash screen",
            answer_meta_json=json.dumps({"to_screen_id": screens["ON_06A"].id}),
        )
    )
    db.add_all(
        [
            NavFlow(
                project_id=project.id,
                flow_key="figma.nav.edge.ON_06A->ON_06B.auto",
                from_screen_id=screens["ON_06A"].id,
                to_screen_id=screens["ON_06B"].id,
                steps_json=json.dumps({"kind": "resolved_edge", "evidence": "figma_reaction", "trigger": {"type": "AFTER_TIMEOUT", "timeout": 0.9}}),
            ),
            NavFlow(
                project_id=project.id,
                flow_key="figma.nav.edge.ON_06B->ON_03C.tap",
                from_screen_id=screens["ON_06B"].id,
                to_screen_id=screens["ON_03C"].id,
                steps_json=json.dumps({"kind": "resolved_edge", "evidence": "figma_reaction", "trigger": {"type": "ON_CLICK", "name": "Log In"}}),
            ),
        ]
    )
    db.commit()
    return project, screens


def test_multiple_transitions_in_one_written_answer() -> None:
    """Requirement 5: 4 transitions parsed independently from one chained natural-language answer."""
    with SessionLocal() as db:
        project, screens = _seed_poc_project(db, "multi-tr")
        answer = (
            "Swipe left from Onboarding 1 to Onboarding 2, then swipe left to Onboarding 3 and Onboarding 4. "
            "Tap Get Started to open Sign Up Options."
        )
        parsed = parse_written_navigation_answer(db, project.id, answer)
        assert parsed["ok"] is True, parsed
        assert len(parsed["transitions"]) == 4

        t1, t2, t3, t4 = parsed["transitions"]
        assert (t1["source_screen_code"], t1["destination_screen_code"], t1["action_kind"], t1["gesture_direction"]) == ("ON_06B", "ON_06C", "swipe", "left")
        assert (t2["source_screen_code"], t2["destination_screen_code"], t2["action_kind"], t2["gesture_direction"]) == ("ON_06C", "ON_06D", "swipe", "left")
        assert (t3["source_screen_code"], t3["destination_screen_code"], t3["action_kind"], t3["gesture_direction"]) == ("ON_06D", "ON_06E", "swipe", "left")
        assert (t4["source_screen_code"], t4["destination_screen_code"], t4["action_kind"]) == ("ON_06E", "ON_02B", "tap")
        assert t4["target_element"] == "Get Started"
        assert t4["figma_element_node_id"] == "400:50"
        assert t4["manual_only"] is True


def test_qa1328_written_answer_approval_propagation_revalidation_and_manual_approval() -> None:
    """Natural-language answer on unreachable CR_01A approves without Automation IDs, propagates, and unblocks manual case."""
    with SessionLocal() as db:
        project, screens = _seed_poc_project(db, "qa1328-nl")
        cr01a = screens["CR_01A"]
        tc = TestCase(
            project_id=project.id,
            screen_id=cr01a.id,
            case_id="AUTO-UI-0100",
            title="Verify UI on CR_01A · Home · Logged in",
            test_type="UI Verification",
            approval_status="draft",
            steps="1. Placeholder",
            expected_result="Home displayed",
            test_data=json.dumps({"metadata": {"category": "ui"}}),
        )
        q = QAClarification(
            project_id=project.id,
            question_key=f"{UNREACHABLE_QUESTION_PREFIX}{cr01a.id}",
            screen_id=cr01a.id,
            category="navigation",
            question="How is 'CR_01A · Home · Logged in' reached from app launch?",
            status="open",
        )
        db.add_all([tc, q])
        db.commit()

        # Preview parse before approval (exact 3-sentence QA-1328 natural-language answer)
        written = (
            "From ON_03C · Log In with Email, enter a valid registered email address and password. "
            "Tap the Login button. After successful authentication, navigate to CR_01A · Home · Logged in."
        )
        prev = preview_clarification_answer(db, project.id, q.id, answer=written)
        assert prev["ok"] is True
        assert len(prev["transitions"]) == 1
        assert prev["transitions"][0]["source_screen_code"] == "ON_03C"
        assert prev["transitions"][0]["destination_screen_code"] == "CR_01A"
        assert prev["transitions"][0]["manual_only"] is True
        assert prev["transitions"][0]["test_data"]["credentials_state"] == "valid"

        # Answer & Approve (idempotent + auto-revalidates impacted test case!)
        out = answer_clarification(db, project.id, q.id, answer=written, approve=True, actor="qa@test.local")
        assert out["status"] == "approved", out
        assert out["propagation"]["status"] == "applied"
        assert out["propagation"]["transitions_applied"] == 1
        assert out.get("revalidation") is not None
        assert out["revalidation"]["nav_path_after"][STATUS_COMPLETE] == 1
        assert out["revalidation"]["nav_path_after"][STATUS_BLOCKED] == 0

        # Knowledge record persisted
        kb_rows = db.scalars(select(KnowledgeRecord).where(KnowledgeRecord.project_id == project.id)).all()
        assert len(kb_rows) >= 1

        # Re-approving same answer is idempotent (no duplicate NavFlow edges)
        flows_before = len(db.scalars(select(NavFlow).where(NavFlow.project_id == project.id)).all())
        answer_clarification(db, project.id, q.id, answer=written, approve=True, actor="qa@test.local")
        flows_after = len(db.scalars(select(NavFlow).where(NavFlow.project_id == project.id)).all())
        assert flows_after == flows_before

        # Manual test case now approves with 0 Automation IDs while automation_ready stays False
        app_res = approve_test_cases(db, project.id, approve_all_drafts=True, status="approved", user_email="qa@test.local")
        assert app_res["updated"] == 1, app_res["nav_path_rejected"]
        ready = build_figma_readiness_report(db, project.id)
        assert ready["manual_generation_ready"] is True
        assert ready["automation_ready"] is False


def test_multiline_conditional_login_and_invalid_or_incomplete_answers() -> None:
    """Multiline conditional success/failure parses cleanly; invalid screen & incomplete action fail closed."""
    with SessionLocal() as db:
        project, screens = _seed_poc_project(db, "cond-neg")

        # Multiline numbered conditional login success + failure
        multiline = (
            "1. From ON_03C tap Log In with valid credentials to reach CR_01A\n"
            "2. From ON_03C tap Log In with invalid credentials to reach ON_05F"
        )
        p_ok = parse_written_navigation_answer(db, project.id, multiline)
        assert p_ok["ok"] is True and len(p_ok["transitions"]) == 2
        assert p_ok["transitions"][0]["destination_screen_code"] == "CR_01A"
        assert p_ok["transitions"][0]["test_data"]["credentials_state"] == "valid"
        assert p_ok["transitions"][1]["destination_screen_code"] == "ON_05F"
        assert p_ok["transitions"][1]["test_data"]["credentials_state"] == "invalid"

        # Invalid screen reference rejected with targeted follow-up (never fabricated)
        p_bad_screen = parse_written_navigation_answer(db, project.id, "From Phantom Checkout Screen to CR_01A")
        assert p_bad_screen["ok"] is False
        assert len(p_bad_screen["errors"]) >= 1
        assert len(p_bad_screen["follow_up_questions"]) >= 1

        # Incomplete answer (missing action) rejected with targeted follow-up
        p_no_act = parse_written_navigation_answer(db, project.id, "From ON_03C to CR_01A")
        assert p_no_act["ok"] is False
        assert any("missing user action" in e.lower() for e in p_no_act["errors"])


def test_resolve_selected_and_preview_parse_api_endpoint() -> None:
    """Resolve Selected processes valid & invalid written answers independently; preview-parse API works."""
    with SessionLocal() as db:
        project, screens = _seed_poc_project(db, "res-sel")
        q_good = QAClarification(
            project_id=project.id,
            question_key=f"{UNREACHABLE_QUESTION_PREFIX}{screens['CR_01A'].id}",
            screen_id=screens["CR_01A"].id,
            category="navigation",
            question="How to reach CR_01A?",
            status="answered",
            answer="From ON_03C tap Log In with valid credentials to open CR_01A",
        )
        q_bad = QAClarification(
            project_id=project.id,
            question_key=f"{UNREACHABLE_QUESTION_PREFIX}{screens['ON_05F'].id}",
            screen_id=screens["ON_05F"].id,
            category="navigation",
            question="How to reach ON_05F?",
            status="answered",
            answer="From Nonexistent Screen X to ON_05F",
        )
        db.add_all([q_good, q_bad])
        db.commit()
        pid, good_id, bad_id = project.id, q_good.id, q_bad.id

        # Resolve Selected approves q_good and independently reports q_bad failure
        res = resolve_selected_clarifications(db, pid, ids=[good_id, bad_id], actor="qa@test.local")
        assert res["approved"] == 1
        assert len(res["not_approved"]) == 1
        assert res["not_approved"][0]["id"] == bad_id

    # Verify HTTP preview-parse endpoint
    client = TestClient(app)
    login = client.post("/api/auth/login", json={"email": "admin@test.local", "password": "test-admin-pass"})
    assert login.status_code == 200
    r = client.post(
        f"/api/clarifications/{good_id}/preview-parse?project_id={pid}",
        json={"answer": "From ON_03C tap Log In to reach CR_01A"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert len(body["transitions"]) == 1
