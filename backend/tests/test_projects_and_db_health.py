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


def test_hard_delete_project_removes_all_data_and_preserves_siblings():
    from sqlalchemy import select
    from app.config import DATA_DIR
    from app.database import SessionLocal
    from app.models import (
        Element,
        KnowledgeRecord,
        Locator,
        NavFlow,
        Project,
        QAClarification,
        Screen,
        TestCase,
        WorkflowJob,
    )

    with TestClient(create_app()) as client:
        login_test_client(client)
        p_keep = client.post("/api/projects", json={"name": "Keep Project", "activate": False}).json()
        p_del = client.post("/api/projects", json={"name": "Disposable Project", "activate": True}).json()
        keep_id = p_keep["id"]
        del_id = p_del["id"]
        del_slug = p_del["slug"]

        # Seed child data in both projects + global KB + disk artifact dir for disposable project
        with SessionLocal() as db:
            s_keep = Screen(project_id=keep_id, screen_code="S_KEEP", figma_node_id="1:1", name="Keep Screen")
            s_del = Screen(project_id=del_id, screen_code="S_DEL", figma_node_id="2:1", name="Delete Screen")
            db.add_all([s_keep, s_del])
            db.flush()

            db.add_all(
                [
                    Element(project_id=keep_id, screen_id=s_keep.id, element_key="tid:keep", name="Keep Btn"),
                    Element(project_id=del_id, screen_id=s_del.id, element_key="tid:del", name="Del Btn"),
                    Locator(
                        project_id=del_id,
                        screen_id=s_del.id,
                        element_key="tid:del",
                        platform="android",
                        strategy="ACCESSIBILITY_ID",
                        value="tid:del",
                    ),
                    NavFlow(project_id=del_id, flow_key="del.flow", from_screen_id=s_del.id, to_screen_id=s_del.id),
                    TestCase(project_id=del_id, case_id="DEL-001", screen_id=s_del.id, title="Del Case"),
                    QAClarification(
                        project_id=del_id,
                        question_key="del:q1",
                        screen_id=s_del.id,
                        category="navigation",
                        question="Disposable Q?",
                    ),
                    KnowledgeRecord(
                        project_id=del_id,
                        scope="project",
                        category="notes",
                        title="Disposable KB",
                        body="Delete me",
                    ),
                    KnowledgeRecord(
                        project_id=None,
                        scope="global",
                        category="notes",
                        title="Global Keep KB",
                        body="Keep me",
                    ),
                    WorkflowJob(
                        project_id=del_id,
                        job_id="wf-del-running",
                        status="running",
                    ),
                ]
            )
            db.commit()

        disk_dir = DATA_DIR / "figma" / del_slug
        disk_dir.mkdir(parents=True, exist_ok=True)
        (disk_dir / "snapshot.json").write_text("{}", encoding="utf-8")

        # 1. Preview reports exact child counts, disk dir, and running job
        prev = client.get(f"/api/projects/{del_id}/hard-delete/preview")
        assert prev.status_code == 200, prev.text
        pbody = prev.json()
        assert pbody["row_counts"]["screens"] == 1
        assert pbody["row_counts"]["test_cases"] == 1
        assert pbody["row_counts"]["locators"] == 1
        assert pbody["active_job"]["job_id"] == "wf-del-running"
        assert str(disk_dir.resolve()) in pbody["disk_dirs"]

        # 2. Missing/wrong confirmation -> 400
        bad = client.delete(f"/api/projects/{del_id}?confirm=WRONG")
        assert bad.status_code == 400

        # 3. Running job -> 409 Conflict
        blocked = client.delete(f"/api/projects/{del_id}?confirm=DELETE")
        assert blocked.status_code == 409

        # Finish the running job, then hard delete
        with SessionLocal() as db:
            job = db.scalar(select(WorkflowJob).where(WorkflowJob.job_id == "wf-del-running"))
            job.status = "completed"
            db.commit()

        deleted = client.delete(f"/api/projects/{del_id}?confirm=DELETE")
        assert deleted.status_code == 200, deleted.text
        dbody = deleted.json()
        assert dbody["deleted_project_id"] == del_id
        assert dbody["deleted_rows"]["projects"] == 1
        assert dbody["deleted_rows"]["screens"] == 1
        assert dbody["deleted_rows"]["test_cases"] == 1
        assert dbody["deleted_rows"]["knowledge_records"] == 1
        assert dbody["next_active_project_id"] is not None
        assert not disk_dir.exists()

        # 4. Verify project & all its rows are gone, while sibling & global KB remain untouched
        with SessionLocal() as db:
            assert db.get(Project, del_id) is None
            assert db.scalar(select(Screen).where(Screen.project_id == del_id)) is None
            assert db.scalar(select(TestCase).where(TestCase.project_id == del_id)) is None
            assert db.scalar(select(Locator).where(Locator.project_id == del_id)) is None
            assert db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.project_id == del_id)) is None
            assert db.get(Project, keep_id) is not None
            assert db.scalar(select(Screen).where(Screen.project_id == keep_id)) is not None
            assert (
                db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.title == "Global Keep KB"))
                is not None
            )
