"""Batch reconcile active cases against global portal rules (deterministic)."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import TestCase
from app.services.navigation_completeness import apply_nav_path_rule
from app.services.qa_clarification_eligibility import (
    reconcile_internal_mapping_clarifications,
    reconcile_orphan_case_clarifications,
    reconcile_ordinary_locator_clarifications,
)
from app.services.test_case_canonical import reconcile_project_canonical_mappings
from app.services.universal_tc_rules import is_active_case


def reconcile_project_test_case_rules(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    case_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Canonical mapping, platform columns, NAV/QA auto-dismiss, optional per-case IDs."""
    canonical_changed = reconcile_project_canonical_mappings(db, project_id, platform=platform, case_ids=case_ids)
    dismissed_mapping = reconcile_internal_mapping_clarifications(db, project_id)
    dismissed_locator = reconcile_ordinary_locator_clarifications(db, project_id)
    dismissed_orphan = reconcile_orphan_case_clarifications(db, project_id)
    # Record platform / nav status without rewriting approved case text (preserves approvals).
    nav_results: dict[str, Any] = {}
    for plat in ("android", "ios"):
        nav_results[plat] = apply_nav_path_rule(
            db,
            project_id,
            platform=plat,
            correct=False,
            create_clarifications=False,
            case_ids=case_ids,
            actor="rule_reconcile",
        )
    from app.models import TestCase as TC
    from app.services.navigation_completeness import STATUS_NOT_APPLICABLE, validate_case, _record_status
    from app.services.portal_platform import apply_platform_status_columns
    from app.services.test_case_sequence import build_sequence_context

    from app.services.navigation_completeness import refresh_approved_nav_text

    nav_text = refresh_approved_nav_text(db, project_id, platform=platform, actor="rule_reconcile")

    for plat in ("android", "ios"):
        ctx = build_sequence_context(db, project_id, platform=plat)
        stmt = select(TC).where(TC.project_id == project_id)
        if case_ids:
            stmt = stmt.where(TC.case_id.in_(case_ids))
        for tc in db.scalars(stmt).all():
            v = validate_case(ctx, tc)
            if v["status"] == STATUS_NOT_APPLICABLE:
                apply_platform_status_columns(tc, plat, v.get("platform_applicability") or {})
            _record_status(tc, v)
    active_n = sum(
        1
        for r in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all()
        if is_active_case(r)
    )
    return {
        "project_id": project_id,
        "platform": platform,
        "active_cases": active_n,
        "canonical_mappings_updated": canonical_changed,
        "qa_dismissed_mapping": dismissed_mapping,
        "qa_dismissed_ordinary_locator": dismissed_locator,
        "qa_dismissed_orphan_case": dismissed_orphan,
        "nav_path": nav_results,
        "nav_text_refresh": nav_text,
    }