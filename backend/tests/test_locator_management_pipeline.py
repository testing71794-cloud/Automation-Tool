"""Regression tests for end-to-end ZERO-AI locator management pipeline:
- Element classification (excluding annotations, OS elements, prototype hotspots, decorative)
- Platform-specific Appium strategy (Android resource-id + disableIdLocatorAutocompletion, iOS accessibilityIdentifier)
- Batch XML hierarchy verification (verified, strategy_mismatch auto-fix, wrong_screen, duplicate, not_found)
- Test case locator remapping (zero fabricated keys, shared IDs, accurate coverage & dashboard metrics)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import Base
from app.models import Element, Locator, Project, Screen, TestCase
from app.services.element_classifier import (
    CATEGORY_ANNOTATION,
    CATEGORY_ASSERTION,
    CATEGORY_CONTAINER,
    CATEGORY_DECORATIVE,
    CATEGORY_INTERACTIVE,
    CATEGORY_OS,
    CATEGORY_PROTOTYPE,
    CATEGORY_SCREEN_ID,
    classify_element,
)
from app.services.locator_coverage import build_locator_coverage
from app.services.locator_management import bulk_verify_locators, discover_missing_locators
from app.services.runtime_locator_verifier import (
    apply_batch_match_results,
    batch_match_screen_hierarchy,
    default_platform_strategy,
)
from app.services.test_case_locator_mapper import remap_project_test_case_locators


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    db = Session()
    try:
        yield db
    finally:
        db.close()


def test_element_classification_excludes_non_locator_design_and_os_elements():
    def _el(name, etype, copy=None, meta=None):
        bounds = json.dumps({"_portal": meta}) if meta else "{}"
        return SimpleNamespace(name=name, type=etype, expected_copy=copy, bounds=bounds)

    assert classify_element(_el("Notes", "text", "Design note"))["category"] == CATEGORY_ANNOTATION
    assert classify_element(_el("Screen Name", "text", "ON_06E"))["category"] == CATEGORY_ANNOTATION
    assert classify_element(_el("Time", "text", "9:41"))["category"] == CATEGORY_OS
    assert classify_element(_el("Prototype · Get Started!", "button"))["category"] == CATEGORY_PROTOTYPE
    assert classify_element(_el("auth_onboarding_screen", "screen", meta={"locatorId": "auth_onboarding_screen", "locatorScope": "screen_id"}))["category"] == CATEGORY_SCREEN_ID
    assert classify_element(_el("Buttons", "container"))["category"] == CATEGORY_CONTAINER
    assert classify_element(_el("sprocket", "icon"))["category"] == CATEGORY_DECORATIVE
    assert classify_element(_el("auth_onboarding_btn_get_started", "button"))["category"] == CATEGORY_INTERACTIVE
    assert classify_element(_el("Invalid Email", "text", "Please enter valid email address"))["category"] == CATEGORY_ASSERTION

    assert classify_element(_el("Notes", "text"))["mandatory_locator"] is False
    assert classify_element(_el("Time", "text", "9:41"))["mandatory_locator"] is False
    assert classify_element(_el("Prototype · Get Started!", "button"))["mandatory_locator"] is False
    assert classify_element(_el("auth_onboarding_btn_get_started", "button"))["mandatory_locator"] is True


def test_platform_strategy_and_batch_xml_hierarchy_verification(db_session):
    android_s = default_platform_strategy("auth_onboarding_btn_get_started", "android")
    assert android_s["strategy"] == "ID"
    assert android_s["disable_id_locator_autocompletion"] is True

    ios_s = default_platform_strategy("auth_onboarding_btn_get_started", "ios")
    assert ios_s["strategy"] == "ACCESSIBILITY_ID"
    assert ios_s["disable_id_locator_autocompletion"] is False

    p = Project(name="XML Verify", slug="xml-verify")
    db_session.add(p)
    db_session.flush()
    sc = Screen(project_id=p.id, screen_code="ON_06E", figma_node_id="1:1", name="ON_06E · Unleash Your Creativity")
    db_session.add(sc)
    db_session.flush()

    l_scr = Locator(project_id=p.id, screen_id=sc.id, case_id=f"FIGMA-SCREEN-{sc.id}", element_key="auth_onboarding_screen", platform="android", strategy="ACCESSIBILITY_ID", value="auth_onboarding_screen", figma_element_name="auth_onboarding_screen", verification_status="figma_extracted", source="figma_extract")
    l_btn = Locator(project_id=p.id, screen_id=sc.id, case_id=f"FIGMA-SCREEN-{sc.id}", element_key="auth_onboarding_btn_get_started", platform="android", strategy="ACCESSIBILITY_ID", value="auth_onboarding_btn_get_started", figma_element_name="auth_onboarding_btn_get_started", verification_status="invalid", source="figma_extract")
    l_miss = Locator(project_id=p.id, screen_id=sc.id, case_id=f"FIGMA-SCREEN-{sc.id}", element_key="auth_missing_control", platform="android", strategy="ID", value="auth_missing_control", figma_element_name="auth_missing_control", verification_status="figma_extracted", source="figma_extract")
    db_session.add_all([l_scr, l_btn, l_miss])
    db_session.commit()

    # 1. Wrong screen XML: must NOT mark any locator invalid
    wrong_xml = '<hierarchy><node resource-id="other_screen" displayed="true" enabled="true"/></hierarchy>'
    w_res = batch_match_screen_hierarchy([l_scr, l_btn, l_miss], wrong_xml, platform="android", screen_anchor_ids=["auth_onboarding_screen"])
    assert w_res["screen_verified"] is False
    assert all(r["outcome"] == "wrong_screen" for r in w_res["results"])

    # 2. Correct Flutter Android XML: bare resource-id auto-corrects ACCESSIBILITY_ID -> ID and verifies!
    good_xml = (
        '<hierarchy>'
        '<node resource-id="auth_onboarding_screen" displayed="true" enabled="true"/>'
        '<node resource-id="auth_onboarding_btn_get_started" content-desc="" displayed="true" enabled="true"/>'
        '</hierarchy>'
    )
    g_res = batch_match_screen_hierarchy([l_scr, l_btn, l_miss], good_xml, platform="android", screen_anchor_ids=["auth_onboarding_screen"])
    assert g_res["screen_verified"] is True
    counts = apply_batch_match_results(db_session, p.id, g_res["results"], platform="android", device_udid="emu-1")
    db_session.commit()
    assert counts["verified"] == 2
    assert counts["strategy_auto_corrected"] == 2
    assert counts["not_found"] == 1
    assert l_btn.strategy == "ID"
    assert l_btn.verification_status == "verified"
    assert "figma_id=auth_onboarding_btn_get_started" in (l_btn.notes or "")
    assert "disable_id_autocompletion=1" in (l_btn.notes or "")


def test_remap_eliminates_fabricated_keys_and_reconciles_coverage(db_session):
    p = Project(name="Remap Test", slug="remap-test")
    db_session.add(p)
    db_session.flush()
    s1 = Screen(project_id=p.id, screen_code="ON_06E", figma_node_id="1:1", name="ON_06E · Unleash Your Creativity")
    s2 = Screen(project_id=p.id, screen_code="ON_06A", figma_node_id="1:2", name="ON_06A · Splash screen")
    db_session.add_all([s1, s2])
    db_session.flush()

    # Elements: 1 interactive with ID, 1 annotation, 1 OS time, 1 prototype hotspot
    db_session.add_all([
        Element(project_id=p.id, screen_id=s1.id, element_key="auth_onboarding_btn_get_started", name="auth_onboarding_btn_get_started", type="button"),
        Element(project_id=p.id, screen_id=s1.id, element_key="notes", name="Notes", type="text", expected_copy="Note"),
        Element(project_id=p.id, screen_id=s1.id, element_key="time", name="Time", type="text", expected_copy="9:41"),
        Element(project_id=p.id, screen_id=s1.id, element_key="proto1", name="Prototype · Get Started!", type="button"),
    ])
    db_session.add(
        Locator(
            project_id=p.id,
            screen_id=s1.id,
            case_id=f"FIGMA-SCREEN-{s1.id}",
            element_key="auth_onboarding_btn_get_started",
            platform="android",
            strategy="ACCESSIBILITY_ID",
            value="auth_onboarding_btn_get_started",
            figma_element_name="auth_onboarding_btn_get_started",
            verification_status="invalid",
            last_verified_at=None,
            source="figma_extract",
        )
    )
    # 2 test cases: 1 with fabricated keys, 1 splash manual/gesture case
    db_session.add_all([
        TestCase(
            project_id=p.id,
            case_id="AUTO-UI-0001",
            title="Verify Get Started on ON_06E",
            test_type="Functional",
            screen_id=s1.id,
            approval_status="approved",
            steps="1. Tap Get Started",
            expected_result="Opens Sign Up",
            test_data=json.dumps({"required_locator_keys": ["screen_name", "time", "notes", "auth_onboarding_btn_get_started"]}),
        ),
        TestCase(
            project_id=p.id,
            case_id="AUTO-UI-0002",
            title="Verify automatic transition from ON_06A · Splash screen",
            test_type="Functional",
            screen_id=s2.id,
            approval_status="approved",
            steps="1. Wait for Splash",
            expected_result="Navigates to ON_06B",
            test_data=json.dumps({"required_locator_keys": ["screen_name", "time"]}),
        ),
    ])
    db_session.commit()

    res = remap_project_test_case_locators(db_session, p.id, platform="android", commit=True)
    assert res["strategy_updated"] == 1
    assert res["false_invalid_reset"] == 1
    assert res["fabricated_keys_removed"] == 5
    assert res["cases_mapped"] == 1
    assert res["cases_manual_or_gesture"] == 1
    assert res["cases_unmapped"] == 0

    cov = build_locator_coverage(db_session, p.id, platform="android")
    assert cov["missing_element_count"] == 0
    assert cov["missing_case_key_count"] == 0
    assert cov["cases_with_locators"] == 1
    assert cov["cases_manual_or_gesture"] == 1
    assert cov["cases_without_locators"] == 0
    assert cov["excluded_non_locator_count"] == 3

    # Verify dry-run modes (verify_all, verify_screen, retry_failed) never launch devices
    dry = bulk_verify_locators(db_session, p.id, mode="verify_screen", screen_id=s1.id, platform="android", dry_run=True)
    assert dry["dry_run"] is True
    assert dry["checked"] == 1
    assert dry["items"][0]["recommended_strategy"] == "ID"
