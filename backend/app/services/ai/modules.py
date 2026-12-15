"""Module AI integrations: deterministic first, AI suggestions with evidence + QA approval controls.

AI never modifies approved cases, authoritative navigation, production locators or execution
results. Accepting a "gap_case" only creates a new *draft* test case (new ID) that still passes
through the NAV-PATH-001 / approval gates; every other acceptance is recorded, not applied.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    AiRequest,
    AiSuggestion,
    DfdVersion,
    Element,
    Execution,
    ExecutionResult,
    GeneratedScript,
    Locator,
    LocatorEvidence,
    Screen,
    TestCase,
)
from app.services.ai import config_store
from app.services.ai.guard import scrub_text
from app.services.ai.priority import resolve_with_priority
from app.services.ai.schemas import (
    ExplanationOut,
    FailureAnalysisOut,
    ReportSummaryOut,
    ScriptReviewOut,
    TestCaseReviewOut,
)
from app.services.ai.service import AiOutcome, run_ai_task

AI_LABEL = "AI suggestion — requires QA approval"
STANDARDS = (
    "Portal standards (NAVIGATE -> ACT -> VERIFY; UI-LOC-001 + NAV-PATH-001 + TC-SEQ-001 + TC-GEN-UNIV-001): "
    "locators come ONLY from Figma or approved developer documents; navigation uses approved actionable transitions and "
    "minimum necessary synchronization without 'Wait for and verify' intermediate screen assertions; Expected Results "
    "describe ONLY the actual test objective outcome (never 'Navigation path (NAV-PATH-001):' or navigation prerequisites); "
    "consolidated UI verification tests include ONLY applicable elements with valid locators (ordinary missing-locator elements, "
    "keyboard/status-bar layers, and explicit exclusions are informational metadata and NEVER blockers or manual checks; "
    "0 eligible elements classify as No Automated UI Coverage); functional/negative/validation cases verify ONLY their actual "
    "objective without unrelated screen UI checks; validation errors stay on the same screen and show approved error copy "
    "(NAV-ERROR-STAY-001); Appium Python only."
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _dumps(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, default=str)


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default


def _hash(v: Any) -> str:
    return hashlib.sha256(_dumps(v).encode("utf-8")).hexdigest()


def figma_locator_values(db: Session, project_id: int) -> list[str]:
    return [v for v in db.scalars(select(Locator.value).where(Locator.project_id == project_id)).all() if v]


def _store_suggestions_with_history(
    db: Session, project_id: int, module: str, outcome: AiOutcome, items: list[dict[str, Any]], evidence: dict[str, Any]
) -> tuple[list[AiSuggestion], list[AiSuggestion]]:
    """Persist new suggestions and return (actionable_pending_rows, previously_decided_rows)."""
    rows: list[AiSuggestion] = []
    decided: list[AiSuggestion] = []
    existing_by_key = {
        s.cache_key: s
        for s in db.scalars(select(AiSuggestion).where(AiSuggestion.project_id == project_id)).all()
        if s.cache_key
    }
    created_any = False
    for item in items:
        key = _hash({"module": module, "kind": item["kind"], "payload": item["payload"]})
        prior = existing_by_key.get(key)
        if prior is not None:
            if prior.status == "pending":
                rows.append(prior)
            else:
                decided.append(prior)
            continue
        row = AiSuggestion(
            project_id=project_id, clarification_id=None, module=module, kind=item["kind"],
            target_type=item.get("target_type"), target_ref=(item.get("target_ref") or None),
            payload_json=_dumps(item["payload"]), cache_key=key, status="pending",
            suggested_answer=str(item.get("summary") or "")[:4000], reasoning=str(item.get("reasoning") or "")[:4000],
            evidence_json=_dumps(evidence), provider=outcome.provider, model=outcome.model,
            tokens_in=0, tokens_out=0, ai_request_id=outcome.request_id,
        )
        db.add(row)
        existing_by_key[key] = row
        rows.append(row)
        created_any = True
    if created_any:
        db.commit()
    return rows, decided


def _store_suggestions(
    db: Session, project_id: int, module: str, outcome: AiOutcome, items: list[dict[str, Any]], evidence: dict[str, Any]
) -> list[AiSuggestion]:
    rows, _ = _store_suggestions_with_history(db, project_id, module, outcome, items, evidence)
    return rows


def serialize_module_suggestion(s: AiSuggestion) -> dict[str, Any]:
    return {
        "id": s.id, "label": AI_LABEL, "module": s.module or "qa_suggestions", "kind": s.kind or "qa_answer",
        "target_type": s.target_type, "target_ref": s.target_ref, "status": s.status,
        "summary": s.suggested_answer, "reasoning": s.reasoning, "payload": _loads(s.payload_json, {}),
        "evidence": _loads(s.evidence_json, {}), "provider": s.provider, "model": s.model,
        "ai_request_id": s.ai_request_id, "clarification_id": s.clarification_id,
        "final_answer": s.final_answer, "decided_by": s.decided_by,
        "decided_at": s.decided_at.isoformat() if s.decided_at else None,
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }


def list_module_suggestions(db: Session, project_id: int, *, module: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
    stmt = select(AiSuggestion).where(AiSuggestion.project_id == project_id, AiSuggestion.clarification_id.is_(None))
    if module:
        stmt = stmt.where(AiSuggestion.module == module)
    if status:
        stmt = stmt.where(AiSuggestion.status == status)
    return [serialize_module_suggestion(s) for s in db.scalars(stmt.order_by(AiSuggestion.id.desc()).limit(200)).all()]


def _envelope(module: str, task: str, db: Session, deterministic: dict[str, Any], prio, suggestions: list[AiSuggestion],
              extra: dict[str, Any] | None = None) -> dict[str, Any]:
    ai = prio.ai.to_dict() if prio.ai else None
    return {
        "module": module, "task": task, "label": AI_LABEL,
        "availability": config_store.module_availability(db, module),
        "deterministic": deterministic, "resolved_by": prio.resolved_by, "priority_trace": prio.trace,
        "ai": ai, "provider": ai["provider"] if ai else None, "model": ai["model"] if ai else None,
        "suggestions": [serialize_module_suggestion(s) for s in suggestions], **(extra or {}),
    }


# ---------------------------------------------------------------------------
# Test case review / coverage gaps
# ---------------------------------------------------------------------------

def case_kind(tc: TestCase) -> str:
    t = f"{tc.test_type or ''} {tc.title or ''} {tc.scenario or ''}".lower()
    if re.search(r"\bui\b|comprehensive|visual|layout", t):
        return "ui"
    if re.search(r"negative|invalid|error|fail|wrong|empty", t):
        return "negative"
    if re.search(r"boundary|max|min|limit|length", t):
        return "boundary"
    if re.search(r"positive|valid|success|happy", t):
        return "positive"
    return "functional"


def _evidence_versions(
    db: Session,
    project_id: int,
    cases: list[TestCase],
    screens: dict[int, Screen],
    platform: str,
) -> dict[str, str]:
    from app.services.ai.service import RULES_CACHE_VERSION

    case_sig = _hash([
        (
            c.id,
            c.case_id,
            c.screen_id,
            c.test_type,
            c.approval_status,
            c.automation_readiness,
            c.updated_at.isoformat() if c.updated_at else "",
            c.steps or "",
            c.expected_result or "",
        )
        for c in cases
    ])
    screen_sig = _hash([(sid, s.name, s.figma_node_id, s.updated_at.isoformat() if s.updated_at else "") for sid, s in sorted(screens.items())])
    loc_rows = db.execute(
        select(
            Locator.id,
            Locator.screen_id,
            Locator.element_key,
            Locator.platform,
            Locator.strategy,
            Locator.value,
            Locator.verification_status,
            Locator.provenance_status,
            Locator.source,
        )
        .where(Locator.project_id == project_id)
        .order_by(Locator.id)
    ).all()
    excl_rows = db.execute(
        select(Element.id, Element.screen_id, Element.excluded_from_ui)
        .where(Element.project_id == project_id, Element.excluded_from_ui.is_(True))
        .order_by(Element.id)
    ).all()
    dfd_rows = db.execute(
        select(DfdVersion.id, DfdVersion.approval_status, DfdVersion.sha256)
        .where(DfdVersion.project_id == project_id)
        .order_by(DfdVersion.id)
    ).all()
    return {
        "rules": RULES_CACHE_VERSION,
        "platform": platform,
        "cases": case_sig,
        "screens": screen_sig,
        "locators": _hash([tuple(r) for r in loc_rows]),
        "exclusions": _hash([tuple(r) for r in excl_rows]),
        "dfd": _hash([tuple(r) for r in dfd_rows]),
    }


def _sanitize_ai_finding(f: dict[str, Any]) -> dict[str, Any]:
    """Enforce deterministic NAV-PATH-001 and UI-LOC-001 guards on AI finding/improvement suggestions."""
    cleaned = dict(f or {})
    steps = cleaned.get("improved_steps")
    if isinstance(steps, list):
        filtered_steps: list[str] = []
        for s in steps:
            txt = str(s or "").strip()
            if not txt:
                continue
            if re.search(r"^\s*\d*\.?\s*wait for and verify\s+'[^']+'\s+is displayed", txt, re.IGNORECASE):
                continue
            if "[SoftAssert/Manual]" in txt or "locator missing in Figma" in txt:
                continue
            filtered_steps.append(txt)
        cleaned["improved_steps"] = filtered_steps
    exp = str(cleaned.get("improved_expected") or "")
    if "Navigation path (NAV-PATH-001):" in exp and "\n\nTest results:\n" in exp:
        cleaned["improved_expected"] = exp.split("\n\nTest results:\n", 1)[1].strip()
    elif exp.startswith("Navigation path (NAV-PATH-001):"):
        cleaned["improved_expected"] = ""
    return cleaned


def deterministic_case_review(
    db: Session,
    project_id: int,
    screen_id: int | None = None,
    *,
    case_ids: list[str] | None = None,
    platform: str = "android",
) -> dict[str, Any]:
    from app.services.navigation_completeness import build_nav_path_context, validate_case
    from app.services.test_case_sequence import build_sequence_context, element_coverage_breakdown
    from app.services.universal_tc_rules import is_active_case

    all_screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    if screen_id and screen_id not in all_screens:
        raise LookupError("Screen not found in this project")
    screens = {
        sid: s
        for sid, s in all_screens.items()
        if s.removed_at is None or (screen_id is not None and sid == screen_id)
    }
    stmt = select(TestCase).where(TestCase.project_id == project_id)
    if screen_id:
        stmt = stmt.where(TestCase.screen_id == screen_id)
    if case_ids:
        clean_ids = [str(cid).strip() for cid in case_ids if str(cid).strip()]
        if clean_ids:
            stmt = stmt.where(TestCase.case_id.in_(clean_ids))
    cases = [c for c in db.scalars(stmt.order_by(TestCase.id)).all() if is_active_case(c)]
    by_screen: dict[int | None, list[TestCase]] = defaultdict(list)
    for c in cases:
        by_screen[c.screen_id].append(c)
    seq_ctx = build_sequence_context(db, project_id, platform=platform)
    nav_ctx = build_nav_path_context(db, project_id, platform=platform)
    findings: list[dict[str, Any]] = []
    coverage: list[dict[str, Any]] = []
    if screen_id:
        target_screens = [screen_id]
    elif case_ids:
        target_screens = [c.screen_id for c in cases if c.screen_id in screens]
        target_screens = list(dict.fromkeys(target_screens))
    else:
        target_screens = list(screens)
    for sid in target_screens:
        rows = by_screen.get(sid, [])
        kinds = Counter(case_kind(c) for c in rows)
        bd = element_coverage_breakdown(seq_ctx, sid) if sid in screens else {
            "extracted_count": 0, "eligible_count": 0, "excluded_count": 0, "eligible": [], "excluded": [],
        }
        eligible_cnt = int(bd["eligible_count"])
        name = screens[sid].name if sid in screens else str(sid)
        coverage.append({
            "screen_id": sid, "screen": name, "cases": len(rows),
            "eligible_ui_elements": eligible_cnt, "excluded_ui_elements": int(bd["excluded_count"]),
            **{k: kinds.get(k, 0) for k in ("positive", "negative", "boundary", "functional", "ui")},
        })
        if not case_ids and kinds.get("ui", 0) == 0 and eligible_cnt > 0:
            findings.append({"issue_type": "missing_ui", "severity": "medium", "screen": name, "description": f"Missing consolidated UI verification case for {name} ({eligible_cnt} locator-supported element(s))."})
        elif kinds["ui"] > 1:
            findings.append({"issue_type": "duplicate", "severity": "medium", "screen": name, "description": f"{kinds['ui']} UI cases for {name}; expected one comprehensive UI case per screen state."})
        if not case_ids and rows and kinds.get("negative", 0) == 0:
            has_inputs = any((el.type or "").lower() in {"input", "textfield", "text_field", "edittext"} for el in seq_ctx.get("elements_by_screen", {}).get(sid, []) if not getattr(el, "excluded_from_ui", False))
            if has_inputs:
                findings.append({"issue_type": "missing_negative", "severity": "medium", "screen": name, "description": f"No negative validation case for interactive inputs on {name}."})
        seen: dict[str, str] = {}
        for c in rows:
            norm = re.sub(r"\W+", " ", (c.title or "").lower()).strip()
            if norm and norm in seen:
                findings.append({"issue_type": "duplicate", "severity": "medium", "case_id": c.case_id, "screen": name,
                                 "description": f"{c.case_id} duplicates the title of {seen[norm]}."})
            elif norm:
                seen[norm] = c.case_id
    nav_status: Counter = Counter()
    try:
        for c in cases:
            v = validate_case(nav_ctx, c)
            nav_status[v["status"]] += 1
            if v["status"] != "complete":
                findings.append({"issue_type": "nav_path", "severity": "high", "case_id": c.case_id,
                                 "description": f"NAV-PATH-001 {v['status']}: missing {v.get('missing') or v.get('blocking_gaps')}"[:500]})
            if re.search(r"wait for and verify\s+'[^']+'\s+is displayed", c.steps or "", re.IGNORECASE):
                findings.append({"issue_type": "legacy_nav_assertion", "severity": "medium", "case_id": c.case_id,
                                 "description": f"{c.case_id} contains legacy 'Wait for and verify' intermediate screen verification."})
            if "Navigation path (NAV-PATH-001):" in (c.expected_result or ""):
                findings.append({"issue_type": "legacy_expected_nav", "severity": "medium", "case_id": c.case_id,
                                 "description": f"{c.case_id} includes prepended NAV-PATH-001 navigation expectations in Expected Result."})
            exec_part = (c.steps or "").split("Execution:", 1)[1] if "Execution:" in (c.steps or "") else (c.steps or "")
            if "[SoftAssert/Manual]" in exec_part or "locator missing in Figma" in exec_part:
                findings.append({"issue_type": "legacy_missing_locator_step", "severity": "medium", "case_id": c.case_id,
                                 "description": f"{c.case_id} includes forbidden manual/unsupported UI step for elements without locators."})
    except Exception as exc:  # noqa: BLE001
        nav_status["unavailable"] = 1
        findings.append({"issue_type": "other", "severity": "low", "description": f"NAV-PATH-001 check unavailable: {type(exc).__name__}"})
    return {"cases": len(cases), "screens": len(target_screens), "coverage": coverage, "findings": findings,
            "nav_path_status": dict(nav_status), "_cases": cases, "_screens": screens, "_seq_ctx": seq_ctx}


def review_test_cases(
    db: Session,
    project_id: int,
    *,
    screen_id: int | None = None,
    case_ids: list[str] | None = None,
    platform: str = "android",
    actor: str | None = None,
    job_id: int | None = None,
) -> dict[str, Any]:
    from app.services.test_case_sequence import element_coverage_breakdown
    from app.services.test_case_export import test_case_scenario_type

    det = deterministic_case_review(db, project_id, screen_id, case_ids=case_ids, platform=platform)
    cases: list[TestCase] = det.pop("_cases")
    screens: dict[int, Screen] = det.pop("_screens")
    seq_ctx: dict[str, Any] = det.pop("_seq_ctx")
    gap_types = {"missing_ui", "missing_negative", "duplicate", "nav_path", "legacy_nav_assertion", "legacy_expected_nav", "legacy_missing_locator_step"}
    has_gaps = any(f["issue_type"] in gap_types for f in det["findings"])

    def deterministic_layer():
        return det if not has_gaps else None

    def ai_layer() -> AiOutcome:
        if screen_id:
            sids = [screen_id]
        elif case_ids:
            sids = list(dict.fromkeys([c.screen_id for c in cases if c.screen_id in screens]))[:20]
        else:
            sids = [s for s in screens][:20]
        elements = {
            s: [m.get("figma_element_name") or m.get("element_key") for m in element_coverage_breakdown(seq_ctx, s)["eligible"][:25]]
            for s in sids
            if s in screens
        }
        scoped_cases = [c for c in cases if not sids or c.screen_id in sids][:60]
        payload = {
            "standards": STANDARDS,
            "platform": platform,
            "screens": [{"id": s, "name": screens[s].name, "eligible_locator_elements": elements.get(s, [])} for s in sids if s in screens],
            "cases": [{"case_id": c.case_id, "screen_id": c.screen_id, "title": c.title, "type": c.test_type,
                       "scenario_type": test_case_scenario_type(c),
                       "objective": c.scenario, "approval": c.approval_status,
                       "steps": (c.steps or "")[:600], "expected": (c.expected_result or "")[:300]}
                      for c in scoped_cases],
            "deterministic_findings": det["findings"][:50],
            "coverage": [r for r in det["coverage"] if r["screen_id"] in sids],
        }
        return run_ai_task(
            db, project_id=project_id, module="test_case_review", task="review_test_cases",
            instruction=("Review the manual test cases strictly against NAVIGATE -> ACT -> VERIFY and UI-LOC-001. "
                         "Do NOT report missing assertions for elements without locators, explicitly excluded elements, "
                         "keyboard/status-bar controls, consolidated UI assertions in functional cases, or intermediate "
                         "navigation verification as defects. Report ONLY genuine defects (duplicates, leaked 'Wait for "
                         "and verify' steps, expected outcomes containing navigation prerequisites, missing critical action "
                         "locators/oracles) with case_id, severity, description, recommendation, and evidence, and propose "
                         "genuine missing scenarios only when supplied evidence explicitly proves the required behavior; "
                         "never infer a business rule, boundary, outcome, or locator from names or general knowledge. "
                         "If evidence is insufficient, do not return a gap_case. If all supplied cases already comply, return empty findings/gap_cases "
                         "with a clear summary stating compliance. Reference only supplied screens and eligible elements; never fabricate locators."),
            payload=payload, schema=TestCaseReviewOut,
            source_versions=_evidence_versions(db, project_id, cases, screens, platform),
            allowed_locators=figma_locator_values(db, project_id), actor=actor, job_id=job_id,
        )

    prio = resolve_with_priority(deterministic=deterministic_layer, ai=ai_layer)
    stored: list[AiSuggestion] = []
    decided_prior: list[AiSuggestion] = []
    ai_summary: str | None = None
    if prio.ai and prio.ai.ok and prio.ai.data:
        data = prio.ai.data
        ai_summary = str(data.get("summary") or "").strip() or None
        items = [
            {"kind": "finding", "target_type": "test_case", "target_ref": f.get("case_id"), "payload": _sanitize_ai_finding(f),
             "summary": f.get("description"), "reasoning": f.get("recommendation") or f.get("evidence")}
            for f in data.get("findings") or []
        ]
        items += [
            {"kind": "gap_case", "target_type": "screen", "target_ref": g.get("screen"), "payload": g,
             "summary": g.get("title"), "reasoning": g.get("evidence")}
            for g in data.get("gap_cases") or []
        ]
        stored, decided_prior = _store_suggestions_with_history(
            db, project_id, "test_case_review", prio.ai, items,
            {"deterministic_findings": det["findings"][:20], "ai_summary": ai_summary},
        )
    no_issues_msg = None
    if not det["findings"] and not stored and not decided_prior:
        no_issues_msg = "No issues found. The selected test cases comply with the current portal rules."
    return _envelope(
        "test_case_review", "review_test_cases", db, det, prio, stored,
        extra={
            "operation": "Review Test Cases",
            "cases_analyzed": len(cases),
            "ai_summary": ai_summary,
            "previously_decided_suggestions": [serialize_module_suggestion(s) for s in decided_prior],
            "no_issues_message": no_issues_msg,
        },
    )


def improve_test_cases(
    db: Session,
    project_id: int,
    *,
    screen_id: int | None = None,
    case_ids: list[str] | None = None,
    platform: str = "android",
    actor: str | None = None,
    job_id: int | None = None,
) -> dict[str, Any]:
    """Objective-preserving normalization + optional AI clarity improvements (never reintroduces legacy UI/NAV bloat)."""
    from app.services.dashboard_cache import invalidate_dashboard_cache
    from app.services.test_case_sequence import build_sequence_context, element_coverage_breakdown
    from app.services.test_case_export import test_case_scenario_type
    from app.services.universal_tc_rules import is_active_case
    from app.services.ui_verification_rules import reconcile_case_ui_rules

    seq_ctx = build_sequence_context(db, project_id, platform=platform)
    stmt = select(TestCase).where(TestCase.project_id == project_id)
    if screen_id:
        stmt = stmt.where(TestCase.screen_id == screen_id)
    if case_ids:
        clean_ids = [str(cid).strip() for cid in case_ids if str(cid).strip()]
        if clean_ids:
            stmt = stmt.where(TestCase.case_id.in_(clean_ids))
    cases = [c for c in db.scalars(stmt.order_by(TestCase.id)).all() if is_active_case(c)]
    from app.models import QAClarification
    approved_qa_rows = list(
        db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.status == "approved",
            )
        ).all()
    )
    normalized_ids: list[str] = []
    for tc in cases:
        res = reconcile_case_ui_rules(tc, ctx=seq_ctx, db=db, approved_qa_rows=approved_qa_rows)
        if res["changed"]:
            normalized_ids.append(tc.case_id)
    if normalized_ids:
        db.commit()
        invalidate_dashboard_cache(project_id)
    det = deterministic_case_review(db, project_id, screen_id, case_ids=case_ids, platform=platform)
    det_clean = {k: v for k, v in det.items() if not k.startswith("_")}
    det_clean["normalized_case_ids"] = normalized_ids
    det_clean["normalized_count"] = len(normalized_ids)
    screens: dict[int, Screen] = det["_screens"]

    def deterministic_layer():
        return det_clean if not det["findings"] else None

    def ai_layer() -> AiOutcome:
        if screen_id:
            sids = [screen_id]
        elif case_ids:
            sids = list(dict.fromkeys([c.screen_id for c in cases if c.screen_id in screens]))[:20]
        else:
            sids = [s for s in screens][:20]
        elements = {
            s: [m.get("figma_element_name") or m.get("element_key") for m in element_coverage_breakdown(seq_ctx, s)["eligible"][:25]]
            for s in sids
            if s in screens
        }
        scoped_cases = [c for c in cases if not sids or c.screen_id in sids][:60]
        payload = {
            "standards": STANDARDS,
            "platform": platform,
            "screens": [{"id": s, "name": screens[s].name, "eligible_locator_elements": elements.get(s, [])} for s in sids if s in screens],
            "cases": [{"case_id": c.case_id, "screen_id": c.screen_id, "title": c.title, "type": c.test_type,
                       "scenario_type": test_case_scenario_type(c),
                       "objective": c.scenario or c.title, "approval": c.approval_status,
                       "steps": (c.steps or "")[:600], "expected": (c.expected_result or "")[:300]}
                      for c in scoped_cases],
            "deterministic_findings": det["findings"][:50],
        }
        return run_ai_task(
            db, project_id=project_id, module="test_case_review", task="improve_test_cases",
            instruction=("Suggest objective-preserving improvements ONLY where genuine defects or unclear assertions exist. "
                         "Preserve each test case's original_objective. For each proposed improvement return finding fields: "
                         "case_id, issue_type='improvement', severity, original_objective, original_steps (list), improved_steps (list), "
                         "original_expected, improved_expected, description (reason for improvement), recommendation, evidence, and "
                         "approval_impact ('none' or 're_approval_required'). NEVER add intermediate screen verification, "
                         "unrelated UI element checks, missing-locator elements, manual checks, or navigation expectations."),
            payload=payload, schema=TestCaseReviewOut,
            source_versions=_evidence_versions(db, project_id, cases, screens, platform),
            allowed_locators=figma_locator_values(db, project_id), actor=actor, job_id=job_id,
        )

    prio = resolve_with_priority(deterministic=deterministic_layer, ai=ai_layer)
    stored: list[AiSuggestion] = []
    decided_prior: list[AiSuggestion] = []
    ai_summary: str | None = None
    if prio.ai and prio.ai.ok and prio.ai.data:
        data = prio.ai.data
        ai_summary = str(data.get("summary") or "").strip() or None
        cases_by_id = {c.case_id: c for c in cases}
        items: list[dict[str, Any]] = []
        for f in data.get("findings") or []:
            sanitized = _sanitize_ai_finding(f)
            tc_ref = cases_by_id.get(str(sanitized.get("case_id") or ""))
            if tc_ref is not None:
                if not sanitized.get("original_objective"):
                    sanitized["original_objective"] = tc_ref.scenario or tc_ref.title or ""
                if not sanitized.get("original_steps"):
                    sanitized["original_steps"] = [ln.strip() for ln in (tc_ref.steps or "").splitlines() if ln.strip()]
                if not sanitized.get("original_expected"):
                    sanitized["original_expected"] = tc_ref.expected_result or ""
            items.append({
                "kind": "finding",
                "target_type": "test_case",
                "target_ref": sanitized.get("case_id"),
                "payload": sanitized,
                "summary": sanitized.get("description"),
                "reasoning": sanitized.get("recommendation") or sanitized.get("evidence"),
            })
        stored, decided_prior = _store_suggestions_with_history(
            db, project_id, "test_case_review", prio.ai, items,
            {"normalized_count": len(normalized_ids), "ai_summary": ai_summary},
        )
    no_issues_msg = None
    if not det["findings"] and not stored and not decided_prior:
        no_issues_msg = "No issues found. The selected test cases comply with the current portal rules."
    return _envelope(
        "test_case_review", "improve_test_cases", db, det_clean, prio, stored,
        extra={
            "operation": "Improve Test Cases",
            "cases_analyzed": len(cases),
            "ai_summary": ai_summary,
            "previously_decided_suggestions": [serialize_module_suggestion(s) for s in decided_prior],
            "no_issues_message": no_issues_msg,
        },
    )


def fix_coverage_gaps(
    db: Session,
    project_id: int,
    *,
    screen_id: int | None = None,
    use_ai: bool = False,
    platform: str = "android",
    actor: str | None = None,
    job_id: int | None = None,
) -> dict[str, Any]:
    """Unified idempotent Fix Coverage Gaps workflow (deterministic first, optional AI only if genuine gaps remain)."""
    from app.services.dashboard_cache import invalidate_dashboard_cache
    from app.services.test_case_sequence import element_coverage_breakdown
    from app.services.test_case_export import test_case_scenario_type
    from app.services.test_generator import generate_test_cases
    from app.services.ui_verification_rules import reconcile_project_ui_verification_rules

    # 1. Deterministic coverage analysis & resolution using Figma/DFD/QA evidence
    det_before = deterministic_case_review(db, project_id, screen_id, platform=platform)
    det_before_screens = det_before.pop("_screens")
    det_before_ctx = det_before.pop("_seq_ctx")
    det_before.pop("_cases")

    gen_res = generate_test_cases(
        db,
        project_id,
        dry_run=False,
        screen_ids=[screen_id] if screen_id else None,
        categories=["navigation", "functional", "ui"],
        fix_gaps_only=True,
    )
    inserted_count = int(gen_res.get("inserted") or gen_res.get("inserted_count") or 0)
    reconcile_res = reconcile_project_ui_verification_rules(
        db, project_id, platform=platform, regenerate_scripts=False
    )
    updated_count = int(reconcile_res.get("updated_case_count") or 0)

    # 2. Re-evaluate remaining genuine gaps after deterministic resolution
    det_after = deterministic_case_review(db, project_id, screen_id, platform=platform)
    cases_after: list[TestCase] = det_after.pop("_cases")
    det_after.pop("_screens")
    det_after.pop("_seq_ctx")
    genuine_gap_types = {"missing_ui", "missing_negative"}
    remaining_gaps = [f for f in det_after["findings"] if f.get("issue_type") in genuine_gap_types]
    has_unverified_scope = any(
        r["cases"] > 0 and r["negative"] == 0 and r["ui"] == 0
        for r in det_after["coverage"]
    )

    def deterministic_layer():
        return det_after if (not use_ai or (not remaining_gaps and not has_unverified_scope)) else None

    def ai_layer() -> AiOutcome:
        sids = [screen_id] if screen_id else [s for s in det_before_screens][:12]
        elements = {
            s: [m.get("figma_element_name") or m.get("element_key") for m in element_coverage_breakdown(det_before_ctx, s)["eligible"][:25]]
            for s in sids
            if s in det_before_screens
        }
        payload = {
            "standards": STANDARDS,
            "screens": [{"id": s, "name": det_before_screens[s].name, "eligible_locator_elements": elements.get(s, [])} for s in sids if s in det_before_screens],
            "cases": [{"case_id": c.case_id, "screen_id": c.screen_id, "title": c.title, "type": c.test_type,
                       "scenario_type": test_case_scenario_type(c),
                       "approval": c.approval_status} for c in cases_after if c.screen_id in sids][:60],
            "remaining_gaps": remaining_gaps[:40],
            "coverage": [r for r in det_after["coverage"] if r["screen_id"] in sids],
        }
        return run_ai_task(
            db, project_id=project_id, module="test_case_review", task="fix_coverage_gaps",
            instruction=("Propose ONLY genuine missing coverage test cases for the remaining gaps listed in remaining_gaps. "
                         "Never create duplicate cases, UI checks for missing-locator/excluded elements, or intermediate "
                         "screen verification assertions. Reference only supplied screens and eligible elements."),
            payload=payload, schema=TestCaseReviewOut,
            source_versions={**_evidence_versions(db, project_id, cases_after, det_before_screens, platform), "gaps": _hash(remaining_gaps)},
            allowed_locators=figma_locator_values(db, project_id), actor=actor, job_id=job_id,
        )

    prio = resolve_with_priority(deterministic=deterministic_layer, ai=ai_layer)
    stored: list[AiSuggestion] = []
    decided_prior: list[AiSuggestion] = []
    ai_summary: str | None = None
    if prio.ai and prio.ai.ok and prio.ai.data:
        data = prio.ai.data
        ai_summary = str(data.get("summary") or "").strip() or None
        items = [
            {"kind": "gap_case", "target_type": "screen", "target_ref": g.get("screen"), "payload": g,
             "summary": g.get("title"), "reasoning": g.get("evidence")}
            for g in (data.get("gap_cases") or [])
        ]
        if items:
            stored, decided_prior = _store_suggestions_with_history(
                db, project_id, "test_case_review", prio.ai, items,
                {"deterministic_inserted": inserted_count, "remaining_gaps": remaining_gaps[:20]},
            )
    invalidate_dashboard_cache(project_id)
    if inserted_count == 0 and updated_count == 0 and not stored:
        summary_msg = "No coverage gaps found. Existing test coverage is up to date."
    else:
        summary_msg = (
            f"Coverage gap workflow complete: inserted {inserted_count} deterministic gap case(s), "
            f"normalized {updated_count} case(s)"
            + (f", proposed {len(stored)} AI draft suggestion(s) for review." if stored else ".")
        )
    return _envelope(
        "test_case_review",
        "fix_coverage_gaps",
        db,
        det_after,
        prio,
        stored,
        extra={
            "operation": "Fix Coverage Gaps",
            "cases_analyzed": len(cases_after),
            "ai_summary": ai_summary,
            "previously_decided_suggestions": [serialize_module_suggestion(s) for s in decided_prior],
            "no_issues_message": summary_msg if (inserted_count == 0 and updated_count == 0 and not stored) else None,
            "message": summary_msg,
            "inserted_count": inserted_count,
            "updated_count": updated_count,
            "ai_suggestions_created": len(stored),
            "remaining_gap_count": len(remaining_gaps),
            "deterministic_before_findings": len(det_before["findings"]),
        },
    )


def _next_ai_case_id(db: Session, project_id: int, suggestion_id: int) -> str:
    base = f"TC-AI-{suggestion_id:04d}"
    cid, n = base, 1
    while db.scalar(select(TestCase.id).where(TestCase.project_id == project_id, TestCase.case_id == cid)):
        n += 1
        cid = f"{base}-{n}"
    return cid


def decide_module_suggestion(db: Session, project_id: int, suggestion_id: int, *, action: str,
                             payload: dict[str, Any] | None = None, actor: str = "qa") -> dict[str, Any]:
    s = db.get(AiSuggestion, suggestion_id)
    if s is None or s.project_id != project_id or s.clarification_id is not None:
        raise LookupError("AI module suggestion not found")
    if s.status != "pending":
        raise ValueError(f"Suggestion already {s.status}")
    if action == "reject":
        s.status, s.decided_by, s.decided_at = "rejected", actor, _utcnow()
        db.commit()
        return {"suggestion": serialize_module_suggestion(s), "affected_records": []}
    if action not in ("accept", "edit"):
        raise ValueError("action must be accept, edit or reject")
    body = payload if action == "edit" and isinstance(payload, dict) else _loads(s.payload_json, {})
    affected: list[dict[str, Any]] = []
    if s.kind == "gap_case":
        title = str(body.get("title") or "").strip()
        if not title:
            raise ValueError("A test case title is required.")
        screen_name = str(body.get("screen") or s.target_ref or "")
        screen = db.scalar(select(Screen).where(Screen.project_id == project_id, func.lower(Screen.name) == screen_name.lower()))
        steps = body.get("steps") or []
        raw_steps_text = "\n".join(f"{i}. {str(x).strip()}" for i, x in enumerate(steps, 1)) if isinstance(steps, list) else str(steps)
        if raw_steps_text.strip() and "Execution:" not in raw_steps_text:
            steps_text = f"Execution:\n{raw_steps_text}"
        else:
            steps_text = raw_steps_text
        case_id = _next_ai_case_id(db, project_id, s.id)
        tc = TestCase(
            project_id=project_id, case_id=case_id, module=screen.name if screen else screen_name, title=title[:1024],
            scenario=title[:512], preconditions=str(body.get("preconditions") or ""), steps=steps_text,
            expected_result=str(body.get("expected") or ""), test_type=str(body.get("case_type") or "functional"),
            screen_id=screen.id if screen else None, approval_status="draft", automation_readiness="pending_review",
            source_trace=f"AI suggestion #{s.id} ({s.provider}/{s.model}) {action}ed by {actor}; draft — requires QA approval",
        )
        db.add(tc)
        db.flush()
        # Enforce canonical portal rules (UI-LOC-001, NAV-PATH-001, TC-SEQ-001) on AI output before persistence.
        from app.services.test_case_sequence import build_sequence_context
        from app.services.ui_verification_rules import reconcile_case_ui_rules

        seq_ctx = build_sequence_context(db, project_id)
        reconcile_case_ui_rules(tc, ctx=seq_ctx, db=db)
        from app.services.test_case_canonical import reconcile_case_canonical_mapping

        reconcile_case_canonical_mapping(db, project_id, tc, persist=True)
        affected.append({"type": "test_case", "case_id": case_id, "change": "created_draft"})
        s.target_ref = case_id
    elif s.kind == "finding" and s.target_ref:
        improved_steps = body.get("improved_steps")
        improved_expected = body.get("improved_expected")
        if (isinstance(improved_steps, list) and improved_steps) or (isinstance(improved_expected, str) and improved_expected.strip()):
            tc = db.scalar(select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == str(s.target_ref)))
            if tc is not None:
                from app.services.dashboard_cache import invalidate_dashboard_cache
                from app.services.test_case_sequence import build_sequence_context
                from app.services.ui_verification_rules import reconcile_case_ui_rules

                if isinstance(improved_steps, list) and improved_steps:
                    clean_steps = [str(x).strip() for x in improved_steps if str(x).strip()]
                    if clean_steps:
                        numbered = "\n".join(f"{i}. {ln}" for i, ln in enumerate(clean_steps, 1))
                        tc.steps = numbered if "Navigation:" in numbered or "Execution:" in numbered else f"Execution:\n{numbered}"
                if isinstance(improved_expected, str) and improved_expected.strip():
                    tc.expected_result = improved_expected.strip()
                if str(body.get("approval_impact") or "").strip().lower() == "re_approval_required" and tc.approval_status == "approved":
                    tc.approval_status = "draft"
                seq_ctx = build_sequence_context(db, project_id)
                reconcile_case_ui_rules(tc, ctx=seq_ctx)
                from app.services.test_case_canonical import reconcile_case_canonical_mapping

                reconcile_case_canonical_mapping(db, project_id, tc, persist=True)
                invalidate_dashboard_cache(project_id)
                affected.append({"type": "test_case", "case_id": tc.case_id, "change": "improved_case"})
    s.status = "accepted" if action == "accept" else "edited"
    s.final_answer = _dumps(body)[:8000]
    s.decided_by, s.decided_at = actor, _utcnow()
    db.commit()
    return {"suggestion": serialize_module_suggestion(s), "affected_records": affected}


# ---------------------------------------------------------------------------
# Script semantic validation
# ---------------------------------------------------------------------------

def validate_script(db: Session, project_id: int, script_id: int, *, actor: str | None = None) -> dict[str, Any]:
    script = db.get(GeneratedScript, script_id)
    if script is None or script.project_id != project_id:
        raise LookupError("Script not found")
    from app.services.figma_locator_sync import validate_script_figma_provenance
    from app.services.script_readiness import compute_script_readiness

    readiness = compute_script_readiness(db, script)
    det = {"script_id": script.id, "case_id": script.case_id, "syntax_valid": bool(script.syntax_valid),
           "syntax_message": script.syntax_message, "readiness": str(getattr(readiness, "value", readiness)),
           "figma_provenance_issues": list(validate_script_figma_provenance(db, script) or [])[:20]}
    case = db.scalar(select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == script.case_id))
    path = Path(script.file_path)
    content = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    def deterministic_layer():
        if not script.syntax_valid or not content:
            return {**det, "note": "Fix syntax / regenerate first — semantic AI review needs a valid script."}
        return None

    def ai_layer() -> AiOutcome:
        payload = {
            "standards": STANDARDS,
            "test_case": {"case_id": script.case_id, "title": case.title if case else None,
                          "steps": (case.steps or "")[:3000] if case else None,
                          "expected": (case.expected_result or "")[:1000] if case else None},
            "script": scrub_text(content, limit=12000),
            "deterministic": {k: det[k] for k in ("readiness", "figma_provenance_issues")},
        }
        return run_ai_task(
            db, project_id=project_id, module="script_review", task="validate_script",
            instruction=("Check that the Appium Python script semantically implements every manual step and expected "
                         "result in order (full NAV-PATH-001 path, soft assertions for UI checks, no hard-coded waits "
                         "without reason). Report issues only; never propose new or replacement locators."),
            payload=payload, schema=ScriptReviewOut,
            source_versions={"script": script.content_hash}, allowed_locators=figma_locator_values(db, project_id), actor=actor,
        )

    prio = resolve_with_priority(deterministic=deterministic_layer, ai=ai_layer)
    stored: list[AiSuggestion] = []
    if prio.ai and prio.ai.ok and prio.ai.data:
        items = [{"kind": "script_issue", "target_type": "script", "target_ref": str(script.id), "payload": i,
                  "summary": i.get("description"), "reasoning": i.get("recommendation")} for i in prio.ai.data.get("issues") or []]
        stored = _store_suggestions(db, project_id, "script_review", prio.ai, items, {"script_id": script.id, "verdict": prio.ai.data.get("verdict")})
    return _envelope("script_review", "validate_script", db, det, prio, stored)


# ---------------------------------------------------------------------------
# Failure root-cause analysis (reads existing results/logs/screenshots only)
# ---------------------------------------------------------------------------

_FAILURE_RULES = [
    (re.compile(r"nosuchelement|no such element|unable to locate|element not found", re.I), "locator_mismatch",
     "Element not found on screen — compare the Figma locator with runtime evidence (Analyse Locator Mismatch)."),
    (re.compile(r"session not created|econnrefused|could not start a new session|device .* (offline|not found)|adb", re.I),
     "environment", "Appium/device environment failure — check device connection and Appium server, then re-run."),
    (re.compile(r"timeout|timed out", re.I), "timing", "Timed out waiting — verify navigation path reached the expected screen."),
    (re.compile(r"stale element", re.I), "timing", "Stale element — screen re-rendered during interaction."),
]


def classify_failure(text: str, failure_kind: str | None) -> dict[str, Any] | None:
    if failure_kind and failure_kind.lower() in ("infra", "environment", "error_infra"):
        return {"root_cause_category": "environment", "explanation": f"Recorded failure kind: {failure_kind}", "rule": "failure_kind"}
    for pat, cat, expl in _FAILURE_RULES:
        m = pat.search(text or "")
        if m:
            return {"root_cause_category": cat, "explanation": expl, "rule": pat.pattern[:60], "matched": m.group(0)}
    return None


def analyse_failure(db: Session, project_id: int, result_id: int, *, force_ai: bool = False, actor: str | None = None) -> dict[str, Any]:
    r = db.get(ExecutionResult, result_id)
    if r is None or r.project_id != project_id:
        raise LookupError("Execution result not found")
    ex = db.get(Execution, r.execution_id)
    text = " ".join(filter(None, [r.message, r.actual, r.failure_kind]))
    det = {"result_id": r.id, "case_id": r.case_id, "status": r.status, "run_id": ex.run_id if ex else None,
           "classification": classify_failure(text, r.failure_kind)}

    def deterministic_layer():
        return det if det["classification"] and not force_ai else None

    def ai_layer() -> AiOutcome:
        log_tail = ""
        if ex and ex.log_path and Path(ex.log_path).is_file():
            raw = Path(ex.log_path).read_text(encoding="utf-8", errors="replace")
            lines = [ln for ln in raw.splitlines() if r.case_id in ln] or raw.splitlines()
            log_tail = scrub_text("\n".join(lines[-60:]), limit=4000)
        images: list[tuple[bytes, str]] = []
        if r.screenshot_path and Path(r.screenshot_path).is_file() and Path(r.screenshot_path).stat().st_size <= 4 * 1024 * 1024:
            suffix = Path(r.screenshot_path).suffix.lower()
            mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}.get(suffix)
            if mime:
                images.append((Path(r.screenshot_path).read_bytes(), mime))
        payload = {
            "case_id": r.case_id, "status": r.status, "failure_kind": r.failure_kind,
            "message": scrub_text(r.message, 2000), "expected": scrub_text(r.expected, 1000), "actual": scrub_text(r.actual, 1000),
            "step_results": scrub_text(r.step_results_json, 3000), "log_tail": log_tail,
            "deterministic_classification": det["classification"], "has_screenshot": bool(images),
        }
        return run_ai_task(
            db, project_id=project_id, module="failure_analysis", task="analyse_failure",
            instruction=("Determine the most likely root cause of this automation failure using the result, logs and "
                         "screenshot. Distinguish product bugs from locator, navigation, timing, environment, test-data "
                         "and script defects. Suggest resolutions; never propose new locators."),
            payload=payload, schema=FailureAnalysisOut, images=images,
            source_versions={"result": r.id, "finished": str(r.finished_at)},
            allowed_locators=figma_locator_values(db, project_id), actor=actor,
        )

    prio = resolve_with_priority(deterministic=deterministic_layer, ai=ai_layer)
    stored: list[AiSuggestion] = []
    if prio.ai and prio.ai.ok and prio.ai.data:
        d = prio.ai.data
        stored = _store_suggestions(db, project_id, "failure_analysis", prio.ai, [{
            "kind": "failure_root_cause", "target_type": "execution_result", "target_ref": str(r.id), "payload": d,
            "summary": f"{d.get('root_cause_category')}: {d.get('explanation')}", "reasoning": "; ".join(d.get("suggested_resolution") or [])}],
            {"result_id": r.id, "deterministic": det["classification"]})
    return _envelope("failure_analysis", "analyse_failure", db, det, prio, stored)


# ---------------------------------------------------------------------------
# Report summary (numbers come only from SQLite)
# ---------------------------------------------------------------------------

def report_metrics(db: Session, project_id: int, execution_id: int | None = None) -> dict[str, Any]:
    ex_stmt = select(Execution).where(Execution.project_id == project_id)
    ex = db.get(Execution, execution_id) if execution_id else db.scalar(ex_stmt.order_by(Execution.id.desc()))
    if ex is not None and ex.project_id != project_id:
        raise LookupError("Execution not found")
    approvals = dict(db.execute(select(TestCase.approval_status, func.count(TestCase.id))
                                .where(TestCase.project_id == project_id).group_by(TestCase.approval_status)).all())
    out: dict[str, Any] = {"source": "SQLite", "test_cases_by_approval": {str(k): int(v) for k, v in approvals.items()},
                           "execution": None}
    if ex is not None:
        by_status = dict(db.execute(select(ExecutionResult.status, func.count(ExecutionResult.id))
                                    .where(ExecutionResult.execution_id == ex.id).group_by(ExecutionResult.status)).all())
        kinds = dict(db.execute(select(ExecutionResult.failure_kind, func.count(ExecutionResult.id))
                                .where(ExecutionResult.execution_id == ex.id, ExecutionResult.failure_kind.is_not(None))
                                .group_by(ExecutionResult.failure_kind)).all())
        out["execution"] = {"run_id": ex.run_id, "status": ex.status, "platform": ex.platform, "total": ex.total,
                            "passed": ex.passed, "failed": ex.failed, "blocked": ex.blocked, "skipped": ex.skipped,
                            "results_by_status": {str(k): int(v) for k, v in by_status.items()},
                            "failure_kinds": {str(k): int(v) for k, v in kinds.items()}, "duration_s": ex.duration_s}
    return out


def generate_report_summary(db: Session, project_id: int, *, execution_id: int | None = None, actor: str | None = None) -> dict[str, Any]:
    metrics = report_metrics(db, project_id, execution_id)
    e = metrics["execution"]
    det_text = (f"Run {e['run_id']} ({e['platform']}, {e['status']}): {e['passed']}/{e['total']} passed, {e['failed']} failed, "
                f"{e['blocked']} blocked." if e else "No executions recorded for this project yet.")
    det = {"metrics": metrics, "summary": det_text}

    def deterministic_layer():
        return det if e is None else None

    def ai_layer() -> AiOutcome:
        return run_ai_task(
            db, project_id=project_id, module="report_summary", task="report_summary",
            instruction=("Write a concise executive test report summary using ONLY the supplied SQLite metrics. Do not "
                         "invent numbers, pass rates or device results; quote figures exactly as given."),
            payload={"metrics": metrics}, schema=ReportSummaryOut, source_versions={"metrics": _hash(metrics)}, actor=actor,
        )

    prio = resolve_with_priority(deterministic=deterministic_layer, ai=ai_layer)
    stored: list[AiSuggestion] = []
    if prio.ai and prio.ai.ok and prio.ai.data:
        stored = _store_suggestions(db, project_id, "report_summary", prio.ai, [{
            "kind": "report_summary", "target_type": "execution", "target_ref": e["run_id"] if e else None,
            "payload": prio.ai.data, "summary": prio.ai.data.get("summary"), "reasoning": None}], {"metrics": metrics})
    return _envelope("report_summary", "report_summary", db, det, prio, stored)


# ---------------------------------------------------------------------------
# Locator mismatch explanation (explain only — never infer/replace)
# ---------------------------------------------------------------------------

def analyse_locator_mismatch(db: Session, project_id: int, locator_id: int, *, actor: str | None = None) -> dict[str, Any]:
    loc = db.get(Locator, locator_id)
    if loc is None or loc.project_id != project_id:
        raise LookupError("Locator not found")
    ev = list(db.scalars(select(LocatorEvidence).where(LocatorEvidence.locator_id == loc.id)
                         .order_by(LocatorEvidence.id.desc()).limit(10)).all())
    screen = db.get(Screen, loc.screen_id) if loc.screen_id else None
    det = {"locator_id": loc.id, "element_key": loc.element_key, "strategy": loc.strategy,
           "figma_element_name": loc.figma_element_name, "screen": screen.name if screen else None,
           "verification_status": loc.verification_status, "provenance_status": loc.provenance_status,
           "evidence": [{"kind": e.kind, "result": e.result, "detail": scrub_text(e.detail, 500),
                         "created_at": e.created_at.isoformat() if e.created_at else None} for e in ev]}
    failing = [e for e in ev if (e.result or "").lower() not in ("pass", "passed", "ok", "verified", "found")]

    def deterministic_layer():
        if not ev:
            return {**det, "note": "No runtime verification evidence — nothing to explain yet (verify on a device first)."}
        if not failing:
            return {**det, "note": "All recorded evidence passed — no mismatch."}
        return None

    def ai_layer() -> AiOutcome:
        return run_ai_task(
            db, project_id=project_id, module="locator_mismatch", task="explain_locator_mismatch",
            instruction=("Explain why the Figma-defined locator did not verify at runtime, from the evidence. Explain only: "
                         "do NOT propose, infer or rewrite any locator. Raise QA questions for the designer/developer."),
            payload={"locator": {k: det[k] for k in ("element_key", "strategy", "figma_element_name", "screen",
                                                      "verification_status", "provenance_status")},
                     "figma_value": loc.value, "evidence": det["evidence"]},
            schema=ExplanationOut, source_versions={"evidence": [e.id for e in ev]},
            allowed_locators=[loc.value], actor=actor,
        )

    prio = resolve_with_priority(deterministic=deterministic_layer, ai=ai_layer)
    stored: list[AiSuggestion] = []
    if prio.ai and prio.ai.ok and prio.ai.data:
        stored = _store_suggestions(db, project_id, "locator_mismatch", prio.ai, [{
            "kind": "locator_explanation", "target_type": "locator", "target_ref": str(loc.id), "payload": prio.ai.data,
            "summary": prio.ai.data.get("explanation"), "reasoning": "; ".join(prio.ai.data.get("likely_causes") or [])}],
            {"locator_id": loc.id})
    return _envelope("locator_mismatch", "explain_locator_mismatch", db, det, prio, stored)


# ---------------------------------------------------------------------------
# Contextual assistance: Explain Issue
# ---------------------------------------------------------------------------

def explain_issue(db: Session, project_id: int, *, context_module: str, title: str, details: str,
                  actor: str | None = None) -> dict[str, Any]:
    det = {"context_module": context_module, "title": title[:300]}

    def ai_layer() -> AiOutcome:
        return run_ai_task(
            db, project_id=project_id, module="assistant", task="explain_issue",
            instruction=("Explain this portal issue to a QA engineer in plain language and suggest resolution steps within "
                         "the portal workflow. Raise QA questions when information is missing."),
            payload={"standards": STANDARDS, "page": context_module[:64], "title": title[:300], "details": scrub_text(details, 4000)},
            schema=ExplanationOut, actor=actor,
        )

    prio = resolve_with_priority(ai=ai_layer)
    return _envelope("assistant", "explain_issue", db, det, prio, [],
                     {"explanation": prio.ai.data if prio.ai and prio.ai.ok else None})


# ---------------------------------------------------------------------------
# DFD AI cross-check (read-only for approved versions)
# ---------------------------------------------------------------------------

def _pair(src: str | None, dst: str | None) -> tuple[str, str]:
    from app.services.dfd_navigation import normalize_screen_name

    return normalize_screen_name(src), normalize_screen_name(dst)


def diff_dfd_edges(reference: list[dict[str, Any]], ai_edges: list[dict[str, Any]]) -> dict[str, Any]:
    """Deterministic diff of AI-extracted edges vs the reference (approved/extracted) edges, by screen pair."""
    from app.services.dfd_navigation import normalize_screen_name

    ref: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for e in reference:
        ref[_pair(e.get("source"), e.get("target"))].append(e)
    ref_names = {n for pair in ref for n in pair}

    def compact(s: str) -> str:
        return re.sub(r"[^a-z0-9]", "", s.lower())

    def canonical(name: str | None) -> str:
        norm = normalize_screen_name(name)
        if norm in ref_names:
            return norm
        head = compact(re.split(r"[:(\-–—•]", str(name or ""), maxsplit=1)[0])
        hits = [r for r in ref_names if compact(r) and compact(r) in head]
        return max(hits, key=lambda r: len(compact(r))) if hits else norm

    got: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for e in ai_edges:
        got[(canonical(e.get("source")), canonical(e.get("target")))].append(e)
    matches, label_diffs = [], []
    for pair in sorted(set(ref) & set(got)):
        r, a = ref[pair][0], got[pair][0]
        r_label = (r.get("action") or r.get("label") or "").lower()
        a_label = (a.get("action") or a.get("label") or "").lower()
        rt, at = set(re.findall(r"[a-z]+", r_label)), set(re.findall(r"[a-z]+", a_label))
        item = {"source": r.get("source"), "target": r.get("target"), "reference_action": r_label, "ai_action": a_label}
        (matches if (not rt or not at or rt & at) else label_diffs).append(item)
    extra = [{"source": got[p][0].get("source"), "target": got[p][0].get("target"),
              "ai_action": got[p][0].get("action") or got[p][0].get("label"), "condition": got[p][0].get("condition")}
             for p in sorted(set(got) - set(ref))]
    missing = [{"source": ref[p][0].get("source"), "target": ref[p][0].get("target"),
                "reference_action": ref[p][0].get("action") or ref[p][0].get("label")} for p in sorted(set(ref) - set(got))]
    return {"matches": matches, "label_diffs": label_diffs, "extra_in_ai": extra, "missing_in_ai": missing,
            "counts": {"reference": len(reference), "ai": len(ai_edges), "match": len(matches),
                       "label_diff": len(label_diffs), "extra_in_ai": len(extra), "missing_in_ai": len(missing)}}


def analyse_dfd(db: Session, project_id: int, version_id: int, *, actor: str | None = None) -> dict[str, Any]:
    """Cursor/Gemini vision cross-check of a raster DFD. Never modifies the version or its (approved) edges."""
    from types import SimpleNamespace

    from app.models import DfdNavigationEdge, DfdVersion
    from app.services.dfd_extraction import DfdAiFailed, DfdAiUnavailable, _ai_raster

    v = db.get(DfdVersion, version_id)
    if v is None or v.project_id != project_id:
        raise LookupError("DFD version not found")
    if v.file_type not in ("png", "jpg", "jpeg", "pdf"):
        raise ValueError("AI vision cross-check applies to PNG/JPG/PDF DFDs; JSON/draw.io/SVG are extracted deterministically.")
    reference = [{"source": e.source_name, "target": e.target_name, "action": e.action or e.label}
                 for e in db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == v.id)).all()]
    det = {"version_id": v.id, "approval_status": v.approval_status, "reference_edges": len(reference),
           "reference_method": v.extraction_method}
    holder: dict[str, Any] = {}

    def ai_layer() -> AiOutcome:
        try:
            res = _ai_raster(db, v, Path(v.storage_path).read_bytes())
        except (DfdAiUnavailable, DfdAiFailed) as exc:
            return AiOutcome(status="failed", module="dfd_analysis", task="dfd_raster_extract", message=str(exc))
        holder["result"] = res
        req = db.get(AiRequest, res.get("ai_request_id")) if res.get("ai_request_id") else None
        out = AiOutcome(status="cached" if res.get("ai_cache") else "ok", module="dfd_analysis", task="dfd_raster_extract",
                        provider=res.get("ai_provider"), model=res.get("ai_model"), data={"edges": len(res["edges"])})
        if req is not None:
            out.request_id, out.tokens_in, out.tokens_out = req.id, req.tokens_in, req.tokens_out
            out.tokens_total, out.cost_cents, out.usage_reported = req.tokens_total, req.cost_cents, bool(req.usage_reported)
            out.duration_ms = req.duration_ms
        return out

    prio = resolve_with_priority(ai=ai_layer)
    suggestions: list[AiSuggestion] = []
    diff = None
    if "result" in holder:
        res = holder["result"]
        diff = diff_dfd_edges(reference, res["edges"])
        meta = SimpleNamespace(provider=res.get("ai_provider"), model=res.get("ai_model"), request_id=res.get("ai_request_id"))
        items = (
            [{"kind": "dfd_extra_edge", "target_type": "dfd_version", "target_ref": str(v.id), "payload": e,
              "summary": f"AI sees {e['source']} → {e['target']} ({e.get('ai_action') or 'no label'}) not in the {v.approval_status} DFD edges",
              "reasoning": "Review the DFD image; add via a new DFD version or QA clarification if real."} for e in diff["extra_in_ai"]]
            + [{"kind": "dfd_missing_edge", "target_type": "dfd_version", "target_ref": str(v.id), "payload": e,
                "summary": f"AI did not read {e['source']} → {e['target']} ({e.get('reference_action') or ''}) from the image",
                "reasoning": "Reference edge kept; verify the image is legible for this connector."} for e in diff["missing_in_ai"]]
            + [{"kind": "dfd_label_diff", "target_type": "dfd_version", "target_ref": str(v.id), "payload": e,
                "summary": f"{e['source']} → {e['target']}: reference '{e['reference_action']}' vs AI '{e['ai_action']}'",
                "reasoning": "Labels differ; reference stays authoritative unless QA changes it."} for e in diff["label_diffs"]]
        )
        suggestions = _store_suggestions(db, project_id, "dfd_analysis", meta, items,  # type: ignore[arg-type]
                                         {"reference": det, "ai_screens": res.get("screens"), "ai_warnings": res.get("warnings")})
    return _envelope("dfd_analysis", "dfd_raster_extract", db, det, prio, suggestions,
                     {"diff": diff, "ai_screens": holder.get("result", {}).get("screens"),
                      "ai_edges": holder.get("result", {}).get("edges")})
