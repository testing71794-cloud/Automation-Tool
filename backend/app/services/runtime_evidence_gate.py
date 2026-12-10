"""Structured case readiness: every required selector must have current runtime evidence."""
from __future__ import annotations
import json
from sqlalchemy import select
from app.models import LocatorEvidence

def required_keys(data: dict) -> set[str]:
    result = {str(v) for v in data.get("required_locator_keys", []) if v}
    for group in ("navigation_steps_structured", "navigation_path", "actions", "assertions"):
        for step in data.get(group) or []:
            if isinstance(step, dict):
                for key in ("locator_key", "trigger_locator"):
                    if step.get(key):
                        result.add(str(step[key]))
    return result

def structured_runtime_issues(db, case, platform: str) -> list[str]:
    try:
        data = json.loads(case.test_data or "{}")
    except (ValueError, TypeError):
        return []
    if not isinstance(data, dict):
        return []
    if (data.get("metadata") or {}).get("generation_evidence") == "unconfirmed_behavior":
        return ["Case behavior has not been approved."]
    keys = required_keys(data)
    if not keys:
        return []
    from app.services.script_generator import _locators_for_case
    rows = _locators_for_case(db, case.project_id, case.case_id, platform, allow_figma_extracted=False)
    by_key = {row.element_key: row for row in rows}
    ids = [row.id for row in rows if row.element_key in keys]
    evidence = {}
    if ids:
        for row in db.scalars(select(LocatorEvidence).where(
            LocatorEvidence.project_id == case.project_id,
            LocatorEvidence.locator_id.in_(ids),
            LocatorEvidence.kind.in_(("runtime_verify", "runtime_mismatch", "appium_bulk_verify",
                                       "figma_change_stale", "figma_removed")),
        ).order_by(LocatorEvidence.id.desc())).all():
            evidence.setdefault(row.locator_id, row)
    issues = []
    for key in sorted(keys):
        loc = by_key.get(key)
        if not loc:
            issues.append(f"Required locator {key!r} missing or conflicting.")
            continue
        ev = evidence.get(loc.id)
        if loc.verification_status != "verified" or not ev or ev.result != "verified" or not ev.device_udid:
            issues.append(f"Required locator {key!r} lacks current successful device evidence.")
    return issues
