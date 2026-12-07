from __future__ import annotations

import asyncio
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import DATA_DIR, settings
from app.database import get_db
from app.models import (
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
)
from app.schemas import (
    ClearModuleDataRequest,
    DashboardStats,
    DeviceInfo,
    ElementCheckOut,
    ElementOut,
    ExecutionOut,
    ExecutionResultOut,
    ExecutionRetryRequest,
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
    ScreenOut,
    ScreenPreviewOut,
    ScriptAdapterStartRequest,
    ScriptGenerateRequest,
    ScriptOut,
    ScriptUpdateRequest,
    TestCaseApproveRequest,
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
    token_status,
    update_project_figma_config,
)
from app.services.worker_registry import list_workers
from app.services.figma_ingest import (
    GlobalLegacySourceRequired,
    create_figma_version,
    ingest_figma_export,
    list_figma_versions,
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
    generate_scripts,
    read_script_content,
    update_script_content,
)
from app.services.script_execution_adapter import (
    get_adapter_progress,
    list_project_app_builds,
    retry_failed_execution,
    save_project_app_build,
    start_script_adapter_execution,
)
from app.services.test_case_export import MASTER_SPEC_EXCEL_COLUMNS, write_test_cases_workbook
from app.services.test_generator import approve_test_cases, generate_test_cases
from app.automation.session import SessionRequest, session_manager
from app.auth.deps import enforce_route_auth, get_current_user
from app.auth.service import accessible_project_ids, is_platform_admin, user_can
from app.models import User
from app.services.project_data_clear import (
    MODULE_DESCRIPTIONS,
    UnknownModule,
    clear_module_data,
    find_active_job,
    preview_module_clear,
)

router = APIRouter(dependencies=[Depends(enforce_route_auth)])


def current_project(
    project_id: int | None = Query(None, description="Project scope; defaults to the active project"),
    db: Session = Depends(get_db),
) -> Project:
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


def _scoped_script(db: Session, project: Project, script_id: int) -> GeneratedScript:
    row = db.get(GeneratedScript, script_id)
    if not row or row.project_id != project.id:
        raise HTTPException(404, "Script not found")
    return row


def _script_out(db: Session, row: GeneratedScript, *, content: str | None = None) -> ScriptOut:
    item = ScriptOut.model_validate(row)
    item.readiness_status = compute_script_readiness(db, row).value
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
    """Delete one module's non-Figma data for a single project (Figma source data is always kept)."""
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
    return script_validation_report(db, project.id, platform=platform)


@router.get("/reports/scripts/download")
def download_script_report(
    platform: str | None = None, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> FileResponse:
    report = script_validation_report(db, project.id, platform=platform)
    rows = [
        [i["script_id"], i["case_id"], i["platform"], i["syntax_valid"], i["readiness_status"], " | ".join(i["issues"])]
        for i in report["items"]
    ]
    out = write_csv(
        DATA_DIR / "artifacts" / f"script_validation_p{project.id}.csv",
        ["script_id", "case_id", "platform", "syntax_valid", "readiness_status", "issues"],
        rows,
    )
    return FileResponse(out, filename=f"{project.slug}-script-validation.csv")


@router.get("/test-cases", response_model=dict[str, Any])
def list_test_cases(
    q: str | None = None,
    module: str | None = None,
    status: str | None = None,
    platform: str = "android",
    test_type: str | None = None,
    priority: str | None = None,
    has_script: bool | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    query = select(TestCase).where(TestCase.project_id == project.id)
    if q:
        like = f"%{q}%"
        query = query.where(
            or_(
                TestCase.case_id.ilike(like),
                TestCase.title.ilike(like),
                TestCase.module.ilike(like),
                TestCase.scenario.ilike(like),
            )
        )
    if module:
        query = query.where(TestCase.module == module)
    if test_type:
        query = query.where(TestCase.test_type == test_type)
    if priority:
        query = query.where(TestCase.priority == priority)
    if has_script is not None:
        query = query.where(TestCase.has_script.is_(has_script))
    if status:
        col = TestCase.android_status if platform == "android" else TestCase.ios_status
        query = query.where(col == status)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = list(
        db.scalars(
            query.order_by(TestCase.dfd_order, TestCase.serial_no, TestCase.case_id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    modules = [
        m
        for m in db.scalars(
            select(TestCase.module)
            .where(TestCase.project_id == project.id)
            .distinct()
            .order_by(TestCase.module)
        ).all()
        if m
    ]
    return {
        "project_id": project.id,
        "project_name": project.name,
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [TestCaseOut.model_validate(r) for r in rows],
        "modules": modules,
    }


@router.get("/test-cases/export/excel")
def export_test_cases_excel(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> FileResponse:
    """Download suite as Master Spec section 10 (19 columns)."""
    out = DATA_DIR / "artifacts" / f"test_cases_p{project.id}.xlsx"
    write_test_cases_workbook(db, project.id, out)
    return FileResponse(out, filename=out.name)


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
    result = generate_test_cases(
        db,
        project.id,
        dry_run=body.dry_run,
        screen_ids=body.screen_ids or None,
        limit=body.limit,
        categories=body.categories or None,
        fix_gaps_only=body.fix_gaps_only,
    )
    if not body.dry_run:
        invalidate_dashboard_cache(project.id)
    return result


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
            status=payload.status,
            user_email=user.email,
            admin_override_nav_path=payload.admin_override_nav_path,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    invalidate_dashboard_cache(project.id)
    return result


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


@router.get("/test-cases/{case_id}", response_model=TestCaseOut)
def get_test_case(
    case_id: str, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> TestCase:
    return _scoped_case(db, project, case_id)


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
    q: str | None = None,
    page: int = 1,
    page_size: int = 100,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    query = select(Locator).where(Locator.project_id == project.id)
    if platform:
        query = query.where(Locator.platform == platform)
    if case_id:
        query = query.where(Locator.case_id == case_id)
    if status:
        query = query.where(Locator.verification_status == status)
    if q:
        like = f"%{q}%"
        query = query.where(or_(Locator.element_key.ilike(like), Locator.value.ilike(like), Locator.case_id.ilike(like)))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = list(
        db.scalars(query.order_by(Locator.case_id, Locator.element_key).offset((page - 1) * page_size).limit(page_size)).all()
    )
    coverage = build_locator_coverage(db, project.id, platform=platform or "android")
    tiers = summarize_locator_tiers(db, project.id, platform=platform)
    screens_by_id = {
        s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project.id)).all()
    }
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
        "items": items_out,
        "coverage": coverage,
        "tier_summary": tiers,
    }


@router.post("/locators/sync-figma")
def post_sync_figma_locators(
    payload: dict[str, Any] = Body(default_factory=dict),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Fetch/refresh authoritative locators strictly from Figma Screens & Elements with change tracking."""
    from app.services.figma_locator_sync import sync_locators_strict_from_figma

    platform = str(payload.get("platform") or "android")
    return sync_locators_strict_from_figma(db, project.id, platform=platform)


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
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Bulk verify locators (defaults to non-invasive dry_run=true unless authorize_device=true)."""
    try:
        result = bulk_verify_locators(
            db,
            project.id,
            locator_ids=payload.locator_ids or None,
            platform=payload.platform,
            device_udid=payload.device_udid,
            appium_url=payload.appium_url,
            app_package=payload.app_package,
            app_activity=payload.app_activity,
            bundle_id=payload.bundle_id,
            dry_run=payload.dry_run,
            authorize_device=payload.authorize_device,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not result.get("dry_run"):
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
        invalidate_dashboard_cache(project.id)
    return {"inserted": inserted, "skipped_existing": skipped, "errors": errors}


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
    invalidate_dashboard_cache(project.id)
    return row


@router.delete("/locators/{locator_id}")
def delete_locator(
    locator_id: int, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> dict[str, str]:
    row = _scoped_locator(db, project, locator_id)
    db.delete(row)
    db.commit()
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
) -> dict[str, Any]:
    """Capture live Appium UI hierarchy + screenshot. Requires explicit authorize_device=True."""
    _ = project
    if not payload.device_udid and payload.platform == "android":
        devices = list_android_devices(app_package=payload.app_package)
        connected = [d for d in devices if d.status == "connected"]
        if not connected:
            raise HTTPException(400, "No connected Android device detected via ADB.")
        udid = connected[0].udid
        device_label = f"{connected[0].name or udid} ({udid})"
    else:
        udid = payload.device_udid or "configured-host"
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
        appium_url=payload.appium_url
        or (settings.default_appium_url if payload.platform == "android" else settings.ios_appium_url),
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
    req = SessionRequest(
        platform=payload.platform,
        appium_url=payload.appium_url or settings.default_appium_url,
        udid=udid or "unknown",
        app_package=payload.app_package,
        app_activity=payload.app_activity,
        bundle_id=payload.bundle_id,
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

    try:
        with session_manager.session(req) as driver:
            found = driver.find_elements(by, row.value)
            match_count = len(found)
            visible = bool(match_count == 1 and found[0].is_displayed())
            observed_text = None
            if match_count == 1:
                observed_text = (
                    found[0].text
                    or found[0].get_attribute("content-desc")
                    or found[0].get_attribute("label")
                    or None
                )
            res = record_runtime_verification_result(
                db,
                locator=row,
                match_count=match_count,
                visible=visible,
                observed_text=observed_text,
                device_udid=req.udid,
            )
            return {"ok": res["status"] == "verified", **res}
    except Exception as exc:  # noqa: BLE001
        res = record_runtime_verification_result(
            db,
            locator=row,
            match_count=0,
            visible=False,
            device_udid=req.udid,
            error_detail=str(exc)[:500],
        )
        return {"ok": False, **res, "error": str(exc)}


@router.post("/scripts/generate", response_model=list[ScriptOut])
def generate(
    payload: ScriptGenerateRequest,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> list[ScriptOut]:
    scripts = generate_scripts(
        db,
        project_id=project.id,
        case_ids=payload.case_ids,
        module=payload.module,
        platform=payload.platform,
        bulk_all=payload.bulk_all,
        use_page_object_layout=payload.use_page_object_layout,
    )
    invalidate_dashboard_cache(project.id)
    return [_script_out(db, s, content=read_script_content(s)) for s in scripts]


@router.get("/scripts", response_model=list[ScriptOut])
def list_scripts(
    case_id: str | None = None,
    platform: str | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> list[ScriptOut]:
    query = select(GeneratedScript).where(GeneratedScript.project_id == project.id)
    if case_id:
        query = query.where(GeneratedScript.case_id == case_id)
    if platform:
        query = query.where(GeneratedScript.platform == platform)
    rows = list(db.scalars(query.order_by(GeneratedScript.updated_at.desc())).all())
    result = []
    for row in rows:
        try:
            content = read_script_content(row)
        except Exception:
            content = None
        result.append(_script_out(db, row, content=content))
    return result


def _parse_ids(raw: str | None) -> list[int]:
    return [int(x) for x in (raw or "").split(",") if x.strip().isdigit()]


@router.get("/scripts/validation")
def scripts_validation(
    platform: str | None = None,
    ids: str | None = Query(None, description="Comma-separated script ids"),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Static validation only (syntax + locator readiness). No device execution."""
    return script_validation_report(db, project.id, platform=platform, script_ids=_parse_ids(ids) or None)


@router.get("/scripts/export/zip")
def scripts_zip(
    platform: str | None = None,
    ids: str | None = Query(None, description="Comma-separated script ids; omit for all"),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> FileResponse:
    query = select(GeneratedScript).where(GeneratedScript.project_id == project.id)
    if platform:
        query = query.where(GeneratedScript.platform == platform)
    id_list = _parse_ids(ids)
    if id_list:
        query = query.where(GeneratedScript.id.in_(id_list))
    rows = list(db.scalars(query).all())
    out, added = write_scripts_zip(rows, DATA_DIR / "artifacts" / f"scripts_p{project.id}.zip")
    if not added:
        raise HTTPException(404, "No script files found for export")
    return FileResponse(out, filename=f"{project.slug}-scripts.zip", media_type="application/zip")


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
def devices(platform: str = "android", app_package: str | None = None, appium_url: str | None = None) -> list[DeviceInfo]:
    if platform == "android":
        return list_android_devices(app_package=app_package)
    return list_ios_devices_via_host(appium_url=appium_url)


@router.get("/devices/connectivity")
def devices_connectivity(
    platform: str = "android",
    appium_url: str | None = None,
    app_package: str | None = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.unified_connectivity import get_unified_connectivity

    return get_unified_connectivity(
        db,
        platform=platform,
        appium_url=appium_url,
        app_package=app_package,
    )


@router.get("/devices/{udid}/packages")
def device_packages(udid: str) -> dict[str, Any]:
    return {"udid": udid, "packages": parse_installed_packages(udid)}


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
    if case_ids:
        for cid in case_ids:
            has_loc = db.scalar(
                select(Locator.id).where(
                    Locator.project_id == project.id,
                    Locator.case_id == cid,
                    Locator.platform == payload.platform,
                    Locator.verification_status.in_(("verified", "mapped", "imported")),
                )
            )
            if not has_loc:
                tc = db.scalar(
                    select(TestCase).where(TestCase.project_id == project.id, TestCase.case_id == cid)
                )
                if tc and tc.screen_id:
                    has_loc = db.scalar(
                        select(Locator.id).where(
                            Locator.project_id == project.id,
                            Locator.screen_id == tc.screen_id,
                            Locator.platform == payload.platform,
                            Locator.verification_status.in_(("verified", "mapped", "imported")),
                        )
                    )
            if not has_loc:
                locator_ready = False
                break
    return preflight(
        platform=payload.platform,
        device_udid=payload.device_udid,
        appium_url=payload.appium_url,
        app_package=_default_app_package(payload, project),
        bundle_id=payload.bundle_id or (project.bundle_id if payload.platform == "ios" else None),
        case_ids=case_ids,
        locator_ready=locator_ready,
    )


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
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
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
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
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
) -> dict[str, Any]:
    content = await file.read()
    try:
        saved = save_project_app_build(project.slug, file.filename or "app.apk", content)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"project_id": project.id, **saved}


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
        dfd = tc.dfd_order if tc and tc.dfd_order is not None else 10**9
        serial = tc.serial_no if tc and tc.serial_no is not None else 10**9
        module = (tc.module or "") if tc else ""
        return (dfd, module, serial, r.case_id)

    results = sorted(results, key=_result_sort_key)
    return {
        "execution": ExecutionOut.model_validate(execution),
        "results": [ExecutionResultOut.model_validate(r) for r in results],
        "progress": get_progress(run_id),
    }


@router.post("/execution/{run_id}/cancel", response_model=ExecutionOut)
def cancel_execution(
    run_id: str, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> Execution:
    _scoped_execution(db, project, run_id)
    execution = request_cancel(db, run_id)
    if not execution:
        raise HTTPException(404, "Execution not found")
    return execution


@router.get("/execution/{run_id}/report/{kind}")
def download_report(
    run_id: str, kind: str, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> FileResponse:
    execution = _scoped_execution(db, project, run_id)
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


def _figma_config_out(project: Project, status: dict) -> FigmaConfigOut:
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
    )


@router.get("/figma/config", response_model=FigmaConfigOut)
def get_figma_config(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> FigmaConfigOut:
    status = token_status(db, project.id)
    return _figma_config_out(project, status)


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
    update_project_figma_config(
        db,
        project,
        figma_file_url=payload.figma_file_url,
        figma_file_key=payload.figma_file_key,
        figma_access_token=payload.figma_access_token,
        clear_token=payload.clear_token,
    )
    # Never echo token. Re-read status only.
    status = token_status(db, project.id)
    return _figma_config_out(project, status)


@router.post("/figma/fetch")
def post_figma_fetch(
    payload: FigmaFetchRequest | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    body = payload or FigmaFetchRequest()
    result = fetch_figma_file(
        db,
        project,
        file_key=body.file_key,
        file_url=body.file_url,
        persist_config=body.persist_config,
        force_live_fetch=body.force_live_fetch,
    )
    if not result.get("ok"):
        # Soft response — still 200 with clear mode so UI can fall back to ingest.
        return result

    if body.ingest_after_fetch and result.get("export_path"):
        try:
            ingest = ingest_figma_export(
                db,
                project.id,
                project_slug=project.slug,
                path=result["export_path"],
                seed_nav_flows=body.seed_nav_flows,
            )
            result["ingest"] = {
                "screens_upserted": ingest.get("screens_upserted"),
                "elements_upserted": ingest.get("elements_upserted"),
                "figma_version_id": ingest.get("figma_version_id"),
                "nav_flows": ingest.get("nav_flows"),
                "message": ingest.get("message"),
            }
            result["message"] = f"{result['message']} · {ingest.get('message')}"
        except (FileNotFoundError, ValueError) as exc:
            result["ingest_error"] = str(exc)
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
) -> dict[str, Any]:
    stmt = select(Screen).where(Screen.project_id == project.id)
    if figma_version_id is not None:
        stmt = stmt.where(Screen.figma_version_id == figma_version_id)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Screen.name.ilike(like), Screen.screen_code.ilike(like), Screen.figma_node_id.ilike(like)))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(Screen.screen_code).offset(offset).limit(limit)).all()
    items: list[ScreenOut] = []
    for row in rows:
        out = ScreenOut.model_validate(row)
        out.element_count = (
            db.scalar(
                select(func.count())
                .select_from(Element)
                .where(Element.project_id == project.id, Element.screen_id == row.id)
            )
            or 0
        )
        out.locator_count = (
            db.scalar(
                select(func.count())
                .select_from(Locator)
                .where(Locator.project_id == project.id, Locator.screen_id == row.id)
            )
            or 0
        )
        items.append(out)
    return {"total": total, "items": items}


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
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.qa_clarifications import list_clarifications

    return list_clarifications(
        db, project.id, status=status, category=category, priority=priority, q=q,
        resolution_source=resolution_source, screen_id=screen_id, module=module,
    )


@router.post("/clarifications/sync")
def post_sync_clarifications(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.qa_clarifications import sync_qa_clarifications

    return sync_qa_clarifications(db, project.id)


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


@router.post("/clarifications/{clarification_id}/answer")
def post_answer_clarification(
    clarification_id: int,
    payload: dict[str, Any] = Body(...),
    project: Project = Depends(current_project),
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
            actor=str(payload.get("actor") or "qa"),
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/clarifications/{clarification_id}/state")
def post_clarification_state(
    clarification_id: int,
    payload: dict[str, Any] = Body(...),
    project: Project = Depends(current_project),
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
            actor=str(payload.get("actor") or "qa"),
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/clarifications/resolve-selected")
def post_resolve_selected_clarifications(
    payload: dict[str, Any] = Body(...),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.qa_clarifications import resolve_selected_clarifications

    ids = [int(x) for x in (payload.get("ids") or [])]
    return resolve_selected_clarifications(db, project.id, ids=ids)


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


@router.get("/execution/plans")
def get_execution_plans(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.execution_plan_builder import list_execution_plans

    items = list_execution_plans(db, project.id)
    return {"project_id": project.id, "total": len(items), "items": items}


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


@router.websocket("/ws/execution/{run_id}")
async def execution_ws(websocket: WebSocket, run_id: str) -> None:
    import queue as thread_queue

    await websocket.accept()
    q: thread_queue.Queue = thread_queue.Queue()
    subscribe_logs(run_id, q)
    try:
        for entry in get_progress(run_id).get("logs", []):
            await websocket.send_text(json.dumps(entry))
        while True:
            try:
                entry = await asyncio.to_thread(q.get, True, 1.0)
                await websocket.send_text(json.dumps(entry))
            except thread_queue.Empty:
                await websocket.send_text(json.dumps({"type": "progress", "data": get_progress(run_id)}))
    except WebSocketDisconnect:
        return
