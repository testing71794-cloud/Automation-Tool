from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import DATA_DIR
from app.models import Locator, Screen, TestCase

CACHE_DIR = DATA_DIR / "suite_build" / "automation_cache"
SCREENS_DIR = CACHE_DIR / "screens"
LOCATOR_REPO = CACHE_DIR / "locator_repository.json"
FINAL_SUITE_INDEX = CACHE_DIR / "final_suite_case_index.json"
DISCOVERY_PROGRESS = CACHE_DIR / "full_discovery_progress.json"


def _cache_screen_count() -> int:
    """Unique discovered screens from progress / locator repo / fingerprint dirs."""
    if DISCOVERY_PROGRESS.is_file():
        try:
            data = json.loads(DISCOVERY_PROGRESS.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("unique_screens"), int):
                return int(data["unique_screens"])
        except Exception:
            pass
    if LOCATOR_REPO.is_file():
        try:
            data = json.loads(LOCATOR_REPO.read_text(encoding="utf-8"))
            screens = data.get("screens") if isinstance(data, dict) else None
            if isinstance(screens, dict):
                return len(screens)
        except Exception:
            pass
    if SCREENS_DIR.is_dir():
        return sum(1 for p in SCREENS_DIR.iterdir() if p.is_dir())
    return 0


def _suite_screen_name_count() -> int:
    if not FINAL_SUITE_INDEX.is_file():
        return 0
    try:
        data = json.loads(FINAL_SUITE_INDEX.read_text(encoding="utf-8"))
    except Exception:
        return 0
    cases = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(cases, list):
        return 0
    names = {
        str(c.get("screen_name")).strip()
        for c in cases
        if isinstance(c, dict) and c.get("screen_name") and str(c.get("screen_name")).strip()
    }
    return len(names)


def build_locator_coverage(db: Session, project_id: int) -> dict[str, Any]:
    """Project-wide locator / page coverage (not filtered by list query params)."""
    status_rows = db.execute(
        select(Locator.verification_status, func.count())
        .where(Locator.project_id == project_id)
        .group_by(Locator.verification_status)
    ).all()
    by_status = {str(status or "unknown"): int(count) for status, count in status_rows}
    total = sum(by_status.values())

    screens_covered = (
        db.scalar(
            select(func.count(func.distinct(Locator.screen_state))).where(
                Locator.project_id == project_id,
                Locator.screen_state.is_not(None),
                Locator.screen_state != "",
            )
        )
        or 0
    )

    cases_with_locators = (
        db.scalar(
            select(func.count(func.distinct(Locator.case_id))).where(
                Locator.project_id == project_id,
                Locator.case_id.is_not(None),
                Locator.case_id != "",
            )
        )
        or 0
    )
    total_cases = db.scalar(select(func.count()).select_from(TestCase).where(TestCase.project_id == project_id)) or 0
    db_screens = (
        db.scalar(select(func.count()).select_from(Screen).where(Screen.project_id == project_id)) or 0
    )

    # After a DB wipe (no locators / no screens rows), ignore suite_build automation_cache
    # fingerprints and suite name indexes so the Locators "Pages / screens" card shows 0.
    # Knowledge files under data/suite_build remain on disk; only the coverage metric is gated.
    project_empty = int(total) == 0 and int(db_screens) == 0
    if project_empty:
        cache_screens = 0
        suite_screens = 0
        total_pages = 0
    else:
        cache_screens = _cache_screen_count()
        suite_screens = _suite_screen_name_count()
        # Pages = distinct discovered screens (prefer cache fingerprints); fall back to DB screen_states.
        total_pages = max(int(screens_covered), int(cache_screens))

    return {
        "total": total,
        "by_status": by_status,
        "verified": by_status.get("verified", 0),
        "discovered": by_status.get("discovered", 0),
        "imported": by_status.get("imported", 0),
        "invalid": by_status.get("invalid", 0),
        "screens_covered": int(screens_covered),
        "cache_screens": int(cache_screens),
        "suite_screens": int(suite_screens),
        "total_pages": int(total_pages),
        "cases_with_locators": int(cases_with_locators),
        "total_cases": int(total_cases),
    }
