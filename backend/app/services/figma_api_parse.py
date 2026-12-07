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

PARSER_VERSION = "2"

_TID_RE = re.compile(r"tid:([^\n\r|;]+)", re.IGNORECASE)
_A11Y_RE = re.compile(r"(?:a11y|aid|accessibility[_-]?id)[:=]([^\n\r|;]+)", re.IGNORECASE)
_SCREEN_FRAME_RE = re.compile(r"^(Screen|State)/")
_SUBSCREEN_RE = re.compile(r"^(Screen|State|Modal|Overlay|Sheet|Dialog|Popup|Sub[- ]?screen)/", re.IGNORECASE)
_DOC_MAP_MARKERS = ("navigation map", "documentation map", "documentation —", "documentation-")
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
)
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


def _is_documentation_map_frame(name: str | None) -> bool:
    low = (name or "").strip().lower()
    return any(marker in low for marker in _DOC_MAP_MARKERS)


def _is_non_screen_frame(name: str | None) -> bool:
    low = (name or "").strip().lower()
    return any(low == m or low.startswith(m + " ") or low.startswith(m + "/") for m in _NON_SCREEN_MARKERS)


def _is_testable_screen_frame(node: dict[str, Any]) -> bool:
    """Top-level frame that represents an app screen/state (any name; doc maps and covers excluded)."""
    if node.get("type") not in _SCREEN_CONTAINER_TYPES:
        return False
    name = (node.get("name") or "").strip()
    if _is_documentation_map_frame(name) or _is_non_screen_frame(name):
        return False
    return True


def _iter_top_level_frames(page: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for child in page.get("children") or []:
        if not isinstance(child, dict):
            continue
        if child.get("type") in _GROUPING_TYPES and not _is_documentation_map_frame(child.get("name")):
            out.extend(_iter_top_level_frames(child))
            continue
        out.append(child)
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


def _role_for(node: dict[str, Any], tid: str | None) -> str:
    haystack = f" {(tid or '').lower()} {(node.get('name') or '').lower()} "
    for role, hints in _ROLE_HINTS:
        if any(h in haystack for h in hints):
            return role
    ntype = node.get("type")
    if ntype == "TEXT":
        return "text"
    if node.get("interactions") or node.get("reactions") or node.get("transitionNodeID"):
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
                    "overlay": action.get("navigation") in {"OVERLAY", "SWAP_OVERLAY", "OPEN_OVERLAY"},
                    "back": action.get("type") == "BACK" or action.get("navigation") == "BACK",
                    "close": action.get("type") == "CLOSE" or action.get("navigation") == "CLOSE",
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
                    "conditional": False,
                    "condition": None,
                    "url": None,
                    "legacy": True,
                }
            )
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
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Walk one screen frame. Returns (screen rows incl. nested sub-screens, id report for this screen)."""
    screen_id = str(frame.get("id") or "")
    elements: list[dict[str, Any]] = []
    by_locator: dict[str, dict[str, Any]] = {}
    duplicates: dict[str, list[str]] = {}
    missing: list[dict[str, Any]] = []
    sub_rows: list[dict[str, Any]] = []
    transitions: list[dict[str, Any]] = []

    def walk(node: dict[str, Any], path: list[str], parent_locator: str | None, depth: int) -> None:
        node_id = str(node.get("id") or "")
        node_to_screen[node_id] = screen_id
        name = node.get("name") or ""
        if depth > 0 and node.get("type") in _SCREEN_CONTAINER_TYPES and _SUBSCREEN_RE.match(name.strip()):
            rows, _rep = _extract_screen(
                node, page_name=page_name, parent_screen_id=screen_id, node_to_screen=node_to_screen
            )
            sub_rows.extend(rows)
            return
        tid = _tid_from_name(name)
        a11y = _a11y_from_node(node)
        locator_id = tid or a11y
        role = _role_for(node, tid)
        interactions = _interactions_for(node)
        is_text = node.get("type") == "TEXT"
        interactive = role in _INTERACTIVE_ROLES or bool(interactions)
        text_value = node.get("characters") if is_text else None
        if depth > 0:
            merge_target = by_locator.get(parent_locator) if parent_locator else None
            inside_leaf = (
                locator_id is None
                and merge_target is not None
                and merge_target.get("role") != "container"
            )
            if inside_leaf:
                if text_value and not merge_target.get("text"):
                    merge_target["text"] = text_value
                    merge_target["expected_copy"] = text_value
                if interactions and not merge_target.get("interactions"):
                    merge_target["interactions"] = interactions
                    merge_target["interactive"] = True
            elif locator_id or interactive or is_text:
                if locator_id and locator_id in by_locator:
                    duplicates.setdefault(locator_id, [by_locator[locator_id]["id"]]).append(node_id)
                else:
                    row = {
                        "id": node_id,
                        "name": name,
                        "type": node.get("type"),
                        "role": role,
                        "locatorId": locator_id,
                        "testId": tid,
                        "accessibilityId": a11y,
                        "text": text_value or (_first_text(node) if locator_id and not is_text else None),
                        "visible": node.get("visible", True),
                        "bounds": node.get("absoluteBoundingBox"),
                        "interactive": interactive,
                        "interactions": interactions,
                        "parentLocatorId": parent_locator,
                        "path": "/".join([*path, name])[:512],
                    }
                    row["expected_copy"] = row["text"]
                    elements.append(row)
                    if locator_id:
                        by_locator[locator_id] = row
                    elif interactive:
                        missing.append(
                            {"screenId": screen_id, "nodeId": node_id, "name": name, "role": role, "type": node.get("type")}
                        )
            for ix in interactions:
                transitions.append(
                    {
                        "id": f"reaction-{screen_id}-{node_id}-{len(transitions)}",
                        "kind": "reaction",
                        "sourceNodeId": node_id,
                        "sourceName": name,
                        "sourceLocatorId": locator_id,
                        "sourceScreenId": screen_id,
                        "sourceScreenName": frame.get("name"),
                        "destinationNodeId": ix.get("destinationNodeId"),
                        "trigger": {"type": ix.get("trigger")},
                        "action": {"type": ix.get("actionType"), "navigation": ix.get("navigation")},
                        "navigation": ix.get("navigation"),
                        "transition": ix.get("transition"),
                        "conditional": ix.get("conditional"),
                    }
                )
        else:
            for ix in interactions:
                transitions.append(
                    {
                        "id": f"reaction-{screen_id}-{node_id}-{len(transitions)}",
                        "kind": "reaction",
                        "sourceNodeId": node_id,
                        "sourceName": name,
                        "sourceLocatorId": None,
                        "sourceScreenId": screen_id,
                        "sourceScreenName": frame.get("name"),
                        "destinationNodeId": ix.get("destinationNodeId"),
                        "trigger": {"type": ix.get("trigger")},
                        "action": {"type": ix.get("actionType"), "navigation": ix.get("navigation")},
                        "navigation": ix.get("navigation"),
                        "transition": ix.get("transition"),
                        "conditional": ix.get("conditional"),
                    }
                )
        next_parent = locator_id or parent_locator
        for child in node.get("children") or []:
            if isinstance(child, dict):
                walk(child, [*path, name] if depth > 0 else [], next_parent, depth + 1)

    walk(frame, [], None, 0)

    name = frame.get("name")
    fingerprint_src = json.dumps(
        {
            "id": screen_id,
            "name": name,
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
        "originalName": name,
        "code": screen_id,
        "rawFigmaNodeId": screen_id,
        "figmaNodeId": screen_id,
        "classification": classification,
        "parentScreenId": parent_screen_id,
        "pageName": page_name,
        "components": elements,
        "bounds": frame.get("absoluteBoundingBox") or None,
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
        for child in _iter_top_level_frames(page):
            if _is_documentation_map_frame(child.get("name")):
                out.append(child)
    return out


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


def normalize_figma_rest_file(payload: dict[str, Any], *, file_key: str) -> dict[str, Any]:
    """Convert GET /v1/files/:key JSON (or an assembled/reconstructed tree) into the ingest export."""
    document = payload.get("document") or {}
    node_to_screen: dict[str, str] = {}
    screens: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for page in document.get("children") or []:
        if not isinstance(page, dict) or page.get("type") != "CANVAS":
            continue
        for child in _iter_top_level_frames(page):
            if not _is_testable_screen_frame(child):
                excluded.append(
                    {
                        "id": str(child.get("id") or ""),
                        "name": child.get("name"),
                        "reason": "documentation_map"
                        if _is_documentation_map_frame(child.get("name"))
                        else "not_a_screen_frame",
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

    doc_frames = _find_documentation_map_frames(document)
    for doc_map in doc_frames:
        all_connections.extend(_collect_documentation_connectors(doc_map))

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

    def _count(kind: str) -> int:
        return len([c for c in all_connections if c.get("kind") == kind])

    reactions = _count("reaction") + _count("documentation_reaction")
    summary = {
        "parserVersion": PARSER_VERSION,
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
        "interactiveTriggerCount": _count("interactive_trigger"),
        "connectionCount": len(all_connections),
        "excludedDocumentationMap": bool(doc_frames),
        "excludedFrames": excluded,
    }

    exported_at = datetime.now(timezone.utc).isoformat()
    return {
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
        "analysis": {
            "summary": {
                "screenCount": len(screens),
                "uniqueLocatorIds": len(locator_ids),
                "elementCount": element_total,
                "prototypeReactionCount": reactions,
                "source": payload.get("_source") or "figma_api",
                "documentName": payload.get("name"),
            },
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
    if isinstance(screens, list) and screens:
        is_flat_tree = any(
            isinstance(c, dict) and c.get("id") in {str(r.get("id")) for r in screens if isinstance(r, dict)}
            for r in screens
            if isinstance(r, dict)
            for c in r.get("components") or []
        )
        if is_flat_tree:
            return rebuild_export_from_legacy_flat(data, file_key=str(key))
        return data
    raise ValueError("Unsupported Figma JSON: expected REST 'document' or export 'analysis.screens'")
