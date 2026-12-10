"""ZERO-AI deterministic locator failure diagnosis, deduplication, impacted-artifact
calculation, and automatic technical recovery.

Principles:
- Never classify infrastructure/session/device-lock errors as application locator defects.
- Diagnose Android Flutter resource-id (bare ID + disableIdLocatorAutocompletion) vs content-desc
  and iOS accessibilityIdentifier mismatches automatically without mutating original Figma IDs.
- Deduplicate clarifications by (project, screen, platform, locator, build, root_cause).
- Populate accurate impacted test cases, scripts, and navigation flows on every clarification.
- Auto-resolve confirmed technical/infrastructure/duplicate clarifications and remap impacted
  artifacts automatically — without fabricating runtime verification evidence.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    GeneratedScript,
    Locator,
    NavFlow,
    QAClarification,
    Screen,
    TestCase,
)
from app.services.runtime_locator_verifier import default_platform_strategy

_INFRA_SESSION_RE = re.compile(
    r"(uiautomator2|instrumentation process is not running|session not created|"
    r"invalidsessionid|cannot be proxied|socket hang up|econnrefused|webdriveragent|"
    r"connection reset|timed out receiving message from renderer)",
    re.IGNORECASE,
)
_INFRA_DEVICE_BUSY_RE = re.compile(
    r"(already owned by another automation session|device lock|busy|another session)",
    re.IGNORECASE,
)
_INFRA_DEVICE_OFFLINE_RE = re.compile(
    r"(device offline|no connected|unauthorized|adb.*error|unable to connect to device)",
    re.IGNORECASE,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _loads(raw: str | None, default: Any = None) -> Any:
    if not raw:
        return default
    try:
        val = json.loads(raw)
        return val if val is not None else default
    except (TypeError, ValueError):
        return default


def diagnose_locator_failure(
    *,
    error_detail: str | None = None,
    match_count: int = 0,
    visible: bool = False,
    strategy: str | None = None,
    value: str | None = None,
    platform: str = "android",
    screen_verified: bool | None = None,
    disable_id_autocompletion: bool | None = None,
) -> dict[str, Any]:
    """Deterministically classify a locator verification failure before creating any clarification."""
    err = (error_detail or "").strip()
    strat = (strategy or "").strip().upper()
    val = (value or "").strip()
    plat = (platform or "android").strip().lower()

    if err:
        if _INFRA_DEVICE_BUSY_RE.search(err):
            return {
                "root_cause": "infra_device_busy",
                "is_infrastructure": True,
                "retryable": True,
                "create_clarification": False,
                "owner": "System",
                "summary": "Device was busy with another automation session (transient infrastructure lock, not a locator defect).",
            }
        if _INFRA_SESSION_RE.search(err):
            return {
                "root_cause": "infra_session_crash",
                "is_infrastructure": True,
                "retryable": True,
                "create_clarification": False,
                "owner": "System",
                "summary": "Appium/UiAutomator2/WDA session crashed or disconnected (transient infrastructure error, not a locator defect).",
            }
        if _INFRA_DEVICE_OFFLINE_RE.search(err):
            return {
                "root_cause": "infra_device_offline",
                "is_infrastructure": True,
                "retryable": True,
                "create_clarification": False,
                "owner": "System",
                "summary": "Target device was offline or unreachable (infrastructure connectivity issue, not a locator defect).",
            }
        return {
            "root_cause": "infra_runtime_error",
            "is_infrastructure": True,
            "retryable": True,
            "create_clarification": False,
            "owner": "System",
            "summary": f"Runtime infrastructure error during verification: {err[:220]}",
        }

    if screen_verified is False:
        return {
            "root_cause": "wrong_screen",
            "is_infrastructure": False,
            "retryable": True,
            "create_clarification": False,
            "owner": "System",
            "summary": "Device was not on the target screen during verification; navigate to target screen and retry.",
        }

    if match_count == 0 and val:
        rec = default_platform_strategy(val, platform=plat)
        if strat != rec["strategy"]:
            return {
                "root_cause": "strategy_mismatch",
                "is_infrastructure": False,
                "retryable": True,
                "create_clarification": False,
                "recommended_strategy": rec["strategy"],
                "disable_id_locator_autocompletion": rec["disable_id_locator_autocompletion"],
                "owner": "System",
                "summary": (
                    f"Strategy mismatch on {plat}: searched '{val}' via {strat}, "
                    f"expected {rec['strategy']} (disableIdLocatorAutocompletion={rec['disable_id_locator_autocompletion']})."
                ),
            }
        if plat == "android" and strat == "ID" and rec["disable_id_locator_autocompletion"] and not disable_id_autocompletion:
            return {
                "root_cause": "android_bare_id_autocompletion",
                "is_infrastructure": False,
                "retryable": True,
                "create_clarification": False,
                "recommended_strategy": "ID",
                "disable_id_locator_autocompletion": True,
                "owner": "System",
                "summary": (
                    f"Bare Android resource-id '{val}' searched without disableIdLocatorAutocompletion=True; "
                    "Appium auto-prefixed the package name."
                ),
            }

    if match_count > 1:
        return {
            "root_cause": "ambiguous_multiple_matches",
            "is_infrastructure": False,
            "retryable": False,
            "create_clarification": True,
            "owner": "Development",
            "summary": f"Locator '{val}' matched {match_count} visible elements on the confirmed screen (must be unique).",
        }
    if match_count == 1 and not visible:
        return {
            "root_cause": "not_visible_in_app",
            "is_infrastructure": False,
            "retryable": False,
            "create_clarification": True,
            "owner": "Development",
            "summary": f"Locator '{val}' exists on the confirmed screen but is not visible.",
        }
    return {
        "root_cause": "genuine_locator_mismatch",
        "is_infrastructure": False,
        "retryable": False,
        "create_clarification": True,
        "owner": "Development",
        "summary": f"Locator '{val}' ({strat}) was not found on the confirmed runtime screen after strategy verification.",
    }


def dedup_clarification_key(
    *,
    project_id: int,
    screen_id: int | None,
    platform: str,
    locator_value: str,
    root_cause: str,
    build_version: str | None = None,
) -> str:
    """Deterministic deduplication key by (project, screen, platform, locator, build, root_cause)."""
    raw = "|".join(
        [
            str(project_id),
            str(screen_id or 0),
            (platform or "android").lower(),
            (locator_value or "").strip(),
            (build_version or "current").strip(),
            (root_cause or "unknown").strip().lower(),
        ]
    )
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
    return f"runtime:diag:{root_cause}:{digest}"


def compute_impacted_artifacts(
    db: Session,
    project_id: int,
    *,
    screen_id: int | None = None,
    locator_key: str | None = None,
) -> dict[str, list[Any]]:
    """Accurately calculate impacted test cases, scripts, and navigation flows for a screen/locator."""
    key_norm = (locator_key or "").strip()
    case_ids: list[str] = []
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    for tc in cases:
        hit = screen_id is not None and tc.screen_id == screen_id
        if not hit and key_norm and tc.test_data and key_norm in tc.test_data:
            hit = True
        if hit:
            case_ids.append(tc.case_id)
    case_ids = sorted(set(case_ids))

    script_ids: list[int] = []
    if case_ids:
        scripts = list(
            db.scalars(
                select(GeneratedScript).where(
                    GeneratedScript.project_id == project_id,
                    GeneratedScript.case_id.in_(case_ids),
                )
            ).all()
        )
        script_ids = sorted({s.id for s in scripts})

    nav_flow_ids: list[int] = []
    if screen_id is not None:
        flows = list(
            db.scalars(
                select(NavFlow).where(
                    NavFlow.project_id == project_id,
                    (NavFlow.from_screen_id == screen_id) | (NavFlow.to_screen_id == screen_id),
                )
            ).all()
        )
        nav_flow_ids = sorted({f.id for f in flows if not _loads(f.steps_json, {}).get("superseded_by")})

    return {
        "case_ids": case_ids,
        "script_ids": script_ids,
        "nav_flow_ids": nav_flow_ids,
    }


def close_clarifications_for_verified_locator(
    db: Session,
    project_id: int,
    locator: Locator,
) -> int:
    """Close open runtime locator clarifications ONLY after successful verification."""
    rows = list(
        db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.category == "locator",
                QAClarification.status.in_(("open", "answered")),
            )
        ).all()
    )
    closed = 0
    now = _utcnow()
    for q in rows:
        ev = _loads(q.evidence_json, {})
        q_loc_id = ev.get("locator_id") if isinstance(ev, dict) else None
        q_val = ev.get("expected_locator_value") if isinstance(ev, dict) else None
        if q_loc_id == locator.id or (q.screen_id == locator.screen_id and q_val and q_val == locator.value):
            q.status = "dismissed"
            q.answer = f"Auto-closed after runtime verification succeeded ({locator.strategy}={locator.value})."
            q.approved_by = "system:auto_verify"
            q.approved_at = now
            hist = _loads(q.history_json, [])
            hist.append({"ts": now.isoformat(), "action": "auto_closed_verified", "actor": "system"})
            q.history_json = json.dumps(hist, ensure_ascii=False)
            closed += 1
    if closed:
        db.flush()
    return closed


def auto_resolve_technical_clarifications(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    commit: bool = True,
) -> dict[str, Any]:
    """Deterministically diagnose & auto-resolve technical/infrastructure/strategy locator clarifications.

    - Closes infrastructure errors (UiAutomator2 crash, device lock/busy, offline) — never app defects.
    - Auto-recovers Android Flutter bare-ID strategy mismatches (ACCESSIBILITY_ID -> ID with
      disableIdLocatorAutocompletion=1) and unverified bare-ID autocompletion failures.
    - Deduplicates remaining open clarifications by (project, screen, platform, locator, root_cause).
    - Populates accurate ``impacted_json`` (cases, scripts, nav flows) on every touched/remaining item.
    - Automatically remaps impacted test cases & locator manifests after confirmed resolution.
    - Never marks any locator ``verified`` without real device verification evidence!
    """
    from app.services.test_case_locator_mapper import remap_project_test_case_locators
    from app.services.test_case_sequence import refresh_locator_manifests_for_project

    open_rows = list(
        db.scalars(
            select(QAClarification)
            .where(
                QAClarification.project_id == project_id,
                QAClarification.category == "locator",
                QAClarification.status.in_(("open", "answered")),
            )
            .order_by(QAClarification.id)
        ).all()
    )

    loc_by_id = {
        l.id: l
        for l in db.scalars(select(Locator).where(Locator.project_id == project_id)).all()
    }

    now = _utcnow()
    resolved_infra: list[int] = []
    resolved_strategy: list[int] = []
    resolved_verified: list[int] = []
    deduplicated: list[int] = []
    remaining_open: list[dict[str, Any]] = []
    seen_dedup_keys: set[str] = set()

    for q in open_rows:
        ev = _loads(q.evidence_json, {})
        if not isinstance(ev, dict):
            ev = {}
        loc_id = ev.get("locator_id")
        loc = loc_by_id.get(loc_id) if loc_id else None
        val = (ev.get("expected_locator_value") or (loc.value if loc else "") or "").strip()
        strat = (ev.get("expected_locator_strategy") or (loc.strategy if loc else "") or "").strip()
        plat = (loc.platform if loc else platform) or "android"

        # Always compute accurate impacted artifacts
        impacted = compute_impacted_artifacts(db, project_id, screen_id=q.screen_id, locator_key=val or None)
        q.impacted_json = json.dumps(impacted, ensure_ascii=False)

        # 1. Already verified on device -> close cleanly
        if loc is not None and (loc.verification_status or "").lower() == "verified":
            q.status = "dismissed"
            q.answer = f"Auto-resolved: locator '{val}' is already runtime-verified ({loc.strategy})."
            q.approved_by = "system:auto_resolve"
            q.approved_at = now
            resolved_verified.append(q.id)
            continue

        # 2. Diagnose root cause deterministically
        is_runtime_err = ":runtime_error" in (q.question_key or "") or "runtime_error" in (q.question or "")
        disable_auto_used = bool(ev.get("disable_id_locator_autocompletion"))
        diag = diagnose_locator_failure(
            error_detail=(q.reason if is_runtime_err else None),
            match_count=int(ev.get("match_count") or 0),
            visible=bool(ev.get("visible")),
            strategy=strat,
            value=val,
            platform=plat,
            screen_verified=ev.get("screen_verified"),
            disable_id_autocompletion=disable_auto_used,
        )

        # 3. Infrastructure error -> auto-close (never assign infra errors to QA!)
        if diag["is_infrastructure"]:
            q.status = "dismissed"
            q.answer = f"Auto-resolved ({diag['root_cause']}): {diag['summary']}"
            q.approved_by = "system:auto_resolve"
            q.approved_at = now
            hist = _loads(q.history_json, [])
            hist.append({"ts": now.isoformat(), "action": "auto_resolved_infra", "root_cause": diag["root_cause"]})
            q.history_json = json.dumps(hist, ensure_ascii=False)
            if loc is not None and (loc.verification_status or "").lower() == "invalid" and loc.last_verified_at is None:
                loc.verification_status = "figma_extracted"
            resolved_infra.append(q.id)
            continue

        # 4. Strategy mismatch or bare Android ID autocompletion -> auto-correct strategy & close technical QA
        if diag["root_cause"] in {"strategy_mismatch", "android_bare_id_autocompletion"}:
            rec_strat = diag.get("recommended_strategy") or "ID"
            if loc is not None and (loc.verification_status or "").lower() != "verified":
                loc.strategy = rec_strat
                if (loc.verification_status or "").lower() == "invalid" and loc.last_verified_at is None:
                    loc.verification_status = "figma_extracted"
                notes = loc.notes or ""
                if diag.get("disable_id_locator_autocompletion") and "disable_id_autocompletion=1" not in notes:
                    notes = f"{notes.rstrip(';')};disable_id_autocompletion=1".lstrip(";")
                if val and f"figma_id={val}" not in notes:
                    notes = f"{notes.rstrip(';')};figma_id={val}".lstrip(";")
                loc.notes = notes
            q.status = "dismissed"
            q.answer = (
                f"Auto-resolved ({diag['root_cause']}): {diag['summary']} "
                "Updated runtime strategy while preserving original Figma ID; ready for batch verification."
            )
            q.approved_by = "system:auto_resolve"
            q.approved_at = now
            hist = _loads(q.history_json, [])
            hist.append({"ts": now.isoformat(), "action": "auto_resolved_strategy", "root_cause": diag["root_cause"]})
            q.history_json = json.dumps(hist, ensure_ascii=False)
            resolved_strategy.append(q.id)
            continue

        # 5. Deduplicate remaining genuine clarifications
        dkey = dedup_clarification_key(
            project_id=project_id,
            screen_id=q.screen_id,
            platform=plat,
            locator_value=val,
            root_cause=diag["root_cause"],
            build_version=ev.get("build_version"),
        )
        if dkey in seen_dedup_keys:
            q.status = "dismissed"
            q.answer = f"Auto-closed duplicate clarification ({dkey})."
            q.approved_by = "system:dedup"
            q.approved_at = now
            deduplicated.append(q.id)
            continue
        seen_dedup_keys.add(dkey)
        remaining_open.append(
            {
                "id": q.id,
                "question_key": q.question_key,
                "root_cause": diag["root_cause"],
                "owner": diag["owner"],
                "locator_value": val,
                "impacted_cases": len(impacted["case_ids"]),
                "impacted_scripts": len(impacted["script_ids"]),
                "impacted_nav_flows": len(impacted["nav_flow_ids"]),
            }
        )

    db.flush()

    remap_res = None
    manifest_res = None
    if resolved_infra or resolved_strategy or resolved_verified or deduplicated:
        remap_res = remap_project_test_case_locators(db, project_id, platform=platform, commit=False)
        manifest_res = refresh_locator_manifests_for_project(db, project_id, platform=platform)

    if commit:
        db.commit()

    total_resolved = len(resolved_infra) + len(resolved_strategy) + len(resolved_verified) + len(deduplicated)
    return {
        "project_id": project_id,
        "platform": platform,
        "checked_open": len(open_rows),
        "auto_resolved_total": total_resolved,
        "resolved_infrastructure_ids": resolved_infra,
        "resolved_strategy_ids": resolved_strategy,
        "resolved_verified_ids": resolved_verified,
        "deduplicated_ids": deduplicated,
        "remaining_open_count": len(remaining_open),
        "remaining_open": remaining_open,
        "remap_summary": remap_res,
        "manifest_refresh": manifest_res,
        "message": (
            f"Auto-resolved {total_resolved} technical locator clarification(s) "
            f"({len(resolved_infra)} infrastructure, {len(resolved_strategy)} strategy/bare-ID, "
            f"{len(resolved_verified)} verified, {len(deduplicated)} duplicate); "
            f"{len(remaining_open)} genuine open clarification(s) remain."
        ),
    }
