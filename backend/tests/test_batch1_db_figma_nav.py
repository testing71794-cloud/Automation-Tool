"""Batch 1 tests: DB readiness (8+ projects, Postgres DDL), Figma parser v2, Nav v2 & clarification."""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import inspect as sa_inspect

from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.migrations import PERFORMANCE_INDEXES, compile_postgresql_ddl
from app.models import NavFlow, Screen
from app.services.figma_api_parse import normalize_figma_rest_file
from app.services.figma_ingest import ingest_figma_export
from app.services.nav_flows import build_nav_flow_graph, documented_paths, rebuild_figma_nav_flows
from app.services.projects import create_project
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _rich_figma_doc() -> dict:
    """Multi-screen Figma REST payload with non-Screen/ frames, sub-screens, a11y, duplicates, missing IDs, reactions & doc map."""
    return {
        "name": "Commerce App v2",
        "version": "42",
        "document": {
            "id": "0:0",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "0:1",
                    "name": "App Flows",
                    "type": "CANVAS",
                    "flowStartingPoints": [{"nodeId": "10:1", "name": "Main Flow"}],
                    "children": [
                        {"id": "1:0", "name": "Cover", "type": "FRAME", "children": []},
                        {"id": "1:1", "name": "Style Guide", "type": "FRAME", "children": []},
                        {
                            "id": "10:1",
                            "name": "Login",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 390, "height": 844},
                            "children": [
                                {
                                    "id": "10:2",
                                    "name": "tid:login_email_input",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 16, "y": 100, "width": 358, "height": 48},
                                    "children": [
                                        {"id": "10:21", "name": "Placeholder", "type": "TEXT", "characters": "Email address"}
                                    ],
                                },
                                {
                                    "id": "10:3",
                                    "name": "a11y:login_password_input",
                                    "type": "FRAME",
                                    "children": [],
                                },
                                {
                                    "id": "10:4",
                                    "name": "tid:login_submit_btn",
                                    "type": "FRAME",
                                    "reactions": [
                                        {
                                            "trigger": {"type": "ON_CLICK"},
                                            "actions": [
                                                {
                                                    "type": "CONDITIONAL",
                                                    "conditionalBlocks": [
                                                        {
                                                            "actions": [
                                                                {
                                                                    "type": "NODE",
                                                                    "navigation": "NAVIGATE",
                                                                    "destinationId": "20:1",
                                                                }
                                                            ]
                                                        },
                                                        {
                                                            "actions": [
                                                                {
                                                                    "type": "NODE",
                                                                    "navigation": "OVERLAY",
                                                                    "destinationId": "10:9",
                                                                }
                                                            ]
                                                        },
                                                    ],
                                                }
                                            ],
                                        }
                                    ],
                                },
                                {
                                    "id": "10:5",
                                    "name": "tid:login_submit_btn",
                                    "type": "FRAME",
                                },
                                {
                                    "id": "10:6",
                                    "name": "Forgot Password Button",
                                    "type": "FRAME",
                                    "children": [{"id": "10:61", "name": "Label", "type": "TEXT", "characters": "Forgot?"}],
                                },
                                {
                                    "id": "10:9",
                                    "name": "Modal/Login Error",
                                    "type": "FRAME",
                                    "children": [
                                        {"id": "10:91", "name": "tid:error_msg_txt", "type": "TEXT", "characters": "Invalid credentials"}
                                    ],
                                },
                            ],
                        },
                        {
                            "id": "20:1",
                            "name": "Screen/Catalog",
                            "type": "FRAME",
                            "children": [
                                {"id": "20:2", "name": "tid:catalog_search_input", "type": "FRAME"},
                                {"id": "20:3", "name": "tid:catalog_checkout_btn", "type": "FRAME"},
                            ],
                        },
                        {
                            "id": "30:1",
                            "name": "Screen/Checkout",
                            "type": "FRAME",
                            "children": [
                                {"id": "30:2", "name": "tid:checkout_pay_btn", "type": "FRAME"},
                            ],
                        },
                        {
                            "id": "90:1",
                            "name": "Navigation Map — Commerce",
                            "type": "FRAME",
                            "children": [
                                {
                                    "id": "90:2",
                                    "name": "Row 1",
                                    "type": "FRAME",
                                    "children": [
                                        {
                                            "id": "90:10",
                                            "name": "Map/Catalog",
                                            "type": "FRAME",
                                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 100, "height": 40},
                                        },
                                        {
                                            "id": "90:11",
                                            "name": "Transition label",
                                            "type": "FRAME",
                                            "absoluteBoundingBox": {"x": 120, "y": 0, "width": 60, "height": 20},
                                            "children": [{"id": "90:111", "name": "action", "type": "TEXT", "characters": "Tap Checkout"}],
                                        },
                                        {
                                            "id": "90:12",
                                            "name": "Map/Checkout",
                                            "type": "FRAME",
                                            "absoluteBoundingBox": {"x": 200, "y": 0, "width": 100, "height": 40},
                                        },
                                    ],
                                }
                            ],
                        },
                    ],
                }
            ],
        },
    }


def test_postgresql_ddl_compilation_and_indexes() -> None:
    stmts = compile_postgresql_ddl()
    assert len(stmts) >= 20
    joined = "\n".join(stmts)
    assert "CREATE TABLE workflow_jobs" in joined
    assert "CREATE TABLE locator_evidence" in joined
    assert "approval_status" in joined
    assert "semantic_json" in joined
    assert "execution_mode" in joined
    assert "PRAGMA" not in joined

    insp = sa_inspect(engine)
    tables = set(insp.get_table_names())
    assert "workflow_jobs" in tables
    assert "locator_evidence" in tables
    for idx_name, table_name, _cols in PERFORMANCE_INDEXES:
        idx_names = {ix["name"] for ix in insp.get_indexes(table_name)}
        assert idx_name in idx_names, f"Missing index {idx_name} on {table_name}"


def test_eight_plus_projects_isolation() -> None:
    db = SessionLocal()
    try:
        created = [create_project(db, name=f"Scale Project {i}", activate=False) for i in range(1, 10)]
        assert len(created) == 9
        assert len({p.id for p in created}) == 9
    finally:
        db.close()


def test_recursive_figma_parser_v2_and_nav_v2_clarification(tmp_path: Path) -> None:
    norm = normalize_figma_rest_file(_rich_figma_doc(), file_key="COMMERCE_KEY")
    summary = norm["applicationFlow"]["summary"]
    assert summary["parserVersion"] in {"2", "3", "4"}
    # Login + Modal/Login Error (sub_screen) + Screen/Catalog + Screen/Checkout = 4 (Cover/Style Guide/Nav Map excluded)
    assert summary["screenCount"] == 4
    assert summary["subScreenCount"] == 1
    assert summary["duplicateIdCount"] == 1  # duplicate tid:login_submit_btn on Login
    assert summary["missingIdCount"] >= 1  # Forgot Password Button has no tid/a11y
    assert summary["figmaReactionCount"] == 2  # conditional branches both extracted

    export_file = tmp_path / "commerce_figma.json"
    export_file.write_text(json.dumps(norm), encoding="utf-8")

    client = TestClient(create_app())
    login_test_client(client)
    db = SessionLocal()
    try:
        project = create_project(db, name="Commerce Nav V2", activate=True)
        ingest = ingest_figma_export(
            db, project.id, project_slug=project.slug, path=str(export_file), seed_nav_flows=True
        )
        assert ingest["screens_upserted"] == 4
        assert ingest["id_report"]["duplicates"]
        assert ingest["id_report"]["missing"]

        graph = build_nav_flow_graph(db, project.id)
        # Reactions (Login->Catalog, Login->Modal/Login Error), doc map (Catalog->Checkout), tid_name_match (Catalog->Checkout)
        assert len(graph["edges"]) >= 3
        evidences = {e["evidence"] for e in graph["edges"]}
        assert "figma_reaction" in evidences
        assert "documentation_map_row" in evidences
        assert graph["clarification_required"] is True
        assert len(graph["unresolved_connections"]) >= 1

        # Clarify first unresolved edge via API and confirm it survives nav rebuild
        unresolved_item = graph["unresolved_connections"][0]
        screens = list(db.query(Screen).filter(Screen.project_id == project.id).all())
        by_name = {s.name: s for s in screens}
        src_id = unresolved_item["from_screen_id"] or by_name["Login"].id
        dst_id = next(s.id for s in screens if s.id != src_id)
        pid = project.id
    finally:
        db.close()

    r_clarify = client.post(
        "/api/nav-flows/clarify",
        params={"project_id": pid},
        json={
            "flow_id": unresolved_item["id"],
            "from_screen_id": src_id,
            "to_screen_id": dst_id,
            "trigger_locator": "tid:forgot_pwd_btn",
        },
    )
    assert r_clarify.status_code == 200, r_clarify.text

    r_rebuild = client.post("/api/nav-flows/rebuild", params={"project_id": pid})
    assert r_rebuild.status_code == 200, r_rebuild.text

    r_graph = client.get("/api/nav-flows/graph", params={"project_id": pid})
    assert r_graph.status_code == 200, r_graph.text
    after = r_graph.json()
    assert any(e.get("evidence") == "user_clarified" for e in after["edges"])

    r_paths = client.get("/api/nav-flows/paths", params={"project_id": pid})
    assert r_paths.status_code == 200, r_paths.text
    assert r_paths.json()["path_count"] >= 2
