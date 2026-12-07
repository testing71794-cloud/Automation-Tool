"""Master Runtime Orchestrator — deterministic handlers only (no AI)."""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal
from app.models import OrchestrationJob, Project
from app.services.figma_changes import check_figma_changes
from app.services.figma_ingest import ingest_figma_export
from app.services.knowledge import list_knowledge_records
from app.services.locator_discovery import discover_and_map
from app.services.nav_flows import seed_nav_flows_from_dfd_map
from app.services.test_generator import generate_test_cases

HANDLER_TYPES = frozenset(
    {
        "figma_ingest",
        "figma_check_changes",
        "nav_seed",
        "locator_discover",
        "test_cases_generate_dry_run",
        "knowledge_list",
        "pipeline_e2e",
    }
)

PIPELINE_STEPS = ("ingest", "seed", "discover", "generate_dry_run")

JOB_DIR = settings.artifacts_dir / "orchestration_jobs"
_LOCK = threading.Lock()
_CANCEL_FLAGS: dict[str, bool] = {}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _utcnow_iso() -> str:
    return _utcnow().isoformat()


def _job_path(job_id: str) -> Path:
    JOB_DIR.mkdir(parents=True, exist_ok=True)
    return JOB_DIR / f"{job_id}.json"


def _parse_checkpoint(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _checkpoint_dump(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)


def _job_to_dict(row: OrchestrationJob) -> dict[str, Any]:
    ck = _parse_checkpoint(row.checkpoint_json)
    return {
        "job_id": row.job_id,
        "project_id": row.project_id,
        "user_id": row.user_id,
        "handler_type": row.handler_type,
        "idempotency_key": row.idempotency_key,
        "status": row.status,
        "progress_pct": row.progress_pct,
        "stage": row.stage,
        "error": row.error,
        "result_ref": row.result_ref,
        "token_budget": row.token_budget,
        "checkpoint": ck,
        "termination_reason": row.termination_reason,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "message": ck.get("message"),
    }


def _persist_disk(snapshot: dict[str, Any]) -> None:
    path = _job_path(snapshot["job_id"])
    path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _sync_row(
    session: Session,
    row: OrchestrationJob,
    *,
    status: str | None = None,
    progress_pct: float | None = None,
    stage: str | None = None,
    error: str | None = None,
    result_ref: str | None = None,
    termination_reason: str | None = None,
    checkpoint: dict[str, Any] | None = None,
) -> OrchestrationJob:
    if status is not None:
        row.status = status
    if progress_pct is not None:
        row.progress_pct = progress_pct
    if stage is not None:
        row.stage = stage
    if error is not None:
        row.error = error
    if result_ref is not None:
        row.result_ref = result_ref
    if termination_reason is not None:
        row.termination_reason = termination_reason
    if checkpoint is not None:
        row.checkpoint_json = _checkpoint_dump(checkpoint)
    row.updated_at = _utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    snap = _job_to_dict(row)
    _persist_disk(snap)
    return row


def _active_idempotent_job(
    session: Session,
    project_id: int,
    handler_type: str,
    idempotency_key: str,
) -> OrchestrationJob | None:
    row = session.scalar(
        select(OrchestrationJob).where(
            OrchestrationJob.project_id == project_id,
            OrchestrationJob.handler_type == handler_type,
            OrchestrationJob.idempotency_key == idempotency_key,
            OrchestrationJob.status.in_(("pending", "running", "paused")),
        )
    )
    return row


def _cancel_requested(job_id: str) -> bool:
    with _LOCK:
        return _CANCEL_FLAGS.get(job_id, False)


def get_orchestration_job(session: Session, job_id: str) -> dict[str, Any] | None:
    row = session.get(OrchestrationJob, job_id)
    if row:
        return _job_to_dict(row)
    path = _job_path(job_id)
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def cancel_orchestration_job(session: Session, job_id: str, project_id: int) -> dict[str, Any]:
    row = session.get(OrchestrationJob, job_id)
    if not row or row.project_id != project_id:
        raise LookupError(f"Orchestration job {job_id} not found")
    if row.status in {"completed", "failed", "cancelled"}:
        return _job_to_dict(row)
    with _LOCK:
        _CANCEL_FLAGS[job_id] = True
    ck = _parse_checkpoint(row.checkpoint_json)
    ck["message"] = "Cancellation requested"
    _sync_row(
        session,
        row,
        status="cancelled" if row.status == "pending" else row.status,
        termination_reason="user_cancel",
        checkpoint=ck,
    )
    row = session.get(OrchestrationJob, job_id)
    assert row is not None
    if row.status == "running":
        ck["cancel_pending"] = True
        _sync_row(session, row, checkpoint=ck)
    return _job_to_dict(row)


def start_orchestration_job(
    session: Session,
    project: Project,
    *,
    handler_type: str,
    input_payload: dict[str, Any] | None = None,
    user_id: int | None = None,
    idempotency_key: str | None = None,
    token_budget: int | None = None,
    run_async: bool = True,
) -> dict[str, Any]:
    handler_type = (handler_type or "").strip()
    if handler_type not in HANDLER_TYPES:
        raise ValueError(f"Unknown handler_type: {handler_type}")

    idem = (idempotency_key or "").strip() or None
    if idem:
        existing = _active_idempotent_job(session, project.id, handler_type, idem)
        if existing:
            return _job_to_dict(existing)

    payload = dict(input_payload or {})
    job_id = str(uuid.uuid4())
    checkpoint: dict[str, Any] = {
        "input": payload,
        "message": f"Queued {handler_type}",
    }
    if handler_type == "pipeline_e2e":
        include_gen = bool(payload.get("include_generate_dry_run", True))
        checkpoint["steps"] = _init_pipeline_steps(include_gen)
        checkpoint["include_generate_dry_run"] = include_gen
        checkpoint["path"] = payload.get("path")

    row = OrchestrationJob(
        job_id=job_id,
        project_id=project.id,
        user_id=user_id,
        handler_type=handler_type,
        idempotency_key=idem,
        status="pending",
        progress_pct=0.0,
        stage=None,
        token_budget=token_budget,
        checkpoint_json=_checkpoint_dump(checkpoint),
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    snap = _job_to_dict(row)
    _persist_disk(snap)

    if run_async:
        thread = threading.Thread(
            target=_run_job,
            args=(job_id,),
            daemon=True,
            name=f"orch-{job_id[:8]}",
        )
        thread.start()
    else:
        _run_job(job_id, db=session)
        row = session.get(OrchestrationJob, job_id)
        assert row is not None
        return _job_to_dict(row)
    return snap


def _init_pipeline_steps(include_generate: bool) -> list[dict[str, Any]]:
    names = list(PIPELINE_STEPS) if include_generate else list(PIPELINE_STEPS[:-1])
    return [{"name": name, "status": "pending", "message": None, "result": None} for name in names]


def _pipeline_progress(steps: list[dict[str, Any]]) -> float:
    if not steps:
        return 0.0
    done = sum(1 for s in steps if s.get("status") in {"completed", "skipped"})
    return round((done / len(steps)) * 100.0, 2)


def _set_pipeline_step(
    steps: list[dict[str, Any]], name: str, **fields: Any
) -> None:
    for step in steps:
        if step["name"] == name:
            step.update(fields)
            break


def to_pipeline_job_view(job: dict[str, Any]) -> dict[str, Any] | None:
    """Legacy shape for FigmaFlow pipeline polling."""
    if job.get("handler_type") != "pipeline_e2e":
        return None
    ck = job.get("checkpoint") or {}
    steps = ck.get("steps")
    if not isinstance(steps, list):
        return None
    blocker = ck.get("blocker")
    return {
        "job_id": job["job_id"],
        "project_id": job["project_id"],
        "project_slug": ck.get("project_slug"),
        "status": job["status"],
        "created_at": job.get("created_at"),
        "updated_at": job.get("updated_at"),
        "include_generate_dry_run": ck.get("include_generate_dry_run", True),
        "path": ck.get("path"),
        "steps": steps,
        "current_step": job.get("stage"),
        "blocker": blocker,
        "message": ck.get("message") or job.get("message"),
    }


def _run_job(job_id: str, db: Session | None = None) -> None:
    own_session = db is None
    session = db or SessionLocal()
    try:
        row = session.get(OrchestrationJob, job_id)
        if not row:
            return
        if _cancel_requested(job_id):
            ck = _parse_checkpoint(row.checkpoint_json)
            ck["message"] = "Cancelled before start"
            _sync_row(
                session,
                row,
                status="cancelled",
                termination_reason="user_cancel",
                checkpoint=ck,
            )
            return

        project = session.get(Project, row.project_id)
        if not project:
            ck = _parse_checkpoint(row.checkpoint_json)
            ck["message"] = "Project not found"
            _sync_row(
                session,
                row,
                status="failed",
                error="Project not found",
                termination_reason="project_missing",
                checkpoint=ck,
            )
            return

        ck = _parse_checkpoint(row.checkpoint_json)
        ck["project_slug"] = project.slug
        _sync_row(session, row, status="running", stage=row.handler_type, checkpoint=ck)
        row = session.get(OrchestrationJob, job_id)
        assert row is not None

        handler = row.handler_type
        try:
            if handler == "pipeline_e2e":
                _run_pipeline_e2e(session, row, project)
            else:
                _run_single_handler(session, row, project)
        except Exception as exc:  # noqa: BLE001
            session.rollback()
            row = session.get(OrchestrationJob, job_id)
            if not row:
                return
            ck = _parse_checkpoint(row.checkpoint_json)
            ck["message"] = str(exc)
            _sync_row(
                session,
                row,
                status="failed",
                error=str(exc),
                termination_reason="handler_error",
                checkpoint=ck,
            )
    finally:
        if own_session:
            session.close()
        with _LOCK:
            _CANCEL_FLAGS.pop(job_id, None)


def _finish_cancelled(session: Session, row: OrchestrationJob, ck: dict[str, Any]) -> None:
    ck["message"] = "Cancelled by user"
    _sync_row(
        session,
        row,
        status="cancelled",
        termination_reason="user_cancel",
        checkpoint=ck,
    )


def _run_single_handler(session: Session, row: OrchestrationJob, project: Project) -> None:
    ck = _parse_checkpoint(row.checkpoint_json)
    payload = ck.get("input") or {}
    _sync_row(session, row, progress_pct=10.0, stage=row.handler_type, checkpoint=ck)

    if _cancel_requested(row.job_id):
        _finish_cancelled(session, row, ck)
        return

    result: dict[str, Any]
    if row.handler_type == "figma_ingest":
        result = ingest_figma_export(
            session,
            project.id,
            project_slug=project.slug,
            path=payload.get("path"),
            seed_nav_flows=bool(payload.get("seed_nav_flows", False)),
            allow_global_legacy=bool(payload.get("allow_global_legacy", False)),
        )
    elif row.handler_type == "figma_check_changes":
        compare_to = (payload.get("compare_to") or "last_export").strip().lower()
        result = check_figma_changes(
            session,
            project,
            path=payload.get("path"),
            compare_to=compare_to,
        )
    elif row.handler_type == "nav_seed":
        result = seed_nav_flows_from_dfd_map(session, project.id)
    elif row.handler_type == "locator_discover":
        result = discover_and_map(session, project.id)
    elif row.handler_type == "test_cases_generate_dry_run":
        result = generate_test_cases(session, project.id, dry_run=True)
    elif row.handler_type == "knowledge_list":
        records, total = list_knowledge_records(
            session,
            project_id=project.id,
            q=payload.get("q"),
            scope=payload.get("scope"),
            category=payload.get("category"),
            limit=int(payload.get("limit") or 100),
            offset=int(payload.get("offset") or 0),
        )
        result = {
            "total": total,
            "count": len(records),
            "items": [
                {
                    "id": r.id,
                    "title": r.title,
                    "category": r.category,
                    "scope": r.scope,
                    "approval_status": r.approval_status,
                }
                for r in records
            ],
        }
    else:
        raise ValueError(f"Unhandled handler {row.handler_type}")

    if row.handler_type == "nav_seed" and result.get("missing"):
        ck["result"] = result
        ck["blocker"] = {"step": "seed", "message": result.get("message")}
        ck["message"] = result.get("message") or "DFD map missing"
        _sync_row(
            session,
            row,
            status="paused",
            progress_pct=100.0,
            stage="nav_seed",
            termination_reason="blocked",
            checkpoint=ck,
        )
        return

    result_path = _job_path(row.job_id).with_name(f"{row.job_id}_result.json")
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    ck["result"] = result
    ck["message"] = str(result.get("message") or f"{row.handler_type} completed")
    _sync_row(
        session,
        row,
        status="completed",
        progress_pct=100.0,
        stage="done",
        result_ref=str(result_path.relative_to(settings.artifacts_dir)),
        termination_reason="completed",
        checkpoint=ck,
    )


def _run_pipeline_e2e(session: Session, row: OrchestrationJob, project: Project) -> None:
    ck = _parse_checkpoint(row.checkpoint_json)
    steps: list[dict[str, Any]] = ck.get("steps") or _init_pipeline_steps(True)
    path = ck.get("path")

    for step in steps:
        if _cancel_requested(row.job_id):
            _finish_cancelled(session, row, ck)
            return
        if step.get("status") in {"completed", "skipped"}:
            continue

        name = step["name"]
        _set_pipeline_step(steps, name, status="running", message=f"Running {name}…")
        ck["steps"] = steps
        ck["message"] = f"Running {name}"
        progress = _pipeline_progress(steps)
        _sync_row(session, row, progress_pct=progress, stage=name, checkpoint=ck)
        session.refresh(row)

        try:
            if name == "ingest":
                result = ingest_figma_export(
                    session,
                    project.id,
                    project_slug=project.slug,
                    path=path,
                    seed_nav_flows=False,
                )
                step_result = {
                    "screens_upserted": result.get("screens_upserted"),
                    "elements_upserted": result.get("elements_upserted"),
                    "source_hash": result.get("source_hash"),
                    "figma_version_id": result.get("figma_version_id"),
                }
                msg = result.get("message")
            elif name == "seed":
                result = seed_nav_flows_from_dfd_map(session, project.id)
                if result.get("missing"):
                    _set_pipeline_step(
                        steps,
                        name,
                        status="paused",
                        message=result.get("message"),
                        result=result,
                    )
                    ck["steps"] = steps
                    ck["blocker"] = {
                        "step": name,
                        "message": result.get("message")
                        or "DFD map not found — place dfd_nav_map.json then resume.",
                    }
                    ck["message"] = ck["blocker"]["message"]
                    _sync_row(
                        session,
                        row,
                        status="paused",
                        progress_pct=_pipeline_progress(steps),
                        stage=name,
                        termination_reason="blocked",
                        checkpoint=ck,
                    )
                    return
                step_result = {
                    "upserted": result.get("upserted"),
                    "source_path": result.get("source_path"),
                }
                msg = result.get("message")
            elif name == "discover":
                result = discover_and_map(session, project.id)
                step_result = {
                    "locators_upserted": result.get("locators_upserted")
                    or result.get("upserted")
                    or result.get("imported"),
                    "figma_map": result.get("figma_map"),
                    "screens_linked": result.get("screens_linked"),
                }
                msg = "Locator discovery finished"
            elif name == "generate_dry_run":
                result = generate_test_cases(session, project.id, dry_run=True)
                step_result = {
                    "candidate_count": result.get("candidate_count"),
                    "existing_case_count": result.get("existing_case_count"),
                    "inserted": result.get("inserted"),
                }
                msg = result.get("message")
            else:
                _set_pipeline_step(steps, name, status="skipped", message=f"Unknown step {name}")
                continue

            _set_pipeline_step(steps, name, status="completed", message=msg, result=step_result)
            ck["steps"] = steps
            _sync_row(
                session,
                row,
                progress_pct=_pipeline_progress(steps),
                stage=name,
                checkpoint=ck,
            )
        except FileNotFoundError as exc:
            _set_pipeline_step(steps, name, status="paused", message=str(exc))
            ck["steps"] = steps
            ck["blocker"] = {"step": name, "message": str(exc)}
            ck["message"] = str(exc)
            _sync_row(
                session,
                row,
                status="paused",
                progress_pct=_pipeline_progress(steps),
                stage=name,
                termination_reason="blocked",
                checkpoint=ck,
            )
            return
        except Exception as exc:  # noqa: BLE001
            session.rollback()
            _set_pipeline_step(steps, name, status="failed", message=str(exc))
            ck["steps"] = steps
            ck["blocker"] = {"step": name, "message": str(exc)}
            ck["message"] = f"Pipeline failed at {name}: {exc}"
            _sync_row(
                session,
                row,
                status="failed",
                error=str(exc),
                progress_pct=_pipeline_progress(steps),
                stage=name,
                termination_reason="handler_error",
                checkpoint=ck,
            )
            return

    ck["message"] = "Pipeline completed"
    ck["blocker"] = None
    result_ref = str(_job_path(row.job_id).relative_to(settings.artifacts_dir))
    _sync_row(
        session,
        row,
        status="completed",
        progress_pct=100.0,
        stage=None,
        result_ref=result_ref,
        termination_reason="completed",
        checkpoint=ck,
    )