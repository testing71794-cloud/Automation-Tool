"""Async batched AI jobs: progress, cancellation, quota pause + resume, restart recovery.

Progress is persisted after every batch (``progress_json.remaining``), so a quota stop, cancel or
backend restart never loses completed work; ``resume`` continues with the remaining items only.
"""
from __future__ import annotations

import json
import threading
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AiJob, QAClarification, Screen

TERMINAL = {"completed", "partial", "cancelled", "failed"}
RESUMABLE = {"paused_quota", "interrupted", "failed", "partial"}


def _qa_batch(db: Session, job: AiJob, batch: list[int]) -> dict[str, Any]:
    from app.services.qa_ai_suggestions import generate_suggestions

    res = generate_suggestions(db, job.project_id, clarification_ids=batch, actor=job.created_by or "ai-job", job_id=job.id)
    return {"status": res.get("status"), "created": res.get("created", 0), "message": res.get("message")}


def _review_batch(db: Session, job: AiJob, batch: list[int]) -> dict[str, Any]:
    from app.services.ai.modules import review_test_cases

    created, statuses = 0, []
    for sid in batch:
        res = review_test_cases(db, job.project_id, screen_id=sid, actor=job.created_by, job_id=job.id)
        created += len(res["suggestions"])
        statuses.append((res.get("ai") or {}).get("status") or res["resolved_by"])
        if "quota_exhausted" in statuses:
            break
    status = "quota_exhausted" if "quota_exhausted" in statuses else "ok"
    return {"status": status, "created": created, "statuses": statuses}


TASKS: dict[str, tuple[str, int, Callable[[Session, AiJob, list[int]], dict[str, Any]]]] = {
    "qa_suggestions": ("qa_suggestions", 8, _qa_batch),
    "test_case_review": ("test_case_review", 1, _review_batch),
}


def default_items(db: Session, project_id: int, task: str) -> list[int]:
    if task == "qa_suggestions":
        return list(db.scalars(select(QAClarification.id).where(
            QAClarification.project_id == project_id, QAClarification.status == "open").order_by(QAClarification.id)).all())
    if task == "test_case_review":
        return list(db.scalars(select(Screen.id).where(Screen.project_id == project_id).order_by(Screen.id)).all())
    raise ValueError(f"Unknown AI job task: {task}")


def serialize_job(j: AiJob) -> dict[str, Any]:
    prog = json.loads(j.progress_json or "{}")
    return {"id": j.id, "project_id": j.project_id, "module": j.module, "task": j.task, "status": j.status,
            "total": j.total, "done": j.done, "remaining": len(prog.get("remaining") or []),
            "batches": prog.get("batches") or [], "error": j.error, "cancel_requested": bool(j.cancel_requested),
            "resumable": j.status in RESUMABLE and bool(prog.get("remaining")),
            "created_by": j.created_by, "created_at": j.created_at.isoformat() if j.created_at else None,
            "updated_at": j.updated_at.isoformat() if j.updated_at else None}


def create_job(db: Session, project_id: int, task: str, *, items: list[int] | None, actor: str | None) -> AiJob:
    if task not in TASKS:
        raise ValueError(f"Unknown AI job task: {task}")
    running = db.scalar(select(AiJob).where(AiJob.project_id == project_id, AiJob.task == task,
                                            AiJob.status.in_(("queued", "running"))))
    if running is not None:
        raise RuntimeError(f"AI job #{running.id} for {task} is already running")
    ids = items if items else default_items(db, project_id, task)
    job = AiJob(project_id=project_id, module=TASKS[task][0], task=task, status="queued", total=len(ids), done=0,
                progress_json=json.dumps({"remaining": ids, "batches": []}), created_by=actor)
    db.add(job)
    db.commit()
    return job


def execute_job(job_id: int, session_factory=None) -> None:
    from app.database import SessionLocal

    factory = session_factory or SessionLocal
    with factory() as db:
        job = db.get(AiJob, job_id)
        if job is None:
            return
        _, size, handler = TASKS[job.task]
        job.status, job.error = "running", None
        db.commit()
        try:
            while True:
                db.refresh(job)
                prog = json.loads(job.progress_json or "{}")
                remaining: list[int] = prog.get("remaining") or []
                if job.cancel_requested:
                    job.status = "cancelled"
                    break
                if not remaining:
                    job.status = "completed"
                    break
                batch = remaining[:size]
                res = handler(db, job, batch)
                if res.get("status") == "quota_exhausted":
                    prog.setdefault("batches", []).append({"items": batch, **res})
                    job.progress_json = json.dumps(prog)
                    job.status = "paused_quota"
                    job.error = "AI quota exhausted on all configured models/providers; progress saved — resume later."
                    break
                prog["remaining"] = remaining[len(batch):]
                prog.setdefault("batches", []).append({"items": batch, **res})
                job.progress_json = json.dumps(prog)
                job.done = job.total - len(prog["remaining"])
                db.commit()
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            job = db.get(AiJob, job_id)
            job.status, job.error = "failed", f"{type(exc).__name__}: {str(exc)[:300]}"
        db.commit()


def start_job(job_id: int, *, inline: bool = False) -> None:
    if inline:
        execute_job(job_id)
        return
    threading.Thread(target=execute_job, args=(job_id,), name=f"ai-job-{job_id}", daemon=True).start()


def cancel_job(db: Session, project_id: int, job_id: int) -> AiJob:
    job = db.get(AiJob, job_id)
    if job is None or job.project_id != project_id:
        raise LookupError("AI job not found")
    if job.status in ("queued", "running"):
        job.cancel_requested = True
    elif job.status in RESUMABLE:
        job.status = "cancelled"
    db.commit()
    return job


def resume_job(db: Session, project_id: int, job_id: int) -> AiJob:
    job = db.get(AiJob, job_id)
    if job is None or job.project_id != project_id:
        raise LookupError("AI job not found")
    if job.status not in RESUMABLE or not json.loads(job.progress_json or "{}").get("remaining"):
        raise ValueError(f"AI job #{job.id} is {job.status} and has nothing to resume")
    job.status, job.cancel_requested = "queued", False
    db.commit()
    return job


def recover_interrupted_jobs(db: Session) -> int:
    """On startup: jobs left queued/running by a previous process become resumable 'interrupted'."""
    rows = db.scalars(select(AiJob).where(AiJob.status.in_(("queued", "running")))).all()
    for j in rows:
        j.status, j.error = "interrupted", "Backend restarted while the job was running; resume to continue."
    db.commit()
    return len(rows)
