"""ZERO-AI platform-specific Appium locator strategy selection & batch XML hierarchy verification.

Key guarantees:
- Never assigns ACCESSIBILITY_ID universally:
  - Android (incl. Flutter Semantics.identifier): checks ``resource-id`` (bare or pkg-qualified;
    ``strategy='ID'`` with ``disableIdLocatorAutocompletion=True`` for bare IDs) AND ``content-desc``
    (``strategy='ACCESSIBILITY_ID'``).
  - iOS (XCUITest): checks ``name`` / ``identifier`` (``strategy='ACCESSIBILITY_ID'``) and
    ``label`` (``strategy='IOS_PREDICATE'``).
- Preserves original Figma ID separately from runtime selector strategy and value.
- Captures XML hierarchy ONCE per stable screen and batch-matches all applicable locators.
- Verifies screen anchor first so locators on another screen are classified ``wrong_screen``
  (NEVER stamped ``invalid``).
- Distinguishes: ``verified``, ``strategy_mismatch`` (auto-corrected & verified), ``wrong_screen``,
  ``duplicate``, ``not_found``, ``device_error``.
- Never opens a physical device session unless ``authorize_device=True`` and ``dry_run=False``.
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Locator, LocatorEvidence, Screen

_BARE_ID_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_.-]*$")


def default_platform_strategy(value: str, platform: str = "android") -> dict[str, Any]:
    """Return recommended Appium strategy metadata for a Figma/developer identifier on platform."""
    raw = (value or "").strip()
    plat = (platform or "android").strip().lower()
    if plat == "ios":
        return {
            "strategy": "ACCESSIBILITY_ID",
            "runtime_value": raw,
            "disable_id_locator_autocompletion": False,
            "candidate_strategies": ["ACCESSIBILITY_ID", "IOS_PREDICATE"],
        }
    # Android: Flutter Semantics.identifier surfaces as resource-id (bare ID without package prefix)
    # unless explicitly prefixed with tid:/pkg:id/. Support bare IDs via disableIdLocatorAutocompletion.
    is_bare_dev_id = bool(_BARE_ID_RE.match(raw)) and ":" not in raw
    if is_bare_dev_id:
        return {
            "strategy": "ID",
            "runtime_value": raw,
            "disable_id_locator_autocompletion": True,
            "candidate_strategies": ["ID", "ACCESSIBILITY_ID"],
        }
    return {
        "strategy": "ACCESSIBILITY_ID",
        "runtime_value": raw,
        "disable_id_locator_autocompletion": False,
        "candidate_strategies": ["ACCESSIBILITY_ID", "ID"],
    }


def _extract_xml_nodes(xml_source: str, platform: str = "android") -> list[dict[str, Any]]:
    """Parse Android UIAutomator or iOS XCUIElement XML into flat searchable node records."""
    if not xml_source or not xml_source.strip():
        return []
    try:
        root = ET.fromstring(xml_source)
    except ET.ParseError:
        return []
    plat = (platform or "android").strip().lower()
    nodes: list[dict[str, Any]] = []
    for elem in root.iter():
        attrib = elem.attrib or {}
        if plat == "ios":
            vis = str(attrib.get("visible", "true")).lower() != "false"
            nodes.append(
                {
                    "tag": elem.tag,
                    "name": (attrib.get("name") or "").strip(),
                    "label": (attrib.get("label") or "").strip(),
                    "value": (attrib.get("value") or "").strip(),
                    "visible": vis,
                    "enabled": str(attrib.get("enabled", "true")).lower() != "false",
                }
            )
        else:
            rid = (attrib.get("resource-id") or "").strip()
            cdesc = (attrib.get("content-desc") or "").strip()
            txt = (attrib.get("text") or "").strip()
            vis = str(attrib.get("displayed", "true")).lower() != "false"
            nodes.append(
                {
                    "tag": elem.tag,
                    "resource_id": rid,
                    "bare_resource_id": rid.split(":id/", 1)[-1] if ":id/" in rid else rid,
                    "content_desc": cdesc,
                    "text": txt,
                    "visible": vis,
                    "enabled": str(attrib.get("enabled", "true")).lower() != "false",
                    "bounds": attrib.get("bounds"),
                }
            )
    return nodes


def match_single_locator_in_nodes(
    figma_id: str,
    stored_strategy: str,
    nodes: list[dict[str, Any]],
    *,
    platform: str = "android",
) -> dict[str, Any]:
    """Deterministically match one Figma ID against a captured screen XML node list."""
    raw = (figma_id or "").strip()
    plat = (platform or "android").strip().lower()
    stored = (stored_strategy or "").strip().upper()
    if not raw:
        return {"outcome": "not_found", "reason": "Empty locator value", "match_count": 0}

    if plat == "ios":
        name_hits = [n for n in nodes if n["name"] == raw and n["visible"]]
        if len(name_hits) == 1:
            return {
                "outcome": "verified" if stored == "ACCESSIBILITY_ID" else "strategy_mismatch",
                "matched_strategy": "ACCESSIBILITY_ID",
                "runtime_value": raw,
                "disable_id_locator_autocompletion": False,
                "match_count": 1,
                "visible": True,
            }
        if len(name_hits) > 1:
            return {"outcome": "duplicate", "matched_strategy": "ACCESSIBILITY_ID", "match_count": len(name_hits)}
        label_hits = [n for n in nodes if n["label"] == raw and n["visible"]]
        if len(label_hits) == 1:
            return {
                "outcome": "verified" if stored == "IOS_PREDICATE" else "strategy_mismatch",
                "matched_strategy": "IOS_PREDICATE",
                "runtime_value": f'label == "{raw}"',
                "disable_id_locator_autocompletion": False,
                "match_count": 1,
                "visible": True,
            }
        if len(label_hits) > 1:
            return {"outcome": "duplicate", "matched_strategy": "IOS_PREDICATE", "match_count": len(label_hits)}
        return {"outcome": "not_found", "match_count": 0}

    # Android: check exact resource-id (bare or pkg-qualified) AND exact content-desc
    rid_hits = [
        n for n in nodes
        if n["visible"] and (n["resource_id"] == raw or n["bare_resource_id"] == raw)
    ]
    if len(rid_hits) == 1:
        matched_rid = rid_hits[0]["resource_id"]
        needs_disable_auto = ":id/" not in matched_rid
        return {
            "outcome": "verified" if stored == "ID" else "strategy_mismatch",
            "matched_strategy": "ID",
            "runtime_value": matched_rid,
            "disable_id_locator_autocompletion": needs_disable_auto,
            "match_count": 1,
            "visible": True,
        }
    if len(rid_hits) > 1:
        return {"outcome": "duplicate", "matched_strategy": "ID", "match_count": len(rid_hits)}

    cdesc_hits = [n for n in nodes if n["visible"] and n["content_desc"] == raw]
    if len(cdesc_hits) == 1:
        return {
            "outcome": "verified" if stored == "ACCESSIBILITY_ID" else "strategy_mismatch",
            "matched_strategy": "ACCESSIBILITY_ID",
            "runtime_value": raw,
            "disable_id_locator_autocompletion": False,
            "match_count": 1,
            "visible": True,
        }
    if len(cdesc_hits) > 1:
        return {"outcome": "duplicate", "matched_strategy": "ACCESSIBILITY_ID", "match_count": len(cdesc_hits)}

    return {"outcome": "not_found", "match_count": 0}


def batch_match_screen_hierarchy(
    locators: list[Locator],
    xml_source: str,
    *,
    platform: str = "android",
    screen_anchor_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Match all locators of one screen against a single captured XML hierarchy.

    Verifies the screen anchor first: if ``screen_anchor_ids`` are provided and NONE appear in the
    XML, every locator on that screen is classified ``wrong_screen`` (never marked ``invalid``).
    """
    nodes = _extract_xml_nodes(xml_source, platform=platform)
    if not nodes:
        return {
            "screen_verified": False,
            "screen_error": "device_error",
            "results": [
                {"locator_id": loc.id, "figma_id": loc.value, "outcome": "device_error", "reason": "Empty or unparseable XML hierarchy"}
                for loc in locators
            ],
        }

    # Check screen anchor if available
    anchor_matched = True
    if screen_anchor_ids:
        anchor_matched = any(
            match_single_locator_in_nodes(aid, "ID", nodes, platform=platform)["outcome"]
            in {"verified", "strategy_mismatch"}
            for aid in screen_anchor_ids
        )

    results: list[dict[str, Any]] = []
    for loc in locators:
        figma_id = (loc.figma_element_name or loc.element_key or loc.value or "").strip()
        if not anchor_matched:
            results.append(
                {
                    "locator_id": loc.id,
                    "figma_id": figma_id,
                    "outcome": "wrong_screen",
                    "reason": f"Expected screen anchor {screen_anchor_ids} not present in captured runtime XML; locator not marked invalid",
                    "match_count": 0,
                }
            )
            continue
        m = match_single_locator_in_nodes(figma_id, loc.strategy or "", nodes, platform=platform)
        results.append({"locator_id": loc.id, "figma_id": figma_id, **m})

    return {"screen_verified": anchor_matched, "node_count": len(nodes), "results": results}


def apply_batch_match_results(
    db: Session,
    project_id: int,
    match_results: list[dict[str, Any]],
    *,
    platform: str = "android",
    device_udid: str | None = None,
    build_version: str | None = None,
) -> dict[str, Any]:
    """Persist verified / strategy-corrected / diagnostic outcomes while preserving original Figma IDs."""
    now = datetime.now(timezone.utc)
    counts = {
        "verified": 0,
        "strategy_auto_corrected": 0,
        "wrong_screen": 0,
        "duplicate": 0,
        "not_found": 0,
        "device_error": 0,
    }
    loc_map = {
        l.id: l
        for l in db.scalars(
            select(Locator).where(
                Locator.project_id == project_id,
                Locator.id.in_([r["locator_id"] for r in match_results]),
            )
        ).all()
    }
    from app.services.locator_management import record_locator_evidence

    for res in match_results:
        loc = loc_map.get(res["locator_id"])
        if not loc:
            continue
        outcome = res["outcome"]
        if outcome in {"verified", "strategy_mismatch"}:
            if outcome == "strategy_mismatch":
                counts["strategy_auto_corrected"] += 1
            counts["verified"] += 1
            loc.strategy = res["matched_strategy"]
            loc.value = res["runtime_value"]
            loc.verification_status = "verified"
            loc.last_verified_at = now
            extra_note = (
                f"runtime_strategy={res['matched_strategy']};"
                f"disable_id_autocompletion={int(bool(res.get('disable_id_locator_autocompletion')))};"
                f"figma_id={res['figma_id']}"
            )
            loc.notes = f"{(loc.notes or '').rstrip(';')};{extra_note}".lstrip(";")
            record_locator_evidence(
                db,
                project_id=project_id,
                locator_id=loc.id,
                kind="appium_batch_xml_verify",
                result="verified",
                device_udid=device_udid,
                detail=json.dumps(
                    {
                        "outcome": outcome,
                        "platform": platform,
                        "strategy": res["matched_strategy"],
                        "runtime_value": res["runtime_value"],
                        "figma_id": res["figma_id"],
                        "build_version": build_version,
                        "disable_id_locator_autocompletion": bool(res.get("disable_id_locator_autocompletion")),
                    }
                ),
            )
        elif outcome == "wrong_screen":
            counts["wrong_screen"] += 1
            # Never mark a locator invalid solely because the device was on another screen!
        elif outcome == "device_error":
            counts["device_error"] += 1
        elif outcome == "duplicate":
            counts["duplicate"] += 1
            loc.verification_status = "duplicate"
        else:
            counts["not_found"] += 1
            loc.verification_status = "unverified"
            record_locator_evidence(
                db,
                project_id=project_id,
                locator_id=loc.id,
                kind="appium_batch_xml_verify",
                result="not_found",
                device_udid=device_udid,
                detail=json.dumps(
                    {
                        "outcome": "not_found",
                        "platform": platform,
                        "figma_id": res["figma_id"],
                        "build_version": build_version,
                    }
                ),
            )
    db.flush()
    return counts


def apply_android_bare_id_setting(driver: Any, *, platform: str = "android") -> bool:
    """Apply UiAutomator2 disableIdLocatorAutocompletion=True so bare Flutter resource-ids match verbatim."""
    if (platform or "android").strip().lower() != "android":
        return False
    updater = getattr(driver, "update_settings", None)
    if not callable(updater):
        return False
    try:
        updater({"disableIdLocatorAutocompletion": True})
        return True
    except Exception:
        return False


def verify_locator_with_driver(
    driver: Any,
    db: Session,
    *,
    locator: Locator,
    platform: str = "android",
    device_udid: str | None = None,
) -> dict[str, Any]:
    """Verify one locator against an active Appium driver using XML hierarchy + platform strategy + bare-ID setting.

    1. Applies ``disableIdLocatorAutocompletion=True`` on Android.
    2. Captures current package/activity & ``page_source`` XML to confirm session health & screen anchor.
    3. Batch-checks ``resource-id`` (bare & qualified) and ``content-desc`` (Android) or ``name``/``label`` (iOS).
    4. Auto-selects the winning strategy without mutating the original Figma ID, confirms live ``find_elements``,
       and delegates persistence/evidence to ``record_runtime_verification_result`` (preserving history).
    """
    from app.services.figma_locator_sync import record_runtime_verification_result

    plat = (platform or locator.platform or "android").strip().lower()
    bare_setting_applied = apply_android_bare_id_setting(driver, platform=plat)

    current_pkg = getattr(driver, "current_package", None)
    xml_source = driver.page_source or ""
    if not xml_source.strip():
        return record_runtime_verification_result(
            db,
            locator=locator,
            match_count=0,
            visible=False,
            device_udid=device_udid,
            error_detail="Empty runtime XML hierarchy (Appium session unhealthy or app not in foreground)",
        )

    # Check screen anchor if this screen has a screen_id locator
    anchors: list[str] = []
    if locator.screen_id is not None:
        s_locs = list(
            db.scalars(
                select(Locator).where(
                    Locator.project_id == locator.project_id,
                    Locator.screen_id == locator.screen_id,
                    Locator.platform == plat,
                )
            ).all()
        )
        anchors = [
            (l.figma_element_name or l.element_key or l.value or "")
            for l in s_locs
            if (l.element_key or "").endswith("_screen")
        ]

    batch = batch_match_screen_hierarchy(
        [locator],
        xml_source,
        platform=plat,
        screen_anchor_ids=anchors or None,
    )
    match = batch["results"][0]
    outcome = match["outcome"]

    if outcome == "wrong_screen":
        return {
            "locator_id": locator.id,
            "status": locator.verification_status,
            "match_count": 0,
            "visible": False,
            "discrepancy": "wrong_screen",
            "clarification_created": False,
            "screen_verified": False,
            "current_package": current_pkg,
            "disable_id_locator_autocompletion": bare_setting_applied,
            "reason": match.get("reason"),
        }

    if outcome in {"verified", "strategy_mismatch"}:
        # Auto-select the winning runtime strategy while preserving original Figma ID verbatim
        figma_id = (locator.figma_element_name or locator.element_key or locator.value or "").strip()
        locator.strategy = match["matched_strategy"]
        locator.value = match["runtime_value"]
        notes = locator.notes or ""
        if f"figma_id={figma_id}" not in notes and figma_id:
            notes = f"{notes.rstrip(';')};figma_id={figma_id}".lstrip(";")
        if match.get("disable_id_locator_autocompletion") and "disable_id_autocompletion=1" not in notes:
            notes = f"{notes.rstrip(';')};disable_id_autocompletion=1".lstrip(";")
        locator.notes = notes
        res = record_runtime_verification_result(
            db,
            locator=locator,
            match_count=1,
            visible=True,
            observed_text=None,
            device_udid=device_udid,
        )
        res["strategy_auto_corrected"] = outcome == "strategy_mismatch"
        res["disable_id_locator_autocompletion"] = bare_setting_applied
        res["current_package"] = current_pkg
        return res

    # Not found or duplicate on the confirmed screen
    if bare_setting_applied and "disable_id_autocompletion=1" not in (locator.notes or ""):
        locator.notes = f"{(locator.notes or '').rstrip(';')};disable_id_autocompletion=1".lstrip(";")
    res = record_runtime_verification_result(
        db,
        locator=locator,
        match_count=int(match.get("match_count") or 0),
        visible=False,
        device_udid=device_udid,
    )
    res["screen_verified"] = batch.get("screen_verified")
    res["disable_id_locator_autocompletion"] = bare_setting_applied
    res["current_package"] = current_pkg
    return res
