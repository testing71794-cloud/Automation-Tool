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
# Never generate speculative 'additional' bundles by default; focus on evidence-backed navigation, functional, and UI cases.
DEFAULT_CATEGORIES: tuple[str, ...] = ("navigation", "functional", "ui", "additional")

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


def _screen_label(screen: Screen) -> str:
    """Stable, human-readable screen label; includes screen_code when it differs from name.

    Duplicate display names (common in Figma exports) must not collapse into one title, or
    Convert Selected Screens skips every later screen as ``skipped_existing_title``.
    """
    name = (screen.name or "").strip()
    code = (screen.screen_code or "").strip()
    if name and code and _norm_title(name) != _norm_title(code):
        return f"{name} [{code}]"
    return name or code or f"screen:{screen.id}"


def _screen_prefix(screen: Screen) -> str:
    code = (screen.screen_code or "").strip().upper()
    return code.split("_", 1)[0] if code else ""


def _screen_priority_rank(screen: Screen) -> tuple[int, int, int, str, int]:
    if screen.flow_order is not None:
        return (
            0,
            int(screen.flow_order),
            int(screen.screen_order) if screen.screen_order is not None else 9999,
            (screen.screen_code or ""),
            screen.id,
        )
    prefix = _screen_prefix(screen)
    try:
        band = _PRIORITY_PREFIX_ORDER.index(prefix)
    except ValueError:
        band = len(_PRIORITY_PREFIX_ORDER)
    return (1, band, 0, (screen.screen_code or ""), screen.id)


def _fallback_nav_lines(screen: Screen) -> list[str]:
    """Start of every NAV-PATH-001 path; intermediate screens are filled by _apply_nav_path_templates."""
    return list(_NAV_PATH_START_STEPS)


def _apply_nav_path_templates(db: Session, project_id: int, candidates: list[dict[str, Any]]) -> None:
    """NAV-PATH-001: replace candidate navigation with the confirmed launch-to-target path (or a blocked marker).

    TC-SEQ-001: candidates are then emitted in navigation-sequence order (screen position along the launch
    tree; within a screen UI → navigation → functional → additional).
    """
    from app.services.navigation_completeness import resolve_screen_nav_path
    from app.services.test_case_sequence import build_sequence_context

    if not candidates:
        return
    ctx = build_sequence_context(db, project_id)
    seq_screens = ctx["sequence"]["screens"]
    cat_rank = {"ui": 0, "navigation": 1, "functional": 2, "additional": 3}
    original = {id(c): i for i, c in enumerate(candidates)}
    candidates.sort(
        key=lambda c: (
            (seq_screens.get(c.get("screen_id")) or {}).get("position", 10**6),
            cat_rank.get(str(c.get("category") or ""), 4),
            original[id(c)],
        )
    )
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
            if cand["category"] == "navigation":
                for step in info["steps"]:
                    flow_id = step.get("flow_id")
                    if flow_id and step.get("from_screen_id") and step.get("to_screen_id"):
                        cand["inventory_item_ids"].extend([
                            f"navigation:{step['from_screen_id']}:outgoing:{flow_id}",
                            f"navigation:{step['to_screen_id']}:incoming:{flow_id}",
                        ])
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
        cand["automation_feasible"] = "No — navigation clarification required"
        meta["clarification_required"] = True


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
    if isinstance(data, dict) and any(
        k in data
        for k in (
            "category",
            "actions",
            "assertions",
            "navigation_path",
            "navigation_steps_structured",
            "required_locator_keys",
        )
    ):
        return data
    return None


def _automation_tag_for(feasible: str | None, blocked: str | None) -> str:
    if blocked:
        return "Manual"
    label = (feasible or "Yes").lower()
    if label.startswith("no"):
        return "Manual"
    return "Generated"


def _screen_module(screen: Screen) -> str:
    from app.services.screen_naming import classify_screen_name, read_naming_from_fingerprint
    stored = read_naming_from_fingerprint(screen.fingerprint)
    if stored.get("functional_module") and stored.get("module_status") == "confirmed":
        return str(stored["functional_module"])
    return str(classify_screen_name(screen.name or screen.screen_code,
                                    page_name=stored.get("page_name"))["functional_module"])


def _is_decorative(el: Element) -> bool:
    from app.services.figma_locator_sync import extract_exact_figma_locator
    if extract_exact_figma_locator(el):
        return False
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


def _real_figma_locator_keys(elements: list[Element]) -> list[str]:
    """Return ONLY real extracted Figma/developer locator IDs — never fabricate slugified element keys."""
    from app.services.figma_locator_sync import extract_exact_figma_locator

    out: list[str] = []
    seen: set[str] = set()
    for el in elements:
        exact = extract_exact_figma_locator(el)
        if not exact:
            continue
        key = (el.element_key or exact[1] or "").strip()
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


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
) -> tuple[set[str], set[str], set[int], set[str], dict[int, set[str]]]:
    rows = db.execute(
        select(TestCase.case_id, TestCase.title, TestCase.screen_id, TestCase.scenario).where(
            TestCase.project_id == project_id
        )
    ).all()
    case_ids = {str(r[0]) for r in rows if r[0]}
    titles = {_norm_title(r[1]) for r in rows if r[1]}
    scenarios = {_norm_title(r[3]) for r in rows if r[3]}
    titles_by_screen: dict[int, set[str]] = {}
    # Also index scenario / screen-name style titles for dedupe.
    for r in rows:
        if r[3]:
            titles.add(_norm_title(f"Verify interactive elements on {r[3]}"))
            titles.add(_norm_title(f"Verify all documented elements on {r[3]}"))
        if r[2] is not None:
            sid = int(r[2])
            bucket = titles_by_screen.setdefault(sid, set())
            if r[1]:
                bucket.add(_norm_title(r[1]))
            if r[3]:
                bucket.add(_norm_title(f"Verify interactive elements on {r[3]}"))
                bucket.add(_norm_title(f"Verify all documented elements on {r[3]}"))
    screen_ids_covered = {int(r[2]) for r in rows if r[2] is not None}
    return case_ids, titles, screen_ids_covered, scenarios, titles_by_screen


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
    locator_keys = _real_figma_locator_keys(ranked[:40])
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
    target = _screen_label(screen)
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
    # NAV-PATH-001: missing/ambiguous launch path → draft marked clarification_required
    # (never skip the navigation case; never invent intermediate steps).
    if not nav_lines and not nav_struct:
        nav_lines = _fallback_nav_lines(screen)
        nav_struct = []
        clarify = clarify or (
            "No launch→target path in nav_flows graph or DFD steps for this screen."
        )
    else:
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
    locator_keys = _real_figma_locator_keys(actionable[:40])
    inv_ids = [f"navigation:{screen.id}:journey"]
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
    locator_keys = _real_figma_locator_keys(ranked)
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

    # Prefer source-backed native Figma prototype transitions over speculative grouped heuristics.
    confirmed_reactions: list[tuple[NavFlow, dict[str, Any], Screen]] = []
    for f in flows:
        if f.from_screen_id != screen.id or f.to_screen_id is None:
            continue
        st = _loads(f.steps_json)
        if not isinstance(st, dict) or st.get("superseded_by"):
            continue
        if st.get("evidence") not in {"figma_reaction", "visual_navigation_route"}:
            continue
        dst = screen_by_id.get(int(f.to_screen_id))
        if dst is not None and dst.id != screen.id:
            confirmed_reactions.append((f, st, dst))

    if confirmed_reactions:
        for f, st, dst in confirmed_reactions:
            trig = st.get("trigger") if isinstance(st.get("trigger"), dict) else {}
            ttype = str(trig.get("type") or "").upper()
            raw_name = (trig.get("name") or trig.get("label") or st.get("connector_name") or "").strip()
            clean_name = re.sub(r"^prototype\s*[·:\-/]\s*", "", raw_name, flags=re.IGNORECASE).strip()
            dst_label = _screen_label(dst)
            direction = None
            if ttype == "AFTER_TIMEOUT":
                exec_lines.append(f"Wait for automatic transition on '{target}' (Figma after-timeout)")
                expected.append(f"App automatically navigates from '{target}' to '{dst_label}'")
            elif ttype in {"DRAG", "ON_DRAG", "SWIPE", "ON_SWIPE"}:
                direction = (trig.get("direction") or st.get("direction") or "").lower()
                if not direction and clean_name:
                    m_dir = re.search(r"\bswipe\s+(left|right|up|down)\b", clean_name, re.IGNORECASE)
                    direction = m_dir.group(1).lower() if m_dir else ""
                act_desc = f"Swipe {direction}" if direction else f"Perform gesture '{clean_name or 'drag'}'"
                exec_lines.append(f"{act_desc} on '{target}'")
                expected.append(f"App navigates from '{target}' to '{dst_label}'")
            else:
                act_label = clean_name or trig.get("locatorId") or "navigation control"
                exec_lines.append(f"Trigger '{act_label}' on '{target}' (source: {st.get('evidence')})")
                expected.append(f"App navigates from '{target}' to '{dst_label}'")
            actions.append(
                {
                    "kind": "verify_figma_transition",
                    "flow_id": f.id,
                    "trigger_type": ttype or None,
                    "trigger_name": clean_name or None,
                    "trigger_node_id": trig.get("nodeId"),
                    "locator_key": trig.get("locatorId"),
                    "direction": direction,
                    "timeout_ms": trig.get("timeout"),
                    "destination_screen_id": dst.id,
                    "destination_screen_code": dst.screen_code,
                    "evidence": st.get("evidence"),
                }
            )
            assertions.append({"kind": "screen_visible", "screen_code": dst.screen_code})
    else:
        from app.services.figma_screen_evidence import (
            extract_screen_design_evidence,
            format_test_data_summary,
        )

        ev = extract_screen_design_evidence(screen, elements)
        summary_td = format_test_data_summary(ev)
        if ev.get("is_error_screen") and summary_td.get("expected_validation_message"):
            val_msg = summary_td["expected_validation_message"]
            exec_lines.append(f"Verify error state '{target}' displays validation message '{val_msg}'")
            expected.append(f"Validation message '{val_msg}' is displayed on '{target}'")
            for rule in summary_td.get("expected_button_states") or []:
                exec_lines.append(f"Verify button state per Figma design note: {rule}")
                expected.append(rule)
            actions.append({"kind": "verify_validation_state", "screen_code": screen.screen_code, "evidence": "figma_screen_elements"})
            assertions.append({"kind": "validation_message", "expected_copy": val_msg})
            test_data = summary_td
        else:
            controls = ev.get("visible_controls") or []
            labels = list(dict.fromkeys((c.get("copy") or c.get("name") or "").strip() for c in controls if (c.get("copy") or c.get("name"))))
            if labels:
                exec_lines.append(f"Verify documented controls are visible on '{target}': {', '.join(repr(x) for x in labels[:10])}")
                expected.append(f"Documented controls on '{target}' are visible and match Figma design evidence")
            else:
                exec_lines.append(f"Verify documented elements on '{target}' are visible")
                expected.append(f"'{target}' matches Figma design evidence")
            actions.append({"kind": "verify_screen_controls", "screen_code": screen.screen_code, "evidence": "figma_screen_elements", "control_count": len(labels)})
            assertions.append({"kind": "screen_visible", "screen_code": screen.screen_code})
            test_data = {"verified_controls": labels[:15]} if labels else None
    blocked = ctx["blocked_reason"]
    readiness = "draft|hardware_blocked" if blocked else ("draft|needs_locators" if missing else "draft|locators_verified")
    # Exact functional inventory IDs covered only for controls with explicit interactive actions
    acted_keys = {
        str(a.get("locator_key") or a.get("trigger_node_id") or "")
        for a in actions
        if isinstance(a, dict) and (a.get("locator_key") or a.get("trigger_node_id"))
    }
    func_inv_ids = [
        f"functional:{screen.id}:el:{el.id}"
        for el in ranked
        if el.element_key in acted_keys
        or _locator_key_for(el) in acted_keys
        or (getattr(el, "figma_component_node", None) in acted_keys)
    ]
    return {
        "case_id": case_id,
        "category": "functional",
        "inventory_item_id": f"functional:{screen.id}",
        "inventory_item_ids": func_inv_ids,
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
    locator_keys = _real_figma_locator_keys(visible)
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
    for kind, _title, exec_extra, expected_extra in applicable:
        kinds_hit.append(kind)
        inventory_ids.append(f"additional:{screen.id}:{kind}")
        exec_lines.extend(exec_extra)
        expected.extend(expected_extra)

    locator_keys = _real_figma_locator_keys(actionable)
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
        "actions": [{"kind": "additional", "subkinds": kinds_hit}],
        "assertions": [],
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
    """True when this screen already has a case for ``category`` (inventory id or title).

    Title matching is scoped to this screen's labels only — never treat another screen's
    same display-name title as coverage for this screen_id.
    """
    if f"{category}:{screen.id}" in existing_categories:
        return True
    labels = {
        _norm_title(screen.name),
        _norm_title(screen.screen_code),
        _norm_title(_screen_label(screen)),
    }
    labels.discard("")
    patterns_by_cat = {
        "navigation": ("navigate to ", "verify navigation to "),
        "functional": ("verify interactive elements on ", "verify all documented elements on "),
        "ui": ("verify ui presentation on ",),
        "additional": ("additional coverage on ",),
    }
    prefixes = patterns_by_cat.get(category, ())
    for title in existing_titles:
        nt = _norm_title(title)
        for prefix in prefixes:
            if not nt.startswith(prefix):
                continue
            rest = nt[len(prefix) :]
            # Strip trailing " from app launch" / " (kinds…)" suffixes used by builders.
            for suffix in (" from app launch",):
                if rest.endswith(suffix):
                    rest = rest[: -len(suffix)]
            if "(" in rest and category == "additional":
                rest = rest.split(" (", 1)[0]
            if rest in labels or any(rest.startswith(f"{lab} ") or rest == lab for lab in labels):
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
    existing_ids, existing_titles, screens_with_cases, existing_scenarios, titles_by_screen = (
        _existing_indexes(db, project_id)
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
    raw_screens = list(db.scalars(screen_query).all())
    # Guardrail: never generate test cases from navigation-documentation overlays or invalid non-screen frames.
    from app.services.figma_api_parse import _is_documentation_map_frame, _is_non_screen_frame

    invalid_doc_screens = [
        s for s in raw_screens if _is_documentation_map_frame(s.name) or _is_non_screen_frame(s.name)
    ]
    screens = [s for s in raw_screens if s not in invalid_doc_screens]
    screens.sort(key=_screen_priority_rank)

    flows = list(
        db.scalars(
            select(NavFlow).where(NavFlow.project_id == project_id).order_by(NavFlow.flow_key)
        ).all()
    )

    if not screens:
        has_visual_routes = any(
            (_loads(f.steps_json) or {}).get("evidence") == "visual_navigation_route"
            for f in flows
            if isinstance(_loads(f.steps_json), dict)
        )
        is_nav_only = bool(invalid_doc_screens) or has_visual_routes
        block_reason = "navigation_only_scope" if is_nav_only else "no_valid_screens"
        block_msg = (
            "Test case generation blocked: navigation-only scope; import actual screen frames."
            if is_nav_only
            else "Test case generation blocked: no valid mobile application screens imported."
        )
        inv = build_coverage_inventory(db, project_id, screen_ids=[])
        return {
            "existing_case_count": existing_count,
            "candidates": [],
            "candidate_count": 0,
            "generation_blocked": True,
            "block_reason": block_reason,
            "excluded_invalid_screens": len(invalid_doc_screens),
            "skipped_existing_title": 0,
            "skipped_existing_screen": 0,
            "skipped_decorative_only": 0,
            "skipped_no_elements": 0,
            "coverage_inventory": inv,
            "coverage_report": build_coverage_report(inv, []),
            "message": block_msg,
        }
    all_ids = {s.id for s in screens} | {f.from_screen_id for f in flows if f.from_screen_id} | {
        f.to_screen_id for f in flows if f.to_screen_id
    }
    screen_by_id = {
        int(s.id): s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id, Screen.id.in_(all_ids))).all()
    }

    inventory = build_coverage_inventory(db, project_id, screen_ids=[s.id for s in screens] if screens else (screen_ids or []))

    existing_categories = covered_inventory_ids(db, project_id, {s.id for s in screens})
    pending_items = {
        item["item_id"]
        for item in inventory["items"]
        if item["status"] == "pending" and not item.get("blocked")
    }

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
    # Per-screen title keys ("{screen_id}:{norm_title}"); existing coverage uses _category_covered.
    proposed_titles: set[str] = set()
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
        target = _screen_label(screen)

        flow, sequence = _pick_flow_for_screen(screen, flows, screen_by_id)
        verified = _verified_locator_keys(db, project_id, screen.id)

        for cat in active_categories:
            if limit is not None and len(candidates) >= limit:
                break
            # Always gap-fill by screen+category so Convert does not no-op on title collisions
            # across duplicate Figma display names, and does not re-insert covered categories.
            category_covered = _category_covered(
                screen,
                cat,
                existing_titles=titles_by_screen.get(screen.id, set()),
                existing_categories=existing_categories,
            )
            if category_covered and not fix_gaps_only:
                skipped_gap += 1
                continue
            if not screen_ids and not fix_gaps_only:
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
            if fix_gaps_only:
                new_items = pending_items.intersection(draft.get("inventory_item_ids") or [])
                if not new_items and (category_covered or nt in titles_by_screen.get(screen.id, set())):
                    skipped_gap += 1
                    continue
                # If existing generic title collides on genuinely uncovered items, disambiguate instead of suppressing!
                if new_items and nt in titles_by_screen.get(screen.id, set()):
                    draft["title"] = f"{draft.get('title')} — gap coverage ({len(new_items)} items)"
                    nt = _norm_title(draft["title"])
            # Scope title uniqueness per screen so identical display names stay independent.
            title_key = f"{screen.id}:{nt}"
            if title_key in proposed_titles:
                duplicate_titles.append(draft.get("title") or case_id)
                skipped_title += 1
                proposed_ids.discard(case_id)
                continue
            proposed_ids.add(case_id)
            proposed_titles.add(title_key)
            candidates.append(draft)

        # Requirement-driven gap generation for genuinely uncovered interactive controls & outgoing DFD/Figma edges
        if fix_gaps_only and (limit is None or len(candidates) < limit):
            covered_by_candidates: set[str] = set()
            for c in candidates:
                if c.get("screen_id") == screen.id:
                    covered_by_candidates.update(c.get("inventory_item_ids") or [])
            semantic_seen: set[tuple[Any, ...]] = set()

            # 1) Uncovered outgoing DFD/Figma navigation edges
            if "navigation" in active_categories:
                for f_out in flows:
                    if f_out.from_screen_id != screen.id or not f_out.to_screen_id:
                        continue
                    inv_id = f"navigation:{screen.id}:outgoing:{f_out.id}"
                    if inv_id not in pending_items or inv_id in covered_by_candidates:
                        continue
                    if limit is not None and len(candidates) >= limit:
                        break
                    dst_sc = screen_by_id.get(f_out.to_screen_id)
                    if not dst_sc:
                        continue
                    st_raw = {}
                    try:
                        st_raw = json.loads(f_out.steps_json or "{}")
                    except Exception:
                        st_raw = {}
                    trig = st_raw.get("trigger") if isinstance(st_raw.get("trigger"), dict) else {}
                    trig_lbl = (trig.get("name") or trig.get("label") or trig.get("locatorId") or st_raw.get("action") or "transition").strip()
                    sem_key = (screen.id, "nav_outgoing", f_out.id, dst_sc.id)
                    if sem_key in semantic_seen:
                        continue
                    semantic_seen.add(sem_key)
                    while True:
                        cid = f"{CASE_PREFIX}-{next_seq:04d}"
                        next_seq += 1
                        if cid not in proposed_ids:
                            break
                    nav_l, nav_s, _ = resolve_launch_journey(screen, flows, screen_by_id)
                    nav_l = [*_NAV_PATH_START_STEPS, *nav_l[1:]] if nav_l else _fallback_nav_lines(screen)
                    ctx_s = _shared_screen_context(
                        screen=screen, elements=elements, flow=f_out, flow_sequence=sequence, verified_keys=verified
                    )
                    dst_label = _screen_label(dst_sc)
                    title = f"Verify navigation from {target} to {dst_label} via {trig_lbl}"
                    nt_gap = _norm_title(title)
                    if nt_gap in titles_by_screen.get(screen.id, set()):
                        title = f"{title} [Flow #{f_out.id}]"
                        nt_gap = _norm_title(title)
                    proposed_ids.add(cid)
                    proposed_titles.add(f"{screen.id}:{nt_gap}")
                    covered_by_candidates.add(inv_id)
                    candidates.append(
                        {
                            "case_id": cid,
                            "category": "navigation",
                            "inventory_item_id": inv_id,
                            "inventory_item_ids": [inv_id, f"navigation:{dst_sc.id}:incoming:{f_out.id}"],
                            "module": ctx_s["module"],
                            "flow_id": f_out.id,
                            "flow_sequence": sequence,
                            "target_screen": target,
                            "screen_id": screen.id,
                            "screen_code": screen.screen_code,
                            "title": title,
                            "preconditions": f"App installed; reach '{target}' via documented navigation.",
                            "navigation_steps": nav_l,
                            "navigation_steps_structured": nav_s,
                            "execution_steps": [f"Trigger '{trig_lbl}' on '{target}'"],
                            "expected_results": [f"App navigates from '{target}' to '{dst_label}'"],
                            "expected_screens": [dst_sc.screen_code],
                            "actions": [
                                {
                                    "kind": "verify_figma_transition",
                                    "flow_id": f_out.id,
                                    "source_screen_id": screen.id,
                                    "trigger_type": trig.get("type"),
                                    "trigger_name": trig_lbl,
                                    "trigger_node_id": trig.get("nodeId"),
                                    "locator_key": trig.get("locatorId"),
                                    "direction": st_raw.get("direction"),
                                    "timeout_ms": trig.get("timeout"),
                                    "destination_screen_id": dst_sc.id,
                                    "destination_screen_code": dst_sc.screen_code,
                                    "evidence": st_raw.get("evidence") or "approved_dfd",
                                }
                            ],
                            "assertions": [{"kind": "screen_visible", "screen_code": dst_sc.screen_code}],
                            "required_locator_keys": [trig["locatorId"]] if trig.get("locatorId") else [],
                            "locator_refs": _locator_refs_for_elements(actionable[:10], verified),
                            "android": True,
                            "ios": True,
                            "automation_readiness": "draft|locators_verified" if trig.get("locatorId") in verified else "draft|needs_locators",
                            "blocked_reason": ctx_s["blocked_reason"],
                            "test_type": "Navigation",
                            "priority": "High",
                            "automation_feasible": "Yes" if trig.get("locatorId") else "Manual — missing locator",
                            "case_specific_test_data": None,
                            "metadata": {"category": "navigation", "gap_fill": True, "flow_id": f_out.id, "generation_evidence": "figma_or_dfd_transition"},
                            "source_trace": f"generated:gap_navigation|screen_id={screen.id}|flow_id={f_out.id}",
                            "element_count": 1,
                            "decorative_skipped": 0,
                        }
                    )

            # 2) Uncovered interactive functional controls (positive + negative/boundary for inputs)
            if "functional" in active_categories:
                for el in actionable:
                    inv_id = f"functional:{screen.id}:el:{el.id}"
                    if inv_id not in pending_items or inv_id in covered_by_candidates:
                        continue
                    if limit is not None and len(candidates) >= limit:
                        break
                    et = (el.type or "button").strip().lower()
                    label = (el.name or el.expected_copy or el.element_key or "control").strip()
                    lkey = _locator_key_for(el)
                    act_kind = "input" if et in {"input", "textfield", "text_field", "edittext", "search"} else ("toggle" if et in {"toggle", "switch", "checkbox"} else "tap")
                    sem_key = (screen.id, "functional_control", el.id, act_kind)
                    if sem_key in semantic_seen:
                        continue
                    semantic_seen.add(sem_key)
                    while True:
                        cid = f"{CASE_PREFIX}-{next_seq:04d}"
                        next_seq += 1
                        if cid not in proposed_ids:
                            break
                    nav_l, nav_s, _ = resolve_launch_journey(screen, flows, screen_by_id)
                    nav_l = [*_NAV_PATH_START_STEPS, *nav_l[1:]] if nav_l else _fallback_nav_lines(screen)
                    ctx_s = _shared_screen_context(
                        screen=screen, elements=elements, flow=flow, flow_sequence=sequence, verified_keys=verified
                    )
                    if act_kind == "input":
                        exec_steps = [
                            f"Enter valid value into '{label}' ({lkey}) on '{target}'",
                            f"Verify '{label}' accepts input and clear/enter boundary/empty value to check validation state",
                        ]
                        exp_res = [f"'{label}' accepts valid input and handles empty/invalid validation cleanly on '{target}'"]
                        act_list = [{"kind": "input", "locator_key": lkey, "element_id": el.id, "label": label}]
                        asrt_list = [{"kind": "enabled", "locator_key": lkey}, {"kind": "visible", "locator_key": lkey}]
                        ttype = "Functional"
                    elif act_kind == "toggle":
                        exec_steps = [f"Toggle '{label}' ({lkey}) on '{target}' and verify updated state"]
                        exp_res = [f"'{label}' toggles enabled/selected state accurately on '{target}'"]
                        act_list = [{"kind": "toggle", "locator_key": lkey, "element_id": el.id, "label": label}]
                        asrt_list = [{"kind": "enabled", "locator_key": lkey}]
                        ttype = "Functional"
                    else:
                        exec_steps = [f"Tap '{label}' ({lkey}) on '{target}' and verify expected response"]
                        exp_res = [f"Tapping '{label}' triggers the documented response on '{target}'"]
                        act_list = [{"kind": "tap", "locator_key": lkey, "element_id": el.id, "label": label}]
                        asrt_list = [{"kind": "enabled", "locator_key": lkey}]
                        ttype = "Functional"
                    title = f"Verify {act_kind} interaction on '{label}' ({target})"
                    nt_gap = _norm_title(title)
                    if nt_gap in titles_by_screen.get(screen.id, set()):
                        title = f"{title} [El #{el.id}]"
                        nt_gap = _norm_title(title)
                    proposed_ids.add(cid)
                    proposed_titles.add(f"{screen.id}:{nt_gap}")
                    covered_by_candidates.add(inv_id)
                    candidates.append(
                        {
                            "case_id": cid,
                            "category": "functional",
                            "inventory_item_id": inv_id,
                            "inventory_item_ids": [inv_id],
                            "module": ctx_s["module"],
                            "flow_id": ctx_s["flow_id"],
                            "flow_sequence": sequence,
                            "target_screen": target,
                            "screen_id": screen.id,
                            "screen_code": screen.screen_code,
                            "title": title,
                            "preconditions": f"App installed; reach '{target}' via documented navigation.",
                            "navigation_steps": nav_l,
                            "navigation_steps_structured": nav_s,
                            "execution_steps": exec_steps,
                            "expected_results": exp_res,
                            "expected_screens": [screen.screen_code],
                            "actions": act_list,
                            "assertions": asrt_list,
                            "required_locator_keys": [lkey] if lkey else [],
                            "locator_refs": _locator_refs_for_elements([el], verified),
                            "android": True,
                            "ios": True,
                            "automation_readiness": "draft|locators_verified" if lkey in verified else "draft|needs_locators",
                            "blocked_reason": ctx_s["blocked_reason"],
                            "test_type": ttype,
                            "priority": "Medium",
                            "automation_feasible": "Yes" if lkey in verified else "Yes — pending locators",
                            "case_specific_test_data": {"control": label, "action": act_kind, "locator_key": lkey},
                            "metadata": {"category": "functional", "gap_fill": True, "element_id": el.id, "generation_evidence": "figma_interactive_control"},
                            "source_trace": f"generated:gap_functional|screen_id={screen.id}|element_id={el.id}",
                            "element_count": 1,
                            "decorative_skipped": 0,
                        }
                    )

        if not actionable and not any(c["screen_id"] == screen.id for c in candidates):
            skipped_decorative += 1

    _apply_nav_path_templates(db, project_id, candidates)
    from app.services.generation_evidence import enforce_candidate_evidence
    for candidate in candidates:
        enforce_candidate_evidence(candidate)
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
    seq_result: dict[str, Any] | None = None
    if inserted_ids:
        from app.services.test_case_sequence import apply_sequence_rule

        seq_result = apply_sequence_rule(
            db, project_id, create_clarifications=False, case_ids=inserted_ids, actor="test_generator"
        )
    return {
        "nav_path": (
            {k: nav_path_result[k] for k in ("rule", "after", "corrected_case_ids", "blocked")}
            if nav_path_result
            else None
        ),
        "tc_seq": (
            {k: seq_result[k] for k in ("rule", "after", "by_sequence_source", "failing_by_gap", "element_verifications_added")}
            if seq_result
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
    skip_bits = []
    for key, label in (
        ("skipped_gaps_already_covered", "already covered"),
        ("skipped_existing_title", "duplicate title"),
        ("skipped_no_elements", "no elements"),
        ("skipped_decorative_only", "decorative only"),
        ("skipped_existing_screen", "screen already has cases"),
    ):
        n = int(built.get(key) or 0)
        if n:
            skip_bits.append(f"{label}={n}")
    skip_note = f" (skipped: {', '.join(skip_bits)})" if skip_bits else ""

    if built.get("generation_blocked"):
        result["message"] = str(built.get("message") or "Test case generation blocked: invalid screen inventory.")
        return result

    if dry_run:
        result["message"] = (
            f"Dry-run preview: {built['candidate_count']} candidate(s); "
            f"existing cases unchanged ({built['existing_case_count']})"
            f"{skip_note}"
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
        f"{skip_note}"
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
        blocked_reasons,
        build_nav_path_context,
        ensure_gap_clarifications,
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
    if not rows:
        if approve_all_drafts:
            total = db.query(TestCase).filter(TestCase.project_id == project_id).count()
            msg = (
                "No draft test cases to approve — every case is already approved or rejected"
                if total
                else "No test cases in this project yet — generate or import test cases first"
            )
        else:
            msg = f"None of the selected test case(s) exist in this project: {', '.join(case_ids or [])}"
        return {"updated": 0, "status": normalized, "case_ids": [], "message": msg,
                "nav_path_rejected": [], "nav_path_warnings": []}
    now = datetime.now(timezone.utc) if normalized == "approved" else None
    created_questions = 0
    updated_ids: list[str] = []
    nav_rejected: list[dict[str, Any]] = []
    nav_warnings: list[dict[str, Any]] = []
    repair_summary: dict[str, Any] | None = None
    from app.services import test_case_sequence as tc_seq

    # Automatically repair eligible legacy speculative / incomplete draft cases before approval gates.
    if normalized == "approved" and rows:
        from app.services.test_case_repair import repair_project_cases

        repair_summary = repair_project_cases(
            db,
            project_id,
            case_ids=None if approve_all_drafts else [r.case_id for r in rows],
            split_independent_transitions=True,
            commit=False,
            correct_draft_nav=approve_all_drafts,
        )
        if repair_summary.get("repaired_count") or repair_summary.get("created_count"):
            if approve_all_drafts:
                rows = list(
                    db.scalars(
                        select(TestCase).where(
                            TestCase.project_id == project_id,
                            (TestCase.approval_status.is_(None)) | (TestCase.approval_status == "draft"),
                        )
                    ).all()
                )
            else:
                target_ids = list(dict.fromkeys([*(case_ids or []), *(repair_summary.get("created_case_ids") or [])]))
                rows = list(
                    db.scalars(
                        select(TestCase).where(
                            TestCase.project_id == project_id,
                            TestCase.case_id.in_(target_ids),
                        )
                    ).all()
                )

    # TC-SEQ-001 context is a superset of the NAV-PATH-001 context (one build per approval call).
    nav_ctx = tc_seq.build_sequence_context(db, project_id) if normalized == "approved" and rows else None
    launch_question = ensure_launch_screen_clarification(db, nav_ctx) if nav_ctx is not None else None
    for row in rows:
        if nav_ctx is not None:
            data = parse_structured_test_data(row) or {}
            meta = data.get("metadata") or {}
            if meta.get("generation_evidence") == "unconfirmed_behavior":
                reason_txt = meta.get("clarification_reason") or "Approved behavior, test data, and expected outcome are required."
                nav_rejected.append({
                    "case_id": row.case_id,
                    "rule": "GEN-EVIDENCE-001",
                    "nav_path_status": "blocked_by_qa",
                    "reasons": [reason_txt],
                    "missing_requirement": reason_txt,
                    "affected_step": "Execution steps (unconfirmed speculative behavior)",
                    "evidence_checked": ["Figma screen elements", "Figma prototype reactions", "Approved DFD", "Approved QA clarifications"],
                    "auto_resolution_reason": "No documented Figma transition or validation evidence matched this speculative draft.",
                    "blocking_clarification_ids": [],
                    "related_clarification_ids": [],
                })
                continue
            v = validate_case(nav_ctx, row)
            if v["status"] == STATUS_INCOMPLETE or (v["status"] == STATUS_BLOCKED and not admin_override_nav_path):
                if v["status"] == STATUS_BLOCKED:
                    created_questions += len(ensure_gap_clarifications(db, nav_ctx, v, row))
                reasons = list(v["missing"]) or blocked_reasons(nav_ctx, v)
                nav_rejected.append(
                    {
                        "case_id": row.case_id,
                        "rule": "NAV-PATH-001",
                        "nav_path_status": v["status"],
                        "reasons": reasons,
                        "missing_requirement": reasons[0] if reasons else "Incomplete launch-to-target navigation path",
                        "affected_step": "Navigation path steps",
                        "evidence_checked": ["Figma prototype reactions", "Visual navigation routes", "Approved DFD", "Approved QA clarifications"],
                        "auto_resolution_reason": (
                            "Pending QA clarification required before path can be confirmed."
                            if v["status"] == STATUS_BLOCKED
                            else "Navigation steps did not match the calculated launch-to-target graph path."
                        ),
                        "blocking_clarification_ids": v["blocking_clarification_ids"],
                        "related_clarification_ids": v.get("related_clarification_ids", []),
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
            sv = tc_seq.validate_sequence_case(nav_ctx, row)
            if sv["status"] == STATUS_INCOMPLETE or (sv["status"] == STATUS_BLOCKED and not admin_override_nav_path):
                if sv["status"] == STATUS_BLOCKED:
                    created_questions += len(tc_seq.ensure_case_clarifications(db, nav_ctx, sv, row))
                sv_reasons = tc_seq.reasons_for(nav_ctx, sv)
                nav_rejected.append(
                    {
                        "case_id": row.case_id,
                        "rule": tc_seq.TC_SEQ_RULE_ID,
                        "nav_path_status": sv["status"],
                        "reasons": sv_reasons,
                        "missing_requirement": sv_reasons[0] if sv_reasons else "Sequence or element verification incomplete",
                        "affected_step": "Element verification / execution sequence",
                        "evidence_checked": ["Figma navigation graph", "Approved DFD", "Suite-level UI Verification cases"],
                        "auto_resolution_reason": (
                            "Sequence blocked by unresolved navigation or conflict clarification."
                            if sv["status"] == STATUS_BLOCKED
                            else "Target screen element verification is missing or outdated."
                        ),
                        "blocking_clarification_ids": sv["blocking_clarification_ids"],
                        "related_clarification_ids": [],
                    }
                )
                continue
            if sv["status"] == STATUS_BLOCKED:
                nav_warnings.append(
                    {
                        "case_id": row.case_id,
                        "rule": tc_seq.TC_SEQ_RULE_ID,
                        "nav_path_status": sv["status"],
                        "reasons": [g["gap"] for g in sv["blocking_gaps"]],
                        "blocking_clarification_ids": sv["blocking_clarification_ids"],
                    }
                )
        row.approval_status = normalized
        row.approved_by = user_email if normalized in {"approved", "rejected"} else None
        row.approved_at = now
        updated_ids.append(row.case_id)
    if normalized == "approved" and updated_ids:
        from app.services.test_case_locator_mapper import remap_project_test_case_locators

        remap_project_test_case_locators(db, project_id, platform="android", commit=False)
    if updated_ids or launch_question is not None or created_questions or (repair_summary and (repair_summary.get("repaired_count") or repair_summary.get("created_count"))):
        db.commit()
    message = f"Updated {len(updated_ids)} test case(s) to '{normalized}'"
    if repair_summary and (repair_summary.get("repaired_count") or repair_summary.get("created_count")):
        message += (
            f" (auto-repaired {repair_summary['repaired_count']} case(s), "
            f"split {repair_summary['created_count']} independent functional case(s))"
        )
    if nav_rejected:
        by_rule: dict[str, int] = {}
        for item in nav_rejected:
            rk = str(item.get("rule") or "NAV-PATH-001")
            by_rule[rk] = by_rule.get(rk, 0) + 1
        breakdown = ", ".join(f"{rk}: {cnt}" for rk, cnt in sorted(by_rule.items()))
        message += f"; rejected {len(nav_rejected)} case(s) ({breakdown})"
    if created_questions:
        message += f"; created {created_questions} QA question(s) for the missing navigation"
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
        "repair_summary": repair_summary,
        "nav_path_rejected": nav_rejected,
        "nav_path_warnings": nav_warnings,
    }
