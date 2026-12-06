from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth.passwords import hash_password
from app.database import SessionLocal, init_db
from app.main import create_app
from app.models import Project, ProjectMembership, Role, User
from tests.conftest import login_test_client


def setup_module() -> None:
    init_db()


def _client() -> TestClient:
    return TestClient(create_app())


def test_viewer_denied_execution_start() -> None:
    client = _client()
    login_test_client(client)

    active = client.get("/api/projects/active").json()
    project_id = active["id"]

    with SessionLocal() as db:
        viewer_role = db.scalar(select(Role).where(Role.slug == "viewer"))
        assert viewer_role is not None
        viewer = User(
            email="viewer@test.local",
            display_name="Viewer",
            password_hash=hash_password("viewer-pass"),
            is_active=True,
        )
        db.add(viewer)
        db.flush()
        db.add(
            ProjectMembership(
                project_id=project_id,
                user_id=viewer.id,
                role_id=viewer_role.id,
            )
        )
        db.commit()

    client.post("/api/auth/logout")
    login_test_client(client, "viewer@test.local", "viewer-pass")

    resp = client.post(
        "/api/execution/start",
        params={"project_id": project_id},
        json={"platform": "android", "case_ids": ["SENSE-UI-0001"], "run_all": False},
    )
    assert resp.status_code == 403
    assert "permission" in resp.text.lower()


def test_viewer_can_read_dashboard() -> None:
    client = _client()
    login_test_client(client, "viewer@test.local", "viewer-pass")
    active = client.get("/api/projects/active").json()
    dash = client.get("/api/dashboard", params={"project_id": active["id"]})
    assert dash.status_code == 200


def test_unauthenticated_api_rejected() -> None:
    client = _client()
    assert client.get("/api/dashboard").status_code == 401