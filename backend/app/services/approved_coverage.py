"""Read-only, evidence-level approved design coverage. Does not assert runtime coverage."""
from __future__ import annotations
import json
from sqlalchemy import select
from app.models import Screen, TestCase, RequirementMapping
from app.services.test_coverage_inventory import build_coverage_inventory
from app.services.navigation_completeness import build_nav_path_context, validate_case, STATUS_COMPLETE

def _data(case):
    try:
        value = json.loads(case.test_data or "{}")
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}

def approved_coverage(db, project_id: int) -> dict:
    screens = list(db.scalars(select(Screen).where(Screen.project_id == project_id)).all())
    ids = [s.id for s in screens]
    inventory = build_coverage_inventory(db, project_id, screen_ids=ids)
    ctx = build_nav_path_context(db, project_id)
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    linked = {}
    proposed = {}
    for case in cases:
        if case.screen_id not in ids or case.approval_status == "rejected":
            continue
        td = _data(case)
        meta = td.get("metadata") or {}
        if td.get("clarification_required") or meta.get("clarification_required") or meta.get("generation_evidence") == "unconfirmed_behavior" or "BLOCKED" in (case.steps or ""):
            continue
        keys = [*td.get("inventory_item_ids", []), td.get("inventory_item_id")]
        keys = {str(k) for k in keys if k}
        if not keys:
            continue
        # Exclude claims on other screens or fabricated inventory items.
        keys = {k for k in keys if len(k.split(":")) > 1 and k.split(":")[1] == str(case.screen_id)}
        ok = (case.approval_status == "approved" and bool(case.expected_result)
              and validate_case(ctx, case)["status"] == STATUS_COMPLETE)
        for k in keys:
            (linked if ok else proposed).setdefault(k, []).append(case.case_id)
    result = []
    seen = set()
    for item in inventory["items"]:
        k = item["item_id"]
        if k in seen:
            continue
        seen.add(k)
        if item.get("blocked") or item.get("clarification_required"):
            state = "blocked"
        elif linked.get(k):
            state = "approved_link"
        elif proposed.get(k):
            state = "draft_or_unvalidated"
        else:
            state = "uncovered"
        result.append({"item_id":k, "category":item["category"], "kind":item.get("kind"),
                       "screen_id":item.get("screen_id"), "requirement_code":item.get("requirement_code"),
                       "state":state, "approved_case_ids":linked.get(k,[]),
                       "candidate_case_ids":proposed.get(k,[])})
    # Requirements not associated with any screen must still appear in denominator.
    mapped = {i["requirement_code"] for i in result if i.get("requirement_code")}
    for req in db.scalars(select(RequirementMapping).where(RequirementMapping.project_id == project_id)).all():
        if req.requirement_code not in mapped:
            result.append({"item_id":f"unmapped_requirement:{req.id}", "category":"functional",
                           "kind":"requirement", "requirement_code":req.requirement_code, "screen_id":None,
                           "state":"uncovered", "approved_case_ids":[], "candidate_case_ids":[]})
    counts = {s:sum(i["state"]==s for i in result) for s in
              ("approved_link","draft_or_unvalidated","blocked","uncovered")}
    total = len(result)
    return {"project_id":project_id,"total":total,**counts,
            "approved_link_pct":(1000*counts["approved_link"]//total)/10 if total else None,
            "scope":"identified inventory only; approved linkage is not proof of requirement correctness or execution",
            "items":result}
