"""Regression tests for standalone mobile screen scope, native reactions, visual supplements & cache reprocess."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from sqlalchemy import select

from app.database import Base, SessionLocal, engine, init_db
from app.models import Element, Locator, NavFlow, Project, Screen, TestCase
from app.services.figma_ingest import ingest_figma_export, reprocess_cached_figma
from app.services.figma_previews import build_screen_preview
from app.services.figma_readiness import build_figma_readiness_report
from app.services.navigation_completeness import build_nav_path_context, resolve_launch_path
from app.services.test_generator import generate_test_cases
from tests.test_helpers import ensure_test_admin


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()
    ensure_test_admin()


def _make_project(db, prefix: str) -> Project:
    slug = f"{prefix}-{uuid.uuid4().hex[:8]}"
    project = Project(name=f"{prefix} {slug}", slug=slug, figma_file_key="3OnNqC3qvlFjC5EsxB1rC6")
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def _standalone_page_fixture() -> dict:
    """Self-contained fixture mirroring standalone prototype screens + legacy boards + chrome noise."""
    return {
        "name": "Standalone Prototype File",
        "version": "9001",
        "_portal_scope_node_id": "2232:46605",
        "document": {
            "id": "0:0",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "2232:46605",
                    "name": "-> Main Flows",
                    "type": "CANVAS",
                    "flowStartingPoints": [{"nodeId": "400:1", "name": "First launch"}],
                    "children": [
                        # Noise / non-screen items that MUST be excluded from Screen inventory
                        {"id": "10:1", "name": "Navbar", "type": "INSTANCE", "absoluteBoundingBox": {"x": 0, "y": 0, "width": 375, "height": 80}, "children": []},
                        {"id": "10:2", "name": "Image1", "type": "FRAME", "absoluteBoundingBox": {"x": 0, "y": 100, "width": 266, "height": 222}, "children": []},
                        {"id": "10:3", "name": "HiFi Icon", "type": "INSTANCE", "absoluteBoundingBox": {"x": 0, "y": 400, "width": 32, "height": 32}, "children": []},
                        {"id": "10:4", "name": "Create", "type": "FRAME", "visible": False, "absoluteBoundingBox": {"x": 0, "y": 500, "width": 109, "height": 48}, "children": []},
                        {"id": "10:5", "name": ".", "type": "FRAME", "absoluteBoundingBox": {"x": 0, "y": 600, "width": 7750, "height": 400}, "children": [{"id": "10:6", "name": "Dev. assets", "type": "TEXT", "characters": "Dev. assets"}]},
                        # Giant legacy board on same page (outside standalone flow scope)
                        {
                            "id": "20:1",
                            "name": "[CR] Create",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 2000, "width": 4000, "height": 4000},
                            "children": [
                                {"id": "20:2", "name": "Section Header", "type": "FRAME", "absoluteBoundingBox": {"x": 0, "y": 2000, "width": 3900, "height": 400}, "children": []},
                                {"id": "20:3", "name": "CR_99A_Legacy Board Screen", "type": "FRAME", "absoluteBoundingBox": {"x": 100, "y": 2500, "width": 375, "height": 812}, "children": []},
                            ],
                        },
                        # Original separate navigation map (excluded)
                        {"id": "30:1", "name": "App — Navigation map", "type": "FRAME", "absoluteBoundingBox": {"x": 5000, "y": 0, "width": 2045, "height": 2500}, "children": []},
                        # Standalone mobile screen 1 (Splash — flowStartingPoint)
                        {
                            "id": "400:1",
                            "name": "ON_06A · Splash screen",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 10000, "y": 1000, "width": 255, "height": 552},
                            "interactions": [
                                {
                                    "trigger": {"type": "AFTER_TIMEOUT", "timeout": 0.9},
                                    "actions": [{"type": "NODE", "destinationId": "400:2", "navigation": "NAVIGATE"}],
                                }
                            ],
                            "children": [
                                {"id": "400:11", "name": "Brand Title", "type": "TEXT", "characters": "Sprocket"},
                            ],
                        },
                        # Standalone mobile screen 2 (Welcome — with DRAG reaction + nested Navbar INSTANCE preserved as element)
                        {
                            "id": "400:2",
                            "name": "ON_06B · Welcome",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 10400, "y": 1000, "width": 255, "height": 552},
                            "children": [
                                {
                                    "id": "400:21",
                                    "name": "Navbar",
                                    "type": "INSTANCE",
                                    "componentId": "99:1",
                                    "children": [
                                        {"id": "400:22", "name": "Nav Home Tab", "type": "TEXT", "characters": "Home"},
                                    ],
                                },
                                {
                                    "id": "400:23",
                                    "name": "Prototype · Swipe left · Next page",
                                    "type": "RECTANGLE",
                                    "interactions": [
                                        {
                                            "trigger": {"type": "DRAG"},
                                            "actions": [
                                                {
                                                    "type": "NODE",
                                                    "destinationId": "400:3",
                                                    "navigation": "NAVIGATE",
                                                    "transition": {"type": "PUSH", "direction": "LEFT", "duration": 0.25},
                                                }
                                            ],
                                        }
                                    ],
                                },
                            ],
                        },
                        # Standalone mobile screen 3 (Login)
                        {
                            "id": "400:3",
                            "name": "ON_03C · Log In with Email",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 10800, "y": 1000, "width": 255, "height": 552},
                            "children": [
                                {"id": "400:31", "name": "Email Input", "type": "FRAME", "children": [{"id": "400:32", "name": "Label", "type": "TEXT", "characters": "Email"}]},
                            ],
                        },
                        # Standalone mobile screen 4 (Logged-in Home — covered by companion visual overlay when native reaction missing)
                        {
                            "id": "400:4",
                            "name": "CR_01A · Home · Logged in",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 11200, "y": 1000, "width": 255, "height": 646},
                            "children": [
                                {"id": "400:41", "name": "Create Heading", "type": "TEXT", "characters": "Create"},
                            ],
                        },
                        # Companion visual navigation overlay covering the 4 standalone screens
                        {
                            "id": "500:1",
                            "name": "Standalone screens · Navigation routes",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 9950, "y": 950, "width": 1600, "height": 800},
                            "children": [
                                # Supplementary visual route: ON_03C -> CR_01A (missing from native prototype)
                                {
                                    "id": "500:10",
                                    "name": "ON_03C → CR_01A · Submit login",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 11060, "y": 1200, "width": 135, "height": 18},
                                    "children": [
                                        {"id": "500:11", "name": "Vector", "type": "VECTOR", "absoluteBoundingBox": {"x": 11065, "y": 1209, "width": 125, "height": 0}},
                                        {"id": "500:12", "name": "Vector", "type": "VECTOR", "absoluteBoundingBox": {"x": 11180, "y": 1205, "width": 10, "height": 8}},
                                    ],
                                },
                                {
                                    "id": "500:13",
                                    "name": "Submit login",
                                    "type": "TEXT",
                                    "characters": "Submit login",
                                    "absoluteBoundingBox": {"x": 11090, "y": 1180, "width": 80, "height": 16},
                                },
                            ],
                        },
                    ],
                }
            ],
        },
    }


def test_standalone_prototype_scope_excludes_legacy_boards_chrome_and_extracts_reactions(tmp_path: Path) -> None:
    snap = tmp_path / "standalone_page.json"
    snap.write_text(json.dumps(_standalone_page_fixture()), encoding="utf-8")

    with SessionLocal() as db:
        project = _make_project(db, "standalone")
        ing = ingest_figma_export(db, project.id, project_slug=project.slug, path=snap, seed_nav_flows=True)
        assert ing["screens_upserted"] == 4

        screens = list(db.scalars(select(Screen).where(Screen.project_id == project.id)).all())
        names = {s.name for s in screens}
        assert names == {
            "ON_06A · Splash screen",
            "ON_06B · Welcome",
            "ON_03C · Log In with Email",
            "CR_01A · Home · Logged in",
        }
        # Non-screen chrome & legacy boards must NOT appear in screens
        assert "Navbar" not in names
        assert "Image1" not in names
        assert "CR_99A_Legacy Board Screen" not in names

        # Reusable Navbar element inside ON_06B IS preserved as an element of its owning screen
        welcome = next(s for s in screens if s.name == "ON_06B · Welcome")
        welcome_els = list(db.scalars(select(Element).where(Element.project_id == project.id, Element.screen_id == welcome.id)).all())
        assert any(e.name == "Nav Home Tab" for e in welcome_els)

        # Native reactions + supplementary visual route + flow_starting_point all resolved
        flows = list(db.scalars(select(NavFlow).where(NavFlow.project_id == project.id)).all())
        resolved_edges = [f for f in flows if f.from_screen_id is not None and f.to_screen_id is not None]
        evidences = {json.loads(f.steps_json or "{}").get("evidence") for f in resolved_edges}
        assert "figma_reaction" in evidences
        assert "visual_navigation_route" in evidences  # ON_03C -> CR_01A supplemented!

        # Launch screen & complete launch-to-target path auto-resolved from Figma flowStartingPoints + visual supplement
        ctx = build_nav_path_context(db, project.id)
        launch = ctx.get("entry")
        assert launch is not None
        assert launch["source"] == "figma_flow_starting_point"
        splash = next(s for s in screens if s.name == "ON_06A · Splash screen")
        assert launch["screen_id"] == splash.id
        home_logged_in = next(s for s in screens if s.name == "CR_01A · Home · Logged in")
        full_path = resolve_launch_path(ctx, home_logged_in.id)
        assert full_path is not None and len(full_path) == 3  # Splash -> Welcome -> Login -> Logged-in Home

        # Screen preview matches exact imported snapshot for every screen
        for sc in screens:
            prev = build_screen_preview(db, sc)
            assert prev["export_matched"] is True
            assert prev["snapshot_version_id"] == sc.figma_version_id

        # Readiness: manual generation allowed without Automation IDs; automation blocked
        ready = build_figma_readiness_report(db, project.id)
        assert ready["manual_generation_ready"] is True
        assert ready["automation_ready"] is False

        # Test generation emits comprehensive UI + navigation/functional/additional candidates
        gen = generate_test_cases(db, project.id, dry_run=True)
        assert gen.get("generation_blocked") is not True
        cats = {c.get("category") for c in gen.get("candidates") or []}
        assert {"ui", "navigation", "functional", "additional"} <= cats


def test_reprocess_cached_flags_invalid_screens_and_cases_without_deleting_approved(tmp_path: Path) -> None:
    snap = tmp_path / "cached_standalone.json"
    snap.write_text(json.dumps(_standalone_page_fixture()), encoding="utf-8")

    with SessionLocal() as db:
        project = _make_project(db, "reproc-flag")
        # Seed an old invalid Navbar screen + an approved test case linked to it
        bad_screen = Screen(
            project_id=project.id,
            screen_code="Navbar",
            figma_node_id="10:1",
            name="Navbar",
            fingerprint="{}",
        )
        db.add(bad_screen)
        db.flush()
        approved_case = TestCase(
            project_id=project.id,
            screen_id=bad_screen.id,
            case_id="AUTO-UI-9001",
            title="Legacy Navbar UI Check",
            module="Unclassified",
            approval_status="approved",
            scope="in_scope",
        )
        db.add(approved_case)
        db.commit()

        res = reprocess_cached_figma(db, project.id, project_slug=project.slug, path=snap, seed_nav_flows=True)
        assert res["live_figma_calls"] == 0
        assert res["reprocessed_from_cache"] is True
        assert res["flagged_invalid_screen_count"] == 1
        assert res["flagged_affected_case_count"] == 1

        # Approved test case is preserved (NOT deleted) and flagged needs_revalidation
        db.refresh(approved_case)
        db.refresh(bad_screen)
        assert approved_case.approval_status == "approved"
        assert approved_case.scope == "needs_revalidation"
        assert json.loads(bad_screen.fingerprint or "{}").get("needs_revalidation") is True


def test_nested_component_automation_id_annotations_extracted(tmp_path: Path) -> None:
    payload = {
        "name": "Nested Annotations",
        "version": "1",
        "document": {
            "id": "0:0",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "0:1",
                    "name": "Auth",
                    "type": "CANVAS",
                    "children": [
                        {
                            "id": "700:1",
                            "name": "ON_03C · Log In",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 390, "height": 844},
                            "children": [
                                {
                                    "id": "700:2",
                                    "name": "Submit Instance",
                                    "type": "INSTANCE",
                                    "componentId": "88:1",
                                    "componentProperties": {
                                        "devNote": {"type": "TEXT", "value": "Automation ID: auth_login_btn_submit"}
                                    },
                                    "children": [],
                                }
                            ],
                        }
                    ],
                }
            ],
        },
    }
    snap = tmp_path / "nested_ann.json"
    snap.write_text(json.dumps(payload), encoding="utf-8")

    with SessionLocal() as db:
        project = _make_project(db, "nested-ann")
        ingest_figma_export(db, project.id, project_slug=project.slug, path=snap, seed_nav_flows=True)
        locs = list(db.scalars(select(Locator).where(Locator.project_id == project.id)).all())
        assert any(l.value == "auth_login_btn_submit" for l in locs)
