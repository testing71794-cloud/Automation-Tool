from __future__ import annotations

from sqlalchemy import select

from app.database import SessionLocal
from app.models import Project
from app.services.dashboard import _is_manual_only, build_dashboard
from app.services import reports as reports_mod


def test_manual_only_detection() -> None:
    assert _is_manual_only("Manual-QA", None) is True
    assert _is_manual_only("Manual-Hardware-E2E", None) is True
    assert _is_manual_only("smoke", None) is False
    assert _is_manual_only("regression|locators_verified", None) is False
    assert _is_manual_only(None, "manual only") is True


def test_build_dashboard_honest_metrics_for_active_project() -> None:
    db = SessionLocal()
    try:
        try:
            project = db.scalar(select(Project).where(Project.is_active.is_(True)))
            if project is None:
                project = db.scalar(select(Project).where(Project.id == 1))
        except Exception:
            return  # empty / unmigrated test DB
        if project is None:
            return
        stats = build_dashboard(db, project, platform="android")
        assert stats.total_cases == stats.total
        assert stats.scripts_generated <= stats.total_cases
        assert stats.scripts_syntax_valid <= stats.scripts_generated
        assert stats.locators_verified_cases <= stats.cases_with_locators or stats.cases_with_locators == 0
        assert stats.cases_with_locators <= stats.total_cases
        assert "script_generation_pct" in stats.ratios
        assert "locators_verified_pct" in stats.ratios
        assert stats.meta.get("denominators", {}).get("script_generation_pct")
        # Must not imply scripts == runtime verified
        warnings = " ".join(stats.meta.get("warnings") or []).lower()
        assert "runtime-verified" in warnings
        # coverage_pct is script generation only
        assert abs(stats.coverage_pct - stats.ratios["script_generation_pct"]) < 0.01
    finally:
        db.close()


def test_blocked_reason_helper() -> None:
    class R:
        status = "blocked"
        failure_kind = "missing_locator"
        message = "No verified locator for Print"

    assert "missing_locator" in reports_mod._blocked_reason(R())  # type: ignore[arg-type]
    assert "No verified locator" in reports_mod._blocked_reason(R())  # type: ignore[arg-type]
