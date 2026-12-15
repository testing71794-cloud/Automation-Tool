"""AI Configuration (admin) + contextual AI actions, module suggestions and async AI jobs."""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes import current_project
from app.auth.deps import enforce_route_auth, get_current_user
from app.database import get_db
from app.models import AiJob, AiRequest, Project, User
from app.services.ai import config_store
from app.services.ai.errors import AiError
from app.services.ai.providers import CursorProvider
from app.services.dashboard_cache import invalidate_dashboard_cache

logger = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(enforce_route_auth)])


@router.get("/ai/config")
def get_ai_config(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {**config_store.public_config(db), "cursor_sdk_installed": CursorProvider.sdk_installed()}


@router.put("/ai/config")
def put_ai_config(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db),
                  user: User = Depends(get_current_user)) -> dict[str, Any]:
    try:
        config_store.update_config(db, payload, user.email)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return get_ai_config(db)


@router.put("/ai/credentials/{provider}")
def put_ai_credential(provider: str, payload: dict[str, Any] = Body(...), db: Session = Depends(get_db),
                      user: User = Depends(get_current_user)) -> dict[str, Any]:
    try:
        config_store.save_provider_key(db, provider, str(payload.get("api_key") or ""), user.email)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return get_ai_config(db)


@router.delete("/ai/credentials/{provider}")
def delete_ai_credential(provider: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict[str, Any]:
    if provider != "cursor":
        raise HTTPException(400, "Only Cursor is supported as the AI provider.")
    config_store.clear_provider_key(db, provider, user.email)
    return get_ai_config(db)


@router.post("/ai/test-connection")
def post_ai_test_connection(payload: dict[str, Any] = Body(default_factory=dict), db: Session = Depends(get_db),
                            user: User = Depends(get_current_user)) -> dict[str, Any]:
    """Cursor: identity + model catalog (no agent run, no model tokens)."""
    provider = str(payload.get("provider") or "cursor")
    if provider != "cursor":
        raise HTTPException(400, "Only Cursor is supported as the AI provider.")
    key, source = config_store.provider_key(db, "cursor")
    row = AiRequest(project_id=None, module="settings", task="test_connection_cursor", provider="cursor",
                    status="pending", actor=user.email)
    try:
        info = CursorProvider(key).test_connection()
        row.status = "ok"
        result = {"ok": True, "provider": "cursor", "key_source": source, "api_key_name": info["api_key_name"],
                  "models": info["models"], "tokens_consumed": 0,
                  "message": f"Connected to Cursor ({len(info['models'])} models available to this key)."}
    except AiError as exc:
        row.status, row.error_code, row.error_message = "failed", exc.code, str(exc)[:500]
        result = {"ok": False, "provider": "cursor", "key_source": source, "error_code": exc.code, "message": str(exc)[:500]}
    except Exception as exc:  # noqa: BLE001 — never surface raw SDK exceptions or the key
        from app.services.ai.guard import scrub_text

        msg = scrub_text(str(exc).replace(key or "\x00", "<redacted>"), 300)
        msg = f"Cursor SDK call failed ({type(exc).__name__}): {msg}"
        row.status, row.error_code, row.error_message = "failed", "provider_error", msg
        result = {"ok": False, "provider": "cursor", "key_source": source, "error_code": "provider_error", "message": msg}
    db.add(row)
    db.commit()
    return result


@router.get("/ai/models")
def get_ai_models(db: Session = Depends(get_db)) -> dict[str, Any]:
    key, _ = config_store.provider_key(db, "cursor")
    preferred = {
        "id": config_store.PREFERRED_MODEL,
        "display_name": "Composer 2.5 (Preferred)",
        "description": "Preferred Cursor-native model; automatically falls back to other available Cursor models on limit.",
    }
    auto = {
        "id": config_store.AUTO_MODEL,
        "display_name": "Auto — Composer 2.5 / Best Available Cursor Model",
        "description": "Prefers Composer 2.5 when available and switches to the next listed Cursor model on quota.",
    }
    if not key:
        return {"source": "unavailable", "models": [preferred, auto], "message": "Configure a Cursor API key to list models."}
    try:
        models = CursorProvider(key).list_models()
    except AiError as exc:
        return {"source": "error", "models": [preferred, auto], "message": str(exc)[:300]}
    models = [m for m in models if m["id"] not in ("auto-smart", "default")]
    if not any(m["id"] == config_store.PREFERRED_MODEL for m in models):
        models = [preferred, *models]
    return {"source": "Cursor.models.list()", "models": [auto, *models]}


@router.get("/ai/availability")
def get_ai_availability(module: str = Query(...), db: Session = Depends(get_db)) -> dict[str, Any]:
    return config_store.module_availability(db, module)


@router.get("/ai/usage")
def get_ai_usage(scope: str = "project", project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.ai.service import usage_summary

    return {"scope": scope, "project_id": project.id if scope == "project" else None,
            **usage_summary(db, project.id if scope == "project" else None)}


@router.get("/ai/requests")
def get_ai_requests(limit: int = 50, status: str | None = None, project: Project = Depends(current_project),
                    db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.ai.service import serialize_request

    stmt = select(AiRequest).where((AiRequest.project_id == project.id) | (AiRequest.project_id.is_(None)))
    if status:
        stmt = stmt.where(AiRequest.status == status)
    rows = db.scalars(stmt.order_by(AiRequest.id.desc()).limit(max(1, min(limit, 200)))).all()
    return {"items": [serialize_request(r) for r in rows]}


_ACTIONS = {"review_test_cases", "improve_test_cases", "fix_coverage_gaps", "suggest_resolution", "validate_script", "analyse_failure", "generate_summary",
            "analyse_locator_mismatch", "explain_issue", "analyse_dfd"}


@router.post("/ai/analyse")
def post_ai_analyse(payload: dict[str, Any] = Body(...), project: Project = Depends(current_project),
                    db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict[str, Any]:
    from app.services.ai import modules as m

    from app.services.ai import cancellation

    action = str(payload.get("action") or "")
    if action not in _ACTIONS:
        raise HTTPException(400, f"Unknown AI action '{action}'")
    token = str(payload.get("client_token") or "")[:80] or None
    with cancellation.register(token, project.id):
        res = _run_ai_action(m, action, payload, project, db, user)
    res["action"] = action
    return res


@router.post("/ai/analyse/cancel")
def post_ai_analyse_cancel(payload: dict[str, Any] = Body(...), project: Project = Depends(current_project)) -> dict[str, Any]:
    from app.services.ai import cancellation

    token = str(payload.get("client_token") or "")
    return {"cancelled": bool(token) and cancellation.cancel(token, project.id)}


def _run_ai_action(m: Any, action: str, payload: dict[str, Any], project: Project, db: Session, user: User) -> dict[str, Any]:
    try:
        if action == "review_test_cases":
            sid = payload.get("screen_id")
            raw_cids = payload.get("case_ids")
            cids = [str(c) for c in raw_cids] if isinstance(raw_cids, list) and raw_cids else None
            plat = str(payload.get("platform") or "android")
            res = m.review_test_cases(db, project.id, screen_id=int(sid) if sid else None, case_ids=cids, platform=plat, actor=user.email)
        elif action == "improve_test_cases":
            sid = payload.get("screen_id")
            raw_cids = payload.get("case_ids")
            cids = [str(c) for c in raw_cids] if isinstance(raw_cids, list) and raw_cids else None
            plat = str(payload.get("platform") or "android")
            res = m.improve_test_cases(db, project.id, screen_id=int(sid) if sid else None, case_ids=cids, platform=plat, actor=user.email)
        elif action == "fix_coverage_gaps":
            sid = payload.get("screen_id")
            res = m.fix_coverage_gaps(
                db,
                project.id,
                screen_id=int(sid) if sid else None,
                use_ai=bool(payload.get("use_ai", True)),
                platform=str(payload.get("platform") or "android"),
                actor=user.email,
            )
        elif action == "validate_script":
            res = m.validate_script(db, project.id, int(payload["script_id"]), actor=user.email)
        elif action == "analyse_failure":
            res = m.analyse_failure(db, project.id, int(payload["result_id"]), force_ai=bool(payload.get("force_ai")), actor=user.email)
        elif action == "generate_summary":
            eid = payload.get("execution_id")
            res = m.generate_report_summary(db, project.id, execution_id=int(eid) if eid else None, actor=user.email)
        elif action == "analyse_dfd":
            res = m.analyse_dfd(db, project.id, int(payload["version_id"]), actor=user.email)
        elif action == "analyse_locator_mismatch":
            res = m.analyse_locator_mismatch(db, project.id, int(payload["locator_id"]), actor=user.email)
        else:
            res = m.explain_issue(db, project.id, context_module=str(payload.get("context_module") or "portal"),
                                  title=str(payload.get("title") or ""), details=str(payload.get("details") or ""), actor=user.email)
    except KeyError as exc:
        raise HTTPException(400, f"Missing field {exc}") from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 — return actionable sanitized detail instead of opaque HTTP 500
        from app.services.ai.guard import scrub_text

        logger.exception("AI action '%s' failed for project %s", action, getattr(project, "id", None))
        detail = scrub_text(str(exc), 300) or type(exc).__name__
        raise HTTPException(500, f"AI action '{action}' failed ({type(exc).__name__}): {detail}") from exc
    return res


@router.get("/ai/module-suggestions")
def get_module_suggestions(module: str | None = None, status: str | None = None, project: Project = Depends(current_project),
                           db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.ai.modules import list_module_suggestions

    items = list_module_suggestions(db, project.id, module=module, status=status)
    return {"total": len(items), "items": items}


@router.post("/ai/module-suggestions/{suggestion_id}/decide")
def post_module_suggestion_decide(suggestion_id: int, payload: dict[str, Any] = Body(...),
                                  project: Project = Depends(current_project), db: Session = Depends(get_db),
                                  user: User = Depends(get_current_user)) -> dict[str, Any]:
    from app.services.ai.modules import decide_module_suggestion

    try:
        res = decide_module_suggestion(db, project.id, suggestion_id, action=str(payload.get("action") or ""),
                                       payload=payload.get("payload"), actor=user.email)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    invalidate_dashboard_cache(project.id)
    return res


@router.post("/ai/jobs")
def post_ai_job(payload: dict[str, Any] = Body(...), project: Project = Depends(current_project),
                db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict[str, Any]:
    from app.services.ai import jobs

    task = str(payload.get("task") or "")
    avail = config_store.module_availability(db, jobs.TASKS[task][0]) if task in jobs.TASKS else None
    if avail is None:
        raise HTTPException(400, f"Unknown AI job task '{task}'")
    if not avail["available"]:
        raise HTTPException(409, avail["reason"])
    try:
        job = jobs.create_job(db, project.id, task, items=[int(x) for x in payload.get("items") or []] or None, actor=user.email)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    jobs.start_job(job.id, inline=bool(payload.get("inline")))
    db.refresh(job)
    return jobs.serialize_job(job)


@router.get("/ai/jobs")
def get_ai_jobs(project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.ai.jobs import serialize_job

    rows = db.scalars(select(AiJob).where(AiJob.project_id == project.id).order_by(AiJob.id.desc()).limit(50)).all()
    return {"items": [serialize_job(j) for j in rows]}


@router.get("/ai/jobs/{job_id}")
def get_ai_job(job_id: int, project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.ai.jobs import serialize_job

    job = db.get(AiJob, job_id)
    if job is None or job.project_id != project.id:
        raise HTTPException(404, "AI job not found")
    return serialize_job(job)


@router.post("/ai/jobs/{job_id}/cancel")
def post_ai_job_cancel(job_id: int, project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.ai import jobs

    try:
        return jobs.serialize_job(jobs.cancel_job(db, project.id, job_id))
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/ai/jobs/{job_id}/resume")
def post_ai_job_resume(job_id: int, payload: dict[str, Any] = Body(default_factory=dict),
                       project: Project = Depends(current_project), db: Session = Depends(get_db)) -> dict[str, Any]:
    from app.services.ai import jobs

    try:
        job = jobs.resume_job(db, project.id, job_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    jobs.start_job(job.id, inline=bool(payload.get("inline")))
    db.refresh(job)
    return jobs.serialize_job(job)
