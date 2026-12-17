"""Strict Figma-Based Locator Extraction, Change Synchronization & Runtime Verification Diagnostics.

Policy ("Figma defines. Appium verifies. QA clarifies discrepancies."):
- Figma is the single authoritative source of truth for all production locators and screen mappings.
- Exact locator values (including capitalization, spaces, special characters) are preserved verbatim.
- Screen mapping derives strictly from Figma node ancestry (Screen -> Element -> Locator).
- Identical locator values across different screens are allowed; duplicates within the same screen
  are flagged and routed to QA Clarifications.
- Appium is restricted strictly to runtime verification and discrepancy reporting (never creates
  production locators, replaces Figma locators, remaps screens, or fabricates XPath fallbacks).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Element,
    FigmaVersion,
    GeneratedScript,
    Locator,
    LocatorEvidence,
    Project,
    QAClarification,
    Screen,
    TestCase,
)
from app.services.dashboard_cache import invalidate_dashboard_cache

_NODE_ID_ONLY_RE = re.compile(r"^\d+:\d+(#\d+)?$")
_TID_EXACT_RE = re.compile(r"tid:([^\n\r|;]+)", re.IGNORECASE)
_A11Y_EXACT_RE = re.compile(r"(?:a11y|aid|accessibility[_-]?id)[:=]([^\n\r|;]+)", re.IGNORECASE)

FIGMA_PROVENANCE_SOURCES = frozenset({"figma_extract", "figma_draft", "figma_authoritative"})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def extract_exact_figma_locator(
    element: Element,
    *,
    platform: str | None = None,
) -> tuple[str, str] | None:
    """Return (strategy, exact_value) from a Figma Element without mutating case, spaces or symbols.

    Returns None if the element has only a raw Figma node ID (never treats Figma node ID as locator).
    When ``platform`` is provided (e.g. ``"android"`` or ``"ios"``), selects the platform-appropriate
    expected Appium strategy (e.g. Android bare Flutter Semantics identifiers -> ``ID`` with
    ``disableIdLocatorAutocompletion``; iOS / ``tid:`` -> ``ACCESSIBILITY_ID``).
    """
    def _strategy_for(raw_val: str) -> str:
        if not platform:
            return "ACCESSIBILITY_ID"
        from app.services.runtime_locator_verifier import default_platform_strategy

        return default_platform_strategy(raw_val, platform=platform)["strategy"]

    # The ingest stores the exact annotation separately from the internal key.
    # The key may carry a #N disambiguator; never pass that synthetic suffix to Appium.
    try:
        bounds = json.loads(element.bounds or "{}")
    except (TypeError, ValueError):
        bounds = {}
    meta = bounds.get("_portal") if isinstance(bounds, dict) else None
    if isinstance(meta, dict):
        raw = meta.get("automationId") or meta.get("locatorId")
        if isinstance(raw, str) and raw.strip():
            raw = raw.strip()
            if not re.fullmatch(r"I?\d+:\d+(?:;\d+:\d+)*(?:#\d+)?", raw):
                return _strategy_for(raw), raw
    key = (element.element_key or "").strip()
    name = (element.name or "").strip()

    # 1. Explicit tid: defined in element_key or name — preserve verbatim value including capitalization/spaces
    m_tid = _TID_EXACT_RE.search(key) or _TID_EXACT_RE.search(name)
    if m_tid:
        raw_val = m_tid.group(0).strip()
        if raw_val and not _NODE_ID_ONLY_RE.match(raw_val):
            return _strategy_for(raw_val), raw_val

    # 2. Explicit a11y/accessibility_id defined in element_key or name
    m_a11y = _A11Y_EXACT_RE.search(key) or _A11Y_EXACT_RE.search(name)
    if m_a11y:
        raw_val = m_a11y.group(1).strip()
        if raw_val and not _NODE_ID_ONLY_RE.match(raw_val):
            return _strategy_for(raw_val), raw_val

    # 3. Exact developer/QA snake_case identifier used directly as Figma layer name
    from app.services.figma_api_parse import layer_name_automation_id

    layer_id = layer_name_automation_id(name) or layer_name_automation_id(key)
    if layer_id:
        return _strategy_for(layer_id), layer_id

    return None


def _upsert_clarification(
    db: Session,
    project_id: int,
    *,
    question_key: str,
    category: str,
    question: str,
    reason: str,
    screen_id: int | None,
    figma_node_id: str | None,
    evidence: dict[str, Any],
    priority: str = "high",
) -> None:
    existing = db.scalar(
        select(QAClarification).where(
            QAClarification.project_id == project_id,
            QAClarification.question_key == question_key,
        )
    )
    if existing:
        if existing.status == "open":
            existing.evidence_json = json.dumps(evidence, ensure_ascii=False, default=str)
            existing.reason = reason
        return
    row = QAClarification(
        project_id=project_id,
        question_key=question_key,
        screen_id=screen_id,
        figma_node_id=figma_node_id,
        category=category,
        question=question,
        reason=reason,
        evidence_json=json.dumps(evidence, ensure_ascii=False, default=str),
        options_json=json.dumps(
            [
                {"label": "Update locator in Figma & refresh portal", "value": "fix_in_figma"},
                {"label": "Update application accessibility ID to match Figma", "value": "fix_in_app"},
            ]
        ),
        priority=priority,
        status="open",
        history_json=json.dumps(
            [{"ts": _utcnow().isoformat(), "action": "created", "actor": "system", "detail": reason}]
        ),
    )
    db.add(row)


def sync_locators_strict_from_figma(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
) -> dict[str, Any]:
    """Synchronize authoritative Locator repository strictly from Figma Screens & Elements (§1, §2, §5).

    - Preserves exact capitalization, spaces, and special characters from Figma.
    - Maps strictly via Figma Screen -> Element ancestry (never name-similarity or AI inference).
    - Allows identical locator values across different screens; flags same-screen duplicates.
    - Detects added, modified, removed, and screen-remapped locators, marks previously verified
      changed locators stale, preserves historical evidence, and reports impacted cases/scripts.
    """
    from app.services.figma_ingest import primary_version_clause

    project = db.get(Project, project_id)
    latest_ver = db.scalar(
        select(FigmaVersion)
        .where(FigmaVersion.project_id == project_id, primary_version_clause())
        .order_by(FigmaVersion.id.desc())
        .limit(1)
    )
    file_key = (latest_ver.file_key if latest_ver else None) or (project.figma_file_key if project else None)
    version_id = latest_ver.id if latest_ver else None

    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    elements = list(db.scalars(select(Element).where(Element.project_id == project_id)).all())

    existing_rows = list(
        db.scalars(
            select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
        ).all()
    )
    by_identity: dict[tuple[str | None, str], Locator] = {
        (r.case_id, r.element_key): r for r in existing_rows
    }
    by_element_node: dict[str, Locator] = {
        r.figma_element_node_id: r
        for r in existing_rows
        if r.figma_element_node_id and r.source in FIGMA_PROVENANCE_SOURCES
    }

    # Detect same-screen duplicate exact locator values (allowed across DIFFERENT screens!)
    per_screen_values: dict[int, dict[str, list[Element]]] = {}
    extracted_pairs: list[tuple[Element, str, str]] = []
    missing_figma_ids: list[dict[str, Any]] = []

    for el in elements:
        extracted = extract_exact_figma_locator(el, platform=platform)
        if not extracted:
            if (el.type or "").lower() in {
                "button",
                "input",
                "toggle",
                "checkbox",
                "link",
                "tab",
                "dropdown",
                "list_item",
                "gesture_region",
            }:
                sc = screens.get(el.screen_id)
                missing_figma_ids.append(
                    {
                        "element_id": el.id,
                        "screen_id": el.screen_id,
                        "screen_name": sc.name if sc else None,
                        "element_node_id": el.figma_component_node,
                        "element_name": el.name,
                    }
                )
            continue
        strategy, exact_val = extracted
        extracted_pairs.append((el, strategy, exact_val))
        per_screen_values.setdefault(el.screen_id, {}).setdefault(exact_val, []).append(el)

    duplicate_same_screen: list[dict[str, Any]] = []
    duplicate_val_set: set[tuple[int, str]] = set()
    for sid, val_map in per_screen_values.items():
        sc = screens.get(sid)
        for val, els in val_map.items():
            if len(els) > 1:
                duplicate_val_set.add((sid, val))
                dup_info = {
                    "screen_id": sid,
                    "screen_name": sc.name if sc else f"Screen #{sid}",
                    "screen_node_id": sc.figma_node_id if sc else None,
                    "locator_value": val,
                    "element_nodes": [e.figma_component_node for e in els],
                }
                duplicate_same_screen.append(dup_info)
                _upsert_clarification(
                    db,
                    project_id,
                    question_key=f"figma:dup_locator:{sid}:{val}",
                    category="locator",
                    question=(
                        f"Duplicate Figma locator '{val}' found on screen '{dup_info['screen_name']}' "
                        f"({len(els)} elements). Which element should own it, or should Figma IDs be made unique?"
                    ),
                    reason="Identical locator values within the same screen are ambiguous at runtime.",
                    screen_id=sid,
                    figma_node_id=sc.figma_node_id if sc else None,
                    evidence=dup_info,
                    priority="high",
                )

    added: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    remapped_screens: list[dict[str, Any]] = []
    marked_stale: list[int] = []
    seen_ids: set[int] = set()
    impacted_screen_ids: set[int] = set()

    from app.services.runtime_locator_verifier import default_platform_strategy

    for el, strategy, exact_val in extracted_pairs:
        sc = screens.get(el.screen_id)
        if not sc:
            continue
        case_key = f"FIGMA-SCREEN-{sc.id}"
        el_key = exact_val[:256]
        is_dup = (sc.id, exact_val) in duplicate_val_set
        plat_rec = default_platform_strategy(exact_val, platform=platform)

        existing = by_identity.get((case_key, el_key))
        if not existing and el.figma_component_node:
            existing = by_element_node.get(el.figma_component_node)

        def _ensure_strategy_notes(raw_notes: str | None) -> str:
            parts = [p for p in (raw_notes or "").split(";") if p.strip()]
            kv = {p.split("=", 1)[0]: p for p in parts if "=" in p}
            kv["figma_id"] = f"figma_id={exact_val}"
            if plat_rec["disable_id_locator_autocompletion"]:
                kv["disable_id_autocompletion"] = "disable_id_autocompletion=1"
            else:
                kv.pop("disable_id_autocompletion", None)
            ordered = [p for p in parts if "=" not in p] + list(kv.values())
            return ";".join(ordered)

        if existing:
            seen_ids.add(existing.id)
            is_verified = (existing.verification_status or "").lower() == "verified"
            figma_value_changed = existing.value != exact_val
            strategy_changed = (not is_verified) and (existing.strategy or "").upper() != strategy
            screen_changed = existing.screen_id is not None and existing.screen_id != sc.id

            if figma_value_changed or screen_changed:
                impacted_screen_ids.add(sc.id)
                if existing.screen_id:
                    impacted_screen_ids.add(existing.screen_id)
                if figma_value_changed:
                    modified.append(
                        {
                            "locator_id": existing.id,
                            "screen_id": sc.id,
                            "old_value": existing.value,
                            "new_value": exact_val,
                        }
                    )
                if screen_changed:
                    remapped_screens.append(
                        {
                            "locator_id": existing.id,
                            "old_screen_id": existing.screen_id,
                            "new_screen_id": sc.id,
                            "locator_value": exact_val,
                        }
                    )
                # Preserve history as evidence and mark previously verified locator STALE (requires re-verification!)
                if is_verified:
                    db.add(
                        LocatorEvidence(
                            project_id=project_id,
                            locator_id=existing.id,
                            kind="figma_change_stale",
                            result="stale",
                            detail=(
                                f"Figma locator changed ({existing.value} -> {exact_val}, "
                                f"screen {existing.screen_id} -> {sc.id}); runtime re-verification required."
                            ),
                        )
                    )
                    existing.verification_status = "stale"
                    existing.provenance_status = "stale_figma_changed"
                    marked_stale.append(existing.id)
                elif is_dup:
                    existing.verification_status = "duplicate"
                else:
                    existing.verification_status = "figma_extracted"
                    existing.provenance_status = "figma_authoritative"

                existing.strategy = strategy
                existing.value = exact_val
                existing.screen_id = sc.id
                existing.screen_state = sc.name
                existing.case_id = case_key
                existing.element_key = el_key
            else:
                if strategy_changed:
                    # Keep platform-appropriate expected strategy across refreshes without
                    # overwriting runtime-verified strategies or falsely marking Figma changed.
                    existing.strategy = strategy
                if is_dup and existing.verification_status != "duplicate":
                    existing.verification_status = "duplicate"
                if not existing.provenance_status:
                    existing.provenance_status = "figma_authoritative"

            # Always keep provenance metadata fresh
            existing.figma_file_key = file_key or existing.figma_file_key
            existing.figma_version_id = version_id or existing.figma_version_id
            existing.figma_screen_node_id = sc.figma_node_id
            existing.figma_element_node_id = el.figma_component_node
            existing.figma_element_name = el.name
            existing.observed_content = el.expected_copy or existing.observed_content
            existing.source = "figma_extract"
            existing.notes = _ensure_strategy_notes(existing.notes)
        else:
            row = Locator(
                project_id=project_id,
                case_id=case_key,
                element_key=el_key,
                platform=platform,
                strategy=strategy,
                value=exact_val,
                screen_state=sc.name,
                screen_id=sc.id,
                observed_content=el.expected_copy,
                verification_status="duplicate" if is_dup else "figma_extracted",
                source="figma_extract",
                figma_file_key=file_key,
                figma_version_id=version_id,
                figma_screen_node_id=sc.figma_node_id,
                figma_element_node_id=el.figma_component_node,
                figma_element_name=el.name,
                provenance_status="figma_authoritative",
                notes=_ensure_strategy_notes(
                    f"figma_screen={sc.figma_node_id};figma_el={el.figma_component_node or ''}"
                ),
            )
            db.add(row)
            db.flush()
            seen_ids.add(row.id)
            by_identity[(case_key, el_key)] = row
            impacted_screen_ids.add(sc.id)
            added.append({"locator_id": row.id, "screen_id": sc.id, "value": exact_val})

    # Detect removed Figma locators (preserve historical rows & evidence; mark stale!)
    removed: list[dict[str, Any]] = []
    for row in existing_rows:
        if row.id in seen_ids:
            continue
        if row.source == "device_captured":
            continue
        if row.source not in FIGMA_PROVENANCE_SOURCES:
            # Preserve developer-provided provenance (LOC-PRIORITY-001). Only flag device/other
            # non-Figma rows — never demote usable developer IDs during a Figma sync pass.
            if row.source == "developer_provided":
                continue
            if row.provenance_status != "non_figma_unverified":
                row.provenance_status = "non_figma_unverified"
            continue
        if (row.verification_status or "").lower() != "stale":
            row.verification_status = "stale"
            row.provenance_status = "removed_in_figma"
            marked_stale.append(row.id)
            if row.screen_id:
                impacted_screen_ids.add(row.screen_id)
            db.add(
                LocatorEvidence(
                    project_id=project_id,
                    locator_id=row.id,
                    kind="figma_removed",
                    result="stale",
                    detail="Locator no longer present in latest Figma snapshot; preserved for history.",
                )
            )
            removed.append({"locator_id": row.id, "screen_id": row.screen_id, "value": row.value})

    # Identify impacted manual test cases & scripts strictly for changed screens
    impacted_case_ids: list[str] = []
    impacted_script_ids: list[int] = []
    if impacted_screen_ids:
        impacted_case_ids = list(
            db.scalars(
                select(TestCase.case_id).where(
                    TestCase.project_id == project_id,
                    TestCase.screen_id.in_(impacted_screen_ids),
                )
            ).all()
        )
        if impacted_case_ids:
            impacted_script_ids = list(
                db.scalars(
                    select(GeneratedScript.id).where(
                        GeneratedScript.project_id == project_id,
                        GeneratedScript.platform == platform,
                        GeneratedScript.case_id.in_(impacted_case_ids),
                    )
                ).all()
            )

    from app.services.device_capture import supersede_device_locators

    db.flush()
    superseded_device = supersede_device_locators(db, project_id, platform=platform)
    db.commit()
    invalidate_dashboard_cache(project_id)
    return {
        "project_id": project_id,
        "platform": platform,
        "superseded_device_captured_count": superseded_device,
        "figma_file_key": file_key,
        "figma_version_id": version_id,
        "added_count": len(added),
        "modified_count": len(modified),
        "removed_count": len(removed),
        "remapped_screen_count": len(remapped_screens),
        "marked_stale_count": len(marked_stale),
        "same_screen_duplicate_count": len(duplicate_same_screen),
        "missing_figma_id_count": len(missing_figma_ids),
        "added": added[:50],
        "modified": modified[:50],
        "removed": removed[:50],
        "remapped_screens": remapped_screens[:50],
        "same_screen_duplicates": duplicate_same_screen,
        "missing_figma_ids": missing_figma_ids[:50],
        "impacted_case_ids": impacted_case_ids,
        "impacted_script_ids": impacted_script_ids,
        "message": (
            f"Strict Figma sync complete: +{len(added)} added, {len(modified)} modified, "
            f"{len(removed)} removed, {len(marked_stale)} marked stale, "
            f"{len(duplicate_same_screen)} same-screen duplicate(s)."
        ),
    }


def sync_figma_locators_for_platforms(
    db: Session,
    project_id: int,
    *,
    platforms: tuple[str, ...] | list[str] = ("android", "ios"),
) -> dict[str, Any]:
    """Sync the same Figma element Automation IDs into each platform with platform-appropriate strategies.

    Figma values are preserved exactly; Android typically uses ``ID`` (Flutter Semantics) while iOS
    uses ``ACCESSIBILITY_ID``. Does not invent identifiers, copy developer-only rows, or fabricate
    device-captured mappings. Each platform remains independently eligible for automation.
    """
    plats = tuple(
        dict.fromkeys(
            p.strip().lower()
            for p in (platforms or ("android", "ios"))
            if str(p).strip().lower() in {"android", "ios"}
        )
    ) or ("android", "ios")
    by_platform: dict[str, Any] = {}
    for plat in plats:
        by_platform[plat] = sync_locators_strict_from_figma(db, project_id, platform=plat)
    return {
        "project_id": project_id,
        "platforms": list(plats),
        "by_platform": by_platform,
        "added_count": sum(int(r.get("added_count") or 0) for r in by_platform.values()),
        "modified_count": sum(int(r.get("modified_count") or 0) for r in by_platform.values()),
        "removed_count": sum(int(r.get("removed_count") or 0) for r in by_platform.values()),
        "marked_stale_count": sum(int(r.get("marked_stale_count") or 0) for r in by_platform.values()),
        "missing_figma_id_count": sum(int(r.get("missing_figma_id_count") or 0) for r in by_platform.values()),
        "message": (
            "Strict Figma multi-platform sync complete for "
            + ", ".join(plats)
            + f": +{sum(int(r.get('added_count') or 0) for r in by_platform.values())} added across platforms."
        ),
    }


def record_runtime_verification_result(
    db: Session,
    *,
    locator: Locator,
    match_count: int,
    visible: bool,
    observed_text: str | None = None,
    device_udid: str | None = None,
    artifact_path: str | None = None,
    error_detail: str | None = None,
) -> dict[str, Any]:
    """Appium verify-only diagnostic recorder (§3, §4).

    - Never replaces Figma locator value or creates a new production locator.
    - Requires unique match (match_count == 1) and visibility to mark Runtime Verified.
    - On mismatch, records diagnostic evidence AND creates a QA Clarification automatically.
    """
    screen = db.get(Screen, locator.screen_id) if locator.screen_id else None
    screen_name = screen.name if screen else (locator.screen_state or "Unknown screen")
    expected_text = (locator.observed_content or "").strip() or None

    mismatch_kind: str | None = None
    detail_msg = ""

    if error_detail:
        mismatch_kind = "runtime_error"
        detail_msg = error_detail
    elif match_count == 0:
        mismatch_kind = "not_found_in_app"
        detail_msg = (
            f"Figma locator '{locator.value}' ({locator.strategy}) was NOT found on screen '{screen_name}'."
        )
    elif match_count > 1:
        mismatch_kind = "ambiguous_multiple_matches"
        detail_msg = (
            f"Figma locator '{locator.value}' matched {match_count} elements on screen '{screen_name}' (must be unique)."
        )
    elif not visible:
        mismatch_kind = "not_visible_in_app"
        detail_msg = f"Figma locator '{locator.value}' exists on '{screen_name}' but is not visible."
    elif expected_text and (observed_text is None or expected_text != observed_text.strip()):
        mismatch_kind = "text_mismatch"
        detail_msg = (
            f"Text discrepancy for '{locator.value}' on '{screen_name}': "
            f"Figma expected '{expected_text}', app displayed '{observed_text.strip()}'."
        )

    if mismatch_kind is None:
        from app.services.locator_failure_recovery import close_clarifications_for_verified_locator

        locator.verification_status = "verified"
        if locator.source in FIGMA_PROVENANCE_SOURCES:
            locator.provenance_status = "figma_authoritative"
        elif locator.source == "developer_provided":
            locator.provenance_status = "developer_provided"
        locator.last_verified_at = _utcnow()
        ev = LocatorEvidence(
            project_id=locator.project_id,
            locator_id=locator.id,
            kind="runtime_verify",
            result="verified",
            device_udid=device_udid,
            artifact_path=artifact_path,
            detail=f"Verified unique & visible on {device_udid or 'device'} (observed_text={observed_text or 'n/a'})",
        )
        db.add(ev)
        closed_count = close_clarifications_for_verified_locator(db, locator.project_id, locator)
        db.commit()
        invalidate_dashboard_cache(locator.project_id)
        return {
            "locator_id": locator.id,
            "status": "verified",
            "match_count": match_count,
            "visible": visible,
            "observed_text": observed_text,
            "closed_clarifications": closed_count,
            "discrepancy": None,
        }

    # Diagnose root cause deterministically BEFORE ever opening a QA clarification.
    from app.services.locator_failure_recovery import (
        compute_impacted_artifacts,
        dedup_clarification_key,
        diagnose_locator_failure,
    )

    diag = diagnose_locator_failure(
        error_detail=error_detail,
        match_count=match_count,
        visible=visible,
        strategy=locator.strategy,
        value=locator.value,
        platform=locator.platform or "android",
        disable_id_autocompletion=("disable_id_autocompletion=1" in (locator.notes or "")),
    )

    if diag["is_infrastructure"] or diag["root_cause"] in {
        "wrong_screen",
        "strategy_mismatch",
        "android_bare_id_autocompletion",
    }:
        # Technical/infrastructure/strategy failure: never mark invalid or spam QA!
        # Runtime diagnosis is observational. It must not rewrite the approved
        # developer mapping or demote its provenance/status; genuine app mismatches
        # still follow the QA clarification path below.
        if locator.source != "developer_provided":
            if diag["root_cause"] in {"strategy_mismatch", "android_bare_id_autocompletion"}:
                locator.strategy = diag.get("recommended_strategy") or locator.strategy
                notes = locator.notes or ""
                if diag.get("disable_id_locator_autocompletion") and "disable_id_autocompletion=1" not in notes:
                    locator.notes = f"{notes.rstrip(';')};disable_id_autocompletion=1".lstrip(";")
                locator.verification_status = "figma_extracted"
            else:
                locator.verification_status = "unverified"
        ev = LocatorEvidence(
            project_id=locator.project_id,
            locator_id=locator.id,
            kind="runtime_diagnostic",
            result=diag["root_cause"],
            device_udid=device_udid,
            artifact_path=artifact_path,
            detail=diag["summary"],
        )
        db.add(ev)
        db.commit()
        invalidate_dashboard_cache(locator.project_id)
        return {
            "locator_id": locator.id,
            "status": locator.verification_status,
            "match_count": match_count,
            "visible": visible,
            "observed_text": observed_text,
            "discrepancy": diag["root_cause"],
            "clarification_created": False,
            "diagnosis": diag,
        }

    # Genuine application/locator mismatch: keep Figma value intact, record evidence & open deduplicated clarification
    if mismatch_kind == "ambiguous_multiple_matches":
        locator.verification_status = "duplicate"
    elif mismatch_kind in {"not_found_in_app", "not_visible_in_app", "text_mismatch"}:
        locator.verification_status = "invalid"
    else:
        locator.verification_status = "unverified"
    locator.last_verified_at = None
    ev = LocatorEvidence(
        project_id=locator.project_id,
        locator_id=locator.id,
        kind="runtime_mismatch",
        result=mismatch_kind,
        device_udid=device_udid,
        artifact_path=artifact_path,
        detail=detail_msg,
    )
    db.add(ev)
    dkey = dedup_clarification_key(
        project_id=locator.project_id,
        screen_id=locator.screen_id,
        platform=locator.platform or "android",
        locator_value=locator.value or "",
        root_cause=diag["root_cause"],
    )
    impacted = compute_impacted_artifacts(
        db,
        locator.project_id,
        screen_id=locator.screen_id,
        locator_key=locator.element_key or locator.value,
    )
    _upsert_clarification(
        db,
        locator.project_id,
        question_key=dkey,
        category="locator",
        question=(
            f"Runtime discrepancy ({diag['root_cause']}) on '{screen_name}' for Figma locator "
            f"'{locator.value}' ({locator.figma_element_name or locator.element_key}). "
            "Should the locator be updated in Figma or fixed in the application build?"
        ),
        reason=detail_msg,
        screen_id=locator.screen_id,
        figma_node_id=locator.figma_element_node_id or (screen.figma_node_id if screen else None),
        evidence={
            "locator_id": locator.id,
            "root_cause": diag["root_cause"],
            "owner": diag["owner"],
            "figma_screen_name": screen_name,
            "figma_screen_node_id": locator.figma_screen_node_id,
            "figma_element_node_id": locator.figma_element_node_id,
            "expected_locator_strategy": locator.strategy,
            "expected_locator_value": locator.value,
            "expected_text": expected_text,
            "observed_text": observed_text,
            "match_count": match_count,
            "visible": visible,
            "device_udid": device_udid,
            "artifact_path": artifact_path,
        },
        priority="high",
    )
    q_row = db.scalar(
        select(QAClarification).where(
            QAClarification.project_id == locator.project_id,
            QAClarification.question_key == dkey,
        )
    )
    if q_row is not None:
        q_row.impacted_json = json.dumps(impacted, ensure_ascii=False)
    db.commit()
    invalidate_dashboard_cache(locator.project_id)
    return {
        "locator_id": locator.id,
        "status": locator.verification_status,
        "match_count": match_count,
        "visible": visible,
        "observed_text": observed_text,
        "discrepancy": {"kind": mismatch_kind, "detail": detail_msg, "qa_clarification_created": True},
    }


def list_figma_vs_app_differences(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
) -> dict[str, Any]:
    """Return diagnostic discrepancies between authoritative Figma locators and runtime app evidence (§6)."""
    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    locators = list(
        db.scalars(
            select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
        ).all()
    )
    ev_rows = list(
        db.scalars(
            select(LocatorEvidence)
            .where(LocatorEvidence.project_id == project_id)
            .order_by(LocatorEvidence.created_at.desc())
        ).all()
    )
    latest_ev_by_loc: dict[int, LocatorEvidence] = {}
    for ev in ev_rows:
        latest_ev_by_loc.setdefault(ev.locator_id, ev)

    differences: list[dict[str, Any]] = []
    for loc in locators:
        sc = screens.get(loc.screen_id) if loc.screen_id else None
        ev = latest_ev_by_loc.get(loc.id)
        issue_type: str | None = None
        detail = ""

        if ev and ev.kind == "runtime_mismatch":
            issue_type = ev.result
            detail = ev.detail or "Runtime mismatch recorded against Figma locator."
        elif (loc.verification_status or "").lower() == "stale":
            issue_type = "stale_after_figma_change"
            detail = "Figma locator changed or was removed; runtime re-verification required."
        elif (loc.verification_status or "").lower() == "duplicate":
            issue_type = "duplicate_within_screen"
            detail = "Duplicate locator identifier within the same Figma screen."
        elif (loc.verification_status or "").lower() == "invalid":
            issue_type = "not_found_or_invalid"
            detail = ev.detail if ev else "Locator marked invalid; must be corrected in Figma or app."
        elif loc.source not in FIGMA_PROVENANCE_SOURCES and not loc.figma_element_node_id:
            issue_type = "missing_figma_provenance"
            detail = f"Locator source='{loc.source}' lacks Figma provenance (Figma must be single source of truth)."

        if issue_type:
            differences.append(
                {
                    "locator_id": loc.id,
                    "issue_type": issue_type,
                    "screen_id": loc.screen_id,
                    "screen_name": sc.name if sc else loc.screen_state,
                    "figma_screen_node_id": loc.figma_screen_node_id or (sc.figma_node_id if sc else None),
                    "figma_element_node_id": loc.figma_element_node_id,
                    "element_key": loc.element_key,
                    "strategy": loc.strategy,
                    "value": loc.value,
                    "verification_status": loc.verification_status,
                    "provenance_status": loc.provenance_status,
                    "detail": detail,
                    "device_udid": ev.device_udid if ev else None,
                    "artifact_path": ev.artifact_path if ev else None,
                }
            )

    return {
        "project_id": project_id,
        "platform": platform,
        "total_differences": len(differences),
        "items": differences,
    }


def validate_script_figma_provenance(db: Session, script: GeneratedScript) -> list[str]:
    """Enforce §7: reject fabricated locators, missing Figma provenance, wrong screen mappings,
    unapproved fallback XPath selectors, and stale/duplicate/unresolved mappings.
    """
    issues: list[str] = []
    cache_key = (int(script.project_id), str(script.platform or "android"))
    cache = db.info.setdefault("_figma_script_provenance_cache", {})
    cached = cache.get(cache_key)
    if cached is None:
        tc_map = {
            row.case_id: row for row in db.scalars(
                select(TestCase).where(TestCase.project_id == script.project_id)
            ).all()
        }
        locs_by_case: dict[str, list[Locator]] = {}
        for loc in db.scalars(select(Locator).where(
            Locator.project_id == script.project_id, Locator.platform == script.platform
        )).all():
            if loc.case_id:
                locs_by_case.setdefault(loc.case_id, []).append(loc)
        cached = {"test_cases": tc_map, "locators_by_case": locs_by_case}
        cache[cache_key] = cached
    tc = cached["test_cases"].get(script.case_id)
    case_locs = cached["locators_by_case"].get(script.case_id, [])

    from app.services.developer_locators import (
        PROV_SUPERSEDED_BY_FIGMA,
        SOURCE as DEVELOPER_SOURCE,
        developer_locator_issue,
    )
    from app.services.device_capture import SOURCE as DEVICE_SOURCE, device_locator_issue

    for loc in case_locs:
        if loc.source == DEVELOPER_SOURCE and loc.provenance_status == PROV_SUPERSEDED_BY_FIGMA:
            continue
        st = (loc.verification_status or "").lower()
        if st in {"stale", "duplicate", "missing", "invalid"}:
            issues.append(f"Locator '{loc.element_key}' is {st} — cannot mark script execution-ready.")
        if loc.source == DEVICE_SOURCE:
            device_issue = device_locator_issue(loc)
            if device_issue:
                issues.append(device_issue)
        elif loc.source == DEVELOPER_SOURCE:
            developer_issue = developer_locator_issue(loc)
            if developer_issue:
                issues.append(developer_issue)
        elif loc.source not in FIGMA_PROVENANCE_SOURCES and not loc.figma_element_node_id and loc.source != "import":
            issues.append(
                f"Locator '{loc.element_key}' (source={loc.source}) lacks Figma provenance — Appium-discovered locators cannot be used as production selectors."
            )
        if _NODE_ID_ONLY_RE.match((loc.value or "").strip()):
            issues.append(f"Locator '{loc.element_key}' uses raw Figma node ID '{loc.value}' as runtime selector.")
        if (loc.strategy or "").upper() == "XPATH" and loc.source not in FIGMA_PROVENANCE_SOURCES:
            issues.append(
                f"Locator '{loc.element_key}' uses unapproved XPath fallback '{loc.value}' not defined in Figma."
            )
        if tc and tc.screen_id is not None and loc.screen_id is not None and loc.screen_id != tc.screen_id:
            issues.append(
                f"Screen mapping mismatch for '{loc.element_key}': test case belongs to screen #{tc.screen_id} "
                f"but locator is mapped to screen #{loc.screen_id}."
            )

    return issues
