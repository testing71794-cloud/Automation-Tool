"""Deterministic automation capability vs execution readiness classifier (Phase 2).

Separates:
  - Automation Capability: Automatable | Partially Automatable | Manual-only
  - Execution Readiness:   Execution Ready | Design Ready | Pending Script |
                           Pending Runtime Validation | Pending Developer ID Implementation | Blocked

Missing scripts, unavailable devices, unverified locators, and unresolved navigation
never classify an Appium-automatable case as Manual-only. Onboarding/marketing copy
mentioning hardware (e.g. "HP Sprocket Sense printer") does not mark non-hardware
screens as hardware-blocked.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import GeneratedScript, Locator, Screen, TestCase
from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness

_READINESS_LABELS = frozenset(
    {
        "Execution Ready",
        "Design Ready",
        "Pending Script",
        "Pending Runtime Validation",
        "Pending Developer ID Implementation",
        "Blocked",
    }
)

# Genuine hardware-only interactions (physical printer pairing, print output, paper/LED, NFC/BLE hardware)
_TRUE_HARDWARE_MODULE_HINTS = ("printer", "print", "firmware", "bluetooth", "hardware", "ble", "paper", "zink")
_TRUE_HARDWARE_STEP_RE = re.compile(
    r"\b(pair\s+printer|bluetooth\s+pairing|physical\s+printer|print\s+photo|load\s+paper|led\s+blink|firmware\s+flash|usb\s+printer)\b",
    re.IGNORECASE,
)
_NON_HARDWARE_MODULES = {"splash", "onboarding", "sign up", "signup", "log in", "login", "forgot password", "authentication", "errors"}


def _is_genuinely_hardware_only(case: TestCase, screen: Screen | None) -> bool:
    mod = (case.module or "").strip().lower()
    if mod in _NON_HARDWARE_MODULES:
        return False
    sname = ((screen.name if screen else "") or "").lower()
    if any(tok in sname for tok in ("splash", "onboarding", "sign up", "log in", "login", "forgot password", "privacy policy")):
        return False
    text = f"{case.title or ''} {case.steps or ''}"
    if any(h in mod for h in _TRUE_HARDWARE_MODULE_HINTS) and _TRUE_HARDWARE_STEP_RE.search(text):
        return True
    return False


def classify_case_eligibility(
    db: Session,
    case: TestCase,
    *,
    screen: Screen | None = None,
    screen_loc_count: int = 0,
    script: GeneratedScript | None = None,
    platform: str = "android",
) -> dict[str, Any]:
    """Return authoritative capability, readiness, and clickable blocker diagnostics."""
    scr = screen or (db.get(Screen, case.screen_id) if case.screen_id else None)
    text = f"{case.title or ''} {case.steps or ''} {case.expected_result or ''}".lower()

    # 1. Automation capability (independent of whether a script/device/locator exists yet)
    if _is_genuinely_hardware_only(case, scr):
        capability = "Manual-only"
        cap_reason = "Requires physical printer hardware or external Bluetooth/print fixture not automatable via Appium alone."
    elif "visual presentation" in (case.title or "").lower() and screen_loc_count == 0:
        capability = "Partially Automatable"
        cap_reason = (
            "Layout/typography aesthetic checks are visual, while element presence/text assertions are Appium-automatable "
            "once Figma Automation IDs are annotated."
        )
    else:
        capability = "Automatable"
        cap_reason = "All steps use Appium-supported mobile actions (launch, auto-transition, tap, swipe, text entry, visibility/state assertions)."

    # 2. Execution readiness (derived from actual script & design evidence)
    missing_dependency: str | None = None
    affected_step: str | None = None
    source_ref: str | None = None
    recommended_resolution: str | None = None
    blocker_reasons: list[str] = []

    if capability == "Manual-only":
        readiness = "Blocked"
        missing_dependency = "Physical hardware / printer fixture"
        recommended_resolution = "Execute manually on physical printer fixture or keep excluded from Appium-only runs."
        blocker_reasons = [cap_reason]
    elif script is None:
        readiness = "Pending Script"
        missing_dependency = f"Generated {platform.upper()} Appium Python script"
        recommended_resolution = "Click Generate Scripts on the Scripts page (no physical device required)."
    else:
        st = compute_script_readiness(db, script)
        try:
            sem = json.loads(script.semantic_json or "{}")
        except Exception:
            sem = {}
        raw_blockers = list(sem.get("blocked_reasons") or []) if isinstance(sem, dict) else []

        if st == ScriptReadinessStatus.RUNTIME_VERIFIED:
            readiness = "Execution Ready"
        elif st == ScriptReadinessStatus.READY_FOR_EXECUTION:
            readiness = "Execution Ready"
        elif st == ScriptReadinessStatus.DESIGN_READY:
            readiness = "Design Ready"
        elif st == ScriptReadinessStatus.DRAFT:
            readiness = "Pending Runtime Validation"
        elif st == ScriptReadinessStatus.NOT_APPLICABLE:
            readiness = "Not Applicable (Platform Mismatch)"
            blocker_reasons = [
                f"PLATFORM_MISMATCH: Case is not applicable on {platform.upper()}."
            ]
            missing_dependency = None
            recommended_resolution = f"Execute on the applicable target platform (skipped automatically on {platform.upper()})."
        elif st == ScriptReadinessStatus.NO_AUTOMATED_UI_COVERAGE:
            readiness = "No Automated UI Coverage"
            blocker_reasons = raw_blockers or [
                "No automated UI verification coverage is available (0 applicable elements with valid Figma or approved developer-provided locators)."
            ]
            missing_dependency = "Figma Dev Mode Automation IDs (0 locator-supported UI elements)"
            affected_step = "Screen element verification"
            recommended_resolution = "Informational: Excluded from executable regression suites unless Figma Automation IDs are added."
        else:
            readiness = (
                "Pending Developer ID Implementation"
                if st == ScriptReadinessStatus.PENDING_DEVELOPER_ID
                else "Blocked"
            )
            blocker_reasons = raw_blockers or (
                [script.syntax_message] if not script.syntax_valid and script.syntax_message else []
            )
            if not blocker_reasons:
                if screen_loc_count == 0 and scr is not None:
                    blocker_reasons = [
                        f"Screen '{scr.name or scr.screen_code}' has 0 Automation IDs in Figma."
                    ]
                else:
                    blocker_reasons = ["Blocked by missing Figma Automation ID or unresolved navigation prerequisite."]
            first = blocker_reasons[0]
            if "no Figma anchor locator" in first or screen_loc_count == 0:
                missing_dependency = f"Figma Dev Mode Automation IDs on {scr.screen_code if scr else 'target screen'}"
                affected_step = "Screen load & element verification"
                source_ref = f"Figma node {scr.figma_node_id}" if scr else None
                recommended_resolution = (
                    "UX/Dev: Add 'Automation ID: <id>' Dev Mode annotations in Figma (or provide developer locator spec), then re-sync & regenerate script."
                )
            elif "has no Automation ID in Figma" in first:
                missing_dependency = first
                affected_step = "Navigation trigger step"
                source_ref = f"NAV-PATH-001 ({case.case_id})"
                recommended_resolution = (
                    "UX/Dev: Annotate the navigation trigger control in Figma with its Automation ID, then re-evaluate."
                )
            elif "hardware" in first.lower():
                missing_dependency = "Physical printer / hardware fixture"
                recommended_resolution = "Re-evaluate if screen does not require physical printer hardware."
            else:
                missing_dependency = first
                recommended_resolution = "Review QA Clarifications / Locators and click Re-evaluate."

    execution_eligible = (
        capability != "Manual-only"
        and (case.approval_status or "").lower() == "approved"
        and readiness in {"Design Ready", "Execution Ready", "Pending Runtime Validation"}
    )

    return {
        "case_id": case.case_id,
        "approval_status": case.approval_status or "draft",
        "automation_capability": capability,
        "capability_reason": cap_reason,
        "execution_readiness": readiness,
        "execution_eligible": execution_eligible,
        "screen_code": scr.screen_code if scr else None,
        "screen_name": scr.name if scr else None,
        "screen_locator_count": screen_loc_count,
        "has_script": script is not None,
        "script_syntax_valid": bool(script.syntax_valid) if script else None,
        "reason": blocker_reasons[0] if blocker_reasons else cap_reason,
        "blocker_reasons": blocker_reasons,
        "affected_step": affected_step,
        "missing_dependency": missing_dependency,
        "source_ref": source_ref,
        "recommended_resolution": recommended_resolution,
    }


def recalculate_project_eligibility(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
) -> dict[str, Any]:
    """Recalculate automation_tag and clean stale false blockers across all project cases.

    Strictly preserves case_id, approval_status, approved_by, approved_at, steps,
    expected_result, and test_data.
    """
    cases = list(
        db.scalars(
            select(TestCase)
            .where(TestCase.project_id == project_id)
            .order_by(TestCase.sequence_index, TestCase.case_id)
        ).all()
    )
    screens = {
        s.id: s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
    }
    locs_by_screen = Counter(
        l.screen_id
        for l in db.scalars(
            select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
        ).all()
        if l.screen_id is not None
    )
    scripts = {
        s.case_id: s
        for s in db.scalars(
            select(GeneratedScript).where(
                GeneratedScript.project_id == project_id,
                GeneratedScript.platform == platform,
            )
        ).all()
    }

    before_tags = Counter((c.automation_tag or "Unset") for c in cases)
    updated_cases = 0
    cleared_false_hardware = 0
    cap_counts: Counter[str] = Counter()
    ready_counts: Counter[str] = Counter()

    for c in cases:
        scr = screens.get(c.screen_id) if c.screen_id else None
        loc_cnt = locs_by_screen.get(c.screen_id, 0) if c.screen_id else 0
        sc = scripts.get(c.case_id)
        info = classify_case_eligibility(
            db, c, screen=scr, screen_loc_count=loc_cnt, script=sc, platform=platform
        )
        cap = info["automation_capability"]
        cap_counts[cap] += 1
        ready_counts[info["execution_readiness"]] += 1

        # Clear stale false hardware scope on non-hardware screens (e.g. Onboarding Step 1 marketing text)
        if cap != "Manual-only" and (c.scope or "").lower().startswith("requires physical printer"):
            c.scope = None
            cleared_false_hardware += 1
            updated_cases += 1

        # Update automation_tag to reflect true capability (never downgrading approval_status!)
        desired_tag = (
            "Manual"
            if cap == "Manual-only"
            else ("Partially Automatable" if cap == "Partially Automatable" else "Automatable")
        )
        if (c.automation_tag or "") != desired_tag:
            c.automation_tag = desired_tag
            updated_cases += 1

        # Synchronize automation_readiness summary without touching approval_status
        desired_rd = info["execution_readiness"]
        if (c.automation_readiness or "").startswith("draft|hardware_blocked") and cap != "Manual-only":
            c.automation_readiness = desired_rd
            updated_cases += 1
        elif c.automation_readiness != desired_rd and desired_rd in _READINESS_LABELS:
            c.automation_readiness = desired_rd

    db.commit()
    after_tags = Counter((c.automation_tag or "Unset") for c in cases)
    return {
        "project_id": project_id,
        "platform": platform,
        "total_cases": len(cases),
        "approved_preserved": sum(1 for c in cases if (c.approval_status or "").lower() == "approved"),
        "updated_cases": updated_cases,
        "cleared_false_hardware_scopes": cleared_false_hardware,
        "before_tags": dict(before_tags),
        "after_tags": dict(after_tags),
        "by_capability": dict(cap_counts),
        "by_readiness": dict(ready_counts),
    }


def explain_case_eligibility(
    db: Session,
    project_id: int,
    case_id: str,
    *,
    platform: str = "android",
) -> dict[str, Any]:
    case = db.scalar(
        select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == case_id)
    )
    if case is None:
        raise ValueError(f"Test case {case_id} not found in project {project_id}")
    scr = db.get(Screen, case.screen_id) if case.screen_id else None
    loc_cnt = (
        len(
            db.scalars(
                select(Locator.id).where(
                    Locator.project_id == project_id,
                    Locator.screen_id == case.screen_id,
                    Locator.platform == platform,
                )
            ).all()
        )
        if case.screen_id
        else 0
    )
    sc = db.scalar(
        select(GeneratedScript).where(
            GeneratedScript.project_id == project_id,
            GeneratedScript.case_id == case_id,
            GeneratedScript.platform == platform,
        )
    )
    return classify_case_eligibility(
        db, case, screen=scr, screen_loc_count=loc_cnt, script=sc, platform=platform
    )
