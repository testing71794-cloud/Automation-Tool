"""P9 Acceptance Suite covering Final Portal Specification (§2–§20).

Tests Figma REST interactions + legacy navigation + diagnostics, QA Clarification workflow,
HTTP 405 Capture Hierarchy fix, project-isolated locator coverage, unified connectivity,
user management, honest pipeline states, clean-state lifecycle, navigation-driven execution
plan builder, SoftAssertionCollector, 10-sheet Excel report, and PostgreSQL Schema v10 DDL.
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.migrations import SCHEMA_VERSION, compile_postgresql_ddl
from app.models import Execution, ExecutionResult, Project, Screen, TestCase
from app.services.clean_state_lifecycle import prepare_clean_app_state
from app.services.figma_api_parse import normalize_figma_node_id, normalize_figma_rest_file
from app.services.reports import generate_all_reports
from app.services.script_helpers_v2 import EXTENDED_HELPERS_MODULE
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _sample_rest_figma_with_interactions() -> dict:
    """Realistic Figma REST JSON using `interactions` (REST), `reactions` (Plugin),
    `transitionNodeID` (legacy), `flowStartingPoints`, and a missing cross-node destination.
    """
    return {
        "name": "Nav Spec Fixture",
        "version": "100",
        "lastModified": "2026-12-06T00:00:00Z",
        "document": {
            "id": "0:0",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "0:1",
                    "name": "Mobile Flows",
                    "type": "CANVAS",
                    "flowStartingPoints": [{"nodeId": "10-1", "name": "Cold Start"}],
                    "prototypeStartNodeID": "10:1",
                    "children": [
                        {
                            "id": "10:1",
                            "name": "Screen/Splash",
                            "type": "FRAME",
                            "interactions": [
                                {
                                    "trigger": {"type": "AFTER_TIMEOUT", "timeout": 1500},
                                    "actions": [
                                        {
                                            "type": "NODE",
                                            "navigation": "NAVIGATE",
                                            "destinationId": "10:2",
                                            "transition": {"type": "DISSOLVE", "duration": 300},
                                        }
                                    ],
                                }
                            ],
                            "children": [
                                {"id": "10:11", "name": "tid:splash_logo", "type": "FRAME", "children": []}
                            ],
                        },
                        {
                            "id": "10:2",
                            "name": "Screen/Onboarding 1",
                            "type": "FRAME",
                            "children": [
                                {
                                    "id": "10:21",
                                    "name": "tid:onboarding_next_btn",
                                    "type": "FRAME",
                                    "interactions": [
                                        {
                                            "trigger": {"type": "ON_CLICK"},
                                            "actions": [
                                                {
                                                    "type": "NODE",
                                                    "navigation": "NAVIGATE",
                                                    "destinationId": "10:3",
                                                    "transition": {"type": "SLIDE_IN", "direction": "LEFT"},
                                                }
                                            ],
                                        }
                                    ],
                                    "children": [],
                                },
                                {
                                    "id": "10:22",
                                    "name": "tid:onboarding_skip_btn",
                                    "type": "FRAME",
                                    "transitionNodeID": "10:4",
                                    "children": [],
                                },
                                {
                                    "id": "10:23",
                                    "name": "tid:broken_link_btn",
                                    "type": "FRAME",
                                    "interactions": [
                                        {
                                            "trigger": {"type": "ON_CLICK"},
                                            "actions": [{"type": "NODE", "navigation": "NAVIGATE", "destinationId": "99:99"}],
                                        }
                                    ],
                                    "children": [],
                                },
                            ],
                        },
                        {
                            "id": "10:3",
                            "name": "Screen/Onboarding 2",
                            "type": "FRAME",
                            "children": [
                                {
                                    "id": "10:31",
                                    "name": "tid:get_started_btn",
                                    "type": "FRAME",
                                    "reactions": [
                                        {
                                            "trigger": {"type": "ON_CLICK"},
                                            "action": {"type": "NODE", "navigation": "NAVIGATE", "destinationId": "10:4"},
                                        }
                                    ],
                                    "children": [],
                                }
                            ],
                        },
                        {
                            "id": "10:4",
                            "name": "Screen/Login",
                            "type": "FRAME",
                            "children": [
                                {"id": "10:41", "name": "tid:login_email_input", "type": "FRAME", "children": []},
                                {"id": "10:42", "name": "tid:login_submit_btn", "type": "FRAME", "children": []},
                            ],
                        },
                    ],
                }
            ],
        },
    }


def test_figma_rest_interactions_legacy_and_diagnostics():
    assert normalize_figma_node_id("10-1") == "10:1"
    assert normalize_figma_node_id(" 10:2 ") == "10:2"

    normalized = normalize_figma_rest_file(_sample_rest_figma_with_interactions(), file_key="TESTKEY123")
    summary = normalized["applicationFlow"]["summary"]
    assert summary["screenCount"] == 4
    assert summary["figmaReactionCount"] == 5  # REST Splash + REST Next + legacy Skip + broken + Plugin Get Started
    assert summary["missingDestinationNodeCount"] == 1
    assert summary["flowStartingPointCount"] == 1
    assert summary["missingDestinationNodes"][0]["destinationNodeId"] == "99:99"

    conns = normalized["applicationFlow"]["connections"]
    resolved_reactions = [c for c in conns if c.get("kind") == "reaction" and c.get("destinationScreenId")]
    assert len(resolved_reactions) == 4  # Splash->Onb1, Onb1->Onb2, Onb1(legacy)->Login, Onb2(plugin)->Login


def test_clean_state_lifecycle_safety_and_strategies():
    # Default Android dry run
    plan = prepare_clean_app_state(
        platform="android",
        device_udid="DEV123",
        app_package="com.example.mobileapp",
        reset_strategy="clean_run_start",
        authorize_device=False,
    )
    assert plan["ok"] is True
    assert plan["executed"] is False
    assert any(s["step"] == "clear_app_data" for s in plan["steps"])

    # Reject protected system package
    try:
        prepare_clean_app_state(
            platform="android",
            device_udid="DEV123",
            app_package="com.android.systemui",
            authorize_device=False,
        )
        assert False, "Should reject system package"
    except ValueError:
        pass

    # preserve_state requires explicit authorization
    try:
        prepare_clean_app_state(
            platform="android",
            device_udid="DEV123",
            app_package="com.example.mobileapp",
            reset_strategy="preserve_state",
            preserve_state_authorized=False,
        )
        assert False, "Should require explicit QA authorization"
    except ValueError:
        pass

    # iOS reports honest platform limitation
    ios_plan = prepare_clean_app_state(
        platform="ios",
        device_udid="IOS-1",
        bundle_id="com.example.mobileapp.ios",
        authorize_device=False,
    )
    assert ios_plan["ok"] is True
    assert "XCUITest" in ios_plan["ios_limitation"]


def test_soft_assertion_collector_in_script_helpers():
    ns: dict = {}
    exec(EXTENDED_HELPERS_MODULE, ns)  # noqa: S102
    Collector = ns["SoftAssertionCollector"]
    col = Collector("Screen/Onboarding", "TC-UI-001")
    col.check("el_1", lambda: True, mandatory=True)
    col.check("el_2", lambda: (_ for _ in ()).throw(AssertionError("Missing label")), mandatory=True)
    col.check("el_3", lambda: True, mandatory=True)
    assert len(col.outcomes) == 3
    assert [o["status"] for o in col.outcomes] == ["passed", "failed", "passed"]
    try:
        col.finalize()
        assert False, "finalize must raise on mandatory failure"
    except AssertionError as exc:
        assert "el_2" in str(exc)


def test_portal_apis_405_fix_clarifications_nav_plan_users_and_reports(tmp_path: Path):
    with TestClient(create_app()) as client:
        login_test_client(client)

        # Ingest our fixture Figma file
        export_path = tmp_path / "nav_fixture.json"
        export_path.write_text(
            json.dumps(normalize_figma_rest_file(_sample_rest_figma_with_interactions(), file_key="TESTKEY123")),
            encoding="utf-8",
        )
        ing = client.post("/api/figma/ingest", json={"path": str(export_path), "seed_nav_flows": True})
        assert ing.status_code == 200, ing.text

        # P1: Navigation Diagnostics, Approve, Import, CSV Report
        diag = client.get("/api/nav-flows/diagnostics")
        assert diag.status_code == 200, diag.text
        assert diag.json()["counts"]["valid_navigation_edges"] >= 3

        appr = client.post("/api/nav-flows/approve", json={"approve_all_resolved": True})
        assert appr.status_code == 200, appr.text
        assert appr.json()["approved"] >= 3

        imp = client.post(
            "/api/nav-flows/import",
            json={"edges": [{"from_screen": "Screen/Login", "to_screen": "Screen/Onboarding 1", "action": "back"}]},
        )
        assert imp.status_code == 200, imp.text
        assert imp.json()["imported_resolved"] == 1

        rep = client.get("/api/nav-flows/report/download")
        assert rep.status_code == 200
        assert "Flow Key,Resolution Status" in rep.text

        # P2: QA Clarifications workflow (sync -> create -> answer+approve -> export)
        sync = client.post("/api/clarifications/sync")
        assert sync.status_code == 200, sync.text
        created_q = client.post(
            "/api/clarifications",
            json={"question": "Confirm splash timeout?", "category": "business_logic", "priority": "high"},
        )
        assert created_q.status_code == 200, created_q.text
        qid = created_q.json()["id"]
        answered = client.post(
            f"/api/clarifications/{qid}/answer",
            json={"answer": "1500ms then navigate to Onboarding 1", "approve": True},
        )
        assert answered.status_code == 200 and answered.json()["status"] == "approved"
        csv_q = client.get("/api/clarifications/export")
        assert csv_q.status_code == 200 and "Confirm splash timeout?" in csv_q.text

        # P0: Locators HTTP 405 fix (POST /api/locators/capture-hierarchy no longer 405)
        cap = client.post(
            "/api/locators/capture-hierarchy",
            json={"platform": "android", "device_udid": "MOCK-1", "authorize_device": False},
        )
        assert cap.status_code == 200, cap.text
        assert cap.json()["authorization_required"] is True

        # P0: Project-isolated locator coverage (must equal DB screens = 4, never global 78)
        locs = client.get("/api/locators?platform=android")
        assert locs.status_code == 200
        assert locs.json()["coverage"]["total_pages"] == 4

        # P0: Unified connectivity (readable driver summary, workers optional)
        conn = client.get("/api/devices/connectivity?platform=android")
        assert conn.status_code == 200
        cj = conn.json()
        assert "execution_mode" in cj and cj["workers"]["optional"] is True

        # P0: Users & Permissions (create -> search -> assign -> update role -> deactivate)
        u_res = client.post(
            "/api/auth/users",
            json={"email": "qa.tester@test.local", "password": "StrongPassword123", "display_name": "QA Tester"},
        )
        assert u_res.status_code == 200, u_res.text
        uid = u_res.json()["id"]
        search_u = client.get("/api/auth/users?q=qa.tester")
        assert search_u.status_code == 200 and len(search_u.json()) == 1
        active_pid = client.get("/api/projects/active").json()["id"]
        m_res = client.post(
            f"/api/auth/projects/{active_pid}/memberships",
            json={"user_email": "qa.tester@test.local", "role_slug": "qa_engineer"},
        )
        assert m_res.status_code == 200, m_res.text
        upd_m = client.patch(
            f"/api/auth/projects/{active_pid}/memberships/{uid}",
            json={"role_slug": "qa_lead"},
        )
        assert upd_m.status_code == 200 and upd_m.json()["role_slug"] == "qa_lead"
        deact = client.patch(f"/api/auth/users/{uid}", json={"is_active": False})
        assert deact.status_code == 200 and deact.json()["is_active"] is False

        # P5: Navigation-Driven Execution Plan Builder
        client.post("/api/test-cases/generate", json={"dry_run": False})
        plan = client.post("/api/execution/plan", json={"platform": "android", "reset_strategy": "clean_run_start"})
        assert plan.status_code == 200, plan.text
        pj = plan.json()
        assert pj["summary"]["journey_count"] >= 1
        assert pj["reset_strategy"] == "clean_run_start"
        # First step in primary journey should start at Splash
        first_step = pj["journeys"][0]["steps"][0]
        assert "Splash" in first_step["screen_name"]

        # P0: False Pipeline Completion Guard
        wf = client.post(
            "/api/workflow/jobs",
            json={"stages": ["figma_fetch", "navigation_resolve", "locator_readiness"], "job_type": "end_to_end"},
        )
        assert wf.status_code == 200, wf.text
        wf_id = wf.json()["job_id"]
        # Wait briefly if async or inspect state
        import time

        for _ in range(25):
            st = client.get(f"/api/workflow/jobs/{wf_id}").json()
            if st["status"] not in ("pending", "running"):
                break
            time.sleep(0.1)
        assert st["status"] != "completed", f"Must not falsely mark incomplete E2E workflow completed: {st}"

        # P8: 10-Sheet Excel Report Verification
        with SessionLocal() as db:
            proj = db.get(Project, active_pid)
            assert proj is not None
            for cid, title in (("TC-UI-001", "Onboarding Screen UI"), ("TC-FUNC-002", "Login Error Check")):
                if not db.query(TestCase).filter(TestCase.project_id == proj.id, TestCase.case_id == cid).first():
                    db.add(TestCase(project_id=proj.id, case_id=cid, module="Onboarding", title=title))
            db.flush()
            ex = Execution(
                project_id=proj.id,
                run_id="run-10sheet-test",
                platform="android",
                device_udid="MOCK-1",
                device_name="Mock Phone",
                status="completed",
                total=2,
                passed=1,
                failed=1,
                blocked=0,
                skipped=0,
                error_infra=0,
                reset_strategy="clean_run_start",
                clean_state_json=json.dumps({"ok": True, "executed": True}),
            )
            db.add(ex)
            db.flush()
            db.add(
                ExecutionResult(
                    project_id=proj.id,
                    execution_id=ex.id,
                    case_id="TC-UI-001",
                    status="passed",
                    expected="All onboarding elements visible",
                    actual="Verified 3/3 elements",
                    step_results_json=json.dumps([{"element_key": "tid:onboarding_next_btn", "status": "passed"}]),
                )
            )
            db.add(
                ExecutionResult(
                    project_id=proj.id,
                    execution_id=ex.id,
                    case_id="TC-FUNC-002",
                    status="failed",
                    failure_kind="assertion",
                    message="Login error text mismatch",
                )
            )
            db.commit()
            db.refresh(ex)
            generate_all_reports(db, ex)
            wb = load_workbook(ex.report_excel)
            assert wb.sheetnames == [
                "Execution Summary",
                "Manual Test Case Results",
                "Screen UI Verification",
                "Navigation Results",
                "Failed Cases",
                "Blocked-Skipped Cases",
                "Device Information",
                "Locator Evidence",
                "QA Clarifications",
                "Logs and Artifacts",
            ]


def test_postgresql_schema_v10_ddl_compiles():
    assert SCHEMA_VERSION >= 10
    stmts = compile_postgresql_ddl()
    joined = "\n".join(stmts)
    assert "qa_clarifications" in joined
    assert "execution_plans" in joined
