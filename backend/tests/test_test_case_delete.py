"""Test case delete API: drafts by default; approved / execution results need explicit flags."""

from __future__ import annotations

import uuid

from sqlalchemy import select

from app.api.routes import _delete_test_cases_impl
from app.database import Base, SessionLocal, engine, init_db
from app.models import ElementCheck, Execution, ExecutionResult, GeneratedScript, Locator, Project, TestCase


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _project(db) -> Project:
    p = Project(name=f"del-{uuid.uuid4().hex[:6]}", slug=f"del-{uuid.uuid4().hex[:6]}")
    db.add(p)
    db.flush()
    return p


def test_delete_draft_case_and_related_rows() -> None:
    with SessionLocal() as db:
        p = _project(db)
        db.add(
            TestCase(
                project_id=p.id,
                case_id="TC-DEL-1",
                title="Draft case",
                module="Auth",
                approval_status="draft",
            )
        )
        db.flush()
        db.add(
            ElementCheck(
                project_id=p.id,
                case_id="TC-DEL-1",
                check_id="CHK-1",
                element_name="btn",
            )
        )
        db.add(
            GeneratedScript(
                project_id=p.id,
                case_id="TC-DEL-1",
                platform="android",
                script_kind="pytest",
                file_path="scripts/tc_del_1.py",
                content_hash="abc123",
            )
        )
        db.add(
            Locator(
                project_id=p.id,
                case_id="TC-DEL-1",
                element_key="btn",
                platform="android",
                strategy="ACCESSIBILITY_ID",
                value="btn",
                source="figma_extracted",
            )
        )
        db.commit()

        result = _delete_test_cases_impl(db, p, ["TC-DEL-1"])
        assert result["deleted_case_ids"] == ["TC-DEL-1"]
        assert result["deleted"]["test_cases"] == 1
        assert result["deleted"]["element_checks"] == 1
        assert result["deleted"]["generated_scripts"] == 1
        assert result["deleted"]["locators_unlinked"] == 1
        assert db.scalar(select(TestCase).where(TestCase.project_id == p.id, TestCase.case_id == "TC-DEL-1")) is None
        loc = db.scalar(select(Locator).where(Locator.project_id == p.id, Locator.element_key == "btn"))
        assert loc is not None and loc.case_id is None


def test_delete_blocks_approved_and_results_without_flags() -> None:
    with SessionLocal() as db:
        p = _project(db)
        db.add_all(
            [
                TestCase(
                    project_id=p.id,
                    case_id="TC-APPR",
                    title="Approved",
                    approval_status="approved",
                ),
                TestCase(
                    project_id=p.id,
                    case_id="TC-RUN",
                    title="Has results",
                    approval_status="draft",
                ),
            ]
        )
        db.flush()
        exe = Execution(
            project_id=p.id,
            run_id=f"run-{uuid.uuid4().hex[:8]}",
            status="completed",
            platform="android",
        )
        db.add(exe)
        db.flush()
        db.add(
            ExecutionResult(
                project_id=p.id,
                execution_id=exe.id,
                case_id="TC-RUN",
                status="failed",
            )
        )
        db.commit()

        blocked = _delete_test_cases_impl(db, p, ["TC-APPR", "TC-RUN"])
        assert blocked["deleted_case_ids"] == []
        assert set(blocked["blocked_case_ids"]) == {"TC-APPR", "TC-RUN"}

        ok = _delete_test_cases_impl(
            db, p, ["TC-APPR", "TC-RUN"], include_approved=True, include_with_results=True
        )
        assert set(ok["deleted_case_ids"]) == {"TC-APPR", "TC-RUN"}
        assert db.scalar(select(TestCase).where(TestCase.project_id == p.id, TestCase.case_id == "TC-APPR")) is None
        assert db.scalar(select(TestCase).where(TestCase.project_id == p.id, TestCase.case_id == "TC-RUN")) is None
