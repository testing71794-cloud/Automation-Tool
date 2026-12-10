"""MASTER Dec-8 batch1: Automation ID annotations, screen naming, scope, readiness."""
from __future__ import annotations

import uuid

from sqlalchemy import select

from app.database import Base, SessionLocal, engine, init_db
from app.models import Project, Screen
from app.services.figma_api_parse import (
    extract_automation_id_from_text,
    normalize_figma_rest_file,
)
from app.services.figma_readiness import build_figma_readiness_report
from app.services.project_scope import SCOPE_PRESETS, preview_scope, save_scope_config
from app.services.screen_naming import classify_screen_name
from tests.test_helpers import ensure_test_admin


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()
    ensure_test_admin()


def test_extract_automation_id_agreed_format() -> None:
    aid, src = extract_automation_id_from_text("Automation ID: auth_login_btn_submit")
    assert aid == "auth_login_btn_submit"
    assert src and "Automation ID" in src
    aid2, _ = extract_automation_id_from_text("tid:something")
    assert aid2 is None
    aid3, _ = extract_automation_id_from_text("Automation ID: 12:345")
    assert aid3 is None


def test_normalize_parses_dev_mode_annotations() -> None:
    payload = {
        "name": "Sense POC",
        "version": "1",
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
                            "id": "10:1",
                            "name": "ON_02C_Sign Up with Email",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 390, "height": 844},
                            "children": [
                                {
                                    "id": "10:2",
                                    "name": "Submit",
                                    "type": "FRAME",
                                    "visible": True,
                                    "annotations": [
                                        {"label": "Automation ID: auth_signup_btn_submit"}
                                    ],
                                    "reactions": [
                                        {
                                            "trigger": {"type": "ON_CLICK"},
                                            "actions": [
                                                {
                                                    "type": "NODE",
                                                    "destinationId": "10:9",
                                                    "navigation": "NAVIGATE",
                                                }
                                            ],
                                        }
                                    ],
                                },
                                {
                                    "id": "10:3",
                                    "name": "Nested Instance",
                                    "type": "INSTANCE",
                                    "componentId": "99:1",
                                    "visible": True,
                                    "children": [],
                                },
                            ],
                        },
                        {
                            "id": "10:9",
                            "name": "MS_07A_Home",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 500, "y": 0, "width": 390, "height": 844},
                            "children": [
                                {
                                    "id": "10:10",
                                    "name": "tid:home_tab_create",
                                    "type": "FRAME",
                                    "visible": True,
                                }
                            ],
                        },
                    ],
                },
                {
                    "id": "0:2",
                    "name": "Create",
                    "type": "CANVAS",
                    "children": [
                        {
                            "id": "20:1",
                            "name": "CR_02A_Quick Print",
                            "type": "FRAME",
                            "children": [],
                        }
                    ],
                },
            ],
        },
    }
    normalized = normalize_figma_rest_file(payload, file_key="SenseTestKey")
    screens = normalized["analysis"]["screens"]
    assert len(screens) == 3  # multi-page import

    signup = next(s for s in screens if "Sign Up" in (s.get("name") or ""))
    assert signup["displayName"] == "02C_Sign Up with Email"
    assert signup["functionalModule"] == "Sign Up"
    assert signup["pageName"] == "Onboarding"
    assert signup["originalName"] == "ON_02C_Sign Up with Email"

    comps = signup["components"]
    submit = next(c for c in comps if c.get("automationId") == "auth_signup_btn_submit")
    assert submit["locatorId"] == "auth_signup_btn_submit"
    assert submit["locatorSource"] == "automation_id_annotation"
    assert "Automation ID" in (submit.get("sourceAnnotation") or "")

    home = next(s for s in screens if "Home" in (s.get("name") or ""))
    home_btn = next(c for c in home["components"] if c.get("locatorId"))
    assert home_btn["locatorId"].startswith("tid:")


def test_classify_screen_name_sense_example() -> None:
    naming = classify_screen_name("ON_02C_Sign Up with Email", page_name="Onboarding")
    assert naming["display_name"] == "02C_Sign Up with Email"
    assert naming["functional_module"] == "Sign Up"
    assert naming["original_name"] == "ON_02C_Sign Up with Email"
    assert naming["functional_module"] != "Onboarding"


def test_sense_poc_scope_and_readiness_report() -> None:
    slug = f"scope-dec8-{uuid.uuid4().hex[:8]}"
    with SessionLocal() as db:
        project = Project(name=f"Scope {slug}", slug=slug, description="master-dec8")
        db.add(project)
        db.commit()
        db.refresh(project)
        pid = project.id
        for code, name in [
            ("ON_02C", "ON_02C_Sign Up with Email"),
            ("MS_07A", "MS_07A_Home"),
            ("CR_02A", "CR_02A_Quick Print"),
            ("DE_01A", "DE_01A_Devices"),
        ]:
            db.add(
                Screen(
                    project_id=pid,
                    screen_code=code,
                    figma_node_id=f"n-{code}-{slug}",
                    name=name,
                    fingerprint="{}",
                )
            )
        db.commit()

        preset = dict(SCOPE_PRESETS["sprocket_sense_poc"])
        preset["preset"] = "sprocket_sense_poc"
        preset["enabled"] = True
        save_scope_config(db, pid, {**preset, "use_preset_defaults": False})

        preview = preview_scope(db, pid)
        included_codes = {i["screen_code"] for i in preview["included"]}
        excluded_codes = {i["screen_code"] for i in preview["excluded"]}
        assert "ON_02C" in included_codes
        assert "MS_07A" in included_codes
        assert "CR_02A" in excluded_codes
        assert "DE_01A" in excluded_codes

        report = build_figma_readiness_report(db, pid)
        assert report["automation_ready_claimed"] is False
        assert report["overall_status"] in {
            "not_imported",
            "blocked",
            "partial",
            "imported_needs_review",
            "ready_for_generation",
        }
        assert "issues" in report
        assert set(report["owners"].keys()) >= {"UX", "Development", "QA", "Portal"}
        assert report["summary"]["scope_preset"] == "sprocket_sense_poc"


def test_documentation_overlay_excluded_and_plain_text_not_gesture_region() -> None:
    payload = {
        "name": "Sense Nav Overlay Test",
        "version": "1",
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
                            "id": "40000059:83346",
                            "name": "Labeled navigation routes",
                            "type": "FRAME",
                            "children": [
                                {"id": "40000059:85290", "name": "Swipe left", "type": "TEXT", "characters": "Swipe left"},
                                {"id": "40000059:85294", "name": "Swipe right", "type": "TEXT", "characters": "Swipe right"},
                            ],
                        },
                        {
                            "id": "10:1",
                            "name": "ON_06B_Onboarding 1",
                            "type": "FRAME",
                            "children": [
                                {"id": "10:2", "name": "Swipe left", "type": "TEXT", "characters": "Swipe left to continue"},
                                {"id": "10:3", "name": "Get Started Button", "type": "FRAME", "children": []},
                            ],
                        },
                    ],
                }
            ],
        },
    }
    norm = normalize_figma_rest_file(payload, file_key="TestKeyOverlay")
    summary = norm["applicationFlow"]["summary"]
    assert summary["excludedDocumentationMap"] is True
    assert any(f["id"] == "40000059:83346" and f["reason"] == "documentation_map" for f in summary["excludedFrames"])
    assert summary["screenCount"] == 1

    onb = norm["analysis"]["screens"][0]
    swipe_txt = next(c for c in onb["components"] if c["id"] == "10:2")
    assert swipe_txt["role"] == "text"
    assert swipe_txt["interactive"] is False


def test_readiness_element_level_missing_ids_not_truncated_and_manual_ready_separated() -> None:
    from app.models import Element

    slug = f"readiness-el-{uuid.uuid4().hex[:8]}"
    with SessionLocal() as db:
        project = Project(name=f"Readiness {slug}", slug=slug)
        db.add(project)
        db.commit()
        db.refresh(project)
        pid = project.id

        sc = Screen(
            project_id=pid,
            screen_code="ON_02C",
            figma_node_id="10:1",
            name="ON_02C_Sign Up with Email",
            fingerprint='{"functional_module":"Sign Up","module_status":"confirmed"}',
        )
        db.add(sc)
        db.flush()
        for idx in range(7):
            db.add(
                Element(
                    project_id=pid,
                    screen_id=sc.id,
                    element_key=f"10:{20 + idx}",
                    name=f"Action Button {idx}",
                    type="button",
                )
            )
        db.commit()

        report = build_figma_readiness_report(db, pid)
        ix_issue = next(i for i in report["issues"] if i["code"] == "INTERACTIVE_MISSING_IDS")
        assert ix_issue["count"] == 7  # Must NOT truncate at 5 per screen
        assert report["missing_element_identifiers_total"] == 7
        assert report["manual_generation_ready"] is True
        assert report["automation_ready"] is False
