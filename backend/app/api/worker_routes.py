from __future__ import annotations

import secrets

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.service import user_can
from app.config import settings
from app.database import get_db
from app.models import User
from app.schemas import (
    WorkerDeviceReserveRequest,
    WorkerDeviceReserveOut,
    WorkerHeartbeatRequest,
    WorkerListOut,
    WorkerRegisterRequest,
    WorkerRegisterOut,
)
from app.services.worker_registry import (
    authenticate_worker,
    list_workers,
    register_worker,
    release_device,
    reserve_device,
    worker_heartbeat,
)


router = APIRouter(prefix="/workers", tags=["workers"])


def _bearer_token(authorization: str | None = Header(default=None)) -> str | None:
    if not authorization:
        return None
    prefix = "Bearer "
    if not authorization.startswith(prefix):
        raise HTTPException(401, "Authorization must be Bearer token")
    return authorization[len(prefix) :].strip()


def _allow_worker_registration(
    request: Request,
    db: Session = Depends(get_db),
    registration_secret: str | None = Header(default=None, alias="X-Worker-Registration-Secret"),
) -> User | None:
    configured = settings.worker_registration_secret
    if configured and registration_secret and secrets.compare_digest(configured, registration_secret):
        return None
    try:
        user = get_current_user(request, db)
    except HTTPException:
        raise HTTPException(401, "Authentication or valid worker registration secret required") from None
    if not user_can(db, user, "workers:register", project_id=None):
        raise HTTPException(403, "Insufficient permissions to register workers")
    return user


def _worker_dep(
    worker_id: str,
    token: str | None = Depends(_bearer_token),
    db: Session = Depends(get_db),
):
    return authenticate_worker(db, worker_id, token)


def _worker_from_bearer(
    token: str | None = Depends(_bearer_token),
    db: Session = Depends(get_db),
):
    if not token or "." not in token:
        raise HTTPException(401, "Worker bearer token required")
    worker_id = token.split(".", 1)[0]
    return authenticate_worker(db, worker_id, token)


@router.post("/register", response_model=WorkerRegisterOut)
def workers_register(
    payload: WorkerRegisterRequest,
    db: Session = Depends(get_db),
    user: User | None = Depends(_allow_worker_registration),
) -> WorkerRegisterOut:
    owner_id = payload.owner_user_id if payload.owner_user_id is not None else (user.id if user else None)
    row, token = register_worker(
        db,
        display_name=payload.display_name,
        owner_user_id=owner_id,
        project_ids=payload.project_ids,
        capabilities=payload.capabilities,
        devices=[d.model_dump() for d in payload.devices],
        worker_id=payload.worker_id,
    )
    return WorkerRegisterOut(worker_id=row.id, auth_token=token, display_name=row.display_name)


@router.post("/{worker_id}/heartbeat")
def workers_heartbeat(
    worker_id: str,
    payload: WorkerHeartbeatRequest,
    db: Session = Depends(get_db),
    worker=Depends(_worker_dep),
) -> dict[str, str]:
    if worker.id != worker_id:
        raise HTTPException(403, "Worker id mismatch")
    worker_heartbeat(
        db,
        worker,
        status=payload.status,
        capabilities=payload.capabilities,
        devices=[d.model_dump() for d in payload.devices] if payload.devices is not None else None,
    )
    return {"status": "ok"}


@router.get("", response_model=WorkerListOut)
def workers_list(
    request: Request,
    db: Session = Depends(get_db),
) -> WorkerListOut:
    user = get_current_user(request, db)
    if not user_can(db, user, "workers:read", project_id=None):
        raise HTTPException(403, "Insufficient permissions")
    items = list_workers(db)
    return WorkerListOut(total=len(items), items=items)


@router.post("/devices/{udid}/reserve", response_model=WorkerDeviceReserveOut)
def workers_reserve_device(
    udid: str,
    payload: WorkerDeviceReserveRequest,
    db: Session = Depends(get_db),
    worker=Depends(_worker_from_bearer),
) -> WorkerDeviceReserveOut:
    device = reserve_device(db, worker, udid, holder_id=payload.holder_id)
    return WorkerDeviceReserveOut(
        udid=device.udid,
        worker_id=device.worker_id,
        holder_id=device.reserved_holder or payload.holder_id,
        status=device.status,
        reserved_at=device.reserved_at,
    )


@router.post("/devices/{udid}/release", response_model=WorkerDeviceReserveOut)
def workers_release_device(
    udid: str,
    payload: WorkerDeviceReserveRequest,
    db: Session = Depends(get_db),
    worker=Depends(_worker_from_bearer),
) -> WorkerDeviceReserveOut:
    device = release_device(db, worker, udid, holder_id=payload.holder_id)
    return WorkerDeviceReserveOut(
        udid=device.udid,
        worker_id=device.worker_id,
        holder_id=payload.holder_id,
        status=device.status,
        reserved_at=None,
    )