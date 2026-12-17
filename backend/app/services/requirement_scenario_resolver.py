"""Evidence-backed functional scenario generation (TC-GEN-UNIV-002)."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    DfdNavigationEdge,
    DfdVersion,
    Element,
    KnowledgeRecord,
    Locator,
    QAClarification,
    RequirementMapping,
    Screen,
    TestCase,
)
from app.services.universal_tc_rules import (
    FEASIBILITY_AUTOMATABLE,
    FEASIBILITY_MANUAL,
    FEASIBILITY_PARTIAL,
    RULE_ID,
    is_active_case,
    SCENARIO_TYPES as ALL_SCENARIO_TYPES,
    EXCLUDED_SCENARIO_TYPES,
)
from app.services.portal_platform import screen_platform_scope
from app.services.universal_tc_rules import canonical_logical_form_key

SCENARIO_FAMILIES = tuple(t for t in ALL_SCENARIO_TYPES if t not in {
    "ui_verification", "positive", "negative", "field_validation", "transition",
})
EXCLUDED_SCENARIO_FAMILIES = EXCLUDED_SCENARIO_TYPES
GAP_QUESTION_PREFIX = "tc-gen-functional-coverage-gap:v1"

_ALIASES = {
    "business logic": "business_logic", "business-rule": "business_logic", "business rules": "business_logic",
    "boundary value": "boundary", "boundary value analysis": "boundary", "edge case": "edge",
    "state": "state_based", "state-based": "state_based", "multi-step flow": "multi_step",
    "error": "error_handling", "error handling": "error_handling", "permission handling": "permission",
    "app lifecycle": "lifecycle", "application lifecycle": "lifecycle", "session": "session_persistence",
    "session persistence": "session_persistence", "data persistence": "data_persistence",
    "connectivity": "network", "network handling": "network", "system integration": "integration",
    "device compatibility": "compatibility", "os compatibility": "compatibility",
}
_SUPPORTED_ACTIONS = {"tap", "input", "type", "enter", "fill", "toggle", "select", "back", "swipe"}
_SUPPORTED_ASSERTIONS = {
    "screen_visible", "no_unintended_navigation", "stays_on_screen", "no_crash_or_unexpected_nav",
    "validation_error_displayed", "boundary_rejected", "no_validation_error", "input_accepted",
    "boundary_accepted", "edge_behavior_verified", "visible", "visible_and_enabled", "text",
    "text_contains", "text_equals", "enabled", "editable", "not_visible", "input_state",
    "visible_and_disabled", "focused", "keyboard_visible", "password_masked",
}
SUPPORTED_ASSERTION_KINDS = frozenset(_SUPPORTED_ASSERTIONS)


def _loads(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return None


def _family(value: Any) -> str | None:
    raw = re.sub(r"[-\s]+", "_", str(value or "").strip().lower())
    raw = _ALIASES.get(str(value or "").strip().lower(), raw)
    return raw if raw in SCENARIO_FAMILIES else None


def _scenario_specs(raw: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """Read only the explicit, portable `scenario_cases` envelope; never infer outcomes from prose."""
    payload = _loads(raw)
    if not isinstance(payload, dict):
        return [], []
    specs: Any = payload.get("scenario_cases") or payload.get("functional_scenarios") or payload.get("test_scenarios")
    # A QA/KB evidence wrapper may carry a category and prose answer without being a
    # structured scenario. Do not turn that ordinary evidence into an incomplete-spec
    # clarification; interpret its prose and ask only when an explicit case is partial.
    explicit_case_fields = {"scenario_id", "title", "steps", "expected_results", "expected"}
    if specs is None and any(k in payload for k in ("scenario_type", "category")) and explicit_case_fields.intersection(payload):
        specs = [payload]
    if isinstance(specs, dict):
        specs = [specs]
    if not isinstance(specs, list):
        return [], [str(x) for x in payload.get("not_applicable", []) if str(x)]
    return [x for x in specs if isinstance(x, dict)], [str(x) for x in payload.get("not_applicable", []) if str(x)]


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        return [str(x).strip() for x in value if isinstance(x, (str, int, float)) and str(x).strip()]
    return []


def _source_ref(kind: str, value: Any) -> str:
    return f"{kind}:{str(value or 'unreferenced').strip()[:160]}"


def _active_enabled_state_conflict(db: Session, project_id: int, screen_id: int, spec: dict[str, Any]) -> tuple[str, str] | None:
    """Detect an existing active UI assertion that contradicts an interpreted disabled state."""
    outcome = " ".join(_strings(spec.get("expected_results")))
    if not re.search(r"\b(?:disabled|inactive)\b", outcome, re.I):
        return None
    subject = re.sub(r"\b(?:button|btn|remains|is|the|a|an)\b", " ", str(spec.get("subject") or ""), flags=re.I)
    subject = re.sub(r"\s+", " ", subject).strip().lower()
    compact_subject = re.sub(r"[^a-z0-9]", "", subject)
    terms = [x for x in re.findall(r"[a-z0-9]+", subject) if len(x) >= 4]
    source_context = " ".join([
        *[str(x) for x in (spec.get("source_quotes") or []) if x],
        *[str(x) for x in (spec.get("source_refs") or []) if x],
    ])
    for ref in spec.get("source_refs") or []:
        prefix = "qa_clarification:"
        if str(ref).startswith(prefix):
            qa_key = str(ref)[len(prefix):]
            qa = db.scalar(select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.question_key == qa_key,
                QAClarification.status == "approved",
            ))
            if qa:
                source_context += f" {qa.question or ''} {qa.answer or ''}"
    source_empty = bool(re.search(r"\b(empty|blank|left empty|without input|no input|not entered)\b", source_context, re.I))
    source_filled = bool(re.search(r"\b(all (?:required )?fields? (?:are )?filled|fields? (?:are )?filled|valid info|valid input|completed fields?)\b", source_context, re.I))
    for case in db.scalars(select(TestCase).where(TestCase.project_id == project_id, TestCase.screen_id == screen_id)).all():
        if not is_active_case(case):
            continue
        data = _loads(case.test_data)
        # Consolidated screen/UI coverage uses enabled as a control-interactability
        # check, not as a business-state assertion tied to the source condition.
        # Treating it as a conflicting business oracle created false QA blockers for
        # empty-state rules on filled/interactive Figma frames.
        case_type = (case.test_type or "").strip().casefold().replace("_", " ")
        if case_type in {"ui", "ui verification", "ui validation", "screen verification"}:
            continue
        case_data = data if isinstance(data, dict) else {}
        case_meta = case_data.get("metadata") if isinstance(case_data.get("metadata"), dict) else {}
        case_context = " ".join(str(value or "") for value in (
            case.title, case.scenario, case.expected_result, case.steps,
            case_data.get("objective"), case_meta.get("objective"),
        ))
        case_empty = bool(re.search(r"\b(empty|blank|left empty|without input|no input|not entered)\b", case_context, re.I))
        case_filled = bool(re.search(r"\b(all (?:required )?fields? (?:are )?filled|fields? (?:are )?filled|valid info|valid input|completed fields?)\b", case_context, re.I))
        if (source_empty and case_filled) or (source_filled and case_empty):
            continue
        assertions = data.get("assertions", []) if isinstance(data, dict) else []
        for assertion in assertions if isinstance(assertions, list) else []:
            if not isinstance(assertion, dict) or str(assertion.get("kind") or "").lower() != "visible_and_enabled":
                continue
            locator_key = str(assertion.get("locator_key") or assertion.get("automation_id") or "").lower()
            compact_key = re.sub(r"[^a-z0-9]", "", locator_key)
            unrelated_control = any(token in locator_key for token in ("toggle", "password", "back", "forgot", "close"))
            same_control = (bool(compact_subject and compact_subject in compact_key) or (terms and all(t in compact_key for t in terms))) and not unrelated_control
            if same_control:
                return case.case_id, str(assertion.get("locator_key") or assertion.get("automation_id") or "")
    return None


def _screen_code_base(value: str | None) -> str:
    return str(value or "").strip().split("__", 1)[0].strip()


def _scenario_applies_to_screen(spec: dict[str, Any], screen: Screen) -> bool:
    """Honor explicit source-screen scope inside a multi-screen evidence payload."""
    scope = spec.get("applicability") or spec.get("source_scope") or {}
    source_id = spec.get("source_screen_id")
    source_code = spec.get("source_screen_code")
    source_node = spec.get("source_figma_node_id")
    if isinstance(scope, dict):
        source_id = source_id if source_id is not None else scope.get("screen_id")
        source_code = source_code or scope.get("screen_code")
        source_node = source_node or scope.get("figma_node_id")
    if source_id is not None and str(source_id) != str(screen.id):
        return False
    if source_node and str(source_node) != str(screen.figma_node_id or ""):
        return False
    if source_code:
        return _screen_code_base(str(source_code)).casefold() == _screen_code_base(screen.screen_code).casefold()
    return True


def _active_destination_conflict(db: Session, project_id: int, screen: Screen, spec: dict[str, Any]) -> tuple[str, str] | None:
    target = _screen_code_base(spec.get("target_screen_code"))
    if not target or str(spec.get("scenario_type") or "") != "functional":
        return None
    current_form = canonical_logical_form_key(screen)
    action = str(spec.get("subject") or "").casefold()
    if not any(token in action for token in ("sign up", "sign-up", "log in", "login", "submit")):
        return None
    for case in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all():
        if not is_active_case(case) or str(case.test_type or "").casefold() not in {"positive", "functional"}:
            continue
        existing_screen = db.get(Screen, case.screen_id) if case.screen_id else None
        if existing_screen is None or canonical_logical_form_key(existing_screen) != current_form:
            continue
        data = _loads(case.test_data)
        # A form-screen destination is not a conflicting submission outcome by
        # itself. Cases such as a navigation journey that ends at ON_02C have no
        # submit action and must not block an independent, evidence-backed
        # successful-registration scenario to CR_01A.
        actions = data.get("actions") if isinstance(data, dict) else []
        has_submit_action = False
        for item in actions if isinstance(actions, list) else []:
            if not isinstance(item, dict):
                continue
            kind = re.sub(r"[^a-z]", "", str(item.get("kind") or "").casefold())
            action_text = " ".join(
                str(item.get(key) or "")
                for key in ("locator_key", "automation_id", "element_key", "label", "name", "text")
            )
            action_text = re.sub(r"[_-]+", " ", action_text)
            is_input_action = kind in {"input", "type", "fill", "enter", "sendkeys"} or bool(
                re.search(r"\b(?:input|textfield|text field|form field)\b", action_text, re.I)
            )
            is_non_submit_control = bool(
                re.search(r"\b(?:toggle|show|hide|visibility|mask|reveal|focus|keyboard)\b", action_text, re.I)
            )
            if kind in {"submit", "signup", "register", "login", "authenticate"} or (
                kind in {"tap", "click", "press"}
                and not is_input_action
                and not is_non_submit_control
                and (
                    re.search(r"\b(?:submit|register)\b", action_text, re.I)
                    or re.search(
                        r"\b(?:sign\s*up|signup|log\s*in|login)\b.*\b(?:button|btn|submit)\b",
                        action_text,
                        re.I,
                    )
                )
            ):
                has_submit_action = True
                break
        if not has_submit_action:
            continue
        expected_screens = data.get("expected_screens", []) if isinstance(data, dict) else []
        expected_bases = {_screen_code_base(x) for x in expected_screens if x} if isinstance(expected_screens, list) else set()
        if expected_bases and target not in expected_bases:
            return case.case_id, ", ".join(sorted(str(x) for x in expected_screens if x))
    return None


def _locator_recipe(
    db: Session, project_id: int, screen_id: int, platforms: list[str], raw: Any
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]] | None:
    recipe = raw if isinstance(raw, dict) else {}
    actions = recipe.get("actions") if isinstance(recipe.get("actions"), list) else []
    assertions = recipe.get("assertions") if isinstance(recipe.get("assertions"), list) else []
    if not assertions:
        return None
    locators = list(db.scalars(select(Locator).where(
        Locator.project_id == project_id,
        Locator.screen_id == screen_id,
        Locator.platform.in_(platforms),
    )).all()) if platforms else []
    approved: dict[tuple[str, str], Locator] = {}
    for loc in locators:
        source = (loc.source or "").strip().lower()
        status = (loc.verification_status or "").strip().lower()
        provenance = (loc.provenance_status or "").strip().lower()
        review = (loc.review_status or "").strip().lower()
        source_ok = (
            source in {"figma_extracted", "figma_extract", "developer_provided"}
            and provenance not in {"superseded_by_figma", "superseded_by_sheet", "rejected"}
        ) or (
            source == "device_captured"
            and status in {"device_captured_approved", "verified"}
            and provenance == "device_captured_approved"
        )
        if source_ok and status not in {"stale", "superseded", "duplicate", "rejected"} and review not in {"rejected", "superseded"}:
            if loc.element_key:
                approved.setdefault(((loc.platform or "").lower(), loc.element_key), loc)

    supported_platforms = sorted({platform for platform, _key in approved if platform in platforms})
    if not supported_platforms:
        return None
    used: set[str] = set()
    resolved_actions: list[dict[str, Any]] = []
    resolved_assertions: list[dict[str, Any]] = []
    for source, target, allowed in ((actions, resolved_actions, _SUPPORTED_ACTIONS), (assertions, resolved_assertions, _SUPPORTED_ASSERTIONS)):
        for item in source:
            if not isinstance(item, dict):
                return None
            kind = str(item.get("kind") or "").strip().lower()
            if kind not in allowed:
                return None
            locator_key = str(item.get("locator_key") or item.get("element_key") or "").strip()
            if locator_key:
                if any((platform, locator_key) not in approved for platform in supported_platforms):
                    return None
                used.add(locator_key)
                out = {k: v for k, v in item.items() if k not in {"element_key", "automation_id", "strategy", "value"}}
                out["locator_key"] = locator_key
                out["automation_id"] = approved[(supported_platforms[0], locator_key)].value
                target.append(out)
            elif kind not in {"back", "swipe", "screen_visible", "no_unintended_navigation", "stays_on_screen", "no_crash_or_unexpected_nav", "keyboard_visible"}:
                return None
            else:
                target.append(dict(item))
    return resolved_actions, resolved_assertions, sorted(used)


_SCREEN_CODE_RE = re.compile(r"\b(?P<code>[A-Z]{1,8}_\d{2,4}[A-Z]?(?:\.\d+)?)\b")
_STATE_SUBJECT_RE = re.compile(
    r"(?:then\s+)?(?P<subject>(?:the\s+)?(?:[A-Za-z][A-Za-z0-9'-]*\s+){0,4}(?:button|control))"
    r"(?:\s*\([^)]*\))?\s+(?:must\s+)?(?:stay|stays|remain|remains|is|become|becomes)\s+"
    r"(?:inactive|disabled|enabled)",
    re.I,
)
_DEST_AFTER_TAP_RE = re.compile(
    r"\b(?P<code>[A-Z]{1,8}_\d{2,4}[A-Z]?(?:\.\d+)?)\b[^\n.]{0,100}?"
    r"(?:is\s+)?(?:displayed|shown|reached|opened)\b[^\n.]{0,60}?"
    r"(?:after|upon|when)\s+(?:the\s+)?(?:user\s+)?(?:tap|tapping|press|pressing|submit|submitting)",
    re.I,
)
_TARGET_CODE_RE = re.compile(r"target_screen_code:\s*(?P<code>[A-Z0-9_.]+)", re.I)


def _derive_observable_state_recipe(
    db: Session,
    project_id: int,
    screen: Screen,
    platforms: list[str],
    spec: dict[str, Any],
) -> dict[str, Any] | None:
    """Build a minimal Appium oracle from explicit approved state/outcome evidence.

    Supports disabled/enabled button state, focus + native keyboard visibility,
    password masking toggles, and documented validation destinations after submit.
    Locators must resolve to exact approved platform IDs on the case screen; no
    fabricated selectors or keyboard locators.
    """
    source_text = " ".join(str(q) for q in (spec.get("source_quotes") or []) if q)
    expected_text = " ".join(_strings(spec.get("expected_results") or spec.get("expected")))
    title_text = str(spec.get("title") or "").strip()
    text = f"{source_text} {expected_text} {title_text}".strip()
    source_lower = source_text.casefold()
    text_lower = text.casefold()
    locators = list(db.scalars(select(Locator).where(
        Locator.project_id == project_id,
        Locator.screen_id == screen.id,
        Locator.platform.in_(platforms),
    )).all())
    allowed_sources = {"figma_extracted", "figma_extract", "developer_provided"}
    usable = [
        row for row in locators
        if (row.source or "").casefold() in allowed_sources
        and (row.verification_status or "").casefold() not in {"stale", "superseded", "duplicate", "rejected"}
        and (row.provenance_status or "").casefold() not in {"superseded_by_figma", "superseded_by_sheet", "rejected"}
        and (row.review_status or "").casefold() not in {"rejected", "superseded"}
        and (row.element_key or "").strip()
    ]

    if re.search(r"form field.{0,60}(?:focus|keyboard)|(?:focus|keyboard).{0,60}form field", source_lower):
        inputs = sorted({row.element_key: row for row in usable if re.search(r"(?:^|_)(?:input|field)(?:_|$)", (row.element_key or "").casefold())}.values(), key=lambda row: row.element_key)
        if inputs:
            key = inputs[0].element_key
            return {
                "actions": [{"kind": "tap", "locator_key": key}],
                "assertions": [
                    {"kind": "focused", "locator_key": key, "mandatory": True},
                    {"kind": "keyboard_visible", "mandatory": True},
                ],
                "locator_keys": [key],
            }

    if re.search(r"show/hide icon.{0,100}(?:toggle|displaying|censoring)|toggle.{0,100}password form field", source_lower):
        password = [row for row in usable if "password" in (row.element_key or "").casefold() and "input" in (row.element_key or "").casefold()]
        toggles = [row for row in usable if "password" in (row.element_key or "").casefold() and "toggle" in (row.element_key or "").casefold()]
        if len(password) == 1 and len(toggles) == 1:
            pkey, tkey = password[0].element_key, toggles[0].element_key
            return {
                "actions": [
                    {"kind": "type", "locator_key": pkey, "data": {"fixture_ref": "FIXTURE_VALID_PASSWORD"}},
                    {"kind": "tap", "locator_key": tkey},
                    {"kind": "tap", "locator_key": tkey},
                ],
                "assertions": [
                    {"kind": "password_masked", "locator_key": pkey, "expected": True, "mandatory": True},
                    {"kind": "password_masked", "locator_key": pkey, "expected": False, "mandatory": True},
                ],
                "locator_keys": [pkey, tkey],
            }

    # Documented validation / success destination after tapping submit.
    dest_match = _DEST_AFTER_TAP_RE.search(text) or _TARGET_CODE_RE.search(text)
    if dest_match and not re.search(r"\b(disabled|inactive)\b", text, re.I):
        dest_code = dest_match.group("code").strip()
        dest_row = db.scalar(select(Screen).where(
            Screen.project_id == project_id,
            Screen.screen_code == dest_code,
            Screen.removed_at.is_(None),
        ))
        if dest_row is None and "_" in dest_code:
            dest_row = db.scalar(select(Screen).where(
                Screen.project_id == project_id,
                Screen.screen_code.like(f"{dest_code}__%"),
                Screen.removed_at.is_(None),
            ))
        submit = [row for row in usable if re.search(r"(?:^|_)(?:btn_)?submit(?:_|$)|_btn_submit$", (row.element_key or "").casefold())]
        if len(submit) != 1:
            submit = [row for row in usable if "submit" in (row.element_key or "").casefold() and "btn" in (row.element_key or "").casefold()]
        inputs = [
            row for row in usable
            if re.search(r"(?:^|_)(?:input|field)(?:_|$)", (row.element_key or "").casefold())
        ]
        if dest_row is not None and len(submit) == 1 and inputs:
            actions: list[dict[str, Any]] = []
            keys: list[str] = []
            for row in sorted(inputs, key=lambda r: r.element_key or ""):
                lk = (row.element_key or "").casefold()
                entry: dict[str, Any] = {"kind": "type", "locator_key": row.element_key}
                if "password" in lk:
                    if re.search(r"invalid\s+(?:email\s*/\s*)?password|invalid credentials", text_lower):
                        entry["data"] = {"fixture_ref": "FIXTURE_INVALID_PASSWORD"}
                    else:
                        entry["data"] = {"fixture_ref": "FIXTURE_VALID_PASSWORD"}
                elif "email" in lk:
                    if re.search(r"already in use|already registered|already exists", text_lower):
                        entry["data"] = {"fixture_ref": "FIXTURE_EXISTING_EMAIL"}
                    elif re.search(r"invalid email|invalid credentials|invalid email / password", text_lower):
                        entry["data"] = {"fixture_ref": "FIXTURE_VALID_EMAIL"}
                    elif re.search(r"passes all checks|valid credentials|succeeds", text_lower):
                        entry["data"] = {"fixture_ref": "FIXTURE_SIGNUP_EMAIL"} if "signup" in lk or "sign up" in text_lower else {"fixture_ref": "FIXTURE_VALID_EMAIL"}
                    else:
                        entry["data"] = {"fixture_ref": "FIXTURE_VALID_EMAIL"}
                elif "name" in lk or "full_name" in lk:
                    entry["data"] = {"value": "QA Test User", "partition": "valid_alpha_text"}
                else:
                    continue
                actions.append(entry)
                keys.append(row.element_key)
            actions.append({"kind": "tap", "locator_key": submit[0].element_key})
            keys.append(submit[0].element_key)
            return {
                "actions": actions,
                "assertions": [{"kind": "screen_visible", "screen_code": dest_row.screen_code, "mandatory": True}],
                "locator_keys": list(dict.fromkeys(keys)),
            }

    state = "disabled" if re.search(r"\b(disabled|inactive)\b", text, re.I) else (
        "enabled" if re.search(r"\benabled\b", text, re.I) else ""
    )
    if not state:
        return None
    subject = str(spec.get("subject") or "").strip()
    if not subject:
        match = _STATE_SUBJECT_RE.search(text)
        subject = match.group("subject") if match else ""
    if not subject or not re.search(r"\b(button|control|toggle|switch)\b", subject, re.I):
        return None

    candidates: dict[str, Locator] = {}
    explicit_key = re.search(r"\(([A-Za-z][A-Za-z0-9_.:-]{2,})\)", text)
    subject_tokens = {t for t in re.findall(r"[a-z0-9]+", subject.casefold()) if t not in {"the", "button", "control"}}
    subject_compact = "".join(
        token for token in re.findall(r"[a-z0-9]+", subject.casefold()) if token not in {"the", "a", "an"}
    ).replace("button", "btn")
    for row in usable:
        source = (row.source or "").casefold()
        status = (row.verification_status or "").casefold()
        provenance = (row.provenance_status or "").casefold()
        review = (row.review_status or "").casefold()
        if source not in allowed_sources or status in {"stale", "superseded", "duplicate", "rejected"} or provenance in {"superseded_by_figma", "superseded_by_sheet", "rejected"} or review in {"rejected", "superseded"}:
            continue
        key = (row.element_key or "").strip()
        if not key:
            continue
        if explicit_key and key.casefold() == explicit_key.group(1).casefold():
            candidates[key] = row
            continue
        key_tokens = {t for t in re.findall(r"[a-z0-9]+", f"{key} {row.figma_element_name or ''}".casefold())}
        key_compact = "".join(re.findall(r"[a-z0-9]+", f"{key} {row.figma_element_name or ''}".casefold()))
        semantic_subject_match = bool(subject_compact and subject_compact in key_compact)
        if (semantic_subject_match or (subject_tokens and subject_tokens.intersection(key_tokens))) and any(t in key_tokens for t in ("submit", "send", "toggle", "button", "btn")):
            candidates[key] = row
    if not candidates and re.fullmatch(r"(?:the\s+)?button", subject, re.I):
        submit_only = {
            row.element_key: row for row in usable
            if row.element_key and "submit" in re.findall(r"[a-z0-9]+", row.element_key.casefold())
        }
        if len(submit_only) == 1:
            candidates = submit_only
    if len(candidates) > 1 and re.search(r"\b(button|submit)\b", subject, re.I):
        primary = {key: row for key, row in candidates.items() if "submit" in re.findall(r"[a-z0-9]+", key.casefold())}
        if len(primary) == 1:
            candidates = primary
    if explicit_key:
        candidates = {k: v for k, v in candidates.items() if k.casefold() == explicit_key.group(1).casefold()}
    if len(candidates) != 1:
        return None
    locator_key = next(iter(candidates))
    assertion_kind = "visible_and_disabled" if state == "disabled" else "visible_and_enabled"
    return {"actions": [], "assertions": [{"kind": assertion_kind, "locator_key": locator_key, "mandatory": True}], "locator_keys": [locator_key]}


def _evidence_sources(
    db: Session,
    project_id: int,
    screen: Screen,
    elements: list[Element],
    requirements: list[RequirementMapping],
    flows: list[Any],
) -> list[tuple[str, str, Any, str | None]]:
    out: list[tuple[str, str, Any, str | None]] = []
    if screen.project_id != project_id:
        return out
    elements = [el for el in elements if el.project_id == project_id and el.screen_id == screen.id]
    requirements = [req for req in requirements if req.project_id == project_id]
    flows = [flow for flow in flows if getattr(flow, "project_id", None) == project_id]
    for req in requirements:
        if (req.mapping_status or "").strip().lower() not in {"approved", "verified"}:
            continue
        ref = _source_ref("requirement", req.requirement_code)
        req_payload = _loads(req.rule_details)
        if not _scenario_specs(req_payload)[0]:
            req_payload = _loads(req.description)
        if not _scenario_specs(req_payload)[0] and _family(req.category) and any((req.title, req.description, req.rule_details)):
            req_payload = {"scenario_type": _family(req.category), "source_summary": req.title or req.description or req.rule_details}
        out.append(("approved_requirement", ref, req_payload, _family(req.category)))
    out.append(("figma", _source_ref("figma_screen_node", screen.figma_node_id), screen.design_notes, None))
    for el in elements:
        out.append(("figma", _source_ref("figma_element_node", el.figma_component_node), el.expected_copy, None))
    for flow in flows:
        if flow.from_screen_id != screen.id and flow.to_screen_id != screen.id:
            continue
        payload = _loads(flow.steps_json)
        flow_approved = isinstance(payload, dict) and (
            payload.get("approved") is True
            or str(payload.get("approval_status") or payload.get("status") or "").lower() in {"approved", "verified"}
        )
        if flow_approved:
            out.append(("approved_navigation_evidence", _source_ref("flow", flow.flow_key),
                {"flow_key": flow.flow_key, "steps": payload}, None))

    qa_rows = db.scalars(select(QAClarification).where(
        QAClarification.project_id == project_id,
        QAClarification.status == "approved",
        (QAClarification.screen_id == screen.id) | (QAClarification.screen_id.is_(None)),
    )).all()
    for row in qa_rows:
        meta = _loads(row.answer_meta_json)
        if isinstance(meta, dict) and meta.get("revalidation_required"):
            continue
        # Conflict clarifications reconcile an existing case/transition; they are not
        # standalone scenario specifications. Re-interpreting their answer as a new
        # scenario can duplicate the corrected flow (for example, turning a successful
        # destination answer into a second permission case on the source form). Keep an
        # explicitly structured scenario payload eligible for generation.
        has_structured_scenarios = isinstance(meta, dict) and any(
            key in meta for key in ("scenario_cases", "functional_scenarios", "test_scenarios")
        )
        if str(row.question_key or "").startswith("scenario-evidence-conflict:") and not has_structured_scenarios:
            continue
        payload = meta if isinstance(meta, dict) and any(k in meta for k in ("scenario_cases", "functional_scenarios", "test_scenarios")) else {
            "question": row.question, "answer": row.answer or _loads(row.answer_meta_json),
            "question_key": row.question_key, "category": row.category,
            "_qa_id": row.id, "_qa_screen_id": row.screen_id,
        }
        if isinstance(payload, dict) and _family(row.category) in {
            f for f in (_family(x) for x in payload.get("not_applicable", [])) if f
        }:
            continue
        if isinstance(row.answer, str) and row.answer.strip().lower() in {"n/a", "not applicable"}:
            continue
        if isinstance(payload, dict) and row.screen_id == screen.id:
            payload = {**payload, "_bound_screen_id": row.screen_id}
        out.append(("approved_qa", _source_ref("qa_clarification", row.question_key), payload, _family(row.category)))

    kb_rows = db.scalars(select(KnowledgeRecord).where(
        (KnowledgeRecord.project_id == project_id) | (KnowledgeRecord.project_id.is_(None)),
        KnowledgeRecord.approval_status.in_(("approved", "verified")),
    )).all()
    for row in kb_rows:
        seed_key = str(row.seed_key or "")
        if row.revalidation_status == "needs_revalidation":
            continue
        # Global KB rules are consumed by their policy services. Global application
        # behavior is not evidence for a project-specific scenario or AI prompt.
        if row.project_id is None:
            continue
        # Global engineering/portal rules govern generation mechanics, not app-specific functional specs.
        if row.project_id is None and (
            seed_key.startswith("kb:permanent-rule:")
            or str(row.category or "").lower() in {"policy", "portal_rule", "engineering_standard"}
        ):
            continue
        # QA answer mirrors in KB duplicate `approved_qa` already read directly from QAClarification.
        if seed_key.startswith(f"project:{project_id}:qa:"):
            continue
        applicable = _loads(row.applicability_json)
        if isinstance(applicable, dict) and isinstance(applicable.get("projects"), list) and not any(
            x in applicable["projects"] for x in (project_id, str(project_id))
        ):
            continue
        evidence_payload = _loads(row.evidence_json)
        if isinstance(evidence_payload, dict) and any(k in evidence_payload for k in ("scenario_cases", "functional_scenarios", "test_scenarios")):
            payload = {**evidence_payload, "_source_applicability": applicable} if isinstance(applicable, dict) else evidence_payload
        else:
            payload = {"title": row.title, "body": row.body, "summary": row.summary,
                "evidence_ref": row.evidence_ref, "evidence": evidence_payload,
                "_source_applicability": applicable if isinstance(applicable, dict) else {}}
        out.append(("approved_kb", _source_ref("knowledge", row.seed_key or row.title), payload, _family(row.category)))

    latest = db.scalar(select(DfdVersion).where(
        DfdVersion.project_id == project_id, DfdVersion.approval_status == "approved"
    ).order_by(DfdVersion.version_no.desc()))
    if latest:
        edges = db.scalars(select(DfdNavigationEdge).where(
            DfdNavigationEdge.project_id == project_id,
            DfdNavigationEdge.version_id == latest.id,
            DfdNavigationEdge.status == "approved",
            (DfdNavigationEdge.source_screen_id == screen.id) | (DfdNavigationEdge.target_screen_id == screen.id),
        )).all()
        for edge in edges:
            source_screen = db.get(Screen, edge.source_screen_id) if edge.source_screen_id else None
            target_screen = db.get(Screen, edge.target_screen_id) if edge.target_screen_id else None
            payload = {"source": edge.source_name, "target": edge.target_name, "action": edge.action,
                "condition": edge.condition, "outcome": edge.outcome, "label": edge.label,
                "edge_type": edge.edge_type, "details": _loads(edge.comparison_json),
                "source_screen_code": source_screen.screen_code if source_screen else None,
                "target_screen_code": target_screen.screen_code if target_screen else None}
            out.append(("approved_dfd", _source_ref("dfd_edge", edge.id), payload, _family(edge.edge_type)))
    return out


_EVIDENCE_STOP_WORDS = {
    "a", "about", "after", "all", "and", "are", "as", "at", "be", "before", "beyond",
    "by", "can", "does", "during", "each", "for", "from", "has", "have", "how", "if",
    "in", "input", "is", "it", "may", "must", "of", "on", "or", "outcome", "outcomes",
    "screen", "should", "specified", "state", "that", "the", "their", "then", "this", "to",
    "user", "what", "which", "with", "would", "defined", "approved", "evidence", "behavior",
    "behaviour", "actions", "action", "expected", "result", "results", "question", "answer",
    "test", "scenario", "path", "flow", "exact", "same", "different", "from", "not", "only",
    "where", "when", "whether", "while", "specified", "current", "supplied", "provided",
}


def _evidence_terms(value: str) -> set[str]:
    text = re.sub(r"\bsign[\s_-]+up\b", "signup", value, flags=re.I)
    text = re.sub(r"\blog[\s_-]+in\b", "login", text, flags=re.I)
    return {
        token for token in re.findall(r"[a-z][a-z0-9]{2,}", text.casefold())
        if token not in _EVIDENCE_STOP_WORDS
    }


def _source_applies_to_screen(
    *, raw: Any, reference: str, screen: Screen, elements: list[Element], project_screens: list[Screen]
) -> bool:
    """Keep unbound approved QA/KB evidence in AI context only when its scope matches.

    Explicit project screen codes/Figma nodes win. Otherwise use lexical overlap with the
    screen and its Figma element names/IDs. This prevents project-wide null-screen QA rows
    from being attached to every screen while still reusing genuinely cross-screen rules.
    """
    if not isinstance(raw, dict):
        raw = {"evidence": raw}
    scope = raw.get("applicability") or raw.get("scope") or raw.get("_source_applicability") or {}
    if isinstance(scope, dict):
        scoped_ids = scope.get("screen_ids") or ([scope["screen_id"]] if scope.get("screen_id") is not None else [])
        scoped_codes = scope.get("screen_codes") or ([scope["screen_code"]] if scope.get("screen_code") else [])
        scoped_nodes = (scope.get("figma_node_ids") or scope.get("screen_nodes")
            or ([scope["figma_node_id"]] if scope.get("figma_node_id") else []))
        if scoped_ids or scoped_codes or scoped_nodes:
            screen_codes = {str(screen.screen_code or "")}
            if _screen_code_base(screen.screen_code):
                screen_codes.add(_screen_code_base(screen.screen_code))
            return (
                screen.id in {int(x) for x in scoped_ids if str(x).isdigit()}
                or bool(screen_codes.intersection({str(x) for x in scoped_codes}))
                or screen.figma_node_id in {str(x) for x in scoped_nodes}
            )

    body = f"{reference} {json.dumps(raw, ensure_ascii=False, default=str)}"
    # Expand compact named ranges such as ON_04A-C before matching exact project codes.
    for match in re.finditer(r"\b([A-Z]{2,}[_-]?\d+)([A-Z])\s*[-–]\s*([A-Z])\b", body, re.I):
        prefix, first, last = match.groups()
        lo, hi = sorted((ord(first.upper()), ord(last.upper())))
        body += " " + " ".join(f"{prefix}{chr(ch)}" for ch in range(lo, hi + 1))
    cited_screens = set()
    for candidate in project_screens:
        code = str(candidate.screen_code or "").strip()
        node = str(candidate.figma_node_id or "").strip()
        if (code and re.search(rf"(?<![A-Za-z0-9]){re.escape(code)}(?![A-Za-z0-9])", body, re.I)) or (node and node in body):
            cited_screens.add(candidate.id)
    if cited_screens:
        return screen.id in cited_screens

    evidence_terms = _evidence_terms(body)
    screen_descriptor = " ".join([
        str(screen.screen_code or ""), str(screen.name or ""), str(screen.figma_node_id or ""),
        *(f"{el.element_key or ''} {el.name or ''} {el.expected_copy or ''}" for el in elements),
    ])
    return bool(evidence_terms.intersection(_evidence_terms(screen_descriptor)))


def _clarification_category(question: str) -> str:
    text = question.casefold()
    if re.search(r"automation\s*id|locator|resource\s*id", text):
        return "locator"
    if re.search(r"background|foreground|lock|interrupt|resume|lifecycle|splash timer", text):
        return "lifecycle"
    if re.search(r"permission|allow|deny", text):
        return "permission"
    if re.search(r"network|offline|internet|connectivity|service unavailable", text):
        return "network"
    if re.search(r"fail|failure|error|cancel|invalid|retry|recovery", text):
        return "error_handling"
    if re.search(r"swipe|navigate|navigation|destination|screen|onboarding|launch|transition|route", text):
        return "navigation"
    if re.search(r"boundary|limit|maximum|minimum|empty|edge case", text):
        return "business_logic"
    return "functional"


def _question_evidence_refs(question: str, sources: list[tuple[str, str, Any, str | None]], screen: Screen) -> list[str]:
    qterms = _evidence_terms(question)
    ranked: list[tuple[int, str]] = []
    for _kind, reference, raw, _family_name in sources:
        text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, default=str)
        score = len(qterms.intersection(_evidence_terms(text)))
        if score:
            ranked.append((score, reference))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    refs = [f"figma_screen_node:{screen.figma_node_id}"] if screen.figma_node_id else []
    for _, ref in ranked:
        if ref not in refs:
            refs.append(ref)
        if len(refs) >= 6:
            break
    return refs


def build_requirement_driven_non_input_candidates(
    *,
    db: Session,
    project_id: int,
    screen: Screen,
    elements: list[Element],
    requirements: list[RequirementMapping],
    flows: list[Any],
    module: str,
    target_screen: str,
    nav_lines: list[str],
    nav_struct: list[dict[str, Any]],
    has_nav: bool,
    nav_clarify: Any,
    blocked_reason: str | None,
    flow_id: str | None,
    flow_sequence: int | None,
    next_id_fn: Any,
    seen_scenario_ids: set[str] | None = None,
    scenario_definitions: dict[str, str] | None = None,
    clarifications: list[dict[str, Any]] | None = None,
    requested_families: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Generate independent cases from approved structured or interpretable evidence.

    Structured envelopes remain supported. Approved prose is converted by a deterministic
    interpreter or optional validated AI pass, retaining source refs and exact supporting quotes.
    """
    seen = seen_scenario_ids if seen_scenario_ids is not None else set()
    definitions = scenario_definitions if scenario_definitions is not None else {}
    clarifs = clarifications if clarifications is not None else []
    requested = set(requested_families or SCENARIO_FAMILIES)
    platform_scope = sorted(screen_platform_scope(screen))
    sources = _evidence_sources(db, project_id, screen, elements, requirements, flows)
    # Null-screen QA/KB records are shared only when their explicit scope or evidence
    # actually matches this screen. Do not scan every project's locator inventory per row.
    project_screens = list(db.scalars(select(Screen).where(
        Screen.project_id == project_id, Screen.removed_at.is_(None)
    )).all())
    scoped_sources = []
    for row in sources:
        kind, ref, raw, _default = row
        if kind in {"approved_qa", "approved_kb"}:
            if isinstance(raw, dict) and raw.get("_bound_screen_id") is not None:
                if int(raw["_bound_screen_id"]) != screen.id:
                    continue
            elif not _source_applies_to_screen(
                raw=raw, reference=ref, screen=screen, elements=elements, project_screens=project_screens
            ):
                continue
        if kind == "approved_dfd" and isinstance(raw, dict) and raw.get("source_screen_code") and raw["source_screen_code"] != screen.screen_code:
            continue
        scoped_sources.append(row)
    sources = scoped_sources
    from app.services.scenario_interpretation import derive_deterministic_scenarios, interpret_with_ai_if_needed

    interpreted = derive_deterministic_scenarios(
        sources, screen_platforms=screen_platform_scope(screen),
        screen_name=screen.name, screen_code=screen.screen_code,
    )
    ai_interpreted, ai_questions = interpret_with_ai_if_needed(db, project_id, sources, interpreted, screen.screen_code)
    interpreted.extend(ai_interpreted)
    for question in ai_questions:
        qhash = hashlib.sha256(f"{screen.id}|{question}".encode()).hexdigest()[:24]
        category = _clarification_category(question)
        clarifs.append({
            "question_key": f"scenario-evidence-qa:{qhash}", "screen_id": screen.id,
            "figma_node_id": screen.figma_node_id, "requirement_ref": "approved-evidence-interpretation",
            "category": category, "priority": "medium", "question": question,
            "reason": f"Approved evidence does not define the {category.replace('_', ' ')} behavior needed for a verifiable scenario.",
            "evidence": {"screen_code": screen.screen_code,
                "evidence_refs": _question_evidence_refs(question, sources, screen)},
        })
    approved_qa_keys = {
        str(row.question_key)
        for row in db.scalars(select(QAClarification).where(
            QAClarification.project_id == project_id,
            QAClarification.status.in_(("approved", "dismissed")),
        )).all()
        if row.question_key
    }
    for source_kind, source_ref, raw, _ in sources:
        if source_kind == "approved_qa":
            continue
        raw_text = json.dumps(raw, ensure_ascii=False, default=str) if not isinstance(raw, str) else raw
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", raw_text):
            if not re.search(r"fails? to go through|failure toast", sentence, re.I):
                continue
            process = "log-in" if re.search(r"log\s*in|login|sign\s*in", sentence, re.I) else "sign-up"
            qhash = hashlib.sha256(f"{screen.id}|{process}|failure-trigger-and-copy".encode()).hexdigest()[:24]
            qkey = f"scenario-evidence-qa:{qhash}"
            if qkey in approved_qa_keys:
                continue
            clarifs.append({
                "question_key": qkey, "screen_id": screen.id,
                "figma_node_id": screen.figma_node_id, "requirement_ref": source_ref,
                "category": "error_handling", "priority": "high",
                "question": (f"For the documented {process} failure state on {screen.screen_code}, what approved test condition or fixture should make the submission fail, and what should happen after the user retries? The current evidence defines the failure state but not its reproducible trigger or retry outcome."),
                "reason": "A failure outcome is documented, but its reproducible trigger and retry result are absent; these are required for a complete recovery test.",
                "evidence": {"source_ref": source_ref, "source_quote": sentence.strip(), "screen_code": screen.screen_code, "figma_node_id": screen.figma_node_id},
            })
    sources.extend(interpreted)
    out: list[dict[str, Any]] = []
    for source_kind, source_ref, raw, default_family in sources:
        specs, not_applicable = _scenario_specs(raw)
        if not specs:
            normalized_not_applicable = {f for f in (_family(x) for x in not_applicable) if f}
            if default_family and default_family in normalized_not_applicable:
                continue
            continue
        for spec in specs:
            if not _scenario_applies_to_screen(spec, screen):
                continue
            category = _family(spec.get("scenario_type") or spec.get("category") or default_family)
            if not category or category in EXCLUDED_SCENARIO_FAMILIES or category not in requested:
                continue
            missing = [name for name, value in (
                ("title", spec.get("title")), ("steps", _strings(spec.get("steps"))),
                ("expected_results", _strings(spec.get("expected_results") or spec.get("expected"))),
            ) if not value]
            if missing:
                clarifs.append(_incomplete_spec_clarification(screen, category, source_ref, missing))
                continue
            if spec.get("requires_prior_form_entry"):
                path_screen_ids = {int(screen.id)}
                for step in nav_struct if isinstance(nav_struct, list) else []:
                    if not isinstance(step, dict):
                        continue
                    for key in ("from_screen_id", "to_screen_id", "screen_id"):
                        value = step.get(key)
                        if value is not None and str(value).isdigit():
                            path_screen_ids.add(int(value))
                path_elements = db.scalars(
                    select(Element).where(
                        Element.project_id == project_id,
                        Element.screen_id.in_(sorted(path_screen_ids)),
                    )
                ).all()
                has_prior_editable_form = any(
                    str(element.type or "").strip().lower() in {"input", "text_input", "textfield", "form_field"}
                    for element in path_elements
                )
                if not has_prior_editable_form:
                    refs = spec.get("source_refs") if isinstance(spec.get("source_refs"), list) else [source_ref]
                    quotes = spec.get("source_quotes") if isinstance(spec.get("source_quotes"), list) else []
                    source_quote = str(quotes[0] if quotes else "").strip()
                    path_codes = []
                    for sid in sorted(path_screen_ids):
                        path_screen = db.get(Screen, sid)
                        if path_screen is not None and path_screen.screen_code:
                            path_codes.append(str(path_screen.screen_code))
                    clarification_hash = hashlib.sha256(
                        f"{project_id}|{screen.id}|{source_ref}|{','.join(path_codes)}".encode("utf-8")
                    ).hexdigest()[:24]
                    clarifs.append({
                        "question_key": f"scenario-prerequisite-route:{clarification_hash}",
                        "screen_id": screen.id,
                        "figma_node_id": screen.figma_node_id,
                        "requirement_ref": refs[0] if refs else source_ref,
                        "category": category,
                        "priority": "medium",
                        "question": (
                            f"Approved evidence says Back from {screen.screen_code} returns to "
                            f"{spec.get('return_screen_code') or 'the prior sign-up screen'} with previously entered fields. "
                            f"The approved launch path reaches {screen.screen_code} without first visiting an editable form "
                            f"({', '.join(path_codes)}). Which approved route opens this screen after fields are entered, "
                            "and which platform-specific return screen should be verified?"
                        ),
                        "reason": "The form-persistence outcome is documented, but the prerequisite form-to-policy navigation path is not approved.",
                        "evidence": {
                            "source_ref": refs[0] if refs else source_ref,
                            "source_quote": source_quote,
                            "confirmed_launch_path_screen_codes": path_codes,
                            "return_screen_code": spec.get("return_screen_code"),
                        },
                    })
                    continue
            if spec.get("generation_method") in {"deterministic_evidence_interpretation", "validated_ai_evidence_interpretation"}:
                conflict = _active_enabled_state_conflict(db, project_id, screen.id, spec)
                if conflict:
                    prior_case, locator_key = conflict
                    source_quotes = spec.get("source_quotes") if isinstance(spec.get("source_quotes"), list) else []
                    quote = source_quotes[0] if source_quotes else str(spec.get("objective") or spec.get("title") or "")
                    display_quote = re.sub(r"^(?:answer|a)\s*:\s*", "", quote, flags=re.I)
                    qhash = hashlib.sha256(f"{screen.id}|{prior_case}|{locator_key}|{quote}".encode()).hexdigest()[:24]
                    clarifs.append({
                        "question_key": f"scenario-evidence-conflict:{qhash}", "screen_id": screen.id,
                        "figma_node_id": screen.figma_node_id, "requirement_ref": source_ref,
                        "category": "business_logic", "priority": "high",
                        "question": (f"The approved evidence says '{display_quote}', but active case {prior_case} asserts locator '{locator_key}' is enabled on {screen.screen_code}. Which state is correct for this screen/state, and should the existing case or the new rule be revised?"),
                        "reason": "Conflicting approved evidence would make either generated expectation unreliable; generation is paused pending QA resolution.",
                        "evidence": {"source_ref": source_ref, "source_quote": quote, "conflicting_case_id": prior_case, "locator_key": locator_key, "screen_code": screen.screen_code},
                    })
                    continue
                destination_conflict = _active_destination_conflict(db, project_id, screen, spec)
                if destination_conflict:
                    prior_case, prior_targets = destination_conflict
                    source_quotes = spec.get("source_quotes") if isinstance(spec.get("source_quotes"), list) else []
                    quote = source_quotes[0] if source_quotes else str(spec.get("objective") or spec.get("title") or "")
                    qhash = hashlib.sha256(f"{screen.id}|{prior_case}|{spec.get('target_screen_code')}|{quote}".encode()).hexdigest()[:24]
                    dqkey = f"scenario-evidence-conflict:{qhash}"
                    if dqkey not in approved_qa_keys:
                        clarifs.append({
                            "question_key": dqkey, "screen_id": screen.id,
                            "figma_node_id": screen.figma_node_id, "requirement_ref": source_ref,
                            "category": "functional", "priority": "high",
                            "question": (f"Figma states: '{quote}'. Active case {prior_case} expects navigation to {prior_targets} after the same form operation. Which destination is correct for successful submission?"),
                            "reason": "Two active approved sources specify different successful destinations for the same logical form action.",
                            "evidence": {"source_ref": source_ref, "source_quote": quote, "conflicting_case_id": prior_case, "existing_expected_screens": prior_targets, "scenario_expected_screens": spec.get("target_screen_code")},
                        })
                        continue
            declared_platforms = spec.get("platforms") or spec.get("platform")
            if isinstance(declared_platforms, str):
                declared_platforms = [declared_platforms]
            if declared_platforms is not None:
                platforms = sorted({str(p).strip().lower() for p in declared_platforms if str(p).strip().lower() in {"android", "ios"}})
                if not platforms or not set(platforms).intersection(platform_scope):
                    continue
                if len(platform_scope) == 1:
                    platforms = platform_scope
                else:
                    platforms = sorted(set(platforms).intersection(platform_scope))
            else:
                platforms = platform_scope
            target_code = str(spec.get("target_screen_code") or "").strip()
            if target_code:
                target_row = db.scalar(select(Screen).where(Screen.project_id == project_id, Screen.screen_code == target_code))
                if target_row is None and "_" in target_code:
                    # Handle suffix variants such as CR_01A matching CR_01A__26:16263
                    target_row = db.scalar(select(Screen).where(
                        Screen.project_id == project_id,
                        Screen.screen_code.like(f"{target_code}__%"),
                        Screen.removed_at.is_(None),
                    ))
                if target_row is None:
                    clarifs.append(_incomplete_spec_clarification(screen, category, source_ref, [f"Figma/DFD screen mapping for {target_code}"]))
                    continue
                target_code = target_row.screen_code
                platforms = sorted(set(platforms).intersection(screen_platform_scope(target_row)))
                if not platforms:
                    continue
            platform_variant = platforms[0] if len(platforms) == 1 else "both"
            steps = _strings(spec.get("steps"))
            expected = _strings(spec.get("expected_results") or spec.get("expected"))
            title = str(spec.get("title") or "").strip()
            fingerprint_src = json.dumps({
                "screen": screen.id, "platform": platform_variant, "family": category,
                "title": re.sub(r"\s+", " ", title.lower()), "steps": steps, "expected": expected,
            }, sort_keys=True, ensure_ascii=False)
            fingerprint = hashlib.sha256(fingerprint_src.encode("utf-8")).hexdigest()[:24]
            scenario_id = str(spec.get("scenario_id") or f"scenario:{fingerprint}")
            definition_key = f"{screen.id}|{platform_variant}|{category}|{scenario_id}"
            prior = definitions.get(definition_key)
            if prior is not None and prior != fingerprint:
                conflict_key = hashlib.sha256(f"{screen.id}|{definition_key}|{source_ref}".encode()).hexdigest()[:24]
                quote = " | ".join(_strings(spec.get("expected_results") or spec.get("expected")))[:600]
                clarifs.append({
                    "question_key": f"scenario-evidence-conflict:{conflict_key}", "screen_id": screen.id,
                    "figma_node_id": screen.figma_node_id, "requirement_ref": source_ref,
                    "category": category, "priority": "high",
                    "question": (f"conflicting approved scenario evidence for '{scenario_id}' on {screen.screen_code}: source {source_ref} expects '{quote}'. Which approved action and expected outcome should govern this scenario?"),
                    "reason": "Conflicting approved scenario definitions cannot be reconciled without QA input.",
                    "evidence": {"source_ref": source_ref, "scenario_id": scenario_id, "conflicting_fingerprint": fingerprint, "screen_code": screen.screen_code},
                })
                continue
            definitions[definition_key] = fingerprint
            inventory_id = f"functional_scenario:{screen.id}:{platform_variant}:{fingerprint}"
            if inventory_id in seen:
                continue
            seen.add(inventory_id)

            requires_failure_fixture = bool(spec.get("requires_controlled_failure_fixture"))
            requires_manual_execution = bool(spec.get("requires_manual_execution"))
            required_fixtures = list(spec.get("required_fixtures") or [])
            raw_recipe = spec.get("automation_recipe")
            if not isinstance(raw_recipe, dict) and not requires_manual_execution:
                raw_recipe = _derive_observable_state_recipe(db, project_id, screen, platforms, spec)
            recipe = None if requires_manual_execution else _locator_recipe(db, project_id, screen.id, platforms, raw_recipe)
            actions, assertions, loc_keys = recipe if recipe else ([], [], [])
            assertion_kinds = {str(a.get("kind") or "").strip().lower() for a in assertions if isinstance(a, dict)}
            state_only = (
                assertion_kinds
                and assertion_kinds.issubset(
                    {"visible_and_disabled", "visible_and_enabled", "disabled", "enabled", "focused", "keyboard_visible"}
                )
                and not actions
            )
            if state_only:
                target_code = screen.screen_code
                expected = [
                    line
                    for line in expected
                    if not re.search(r"\bnavigat(?:e|es|ion)\b.{0,40}\bCR_\d", line, re.I)
                    and "permission popup" not in line.lower()
                ] or expected
            if requires_manual_execution:
                feasible = FEASIBILITY_MANUAL
                readiness = "draft|manual_only"
                fixture_blocked_reason = None
                automation_tag = "Manual Only"
            elif requires_failure_fixture:
                # A missing controlled fixture affects automation execution, not the
                # validity or generation of this evidence-backed manual test case.
                feasible = FEASIBILITY_PARTIAL if has_nav else FEASIBILITY_MANUAL
                readiness = "draft|pending_fixture" if has_nav else "draft|needs_nav_clarification"
                fixture_blocked_reason = None
                automation_tag = None
            else:
                feasible = FEASIBILITY_AUTOMATABLE if recipe and has_nav and not blocked_reason else FEASIBILITY_MANUAL
                readiness = "draft|locators_available" if feasible == FEASIBILITY_AUTOMATABLE else (
                    "draft|blocked_by_qa" if nav_clarify or not has_nav else "draft|manual_only"
                )
                fixture_blocked_reason = blocked_reason
                automation_tag = None
            test_type = str(spec.get("test_type_override") or ("Negative" if category in {"negative", "error_handling"} else (
                "Field Validation" if category in {"boundary", "edge"} else "Functional"
            )))
            source_refs = spec.get("source_refs") if isinstance(spec.get("source_refs"), list) else [source_ref]
            source_quotes = spec.get("source_quotes") if isinstance(spec.get("source_quotes"), list) else []
            def evidence_kind(ref: str) -> str:
                prefix = str(ref).split(":", 1)[0]
                return {"dfd_edge": "approved_dfd", "knowledge": "approved_kb", "qa_clarification": "approved_qa",
                    "figma_screen_node": "figma", "figma_element_node": "figma", "requirement": "approved_requirement",
                    "flow": "approved_navigation_evidence"}.get(prefix, source_kind)
            meta = {
                "rule": RULE_ID,
                "scenario_id": scenario_id,
                "scenario_fingerprint": fingerprint,
                "scenario_type": category,
                "category": category,
                "platform_variant": platform_variant,
                "generation_evidence": str(spec.get("generation_method") or "approved_source_spec"),
                "source_evidence": ({"kind": evidence_kind(source_refs[0]), "reference": source_refs[0], "quote": source_quotes[0] if source_quotes else None, "quotes": source_quotes}
                    if len(source_refs) == 1 else [{"kind": evidence_kind(ref), "reference": ref, "quote": source_quotes[i] if i < len(source_quotes) else None} for i, ref in enumerate(source_refs)]),
                "automation_feasibility": feasible,
                "manual_validity": "valid" if has_nav else "needs_clarification",
                "locator_availability": "available" if loc_keys else "missing",
                "runtime_readiness": (
                    "pending_fixture"
                    if requires_failure_fixture
                    else ("pending_runtime_verification" if feasible == FEASIBILITY_AUTOMATABLE else "not_automatable_without_recipe")
                ),
                "objective": str(spec.get("objective") or title),
                "automation_recipe_available": bool(recipe),
                **({"manual_execution_required": True, "manual_execution_reason": str(spec.get("manual_execution_reason") or "Approved evidence requires a manual third-party interaction.")} if requires_manual_execution else {}),
                **({"requires_controlled_failure_fixture": True, "required_fixtures": required_fixtures} if requires_failure_fixture else {}),
                **({"required_navigation_screen_ids_by_platform": spec.get("required_navigation_screen_ids_by_platform")} if isinstance(spec.get("required_navigation_screen_ids_by_platform"), dict) else {}),
            }
            if fixture_blocked_reason:
                meta["hardware_dependency"] = fixture_blocked_reason
            out.append({
                "case_id": next_id_fn(), "category": category, "scenario_type": category,
                "inventory_item_id": inventory_id, "inventory_item_ids": [inventory_id],
                "module": module, "flow_id": flow_id, "flow_sequence": flow_sequence,
                "target_screen": target_screen, "screen_id": screen.id, "screen_code": screen.screen_code,
                "title": title, "objective": str(spec.get("objective") or title),
                "preconditions": str(spec.get("preconditions") or "No additional precondition beyond the confirmed navigation path."),
                "navigation_steps": nav_lines, "navigation_steps_structured": nav_struct,
                "execution_steps": steps, "expected_results": expected,
                "final_expected_outcome": expected[-1], "expected_screens": [target_code or screen.screen_code],
                "actions": actions, "assertions": assertions, "required_locator_keys": loc_keys,
                "locator_refs": [{"element_key": k, "platform": p, "source": "approved_locator"} for k in loc_keys for p in platforms],
                "android": "android" in platforms, "ios": "ios" in platforms,
                "automation_readiness": readiness, "blocked_reason": fixture_blocked_reason,
                "clarification_required": nav_clarify if not has_nav else None,
                "test_type": test_type, "priority": str(spec.get("priority") or "Medium"),
                "automation_feasible": feasible, "automation_tag_override": automation_tag, "case_specific_test_data": spec.get("test_data") or {},
                "metadata": meta, "source_trace": f"generated:functional_scenario|rule={RULE_ID}|{'|'.join(source_refs)}|{scenario_id}",
                "element_count": len(loc_keys), "decorative_skipped": 0,
            })
    return out


def _incomplete_spec_clarification(screen: Screen, family: str, source_ref: str, missing: list[str]) -> dict[str, Any]:
    key_seed = f"{screen.project_id}|{screen.id}|{family}|{source_ref}|{','.join(sorted(missing))}"
    key = hashlib.sha256(key_seed.encode("utf-8")).hexdigest()[:24]
    return {
        "question_key": f"tc-gen-scenario-spec:{key}", "screen_id": screen.id,
        "figma_node_id": screen.figma_node_id, "requirement_ref": source_ref,
        "category": family, "priority": "high",
        "question": f"The approved {family.replace('_', ' ')} evidence for '{screen.name or screen.screen_code}' lacks {', '.join(missing)}. Please provide the missing approved scenario details or confirm this behavior is not applicable.",
        "reason": "Generation requires explicit source-backed actions and expected outcomes; no behavior was inferred.",
        "evidence": {"rule": RULE_ID, "source_ref": source_ref, "missing_fields": missing, "screen_id": screen.id},
    }


def reconcile_evidence_backed_state_recipes(
    db: Session, project_id: int, *, case_ids: list[str] | None = None
) -> dict[str, Any]:
    """Attach minimal approved-locator recipes to existing interpreted state cases.

    This only handles explicit enabled/disabled button rules. It never changes case
    wording, approval, navigation, source trace, or expected behavior.
    """
    from app.services.universal_tc_rules import is_active_case

    query = select(TestCase).where(TestCase.project_id == project_id)
    if case_ids:
        query = query.where(TestCase.case_id.in_(case_ids))
    changed: list[str] = []
    cases = list(db.scalars(query).all())
    for case in cases:
        if not is_active_case(case) or not case.screen_id:
            continue
        data = _loads(case.test_data) or {}
        if not isinstance(data, dict) or data.get("actions") or data.get("assertions"):
            continue
        meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        if meta.get("generation_evidence") != "deterministic_evidence_interpretation":
            continue
        screen = db.get(Screen, case.screen_id)
        if screen is None:
            continue
        ev = meta.get("source_evidence")
        ev_rows = ev if isinstance(ev, list) else ([ev] if isinstance(ev, dict) else [])
        quotes = [str(row.get("quote") or "") for row in ev_rows if isinstance(row, dict) and row.get("quote")]
        for extra in (case.title, case.expected_result, meta.get("objective")):
            if extra and str(extra).strip() and str(extra) not in quotes:
                quotes.append(str(extra).strip())
        if not quotes:
            continue
        platforms = sorted(screen_platform_scope(screen))
        # Prefer platform-applicable recipe scope; android-only locators must not require iOS rows.
        recipe_platforms = platforms or ["android"]
        recipe_spec = {
            "source_quotes": quotes,
            "expected_results": _strings(data.get("expected_results")) or [case.expected_result or ""],
            "subject": meta.get("subject") or "",
            "title": case.title or "",
        }
        recipe = _derive_observable_state_recipe(db, project_id, screen, recipe_platforms, recipe_spec)
        if not recipe:
            # Retry per platform so android-only approved locators still unlock android recipes.
            for plat in recipe_platforms:
                recipe = _derive_observable_state_recipe(db, project_id, screen, [plat], recipe_spec)
                if recipe:
                    recipe_platforms = [plat]
                    break
        if not recipe:
            continue
        resolved = _locator_recipe(db, project_id, screen.id, recipe_platforms, recipe)
        if not resolved:
            continue
        actions, assertions, keys = resolved
        data["actions"] = actions
        data["assertions"] = assertions
        data["required_locator_keys"] = keys
        data["automation_feasible"] = FEASIBILITY_AUTOMATABLE
        data["locator_refs"] = [
            {"element_key": key, "platform": row.platform, "value": row.value, "source": row.source}
            for key in keys
            for row in db.scalars(select(Locator).where(
                Locator.project_id == project_id, Locator.screen_id == screen.id,
                Locator.platform.in_(recipe_platforms), Locator.element_key == key,
            )).all()
            if (row.source or "").lower() in {"figma_extracted", "figma_extract", "developer_provided"}
        ]
        meta["automation_feasibility"] = FEASIBILITY_AUTOMATABLE
        meta["automation_recipe_available"] = True
        meta["automation_recipe_source"] = "deterministic_approved_evidence_and_locator"
        meta["required_locator_keys"] = keys
        data["metadata"] = meta
        case.test_data = json.dumps(data, ensure_ascii=False)
        changed.append(case.case_id)
    if changed:
        db.flush()
    return {"updated": len(changed), "case_ids": changed}


def build_scenario_coverage_clarification(
    db: Session, project_id: int, additional_families: set[str] | None = None,
    requested_families: set[str] | None = None,
) -> dict[str, Any] | None:
    """Ask QA once for approved coverage requirements or explicit N/A by family."""
    covered = set(additional_families or set())
    rows = db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all()
    for row in rows:
        if not is_active_case(row):
            continue
        payload = _loads(row.test_data)
        meta = payload.get("metadata") if isinstance(payload, dict) else {}
        scenario_type = _family(meta.get("scenario_type") if isinstance(meta, dict) else None)
        if scenario_type:
            covered.add(scenario_type)
    qa_rows = db.scalars(select(QAClarification).where(
        QAClarification.project_id == project_id,
        QAClarification.question_key.like(f"{GAP_QUESTION_PREFIX}%"),
        QAClarification.status == "approved",
    )).all()
    for row in qa_rows:
        payload = _loads(row.answer) or _loads(row.answer_meta_json) or {}
        if isinstance(payload, dict):
            covered.update(f for f in (_family(x) for x in payload.get("not_applicable", [])) if f)
            specs, _ = _scenario_specs(payload)
            covered.update(f for f in (_family(s.get("scenario_type") or s.get("category")) for s in specs) if f)
    scope = set(requested_families or SCENARIO_FAMILIES)
    missing = sorted(scope - covered)
    if not missing:
        return None
    return {
        "question_key": f"{GAP_QUESTION_PREFIX}:{hashlib.sha256(','.join(missing).encode()).hexdigest()[:12]}",
        "screen_id": None, "figma_node_id": None, "requirement_ref": RULE_ID,
        "category": "business_logic", "priority": "medium",
        "question": (
            "For each uncovered functional scenario family, provide an approved requirement/DFD/KB reference and a "
            "structured scenario, or explicitly mark it not applicable: " + ", ".join(missing) + ". "
            "Use JSON answer format {\"scenario_cases\":[{\"scenario_id\":\"stable-id\",\"scenario_type\":\"...\","
            "\"title\":\"...\",\"preconditions\":\"...\",\"steps\":[\"...\"],\"expected_results\":[\"...\"],"
            "\"platforms\":[\"android\"],\"test_data\":{}}],\"not_applicable\":[\"...\"]}."
        ),
        "reason": "Coverage gaps are not filled with invented business rules, outcomes, boundaries, or platform assumptions.",
        "evidence": {"rule": RULE_ID, "missing_scenario_types": missing, "project_id": project_id},
    }


def persist_scenario_clarifications(db: Session, project_id: int, items: list[dict[str, Any]]) -> int:
    """Persist deterministic, project-scoped QA gaps idempotently after a committed generation request."""
    from datetime import datetime, timezone

    from app.services.dashboard_cache import invalidate_dashboard_cache

    from app.services.qa_clarifications import compute_clarification_impact

    created = 0
    for item in items:
        key = str(item.get("question_key") or "").strip()
        if not key or db.scalar(select(QAClarification.id).where(
            QAClarification.project_id == project_id, QAClarification.question_key == key
        )):
            continue
        now = datetime.now(timezone.utc).isoformat()
        ev = item.get("evidence") or {}
        impacted = compute_clarification_impact(
            db, project_id, screen_id=item.get("screen_id"), question_key=key, evidence=ev
        )
        row = QAClarification(
            project_id=project_id, question_key=key, module=None, screen_id=item.get("screen_id"),
            figma_node_id=item.get("figma_node_id"), requirement_ref=item.get("requirement_ref"),
            category=str(item.get("category") or "business_logic"), question=str(item.get("question") or ""),
            reason=str(item.get("reason") or ""), evidence_json=json.dumps(ev, ensure_ascii=False),
            options_json="[]", priority=str(item.get("priority") or "medium"), status="open",
            impacted_json=json.dumps(impacted, ensure_ascii=False),
            history_json=json.dumps([{"ts": now, "action": "created", "actor": "test_generator", "detail": RULE_ID}], ensure_ascii=False),
        )
        db.add(row)
        created += 1
    if created:
        db.commit()
        invalidate_dashboard_cache(project_id)
    return created
