"""Master Spec: convert-selected inventory → cases (portal_test.db only)."""
from __future__ import annotations

import json
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import Element, NavFlow, Project, Screen, TestCase
from app.services.test_coverage_inventory import build_coverage_inventory, resolve_launch_journey
from app.services.test_generator import generate_test_cases
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _seed_chain(project_id: int) -> int:
    tag = uuid.uuid4().hex[:8]
    sp_code, on_code, hm_code = f"SP_01_{tag}", f"ON_01_{tag}", f"HM_01_{tag}"
    flow_mid_key, flow_home_key = f"dfd.launch.home.{tag}", f"dfd.mid.home.{tag}"
    with SessionLocal() as db:
        launch = Screen(
            project_id=project_id,
            screen_code=sp_code,
            figma_node_id=f"n-sp-{tag}",
            name="Splash",
        )
        mid = Screen(
            project_id=project_id,
            screen_code=on_code,
            figma_node_id=f"n-on-{tag}",
            name="Onboarding",
        )
        target = Screen(
            project_id=project_id,
            screen_code=hm_code,
            figma_node_id=f"n-hm-{tag}",
            name="Home",
        )
        db.add_all([launch, mid, target])
        db.flush()
        db.add(
            NavFlow(
                project_id=project_id,
                flow_key=flow_mid_key,
                from_screen_id=launch.id,
                to_screen_id=mid.id,
                steps_json='{"action":"Continue"}',
            )
        )
        db.add(
            NavFlow(
                project_id=project_id,
                flow_key=flow_home_key,
                from_screen_id=mid.id,
                to_screen_id=target.id,
                steps_json=json.dumps({"path": [sp_code, on_code, hm_code]}),
            )
        )
        db.add(
            Element(
                project_id=project_id,
                screen_id=target.id,
                element_key="btn_create",
                name="Create Tab",
                type="button",
            )
        )
        db.commit()
        return int(target.id)


def _project_id() -> int:
    with SessionLocal() as db:
        row = db.scalar(select(Project).where(Project.is_active.is_(True))) or db.scalar(select(Project))
        assert row is not None
        return int(row.id)


def test_inventory_uses_graph_not_invented_edges() -> None:
    pid = _project_id()
    target_id = _seed_chain(pid)
    with SessionLocal() as db:
        screen = db.get(Screen, target_id)
        assert screen is not None
        flows = list(db.scalars(select(NavFlow).where(NavFlow.project_id == pid)).all())
        by_id = {int(s.id): s for s in db.scalars(select(Screen).where(Screen.project_id == pid)).all()}
        _human, structured, _ = resolve_launch_journey(screen, flows, by_id)
        sources = {s.get("source", "") for s in structured}
        assert any("nav_flow" in s for s in sources)
        assert not any("invented" in s for s in sources)
        inv = build_coverage_inventory(db, pid, screen_ids=[target_id])
        assert any(i["item_id"] == f"navigation:{target_id}:journey" for i in inv["items"])


def test_convert_selected_dry_run_and_mapping() -> None:
    pid = _project_id()
    target_id = _seed_chain(pid)
    client = TestClient(create_app())
    login_test_client(client)

    before = client.get("/api/test-cases").json()
    count_before = len(before) if isinstance(before, list) else before.get("total", 0)

    dry = client.post(
        "/api/test-cases/generate",
        json={"dry_run": True, "screen_ids": [target_id], "categories": ["navigation", "functional", "ui"]},
    )
    assert dry.status_code == 200, dry.text
    payload = dry.json()
    assert payload["dry_run"] is True
    assert payload["inserted"] == 0
    assert payload["candidate_count"] >= 2
    cats = {c["category"] for c in payload["candidates"]}
    assert "navigation" in cats
    assert "functional" in cats
    assert payload["coverage_report"]["metrics"]["navigation"]["total"] >= 1
    nav_case = next(c for c in payload["candidates"] if c["category"] == "navigation")
    assert nav_case["navigation_steps"][0].lower().startswith("initialize clean app state")
    assert nav_case["navigation_steps"][1].lower().startswith("launch")
    assert not any("rate app" in step.lower() or "home shell" in step.lower() for step in nav_case["navigation_steps"])
    assert any("SP_01" in step or "Continue" in step or "HM_01" in step for step in nav_case["navigation_steps"])

    with SessionLocal() as db:
        total = db.scalar(select(func.count()).select_from(TestCase).where(TestCase.project_id == pid)) or 0
    assert total == count_before or total == (count_before if isinstance(count_before, int) else 0)


def test_fix_gaps_only_after_partial_insert() -> None:
    pid = _project_id()
    target_id = _seed_chain(pid)
    with SessionLocal() as db:
        first = generate_test_cases(
            db,
            pid,
            dry_run=False,
            screen_ids=[target_id],
            categories=["functional"],
            limit=5,
        )
        assert first["inserted"] >= 1

        gaps = generate_test_cases(
            db,
            pid,
            dry_run=False,
            screen_ids=[target_id],
            fix_gaps_only=True,
            categories=["navigation", "functional", "ui"],
            limit=10,
        )
        assert gaps["inserted"] >= 1
        gap_cats = {c["category"] for c in gaps["candidates"]}
        assert "functional" not in gap_cats or gaps["skipped_gaps_already_covered"] >= 1
        assert "navigation" in gap_cats or any(
            c["category"] == "navigation" for c in gaps.get("candidates", [])
        )