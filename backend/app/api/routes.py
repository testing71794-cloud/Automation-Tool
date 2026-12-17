from __future__ import annotations

import asyncio
import json
import logging
import xml.etree.ElementTree as ET
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import DATA_DIR, settings
from app.database import get_db
from app.models import (
    AppConfig,
    Element,
    ElementCheck,
    Execution,
    ExecutionResult,
    GeneratedScript,
    KnowledgeRecord,
    Locator,
    Project,
    Screen,
    TestCase,
    User,
)
from app.schemas import (
    ClearModuleDataRequest,
    DashboardStats,
    DeviceInfo,
    ElementCheckOut,
    ElementOut,
    ExecutionOut,
    ExecutionPrepareRequest,
    ExecutionResultOut,
    ExecutionRetryRequest,
    AutomationIdFeedbackRequest,
    ExecutionStartRequest,
    GenerationReportOut,
    FigmaCheckChangesRequest,
    FigmaConfigOut,
    FigmaConfigUpdate,
    FigmaFetchRequest,
    FigmaIngestRequest,
    FigmaIngestResult,
    FigmaVersionCreate,
    FigmaVersionOut,
    HealthCheckItem,
    HierarchyCaptureRequest,
    ImportResult,
    KnowledgeRecordCreate,
    KnowledgeRecordOut,
    KnowledgeRecordUpdate,
    LocatorBulkVerifyRequest,
    LocatorConflictResolveRequest,
    LocatorCreate,
    LocatorDiscoverRequest,
    LocatorImportRequest,
    LocatorOut,
    LocatorRecoverySuggestRequest,
    LocatorRecoverySuggestResponse,
    LocatorUpdate,
    NavFlowCreate,
    NavFlowClarifyRequest,
    NavFlowGraphOut,
    NavFlowOut,
    OrchestratorJobOut,
    OrchestratorJobStart,
    PipelineRunRequest,
    PreflightResult,
    AcceptanceChecklistOut,
    DeploymentGateApproveRequest,
    DeploymentGatesOut,
    ReadinessOut,
    RequirementMatrixOut,
    ProjectCreate,
    ProjectOut,
    ProjectUpdate,
    ScreenDeletePermanentRequest,
    ScreenOut,
    ScreenPreviewOut,
    ScreenRemoveRequest,
    ScreenRestoreRequest,
    ScriptAdapterStartRequest,
    ScriptGenerateRequest,
    ScriptOut,
    ScriptUpdateRequest,
    TestCaseApproveRequest,
    TestCaseDeleteRequest,
    TestCaseGenerateRequest,
    TestCaseGenerateResult,
    TestCaseOut,
    TestCaseUpdate,
    TraceabilityMatrixOut,
    VerifyLocatorRequest,
    WorkflowGateApproveRequest,
    WorkflowJobResumeRequest,
    WorkflowJobStartRequest,
)
from app.services.dashboard_cache import get_dashboard_stats, invalidate_dashboard_cache
from app.services.generation_report import build_generation_report, write_generation_report_workbook
from app.services.acceptance import build_acceptance_checklist
from app.services.deployment_gates import build_deployment_gates, record_gate_approval
from app.services.readiness import build_readiness_gates
from app.services.requirement_matrix import build_requirement_matrix, write_requirement_matrix_workbook
from app.services.script_readiness import compute_script_readiness
from app.services.portal_reports import (
    LOCATOR_STATUS_LABELS,
    coverage_report,
    locator_report,
    script_validation_report,
    write_csv,
    write_scripts_zip,
)
from app.services.traceability import build_traceability_matrix, write_traceability_workbook
from app.services.devices import (
    dependency_health,
    device_connectivity_summary,
    list_android_devices,
    list_ios_devices_via_host,
    parse_installed_packages,
    preflight,
)
from app.services.figma_changes import check_figma_changes
from app.services.figma_client import (
    fetch_figma_file,
    figma_connection_status,
    get_fetch_progress,
    set_fetch_progress,
    token_status,
    update_project_figma_config,
)
from app.services.worker_registry import list_workers
from app.services.figma_ingest import (
    GlobalLegacySourceRequired,
    create_figma_version,
    ingest_figma_export,
    list_figma_versions,
    reprocess_cached_figma,
)
from app.services.figma_previews import build_screen_preview, enrich_element_previews
from app.services.locator_coverage import build_locator_coverage
from app.services.locator_discovery import discover_and_map
from app.services.locator_management import (
    bulk_verify_locators,
    detect_locator_conflicts,
    discover_missing_locators,
    list_locator_evidence,
    locator_tier,
    record_locator_evidence,
    resolve_locator_conflict,
    summarize_locator_tiers,
)
from app.services.locator_recovery import suggest_recovery_candidates
from app.services.executor import get_progress, request_cancel, start_execution, subscribe_logs
from app.services.importer import import_suite_bytes
from app.services.knowledge import (
    contains_blocked_secrets,
    get_knowledge_record,
    list_knowledge_records,
)
from app.services.nav_flows import (
    build_nav_flow_graph,
    clarify_nav_flow,
    create_nav_flow,
    documented_paths,
    get_nav_flow,
    list_nav_flows,
    rebuild_nav_flows_from_latest_figma,
    seed_nav_flows_from_dfd_map,
)
from app.services.pipeline_jobs import (
    DuplicateWorkflowJobError,
    WORKFLOW_STAGES,
    approve_workflow_gate,
    cancel_workflow_job,
    get_pipeline_job,
    get_workflow_job,
    list_pipeline_jobs,
    list_workflow_jobs,
    resume_workflow_job,
    start_pipeline_job,
    start_workflow_job,
)
from app.services.runtime_orchestrator import (
    cancel_orchestration_job,
    get_orchestration_job,
    start_orchestration_job,
    to_pipeline_job_view,
)
from app.services.projects import (
    ProjectNotFound,
    activate_project,
    create_project,
    project_counts,
    resolve_project,
    update_project,
)
from app.services.script_generator import (
    cleanup_stale_and_duplicate_scripts,
    generate_scripts,
    is_case_manual_only,
    is_script_stale,
    read_script_content,
    update_script_content,
)
from app.services.script_execution_adapter import (
    ExecutionConflictError,
    get_adapter_progress,
    get_script_metrics_summary,
    list_active_parallel_runs,
    list_project_app_builds,
    prepare_execution_handoff,
    resolve_execution_app_config,
    retry_failed_execution,
    save_project_app_build,
    start_script_adapter_execution,
    start_unified_execution,
)
from app.services.fixture_resolver import redact_fixture_values

_logger = logging.getLogger(__name__)


def _raise_execution_http_error(exc: Exception, *, context: str, project_id: int) -> None:
    if isinstance(exc, LookupError):
        raise HTTPException(404, str(exc)) from exc
    if isinstance(exc, ExecutionConflictError):
        raise HTTPException(409, str(exc)) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(400, str(exc)) from exc
    _logger.exception("%s failed (project_id=%s)", context, project_id)
    safe_msg = redact_fixture_values(str(exc) or "Unexpected backend error during execution initiation", {})
    raise HTTPException(500, detail=f"{context} failed ({type(exc).__name__}): {safe_msg[:400]}") from exc
from app.services.test_case_export import (
    MASTER_SPEC_EXCEL_COLUMNS,
    filter_test_case_query_by_scenario_type,
    test_case_list_query,
    test_case_scenario_type,
    write_test_cases_workbook,
)
from app.services.test_generator import approve_test_cases, generate_test_cases
from app.automation.session import SessionRequest, session_manager
from app.auth.deps import enforce_route_auth, get_current_user
from app.auth.service import is_platform_admin
from app.auth.service import accessible_project_ids, is_platform_admin, user_can
from app.models import User
from app.services.project_data_clear import (
    MODULE_DESCRIPTIONS,
    UnknownModule,
    clear_module_data,
    find_active_job,
    preview_module_clear,
)
from app.services.screen_removal import (
    PermanentDeleteBlocked,
    ScreenRemovalError,
    delete_screens_permanently,
    remove_screens,
    removal_preview,
    restore_screens,
)
from app.models.removal_filter import INCLUDE_REMOVED

router = APIRouter(dependencies=[Depends(enforce_route_auth)])


def current_project(
    project_id: int | None = Query(None, description="Project scope; defaults to the active project"),
    db: Session = Depends(get_db),
) -> Project:
    try:
        return resolve_project(db, project_id)
    except ProjectNotFound as exc:
        raise HTTPException(404, f"Project {project_id} not found") from exc


def path_project(project_id: int, db: Session = Depends(get_db)) -> Project:
    try:
        return resolve_project(db, project_id)
    except ProjectNotFound as exc:
        raise HTTPException(404, f"Project {project_id} not found") from exc


def _project_out(db: Session, project: Project) -> ProjectOut:
    out = ProjectOut.model_validate(project)
    out.counts = project_counts(db, project.id)
    return out


def _scoped_case(db: Session, project: Project, case_id: str) -> TestCase:
    row = db.scalar(select(TestCase).where(TestCase.project_id == project.id, TestCase.case_id == case_id))
    if not row:
        raise HTTPException(404, f"Test case {case_id} not found in project {project.name}")
    return row


def _scoped_locator(db: Session, project: Project, locator_id: int) -> Locator:
    row = db.get(Locator, locator_id)
    if not row or row.project_id != project.id:
        raise HTTPException(404, "Locator not found")
    return row


def _refresh_platform_eligibility(db: Session, project_id: int) -> None:
    """Refresh cached/scalar eligibility after locator mappings change; each platform is evaluated independently."""
    from app.services.automation_eligibility import recalculate_project_eligibility

    recalculate_project_eligibility(db, project_id)


def _scoped_script(db: Session, project: Project, script_id: int) -> GeneratedScript:
    row = db.get(GeneratedScript, script_id)
    if not row or row.project_id != project.id:
        raise HTTPException(404, "Script not found")
    return row


def _script_out(
    db: Session,
    row: GeneratedScript,
    *,
    content: str | None = None,
    tc: TestCase | None = None,
    readiness_status: str | None = None,
) -> ScriptOut:
    item = ScriptOut.model_validate(row)
    item.readiness_status = readiness_status or compute_script_readiness(db, row).value
    case_obj = tc
    if case_obj is None:
        case_obj = db.scalar(
            select(TestCase).where(TestCase.project_id == row.project_id, TestCase.case_id == row.case_id)
        )
    if case_obj is not None:
        item.module = case_obj.module
        item.case_title = case_obj.title
        item.sequence_index = case_obj.sequence_index
        item.automation_tag = case_obj.automation_tag
        item.manual_only = is_case_manual_only(case_obj)
        item.is_stale = is_script_stale(case_obj, row)
    if content is not None:
        item.content = content
    return item


def _scoped_execution(db: Session, project: Project, run_id: str) -> Execution:
    row = db.scalar(select(Execution).where(Execution.run_id == run_id, Execution.project_id == project.id))
    if not row:
        raise HTTPException(404, "Execution not found")
    return row


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "app": settings.app_name}


@router.get("/health/dependencies", response_model=list[HealthCheckItem])
def health_dependencies() -> list[HealthCheckItem]:
    return dependency_health()


@router.get("/projects", response_model=list[ProjectOut])
def list_projects(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> list[ProjectOut]:
    allowed = accessible_project_ids(db, user)
    stmt = select(Project).order_by(Project.name)
    if allowed is not None:
        if not allowed:
            return []
        stmt = stmt.where(Project.id.in_(allowed))
    rows = db.scalars(stmt).all()
    return [_project_out(db, p) for p in rows]


@router.get("/projects/active", response_model=ProjectOut)
def get_active(project: Project = Depends(current_project), db: Session = Depends(get_db)) -> ProjectOut:
    return _project_out(db, project)


@router.post("/projects", response_model=ProjectOut)
def add_project(payload: ProjectCreate, db: Session = Depends(get_db)) -> ProjectOut:
    try:
        project = create_project(
            db,
            name=payload.name,
            description=payload.description,
            app_package=payload.app_package,
            bundle_id=payload.bundle_id,
            figma_file_url=payload.figma_file_url,
            figma_file_key=payload.figma_file_key,
            activate=payload.activate,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return _project_out(db, project)


@router.post("/projects/{project_id}/activate", response_model=ProjectOut)
def set_active_project(project_id: int, db: Session = Depends(get_db)) -> ProjectOut:
    try:
        project = activate_project(db, project_id)
    except ProjectNotFound as exc:
        raise HTTPException(404, f"Project {project_id} not found") from exc
    invalidate_dashboard_cache(project_id)
    return _project_out(db, project)


@router.patch("/projects/{project_id}", response_model=ProjectOut)
def patch_project_route(
    project_id: int,
    payload: ProjectUpdate,
    db: Session = Depends(get_db),
) -> ProjectOut:
    """Update project metadata or archive/unarchive a project without deleting records."""
    try:
        project = update_project(db, project_id, **payload.model_dump(exclude_unset=True))
    except ProjectNotFound as exc:
        raise HTTPException(404, f"Project {project_id} not found") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    invalidate_dashboard_cache(project.id)
    return _project_out(db, project)


@router.get("/projects/{project_id}/hard-delete/preview")
def preview_hard_delete_project_route(
    project_id: int,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Preview every table row count and disk directory that will be permanently deleted."""
    from app.services.projects import preview_hard_delete_project

    try:
        return preview_hard_delete_project(db, project_id)
    except ProjectNotFound as exc:
        raise HTTPException(404, f"Project {project_id} not found") from exc


@router.delete("/projects/{project_id}")
def hard_delete_project_route(
    project_id: int,
    confirm: str | None = Query(default=None),
    delete_files: bool = Query(default=True),
    payload: dict[str, Any] | None = Body(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Permanently delete a project and all associated database records & project artifact folders."""
    from app.services.projects import ProjectHasActiveJob, hard_delete_project

    confirm_val = (confirm or (payload or {}).get("confirm") or "").strip()
    if confirm_val != "DELETE":
        raise HTTPException(400, "Type DELETE to confirm permanent project deletion")
    del_files = bool((payload or {}).get("delete_files", delete_files)) if payload else delete_files
    create_backup = bool((payload or {}).get("create_backup", False)) if payload else False
    try:
        return hard_delete_project(db, project_id, delete_files=del_files, create_backup=create_backup)
    except ProjectNotFound as exc:
        raise HTTPException(404, f"Project {project_id} not found") from exc
    except ProjectHasActiveJob as exc:
        raise HTTPException(
            409,
            {"message": str(exc), "job_id": exc.job_id, "table": exc.table},
        ) from exc


def _clear_data_project(db: Session, user: User, project_id: int) -> Project:
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(404, f"Project {project_id} not found")
    if not user_can(db, user, "projects:clear_data", project_id=project_id):
        raise HTTPException(403, "Only administrators or the project QA lead can clear project data")
    return project


@router.get("/projects/{project_id}/clear-module-data/preview")
def preview_clear_module_data(
    project_id: int,
    module: str = Query(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    _clear_data_project(db, user, project_id)
    try:
        counts = preview_module_clear(db, project_id, module)
    except UnknownModule as exc:
        raise HTTPException(400, str(exc)) from exc
    active = find_active_job(db, project_id)
    return {
        "project_id": project_id,
        "module": module,
        "description": MODULE_DESCRIPTIONS[module],
        "counts": counts,
        "active_job": {"table": active.table, "job_id": active.job_id} if active else None,
    }


@router.post("/projects/{project_id}/clear-module-data")
def clear_module_data_route(
    project_id: int,
    payload: ClearModuleDataRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Delete one module's data for a single project.

    Most modules keep Figma inventory. Module ``figma_inventory`` explicitly deletes
    screens, elements, locators, nav flows and Figma snapshots for this project only.
    """
    _clear_data_project(db, user, project_id)
    if payload.confirm != "CLEAR":
        raise HTTPException(400, "Type CLEAR to confirm")
    active = find_active_job(db, project_id)
    if active:
        raise HTTPException(
            409,
            {
                "message": f"A job is running for this project ({active.table} {active.job_id}); wait for it to finish or cancel it first.",
                "job_id": active.job_id,
                "table": active.table,
            },
        )
    try:
        summary = clear_module_data(db, project_id, payload.module)
    except UnknownModule as exc:
        raise HTTPException(400, str(exc)) from exc
    return summary.as_dict()


def _screen_admin_project(db: Session, user: User, project_id: int, permission: str) -> Project:
    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(404, f"Project {project_id} not found")
    if not user_can(db, user, permission, project_id=project_id):
        raise HTTPException(
            403,
            "Only administrators or the project QA lead can delete screens permanently"
            if permission == "screens:delete"
            else "You do not have permission to remove screens in this project",
        )
    return project


def _active_screen_job(db: Session, project_id: int) -> dict[str, str] | None:
    from sqlalchemy import text

    active = find_active_job(db, project_id)
    if active:
        return {"table": active.table, "job_id": active.job_id}
    row = db.execute(
        text("SELECT id FROM ai_jobs WHERE project_id = :pid AND status IN ('queued', 'running') LIMIT 1"),
        {"pid": project_id},
    ).first()
    return {"table": "ai_jobs", "job_id": str(row[0])} if row else None


def _refuse_if_job_running(db: Session, project_id: int) -> None:
    active = _active_screen_job(db, project_id)
    if active:
        raise HTTPException(
            409,
            {
                "message": f"A job is running for this project ({active['table']} {active['job_id']}); wait for it to finish or cancel it first.",
                **active,
            },
        )


@router.get("/projects/{project_id}/screens/remove-preview")
def screens_remove_preview(
    project_id: int,
    screen_ids: str = Query(..., description="Comma-separated screen ids"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Impact summary (elements, locators, nav edges, test cases, QA, DFD mappings) before remove/delete."""
    _screen_admin_project(db, user, project_id, "screens:remove")
    try:
        ids = [int(x) for x in screen_ids.split(",") if x.strip()]
        out = removal_preview(db, project_id, ids)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    out["active_job"] = _active_screen_job(db, project_id)
    out["can_delete_permanently"] = user_can(db, user, "screens:delete", project_id=project_id)
    return out


@router.post("/projects/{project_id}/screens/remove")
def screens_remove(
    project_id: int,
    payload: ScreenRemoveRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Soft-remove screens: hidden everywhere, rows kept, re-import will not bring them back."""
    _screen_admin_project(db, user, project_id, "screens:remove")
    _refuse_if_job_running(db, project_id)
    try:
        return remove_screens(db, project_id, payload.screen_ids, user=user.email, reason=payload.reason)
    except ScreenRemovalError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/projects/{project_id}/screens/restore")
def screens_restore(
    project_id: int,
    payload: ScreenRestoreRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    _screen_admin_project(db, user, project_id, "screens:remove")
    _refuse_if_job_running(db, project_id)
    try:
        return restore_screens(db, project_id, payload.screen_ids)
    except ScreenRemovalError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/projects/{project_id}/screens/delete-permanent")
def screens_delete_permanent(
    project_id: int,
    payload: ScreenDeletePermanentRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Permanently delete removed screens; blocked while approved test cases reference them."""
    _screen_admin_project(db, user, project_id, "screens:delete")
    if payload.confirm != "DELETE":
        raise HTTPException(400, "Type DELETE to confirm")
    _refuse_if_job_running(db, project_id)
    try:
        return delete_screens_permanently(
            db, project_id, payload.screen_ids, include_draft_cases=payload.include_draft_cases
        )
    except ScreenRemovalError as exc:
        raise HTTPException(400, str(exc)) from exc
    except PermanentDeleteBlocked as exc:
        raise HTTPException(
            409,
            {
                "message": exc.message,
                "approved_cases": exc.approved_cases,
                "draft_cases": exc.draft_cases,
                "draft_cases_with_results": exc.draft_cases_with_results,
            },
        ) from exc


@router.get("/system/database-health")
def get_database_health(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Read-only database health & PostgreSQL readiness snapshot for Settings & Admin."""
    from sqlalchemy import inspect as sa_inspect, text
    from app.database import engine
    from app.migrations import SCHEMA_VERSION, compile_postgresql_ddl

    insp = sa_inspect(engine)
    tables = sorted(insp.get_table_names())
    dialect = engine.dialect.name
    fk_ok = True
    integrity = "ok"
    if dialect == "sqlite":
        fk_ok = len(db.execute(text("PRAGMA foreign_key_check")).fetchall()) == 0
        row = db.execute(text("PRAGMA quick_check")).fetchone()
        integrity = str(row[0]) if row else "unknown"
    backups = (
        sorted(settings.backups_dir.glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
        if settings.backups_dir.is_dir()
        else []
    )
    pg_ddl = compile_postgresql_ddl()
    return {
        "dialect": dialect,
        "schema_version": SCHEMA_VERSION,
        "table_count": len(tables),
        "tables": tables,
        "foreign_keys_ok": fk_ok,
        "integrity": integrity,
        "backup_count": len(backups),
        "latest_backup": backups[0].name if backups else None,
        "postgresql_ddl_ready": len(pg_ddl) >= 20,
        "postgresql_ddl_statements": len(pg_ddl),
        "project_count": int(db.scalar(select(func.count()).select_from(Project)) or 0),
    }


@router.get("/dashboard", response_model=DashboardStats)
def dashboard(
    platform: str = "android",
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> DashboardStats:
    return get_dashboard_stats(db, project, platform=platform)


@router.get("/readiness", response_model=ReadinessOut)
def get_readiness(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> ReadinessOut:
    return ReadinessOut.model_validate(build_readiness_gates(db, project))


@router.get("/deployment/gates", response_model=DeploymentGatesOut)
def get_deployment_gates(db: Session = Depends(get_db)) -> DeploymentGatesOut:
    return DeploymentGatesOut.model_validate(build_deployment_gates(db))


@router.post("/deployment/gates/{gate_number}/approve")
def approve_deployment_gate(
    gate_number: int,
    payload: DeploymentGateApproveRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, object]:
    if gate_number not in (5, 6):
        raise HTTPException(400, "Only gates 5 and 6 accept administrator sign-off")
    if not is_platform_admin(user, db):
        raise HTTPException(403, "Administrator required")
    row = record_gate_approval(
        db,
        gate_number=gate_number,
        approved_by_user_id=user.id,
        notes=payload.notes,
        evidence_ref=payload.evidence_ref,
    )
    return {"status": "ok", "gate_number": row.gate_number, "approved_at": row.approved_at.isoformat()}


@router.get("/acceptance/checklist", response_model=AcceptanceChecklistOut)
def get_acceptance_checklist(db: Session = Depends(get_db)) -> AcceptanceChecklistOut:
    return AcceptanceChecklistOut.model_validate(build_acceptance_checklist(db))


@router.get("/requirements/matrix", response_model=RequirementMatrixOut)
def get_requirement_matrix() -> RequirementMatrixOut:
    return RequirementMatrixOut.model_validate(build_requirement_matrix())


@router.get("/requirements/matrix/excel")
def download_requirement_matrix_excel() -> FileResponse:
    out = DATA_DIR / "artifacts" / "requirement_matrix.xlsx"
    write_requirement_matrix_workbook(out)
    return FileResponse(out, filename="requirement-completeness-matrix.xlsx")


@router.get("/traceability/matrix", response_model=TraceabilityMatrixOut)
def get_traceability_matrix(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> TraceabilityMatrixOut:
    return TraceabilityMatrixOut.model_validate(build_traceability_matrix(db, project.id, project.name))


@router.get("/traceability/matrix/excel")
def download_traceability_matrix_excel(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> FileResponse:
    out = DATA_DIR / "artifacts" / f"rtm_p{project.id}.xlsx"
    write_traceability_workbook(db, project.id, out)
    return FileResponse(out, filename=f"{project.slug}-traceability-matrix.xlsx")


@router.get("/reports/generation", response_model=GenerationReportOut)
def get_generation_report(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> GenerationReportOut:
    return GenerationReportOut.model_validate(build_generation_report(db, project.id, project.name))


@router.get("/reports/generation/download")
def download_generation_report(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> FileResponse:
    report = build_generation_report(db, project.id, project.name)
    out = DATA_DIR / "artifacts" / f"generation_report_p{project.id}.xlsx"
    write_generation_report_workbook(report, out)
    return FileResponse(out, filename=f"{project.slug}-generation-report.xlsx")


@router.get("/reports/coverage")
def get_coverage_report(
    screen_ids: str | None = Query(None, description="Comma-separated screen ids; omit for all screens"),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return coverage_report(db, project.id, _parse_ids(screen_ids) or None)


@router.get("/reports/approved-coverage")
def get_approved_coverage(project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.approved_coverage import approved_coverage
    return approved_coverage(db, project.id)


@router.get("/reports/coverage/download")
def download_coverage_report(
    project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> FileResponse:
    report = coverage_report(db, project.id)
    rows = [
        [dim, r["item_id"], r["screen_id"], r["label"], r["state"]]
        for dim, items in report["dimension_items"].items()
        for r in items
    ]
    out = write_csv(
        DATA_DIR / "artifacts" / f"coverage_report_p{project.id}.csv",
        ["dimension", "item_id", "screen_id", "label", "state"],
        rows,
    )
    return FileResponse(out, filename=f"{project.slug}-coverage-report.csv")


@router.get("/reports/locators")
def get_locator_report(project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    return locator_report(db, project.id)


@router.get("/reports/locators/download")
def download_locator_report(
    project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> FileResponse:
    rows = [
        [
            r.id, r.case_id, r.element_key, r.platform, r.strategy, r.value, r.screen_id,
            r.verification_status, LOCATOR_STATUS_LABELS.get(r.verification_status, r.verification_status),
            r.last_verified_at.isoformat() if r.last_verified_at else "",
        ]
        for r in db.scalars(select(Locator).where(Locator.project_id == project.id).order_by(Locator.id)).all()
    ]
    out = write_csv(
        DATA_DIR / "artifacts" / f"locator_report_p{project.id}.csv",
        ["id", "case_id", "element_key", "platform", "strategy", "value", "screen_id", "status", "status_label", "last_verified_at"],
        rows,
    )
    return FileResponse(out, filename=f"{project.slug}-locator-report.csv")


@router.get("/reports/scripts")
def get_script_report(
    platform: str | None = None, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return script_validation_report(db, project.id, platform=platform, simulate=False)


@router.get("/reports/scripts/download")
def download_script_report(
    platform: str | None = None,
    ids: str | None = Query(None, description="Comma-separated script ids"),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> Response:
    import csv
    import io

    script_ids = _parse_ids(ids)
    if ids is not None and not script_ids:
        raise HTTPException(400, "Select at least one script")
    report = script_validation_report(db, project.id, platform=platform, script_ids=script_ids or None)
    rows = [
        [
            i["script_id"],
            i["case_id"],
            i["platform"],
            i["syntax_valid"],
            i["syntax_message"],
            i["readiness_status"],
            " | ".join(i["issues"]),
            i.get("logic_valid"),
            i.get("offline_simulation_passed"),
            i.get("validation_status"),
            " | ".join(
                f"{d.get('code')}@L{d.get('line') or '?'}: {d.get('message')}"
                for d in (i.get("defects") or [])
            ),
        ]
        for i in report["items"]
    ]
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        [
            "script_id",
            "case_id",
            "platform",
            "syntax_valid",
            "syntax_message",
            "readiness_status",
            "issues",
            "logic_valid",
            "offline_simulation_passed",
            "validation_status",
            "defects",
        ]
    )
    writer.writerows(rows)
    return Response(
        output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{project.slug}-script-validation.csv"'},
    )


@router.get("/test-cases", response_model=dict[str, Any])
def list_test_cases(
    q: str | None = None,
    module: str | None = None,
    figma_flow: str | None = None,
    approval_status: str | None = None,
    status: str | None = None,
    platform: str = "android",
    test_type: str | None = None,
    scenario_type: str | None = None,
    priority: str | None = None,
    has_script: bool | None = None,
    sequence_status: str | None = None,
    automation_eligible: bool | None = None,
    lifecycle: str = "active",
    sort: str = "sequence",
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.script_generator import is_case_manual_only, is_script_stale

    screens_by_id = {
        s.id: s
        for s in db.scalars(
            select(Screen).where(Screen.project_id == project.id, Screen.removed_at.is_(None))
        ).all()
    }
    legacy_order = (TestCase.dfd_order, TestCase.serial_no, TestCase.case_id)
    order = (
        legacy_order
        if sort == "legacy"
        else (TestCase.sequence_index.is_(None), TestCase.sequence_index, *legacy_order)
    )

    # Project-wide summary cards strictly separate non-superseded active/rejected rows vs superseded historical rows.
    from app.services.universal_tc_rules import is_active_case, is_superseded_case

    all_project_rows = list(db.scalars(select(TestCase).where(TestCase.project_id == project.id)).all())
    active_ids: set[str] = set()
    superseded_ids: set[str] = set()
    summary_approved = 0
    summary_draft = 0
    summary_rejected = 0
    summary_superseded_approved = 0
    summary_automatable_approved = 0
    summary_manual_only = 0
    summary_pending_locators = 0
    summary_pending_automation_recipe = 0
    summary_active = 0
    summary_historical = 0
    by_category: dict[str, int] = {}
    by_scenario_type: dict[str, int] = {}
    modules_set: set[str] = set()
    figma_flow_order: dict[str, int] = {}
    for r in all_project_rows:
        superseded = is_superseded_case(r)
        ap = (r.approval_status or "draft").strip().lower()
        if not superseded:
            summary_active += 1
            active_ids.add(r.case_id)
            tt = str(r.test_type or "Other")
            by_category[tt] = by_category.get(tt, 0) + 1
            stype = test_case_scenario_type(r)
            by_scenario_type[stype] = by_scenario_type.get(stype, 0) + 1
            if ap == "approved":
                summary_approved += 1
                from app.services.automation_eligibility import evaluate_platform_locator_eligibility
                platform_eligibility = evaluate_platform_locator_eligibility(db, r, platform=platform)
                if platform_eligibility.get("status") == "Automatable":
                    summary_automatable_approved += 1
                elif platform_eligibility.get("status") == "Pending Locators":
                    summary_pending_locators += 1
                elif platform_eligibility.get("status") == "Pending Automation Recipe":
                    summary_pending_automation_recipe += 1
                elif platform_eligibility.get("status") == "Manual Only":
                    summary_manual_only += 1
            elif ap == "rejected":
                summary_rejected += 1
            else:
                summary_draft += 1
            if ap != "approved" and is_case_manual_only(r):
                summary_manual_only += 1
            if r.module:
                modules_set.add(r.module)
            sc = screens_by_id.get(r.screen_id) if r.screen_id is not None else None
            if sc and sc.flow_name:
                prev_ord = figma_flow_order.get(sc.flow_name, 10**9)
                cand_ord = int(sc.flow_order) if sc.flow_order is not None else 10**9
                figma_flow_order[sc.flow_name] = min(prev_ord, cand_ord)
        else:
            summary_historical += 1
            superseded_ids.add(r.case_id)
            if ap == "approved":
                summary_superseded_approved += 1

    modules = sorted(modules_set)
    figma_flows = [name for name, _ in sorted(figma_flow_order.items(), key=lambda kv: (kv[1], kv[0]))]
    script_metrics = get_script_metrics_summary(db, project.id)
    from app.services.test_case_review_eligibility import approval_eligibility_summary

    plat_elig = approval_eligibility_summary(db, project.id, platform=platform)

    query = test_case_list_query(
        project.id, q=q, module=module, figma_flow=figma_flow, approval_status=approval_status,
        status=status, platform=platform, test_type=test_type, priority=priority,
        has_script=has_script, sequence_status=sequence_status,
    )
    lifecycle_norm = str(lifecycle or "active").strip().lower()
    if lifecycle_norm == "superseded":
        query = query.where(TestCase.case_id.in_(superseded_ids if superseded_ids else {"__none__"}))
    elif lifecycle_norm != "all":
        query = query.where(TestCase.case_id.in_(active_ids if active_ids else {"__none__"}))
    query = filter_test_case_query_by_scenario_type(db, query, scenario_type)
    if approval_status and approval_status.strip().lower() == "draft":
        from app.services.portal_platform import draft_case_ids_applicable_on_platform

        applicable = draft_case_ids_applicable_on_platform(db, project.id, platform=platform)
        query = query.where(TestCase.case_id.in_(applicable if applicable else ["__no_drafts__"]))

    if automation_eligible is not None:
        from app.services.automation_eligibility import evaluate_platform_locator_eligibility
        filtered_all = [
            r
            for r in db.scalars(query.order_by(*order)).all()
            # Superseded rows remain visible when lifecycle=all for audit, but
            # they must never appear in an automation-eligible result.
            if (evaluate_platform_locator_eligibility(db, r, platform=platform).get("status") == "Automatable") == bool(automation_eligible)
            and (not automation_eligible or r.case_id in active_ids)
        ]
        total = len(filtered_all)
        rows = filtered_all[(page - 1) * page_size : page * page_size]
    else:
        total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = list(
            db.scalars(
                query.order_by(*order)
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).all()
        )

    platform_script_rows = {
        sr.case_id: sr
        for sr in db.scalars(
            select(GeneratedScript).where(
                GeneratedScript.project_id == project.id,
                GeneratedScript.platform == platform,
            )
        ).all()
    }
    platform_script_case_ids = set(platform_script_rows.keys())

    items_out: list[dict[str, Any]] = []
    for r in rows:
        item = TestCaseOut.model_validate(r).model_dump()
        sc = screens_by_id.get(r.screen_id) if r.screen_id is not None else None
        item["screen_code"] = sc.screen_code if sc else None
        item["screen_name"] = sc.name if sc else None
        item["scenario_type"] = test_case_scenario_type(r)
        item["figma_module_name"] = sc.module_name if sc else None
        item["figma_flow_name"] = sc.flow_name if sc else None
        manual_only = is_case_manual_only(r)
        item["is_manual_only"] = manual_only
        from app.services.automation_eligibility import evaluate_platform_locator_eligibility
        item["platform_automation"] = {
            plat: evaluate_platform_locator_eligibility(db, r, platform=plat)
            for plat in ("android", "ios")
        }
        item["is_superseded"] = r.case_id in superseded_ids
        sr = platform_script_rows.get(r.case_id)
        item["has_platform_script"] = sr is not None
        sr_outdated = False
        if sr is not None:
            try:
                sr_sem = json.loads(sr.semantic_json or "{}")
            except Exception:
                sr_sem = {}
            sr_outdated = (
                is_script_stale(r, sr)
                or (sr.syntax_message or "").startswith(("stale_superseded:", "outdated:"))
                or (isinstance(sr_sem, dict) and sr_sem.get("outdated") is True)
            )
        item["script_outdated"] = sr_outdated
        from app.services.test_case_review_eligibility import evaluate_test_case_review

        ev = evaluate_test_case_review(db, project.id, r, platform=platform)
        blocking_reasons: list[str] = list(ev.get("reasons") or [])[:4]
        ap = (r.approval_status or "draft").strip().lower()
        if ap != "approved" and ev.get("review_status") not in {"not_applicable", "superseded"}:
            if not any("approval" in b.lower() for b in blocking_reasons):
                blocking_reasons.insert(0, f"Not approved ({ap})")
        if manual_only:
            blocking_reasons.append("Manual-only (not automation-eligible)")
        item["platform_review_status"] = ev.get("review_status")
        item["blocking_reasons"] = blocking_reasons
        item["blocking_rule_ids"] = ev.get("rule_ids") or []
        items_out.append(item)

    with_scripts_platform = (
        script_metrics["android_scripts"] if str(platform).lower() == "android" else script_metrics["ios_scripts"]
    )
    return {
        "project_id": project.id,
        "project_name": project.name,
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": items_out,
        "modules": modules,
        "summary": {
            "total": summary_active,
            "active_total": summary_active,
            "superseded_total": summary_historical,
            "historical_total": summary_historical,
            "all_rows_total": len(all_project_rows),
            "approved": summary_approved,
            "superseded_approved": summary_superseded_approved,
            "draft": summary_draft,
            "draft_platform_applicable": plat_elig.get("platform_applicable_draft_count", plat_elig["counts"].get("draft")),
            "not_applicable_on_platform": plat_elig.get("not_applicable_on_platform_count", 0),
            "ready_for_approval": plat_elig.get("draft_ready_for_approval_count", 0),
            "approval_summary": {
                "counts": plat_elig.get("counts", {}),
                "draft_ready_for_approval_count": plat_elig.get("draft_ready_for_approval_count", 0),
                "platform_applicable_draft_count": plat_elig.get("platform_applicable_draft_count", 0),
                "not_applicable_on_platform_count": plat_elig.get("not_applicable_on_platform_count", 0),
            },
            "platform": platform,
            "rejected": summary_rejected,
            "with_scripts": script_metrics["unique_cases_with_scripts"],
            "with_scripts_platform": with_scripts_platform,
            "android_scripts": script_metrics["android_scripts"],
            "ios_scripts": script_metrics["ios_scripts"],
            "total_script_files": script_metrics["total_script_files"],
            "outdated_scripts": script_metrics.get("outdated_scripts", 0),
            "automatable_approved": summary_automatable_approved,
            "manual_only": summary_manual_only,
            "pending_locators_platform": summary_pending_locators,
            "pending_automation_recipe_platform": summary_pending_automation_recipe,
            "by_category": by_category,
            "by_scenario_type": by_scenario_type,
            "modules_count": len(modules),
            "figma_flows": figma_flows,
        },
    }


@router.get("/test-cases/export/excel")
def export_test_cases_excel(
    case_ids: str | None = Query(None, description="Comma-separated case IDs; omit for all/filtered"),
    module: str | None = None,
    category: str | None = None,
    scenario_type: str | None = None,
    approval_status: str | None = None,
    automation_readiness: str | None = None,
    automation_eligible: bool | None = None,
    sequence_status: str | None = None,
    figma_flow: str | None = None,
    has_script: bool | None = None,
    status: str | None = None,
    platform: str = "android",
    q: str | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> Response:
    """Download suite as Excel (.xlsx) with test data, steps, expected results and DFD sequence."""
    from app.services.test_case_rule_reconcile import reconcile_project_test_case_rules

    reconcile_project_test_case_rules(db, project.id, platform=str(platform or "android"))
    db.commit()

    parsed_ids = [c.strip() for c in case_ids.split(",") if c.strip()] if case_ids is not None else None
    query = test_case_list_query(
        project.id, q=q, module=module, figma_flow=figma_flow, approval_status=approval_status,
        status=status, platform=platform, test_type=category, has_script=has_script,
        sequence_status=sequence_status,
    )
    query = filter_test_case_query_by_scenario_type(db, query, scenario_type)
    if approval_status and approval_status.strip().lower() == "draft":
        from app.services.portal_platform import draft_case_ids_applicable_on_platform

        applicable = draft_case_ids_applicable_on_platform(db, project.id, platform=platform)
        query = query.where(TestCase.case_id.in_(applicable if applicable else ["__no_drafts__"]))
    with TemporaryDirectory(prefix="portal-cases-") as temp:
        out = Path(temp) / "test-cases.xlsx"
        write_test_cases_workbook(
            db,
            project.id,
            out,
            case_ids=parsed_ids,
            automation_readiness=automation_readiness,
            automation_eligible=automation_eligible,
            platform=platform,
            query=query,
        )
        content = out.read_bytes()
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{project.slug}-test-cases.xlsx"'},
    )


@router.post("/test-cases/generate", response_model=TestCaseGenerateResult)
def generate_test_case_drafts(
    payload: TestCaseGenerateRequest | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Deterministic drafts from Screens/Elements + NavFlow.

    Default dry_run=true returns candidates without inserting.
    dry_run=false INSERT-only for new case_ids (never overwrites existing SENSE-* rows).
    """
    body = payload or TestCaseGenerateRequest()
    try:
        result = generate_test_cases(
            db,
            project.id,
            dry_run=body.dry_run,
            screen_ids=body.screen_ids or None,
            limit=body.limit,
            categories=body.categories or None,
            fix_gaps_only=body.fix_gaps_only,
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 — log full traceback and expose safe actionable error
        db.rollback()
        logger.exception("Test case generation failed for project %s", project.id)
        raise HTTPException(500, f"Test case generation failed ({type(exc).__name__}): {str(exc)[:300]}") from exc
    if not body.dry_run:
        invalidate_dashboard_cache(project.id)
    return result


@router.post("/test-cases/fix-coverage-gaps")
def post_fix_coverage_gaps(
    payload: dict[str, Any] = Body(default_factory=dict),
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Unified Fix Coverage Gaps workflow (deterministic first, optional AI only if gaps remain)."""
    from app.services.ai.modules import fix_coverage_gaps

    body = payload or {}
    sid = body.get("screen_id")
    try:
        res = fix_coverage_gaps(
            db,
            project.id,
            screen_id=int(sid) if sid else None,
            use_ai=bool(body.get("use_ai", False)),
            platform=str(body.get("platform") or "android"),
            actor=user.email,
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 — log full traceback and expose safe actionable error
        db.rollback()
        logger.exception("Fix coverage gaps failed for project %s", project.id)
        raise HTTPException(500, f"Fix coverage gaps failed ({type(exc).__name__}): {str(exc)[:300]}") from exc
    invalidate_dashboard_cache(project.id)
    return res


@router.post("/test-cases/approve")
def post_approve_test_cases(
    payload: TestCaseApproveRequest,
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Approve, reject, or reset test cases while preserving existing IDs and content."""
    if payload.admin_override_nav_path:
        from app.auth.service import is_platform_admin

        if not is_platform_admin(user, db):
            raise HTTPException(403, "NAV-PATH-001 approval override is restricted to platform administrators")
    try:
        result = approve_test_cases(
            db,
            project.id,
            case_ids=payload.case_ids or None,
            approve_all_drafts=payload.approve_all_drafts,
            approve_all_eligible=payload.approve_all_eligible,
            platform=str(payload.platform or "android"),
            status=payload.status,
            user_email=user.email,
            admin_override_nav_path=payload.admin_override_nav_path,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    invalidate_dashboard_cache(project.id)
    return result


@router.get("/test-cases/review-eligibility/{case_id}")
def get_test_case_review_eligibility(
    case_id: str,
    platform: str = "android",
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.test_case_review_eligibility import evaluate_test_case_review
    from app.models import TestCase

    tc = db.scalar(select(TestCase).where(TestCase.project_id == project.id, TestCase.case_id == case_id))
    if tc is None:
        raise HTTPException(404, f"Test case {case_id} not found")
    return evaluate_test_case_review(db, project.id, tc, platform=str(platform or "android"))


@router.get("/test-cases/approval-summary")
def get_test_case_approval_summary(
    platform: str = "android",
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.test_case_review_eligibility import approval_eligibility_summary

    return approval_eligibility_summary(db, project.id, platform=str(platform or "android"))


@router.post("/test-cases/reconcile-rules")
def post_reconcile_test_case_rules(
    body: dict[str, Any] = Body(default_factory=dict),
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.test_case_rule_reconcile import reconcile_project_test_case_rules

    platform = str(body.get("platform") or "android")
    case_ids = body.get("case_ids")
    if case_ids is not None and not isinstance(case_ids, list):
        case_ids = None
    result = reconcile_project_test_case_rules(
        db,
        project.id,
        platform=platform,
        case_ids=case_ids,
    )
    db.commit()
    invalidate_dashboard_cache(project.id)
    return result


@router.post("/test-cases/repair")
def post_repair_test_cases(
    case_ids: list[str] | None = None,
    split_independent_transitions: bool = True,
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Automatically repair legacy speculative / unconfirmed draft & rejected cases using Figma & nav evidence."""
    from app.services.test_case_repair import repair_project_cases

    result = repair_project_cases(
        db,
        project.id,
        case_ids=case_ids or None,
        split_independent_transitions=split_independent_transitions,
        commit=True,
    )
    invalidate_dashboard_cache(project.id)
    return result


@router.get("/test-cases/quality-validation")
def get_test_cases_quality_validation(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Validate project test suite against TC-GEN-UNIV-001 (separate UI, functional, nav, req, execution readiness)."""
    from app.services.universal_tc_rules import validate_coverage_quality

    return validate_coverage_quality(db, project.id)


@router.post("/test-cases/reconcile-legacy")
def post_reconcile_legacy_test_cases(
    dry_run: bool = True,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Audit and safely flag/supersede obsolete legacy generated cases while preserving approved history."""
    from app.services.universal_tc_rules import (
        invalidate_stale_scripts_for_superseded_cases,
        reconcile_legacy_generated_cases,
    )

    result = reconcile_legacy_generated_cases(db, project.id, dry_run=dry_run)
    stale_scripts = invalidate_stale_scripts_for_superseded_cases(db, project.id, dry_run=dry_run)
    result["stale_scripts"] = stale_scripts
    if not dry_run:
        invalidate_dashboard_cache(project.id)
    return result


def _delete_test_cases_impl(
    db: Session,
    project: Project,
    case_ids: list[str],
    *,
    include_approved: bool = False,
    include_with_results: bool = False,
) -> dict[str, Any]:
    """Delete project-scoped test cases and their scripts/element-checks. Locators are unlinked, not wiped."""
    from sqlalchemy import delete, update

    wanted = sorted({str(c).strip() for c in case_ids if str(c).strip()})
    if not wanted:
        raise HTTPException(400, "case_ids is required")
    rows = list(
        db.scalars(select(TestCase).where(TestCase.project_id == project.id, TestCase.case_id.in_(wanted))).all()
    )
    found = {r.case_id for r in rows}
    missing = [c for c in wanted if c not in found]
    approved = [r.case_id for r in rows if (r.approval_status or "").lower() == "approved"]
    with_results = list(
        db.scalars(
            select(ExecutionResult.case_id).where(
                ExecutionResult.project_id == project.id, ExecutionResult.case_id.in_(list(found))
            ).distinct()
        ).all()
    ) if found else []
    blocked: list[str] = []
    if approved and not include_approved:
        blocked.extend(approved)
    if with_results and not include_with_results:
        blocked.extend([c for c in with_results if c not in blocked])
    deletable = [r for r in rows if r.case_id not in set(blocked)]
    ids = [r.case_id for r in deletable]
    deleted: dict[str, int] = {"test_cases": 0, "element_checks": 0, "generated_scripts": 0, "locators_unlinked": 0}
    if ids:
        deleted["element_checks"] = int(
            db.execute(
                delete(ElementCheck).where(ElementCheck.project_id == project.id, ElementCheck.case_id.in_(ids))
            ).rowcount
            or 0
        )
        deleted["generated_scripts"] = int(
            db.execute(
                delete(GeneratedScript).where(
                    GeneratedScript.project_id == project.id, GeneratedScript.case_id.in_(ids)
                )
            ).rowcount
            or 0
        )
        deleted["locators_unlinked"] = int(
            db.execute(
                update(Locator)
                .where(Locator.project_id == project.id, Locator.case_id.in_(ids))
                .values(case_id=None)
            ).rowcount
            or 0
        )
        if include_with_results and with_results:
            db.execute(
                delete(ExecutionResult).where(
                    ExecutionResult.project_id == project.id, ExecutionResult.case_id.in_(ids)
                )
            )
        deleted["test_cases"] = int(
            db.execute(delete(TestCase).where(TestCase.project_id == project.id, TestCase.case_id.in_(ids))).rowcount
            or 0
        )
        db.commit()
        invalidate_dashboard_cache(project.id)
    return {
        "deleted_case_ids": ids,
        "deleted": deleted,
        "blocked_case_ids": sorted(set(blocked)),
        "missing_case_ids": missing,
        "message": (
            f"Deleted {len(ids)} test case(s)"
            + (f"; blocked {len(set(blocked))} (approved or has execution results)" if blocked else "")
            + (f"; {len(missing)} not found" if missing else "")
            + "."
        ),
    }


@router.post("/test-cases/delete")
def delete_test_cases(
    payload: TestCaseDeleteRequest,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Bulk-delete test cases. Registered before /test-cases/{case_id} so 'delete' is not captured as a case_id."""
    return _delete_test_cases_impl(
        db,
        project,
        payload.case_ids,
        include_approved=payload.include_approved,
        include_with_results=payload.include_with_results,
    )


@router.get("/test-cases/nav-path/audit")
def get_nav_path_audit(
    platform: str = "android",
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """NAV-PATH-001 read-only audit: complete / incomplete / blocked-by-QA per case (no writes)."""
    from app.services.navigation_completeness import audit_nav_paths

    return audit_nav_paths(db, project.id, platform=platform)


@router.post("/test-cases/nav-path/apply")
def post_nav_path_apply(
    payload: dict[str, Any] | None = None,
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """NAV-PATH-001: correct incomplete cases, flag blocked-by-QA cases, regenerate corrected scripts."""
    from app.services.navigation_completeness import apply_nav_path_rule

    body = payload or {}
    return apply_nav_path_rule(
        db,
        project.id,
        case_ids=body.get("case_ids") or None,
        platform=str(body.get("platform") or "android"),
        regenerate_scripts=bool(body.get("regenerate_scripts", True)),
        actor=user.email,
    )


@router.get("/test-cases/sequence/audit")
def get_sequence_audit(
    platform: str = "android",
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """TC-SEQ-001 read-only audit: navigation sequence + element verification per case (no writes)."""
    from app.services.test_case_sequence import audit_sequence

    return audit_sequence(db, project.id, platform=platform)


@router.post("/test-cases/sequence/apply")
def post_sequence_apply(
    payload: dict[str, Any] | None = None,
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """TC-SEQ-001: re-sequence all cases, add missing element verifications, raise QA for unresolved order."""
    from app.services.test_case_sequence import apply_sequence_rule

    body = payload or {}
    return apply_sequence_rule(
        db,
        project.id,
        platform=str(body.get("platform") or "android"),
        case_ids=body.get("case_ids") or None,
        actor=user.email,
    )


@router.get("/test-cases/{case_id}/sequence")
def get_case_sequence(
    case_id: str,
    platform: str = "android",
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.test_case_sequence import sequence_status_for_case

    res = sequence_status_for_case(db, project.id, case_id, platform=platform)
    if res["validation"] is None:
        raise HTTPException(404, "Test case not found")
    return res


@router.get("/test-cases/{case_id}/nav-path")
def get_case_nav_path(
    case_id: str,
    platform: str = "android",
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.navigation_completeness import validate_case_by_id

    res = validate_case_by_id(db, project.id, case_id, platform=platform)
    if res is None:
        raise HTTPException(404, "Test case not found")
    return res


@router.get("/test-cases/{case_id}/eligibility-detail")
def get_case_eligibility_detail(
    case_id: str,
    platform: str = "android",
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.automation_eligibility import explain_case_eligibility

    try:
        return explain_case_eligibility(db, project.id, case_id, platform=platform)
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@router.post("/projects/{project_id}/eligibility/recalculate")
def recalculate_project_case_eligibility(
    project_id: int,
    platform: str = "android",
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.automation_eligibility import recalculate_project_eligibility

    proj = db.get(Project, project_id)
    if proj is None:
        raise HTTPException(404, "Project not found")
    if not user_can(db, user, "test_cases:write", project_id=project_id):
        raise HTTPException(403, "You do not have permission to recalculate eligibility in this project")
    return recalculate_project_eligibility(db, project_id, platform=platform)


@router.get("/test-cases/{case_id}", response_model=TestCaseOut)
def get_test_case(
    case_id: str, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> TestCase:
    return _scoped_case(db, project, case_id)


@router.delete("/test-cases/{case_id}")
def delete_test_case(
    case_id: str,
    include_approved: bool = False,
    include_with_results: bool = False,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _delete_test_cases_impl(
        db,
        project,
        [case_id],
        include_approved=include_approved,
        include_with_results=include_with_results,
    )


@router.patch("/test-cases/{case_id}", response_model=TestCaseOut)
def update_test_case(
    case_id: str,
    payload: TestCaseUpdate,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> TestCase:
    row = _scoped_case(db, project, case_id)
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(row, key, value)
    db.commit()
    db.refresh(row)
    invalidate_dashboard_cache(project.id)
    return row


@router.get("/test-cases/{case_id}/element-checks", response_model=list[ElementCheckOut])
def get_element_checks(
    case_id: str, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> list[ElementCheck]:
    return list(
        db.scalars(
            select(ElementCheck).where(
                ElementCheck.project_id == project.id, ElementCheck.case_id == case_id
            )
        ).all()
    )


@router.post("/import", response_model=ImportResult)
async def import_suite(
    file: UploadFile = File(...),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> ImportResult:
    content = await file.read()
    dest_dir = settings.imports_dir / project.slug
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / Path(file.filename or "upload.bin").name
    dest.write_bytes(content)
    try:
        result = import_suite_bytes(db, project_id=project.id, filename=file.filename or dest.name, content=content)
        invalidate_dashboard_cache(project.id)
        return result
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc)) from exc


@router.get("/locators", response_model=dict[str, Any])
def list_locators(
    platform: str | None = None,
    case_id: str | None = None,
    status: str | None = None,
    screen_id: str | None = None,
    q: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    screens_by_id = {
        s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project.id)).all()
    }
    screen_opt_stmt = select(Locator.screen_id).where(Locator.project_id == project.id).distinct()
    if platform:
        screen_opt_stmt = screen_opt_stmt.where(Locator.platform == platform)
    screen_opts: list[dict[str, str]] = []
    has_unlinked = False
    for sid in sorted((s for s in db.scalars(screen_opt_stmt).all() if s is not None)):
        sc = screens_by_id.get(sid)
        screen_opts.append({"id": str(sid), "label": sc.name or sc.screen_code or f"Screen #{sid}" if sc else f"Screen #{sid}"})
    has_unlinked = db.scalar(
        select(Locator.id).where(Locator.project_id == project.id, Locator.screen_id.is_(None)).limit(1)
    ) is not None

    query = select(Locator).where(Locator.project_id == project.id)
    if platform:
        query = query.where(Locator.platform == platform)
    if case_id:
        query = query.where(Locator.case_id == case_id)
    if status:
        query = query.where(Locator.verification_status == status)
    if screen_id:
        if screen_id == "unlinked":
            query = query.where(Locator.screen_id.is_(None))
        elif screen_id.isdigit():
            query = query.where(Locator.screen_id == int(screen_id))
    if q:
        like = f"%{q}%"
        query = query.where(or_(Locator.element_key.ilike(like), Locator.value.ilike(like), Locator.case_id.ilike(like)))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = list(
        db.scalars(query.order_by(Locator.case_id, Locator.element_key).offset((page - 1) * page_size).limit(page_size)).all()
    )
    coverage = build_locator_coverage(db, project.id, platform=platform or "android")
    tiers = summarize_locator_tiers(db, project.id, platform=platform)
    items_out = []
    for r in rows:
        d = LocatorOut.model_validate(r).model_dump()
        d["tier"] = locator_tier(r)
        sc = screens_by_id.get(r.screen_id) if r.screen_id else None
        d["screen_name"] = sc.name if sc else r.screen_state
        d["figma_screen_node_id"] = r.figma_screen_node_id or (sc.figma_node_id if sc else None)
        items_out.append(d)
    return {
        "project_id": project.id,
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": items_out,
        "coverage": coverage,
        "tier_summary": tiers,
        "screen_options": screen_opts,
        "has_unlinked_screens": has_unlinked,
    }


@router.post("/locators/sync-figma")
def post_sync_figma_locators(
    payload: dict[str, Any] = Body(default_factory=dict),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Fetch/refresh authoritative locators strictly from Figma Screens & Elements with change tracking.

    Default: sync Android and iOS from the same Figma Automation IDs (platform-appropriate strategies).
    Pass ``platform`` for a single-platform sync, or ``platforms`` for an explicit list.
    """
    from app.services.figma_locator_sync import (
        sync_figma_locators_for_platforms,
        sync_locators_strict_from_figma,
    )

    raw_platforms = payload.get("platforms")
    if isinstance(raw_platforms, (list, tuple)) and raw_platforms:
        result = sync_figma_locators_for_platforms(db, project.id, platforms=list(raw_platforms))
    elif payload.get("platform"):
        result = sync_locators_strict_from_figma(
            db, project.id, platform=str(payload.get("platform") or "android")
        )
    else:
        result = sync_figma_locators_for_platforms(db, project.id, platforms=("android", "ios"))
    _refresh_platform_eligibility(db, project.id)
    return result


@router.get("/locators/differences")
def get_locator_differences(
    platform: str = "android",
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Compare authoritative Figma locators against runtime Appium evidence and provenance rules."""
    from app.services.figma_locator_sync import list_figma_vs_app_differences

    return list_figma_vs_app_differences(db, project.id, platform=platform)


@router.get("/locators/missing")
def get_missing_locators(
    platform: str = "android",
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """List elements and test-case requirements missing active locators (deterministic hints only)."""
    return discover_missing_locators(db, project.id, platform=platform)


@router.get("/locators/conflicts")
def get_locator_conflicts(
    platform: str | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Detect duplicate locator values on the same screen and conflicting definitions for the same element."""
    return detect_locator_conflicts(db, project.id, platform=platform)


@router.post("/locators/conflicts/resolve")
def post_resolve_locator_conflict(
    payload: LocatorConflictResolveRequest,
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Keep canonical locator and deprecate conflicting rows with audit evidence."""
    try:
        result = resolve_locator_conflict(
            db,
            project.id,
            keep_locator_id=payload.keep_locator_id,
            deprecate_locator_ids=payload.deprecate_locator_ids,
            strategy=payload.strategy,
            value=payload.value,
            notes=payload.notes,
            user_email=user.email,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    invalidate_dashboard_cache(project.id)
    _refresh_platform_eligibility(db, project.id)
    return result


@router.get("/locators/evidence")
def get_all_locator_evidence(
    locator_id: int | None = None,
    limit: int = Query(100, ge=1, le=500),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    items = list_locator_evidence(db, project.id, locator_id=locator_id, limit=limit)
    return {"project_id": project.id, "total": len(items), "items": items}


@router.get("/locators/{locator_id}/evidence")
def get_locator_evidence(
    locator_id: int,
    limit: int = Query(50, ge=1, le=200),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _scoped_locator(db, project, locator_id)
    items = list_locator_evidence(db, project.id, locator_id=locator_id, limit=limit)
    return {"project_id": project.id, "locator_id": locator_id, "total": len(items), "items": items}


@router.post("/locators/verify-bulk")
def post_bulk_verify_locators(
    payload: LocatorBulkVerifyRequest,
    mode: str = "verify_all",
    screen_id: int | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Bulk verify locators (Verify All / Verify Screen / Retry Failed; dry_run=true unless authorize_device=true)."""
    app_cfg = resolve_execution_app_config(db, project, platform=payload.platform)
    from app.services.remote_ios import get_ios_execution_config

    ios_cfg = get_ios_execution_config(db, project.id) if payload.platform == "ios" else {}
    try:
        result = bulk_verify_locators(
            db,
            project.id,
            locator_ids=payload.locator_ids or None,
            screen_id=screen_id,
            mode=mode,
            platform=payload.platform,
            device_udid=payload.device_udid or ios_cfg.get("device_udid"),
            appium_url=payload.appium_url or app_cfg.get("appium_url"),
            app_package=payload.app_package,
            app_activity=payload.app_activity,
            bundle_id=payload.bundle_id or project.bundle_id or app_cfg.get("bundle_id"),
            dry_run=payload.dry_run,
            authorize_device=payload.authorize_device,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not result.get("dry_run"):
        _refresh_platform_eligibility(db, project.id)
        invalidate_dashboard_cache(project.id)
    return result


@router.post("/locators/remap-cases")
def post_remap_case_locators(
    platform: str = "android",
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Deterministically normalize platform locator strategies and remap all test cases to canonical Figma IDs."""
    from app.services.test_case_locator_mapper import remap_project_test_case_locators

    result = remap_project_test_case_locators(db, project.id, platform=platform, commit=True)
    _refresh_platform_eligibility(db, project.id)
    invalidate_dashboard_cache(project.id)
    return result


@router.post("/clarifications/auto-resolve-locator-issues")
def post_auto_resolve_locator_clarifications(
    platform: str = "android",
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Deterministically diagnose & auto-resolve technical/infrastructure/strategy locator clarifications."""
    from app.services.locator_failure_recovery import auto_resolve_technical_clarifications

    result = auto_resolve_technical_clarifications(db, project.id, platform=platform, commit=True)
    _refresh_platform_eligibility(db, project.id)
    invalidate_dashboard_cache(project.id)
    return result


def _reject_manual_runtime_verified(status: str | None) -> None:
    if status and status.strip().lower() == "verified":
        raise HTTPException(
            400,
            "verification_status 'verified' (Runtime Verified) is set only by device verification, not manual edit/import",
        )


@router.post("/locators/import")
def import_locators(
    payload: LocatorImportRequest, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Additive bulk import (JSON rows). Existing case/element/platform rows are skipped, never overwritten."""
    inserted = 0
    skipped: list[str] = []
    errors: list[str] = []
    for item in payload.items:
        key = f"{item.case_id or '-'}:{item.element_key}:{item.platform}"
        if (item.verification_status or "").strip().lower() == "verified":
            errors.append(f"{key}: 'verified' not allowed on import")
            continue
        try:
            with db.begin_nested():
                db.add(Locator(**item.model_dump(), project_id=project.id, source="manual_import"))
            inserted += 1
        except IntegrityError:
            skipped.append(key)
    db.commit()
    if inserted:
        _refresh_platform_eligibility(db, project.id)
        invalidate_dashboard_cache(project.id)
    return {"inserted": inserted, "skipped_existing": skipped, "errors": errors}


@router.post("/locators/reconcile-excel")
async def reconcile_locators_excel(
    file: UploadFile = File(...),
    platforms: str = Query("android", description="Comma-separated platforms (android,ios)"),
    apply: bool = Query(True),
    update_cases_and_scripts: bool = Query(True),
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Reconcile a developer Automation ID Excel workbook (.xlsx/.xlsm) against Figma screens & DB locators."""
    from app.services.excel_locator_reconcile import reconcile_excel_locators

    fname = (file.filename or "").strip()
    if not fname.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(400, "Only .xlsx and .xlsm workbooks are supported")
    data = await file.read()
    if not data:
        raise HTTPException(400, "Uploaded file is empty")
    plats = tuple(p.strip().lower() for p in platforms.split(",") if p.strip().lower() in {"android", "ios"}) or ("android",)
    result = reconcile_excel_locators(
        db,
        project.id,
        file_bytes=data,
        filename=fname,
        platforms=plats,
        apply=apply,
        update_cases_and_scripts=update_cases_and_scripts,
        actor=user.email,
    )
    if apply:
        _refresh_platform_eligibility(db, project.id)
        invalidate_dashboard_cache(project.id)
    return result


@router.post("/locators", response_model=LocatorOut)
def create_locator(
    payload: LocatorCreate, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> Locator:
    _reject_manual_runtime_verified(payload.verification_status)
    row = Locator(**payload.model_dump(), project_id=project.id, source="manual")
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Locator already exists for this case/element/platform in this project") from exc
    db.refresh(row)
    _refresh_platform_eligibility(db, project.id)
    invalidate_dashboard_cache(project.id)
    return row


@router.patch("/locators/{locator_id}", response_model=LocatorOut)
def update_locator(
    locator_id: int,
    payload: LocatorUpdate,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> Locator:
    row = _scoped_locator(db, project, locator_id)
    _reject_manual_runtime_verified(payload.verification_status)
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(row, key, value)
    db.commit()
    db.refresh(row)
    _refresh_platform_eligibility(db, project.id)
    invalidate_dashboard_cache(project.id)
    return row


@router.delete("/locators/{locator_id}")
def delete_locator(
    locator_id: int, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> dict[str, str]:
    row = _scoped_locator(db, project, locator_id)
    db.delete(row)
    db.commit()
    _refresh_platform_eligibility(db, project.id)
    invalidate_dashboard_cache(project.id)
    return {"status": "deleted"}


@router.post("/locators/discover")
def discover_locators(
    payload: LocatorDiscoverRequest = Body(default_factory=LocatorDiscoverRequest),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Import automation_cache elements into locators (idempotent upsert) + link screen_ids.

    Never deletes verified locators. Does not wipe test cases. project_id scoped.
    """
    try:
        result = discover_and_map(
            db,
            project.id,
            platform=payload.platform,
            link_screens=payload.link_screens,
            map_elements=payload.map_figma_elements,
            flag_stale=payload.flag_stale,
        )
        _refresh_platform_eligibility(db, project.id)
        invalidate_dashboard_cache(project.id)
        return result
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        raise HTTPException(400, f"Locator discover failed: {exc}") from exc


@router.post("/locators/recovery/suggest", response_model=LocatorRecoverySuggestResponse)
def suggest_locator_recovery(
    payload: LocatorRecoverySuggestRequest,
    project: Project = Depends(current_project),
) -> LocatorRecoverySuggestResponse:
    """§13 assisted recovery: deterministic candidate ranking; never auto-approves or substitutes."""
    _ = project  # scoped auth; suggestions do not mutate locators
    try:
        body = suggest_recovery_candidates(
            hierarchy_xml=payload.hierarchy_xml,
            stale_strategy=payload.stale_strategy,
            stale_value=payload.stale_value,
            element_key=payload.element_key,
            platform=payload.platform,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except ET.ParseError as exc:
        raise HTTPException(400, f"Invalid hierarchy_xml: {exc}") from exc
    return LocatorRecoverySuggestResponse.model_validate(body)


@router.post("/locators/capture-hierarchy")
def capture_hierarchy(
    payload: HierarchyCaptureRequest,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Capture live Appium UI hierarchy + screenshot. Requires explicit authorize_device=True."""
    app_cfg = resolve_execution_app_config(db, project, platform=payload.platform)
    from app.services.remote_ios import get_ios_execution_config

    ios_cfg = get_ios_execution_config(db, project.id) if payload.platform == "ios" else {}
    configured_udid = payload.device_udid or ios_cfg.get("device_udid")
    if not payload.device_udid and payload.platform == "android":
        devices = list_android_devices(app_package=payload.app_package)
        connected = [d for d in devices if d.status == "connected"]
        if not connected:
            raise HTTPException(400, "No connected Android device detected via ADB.")
        udid = connected[0].udid
        device_label = f"{connected[0].name or udid} ({udid})"
    else:
        udid = configured_udid or "configured-host"
        device_label = udid

    if not payload.authorize_device:
        return {
            "authorization_required": True,
            "udid": udid,
            "device_label": device_label,
            "platform": payload.platform,
            "app_package": payload.app_package,
            "message": (
                f"Capture Hierarchy will open an Appium session on {device_label}. "
                "Confirm authorization to proceed."
            ),
        }

    req = SessionRequest(
        platform=payload.platform,
        appium_url=payload.appium_url or app_cfg.get("appium_url"),
        udid=udid,
        app_package=payload.app_package,
        app_activity=payload.app_activity,
        app_path=payload.app_path,
        bundle_id=payload.bundle_id,
    )
    try:
        with session_manager.session(req) as driver:
            xml = driver.page_source
            png = driver.get_screenshot_as_png()
            out_dir = settings.artifacts_dir / "hierarchy" / udid.replace(":", "_")
            out_dir.mkdir(parents=True, exist_ok=True)
            xml_path = out_dir / "page_source.xml"
            png_path = out_dir / "screenshot.png"
            xml_path.write_text(xml, encoding="utf-8")
            png_path.write_bytes(png)
            return {
                "udid": udid,
                "page_source_path": str(xml_path),
                "screenshot_path": str(png_path),
                "page_source_preview": xml[:4000],
            }
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"Hierarchy capture failed: {exc}") from exc


@router.post("/locators/verify")
def verify_locator(
    payload: VerifyLocatorRequest,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    row = _scoped_locator(db, project, payload.locator_id)
    udid = payload.device_udid
    if not udid and payload.platform == "android":
        connected = [d for d in list_android_devices() if d.status == "connected"]
        if not connected:
            raise HTTPException(400, "No connected Android device")
        udid = connected[0].udid
    from app.services.remote_ios import get_ios_execution_config

    app_cfg = resolve_execution_app_config(db, project, platform=payload.platform)
    ios_cfg = get_ios_execution_config(db, project.id) if payload.platform == "ios" else {}
    if payload.platform == "ios" and not udid:
        udid = ios_cfg.get("device_udid")
    req = SessionRequest(
        platform=payload.platform,
        appium_url=payload.appium_url or app_cfg.get("appium_url"),
        udid=udid or "unknown",
        app_package=payload.app_package,
        app_activity=payload.app_activity,
        bundle_id=payload.bundle_id or project.bundle_id or app_cfg.get("bundle_id"),
    )
    from datetime import datetime, timezone
    from appium.webdriver.common.appiumby import AppiumBy
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    strategy_map = {
        "ACCESSIBILITY_ID": AppiumBy.ACCESSIBILITY_ID,
        "ID": AppiumBy.ID,
        "XPATH": AppiumBy.XPATH,
        "CLASS_NAME": AppiumBy.CLASS_NAME,
        "ANDROID_UIAUTOMATOR": AppiumBy.ANDROID_UIAUTOMATOR,
        "IOS_PREDICATE": AppiumBy.IOS_PREDICATE,
        "IOS_CLASS_CHAIN": AppiumBy.IOS_CLASS_CHAIN,
    }
    by = strategy_map.get(row.strategy.upper())
    if not by:
        raise HTTPException(400, f"Unsupported strategy {row.strategy}")
    from app.services.figma_locator_sync import record_runtime_verification_result
    from app.services.locator_failure_recovery import diagnose_locator_failure
    from app.services.runtime_locator_verifier import verify_locator_with_driver

    last_exc: Exception | None = None
    # Bounded 1-retry recovery for transient Appium/UiAutomator2 session crashes
    for attempt in range(2):
        try:
            with session_manager.session(req) as driver:
                res = verify_locator_with_driver(
                    driver,
                    db,
                    locator=row,
                    platform=payload.platform,
                    device_udid=req.udid,
                )
                _refresh_platform_eligibility(db, project.id)
                return {"ok": res.get("status") == "verified", "attempts": attempt + 1, **res}
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            diag = diagnose_locator_failure(error_detail=str(exc), platform=payload.platform)
            if attempt == 0 and diag.get("root_cause") == "infra_session_crash":
                continue
            break

    res = record_runtime_verification_result(
        db,
        locator=row,
        match_count=0,
        visible=False,
        device_udid=req.udid,
        error_detail=str(last_exc)[:500],
    )
    _refresh_platform_eligibility(db, project.id)
    return {"ok": False, **res, "error": str(last_exc)}


@router.get("/locators/runtime-discovery/targets")
def runtime_discovery_targets(
    platform: str = "android",
    app_version: str | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.runtime_locator_discovery import find_missing_locator_targets

    return find_missing_locator_targets(db, project.id, platform=platform, app_version=app_version)


@router.post("/locators/runtime-discovery/run")
def runtime_discovery_run(
    payload: dict[str, Any] = Body(default_factory=dict),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.runtime_locator_discovery import run_runtime_locator_discovery

    return run_runtime_locator_discovery(
        db,
        project.id,
        platform=str(payload.get("platform") or "android"),
        device_udid=payload.get("device_udid"),
        app_package=payload.get("app_package") or project.app_package,
        app_version=payload.get("app_version"),
        xml_source=payload.get("xml_source"),
        case_ids=payload.get("case_ids"),
        authorize_device=bool(payload.get("authorize_device", False)),
        refresh_scripts=bool(payload.get("refresh_scripts", True)),
    )


@router.post("/scripts/generate", response_model=list[ScriptOut])
def generate(
    payload: ScriptGenerateRequest,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> list[ScriptOut]:
    platforms = list(dict.fromkeys(str(p).strip().lower() for p in (payload.platforms or [payload.platform]) if str(p).strip().lower() in {"android", "ios"}))
    scripts = []
    for target_platform in platforms:
        scripts.extend(generate_scripts(
            db,
            project_id=project.id,
            case_ids=payload.case_ids,
            module=payload.module,
            platform=target_platform,
            bulk_all=payload.bulk_all,
            use_page_object_layout=payload.use_page_object_layout,
            exclude_manual=payload.exclude_manual,
        ))
    from app.services.script_generator import write_project_platform_manifests
    write_project_platform_manifests(db, project.id, tuple(platforms))
    invalidate_dashboard_cache(project.id)
    return [_script_out(db, s) for s in scripts]


@router.post("/scripts/reconcile")
def post_reconcile_scripts(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Reconcile GeneratedScript DB rows, has_script flags, and platform manifests with active cases."""
    from app.services.script_generator import reconcile_project_scripts_and_manifests

    result = reconcile_project_scripts_and_manifests(db, project.id)
    invalidate_dashboard_cache(project.id)
    return result


@router.get("/scripts/summary")
def scripts_summary(
    platform: str | None = Query(None, description="When set, include readiness KPI counts for this platform"),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Separated script counts: unique cases with scripts vs Android vs iOS vs total files."""
    from app.services.script_execution_adapter import get_script_readiness_platform_summary

    summary = get_script_metrics_summary(db, project.id, platform=platform)
    if platform:
        summary["readiness"] = get_script_readiness_platform_summary(db, project.id, platform)
    return summary


@router.get("/scripts", response_model=list[ScriptOut])
def list_scripts(
    case_id: str | None = None,
    platform: str | None = None,
    module: str | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> list[ScriptOut]:
    query = select(GeneratedScript).where(GeneratedScript.project_id == project.id)
    if case_id:
        query = query.where(GeneratedScript.case_id == case_id)
    if platform:
        query = query.where(GeneratedScript.platform == platform)
    rows = list(db.scalars(query).all())
    from app.services.universal_tc_rules import is_active_case
    tc_map = {
        tc.case_id: tc
        for tc in db.scalars(select(TestCase).where(TestCase.project_id == project.id)).all()
        if is_active_case(tc)
    }
    # The active Scripts inventory excludes orphaned and superseded historical rows.
    rows = [row for row in rows if row.case_id in tc_map]
    if module:
        rows = [r for r in rows if (tc_map.get(r.case_id) and tc_map[r.case_id].module == module)]

    def _seq_key(r: GeneratedScript) -> tuple[int, int, int, int, str]:
        tc = tc_map.get(r.case_id)
        if not tc:
            return (1, 10**9, 10**9, 10**9, r.case_id)
        return (
            0 if tc.sequence_index is not None else 1,
            int(tc.sequence_index) if tc.sequence_index is not None else 10**9,
            int(tc.dfd_order) if tc.dfd_order is not None else 10**9,
            int(tc.serial_no) if tc.serial_no is not None else 10**9,
            tc.case_id,
        )

    rows.sort(key=_seq_key)
    result = []
    for row in rows:
        result.append(_script_out(db, row, tc=tc_map.get(row.case_id)))
    return result


def _parse_ids(raw: str | None) -> list[int]:
    return [int(x) for x in (raw or "").split(",") if x.strip().isdigit()]


@router.get("/scripts/validation")
def scripts_validation(
    platform: str | None = None,
    ids: str | None = Query(None, description="Comma-separated script ids"),
    simulate: bool = Query(True, description="Run offline mock-driver positive/negative simulation"),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Automatic static, semantic, traceability & offline mock-driver validation. No device execution."""
    return script_validation_report(
        db,
        project.id,
        platform=platform,
        script_ids=_parse_ids(ids) or None,
        simulate=simulate,
    )


@router.post("/scripts/fix-revalidate")
def post_scripts_fix_revalidate(
    payload: dict[str, Any] | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Deterministically fix syntax, semantic, or simulation-failing scripts and revalidate (preserves manual edits)."""
    from app.services.script_validator import fix_and_revalidate_scripts

    body = payload or {}
    platform = str(body.get("platform") or "android").lower()
    raw_ids = body.get("script_ids") or body.get("ids")
    script_ids = [int(x) for x in raw_ids] if isinstance(raw_ids, list) and raw_ids else None
    force_overwrite = bool(body.get("force_overwrite_manual", False))
    return fix_and_revalidate_scripts(
        db,
        project.id,
        platform=platform,
        script_ids=script_ids,
        force_overwrite_manual=force_overwrite,
    )


@router.post("/scripts/reconcile-validation-oracles")
def post_scripts_reconcile_validation_oracles(
    payload: dict[str, Any] | None = None,
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Group unresolved validation-oracle script blockers into QA questions and regenerate
    ONLY scripts whose approved validation oracle already resolves them."""
    from app.services.validation_oracles import reconcile_validation_oracle_scripts

    body = payload or {}
    platform = str(body.get("platform") or "android").lower()
    regenerate = bool(body.get("regenerate", True))
    return reconcile_validation_oracle_scripts(
        db,
        project.id,
        platform=platform,
        regenerate=regenerate,
        actor=user.email,
    )


@router.get("/scripts/export/zip")
def scripts_zip(
    platform: str | None = None,
    ids: str | None = Query(None, description="Comma-separated script ids; omit for all"),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> Response:
    query = select(GeneratedScript).where(GeneratedScript.project_id == project.id)
    if platform:
        query = query.where(GeneratedScript.platform == platform)
    id_list = _parse_ids(ids)
    if ids is not None and not id_list:
        raise HTTPException(400, "Select at least one script")
    if id_list:
        query = query.where(GeneratedScript.id.in_(id_list))
    rows = list(db.scalars(query).all())
    with TemporaryDirectory(prefix="portal-scripts-") as temp:
        out, added = write_scripts_zip(rows, Path(temp) / "scripts.zip")
        if not added:
            raise HTTPException(404, "No script files found for export")
        content = out.read_bytes()
    return Response(
        content,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{project.slug}-scripts.zip"'},
    )


@router.get("/scripts/{script_id}", response_model=ScriptOut)
def get_script(
    script_id: int, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> ScriptOut:
    row = _scoped_script(db, project, script_id)
    return _script_out(db, row, content=read_script_content(row))


@router.put("/scripts/{script_id}", response_model=ScriptOut)
def put_script(
    script_id: int,
    payload: ScriptUpdateRequest,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> ScriptOut:
    row = _scoped_script(db, project, script_id)
    updated = update_script_content(db, row, payload.content)
    return _script_out(db, updated, content=payload.content)


@router.get("/scripts/{script_id}/download")
def download_script(
    script_id: int, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> FileResponse:
    row = _scoped_script(db, project, script_id)
    return FileResponse(row.file_path, filename=Path(row.file_path).name)


@router.get("/devices", response_model=list[DeviceInfo])
def devices(
    platform: str = "android",
    app_package: str | None = None,
    appium_url: str | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> list[DeviceInfo] | list[dict[str, Any]]:
    if platform == "android":
        return list_android_devices(app_package=app_package)
    from app.services.remote_ios import get_ios_execution_config, ios_device_inventory, resolve_ios_appium_url

    cfg = get_ios_execution_config(db, project.id)
    return ios_device_inventory(
        db,
        appium_url=resolve_ios_appium_url(db, project_id=project.id, explicit_url=appium_url),
        configured_udid=cfg.get("preferred_device_udid") or cfg.get("device_udid"),
        bundle_id=project.bundle_id,
    )


@router.get("/devices/connectivity")
def devices_connectivity(
    platform: str = "android",
    appium_url: str | None = None,
    app_package: str | None = None,
    force: bool = False,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.unified_connectivity import get_unified_connectivity

    return get_unified_connectivity(
        db,
        platform=platform,
        appium_url=appium_url,
        app_package=app_package,
        device_udid=None,
        bundle_id=project.bundle_id,
        project_id=project.id,
        force_refresh=force,
    )


@router.get("/devices/{udid}/packages")
def device_packages(udid: str) -> dict[str, Any]:
    return {"udid": udid, "packages": parse_installed_packages(udid)}


@router.post("/devices/android/{udid}/reconnect")
def android_device_reconnect(
    udid: str,
    app_package: str | None = Query(None),
    timeout_s: float = Query(15.0, ge=3.0, le=60.0),
    project: Project = Depends(current_project),
) -> dict[str, Any]:
    """Bounded USB/ADB reconnect wait — never restarts global adb server or switches UDID."""
    from app.services.adb_transport import (
        ADB_COMMAND_LOCK,
        probe_android_device_health_with_recovery,
        refresh_live_android_devices,
    )
    from app.services.unified_connectivity import invalidate_connectivity_cache

    invalidate_connectivity_cache()
    pkg = app_package or project.app_package
    with ADB_COMMAND_LOCK:
        snap = refresh_live_android_devices(app_package=pkg)
        health = probe_android_device_health_with_recovery(
            udid,
            app_package=pkg,
            transport_retries=2,
            reconnect_wait_s=float(timeout_s),
        )
    return {
        "udid": udid,
        "project_id": project.id,
        "health": health,
        "adb_path": snap.get("adb_path"),
        "adb_conflict": snap.get("adb_conflict"),
        "devices": [
            {
                "udid": d.udid,
                "status": d.status,
                "name": d.name,
                "app_installed": d.app_installed,
            }
            for d in (snap.get("devices") or [])
        ],
        "recovered": bool(health.get("recovered")),
        "message": health.get("detail"),
    }


def _default_app_package(payload: ExecutionStartRequest, project: Project) -> str | None:
    if payload.app_package:
        return payload.app_package
    return project.app_package if payload.platform == "android" else None


def _default_app_activity(payload: ExecutionStartRequest, project: Project) -> str | None:
    if payload.platform != "android":
        return None
    from app.services.executor import _normalize_app_activity

    package = _default_app_package(payload, project)
    return _normalize_app_activity(
        app_package=package,
        app_activity=payload.app_activity,
        device_udid=payload.device_udid,
    )


@router.post("/execution/preflight/retry", response_model=PreflightResult)
def execution_preflight_retry(
    payload: ExecutionStartRequest,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> PreflightResult:
    """Invalidate cached connectivity and re-run serialized preflight (preserves selected device & cases)."""
    from app.services.unified_connectivity import invalidate_connectivity_cache

    invalidate_connectivity_cache()
    return execution_preflight(payload, project=project, db=db)


@router.post("/execution/preflight", response_model=PreflightResult)
def execution_preflight(
    payload: ExecutionStartRequest,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> PreflightResult:
    case_ids = payload.case_ids
    if payload.module and not case_ids:
        case_ids = list(
            db.scalars(
                select(TestCase.case_id).where(
                    TestCase.project_id == project.id, TestCase.module == payload.module
                )
            ).all()
        )
    locator_ready = True
    design_ready_statuses = ("verified", "mapped", "imported", "figma_extracted", "developer_provided", "unverified")
    if case_ids:
        for cid in case_ids:
            tc = db.scalar(
                select(TestCase).where(TestCase.project_id == project.id, TestCase.case_id == cid)
            )
            # Automatable gesture/wait cases (e.g. Splash auto-transition) do not require a widget ID
            if tc and tc.test_data and "automatable_gesture_or_wait" in tc.test_data:
                continue
            has_loc = db.scalar(
                select(Locator.id).where(
                    Locator.project_id == project.id,
                    Locator.case_id == cid,
                    Locator.platform == payload.platform,
                    Locator.verification_status.in_(design_ready_statuses),
                )
            )
            if not has_loc and tc and tc.screen_id:
                has_loc = db.scalar(
                    select(Locator.id).where(
                        Locator.project_id == project.id,
                        Locator.screen_id == tc.screen_id,
                        Locator.platform == payload.platform,
                        Locator.verification_status.in_(design_ready_statuses),
                    )
                )
            if not has_loc:
                locator_ready = False
                break
    app_cfg = resolve_execution_app_config(
        db,
        project,
        platform=payload.platform,
        device_udid=payload.device_udid,
        app_build_path=payload.app_path,
    )
    eff_udid = payload.device_udid or (app_cfg.get("device_udid") if payload.platform == "ios" else None)
    if payload.platform == "ios":
        from app.services.remote_ios import ios_device_inventory, preflight_remote_ios, resolve_ios_appium_url

        ios_url = resolve_ios_appium_url(
            db, project_id=project.id, explicit_url=payload.appium_url or app_cfg.get("appium_url")
        )
        inventory = ios_device_inventory(
            db,
            appium_url=ios_url,
            configured_udid=app_cfg.get("device_udid"),
            bundle_id=project.bundle_id,
            include_preferred_stub=False,
        )
        connected = [str(d.get("udid")) for d in inventory if d.get("status") == "connected" and d.get("udid")]
        return preflight_remote_ios(
            appium_url=ios_url,
            device_udid=eff_udid,
            configured_device_udid=app_cfg.get("device_udid"),
            connected_udids=connected,
            case_ids=case_ids or None,
            locator_ready=locator_ready if case_ids else None,
        )
    raw_pf = preflight(
        platform=payload.platform,
        device_udid=eff_udid,
        appium_url=payload.appium_url or app_cfg.get("appium_url"),
        app_package=_default_app_package(payload, project) or app_cfg.get("app_package"),
        bundle_id=payload.bundle_id or (project.bundle_id if payload.platform == "ios" else None) or app_cfg.get("bundle_id"),
        case_ids=case_ids,
        locator_ready=locator_ready,
    )
    from app.services.preflight_reconcile import reconcile_preflight_result

    return reconcile_preflight_result(
        raw_pf,
        platform=payload.platform,
        appium_url=payload.appium_url or app_cfg.get("appium_url"),
        device_udid=eff_udid,
        app_package=_default_app_package(payload, project) or app_cfg.get("app_package"),
        app_activity=_default_app_activity(payload, project) or app_cfg.get("app_activity"),
        configured_device_udid=app_cfg.get("device_udid") if payload.platform == "ios" else None,
    )


@router.post("/execution/smoke-test")
def execution_smoke_test(
    payload: ExecutionStartRequest,
    repeat: int = 1,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Run 1..N consecutive independent real-device Appium smoke tests cleanly."""
    from app.services.script_execution_adapter import run_device_smoke_test

    app_cfg = resolve_execution_app_config(
        db,
        project,
        platform=payload.platform,
        device_udid=payload.device_udid,
        app_build_path=payload.app_path,
    )
    result = run_device_smoke_test(
        platform=payload.platform,
        device_udid=payload.device_udid or (app_cfg.get("device_udid") if payload.platform == "ios" else None),
        appium_url=payload.appium_url or app_cfg.get("appium_url"),
        app_package=_default_app_package(payload, project) or app_cfg.get("app_package"),
        app_activity=_default_app_activity(payload, project) or app_cfg.get("app_activity"),
        bundle_id=payload.bundle_id or (project.bundle_id if payload.platform == "ios" else None) or app_cfg.get("bundle_id"),
        app_name_hint=project.name if payload.platform == "ios" else None,
        repeat=repeat,
    )
    discovered_bundle = result.get("bundle_id") if payload.platform == "ios" else None
    if result.get("ok") and discovered_bundle and not project.bundle_id:
        project.bundle_id = str(discovered_bundle)
        db.commit()
        result["bundle_id_saved_to_project"] = True
    return result


@router.post("/execution/reconcile-classification")
def execution_reconcile_classification(
    run_id: str | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Reconcile stored infrastructure errors previously classified as assertion failures."""
    from app.services.script_execution_adapter import reconcile_historical_infra_results

    return reconcile_historical_infra_results(db, project_id=project.id, run_id=run_id)


@router.get("/execution/app-config")
def execution_app_config(
    platform: str = "android",
    device_udid: str | None = None,
    app_build_path: str | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Auto-populate package, launch activity, and bundle ID from project config, build, or device."""
    return resolve_execution_app_config(
        db,
        project,
        platform=platform,
        device_udid=device_udid,
        app_build_path=app_build_path,
    )


@router.get("/execution/ios-config")
def get_execution_ios_config(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    if not is_platform_admin(user, db):
        raise HTTPException(403, "Platform administrator permission is required to manage remote iOS settings")
    from app.services.remote_ios import get_ios_execution_config

    cfg = get_ios_execution_config(db, project.id)
    return {
        "project_id": project.id,
        "scope": "global" if cfg.get("url_scope") != "project_override" else "project_override",
        "url_scope": cfg.get("url_scope"),
        "appium_url": cfg.get("appium_url") or settings.ios_appium_url,
        "device_udid": cfg.get("preferred_device_udid") or cfg.get("device_udid") or "",
        "preferred_device_udid": cfg.get("preferred_device_udid") or "",
        "ssh_user": cfg.get("ssh_user") or "",
        "global_appium_url": cfg.get("global_appium_url") or "",
        "project_appium_url": cfg.get("project_appium_url") or "",
    }


@router.put("/execution/ios-config")
def put_execution_ios_config(
    payload: dict[str, Any] = Body(...),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    if not is_platform_admin(user, db):
        raise HTTPException(403, "Platform administrator permission is required to manage remote iOS settings")
    from app.services.remote_ios import get_ios_execution_config, save_ios_execution_config

    project_override = bool(payload.get("project_override"))
    try:
        cfg = save_ios_execution_config(
            db,
            project.id,
            appium_url=str(payload.get("appium_url") or ""),
            device_udid=str(payload.get("preferred_device_udid") or payload.get("device_udid") or "") or None,
            ssh_user=payload.get("ssh_user") if "ssh_user" in payload else None,
            project_override=project_override,
            actor=getattr(user, "email", None),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    from app.services.unified_connectivity import invalidate_connectivity_cache

    invalidate_connectivity_cache()
    cfg = get_ios_execution_config(db, project.id)
    return {
        "project_id": project.id,
        "scope": "project_override" if project_override else "global",
        "url_scope": cfg.get("url_scope"),
        "appium_url": cfg.get("appium_url") or "",
        "device_udid": cfg.get("preferred_device_udid") or "",
        "preferred_device_udid": cfg.get("preferred_device_udid") or "",
        "ssh_user": cfg.get("ssh_user") or "",
        "global_appium_url": cfg.get("global_appium_url") or "",
        "project_appium_url": cfg.get("project_appium_url") or "",
    }


@router.post("/execution/prepare")
def execution_prepare(
    payload: ExecutionPrepareRequest,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Validate eligible cases/scripts in Figma/DFD order and auto-generate missing/stale scripts before handoff."""
    try:
        res = prepare_execution_handoff(
            db,
            project.id,
            scope=payload.scope,
            platform=payload.platform,
            case_ids=payload.case_ids or None,
            script_ids=payload.script_ids or None,
            module=payload.module,
            auto_generate_missing=payload.auto_generate_missing,
            require_approved=payload.require_approved,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_execution_http_error(exc, context="Execution preparation", project_id=project.id)
    if res.get("auto_generated_case_ids"):
        invalidate_dashboard_cache(project.id)
    return res


@router.post("/execution/unified/start")
def execution_unified_start(
    payload: ScriptAdapterStartRequest,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Unified execution endpoint: auto-config + script preparation + automatic preflight + multi-device dispatch."""
    try:
        result = start_unified_execution(
            db,
            project_id=project.id,
            platform=payload.platform,
            case_ids=payload.case_ids or None,
            script_ids=payload.script_ids or None,
            module=payload.module,
            run_all=payload.run_all,
            device_udid=payload.device_udid,
            device_udids=payload.device_udids or None,
            appium_url=payload.appium_url,
            appium_urls_by_device=payload.appium_urls_by_device or None,
            app_package=payload.app_package,
            app_activity=payload.app_activity,
            app_build_path=payload.app_build_path,
            bundle_id=payload.bundle_id,
            reset_strategy=payload.reset_strategy,
            preserve_state_authorized=payload.preserve_state_authorized,
            auto_generate_scripts=payload.auto_generate_scripts,
            allow_draft=payload.allow_draft,
            authorize_device=payload.authorize_device,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_execution_http_error(exc, context="Unified execution start", project_id=project.id)
    if result.get("started") or (result.get("handoff") or {}).get("auto_generated_case_ids"):
        invalidate_dashboard_cache(project.id)
    return result


@router.post("/execution/start", response_model=ExecutionOut)
def execution_start(
    payload: ExecutionStartRequest,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> Execution:
    try:
        return start_execution(
            db,
            project_id=project.id,
            platform=payload.platform,
            case_ids=payload.case_ids,
            module=payload.module,
            run_all=payload.run_all,
            device_udid=payload.device_udid,
            appium_url=payload.appium_url,
            app_package=_default_app_package(payload, project),
            app_activity=_default_app_activity(payload, project),
            app_path=payload.app_path,
            bundle_id=payload.bundle_id or (project.bundle_id if payload.platform == "ios" else None),
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc)) from exc


@router.post("/execution/scripts/start")
def execution_scripts_start(
    payload: ScriptAdapterStartRequest,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Run validated generated Appium Python scripts via compatible execution adapter (protected engine preserved)."""
    try:
        result = start_script_adapter_execution(
            db,
            project_id=project.id,
            platform=payload.platform,
            case_ids=payload.case_ids or None,
            script_ids=payload.script_ids or None,
            device_udid=payload.device_udid,
            appium_url=payload.appium_url,
            app_package=payload.app_package,
            app_activity=payload.app_activity,
            app_build_path=payload.app_build_path,
            bundle_id=payload.bundle_id,
            allow_draft=payload.allow_draft,
            authorize_device=payload.authorize_device,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_execution_http_error(exc, context="Script execution start", project_id=project.id)
    if result.get("started"):
        invalidate_dashboard_cache(project.id)
    return result


@router.post("/execution/{run_id}/retry")
def execution_retry(
    run_id: str,
    payload: ExecutionRetryRequest = Body(default_factory=ExecutionRetryRequest),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Retry failed/blocked/error cases from an existing execution run."""
    try:
        result = retry_failed_execution(
            db,
            project_id=project.id,
            run_id=run_id,
            statuses=tuple(payload.statuses or ["failed", "blocked", "error"]),
            authorize_device=payload.authorize_device,
            allow_draft=payload.allow_draft,
        )
    except Exception as exc:  # noqa: BLE001
        _raise_execution_http_error(exc, context="Execution retry", project_id=project.id)
    if result.get("started"):
        invalidate_dashboard_cache(project.id)
    return result


@router.get("/execution/{run_id}/progress")
def execution_progress_snapshot(
    run_id: str,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    ex = db.scalar(select(Execution).where(Execution.project_id == project.id, Execution.run_id == run_id))
    if not ex:
        raise HTTPException(404, "Execution not found")
    live = get_adapter_progress(run_id) or get_progress(run_id)
    if live:
        return live
    return {
        "run_id": ex.run_id,
        "status": ex.status,
        "total": ex.total,
        "passed": ex.passed,
        "failed": ex.failed,
        "blocked": ex.blocked,
        "skipped": ex.skipped,
        "error_infra": ex.error_infra,
    }


@router.get("/execution/apps")
def list_execution_apps(project: Project = Depends(current_project)) -> dict[str, Any]:
    builds = list_project_app_builds(project.slug)
    return {"project_id": project.id, "total": len(builds), "items": builds}


@router.post("/execution/apps/upload")
async def upload_execution_app(
    file: UploadFile = File(...),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.apk_inventory import MAX_APK_BYTES, inspect_apk
    from tempfile import TemporaryDirectory
    from starlette.concurrency import run_in_threadpool

    content = await file.read(MAX_APK_BYTES + 1)
    if len(content) > MAX_APK_BYTES:
        raise HTTPException(413, "Build exceeds 512 MiB limit.")
    inventory = None
    try:
        if (file.filename or "app.apk").lower().endswith(".apk"):
            with TemporaryDirectory(prefix="portal-apk-") as tmp:
                candidate = Path(tmp) / "upload.apk"
                candidate.write_bytes(content)
                inventory = await run_in_threadpool(inspect_apk, candidate)
        saved = await run_in_threadpool(save_project_app_build, project.slug, file.filename or "app.apk", content)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    # Auto-persist extracted APK package / launch activity into project config when missing
    if isinstance(inventory, dict):
        changed = False
        if inventory.get("package") and not project.app_package:
            project.app_package = inventory["package"]
            changed = True
        if inventory.get("launch_activity"):
            cfg = db.scalar(
                select(AppConfig).where(AppConfig.project_id == project.id, AppConfig.key == "app_activity")
            )
            if cfg:
                cfg.value = inventory["launch_activity"]
            else:
                db.add(AppConfig(project_id=project.id, key="app_activity", value=inventory["launch_activity"]))
            changed = True
        if changed:
            db.commit()
    return {"project_id": project.id, **saved, "apk_inventory": inventory}


@router.get("/execution/plans")
def get_execution_plans(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.execution_plan_builder import list_execution_plans

    items = list_execution_plans(db, project.id)
    return {"project_id": project.id, "total": len(items), "items": items}


@router.get("/execution", response_model=list[ExecutionOut])
def list_executions(
    limit: int = 50, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> list[Execution]:
    return list(
        db.scalars(
            select(Execution)
            .where(Execution.project_id == project.id)
            .order_by(Execution.created_at.desc())
            .limit(limit)
        ).all()
    )


@router.get("/execution/active")
def list_active_executions(
    include_all_projects: bool = False,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Independent active runs for the Active Runs panel (device-level locks only).

    Switching platform/page/project in the UI must not interrupt workers — this endpoint
    is a lightweight snapshot used for progress, elapsed time, and per-run Stop controls.
    """
    return list_active_parallel_runs(
        db,
        project_id=None if include_all_projects else project.id,
        include_all_projects=include_all_projects,
    )


@router.get("/execution/batch/{batch_id}/summary")
def get_batch_execution_summary(
    batch_id: str,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Device-wise + case comparison matrix JSON for live dashboards (no fabricated counts)."""
    from app.services.execution_multi_device_reports import build_batch_summary

    try:
        return build_batch_summary(db, batch_id=batch_id, project_id=project.id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/execution/batch/{batch_id}/report/{kind}")
def download_batch_report(
    batch_id: str,
    kind: str,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> FileResponse:
    """Consolidated Android/iOS (or multi-device) report for a batch_id (excel/html/pdf/zip)."""
    from app.services.reports import generate_batch_consolidated_reports

    try:
        payload = generate_batch_consolidated_reports(db, batch_id=batch_id, project_id=project.id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    mapping = {
        "excel": payload.get("report_excel"),
        "html": payload.get("report_html"),
        "pdf": payload.get("report_pdf"),
        "zip": payload.get("report_zip"),
    }
    path = mapping.get(kind)
    if not path or not Path(path).exists():
        raise HTTPException(404, f"Batch {kind} report not available")
    media = {
        "excel": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "html": "text/html",
        "pdf": "application/pdf",
        "zip": "application/zip",
    }.get(kind, "application/octet-stream")
    return FileResponse(path, media_type=media, filename=Path(path).name)


@router.get("/execution/{run_id}", response_model=dict[str, Any])
def get_execution(
    run_id: str, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> dict[str, Any]:
    execution = _scoped_execution(db, project, run_id)
    results = list(db.scalars(select(ExecutionResult).where(ExecutionResult.execution_id == execution.id)).all())
    # Prefer DFD / module order when test case metadata is available.
    case_ids = [r.case_id for r in results]
    meta_rows = (
        list(
            db.scalars(
                select(TestCase).where(
                    TestCase.project_id == project.id,
                    TestCase.case_id.in_(case_ids),
                )
            ).all()
        )
        if case_ids
        else []
    )
    meta = {tc.case_id: tc for tc in meta_rows}

    def _result_sort_key(r: ExecutionResult) -> tuple:
        tc = meta.get(r.case_id)
        seq = tc.sequence_index if tc and tc.sequence_index is not None else 10**9
        dfd = tc.dfd_order if tc and tc.dfd_order is not None else 10**9
        serial = tc.serial_no if tc and tc.serial_no is not None else 10**9
        module = (tc.module or "") if tc else ""
        return (0 if (tc and tc.sequence_index is not None) else 1, seq, dfd, module, serial, r.case_id)

    results = sorted(results, key=_result_sort_key)
    from app.services.reports import _classify_run_metrics

    metrics = _classify_run_metrics(execution, results)
    return {
        "execution": ExecutionOut.model_validate(execution),
        "results": [ExecutionResultOut.model_validate(r) for r in results],
        "progress": get_adapter_progress(run_id) or get_progress(run_id),
        "summary_metrics": {
            "passed": execution.passed,
            "failed": execution.failed,
            "assertion_failed": metrics["assertion_failed"],
            "locator_failed": metrics["locator_failed"],
            "navigation_failed": metrics["navigation_failed"],
            "blocked": execution.blocked,
            "skipped": execution.skipped,
            "skipped_platform": metrics["skipped_platform"],
            "skipped_fixture": metrics["skipped_fixture"],
            "error_infra": execution.error_infra,
            "not_executed": metrics["not_executed"],
            "product_pass_rate": metrics["product_pass_rate"],
        },
    }


@router.post("/execution/{run_id}/cancel", response_model=ExecutionOut)
def cancel_execution(
    run_id: str, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> Execution:
    _scoped_execution(db, project, run_id)
    execution = request_cancel(db, run_id)
    if not execution:
        raise HTTPException(404, "Execution not found")
    from app.services.script_execution_adapter import cancel_active_adapter_run

    cancel_active_adapter_run(run_id, db=db)
    db.refresh(execution)
    return execution


@router.get("/execution/{run_id}/summary")
def get_execution_group_summary(
    run_id: str,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Summary for a run; expands to full batch matrix when the run has batch_id."""
    from app.services.execution_multi_device_reports import build_run_summary

    try:
        return build_run_summary(db, run_id=run_id, project_id=project.id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/execution/{run_id}/report/{kind}")
def download_report(
    run_id: str, kind: str, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> FileResponse:
    execution = _scoped_execution(db, project, run_id)
    if kind in {"pdf", "zip", "professional-html", "professional-excel"}:
        from app.services.execution_multi_device_reports import (
            build_run_summary,
            generate_professional_group_reports,
        )

        summary = build_run_summary(db, run_id=run_id, project_id=project.id)
        payload = generate_professional_group_reports(db, summary=summary)
        mapping = {
            "pdf": payload.get("report_pdf"),
            "zip": payload.get("report_zip"),
            "professional-html": payload.get("report_html"),
            "professional-excel": payload.get("report_excel"),
        }
        path = mapping.get(kind)
        if not path or not Path(path).exists():
            raise HTTPException(404, f"{kind} report not available")
        media = {
            "pdf": "application/pdf",
            "zip": "application/zip",
            "professional-html": "text/html",
            "professional-excel": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        }.get(kind, "application/octet-stream")
        return FileResponse(path, media_type=media, filename=Path(path).name)

    mapping = {
        "excel": execution.report_excel,
        "html": execution.report_html,
        "junit": execution.report_junit,
    }
    path = mapping.get(kind)
    if not path or not Path(path).exists():
        raise HTTPException(404, "Report not available")
    return FileResponse(path, filename=Path(path).name)


def _case_artifact_dir(run_id: str, case_id: str) -> Path:
    return settings.artifacts_dir / run_id / case_id


@router.get("/execution/{run_id}/cases/{case_id}/artifacts")
def list_case_artifacts(
    run_id: str,
    case_id: str,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """List fail logs / screenshots / page source for a case under a run."""
    execution = _scoped_execution(db, project, run_id)
    result = db.scalar(
        select(ExecutionResult).where(
            ExecutionResult.execution_id == execution.id,
            ExecutionResult.case_id == case_id,
        )
    )
    art = _case_artifact_dir(run_id, case_id)
    files: list[dict[str, Any]] = []
    if art.is_dir():
        for path in sorted(art.iterdir()):
            if not path.is_file():
                continue
            files.append(
                {
                    "name": path.name,
                    "size": path.stat().st_size,
                    "url": f"/api/execution/{run_id}/cases/{case_id}/artifacts/{path.name}",
                }
            )
    fail_log = ""
    log_file = art / "fail.log"
    if log_file.exists():
        fail_log = log_file.read_text(encoding="utf-8", errors="replace")
    elif result and result.message:
        fail_log = result.message
    return {
        "run_id": run_id,
        "case_id": case_id,
        "status": result.status if result else None,
        "failure_kind": result.failure_kind if result else None,
        "message": result.message if result else None,
        "screenshot_path": result.screenshot_path if result else None,
        "page_source_path": result.page_source_path if result else None,
        "fail_log": fail_log,
        "files": files,
        "artifact_dir": str(art) if art.exists() else None,
    }


@router.get("/execution/{run_id}/cases/{case_id}/artifacts/{filename}")
def download_case_artifact(
    run_id: str,
    case_id: str,
    filename: str,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> FileResponse:
    _scoped_execution(db, project, run_id)
    # Prevent path traversal
    safe_name = Path(filename).name
    path = _case_artifact_dir(run_id, case_id) / safe_name
    if not path.exists() or not path.is_file():
        raise HTTPException(404, "Artifact not found")
    media = None
    if safe_name.lower().endswith(".png"):
        media = "image/png"
    elif safe_name.lower().endswith(".xml"):
        media = "application/xml"
    elif safe_name.lower().endswith((".log", ".txt", ".json")):
        media = "text/plain"
    return FileResponse(path, filename=safe_name, media_type=media)


@router.get("/apps")
def list_apps() -> dict[str, Any]:
    apps = []
    for path in settings.apps_dir.glob("*"):
        if path.suffix.lower() in {".apk", ".ipa", ".aab"}:
            apps.append({"name": path.name, "path": str(path), "size": path.stat().st_size})
    return {"items": apps}


@router.post("/apps/upload")
async def upload_app(file: UploadFile = File(...)) -> dict[str, Any]:
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in {".apk", ".ipa", ".aab"}:
        raise HTTPException(400, "Only APK/IPA/AAB supported")
    dest = settings.apps_dir / (file.filename or f"app{suffix}")
    dest.write_bytes(await file.read())
    return {"name": dest.name, "path": str(dest)}


@router.get("/figma/versions", response_model=list[FigmaVersionOut])
def get_figma_versions(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> list[FigmaVersionOut]:
    return [FigmaVersionOut.model_validate(row) for row in list_figma_versions(db, project.id)]


@router.post("/figma/versions", response_model=FigmaVersionOut)
def post_figma_version(
    payload: FigmaVersionCreate,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> FigmaVersionOut:
    row = create_figma_version(
        db,
        project.id,
        file_key=payload.file_key,
        source_hash=payload.source_hash,
        version_id=payload.version_id,
        export_path=payload.export_path,
        notes=payload.notes,
    )
    return FigmaVersionOut.model_validate(row)


@router.post("/figma/ingest", response_model=FigmaIngestResult)
def post_figma_ingest(
    payload: FigmaIngestRequest | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> FigmaIngestResult:
    body = payload or FigmaIngestRequest()
    try:
        result = ingest_figma_export(
            db,
            project.id,
            project_slug=project.slug,
            path=body.path,
            seed_nav_flows=body.seed_nav_flows,
            allow_global_legacy=body.allow_global_legacy,
        )
    except GlobalLegacySourceRequired as exc:
        raise HTTPException(409, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return FigmaIngestResult.model_validate(result)


@router.post("/figma/reprocess-cached")
def post_figma_reprocess_cached(
    payload: FigmaIngestRequest | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Reprocess the latest cached Figma JSON without live Figma API calls; flag invalid screens/cases."""
    body = payload or FigmaIngestRequest()
    try:
        return reprocess_cached_figma(
            db,
            project.id,
            project_slug=project.slug,
            path=body.path,
            seed_nav_flows=body.seed_nav_flows,
        )
    except GlobalLegacySourceRequired as exc:
        raise HTTPException(409, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/figma/readiness")
def get_figma_readiness(
    refresh: bool = Query(False),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Figma Readiness Report (post-import). Never marks unverified records automation-ready."""
    from app.services.figma_readiness import build_figma_readiness_report, get_last_figma_readiness_report

    if not refresh:
        cached = get_last_figma_readiness_report(db, project.id)
        if cached:
            return cached
    return build_figma_readiness_report(db, project.id)


@router.get("/projects/{project_id}/scope-config")
def get_project_scope_config(
    project_id: int,
    project: Project = Depends(path_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.project_scope import get_scope_config, list_presets

    if project_id != project.id:
        raise HTTPException(400, "project_id must match active project")
    return {"config": get_scope_config(db, project.id), "presets": list_presets()}


@router.put("/projects/{project_id}/scope-config")
def put_project_scope_config(
    project_id: int,
    payload: dict[str, Any],
    project: Project = Depends(path_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.project_scope import list_presets, save_scope_config

    if project_id != project.id:
        raise HTTPException(400, "project_id must match active project")
    cfg = save_scope_config(db, project.id, payload if isinstance(payload, dict) else {})
    return {"config": cfg, "presets": list_presets()}


@router.post("/projects/{project_id}/scope/preview")
def post_project_scope_preview(
    project_id: int,
    payload: dict[str, Any] | None = None,
    project: Project = Depends(path_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.project_scope import preview_scope

    if project_id != project.id:
        raise HTTPException(400, "project_id must match active project")
    return preview_scope(db, project.id, payload if isinstance(payload, dict) else None)


@router.post("/projects/{project_id}/scope/apply")
def post_project_scope_apply(
    project_id: int,
    payload: dict[str, Any] | None = None,
    project: Project = Depends(path_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.project_scope import apply_scope

    if project_id != project.id:
        raise HTTPException(400, "project_id must match active project")
    actor = getattr(user, "email", None) or getattr(user, "display_name", None) or "scope_apply"
    return apply_scope(db, project.id, user=str(actor), config=payload if isinstance(payload, dict) else None)


@router.post("/projects/{project_id}/screens/classify")
def post_screens_classify(
    project_id: int,
    project: Project = Depends(path_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.project_scope import get_scope_config
    from app.services.screen_naming import apply_screen_classification

    if project_id != project.id:
        raise HTTPException(400, "project_id must match active project")
    cfg = get_scope_config(db, project.id)
    return apply_screen_classification(
        db,
        project.id,
        module_overrides=cfg.get("module_overrides") if isinstance(cfg.get("module_overrides"), dict) else None,
    )


@router.patch("/screens/{screen_id}/display-name")
def patch_screen_display_name(
    screen_id: int,
    payload: dict[str, Any],
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.screen_naming import set_screen_display_name

    display_name = str((payload or {}).get("display_name") or "").strip()
    if not display_name:
        raise HTTPException(400, "display_name is required")
    try:
        return set_screen_display_name(
            db,
            project.id,
            screen_id,
            display_name,
            lock=bool((payload or {}).get("lock", True)),
        )
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


def _figma_config_out(db: Session, project: Project, status: dict) -> FigmaConfigOut:
    from app.schemas import FigmaAccountOut
    from app.services.figma_client import cached_figma_account
    from app.services.figma_rate_limit import rate_limit_state

    account = cached_figma_account(db, project.id)
    rl = rate_limit_state(db, project.id)
    return FigmaConfigOut(
        project_id=project.id,
        figma_file_url=project.figma_file_url,
        figma_file_key=project.figma_file_key,
        token_configured=bool(status.get("configured")),
        token_source=status.get("source"),
        token_hint=status.get("hint"),
        token_masked=status.get("token_masked"),
        token_saved_at=status.get("saved_at"),
        token_expires_at=status.get("expires_at"),
        token_days_remaining=status.get("days_remaining"),
        token_seconds_remaining=status.get("seconds_remaining"),
        token_expired=bool(status.get("expired")),
        token_validity_days=int(status.get("validity_days") or 90),
        account=FigmaAccountOut.model_validate(account) if account else None,
        rate_limit_limited=bool(rl.get("limited")),
        rate_limit_until=rl.get("limited_until"),
    )


@router.get("/figma/config", response_model=FigmaConfigOut)
def get_figma_config(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> FigmaConfigOut:
    status = token_status(db, project.id)
    return _figma_config_out(db, project, status)


@router.get("/figma/connection-status")
def get_figma_connection_status(
    ping: bool = False,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return figma_connection_status(db, project.id, ping=ping)


@router.put("/figma/config", response_model=FigmaConfigOut)
def put_figma_config(
    payload: FigmaConfigUpdate,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> FigmaConfigOut:
    if payload.clear_rate_limit and not (
        payload.figma_access_token or payload.clear_token or payload.figma_file_url is not None or payload.figma_file_key is not None
    ):
        from app.services.figma_rate_limit import clear_rate_limit_block

        from app.services.figma_rate_limit import rate_limit_state
        if rate_limit_state(db, project.id).get("limited"):
            raise HTTPException(409, "Figma provider cooldown is still active; local clearing cannot reset it.")
        clear_rate_limit_block(db, project.id)
        status = token_status(db, project.id)
        return _figma_config_out(db, project, status)

    update_project_figma_config(
        db,
        project,
        figma_file_url=payload.figma_file_url,
        figma_file_key=payload.figma_file_key,
        figma_access_token=payload.figma_access_token,
        clear_token=payload.clear_token,
    )
    if payload.clear_rate_limit:
        from app.services.figma_rate_limit import clear_rate_limit_block

        clear_rate_limit_block(db, project.id)
    # After saving a new token, ping /v1/me to resolve the Figma account and drop any
    # leftover rate-limit lock from a previous account (never returns the token).
    if payload.figma_access_token and not payload.clear_token:
        figma_connection_status(db, project.id, ping=True)
    # Never echo token. Re-read status only.
    status = token_status(db, project.id)
    return _figma_config_out(db, project, status)


@router.get("/figma/fetch/progress")
def get_figma_fetch_progress_route(
    project: Project = Depends(current_project),
) -> dict[str, Any]:
    """Live stage-by-stage progress of the active or most recent Figma fetch for this project."""
    return get_fetch_progress(project.id)


@router.post("/figma/fetch")
def post_figma_fetch(
    payload: FigmaFetchRequest | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    body = payload or FigmaFetchRequest()
    try:
        result = fetch_figma_file(
            db,
            project,
            file_key=body.file_key,
            file_url=body.file_url,
            persist_config=body.persist_config,
            force_live_fetch=body.force_live_fetch,
        )
    except Exception as exc:
        cur_pct = min(95, int(get_fetch_progress(project.id).get("percent") or 0))
        set_fetch_progress(
            project.id,
            status="failed",
            stage="failed",
            label="Figma fetch failed",
            percent=cur_pct,
            detail=str(exc),
        )
        raise
    if not result.get("ok"):
        mode = str(result.get("mode") or "failed")
        cur_pct = min(95, int(get_fetch_progress(project.id).get("percent") or 0))
        set_fetch_progress(
            project.id,
            status="rate_limited" if mode == "rate_limited" else "failed",
            stage=mode,
            label="Figma rate limit reached" if mode == "rate_limited" else "Figma fetch did not complete",
            percent=cur_pct,
            detail=str(result.get("message") or ""),
            file_key=result.get("file_key"),
        )
        # Soft response — still 200 with clear mode so UI can fall back to ingest.
        return result

    if body.ingest_after_fetch and result.get("export_path"):
        set_fetch_progress(
            project.id,
            status="running",
            stage="ingesting",
            label="Ingesting screens, locators & navigation into portal DB…",
            percent=88,
            file_key=result.get("file_key"),
            scope_node_id=result.get("scope_node_id"),
        )
        try:
            ingest = ingest_figma_export(
                db,
                project.id,
                project_slug=project.slug,
                path=result["export_path"],
                seed_nav_flows=body.seed_nav_flows,
                restore_removed=bool(result.get("scope_node_id")),
            )
            result["ingest"] = {
                "screens_upserted": ingest.get("screens_upserted"),
                "screens_restored": ingest.get("screens_restored"),
                "screens_skipped_removed": ingest.get("screens_skipped_removed"),
                "elements_upserted": ingest.get("elements_upserted"),
                "figma_version_id": ingest.get("figma_version_id"),
                "nav_flows": ingest.get("nav_flows"),
                "scope_validation": ingest.get("scope_validation"),
                "message": ingest.get("message"),
            }
            result["message"] = f"{result['message']} · {ingest.get('message')}"
        except Exception as exc:
            result["ingest_error"] = str(exc)
            result["ok"] = False
            result["mode"] = "ingest_error"
            result["message"] = f"Figma snapshot downloaded but database persistence failed: {exc}"
            set_fetch_progress(
                project.id,
                status="failed",
                stage="ingest_failed",
                label="Figma persistence failed",
                percent=88,
                detail=str(exc),
                file_key=result.get("file_key"),
                scope_node_id=result.get("scope_node_id"),
            )
            return result

    sv_status = (result.get("scope_validation") or {}).get("status")
    set_fetch_progress(
        project.id,
        status="warning" if sv_status == "navigation_only_scope" else "completed",
        stage="navigation_only_scope" if sv_status == "navigation_only_scope" else "completed",
        label=(
            "Navigation-only scope detected (0 mobile screens)"
            if sv_status == "navigation_only_scope"
            else "Figma fetch complete"
        ),
        percent=100,
        detail=str(result.get("message") or ""),
        file_key=result.get("file_key"),
        scope_node_id=result.get("scope_node_id"),
    )
    return result


@router.post("/figma/check-changes")
def post_figma_check_changes(
    payload: FigmaCheckChangesRequest | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    body = payload or FigmaCheckChangesRequest()
    compare_to = (body.compare_to or "last_export").strip().lower()
    if compare_to not in {"last_export", "disk", "db"}:
        raise HTTPException(400, "compare_to must be one of: last_export, disk, db")
    return check_figma_changes(db, project, path=body.path, compare_to=compare_to)


@router.post("/figma/pipeline/run")
def post_figma_pipeline_run(
    payload: PipelineRunRequest | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    body = payload or PipelineRunRequest()
    if body.resume_job_id:
        legacy = get_pipeline_job(body.resume_job_id)
        if legacy:
            try:
                return start_pipeline_job(
                    db,
                    project,
                    path=body.path,
                    include_generate_dry_run=body.include_generate_dry_run,
                    resume_job_id=body.resume_job_id,
                    run_async=body.run_async,
                )
            except LookupError as exc:
                raise HTTPException(404, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
    try:
        job = start_orchestration_job(
            db,
            project,
            handler_type="pipeline_e2e",
            input_payload={
                "path": body.path,
                "include_generate_dry_run": body.include_generate_dry_run,
            },
            idempotency_key=None,
            run_async=body.run_async,
        )
        view = to_pipeline_job_view(job)
        return view if view else job
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/orchestrator/jobs", response_model=OrchestratorJobOut)
def post_orchestrator_job(
    payload: OrchestratorJobStart,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return start_orchestration_job(
            db,
            project,
            handler_type=payload.handler_type,
            input_payload=payload.input,
            user_id=payload.user_id,
            idempotency_key=payload.idempotency_key,
            token_budget=payload.token_budget,
            run_async=payload.run_async,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/orchestrator/jobs/{job_id}", response_model=OrchestratorJobOut)
def get_orchestrator_job_route(
    job_id: str,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    job = get_orchestration_job(db, job_id)
    if not job or job.get("project_id") != project.id:
        raise HTTPException(404, f"Orchestration job {job_id} not found for this project")
    return job


@router.get("/workflow/stages")
def get_workflow_stages() -> dict[str, Any]:
    return {"stages": list(WORKFLOW_STAGES)}


@router.get("/workflow/jobs")
def get_workflow_jobs_list(
    limit: int = Query(30, ge=1, le=100),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    items = list_workflow_jobs(db, project.id, limit=limit)
    return {"project_id": project.id, "total": len(items), "items": items}


@router.post("/workflow/jobs")
def post_start_workflow_job(
    payload: WorkflowJobStartRequest,
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Start complete end-to-end or single-stage persistent workflow job (prevents duplicates)."""
    try:
        return start_workflow_job(
            db,
            project,
            stages=payload.stages or None,
            context=payload.context,
            job_type=payload.job_type,
            idempotency_key=payload.idempotency_key,
            created_by=user.email,
            run_async=True,
        )
    except DuplicateWorkflowJobError as exc:
        raise HTTPException(
            409,
            detail={"message": str(exc), "existing_job_id": exc.existing_job_id},
        ) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/workflow/jobs/{job_id}")
def get_workflow_job_detail(
    job_id: str,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    job = get_workflow_job(db, project.id, job_id)
    if not job:
        raise HTTPException(404, "Workflow job not found")
    return job


@router.post("/workflow/jobs/{job_id}/resume")
def post_resume_workflow_job(
    job_id: str,
    payload: WorkflowJobResumeRequest = Body(default_factory=WorkflowJobResumeRequest),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return resume_workflow_job(
            db,
            project.id,
            job_id,
            context_updates=payload.context_updates or None,
            run_async=True,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/workflow/jobs/{job_id}/approve-gate")
def post_approve_workflow_gate(
    job_id: str,
    payload: WorkflowGateApproveRequest = Body(default_factory=WorkflowGateApproveRequest),
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return approve_workflow_gate(
            db,
            project.id,
            job_id,
            approve_draft_cases=payload.approve_draft_cases,
            authorize_device=payload.authorize_device,
            device_udid=payload.device_udid,
            app_build_path=payload.app_build_path,
            user_email=user.email,
            resume=payload.resume,
            run_async=True,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/workflow/jobs/{job_id}/cancel")
def post_cancel_workflow_job(
    job_id: str,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return cancel_workflow_job(db, project.id, job_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/orchestrator/jobs/{job_id}/cancel", response_model=OrchestratorJobOut)
def post_orchestrator_job_cancel(
    job_id: str,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return cancel_orchestration_job(db, job_id, project.id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/figma/pipeline/jobs")
def get_figma_pipeline_jobs(
    project: Project = Depends(current_project),
    limit: int = Query(20, ge=1, le=100),
) -> dict[str, Any]:
    return {"items": list_pipeline_jobs(project.id, limit=limit)}


@router.get("/figma/pipeline/{job_id}")
def get_figma_pipeline_job(
    job_id: str,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    orch = get_orchestration_job(db, job_id)
    if orch and orch.get("project_id") == project.id:
        view = to_pipeline_job_view(orch)
        if view:
            return view
    job = get_pipeline_job(job_id)
    if not job:
        raise HTTPException(404, f"Pipeline job {job_id} not found")
    if job.get("project_id") != project.id:
        raise HTTPException(404, f"Pipeline job {job_id} not found for this project")
    return job


@router.get("/screens", response_model=dict[str, Any])
def get_screens(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    q: str | None = Query(None),
    figma_version_id: int | None = Query(None),
    limit: int = Query(500, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    removed: bool = Query(False, description="List soft-removed screens instead of active ones"),
) -> dict[str, Any]:
    stmt = select(Screen).where(Screen.project_id == project.id)
    if removed:
        stmt = stmt.where(Screen.removed_at.isnot(None)).execution_options(**{INCLUDE_REMOVED: True})
    if figma_version_id is not None:
        stmt = stmt.where(Screen.figma_version_id == figma_version_id)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Screen.name.ilike(like), Screen.screen_code.ilike(like), Screen.figma_node_id.ilike(like)))
    opts = {INCLUDE_REMOVED: True} if removed else {}
    total = db.scalar(select(func.count()).select_from(stmt.subquery()).execution_options(**opts)) or 0
    rows = db.scalars(
        stmt.order_by(
            Screen.flow_order.asc().nullslast(),
            Screen.screen_order.asc().nullslast(),
            Screen.screen_code.asc(),
        )
        .offset(offset)
        .limit(limit)
    ).all()
    from app.services.screen_naming import read_naming_from_fingerprint

    items: list[ScreenOut] = []
    for row in rows:
        out = ScreenOut.model_validate(row)
        naming = read_naming_from_fingerprint(row.fingerprint)
        out.original_name = naming.get("original_name") or row.name
        out.display_name = naming.get("display_name") or row.name
        out.functional_module = naming.get("functional_module")
        out.module_status = naming.get("module_status")
        out.page_name = naming.get("page_name")
        out.element_count = (
            db.scalar(
                select(func.count())
                .select_from(Element)
                .where(Element.project_id == project.id, Element.screen_id == row.id)
                .execution_options(**opts)
            )
            or 0
        )
        out.locator_count = (
            db.scalar(
                select(func.count())
                .select_from(Locator)
                .where(Locator.project_id == project.id, Locator.screen_id == row.id)
                .execution_options(**opts)
            )
            or 0
        )
        items.append(out)
    return {"total": total, "items": items}


@router.get("/figma/hierarchy", response_model=dict[str, Any])
def get_figma_hierarchy(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.figma_hierarchy import build_project_hierarchy

    return build_project_hierarchy(db, project.id)


@router.get("/locators/automation-id-review", response_model=dict[str, Any])
def get_automation_id_review(
    platform: str = Query("android"),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.figma_hierarchy import build_automation_id_review

    return build_automation_id_review(db, project.id, platform=platform)


@router.post("/locators/automation-id-review/feedback", response_model=dict[str, Any])
def post_automation_id_feedback(
    payload: AutomationIdFeedbackRequest,
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.figma_hierarchy import apply_automation_id_feedback

    return apply_automation_id_feedback(
        db,
        project.id,
        [item.model_dump() for item in payload.items],
        actor=user.email,
    )


@router.get("/locators/automation-id-review/export", response_model=None)
def download_automation_id_review_csv(
    platform: str = Query("android"),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
):
    from app.services.figma_hierarchy import export_automation_id_review_csv
    from fastapi.responses import StreamingResponse

    csv_text = export_automation_id_review_csv(db, project.id, platform=platform)
    filename = f"{project.slug}_automation_id_review_{platform}.csv"
    return StreamingResponse(
        iter([csv_text.encode("utf-8-sig")]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/locators/automation-id-review/reconcile", response_model=dict[str, Any])
async def post_reconcile_automation_ids(
    file: UploadFile = File(...),
    platform: str = Query("android"),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.figma_hierarchy import (
        parse_automation_id_workbook,
        reconcile_automation_ids_with_workbook,
    )

    raw_bytes = await file.read()
    try:
        expected_rows = parse_automation_id_workbook(raw_bytes, file.filename or "workbook.xlsx")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return reconcile_automation_ids_with_workbook(
        db, project.id, expected_rows, platform=platform
    )


@router.post("/screens/{screen_id}/refresh-figma")
def refresh_screen_figma(
    screen_id: int,
    payload: dict[str, Any] = Body(default_factory=dict),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.figma_screen_refresh import refresh_screen_from_figma

    return refresh_screen_from_figma(
        db,
        project.id,
        screen_id,
        file_key=payload.get("file_key"),
        platform=str(payload.get("platform") or "android"),
        restore_if_removed=bool(payload.get("restore_if_removed", True)),
    )


@router.get("/screens/{screen_id}/elements", response_model=list[ElementOut])
def get_screen_elements(
    screen_id: int,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> list[ElementOut]:
    screen = db.get(Screen, screen_id)
    if not screen or screen.project_id != project.id:
        raise HTTPException(404, "Screen not found")
    rows = db.scalars(
        select(Element)
        .where(Element.project_id == project.id, Element.screen_id == screen_id)
        .order_by(Element.element_key)
    ).all()
    return [ElementOut.model_validate(row) for row in rows]


@router.post("/elements/{element_id}/exclusion")
def set_element_ui_exclusion(
    element_id: int,
    payload: dict[str, Any],
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Persist an explicit element-level UI verification exclusion/inclusion (UI-LOC-001 Phase 4).

    Preserved across Figma synchronization, test regeneration, AI improvement, and restarts.
    """
    el = db.get(Element, element_id)
    if not el or el.project_id != project.id:
        raise HTTPException(404, "Element not found")
    excluded = bool(payload.get("excluded_from_ui", False))
    reason_raw = str(payload.get("exclusion_reason") or "").strip()
    el.excluded_from_ui = excluded
    el.exclusion_reason = (reason_raw or "Excluded by QA/product decision (UI-LOC-001)") if excluded else None
    db.commit()
    db.refresh(el)
    invalidate_dashboard_cache(project.id)
    return {
        "element": ElementOut.model_validate(el).model_dump(),
        "excluded_from_ui": bool(el.excluded_from_ui),
        "exclusion_reason": el.exclusion_reason,
    }


@router.get("/screens/{screen_id}/preview", response_model=ScreenPreviewOut)
def get_screen_preview(
    screen_id: int,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> ScreenPreviewOut:
    screen = db.get(Screen, screen_id)
    if not screen or screen.project_id != project.id:
        raise HTTPException(404, "Screen not found")
    ctx = build_screen_preview(db, screen)
    rows = db.scalars(
        select(Element)
        .where(Element.project_id == project.id, Element.screen_id == screen_id)
        .order_by(Element.element_key)
    ).all()
    base = [ElementOut.model_validate(row).model_dump() for row in rows]
    enriched = enrich_element_previews(ctx, base)
    payload = {k: v for k, v in ctx.items() if k not in {"export_component_by_key", "export_component_index_size"}}
    payload["elements"] = [ElementOut(**row) for row in enriched]
    return ScreenPreviewOut(**payload)


@router.get("/figma/preview-file")
def get_figma_preview_file(
    path: str = Query(..., min_length=1),
    project: Project = Depends(current_project),
) -> FileResponse:
    del project  # scope to authenticated project session; path constrained to data/
    normalized = path.replace("\\", "/").lstrip("/")
    if ".." in normalized.split("/"):
        raise HTTPException(400, "Invalid path")
    file_path = (DATA_DIR / normalized).resolve()
    try:
        file_path.relative_to(DATA_DIR.resolve())
    except ValueError as exc:
        raise HTTPException(400, "Invalid path") from exc
    if not file_path.is_file():
        raise HTTPException(404, "Preview file not found")
    media = None
    lower = file_path.name.lower()
    if lower.endswith(".png"):
        media = "image/png"
    elif lower.endswith((".jpg", ".jpeg")):
        media = "image/jpeg"
    elif lower.endswith(".webp"):
        media = "image/webp"
    elif lower.endswith(".svg"):
        media = "image/svg+xml"
    return FileResponse(file_path, filename=file_path.name, media_type=media)


@router.get("/nav-flows", response_model=list[NavFlowOut])
def get_nav_flows(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> list[NavFlowOut]:
    return [NavFlowOut.model_validate(row) for row in list_nav_flows(db, project.id)]


@router.post("/nav-flows", response_model=NavFlowOut)
def post_nav_flow(
    payload: NavFlowCreate,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> NavFlowOut:
    if payload.from_screen_id is not None:
        screen = db.get(Screen, payload.from_screen_id)
        if not screen or screen.project_id != project.id:
            raise HTTPException(400, "from_screen_id not in project")
    if payload.to_screen_id is not None:
        screen = db.get(Screen, payload.to_screen_id)
        if not screen or screen.project_id != project.id:
            raise HTTPException(400, "to_screen_id not in project")
    row = create_nav_flow(
        db,
        project.id,
        flow_key=payload.flow_key,
        steps=payload.steps,
        from_screen_id=payload.from_screen_id,
        to_screen_id=payload.to_screen_id,
        case_ids=payload.case_ids,
    )
    return NavFlowOut.model_validate(row)


@router.post("/nav-flows/seed")
def post_nav_flows_seed(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Upsert NavFlow rows from data/suite_build/automation_cache/dfd_nav_map.json (does not alter nav.py)."""
    return seed_nav_flows_from_dfd_map(db, project.id)


@router.get("/nav-flows/graph", response_model=NavFlowGraphOut)
def get_nav_flows_graph(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> NavFlowGraphOut:
    """Nodes (screens) and edges (nav_flow rows with both endpoints) for flow preview — empty when unset."""
    return NavFlowGraphOut.model_validate(build_nav_flow_graph(db, project.id))


@router.get("/nav-flows/paths")
def get_nav_flows_paths(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Ordered documented & resolved navigation paths (including alternative branches)."""
    paths = documented_paths(db, project.id)
    return {"project_id": project.id, "path_count": len(paths), "paths": paths}


@router.post("/nav-flows/rebuild")
def post_nav_flows_rebuild(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Re-resolve navigation edges from the project's latest archived Figma export (no live Figma call)."""
    result = rebuild_nav_flows_from_latest_figma(db, project.id)
    invalidate_dashboard_cache(project.id)
    return result


@router.post("/nav-flows/clarify", response_model=NavFlowOut)
def post_nav_flow_clarify(
    payload: NavFlowClarifyRequest,
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> NavFlowOut:
    """Resolve an unresolved navigation connection via human clarification (preserved across rebuilds)."""
    try:
        edge = clarify_nav_flow(
            db,
            project.id,
            payload.flow_id,
            to_screen_id=payload.to_screen_id,
            from_screen_id=payload.from_screen_id,
            trigger_locator=payload.trigger_locator,
            user=user.email,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    invalidate_dashboard_cache(project.id)
    return NavFlowOut.model_validate(edge)


@router.get("/knowledge")
def get_knowledge(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    q: str | None = Query(None, description="Keyword search"),
    scope: str | None = Query(None, description="global | project | all (default all visible)"),
    category: str | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    items, total = list_knowledge_records(
        db,
        project_id=project.id,
        q=q,
        scope=scope if scope in ("global", "project") else None,
        category=category,
        limit=limit,
        offset=offset,
    )
    return {
        "project_id": project.id,
        "total": total,
        "items": [KnowledgeRecordOut.model_validate(r) for r in items],
    }


@router.post("/knowledge", response_model=KnowledgeRecordOut)
def post_knowledge(
    payload: KnowledgeRecordCreate,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> KnowledgeRecordOut:
    blob = f"{payload.title}\n{payload.body}\n{payload.summary or ''}"
    if contains_blocked_secrets(blob):
        raise HTTPException(400, "Refusing to store content that looks like secrets or credentials")
    row = KnowledgeRecord(
        project_id=project.id,
        scope="project",
        source=payload.source,
        version=payload.version,
        category=payload.category,
        title=payload.title,
        body=payload.body,
        summary=payload.summary,
        approval_status=payload.approval_status,
        confidence=payload.confidence,
        evidence_ref=payload.evidence_ref,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return KnowledgeRecordOut.model_validate(row)


@router.patch("/knowledge/{record_id}", response_model=KnowledgeRecordOut)
def patch_knowledge(
    record_id: int,
    payload: KnowledgeRecordUpdate,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> KnowledgeRecordOut:
    row = get_knowledge_record(db, record_id, project.id)
    if not row:
        raise HTTPException(404, "Knowledge record not found")
    if row.project_id is None:
        raise HTTPException(403, "Global seeded records are read-only")
    data = payload.model_dump(exclude_unset=True)
    blob = "\n".join(str(v) for v in data.values() if v is not None)
    if contains_blocked_secrets(blob):
        raise HTTPException(400, "Refusing to store content that looks like secrets or credentials")
    for key, value in data.items():
        setattr(row, key, value)
    db.commit()
    db.refresh(row)
    return KnowledgeRecordOut.model_validate(row)


@router.get("/nav-flows/diagnostics")
def get_nav_flow_diagnostics(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.nav_flows import build_navigation_diagnostics

    return build_navigation_diagnostics(db, project.id)


@router.post("/nav-flows/approve")
def post_approve_nav_flows(
    payload: dict[str, Any] = Body(default_factory=dict),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.nav_flows import approve_nav_flows

    flow_ids = payload.get("flow_ids")
    approve_all = bool(payload.get("approve_all_resolved", False))
    res = approve_nav_flows(
        db,
        project.id,
        flow_ids=[int(x) for x in flow_ids] if isinstance(flow_ids, list) else None,
        approve_all_resolved=approve_all,
    )
    invalidate_dashboard_cache(project.id)
    return res


@router.post("/nav-flows/import")
def post_import_nav_mapping(
    payload: dict[str, Any] = Body(...),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.nav_flows import import_nav_mapping

    edges = payload.get("edges") if isinstance(payload.get("edges"), list) else []
    source = str(payload.get("source") or "plugin_or_manual_import")
    res = import_nav_mapping(db, project.id, edges=edges, source=source)
    invalidate_dashboard_cache(project.id)
    return res


@router.get("/nav-flows/report/download")
def download_nav_report(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
):
    from fastapi.responses import Response
    from app.services.nav_flows import navigation_report_csv

    csv_text = navigation_report_csv(db, project.id)
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{project.slug}-navigation-report.csv"'},
    )


@router.get("/clarifications")
def get_clarifications(
    status: str | None = None,
    category: str | None = None,
    priority: str | None = None,
    q: str | None = None,
    resolution_source: str | None = None,
    screen_id: int | None = None,
    module: str | None = None,
    blocked_category: str | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.qa_clarifications import list_clarifications

    return list_clarifications(
        db, project.id, status=status, category=category, priority=priority, q=q,
        resolution_source=resolution_source, screen_id=screen_id, module=module,
        blocked_category=blocked_category,
    )


@router.post("/clarifications/sync")
def post_sync_clarifications(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.qa_clarifications import sync_qa_clarifications

    return sync_qa_clarifications(db, project.id)


@router.post("/clarifications/auto-resolve")
def post_auto_resolve_clarifications(
    payload: dict[str, Any] = Body(default={}),
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Deterministically auto-resolve all unambiguous clarifications from Figma, approved DFD,
    requirements, KB rules, and previous QA answers (0 AI tokens)."""
    from app.services.navigation_resolver import reevaluate_and_reconcile_project

    reeval_dfd = bool(payload.get("reevaluate_dfd", False))
    return reevaluate_and_reconcile_project(
        db,
        project.id,
        reevaluate_dfd=reeval_dfd,
        actor=user.email,
    )


@router.post("/clarifications/reevaluate")
def post_reevaluate_clarifications(
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Re-evaluate Figma + DFD + KB evidence, auto-resolve unambiguous questions, and revalidate
    impacted test cases without consuming AI tokens."""
    from app.services.navigation_resolver import reevaluate_and_reconcile_project

    return reevaluate_and_reconcile_project(
        db,
        project.id,
        reevaluate_dfd=True,
        actor=user.email,
    )


@router.post("/clarifications/apply-kb-rules")
def post_apply_kb_rules_clarifications(
    payload: dict[str, Any] = Body(default={}),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.nav_error_kb_rule import apply_kb_error_navigation_rule

    regenerate = bool(payload.get("regenerate_impacted", True))
    platform = str(payload.get("platform") or "android")
    return apply_kb_error_navigation_rule(
        db,
        project.id,
        regenerate_impacted=regenerate,
        platform=platform,
    )


@router.post("/clarifications")
def post_create_clarification(
    payload: dict[str, Any] = Body(...),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.qa_clarifications import create_clarification

    question = str(payload.get("question") or "").strip()
    if not question:
        raise HTTPException(400, "Question text is required")
    return create_clarification(
        db,
        project.id,
        question=question,
        category=str(payload.get("category") or "business_logic"),
        reason=payload.get("reason"),
        module=payload.get("module"),
        screen_id=int(payload["screen_id"]) if payload.get("screen_id") is not None else None,
        figma_node_id=payload.get("figma_node_id"),
        requirement_ref=payload.get("requirement_ref"),
        priority=str(payload.get("priority") or "medium"),
        assigned_to=payload.get("assigned_to"),
        options=payload.get("options") if isinstance(payload.get("options"), list) else None,
    )


@router.post("/clarifications/{clarification_id}/preview-parse")
def post_preview_clarification_parse(
    clarification_id: int,
    payload: dict[str, Any] = Body(...),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Read-only preview of structured navigation transitions parsed from a written QA answer."""
    from app.services.qa_clarifications import preview_clarification_answer

    answer = str(payload.get("answer") or "").strip()
    meta = payload.get("answer_meta") if isinstance(payload.get("answer_meta"), dict) else None
    try:
        return preview_clarification_answer(
            db, project.id, clarification_id, answer=answer, answer_meta=meta
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/clarifications/{clarification_id}/answer")
def post_answer_clarification(
    clarification_id: int,
    payload: dict[str, Any] = Body(...),
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.qa_clarifications import answer_clarification

    answer = str(payload.get("answer") or "").strip()
    if not answer:
        raise HTTPException(400, "Answer is required")
    try:
        return answer_clarification(
            db,
            project.id,
            clarification_id,
            answer=answer,
            answer_meta=payload.get("answer_meta") if isinstance(payload.get("answer_meta"), dict) else None,
            approve=bool(payload.get("approve", False)),
            actor=user.email,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/clarifications/{clarification_id}/state")
def post_clarification_state(
    clarification_id: int,
    payload: dict[str, Any] = Body(...),
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.qa_clarifications import update_clarification_state

    action = str(payload.get("action") or "").strip().lower()
    if action not in {"approve", "reopen", "assign", "dismiss"}:
        raise HTTPException(400, "action must be one of approve, reopen, assign, dismiss")
    try:
        return update_clarification_state(
            db,
            project.id,
            clarification_id,
            action=action,
            assigned_to=payload.get("assigned_to"),
            priority=payload.get("priority"),
            actor=user.email,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/clarifications/resolve-selected")
def post_resolve_selected_clarifications(
    payload: dict[str, Any] = Body(...),
    project: Project = Depends(current_project),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.qa_clarifications import resolve_selected_clarifications

    ids = [int(x) for x in (payload.get("ids") or [])]
    return resolve_selected_clarifications(db, project.id, ids=ids, actor=user.email)


@router.post("/clarifications/{clarification_id}/regenerate")
def post_regenerate_clarification_impacted(
    clarification_id: int,
    payload: dict[str, Any] = Body(default_factory=dict),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.models import QAClarification
    from app.services.script_generator import generate_scripts
    from app.services.test_generator import generate_test_cases

    row = db.scalar(
        select(QAClarification).where(QAClarification.project_id == project.id, QAClarification.id == clarification_id)
    )
    if not row:
        raise HTTPException(404, "Clarification not found")
    impacted = json.loads(row.impacted_json) if row.impacted_json else {}
    screen_ids = [row.screen_id] if row.screen_id else None
    gen = generate_test_cases(db, project.id, dry_run=False, screen_ids=screen_ids, fix_gaps_only=True)
    case_ids = list(set((impacted.get("case_ids") or []) + (gen.get("inserted_case_ids") or [])))
    platform = str(payload.get("platform") or "android")
    scripts = generate_scripts(db, project_id=project.id, case_ids=case_ids or None, platform=platform) if case_ids else []
    invalidate_dashboard_cache(project.id)
    return {
        "clarification_id": clarification_id,
        "cases_inserted": gen.get("inserted", 0),
        "scripts_regenerated": len(scripts),
        "message": f"Regenerated {gen.get('inserted', 0)} impacted test case(s) and {len(scripts)} Appium script(s).",
    }


@router.get("/clarifications/export")
def export_clarifications(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
):
    from fastapi.responses import Response
    from app.services.qa_clarifications import export_clarifications_csv

    return Response(
        content=export_clarifications_csv(db, project.id),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{project.slug}-qa-clarifications.csv"'},
    )


@router.post("/execution/plan")
def post_build_execution_plan(
    payload: dict[str, Any] = Body(default_factory=dict),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.execution_plan_builder import build_execution_plan

    try:
        return build_execution_plan(
            db,
            project.id,
            platform=str(payload.get("platform") or "android"),
            case_ids=payload.get("case_ids") or None,
            module=payload.get("module") or None,
            reset_strategy=str(payload.get("reset_strategy") or "clean_run_start"),
            preserve_state_authorized=bool(payload.get("preserve_state_authorized", False)),
            persist=bool(payload.get("persist", True)),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/execution/clean-state")
def post_clean_state_prepare(
    payload: dict[str, Any] = Body(default_factory=dict),
    project: Project = Depends(current_project),
) -> dict[str, Any]:
    from app.services.clean_state_lifecycle import prepare_clean_app_state

    try:
        return prepare_clean_app_state(
            platform=str(payload.get("platform") or "android"),
            device_udid=payload.get("device_udid"),
            app_package=payload.get("app_package") or project.app_package,
            bundle_id=payload.get("bundle_id") or project.bundle_id,
            reset_strategy=str(payload.get("reset_strategy") or "clean_run_start"),
            preserve_state_authorized=bool(payload.get("preserve_state_authorized", False)),
            authorize_device=bool(payload.get("authorize_device", False)),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/nav-flows/{flow_key}", response_model=NavFlowOut)
def get_nav_flow_by_key(
    flow_key: str,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> NavFlowOut:
    row = get_nav_flow(db, project.id, flow_key)
    if not row:
        raise HTTPException(404, f"Nav flow {flow_key} not found")
    return NavFlowOut.model_validate(row)


@router.get("/projects/{project_id}/skip-splash")
def get_project_skip_splash(project_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.script_execution_adapter import get_project_skip_splash_verification
    if not db.get(Project, project_id):
        raise HTTPException(404, f"Project {project_id} not found")
    return {"project_id": project_id, "SKIP_SPLASH_VERIFICATION": get_project_skip_splash_verification(db, project_id)}


@router.put("/projects/{project_id}/skip-splash")
def put_project_skip_splash(
    project_id: int,
    payload: dict[str, Any],
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.script_execution_adapter import set_project_skip_splash_verification
    try:
        enabled = bool(payload.get("SKIP_SPLASH_VERIFICATION", payload.get("enabled", False)))
        return set_project_skip_splash_verification(db, project_id, enabled)
    except LookupError as exc:
        raise HTTPException(404, str(exc))


@router.websocket("/ws/execution/{run_id}")
async def execution_ws(websocket: WebSocket, run_id: str) -> None:
    import queue as thread_queue

    await websocket.accept()
    q: thread_queue.Queue = thread_queue.Queue()
    subscribe_logs(run_id, q)
    try:
        initial = get_adapter_progress(run_id) or get_progress(run_id)
        for entry in initial.get("logs", []):
            await websocket.send_text(json.dumps(entry))
        while True:
            try:
                entry = await asyncio.to_thread(q.get, True, 1.0)
                await websocket.send_text(json.dumps(entry))
            except thread_queue.Empty:
                await websocket.send_text(
                    json.dumps({"type": "progress", "data": get_adapter_progress(run_id) or get_progress(run_id)})
                )
    except WebSocketDisconnect:
        return
