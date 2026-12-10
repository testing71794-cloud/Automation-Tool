"""Deterministic extraction of design evidence from imported Figma screen elements and nav flows.

Extracts (zero AI, project-agnostic):
- Example test data (email examples, invalid email examples, person names, masked passwords)
- Validation / error messages
- Button enabled / disabled state rules from Figma Notes
- Design notes
- Explicit vs inferred navigation transitions
"""
from __future__ import annotations

import json
import re
from typing import Any

from app.models import Element, NavFlow, Screen

_EMAIL_LIKE_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]*$")
_VALID_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_MASKED_PASSWORD_RE = re.compile(r"^[\*•●]{4,}$")
_PERSON_NAME_RE = re.compile(r"^[A-Z][a-z]{1,20}\s+[A-Z][a-z]{1,20}$")
_VALIDATION_COPY_RE = re.compile(
    r"\b(please enter|invalid|wrong\b|incorrect|must include|already exists|already in use|required|cannot be empty|not valid)\b",
    re.IGNORECASE,
)
_BUTTON_STATE_RE = re.compile(
    r"([^\n.!?]*\b(?:button|btn|cta)\b[^\n.!?]*\b(?:disabled|inactive|enabled|active)\b[^\n.!?]*[.!?]?)",
    re.IGNORECASE,
)
_EXPLICIT_EVIDENCE = frozenset(
    {"figma_reaction", "visual_navigation_route", "approved_dfd", "qa_clarification", "clarified", "approved_kb_rule"}
)
_NON_EXAMPLE_LABELS = frozenset(
    {
        "full name",
        "first name",
        "last name",
        "sign up",
        "log in",
        "login",
        "quick print",
        "collage maker",
        "tile print",
        "photo id",
        "sprocket ai",
        "privacy policy",
        "forgot password",
        "get started",
        "sign up later",
        "log in later",
        "back to",
        "continue with",
        "screen name",
    }
)


def _loads(raw: str | None) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _is_note_element(el: Element) -> bool:
    name = (el.name or "").strip().lower()
    return name in {"notes", "note", "design notes", "annotation", "annotations"} or name.startswith("note")


def _is_meta_element(el: Element) -> bool:
    name = (el.name or "").strip().lower()
    return name in {"screen name", "time", "status bar"} or _is_note_element(el)


def _clean_text(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def extract_screen_design_evidence(
    screen: Screen,
    elements: list[Element],
    *,
    outgoing_flows: list[NavFlow] | None = None,
    screen_by_id: dict[int, Screen] | None = None,
) -> dict[str, Any]:
    """Extract structured, traceable design evidence from a screen's Figma elements and flows."""
    sname = (screen.name or screen.screen_code or "").strip()
    sname_lower = sname.lower()
    is_error_screen = any(
        tok in sname_lower for tok in ("invalid", "error", "failure", "failed", "expired", "denied")
    )
    has_full_name_context = any(
        "full name" in (el.expected_copy or "").lower() or "sign up" in sname_lower
        for el in elements
    )

    example_inputs: dict[str, Any] = {}
    validation_messages: list[dict[str, Any]] = []
    button_states: list[dict[str, Any]] = []
    design_notes: list[dict[str, Any]] = []
    visible_controls: list[dict[str, Any]] = []
    password_rules: list[str] = []

    seen_val_copy: set[str] = set()
    seen_btn_rules: set[str] = set()

    for el in elements:
        name = (el.name or "").strip()
        name_l = name.lower()
        copy_raw = (el.expected_copy or "").strip()
        copy = _clean_text(copy_raw)
        etype = (el.type or "").strip().lower()

        if _is_note_element(el) and copy_raw:
            design_notes.append(
                {
                    "element_id": el.id,
                    "figma_node_id": el.figma_component_node,
                    "text": copy_raw,
                }
            )
            for m in _BUTTON_STATE_RE.finditer(copy_raw):
                rule_txt = _clean_text(m.group(1))
                if rule_txt and rule_txt.lower() not in seen_btn_rules:
                    seen_btn_rules.add(rule_txt.lower())
                    state = "disabled" if re.search(r"\b(disabled|inactive)\b", rule_txt, re.I) else "enabled"
                    button_states.append(
                        {
                            "rule": rule_txt,
                            "expected_state": state,
                            "source_element_id": el.id,
                            "figma_node_id": el.figma_component_node,
                        }
                    )
            continue

        if not _is_meta_element(el):
            if etype in {"button", "input", "link", "toggle", "checkbox", "dropdown", "tab", "gesture_region"} or (
                copy and len(copy) <= 80 and not name_l.startswith("prototype")
            ):
                visible_controls.append(
                    {
                        "element_id": el.id,
                        "name": name,
                        "type": etype,
                        "copy": copy or None,
                        "figma_node_id": el.figma_component_node,
                    }
                )
        else:
            continue

        if not copy:
            continue

        # 1. Masked password example
        if _MASKED_PASSWORD_RE.match(copy):
            example_inputs["password"] = {
                "displayed_in_figma": copy,
                "masked_in_figma": True,
                "fixture_policy": "Use an approved invalid-password test fixture or controlled test account (password is masked in Figma; never invent credentials).",
                "source_element_id": el.id,
                "figma_node_id": el.figma_component_node,
            }
            continue

        # 2. Email example (valid or intentionally invalid partial email like mysprocket@g)
        if "@" in copy and " " not in copy and _EMAIL_LIKE_RE.match(copy):
            is_valid_fmt = bool(_VALID_EMAIL_RE.match(copy))
            example_inputs["email"] = {
                "value": copy,
                "format_valid": is_valid_fmt,
                "source_element_id": el.id,
                "figma_node_id": el.figma_component_node,
            }
            continue

        # 3. Full name example inside a generic Text field on a Sign Up / form screen
        if (
            name_l in {"text", "full name", "name", "input"}
            and has_full_name_context
            and _PERSON_NAME_RE.match(copy)
            and copy.lower() not in _NON_EXAMPLE_LABELS
            and "full_name" not in example_inputs
        ):
            example_inputs["full_name"] = {
                "value": copy,
                "source_element_id": el.id,
                "figma_node_id": el.figma_component_node,
            }
            continue

        # 4. Password policy text shown visibly in Figma
        if "password must include" in copy.lower():
            password_rules.append(copy_raw)
            continue

        # 5. Validation / error messages
        is_val_name = any(tok in name_l for tok in ("invalid", "error", "validation", "warning", "already exists"))
        if (is_val_name or _VALIDATION_COPY_RE.search(copy)) and copy.lower() not in seen_val_copy:
            seen_val_copy.add(copy.lower())
            # Score relevance to the current screen's error theme
            relevance = 1
            if "invalid email" in sname_lower and "email" in copy.lower() and "password" not in copy.lower():
                relevance = 3
            elif ("invalid credentials" in sname_lower or "invalid email and/or password" in sname_lower) and (
                "wrong" in copy.lower() or "password" in copy.lower()
            ):
                relevance = 3
            elif is_val_name:
                relevance = 2
            validation_messages.append(
                {
                    "message": copy,
                    "element_name": name,
                    "element_id": el.id,
                    "figma_node_id": el.figma_component_node,
                    "relevance": relevance,
                }
            )

    validation_messages.sort(key=lambda x: (-x["relevance"], x["element_id"]))

    # Explicit vs inferred outgoing transitions
    explicit_transitions: list[dict[str, Any]] = []
    inferred_transitions: list[dict[str, Any]] = []
    for f in outgoing_flows or []:
        payload = _loads(f.steps_json)
        if not isinstance(payload, dict) or payload.get("superseded_by"):
            continue
        ev = str(payload.get("evidence") or "").strip()
        trig = payload.get("trigger") if isinstance(payload.get("trigger"), dict) else {}
        dst = (screen_by_id or {}).get(f.to_screen_id) if f.to_screen_id else None
        rec = {
            "flow_id": f.id,
            "flow_key": f.flow_key,
            "to_screen_id": f.to_screen_id,
            "to_screen_code": dst.screen_code if dst else None,
            "to_screen_name": (dst.name or dst.screen_code) if dst else None,
            "trigger_type": trig.get("type"),
            "trigger_name": trig.get("name"),
            "direction": trig.get("direction") or payload.get("direction"),
            "condition": payload.get("condition"),
            "test_data": payload.get("test_data"),
            "evidence": ev,
            "connection_kind": "explicit" if ev in _EXPLICIT_EVIDENCE and f.to_screen_id is not None else "inferred",
        }
        if rec["connection_kind"] == "explicit":
            explicit_transitions.append(rec)
        else:
            inferred_transitions.append(rec)

    primary_validation = validation_messages[0] if validation_messages else None

    return {
        "screen_id": screen.id,
        "screen_code": screen.screen_code,
        "screen_name": sname,
        "is_error_screen": is_error_screen,
        "example_test_data": example_inputs,
        "primary_validation_message": primary_validation,
        "validation_messages": validation_messages,
        "button_states": button_states,
        "password_rules": password_rules,
        "design_notes": design_notes,
        "visible_controls": visible_controls,
        "explicit_transitions": explicit_transitions,
        "inferred_transitions": inferred_transitions,
    }


def format_test_data_summary(evidence: dict[str, Any]) -> dict[str, Any]:
    """Build a clean, structured test_data payload from extracted Figma screen evidence."""
    ex = evidence.get("example_test_data") or {}
    out: dict[str, Any] = {}
    if "full_name" in ex:
        out["full_name"] = ex["full_name"]["value"]
    if "email" in ex:
        out["email"] = ex["email"]["value"]
        out["email_format_valid"] = ex["email"]["format_valid"]
    if "password" in ex:
        out["password"] = "[CONTROLLED_INVALID_PASSWORD_FIXTURE]"
        out["password_masked_in_figma"] = True
        out["password_fixture_policy"] = ex["password"]["fixture_policy"]
    if evidence.get("primary_validation_message"):
        out["expected_validation_message"] = evidence["primary_validation_message"]["message"]
    if evidence.get("button_states"):
        out["expected_button_states"] = [b["rule"] for b in evidence["button_states"]]
    return out
