"""Global portal rules: platform applicability, canonical mapping, QA eligibility."""
from __future__ import annotations

import json

from app.database import Base, SessionLocal, engine, init_db
from app.models import QAClarification, Screen, TestCase
from app.services.navigation_completeness import (
    STATUS_BLOCKED,
    STATUS_NOT_APPLICABLE,
    apply_nav_path_rule,
    build_nav_path_context,
    validate_case,
)
from app.services.portal_platform import evaluate_case_platform_applicability
from app.services.projects import create_project
from app.services.qa_clarification_eligibility import clarification_eligible_for_gap
from app.services.test_case_canonical import reconcile_case_canonical_mapping


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url)
    Base.metadata.drop_all(bind=engine)
    init_db()


def test_ios_screen_not_applicable_on_android_nav_validation() -> None:
    with SessionLocal() as db:
        proj = create_project(db, name="PlatScopeProj")
        ios = Screen(project_id=proj.id, screen_code="ON_04A", figma_node_id="9:1", name="Sign Up Options (iOS)")
        shared = Screen(project_id=proj.id, screen_code="ON_02A", figma_node_id="9:2", name="Splash")
        db.add_all([ios, shared])
        db.flush()
        tc = TestCase(
            project_id=proj.id,
            case_id="AUTO-UI-0099",
            screen_id=ios.id,
            title="Verify Sign Up Options",
            steps="1. Launch",
            expected_result="OK",
        )
        db.add(tc)
        db.commit()

        app = evaluate_case_platform_applicability(tc, ios, platform="android")
        assert app["status"] == "not_applicable"

        ctx = build_nav_path_context(db, proj.id, platform="android")
        v = validate_case(ctx, tc)
        assert v["status"] == STATUS_NOT_APPLICABLE


def test_canonical_mapping_resolves_missing_screen_id_from_figma_reference() -> None:
    with SessionLocal() as db:
        proj = create_project(db, name="CanonMapProj")
        sc = Screen(project_id=proj.id, screen_code="ON_02B", figma_node_id="12:34", name="Sign Up")
        db.add(sc)
        db.flush()
        tc = TestCase(
            project_id=proj.id,
            case_id="AUTO-UI-0100",
            screen_id=None,
            figma_reference="12:34",
            title="Legacy row",
            steps="1. Launch",
            expected_result="OK",
        )
        db.add(tc)
        db.commit()

        out = reconcile_case_canonical_mapping(db, proj.id, tc, platform="android", persist=True)
        assert out["screen_id"] == sc.id
        td = json.loads(tc.test_data or "{}")
        assert td["metadata"]["canonical_mapping"]["figma_node_id"] == "12:34"


def test_qa_not_created_for_resolvable_target_screen_gap() -> None:
    with SessionLocal() as db:
        proj = create_project(db, name="QAEligProj")
        sc = Screen(project_id=proj.id, screen_code="ON_03A", figma_node_id="3:3", name="Home")
        db.add(sc)
        db.flush()
        tc = TestCase(
            project_id=proj.id,
            case_id="AUTO-UI-0101",
            screen_id=None,
            figma_reference="ON_03A",
            title="Home UI",
            steps="1. Launch",
            expected_result="OK",
        )
        db.add(tc)
        db.commit()
        ctx = build_nav_path_context(db, proj.id, platform="android")
        gap = {"gap": "target_screen", "key": f"nav-path:target-screen:{tc.case_id}"}
        ok, reason = clarification_eligible_for_gap(db, ctx, gap, tc, platform="android")
        assert ok is False
        assert reason == "canonical_screen_resolved"


def test_android_screen_scope_not_widened_by_design_notes() -> None:
    with SessionLocal() as db:
        proj = create_project(db, name="ScopeNotesProj")
        sc = Screen(
            project_id=proj.id,
            screen_code="ON_02B",
            figma_node_id="2:2",
            name="ON_02B_Sign Up Options (Android)",
            design_notes="Functionally identical to the iOS with the exception of no Continue with Apple.",
        )
        db.add(sc)
        db.commit()
        from app.services.portal_platform import screen_platform_scope

        assert screen_platform_scope(sc) == {"android"}


def test_apply_nav_path_marks_platform_na_without_qa_blockers() -> None:
    with SessionLocal() as db:
        proj = create_project(db, name="ApplyNAProj")
        ios = Screen(project_id=proj.id, screen_code="ON_06E", figma_node_id="6:6", name="Widget (iOS)")
        db.add(ios)
        db.flush()
        tc = TestCase(
            project_id=proj.id,
            case_id="AUTO-UI-0102",
            screen_id=ios.id,
            title="iOS widget",
            approval_status="draft",
            steps="1. Launch",
            expected_result="OK",
        )
        db.add(tc)
        db.commit()

        res = apply_nav_path_rule(db, proj.id, platform="android", correct=True, create_clarifications=True)
        assert res["after"][STATUS_NOT_APPLICABLE] == 1
        assert res["after"][STATUS_BLOCKED] == 0
        db.refresh(tc)
        assert tc.android_status == "not_applicable"