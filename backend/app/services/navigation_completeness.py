"""NAV-PATH-001 — deterministic navigation completeness validation and correction (zero AI).

Every test case must be self-contained: clean-state init → app launch → every intermediate screen
(verified before the next action) → actionable navigation → target screen → case actions.

Launch-to-target paths are resolved only from confirmed navigation edges (Figma, approved DFD,
source-code evidence, QA-approved, Approved Knowledge Base Rule same-screen edges). Missing or
ambiguous navigation is never assumed: the case is reported ``blocked_by_qa`` with QA clarification
references. Evidence mode is project-scoped (design / source / hybrid); Figma-only wording and
gates apply only when design evidence is the project's navigation source of truth.
"""
from __future__ import annotations

import heapq
import json
import re
from collections import deque
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Element, GeneratedScript, Locator, NavFlow, Project, QAClarification, Screen, TestCase
from app.services.developer_locators import SOURCE as DEVELOPER_SOURCE, is_usable_developer_locator
from app.services.figma_locator_sync import FIGMA_PROVENANCE_SOURCES
from app.services.knowledge import (
    NAV_PATH_RULE_ID,
    NAV_PATH_RULE_KEY,
    PERMANENT_NAV_ERROR_RULE_KEY,
    RESOLUTION_SOURCE_KB_RULE,
    ensure_nav_path_kb_rule,
)

EVIDENCE_MODE_DESIGN = "design"
EVIDENCE_MODE_SOURCE = "source"
EVIDENCE_MODE_HYBRID = "hybrid"
_SOURCE_NODE_PREFIXES = ("src:", "source:")
_SOURCE_EDGE_EVIDENCE = frozenset({"source_code", "source_extracted", "source_extracted_edge"})
_LAUNCH_TRIGGER_RE = re.compile(r"^\s*(launch|app\s*launch|cold\s*start|start)\s*$", re.I)
# Shell/chrome surfaces (tab bars, global alerts) are present after launch; not separate destinations.
CHROME_SCREEN_CODES = frozenset({"navigation", "global_status", "operation_status"})
STATUS_COMPLETE = "complete"
STATUS_INCOMPLETE = "incomplete"
STATUS_BLOCKED = "blocked_by_qa"
STATUS_NOT_APPLICABLE = "not_applicable"

LAUNCH_SCREEN_QUESTION_KEY = "nav-path:launch-screen"
UNREACHABLE_QUESTION_PREFIX = "nav-path:unreachable:"
EDGE_ACTION_QUESTION_PREFIX = "nav-path:edge-action:"
SWIPE_DIRECTIONS = ("left", "right", "up", "down")

_GENERIC_STEP_RE = re.compile(
    r"^(?:navigate\s+to\b|go\s+to\b|goto\b|proceed\s+to\b|move\s+to\b|"
    r"open\s+(?:the\s+)?screen\b|open\s+.{1,80}?\bscreen\b|"
    r"from\s+home\s+shell\b|reach\s+.+\bvia\s+documented\s+navigation)",
    re.IGNORECASE,
)
_CLEAN_STATE_RE = re.compile(
    r"\b(clean[-\s]?(?:app\s+)?state|clear\s+app\s+data|reset\s+app(?:\s+state)?|fresh\s+install)\b", re.IGNORECASE
)
_LAUNCH_RE = re.compile(r"\b(launch|start\s+the\s+app(?:lication)?)\b", re.IGNORECASE)
_VERIFY_RE = re.compile(r"\b(verify|confirm|wait|assert|check)\b", re.IGNORECASE)
_NUMBERED_RE = re.compile(r"^\s*\d+[\.\)]\s*(.+?)\s*$")
_SWIPE_TRIGGER_TYPES = {"DRAG", "ON_DRAG", "SWIPE", "ON_SWIPE"}
# Figma prototype reactions often encode direction in the type (ON_DRAG_LEFT) or the name.
_SWIPE_DIR_FROM_TYPE = {
    "ON_DRAG_LEFT": "left",
    "ON_DRAG_RIGHT": "right",
    "ON_DRAG_UP": "up",
    "ON_DRAG_DOWN": "down",
    "SWIPE_LEFT": "left",
    "SWIPE_RIGHT": "right",
    "SWIPE_UP": "up",
    "SWIPE_DOWN": "down",
}
_EVIDENCE_RANK = {
    "figma_reaction": 0,
    "qa_clarification": 0,
    "clarified": 0,
    "approved_dfd": 0,
    "source_code": 0,
    "source_extracted": 0,
    "source_extracted_edge": 0,
    "visual_navigation_route": 1,
    "documentation_connector": 1,
    "documentation_map_row": 2,
    "tid_name_match": 3,
}
_BAD_LOCATOR_STATUSES = {"stale", "duplicate", "missing", "invalid", "superseded"}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def is_chrome_screen(screen: Screen | None) -> bool:
    """True for shell chrome (tabs/global alerts) that appear after launch without a dedicated route."""
    if screen is None:
        return False
    code = (screen.screen_code or "").strip().lower()
    if code in CHROME_SCREEN_CODES:
        return True
    node = (screen.figma_node_id or "").strip().lower()
    return any(node.endswith(f":{c}") or f":{c}:" in node for c in CHROME_SCREEN_CODES)


def detect_project_evidence_mode(db: Session, project_id: int, screens: dict[int, Screen] | None = None) -> str:
    """Classify project navigation evidence: design (Figma), source (src:* nodes), or hybrid."""
    project = db.get(Project, project_id)
    has_figma = bool(project and (project.figma_file_key or project.figma_file_url))
    rows = screens or {
        s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
    }
    source_nodes = 0
    for sc in rows.values():
        node = (sc.figma_node_id or "").strip().lower()
        if node.startswith(_SOURCE_NODE_PREFIXES):
            source_nodes += 1
    has_source = source_nodes > 0
    if has_figma and has_source:
        return EVIDENCE_MODE_HYBRID
    if has_source and not has_figma:
        return EVIDENCE_MODE_SOURCE
    return EVIDENCE_MODE_DESIGN


def _normalize_edge_trigger(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize string/source triggers into the dict shape expected by _edge_action."""
    raw = payload.get("trigger")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        label = raw.strip()
        if _LAUNCH_TRIGGER_RE.match(label):
            return {"type": "AFTER_TIMEOUT", "name": label, "label": label, "source_trigger": label}
        return {"type": "ON_CLICK", "name": label, "label": label, "source_trigger": label}
    return {}


def _source_launch_destination(ctx: dict[str, Any], flow_rows: dict[int, NavFlow]) -> int | None:
    """Unique Home/launch destination from source-code launch edges (never invents a screen)."""
    screens = ctx["screens"]
    dests: set[int] = set()
    for f in flow_rows.values():
        payload = _loads(f.steps_json, {})
        evidence = str(payload.get("evidence") or payload.get("kind") or "").strip().lower()
        if evidence not in _SOURCE_EDGE_EVIDENCE and not str(f.flow_key or "").startswith("source.nav."):
            continue
        if f.to_screen_id not in screens:
            continue
        trig = payload.get("trigger")
        trig_txt = ""
        if isinstance(trig, str):
            trig_txt = trig.strip()
        elif isinstance(trig, dict):
            trig_txt = str(trig.get("name") or trig.get("label") or trig.get("source_trigger") or "").strip()
        from_sc = screens.get(f.from_screen_id) if f.from_screen_id in screens else None
        from_code = (from_sc.screen_code or "").lower() if from_sc else ""
        if _LAUNCH_TRIGGER_RE.match(trig_txt) or (
            from_code in {"app_entry", "launch", "splash"} and trig_txt.lower() in {"", "launch", "start"}
        ):
            dests.add(int(f.to_screen_id))
    return dests.pop() if len(dests) == 1 else None


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        val = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default
    return val if isinstance(val, type(default)) else default


def _dumps(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False, default=str)


def _qa_ref(cid: int) -> str:
    return f"QA-{cid:04d}"


# ---------------------------------------------------------------------------
# Context (one per project per call; strict project_id isolation)
# ---------------------------------------------------------------------------


def _sync_approved_qa_nav_edges(
    db: Session,
    project_id: int,
    screens: dict[int, Screen],
    flow_rows: dict[int, NavFlow],
    clarifs: list[QAClarification],
) -> None:
    """Persist approved QA navigation answers and active documented DFD edges into nav_flows."""
    from app.models import DfdNavigationEdge, DfdVersion

    active_pairs: set[tuple[int, int]] = set()
    for f in flow_rows.values():
        if not _loads(f.steps_json, {}).get("superseded_by"):
            active_pairs.add((f.from_screen_id, f.to_screen_id))

    superseded_dfd_version_ids = set(
        db.scalars(
            select(DfdVersion.id).where(
                DfdVersion.project_id == project_id,
                DfdVersion.approval_status == "superseded",
            )
        ).all()
    )
    dirty = False
    for q in clarifs:
        if q.status != "approved" or q.category != "navigation":
            continue
        meta = _loads(q.answer_meta_json, {})
        ev = meta.get("resolution_evidence") if isinstance(meta.get("resolution_evidence"), dict) else {}
        for eid in ev.get("edge_ids") or []:
            try:
                fid = int(eid)
            except (TypeError, ValueError):
                continue
            f = flow_rows.get(fid)
            if f is None:
                continue
            p = _loads(f.steps_json, {})
            is_stale_dfd_edge = (
                p.get("evidence") == "approved_dfd"
                and p.get("dfd_version_id") in superseded_dfd_version_ids
            )
            if p.get("superseded_by") and not is_stale_dfd_edge and (f.from_screen_id, f.to_screen_id) not in active_pairs:
                p["restored_from_superseded_by"] = p.pop("superseded_by")
                p["restored_by_qa_id"] = q.id
                f.steps_json = _dumps(p)
                active_pairs.add((f.from_screen_id, f.to_screen_id))
                dirty = True

        src_id = meta.get("from_screen_id")
        dst_id = meta.get("to_screen_id")
        if src_id is not None and dst_id is not None:
            try:
                src_i, dst_i = int(src_id), int(dst_id)
            except (TypeError, ValueError):
                src_i, dst_i = -1, -1
            if src_i in screens and dst_i in screens and src_i != dst_i and (src_i, dst_i) not in active_pairs:
                fkey = f"qa.nav.{q.id}.{src_i}->{dst_i}"[:240]
                existing = next((r for r in flow_rows.values() if r.flow_key == fkey), None)
                if existing is None:
                    trig = meta.get("trigger") if isinstance(meta.get("trigger"), dict) else {
                        "type": "QA_APPROVED",
                        "label": str(meta.get("action_label") or q.answer or "")[:180],
                        "locatorId": meta.get("locator_id"),
                    }
                    payload = {
                        "kind": "resolved_edge",
                        "evidence": "qa_clarification",
                        "resolution_source": meta.get("resolution_source") or "Manual QA Approval",
                        "qa_clarification_id": q.id,
                        "trigger": trig,
                        "platform": meta.get("platform"),
                    }
                    existing = NavFlow(
                        project_id=project_id,
                        flow_key=fkey,
                        from_screen_id=src_i,
                        to_screen_id=dst_i,
                        steps_json=_dumps(payload),
                    )
                    db.add(existing)
                    db.flush()
                    flow_rows[existing.id] = existing
                    active_pairs.add((src_i, dst_i))
                    dirty = True

    doc_edges = db.scalars(
        select(DfdNavigationEdge)
        .join(DfdVersion, DfdVersion.id == DfdNavigationEdge.version_id)
        .where(
            DfdNavigationEdge.project_id == project_id,
            DfdNavigationEdge.status == "approved",
            DfdNavigationEdge.is_start.is_(False),
            DfdNavigationEdge.edge_type != "alternative",
            DfdVersion.approval_status == "approved",
        )
        .order_by(DfdNavigationEdge.id)
    ).all()
    for de in doc_edges:
        if de.source_screen_id not in screens or de.target_screen_id not in screens:
            continue
        if de.nav_flow_id and de.nav_flow_id in flow_rows:
            f = flow_rows[de.nav_flow_id]
            p = _loads(f.steps_json, {})
            if p.get("superseded_by") and not str(p.get("superseded_by") or "").startswith("dfd:v") and (f.from_screen_id, f.to_screen_id) not in active_pairs:
                p["restored_from_superseded_by"] = p.pop("superseded_by")
                p["restored_by_dfd_edge_id"] = de.id
                f.steps_json = _dumps(p)
                active_pairs.add((f.from_screen_id, f.to_screen_id))
                dirty = True
        else:
            comp = _loads(de.comparison_json, {})
            canon = comp.get("canonical") if isinstance(comp.get("canonical"), dict) else {}
            if str(canon.get("semantic_resolution_status") or "") in ("unresolved_direction", "unresolved_label") or de.action == "unresolved":
                continue
            fkey = f"dfd.edge.{de.id}.{de.source_screen_id}->{de.target_screen_id}"[:240]
            if any(f.flow_key == fkey for f in flow_rows.values()):
                continue
            from app.services.dfd_navigation import _trigger_type_for_edge

            sem_role = canon.get("semantic_role") or "user_action"
            payload = {
                "kind": "resolved_edge",
                "evidence": "approved_dfd",
                "resolution_source": "Approved DFD",
                "dfd_edge_id": de.id,
                "dfd_version_id": de.version_id,
                "dfd_label": de.label,
                "dfd_edge_type": de.edge_type,
                "dfd_action": de.action,
                "dfd_semantic_role": sem_role,
                "dfd_condition": de.condition,
                "platform": canon.get("platform"),
                "connector_node_id": canon.get("connector_node_id"),
                **({"swipe_direction": de.direction} if de.direction else {}),
                "trigger": {
                    "type": _trigger_type_for_edge(de, sem_role),
                    "label": de.label,
                    "locatorId": None,
                    **({"direction": de.direction} if de.direction else {}),
                },
            }
            nf = NavFlow(
                project_id=project_id,
                flow_key=fkey,
                from_screen_id=de.source_screen_id,
                to_screen_id=de.target_screen_id,
                steps_json=_dumps(payload),
            )
            db.add(nf)
            db.flush()
            de.nav_flow_id = nf.id
            flow_rows[nf.id] = nf
            active_pairs.add((de.source_screen_id, de.target_screen_id))
            dirty = True
    if dirty:
        db.flush()


def build_nav_path_context(db: Session, project_id: int, *, platform: str = "android") -> dict[str, Any]:
    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    flow_rows = {
        f.id: f for f in db.scalars(select(NavFlow).where(NavFlow.project_id == project_id)).all()
    }
    clarifs = list(
        db.scalars(
            select(QAClarification).where(QAClarification.project_id == project_id).order_by(QAClarification.id)
        ).all()
    )
    _sync_approved_qa_nav_edges(db, project_id, screens, flow_rows, clarifs)
    adj: dict[int, list[dict[str, Any]]] = {}
    in_deg: dict[int, int] = {sid: 0 for sid in screens}
    self_edges: dict[int, list[dict[str, Any]]] = {}
    from app.services.dfd_canonical import extract_platform_tag

    target_plat = (platform or "").strip().lower()
    for f in sorted(flow_rows.values(), key=lambda r: r.id):
        # Same confirmed-edge semantics as nav_flows.build_nav_flow_graph (tolerant of legacy DFD payloads).
        payload = _loads(f.steps_json, {})
        if payload.get("superseded_by"):
            continue
        if payload.get("kind") == "unresolved" and payload.get("resolution") == "clarified":
            continue
        edge_plat = str(payload.get("platform") or "").strip().lower()
        if edge_plat == "conflict":
            continue
        if edge_plat in ("android", "ios") and target_plat in ("android", "ios") and edge_plat != target_plat:
            continue
        src, dst = f.from_screen_id, f.to_screen_id
        if src not in screens or dst not in screens:
            continue
        if target_plat in ("android", "ios") and edge_plat not in ("shared", "both"):
            sp = extract_platform_tag(screens[src].name)
            dp = extract_platform_tag(screens[dst].name)
            if sp in ("android", "ios") and sp != target_plat:
                continue
            if dp in ("android", "ios") and dp != target_plat:
                continue
        trigger = _normalize_edge_trigger(payload)
        # Keep a dict trigger on the payload copy so downstream action resolution is consistent.
        if trigger and not isinstance(payload.get("trigger"), dict):
            payload = {**payload, "trigger": trigger}
        edge = {
            "id": f.id,
            "flow_key": f.flow_key,
            "from_screen_id": src,
            "to_screen_id": dst,
            "evidence": payload.get("evidence") or (
                "source_code" if str(f.flow_key or "").startswith("source.nav.") else None
            ),
            "trigger_locator": trigger.get("locatorId"),
            "payload": payload,
        }
        if src == dst:
            self_edges.setdefault(src, []).append(edge)
            continue
        adj.setdefault(src, []).append(edge)
        in_deg[dst] = in_deg.get(dst, 0) + 1
    for src in adj:
        adj[src].sort(key=lambda x: (_EVIDENCE_RANK.get(str(x.get("evidence") or ""), 5), x.get("id") or 0))

    locators_by_screen: dict[int, dict[str, Locator]] = {}
    for loc in db.scalars(
        select(Locator)
        .where(
            Locator.project_id == project_id,
            Locator.platform == platform,
            Locator.screen_id.is_not(None),
        )
        .order_by(Locator.id)
    ).all():
        if (loc.verification_status or "").lower() in _BAD_LOCATOR_STATUSES:
            continue
        if loc.source == DEVELOPER_SOURCE:
            if not is_usable_developer_locator(loc):
                continue
        elif loc.source not in FIGMA_PROVENANCE_SOURCES and not loc.figma_element_node_id:
            continue
        locators_by_screen.setdefault(loc.screen_id, {}).setdefault(loc.element_key, loc)

    open_nav_by_screen: dict[int, list[QAClarification]] = {}
    by_key: dict[str, QAClarification] = {}
    for q in clarifs:
        by_key[q.question_key] = q
        if q.status in {"open", "answered"} and q.category == "navigation" and q.screen_id is not None:
            open_nav_by_screen.setdefault(q.screen_id, []).append(q)

    excluded_keys_by_screen: dict[int, set[str]] = {}
    for sid_ex, ekey_ex in db.execute(
        select(Element.screen_id, Element.element_key).where(
            Element.project_id == project_id,
            Element.screen_id.is_not(None),
            Element.excluded_from_ui.is_(True),
        )
    ).all():
        if sid_ex is not None and ekey_ex:
            excluded_keys_by_screen.setdefault(int(sid_ex), set()).add(str(ekey_ex))

    ctx: dict[str, Any] = {
        "project_id": project_id,
        "platform": platform,
        "screens": screens,
        "adj": adj,
        "in_deg": in_deg,
        "self_edges": self_edges,
        "locators_by_screen": locators_by_screen,
        "excluded_keys_by_screen": excluded_keys_by_screen,
        "open_nav_by_screen": open_nav_by_screen,
        "clarifs_by_key": by_key,
        "dfd_start_screen_id": _approved_dfd_start_screen(db, project_id, screens),
        "evidence_mode": detect_project_evidence_mode(db, project_id, screens),
    }
    ctx["entry"] = resolve_entry_screen(ctx, flow_rows)
    return ctx


def _approved_dfd_start_screen(db: Session, project_id: int, screens: dict[int, Screen]) -> int | None:
    """Launch screen from an approved DFD start edge; None when absent or ambiguous (several start screens)."""
    from app.models import DfdNavigationEdge, DfdVersion

    rows = db.scalars(
        select(DfdNavigationEdge.target_screen_id)
        .join(DfdVersion, DfdVersion.id == DfdNavigationEdge.version_id)
        .where(
            DfdNavigationEdge.project_id == project_id,
            DfdNavigationEdge.is_start.is_(True),
            DfdNavigationEdge.status == "approved",
            DfdVersion.approval_status == "approved",
        )
    ).all()
    ids = {int(r) for r in rows if r is not None and int(r) in screens}
    return ids.pop() if len(ids) == 1 else None


def _candidate_entry_screens(ctx: dict[str, Any]) -> list[int]:
    from app.services.execution_plan_builder import _find_root_screens

    return _find_root_screens(ctx["screens"], ctx["adj"], ctx["in_deg"])


def resolve_entry_screen(ctx: dict[str, Any], flow_rows: dict[int, NavFlow]) -> dict[str, Any]:
    """Launch screen: Figma start → approved DFD start → source launch edge → QA-approved → unresolved."""
    screens = ctx["screens"]
    for f in sorted(flow_rows.values(), key=lambda r: r.id):
        payload = _loads(f.steps_json, {})
        if payload.get("kind") == "flow_starting_point" and f.from_screen_id in screens:
            return {"screen_id": f.from_screen_id, "source": "figma_flow_starting_point", "clarification_id": None}
    if ctx.get("dfd_start_screen_id") in screens:
        return {"screen_id": ctx["dfd_start_screen_id"], "source": "approved_dfd_start", "clarification_id": None}
    # Source-only / hybrid: unique source-code launch edge destination (e.g. Home after local init).
    mode = ctx.get("evidence_mode") or EVIDENCE_MODE_DESIGN
    if mode in {EVIDENCE_MODE_SOURCE, EVIDENCE_MODE_HYBRID}:
        source_dest = _source_launch_destination(ctx, flow_rows)
        if source_dest is not None:
            return {"screen_id": source_dest, "source": "source_code_launch", "clarification_id": None}
    q = ctx["clarifs_by_key"].get(LAUNCH_SCREEN_QUESTION_KEY)
    if q is not None and q.status == "approved":
        meta = _loads(q.answer_meta_json, {})
        sid = meta.get("to_screen_id")
        answer = (q.answer or "").strip()
        if sid is None and answer.isdigit():
            sid = int(answer)
        if sid is None and answer:
            low = answer.lower()
            matches = [s.id for s in screens.values() if low in {(s.name or "").lower(), s.screen_code.lower()}]
            sid = matches[0] if len(matches) == 1 else None
        if sid is not None and int(sid) in screens:
            return {"screen_id": int(sid), "source": "qa_clarification", "clarification_id": q.id}
    return {
        "screen_id": None,
        "source": "unresolved",
        "clarification_id": q.id if q is not None and q.status != "dismissed" else None,
    }


# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------


def _reachable(ctx: dict[str, Any], start: int) -> list[int]:
    seen = [start]
    queue = deque([start])
    while queue:
        sid = queue.popleft()
        for e in ctx["adj"].get(sid, []):
            if e["to_screen_id"] not in seen:
                seen.append(e["to_screen_id"])
                queue.append(e["to_screen_id"])
    # Source/hybrid chrome (tabs / global alerts) is present after launch without a route edge.
    mode = ctx.get("evidence_mode") or EVIDENCE_MODE_DESIGN
    if mode in {EVIDENCE_MODE_SOURCE, EVIDENCE_MODE_HYBRID}:
        for sid, sc in (ctx.get("screens") or {}).items():
            if sid not in seen and is_chrome_screen(sc):
                seen.append(sid)
    return seen


def _edge_priority_key(edge: dict[str, Any]) -> tuple[int, int, int, int]:
    p = edge.get("payload") or {}
    sem_role = str(p.get("dfd_semantic_role") or "")
    etype = str(p.get("dfd_edge_type") or "")
    doc_st = str(p.get("documentation_status") or "")
    is_err = 1 if (etype == "error" or sem_role == "validation_outcome") else 0
    is_inf = 1 if (etype == "alternative" or doc_st == "inferred") else 0
    return (is_err, is_inf, _EVIDENCE_RANK.get(str(edge.get("evidence") or ""), 5), int(edge.get("id") or 0))


def resolve_path_between(
    ctx: dict[str, Any], start_screen_id: int, target_screen_id: int
) -> list[dict[str, Any]] | None:
    """Lowest-cost confirmed edge path between two screens, preferring documented non-error edges."""
    if start_screen_id not in ctx["screens"] or target_screen_id not in ctx["screens"]:
        return None
    if start_screen_id == target_screen_id:
        return []
    best_cost: dict[int, tuple[int, int, int, int]] = {start_screen_id: (0, 0, 0, 0)}
    prev: dict[int, dict[str, Any]] = {}
    heap: list[tuple[tuple[int, int, int, int], int]] = [((0, 0, 0, 0), start_screen_id)]
    while heap:
        cost, sid = heapq.heappop(heap)
        if cost > best_cost.get(sid, cost):
            continue
        if sid == target_screen_id:
            path: list[dict[str, Any]] = []
            cur = target_screen_id
            while cur != start_screen_id:
                edge = prev[cur]
                path.append(edge)
                cur = edge["from_screen_id"]
            return list(reversed(path))
        for e in ctx["adj"].get(sid, []):
            dst = e["to_screen_id"]
            e_err, e_inf, e_ev, e_id = _edge_priority_key(e)
            ncost = (cost[0] + e_err, cost[1] + e_inf, cost[2] + 1, cost[3] + e_ev)
            if dst not in best_cost or ncost < best_cost[dst]:
                best_cost[dst] = ncost
                prev[dst] = e
                heapq.heappush(heap, (ncost, dst))
    # Source/hybrid: shell chrome (tabs/global alerts) is present after launch with no dedicated route.
    mode = ctx.get("evidence_mode") or EVIDENCE_MODE_DESIGN
    target_sc = ctx["screens"].get(target_screen_id)
    if start_screen_id == ctx.get("entry", {}).get("screen_id") and mode in {EVIDENCE_MODE_SOURCE, EVIDENCE_MODE_HYBRID} and is_chrome_screen(target_sc):
        return []
    return None


def resolve_launch_path(ctx: dict[str, Any], target_screen_id: int) -> list[dict[str, Any]] | None:
    """Lowest-cost confirmed edge path entry→target preferring documented non-error edges."""
    entry = ctx["entry"]["screen_id"]
    if entry is None:
        return None
    return resolve_path_between(ctx, int(entry), target_screen_id)


def _screen_anchors(ctx: dict[str, Any], sid: int) -> list[list[str]]:
    locs = ctx["locators_by_screen"].get(sid, {})
    if not locs:
        return []
    excl = (ctx.get("excluded_keys_by_screen") or {}).get(sid) or set()
    keys = [k for k in sorted(locs) if k not in excl] or sorted(locs)
    titles = [k for k in keys if "title" in k and not k.endswith(("_root", "_screen", "_page"))]
    tabs_btns = [
        k for k in keys
        if k not in titles
        and not k.endswith(("_root", "_screen", "_page"))
        and any(tok in k for tok in ("_tab_", "_btn_", "_heading", "_label"))
    ]
    roots = [k for k in keys if k.endswith("_root")]
    containers = [k for k in keys if k.endswith(("_screen", "_page")) and not k.endswith("_root")]
    # Prefer concrete child/title/tab anchors alongside container nodes so an unexposed *_screen container
    # never blocks screen arrival when approved child anchors establish arrival.
    preferred = titles + tabs_btns[:2] + roots + containers
    ordered = list(dict.fromkeys(preferred if preferred else keys[:1]))
    return [[locs[k].strategy, locs[k].value, k] for k in ordered[:4]]


def _swipe_direction_from_trigger(trigger: dict[str, Any], payload: dict[str, Any]) -> str | None:
    """Direction from Figma/QA trigger only — never invent. Returns left/right/up/down or None."""
    direction = trigger.get("direction") or payload.get("swipe_direction") or payload.get("direction")
    if direction and str(direction).strip().lower() in SWIPE_DIRECTIONS:
        return str(direction).strip().lower()
    ttype = str(trigger.get("type") or "").upper()
    if ttype in _SWIPE_DIR_FROM_TYPE:
        return _SWIPE_DIR_FROM_TYPE[ttype]
    # e.g. type DRAG/ON_DRAG + name "Prototype · Swipe left · Next page" or "Swipe Right-to-Left (Forward)"
    name = " ".join(
        str(x)
        for x in (
            trigger.get("name"),
            trigger.get("label"),
            payload.get("name"),
            payload.get("label_text"),
            payload.get("connector_name"),
        )
        if x
    ).lower()
    if "left" in name and "right-to-left" in name.replace(" ", ""):
        return "left"
    if "right-to-left" in name or "right to left" in name:
        return "left"
    if "left-to-right" in name or "left to right" in name:
        return "right"
    for d in ("left", "right", "up", "down"):
        if re.search(rf"\bswipe\s+{d}\b", name):
            return d
    if ttype in _SWIPE_TRIGGER_TYPES or ttype.startswith("ON_DRAG"):
        for d in ("left", "right", "up", "down"):
            if re.search(rf"\b{d}\b", name):
                return d
    return None


def _clean_prototype_trigger_label(raw: str | None) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    # Strip Figma prototype overlay prefix like "Prototype · Get Started!" -> "Get Started!"
    text = re.sub(r"^prototype\s*[·:\-/]\s*", "", text, flags=re.IGNORECASE).strip()
    if not text or text.lower() in {"frame", "rectangle", "group", "vector", "buttons", "button"}:
        return None
    return text


def _screen_inputs_and_submit(
    ctx: dict[str, Any], screen_id: int | None
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    src_locs = ctx["locators_by_screen"].get(screen_id) or {} if screen_id is not None else {}
    inputs: list[dict[str, Any]] = []
    submit_loc: dict[str, Any] | None = None
    best_submit_rank = 99
    for k, loc in sorted(src_locs.items()):
        lk = str(k)
        low_k = lk.lower()
        name_l = str(getattr(loc, "figma_element_name", "") or "").lower()
        obs_l = str(getattr(loc, "observed_content", "") or "").lower()
        if "_input_" in low_k or low_k.endswith("_input") or "input" in name_l or "field" in name_l:
            inputs.append({"locator_key": lk, "strategy": loc.strategy, "value": loc.value})
            continue
        if any(bad in low_k for bad in ("_back", "toggle", "forgot", "skip", "_link_")):
            continue
        rank = 99
        if "_btn_submit" in low_k or "_btn_send_" in low_k:
            rank = 0
        elif "_btn_" in low_k and any(w in f"{low_k} {obs_l}" for w in ("submit", "send", "sign up", "log in", "continue", "confirm", "save")):
            rank = 1
        elif "primary" in name_l and obs_l:
            rank = 2
        if rank < best_submit_rank:
            best_submit_rank = rank
            submit_loc = {"locator_key": lk, "strategy": loc.strategy, "value": loc.value}
    return inputs, submit_loc


def _resolve_semantic_prerequisite(
    ctx: dict[str, Any],
    edge: dict[str, Any],
    payload: dict[str, Any],
    lbl: str,
) -> dict[str, Any] | None:
    """Resolve condition / validation-outcome / state-change connectors into executable prerequisites.

    Conditions and error outcomes (e.g. 'Invalid email format', 'Email already in use',
    'Email not tied to an account', 'Sign Up succeeds') are NEVER turned into fake UI taps.
    """
    from app.services.dfd_canonical import parse_canonical_action

    ttype = str((payload.get("trigger") or {}).get("type") or "").upper()
    canon = parse_canonical_action(
        label=lbl,
        raw_action=payload.get("dfd_action"),
        raw_condition=payload.get("dfd_condition"),
        raw_outcome=payload.get("dfd_outcome"),
        trigger_type=ttype,
    )
    sem_role = str(payload.get("dfd_semantic_role") or canon.get("semantic_role") or "")
    canon_role = str(canon.get("semantic_role") or "")
    dfd_edge_type = str(payload.get("dfd_edge_type") or "")
    low = (lbl or "").strip().lower()
    if canon_role == "user_action" and ttype not in {"VALIDATION_OUTCOME", "CONDITION", "STATE_CHANGE"}:
        return None
    if sem_role not in {"validation_outcome", "condition", "state_change", "input"} and ttype not in {
        "VALIDATION_OUTCOME",
        "CONDITION",
        "STATE_CHANGE",
    } and dfd_edge_type != "error":
        return None
    if low.startswith("retry") or low.startswith("back") or "back to " in low:
        return None

    src_id = edge.get("from_screen_id")
    inputs, submit_loc = _screen_inputs_and_submit(ctx, src_id)

    def _pick_inputs(target_kw: str | None) -> list[dict[str, Any]]:
        if not target_kw:
            return list(inputs)
        hits = [f for f in inputs if target_kw in f["locator_key"].lower()]
        return hits or list(inputs)

    # A field-validation transition must not tap a submit control when the approved
    # screen evidence explicitly says that control remains disabled for the input.
    # This is evidence-driven and applies to any app/screen; absent that evidence the
    # existing prerequisite resolution remains unchanged.
    if "invalid email" in low:
        notes = " ".join(
            str(getattr(ctx.get("screens", {}).get(sid), "design_notes", "") or "")
            for sid in (edge.get("from_screen_id"), edge.get("to_screen_id"))
        ).lower()
        disabled_submit = re.search(
            r"\b(?:send|submit|primary)\b[^.!?]{0,100}\b(?:disabled|inactive)\b"
            r"|\b(?:disabled|inactive)\b[^.!?]{0,100}\b(?:send|submit|primary)\b",
            notes,
        )
        email_inputs = _pick_inputs("email")
        if disabled_submit and email_inputs:
            email = dict(email_inputs[0])
            email["test_value"] = "invalid-email-format"
            return {
                "kind": "input",
                "locator_key": email["locator_key"],
                "strategy": email["strategy"],
                "value": email["value"],
                "input_fields": [email],
                "dismiss_keyboard": True,
                "figma_locator_found": True,
                "locator_source": "figma_input_fields",
                "trigger_name": lbl,
                "semantic_role": sem_role,
                "validation_on_input": True,
                "submit_suppressed_by_evidence": True,
            }

    if sem_role == "input" or canon.get("action") == "input":
        kw = "email" if "email" in low else ("password" if "password" in low else None)
        chosen = _pick_inputs(kw)
        if chosen:
            return {
                "kind": "input",
                "locator_key": chosen[0]["locator_key"],
                "strategy": chosen[0]["strategy"],
                "value": chosen[0]["value"],
                "input_fields": chosen,
                "dismiss_keyboard": True,
                "figma_locator_found": True,
                "locator_source": "figma_input_fields",
                "trigger_name": lbl,
                "semantic_role": sem_role,
                "matched_from_figma_trigger_name": lbl,
            }
        return {
            "kind": "condition_prerequisite",
            "locator_key": None,
            "strategy": None,
            "value": None,
            "figma_locator_found": False,
            "locator_source": "approved_dfd_prerequisite",
            "trigger_name": lbl,
            "semantic_role": sem_role,
            "condition": lbl,
            "manual_only": True,
        }

    # Uncontrolled server/toast/system failures cannot be deterministically triggered via input values alone.
    if re.search(r"\bother\b.*\b(?:fail|failure|error)\b", low):
        # Approved QA may name a controlled backend-failure fixture without provisioning it.
        # Attach the fixture ref when evidence exists; readiness stays blocked until it is available.
        fixture_ref = "FIXTURE_CONTROLLED_BACKEND_FAILURE"
        return {
            "kind": "condition_prerequisite",
            "locator_key": None,
            "strategy": None,
            "value": None,
            "figma_locator_found": False,
            "locator_source": "approved_dfd_condition",
            "trigger_name": lbl,
            "semantic_role": "validation_outcome",
            "condition": lbl,
            "fixture_ref": fixture_ref,
            "requires_fault_injection_or_fixture": True,
            "manual_only": True,
        }

    # Build concrete input + submit prerequisite for validation_outcome / state_change / condition.
    input_plan: list[dict[str, Any]] = []
    fixture_ref: str | None = None
    if "already in use" in low or "already registered" in low or "already exists" in low:
        fixture_ref = "FIXTURE_EXISTING_EMAIL"
        for f in inputs:
            lk = f["locator_key"].lower()
            entry = dict(f)
            if "email" in lk:
                entry["fixture_ref"] = "FIXTURE_EXISTING_EMAIL"
            input_plan.append(entry)
    elif "not tied to an account" in low or "no account found" in low:
        fixture_ref = "FIXTURE_UNREGISTERED_EMAIL"
        for f in _pick_inputs("email"):
            entry = dict(f)
            entry["fixture_ref"] = "FIXTURE_UNREGISTERED_EMAIL"
            input_plan.append(entry)
    elif "invalid email" in low:
        for f in inputs:
            lk = f["locator_key"].lower()
            entry = dict(f)
            if "email" in lk:
                entry["test_value"] = "invalid-email-format"
            input_plan.append(entry)
    elif "invalid password" in low or "invalid credentials" in low or "invalid email / password" in low:
        fixture_ref = "FIXTURE_INVALID_PASSWORD"
        for f in inputs:
            lk = f["locator_key"].lower()
            entry = dict(f)
            if "password" in lk:
                entry["fixture_ref"] = "FIXTURE_INVALID_PASSWORD"
            elif "email" in lk:
                entry["fixture_ref"] = "FIXTURE_VALID_EMAIL"
            input_plan.append(entry)
    elif "succeeds" in low or "valid credentials" in low:
        for f in inputs:
            lk = f["locator_key"].lower()
            entry = dict(f)
            if "email" in lk and "login" in lk:
                entry["fixture_ref"] = "FIXTURE_VALID_EMAIL"
                fixture_ref = fixture_ref or "FIXTURE_VALID_EMAIL"
            elif "password" in lk and "login" in lk:
                entry["fixture_ref"] = "FIXTURE_VALID_PASSWORD"
                fixture_ref = fixture_ref or "FIXTURE_VALID_PASSWORD"
            elif "email" in lk and ("signup" in lk or "register" in lk or "sign up" in low):
                entry["fixture_ref"] = "FIXTURE_SIGNUP_EMAIL"
                entry["synthetic_unique_email"] = True
            elif "password" in lk and ("signup" in lk or "register" in lk or "sign up" in low):
                entry["fixture_ref"] = "FIXTURE_VALID_PASSWORD"
                fixture_ref = fixture_ref or "FIXTURE_VALID_PASSWORD"
            input_plan.append(entry)
    else:
        input_plan = list(inputs)

    if input_plan and (submit_loc is not None or "invalid email" in low):
        return {
            "kind": "input_and_submit",
            "locator_key": submit_loc["locator_key"] if submit_loc else input_plan[0]["locator_key"],
            "strategy": submit_loc["strategy"] if submit_loc else input_plan[0]["strategy"],
            "value": submit_loc["value"] if submit_loc else input_plan[0]["value"],
            "input_fields": input_plan,
            "submit_locator": submit_loc,
            "dismiss_keyboard": True,
            "fixture_ref": fixture_ref,
            "figma_locator_found": True,
            "locator_source": "dfd_semantic_prerequisite",
            "trigger_name": lbl,
            "semantic_role": sem_role,
            "resolved_prerequisite": True,
        }

    return {
        "kind": "condition_prerequisite",
        "locator_key": None,
        "strategy": None,
        "value": None,
        "figma_locator_found": False,
        "locator_source": "approved_dfd_condition",
        "trigger_name": lbl,
        "semantic_role": sem_role or "condition",
        "condition": lbl,
        "manual_only": True,
    }


def _edge_action(ctx: dict[str, Any], edge: dict[str, Any]) -> dict[str, Any] | None:
    """Executable/manual action for an edge from Figma/DFD/source/QA evidence; None when unknown."""
    payload = edge.get("payload") or {}
    trigger = _normalize_edge_trigger(payload) if not isinstance(payload.get("trigger"), dict) else payload.get("trigger") or {}
    evidence = str(edge.get("evidence") or payload.get("evidence") or "").strip().lower()
    ttype = str(trigger.get("type") or "").upper()
    direction = _swipe_direction_from_trigger(trigger, payload)
    back_label = _clean_prototype_trigger_label(
        trigger.get("label") or trigger.get("name") or payload.get("dfd_label")
    ) or "Back"
    if payload.get("dfd_action") == "back" or (
        ttype in {"BACK", "DFD_ACTION", "ANDROID_BACK", "IOS_BACK"}
        and re.match(r"^back\b", back_label, re.IGNORECASE)
    ):
        return {"kind": "back", "trigger_name": "Back", "documented_trigger_name": back_label}
    # Source-code launch / automatic transition after local initialization.
    if evidence in _SOURCE_EDGE_EVIDENCE and (
        ttype == "AFTER_TIMEOUT" or _LAUNCH_TRIGGER_RE.match(str(trigger.get("name") or trigger.get("label") or ""))
    ):
        return {"kind": "auto", "timeout_ms": trigger.get("timeout"), "locator_source": "source_code_launch"}
    if ttype == "AFTER_TIMEOUT" or payload.get("dfd_action") == "auto":
        return {"kind": "auto", "timeout_ms": trigger.get("timeout")}
    if direction and edge.get("evidence") == "approved_dfd" and payload.get("dfd_action") in ("swipe", "swipe_or_tap"):
        return {"kind": "swipe", "direction": direction}
    if ttype in _SWIPE_TRIGGER_TYPES or ttype in _SWIPE_DIR_FROM_TYPE or ttype.startswith("ON_DRAG"):
        if direction:
            action = {"kind": "swipe", "direction": direction}
            label = _clean_prototype_trigger_label(trigger.get("name") or trigger.get("label"))
            if label:
                action["trigger_name"] = label
            if trigger.get("nodeId"):
                action["trigger_node_id"] = trigger["nodeId"]
            return action
        return None
    lbl_sem = _clean_prototype_trigger_label(trigger.get("label") or trigger.get("name") or payload.get("dfd_label")) or ""
    if lbl_sem:
        sem_prereq = _resolve_semantic_prerequisite(ctx, edge, payload, lbl_sem)
        if sem_prereq is not None:
            return sem_prereq
    key = edge.get("trigger_locator") or trigger.get("locatorId")
    if key:
        screen_locs = ctx["locators_by_screen"].get(edge["from_screen_id"], {})
        loc = screen_locs.get(str(key))
        if loc is not None or str(key).startswith(("tid:", "dev:")):
            return {
                "kind": "tap",
                "locator_key": str(key),
                "strategy": loc.strategy if loc else None,
                "value": loc.value if loc else None,
                "figma_locator_found": loc is not None,
                "locator_source": loc.source if loc else None,
            }
    # Figma ON_CLICK with a button name but no explicit locatorId: match an authoritative
    # Figma or developer locator on the same screen deterministically (never invent a value).
    if ttype in {"ON_CLICK", "ON_TAP", "TAP"} and not key:
        raw_lbl = _clean_prototype_trigger_label(trigger.get("name") or trigger.get("label")) or ""
        low_lbl = raw_lbl.lower()
        # Form-input / keyboard-dismissal DFD transitions (e.g. "All inputs valid; dismiss keyboard")
        # are Appium text-entry + hide_keyboard() actions on the screen's Figma input locators.
        if any(
            phrase in low_lbl
            for phrase in ("all inputs valid", "dismiss keyboard", "fill both fields", "fill all fields", "enter valid")
        ):
            src_locs = ctx["locators_by_screen"].get(edge.get("from_screen_id")) or {}
            input_fields = [
                {"locator_key": str(k), "strategy": loc.strategy, "value": loc.value}
                for k, loc in sorted(src_locs.items())
                if "input" in str(k).lower() or "field" in str(k).lower()
            ]
            return {
                "kind": "input",
                "locator_key": input_fields[0]["locator_key"] if input_fields else None,
                "input_fields": input_fields,
                "dismiss_keyboard": "keyboard" in low_lbl or True,
                "figma_locator_found": bool(input_fields),
                "locator_source": "figma_input_fields",
                "trigger_name": raw_lbl,
                "matched_from_figma_trigger_name": raw_lbl,
            }
        matched = _developer_tap_for_trigger_name(ctx, edge.get("from_screen_id"), trigger)
        if matched is not None:
            return matched
        # Authorized device walk: content-desc tap when developer/Figma locator is absent.
        desc = (trigger.get("content_desc") or payload.get("device_content_desc") or "").strip()
        if desc and (payload.get("resolution_source") or "") == "Device Navigation Observation":
            return {
                "kind": "tap",
                "locator_key": None,
                "strategy": "ACCESSIBILITY_ID",
                "value": desc,
                "figma_locator_found": False,
                "locator_source": "device_content_desc",
                "device_content_desc": desc,
                "text": f"Tap content-desc '{desc}' (Device Navigation Observation)",
            }
        # Named Figma prototype trigger without Automation ID: valid for manual test cases,
        # while automation readiness remains blocked until an exact verified locator exists.
        clean_name = _clean_prototype_trigger_label(trigger.get("name") or trigger.get("label"))
        if clean_name:
            return {
                "kind": "tap",
                "locator_key": None,
                "strategy": None,
                "value": None,
                "figma_locator_found": False,
                "locator_source": "figma_prototype_trigger",
                "trigger_name": clean_name,
                "trigger_node_id": trigger.get("nodeId"),
                "manual_only": True,
            }
    # Supplementary visual navigation route with explicit label or swipe direction
    if edge.get("evidence") == "visual_navigation_route":
        lbl = _clean_prototype_trigger_label(
            trigger.get("label") or payload.get("label_text") or payload.get("connector_name")
        )
        if direction and lbl and "swipe" in lbl.lower():
            return {"kind": "swipe", "direction": direction, "trigger_name": lbl, "manual_only": True}
        if lbl:
            return {
                "kind": "tap",
                "locator_key": None,
                "strategy": None,
                "value": None,
                "figma_locator_found": False,
                "locator_source": "visual_navigation_route",
                "trigger_name": lbl,
                "trigger_node_id": trigger.get("connector_node_id") or payload.get("connector_node_id"),
                "manual_only": True,
            }
    if edge.get("evidence") == "approved_dfd":
        dfd_action = payload.get("dfd_action")
        if dfd_action == "auto":
            return {"kind": "auto", "timeout_ms": trigger.get("timeout")}
        lbl = _clean_prototype_trigger_label(trigger.get("label") or trigger.get("name") or payload.get("dfd_label"))
        if lbl:
            sem_prereq = _resolve_semantic_prerequisite(ctx, edge, payload, lbl)
            if sem_prereq is not None:
                return sem_prereq
            low_lbl = lbl.lower()
            if dfd_action == "input" or any(
                phrase in low_lbl
                for phrase in ("all inputs valid", "dismiss keyboard", "fill both fields", "fill all fields", "enter valid")
            ):
                src_locs = ctx["locators_by_screen"].get(edge.get("from_screen_id")) or {}
                input_fields = [
                    {"locator_key": str(k), "strategy": loc.strategy, "value": loc.value}
                    for k, loc in sorted(src_locs.items())
                    if "input" in str(k).lower() or "field" in str(k).lower()
                ]
                if input_fields:
                    return {
                        "kind": "input",
                        "locator_key": input_fields[0]["locator_key"],
                        "strategy": input_fields[0]["strategy"],
                        "value": input_fields[0]["value"],
                        "input_fields": input_fields,
                        "dismiss_keyboard": True,
                        "figma_locator_found": True,
                        "locator_source": "figma_input_fields",
                        "trigger_name": lbl,
                        "matched_from_figma_trigger_name": lbl,
                    }
            matched = _developer_tap_for_trigger_name(ctx, edge.get("from_screen_id"), {"name": lbl, "label": lbl})
            if matched is not None:
                return matched
            return {
                "kind": "input" if dfd_action == "input" else "tap",
                "locator_key": None,
                "strategy": None,
                "value": None,
                "figma_locator_found": False,
                "locator_source": "approved_dfd_action",
                "trigger_name": lbl,
                "manual_only": True,
            }
    # Source-code edges with named actions (tabs, sell, buy, send, etc.).
    if evidence in _SOURCE_EDGE_EVIDENCE:
        lbl = _clean_prototype_trigger_label(trigger.get("label") or trigger.get("name") or trigger.get("source_trigger"))
        if lbl:
            matched = _developer_tap_for_trigger_name(ctx, edge.get("from_screen_id"), {"name": lbl, "label": lbl})
            if matched is not None:
                matched["locator_source"] = matched.get("locator_source") or "source_code"
                return matched
            return {
                "kind": "tap",
                "locator_key": None,
                "strategy": None,
                "value": None,
                "figma_locator_found": False,
                "locator_source": "source_code_action",
                "trigger_name": lbl,
                "manual_only": True,
            }
    if direction and payload.get("resolution_source"):
        return {"kind": "swipe", "direction": direction}
    return None


def _normalize_label_text(text: str | None) -> str:
    raw = (text or "").replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"[^a-z0-9]+", " ", raw.lower()).strip()


def _developer_tap_for_trigger_name(
    ctx: dict[str, Any], screen_id: int | None, trigger: dict[str, Any]
) -> dict[str, Any] | None:
    """Deterministically map a named Figma click to one authoritative Figma/developer locator
    on the same screen (exact node ID -> exact visible label -> unique token match). Never invents IDs.
    """
    if screen_id is None:
        return None
    locs = ctx["locators_by_screen"].get(screen_id) or {}
    if not locs:
        return None

    def _result(loc_key: str, loc: Any) -> dict[str, Any]:
        is_authoritative = (
            getattr(loc, "source", None) in FIGMA_PROVENANCE_SOURCES
            or getattr(loc, "source", None) == DEVELOPER_SOURCE
            or bool(getattr(loc, "figma_element_node_id", None))
        )
        return {
            "kind": "tap",
            "locator_key": loc_key,
            "strategy": loc.strategy if loc else None,
            "value": loc.value if loc else None,
            "figma_locator_found": bool(is_authoritative),
            "locator_source": loc.source if loc else DEVELOPER_SOURCE,
            "matched_from_figma_trigger_name": trigger.get("name") or trigger.get("label"),
        }

    # 1. Exact Figma element node ID match
    trig_node = str(trigger.get("nodeId") or "").strip()
    if trig_node:
        for loc_key, loc in locs.items():
            if (getattr(loc, "figma_element_node_id", None) or "").strip() == trig_node:
                return _result(str(loc_key), loc)

    raw_name = str(trigger.get("name") or trigger.get("label") or "")
    clean_name = _clean_prototype_trigger_label(raw_name) or raw_name
    norm_clean = _normalize_label_text(clean_name)
    # Also handle multi-segment prototype labels like "Sign Up · Show invalid email" -> primary control "Sign Up"
    primary_segment = clean_name.split("·", 1)[0].strip() if "·" in clean_name else clean_name
    norm_primary = _normalize_label_text(primary_segment)

    if len(norm_clean) < 2:
        return None

    # Exclude screen-root / container / static non-interactive label locators from tap matching
    actionable_items = [
        (str(k), loc)
        for k, loc in locs.items()
        if not str(k).endswith(
            ("_screen", "_page", "_root", "_container", "_nav_bar", "_title", "_description", "_message", "_hint", "_indicator")
        )
        and "_label_" not in str(k).lower()
    ]
    if not actionable_items:
        return None

    # 2. Exact visible label match against observed_content (authoritative Figma button text)
    exact_matches: list[tuple[str, Any]] = []
    for loc_key, loc in actionable_items:
        obs_norm = _normalize_label_text(getattr(loc, "observed_content", None))
        if not obs_norm:
            continue
        if obs_norm == norm_clean or (norm_primary and len(norm_primary) >= 3 and obs_norm == norm_primary):
            exact_matches.append((loc_key, loc))
    if len(exact_matches) == 1:
        return _result(*exact_matches[0])

    # 3. Deterministic semantic token match (strict uniqueness required — ties return None)
    tokens = [t for t in re.split(r"[^a-z0-9]+", norm_clean) if len(t) >= 3]
    tokens = [t for t in tokens if t not in {"the", "and", "for", "with", "button", "link", "sense", "screen", "prototype", "options"}]
    if not tokens:
        return None

    scored: list[tuple[int, str, Any]] = []
    for loc_key, loc in actionable_items:
        blob = " ".join(
            [
                loc_key,
                str(getattr(loc, "value", "") or ""),
                str(getattr(loc, "figma_element_name", "") or ""),
                _normalize_label_text(getattr(loc, "observed_content", None)),
            ]
        ).lower()
        score = sum(1 for t in tokens if t in blob)
        if "get" in tokens and "started" in tokens and "get_started" in blob:
            score = max(score, 3)
        if "account" in tokens and "login" in blob and ("link" in blob or "already" in norm_clean):
            score = max(score, 3)
        if "account" in tokens and ("sign_up" in blob or "signup" in blob) and ("don" in norm_clean or "not" in norm_clean):
            score = max(score, 3)
        if "back" in tokens and ("btn_back" in blob or "_back" in loc_key.lower()):
            score = max(score, 3)
        if "forgot" in tokens and "password" in tokens and "forgot_password" in blob:
            score = max(score, 3)
        if "email" in tokens and ("continue" in tokens or "open" in tokens or "sign" in norm_clean.split()) and (
            "continue_email" in blob or "open_email_form" in blob
        ):
            score = max(score, 3)
        if "password" in tokens and ("show" in tokens or "hide" in tokens or "toggle" in tokens) and "toggle_password" in blob:
            score = max(score, 3)
        if "recovery" in tokens and "send" in tokens and "btn_send_email" in blob:
            score = max(score, 3)
        if "signup" in tokens and "failure" in tokens and "signup_btn_submit" in blob:
            score = max(score, 3)
        if ("later" in tokens or ("without" in tokens and "logging" in tokens)) and ("continue_without_login" in blob or "skip" in blob or "later" in blob):
            score = max(score, 3)
        if ("log" in norm_clean.split() and "in" in norm_clean.split() or "login" in tokens) and "login_btn_submit" in blob:
            score = max(score, 3)
        if "sign" in norm_clean.split() and "up" in norm_clean.split() and "signup_btn_submit" in blob and "later" not in tokens and "email" not in tokens:
            score = max(score, 3)
        if score >= 2:
            scored.append((score, loc_key, loc))
    scored.sort(key=lambda x: (-x[0], x[1]))
    if not scored or (len(scored) > 1 and scored[0][0] == scored[1][0]):
        return None
    _, loc_key, loc = scored[0]
    return _result(loc_key, loc)


_DESIGN_DURATION_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)\b", re.IGNORECASE)


def _transient_screen_meta(
    ctx: dict[str, Any], sid: int, *, explicit_transient: bool = False
) -> dict[str, Any]:
    """Derive transient classification and bounded observation window from approved outgoing transitions and screen metadata.

    A transient screen (e.g. Splash) stays transient even when it has anchors or is the final target screen.
    """
    sc = ctx["screens"][sid]
    low_name = (sc.name or "").lower()
    low_code = (sc.screen_code or "").lower()
    notes = getattr(sc, "design_notes", None) or ""
    low_notes = notes.lower()

    auto_timeout_s: float | None = None
    timing_source: str | None = None
    auto_dst_id: int | None = None
    has_auto_outgoing = False
    for edge in ctx["adj"].get(sid, []):
        act = _edge_action(ctx, edge) or {}
        if act.get("kind") == "auto":
            has_auto_outgoing = True
            auto_dst_id = edge.get("to_screen_id")
            raw_ms = act.get("timeout_ms")
            if isinstance(raw_ms, (int, float)) and raw_ms > 0:
                auto_timeout_s = round(float(raw_ms) / 1000.0 if raw_ms > 100 else float(raw_ms), 2)
                timing_source = edge.get("evidence") or "approved_transition"
            break

    is_splash_or_loading = (
        "splash" in low_name
        or "splash" in low_code
        or "auto transition" in low_notes
        or "auto-transition" in low_notes
        or "after timeout" in low_notes
    )
    if auto_timeout_s is None and is_splash_or_loading and notes:
        m = _DESIGN_DURATION_RE.search(notes)
        if m:
            val = float(m.group(1))
            if 0.5 <= val <= 30.0:
                auto_timeout_s = round(val, 2)
                timing_source = "screen_design_notes"

    is_transient = bool(explicit_transient or has_auto_outgoing or is_splash_or_loading)
    observation_window_s: float | None = None
    if is_transient:
        base_s = auto_timeout_s if auto_timeout_s is not None else 5.0
        observation_window_s = round(min(max(base_s + 2.0, 3.0), 8.0), 2)
    return {
        "is_transient": is_transient,
        "expected_duration_s": auto_timeout_s,
        "observation_window_s": observation_window_s,
        "timing_source": timing_source,
        "auto_destination_screen_id": auto_dst_id,
    }


def build_path_steps(ctx: dict[str, Any], path: list[dict[str, Any]], target_screen_id: int) -> list[dict[str, Any]]:
    cache_key = (
        tuple((e.get("id"), e.get("from"), e.get("to")) for e in path),
        target_screen_id,
    )
    steps_cache: dict[Any, list[dict[str, Any]]] = ctx.setdefault("_path_steps_cache", {})
    cached = steps_cache.get(cache_key)
    if cached is not None:
        return [dict(s) for s in cached]
    screens = ctx["screens"]
    entry = ctx["entry"]["screen_id"]
    resolved_platform = str(ctx.get("platform") or "android").strip().lower()
    steps: list[dict[str, Any]] = [
        {
            "kind": "clean_state_init",
            "text": "Initialize clean app state (clean_run_start: terminate the app and clear app data)",
            "expected": "App is closed with no retained session or data",
            "resolved_platform": resolved_platform,
            "platform_handlers": {
                "android": "terminate_app_then_clear_app_data_or_consume_pre_session_clean",
                "ios": "xcuitest_no_reset_false_then_terminate_and_launch",
            },
        },
        {"kind": "launch", "text": "Launch the application", "expected": "Application process starts", "resolved_platform": resolved_platform},
    ]

    def _sync_target(sid: int, *, is_transient: bool = False) -> dict[str, Any]:
        sc = screens[sid]
        anchors = _screen_anchors(ctx, sid)
        anchor_txt = f" [{', '.join(a[2] for a in anchors)}]" if anchors else ""
        t_meta = _transient_screen_meta(ctx, sid, explicit_transient=is_transient)
        step: dict[str, Any] = {
            "kind": "sync_target",
            "screen_id": sid,
            "screen_name": sc.name or sc.screen_code,
            "figma_node_id": sc.figma_node_id,
            "anchors": anchors,
            "is_transient": t_meta["is_transient"],
            "text": f"Synchronize on target screen '{sc.name or sc.screen_code}'{anchor_txt}",
            "expected": "",
        }
        if t_meta["observation_window_s"] is not None:
            step["observation_window_s"] = t_meta["observation_window_s"]
        if t_meta["expected_duration_s"] is not None:
            step["expected_duration_s"] = t_meta["expected_duration_s"]
        if t_meta["timing_source"]:
            step["timing_source"] = t_meta["timing_source"]
        if t_meta["auto_destination_screen_id"] is not None:
            step["auto_destination_screen_id"] = t_meta["auto_destination_screen_id"]
            dst_anchors = _screen_anchors(ctx, int(t_meta["auto_destination_screen_id"]))
            if dst_anchors:
                step["auto_destination_anchors"] = dst_anchors
        return step

    # NAV-PATH-001 + UI-LOC-001: actionable transitions + minimum sync ONLY (no intermediate screen assertions).
    for idx_edge, edge in enumerate(path):
        src = screens[edge["from_screen_id"]]
        dst = screens[edge["to_screen_id"]]
        action = _edge_action(ctx, edge) or {}
        src_name = src.name or src.screen_code
        dst_name = dst.name or dst.screen_code
        if action.get("kind") == "tap":
            if action.get("locator_key"):
                text = f"On '{src_name}', tap '{action['locator_key']}' to navigate to '{dst_name}'"
            elif action.get("device_content_desc") or action.get("value"):
                label = action.get("device_content_desc") or action.get("value")
                text = f"On '{src_name}', tap content-desc '{label}' to navigate to '{dst_name}' (Device Navigation Observation)"
            elif action.get("trigger_name"):
                src_note = (
                    "Approved DFD trigger; locator missing in Figma — manual verification supported, blocked for automation"
                    if edge.get("evidence") == "approved_dfd"
                    else "Figma trigger; locator missing in Figma — manual verification supported, blocked for automation"
                )
                text = f"On '{src_name}', tap '{action['trigger_name']}' ({src_note})"
            else:
                text = action.get("text") or f"On '{src_name}', tap the navigation control to navigate to '{dst_name}'"
        elif action.get("kind") == "input":
            trig_lbl = action.get("trigger_name") or "complete form input"
            text = f"On '{src_name}', {trig_lbl} to navigate to '{dst_name}' (Approved DFD)"
        elif action.get("kind") == "input_and_submit":
            trig_lbl = action.get("trigger_name") or "submit condition"
            sub_k = (action.get("submit_locator") or {}).get("locator_key")
            fref = action.get("fixture_ref")
            extra = f" using '{sub_k}'" if sub_k else ""
            fix = f" [fixture: {fref}]" if fref else ""
            text = f"On '{src_name}', satisfy '{trig_lbl}'{extra}{fix} to reach '{dst_name}' (Approved DFD)"
        elif action.get("kind") == "condition_prerequisite":
            trig_lbl = action.get("trigger_name") or "external/system condition"
            text = (
                f"On '{src_name}', verify condition '{trig_lbl}' to reach '{dst_name}' "
                "(Approved DFD condition/outcome — requires controlled fixture/fault injection; not a UI tap)"
            )
        elif action.get("kind") == "back":
            text = f"On '{src_name}', press Back to return to '{dst_name}'"
        elif action.get("kind") == "auto":
            t_sec = action.get("timeout_ms")
            src_meta = _transient_screen_meta(ctx, src.id, explicit_transient=True)
            exp_s = (
                round(float(t_sec) / 1000.0 if float(t_sec) > 100 else float(t_sec), 2)
                if isinstance(t_sec, (int, float)) and t_sec > 0
                else src_meta["expected_duration_s"]
            )
            obs_s = round(min(max((exp_s or 5.0) + 2.0, 3.0), 10.0), 2)
            t_hint = f" ({exp_s}s)" if exp_s is not None else ""
            src_lbl = "Approved DFD" if edge.get("evidence") == "approved_dfd" else "Figma after-timeout"
            text = f"Wait for automatic transition from '{src_name}' to '{dst_name}'{t_hint} ({src_lbl})"
            action = {
                **action,
                "source_anchors": _screen_anchors(ctx, src.id),
                "destination_anchors": _screen_anchors(ctx, dst.id),
                "expected_duration_s": exp_s,
                "observation_window_s": obs_s,
            }
        else:
            text = f"On '{src_name}', swipe {action.get('direction')} to navigate to '{dst_name}'"
            action = {
                **action,
                "destination_anchors": _screen_anchors(ctx, dst.id),
            }
        condition = (edge.get("payload") or {}).get("condition")
        if condition:
            # Condition/outcome edges with resolved executable prerequisites don't block as missing QA test data
            # unless the condition text explicitly flags unprovided QA data.
            needs_qa_data = (not action.get("resolved_prerequisite")) or ("qa-provided" in str(condition).lower())
            if needs_qa_data:
                action = {**action, "condition": condition, "requires_test_data": True}
            else:
                action = {**action, "condition": condition}
            text += f" ({condition})"
        steps.append(
            {
                **action,
                "flow_id": edge.get("id"),
                "evidence": edge.get("evidence"),
                "from_screen_id": src.id,
                "to_screen_id": dst.id,
                "text": text,
                "expected": "",
            }
        )
    if path or target_screen_id == entry:
        t_meta_target = _transient_screen_meta(ctx, target_screen_id)
        steps.append(_sync_target(target_screen_id, is_transient=t_meta_target["is_transient"]))
    elif is_chrome_screen(screens.get(target_screen_id)):
        # Source/hybrid chrome: launch lands on entry; tab bar / global alert is already present.
        if entry is not None and entry != target_screen_id:
            t_meta_entry = _transient_screen_meta(ctx, entry)
            steps.append(_sync_target(entry, is_transient=t_meta_entry["is_transient"]))
        t_meta_target = _transient_screen_meta(ctx, target_screen_id)
        steps.append(_sync_target(target_screen_id, is_transient=t_meta_target["is_transient"]))
    steps_cache[cache_key] = steps
    return [dict(s) for s in steps]


# ---------------------------------------------------------------------------
# Step parsing + validation
# ---------------------------------------------------------------------------


def _step_lines(steps_text: str | None) -> list[str]:
    out: list[str] = []
    for raw in (steps_text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _NUMBERED_RE.match(line)
        if m:
            out.append(m.group(1))
        elif not line.endswith(":"):
            out.append(line)
    return out


def find_generic_steps(steps_text: str | None) -> list[str]:
    return [line for line in _step_lines(steps_text) if _GENERIC_STEP_RE.match(line)]


def _mentions_screen(line: str, name: str, all_names: list[str]) -> bool:
    low, n = line.lower(), name.lower()
    if n not in low:
        return False
    return not any(len(o) > len(n) and n in o.lower() and o.lower() in low for o in all_names)


_BACK_NAV_RE = re.compile(r"\bback\b", re.IGNORECASE)


def _clarification_applies_to_edge(q: QAClarification, edge: dict[str, Any], screens: dict[int, Screen]) -> bool:
    key = q.question_key or ""
    if key.startswith(EDGE_ACTION_QUESTION_PREFIX):
        return str(edge.get("id")) == key[len(EDGE_ACTION_QUESTION_PREFIX):]
    ev = _loads(q.evidence_json, {})
    q_text = f"{q.question or ''} {ev.get('node_name') or ''}"
    payload = edge.get("payload") or {}
    trig = payload.get("trigger") if isinstance(payload.get("trigger"), dict) else {}
    edge_text = " ".join(
        str(x or "")
        for x in (edge.get("flow_key"), trig.get("name"), trig.get("label"), payload.get("dfd_label"), payload.get("dfd_action"))
    )
    if _BACK_NAV_RE.search(q_text) and not _BACK_NAV_RE.search(edge_text):
        return False
    ev_codes = {str(c).lower() for c in (ev.get("screen_codes") or []) if c}
    src = screens.get(edge.get("from_screen_id"))
    dst = screens.get(edge.get("to_screen_id"))
    if ev_codes and len(ev_codes) > 1 and src is not None and dst is not None:
        if src.screen_code.lower() in ev_codes and dst.screen_code.lower() not in ev_codes:
            return False
    return True


def _blocking_refs_for_gap(
    ctx: dict[str, Any],
    screen_ids: list[int],
    *,
    edge: dict[str, Any] | None = None,
    target_screen_id: int | None = None,
) -> list[int]:
    ids: list[int] = []
    target_code = (
        ctx["screens"][target_screen_id].screen_code.lower()
        if target_screen_id is not None and target_screen_id in ctx["screens"]
        else None
    )
    for sid in screen_ids:
        for q in ctx["open_nav_by_screen"].get(sid, []):
            if edge is not None and not _clarification_applies_to_edge(q, edge, ctx["screens"]):
                continue
            if edge is None and target_code is not None:
                ev = _loads(q.evidence_json, {})
                ev_codes = {str(c).lower() for c in (ev.get("screen_codes") or []) if c}
                if _BACK_NAV_RE.search(q.question or "") and target_code not in ev_codes and target_code not in (q.question or "").lower():
                    continue
            ids.append(q.id)
    return sorted(set(ids))


def validate_case(ctx: dict[str, Any], case: TestCase) -> dict[str, Any]:
    """Return complete / incomplete (missing items) / blocked_by_qa (clarification refs)."""
    screens = ctx["screens"]
    platform = str(ctx.get("platform") or "android")
    result: dict[str, Any] = {
        "case_id": case.case_id,
        "project_id": case.project_id,
        "rule": NAV_PATH_RULE_ID,
        "status": STATUS_COMPLETE,
        "missing": [],
        "warnings": [],
        "generic_steps": find_generic_steps(case.steps),
        "blocking_clarification_ids": [],
        "blocking_gaps": [],
        "entry_screen_id": ctx["entry"]["screen_id"],
        "entry_source": ctx["entry"]["source"],
        "target_screen_id": case.screen_id,
        "path_flow_ids": [],
        "path_screen_ids": [],
        "expected_path_steps": [],
        "correctable": False,
        "platform_applicability": None,
    }
    from app.services.portal_platform import evaluate_case_platform_applicability
    from app.services.test_case_canonical import resolve_screen_id_for_case

    from sqlalchemy.orm import object_session

    target = case.screen_id
    if target is None or target not in screens:
        db = object_session(case)
        if db is not None:
            resolved = resolve_screen_id_for_case(db, ctx["project_id"], case)
            if resolved is not None and resolved in screens:
                target = resolved
    screen_row = screens.get(target) if target in screens else None
    plat_eval = evaluate_case_platform_applicability(case, screen_row, platform=platform)
    result["platform_applicability"] = plat_eval
    if plat_eval["status"] == "not_applicable":
        result["status"] = STATUS_NOT_APPLICABLE
        return result
    if target is None or target not in screens:
        result["status"] = STATUS_BLOCKED
        result["blocking_gaps"].append({"gap": "target_screen", "key": f"nav-path:target-screen:{case.case_id}"})
        return result
    entry = ctx["entry"]["screen_id"]
    if entry is None:
        result["status"] = STATUS_BLOCKED
        if ctx["entry"]["clarification_id"]:
            result["blocking_clarification_ids"].append(ctx["entry"]["clarification_id"])
        result["blocking_gaps"].append({"gap": "launch_screen", "key": LAUNCH_SCREEN_QUESTION_KEY})
        candidates = _candidate_entry_screens(ctx)
        if candidates:
            reach = _reachable(ctx, candidates[0])
            if target not in reach:
                result["related_clarification_ids"] = _blocking_refs_for_gap(ctx, reach, target_screen_id=target)
        return result

    td = _loads(case.test_data, {})
    meta = td.get("metadata") if isinstance(td.get("metadata"), dict) else {}
    platform_waypoints = meta.get("required_navigation_screen_ids_by_platform")
    raw_waypoints = (
        platform_waypoints.get(platform)
        if isinstance(platform_waypoints, dict) and platform in platform_waypoints
        else meta.get("required_navigation_screen_ids")
    ) or []
    waypoints: list[int] = []
    if isinstance(raw_waypoints, list):
        try:
            waypoints = [int(value) for value in raw_waypoints]
        except (TypeError, ValueError):
            result["status"] = STATUS_BLOCKED
            result["blocking_gaps"].append({"gap": "invalid_required_navigation_waypoints", "key": f"nav-path:required-waypoints:{case.case_id}"})
            return result
    checkpoints = [entry] + [sid for sid in waypoints if sid != entry] + [target]
    path: list[dict[str, Any]] = []
    route_screen_ids = [entry]
    for next_sid in checkpoints[1:]:
        if next_sid not in screens:
            result["status"] = STATUS_BLOCKED
            result["blocking_gaps"].append({"gap": "missing_required_navigation_screen", "screen_id": next_sid, "key": f"nav-path:required-waypoint:{case.case_id}:{next_sid}"})
            return result
        segment = resolve_path_between(ctx, route_screen_ids[-1], next_sid)
        if segment is None:
            reach = _reachable(ctx, route_screen_ids[-1])
            result["status"] = STATUS_BLOCKED
            key = f"{UNREACHABLE_QUESTION_PREFIX}{next_sid}"
            dedicated = ctx["clarifs_by_key"].get(key)
            if dedicated is not None and dedicated.status != "dismissed":
                result["blocking_clarification_ids"].append(dedicated.id)
            result["related_clarification_ids"] = _blocking_refs_for_gap(ctx, reach, target_screen_id=next_sid)
            result["blocking_gaps"].append({
                "gap": "unreachable_required_navigation_screen" if next_sid != target else "unreachable_target",
                "key": key,
                "screen_id": next_sid,
                "reachable_screen_ids": reach,
                "has_existing_clarification": bool(result["blocking_clarification_ids"]),
            })
            return result
        path.extend(segment)
        route_screen_ids.extend(edge["to_screen_id"] for edge in segment)

    result["path_flow_ids"] = [e.get("id") for e in path]
    result["path_screen_ids"] = route_screen_ids
    for e in path:
        action = _edge_action(ctx, e)
        if action is None:
            refs = _blocking_refs_for_gap(ctx, [e["from_screen_id"]], edge=e)
            result["status"] = STATUS_BLOCKED
            result["blocking_clarification_ids"].extend(refs)
            result["blocking_gaps"].append(
                {
                    "gap": "edge_action",
                    "key": f"nav-path:edge-action:{e.get('id')}",
                    "flow_id": e.get("id"),
                    "from_screen_id": e["from_screen_id"],
                    "to_screen_id": e["to_screen_id"],
                    "has_existing_clarification": bool(refs),
                }
            )
        elif action["kind"] in ("tap", "input") and not action.get("figma_locator_found"):
            if action.get("manual_only") and action.get("trigger_name"):
                result["warnings"].append(
                    f"Manual-only Figma trigger '{action['trigger_name']}' on screen "
                    f"'{screens[e['from_screen_id']].name}' (locator missing in Figma — blocked for automation)"
                )
            else:
                result["missing"].append(
                    f"Figma locator '{action['locator_key']}' not found on screen "
                    f"'{screens[e['from_screen_id']].name}' for navigation action"
                )
    if result["status"] == STATUS_BLOCKED:
        result["blocking_clarification_ids"] = sorted(set(result["blocking_clarification_ids"]))
        return result

    expected = build_path_steps(ctx, path, target)
    result["expected_path_steps"] = expected
    for st in expected:
        if st["kind"] in {"verify_screen", "sync_target"} and not st["anchors"]:
            result["warnings"].append(f"No Figma anchor locator for screen '{st['screen_name']}'")

    # TC-SEQ-001 element-verification steps never count as navigation verification.
    lines = [ln for ln in _step_lines(case.steps) if not ln.startswith("[TC-SEQ-001]")]
    if not lines or not _CLEAN_STATE_RE.search(lines[0]):
        result["missing"].append("Step 1 must be clean-state app initialization")
    launch_idx = next((i for i, ln in enumerate(lines) if _LAUNCH_RE.search(ln)), None)
    if launch_idx is None:
        result["missing"].append("App launch step missing")
    cursor = launch_idx if launch_idx is not None else -1
    for st in expected[2:]:
        # Rule 3: Navigation only requires clean state, launch, and actionable transitions —
        # NEVER independent intermediate screen verification assertions!
        if st["kind"] in {"verify_screen", "sync_target", "auto"}:
            continue
        candidates = (
            [
                f"swipe {st.get('direction')}",
                f"swipe {str(st.get('direction') or '').lower()}",
                str(st.get("text") or "").split("swipe", 1)[-1].strip()[:40],
            ]
            if st.get("kind") == "swipe"
            else [
                str(c)
                for c in (
                    st.get("locator_key"),
                    st.get("matched_from_figma_trigger_name"),
                    st.get("trigger_name"),
                    st.get("device_content_desc"),
                )
                if c
            ]
        )
        tap_label = re.search(r"tap '([^']+)'", str(st.get("text") or ""), re.IGNORECASE)
        if tap_label:
            candidates.append(tap_label.group(1))
        idx = next(
            (
                i
                for i in range(cursor + 1, len(lines))
                if any(tok.lower() in lines[i].lower() for tok in candidates)
            ),
            None,
        )
        if idx is None:
            result["missing"].append(f"Navigation action '{st['text']}' missing or out of order")
        else:
            cursor = idx

    if meta.get("same_screen_on_error") and ctx["self_edges"].get(target):
        exp = (case.expected_result or "").lower()
        if RESOLUTION_SOURCE_KB_RULE.lower() not in exp and "no unintended navigation" not in exp:
            result["missing"].append(
                "Unsuccessful action must verify the error message and that the app stays on the source screen"
            )

    if result["generic_steps"]:
        result["missing"].append(f"{len(result['generic_steps'])} generic navigation step(s) present")
    if result["missing"]:
        result["status"] = STATUS_INCOMPLETE
        result["correctable"] = True
    return result


def resolve_screen_nav_path(
    ctx: dict[str, Any],
    screen_id: int | None,
    *,
    required_navigation_screen_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Launch-to-screen path for generation templates: ``resolved`` with steps, or ``blocked`` with QA refs."""
    probe_data = (
        _dumps({"metadata": {"required_navigation_screen_ids": required_navigation_screen_ids}})
        if required_navigation_screen_ids else None
    )
    probe = TestCase(
        project_id=ctx["project_id"], case_id="__nav_path_probe__", screen_id=screen_id,
        steps="", test_data=probe_data,
    )
    v = validate_case(ctx, probe)
    if v["status"] == STATUS_BLOCKED or not v["expected_path_steps"]:
        return {"status": "blocked", "steps": [], "blocking_clarification_ids": v["blocking_clarification_ids"]}
    return {"status": "resolved", "steps": v["expected_path_steps"], "blocking_clarification_ids": []}


# ---------------------------------------------------------------------------
# Correction
# ---------------------------------------------------------------------------


def _execution_lines(steps_text: str | None) -> list[str]:
    """Case's own actions: the 'Execution:' section (or all non-navigation lines if no sections)."""
    text = steps_text or ""
    m = re.search(r"^\s*Execution:\s*$", text, re.IGNORECASE | re.MULTILINE)
    body = text[m.end():] if m else text
    if not m and re.search(r"^\s*Navigation:\s*$", text, re.IGNORECASE | re.MULTILINE):
        return []
    return [
        ln
        for ln in _step_lines(body)
        if not _GENERIC_STEP_RE.match(ln) and not _CLEAN_STATE_RE.search(ln) and not re.match(r"^launch\b", ln, re.I)
    ]


def _numbered(items: list[str]) -> str:
    return "\n".join(f"{i}. {t}" for i, t in enumerate(items, start=1))


def correct_case(ctx: dict[str, Any], case: TestCase, validation: dict[str, Any], *, actor: str) -> dict[str, Any]:
    """Rewrite steps/expected to the full launch-to-target path + the case's own actions.

    Preserves case_id, 19-column fields and history; approved cases are logged in
    approval_change_log and reset to draft (re-approval required) because content changed.
    """
    path_steps = validation["expected_path_steps"]
    nav_lines = [s["text"] for s in path_steps]
    exe_lines = _execution_lines(case.steps)
    new_steps = "Navigation:\n" + _numbered(nav_lines)
    if exe_lines:
        new_steps += "\n\nExecution:\n" + _numbered(exe_lines)

    prev_expected = case.expected_result or ""
    marker = f"Navigation path ({NAV_PATH_RULE_ID}):"
    original_expected = prev_expected.split("\n\nTest results:\n", 1)[-1] if marker in prev_expected else prev_expected
    td = _loads(case.test_data, {})
    meta = dict(td.get("metadata") or {}) if isinstance(td.get("metadata"), dict) else {}
    test_results = original_expected.strip()
    target = ctx["screens"].get(case.screen_id)
    low = test_results.lower()
    if (
        meta.get("same_screen_on_error")
        and target is not None
        and ctx["self_edges"].get(target.id)
        and RESOLUTION_SOURCE_KB_RULE.lower() not in low
        and "no unintended navigation" not in low
    ):
        stay_note = (
            f"Destination remains on '{target.name}' (same as source screen); verify expected error message "
            f"and confirm no unintended navigation occurs [{RESOLUTION_SOURCE_KB_RULE}]."
        )
        test_results = f"{test_results}\n{stay_note}".strip()
    # Rule 3: Expected Results describe ONLY the test case objective, never intermediate NAV-PATH-001 steps.
    new_expected = test_results

    changed_fields = []
    if new_steps != (case.steps or ""):
        changed_fields.append("steps")
    if new_expected != prev_expected:
        changed_fields.append("expected_result")
    reapproval = False
    if changed_fields and (case.approval_status or "").lower() == "approved":
        log = list(meta.get("approval_change_log") or [])
        log.append(
            {
                "ts": _utcnow().isoformat(),
                "fields": changed_fields,
                "previous_steps": case.steps,
                "previous_expected_result": prev_expected,
                "previous_approved_by": case.approved_by,
                "previous_approved_at": case.approved_at.isoformat() if case.approved_at else None,
                "source": f"{RESOLUTION_SOURCE_KB_RULE} ({NAV_PATH_RULE_ID})",
                "kb_rule_key": NAV_PATH_RULE_KEY,
                "approval_preserved": False,
                "requires_reapproval": True,
                "actor": actor,
            }
        )
        meta["approval_change_log"] = log
        meta["requires_reapproval"] = True
        case.approval_status = "draft"
        case.approved_at = None
        reapproval = True
    td["navigation_path"] = path_steps
    meta.update(
        {
            "nav_path_rule": NAV_PATH_RULE_ID,
            "nav_path_kb_key": NAV_PATH_RULE_KEY,
            "nav_path_corrected_at": _utcnow().isoformat(),
        }
    )
    td["metadata"] = meta
    case.steps = new_steps
    case.expected_result = new_expected
    case.test_data = _dumps(td)
    return {"changed_fields": changed_fields, "requires_reapproval": reapproval}


def _record_status(case: TestCase, validation: dict[str, Any]) -> bool:
    td = _loads(case.test_data, {})
    meta = dict(td.get("metadata") or {}) if isinstance(td.get("metadata"), dict) else {}
    new = {
        "nav_path_rule": NAV_PATH_RULE_ID,
        "nav_path_status": validation["status"],
        "nav_path_missing": validation["missing"],
        "nav_path_blocking_clarification_ids": validation["blocking_clarification_ids"],
    }
    changed = not all(meta.get(k) == v for k, v in new.items())
    meta.update(new)
    # Drop stale launch-path clarif flags once evidence-mode NAV resolves the case.
    if validation["status"] == STATUS_COMPLETE:
        if td.get("clarification_required"):
            td["clarification_required"] = None
            meta["clarification_required"] = False
            changed = True
        if validation.get("expected_path_steps") is not None:
            td["navigation_path"] = validation["expected_path_steps"]
            changed = True
    if not changed:
        return False
    td["metadata"] = meta
    case.test_data = _dumps(td)
    return True


def action_options(ctx: dict[str, Any], source_screen_ids: list[int], limit: int = 80) -> list[dict[str, Any]]:
    """Contextually relevant supported actions only (never suggest swiping on Splash without evidence)."""
    screens = ctx["screens"]
    out: list[dict[str, Any]] = []
    for sid in source_screen_ids:
        if sid not in screens:
            continue
        name = screens[sid].name or screens[sid].screen_code
        low_name = name.lower()
        edges = ctx["adj"].get(sid, [])
        has_auto_timeout = any(
            str(((e.get("payload") or {}).get("trigger") or {}).get("type") or "").upper() == "AFTER_TIMEOUT"
            for e in edges
        )
        has_swipe_evidence = any(
            str(((e.get("payload") or {}).get("trigger") or {}).get("type") or "").upper() in _SWIPE_TRIGGER_TYPES
            for e in edges
        )
        is_splash = "splash" in low_name or has_auto_timeout

        if has_auto_timeout:
            out.append({"label": f"From '{name}': automatic transition (after timeout)", "value": f"{sid}|auto_timeout",
                        "from_screen_id": sid, "trigger_type": "AFTER_TIMEOUT"})

        seen_labels: set[str] = set()
        for loc_key in sorted(k for k in ctx["locators_by_screen"].get(sid, {}) if str(k).startswith("tid:")):
            out.append({"label": f"From '{name}': tap {loc_key}", "value": f"{sid}|{loc_key}",
                        "from_screen_id": sid, "trigger_locator": loc_key})
            seen_labels.add(loc_key.lower())

        # Include named Figma prototype click triggers on this screen when locators are absent
        for e in edges:
            trig = (e.get("payload") or {}).get("trigger") or {}
            if str(trig.get("type") or "").upper() in {"ON_CLICK", "ON_TAP", "TAP"}:
                lbl = _clean_prototype_trigger_label(trig.get("name") or trig.get("label"))
                if lbl and lbl.lower() not in seen_labels:
                    seen_labels.add(lbl.lower())
                    out.append({"label": f"From '{name}': tap '{lbl}'", "value": f"{sid}|trigger:{lbl}",
                                "from_screen_id": sid, "trigger_name": lbl})

        # Never suggest swiping on Splash unless source evidence explicitly supports swiping.
        if not is_splash or has_swipe_evidence:
            for d in SWIPE_DIRECTIONS:
                out.append({"label": f"From '{name}': swipe {d}", "value": f"{sid}|swipe_{d}",
                            "from_screen_id": sid, "swipe_direction": d})
    return out[:limit]


def ensure_gap_clarifications(db: Session, ctx: dict[str, Any], v: dict[str, Any], case: TestCase) -> list[int]:
    """Give every blocking gap of a blocked case a dedicated QA question (flushes; caller commits)."""
    from app.services.qa_clarification_eligibility import clarification_eligible_for_gap

    created: list[int] = []
    plat = str(ctx.get("platform") or "android")
    for gap in v["blocking_gaps"]:
        if gap.get("has_existing_clarification"):
            continue
        eligible, _reason = clarification_eligible_for_gap(db, ctx, gap, case, platform=plat)
        if not eligible:
            continue
        if gap["gap"] in ("launch_screen", "target_screen", "unreachable_target") or not v["blocking_clarification_ids"]:
            existed = gap["key"] in ctx["clarifs_by_key"]
            row = _ensure_gap_clarification(db, ctx, gap, case)
            if row is not None:
                if not existed:
                    created.append(row.id)
                if row.id not in v["blocking_clarification_ids"]:
                    v["blocking_clarification_ids"].append(row.id)
    v["blocking_clarification_ids"] = sorted(set(v["blocking_clarification_ids"]))
    return created


def _ensure_gap_clarification(
    db: Session, ctx: dict[str, Any], gap: dict[str, Any], case: TestCase | None
) -> QAClarification | None:
    key = gap["key"]
    existing = ctx["clarifs_by_key"].get(key)
    if existing is not None:
        if case is None:
            return existing
        impacted = _loads(existing.impacted_json, {})
        cids = sorted(set(impacted.get("case_ids") or []) | {case.case_id})
        if cids != impacted.get("case_ids"):
            impacted["case_ids"] = cids
            existing.impacted_json = _dumps(impacted)
        return existing
    screens = ctx["screens"]
    kind = gap["gap"]
    mode = ctx.get("evidence_mode") or EVIDENCE_MODE_DESIGN
    options: list[dict[str, Any]] = []
    evidence: dict[str, Any] = {
        "rule": NAV_PATH_RULE_ID,
        "kb_rule_key": NAV_PATH_RULE_KEY,
        "evidence_mode": mode,
    }
    screen_id = None
    if kind == "launch_screen":
        cands = _candidate_entry_screens(ctx)
        options = [
            {"label": screens[s].name, "value": str(s), "screen_id": s, "screen_code": screens[s].screen_code}
            for s in cands
        ]
        evidence["candidate_screen_ids"] = cands
        if mode == EVIDENCE_MODE_SOURCE:
            evidence["note"] = (
                "Source-only project: no Figma flowStartingPoints; candidates come from source navigation graph."
            )
            question = (
                "Which screen is displayed first after a clean app launch (after local initialization)? "
                "No design prototype start node is available for this source-based project."
            )
        else:
            evidence["note"] = (
                "Figma export has no flowStartingPoints/prototypeStartNodeID; candidates are not approvals."
            )
            question = (
                "Which screen is displayed first after a clean app launch (Splash/first screen)? "
                "Figma does not declare a prototype flow starting point."
            )
        reason = f"{NAV_PATH_RULE_ID}: every case must start from the confirmed launch screen."
    elif kind == "edge_action":
        screen_id = gap["from_screen_id"]
        evidence.update({"nav_path_flow_id": gap["flow_id"], "to_screen_id": gap["to_screen_id"]})
        options = action_options(ctx, [screen_id])
        action_hint = (
            "approved locator tap, source trigger, or swipe direction"
            if mode != EVIDENCE_MODE_DESIGN
            else "Figma locator tap or swipe direction"
        )
        question = (
            f"On '{screens[gap['from_screen_id']].name}', what exact action ({action_hint}) "
            f"navigates to '{screens[gap['to_screen_id']].name}'?"
        )
        reason = (
            f"{NAV_PATH_RULE_ID}: navigation edge has no confirmed trigger locator or documented gesture."
        )
    elif kind == "unreachable_target":
        screen_id = int(key.rsplit(":", 1)[-1])
        reach = [s for s in (gap.get("reachable_screen_ids") or []) if s != screen_id]
        evidence["reachable_screen_ids"] = reach
        options = action_options(ctx, reach)
        action_word = "confirmed navigation action" if mode != EVIDENCE_MODE_DESIGN else "Figma action"
        question = (
            f"How is '{screens[screen_id].name}' reached from app launch? Pick the screen it is opened from and the "
            f"{action_word} (add any required test data, e.g. 'with invalid credentials', in the answer)."
        )
        reason = f"{NAV_PATH_RULE_ID}: no confirmed navigation path reaches this screen from launch."
    else:
        if case is None:
            return None
        if mode == EVIDENCE_MODE_SOURCE:
            question = f"Which source-derived screen does test case '{case.case_id}' target?"
            reason = f"{NAV_PATH_RULE_ID}: test case has no source screen mapping."
        elif mode == EVIDENCE_MODE_HYBRID:
            question = f"Which project screen (design or source-derived) does test case '{case.case_id}' target?"
            reason = f"{NAV_PATH_RULE_ID}: test case has no screen mapping."
        else:
            question = f"Which Figma screen does test case '{case.case_id}' target?"
            reason = f"{NAV_PATH_RULE_ID}: test case has no Figma screen mapping."
    row = QAClarification(
        project_id=ctx["project_id"],
        question_key=key,
        module=screens[screen_id].name if screen_id in screens else None,
        screen_id=screen_id,
        category="navigation",
        question=question,
        reason=reason,
        evidence_json=_dumps(evidence),
        options_json=_dumps(options),
        priority="high",
        status="open",
        impacted_json=_dumps({"nav_flow_ids": [], "case_ids": [case.case_id] if case else [], "script_ids": []}),
        history_json=_dumps(
            [{"ts": _utcnow().isoformat(), "action": "created", "actor": "system", "detail": f"{NAV_PATH_RULE_ID} audit"}]
        ),
    )
    db.add(row)
    db.flush()
    ctx["clarifs_by_key"][key] = row
    return row


def ensure_launch_screen_clarification(db: Session, ctx: dict[str, Any]) -> QAClarification | None:
    """Make sure an unresolved launch screen always has a QA question to answer (flushes, caller commits)."""
    entry = ctx["entry"]
    if entry["screen_id"] is not None:
        return None
    existing = ctx["clarifs_by_key"].get(LAUNCH_SCREEN_QUESTION_KEY)
    if existing is not None and existing.status == "dismissed":
        return None
    row = _ensure_gap_clarification(db, ctx, {"gap": "launch_screen", "key": LAUNCH_SCREEN_QUESTION_KEY}, None)
    if row is not None and entry.get("clarification_id") is None:
        entry["clarification_id"] = row.id
    return row


def map_source_checklist_case_screens(db: Session, project_id: int) -> dict[str, Any]:
    """Fill missing TestCase.screen_id from source screen codes using case id/title evidence only."""
    mode = detect_project_evidence_mode(db, project_id)
    if mode == EVIDENCE_MODE_DESIGN:
        return {"mapped": 0, "skipped_mode": mode}
    by_code = {
        (s.screen_code or "").lower(): s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id, Screen.removed_at.is_(None))).all()
        if s.screen_code
    }
    # Deterministic keyword → source screen_code (sheets vs primary screens distinguished).
    rules: list[tuple[re.Pattern[str], str]] = [
        (re.compile(r"purchase|buy\s+seed|buy\s+8h|confirm\s+purchase", re.I), "purchase_review"),
        (re.compile(r"transfer\s+review|review\s+transfer", re.I), "transfer_review"),
        (re.compile(r"sell|listing\s+creation|oversell|hours\s+at\s+\$|publish|enter\s+\d|0\.01|15\.5|invalid\s+entry|very\s+large\s+number", re.I), "sell"),
        (re.compile(r"send\s+(\$|\d)|donate|wallet|payments|money/pto|pto\s+input", re.I), "wallet"),
        (re.compile(r"cancel\s+preview|marketplace|browse|search|filter|my\s+listings|anonymous\s+listing", re.I), "marketplace"),
        (re.compile(r"activity|receipt", re.I), "activity"),
        (re.compile(r"settings|more\s+tab|reset|profile|appearance|light/dark|employee", re.I), "settings"),
        (re.compile(r"status|alert|error\s+feedback", re.I), "global_status"),
        (re.compile(r"launch|home|dashboard|install|appium\s+inspector|compare\s+(ui|screens)|rotation|accessibility|font\s+scal", re.I), "dashboard"),
    ]
    navigation = by_code.get("navigation")
    mapped = 0
    restored_chrome = 0
    modules_fixed = 0
    details: list[dict[str, str]] = []
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    screens_by_id = {
        s.id: s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
    }
    for tc in cases:
        blob = f"{tc.case_id} {tc.title or ''} {tc.scenario or ''} {tc.steps or ''}"
        # Only Navigation chrome UI / transition cases — not marketplace cases that mention a tab id.
        title = tc.title or ""
        td_raw = tc.test_data or ""
        if navigation is not None and (
            re.search(r"Verify consolidated UI elements on Navigation\b", title, re.I)
            or re.search(r"Navigate to Navigation from app launch", title, re.I)
            or (
                re.search(r"[\"']category[\"']\s*:\s*[\"']ui[\"']", td_raw, re.I)
                and re.search(r"expected_screens[^\]]*\"navigation\"", td_raw, re.I)
                and re.search(r"navigation_main_tab_", td_raw, re.I)
                and not re.search(
                    r"expected_screens[^\]]*\"(?:marketplace|dashboard|sell|wallet|settings|activity)\"",
                    td_raw,
                    re.I,
                )
            )
        ):
            if tc.screen_id != navigation.id:
                tc.screen_id = navigation.id
                restored_chrome += 1
                reason = (
                    "restore_chrome_transition"
                    if re.search(r"Navigate to Navigation", title, re.I)
                    else "restore_chrome_tabs"
                )
                details.append({"case_id": tc.case_id, "screen_code": "navigation", "reason": reason})
        elif tc.screen_id is None:
            target_code = None
            for rx, code in rules:
                if rx.search(blob):
                    target_code = code
                    break
            if target_code:
                sc = by_code.get(target_code)
                if sc is not None:
                    tc.screen_id = sc.id
                    mapped += 1
                    details.append({"case_id": tc.case_id, "screen_code": target_code})
        # Fill unclassified modules from the mapped screen / LEAVLY default.
        if (tc.module or "").strip() in {"", "Unclassified"}:
            sc = screens_by_id.get(tc.screen_id) if tc.screen_id else None
            tc.module = (sc.module_name or sc.name or sc.screen_code or "LEAVLY") if sc else "LEAVLY"
            modules_fixed += 1
            details.append({"case_id": tc.case_id, "module": tc.module, "reason": "module_from_screen"})
    if mapped or restored_chrome or modules_fixed:
        db.flush()
    return {
        "mapped": mapped,
        "restored_chrome": restored_chrome,
        "modules_fixed": modules_fixed,
        "evidence_mode": mode,
        "details": details,
    }


def apply_nav_path_rule(
    db: Session,
    project_id: int,
    *,
    case_ids: list[str] | None = None,
    platform: str = "android",
    correct: bool = True,
    create_clarifications: bool = True,
    regenerate_scripts: bool = True,
    actor: str = "system",
) -> dict[str, Any]:
    """Audit (and optionally correct) all cases of ONE project against NAV-PATH-001."""
    ensure_nav_path_kb_rule(db, commit=False)
    source_map = map_source_checklist_case_screens(db, project_id) if correct else {"mapped": 0}
    ctx = build_nav_path_context(db, project_id, platform=platform)
    stmt = select(TestCase).where(TestCase.project_id == project_id)
    if case_ids:
        stmt = stmt.where(TestCase.case_id.in_(case_ids))
    cases = list(db.scalars(stmt.order_by(TestCase.id)).all())

    counts = {STATUS_COMPLETE: 0, STATUS_INCOMPLETE: 0, STATUS_BLOCKED: 0}
    before = {STATUS_COMPLETE: 0, STATUS_INCOMPLETE: 0, STATUS_BLOCKED: 0}
    corrected: list[str] = []
    reapproval: list[str] = []
    blocked_items: list[dict[str, Any]] = []
    still_incomplete: list[dict[str, Any]] = []
    created_clarifications: list[int] = []

    from app.services.portal_platform import apply_platform_status_columns
    from app.services.qa_clarification_eligibility import (
        reconcile_internal_mapping_clarifications,
        reconcile_orphan_case_clarifications,
    )
    from app.services.test_case_canonical import reconcile_case_canonical_mapping

    # Reconcile after source screen mapping + evidence-mode launch resolution.
    reconcile_internal_mapping_clarifications(db, project_id)
    reconcile_orphan_case_clarifications(db, project_id)
    ctx = build_nav_path_context(db, project_id, platform=platform)  # refresh after reconcile

    for tc in cases:
        if correct:
            reconcile_case_canonical_mapping(db, project_id, tc, platform=platform, persist=True)
        v = validate_case(ctx, tc)
        before[v["status"]] = before.get(v["status"], 0) + 1
        if v["status"] == STATUS_NOT_APPLICABLE:
            counts[STATUS_NOT_APPLICABLE] = counts.get(STATUS_NOT_APPLICABLE, 0) + 1
            if correct:
                _record_status(tc, v)
                apply_platform_status_columns(tc, platform, v.get("platform_applicability") or {})
            continue
        if v["status"] == STATUS_INCOMPLETE and correct and v["correctable"]:
            info = correct_case(ctx, tc, v, actor=actor)
            if info["changed_fields"]:
                corrected.append(tc.case_id)
            if info["requires_reapproval"]:
                reapproval.append(tc.case_id)
            v = validate_case(ctx, tc)
        if v["status"] == STATUS_BLOCKED and create_clarifications:
            created_clarifications.extend(ensure_gap_clarifications(db, ctx, v, tc))
        if correct:
            _record_status(tc, v)
        counts[v["status"]] = counts.get(v["status"], 0) + 1
        if v["status"] == STATUS_BLOCKED:
            blocked_items.append(
                {
                    "case_id": tc.case_id,
                    "blocking_clarification_ids": v["blocking_clarification_ids"],
                    "related_clarification_ids": v.get("related_clarification_ids", []),
                    "gaps": [g["gap"] for g in v["blocking_gaps"]],
                }
            )
        elif v["status"] == STATUS_INCOMPLETE:
            still_incomplete.append({"case_id": tc.case_id, "missing": v["missing"]})

    if correct:
        # Auto-resolve open nav-path:edge-action:* clarifications when source evidence now resolves the edge.
        edges_by_id = {e["id"]: e for elist in ctx["adj"].values() for e in elist if e.get("id") is not None}
        for qkey, qrow in list(ctx["clarifs_by_key"].items()):
            if not qkey.startswith(EDGE_ACTION_QUESTION_PREFIX) or qrow.status not in {"open", "answered"}:
                continue
            try:
                fid = int(qkey[len(EDGE_ACTION_QUESTION_PREFIX) :])
            except ValueError:
                continue
            edge = edges_by_id.get(fid)
            if not edge:
                continue
            act = _edge_action(ctx, edge)
            if not act:
                continue
            if act.get("kind") == "swipe":
                ans_text = f"Swipe {act.get('direction')} ({act.get('trigger_name') or 'navigation gesture'})"
            elif act.get("kind") == "auto":
                if edge.get("evidence") == "approved_dfd":
                    ans_text = "Automatic transition (Approved DFD)"
                elif str(edge.get("evidence") or "").startswith("source"):
                    ans_text = "Automatic transition (source-code launch/init)"
                else:
                    ans_text = "Automatic transition (Figma after-timeout)"
            elif act.get("kind") == "input":
                ans_text = f"Input / state action '{act.get('trigger_name') or 'form action'}' (Approved DFD)"
            else:
                ans_text = f"Tap '{act.get('locator_key') or act.get('trigger_name')}'"
            if edge.get("evidence") == "approved_dfd":
                src_label = "Approved DFD"
            elif str(edge.get("evidence") or "").startswith("source"):
                src_label = "Source Code"
            else:
                src_label = "Figma"
            meta = _loads(qrow.answer_meta_json, {})
            meta.update(
                {
                    "resolution_source": src_label,
                    "auto_resolved_from_source": True,
                    "resolved_action": act,
                }
            )
            qrow.answer = ans_text
            qrow.answer_meta_json = _dumps(meta)
            qrow.status = "approved"
            qrow.approved_by = actor
            qrow.approved_at = _utcnow()
            hist = _loads(qrow.history_json, [])
            hist.append(
                {
                    "ts": _utcnow().isoformat(),
                    "action": "auto_resolved_nav_evidence",
                    "actor": actor,
                    "detail": f"Resolved from {src_label} evidence: {ans_text}",
                }
            )
            qrow.history_json = _dumps(hist)
        db.commit()

    regenerated: list[dict[str, Any]] = []
    if correct and regenerate_scripts and corrected:
        from app.services.script_generator import generate_script_for_case
        from app.services.script_readiness import compute_script_readiness

        scripted = {
            s.case_id
            for s in db.scalars(
                select(GeneratedScript).where(
                    GeneratedScript.project_id == project_id, GeneratedScript.platform == platform
                )
            ).all()
        }
        for tc in cases:
            if tc.case_id in corrected and tc.case_id in scripted:
                gen = generate_script_for_case(db, tc, platform=platform)
                regenerated.append(
                    {
                        "case_id": tc.case_id,
                        "script_id": gen.id,
                        "syntax_valid": gen.syntax_valid,
                        "readiness": compute_script_readiness(db, gen).value,
                    }
                )

    if correct:
        from app.services.dashboard_cache import invalidate_dashboard_cache

        invalidate_dashboard_cache(project_id)

    question_refs: dict[int, int] = {}
    for b in blocked_items:
        for cid in b["blocking_clarification_ids"]:
            question_refs[cid] = question_refs.get(cid, 0) + 1
    clarifs_by_id = {q.id: q for q in ctx["clarifs_by_key"].values()}
    top_questions = [
        {
            "clarification_id": cid,
            "ref": _qa_ref(cid),
            "question": clarifs_by_id[cid].question if cid in clarifs_by_id else None,
            "blocked_case_count": n,
        }
        for cid, n in sorted(question_refs.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    return {
        "project_id": project_id,
        "rule": NAV_PATH_RULE_ID,
        "kb_rule_key": NAV_PATH_RULE_KEY,
        "error_nav_kb_rule_key": PERMANENT_NAV_ERROR_RULE_KEY,
        "evidence_mode": ctx.get("evidence_mode"),
        "source_screen_mapping": source_map,
        "entry": ctx["entry"],
        "total_cases": len(cases),
        "before": before,
        "after": counts,
        "corrected_case_ids": corrected,
        "requires_reapproval_case_ids": reapproval,
        "still_incomplete": still_incomplete,
        "blocked": blocked_items,
        "created_clarification_ids": created_clarifications,
        "top_blocking_questions": top_questions,
        "regenerated_scripts": regenerated,
        "dry_run": not correct,
    }


def audit_nav_paths(db: Session, project_id: int, *, platform: str = "android") -> dict[str, Any]:
    """Read-only audit (no writes, no clarification creation)."""
    return apply_nav_path_rule(
        db,
        project_id,
        platform=platform,
        correct=False,
        create_clarifications=False,
        regenerate_scripts=False,
    )


def blocked_reasons(ctx: dict[str, Any], v: dict[str, Any]) -> list[str]:
    """Specific, actionable NAV-PATH-001 reasons (with QA refs) for a blocked validation result."""
    screens = ctx["screens"]
    refs = ", ".join(_qa_ref(c) for c in v["blocking_clarification_ids"])

    def _name(sid: Any) -> str:
        s = screens.get(sid)
        return (s.name or s.screen_code) if s else f"screen {sid}"

    out: list[str] = []
    for g in v["blocking_gaps"]:
        kind = g["gap"]
        if kind == "launch_screen":
            out.append(f"Launch screen not confirmed — answer and approve {refs or 'the launch-screen question'} on the QA Clarifications page")
        elif kind == "unreachable_target":
            q = ctx["clarifs_by_key"].get(g["key"])
            entry = ctx["entry"]["screen_id"]
            msg = f"'{_name(v['target_screen_id'])}' is not reachable from the launch screen '{_name(entry)}'"
            if q is not None and q.status == "approved":
                msg += f" — {_qa_ref(q.id)} is approved but did not add a usable navigation edge; reopen it and describe the source screen, user action, and destination"
            elif q is not None:
                msg += f" — answer and approve {_qa_ref(q.id)} (how this screen is reached)"
            else:
                msg += " — a QA question on how this screen is reached is required"
            related = [c for c in v.get("related_clarification_ids") or [] if q is None or c != q.id]
            if related:
                msg += f"; related open questions: {', '.join(_qa_ref(c) for c in related[:6])}"
            out.append(msg)
        elif kind == "edge_action":
            out.append(
                f"Navigation step '{_name(g.get('from_screen_id'))}' → '{_name(g.get('to_screen_id'))}' has no Figma action"
                + (f" — answer and approve {refs}" if refs else "")
            )
        elif kind == "target_screen":
            out.append("Test case has no Figma target screen" + (f" — answer and approve {refs}" if refs else ""))
        else:
            out.append(f"Navigation path blocked ({kind.replace('_', ' ')})" + (f": {refs}" if refs else ""))
    return out


def validate_case_by_id(
    db: Session,
    project_id: int,
    case_id: str,
    *,
    platform: str = "android",
    ctx: dict[str, Any] | None = None,
    case: TestCase | None = None,
) -> dict[str, Any] | None:
    tc = case or db.scalar(select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == case_id))
    if tc is None:
        return None
    resolved_ctx = ctx if ctx is not None else build_nav_path_context(db, project_id, platform=platform)
    return validate_case(resolved_ctx, tc)


def nav_path_status_for_case(
    db: Session,
    project_id: int,
    case_id: str,
    *,
    platform: str = "android",
    ctx: dict[str, Any] | None = None,
    case: TestCase | None = None,
) -> dict[str, Any]:
    """Gate helper: status + human-readable reasons (used by script generation/readiness/execution)."""
    v = validate_case_by_id(db, project_id, case_id, platform=platform, ctx=ctx, case=case)
    if v is None:
        return {"status": STATUS_BLOCKED, "reasons": [f"Test case {case_id} not found"], "validation": None}
    reasons = list(v["missing"])
    if v["status"] == STATUS_NOT_APPLICABLE:
        return {"status": STATUS_NOT_APPLICABLE, "reasons": [], "validation": v}
    if v["status"] == STATUS_BLOCKED:
        refs = ", ".join(_qa_ref(c) for c in v["blocking_clarification_ids"]) or "QA clarification required"
        gaps = ", ".join(g["gap"] for g in v["blocking_gaps"])
        reasons.insert(0, f"Navigation path blocked by QA ({gaps}): {refs}")
    return {"status": v["status"], "reasons": reasons, "validation": v}

# ---------------------------------------------------------------------------
# Approval-preserving NAV-PATH text refresh (Phase 3 accuracy fix)
# ---------------------------------------------------------------------------

_VERIFY_DEST_RE = re.compile(r"Wait for and verify '([^']+)' is displayed", re.IGNORECASE)
_SYNC_TARGET_RE = re.compile(r"Synchronize on target screen '([^']+)'", re.IGNORECASE)


def _destinations_in_navigation(steps_text: str | None) -> list[str]:
    """Ordered destination screens verified in the Navigation section of a case."""
    text = steps_text or ""
    m = re.search(r"^\s*Execution:\s*$", text, re.IGNORECASE | re.MULTILINE)
    nav = text[: m.start()] if m else text
    dests: list[str] = []
    for line in nav.splitlines():
        mv = _VERIFY_DEST_RE.search(line)
        if mv:
            dests.append(mv.group(1))
            continue
        ms = _SYNC_TARGET_RE.search(line)
        if ms:
            dests.append(ms.group(1))
    return dests


def _path_destination_screens(expected_path_steps: list[dict[str, Any]] | None) -> list[str]:
    return [
        str(s.get("screen_name") or "").strip()
        for s in (expected_path_steps or [])
        if s.get("kind") in {"verify_screen", "sync_target"} and s.get("screen_name")
    ]


def refresh_approved_nav_text(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    actor: str = "system",
    case_ids: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Re-render stale NAV-PATH-001 navigation text from the current Figma/approved-DFD resolution.

    Only the Navigation section and NAV-PATH expected results change; the case's own Execution
    actions, case IDs and test data are preserved. Approved cases keep their approval when the
    ordered destination screens are unchanged (a text correction, not a change of intent); the
    change is recorded in ``approval_change_log`` with ``approval_preserved=True``. Cases whose
    destinations would change are left untouched and reported for QA review.
    """
    ensure_nav_path_kb_rule(db, commit=False)
    ctx = build_nav_path_context(db, project_id, platform=platform)
    stmt = select(TestCase).where(TestCase.project_id == project_id)
    if case_ids:
        stmt = stmt.where(TestCase.case_id.in_(case_ids))
    cases = list(db.scalars(stmt.order_by(TestCase.id)).all())

    refreshed: list[str] = []
    approval_kept: list[str] = []
    destination_changed: list[str] = []
    unchanged = 0
    blocked: list[str] = []
    for tc in cases:
        if (tc.approval_status or "").lower() == "rejected" or tc.screen_id is None:
            continue
        v = validate_case(ctx, tc)
        if v["status"] == STATUS_BLOCKED or not v.get("expected_path_steps"):
            blocked.append(tc.case_id)
            continue
        new_nav = "Navigation:\n" + _numbered([s["text"] for s in v["expected_path_steps"]])
        old_nav = (tc.steps or "")
        old_nav_section = re.split(r"^\s*Execution:\s*$", old_nav, maxsplit=1, flags=re.IGNORECASE | re.MULTILINE)[0].strip()
        if old_nav_section == new_nav.strip():
            unchanged += 1
            continue
        old_dest = _destinations_in_navigation(old_nav)
        new_dest = _path_destination_screens(v["expected_path_steps"])
        was_approved = (tc.approval_status or "").lower() == "approved"
        target_name = (ctx["screens"].get(tc.screen_id).name if ctx["screens"].get(tc.screen_id) else "") or ""
        # A stale "BLOCKED — pending QA clarification" placeholder (no destinations) may be replaced only when the
        # resolved path ends on the case's own target screen; any other destination change needs QA review.
        placeholder_resolved = (not old_dest) and bool(new_dest) and new_dest[-1].strip() == target_name.strip()
        if was_approved and old_dest and [d.strip() for d in old_dest] != [d.strip() for d in new_dest]:
            same_target = (
                bool(new_dest)
                and bool(old_dest)
                and new_dest[-1].strip() == old_dest[-1].strip()
            )
            if not same_target:
                destination_changed.append(tc.case_id)
                continue
        final_matches_target = (
            bool(new_dest)
            and target_name.strip()
            and new_dest[-1].strip() == target_name.strip()
        )
        if was_approved and not old_dest and not placeholder_resolved and not final_matches_target:
            destination_changed.append(tc.case_id)
            continue
        if dry_run:
            refreshed.append(tc.case_id)
            continue
        prev_approved_at = tc.approved_at
        info = correct_case(ctx, tc, v, actor=actor)
        if info["changed_fields"]:
            refreshed.append(tc.case_id)
        if was_approved:
            tc.approval_status = "approved"
            tc.approved_at = prev_approved_at
            td = _loads(tc.test_data, {})
            meta = dict(td.get("metadata") or {}) if isinstance(td.get("metadata"), dict) else {}
            log = list(meta.get("approval_change_log") or [])
            if log:
                log[-1]["approval_preserved"] = True
                log[-1]["requires_reapproval"] = False
                log[-1]["reason"] = (
                    "Navigation text re-rendered from current Figma/approved-DFD resolution; "
                    "destination screens and case-specific Execution actions unchanged."
                )
            meta["approval_change_log"] = log
            meta["requires_reapproval"] = False
            td["metadata"] = meta
            tc.test_data = _dumps(td)
            approval_kept.append(tc.case_id)
    if not dry_run:
        db.commit()
    return {
        "project_id": project_id,
        "dry_run": dry_run,
        "examined": len(cases),
        "unchanged": unchanged,
        "refreshed": refreshed,
        "approval_preserved": approval_kept,
        "destination_changed_needs_qa": destination_changed,
        "blocked": blocked,
    }
