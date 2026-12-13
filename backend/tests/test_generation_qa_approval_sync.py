"""Generation UI-LOC gate, review eligibility, QA locator dismiss."""
from __future__ import annotations

from app.database import Base, SessionLocal, engine, init_db
from app.models import Element, QAClarification, Screen
from app.services.projects import create_project
from app.services.qa_clarification_eligibility import (
    clarification_eligible_for_gap,
    reconcile_ordinary_locator_clarifications,
)
from app.services.test_generator import build_ui_candidate


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url)
    Base.metadata.drop_all(bind=engine)
    init_db()


def test_build_ui_candidate_returns_none_without_verification_locators() -> None:
    with SessionLocal() as db:
        proj = create_project(db, name="UiLocProj")
        sc = Screen(project_id=proj.id, screen_code="ON_01A", figma_node_id="1:1", name="Splash")
        db.add(sc)
        db.flush()
        el = Element(
            project_id=proj.id,
            screen_id=sc.id,
            element_key="logo",
            name="Logo",
            type="image",
        )
        db.add(el)
        db.commit()
        out = build_ui_candidate(
            screen=sc,
            elements=[el],
            case_id="AUTO-UI-0090",
            flow=None,
            flow_sequence=None,
            verified_keys=set(),
            flows=[],
            screen_by_id={sc.id: sc},
        )
        assert out is None


def test_qa_ineligible_for_ordinary_missing_locator_gap() -> None:
    with SessionLocal() as db:
        proj = create_project(db, name="QALocProj")
        ok, reason = clarification_eligible_for_gap(
            db,
            {"project_id": proj.id, "platform": "android", "screens": {}},
            {"gap": "locator", "key": "locator:missing_screen:1"},
            None,
            platform="android",
        )
        assert ok is False
        assert reason == "ordinary_missing_locator"


def test_reconcile_dismisses_open_locator_missing_questions() -> None:
    with SessionLocal() as db:
        proj = create_project(db, name="DismissLoc")
        db.add(
            QAClarification(
                project_id=proj.id,
                question_key="locator:missing_screen:99",
                status="open",
                category="locator",
                question="Provide locator for widget?",
            )
        )
        db.commit()
        n = reconcile_ordinary_locator_clarifications(db, proj.id)
        assert n == 1
        db.commit()
        row = db.query(QAClarification).filter(QAClarification.project_id == proj.id).one()
        assert row.status == "dismissed"