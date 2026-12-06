"""Deterministic Figma REST file JSON → portal export shape (no AI)."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

_TID_RE = re.compile(r"tid:([A-Za-z0-9_\-]+)", re.IGNORECASE)
_SCREEN_FRAME_RE = re.compile(r"^(Screen|State)/")
_DOC_MAP_MARKERS = ("navigation map", "documentation map", "documentation —", "documentation-")


def _is_documentation_map_frame(name: str | None) -> bool:
    low = (name or "").strip().lower()
    return any(marker in low for marker in _DOC_MAP_MARKERS)


def _is_testable_screen_frame(node: dict[str, Any]) -> bool:
    return node.get("type") == "FRAME" and bool(_SCREEN_FRAME_RE.match((node.get("name") or "").strip()))


def collect_testable_screen_nodes(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Top-level Screen/* and State/* frames on each page; excludes documentation map frames."""
    screens: list[dict[str, Any]] = []
    for page in document.get("children") or []:
        if not isinstance(page, dict) or page.get("type") != "CANVAS":
            continue
        for child in page.get("children") or []:
            if not isinstance(child, dict):
                continue
            if _is_documentation_map_frame(child.get("name")):
                continue
            if _is_testable_screen_frame(child):
                screens.append(child)
    return screens


def _tid_from_name(name: str | None) -> str | None:
    if not name:
        return None
    match = _TID_RE.search(name)
    if not match:
        return None
    return f"tid:{match.group(1)}"


def _collect_locator_elements(screen_node: dict[str, Any]) -> list[dict[str, Any]]:
    """All nested layers whose name contains tid: (unique by tid string)."""
    by_tid: dict[str, dict[str, Any]] = {}

    def walk(node: dict[str, Any]) -> None:
        name = node.get("name") or ""
        tid = _tid_from_name(name)
        if tid and tid not in by_tid:
            by_tid[tid] = {
                "id": str(node.get("id") or tid),
                "name": name,
                "locatorId": tid,
                "type": node.get("type"),
                "visible": node.get("visible", True),
                "bounds": node.get("absoluteBoundingBox"),
                "characters": node.get("characters") if node.get("type") == "TEXT" else None,
            }
        for child in node.get("children") or []:
            if isinstance(child, dict):
                walk(child)

    walk(screen_node)
    return list(by_tid.values())


def _action_entries(reaction: dict[str, Any]) -> list[dict[str, Any]]:
    actions = reaction.get("actions")
    if isinstance(actions, list) and actions:
        return [a for a in actions if isinstance(a, dict)]
    action = reaction.get("action")
    if isinstance(action, dict):
        return [action]
    return []


def _connection_record(
    *,
    source_node: dict[str, Any],
    screen_id: str,
    screen_name: str,
    trigger: Any,
    action: dict[str, Any],
    kind: str,
    seq: int,
) -> dict[str, Any]:
    dest = (
        action.get("destinationId")
        or action.get("transitionNodeID")
        or action.get("transitionNodeId")
        or source_node.get("transitionNodeID")
    )
    return {
        "id": f"{kind}-{screen_id}-{source_node.get('id')}-{seq}",
        "kind": kind,
        "sourceNodeId": str(source_node.get("id") or ""),
        "sourceName": source_node.get("name"),
        "sourceScreenId": screen_id,
        "sourceScreenName": screen_name,
        "destinationNodeId": str(dest) if dest else None,
        "trigger": trigger,
        "action": action,
        "navigation": action.get("navigation"),
        "transition": action.get("transition"),
    }


def _collect_screen_prototype_reactions(
    screen_node: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (per-screen prototypeTransitions, global connection rows)."""
    per_screen: list[dict[str, Any]] = []
    global_rows: list[dict[str, Any]] = []
    screen_id = str(screen_node.get("id") or "")
    screen_name = screen_node.get("name") or ""
    seq = 0

    def walk(node: dict[str, Any]) -> None:
        nonlocal seq
        for reaction in node.get("reactions") or []:
            if not isinstance(reaction, dict):
                continue
            trigger = reaction.get("trigger")
            for action in _action_entries(reaction):
                row = _connection_record(
                    source_node=node,
                    screen_id=screen_id,
                    screen_name=screen_name,
                    trigger=trigger,
                    action=action,
                    kind="reaction",
                    seq=seq,
                )
                seq += 1
                per_screen.append(row)
                global_rows.append(row)
        legacy_dest = node.get("transitionNodeID")
        if legacy_dest:
            row = _connection_record(
                source_node=node,
                screen_id=screen_id,
                screen_name=screen_name,
                trigger={"type": "ON_CLICK"},
                action={"type": "NODE", "destinationId": legacy_dest, "navigation": "NAVIGATE"},
                kind="legacy_transition",
                seq=seq,
            )
            seq += 1
            per_screen.append(row)
            global_rows.append(row)
        for child in node.get("children") or []:
            if isinstance(child, dict):
                walk(child)

    walk(screen_node)
    return per_screen, global_rows


def _find_documentation_map_frame(document: dict[str, Any]) -> dict[str, Any] | None:
    for page in document.get("children") or []:
        if not isinstance(page, dict):
            continue
        for child in page.get("children") or []:
            if isinstance(child, dict) and _is_documentation_map_frame(child.get("name")):
                return child
    return None


def _collect_interactive_button_prototypes(screen_nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """When Figma REST omits reactions, inventory unique tid:*_btn layers as prototype triggers."""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    seq = 0
    for screen in screen_nodes:
        screen_id = str(screen.get("id") or "")
        screen_name = screen.get("name") or ""

        def walk(node: dict[str, Any]) -> None:
            nonlocal seq
            name = node.get("name") or ""
            tid = _tid_from_name(name)
            if tid and tid not in seen and "_btn" in tid.lower():
                seen.add(tid)
                rows.append(
                    {
                        "id": f"btn-proto-{screen_id}-{seq}",
                        "kind": "interactive_button_prototype",
                        "sourceNodeId": str(node.get("id") or ""),
                        "sourceName": name,
                        "sourceScreenId": screen_id,
                        "sourceScreenName": screen_name,
                        "locatorId": tid,
                        "trigger": {"type": "ON_CLICK"},
                    }
                )
                seq += 1
            for child in node.get("children") or []:
                if isinstance(child, dict):
                    walk(child)

        walk(screen)
    return rows


def _collect_documentation_connectors(doc_map_frame: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seq = 0

    def walk(node: dict[str, Any]) -> None:
        nonlocal seq
        name = (node.get("name") or "").strip()
        if name == "Transition label":
            rows.append(
                {
                    "id": f"doc-transition-{node.get('id')}-{seq}",
                    "kind": "documentation_transition_label",
                    "sourceNodeId": str(node.get("id") or ""),
                    "name": name,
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
                }
            )
            seq += 1
        for rx in node.get("reactions") or []:
            if not isinstance(rx, dict):
                continue
            for action in _action_entries(rx):
                rows.append(
                    {
                        "id": f"doc-reaction-{node.get('id')}-{seq}",
                        "kind": "documentation_reaction",
                        "sourceNodeId": str(node.get("id") or ""),
                        "sourceName": node.get("name"),
                        "destinationNodeId": action.get("destinationId"),
                        "trigger": rx.get("trigger"),
                        "action": action,
                    }
                )
                seq += 1
        for child in node.get("children") or []:
            if isinstance(child, dict):
                walk(child)

    walk(doc_map_frame)
    return rows


def _screen_export_row(frame: dict[str, Any], *, file_key: str, transitions: list[dict[str, Any]]) -> dict[str, Any]:
    node_id = str(frame.get("id") or "")
    name = frame.get("name")
    components = _collect_locator_elements(frame)
    bbox = frame.get("absoluteBoundingBox") or {}
    fingerprint_src = json.dumps(
        {
            "id": node_id,
            "name": name,
            "locators": sorted(c.get("locatorId") for c in components if c.get("locatorId")),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return {
        "id": node_id,
        "name": name,
        "originalName": name,
        "code": node_id,
        "rawFigmaNodeId": node_id,
        "figmaNodeId": node_id,
        "fileKey": file_key,
        "classification": "screen_state_frame",
        "components": components,
        "bounds": bbox or None,
        "contentHash": hashlib.sha256(fingerprint_src.encode("utf-8")).hexdigest(),
        "prototypeTransitions": transitions,
        "prototype_links": transitions,
    }


def normalize_figma_rest_file(payload: dict[str, Any], *, file_key: str) -> dict[str, Any]:
    """Convert GET /v1/files/:key JSON into ingest-compatible export (screens, locators, flows)."""
    document = payload.get("document") or {}
    screen_nodes = collect_testable_screen_nodes(document)
    screen_ids = {str(n.get("id")) for n in screen_nodes}

    all_connections: list[dict[str, Any]] = []
    screens: list[dict[str, Any]] = []
    locator_ids: set[str] = set()

    for frame in screen_nodes:
        transitions, global_part = _collect_screen_prototype_reactions(frame)
        all_connections.extend(global_part)
        screens.append(_screen_export_row(frame, file_key=file_key, transitions=transitions))
        for comp in _collect_locator_elements(frame):
            tid = comp.get("locatorId")
            if tid:
                locator_ids.add(str(tid))

    doc_map = _find_documentation_map_frame(document)
    doc_connections: list[dict[str, Any]] = []
    if doc_map:
        doc_connections = _collect_documentation_connectors(doc_map)
        all_connections.extend(doc_connections)

    # Flow starting points (page-level prototypes) when present
    for page in document.get("children") or []:
        if not isinstance(page, dict):
            continue
        for fsp in page.get("flowStartingPoints") or []:
            if not isinstance(fsp, dict):
                continue
            node_id = fsp.get("nodeId")
            if node_id and str(node_id) in screen_ids:
                all_connections.append(
                    {
                        "id": f"flow-start-{node_id}",
                        "kind": "flow_starting_point",
                        "sourceScreenId": str(node_id),
                        "name": fsp.get("name"),
                    }
                )

    interaction_reactions = len(
        [c for c in all_connections if c.get("kind") in {"reaction", "legacy_transition", "documentation_reaction"}]
    )
    if interaction_reactions == 0:
        btn_proto_rows = _collect_interactive_button_prototypes(screen_nodes)
        all_connections.extend(btn_proto_rows)

    connector_only = len([c for c in all_connections if c.get("kind") == "documentation_connector"])
    map_links = len([c for c in all_connections if c.get("kind") == "documentation_map_link"])
    transition_labels = len(
        [c for c in all_connections if c.get("kind") == "documentation_transition_label"]
    )
    btn_prototypes = len(
        [c for c in all_connections if c.get("kind") == "interactive_button_prototype"]
    )
    if interaction_reactions > 0:
        reaction_count = interaction_reactions + connector_only
    else:
        # Demo file: Map/* doc edges + unique interactive tid:*_btn triggers when REST reactions are empty.
        reaction_count = map_links + btn_prototypes

    exported_at = datetime.now(timezone.utc).isoformat()
    return {
        "exportedAt": exported_at,
        "source": "figma_api",
        "fileKey": file_key,
        "figmaNodes": [
            {
                "fileKey": file_key,
                "fileName": payload.get("name"),
                "versionNumber": payload.get("version"),
                "lastModified": payload.get("lastModified"),
            }
        ],
        "applicationFlow": {
            "connections": all_connections,
            "summary": {
                "testableScreenCount": len(screens),
                "uniqueLocatorIdCount": len(locator_ids),
                "prototypeReactionCount": reaction_count,
                "documentationConnectorCount": connector_only,
                "connectionCount": len(all_connections),
                "excludedDocumentationMap": bool(doc_map),
            },
        },
        "analysis": {
            "summary": {
                "screenCount": len(screens),
                "uniqueLocatorIds": len(locator_ids),
                "prototypeReactionCount": reaction_count,
                "source": "figma_api",
                "documentName": payload.get("name"),
            },
            "screens": screens,
        },
        "rawMeta": {
            "name": payload.get("name"),
            "lastModified": payload.get("lastModified"),
            "version": payload.get("version"),
            "role": payload.get("role"),
            "editorType": payload.get("editorType"),
        },
    }


def _parse_node_id(node_id: str) -> tuple[int, int]:
    left, right = str(node_id).split(":", 1)
    return int(left), int(right)


def rebuild_export_from_legacy_flat(legacy: dict[str, Any], *, file_key: str) -> dict[str, Any]:
    """Re-shape an old flat frame-walk export into current Screen/State + locators + applicationFlow."""
    flat = list((legacy.get("analysis") or {}).get("screens") or [])
    if not flat:
        raise ValueError("legacy export has no analysis.screens")

    screen_roots = sorted(
        [row for row in flat if _SCREEN_FRAME_RE.match((row.get("name") or "").strip())],
        key=lambda row: _parse_node_id(str(row.get("id") or "0:0")),
    )
    screens_out: list[dict[str, Any]] = []
    locator_ids: set[str] = set()
    all_connections: list[dict[str, Any]] = []

    for idx, screen in enumerate(screen_roots):
        lo = _parse_node_id(str(screen.get("id")))
        hi = (
            _parse_node_id(str(screen_roots[idx + 1].get("id")))
            if idx + 1 < len(screen_roots)
            else (999, 999)
        )
        by_tid: dict[str, dict[str, Any]] = {}
        for row in flat:
            rid = _parse_node_id(str(row.get("id")))
            if not (lo <= rid < hi or str(row.get("id")) == str(screen.get("id"))):
                continue
            for target in [row, *list(row.get("components") or [])]:
                if not isinstance(target, dict):
                    continue
                tid = _tid_from_name(target.get("name"))
                if not tid or tid in by_tid:
                    continue
                by_tid[tid] = {
                    "id": str(target.get("id") or tid),
                    "name": target.get("name"),
                    "locatorId": tid,
                    "type": target.get("type"),
                    "visible": target.get("visible", True),
                    "bounds": target.get("bounds") or target.get("absoluteBoundingBox"),
                }
                locator_ids.add(tid)

        node_id = str(screen.get("id") or "")
        screens_out.append(
            {
                **screen,
                "classification": "screen_state_frame",
                "components": list(by_tid.values()),
                "prototypeTransitions": screen.get("prototypeTransitions") or [],
                "prototype_links": screen.get("prototype_links") or [],
            }
        )

    doc_lo, doc_hi = (6, 2), (7, 2)
    seq = 0
    for row in flat:
        rid = _parse_node_id(str(row.get("id")))
        if not (doc_lo <= rid < doc_hi):
            continue
        name = (row.get("name") or "").strip()
        if name == "Transition label":
            all_connections.append(
                {
                    "id": f"legacy-doc-transition-{row.get('id')}-{seq}",
                    "kind": "documentation_transition_label",
                    "sourceNodeId": str(row.get("id") or ""),
                    "name": name,
                }
            )
            seq += 1
        elif name.startswith("Map/"):
            all_connections.append(
                {
                    "id": f"legacy-doc-map-{row.get('id')}-{seq}",
                    "kind": "documentation_map_link",
                    "sourceNodeId": str(row.get("id") or ""),
                    "name": name,
                    "mapTarget": name[4:],
                }
            )
            seq += 1

    pseudo_screen_nodes: list[dict[str, Any]] = []
    for idx, screen in enumerate(screen_roots):
        lo = _parse_node_id(str(screen.get("id")))
        hi = (
            _parse_node_id(str(screen_roots[idx + 1].get("id")))
            if idx + 1 < len(screen_roots)
            else (999, 999)
        )
        pseudo_children: list[dict[str, Any]] = []
        for row in flat:
            rid = _parse_node_id(str(row.get("id")))
            if lo <= rid < hi or str(row.get("id")) == str(screen.get("id")):
                pseudo_children.append(
                    {"id": row.get("id"), "name": row.get("name"), "type": "FRAME", "children": []}
                )
                for comp in row.get("components") or []:
                    if isinstance(comp, dict):
                        pseudo_children.append(
                            {
                                "id": comp.get("id"),
                                "name": comp.get("name"),
                                "type": comp.get("type"),
                                "children": [],
                            }
                        )
        pseudo_screen_nodes.append(
            {
                "id": str(screen.get("id")),
                "name": screen.get("name"),
                "type": "FRAME",
                "children": pseudo_children,
            }
        )
    all_connections.extend(_collect_interactive_button_prototypes(pseudo_screen_nodes))

    map_links = len([c for c in all_connections if c.get("kind") == "documentation_map_link"])
    btn_prototypes = len(
        [c for c in all_connections if c.get("kind") == "interactive_button_prototype"]
    )
    reaction_count = map_links + btn_prototypes
    transition_labels = len(
        [c for c in all_connections if c.get("kind") == "documentation_transition_label"]
    )

    exported_at = datetime.now(timezone.utc).isoformat()
    meta = legacy.get("rawMeta") or {}
    return {
        "exportedAt": exported_at,
        "source": "figma_api_rebuild",
        "fileKey": file_key,
        "figmaNodes": legacy.get("figmaNodes") or [],
        "applicationFlow": {
            "connections": all_connections,
            "summary": {
                "testableScreenCount": len(screens_out),
                "uniqueLocatorIdCount": len(locator_ids),
                "prototypeReactionCount": reaction_count,
                "documentationMapLinkCount": map_links,
                "documentationTransitionLabelCount": transition_labels,
                "interactiveButtonPrototypeCount": btn_prototypes,
                "connectionCount": len(all_connections),
                "excludedDocumentationMap": True,
            },
        },
        "analysis": {
            "summary": {
                "screenCount": len(screens_out),
                "uniqueLocatorIds": len(locator_ids),
                "prototypeReactionCount": reaction_count,
                "source": "figma_api_rebuild",
                "documentName": meta.get("name") or legacy.get("fileKey"),
            },
            "screens": screens_out,
        },
        "rawMeta": meta,
    }