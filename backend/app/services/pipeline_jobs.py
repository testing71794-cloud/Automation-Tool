"""Persistent, resumable end-to-end workflow orchestration backed by the workflow_jobs table.

Covers all 8 standalone portal stages with automatic context transfer, approval/device/blocker gates,
independent stage execution, and duplicate-active-job prevention per project.
"""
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
from app.models import Execution, GeneratedScript, Project, Screen, TestCase, WorkflowJob
from app.services.dashboard_cache import invalidate_dashboard_cache
from app.services.figma_client import fetch_figma_file
from app.services.figma_ingest import ingest_figma_export
from app.services.locator_discovery import discover_and_map
from app.services.locator_management import (
    detect_locator_conflicts,
    discover_missing_locators,
    summarize_locator_tiers,
)
from app.services.nav_flows import (
    build_nav_flow_graph,
    rebuild_nav_flows_from_latest_figma,
    seed_nav_flows_from_dfd_map,
)
from app.services.portal_reports import coverage_report, locator_report, script_validation_report
from app.services.script_execution_adapter import start_script_adapter_execution
from app.services.script_generator import generate_scripts
from app.services.test_generator import approve_test_cases, generate_test_cases

PIPELINE_DIR = settings.artifacts_dir / "pipeline_jobs"

# Canonical 8-stage standalone workflow
WORKFLOW_STAGES: tuple[str, ...] = (
    "figma_fetch",
    "navigation_resolve",
    "test_cases_generate",
    "locator_readiness",
    "script_generate",
    "script_validate",
    "device_execution",
    "report_generate",
)

# Legacy step list kept for backwards compatibility with /api/figma/pipeline/*
STEPS = ("ingest", "seed", "discover", "generate_dry_run")


class DuplicateWorkflowJobError(ValueError):
    def __init__(self, message: str, existing_job_id: str) -> None:
        super().__init__(message)
        self.existing_job_id = existing_job_id


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def _compute_honest_final_status(
    job_type: str,
    stages: list[dict[str, Any]],
    ctx: dict[str, Any],
) -> tuple[str, str, dict[str, bool]]:
    """Never mark a full end-to-end workflow 'completed' unless physical execution + reports ran cleanly.

    Distinguishes preparation/generation/validation milestones from full execution completion.
    """
    by_name = {s.get("name"): s for s in stages}
    unresolved_nav = int(ctx.get("unresolved_nav_count") or 0)
    tiers = ctx.get("locator_tiers") or {}
    verified_locators = int(tiers.get("runtime_verified") or 0)
    mapped_locators = int(tiers.get("figma_extracted") or 0) + int(tiers.get("mapped") or 0) + verified_locators
    open_clarifications = int(ctx.get("open_clarification_count") or 0)
    has_run = bool(ctx.get("run_id"))

    milestones = {
        "figma_prep_done": (by_name.get("figma_fetch") or {}).get("status") == "completed",
        "navigation_resolved": (by_name.get("navigation_resolve") or {}).get("status") == "completed"
        and unresolved_nav == 0,
        "test_gen_done": (by_name.get("test_cases_generate") or {}).get("status") == "completed",
        "locators_mapped": mapped_locators > 0,
        "locators_verified": verified_locators > 0,
        "script_gen_done": (by_name.get("script_generate") or {}).get("status") == "completed",
        "syntax_valid_done": (by_name.get("script_validate") or {}).get("status") == "completed",
        "execution_ready": mapped_locators > 0 and (by_name.get("script_validate") or {}).get("status") == "completed",
        "physical_execution_done": has_run and (by_name.get("device_execution") or {}).get("status") == "completed",
        "report_done": (by_name.get("report_generate") or {}).get("status") == "completed",
    }

    is_full_e2e = job_type == "end_to_end" or len(stages) >= len(WORKFLOW_STAGES)
    if is_full_e2e:
        blockers: list[str] = []
        if unresolved_nav > 0:
            blockers.append(f"{unresolved_nav} unresolved nav flow(s)")
        if open_clarifications > 0:
            blockers.append(f"{open_clarifications} pending QA clarification(s)")
        if mapped_locators == 0:
            blockers.append("0 mapped Figma/developer locators")
        if not has_run:
            blockers.append("no physical device execution yet")
        if blockers:
            status = "awaiting_qa_clarification" if open_clarifications > 0 else "partially_completed"
            return (
                status,
                f"Preparation stages finished; end-to-end execution not complete ({'; '.join(blockers)}).",
                milestones,
            )
        return ("completed", "End-to-end workflow completed including physical device execution and reports.", milestones)

    # Single-stage or partial pipeline job: still report honestly if blockers remain
    stage_names = [s.get("name") for s in stages]
    if stage_names == ["navigation_resolve"] and unresolved_nav > 0:
        return (
            "partially_completed",
            f"Navigation stage ran: {ctx.get('resolved_nav_edges', 0)} resolved, {unresolved_nav} unresolved (QA clarification needed).",
            milestones,
        )
    if stage_names == ["locator_readiness"] and verified_locators == 0:
        return (
            "partially_completed",
            f"Locator audit complete: 0 runtime-verified ({tiers.get('figma_extracted', 0)} Figma-extracted, {tiers.get('mapped', 0)} mapped).",
            milestones,
        )
    if stage_names == ["script_validate"]:
        return ("completed", "Static syntax & semantic validation completed (not runtime device execution).", milestones)
    return ("completed", f"Stage job completed ({', '.join(str(x) for x in stage_names)}).", milestones)


def serialize_workflow_job(row: WorkflowJob) -> dict[str, Any]:
    stages = _loads(row.stages_json, [])
    context = _loads(row.context_json, {})
    gate = _loads(row.gate_json, None)
    completed = sum(1 for s in stages if s.get("status") in {"completed", "skipped"})
    total = len(stages) or 1
    return {
        "job_id": row.job_id,
        "project_id": row.project_id,
        "job_type": row.job_type,
        "status": row.status,
        "current_stage": row.current_stage,
        "current_step": row.current_stage,  # legacy alias
        "progress_pct": round((completed / total) * 100, 1),
        "stages": stages,
        "steps": stages,  # legacy alias
        "context": context,
        "milestones": context.get("milestones") or {},
        "gate": gate,
        "blocker": gate,  # legacy alias
        "idempotency_key": row.idempotency_key,
        "message": row.message,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _find_active_duplicate(
    db: Session,
    project_id: int,
    *,
    job_type: str,
    idempotency_key: str | None = None,
) -> WorkflowJob | None:
    if idempotency_key:
        hit = db.scalar(
            select(WorkflowJob).where(
                WorkflowJob.project_id == project_id,
                WorkflowJob.idempotency_key == idempotency_key,
                WorkflowJob.status.in_(("pending", "running", "paused")),
            )
        )
        if hit:
            return hit
    return db.scalar(
        select(WorkflowJob).where(
            WorkflowJob.project_id == project_id,
            WorkflowJob.job_type == job_type,
            WorkflowJob.status.in_(("pending", "running")),
        )
    )


def get_workflow_job(db: Session, project_id: int, job_id: str) -> dict[str, Any] | None:
    row = db.scalar(
        select(WorkflowJob).where(WorkflowJob.project_id == project_id, WorkflowJob.job_id == job_id)
    )
    return serialize_workflow_job(row) if row else None


def list_workflow_jobs(
    db: Session,
    project_id: int,
    *,
    limit: int = 30,
) -> list[dict[str, Any]]:
    rows = list(
        db.scalars(
            select(WorkflowJob)
            .where(WorkflowJob.project_id == project_id)
            .order_by(WorkflowJob.created_at.desc())
            .limit(limit)
        ).all()
    )
    return [serialize_workflow_job(r) for r in rows]


def start_workflow_job(
    db: Session,
    project: Project,
    *,
    stages: list[str] | None = None,
    context: dict[str, Any] | None = None,
    job_type: str = "end_to_end",
    idempotency_key: str | None = None,
    created_by: str | None = None,
    run_async: bool = True,
) -> dict[str, Any]:
    """Start a persistent end-to-end or single-stage workflow job with duplicate-job guard."""
    dup = _find_active_duplicate(db, project.id, job_type=job_type, idempotency_key=idempotency_key)
    if dup is not None:
        raise DuplicateWorkflowJobError(
            f"An active '{job_type}' workflow job ({dup.job_id}) is already {dup.status} for this project",
            existing_job_id=dup.job_id,
        )

    selected_stages = [s for s in (stages or list(WORKFLOW_STAGES)) if s in WORKFLOW_STAGES]
    if not selected_stages:
        raise ValueError(f"No valid workflow stages requested; valid stages: {list(WORKFLOW_STAGES)}")

    stage_rows = [
        {"name": name, "status": "pending", "message": None, "result": None}
        for name in selected_stages
    ]
    ctx: dict[str, Any] = {
        "project_id": project.id,
        "project_slug": project.slug,
        "platform": "android",
        "allow_live_figma": False,
        "pause_at_approval_gate": True,
        "pause_on_blockers": False,
        "require_verified_locators": False,
        "authorize_device": False,
        "approved_gates": [],
        **(context or {}),
    }
    job = WorkflowJob(
        job_id=str(uuid.uuid4()),
        project_id=project.id,
        job_type=job_type,
        status="running",
        current_stage=selected_stages[0],
        stages_json=_dumps(stage_rows),
        context_json=_dumps(ctx),
        gate_json=None,
        idempotency_key=idempotency_key,
        message=f"Workflow job started ({len(selected_stages)} stage(s))",
        created_by=created_by,
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    job_id = job.job_id

    if run_async:
        t = threading.Thread(
            target=_execute_workflow_job,
            args=(job_id,),
            daemon=True,
            name=f"workflow-{job_id[:8]}",
        )
        t.start()
        return serialize_workflow_job(job)

    _execute_workflow_job(job_id, external_db=db)
    db.refresh(job)
    return serialize_workflow_job(job)


def resume_workflow_job(
    db: Session,
    project_id: int,
    job_id: str,
    *,
    context_updates: dict[str, Any] | None = None,
    run_async: bool = True,
) -> dict[str, Any]:
    job = db.scalar(
        select(WorkflowJob).where(WorkflowJob.project_id == project_id, WorkflowJob.job_id == job_id)
    )
    if not job:
        raise LookupError(f"Workflow job {job_id} not found")
    if job.status not in {"paused", "failed"}:
        return serialize_workflow_job(job)

    ctx = _loads(job.context_json, {})
    if context_updates:
        ctx.update(context_updates)
    job.context_json = _dumps(ctx)
    job.status = "running"
    job.gate_json = None
    job.message = "Resuming workflow job"
    db.commit()

    if run_async:
        t = threading.Thread(
            target=_execute_workflow_job,
            args=(job_id,),
            daemon=True,
            name=f"workflow-{job_id[:8]}",
        )
        t.start()
        db.refresh(job)
        return serialize_workflow_job(job)

    _execute_workflow_job(job_id, external_db=db)
    db.refresh(job)
    return serialize_workflow_job(job)


def approve_workflow_gate(
    db: Session,
    project_id: int,
    job_id: str,
    *,
    approve_draft_cases: bool = False,
    authorize_device: bool = False,
    device_udid: str | None = None,
    app_build_path: str | None = None,
    user_email: str | None = None,
    resume: bool = True,
    run_async: bool = True,
) -> dict[str, Any]:
    job = db.scalar(
        select(WorkflowJob).where(WorkflowJob.project_id == project_id, WorkflowJob.job_id == job_id)
    )
    if not job:
        raise LookupError(f"Workflow job {job_id} not found")
    gate = _loads(job.gate_json, None) or {}
    ctx = _loads(job.context_json, {})
    approved = set(ctx.get("approved_gates") or [])
    if gate.get("kind"):
        approved.add(str(gate["kind"]))
    ctx["approved_gates"] = sorted(approved)

    if approve_draft_cases:
        approve_test_cases(
            db,
            project_id,
            case_ids=ctx.get("case_ids") or None,
            approve_all_drafts=not bool(ctx.get("case_ids")),
            status="approved",
            user_email=user_email,
        )
        approved.add("test_case_approval")
        ctx["approved_gates"] = sorted(approved)
    if authorize_device:
        ctx["authorize_device"] = True
        approved.add("device_execution_authorization")
        ctx["approved_gates"] = sorted(approved)
    if device_udid:
        ctx["device_udid"] = device_udid
    if app_build_path:
        ctx["app_build_path"] = app_build_path

    # Mark paused stage ready to re-evaluate or complete
    stages = _loads(job.stages_json, [])
    for st in stages:
        if st.get("status") == "paused":
            if st["name"] == "test_cases_generate":
                st["status"] = "completed"
                st["message"] = f"Approval gate cleared by {user_email or 'user'}"
            elif st["name"] in {"locator_readiness", "script_validate"}:
                st["status"] = "completed"
                st["message"] = f"Gate acknowledged by {user_email or 'user'}"
            else:
                st["status"] = "pending"
    job.stages_json = _dumps(stages)
    job.context_json = _dumps(ctx)
    job.gate_json = None
    db.commit()

    if resume:
        return resume_workflow_job(db, project_id, job_id, run_async=run_async)
    db.refresh(job)
    return serialize_workflow_job(job)


def cancel_workflow_job(db: Session, project_id: int, job_id: str) -> dict[str, Any]:
    job = db.scalar(
        select(WorkflowJob).where(WorkflowJob.project_id == project_id, WorkflowJob.job_id == job_id)
    )
    if not job:
        raise LookupError(f"Workflow job {job_id} not found")
    if job.status in {"completed", "cancelled"}:
        return serialize_workflow_job(job)
    job.status = "cancelled"
    job.message = "Cancelled by user"
    job.gate_json = None
    db.commit()
    db.refresh(job)
    return serialize_workflow_job(job)


def _save_job(db: Session, job: WorkflowJob, stages: list[dict[str, Any]], ctx: dict[str, Any]) -> None:
    job.stages_json = _dumps(stages)
    job.context_json = _dumps(ctx)
    db.commit()


def _pause_at_gate(
    db: Session,
    job: WorkflowJob,
    stages: list[dict[str, Any]],
    ctx: dict[str, Any],
    stage: dict[str, Any],
    gate: dict[str, Any],
) -> None:
    stage["status"] = "paused"
    stage["message"] = gate.get("message")
    job.status = "paused"
    job.current_stage = stage["name"]
    job.gate_json = _dumps(gate)
    job.message = gate.get("message")
    _save_job(db, job, stages, ctx)


def _execute_workflow_job(job_id: str, *, external_db: Session | None = None) -> None:
    own_session = external_db is None
    db = external_db or SessionLocal()
    try:
        job = db.get(WorkflowJob, job_id)
        if not job:
            return
        project = db.get(Project, job.project_id)
        if not project:
            job.status = "failed"
            job.message = "Project not found"
            db.commit()
            return

        stages: list[dict[str, Any]] = _loads(job.stages_json, [])
        ctx: dict[str, Any] = _loads(job.context_json, {})
        approved_gates = set(ctx.get("approved_gates") or [])
        platform = str(ctx.get("platform") or "android")

        for st in stages:
            db.refresh(job)
            if job.status == "cancelled":
                return
            if st.get("status") in {"completed", "skipped"}:
                continue

            name = st["name"]
            st["status"] = "running"
            st["message"] = f"Running {name}…"
            job.status = "running"
            job.current_stage = name
            job.message = f"Running {name}"
            _save_job(db, job, stages, ctx)

            try:
                if name == "figma_fetch":
                    export_path = ctx.get("figma_export_path")
                    if ctx.get("allow_live_figma") and (ctx.get("figma_url") or project.figma_file_url or project.figma_file_key):
                        res = fetch_figma_file(
                            db,
                            project,
                            file_url=ctx.get("figma_url"),
                            force_live_fetch=bool(ctx.get("force_live_figma")),
                        )
                        if (not res.get("ok")) and (
                            res.get("mode") == "rate_limited" or res.get("data_source") in {"rate_limited", "blocked"}
                        ):
                            _pause_at_gate(
                                db,
                                job,
                                stages,
                                ctx,
                                st,
                                {
                                    "kind": "figma_rate_limited",
                                    "stage": name,
                                    "message": res.get("message") or "Figma API rate-limited; import JSON or retry later.",
                                },
                            )
                            return
                        if not res.get("ok") or not res.get("export_path"):
                            _pause_at_gate(db, job, stages, ctx, st, {
                                "kind": "figma_fetch_failed", "stage": name,
                                "message": res.get("message") or "No valid Figma snapshot was returned.",
                            })
                            return
                        ingested = ingest_figma_export(db, project.id, project_slug=project.slug,
                            path=str(res["export_path"]), seed_nav_flows=True)
                        ctx["figma_version_id"] = ingested.get("figma_version_id")
                        st["result"] = {**res, "ingest": ingested}
                    elif export_path:
                        res = ingest_figma_export(
                            db,
                            project.id,
                            project_slug=project.slug,
                            path=str(export_path),
                            seed_nav_flows=True,
                        )
                        ctx["figma_version_id"] = res.get("figma_version_id")
                        st["result"] = {
                            "screens_upserted": res.get("screens_upserted"),
                            "elements_upserted": res.get("elements_upserted"),
                            "id_report": res.get("id_report"),
                        }
                    else:
                        # Reuse already-ingested screens in SQLite
                        sc_ids = list(
                            db.scalars(select(Screen.id).where(Screen.project_id == project.id)).all()
                        )
                        if not sc_ids:
                            _pause_at_gate(
                                db,
                                job,
                                stages,
                                ctx,
                                st,
                                {
                                    "kind": "figma_source_missing",
                                    "stage": name,
                                    "message": "No screens ingested yet. Import Figma JSON or authorize live Figma fetch, then resume.",
                                },
                            )
                            return
                        st["result"] = {"reused_screens": len(sc_ids)}
                    if not ctx.get("screen_ids"):
                        ctx["screen_ids"] = list(
                            db.scalars(select(Screen.id).where(Screen.project_id == project.id)).all()
                        )
                    st["status"] = "completed"
                    st["message"] = f"Figma stage ready ({len(ctx.get('screen_ids') or [])} screen(s))"

                elif name == "navigation_resolve":
                    rebuilt = rebuild_nav_flows_from_latest_figma(db, project.id)
                    graph = build_nav_flow_graph(db, project.id)
                    ctx["resolved_nav_edges"] = len(graph["edges"])
                    ctx["unresolved_nav_count"] = len(graph["unresolved_connections"])
                    st["result"] = {
                        "rebuild": rebuilt,
                        "resolved_edges": len(graph["edges"]),
                        "unresolved": len(graph["unresolved_connections"]),
                    }
                    st["status"] = "completed"
                    st["message"] = (
                        f"Navigation resolved: {len(graph['edges'])} edge(s), "
                        f"{len(graph['unresolved_connections'])} unresolved"
                    )

                elif name == "test_cases_generate":
                    gen = generate_test_cases(
                        db,
                        project.id,
                        dry_run=False,
                        screen_ids=ctx.get("screen_ids") or None,
                        categories=ctx.get("categories") or ["navigation", "functional", "ui", "additional"],
                        fix_gaps_only=bool(ctx.get("fix_gaps_only", True)),
                    )
                    all_cids = list(
                        db.scalars(
                            select(TestCase.case_id)
                            .where(TestCase.project_id == project.id)
                            .order_by(TestCase.dfd_order, TestCase.serial_no, TestCase.case_id)
                        ).all()
                    )
                    ctx["case_ids"] = ctx.get("case_ids") or all_cids
                    draft_count = (
                        db.query(TestCase)
                        .filter(
                            TestCase.project_id == project.id,
                            (TestCase.approval_status.is_(None)) | (TestCase.approval_status == "draft"),
                        )
                        .count()
                    )
                    st["result"] = {
                        "inserted": gen.get("inserted", 0),
                        "total_cases": len(all_cids),
                        "draft_cases": draft_count,
                    }
                    if (
                        ctx.get("pause_at_approval_gate")
                        and draft_count > 0
                        and "test_case_approval" not in approved_gates
                    ):
                        _pause_at_gate(
                            db,
                            job,
                            stages,
                            ctx,
                            st,
                            {
                                "kind": "test_case_approval",
                                "stage": name,
                                "draft_case_count": draft_count,
                                "message": f"{draft_count} draft test case(s) require approval before continuing.",
                            },
                        )
                        return
                    st["status"] = "completed"
                    st["message"] = f"Test cases ready ({len(all_cids)} total, {gen.get('inserted', 0)} new)"

                elif name == "locator_readiness":
                    disc = discover_and_map(db, project.id, platform=platform)
                    tiers = summarize_locator_tiers(db, project.id, platform=platform)
                    missing = discover_missing_locators(db, project.id, platform=platform)
                    conflicts = detect_locator_conflicts(db, project.id, platform=platform)
                    ctx["locator_tiers"] = tiers["tiers"]
                    ctx["missing_locator_count"] = missing["missing_element_count"]
                    ctx["locator_conflict_count"] = conflicts["conflict_count"]
                    st["result"] = {
                        "tiers": tiers["tiers"],
                        "missing_elements": missing["missing_element_count"],
                        "conflicts": conflicts["conflict_count"],
                        "discover": {"screens_linked": disc.get("screens_linked")},
                    }
                    if (
                        ctx.get("require_verified_locators")
                        and tiers["tiers"]["runtime_verified"] == 0
                        and "locator_verification" not in approved_gates
                    ):
                        _pause_at_gate(
                            db,
                            job,
                            stages,
                            ctx,
                            st,
                            {
                                "kind": "locator_verification",
                                "stage": name,
                                "tiers": tiers["tiers"],
                                "message": "No Runtime Verified locators yet; verify locators on device or acknowledge gate to generate Draft scripts.",
                            },
                        )
                        return
                    st["status"] = "completed"
                    st["message"] = (
                        f"Locators: {tiers['tiers']['runtime_verified']} verified, "
                        f"{tiers['tiers']['mapped']} mapped, {tiers['tiers']['figma_extracted']} Figma-extracted, "
                        f"{conflicts['conflict_count']} conflict(s)"
                    )

                elif name == "script_generate":
                    scripts = generate_scripts(
                        db,
                        project_id=project.id,
                        case_ids=ctx.get("case_ids") or None,
                        platform=platform,
                        bulk_all=not bool(ctx.get("case_ids")),
                    )
                    ctx["script_ids"] = [s.id for s in scripts]
                    st["result"] = {"generated_count": len(scripts), "script_ids": ctx["script_ids"]}
                    st["status"] = "completed"
                    st["message"] = f"Generated {len(scripts)} Appium Python script(s)"

                elif name == "script_validate":
                    val = script_validation_report(
                        db, project.id, platform=platform, script_ids=ctx.get("script_ids") or None
                    )
                    blocked_n = int((val.get("by_readiness") or {}).get("Blocked", 0))
                    st["result"] = val.get("by_readiness") or val
                    if (
                        ctx.get("pause_on_blockers")
                        and blocked_n > 0
                        and "script_blockers" not in approved_gates
                    ):
                        _pause_at_gate(
                            db,
                            job,
                            stages,
                            ctx,
                            st,
                            {
                                "kind": "script_blockers",
                                "stage": name,
                                "blocked_scripts": blocked_n,
                                "message": f"{blocked_n} script(s) are Blocked due to unsupported steps or missing locators.",
                            },
                        )
                        return
                    st["status"] = "completed"
                    st["message"] = f"Validated scripts: {val.get('by_readiness')}"

                elif name == "device_execution":
                    if not ctx.get("authorize_device"):
                        _pause_at_gate(
                            db,
                            job,
                            stages,
                            ctx,
                            st,
                            {
                                "kind": "device_execution_authorization",
                                "stage": name,
                                "platform": platform,
                                "script_ids": ctx.get("script_ids") or [],
                                "message": "Paused at Device Authorization Gate. Select device, verify preflight, and explicitly authorize live device execution to proceed.",
                            },
                        )
                        return
                    run_res = start_script_adapter_execution(
                        db,
                        project_id=project.id,
                        platform=platform,
                        case_ids=ctx.get("case_ids") or None,
                        script_ids=ctx.get("script_ids") or None,
                        device_udid=ctx.get("device_udid"),
                        appium_url=ctx.get("appium_url"),
                        app_package=ctx.get("app_package"),
                        app_build_path=ctx.get("app_build_path"),
                        bundle_id=ctx.get("bundle_id"),
                        allow_draft=bool(ctx.get("allow_draft", False)),
                        authorize_device=True,
                        run_async=False,
                    )
                    ctx["run_id"] = run_res.get("run_id")
                    st["result"] = run_res
                    st["status"] = "completed"
                    st["message"] = f"Execution completed (run_id={ctx['run_id']})"

                elif name == "report_generate":
                    cov = coverage_report(db, project.id)
                    loc_rep = locator_report(db, project.id)
                    scr_rep = script_validation_report(db, project.id, platform=platform)
                    exec_links: dict[str, Any] = {}
                    run_id = ctx.get("run_id")
                    if run_id:
                        ex = db.scalar(
                            select(Execution).where(Execution.project_id == project.id, Execution.run_id == run_id)
                        )
                        if ex:
                            exec_links = {
                                "run_id": ex.run_id,
                                "html": f"/api/execution/{ex.run_id}/report/html",
                                "excel": f"/api/execution/{ex.run_id}/report/excel",
                                "junit": f"/api/execution/{ex.run_id}/report/junit",
                            }
                    ctx["report_links"] = {
                        "coverage_csv": "/api/reports/coverage/download?format=csv",
                        "locators_csv": "/api/reports/locators/download?format=csv",
                        "scripts_csv": "/api/reports/scripts/download?format=csv",
                        "execution": exec_links or None,
                    }
                    st["result"] = {
                        "coverage_dimensions": cov.get("dimensions"),
                        "locator_total": loc_rep.get("total"),
                        "script_readiness": scr_rep.get("by_readiness"),
                        "execution_reports": exec_links or None,
                    }
                    st["status"] = "completed"
                    st["message"] = "Reports compiled and ready for download"

            except Exception as exc:  # noqa: BLE001
                db.rollback()
                job = db.get(WorkflowJob, job_id)
                if not job:
                    return
                st["status"] = "failed"
                st["message"] = str(exc)
                job.status = "failed"
                job.gate_json = _dumps({"kind": "error", "stage": name, "message": str(exc)})
                job.message = f"Workflow failed at {name}: {exc}"
                _save_job(db, job, stages, ctx)
                return

            _save_job(db, job, stages, ctx)

        from app.models import QAClarification

        ctx["open_clarification_count"] = (
            db.query(QAClarification)
            .filter(QAClarification.project_id == project.id, QAClarification.status == "open")
            .count()
        )
        final_status, final_message, milestones = _compute_honest_final_status(job.job_type, stages, ctx)
        ctx["milestones"] = milestones
        job.status = final_status
        job.current_stage = None
        job.gate_json = None
        job.message = final_message
        _save_job(db, job, stages, ctx)
        invalidate_dashboard_cache(project.id)
    finally:
        if own_session:
            db.close()


# ---------------------------------------------------------------------------
# Backwards-compatible legacy /api/figma/pipeline/* wrappers
# ---------------------------------------------------------------------------


def get_pipeline_job(job_id: str) -> dict[str, Any] | None:
    with SessionLocal() as db:
        row = db.get(WorkflowJob, job_id)
        if row:
            return serialize_workflow_job(row)
    path = PIPELINE_DIR / f"{job_id}.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def list_pipeline_jobs(project_id: int | None = None, *, limit: int = 20) -> list[dict[str, Any]]:
    with SessionLocal() as db:
        stmt = select(WorkflowJob).order_by(WorkflowJob.created_at.desc()).limit(limit)
        if project_id is not None:
            stmt = stmt.where(WorkflowJob.project_id == project_id)
        return [serialize_workflow_job(r) for r in db.scalars(stmt).all()]


def start_pipeline_job(
    db: Session,
    project: Project,
    *,
    path: str | None = None,
    include_generate_dry_run: bool = True,
    resume_job_id: str | None = None,
    run_async: bool = True,
) -> dict[str, Any]:
    """Legacy wrapper delegating to DB-backed persistent WorkflowJob."""
    if resume_job_id:
        return resume_workflow_job(db, project.id, resume_job_id, run_async=run_async)
    stages = ["figma_fetch", "navigation_resolve", "locator_readiness"]
    if include_generate_dry_run:
        stages.append("test_cases_generate")
    return start_workflow_job(
        db,
        project,
        stages=stages,
        context={
            "figma_export_path": path,
            "pause_at_approval_gate": False,
        },
        job_type="figma_pipeline",
        run_async=run_async,
    )
