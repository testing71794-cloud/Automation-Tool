"""Locator management: tier separation, missing discovery, conflict resolution, bulk verify & evidence."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.automation.session import SessionRequest, session_manager
from app.config import settings
from app.models import Element, Locator, LocatorEvidence, Screen, TestCase
from app.services.devices import list_android_devices

_NODE_ID_RE = re.compile(r"^\d+:\d+(#\d+)?$")

VALID_STRATEGIES = frozenset(
    {
        "ACCESSIBILITY_ID",
        "ID",
        "XPATH",
        "CLASS_NAME",
        "ANDROID_UIAUTOMATOR",
        "IOS_PREDICATE",
        "IOS_CLASS_CHAIN",
    }
)


def locator_tier(loc: Locator) -> str:
    """Strictly separate figma_extracted vs mapped vs runtime_verified vs unverified."""
    st = (loc.verification_status or "").strip().lower()
    src = (loc.source or "").strip().lower()
    if st == "verified":
        return "runtime_verified"
    if st in {"mapped", "imported", "discovered"} or (
        src in {"manual", "manual_import", "import"} and st not in {"stale", "invalid", "missing", "duplicate"}
    ):
        return "mapped"
    if st in {"figma_extracted", "duplicate", "stale"} or src in {"figma_extract", "figma_draft"}:
        return "figma_extracted"
    return "unverified"


def summarize_locator_tiers(
    db: Session,
    project_id: int,
    *,
    platform: str | None = None,
) -> dict[str, Any]:
    stmt = select(Locator).where(Locator.project_id == project_id)
    if platform:
        stmt = stmt.where(Locator.platform == platform)
    rows = list(db.scalars(stmt).all())
    tiers = {"figma_extracted": 0, "mapped": 0, "runtime_verified": 0, "unverified": 0}
    by_status: dict[str, int] = {}
    for row in rows:
        tiers[locator_tier(row)] += 1
        st = (row.verification_status or "unverified").lower()
        by_status[st] = by_status.get(st, 0) + 1
    ev_stmt = select(LocatorEvidence).where(LocatorEvidence.project_id == project_id)
    evidence_count = len(list(db.scalars(ev_stmt).all()))
    return {
        "project_id": project_id,
        "platform": platform or "all",
        "total": len(rows),
        "tiers": tiers,
        "by_status": by_status,
        "evidence_count": evidence_count,
    }


def discover_missing_locators(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
) -> dict[str, Any]:
    """Identify screen elements & test-case locator keys missing mapped/verified locators (never fabricates)."""
    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    elements = list(db.scalars(select(Element).where(Element.project_id == project_id)).all())
    locators = list(
        db.scalars(
            select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
        ).all()
    )

    covered_keys_by_screen: dict[int, set[str]] = {}
    all_covered_keys: set[str] = set()
    for loc in locators:
        if (loc.verification_status or "").lower() in {"missing", "stale", "invalid"}:
            continue
        all_covered_keys.add(loc.element_key)
        if loc.screen_id is not None:
            covered_keys_by_screen.setdefault(loc.screen_id, set()).add(loc.element_key)

    missing_elements: list[dict[str, Any]] = []
    for el in elements:
        key = (el.element_key or "").strip()
        screen_keys = covered_keys_by_screen.get(el.screen_id, set())
        if key and key in screen_keys and not _NODE_ID_RE.match(key):
            continue
        screen = screens.get(el.screen_id)
        has_node_key = bool(_NODE_ID_RE.match(key))
        # Deterministic assisted hint only when a non-node human label exists — never saved as verified.
        hint_value = None
        if not has_node_key and key:
            hint_value = key
        elif el.expected_copy and len(el.expected_copy.strip()) <= 64:
            hint_value = el.expected_copy.strip()
        missing_elements.append(
            {
                "kind": "element_missing_locator",
                "element_id": el.id,
                "screen_id": el.screen_id,
                "screen_name": screen.name if screen else None,
                "element_key": key,
                "element_name": el.name,
                "element_type": el.type,
                "reason": (
                    "Element has no TestID or accessibility ID in Figma (node ID only)"
                    if has_node_key
                    else "No active locator mapped for this element on platform"
                ),
                "assisted_hint": (
                    {
                        "strategy": "ACCESSIBILITY_ID",
                        "candidate_value": hint_value,
                        "suggested_only": True,
                        "requires_verification": True,
                    }
                    if hint_value
                    else None
                ),
            }
        )

    missing_case_keys: list[dict[str, Any]] = []
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    for tc in cases:
        if not tc.test_data or not tc.test_data.strip().startswith("{"):
            continue
        try:
            td = json.loads(tc.test_data)
        except json.JSONDecodeError:
            continue
        for req_key in td.get("required_locator_keys") or []:
            rk = str(req_key).strip()
            if rk and rk not in all_covered_keys:
                missing_case_keys.append(
                    {
                        "kind": "case_missing_locator",
                        "case_id": tc.case_id,
                        "screen_id": tc.screen_id,
                        "element_key": rk,
                        "reason": f"Test case {tc.case_id} requires locator key '{rk}' which is missing on {platform}",
                    }
                )

    return {
        "project_id": project_id,
        "platform": platform,
        "missing_element_count": len(missing_elements),
        "missing_case_key_count": len(missing_case_keys),
        "missing_elements": missing_elements,
        "missing_case_keys": missing_case_keys,
    }


def detect_locator_conflicts(
    db: Session,
    project_id: int,
    *,
    platform: str | None = None,
) -> dict[str, Any]:
    """Detect duplicate locator values on the same screen and strategy/value conflicts for the same element."""
    stmt = select(Locator).where(Locator.project_id == project_id)
    if platform:
        stmt = stmt.where(Locator.platform == platform)
    rows = [
        r
        for r in db.scalars(stmt).all()
        if (r.verification_status or "").lower() not in {"stale"}
    ]

    conflicts: list[dict[str, Any]] = []

    # 1. Same (screen_id, platform, strategy, value) used by multiple active locators or marked duplicate
    by_screen_val: dict[tuple[int | None, str, str, str], list[Locator]] = {}
    for row in rows:
        k = (row.screen_id, row.platform, (row.strategy or "").upper(), (row.value or "").strip())
        by_screen_val.setdefault(k, []).append(row)

    for (sid, plat, strat, val), group in by_screen_val.items():
        distinct_keys = {r.element_key for r in group}
        has_dup_flag = any((r.verification_status or "").lower() == "duplicate" for r in group)
        if (len(distinct_keys) > 1 and sid is not None) or (has_dup_flag and len(group) >= 1):
            conflicts.append(
                {
                    "conflict_id": f"dup:{sid or 0}:{plat}:{strat}:{val[:40]}",
                    "kind": "duplicate_value_same_screen",
                    "screen_id": sid,
                    "platform": plat,
                    "strategy": strat,
                    "value": val,
                    "message": f"Locator value '{val}' ({strat}) collides on screen {sid or 'unassigned'}",
                    "locators": [_loc_brief(r) for r in group],
                }
            )

    # 2. Same (screen_id, platform, element_key) mapped to different (strategy, value)
    by_element: dict[tuple[int | None, str, str], list[Locator]] = {}
    for row in rows:
        k = (row.screen_id, row.platform, row.element_key)
        by_element.setdefault(k, []).append(row)

    for (sid, plat, el_key), group in by_element.items():
        distinct_targets = {((r.strategy or "").upper(), (r.value or "").strip()) for r in group}
        if len(distinct_targets) > 1:
            conflicts.append(
                {
                    "conflict_id": f"mismatch:{sid or 0}:{plat}:{el_key[:40]}",
                    "kind": "conflicting_value_same_element",
                    "screen_id": sid,
                    "platform": plat,
                    "element_key": el_key,
                    "message": f"Element '{el_key}' has {len(distinct_targets)} conflicting locator definitions",
                    "locators": [_loc_brief(r) for r in group],
                }
            )

    return {
        "project_id": project_id,
        "platform": platform or "all",
        "conflict_count": len(conflicts),
        "conflicts": conflicts,
    }


def _loc_brief(r: Locator) -> dict[str, Any]:
    return {
        "id": r.id,
        "case_id": r.case_id,
        "element_key": r.element_key,
        "screen_id": r.screen_id,
        "platform": r.platform,
        "strategy": r.strategy,
        "value": r.value,
        "verification_status": r.verification_status,
        "tier": locator_tier(r),
        "source": r.source,
    }


def resolve_locator_conflict(
    db: Session,
    project_id: int,
    *,
    keep_locator_id: int,
    deprecate_locator_ids: list[int],
    strategy: str | None = None,
    value: str | None = None,
    notes: str | None = None,
    user_email: str | None = None,
) -> dict[str, Any]:
    """Resolve a locator conflict cleanly, preserving verified history and recording LocatorEvidence."""
    keeper = db.get(Locator, keep_locator_id)
    if not keeper or keeper.project_id != project_id:
        raise LookupError(f"Locator {keep_locator_id} not found in project")

    if strategy:
        up = strategy.strip().upper()
        if up not in VALID_STRATEGIES:
            raise ValueError(f"Unsupported locator strategy: {strategy}")
        keeper.strategy = up
    if value is not None and value.strip():
        keeper.value = value.strip()
    if (keeper.verification_status or "").lower() == "duplicate":
        keeper.verification_status = "mapped"
    if notes:
        keeper.notes = f"{keeper.notes}; {notes}".strip("; ") if keeper.notes else notes

    deprecated: list[int] = []
    for dep_id in deprecate_locator_ids:
        if dep_id == keep_locator_id:
            continue
        row = db.get(Locator, dep_id)
        if not row or row.project_id != project_id:
            continue
        row.verification_status = "stale"
        audit_note = f"conflict_resolved_in_favor_of={keep_locator_id}"
        row.notes = f"{row.notes}; {audit_note}".strip("; ") if row.notes else audit_note
        deprecated.append(dep_id)

    ev = LocatorEvidence(
        project_id=project_id,
        locator_id=keeper.id,
        kind="conflict_resolution",
        result="resolved",
        detail=json.dumps(
            {
                "kept_locator_id": keeper.id,
                "deprecated_locator_ids": deprecated,
                "resolved_by": user_email,
                "notes": notes,
            }
        ),
    )
    db.add(ev)
    db.commit()
    db.refresh(keeper)
    db.refresh(ev)
    return {
        "kept": _loc_brief(keeper),
        "deprecated_ids": deprecated,
        "evidence_id": ev.id,
        "message": f"Resolved conflict: kept locator #{keeper.id}, marked {len(deprecated)} stale",
    }


def record_locator_evidence(
    db: Session,
    *,
    project_id: int,
    locator_id: int,
    kind: str,
    result: str,
    device_udid: str | None = None,
    artifact_path: str | None = None,
    detail: str | None = None,
    job_id: str | None = None,
) -> LocatorEvidence:
    ev = LocatorEvidence(
        project_id=project_id,
        locator_id=locator_id,
        job_id=job_id,
        kind=kind,
        result=result,
        device_udid=device_udid,
        artifact_path=artifact_path,
        detail=detail,
    )
    db.add(ev)
    return ev


def list_locator_evidence(
    db: Session,
    project_id: int,
    *,
    locator_id: int | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    stmt = select(LocatorEvidence).where(LocatorEvidence.project_id == project_id)
    if locator_id is not None:
        stmt = stmt.where(LocatorEvidence.locator_id == locator_id)
    rows = list(
        db.scalars(stmt.order_by(LocatorEvidence.created_at.desc(), LocatorEvidence.id.desc()).limit(limit)).all()
    )
    return [
        {
            "id": r.id,
            "project_id": r.project_id,
            "locator_id": r.locator_id,
            "job_id": r.job_id,
            "kind": r.kind,
            "result": r.result,
            "device_udid": r.device_udid,
            "artifact_path": r.artifact_path,
            "detail": r.detail,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


def bulk_verify_locators(
    db: Session,
    project_id: int,
    *,
    locator_ids: list[int] | None = None,
    platform: str = "android",
    device_udid: str | None = None,
    appium_url: str | None = None,
    app_package: str | None = None,
    app_activity: str | None = None,
    bundle_id: str | None = None,
    dry_run: bool = True,
    authorize_device: bool = False,
) -> dict[str, Any]:
    """Bulk verify locators on device (with evidence) or perform non-invasive readiness check."""
    stmt = select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
    if locator_ids:
        stmt = stmt.where(Locator.id.in_(locator_ids))
    else:
        stmt = stmt.where(Locator.verification_status.in_(("figma_extracted", "mapped", "imported", "unverified")))
    rows = list(db.scalars(stmt.order_by(Locator.id)).all())

    if dry_run or not authorize_device:
        items = []
        valid_count = 0
        invalid_strategy = 0
        for row in rows:
            strat_ok = (row.strategy or "").upper() in VALID_STRATEGIES and bool((row.value or "").strip())
            if strat_ok:
                valid_count += 1
            else:
                invalid_strategy += 1
            items.append(
                {
                    "locator_id": row.id,
                    "element_key": row.element_key,
                    "strategy": row.strategy,
                    "value": row.value,
                    "current_status": row.verification_status,
                    "tier": locator_tier(row),
                    "static_valid": strat_ok,
                    "result": "pending_device_authorization" if strat_ok else "invalid_strategy",
                }
            )
        return {
            "dry_run": True,
            "requires_device_authorization": True,
            "platform": platform,
            "checked": len(rows),
            "static_valid": valid_count,
            "invalid_strategy": invalid_strategy,
            "verified": 0,
            "failed": 0,
            "items": items,
            "message": (
                f"Static readiness check completed for {len(rows)} locator(s) "
                f"({valid_count} ready for device verification; no live device session opened)."
            ),
        }

    udid = device_udid
    if not udid and platform == "android":
        connected = [d for d in list_android_devices() if d.status == "connected"]
        if not connected:
            raise ValueError("No connected Android device available for live locator verification")
        udid = connected[0].udid

    from appium.webdriver.common.appiumby import AppiumBy
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    strategy_map = {
        "ACCESSIBILITY_ID": AppiumBy.ACCESSIBILITY_ID,
        "ID": AppiumBy.ID,
        "XPATH": AppiumBy.XPATH,
        "CLASS_NAME": AppiumBy.CLASS_NAME,
        "ANDROID_UIAUTOMATOR": AppiumBy.ANDROID_UIAUTOMATOR,
        "IOS_PREDICATE": AppiumBy.IOS_PREDICATE,
        "IOS_CLASS_CHAIN": AppiumBy.IOS_CLASS_CHAIN,
    }
    req = SessionRequest(
        platform=platform,
        appium_url=appium_url
        or (settings.default_appium_url if platform == "android" else settings.ios_appium_url),
        udid=udid or "unknown",
        app_package=app_package,
        app_activity=app_activity,
        bundle_id=bundle_id,
    )

    verified = 0
    failed = 0
    items: list[dict[str, Any]] = []
    with session_manager.session(req) as driver:
        for row in rows:
            by = strategy_map.get((row.strategy or "").upper())
            now = datetime.now(timezone.utc)
            if not by:
                failed += 1
                record_locator_evidence(
                    db,
                    project_id=project_id,
                    locator_id=row.id,
                    kind="appium_bulk_verify",
                    result="invalid_strategy",
                    device_udid=req.udid,
                    detail=f"Unsupported strategy {row.strategy}",
                )
                items.append({"locator_id": row.id, "status": "invalid", "ok": False, "detail": "Unsupported strategy"})
                continue
            try:
                el = WebDriverWait(driver, 8).until(EC.presence_of_element_located((by, row.value)))
                displayed = bool(el.is_displayed())
                row.verification_status = "verified" if displayed else "invalid"
                row.last_verified_at = now
                if displayed:
                    verified += 1
                else:
                    failed += 1
                record_locator_evidence(
                    db,
                    project_id=project_id,
                    locator_id=row.id,
                    kind="appium_bulk_verify",
                    result="verified" if displayed else "not_visible",
                    device_udid=req.udid,
                    detail=f"{row.strategy}={row.value} displayed={displayed}",
                )
                items.append({"locator_id": row.id, "status": row.verification_status, "ok": displayed})
            except Exception as exc:  # noqa: BLE001
                row.verification_status = "invalid"
                row.last_verified_at = now
                failed += 1
                record_locator_evidence(
                    db,
                    project_id=project_id,
                    locator_id=row.id,
                    kind="appium_bulk_verify",
                    result="not_found",
                    device_udid=req.udid,
                    detail=str(exc)[:500],
                )
                items.append({"locator_id": row.id, "status": "invalid", "ok": False, "detail": str(exc)[:300]})
    db.commit()
    return {
        "dry_run": False,
        "requires_device_authorization": False,
        "platform": platform,
        "device_udid": req.udid,
        "checked": len(rows),
        "verified": verified,
        "failed": failed,
        "items": items,
        "message": f"Bulk verification complete on {req.udid}: {verified} verified, {failed} failed",
    }
