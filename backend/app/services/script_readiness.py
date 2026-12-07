"""Script readiness ladder — no generation or device execution."""
from __future__ import annotations

from enum import Enum
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Execution, ExecutionResult, GeneratedScript, Locator, TestCase
from app.services.dashboard import _is_manual_only


class ScriptReadinessStatus(str, Enum):
    """Portal-facing ladder (spec §14)."""

    DRAFT = "Draft"
    BLOCKED = "Blocked"
    READY_FOR_EXECUTION = "Ready for Execution"
    RUNTIME_VERIFIED = "Runtime Verified"
    # Legacy aliases kept for callers/tests that still reference prior names
    GENERATED = "Draft"
    SYNTAX_VALID = "Draft"
    LOCATOR_VERIFIED = "Ready for Execution"
    READY = "Ready for Execution"


def _locator_requirement_met(
    db: Session, project_id: int, case_id: str, platform: str
) -> tuple[bool, bool]:
    """Return (requirement_met, not_applicable). Only verified/imported count as execution-ready."""
    tc = db.scalar(
        select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == case_id)
    )
    if tc and _is_manual_only(tc.automation_tag, tc.automation_readiness):
        return True, True
    readiness = (tc.automation_readiness or "").lower() if tc else ""
    if "hardware" in readiness:
        return True, True
    verified = db.scalar(
        select(Locator.id)
        .where(
            Locator.project_id == project_id,
            Locator.case_id == case_id,
            Locator.platform == platform,
            Locator.verification_status == "verified",
        )
        .limit(1)
    )
    if verified:
        return True, False
    imported = db.scalar(
        select(Locator.id)
        .where(
            Locator.project_id == project_id,
            Locator.case_id == case_id,
            Locator.platform == platform,
            Locator.verification_status == "imported",
        )
        .limit(1)
    )
    if imported:
        return True, False
    return False, False


def _has_figma_or_unverified_locators(
    db: Session, project_id: int, case_id: str, platform: str
) -> bool:
    tc = db.scalar(
        select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == case_id)
    )
    if tc and tc.screen_id:
        row = db.scalar(
            select(Locator.id)
            .where(
                Locator.project_id == project_id,
                Locator.platform == platform,
                Locator.screen_id == tc.screen_id,
                Locator.verification_status.in_(
                    ("figma_extracted", "unverified", "duplicate", "discovered")
                ),
            )
            .limit(1)
        )
        if row:
            return True
    row = db.scalar(
        select(Locator.id)
        .where(
            Locator.project_id == project_id,
            Locator.case_id == case_id,
            Locator.platform == platform,
            Locator.verification_status.in_(("figma_extracted", "unverified", "duplicate")),
        )
        .limit(1)
    )
    return row is not None


def _runtime_verified(db: Session, project_id: int, case_id: str, platform: str) -> bool:
    row = db.scalar(
        select(ExecutionResult.id)
        .join(Execution, ExecutionResult.execution_id == Execution.id)
        .where(
            ExecutionResult.project_id == project_id,
            ExecutionResult.case_id == case_id,
            ExecutionResult.status == "passed",
            Execution.platform == platform,
        )
        .limit(1)
    )
    return row is not None


def _semantic_blocked(script: GeneratedScript) -> bool:
    raw = getattr(script, "semantic_json", None)
    if not raw:
        return False
    try:
        data = json.loads(raw)
        return isinstance(data, dict) and bool(data.get("blocked"))
    except json.JSONDecodeError:
        return False


def compute_script_readiness(
    db: Session, script: GeneratedScript
) -> ScriptReadinessStatus:
    from app.services.figma_locator_sync import validate_script_figma_provenance

    provenance_issues = validate_script_figma_provenance(db, script)
    if provenance_issues:
        return ScriptReadinessStatus.BLOCKED

    from app.services.navigation_completeness import STATUS_COMPLETE, nav_path_status_for_case

    nav_gate = nav_path_status_for_case(db, script.project_id, script.case_id, platform=script.platform)
    if nav_gate["status"] != STATUS_COMPLETE:
        return ScriptReadinessStatus.BLOCKED
    try:
        sem = json.loads(script.semantic_json or "{}")
    except json.JSONDecodeError:
        sem = {}
    if not isinstance(sem, dict) or (sem.get("nav_path") or {}).get("status") != STATUS_COMPLETE:
        # Script predates the corrected path; regenerate before it can be execution-ready.
        return ScriptReadinessStatus.BLOCKED

    if _runtime_verified(db, script.project_id, script.case_id, script.platform):
        return ScriptReadinessStatus.RUNTIME_VERIFIED

    if not script.syntax_valid or _semantic_blocked(script):
        return ScriptReadinessStatus.BLOCKED

    loc_ok, loc_na = _locator_requirement_met(
        db, script.project_id, script.case_id, script.platform
    )
    if script.syntax_valid and (loc_ok or loc_na):
        return ScriptReadinessStatus.READY_FOR_EXECUTION

    # Syntax OK but only Figma-extracted / unverified locators → Draft (not execution-ready).
    if _has_figma_or_unverified_locators(db, script.project_id, script.case_id, script.platform):
        return ScriptReadinessStatus.DRAFT

    return ScriptReadinessStatus.BLOCKED
