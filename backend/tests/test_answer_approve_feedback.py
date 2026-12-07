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
