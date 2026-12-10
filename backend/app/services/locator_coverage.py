from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Element, Locator, Screen, TestCase
from app.services.figma_api_parse import classify_locator_scope
from app.services.locator_management import discover_missing_locators


def build_locator_coverage(db: Session, project_id: int, platform: str = "android") -> dict[str, Any]:
    """Authoritative, strictly project-isolated SQLite locator & screen coverage.

    Separates:
    - unique developer locator IDs vs screen-level locator records (shared occurrences)
    - screen_id / container_id / element_id scopes
    - mapped test cases vs gesture/manual-only cases vs unmapped cases (never counting FIGMA-SCREEN-* pseudo-IDs)
    - mandatory missing interactive elements vs non-mandatory assertion targets vs excluded design/OS elements
    """
    locators = list(
        db.scalars(
            select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
        ).all()
    )
    by_status: dict[str, int] = {}
    unique_values: set[str] = set()
    screens_with_locs: set[int] = set()
    screens_with_verified_locs: set[int] = set()
    active_keys: set[str] = set()
    verified_keys: set[str] = set()
    locators_by_scope = {"screen_id": 0, "container_id": 0, "element_id": 0}

    active_total = 0
    for loc in locators:
        st = str(loc.verification_status or "unknown")
        prov = str(loc.provenance_status or "")
        is_inactive = st in {"missing", "stale", "superseded"} or prov in {
            "superseded_by_figma",
            "superseded_by_developer",
            "not_in_app",
            "retired_not_in_current_doc",
        }
        by_status["superseded" if is_inactive and prov.startswith("superseded") else st] = (
            by_status.get("superseded" if is_inactive and prov.startswith("superseded") else st, 0) + 1
        )
        if not is_inactive:
            active_total += 1
            if loc.value:
                unique_values.add(loc.value)
            active_keys.add(loc.element_key)
            if loc.value:
                active_keys.add(loc.value)
            if loc.screen_id is not None:
                screens_with_locs.add(loc.screen_id)
            notes_txt = loc.notes or ""
            m_sc = re.search(r"locator_scope=(screen_id|container_id|element_id)", notes_txt)
            scope_k = m_sc.group(1) if m_sc else (classify_locator_scope(loc.value or loc.element_key) or "element_id")
            locators_by_scope[scope_k] = locators_by_scope.get(scope_k, 0) + 1
        if st == "verified":
            verified_keys.add(loc.element_key)
            if loc.value:
                verified_keys.add(loc.value)
            if loc.screen_id is not None:
                screens_with_verified_locs.add(loc.screen_id)

    total = active_total
    unique_count = len(unique_values)
    shared_occurrences = max(0, total - unique_count)

    # Accurate TestCase mapping counts (real TestCase rows, never FIGMA-SCREEN-* pseudo-IDs)
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    cases_mapped = 0
    cases_with_verified = 0
    cases_manual_or_gesture = 0
    for tc in cases:
        td: dict[str, Any] = {}
        if tc.test_data and tc.test_data.strip().startswith("{"):
            try:
                parsed = json.loads(tc.test_data)
                if isinstance(parsed, dict):
                    td = parsed
            except (TypeError, ValueError):
                td = {}
        req_keys = [str(k).strip() for k in (td.get("required_locator_keys") or []) if str(k).strip()]
        has_active_key = any(k in active_keys for k in req_keys)
        has_screen_loc = tc.screen_id is not None and tc.screen_id in screens_with_locs
        if has_active_key or (not req_keys and has_screen_loc):
            cases_mapped += 1
            if (req_keys and all(k in verified_keys for k in req_keys)) or (
                not req_keys and tc.screen_id in screens_with_verified_locs
            ):
                cases_with_verified += 1
        elif td.get("locator_mapping_status") in {
            "manual_or_gesture_no_locator_required",
            "automatable_gesture_or_wait",
        }:
            cases_manual_or_gesture += 1

    total_cases = len(cases)
    cases_unmapped = max(0, total_cases - cases_mapped - cases_manual_or_gesture)

    db_screens = (
        db.scalar(select(func.count()).select_from(Screen).where(Screen.project_id == project_id)) or 0
    )
    total_elements = (
        db.scalar(select(func.count()).select_from(Element).where(Element.project_id == project_id)) or 0
    )

    missing_summary = discover_missing_locators(db, project_id, platform=platform)
    missing_el_cnt = int(missing_summary.get("missing_element_count", 0))
    missing_key_cnt = int(missing_summary.get("missing_case_key_count", 0))
    design_ready_locators = (
        by_status.get("figma_extracted", 0)
        + by_status.get("developer_provided", 0)
        + by_status.get("verified", 0)
        + by_status.get("imported", 0)
        + by_status.get("mapped", 0)
    )
    mapped_or_gesture = cases_mapped + cases_manual_or_gesture
    design_readiness_pct = round((mapped_or_gesture / total_cases) * 100.0, 1) if total_cases else (100.0 if design_ready_locators > 0 else 0.0)
    if design_ready_locators > 0 and missing_el_cnt == 0 and missing_key_cnt == 0 and cases_unmapped == 0:
        design_readiness_status = "ready"
    elif design_ready_locators > 0:
        design_readiness_status = "partial"
    else:
        design_readiness_status = "blocked"

    return {
        "total": total,
        "unique_locator_ids": unique_count,
        "shared_locator_occurrences": shared_occurrences,
        "locators_by_scope": locators_by_scope,
        "by_status": by_status,
        "design_ready_locators": design_ready_locators,
        "design_readiness_status": design_readiness_status,
        "design_readiness_pct": design_readiness_pct,
        "verified": by_status.get("verified", 0),
        "unverified": by_status.get("figma_extracted", 0) + by_status.get("unverified", 0) + by_status.get("mapped", 0),
        "discovered": by_status.get("discovered", 0),
        "imported": by_status.get("imported", 0),
        "figma_extracted": by_status.get("figma_extracted", 0),
        "invalid": by_status.get("invalid", 0),
        "screens_covered": len(screens_with_locs),
        "db_screens": int(db_screens),
        "total_elements": int(total_elements),
        "cache_screens": 0,
        "suite_screens": int(db_screens),
        "total_pages": int(db_screens),
        "cases_with_locators": cases_mapped,
        "cases_manual_or_gesture": cases_manual_or_gesture,
        "cases_with_verified_locators": cases_with_verified,
        "cases_without_locators": cases_unmapped,
        "missing_element_count": missing_el_cnt,
        "assertion_targets_without_id_count": int(missing_summary.get("assertion_targets_without_id_count", 0)),
        "excluded_non_locator_count": int(missing_summary.get("excluded_non_locator_count", 0)),
        "element_classification_counts": missing_summary.get("element_classification_counts", {}),
        "missing_case_key_count": missing_key_cnt,
        "total_cases": total_cases,
    }
