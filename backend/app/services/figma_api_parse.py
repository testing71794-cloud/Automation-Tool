"""Deterministic Figma REST file JSON → portal export shape (no AI).

Recursive extraction of screens, sub-screens, testable elements (TestIDs, accessibility IDs, text,
bounds, prototype interactions) plus navigation sources (reactions, documentation-map rows,
connectors). The documentation / navigation map frame is never a testable screen; it is parsed only
as a navigation source. Nothing is invented: counts reflect what the file contains.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

PARSER_VERSION = "4"

_TID_RE = re.compile(r"tid:([^\n\r|;]+)", re.IGNORECASE)
_A11Y_RE = re.compile(r"(?:a11y|aid|accessibility[_-]?id)[:=]([^\n\r|;]+)", re.IGNORECASE)
# Native Dev Mode / design-note format agreed with UX+Dev (Dec 2026):
#   Automation ID: auth_login_btn_submit
_AUTOMATION_ID_RE = re.compile(
    r"Automation\s*ID\s*[:=]\s*([A-Za-z0-9_.\-:/]+)",
    re.IGNORECASE,
)
_SCREEN_FRAME_RE = re.compile(r"^(Screen|State)/")
_SUBSCREEN_RE = re.compile(r"^(Screen|State|Modal|Overlay|Sheet|Dialog|Popup|Sub[- ]?screen)/", re.IGNORECASE)
_DOC_MAP_MARKERS = (
    "navigation map",
    "documentation map",
    "documentation —",
    "documentation-",
    "labeled navigation routes",
    "navigation routes",
    "flow arrows",
    "navigation overlay",
)
_NON_SCREEN_MARKERS = (
    "cover",
    "thumbnail",
    "style guide",
    "styleguide",
    "design system",
    "library",
    "tokens",
    "read me",
    "readme",
    "navbar",
    "nav bar",
    "navigation bar",
    "tabbar",
    "tab bar",
    "status bar",
    "section header",
    "hifi icon",
    "hi-fi icon",
    "dev. assets",
    "dev assets",
    "notes",
    "note",
)
_NON_SCREEN_NAME_RE = re.compile(r"^(?:\.|image\s*\d*|img\s*\d*|icon\s*\d*)$", re.IGNORECASE)
_SCREEN_CONTAINER_TYPES = {"FRAME", "COMPONENT", "COMPONENT_SET", "INSTANCE"}
_GROUPING_TYPES = {"SECTION", "GROUP"}

_ROLE_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("gesture_region", ("swipe", "prototype/", "gesture", "drag region")),
    ("input", ("_input", "input_", " input", "textfield", "text_field", "edittext", "search_box", "_field")),
    ("checkbox", ("checkbox", "check_box")),
    ("toggle", ("toggle", "switch")),
    ("link", ("_link", "link_", " link")),
    ("button", ("_btn", "btn_", "button", "_cta", "cta_", " btn")),
    ("tab", ("_tab", "tab_", "tabbar")),
    ("dropdown", ("dropdown", "select", "picker", "spinner")),
    ("list_item", ("_item_", "_item", "list_item", "row_")),
    ("image", ("_img", "img_", "image", "_icon", "icon_", "avatar", "logo", "hero")),
    ("text", ("_txt", "txt_", "_title", "_label", "_text", "heading", "caption", "_error")),
    ("indicator", ("indicator", "progress", "dots", "pager")),
    ("container", ("_root", "_container", "_card", "_list", "_section")),
)
_INTERACTIVE_ROLES = {"button", "link", "input", "checkbox", "toggle", "tab", "dropdown", "gesture_region", "list_item"}


_VECTOR_ONLY_TYPES = {"VECTOR", "LINE", "BOOLEAN_OPERATION", "ELLIPSE", "RECTANGLE", "STAR", "POLYGON"}
_LEAF_METADATA_TYPES = {"VECTOR", "LINE", "RECTANGLE", "ELLIPSE", "TEXT", "STAR", "POLYGON", "BOOLEAN_OPERATION", "STICKY", "SHAPE_WITH_TEXT"}
_SCREEN_CODE_PREFIX_RE = re.compile(r"^[A-Z]{2,3}_\d{2}[A-Z](?:\.\d+)?(?:\b|[_ -])")
_ARROW_SPLIT_RE = re.compile(r"\s*(?:→|->|➡)\s*")
_TO_SPLIT_RE = re.compile(r"^(.+?)\s+to\s+(.+?)$", re.IGNORECASE)


def _is_documentation_map_frame(name: str | None) -> bool:
    low = (name or "").strip().lower()
    return any(marker in low for marker in _DOC_MAP_MARKERS)


def _is_non_screen_frame(name: str | None) -> bool:
    low = (name or "").strip().lower()
    if not low or _NON_SCREEN_NAME_RE.match(low):
        return True
    return any(low == m or low.startswith(m + " ") or low.startswith(m + "/") for m in _NON_SCREEN_MARKERS)


def _has_non_mobile_chrome_bounds(node: dict[str, Any]) -> bool:
    """Exclude page-level non-screen chrome/images/icons/headers/empty boards when bounds are present."""
    box = node.get("absoluteBoundingBox")
    if not isinstance(box, dict):
        return False
    try:
        w = float(box.get("width") or 0.0)
        h = float(box.get("height") or 0.0)
    except (TypeError, ValueError):
        return False
    if w <= 0.0 or h <= 0.0:
        return False
    # Too small or too short to be a mobile screen (e.g. Navbar 375x80, Icon 32x32, Image 266x222, Header 11655x400)
    if w < 200.0 or h < 350.0:
        return True
    # Wide landscape banner / header / square asset (e.g. 400x400, 11655x400) unless named like Screen/ or XX_00A
    name = (node.get("name") or "").strip()
    if not (_SCREEN_FRAME_RE.match(name) or _SCREEN_CODE_PREFIX_RE.match(name)):
        if w >= h * 0.95 and w <= 600.0:
            return True
        if w > 900.0 and not (node.get("children") or []):
            return True
        if w > 1200.0 and h <= 500.0:
            return True
    return False


def _is_visual_arrow_frame(node: dict[str, Any]) -> bool:
    """True when a FRAME/GROUP is purely a drawn arrow/connector (vectors/lines only, no UI controls)."""
    if node.get("type") not in {"FRAME", "GROUP"}:
        return False
    children = [c for c in node.get("children") or [] if isinstance(c, dict)]
    if not children:
        return False
    has_vector = False
    stack = list(children)
    while stack:
        cur = stack.pop()
        ctype = cur.get("type")
        if ctype in {"FRAME", "GROUP"}:
            sub = [c for c in cur.get("children") or [] if isinstance(c, dict)]
            if not sub:
                return False
            stack.extend(sub)
            continue
        if ctype not in _VECTOR_ONLY_TYPES:
            return False
        if ctype in {"VECTOR", "LINE"}:
            has_vector = True
    return has_vector


def _is_navigation_documentation_node(node: dict[str, Any]) -> bool:
    """True when a node is a navigation-documentation container (by name or arrow+label structure)."""
    if _is_documentation_map_frame(node.get("name")):
        return True
    if node.get("type") not in {"FRAME", "GROUP", "SECTION"}:
        return False
    children = [c for c in node.get("children") or [] if isinstance(c, dict)]
    if len(children) < 2:
        return False
    arrow_count = sum(1 for c in children if _is_visual_arrow_frame(c))
    text_count = sum(1 for c in children if c.get("type") == "TEXT")
    connector_count = sum(1 for c in children if c.get("type") == "CONNECTOR")
    other_children = [
        c
        for c in children
        if not _is_visual_arrow_frame(c) and c.get("type") not in {"TEXT", "CONNECTOR", "VECTOR", "LINE"}
    ]
    if (arrow_count >= 2 or connector_count >= 2) and not other_children:
        return True
    if arrow_count >= 2 and text_count >= 1 and not other_children:
        return True
    return False


def _looks_like_mobile_screen_frame(node: dict[str, Any]) -> bool:
    """Heuristic for an actual mobile app screen frame (never arrows, overlays, or metadata)."""
    if node.get("type") not in _SCREEN_CONTAINER_TYPES:
        return False
    name = (node.get("name") or "").strip()
    if _is_navigation_documentation_node(node) or _is_non_screen_frame(name) or _is_visual_arrow_frame(node):
        return False
    if _SCREEN_FRAME_RE.match(name) or _SCREEN_CODE_PREFIX_RE.match(name):
        return True
    box = node.get("absoluteBoundingBox") or {}
    try:
        w = float(box.get("width") or 0)
        h = float(box.get("height") or 0)
    except (TypeError, ValueError):
        w, h = 0.0, 0.0
    if 240.0 <= w <= 600.0 and 400.0 <= h <= 1600.0:
        return True
    return False


_SECTION_HEADER_NAMES = {"section header", "section title", "module header", "flow header"}
_SCREEN_CARD_TITLE_NAMES = {"screen name", "screen title"}
_SCREEN_CARD_NOTES_NAMES = {"notes", "note", "design notes", "spec notes"}
_LAYOUT_WRAPPER_NAMES = {"content", "screens", "frames", "row", "rows", "group", "container", "wrapper", "flow"}
_RELEASE_TAG_RE = re.compile(
    r"(?:\bDelivery\s*\d+|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s*\d{4}|\b\d{4}-\d{2}-\d{2}\b|\bv\d+\.\d+)",
    re.IGNORECASE,
)
_FLOW_PREFIX_RE = re.compile(r"^(?:\d{1,3}(?:\.\d+)?|[A-Z]{1,3}\d{1,2})$")


def _is_hidden_node(node: dict[str, Any]) -> bool:
    return node.get("visible") is False


def _is_section_header_node(node: dict[str, Any]) -> bool:
    """True when a node is a decorative module/flow header banner (never a mobile screen)."""
    if not isinstance(node, dict) or _is_hidden_node(node):
        return False
    low = (node.get("name") or "").strip().lower()
    if low in _SECTION_HEADER_NAMES or low.startswith("section header"):
        return True
    box = _box_of(node)
    if box and box["width"] > 1000.0 and box["height"] <= 500.0 and node.get("type") in {"FRAME", "INSTANCE", "COMPONENT"}:
        # Wide banner that does not contain mobile screens
        if not any(_looks_like_mobile_screen_frame(c) for c in node.get("children") or [] if isinstance(c, dict)):
            return True
    return False


def _extract_section_header_meta(header_node: dict[str, Any]) -> tuple[str | None, str | None]:
    """Extract (clean_title, release_tag) from visible TEXT nodes inside a Section Header banner."""
    texts: list[tuple[float, float, str]] = []

    def _collect(n: dict[str, Any]) -> None:
        if _is_hidden_node(n):
            return
        if n.get("type") == "TEXT":
            raw = re.sub(r"\s+", " ", str(n.get("characters") or "")).strip()
            if raw:
                b = _box_of(n)
                x = b["x"] if b else 0.0
                y = b["y"] if b else 0.0
                texts.append((round(y / 60.0), x, raw))
            return
        for ch in n.get("children") or []:
            if isinstance(ch, dict):
                _collect(ch)

    _collect(header_node)
    if not texts:
        return None, None
    texts.sort(key=lambda t: (t[0], t[1]))
    title_parts: list[str] = []
    release_parts: list[str] = []
    for _, _, txt in texts:
        if _RELEASE_TAG_RE.search(txt):
            release_parts.append(txt)
        else:
            title_parts.append(txt)
    if not title_parts:
        return None, " | ".join(release_parts) or None
    if len(title_parts) >= 2 and _FLOW_PREFIX_RE.match(title_parts[0]):
        title = f"{title_parts[0]} – {' '.join(title_parts[1:])}"
    else:
        title = " – ".join(title_parts) if len(title_parts) <= 3 else " ".join(title_parts)
    return title.strip() or None, (" | ".join(release_parts) if release_parts else None)


def _contains_mobile_screen_descendant(node: dict[str, Any], *, max_depth: int = 5) -> int:
    """Count visible mobile-screen-like descendants inside a container frame (bounded depth)."""
    if max_depth <= 0 or _is_hidden_node(node):
        return 0
    total = 0
    for child in node.get("children") or []:
        if not isinstance(child, dict) or _is_hidden_node(child):
            continue
        if _is_navigation_documentation_node(child) or _is_section_header_node(child):
            continue
        if _looks_like_mobile_screen_frame(child):
            total += 1
            continue
        if child.get("type") in {"FRAME", "SECTION", "GROUP"} and not _is_non_screen_frame(child.get("name")):
            total += _contains_mobile_screen_descendant(child, max_depth=max_depth - 1)
            if total >= 2:
                return total
    return total


def _is_screen_container_frame(node: dict[str, Any]) -> bool:
    """True when a node is a wrapper container (page/section/group/module/flow-board frame) holding screens."""
    if _is_hidden_node(node):
        return False
    ntype = node.get("type")
    if _is_navigation_documentation_node(node) or _is_section_header_node(node) or _is_non_screen_frame(node.get("name")):
        return False
    if ntype in {"DOCUMENT", "CANVAS", "SECTION", "GROUP"}:
        return True
    if ntype != "FRAME":
        return False
    name = (node.get("name") or "").strip()
    if _SCREEN_FRAME_RE.match(name) or _SCREEN_CODE_PREFIX_RE.match(name):
        return False
    children = [c for c in node.get("children") or [] if isinstance(c, dict) and not _is_hidden_node(c)]
    if not children:
        return False
    # If this frame itself has single-mobile-viewport bounds, treat it as a single screen.
    box = node.get("absoluteBoundingBox") or {}
    try:
        w = float(box.get("width") or 0)
        h = float(box.get("height") or 0)
    except (TypeError, ValueError):
        w, h = 0.0, 0.0
    if 240.0 <= w <= 600.0 and 400.0 <= h <= 1600.0:
        return False
    child_screens = sum(1 for c in children if _looks_like_mobile_screen_frame(c))
    child_doc_maps = sum(1 for c in children if _is_navigation_documentation_node(c))
    child_sections = sum(1 for c in children if c.get("type") == "SECTION")
    has_section_header = any(_is_section_header_node(c) for c in children)
    if child_screens >= 2:
        return True
    if child_screens >= 1 and (child_doc_maps >= 1 or child_sections >= 1 or has_section_header):
        return True
    if child_sections >= 1:
        return True
    # Generic multi-level module/flow/content container: wider than a mobile screen or has a Section Header
    # and contains at least one mobile screen frame nested inside child containers.
    if w > 650.0 or w == 0.0 or has_section_header or name.lower() in _LAYOUT_WRAPPER_NAMES:
        nested = _contains_mobile_screen_descendant(node, max_depth=5)
        if nested >= 2 or (nested >= 1 and (has_section_header or w > 650.0 or name.lower() in _LAYOUT_WRAPPER_NAMES)):
            return True
    return False


def _visual_sort_key(node: dict[str, Any], idx: int, *, row_band: float = 250.0) -> tuple[float, float, int]:
    b = _box_of(node)
    if not b:
        return (1e9, 1e9, idx)
    return (round(b["y"] / row_band), b["x"], idx)


def _unwrap_screen_card(frame: dict[str, Any]) -> tuple[dict[str, Any], str | None, str | None]:
    """If a screen node is a card wrapper (Screen Name + Screen viewport + Notes), unwrap it cleanly.

    Returns (viewport_node, canonical_screen_name_or_None, design_notes_or_None).
    """
    children = [c for c in frame.get("children") or [] if isinstance(c, dict) and not _is_hidden_node(c)]
    if not children:
        return frame, None, None

    card_title: str | None = None
    notes_parts: list[str] = []
    named_screen_child: dict[str, Any] | None = None
    mobile_child: dict[str, Any] | None = None

    for ch in children:
        cname = (ch.get("name") or "").strip().lower()
        ctype = ch.get("type")
        if ctype == "TEXT" and cname in _SCREEN_CARD_TITLE_NAMES:
            txt = re.sub(r"\s+", " ", str(ch.get("characters") or "")).strip()
            if txt and not card_title:
                card_title = txt
            continue
        if ctype == "TEXT" and cname in _SCREEN_CARD_NOTES_NAMES:
            txt = str(ch.get("characters") or "").strip()
            if txt:
                notes_parts.append(txt)
            continue
        if ctype in _SCREEN_CONTAINER_TYPES:
            if cname == "screen" or cname.startswith("screen "):
                named_screen_child = ch
            else:
                b = _box_of(ch)
                if b and 240.0 <= b["width"] <= 650.0 and 400.0 <= b["height"] <= 1650.0:
                    if mobile_child is None:
                        mobile_child = ch

    if (card_title or notes_parts) and (named_screen_child or mobile_child):
        viewport = named_screen_child or mobile_child or frame
        notes_str = "\n\n".join(notes_parts) if notes_parts else None
        return viewport, card_title, notes_str
    return frame, None, None


def classify_figma_node(node: dict[str, Any]) -> dict[str, Any]:
    """Deterministically classify a Figma node before ingestion.

    Categories: application_screen | screen_container | navigation_documentation | component | design_metadata.
    """
    ntype = str(node.get("type") or "")
    name = (node.get("name") or "").strip()
    if _is_navigation_documentation_node(node):
        children = [c for c in node.get("children") or [] if isinstance(c, dict)]
        arrows = sum(1 for c in children if _is_visual_arrow_frame(c) or c.get("type") == "CONNECTOR")
        return {
            "nodeId": str(node.get("id") or ""),
            "name": name,
            "figmaType": ntype,
            "classification": "navigation_documentation",
            "reason": "Navigation documentation / labeled route overlay container (not a mobile screen).",
            "childScreenCount": 0,
            "routeCandidateCount": arrows,
        }
    if _is_non_screen_frame(name) or ntype in _LEAF_METADATA_TYPES or _is_visual_arrow_frame(node):
        return {
            "nodeId": str(node.get("id") or ""),
            "name": name,
            "figmaType": ntype,
            "classification": "design_metadata",
            "reason": "Design metadata, cover/style-guide frame, or non-screen primitive.",
            "childScreenCount": 0,
            "routeCandidateCount": 0,
        }
    if ntype == "COMPONENT_SET":
        return {
            "nodeId": str(node.get("id") or ""),
            "name": name,
            "figmaType": ntype,
            "classification": "component",
            "reason": "Component set (design system variant group).",
            "childScreenCount": 0,
            "routeCandidateCount": 0,
        }
    if _is_screen_container_frame(node):
        nested_screens = len(_iter_testable_screen_frames(node))
        nested_docs = len(_find_documentation_nodes_in(node))
        return {
            "nodeId": str(node.get("id") or ""),
            "name": name,
            "figmaType": ntype,
            "classification": "screen_container",
            "reason": f"Container holding {nested_screens} mobile screen frame(s) and {nested_docs} navigation documentation overlay(s).",
            "childScreenCount": nested_screens,
            "routeCandidateCount": 0,
        }
    if ntype == "COMPONENT" and not _looks_like_mobile_screen_frame(node):
        return {
            "nodeId": str(node.get("id") or ""),
            "name": name,
            "figmaType": ntype,
            "classification": "component",
            "reason": "Reusable UI component definition (not a full mobile screen).",
            "childScreenCount": 0,
            "routeCandidateCount": 0,
        }
    if ntype in _SCREEN_CONTAINER_TYPES:
        return {
            "nodeId": str(node.get("id") or ""),
            "name": name,
            "figmaType": ntype,
            "classification": "application_screen",
            "reason": "Application screen frame.",
            "childScreenCount": 1,
            "routeCandidateCount": 0,
        }
    return {
        "nodeId": str(node.get("id") or ""),
        "name": name,
        "figmaType": ntype,
        "classification": "design_metadata",
        "reason": f"Unsupported node type '{ntype}' for screen ingestion.",
        "childScreenCount": 0,
        "routeCandidateCount": 0,
    }


def _is_testable_screen_frame(node: dict[str, Any]) -> bool:
    """Top-level frame that represents a visible app screen/state (doc maps, chrome, hidden & non-screens excluded)."""
    if node.get("visible") is False:
        return False
    if node.get("type") not in _SCREEN_CONTAINER_TYPES:
        return False
    name = (node.get("name") or "").strip()
    if _is_navigation_documentation_node(node) or _is_non_screen_frame(name) or _is_visual_arrow_frame(node):
        return False
    if node.get("type") == "COMPONENT_SET":
        return False
    if _has_non_mobile_chrome_bounds(node):
        return False
    return True


def _iter_top_level_frames(page: dict[str, Any]) -> list[dict[str, Any]]:
    """Recursively flatten sections, groups, and multi-screen container frames while preserving doc overlays."""
    out: list[dict[str, Any]] = []
    for child in page.get("children") or []:
        if not isinstance(child, dict):
            continue
        if _is_hidden_node(child):
            continue
        if _is_section_header_node(child):
            continue
        if _is_navigation_documentation_node(child):
            out.append(child)
            continue
        if child.get("type") in _GROUPING_TYPES or _is_screen_container_frame(child):
            out.extend(_iter_top_level_frames(child))
            continue
        out.append(child)
    return out


def _container_header_child(node: dict[str, Any]) -> dict[str, Any] | None:
    for ch in node.get("children") or []:
        if isinstance(ch, dict) and _is_section_header_node(ch):
            return ch
    return None


def _iter_hierarchical_frames(
    container: dict[str, Any],
    *,
    excluded: list[dict[str, Any]],
    module_name: str | None = None,
    module_node_id: str | None = None,
    flow_name: str | None = None,
    flow_node_id: str | None = None,
    flow_order: int | None = None,
    release_tag: str | None = None,
    flow_counter: list[int] | None = None,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Recursively walk a page/module/flow container preserving Project → Module → Flow → Screen hierarchy.

    Returns list of (screen_or_doc_node, hierarchy_context) in exact Figma visual order.
    Never hardcodes module names, flow names, node IDs, or screen counts.
    """
    if flow_counter is None:
        flow_counter = [0]

    raw_children = [c for c in container.get("children") or [] if isinstance(c, dict)]
    if not raw_children:
        return []

    # Partition visible children vs hidden/header children
    visible_children: list[tuple[int, dict[str, Any]]] = []
    for idx, ch in enumerate(raw_children):
        if _is_hidden_node(ch):
            excluded.append(
                {
                    "id": str(ch.get("id") or ""),
                    "name": ch.get("name"),
                    "classification": "hidden_or_obsolete",
                    "reason": "hidden_or_obsolete",
                    "moduleName": module_name,
                    "flowName": flow_name,
                }
            )
            continue
        if _is_section_header_node(ch):
            excluded.append(
                {
                    "id": str(ch.get("id") or ""),
                    "name": ch.get("name"),
                    "classification": "design_metadata",
                    "reason": "section_header",
                    "moduleName": module_name,
                    "flowName": flow_name,
                }
            )
            continue
        visible_children.append((idx, ch))

    # Sort visually: top-to-bottom for flow containers, row-banded left-to-right for screens
    all_containers = all(
        ch.get("type") in _GROUPING_TYPES or _is_screen_container_frame(ch)
        for _, ch in visible_children
    )
    if all_containers and len(visible_children) > 1:
        visible_children.sort(key=lambda pair: _visual_sort_key(pair[1], pair[0], row_band=400.0))
    elif len(visible_children) > 1:
        visible_children.sort(key=lambda pair: _visual_sort_key(pair[1], pair[0], row_band=250.0))

    results: list[tuple[dict[str, Any], dict[str, Any]]] = []
    screen_seq = 0
    for _, child in visible_children:
        if _is_navigation_documentation_node(child):
            results.append(
                (
                    child,
                    {
                        "moduleName": module_name,
                        "moduleNodeId": module_node_id,
                        "flowName": flow_name,
                        "flowNodeId": flow_node_id,
                        "flowOrder": flow_order,
                        "releaseTag": release_tag,
                    },
                )
            )
            continue

        if child.get("type") in _GROUPING_TYPES or _is_screen_container_frame(child):
            cname = (child.get("name") or "").strip()
            cid = str(child.get("id") or "")
            header = _container_header_child(child)
            header_title, header_release = _extract_section_header_meta(header) if header else (None, None)
            effective_label = header_title or (cname if cname.lower() not in _LAYOUT_WRAPPER_NAMES else None)

            # Check if this container holds child containers that themselves have headers or are sections (Module level)
            sub_containers = [
                sc
                for sc in child.get("children") or []
                if isinstance(sc, dict)
                and not _is_hidden_node(sc)
                and not _is_section_header_node(sc)
                and (sc.get("type") in _GROUPING_TYPES or _is_screen_container_frame(sc))
            ]
            has_child_flows = any(
                _container_header_child(sc) is not None or sc.get("type") == "SECTION"
                for sc in sub_containers
            )

            next_mod_name = module_name
            next_mod_id = module_node_id
            next_flow_name = flow_name
            next_flow_id = flow_node_id
            next_flow_order = flow_order
            next_release = header_release or release_tag

            if has_child_flows and module_name is None and effective_label:
                next_mod_name = effective_label
                next_mod_id = cid
            elif (header is not None or child.get("type") == "SECTION") and effective_label:
                flow_counter[0] += 1
                next_flow_name = effective_label
                next_flow_id = cid
                next_flow_order = flow_counter[0]
            elif module_name is None and child.get("type") == "FRAME" and effective_label and not flow_name:
                # Top-level board without explicit header
                if len(sub_containers) >= 2:
                    next_mod_name = effective_label
                    next_mod_id = cid
                else:
                    flow_counter[0] += 1
                    next_flow_name = effective_label
                    next_flow_id = cid
                    next_flow_order = flow_counter[0]

            results.extend(
                _iter_hierarchical_frames(
                    child,
                    excluded=excluded,
                    module_name=next_mod_name,
                    module_node_id=next_mod_id,
                    flow_name=next_flow_name,
                    flow_node_id=next_flow_id,
                    flow_order=next_flow_order,
                    release_tag=next_release,
                    flow_counter=flow_counter,
                )
            )
            continue

        screen_seq += 1
        results.append(
            (
                child,
                {
                    "moduleName": module_name,
                    "moduleNodeId": module_node_id,
                    "flowName": flow_name,
                    "flowNodeId": flow_node_id,
                    "flowOrder": flow_order,
                    "screenOrder": screen_seq,
                    "releaseTag": release_tag,
                },
            )
        )
    return results


def _iter_testable_screen_frames(container: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in _iter_top_level_frames(container) if _is_testable_screen_frame(c)]


def _find_documentation_nodes_in(container: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for child in container.get("children") or []:
        if not isinstance(child, dict):
            continue
        if _is_navigation_documentation_node(child):
            out.append(child)
            continue
        if child.get("type") in _GROUPING_TYPES or _is_screen_container_frame(child):
            out.extend(_find_documentation_nodes_in(child))
    return out


def collect_testable_screen_nodes(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Top-level screen frames on every page (sections/groups flattened); excludes documentation maps."""
    screens: list[dict[str, Any]] = []
    for page in document.get("children") or []:
        if not isinstance(page, dict) or page.get("type") != "CANVAS":
            continue
        for child in _iter_top_level_frames(page):
            if _is_testable_screen_frame(child):
                screens.append(child)
    return screens


def _tid_from_name(name: str | None) -> str | None:
    """Extract exact TestID from Figma layer name, preserving capitalization, spaces & special chars."""
    if not name:
        return None
    match = _TID_RE.search(name)
    if not match:
        return None
    raw = match.group(1).strip()
    return f"tid:{raw}" if raw else None


def _annotation_texts(node: dict[str, Any]) -> list[str]:
    """Collect Dev Mode annotation labels (REST `annotations`) and related note fields."""
    texts: list[str] = []
    for ann in node.get("annotations") or []:
        if not isinstance(ann, dict):
            continue
        for key in ("label", "labelMarkdown"):
            val = ann.get(key)
            if isinstance(val, str) and val.strip():
                texts.append(val.strip())
    for key in ("description", "devStatus"):
        val = node.get(key)
        if isinstance(val, str) and val.strip():
            texts.append(val.strip())
        elif isinstance(val, dict):
            desc = val.get("description")
            if isinstance(desc, str) and desc.strip():
                texts.append(desc.strip())
    props = node.get("componentProperties")
    if isinstance(props, dict):
        for prop in props.values():
            if isinstance(prop, dict):
                val = prop.get("value")
                if isinstance(val, str) and "automation" in val.lower():
                    texts.append(val.strip())
    return texts


def extract_automation_id_from_text(text: str | None) -> tuple[str | None, str | None]:
    """Return (exact_automation_id, source_snippet) from agreed 'Automation ID: …' format."""
    if not text or not isinstance(text, str):
        return None, None
    match = _AUTOMATION_ID_RE.search(text)
    if not match:
        return None, None
    raw = match.group(1).strip()
    if not raw:
        return None, None
    # Never treat Figma node IDs as Automation IDs.
    if re.fullmatch(r"I?\d+:\d+(;\d+:\d+)*", raw):
        return None, None
    snippet = text[max(0, match.start() - 0) : match.end()].strip()
    return raw, snippet


def _automation_id_from_node(node: dict[str, Any]) -> tuple[str | None, str | None]:
    """Prefer native annotations; also accept the format in layer name / description."""
    for text in _annotation_texts(node):
        aid, src = extract_automation_id_from_text(text)
        if aid:
            return aid, src or text[:200]
    name = node.get("name") or ""
    aid, src = extract_automation_id_from_text(name)
    if aid:
        return aid, src
    return None, None


def _a11y_from_node(node: dict[str, Any]) -> str | None:
    """Extract exact accessibility ID from Figma layer name or component properties without altering case/chars."""
    name = node.get("name") or ""
    match = _A11Y_RE.search(name)
    if match:
        raw = match.group(1).strip()
        if raw:
            return raw
    props = node.get("componentProperties")
    if isinstance(props, dict):
        for key, prop in props.items():
            if not isinstance(prop, dict):
                continue
            if re.search(r"accessib|a11y|test[_ ]?id", str(key), re.IGNORECASE):
                value = prop.get("value")
                if isinstance(value, str) and value.strip():
                    return value.strip()
    return None


_SNAKE_ID_3PLUS_RE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+){2,}$")
_SNAKE_ID_2SEG_RE = re.compile(r"^[a-z][a-z0-9]*_[a-z0-9]+$")
_FIGMA_AUTO_LAYER_RE = re.compile(
    r"^(?:frame|group|vector|rectangle|ellipse|line|star|polygon|image|instance|component|section|slice|text|layer|shape|mask|bg|background|spacer|divider|union|subtract|intersect|exclude)(?:_\d+)+$"
)
_IGNORED_GENERIC_SNAKE = frozenset(
    {
        "auto_layout",
        "status_bar",
        "home_indicator",
        "safe_area",
        "screen_viewport",
        "top_bar",
        "bottom_bar",
        "nav_bar",
        "tab_bar",
        "scroll_view",
        "content_area",
    }
)
_UI_TOKEN_SEGMENTS = frozenset(
    {
        "btn", "button", "cta", "field", "input", "textbox", "link", "toggle", "switch",
        "checkbox", "radio", "tab", "screen", "page", "view", "modal", "dialog", "sheet",
        "card", "banner", "header", "footer", "title", "subtitle", "label", "text", "copy",
        "error", "validation", "alert", "toast", "icon", "img", "image", "logo", "avatar",
        "nav", "bar", "menu", "list", "item", "row", "cell", "container", "wrapper", "form",
        "section", "overlay", "badge", "chip", "dropdown", "select", "picker", "slider",
        "stepper", "progress", "loader", "spinner", "back", "close", "submit", "cancel",
        "next", "skip", "login", "signup", "logout", "search", "filter", "sort", "share",
    }
)
_SCREEN_SUFFIXES = ("_screen", "_page", "_view", "_activity", "_fragment")
_CONTAINER_SUFFIXES = (
    "_container", "_wrapper", "_section", "_form", "_card", "_group", "_list", "_grid",
    "_sheet", "_modal", "_dialog", "_overlay", "_drawer", "_bar", "_header", "_footer",
    "_nav", "_toolbar", "_panel", "_row", "_col", "_box", "_layout",
)


def layer_name_automation_id(name: str | None) -> str | None:
    """Detect exact developer/QA snake_case automation IDs used directly as Figma layer names.

    Works with read-only Figma REST responses without requiring Dev Mode or tid:/a11y: prefixes.
    Preserves the exact verbatim layer name; rejects Figma auto-generated names and node IDs.
    """
    if not name or not isinstance(name, str):
        return None
    raw = name.strip()
    if not raw or len(raw) < 4 or len(raw) > 128:
        return None
    if raw in _IGNORED_GENERIC_SNAKE or _FIGMA_AUTO_LAYER_RE.match(raw):
        return None
    if _SNAKE_ID_3PLUS_RE.match(raw):
        return raw
    if _SNAKE_ID_2SEG_RE.match(raw):
        parts = raw.split("_")
        if parts[0] in _UI_TOKEN_SEGMENTS or parts[-1] in _UI_TOKEN_SEGMENTS:
            return raw
    return None


def classify_locator_scope(
    locator_id: str | None,
    node: dict[str, Any] | None = None,
    *,
    depth: int = 1,
) -> str | None:
    """Distinguish screen_id, container_id, and element_id deterministically."""
    if not locator_id:
        return None
    low = locator_id.strip().lower()
    if depth == 0 or low.endswith(_SCREEN_SUFFIXES):
        return "screen_id"
    if low.endswith(_CONTAINER_SUFFIXES):
        return "container_id"
    return "element_id"


def _locator_fields_from_node(node: dict[str, Any], *, depth: int = 1) -> dict[str, Any]:
    """Resolve locator candidates. Priority: Automation ID annotation > tid: > a11y > exact layer-name QA ID.

    Never invents values. Never uses Figma node IDs as Appium locator values.
    """
    automation_id, source_annotation = _automation_id_from_node(node)
    tid = _tid_from_name(node.get("name"))
    a11y = _a11y_from_node(node)
    layer_id = layer_name_automation_id(node.get("name"))
    locator_id = automation_id or tid or a11y or layer_id
    locator_scope = classify_locator_scope(locator_id, node, depth=depth)
    return {
        "automationId": automation_id,
        "sourceAnnotation": source_annotation,
        "testId": tid,
        "accessibilityId": a11y,
        "layerNameId": layer_id,
        "locatorId": locator_id,
        "locatorScope": locator_scope,
        "locatorSource": (
            "automation_id_annotation"
            if automation_id
            else (
                "tid_layer_name"
                if tid
                else ("accessibility_id" if a11y else ("layer_name_id" if layer_id else None))
            )
        ),
    }


def normalize_figma_node_id(node_id: Any) -> str | None:
    """Normalize Figma node IDs (e.g. '2-2' -> '2:2', strip whitespace) without inventing IDs."""
    if node_id is None:
        return None
    raw = str(node_id).strip()
    if not raw:
        return None
    if ":" not in raw and re.fullmatch(r"\d+-\d+", raw):
        return raw.replace("-", ":", 1)
    return raw


def _role_for(node: dict[str, Any], tid: str | None, *, locator_scope: str | None = None) -> str:
    if locator_scope == "screen_id":
        return "screen"
    if locator_scope == "container_id":
        return "container"
    ntype = node.get("type")
    has_interaction = bool(node.get("interactions") or node.get("reactions") or node.get("transitionNodeID"))
    # Layout wrapper frames literally named "Buttons" / "Actions" with children are containers, not buttons.
    norm_nm = (node.get("name") or "").strip().lower()
    if (
        not tid
        and not has_interaction
        and ntype in {"FRAME", "GROUP", "INSTANCE", "COMPONENT"}
        and bool(node.get("children"))
        and norm_nm in {"buttons", "button group", "cta group", "actions", "button container", "button bar"}
    ):
        return "container"
    # Plain TEXT captions without an Automation ID / tid or prototype interaction must not be
    # misclassified as interactive gesture regions or buttons (e.g. "Swipe left" diagram labels).
    if ntype == "TEXT" and not tid and not has_interaction:
        low_name = f" {(node.get('name') or '').lower()} "
        if any(h in low_name for h in ("error", "validation", "helper", "alert")):
            return "validation"
        return "text"
    # Check structured snake_case tokens first for accurate semantic role
    if tid:
        toks = set(re.split(r"[^a-z0-9]+", tid.lower()))
        if toks & {"field", "input", "textbox"}:
            return "input"
        if toks & {"toggle", "switch"}:
            return "toggle"
        if toks & {"checkbox", "radio"}:
            return "checkbox"
        if toks & {"link"}:
            return "link"
        if toks & {"btn", "button", "cta"}:
            return "button"
        if toks & {"tab"}:
            return "tab"
        if toks & {"error", "validation", "alert"}:
            return "validation"
    haystack = f" {(tid or '').lower()} {(node.get('name') or '').lower()} "
    for role, hints in _ROLE_HINTS:
        if any(h in haystack for h in hints):
            return role
    if ntype == "TEXT":
        return "text"
    if has_interaction:
        return "button"
    if ntype in {"RECTANGLE", "ELLIPSE", "VECTOR", "LINE", "STAR", "POLYGON", "BOOLEAN_OPERATION"}:
        return "shape"
    return "container" if ntype in {"FRAME", "GROUP", "INSTANCE", "COMPONENT"} else "other"


# ---------------------------------------------------------------------------
# Prototype interactions (REST `interactions` + Plugin `reactions` + legacy `transitionNodeID`)
# ---------------------------------------------------------------------------


def _raw_interaction_entries(node: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Read both Figma REST API `interactions` and Plugin API `reactions` without dropping either."""
    entries: list[tuple[str, dict[str, Any]]] = []
    for item in node.get("interactions") or []:
        if isinstance(item, dict):
            entries.append(("rest_interactions", item))
    for item in node.get("reactions") or []:
        if isinstance(item, dict):
            entries.append(("plugin_reactions", item))
    return entries


def _action_entries(reaction: dict[str, Any]) -> list[dict[str, Any]]:
    actions = reaction.get("actions")
    if isinstance(actions, list) and actions:
        return [a for a in actions if isinstance(a, dict)]
    action = reaction.get("action")
    if isinstance(action, dict):
        return [action]
    return []


def _flatten_actions(actions: list[dict[str, Any]], *, conditional: bool = False) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for action in actions:
        if action.get("type") == "CONDITIONAL":
            for block in action.get("conditionalBlocks") or []:
                if isinstance(block, dict):
                    cond_expr = block.get("condition")
                    for sub in _flatten_actions(
                        [a for a in block.get("actions") or [] if isinstance(a, dict)], conditional=True
                    ):
                        if cond_expr is not None and "_condition" not in sub:
                            sub["_condition"] = cond_expr
                        out.append(sub)
            continue
        row = dict(action)
        if conditional:
            row["_conditional"] = True
        out.append(row)
    return out


def _interactions_for(node: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen_sigs: set[tuple[Any, ...]] = set()
    for schema_source, reaction in _raw_interaction_entries(node):
        trigger = reaction.get("trigger") or {}
        trigger_type = trigger.get("type") if isinstance(trigger, dict) else trigger
        timeout_ms = trigger.get("timeout") if isinstance(trigger, dict) else None
        for action in _flatten_actions(_action_entries(reaction)):
            raw_dest = action.get("destinationId") or action.get("transitionNodeID") or action.get("transitionNodeId")
            dest = normalize_figma_node_id(raw_dest)
            transition = action.get("transition")
            trans_type = transition.get("type") if isinstance(transition, dict) else transition
            trans_dir = transition.get("direction") if isinstance(transition, dict) else None
            trans_dur = transition.get("duration") if isinstance(transition, dict) else None
            sig = (trigger_type, action.get("type"), action.get("navigation"), dest, trans_type, trans_dir)
            if sig in seen_sigs:
                continue
            seen_sigs.add(sig)
            out.append(
                {
                    "schemaSource": schema_source,
                    "trigger": trigger_type,
                    "triggerTimeout": timeout_ms,
                    "actionType": action.get("type"),
                    "navigation": action.get("navigation"),
                    "destinationNodeId": dest,
                    "transition": trans_type,
                    "direction": trans_dir,  # Only set when Figma explicitly provides direction; never assumed
                    "duration": trans_dur,
                    "overlay": action.get("navigation") in {"OVERLAY", "SWAP_OVERLAY", "OPEN_OVERLAY", "CLOSE_OVERLAY"},
                    "back": action.get("type") == "BACK" or action.get("navigation") == "BACK",
                    "close": action.get("type") == "CLOSE" or action.get("navigation") in {"CLOSE", "CLOSE_OVERLAY"},
                    "stateChange": action.get("navigation") == "CHANGE_TO" or action.get("type") == "SET_VARIABLE",
                    "conditional": bool(action.get("_conditional")),
                    "condition": action.get("_condition"),
                    "url": action.get("url"),
                }
            )
    legacy_dest = normalize_figma_node_id(node.get("transitionNodeID"))
    if legacy_dest:
        sig = ("ON_CLICK", "NODE", "NAVIGATE", legacy_dest, None, None)
        if not any(x.get("destinationNodeId") == legacy_dest for x in out) and sig not in seen_sigs:
            out.append(
                {
                    "schemaSource": "legacy_transitionNodeID",
                    "trigger": "ON_CLICK",
                    "triggerTimeout": None,
                    "actionType": "NODE",
                    "navigation": "NAVIGATE",
                    "destinationNodeId": legacy_dest,
                    "transition": None,
                    "direction": None,
                    "duration": node.get("transitionDuration"),
                    "overlay": False,
                    "back": False,
                    "close": False,
                    "stateChange": False,
                    "conditional": False,
                    "condition": None,
                    "url": None,
                    "legacy": True,
                }
            )
    # Deduplicate: if a trigger on this node has an explicit destinationNodeId, drop ghost entries with dest=None
    has_dest_triggers = {x.get("trigger") for x in out if x.get("destinationNodeId")}
    if has_dest_triggers:
        out = [
            x for x in out
            if x.get("destinationNodeId")
            or x.get("back")
            or x.get("close")
            or x.get("stateChange")
            or x.get("trigger") not in has_dest_triggers
        ]
    return out


# ---------------------------------------------------------------------------
# Screen / element extraction
# ---------------------------------------------------------------------------


def _first_text(node: dict[str, Any]) -> str | None:
    if node.get("type") == "TEXT" and node.get("characters"):
        return str(node.get("characters"))
    for child in node.get("children") or []:
        if isinstance(child, dict):
            found = _first_text(child)
            if found:
                return found
    return None


def _extract_screen(
    frame: dict[str, Any],
    *,
    page_name: str | None,
    parent_screen_id: str | None,
    node_to_screen: dict[str, str],
    hierarchy: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Walk one screen frame. Returns (screen rows incl. nested sub-screens, id report for this screen)."""
    screen_id = str(frame.get("id") or "")
    viewport_node, card_title, design_notes = _unwrap_screen_card(frame)
    viewport_id = str(viewport_node.get("id") or screen_id)
    node_to_screen[screen_id] = screen_id
    node_to_screen[viewport_id] = screen_id

    elements: list[dict[str, Any]] = []
    by_locator: dict[str, dict[str, Any]] = {}
    duplicates: dict[str, list[str]] = {}
    missing: list[dict[str, Any]] = []
    sub_rows: list[dict[str, Any]] = []
    transitions: list[dict[str, Any]] = []

    def walk(node: dict[str, Any], path: list[str], parent_locator: str | None, depth: int) -> None:
        if depth > 0 and _is_hidden_node(node):
            return
        node_id = str(node.get("id") or "")
        node_to_screen[node_id] = screen_id
        name = node.get("name") or ""
        if depth > 0 and node.get("type") in _SCREEN_CONTAINER_TYPES and _SUBSCREEN_RE.match(name.strip()):
            rows, _rep = _extract_screen(
                node,
                page_name=page_name,
                parent_screen_id=screen_id,
                node_to_screen=node_to_screen,
                hierarchy=hierarchy,
            )
            sub_rows.extend(rows)
            return
        loc = _locator_fields_from_node(node, depth=depth)
        tid = loc["testId"]
        a11y = loc["accessibilityId"]
        locator_id = loc["locatorId"]
        locator_scope = loc["locatorScope"]
        role = _role_for(node, tid or locator_id, locator_scope=locator_scope)
        interactions = _interactions_for(node)
        is_text = node.get("type") == "TEXT"
        interactive = role in _INTERACTIVE_ROLES or bool(interactions)
        text_value = node.get("characters") if is_text else None
        is_instance = node.get("type") == "INSTANCE"
        if depth > 0 or locator_id:
            merge_target = by_locator.get(parent_locator) if parent_locator else None
            inside_leaf = (
                depth > 0
                and locator_id is None
                and merge_target is not None
                and merge_target.get("role") not in {"container", "screen"}
                and merge_target.get("locatorScope") not in {"screen_id", "container_id"}
            )
            if inside_leaf:
                if text_value and not merge_target.get("text"):
                    merge_target["text"] = text_value
                    merge_target["expected_copy"] = text_value
                if interactions and not merge_target.get("interactions"):
                    merge_target["interactions"] = interactions
                    merge_target["interactive"] = True
            elif locator_id or (depth > 0 and (interactive or is_text)):
                if locator_id and locator_id in by_locator:
                    duplicates.setdefault(locator_id, [by_locator[locator_id]["id"]]).append(node_id)
                row = {
                    "id": node_id,
                    "name": name,
                    "type": node.get("type"),
                    "role": role,
                    "locatorId": locator_id,
                    "locatorScope": locator_scope,
                    "testId": tid,
                    "accessibilityId": a11y,
                    "automationId": loc["automationId"],
                    "sourceAnnotation": loc["sourceAnnotation"],
                    "locatorSource": loc["locatorSource"],
                    "isComponentInstance": is_instance,
                    "componentId": node.get("componentId"),
                    "text": text_value or (_first_text(node) if locator_id and not is_text and locator_scope == "element_id" else None),
                    "visible": node.get("visible", True),
                    "bounds": node.get("absoluteBoundingBox"),
                    "interactive": interactive,
                    "interactions": interactions,
                    "parentLocatorId": parent_locator,
                    "path": "/".join([*path, name])[:512],
                    "parentHierarchy": list(path),
                }
                row["expected_copy"] = row["text"]
                if is_instance and not locator_id and interactive:
                    row["nestedMappingStatus"] = "annotation_missing_on_instance"
                elements.append(row)
                if locator_id:
                    by_locator.setdefault(locator_id, row)
                elif interactive:
                    missing.append(
                        {
                            "screenId": screen_id,
                            "nodeId": node_id,
                            "name": name,
                            "role": role,
                            "type": node.get("type"),
                            "isComponentInstance": is_instance,
                        }
                    )
            for ix in interactions:
                transitions.append(
                    {
                        "id": f"reaction-{screen_id}-{node_id}-{len(transitions)}",
                        "kind": "reaction",
                        "schemaSource": ix.get("schemaSource"),
                        "sourceNodeId": node_id,
                        "sourceName": name,
                        "sourceLocatorId": locator_id,
                        "sourceScreenId": screen_id,
                        "sourceScreenName": frame.get("name"),
                        "destinationNodeId": ix.get("destinationNodeId"),
                        "trigger": {"type": ix.get("trigger"), "timeout": ix.get("triggerTimeout")},
                        "action": {"type": ix.get("actionType"), "navigation": ix.get("navigation")},
                        "navigation": ix.get("navigation"),
                        "transition": ix.get("transition"),
                        "direction": ix.get("direction"),
                        "duration": ix.get("duration"),
                        "overlay": bool(ix.get("overlay")),
                        "back": bool(ix.get("back")),
                        "close": bool(ix.get("close")),
                        "conditional": ix.get("conditional"),
                        "condition": ix.get("condition"),
                    }
                )
        else:
            for ix in interactions:
                transitions.append(
                    {
                        "id": f"reaction-{screen_id}-{node_id}-{len(transitions)}",
                        "kind": "reaction",
                        "schemaSource": ix.get("schemaSource"),
                        "sourceNodeId": node_id,
                        "sourceName": name,
                        "sourceLocatorId": None,
                        "sourceScreenId": screen_id,
                        "sourceScreenName": frame.get("name"),
                        "destinationNodeId": ix.get("destinationNodeId"),
                        "trigger": {"type": ix.get("trigger"), "timeout": ix.get("triggerTimeout")},
                        "action": {"type": ix.get("actionType"), "navigation": ix.get("navigation")},
                        "navigation": ix.get("navigation"),
                        "transition": ix.get("transition"),
                        "direction": ix.get("direction"),
                        "duration": ix.get("duration"),
                        "overlay": bool(ix.get("overlay")),
                        "back": bool(ix.get("back")),
                        "close": bool(ix.get("close")),
                        "conditional": ix.get("conditional"),
                        "condition": ix.get("condition"),
                    }
                )
        next_parent = locator_id or parent_locator
        for child in node.get("children") or []:
            if isinstance(child, dict):
                walk(child, [*path, name] if depth > 0 else [], next_parent, depth + 1)

    walk(viewport_node, [], None, 0)
    # Also capture any prototype transitions attached directly to the outer card wrapper
    if viewport_node is not frame:
        for ix in _interactions_for(frame):
            transitions.append(
                {
                    "id": f"reaction-{screen_id}-{screen_id}-{len(transitions)}",
                    "kind": "reaction",
                    "schemaSource": ix.get("schemaSource"),
                    "sourceNodeId": screen_id,
                    "sourceName": card_title or frame.get("name"),
                    "sourceLocatorId": None,
                    "sourceScreenId": screen_id,
                    "sourceScreenName": card_title or frame.get("name"),
                    "destinationNodeId": ix.get("destinationNodeId"),
                    "trigger": {"type": ix.get("trigger"), "timeout": ix.get("triggerTimeout")},
                    "action": {"type": ix.get("actionType"), "navigation": ix.get("navigation")},
                    "navigation": ix.get("navigation"),
                    "transition": ix.get("transition"),
                    "direction": ix.get("direction"),
                    "duration": ix.get("duration"),
                    "overlay": bool(ix.get("overlay")),
                    "back": bool(ix.get("back")),
                    "close": bool(ix.get("close")),
                    "conditional": ix.get("conditional"),
                    "condition": ix.get("condition"),
                }
            )

    wrapper_name = frame.get("name")
    name = card_title or wrapper_name
    hier = hierarchy or {}
    from app.services.screen_naming import classify_screen_name

    naming = classify_screen_name(
        name,
        page_name=page_name,
        section_name=hier.get("flowName") or hier.get("moduleName"),
    )
    fingerprint_src = json.dumps(
        {
            "id": screen_id,
            "name": name,
            "flow": hier.get("flowName"),
            "locators": sorted(e["locatorId"] for e in elements if e.get("locatorId")),
            "elements": len(elements),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    classification = (
        "sub_screen"
        if parent_screen_id
        else ("screen_state_frame" if _SCREEN_FRAME_RE.match((name or "").strip()) else "frame")
    )
    row = {
        "id": screen_id,
        "name": name,
        "wrapperName": wrapper_name if wrapper_name != name else None,
        "viewportNodeId": viewport_id if viewport_id != screen_id else None,
        "originalName": naming["original_name"],
        "displayName": naming["display_name"],
        "functionalModule": naming["functional_module"],
        "moduleStatus": naming["module_status"],
        "moduleConfidence": naming["module_confidence"],
        "moduleName": hier.get("moduleName"),
        "moduleNodeId": hier.get("moduleNodeId"),
        "flowName": hier.get("flowName"),
        "flowNodeId": hier.get("flowNodeId"),
        "flowOrder": hier.get("flowOrder"),
        "screenOrder": hier.get("screenOrder"),
        "releaseTag": hier.get("releaseTag"),
        "designNotes": design_notes,
        "code": screen_id,
        "rawFigmaNodeId": screen_id,
        "figmaNodeId": screen_id,
        "classification": classification,
        "parentScreenId": parent_screen_id,
        "pageName": page_name,
        "components": elements,
        "bounds": viewport_node.get("absoluteBoundingBox") or frame.get("absoluteBoundingBox") or None,
        "contentHash": hashlib.sha256(fingerprint_src.encode("utf-8")).hexdigest(),
        "prototypeTransitions": transitions,
        "prototype_links": transitions,
    }
    report = {
        "screenId": screen_id,
        "duplicates": [{"screenId": screen_id, "locatorId": k, "nodeIds": v} for k, v in duplicates.items()],
        "missing": missing,
    }
    row["idReport"] = report
    return [row, *sub_rows], report


# ---------------------------------------------------------------------------
# Documentation / navigation map (navigation source only)
# ---------------------------------------------------------------------------


def _find_documentation_map_frames(document: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for page in document.get("children") or []:
        if not isinstance(page, dict):
            continue
        out.extend(_find_documentation_nodes_in(page))
    return out


def _box_of(node: dict[str, Any]) -> dict[str, float] | None:
    raw = node.get("absoluteBoundingBox")
    if not isinstance(raw, dict):
        return None
    try:
        return {
            "x": float(raw["x"]),
            "y": float(raw["y"]),
            "width": float(raw.get("width") or 0.0),
            "height": float(raw.get("height") or 0.0),
        }
    except (KeyError, TypeError, ValueError):
        return None


def _box_center(box: dict[str, float]) -> tuple[float, float]:
    return box["x"] + box["width"] / 2.0, box["y"] + box["height"] / 2.0


def _point_to_box_distance(px: float, py: float, box: dict[str, float]) -> float:
    dx = max(box["x"] - px, 0.0, px - (box["x"] + box["width"]))
    dy = max(box["y"] - py, 0.0, py - (box["y"] + box["height"]))
    return (dx * dx + dy * dy) ** 0.5


def _parse_route_name_hints(connector_name: str | None) -> tuple[str | None, str | None]:
    """Extract optional source/destination hints from connector names without inventing links."""
    raw = (connector_name or "").strip()
    if not raw:
        return None, None
    # Strip trailing descriptor after middle dot (e.g. "ON_06E → ON_02G · Tap Privacy Policy")
    head = raw.split("·", 1)[0].strip()
    parts = _ARROW_SPLIT_RE.split(head, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        return parts[0].strip(), parts[1].strip()
    m = _TO_SPLIT_RE.match(head)
    if m and m.group(1).strip() and m.group(2).strip():
        return m.group(1).strip(), m.group(2).strip()
    return None, None


def _analyze_arrow_geometry(arrow_frame: dict[str, Any]) -> dict[str, Any]:
    """Derive deterministic arrow direction and endpoints from child VECTOR bounding boxes."""
    vectors: list[tuple[str, dict[str, float]]] = []
    stack = [c for c in arrow_frame.get("children") or [] if isinstance(c, dict)]
    while stack:
        cur = stack.pop(0)
        ctype = cur.get("type")
        if ctype in {"FRAME", "GROUP"}:
            stack.extend(c for c in cur.get("children") or [] if isinstance(c, dict))
            continue
        if ctype in {"VECTOR", "LINE"}:
            b = _box_of(cur)
            if b is not None:
                vectors.append((str(cur.get("id") or ""), b))

    frame_box = _box_of(arrow_frame)
    vector_ids = [vid for vid, _ in vectors]
    if not vectors:
        return {
            "bounds": frame_box,
            "direction": "unknown",
            "startPoint": None,
            "endPoint": None,
            "arrowheadBounds": None,
            "shaftBounds": None,
            "vectorNodeIds": vector_ids,
        }

    # Shaft has the largest max-span (or area); arrowhead is the smaller marker vector.
    by_span = sorted(vectors, key=lambda item: max(item[1]["width"], item[1]["height"]), reverse=True)
    shaft_box = by_span[0][1]
    head_box = by_span[-1][1] if len(by_span) >= 2 else None

    direction = "unknown"
    start_pt: dict[str, float] | None = None
    end_pt: dict[str, float] | None = None
    sx, sy, sw, sh = shaft_box["x"], shaft_box["y"], shaft_box["width"], shaft_box["height"]

    if head_box is not None:
        hx, hy = _box_center(head_box)
        end_pt = {"x": round(hx, 2), "y": round(hy, 2)}
        # Horizontal line / arrow
        if sw >= sh * 1.5 or sh <= 4.0:
            dist_left = abs(hx - sx)
            dist_right = abs(hx - (sx + sw))
            if dist_right <= dist_left:
                direction = "right"
                start_pt = {"x": round(sx, 2), "y": round(sy + sh / 2.0, 2)}
            else:
                direction = "left"
                start_pt = {"x": round(sx + sw, 2), "y": round(sy + sh / 2.0, 2)}
        # Vertical line / arrow
        elif sh >= sw * 1.5 or sw <= 4.0:
            dist_top = abs(hy - sy)
            dist_bottom = abs(hy - (sy + sh))
            if dist_bottom <= dist_top:
                direction = "down"
                start_pt = {"x": round(sx + sw / 2.0, 2), "y": round(sy, 2)}
            else:
                direction = "up"
                start_pt = {"x": round(sx + sw / 2.0, 2), "y": round(sy + sh, 2)}
        else:
            # L-shaped / elbow connector: pick the corner farthest from the arrowhead as start.
            corners = [
                (sx, sy),
                (sx + sw, sy),
                (sx, sy + sh),
                (sx + sw, sy + sh),
            ]
            far_x, far_y = max(corners, key=lambda pt: (pt[0] - hx) ** 2 + (pt[1] - hy) ** 2)
            start_pt = {"x": round(far_x, 2), "y": round(far_y, 2)}
            dx = hx - far_x
            dy = hy - far_y
            if abs(dx) >= abs(dy):
                direction = "right" if dx >= 0 else "left"
            else:
                direction = "down" if dy >= 0 else "up"
    else:
        start_pt = {"x": round(sx, 2), "y": round(sy, 2)}
        end_pt = {"x": round(sx + sw, 2), "y": round(sy + sh, 2)}
        if sw >= sh:
            direction = "horizontal"
        else:
            direction = "vertical"

    return {
        "bounds": frame_box,
        "direction": direction,
        "startPoint": start_pt,
        "endPoint": end_pt,
        "arrowheadBounds": head_box,
        "shaftBounds": shaft_box,
        "vectorNodeIds": vector_ids,
    }


def _extract_visual_navigation_routes(doc_map_frame: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract visual arrow/connector routes and paired text labels from a navigation overlay."""
    container_id = str(doc_map_frame.get("id") or "")
    container_name = (doc_map_frame.get("name") or "").strip()
    children = [c for c in doc_map_frame.get("children") or [] if isinstance(c, dict)]

    arrows: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    labels: list[tuple[int, dict[str, Any], dict[str, float] | None]] = []
    for idx, child in enumerate(children):
        if _is_visual_arrow_frame(child):
            arrows.append((idx, child, _analyze_arrow_geometry(child)))
        elif child.get("type") == "TEXT":
            labels.append((idx, child, _box_of(child)))

    if not arrows:
        return []

    used_label_indices: set[int] = set()
    routes: list[dict[str, Any]] = []
    for arrow_idx, arrow_node, geom in arrows:
        arrow_box = geom.get("bounds")
        best_label: tuple[int, dict[str, Any]] | None = None
        best_dist = float("inf")
        if arrow_box is not None:
            for lbl_idx, lbl_node, lbl_box in labels:
                if lbl_idx in used_label_indices or lbl_box is None:
                    continue
                lx, ly = _box_center(lbl_box)
                dist = _point_to_box_distance(lx, ly, arrow_box)
                # Tie-breaker: immediate sibling after arrow
                if dist < best_dist - 1e-6 or (abs(dist - best_dist) <= 1e-6 and lbl_idx == arrow_idx + 1):
                    best_dist = dist
                    best_label = (lbl_idx, lbl_node)
        if best_label is not None and best_dist <= 220.0:
            used_label_indices.add(best_label[0])
            label_node = best_label[1]
        else:
            # Fallback: immediate next sibling TEXT if unused
            next_lbl = next(
                ((li, ln) for li, ln, _ in labels if li == arrow_idx + 1 and li not in used_label_indices),
                None,
            )
            if next_lbl is not None:
                used_label_indices.add(next_lbl[0])
                label_node = next_lbl[1]
            else:
                label_node = None

        arrow_id = str(arrow_node.get("id") or "")
        arrow_name = (arrow_node.get("name") or "").strip()
        label_id = str(label_node.get("id") or "") if label_node else None
        raw_label = (label_node.get("characters") or label_node.get("name")) if label_node else None
        label_text = re.sub(r"\s+", " ", str(raw_label)).strip() if raw_label else None
        src_hint, dst_hint = _parse_route_name_hints(arrow_name)

        routes.append(
            {
                "id": f"visual-route-{arrow_id}",
                "kind": "visual_navigation_route",
                "evidence": "visual_navigation_route",
                "containerNodeId": container_id,
                "containerName": container_name,
                "connectorNodeId": arrow_id,
                "connectorName": arrow_name,
                "labelNodeId": label_id,
                "labelText": label_text,
                "direction": geom.get("direction"),
                "geometry": geom,
                "sourceHint": src_hint,
                "destinationHint": dst_hint,
                "sourceScreenId": None,
                "destinationScreenId": None,
            }
        )
    return routes


def validate_selected_node_scope(
    payload: dict[str, Any],
    *,
    screens: list[dict[str, Any]],
    doc_frames: list[dict[str, Any]],
    visual_routes: list[dict[str, Any]],
    excluded: list[dict[str, Any]],
) -> dict[str, Any]:
    """Validate selected-node scope before/during ingestion without triggering additional API calls."""
    scope_node_id = normalize_figma_node_id(payload.get("_portal_scope_node_id"))
    document = payload.get("document") or {}
    scoped_node: dict[str, Any] | None = None
    if scope_node_id:
        stack = [document]
        while stack:
            cur = stack.pop(0)
            if not isinstance(cur, dict):
                continue
            if normalize_figma_node_id(cur.get("id")) == scope_node_id:
                scoped_node = cur
                break
            stack.extend(c for c in cur.get("children") or [] if isinstance(c, dict))
    classification_info = classify_figma_node(scoped_node) if scoped_node else None
    node_class = (
        classification_info["classification"]
        if classification_info
        else (
            "navigation_documentation"
            if (len(screens) == 0 and (doc_frames or visual_routes))
            else ("screen_container" if len(screens) > 1 else ("application_screen" if len(screens) == 1 else "design_metadata"))
        )
    )
    scope_name = (scoped_node.get("name") if scoped_node else None) or (
        doc_frames[0].get("name") if len(screens) == 0 and doc_frames else payload.get("name")
    )

    if len(screens) == 0 and (doc_frames or visual_routes or node_class == "navigation_documentation"):
        return {
            "scopeNodeId": scope_node_id,
            "scopeNodeName": scope_name,
            "nodeClassification": "navigation_documentation",
            "status": "navigation_only_scope",
            "validForScreens": False,
            "actualMobileScreens": 0,
            "navigationRouteCandidates": len(visual_routes),
            "warning": (
                f"Navigation-only scope: selected node '{scope_name or scope_node_id or 'unknown'}' "
                f"contains {len(visual_routes)} visual navigation route candidate(s) and 0 actual mobile screen frames. "
                "Select the parent section or page containing the actual screen frames (full file is not auto-fetched)."
            ),
            "suggestedAction": "select_parent_or_page",
            "excludedCount": len(excluded),
        }
    if len(screens) == 0:
        return {
            "scopeNodeId": scope_node_id,
            "scopeNodeName": scope_name,
            "nodeClassification": node_class,
            "status": "invalid_scope",
            "validForScreens": False,
            "actualMobileScreens": 0,
            "navigationRouteCandidates": len(visual_routes),
            "warning": (
                f"Invalid scope: selected node '{scope_name or scope_node_id or 'unknown'}' "
                f"(classified as {node_class}) contains 0 actual mobile screen frames. "
                "Select a parent section, flow container, or page containing actual screen frames."
            ),
            "suggestedAction": "select_parent_or_page",
            "excludedCount": len(excluded),
        }
    return {
        "scopeNodeId": scope_node_id,
        "scopeNodeName": scope_name,
        "nodeClassification": node_class,
        "status": "valid",
        "validForScreens": True,
        "actualMobileScreens": len(screens),
        "navigationRouteCandidates": len(visual_routes),
        "warning": None,
        "suggestedAction": None,
        "excludedCount": len(excluded),
    }


def _find_documentation_map_frame(document: dict[str, Any]) -> dict[str, Any] | None:
    frames = _find_documentation_map_frames(document)
    return frames[0] if frames else None


def _child_text_by_name(node: dict[str, Any], wanted: str) -> str | None:
    for child in node.get("children") or []:
        if isinstance(child, dict) and (child.get("name") or "").strip().lower() == wanted and child.get("characters"):
            return str(child.get("characters"))
    return None


def _x_of(node: dict[str, Any]) -> float:
    box = node.get("absoluteBoundingBox") or {}
    try:
        return float(box.get("x") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _collect_documentation_connectors(doc_map_frame: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seq = 0

    def walk(node: dict[str, Any], section: str | None) -> None:
        nonlocal seq
        name = (node.get("name") or "").strip()
        children = [c for c in node.get("children") or [] if isinstance(c, dict)]
        map_children = [c for c in children if (c.get("name") or "").strip().startswith("Map/")]
        if len(map_children) >= 2:
            ordered = sorted(children, key=_x_of)
            nodes: list[dict[str, Any]] = []
            labels: list[dict[str, Any]] = []
            for child in ordered:
                cname = (child.get("name") or "").strip()
                if cname.startswith("Map/"):
                    nodes.append(
                        {
                            "nodeId": str(child.get("id") or ""),
                            "mapTarget": cname[4:],
                            "title": _child_text_by_name(child, "title"),
                            "detail": _child_text_by_name(child, "detail"),
                        }
                    )
                elif cname == "Transition label":
                    labels.append(
                        {
                            "nodeId": str(child.get("id") or ""),
                            "action": _child_text_by_name(child, "action"),
                            "afterIndex": len(nodes) - 1,
                        }
                    )
            rows.append(
                {
                    "id": f"doc-row-{node.get('id')}",
                    "kind": "documentation_map_row",
                    "sourceNodeId": str(node.get("id") or ""),
                    "rowName": name,
                    "sectionName": section,
                    "nodes": nodes,
                    "labels": labels,
                }
            )
        if name == "Transition label":
            rows.append(
                {
                    "id": f"doc-transition-{node.get('id')}-{seq}",
                    "kind": "documentation_transition_label",
                    "sourceNodeId": str(node.get("id") or ""),
                    "name": name,
                    "action": _child_text_by_name(node, "action"),
                }
            )
            seq += 1
        elif name.startswith("Map/"):
            rows.append(
                {
                    "id": f"doc-map-{node.get('id')}-{seq}",
                    "kind": "documentation_map_link",
                    "sourceNodeId": str(node.get("id") or ""),
                    "name": name,
                    "mapTarget": name[4:],
                    "title": _child_text_by_name(node, "title"),
                    "detail": _child_text_by_name(node, "detail"),
                }
            )
            seq += 1
        if node.get("type") == "CONNECTOR":
            start = node.get("connectorStart") or {}
            end = node.get("connectorEnd") or {}
            rows.append(
                {
                    "id": f"connector-{node.get('id')}-{seq}",
                    "kind": "documentation_connector",
                    "sourceNodeId": start.get("endpointNodeId"),
                    "destinationNodeId": end.get("endpointNodeId"),
                    "connectorId": str(node.get("id") or ""),
                    "name": node.get("name"),
                    "label": _first_text(node),
                }
            )
            seq += 1
        for schema_source, rx in _raw_interaction_entries(node):
            for action in _flatten_actions(_action_entries(rx)):
                rows.append(
                    {
                        "id": f"doc-reaction-{node.get('id')}-{seq}",
                        "kind": "documentation_reaction",
                        "schemaSource": schema_source,
                        "sourceNodeId": normalize_figma_node_id(node.get("id")) or "",
                        "sourceName": node.get("name"),
                        "destinationNodeId": normalize_figma_node_id(action.get("destinationId") or action.get("transitionNodeID")),
                        "trigger": rx.get("trigger"),
                        "action": action,
                    }
                )
                seq += 1
        child_section = section
        if node is not doc_map_frame and re.match(r"^\d+\s*/", name):
            child_section = name
        for child in children:
            walk(child, child_section)

    walk(doc_map_frame, None)
    return rows


def _collect_interactive_triggers(screens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Interactive elements with no Figma reaction: navigation triggers whose destination is unknown."""
    rows: list[dict[str, Any]] = []
    for screen in screens:
        for el in screen.get("components") or []:
            if not el.get("interactive") or el.get("interactions"):
                continue
            if el.get("role") in {"container", "screen"} or el.get("locatorScope") in {"screen_id", "container_id"}:
                continue
            if (el.get("name") or "").strip().lower() in {"buttons", "button group", "actions"}:
                continue
            rows.append(
                {
                    "id": f"trigger-{screen['id']}-{el['id']}",
                    "kind": "interactive_trigger",
                    "sourceNodeId": el["id"],
                    "sourceName": el.get("name"),
                    "sourceScreenId": screen["id"],
                    "sourceScreenName": screen.get("name"),
                    "locatorId": el.get("locatorId"),
                    "role": el.get("role"),
                    "trigger": {"type": "ON_DRAG" if el.get("role") == "gesture_region" else "ON_CLICK"},
                }
            )
    return rows


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def _boxes_overlap(a: dict[str, float] | None, b: dict[str, float] | None, *, pad: float = 100.0) -> bool:
    if not a or not b:
        return False
    return (
        a["x"] < b["x"] + b["width"] + pad
        and a["x"] + a["width"] + pad > b["x"]
        and a["y"] < b["y"] + b["height"] + pad
        and a["y"] + a["height"] + pad > b["y"]
    )


def _node_reaction_destinations(node: dict[str, Any]) -> set[str]:
    dests: set[str] = set()
    stack = [node]
    while stack:
        cur = stack.pop()
        for ix in _interactions_for(cur):
            d = normalize_figma_node_id(ix.get("destinationNodeId"))
            if d:
                dests.add(d)
        for ch in cur.get("children") or []:
            if isinstance(ch, dict):
                stack.append(ch)
    return dests


def _select_page_standalone_scope(
    page: dict[str, Any],
) -> tuple[set[str], set[str]] | None:
    """Detect a standalone prototype screen scope when a page combines flowStartingPoints + legacy boards.

    Returns (allowed_screen_node_ids, companion_doc_overlay_ids) or None when full-page extraction applies.
    Never hardcodes screen counts or project names.
    """
    start_ids: set[str] = set()
    for fsp in page.get("flowStartingPoints") or []:
        if isinstance(fsp, dict):
            nid = normalize_figma_node_id(fsp.get("nodeId"))
            if nid:
                start_ids.add(nid)
    legacy_start = normalize_figma_node_id(page.get("prototypeStartNodeID"))
    if legacy_start:
        start_ids.add(legacy_start)
    if not start_ids:
        return None

    direct_children = [c for c in page.get("children") or [] if isinstance(c, dict)]
    direct_screens: dict[str, dict[str, Any]] = {}
    direct_docs: dict[str, dict[str, Any]] = {}
    has_legacy_boards = False

    for child in direct_children:
        cid = normalize_figma_node_id(child.get("id"))
        if not cid:
            continue
        if _is_navigation_documentation_node(child):
            direct_docs[cid] = child
            continue
        box = _box_of(child)
        if _is_testable_screen_frame(child) and not _is_screen_container_frame(child):
            direct_screens[cid] = child
        elif box and box["width"] > 1500.0 and box["height"] > 1500.0:
            has_legacy_boards = True

    active_starts = start_ids & set(direct_screens.keys())
    if not active_starts:
        return None

    adj: dict[str, set[str]] = {sid: _node_reaction_destinations(node) for sid, node in direct_screens.items()}
    reachable: set[str] = set(active_starts)
    queue = list(active_starts)
    while queue:
        cur = queue.pop(0)
        for nxt in adj.get(cur, set()):
            if nxt in direct_screens and nxt not in reachable:
                reachable.add(nxt)
                queue.append(nxt)

    companion_docs: set[str] = set()
    for doc_id, doc_node in direct_docs.items():
        dbox = _box_of(doc_node)
        if any(_boxes_overlap(dbox, _box_of(direct_screens[sid]), pad=100.0) for sid in reachable):
            companion_docs.add(doc_id)

    if len(reachable) >= 2 and (companion_docs or has_legacy_boards):
        allowed = set(reachable)
        for doc_id in companion_docs:
            dbox = _box_of(direct_docs[doc_id])
            for sid, snode in direct_screens.items():
                if _boxes_overlap(dbox, _box_of(snode), pad=100.0):
                    allowed.add(sid)
        return allowed, companion_docs
    return None


def normalize_figma_rest_file(payload: dict[str, Any], *, file_key: str) -> dict[str, Any]:
    """Convert GET /v1/files/:key JSON (or an assembled/reconstructed tree) into the ingest export."""
    document = payload.get("document") or {}
    node_to_screen: dict[str, str] = {}
    screens: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    scoped_doc_frames: list[dict[str, Any]] = []
    used_standalone_scope = False

    for page in document.get("children") or []:
        if not isinstance(page, dict) or page.get("type") != "CANVAS":
            continue
        standalone_sel = _select_page_standalone_scope(page)
        if standalone_sel is not None:
            used_standalone_scope = True
            allowed_ids, companion_doc_ids = standalone_sel
            for child in page.get("children") or []:
                if not isinstance(child, dict):
                    continue
                cid = normalize_figma_node_id(child.get("id")) or ""
                if cid in companion_doc_ids:
                    scoped_doc_frames.append(child)
                    excluded.append(
                        {
                            "id": cid,
                            "name": child.get("name"),
                            "classification": "navigation_documentation",
                            "reason": "documentation_map",
                        }
                    )
                    continue
                if cid not in allowed_ids:
                    cls_info = classify_figma_node(child)
                    excluded.append(
                        {
                            "id": cid,
                            "name": child.get("name"),
                            "classification": cls_info["classification"],
                            "reason": (
                                "documentation_map"
                                if cls_info["classification"] == "navigation_documentation"
                                else "outside_standalone_prototype_scope"
                            ),
                        }
                    )
                    continue
                rows, _rep = _extract_screen(
                    child, page_name=page.get("name"), parent_screen_id=None, node_to_screen=node_to_screen
                )
                for row in rows:
                    row["fileKey"] = file_key
                    screens.append(row)
                    duplicates.extend(row["idReport"]["duplicates"])
                    missing.extend(row["idReport"]["missing"])
            continue

        for child, hier_ctx in _iter_hierarchical_frames(page, excluded=excluded):
            if not _is_testable_screen_frame(child):
                cls_info = classify_figma_node(child)
                excluded.append(
                    {
                        "id": str(child.get("id") or ""),
                        "name": child.get("name"),
                        "classification": cls_info["classification"],
                        "reason": "documentation_map"
                        if cls_info["classification"] == "navigation_documentation"
                        else cls_info["classification"],
                        "moduleName": hier_ctx.get("moduleName"),
                        "flowName": hier_ctx.get("flowName"),
                    }
                )
                continue
            rows, _rep = _extract_screen(
                child,
                page_name=page.get("name"),
                parent_screen_id=None,
                node_to_screen=node_to_screen,
                hierarchy=hier_ctx,
            )
            for row in rows:
                row["fileKey"] = file_key
                screens.append(row)
                duplicates.extend(row["idReport"]["duplicates"])
                missing.extend(row["idReport"]["missing"])

    all_connections: list[dict[str, Any]] = []
    missing_dest_nodes: list[dict[str, Any]] = []
    unsupported_interactions: list[dict[str, Any]] = []
    for row in screens:
        for tr in row.get("prototypeTransitions") or []:
            dest = normalize_figma_node_id(tr.get("destinationNodeId"))
            resolved_dest = node_to_screen.get(dest) if dest else None
            if not resolved_dest and dest and ";" in dest:
                # Component instance child ID like I12:34;56:78 -> match tail or head
                for part in (dest.split(";")[-1], dest.split(";")[0].lstrip("I")):
                    if part in node_to_screen:
                        resolved_dest = node_to_screen[part]
                        break
            tr["destinationScreenId"] = resolved_dest
            if dest and not resolved_dest:
                missing_dest_nodes.append(
                    {
                        "sourceScreenId": tr.get("sourceScreenId"),
                        "sourceNodeId": tr.get("sourceNodeId"),
                        "sourceName": tr.get("sourceName"),
                        "destinationNodeId": dest,
                        "reason": f"Destination node {dest} not present in extracted screens",
                    }
                )
            elif not dest and (tr.get("action") or {}).get("type") not in {"BACK", "CLOSE", "URL"}:
                unsupported_interactions.append(
                    {
                        "sourceScreenId": tr.get("sourceScreenId"),
                        "sourceNodeId": tr.get("sourceNodeId"),
                        "sourceName": tr.get("sourceName"),
                        "actionType": (tr.get("action") or {}).get("type"),
                        "trigger": (tr.get("trigger") or {}).get("type"),
                        "reason": "Prototype interaction has no destinationNodeId (non-navigation or incomplete action)",
                    }
                )
            all_connections.append(tr)

    doc_frames = scoped_doc_frames if used_standalone_scope else _find_documentation_map_frames(document)
    visual_routes: list[dict[str, Any]] = []
    for doc_map in doc_frames:
        all_connections.extend(_collect_documentation_connectors(doc_map))
        vr = _extract_visual_navigation_routes(doc_map)
        visual_routes.extend(vr)
        all_connections.extend(vr)

    scope_validation = validate_selected_node_scope(
        payload,
        screens=screens,
        doc_frames=doc_frames,
        visual_routes=visual_routes,
        excluded=excluded,
    )

    screen_ids = {s["id"] for s in screens}
    flow_start_ids: set[str] = set()
    for page in document.get("children") or []:
        if not isinstance(page, dict):
            continue
        for fsp in page.get("flowStartingPoints") or []:
            nid = normalize_figma_node_id(fsp.get("nodeId")) if isinstance(fsp, dict) else None
            if nid and nid in screen_ids and nid not in flow_start_ids:
                flow_start_ids.add(nid)
                all_connections.append(
                    {
                        "id": f"flow-start-{nid}",
                        "kind": "flow_starting_point",
                        "sourceScreenId": nid,
                        "name": fsp.get("name") or page.get("name"),
                        "schemaSource": "flowStartingPoints",
                    }
                )
        legacy_start = normalize_figma_node_id(page.get("prototypeStartNodeID"))
        if legacy_start and legacy_start in screen_ids and legacy_start not in flow_start_ids:
            flow_start_ids.add(legacy_start)
            all_connections.append(
                {
                    "id": f"flow-start-{legacy_start}",
                    "kind": "flow_starting_point",
                    "sourceScreenId": legacy_start,
                    "name": f"{page.get('name') or 'Page'} (prototypeStartNodeID)",
                    "schemaSource": "prototypeStartNodeID",
                }
            )

    all_connections.extend(_collect_interactive_triggers(screens))

    locator_ids: set[str] = set()
    tid_screens: dict[str, set[str]] = {}
    element_total = 0
    role_counts: dict[str, int] = {}
    for s in screens:
        for el in s.get("components") or []:
            element_total += 1
            role_counts[el.get("role") or "other"] = role_counts.get(el.get("role") or "other", 0) + 1
            if el.get("locatorId"):
                locator_ids.add(el["locatorId"])
                tid_screens.setdefault(el["locatorId"], set()).add(s["id"])

    # Build Project -> Module -> Flow -> Screen/State hierarchy summary
    modules_map: dict[str, dict[str, Any]] = {}
    for s in screens:
        mod_key = s.get("moduleNodeId") or s.get("moduleName") or s.get("pageName") or "Default Module"
        mod_entry = modules_map.setdefault(
            mod_key,
            {
                "moduleNodeId": s.get("moduleNodeId"),
                "moduleName": s.get("moduleName") or s.get("pageName") or "Default Module",
                "flows": {},
                "screenCount": 0,
                "elementCount": 0,
                "locatorCount": 0,
            },
        )
        flow_key = s.get("flowNodeId") or s.get("flowName") or "Unassigned Flow"
        flow_entry = mod_entry["flows"].setdefault(
            flow_key,
            {
                "flowNodeId": s.get("flowNodeId"),
                "flowName": s.get("flowName") or "Unassigned Flow",
                "flowOrder": s.get("flowOrder") or 999,
                "releaseTag": s.get("releaseTag"),
                "screens": [],
                "screenCount": 0,
                "elementCount": 0,
                "locatorCount": 0,
            },
        )
        comps = s.get("components") or []
        loc_cnt = sum(1 for el in comps if el.get("locatorId"))
        flow_entry["screens"].append(
            {
                "id": s["id"],
                "name": s.get("name"),
                "displayName": s.get("displayName"),
                "functionalModule": s.get("functionalModule"),
                "screenOrder": s.get("screenOrder"),
                "viewportNodeId": s.get("viewportNodeId"),
                "elementCount": len(comps),
                "locatorCount": loc_cnt,
                "hasDesignNotes": bool(s.get("designNotes")),
            }
        )
        flow_entry["screenCount"] += 1
        flow_entry["elementCount"] += len(comps)
        flow_entry["locatorCount"] += loc_cnt
        mod_entry["screenCount"] += 1
        mod_entry["elementCount"] += len(comps)
        mod_entry["locatorCount"] += loc_cnt

    hierarchy_modules: list[dict[str, Any]] = []
    total_flow_count = 0
    for mod in modules_map.values():
        flows_list = sorted(mod["flows"].values(), key=lambda f: (f["flowOrder"], f["flowName"]))
        total_flow_count += len(flows_list)
        hierarchy_modules.append(
            {
                "moduleNodeId": mod["moduleNodeId"],
                "moduleName": mod["moduleName"],
                "flowCount": len(flows_list),
                "screenCount": mod["screenCount"],
                "elementCount": mod["elementCount"],
                "locatorCount": mod["locatorCount"],
                "flows": flows_list,
            }
        )
    hidden_excluded_count = sum(1 for ex in excluded if ex.get("reason") == "hidden_or_obsolete")

    def _count(kind: str) -> int:
        return len([c for c in all_connections if c.get("kind") == kind])

    reactions = _count("reaction") + _count("documentation_reaction")
    summary = {
        "parserVersion": PARSER_VERSION,
        "moduleCount": len(hierarchy_modules),
        "flowCount": total_flow_count,
        "hiddenExcludedCount": hidden_excluded_count,
        "testableScreenCount": len([s for s in screens if s["classification"] != "sub_screen"]),
        "subScreenCount": len([s for s in screens if s["classification"] == "sub_screen"]),
        "screenCount": len(screens),
        "elementCount": element_total,
        "elementRoleCounts": role_counts,
        "uniqueLocatorIdCount": len(locator_ids),
        "duplicateIdCount": len(duplicates),
        "missingIdCount": len(missing),
        "sharedAcrossScreensIdCount": len([k for k, v in tid_screens.items() if len(v) > 1]),
        "figmaReactionCount": reactions,
        "prototypeReactionCount": reactions,
        "missingDestinationNodeCount": len(missing_dest_nodes),
        "missingDestinationNodes": missing_dest_nodes,
        "unsupportedInteractionCount": len(unsupported_interactions),
        "unsupportedInteractions": unsupported_interactions,
        "flowStartingPointCount": len(flow_start_ids),
        "documentationConnectorCount": _count("documentation_connector"),
        "documentationMapRowCount": _count("documentation_map_row"),
        "documentationMapLinkCount": _count("documentation_map_link"),
        "documentationTransitionLabelCount": _count("documentation_transition_label"),
        "visualNavigationRouteCount": _count("visual_navigation_route"),
        "navigationRouteCandidateCount": (
            _count("visual_navigation_route")
            + _count("documentation_connector")
            + _count("documentation_map_row")
        ),
        "interactiveTriggerCount": _count("interactive_trigger"),
        "connectionCount": len(all_connections),
        "excludedDocumentationMap": bool(doc_frames),
        "excludedFrames": excluded,
        "scopeStatus": scope_validation["status"],
        "scopeValidation": scope_validation,
    }

    exported_at = datetime.now(timezone.utc).isoformat()
    result_payload: dict[str, Any] = {
        "exportedAt": exported_at,
        "source": payload.get("_source") or "figma_api",
        "fileKey": file_key,
        "figmaNodes": [
            {
                "fileKey": file_key,
                "fileName": payload.get("name"),
                "versionNumber": payload.get("version"),
                "lastModified": payload.get("lastModified"),
            }
        ],
        "applicationFlow": {"connections": all_connections, "summary": summary},
        "scopeValidation": scope_validation,
        "analysis": {
            "summary": {
                "moduleCount": len(hierarchy_modules),
                "flowCount": total_flow_count,
                "hiddenExcludedCount": hidden_excluded_count,
                "screenCount": len(screens),
                "uniqueLocatorIds": len(locator_ids),
                "elementCount": element_total,
                "prototypeReactionCount": reactions,
                "visualNavigationRouteCount": _count("visual_navigation_route"),
                "scopeStatus": scope_validation["status"],
                "source": payload.get("_source") or "figma_api",
                "documentName": payload.get("name"),
            },
            "hierarchy": {"modules": hierarchy_modules},
            "screens": screens,
            "idReport": {
                "duplicates": duplicates,
                "missing": missing,
                "sharedAcrossScreens": sorted(k for k, v in tid_screens.items() if len(v) > 1),
            },
        },
        "rawMeta": {
            "name": payload.get("name"),
            "lastModified": payload.get("lastModified"),
            "version": payload.get("version"),
            "role": payload.get("role"),
            "editorType": payload.get("editorType"),
            "parserVersion": PARSER_VERSION,
        },
    }
    if payload.get("_portal_scope_node_id"):
        result_payload["_portal_scope_node_id"] = payload.get("_portal_scope_node_id")
    return result_payload


def _parse_node_id(node_id: str) -> tuple[int, int]:
    left, right = str(node_id).split(":", 1)
    return int(left), int(right)


def _safe_node_key(node_id: str) -> tuple[int, int]:
    try:
        return _parse_node_id(node_id)
    except (ValueError, TypeError):
        return (10**9, 0)


def flat_export_to_document(legacy: dict[str, Any]) -> dict[str, Any]:
    """Rebuild a REST-like node tree from a flat frame-walk export (rows list direct children).

    Each flat row is a node; its ``components`` are its direct children (summaries). Rows never
    referenced as a child are top-level frames. Leaf children without their own row stay leaves.
    """
    flat = [r for r in list((legacy.get("analysis") or {}).get("screens") or []) if isinstance(r, dict)]
    if not flat:
        raise ValueError("legacy export has no analysis.screens")
    by_id = {str(r.get("id")): r for r in flat if r.get("id")}
    child_ids: set[str] = set()
    child_meta: dict[str, dict[str, Any]] = {}
    for row in flat:
        for comp in row.get("components") or []:
            if isinstance(comp, dict) and comp.get("id"):
                child_ids.add(str(comp["id"]))
                child_meta[str(comp["id"])] = comp

    def build(node_id: str, seen: set[str]) -> dict[str, Any]:
        row = by_id.get(node_id)
        meta = child_meta.get(node_id) or {}
        node: dict[str, Any] = {
            "id": node_id,
            "name": (row or meta).get("name"),
            "type": meta.get("type") or (row or {}).get("type") or "FRAME",
            "visible": meta.get("visible", True),
            "absoluteBoundingBox": (row or {}).get("bounds") or meta.get("bounds") or meta.get("absoluteBoundingBox"),
        }
        for key in (
            "characters",
            "interactions",
            "reactions",
            "transitionNodeID",
            "transitionDuration",
            "flowStartingPoints",
            "prototypeStartNodeID",
            "componentProperties",
            "connectorStart",
            "connectorEnd",
        ):
            value = meta.get(key) if meta.get(key) is not None else (row or {}).get(key)
            if value is not None:
                node[key] = value
        if row and node_id not in seen:
            seen = seen | {node_id}
            node["children"] = [
                build(str(c["id"]), seen)
                for c in row.get("components") or []
                if isinstance(c, dict) and c.get("id")
            ]
        else:
            node["children"] = []
        return node

    roots = sorted((rid for rid in by_id if rid not in child_ids), key=_safe_node_key)
    page = {
        "id": "0:1",
        "name": "Page 1",
        "type": "CANVAS",
        "children": [build(rid, set()) for rid in roots],
    }
    meta = legacy.get("rawMeta") or {}
    return {
        "name": meta.get("name") or legacy.get("fileKey"),
        "version": meta.get("version"),
        "lastModified": meta.get("lastModified"),
        "role": meta.get("role"),
        "editorType": meta.get("editorType"),
        "_source": "figma_api_rebuild",
        "document": {"id": "0:0", "type": "DOCUMENT", "children": [page]},
    }


def rebuild_export_from_legacy_flat(legacy: dict[str, Any], *, file_key: str) -> dict[str, Any]:
    """Re-shape an old flat frame-walk export through the recursive parser (tree reconstruction)."""
    payload = flat_export_to_document(legacy)
    normalized = normalize_figma_rest_file(payload, file_key=file_key)
    normalized["figmaNodes"] = legacy.get("figmaNodes") or normalized["figmaNodes"]
    return normalized


# ---------------------------------------------------------------------------
# Portal project export (figmaNodes + analysis.screens per frame with Figma node metadata)
# ---------------------------------------------------------------------------

_NODE_ID_RE = re.compile(r"^\d+:\d+$")
_SCREEN_CODE_NAME_RE = re.compile(r"^[A-Z][A-Z0-9]*_\d{2}[A-Z]")
_EXPORT_SCREEN_CLASSES = {"SCREEN", "UI_STATE_VARIATION", "MODAL_OVERLAY"}
_NAVIGATION_TYPES = {"NAVIGATE", "CHANGE_TO", "OVERLAY", "SWAP", "SWAP_OVERLAY", "OPEN_OVERLAY", "SCROLL_TO"}
_CODE_CONVENTION_MIN_SHARE = 0.8


def _export_meta(row: dict[str, Any], key: str) -> Any:
    meta = row.get("metadataJson") if isinstance(row.get("metadataJson"), dict) else {}
    value = row.get(key)
    return value if value not in (None, "") else meta.get(key)


def _export_raw_node_id(row: dict[str, Any]) -> str | None:
    for value in (_export_meta(row, "rawFigmaNodeId"), row.get("code")):
        nid = normalize_figma_node_id(value)
        if nid and _NODE_ID_RE.match(nid):
            return nid
    return None


def is_figma_project_export(data: Any) -> bool:
    """Project export: per-frame rows carrying real Figma node ids plus design-import metadata."""
    if not isinstance(data, dict) or not isinstance(data.get("figmaNodes"), list):
        return False
    rows = (data.get("analysis") or {}).get("screens")
    if not isinstance(rows, list) or not rows:
        return False
    return any(
        isinstance(r, dict) and r.get("designVersionId") and _export_raw_node_id(r) for r in rows
    )


def normalize_figma_project_export(
    data: dict[str, Any], *, screen_name_pattern: str | None = None
) -> dict[str, Any]:
    """Deterministically re-shape a project export into the parser v2 ingest shape.

    Screens are the export's top-level frame rows (never nested frames). A row is excluded when it
    has no Figma node id, is archived, is a documentation/cover frame, or (when most rows follow a
    ``XX_NNa`` screen-code naming convention, or ``screen_name_pattern`` is given) its name does not
    follow it. The same node id + name exported from two file keys (duplicated Figma file) is one
    screen. Elements keep only components with a Figma node id; analysis text, generated
    requirements, flows and test cases in the export are ignored. Navigation comes only from the
    rows' prototype transitions.
    """
    file_keys = {
        str(n.get("id")): n.get("fileKey")
        for n in data.get("figmaNodes") or []
        if isinstance(n, dict) and n.get("id")
    }
    rows = [r for r in (data.get("analysis") or {}).get("screens") or [] if isinstance(r, dict)]

    if screen_name_pattern:
        code_re: re.Pattern[str] | None = re.compile(screen_name_pattern)
        convention = "configured"
    else:
        matching = sum(1 for r in rows if _SCREEN_CODE_NAME_RE.match((r.get("name") or "").strip()))
        code_re = _SCREEN_CODE_NAME_RE if rows and matching / len(rows) >= _CODE_CONVENTION_MIN_SHARE else None
        convention = "auto_screen_code" if code_re else "none"

    excluded: list[dict[str, Any]] = []
    kept: dict[str, dict[str, Any]] = {}
    merged: list[dict[str, Any]] = []
    for r in rows:
        name = (r.get("name") or r.get("originalName") or "").strip()
        node_id = _export_raw_node_id(r)
        fk = r.get("fileKey") or r.get("figmaFileKey") or _export_meta(r, "fileKey") or file_keys.get(str(r.get("designVersionId")))
        classification = str(_export_meta(r, "classification") or "").upper()
        reason = None
        if not node_id:
            reason = "missing_figma_node_id"
        elif r.get("isArchived") or r.get("deletedAt"):
            reason = "archived"
        elif _is_documentation_map_frame(name) or _is_non_screen_frame(name):
            reason = "documentation_or_cover_frame"
        elif classification and classification not in _EXPORT_SCREEN_CLASSES:
            reason = f"non_screen_classification:{classification}"
        elif code_re is not None and not code_re.match(name):
            reason = "section_or_documentation_frame"
        if reason:
            excluded.append({"id": node_id, "name": name, "fileKey": fk, "reason": reason})
            continue
        figma_comps = [c for c in r.get("components") or [] if isinstance(c, dict) and c.get("figmaNodeId")]
        entry = {"row": r, "name": name, "fileKey": fk, "figma_comps": figma_comps}
        prev = kept.get(node_id)
        if prev is None:
            kept[node_id] = entry
            continue
        if prev["name"] != name:
            alt_id = f"{node_id}@{fk}"
            kept[alt_id] = {**entry, "ambiguous": f"node id {node_id} also used by '{prev['name']}' in {prev['fileKey']}"}
            continue
        winner, loser = (entry, prev) if len(figma_comps) > len(prev["figma_comps"]) else (prev, entry)
        winner.setdefault("also_in", []).append(loser["fileKey"])
        winner.setdefault("extra_transitions", []).extend(
            [*loser.get("extra_transitions", []), *(loser["row"].get("prototypeTransitionsJson") or loser["row"].get("prototypeTransitions") or [])]
        )
        kept[node_id] = winner
        merged.append({"id": node_id, "name": name, "keptFileKey": winner["fileKey"], "mergedFileKey": loser["fileKey"]})

    node_to_screen: dict[str, str] = {}
    for sid, entry in kept.items():
        node_to_screen[sid.split("@")[0]] = sid
        for c in entry["figma_comps"]:
            node_to_screen.setdefault(str(c["figmaNodeId"]), sid)

    screens: list[dict[str, Any]] = []
    connections: list[dict[str, Any]] = []
    missing_ids: list[dict[str, Any]] = []
    missing_dest: list[dict[str, Any]] = []
    self_loops: list[dict[str, Any]] = []
    for sid, entry in kept.items():
        r = entry["row"]
        elements: list[dict[str, Any]] = []
        for c in entry["figma_comps"]:
            path = str(c.get("hierarchyPath") or "")
            layer = path.split(" > ")[-1].strip() if path else (c.get("name") or "")
            node = {"name": layer, "type": c.get("figmaNodeType")}
            tid = _tid_from_name(layer)
            role = _role_for(node, tid)
            interactive = role in _INTERACTIVE_ROLES or bool(c.get("prototypeTargetNodeId"))
            row_el = {
                "id": str(c["figmaNodeId"]),
                "name": layer,
                "type": c.get("figmaNodeType"),
                "role": role,
                "locatorId": tid,
                "testId": tid,
                "accessibilityId": None,
                "text": c.get("textContent"),
                "expected_copy": c.get("textContent"),
                "visible": c.get("visible", True),
                "bounds": c.get("bounds"),
                "interactive": interactive,
                "path": path[:512],
            }
            elements.append(row_el)
            if interactive and not tid:
                missing_ids.append({"screenId": sid, "nodeId": row_el["id"], "name": layer, "role": role, "type": row_el["type"]})

        raw_transitions = [
            *(r.get("prototypeTransitionsJson") or r.get("prototypeTransitions") or []),
            *entry.get("extra_transitions", []),
        ]
        for c in entry["figma_comps"]:
            if c.get("prototypeTargetNodeId"):
                raw_transitions.append(
                    {"sourceNodeId": c["figmaNodeId"], "sourceNodeName": c.get("name"), "targetNodeId": c["prototypeTargetNodeId"]}
                )
        seen: set[tuple[str, str, str]] = set()
        transitions: list[dict[str, Any]] = []
        for tr in raw_transitions:
            if not isinstance(tr, dict):
                continue
            src_node = str(tr.get("sourceNodeId") or sid)
            dest = normalize_figma_node_id(tr.get("targetNodeId") or tr.get("destinationNodeId"))
            trigger = tr.get("triggerType")
            sig = (src_node, dest or "", str(trigger or ""))
            if sig in seen or (trigger is None and any(s[:2] == sig[:2] for s in seen)):
                continue
            seen.add(sig)
            ttype = tr.get("transitionType")
            navigation = ttype if ttype in _NAVIGATION_TYPES else None
            dest_screen = node_to_screen.get(dest) if dest else None
            if dest and not dest_screen and ";" in dest:
                for part in (dest.split(";")[-1], dest.split(";")[0].lstrip("I")):
                    if part in node_to_screen:
                        dest_screen = node_to_screen[part]
                        break
            conn = {
                "id": f"reaction-{sid}-{src_node}-{len(transitions)}",
                "kind": "reaction",
                "schemaSource": "export.prototypeTransitions",
                "sourceNodeId": src_node,
                "sourceName": tr.get("sourceNodeName"),
                "sourceLocatorId": None,
                "sourceScreenId": sid,
                "sourceScreenName": entry["name"],
                "destinationNodeId": dest,
                "destinationScreenId": dest_screen,
                "trigger": {"type": trigger},
                "action": {"type": "NODE" if dest else None, "navigation": navigation},
                "navigation": navigation,
                "transition": None if navigation else ttype,
                "conditional": False,
            }
            transitions.append(conn)
            connections.append(conn)
            if dest and not dest_screen:
                missing_dest.append(
                    {"sourceScreenId": sid, "sourceNodeId": src_node, "sourceName": tr.get("sourceNodeName"),
                     "destinationNodeId": dest, "reason": f"Destination node {dest} not present in extracted screens"}
                )
            elif dest_screen == sid:
                self_loops.append({"sourceScreenId": sid, "sourceNodeId": src_node, "destinationNodeId": dest})

        provenance = {
            "source": "figma_project_export",
            "figma_file_key": entry["fileKey"],
            "figma_screen_node_id": sid.split("@")[0],
            "page": _export_meta(r, "pageName"),
            "section": _export_meta(r, "sectionName"),
            "parent_node_id": _export_meta(r, "parentNodeId"),
            "parent_node_name": _export_meta(r, "parentNodeName") or r.get("originalParentNodeName"),
            "export_classification": _export_meta(r, "classification"),
            "dimensions": _export_meta(r, "dimensions"),
        }
        if entry.get("also_in"):
            provenance["also_in_file_keys"] = entry["also_in"]
        if entry.get("ambiguous"):
            provenance["ambiguous"] = entry["ambiguous"]
        screens.append(
            {
                "id": sid,
                "name": entry["name"],
                "originalName": entry["name"],
                "code": sid,
                "rawFigmaNodeId": sid.split("@")[0],
                "figmaNodeId": sid.split("@")[0],
                "screenCodePrefix": r.get("screenCodePrefix"),
                "fileKey": entry["fileKey"],
                "classification": "frame",
                "parentScreenId": None,
                "pageName": provenance["page"],
                "module": _export_meta(r, "module"),
                "provenance": provenance,
                "components": elements,
                "bounds": _export_meta(r, "bounds"),
                "prototypeTransitions": transitions,
                "prototype_links": transitions,
            }
        )

    flow_start_counts = sum(
        len(p.get("flowStartingPoints") or []) if isinstance(p.get("flowStartingPoints"), list) else int(p.get("flowStartingPoints") or 0)
        for n in data.get("figmaNodes") or [] if isinstance(n, dict)
        for p in ((n.get("discoveryReport") or {}).get("pages") or []) if isinstance(p, dict)
    )
    element_total = sum(len(s["components"]) for s in screens)
    summary = {
        "parserVersion": PARSER_VERSION,
        "source": "figma_project_export",
        "screenRule": convention,
        "testableScreenCount": len(screens),
        "subScreenCount": 0,
        "screenCount": len(screens),
        "elementCount": element_total,
        "componentsWithoutFigmaNodeId": sum(
            1 for e in kept.values() for c in e["row"].get("components") or [] if isinstance(c, dict) and not c.get("figmaNodeId")
        ),
        "uniqueLocatorIdCount": len({e["locatorId"] for s in screens for e in s["components"] if e.get("locatorId")}),
        "duplicateIdCount": 0,
        "missingIdCount": len(missing_ids),
        "figmaReactionCount": len(connections),
        "prototypeReactionCount": len(connections),
        "missingDestinationNodeCount": len(missing_dest),
        "missingDestinationNodes": missing_dest,
        "selfLoopTransitionCount": len(self_loops),
        "flowStartingPointCount": 0,
        "flowStartingPointsReportedWithoutNodeIds": flow_start_counts,
        "connectionCount": len(connections),
        "excludedFrames": excluded,
        "mergedCrossFileDuplicates": merged,
        "ambiguousScreens": [s["id"] for s in screens if s["provenance"].get("ambiguous")],
    }
    return {
        "exportedAt": data.get("exportedAt"),
        "source": "figma_project_export",
        "projectName": data.get("projectName"),
        "figmaNodes": [
            {"fileKey": n.get("fileKey"), "fileName": n.get("fileName"), "nodeKey": n.get("nodeKey"), "versionNumber": n.get("versionNumber")}
            for n in data.get("figmaNodes") or [] if isinstance(n, dict)
        ],
        "applicationFlow": {"connections": connections, "summary": summary},
        "analysis": {
            "summary": {"screenCount": len(screens), "elementCount": element_total, "source": "figma_project_export"},
            "screens": screens,
            "idReport": {"duplicates": [], "missing": missing_ids, "sharedAcrossScreens": []},
        },
    }


def normalize_any_figma_json(data: dict[str, Any], *, file_key: str | None = None) -> dict[str, Any]:
    """Accept raw REST JSON, a flat legacy export, or an already-normalized export (re-parsed when possible)."""
    if not isinstance(data, dict):
        raise ValueError("Figma JSON must be an object")
    key = (
        file_key
        or data.get("fileKey")
        or next((n.get("fileKey") for n in data.get("figmaNodes") or [] if isinstance(n, dict) and n.get("fileKey")), None)
        or "imported"
    )
    if isinstance(data.get("document"), dict):
        return normalize_figma_rest_file(data, file_key=str(key))
    screens = (data.get("analysis") or {}).get("screens")
    if isinstance(screens, list):
        if screens:
            is_flat_tree = any(
                isinstance(c, dict) and c.get("id") in {str(r.get("id")) for r in screens if isinstance(r, dict)}
                for r in screens
                if isinstance(r, dict)
                for c in r.get("components") or []
            )
            if is_flat_tree:
                return rebuild_export_from_legacy_flat(data, file_key=str(key))
            if is_figma_project_export(data):
                return normalize_figma_project_export(data)
            return data
        # Empty screens list is valid when the export is a navigation-only scope carrying connections/metadata.
        if isinstance((data.get("applicationFlow") or {}).get("connections"), list):
            return data
    raise ValueError("Unsupported Figma JSON: expected REST 'document' or export 'analysis.screens'")
