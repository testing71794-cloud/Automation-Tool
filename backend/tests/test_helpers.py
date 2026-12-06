from __future__ import annotations

from sqlalchemy import func, select

from app.auth.passwords import hash_password
from app.database import SessionLocal
from app.models import Role, User


def ensure_test_admin(email: str = "admin@test.local", password: str = "test-admin-pass") -> None:
    with SessionLocal() as db:
        if db.scalar(select(func.count()).select_from(User)) or 0:
            return
        admin_role = db.scalar(select(Role).where(Role.slug == "administrator"))
        if admin_role is None:
            return
        db.add(
            User(
                email=email,
                display_name="Test Admin",
                password_hash=hash_password(password),
                platform_role_id=admin_role.id,
                is_active=True,
            )
        )
        db.commit()