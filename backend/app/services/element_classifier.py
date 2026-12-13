"""ZERO-AI deterministic element classification for Figma-imported UI elements.

Separates elements into 8 clear categories:
- ``interactive``        : actionable user controls (mandatory locator targets for automation)
- ``assertion_target``   : meaningful visible copy, headings, validation messages, indicators
- ``screen_identifier``  : screen root / viewport QA IDs (e.g. ``*_screen``)
- ``container``          : layout/group/bar containers (e.g. ``*_container``, ``*_bar``, ``Buttons``)
- ``decorative``         : icons, illustrations, logos, shapes, spacers
- ``os_element``         : status bar, time (``9:41``), battery, wifi, home indicator
- ``annotation``         : Figma ``Notes``, ``Screen Name`` design headers, design comments
- ``prototype_hotspot``  : Figma ``Prototype · ...`` overlay triggers

Excludes ``annotation``, ``os_element``, ``prototype_hotspot``, ``decorative``, ``screen_identifier``,
and ``container`` from mandatory element-locator requirements while preserving ``assertion_target``
for visual/UI assertion coverage.
"""
from __future__ import annotations

import json
import re
from typing import Any

from app.models import Element
from app.services.figma_api_parse import classify_locator_scope

CATEGORY_INTERACTIVE = "interactive"
CATEGORY_ASSERTION = "assertion_target"
CATEGORY_SCREEN_ID = "screen_identifier"
CATEGORY_CONTAINER = "container"
CATEGORY_DECORATIVE = "decorative"
CATEGORY_OS = "os_element"
CATEGORY_ANNOTATION = "annotation"
CATEGORY_PROTOTYPE = "prototype_hotspot"

EXCLUDED_FROM_MANDATORY_LOCATORS = frozenset(
    {
        CATEGORY_ANNOTATION,
        CATEGORY_OS,
        CATEGORY_PROTOTYPE,
        CATEGORY_DECORATIVE,
        CATEGORY_SCREEN_ID,
        CATEGORY_CONTAINER,
    }
)

_ANNOTATION_NAMES = frozenset({
    "notes",
    "note",
    "screen name",
    "design notes",
    "annotation",
    "annotations",
    "recommendation",
    "recommendations",
    "ai recommendation",
    "ai_recommendation",
    "advisory",
    "semantic suggestion",
    "suggested correction",
    "inferred control",
})
_OS_NAMES = frozenset(
    {
        "time",
        "status bar",
        "statusbar",
        "battery",
        "wifi",
        "cellular connection",
        "home indicator",
        "home bar",
        "safe area",
        "notch",
        "dynamic island",
        "keyboard switch",
        "keyboard",
        "os keyboard",
        "system keyboard",
        "virtual keyboard",
        "emoji",
        "emoji switch",
        "globe",
        "dictation",
        "spacebar",
        "return key",
        "shift key",
        "backspace",
        "delete key",
    }
)
_OS_TIME_RE = re.compile(r"^\d{1,2}:\d{2}(?:\s*[AP]M)?$", re.IGNORECASE)
_DECORATIVE_TYPES = frozenset(
    {"icon", "image", "vector", "shape", "rectangle", "ellipse", "line", "other", "frame", "group"}
)
_DECORATIVE_NAMES = frozenset(
    {"sprocket", "logo", "backdrop", "illustration", "spacer", "divider", "background", "bg"}
)
_INTERACTIVE_TYPES = frozenset(
    {"button", "input", "link", "toggle", "checkbox", "radio", "tab", "dropdown", "list_item", "gesture_region", "control"}
)


def _portal_meta(el: Element) -> dict[str, Any]:
    try:
        raw = json.loads(el.bounds or "{}")
        if isinstance(raw, dict) and isinstance(raw.get("_portal"), dict):
            return raw["_portal"]
    except (TypeError, ValueError):
        pass
    return {}


def classify_element(el: Element) -> dict[str, Any]:
    """Deterministically classify a Figma Element and its locator requirement."""
    name = (el.name or "").strip()
    name_l = name.lower()
    etype = (el.type or "").strip().lower()
    copy = (el.expected_copy or "").strip()
    meta = _portal_meta(el)
    locator_id = meta.get("automationId") or meta.get("locatorId")
    locator_scope = meta.get("locatorScope") or (classify_locator_scope(locator_id) if locator_id else None)

    # 1. Design annotations & Figma frame headers
    if name_l in _ANNOTATION_NAMES or name_l.startswith("note:") or name_l.startswith("notes "):
        category = CATEGORY_ANNOTATION
    # 2. Prototype hotspot overlays
    elif name_l.startswith("prototype") or "prototype ·" in name_l or "prototype:" in name_l:
        category = CATEGORY_PROTOTYPE
    # 3. OS status bar / system chrome
    elif name_l in _OS_NAMES or (name_l == "time" and (not copy or _OS_TIME_RE.match(copy))) or _OS_TIME_RE.match(name):
        category = CATEGORY_OS
    # 4. Screen identifiers
    elif etype == "screen" or locator_scope == "screen_id" or name_l.endswith("_screen"):
        category = CATEGORY_SCREEN_ID
    # 5. Layout containers
    elif (
        etype == "container"
        or locator_scope == "container_id"
        or name_l in {"buttons", "button group", "actions", "screen viewport", "content", "main", "header", "footer"}
    ):
        category = CATEGORY_CONTAINER
    # 6. Actionable interactive controls
    elif etype in _INTERACTIVE_TYPES:
        category = CATEGORY_INTERACTIVE
    # 7. Decorative elements
    elif etype in _DECORATIVE_TYPES or name_l in _DECORATIVE_NAMES:
        category = CATEGORY_DECORATIVE
    # 8. Meaningful assertion targets (visible copy, headings, validation messages, indicators)
    elif etype in {"text", "label", "heading", "validation", "indicator"} or bool(copy):
        category = CATEGORY_ASSERTION
    else:
        category = CATEGORY_DECORATIVE

    return {
        "category": category,
        "mandatory_locator": category == CATEGORY_INTERACTIVE,
        "assertion_target": category == CATEGORY_ASSERTION,
        "excluded_non_locator": category in EXCLUDED_FROM_MANDATORY_LOCATORS,
        "locator_scope": locator_scope,
        "has_figma_id": bool(locator_id),
    }
