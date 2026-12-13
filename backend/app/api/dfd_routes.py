"""DFD & Navigation, AI-assisted QA suggestions and knowledge lifecycle APIs (project-scoped, RBAC)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from sqlalchemy.orm import Session

from app.api.routes import current_project
from app.auth.deps import enforce_route_auth, get_current_user
from app.auth.service import user_can
from app.config import settings
from app.database import get_db
from app.models import Project, QAClarification, User
from app.services.dashboard_cache import invalidate_dashboard_cache
from app.services.dfd_storage import (
    DfdValidationError,
    list_dfd_state,
    max_upload_bytes,
    scoped_version,
    serialize_version,
    store_dfd_upload,
)

router = APIRouter(dependencies=[Depends(enforce_route_auth)])

_TEXT_PREVIEW_TYPES = {"json", "drawio"}


def _version_or_404(db: Session, project: Project, version_id: int):
    try:
        return scoped_version(db, project.id, version_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/dfd")
def get_dfd_state(
    project: Project = Depends(current_project), db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    import json
    from sqlalchemy import select
    from app.models import AppConfig
    from app.services.ai.config_store import module_availability

    cfg_row = db.scalar(
        select(AppConfig).where(AppConfig.project_id == project.id, AppConfig.key == "dfd_figma_source")
    )
    dfd_source = None
    if cfg_row and cfg_row.value:
        try:
            dfd_source = json.loads(cfg_row.value)
        except Exception:
            dfd_source = None
    return {
        **list_dfd_state(db, project.id),
        "dfd_source": dfd_source,
        "ai": module_availability(db, "dfd_analysis"),
        "can_approve": user_can(db, user, "dfd:approve", project_id=project.id),
        "can_suggest": user_can(db, user, "ai:suggest", project_id=project.id),
    }


def _ensure_no_running_pipeline(project_id: int) -> None:
    from app.services.dfd_pipeline import running_job_for

    job = running_job_for(project_id)
    if job:
        raise HTTPException(
            409,
            f"Automatic DFD resolution is running (job {job['job_id']}, stage '{job['stage']}') — "
            "wait for it to finish or cancel it before running this step manually.",
        )


def _run_pipeline(db: Session, project: Project, user: User, version_id: int, *, approve: bool, request_ai: bool,
                  background: bool) -> dict[str, Any]:
    from app.services.dfd_pipeline import run_dfd_pipeline, start_pipeline_job

    kwargs = {
        "actor": user.email, "approve": approve, "request_ai": request_ai,
        "can_approve": user_can(db, user, "dfd:approve", project_id=project.id),
        "can_suggest": user_can(db, user, "ai:suggest", project_id=project.id),
    }
    if approve and not kwargs["can_approve"]:
        raise HTTPException(403, "Approving a DFD as the navigation source requires QA Lead / Administrator (dfd:approve).")
    if background:
        return {"job": start_pipeline_job(project.id, version_id, **kwargs)}
    try:
        res = run_dfd_pipeline(db, project.id, version_id, **kwargs)
    except (ValueError, DfdValidationError) as exc:
        raise HTTPException(400, str(exc)) from exc
    invalidate_dashboard_cache(project.id)
    return {"result": res}


@router.post("/dfd/upload")
async def post_dfd_upload(
    file: UploadFile = File(...),
    document_name: str | None = Form(None),
    approve_as_source: bool = Form(False),
    auto_run: bool = Form(True),
    request_ai: bool = Form(True),
    background: bool = Form(True),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    if approve_as_source and not user_can(db, user, "dfd:approve", project_id=project.id):
        raise HTTPException(403, "Approving a DFD as the navigation source requires QA Lead / Administrator (dfd:approve).")
    data = await file.read(max_upload_bytes() + 1)
    try:
        res = store_dfd_upload(db, project, filename=file.filename or "dfd", data=data, actor=user.email, document_name=document_name)
    except DfdValidationError as exc:
        raise HTTPException(400, str(exc)) from exc
    invalidate_dashboard_cache(project.id)
    v = res["version"]
    msg = (
        f"Unchanged file — version v{v.version_no} reused (SHA-256 match)."
        if res["unchanged"]
        else f"Uploaded {v.filename} as version v{v.version_no}."
    )
    out: dict[str, Any] = {"version": serialize_version(v), "unchanged": res["unchanged"], "message": msg}
    if auto_run:
        out["pipeline"] = _run_pipeline(db, project, user, v.id, approve=approve_as_source, request_ai=request_ai,
                                        background=background)
    return out


@router.get("/dfd/fetch-url/progress")
def get_dfd_fetch_url_progress(
    project: Project = Depends(current_project),
) -> dict[str, Any]:
    """Real-time stage-by-stage progress of the active or most recent DFD URL fetch."""
    from app.services.dfd_figma_fetch import get_dfd_fetch_progress

    return get_dfd_fetch_progress(project.id)


@router.post("/dfd/fetch-url")
def post_dfd_fetch_url(
    payload: dict[str, Any] = Body(...),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Fetch DFD navigation & QA Clarification Node from a Figma file or node URL."""
    from app.services.dfd_figma_fetch import fetch_dfd_from_figma_url

    figma_url = str(payload.get("figma_url") or "").strip()
    document_name = payload.get("document_name")
    approve_as_source = bool(payload.get("approve_as_source", False))
    auto_run = bool(payload.get("auto_run", True))
    request_ai = bool(payload.get("request_ai", True))
    background = bool(payload.get("background", True))

    if approve_as_source and not user_can(db, user, "dfd:approve", project_id=project.id):
        raise HTTPException(
            403,
            "Approving a DFD as the navigation source requires QA Lead / Administrator (dfd:approve).",
        )
    try:
        res = fetch_dfd_from_figma_url(
            db,
            project,
            figma_url=figma_url,
            actor=user.email,
            document_name=str(document_name).strip() if document_name else None,
        )
    except DfdValidationError as exc:
        raise HTTPException(400, str(exc)) from exc
    invalidate_dashboard_cache(project.id)
    v = res["version"]
    qa_info = res["qa_clarification_node"]
    msg = (
        f"Unchanged Figma DFD — version v{v.version_no} reused (SHA-256 match)."
        if res["unchanged"]
        else f"Fetched Figma DFD ({res['edges_found']} edges, {res['screens_found']} screens) as version v{v.version_no}."
    )
    if qa_info.get("extracted"):
        msg += (
            f" QA Clarification / Gaps & Questions: {qa_info['extracted']} item(s) "
            f"({qa_info['created']} new, {qa_info.get('naming_corrections', 0)} naming correction(s), "
            f"{qa_info['updated_from_doc']} resolved, {qa_info['preserved']} preserved)."
        )
    out: dict[str, Any] = {
        "version": serialize_version(v),
        "unchanged": res["unchanged"],
        "file_key": res["file_key"],
        "node_id": res["node_id"],
        "fetched_node_ids": res.get("fetched_node_ids") or [],
        "source_metadata": res.get("source_metadata") or {},
        "diagnostics": res.get("diagnostics") or {},
        "edges_found": res["edges_found"],
        "screens_found": res["screens_found"],
        "qa_clarification_node": qa_info,
        "message": msg,
    }
    if auto_run:
        out["pipeline"] = _run_pipeline(
            db,
            project,
            user,
            v.id,
            approve=approve_as_source,
            request_ai=request_ai,
            background=background,
        )
    return out


@router.post("/dfd/versions/{version_id}/auto-resolve")
def post_dfd_auto_resolve(
    version_id: int,
    payload: dict[str, Any] = Body(default_factory=dict),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Run (or re-run, idempotently) the DFD pipeline; ``approve`` = "Approve & Resolve Questions"."""
    v = _version_or_404(db, project, version_id)
    return _run_pipeline(db, project, user, v.id, approve=bool(payload.get("approve")),
                         request_ai=bool(payload.get("request_ai", True)), background=bool(payload.get("background", True)))


@router.get("/dfd/pipeline/{job_id}")
def get_dfd_pipeline_job(job_id: str, project: Project = Depends(current_project)) -> dict[str, Any]:
    from app.services.dfd_pipeline import get_job

    job = get_job(job_id, project.id)
    if job is None:
        raise HTTPException(404, "Pipeline job not found for this project")
    return job


@router.post("/dfd/pipeline/{job_id}/cancel")
def post_dfd_pipeline_cancel(job_id: str, project: Project = Depends(current_project)) -> dict[str, Any]:
    from app.services.dfd_pipeline import cancel_job

    job = cancel_job(job_id, project.id)
    if job is None:
        raise HTTPException(404, "Pipeline job not found for this project")
    return job


@router.get("/dfd/versions/{version_id}")
def get_dfd_version(
    version_id: int,
    edge_type: str | None = None,
    comparison: str | None = None,
    status: str | None = None,
    screen: str | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.dfd_navigation import version_detail

    v = _version_or_404(db, project, version_id)
    return version_detail(db, v, filters={"edge_type": edge_type, "comparison": comparison, "status": status, "screen": screen})


@router.get("/dfd/versions/{version_id}/file")
def get_dfd_file(version_id: int, project: Project = Depends(current_project), db: Session = Depends(get_db)):
    v = _version_or_404(db, project, version_id)
    path = Path(v.storage_path).resolve()
    root = settings.dfd_dir.resolve()
    if root not in path.parents or not path.is_file():
        raise HTTPException(404, "DFD file not found")
    media = "text/plain; charset=utf-8" if v.file_type in _TEXT_PREVIEW_TYPES else v.mime_type
    return FileResponse(
        path,
        media_type=media,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox",
            "Content-Disposition": f'inline; filename="{path.name}"',
            "Cache-Control": "private, max-age=300",
        },
    )


@router.post("/dfd/versions/{version_id}/analyse")
def post_dfd_analyse(version_id: int, project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Pre-extraction analysis: chosen method, cache hits and whether Cursor AI vision would be needed (no AI call)."""
    from sqlalchemy import select

    from app.models import DfdVersion
    from app.services.dfd_extraction import _kb_record_for_image

    v = _version_or_404(db, project, version_id)
    deterministic = {"json": "deterministic_json", "drawio": "deterministic_drawio", "svg": "deterministic_svg"}
    plan: dict[str, Any] = {"version": serialize_version(v), "requires_ai": False, "cache": None}
    if v.file_type in deterministic:
        plan["method"] = deterministic[v.file_type]
    else:
        cached = db.scalar(
            select(DfdVersion).where(
                DfdVersion.project_id == project.id, DfdVersion.sha256 == v.sha256,
                DfdVersion.id != v.id, DfdVersion.extraction_status == "extracted",
            )
        )
        rec = None if cached else _kb_record_for_image(db, project.id, v.sha256)
        if cached:
            plan.update(method="cached_by_hash", cache={"version_id": cached.id})
        elif rec:
            plan.update(method="approved_knowledge_record", cache={"knowledge_record_id": rec.id})
        else:
            plan.update(method="ai_vision", requires_ai=True)
    from app.services.ai.config_store import module_availability

    plan["ai"] = module_availability(db, "dfd_analysis")
    if plan["requires_ai"] and v.file_type == "pdf":
        plan["ai"]["note"] = "Cursor SDK accepts PNG/JPG images only; upload an image, SVG, draw.io, or JSON DFD."
    plan["message"] = (
        f"Extraction method: {plan['method']}"
        + (" — AI vision required" + ("" if plan["ai"]["available"] else f" but unavailable: {plan['ai']['reason']}") if plan["requires_ai"] else " — zero AI tokens")
    )
    return plan


@router.post("/dfd/versions/{version_id}/extract")
def post_dfd_extract(
    version_id: int,
    force_ai: bool = False,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.dfd_extraction import extract_version
    from app.services.dfd_navigation import map_version_screens

    v = _version_or_404(db, project, version_id)
    _ensure_no_running_pipeline(project.id)
    try:
        res = extract_version(db, v, actor=user.email, force_ai=force_ai)
    except (ValueError, DfdValidationError) as exc:
        raise HTTPException(400, str(exc)) from exc
    if res["status"] == "extracted":
        res["mapping"] = map_version_screens(db, v)
    invalidate_dashboard_cache(project.id)
    return res


@router.post("/dfd/versions/{version_id}/compare")
def post_dfd_compare(version_id: int, project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.dfd_navigation import compare_version, map_version_screens

    v = _version_or_404(db, project, version_id)
    _ensure_no_running_pipeline(project.id)
    if v.extraction_status != "extracted":
        raise HTTPException(400, "Extract navigation before comparing with Figma.")
    map_version_screens(db, v)
    res = compare_version(db, v, create_questions=True)
    invalidate_dashboard_cache(project.id)
    return res


@router.post("/dfd/versions/{version_id}/accept-suggested")
def post_dfd_accept_suggested(
    version_id: int,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.dfd_navigation import accept_suggested_mappings

    v = _version_or_404(db, project, version_id)
    _ensure_no_running_pipeline(project.id)
    n = accept_suggested_mappings(db, v, user.email)
    return {"accepted": n, "message": f"QA accepted {n} exact-name mapping suggestion(s)."}


@router.post("/dfd/mappings/{mapping_id}/confirm")
def post_dfd_confirm_mapping(
    mapping_id: int,
    payload: dict[str, Any] = Body(...),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.dfd_navigation import _screens, confirm_mapping, serialize_mapping

    try:
        row = confirm_mapping(
            db, project.id, mapping_id,
            screen_id=int(payload["screen_id"]) if payload.get("screen_id") not in (None, "") else None,
            actor=user.email, not_a_screen=bool(payload.get("not_a_screen")),
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    invalidate_dashboard_cache(project.id)
    return serialize_mapping(row, _screens(db, project.id))


@router.post("/dfd/versions/{version_id}/approve")
def post_dfd_approve(
    version_id: int,
    payload: dict[str, Any] = Body(default_factory=dict),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.dfd_navigation import approve_version

    v = _version_or_404(db, project, version_id)
    _ensure_no_running_pipeline(project.id)
    try:
        return approve_version(db, v, actor=user.email, accept_suggested=bool(payload.get("accept_suggested")))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/dfd/versions/{version_id}/export")
def get_dfd_export(
    version_id: int,
    format: str = Query("csv", pattern="^(csv|json)$"),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
):
    from app.services.dfd_navigation import export_mapping

    v = _version_or_404(db, project, version_id)
    content, media = export_mapping(db, v, format)
    name = f"{project.slug}-dfd-v{v.version_no}-navigation-mapping.{format}"
    return Response(content=content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/dfd/resolve-questions")
def post_dfd_resolve_questions(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.dfd_navigation import approved_version, reapply_approved_version
    from app.services.navigation_resolver import auto_resolve_clarifications
    from app.services.qa_clarifications import sync_qa_clarifications

    _ensure_no_running_pipeline(project.id)
    sync = sync_qa_clarifications(db, project.id)
    v = approved_version(db, project.id)
    reapply = reapply_approved_version(db, v, actor="system:resolve-questions")["summary"] if v is not None else None
    res = auto_resolve_clarifications(db, project.id)
    invalidate_dashboard_cache(project.id)
    return {**res, "sync": sync, "dfd_reapply": reapply}


@router.get("/dfd/qa-diagnosis")
def get_dfd_qa_diagnosis(project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.dfd_qa_diagnosis import diagnose_open_questions

    return diagnose_open_questions(db, project.id)


@router.post("/dfd/qa-diagnosis/attach")
def post_dfd_qa_diagnosis_attach(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.dfd_qa_diagnosis import diagnose_open_questions

    _ensure_no_running_pipeline(project.id)
    out = diagnose_open_questions(db, project.id, attach=True, actor=user.email)
    invalidate_dashboard_cache(project.id)
    return {k: v for k, v in out.items() if k != "items"}


@router.get("/dfd/metrics")
def get_dfd_metrics(project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.dfd_metrics import build_dfd_navigation_metrics

    return build_dfd_navigation_metrics(db, project.id)


@router.get("/dfd/coverage-audit")
def get_dfd_coverage_audit(
    version_id: int | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.dfd_coverage_audit import audit_dfd_coverage

    return audit_dfd_coverage(db, project.id, version_id=version_id)


@router.post("/dfd/reconcile")
def post_dfd_reconcile(
    dry_run: bool = True,
    platform: str = "android",
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.services.dfd_coverage_audit import reconcile_project_dfd_cases

    res = reconcile_project_dfd_cases(db, project.id, dry_run=dry_run, platform=platform)
    if not dry_run:
        invalidate_dashboard_cache(project.id)
    return res


# ---------------------------------------------------------------------------
# AI-assisted QA suggestions (Cursor only)
# ---------------------------------------------------------------------------


@router.get("/ai/status")
def get_ai_status(project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.ai.config_store import module_availability, public_config
    from app.services.qa_ai_suggestions import ai_usage

    pub = public_config(db)
    return {"provider": "cursor", **pub["cursor"], "usage": ai_usage(db, project.id), "ai": module_availability(db, "qa_suggestions")}


@router.get("/ai/suggestions")
def get_ai_suggestions(
    status: str | None = None, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> dict[str, Any]:
    from app.services.qa_ai_suggestions import list_suggestions

    return list_suggestions(db, project.id, status=status)


@router.post("/ai/suggestions/generate")
def post_ai_suggestions_generate(
    payload: dict[str, Any] = Body(default_factory=dict),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.qa_ai_suggestions import generate_suggestions

    ids = [int(x) for x in payload.get("clarification_ids") or []] or None
    res = generate_suggestions(db, project.id, clarification_ids=ids, actor=user.email)
    invalidate_dashboard_cache(project.id)
    return res


@router.post("/ai/suggestions/{suggestion_id}/decide")
def post_ai_suggestion_decide(
    suggestion_id: int,
    payload: dict[str, Any] = Body(...),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.qa_ai_suggestions import decide_suggestion

    try:
        res = decide_suggestion(
            db, project.id, suggestion_id,
            action=str(payload.get("action") or ""),
            answer=payload.get("answer"),
            screen_id=int(payload["screen_id"]) if payload.get("screen_id") not in (None, "") else None,
            actor=user.email,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    invalidate_dashboard_cache(project.id)
    return res


# ---------------------------------------------------------------------------
# Knowledge lifecycle
# ---------------------------------------------------------------------------


@router.post("/clarifications/{clarification_id}/save-knowledge")
def post_save_clarification_knowledge(
    clarification_id: int,
    payload: dict[str, Any] = Body(default_factory=dict),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from app.services.kb_lifecycle import kb_category_for, save_answer_as_knowledge

    scope = str(payload.get("scope") or "project")
    if scope == "global" and not user_can(db, user, "knowledge:global_write", project_id=project.id):
        raise HTTPException(403, "Saving a global knowledge rule requires an authorized approver (QA Lead or Administrator).")
    row = db.get(QAClarification, clarification_id)
    if row is None or row.project_id != project.id:
        raise HTTPException(404, "Clarification not found")
    try:
        rec = save_answer_as_knowledge(db, row, scope=scope, actor=user.email, kb_category=payload.get("kb_category"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"knowledge_id": rec.id, "scope": rec.scope, "kb_category": kb_category_for(rec), "version": rec.version,
            "message": f"Saved to {'global' if rec.project_id is None else 'project'} knowledge base (v{rec.version})."}


@router.get("/knowledge/categories")
def get_knowledge_categories(project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.kb_lifecycle import list_kb_categories

    return list_kb_categories(db, project.id)


@router.post("/knowledge/revalidation/check")
def post_knowledge_revalidation(project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.kb_lifecycle import detect_outdated_answers

    res = detect_outdated_answers(db, project.id)
    invalidate_dashboard_cache(project.id)
    return res
