"""Tests for project edit/archive (PATCH /api/projects/{id}) and database health endpoint."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.database import Base, engine, init_db
from app.main import create_app
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def test_patch_project_and_archive_toggle():
    with TestClient(create_app()) as client:
        login_test_client(client)
        created = client.post(
            "/api/projects",
            json={
                "name": "Enterprise Retail App",
                "description": "Initial description",
                "app_package": "com.example.retail",
                "activate": False,
            },
        )
        assert created.status_code == 200, created.text
        proj = created.json()
        pid = proj["id"]
        assert proj["counts"]["archived"] == 0

        updated = client.patch(
            f"/api/projects/{pid}",
            json={
                "name": "Enterprise Retail Mobile",
                "description": "Updated description",
                "bundle_id": "com.example.retail.ios",
                "archived": True,
            },
        )
        assert updated.status_code == 200, updated.text
        u = updated.json()
        assert u["name"] == "Enterprise Retail Mobile"
        assert u["description"] == "Updated description"
        assert u["bundle_id"] == "com.example.retail.ios"
        assert u["counts"]["archived"] == 1

        restored = client.patch(f"/api/projects/{pid}", json={"archived": False})
        assert restored.status_code == 200, restored.text
        assert restored.json()["counts"]["archived"] == 0


def test_system_database_health_endpoint():
    with TestClient(create_app()) as client:
        login_test_client(client)
        res = client.get("/api/system/database-health")
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["dialect"] == "sqlite"
        assert body["schema_version"] >= 9
        assert body["foreign_keys_ok"] is True
        assert body["integrity"] == "ok"
        assert body["postgresql_ddl_ready"] is True
        assert body["postgresql_ddl_statements"] > 0
        assert body["table_count"] > 10
        assert "workflow_jobs" in body["tables"]
        assert "locator_evidence" in body["tables"]
