"""Source-code archive onboarding (LEAVLY) — project-scoped, no Figma."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes import current_project
from app.auth.deps import enforce_route_auth, get_current_user
from app.database import get_db
from app.models import Project, User
from app.services.dashboard_cache import invalidate_dashboard_cache
from app.services.source_code_onboarding import SourceOnboardingError, import_leavly_source

router = APIRouter(dependencies=[Depends(enforce_route_auth)])


@router.get("/source-onboarding/leavly/status")
def leavly_source_status(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if (project.slug or "").lower() != "leavly":
        raise HTTPException(400, "Active project is not LEAVLY")
    from app.models import Element, Locator, NavFlow, QAClarification, Screen, TestCase

    def _cnt(model) -> int:
        return len(db.scalars(select(model).where(model.project_id == project.id)).all())

    return {
        "project_id": project.id,
        "slug": project.slug,
        "counts": {
            "screens": _cnt(Screen),
            "elements": _cnt(Element),
            "locators": _cnt(Locator),
            "test_cases": _cnt(TestCase),
            "qa_clarifications": _cnt(QAClarification),
            "nav_flows": _cnt(NavFlow),
        },
    }


@router.post("/source-onboarding/leavly/import")
def leavly_source_import(
    project: Project = Depends(current_project),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    dry_run: bool = Query(False),
    skip_generation: bool = Query(False),
    generation_preview: bool = Query(False),
) -> dict[str, Any]:
    if (project.slug or "").lower() != "leavly":
        raise HTTPException(400, "Import allowed only for LEAVLY project scope")
    _ = user
    try:
        out = import_leavly_source(
            db,
            project.id,
            dry_run=dry_run,
            generate_cases=not skip_generation,
            run_generation_dry_run=generation_preview,
        )
    except SourceOnboardingError as exc:
        raise HTTPException(400, str(exc)) from exc
    invalidate_dashboard_cache(project.id)
    return out