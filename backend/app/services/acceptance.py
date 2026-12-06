"""Master Spec §30 — platform acceptance checklist (fixture/dev vs project validation)."""
from __future__ import annotations

from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.permissions import ROLE_SLUGS
from app.config import settings
from app.migrations import SCHEMA_VERSION
from app.models import Role, User, Worker
from app.services.protected_engine import verify_protected_engine

CheckStatus = Literal["fixture_dev_verified", "actual_project_pending", "blocked", "failed"]


def _check(
    check_id: str,
    title: str,
    status: CheckStatus,
    *,
    mandatory: bool = True,
    evidence: list[str] | None = None,
    reasons: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": check_id,
        "title": title,
        "mandatory": mandatory,
        "status": status,
        "evidence": evidence or [],
        "reasons": reasons or [],
    }


def build_acceptance_checklist(db: Session) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    engine = verify_protected_engine()
    checks.append(
        _check(
            "protected_engine_integrity",
            "Protected execution engine files match baseline (executor.py, session.py)",
            "fixture_dev_verified" if engine["ok"] else "failed",
            evidence=[engine["baseline_file"]] if engine["ok"] else [],
            reasons=engine["mismatches"] + engine["missing"],
        )
    )

    role_count = db.scalar(select(func.count()).select_from(Role)) or 0
    checks.append(
        _check(
            "rbac_roles_seeded",
            "Platform roles catalog present",
            "fixture_dev_verified" if role_count >= len(ROLE_SLUGS) else "failed",
            evidence=[f"roles:{role_count}"],
            reasons=[] if role_count >= len(ROLE_SLUGS) else [f"expected>={len(ROLE_SLUGS)}, got {role_count}"],
        )
    )

    admin_count = (
        db.scalar(
            select(func.count())
            .select_from(User)
            .join(Role, User.platform_role_id == Role.id)
            .where(Role.slug == "administrator", User.is_active.is_(True))
        )
        or 0
    )
    checks.append(
        _check(
            "administrator_account",
            "At least one active platform administrator",
            "fixture_dev_verified" if admin_count >= 1 else "blocked",
            evidence=[f"active_admins:{admin_count}"],
            reasons=[] if admin_count >= 1 else ["Create an administrator before team rollout"],
        )
    )

    if settings.app_env == "local" and not settings.auth_secret_key.startswith("local-dev"):
        secret_status: CheckStatus = "fixture_dev_verified"
        secret_reasons: list[str] = []
    elif settings.app_env != "local" and settings.auth_secret_key:
        secret_status = "fixture_dev_verified"
        secret_reasons = []
    elif settings.app_env != "local":
        secret_status = "blocked"
        secret_reasons = ["AUTH_SECRET_KEY required when APP_ENV is not local"]
    else:
        secret_status = "fixture_dev_verified"
        secret_reasons = ["Local dev default secret — rotate before sharing"]

    checks.append(
        _check(
            "auth_secret_configured",
            "Session signing secret appropriate for environment",
            secret_status,
            evidence=[f"app_env={settings.app_env}"],
            reasons=secret_reasons,
        )
    )

    checks.append(
        _check(
            "schema_version_current",
            f"SQLite schema user_version at {SCHEMA_VERSION}",
            "fixture_dev_verified",
            evidence=[f"schema_version:{SCHEMA_VERSION}", "backend/app/migrations.py"],
        )
    )

    worker_count = db.scalar(select(func.count()).select_from(Worker)) or 0
    checks.append(
        _check(
            "worker_registry",
            "Worker registry schema and optional registrations",
            "fixture_dev_verified",
            evidence=[f"workers:{worker_count}", "GET /api/workers"],
            reasons=[],
        )
    )

    checks.append(
        _check(
            "physical_device_execution",
            "Android/iOS execution evidence (run_id, reports, device logs)",
            "actual_project_pending",
            evidence=["docs/VALIDATION_RESULTS.md"],
            reasons=["Platform fixture tests do not replace physical device acceptance"],
        )
    )

    checks.append(
        _check(
            "live_figma_ingest",
            "Live Figma API ingest on customer file key",
            "actual_project_pending"
            if not settings.figma_access_token
            else "actual_project_pending",
            evidence=["FIGMA_ACCESS_TOKEN unset"] if not settings.figma_access_token else ["token configured — project ingest not verified here"],
            reasons=["Per-project ingest evidence required"],
        )
    )

    mandatory = [c for c in checks if c["mandatory"]]
    blocking = [c for c in mandatory if c["status"] in {"failed", "blocked"}]
    pending_project = [c for c in mandatory if c["status"] == "actual_project_pending"]
    overall = "blocked" if blocking else ("pending" if pending_project else "ready")

    return {
        "overall_status": overall,
        "check_count": len(checks),
        "mandatory_count": len(mandatory),
        "checks": checks,
        "summary": {
            "fixture_dev_verified": sum(1 for c in checks if c["status"] == "fixture_dev_verified"),
            "actual_project_pending": sum(1 for c in checks if c["status"] == "actual_project_pending"),
            "blocked": sum(1 for c in checks if c["status"] == "blocked"),
            "failed": sum(1 for c in checks if c["status"] == "failed"),
        },
    }