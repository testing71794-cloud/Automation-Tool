"""Mandatory Addendum Validation Suite — Strict Figma-Based Locator Extraction & Screen Mapping.

Covers all 9 verification dimensions (§8):
1. Exact Figma locator extraction (capitalization, spaces, special characters preserved).
2. Strict screen association via Figma ancestry.
3. Nested components & identical locators across different screens.
4. Same-screen duplicate & missing identifier detection + QA clarification.
5. Appium verify-only runtime mismatch reporting (no locator replacement / no XPath fallback).
6. Figma change synchronization (added, modified, removed, stale marking, impacted cases/scripts).
7. Script generation provenance restrictions (rejects non-Figma, wrong-screen, fallback XPath, stale).
8. Strict multi-project isolation.
9. Full Figma -> Screen -> Element -> Locator -> Case -> Script -> Evidence traceability & Schema v11 DDL.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.migrations import SCHEMA_VERSION, compile_postgresql_ddl
from app.models import Element, GeneratedScript, Locator, LocatorEvidence, Project, QAClarification, Screen, TestCase
from app.services.figma_api_parse import normalize_figma_rest_file
from app.services.figma_locator_sync import (
    list_figma_vs_app_differences,
    record_runtime_verification_result,
    sync_figma_locators_for_platforms,
    sync_locators_strict_from_figma,
    validate_script_figma_provenance,
)
from app.services.projects import create_project
from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def test_exact_figma_locator_extraction_preserves_case_spaces_and_symbols():
    doc = {
        "name": "Exact Case Fixture",
        "version": "1",
        "document": {
            "id": "0:0",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "0:1",
                    "name": "Screens",
                    "type": "CANVAS",
                    "children": [
                        {
                            "id": "1:1",
                            "name": "Screen/Welcome",
                            "type": "FRAME",
                            "children": [
                                {
                                    "id": "1:2",
                                    "name": "tid:Sign In / Continue!",
                                    "type": "INSTANCE",
                                    "children": [
                                        {"id": "1:3", "name": "Label", "type": "TEXT", "characters": "Sign In"}
                                    ],
                                },
                                {
                                    "id": "1:4",
                                    "name": "a11y:Welcome Hero Title (v2)",
                                    "type": "TEXT",
                                    "characters": "Welcome",
                                },
                            ],
                        },
                        {
                            "id": "2:1",
                            "name": "Screen/Settings",
                            "type": "FRAME",
                            "children": [
                                # Same exact locator value on a DIFFERENT screen — valid!
                                {"id": "2:2", "name": "tid:Sign In / Continue!", "type": "INSTANCE", "children": []}
                            ],
                        },
                    ],
                }
            ],
        },
    }
    parsed = normalize_figma_rest_file(doc, file_key="EXACTKEY")
    screens = parsed["analysis"]["screens"]
    assert len(screens) == 2
    welcome_ids = [c["locatorId"] for c in screens[0]["components"] if c.get("locatorId")]
    settings_ids = [c["locatorId"] for c in screens[1]["components"] if c.get("locatorId")]
    assert "tid:Sign In / Continue!" in welcome_ids
    assert "Welcome Hero Title (v2)" in welcome_ids
    assert "tid:Sign In / Continue!" in settings_ids


def test_strict_sync_duplicates_change_detection_runtime_mismatch_and_provenance():
    with SessionLocal() as db:
        proj = create_project(db, name="Strict Figma App", activate=True)
        other_proj = create_project(db, name="Isolated Other App", activate=False)

        s1 = Screen(project_id=proj.id, screen_code="S1", figma_node_id="10:1", name="Screen/Login")
        s2 = Screen(project_id=proj.id, screen_code="S2", figma_node_id="20:1", name="Screen/Signup")
        db.add_all([s1, s2])
        db.flush()

        # Exact locator on s1, identical value allowed on s2, plus a same-screen duplicate on s1!
        e1 = Element(
            project_id=proj.id,
            screen_id=s1.id,
            element_key="tid:Submit CTA!",
            figma_component_node="10:2",
            name="tid:Submit CTA!",
            type="button",
            expected_copy="Submit",
        )
        e2 = Element(
            project_id=proj.id,
            screen_id=s2.id,
            element_key="tid:Submit CTA!",
            figma_component_node="20:2",
            name="tid:Submit CTA!",
            type="button",
            expected_copy="Create Account",
        )
        e_dup_a = Element(
            project_id=proj.id,
            screen_id=s1.id,
            element_key="dup_a",
            figma_component_node="10:3",
            name="tid:Email Input",
            type="input",
        )
        e_dup_b = Element(
            project_id=proj.id,
            screen_id=s1.id,
            element_key="dup_b",
            figma_component_node="10:4",
            name="tid:Email Input",
            type="input",
        )
        e_missing = Element(
            project_id=proj.id,
            screen_id=s1.id,
            element_key="10:9",
            figma_component_node="10:9",
            name="Forgot Password Button",
            type="button",
        )
        db.add_all([e1, e2, e_dup_a, e_dup_b, e_missing])
        tc = TestCase(project_id=proj.id, case_id="TC-LOG-01", screen_id=s1.id, module="Login", title="Login submit")
        db.add(tc)
        db.commit()

        # 1. Initial strict Figma sync
        res1 = sync_locators_strict_from_figma(db, proj.id, platform="android")
        assert res1["added_count"] >= 3
        assert res1["same_screen_duplicate_count"] == 1
        assert res1["missing_figma_id_count"] == 1
        assert "TC-LOG-01" in res1["impacted_case_ids"]

        # Exact value preserved on BOTH screens without conflation
        loc_s1 = db.query(Locator).filter(
            Locator.project_id == proj.id, Locator.screen_id == s1.id, Locator.value == "tid:Submit CTA!"
        ).one()
        loc_s2 = db.query(Locator).filter(
            Locator.project_id == proj.id, Locator.screen_id == s2.id, Locator.value == "tid:Submit CTA!"
        ).one()
        assert loc_s1.figma_element_node_id == "10:2"
        assert loc_s2.figma_element_node_id == "20:2"

        # Same-screen duplicate auto-created QA clarification
        dup_q = db.query(QAClarification).filter(
            QAClarification.project_id == proj.id,
            QAClarification.question_key.like("figma:dup_locator:%"),
        ).first()
        assert dup_q is not None

        # 2. Appium verify-only: unique visible match verifies; mismatch keeps Figma value & opens QA clarification
        ok_ver = record_runtime_verification_result(
            db, locator=loc_s1, match_count=1, visible=True, observed_text="Submit", device_udid="MOCK-1"
        )
        assert ok_ver["status"] == "verified"

        mismatch = record_runtime_verification_result(
            db, locator=loc_s2, match_count=0, visible=False, device_udid="MOCK-1"
        )
        assert mismatch["discrepancy"]["kind"] == "not_found_in_app"
        assert mismatch["discrepancy"]["qa_clarification_created"] is True
        db.refresh(loc_s2)
        assert loc_s2.value == "tid:Submit CTA!"  # Appium NEVER replaces Figma locator!

        # 3. Figma change synchronization: change e1 value -> previously verified loc_s1 becomes STALE!
        e1.name = "tid:Submit CTA v2!"
        e1.element_key = "tid:Submit CTA v2!"
        db.commit()
        res2 = sync_locators_strict_from_figma(db, proj.id, platform="android")
        assert res2["modified_count"] == 1
        assert res2["marked_stale_count"] >= 1
        db.refresh(loc_s1)
        assert loc_s1.verification_status == "stale"
        assert loc_s1.provenance_status == "stale_figma_changed"
        assert loc_s1.value == "tid:Submit CTA v2!"
        # Historical evidence preserved
        assert db.query(LocatorEvidence).filter(LocatorEvidence.locator_id == loc_s1.id).count() >= 2

        # 4. Script provenance validation blocks non-Figma / unapproved XPath / wrong-screen / stale locators
        bad_loc = Locator(
            project_id=proj.id,
            case_id="TC-LOG-01",
            element_key="bad_xpath",
            platform="android",
            strategy="XPATH",
            value="//android.widget.Button[@text='Hack']",
            screen_id=s2.id,  # wrong screen!
            verification_status="discovered",
            source="appium_runtime",
        )
        db.add(bad_loc)
        script = GeneratedScript(
            project_id=proj.id,
            case_id="TC-LOG-01",
            platform="android",
            script_kind="functional",
            file_path="mock_test.py",
            content_hash="abc123",
            syntax_valid=True,
        )
        db.add(script)
        db.commit()
        issues = validate_script_figma_provenance(db, script)
        assert len(issues) >= 3  # missing provenance + unapproved XPath + wrong screen!
        assert compute_script_readiness(db, script) == ScriptReadinessStatus.BLOCKED

        # 5. Differences report & multi-project isolation
        diffs_main = list_figma_vs_app_differences(db, proj.id, platform="android")
        diffs_other = list_figma_vs_app_differences(db, other_proj.id, platform="android")
        assert diffs_main["total_differences"] >= 3
        assert diffs_other["total_differences"] == 0


def test_strict_figma_sync_mirrors_exact_values_to_ios_with_accessibility_strategy():
    """Same Figma Automation ID must create Android + iOS rows (strategy differs; value exact)."""
    db = SessionLocal()
    try:
        proj = create_project(db, name="MultiPlat Figma Sync", figma_file_key="mp_sync_key")
        screen = Screen(
            project_id=proj.id,
            name="Login",
            figma_node_id="1:1",
            screen_code="ON_LOGIN",
        )
        db.add(screen)
        db.flush()
        el = Element(
            project_id=proj.id,
            screen_id=screen.id,
            element_key="auth_login_btn_submit",
            figma_component_node="1:2",
            name="auth_login_btn_submit",
            type="button",
        )
        db.add(el)
        db.commit()

        res = sync_figma_locators_for_platforms(db, proj.id, platforms=("android", "ios"))
        assert res["platforms"] == ["android", "ios"]
        assert res["added_count"] >= 2

        android = (
            db.query(Locator)
            .filter(
                Locator.project_id == proj.id,
                Locator.platform == "android",
                Locator.value == "auth_login_btn_submit",
            )
            .one()
        )
        ios = (
            db.query(Locator)
            .filter(
                Locator.project_id == proj.id,
                Locator.platform == "ios",
                Locator.value == "auth_login_btn_submit",
            )
            .one()
        )
        assert android.strategy == "ID"
        assert ios.strategy == "ACCESSIBILITY_ID"
        assert android.value == ios.value == "auth_login_btn_submit"
        assert android.source == ios.source == "figma_extract"
        assert android.verification_status == ios.verification_status == "figma_extracted"
    finally:
        db.close()


def test_strict_figma_locator_api_endpoints_and_schema_v11():
    assert SCHEMA_VERSION >= 11
    ddl = "\n".join(compile_postgresql_ddl())
    assert "figma_element_node_id" in ddl
    assert "provenance_status" in ddl

    with TestClient(create_app()) as client:
        login_test_client(client)
        r_sync = client.post("/api/locators/sync-figma", json={"platform": "android"})
        assert r_sync.status_code == 200, r_sync.text
        r_diff = client.get("/api/locators/differences?platform=android")
        assert r_diff.status_code == 200, r_diff.text
        assert "total_differences" in r_diff.json()

