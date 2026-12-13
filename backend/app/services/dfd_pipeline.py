"""One-click DFD pipeline: validate → extract → map → compare → (approve) → resolve → AI suggestions.

Upload/replace of a DFD runs this automatically. Questions are resolved from the DFD only when the
version is APPROVED (explicit "Approve this DFD as the navigation source" by a user holding
``dfd:approve``); otherwise the run stops in ``pending_approval`` and resolves nothing. Remaining
open questions get batched/cached Cursor AI suggestions that are never auto-approved. Impacted test
cases are re-validated through NAV-PATH-001 (IDs preserved; changed approved cases go to
re-approval) and only their scripts are regenerated. Figma stays the only locator source.
"""
from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AiSuggestion, DfdNavigationEdge, DfdScreenMapping, DfdVersion, QAClarification

STAGES = ("validate", "extract", "map", "compare", "approve", "resolve", "regenerate", "ai_suggestions", "summary")
AI_MAX_BATCHES = 2

_JOBS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()


class PipelineCancelled(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _mapping_counts(db: Session, version_id: int) -> dict[str, int]:
    counts: dict[str, int] = {}
    for m in db.scalars(select(DfdScreenMapping).where(DfdScreenMapping.version_id == version_id)).all():
        counts[m.status] = counts.get(m.status, 0) + 1
    return counts


def _approved_ids(db: Session, project_id: int) -> set[int]:
    return set(db.scalars(select(QAClarification.id).where(
        QAClarification.project_id == project_id, QAClarification.status == "approved")).all())


def _resolved_since(db: Session, project_id: int, before: set[int]) -> dict[str, Any]:
    """Every question approved during this run (sync KB rule, resolver, NAV-PATH audit), by recorded source."""
    import json

    by_source: dict[str, int] = {}
    ids: list[int] = []
    for q in db.scalars(select(QAClarification).where(
            QAClarification.project_id == project_id, QAClarification.status == "approved")).all():
        if q.id in before:
            continue
        try:
            src = (json.loads(q.answer_meta_json or "{}") or {}).get("resolution_source")
        except ValueError:
            src = None
        src = src or q.approved_by or "Unknown"
        by_source[src] = by_source.get(src, 0) + 1
        ids.append(q.id)
    return {"resolved": len(ids), "by_source": by_source, "resolved_clarification_ids": sorted(ids)}


def _open_summary(db: Session, project_id: int) -> dict[str, Any]:
    open_rows = list(db.scalars(select(QAClarification).where(
        QAClarification.project_id == project_id, QAClarification.status == "open")).all())
    pending = {
        s.clarification_id: s for s in db.scalars(select(AiSuggestion).where(
            AiSuggestion.project_id == project_id, AiSuggestion.status == "pending")).all()
    }
    usable = [q.id for q in open_rows if q.id in pending and (pending[q.id].suggested_answer or "") != "INSUFFICIENT_EVIDENCE"]
    return {
        "open_remaining": len(open_rows),
        "open_with_ai_suggestion": len([q for q in open_rows if q.id in pending]),
        "open_with_usable_ai_suggestion": len(usable),
        "needs_manual_qa": len(open_rows) - len(usable),
    }


def run_dfd_pipeline(
    db: Session,
    project_id: int,
    version_id: int,
    *,
    actor: str,
    approve: bool = False,
    can_approve: bool = False,
    request_ai: bool = True,
    can_suggest: bool = True,
    progress: Callable[[str, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    ai_max_batches: int = AI_MAX_BATCHES,
) -> dict[str, Any]:
    from app.services.dfd_extraction import extract_version
    from app.services.dfd_navigation import approve_version, compare_version, map_version_screens
    from app.services.navigation_resolver import auto_resolve_clarifications
    from app.services.qa_clarifications import sync_qa_clarifications

    def step(stage: str, msg: str) -> None:
        if cancel_check is not None and cancel_check():
            raise PipelineCancelled(stage)
        if progress is not None:
            progress(stage, msg)

    v = db.get(DfdVersion, version_id)
    if v is None or v.project_id != project_id:
        raise LookupError("DFD version not found in this project")
    if approve and not can_approve:
        raise PermissionError("Approving a DFD as the navigation source requires QA Lead / Administrator (dfd:approve).")

    approved_before = _approved_ids(db, project_id)
    out: dict[str, Any] = {"project_id": project_id, "version_id": v.id, "version_no": v.version_no,
                           "sha256": v.sha256, "file_type": v.file_type, "stages": []}
    step("validate", f"Validated {v.filename} ({v.file_type}, SHA-256 {v.sha256[:12]}…)")
    out["stages"].append("validate")

    step("extract", "Extracting navigation (deterministic for JSON/draw.io/SVG; cached AI vision for PNG/JPG)")
    if v.extraction_status != "extracted":
        ext = extract_version(db, v, actor=actor)
        out["extraction"] = {k: ext.get(k) for k in ("status", "method", "message", "edges", "warnings", "ai_tokens", "ai")}
        if ext.get("status") != "extracted":
            out.update(status="extraction_failed", message=ext.get("message") or "Extraction failed")
            return out
    else:
        out["extraction"] = {"status": "extracted", "method": v.extraction_method, "reused": True}
    out["stages"].append("extract")
    out["edges_extracted"] = db.query(DfdNavigationEdge).filter(DfdNavigationEdge.version_id == v.id).count()

    step("map", "Mapping DFD screens to Figma screens (ambiguous/unmapped go to QA)")
    map_version_screens(db, v)
    out["mapping"] = _mapping_counts(db, v.id)
    out["stages"].append("map")

    step("compare", "Comparing DFD with Figma (conflicts become QA questions with both evidences)")
    sync = sync_qa_clarifications(db, project_id)
    cmp = compare_version(db, v, create_questions=True)
    out["comparison"] = {"counts": cmp["counts"], "conflicts": cmp["conflicts"], "questions_created": cmp["questions_created"],
                         "questions_discovered": sync.get("created", 0)}
    out["stages"].append("compare")

    db.refresh(v)
    if approve and v.approval_status != "approved":
        step("approve", f"Approving DFD v{v.version_no} as the navigation source")
        # The explicit QA approval also accepts exact-name mapping suggestions; ambiguous/unmapped stay with QA.
        appr = approve_version(db, v, actor=actor, accept_suggested=True)
        out["approval"] = {"summary": appr["summary"], "message": appr["message"]}
        out["mapping"] = _mapping_counts(db, v.id)
        resolution = appr["auto_resolution"]
        out["stages"].append("approve")
    elif v.approval_status == "approved":
        step("resolve", f"DFD v{v.version_no} is approved — activating newly mapped edges and resolving navigation questions")
        from app.services.dfd_navigation import reapply_approved_version

        out["reapply"] = reapply_approved_version(db, v, actor=actor)["summary"]
        resolution = auto_resolve_clarifications(db, project_id, actor="system:dfd-pipeline")
    else:
        out.update(
            status="pending_approval",
            approval_status=v.approval_status,
            can_approve=can_approve,
            auto_resolution={**_resolved_since(db, project_id, approved_before),
                             "note": "Nothing resolved from the DFD — it is not approved."},
            ai={"status": "skipped", "created": 0, "reason": "DFD pending approval; AI suggestions run after resolution."},
            **_open_summary(db, project_id),
        )
        out["message"] = (
            f"DFD v{v.version_no} extracted ({out['edges_extracted']} edges) and compared with Figma. "
            "Pending approval — no questions were resolved. "
            + ("Click 'Approve & Resolve Questions' to use it as the navigation source." if can_approve
               else "A QA Lead / Administrator must approve it before it can resolve questions.")
        )
        return out
    out["auto_resolution"] = {"resolved": resolution.get("resolved", 0), "by_source": resolution.get("by_source", {}),
                              "resolved_clarification_ids": resolution.get("resolved_clarification_ids", [])}
    out["stages"].append("resolve")
    out["approval_status"] = "approved"

    step("regenerate", "Re-validating impacted test cases (NAV-PATH-001) and regenerating only their scripts")
    from app.services.navigation_completeness import apply_nav_path_rule

    nav = apply_nav_path_rule(db, project_id, actor=actor)
    out["regeneration"] = {
        "cases_checked": nav["total_cases"], "corrected_case_ids": nav["corrected_case_ids"],
        "requires_reapproval_case_ids": nav["requires_reapproval_case_ids"],
        "scripts_regenerated": len(nav["regenerated_scripts"]), "created_clarification_ids": nav["created_clarification_ids"],
        "after": nav["after"],
    }
    out["stages"].append("regenerate")

    if request_ai and can_suggest:
        step("ai_suggestions", "Requesting Cursor AI suggestions for the questions still open (batched, cached)")
        from app.services.qa_ai_suggestions import generate_suggestions

        ai = generate_suggestions(db, project_id, actor=actor, skip_pending=True, max_batches=ai_max_batches,
                                  cancel_check=cancel_check)
        out["ai"] = {k: ai.get(k) for k in ("status", "created", "cached_reused", "batches", "tokens_in", "tokens_out",
                                            "providers", "skipped_by_batch_limit", "message", "errors")}
        out["stages"].append("ai_suggestions")
    else:
        out["ai"] = {"status": "skipped", "created": 0,
                     "reason": "AI suggestions not requested." if not request_ai else "Requires the ai:suggest permission."}

    step("summary", "Summarising")
    out["auto_resolution"] = _resolved_since(db, project_id, approved_before)
    out.update(_open_summary(db, project_id))
    by_src = out["auto_resolution"]["by_source"]
    out["status"] = "completed"
    out["message"] = (
        f"DFD v{v.version_no}: {out['edges_extracted']} edges; {sum(by_src.values())} question(s) auto-resolved"
        + (f" ({', '.join(f'{k}: {n}' for k, n in by_src.items())})" if by_src else "")
        + f"; {out['ai'].get('created', 0)} AI suggestion(s) created (QA approval required); "
        f"{out['needs_manual_qa']} question(s) need manual QA."
    )
    return out


# ---------------------------------------------------------------------------
# Background jobs (in-process; progress polling + cooperative cancel between stages / AI batches)
# ---------------------------------------------------------------------------


def start_pipeline_job(project_id: int, version_id: int, **kwargs: Any) -> dict[str, Any]:
    from app.database import SessionLocal

    existing = running_job_for(project_id, version_id)
    if existing:
        return public_job(existing)
    job_id = uuid.uuid4().hex[:12]
    job = {"job_id": job_id, "project_id": project_id, "version_id": version_id, "status": "running",
           "stage": "queued", "message": "Queued", "log": [], "cancel_requested": False, "result": None,
           "started_at": _now(), "finished_at": None, "stages": list(STAGES)}
    with _LOCK:
        _JOBS[job_id] = job

    def progress(stage: str, msg: str) -> None:
        job["stage"], job["message"] = stage, msg
        job["log"].append({"ts": _now(), "stage": stage, "message": msg})

    def worker() -> None:
        db = SessionLocal()
        try:
            res = run_dfd_pipeline(db, project_id, version_id, progress=progress,
                                   cancel_check=lambda: job["cancel_requested"], **kwargs)
            job["result"] = res
            job["status"] = "cancelled" if (res.get("ai") or {}).get("status") == "cancelled" else res.get("status", "completed")
            job["message"] = res.get("message", "")
        except PipelineCancelled as exc:
            db.rollback()
            job["status"], job["message"] = "cancelled", f"Cancelled before stage '{exc}'. Completed stages were kept."
        except Exception as exc:  # surfaced to the UI, never swallowed
            db.rollback()
            if isinstance(exc, KeyError):
                job["status"] = "failed"
                job["message"] = (
                    f"DFD resolution failed due to a missing or stale reference (ID {exc}). "
                    "Re-run DFD comparison/auto-resolution or verify screen mappings."
                )
            else:
                job["status"], job["message"] = "failed", f"{type(exc).__name__}: {exc}"
        finally:
            job["finished_at"] = _now()
            from app.services.dashboard_cache import invalidate_dashboard_cache

            invalidate_dashboard_cache(project_id)
            db.close()

    threading.Thread(target=worker, name=f"dfd-pipeline-{job_id}", daemon=True).start()
    return public_job(job)


def running_job_for(project_id: int, version_id: int | None = None) -> dict[str, Any] | None:
    """The running pipeline job of a project (optionally of one DFD version), if any."""
    with _LOCK:
        for job in _JOBS.values():
            if job["project_id"] == project_id and job["status"] == "running" and (
                version_id is None or job["version_id"] == version_id
            ):
                return job
    return None


def public_job(job: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in job.items() if k != "cancel_requested"} | {"cancel_requested": job["cancel_requested"]}


def get_job(job_id: str, project_id: int) -> dict[str, Any] | None:
    job = _JOBS.get(job_id)
    if job is None or job["project_id"] != project_id:
        return None
    return public_job(job)


def cancel_job(job_id: str, project_id: int) -> dict[str, Any] | None:
    job = _JOBS.get(job_id)
    if job is None or job["project_id"] != project_id:
        return None
    if job["status"] == "running":
        job["cancel_requested"] = True
        job["message"] = "Cancel requested — stopping after the current step."
    return public_job(job)
