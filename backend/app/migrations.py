"""In-place SQLite migrations for the Mobile Automation Portal.

1. Legacy project-scoping rebuild (pre-project tables → project_id).
2. Additive Figma/flow pipeline tables + optional screen_id columns (schema v2+).

All mutations that touch portal.db write a timestamped backup first.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.engine import Engine
from sqlalchemy.schema import CreateIndex, CreateTable

from app.config import settings
from app.database import Base

log = logging.getLogger(__name__)

SCHEMA_VERSION = 8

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

DEPLOYMENT_TABLES = ["deployment_gate_approvals"]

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


def ensure_knowledge_schema(engine: Engine) -> dict[str, object]:
    """Create knowledge_records table (additive)."""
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


def ensure_orchestration_schema(engine: Engine) -> dict[str, object]:
    """Create orchestration_jobs table (additive)."""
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
