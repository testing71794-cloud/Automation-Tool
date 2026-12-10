"""Device-captured locator APIs (project-scoped, RBAC). Captures stay draft until QA approval."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import urllib.error
import urllib.request
from typing import Any

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes import current_project
from app.auth.deps import enforce_route_auth, get_current_user
from app.auth.service import user_can
from app.config import settings
from app.database import get_db
from app.models import DeviceCapture, Project, User
from app.services.dashboard_cache import invalidate_dashboard_cache
from app.services.device_capture import (
    MAX_XML_BYTES,
    CaptureValidationError,
    decide_capture,
    ingest_capture,
    scoped_capture,
    serialize_capture,
)

router = APIRouter(dependencies=[Depends(enforce_route_auth)])

_MAX_SCREENSHOT_BYTES = 10 * 1024 * 1024


def _appium_get(url: str, timeout: float) -> tuple[int, Any]:
    """Read-only GET against the local Appium server; returns (status, value)."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 (configured local Appium URL)
            return resp.status, json.loads(resp.read().decode("utf-8")).get("value")
    except urllib.error.HTTPError as exc:
        return exc.code, None


def _capture_dir(project: Project):
    d = settings.backups_dir.parent / "device_captures" / (project.slug or f"project-{project.id}") / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


@router.get("/device-captures")
def list_device_captures(
    review_status: str | None = None,
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    q = select(DeviceCapture).where(DeviceCapture.project_id == project.id)
    if review_status:
        q = q.where(DeviceCapture.review_status == review_status)
    rows = list(db.scalars(q.order_by(DeviceCapture.id)).all())
    return {
        "project_id": project.id,
        "total": len(rows),
        "can_approve": user_can(db, user, "locators:approve", project_id=project.id),
        "items": [serialize_capture(r) for r in rows],
    }


@router.get("/device-captures/appium-sessions")
def list_appium_sessions(project: Project = Depends(current_project)) -> dict[str, Any]:
    """Read-only list of sessions on the local Appium server (e.g. an Appium Inspector session)."""
    _ = project
    base = settings.default_appium_url.rstrip("/")
    for path in ("/appium/sessions", "/sessions"):
        try:
            status, data = _appium_get(base + path, 5)
            if status < 400 and isinstance(data, list):
                return {"appium_url": base, "sessions": [
                    {"id": s.get("id"), "app_package": (s.get("capabilities") or {}).get("appPackage"),
                     "udid": (s.get("capabilities") or {}).get("udid") or (s.get("capabilities") or {}).get("deviceName")}
                    for s in data]}
        except (OSError, ValueError):
            continue
    raise HTTPException(502, f"Appium server at {base} is not reachable or does not list sessions.")


@router.get("/device-captures/{capture_id}")
def get_device_capture(
    capture_id: int, project: Project = Depends(current_project), db: Session = Depends(get_db)
) -> dict[str, Any]:
    try:
        cap = scoped_capture(db, project.id, capture_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return serialize_capture(cap, with_elements=True, db=db)


@router.post("/device-captures/{capture_id}/decide")
def decide_device_capture(
    capture_id: int,
    payload: dict[str, Any] = Body(...),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    action = str(payload.get("action") or "")
    if action in {"approve", "reject"} and not user_can(db, user, "locators:approve", project_id=project.id):
        raise HTTPException(403, "Approving/rejecting device-captured locators requires QA Lead / Administrator (locators:approve).")
    screen_id = payload.get("screen_id")
    try:
        res = decide_capture(db, project.id, capture_id, action=action, actor=user.email,
                             screen_id=int(screen_id) if screen_id not in (None, "") else None,
                             note=payload.get("note"))
    except LookupError as exc:
        db.rollback()
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    db.commit()
    invalidate_dashboard_cache(project.id)
    return res


def _store_and_ingest(db: Session, project: Project, *, xml: bytes, png: bytes | None, method: str,
                      activity: str | None, window_package: str | None, device_serial: str | None,
                      app_version: str | None) -> DeviceCapture:
    from app.services.device_capture import parse_page_source
    parse_page_source(xml)  # validate before writing any user-supplied bytes
    if png and (len(png) > _MAX_SCREENSHOT_BYTES or not png.startswith(b"\\x89PNG\\r\\n\\x1a\\n")):
        raise CaptureValidationError("Screenshot must be a PNG under 10 MB.")
    digest = hashlib.sha256(xml).hexdigest()
    d = _capture_dir(project)
    xml_path = d / f"{method}-{digest[:16]}.xml"
    xml_path.write_bytes(xml)
    png_path = None
    if png:
        png_path = d / f"{method}-{digest[:16]}.png"
        png_path.write_bytes(png)
    return ingest_capture(
        db, project.id, xml=xml, capture_key=f"{method}:{digest[:12]}",
        app_package=project.app_package or window_package or "", capture_method=method,
        window_package=window_package, activity=activity, app_version=app_version, device_serial=device_serial,
        page_source_path=str(xml_path), screenshot_path=str(png_path) if png_path else None,
        screenshot_sha256=hashlib.sha256(png).hexdigest() if png else None,
    )


@router.post("/device-captures/upload")
async def upload_inspector_source(
    source: UploadFile = File(...),
    screenshot: UploadFile | None = File(None),
    activity: str | None = Form(None),
    device_serial: str | None = Form(None),
    app_version: str | None = Form(None),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Upload page source XML saved from Appium Inspector (+ optional PNG screenshot)."""
    xml = await source.read(MAX_XML_BYTES + 1)
    png = await screenshot.read(_MAX_SCREENSHOT_BYTES + 1) if screenshot else None
    if png is not None and (len(png) > _MAX_SCREENSHOT_BYTES or not png.startswith(b"\x89PNG\r\n\x1a\n")):
        raise HTTPException(400, "Screenshot must be a PNG under 10 MB.")
    try:
        cap = _store_and_ingest(db, project, xml=xml, png=png, method="appium_inspector", activity=activity,
                                window_package=None, device_serial=device_serial, app_version=app_version)
    except CaptureValidationError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    db.commit()
    return serialize_capture(cap)


@router.post("/device-captures/capture-session")
def capture_from_existing_session(
    payload: dict[str, Any] = Body(...),
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """'Capture current screen' from an EXISTING Appium session (e.g. Inspector). Read-only: no new session, no actions."""
    session_id = str(payload.get("session_id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session_id):
        raise HTTPException(400, "session_id is required")
    base = settings.default_appium_url.rstrip("/") + f"/session/{session_id}"

    def _get(path: str) -> Any:
        status, value = _appium_get(base + path, 60)
        if status >= 400:
            raise HTTPException(502, f"Appium GET {path} failed ({status}).")
        return value

    try:
        xml = str(_get("/source")).encode("utf-8")
        png = base64.b64decode(_get("/screenshot") or "")
        activity = _get("/appium/device/current_activity")
        window_package = _get("/appium/device/current_package")
    except (OSError, ValueError) as exc:
        raise HTTPException(502, f"Appium server not reachable: {exc}") from exc
    try:
        cap = _store_and_ingest(db, project, xml=xml, png=png or None,
                                method=str(payload.get("capture_method") or "appium_inspector"),
                                activity=activity, window_package=window_package,
                                device_serial=payload.get("device_serial"), app_version=payload.get("app_version"))
    except CaptureValidationError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    db.commit()
    return serialize_capture(cap)
