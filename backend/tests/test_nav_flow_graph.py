from __future__ import annotations

import json

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import FigmaVersion, NavFlow, Project, Screen
from app.services.nav_flows import build_nav_flow_graph, create_nav_flow
from app.services.projects import create_project
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _seed_two_screen_flow(db: Session, project: Project) -> None:
    fv = FigmaVersion(
        project_id=project.id,
        file_key="fixture-file",
        source_hash="fixture-hash",
        version_id="v-fixture",
    )
    db.add(fv)
    db.flush()
    home = Screen(
        project_id=project.id,
        figma_version_id=fv.id,
        screen_code="HOME",
        figma_node_id="10:1",
        name="Home",
    )
    settings = Screen(
        project_id=project.id,
        figma_version_id=fv.id,
        screen_code="SETTINGS",
        figma_node_id="10:2",
        name="Settings",
    )
    db.add_all([home, settings])
    db.flush()
    create_nav_flow(
        db,
        project.id,
        flow_key="home_to_settings",
        from_screen_id=home.id,
        to_screen_id=settings.id,
        steps={"action": "tap_gear"},
        case_ids=[],
    )


def test_nav_flow_graph_empty_project() -> None:
    client = TestClient(create_app())
    login_test_client(client)
    db = SessionLocal()
    try:
        project = create_project(db, name="Graph Empty", activate=True)
        pid = project.id
        graph = build_nav_flow_graph(db, pid)
        assert graph["project_id"] == pid
        assert graph["nodes"] == []
        assert graph["edges"] == []
    finally:
        db.close()

    r = client.get("/api/nav-flows/graph", params={"project_id": pid})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["project_id"] == pid
    assert body["nodes"] == []
    assert body["edges"] == []


def test_nav_flow_graph_fixture_rows() -> None:
    client = TestClient(create_app())
    login_test_client(client)
    db = SessionLocal()
    try:
        project = create_project(db, name="Graph Fixture", activate=True)
        _seed_two_screen_flow(db, project)
        pid = project.id
        graph = build_nav_flow_graph(db, pid)
        assert len(graph["nodes"]) == 2
        assert len(graph["edges"]) == 1
        edge = graph["edges"][0]
        assert edge["flow_key"] == "home_to_settings"
        assert edge["action"] == "tap_gear"
    finally:
        db.close()

    r = client.get("/api/nav-flows/graph", params={"project_id": pid})
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["nodes"]) == 2
    assert len(body["edges"]) == 1
    assert body["edges"][0]["action"] == "tap_gear"
    codes = {n["screen_code"] for n in body["nodes"]}
    assert codes == {"HOME", "SETTINGS"}


def test_nav_flow_graph_skips_incomplete_edge() -> None:
    db = SessionLocal()
    try:
        project = create_project(db, name="Graph Partial", activate=True)
        _seed_two_screen_flow(db, project)
        home_id = db.scalars(
            select(Screen).where(Screen.project_id == project.id, Screen.screen_code == "HOME")
        ).one().id
        db.add(
            NavFlow(
                project_id=project.id,
                flow_key="orphan_hint",
                from_screen_id=home_id,
                to_screen_id=None,
                steps_json=json.dumps({"action": "unknown_target"}),
            )
        )
        db.commit()
        graph = build_nav_flow_graph(db, project.id)
        assert len(graph["edges"]) == 1
        assert all(e["flow_key"] != "orphan_hint" for e in graph["edges"])
    finally:
        db.close()