"""Figma export reference documents API (project-scoped, RBAC via enforce_route_auth)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.routes import current_project
from app.auth.deps import enforce_route_auth, get_current_user
from app.database import get_db
from app.models import Project, User
from app.services import atp_reference
from app.services.dashboard_cache import invalidate_dashboard_cache
from app.services.figma_reference_docs import (
    ReferenceDocError,
    apply_reference_docs,
    build_reference_report,
    list_reference_docs,
    max_upload_bytes,
    parse_in_background,
    scoped_record,
    serialize_record,
    store_reference_upload,
    stored_file,
)

router = APIRouter(dependencies=[Depends(enforce_route_auth)])


@router.get("/reference-docs")
def get_reference_docs(project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    items = list_reference_docs(db, project.id)
    return {"items": items, "total": len(items), "max_upload_mb": max_upload_bytes() // (1024 * 1024)}


@router.post("/reference-docs/upload")
async def post_reference_doc_upload(
    file: UploadFile = File(...),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    data = await file.read(max_upload_bytes() + 1)
    try:
        res = store_reference_upload(db, project, filename=file.filename or "reference", data=data, actor=user.email)
    except ReferenceDocError as exc:
        raise HTTPException(400, str(exc)) from exc
    rec = res["record"]
    if res["status"] == "stored" and serialize_record(rec)["parse_status"] == "pending":
        parse_in_background(project.id, rec.id)
    invalidate_dashboard_cache(project.id)
    return {"status": res["status"], "message": res["message"], "document": serialize_record(rec)}


@router.get("/reference-docs/report")
def get_reference_report(project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    rep = build_reference_report(db, project.id)
    rep.pop("mapping", None)
    return rep


@router.post("/reference-docs/apply")
def post_reference_apply(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    return apply_reference_docs(db, project.id, actor=user.email)


@router.get("/reference-docs/{record_id}")
def get_reference_doc(record_id: int, project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return serialize_record(scoped_record(db, project.id, record_id), include_parsed=True)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/atp-sheets")
def get_atp_sheets(project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    items = [atp_reference.serialize_record(r) for r in atp_reference.atp_records(db, project.id)]
    return {"items": items, "total": len(items), "max_upload_mb": atp_reference.max_upload_bytes() // (1024 * 1024)}


@router.post("/atp-sheets/upload")
async def post_atp_sheet_upload(
    file: UploadFile = File(...),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    data = await file.read(atp_reference.max_upload_bytes() + 1)
    try:
        res = atp_reference.store_atp_workbook(db, project.id, file.filename or "atp.xlsx", data, uploaded_by=user.email)
    except atp_reference.AtpError as exc:
        raise HTTPException(400, str(exc)) from exc
    invalidate_dashboard_cache(project.id)
    return res


@router.get("/atp-sheets/{record_id}")
def get_atp_sheet(record_id: int, project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    rec = next((r for r in atp_reference.atp_records(db, project.id) if r.id == record_id), None)
    if rec is None:
        raise HTTPException(404, "ATP workbook not found")
    return atp_reference.serialize_record(rec, with_cases=True)


@router.get("/reference-docs/{record_id}/file")
def get_reference_doc_file(record_id: int, project: Project = Depends(current_project), db: Session = Depends(get_db)):
    try:
        path, mime, filename = stored_file(scoped_record(db, project.id, record_id))
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return FileResponse(path, media_type=mime, filename=filename, content_disposition_type="attachment")
