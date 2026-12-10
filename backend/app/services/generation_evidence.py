"""Fail closed for speculative template-generated actions; never fabricate business rules."""
from __future__ import annotations

def enforce_candidate_evidence(candidate: dict) -> None:
    # These legacy builders generate multiple independent actions and heuristic inputs.
    # Preserve the review draft, but do not claim it covers behavior or can execute.
    category = candidate.get("category")
    actions = candidate.get("actions") or []
    speculative = category == "additional" or (
        category == "functional" and any(
            isinstance(a, dict) and a.get("kind") in
            {"tap", "type", "toggle", "select", "swipe", "additional"}
            for a in actions
        )
    )
    if not speculative:
        return
    metadata = candidate.setdefault("metadata", {})
    metadata["clarification_required"] = True
    metadata["generation_evidence"] = "unconfirmed_behavior"
    metadata["proposed_actions_for_review"] = actions
    metadata["clarification_reason"] = (
        "Independent behavior, approved input data and expected outcome are required "
        "for each action; grouped speculative actions cannot be executed or counted as covered."
    )
    candidate["clarification_required"] = True
    candidate["automation_feasible"] = "No — behavior/test data clarification required"
    candidate["automation_readiness"] = "draft|blocked_by_qa"
    candidate["actions"] = []
    candidate["execution_steps"] = [
        "BLOCKED — confirm individual actions, test data and expected outcomes against approved requirements."
    ]
    candidate["expected_results"] = ["Pending approved expected behavior; no result is assumed."]
