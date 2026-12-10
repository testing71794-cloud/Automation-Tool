from __future__ import annotations

import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select, update, or_
from sqlalchemy.orm import Session, selectinload

from app.auth.passwords import hash_password, verify_password
from app.config import settings
from app.models import Worker, WorkerDevice

_SENSITIVE_CAPABILITY_KEYS = frozenset(
    {
        "adb_port",
        "adb_host",
        "appium_port",
        "appium_url",
        "appium_host",
        "wda_port",
        "system_port",
        "mjpeg_port",
        "chromedriver_port",
    }
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_json(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except json.JSONDecodeError:
        return {}


def _dump_json(data: Any) -> str | None:
    if data is None:
        return None
    return json.dumps(data)


def sanitize_capabilities(cap: dict[str, Any] | None) -> dict[str, Any]:
    if not cap:
        return {}
    return {k: v for k, v in cap.items() if k.lower() not in _SENSITIVE_CAPABILITY_KEYS}


def issue_worker_token(worker_id: str) -> str:
    return f"{worker_id}.{secrets.token_urlsafe(32)}"


def verify_worker_token(token: str, stored_hash: str) -> bool:
    return verify_password(token, stored_hash)


def authenticate_worker(session: Session, worker_id: str, bearer_token: str | None) -> Worker:
    if not bearer_token:
        raise HTTPException(401, "Worker bearer token required")
    row = session.get(Worker, worker_id)
    if not row or row.status == "disabled" or not verify_worker_token(bearer_token, row.auth_token_hash):
        raise HTTPException(401, "Invalid worker credentials")
    return row


def effective_worker_status(row: Worker, now: datetime | None = None) -> str:
    now = now or utcnow()
    if row.status == "disabled":
        return "disabled"
    if row.last_heartbeat is None:
        return "offline"
    hb = row.last_heartbeat
    if hb.tzinfo is None:
        hb = hb.replace(tzinfo=timezone.utc)
    stale = timedelta(seconds=settings.worker_heartbeat_stale_seconds)
    if now - hb > stale:
        return "stale"
    return row.status or "online"


def effective_device_status(device: WorkerDevice, now: datetime | None = None) -> str:
    worker = device.worker
    if worker and effective_worker_status(worker, now) != "online":
        return "offline"
    if device.reserved_holder:
        return "reserved"
    if device.status in ("busy", "unavailable"):
        return device.status
    return device.status or "available"


def register_worker(
    session: Session,
    *,
    display_name: str,
    owner_user_id: int | None,
    project_ids: list[int] | None,
    capabilities: dict[str, Any] | None,
    devices: list[dict[str, Any]] | None,
    worker_id: str | None = None,
) -> tuple[Worker, str]:
    wid = worker_id or str(uuid.uuid4())
    if session.get(Worker, wid):
        raise HTTPException(409, "Worker id already registered")
    token = issue_worker_token(wid)
    row = Worker(
        id=wid,
        display_name=display_name.strip() or wid,
        owner_user_id=owner_user_id,
        auth_token_hash=hash_password(token),
        capabilities_json=_dump_json(capabilities or {}),
        project_permissions_json=_dump_json({"project_ids": project_ids or []}),
        status="online",
        last_heartbeat=utcnow(),
    )
    session.add(row)
    session.flush()
    for dev in devices or []:
        udid = str(dev.get("udid") or "").strip()
        if not udid:
            continue
        platform = str(dev.get("platform") or "android").lower()
        session.add(
            WorkerDevice(
                worker_id=wid,
                udid=udid,
                platform=platform,
                device_name=(str(dev.get("device_name")).strip() if dev.get("device_name") else None),
                capabilities_json=_dump_json(sanitize_capabilities(dev.get("capabilities") or {})),
                status="available",
                last_heartbeat=utcnow(),
            )
        )
    session.commit()
    session.refresh(row)
    return row, token


def worker_heartbeat(
    session: Session,
    worker: Worker,
    *,
    status: str,
    capabilities: dict[str, Any] | None,
    devices: list[dict[str, Any]] | None,
) -> Worker:
    now = utcnow()
    if worker.status == "disabled":
        raise HTTPException(403, "Worker is disabled")
    worker.status = status or "online"
    worker.last_heartbeat = now
    if capabilities is not None:
        worker.capabilities_json = _dump_json(sanitize_capabilities(capabilities))
    seen: set[str] = set()
    for dev in devices or []:
        udid = str(dev.get("udid") or "").strip()
        if not udid:
            continue
        seen.add(udid)
        platform = str(dev.get("platform") or "android").lower()
        row = session.scalar(select(WorkerDevice).where(WorkerDevice.udid == udid))
        if row and row.worker_id != worker.id:
            raise HTTPException(
                409,
                f"Device {udid} is registered to another worker; reconcile worker-side device list",
            )
        if row is None:
            row = WorkerDevice(worker_id=worker.id, udid=udid, platform=platform)
            session.add(row)
        row.platform = platform
        row.device_name = (
            str(dev.get("device_name")).strip() if dev.get("device_name") else row.device_name
        )
        row.capabilities_json = _dump_json(
            sanitize_capabilities(dev.get("capabilities") or _parse_json(row.capabilities_json))
        )
        row.last_heartbeat = now
        if not row.reserved_holder:
            row.status = str(dev.get("status") or "available")
    for existing in session.scalars(
        select(WorkerDevice).where(WorkerDevice.worker_id == worker.id)
    ).all():
        if devices is not None and existing.udid not in seen and not existing.reserved_holder:
            existing.status = "offline"
            existing.last_heartbeat = now
    worker.updated_at = now
    session.commit()
    session.refresh(worker)
    return worker


def list_workers(session: Session) -> list[dict[str, Any]]:
    now = utcnow()
    rows = session.scalars(select(Worker).options(selectinload(Worker.devices))).all()
    out: list[dict[str, Any]] = []
    for w in rows:
        out.append(_worker_public_dict(w, now))
    return out


def _worker_public_dict(w: Worker, now: datetime) -> dict[str, Any]:
    return {
        "id": w.id,
        "display_name": w.display_name,
        "owner_user_id": w.owner_user_id,
        "status": effective_worker_status(w, now),
        "last_heartbeat": w.last_heartbeat.isoformat() if w.last_heartbeat else None,
        "capabilities": sanitize_capabilities(_parse_json(w.capabilities_json)),
        "project_permissions": _parse_json(w.project_permissions_json),
        "devices": [_device_public_dict(d, now) for d in w.devices],
        "created_at": w.created_at.isoformat() if w.created_at else None,
        "updated_at": w.updated_at.isoformat() if w.updated_at else None,
    }


def _device_public_dict(d: WorkerDevice, now: datetime) -> dict[str, Any]:
    return {
        "udid": d.udid,
        "worker_id": d.worker_id,
        "platform": d.platform,
        "device_name": d.device_name,
        "status": effective_device_status(d, now),
        "capabilities": sanitize_capabilities(_parse_json(d.capabilities_json)),
        "last_heartbeat": d.last_heartbeat.isoformat() if d.last_heartbeat else None,
        "reserved_holder": d.reserved_holder,
        "reserved_at": d.reserved_at.isoformat() if d.reserved_at else None,
    }


def reserve_device(
    session: Session,
    worker: Worker,
    udid: str,
    *,
    holder_id: str,
) -> WorkerDevice:
    holder = holder_id.strip()
    if not holder:
        raise HTTPException(400, "holder_id is required")
    device = session.scalar(
        select(WorkerDevice).where(WorkerDevice.udid == udid).with_for_update()
    )
    if device is None:
        raise HTTPException(404, "Device not registered")
    if device.worker_id != worker.id:
        raise HTTPException(403, "Device is not attached to this worker")
    if device.reserved_holder and device.reserved_holder != holder:
        raise HTTPException(
            409,
            detail={
                "message": "Device already reserved",
                "udid": udid,
                "reserved_holder": device.reserved_holder,
                "reserved_worker_id": device.reserved_worker_id,
            },
        )
    if effective_worker_status(worker) != "online" or (
        not device.reserved_holder and device.status != "available"
    ):
        raise HTTPException(409, "Worker or device is not available")
    now = utcnow()
    # SQLite ignores SELECT FOR UPDATE; use a conditional write to prevent double leasing.
    changed = session.execute(update(WorkerDevice).where(
        WorkerDevice.id == device.id,
        WorkerDevice.worker_id == worker.id,
        or_(
            (WorkerDevice.reserved_holder.is_(None) & (WorkerDevice.status == "available")),
            WorkerDevice.reserved_holder == holder,
        ),
    ).values(reserved_holder=holder, reserved_worker_id=worker.id, reserved_at=now,
             status="reserved", updated_at=now))
    if changed.rowcount != 1:
        session.rollback()
        raise HTTPException(409, "Device reservation changed concurrently")
    session.commit()
    session.refresh(device)
    return device


def release_device(
    session: Session,
    worker: Worker,
    udid: str,
    *,
    holder_id: str,
) -> WorkerDevice:
    holder = holder_id.strip()
    if not holder:
        raise HTTPException(400, "holder_id is required")
    device = session.scalar(
        select(WorkerDevice).where(WorkerDevice.udid == udid).with_for_update()
    )
    if device is None:
        raise HTTPException(404, "Device not registered")
    if device.worker_id != worker.id:
        raise HTTPException(403, "Device is not attached to this worker")
    if device.reserved_holder and device.reserved_holder != holder:
        raise HTTPException(
            409,
            detail={
                "message": "Device reserved by another holder",
                "udid": udid,
                "reserved_holder": device.reserved_holder,
            },
        )
    now = utcnow()
    # Releasing an offline device must not create false availability.
    next_status = "available" if effective_worker_status(worker, now) == "online" else "offline"
    changed = session.execute(update(WorkerDevice).where(
        WorkerDevice.id == device.id,
        WorkerDevice.worker_id == worker.id,
        or_(WorkerDevice.reserved_holder.is_(None), WorkerDevice.reserved_holder == holder),
    ).values(reserved_holder=None, reserved_worker_id=None, reserved_at=None,
             status=next_status, updated_at=now))
    if changed.rowcount != 1:
        session.rollback()
        raise HTTPException(409, "Device reservation changed concurrently")
    session.commit()
    session.refresh(device)
    return device