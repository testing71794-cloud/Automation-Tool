"""Script readiness ladder — no generation or device execution."""
from __future__ import annotations

from enum import Enum
import json
import re

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import Execution, ExecutionResult, GeneratedScript, Locator, TestCase
from app.services.dashboard import _is_manual_only


class ScriptReadinessStatus(str, Enum):
    """Portal-facing ladder decoupling design-time preparation from runtime verification."""

    DRAFT = "Draft"
    DESIGN_READY = "Design Ready / Pending Runtime Validation"
    BLOCKED = "Blocked"
    READY_FOR_EXECUTION = "Ready for Execution"
    RUNTIME_VERIFIED = "Runtime Verified"
    PENDING_DEVELOPER_ID = "Pending Developer ID Implementation"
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
    from app.services.device_capture import PROV_APPROVED, SOURCE as DEVICE_SOURCE, STATUS_APPROVED

    device_approved = db.scalar(
        select(Locator.id)
        .where(
            Locator.project_id == project_id,
            Locator.case_id == case_id,
            Locator.platform == platform,
            Locator.source == DEVICE_SOURCE,
            Locator.provenance_status == PROV_APPROVED,
            Locator.verification_status == STATUS_APPROVED,
        )
        .limit(1)
    )
    if device_approved:
        return True, False
    from app.services.developer_locators import PROV as DEV_PROV, SOURCE as DEV_SOURCE, STATUS as DEV_STATUS

    dev_filters = [Locator.case_id == case_id]
    if tc and tc.screen_id:
        dev_filters.append(Locator.screen_id == tc.screen_id)
    developer = db.scalar(
        select(Locator.id)
        .where(
            Locator.project_id == project_id,
            Locator.platform == platform,
            Locator.source == DEV_SOURCE,
            Locator.provenance_status == DEV_PROV,
            Locator.verification_status == DEV_STATUS,
            or_(*dev_filters),
        )
        .limit(1)
    )
    if developer:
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


def _runtime_verified(db: Session, project_id: int, case_id: str, platform: str, generated_at=None) -> bool:
    row = db.scalar(
        select(ExecutionResult.id)
        .join(Execution, ExecutionResult.execution_id == Execution.id)
        .where(
            ExecutionResult.project_id == project_id,
            ExecutionResult.case_id == case_id,
            ExecutionResult.status == "passed",
            Execution.platform == platform,
            ExecutionResult.finished_at >= generated_at if generated_at is not None else True,
        )
        .limit(1)
    )
    return row is not None


# Blocked reasons that are ONLY a missing developer/Figma Automation ID (never a navigation or hardware gap).
DEVELOPER_ID_BLOCK_RE = re.compile(
    r"no Figma anchor locator|has no Automation ID in Figma|Automation ID", re.IGNORECASE
)


def _developer_id_only_block(script: GeneratedScript) -> bool:
    """True when every blocked reason is a missing developer/Figma Automation ID (Pending Developer ID Implementation)."""
    try:
        data = json.loads(script.semantic_json or "{}")
    except json.JSONDecodeError:
        return False
    if not isinstance(data, dict) or not data.get("blocked"):
        return False
    reasons = [str(r) for r in (data.get("blocked_reasons") or [])]
    return bool(reasons) and all(DEVELOPER_ID_BLOCK_RE.search(r) for r in reasons)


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

    from app.services.navigation_completeness import (
        STATUS_COMPLETE,
        build_nav_path_context as _build_nav_context,
        validate_case as _validate_nav_case,
    )
    from app.services.test_case_sequence import (
        build_sequence_context as _build_seq_context,
        validate_sequence_case as _validate_seq_case,
    )

    case = db.scalar(
        select(TestCase).where(
            TestCase.project_id == script.project_id, TestCase.case_id == script.case_id
        )
    )
    if case is None:
        return ScriptReadinessStatus.BLOCKED

    cache_key = (int(script.project_id), str(script.platform or "android"))
    nav_cache: dict = db.info.setdefault("_script_readiness_nav_ctx", {})
    nav_ctx = nav_cache.get(cache_key)
    if nav_ctx is None:
        nav_ctx = _build_nav_context(db, script.project_id, platform=script.platform)
        nav_cache[cache_key] = nav_ctx
    if _validate_nav_case(nav_ctx, case)["status"] != STATUS_COMPLETE:
        return ScriptReadinessStatus.BLOCKED

    seq_cache: dict = db.info.setdefault("_script_readiness_seq_ctx", {})
    seq_ctx = seq_cache.get(cache_key)
    if seq_ctx is None:
        seq_ctx = _build_seq_context(db, script.project_id, platform=script.platform)
        seq_cache[cache_key] = seq_ctx
    if _validate_seq_case(seq_ctx, case)["status"] != STATUS_COMPLETE:
        return ScriptReadinessStatus.BLOCKED
    try:
        sem = json.loads(script.semantic_json or "{}")
    except json.JSONDecodeError:
        sem = {}
    if not isinstance(sem, dict) or (sem.get("nav_path") or {}).get("status") != STATUS_COMPLETE:
        # Script predates the corrected path; regenerate before it can be execution-ready.
        return ScriptReadinessStatus.BLOCKED
    if (sem.get("tc_seq") or {}).get("status") != STATUS_COMPLETE:
        # Script predates TC-SEQ-001 element verification; regenerate before it can be execution-ready.
        return ScriptReadinessStatus.BLOCKED

    if script.syntax_valid and _developer_id_only_block(script):
        return ScriptReadinessStatus.PENDING_DEVELOPER_ID
    if not script.syntax_valid or _semantic_blocked(script):
        return ScriptReadinessStatus.BLOCKED

    from app.services.runtime_evidence_gate import required_keys, structured_runtime_issues
    from app.services.script_generator import _locators_for_case
    if case is not None:
        try:
            td = json.loads(case.test_data or "{}")
        except (ValueError, TypeError):
            td = {}
        if isinstance(td, dict):
            if (td.get("metadata") or {}).get("generation_evidence") == "unconfirmed_behavior":
                return ScriptReadinessStatus.BLOCKED
            req = required_keys(td)
            if req:
                # Design-time check: every required locator key must exist in authoritative Figma/dev locators
                design_rows = _locators_for_case(
                    db, script.project_id, script.case_id, script.platform, allow_figma_extracted=True
                )
                design_keys = {r.element_key for r in design_rows if r.element_key} | {
                    r.value for r in design_rows if r.value
                }
                if any(k not in design_keys for k in req):
                    return ScriptReadinessStatus.BLOCKED

    runtime_issues = structured_runtime_issues(db, case, script.platform) if case is not None else []
    if not runtime_issues:
        if _runtime_verified(db, script.project_id, script.case_id, script.platform, script.generated_at):
            return ScriptReadinessStatus.RUNTIME_VERIFIED

        loc_ok, loc_na = _locator_requirement_met(
            db, script.project_id, script.case_id, script.platform
        )
        # Only promote to READY_FOR_EXECUTION when verified/imported/developer locators exist
        # (never stamp unverified manual/gesture cases Ready for Execution without runtime proof).
        if script.syntax_valid and loc_ok and not loc_na:
            return ScriptReadinessStatus.READY_FOR_EXECUTION

    # Design-time complete (syntax valid, NAV-PATH-001 & TC-SEQ-001 pass, Figma locators or
    # automatable gestures/waits compiled cleanly), pending runtime device validation.
    if _has_figma_or_unverified_locators(db, script.project_id, script.case_id, script.platform) or (
        int(sem.get("action_count") or 0) > 0 or int(sem.get("assertion_count") or 0) > 0
    ):
        return ScriptReadinessStatus.DESIGN_READY

    return ScriptReadinessStatus.BLOCKED
