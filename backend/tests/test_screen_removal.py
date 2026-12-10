"""Remove screen: soft remove hides everywhere, re-import skip, restore, permanent delete, RBAC, 409."""

from __future__ import annotations

import json
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.auth.passwords import hash_password
from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import (
    DfdDocument,
    DfdScreenMapping,
    DfdVersion,
    Element,
    FigmaVersion,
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
from app.models.removal_filter import INCLUDE_REMOVED
from app.services.dashboard import build_dashboard
from app.services.nav_flows import build_nav_flow_graph
from app.services.test_coverage_inventory import build_coverage_inventory
from app.services.test_generator import generate_test_cases
from tests.conftest import login_test_client
from tests.test_helpers import ensure_test_admin

ALL = {INCLUDE_REMOVED: True}


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()
    ensure_test_admin()


def _seed(name: str) -> dict[str, int]:
    with SessionLocal() as db:
        p = Project(name=f"{name}-{uuid.uuid4().hex[:5]}", slug=f"{name.lower()}-{uuid.uuid4().hex[:6]}")
        db.add(p)
        db.flush()
        fv = FigmaVersion(project_id=p.id, file_key="FK", source_hash=uuid.uuid4().hex)
        db.add(fv)
        db.flush()
        a = Screen(project_id=p.id, screen_code="LOGIN", figma_node_id="1:1", name="Screen/Login", figma_version_id=fv.id)
        b = Screen(project_id=p.id, screen_code="HOME", figma_node_id="1:10", name="Screen/Home", figma_version_id=fv.id)
        db.add_all([a, b])
        db.flush()
        db.add_all(
            [
                Element(project_id=p.id, screen_id=a.id, element_key="login_btn", name="tid:login_btn", type="button"),
                Element(project_id=p.id, screen_id=a.id, element_key="user_input", name="tid:user_input", type="input"),
                Element(project_id=p.id, screen_id=b.id, element_key="home_title", name="tid:home_title", type="text"),
                Locator(
                    project_id=p.id, case_id=f"FIGMA-SCREEN-{a.id}", element_key="login_btn", platform="android",
                    strategy="accessibility_id", value="login_btn", source="figma_extract", screen_id=a.id,
                ),
                NavFlow(project_id=p.id, flow_key="figma.nav.edge.LOGIN->HOME", from_screen_id=a.id, to_screen_id=b.id,
                        steps_json=json.dumps({"kind": "resolved_edge", "trigger": {"locatorId": "login_btn"}})),
                NavFlow(project_id=p.id, flow_key="figma.nav.edge.HOME->LOGIN", from_screen_id=b.id, to_screen_id=a.id,
                        steps_json=json.dumps({"kind": "resolved_edge"})),
                QAClarification(project_id=p.id, question_key=f"q-{uuid.uuid4().hex[:6]}", question="?", screen_id=a.id),
            ]
        )
        doc = DfdDocument(project_id=p.id, name="Nav")
        db.add(doc)
        db.flush()
        ver = DfdVersion(project_id=p.id, document_id=doc.id, version_no=1, filename="d.json", file_type="json",
                         mime_type="application/json", size_bytes=1, sha256="x", storage_path="x")
        db.add(ver)
        db.flush()
        db.add(DfdScreenMapping(project_id=p.id, version_id=ver.id, dfd_screen_name="Login", normalized_name="login",
                                screen_id=a.id, status="mapped"))
        db.commit()
        return {"project": p.id, "login": a.id, "home": b.id}


def _n(model, pid: int, *, include_removed: bool = False, **where) -> int:
    stmt = select(func.count()).select_from(model).where(model.project_id == pid)
    for k, v in where.items():
        stmt = stmt.where(getattr(model, k) == v)
    if include_removed:
        stmt = stmt.execution_options(**ALL)
    with SessionLocal() as db:
        return int(db.scalar(stmt) or 0)


def _member(email: str, role_slug: str, pid: int) -> None:
    with SessionLocal() as db:
        role = db.scalar(select(Role).where(Role.slug == role_slug))
        user = db.scalar(select(User).where(User.email == email))
        if not user:
            user = User(email=email, display_name=email, password_hash=hash_password("pw-123456"), is_active=True)
            db.add(user)
            db.flush()
        db.add(ProjectMembership(project_id=pid, user_id=user.id, role_id=role.id))
        db.commit()


def _client(email: str | None = None) -> TestClient:
    client = TestClient(create_app())
    client.__enter__()
    if email:
        login_test_client(client, email, "pw-123456")
    else:
        login_test_client(client)
    return client


def test_preview_counts_and_soft_remove_hides_everywhere():
    s = _seed("Soft")
    pid, login = s["project"], s["login"]
    client = _client()
    prev = client.get(f"/api/projects/{pid}/screens/remove-preview", params={"screen_ids": str(login)})
    assert prev.status_code == 200, prev.text
    body = prev.json()
    assert body["element_count"] == 2 and body["locator_count"] == 1
    assert body["nav_edges_out"] == 1 and body["nav_edges_in"] == 1
    assert body["open_qa_clarifications"] == 1 and body["dfd_screen_mappings"] == 1
    assert body["test_case_count"] == 0 and body["screens"][0]["name"] == "Screen/Login"

    res = client.post(f"/api/projects/{pid}/screens/remove", json={"screen_ids": [login], "reason": "obsolete"})
    assert res.status_code == 200, res.text
    assert res.json()["removed"] == 1
    assert res.json()["inactivated"] == {"elements": 2, "locators": 1, "nav_flows": 2}

    listed = client.get("/api/screens", params={"project_id": pid}).json()
    assert [r["id"] for r in listed["items"]] == [s["home"]] and listed["total"] == 1
    removed = client.get("/api/screens", params={"project_id": pid, "removed": "true"}).json()
    assert removed["total"] == 1 and removed["items"][0]["removed_reason"] == "obsolete"
    assert removed["items"][0]["element_count"] == 2

    # Rows are kept but inactive.
    assert _n(Element, pid) == 1 and _n(Element, pid, include_removed=True) == 3
    assert _n(Locator, pid) == 0 and _n(Locator, pid, include_removed=True) == 1
    assert _n(NavFlow, pid) == 0 and _n(NavFlow, pid, include_removed=True) == 2
    with SessionLocal() as db:
        assert db.get(Screen, login) is None
        graph = build_nav_flow_graph(db, pid)
        assert graph["edges"] == []
        inv = build_coverage_inventory(db, pid, screen_ids=[login, s["home"]])
        assert [sc["screen_id"] for sc in inv["screens"]] == [s["home"]]
        gen = generate_test_cases(db, pid, dry_run=True)
        assert all(c.get("screen_id") != login for c in gen["candidates"])
        stats = build_dashboard(db, db.get(Project, pid))
        assert stats.figma_screens == 1 and stats.figma_elements == 1 and stats.nav_flows == 0
    client.__exit__(None, None, None)


def test_reimport_does_not_restore_and_restore_reverses(tmp_path, monkeypatch):
    from app.services import figma_ingest

    s = _seed("Reimport")
    pid, login = s["project"], s["login"]
    client = _client()
    assert client.post(f"/api/projects/{pid}/screens/remove", json={"screen_ids": [login]}).status_code == 200

    flat = {
        "fileKey": "FK",
        "analysis": {"screens": [
            {"id": "1:1", "name": "Screen/Login", "components": [{"id": "1:2", "name": "tid:login_btn", "type": "INSTANCE"}]},
            {"id": "1:10", "name": "Screen/Home", "components": [{"id": "1:11", "name": "tid:home_title", "type": "TEXT"}]},
        ]},
    }
    src = tmp_path / "flat.json"
    src.write_text(json.dumps(flat), encoding="utf-8")
    monkeypatch.setattr(figma_ingest, "_archive_export", lambda slug, source, h: source)
    with SessionLocal() as db:
        res = figma_ingest.ingest_figma_export(db, pid, project_slug="reimport", path=src, seed_nav_flows=False)
    assert res["screens_skipped_removed"] == 1
    assert _n(Screen, pid) == 1
    with SessionLocal() as db:
        row = db.scalar(select(Screen).where(Screen.id == login).execution_options(**ALL))
        assert row.removed_at is not None

    res = client.post(f"/api/projects/{pid}/screens/restore", json={"screen_ids": [login]})
    assert res.status_code == 200, res.text
    assert res.json()["restored"] == 1
    assert _n(Screen, pid) == 2 and _n(Element, pid, screen_id=login) == 2
    assert _n(Locator, pid, screen_id=login) == 1 and _n(NavFlow, pid) == 2
    client.__exit__(None, None, None)


def test_permanent_delete_removes_rows_and_requires_removed_and_confirm():
    s = _seed("Perm")
    pid, login = s["project"], s["login"]
    client = _client()
    url = f"/api/projects/{pid}/screens/delete-permanent"
    assert client.post(url, json={"screen_ids": [login], "confirm": "DELETE"}).status_code == 400  # not removed yet
    client.post(f"/api/projects/{pid}/screens/remove", json={"screen_ids": [login]})
    assert client.post(url, json={"screen_ids": [login], "confirm": "yes"}).status_code == 400
    res = client.post(url, json={"screen_ids": [login], "confirm": "DELETE"})
    assert res.status_code == 200, res.text
    assert _n(Screen, pid, include_removed=True) == 1
    assert _n(Element, pid, include_removed=True) == 1
    assert _n(Locator, pid, include_removed=True) == 0
    assert _n(NavFlow, pid, include_removed=True) == 0
    assert _n(DfdScreenMapping, pid) == 0
    assert _n(QAClarification, pid) == 1  # kept, unlinked
    client.__exit__(None, None, None)


def test_permanent_delete_blocked_by_approved_cases_and_draft_option():
    s = _seed("Cases")
    pid, login = s["project"], s["login"]
    with SessionLocal() as db:
        db.add(TestCase(project_id=pid, case_id="TC-APP", screen_id=login, approval_status="approved"))
        db.add(TestCase(project_id=pid, case_id="TC-DRAFT", screen_id=login, approval_status="draft"))
        db.commit()
    client = _client()
    client.post(f"/api/projects/{pid}/screens/remove", json={"screen_ids": [login]})
    url = f"/api/projects/{pid}/screens/delete-permanent"
    res = client.post(url, json={"screen_ids": [login], "confirm": "DELETE", "include_draft_cases": True})
    assert res.status_code == 409
    assert res.json()["detail"]["approved_cases"] == ["TC-APP"]
    assert _n(TestCase, pid) == 2 and _n(Screen, pid, include_removed=True) == 2

    with SessionLocal() as db:
        db.get(TestCase, db.scalar(select(TestCase.id).where(TestCase.case_id == "TC-APP", TestCase.project_id == pid))).screen_id = None
        db.commit()
    res = client.post(url, json={"screen_ids": [login], "confirm": "DELETE"})
    assert res.status_code == 409 and res.json()["detail"]["draft_cases"] == ["TC-DRAFT"]
    res = client.post(url, json={"screen_ids": [login], "confirm": "DELETE", "include_draft_cases": True})
    assert res.status_code == 200, res.text
    assert res.json()["deleted_draft_cases"] == ["TC-DRAFT"]
    assert _n(TestCase, pid) == 1  # approved case never deleted
    client.__exit__(None, None, None)


def test_project_isolation():
    target, other = _seed("IsoT"), _seed("IsoO")
    _member("screen-lead@test.local", "qa_lead", target["project"])
    client = _client("screen-lead@test.local")
    assert client.post(
        f"/api/projects/{other['project']}/screens/remove", json={"screen_ids": [other["login"]]}
    ).status_code == 403
    # Screen ids of another project are rejected even within an authorized project.
    res = client.post(f"/api/projects/{target['project']}/screens/remove", json={"screen_ids": [other["login"]]})
    assert res.status_code == 400
    assert _n(Screen, other["project"]) == 2
    client.__exit__(None, None, None)


def test_rbac_viewer_engineer_lead():
    s = _seed("Rbac")
    pid, login = s["project"], s["login"]
    _member("screen-viewer@test.local", "viewer", pid)
    _member("screen-eng@test.local", "qa_engineer", pid)
    viewer = _client("screen-viewer@test.local")
    assert viewer.get(f"/api/projects/{pid}/screens/remove-preview", params={"screen_ids": str(login)}).status_code == 403
    assert viewer.post(f"/api/projects/{pid}/screens/remove", json={"screen_ids": [login]}).status_code == 403
    viewer.__exit__(None, None, None)
    eng = _client("screen-eng@test.local")
    prev = eng.get(f"/api/projects/{pid}/screens/remove-preview", params={"screen_ids": str(login)})
    assert prev.status_code == 200 and prev.json()["can_delete_permanently"] is False
    assert eng.post(f"/api/projects/{pid}/screens/remove", json={"screen_ids": [login]}).status_code == 200
    assert eng.post(
        f"/api/projects/{pid}/screens/delete-permanent", json={"screen_ids": [login], "confirm": "DELETE"}
    ).status_code == 403
    eng.__exit__(None, None, None)
    assert _n(Screen, pid, include_removed=True) == 2


def test_running_job_returns_409():
    s = _seed("Job")
    pid, login = s["project"], s["login"]
    with SessionLocal() as db:
        db.add(WorkflowJob(job_id=str(uuid.uuid4()), project_id=pid, job_type="pipeline", status="running"))
        db.commit()
    client = _client()
    for path, body in (
        ("remove", {"screen_ids": [login]}),
        ("restore", {"screen_ids": [login]}),
        ("delete-permanent", {"screen_ids": [login], "confirm": "DELETE"}),
    ):
        res = client.post(f"/api/projects/{pid}/screens/{path}", json=body)
        assert res.status_code == 409, (path, res.text)
    prev = client.get(f"/api/projects/{pid}/screens/remove-preview", params={"screen_ids": str(login)})
    assert prev.json()["active_job"]["table"] == "workflow_jobs"
    assert _n(Screen, pid) == 2
    client.__exit__(None, None, None)
