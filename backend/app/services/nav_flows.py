"""Seed and query NavFlow rows from dfd_nav_map.json; resolve case→nav targets for nav.py."""
from __future__ import annotations

import json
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
        select(NavFlow).where(NavFlow.project_id == project_id, NavFlow.flow_key == flow_key)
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
) -> dict[str, Any]:
    source = Path(path) if path else DEFAULT_DFD_NAV_MAP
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

    screens = list(db.scalars(select(Screen).where(Screen.project_id == project_id)).all())
    by_figma_node = {str(s.figma_node_id): s for s in screens if s.figma_node_id}

    def _screen_for_figma_node(node_id: str | None) -> Screen | None:
        if not node_id:
            return None
        key = str(node_id).strip()
        if key in by_figma_node:
            return by_figma_node[key]
        return None

    upserted = 0
    seen: set[str] = set()
    skipped = 0
    for idx, conn in enumerate(connections):
        if not isinstance(conn, dict):
            continue
        kind = conn.get("kind") or ""
        if kind not in {
            "reaction",
            "legacy_transition",
            "documentation_reaction",
            "documentation_connector",
            "documentation_map_link",
            "documentation_transition_label",
            "interactive_button_prototype",
        }:
            continue
        if kind in {
            "documentation_map_link",
            "documentation_transition_label",
            "interactive_button_prototype",
        }:
            from_row = _screen_for_figma_node(conn.get("sourceScreenId"))
            flow_key = f"figma.doc.{conn.get('sourceNodeId') or conn.get('id') or idx}"
            _upsert_flow(
                db,
                project_id,
                flow_key,
                steps=conn,
                from_screen_id=from_row.id if from_row else None,
                to_screen_id=None,
                case_ids=[],
            )
            upserted += 1
            continue
        from_row = _screen_for_figma_node(conn.get("sourceScreenId"))
        if not from_row:
            src_node = conn.get("sourceNodeId")
            from_row = _screen_for_figma_node(str(src_node) if src_node else None)
        to_row = _screen_for_figma_node(conn.get("destinationNodeId"))
        if not from_row or not to_row:
            skipped += 1
            continue
        flow_key = f"figma.{from_row.screen_code}->{to_row.screen_code}.{idx}"
        if flow_key in seen:
            flow_key = f"{flow_key}.{upserted}"
        seen.add(flow_key)
        _upsert_flow(
            db,
            project_id,
            flow_key,
            steps=conn,
            from_screen_id=from_row.id,
            to_screen_id=to_row.id,
            case_ids=[],
        )
        upserted += 1
    if upserted:
        db.commit()
    return {
        "upserted": upserted,
        "skipped": skipped,
        "message": f"Seeded {upserted} NavFlow rows from Figma applicationFlow ({skipped} unresolved skipped)",
        "missing": False,
    }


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


def build_nav_flow_graph(db: Session, project_id: int) -> dict[str, Any]:
    """Directed graph from nav_flows + screens only (edges require both screen endpoints).

    Unresolved connections (missing source/dest) are listed for clarification — never invented.
    """
    flows = list_nav_flows(db, project_id)
    screen_ids: set[int] = set()
    edges: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    for flow in flows:
        if flow.from_screen_id is not None:
            screen_ids.add(flow.from_screen_id)
        if flow.to_screen_id is not None:
            screen_ids.add(flow.to_screen_id)
        if flow.from_screen_id is not None and flow.to_screen_id is not None:
            edges.append(
                {
                    "id": flow.id,
                    "flow_key": flow.flow_key,
                    "from_screen_id": flow.from_screen_id,
                    "to_screen_id": flow.to_screen_id,
                    "action": action_label_from_steps_json(flow.steps_json),
                }
            )
            continue
        # Doc maps / button prototypes without resolved destinations → ask clarification.
        kind = None
        locator_id = None
        try:
            payload = json.loads(flow.steps_json) if flow.steps_json else {}
            if isinstance(payload, dict):
                kind = payload.get("kind")
                locator_id = payload.get("locatorId")
        except json.JSONDecodeError:
            payload = {}
        unresolved.append(
            {
                "id": flow.id,
                "flow_key": flow.flow_key,
                "from_screen_id": flow.from_screen_id,
                "to_screen_id": flow.to_screen_id,
                "kind": kind,
                "locator_id": locator_id,
                "clarification_required": True,
                "message": (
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
    return {
        "project_id": project_id,
        "nodes": nodes,
        "edges": edges,
        "unresolved_connections": unresolved,
        "clarification_required": bool(unresolved),
    }
