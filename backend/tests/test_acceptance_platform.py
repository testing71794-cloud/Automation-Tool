from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import DeploymentGateApproval
from app.services.protected_engine import ensure_baseline_file, verify_protected_engine
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def test_protected_engine_baseline() -> None:
    path = ensure_baseline_file()
    assert path.is_file()
    report = verify_protected_engine()
    assert report["ok"] is True


def test_login_ok_and_trailing_slash_normalized() -> None:
    client = TestClient(create_app())
    ok = client.post("/api/auth/login", json={"email": "admin@test.local", "password": "test-admin-pass"})
    assert ok.status_code == 200, ok.text
    slash = client.post(
        "/api/auth/login/",
        json={"email": "admin@test.local", "password": "test-admin-pass"},
    )
    assert slash.status_code == 200, slash.text


def test_deployment_acceptance_and_matrix_endpoints() -> None:
    client = TestClient(create_app())
    login_test_client(client)

    gates = client.get("/api/deployment/gates")
    assert gates.status_code == 200, gates.text
    body = gates.json()
    assert len(body["gates"]) == 6
    assert body["gates"][4]["gate"] == 5
    assert body["gates"][4]["status"] == "blocked"
    assert body["gates"][5]["gate"] == 6

    checklist = client.get("/api/acceptance/checklist")
    assert checklist.status_code == 200, checklist.text
    checks = checklist.json()["checks"]
    ids = {c["id"] for c in checks}
    assert "protected_engine_integrity" in ids

    matrix = client.get("/api/requirements/matrix")
    assert matrix.status_code == 200, matrix.text
    assert matrix.json()["row_count"] >= 33

    xlsx = client.get("/api/requirements/matrix/excel")
    assert xlsx.status_code == 200
    assert "spreadsheetml" in xlsx.headers.get("content-type", "")


def test_gate_5_6_admin_approve_and_viewer_denied_execution() -> None:
    client = TestClient(create_app())
    login_test_client(client)

    denied = client.post("/api/deployment/gates/5/approve", json={"notes": "test"})
    assert denied.status_code == 200
    gates = client.get("/api/deployment/gates").json()
    assert gates["gates"][4]["status"] == "passed"

    active = client.get("/api/projects/active").json()
    project_id = active["id"]

    from app.auth.passwords import hash_password
    from app.models import ProjectMembership, Role, User

    with SessionLocal() as db:
        viewer_role = db.scalar(select(Role).where(Role.slug == "viewer"))
        assert viewer_role is not None
        viewer = User(
            email="viewer2@test.local",
            display_name="Viewer2",
            password_hash=hash_password("viewer-pass"),
            is_active=True,
        )
        db.add(viewer)
        db.flush()
        db.add(ProjectMembership(project_id=project_id, user_id=viewer.id, role_id=viewer_role.id))
        db.commit()

    client.post("/api/auth/logout")
    login_test_client(client, "viewer2@test.local", "viewer-pass")

    resp = client.post(
        "/api/execution/start",
        params={"project_id": project_id},
        json={"platform": "android", "case_ids": ["SENSE-UI-0001"], "run_all": False},
    )
    assert resp.status_code == 403

    cant_approve = client.post("/api/deployment/gates/6/approve", json={})
    assert cant_approve.status_code == 403

    with SessionLocal() as db:
        count = db.scalar(select(DeploymentGateApproval).where(DeploymentGateApproval.gate_number == 5))
        assert count is not None

