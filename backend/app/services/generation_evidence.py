"""Evidence validation for generated test cases (TC-GEN-UNIV-001).

Preserves concrete, source-backed functional/positive/negative/boundary/edge actions
derived from Figma, DFD, approved requirements, and deterministic EP/BVA profiles.
Only blocks legacy combined speculative bundles or explicitly unconfirmed actions.
"""
from __future__ import annotations

from app.services.universal_tc_rules import RULE_ID

_EVIDENCE_DRIVEN_SCENARIOS = {
    "functional", "business_logic", "boundary", "edge", "state_based", "multi_step",
    "error_handling", "recovery", "permission", "lifecycle", "interruption",
    "session_persistence", "data_persistence", "network", "integration", "compatibility", "hardware",
}


def enforce_candidate_evidence(candidate: dict) -> None:
    """Fail closed ONLY on legacy combined bundles or explicitly unconfirmed behavior."""
    metadata = candidate.setdefault("metadata", {})
    category = candidate.get("category")
    actions = candidate.get("actions") or []
    scenario_type = str(metadata.get("scenario_type") or "").strip().lower()
    gen_method = str(metadata.get("generation_evidence") or "").strip()
    source_raw = metadata.get("source_evidence")
    if isinstance(source_raw, dict):
        source_items = [source_raw] if (source_raw.get("kind") and source_raw.get("reference")) else []
    elif isinstance(source_raw, list):
        source_items = [s for s in source_raw if isinstance(s, dict) and s.get("kind") and s.get("reference")]
    else:
        source_items = []
    valid_gen_methods = {
        "approved_source_spec",
        "deterministic_evidence_interpretation",
        "validated_ai_evidence_interpretation",
    }
    missing_approved_evidence = scenario_type in _EVIDENCE_DRIVEN_SCENARIOS and (
        gen_method not in valid_gen_methods
        or not source_items
        or not metadata.get("scenario_id")
    )
    explicit_unconfirmed = (
        metadata.get("generation_evidence") == "unconfirmed_behavior"
        or missing_approved_evidence
        or category == "additional"
        or any(
            isinstance(a, dict) and (a.get("kind") == "additional" or a.get("speculative") is True)
            for a in actions
        )
    )
    if not explicit_unconfirmed:
        metadata.setdefault("rule", RULE_ID)
        return
    metadata["clarification_required"] = True
    metadata["generation_evidence"] = "unconfirmed_behavior"
    metadata["proposed_actions_for_review"] = actions
    metadata["clarification_reason"] = (
        "Scenario lacks an explicit approved evidence source, stable scenario identity, independent objective, "
        "concrete steps, or expected outcome."
    )
    candidate["clarification_required"] = True
    candidate["automation_feasible"] = "Manual Only"
    candidate["automation_readiness"] = "draft|blocked_by_qa"
    candidate["actions"] = []
    candidate["execution_steps"] = [
        "BLOCKED — confirm individual actions, test data and expected outcomes against approved requirements."
    ]
    candidate["expected_results"] = ["Pending approved expected behavior; no result is assumed."]
