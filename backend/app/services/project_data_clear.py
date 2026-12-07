"""Project-scoped clear of non-Figma module data (shared by the API and admin scripts).

Figma source data (figma_versions, screens, elements, Figma-provenance locators, nav_flows),
project rows, auth/RBAC, app_configs and knowledge records are never deleted here.
"""
from __future__ import annotations

from dataclasses import dataclass, field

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
    "workflow_jobs",
    "orchestration_jobs",
)

DFD_TABLES = frozenset({"dfd_navigation_edges", "dfd_screen_mappings", "dfd_versions", "dfd_documents"})

MODULE_TABLES: dict[str, frozenset[str]] = {
    "figma_flow": frozenset({"workflow_jobs", "orchestration_jobs"}),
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
    "figma_flow": "Figma pipeline / workflow / orchestration job records. Fetched screens, elements, locators and navigation are kept.",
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


def preview_module_clear(db: Session, project_id: int, module: str) -> dict[str, int]:
    tables = _module_tables(module)
    out: dict[str, int] = {}
    for table in DELETE_ORDER:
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
        raise UnknownModule(f"Unknown module '{module}'. Expected one of: {', '.join(MODULE_TABLES)}")
    return MODULE_TABLES[module]


def clear_module_data(db: Session, project_id: int, module: str, *, commit: bool = True) -> ClearSummary:
    """Delete one module's non-Figma rows for ``project_id`` in a single transaction."""
    tables = _module_tables(module)
    summary = ClearSummary(project_id=project_id, module=module)
    try:
        for table in DELETE_ORDER:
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
    return summary
