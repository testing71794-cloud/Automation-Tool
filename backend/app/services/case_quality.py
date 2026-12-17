"""Shared deterministic test-case quality gates used by review and approval."""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DfdNavigationEdge, DfdVersion, Element, Locator, QAClarification, Screen
from app.services.universal_tc_rules import canonical_logical_form_key

QUALITY_RULE_ID = "TC-GEN-UNIV-001"
_WEAK_ORACLE_KINDS = {"visible", "screen_visible", "enabled"}
_BEHAVIORAL_KINDS = {
    "boundary_accepted",
    "boundary_rejected",
    "edge_behavior_verified",
    "input_accepted",
    "no_crash_or_unexpected_nav",
    "no_unintended_navigation",
    "no_validation_error",
    "stays_on_screen",
    "validation_error_displayed",
}


def _loads(raw: str | None) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _quality_index(db: Session, project_id: int) -> dict[str, Any]:
    cache = db.info.setdefault("_case_quality_index", {})
    if project_id not in cache:
        locators = list(db.scalars(select(Locator).where(Locator.project_id == project_id)).all())
        locator_rows: dict[tuple[str, str, int | None], list[Locator]] = {}
        for locator in locators:
            locator_rows.setdefault(
                ((locator.platform or "").strip().lower(), locator.element_key or "", locator.screen_id), []
            ).append(locator)
        versions = list(db.scalars(select(DfdVersion).where(DfdVersion.project_id == project_id)).all())
        approved_versions = {v.id for v in versions if (v.approval_status or "").lower() == "approved"}
        qa_rows = list(
            db.scalars(
                select(QAClarification).where(
                    QAClarification.project_id == project_id,
                    QAClarification.status == "approved",
                )
            ).all()
        )
        edges = list(
            db.scalars(
                select(DfdNavigationEdge).where(
                    DfdNavigationEdge.project_id == project_id,
                    DfdNavigationEdge.status == "approved",
                )
            ).all()
        )
        cache[project_id] = {
            "locators": locator_rows,
            "qa": {q.id: q for q in qa_rows},
            "edges": {e.id: e for e in edges if e.version_id in approved_versions},
            "versions": approved_versions,
            "screens": {
                screen.id: screen
                for screen in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
            },
            "elements": {
                (element.screen_id, element.element_key): element
                for element in db.scalars(select(Element).where(Element.project_id == project_id)).all()
                if element.screen_id and element.element_key
            },
        }
    return cache[project_id]


def _usable_locator(locator: Locator) -> bool:
    source = (locator.source or "").strip().lower()
    provenance = (locator.provenance_status or "").strip().lower()
    verification = (locator.verification_status or "").strip().lower()
    review = (locator.review_status or "").strip().lower()
    source_ok = (
        source in {"figma_extract", "figma_authoritative", "figma_draft"}
        and provenance == "figma_authoritative"
    ) or (source == "developer_provided" and provenance == "developer_provided") or (
        source == "device_captured" and provenance == "device_captured_approved"
    )
    return bool(
        source_ok
        and not locator.screen_removed
        and verification not in {"stale", "superseded", "duplicate", "rejected"}
        and review not in {"rejected", "superseded"}
    )


def _is_semantic_destination_state_marker(target: Screen, element: Element | None) -> bool:
    if element is None:
        return False
    key = str(element.element_key or "")
    name = str(element.name or "")
    copy = str(element.expected_copy or "")
    utility_re = re.compile(r"(?:top[ _-]*bar|status[ _-]*bar|clock|battery|carrier|signal|wifi|navigation[ _-]*bar)", re.I)
    if utility_re.search(f"{key} {name}") or re.fullmatch(r"\s*\d{1,2}:\d{2}(?:\s*[ap]m)?\s*", copy, re.I):
        return False
    semantic = f"{key} {name} {copy}"
    explicit = re.search(
        r"(?:logged[ _-]*in|authenticated|signed[ _-]*in|success(?:ful)?|confirmation|completed)",
        semantic,
        re.I,
    )
    target_state = re.search(
        r"\b(logged[ _-]*in|authenticated|signed[ _-]*in|account home|success(?:ful)?|confirmation|completed)\b",
        f"{target.screen_code or ''} {target.name or ''}",
        re.I,
    )
    identity = target_state and re.search(
        r"(?:user[ _-]*name|username|account[ _-]*(?:name|identity)|profile[ _-]*name|welcome)",
        semantic,
        re.I,
    )
    return bool(explicit or identity)


def _has_approved_destination_state_oracle(
    db: Session,
    project_id: int,
    case: Any,
    data: dict[str, Any],
    platform: str,
) -> bool:
    from app.services.requirement_scenario_resolver import SUPPORTED_ASSERTION_KINDS

    index = _quality_index(db, project_id)
    screens = index["screens"]
    expected_screens = {str(x).split("__", 1)[0].upper() for x in (data.get("expected_screens") or [])}
    source_screen = screens.get(case.screen_id)
    if source_screen is None:
        return False
    for assertion in data.get("assertions") or []:
        if not isinstance(assertion, dict):
            continue
        kind = str(assertion.get("kind") or "").strip().lower()
        if kind not in SUPPORTED_ASSERTION_KINDS or kind != "visible":
            continue
        if assertion.get("behavioral_oracle") != "approved_destination_state":
            continue
        locator_key = str(assertion.get("locator_key") or "").strip()
        try:
            target_id = int(assertion.get("target_screen_id"))
        except (TypeError, ValueError):
            continue
        target = screens.get(target_id)
        if target is None or target_id == case.screen_id:
            continue
        if (target.screen_code or "").split("__", 1)[0].upper() not in expected_screens:
            continue
        if canonical_logical_form_key(source_screen) != canonical_logical_form_key(
            screens.get(assertion.get("source_state_screen_id")) or source_screen
        ):
            continue
        locator_rows = index["locators"].get((platform, locator_key, target_id), [])
        if not any(_usable_locator(row) for row in locator_rows):
            # Manual functional cases remain valid without selectors. A locator is mandatory
            # here only when the candidate claims the destination-state oracle is executable.
            if assertion.get("method") != "manual_missing_locator":
                continue
        element = index["elements"].get((target_id, locator_key))
        if not _is_semantic_destination_state_marker(target, element):
            continue
        evidence_ok = False
        for ref in assertion.get("evidence_refs") or []:
            text = str(ref or "")
            qa_match = re.fullmatch(r"qa_clarification_id:(\d+)", text)
            edge_match = re.fullmatch(r"dfd_edge:(\d+)", text)
            if qa_match:
                qa = index["qa"].get(int(qa_match.group(1)))
                if qa and (target.screen_code or "").split("__", 1)[0].lower() in (qa.answer or "").lower():
                    evidence_ok = True
            elif edge_match:
                edge = index["edges"].get(int(edge_match.group(1)))
                edge_source = screens.get(edge.source_screen_id) if edge else None
                if (
                    edge
                    and edge.target_screen_id == target_id
                    and edge_source is not None
                    and canonical_logical_form_key(edge_source) == canonical_logical_form_key(source_screen)
                    and (edge.outcome or "").lower() == "positive"
                ):
                    evidence_ok = True
        if evidence_ok:
            return True
    return False


def evaluate_case_quality(
    db: Session,
    project_id: int,
    case: Any,
    *,
    platform: str = "android",
) -> dict[str, Any]:
    """Apply the same universal generation gates during preview and approval."""
    from app.services.requirement_scenario_resolver import SUPPORTED_ASSERTION_KINDS
    from app.services.universal_tc_rules import FEASIBILITY_AUTOMATABLE

    data = _loads(case.test_data)
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    from app.services.test_generator import detect_generic_placeholder

    placeholder = detect_generic_placeholder(case)
    if placeholder:
        return {
            "eligible": False,
            "rule": QUALITY_RULE_ID,
            "status": "rejected_quality_gate",
            "reason": f"Generic placeholder or duplicate gap-coverage case ({placeholder}).",
        }
    from app.services.test_case_rule_reconcile import _is_pre_submit_control_state_case

    if _is_pre_submit_control_state_case(case, data):
        blob = " ".join(str(x or "") for x in (case.title, data.get("objective"), metadata.get("objective")))
        for a in data.get("assertions") or []:
            if not isinstance(a, dict):
                continue
            if str(a.get("kind") or "").strip().lower() == "screen_visible":
                sc = str(a.get("screen_code") or "").upper()
                if sc.startswith("CR_"):
                    return {
                        "eligible": False,
                        "rule": QUALITY_RULE_ID,
                        "status": "rejected_objective_mismatch",
                        "reason": (
                            "Pre-submit control-state case must stay on the source screen; "
                            f"remove post-success Home oracle conflicting with objective '{blob[:120]}'."
                        ),
                    }
    if metadata.get("generation_evidence") == "unconfirmed_behavior":
        reason = metadata.get("clarification_reason") or "Approved behavior, test data, and expected outcome are required."
        return {"eligible": False, "rule": "GEN-EVIDENCE-001", "status": "blocked_by_qa", "reason": reason}

    actions = [a for a in (data.get("actions") or []) if isinstance(a, dict)]
    action_kinds = {str(a.get("kind") or "").strip().lower() for a in actions}
    test_type = (case.test_type or "").strip().lower()
    if test_type == "positive" and action_kinds == {"verify_figma_transition"}:
        test_type = "transition"
    requires_oracle = test_type in {"positive", "negative", "field validation", "boundary", "edge"}
    requires_oracle = requires_oracle or (
        test_type == "functional"
        and (metadata.get("automation_feasibility") or data.get("automation_feasible")) == FEASIBILITY_AUTOMATABLE
    )
    if requires_oracle:
        assertions = [a for a in (data.get("assertions") or []) if isinstance(a, dict)]
        kinds = {str(a.get("kind") or "").strip().lower() for a in assertions}
        behavior_kinds = _BEHAVIORAL_KINDS
        if test_type == "positive":
            # Positive business operations must prove acceptance or a successful
            # evidence-backed destination state; merely having no visible error is not success.
            behavior_kinds = {"boundary_accepted", "edge_behavior_verified", "input_accepted"}
        has_registered_behavior = bool(kinds.intersection(behavior_kinds))
        has_destination_state = _has_approved_destination_state_oracle(
            db, project_id, case, data, (platform or "android").strip().lower()
        )
        # The destination-state form is a real oracle only when it is a registered,
        # locator-backed visibility check tied to an approved positive transition.
        weak_only = bool(assertions) and kinds.issubset(_WEAK_ORACLE_KINDS)
        missing_positive_outcome = test_type == "positive" and not has_registered_behavior and not has_destination_state
        missing_general_oracle = test_type != "positive" and (
            (weak_only and not has_destination_state) or not assertions
        )
        if missing_positive_outcome or missing_general_oracle:
            is_misclassified_ui = action_kinds == {"verify_screen_controls"}
            return {
                "eligible": False,
                "rule": QUALITY_RULE_ID,
                "status": "rejected_classification" if is_misclassified_ui else "rejected_weak_assertion",
                "reason": (
                    "Misclassified UI screen-control check labeled as Positive; merge it into consolidated UI Verification."
                    if is_misclassified_ui
                    else f"{case.test_type} case needs a registered behavioral assertion or evidence-linked destination-state oracle; found {sorted(kinds)}."
                ),
            }
        unsupported = kinds - set(SUPPORTED_ASSERTION_KINDS)
        if unsupported:
            return {
                "eligible": False,
                "rule": QUALITY_RULE_ID,
                "status": "rejected_unsupported_assertion",
                "reason": f"Assertions are not registered: {sorted(unsupported)}.",
            }
    return {"eligible": True, "rule": QUALITY_RULE_ID, "status": "ready", "reason": None}
