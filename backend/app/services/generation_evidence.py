"""Evidence validation for generated test cases (TC-GEN-UNIV-001).

Preserves concrete, source-backed functional/positive/negative/boundary/edge actions
derived from Figma, DFD, approved requirements, and deterministic EP/BVA profiles.
Only blocks legacy combined speculative bundles or explicitly unconfirmed actions.
"""
from __future__ import annotations

from app.services.universal_tc_rules import RULE_ID


def enforce_candidate_evidence(candidate: dict) -> None:
    """Fail closed ONLY on legacy combined bundles or explicitly unconfirmed behavior."""
    metadata = candidate.setdefault("metadata", {})
    category = candidate.get("category")
    actions = candidate.get("actions") or []
    explicit_unconfirmed = (
        metadata.get("generation_evidence") == "unconfirmed_behavior"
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
        "Legacy combined/speculative scenario lacks independent objective, concrete test data, "
        "or approved requirement evidence."
    )
    candidate["clarification_required"] = True
    candidate["automation_feasible"] = "Manual Only"
    candidate["automation_readiness"] = "draft|blocked_by_qa"
    candidate["actions"] = []
    candidate["execution_steps"] = [
        "BLOCKED — confirm individual actions, test data and expected outcomes against approved requirements."
    ]
    candidate["expected_results"] = ["Pending approved expected behavior; no result is assumed."]
