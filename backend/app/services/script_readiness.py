"""Script readiness ladder — no generation or device execution."""
from __future__ import annotations

from enum import Enum
import json
import re

from sqlalchemy import func, or_, select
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
    """Return (requirement_met, not_applicable) for controlled execution clearance.

    Authoritative Figma-extracted locators clear Design→Ready-for-Execution so first
    controlled runtime validation is not blocked by a circular "must already be
    runtime-verified" gate. Runtime Verified remains a separate, evidence-backed rung.
    """
    cache = _project_readiness_cache(db, project_id, platform)
    tc = cache["tc_map"].get(case_id)
    if tc and _is_manual_only(tc.automation_tag, tc.automation_readiness):
        return True, True
    readiness = (tc.automation_readiness or "").lower() if tc else ""
    if "hardware" in readiness:
        return True, True
    # QA-approved hyperlink-open cases verify page-open success without destination-screen IDs.
    if tc is not None:
        try:
            td = json.loads(tc.test_data or "{}")
        except (TypeError, json.JSONDecodeError):
            td = {}
        meta = td.get("metadata") if isinstance(td, dict) and isinstance(td.get("metadata"), dict) else {}
        dest_policy = str(
            (meta or {}).get("destination_verification")
            or (td.get("destination_verification") if isinstance(td, dict) else "")
            or ""
        ).strip().casefold()
        if dest_policy in {
            "hyperlink_open_success",
            "hyperlink_opened",
            "no_target_screen_ids",
            "link_opens_page",
        }:
            return True, False
    case_locs = cache["locs_by_case"].get(case_id, [])
    screen_locs = cache["locs_by_screen"].get(tc.screen_id, []) if tc and tc.screen_id is not None else []
    pool = list(case_locs) + list(screen_locs)

    def _usable(rows: list) -> bool:
        for l in rows:
            status = (l.verification_status or "").strip().lower()
            source = (l.source or "").strip().lower()
            if status in {"verified", "imported", "mapped"}:
                return True
            if source in {"figma_extract", "figma_draft", "figma_authoritative"}:
                prov = (l.provenance_status or "").strip().lower()
                if status == "figma_extracted":
                    return True
                # DB default unverified + Figma authority still clears controlled execution.
                if status in {"", "unverified"} and prov in {
                    "", "figma_authoritative", "figma_extracted", "figma_draft",
                }:
                    return True
        return False

    if _usable(pool):
        return True, False
    from app.services.device_capture import PROV_APPROVED, SOURCE as DEVICE_SOURCE, STATUS_APPROVED

    if any(
        l.source == DEVICE_SOURCE and l.provenance_status == PROV_APPROVED and l.verification_status == STATUS_APPROVED
        for l in pool
    ):
        return True, False
    from app.services.developer_locators import PROV as DEV_PROV, SOURCE as DEV_SOURCE, STATUS as DEV_STATUS

    if any(
        l.source == DEV_SOURCE and l.provenance_status == DEV_PROV and l.verification_status == DEV_STATUS
        for l in pool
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
    # Runtime readiness is checked for every row on the Scripts and Dashboard
    # summaries. Load the small set of passed-result timestamps once per request
    # instead of issuing one existence query per script (N+1).
    cache_key = (int(project_id), str(platform or "android"))
    cache = db.info.setdefault("_passed_runtime_evidence", {})
    passed_by_case = cache.get(cache_key)
    if passed_by_case is None:
        rows = db.execute(
            select(ExecutionResult.case_id, func.max(ExecutionResult.finished_at), func.count())
            .join(Execution, ExecutionResult.execution_id == Execution.id)
            .where(
                ExecutionResult.project_id == project_id,
                ExecutionResult.status == "passed",
                Execution.platform == platform,
            )
            .group_by(ExecutionResult.case_id)
        ).all()
        passed_by_case = {
            str(result_case_id): (latest_finished_at, int(row_count or 0))
            for result_case_id, latest_finished_at, row_count in rows
        }
        cache[cache_key] = passed_by_case

    evidence = passed_by_case.get(case_id)
    if evidence is None:
        return False
    latest_finished_at, result_count = evidence
    if generated_at is None:
        return result_count > 0
    return latest_finished_at is not None and latest_finished_at >= generated_at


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


def _missing_required_fixtures(db: Session, case: TestCase, script: GeneratedScript) -> list[str]:
    """Check explicit fixture references without generating synthetic account identities."""
    payload = " ".join((case.test_data or "", script.semantic_json or ""))
    keys = tuple(sorted(set(re.findall(r"\bFIXTURE_[A-Z0-9_]+\b", payload))))
    if not keys:
        return []
    cache = db.info.setdefault("_script_fixture_missing", {})
    cache_key = (int(case.project_id), keys)
    if cache_key not in cache:
        from app.services.fixture_resolver import resolve_fixture_values

        resolution = resolve_fixture_values(db, case.project_id, keys)
        cache[cache_key] = tuple(sorted(resolution.get("missing") or []))
    return list(cache[cache_key])


_RESOLVED_QA_STATUSES = frozenset(
    {"approved", "resolved", "dismissed", "closed", "answered", "not_applicable"}
)


def _open_qa_blocking_ids(db: Session, project_id: int, raw_ids: object) -> list[int]:
    """Return case-scoped QA IDs that still block automation.

    Approved / dismissed clarifications no longer gate readiness. Unknown IDs stay
    blocking until the case metadata is cleared so stale references remain visible.
    """
    ids: list[int] = []
    if isinstance(raw_ids, list):
        for value in raw_ids:
            try:
                ids.append(int(value))
            except (TypeError, ValueError):
                continue
    if not ids:
        return []
    cache = db.info.setdefault("_script_open_qa_blocking", {})
    cache_key = (int(project_id), tuple(sorted(set(ids))))
    if cache_key in cache:
        return list(cache[cache_key])
    from app.models import QAClarification

    rows = {
        int(row.id): str(row.status or "").strip().lower()
        for row in db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.id.in_(sorted(set(ids))),
            )
        ).all()
    }
    open_ids = sorted(
        qid for qid in set(ids) if rows.get(qid) not in _RESOLVED_QA_STATUSES
    )
    cache[cache_key] = tuple(open_ids)
    return open_ids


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

    from app.services.universal_tc_rules import is_active_case

    bulk_cache = _project_readiness_cache(db, script.project_id, script.platform)
    case = bulk_cache["tc_map"].get(script.case_id)
    if case is None or not is_active_case(case):
        return ScriptReadinessStatus.BLOCKED
    # Manual-only cases must not inflate Blocked counts (stale scripts included).
    if _is_manual_only(case.automation_tag, case.automation_readiness):
        return ScriptReadinessStatus.NO_AUTOMATED_UI_COVERAGE
    try:
        case_data = json.loads(case.test_data or "{}")
    except (TypeError, json.JSONDecodeError):
        case_data = {}
    case_meta = case_data.get("metadata") if isinstance(case_data, dict) else {}
    if isinstance(case_meta, dict) and _open_qa_blocking_ids(db, case.project_id, case_meta.get("qa_blocking_ids")):
        return ScriptReadinessStatus.BLOCKED
    if _missing_required_fixtures(db, case, script):
        return ScriptReadinessStatus.BLOCKED

    cache_key = (int(script.project_id), str(script.platform or "android"))
    nav_cache: dict = db.info.setdefault("_platform_eligibility_nav_ctx", {})
    nav_ctx = nav_cache.get(cache_key)
    if nav_ctx is None:
        nav_ctx = _build_nav_context(db, script.project_id, platform=script.platform)
        nav_cache[cache_key] = nav_ctx
    gate_key = (*cache_key, case.case_id)
    nav_results = db.info.setdefault("_platform_eligibility_nav_results", {})
    nav_live = nav_results.get(gate_key)
    if nav_live is None:
        nav_live = _validate_nav_case(nav_ctx, case)
        nav_results[gate_key] = nav_live
    if nav_live["status"] == STATUS_NOT_APPLICABLE:
        return ScriptReadinessStatus.NOT_APPLICABLE
    if nav_live["status"] != STATUS_COMPLETE:
        return ScriptReadinessStatus.BLOCKED

    seq_cache: dict = db.info.setdefault("_platform_eligibility_seq_ctx", {})
    seq_ctx = seq_cache.get(cache_key)
    if seq_ctx is None:
        seq_ctx = _build_seq_context(db, script.project_id, platform=script.platform)
        seq_cache[cache_key] = seq_ctx
    seq_results = db.info.setdefault("_platform_eligibility_seq_results", {})
    seq_validation = seq_results.get(gate_key)
    if seq_validation is None:
        seq_validation = _validate_seq_case(seq_ctx, case)
        seq_results[gate_key] = seq_validation
    if seq_validation["status"] != STATUS_COMPLETE:
        return ScriptReadinessStatus.BLOCKED

    # Keep missing required platform IDs visible as a locator dependency instead
    # of collapsing them into a generic script blocker. NAV/SEQ are still hard
    # gates above; this only reclassifies otherwise-complete cases whose approved
    # platform mapping is pending.
    from app.services.automation_eligibility import evaluate_platform_locator_eligibility

    platform_eligibility = evaluate_platform_locator_eligibility(
        db, case, platform=script.platform
    )
    if platform_eligibility.get("status") == "Pending Locators":
        return ScriptReadinessStatus.PENDING_DEVELOPER_ID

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
    # A stale script whose only semantic blocker is a required approved-ID gap
    # remains Pending Developer ID. Other stale scripts stay Blocked. Superseded
    # cases were already rejected by the active-case gate above.
    if (script.syntax_message or "").startswith(("stale_superseded:", "outdated:")) or (
        isinstance(sem_pre, dict) and sem_pre.get("outdated") is True
    ):
        return ScriptReadinessStatus.BLOCKED
    live_gates_ok = nav_live["status"] == STATUS_COMPLETE and seq_validation["status"] == STATUS_COMPLETE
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
            from app.services.automation_eligibility import _key_is_non_mandatory_locator_gap

            req = {
                k for k in required_keys(td)
                if not _key_is_non_mandatory_locator_gap(k)
            }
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
    # Soft device-evidence gaps must not block Ready for Execution (circular gate).
    # Only unconfirmed / unapproved behavior remains a hard runtime blocker here.
    hard_runtime = [
        issue
        for issue in runtime_issues
        if "has not been approved" in str(issue).lower()
        or "unconfirmed" in str(issue).lower()
    ]
    if hard_runtime:
        return ScriptReadinessStatus.BLOCKED

    if _runtime_verified(db, script.project_id, script.case_id, script.platform, script.generated_at):
        return ScriptReadinessStatus.RUNTIME_VERIFIED

    loc_ok, loc_na = _locator_requirement_met(
        db, script.project_id, script.case_id, script.platform
    )
    # Ready for Execution: authoritative Figma/dev locators present (incl. figma_extracted /
    # authoritative unverified stamps) so controlled first-run validation is allowed.
    # Runtime Verified (above) still requires a passed device execution.
    if script.syntax_valid and loc_ok and not loc_na:
        return ScriptReadinessStatus.READY_FOR_EXECUTION

    # Design-time incomplete for execution clearance but script is otherwise coherent.
    nav_meta = sem.get("nav_path") if isinstance(sem, dict) else None
    nav_coherent = (
        isinstance(nav_meta, dict)
        and str(nav_meta.get("status") or "").lower() == "complete"
        and int(nav_meta.get("step_count") or 0) > 0
    )
    if _has_figma_or_unverified_locators(db, script.project_id, script.case_id, script.platform) or (
        int(sem.get("action_count") or 0) > 0
        or int(sem.get("assertion_count") or 0) > 0
        or nav_coherent
    ):
        return ScriptReadinessStatus.DESIGN_READY

    return ScriptReadinessStatus.BLOCKED
