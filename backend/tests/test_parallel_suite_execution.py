"""Regression for independent parallel suite execution (device-level locks only)."""
from __future__ import annotations

import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.models import Execution, ExecutionResult, TestCase
from app.services.appium_session_manager import (
    DeviceBusyError,
    DeviceSlotManager,
    GLOBAL_SLOT_MANAGER,
    ios_derived_data_path,
    partition_cases_for_parallel_workers,
)
from app.services.reports import generate_batch_consolidated_reports
from app.services.script_execution_adapter import (
    ExecutionConflictError,
    _ensure_no_duplicate_active_execution,
    list_active_parallel_runs,
    start_script_adapter_execution,
)
from app.services.projects import create_project
from tests.conftest import login_test_client


@pytest.fixture(autouse=True)
def _clear_slots():
    yield
    for slot in list(GLOBAL_SLOT_MANAGER.list_active_slots()):
        GLOBAL_SLOT_MANAGER.release_slot(slot["udid"], slot.get("run_id"))


def test_device_slot_ports_and_ios_derived_data_unique(tmp_path, monkeypatch):
    monkeypatch.setenv("MAP_IOS_DERIVED_DATA_ROOT", str(tmp_path / "wda"))
    mgr = DeviceSlotManager()
    a = mgr.acquire_slot(udid="AND-1", run_id="run-a", platform="android")
    b = mgr.acquire_slot(udid="AND-2", run_id="run-b", platform="android")
    i1 = mgr.acquire_slot(udid="IOS-1", run_id="run-i1", platform="ios")
    i2 = mgr.acquire_slot(udid="IOS-2", run_id="run-i2", platform="ios")

    assert a.port != b.port
    assert i1.port != i2.port
    assert 8201 <= a.port <= 8299
    assert 8101 <= i1.port <= 8199
    assert i1.derived_data_path and i2.derived_data_path
    assert i1.derived_data_path != i2.derived_data_path
    assert Path(i1.derived_data_path).is_dir()
    assert a.derived_data_path is None

    with pytest.raises(DeviceBusyError):
        mgr.acquire_slot(udid="AND-1", run_id="run-clash", platform="android")

    mgr.release_slot("AND-1", "run-a")
    again = mgr.acquire_slot(udid="AND-1", run_id="run-ok", platform="android")
    assert again.port != b.port


def test_ios_derived_data_path_helper(tmp_path, monkeypatch):
    monkeypatch.setenv("MAP_IOS_DERIVED_DATA_ROOT", str(tmp_path))
    p = ios_derived_data_path("00008030-ABC", "run-xyz")
    assert "00008030" in p
    assert "run-xyz" in p
    assert Path(p).is_dir()


def test_duplicate_guard_is_device_level_only():
    db = SessionLocal()
    try:
        proj = create_project(db, name=f"ParLock-{uuid.uuid4().hex[:6]}", activate=False)
        db.add(
            Execution(
                project_id=proj.id,
                run_id=f"run-{uuid.uuid4().hex[:8]}",
                platform="android",
                device_udid="DEV-A",
                status="running",
                total=1,
            )
        )
        db.commit()
        # Different device / no device / other platform-equivalent UDID → allowed
        _ensure_no_duplicate_active_execution(db, device_udid="DEV-B")
        _ensure_no_duplicate_active_execution(db, device_udid=None)
        with pytest.raises(ExecutionConflictError):
            _ensure_no_duplicate_active_execution(db, device_udid="DEV-A")
    finally:
        db.close()


def test_parallel_android_and_ios_adapter_starts_independent():
    """Prove Android + iOS can start concurrently (mocked runner; no physical devices)."""
    db = SessionLocal()
    try:
        proj = create_project(
            db,
            name=f"ParDual-{uuid.uuid4().hex[:6]}",
            app_package="com.example.android",
            bundle_id="com.example.ios",
            activate=True,
        )
        db.add(
            TestCase(
                project_id=proj.id,
                case_id="PAR-UI-0001",
                title="Parallel smoke",
                approval_status="approved",
                automation_tag="Automatable",
                android_status="automatable",
                ios_status="automatable",
            )
        )
        db.commit()

        fake_plan = {
            "total_selected": 1,
            "executable_count": 1,
            "blocked_count": 0,
            "executable": [
                {
                    "case_id": "PAR-UI-0001",
                    "script_id": 1,
                    "file_path": str(Path("dummy") / "test_par_ui_0001.py"),
                    "platform": "android",
                }
            ],
            "blocked": [],
            "platform_mismatched": [],
        }

        invocations: list[dict] = []

        def fake_runner(script_path: Path, junit_path: Path, **kwargs):
            invocations.append(
                {
                    "udid": kwargs.get("device_udid"),
                    "platform": kwargs.get("platform"),
                    "run_dir": junit_path.parent.parent.name,
                }
            )
            junit_path.parent.mkdir(parents=True, exist_ok=True)
            junit_path.write_text(
                '<?xml version="1.0"?><testsuite tests="1"><testcase name="t" time="0.1"/></testsuite>',
                encoding="utf-8",
            )
            return 0, "1 passed", ""

        with patch(
            "app.services.script_execution_adapter.validate_script_run_plan",
            return_value=fake_plan,
        ), patch(
            "app.services.fixture_resolver.preflight_script_fixtures",
            return_value={"ok": True, "resolved_env": {}},
        ):
            android = start_script_adapter_execution(
                db,
                project_id=proj.id,
                platform="android",
                case_ids=["PAR-UI-0001"],
                device_udid="AND-PAR-1",
                authorize_device=True,
                run_async=False,
                runner=fake_runner,
                batch_id="batch-cross-platform",
            )
            ios_plan = {
                **fake_plan,
                "executable": [{**fake_plan["executable"][0], "platform": "ios"}],
            }
            with patch(
                "app.services.script_execution_adapter.validate_script_run_plan",
                return_value=ios_plan,
            ):
                ios = start_script_adapter_execution(
                    db,
                    project_id=proj.id,
                    platform="ios",
                    case_ids=["PAR-UI-0001"],
                    device_udid="IOS-PAR-1",
                    authorize_device=True,
                    run_async=False,
                    runner=fake_runner,
                    batch_id="batch-cross-platform",
                )

        assert android["run_id"] != ios["run_id"]
        assert {row["udid"] for row in invocations} == {"AND-PAR-1", "IOS-PAR-1"}
        assert {row["platform"] for row in invocations} == {"android", "ios"}

        from sqlalchemy import select

        a_ex = db.scalar(select(Execution).where(Execution.run_id == android["run_id"]))
        i_ex = db.scalar(select(Execution).where(Execution.run_id == ios["run_id"]))
        assert a_ex is not None and i_ex is not None
        assert a_ex.batch_id == "batch-cross-platform"
        assert i_ex.batch_id == "batch-cross-platform"
        assert a_ex.status == "completed"
        assert i_ex.status == "completed"
    finally:
        db.close()


def test_active_runs_api_and_slot_metadata():
    db = SessionLocal()
    live_run_id = None
    try:
        proj = create_project(db, name=f"ParActive-{uuid.uuid4().hex[:6]}", activate=True)
        live_run_id = f"run-{uuid.uuid4().hex[:8]}"
        live = Execution(
            project_id=proj.id,
            run_id=live_run_id,
            platform="android",
            device_udid="AND-LIVE",
            status="running",
            total=3,
            passed=1,
            batch_id="batch-active-meta",
        )
        db.add(live)
        db.commit()
        slot = GLOBAL_SLOT_MANAGER.acquire_slot(udid="AND-LIVE", run_id=live.run_id, platform="android")

        snap = list_active_parallel_runs(db, include_all_projects=True)
        assert snap["total_active"] >= 1
        match = next(i for i in snap["items"] if i["run_id"] == live.run_id)
        assert match["device_udid"] == "AND-LIVE"
        assert match["slot_port"] == slot.port
        assert match["batch_id"] == "batch-active-meta"
        assert match["elapsed_s"] is not None

        client = TestClient(app)
        login_test_client(client)
        r = client.get(f"/api/execution/active?project_id={proj.id}&include_all_projects=true")
        assert r.status_code == 200
        assert any(i["run_id"] == live.run_id for i in r.json()["items"])
    finally:
        if live_run_id:
            GLOBAL_SLOT_MANAGER.release_slot("AND-LIVE", live_run_id)
        db.close()


def test_batch_consolidated_report_android_ios():
    db = SessionLocal()
    try:
        proj = create_project(db, name=f"ParBatch-{uuid.uuid4().hex[:6]}", activate=True)
        batch_id = f"batch-{uuid.uuid4().hex[:8]}"
        db.add(
            TestCase(
                project_id=proj.id,
                case_id="PAR-UI-0099",
                title="batch case",
                approval_status="approved",
                android_status="automatable",
                ios_status="automatable",
            )
        )
        db.flush()
        for plat, udid in (("android", "A1"), ("ios", "I1")):
            ex = Execution(
                project_id=proj.id,
                run_id=f"run-{uuid.uuid4().hex[:8]}",
                platform=plat,
                device_udid=udid,
                status="completed",
                total=1,
                passed=1,
                batch_id=batch_id,
            )
            db.add(ex)
            db.flush()
            db.add(
                ExecutionResult(
                    project_id=proj.id,
                    execution_id=ex.id,
                    case_id="PAR-UI-0099",
                    status="passed",
                )
            )
        db.commit()

        payload = generate_batch_consolidated_reports(db, batch_id=batch_id, project_id=proj.id)
        assert payload["totals"]["runs"] == 2
        assert set(payload["platforms"]) == {"android", "ios"}
        assert Path(payload["report_excel"]).is_file()
        assert Path(payload["report_html"]).is_file()

        client = TestClient(app)
        login_test_client(client)
        r = client.get(f"/api/execution/batch/{batch_id}/report/html?project_id={proj.id}")
        assert r.status_code == 200
        assert "Consolidated Batch Report" in r.text
    finally:
        db.close()


def test_partition_modes_unchanged():
    cases = ["C1", "C2", "C3"]
    matrix = partition_cases_for_parallel_workers(cases, ["D1", "D2"], mode="matrix")
    assert matrix["D1"] == cases and matrix["D2"] == cases
    sharded = partition_cases_for_parallel_workers(cases, ["D1", "D2"], mode="sharded")
    assert sorted(sharded["D1"] + sharded["D2"]) == cases
