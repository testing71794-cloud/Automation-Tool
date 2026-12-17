"""Deterministic universal test-case generator (TC-GEN-UNIV-001).

Single authoritative generation engine for ALL existing and future projects.
Zero AI required. No application-specific assumptions, no arbitrary case-count limits,
no generic combined "Additional coverage" bundles.
"""
from __future__ import annotations

import json
import hashlib
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Element, Locator, NavFlow, QAClarification, Screen, TestCase
from app.services.test_coverage_inventory import (
    CATEGORIES,
    build_coverage_inventory,
    build_coverage_report,
    covered_inventory_ids,
    resolve_launch_journey,
)
from app.services.universal_tc_rules import (
    FEASIBILITY_AUTOMATABLE,
    FEASIBILITY_MANUAL,
    FEASIBILITY_PARTIAL,
    RULE_ID as UNIV_RULE_ID,
    canonical_logical_form_key,
    classify_automation_feasibility,
    classify_screen_state,
    classify_ui_element,
    detect_generic_placeholder,
    detect_screen_platform,
    extract_documented_field_rules,
    input_test_data_profile,
    is_active_case,
    is_clean_base_form_screen,
    is_hardware_screen,
    parse_field_scoped_constraints,
    resolve_semantic_control_label,
    semantic_scenario_id,
)

CASE_PREFIX = "AUTO-UI"
# Authoritative default categories: one consolidated UI case per screen/state/platform variant
# plus complete navigation and independent functional/positive/negative/boundary/edge cases.
DEFAULT_CATEGORIES: tuple[str, ...] = ("ui", "navigation", "functional")

# No arbitrary total test case cap (TC-GEN-UNIV-001 Section 0 & Section 7).
# Callers may pass an explicit `limit` when requesting a specific batch/preview slice.
DEFAULT_INSERT_LIMIT: int | None = None

_NAV_PATH_START_STEPS = (
    "Initialize clean app state (clean_run_start: terminate the app and clear app data)",
    "Launch the application",
)

# Generic Figma decorative / structural element types (skip with documented justification).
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
    r"printer\s*setup|print\s*queue|firmware|hardware|battery|paper\s*jam|"
    r"bluetooth\s*pair|pair(?:ing)?\s*printer|camera\s*capture|biometric|nfc"
    r")\b",
    re.IGNORECASE,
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
    """Generic app-agnostic ordering: Figma flow_order/screen_order first, then screen_code/id."""
    if screen.flow_order is not None:
        return (
            0,
            int(screen.flow_order),
            int(screen.screen_order) if screen.screen_order is not None else 9999,
            (screen.screen_code or ""),
            screen.id,
        )
    return (1, 0, int(screen.screen_order) if screen.screen_order is not None else 9999, (screen.screen_code or ""), screen.id)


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
    ctx = build_sequence_context(db, project_id, platform="android")
    ctx_by_platform = {"android": ctx}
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
        meta = cand.setdefault("metadata", {})
        platform_key = str(meta.get("platform_variant") or "both").lower()
        cat_key = str(cand.get("category") or "").lower()
        preserve_state = cat_key in {"data_persistence", "session", "recovery"}
        target_platforms = (
            ["android", "ios"]
            if platform_key in {"both", "common"}
            else [platform_key if platform_key in {"android", "ios"} else "android"]
        )
        platform_routes: dict[str, dict[str, Any]] = {}
        for nav_platform in target_platforms:
            platform_ctx = ctx_by_platform.get(nav_platform)
            if platform_ctx is None:
                platform_ctx = build_sequence_context(db, project_id, platform=nav_platform)
                ctx_by_platform[nav_platform] = platform_ctx
            waypoint_map = meta.get("required_navigation_screen_ids_by_platform")
            route_waypoints = (
                waypoint_map.get(nav_platform, [])
                if isinstance(waypoint_map, dict)
                else meta.get("required_navigation_screen_ids", [])
            )
            route_waypoints = [int(value) for value in route_waypoints if str(value).isdigit()]
            route_key = (project_id, sid, nav_platform, preserve_state, tuple(route_waypoints))
            route = cache.get(route_key)
            if route is None:
                route = resolve_screen_nav_path(
                    platform_ctx, sid, required_navigation_screen_ids=route_waypoints
                )
                cache[route_key] = route
            if route.get("status") == "resolved":
                route_steps = route.get("steps") or []
                platform_routes[nav_platform] = {
                    "status": "resolved",
                    "screen_ids": [
                        platform_ctx["entry"].get("screen_id"),
                        *[step.get("to_screen_id") for step in route_steps if step.get("to_screen_id") is not None],
                    ],
                    "flow_ids": [step.get("flow_id") for step in route_steps if step.get("flow_id") is not None],
                    "steps": route_steps,
                }
            else:
                platform_routes[nav_platform] = {
                    "status": "blocked",
                    "screen_ids": [],
                    "flow_ids": [],
                    "steps": [],
                    "blocking_clarification_ids": route.get("blocking_clarification_ids") or [],
                }
        meta["navigation_paths_by_platform"] = platform_routes

        # The persisted master case uses Android's shared-action wording where
        # both platforms apply. Script generation and NAV validation still build
        # each platform's route independently from the approved graph.
        master_platform = "android" if "android" in target_platforms else target_platforms[0]
        master_waypoints = meta.get("required_navigation_screen_ids_by_platform")
        master_route_waypoints = (
            master_waypoints.get(master_platform, [])
            if isinstance(master_waypoints, dict)
            else meta.get("required_navigation_screen_ids", [])
        )
        master_route = cache.get(
            (project_id, sid, master_platform, preserve_state, tuple(int(value) for value in master_route_waypoints if str(value).isdigit()))
        ) or {}
        info = master_route
        meta["nav_path_rule"] = "NAV-PATH-001"
        meta["nav_path_cache_key"] = f"{project_id}:{sid}:{platform_key}:{'preserve' if preserve_state else 'clean'}"
        meta["nav_path_status"] = info.get("status")
        if info.get("status") == "resolved":
            if platform_key in {"both", "common"} and all(
                platform_routes.get(p, {}).get("status") == "resolved" for p in ("android", "ios")
            ):
                android_steps = platform_routes["android"].get("steps") or []
                ios_steps = platform_routes["ios"].get("steps") or []
                merged_steps: list[str] = []
                for step_index in range(max(len(android_steps), len(ios_steps))):
                    android_text = str(android_steps[step_index].get("text") or "") if step_index < len(android_steps) else ""
                    ios_text = str(ios_steps[step_index].get("text") or "") if step_index < len(ios_steps) else ""
                    if android_text and ios_text and android_text == ios_text:
                        merged_steps.append(android_text)
                    elif android_text and ios_text:
                        merged_steps.append(f"Android route: {android_text}; iOS route: {ios_text}")
                    elif android_text:
                        merged_steps.append(f"Android route: {android_text}")
                    elif ios_text:
                        merged_steps.append(f"iOS route: {ios_text}")
                if merged_steps:
                    merged_steps[0] = (
                        "Initialize clean app state per platform "
                        "(Android: terminate and clear app data; iOS: XCUITest/WDA clean reset before launch)"
                    )
                steps_list = merged_steps
            else:
                steps_list = [s["text"] for s in info.get("steps") or []]
            if preserve_state and steps_list and "clear app data" in steps_list[0].lower():
                steps_list[0] = "Preserve existing app state and session as required by scenario preconditions"
            cand["navigation_steps"] = steps_list
            cand["navigation_path"] = info.get("steps") or []
            cand["expected_navigation"] = [s["expected"] for s in info.get("steps") or []]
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
        start_steps = (
            ("Preserve existing app state and session as required by scenario preconditions", "Launch the application")
            if preserve_state
            else _NAV_PATH_START_STEPS
        )
        cand["navigation_steps"] = [
            *start_steps,
            f"BLOCKED — launch-to-target navigation for '{cand.get('target_screen')}' "
            f"({cand.get('screen_code')}) is pending QA clarification"
            + (f" ({refs})" if refs else "")
            + "; intermediate steps are not assumed",
        ]
        cand["navigation_steps_structured"] = []
        cand["automation_feasible"] = FEASIBILITY_MANUAL
        meta["automation_feasibility"] = FEASIBILITY_MANUAL
        meta["manual_validity"] = "needs_clarification"
        meta["runtime_readiness"] = "blocked"
        meta["clarification_required"] = True


def _automation_feasible_label(
    *,
    blocked: str | None,
    missing_locators: list[str],
    actionable_count: int,
    has_nav_path: bool = True,
) -> str:
    """Classify strictly into Automatable / Partially Automatable / Manual Only (Section 4)."""
    total_targets = max(actionable_count, 0)
    avail = max(total_targets - len(missing_locators), 0)
    label, _ = classify_automation_feasibility(
        has_nav_path=has_nav_path,
        total_locator_targets=total_targets,
        available_locators=avail,
        hardware_dependent=bool(blocked),
    )
    return label


def _test_data_for_insert(candidate: dict[str, Any]) -> str:
    structured = {
        "automation_feasible": candidate.get("automation_feasible"),
        "required_locator_keys": candidate.get("required_locator_keys") or [],
        "required_locator_screen_codes": candidate.get("required_locator_screen_codes") or {},
        "required_element_ids": candidate.get("required_element_ids") or (candidate.get("metadata") or {}).get("required_element_ids") or [],
        "manual_checks": candidate.get("manual_checks") or (candidate.get("metadata") or {}).get("manual_checks") or [],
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


def _automation_tag_for(
    feasible: str | None,
    blocked: str | None,
    readiness: str | None = None,
) -> str:
    """Keep locator gaps pending; reserve Manual Only for an actual capability limit."""
    rd = (readiness or "").strip().lower()
    if any(marker in rd for marker in ("needs_locators", "manual_missing_locators", "pending_locators")):
        return "Pending Locators"
    if blocked:
        return "Manual Only"
    label = (feasible or "").strip().lower()
    if label == "manual only":
        return "Manual Only"
    return "Automatable"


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
    """Flag hardware-dependent ONLY when the screen itself requires hardware (never from copy)."""
    del elements
    if is_hardware_screen(screen):
        return (
            "Requires physical hardware fixture; manual verification until "
            "hardware path is available."
        )
    blob = f"{screen.name or ''} | {screen.screen_code or ''}"
    if _HARDWARE_RE.search(blob):
        return (
            "Requires physical hardware fixture; UI assertions only until "
            "hardware path is available."
        )
    if flow and (flow.flow_key or "").startswith(("printer.", "hardware.")):
        return "NavFlow is hardware-scoped; block full automation until device is paired."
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
) -> tuple[set[str], set[str], set[int], set[str], dict[int, set[str]], list[TestCase]]:
    """Index ONLY active cases so superseded historical records never block replacement generation."""
    rows_orm = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    case_ids = {str(r.case_id) for r in rows_orm if r.case_id}
    active_rows = [r for r in rows_orm if is_active_case(r)]
    titles = {_norm_title(r.title) for r in active_rows if r.title}
    scenarios = {_norm_title(r.scenario) for r in active_rows if r.scenario}
    titles_by_screen: dict[int, set[str]] = {}
    # Also index scenario / screen-name style titles for dedupe.
    for r in active_rows:
        if r.scenario:
            titles.add(_norm_title(f"Verify interactive elements on {r.scenario}"))
            titles.add(_norm_title(f"Verify all documented elements on {r.scenario}"))
        if r.screen_id is not None:
            sid = int(r.screen_id)
            bucket = titles_by_screen.setdefault(sid, set())
            if r.title:
                bucket.add(_norm_title(r.title))
            if r.scenario:
                bucket.add(_norm_title(f"Verify interactive elements on {r.scenario}"))
                bucket.add(_norm_title(f"Verify all documented elements on {r.scenario}"))
    screen_ids_covered = {int(r.screen_id) for r in active_rows if r.screen_id is not None}
    return case_ids, titles, screen_ids_covered, scenarios, titles_by_screen, active_rows


_SCENARIO_DEDUPE_STOPWORDS = frozenset(
    {"a", "an", "and", "after", "at", "before", "check", "checking", "confirm", "for", "from",
     "in", "into", "is", "on", "or", "the", "then", "to", "verify", "while", "with", "screen",
     "case", "scenario", "state", "documented", "approved", "using", "user"}
)
_SCENARIO_CONDITION_RE = re.compile(
    r"\b(empty|blank|valid|invalid|malformed|registered|unregistered|expired|used|duplicate|whitespace|"
    r"missing|incorrect|wrong|temporary|offline|online|granted|denied|allow|deny|first|final|above|below|"
    r"maximum|minimum|before|after)\b",
    re.IGNORECASE,
)
_SCENARIO_OUTCOME_RE = re.compile(
    r"\b(disabled|enabled|visible|hidden|prompt|accepted|rejected|error|fails?|succeeds?|remain|stays?|"
    r"navigate|navigates|destination|home|persist|retained|cleared)\b",
    re.IGNORECASE,
)
_SCENARIO_PROVIDER_RE = re.compile(r"\b(google|facebook|apple)\b", re.IGNORECASE)
_SCENARIO_AUTH_ACTION_RE = re.compile(
    r"\b(sign[\s_-]*up|register(?:ed|s|ing)?|log[\s_-]*in|login|sign[\s_-]*in)\b",
    re.IGNORECASE,
)


def _scenario_record_view(record: Any) -> dict[str, Any]:
    if isinstance(record, dict):
        metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
        canonical = metadata.get("canonical_mapping") if isinstance(metadata.get("canonical_mapping"), dict) else {}
        provenance = metadata.get("evidence_refs") if isinstance(metadata.get("evidence_refs"), dict) else {}
        evidence = metadata.get("source_evidence") or record.get("source_evidence") or []
        evidence_refs = {
            str(item.get("reference") or item.get("ref") or "").strip()
            for item in evidence if isinstance(item, dict) and (item.get("reference") or item.get("ref"))
        } if isinstance(evidence, list) else set()
        return {
            "screen_id": record.get("screen_id"),
            "family": str(record.get("scenario_type") or metadata.get("scenario_type") or record.get("category") or "").strip().lower().replace("-", "_").replace(" ", "_"),
            "platform": str(metadata.get("platform_variant") or canonical.get("platform") or "").strip().lower(),
            "scenario_id": str(metadata.get("scenario_id") or provenance.get("scenario_id") or "").strip(),
            "evidence_refs": evidence_refs,
            "text": " ".join(str(record.get(k) or "") for k in ("title", "objective", "final_expected_outcome"))
                + " " + " ".join(str(x) for x in (record.get("expected_results") or []) if x),
            "locators": set(str(x) for x in (record.get("required_locator_keys") or []) if x),
        }
    data = _loads(record.test_data) or {}
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    evidence = metadata.get("source_evidence") or data.get("source_evidence") or []
    evidence_refs = {
        str(item.get("reference") or item.get("ref") or "").strip()
        for item in evidence if isinstance(item, dict) and (item.get("reference") or item.get("ref"))
    } if isinstance(evidence, list) else set()
    evidence_meta = metadata.get("evidence_refs") if isinstance(metadata.get("evidence_refs"), dict) else {}
    canonical = metadata.get("canonical_mapping") if isinstance(metadata.get("canonical_mapping"), dict) else {}
    evidence_refs.update(str(ref).strip() for ref in (evidence_meta.get("source_refs") or []) if str(ref).strip())
    assertions = [a for a in (data.get("assertions") or []) if isinstance(a, dict)]
    locators = {str(a.get("locator_key")) for a in assertions if a.get("locator_key")}
    locators.update(str(x) for x in (metadata.get("required_locator_keys") or []) if x)
    return {
        "screen_id": record.screen_id,
        "family": str(metadata.get("scenario_type") or data.get("category") or record.test_type or "").strip().lower().replace("-", "_").replace(" ", "_"),
        "platform": str(metadata.get("platform_variant") or canonical.get("platform") or "").strip().lower(),
        "scenario_id": str(metadata.get("scenario_id") or evidence_meta.get("scenario_id") or "").strip(),
        "evidence_refs": evidence_refs,
        "text": " ".join(str(x or "") for x in (
            record.title, record.scenario, data.get("objective"), metadata.get("objective"), record.expected_result, record.source_trace,
        )),
        "locators": locators,
    }


def _scenario_terms(value: str) -> set[str]:
    return {
        token.lower()
        for token in re.findall(r"[a-z0-9]+", value or "", re.IGNORECASE)
        if len(token) > 2 and token.lower() not in _SCENARIO_DEDUPE_STOPWORDS
    }


def _same_logical_scenario(left: Any, right: Any, screens_by_id: dict[int, Screen]) -> bool:
    """Conservatively detect evidence scenarios already covered on a screen/form."""
    a = _scenario_record_view(left)
    b = _scenario_record_view(right)
    if not a["family"] or a["family"] != b["family"]:
        return False
    a_screen = screens_by_id.get(int(a["screen_id"])) if a["screen_id"] is not None else None
    b_screen = screens_by_id.get(int(b["screen_id"])) if b["screen_id"] is not None else None
    same_screen = bool(a_screen and b_screen and a_screen.id == b_screen.id)
    same_form = bool(a_screen and b_screen and canonical_logical_form_key(a_screen) == canonical_logical_form_key(b_screen))
    if not (same_screen or same_form):
        return False
    if a["platform"] and b["platform"] and a["platform"] not in {"both", b["platform"]} and b["platform"] != "both":
        return False
    # A generic social-auth case must not subsume provider-specific flows, and
    # one provider's behavior must never dedupe another provider's integration.
    for pattern in (_SCENARIO_PROVIDER_RE, _SCENARIO_AUTH_ACTION_RE):
        left_specific = {item.casefold().replace(" ", "") for item in pattern.findall(a["text"])}
        right_specific = {item.casefold().replace(" ", "") for item in pattern.findall(b["text"])}
        if left_specific != right_specific and (left_specific or right_specific):
            return False
    if a["scenario_id"] and a["scenario_id"] == b["scenario_id"]:
        return True
    a_conditions = {x.lower() for x in _SCENARIO_CONDITION_RE.findall(a["text"])}
    b_conditions = {x.lower() for x in _SCENARIO_CONDITION_RE.findall(b["text"])}
    if a_conditions and b_conditions and a_conditions.isdisjoint(b_conditions):
        return False
    a_outcomes = {x.lower() for x in _SCENARIO_OUTCOME_RE.findall(a["text"])}
    b_outcomes = {x.lower() for x in _SCENARIO_OUTCOME_RE.findall(b["text"])}
    if a_outcomes and b_outcomes and a_outcomes.isdisjoint(b_outcomes):
        return False
    a_terms, b_terms = _scenario_terms(a["text"]), _scenario_terms(b["text"])
    if not a_terms or not b_terms:
        return False
    containment = len(a_terms & b_terms) / min(len(a_terms), len(b_terms))
    if a["evidence_refs"] & b["evidence_refs"] and containment >= 0.60:
        return True
    if same_screen and containment >= 0.72:
        return True
    if same_form and a["locators"] and b["locators"] and a["locators"].intersection(b["locators"]) and containment >= 0.68:
        return True
    return bool(same_form and containment >= 0.82 and a_outcomes.intersection(b_outcomes))


def _compose_approved_path_e2e_candidate(
    *, db: Session, project_id: int, path_case: TestCase, operation_case: TestCase,
    screens_by_id: dict[int, Screen], screens_by_code: dict[str, Screen],
    approved_qa_by_id: dict[int, QAClarification], case_id: str,
) -> dict[str, Any] | None:
    """Compose a confirmed end-to-end flow from an approved path and operation case.

    Both source cases and their QA answers must already be approved. The composition
    only joins their evidence at the shared target screen; it does not infer actions,
    test data, destinations, or platform-specific navigation.
    """
    path_data = _loads(path_case.test_data) or {}
    path_meta = path_data.get("metadata") if isinstance(path_data.get("metadata"), dict) else {}
    path_evidence = path_meta.get("source_evidence")
    if not isinstance(path_evidence, dict) or not isinstance(path_evidence.get("confirmed_path"), list):
        return None
    if path_evidence.get("kind") not in {
        "user_confirmed_flow_with_approved_figma_dfd", "approved_source_spec"
    }:
        return None
    route_qa_id = path_evidence.get("question_id")
    operation_data = _loads(operation_case.test_data) or {}
    operation_meta = operation_data.get("metadata") if isinstance(operation_data.get("metadata"), dict) else {}
    outcome_qa_id = operation_meta.get("qa_destination_rule_id")
    route_match = re.search(r"\d+", str(route_qa_id or ""))
    outcome_match = re.search(r"\d+", str(outcome_qa_id or ""))
    if not route_match or not outcome_match:
        return None
    route_qa = approved_qa_by_id.get(int(route_match.group(0)))
    outcome_qa = approved_qa_by_id.get(int(outcome_match.group(0)))
    if not route_qa or not outcome_qa:
        return None
    if path_case.approval_status != "approved" or operation_case.approval_status != "approved":
        return None
    if path_case.screen_id is None or path_case.screen_id != operation_case.screen_id:
        return None
    target_form = screens_by_id.get(int(path_case.screen_id))
    if target_form is None:
        return None
    navigation_text = str(path_case.steps or "").split("Navigation:", 1)
    if len(navigation_text) != 2:
        return None
    navigation_steps = [
        clean
        for raw in navigation_text[1].split("Execution:", 1)[0].splitlines()
        if (clean := re.sub(r"^\s*\d+[.)]\s*", "", raw).strip())
    ]
    if len(navigation_steps) < 3:
        return None

    actions = [item.copy() for item in (operation_data.get("actions") or []) if isinstance(item, dict)]
    input_actions = [item for item in actions if str(item.get("kind") or "").lower() in {"input", "type", "fill", "enter"}]
    submit_action = next((item for item in actions if _is_submit_action_dict_for_candidate(item)), None)
    if not input_actions or submit_action is None:
        return None
    # A composed registration journey needs the three evidenced form fields; its
    # values remain the source operation's approved values/fixtures.
    input_keys = {str(item.get("locator_key") or item.get("automation_id") or "").casefold() for item in input_actions}
    if (
        not any("email" in key for key in input_keys)
        or not any("password" in key for key in input_keys)
        or len(input_actions) < 3
    ):
        return None
    if not re.search(r"\bfull\s*name\b", str(outcome_qa.answer or ""), re.I):
        return None
    for action in input_actions:
        key = str(action.get("locator_key") or action.get("automation_id") or "").casefold()
        data = action.get("data") if isinstance(action.get("data"), dict) else {}
        if "email" in key:
            action["data"] = {**data, "fixture_ref": "FIXTURE_SIGNUP_EMAIL", "partition": data.get("partition") or "unique_signup_email"}

    expected_screens = list(operation_data.get("expected_screens") or [])
    destination = None
    for value in expected_screens:
        code = str(value).split("__", 1)[0]
        destination = screens_by_code.get(code.casefold())
        if destination:
            break
    if destination is None:
        return None
    target_base = (destination.screen_code or "").split("__", 1)[0]
    if target_base.casefold() not in str(outcome_qa.answer or "").casefold():
        return None

    from app.services.portal_platform import screen_platform_scope
    destination_elements = list(db.scalars(select(Element).where(
        Element.project_id == project_id, Element.screen_id == destination.id,
        Element.screen_removed.is_not(True),
    ).order_by(Element.id)).all())
    state_element = None
    state_locator = None
    if destination_elements:
        state_element, state_locator = _select_destination_state_indicator(destination, destination_elements)

    platforms = sorted(
        screen_platform_scope(target_form)
        .intersection(screen_platform_scope(destination))
        .intersection(screen_platform_scope(screens_by_id.get(int(path_case.screen_id))))
    )
    path_entries = path_evidence["confirmed_path"]
    screen_codes: dict[str, list[str]] = {}
    code_pattern = re.compile(r"\b[A-Z]{2,}[_-]\d{2,3}[A-Z]?(?:\.\d+)?\b")
    for platform in platforms:
        codes: list[str] = []
        for entry in path_entries:
            parts = [part.strip() for part in str(entry).split("/")]
            if len(parts) > 1 and any(re.search(r"\b(?:Android|iOS)\b", part, re.I) for part in parts):
                scoped = [part for part in parts if re.search(rf"\b{platform}\b", part, re.I)]
                if not scoped:
                    return None
                text = scoped[0]
            else:
                text = parts[0]
            match = code_pattern.search(text)
            if not match:
                return None
            code = match.group(0)
            mapped = screens_by_code.get(code.casefold())
            if mapped is None:
                return None
            codes.append(mapped.screen_code)
        if not codes or codes[-1].split("__", 1)[0].casefold() != (target_form.screen_code or "").split("__", 1)[0].casefold():
            return None
        screen_codes[platform] = codes
    if not screen_codes:
        return None

    route_qa_ref = f"qa_clarification_id:{route_qa.id}"
    outcome_qa_ref = f"qa_clarification_id:{outcome_qa.id}"
    route_ids = [
        str(ref) for ref in (path_evidence.get("dfd_edge_ids") or [])
        if str(ref).isdigit()
    ]
    route_waypoints: dict[str, list[int]] = {}
    for platform, codes in screen_codes.items():
        route_waypoints[platform] = [
            int(screens_by_code[code.split("__", 1)[0].casefold()].id)
            for code in codes[1:-1]
        ]

    state_key = str(state_element.element_key or state_locator or "").strip() if state_element else ""
    required_keys = list(dict.fromkeys(
        [str(item.get("locator_key") or item.get("automation_id") or "").strip() for item in actions]
        + ([state_key] if state_key else [])
    ))
    assertions = [
        {
            "kind": "enabled", "locator_key": str(submit_action.get("locator_key") or submit_action.get("automation_id") or ""),
            "phase": "before_submit", "before_action_locator_key": str(submit_action.get("locator_key") or submit_action.get("automation_id") or ""),
            "mandatory": True,
        },
        {"kind": "screen_visible", "screen_code": destination.screen_code, "target_screen_id": destination.id,
         "handle_os_permissions": True, "mandatory": True},
    ]
    manual_checks: list[str] = []
    if state_element is not None:
        assertions.append({
            "kind": "visible", "locator_key": state_key, "automation_id": state_locator,
            "element_id": state_element.id, "screen_code": destination.screen_code,
            "target_screen_id": destination.id, "source_state_screen_id": target_form.id,
            "behavioral_oracle": "approved_destination_state",
            "evidence_refs": [outcome_qa_ref],
            "method": "appium" if state_locator else "manual_missing_locator",
            "figma_element_node_id": state_element.figma_component_node,
            "expected_copy": state_element.expected_copy or state_element.name,
            "mandatory": True,
        })
        if not state_locator:
            manual_checks.append(
                f"On '{destination.screen_code}', manually verify approved logged-in state indicator "
                f"'{state_element.name or state_element.element_key}' (Figma node {state_element.figma_component_node})."
            )
    else:
        manual_checks.append(f"Manually verify the approved logged-in state on '{destination.screen_code}'.")

    exec_lines = []
    for line in (operation_case.steps or "").split("Execution:", 1)[-1].splitlines():
        clean = re.sub(r"^\s*\d+[.)]\s*", "", line).strip()
        if clean and not clean.casefold().startswith("confirm screen"):
            exec_lines.append(clean)
    exec_lines.extend([
        f"Verify '{submit_action.get('label') or 'Submit'}' is enabled after entering the approved valid details",
        "If the native Notification permission prompt appears, tap Allow where applicable",
        f"Synchronize on '{destination.screen_code}' and verify the approved logged-in state indicator",
    ])
    qa_refs = [
        {"kind": "approved_qa", "reference": route_qa_ref, "quote": route_qa.answer},
        {"kind": "approved_qa", "reference": outcome_qa_ref, "quote": outcome_qa.answer},
    ]
    for value in path_evidence.get("figma_nodes") or []:
        if value:
            qa_refs.append({"kind": "figma", "reference": f"figma_screen_node:{value}"})
    for edge_id in route_ids:
        qa_refs.append({"kind": "approved_dfd", "reference": f"dfd_edge:{edge_id}"})
    scenario_seed = f"{project_id}|{path_case.case_id}|{operation_case.case_id}|{route_qa.id}|{outcome_qa.id}"
    scenario_id = "e2e:" + hashlib.sha256(scenario_seed.encode("utf-8")).hexdigest()[:24]
    loc_refs = list(operation_data.get("locator_refs") or [])
    if state_element is not None:
        loc_refs.append({
            "element_id": state_element.id, "element_key": state_element.element_key,
            "locator_key": state_key, "name": state_element.name,
            "figma_node_id": state_element.figma_component_node,
        })
    return {
        "case_id": case_id, "category": "multi_step", "scenario_type": "multi_step",
        "inventory_item_id": f"e2e:{screen_codes[next(iter(screen_codes))][0]}:{scenario_id}",
        "inventory_item_ids": [operation_case.case_id, path_case.case_id],
        "module": operation_case.module or path_case.module,
        "flow_id": operation_data.get("flow_id"), "flow_sequence": operation_data.get("flow_sequence"),
        "target_screen": target_form.name or target_form.screen_code,
        "screen_id": target_form.id, "screen_code": target_form.screen_code,
        "title": f"Complete approved launch-to-registration flow through the confirmed navigation path",
        "objective": "Complete the approved navigation path and successful registration operation as one end-to-end case.",
        "preconditions": "The app is installed; approved signup details and unique email fixture are available.",
        "navigation_steps": navigation_steps, "navigation_steps_structured": [],
        "execution_steps": exec_lines,
        "expected_results": [
            f"The approved signup action succeeds and reaches '{destination.screen_code}'.",
            f"The approved logged-in state is visible on '{destination.screen_code}'.",
        ],
        "final_expected_outcome": f"Successful registration reaches the approved logged-in state on '{destination.screen_code}'.",
        "expected_screens": [destination.screen_code], "actions": actions, "assertions": assertions,
        "required_locator_keys": required_keys,
        "required_locator_screen_codes": ({state_key: destination.screen_code} if state_key and state_locator else {}),
        "required_navigation_screen_ids_by_platform": route_waypoints,
        "locator_refs": loc_refs, "manual_checks": manual_checks,
        "android": "android" in platforms, "ios": "ios" in platforms,
        "automation_readiness": "draft|locators_available" if state_locator else "draft|manual_missing_locators",
        "blocked_reason": None, "clarification_required": None,
        "test_type": "E2E", "priority": "High",
        "automation_feasible": FEASIBILITY_AUTOMATABLE if state_locator else FEASIBILITY_MANUAL,
        "case_specific_test_data": operation_data.get("case_specific_data") or {},
        "metadata": {
            "rule": UNIV_RULE_ID, "scenario_id": scenario_id, "category": "multi_step",
            "scenario_type": "multi_step", "platform_variant": "both" if len(platforms) == 2 else platforms[0],
            "generation_evidence": "deterministic_evidence_interpretation",
            "source_evidence": qa_refs,
            "automation_recipe_available": bool(state_locator),
            "manual_validity": "valid", "locator_availability": "available" if state_locator else "missing",
            "objective": "Evidence-composed E2E from separately approved path and operation cases.",
            "composed_from_case_ids": [path_case.case_id, operation_case.case_id],
            "required_navigation_screen_ids_by_platform": route_waypoints,
            "outcome_evidence_refs": [route_qa_ref, outcome_qa_ref],
        },
        "source_trace": f"generated:evidence_composition|rule={UNIV_RULE_ID}|path={path_case.case_id}|operation={operation_case.case_id}|qa={route_qa.id},{outcome_qa.id}",
        "element_count": len(required_keys), "decorative_skipped": 0,
    }


def _is_submit_action_dict_for_candidate(action: dict[str, Any]) -> bool:
    if str(action.get("kind") or "").strip().lower() != "tap":
        return False
    key = str(action.get("locator_key") or action.get("automation_id") or "").casefold()
    label = str(action.get("label") or "").casefold()
    return any(token in key for token in ("btn_submit", "btn_send_email", "_submit")) or label in {
        "submit", "sign up", "log in", "send recovery email", "send email"
    }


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
    from app.services.ui_verification_rules import resolve_expected_control_state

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
        "test_type": "Transition",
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
    approved_qa_rows: list[Any] | None = None,
) -> dict[str, Any] | None:
    from app.services.ui_verification_rules import resolve_expected_control_state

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
            # Redundant screen-control visibility check is already covered by the screen's single
            # consolidated UI Verification case — never emit a weak 'Positive' visibility stub.
            return None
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
    emitted_test_type = "Transition" if confirmed_reactions else "Negative"
    return {
        "case_id": case_id,
        "category": "navigation" if confirmed_reactions else "functional",
        "inventory_item_id": f"functional:{screen.id}",
        "inventory_item_ids": func_inv_ids,
        "module": ctx["module"],
        "flow_id": ctx["flow_id"],
        "flow_sequence": flow_sequence,
        "target_screen": target,
        "screen_id": screen.id,
        "screen_code": screen.screen_code,
        "title": f"Verify error state validation message on {target}" if (not confirmed_reactions and ev.get("is_error_screen")) else f"Verify interactive elements on {target}",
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
        "test_type": emitted_test_type,
        "priority": "Medium",
        "automation_feasible": ctx["automation_feasible"],
        "case_specific_test_data": test_data,
        "metadata": {
            "rule": UNIV_RULE_ID,
            "category": "transition" if confirmed_reactions else "negative",
            "scenario_type": "transition" if confirmed_reactions else "negative",
            "missing_locator_count": len(missing),
        },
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
    approved_qa_rows: list[Any] | None = None,
) -> dict[str, Any] | None:
    """TC-GEN-UNIV-001 Section 2: Exactly one consolidated UI verification case per screen/state/platform variant.

    - Includes ALL meaningful UI elements (no truncation cap).
    - Excludes decorative, sample status-bar, and OS-owned controls with documented justification.
    - Uses soft assertions so all elements are evaluated before determining overall PASS/FAIL.
    - Records individual element-level verification steps, expected results, Figma node refs, and Automation IDs.
    - Separates manual validity, automation feasibility, locator availability, and runtime readiness.
    """
    from app.services.figma_locator_sync import extract_exact_figma_locator

    included: list[Element] = []
    excluded: list[dict[str, Any]] = []
    for el in elements:
        has_loc = bool(extract_exact_figma_locator(el))
        keep, reason = classify_ui_element(el, has_locator=has_loc)
        if keep:
            included.append(el)
        else:
            excluded.append(
                {
                    "element_id": el.id,
                    "name": el.name,
                    "type": el.type,
                    "figma_node_id": getattr(el, "figma_component_node", None),
                    "justification": reason,
                }
            )
    if not included:
        return None
    from app.services.ui_verification_rules import resolve_expected_control_state

    ctx = _shared_screen_context(
        screen=screen,
        elements=elements,
        flow=flow,
        flow_sequence=flow_sequence,
        verified_keys=verified_keys,
    )
    platform = detect_screen_platform(screen)
    nav_lines, nav_struct, nav_clarify = resolve_launch_journey(screen, flows, screen_by_id)
    has_nav = bool(nav_lines)
    if not nav_lines:
        nav_lines = _fallback_nav_lines(screen)
    else:
        nav_lines = [*_NAV_PATH_START_STEPS, *nav_lines[1:]]
    target = ctx["target_screen"]
    exec_lines = [
        f"Confirm screen '{target}' ({screen.screen_code}) layout is displayed (soft assertions enabled via SoftAssertionCollector)"
    ]
    expected = [
        f"All applicable locator-supported UI elements on '{target}' match design evidence"
    ]
    assertions: list[dict[str, Any]] = []
    manual_checks: list[str] = []
    excluded_no_locator: list[dict[str, Any]] = []
    available_loc_count = 0
    for el in included:
        label = (el.name or el.element_key or "element").strip()
        et = (el.type or "element").strip().lower()
        exact = extract_exact_figma_locator(el)
        loc_val = exact[1] if exact else None
        key = (el.element_key or loc_val or _locator_key_for(el)).strip()
        copy = (el.expected_copy or "").strip()
        node_ref = getattr(el, "figma_component_node", None)
        if loc_val:
            available_loc_count += 1
        base_assertion: dict[str, Any] = {
            "element_id": el.id,
            "element_name": label,
            "element_type": et,
            "figma_node_id": node_ref,
            "automation_id": loc_val,
            "locator_key": key if loc_val else None,
            "mandatory": True,
            "soft_assertion": True,
        }
        if loc_val and et in {"button", "toggle", "checkbox", "link", "tab", "dropdown"}:
            ctrl_state = resolve_expected_control_state(
                None,
                screen.project_id,
                screen,
                locator_key=key,
                automation_id=loc_val,
                label=label,
                approved_qa_rows=approved_qa_rows,
            )
            if ctrl_state == "disabled":
                exec_lines.append(f"[SoftAssert/Appium] Verify '{label}' ({et}, id='{loc_val}') is visible and disabled")
                expected.append(f"'{label}' is visible and disabled")
                base_assertion.update({"kind": "visible_and_disabled", "method": "appium"})
            else:
                exec_lines.append(f"[SoftAssert/Appium] Verify '{label}' ({et}, id='{loc_val}') is visible and enabled")
                expected.append(f"'{label}' is visible and enabled")
                base_assertion.update({"kind": "visible_and_enabled", "method": "appium"})
        elif loc_val and et == "input":
            exec_lines.append(f"[SoftAssert/Appium] Verify input '{label}' (id='{loc_val}') is visible, enabled, and shows expected placeholder/state")
            expected.append(f"Input '{label}' is visible, enabled, and matches design state")
            base_assertion.update({"kind": "input_state", "method": "appium", "expected_copy": copy or None})
        elif loc_val and copy:
            exec_lines.append(f"[SoftAssert/Appium] Verify '{label}' (id='{loc_val}') is visible with text '{copy}'")
            expected.append(f"'{label}' displays exact text '{copy}'")
            base_assertion.update({"kind": "text", "method": "appium", "expected_copy": copy})
        elif loc_val:
            exec_lines.append(f"[SoftAssert/Appium] Verify '{label}' ({et}, id='{loc_val}') is visible")
            expected.append(f"'{label}' is visible")
            base_assertion.update({"kind": "visible", "method": "appium"})
        else:
            # Locator absence affects automation eligibility, never case generation.
            # Keep a concrete, Figma-traceable manual check without creating a selector.
            excluded_no_locator.append({
                "element_id": el.id,
                "element_name": label,
                "element_type": et,
                "figma_node_id": node_ref,
                "reason": "no_valid_locator",
            })
            if copy:
                check = f"Manually verify '{label}' displays the exact approved copy '{copy}'"
                result = f"'{label}' displays exact approved copy '{copy}'"
            elif et == "input":
                check = f"Manually verify input '{label}' is present, editable, and matches its Figma design"
                result = f"Input '{label}' is present, editable, and matches Figma node '{node_ref or 'unavailable'}'"
            else:
                check = f"Manually compare '{label}' ({et}) with its Figma design on '{target}'"
                result = f"'{label}' ({et}) is present and matches the approved Figma design at node '{node_ref or 'unavailable'}'"
            exec_lines.append(f"[Manual] {check}")
            expected.append(result)
            manual_checks.append(check)
            continue
        assertions.append(base_assertion)

    locator_keys = _real_figma_locator_keys(included)
    required_element_ids = [int(el.id) for el in included if el.id is not None]
    feasibility, dims = classify_automation_feasibility(
        has_nav_path=has_nav,
        total_locator_targets=len(included),
        available_locators=available_loc_count,
        hardware_dependent=bool(ctx["blocked_reason"]),
    )
    clarify = nav_clarify if not has_nav else None
    platform_suffix = f" ({platform.upper()})" if platform in {"ios", "android"} else ""
    return {
        "case_id": case_id,
        "category": "ui",
        "scenario_type": "ui_verification",
        "inventory_item_id": f"ui:{screen.id}:{platform}",
        "inventory_item_ids": [f"ui:{screen.id}:el:{el.id}" for el in included],
        "module": ctx["module"],
        "flow_id": ctx["flow_id"],
        "flow_sequence": flow_sequence,
        "target_screen": target,
        "screen_id": screen.id,
        "screen_code": screen.screen_code,
        "title": f"Verify consolidated UI elements on {target}{platform_suffix}",
        "objective": f"Validate all meaningful UI elements, copy, visibility, and default states on '{target}' in one consolidated soft-assertion test case.",
        "preconditions": f"App installed; reach '{target}' via documented navigation path.",
        "navigation_steps": nav_lines,
        "navigation_steps_structured": nav_struct,
        "execution_steps": exec_lines,
        "expected_results": expected,
        "final_expected_outcome": f"Every meaningful UI element on '{target}' is verified by an approved locator or the listed manual check; any mandatory mismatch fails the case.",
        "expected_screens": [screen.screen_code],
        "actions": [],
        "assertions": assertions,
        "required_locator_keys": locator_keys,
        "required_element_ids": required_element_ids,
        "locator_refs": _locator_refs_for_elements(included, verified_keys),
        "android": platform in {"android", "both"},
        "ios": platform in {"ios", "both"},
        "automation_readiness": (
            "draft|hardware_blocked" if ctx["blocked_reason"]
            else ("draft|pending_locators" if excluded_no_locator else "draft|locators_available")
        ),
        "blocked_reason": ctx["blocked_reason"],
        "clarification_required": clarify,
        "test_type": "UI Verification",
        "priority": "Medium",
        "automation_feasible": feasibility,
        "case_specific_test_data": None,
        "metadata": {
            "rule": UNIV_RULE_ID,
            "category": "ui",
            "scenario_type": "ui_verification",
            "platform_variant": platform,
            "soft_assertion_collector": True,
            "included_element_count": len(included),
            "excluded_elements": excluded,
            "excluded_element_count": len(excluded),
            "excluded_elements_without_locator": excluded_no_locator,
            "excluded_without_locator_count": len(excluded_no_locator),
            "missing_locator_count": len(excluded_no_locator),
            "required_element_ids": required_element_ids,
            "manual_checks": manual_checks,
            "manual_element_count": len(manual_checks),
            "coverage_status": "pending_locators" if excluded_no_locator else "locators_available",
            "automation_feasibility": feasibility,
            **dims,
        },
        "source_trace": f"generated:ui|rule={UNIV_RULE_ID}|screen_id={screen.id}|platform={platform}",
        "element_count": len(included),
        "decorative_skipped": len(excluded),
    }


def _find_submit_control(elements: list[Element]) -> tuple[Element | None, str | None, str | None]:
    """Locate the primary submit/confirm/continue action button on a screen (universal)."""
    from app.services.figma_locator_sync import extract_exact_figma_locator

    submit_re = re.compile(
        r"\b(submit|sign\s*in|log\s*in|sign\s*up|create\s+account|register|continue|next|pay|confirm|save|send|verify|apply|done)\b",
        re.IGNORECASE,
    )
    buttons = [
        el
        for el in elements
        if (el.type or "").strip().lower() in {"button", "control", "link"}
    ]
    ranked: list[tuple[int, int, Element, str | None]] = []
    for index, el in enumerate(buttons):
        key = (el.element_key or "").strip().lower()
        label_blob = f"{el.name or ''} {el.expected_copy or ''}".strip()
        blob = f"{label_blob} {key}"
        # A form's back/forgot/toggle controls can contain "Log In" in their
        # context-rich Figma key or copy; they are not submission actions.
        if re.search(r"\b(back|forgot|privacy)\b|(?:^|[_\s])(?:toggle|open|back_to|forgot_)(?:[_\s]|$)|options", blob, re.I):
            continue
        if not submit_re.search(blob):
            continue
        exact = extract_exact_figma_locator(el)
        loc_val = exact[1] if exact else None
        explicit_submit = bool(re.search(r"(?:^|[_\s])(?:btn_)?submit(?:$|[_\s])", key))
        exact_cta = bool(re.fullmatch(r"\s*(submit|log\s*in|sign\s*in|sign\s*up|continue|next|confirm|save|send)\s*", label_blob, re.I))
        score = (100 if explicit_submit else 0) + (30 if exact_cta else 0) + (10 if (el.type or "").lower() == "button" else 0)
        ranked.append((score, -index, el, loc_val))
    if ranked:
        _, _, el, loc_val = max(ranked, key=lambda row: (row[0], row[1]))
        authored_label = str(el.expected_copy or "").strip()
        lbl = authored_label if authored_label and authored_label.lower() not in {"primary", "button", "submit button"} else None
        if not lbl:
            lbl, _ = resolve_semantic_control_label(el, loc_val)
        return el, lbl, loc_val
    return None, None, None


def _select_destination_state_indicator(
    screen: Screen, elements: list[Element]
) -> tuple[Element | None, str | None]:
    """Choose a Figma-backed business-state marker, excluding generic chrome.

    A top/status bar can carry a ``logged_in`` key while showing only a clock.
    It proves the destination screen rendered, but does not independently prove
    the authenticated state. Prefer a user/account marker on an explicitly
    authenticated destination, or an element explicitly named for the state.
    """
    from app.services.figma_locator_sync import extract_exact_figma_locator

    target_blob = f"{screen.screen_code or ''} {screen.name or ''}"
    target_is_authenticated = bool(
        re.search(r"\b(logged[ _-]*in|authenticated|signed[ _-]*in|account home)\b", target_blob, re.I)
    )
    explicit_state_re = re.compile(
        r"(?:logged[ _-]*in|authenticated|signed[ _-]*in|success(?:ful)?|confirmation|completed)", re.I
    )
    identity_re = re.compile(r"(?:user[ _-]*name|username|account[ _-]*(?:name|identity)|profile[ _-]*name|welcome)", re.I)
    utility_re = re.compile(r"(?:top[ _-]*bar|status[ _-]*bar|clock|battery|carrier|signal|wifi|navigation[ _-]*bar)", re.I)
    time_re = re.compile(r"^\s*\d{1,2}:\d{2}(?:\s*[ap]m)?\s*$", re.I)
    candidates: list[tuple[int, int, Element, str | None]] = []
    for index, element in enumerate(elements):
        key = str(element.element_key or "")
        name = str(element.name or "")
        copy = str(element.expected_copy or "")
        blob = f"{key} {name} {copy}"
        if utility_re.search(f"{key} {name}") or time_re.fullmatch(copy):
            continue
        explicit = bool(explicit_state_re.search(blob))
        identity = target_is_authenticated and bool(identity_re.search(blob))
        if not (explicit or identity):
            continue
        exact = extract_exact_figma_locator(element)
        rank = 100 if explicit else (70 if re.search(r"(?:username|user[ _-]*name|account|profile)", blob, re.I) else 50)
        candidates.append((rank, -index, element, exact[1] if exact else None))
    if not candidates:
        return None, None
    _, _, element, locator = max(candidates, key=lambda item: (item[0], item[1]))
    return element, locator


def build_positive_functional_candidate(
    *,
    screen: Screen,
    elements: list[Element],
    flows: list[NavFlow],
    screen_by_id: dict[int, Screen],
    flow: NavFlow | None,
    flow_sequence: int | None,
    verified_keys: set[str],
    case_id: str,
    destination_elements_by_screen: dict[int, list[Element]] | None = None,
) -> dict[str, Any] | None:
    """Emit a genuine Positive end-to-end functional operation case for a clean form screen.

    Requires at least one semantic input field AND a primary submit/action button.
    Uses concrete valid test data / approved fixtures for every field, emits real
    input + tap structured actions, checks submit readiness, and verifies an
    evidence-backed destination state when the approved design exposes one.
    """
    from app.services.figma_locator_sync import extract_exact_figma_locator

    if not is_clean_base_form_screen(screen, elements):
        return None
    submit_el, submit_label, submit_loc = _find_submit_control(elements)
    if not submit_el:
        return None

    inputs = [
        el
        for el in elements
        if (el.type or "").lower() in {"input", "textfield", "text_field", "edittext", "search"}
        or (el.element_key or "").lower().endswith("_input")
    ]
    resolved_inputs: list[tuple[Element, str, str | None, str, dict[str, Any]]] = []
    for el in inputs:
        exact = extract_exact_figma_locator(el)
        loc_val = exact[1] if exact else None
        lbl, is_gen = resolve_semantic_control_label(el, loc_val)
        if is_gen:
            continue
        lkey = (el.element_key or loc_val or _locator_key_for(el)).strip()
        prof = input_test_data_profile(el)
        pos_data = dict(prof.get("positive") or {"value": "ValidSample123", "partition": "valid_input"})
        if "email" in lkey.lower():
            if "signup" in lkey.lower() or "register" in lkey.lower():
                pos_data = {"fixture_ref": "FIXTURE_SIGNUP_EMAIL", "partition": "unique_signup_email"}
            elif "login" in lkey.lower():
                pos_data = {"fixture_ref": "FIXTURE_EXISTING_EMAIL", "partition": "approved_registered_email"}
        resolved_inputs.append((el, lbl, loc_val, lkey, pos_data))
    if not resolved_inputs:
        return None

    from app.services.ui_verification_rules import resolve_expected_control_state

    ctx = _shared_screen_context(
        screen=screen, elements=elements, flow=flow, flow_sequence=flow_sequence, verified_keys=verified_keys
    )
    platform = detect_screen_platform(screen)
    target = ctx["target_screen"]
    nav_lines, nav_struct, nav_clarify = resolve_launch_journey(screen, flows, screen_by_id)
    has_nav = bool(nav_lines)
    nav_lines = [*_NAV_PATH_START_STEPS, *nav_lines[1:]] if nav_lines else _fallback_nav_lines(screen)

    # Prefer a non-back, non-error outgoing transition (including sibling states of the same logical form)
    target_form_key = canonical_logical_form_key(screen)
    sibling_form_ids = {screen.id}
    for sid_s, sc_s in screen_by_id.items():
        if canonical_logical_form_key(sc_s) == target_form_key:
            sibling_form_ids.add(int(sid_s))
    dest_candidates: list[tuple[int, Screen, NavFlow, dict[str, Any]]] = []
    for f in flows:
        if f.from_screen_id not in sibling_form_ids or not f.to_screen_id:
            continue
        dst = screen_by_id.get(int(f.to_screen_id))
        if not dst or dst.id == screen.id or dst.id in sibling_form_ids:
            continue
        if re.search(r"\b(invalid|error|wrong|fail|incorrect)\b", f"{dst.name or ''} {dst.screen_code or ''}", re.IGNORECASE):
            continue
        st = _loads(f.steps_json) or {}
        if isinstance(st, dict) and st.get("superseded_by"):
            continue
        trig = st.get("trigger") if isinstance(st, dict) and isinstance(st.get("trigger"), dict) else {}
        act_str = f"{st.get('dfd_action') or ''} {trig.get('type') or ''} {trig.get('label') or ''} {st.get('dfd_label') or ''}".lower()
        if any(skip_tok in act_str for skip_tok in ("back", "forgot", "already have", "don't have", "show password", "hide password", "privacy")):
            continue
        rank = 0
        if f.from_screen_id == screen.id:
            rank += 1
        if any(win_tok in act_str for win_tok in ("succeeds", "success", "submit", "sign up", "log in", "send recovery")):
            rank -= 3
        if str(dst.screen_code or "").upper().startswith("CR_"):
            rank -= 2
        if isinstance(st, dict) and (st.get("dfd_confirmed") or str(st.get("status") or "").lower() == "approved"):
            rank -= 1
        dest_candidates.append((rank, dst, f, st if isinstance(st, dict) else {}))
    dest_candidates.sort(key=lambda item: (item[0], item[1].id))
    dest_screen: Screen | None = dest_candidates[0][1] if dest_candidates else None
    success_flow = dest_candidates[0][2] if dest_candidates else None
    success_flow_data = dest_candidates[0][3] if dest_candidates else {}
    state_el: Element | None = None
    state_locator: str | None = None
    if dest_screen is not None:
        state_el, state_locator = _select_destination_state_indicator(
            dest_screen, (destination_elements_by_screen or {}).get(dest_screen.id, [])
        )

    submit_lkey = (submit_el.element_key or submit_loc or _locator_key_for(submit_el)).strip()
    actions: list[dict[str, Any]] = []
    # NAV-PATH already synchronizes on the target screen; do not repeat that
    # navigation assertion in the case-specific Execution section.
    exec_steps: list[str] = []
    data_summary: dict[str, Any] = {}
    loc_keys: list[str] = []
    for el, lbl, loc_val, lkey, pos_data in resolved_inputs:
        val_desc = f"fixture '{pos_data['fixture_ref']}'" if pos_data.get("fixture_ref") else repr(pos_data.get("value", ""))
        exec_steps.append(f"Enter valid {val_desc} into '{lbl}'" + (f" (id='{loc_val}')" if loc_val else ""))
        actions.append({"kind": "input", "locator_key": lkey, "element_id": el.id, "automation_id": loc_val, "data": pos_data})
        data_summary[lbl] = pos_data
        if loc_val:
            loc_keys.append(lkey)
    exec_steps.append(f"Tap '{submit_label}'" + (f" (id='{submit_loc}')" if submit_loc else ""))
    actions.append({"kind": "tap", "locator_key": submit_lkey, "element_id": submit_el.id, "automation_id": submit_loc, "label": submit_label})
    if submit_loc:
        loc_keys.append(submit_lkey)
    if state_locator and state_el is not None:
        loc_keys.append((state_el.element_key or state_locator).strip())

    if not dest_screen:
        # Never emit a weak Positive functional case verifying only absence of crash/error.
        return None
    dst_lbl = _screen_label(dest_screen)
    flow_edge_id = success_flow_data.get("dfd_edge_id")
    qa_clarification_id = success_flow_data.get("qa_clarification_id")
    outcome_evidence_refs = [
        *( [f"dfd_edge:{flow_edge_id}"] if flow_edge_id else [] ),
        *( [f"qa_clarification_id:{qa_clarification_id}"] if qa_clarification_id else [] ),
    ]
    assertions: list[dict[str, Any]] = [
        {
            "kind": "enabled",
            "locator_key": submit_lkey,
            "phase": "before_submit",
            "before_action_locator_key": submit_lkey,
            "mandatory": True,
        },
        {"kind": "screen_visible", "screen_code": dest_screen.screen_code, "target_screen_id": dest_screen.id, "handle_os_permissions": True, "mandatory": True},
    ]
    if state_el is not None:
        assertions.append(
            {
                "kind": "visible",
                "locator_key": state_el.element_key or state_locator or "",
                "automation_id": state_locator,
                "element_id": state_el.id,
                "screen_code": dest_screen.screen_code,
                "target_screen_id": dest_screen.id,
                "source_state_screen_id": success_flow.from_screen_id if success_flow else None,
                "behavioral_oracle": "approved_destination_state",
                "evidence_refs": outcome_evidence_refs,
                "method": "appium" if state_locator else "manual_missing_locator",
                "figma_element_node_id": state_el.figma_component_node,
                "expected_copy": state_el.expected_copy or state_el.name,
                "mandatory": True,
            }
        )
    elif resolved_inputs:
        # If design has no named post-success state marker, preserve a valid manual
        # positive case and use the registered executable input-acceptance oracle.
        assertions.append(
            {
                "kind": "input_accepted",
                "locator_key": resolved_inputs[0][3],
                "phase": "before_submit",
                "before_action_locator_key": submit_lkey,
                "partition": resolved_inputs[0][4].get("partition") or "valid_input",
                "mandatory": True,
            }
        )
    expected_results = [
        f"'{submit_label}' is enabled after entering valid registered credentials",
        f"After successful authentication, the app reaches '{dst_lbl}' and displays its approved logged-in state indicator",
    ]
    exec_steps.insert(
        max(1, len(exec_steps) - 1),
        f"Verify '{submit_label}' is enabled after entering the valid registered credentials",
    )
    # The state check is executable immediately before submit, not an after-submit locator lookup.
    exec_steps.append("If a native Notification permission prompt appears, handle it with the approved OS permission handler")
    if state_el is not None:
        indicator = state_el.element_key or state_locator or state_el.name or "approved logged-in state indicator"
        exec_steps.append(f"Synchronize on '{dst_lbl}' and verify the approved logged-in state indicator '{indicator}'")

    total_targets = len(resolved_inputs) + 1 + (1 if state_el is not None else 0)
    avail_locs = sum(1 for _, _, lv, _, _ in resolved_inputs if lv) + (1 if submit_loc else 0) + (1 if state_locator else 0)
    feas, dims = classify_automation_feasibility(
        has_nav_path=has_nav,
        total_locator_targets=total_targets,
        available_locators=avail_locs,
        hardware_dependent=bool(ctx["blocked_reason"]),
    )
    scen_id = semantic_scenario_id(
        project_id=screen.project_id,
        screen_id=screen.id,
        platform=platform,
        category="positive",
        control_key=submit_lkey,
        partition="valid_form_submission",
        action_kind="fill_and_submit",
    )
    return {
        "case_id": case_id,
        "category": "positive",
        "scenario_type": "positive",
        "inventory_item_id": f"functional:{screen.id}:positive_submit",
        "inventory_item_ids": [f"functional:{screen.id}:el:{el.id}" for el, *_ in resolved_inputs],
        "module": ctx["module"],
        "flow_id": ctx["flow_id"],
        "flow_sequence": flow_sequence,
        "target_screen": target,
        "screen_id": screen.id,
        "screen_code": screen.screen_code,
        "title": f"Verify successful '{submit_label}' operation reaches '{dst_lbl}' from {target}",
        "objective": f"Verify complete positive business flow '{submit_label}' succeeds on '{target}' with all valid inputs.",
        "preconditions": "An active registered account exists and its approved email and password fixtures are configured.",
        "navigation_steps": nav_lines,
        "navigation_steps_structured": nav_struct,
        "execution_steps": exec_steps,
        "expected_results": expected_results,
        "final_expected_outcome": expected_results[-1],
        "expected_screens": [dest_screen.screen_code if dest_screen else screen.screen_code],
        "actions": actions,
        "assertions": assertions,
        "required_locator_keys": loc_keys,
        "required_locator_screen_codes": (
            {(state_el.element_key or state_locator or "").strip(): dest_screen.screen_code}
            if state_el is not None and state_locator
            else {}
        ),
        "manual_checks": (
            [f"On '{dst_lbl}', manually verify approved logged-in state indicator '{state_el.name or state_el.element_key}' (Figma node {state_el.figma_component_node})"]
            if state_el is not None and not state_locator
            else []
        ),
        "locator_refs": _locator_refs_for_elements([*(el for el, *_ in resolved_inputs), submit_el, *([state_el] if state_el is not None else [])], verified_keys),
        "android": platform in {"android", "both"},
        "ios": platform in {"ios", "both"},
        "automation_readiness": "draft|locators_available" if avail_locs == total_targets else "draft|manual_missing_locators",
        "blocked_reason": ctx["blocked_reason"],
        "clarification_required": nav_clarify if not has_nav else None,
        "test_type": "Positive",
        "priority": "High",
        "automation_feasible": feas,
        "case_specific_test_data": data_summary,
        "metadata": {
            "rule": UNIV_RULE_ID,
            "scenario_id": scen_id,
            "category": "positive",
            "scenario_type": "positive",
            "platform_variant": platform,
            "technique": "happy_path_business_operation",
            "automation_feasibility": feas,
            **dims,
        },
        "source_trace": f"generated:positive_business_op|rule={UNIV_RULE_ID}|screen_id={screen.id}",
        "element_count": total_targets,
        "decorative_skipped": 0,
    }


def build_independent_scenario_candidates(
    *,
    screen: Screen,
    elements: list[Element],
    flows: list[NavFlow],
    screen_by_id: dict[int, Screen],
    flow: NavFlow | None,
    flow_sequence: int | None,
    verified_keys: set[str],
    next_id_fn: Any,
) -> list[dict[str, Any]]:
    """TC-GEN-UNIV-002: Independent requirement- & partition-driven scenario generation.

    - Binds min/max constraints strictly per field (never leaks unrelated screen constraints).
    - Emits EVERY applicable negative partition independently (invalid, empty, no_match).
    - Includes real submit button taps inside structured `actions`.
    - Emits real behavioral assertions (never just `enabled` or `screen_visible`).
    - Classifies whitespace-only as `Edge`, NEVER `Boundary`.
    - Attaches stable `semantic_scenario_id` for duplicate-free idempotency.
    """
    from app.services.figma_locator_sync import extract_exact_figma_locator

    state_info = classify_screen_state(screen, elements)
    if state_info["state"] != "editable_form":
        return []

    from app.services.ui_verification_rules import resolve_expected_control_state

    ctx = _shared_screen_context(
        screen=screen,
        elements=elements,
        flow=flow,
        flow_sequence=flow_sequence,
        verified_keys=verified_keys,
    )
    platform = detect_screen_platform(screen)
    target = ctx["target_screen"]
    nav_lines, nav_struct, nav_clarify = resolve_launch_journey(screen, flows, screen_by_id)
    has_nav = bool(nav_lines)
    if not nav_lines:
        nav_lines = _fallback_nav_lines(screen)
    else:
        nav_lines = [*_NAV_PATH_START_STEPS, *nav_lines[1:]]

    submit_el, submit_label, submit_loc = _find_submit_control(elements)
    submit_lkey = (submit_el.element_key or submit_loc or _locator_key_for(submit_el)).strip() if submit_el else None

    def _submit_action() -> list[dict[str, Any]]:
        if not submit_el:
            return [{"kind": "trigger_validation", "screen_code": screen.screen_code, "note": "No explicit submit button identified in Figma"}]
        return [{"kind": "tap", "locator_key": submit_lkey, "element_id": submit_el.id, "automation_id": submit_loc, "label": submit_label}]

    out: list[dict[str, Any]] = []
    inputs = [
        el
        for el in ctx["actionable"]
        if (el.type or "").lower() in {"input", "textfield", "text_field", "edittext", "search"}
        or (el.element_key or "").lower().endswith("_input")
    ]
    for el in inputs:
        exact = extract_exact_figma_locator(el)
        loc_val = exact[1] if exact else None
        label, is_generic = resolve_semantic_control_label(el, loc_val)
        if is_generic:
            continue
        lkey = (el.element_key or loc_val or _locator_key_for(el)).strip()
        # Field-scoped constraints ONLY (never bleed Password constraint onto Email!)
        scoped = parse_field_scoped_constraints(label, el.expected_copy, getattr(screen, "design_notes", None))
        constraint_str = (
            " ".join(f"{k} {v}" for k, v in scoped.items()) if scoped else None
        )
        if (el.name or "").strip().lower() in {"form field", "text field", "input field", "input"}:
            class _ProxyEl:
                name = label
                element_key = loc_val or el.element_key
                expected_copy = el.expected_copy
            prof = input_test_data_profile(_ProxyEl(), constraint_text=constraint_str)  # type: ignore[arg-type]
        else:
            prof = input_test_data_profile(el, constraint_text=constraint_str)

        feas, dims = classify_automation_feasibility(
            has_nav_path=has_nav,
            total_locator_targets=1 + (1 if submit_el else 0),
            available_locators=(1 if loc_val else 0) + (1 if submit_loc else 0),
            hardware_dependent=bool(ctx["blocked_reason"]),
        )
        submit_step = (
            f"Tap '{submit_label}'" + (f" (id='{submit_loc}')" if submit_loc else "")
            if submit_el
            else "Trigger form submission / validation"
        )
        loc_keys = [k for k in (lkey if loc_val else None, submit_lkey if submit_loc else None) if k]
        loc_refs = _locator_refs_for_elements([el, *([submit_el] if submit_el else [])], verified_keys)

        # 1) POSITIVE valid partition (with behavioral acceptance assertion!)
        pos_data = prof.get("positive") or {}
        pos_part = str(pos_data.get("partition") or "valid")
        pos_val_desc = f"fixture '{pos_data['fixture_ref']}'" if pos_data.get("fixture_ref") else repr(pos_data.get("value", ""))
        pos_scen_id = semantic_scenario_id(
            project_id=screen.project_id, screen_id=screen.id, platform=platform,
            category="positive", control_key=lkey, partition=pos_part, action_kind="input_and_submit",
        )
        out.append(
            {
                "case_id": next_id_fn(),
                "category": "positive",
                "scenario_type": "positive",
                "inventory_item_id": f"functional:{screen.id}:el:{el.id}:positive:{pos_part}",
                "inventory_item_ids": [f"functional:{screen.id}:el:{el.id}"],
                "module": ctx["module"],
                "flow_id": ctx["flow_id"],
                "flow_sequence": flow_sequence,
                "target_screen": target,
                "screen_id": screen.id,
                "screen_code": screen.screen_code,
                "title": f"Verify valid input accepted for '{label}' on {target}",
                "objective": f"Verify equivalence partition '{pos_part}' for '{label}' on '{target}' succeeds without validation error.",
                "preconditions": f"Reach '{target}' via documented navigation path. Keep all unrelated inputs valid.",
                "navigation_steps": nav_lines,
                "navigation_steps_structured": nav_struct,
                "execution_steps": [
                    f"Confirm screen '{target}' is displayed",
                    f"Enter {pos_val_desc} into '{label}'" + (f" (id='{loc_val}')" if loc_val else ""),
                    f"Verify '{label}' accepts the valid value and no validation error is displayed",
                ],
                "expected_results": [
                    f"'{label}' accepts {pos_val_desc} with no validation error displayed",
                ],
                "final_expected_outcome": f"Valid input for '{label}' is accepted cleanly without unintended errors.",
                "expected_screens": [screen.screen_code],
                "actions": [
                    {"kind": "input", "locator_key": lkey, "element_id": el.id, "automation_id": loc_val, "data": pos_data},
                    *_submit_action(),
                ],
                "assertions": [
                    {"kind": "input_accepted", "locator_key": lkey, "automation_id": loc_val, "partition": pos_part},
                    {"kind": "no_validation_error", "screen_code": screen.screen_code},
                ],
                "required_locator_keys": loc_keys,
                "locator_refs": loc_refs,
                "android": platform in {"android", "both"},
                "ios": platform in {"ios", "both"},
                "automation_readiness": "draft|locators_available" if loc_val else "draft|manual_missing_locators",
                "blocked_reason": ctx["blocked_reason"],
                "clarification_required": nav_clarify if not has_nav else None,
                "test_type": "Field Validation",
                "priority": "High",
                "automation_feasible": feas,
                "case_specific_test_data": pos_data,
                "metadata": {
                    "rule": UNIV_RULE_ID,
                    "scenario_id": pos_scen_id,
                    "category": "field_validation",
                    "scenario_type": "field_validation",
                    "validation_kind": "valid_input",
                    "platform_variant": platform,
                    "technique": "equivalence_partitioning",
                    "element_id": el.id,
                    "partition": pos_part,
                    "automation_feasibility": feas,
                    **dims,
                },
                "source_trace": f"generated:positive|rule={UNIV_RULE_ID}|screen_id={screen.id}|element_id={el.id}|p={pos_part}",
                "element_count": 1,
                "decorative_skipped": 0,
            }
        )

        # 2) ALL APPLICABLE NEGATIVE partitions independently (NEVER suppress empty when invalid exists!)
        neg_keys = [k for k in ("negative_invalid", "negative_empty", "negative_no_match") if k in prof]
        for nk in neg_keys:
            neg_data = prof[nk]
            neg_part = str(neg_data.get("partition") or nk)
            neg_val_desc = f"fixture '{neg_data['fixture_ref']}'" if neg_data.get("fixture_ref") else repr(neg_data.get("value", ""))
            short_kind = nk.replace("negative_", "")
            neg_scen_id = semantic_scenario_id(
                project_id=screen.project_id, screen_id=screen.id, platform=platform,
                category="negative", control_key=lkey, partition=neg_part, action_kind="input_and_submit",
            )
            out.append(
                {
                    "case_id": next_id_fn(),
                    "category": "negative",
                    "scenario_type": "negative",
                    "inventory_item_id": f"functional:{screen.id}:el:{el.id}:negative:{short_kind}",
                    "inventory_item_ids": [f"functional:{screen.id}:el:{el.id}"],
                    "module": ctx["module"],
                    "flow_id": ctx["flow_id"],
                    "flow_sequence": flow_sequence,
                    "target_screen": target,
                    "screen_id": screen.id,
                    "screen_code": screen.screen_code,
                    "title": f"Verify {short_kind} input rejected for '{label}' on {target}",
                    "objective": f"Verify negative partition '{neg_part}' on '{label}' triggers rejection and keeps user on '{target}' (NAV-ERROR-STAY-001).",
                    "preconditions": f"Reach '{target}' via documented navigation path. Keep all unrelated inputs valid.",
                    "navigation_steps": nav_lines,
                    "navigation_steps_structured": nav_struct,
                    "execution_steps": [
                        f"Confirm screen '{target}' is displayed",
                        f"Keep all other fields valid and enter {neg_val_desc} into '{label}'" + (f" (id='{loc_val}')" if loc_val else ""),
                        submit_step,
                        f"Verify expected validation error is displayed and destination remains '{target}' (Approved Knowledge Base Rule)",
                    ],
                    "expected_results": [
                        f"Validation rejects '{neg_part}' input for '{label}' with an error state/message",
                        f"Destination remains '{target}' with no unintended navigation (Approved Knowledge Base Rule)",
                    ],
                    "final_expected_outcome": f"'{short_kind.capitalize()}' input rejected; user remains on '{target}'.",
                    "expected_screens": [screen.screen_code],
                    "actions": [
                        {"kind": "input", "locator_key": lkey, "element_id": el.id, "automation_id": loc_val, "data": neg_data},
                        *_submit_action(),
                    ],
                    "assertions": [
                        {"kind": "validation_error_displayed", "locator_key": lkey, "expected_partition": neg_part},
                        {"kind": "stays_on_screen", "screen_code": screen.screen_code},
                    ],
                    "required_locator_keys": loc_keys,
                    "locator_refs": loc_refs,
                    "android": platform in {"android", "both"},
                    "ios": platform in {"ios", "both"},
                    "automation_readiness": "draft|locators_available" if loc_val else "draft|manual_missing_locators",
                    "blocked_reason": ctx["blocked_reason"],
                    "clarification_required": nav_clarify if not has_nav else None,
                    "test_type": "Field Validation",
                    "priority": "High",
                    "automation_feasible": feas,
                    "case_specific_test_data": neg_data,
                    "metadata": {
                        "rule": UNIV_RULE_ID,
                        "scenario_id": neg_scen_id,
                        "category": "field_validation",
                        "scenario_type": "field_validation",
                        "validation_kind": f"negative_{short_kind}",
                        "platform_variant": platform,
                        "technique": "equivalence_partitioning",
                        "element_id": el.id,
                        "partition": neg_part,
                        "error_nav_rule": "NAV-ERROR-STAY-001",
                        "automation_feasibility": feas,
                        **dims,
                    },
                    "source_trace": f"generated:negative|rule={UNIV_RULE_ID}|screen_id={screen.id}|element_id={el.id}|p={short_kind}",
                    "element_count": 1,
                    "decorative_skipped": 0,
                }
            )

        # 3) CONFIRMED-CONSTRAINT 6-point BVA (ONLY when field-scoped constraints exist!)
        boundaries = prof.get("boundaries") or {}
        for bkey, bval in boundaries.items():
            is_reject = bkey in {"below_min", "above_max"}
            b_outcome = "rejected" if is_reject else "accepted"
            b_part = str(bval.get("partition") or bkey)
            b_scen_id = semantic_scenario_id(
                project_id=screen.project_id, screen_id=screen.id, platform=platform,
                category="boundary", control_key=lkey, partition=b_part, action_kind="input_and_submit",
            )
            out.append(
                {
                    "case_id": next_id_fn(),
                    "category": "boundary",
                    "scenario_type": "boundary",
                    "inventory_item_id": f"functional:{screen.id}:el:{el.id}:boundary:{bkey}",
                    "inventory_item_ids": [f"functional:{screen.id}:el:{el.id}"],
                    "module": ctx["module"],
                    "flow_id": ctx["flow_id"],
                    "flow_sequence": flow_sequence,
                    "target_screen": target,
                    "screen_id": screen.id,
                    "screen_code": screen.screen_code,
                    "title": f"Verify boundary '{bkey}' {b_outcome} for '{label}' on {target}",
                    "objective": f"Verify confirmed constraint boundary '{b_part}' is {b_outcome} on '{label}'.",
                    "preconditions": f"Reach '{target}' via documented navigation path. Keep all unrelated inputs valid.",
                    "navigation_steps": nav_lines,
                    "navigation_steps_structured": nav_struct,
                    "execution_steps": [
                        f"Confirm screen '{target}' is displayed",
                        f"Enter boundary value/length={bval.get('length_or_value')} ({b_part}) into '{label}'" + (f" (id='{loc_val}')" if loc_val else ""),
                        submit_step,
                    ],
                    "expected_results": [
                        (
                            f"'{label}' rejects value/length={bval.get('length_or_value')} with validation error and remains on '{target}'"
                            if is_reject
                            else f"'{label}' accepts value/length={bval.get('length_or_value')} with no validation error"
                        ),
                    ],
                    "final_expected_outcome": f"Boundary '{bkey}' (={bval.get('length_or_value')}) is {b_outcome} on '{target}'.",
                    "expected_screens": [screen.screen_code],
                    "actions": [
                        {"kind": "input", "locator_key": lkey, "element_id": el.id, "automation_id": loc_val, "data": bval},
                        *_submit_action(),
                    ],
                    "assertions": (
                        [
                            {"kind": "boundary_rejected", "locator_key": lkey, "expected_partition": b_part},
                            {"kind": "stays_on_screen", "screen_code": screen.screen_code},
                        ]
                        if is_reject
                        else [
                            {"kind": "boundary_accepted", "locator_key": lkey, "expected_partition": b_part},
                            {"kind": "no_validation_error", "screen_code": screen.screen_code},
                        ]
                    ),
                    "required_locator_keys": loc_keys,
                    "locator_refs": loc_refs,
                    "android": platform in {"android", "both"},
                    "ios": platform in {"ios", "both"},
                    "automation_readiness": "draft|locators_available" if loc_val else "draft|manual_missing_locators",
                    "blocked_reason": ctx["blocked_reason"],
                    "clarification_required": nav_clarify if not has_nav else None,
                    "test_type": "Field Validation",
                    "priority": "Medium",
                    "automation_feasible": feas,
                    "case_specific_test_data": bval,
                    "metadata": {
                        "rule": UNIV_RULE_ID,
                        "scenario_id": b_scen_id,
                        "category": "field_validation",
                        "scenario_type": "field_validation",
                        "validation_kind": f"boundary_{bkey}",
                        "platform_variant": platform,
                        "technique": "boundary_value_analysis",
                        "element_id": el.id,
                        "partition": b_part,
                        "expected_outcome": b_outcome,
                        "confirmed_constraints": prof.get("confirmed_constraints"),
                        "automation_feasibility": feas,
                        **dims,
                    },
                    "source_trace": f"generated:boundary|rule={UNIV_RULE_ID}|screen_id={screen.id}|element_id={el.id}|b={bkey}",
                    "element_count": 1,
                    "decorative_skipped": 0,
                }
            )

        # 4) EDGE scenarios (whitespace-only & special chars — NEVER misclassified as Boundary!)
        for ek in ("edge_whitespace", "edge_special_chars"):
            if ek not in prof:
                continue
            ed = prof[ek]
            e_part = str(ed.get("partition") or ek)
            e_short = ek.replace("edge_", "").replace("_", " ")
            e_scen_id = semantic_scenario_id(
                project_id=screen.project_id, screen_id=screen.id, platform=platform,
                category="edge", control_key=lkey, partition=e_part, action_kind="input_and_submit",
            )
            out.append(
                {
                    "case_id": next_id_fn(),
                    "category": "edge",
                    "scenario_type": "edge",
                    "inventory_item_id": f"functional:{screen.id}:el:{el.id}:edge:{ek}",
                    "inventory_item_ids": [f"functional:{screen.id}:el:{el.id}"],
                    "module": ctx["module"],
                    "flow_id": ctx["flow_id"],
                    "flow_sequence": flow_sequence,
                    "target_screen": target,
                    "screen_id": screen.id,
                    "screen_code": screen.screen_code,
                    "title": f"Verify {e_short} edge handling for '{label}' on {target}",
                    "objective": f"Verify edge behavior ('{e_part}') on '{label}' per approved validation rules.",
                    "preconditions": f"Reach '{target}' via documented navigation path. Keep all unrelated inputs valid.",
                    "navigation_steps": nav_lines,
                    "navigation_steps_structured": nav_struct,
                    "execution_steps": [
                        f"Confirm screen '{target}' is displayed",
                        f"Enter {repr(ed.get('value', ''))} into '{label}'" + (f" (id='{loc_val}')" if loc_val else ""),
                        *([submit_step] if ek == "edge_whitespace" else []),
                    ],
                    "expected_results": [
                        (
                            f"'{label}' rejects whitespace-only input with validation feedback and remains on '{target}'"
                            if ek == "edge_whitespace"
                            else f"'{label}' processes special characters safely without crash or unintended navigation from '{target}'"
                        ),
                    ],
                    "final_expected_outcome": f"Edge case '{e_part}' handled safely on '{target}'.",
                    "expected_screens": [screen.screen_code],
                    "actions": [
                        {"kind": "input", "locator_key": lkey, "element_id": el.id, "automation_id": loc_val, "data": ed},
                        *(_submit_action() if ek == "edge_whitespace" else []),
                    ],
                    "assertions": [
                        {"kind": "edge_behavior_verified", "locator_key": lkey, "expected_partition": e_part},
                        {"kind": "no_crash_or_unexpected_nav", "screen_code": screen.screen_code},
                    ],
                    "required_locator_keys": loc_keys,
                    "locator_refs": loc_refs,
                    "android": platform in {"android", "both"},
                    "ios": platform in {"ios", "both"},
                    "automation_readiness": "draft|locators_available" if loc_val else "draft|manual_missing_locators",
                    "blocked_reason": ctx["blocked_reason"],
                    "clarification_required": nav_clarify if not has_nav else None,
                    "test_type": "Field Validation",
                    "priority": "Medium",
                    "automation_feasible": feas,
                    "case_specific_test_data": ed,
                    "metadata": {
                        "rule": UNIV_RULE_ID,
                        "scenario_id": e_scen_id,
                        "category": "field_validation",
                        "scenario_type": "field_validation",
                        "validation_kind": f"edge_{ek}",
                        "platform_variant": platform,
                        "technique": "edge_case_analysis",
                        "element_id": el.id,
                        "partition": e_part,
                        "coverage_gaps": [prof["constraint_gap"]] if prof.get("constraint_gap") else [],
                        "automation_feasibility": feas,
                        **dims,
                    },
                    "source_trace": f"generated:edge|rule={UNIV_RULE_ID}|screen_id={screen.id}|element_id={el.id}|e={ek}",
                    "element_count": 1,
                    "decorative_skipped": 0,
                }
            )
        # 5) Documented composition/format rules (uppercase, lowercase, digit, special char)
        rule_blob = " | ".join(filter(None, [el.expected_copy, getattr(screen, "design_notes", None)]))
        for drule in extract_documented_field_rules(rule_blob):
            if "password" in label.lower() or "password" in drule["expected"].lower() or drule["rule"] in {"require_digit", "require_special_char"}:
                if "password" not in label.lower() and drule["rule"] in {"require_uppercase", "require_lowercase"}:
                    continue
                r_part = drule["partition"]
                r_scen_id = semantic_scenario_id(
                    project_id=screen.project_id, screen_id=screen.id, platform=platform,
                    category="field_validation", control_key=lkey, partition=r_part, action_kind="input_and_submit",
                )
                out.append(
                    {
                        "case_id": next_id_fn(),
                        "category": "field_validation",
                        "scenario_type": "field_validation",
                        "inventory_item_id": f"functional:{screen.id}:el:{el.id}:rule:{drule['rule']}",
                        "inventory_item_ids": [f"functional:{screen.id}:el:{el.id}"],
                        "module": ctx["module"],
                        "flow_id": ctx["flow_id"],
                        "flow_sequence": flow_sequence,
                        "target_screen": target,
                        "screen_id": screen.id,
                        "screen_code": screen.screen_code,
                        "title": f"Verify rule '{r_part}' rejected for '{label}' on {target}",
                        "objective": f"Verify documented rule '{drule['rule']}' on '{label}'.",
                        "preconditions": f"Reach '{target}' via documented navigation path. Keep all unrelated inputs valid.",
                        "navigation_steps": nav_lines,
                        "navigation_steps_structured": nav_struct,
                        "execution_steps": [
                            f"Confirm screen '{target}' is displayed",
                            f"Keep all other fields valid and enter {repr(drule['value'])} into '{label}'" + (f" (id='{loc_val}')" if loc_val else ""),
                            submit_step,
                        ],
                        "expected_results": [
                            drule["expected"],
                            f"Destination remains '{target}' with no unintended navigation",
                        ],
                        "final_expected_outcome": drule["expected"],
                        "expected_screens": [screen.screen_code],
                        "actions": [
                            {"kind": "input", "locator_key": lkey, "element_id": el.id, "automation_id": loc_val, "data": drule},
                            *_submit_action(),
                        ],
                        "assertions": [
                            {"kind": "validation_error_displayed", "locator_key": lkey, "expected_partition": r_part},
                            {"kind": "stays_on_screen", "screen_code": screen.screen_code},
                        ],
                        "required_locator_keys": loc_keys,
                        "locator_refs": loc_refs,
                        "android": platform in {"android", "both"},
                        "ios": platform in {"ios", "both"},
                        "automation_readiness": "draft|locators_available" if loc_val else "draft|manual_missing_locators",
                        "blocked_reason": ctx["blocked_reason"],
                        "clarification_required": nav_clarify if not has_nav else None,
                        "test_type": "Field Validation",
                        "priority": "High",
                        "automation_feasible": feas,
                        "case_specific_test_data": drule,
                        "metadata": {
                            "rule": UNIV_RULE_ID,
                            "scenario_id": r_scen_id,
                            "category": "field_validation",
                            "scenario_type": "field_validation",
                            "validation_kind": f"rule_{drule['rule']}",
                            "platform_variant": platform,
                            "technique": "documented_field_rule",
                            "element_id": el.id,
                            "partition": r_part,
                            "automation_feasibility": feas,
                            **dims,
                        },
                        "source_trace": f"generated:field_validation|rule={UNIV_RULE_ID}|screen_id={screen.id}|element_id={el.id}|r={drule['rule']}",
                        "element_count": 1,
                        "decorative_skipped": 0,
                    }
                )
    return out


def build_additional_candidate(**_kwargs: Any) -> dict[str, Any] | None:
    """Removed legacy combined bundle builder (TC-GEN-UNIV-001 Section 0).

    Combined generic 'Additional coverage on ...' bundles are permanently disabled.
    Independent positive/negative/boundary/edge scenarios are generated via
    `build_independent_scenario_candidates`.
    """
    return None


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
        "ui": ("verify ui presentation on ", "verify consolidated ui elements on "),
        "additional": ("additional coverage on ",),
    }
    prefixes = patterns_by_cat.get(category, ())
    for title in existing_titles:
        nt = _norm_title(title)
        for prefix in prefixes:
            if not nt.startswith(prefix):
                continue
            rest = nt[len(prefix) :]
            # Strip trailing " from app launch" / platform suffixes / " (kinds…)" suffixes used by builders.
            for suffix in (" from app launch", " (android)", " (ios)"):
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
    existing_ids, existing_titles, screens_with_cases, existing_scenarios, titles_by_screen, active_case_rows = (
        _existing_indexes(db, project_id)
    )
    existing_count = len(existing_ids)
    existing_active_count = len(active_case_rows)
    existing_historical_count = existing_count - existing_active_count
    active_categories = [c for c in (categories or list(DEFAULT_CATEGORIES)) if c in CATEGORIES]
    if not active_categories:
        active_categories = list(DEFAULT_CATEGORIES)

    if limit is not None and limit <= 0:
        inv = build_coverage_inventory(db, project_id, screen_ids=screen_ids or [])
        return {
            "existing_case_count": existing_count,
            "existing_total_case_count": existing_count,
            "existing_active_case_count": existing_active_count,
            "existing_historical_case_count": existing_historical_count,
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
            "existing_total_case_count": existing_count,
            "existing_active_case_count": existing_active_count,
            "existing_historical_case_count": existing_historical_count,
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
    builder_categories = [category for category in active_categories if category in builders]
    if any(category in {"positive", "negative", "boundary", "edge", "error_handling"} for category in active_categories):
        if "functional" not in builder_categories:
            builder_categories.append("functional")
    if any(category in {"transition", "alternate_path", "state_transition"} for category in active_categories):
        if "navigation" not in builder_categories:
            builder_categories.append("navigation")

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
    skipped_locator_excluded = 0
    from app.services.test_case_sequence import build_sequence_context, element_coverage_breakdown

    from app.models import QAClarification
    approved_qa_rows = list(
        db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.status == "approved",
            )
        ).all()
    )
    seq_ctx_android = build_sequence_context(db, project_id, platform="android") if "ui" in active_categories else None
    seq_ctx_ios = build_sequence_context(db, project_id, platform="ios") if "ui" in active_categories else None

    for screen in screens:
        if limit is not None and len(candidates) >= limit:
            break

        elements = elements_by_screen.get(screen.id, [])
        if not elements:
            # Element/locator inventory is needed by the generic UI/input builders,
            # but approved requirements, DFD, QA, and navigation evidence can still
            # define valid manual functional scenarios for this screen.
            skipped_empty += 1

        actionable = [el for el in elements if _is_actionable(el)]
        target = _screen_label(screen)

        flow, sequence = _pick_flow_for_screen(screen, flows, screen_by_id)
        verified = _verified_locator_keys(db, project_id, screen.id)

        for cat in builder_categories:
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
            if category_covered and cat != "functional":
                # TC-GEN-UNIV-001: NEVER create a second active UI case with "— gap coverage"
                # or re-insert an already-covered screen category.
                skipped_gap += 1
                continue
            # UI-LOC-001: locator coverage is an automation/readiness concern,
            # never a test-case generation gate. build_ui_candidate emits manual
            # checks for meaningful elements that do not yet have approved IDs.
            # TC-GEN-UNIV-001 Section 0: NEVER suppress functional/scenario generation
            # merely because another test case already exists for the same screen!

            if not elements:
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
                **({"approved_qa_rows": approved_qa_rows} if cat == "ui" else {}),
            )
            if not draft:
                if cat == "ui":
                    skipped_locator_excluded += 1
                elif cat == "functional" and not actionable:
                    skipped_decorative += 1
                proposed_ids.discard(case_id)
                continue
            nt = _norm_title(draft.get("title"))
            # Scope title uniqueness per screen so identical display names stay independent.
            title_key = f"{screen.id}:{nt}"
            if nt in titles_by_screen.get(screen.id, set()) or title_key in proposed_titles:
                duplicate_titles.append(draft.get("title") or case_id)
                skipped_title += 1
                proposed_ids.discard(case_id)
                continue
            proposed_ids.add(case_id)
            proposed_titles.add(title_key)
            candidates.append(draft)

        # Legacy generic gap-fill (duplicate UI "— gap coverage" + generic tap/input/toggle
        # templates) has been permanently removed per TC-GEN-UNIV-001.
        # Uncovered transitions and input controls are handled exclusively by the
        # authoritative evidence-backed builders below.
        if not actionable and not any(c["screen_id"] == screen.id for c in candidates):
            skipped_decorative += 1

    def _alloc_case_id() -> str:
        nonlocal next_seq
        while True:
            cid_local = f"{CASE_PREFIX}-{next_seq:04d}"
            next_seq += 1
            if cid_local not in proposed_ids:
                proposed_ids.add(cid_local)
                return cid_local

    # Emit ONE genuine Positive business-operation case per clean logical form screen.
    from app.services.requirement_scenario_resolver import SCENARIO_FAMILIES
    requested_scenario_families = set(SCENARIO_FAMILIES) if "functional" in active_categories else (
        set(active_categories).intersection(SCENARIO_FAMILIES)
    )
    if "functional" in active_categories or "positive" in active_categories:
        seen_pos_forms: set[tuple[str, str]] = set()
        for screen in sorted(screens, key=lambda s: (0 if is_clean_base_form_screen(s) else 1, _screen_priority_rank(s))):
            if limit is not None and len(candidates) >= limit:
                break
            elements = elements_by_screen.get(screen.id, [])
            if not elements:
                continue
            fkey = canonical_logical_form_key(screen)
            if fkey in seen_pos_forms:
                continue
            flow, sequence = _pick_flow_for_screen(screen, flows, screen_by_id)
            verified = _verified_locator_keys(db, project_id, screen.id)
            cid_pos = _alloc_case_id()
            pos_cand = build_positive_functional_candidate(
                screen=screen,
                elements=elements,
                flows=flows,
                screen_by_id=screen_by_id,
                flow=flow,
                flow_sequence=sequence,
                verified_keys=verified,
                case_id=cid_pos,
                destination_elements_by_screen=elements_by_screen,
            )
            if not pos_cand:
                proposed_ids.discard(cid_pos)
                continue
            nt_pos = _norm_title(pos_cand.get("title"))
            if nt_pos in titles_by_screen.get(screen.id, set()) or f"{screen.id}:{nt_pos}" in proposed_titles:
                proposed_ids.discard(cid_pos)
                continue
            seen_pos_forms.add(fkey)
            proposed_titles.add(f"{screen.id}:{nt_pos}")
            candidates.append(pos_cand)

    # Generate Field Validation cases ONCE per logical form + field + rule + platform
    # ONLY from clean editable base source states (never error/keyboard/filled visual frames!).
    if ("functional" in active_categories or any(c in active_categories for c in ("positive", "negative", "boundary"))):
        ordered_form_screens = [
            s
            for s in sorted(
                screens,
                key=lambda s: (0 if is_clean_base_form_screen(s, elements_by_screen.get(s.id, [])) else 1, _screen_priority_rank(s)),
            )
            if classify_screen_state(s, elements_by_screen.get(s.id, []))["state"] == "editable_form"
        ]
        seen_logical_field_rules: set[tuple[str, str, str, str]] = set()
        for screen in ordered_form_screens:
            if limit is not None and len(candidates) >= limit:
                break
            elements = elements_by_screen.get(screen.id, [])
            if not elements:
                continue
            form_name, form_plat = canonical_logical_form_key(screen)
            flow, sequence = _pick_flow_for_screen(screen, flows, screen_by_id)
            verified = _verified_locator_keys(db, project_id, screen.id)
            existing_screen_titles = titles_by_screen.get(screen.id, set())
            for ind in build_independent_scenario_candidates(
                screen=screen,
                elements=elements,
                flows=flows,
                screen_by_id=screen_by_id,
                flow=flow,
                flow_sequence=sequence,
                verified_keys=verified,
                next_id_fn=_alloc_case_id,
            ):
                if limit is not None and len(candidates) >= limit:
                    break
                ind_meta = ind.get("metadata") or {}
                ind_locs = ind.get("required_locator_keys") or []
                field_id = str(ind_locs[0] if ind_locs else ind_meta.get("element_id") or "").lower()
                part_id = str(ind_meta.get("partition") or ind_meta.get("validation_kind") or "").lower()
                logical_key = (form_name, form_plat, field_id, part_id)
                if logical_key in seen_logical_field_rules:
                    skipped_gap += 1
                    proposed_ids.discard(ind["case_id"])
                    continue
                nt_ind = _norm_title(ind.get("title"))
                title_key = f"{screen.id}:{nt_ind}"
                if nt_ind in existing_screen_titles or title_key in proposed_titles:
                    # Also mark this logical form+field+rule covered so sibling visual states
                    # (Filled / Show Password / Error) never re-generate duplicate validations!
                    seen_logical_field_rules.add(logical_key)
                    skipped_gap += 1
                    proposed_ids.discard(ind["case_id"])
                    continue
                seen_logical_field_rules.add(logical_key)
                proposed_titles.add(title_key)
                candidates.append(ind)

    # TC-GEN-UNIV-003: Automatically expand evidence-backed non-input functional scenarios
    # (permission, connectivity, interruption, recovery, persistence, hardware, integration)
    # from RequirementMapping, Screen.design_notes, Element.expected_copy, and Screen.name.
    from app.services.requirement_scenario_resolver import build_requirement_driven_non_input_candidates
    from app.services.test_coverage_inventory import _requirements_for_screen

    scenario_qa_clarifications: list[dict[str, Any]] = []
    seen_scenario_inventory_ids: set[str] = set()
    scenario_definitions: dict[str, str] = {}
    accepted_evidence_scenarios: list[dict[str, Any]] = []

    if requested_scenario_families:
        for screen in screens:
            if limit is not None and len(candidates) >= limit:
                break
            elements = elements_by_screen.get(screen.id, [])
            reqs = _requirements_for_screen(db, project_id, screen)
            flow, sequence = _pick_flow_for_screen(screen, flows, screen_by_id)
            nav_l, nav_s, nav_c = resolve_launch_journey(screen, flows, screen_by_id)
            has_n = bool(nav_l)
            nav_l = [*_NAV_PATH_START_STEPS, *nav_l[1:]] if nav_l else _fallback_nav_lines(screen)
            actionable = [el for el in elements if _is_actionable(el)]
            blocked_r = _hardware_blocked(screen, actionable, flow)
            existing_screen_titles = titles_by_screen.get(screen.id, set())
            for req_cand in build_requirement_driven_non_input_candidates(
                db=db,
                project_id=project_id,
                screen=screen,
                elements=elements,
                requirements=reqs,
                flows=flows,
                module=_screen_module(screen),
                target_screen=_screen_label(screen),
                nav_lines=nav_l,
                nav_struct=nav_s,
                has_nav=has_n,
                nav_clarify=nav_c,
                blocked_reason=blocked_r,
                flow_id=flow.flow_key if flow else None,
                flow_sequence=sequence,
                next_id_fn=_alloc_case_id,
                seen_scenario_ids=seen_scenario_inventory_ids,
                scenario_definitions=scenario_definitions,
                clarifications=scenario_qa_clarifications,
                requested_families=requested_scenario_families,
            ):
                if limit is not None and len(candidates) >= limit:
                    break
                if any(_same_logical_scenario(req_cand, prior, screen_by_id) for prior in active_case_rows) or any(
                    _same_logical_scenario(req_cand, prior, screen_by_id) for prior in accepted_evidence_scenarios
                ):
                    skipped_gap += 1
                    proposed_ids.discard(str(req_cand.get("case_id") or ""))
                    continue
                nt_req = _norm_title(req_cand.get("title"))
                title_key = f"{screen.id}:{nt_req}"
                if nt_req in existing_screen_titles or title_key in proposed_titles:
                    skipped_gap += 1
                    proposed_ids.discard(req_cand["case_id"])
                    continue
                proposed_titles.add(title_key)
                candidates.append(req_cand)
                accepted_evidence_scenarios.append(req_cand)

    # Compose a complete E2E only when two already-approved cases meet at the
    # same screen: one supplies an explicitly confirmed platform path and the
    # other supplies a successful form operation with its own approved outcome.
    # This preserves each source case and lets every missing UI ID remain a
    # manual/Pending Locators concern instead of suppressing the functional case.
    if "functional" in active_categories or "multi_step" in active_categories:
        composed_screens_by_code: dict[str, Screen] = {}
        for mapped_screen in screen_by_id.values():
            code = str(mapped_screen.screen_code or "").strip().casefold()
            if code:
                composed_screens_by_code[code] = mapped_screen
                composed_screens_by_code.setdefault(code.split("__", 1)[0], mapped_screen)
        approved_qa_by_id = {int(row.id): row for row in approved_qa_rows}
        for path_case in active_case_rows:
            if limit is not None and len(candidates) >= limit:
                break
            path_data = _loads(path_case.test_data) or {}
            path_meta = path_data.get("metadata") if isinstance(path_data.get("metadata"), dict) else {}
            source_evidence = path_meta.get("source_evidence")
            if not isinstance(source_evidence, dict) or not isinstance(source_evidence.get("confirmed_path"), list):
                continue
            for operation_case in active_case_rows:
                if limit is not None and len(candidates) >= limit:
                    break
                operation_data = _loads(operation_case.test_data) or {}
                operation_meta = operation_data.get("metadata") if isinstance(operation_data.get("metadata"), dict) else {}
                if str(operation_meta.get("scenario_type") or "").casefold() != "positive":
                    continue
                if path_case.id == operation_case.id or path_case.screen_id != operation_case.screen_id:
                    continue
                candidate_id = _alloc_case_id()
                composed = _compose_approved_path_e2e_candidate(
                    db=db, project_id=project_id, path_case=path_case, operation_case=operation_case,
                    screens_by_id=screen_by_id, screens_by_code=composed_screens_by_code,
                    approved_qa_by_id=approved_qa_by_id, case_id=candidate_id,
                )
                if composed is None:
                    proposed_ids.discard(candidate_id)
                    continue
                if any(_same_logical_scenario(composed, prior, screen_by_id) for prior in active_case_rows) or any(
                    _same_logical_scenario(composed, prior, screen_by_id) for prior in accepted_evidence_scenarios
                ):
                    proposed_ids.discard(candidate_id)
                    skipped_gap += 1
                    continue
                title_key = f"{composed['screen_id']}:{_norm_title(composed.get('title'))}"
                if title_key in proposed_titles or _norm_title(composed.get("title")) in titles_by_screen.get(composed["screen_id"], set()):
                    proposed_ids.discard(candidate_id)
                    skipped_gap += 1
                    continue
                proposed_titles.add(title_key)
                candidates.append(composed)
                accepted_evidence_scenarios.append(composed)

    # Category-only requests retain only the requested logical family after the shared
    # functional/navigation builders expand their established candidates.
    if "functional" not in active_categories and "navigation" not in active_categories:
        requested_types = set(active_categories)
        if "ui" in requested_types:
            requested_types.add("ui_verification")
        candidates = [
            candidate for candidate in candidates
            if (
                str((candidate.get("metadata") or {}).get("scenario_type") or candidate.get("category") or "")
                .strip().lower().replace("-", "_").replace(" ", "_") in requested_types
                or str(candidate.get("category") or "").strip().lower().replace("-", "_").replace(" ", "_") in requested_types
            )
        ]

    _apply_nav_path_templates(db, project_id, candidates)
    from app.services.generation_evidence import enforce_candidate_evidence
    for candidate in candidates:
        enforce_candidate_evidence(candidate)

    # Drop candidates whose primary inventory anchor is already satisfied by an active case.
    covered_inv = existing_categories
    deduped: list[dict[str, Any]] = []
    skipped_dup_inventory = 0
    for cand in candidates:
        primary = cand.get("inventory_item_id")
        if primary and str(primary) in covered_inv:
            skipped_dup_inventory += 1
            proposed_ids.discard(str(cand.get("case_id") or ""))
            continue
        extra_ids = [str(x) for x in (cand.get("inventory_item_ids") or []) if x]
        if extra_ids and all(x in covered_inv for x in extra_ids):
            skipped_dup_inventory += 1
            proposed_ids.discard(str(cand.get("case_id") or ""))
            continue
        deduped.append(cand)
    candidates = deduped

    if requested_scenario_families:
        # Evidence-absent scenario families remain visible as coverage gaps. Only ask
        # contextual questions when an approved source documents behavior but omits a
        # required trigger or outcome; never request generic family-wide JSON.
        pass
    scenario_qa_clarifications = list({
        str(item.get("question_key")): item for item in scenario_qa_clarifications if item.get("question_key")
    }.values())

    coverage_report = build_coverage_report(inventory, candidates, duplicate_titles=duplicate_titles)
    return {
        "existing_case_count": existing_count,
        "existing_total_case_count": existing_count,
        "existing_active_case_count": existing_active_count,
        "existing_historical_case_count": existing_historical_count,
        "candidates": candidates,
        "candidate_count": len(candidates),
        "scenario_qa_clarifications": scenario_qa_clarifications,
        "skipped_existing_title": skipped_title,
        "skipped_existing_screen": skipped_screen,
        "skipped_decorative_only": skipped_decorative,
        "skipped_no_elements": skipped_empty,
        "skipped_gaps_already_covered": skipped_gap,
        "skipped_duplicate_inventory": skipped_dup_inventory,
        "skipped_locator_excluded_ui": skipped_locator_excluded,
        "coverage_inventory": inventory,
        "coverage_report": coverage_report,
        "message": (
            f"Generated {len(candidates)} draft candidate(s) "
            f"({','.join(active_categories)}); existing suite={existing_active_count} active / "
            f"{existing_count} total ({existing_historical_count} historical)"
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
    # RULE 3: Navigation steps only reach the target screen; do NOT include
    # intermediate screen verification in Expected Results.
    return _format_numbered([str(x) for x in (candidate.get("expected_results") or [])])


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
            automation_tag=cand.get("automation_tag_override") or _automation_tag_for(
                cand.get("automation_feasible"), cand.get("blocked_reason"), cand.get("automation_readiness")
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
        from app.services.test_case_incremental import (
            compute_generation_source_fingerprint,
            store_generation_source_fingerprint,
        )

        store_generation_source_fingerprint(
            db, project_id, compute_generation_source_fingerprint(db, project_id)
        )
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
    if not dry_run and limit is not None:
        effective_limit = limit
    else:
        effective_limit = limit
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

    from app.services.test_case_incremental import build_generation_preview

    result["generation_preview"] = build_generation_preview(db, project_id, built)

    if dry_run:
        prev = result["generation_preview"]
        result["message"] = (
            f"Dry-run preview: {built['candidate_count']} new candidate(s); "
            f"{prev.get('existing_active', built['existing_case_count'])} active / "
            f"{prev.get('existing_total', built['existing_case_count'])} total existing; "
            f"{prev.get('duplicate_candidates_excluded', 0)} duplicate(s) excluded"
            f"{skip_note}"
        )
        return result

    insert_info = insert_candidates(db, project_id, built["candidates"])
    result.update(insert_info)
    from app.services.requirement_scenario_resolver import persist_scenario_clarifications

    result["qa_clarifications_created"] = persist_scenario_clarifications(
        db, project_id, built.get("scenario_qa_clarifications") or []
    )
    built_after = {**built, "candidate_count": 0, "candidates": []}
    result["generation_preview"] = build_generation_preview(db, project_id, built_after)
    # Re-count after insert for confirmation.
    result["existing_case_count"] = (
        db.scalar(select(func.count()).select_from(TestCase).where(TestCase.project_id == project_id))
        or 0
    )
    from app.services.universal_tc_rules import is_active_case

    result["existing_total_case_count"] = result["existing_case_count"]
    result["existing_active_case_count"] = sum(
        1 for row in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all()
        if is_active_case(row)
    )
    result["existing_historical_case_count"] = (
        result["existing_total_case_count"] - result["existing_active_case_count"]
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
    approve_all_eligible: bool = False,
    platform: str = "android",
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
        STATUS_NOT_APPLICABLE,
        blocked_reasons,
        build_nav_path_context,
        ensure_gap_clarifications,
        ensure_launch_screen_clarification,
        validate_case,
    )

    normalized = (status or "approved").strip().lower()
    if normalized not in {"approved", "rejected", "draft"}:
        raise ValueError("status must be 'approved', 'rejected', or 'draft'")

    from app.services.test_case_review_eligibility import approval_eligibility_summary

    stmt = select(TestCase).where(TestCase.project_id == project_id)
    if approve_all_eligible and normalized == "approved":
        summary = approval_eligibility_summary(db, project_id, platform=platform)
        eligible_ids = summary.get("draft_ready_for_approval_case_ids") or []
        if not eligible_ids:
            na = int(summary.get("not_applicable_on_platform_count") or 0)
            tech = int((summary.get("counts") or {}).get("technical_blocker") or 0)
            qa = int((summary.get("counts") or {}).get("blocked_by_qa") or 0)
            return {
                "updated": 0,
                "status": normalized,
                "case_ids": [],
                "message": (
                    "No draft cases are ready for approval on this platform."
                    + (f" {na} not applicable on this platform." if na else "")
                    + (f" {tech} technical blocker(s)." if tech else "")
                    + (f" {qa} blocked by QA." if qa else "")
                ).strip(),
                "nav_path_rejected": [],
                "nav_path_warnings": [],
                "eligibility_summary": summary,
                "skipped": {
                    "not_applicable_on_platform": na,
                    "technical_blocker": tech,
                    "blocked_by_qa": qa,
                },
            }
        case_ids = eligible_ids
        approve_all_drafts = False
    if approve_all_drafts:
        stmt = stmt.where((TestCase.approval_status.is_(None)) | (TestCase.approval_status == "draft"))
    elif case_ids:
        stmt = stmt.where(TestCase.case_id.in_(case_ids))
    else:
        return {"updated": 0, "status": normalized, "case_ids": [], "message": "No test cases selected"}

    rows = list(db.scalars(stmt).all())
    if approve_all_drafts and rows:
        from app.services.portal_platform import evaluate_case_platform_applicability

        screens_by_id = {
            s.id: s
            for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
        }
        scoped: list[TestCase] = []
        skipped_na: list[str] = []
        for row in rows:
            screen_row = screens_by_id.get(row.screen_id)
            if (
                evaluate_case_platform_applicability(row, screen_row, platform=platform).get("status")
                == "not_applicable"
            ):
                skipped_na.append(row.case_id)
                continue
            scoped.append(row)
        rows = scoped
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
    nav_ctx = (
        tc_seq.build_sequence_context(db, project_id, platform=platform)
        if normalized == "approved" and rows
        else None
    )
    launch_question = ensure_launch_screen_clarification(db, nav_ctx) if nav_ctx is not None else None
    for row in rows:
        if nav_ctx is not None:
            data = parse_structured_test_data(row) or {}
            meta = data.get("metadata") or {}
            # Auto-reclassify mislabeled Transition cases before applying the Positive assertion gate
            acts_kinds = {str(a.get("kind") or "").lower() for a in (data.get("actions") or []) if isinstance(a, dict)}
            if (row.test_type or "").strip().lower() == "positive" and acts_kinds == {"verify_figma_transition"}:
                row.test_type = "Transition"
            # The Review/Approve All Eligible preview and commit path call this same
            # universal quality validator; do not maintain a second set of rules here.
            from app.services.case_quality import evaluate_case_quality

            quality = evaluate_case_quality(db, project_id, row, platform=platform)
            if not quality["eligible"]:
                reason_txt = quality.get("reason") or "Test-case quality validation failed."
                nav_rejected.append({
                    "case_id": row.case_id,
                    "rule": quality.get("rule") or UNIV_RULE_ID,
                    "nav_path_status": quality.get("status") or "rejected_quality_gate",
                    "reasons": [reason_txt],
                    "missing_requirement": reason_txt,
                    "affected_step": "Test-case actions, assertions, and linked evidence",
                    "evidence_checked": ["TC-GEN-UNIV-001 quality validator", "assertion registry", "approved Figma/DFD/QA evidence"],
                    "auto_resolution_reason": "Shared deterministic quality validation used by Review and Approve All Eligible.",
                    "blocking_clarification_ids": [],
                    "related_clarification_ids": [],
                })
                continue
            v = validate_case(nav_ctx, row)
            if v["status"] == STATUS_NOT_APPLICABLE:
                continue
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

        remap_project_test_case_locators(
            db,
            project_id,
            platform=platform,
            case_ids=updated_ids,
            normalize_strategies=False,
            commit=False,
        )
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
