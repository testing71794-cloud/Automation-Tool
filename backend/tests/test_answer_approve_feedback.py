"""Regression: QA Answer must really resolve navigation (or say why), and Approve must give an actionable reason."""
from __future__ import annotations

import json

from sqlalchemy import select

from app.database import SessionLocal
from app.models import NavFlow, QAClarification
from app.services.navigation_completeness import LAUNCH_SCREEN_QUESTION_KEY
from app.services.qa_clarifications import answer_clarification, sync_qa_clarifications
from app.services.test_generator import approve_test_cases
from tests.test_nav_path_001 import GOOD_HOME_STEPS, _case, _seed


def _unresolved_flow(db, pid: int, key: str, src: int | None) -> NavFlow:
    row = NavFlow(project_id=pid, flow_key=key, from_screen_id=src, to_screen_id=None, steps_json=json.dumps({"kind": "unresolved"}))
    db.add(row)
    db.flush()
    return row


def _question(db, pid: int, flow: NavFlow, src: int | None) -> QAClarification:
    q = QAClarification(
        project_id=pid,
        question_key=f"nav:unresolved:{flow.flow_key}",
        screen_id=src,
        category="navigation",
        question="Destination?",
        status="open",
        evidence_json=json.dumps({"flow_id": flow.id, "flow_key": flow.flow_key}),
    )
    db.add(q)
    db.flush()
    return q


def test_answer_approve_applies_nav_flow_and_reports_it() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "Answer Applies Flow")
        pid, ids = seed["pid"], seed["ids"]
        flow = _unresolved_flow(db, pid, f"u1.{pid}", ids["login"])
        q = _question(db, pid, flow, ids["login"])
        db.commit()
        out = answer_clarification(db, pid, q.id, answer="Screen/Home", answer_meta={"to_screen_id": ids["home"]}, approve=True)
        assert out["status"] == "approved"
        assert out["propagation"]["status"] == "applied"
        db.refresh(flow)
        assert json.loads(flow.steps_json)["resolution"] == "clarified"


def test_answer_without_source_screen_is_not_silently_approved() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "Answer Missing Source")
        pid, ids = seed["pid"], seed["ids"]
        flow = _unresolved_flow(db, pid, f"u2.{pid}", None)
        q = _question(db, pid, flow, None)
        db.commit()
        out = answer_clarification(db, pid, q.id, answer="Screen/Home", answer_meta={"to_screen_id": ids["home"]}, approve=True)
        assert out["status"] == "answered"
        assert out["propagation"]["status"] == "failed"
        assert "source screen" in out["propagation"]["message"]
        out = answer_clarification(
            db, pid, q.id, answer="Screen/Home", answer_meta={"to_screen_id": ids["home"], "from_screen_id": ids["login"]}, approve=True
        )
        assert out["status"] == "approved" and out["propagation"]["status"] == "applied"


def test_free_text_answer_matches_screen_name() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "Answer Free Text")
        pid, ids = seed["pid"], seed["ids"]
        flow = _unresolved_flow(db, pid, f"u3.{pid}", ids["login"])
        q = _question(db, pid, flow, ids["login"])
        db.commit()
        out = answer_clarification(db, pid, q.id, answer="screen/home", answer_meta={}, approve=True)
        assert out["status"] == "approved"
        assert out["answer_meta"]["to_screen_id"] == ids["home"]


def test_approve_without_launch_screen_creates_question_and_cites_it() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "Approve Launch Reason", confirm_launch=False)
        pid, ids = seed["pid"], seed["ids"]
        db.add(_case(pid, "AL-HOME", ids["home"], GOOD_HOME_STEPS))
        db.commit()
        res = approve_test_cases(db, pid, case_ids=["AL-HOME"], status="approved")
        assert res["updated"] == 0
        launch_q = db.scalar(
            select(QAClarification).where(QAClarification.project_id == pid, QAClarification.question_key == LAUNCH_SCREEN_QUESTION_KEY)
        )
        assert launch_q is not None and launch_q.status == "open"
        reason = res["nav_path_rejected"][0]["reasons"][0]
        assert f"QA-{launch_q.id:04d}" in reason and "QA Clarifications" in reason

        out = answer_clarification(db, pid, launch_q.id, answer="Screen/Onboarding", answer_meta={"to_screen_id": ids["onb"]}, approve=True)
        assert out["status"] == "approved" and out["propagation"]["status"] == "applied"
        res = approve_test_cases(db, pid, case_ids=["AL-HOME"], status="approved")
        assert res["updated"] == 1, res


def _api_client():
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.conftest import login_test_client

    client = TestClient(app)
    login_test_client(client)
    return client


def test_reapprove_same_answer_is_idempotent_and_keeps_dfd_source() -> None:
    """Regression (Demo QA-0016): re-clicking Answer & Approve with empty answer_meta wiped the
    'Approved DFD' source/evidence and appended a duplicate history entry on every click."""
    with SessionLocal() as db:
        seed = _seed(db, "Reapprove Idempotent")
        pid, ids = seed["pid"], seed["ids"]
        q = QAClarification(
            project_id=pid, question_key=f"behavior:onboarding:{ids['onb']}", screen_id=ids["onb"],
            category="navigation", question="Swipe or tap?", status="approved", answer="both_swipe_left_and_tap",
            answer_meta_json=json.dumps({"resolution_source": "Approved DFD", "auto_resolved": True,
                                         "resolution_evidence": {"dfd_edge_ids": [2]}}),
            history_json=json.dumps([{"action": "auto_resolved", "actor": "system:dfd-approval"}]),
        )
        db.add(q)
        db.commit()
        qid = q.id
    client = _api_client()
    for _ in range(3):
        r = client.post(f"/api/clarifications/{qid}/answer?project_id={pid}",
                        json={"answer": "both_swipe_left_and_tap", "answer_meta": {}, "approve": True})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "approved"
        assert body["propagation"]["status"] == "unchanged"
        assert "Approved DFD" in body["propagation"]["message"]
    assert body["answer_meta"]["resolution_source"] == "Approved DFD"
    assert body["answer_meta"]["resolution_evidence"] == {"dfd_edge_ids": [2]}
    assert len(body["history"]) == 1


def test_answer_route_records_logged_in_user_and_merges_meta() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "Answer Actor")
        pid, ids = seed["pid"], seed["ids"]
        flow = _unresolved_flow(db, pid, f"ua.{pid}", ids["login"])
        q = _question(db, pid, flow, ids["login"])
        db.commit()
        qid = q.id
    client = _api_client()
    r = client.post(f"/api/clarifications/{qid}/answer?project_id={pid}",
                    json={"answer": "Screen/Home", "answer_meta": {"to_screen_id": ids["home"]}, "approve": False})
    assert r.status_code == 200 and r.json()["status"] == "answered"
    r = client.post(f"/api/clarifications/{qid}/answer?project_id={pid}",
                    json={"answer": "Screen/Home", "answer_meta": {}, "approve": True})
    body = r.json()
    assert body["status"] == "approved" and body["propagation"]["status"] == "applied", body
    assert body["answer_meta"]["to_screen_id"] == ids["home"]
    assert body["history"][-1]["actor"] == "admin@test.local"


def test_non_flow_approval_explains_what_happened() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "Approve Non Flow")
        pid = seed["pid"]
        q = QAClarification(project_id=pid, question_key="manual:business_logic:1", category="business_logic",
                            question="Max length?", status="open")
        db.add(q)
        db.commit()
        out = answer_clarification(db, pid, q.id, answer="32 characters", approve=True)
        assert out["status"] == "approved"
        assert out["propagation"]["status"] == "not_applicable"
        assert "approved QA knowledge" in out["propagation"]["message"]


def test_unreachable_case_cites_dedicated_question_and_answer_unblocks_it() -> None:
    """Regression (Demo AUTO-UI-0017): an unreachable target cited unrelated 'nearby' questions
    (home tip items) that could never unblock it; approval must cite a dedicated question whose
    approved answer (from screen + Figma locator) adds the edge and lets the case be approved."""
    from app.models import Screen

    with SessionLocal() as db:
        seed = _seed(db, "Unreachable Reason")
        pid, ids = seed["pid"], seed["ids"]
        lost = Screen(project_id=pid, screen_code=f"lost_{pid}", figma_node_id=f"{pid}:99", name="State/Lost")
        db.add(lost)
        db.flush()
        steps = (
            "1. Initialize clean app state (clean_run_start: terminate the app and clear app data)\n"
            "2. Launch the application\n3. Wait for and verify 'Screen/Onboarding' is displayed\n"
            "4. Tap 'tid:onboarding_skip_btn' on 'Screen/Onboarding'\n5. Wait for and verify 'Screen/Login' is displayed\n"
            "6. Tap 'tid:login_submit_btn' on 'Screen/Login'\n7. Wait for and verify 'State/Lost' is displayed"
        )
        db.add(_case(pid, "UR-LOST", lost.id, steps))
        db.commit()
        res = approve_test_cases(db, pid, case_ids=["UR-LOST"], status="approved")
        assert res["updated"] == 0
        rej = res["nav_path_rejected"][0]
        q = db.scalar(select(QAClarification).where(QAClarification.project_id == pid,
                                                    QAClarification.question_key == f"nav-path:unreachable:{lost.id}"))
        assert q is not None and q.status == "open"
        assert rej["blocking_clarification_ids"] == [q.id]
        assert f"QA-{q.id:04d}" in rej["reasons"][0] and "State/Lost" in rej["reasons"][0]
        opts = json.loads(q.options_json)
        pick = next(o for o in opts if o.get("trigger_locator") == "tid:login_submit_btn" and o["from_screen_id"] == ids["login"])

        bad = answer_clarification(db, pid, q.id, answer="somewhere", approve=True)
        assert bad["status"] == "answered" and bad["propagation"]["status"] == "failed"

        out = answer_clarification(db, pid, q.id, answer=pick["label"], answer_meta={}, approve=True)
        assert out["status"] == "approved" and out["propagation"]["status"] == "applied", out
        edge = db.scalar(select(NavFlow).where(NavFlow.project_id == pid, NavFlow.to_screen_id == lost.id))
        assert edge is not None and json.loads(edge.steps_json)["trigger"]["locatorId"] == "tid:login_submit_btn"
        # TC-SEQ-001: the new branch from Screen/Login makes the approved branch order incomplete → QA again.
        res = approve_test_cases(db, pid, case_ids=["UR-LOST"], status="approved")
        assert res["updated"] == 0, res
        rej = res["nav_path_rejected"][0]
        order_q = db.scalar(select(QAClarification).where(QAClarification.project_id == pid,
                                                          QAClarification.question_key == f"tc-seq:order:{ids['login']}"))
        assert order_q.status == "open"  # stale approved order reopened with fresh candidate orders
        assert rej["rule"] == "TC-SEQ-001" and rej["blocking_clarification_ids"] == [order_q.id], rej
        assert f"QA-{order_q.id:04d}" in rej["reasons"][0]
        opts = json.loads(order_q.options_json)
        assert all(sorted(o["order"]) == sorted([ids["signup"], ids["err"], lost.id]) for o in opts)
        out = answer_clarification(db, pid, order_q.id, answer=opts[0]["label"], approve=True)
        assert out["status"] == "approved" and out["propagation"]["status"] == "applied", out
        res = approve_test_cases(db, pid, case_ids=["UR-LOST"], status="approved")
        assert res["updated"] == 1, res


def test_error_stay_kb_rule_never_answers_how_a_screen_is_reached() -> None:
    """Regression (Demo QA-0018..0023): the same-screen error rule auto-approved 'how is State/Login Error
    reached from launch?' with 'stays on the same screen' — a non-answer that unblocks nothing."""
    from app.models import Screen
    from app.services.nav_error_kb_rule import apply_kb_error_navigation_rule

    with SessionLocal() as db:
        pid = _seed(db, "Unreachable Error Screen")["pid"]
        err = Screen(project_id=pid, screen_code=f"serr_{pid}", figma_node_id=f"{pid}:98", name="State/Signup Error")
        db.add(err)
        db.flush()
        steps = (
            "1. Initialize clean app state (clean_run_start: terminate the app and clear app data)\n"
            "2. Launch the application\n3. Wait for and verify 'Screen/Onboarding' is displayed\n"
            "4. Wait for and verify 'State/Signup Error' is displayed"
        )
        db.add(_case(pid, "UR-ERR", err.id, steps))
        db.commit()
        approve_test_cases(db, pid, case_ids=["UR-ERR"], status="approved")
        apply_kb_error_navigation_rule(db, pid, regenerate_impacted=False)
        q = db.scalar(select(QAClarification).where(QAClarification.project_id == pid,
                                                    QAClarification.question_key == f"nav-path:unreachable:{err.id}"))
        assert q is not None and q.status == "open" and not q.answer


def test_unreachable_answer_rejects_non_figma_locator() -> None:
    from app.models import Screen

    with SessionLocal() as db:
        seed = _seed(db, "Unreachable Non Figma")
        pid, ids = seed["pid"], seed["ids"]
        lost = Screen(project_id=pid, screen_code=f"lost2_{pid}", figma_node_id=f"{pid}:98", name="State/Lost2")
        db.add(lost)
        db.flush()
        q = QAClarification(project_id=pid, question_key=f"nav-path:unreachable:{lost.id}", screen_id=lost.id,
                            category="navigation", question="How?", status="open")
        db.add(q)
        db.commit()
        out = answer_clarification(db, pid, q.id, answer="tap invented",
                                   answer_meta={"from_screen_id": ids["login"], "trigger_locator": "tid:invented"}, approve=True)
        assert out["status"] == "answered"
        assert "not a Figma/developer locator" in out["propagation"]["message"] or "not a Figma locator" in out["propagation"]["message"]


def test_approve_with_no_cases_says_why() -> None:
    with SessionLocal() as db:
        pid = _seed(db, "Approve Empty")["pid"]
        db.commit()
        res = approve_test_cases(db, pid, approve_all_drafts=True, status="approved")
        assert res["updated"] == 0 and "generate or import" in res["message"]
        res = approve_test_cases(db, pid, case_ids=["NOPE-1"], status="approved")
        assert "NOPE-1" in res["message"]


def test_sync_creates_launch_screen_question_once() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "Sync Launch Question", confirm_launch=False)
        pid = seed["pid"]
        db.commit()
        sync_qa_clarifications(db, pid)
        sync_qa_clarifications(db, pid)
        rows = db.scalars(
            select(QAClarification).where(QAClarification.project_id == pid, QAClarification.question_key == LAUNCH_SCREEN_QUESTION_KEY)
        ).all()
        assert len(rows) == 1
