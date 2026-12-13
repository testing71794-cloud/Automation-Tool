"""Incremental test case generation — dedupe, preview, and unchanged-source idempotency."""
from __future__ import annotations

import json

from sqlalchemy import select

from app.database import Base, SessionLocal, engine, init_db
from app.models import Element, NavFlow, Screen, TestCase
from app.services.projects import create_project
from app.services.test_generator import generate_test_cases


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _seed_screen(db, pid: int, code: str, name: str) -> Screen:
    sc = Screen(project_id=pid, name=name, screen_code=code, figma_node_id=f"node-{code}")
    db.add(sc)
    db.flush()
    db.add(
        Element(
            project_id=pid,
            screen_id=sc.id,
            element_key=f"tid:{code.lower()}_btn",
            name=f"tid:{code.lower()}_btn",
            type="button",
        )
    )
    return sc


def test_unchanged_source_second_dry_run_zero_new_candidates() -> None:
    with SessionLocal() as db:
        proj = create_project(db, name="Incremental TC Project")
        pid = proj.id
        _seed_screen(db, pid, "ON_01A", "Splash")
        db.commit()

        first = generate_test_cases(db, pid, dry_run=False)
        assert first["inserted"] >= 1
        n1 = first["existing_case_count"]
        assert n1 >= 1

        second = generate_test_cases(db, pid, dry_run=True)
        assert second["candidate_count"] == 0
        prev = second["generation_preview"]
        assert prev["existing_active"] >= n1
        assert prev["duplicate_candidates_excluded"] >= 0


def test_superseded_case_does_not_block_fresh_generation() -> None:
    with SessionLocal() as db:
        proj = create_project(db, name="Superseded Row Project")
        pid = proj.id
        sc = _seed_screen(db, pid, "ON_02A", "Home")
        row = TestCase(
            project_id=pid,
            case_id="AUTO-UI-0001",
            screen_id=sc.id,
            title="Verify ui presentation on Home",
            approval_status="approved",
            automation_readiness="superseded|consolidated",
            test_data=json.dumps({"category": "ui", "inventory_item_id": f"ui:{sc.id}:android"}),
            steps="1. Launch",
            expected_result="OK",
        )
        db.add(row)
        db.commit()

        preview = generate_test_cases(db, pid, dry_run=True)
        assert preview["generation_preview"]["existing_historical"] == 1
        assert preview["generation_preview"]["existing_active"] == 0
        assert preview["candidate_count"] >= 1