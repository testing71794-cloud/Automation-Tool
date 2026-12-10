"""Batch 5 tests: Persistent resumable workflow orchestration, gates, duplicate-job guard, isolation & dashboard."""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import QAClarification, Screen, WorkflowJob
from app.services.dashboard import build_dashboard
from app.services.navigation_completeness import LAUNCH_SCREEN_QUESTION_KEY, apply_nav_path_rule
from app.services.figma_api_parse import normalize_figma_rest_file
from app.services.pipeline_jobs import (
    DuplicateWorkflowJobError,
    approve_workflow_gate,
    start_workflow_job,
)
from app.services.projects import create_project
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _fresh_figma_payload() -> dict:
    return {
        "name": "Fresh Wallet App",
        "version": "1",
        "document": {
            "id": "0:0",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "0:1",
                    "name": "Main",
                    "type": "CANVAS",
                    "children": [
                        {
                            "id": "1:1",
                            "name": "Screen/SignIn",
                            "type": "FRAME",
                            "children": [
                                {"id": "1:2", "name": "tid:signin_email_input", "type": "FRAME"},
                                {
                                    "id": "1:3",
                                    "name": "tid:signin_submit_btn",
                                    "type": "FRAME",
                                    "reactions": [
                                        {
                                            "trigger": {"type": "ON_CLICK"},
                                            "actions": [{"type": "NODE", "navigation": "NAVIGATE", "destinationId": "2:1"}],
                                        }
                                    ],
                                },
                            ],
                        },
                        {
                            "id": "2:1",
                            "name": "Screen/WalletHome",
                            "type": "FRAME",
                            "children": [
                                {"id": "2:2", "name": "tid:wallet_balance_txt", "type": "TEXT", "characters": "$0.00"},
                            ],
                        },
                    ],
                }
            ],
        },
    }


def test_fresh_project_end_to_end_workflow_gates_resume_isolation_and_dashboard(tmp_path: Path, monkeypatch) -> None:
    # Avoid slow adb calls in sandbox during dashboard check
    monkeypatch.setattr("app.services.dashboard.list_android_devices", lambda: [])
    monkeypatch.setattr("app.services.dashboard.list_ios_devices_via_host", lambda: [])

    export_file = tmp_path / "wallet_figma.json"
    export_file.write_text(
        json.dumps(normalize_figma_rest_file(_fresh_figma_payload(), file_key="WALLET_KEY")),
        encoding="utf-8",
    )

    client = TestClient(create_app())
    login_test_client(client)

    with SessionLocal() as db:
        p1 = create_project(db, name="Wallet Project A", activate=True)
        p2 = create_project(db, name="Isolated Project B", activate=False)
        p1_id, p2_id = p1.id, p2.id

        # 1. Start full end-to-end pipeline synchronously — should pause at test_case_approval gate!
        job = start_workflow_job(
            db,
            p1,
            context={
                "figma_export_path": str(export_file),
                "pause_at_approval_gate": True,
                "authorize_device": False,
            },
            idempotency_key="wallet-e2e-1",
            created_by="admin@test.local",
            run_async=False,
        )
        assert job["status"] == "paused"
        assert job["gate"]["kind"] == "test_case_approval"
        assert job["context"]["screen_ids"]
        assert job["context"]["resolved_nav_edges"] >= 1
        job_id = job["job_id"]

        # 2. Duplicate job prevention on same idempotency_key
        try:
            start_workflow_job(
                db,
                p1,
                idempotency_key="wallet-e2e-1",
                run_async=False,
            )
            assert False, "Expected DuplicateWorkflowJobError"
        except DuplicateWorkflowJobError as exc:
            assert exc.existing_job_id == job_id

        # NAV-PATH-001: QA confirms the launch screen, then the rule rewrites the generated cases' paths.
        signin = db.scalar(select(Screen).where(Screen.project_id == p1_id, Screen.name == "Screen/SignIn"))
        db.add(
            QAClarification(
                project_id=p1_id,
                question_key=LAUNCH_SCREEN_QUESTION_KEY,
                category="navigation",
                question="Launch screen?",
                status="approved",
                answer="Screen/SignIn",
                answer_meta_json=json.dumps({"to_screen_id": signin.id}),
            )
        )
        db.commit()
        nav = apply_nav_path_rule(db, p1_id, create_clarifications=False, regenerate_scripts=False)
        assert nav["after"]["blocked_by_qa"] == 0 and nav["after"]["incomplete"] == 0, nav

        # 3. Approve draft test cases gate & resume -> should advance through locators, scripts, validation,
        #    and pause safely at device_execution_authorization gate!
        resumed = approve_workflow_gate(
            db,
            p1_id,
            job_id,
            approve_draft_cases=True,
            user_email="admin@test.local",
            resume=True,
            run_async=False,
        )
        assert resumed["status"] == "paused"
        assert resumed["gate"]["kind"] == "device_execution_authorization"
        assert len(resumed["context"].get("script_ids") or []) >= 1

        # 4. Run report_generate stage independently
        rep_job = start_workflow_job(
            db,
            p1,
            stages=["report_generate"],
            job_type="stage_report",
            run_async=False,
        )
        assert rep_job["status"] == "completed"
        assert rep_job["context"]["report_links"]["coverage_csv"]

        # 5. Dashboard reflects actual DB counts for p1 and zero for isolated p2
        dash_p1 = build_dashboard(db, p1, platform="android")
        dash_p2 = build_dashboard(db, p2, platform="android")
        assert dash_p1.figma_screens == 2
        assert dash_p1.total_cases >= 4
        # Non-speculative cases are approved; speculative grouped drafts stay unapproved per generation_evidence
        assert dash_p1.meta["workflow_counts"]["approved_test_cases"] >= 4
        assert dash_p1.meta["workflow_counts"]["approved_test_cases"] <= dash_p1.total_cases
        assert dash_p1.meta["workflow_counts"]["resolved_nav_edges"] >= 1
        assert dash_p1.meta["workflow_counts"]["locator_tiers"]["figma_extracted"] >= 3
        assert dash_p2.figma_screens == 0
        assert dash_p2.total_cases == 0
        assert dash_p2.meta["workflow_counts"]["active_workflow_jobs"] == 0

    # 6. Project isolation on API: p2 cannot read p1's workflow job!
    r_ok = client.get(f"/api/workflow/jobs/{job_id}", params={"project_id": p1_id})
    assert r_ok.status_code == 200, r_ok.text
    r_iso = client.get(f"/api/workflow/jobs/{job_id}", params={"project_id": p2_id})
    assert r_iso.status_code == 404

    # 7. Cancel paused job via API
    r_cancel = client.post(f"/api/workflow/jobs/{job_id}/cancel", params={"project_id": p1_id})
    assert r_cancel.status_code == 200 and r_cancel.json()["status"] == "cancelled"
