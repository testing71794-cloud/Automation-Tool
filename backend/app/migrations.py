"""In-place SQLite & PostgreSQL-compatible additive migrations for the Mobile Automation Portal.

1. Legacy project-scoping rebuild (SQLite pre-project tables → project_id).
2. Additive Figma/flow, knowledge, orchestration, workers, deployment gates, auth, and workflow tables.
3. Multi-project scale composite indexes and PostgreSQL DDL compatibility verification.

All SQLite mutations that touch portal.db write a timestamped backup first.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import inspect as sa_inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Engine
from sqlalchemy.schema import CreateIndex, CreateTable

from app.config import settings
from app.database import Base

log = logging.getLogger(__name__)

SCHEMA_VERSION = 16

# Parents before children so the rebuilt FK targets exist when children are created.
PROJECT_SCOPED_TABLES = [
    "test_suite_imports",
    "test_cases",
    "element_checks",
    "requirement_mappings",
    "locators",
    "generated_scripts",
    "executions",
    "execution_results",
    "app_configs",
]

FIGMA_PIPELINE_TABLES = [
    "figma_versions",
    "screens",
    "elements",
    "nav_flows",
]

KNOWLEDGE_TABLES = ["knowledge_records"]

ORCHESTRATION_TABLES = ["orchestration_jobs"]

AUTH_TABLES = ["roles", "users", "project_memberships"]

WORKER_TABLES = ["workers", "worker_devices"]

DEVICE_CAPTURE_TABLES = ["device_captures", "device_captured_elements"]

DEPLOYMENT_TABLES = ["deployment_gate_approvals"]

WORKFLOW_TABLES = ["workflow_jobs", "locator_evidence", "qa_clarifications", "execution_plans"]

WORKFLOW_COLUMNS = (
    ("test_cases", "approval_status", "VARCHAR(32) DEFAULT 'draft'"),
    ("test_cases", "approved_by", "VARCHAR(320)"),
    ("test_cases", "approved_at", "TIMESTAMP"),
    ("generated_scripts", "semantic_json", "TEXT"),
    ("executions", "app_build_path", "VARCHAR(1024)"),
    ("executions", "execution_mode", "VARCHAR(64) DEFAULT 'protected_engine'"),
    ("executions", "retry_of_run_id", "VARCHAR(64)"),
    ("executions", "reset_strategy", "VARCHAR(64) DEFAULT 'clean_run_start'"),
    ("executions", "clean_state_json", "TEXT"),
    ("executions", "batch_id", "VARCHAR(64)"),
    ("locators", "figma_file_key", "VARCHAR(128)"),
    ("locators", "figma_version_id", "INTEGER"),
    ("locators", "figma_screen_node_id", "VARCHAR(128)"),
    ("locators", "figma_element_node_id", "VARCHAR(128)"),
    ("locators", "figma_element_name", "VARCHAR(512)"),
    ("locators", "provenance_status", "VARCHAR(32) DEFAULT 'figma_authoritative'"),
)

DFD_TABLES = ["dfd_documents", "dfd_versions", "dfd_navigation_edges", "dfd_screen_mappings", "ai_suggestions"]

DFD_COLUMNS = (
    ("knowledge_records", "kb_category", "VARCHAR(64)"),
    ("knowledge_records", "evidence_json", "TEXT"),
    ("knowledge_records", "applicability_json", "TEXT"),
    ("knowledge_records", "dependency_json", "TEXT"),
    ("knowledge_records", "revalidation_status", "VARCHAR(32) DEFAULT 'current'"),
)

PERFORMANCE_INDEXES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("ix_test_cases_project_status", "test_cases", ("project_id", "android_status", "ios_status")),
    ("ix_test_cases_project_approval", "test_cases", ("project_id", "approval_status")),
    ("ix_locators_project_platform_status", "locators", ("project_id", "platform", "verification_status")),
    ("ix_executions_project_created", "executions", ("project_id", "created_at")),
    ("ix_executions_retry_of_run_id", "executions", ("retry_of_run_id",)),
    ("ix_executions_batch_id", "executions", ("batch_id",)),
    ("ix_executions_status_created", "executions", ("status", "created_at")),
    ("ix_execution_results_project_exec_status", "execution_results", ("project_id", "execution_id", "status")),
    ("ix_nav_flows_project_screens", "nav_flows", ("project_id", "from_screen_id", "to_screen_id")),
    ("ix_workflow_jobs_project_status", "workflow_jobs", ("project_id", "status")),
    ("ix_workflow_jobs_project_created", "workflow_jobs", ("project_id", "created_at")),
    ("ix_locator_evidence_project_locator", "locator_evidence", ("project_id", "locator_id")),
    ("ix_qa_clarifications_project_status", "qa_clarifications", ("project_id", "status")),
    ("ix_execution_plans_project_created", "execution_plans", ("project_id", "created_at")),
    ("ix_screens_project_hierarchy", "screens", ("project_id", "module_name", "flow_order", "screen_order")),
)


def _is_sqlite(engine: Engine) -> bool:
    return engine.dialect.name == "sqlite"


def compile_postgresql_ddl() -> list[str]:
    """Compile all SQLAlchemy table & index DDL against the PostgreSQL dialect (read-only check)."""
    from app import models  # noqa: F401

    pg_dialect = postgresql.dialect()
    statements: list[str] = []
    for table in Base.metadata.sorted_tables:
        statements.append(str(CreateTable(table).compile(dialect=pg_dialect)).strip())
        for index in sorted(table.indexes, key=lambda idx: idx.name or ""):
            statements.append(str(CreateIndex(index).compile(dialect=pg_dialect)).strip())
    return statements

DEFAULT_ROLES = (
    ("administrator", "Administrator"),
    ("qa_lead", "QA Lead"),
    ("qa_engineer", "QA Engineer"),
    ("developer", "Developer"),
    ("viewer", "Viewer"),
)

OPTIONAL_SCREEN_ID_COLUMNS = (
    ("test_cases", "screen_id"),
    ("locators", "screen_id"),
)

OPTIONAL_PROJECT_FIGMA_COLUMNS = (
    ("projects", "figma_file_url", "TEXT"),
    ("projects", "figma_file_key", "VARCHAR(256)"),
    ("screens", "removed_at", "TIMESTAMP"),
    ("screens", "removed_by", "VARCHAR(320)"),
    ("screens", "removed_reason", "TEXT"),
    ("elements", "screen_removed", "BOOLEAN"),
    ("elements", "excluded_from_ui", "BOOLEAN"),
    ("elements", "exclusion_reason", "TEXT"),
    ("locators", "screen_removed", "BOOLEAN"),
    ("nav_flows", "screen_removed", "BOOLEAN"),
    ("test_cases", "sequence_index", "INTEGER"),
    ("test_cases", "sequence_source", "VARCHAR(64)"),
    ("test_cases", "sequence_status", "VARCHAR(32)"),
    ("screens", "module_name", "VARCHAR(256)"),
    ("screens", "module_node_id", "VARCHAR(128)"),
    ("screens", "flow_name", "VARCHAR(256)"),
    ("screens", "flow_node_id", "VARCHAR(128)"),
    ("screens", "flow_order", "INTEGER"),
    ("screens", "screen_order", "INTEGER"),
    ("screens", "design_notes", "TEXT"),
    ("locators", "review_status", "VARCHAR(32)"),
    ("locators", "review_replacement_id", "VARCHAR(256)"),
    ("locators", "review_notes", "TEXT"),
    ("locators", "reviewed_by", "VARCHAR(320)"),
    ("locators", "reviewed_at", "TIMESTAMP"),
)


def _q(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({_q(table)})")]


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        is not None
    )


def legacy_tables(conn: sqlite3.Connection) -> list[str]:
    return [
        t
        for t in PROJECT_SCOPED_TABLES
        if _table_exists(conn, t) and "project_id" not in _columns(conn, t)
    ]


def _backup(conn: sqlite3.Connection, db_file: str | None, tag: str) -> Path | None:
    from app.services.db_backup_policy import automatic_sqlite_backup_enabled, log_skipped_backup

    if not automatic_sqlite_backup_enabled():
        log_skipped_backup(tag)
        return None
    if not db_file:
        return None
    settings.backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = settings.backups_dir / f"{Path(db_file).stem}.{tag}-{stamp}.db"
    target = sqlite3.connect(dest)
    try:
        conn.backup(target)
    finally:
        target.close()
    return dest


def migrate_legacy_tables(engine: Engine, project_id: int) -> dict[str, int]:
    """Rebuild legacy tables with ``project_id``; returns {table: rows_assigned}."""
    if not _is_sqlite(engine):
        return {}
    proxied = engine.raw_connection()
    conn: sqlite3.Connection = proxied.driver_connection  # type: ignore[assignment]
    previous_isolation = conn.isolation_level
    migrated: dict[str, int] = {}
    try:
        pending = legacy_tables(conn)
        if not pending:
            return migrated

        backup = _backup(conn, engine.url.database, "pre-projects")
        log.warning("Project migration: backup written to %s; migrating %s", backup, pending)

        conn.isolation_level = None
        conn.execute("PRAGMA foreign_keys=OFF")
        # Stop RENAME from rewriting REFERENCES clauses in sibling tables to the temp name.
        conn.execute("PRAGMA legacy_alter_table=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name in pending:
                table = Base.metadata.tables[name]
                old_cols = set(_columns(conn, name))
                legacy_name = f"{name}__legacy"
                old_count = conn.execute(f"SELECT COUNT(*) FROM {_q(name)}").fetchone()[0]

                conn.execute(f"ALTER TABLE {_q(name)} RENAME TO {_q(legacy_name)}")
                for _, idx_name, _, origin, _ in conn.execute(
                    f"PRAGMA index_list({_q(legacy_name)})"
                ).fetchall():
                    if origin == "c":
                        conn.execute(f"DROP INDEX {_q(idx_name)}")

                conn.execute(str(CreateTable(table).compile(dialect=engine.dialect)))
                for index in table.indexes:
                    conn.execute(str(CreateIndex(index).compile(dialect=engine.dialect)))

                copy_cols = [c.name for c in table.columns if c.name in old_cols and c.name != "project_id"]
                col_sql = ", ".join(_q(c) for c in copy_cols)
                conn.execute(
                    f"INSERT INTO {_q(name)} (project_id, {col_sql}) "
                    f"SELECT ?, {col_sql} FROM {_q(legacy_name)}",
                    (project_id,),
                )
                new_count = conn.execute(f"SELECT COUNT(*) FROM {_q(name)}").fetchone()[0]
                if new_count != old_count:
                    raise RuntimeError(f"{name}: copied {new_count} rows, expected {old_count}")
                conn.execute(f"DROP TABLE {_q(legacy_name)}")
                migrated[name] = new_count

            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"Foreign key violations after migration: {violations[:10]}")
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.execute("PRAGMA legacy_alter_table=OFF")
            conn.execute("PRAGMA foreign_keys=ON")
        log.warning("Project migration complete: %s", migrated)
        return migrated
    finally:
        conn.isolation_level = previous_isolation
        proxied.close()


def _needs_figma_pipeline(conn: sqlite3.Connection) -> bool:
    for name in FIGMA_PIPELINE_TABLES:
        if not _table_exists(conn, name):
            return True
    for table, column in OPTIONAL_SCREEN_ID_COLUMNS:
        if _table_exists(conn, table) and column not in _columns(conn, table):
            return True
    for table, column, _ctype in OPTIONAL_PROJECT_FIGMA_COLUMNS:
        if _table_exists(conn, table) and column not in _columns(conn, table):
            return True
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0] if row else 0) < SCHEMA_VERSION


def ensure_figma_pipeline_schema(engine: Engine) -> dict[str, object]:
    """Create Figma/NavFlow tables and additive columns without wiping data."""
    if not _is_sqlite(engine):
        return _ensure_non_sqlite_additive(
            engine,
            tables=FIGMA_PIPELINE_TABLES,
            columns=[
                ("test_cases", "screen_id", "INTEGER REFERENCES screens(id)"),
                ("locators", "screen_id", "INTEGER REFERENCES screens(id)"),
                *OPTIONAL_PROJECT_FIGMA_COLUMNS,
            ],
        )
    proxied = engine.raw_connection()
    conn: sqlite3.Connection = proxied.driver_connection  # type: ignore[assignment]
    previous_isolation = conn.isolation_level
    result: dict[str, object] = {"created_tables": [], "added_columns": [], "backup": None}
    try:
        if not _needs_figma_pipeline(conn):
            return result

        backup = _backup(conn, engine.url.database, "pre-figma-pipeline")
        result["backup"] = str(backup) if backup else None
        log.warning("Figma pipeline migration: backup written to %s", backup)

        conn.isolation_level = None
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name in FIGMA_PIPELINE_TABLES:
                if _table_exists(conn, name):
                    continue
                table = Base.metadata.tables[name]
                conn.execute(str(CreateTable(table).compile(dialect=engine.dialect)))
                for index in table.indexes:
                    conn.execute(str(CreateIndex(index).compile(dialect=engine.dialect)))
                result["created_tables"].append(name)  # type: ignore[union-attr]

            for table_name, column in OPTIONAL_SCREEN_ID_COLUMNS:
                if not _table_exists(conn, table_name):
                    continue
                if column in _columns(conn, table_name):
                    continue
                # Nullable additive FK; SQLite cannot easily add FK constraints later.
                conn.execute(
                    f"ALTER TABLE {_q(table_name)} ADD COLUMN {_q(column)} INTEGER "
                    f"REFERENCES screens(id)"
                )
                idx = f"ix_{table_name}_{column}"
                conn.execute(
                    f"CREATE INDEX IF NOT EXISTS {_q(idx)} ON {_q(table_name)} ({_q(column)})"
                )
                result["added_columns"].append(f"{table_name}.{column}")  # type: ignore[union-attr]

            for table_name, column, ctype in OPTIONAL_PROJECT_FIGMA_COLUMNS:
                if not _table_exists(conn, table_name):
                    continue
                if column in _columns(conn, table_name):
                    continue
                conn.execute(f"ALTER TABLE {_q(table_name)} ADD COLUMN {_q(column)} {ctype}")
                result["added_columns"].append(f"{table_name}.{column}")  # type: ignore[union-attr]

            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"Foreign key violations after figma migration: {violations[:10]}")
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        log.warning("Figma pipeline migration complete: %s", result)
        return result
    finally:
        conn.isolation_level = previous_isolation
        proxied.close()


def _ensure_non_sqlite_additive(
    engine: Engine,
    *,
    tables: list[str] | tuple[str, ...] = (),
    columns: list[tuple[str, str, str]] | tuple[tuple[str, str, str], ...] = (),
) -> dict[str, object]:
    """Dialect-safe additive schema upgrade for PostgreSQL / non-SQLite engines."""
    insp = sa_inspect(engine)
    existing_tables = set(insp.get_table_names())
    result: dict[str, object] = {"created_tables": [], "added_columns": [], "backup": None}
    with engine.begin() as conn:
        for name in tables:
            if name in existing_tables:
                continue
            table = Base.metadata.tables[name]
            conn.execute(CreateTable(table, if_not_exists=True))
            for index in table.indexes:
                conn.execute(CreateIndex(index, if_not_exists=True))
            existing_tables.add(name)
            result["created_tables"].append(name)  # type: ignore[union-attr]
        for table_name, column, ctype in columns:
            if table_name not in existing_tables:
                continue
            existing_cols = {c["name"] for c in insp.get_columns(table_name)}
            if column in existing_cols:
                continue
            conn.execute(text(f"ALTER TABLE {_q(table_name)} ADD COLUMN {_q(column)} {ctype}"))
            result["added_columns"].append(f"{table_name}.{column}")  # type: ignore[union-attr]
    return result


def ensure_workflow_schema(engine: Engine) -> dict[str, object]:
    """Additive tables/columns for standalone workflow, approvals, evidence & execution metadata."""
    if not _is_sqlite(engine):
        return _ensure_non_sqlite_additive(engine, tables=WORKFLOW_TABLES, columns=WORKFLOW_COLUMNS)
    proxied = engine.raw_connection()
    conn: sqlite3.Connection = proxied.driver_connection  # type: ignore[assignment]
    previous_isolation = conn.isolation_level
    result: dict[str, object] = {"created_tables": [], "added_columns": [], "backup": None}
    try:
        if not _table_exists(conn, "projects"):
            return result
        missing_tables = [t for t in WORKFLOW_TABLES if not _table_exists(conn, t)]
        missing_cols = [
            (t, c, ctype)
            for t, c, ctype in WORKFLOW_COLUMNS
            if _table_exists(conn, t) and c not in _columns(conn, t)
        ]
        if not missing_tables and not missing_cols:
            return result

        backup = _backup(conn, engine.url.database, "pre-workflow")
        result["backup"] = str(backup) if backup else None
        log.warning("Workflow migration: backup written to %s", backup)

        conn.isolation_level = None
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name in missing_tables:
                table = Base.metadata.tables[name]
                conn.execute(str(CreateTable(table).compile(dialect=engine.dialect)))
                for index in table.indexes:
                    conn.execute(str(CreateIndex(index).compile(dialect=engine.dialect)))
                result["created_tables"].append(name)  # type: ignore[union-attr]
            for table_name, column, ctype in missing_cols:
                conn.execute(f"ALTER TABLE {_q(table_name)} ADD COLUMN {_q(column)} {ctype}")
                result["added_columns"].append(f"{table_name}.{column}")  # type: ignore[union-attr]
            if "test_cases.approval_status" in result["added_columns"]:  # type: ignore[operator]
                conn.execute(
                    "UPDATE test_cases SET approval_status='draft' WHERE approval_status IS NULL"
                )
            if "executions.execution_mode" in result["added_columns"]:  # type: ignore[operator]
                conn.execute(
                    "UPDATE executions SET execution_mode='protected_engine' WHERE execution_mode IS NULL"
                )
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"Foreign key violations after workflow migration: {violations[:10]}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        log.warning("Workflow migration complete: %s", result)
        return result
    finally:
        conn.isolation_level = previous_isolation
        proxied.close()


def ensure_dfd_schema(engine: Engine) -> dict[str, object]:
    """Schema v12 (additive): DFD documents/versions/edges/mappings, AI suggestions, KB lifecycle columns."""
    if not _is_sqlite(engine):
        return _ensure_non_sqlite_additive(engine, tables=DFD_TABLES, columns=DFD_COLUMNS)
    proxied = engine.raw_connection()
    conn: sqlite3.Connection = proxied.driver_connection  # type: ignore[assignment]
    previous_isolation = conn.isolation_level
    result: dict[str, object] = {"created_tables": [], "added_columns": [], "backup": None}
    try:
        if not _table_exists(conn, "projects"):
            return result
        missing_tables = [t for t in DFD_TABLES if not _table_exists(conn, t)]
        missing_cols = [
            (t, c, ctype) for t, c, ctype in DFD_COLUMNS if _table_exists(conn, t) and c not in _columns(conn, t)
        ]
        if not missing_tables and not missing_cols:
            return result

        backup = _backup(conn, engine.url.database, "pre-dfd")
        result["backup"] = str(backup) if backup else None
        log.warning("DFD migration: backup written to %s", backup)

        conn.isolation_level = None
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name in missing_tables:
                table = Base.metadata.tables[name]
                conn.execute(str(CreateTable(table).compile(dialect=engine.dialect)))
                for index in table.indexes:
                    conn.execute(str(CreateIndex(index).compile(dialect=engine.dialect)))
                result["created_tables"].append(name)  # type: ignore[union-attr]
            for table_name, column, ctype in missing_cols:
                conn.execute(f"ALTER TABLE {_q(table_name)} ADD COLUMN {_q(column)} {ctype}")
                result["added_columns"].append(f"{table_name}.{column}")  # type: ignore[union-attr]
            if "knowledge_records.revalidation_status" in result["added_columns"]:  # type: ignore[operator]
                conn.execute(
                    "UPDATE knowledge_records SET revalidation_status='current' WHERE revalidation_status IS NULL"
                )
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"Foreign key violations after DFD migration: {violations[:10]}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        log.warning("DFD migration complete: %s", result)
        return result
    finally:
        conn.isolation_level = previous_isolation
        proxied.close()


AI_TABLES = ["ai_settings", "ai_requests", "ai_jobs"]

AI_SUGGESTION_COLUMNS = (
    ("ai_suggestions", "module", "VARCHAR(64)"),
    ("ai_suggestions", "kind", "VARCHAR(64)"),
    ("ai_suggestions", "target_type", "VARCHAR(64)"),
    ("ai_suggestions", "target_ref", "VARCHAR(256)"),
    ("ai_suggestions", "payload_json", "TEXT"),
    ("ai_suggestions", "provider", "VARCHAR(32)"),
    ("ai_suggestions", "ai_request_id", "INTEGER"),
)


def _rebuild_ai_suggestions(conn: sqlite3.Connection, engine: Engine) -> int:
    """Rebuild ai_suggestions so clarification_id is nullable (module suggestions); rows preserved."""
    table = Base.metadata.tables["ai_suggestions"]
    old_cols = set(_columns(conn, "ai_suggestions"))
    keep = [c.name for c in table.columns if c.name in old_cols]
    ddl = str(CreateTable(table).compile(dialect=engine.dialect))
    ddl = ddl.replace("CREATE TABLE ai_suggestions", "CREATE TABLE ai_suggestions__v13", 1)
    conn.execute(ddl)
    col_sql = ", ".join(_q(c) for c in keep)
    sel_sql = ", ".join("COALESCE(created_at, CURRENT_TIMESTAMP)" if c == "created_at" else _q(c) for c in keep)
    conn.execute(f"INSERT INTO ai_suggestions__v13 ({col_sql}) SELECT {sel_sql} FROM ai_suggestions")
    copied = int(conn.execute("SELECT COUNT(*) FROM ai_suggestions__v13").fetchone()[0])
    if copied != int(conn.execute("SELECT COUNT(*) FROM ai_suggestions").fetchone()[0]):
        raise RuntimeError("ai_suggestions rebuild row count mismatch")
    conn.execute("DROP TABLE ai_suggestions")
    conn.execute("ALTER TABLE ai_suggestions__v13 RENAME TO ai_suggestions")
    for index in table.indexes:
        conn.execute(str(CreateIndex(index).compile(dialect=engine.dialect)))
    return copied


def ensure_ai_schema(engine: Engine) -> dict[str, object]:
    """Schema v13 (additive): AI settings/requests/jobs; ai_suggestions generalized for module suggestions."""
    if not _is_sqlite(engine):
        res = _ensure_non_sqlite_additive(engine, tables=AI_TABLES, columns=AI_SUGGESTION_COLUMNS)
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE ai_suggestions ALTER COLUMN clarification_id DROP NOT NULL"))
        return res
    proxied = engine.raw_connection()
    conn: sqlite3.Connection = proxied.driver_connection  # type: ignore[assignment]
    previous_isolation = conn.isolation_level
    result: dict[str, object] = {"created_tables": [], "rebuilt": None, "backup": None}
    try:
        if not _table_exists(conn, "projects"):
            return result
        missing = [t for t in AI_TABLES if not _table_exists(conn, t)]
        needs_rebuild = False
        if _table_exists(conn, "ai_suggestions"):
            info = {row[1]: row for row in conn.execute("PRAGMA table_info(ai_suggestions)")}
            needs_rebuild = bool(info.get("clarification_id") and info["clarification_id"][3]) or any(
                c not in info for _, c, _ in AI_SUGGESTION_COLUMNS
            )
        if not missing and not needs_rebuild:
            return result
        backup = _backup(conn, engine.url.database, "pre-ai-v13")
        result["backup"] = str(backup) if backup else None
        log.warning("AI schema migration: backup written to %s", backup)
        conn.isolation_level = None
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name in missing:
                table = Base.metadata.tables[name]
                conn.execute(str(CreateTable(table).compile(dialect=engine.dialect)))
                for index in table.indexes:
                    conn.execute(str(CreateIndex(index).compile(dialect=engine.dialect)))
                result["created_tables"].append(name)  # type: ignore[union-attr]
            if needs_rebuild:
                result["rebuilt"] = {"ai_suggestions_rows": _rebuild_ai_suggestions(conn, engine)}
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"Foreign key violations after AI migration: {violations[:10]}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.execute("PRAGMA foreign_keys=ON")
        log.warning("AI schema migration complete: %s", result)
        return result
    finally:
        conn.isolation_level = previous_isolation
        proxied.close()


def ensure_performance_indexes(engine: Engine) -> dict[str, object]:
    """Create composite indexes for multi-project scale (8+ projects, concurrent jobs, history)."""
    created: list[str] = []
    if not _is_sqlite(engine):
        insp = sa_inspect(engine)
        existing_tables = set(insp.get_table_names())
        with engine.begin() as conn:
            for idx_name, table_name, cols in PERFORMANCE_INDEXES:
                if table_name not in existing_tables:
                    continue
                col_sql = ", ".join(_q(c) for c in cols)
                conn.execute(
                    text(f"CREATE INDEX IF NOT EXISTS {_q(idx_name)} ON {_q(table_name)} ({col_sql})")
                )
                created.append(idx_name)
        return {"created_indexes": created}

    proxied = engine.raw_connection()
    conn: sqlite3.Connection = proxied.driver_connection  # type: ignore[assignment]
    try:
        for idx_name, table_name, cols in PERFORMANCE_INDEXES:
            if not _table_exists(conn, table_name):
                continue
            existing_cols = set(_columns(conn, table_name))
            if not set(cols).issubset(existing_cols):
                continue
            existing_idxs = {row[1] for row in conn.execute(f"PRAGMA index_list({_q(table_name)})")}
            if idx_name in existing_idxs:
                continue
            col_sql = ", ".join(_q(c) for c in cols)
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS {_q(idx_name)} ON {_q(table_name)} ({col_sql})"
            )
            created.append(idx_name)
        if created:
            conn.commit()
        return {"created_indexes": created}
    finally:
        proxied.close()


def ensure_knowledge_schema(engine: Engine) -> dict[str, object]:
    """Create knowledge_records table (additive)."""
    if not _is_sqlite(engine):
        return _ensure_non_sqlite_additive(engine, tables=KNOWLEDGE_TABLES)
    proxied = engine.raw_connection()
    conn: sqlite3.Connection = proxied.driver_connection  # type: ignore[assignment]
    previous_isolation = conn.isolation_level
    result: dict[str, object] = {"created_tables": [], "backup": None}
    try:
        missing = [name for name in KNOWLEDGE_TABLES if not _table_exists(conn, name)]
        if not missing:
            return result

        backup = _backup(conn, engine.url.database, "pre-knowledge")
        result["backup"] = str(backup) if backup else None
        log.warning("Knowledge migration: backup written to %s", backup)

        conn.isolation_level = None
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name in missing:
                table = Base.metadata.tables[name]
                conn.execute(str(CreateTable(table).compile(dialect=engine.dialect)))
                for index in table.indexes:
                    conn.execute(str(CreateIndex(index).compile(dialect=engine.dialect)))
                result["created_tables"].append(name)  # type: ignore[union-attr]
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"Foreign key violations after knowledge migration: {violations[:10]}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        log.warning("Knowledge migration complete: %s", result)
        return result
    finally:
        conn.isolation_level = previous_isolation
        proxied.close()


def ensure_device_capture_schema(engine: Engine) -> dict[str, object]:
    """Schema v14 (additive): device-captured screens + elements (QA-approved locator fallback)."""
    if not _is_sqlite(engine):
        return _ensure_non_sqlite_additive(engine, tables=DEVICE_CAPTURE_TABLES)
    proxied = engine.raw_connection()
    conn: sqlite3.Connection = proxied.driver_connection  # type: ignore[assignment]
    previous_isolation = conn.isolation_level
    result: dict[str, object] = {"created_tables": [], "backup": None}
    try:
        if not _table_exists(conn, "projects"):
            return result
        missing = [name for name in DEVICE_CAPTURE_TABLES if not _table_exists(conn, name)]
        if not missing:
            return result
        backup = _backup(conn, engine.url.database, "pre-device-capture")
        result["backup"] = str(backup) if backup else None
        log.warning("Device-capture migration: backup written to %s", backup)
        conn.isolation_level = None
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name in missing:
                table = Base.metadata.tables[name]
                conn.execute(str(CreateTable(table).compile(dialect=engine.dialect)))
                for index in table.indexes:
                    conn.execute(str(CreateIndex(index).compile(dialect=engine.dialect)))
                result["created_tables"].append(name)  # type: ignore[union-attr]
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"Foreign key violations after device-capture migration: {violations[:10]}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        log.warning("Device-capture migration complete: %s", result)
        return result
    finally:
        conn.isolation_level = previous_isolation
        proxied.close()


def ensure_orchestration_schema(engine: Engine) -> dict[str, object]:
    """Create orchestration_jobs table (additive)."""
    if not _is_sqlite(engine):
        return _ensure_non_sqlite_additive(engine, tables=ORCHESTRATION_TABLES)
    proxied = engine.raw_connection()
    conn: sqlite3.Connection = proxied.driver_connection  # type: ignore[assignment]
    previous_isolation = conn.isolation_level
    result: dict[str, object] = {"created_tables": [], "backup": None}
    try:
        missing = [name for name in ORCHESTRATION_TABLES if not _table_exists(conn, name)]
        if not missing:
            return result

        backup = _backup(conn, engine.url.database, "pre-orchestration")
        result["backup"] = str(backup) if backup else None
        log.warning("Orchestration migration: backup written to %s", backup)

        conn.isolation_level = None
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name in missing:
                table = Base.metadata.tables[name]
                conn.execute(str(CreateTable(table).compile(dialect=engine.dialect)))
                for index in table.indexes:
                    conn.execute(str(CreateIndex(index).compile(dialect=engine.dialect)))
                result["created_tables"].append(name)  # type: ignore[union-attr]
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(
                    f"Foreign key violations after orchestration migration: {violations[:10]}"
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        log.warning("Orchestration migration complete: %s", result)
        return result
    finally:
        conn.isolation_level = previous_isolation
        proxied.close()


def ensure_workers_schema(engine: Engine) -> dict[str, object]:
    """Create workers / worker_devices tables (additive, §16 registry)."""
    if not _is_sqlite(engine):
        return _ensure_non_sqlite_additive(engine, tables=WORKER_TABLES)
    proxied = engine.raw_connection()
    conn: sqlite3.Connection = proxied.driver_connection  # type: ignore[assignment]
    previous_isolation = conn.isolation_level
    result: dict[str, object] = {"created_tables": [], "backup": None}
    try:
        missing = [name for name in WORKER_TABLES if not _table_exists(conn, name)]
        if not missing:
            return result

        backup = _backup(conn, engine.url.database, "pre-workers")
        result["backup"] = str(backup) if backup else None
        log.warning("Workers migration: backup written to %s", backup)

        conn.isolation_level = None
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name in missing:
                table = Base.metadata.tables[name]
                conn.execute(str(CreateTable(table).compile(dialect=engine.dialect)))
                for index in table.indexes:
                    conn.execute(str(CreateIndex(index).compile(dialect=engine.dialect)))
                result["created_tables"].append(name)  # type: ignore[union-attr]
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"Foreign key violations after workers migration: {violations[:10]}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        log.warning("Workers migration complete: %s", result)
        return result
    finally:
        conn.isolation_level = previous_isolation
        proxied.close()


def ensure_deployment_gates_schema(engine: Engine) -> dict[str, object]:
    """Create deployment_gate_approvals table (additive, Master Spec §31)."""
    if not _is_sqlite(engine):
        return _ensure_non_sqlite_additive(engine, tables=DEPLOYMENT_TABLES)
    proxied = engine.raw_connection()
    conn: sqlite3.Connection = proxied.driver_connection  # type: ignore[assignment]
    previous_isolation = conn.isolation_level
    result: dict[str, object] = {"created_tables": [], "backup": None}
    try:
        missing = [name for name in DEPLOYMENT_TABLES if not _table_exists(conn, name)]
        if not missing:
            return result

        backup = _backup(conn, engine.url.database, "pre-deployment-gates")
        result["backup"] = str(backup) if backup else None
        log.warning("Deployment gates migration: backup written to %s", backup)

        conn.isolation_level = None
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name in missing:
                table = Base.metadata.tables[name]
                conn.execute(str(CreateTable(table).compile(dialect=engine.dialect)))
                for index in table.indexes:
                    conn.execute(str(CreateIndex(index).compile(dialect=engine.dialect)))
                result["created_tables"].append(name)  # type: ignore[union-attr]
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(
                    f"Foreign key violations after deployment gates migration: {violations[:10]}"
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        log.warning("Deployment gates migration complete: %s", result)
        return result
    finally:
        conn.isolation_level = previous_isolation
        proxied.close()


def _seed_roles(conn: sqlite3.Connection) -> None:
    stamp = datetime.now(timezone.utc).isoformat()
    for slug, display in DEFAULT_ROLES:
        conn.execute(
            "INSERT OR IGNORE INTO roles (slug, display_name, created_at) VALUES (?, ?, ?)",
            (slug, display, stamp),
        )


def ensure_auth_schema(engine: Engine) -> dict[str, object]:
    """Create roles/users/project_memberships (additive) and seed role catalog."""
    if not _is_sqlite(engine):
        res = _ensure_non_sqlite_additive(engine, tables=AUTH_TABLES)
        stamp = datetime.now(timezone.utc)
        with engine.begin() as conn:
            for slug, display in DEFAULT_ROLES:
                conn.execute(
                    text(
                        "INSERT INTO roles (slug, display_name, created_at) "
                        "VALUES (:slug, :display, :stamp) ON CONFLICT (slug) DO NOTHING"
                    ),
                    {"slug": slug, "display": display, "stamp": stamp},
                )
        res["seeded_roles"] = True
        return res
    proxied = engine.raw_connection()
    conn: sqlite3.Connection = proxied.driver_connection  # type: ignore[assignment]
    previous_isolation = conn.isolation_level
    result: dict[str, object] = {"created_tables": [], "backup": None, "seeded_roles": False}
    try:
        missing = [name for name in AUTH_TABLES if not _table_exists(conn, name)]
        needs_role_seed = _table_exists(conn, "roles") and not conn.execute(
            "SELECT 1 FROM roles LIMIT 1"
        ).fetchone()
        if not missing and not needs_role_seed:
            return result

        backup = _backup(conn, engine.url.database, "pre-auth")
        result["backup"] = str(backup) if backup else None
        log.warning("Auth migration: backup written to %s", backup)

        conn.isolation_level = None
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            for name in missing:
                table = Base.metadata.tables[name]
                conn.execute(str(CreateTable(table).compile(dialect=engine.dialect)))
                for index in table.indexes:
                    conn.execute(str(CreateIndex(index).compile(dialect=engine.dialect)))
                result["created_tables"].append(name)  # type: ignore[union-attr]
            if missing or needs_role_seed:
                _seed_roles(conn)
                result["seeded_roles"] = True
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"Foreign key violations after auth migration: {violations[:10]}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        log.warning("Auth migration complete: %s", result)
        return result
    finally:
        conn.isolation_level = previous_isolation
        proxied.close()
