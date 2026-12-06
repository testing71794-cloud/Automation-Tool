"""Deterministic generation job report — zero AI token metrics unless recorded."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Element, GeneratedScript, OrchestrationJob, Screen, TestCase
from app.services.pipeline_jobs import list_pipeline_jobs

_GENERATION_HANDLERS = frozenset(
    {
        "test_cases_generate_dry_run",
        "pipeline_e2e",
    }
)


def _parse_checkpoint(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _duration_s(created: datetime | None, updated: datetime | None) -> float | None:
    if not created or not updated:
        return None
    return max((updated - created).total_seconds(), 0.0)


def _coverage_snapshot(db: Session, project_id: int) -> dict[str, int]:
    return {
        "screens": db.scalar(select(func.count()).select_from(Screen).where(Screen.project_id == project_id)) or 0,
        "elements": db.scalar(select(func.count()).select_from(Element).where(Element.project_id == project_id)) or 0,
        "test_cases": db.scalar(select(func.count()).select_from(TestCase).where(TestCase.project_id == project_id)) or 0,
        "scripts": db.scalar(
            select(func.count()).select_from(GeneratedScript).where(GeneratedScript.project_id == project_id)
        )
        or 0,
    }


def _extract_generation_stats(result: dict[str, Any] | None) -> dict[str, Any]:
    if not result:
        return {}
    return {
        "generated": int(result.get("inserted") or result.get("candidate_count") or 0),
        "reused": int(result.get("skipped_existing") or 0),
        "rejected": int(
            (result.get("skipped_decorative_only") or 0)
            + (result.get("skipped_no_elements") or 0)
            + (result.get("skipped_existing_title") or 0)
            + (result.get("skipped_existing_screen") or 0)
        ),
        "duplicate": int(result.get("skipped_existing") or 0),
        "dry_run": bool(result.get("dry_run", True)),
        "message": str(result.get("message") or ""),
    }


def _load_orchestrator_result(job: OrchestrationJob) -> dict[str, Any] | None:
    ck = _parse_checkpoint(job.checkpoint_json)
    if isinstance(ck.get("result"), dict):
        return ck["result"]
    ref = job.result_ref
    if not ref:
        return None
    path = settings.artifacts_dir / ref
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
    alt = settings.artifacts_dir / "orchestration_jobs" / f"{job.job_id}_result.json"
    if alt.is_file():
        try:
            return json.loads(alt.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
    return None


def build_generation_report(db: Session, project_id: int, project_name: str) -> dict[str, Any]:
    job = db.scalar(
        select(OrchestrationJob)
        .where(
            OrchestrationJob.project_id == project_id,
            OrchestrationJob.handler_type.in_(tuple(_GENERATION_HANDLERS)),
        )
        .order_by(OrchestrationJob.updated_at.desc())
        .limit(1)
    )
    pipeline_job = None
    for pj in list_pipeline_jobs(project_id, limit=5):
        if pj.get("status") in {"completed", "running", "paused", "failed"}:
            pipeline_job = pj
            break

    coverage_after = _coverage_snapshot(db, project_id)
    source = "none"
    stats: dict[str, Any] = {}
    job_meta: dict[str, Any] = {}

    if job:
        source = "orchestrator"
        result = _load_orchestrator_result(job)
        stats = _extract_generation_stats(result)
        job_meta = {
            "job_id": job.job_id,
            "handler_type": job.handler_type,
            "status": job.status,
            "stage": job.stage,
            "termination_reason": job.termination_reason,
            "duration_s": _duration_s(job.created_at, job.updated_at),
        }
        ck = _parse_checkpoint(job.checkpoint_json)
        if job.handler_type == "pipeline_e2e" and ck.get("steps"):
            job_meta["pipeline_steps"] = ck["steps"]
    elif pipeline_job:
        source = "pipeline_job"
        job_meta = {
            "job_id": pipeline_job.get("job_id"),
            "status": pipeline_job.get("status"),
            "steps": pipeline_job.get("steps"),
        }
        for step in pipeline_job.get("steps") or []:
            if step.get("name") == "generate_dry_run" and isinstance(step.get("result"), dict):
                stats = _extract_generation_stats(step["result"])
                break

    unresolved: list[str] = []
    if coverage_after["test_cases"] == 0 and coverage_after["screens"] > 0:
        unresolved.append("Screens ingested but no test cases in database")
    if stats.get("dry_run") and stats.get("generated", 0) > 0:
        unresolved.append("Last generation job was dry-run only — no cases inserted")

    return {
        "project_id": project_id,
        "project_name": project_name,
        "source": source,
        "job": job_meta,
        "stats": stats,
        "coverage": {"after": coverage_after, "before": None},
        "quality_validation": {
            "deterministic_only": True,
            "unresolved_gaps": unresolved,
        },
        "models_used": [],
        "tokens": {
            "input": None,
            "output": None,
            "cache_reuse": None,
            "available": False,
            "note": "Token metrics unavailable — deterministic generation path",
        },
        "retries": 0,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def write_generation_report_workbook(report: dict[str, Any], dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Generation"
    ws.append(["Field", "Value"])
    flat: list[tuple[str, Any]] = [
        ("project", report.get("project_name")),
        ("source", report.get("source")),
        ("generated_at", report.get("generated_at")),
    ]
    job = report.get("job") or {}
    for k, v in job.items():
        if k != "pipeline_steps" and k != "steps":
            flat.append((f"job.{k}", v))
    stats = report.get("stats") or {}
    for k, v in stats.items():
        flat.append((f"stats.{k}", v))
    cov = (report.get("coverage") or {}).get("after") or {}
    for k, v in cov.items():
        flat.append((f"coverage.{k}", v))
    for gap in (report.get("quality_validation") or {}).get("unresolved_gaps") or []:
        flat.append(("unresolved_gap", gap))
    for field, value in flat:
        ws.append([field, json.dumps(value, default=str) if isinstance(value, (dict, list)) else value])
    wb.save(dest)
    return dest