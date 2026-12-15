"""TC-GEN-UNIV-001 — Single Authoritative Universal Test Case Generation Rules.

Applies permanently to ALL existing and future projects (zero AI, deterministic first).
No application-specific assumptions, no arbitrary total test case limits, no generic
combined "Additional coverage" bundles, and no reduction of functional coverage.
"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Element, Locator, NavFlow, RequirementMapping, Screen, TestCase

RULE_ID = "TC-GEN-UNIV-001"
RULE_KEY = "kb:permanent-rule:universal-test-case-generation-standard"

# Canonical case labels remain stable; scenario_type carries the independent risk family.
APPROVED_TEST_TYPES: tuple[str, ...] = (
    "UI Verification",
    "Positive",
    "Negative",
    "Field Validation",
    "Transition",
    "Functional",
)

SCENARIO_TYPES: tuple[str, ...] = (
    "ui_verification",
    "positive",
    "negative",
    "field_validation",
    "transition",
    "functional",
    "business_logic",
    "boundary",
    "edge",
    "state_based",
    "multi_step",
    "error_handling",
    "recovery",
    "permission",
    "lifecycle",
    "interruption",
    "session_persistence",
    "data_persistence",
    "network",
    "integration",
    "compatibility",
    "hardware",
)

DISALLOWED_LEGACY_TEST_TYPES: frozenset[str] = frozenset(
    {
        "additional",
        "accessibility",
        "performance",
        "security",
        "usability",
    }
)

EXCLUDED_SCENARIO_TYPES: frozenset[str] = frozenset({"accessibility", "performance", "security", "usability"})

# Public automation feasibility labels (Section 4)
FEASIBILITY_AUTOMATABLE = "Automatable"
FEASIBILITY_PARTIAL = "Partially Automatable"
FEASIBILITY_MANUAL = "Manual Only"

# Decorative / non-semantic Figma node types excluded with justification (Section 2)
DECORATIVE_NODE_TYPES = frozenset(
    {
        "vector",
        "rectangle",
        "ellipse",
        "line",
        "shape",
        "container",
        "frame",
        "group",
        "other",
        "page_indicator",
    }
)

_STATUS_BAR_RE = re.compile(
    r"^(9:41|12:00|status\s*bar|battery|cellular|signal|wifi\s*icon|time|carrier|notch|home\s*indicator|dynamic\s*island)$",
    re.IGNORECASE,
)
_SYSTEM_OS_RE = re.compile(
    r"\b(keyboard|emoji|dictation|spacebar|backspace|shift\s*key|return\s*key|system\s*ui|navigation\s*bar|gesture\s*bar)\b",
    re.IGNORECASE,
)
_DECORATIVE_NAME_RE = re.compile(
    r"\b(background|bg|divider|spacer|separator|ornament|decoration|gradient|blur|shadow|backdrop|overlay\s*bg)\b",
    re.IGNORECASE,
)
_PLATFORM_IOS_RE = re.compile(r"\(\s*ios\s*\)|\bios\b", re.IGNORECASE)
_PLATFORM_ANDROID_RE = re.compile(r"\(\s*android\s*\)|\bandroid\b", re.IGNORECASE)
_HARDWARE_SCREEN_RE = re.compile(
    r"\b(printer\s+setup|pair(?:ing)?\s+(?:a\s+)?printer|firmware|bluetooth\s*pair|camera\s+capture|biometric|nfc)\b",
    re.IGNORECASE,
)
_LEGACY_COMBINED_TITLE_RE = re.compile(r"^additional\s+coverage\s+on\s+", re.IGNORECASE)
_LEGACY_MANUAL_RE = re.compile(r"\bmanual\b", re.IGNORECASE)
_GAP_COVERAGE_TITLE_RE = re.compile(r"\s*[—\-]\s*gap\s+coverage\s*\(", re.IGNORECASE)
_GENERIC_PLACEHOLDER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\benter\s+valid\s+value\s+into\b", re.IGNORECASE),
    re.compile(r"\bhandles\s+empty/invalid\s+validation\s+cleanly\b", re.IGNORECASE),
    re.compile(r"\band\s+verify\s+expected\s+response\b", re.IGNORECASE),
    re.compile(r"\btoggles\s+enabled/selected\s+state\s+accurately\b", re.IGNORECASE),
    re.compile(r"\btriggers\s+the\s+documented\s+response\b", re.IGNORECASE),
    re.compile(r"\bverify\s+documented\s+control\b", re.IGNORECASE),
    re.compile(r"\bblock\s+.*confirm\s+individual\s+actions\b", re.IGNORECASE),
)
_RAW_WRAPPER_NAMES = frozenset(
    {
        "form field",
        "text field",
        "textfield",
        "input field",
        "input",
        "frame",
        "group",
        "container",
        "rectangle",
        "component",
        "instance",
        "layer",
        "view",
        "box",
        "item",
        "element",
        "row",
        "card",
        "button",
        "icon",
        "label",
        "text",
        "image",
    }
)


def humanize_locator_id(locator_id: str | None) -> str | None:
    """Turn a structured Automation ID into a readable control label universally.

    Examples:
      auth_signup_input_full_name -> "Full Name"
      auth_signup_btn_submit      -> "Submit"
      onboarding_toggle_sound     -> "Sound"
      checkout.button.placeOrder  -> "Place Order"
    """
    raw = (locator_id or "").strip()
    if not raw:
        return None
    # Split on underscores, dots, slashes, dashes, and camelCase boundaries
    toks = re.split(r"[._/\-\s]+", raw)
    expanded: list[str] = []
    for t in toks:
        parts = re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[0-9]+", t)
        expanded.extend(p.lower() for p in (parts or [t]))
    # Strip leading module/type prefixes common in universal mobile IDs
    marker_idx = -1
    type_markers = {"input", "btn", "button", "link", "toggle", "switch", "checkbox", "tab", "dropdown", "select", "field", "txt", "lbl"}
    for i, tok in enumerate(expanded):
        if tok in type_markers:
            marker_idx = i
    if marker_idx >= 0 and marker_idx < len(expanded) - 1:
        core = expanded[marker_idx + 1 :]
    else:
        core = [t for t in expanded if t not in {"auth", "ui", "screen", "view", "id"}]
    if not core:
        core = expanded
    return " ".join(w.capitalize() for w in core if w)


def resolve_semantic_control_label(
    el: Element,
    locator_value: str | None = None,
) -> tuple[str, bool]:
    """Resolve a human-meaningful control label and whether it is specific (not generic).

    Priority:
      1. Authoritative Automation ID / locator_value (humanized)
      2. Non-generic el.name
      3. Non-generic el.expected_copy
      4. el.element_key (humanized)
    Returns (label, is_generic_raw_layer).
    """
    if locator_value:
        hum = humanize_locator_id(locator_value)
        if hum and hum.lower() not in _RAW_WRAPPER_NAMES:
            return hum, False
    raw_name = (el.name or "").strip()
    if raw_name and raw_name.lower() not in _RAW_WRAPPER_NAMES:
        return raw_name, False
    copy = (el.expected_copy or "").strip()
    if copy and len(copy) <= 60 and copy.lower() not in _RAW_WRAPPER_NAMES:
        return copy, False
    ekey = (el.element_key or "").strip()
    if ekey:
        hum_k = humanize_locator_id(ekey)
        if hum_k and hum_k.lower() not in _RAW_WRAPPER_NAMES:
            return hum_k, False
    return raw_name or ekey or f"element_{el.id}", True


def detect_generic_placeholder(tc_or_dict: TestCase | dict[str, Any]) -> str | None:
    """Return reason string if case contains generic placeholder text or gap-coverage suffix."""
    if isinstance(tc_or_dict, TestCase):
        title = (tc_or_dict.title or "").strip()
        blob = f"{title}\n{tc_or_dict.steps or ''}\n{tc_or_dict.expected_result or ''}"
    else:
        title = str(tc_or_dict.get("title") or "").strip()
        steps = " ".join(str(x) for x in (tc_or_dict.get("execution_steps") or []))
        exp = " ".join(str(x) for x in (tc_or_dict.get("expected_results") or []))
        blob = f"{title}\n{steps}\n{exp}"
    if _GAP_COVERAGE_TITLE_RE.search(title):
        return "duplicate_gap_coverage_suffix"
    for pat in _GENERIC_PLACEHOLDER_PATTERNS:
        if pat.search(blob):
            return f"generic_placeholder:{pat.pattern[:40]}"
    return None


def _loads(raw: str | None, default: Any = None) -> Any:
    if not raw:
        return default
    try:
        val = json.loads(raw)
        return val if val is not None else default
    except (TypeError, ValueError):
        return default


def detect_screen_platform(screen: Screen) -> str:
    """Return 'ios', 'android', or 'both' from screen metadata/name/code."""
    blob = f"{screen.name or ''} {screen.screen_code or ''}"
    has_ios = bool(_PLATFORM_IOS_RE.search(blob))
    has_android = bool(_PLATFORM_ANDROID_RE.search(blob))
    if has_ios and not has_android:
        return "ios"
    if has_android and not has_ios:
        return "android"
    return "both"


def classify_ui_element(el: Element, *, has_locator: bool = False) -> tuple[bool, str | None]:
    """Return (include_in_ui_case, exclusion_justification).

    Explicit element-level exclusions and out-of-scope elements are always excluded
    even when a locator exists (UI-LOC-001 Phase 4). Elements with an authoritative
    Figma/developer Automation ID are otherwise included.
    Sample status-bar values, OS-owned controls, and decorative shapes are excluded
    with a documented justification (Section 2).
    """
    if bool(getattr(el, "excluded_from_ui", False)):
        return False, (
            getattr(el, "exclusion_reason", None)
            or "Excluded: approved element exclusion (UI-LOC-001)"
        )
    if (getattr(el, "element_scope", None) or "").strip().lower() == "out_of_scope":
        return False, "Excluded: out of scope element (UI-LOC-001)"
    if has_locator:
        return True, None
    name = (el.name or "").strip()
    copy = (el.expected_copy or "").strip()
    et = (el.type or "").strip().lower()
    if name and _STATUS_BAR_RE.match(name):
        return False, "Excluded: sample status-bar value"
    if copy and _STATUS_BAR_RE.match(copy) and et in {"text", "label", "icon", "other", ""}:
        return False, "Excluded: sample status-bar value"
    if name and _SYSTEM_OS_RE.search(name) and et not in {"button", "input"}:
        return False, "Excluded: system-owned OS control"
    if et in DECORATIVE_NODE_TYPES and not copy:
        return False, f"Excluded: decorative/structural Figma type '{et}'"
    if not name and not copy and et not in {"button", "input", "toggle", "checkbox", "link", "tab", "dropdown"}:
        return False, "Excluded: unnamed non-interactive element"
    if name and _DECORATIVE_NAME_RE.search(name) and et not in {"button", "input", "link", "toggle", "checkbox"}:
        return False, f"Excluded: decorative layer '{name}'"
    return True, None


def is_hardware_screen(screen: Screen) -> bool:
    """True only when the screen itself represents a hardware interaction step."""
    blob = f"{screen.name or ''} | {screen.screen_code or ''}"
    return bool(_HARDWARE_SCREEN_RE.search(blob))


def classify_automation_feasibility(
    *,
    has_nav_path: bool,
    total_locator_targets: int,
    available_locators: int,
    hardware_dependent: bool = False,
    visual_only: bool = False,
    external_or_manual_only: bool = False,
) -> tuple[str, dict[str, str]]:
    """Classify case feasibility into exact standard labels (Section 4).

    Returns (label, separate_dimensions_dict).
    """
    if available_locators <= 0:
        loc_avail = "missing"
    elif available_locators < max(total_locator_targets, 1):
        loc_avail = "partial"
    else:
        loc_avail = "available"

    if hardware_dependent or visual_only or external_or_manual_only:
        label = FEASIBILITY_MANUAL
    elif total_locator_targets == 0:
        # Capability is independent of current locator inventory. A valid Appium
        # objective stays automatable and is marked Pending Locators elsewhere.
        label = FEASIBILITY_AUTOMATABLE if has_nav_path else FEASIBILITY_PARTIAL
    elif loc_avail == "available" and has_nav_path:
        label = FEASIBILITY_AUTOMATABLE
    elif loc_avail in {"available", "partial", "missing"}:
        label = FEASIBILITY_PARTIAL

    manual_validity = "valid" if has_nav_path else "needs_clarification"
    runtime_readiness = (
        "blocked"
        if (not has_nav_path or hardware_dependent or loc_avail == "missing")
        else "pending_runtime_verification"
    )
    return label, {
        "manual_validity": manual_validity,
        "automation_feasibility": label,
        "locator_availability": loc_avail,
        "runtime_readiness": runtime_readiness,
    }


_MIN_LEN_RE = re.compile(r"\b(?:min(?:imum)?(?:\s+length)?|at\s+least)\s*[:=]?\s*(\d+)\s*(?:char(?:acter)?s?|digits?)?\b", re.IGNORECASE)
_MAX_LEN_RE = re.compile(r"\b(?:max(?:imum)?(?:\s+length)?|up\s+to|no\s+more\s+than)\s*[:=]?\s*(\d+)\s*(?:char(?:acter)?s?|digits?)?\b", re.IGNORECASE)
_RANGE_RE = re.compile(r"\b(?:between|range)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:and|to|\-)\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)

_EDGE_POSITIVE_RE = re.compile(r"\b(correct|valid|success(?:ful)?|approved|accepted)\b", re.IGNORECASE)
_EDGE_NEGATIVE_RE = re.compile(r"\b(invalid|error|wrong|incorrect|fail(?:ed|ure)?|bad|expired|denied|reject(?:ed)?)\b", re.IGNORECASE)
_EDGE_SKIP_RE = re.compile(r"\b(skip|sign\s*up\s*later|continue\s+without|later|cancel|dismiss)\b", re.IGNORECASE)
_SCREEN_ERROR_RE = re.compile(r"\b(invalid|error|wrong|fail(?:ed|ure)?|incorrect|denied|mismatch|not\s+found)\b", re.IGNORECASE)
_SCREEN_FORM_ENTRY_RE = re.compile(r"\b(entering|form\s+field|sign\s*up\s+with|log\s*in\s+with|checkout|edit\s+profile|enter\s+)\b", re.IGNORECASE)
_SCREEN_SUCCESS_RE = re.compile(r"\b(logged\s*in|authenticated|success|confirmation|order\s+confirmed|home\s*-\s*logged)\b", re.IGNORECASE)


def is_superseded_case(tc: TestCase) -> bool:
    """True when a TestCase row was superseded (retained for history only)."""
    if (tc.automation_readiness or "").strip().lower().startswith("superseded|"):
        return True
    td = _loads(tc.test_data, {})
    meta = td.get("metadata") if isinstance(td, dict) and isinstance(td.get("metadata"), dict) else {}
    if str(meta.get("superseded_by_rule") or "") == RULE_ID:
        return True
    return bool(meta.get("superseded") or meta.get("superseded_at") or meta.get("is_historical"))


def is_active_case(tc: TestCase) -> bool:
    """Single canonical active-case predicate (TC-GEN-UNIV-002 Section 6).

    Excludes rejected cases, cases flagged superseded_by_rule, and cases with
    superseded| automation_readiness. Never deletes historical records.
    """
    if (tc.approval_status or "").strip().lower() == "rejected":
        return False
    return not is_superseded_case(tc)


def case_lifecycle_status(tc: TestCase) -> str:
    """Return canonical lifecycle status label for UI & Excel exports."""
    if (tc.approval_status or "").strip().lower() == "rejected":
        return "Rejected"
    if not is_active_case(tc):
        return "Superseded (Historical)"
    return "Active"


def semantic_scenario_id(
    *,
    project_id: int,
    screen_id: int | None,
    platform: str,
    category: str,
    control_key: str | None,
    partition: str | None,
    action_kind: str | None,
) -> str:
    """Stable deterministic semantic scenario identity (TC-GEN-UNIV-002 Section 7)."""
    import hashlib

    raw = "|".join(
        [
            str(project_id),
            str(screen_id or ""),
            (platform or "both").strip().lower(),
            (category or "").strip().lower(),
            (control_key or "").strip().lower(),
            (partition or "").strip().lower(),
            (action_kind or "").strip().lower(),
        ]
    )
    return "SCEN-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12].upper()


_VISUAL_STATE_SUFFIX_RE = re.compile(
    r"\s*[-–—·:]\s*(entering\s+form\s+field|entering\s+password|entering\s+.*|form\s+fields?\s+filled|filled|"
    r"email\s+input|empty|default|keyboard\s+open|show\s+password|hide\s+password|password\s+visible|"
    r"error\s+toast\s+message|error|email\s+already\s+in\s+use|invalid\s+.*|wrong\s+.*|already\s+.*|"
    r"incorrect\s+.*|loading|disabled|enabled|focus(?:ed)?|active|selected)\s*$",
    re.IGNORECASE,
)


def canonical_logical_form_key(screen: Screen) -> tuple[str, str]:
    """Return (normalized_logical_form_name, platform_variant) universally.

    Collapses visual state frames of the same form (empty, filled, keyboard-open,
    show-password, invalid-email, invalid-password, error-toast) so Field Validation
    cases are generated once per logical editable form + field + rule + platform
    instead of per visual state.
    """
    raw = (screen.name or screen.screen_code or "").strip()
    # Strip leading screen code like ON_02C_ or SF_01_
    base = re.sub(r"^[A-Z]{1,6}_?\d+[A-Z]?(?:\.\d+)?[_\-\s]+", "", raw, flags=re.IGNORECASE).strip()
    # Repeatedly strip visual state suffixes
    for _ in range(3):
        stripped = _VISUAL_STATE_SUFFIX_RE.sub("", base).strip()
        if stripped == base or not stripped:
            break
        base = stripped
    base = re.sub(r"\s+with\s+email$", "", base, flags=re.IGNORECASE).strip()
    base = re.sub(r"\s+email\s+input$", "", base, flags=re.IGNORECASE).strip()
    base = re.sub(r"\s+invalid\s+email(?:\s+format)?$", "", base, flags=re.IGNORECASE).strip()
    base = re.sub(r"\s+", " ", base.lower()).strip()
    return (base or (screen.screen_code or f"screen:{screen.id}").lower(), detect_screen_platform(screen))


_NON_BASE_STATE_RE = re.compile(
    r"\b(invalid|error|wrong|incorrect|already\s+in\s+use|mismatch|expired|failed|failure|"
    r"not\s+found|denied|locked|unavailable|keyboard|show\s+password|hide\s+password|"
    r"filled|entering|toast)\b",
    re.IGNORECASE,
)
_ERROR_STATE_ONLY_RE = re.compile(
    r"\b(invalid|error|wrong|incorrect|already\s+in\s+use|mismatch|expired|failed|failure|"
    r"not\s+found|denied|locked|unavailable|toast)\b",
    re.IGNORECASE,
)
_KEYBOARD_STATE_RE = re.compile(r"\b(entering|keyboard)\b", re.IGNORECASE)
_FILLED_STATE_RE = re.compile(r"\b(filled|show\s+password|hide\s+password|password\s+visible)\b", re.IGNORECASE)
_TRANSIENT_STATE_RE = re.compile(r"\b(splash|loading|auto[- ]?transition)\b", re.IGNORECASE)
_NOT_DESIGNED_STATE_RE = re.compile(r"\bnot\s+designed\b", re.IGNORECASE)
_END_STATE_RE = re.compile(r"\b(?:end\s+state|exit)\b", re.IGNORECASE)
_FILLED_SAMPLE_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def classify_screen_state(screen: Screen, elements: list[Element] | None = None) -> dict[str, Any]:
    """Classify a screen deterministically across the 8 canonical UI/flow states:

    ``normal``, ``editable_form``, ``keyboard_input``, ``filled_form``, ``error``,
    ``transient``, ``end_state``, or ``not_designed``.
    """
    blob = re.sub(r"[_\-]+", " ", f"{screen.name or ''} {screen.screen_code or ''}").strip()
    els = list(elements or [])
    input_els = [
        el for el in els
        if (el.type or "").strip().lower() in {"input", "textfield", "text_field", "edittext", "search"}
        or (el.element_key or "").strip().lower().endswith("_input")
    ]
    has_inputs = bool(input_els)

    if _NOT_DESIGNED_STATE_RE.search(blob):
        state = "not_designed"
    elif _END_STATE_RE.search(blob):
        state = "end_state"
    elif _TRANSIENT_STATE_RE.search(blob):
        state = "transient"
    elif _ERROR_STATE_ONLY_RE.search(blob) or any(
        (el.type or "").strip().lower() == "validation"
        or (el.element_key or "").strip().lower().endswith("_error")
        or "_error_" in (el.element_key or "").strip().lower()
        for el in els
    ):
        state = "error"
    elif _KEYBOARD_STATE_RE.search(blob) or (
        sum(
            1 for el in els
            if (el.name or "").strip() == "Q" or (
                (el.type or "").strip().lower() == "text" and len((el.expected_copy or "").strip()) == 1 and (el.expected_copy or "").strip().isalpha()
            )
        ) >= 10
    ):
        state = "keyboard_input"
    elif _FILLED_STATE_RE.search(blob) or (
        has_inputs
        and "email input" in blob.lower()
        and any(_FILLED_SAMPLE_EMAIL_RE.match((el.expected_copy or "").strip()) for el in input_els)
    ):
        state = "filled_form"
    elif has_inputs:
        state = "editable_form"
    else:
        state = "normal"

    is_editable_source = state == "editable_form" or (state == "normal" and elements is None and not _NON_BASE_STATE_RE.search(blob))
    return {
        "state": state,
        "has_inputs": has_inputs,
        "is_editable_source": is_editable_source,
        "logical_form_key": canonical_logical_form_key(screen),
    }


def is_clean_base_form_screen(screen: Screen, elements: list[Element] | None = None) -> bool:
    """True when screen is the normal/editable base state rather than an error/keyboard/filled variant.

    Uses screen metadata AND authoritative Figma element evidence (validation/error elements,
    keyboard keys, concrete pre-filled sample values).
    """
    return bool(classify_screen_state(screen, elements)["is_editable_source"])


def extract_documented_field_rules(text: str | None) -> list[dict[str, str]]:
    """Extract documented password/input composition rules universally (zero invented rules)."""
    raw = (text or "").strip()
    if not raw:
        return []
    rules: list[dict[str, str]] = []
    low = raw.lower()
    if re.search(r"\bupper\s*-?\s*case\b", low):
        rules.append({
            "rule": "require_uppercase",
            "value": "lowercase1!",
            "partition": "missing_uppercase_letter",
            "expected": "Password without an uppercase letter is rejected with validation feedback",
        })
    if re.search(r"\blower\s*-?\s*case\b", low):
        rules.append({
            "rule": "require_lowercase",
            "value": "UPPERCASE1!",
            "partition": "missing_lowercase_letter",
            "expected": "Password without a lowercase letter is rejected with validation feedback",
        })
    if re.search(r"\b(number|digit|numeric)\b", low) and "character" in low:
        rules.append({
            "rule": "require_digit",
            "value": "NoDigitsHere!",
            "partition": "missing_digit",
            "expected": "Input without a required digit is rejected with validation feedback",
        })
    if re.search(r"\b(special\s+char|symbol)\b", low):
        rules.append({
            "rule": "require_special_char",
            "value": "NoSpecial123",
            "partition": "missing_special_character",
            "expected": "Input without a required special character is rejected with validation feedback",
        })
    return rules


def parse_field_scoped_constraints(
    field_label: str,
    element_copy: str | None,
    screen_design_notes: str | None,
) -> dict[str, int | float]:
    """Bind constraints ONLY to the matching control — never apply unrelated screen rules."""
    merged: dict[str, int | float] = {}
    if screen_design_notes and field_label:
        label_tokens = [t for t in re.split(r"[^a-z0-9]+", field_label.lower()) if len(t) >= 3]
        if label_tokens:
            for line in re.split(r"[\n.;]+", screen_design_notes):
                low = line.lower()
                if any(tok in low for tok in label_tokens):
                    merged.update(parse_confirmed_constraints(line))
    # Element's own copy/annotation takes precedence on conflicting keys while preserving merged min/max
    own = parse_confirmed_constraints(element_copy)
    merged.update(own)
    return merged


def parse_confirmed_constraints(text: str | None) -> dict[str, int | float]:
    """Extract ONLY explicitly documented min/max constraints (never invent limits)."""
    raw = (text or "").strip()
    if not raw:
        return {}
    out: dict[str, int | float] = {}
    m_range = _RANGE_RE.search(raw)
    if m_range:
        lo, hi = float(m_range.group(1)), float(m_range.group(2))
        if lo <= hi:
            out["min"] = int(lo) if lo.is_integer() else lo
            out["max"] = int(hi) if hi.is_integer() else hi
    m_min = _MIN_LEN_RE.search(raw)
    if m_min and "min" not in out:
        out["min"] = int(m_min.group(1))
    m_max = _MAX_LEN_RE.search(raw)
    if m_max and "max" not in out:
        out["max"] = int(m_max.group(1))
    return out


def audit_navigation_edge_conflicts(
    flows: list[NavFlow],
    screen_by_id: dict[int, Screen],
) -> list[dict[str, Any]]:
    """Universally detect conflicting or corrupted DFD/Figma transitions in ANY project."""
    conflicts: list[dict[str, Any]] = []
    for f in flows:
        payload = _loads(f.steps_json, {})
        if not isinstance(payload, dict) or payload.get("superseded_by"):
            continue
        if f.from_screen_id is None or f.to_screen_id is None:
            continue
        src = screen_by_id.get(int(f.from_screen_id))
        dst = screen_by_id.get(int(f.to_screen_id))
        if not src or not dst:
            continue
        trig = payload.get("trigger") if isinstance(payload.get("trigger"), dict) else {}
        label = str(trig.get("label") or trig.get("name") or payload.get("action") or "").strip()
        dst_name = f"{dst.name or ''} {dst.screen_code or ''}".strip()
        src_name = f"{src.name or ''} {src.screen_code or ''}".strip()
        if not label:
            continue
        is_dst_error = bool(_SCREEN_ERROR_RE.search(dst_name))
        is_dst_form = bool(_SCREEN_FORM_ENTRY_RE.search(dst_name))
        is_dst_success = bool(_SCREEN_SUCCESS_RE.search(dst_name))
        is_src_error = bool(_SCREEN_ERROR_RE.search(src_name))

        # 1) Positive trigger label leading directly into an error/invalid screen
        if _EDGE_POSITIVE_RE.search(label) and is_dst_error:
            conflicts.append(
                {
                    "flow_id": f.id,
                    "flow_key": f.flow_key,
                    "from_screen": src.name or src.screen_code,
                    "to_screen": dst.name or dst.screen_code,
                    "trigger_label": label,
                    "conflict_type": "positive_label_to_error_screen",
                    "severity": "high",
                    "message": f"Transition '{label}' claims valid/positive input but leads to error screen '{dst.name or dst.screen_code}'.",
                }
            )
        # 2) Skip/Later/Cancel trigger leading into an active form-entry screen
        if _EDGE_SKIP_RE.search(label) and is_dst_form:
            conflicts.append(
                {
                    "flow_id": f.id,
                    "flow_key": f.flow_key,
                    "from_screen": src.name or src.screen_code,
                    "to_screen": dst.name or dst.screen_code,
                    "trigger_label": label,
                    "conflict_type": "skip_label_to_form_entry_screen",
                    "severity": "high",
                    "message": f"Skip/Cancel transition '{label}' unexpectedly targets form-entry screen '{dst.name or dst.screen_code}'.",
                }
            )
        # 3) Negative/Invalid trigger leading directly into an authenticated/success screen
        if (_EDGE_NEGATIVE_RE.search(label) or is_src_error) and is_dst_success:
            conflicts.append(
                {
                    "flow_id": f.id,
                    "flow_key": f.flow_key,
                    "from_screen": src.name or src.screen_code,
                    "to_screen": dst.name or dst.screen_code,
                    "trigger_label": label,
                    "conflict_type": "error_path_to_success_screen",
                    "severity": "high",
                    "message": f"Error transition from '{src.name or src.screen_code}' ('{label}') unexpectedly leads to success/authenticated screen '{dst.name or dst.screen_code}'.",
                }
            )
    return conflicts


def invalidate_stale_scripts_for_superseded_cases(
    db: Session,
    project_id: int,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Flag GeneratedScript rows whose source TestCase was superseded by TC-GEN-UNIV-001."""
    from app.models import GeneratedScript

    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    superseded_ids: set[str] = set()
    for tc in cases:
        td = _loads(tc.test_data, {})
        meta = td.get("metadata") if isinstance(td, dict) and isinstance(td.get("metadata"), dict) else {}
        if str(meta.get("superseded_by_rule") or "") == RULE_ID or (tc.automation_readiness or "").startswith("superseded|"):
            superseded_ids.add(tc.case_id)
    if not superseded_ids:
        return {"project_id": project_id, "invalidated_count": 0, "script_ids": []}

    scripts = list(
        db.scalars(
            select(GeneratedScript).where(
                GeneratedScript.project_id == project_id,
                GeneratedScript.case_id.in_(superseded_ids),
            )
        ).all()
    )
    flagged: list[str] = []
    for sc in scripts:
        sem = _loads(sc.semantic_json, {})
        if not isinstance(sem, dict):
            sem = {}
        if sem.get("stale_superseded") is True and sem.get("superseded_by_rule") == RULE_ID:
            continue
        flagged.append(sc.case_id)
        if not dry_run:
            sem["stale_superseded"] = True
            sem["superseded_by_rule"] = RULE_ID
            sc.semantic_json = json.dumps(sem, ensure_ascii=False)
            sc.syntax_message = f"stale_superseded:{RULE_ID}"
    if not dry_run and flagged:
        db.commit()
    return {"project_id": project_id, "invalidated_count": len(flagged), "script_ids": sorted(set(flagged))}


def input_test_data_profile(el: Element, *, constraint_text: str | None = None) -> dict[str, Any]:
    """Deterministic equivalence/edge/confirmed-constraint test-data descriptor (Section 2).

    - Whitespace-only input is classified as `edge_whitespace` (NOT `boundary`!).
    - Real `boundaries` (min-1, min, max, max+1) are emitted ONLY when confirmed min/max
      constraints are present in requirements, design notes, or annotations.
    """
    blob = f"{el.name or ''} {el.element_key or ''} {el.expected_copy or ''}".lower()
    constraints = parse_confirmed_constraints(constraint_text or el.expected_copy)
    if "email" in blob:
        prof: dict[str, Any] = {
            "field": (el.name or el.element_key or "Email").strip(),
            "positive": {"value": "qa.user.valid@example.com", "partition": "valid_email_format"},
            "negative_invalid": {"value": "invalid-email-format", "partition": "missing_at_and_domain"},
            "negative_empty": {"value": "", "partition": "empty_required_field"},
            "edge_whitespace": {"value": "   ", "partition": "whitespace_only_trim_check"},
            "source": "deterministic_ep_template",
        }
    elif "password" in blob or "passcode" in blob:
        prof = {
            "field": (el.name or el.element_key or "Password").strip(),
            "positive": {"fixture_ref": "FIXTURE_VALID_PASSWORD", "partition": "approved_valid_credential"},
            "negative_invalid": {"fixture_ref": "FIXTURE_INVALID_PASSWORD", "partition": "approved_invalid_credential"},
            "negative_empty": {"value": "", "partition": "empty_required_field"},
            "edge_whitespace": {"value": "   ", "partition": "whitespace_only_trim_check"},
            "source": "approved_fixture_policy",
        }
    elif "phone" in blob or "mobile" in blob or "tel" in blob:
        prof = {
            "field": (el.name or el.element_key or "Phone").strip(),
            "positive": {"value": "5550101234", "partition": "valid_numeric_phone"},
            "negative_invalid": {"value": "abc-not-a-phone", "partition": "non_numeric_characters"},
            "negative_empty": {"value": "", "partition": "empty_required_field"},
            "edge_whitespace": {"value": "   ", "partition": "whitespace_only_trim_check"},
            "source": "deterministic_ep_template",
        }
    elif "name" in blob or "first" in blob or "last" in blob:
        prof = {
            "field": (el.name or el.element_key or "Name").strip(),
            "positive": {"value": "QA Test User", "partition": "valid_alpha_text"},
            "negative_empty": {"value": "", "partition": "empty_required_field"},
            "edge_whitespace": {"value": "   ", "partition": "whitespace_only_trim_check"},
            "edge_special_chars": {"value": "O'Neil-Smith", "partition": "punctuation_unicode_name"},
            "source": "deterministic_ep_template",
        }
    elif "search" in blob or "query" in blob:
        prof = {
            "field": (el.name or el.element_key or "Search").strip(),
            "positive": {"value": "sample", "partition": "matching_keyword_fixture"},
            "negative_no_match": {"value": "zzz_no_match_99999", "partition": "no_results_keyword"},
            "negative_empty": {"value": "", "partition": "empty_search_query"},
            "edge_special_chars": {"value": "@#$%", "partition": "special_characters"},
            "source": "deterministic_ep_template",
        }
    else:
        prof = {
            "field": (el.name or el.element_key or "Input").strip(),
            "positive": {"value": "ValidSample123", "partition": "valid_non_empty_text"},
            "negative_empty": {"value": "", "partition": "empty_input"},
            "edge_whitespace": {"value": "   ", "partition": "whitespace_only_trim_check"},
            "source": "deterministic_ep_template",
        }
    prof["confirmed_constraints"] = constraints
    if constraints:
        prof["boundaries"] = {}
        mn = int(constraints["min"]) if "min" in constraints else None
        mx = int(constraints["max"]) if "max" in constraints else None
        if mn is not None:
            if mn > 0:
                prof["boundaries"]["below_min"] = {"length_or_value": mn - 1, "partition": f"min_minus_1_{mn - 1}"}
            prof["boundaries"]["at_min"] = {"length_or_value": mn, "partition": f"at_min_{mn}"}
            if mx is None or (mn + 1) < mx:
                prof["boundaries"]["above_min"] = {"length_or_value": mn + 1, "partition": f"min_plus_1_{mn + 1}"}
        if mx is not None:
            if mn is None or (mx - 1) > mn:
                prof["boundaries"]["below_max"] = {"length_or_value": mx - 1, "partition": f"max_minus_1_{mx - 1}"}
            prof["boundaries"]["at_max"] = {"length_or_value": mx, "partition": f"at_max_{mx}"}
            prof["boundaries"]["above_max"] = {"length_or_value": mx + 1, "partition": f"max_plus_1_{mx + 1}"}
    else:
        prof["constraint_gap"] = "No confirmed min/max constraint in requirements or design notes"
    return prof


def is_legacy_obsolete_case(tc: TestCase) -> tuple[bool, str | None]:
    """Identify automatically generated cases violating TC-GEN-UNIV-001 (Section 0)."""
    title = (tc.title or "").strip()
    source = (tc.source_trace or "").strip().lower()
    td = _loads(tc.test_data, {})
    meta = td.get("metadata") if isinstance(td, dict) and isinstance(td.get("metadata"), dict) else {}

    # Never mark manually authored cases as obsolete generated cases.
    is_auto = source.startswith("generated:") or source.startswith("repaired_split:") or (
        (tc.case_id or "").upper().startswith("AUTO-UI-")
    )
    if not is_auto:
        return False, None

    if _LEGACY_COMBINED_TITLE_RE.match(title):
        return True, "legacy_combined_additional_bundle"
    if _GAP_COVERAGE_TITLE_RE.search(title):
        return True, "duplicate_gap_coverage_ui_case"
    placeholder_reason = detect_generic_placeholder(tc)
    if placeholder_reason:
        return True, placeholder_reason
    if isinstance(td, dict) and td.get("category") == "additional" and len(meta.get("subkinds") or []) > 1:
        return True, "legacy_combined_additional_bundle"
    if meta.get("generation_evidence") == "unconfirmed_behavior":
        return True, "unconfirmed_speculative_bundle"
    if "BLOCKED — confirm individual actions" in (tc.steps or ""):
        return True, "unconfirmed_speculative_bundle"
    return False, None


def detect_semantic_duplicates(cases: list[TestCase]) -> list[dict[str, Any]]:
    """Detect active semantic duplicates by (screen_id, platform, normalized_title, test_type)."""
    seen: dict[tuple[Any, ...], str] = {}
    dups: list[dict[str, Any]] = []
    for tc in cases:
        if (tc.approval_status or "").lower() == "rejected":
            continue
        td = _loads(tc.test_data, {})
        meta = td.get("metadata") if isinstance(td, dict) and isinstance(td.get("metadata"), dict) else {}
        if str(meta.get("superseded_by_rule") or "") == RULE_ID:
            continue
        if (tc.automation_readiness or "").startswith("superseded|"):
            continue
        norm_title = re.sub(r"\s+", " ", (tc.title or "").strip().lower())
        norm_title = re.sub(r"\s*\[el #\d+\]\s*$", "", norm_title)
        platform = str(meta.get("platform_variant") or "both").lower()
        ttype = (tc.test_type or "").strip().lower()
        key = (tc.screen_id, platform, ttype, norm_title)
        if key in seen:
            dups.append(
                {
                    "case_id": tc.case_id,
                    "duplicate_of": seen[key],
                    "screen_id": tc.screen_id,
                    "title": tc.title,
                    "reason": "semantic_duplicate_title_screen_type",
                }
            )
        else:
            seen[key] = tc.case_id
    return dups


def validate_mandatory_case_structure(case: dict[str, Any] | TestCase) -> dict[str, Any]:
    """Validate all mandatory Section 4 fields on a candidate dict or ORM TestCase."""
    missing: list[str] = []
    if isinstance(case, TestCase):
        td = _loads(case.test_data, {})
        meta = td.get("metadata") if isinstance(td, dict) and isinstance(td.get("metadata"), dict) else {}
        checks = {
            "case_id": bool(case.case_id),
            "module": bool(case.module),
            "screen_name": bool(case.scenario or case.figma_reference),
            "title": bool(case.title),
            "objective": bool(meta.get("objective") or case.title),
            "scenario_type": bool(meta.get("scenario_type") or case.test_type),
            "priority": bool(case.priority),
            "platform_applicability": bool(case.android_status or case.ios_status),
            "preconditions": bool(case.preconditions),
            "navigation_steps": "navigation:" in (case.steps or "").lower() or bool(td.get("navigation_path") if isinstance(td, dict) else False),
            "execution_steps": bool(case.steps),
            "test_data": bool(case.test_data),
            "expected_results": bool(case.expected_result),
            "final_expected_outcome": bool(meta.get("final_expected_outcome") or case.expected_result),
            "references": bool(case.figma_reference or case.dfd_reference),
            "automation_feasibility": bool(meta.get("automation_feasibility") or (td.get("automation_feasible") if isinstance(td, dict) else None)),
        }
    else:
        meta = case.get("metadata") or {}
        checks = {
            "case_id": bool(case.get("case_id")),
            "module": bool(case.get("module")),
            "screen_name": bool(case.get("target_screen") or case.get("screen_code")),
            "title": bool(case.get("title")),
            "objective": bool(case.get("objective") or meta.get("objective") or case.get("title")),
            "scenario_type": bool(case.get("scenario_type") or meta.get("scenario_type") or case.get("category")),
            "priority": bool(case.get("priority")),
            "platform_applicability": bool(case.get("android") is not None or case.get("ios") is not None),
            "preconditions": bool(case.get("preconditions")),
            "navigation_steps": bool(case.get("navigation_steps")),
            "execution_steps": bool(case.get("execution_steps")),
            "test_data": case.get("test_data") is not None or case.get("case_specific_test_data") is not None or bool(case.get("required_locator_keys") is not None),
            "expected_results": bool(case.get("expected_results")),
            "final_expected_outcome": bool(case.get("final_expected_outcome") or meta.get("final_expected_outcome") or case.get("expected_results")),
            "references": bool(case.get("screen_code") or case.get("flow_id") or case.get("figma_reference")),
            "automation_feasibility": bool(case.get("automation_feasible")),
        }
    for field, ok in checks.items():
        if not ok:
            missing.append(field)
    return {
        "valid": len(missing) == 0,
        "missing_fields": missing,
        "rule": RULE_ID,
    }


def validate_coverage_quality(db: Session, project_id: int) -> dict[str, Any]:
    """Compute honest, separated Section 5 coverage & quality validation metrics."""
    screens = [
        s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
        if s.removed_at is None
    ]
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    elements = list(db.scalars(select(Element).where(Element.project_id == project_id)).all())
    flows = list(db.scalars(select(NavFlow).where(NavFlow.project_id == project_id)).all())
    reqs = list(db.scalars(select(RequirementMapping).where(RequirementMapping.project_id == project_id)).all())
    locs = list(db.scalars(select(Locator).where(Locator.project_id == project_id)).all())

    el_with_loc: set[int] = set()
    for loc in locs:
        if not loc.screen_removed and loc.figma_element_node_id:
            for el in elements:
                if el.screen_id == loc.screen_id and (
                    el.figma_component_node == loc.figma_element_node_id or el.element_key == loc.element_key
                ):
                    el_with_loc.add(el.id)

    els_by_screen: dict[int, list[Element]] = {}
    for el in elements:
        els_by_screen.setdefault(int(el.screen_id), []).append(el)

    active_cases = [c for c in cases if is_active_case(c)]
    cases_by_screen: dict[int, list[TestCase]] = {}
    for c in active_cases:
        if c.screen_id is not None:
            cases_by_screen.setdefault(int(c.screen_id), []).append(c)

    ui_case_counts: dict[int, int] = {}
    legacy_violations: list[dict[str, Any]] = []
    scenario_counts: dict[str, int] = {}
    nav_complete = 0
    nav_unresolved = 0
    feasibility_counts: dict[str, int] = {
        FEASIBILITY_AUTOMATABLE: 0,
        FEASIBILITY_PARTIAL: 0,
        FEASIBILITY_MANUAL: 0,
    }

    for c in active_cases:
        obsolete, reason = is_legacy_obsolete_case(c)
        if obsolete:
            legacy_violations.append({"case_id": c.case_id, "reason": reason, "title": c.title})
        td = _loads(c.test_data, {})
        meta = td.get("metadata") if isinstance(td, dict) and isinstance(td.get("metadata"), dict) else {}
        sc_type = str(meta.get("scenario_type") or (c.test_type or "").lower() or "unspecified")
        scenario_counts[sc_type] = scenario_counts.get(sc_type, 0) + 1
        cat = td.get("category") if isinstance(td, dict) else None
        if cat == "ui" or (c.test_type or "").strip().lower() == "ui verification":
            if c.screen_id is not None:
                ui_case_counts[int(c.screen_id)] = ui_case_counts.get(int(c.screen_id), 0) + 1
        nav_st = str(meta.get("nav_path_status") or "").lower()
        if nav_st in {"complete", "resolved"}:
            nav_complete += 1
        else:
            nav_unresolved += 1
        feas = str(meta.get("automation_feasibility") or (td.get("automation_feasible") if isinstance(td, dict) else "") or "")
        if feas == FEASIBILITY_AUTOMATABLE:
            feasibility_counts[FEASIBILITY_AUTOMATABLE] += 1
        elif feas == FEASIBILITY_PARTIAL:
            feasibility_counts[FEASIBILITY_PARTIAL] += 1
        else:
            feasibility_counts[FEASIBILITY_MANUAL] += 1

    screens_with_ui = sum(1 for s in screens if ui_case_counts.get(s.id, 0) >= 1)
    duplicate_ui_screens = [
        {"screen_id": s.id, "screen_code": s.screen_code, "ui_case_count": ui_case_counts[s.id]}
        for s in screens
        if ui_case_counts.get(s.id, 0) > 1
    ]
    missing_ui_screens = [
        {"screen_id": s.id, "screen_code": s.screen_code}
        for s in screens
        if ui_case_counts.get(s.id, 0) == 0 and els_by_screen.get(s.id)
    ]

    # Active non-superseded transitions
    active_flows = [
        f
        for f in flows
        if f.from_screen_id is not None
        and f.to_screen_id is not None
        and not ((_loads(f.steps_json, {}) or {}).get("superseded_by") if isinstance(_loads(f.steps_json, {}), dict) else False)
    ]

    def _pct(num: int, den: int) -> float:
        return (int(1000 * num / den) / 10.0) if den else 0.0

    screen_by_id = {int(s.id): s for s in screens}
    dfd_conflicts = audit_navigation_edge_conflicts(flows, screen_by_id)
    from app.services.dfd_coverage_audit import audit_dfd_coverage

    dfd_audit = audit_dfd_coverage(db, project_id)
    dfd_edge_missing = 0
    if (dfd_audit.get("dfd_version") or {}).get("id") is not None:
        dfd_edge_missing = sum(
            int((dfd_audit["dfd_edge_matrix"][p]["summary"] or {}).get("missing") or 0)
            for p in ("android", "ios")
        )
    invalid_case_count = int((dfd_audit.get("case_audit") or {}).get("invalid_case_count") or 0)
    duplicate_case_count = int((dfd_audit.get("case_audit") or {}).get("duplicate_count") or 0)
    unresolved_count = (
        len(missing_ui_screens)
        + len(duplicate_ui_screens)
        + len(legacy_violations)
        + len(dfd_conflicts)
        + nav_unresolved
        + dfd_edge_missing
        + invalid_case_count
    )
    return {
        "rule": RULE_ID,
        "project_id": project_id,
        "total_screens": len(screens),
        "total_active_cases": len(active_cases),
        "screen_state_breakdown": dfd_audit.get("screen_state_breakdown") or {},
        "ui_coverage": {
            "screens_with_consolidated_ui_case": screens_with_ui,
            "total_screens": len(screens),
            "pct": _pct(screens_with_ui, len(screens)),
            "missing_ui_screens": missing_ui_screens,
            "duplicate_ui_screens": duplicate_ui_screens,
        },
        "functional_coverage": {
            "total_elements": len(elements),
            "elements_with_locators": len(el_with_loc),
            "scenario_type_breakdown": scenario_counts,
        },
        "navigation_coverage": {
            "total_active_transitions": len(active_flows),
            "cases_with_complete_nav_path": nav_complete,
            "cases_with_unresolved_nav_path": nav_unresolved,
            "dfd_conflicts": dfd_conflicts,
            "dfd_conflict_count": len(dfd_conflicts),
            "pct": _pct(nav_complete, len(active_cases)),
        },
        "dfd_edge_coverage": {
            "dfd_version": dfd_audit.get("dfd_version"),
            "android": dfd_audit["dfd_edge_matrix"]["android"]["summary"],
            "ios": dfd_audit["dfd_edge_matrix"]["ios"]["summary"],
            "missing_documented_edges_total": dfd_edge_missing,
        },
        "case_audit": {
            "invalid_case_count": invalid_case_count,
            "duplicate_count": duplicate_case_count,
        },
        "requirement_coverage": {
            "total_requirements": len(reqs),
            "android": dfd_audit["requirement_matrix"]["android"]["summary"],
            "ios": dfd_audit["requirement_matrix"]["ios"]["summary"],
        },
        "execution_readiness": {
            "separate_from_design_coverage": True,
            "feasibility_breakdown": feasibility_counts,
        },
        "legacy_rule_violations": legacy_violations,
        "unresolved_count": unresolved_count,
        "generation_complete": unresolved_count == 0 and len(active_cases) > 0,
    }


def reconcile_legacy_generated_cases(
    db: Session,
    project_id: int,
    *,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Audit and safely flag/supersede obsolete legacy generated cases (Section 0).

    Strictly preserves:
    - All manually authored cases
    - All approved historical revisions (never deleted or overwritten)
    - All execution history
    """
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    flagged: list[dict[str, Any]] = []
    preserved_approved = 0
    superseded_drafts = 0

    for tc in cases:
        obsolete, reason = is_legacy_obsolete_case(tc)
        if not obsolete:
            continue
        is_approved = (tc.approval_status or "").strip().lower() == "approved"
        entry = {
            "case_id": tc.case_id,
            "title": tc.title,
            "approval_status": tc.approval_status,
            "reason": reason,
            "action": "preserve_approved_flag_superseded" if is_approved else "mark_superseded_draft",
        }
        flagged.append(entry)
        if is_approved:
            preserved_approved += 1
            if not dry_run:
                td = _loads(tc.test_data, {})
                if isinstance(td, dict):
                    meta = td.setdefault("metadata", {})
                    meta["superseded_by_rule"] = RULE_ID
                    meta["legacy_violation_reason"] = reason
                    tc.test_data = json.dumps(td, ensure_ascii=False)
        else:
            superseded_drafts += 1
            if not dry_run:
                td = _loads(tc.test_data, {})
                if isinstance(td, dict):
                    meta = td.setdefault("metadata", {})
                    meta["superseded_by_rule"] = RULE_ID
                    meta["legacy_violation_reason"] = reason
                    tc.test_data = json.dumps(td, ensure_ascii=False)
                tc.automation_readiness = f"superseded|{RULE_ID}"

    if not dry_run and flagged:
        db.commit()

    return {
        "rule": RULE_ID,
        "project_id": project_id,
        "dry_run": dry_run,
        "total_cases_scanned": len(cases),
        "obsolete_found": len(flagged),
        "preserved_approved_revisions": preserved_approved,
        "superseded_drafts": superseded_drafts,
        "items": flagged,
    }
