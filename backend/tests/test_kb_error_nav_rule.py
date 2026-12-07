"""Acceptance tests for the Permanent Approved Knowledge Base Error-Navigation Rule."""
from __future__ import annotations

import json

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import SessionLocal
from app.main import create_app
from app.models import Element, GeneratedScript, KnowledgeRecord, Locator, NavFlow, QAClarification, Screen, TestCase
from app.services.execution_plan_builder import build_execution_plan
from app.services.knowledge import (
    PERMANENT_NAV_ERROR_RULE_KEY,
    PERMANENT_NAV_ERROR_RULE_TITLE,
    RESOLUTION_SOURCE_KB_RULE,
)
from app.services.nav_error_kb_rule import apply_kb_error_navigation_rule
from app.services.nav_flows import build_nav_flow_graph, resolve_navigation
from app.services.navigation_completeness import LAUNCH_SCREEN_QUESTION_KEY
from app.services.projects import create_project
from app.services.qa_clarifications import sync_qa_clarifications
from app.services.script_generator import generate_script_for_case, read_script_content
from tests.conftest import login_test_client


def test_permanent_kb_error_navigation_rule_end_to_end() -> None:
    client = TestClient(create_app())
    login_test_client(client)

    with SessionLocal() as db:
        proj = create_project(db, name="KB Error Nav Rule Project", activate=True)
        pid = proj.id

        # Create screens: Login, Login Error, Home
        s_login = Screen(project_id=pid, screen_code="S_LOGIN", figma_node_id="1:1", name="Screen/Login")
        s_err = Screen(project_id=pid, screen_code="S_LOGIN_ERR", figma_node_id="1:2", name="State/Login Invalid Credentials")
        s_home = Screen(project_id=pid, screen_code="S_HOME", figma_node_id="1:3", name="Screen/Home")
        db.add_all([s_login, s_err, s_home])
        db.flush()
        s_err_id = s_err.id

        # Error screen elements & Figma-authoritative locators
        el_err = Element(
            project_id=pid,
            screen_id=s_err.id,
            element_key="tid:login_error_msg",
            name="tid:login_error_msg",
            type="text",
            expected_copy="Invalid email or password",
        )
        el_btn = Element(
            project_id=pid,
            screen_id=s_err.id,
            element_key="tid:login_submit_btn",
            name="tid:login_submit_btn",
            type="button",
        )
        db.add_all([el_err, el_btn])
        db.flush()

        db.add_all(
            [
                Locator(
                    project_id=pid,
                    case_id=f"FIGMA-SCREEN-{s_err.id}",
                    screen_id=s_err.id,
                    element_key="tid:login_error_msg",
                    platform="android",
                    strategy="ACCESSIBILITY_ID",
                    value="tid:login_error_msg",
                    observed_content="Invalid email or password",
                    verification_status="figma_extracted",
                    source="figma_extract",
                    figma_screen_node_id="1:2",
                    figma_element_node_id="1:20",
                    provenance_status="figma_authoritative",
                ),
                Locator(
                    project_id=pid,
                    case_id=f"FIGMA-SCREEN-{s_err.id}",
                    screen_id=s_err.id,
                    element_key="tid:login_submit_btn",
                    platform="android",
                    strategy="ACCESSIBILITY_ID",
                    value="tid:login_submit_btn",
                    verification_status="figma_extracted",
                    source="figma_extract",
                    figma_screen_node_id="1:2",
                    figma_element_node_id="1:21",
                    provenance_status="figma_authoritative",
                ),
            ]
        )

        # Unresolved flows:
        # (A) Error state submit with known source -> MUST auto-resolve (dest = source)
        nf_err = NavFlow(
            project_id=pid,
            flow_key="figma.nav.unresolved.tid_trigger.err_submit",
            from_screen_id=s_err.id,
            to_screen_id=None,
            steps_json=json.dumps(
                {
                    "kind": "unresolved",
                    "evidence": "tid_trigger",
                    "from_screen_id": s_err.id,
                    "trigger": {"type": "ON_CLICK", "locatorId": "tid:login_submit_btn"},
                    "reason": "Trigger has no Figma prototype destination; target screen must be clarified",
                }
            ),
        )
        # (B) Positive login submit -> MUST stay pending for QA
        nf_pos = NavFlow(
            project_id=pid,
            flow_key="figma.nav.unresolved.tid_trigger.login_submit",
            from_screen_id=s_login.id,
            to_screen_id=None,
            steps_json=json.dumps(
                {
                    "kind": "unresolved",
                    "evidence": "tid_trigger",
                    "from_screen_id": s_login.id,
                    "trigger": {"type": "ON_CLICK", "locatorId": "tid:login_submit_btn"},
                    "reason": "Trigger has no Figma prototype destination; target screen must be clarified",
                }
            ),
        )
        # (C) Ambiguous unknown source error row -> MUST stay pending for QA
        nf_ambig = NavFlow(
            project_id=pid,
            flow_key="figma.nav.unresolved.documentation_map_row.unknown_src",
            from_screen_id=None,
            to_screen_id=None,
            steps_json=json.dumps(
                {
                    "kind": "unresolved",
                    "evidence": "documentation_map_row",
                    "from_screen_id": None,
                    "path": {"name": "Login bad password"},
                    "map_nodes": ["Credentials error", "Retry password"],
                    "reason": "Documentation map step names do not uniquely match a screen: 'Credentials error'",
                }
            ),
        )
        db.add_all([nf_err, nf_pos, nf_ambig])
        db.flush()

        # Pre-existing approved case on error screen + unaffected approved case on home screen
        tc_err = TestCase(
            project_id=pid,
            case_id="KB-NEG-0001",
            module="Auth",
            screen_id=s_err.id,
            title="Additional coverage on State/Login Invalid Credentials",
            test_type="Additional",
            approval_status="approved",
            expected_result="Invalid credentials display error",
            test_data=json.dumps(
                {
                    "actions": [{"kind": "tap", "locator_key": "tid:login_submit_btn"}],
                    "assertions": [{"kind": "error_visible", "locator_key": "tid:login_error_msg"}],
                    "required_locator_keys": ["tid:login_submit_btn", "tid:login_error_msg"],
                }
            ),
        )
        tc_home = TestCase(
            project_id=pid,
            case_id="KB-HOME-0001",
            module="Home",
            screen_id=s_home.id,
            title="Verify Home",
            test_type="Screen Verification",
            approval_status="approved",
            expected_result="Home displays",
        )
        db.add_all([tc_err, tc_home])
        db.flush()
        generate_script_for_case(db, tc_err, platform="android")
        db.commit()

        # Open QA clarifications mirroring pending state
        q_err = QAClarification(
            project_id=pid,
            question_key="nav:unresolved:figma.nav.unresolved.tid_trigger.err_submit",
            screen_id=s_err.id,
            category="navigation",
            question="On 'State/Login Invalid Credentials', what is the confirmed destination screen after activating 'tid:login_submit_btn'?",
            reason="Trigger has no Figma prototype destination",
            evidence_json=json.dumps({"flow_id": nf_err.id, "locator_id": "tid:login_submit_btn"}),
            status="open",
        )
        q_pos = QAClarification(
            project_id=pid,
            question_key="nav:unresolved:figma.nav.unresolved.tid_trigger.login_submit",
            screen_id=s_login.id,
            category="navigation",
            question="On 'Screen/Login', what is the confirmed destination screen after activating 'tid:login_submit_btn'?",
            reason="Trigger has no Figma prototype destination",
            evidence_json=json.dumps({"flow_id": nf_pos.id, "locator_id": "tid:login_submit_btn"}),
            status="open",
        )
        q_ambig = QAClarification(
            project_id=pid,
            question_key="nav:unresolved:figma.nav.unresolved.documentation_map_row.unknown_src",
            screen_id=None,
            category="navigation",
            question="On 'Unknown screen', what is the confirmed destination screen?",
            reason="Documentation map step names do not uniquely match a screen: 'Credentials error'",
            evidence_json=json.dumps({"flow_id": nf_ambig.id}),
            status="open",
        )
        db.add_all([q_err, q_pos, q_ambig])
        db.commit()

    # 1. Invoke API endpoint POST /api/clarifications/apply-kb-rules
    r = client.post("/api/clarifications/apply-kb-rules", params={"project_id": pid}, json={"regenerate_impacted": True})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["resolution_source"] == RESOLUTION_SOURCE_KB_RULE
    assert res["resolved_clarification_count"] == 1
    assert res["kept_pending_count"] == 2
    assert res["updated_case_ids"] == ["KB-NEG-0001"]
    assert res["regenerated_script_count"] == 1

    # 2. Verify permanent KB record exists globally via API
    rk = client.get("/api/knowledge", params={"project_id": pid, "q": "unintended navigation"})
    assert rk.status_code == 200
    assert any(item["title"] == PERMANENT_NAV_ERROR_RULE_TITLE for item in rk.json()["items"])

    with SessionLocal() as db:
        # Verify KB record persisted
        kb_row = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == PERMANENT_NAV_ERROR_RULE_KEY))
        assert kb_row is not None and kb_row.scope == "global" and kb_row.approval_status == "verified"

        # Verify clarifications state
        c_err = db.scalar(select(QAClarification).where(QAClarification.question_key == "nav:unresolved:figma.nav.unresolved.tid_trigger.err_submit"))
        c_pos = db.scalar(select(QAClarification).where(QAClarification.question_key == "nav:unresolved:figma.nav.unresolved.tid_trigger.login_submit"))
        c_amb = db.scalar(select(QAClarification).where(QAClarification.question_key == "nav:unresolved:figma.nav.unresolved.documentation_map_row.unknown_src"))
        assert c_err.status == "approved"
        assert c_err.approved_by == RESOLUTION_SOURCE_KB_RULE
        meta = json.loads(c_err.answer_meta_json)
        assert meta["to_screen_id"] == c_err.screen_id
        assert meta["resolution_source"] == RESOLUTION_SOURCE_KB_RULE
        assert c_pos.status == "open"
        assert c_amb.status == "open"

        # Verify resolved same-screen edge in nav graph
        graph = build_nav_flow_graph(db, pid)
        kb_edges = [e for e in graph["edges"] if e["evidence"] == "approved_kb_rule"]
        assert len(kb_edges) == 1
        assert kb_edges[0]["from_screen_id"] == kb_edges[0]["to_screen_id"] == s_err_id

        # Verify existing approval preserved & regenerated script contains assert_no_unintended_navigation
        tc_err_after = db.scalar(select(TestCase).where(TestCase.project_id == pid, TestCase.case_id == "KB-NEG-0001"))
        assert tc_err_after.approval_status == "approved"
        assert RESOLUTION_SOURCE_KB_RULE in (tc_err_after.expected_result or "")

        sc = db.scalar(select(GeneratedScript).where(GeneratedScript.project_id == pid, GeneratedScript.case_id == "KB-NEG-0001"))
        code = read_script_content(sc)
        assert sc.syntax_valid is True
        assert "assert_no_unintended_navigation" in code
        assert "tid:login_error_msg" in code

        # Verify sync_qa_clarifications does NOT re-open or re-ask QA for the resolved rule
        sync_qa_clarifications(db, pid)
        open_keys = set(
            db.scalars(
                select(QAClarification.question_key).where(
                    QAClarification.project_id == pid, QAClarification.status == "open"
                )
            ).all()
        )
        # only q_pos and q_ambig remain open, plus the NAV-PATH-001 launch-screen question (no flow start in Figma)
        assert open_keys - {LAUNCH_SCREEN_QUESTION_KEY} == {c_pos.question_key, c_amb.question_key}

        # Verify execution plan stays loop-safe with same-screen error edges
        plan = build_execution_plan(db, pid, persist=False)
        assert len(plan["journeys"]) >= 1
        err_units = [
            u
            for j in plan["journeys"]
            for u in j.get("steps", [])
            if u.get("screen_id") == s_err_id
        ]
        assert err_units and len(err_units[0]["same_screen_error_validations"]) == 1

        # Verify future resolve_navigation automatically applies the KB rule on new projects
        screens = list(db.scalars(select(Screen).where(Screen.project_id == pid)).all())
        resolved = resolve_navigation(
            screens,
            [
                {
                    "id": "trig-err-1",
                    "kind": "interactive_trigger",
                    "role": "button",
                    "sourceScreenId": "1:2",
                    "locatorId": "tid:login_submit_btn",
                    "sourceNodeId": "1:21",
                    "sourceName": "tid:login_submit_btn",
                    "trigger": {"type": "ON_CLICK"},
                }
            ],
        )
        assert len(resolved["edges"]) == 1
        assert resolved["edges"][0]["from_screen_id"] == resolved["edges"][0]["to_screen_id"] == s_err_id
        assert resolved["edges"][0]["evidence"] == "approved_kb_rule"
        assert resolved["edges"][0]["resolution_source"] == RESOLUTION_SOURCE_KB_RULE
        assert len(resolved["unresolved"]) == 0


def _seed_error_project(db, name: str, *, candidates: list[int] | None = None):
    proj = create_project(db, name=name, activate=False)
    pid = proj.id
    s_err = Screen(project_id=pid, screen_code=f"S_ERR_{pid}", figma_node_id=f"{pid}:2", name="State/Signup Error")
    s_ok = Screen(project_id=pid, screen_code=f"S_OK_{pid}", figma_node_id=f"{pid}:3", name="Screen/Signup")
    db.add_all([s_err, s_ok])
    db.flush()
    payload = {
        "kind": "unresolved",
        "evidence": "documentation_map_row",
        "from_screen_id": s_err.id,
        "path": {"name": "Signup fail"},
        "map_nodes": ["Signup error", "Signup retry"],
        "reason": "Documentation map step names do not uniquely match a screen: 'Signup retry'",
        "candidates": candidates if candidates is not None else [s_err.id],
    }
    nf = NavFlow(project_id=pid, flow_key=f"figma.nav.unresolved.doc.{pid}", from_screen_id=s_err.id, to_screen_id=None, steps_json=json.dumps(payload))
    db.add(nf)
    db.flush()
    tc = TestCase(
        project_id=pid,
        case_id=f"KB-ISO-{pid}",
        module="Auth",
        screen_id=s_err.id,
        title="Negative signup",
        test_type="Additional",
        approval_status="approved",
        expected_result="Signup error shown",
    )
    q = QAClarification(
        project_id=pid,
        question_key=f"nav:unresolved:doc.{pid}",
        screen_id=s_err.id,
        category="navigation",
        question="On 'State/Signup Error', what is the confirmed destination screen?",
        reason=payload["reason"],
        evidence_json=json.dumps({"flow_id": nf.id}),
        status="open",
    )
    db.add_all([tc, q])
    db.commit()
    return pid, s_err.id, s_ok.id


def test_kb_rule_idempotent_isolated_and_logs_approved_changes() -> None:
    with SessionLocal() as db:
        pid_a, err_a, _ = _seed_error_project(db, "KB Iso A")
        pid_b, _, _ = _seed_error_project(db, "KB Iso B")

        first = apply_kb_error_navigation_rule(db, pid_a, regenerate_impacted=True)
        assert first["resolved_clarification_count"] == 1
        assert first["updated_case_ids"] == [f"KB-ISO-{pid_a}"]

        # Project isolation: project B untouched
        q_b = db.scalar(select(QAClarification).where(QAClarification.project_id == pid_b))
        assert q_b.status == "open"
        tc_b = db.scalar(select(TestCase).where(TestCase.project_id == pid_b))
        assert RESOLUTION_SOURCE_KB_RULE not in (tc_b.expected_result or "")

        # Approved case keeps approval and logs the expected_result change
        tc_a = db.scalar(select(TestCase).where(TestCase.project_id == pid_a))
        assert tc_a.approval_status == "approved"
        log = json.loads(tc_a.test_data)["metadata"]["approval_change_log"]
        assert len(log) == 1 and log[0]["previous"] == "Signup error shown"
        q_a = db.scalar(select(QAClarification).where(QAClarification.project_id == pid_a))
        assert json.loads(q_a.answer_meta_json)["resolved_at"]

        # Idempotency: second run changes nothing
        second = apply_kb_error_navigation_rule(db, pid_a, regenerate_impacted=True)
        assert second["resolved_clarification_count"] == 0
        assert second["resolved_nav_flow_count"] == 0
        assert second["updated_case_count"] == 0
        db.refresh(tc_a)
        assert len(json.loads(tc_a.test_data)["metadata"]["approval_change_log"]) == 1
        kb_rows = db.scalars(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == PERMANENT_NAV_ERROR_RULE_KEY)).all()
        assert len(kb_rows) == 1


def test_kb_rule_respects_documented_exception_candidates() -> None:
    with SessionLocal() as db:
        pid, _err_id, ok_id = _seed_error_project(db, "KB Exception", candidates=[])
        flow = db.scalar(select(NavFlow).where(NavFlow.project_id == pid))
        payload = json.loads(flow.steps_json)
        payload["candidates"] = [ok_id]
        flow.steps_json = json.dumps(payload)
        db.commit()

        res = apply_kb_error_navigation_rule(db, pid, regenerate_impacted=False)
        assert res["resolved_clarification_count"] == 0
        q = db.scalar(select(QAClarification).where(QAClarification.project_id == pid))
        assert q.status == "open"
