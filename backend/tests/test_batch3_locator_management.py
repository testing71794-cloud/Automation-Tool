"""Batch 3 tests: Locator tiers, missing discovery, conflict resolution, bulk verify & evidence."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import Element, Locator, Screen
from app.services.projects import create_project
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def test_locator_tiers_missing_conflicts_evidence_and_dry_run_bulk() -> None:
    client = TestClient(create_app())
    login_test_client(client)

    with SessionLocal() as db:
        project = create_project(db, name="Batch3 Locators", activate=True)
        pid = project.id
        s1 = Screen(project_id=pid, screen_code="S1", figma_node_id="1:1", name="Login")
        db.add(s1)
        db.flush()
        db.add_all(
            [
                Element(project_id=pid, screen_id=s1.id, element_key="tid:submit_btn", name="Submit", type="button"),
                Element(project_id=pid, screen_id=s1.id, element_key="1:99", name="Unlabelled Icon Btn", type="button", expected_copy="Help"),
            ]
        )
        l1 = Locator(
            project_id=pid,
            case_id="FIGMA-SCREEN-1",
            screen_id=s1.id,
            element_key="tid:submit_btn",
            platform="android",
            strategy="ACCESSIBILITY_ID",
            value="tid:submit_btn",
            verification_status="duplicate",
            source="figma_extract",
        )
        l2 = Locator(
            project_id=pid,
            case_id="AUTO-UI-0001",
            screen_id=s1.id,
            element_key="tid:submit_btn",
            platform="android",
            strategy="ID",
            value="com.app:id/btn_submit",
            verification_status="mapped",
            source="manual",
        )
        db.add_all([l1, l2])
        db.commit()
        l1_id, l2_id = l1.id, l2.id

    # Manual create of verified must be rejected
    r_bad = client.post(
        "/api/locators",
        params={"project_id": pid},
        json={
            "element_key": "tid:fake",
            "platform": "android",
            "strategy": "ACCESSIBILITY_ID",
            "value": "tid:fake",
            "verification_status": "verified",
        },
    )
    assert r_bad.status_code == 400

    # List locators includes tier separation
    r_list = client.get("/api/locators", params={"project_id": pid})
    assert r_list.status_code == 200, r_list.text
    tiers = r_list.json()["tier_summary"]["tiers"]
    assert tiers["figma_extracted"] == 1
    assert tiers["mapped"] == 1
    assert tiers["runtime_verified"] == 0

    # Missing discovery detects 1:99 node-id element
    r_miss = client.get("/api/locators/missing", params={"project_id": pid, "platform": "android"})
    assert r_miss.status_code == 200, r_miss.text
    assert r_miss.json()["missing_element_count"] == 1
    assert r_miss.json()["missing_elements"][0]["element_key"] == "1:99"

    # Conflict detection flags both duplicate and conflicting strategy/value
    r_conf = client.get("/api/locators/conflicts", params={"project_id": pid})
    assert r_conf.status_code == 200, r_conf.text
    assert r_conf.json()["conflict_count"] >= 1

    # Resolve conflict in favor of mapped l2, deprecate l1, check evidence row created
    r_res = client.post(
        "/api/locators/conflicts/resolve",
        params={"project_id": pid},
        json={"keep_locator_id": l2_id, "deprecate_locator_ids": [l1_id], "notes": "Use native resource-id"},
    )
    assert r_res.status_code == 200, r_res.text
    assert l1_id in r_res.json()["deprecated_ids"]

    r_ev = client.get(f"/api/locators/{l2_id}/evidence", params={"project_id": pid})
    assert r_ev.status_code == 200, r_ev.text
    assert r_ev.json()["total"] == 1
    assert r_ev.json()["items"][0]["kind"] == "conflict_resolution"

    # Bulk verify defaults to non-invasive dry_run (never launches device session)
    r_bulk = client.post(
        "/api/locators/verify-bulk",
        params={"project_id": pid},
        json={"locator_ids": [l2_id], "platform": "android", "dry_run": True},
    )
    assert r_bulk.status_code == 200, r_bulk.text
    assert r_bulk.json()["dry_run"] is True
    assert r_bulk.json()["requires_device_authorization"] is True
    assert r_bulk.json()["static_valid"] == 1
