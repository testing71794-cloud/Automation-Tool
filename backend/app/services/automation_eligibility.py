"""Deterministic automation capability vs execution readiness classifier (Phase 2).

Separates:
  - Automation Capability: Automatable | Partially Automatable | Manual-only
  - Execution Readiness:   Execution Ready | Design Ready | Pending Script |
                           Pending Runtime Validation | Pending Developer ID Implementation | Blocked

Missing scripts, unavailable devices, unverified locators, and unresolved navigation
never classify an Appium-automatable case as Manual-only. Onboarding/marketing copy
mentioning hardware (e.g. "HP Sprocket Sense printer") does not mark non-hardware
screens as hardware-blocked.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import Element, GeneratedScript, Locator, Screen, TestCase
from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness


def _loads(raw: str | None) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}

_READINESS_LABELS = frozenset(
    {
        "Execution Ready",
        "Design Ready",
        "Pending Script",
        "Pending Runtime Validation",
        "Pending Developer ID Implementation",
        "Pending Locators",
        "Blocked",
    }
)

# Genuine hardware-only interactions (physical printer pairing, print output, paper/LED, NFC/BLE hardware)
_TRUE_HARDWARE_MODULE_HINTS = ("printer", "print", "firmware", "bluetooth", "hardware", "ble", "paper", "zink")
_TRUE_HARDWARE_STEP_RE = re.compile(
    r"\b(pair\s+printer|bluetooth\s+pairing|physical\s+printer|print\s+photo|load\s+paper|led\s+blink|firmware\s+flash|usb\s+printer)\b",
    re.IGNORECASE,
)
_NON_HARDWARE_MODULES = {"splash", "onboarding", "sign up", "signup", "log in", "login", "forgot password", "authentication", "errors"}
_LOCATOR_BAD_STATUSES = {"invalid", "stale", "missing", "rejected", "duplicate", "superseded", "unverified"}
_LOCATOR_BAD_PROVENANCE = {
    "superseded_by_figma", "superseded_by_developer", "not_in_app",
    "retired_not_in_current_doc", "device_captured_rejected",
}
# Raw Figma node paths / status-chrome labels are not Automation IDs (UI-LOC-001).
_FIGMA_NODE_ID_KEY_RE = re.compile(r"^I?\d+:\d+(?:;[I\d:]+)*(?:#\d+)?$", re.IGNORECASE)
_NON_AUTOMATABLE_ELEMENT_NAMES = frozenset(
    {
        "time",
        "status bar",
        "statusbar",
        "battery",
        "signal",
        "wifi",
        "wi-fi",
        "carrier",
        "notch",
        "home indicator",
    }
)


def _approved_platform_locator(row: Locator) -> bool:
    """Only authoritative Figma, developer, or QA-approved device mappings qualify."""
    status = (row.verification_status or "").strip().lower()
    provenance = (row.provenance_status or "").strip().lower()
    source = (row.source or "").strip().lower()
    if not row.value or provenance in _LOCATOR_BAD_PROVENANCE:
        return False
    # Default column value is "unverified"; that is not a Figma-authority reject when
    # source/provenance already mark the row as Figma-defined (Schema v11).
    hard_bad = _LOCATOR_BAD_STATUSES - {"unverified"}
    if status in hard_bad:
        return False
    if source in {"figma_extract", "figma_draft", "figma_authoritative"}:
        if status in {"figma_extracted", "verified", "mapped", "imported"}:
            return True
        # DB default "unverified" / blank until sync stamps figma_extracted.
        if status in {"", "unverified"} and provenance in {
            "", "figma_authoritative", "figma_extracted", "figma_draft",
        }:
            return True
        return False
    if status == "unverified":
        return False
    if source == "developer_provided":
        try:
            from app.services.developer_locators import is_usable_developer_locator

            return status in {"developer_provided", "verified", "mapped", "imported"} and is_usable_developer_locator(row)
        except Exception:
            return False
    return provenance == "device_captured_approved" and status in {"device_captured_approved", "verified"}


def _is_raw_figma_node_key(value: str | None) -> bool:
    raw = str(value or "").strip()
    return bool(raw) and bool(_FIGMA_NODE_ID_KEY_RE.fullmatch(raw))


def _element_lacks_automation_id(el: Element | None, *, platform: str) -> bool:
    """True when the element cannot yield a Figma/developer Automation ID (informational only)."""
    if el is None:
        return True
    name = (el.name or "").strip().casefold()
    key = (el.element_key or "").strip()
    if name in _NON_AUTOMATABLE_ELEMENT_NAMES or key.casefold() in _NON_AUTOMATABLE_ELEMENT_NAMES:
        return True
    if _is_raw_figma_node_key(key) or _is_raw_figma_node_key(el.figma_component_node):
        # Layer has only a node path — no Automation ID annotation to map.
        from app.services.figma_locator_sync import extract_exact_figma_locator

        return extract_exact_figma_locator(el, platform=platform) is None
    from app.services.figma_locator_sync import extract_exact_figma_locator

    return extract_exact_figma_locator(el, platform=platform) is None


def _key_is_non_mandatory_locator_gap(key: str | None) -> bool:
    """Optional/decorative or runtime-only keys must not block whole-case eligibility (UI-LOC-001)."""
    raw = str(key or "").strip()
    if not raw:
        return True
    low = raw.casefold()
    if low in _NON_AUTOMATABLE_ELEMENT_NAMES:
        return True
    if _is_raw_figma_node_key(raw):
        return True
    if low.endswith("__runtime") or low.startswith("runtime_"):
        return True
    return False


def _case_locator_requirements(
    db: Session,
    case: TestCase,
    platform: str,
    *,
    nav_ctx: dict[str, Any] | None = None,
    nav_validation: dict[str, Any] | None = None,
    elements_by_id: dict[int, Element] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return required target elements and actionable navigation locators (no intermediate anchors)."""
    td = _loads(case.test_data)
    metadata = td.get("metadata") if isinstance(td.get("metadata"), dict) else {}
    key_targets: list[dict[str, Any]] = []
    element_targets: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, int | None]] = set()
    seen_elements: set[int] = set()

    # Reuse the NAV context's project-scoped screen rows to resolve outcome
    # assertions on a different screen without issuing per-assertion queries.
    if nav_ctx is None:
        cache = db.info.setdefault("_platform_eligibility_nav_ctx", {})
        cache_key = (int(case.project_id), platform)
        nav_ctx = cache.get(cache_key)
        if nav_ctx is None:
            from app.services.navigation_completeness import build_nav_path_context

            nav_ctx = build_nav_path_context(db, case.project_id, platform=platform)
            cache[cache_key] = nav_ctx

    screens_by_code: dict[str, int] = {}
    for screen_row in (nav_ctx.get("screens") or {}).values():
        code = str(getattr(screen_row, "screen_code", "") or "").strip().casefold()
        if code:
            screens_by_code[code] = int(screen_row.id)
            # Canonical source labels can omit a Figma node suffix kept in
            # screen_code (for example CR_01A vs CR_01A__26:16263).
            base_code = code.split("__", 1)[0]
            screens_by_code.setdefault(base_code, int(screen_row.id))

    def screen_id_for_code(value: Any, fallback: int | None) -> int | None:
        code = str(value or "").strip().casefold()
        return screens_by_code.get(code) or screens_by_code.get(code.split("__", 1)[0]) or fallback

    def add_key(value: Any, screen_id: int | None = None, *, reason: str = "case objective") -> None:
        key = str(value or "").strip()
        if not key:
            return
        marker = (key, screen_id)
        if marker not in seen_keys:
            seen_keys.add(marker)
            key_targets.append({"key": key, "screen_id": screen_id, "reason": reason})

    def add_element(value: Any, *, reason: str = "case objective") -> None:
        try:
            element_id = int(value)
        except (TypeError, ValueError):
            return
        if element_id not in seen_elements:
            seen_elements.add(element_id)
            element_targets.append({"element_id": element_id, "reason": reason})

    required_screens = td.get("required_locator_screen_codes")
    required_screens = required_screens if isinstance(required_screens, dict) else {}
    for item in td.get("required_locator_keys") or []:
        add_key(item, screen_id_for_code(required_screens.get(str(item)), case.screen_id))
    for item in [*(td.get("required_element_ids") or []), *(metadata.get("required_element_ids") or [])]:
        add_element(item)
    for ref in td.get("locator_refs") or []:
        if isinstance(ref, dict):
            add_element(ref.get("element_id"), reason="case locator reference")
    for action in td.get("actions") or []:
        if not isinstance(action, dict):
            continue
        kind = str(action.get("kind") or "").lower()
        if kind in {"swipe", "wait", "auto", "launch", "clean_state_init"}:
            continue
        add_key(
            action.get("locator_key") or action.get("automation_id"),
            screen_id_for_code(action.get("screen_code") or action.get("target_screen_code"), case.screen_id),
        )
        add_element(action.get("element_id"))
    for assertion in td.get("assertions") or []:
        if not isinstance(assertion, dict) or assertion.get("mandatory") is False:
            continue
        add_key(
            assertion.get("locator_key") or assertion.get("automation_id"),
            screen_id_for_code(assertion.get("screen_code") or assertion.get("target_screen_code"), case.screen_id),
        )
        add_element(assertion.get("element_id"))

    # Navigation actions are required; intermediate-screen anchors are intentionally not.
    from app.services.navigation_completeness import validate_case

    if nav_validation is None:
        nav_validation = validate_case(nav_ctx, case)
    for step in nav_validation.get("expected_path_steps") or []:
        kind = str(step.get("kind") or "").lower()
        if kind in {"tap", "input", "input_and_submit"}:
            source_id = step.get("from_screen_id")
            try:
                source_id = int(source_id) if source_id is not None else None
            except (TypeError, ValueError):
                source_id = None
            add_key(step.get("locator_key") or step.get("trigger_locator"), source_id, reason="approved navigation action")
            submit = step.get("submit_locator") if isinstance(step.get("submit_locator"), dict) else {}
            add_key(submit.get("locator_key"), source_id, reason="approved navigation submit action")
            add_element(step.get("element_id"), reason="approved navigation action")

    return key_targets, element_targets


def evaluate_platform_locator_eligibility(
    db: Session,
    case: TestCase,
    *,
    platform: str,
    screen: Screen | None = None,
    locator_rows: list[Locator] | None = None,
) -> dict[str, Any]:
    """Platform-specific locator gate, independent of selected device/Appium availability."""
    plat = (platform or "android").strip().lower()
    scr = screen or (db.get(Screen, case.screen_id) if case.screen_id else None)
    cacheable = locator_rows is None
    eval_cache = db.info.setdefault("_platform_eligibility_results", {})
    eval_key = (int(case.project_id), str(case.case_id), plat, str(case.updated_at or ""))
    if cacheable and eval_key in eval_cache:
        return eval_cache[eval_key]

    def finish(result: dict[str, Any]) -> dict[str, Any]:
        if cacheable:
            eval_cache[eval_key] = result
        return result

    from app.services.portal_platform import evaluate_case_platform_applicability

    applicability = evaluate_case_platform_applicability(case, scr, platform=plat)
    from app.services.universal_tc_rules import is_active_case
    if not is_active_case(case):
        return finish({
            "platform": plat, "status": "Not Applicable", "eligible": False,
            "reason": "Superseded historical cases are excluded from automation eligibility.",
            "missing_locator_targets": [], "required_locator_count": 0, "available_locator_count": 0,
        })
    if applicability.get("status") == "not_applicable":
        return finish({
            "platform": plat, "status": "Not Applicable", "eligible": False,
            "reason": applicability.get("reason"), "missing_locator_targets": [],
            "required_locator_count": 0, "available_locator_count": 0,
        })

    # A case-scoped QA dependency is a real behavioral gate, not a locator gap.
    # Keep it distinct so adding locators cannot make an unresolved objective runnable.
    structured = _loads(case.test_data)
    metadata = structured.get("metadata") if isinstance(structured.get("metadata"), dict) else {}
    qa_blocking_ids = sorted({int(value) for value in (metadata.get("qa_blocking_ids") or [])
                              if str(value).isdigit()})
    if qa_blocking_ids or "blocked by qa" in str(case.automation_tag or "").lower():
        reason = "Behavior is unresolved by approved evidence; resolve only the referenced QA clarification(s)."
        if qa_blocking_ids:
            reason += " " + ", ".join(f"QA-{qid}" for qid in qa_blocking_ids)
        return finish({
            "platform": plat, "status": "Blocked by QA", "eligible": False,
            "reason": reason,
            "qa_blocking_ids": qa_blocking_ids,
            "missing_locator_targets": [], "required_locator_count": 0, "available_locator_count": 0,
        })

    if _is_genuinely_hardware_only(case, scr):
        return finish({
            "platform": plat, "status": "Manual Only", "eligible": False,
            "reason": "This objective requires physical hardware or an external fixture unavailable to Appium.",
            "missing_locator_targets": [], "required_locator_count": 0, "available_locator_count": 0,
        })

    if locator_rows is None:
        cache = db.info.setdefault("_platform_eligibility_locator_rows", {})
        rows = cache.get((int(case.project_id), plat))
        if rows is None:
            rows = list(db.scalars(select(Locator).where(Locator.project_id == case.project_id, Locator.platform == plat)).all())
            cache[(int(case.project_id), plat)] = rows
    else:
        rows = locator_rows
    approved_cache = db.info.setdefault("_platform_eligibility_approved_locators", {})
    approved_key = (int(case.project_id), plat)
    approved = approved_cache.get(approved_key)
    if approved is None:
        approved = [row for row in rows if _approved_platform_locator(row)]
        approved_cache[approved_key] = approved
    nav_cache = db.info.setdefault("_platform_eligibility_nav_ctx", {})
    nav_ctx = nav_cache.get((int(case.project_id), plat))
    if nav_ctx is None:
        from app.services.navigation_completeness import build_nav_path_context

        nav_ctx = build_nav_path_context(db, case.project_id, platform=plat)
        nav_cache[(int(case.project_id), plat)] = nav_ctx
    from app.services.navigation_completeness import validate_case

    nav_results = db.info.setdefault("_platform_eligibility_nav_results", {})
    nav_key = (int(case.project_id), plat, case.case_id)
    nav_validation = nav_results.get(nav_key)
    if nav_validation is None:
        nav_validation = validate_case(nav_ctx, case)
        nav_results[nav_key] = nav_validation
    elements_cache = db.info.setdefault("_platform_eligibility_elements", {})
    elements_by_id = elements_cache.get(int(case.project_id))
    if elements_by_id is None:
        elements_by_id = {
            el.id: el for el in db.scalars(select(Element).where(Element.project_id == case.project_id)).all()
        }
        elements_cache[int(case.project_id)] = elements_by_id
    key_targets, element_targets = _case_locator_requirements(
        db, case, plat, nav_ctx=nav_ctx, nav_validation=nav_validation,
        elements_by_id=elements_by_id,
    )

    index_cache = db.info.setdefault("_platform_eligibility_locator_index", {})
    token_index = index_cache.get((int(case.project_id), plat))
    if token_index is None:
        token_index = set()
        for row in approved:
            sid = int(row.screen_id) if row.screen_id is not None else None
            for raw in (row.element_key, row.value, row.figma_element_name, row.figma_element_node_id):
                token = str(raw or "").strip().casefold()
                if token:
                    token_index.add((sid, token))
        index_cache[(int(case.project_id), plat)] = token_index

    def matches_key(target: dict[str, Any]) -> bool:
        key = target["key"].casefold()
        screen_id = target.get("screen_id")
        return ((screen_id, key) in token_index or (None, key) in token_index) or (
            screen_id is None and any(token == key for _sid, token in token_index)
        )

    missing: list[dict[str, Any]] = []
    available = 0
    informational_gaps: list[dict[str, Any]] = []
    for target in key_targets:
        key = str(target.get("key") or "")
        if _key_is_non_mandatory_locator_gap(key):
            informational_gaps.append({**target, "target": key, "classification": "optional_or_non_automatable"})
            continue
        if matches_key(target):
            available += 1
        else:
            missing.append({**target, "target": key})
    for target in element_targets:
        el = elements_by_id.get(target["element_id"])
        if el is None:
            # Stale element id references are not mandatory Automation ID gaps.
            informational_gaps.append({**target, "target": f"element_id:{target['element_id']}", "classification": "missing_element_row"})
            continue
        if _element_lacks_automation_id(el, platform=plat):
            informational_gaps.append(
                {
                    **target,
                    "target": el.element_key or el.name or f"element_id:{el.id}",
                    "figma_node_id": el.figma_component_node,
                    "screen_id": el.screen_id,
                    "classification": "no_figma_automation_id",
                }
            )
            continue
        node = (el.figma_component_node or "").strip().casefold()
        element_key = (el.element_key or "").strip().casefold()
        from app.services.figma_locator_sync import extract_exact_figma_locator

        exact = extract_exact_figma_locator(el, platform=plat)
        exact_value = (exact[1] if exact else "").strip().casefold()
        target_tokens = {token for token in (node, element_key, exact_value) if token}
        sid = int(el.screen_id) if el.screen_id is not None else None
        found = any((sid, token) in token_index or (None, token) in token_index for token in target_tokens)
        if found:
            available += 1
        else:
            missing.append({
                **target,
                "target": el.element_key or el.name or f"element_id:{el.id}",
                "figma_node_id": el.figma_component_node,
                "screen_id": el.screen_id,
            })

    for nav_reason in nav_validation.get("missing") or []:
        text = str(nav_reason)
        if "Figma locator" in text:
            # Navigation actionable gaps remain mandatory; raw node-only mentions stay informational.
            if _is_raw_figma_node_key(text) or "locator missing in Figma" in text.lower():
                informational_gaps.append({"target": text, "reason": "approved navigation action", "classification": "nav_informational"})
            else:
                missing.append({"target": text, "reason": "approved navigation action"})

    structured = _loads(case.test_data)
    metadata = structured.get("metadata") if isinstance(structured.get("metadata"), dict) else {}

    # The final destination is the objective for a Transition case, and the
    # target screen is the objective for consolidated UI verification. Require
    # at least one approved platform locator there so navigation-only scripts
    # with no observable target cannot be counted as automatable. Intermediate
    # screens remain action-only and do not receive this gate.
    # QA may approve hyperlink-open verification with no destination Automation IDs
    # (destination_verification=hyperlink_open_success).
    destination_verification = str(
        metadata.get("destination_verification")
        or structured.get("destination_verification")
        or ""
    ).strip().casefold()
    skip_target_anchor = destination_verification in {
        "hyperlink_open_success",
        "hyperlink_opened",
        "no_target_screen_ids",
        "link_opens_page",
    }
    objective_type = (case.test_type or "").strip().casefold().replace("_", " ")
    if (
        scr is not None
        and objective_type in {"transition", "ui", "ui verification"}
        and not skip_target_anchor
    ):
        target_screen_has_locator = any(
            locator.screen_id == scr.id and _approved_platform_locator(locator)
            for locator in approved
        )
        already_reported = any(
            item.get("classification") == "required_target_screen_anchor"
            for item in missing
        )
        if not target_screen_has_locator and not already_reported:
            missing.append({
                "target": f"final_screen:{scr.screen_code or scr.name or scr.id}",
                "screen_id": scr.id,
                "figma_node_id": scr.figma_node_id,
                "reason": "The final target screen has no approved locator for the transition/UI objective.",
                "classification": "required_target_screen_anchor",
            })

    locator_mode = str(structured.get("locator_mapping_status") or metadata.get("locator_mapping_status") or "").strip().lower()
    feasibility = str(structured.get("automation_feasible") or metadata.get("automation_feasibility") or "").strip().lower()
    no_supported_recipe = (
        metadata.get("automation_recipe_available") is False
        and metadata.get("manual_execution_required") is not True
    )
    # An absent recipe says that automation work is incomplete; it does not prove
    # that the scenario itself requires a human. Keep those states distinct.
    explicit_manual = locator_mode == "manual_or_gesture_no_locator_required" or metadata.get("manual_execution_required") is True or (
        not key_targets and not element_targets and "manual" in str(case.automation_tag or "").lower()
    )
    if explicit_manual:
        return {
            "platform": plat, "status": "Manual Only", "eligible": False,
            "reason": "The approved case classification requires manual execution or a non-Appium interaction.",
            "missing_locator_targets": [], "required_locator_count": 0, "available_locator_count": 0,
        }

    if missing:
        status = "Pending Locators"
        reason = f"{len(missing)} required {plat.upper()} locator target(s) are not covered by approved platform mappings."
    elif no_supported_recipe:
        status = "Pending Automation Recipe"
        reason = "Approved test objectives are missing executable Appium actions/assertions; this is not a Manual Only determination."
    else:
        status = "Automatable"
        reason = "All required objective and actionable navigation locators are approved for this platform."
    return finish({
        "platform": plat, "status": status, "eligible": status == "Automatable", "reason": reason,
        "required_locator_count": available + len(missing),
        "available_locator_count": available, "missing_locator_targets": missing,
        "informational_locator_gaps": informational_gaps[:50],
        "navigation_status": nav_validation.get("status"),
        "navigation_blockers": list(nav_validation.get("missing") or []) + list(nav_validation.get("blocking_gaps") or []),
    })


def _is_genuinely_hardware_only(case: TestCase, screen: Screen | None) -> bool:
    mod = (case.module or "").strip().lower()
    if mod in _NON_HARDWARE_MODULES:
        return False
    sname = ((screen.name if screen else "") or "").lower()
    if any(tok in sname for tok in ("splash", "onboarding", "sign up", "log in", "login", "forgot password", "privacy policy")):
        return False
    text = f"{case.title or ''} {case.steps or ''}"
    if any(h in mod for h in _TRUE_HARDWARE_MODULE_HINTS) and _TRUE_HARDWARE_STEP_RE.search(text):
        return True
    return False


def classify_case_eligibility(
    db: Session,
    case: TestCase,
    *,
    screen: Screen | None = None,
    screen_loc_count: int = 0,
    script: GeneratedScript | None = None,
    platform: str = "android",
) -> dict[str, Any]:
    """Return authoritative capability, readiness, and clickable blocker diagnostics."""
    scr = screen or (db.get(Screen, case.screen_id) if case.screen_id else None)
    text = f"{case.title or ''} {case.steps or ''} {case.expected_result or ''}".lower()

    # 1. Automation capability (locator readiness is evaluated separately per platform).
    platform_locator_status = evaluate_platform_locator_eligibility(db, case, platform=platform, screen=scr)
    if platform_locator_status["status"] == "Not Applicable":
        return {
            "case_id": case.case_id,
            "approval_status": case.approval_status or "draft",
            "automation_capability": "Not Applicable",
            "capability_reason": platform_locator_status.get("reason"),
            "execution_readiness": "Not Applicable",
            "execution_eligible": False,
            "screen_code": scr.screen_code if scr else None,
            "screen_name": scr.name if scr else None,
            "screen_locator_count": screen_loc_count,
            "has_script": script is not None,
            "script_syntax_valid": bool(script.syntax_valid) if script else None,
            "reason": platform_locator_status.get("reason"),
            "blocker_reasons": [],
            "affected_step": None,
            "missing_dependency": None,
            "source_ref": None,
            "recommended_resolution": None,
            "platform_automation": {platform: platform_locator_status},
        }
    qa_blocked = platform_locator_status["status"] == "Blocked by QA"
    if qa_blocked:
        capability = "Partially Automatable"
        cap_reason = platform_locator_status.get("reason") or "Approved QA clarification is required before execution."
    elif _is_genuinely_hardware_only(case, scr):
        capability = "Manual-only"
        cap_reason = "Requires physical printer hardware or external Bluetooth/print fixture not automatable via Appium alone."
    elif platform_locator_status["status"] == "Manual Only":
        capability = "Manual-only"
        cap_reason = platform_locator_status.get("reason") or "The case is explicitly classified for manual execution."
    elif platform_locator_status["status"] == "Pending Automation Recipe":
        capability = "Partially Automatable"
        cap_reason = platform_locator_status["reason"]
    elif "visual presentation" in (case.title or "").lower() and screen_loc_count == 0:
        capability = "Partially Automatable"
        cap_reason = (
            "Layout/typography aesthetic checks are visual, while element presence/text assertions are Appium-automatable "
            "once Figma Automation IDs are annotated."
        )
    elif platform_locator_status["status"] == "Pending Locators":
        capability = "Partially Automatable"
        cap_reason = platform_locator_status["reason"]
    else:
        capability = "Automatable"
        cap_reason = "All steps use Appium-supported mobile actions (launch, auto-transition, tap, swipe, text entry, visibility/state assertions)."

    # 2. Execution readiness (derived from actual script & design evidence)
    missing_dependency: str | None = None
    affected_step: str | None = None
    source_ref: str | None = None
    recommended_resolution: str | None = None
    blocker_reasons: list[str] = []

    if qa_blocked:
        readiness = "Blocked"
        missing_dependency = "Approved QA clarification(s): " + ", ".join(
            f"QA-{qid}" for qid in platform_locator_status.get("qa_blocking_ids", [])
        )
        recommended_resolution = "Resolve the cited behavior question; independent supported cases remain eligible."
        blocker_reasons = [cap_reason]
    elif capability == "Manual-only":
        readiness = "Blocked"
        missing_dependency = "Physical hardware / printer fixture"
        recommended_resolution = "Execute manually on physical printer fixture or keep excluded from Appium-only runs."
        blocker_reasons = [cap_reason]
    elif platform_locator_status["status"] == "Pending Locators":
        readiness = "Pending Locators"
        missing_dependency = f"{len(platform_locator_status.get('missing_locator_targets') or [])} approved {platform.upper()} locator target(s)"
        recommended_resolution = "Add or approve the exact platform locator mappings, then eligibility is reassessed automatically."
        blocker_reasons = [platform_locator_status["reason"]]
    elif platform_locator_status["status"] == "Pending Automation Recipe":
        readiness = "Blocked"
        missing_dependency = "Approved executable Appium actions and assertions"
        recommended_resolution = "Derive or approve a traceable Appium recipe from the case evidence; do not mark the case Manual Only solely because the recipe is absent."
        blocker_reasons = [platform_locator_status["reason"]]
    elif script is None:
        readiness = "Pending Script"
        missing_dependency = f"Generated {platform.upper()} Appium Python script"
        recommended_resolution = "Click Generate Scripts on the Scripts page (no physical device required)."
    else:
        st = compute_script_readiness(db, script)
        try:
            sem = json.loads(script.semantic_json or "{}")
        except Exception:
            sem = {}
        raw_blockers = list(sem.get("blocked_reasons") or []) if isinstance(sem, dict) else []

        if st == ScriptReadinessStatus.RUNTIME_VERIFIED:
            readiness = "Execution Ready"
        elif st == ScriptReadinessStatus.READY_FOR_EXECUTION:
            readiness = "Execution Ready"
        elif st == ScriptReadinessStatus.DESIGN_READY:
            readiness = "Design Ready"
        elif st == ScriptReadinessStatus.DRAFT:
            readiness = "Pending Runtime Validation"
        elif st == ScriptReadinessStatus.NOT_APPLICABLE:
            readiness = "Not Applicable (Platform Mismatch)"
            blocker_reasons = [
                f"PLATFORM_MISMATCH: Case is not applicable on {platform.upper()}."
            ]
            missing_dependency = None
            recommended_resolution = f"Execute on the applicable target platform (skipped automatically on {platform.upper()})."
        elif st == ScriptReadinessStatus.NO_AUTOMATED_UI_COVERAGE:
            readiness = "No Automated UI Coverage"
            blocker_reasons = raw_blockers or [
                "No automated UI verification coverage is available (0 applicable elements with valid Figma or approved developer-provided locators)."
            ]
            missing_dependency = "Figma Dev Mode Automation IDs (0 locator-supported UI elements)"
            affected_step = "Screen element verification"
            recommended_resolution = "Informational: Excluded from executable regression suites unless Figma Automation IDs are added."
        else:
            readiness = (
                "Pending Developer ID Implementation"
                if st == ScriptReadinessStatus.PENDING_DEVELOPER_ID
                else "Blocked"
            )
            blocker_reasons = raw_blockers or (
                [script.syntax_message] if not script.syntax_valid and script.syntax_message else []
            )
            if not blocker_reasons:
                if screen_loc_count == 0 and scr is not None:
                    blocker_reasons = [
                        f"Screen '{scr.name or scr.screen_code}' has 0 Automation IDs in Figma."
                    ]
                else:
                    blocker_reasons = ["Blocked by missing Figma Automation ID or unresolved navigation prerequisite."]
            first = blocker_reasons[0]
            if "no Figma anchor locator" in first or screen_loc_count == 0:
                missing_dependency = f"Figma Dev Mode Automation IDs on {scr.screen_code if scr else 'target screen'}"
                affected_step = "Screen load & element verification"
                source_ref = f"Figma node {scr.figma_node_id}" if scr else None
                recommended_resolution = (
                    "UX/Dev: Add 'Automation ID: <id>' Dev Mode annotations in Figma (or provide developer locator spec), then re-sync & regenerate script."
                )
            elif "has no Automation ID in Figma" in first:
                missing_dependency = first
                affected_step = "Navigation trigger step"
                source_ref = f"NAV-PATH-001 ({case.case_id})"
                recommended_resolution = (
                    "UX/Dev: Annotate the navigation trigger control in Figma with its Automation ID, then re-evaluate."
                )
            elif "hardware" in first.lower():
                missing_dependency = "Physical printer / hardware fixture"
                recommended_resolution = "Re-evaluate if screen does not require physical printer hardware."
            else:
                missing_dependency = first
                recommended_resolution = "Review QA Clarifications / Locators and click Re-evaluate."

    execution_eligible = (
        capability != "Manual-only"
        and (case.approval_status or "").lower() == "approved"
        and readiness in {"Design Ready", "Execution Ready", "Pending Runtime Validation"}
    )

    return {
        "case_id": case.case_id,
        "approval_status": case.approval_status or "draft",
        "automation_capability": capability,
        "capability_reason": cap_reason,
        "execution_readiness": readiness,
        "execution_eligible": execution_eligible,
        "screen_code": scr.screen_code if scr else None,
        "screen_name": scr.name if scr else None,
        "screen_locator_count": screen_loc_count,
        "has_script": script is not None,
        "script_syntax_valid": bool(script.syntax_valid) if script else None,
        "reason": blocker_reasons[0] if blocker_reasons else cap_reason,
        "blocker_reasons": blocker_reasons,
        "affected_step": affected_step,
        "missing_dependency": missing_dependency,
        "source_ref": source_ref,
        "recommended_resolution": recommended_resolution,
        "platform_automation": {platform: platform_locator_status},
    }


def recalculate_project_eligibility(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
) -> dict[str, Any]:
    """Recalculate automation_tag and clean stale false blockers across all project cases.

    Strictly preserves case_id, approval_status, approved_by, approved_at, steps,
    expected_result, and test_data.
    """
    db.info.pop("_platform_eligibility_locator_rows", None)
    db.info.pop("_platform_eligibility_nav_ctx", None)
    db.info.pop("_platform_eligibility_elements", None)
    db.info.pop("_platform_eligibility_locator_index", None)
    db.info.pop("_platform_eligibility_approved_locators", None)
    db.info.pop("_platform_eligibility_results", None)
    db.info.pop("_platform_eligibility_nav_results", None)
    db.info.pop("_platform_eligibility_seq_ctx", None)
    db.info.pop("_platform_eligibility_seq_results", None)
    db.info.pop("_figma_script_provenance_cache", None)
    cases = list(
        db.scalars(
            select(TestCase)
            .where(TestCase.project_id == project_id)
            .order_by(TestCase.sequence_index, TestCase.case_id)
        ).all()
    )
    screens = {
        s.id: s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
    }
    locator_rows_by_platform = {
        plat: list(db.scalars(select(Locator).where(Locator.project_id == project_id, Locator.platform == plat)).all())
        for plat in ("android", "ios")
    }
    locs_by_screen = {
        plat: Counter(l.screen_id for l in rows if l.screen_id is not None)
        for plat, rows in locator_rows_by_platform.items()
    }
    scripts = {
        (s.case_id, s.platform): s
        for s in db.scalars(
            select(GeneratedScript).where(
                GeneratedScript.project_id == project_id,
                GeneratedScript.platform.in_(("android", "ios")),
            )
        ).all()
    }

    before_tags = Counter((c.automation_tag or "Unset") for c in cases)
    original_updated_at = {c.id: c.updated_at for c in cases}
    updated_cases = 0
    cleared_false_hardware = 0
    cap_counts: Counter[str] = Counter()
    ready_counts: Counter[str] = Counter()
    per_platform_counts: dict[str, Counter[str]] = {"android": Counter(), "ios": Counter()}

    for c in cases:
        scr = screens.get(c.screen_id) if c.screen_id else None
        from app.services.universal_tc_rules import is_active_case
        if not is_active_case(c):
            for plat in ("android", "ios"):
                per_platform_counts[plat]["Historical"] += 1
            continue
        platform_infos: dict[str, dict[str, Any]] = {}
        for plat in ("android", "ios"):
            loc_cnt = locs_by_screen[plat].get(c.screen_id, 0) if c.screen_id else 0
            info = classify_case_eligibility(
                db, c, screen=scr, screen_loc_count=loc_cnt, script=scripts.get((c.case_id, plat)), platform=plat
            )
            platform_infos[plat] = info
            per_platform_counts[plat][info["platform_automation"][plat]["status"]] += 1
        applicable_infos = [
            (plat, info) for plat, info in platform_infos.items()
            if info["platform_automation"][plat]["status"] != "Not Applicable"
        ]
        if not applicable_infos:
            cap, desired_rd = "Not Applicable", "Not Applicable"
        elif _is_genuinely_hardware_only(c, scr):
            cap, desired_rd = "Manual-only", "Blocked"
        elif applicable_infos and all(i["platform_automation"][plat]["status"] == "Manual Only" for plat, i in applicable_infos):
            cap, desired_rd = "Manual-only", "Blocked"
        elif applicable_infos and all(i["platform_automation"][plat]["status"] == "Automatable" for plat, i in applicable_infos):
            cap = "Automatable"
            desired_rd = "Execution Ready" if all(i["execution_readiness"] in {"Execution Ready", "Design Ready"} for _, i in applicable_infos) else "Pending Script"
        else:
            pending_locator = any(
                info["platform_automation"][plat]["status"] == "Pending Locators"
                for plat, info in applicable_infos
            )
            pending_recipe = any(
                info["platform_automation"][plat]["status"] == "Pending Automation Recipe"
                for plat, info in applicable_infos
            )
            cap, desired_rd = (
                "Partially Automatable",
                "Pending Locators" if pending_locator else ("Pending Automation Recipe" if pending_recipe else "Pending Script"),
            )
        representative = platform_infos.get(platform, platform_infos["android"])
        cap_counts[cap] += 1
        ready_counts[desired_rd] += 1

        # Clear stale false hardware scope on non-hardware screens (e.g. Onboarding Step 1 marketing text)
        if cap != "Manual-only" and (c.scope or "").lower().startswith("requires physical printer"):
            c.scope = None
            cleared_false_hardware += 1
            updated_cases += 1

        # Update automation_tag to reflect true capability (never downgrading approval_status!)
        desired_tag = (
            "Manual Only" if cap == "Manual-only"
            else ("Not Applicable" if cap == "Not Applicable"
                  else ("Pending Locators" if desired_rd == "Pending Locators"
                        else ("Pending Automation Recipe" if desired_rd == "Pending Automation Recipe"
                              else ("Pending Locators" if cap == "Partially Automatable" else "Automatable"))))
        )
        if (c.automation_tag or "") != desired_tag:
            c.automation_tag = desired_tag
            updated_cases += 1

        # Scalar runtime readiness is deliberately preserved; per-platform eligibility is exposed separately.

    db.commit()
    # Eligibility metadata must not make an otherwise unchanged test objective look script-stale.
    for case_id, updated_at in original_updated_at.items():
        if updated_at is not None:
            db.execute(update(TestCase).where(TestCase.id == case_id).values(updated_at=updated_at))
    db.commit()
    after_tags = Counter((c.automation_tag or "Unset") for c in cases)
    return {
        "project_id": project_id,
        "platform": platform,
        "total_cases": len(cases),
        "approved_preserved": sum(1 for c in cases if (c.approval_status or "").lower() == "approved"),
        "updated_cases": updated_cases,
        "cleared_false_hardware_scopes": cleared_false_hardware,
        "before_tags": dict(before_tags),
        "after_tags": dict(after_tags),
        "by_capability": dict(cap_counts),
        "by_readiness": dict(ready_counts),
        "by_platform": {plat: dict(counts) for plat, counts in per_platform_counts.items()},
    }


def explain_case_eligibility(
    db: Session,
    project_id: int,
    case_id: str,
    *,
    platform: str = "android",
) -> dict[str, Any]:
    case = db.scalar(
        select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == case_id)
    )
    if case is None:
        raise ValueError(f"Test case {case_id} not found in project {project_id}")
    scr = db.get(Screen, case.screen_id) if case.screen_id else None
    loc_cnt = (
        len(
            db.scalars(
                select(Locator.id).where(
                    Locator.project_id == project_id,
                    Locator.screen_id == case.screen_id,
                    Locator.platform == platform,
                )
            ).all()
        )
        if case.screen_id
        else 0
    )
    sc = db.scalar(
        select(GeneratedScript).where(
            GeneratedScript.project_id == project_id,
            GeneratedScript.case_id == case_id,
            GeneratedScript.platform == platform,
        )
    )
    return classify_case_eligibility(
        db, case, screen=scr, screen_loc_count=loc_cnt, script=sc, platform=platform
    )
