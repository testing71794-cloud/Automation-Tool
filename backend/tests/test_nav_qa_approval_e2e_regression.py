"""End-to-end regression tests for navigation resolution, QA clarifications, NAV-PATH/TC-SEQ & manual approval."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from sqlalchemy import select

from app.database import Base, SessionLocal, engine, init_db
from app.models import NavFlow, Project, QAClarification, Screen, TestCase
from app.services.figma_ingest import ingest_figma_export
from app.services.figma_readiness import build_figma_readiness_report
from app.services.navigation_completeness import (
    STATUS_BLOCKED,
    STATUS_COMPLETE,
    action_options,
    apply_nav_path_rule,
    build_nav_path_context,
    resolve_launch_path,
)
from app.services.qa_clarifications import answer_clarification
from app.services.test_case_sequence import apply_sequence_rule
from app.services.test_generator import approve_test_cases, generate_test_cases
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


def _poc_navigation_fixture() -> dict:
    """Fixture covering Splash auto-timeout, forward/reverse swipes, Get Started, Login, conditional failure & unreachable screen."""
    return {
        "name": "POC Nav E2E",
        "version": "1",
        "_portal_scope_node_id": "2232:46605",
        "document": {
            "id": "0:0",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "2232:46605",
                    "name": "Main Flows",
                    "type": "CANVAS",
                    "flowStartingPoints": [{"nodeId": "10:1", "name": "First launch"}],
                    "children": [
                        {
                            "id": "10:1",
                            "name": "ON_06A · Splash screen",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 255, "height": 552},
                            "interactions": [
                                {
                                    "trigger": {"type": "AFTER_TIMEOUT", "timeout": 0.9},
                                    "actions": [{"type": "NODE", "destinationId": "10:2", "navigation": "NAVIGATE"}],
                                }
                            ],
                            "children": [{"id": "10:11", "name": "Splash Logo", "type": "TEXT", "characters": "App"}],
                        },
                        {
                            "id": "10:2",
                            "name": "ON_06B · Welcome",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 400, "y": 0, "width": 255, "height": 552},
                            "children": [
                                {"id": "10:21", "name": "Welcome Heading", "type": "TEXT", "characters": "Welcome"},
                                {
                                    "id": "10:22",
                                    "name": "Prototype · Swipe left · Next page",
                                    "type": "RECTANGLE",
                                    "interactions": [
                                        {
                                            "trigger": {"type": "DRAG"},
                                            "actions": [
                                                {
                                                    "type": "NODE",
                                                    "destinationId": "10:3",
                                                    "navigation": "NAVIGATE",
                                                    "transition": {"type": "PUSH", "direction": "LEFT", "duration": 0.25},
                                                }
                                            ],
                                        }
                                    ],
                                },
                            ],
                        },
                        {
                            "id": "10:3",
                            "name": "ON_06E · Unleash",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 800, "y": 0, "width": 255, "height": 552},
                            "children": [
                                {"id": "10:31", "name": "CTA Label", "type": "TEXT", "characters": "Get Started!"},
                                {
                                    "id": "10:32",
                                    "name": "Prototype · Swipe right · Previous page",
                                    "type": "RECTANGLE",
                                    "interactions": [
                                        {
                                            "trigger": {"type": "DRAG"},
                                            "actions": [
                                                {
                                                    "type": "NODE",
                                                    "destinationId": "10:2",
                                                    "navigation": "NAVIGATE",
                                                    "transition": {"type": "PUSH", "direction": "RIGHT", "duration": 0.25},
                                                }
                                            ],
                                        }
                                    ],
                                },
                                {
                                    "id": "10:33",
                                    "name": "Prototype · Get Started!",
                                    "type": "RECTANGLE",
                                    "interactions": [
                                        {
                                            "trigger": {"type": "ON_CLICK"},
                                            "actions": [{"type": "NODE", "destinationId": "10:4", "navigation": "NAVIGATE"}],
                                        }
                                    ],
                                },
                                {
                                    "id": "10:34",
                                    "name": "Prototype · Privacy Policy",
                                    "type": "RECTANGLE",
                                    "interactions": [
                                        {
                                            "trigger": {"type": "ON_CLICK"},
                                            "actions": [{"type": "NODE", "destinationId": "10:6", "navigation": "NAVIGATE"}],
                                        }
                                    ],
                                },
                            ],
                        },
                        {
                            "id": "10:4",
                            "name": "ON_03C · Log In with Email",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 400, "y": 700, "width": 255, "height": 552},
                            "children": [
                                {"id": "10:41", "name": "Email Field", "type": "TEXT", "characters": "Email"},
                                {
                                    "id": "10:42",
                                    "name": "Prototype · Log In · Show invalid credentials",
                                    "type": "RECTANGLE",
                                    "interactions": [
                                        {
                                            "trigger": {"type": "ON_CLICK"},
                                            "actions": [{"type": "NODE", "destinationId": "10:5", "navigation": "NAVIGATE"}],
                                        }
                                    ],
                                },
                            ],
                        },
                        {
                            "id": "10:5",
                            "name": "ON_05F · Log In · Invalid credentials",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 800, "y": 700, "width": 255, "height": 552},
                            "children": [
                                {"id": "10:51", "name": "Error Message", "type": "TEXT", "characters": "Invalid credentials"},
                            ],
                        },
                        {
                            "id": "10:6",
                            "name": "ON_02G · Privacy Policy",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 1200, "y": 0, "width": 255, "height": 552},
                            "children": [
                                {"id": "10:61", "name": "Policy Text", "type": "TEXT", "characters": "Privacy Policy"},
                            ],
                        },
                        {
                            "id": "10:7",
                            "name": "CR_01A · Home · Logged in",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 1200, "y": 700, "width": 255, "height": 646},
                            "children": [
                                {"id": "10:71", "name": "Home Title", "type": "TEXT", "characters": "Home"},
                            ],
                        },
                        # Visual navigation overlay covering all 7 screens (visual arrow supplements conditional login -> Home)
                        {
                            "id": "20:1",
                            "name": "Standalone screens · Navigation routes",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": -20, "y": -20, "width": 1600, "height": 1500},
                            "children": [
                                {
                                    "id": "20:2",
                                    "name": "ON_03C → CR_01A · Valid login",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 660, "y": 950, "width": 530, "height": 18},
                                    "children": [
                                        {"id": "20:3", "name": "Vector", "type": "VECTOR", "absoluteBoundingBox": {"x": 665, "y": 959, "width": 520, "height": 0}},
                                        {"id": "20:4", "name": "Vector", "type": "VECTOR", "absoluteBoundingBox": {"x": 1175, "y": 955, "width": 10, "height": 8}},
                                    ],
                                },
                                {
                                    "id": "20:5",
                                    "name": "Valid login",
                                    "type": "TEXT",
                                    "characters": "Valid login",
                                    "absoluteBoundingBox": {"x": 900, "y": 930, "width": 80, "height": 16},
                                },
                            ],
                        },
                    ],
                }
            ],
        },
    }


def test_end_to_end_nav_resolution_splash_swipes_manual_approval_and_no_splash_swipe_option(tmp_path: Path) -> None:
    snap = tmp_path / "poc_nav.json"
    snap.write_text(json.dumps(_poc_navigation_fixture()), encoding="utf-8")

    with SessionLocal() as db:
        project = _make_project(db, "e2e-nav")
        ing = ingest_figma_export(db, project.id, project_slug=project.slug, path=snap, seed_nav_flows=True)
        assert ing["screens_upserted"] == 7

        screens = {s.screen_code: s for s in db.scalars(select(Screen).where(Screen.project_id == project.id)).all()}
        ctx = build_nav_path_context(db, project.id)
        assert ctx["entry"]["screen_id"] == screens["ON_06A"].id
        assert ctx["entry"]["source"] == "figma_flow_starting_point"

        # Splash must NEVER get swipe options in QA clarification action_options
        splash_opts = action_options(ctx, [screens["ON_06A"].id])
        assert any(o.get("trigger_type") == "AFTER_TIMEOUT" for o in splash_opts)
        assert not any(o.get("swipe_direction") for o in splash_opts)

        # Complete launch-to-target paths for both native failure (ON_05F) and visual-supplemented login success (CR_01A)
        path_fail = resolve_launch_path(ctx, screens["ON_05F"].id)
        assert path_fail is not None and len(path_fail) == 4  # Splash -> Welcome -> Unleash -> Login -> Invalid Creds
        path_home = resolve_launch_path(ctx, screens["CR_01A"].id)
        assert path_home is not None and len(path_home) == 4  # Splash -> Welcome -> Unleash -> Login -> Home (visual)

        # Generate cases, apply NAV-PATH-001 & TC-SEQ-001, approve all eligible manual cases with 0 Automation IDs
        gen = generate_test_cases(db, project.id, dry_run=False)
        assert gen["inserted"] > 0

        nav_res = apply_nav_path_rule(db, project.id, correct=True, create_clarifications=True)
        assert nav_res["after"][STATUS_COMPLETE] == gen["inserted"]
        assert nav_res["after"][STATUS_BLOCKED] == 0

        seq_res = apply_sequence_rule(db, project.id, correct=True, create_clarifications=False)
        assert seq_res["after"]["complete"] == gen["inserted"]
        assert seq_res["failing_by_gap"] == {}

        # Approve All: UI + Navigation + evidence-backed Functional cases approve WITHOUT Automation IDs;
        # speculative Additional drafts stay blocked by GEN-EVIDENCE-001.
        app_res = approve_test_cases(db, project.id, approve_all_drafts=True, status="approved", user_email="qa@test.local")
        assert app_res["updated"] >= 21  # 7 UI + 7 Navigation + 6..7 evidence-backed Functional
        assert all(r.get("rule") == "GEN-EVIDENCE-001" for r in app_res["nav_path_rejected"])

        # Automation readiness stays strictly False with 0 locators
        ready = build_figma_readiness_report(db, project.id)
        assert ready["manual_generation_ready"] is True
        assert ready["automation_ready"] is False


def test_qa_auto_resolves_edge_action_and_prevents_duplicate_clarifications(tmp_path: Path) -> None:
    snap = tmp_path / "poc_qa.json"
    snap.write_text(json.dumps(_poc_navigation_fixture()), encoding="utf-8")

    with SessionLocal() as db:
        project = _make_project(db, "e2e-qa")
        ingest_figma_export(db, project.id, project_slug=project.slug, path=snap, seed_nav_flows=True)
        # Find the DRAG edge (ON_06B -> ON_06E) and seed a stale open nav-path:edge-action clarification
        drag_flow = next(
            f
            for f in db.scalars(select(NavFlow).where(NavFlow.project_id == project.id)).all()
            if (json.loads(f.steps_json or "{}").get("trigger") or {}).get("type") == "DRAG"
        )
        stale_q = QAClarification(
            project_id=project.id,
            question_key=f"nav-path:edge-action:{drag_flow.id}",
            screen_id=drag_flow.from_screen_id,
            category="navigation",
            question="Old edge action question",
            status="open",
        )
        db.add(stale_q)
        db.commit()

        generate_test_cases(db, project.id, dry_run=False)
        apply_nav_path_rule(db, project.id, correct=True, create_clarifications=True)
        db.refresh(stale_q)
        assert stale_q.status == "approved"
        assert "Swipe" in (stale_q.answer or "")

        # Running apply_nav_path_rule again must NOT create duplicate clarifications
        count_before = len(db.scalars(select(QAClarification).where(QAClarification.project_id == project.id)).all())
        apply_nav_path_rule(db, project.id, correct=True, create_clarifications=True)
        count_after = len(db.scalars(select(QAClarification).where(QAClarification.project_id == project.id)).all())
        assert count_after == count_before
