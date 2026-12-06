from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.permissions import ROLE_DISPLAY, role_has_permission
from app.models import ProjectMembership, Role, User


def is_platform_admin(user: User, db: Session) -> bool:
    if user.platform_role_id is None:
        return False
    role = db.get(Role, user.platform_role_id)
    return role is not None and role.slug == "administrator"


def membership_role_slug(db: Session, user_id: int, project_id: int) -> str | None:
    row = db.scalar(
        select(Role.slug)
        .join(ProjectMembership, ProjectMembership.role_id == Role.id)
        .where(ProjectMembership.user_id == user_id, ProjectMembership.project_id == project_id)
    )
    return row


def effective_role_slug(db: Session, user: User, project_id: int | None) -> str | None:
    if is_platform_admin(user, db):
        return "administrator"
    if project_id is None:
        return None
    return membership_role_slug(db, user.id, project_id)


def user_can(
    db: Session,
    user: User,
    permission: str,
    *,
    project_id: int | None,
) -> bool:
    if not user.is_active:
        return False
    role = effective_role_slug(db, user, project_id)
    if not role:
        return False
    return role_has_permission(role, permission)


def accessible_project_ids(db: Session, user: User) -> list[int] | None:
    """None means all projects (platform administrator)."""
    if is_platform_admin(user, db):
        return None
    rows = db.scalars(
        select(ProjectMembership.project_id).where(ProjectMembership.user_id == user.id)
    ).all()
    return list(rows)


def role_label(slug: str) -> str:
    return ROLE_DISPLAY.get(slug, slug)