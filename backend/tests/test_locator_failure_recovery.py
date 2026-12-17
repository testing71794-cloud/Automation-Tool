"""Regression tests for ZERO-AI locator failure diagnosis, deduplication,
impacted-artifact calculation, and automatic technical clarification recovery."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import Base
from app.models import Locator, NavFlow, Project, QAClarification, Screen, TestCase
from app.services.figma_locator_sync import record_runtime_verification_result
from app.services.locator_failure_recovery import (
    auto_resolve_technical_clarifications,
    diagnose_locator_failure,
)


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


def test_diagnose_separates_infra_strategy_and_genuine_mismatch():
    d1 = diagnose_locator_failure(
        error_detail="UiAutomator2 server crashed because instrumentation process is not running",
        platform="android",
    )
    assert d1["root_cause"] == "infra_session_crash"
    assert d1["is_infrastructure"] is True
    assert d1["create_clarification"] is False

    d2 = diagnose_locator_failure(
        error_detail="Device ZA222RFQ75 is already owned by another automation session (waited 90s).",
        platform="android",
    )
    assert d2["root_cause"] == "infra_device_busy"
    assert d2["is_infrastructure"] is True
    assert d2["create_clarification"] is False

    d3 = diagnose_locator_failure(
        match_count=0,
        strategy="ACCESSIBILITY_ID",
        value="auth_onboarding_screen",
        platform="android",
    )
    assert d3["root_cause"] == "strategy_mismatch"
    assert d3["recommended_strategy"] == "ID"
    assert d3["disable_id_locator_autocompletion"] is True
    assert d3["create_clarification"] is False

    d4 = diagnose_locator_failure(
        match_count=0,
        strategy="ID",
        value="auth_onboarding_page_indicator",
        platform="android",
        disable_id_autocompletion=False,
    )
    assert d4["root_cause"] == "android_bare_id_autocompletion"
    assert d4["create_clarification"] is False

    d5 = diagnose_locator_failure(
        match_count=0,
        strategy="ID",
        value="auth_onboarding_page_indicator",
        platform="android",
        screen_verified=True,
        disable_id_autocompletion=True,
    )
    assert d5["root_cause"] == "genuine_locator_mismatch"
    assert d5["create_clarification"] is True


def test_record_runtime_result_blocks_infra_qa_and_closes_on_verified(db_session):
    p = Project(name="Recovery", slug="recovery")
    db_session.add(p)
    db_session.flush()
    sc = Screen(project_id=p.id, screen_code="ON_06B", figma_node_id="1:1", name="ON_06B · Welcome")
    db_session.add(sc)
    db_session.flush()
    tc = TestCase(project_id=p.id, case_id="AUTO-UI-0001", title="UI ON_06B", test_type="UI Verification", screen_id=sc.id)
    loc = Locator(
        project_id=p.id,
        screen_id=sc.id,
        case_id=f"FIGMA-SCREEN-{sc.id}",
        element_key="auth_onboarding_screen",
        platform="android",
        strategy="ID",
        value="auth_onboarding_screen",
        figma_element_name="auth_onboarding_screen",
        verification_status="figma_extracted",
        notes="disable_id_autocompletion=1",
        source="figma_extract",
    )
    db_session.add_all([tc, loc])
    db_session.commit()

    # 1. Infrastructure error must NOT create a QA clarification or mark locator invalid
    r_infra = record_runtime_verification_result(
        db_session,
        locator=loc,
        match_count=0,
        visible=False,
        error_detail="Device ZA222RFQ75 is already owned by another automation session (waited 90s).",
    )
    assert r_infra["clarification_created"] is False
    assert loc.verification_status == "unverified"
    assert db_session.query(QAClarification).filter_by(project_id=p.id).count() == 0

    # 2. Genuine mismatch (correct strategy + disable_id_autocompletion=1) creates 1 deduplicated QA with impacted_json
    r_gen = record_runtime_verification_result(
        db_session,
        locator=loc,
        match_count=0,
        visible=False,
    )
    qs = db_session.query(QAClarification).filter_by(project_id=p.id, status="open").all()
    assert len(qs) == 1
    impacted = json.loads(qs[0].impacted_json or "{}")
    assert "AUTO-UI-0001" in impacted["case_ids"]

    # 3. Successful verification automatically closes the open clarification
    r_ok = record_runtime_verification_result(
        db_session,
        locator=loc,
        match_count=1,
        visible=True,
    )
    assert r_ok["status"] == "verified"
    assert r_ok["closed_clarifications"] == 1
    assert db_session.query(QAClarification).filter_by(project_id=p.id, status="open").count() == 0


def test_runtime_diagnostic_does_not_rewrite_developer_locator(db_session):
    p = Project(name="Developer Runtime Diagnostic", slug="developer-runtime-diagnostic")
    db_session.add(p)
    db_session.flush()
    sc = Screen(project_id=p.id, screen_code="ON_06E", figma_node_id="1:3", name="ON_06E · Terms")
    db_session.add(sc)
    db_session.flush()
    loc = Locator(
        project_id=p.id, screen_id=sc.id, element_key="onboarding_link_terms",
        platform="android", strategy="ACCESSIBILITY_ID", value="onboarding_link_terms",
        source="developer_provided", verification_status="developer_provided",
        provenance_status="developer_provided", figma_element_node_id="I1:3;20",
    )
    db_session.add(loc)
    db_session.commit()

    diagnostic = record_runtime_verification_result(
        db_session, locator=loc, match_count=0, visible=False,
    )
    assert diagnostic["discrepancy"] == "strategy_mismatch"
    assert loc.strategy == "ACCESSIBILITY_ID"
    assert loc.value == "onboarding_link_terms"
    assert loc.source == "developer_provided"
    assert loc.provenance_status == "developer_provided"
    assert loc.verification_status == "developer_provided"

    verified = record_runtime_verification_result(
        db_session, locator=loc, match_count=1, visible=True, device_udid="test-device",
    )
    assert verified["status"] == "verified"
    assert loc.value == "onboarding_link_terms"
    assert loc.source == "developer_provided"
    assert loc.provenance_status == "developer_provided"


def test_auto_resolve_closes_infra_and_strategy_clarifications_like_qa1333_to_1337(db_session):
    p = Project(name="Demo AutoResolve", slug="demo-ar")
    db_session.add(p)
    db_session.flush()
    sc = Screen(project_id=p.id, screen_code="ON_06B", figma_node_id="1:1", name="ON_06B · Welcome")
    db_session.add(sc)
    db_session.flush()
    loc = Locator(
        project_id=p.id,
        screen_id=sc.id,
        case_id=f"FIGMA-SCREEN-{sc.id}",
        element_key="auth_onboarding_screen",
        platform="android",
        strategy="ACCESSIBILITY_ID",
        value="auth_onboarding_screen",
        figma_element_name="auth_onboarding_screen",
        verification_status="invalid",
        last_verified_at=None,
        source="figma_extract",
    )
    db_session.add(loc)
    db_session.flush()
    db_session.add_all([
        QAClarification(
            project_id=p.id,
            question_key=f"runtime:mismatch:{loc.id}:runtime_error",
            category="locator",
            screen_id=sc.id,
            status="open",
            question="Runtime discrepancy (runtime_error)",
            reason="Device ZA222RFQ75 is already owned by another automation session (waited 90s).",
            evidence_json=json.dumps({"locator_id": loc.id, "expected_locator_strategy": "ACCESSIBILITY_ID", "expected_locator_value": "auth_onboarding_screen"}),
        ),
        QAClarification(
            project_id=p.id,
            question_key=f"runtime:mismatch:{loc.id}:not_found_in_app",
            category="locator",
            screen_id=sc.id,
            status="open",
            question="Runtime discrepancy (not_found_in_app)",
            reason="Figma locator 'auth_onboarding_screen' (ACCESSIBILITY_ID) was NOT found",
            evidence_json=json.dumps({"locator_id": loc.id, "expected_locator_strategy": "ACCESSIBILITY_ID", "expected_locator_value": "auth_onboarding_screen", "match_count": 0}),
        ),
    ])
    db_session.commit()

    res = auto_resolve_technical_clarifications(db_session, p.id, platform="android", commit=True)
    assert res["auto_resolved_total"] == 2
    assert len(res["resolved_infrastructure_ids"]) == 1
    assert len(res["resolved_strategy_ids"]) == 1
    assert res["remaining_open_count"] == 0
    assert loc.strategy == "ID"
    assert loc.verification_status == "figma_extracted"
    assert "disable_id_autocompletion=1" in (loc.notes or "")


def test_verify_locator_with_driver_applies_disable_autocompletion_and_matches_bare_flutter_id(db_session):
    from app.services.runtime_locator_verifier import verify_locator_with_driver

    p = Project(name="Live Driver Mock", slug="live-driver-mock")
    db_session.add(p)
    db_session.flush()
    sc = Screen(project_id=p.id, screen_code="ON_06B", figma_node_id="40000019:77627", name="ON_06B · Welcome")
    db_session.add(sc)
    db_session.flush()
    l_scr = Locator(
        project_id=p.id,
        screen_id=sc.id,
        case_id=f"FIGMA-SCREEN-{sc.id}",
        element_key="auth_onboarding_screen",
        platform="android",
        strategy="ID",
        value="auth_onboarding_screen",
        figma_element_name="auth_onboarding_screen",
        verification_status="figma_extracted",
        source="figma_extract",
    )
    l_ind = Locator(
        project_id=p.id,
        screen_id=sc.id,
        case_id=f"FIGMA-SCREEN-{sc.id}",
        element_key="auth_onboarding_page_indicator",
        platform="android",
        strategy="ACCESSIBILITY_ID",
        value="auth_onboarding_page_indicator",
        figma_element_name="auth_onboarding_page_indicator",
        verification_status="invalid",
        source="figma_extract",
    )
    db_session.add_all([l_scr, l_ind])
    db_session.commit()

    class FakeAndroidDriver:
        current_package = "com.hp.sprocket"
        page_source = (
            '<hierarchy>'
            '<node resource-id="auth_onboarding_screen" displayed="true" enabled="true"/>'
            '<node resource-id="auth_onboarding_page_indicator" content-desc="" displayed="true" enabled="true"/>'
            '</hierarchy>'
        )

        def __init__(self):
            self.settings_applied = []

        def update_settings(self, s):
            self.settings_applied.append(s)

    drv = FakeAndroidDriver()
    res = verify_locator_with_driver(drv, db_session, locator=l_ind, platform="android", device_udid="ZA222RFQ75")
    assert {"disableIdLocatorAutocompletion": True} in drv.settings_applied
    assert res["status"] == "verified"
    assert res["strategy_auto_corrected"] is True
    assert res["disable_id_locator_autocompletion"] is True
    assert l_ind.strategy == "ID"
    assert l_ind.verification_status == "verified"
    assert l_ind.figma_element_name == "auth_onboarding_page_indicator"
