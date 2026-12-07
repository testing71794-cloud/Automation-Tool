"""Deterministic automation test-case drafts from Screens/Elements + NavFlow.

No paid AI. Additive only — never overwrites existing SENSE-* (or any) rows.
"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Element, Locator, NavFlow, Screen, TestCase
from app.services.test_coverage_inventory import (
    CATEGORIES,
    build_coverage_inventory,
    build_coverage_report,
    covered_inventory_ids,
    resolve_launch_journey,
)

CASE_PREFIX = "AUTO-UI"
DEFAULT_CATEGORIES: tuple[str, ...] = CATEGORIES

# Cap additive inserts when dry_run=false and no explicit limit (avoids accidental huge writes).
DEFAULT_INSERT_LIMIT = 500

# Process priority journeys before long-tail screens (Splash/Auth/Home/Create first).
_PRIORITY_PREFIX_ORDER: tuple[str, ...] = (
    "SU",
    "SP",
    "LG",
    "ON",
    "HM",
    "CR",
    "QP",
    "AI",
    "PB",
    "PI",
    "CM",
    "TP",
    "PS",
    "DE",
    "PR",
    "FW",
    "MS",
    "ED",
)

_NAV_PATH_START_STEPS = (
    "Initialize clean app state (clean_run_start: terminate the app and clear app data)",
    "Launch the application",
)

# Figma decorative / non-actionable element types (skip for automation drafts).
DECORATIVE_TYPES = frozenset(
    {
        "icon",
        "image",
        "container",
        "page_indicator",
        "vector",
        "rectangle",
        "ellipse",
        "line",
        "other",
        "frame",
        "group",
        "shape",
    }
)

# Prefer these when building required locator keys / interaction steps.
ACTIONABLE_TYPES = frozenset(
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

_HARDWARE_RE = re.compile(
    r"\b("
    r"printer|print\s*queue|firmware|hardware|battery|paper\s*jam|"
    r"sense\s*5089|sense\s*250|bluetooth\s*pair|pair(?:ing)?\s*printer|"
    r"ink|cartridge|cutter|stopper\s*error"
    r")\b",
    re.IGNORECASE,
)

_MODULE_BY_PREFIX: dict[str, str] = {
    "ON": "Onboarding",
    "HM": "Home",
    "CR": "Create",
    "PR": "Printer Settings",
    "DE": "Bluetooth Discovery and Connection",
    "MS": "Help and Support",
    "LG": "Login",
    "SU": "Sign Up",
    "AI": "AI Tools",
    "QP": "07 Quick print / gallery",
    "CM": "Collage Maker",
    "PB": "Photobooth",
    "PI": "Photo ID",
    "TP": "Tile Print",
    "PS": "Pre-Cut Stickers",
    "FW": "Firmware Update",
    "ED": "15 Edit / print preview",
}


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


def _screen_priority_rank(screen: Screen) -> tuple[int, str, int]:
    prefix = _screen_prefix(screen)
    try:
        band = _PRIORITY_PREFIX_ORDER.index(prefix)
    except ValueError:
        band = len(_PRIORITY_PREFIX_ORDER)
    return (band, (screen.screen_code or ""), screen.id)


def _fallback_nav_lines(screen: Screen) -> list[str]:
    """Start of every NAV-PATH-001 path; intermediate screens are filled by _apply_nav_path_templates."""
    return list(_NAV_PATH_START_STEPS)


def _apply_nav_path_templates(db: Session, project_id: int, candidates: list[dict[str, Any]]) -> None:
    """NAV-PATH-001: replace candidate navigation with the confirmed launch-to-target path (or a blocked marker)."""
    from app.services.navigation_completeness import build_nav_path_context, resolve_screen_nav_path

    if not candidates:
        return
    ctx = build_nav_path_context(db, project_id)
    cache: dict[Any, dict[str, Any]] = {}
    for cand in candidates:
        sid = cand.get("screen_id")
        if sid not in cache:
            cache[sid] = resolve_screen_nav_path(ctx, sid)
        info = cache[sid]
        meta = cand.setdefault("metadata", {})
        meta["nav_path_rule"] = "NAV-PATH-001"
        meta["nav_path_status"] = info["status"]
        if info["status"] == "resolved":
            cand["navigation_steps"] = [s["text"] for s in info["steps"]]
            cand["navigation_path"] = info["steps"]
            cand["expected_navigation"] = [s["expected"] for s in info["steps"]]
            cand["navigation_steps_structured"] = []
            continue
        refs = ", ".join(f"QA-{c:04d}" for c in info["blocking_clarification_ids"])
        meta["nav_path_blocking_clarification_ids"] = info["blocking_clarification_ids"]
        cand["navigation_steps"] = [
            *_NAV_PATH_START_STEPS,
            f"BLOCKED — launch-to-target navigation for '{cand.get('target_screen')}' "
            f"({cand.get('screen_code')}) is pending QA clarification"
            + (f" ({refs})" if refs else "")
            + "; intermediate steps are not assumed",
        ]
        cand["navigation_steps_structured"] = []


def _automation_feasible_label(
    *,
    blocked: str | None,
    missing_locators: list[str],
    actionable_count: int,
) -> str:
    if blocked:
        return "No — hardware blocked"
    if actionable_count == 0:
        return "N/A"
    if missing_locators:
        return "Yes — pending locators"
    return "Yes"


def _test_data_for_insert(candidate: dict[str, Any]) -> str:
    structured = {
        "automation_feasible": candidate.get("automation_feasible"),
        "required_locator_keys": candidate.get("required_locator_keys") or [],
        "flow_id": candidate.get("flow_id"),
        "flow_sequence": candidate.get("flow_sequence"),
        "category": candidate.get("category"),
        "inventory_item_id": candidate.get("inventory_item_id"),
        "inventory_item_ids": candidate.get("inventory_item_ids") or [],
        "navigation_steps_structured": candidate.get("navigation_steps_structured") or [],
        "actions": candidate.get("actions") or [],
        "assertions": candidate.get("assertions") or [],
        "expected_screens": candidate.get("expected_screens") or [],
        "locator_refs": candidate.get("locator_refs") or [],
        "metadata": candidate.get("metadata") or {},
    }
    if candidate.get("navigation_path"):
        structured["navigation_path"] = candidate["navigation_path"]
    case_specific = candidate.get("case_specific_test_data")
    if case_specific:
        structured["case_specific_data"] = case_specific
    if candidate.get("clarification_required"):
        structured["clarification_required"] = candidate["clarification_required"]
    has_body = structured["required_locator_keys"] or structured["actions"] or candidate.get("category")
    feasible = candidate.get("automation_feasible") or "Yes"
    if not has_body and feasible in {"N/A", "Yes"} and not case_specific:
        return "N/A"
    return json.dumps(structured, ensure_ascii=False)


def parse_structured_test_data(case: TestCase) -> dict[str, Any] | None:
    """Hook for script_generator — returns structured payload when test_data is JSON."""
    raw = case.test_data
    if not raw or raw.strip() in {"N/A", "n/a"}:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) and data.get("category") else data if isinstance(data, dict) and data.get("actions") else None


def _automation_tag_for(feasible: str | None, blocked: str | None) -> str:
    if blocked:
        return "Manual"
    label = (feasible or "Yes").lower()
    if label.startswith("no"):
        return "Manual"
    return "Generated"


def _screen_module(screen: Screen) -> str:
    code = (screen.screen_code or "").strip().upper()
    prefix = code.split("_", 1)[0] if code else ""
    if prefix in _MODULE_BY_PREFIX:
        return _MODULE_BY_PREFIX[prefix]
    name = (screen.name or code or "Generated").strip()
    # First segment before underscore often encodes the module family.
    token = name.split("_", 1)[0].strip()
    return token or "Generated"


def _is_decorative(el: Element) -> bool:
    et = (el.type or "").strip().lower()
    if et in DECORATIVE_TYPES:
        return True
    name = (el.name or "").strip().lower()
    if not name and et not in ACTIONABLE_TYPES:
        return True
    # Decorative naming patterns with no actionable type.
    if et and et not in ACTIONABLE_TYPES:
        if any(tok in name for tok in ("decoration", "background", "divider", "spacer", "ornament")):
            return True
    return False


def _is_actionable(el: Element) -> bool:
    if _is_decorative(el):
        return False
    et = (el.type or "").strip().lower()
    if et in ACTIONABLE_TYPES:
        return True
    # Unknown type with a real name → keep for visibility assertions.
    return bool((el.name or el.element_key or "").strip())


def _hardware_blocked(screen: Screen, elements: list[Element], flow: NavFlow | None) -> str | None:
    haystacks = [
        screen.name or "",
        screen.screen_code or "",
        flow.flow_key if flow else "",
    ]
    for el in elements:
        haystacks.append(el.name or "")
        haystacks.append(el.type or "")
    blob = " | ".join(haystacks)
    if _HARDWARE_RE.search(blob):
        return (
            "Requires physical printer / hardware fixture; UI assertions only until "
            "hardware path is available."
        )
    if flow and flow.flow_key.startswith("printer."):
        return "NavFlow is printer-hardware scoped; block full automation until device is paired."
    return None


def _flatten_nav_steps(steps_payload: Any, *, max_items: int = 24) -> list[str]:
    """Turn NavFlow steps_json into ordered human-readable navigation lines."""
    out: list[str] = []

    def add(item: Any) -> None:
        if len(out) >= max_items:
            return
        if item is None:
            return
        if isinstance(item, str):
            text = item.strip()
            if text:
                out.append(text)
            return
        if isinstance(item, (int, float, bool)):
            out.append(str(item))
            return
        if isinstance(item, list):
            for child in item:
                add(child)
                if len(out) >= max_items:
                    return
            return
        if isinstance(item, dict):
            for key in ("order", "path", "steps", "success", "valid", "home_tabs"):
                if key in item:
                    add(item[key])
            for key, value in item.items():
                if key in {"order", "path", "steps", "success", "valid", "home_tabs", "case_ids"}:
                    continue
                if isinstance(value, str) and value.strip() and key in {
                    "action",
                    "entry",
                    "tile",
                    "dismiss_label",
                    "hook",
                    "screen",
                }:
                    out.append(f"{key}: {value.strip()}")
            return

    add(steps_payload)
    # Deduplicate while preserving order.
    seen: set[str] = set()
    unique: list[str] = []
    for line in out:
        key = line.lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(line)
    return unique


def _format_numbered(lines: list[str]) -> str:
    return "\n".join(f"{i}. {line}" for i, line in enumerate(lines, 1))


def _locator_key_for(el: Element) -> str:
    key = (el.element_key or "").strip()
    if key.lower().startswith("tid:"):
        return key[:80]
    name = (el.name or "").strip()
    if name.lower().startswith("tid:"):
        tid = name.split()[0] if name.split() else name
        if tid.lower().startswith("tid:"):
            return tid[:80]
    if name:
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", name).strip("_").lower()
        if slug:
            return slug[:80]
    return (key or f"element_{el.id}")[:80]


def _pick_flow_for_screen(
    screen: Screen,
    flows: list[NavFlow],
    screen_by_id: dict[int, Screen],
) -> tuple[NavFlow | None, int | None]:
    """Prefer flows that land on this screen; else flows that start here; else None."""
    matches: list[tuple[int, NavFlow]] = []
    for idx, flow in enumerate(flows):
        if flow.to_screen_id == screen.id:
            matches.append((0, flow))
        elif flow.from_screen_id == screen.id:
            matches.append((1, flow))
        else:
            # Soft match via screen code / name tokens inside steps JSON.
            blob = (flow.steps_json or "").lower()
            code = (screen.screen_code or "").lower()
            name = (screen.name or "").lower()
            if code and code in blob:
                matches.append((2, flow))
            elif name and len(name) > 6 and name in blob:
                matches.append((3, flow))
            else:
                # Feature tile soft-match (e.g. "Quick Print" inside CR_02 Quick Print).
                for token in ("quick print", "collage", "photobooth", "photo id", "tile print", "ai tools", "pre-cut"):
                    if token in name and token in blob:
                        matches.append((4, flow))
                        break
    if not matches:
        return None, None
    matches.sort(key=lambda t: (t[0], t[1].flow_key))
    flow = matches[0][1]
    # Sequence = position among all flows (stable).
    try:
        sequence = next(i for i, f in enumerate(flows, 1) if f.id == flow.id)
    except StopIteration:
        sequence = None
    _ = screen_by_id  # reserved for future path expansion
    return flow, sequence


def _existing_indexes(
    db: Session, project_id: int
) -> tuple[set[str], set[str], set[int], set[str]]:
    rows = db.execute(
        select(TestCase.case_id, TestCase.title, TestCase.screen_id, TestCase.scenario).where(
            TestCase.project_id == project_id
        )
    ).all()
    case_ids = {str(r[0]) for r in rows if r[0]}
    titles = {_norm_title(r[1]) for r in rows if r[1]}
    scenarios = {_norm_title(r[3]) for r in rows if r[3]}
    # Also index scenario / screen-name style titles for dedupe.
    for r in rows:
        if r[3]:
            titles.add(_norm_title(f"Verify interactive elements on {r[3]}"))
            titles.add(_norm_title(f"Verify all documented elements on {r[3]}"))
    screen_ids_covered = {int(r[2]) for r in rows if r[2] is not None}
    return case_ids, titles, screen_ids_covered, scenarios


def _next_auto_seq(existing_ids: set[str]) -> int:
    max_n = 0
    prefix = f"{CASE_PREFIX}-"
    for cid in existing_ids:
        if not cid.startswith(prefix):
            continue
        tail = cid[len(prefix) :]
        if tail.isdigit():
            max_n = max(max_n, int(tail))
    return max_n + 1


def _verified_locator_keys(db: Session, project_id: int, screen_id: int) -> set[str]:
    rows = db.scalars(
        select(Locator.element_key).where(
            Locator.project_id == project_id,
            Locator.screen_id == screen_id,
            Locator.verification_status == "verified",
        )
    ).all()
    return {str(k) for k in rows if k}


def build_candidate_for_screen(
    *,
    screen: Screen,
    elements: list[Element],
    flow: NavFlow | None,
    flow_sequence: int | None,
    case_id: str,
    verified_keys: set[str],
) -> dict[str, Any] | None:
    actionable = [el for el in elements if _is_actionable(el)]
    if not actionable:
        return None

    # Cap locator keys for readability; prefer buttons/inputs first; dedupe by key.
    ranked_raw = sorted(
        actionable,
        key=lambda el: (
            0 if (el.type or "").lower() in {"button", "input", "toggle", "link", "dropdown"} else 1,
            (el.name or el.element_key or ""),
        ),
    )
    ranked: list[Element] = []
    seen_keys: set[str] = set()
    for el in ranked_raw:
        key = _locator_key_for(el)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        ranked.append(el)
    locator_keys = [_locator_key_for(el) for el in ranked[:40]]
    missing_locators = [k for k in locator_keys if k not in verified_keys]

    blocked = _hardware_blocked(screen, actionable, flow)
    if blocked:
        readiness = "draft|hardware_blocked"
    elif missing_locators:
        readiness = "draft|needs_locators"
    else:
        readiness = "draft|locators_verified"

    target = screen.name or screen.screen_code
    nav_lines = _flatten_nav_steps(_loads(flow.steps_json) if flow else None)
    if not nav_lines:
        nav_lines = _fallback_nav_lines(screen)
    else:
        nav_lines = [*_NAV_PATH_START_STEPS, *nav_lines]

    exec_lines: list[str] = [
        f"Confirm screen '{target}' ({screen.screen_code}) is displayed",
    ]
    expected: list[str] = [
        f"Target screen '{target}' is visible and interactive",
    ]
    for el in ranked[:25]:
        label = (el.name or el.element_key or "element").strip()
        et = (el.type or "element").strip().lower()
        if et in {"button", "toggle", "link", "navigation", "dropdown"}:
            exec_lines.append(f"Assert '{label}' ({et}) is visible and enabled (no navigation triggered)")
            expected.append(f"'{label}' is displayed and enabled")
        elif et == "input":
            exec_lines.append(f"Assert input '{label}' is visible and editable")
            expected.append(f"Input '{label}' is displayed")
        else:
            copy = (el.expected_copy or "").strip()
            if copy:
                exec_lines.append(f"Assert text/label '{label}' shows expected copy")
                expected.append(f"'{label}' displays expected copy")
            else:
                exec_lines.append(f"Assert '{label}' ({et}) is visible")
                expected.append(f"'{label}' is visible")

    title = f"Verify interactive elements on {target}"
    preconditions = (
        f"App installed; project scoped session available; user can reach '{target}'."
    )
    if blocked:
        preconditions += f" Hardware note: {blocked}"

    automation_feasible = _automation_feasible_label(
        blocked=blocked,
        missing_locators=missing_locators,
        actionable_count=len(actionable),
    )

    return {
        "case_id": case_id,
        "module": _screen_module(screen),
        "flow_id": flow.flow_key if flow else None,
        "flow_sequence": flow_sequence,
        "target_screen": target,
        "screen_id": screen.id,
        "screen_code": screen.screen_code,
        "title": title,
        "preconditions": preconditions,
        "navigation_steps": nav_lines,
        "execution_steps": exec_lines,
        "expected_results": expected,
        "required_locator_keys": locator_keys,
        "android": True,
        "ios": True,
        "automation_readiness": readiness,
        "blocked_reason": blocked,
        "test_type": "Screen Verification",
        "priority": "Medium",
        "automation_feasible": automation_feasible,
        "case_specific_test_data": None,
        "metadata": {
            "element_count": len(actionable),
            "decorative_skipped": sum(1 for el in elements if _is_decorative(el)),
            "missing_locator_count": len(missing_locators),
            "nav_flow_key": flow.flow_key if flow else None,
        },
        "source_trace": (
            f"generated:screens+navflow|screen_id={screen.id}|flow={flow.flow_key if flow else '-'}"
            + (f"|blocked={blocked}" if blocked else "")
        ),
        "element_count": len(actionable),
        "decorative_skipped": sum(1 for el in elements if _is_decorative(el)),
    }


def _locator_refs_for_elements(
    elements: list[Element], verified_keys: set[str]
) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    for el in elements:
        key = _locator_key_for(el)
        refs.append(
            {
                "element_key": el.element_key,
                "locator_key": key,
                "element_id": el.id,
                "name": el.name,
                "type": el.type,
                "verified": key in verified_keys,
            }
        )
    return refs


def _shared_screen_context(
    *,
    screen: Screen,
    elements: list[Element],
    flow: NavFlow | None,
    flow_sequence: int | None,
    verified_keys: set[str],
) -> dict[str, Any]:
    actionable = [el for el in elements if _is_actionable(el)]
    blocked = _hardware_blocked(screen, actionable, flow)
    target = screen.name or screen.screen_code
    return {
        "module": _screen_module(screen),
        "flow_id": flow.flow_key if flow else None,
        "flow_sequence": flow_sequence,
        "target_screen": target,
        "screen_id": screen.id,
        "screen_code": screen.screen_code,
        "blocked_reason": blocked,
        "verified_keys": verified_keys,
        "actionable": actionable,
        "elements": elements,
        "automation_feasible": _automation_feasible_label(
            blocked=blocked,
            missing_locators=[k for k in [_locator_key_for(e) for e in actionable[:40]] if k not in verified_keys],
            actionable_count=len(actionable),
        ),
    }


def build_navigation_candidate(
    *,
    screen: Screen,
    elements: list[Element],
    flows: list[NavFlow],
    screen_by_id: dict[int, Screen],
    case_id: str,
    flow: NavFlow | None,
    flow_sequence: int | None,
    verified_keys: set[str],
) -> dict[str, Any] | None:
    ctx = _shared_screen_context(
        screen=screen,
        elements=elements,
        flow=flow,
        flow_sequence=flow_sequence,
        verified_keys=verified_keys,
    )
    target = ctx["target_screen"]
    nav_lines, nav_struct, clarify = resolve_launch_journey(screen, flows, screen_by_id)
    if not nav_lines and not nav_struct:
        return None
    nav_lines = [*_NAV_PATH_START_STEPS, *(nav_lines or [])[1:]]
    exec_lines = [
        f"Confirm arrival on '{target}' ({screen.screen_code})",
        "Verify back navigation returns to the prior screen in the journey when applicable",
    ]
    expected = [f"Screen '{target}' is reachable via documented navigation path"]
    if clarify:
        expected.append(f"Clarification: {clarify}")
    readiness = "draft|needs_nav_clarification" if clarify else "draft|locators_verified"
    if ctx["blocked_reason"]:
        readiness = "draft|hardware_blocked"
    actionable = ctx["actionable"]
    locator_keys = list(dict.fromkeys(_locator_key_for(el) for el in actionable[:40]))
    inv_ids = [f"navigation:{screen.id}:journey"]
    for f in flows:
        payload = _loads(f.steps_json)
        if isinstance(payload, dict) and payload.get("superseded_by"):
            continue
        if f.from_screen_id is not None and f.to_screen_id is not None:
            if f.to_screen_id == screen.id:
                inv_ids.append(f"navigation:{screen.id}:incoming:{f.id}")
            if f.from_screen_id == screen.id:
                inv_ids.append(f"navigation:{screen.id}:outgoing:{f.id}")
    return {
        "case_id": case_id,
        "category": "navigation",
        "inventory_item_id": f"navigation:{screen.id}:journey",
        "inventory_item_ids": inv_ids,
        "module": ctx["module"],
        "flow_id": ctx["flow_id"],
        "flow_sequence": flow_sequence,
        "target_screen": target,
        "screen_id": screen.id,
        "screen_code": screen.screen_code,
        "title": f"Navigate to {target} from app launch",
        "preconditions": f"App installed; cold start available; documented nav_flows path to '{target}'.",
        "navigation_steps": nav_lines,
        "navigation_steps_structured": nav_struct,
        "execution_steps": exec_lines,
        "expected_results": expected,
        "expected_screens": [screen.screen_code],
        "actions": [{"kind": "navigate", "target_screen_id": screen.id, "steps": nav_struct}],
        "assertions": [{"kind": "screen_visible", "screen_code": screen.screen_code}],
        "required_locator_keys": locator_keys,
        "locator_refs": _locator_refs_for_elements(actionable[:40], verified_keys),
        "android": True,
        "ios": True,
        "automation_readiness": readiness,
        "blocked_reason": ctx["blocked_reason"],
        "clarification_required": clarify,
        "test_type": "Navigation",
        "priority": "High",
        "automation_feasible": ctx["automation_feasible"],
        "case_specific_test_data": None,
        "metadata": {"category": "navigation", "nav_step_count": len(nav_lines)},
        "source_trace": f"generated:nav|screen_id={screen.id}|flow={ctx['flow_id'] or '-'}",
        "element_count": len(ctx["actionable"]),
        "decorative_skipped": sum(1 for el in elements if _is_decorative(el)),
    }


def build_functional_candidate(
    *,
    screen: Screen,
    elements: list[Element],
    case_id: str,
    flow: NavFlow | None,
    flow_sequence: int | None,
    verified_keys: set[str],
    flows: list[NavFlow],
    screen_by_id: dict[int, Screen],
) -> dict[str, Any] | None:
    ctx = _shared_screen_context(
        screen=screen,
        elements=elements,
        flow=flow,
        flow_sequence=flow_sequence,
        verified_keys=verified_keys,
    )
    actionable = ctx["actionable"]
    if not actionable:
        return None
    ranked = sorted(
        actionable,
        key=lambda el: (
            0
            if (el.type or "").lower()
            in {"button", "input", "toggle", "checkbox", "link", "tab", "dropdown", "list_item", "gesture_region"}
            else 1,
            (el.name or el.element_key or ""),
        ),
    )
    locator_keys = list(dict.fromkeys(_locator_key_for(el) for el in ranked))
    missing = [k for k in locator_keys if k not in verified_keys]
    target = ctx["target_screen"]
    nav_lines, nav_struct, _ = resolve_launch_journey(screen, flows, screen_by_id)
    if not nav_lines:
        nav_lines = _fallback_nav_lines(screen)
    else:
        nav_lines = [*_NAV_PATH_START_STEPS, *nav_lines[1:]]
    exec_lines: list[str] = [f"Confirm screen '{target}' is displayed"]
    expected: list[str] = [f"Target screen '{target}' is visible and interactive"]
    actions: list[dict[str, Any]] = []
    assertions: list[dict[str, Any]] = []
    test_data: dict[str, Any] | None = None
    for el in ranked:
        label = (el.name or el.element_key or "element").strip()
        et = (el.type or "element").strip().lower()
        key = _locator_key_for(el)
        if et in {"button", "link", "tab", "navigation", "list_item"}:
            exec_lines.append(f"Tap '{label}' ({et}) and verify UI response")
            expected.append(f"'{label}' interaction behaves as documented")
            actions.append({"kind": "tap", "element_key": el.element_key, "locator_key": key})
            assertions.append({"kind": "enabled", "locator_key": key})
        elif et in {"toggle", "checkbox"}:
            exec_lines.append(f"Toggle '{label}' ({et}) and verify state change")
            expected.append(f"'{label}' toggles state as documented")
            actions.append({"kind": "toggle", "element_key": el.element_key, "locator_key": key})
            assertions.append({"kind": "enabled", "locator_key": key})
        elif et == "dropdown":
            exec_lines.append(f"Open dropdown '{label}' and select an option")
            expected.append(f"Dropdown '{label}' displays selectable options")
            actions.append({"kind": "select", "element_key": el.element_key, "locator_key": key})
            assertions.append({"kind": "enabled", "locator_key": key})
        elif et == "gesture_region":
            exec_lines.append(f"Swipe on '{label}' gesture region")
            expected.append(f"Gesture on '{label}' responds as documented")
            actions.append({"kind": "swipe", "element_key": el.element_key, "locator_key": key, "direction": "left"})
            assertions.append({"kind": "visible", "locator_key": key})
        elif et == "input":
            exec_lines.append(f"Enter sample text into '{label}' and verify acceptance")
            expected.append(f"Input '{label}' accepts entry")
            actions.append({"kind": "type", "element_key": el.element_key, "locator_key": key, "sample": "automation@test.example"})
            assertions.append({"kind": "editable", "locator_key": key})
            test_data = test_data or {"valid_sample": "automation@test.example", "invalid_sample": "", "boundary_max": "a" * 255}
        elif et == "validation":
            exec_lines.append(f"Trigger validation on '{label}' with invalid input when applicable")
            assertions.append({"kind": "validation_message", "locator_key": key})
        else:
            copy = (el.expected_copy or "").strip()
            if copy:
                exec_lines.append(f"Assert '{label}' displays expected text '{copy}'")
                expected.append(f"'{label}' displays '{copy}'")
                assertions.append({"kind": "text", "locator_key": key, "expected_copy": copy})
            else:
                exec_lines.append(f"Assert '{label}' ({et}) is visible")
                expected.append(f"'{label}' is visible")
                assertions.append({"kind": "visible", "locator_key": key})
    blocked = ctx["blocked_reason"]
    readiness = "draft|hardware_blocked" if blocked else ("draft|needs_locators" if missing else "draft|locators_verified")
    return {
        "case_id": case_id,
        "category": "functional",
        "inventory_item_id": f"functional:{screen.id}",
        "inventory_item_ids": [f"functional:{screen.id}:el:{el.id}" for el in ranked],
        "module": ctx["module"],
        "flow_id": ctx["flow_id"],
        "flow_sequence": flow_sequence,
        "target_screen": target,
        "screen_id": screen.id,
        "screen_code": screen.screen_code,
        "title": f"Verify interactive elements on {target}",
        "preconditions": f"App installed; user can reach '{target}' via documented navigation.",
        "navigation_steps": nav_lines,
        "navigation_steps_structured": nav_struct,
        "execution_steps": exec_lines,
        "expected_results": expected,
        "expected_screens": [screen.screen_code],
        "actions": actions,
        "assertions": assertions,
        "required_locator_keys": locator_keys,
        "locator_refs": _locator_refs_for_elements(ranked, verified_keys),
        "android": True,
        "ios": True,
        "automation_readiness": readiness,
        "blocked_reason": blocked,
        "test_type": "Screen Verification",
        "priority": "Medium",
        "automation_feasible": ctx["automation_feasible"],
        "case_specific_test_data": test_data,
        "metadata": {"category": "functional", "missing_locator_count": len(missing)},
        "source_trace": f"generated:functional|screen_id={screen.id}",
        "element_count": len(actionable),
        "decorative_skipped": sum(1 for el in elements if _is_decorative(el)),
    }


def build_ui_candidate(
    *,
    screen: Screen,
    elements: list[Element],
    case_id: str,
    flow: NavFlow | None,
    flow_sequence: int | None,
    verified_keys: set[str],
    flows: list[NavFlow],
    screen_by_id: dict[int, Screen],
) -> dict[str, Any] | None:
    visible = [el for el in elements if not _is_decorative(el) or (el.name or el.expected_copy)]
    if not visible:
        return None
    ctx = _shared_screen_context(
        screen=screen,
        elements=elements,
        flow=flow,
        flow_sequence=flow_sequence,
        verified_keys=verified_keys,
    )
    nav_lines, nav_struct, _ = resolve_launch_journey(screen, flows, screen_by_id)
    if not nav_lines:
        nav_lines = _fallback_nav_lines(screen)
    else:
        nav_lines = [*_NAV_PATH_START_STEPS, *nav_lines[1:]]
    target = ctx["target_screen"]
    exec_lines = [f"Confirm screen '{target}' layout is displayed"]
    expected = [f"Documented UI elements on '{target}' match design evidence"]
    assertions: list[dict[str, Any]] = []
    clarify_parts: list[str] = []
    for el in visible:
        label = (el.name or el.element_key or "element").strip()
        et = (el.type or "element").strip().lower()
        key = _locator_key_for(el)
        copy = (el.expected_copy or "").strip()
        appium_ok = et in ACTIONABLE_TYPES and key in verified_keys
        if appium_ok:
            exec_lines.append(f"[Appium] Assert '{label}' visible via locator '{key}'")
            assertions.append({"kind": "visible", "locator_key": key, "method": "appium"})
        elif copy:
            exec_lines.append(f"[Appium/manual] Assert text '{copy}' for '{label}' when locators verified")
            assertions.append({"kind": "text", "locator_key": key, "expected_copy": copy, "method": "appium_or_manual"})
        else:
            exec_lines.append(f"[Visual/manual] Verify '{label}' ({et}) appearance")
            assertions.append({"kind": "visual_check", "element_key": el.element_key, "locator_key": key, "method": "visual"})
            clarify_parts.append(label)
    clarify = None
    if clarify_parts:
        clarify = f"Visual/manual checks for: {', '.join(clarify_parts[:8])}"
    locator_keys = list(
        dict.fromkeys(_locator_key_for(el) for el in visible if _is_actionable(el))
    )
    return {
        "case_id": case_id,
        "category": "ui",
        "inventory_item_id": f"ui:{screen.id}",
        "inventory_item_ids": [f"ui:{screen.id}:el:{el.id}" for el in visible],
        "module": ctx["module"],
        "flow_id": ctx["flow_id"],
        "flow_sequence": flow_sequence,
        "target_screen": target,
        "screen_id": screen.id,
        "screen_code": screen.screen_code,
        "title": f"Verify UI presentation on {target}",
        "preconditions": f"App installed; reach '{target}' via documented navigation.",
        "navigation_steps": nav_lines,
        "navigation_steps_structured": nav_struct,
        "execution_steps": exec_lines,
        "expected_results": expected,
        "expected_screens": [screen.screen_code],
        "actions": [],
        "assertions": assertions,
        "required_locator_keys": locator_keys,
        "locator_refs": _locator_refs_for_elements(visible[:30], verified_keys),
        "android": True,
        "ios": True,
        "automation_readiness": (
            "draft|needs_locators"
            if any(k not in verified_keys for k in locator_keys)
            else ("draft|locators_verified" if locator_keys else "draft|visual_checks")
        ),
        "blocked_reason": ctx["blocked_reason"],
        "clarification_required": clarify,
        "test_type": "UI Verification",
        "priority": "Medium",
        "automation_feasible": (
            "N/A"
            if not locator_keys
            else ("Yes — pending locators" if any(k not in verified_keys for k in locator_keys) else "Yes")
        ),
        "case_specific_test_data": None,
        "metadata": {"category": "ui", "visual_check_count": len(clarify_parts)},
        "source_trace": f"generated:ui|screen_id={screen.id}",
        "element_count": len(visible),
        "decorative_skipped": sum(1 for el in elements if _is_decorative(el)),
    }


def build_additional_candidate(
    *,
    screen: Screen,
    elements: list[Element],
    case_id: str,
    flow: NavFlow | None,
    flow_sequence: int | None,
    verified_keys: set[str],
    flows: list[NavFlow],
    screen_by_id: dict[int, Screen],
) -> dict[str, Any] | None:
    """Pos/neg/boundary/edge/interruption/permission/platform draft for a screen."""
    ctx = _shared_screen_context(
        screen=screen,
        elements=elements,
        flow=flow,
        flow_sequence=flow_sequence,
        verified_keys=verified_keys,
    )
    actionable = ctx["actionable"]
    if not actionable and not elements:
        return None
    nav_lines, nav_struct, clarify = resolve_launch_journey(screen, flows, screen_by_id)
    if not nav_lines:
        nav_lines = _fallback_nav_lines(screen)
    else:
        nav_lines = [*_NAV_PATH_START_STEPS, *nav_lines[1:]]
    target = ctx["target_screen"]
    blob = " ".join(filter(None, [screen.name, screen.screen_code])).lower()
    inputs = [
        el
        for el in actionable
        if (el.type or "").lower() == "input" or (el.element_key or "").endswith("_input")
    ]
    submit_btns = [
        el
        for el in actionable
        if (el.type or "").lower() in {"button", "link"}
        and any(tok in (el.element_key or el.name or "").lower() for tok in ("submit", "login", "signup", "continue", "next", "save", "pay", "btn"))
    ]
    error_els = [el for el in elements if "error" in (el.element_key or el.name or "").lower()]
    scenarios: list[tuple[str, str, list[str], list[str]]] = [
        (
            "positive",
            f"Additional positive path on {target}",
            [f"Complete happy-path interactions on '{target}' using documented controls"],
            [f"'{target}' accepts valid input / primary action without error"],
        ),
        (
            "negative",
            f"Additional negative / invalid path on {target}",
            [
                f"Attempt invalid or empty input on '{target}' where inputs exist",
                "Verify expected error message is displayed",
                f"Confirm destination screen remains '{target}' and no unintended navigation occurs (Approved Knowledge Base Rule)",
            ],
            [
                f"Expected error message is shown and destination remains on '{target}' with no unintended navigation (Approved Knowledge Base Rule)"
            ],
        ),
        (
            "boundary",
            f"Additional boundary values on {target}",
            [f"Exercise min/max/empty boundary values on inputs for '{target}'"],
            ["Boundary values behave per design evidence (no invented limits)"],
        ),
        (
            "edge",
            f"Additional edge / alternate state on {target}",
            [f"Reach alternate State frame evidence for '{target}' when present"],
            ["Alternate state matches Figma State/* evidence"],
        ),
        (
            "interruption",
            f"Additional interruption recovery on {target}",
            [
                f"From '{target}', background/foreground or overlay dismiss if applicable",
                "Confirm screen state recovers without invented steps",
            ],
            ["App recovers to a documented screen after interruption"],
        ),
        (
            "permission",
            f"Additional permission handling near {target}",
            [f"If '{target}' implies OS permission, exercise allow/deny only when evidenced"],
            ["Permission prompts follow documented design; otherwise N/A"],
        ),
        (
            "platform",
            f"Additional Android/iOS parity check on {target}",
            [f"Compare documented controls on '{target}' for platform-specific affordances"],
            ["Platform differences flagged only from evidence; no assumed parity"],
        ),
    ]
    # Emit one combined additional case covering applicable sub-kinds (keeps suite size bounded).
    applicable = []
    for kind, title, exec_extra, expected_extra in scenarios:
        if kind == "negative" and not (
            "error" in blob or "invalid" in blob or inputs or any("_error" in (el.element_key or "") for el in elements)
        ):
            # Still include negative as applicable for input screens; skip only when no inputs/errors.
            if not inputs and "error" not in blob:
                continue
        if kind == "boundary" and not inputs:
            continue
        if kind == "permission" and "permission" not in blob:
            continue
        if kind == "edge" and not (screen.name or "").lower().startswith("state/"):
            continue
        applicable.append((kind, title, exec_extra, expected_extra))
    if not applicable:
        applicable = [scenarios[0], scenarios[4], scenarios[6]]  # positive, interruption, platform

    exec_lines: list[str] = [f"Confirm arrival on '{target}'"]
    expected = [f"Additional coverage scenarios exercised for '{target}'"]
    inventory_ids = []
    kinds_hit = []
    structured_actions: list[dict[str, Any]] = []
    structured_assertions: list[dict[str, Any]] = [{"kind": "screen_visible", "screen_code": screen.screen_code}]
    for kind, _title, exec_extra, expected_extra in applicable:
        kinds_hit.append(kind)
        inventory_ids.append(f"additional:{screen.id}:{kind}")
        exec_lines.extend(exec_extra)
        expected.extend(expected_extra)
        if kind == "positive":
            for inp in inputs[:3]:
                structured_actions.append({"kind": "type", "locator_key": _locator_key_for(inp), "sample": "valid.user@example.com"})
            if submit_btns:
                structured_actions.append({"kind": "tap", "locator_key": _locator_key_for(submit_btns[0])})
                structured_assertions.append({"kind": "enabled", "locator_key": _locator_key_for(submit_btns[0])})
        elif kind == "negative":
            for inp in inputs[:3]:
                structured_actions.append({"kind": "type", "locator_key": _locator_key_for(inp), "sample": ""})
            if submit_btns:
                structured_actions.append({"kind": "tap", "locator_key": _locator_key_for(submit_btns[0])})
            for err in error_els[:2]:
                structured_assertions.append({"kind": "error_visible", "locator_key": _locator_key_for(err)})
            structured_assertions.append(
                {
                    "kind": "no_unintended_navigation",
                    "screen_code": screen.screen_code,
                    "screen_name": target,
                    "resolution_source": "Approved Knowledge Base Rule",
                }
            )
        elif kind == "boundary":
            for inp in inputs[:2]:
                structured_actions.append({"kind": "type", "locator_key": _locator_key_for(inp), "sample": "x" * 255, "boundary": "max_length"})
                structured_assertions.append({"kind": "editable", "locator_key": _locator_key_for(inp)})

    locator_keys = list(dict.fromkeys(_locator_key_for(el) for el in actionable))
    return {
        "case_id": case_id,
        "category": "additional",
        "inventory_item_id": f"additional:{screen.id}",
        "inventory_item_ids": inventory_ids or [f"additional:{screen.id}:positive"],
        "module": ctx["module"],
        "flow_id": ctx["flow_id"],
        "flow_sequence": flow_sequence,
        "target_screen": target,
        "screen_id": screen.id,
        "screen_code": screen.screen_code,
        "title": f"Additional coverage on {target} ({', '.join(kinds_hit)})",
        "preconditions": f"App installed; reach '{target}' via documented navigation.",
        "navigation_steps": nav_lines,
        "navigation_steps_structured": nav_struct,
        "execution_steps": exec_lines,
        "expected_results": expected,
        "expected_screens": [screen.screen_code],
        "actions": structured_actions or [{"kind": "additional", "subkinds": kinds_hit}],
        "assertions": structured_assertions,
        "required_locator_keys": locator_keys,
        "locator_refs": _locator_refs_for_elements(actionable[:40], verified_keys),
        "android": True,
        "ios": True,
        "automation_readiness": "draft|needs_locators" if any(k not in verified_keys for k in locator_keys) else "draft|locators_verified",
        "blocked_reason": ctx["blocked_reason"],
        "clarification_required": clarify,
        "test_type": "Additional",
        "priority": "Medium",
        "automation_feasible": ctx["automation_feasible"],
        "case_specific_test_data": None,
        "metadata": {"category": "additional", "subkinds": kinds_hit},
        "source_trace": f"generated:additional|screen_id={screen.id}",
        "element_count": len(actionable),
        "decorative_skipped": sum(1 for el in elements if _is_decorative(el)),
    }


def _category_covered(
    screen: Screen,
    category: str,
    *,
    existing_titles: set[str],
    existing_categories: set[str],
) -> bool:
    target = screen.name or screen.screen_code
    patterns = {
        "navigation": {f"navigate to {target}".lower(), f"verify navigation to {target}".lower()},
        "functional": {
            f"verify interactive elements on {target}".lower(),
            f"verify all documented elements on {target}".lower(),
        },
        "ui": {f"verify ui presentation on {target}".lower()},
        "additional": {f"additional coverage on {target}".lower()},
    }
    if f"{category}:{screen.id}" in existing_categories:
        return True
    for p in patterns.get(category, set()):
        if any(_norm_title(t).startswith(_norm_title(p)) for t in existing_titles):
            return True
        if _norm_title(p) in existing_titles:
            return True
    return False


def generate_candidates(
    db: Session,
    project_id: int,
    *,
    screen_ids: list[int] | None = None,
    limit: int | None = None,
    categories: list[str] | None = None,
    fix_gaps_only: bool = False,
) -> dict[str, Any]:
    """Build automation-focused case drafts. Does not write to DB."""
    existing_ids, existing_titles, screens_with_cases, existing_scenarios = _existing_indexes(
        db, project_id
    )
    existing_count = len(existing_ids)
    active_categories = [c for c in (categories or list(DEFAULT_CATEGORIES)) if c in CATEGORIES]
    if not active_categories:
        active_categories = list(DEFAULT_CATEGORIES)

    if limit is not None and limit <= 0:
        inv = build_coverage_inventory(db, project_id, screen_ids=screen_ids or [])
        return {
            "existing_case_count": existing_count,
            "candidates": [],
            "candidate_count": 0,
            "skipped_existing_title": 0,
            "skipped_existing_screen": 0,
            "skipped_decorative_only": 0,
            "skipped_no_elements": 0,
            "coverage_inventory": inv,
            "coverage_report": build_coverage_report(inv, []),
            "message": "limit=0 — no candidates generated",
        }

    screen_query = select(Screen).where(Screen.project_id == project_id)
    if screen_ids:
        screen_query = screen_query.where(Screen.id.in_(screen_ids))
    screens = list(db.scalars(screen_query).all())
    screens.sort(key=_screen_priority_rank)

    flows = list(
        db.scalars(
            select(NavFlow).where(NavFlow.project_id == project_id).order_by(NavFlow.flow_key)
        ).all()
    )
    all_ids = {s.id for s in screens} | {f.from_screen_id for f in flows if f.from_screen_id} | {
        f.to_screen_id for f in flows if f.to_screen_id
    }
    screen_by_id = {
        int(s.id): s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id, Screen.id.in_(all_ids))).all()
    }

    inventory = build_coverage_inventory(db, project_id, screen_ids=[s.id for s in screens] if screens else (screen_ids or []))

    existing_categories = covered_inventory_ids(db, project_id, {s.id for s in screens})

    elements_by_screen: dict[int, list[Element]] = {s.id: [] for s in screens}
    if screens:
        el_query = select(Element).where(
            Element.project_id == project_id, Element.screen_id.in_([s.id for s in screens])
        )
        for el in db.scalars(el_query.order_by(Element.id)).all():
            elements_by_screen.setdefault(el.screen_id, []).append(el)

    builders = {
        "navigation": build_navigation_candidate,
        "functional": build_functional_candidate,
        "ui": build_ui_candidate,
        "additional": build_additional_candidate,
    }

    next_seq = _next_auto_seq(existing_ids)
    proposed_ids = set(existing_ids)
    proposed_titles: set[str] = set(existing_titles)
    candidates: list[dict[str, Any]] = []
    duplicate_titles: list[str] = []
    skipped_title = 0
    skipped_screen = 0
    skipped_decorative = 0
    skipped_empty = 0
    skipped_gap = 0

    for screen in screens:
        if limit is not None and len(candidates) >= limit:
            break

        elements = elements_by_screen.get(screen.id, [])
        if not elements:
            skipped_empty += 1
            continue

        actionable = [el for el in elements if _is_actionable(el)]
        target = screen.name or screen.screen_code

        flow, sequence = _pick_flow_for_screen(screen, flows, screen_by_id)
        verified = _verified_locator_keys(db, project_id, screen.id)

        for cat in active_categories:
            if limit is not None and len(candidates) >= limit:
                break
            if fix_gaps_only and _category_covered(
                screen, cat, existing_titles=existing_titles, existing_categories=existing_categories
            ):
                skipped_gap += 1
                continue
            if not screen_ids:
                if _norm_title(target) in existing_scenarios or _norm_title(screen.screen_code) in existing_scenarios:
                    skipped_screen += 1
                    continue
                if screen.id in screens_with_cases and cat == "functional":
                    skipped_screen += 1
                    continue

            builder = builders[cat]
            while True:
                case_id = f"{CASE_PREFIX}-{next_seq:04d}"
                next_seq += 1
                if case_id not in proposed_ids:
                    break
            draft = builder(
                screen=screen,
                elements=elements,
                case_id=case_id,
                flow=flow,
                flow_sequence=sequence,
                verified_keys=verified,
                flows=flows,
                screen_by_id=screen_by_id,
            )
            if not draft:
                if cat == "functional" and not actionable:
                    skipped_decorative += 1
                proposed_ids.discard(case_id)
                continue
            nt = _norm_title(draft.get("title"))
            if nt in proposed_titles:
                duplicate_titles.append(draft.get("title") or case_id)
                skipped_title += 1
                proposed_ids.discard(case_id)
                continue
            proposed_ids.add(case_id)
            proposed_titles.add(nt)
            candidates.append(draft)

        if not actionable and not any(c["screen_id"] == screen.id for c in candidates):
            skipped_decorative += 1

    _apply_nav_path_templates(db, project_id, candidates)
    coverage_report = build_coverage_report(inventory, candidates, duplicate_titles=duplicate_titles)
    return {
        "existing_case_count": existing_count,
        "candidates": candidates,
        "candidate_count": len(candidates),
        "skipped_existing_title": skipped_title,
        "skipped_existing_screen": skipped_screen,
        "skipped_decorative_only": skipped_decorative,
        "skipped_no_elements": skipped_empty,
        "skipped_gaps_already_covered": skipped_gap,
        "coverage_inventory": inventory,
        "coverage_report": coverage_report,
        "message": (
            f"Generated {len(candidates)} draft candidate(s) "
            f"({','.join(active_categories)}); existing suite cases={existing_count}"
        ),
    }


def _steps_text(candidate: dict[str, Any]) -> str:
    parts: list[str] = []
    nav = candidate.get("navigation_steps") or []
    exe = candidate.get("execution_steps") or []
    if nav:
        parts.append("Navigation:")
        parts.append(_format_numbered([str(x) for x in nav]))
    if exe:
        if parts:
            parts.append("")
        parts.append("Execution:")
        parts.append(_format_numbered([str(x) for x in exe]))
    return "\n".join(parts)


def _expected_text(candidate: dict[str, Any]) -> str:
    results = _format_numbered([str(x) for x in (candidate.get("expected_results") or [])])
    nav = candidate.get("expected_navigation") or []
    if not nav:
        return results
    return (
        "Navigation path (NAV-PATH-001):\n"
        + _format_numbered([str(x) for x in nav])
        + "\n\nTest results:\n"
        + results
    )


def insert_candidates(
    db: Session,
    project_id: int,
    candidates: list[dict[str, Any]],
) -> dict[str, Any]:
    """INSERT only case_ids that do not already exist. Never updates existing rows."""
    if not candidates:
        return {"inserted": 0, "skipped_existing": 0, "inserted_case_ids": []}

    existing = {
        str(cid)
        for cid in db.scalars(
            select(TestCase.case_id).where(TestCase.project_id == project_id)
        ).all()
        if cid
    }

    inserted_ids: list[str] = []
    skipped = 0
    max_serial = db.scalar(
        select(func.max(TestCase.serial_no)).where(TestCase.project_id == project_id)
    ) or 0

    for cand in candidates:
        case_id = str(cand.get("case_id") or "").strip()
        if not case_id:
            continue
        if case_id in existing:
            skipped += 1
            continue
        # Hard guard: never touch SENSE-* via this path (should not be proposed, but belt+suspenders).
        if case_id.upper().startswith("SENSE-"):
            skipped += 1
            continue

        max_serial += 1
        row = TestCase(
            project_id=project_id,
            case_id=case_id,
            module=cand.get("module"),
            scenario=cand.get("target_screen"),
            title=cand.get("title"),
            preconditions=cand.get("preconditions"),
            steps=_steps_text(cand),
            test_data=_test_data_for_insert(cand),
            expected_result=_expected_text(cand),
            test_type=cand.get("test_type") or "Screen Verification",
            priority=cand.get("priority") or "Medium",
            automation_tag=_automation_tag_for(
                cand.get("automation_feasible"), cand.get("blocked_reason")
            ),
            dfd_reference=cand.get("flow_id"),
            figma_reference=cand.get("screen_code"),
            scope=cand.get("blocked_reason"),
            automation_readiness=cand.get("automation_readiness"),
            source_trace=cand.get("source_trace"),
            serial_no=max_serial,
            dfd_order=cand.get("flow_sequence"),
            screen_id=cand.get("screen_id"),
            is_e2e_flow=False,
            android_status="pending" if cand.get("android", True) else "skipped",
            ios_status="pending" if cand.get("ios", True) else "skipped",
            has_script=False,
        )
        db.add(row)
        existing.add(case_id)
        inserted_ids.append(case_id)

    nav_path_result: dict[str, Any] | None = None
    if inserted_ids:
        db.commit()
        from app.services.navigation_completeness import apply_nav_path_rule

        nav_path_result = apply_nav_path_rule(
            db,
            project_id,
            case_ids=inserted_ids,
            create_clarifications=False,
            regenerate_scripts=False,
            actor="test_generator",
        )
    return {
        "nav_path": (
            {k: nav_path_result[k] for k in ("rule", "after", "corrected_case_ids", "blocked")}
            if nav_path_result
            else None
        ),
        "inserted": len(inserted_ids),
        "skipped_existing": skipped,
        "inserted_case_ids": inserted_ids,
    }


def generate_test_cases(
    db: Session,
    project_id: int,
    *,
    dry_run: bool = True,
    screen_ids: list[int] | None = None,
    limit: int | None = None,
    categories: list[str] | None = None,
    fix_gaps_only: bool = False,
) -> dict[str, Any]:
    """Public entry: preview (default) or additive insert of generated drafts."""
    effective_limit = limit
    if not dry_run and effective_limit is None:
        effective_limit = DEFAULT_INSERT_LIMIT
    built = generate_candidates(
        db,
        project_id,
        screen_ids=screen_ids,
        limit=effective_limit,
        categories=categories,
        fix_gaps_only=fix_gaps_only,
    )
    result: dict[str, Any] = {
        "dry_run": dry_run,
        "project_id": project_id,
        **built,
        "inserted": 0,
        "skipped_existing": 0,
        "inserted_case_ids": [],
    }
    if dry_run:
        result["message"] = (
            f"Dry-run preview: {built['candidate_count']} candidate(s); "
            f"existing cases unchanged ({built['existing_case_count']})"
        )
        return result

    insert_info = insert_candidates(db, project_id, built["candidates"])
    result.update(insert_info)
    # Re-count after insert for confirmation.
    result["existing_case_count"] = (
        db.scalar(select(func.count()).select_from(TestCase).where(TestCase.project_id == project_id))
        or 0
    )
    # Post-insert coverage (test-design coverage vs inventory — not automation readiness).
    post_inv = build_coverage_inventory(
        db, project_id, screen_ids=screen_ids or [c.get("screen_id") for c in built["candidates"] if c.get("screen_id")]
    )
    result["coverage_inventory"] = post_inv
    result["coverage_report"] = build_coverage_report(post_inv, built["candidates"], duplicate_titles=[])
    result["message"] = (
        f"Inserted {insert_info['inserted']} new draft case(s); "
        f"skipped_existing={insert_info['skipped_existing']}; "
        f"suite now {result['existing_case_count']} case(s)"
    )
    return result


def approve_test_cases(
    db: Session,
    project_id: int,
    *,
    case_ids: list[str] | None = None,
    approve_all_drafts: bool = False,
    status: str = "approved",
    user_email: str | None = None,
    admin_override_nav_path: bool = False,
) -> dict[str, Any]:
    """Approve/reject/reset test cases for a project without overwriting test content or IDs.

    NAV-PATH-001 strict approval gate: cases whose navigation path is incomplete or blocked by pending
    QA clarifications are not approved. admin_override_nav_path (platform administrators only, enforced
    by the API) lets blocked-by-QA cases through with a warning; incomplete cases are never approved.
    """
    from datetime import datetime, timezone

    from app.services.navigation_completeness import (
        STATUS_BLOCKED,
        STATUS_INCOMPLETE,
        build_nav_path_context,
        ensure_launch_screen_clarification,
        validate_case,
    )

    normalized = (status or "approved").strip().lower()
    if normalized not in {"approved", "rejected", "draft"}:
        raise ValueError("status must be 'approved', 'rejected', or 'draft'")

    stmt = select(TestCase).where(TestCase.project_id == project_id)
    if approve_all_drafts:
        stmt = stmt.where((TestCase.approval_status.is_(None)) | (TestCase.approval_status == "draft"))
    elif case_ids:
        stmt = stmt.where(TestCase.case_id.in_(case_ids))
    else:
        return {"updated": 0, "status": normalized, "case_ids": [], "message": "No test cases selected"}

    rows = list(db.scalars(stmt).all())
    now = datetime.now(timezone.utc) if normalized == "approved" else None
    updated_ids: list[str] = []
    nav_rejected: list[dict[str, Any]] = []
    nav_warnings: list[dict[str, Any]] = []
    nav_ctx = build_nav_path_context(db, project_id) if normalized == "approved" and rows else None
    launch_question = ensure_launch_screen_clarification(db, nav_ctx) if nav_ctx is not None else None
    for row in rows:
        if nav_ctx is not None:
            v = validate_case(nav_ctx, row)
            if v["status"] == STATUS_INCOMPLETE or (v["status"] == STATUS_BLOCKED and not admin_override_nav_path):
                refs = ", ".join(f"QA-{c:04d}" for c in v["blocking_clarification_ids"])
                reasons = list(v["missing"]) or [
                    (
                        "Launch screen not confirmed — answer and approve "
                        f"{refs or 'the launch-screen question'} on the QA Clarifications page"
                        if g["gap"] == "launch_screen"
                        else f"Navigation path blocked by pending QA clarification ({g['gap'].replace('_', ' ')})"
                        + (f": {refs}" if refs else "")
                    )
                    for g in v["blocking_gaps"]
                ]
                nav_rejected.append(
                    {
                        "case_id": row.case_id,
                        "nav_path_status": v["status"],
                        "reasons": reasons,
                        "blocking_clarification_ids": v["blocking_clarification_ids"],
                    }
                )
                continue
            if v["status"] == STATUS_BLOCKED:
                nav_warnings.append(
                    {
                        "case_id": row.case_id,
                        "nav_path_status": v["status"],
                        "reasons": [g["gap"] for g in v["blocking_gaps"]],
                        "blocking_clarification_ids": v["blocking_clarification_ids"],
                    }
                )
        row.approval_status = normalized
        row.approved_by = user_email if normalized in {"approved", "rejected"} else None
        row.approved_at = now
        updated_ids.append(row.case_id)
    if updated_ids or launch_question is not None:
        db.commit()
    message = f"Updated {len(updated_ids)} test case(s) to '{normalized}'"
    if nav_rejected:
        message += (
            f"; NAV-PATH-001 rejected {len(nav_rejected)} case(s) whose launch-to-target navigation is "
            "incomplete or blocked by pending QA clarifications"
        )
    if nav_warnings:
        message += (
            f"; admin override: {len(nav_warnings)} case(s) approved while blocked by QA — still blocked "
            "from scripts/execution"
        )
    return {
        "updated": len(updated_ids),
        "status": normalized,
        "case_ids": updated_ids,
        "message": message,
        "nav_path_rejected": nav_rejected,
        "nav_path_warnings": nav_warnings,
    }
