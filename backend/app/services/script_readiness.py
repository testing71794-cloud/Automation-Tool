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
    NO_AUTOMATED_UI_COVERAGE = "No Automated UI Coverage"
    NOT_APPLICABLE = "Not Applicable (Platform Mismatch)"
    # Legacy aliases kept for callers/tests that still reference prior names
    GENERATED = "Draft"
    SYNTAX_VALID = "Draft"
    LOCATOR_VERIFIED = "Ready for Execution"
    READY = "Ready for Execution"


def _project_readiness_cache(db: Session, project_id: int, platform: str) -> dict:
    """Session-scoped bulk cache eliminating per-script N+1 SQLite queries (100% live per request)."""
    key = (int(project_id), str(platform or "android"))
    store: dict = db.info.setdefault("_script_readiness_bulk_cache", {})
    cached = store.get(key)
    if cached is not None:
        return cached
    tc_map = {
        tc.case_id: tc
        for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all()
    }
    locs = list(
        db.scalars(
            select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
        ).all()
    )
    locs_by_case: dict[str, list[Locator]] = {}
    locs_by_screen: dict[int, list[Locator]] = {}
    for l in locs:
        if l.case_id:
            locs_by_case.setdefault(l.case_id, []).append(l)
        if l.screen_id is not None:
            locs_by_screen.setdefault(l.screen_id, []).append(l)
    cached = {
        "tc_map": tc_map,
        "locs": locs,
        "locs_by_case": locs_by_case,
        "locs_by_screen": locs_by_screen,
        "design_rows_by_case": {},
        "runtime_issues_by_case": {},
    }
    store[key] = cached
    return cached


def _locator_requirement_met(
    db: Session, project_id: int, case_id: str, platform: str
) -> tuple[bool, bool]:
    """Return (requirement_met, not_applicable). Only verified/imported count as execution-ready."""
    cache = _project_readiness_cache(db, project_id, platform)
    tc = cache["tc_map"].get(case_id)
    if tc and _is_manual_only(tc.automation_tag, tc.automation_readiness):
        return True, True
    readiness = (tc.automation_readiness or "").lower() if tc else ""
    if "hardware" in readiness:
        return True, True
    case_locs = cache["locs_by_case"].get(case_id, [])
    if any(l.verification_status == "verified" for l in case_locs):
        return True, False
    if any(l.verification_status == "imported" for l in case_locs):
        return True, False
    from app.services.device_capture import PROV_APPROVED, SOURCE as DEVICE_SOURCE, STATUS_APPROVED

    if any(
        l.source == DEVICE_SOURCE and l.provenance_status == PROV_APPROVED and l.verification_status == STATUS_APPROVED
        for l in case_locs
    ):
        return True, False
    from app.services.developer_locators import PROV as DEV_PROV, SOURCE as DEV_SOURCE, STATUS as DEV_STATUS

    if any(
        l.source == DEV_SOURCE and l.provenance_status == DEV_PROV and l.verification_status == DEV_STATUS
        for l in case_locs
    ):
        return True, False
    if tc and tc.screen_id is not None:
        if any(
            l.source == DEV_SOURCE and l.provenance_status == DEV_PROV and l.verification_status == DEV_STATUS
            for l in cache["locs_by_screen"].get(tc.screen_id, [])
        ):
            return True, False
    return False, False


def _has_figma_or_unverified_locators(
    db: Session, project_id: int, case_id: str, platform: str
) -> bool:
    cache = _project_readiness_cache(db, project_id, platform)
    tc = cache["tc_map"].get(case_id)
    _statuses = {"figma_extracted", "unverified", "duplicate", "discovered"}
    if tc and tc.screen_id is not None:
        if any(l.verification_status in _statuses for l in cache["locs_by_screen"].get(tc.screen_id, [])):
            return True
    return any(l.verification_status in _statuses for l in cache["locs_by_case"].get(case_id, []))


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


_GENUINE_SCRIPT_BLOCK_RE = re.compile(
    r"Uncontrolled prerequisite|unsupported/manual step|Required Automation ID missing|"
    r"No executable functional/outcome assertions|has no Automation ID in Figma|hardware|"
    r"needs QA-provided test data|requires QA-provided test data|requires.*test data",
    re.IGNORECASE,
)


def _has_genuine_script_blocker(sem: dict) -> bool:
    if not isinstance(sem, dict) or not sem.get("blocked"):
        return False
    reasons = [str(r) for r in (sem.get("blocked_reasons") or [])]
    return any(_GENUINE_SCRIPT_BLOCK_RE.search(r) for r in reasons)


def compute_script_readiness(
    db: Session, script: GeneratedScript
) -> ScriptReadinessStatus:
    try:
        sem_pre = json.loads(script.semantic_json or "{}")
    except json.JSONDecodeError:
        sem_pre = {}
    if isinstance(sem_pre, dict) and sem_pre.get("platform_not_applicable"):
        return ScriptReadinessStatus.NOT_APPLICABLE

    from app.services.figma_locator_sync import validate_script_figma_provenance

    provenance_issues = validate_script_figma_provenance(db, script)
    if provenance_issues:
        return ScriptReadinessStatus.BLOCKED

    from app.services.navigation_completeness import (
        STATUS_COMPLETE,
        STATUS_NOT_APPLICABLE,
        build_nav_path_context as _build_nav_context,
        validate_case as _validate_nav_case,
    )
    from app.services.test_case_sequence import (
        build_sequence_context as _build_seq_context,
        validate_sequence_case as _validate_seq_case,
    )

    bulk_cache = _project_readiness_cache(db, script.project_id, script.platform)
    case = bulk_cache["tc_map"].get(script.case_id)
    if case is None:
        return ScriptReadinessStatus.BLOCKED

    cache_key = (int(script.project_id), str(script.platform or "android"))
    nav_cache: dict = db.info.setdefault("_script_readiness_nav_ctx", {})
    nav_ctx = nav_cache.get(cache_key)
    if nav_ctx is None:
        nav_ctx = _build_nav_context(db, script.project_id, platform=script.platform)
        nav_cache[cache_key] = nav_ctx
    nav_live = _validate_nav_case(nav_ctx, case)
    if nav_live["status"] == STATUS_NOT_APPLICABLE:
        return ScriptReadinessStatus.NOT_APPLICABLE
    if nav_live["status"] != STATUS_COMPLETE:
        return ScriptReadinessStatus.BLOCKED

    seq_cache: dict = db.info.setdefault("_script_readiness_seq_ctx", {})
    seq_ctx = seq_cache.get(cache_key)
    if seq_ctx is None:
        seq_ctx = _build_seq_context(db, script.project_id, platform=script.platform)
        seq_cache[cache_key] = seq_ctx
    if _validate_seq_case(seq_ctx, case)["status"] != STATUS_COMPLETE:
        return ScriptReadinessStatus.BLOCKED
    sem = sem_pre
    # Live NAV/SEQ validation is canonical; stale semantic_json from older generations must not
    # block scripts after approved sources and case steps have been reconciled.

    if isinstance(sem, dict) and sem.get("coverage_status") == "no_automated_ui_coverage":
        reasons = [str(r) for r in (sem.get("blocked_reasons") or [])]
        non_cov = [r for r in reasons if "No automated UI verification coverage" not in r]
        if not non_cov:
            return ScriptReadinessStatus.NO_AUTOMATED_UI_COVERAGE

    if script.syntax_valid and _developer_id_only_block(script):
        return ScriptReadinessStatus.PENDING_DEVELOPER_ID
    live_gates_ok = nav_live["status"] == STATUS_COMPLETE and _validate_seq_case(seq_ctx, case)["status"] == STATUS_COMPLETE
    if not script.syntax_valid:
        return ScriptReadinessStatus.BLOCKED
    if _semantic_blocked(script) and (not live_gates_ok or _has_genuine_script_blocker(sem)):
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
                dr_cache = bulk_cache["design_rows_by_case"]
                if script.case_id not in dr_cache:
                    dr_cache[script.case_id] = _locators_for_case(
                        db, script.project_id, script.case_id, script.platform, allow_figma_extracted=True
                    )
                design_rows = dr_cache[script.case_id]
                design_keys = {r.element_key for r in design_rows if r.element_key} | {
                    r.value for r in design_rows if r.value
                }
                if any(k not in design_keys for k in req):
                    return ScriptReadinessStatus.BLOCKED

    if case is not None:
        ri_cache = bulk_cache["runtime_issues_by_case"]
        if script.case_id not in ri_cache:
            ri_cache[script.case_id] = structured_runtime_issues(db, case, script.platform)
        runtime_issues = ri_cache[script.case_id]
    else:
        runtime_issues = []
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
