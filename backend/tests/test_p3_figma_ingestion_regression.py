"""Regression tests for confirmed P3 Figma ingestion defects (zero live Figma calls)."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from sqlalchemy import select

from app.database import Base, SessionLocal, engine, init_db
from app.models import Element, Locator, NavFlow, Project, Screen
from app.services.figma_api_parse import (
    classify_figma_node,
    normalize_figma_rest_file,
)
from app.services.figma_ingest import ingest_figma_export
from app.services.figma_previews import build_screen_preview
from app.services.figma_readiness import build_figma_readiness_report
from app.services.test_generator import generate_test_cases
from tests.test_helpers import ensure_test_admin

P3_RAW_FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "p3_labeled_navigation_routes.selected.json"
)


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()
    ensure_test_admin()


def _make_project(db, prefix: str) -> Project:
    slug = f"{prefix}-{uuid.uuid4().hex[:8]}"
    project = Project(name=f"{prefix} {slug}", slug=slug, figma_file_key="Hrbjf7Nv9NdIg7jFIe8WDQ")
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def test_p3_navigation_only_fixture_regression() -> None:
    """Exact acceptance criteria on supplied P3 node 40000059:83346 raw snapshot."""
    assert P3_RAW_FIXTURE.is_file(), f"Missing P3 regression fixture: {P3_RAW_FIXTURE}"

    raw = json.loads(P3_RAW_FIXTURE.read_text(encoding="utf-8"))
    normalized = normalize_figma_rest_file(raw, file_key="Hrbjf7Nv9NdIg7jFIe8WDQ")
    summary = normalized["applicationFlow"]["summary"]

    # Parser-level acceptance
    assert summary["screenCount"] == 0
    assert summary["elementCount"] == 0
    assert summary["visualNavigationRouteCount"] == 19
    assert summary["navigationRouteCandidateCount"] == 19
    assert summary["prototypeReactionCount"] == 0
    assert summary["uniqueLocatorIdCount"] == 0
    assert summary["interactiveTriggerCount"] == 0
    assert summary["scopeStatus"] == "navigation_only_scope"
    assert summary["scopeValidation"]["nodeClassification"] == "navigation_documentation"
    assert summary["scopeValidation"]["validForScreens"] is False

    # Verify all 19 visual routes have preserved connector IDs, labels, direction & geometry
    visual_routes = [
        c for c in normalized["applicationFlow"]["connections"] if c.get("kind") == "visual_navigation_route"
    ]
    assert len(visual_routes) == 19
    assert all(r.get("connectorNodeId") for r in visual_routes)
    assert all(r.get("labelText") for r in visual_routes)
    assert all(r.get("direction") in {"right", "left", "up", "down"} for r in visual_routes)
    assert all((r.get("geometry") or {}).get("vectorNodeIds") for r in visual_routes)

    # Full DB ingest + readiness + test-generation block acceptance
    with SessionLocal() as db:
        project = _make_project(db, "p3-reg")
        ing = ingest_figma_export(
            db,
            project.id,
            project_slug=project.slug,
            path=P3_RAW_FIXTURE,
            seed_nav_flows=True,
        )
        assert ing["screens_upserted"] == 0
        assert ing["elements_upserted"] == 0
        assert (ing.get("scope_validation") or {}).get("status") == "navigation_only_scope"

        screens = db.scalars(select(Screen).where(Screen.project_id == project.id)).all()
        elements = db.scalars(select(Element).where(Element.project_id == project.id)).all()
        locators = db.scalars(select(Locator).where(Locator.project_id == project.id)).all()
        flows = db.scalars(select(NavFlow).where(NavFlow.project_id == project.id)).all()

        assert len(screens) == 0
        assert len(elements) == 0
        assert len(locators) == 0
        assert len(flows) == 19
        for fl in flows:
            st = json.loads(fl.steps_json or "{}")
            assert st.get("evidence") == "visual_navigation_route"
            assert fl.from_screen_id is None and fl.to_screen_id is None

        readiness = build_figma_readiness_report(db, project.id)
        assert readiness["overall_status"] == "navigation_only_scope"
        assert readiness["manual_generation_ready"] is False
        assert readiness["automation_ready"] is False
        assert readiness["summary"]["screens_active"] == 0
        assert readiness["summary"]["elements"] == 0
        assert readiness["summary"]["locators_total"] == 0
        assert readiness["summary"]["navigation_route_candidates"] == 19
        assert readiness["summary"]["prototype_interactions"] == 0
        issue_codes = {i["code"] for i in readiness["issues"]}
        assert "NAVIGATION_ONLY_SCOPE" in issue_codes

        # Test case generation must be blocked until valid screen data is available
        gen_dry = generate_test_cases(db, project.id, dry_run=True)
        assert gen_dry.get("generation_blocked") is True
        assert gen_dry.get("block_reason") == "navigation_only_scope"
        assert gen_dry["candidate_count"] == 0

        gen_write = generate_test_cases(db, project.id, dry_run=False)
        assert gen_write.get("generation_blocked") is True
        assert gen_write["inserted"] == 0


def test_node_classification_all_five_categories() -> None:
    app_screen = {
        "id": "1:1",
        "name": "ON_01A_Splash",
        "type": "FRAME",
        "absoluteBoundingBox": {"x": 0, "y": 0, "width": 390, "height": 844},
        "children": [],
    }
    screen_container = {
        "id": "1:0",
        "name": "[ON] Onboarding",
        "type": "FRAME",
        "absoluteBoundingBox": {"x": 0, "y": 0, "width": 2400, "height": 1800},
        "children": [
            app_screen,
            {
                "id": "1:2",
                "name": "ON_02A_Welcome",
                "type": "FRAME",
                "absoluteBoundingBox": {"x": 500, "y": 0, "width": 390, "height": 844},
                "children": [],
            },
        ],
    }
    nav_doc = {
        "id": "40000059:83346",
        "name": "Labeled navigation routes",
        "type": "FRAME",
        "children": [],
    }
    comp_set = {"id": "2:1", "name": "Button Variants", "type": "COMPONENT_SET", "children": []}
    metadata = {"id": "3:1", "name": "Cover", "type": "FRAME", "children": []}

    assert classify_figma_node(app_screen)["classification"] == "application_screen"
    assert classify_figma_node(screen_container)["classification"] == "screen_container"
    assert classify_figma_node(nav_doc)["classification"] == "navigation_documentation"
    assert classify_figma_node(comp_set)["classification"] == "component"
    assert classify_figma_node(metadata)["classification"] == "design_metadata"


def test_parent_container_recursive_screens_annotations_and_visual_routes(tmp_path: Path) -> None:
    """When the parent flow container is imported, screens, nested Automation IDs & visual routes resolve."""
    raw_overlay = json.loads(P3_RAW_FIXTURE.read_text(encoding="utf-8"))
    overlay_node = raw_overlay["document"]["children"][0]["children"][0]

    # Place actual mobile screens in the parent container aligned with P3 arrow geometry:
    # Arrow 40000059:85283 ('Splash to onboarding') goes x=23303 -> 23453 at y=9043 (right)
    # Arrow 40000062:84915 ('ON_06E → ON_02G · Tap Privacy Policy') has explicit screen codes.
    parent_payload = {
        "name": "HP Sprocket App Redesign (1)",
        "version": "2430904903136522619",
        "_portal_scope_node_id": "40000059:10000",
        "document": {
            "id": "0:0",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "0:1",
                    "name": "Onboarding",
                    "type": "CANVAS",
                    "children": [
                        {
                            "id": "40000059:10000",
                            "name": "[ON] Onboarding Flow Container",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 22800, "y": 8400, "width": 3000, "height": 2600},
                            "children": [
                                {
                                    "id": "40000059:101",
                                    "name": "ON_01A_Splash",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 22900, "y": 8700, "width": 390, "height": 844},
                                    "children": [
                                        {
                                            "id": "40000059:102",
                                            "name": "Logo",
                                            "type": "FRAME",
                                            "annotations": [{"label": "Automation ID: splash_img_logo"}],
                                            "children": [],
                                        }
                                    ],
                                },
                                {
                                    "id": "40000059:103",
                                    "name": "ON_06B_Onboarding Slide 1",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 23460, "y": 8700, "width": 390, "height": 844},
                                    "children": [
                                        {
                                            "id": "40000059:104",
                                            "name": "Primary CTA Instance",
                                            "type": "INSTANCE",
                                            "componentId": "99:10",
                                            "children": [
                                                {
                                                    "id": "I40000059:104;99:11",
                                                    "name": "Get Started Button",
                                                    "type": "FRAME",
                                                    "annotations": [
                                                        {"label": "Automation ID: onboarding_btn_get_started"}
                                                    ],
                                                    "children": [],
                                                }
                                            ],
                                        }
                                    ],
                                },
                                {
                                    "id": "40000059:105",
                                    "name": "ON_06E_Onboarding Privacy",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 24800, "y": 8700, "width": 390, "height": 844},
                                    "children": [],
                                },
                                {
                                    "id": "40000059:106",
                                    "name": "ON_02G_Privacy Policy",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 24800, "y": 10300, "width": 390, "height": 844},
                                    "children": [],
                                },
                                overlay_node,
                            ],
                        }
                    ],
                }
            ],
        },
    }

    export_file = tmp_path / "parent_scope.json"
    export_file.write_text(json.dumps(parent_payload), encoding="utf-8")

    with SessionLocal() as db:
        project = _make_project(db, "p3-parent")
        ing = ingest_figma_export(
            db,
            project.id,
            project_slug=project.slug,
            path=export_file,
            seed_nav_flows=True,
        )
        assert ing["screens_upserted"] == 4
        assert (ing.get("scope_validation") or {}).get("status") == "valid"

        screens = db.scalars(select(Screen).where(Screen.project_id == project.id)).all()
        screen_names = {s.name for s in screens}
        assert "Labeled navigation routes" not in screen_names
        assert {"ON_01A_Splash", "ON_06B_Onboarding Slide 1", "ON_06E_Onboarding Privacy", "ON_02G_Privacy Policy"} == screen_names

        # Nested INSTANCE Automation ID + direct element Automation ID both extracted accurately
        locators = db.scalars(select(Locator).where(Locator.project_id == project.id)).all()
        loc_values = {l.value for l in locators}
        assert "splash_img_logo" in loc_values
        assert "onboarding_btn_get_started" in loc_values

        # External navigation labels like "Swipe left" must NOT exist as application elements
        elements = db.scalars(select(Element).where(Element.project_id == project.id)).all()
        el_names = {e.name for e in elements}
        assert "Swipe left" not in el_names
        assert "First launch" not in el_names

        # Visual navigation routes resolved when sufficient evidence exists, flagged unresolved otherwise
        flows = db.scalars(select(NavFlow).where(NavFlow.project_id == project.id)).all()
        resolved_edges = [f for f in flows if f.from_screen_id is not None and f.to_screen_id is not None]
        unresolved_edges = [f for f in flows if f.to_screen_id is None]
        assert len(resolved_edges) >= 2  # Splash->Onboarding1 (bounds) + ON_06E->ON_02G (code/bounds)
        assert len(unresolved_edges) >= 1  # Remaining routes without matching screens stay unresolved

        # Screen preview resolves against the exact scoped snapshot!
        splash = next(s for s in screens if s.name == "ON_01A_Splash")
        prev = build_screen_preview(db, splash)
        assert prev["export_matched"] is True
        assert prev["snapshot_version_id"] == splash.figma_version_id


def test_multi_node_import_merges_screens_and_navigation_documentation(tmp_path: Path) -> None:
    """Import navigation-only node first, then import screens node -> routes auto-merge."""
    screens_only = {
        "name": "HP Sprocket App Redesign (1)",
        "version": "2430904903136522619",
        "_portal_scope_node_id": "40000059:20000",
        "document": {
            "id": "0:0",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "0:1",
                    "name": "Onboarding",
                    "type": "CANVAS",
                    "children": [
                        {
                            "id": "40000059:201",
                            "name": "ON_06E_Onboarding Privacy",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 24800, "y": 8700, "width": 390, "height": 844},
                            "children": [],
                        },
                        {
                            "id": "40000059:202",
                            "name": "ON_02G_Privacy Policy",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 24800, "y": 10300, "width": 390, "height": 844},
                            "children": [],
                        },
                    ],
                }
            ],
        },
    }
    screens_file = tmp_path / "screens_node.json"
    screens_file.write_text(json.dumps(screens_only), encoding="utf-8")

    with SessionLocal() as db:
        project = _make_project(db, "p3-multi")
        # Step 1: Import navigation-only P3 overlay
        ing1 = ingest_figma_export(
            db, project.id, project_slug=project.slug, path=P3_RAW_FIXTURE, seed_nav_flows=True
        )
        assert ing1["screens_upserted"] == 0
        flows_before = db.scalars(select(NavFlow).where(NavFlow.project_id == project.id)).all()
        assert len(flows_before) == 19
        assert all(f.to_screen_id is None for f in flows_before)

        # Step 2: Import actual screens node separately
        ing2 = ingest_figma_export(
            db, project.id, project_slug=project.slug, path=screens_file, seed_nav_flows=True
        )
        assert ing2["screens_upserted"] == 2
        merge_info = ing2.get("multi_node_merge") or {}
        assert merge_info.get("newly_resolved", 0) >= 1

        resolved = [
            f
            for f in db.scalars(select(NavFlow).where(NavFlow.project_id == project.id)).all()
            if f.from_screen_id is not None and f.to_screen_id is not None
        ]
        assert len(resolved) >= 1


def test_generation_blocked_for_legacy_doc_overlay_screen() -> None:
    """Even if an older DB already contains a 'Labeled navigation routes' Screen row, generation is blocked."""
    with SessionLocal() as db:
        project = _make_project(db, "p3-legacy-guard")
        db.add(
            Screen(
                project_id=project.id,
                screen_code="Labeled",
                figma_node_id="40000059:83346",
                name="Labeled navigation routes",
                fingerprint="{}",
            )
        )
        db.commit()

        res = generate_test_cases(db, project.id, dry_run=False)
        assert res.get("generation_blocked") is True
        assert res.get("block_reason") == "navigation_only_scope"
        assert res["inserted"] == 0


def test_figma_fetch_progress_endpoint_and_project_isolation() -> None:
    """GET /api/figma/fetch/progress reports real-time stage progress and isolates by project_id."""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.services.figma_client import get_fetch_progress, set_fetch_progress

    with SessionLocal() as db:
        p1 = _make_project(db, "prog-a")
        p2 = _make_project(db, "prog-b")
        p1_id, p2_id = p1.id, p2.id

    assert get_fetch_progress(p1_id)["status"] == "idle"
    set_fetch_progress(
        p1_id,
        status="running",
        stage="downloading",
        label="Downloading Figma file…",
        percent=35,
        file_key="Hrbjf7Nv9NdIg7jFIe8WDQ",
        bytes_received=524288,
    )

    client = TestClient(app)
    login = client.post("/api/auth/login", json={"email": "admin@test.local", "password": "test-admin-pass"})
    assert login.status_code == 200
    r1 = client.get(f"/api/figma/fetch/progress?project_id={p1_id}")
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["status"] == "running"
    assert b1["stage"] == "downloading"
    assert b1["percent"] == 35
    assert b1["bytes_received"] == 524288

    # Project B stays completely isolated (idle)
    r2 = client.get(f"/api/figma/fetch/progress?project_id={p2_id}")
    assert r2.status_code == 200
    assert r2.json()["status"] == "idle"

