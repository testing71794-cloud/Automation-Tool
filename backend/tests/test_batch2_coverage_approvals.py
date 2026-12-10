"""Batch 2 tests: Element-level & nav-path coverage, pos/neg/boundary generation, and approvals."""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import Element, NavFlow, QAClarification, Screen, TestCase
from app.services.navigation_completeness import LAUNCH_SCREEN_QUESTION_KEY
from app.services.projects import create_project
from app.services.test_case_export import test_case_to_excel_row as case_to_excel_row
from app.services.test_coverage_inventory import build_coverage_inventory
from app.services.test_generator import generate_test_cases
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def test_element_level_coverage_and_approvals() -> None:
    client = TestClient(create_app())
    login_test_client(client)

    with SessionLocal() as db:
        project = create_project(db, name="Batch2 Coverage", activate=True)
        pid = project.id
        s1 = Screen(project_id=pid, screen_code="S_LOGIN", figma_node_id="1:1", name="Screen/Login")
        s2 = Screen(project_id=pid, screen_code="S_HOME", figma_node_id="1:2", name="Screen/Home")
        db.add_all([s1, s2])
        db.flush()
        db.add(
            NavFlow(
                project_id=pid,
                flow_key="figma.nav.edge.S_LOGIN->S_HOME.figma_reaction.abc",
                from_screen_id=s1.id,
                to_screen_id=s2.id,
                steps_json=json.dumps(
                    {
                        "kind": "resolved_edge",
                        "evidence": "figma_reaction",
                        "trigger": {"type": "ON_CLICK", "locatorId": "tid:login_btn"},
                    }
                ),
            )
        )
        db.add(
            QAClarification(
                project_id=pid,
                question_key=LAUNCH_SCREEN_QUESTION_KEY,
                category="navigation",
                question="Launch screen?",
                status="approved",
                answer="Screen/Login",
                answer_meta_json=json.dumps({"to_screen_id": s1.id}),
            )
        )
        e1 = Element(project_id=pid, screen_id=s1.id, element_key="tid:email_input", name="Email", type="input")
        e2 = Element(project_id=pid, screen_id=s1.id, element_key="tid:login_btn", name="Login", type="button")
        e3 = Element(project_id=pid, screen_id=s1.id, element_key="tid:login_error_txt", name="Error", type="text", expected_copy="Invalid email")
        db.add_all([e1, e2, e3])
        db.commit()
        s1_id, s2_id = s1.id, s2.id

    # Generate all categories including additional (positive/negative/boundary)
    r_gen = client.post(
        "/api/test-cases/generate",
        params={"project_id": pid},
        json={
            "dry_run": False,
            "screen_ids": [s1_id],
            "categories": ["navigation", "functional", "ui", "additional"],
        },
    )
    assert r_gen.status_code == 200, r_gen.text
    body = r_gen.json()
    assert body["inserted"] == 4
    cats = {c["category"] for c in body["candidates"]}
    assert cats == {"navigation", "functional", "ui", "additional"}
    add_case = next(c for c in body["candidates"] if c["category"] == "additional")
    assert "positive" in (add_case.get("title") or "").lower()
    assert "negative" in (add_case.get("title") or "").lower()
    assert "boundary" in (add_case.get("title") or "").lower()

    # Add a NEW element to S_LOGIN — strict element-level coverage must detect it as uncovered!
    with SessionLocal() as db:
        e_new = Element(project_id=pid, screen_id=s1_id, element_key="tid:remember_toggle", name="Remember Me", type="toggle")
        db.add(e_new)
        db.commit()
        inv = build_coverage_inventory(db, pid, screen_ids=[s1_id])
        func_items = [i for i in inv["items"] if i["category"] == "functional" and i["kind"] == "interactive_element"]
        assert any(i["element_key"] == "tid:remember_toggle" and i["status"] == "pending" for i in func_items)
        # Fail-closed generation_evidence: speculative grouped functional drafts stay pending until confirmed
        assert any(i["element_key"] == "tid:email_input" and i["status"] == "pending" for i in func_items)

    # TC-SEQ-001: the new element is not yet verified by the cases → approval is rejected until re-synced.
    r_app = client.post(
        "/api/test-cases/approve",
        params={"project_id": pid},
        json={"approve_all_drafts": True, "status": "approved"},
    )
    assert r_app.json()["updated"] == 0
    assert any("Remember Me" in " ".join(r["reasons"]) for r in r_app.json()["nav_path_rejected"])
    r_seq = client.post("/api/test-cases/sequence/apply", params={"project_id": pid}, json={})
    assert r_seq.status_code == 200 and r_seq.json()["after"]["incomplete"] == 0, r_seq.text

    # Approve eligible evidence-backed drafts (ui, navigation, Figma-reaction functional);
    # speculative grouped additional drafts remain blocked by generation_evidence
    r_app = client.post(
        "/api/test-cases/approve",
        params={"project_id": pid},
        json={"approve_all_drafts": True, "status": "approved"},
    )
    assert r_app.status_code == 200, r_app.text
    assert r_app.json()["updated"] == 3, r_app.json().get("nav_path_rejected")

    with SessionLocal() as db:
        approved_cases = list(
            db.query(TestCase).filter(TestCase.project_id == pid, TestCase.approval_status == "approved").all()
        )
        assert len(approved_cases) == 3
        assert all(c.approved_by == "admin@test.local" for c in approved_cases)
        row = case_to_excel_row(approved_cases[0])
        assert row[17] == "Approved"  # TC Status column (index 17 in 19-col spec)

    # Re-running generate must preserve approved status and IDs
    r_again = client.post(
        "/api/test-cases/generate",
        params={"project_id": pid},
        json={"dry_run": False, "screen_ids": [s1_id], "fix_gaps_only": True},
    )
    assert r_again.status_code == 200
    with SessionLocal() as db:
        approved_count = db.query(TestCase).filter(TestCase.project_id == pid, TestCase.approval_status == "approved").count()
        assert approved_count == 3
