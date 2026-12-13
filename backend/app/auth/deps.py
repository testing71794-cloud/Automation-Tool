from __future__ import annotations

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.permissions import PROJECT_SCOPED_PERMS, lookup_route_permission
from app.auth.service import user_can
from app.database import get_db
from app.models import Project, User


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    user_id = request.session.get("user_id")
    if not user_id:
        raise HTTPException(401, "Authentication required")
    user = db.get(User, int(user_id))
    if not user or not user.is_active:
        raise HTTPException(401, "Authentication required")
    return user


def _project_id_for_request(request: Request, db: Session) -> int | None:
    # Resource path determines the authorized project. A conflicting query must
    # never override it or authorize another project's endpoint.
    raw = request.path_params.get("project_id") or request.query_params.get("project_id")
    if raw:
        try:
            return int(raw)
        except ValueError:
            return None
    active = db.scalar(select(Project).where(Project.is_active.is_(True)))
    return active.id if active else None


def enforce_route_auth(
    request: Request,
    db: Session = Depends(get_db),
) -> None:
    path = request.url.path
    prefix = "/api"
    if path.startswith(prefix):
        path = path[len(prefix) :] or "/"
    if request.method == "GET" and path in ("/health", "/health/dependencies"):
        return
    user = get_current_user(request, db)
    perm = lookup_route_permission(request.method, path)
    if perm is False:
        raise HTTPException(403, f"API route not authorized ({request.method} /api{path})")
    if perm is None:
        return
    project_id = _project_id_for_request(request, db)
    if perm in PROJECT_SCOPED_PERMS and project_id is None:
        raise HTTPException(403, "Project scope required")
    if not user_can(db, user, perm, project_id=project_id):
        raise HTTPException(403, "Insufficient permissions")


def require_permission(permission: str):
    def _dep(
        request: Request,
        db: Session = Depends(get_db),
        user: User = Depends(get_current_user),
    ) -> None:
        project_id = _project_id_for_request(request, db)
        if permission in PROJECT_SCOPED_PERMS and project_id is None:
            raise HTTPException(403, "Project scope required")
        if not user_can(db, user, permission, project_id=project_id):
            raise HTTPException(403, "Insufficient permissions")

    return _dep