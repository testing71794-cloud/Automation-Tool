from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import Element, FigmaVersion, GeneratedScript, Project, Screen, TestCase
from app.services.projects import create_project
from app.services.readiness import build_readiness_gates
from app.services.reports import execution_report_title
from app.services.traceability import build_traceability_matrix
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _seed_design(db: Session, project: Project) -> None:
    fv = FigmaVersion(
        project_id=project.id,
        file_key="fig-test-key",
        source_hash="abc123",
        version_id="v1",
    )
    db.add(fv)
    db.flush()
    screen = Screen(
        project_id=project.id,
        figma_version_id=fv.id,
        screen_code="SCR-01",
        figma_node_id="1:1",
        name="Home",
    )
    db.add(screen)
    db.flush()
    db.add(
        Element(
            project_id=project.id,
            screen_id=screen.id,
            element_key="btn_start",
            name="Start",
        )
    )
    db.commit()


def test_readiness_and_traceability_empty_project() -> None:
    client = TestClient(create_app())
    login_test_client(client)
    db = SessionLocal()
    try:
        project = create_project(db, name="Readiness Empty", activate=True)
        pid = project.id
        body = build_readiness_gates(db, project)
        assert set(body["gates"]) == {
            "figma_snapshot",
            "nav_graph",
            "test_cases",
            "locators_verified",
            "scripts_ready",
            "execution_allowed",
        }
        assert body["gates"]["figma_snapshot"]["status"] in {"blocked", "pending"}
        assert body["overall_status"] == "blocked"
        rtm = build_traceability_matrix(db, pid, project.name)
        assert rtm["row_count"] == 0
    finally:
        db.close()

    r = client.get("/api/readiness", params={"project_id": pid})
    assert r.status_code == 200, r.text

    rtm = client.get("/api/traceability/matrix", params={"project_id": pid})
    assert rtm.status_code == 200
    assert rtm.json()["row_count"] == 0

    gen = client.get("/api/reports/generation", params={"project_id": pid})
    assert gen.status_code == 200
    assert gen.json()["source"] == "none"
    assert gen.json()["tokens"]["available"] is False


def test_readiness_progression_and_rtm_joins() -> None:
    client = TestClient(create_app())
    login_test_client(client)
    db = SessionLocal()
    try:
        project = create_project(db, name="Readiness Seeded", activate=True)
        _seed_design(db, project)
        screen = db.scalar(select(Screen).where(Screen.project_id == project.id))
        assert screen is not None
        db.add(
            TestCase(
                project_id=project.id,
                case_id="RTM-CASE-1",
                title="Tap start",
                screen_id=screen.id,
                automation_tag="smoke",
            )
        )
        db.add(
            GeneratedScript(
                project_id=project.id,
                case_id="RTM-CASE-1",
                platform="android",
                script_kind="functional",
                file_path=str(Path("scripts") / "rtm_case.py"),
                content_hash="deadbeef",
                syntax_valid=True,
            )
        )
        db.commit()
        pid = project.id
        ready_svc = build_readiness_gates(db, project)
        assert ready_svc["gates"]["figma_snapshot"]["status"] == "ready"
        matrix_svc = build_traceability_matrix(db, pid, project.name)
        assert matrix_svc["row_count"] >= 1
    finally:
        db.close()

    ready = client.get("/api/readiness", params={"project_id": pid}).json()
    assert ready["gates"]["figma_snapshot"]["status"] == "ready"
    assert ready["gates"]["test_cases"]["status"] == "ready"
    assert ready["counts"]["screens"] == 1

    matrix = client.get("/api/traceability/matrix", params={"project_id": pid}).json()
    assert matrix["row_count"] >= 1
    row = matrix["rows"][0]
    assert row["screen_code"] == "SCR-01"
    assert row["element_key"] == "btn_start"
    assert row["case_id"] == "RTM-CASE-1"
    assert row["script_syntax_valid"] is True

    xlsx = client.get("/api/traceability/matrix/excel", params={"project_id": pid})
    assert xlsx.status_code == 200
    assert "spreadsheetml" in xlsx.headers.get("content-type", "")

    gen_dl = client.get("/api/reports/generation/download", params={"project_id": pid})
    assert gen_dl.status_code == 200

    scripts = client.get("/api/scripts", params={"project_id": pid}).json()
    assert scripts and scripts[0]["readiness_status"] in {
        "Draft",
        "Design Ready / Pending Runtime Validation",
        "Blocked",
        "Ready for Execution",
        "Runtime Verified",
        "Generated",
        "SyntaxValid",
        "LocatorVerified",
        "Ready",
        "RuntimeVerified",
    }


def test_execution_report_title() -> None:
    assert execution_report_title("Acme App") == "Acme App — Execution Summary"
    assert execution_report_title("") == "Execution Summary"