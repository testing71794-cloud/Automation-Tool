"""Deterministic Master Spec coverage inventory (screens, nav, elements, requirements)."""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Element, Locator, NavFlow, RequirementMapping, Screen, TestCase
from app.services.nav_flows import action_label_from_steps_json

_DECORATIVE = frozenset(
    {"icon", "image", "container", "page_indicator", "vector", "rectangle", "ellipse", "line", "other", "frame", "group", "shape"}
)
_ACTIONABLE_TYPES = frozenset(
    {
        "button",
        "input",
        "control",
        "toggle",
        "checkbox",
        "link",
        "tab",
        "dropdown",
        "list_item",
        "gesture_region",
        "navigation",
        "modal",
        "text",
        "label",
        "heading",
        "validation",
        "component",
    }
)


def _loads(raw: str | None) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _norm_title(title: str | None) -> str:
    return re.sub(r"\s+", " ", (title or "").strip().lower())


def _screen_prefix(screen: Screen) -> str:
    code = (screen.screen_code or "").strip().upper()
    return code.split("_", 1)[0] if code else ""


def _is_decorative(el: Element) -> bool:
    from app.services.figma_locator_sync import extract_exact_figma_locator
    if extract_exact_figma_locator(el):
        return False
    et = (el.type or "").strip().lower()
    return et in _DECORATIVE


def _is_actionable(el: Element) -> bool:
    if _is_decorative(el):
        return False
    et = (el.type or "").strip().lower()
    if et in _ACTIONABLE_TYPES:
        return True
    return bool((el.name or el.element_key or "").strip())


def _hardware_blocked_hint(screen: Screen, elements: list[Element]) -> str | None:
    """Hardware gate only when the SCREEN itself is a hardware step (name/code), never from copy.

    Onboarding slides mention "printer" in marketing text (e.g. ON_06B); that is not a hardware dependency.
    """
    del elements  # element copy is not evidence of a hardware-only screen
    blob = f"{screen.name or ''} | {screen.screen_code or ''}"
    if re.search(r"\b(printer\s+setup|pair(?:ing)?\s+(?:a\s+)?printer|firmware|bluetooth\s*pair)\b", blob, re.IGNORECASE):
        return "Hardware-dependent screen; navigation may be blocked without device fixture."
    return None


def _flatten_nav_steps(steps_payload: Any, *, max_items: int = 24) -> list[str]:
    out: list[str] = []

    def add(item: Any) -> None:
        if len(out) >= max_items or item is None:
            return
        if isinstance(item, str):
            t = item.strip()
            if t:
                out.append(t)
        elif isinstance(item, list):
            for child in item:
                add(child)
        elif isinstance(item, dict):
            for key in ("order", "path", "steps", "success", "valid", "home_tabs"):
                if key in item:
                    add(item[key])
            for key, value in item.items():
                if key in {"order", "path", "steps", "success", "valid", "home_tabs", "case_ids"}:
                    continue
                if isinstance(value, str) and value.strip() and key in {"action", "entry", "tile", "dismiss_label", "hook", "screen"}:
                    out.append(f"{key}: {value.strip()}")

    add(steps_payload)
    seen: set[str] = set()
    unique: list[str] = []
    for line in out:
        k = line.lower()
        if k not in seen:
            seen.add(k)
            unique.append(line)
    return unique

CATEGORIES = (
    "ui",
    "navigation",
    "functional",
    "positive",
    "negative",
    "boundary",
    "edge",
    "error_handling",
    "state_transition",
    "alternate_path",
    "interruption",
    "permission",
    "platform",
    "additional",
    # Evidence-backed functional scenario families (TC-GEN-UNIV-003).
    "business_logic",
    "state_based",
    "multi_step",
    "recovery",
    "lifecycle",
    "session_persistence",
    "data_persistence",
    "network",
    "integration",
    "compatibility",
    "hardware",
)

_FUNCTIONAL_TYPES = frozenset(
    {"button", "checkbox", "dropdown", "gesture_region", "input", "link", "list_item", "tab", "toggle", "control", "component"}
)
# Functional coverage denominator: interactive controls only (copy/labels/headings are UI-verified, not functional).
_GESTURE_RE = re.compile(r"\b(swipe|gesture|drag|long\s*press)\b", re.IGNORECASE)
_OVERLAY_RE = re.compile(r"\b(overlay|dialog|modal|dismiss|popup|alert)\b", re.IGNORECASE)


def _requirements_for_screen(db: Session, project_id: int, screen: Screen) -> list[RequirementMapping]:
    code = (screen.screen_code or "").strip()
    name = (screen.name or "").strip()
    rows = list(
        db.scalars(select(RequirementMapping).where(RequirementMapping.project_id == project_id)).all()
    )
    out: list[RequirementMapping] = []
    for row in rows:
        blob = " ".join(
            filter(None, [row.screen, row.figma_node, row.title, row.description, row.rule_details])
        )
        if code and code in blob:
            out.append(row)
        elif name and len(name) > 4 and name in blob:
            out.append(row)
    return out


def _is_superseded_flow(flow: NavFlow) -> bool:
    payload = _loads(flow.steps_json)
    return isinstance(payload, dict) and bool(payload.get("superseded_by"))


def _graph_edges(flows: list[NavFlow]) -> list[dict[str, Any]]:
    edges: list[dict[str, Any]] = []
    for flow in flows:
        if _is_superseded_flow(flow):
            continue
        if flow.from_screen_id is None or flow.to_screen_id is None:
            continue
        payload = _loads(flow.steps_json)
        trigger = payload.get("trigger") if isinstance(payload, dict) and isinstance(payload.get("trigger"), dict) else {}
        edges.append(
            {
                "flow_id": flow.id,
                "flow_key": flow.flow_key,
                "from_screen_id": flow.from_screen_id,
                "to_screen_id": flow.to_screen_id,
                "action": action_label_from_steps_json(flow.steps_json)
                or trigger.get("label")
                or trigger.get("locatorId"),
                "trigger_locator": trigger.get("locatorId"),
                "evidence": payload.get("evidence") if isinstance(payload, dict) else None,
            }
        )
    return edges


def _roots(edges: list[dict[str, Any]]) -> set[int]:
    to_ids = {e["to_screen_id"] for e in edges}
    from_ids = {e["from_screen_id"] for e in edges}
    roots = from_ids - to_ids
    return roots if roots else from_ids


_ERROR_EDGE_RE = re.compile(
    r"\b(invalid|error|wrong|fail(?:ed|ure)?|incorrect|bad|expired|denied|mismatch|reject(?:ed)?)\b",
    re.IGNORECASE,
)
_SKIP_EDGE_RE = re.compile(
    r"\b(skip|sign\s*up\s*later|cancel|dismiss|close|back\s+to)\b",
    re.IGNORECASE,
)


def _edge_routing_cost(e: dict[str, Any], *, target_id: int) -> int:
    """Universal Dijkstra cost so launch paths avoid routing through error/skip edges."""
    if e["to_screen_id"] == target_id:
        return 1
    blob = f"{e.get('action') or ''} {e.get('flow_key') or ''}"
    if _ERROR_EDGE_RE.search(blob):
        return 1000
    if _SKIP_EDGE_RE.search(blob):
        return 100
    return 1


def _shortest_path(
    edges: list[dict[str, Any]],
    *,
    roots: set[int],
    target_id: int,
    allow_error_intermediates: bool = False,
) -> list[dict[str, Any]] | None:
    """Condition-aware shortest path (Dijkstra).

    Hard-excludes error/invalid edges as *intermediate* hops when routing to a non-error
    target screen so an invalid transition is NEVER used merely because no alternative
    path exists. Returns None if no valid condition-compliant path exists.
    """
    import heapq
    import itertools

    adj: dict[int, list[dict[str, Any]]] = {}
    for e in edges:
        adj.setdefault(e["from_screen_id"], []).append(e)

    counter = itertools.count()
    heap: list[tuple[int, int, int, int, list[dict[str, Any]]]] = []
    for r in sorted(roots):
        heapq.heappush(heap, (0, 0, r, next(counter), []))
    best_cost: dict[int, tuple[int, int]] = {}
    while heap:
        cost, hops, node, _seq, path = heapq.heappop(heap)
        if node in best_cost and best_cost[node] <= (cost, hops):
            continue
        best_cost[node] = (cost, hops)
        if node == target_id:
            return path
        for e in adj.get(node, []):
            nxt = e["to_screen_id"]
            ec = _edge_routing_cost(e, target_id=target_id)
            if not allow_error_intermediates and nxt != target_id and ec >= 1000:
                # Never traverse error/invalid edges as intermediate hops!
                continue
            nc = cost + ec
            nh = hops + 1
            if nxt in best_cost and best_cost[nxt] <= (nc, nh):
                continue
            heapq.heappush(heap, (nc, nh, nxt, next(counter), [*path, e]))
    return None


def resolve_launch_journey(
    screen: Screen,
    flows: list[NavFlow],
    screen_by_id: dict[int, Screen],
) -> tuple[list[str], list[dict[str, Any]], str | None]:
    """Launch→target journey from nav_flows / graph only (never invent edges)."""
    active_flows = [f for f in flows if not _is_superseded_flow(f)]
    edges = _graph_edges(active_flows)
    path_edges = _shortest_path(edges, roots=_roots(edges), target_id=screen.id)
    if path_edges:
        human: list[str] = ["Launch app"]
        structured: list[dict[str, Any]] = []
        for e in path_edges:
            src = screen_by_id.get(e["from_screen_id"])
            dst = screen_by_id.get(e["to_screen_id"])
            label = e.get("action") or f"Navigate {src.screen_code if src else e['from_screen_id']} → {dst.screen_code if dst else e['to_screen_id']}"
            human.append(label)
            structured.append(
                {
                    "kind": "nav",
                    "text": label,
                    "from_screen_id": e["from_screen_id"],
                    "to_screen_id": e["to_screen_id"],
                    "flow_id": e["flow_id"],
                    "flow_key": e["flow_key"],
                    "trigger_locator": e.get("trigger_locator"),
                    "evidence": e.get("evidence"),
                    "source": f"nav_flow:{e['flow_id']}:edge",
                }
            )
        return human, structured, None

    landing = [f for f in active_flows if f.to_screen_id == screen.id]
    landing.sort(key=lambda f: (f.flow_key or ""))
    for flow in landing:
        payload = _loads(flow.steps_json)
        lines = _flatten_nav_steps(payload)
        if lines:
            structured = [
                {
                    "kind": "nav",
                    "text": line,
                    "flow_id": flow.id,
                    "flow_key": flow.flow_key,
                    "source": f"nav_flow:{flow.id}:steps_json",
                }
                for line in lines
            ]
            human = ["Launch app", *lines]
            clarify = None
            if not any(screen.screen_code and screen.screen_code.lower() in line.lower() for line in lines):
                clarify = "Journey path from DFD steps does not explicitly name target screen code."
            return human, structured, clarify

    # Root screens in a resolved graph are entry screens reachable directly on launch.
    if screen.id in _roots(edges):
        return (
            ["Launch app", f"Confirm entry screen '{screen.name or screen.screen_code}' is displayed"],
            [{"kind": "nav", "text": f"Entry screen {screen.screen_code}", "source": "nav_flow:root"}],
            None,
        )

    return [], [], "No launch→target path in nav_flows graph or DFD steps for this screen."


def _category_from_case(row: TestCase) -> str | None:
    td = _loads(row.test_data)
    if isinstance(td, dict) and td.get("category") in CATEGORIES:
        return str(td["category"])
    title = _norm_title(row.title)
    if title.startswith("navigate to") or title.startswith("verify navigation"):
        return "navigation"
    if title.startswith("verify ui presentation") or title.startswith("verify consolidated ui elements"):
        return "ui"
    if title.startswith("verify interactive elements") or title.startswith("verify all documented elements"):
        return "functional"
    return None


def covered_inventory_ids(db: Session, project_id: int, screen_ids: set[int]) -> set[str]:
    """Return exact covered inventory_item_ids from existing test cases (element & path level)."""
    from app.services.universal_tc_rules import is_active_case

    covered: set[str] = set()
    rows = db.scalars(
        select(TestCase).where(TestCase.project_id == project_id, TestCase.screen_id.in_(screen_ids))
    ).all()
    for row in rows:
        if not is_active_case(row):
            continue
        sid = row.screen_id
        if sid is None or row.approval_status == "rejected":
            continue
        td = _loads(row.test_data)
        if isinstance(td, dict):
            meta = td.get("metadata") or {}
            if td.get("clarification_required") or (isinstance(meta, dict) and (meta.get("nav_path_status") not in (None, "resolved", "complete") or meta.get("clarification_required"))):
                continue
        if "BLOCKED —" in (row.steps or ""):
            continue
        explicit_ids = (td.get("inventory_item_ids") or []) if isinstance(td, dict) else []
        explicit_single = td.get("inventory_item_id") if isinstance(td, dict) else None
        if explicit_ids or explicit_single:
            if explicit_single:
                covered.add(str(explicit_single))
            for iid in explicit_ids:
                item_id = str(iid)
                if ":el:" in item_id and item_id.startswith("functional:"):
                    continue
                if item_id.startswith("navigation:") and any(part in item_id for part in (":incoming:", ":outgoing:")):
                    continue
                covered.add(item_id)
            cat = _category_from_case(row)
            if cat:
                covered.add(f"{cat}:{sid}")
        else:
            # Legacy imported cases without structured inventory_item_ids
            cat = _category_from_case(row)
            if cat:
                covered.add(f"{cat}:{sid}")
                covered.add(f"legacy:{cat}:{sid}")

    # Element keys and locator values carrying an authoritative Figma/developer Automation ID.
    loc_rows = list(db.scalars(select(Locator).where(Locator.project_id == project_id)).all())
    automatable_keys: set[str] = set()
    loc_to_keys_by_screen: dict[int, dict[str, set[str]]] = {}
    for loc in loc_rows:
        if loc.screen_removed:
            continue
        if loc.element_key:
            automatable_keys.add(str(loc.element_key))
        if loc.value:
            automatable_keys.add(str(loc.value))
        if loc.screen_id is not None:
            m = loc_to_keys_by_screen.setdefault(int(loc.screen_id), {})
            for tok in (loc.element_key, loc.value, loc.figma_element_node_id):
                if tok:
                    s = m.setdefault(str(tok), set())
                    if loc.element_key:
                        s.add(str(loc.element_key))
                    if loc.value:
                        s.add(str(loc.value))

    screen_elements_by_sid: dict[int, list[Element]] = {}
    for el in db.scalars(
        select(Element).where(Element.project_id == project_id, Element.screen_id.in_(screen_ids))
    ).all():
        screen_elements_by_sid.setdefault(int(el.screen_id), []).append(el)

    # Gather ALL approved, NAV-PATH-complete cases in the project so outgoing navigation_path
    # interactions on source screen S (from a case targeting destination D) are credited to S!
    all_approved_rows = list(
        db.scalars(
            select(TestCase).where(
                TestCase.project_id == project_id,
                TestCase.approval_status == "approved",
            )
        ).all()
    )
    actioned_by_screen: dict[int, set[str]] = {}
    for row in all_approved_rows:
        td = _loads(row.test_data)
        if not isinstance(td, dict):
            continue
        meta = td.get("metadata") or {}
        if isinstance(meta, dict) and meta.get("nav_path_status") not in (None, "resolved", "complete"):
            continue
        for st in td.get("navigation_path") or []:
            if not isinstance(st, dict):
                continue
            if st.get("kind") == "verify_screen" and st.get("screen_id") in screen_ids:
                covered.add(f"navigation:{st['screen_id']}:journey")
            fid = st.get("flow_id")
            if fid and st.get("from_screen_id") and st.get("to_screen_id"):
                if st["from_screen_id"] in screen_ids:
                    covered.add(f"navigation:{st['from_screen_id']}:outgoing:{fid}")
                if st["to_screen_id"] in screen_ids:
                    covered.add(f"navigation:{st['to_screen_id']}:incoming:{fid}")
            src_sid = st.get("from_screen_id")
            if src_sid in screen_ids and st.get("kind") in {"tap", "input", "type", "toggle", "select"}:
                bucket = actioned_by_screen.setdefault(int(src_sid), set())
                for k in (st.get("locator_key"), st.get("value"), st.get("trigger_node_id")):
                    if k:
                        bucket.add(str(k))
                for fld in st.get("input_fields") or []:
                    if isinstance(fld, dict):
                        for k in (fld.get("locator_key"), fld.get("value")):
                            if k:
                                bucket.add(str(k))
        if row.screen_id not in screen_ids:
            continue
        sid = int(row.screen_id)
        bucket = actioned_by_screen.setdefault(sid, set())
        for act in td.get("actions") or []:
            if not isinstance(act, dict):
                continue
            akind = str(act.get("kind") or "").strip().lower()
            if akind in {"tap", "input", "type", "toggle", "select"}:
                for k in (act.get("locator_key"), act.get("value"), act.get("element_key")):
                    if k:
                        bucket.add(str(k))
            elif akind == "verify_figma_transition":
                ttype = str(act.get("trigger_type") or "").strip().upper()
                if ttype not in {"AFTER_TIMEOUT", "AUTO", "DRAG", "ON_DRAG", "SWIPE"}:
                    for k in (act.get("locator_key"), act.get("value"), act.get("trigger_node_id")):
                        if k:
                            bucket.add(str(k))
                fid = act.get("flow_id")
                dst_sid = act.get("destination_screen_id")
                if fid:
                    covered.add(f"navigation:{sid}:outgoing:{fid}")
                    if dst_sid in screen_ids:
                        covered.add(f"navigation:{dst_sid}:incoming:{fid}")
            elif akind in {"verify_validation_state", "verify_screen_controls"}:
                for k in act.get("interacted_keys") or []:
                    if k:
                        bucket.add(str(k))
        for ref in td.get("locator_refs") or []:
            eid = ref.get("element_id") if isinstance(ref, dict) else None
            if not eid:
                continue
            ekey = str(ref.get("element_key") or "")
            lkey = str(ref.get("locator_key") or "")
            if ekey not in automatable_keys and lkey not in automatable_keys:
                continue
            covered.add(f"ui:{sid}:el:{eid}")
        for ver in td.get("tc_seq_element_verification") or []:
            if (
                isinstance(ver, dict)
                and ver.get("element_id")
                and ver.get("automation") in {"figma_locator", "developer_locator"}
            ):
                covered.add(f"ui:{sid}:el:{ver['element_id']}")

    # Credit exact functional element coverage whenever an approved interactive action exercised that element
    for sid, acted_tokens in actioned_by_screen.items():
        expanded = set(acted_tokens)
        screen_loc_map = loc_to_keys_by_screen.get(sid, {})
        for tok in list(acted_tokens):
            expanded.update(screen_loc_map.get(tok, set()))
        for el in screen_elements_by_sid.get(sid, []):
            el_tokens = {
                str(t)
                for t in (el.element_key, getattr(el, "figma_component_node", None))
                if t
            }
            if el_tokens & expanded:
                covered.add(f"functional:{sid}:el:{el.id}")
    return covered


def build_coverage_inventory(
    db: Session,
    project_id: int,
    *,
    screen_ids: list[int],
) -> dict[str, Any]:
    if not screen_ids:
        return {
            "selected_screen_ids": [],
            "screens": [],
            "items": [],
            "metrics": {c: {"total": 0, "covered": 0, "pct": 0.0} for c in CATEGORIES},
        }

    screens = list(
        db.scalars(select(Screen).where(Screen.project_id == project_id, Screen.id.in_(screen_ids))).all()
    )
    screens.sort(key=lambda s: (s.screen_code or "", s.id))
    screen_set = {s.id for s in screens}
    flows = list(
        db.scalars(select(NavFlow).where(NavFlow.project_id == project_id).order_by(NavFlow.flow_key)).all()
    )
    all_screen_ids = screen_set | {f.from_screen_id for f in flows if f.from_screen_id} | {
        f.to_screen_id for f in flows if f.to_screen_id
    }
    screen_by_id = {
        int(s.id): s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id, Screen.id.in_(all_screen_ids))).all()
    }
    edges = _graph_edges(flows)
    already_covered = covered_inventory_ids(db, project_id, screen_set)

    elements_by_screen: dict[int, list[Element]] = {s.id: [] for s in screens}
    for el in db.scalars(
        select(Element).where(Element.project_id == project_id, Element.screen_id.in_(screen_ids))
    ).all():
        elements_by_screen.setdefault(el.screen_id, []).append(el)

    items: list[dict[str, Any]] = []
    for screen in screens:
        elements = elements_by_screen.get(screen.id, [])
        actionable = [e for e in elements if _is_actionable(e)]
        blocked = _hardware_blocked_hint(screen, actionable)
        journey_human, journey_struct, clarify = resolve_launch_journey(screen, flows, screen_by_id)

        items.append(
            {
                "item_id": f"navigation:{screen.id}:journey",
                "screen_id": screen.id,
                "screen_code": screen.screen_code,
                "category": "navigation",
                "kind": "launch_journey",
                "positive_applicable": True,
                "negative_applicable": False,
                "boundary_applicable": False,
                "status": "covered" if f"navigation:{screen.id}" in already_covered else "pending",
                "blocked": blocked,
                "clarification_required": clarify,
                "evidence": {"steps": journey_human, "structured": journey_struct},
            }
        )

        for e in edges:
            if e["to_screen_id"] == screen.id:
                items.append(
                    {
                        "item_id": f"navigation:{screen.id}:incoming:{e['flow_id']}",
                        "screen_id": screen.id,
                        "category": "navigation",
                        "kind": "incoming_transition",
                        "from_screen_id": e["from_screen_id"],
                        "flow_key": e["flow_key"],
                        "action": e.get("action"),
                        "status": "pending",
                    }
                )
            if e["from_screen_id"] == screen.id:
                items.append(
                    {
                        "item_id": f"navigation:{screen.id}:outgoing:{e['flow_id']}",
                        "screen_id": screen.id,
                        "category": "navigation",
                        "kind": "outgoing_transition",
                        "to_screen_id": e["to_screen_id"],
                        "flow_key": e["flow_key"],
                        "action": e.get("action"),
                        "status": "pending",
                    }
                )

        steps_blob = json.dumps([f.steps_json for f in flows if f.to_screen_id == screen.id])
        if _GESTURE_RE.search(steps_blob):
            items.append(
                {
                    "item_id": f"navigation:{screen.id}:gesture",
                    "screen_id": screen.id,
                    "category": "navigation",
                    "kind": "gesture_transition",
                    "status": "pending",
                    "evidence": "steps_json mentions gesture/swipe",
                }
            )
        if _OVERLAY_RE.search(steps_blob) or any(
            (el.type or "").lower() in {"modal", "dialog"} for el in elements
        ):
            items.append(
                {
                    "item_id": f"navigation:{screen.id}:overlay",
                    "screen_id": screen.id,
                    "category": "navigation",
                    "kind": "overlay_or_dialog",
                    "status": "pending",
                }
            )

        for req in _requirements_for_screen(db, project_id, screen):
            items.append(
                {
                    "item_id": f"functional:{screen.id}:req:{req.requirement_code}",
                    "screen_id": screen.id,
                    "category": "functional",
                    "kind": "requirement",
                    "requirement_code": req.requirement_code,
                    "title": req.title,
                    "rule_details": req.rule_details,
                    "positive_applicable": True,
                    "negative_applicable": bool(req.rule_details and "invalid" in (req.rule_details or "").lower()),
                    "boundary_applicable": bool(req.rule_details and "bound" in (req.rule_details or "").lower()),
                    "status": "pending",
                }
            )

        for el in actionable:
            et = (el.type or "").lower()
            if et not in _FUNCTIONAL_TYPES:
                continue  # functional items are interactive controls only
            items.append(
                {
                    "item_id": f"functional:{screen.id}:el:{el.id}",
                    "screen_id": screen.id,
                    "category": "functional",
                    "kind": "interactive_element",
                    "element_id": el.id,
                    "element_key": el.element_key,
                    "element_type": el.type,
                    "name": el.name,
                    "positive_applicable": True,
                    "negative_applicable": et == "input" or et == "validation",
                    "boundary_applicable": et == "input",
                    "status": "pending",
                    "blocked": blocked,
                }
            )

        for el in elements:
            if _is_decorative(el) and not (el.name or el.expected_copy):
                continue
            verifiable = (el.type or "").lower() in _ACTIONABLE_TYPES or bool(el.element_key)
            items.append(
                {
                    "item_id": f"ui:{screen.id}:el:{el.id}",
                    "screen_id": screen.id,
                    "category": "ui",
                    "kind": "visible_element",
                    "element_id": el.id,
                    "element_key": el.element_key,
                    "verification": "appium" if verifiable and not _is_decorative(el) else "visual_check",
                    "clarification_required": None
                    if verifiable
                    else "No actionable locator fields — visual/manual check only.",
                    "status": "pending",
                }
            )

        # Additional coverage inventory (pos/neg/boundary/edge/interruption/permission/platform)
        screen_blob = " ".join(
            filter(None, [screen.name, screen.screen_code, *(el.name or "" for el in elements)])
        ).lower()
        additional_kinds = [
            ("positive", True, True),
            ("negative", True, "error" in screen_blob or "invalid" in screen_blob or any(
                (el.element_key or "").endswith(("_input", "_checkbox")) for el in actionable
            )),
            ("boundary", True, any((el.element_key or "").endswith("_input") for el in actionable)),
            ("edge", True, "state/" in (screen.name or "").lower()),
            ("interruption", True, True),
            ("permission", True, "permission" in screen_blob),
            ("platform", True, True),
        ]
        for kind, _always, applicable in additional_kinds:
            if not applicable:
                continue
            items.append(
                {
                    "item_id": f"additional:{screen.id}:{kind}",
                    "screen_id": screen.id,
                    "screen_code": screen.screen_code,
                    "category": "additional",
                    "kind": kind,
                    "status": "pending",
                    "blocked": blocked,
                }
            )

    # Mark covered items using exact inventory IDs.
    for item in items:
        iid = item["item_id"]
        if item.get("blocked") or item.get("clarification_required"):
            item["status"] = "pending"
        elif iid in already_covered:
            item["status"] = "covered"

    metrics: dict[str, dict[str, Any]] = {}
    for cat in CATEGORIES:
        cat_items = [i for i in items if i["category"] == cat]
        total = len(cat_items)
        covered = sum(1 for i in cat_items if i.get("status") == "covered")
        metrics[cat] = {
            "total": total,
            "covered": covered,
            "pct": _floor_pct(covered, total),
        }

    return {
        "selected_screen_ids": screen_ids,
        "screens": [
            {
                "screen_id": s.id,
                "screen_code": s.screen_code,
                "name": s.name,
                "prefix": _screen_prefix(s),
                "element_count": len(elements_by_screen.get(s.id, [])),
                "actionable_count": sum(1 for e in elements_by_screen.get(s.id, []) if _is_actionable(e)),
            }
            for s in screens
        ],
        "items": items,
        "metrics": metrics,
    }


def build_coverage_report(
    inventory: dict[str, Any],
    candidates: list[dict[str, Any]],
    *,
    duplicate_titles: list[str] | None = None,
) -> dict[str, Any]:
    proposed_ids: set[str] = set()
    for c in candidates:
        meta = c.get("metadata") or {}
        if c.get("blocked") or c.get("blocked_reason") or c.get("clarification_required") or meta.get("clarification_required") or meta.get("nav_path_status") not in (None, "resolved", "complete"):
            continue
        if c.get("inventory_item_id"):
            proposed_ids.add(str(c["inventory_item_id"]))
        for iid in c.get("inventory_item_ids") or []:
            proposed_ids.add(str(iid))
    covered: list[str] = []
    uncovered: list[str] = []
    blocked: list[str] = []
    unsupported: list[str] = []
    clarification_required: list[str] = []
    duplicates: list[str] = list(duplicate_titles or [])

    for item in inventory.get("items") or []:
        iid = item["item_id"]
        if item.get("blocked"):
            blocked.append(iid)
        elif item.get("clarification_required"):
            clarification_required.append(iid)
        elif item.get("status") == "covered":
            covered.append(iid)
        elif item.get("verification") == "visual_check":
            clarification_required.append(iid)
        else:
            uncovered.append(iid)

    dimension_metrics, dimension_items = _dimension_breakdown(
        inventory.get("items") or [],
        proposed_ids=proposed_ids,
        blocked=set(blocked),
        clarification=set(clarification_required),
    )
    return {
        "covered": covered,
        "proposed": sorted(set(uncovered) & proposed_ids),
        "uncovered": uncovered,
        "duplicates": duplicates,
        "unsupported": unsupported,
        "blocked": blocked,
        "clarification_required": clarification_required,
        "metrics": inventory.get("metrics") or {},
        "dimension_metrics": dimension_metrics,
        "dimension_items": dimension_items,
    }


DIMENSIONS = ("navigation", "functional", "ui", "element", "requirement")


def _item_dimensions(item: dict[str, Any]) -> list[str]:
    dims: list[str] = []
    cat = item.get("category")
    if cat in ("navigation", "functional", "ui"):
        dims.append(cat)
    if item.get("element_id") is not None:
        dims.append("element")
    if item.get("kind") == "requirement":
        dims.append("requirement")
    return dims


def _item_label(item: dict[str, Any]) -> str:
    for key in ("title", "requirement_code", "name", "element_key", "flow_key"):
        if item.get(key):
            return f"{item.get('kind') or ''}: {item[key]}".strip(": ")
    return str(item.get("kind") or item["item_id"])


def _floor_pct(num: int, den: int) -> float:
    if not den:
        return 0.0
    return int(1000 * num / den) / 10.0


def _dimension_breakdown(
    items: list[dict[str, Any]],
    *,
    proposed_ids: set[Any],
    blocked: set[str],
    clarification: set[str],
) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Per-dimension counts; pct is floored so unresolved items never round up to 100%."""
    metrics: dict[str, dict[str, Any]] = {}
    per_dim: dict[str, list[dict[str, Any]]] = {d: [] for d in DIMENSIONS}
    for item in items:
        iid = item["item_id"]
        if iid in blocked:
            state = "blocked"
        elif iid in clarification:
            state = "clarification_required"
        elif item.get("status") == "covered":
            state = "covered"
        elif iid in proposed_ids:
            state = "proposed"
        else:
            state = "uncovered"
        row = {
            "item_id": iid,
            "screen_id": item.get("screen_id"),
            "label": _item_label(item),
            "state": state,
        }
        for dim in _item_dimensions(item):
            per_dim[dim].append(row)
    for dim, rows in per_dim.items():
        total = len(rows)
        covered = sum(1 for r in rows if r["state"] == "covered")
        proposed = sum(1 for r in rows if r["state"] == "proposed")
        metrics[dim] = {
            "total": total,
            "covered": covered,
            "proposed": proposed,
            "unresolved": total - covered - proposed,
            "pct": _floor_pct(covered, total),
            "pct_with_proposed": _floor_pct(covered + proposed, total),
        }
    return metrics, per_dim
