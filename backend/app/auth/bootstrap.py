"""Optional local-only admin bootstrap — never seeds production credentials."""

from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.passwords import hash_password
from app.config import settings
from app.models import Role, User

log = logging.getLogger(__name__)


def maybe_bootstrap_local_admin(db: Session) -> User | None:
    if settings.app_env != "local":
        return None
    if not settings.local_auth_bootstrap:
        return None
    if not settings.bootstrap_admin_email or not settings.bootstrap_admin_password:
        log.warning(
            "LOCAL_AUTH_BOOTSTRAP is set but BOOTSTRAP_ADMIN_EMAIL/PASSWORD missing; skipping bootstrap"
        )
        return None
    if db.scalar(select(func.count()).select_from(User)) or 0:
        return None

    admin_role = db.scalar(select(Role).where(Role.slug == "administrator"))
    if not admin_role:
        return None

    user = User(
        email=settings.bootstrap_admin_email.strip().lower(),
        display_name="Local bootstrap admin",
        password_hash=hash_password(settings.bootstrap_admin_password),
        platform_role_id=admin_role.id,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    log.warning(
        "LOCAL_AUTH_BOOTSTRAP created administrator %s — rotate password before sharing this environment",
        user.email,
    )
    return user