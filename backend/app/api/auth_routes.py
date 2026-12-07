from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.passwords import hash_password, verify_password
from app.auth.service import (
    accessible_project_ids,
    effective_role_slug,
    is_platform_admin,
    membership_role_slug,
    role_label,
)
from app.database import get_db
from app.models import Project, ProjectMembership, Role, User
from app.schemas import (
    AuthLoginRequest,
    AuthSessionOut,
    ProjectMembershipCreate,
    ProjectMembershipOut,
    ProjectMembershipUpdate,
    RoleOut,
    UserCreate,
    UserOut,
    UserUpdate,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _user_out(db: Session, user: User) -> UserOut:
    platform_slug = None
    if user.platform_role_id:
        role = db.get(Role, user.platform_role_id)
        platform_slug = role.slug if role else None
    return UserOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        is_active=user.is_active,
        platform_role=role_label(platform_slug) if platform_slug else None,
        platform_role_slug=platform_slug,
        created_at=user.created_at,
    )


@router.post("/login", response_model=AuthSessionOut)
def login(
    payload: AuthLoginRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> AuthSessionOut:
    email = payload.email.strip().lower()
    user = db.scalar(select(User).where(func.lower(User.email) == email))
    if not user or not user.is_active or not verify_password(payload.password, user.password_hash):
        raise HTTPException(401, "Invalid email or password")
    request.session["user_id"] = user.id
    active = db.scalar(select(Project).where(Project.is_active.is_(True)))
    role_slug = effective_role_slug(db, user, active.id if active else None)
    return AuthSessionOut(user=_user_out(db, user), role_slug=role_slug, role_label=role_label(role_slug or ""))


@router.post("/logout")
def logout(request: Request) -> dict[str, str]:
    request.session.clear()
    return {"status": "ok"}


@router.get("/me", response_model=AuthSessionOut)
def me(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> AuthSessionOut:
    active = db.scalar(select(Project).where(Project.is_active.is_(True)))
    role_slug = effective_role_slug(db, user, active.id if active else None)
    return AuthSessionOut(user=_user_out(db, user), role_slug=role_slug, role_label=role_label(role_slug or ""))


@router.get("/roles", response_model=list[RoleOut])
def list_roles(db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> list[Role]:
    return list(db.scalars(select(Role).order_by(Role.id)).all())


@router.get("/users", response_model=list[UserOut])
def list_users(
    q: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[UserOut]:
    if not is_platform_admin(user, db):
        raise HTTPException(403, "Administrator required")
    stmt = select(User).order_by(User.email)
    rows = list(db.scalars(stmt).all())
    if q and q.strip():
        needle = q.strip().lower()
        rows = [u for u in rows if needle in u.email.lower() or needle in (u.display_name or "").lower()]
    return [_user_out(db, u) for u in rows]


@router.post("/users", response_model=UserOut)
def create_user(
    payload: UserCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> UserOut:
    if not is_platform_admin(user, db):
        raise HTTPException(403, "Administrator required")
    email = payload.email.strip().lower()
    platform_role_id = None
    if payload.platform_role_slug:
        role = db.scalar(select(Role).where(Role.slug == payload.platform_role_slug))
        if not role:
            raise HTTPException(400, "Unknown platform role")
        platform_role_id = role.id
    row = User(
        email=email,
        display_name=payload.display_name.strip() or email,
        password_hash=hash_password(payload.password),
        platform_role_id=platform_role_id,
        is_active=True,
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(400, "User already exists") from exc
    db.refresh(row)
    return _user_out(db, row)


@router.patch("/users/{target_user_id}", response_model=UserOut)
def update_user(
    target_user_id: int,
    payload: UserUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> UserOut:
    if not is_platform_admin(user, db):
        raise HTTPException(403, "Administrator required")
    target = db.get(User, target_user_id)
    if not target:
        raise HTTPException(404, "User not found")
    if payload.display_name is not None:
        target.display_name = payload.display_name.strip() or target.email
    if payload.is_active is not None:
        if target.id == user.id and not payload.is_active:
            raise HTTPException(400, "Cannot deactivate your own active administrator account")
        target.is_active = bool(payload.is_active)
    if payload.platform_role_slug is not None:
        if payload.platform_role_slug == "":
            target.platform_role_id = None
        else:
            role = db.scalar(select(Role).where(Role.slug == payload.platform_role_slug))
            if not role:
                raise HTTPException(400, "Unknown platform role")
            target.platform_role_id = role.id
    if payload.new_password:
        if len(payload.new_password) < 8:
            raise HTTPException(400, "Password must be at least 8 characters")
        target.password_hash = hash_password(payload.new_password)
    db.commit()
    db.refresh(target)
    return _user_out(db, target)


@router.get("/projects/{project_id}/memberships", response_model=list[ProjectMembershipOut])
def list_memberships(
    project_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[ProjectMembershipOut]:
    if not is_platform_admin(user, db) and membership_role_slug(db, user.id, project_id) is None:
        raise HTTPException(403, "Project membership required")
    rows = db.scalars(
        select(ProjectMembership).where(ProjectMembership.project_id == project_id)
    ).all()
    out: list[ProjectMembershipOut] = []
    for row in rows:
        member = db.get(User, row.user_id)
        role = db.get(Role, row.role_id)
        if not member or not role:
            continue
        out.append(
            ProjectMembershipOut(
                id=row.id,
                project_id=row.project_id,
                user_id=row.user_id,
                user_email=member.email,
                user_display_name=member.display_name,
                role_slug=role.slug,
                role_label=role.display_name,
            )
        )
    return out


@router.post("/projects/{project_id}/memberships", response_model=ProjectMembershipOut)
def add_membership(
    project_id: int,
    payload: ProjectMembershipCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> ProjectMembershipOut:
    if not is_platform_admin(user, db):
        raise HTTPException(403, "Administrator required")
    if not db.get(Project, project_id):
        raise HTTPException(404, "Project not found")
    member = db.scalar(select(User).where(func.lower(User.email) == payload.user_email.strip().lower()))
    if not member:
        raise HTTPException(404, "User not found")
    role = db.scalar(select(Role).where(Role.slug == payload.role_slug))
    if not role:
        raise HTTPException(400, "Unknown role")
    row = ProjectMembership(project_id=project_id, user_id=member.id, role_id=role.id)
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(400, "Membership already exists") from exc
    db.refresh(row)
    return ProjectMembershipOut(
        id=row.id,
        project_id=row.project_id,
        user_id=row.user_id,
        user_email=member.email,
        user_display_name=member.display_name,
        role_slug=role.slug,
        role_label=role.display_name,
    )


@router.patch("/projects/{project_id}/memberships/{membership_user_id}", response_model=ProjectMembershipOut)
def update_membership(
    project_id: int,
    membership_user_id: int,
    payload: ProjectMembershipUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> ProjectMembershipOut:
    if not is_platform_admin(user, db):
        raise HTTPException(403, "Administrator required")
    row = db.scalar(
        select(ProjectMembership).where(
            ProjectMembership.project_id == project_id,
            ProjectMembership.user_id == membership_user_id,
        )
    )
    if not row:
        raise HTTPException(404, "Membership not found")
    role = db.scalar(select(Role).where(Role.slug == payload.role_slug))
    if not role:
        raise HTTPException(400, "Unknown role")
    row.role_id = role.id
    db.commit()
    member = db.get(User, row.user_id)
    return ProjectMembershipOut(
        id=row.id,
        project_id=row.project_id,
        user_id=row.user_id,
        user_email=member.email if member else "",
        user_display_name=member.display_name if member else "",
        role_slug=role.slug,
        role_label=role.display_name,
    )


@router.delete("/projects/{project_id}/memberships/{membership_user_id}")
def remove_membership(
    project_id: int,
    membership_user_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, str]:
    if not is_platform_admin(user, db):
        raise HTTPException(403, "Administrator required")
    row = db.scalar(
        select(ProjectMembership).where(
            ProjectMembership.project_id == project_id,
            ProjectMembership.user_id == membership_user_id,
        )
    )
    if not row:
        raise HTTPException(404, "Membership not found")
    db.delete(row)
    db.commit()
    return {"status": "ok"}


@router.get("/accessible-projects", response_model=list[int])
def accessible_projects(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> list[int] | None:
    ids = accessible_project_ids(db, user)
    if ids is None:
        return None
    return ids