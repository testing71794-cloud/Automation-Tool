"""Regression suite for QA Clarification Auto-Resolution & DFD/Figma Evidence Reconciliation."""

from __future__ import annotations

import json
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import (
    DfdDocument,
    DfdNavigationEdge,
    DfdScreenMapping,
    DfdVersion,
    Element,
    Locator,
    NavFlow,
    Project,
    QAClarification,
    Screen,
    TestCase,
)
from app.services.dfd_extraction import parse_json_dfd
from app.services.dfd_navigation import approve_version, map_version_screens, reextract_dfd_version_from_storage
from app.services.element_classifier import CATEGORY_OS, classify_element
from app.services.navigation_resolver import reevaluate_and_reconcile_project
from tests.conftest import login_test_client
from tests.test_helpers import ensure_test_admin


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()
    ensure_test_admin()


def _seed_project(prefix: str = "AutoRes") -> dict[str, int]:
    slug = f"{prefix.lower()}-{uuid.uuid4().hex[:6]}"
    with SessionLocal() as db:
        p = Project(name=f"{prefix} Project {uuid.uuid4().hex[:5]}", slug=slug)
        db.add(p)
        db.flush()

        specs = [
            ("ON_06A", "ON_06A_Splash Screen (Sense)", "1:10"),
            ("ON_06B", "ON_06B_Onboarding Step 1 (Sense)", "1:11"),
            ("ON_06E", "ON_06E_Onboarding Step 4 (Sense)", "1:14"),
            ("ON_02A", "ON_02A_Sign Up Options (iOS)", "1:20"),
            ("ON_02B", "ON_02B_Sign Up Options (Android)", "1:21"),
            ("ON_03E", "ON_03E_Log In - Form Fields Filled", "1:35"),
            ("ON_03F", "ON_03F_Log In - Show Password", "1:36"),
            ("ON_04C", "ON_04C_Forgot Password Email Input", "1:43"),
            ("ON_04D", "ON_04D_Forgot Password Email Input (Got it!)", "1:44"),
            ("ON_03D", "ON_03D_Log In - Entering Form Field", "1:34"),
        ]
        sids: dict[str, int] = {}
        for code, name, node in specs:
            sc = Screen(project_id=p.id, screen_code=code, name=name, figma_node_id=node)
            db.add(sc)
            db.flush()
            sids[code] = sc.id

        # Add Keyboard Switch OS element on ON_03D without locator ID (should be excluded as CATEGORY_OS)
        el_kb = Element(
            project_id=p.id,
            screen_id=sids["ON_03D"],
            element_key="el_kb_switch",
            name="Keyboard Switch",
            type="button",
            bounds=json.dumps({"_portal": {"bounds": {"x": 0, "y": 700, "w": 60, "h": 40}}}),
        )
        db.add(el_kb)

        # Add an authoritative Figma locator on ON_06E so Get Started has a real locator
        el_gs = Element(
            project_id=p.id,
            screen_id=sids["ON_06E"],
            element_key="onboarding_btn_get_started",
            name="Get Started",
            type="button",
            bounds=json.dumps({"_portal": {"automationId": "onboarding_btn_get_started"}}),
        )
        db.add(el_gs)
        db.add(
            Locator(
                project_id=p.id,
                screen_id=sids["ON_06E"],
                case_id=None,
                element_key="onboarding_btn_get_started",
                platform="android",
                strategy="ID",
                value="onboarding_btn_get_started",
                source="figma",
                figma_screen_node_id="1:14",
                figma_element_node_id="1:1401",
                figma_element_name="Get Started",
                observed_content="Get Started",
            )
        )

        # Two draft test cases & one pre-approved test case
        db.add_all(
            [
                TestCase(
                    project_id=p.id,
                    case_id="TC-APPROVED-001",
                    screen_id=sids["ON_06A"],
                    title="Approved Splash Check",
                    steps="1. Initialize clean app state\n2. Launch app\n3. Verify Splash",
                    expected_result="Splash visible",
                    approval_status="approved",
                ),
                TestCase(
                    project_id=p.id,
                    case_id="TC-DRAFT-ON03F",
                    screen_id=sids["ON_03F"],
                    title="Log In Show Password Check",
                    steps="1. Initialize clean app state\n2. Launch app",
                    expected_result="Password visible",
                    approval_status="draft",
                ),
            ]
        )
        db.commit()
        return {"project_id": p.id, **sids}


def test_parse_json_dfd_deduplicates_code_name_bridges_decision_and_classifies_splash() -> None:
    doc = {
        "screens": [
            {"code": "ON_06A", "name": "Splash Screen (Sense)"},
            {"code": "ON_06B", "name": "Onboarding Step 1 (Sense)"},
            {"code": "ON_06E", "name": "Onboarding Step 4 (Sense)"},
            {"code": "ON_02A", "name": "Sign Up Options (iOS)"},
            {"code": "ON_02B", "name": "Sign Up Options (Android)"},
        ],
        "external_or_decision_nodes": {
            "start": "App launch",
            "platform": "Select platform (iOS / Android)",
            "home": "CR_01A Home - Logged In",
        },
        "edges": [
            {"source": "start", "destination": "ON_06A", "action": "Launch"},
            {"source": "ON_06A", "destination": "ON_06B", "action": "Splash completes"},
            {"source": "ON_06B", "destination": "ON_06E", "action": "Swipe left"},
            {"source": "ON_06E", "destination": "platform", "action": "Get Started"},
            {"source": "platform", "destination": "ON_02A", "action": "iOS"},
            {"source": "platform", "destination": "ON_02B", "action": "Android"},
            {"source": "ON_02B", "destination": "home", "action": "Sign Up succeeds"},
        ],
    }
    res = parse_json_dfd(doc)
    assert res["screens"] == ["ON_06A", "ON_06B", "ON_06E", "ON_02A", "ON_02B"]
    assert res["starting_point"] == "ON_06A"
    assert "platform" in res["decision_nodes"]
    assert "home" in res["external_nodes"]
    assert set(res["pseudo_nodes"]) >= {"start", "platform", "home"}

    splash = next(e for e in res["edges"] if e["source"] == "ON_06A" and e["target"] == "ON_06B")
    assert splash["action"] == "auto"
    assert splash["edge_type"] == "auto_transition"

    bridged = {(e["source"], e["target"]): e for e in res["edges"] if e["source"] == "ON_06E"}
    assert ("ON_06E", "ON_02A") in bridged
    assert ("ON_06E", "ON_02B") in bridged
    assert bridged[("ON_06E", "ON_02A")]["action"] == "tap"
    assert "Bridged via DFD decision node 'platform'" in bridged[("ON_06E", "ON_02A")]["evidence_source"]


def test_keyboard_switch_classified_as_os_element() -> None:
    el = Element(project_id=1, screen_id=1, element_key="k1", name="Keyboard Switch", type="button")
    info = classify_element(el)
    assert info["category"] == CATEGORY_OS
    assert info["mandatory_locator"] is False


def test_reevaluate_auto_resolves_clarifications_without_fabricating_and_stays_isolated(tmp_path) -> None:
    ids = _seed_project("Main")
    other_ids = _seed_project("Other")
    pid = ids["project_id"]
    other_pid = other_ids["project_id"]

    dfd_payload = {
        "screens": [
            {"code": "ON_06A", "name": "Splash Screen (Sense)"},
            {"code": "ON_06B", "name": "Onboarding Step 1 (Sense)"},
            {"code": "ON_06E", "name": "Onboarding Step 4 (Sense)"},
            {"code": "ON_02A", "name": "Sign Up Options (iOS)"},
            {"code": "ON_02B", "name": "Sign Up Options (Android)"},
            {"code": "ON_03E", "name": "Log In - Form Fields Filled"},
            {"code": "ON_03F", "name": "Log In - Show Password"},
            {"code": "ON_04C", "name": "Forgot Password Email Input"},
            {"code": "ON_04D", "name": "Forgot Password Email Input (Got it!)"},
        ],
        "external_or_decision_nodes": {
            "start": "App launch",
            "platform": "Select platform (iOS / Android)",
            "home": "CR_01A Home - Logged In",
        },
        "edges": [
            {"source": "start", "destination": "ON_06A", "action": "Launch"},
            {"source": "ON_06A", "destination": "ON_06B", "action": "Splash completes"},
            {"source": "ON_06B", "destination": "ON_06E", "action": "Swipe left"},
            {"source": "ON_06E", "destination": "platform", "action": "Get Started"},
            {"source": "platform", "destination": "ON_02A", "action": "iOS"},
            {"source": "platform", "destination": "ON_02B", "action": "Android"},
            {"source": "ON_02B", "destination": "ON_03E", "action": "I already have an account"},
            {"source": "ON_03E", "destination": "ON_03F", "action": "Show password"},
            {"source": "ON_03E", "destination": "ON_04C", "action": "Forgot password?"},
            {"source": "ON_04C", "destination": "ON_04D", "action": "Send Recovery Email succeeds"},
            {"source": "ON_03E", "destination": "home", "action": "Valid credentials"},
        ],
    }
    dfd_path = tmp_path / "sprocket_test_dfd.json"
    dfd_path.write_text(json.dumps(dfd_payload), encoding="utf-8")

    with SessionLocal() as db:
        import hashlib

        raw_bytes = dfd_path.read_bytes()
        sha = hashlib.sha256(raw_bytes).hexdigest()
        doc = DfdDocument(project_id=pid, name="sprocket_test_dfd")
        db.add(doc)
        db.flush()
        ver = DfdVersion(
            project_id=pid,
            document_id=doc.id,
            version_no=1,
            filename="sprocket_test_dfd.json",
            file_type="json",
            mime_type="application/json",
            size_bytes=len(raw_bytes),
            sha256=sha,
            storage_path=str(dfd_path),
            extraction_status="extracted",
            extraction_method="deterministic_json",
            approval_status="pending",
        )
        db.add(ver)
        db.flush()
        doc.current_version_id = ver.id
        db.commit()

        assert reextract_dfd_version_from_storage(db, ver) is True
        approve_version(db, ver, actor="qa@test.local", accept_suggested=True)

        # Simulate stale pre-existing open clarifications across all bug classes:
        db.add_all(
            [
                QAClarification(
                    project_id=pid,
                    question_key="dfd:mapping:log in form fields filled",
                    category="screen_mapping",
                    question="Which Figma screen does the DFD screen 'Log In - Form Fields Filled' correspond to?",
                    evidence_json=json.dumps({"dfd_screen_name": "Log In - Form Fields Filled"}),
                    status="open",
                ),
                QAClarification(
                    project_id=pid,
                    question_key="dfd:mapping:forgot password email input",
                    category="screen_mapping",
                    question="Which Figma screen does the DFD screen 'Forgot Password Email Input' correspond to?",
                    evidence_json=json.dumps({"dfd_screen_name": "Forgot Password Email Input"}),
                    status="open",
                ),
                QAClarification(
                    project_id=pid,
                    question_key="dfd:mapping:platform",
                    category="screen_mapping",
                    question="Which Figma screen does the DFD screen 'platform' correspond to?",
                    evidence_json=json.dumps({"dfd_screen_name": "platform"}),
                    status="open",
                ),
                QAClarification(
                    project_id=pid,
                    question_key=f"nav-path:unreachable:{ids['ON_03F']}",
                    category="navigation",
                    screen_id=ids["ON_03F"],
                    question="How does navigation reach ON_03F from clean launch?",
                    status="open",
                ),
                QAClarification(
                    project_id=pid,
                    question_key=f"locator:missing_screen:{ids['ON_03D']}",
                    category="locator",
                    screen_id=ids["ON_03D"],
                    question="Keyboard Switch lacks TestID on ON_03D.",
                    status="open",
                ),
                QAClarification(
                    project_id=pid,
                    question_key=f"behavior:splash:{ids['ON_06A']}",
                    category="business_logic",
                    screen_id=ids["ON_06A"],
                    question="How long does Splash remain visible?",
                    status="open",
                ),
                QAClarification(
                    project_id=other_pid,
                    question_key="manual:isolation:1",
                    category="business_logic",
                    question="Sibling project question must remain untouched.",
                    status="open",
                ),
            ]
        )
        db.commit()

    client = TestClient(create_app())
    login_test_client(client)

    resp = client.post(f"/api/clarifications/reevaluate?project_id={pid}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ai_tokens_used"] == 0
    assert body["after"]["clarifications"]["open"] == 1
    assert body["remaining_open_items"][0]["question_key"] == f"behavior:splash:{ids['ON_06A']}"

    with SessionLocal() as db:
        q_on03e = db.scalar(
            select(QAClarification).where(
                QAClarification.project_id == pid,
                QAClarification.question_key == "dfd:mapping:log in form fields filled",
            )
        )
        assert q_on03e.status == "approved"
        assert json.loads(q_on03e.answer_meta_json)["to_screen_id"] == ids["ON_03E"]

        q_on04c = db.scalar(
            select(QAClarification).where(
                QAClarification.project_id == pid,
                QAClarification.question_key == "dfd:mapping:forgot password email input",
            )
        )
        assert q_on04c.status == "approved"
        assert json.loads(q_on04c.answer_meta_json)["to_screen_id"] == ids["ON_04C"]

        q_plat = db.scalar(
            select(QAClarification).where(
                QAClarification.project_id == pid,
                QAClarification.question_key == "dfd:mapping:platform",
            )
        )
        assert q_plat.status == "approved"

        q_unreach = db.scalar(
            select(QAClarification).where(
                QAClarification.project_id == pid,
                QAClarification.question_key == f"nav-path:unreachable:{ids['ON_03F']}",
            )
        )
        assert q_unreach.status == "approved"
        assert "ON_03F" in (q_unreach.answer or "")

        q_kb = db.scalar(
            select(QAClarification).where(
                QAClarification.project_id == pid,
                QAClarification.question_key == f"locator:missing_screen:{ids['ON_03D']}",
            )
        )
        assert q_kb.status == "dismissed"

        q_splash = db.scalar(
            select(QAClarification).where(
                QAClarification.project_id == pid,
                QAClarification.question_key == f"behavior:splash:{ids['ON_06A']}",
            )
        )
        assert q_splash.status == "open"
        assert json.loads(q_splash.evidence_json)["known_destination_screen_id"] == ids["ON_06B"]

        # Approved test case stays approved; draft ON_03F case becomes nav_path complete
        approved_tc = db.scalar(
            select(TestCase).where(TestCase.project_id == pid, TestCase.case_id == "TC-APPROVED-001")
        )
        assert approved_tc.approval_status == "approved"
        draft_tc = db.scalar(
            select(TestCase).where(TestCase.project_id == pid, TestCase.case_id == "TC-DRAFT-ON03F")
        )
        assert json.loads(draft_tc.test_data)["metadata"]["nav_path_status"] == "complete"

        # Sibling project remains untouched
        other_q = db.scalar(
            select(QAClarification).where(
                QAClarification.project_id == other_pid,
                QAClarification.question_key == "manual:isolation:1",
            )
        )
        assert other_q.status == "open"

    # Idempotency check across /sync and /auto-resolve
    r_sync = client.post(f"/api/clarifications/sync?project_id={pid}")
    assert r_sync.status_code == 200
    assert r_sync.json()["open_count"] == 1
    r_auto = client.post(f"/api/clarifications/auto-resolve?project_id={pid}", json={})
    assert r_auto.status_code == 200
    assert r_auto.json()["after"]["clarifications"]["open"] == 1
