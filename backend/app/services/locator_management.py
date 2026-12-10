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
    """Identify mandatory interactive elements & test-case locator keys missing mapped locators.

    Excludes design annotations (Notes, Screen Name), OS elements (Time, statusBar), prototype
    hotspots, decorative icons/shapes, screen IDs, and containers from mandatory missing counts,
    while preserving assertion targets separately for UI/visual coverage reporting.
    """
    from app.services.element_classifier import (
        CATEGORY_ASSERTION,
        CATEGORY_INTERACTIVE,
        classify_element,
    )

    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    elements = list(db.scalars(select(Element).where(Element.project_id == project_id)).all())
    locators = list(
        db.scalars(
            select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
        ).all()
    )

    covered_keys_by_screen: dict[int, set[str]] = {}
    covered_nodes_by_screen: dict[int, set[str]] = {}
    all_covered_keys: set[str] = set()
    for loc in locators:
        if (loc.verification_status or "").lower() in {"missing", "stale", "superseded"}:
            continue
        all_covered_keys.add(loc.element_key)
        if loc.value:
            all_covered_keys.add(loc.value)
        if loc.screen_id is not None:
            covered_keys_by_screen.setdefault(loc.screen_id, set()).add(loc.element_key)
            if loc.figma_element_node_id:
                covered_nodes_by_screen.setdefault(loc.screen_id, set()).add(loc.figma_element_node_id)

    missing_elements: list[dict[str, Any]] = []
    assertion_targets_without_id: list[dict[str, Any]] = []
    excluded_non_locator_count = 0
    element_classification_counts: dict[str, int] = {}

    for el in elements:
        cls = classify_element(el)
        cat = cls["category"]
        element_classification_counts[cat] = element_classification_counts.get(cat, 0) + 1

        if cls["excluded_non_locator"]:
            excluded_non_locator_count += 1
            continue

        key = (el.element_key or "").strip()
        screen_keys = covered_keys_by_screen.get(el.screen_id, set())
        if key and key in screen_keys and not _NODE_ID_RE.match(key):
            continue
        if el.figma_component_node and el.figma_component_node in covered_nodes_by_screen.get(el.screen_id, set()):
            continue

        screen = screens.get(el.screen_id)
        has_node_key = bool(_NODE_ID_RE.match(key))
        item = {
            "kind": "element_missing_locator" if cat == CATEGORY_INTERACTIVE else "assertion_target_without_id",
            "element_id": el.id,
            "screen_id": el.screen_id,
            "screen_name": screen.name if screen else None,
            "element_key": key,
            "element_name": el.name,
            "element_type": el.type,
            "classification": cat,
            "mandatory": cat == CATEGORY_INTERACTIVE,
            "reason": (
                "Interactive control has no Automation ID in Figma (node ID only)"
                if has_node_key and cat == CATEGORY_INTERACTIVE
                else (
                    "Visual/text assertion target has no Automation ID (non-mandatory for automation)"
                    if cat == CATEGORY_ASSERTION
                    else "No active locator mapped for this element on platform"
                )
            ),
        }
        if cat == CATEGORY_INTERACTIVE:
            missing_elements.append(item)
        else:
            assertion_targets_without_id.append(item)

    missing_case_keys: list[dict[str, Any]] = []
    seen_case_key_pairs: set[tuple[str, str]] = set()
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
            if rk and rk not in all_covered_keys and (tc.case_id, rk) not in seen_case_key_pairs:
                seen_case_key_pairs.add((tc.case_id, rk))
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
        "assertion_targets_without_id_count": len(assertion_targets_without_id),
        "excluded_non_locator_count": excluded_non_locator_count,
        "element_classification_counts": element_classification_counts,
        "missing_case_key_count": len(missing_case_keys),
        "missing_elements": missing_elements,
        "assertion_targets_without_id": assertion_targets_without_id[:100],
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
    screen_id: int | None = None,
    mode: str = "verify_all",
    platform: str = "android",
    device_udid: str | None = None,
    appium_url: str | None = None,
    app_package: str | None = None,
    app_activity: str | None = None,
    bundle_id: str | None = None,
    dry_run: bool = True,
    authorize_device: bool = False,
) -> dict[str, Any]:
    """Bulk verify locators (Verify All / Verify Screen / Retry Failed) via batch XML hierarchy matching."""
    from app.services.runtime_locator_verifier import (
        apply_batch_match_results,
        batch_match_screen_hierarchy,
        default_platform_strategy,
    )

    stmt = select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
    if locator_ids:
        stmt = stmt.where(Locator.id.in_(locator_ids))
    elif mode == "verify_screen" and screen_id is not None:
        stmt = stmt.where(Locator.screen_id == screen_id)
    elif mode == "retry_failed":
        stmt = stmt.where(Locator.verification_status.in_(("invalid", "unverified", "duplicate", "missing")))
    else:
        stmt = stmt.where(Locator.verification_status.in_(("figma_extracted", "mapped", "imported", "unverified", "invalid")))
    rows = list(db.scalars(stmt.order_by(Locator.screen_id, Locator.id)).all())

    if dry_run or not authorize_device:
        items = []
        valid_count = 0
        invalid_strategy = 0
        screens_targeted = sorted({r.screen_id for r in rows if r.screen_id is not None})
        for row in rows:
            rec = default_platform_strategy(row.value or row.element_key or "", platform=platform)
            strat_ok = (row.strategy or "").upper() in VALID_STRATEGIES and bool((row.value or "").strip())
            if strat_ok:
                valid_count += 1
            else:
                invalid_strategy += 1
            items.append(
                {
                    "locator_id": row.id,
                    "screen_id": row.screen_id,
                    "element_key": row.element_key,
                    "figma_id": row.figma_element_name or row.element_key,
                    "strategy": row.strategy,
                    "recommended_strategy": rec["strategy"],
                    "disable_id_locator_autocompletion": rec["disable_id_locator_autocompletion"],
                    "value": row.value,
                    "current_status": row.verification_status,
                    "tier": locator_tier(row),
                    "static_valid": strat_ok,
                    "result": "pending_device_authorization" if strat_ok else "invalid_strategy",
                }
            )
        return {
            "dry_run": True,
            "mode": mode,
            "screen_id": screen_id,
            "screens_targeted": len(screens_targeted),
            "requires_device_authorization": True,
            "platform": platform,
            "checked": len(rows),
            "static_valid": valid_count,
            "invalid_strategy": invalid_strategy,
            "verified": 0,
            "failed": 0,
            "items": items,
            "message": (
                f"Static readiness check ({mode}) completed for {len(rows)} locator(s) across "
                f"{len(screens_targeted)} screen(s) ({valid_count} ready for batch XML verification; no live device session opened)."
            ),
        }

    udid = device_udid
    if not udid and platform == "android":
        connected = [d for d in list_android_devices() if d.status == "connected"]
        if not connected:
            raise ValueError("No connected Android device available for live locator verification")
        udid = connected[0].udid

    req = SessionRequest(
        platform=platform,
        appium_url=appium_url
        or (settings.default_appium_url if platform == "android" else settings.ios_appium_url),
        udid=udid or "unknown",
        app_package=app_package,
        app_activity=app_activity,
        bundle_id=bundle_id,
    )

    by_screen: dict[int | None, list[Locator]] = {}
    for row in rows:
        by_screen.setdefault(row.screen_id, []).append(row)

    all_match_results: list[dict[str, Any]] = []
    with session_manager.session(req) as driver:
        from app.services.runtime_locator_verifier import apply_android_bare_id_setting

        apply_android_bare_id_setting(driver, platform=platform)
        for sid, group in by_screen.items():
            try:
                xml_source = driver.page_source or ""
            except Exception as exc:  # noqa: BLE001
                for loc in group:
                    all_match_results.append(
                        {"locator_id": loc.id, "figma_id": loc.value, "outcome": "device_error", "reason": str(exc)[:200]}
                    )
                continue
            anchors = [
                (l.figma_element_name or l.element_key or l.value or "")
                for l in group
                if (l.element_key or "").endswith("_screen")
            ]
            batch = batch_match_screen_hierarchy(
                group,
                xml_source,
                platform=platform,
                screen_anchor_ids=anchors or None,
            )
            all_match_results.extend(batch["results"])

    counts = apply_batch_match_results(
        db,
        project_id,
        all_match_results,
        platform=platform,
        device_udid=req.udid,
    )
    db.commit()
    return {
        "dry_run": False,
        "mode": mode,
        "screen_id": screen_id,
        "requires_device_authorization": False,
        "platform": platform,
        "device_udid": req.udid,
        "checked": len(rows),
        **counts,
        "failed": counts["not_found"] + counts["duplicate"],
        "items": all_match_results,
        "message": (
            f"Batch verification ({mode}) on {req.udid}: {counts['verified']} verified "
            f"({counts['strategy_auto_corrected']} strategy auto-corrected), "
            f"{counts['wrong_screen']} wrong-screen (not invalidated), {counts['not_found']} not found, "
            f"{counts['duplicate']} duplicate, {counts['device_error']} device error."
        ),
    }
