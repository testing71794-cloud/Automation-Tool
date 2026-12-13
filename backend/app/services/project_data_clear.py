"""Project-scoped clear of module data (shared by the API and admin scripts).

Default modules keep Figma source data (figma_versions, screens, elements, Figma locators,
nav_flows). The explicit ``figma_inventory`` module deletes that inventory for one project.
Project rows, auth/RBAC, app_configs and knowledge records are never deleted here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import shutil
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.services.dashboard_cache import invalidate_dashboard_cache
from app.services.figma_locator_sync import FIGMA_PROVENANCE_SOURCES

# Child tables precede their parents so deletes succeed with foreign keys enforced.
DELETE_ORDER: tuple[str, ...] = (
    "execution_results",
    "executions",
    "execution_plans",
    "locator_evidence",
    "generated_scripts",
    "element_checks",
    "requirement_mappings",
    "test_suite_imports",
    "test_cases",
    "ai_suggestions",
    "qa_clarifications",
    "dfd_navigation_edges",
    "dfd_screen_mappings",
    "dfd_versions",
    "dfd_documents",
    "device_captured_elements",
    "device_captures",
    "workflow_jobs",
    "orchestration_jobs",
)

# Figma inventory wipe (explicit user/admin action on Figma & Flow → Clear data).
FIGMA_INVENTORY_ORDER: tuple[str, ...] = (
    "locator_evidence",
    "element_checks",
    "device_captured_elements",
    "device_captures",
    "locators",
    "nav_flows",
    "elements",
    "screens",
    "figma_versions",
    "workflow_jobs",
    "orchestration_jobs",
)

DFD_TABLES = frozenset({"dfd_navigation_edges", "dfd_screen_mappings", "dfd_versions", "dfd_documents"})

MODULE_TABLES: dict[str, frozenset[str]] = {
    "figma_flow": frozenset({"workflow_jobs", "orchestration_jobs"}),
    "figma_inventory": frozenset(FIGMA_INVENTORY_ORDER),
    "test_cases": frozenset(
        {
            "execution_results",
            "generated_scripts",
            "element_checks",
            "requirement_mappings",
            "test_suite_imports",
            "test_cases",
        }
    ),
    "locators": frozenset({"locator_evidence"}),
    "scripts": frozenset({"generated_scripts"}),
    "automation_execution": frozenset({"execution_results", "executions", "execution_plans"}),
    "reports": frozenset({"execution_results", "executions"}),
    "dfd": DFD_TABLES,
    "dashboard": frozenset(),
    "all_non_figma": frozenset(DELETE_ORDER),
}

MODULE_DESCRIPTIONS: dict[str, str] = {
    "figma_flow": "Figma pipeline / workflow / orchestration job records only. Screens, elements, locators and navigation are kept.",
    "figma_inventory": (
        "Fetched Figma inventory for this project: screens, elements, locators, nav flows, "
        "Figma snapshots/versions, device-capture rows tied to them, and Figma pipeline jobs. "
        "Test cases / DFD / approvals outside this inventory are kept."
    ),
    "test_cases": "Test cases with approvals, element checks, requirement mappings, suite imports, plus dependent generated scripts and execution results.",
    "locators": "Locator verification evidence, non-Figma locators, and runtime verification status. Figma locators are kept.",
    "scripts": "Generated script records and validation status (script files on disk are kept).",
    "automation_execution": "Executions, execution results and execution plans.",
    "reports": "Execution runs and results that reports are built from (report files on disk are kept).",
    "dfd": "Uploaded DFD documents, versions, extracted navigation edges and screen mappings (DFD files on disk and navigation already applied to nav flows are kept).",
    "dashboard": "Dashboard cache only (no database rows).",
    "all_non_figma": "All non-Figma project data: test cases, approvals, scripts, QA clarifications and AI suggestions, DFD records, execution plans, locator evidence, jobs, executions and results.",
}
LOCATOR_MODULES = frozenset({"locators", "all_non_figma"})

# Admin-only full reset (not exposed via the clear-module API): every non-Figma table plus
# AI history and all Figma source data. Keeps the project row, knowledge_records,
# auth/RBAC (users, roles, project_memberships), app_configs and ai_settings.
FULL_RESET_ORDER: tuple[str, ...] = DELETE_ORDER + (
    "ai_requests",
    "ai_jobs",
    "locators",
    "nav_flows",
    "elements",
    "screens",
    "figma_versions",
)

ACTIVE_JOB_QUERIES: tuple[tuple[str, str, str], ...] = (
    ("workflow_jobs", "job_id", "status IN ('pending', 'running')"),
    ("orchestration_jobs", "job_id", "status IN ('pending', 'running')"),
    ("executions", "run_id", "status IN ('queued', 'running')"),
)


class UnknownModule(ValueError):
    pass


@dataclass
class ActiveJob:
    table: str
    job_id: str


@dataclass
class ClearSummary:
    project_id: int
    module: str
    deleted: dict[str, int] = field(default_factory=dict)
    updated: dict[str, int] = field(default_factory=dict)

    @property
    def total_deleted(self) -> int:
        return sum(self.deleted.values())

    def as_dict(self) -> dict:
        return {
            "project_id": self.project_id,
            "module": self.module,
            "deleted": self.deleted,
            "updated": self.updated,
            "total_deleted": self.total_deleted,
        }


def _table_exists(db: Session, table: str) -> bool:
    from sqlalchemy import inspect

    return inspect(db.get_bind()).has_table(table)


def find_active_job(db: Session, project_id: int) -> ActiveJob | None:
    for table, id_col, cond in ACTIVE_JOB_QUERIES:
        if not _table_exists(db, table):
            continue
        row = db.execute(
            text(f'SELECT "{id_col}" FROM "{table}" WHERE project_id = :pid AND {cond} LIMIT 1'),
            {"pid": project_id},
        ).first()
        if row:
            return ActiveJob(table=table, job_id=str(row[0]))
    return None


def _delete_sequence(module: str) -> tuple[str, ...]:
    if module == "figma_inventory":
        return FIGMA_INVENTORY_ORDER
    if module == "full_reset":
        return FULL_RESET_ORDER
    return DELETE_ORDER


def preview_module_clear(db: Session, project_id: int, module: str) -> dict[str, int]:
    tables = _module_tables(module)
    out: dict[str, int] = {}
    for table in _delete_sequence(module):
        if table in tables and _table_exists(db, table):
            out[table] = int(
                db.execute(
                    text(f'SELECT COUNT(*) FROM "{table}" WHERE project_id = :pid'), {"pid": project_id}
                ).scalar()
                or 0
            )
    return out


def _module_tables(module: str) -> frozenset[str]:
    if module not in MODULE_TABLES:
        raise UnknownModule(f"Unknown module '{module}'. Expected one of: {', '.join(sorted(MODULE_TABLES))}")
    return MODULE_TABLES[module]


def clear_module_data(db: Session, project_id: int, module: str, *, commit: bool = True) -> ClearSummary:
    """Delete one module's rows for ``project_id`` in a single transaction.

    Clears incremental generation source fingerprint when design or test-case data is wiped.
    """
    tables = _module_tables(module)
    summary = ClearSummary(project_id=project_id, module=module)
    try:
        # Null screen FKs on rows we keep (e.g. DFD mappings / QA) before deleting screens.
        if module == "figma_inventory":
            for table, col in (
                ("dfd_screen_mappings", "screen_id"),
                ("dfd_navigation_edges", "source_screen_id"),
                ("dfd_navigation_edges", "target_screen_id"),
                ("qa_clarifications", "screen_id"),
                ("test_cases", "screen_id"),
            ):
                if not _table_exists(db, table):
                    continue
                res = db.execute(
                    text(f'UPDATE "{table}" SET "{col}" = NULL WHERE project_id = :pid AND "{col}" IS NOT NULL'),
                    {"pid": project_id},
                )
                summary.updated[f"{table}.{col}_nulled"] = int(res.rowcount or 0)

        for table in _delete_sequence(module):
            if table not in tables or not _table_exists(db, table):
                continue
            res = db.execute(text(f'DELETE FROM "{table}" WHERE project_id = :pid'), {"pid": project_id})
            summary.deleted[table] = int(res.rowcount or 0)

        if module in LOCATOR_MODULES and _table_exists(db, "locators"):
            figma_sources = tuple(sorted(FIGMA_PROVENANCE_SOURCES))
            params = {"pid": project_id, **{f"s{i}": s for i, s in enumerate(figma_sources)}}
            src_in = ", ".join(f":s{i}" for i in range(len(figma_sources)))
            res = db.execute(
                text(
                    "DELETE FROM locators WHERE project_id = :pid "
                    "AND provenance_status = 'non_figma_unverified' "
                    f"AND (source IS NULL OR source NOT IN ({src_in}))"
                ),
                params,
            )
            summary.deleted["locators_non_figma"] = int(res.rowcount or 0)
            res = db.execute(
                text(
                    "UPDATE locators SET verification_status = 'figma_extracted', last_verified_at = NULL "
                    "WHERE project_id = :pid AND verification_status IS NOT NULL "
                    "AND verification_status != 'figma_extracted' "
                    f"AND source IN ({src_in})"
                ),
                params,
            )
            summary.updated["locators_verification_reset"] = int(res.rowcount or 0)

        if commit:
            db.commit()
        else:
            db.flush()
    except Exception:
        db.rollback()
        raise
    invalidate_dashboard_cache(project_id)
    if module in {"test_cases", "figma_inventory", "figma_flow", "all_non_figma"}:
        from app.services.test_case_incremental import clear_generation_source_fingerprint

        clear_generation_source_fingerprint(db, project_id)
        db.commit()
    return summary


_STALE_APP_CONFIG_KEYS: tuple[str, ...] = (
    "figma_scope_validation_last",
    "figma_readiness_report_last",
    "figma_readiness_last",
    "figma_rate_limit_state",
    "figma_fetch_progress",
)


def cancel_active_project_jobs(db: Session, project_id: int) -> dict[str, int]:
    """Safely cancel any active workflow/orchestration/execution jobs for a project."""
    cancelled: dict[str, int] = {}
    for table, id_col, cond in ACTIVE_JOB_QUERIES:
        if not _table_exists(db, table):
            continue
        res = db.execute(
            text(f'UPDATE "{table}" SET status = \'cancelled\' WHERE project_id = :pid AND {cond}'),
            {"pid": project_id},
        )
        cancelled[table] = int(res.rowcount or 0)
    return cancelled


def cleanup_project_artifacts(db: Session, project: Any, *, data_dir: Path) -> dict[str, Any]:
    """Transactional full cleanup of one project's imported & generated artifacts.

    Cancels active jobs, wipes all Figma/test/DFD/script/report DB rows and project-scoped KB/cache
    entries, and removes on-disk figma/dfd/scripts/reports folders for this project while strictly
    preserving the Project row, Figma credentials, global KB records, and all other projects.
    """
    pid = int(project.id)
    slug = str(project.slug)
    try:
        cancelled_jobs = cancel_active_project_jobs(db, pid)
        reset_summary = full_project_reset(db, pid, commit=False)

        kb_deleted = 0
        if _table_exists(db, "knowledge_records"):
            res = db.execute(
                text(
                    "DELETE FROM knowledge_records "
                    "WHERE project_id = :pid AND (scope IS NULL OR scope = 'project')"
                ),
                {"pid": pid},
            )
            kb_deleted = int(res.rowcount or 0)

        config_deleted = 0
        if _table_exists(db, "app_configs"):
            placeholders = ", ".join(f":k{i}" for i in range(len(_STALE_APP_CONFIG_KEYS)))
            params: dict[str, Any] = {
                "pid": pid,
                **{f"k{i}": k for i, k in enumerate(_STALE_APP_CONFIG_KEYS)},
            }
            res = db.execute(
                text(
                    f"DELETE FROM app_configs WHERE project_id = :pid AND key IN ({placeholders})"
                ),
                params,
            )
            config_deleted = int(res.rowcount or 0)

        db.commit()
    except Exception:
        db.rollback()
        raise

    invalidate_dashboard_cache(pid)

    dirs_cleared: dict[str, int] = {}
    for bucket in (
        "figma",
        "dfd",
        "scripts",
        "generated_scripts",
        "reports",
        "previews",
        "imports",
        "device_evidence",
        "reference_docs",
    ):
        target_dir = data_dir / bucket / slug
        if target_dir.is_dir():
            file_count = sum(1 for p in target_dir.rglob("*") if p.is_file())
            shutil.rmtree(target_dir, ignore_errors=False)
            dirs_cleared[bucket] = file_count
        else:
            dirs_cleared[bucket] = 0

    return {
        "project_id": pid,
        "project_slug": slug,
        "cancelled_jobs": cancelled_jobs,
        "deleted": reset_summary.deleted,
        "total_deleted": reset_summary.total_deleted,
        "project_kb_deleted": kb_deleted,
        "stale_configs_deleted": config_deleted,
        "disk_files_removed": dirs_cleared,
    }


def full_project_reset(db: Session, project_id: int, *, commit: bool = True) -> ClearSummary:
    """Delete all module, AI-history and Figma rows for ``project_id`` in one transaction."""
    summary = ClearSummary(project_id=project_id, module="full_reset")
    try:
        for table in FULL_RESET_ORDER:
            if not _table_exists(db, table):
                continue
            res = db.execute(text(f'DELETE FROM "{table}" WHERE project_id = :pid'), {"pid": project_id})
            summary.deleted[table] = int(res.rowcount or 0)
        if commit:
            db.commit()
        else:
            db.flush()
    except Exception:
        db.rollback()
        raise
    invalidate_dashboard_cache(project_id)
    return summary


_STALE_APP_CONFIG_KEYS: tuple[str, ...] = (
    "figma_scope_validation_last",
    "figma_readiness_report_last",
    "figma_readiness_last",
    "figma_rate_limit_state",
    "figma_fetch_progress",
)


def cancel_active_project_jobs(db: Session, project_id: int) -> dict[str, int]:
    """Safely cancel any active workflow/orchestration/execution jobs for a project."""
    cancelled: dict[str, int] = {}
    for table, id_col, cond in ACTIVE_JOB_QUERIES:
        if not _table_exists(db, table):
            continue
        res = db.execute(
            text(f'UPDATE "{table}" SET status = \'cancelled\' WHERE project_id = :pid AND {cond}'),
            {"pid": project_id},
        )
        cancelled[table] = int(res.rowcount or 0)
    return cancelled


def cleanup_project_artifacts(db: Session, project: Any, *, data_dir: Path) -> dict[str, Any]:
    """Transactional full cleanup of one project's imported & generated artifacts.

    Cancels active jobs, wipes all Figma/test/DFD/script/report DB rows and project-scoped KB/cache
    entries, and removes on-disk figma/dfd/scripts/reports folders for this project while strictly
    preserving the Project row, Figma credentials, global KB records, and all other projects.
    """
    pid = int(project.id)
    slug = str(project.slug)
    try:
        cancelled_jobs = cancel_active_project_jobs(db, pid)
        reset_summary = full_project_reset(db, pid, commit=False)

        kb_deleted = 0
        if _table_exists(db, "knowledge_records"):
            res = db.execute(
                text(
                    "DELETE FROM knowledge_records "
                    "WHERE project_id = :pid AND (scope IS NULL OR scope = 'project')"
                ),
                {"pid": pid},
            )
            kb_deleted = int(res.rowcount or 0)

        config_deleted = 0
        if _table_exists(db, "app_configs"):
            placeholders = ", ".join(f":k{i}" for i in range(len(_STALE_APP_CONFIG_KEYS)))
            params: dict[str, Any] = {
                "pid": pid,
                **{f"k{i}": k for i, k in enumerate(_STALE_APP_CONFIG_KEYS)},
            }
            res = db.execute(
                text(
                    f"DELETE FROM app_configs WHERE project_id = :pid AND key IN ({placeholders})"
                ),
                params,
            )
            config_deleted = int(res.rowcount or 0)

        db.commit()
    except Exception:
        db.rollback()
        raise

    invalidate_dashboard_cache(pid)

    dirs_cleared: dict[str, int] = {}
    for bucket in (
        "figma",
        "dfd",
        "scripts",
        "generated_scripts",
        "reports",
        "previews",
        "imports",
        "device_evidence",
        "reference_docs",
    ):
        target_dir = data_dir / bucket / slug
        if target_dir.is_dir():
            file_count = sum(1 for p in target_dir.rglob("*") if p.is_file())
            shutil.rmtree(target_dir, ignore_errors=False)
            dirs_cleared[bucket] = file_count
        else:
            dirs_cleared[bucket] = 0

    return {
        "project_id": pid,
        "project_slug": slug,
        "cancelled_jobs": cancelled_jobs,
        "deleted": reset_summary.deleted,
        "total_deleted": reset_summary.total_deleted,
        "project_kb_deleted": kb_deleted,
        "stale_configs_deleted": config_deleted,
        "disk_files_removed": dirs_cleared,
    }
