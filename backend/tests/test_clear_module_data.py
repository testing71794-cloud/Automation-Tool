"""Project-scoped "Clear data" endpoint: module scoping, Figma preservation, 409, RBAC, isolation."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.auth.passwords import hash_password
from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import (
    Element,
    Execution,
    ExecutionPlan,
    FigmaVersion,
    GeneratedScript,
    Locator,
    NavFlow,
    Project,
    ProjectMembership,
    QAClarification,
    Role,
    Screen,
    TestCase,
    User,
    WorkflowJob,
)
from tests.conftest import login_test_client
from tests.test_helpers import ensure_test_admin

FIGMA_MODELS = (FigmaVersion, Screen, Element, Locator, NavFlow)


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()
    ensure_test_admin()


def _seed_project(name: str) -> int:
    with SessionLocal() as db:
        p = Project(name=name, slug=f"{name.lower()}-{uuid.uuid4().hex[:6]}", is_active=False)
        db.add(p)
        db.flush()
        pid = p.id
        fv = FigmaVersion(project_id=pid, file_key="FK", source_hash="h")
        db.add(fv)
        db.flush()
        scr = Screen(project_id=pid, screen_code="S1", figma_node_id="1:1", figma_version_id=fv.id)
        db.add(scr)
        db.flush()
        db.add(Element(project_id=pid, screen_id=scr.id, element_key="btn"))
        db.add(
            Locator(
                project_id=pid,
                element_key="btn",
                platform="android",
                strategy="accessibility_id",
                value="Login Button",
                source="figma_extract",
                provenance_status="figma_authoritative",
                verification_status="verified",
                screen_id=scr.id,
            )
        )
        db.add(
            Locator(
                project_id=pid,
                element_key="xp",
                platform="android",
                strategy="xpath",
                value="//x",
                source="appium_discovery",
                provenance_status="non_figma_unverified",
            )
        )
        db.add(NavFlow(project_id=pid, flow_key="figma.a-b"))
        db.add(TestCase(project_id=pid, case_id="TC-1", approval_status="approved"))
        db.flush()
        db.add(GeneratedScript(project_id=pid, case_id="TC-1", platform="android", file_path="x.py", content_hash="c"))
        db.add(QAClarification(project_id=pid, question_key="q1", question="?"))
        db.add(ExecutionPlan(plan_id=f"plan-{uuid.uuid4().hex[:6]}", project_id=pid))
        db.add(Execution(project_id=pid, run_id=f"run-{uuid.uuid4().hex[:6]}", platform="android", status="completed"))
        db.add(WorkflowJob(job_id=str(uuid.uuid4()), project_id=pid, job_type="stage_figma_fetch", status="completed"))
        db.commit()
        return pid


def _count(model, pid: int) -> int:
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(model).where(model.project_id == pid)) or 0


def _figma_counts(pid: int) -> dict[str, int]:
    with SessionLocal() as db:
        out = {m.__tablename__: _count(m, pid) for m in FIGMA_MODELS}
        out["figma_locators"] = (
            db.scalar(
                select(func.count())
                .select_from(Locator)
                .where(Locator.project_id == pid, Locator.provenance_status == "figma_authoritative")
            )
            or 0
        )
        return out


def _clear(client: TestClient, pid: int, module: str, confirm: str = "CLEAR"):
    return client.post(f"/api/projects/{pid}/clear-module-data", json={"module": module, "confirm": confirm})


def _make_member(email: str, role_slug: str, pid: int) -> None:
    with SessionLocal() as db:
        role = db.scalar(select(Role).where(Role.slug == role_slug))
        user = User(email=email, display_name=email, password_hash=hash_password("pw-123456"), is_active=True)
        db.add(user)
        db.flush()
        db.add(ProjectMembership(project_id=pid, user_id=user.id, role_id=role.id))
        db.commit()


def test_figma_flow_clears_only_jobs_and_preserves_figma():
    pid = _seed_project("FigmaFlow")
    before = _figma_counts(pid)
    with TestClient(create_app()) as client:
        login_test_client(client)
        res = _clear(client, pid, "figma_flow")
        assert res.status_code == 200, res.text
        assert res.json()["deleted"] == {"workflow_jobs": 1, "orchestration_jobs": 0}
    assert _figma_counts(pid) == before
    assert _count(Locator, pid) == 2
    assert _count(TestCase, pid) == 1
    assert _count(QAClarification, pid) == 1
    assert _count(WorkflowJob, pid) == 0


def test_figma_inventory_clears_screens_and_keeps_test_cases():
    pid = _seed_project("FigmaInventory")
    assert _count(Screen, pid) == 1
    assert _count(FigmaVersion, pid) == 1
    with TestClient(create_app()) as client:
        login_test_client(client)
        res = _clear(client, pid, "figma_inventory")
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["deleted"]["screens"] == 1
        assert body["deleted"]["figma_versions"] == 1
        assert body["deleted"]["locators"] == 2
        assert body["deleted"]["nav_flows"] == 1
        assert body["deleted"]["elements"] == 1
        assert body["deleted"]["workflow_jobs"] == 1
    assert _count(Screen, pid) == 0
    assert _count(Element, pid) == 0
    assert _count(Locator, pid) == 0
    assert _count(NavFlow, pid) == 0
    assert _count(FigmaVersion, pid) == 0
    assert _count(WorkflowJob, pid) == 0
    assert _count(TestCase, pid) == 1
    assert _count(QAClarification, pid) == 1


def test_module_scoping():
    pid = _seed_project("Scoping")
    with TestClient(create_app()) as client:
        login_test_client(client)
        assert _clear(client, pid, "scripts").status_code == 200
        assert _count(GeneratedScript, pid) == 0
        assert _count(TestCase, pid) == 1

        assert _clear(client, pid, "automation_execution").status_code == 200
        assert _count(Execution, pid) == 0 and _count(ExecutionPlan, pid) == 0
        assert _count(QAClarification, pid) == 1

        res = _clear(client, pid, "locators")
        assert res.status_code == 200
        body = res.json()
        assert body["deleted"]["locators_non_figma"] == 1
        assert body["updated"]["locators_verification_reset"] == 1
        with SessionLocal() as db:
            loc = db.scalar(select(Locator).where(Locator.project_id == pid))
            assert loc.value == "Login Button" and loc.verification_status == "figma_extracted"

        assert _clear(client, pid, "dashboard").json()["total_deleted"] == 0

        before = _figma_counts(pid)
        res = _clear(client, pid, "all_non_figma")
        assert res.status_code == 200
        assert _count(TestCase, pid) == 0 and _count(QAClarification, pid) == 0
        assert _figma_counts(pid) == before


def test_bad_module_and_missing_confirm():
    pid = _seed_project("BadInput")
    with TestClient(create_app()) as client:
        login_test_client(client)
        assert _clear(client, pid, "everything").status_code == 400
        assert _clear(client, pid, "scripts", confirm="yes").status_code == 400
    assert _count(GeneratedScript, pid) == 1


def test_running_job_returns_409():
    pid = _seed_project("Running")
    job_id = str(uuid.uuid4())
    with SessionLocal() as db:
        db.add(WorkflowJob(job_id=job_id, project_id=pid, job_type="full", status="running"))
        db.commit()
    with TestClient(create_app()) as client:
        login_test_client(client)
        res = _clear(client, pid, "test_cases")
        assert res.status_code == 409, res.text
        assert res.json()["detail"]["job_id"] == job_id
        preview = client.get(f"/api/projects/{pid}/clear-module-data/preview", params={"module": "test_cases"})
        assert preview.status_code == 200
        assert preview.json()["active_job"]["job_id"] == job_id
    assert _count(TestCase, pid) == 1


def test_rbac_viewer_denied_and_qa_lead_allowed():
    pid = _seed_project("Rbac")
    _make_member("viewer@test.local", "viewer", pid)
    _make_member("engineer@test.local", "qa_engineer", pid)
    _make_member("lead@test.local", "qa_lead", pid)
    for email in ("viewer@test.local", "engineer@test.local"):
        with TestClient(create_app()) as client:
            login_test_client(client, email, "pw-123456")
            assert _clear(client, pid, "scripts").status_code == 403
            assert client.get(
                f"/api/projects/{pid}/clear-module-data/preview", params={"module": "scripts"}
            ).status_code == 403
    assert _count(GeneratedScript, pid) == 1
    with TestClient(create_app()) as client:
        login_test_client(client, "lead@test.local", "pw-123456")
        assert _clear(client, pid, "scripts").status_code == 200
    assert _count(GeneratedScript, pid) == 0


def test_project_isolation():
    target = _seed_project("Target")
    other = _seed_project("Other")
    _make_member("lead2@test.local", "qa_lead", target)
    with TestClient(create_app()) as client:
        login_test_client(client, "lead2@test.local", "pw-123456")
        assert _clear(client, other, "all_non_figma").status_code == 403
        assert _clear(client, target, "all_non_figma").status_code == 200
    for model in (TestCase, GeneratedScript, QAClarification, Execution, ExecutionPlan, WorkflowJob, Locator):
        assert _count(model, other) == (2 if model is Locator else 1), model.__tablename__
    assert _count(TestCase, target) == 0


def test_cleanup_project_artifacts_preserves_credentials_and_other_projects(tmp_path):
    from app.models import AppConfig, KnowledgeRecord
    from app.services.project_data_clear import cleanup_project_artifacts

    target = _seed_project("CleanTarget")
    other = _seed_project("CleanOther")
    with SessionLocal() as db:
        proj = db.get(Project, target)
        assert proj is not None
        db.add(AppConfig(project_id=target, key="figma_access_token", value="enc:secret"))
        db.add(AppConfig(project_id=target, key="figma_scope_validation_last", value="{}"))
        db.add(KnowledgeRecord(project_id=target, scope="project", category="rule", title="Local", body="c"))
        db.add(WorkflowJob(job_id=str(uuid.uuid4()), project_id=target, job_type="fetch", status="running"))
        db.commit()

        fig_dir = tmp_path / "figma" / proj.slug
        fig_dir.mkdir(parents=True)
        (fig_dir / "cached.json").write_text("{}", encoding="utf-8")

        res = cleanup_project_artifacts(db, proj, data_dir=tmp_path)
        assert res["cancelled_jobs"]["workflow_jobs"] == 1
        assert res["disk_files_removed"]["figma"] == 1
        assert not fig_dir.exists()
        # Credentials preserved, stale config removed, project KB removed
        assert db.scalar(select(AppConfig).where(AppConfig.project_id == target, AppConfig.key == "figma_access_token")) is not None
        assert db.scalar(select(AppConfig).where(AppConfig.project_id == target, AppConfig.key == "figma_scope_validation_last")) is None
        assert db.scalar(select(func.count()).select_from(KnowledgeRecord).where(KnowledgeRecord.project_id == target)) == 0
        # Zero imported/generated rows left on target, other project untouched
        for model in (Screen, Element, Locator, NavFlow, FigmaVersion, TestCase, GeneratedScript, QAClarification, Execution):
            assert _count(model, target) == 0
            assert _count(model, other) > 0
