from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import models  # noqa: F401
from app.database import Base
from app.migrations import SCHEMA_VERSION, legacy_tables, migrate_legacy_tables
from app.models import ElementCheck, Execution, ExecutionResult, GeneratedScript, Project
from app.models import TestCase as CaseModel
from app.services.projects import create_project, legacy_owner_project

LEGACY_DDL = """
CREATE TABLE test_cases (
    id INTEGER NOT NULL, case_id VARCHAR(128) NOT NULL, module VARCHAR(256), title VARCHAR(1024),
    expected_result TEXT, is_e2e_flow BOOLEAN NOT NULL, android_status VARCHAR(32) NOT NULL,
    ios_status VARCHAR(32) NOT NULL, has_script BOOLEAN NOT NULL,
    created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL,
    PRIMARY KEY (id), CONSTRAINT uq_test_cases_case_id UNIQUE (case_id)
);
CREATE INDEX ix_test_cases_case_id ON test_cases (case_id);
CREATE TABLE element_checks (
    id INTEGER NOT NULL, case_id VARCHAR(128) NOT NULL, check_id VARCHAR(160) NOT NULL,
    element_name VARCHAR(512),
    PRIMARY KEY (id), CONSTRAINT uq_element_checks_check_id UNIQUE (check_id),
    FOREIGN KEY(case_id) REFERENCES test_cases (case_id)
);
CREATE INDEX ix_element_checks_case_id ON element_checks (case_id);
CREATE TABLE generated_scripts (
    id INTEGER NOT NULL, case_id VARCHAR(128) NOT NULL, platform VARCHAR(16) NOT NULL,
    script_kind VARCHAR(64) NOT NULL, file_path VARCHAR(1024) NOT NULL, content_hash VARCHAR(64) NOT NULL,
    syntax_valid BOOLEAN NOT NULL, generated_at DATETIME NOT NULL, updated_at DATETIME NOT NULL,
    PRIMARY KEY (id), CONSTRAINT uq_script_identity UNIQUE (case_id, platform, script_kind),
    FOREIGN KEY(case_id) REFERENCES test_cases (case_id)
);
CREATE TABLE executions (
    id INTEGER NOT NULL, run_id VARCHAR(64) NOT NULL, platform VARCHAR(16) NOT NULL,
    status VARCHAR(32) NOT NULL, total INTEGER NOT NULL, passed INTEGER NOT NULL, failed INTEGER NOT NULL,
    blocked INTEGER NOT NULL, skipped INTEGER NOT NULL, error_infra INTEGER NOT NULL,
    cancel_requested BOOLEAN NOT NULL, created_at DATETIME NOT NULL, PRIMARY KEY (id)
);
CREATE UNIQUE INDEX ix_executions_run_id ON executions (run_id);
CREATE TABLE execution_results (
    id INTEGER NOT NULL, execution_id INTEGER NOT NULL, case_id VARCHAR(128) NOT NULL,
    status VARCHAR(32) NOT NULL,
    PRIMARY KEY (id), CONSTRAINT uq_execution_case UNIQUE (execution_id, case_id),
    FOREIGN KEY(execution_id) REFERENCES executions (id),
    FOREIGN KEY(case_id) REFERENCES test_cases (case_id)
);
INSERT INTO test_cases VALUES
    (10, 'SENSE-UI-0003', '02 Onboarding', 'Onboarding 1', 'Welcome shown', 0, 'passed', 'pending', 1,
     '2026-12-01', '2026-12-01'),
    (11, 'SENSE-UI-0004', '02 Onboarding', 'Onboarding 2', 'Page 2 shown', 0, 'passed', 'pending', 0,
     '2026-12-01', '2026-12-01');
INSERT INTO element_checks VALUES (1, 'SENSE-UI-0003', 'SENSE-UI-0003-E0001', 'Title');
INSERT INTO generated_scripts VALUES
    (1, 'SENSE-UI-0003', 'android', 'screen_verification', 'x.py', 'h', 1, '2026-12-01', '2026-12-01');
INSERT INTO executions VALUES (1, 'abc123', 'android', 'completed', 2, 2, 0, 0, 0, 0, 0, '2026-12-01');
INSERT INTO execution_results VALUES (1, 1, 'SENSE-UI-0003', 'passed'), (2, 1, 'SENSE-UI-0004', 'passed');
"""


@pytest.fixture()
def legacy_engine():
    path = Path(tempfile.mkdtemp(prefix="map_legacy_")) / "legacy.db"
    raw = sqlite3.connect(path)
    raw.executescript(LEGACY_DDL)
    raw.close()
    eng = create_engine(f"sqlite:///{path.as_posix()}", future=True)

    @event.listens_for(eng, "connect")
    def _fk_on(dbapi_connection, _record) -> None:  # noqa: ANN001
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    yield eng
    eng.dispose()


def _init(eng) -> int:  # noqa: ANN001
    Base.metadata.create_all(bind=eng)
    with Session(eng) as db:
        pid = legacy_owner_project(db).id
    migrate_legacy_tables(eng, pid)
    return pid


def test_legacy_rows_are_assigned_to_hp_sprocket_sense(legacy_engine) -> None:
    pid = _init(legacy_engine)

    with Session(legacy_engine) as db:
        project = db.get(Project, pid)
        assert project.name == "HP Sprocket Sense"
        assert project.is_active is True
        cases = db.scalars(select(CaseModel).order_by(CaseModel.id)).all()
        assert [(c.id, c.case_id, c.project_id) for c in cases] == [
            (10, "SENSE-UI-0003", pid),
            (11, "SENSE-UI-0004", pid),
        ]
        assert cases[0].android_status == "passed" and cases[0].expected_result == "Welcome shown"
        assert [ec.project_id for ec in db.scalars(select(ElementCheck))] == [pid]
        assert [s.project_id for s in db.scalars(select(GeneratedScript))] == [pid]
        assert db.scalar(select(Execution)).project_id == pid
        assert {r.project_id for r in db.scalars(select(ExecutionResult))} == {pid}
        assert cases[0].element_checks[0].check_id == "SENSE-UI-0003-E0001"

    raw = legacy_engine.raw_connection()
    try:
        conn = raw.driver_connection
        assert legacy_tables(conn) == []
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    finally:
        raw.close()

    # Re-running is a no-op.
    assert migrate_legacy_tables(legacy_engine, pid) == {}


def test_case_ids_unique_per_project_after_migration(legacy_engine) -> None:
    pid = _init(legacy_engine)
    with Session(legacy_engine) as db:
        other = create_project(db, name="Other App")
        db.add(CaseModel(project_id=other.id, case_id="SENSE-UI-0003", title="Other"))
        db.add(ElementCheck(project_id=other.id, case_id="SENSE-UI-0003", check_id="SENSE-UI-0003-E0001"))
        db.commit()

        db.add(CaseModel(project_id=pid, case_id="SENSE-UI-0003", title="Dup"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Composite FK: an element check cannot point at a case that only exists in another project.
        db.add(ElementCheck(project_id=other.id, case_id="SENSE-UI-0004", check_id="X-1"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
