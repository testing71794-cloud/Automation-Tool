"""Seed and query NavFlow rows from dfd_nav_map.json; resolve case→nav targets for nav.py."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import DATA_DIR
from app.models import NavFlow, Screen

DEFAULT_DFD_NAV_MAP = DATA_DIR / "suite_build" / "automation_cache" / "dfd_nav_map.json"

# Runtime tile name used by open_create_tile (DFD "AI tools" → Sprocket AI a11y).
_TILE_ALIASES = {
    "ai tools": "Sprocket AI",
    "ai tool": "Sprocket AI",
    "sprocket ai": "Sprocket AI",
}


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads_list(raw: str | None) -> list[Any]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def _loads_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def load_dfd_nav_map(path: str | Path | None = None) -> dict[str, Any]:
    source = Path(path) if path else DEFAULT_DFD_NAV_MAP
    if not source.is_file():
        return {}
    return json.loads(source.read_text(encoding="utf-8"))


def normalize_tile_name(tile: str | None) -> str | None:
    if not tile:
        return None
    key = str(tile).strip()
    return _TILE_ALIASES.get(key.lower(), key)


def _screen_lookup(db: Session, project_id: int) -> dict[str, int]:
    """Map lowercased screen name / screen_code → screen.id."""
    mapping: dict[str, int] = {}
    for row in db.scalars(select(Screen).where(Screen.project_id == project_id)).all():
        if row.screen_code:
            mapping[row.screen_code.lower()] = row.id
        if row.name:
            mapping[row.name.lower()] = row.id
            token = row.name.split(" ")[0].strip().lower()
            if token:
                mapping.setdefault(token, row.id)
    return mapping


def _resolve_screen_id(lookup: dict[str, int], hint: str | None) -> int | None:
    if not hint:
        return None
    key = str(hint).strip().lower()
    if key in lookup:
        return lookup[key]
    for name, sid in lookup.items():
        if key in name or name in key:
            return sid
    return None


def _upsert_flow(
    db: Session,
    project_id: int,
    flow_key: str,
    *,
    steps: Any,
    from_screen_id: int | None = None,
    to_screen_id: int | None = None,
    case_ids: list[str] | None = None,
) -> NavFlow:
    existing = db.scalar(
        select(NavFlow)
        .where(NavFlow.project_id == project_id, NavFlow.flow_key == flow_key)
        .execution_options(include_removed_screens=True)
    )
    payload = {
        "from_screen_id": from_screen_id,
        "to_screen_id": to_screen_id,
        "steps_json": _dumps(steps) if steps is not None else None,
        "case_ids_json": _dumps(case_ids or []),
    }
    if existing:
        for key, value in payload.items():
            setattr(existing, key, value)
        return existing
    row = NavFlow(project_id=project_id, flow_key=flow_key, **payload)
    db.add(row)
    return row


def _case_ids_for_action(case_runtime: dict[str, Any], action: str, tile: str | None = None) -> list[str]:
    out: list[str] = []
    for case_id, body in case_runtime.items():
        if str(case_id).startswith("_") or not isinstance(body, dict):
            continue
        if body.get("action") != action:
            continue
        if tile is not None:
            mapped = normalize_tile_name(body.get("tile"))
            if mapped != tile:
                continue
        out.append(str(case_id))
    return sorted(out)


def build_flows_from_dfd_map(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten dfd_nav_map.json into NavFlow seed records (deterministic)."""
    flows: list[dict[str, Any]] = []
    case_runtime = data.get("case_runtime_nav") or {}
    if not isinstance(case_runtime, dict):
        case_runtime = {}

    dfd1 = data.get("dfd1_auth") or {}
    if dfd1.get("order"):
        flows.append(
            {
                "flow_key": "dfd1.auth.order",
                "steps": {"order": dfd1.get("order"), "onboarding_advance": dfd1.get("onboarding_advance")},
                "from_hint": "launch",
                "to_hint": "sign_up_screen",
                "case_ids": [],
            }
        )
    for branch, body in (dfd1.get("sign_up_branches") or {}).items():
        flows.append(
            {
                "flow_key": f"dfd1.auth.sign_up.{branch}",
                "steps": body,
                "from_hint": "sign_up_screen",
                "to_hint": "home",
                "case_ids": [],
            }
        )
    for branch, body in (dfd1.get("login_branches") or {}).items():
        flows.append(
            {
                "flow_key": f"dfd1.auth.login.{branch}",
                "steps": body,
                "from_hint": "login_screen",
                "to_hint": "home",
                "case_ids": [],
            }
        )

    dfd2 = data.get("dfd2_home_create") or {}
    collage_cases = _case_ids_for_action(case_runtime, "create_tile", "Collage Maker")
    if dfd2.get("home_tabs") or dfd2.get("create_tiles_order"):
        flows.append(
            {
                "flow_key": "dfd2.home_create.shell",
                "steps": {
                    "home_tabs": dfd2.get("home_tabs"),
                    "create_tiles_order": dfd2.get("create_tiles_order"),
                    "create_tile_runtime_labels": dfd2.get("create_tile_runtime_labels"),
                    "extra_create_discovery": dfd2.get("extra_create_discovery"),
                },
                "from_hint": "home",
                "to_hint": "create",
                "case_ids": collage_cases or ["SENSE-UI-0078", "SENSE-UI-0079"],
            }
        )

    flow_case_hints = {
        "gallery": _case_ids_for_action(case_runtime, "create_tile", "Quick Print")
        + _case_ids_for_action(case_runtime, "create_tile", "Collage Maker")
        + _case_ids_for_action(case_runtime, "create_tile", "Pre-Cut Stickers")
        + _case_ids_for_action(case_runtime, "create_tile", "Tile Print"),
        "ai": _case_ids_for_action(case_runtime, "create_tile", "Sprocket AI"),
        "camera": _case_ids_for_action(case_runtime, "create_tile", "Photobooth")
        + _case_ids_for_action(case_runtime, "create_tile", "Photo ID"),
        "more_menu": _case_ids_for_action(case_runtime, "more_menu"),
        # custom_sdk / video_frames are not Create-home tiles — no case_runtime_nav yet
        "custom_sdk": [],
        "video_frames": [],
    }

    for name, body in (dfd2.get("flows") or {}).items():
        path = body.get("path") if isinstance(body, dict) else None
        flows.append(
            {
                "flow_key": f"dfd2.home_create.{name}",
                "steps": body,
                "from_hint": "create" if name != "more_menu" else "home",
                "to_hint": (path[-1] if isinstance(path, list) and path else name),
                "case_ids": sorted(set(flow_case_hints.get(name, []))),
            }
        )

    # Authoritative per-case runtime targets (consumed by navigate_for_case).
    if case_runtime:
        cleaned = {
            cid: body
            for cid, body in case_runtime.items()
            if not str(cid).startswith("_") and isinstance(body, dict)
        }
        flows.append(
            {
                "flow_key": "runtime.case_nav",
                "steps": cleaned,
                "from_hint": "home",
                "to_hint": None,
                "case_ids": sorted(cleaned.keys()),
            }
        )

    printer = data.get("printer_sense_5089") or {}
    if printer:
        flows.append(
            {
                "flow_key": "printer.sense_5089",
                "steps": printer,
                "from_hint": "home",
                "to_hint": "printer",
                "case_ids": [],
            }
        )
        rate = printer.get("rate_app") or {}
        if rate:
            flows.append(
                {
                    "flow_key": "policy.rate_app",
                    "steps": rate,
                    "from_hint": rate.get("screen") or "MS_03A_Rate App Pop Up",
                    "to_hint": "home",
                    "case_ids": [],
                }
            )

    rate_policy = data.get("rate_app_policy")
    if rate_policy:
        flows.append(
            {
                "flow_key": "policy.rate_app_global",
                "steps": rate_policy,
                "from_hint": rate_policy.get("screen"),
                "to_hint": "home",
                "case_ids": [],
            }
        )

    if data.get("execution_priority"):
        flows.append(
            {
                "flow_key": "meta.execution_priority",
                "steps": {"priority": data.get("execution_priority")},
                "from_hint": None,
                "to_hint": None,
                "case_ids": [],
            }
        )

    return flows


def seed_nav_flows_from_dfd_map(
    db: Session,
    project_id: int,
    *,
    path: str | Path | None = None,
    allow_global_legacy: bool = True,
) -> dict[str, Any]:
    source = Path(path) if path else DEFAULT_DFD_NAV_MAP
    if not path and not allow_global_legacy:
        return {
            "source_path": str(source),
            "upserted": 0,
            "message": "Shared legacy dfd_nav_map skipped (not project-scoped; explicit consent required)",
            "missing": True,
        }
    if not source.is_file():
        return {
            "source_path": str(source),
            "upserted": 0,
            "message": f"dfd_nav_map not found at {source}",
            "missing": True,
        }
    data = json.loads(source.read_text(encoding="utf-8"))
    lookup = _screen_lookup(db, project_id)
    specs = build_flows_from_dfd_map(data)
    upserted = 0
    for spec in specs:
        _upsert_flow(
            db,
            project_id,
            spec["flow_key"],
            steps=spec.get("steps"),
            from_screen_id=_resolve_screen_id(lookup, spec.get("from_hint")),
            to_screen_id=_resolve_screen_id(lookup, spec.get("to_hint")),
            case_ids=spec.get("case_ids") or [],
        )
        upserted += 1
    db.commit()
    return {
        "source_path": str(source),
        "upserted": upserted,
        "message": f"Seeded {upserted} NavFlow rows from {source.name}",
        "missing": False,
        "case_nav_count": len(
            [
                cid
                for cid, body in (data.get("case_runtime_nav") or {}).items()
                if not str(cid).startswith("_") and isinstance(body, dict)
            ]
        ),
    }


def seed_nav_flows_from_figma_export(
    db: Session,
    project_id: int,
    data: dict[str, Any],
) -> dict[str, Any]:
    """Upsert NavFlow rows from applicationFlow.connections in a Figma export/archive."""
    connections = ((data.get("applicationFlow") or {}).get("connections") or [])
    if not connections:
        return {
            "upserted": 0,
            "message": "No applicationFlow.connections in Figma export",
            "missing": True,
        }
    return rebuild_figma_nav_flows(db, project_id, data)


def rebuild_nav_flows_from_latest_figma(
    db: Session,
    project_id: int,
) -> dict[str, Any]:
    """Re-parse the project's latest archived Figma JSON and rebuild resolved/unresolved nav edges."""
    from app.models import FigmaVersion
    from app.services.figma_api_parse import normalize_any_figma_json
    from app.services.figma_ingest import primary_version_clause

    versions = list(
        db.scalars(
            select(FigmaVersion)
            .where(FigmaVersion.project_id == project_id, primary_version_clause())
            .order_by(FigmaVersion.fetched_at.desc(), FigmaVersion.id.desc())
        ).all()
    )
    chosen_path: Path | None = None
    chosen_key: str | None = None
    for fv in versions:
        if fv.export_path and Path(fv.export_path).is_file():
            raw = json.loads(Path(fv.export_path).read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                continue  # e.g. suite_build_summary archives are lists, not Figma exports
            norm = normalize_any_figma_json(raw, file_key=fv.file_key)
            if (norm.get("applicationFlow") or {}).get("summary", {}).get("parserVersion") == "2":
                return rebuild_figma_nav_flows(db, project_id, norm)
            if chosen_path is None:
                chosen_path = Path(fv.export_path)
                chosen_key = fv.file_key
    if chosen_path is None:
        return {
            "resolved_edges": 0,
            "unresolved": 0,
            "upserted": 0,
            "missing": True,
            "message": "No archived Figma export found for this project; ingest or import Figma JSON first.",
        }
    raw = json.loads(chosen_path.read_text(encoding="utf-8"))
    norm = normalize_any_figma_json(raw, file_key=chosen_key)
    return rebuild_figma_nav_flows(db, project_id, norm)


# ---------------------------------------------------------------------------
# Figma navigation resolution v2 (deterministic, zero AI, never invents edges)
# ---------------------------------------------------------------------------

NAV_V2_PREFIX = "figma.nav."
_NAV_ROLES = {"button", "link", "tab", "gesture_region", "list_item"}
_ROLE_TOKENS = {"btn", "button", "link", "cta", "tab", "item", "txt", "input", "toggle", "region", "swipe"}
_EVIDENCE_ORDER = (
    "figma_reaction",
    "documentation_connector",
    "documentation_map_row",
    "visual_navigation_route",
    "tid_name_match",
    "approved_kb_rule",
)


def _tokens(text: str | None) -> list[str]:
    import re as _re

    raw = (text or "").strip()
    for prefix in ("Screen/", "State/", "Map/", "tid:"):
        if raw.startswith(prefix):
            raw = raw[len(prefix) :]
    return [t for t in _re.split(r"[^a-z0-9]+", raw.lower()) if t]


def _short_hash(*parts: Any) -> str:
    import hashlib

    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:10]


class _ScreenIndex:
    def __init__(self, screens: list[Screen]) -> None:
        self.screens = screens
        self.by_node = {str(s.figma_node_id): s for s in screens if s.figma_node_id}
        self.by_code = {str(s.screen_code).strip().lower(): s for s in screens if s.screen_code}
        self.tokens = {s.id: _tokens(s.name or s.screen_code) for s in screens}
        self.bounds: dict[int, dict[str, float]] = {}
        for s in screens:
            fp = _loads_dict(s.fingerprint)
            raw_b = fp.get("bounds")
            if isinstance(raw_b, dict):
                try:
                    self.bounds[s.id] = {
                        "x": float(raw_b["x"]),
                        "y": float(raw_b["y"]),
                        "width": float(raw_b.get("width") or 0.0),
                        "height": float(raw_b.get("height") or 0.0),
                    }
                except (KeyError, TypeError, ValueError):
                    pass

    def by_point(self, pt: dict[str, Any] | None, *, max_distance: float = 220.0) -> tuple[Screen | None, str, list[int]]:
        """Resolve a canvas point to a unique nearby/containing screen bounding box."""
        if not isinstance(pt, dict) or not self.bounds:
            return None, "no_bounds", []
        try:
            px, py = float(pt["x"]), float(pt["y"])
        except (KeyError, TypeError, ValueError):
            return None, "invalid_point", []
        scored: list[tuple[float, Screen]] = []
        for s in self.screens:
            box = self.bounds.get(s.id)
            if not box:
                continue
            dx = max(box["x"] - px, 0.0, px - (box["x"] + box["width"]))
            dy = max(box["y"] - py, 0.0, py - (box["y"] + box["height"]))
            dist = (dx * dx + dy * dy) ** 0.5
            if dist <= max_distance:
                scored.append((dist, s))
        if not scored:
            return None, "out_of_range", []
        scored.sort(key=lambda item: item[0])
        if len(scored) == 1:
            return scored[0][1], "bounds_proximity", [scored[0][1].id]
        # Require a clear margin over the runner-up so ambiguous points are never guessed.
        if scored[1][0] - scored[0][0] >= 25.0:
            return scored[0][1], "bounds_proximity", [scored[0][1].id]
        return None, "bounds_ambiguous", [s.id for _, s in scored[:4]]

    def by_hint(self, hint: str | None) -> tuple[Screen | None, str, list[int]]:
        """Resolve an explicit screen code or exact screen name hint without guessing."""
        if not hint:
            return None, "missing", []
        low = hint.strip().lower()
        if low in self.by_code:
            hit = self.by_code[low]
            return hit, "screen_code_exact", [hit.id]
        return self.by_name(hint)

    def by_name(self, target: str | None, title: str | None = None) -> tuple[Screen | None, str, list[int]]:
        """Return (screen, match_rule, candidate_ids). Exact or unique token-subset only."""
        for probe, rule in ((title, "title_exact"), (target, "name_exact")):
            if not probe:
                continue
            want = _tokens(probe)
            if not want:
                continue
            exact = [s for s in self.screens if self.tokens[s.id] == want]
            if len(exact) == 1:
                return exact[0], rule, [exact[0].id]
        want = _tokens(target)
        if len(want) < 2:
            cands = [s.id for s in self.screens if want and set(want) <= set(self.tokens[s.id])]
            return None, "ambiguous_or_none", cands
        subset = [s for s in self.screens if set(want) <= set(self.tokens[s.id])]
        if len(subset) == 1:
            return subset[0], "name_token_subset_unique", [subset[0].id]
        partial = [s.id for s in self.screens if set(want) & set(self.tokens[s.id])]
        return None, "ambiguous_or_none", [s.id for s in subset] or partial[:6]

    def family(self, screen: Screen) -> set[str]:
        toks = self.tokens.get(screen.id) or []
        return {toks[0]} if toks else set()


def resolve_navigation(screens: list[Screen], connections: list[dict[str, Any]]) -> dict[str, Any]:
    """Resolve source → trigger → destination edges from a normalized Figma export.

    Priority: Figma reactions → documentation connectors → documentation-map row sequences →
    TestID trigger names. Anything that cannot be tied to two real screens is returned as
    unresolved with candidates; nothing is guessed.
    """
    idx = _ScreenIndex(screens)
    screens_by_id = {s.id: s for s in screens}
    edges: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    map_node_screen: dict[str, tuple[Screen | None, str, list[int], dict[str, Any]]] = {}

    for conn in connections:
        if conn.get("kind") == "documentation_map_link":
            node_id = str(conn.get("sourceNodeId") or "")
            map_node_screen[node_id] = (*idx.by_name(conn.get("mapTarget"), conn.get("title")), conn)
        if conn.get("kind") == "documentation_map_row":
            for n in conn.get("nodes") or []:
                node_id = str(n.get("nodeId") or "")
                if node_id not in map_node_screen:
                    map_node_screen[node_id] = (*idx.by_name(n.get("mapTarget"), n.get("title")), n)

    def _endpoint(node_id: Any) -> Screen | None:
        if not node_id:
            return None
        key = str(node_id)
        if key in idx.by_node:
            return idx.by_node[key]
        hit = map_node_screen.get(key)
        return hit[0] if hit else None

    def _add_edge(src: Screen, dst: Screen, **fields: Any) -> None:
        edges.append({"from_screen_id": src.id, "to_screen_id": dst.id, "from_code": src.screen_code, "to_code": dst.screen_code, **fields})

    for conn in connections:
        kind = conn.get("kind")
        if kind in {"reaction", "legacy_transition", "documentation_reaction"}:
            src = idx.by_node.get(str(conn.get("sourceScreenId") or "")) or _endpoint(conn.get("sourceNodeId"))
            dst = idx.by_node.get(str(conn.get("destinationScreenId") or "")) or _endpoint(conn.get("destinationNodeId"))
            nav = conn.get("navigation") or (conn.get("action") or {}).get("navigation")
            action_type = (conn.get("action") or {}).get("type")
            trigger = {
                "type": (conn.get("trigger") or {}).get("type") if isinstance(conn.get("trigger"), dict) else conn.get("trigger"),
                "timeout": (conn.get("trigger") or {}).get("timeout") if isinstance(conn.get("trigger"), dict) else None,
                "locatorId": conn.get("sourceLocatorId"),
                "nodeId": conn.get("sourceNodeId"),
                "name": conn.get("sourceName"),
                "direction": conn.get("direction"),
            }
            if src and dst and src.id != dst.id:
                _add_edge(
                    src,
                    dst,
                    evidence="figma_reaction",
                    confidence="high",
                    trigger=trigger,
                    navigation=nav,
                    transition=conn.get("transition"),
                    direction=conn.get("direction"),
                    duration=conn.get("duration"),
                    overlay=bool(conn.get("overlay")) or nav == "OVERLAY",
                    conditional=bool(conn.get("conditional")),
                    condition=conn.get("condition"),
                    source_ref=conn.get("id"),
                )
            elif action_type == "SET_VARIABLE" or nav == "CHANGE_TO" or conn.get("stateChange"):
                # Component state change within a screen — not an unresolved cross-screen navigation flow.
                continue
            elif action_type in {"BACK", "CLOSE"} or nav in {"BACK", "CLOSE", "CLOSE_OVERLAY"}:
                unresolved.append(
                    {
                        "source_ref": conn.get("id"),
                        "evidence": "figma_reaction",
                        "from_screen_id": src.id if src else None,
                        "source_screen_name": src.name if src else None,
                        "trigger": trigger,
                        "navigation": nav or action_type,
                        "reason": f"{nav or action_type} action returns to the previous screen or closes overlay; destination depends on history",
                        "resolution_status": "history_dependent",
                        "candidates": [],
                    }
                )
            elif not (src and dst):
                unresolved.append(
                    {
                        "source_ref": conn.get("id"),
                        "evidence": "figma_reaction",
                        "from_screen_id": src.id if src else None,
                        "source_screen_name": src.name if src else None,
                        "trigger": trigger,
                        "navigation": nav or action_type,
                        "reason": (
                            f"Reaction destination node '{conn.get('destinationNodeId')}' is outside the imported screen set"
                            if conn.get("destinationNodeId")
                            else "Reaction has no destination screen in Figma"
                        ),
                        "resolution_status": (
                            "missing_destination_screen" if conn.get("destinationNodeId") else "missing_destination"
                        ),
                        "destination_node_id": conn.get("destinationNodeId"),
                        "candidates": [],
                    }
                )
        elif kind == "documentation_connector":
            src = _endpoint(conn.get("sourceNodeId"))
            dst = _endpoint(conn.get("destinationNodeId"))
            if src and dst and src.id != dst.id:
                _add_edge(
                    src,
                    dst,
                    evidence="documentation_connector",
                    confidence="high",
                    trigger={"type": None, "label": conn.get("label")},
                    source_ref=conn.get("id"),
                )
            else:
                unresolved.append(
                    {
                        "source_ref": conn.get("id"),
                        "evidence": "documentation_connector",
                        "from_screen_id": src.id if src else None,
                        "reason": "Connector endpoint is not a resolvable screen",
                        "candidates": [],
                    }
                )
        elif kind == "documentation_map_row":
            nodes = conn.get("nodes") or []
            labels = {int(l.get("afterIndex", -9)): l for l in conn.get("labels") or []}
            for i in range(len(nodes) - 1):
                a, b = nodes[i], nodes[i + 1]
                ra = map_node_screen.get(str(a.get("nodeId")))
                rb = map_node_screen.get(str(b.get("nodeId")))
                label = labels.get(i) or {}
                src, src_rule, src_cands = (ra[0], ra[1], ra[2]) if ra else (None, "missing", [])
                dst, dst_rule, dst_cands = (rb[0], rb[1], rb[2]) if rb else (None, "missing", [])
                path = {"id": conn.get("id"), "name": conn.get("rowName"), "section": conn.get("sectionName"), "index": i}
                trigger = {"type": None, "label": label.get("action"), "label_node_id": label.get("nodeId")}
                if src and dst and src.id != dst.id:
                    conf = "high" if {src_rule, dst_rule} <= {"title_exact", "name_exact"} else "medium"
                    _add_edge(
                        src,
                        dst,
                        evidence="documentation_map_row",
                        confidence=conf,
                        match_rules=[src_rule, dst_rule],
                        trigger=trigger,
                        path=path,
                        source_ref=f"{conn.get('id')}#{i}",
                        map_nodes=[a.get("mapTarget"), b.get("mapTarget")],
                    )
                elif src and dst:
                    continue
                else:
                    missing = [m for m, s in ((a, src), (b, dst)) if s is None]
                    reason_str = (
                        "Documentation map step names do not uniquely match a screen: "
                        + ", ".join(repr(m.get("mapTarget")) for m in missing)
                    )
                    if src is not None and dst is None:
                        from app.services.knowledge import PERMANENT_NAV_ERROR_RULE_KEY, RESOLUTION_SOURCE_KB_RULE
                        from app.services.nav_error_kb_rule import is_error_or_unsuccessful_navigation

                        kb_ok, kb_reason = is_error_or_unsuccessful_navigation(
                            source_screen_name=src.name,
                            source_screen_code=src.screen_code,
                            destination_screen_id=None,
                            payload={
                                "path": path,
                                "trigger": trigger,
                                "map_nodes": [a.get("mapTarget"), b.get("mapTarget")],
                                "from_screen_id": src.id,
                                "candidates": sorted(set(dst_cands)),
                            },
                            reason=reason_str,
                        )
                        if kb_ok:
                            _add_edge(
                                src,
                                src,
                                evidence="approved_kb_rule",
                                confidence="high",
                                resolution="approved_kb_rule",
                                resolution_source=RESOLUTION_SOURCE_KB_RULE,
                                kb_rule_key=PERMANENT_NAV_ERROR_RULE_KEY,
                                same_screen_stay=True,
                                verify_error_message=True,
                                confirm_no_unintended_navigation=True,
                                rule_reason=kb_reason,
                                trigger=trigger,
                                path=path,
                                source_ref=f"{conn.get('id')}#{i}",
                                map_nodes=[a.get("mapTarget"), b.get("mapTarget")],
                            )
                            continue
                    unresolved.append(
                        {
                            "source_ref": f"{conn.get('id')}#{i}",
                            "evidence": "documentation_map_row",
                            "from_screen_id": src.id if src else None,
                            "to_screen_id": dst.id if dst else None,
                            "path": path,
                            "trigger": trigger,
                            "map_nodes": [a.get("mapTarget"), b.get("mapTarget")],
                            "reason": reason_str,
                            "candidates": sorted(set((src_cands if src is None else []) + (dst_cands if dst is None else []))),
                        }
                    )
        elif kind == "visual_navigation_route":
            geom = conn.get("geometry") if isinstance(conn.get("geometry"), dict) else {}
            start_pt = geom.get("startPoint")
            end_pt = geom.get("endPoint")
            src_hint = conn.get("sourceHint")
            dst_hint = conn.get("destinationHint")

            src, src_rule, src_cands = idx.by_point(start_pt)
            if src is None and src_hint:
                h_src, h_rule, h_cands = idx.by_hint(src_hint)
                if h_src is not None:
                    src, src_rule, src_cands = h_src, h_rule, h_cands
                else:
                    src_cands = sorted(set(src_cands + h_cands))

            dst, dst_rule, dst_cands = idx.by_point(end_pt)
            if dst is None and dst_hint:
                h_dst, h_rule, h_cands = idx.by_hint(dst_hint)
                if h_dst is not None:
                    dst, dst_rule, dst_cands = h_dst, h_rule, h_cands
                else:
                    dst_cands = sorted(set(dst_cands + h_cands))

            route_meta = {
                "connector_node_id": conn.get("connectorNodeId"),
                "connector_name": conn.get("connectorName"),
                "label_node_id": conn.get("labelNodeId"),
                "label_text": conn.get("labelText"),
                "container_node_id": conn.get("containerNodeId"),
                "container_name": conn.get("containerName"),
                "direction": conn.get("direction"),
                "geometry": geom,
                "source_hint": src_hint,
                "destination_hint": dst_hint,
            }
            trigger = {
                "type": None,
                "label": conn.get("labelText") or conn.get("connectorName"),
                "label_node_id": conn.get("labelNodeId"),
                "connector_node_id": conn.get("connectorNodeId"),
                "direction": conn.get("direction"),
            }
            if src and dst and src.id != dst.id:
                existing_pairs = {
                    (e["from_screen_id"], e["to_screen_id"])
                    for e in edges
                    if e.get("evidence") in {"figma_reaction", "visual_navigation_route"}
                }
                if (src.id, dst.id) in existing_pairs:
                    # Native prototype reaction or earlier visual route already covers this transition.
                    continue
                # Guard against false weak-proximity bindings when label doesn't match and destination screen is missing
                if src_rule == "bounds_proximity" and dst_rule == "bounds_proximity" and not (conn.get("labelText") or conn.get("connectorName")):
                    continue
                conf = "high" if {src_rule, dst_rule} <= {"bounds_proximity", "screen_code_exact"} else "medium"
                _add_edge(
                    src,
                    dst,
                    evidence="visual_navigation_route",
                    confidence=conf,
                    supplementary=True,
                    match_rules=[src_rule, dst_rule],
                    trigger=trigger,
                    source_ref=conn.get("id"),
                    **route_meta,
                )
            else:
                # Skip unresolved visual route if a figma_reaction already covers the transition
                # (either as an unresolved reaction with the same label from the same source,
                # OR as a resolved figma_reaction from any candidate source to the destination / matching label).
                lbl_norm = (conn.get("labelText") or conn.get("connectorName") or "").strip().lower()
                cand_sources = set(src_cands) | ({src.id} if src else set())
                already_covered_by_reaction = False
                if dst is not None and cand_sources:
                    already_covered_by_reaction = any(
                        e.get("evidence") == "figma_reaction"
                        and e.get("to_screen_id") == dst.id
                        and e.get("from_screen_id") in cand_sources
                        for e in edges
                    )
                if not already_covered_by_reaction and lbl_norm and cand_sources:
                    already_covered_by_reaction = any(
                        e.get("evidence") == "figma_reaction"
                        and e.get("from_screen_id") in cand_sources
                        and (
                            lbl_norm in ((e.get("trigger") or {}).get("name") or "").lower()
                            or lbl_norm in (
                                (screens_by_id.get(e.get("to_screen_id")).name or "").lower()
                                if screens_by_id.get(e.get("to_screen_id"))
                                else ""
                            )
                        )
                        for e in edges
                    )
                if already_covered_by_reaction:
                    continue
                if src and lbl_norm and any(
                    u.get("from_screen_id") == src.id
                    and u.get("evidence") == "figma_reaction"
                    and lbl_norm in ((u.get("trigger") or {}).get("name") or "").lower()
                    for u in unresolved
                ):
                    continue
                unresolved.append(
                    {
                        "source_ref": conn.get("id"),
                        "evidence": "visual_navigation_route",
                        "from_screen_id": src.id if src else None,
                        "source_screen_name": src.name if src else None,
                        "to_screen_id": dst.id if dst else None,
                        "trigger": trigger,
                        "reason": (
                            "Visual navigation route has no imported mobile screen frames to bind to"
                            if not screens
                            else f"Visual navigation route endpoints could not be unambiguously resolved (src={src_rule}, dst={dst_rule})"
                        ),
                        "resolution_status": "unresolved_visual_route",
                        "candidates": sorted(set((src_cands if src is None else []) + (dst_cands if dst is None else []))),
                        **route_meta,
                    }
                )
        elif kind == "interactive_trigger":
            if conn.get("role") not in _NAV_ROLES:
                continue
            if (conn.get("sourceName") or "").strip().lower() in {"buttons", "button group", "actions"}:
                continue
            src = idx.by_node.get(str(conn.get("sourceScreenId") or ""))
            locator_id = conn.get("locatorId")
            trigger = {"type": (conn.get("trigger") or {}).get("type"), "locatorId": locator_id, "nodeId": conn.get("sourceNodeId"), "name": conn.get("sourceName")}
            dst = None
            if src and locator_id:
                remaining = [t for t in _tokens(locator_id) if t not in _ROLE_TOKENS and t not in idx.family(src)]
                if remaining:
                    want = remaining
                    exact = [s for s in screens if idx.tokens[s.id] == want and s.id != src.id]
                    base = [s for s in exact if (s.name or "").startswith("Screen/")] or exact
                    if len(base) == 1:
                        dst = base[0]
            if src and dst:
                _add_edge(src, dst, evidence="tid_name_match", confidence="medium", trigger=trigger, source_ref=conn.get("id"))
            else:
                from app.services.knowledge import PERMANENT_NAV_ERROR_RULE_KEY, RESOLUTION_SOURCE_KB_RULE
                from app.services.nav_error_kb_rule import is_error_or_unsuccessful_navigation

                kb_ok, kb_reason = is_error_or_unsuccessful_navigation(
                    source_screen_name=src.name if src else None,
                    source_screen_code=src.screen_code if src else None,
                    destination_screen_id=None,
                    payload={"trigger": trigger},
                )
                if src and kb_ok:
                    _add_edge(
                        src,
                        src,
                        evidence="approved_kb_rule",
                        confidence="high",
                        resolution="approved_kb_rule",
                        resolution_source=RESOLUTION_SOURCE_KB_RULE,
                        kb_rule_key=PERMANENT_NAV_ERROR_RULE_KEY,
                        same_screen_stay=True,
                        verify_error_message=True,
                        confirm_no_unintended_navigation=True,
                        rule_reason=kb_reason,
                        trigger=trigger,
                        source_ref=conn.get("id"),
                    )
                else:
                    # Do not pollute nav_flows with fake unresolved navigation flows for unwired UI controls
                    # that have no Figma prototype reaction or visual route; track as unwired metadata only.
                    continue

    # Deduplicate unresolved figma_reaction rows by (from_screen_id, nodeId, trigger_type, destination_node_id)
    # and drop dest=None ghosts when a concrete destination_node_id exists for the same trigger node.
    rx_with_dest = {
        (u.get("from_screen_id"), (u.get("trigger") or {}).get("nodeId"), (u.get("trigger") or {}).get("type"))
        for u in unresolved
        if u.get("evidence") == "figma_reaction" and u.get("destination_node_id")
    }
    deduped_unresolved: list[dict[str, Any]] = []
    seen_unres: set[tuple[Any, ...]] = set()
    for u in unresolved:
        if u.get("evidence") == "figma_reaction":
            tk = (u.get("from_screen_id"), (u.get("trigger") or {}).get("nodeId"), (u.get("trigger") or {}).get("type"))
            if not u.get("destination_node_id") and tk in rx_with_dest:
                continue
            sig = (*tk, u.get("destination_node_id"))
        else:
            sig = (u.get("evidence"), u.get("from_screen_id"), u.get("source_ref"))
        if sig in seen_unres:
            continue
        seen_unres.add(sig)
        deduped_unresolved.append(u)
    unresolved = deduped_unresolved

    # Same edge from multiple sources: keep strongest evidence first, preserve alternates.
    edges.sort(key=lambda e: (_EVIDENCE_ORDER.index(e["evidence"]), e["from_screen_id"], e["to_screen_id"]))
    by_evidence: dict[str, int] = {}
    for e in edges:
        by_evidence[e["evidence"]] = by_evidence.get(e["evidence"], 0) + 1
    unresolved_by: dict[str, int] = {}
    for u in unresolved:
        unresolved_by[u["evidence"]] = unresolved_by.get(u["evidence"], 0) + 1
    return {
        "edges": edges,
        "unresolved": unresolved,
        "summary": {
            "resolved_edges": len(edges),
            "unique_screen_pairs": len({(e["from_screen_id"], e["to_screen_id"]) for e in edges}),
            "unresolved": len(unresolved),
            "resolved_by_evidence": by_evidence,
            "unresolved_by_evidence": unresolved_by,
        },
    }


def _mark_superseded(row: NavFlow, marker: str) -> bool:
    payload = _loads_dict(row.steps_json)
    if payload.get("superseded_by") == marker:
        return False
    if not payload and row.steps_json:
        payload = {"legacy_steps": _loads_list(row.steps_json)}
    payload["superseded_by"] = marker
    row.steps_json = _dumps(payload)
    return True


def rebuild_figma_nav_flows(db: Session, project_id: int, export: dict[str, Any]) -> dict[str, Any]:
    """Upsert resolved/unresolved v2 nav rows; supersede (never delete) older Figma-derived rows.

    User clarifications (``figma.nav.clarified.*``) are preserved across rebuilds.
    """
    connections = list(((export.get("applicationFlow") or {}).get("connections") or []))
    screens = list(
        db.scalars(
            select(Screen).where(Screen.project_id == project_id).execution_options(include_removed_screens=True)
        ).all()
    )
    resolved = resolve_navigation(screens, connections)
    removed_ids = {s.id for s in screens if s.removed_at is not None}
    if removed_ids:
        resolved["edges"] = [
            e for e in resolved["edges"] if e["from_screen_id"] not in removed_ids and e["to_screen_id"] not in removed_ids
        ]
        resolved["unresolved"] = [u for u in resolved["unresolved"] if u.get("from_screen_id") not in removed_ids]
        resolved["summary"] = {
            **resolved["summary"],
            "resolved_edges": len(resolved["edges"]),
            "unresolved": len(resolved["unresolved"]),
        }
    scoped = bool(export.get("_portal_scope_node_id"))
    # Scoped fetches must never supersede links belonging to other pages/screens.
    existing = {r.flow_key: r for r in list_nav_flows(db, project_id)}
    clarified_refs = {
        _loads_dict(r.steps_json).get("clarifies")
        for k, r in existing.items()
        if k.startswith(NAV_V2_PREFIX + "clarified.")
    }
    written: set[str] = set()
    # Persist Figma flowStartingPoints so NAV-PATH-001 automatically detects the launch screen.
    screens_by_node = {str(s.figma_node_id): s for s in screens if s.figma_node_id and s.removed_at is None}
    for conn in connections:
        if conn.get("kind") != "flow_starting_point":
            continue
        src = screens_by_node.get(str(conn.get("sourceScreenId") or ""))
        if not src:
            continue
        fsp_key = f"{NAV_V2_PREFIX}flow_starting_point.{_short_hash(src.figma_node_id)}"
        _upsert_flow(
            db,
            project_id,
            fsp_key,
            steps={
                "kind": "flow_starting_point",
                "name": conn.get("name"),
                "schema_source": conn.get("schemaSource") or "flowStartingPoints",
                "screen_code": src.screen_code,
                "screen_name": src.name,
            },
            from_screen_id=src.id,
            to_screen_id=None,
        )
        written.add(fsp_key)
    for edge in resolved["edges"]:
        key = f"{NAV_V2_PREFIX}edge.{edge['from_code']}->{edge['to_code']}.{edge['evidence']}.{_short_hash(edge.get('source_ref'))}"
        steps = {"kind": "resolved_edge", "resolution": "auto", **{k: v for k, v in edge.items() if k not in {"from_screen_id", "to_screen_id"}}}
        _upsert_flow(db, project_id, key, steps=steps, from_screen_id=edge["from_screen_id"], to_screen_id=edge["to_screen_id"])
        written.add(key)
    for item in resolved["unresolved"]:
        key = f"{NAV_V2_PREFIX}unresolved.{item['evidence']}.{_short_hash(item.get('source_ref'))}"
        steps = {
            "kind": "unresolved",
            "clarification_required": key not in clarified_refs,
            "resolution": "clarified" if key in clarified_refs else None,
            **item,
        }
        _upsert_flow(db, project_id, key, steps=steps, from_screen_id=item.get("from_screen_id"), to_screen_id=None)
        written.add(key)
    superseded = 0
    scoped_screen_ids = {
        screens_by_node[str(s.get("id"))].id
        for s in ((export.get("analysis") or {}).get("screens") or [])
        if isinstance(s, dict) and str(s.get("id") or "") in screens_by_node
    }
    for key, row in existing.items():
        if key in written or key.startswith(NAV_V2_PREFIX + "clarified."):
            continue
        # For scoped fetches, supersede stale/duplicate auto-derived rows belonging to screens
        # in the current scoped export, while leaving other pages/screens untouched.
        if scoped and row.from_screen_id is not None and row.from_screen_id not in scoped_screen_ids:
            continue
        is_figma_legacy = key.startswith("figma.") and not key.startswith(NAV_V2_PREFIX)
        is_stale_v2 = key.startswith(NAV_V2_PREFIX)
        if (is_figma_legacy or is_stale_v2) and _mark_superseded(row, "figma.nav.v2"):
            superseded += 1
    db.commit()
    return {
        **resolved["summary"],
        "upserted": len(written),
        "superseded_legacy_rows": superseded,
        "message": (
            f"Navigation: {resolved['summary']['resolved_edges']} resolved edges, "
            f"{resolved['summary']['unresolved']} unresolved (clarification required)"
        ),
        "missing": False,
    }


def re_resolve_visual_navigation_routes(db: Session, project_id: int) -> dict[str, Any]:
    """Merge previously imported visual navigation routes with newly imported screens (multi-node import)."""
    existing_rows = list_nav_flows(db, project_id)
    visual_conns: list[dict[str, Any]] = []
    source_rows_by_ref: dict[str, NavFlow] = {}
    for row in existing_rows:
        payload = _loads_dict(row.steps_json)
        if payload.get("superseded_by"):
            continue
        if payload.get("evidence") != "visual_navigation_route":
            continue
        if payload.get("kind") != "unresolved":
            continue
        ref = str(payload.get("source_ref") or row.flow_key)
        source_rows_by_ref[ref] = row
        visual_conns.append(
            {
                "id": ref,
                "kind": "visual_navigation_route",
                "connectorNodeId": payload.get("connector_node_id"),
                "connectorName": payload.get("connector_name"),
                "labelNodeId": payload.get("label_node_id"),
                "labelText": payload.get("label_text"),
                "containerNodeId": payload.get("container_node_id"),
                "containerName": payload.get("container_name"),
                "direction": payload.get("direction"),
                "geometry": payload.get("geometry") or {},
                "sourceHint": payload.get("source_hint"),
                "destinationHint": payload.get("destination_hint"),
            }
        )
    if not visual_conns:
        return {"checked": 0, "newly_resolved": 0, "still_unresolved": 0}

    screens = list(db.scalars(select(Screen).where(Screen.project_id == project_id)).all())
    resolved = resolve_navigation(screens, visual_conns)
    newly_resolved = 0
    for edge in resolved["edges"]:
        key = f"{NAV_V2_PREFIX}edge.{edge['from_code']}->{edge['to_code']}.{edge['evidence']}.{_short_hash(edge.get('source_ref'))}"
        steps = {
            "kind": "resolved_edge",
            "resolution": "auto_merged_multi_node",
            **{k: v for k, v in edge.items() if k not in {"from_screen_id", "to_screen_id"}},
        }
        _upsert_flow(db, project_id, key, steps=steps, from_screen_id=edge["from_screen_id"], to_screen_id=edge["to_screen_id"])
        old_row = source_rows_by_ref.get(str(edge.get("source_ref") or ""))
        if old_row is not None:
            _mark_superseded(old_row, key)
        newly_resolved += 1
    if newly_resolved:
        db.commit()
    return {
        "checked": len(visual_conns),
        "newly_resolved": newly_resolved,
        "still_unresolved": len(resolved["unresolved"]),
    }


def clarify_nav_flow(
    db: Session,
    project_id: int,
    flow_id: int,
    *,
    to_screen_id: int,
    from_screen_id: int | None = None,
    trigger_locator: str | None = None,
    user: str | None = None,
    allow_same_screen: bool = False,
    evidence: str = "user_clarified",
    resolution_source: str | None = None,
    extra_steps: dict[str, Any] | None = None,
) -> NavFlow:
    """Record a human clarification or Approved Knowledge Base Rule resolution as an explicit edge."""
    row = db.get(NavFlow, flow_id)
    if not row or row.project_id != project_id:
        raise LookupError("Navigation flow not found")
    payload = _loads_dict(row.steps_json)
    src_id = from_screen_id or row.from_screen_id
    if src_id is None:
        raise ValueError("Source screen is required to clarify this connection")
    for sid in (src_id, to_screen_id):
        s = db.get(Screen, sid)
        if not s or s.project_id != project_id:
            raise ValueError(f"Screen {sid} is not part of this project")
    if src_id == to_screen_id and not allow_same_screen:
        raise ValueError("Source and destination screens must differ unless same-screen error rule applies")
    src = db.get(Screen, src_id)
    dst = db.get(Screen, to_screen_id)
    key = f"{NAV_V2_PREFIX}clarified.{src.screen_code}->{dst.screen_code}.{_short_hash(row.flow_key)}"
    trigger = dict(payload.get("trigger") or {})
    if trigger_locator:
        trigger["locatorId"] = trigger_locator
    step_body: dict[str, Any] = {
        "kind": "resolved_edge",
        "evidence": evidence,
        "confidence": "high" if evidence == "approved_kb_rule" else "user",
        "resolution": evidence,
        "resolution_source": resolution_source or ("Approved Knowledge Base Rule" if evidence == "approved_kb_rule" else "QA Clarification"),
        "clarifies": row.flow_key,
        "clarified_by": user,
        "trigger": trigger,
        "path": payload.get("path"),
        "from_code": src.screen_code,
        "to_code": dst.screen_code,
        "same_screen_stay": src_id == to_screen_id,
    }
    if extra_steps:
        step_body.update(extra_steps)
    edge = _upsert_flow(
        db,
        project_id,
        key,
        steps=step_body,
        from_screen_id=src_id,
        to_screen_id=to_screen_id,
    )
    payload["clarification_required"] = False
    payload["resolution"] = "clarified"
    payload["resolution_source"] = step_body["resolution_source"]
    payload["clarified_edge"] = key
    row.steps_json = _dumps(payload)
    db.commit()
    db.refresh(edge)
    return edge


def documented_paths(db: Session, project_id: int) -> list[dict[str, Any]]:
    """Resolved edges grouped into ordered documented paths (rows) plus standalone edges."""
    paths: dict[str, dict[str, Any]] = {}
    for row in list_nav_flows(db, project_id):
        payload = _loads_dict(row.steps_json)
        if payload.get("superseded_by") or payload.get("kind") != "resolved_edge":
            continue
        if row.from_screen_id is None or row.to_screen_id is None:
            continue
        path = payload.get("path") or {}
        pid = path.get("id") or f"edge:{row.flow_key}"
        entry = paths.setdefault(pid, {"path_id": pid, "name": path.get("name") or row.flow_key, "section": path.get("section"), "edges": []})
        entry["edges"].append(
            {
                "flow_id": row.id,
                "flow_key": row.flow_key,
                "index": path.get("index", 0),
                "from_screen_id": row.from_screen_id,
                "to_screen_id": row.to_screen_id,
                "trigger": payload.get("trigger") or {},
                "evidence": payload.get("evidence"),
                "confidence": payload.get("confidence"),
            }
        )
    out = list(paths.values())
    for p in out:
        p["edges"].sort(key=lambda e: e["index"])
    return sorted(out, key=lambda p: p["path_id"])


def list_nav_flows(db: Session, project_id: int) -> list[NavFlow]:
    return list(
        db.scalars(
            select(NavFlow).where(NavFlow.project_id == project_id).order_by(NavFlow.flow_key)
        ).all()
    )


def get_nav_flow(db: Session, project_id: int, flow_key: str) -> NavFlow | None:
    return db.scalar(
        select(NavFlow).where(NavFlow.project_id == project_id, NavFlow.flow_key == flow_key)
    )


def create_nav_flow(
    db: Session,
    project_id: int,
    *,
    flow_key: str,
    steps: Any = None,
    from_screen_id: int | None = None,
    to_screen_id: int | None = None,
    case_ids: list[str] | None = None,
) -> NavFlow:
    row = _upsert_flow(
        db,
        project_id,
        flow_key,
        steps=steps if steps is not None else [],
        from_screen_id=from_screen_id,
        to_screen_id=to_screen_id,
        case_ids=case_ids,
    )
    db.commit()
    db.refresh(row)
    return row


def case_nav_from_map_dict(case_runtime: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Normalize case_runtime_nav / runtime.case_nav steps into navigate specs."""
    out: dict[str, dict[str, Any]] = {}
    for case_id, body in (case_runtime or {}).items():
        if str(case_id).startswith("_") or not isinstance(body, dict):
            continue
        action = str(body.get("action") or "").strip().lower()
        if action not in {"create_tile", "more_menu"}:
            continue
        markers_raw = body.get("markers") or []
        markers = tuple(str(m) for m in markers_raw if m) if isinstance(markers_raw, list) else ()
        tile = normalize_tile_name(body.get("tile")) if action == "create_tile" else None
        if action == "create_tile" and not tile:
            continue
        out[str(case_id)] = {
            "action": action,
            "tile": tile,
            "markers": markers,
            "source": "map",
        }
    return out


def case_nav_from_dfd_json(path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    data = load_dfd_nav_map(path)
    return case_nav_from_map_dict(data.get("case_runtime_nav") or {})


def case_nav_from_db(db: Session, project_id: int) -> dict[str, dict[str, Any]]:
    """Prefer runtime.case_nav flow; also accept case_ids on create/more flows."""
    out: dict[str, dict[str, Any]] = {}
    runtime = get_nav_flow(db, project_id, "runtime.case_nav")
    if runtime and runtime.steps_json:
        parsed = case_nav_from_map_dict(_loads_dict(runtime.steps_json))
        for cid, spec in parsed.items():
            spec = dict(spec)
            spec["source"] = "db"
            out[cid] = spec

    # Secondary: case_ids listed on typed flows without full runtime.case_nav rows.
    tile_by_flow = {
        "dfd2.home_create.ai": "Sprocket AI",
        "dfd2.home_create.more_menu": None,
    }
    for flow_key, tile in tile_by_flow.items():
        row = get_nav_flow(db, project_id, flow_key)
        if not row:
            continue
        for cid in _loads_list(row.case_ids_json):
            cid_s = str(cid)
            if cid_s in out:
                continue
            if flow_key.endswith("more_menu"):
                out[cid_s] = {
                    "action": "more_menu",
                    "tile": None,
                    "markers": (),
                    "source": "db_flow",
                }
            elif tile:
                out[cid_s] = {
                    "action": "create_tile",
                    "tile": tile,
                    "markers": (),
                    "source": "db_flow",
                }
    return out


def resolve_case_nav_targets(
    *,
    project_id: int = 1,
    db: Session | None = None,
    path: str | Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Load case→nav targets: DB first, then dfd_nav_map.json.

    Does not invent targets — only returns explicitly mapped cases.
    """
    merged: dict[str, dict[str, Any]] = {}
    # JSON baseline (always available offline).
    for cid, spec in case_nav_from_dfd_json(path).items():
        merged[cid] = spec

    owns_session = False
    session = db
    if session is None:
        try:
            from app.database import SessionLocal

            session = SessionLocal()
            owns_session = True
        except Exception:
            session = None

    if session is not None:
        try:
            db_map = case_nav_from_db(session, project_id)
            # DB wins on overlap (seeded from same map, may be curated later).
            for cid, spec in db_map.items():
                merged[cid] = spec
        except Exception:
            pass
        finally:
            if owns_session:
                session.close()

    return merged


def create_tile_labels_from_map(path: str | Path | None = None) -> dict[str, str]:
    data = load_dfd_nav_map(path)
    dfd2 = data.get("dfd2_home_create") or {}
    labels = dfd2.get("create_tile_runtime_labels") or {}
    return {str(k): str(v) for k, v in labels.items() if k and v}


def action_label_from_steps_json(raw: str | None) -> str | None:
    """Extract a display action from stored steps JSON (never synthesized beyond stored fields)."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if isinstance(data, dict):
        action = data.get("action")
        return str(action).strip() if action else None
    if isinstance(data, list):
        parts: list[str] = []
        for item in data:
            if isinstance(item, dict) and item.get("action"):
                parts.append(str(item["action"]).strip())
        return " → ".join(parts) if parts else None
    return None


def _clean_human_action_label(payload: dict[str, Any]) -> str | None:
    trigger = payload.get("trigger") if isinstance(payload.get("trigger"), dict) else {}
    for candidate in (
        trigger.get("label"),
        payload.get("label_text"),
        trigger.get("name"),
        payload.get("connector_name"),
        payload.get("action"),
    ):
        txt = str(candidate or "").strip()
        if not txt:
            continue
        cleaned = re.sub(r"^prototype\s*[·:\-/]\s*", "", txt, flags=re.IGNORECASE).strip()
        if cleaned and not cleaned.startswith("figma.nav."):
            return cleaned
    return None


def _is_redundant_unresolved_flow(
    flow: NavFlow,
    payload: dict[str, Any],
    edges: list[dict[str, Any]],
    screens_by_id: dict[int, Screen],
) -> tuple[bool, str | None]:
    """Deterministically detect unresolved flow rows already covered by an explicit resolved edge."""
    # 1. Unresolved row whose flow_key was already clarified into a resolved edge
    for e in edges:
        if e.get("trigger_locator") and e.get("trigger_locator") == flow.flow_key:
            return True, f"nav_flow:{e['id']}:clarified"

    # 2. Unresolved visual_navigation_route already covered by a native figma_reaction edge
    evidence = str(payload.get("evidence") or payload.get("kind") or "").lower()
    if evidence == "visual_navigation_route":
        cands = {int(c) for c in (payload.get("candidates") or []) if str(c).isdigit()}
        if flow.from_screen_id is not None:
            cands.add(flow.from_screen_id)
        dst_id = flow.to_screen_id or payload.get("to_screen_id")
        lbl_norm = (_clean_human_action_label(payload) or "").lower()
        for e in edges:
            if e.get("evidence") != "figma_reaction":
                continue
            if cands and e.get("from_screen_id") not in cands:
                continue
            if dst_id is not None and e.get("to_screen_id") == dst_id:
                return True, f"nav_flow:{e['id']}:figma_reaction"
            dst_sc = screens_by_id.get(e.get("to_screen_id"))
            dst_name = (dst_sc.name or "").lower() if dst_sc else ""
            act_name = str(e.get("action") or "").lower()
            if lbl_norm and len(lbl_norm) >= 4 and (lbl_norm in dst_name or lbl_norm in act_name):
                return True, f"nav_flow:{e['id']}:figma_reaction"
    return False, None


def reconcile_redundant_navigation_flows(db: Session, project_id: int) -> dict[str, Any]:
    """Persist superseded_by on stale unresolved nav_flows already covered by explicit Figma/QA edges."""
    flows = list_nav_flows(db, project_id)
    screens_by_id = {
        s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
    }
    edges: list[dict[str, Any]] = []
    for flow in flows:
        payload = _loads_dict(flow.steps_json)
        if payload.get("superseded_by"):
            continue
        if flow.from_screen_id is not None and flow.to_screen_id is not None:
            trigger = payload.get("trigger") if isinstance(payload.get("trigger"), dict) else {}
            edges.append(
                {
                    "id": flow.id,
                    "flow_key": flow.flow_key,
                    "from_screen_id": flow.from_screen_id,
                    "to_screen_id": flow.to_screen_id,
                    "evidence": payload.get("evidence"),
                    "trigger_locator": trigger.get("locatorId"),
                    "action": action_label_from_steps_json(flow.steps_json)
                    or trigger.get("label")
                    or trigger.get("name"),
                }
            )
    superseded_ids: list[int] = []
    for flow in flows:
        payload = _loads_dict(flow.steps_json)
        if payload.get("superseded_by"):
            continue
        if flow.from_screen_id is not None and flow.to_screen_id is not None:
            # Also supersede supplementary proximity-bound visual_navigation_route edges whose
            # destination & label are already covered by an authoritative native figma_reaction edge
            # (prevents a wrong bounds-proximity source from hijacking shortest launch-to-target paths).
            if str(payload.get("evidence") or "").lower() == "visual_navigation_route":
                lbl_norm = (_clean_human_action_label(payload) or "").lower()
                dst_sc = screens_by_id.get(flow.to_screen_id)
                dst_name = (dst_sc.name or "").lower() if dst_sc else ""
                covering = next(
                    (
                        e
                        for e in edges
                        if e.get("id") != flow.id
                        and e.get("evidence") == "figma_reaction"
                        and e.get("to_screen_id") == flow.to_screen_id
                        and (
                            e.get("from_screen_id") == flow.from_screen_id
                            or (lbl_norm and len(lbl_norm) >= 4 and lbl_norm in dst_name)
                        )
                    ),
                    None,
                )
                if covering is not None:
                    payload["superseded_by"] = f"nav_flow:{covering['id']}:figma_reaction"
                    payload["resolution"] = "superseded_by_figma_reaction"
                    flow.steps_json = json.dumps(payload, ensure_ascii=False)
                    superseded_ids.append(flow.id)
            continue
        is_red, reason = _is_redundant_unresolved_flow(flow, payload, edges, screens_by_id)
        if is_red and reason:
            payload["superseded_by"] = reason
            payload["resolution"] = "clarified" if reason.endswith(":clarified") else "superseded_by_figma_reaction"
            flow.steps_json = json.dumps(payload, ensure_ascii=False)
            superseded_ids.append(flow.id)
    if superseded_ids:
        db.commit()
    return {"project_id": project_id, "superseded_count": len(superseded_ids), "superseded_flow_ids": superseded_ids}


def build_nav_flow_graph(db: Session, project_id: int) -> dict[str, Any]:
    """Directed graph from nav_flows + screens only (edges require both screen endpoints).

    Unresolved connections (missing source/dest) are listed for clarification — never invented.
    Redundant visual routes or already-clarified placeholders covered by explicit resolved edges
    are deterministically excluded.
    """
    flows = list_nav_flows(db, project_id)
    screens_by_id = {
        s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
    }
    screen_ids: set[int] = set()
    edges: list[dict[str, Any]] = []
    pending_unresolved: list[tuple[NavFlow, dict[str, Any]]] = []
    superseded = 0
    clarified = 0
    for flow in flows:
        payload = _loads_dict(flow.steps_json)
        if payload.get("superseded_by"):
            superseded += 1
            continue
        if payload.get("kind") == "unresolved" and payload.get("resolution") == "clarified":
            clarified += 1
            continue
        if flow.from_screen_id is not None:
            screen_ids.add(flow.from_screen_id)
        if flow.to_screen_id is not None:
            screen_ids.add(flow.to_screen_id)
        if flow.from_screen_id is not None and flow.to_screen_id is not None:
            trigger = payload.get("trigger") if isinstance(payload.get("trigger"), dict) else {}
            path_meta = payload.get("path") if isinstance(payload.get("path"), dict) else {}
            edges.append(
                {
                    "id": flow.id,
                    "flow_key": flow.flow_key,
                    "from_screen_id": flow.from_screen_id,
                    "to_screen_id": flow.to_screen_id,
                    "action": action_label_from_steps_json(flow.steps_json)
                    or trigger.get("label")
                    or trigger.get("name")
                    or trigger.get("locatorId"),
                    "evidence": payload.get("evidence"),
                    "confidence": payload.get("confidence"),
                    "trigger_locator": trigger.get("locatorId"),
                    "trigger_type": trigger.get("type"),
                    "path_name": path_meta.get("name"),
                    "path_index": path_meta.get("index"),
                }
            )
            continue
        pending_unresolved.append((flow, payload))

    unresolved: list[dict[str, Any]] = []
    for flow, payload in pending_unresolved:
        is_red, reason = _is_redundant_unresolved_flow(flow, payload, edges, screens_by_id)
        if is_red:
            if reason and reason.endswith(":clarified"):
                clarified += 1
            else:
                superseded += 1
            continue
        kind = payload.get("kind")
        trigger = payload.get("trigger") if isinstance(payload.get("trigger"), dict) else {}
        locator_id = payload.get("locatorId") or trigger.get("locatorId")
        eff_to = flow.to_screen_id if flow.to_screen_id is not None else payload.get("to_screen_id")
        unresolved.append(
            {
                "id": flow.id,
                "flow_key": flow.flow_key,
                "from_screen_id": flow.from_screen_id,
                "to_screen_id": eff_to,
                "kind": payload.get("evidence") or kind,
                "locator_id": locator_id,
                "action_label": _clean_human_action_label(payload),
                "trigger_type": trigger.get("type"),
                "direction": trigger.get("direction") or payload.get("direction"),
                "connector_name": payload.get("connector_name"),
                "candidates": payload.get("candidates") or [],
                "map_nodes": payload.get("map_nodes"),
                "clarification_required": True,
                "message": payload.get("reason")
                or (
                    "Navigation connection is missing a resolved source or destination screen. "
                    "Provide the intended target — portal will not invent edges."
                ),
            }
        )
    nodes: list[dict[str, Any]] = []
    if screen_ids:
        rows = db.scalars(
            select(Screen).where(Screen.project_id == project_id, Screen.id.in_(screen_ids))
        ).all()
        by_id = {row.id: row for row in rows}
        for sid in sorted(screen_ids):
            row = by_id.get(sid)
            if row is None:
                continue
            nodes.append(
                {
                    "id": row.id,
                    "screen_code": row.screen_code,
                    "name": row.name,
                    "figma_node_id": row.figma_node_id,
                }
            )
    by_evidence: dict[str, int] = {}
    for e in edges:
        k = e.get("evidence") or "manual_or_dfd"
        by_evidence[k] = by_evidence.get(k, 0) + 1
    return {
        "project_id": project_id,
        "nodes": nodes,
        "edges": edges,
        "unresolved_connections": unresolved,
        "clarification_required": bool(unresolved),
        "summary": {
            "resolved_edges": len(edges),
            "unresolved": len(unresolved),
            "clarified": clarified,
            "superseded_rows": superseded,
            "resolved_by_evidence": by_evidence,
        },
    }


def build_navigation_diagnostics(db: Session, project_id: int) -> dict[str, Any]:
    """Comprehensive Navigation Diagnostics (§2.4): raw interactions, valid edges, missing dests,
    unsupported interactions, doc-only connections, duplicates, unresolved & pending QA clarifications.
    """
    from app.models import FigmaVersion, QAClarification

    graph = build_nav_flow_graph(db, project_id)
    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    edges = graph.get("edges") or []
    unresolved = graph.get("unresolved_connections") or []

    # Read latest cached/ingested Figma summary if available for raw interaction diagnostics
    from app.services.figma_ingest import primary_version_clause

    latest_ver = db.scalar(
        select(FigmaVersion)
        .where(FigmaVersion.project_id == project_id, primary_version_clause())
        .order_by(FigmaVersion.id.desc())
        .limit(1)
    )
    raw_summary: dict[str, Any] = {}
    if latest_ver and latest_ver.export_path and Path(latest_ver.export_path).is_file():
        try:
            raw_data = json.loads(Path(latest_ver.export_path).read_text(encoding="utf-8"))
            raw_summary = (raw_data.get("applicationFlow") or {}).get("summary") or {}
        except Exception:
            raw_summary = {}

    doc_only = [
        e for e in edges if str(e.get("evidence") or "").startswith("documentation_")
    ]
    prototype_edges = [
        e for e in edges if str(e.get("evidence") or "") in {"figma_reaction", "rest_interactions", "plugin_reactions", "legacy_transitionNodeID"}
    ]
    qa_approved = [
        e for e in edges if str(e.get("evidence") or "") in {"human_clarification", "qa_approved", "user_clarified"}
    ]
    kb_rule_edges = [
        e for e in edges if str(e.get("evidence") or "") == "approved_kb_rule"
    ]

    # Duplicate edge check (same source -> dest -> trigger)
    seen_sigs: set[tuple[Any, ...]] = set()
    duplicates: list[dict[str, Any]] = []
    for e in edges:
        sig = (e.get("from_screen_id"), e.get("to_screen_id"), e.get("trigger_locator") or e.get("action"))
        if sig in seen_sigs:
            duplicates.append(e)
        else:
            seen_sigs.add(sig)

    pending_qa = (
        db.query(QAClarification)
        .filter(
            QAClarification.project_id == project_id,
            QAClarification.category == "navigation",
            QAClarification.status == "open",
        )
        .count()
    )

    missing_dest_nodes = raw_summary.get("missingDestinationNodes") or []
    unsupported = raw_summary.get("unsupportedInteractions") or []
    total_raw_interactions = int(
        raw_summary.get("figmaReactionCount")
        or raw_summary.get("prototypeReactionCount")
        or len(prototype_edges)
    )

    unresolved_details = []
    for u in unresolved:
        from_s = screens.get(u.get("from_screen_id")) if u.get("from_screen_id") else None
        unresolved_details.append(
            {
                **u,
                "from_screen_name": from_s.name if from_s else None,
                "failure_reason": u.get("message"),
                "source_evidence": u.get("kind") or "figma_trigger",
            }
        )

    return {
        "project_id": project_id,
        "counts": {
            "total_raw_interactions": total_raw_interactions,
            "valid_navigation_edges": len(edges),
            "prototype_edges": len(prototype_edges),
            "documentation_only_connections": len(doc_only),
            "qa_approved_edges": len(qa_approved),
            "kb_rule_edges": len(kb_rule_edges),
            "resolved_nodes": len(graph.get("nodes") or []),
            "missing_destination_nodes": len(missing_dest_nodes),
            "unsupported_interactions": len(unsupported),
            "duplicate_connections": len(duplicates),
            "unresolved_transitions": len(unresolved),
            "pending_qa_clarifications": int(pending_qa),
            "flow_starting_points": int(raw_summary.get("flowStartingPointCount") or 0),
        },
        "missing_destination_nodes": missing_dest_nodes,
        "unsupported_interactions": unsupported,
        "duplicate_connections": duplicates,
        "unresolved_details": unresolved_details,
        "figma_version_id": latest_ver.id if latest_ver else None,
        "source_note": (
            "Primary source: Figma REST interactions / Plugin reactions; supplementary: approved DFD & QA clarifications."
        ),
    }


def approve_nav_flows(
    db: Session,
    project_id: int,
    *,
    flow_ids: list[int] | None = None,
    approve_all_resolved: bool = False,
    actor: str = "qa",
) -> dict[str, Any]:
    """Mark resolved navigation edges QA-approved (preserved across future Figma rebuilds)."""
    from datetime import datetime, timezone

    stmt = select(NavFlow).where(NavFlow.project_id == project_id)
    if flow_ids:
        stmt = stmt.where(NavFlow.id.in_(flow_ids))
    rows = list(db.scalars(stmt).all())
    approved = 0
    stamp = datetime.now(timezone.utc).isoformat()
    for row in rows:
        if row.from_screen_id is None or row.to_screen_id is None:
            continue
        payload = _loads_dict(row.steps_json)
        if payload.get("superseded_by"):
            continue
        if not flow_ids and not approve_all_resolved:
            continue
        payload["qa_approved"] = True
        payload["approved_by"] = actor
        payload["approved_at"] = stamp
        row.steps_json = _dumps(payload)
        approved += 1
    db.commit()
    return {"approved": approved, "message": f"Approved {approved} resolved navigation edge(s)."}


def import_nav_mapping(
    db: Session,
    project_id: int,
    *,
    edges: list[dict[str, Any]],
    source: str = "plugin_or_manual_import",
    actor: str = "qa",
) -> dict[str, Any]:
    """Optional Figma Plugin or JSON navigation mapping import fallback (additive; never wipes approved)."""
    from datetime import datetime, timezone

    lookup = _screen_lookup(db, project_id)
    by_node = {
        s.figma_node_id: s.id
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
        if s.figma_node_id
    }
    inserted = 0
    unresolved = 0
    stamp = datetime.now(timezone.utc).isoformat()

    for idx, item in enumerate(edges):
        if not isinstance(item, dict):
            continue
        from_id = (
            item.get("from_screen_id")
            or by_node.get(str(item.get("sourceScreenNodeId") or ""))
            or _resolve_screen_id(lookup, item.get("from_screen") or item.get("source_screen"))
        )
        to_id = (
            item.get("to_screen_id")
            or by_node.get(str(item.get("destinationScreenNodeId") or item.get("destinationNodeId") or ""))
            or _resolve_screen_id(lookup, item.get("to_screen") or item.get("destination_screen"))
        )
        trigger_loc = item.get("trigger_locator") or item.get("locator_id") or item.get("trigger")
        action = item.get("action") or item.get("interaction_type") or "tap"
        flow_key = str(
            item.get("flow_key")
            or f"import.{from_id or 'x'}.{to_id or 'x'}.{trigger_loc or idx}"
        )[:240]
        payload = {
            "kind": "resolved_edge" if (from_id and to_id) else "unresolved",
            "evidence": source,
            "confidence": "high" if (from_id and to_id) else "low",
            "action": action,
            "direction": item.get("direction"),
            "conditions": item.get("conditions"),
            "trigger": {
                "locatorId": trigger_loc,
                "type": item.get("interaction_type") or "ON_CLICK",
                "label": item.get("trigger_label") or trigger_loc,
            },
            "imported_by": actor,
            "imported_at": stamp,
        }
        _upsert_flow(
            db,
            project_id,
            flow_key,
            steps=payload,
            from_screen_id=int(from_id) if from_id else None,
            to_screen_id=int(to_id) if to_id else None,
            case_ids=item.get("case_ids") or [],
        )
        if from_id and to_id:
            inserted += 1
        else:
            unresolved += 1

    db.commit()
    return {
        "imported_resolved": inserted,
        "imported_unresolved": unresolved,
        "message": f"Imported {inserted} resolved and {unresolved} unresolved navigation mapping(s).",
    }


def navigation_report_csv(db: Session, project_id: int) -> str:
    """Downloadable Navigation Diagnostics & Edge Matrix CSV."""
    import csv
    import io

    graph = build_nav_flow_graph(db, project_id)
    screens = {s.id: s.name for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        [
            "Flow ID",
            "Flow Key",
            "Resolution Status",
            "Source Screen",
            "Destination Screen",
            "Trigger Locator",
            "Action",
            "Evidence",
            "Confidence",
            "Reason / Notes",
        ]
    )
    for e in graph.get("edges") or []:
        w.writerow(
            [
                e.get("id"),
                e.get("flow_key"),
                "resolved",
                screens.get(e.get("from_screen_id"), e.get("from_screen_id")),
                screens.get(e.get("to_screen_id"), e.get("to_screen_id")),
                e.get("trigger_locator") or "",
                e.get("action") or "",
                e.get("evidence") or "",
                e.get("confidence") or "",
                e.get("path_name") or "",
            ]
        )
    for u in graph.get("unresolved_connections") or []:
        w.writerow(
            [
                u.get("id"),
                u.get("flow_key"),
                "unresolved",
                screens.get(u.get("from_screen_id"), u.get("from_screen_id") or ""),
                screens.get(u.get("to_screen_id"), u.get("to_screen_id") or ""),
                u.get("locator_id") or "",
                "",
                u.get("kind") or "",
                "unresolved",
                u.get("message") or "",
            ]
        )
    return buf.getvalue()
