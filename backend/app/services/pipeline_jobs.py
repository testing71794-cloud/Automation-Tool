"""Resumable end-to-end pipeline jobs (in-memory + JSON under data/artifacts/pipeline_jobs/)."""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal
from app.models import Project
from app.services.figma_ingest import ingest_figma_export
from app.services.locator_discovery import discover_and_map
from app.services.nav_flows import seed_nav_flows_from_dfd_map
from app.services.test_generator import generate_test_cases

PIPELINE_DIR = settings.artifacts_dir / "pipeline_jobs"
_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}

STEPS = ("ingest", "seed", "discover", "generate_dry_run")


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _job_path(job_id: str) -> Path:
    PIPELINE_DIR.mkdir(parents=True, exist_ok=True)
    return PIPELINE_DIR / f"{job_id}.json"


def _persist(job: dict[str, Any]) -> dict[str, Any]:
    path = _job_path(job["job_id"])
    path.write_text(json.dumps(job, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    with _LOCK:
        _JOBS[job["job_id"]] = job
    return job


def _load(job_id: str) -> dict[str, Any] | None:
    with _LOCK:
        if job_id in _JOBS:
            return _JOBS[job_id]
    path = _job_path(job_id)
    if not path.is_file():
        return None
    job = json.loads(path.read_text(encoding="utf-8"))
    with _LOCK:
        _JOBS[job_id] = job
    return job


def get_pipeline_job(job_id: str) -> dict[str, Any] | None:
    return _load(job_id)


def list_pipeline_jobs(project_id: int | None = None, *, limit: int = 20) -> list[dict[str, Any]]:
    PIPELINE_DIR.mkdir(parents=True, exist_ok=True)
    jobs: list[dict[str, Any]] = []
    for path in sorted(PIPELINE_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if project_id is not None and job.get("project_id") != project_id:
            continue
        jobs.append(job)
        if len(jobs) >= limit:
            break
    return jobs


def _init_steps(include_generate: bool) -> list[dict[str, Any]]:
    names = list(STEPS) if include_generate else list(STEPS[:-1])
    return [{"name": name, "status": "pending", "message": None, "result": None} for name in names]


def start_pipeline_job(
    db: Session,
    project: Project,
    *,
    path: str | None = None,
    include_generate_dry_run: bool = True,
    resume_job_id: str | None = None,
    run_async: bool = True,
) -> dict[str, Any]:
    if resume_job_id:
        job = _load(resume_job_id)
        if not job:
            raise LookupError(f"Pipeline job {resume_job_id} not found")
        if job.get("project_id") != project.id:
            raise ValueError("Pipeline job belongs to a different project")
        if job.get("status") not in {"paused", "failed"}:
            return job
        job["status"] = "running"
        job["updated_at"] = _utcnow()
        job["blocker"] = None
        _persist(job)
    else:
        job = {
            "job_id": str(uuid.uuid4()),
            "project_id": project.id,
            "project_slug": project.slug,
            "status": "running",
            "created_at": _utcnow(),
            "updated_at": _utcnow(),
            "include_generate_dry_run": include_generate_dry_run,
            "path": path,
            "steps": _init_steps(include_generate_dry_run),
            "current_step": None,
            "blocker": None,
            "message": "Pipeline started",
        }
        _persist(job)

    if run_async:
        thread = threading.Thread(
            target=_run_job,
            args=(job["job_id"],),
            daemon=True,
            name=f"pipeline-{job['job_id'][:8]}",
        )
        thread.start()
    else:
        _run_job(job["job_id"], db=db)
        job = _load(job["job_id"]) or job
    return job


def _set_step(job: dict[str, Any], name: str, **fields: Any) -> None:
    for step in job["steps"]:
        if step["name"] == name:
            step.update(fields)
            break
    job["current_step"] = name
    job["updated_at"] = _utcnow()


def _run_job(job_id: str, db: Session | None = None) -> None:
    own_session = db is None
    session = db or SessionLocal()
    try:
        job = _load(job_id)
        if not job:
            return
        project = session.get(Project, job["project_id"])
        if not project:
            job["status"] = "failed"
            job["blocker"] = {"step": None, "message": "Project not found"}
            job["message"] = "Project not found"
            _persist(job)
            return

        for step in job["steps"]:
            if step["status"] in {"completed", "skipped"}:
                continue
            name = step["name"]
            _set_step(job, name, status="running", message=f"Running {name}…")
            job["status"] = "running"
            job["message"] = f"Running {name}"
            _persist(job)

            try:
                if name == "ingest":
                    result = ingest_figma_export(
                        session,
                        project.id,
                        project_slug=project.slug,
                        path=job.get("path"),
                        seed_nav_flows=False,
                    )
                    _set_step(
                        job,
                        name,
                        status="completed",
                        message=result.get("message"),
                        result={
                            "screens_upserted": result.get("screens_upserted"),
                            "elements_upserted": result.get("elements_upserted"),
                            "source_hash": result.get("source_hash"),
                            "figma_version_id": result.get("figma_version_id"),
                        },
                    )
                elif name == "seed":
                    result = seed_nav_flows_from_dfd_map(session, project.id)
                    if result.get("missing"):
                        _set_step(
                            job,
                            name,
                            status="paused",
                            message=result.get("message") or "DFD map missing",
                            result=result,
                        )
                        job["status"] = "paused"
                        job["blocker"] = {
                            "step": name,
                            "message": result.get("message")
                            or "DFD map not found — place dfd_nav_map.json then resume.",
                        }
                        job["message"] = job["blocker"]["message"]
                        _persist(job)
                        return
                    _set_step(
                        job,
                        name,
                        status="completed",
                        message=result.get("message"),
                        result={"upserted": result.get("upserted"), "source_path": result.get("source_path")},
                    )
                elif name == "discover":
                    result = discover_and_map(session, project.id)
                    _set_step(
                        job,
                        name,
                        status="completed",
                        message="Locator discovery finished",
                        result={
                            "locators_upserted": result.get("locators_upserted")
                            or result.get("upserted")
                            or result.get("imported"),
                            "figma_map": result.get("figma_map"),
                            "screens_linked": result.get("screens_linked"),
                        },
                    )
                elif name == "generate_dry_run":
                    result = generate_test_cases(session, project.id, dry_run=True)
                    _set_step(
                        job,
                        name,
                        status="completed",
                        message=result.get("message"),
                        result={
                            "candidate_count": result.get("candidate_count"),
                            "existing_case_count": result.get("existing_case_count"),
                            "inserted": result.get("inserted"),
                        },
                    )
                else:
                    _set_step(job, name, status="skipped", message=f"Unknown step {name}")
            except FileNotFoundError as exc:
                _set_step(job, name, status="paused", message=str(exc))
                job["status"] = "paused"
                job["blocker"] = {"step": name, "message": str(exc)}
                job["message"] = str(exc)
                _persist(job)
                return
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                _set_step(job, name, status="failed", message=str(exc))
                job["status"] = "failed"
                job["blocker"] = {"step": name, "message": str(exc)}
                job["message"] = f"Pipeline failed at {name}: {exc}"
                _persist(job)
                return

            _persist(job)

        job["status"] = "completed"
        job["current_step"] = None
        job["blocker"] = None
        job["message"] = "Pipeline completed"
        job["updated_at"] = _utcnow()
        _persist(job)
    finally:
        if own_session:
            session.close()
