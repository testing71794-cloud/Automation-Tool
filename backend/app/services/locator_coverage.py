from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Element, Locator, Screen, TestCase
from app.services.locator_management import discover_missing_locators


def build_locator_coverage(db: Session, project_id: int, platform: str = "android") -> dict[str, Any]:
    """Authoritative, strictly project-isolated SQLite locator & screen coverage.

    Never reads global legacy cache files from other projects (which previously inflated
    14 Figma screens to 78 tracked screens).
    """
    status_rows = db.execute(
        select(Locator.verification_status, func.count())
        .where(Locator.project_id == project_id, Locator.platform == platform)
        .group_by(Locator.verification_status)
    ).all()
    by_status = {str(status or "unknown"): int(count) for status, count in status_rows}
    total = sum(by_status.values())

    screens_covered = (
        db.scalar(
            select(func.count(func.distinct(Locator.screen_id))).where(
                Locator.project_id == project_id,
                Locator.platform == platform,
                Locator.screen_id.is_not(None),
            )
        )
        or 0
    )

    cases_with_locators = (
        db.scalar(
            select(func.count(func.distinct(Locator.case_id))).where(
                Locator.project_id == project_id,
                Locator.platform == platform,
                Locator.case_id.is_not(None),
                Locator.case_id != "",
            )
        )
        or 0
    )
    cases_with_verified_locators = (
        db.scalar(
            select(func.count(func.distinct(Locator.case_id))).where(
                Locator.project_id == project_id,
                Locator.platform == platform,
                Locator.verification_status == "verified",
                Locator.case_id.is_not(None),
                Locator.case_id != "",
            )
        )
        or 0
    )
    total_cases = (
        db.scalar(select(func.count()).select_from(TestCase).where(TestCase.project_id == project_id)) or 0
    )
    db_screens = (
        db.scalar(select(func.count()).select_from(Screen).where(Screen.project_id == project_id)) or 0
    )
    total_elements = (
        db.scalar(select(func.count()).select_from(Element).where(Element.project_id == project_id)) or 0
    )

    missing_summary = discover_missing_locators(db, project_id, platform=platform)

    return {
        "total": total,
        "by_status": by_status,
        "verified": by_status.get("verified", 0),
        "discovered": by_status.get("discovered", 0),
        "imported": by_status.get("imported", 0),
        "figma_extracted": by_status.get("figma_extracted", 0),
        "invalid": by_status.get("invalid", 0),
        "screens_covered": int(screens_covered),
        "db_screens": int(db_screens),
        "total_elements": int(total_elements),
        "cache_screens": 0,
        "suite_screens": int(db_screens),
        "total_pages": int(db_screens),
        "cases_with_locators": int(cases_with_locators),
        "cases_with_verified_locators": int(cases_with_verified_locators),
        "cases_without_locators": max(0, int(total_cases) - int(cases_with_locators)),
        "missing_element_count": int(missing_summary.get("missing_element_count", 0)),
        "missing_case_key_count": int(missing_summary.get("missing_case_key_count", 0)),
        "total_cases": int(total_cases),
    }
