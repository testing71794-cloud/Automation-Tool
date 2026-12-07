"""NAV-PATH-001 — deterministic navigation completeness validation and correction (zero AI).

Every test case must be self-contained: clean-state init → app launch → every intermediate screen
(verified before the next action) → Figma-located navigation actions → target screen → case actions.

Launch-to-target paths are resolved only from confirmed navigation edges (Figma, QA-approved,
Approved Knowledge Base Rule same-screen edges). Missing or ambiguous navigation is never assumed:
the case is reported ``blocked_by_qa`` with QA clarification references.
"""
from __future__ import annotations

import json
import re
from collections import deque
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import GeneratedScript, Locator, NavFlow, QAClarification, Screen, TestCase
from app.services.figma_locator_sync import FIGMA_PROVENANCE_SOURCES
from app.services.knowledge import (
    NAV_PATH_RULE_ID,
    NAV_PATH_RULE_KEY,
    PERMANENT_NAV_ERROR_RULE_KEY,
    RESOLUTION_SOURCE_KB_RULE,
    ensure_nav_path_kb_rule,
)
STATUS_COMPLETE = "complete"
STATUS_INCOMPLETE = "incomplete"
STATUS_BLOCKED = "blocked_by_qa"

LAUNCH_SCREEN_QUESTION_KEY = "nav-path:launch-screen"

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
_SWIPE_TRIGGER_TYPES = {"ON_DRAG", "SWIPE", "ON_SWIPE"}
_EVIDENCE_RANK = {
    "figma_reaction": 0,
    "qa_clarification": 0,
    "clarified": 0,
    "approved_dfd": 0,
    "documentation_connector": 1,
    "documentation_map_row": 2,
    "tid_name_match": 3,
}
_BAD_LOCATOR_STATUSES = {"stale", "duplicate", "missing", "invalid"}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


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


def build_nav_path_context(db: Session, project_id: int, *, platform: str = "android") -> dict[str, Any]:
    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    flow_rows = {
        f.id: f for f in db.scalars(select(NavFlow).where(NavFlow.project_id == project_id)).all()
    }
    adj: dict[int, list[dict[str, Any]]] = {}
    in_deg: dict[int, int] = {sid: 0 for sid in screens}
    self_edges: dict[int, list[dict[str, Any]]] = {}
    for f in sorted(flow_rows.values(), key=lambda r: r.id):
        # Same confirmed-edge semantics as nav_flows.build_nav_flow_graph (tolerant of legacy DFD payloads).
        payload = _loads(f.steps_json, {})
        if payload.get("superseded_by"):
            continue
        if payload.get("kind") == "unresolved" and payload.get("resolution") == "clarified":
            continue
        src, dst = f.from_screen_id, f.to_screen_id
        if src not in screens or dst not in screens:
            continue
        trigger = payload.get("trigger") if isinstance(payload.get("trigger"), dict) else {}
        edge = {
            "id": f.id,
            "flow_key": f.flow_key,
            "from_screen_id": src,
            "to_screen_id": dst,
            "evidence": payload.get("evidence"),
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
        if loc.source not in FIGMA_PROVENANCE_SOURCES and not loc.figma_element_node_id:
            continue
        locators_by_screen.setdefault(loc.screen_id, {}).setdefault(loc.element_key, loc)

    clarifs = list(
        db.scalars(
            select(QAClarification).where(QAClarification.project_id == project_id).order_by(QAClarification.id)
        ).all()
    )
    open_nav_by_screen: dict[int, list[QAClarification]] = {}
    by_key: dict[str, QAClarification] = {}
    for q in clarifs:
        by_key[q.question_key] = q
        if q.status in {"open", "answered"} and q.category == "navigation" and q.screen_id is not None:
            open_nav_by_screen.setdefault(q.screen_id, []).append(q)

    ctx: dict[str, Any] = {
        "project_id": project_id,
        "platform": platform,
        "screens": screens,
        "adj": adj,
        "in_deg": in_deg,
        "self_edges": self_edges,
        "locators_by_screen": locators_by_screen,
        "open_nav_by_screen": open_nav_by_screen,
        "clarifs_by_key": by_key,
    }
    ctx["entry"] = resolve_entry_screen(ctx, flow_rows)
    return ctx


def _candidate_entry_screens(ctx: dict[str, Any]) -> list[int]:
    from app.services.execution_plan_builder import _find_root_screens

    return _find_root_screens(ctx["screens"], ctx["adj"], ctx["in_deg"])


def resolve_entry_screen(ctx: dict[str, Any], flow_rows: dict[int, NavFlow]) -> dict[str, Any]:
    """Launch screen: Figma flow starting point → QA-approved answer → unresolved (ask QA)."""
    screens = ctx["screens"]
    for f in sorted(flow_rows.values(), key=lambda r: r.id):
        payload = _loads(f.steps_json, {})
        if payload.get("kind") == "flow_starting_point" and f.from_screen_id in screens:
            return {"screen_id": f.from_screen_id, "source": "figma_flow_starting_point", "clarification_id": None}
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
    return seen


def resolve_launch_path(ctx: dict[str, Any], target_screen_id: int) -> list[dict[str, Any]] | None:
    """Shortest confirmed edge path entry→target (deterministic evidence-priority order)."""
    entry = ctx["entry"]["screen_id"]
    if entry is None:
        return None
    if entry == target_screen_id:
        return []
    prev: dict[int, dict[str, Any]] = {}
    seen = {entry}
    queue = deque([entry])
    while queue:
        sid = queue.popleft()
        for e in ctx["adj"].get(sid, []):
            dst = e["to_screen_id"]
            if dst in seen:
                continue
            seen.add(dst)
            prev[dst] = e
            if dst == target_screen_id:
                path: list[dict[str, Any]] = []
                cur = dst
                while cur != entry:
                    edge = prev[cur]
                    path.append(edge)
                    cur = edge["from_screen_id"]
                return list(reversed(path))
            queue.append(dst)
    return None


def _screen_anchors(ctx: dict[str, Any], sid: int) -> list[list[str]]:
    locs = ctx["locators_by_screen"].get(sid, {})
    if not locs:
        return []
    keys = sorted(locs)
    ordered = [k for k in keys if k.endswith("_root")] + [k for k in keys if "title" in k and not k.endswith("_root")]
    if not ordered:
        ordered = keys[:1]
    return [[locs[k].strategy, locs[k].value, k] for k in ordered[:2]]


def _edge_action(ctx: dict[str, Any], edge: dict[str, Any]) -> dict[str, Any] | None:
    """Executable action for an edge strictly from Figma/QA evidence; None when unknown."""
    payload = edge.get("payload") or {}
    trigger = payload.get("trigger") if isinstance(payload.get("trigger"), dict) else {}
    ttype = str(trigger.get("type") or "").upper()
    direction = trigger.get("direction") or payload.get("swipe_direction")
    if ttype == "AFTER_TIMEOUT":
        return {"kind": "auto", "timeout_ms": trigger.get("timeout")}
    if ttype in _SWIPE_TRIGGER_TYPES:
        if direction:
            return {"kind": "swipe", "direction": str(direction).lower()}
        return None
    key = edge.get("trigger_locator") or trigger.get("locatorId")
    if key and str(key).startswith("tid:"):
        loc = ctx["locators_by_screen"].get(edge["from_screen_id"], {}).get(str(key))
        return {
            "kind": "tap",
            "locator_key": str(key),
            "strategy": loc.strategy if loc else None,
            "value": loc.value if loc else None,
            "figma_locator_found": loc is not None,
        }
    if direction and payload.get("resolution_source"):
        return {"kind": "swipe", "direction": str(direction).lower()}
    return None


def build_path_steps(ctx: dict[str, Any], path: list[dict[str, Any]], target_screen_id: int) -> list[dict[str, Any]]:
    screens = ctx["screens"]
    entry = ctx["entry"]["screen_id"]
    steps: list[dict[str, Any]] = [
        {
            "kind": "clean_state_init",
            "text": "Initialize clean app state (clean_run_start: terminate the app and clear app data)",
            "expected": "App is closed with no retained session or data",
        },
        {"kind": "launch", "text": "Launch the application", "expected": "Application process starts"},
    ]

    def _verify(sid: int) -> dict[str, Any]:
        sc = screens[sid]
        anchors = _screen_anchors(ctx, sid)
        anchor_txt = f" [{', '.join(a[2] for a in anchors)}]" if anchors else ""
        return {
            "kind": "verify_screen",
            "screen_id": sid,
            "screen_name": sc.name or sc.screen_code,
            "figma_node_id": sc.figma_node_id,
            "anchors": anchors,
            "text": f"Wait for and verify '{sc.name or sc.screen_code}' is displayed{anchor_txt}",
            "expected": f"'{sc.name or sc.screen_code}' is displayed",
        }

    steps.append(_verify(entry))
    for edge in path:
        src = screens[edge["from_screen_id"]]
        dst = screens[edge["to_screen_id"]]
        action = _edge_action(ctx, edge) or {}
        src_name = src.name or src.screen_code
        dst_name = dst.name or dst.screen_code
        if action.get("kind") == "tap":
            text = f"On '{src_name}', tap '{action['locator_key']}'"
        elif action.get("kind") == "auto":
            text = f"On '{src_name}', wait for the automatic transition (Figma after-timeout)"
        else:
            text = f"On '{src_name}', swipe {action.get('direction')}"
        condition = (edge.get("payload") or {}).get("condition")
        if condition:
            action = {**action, "condition": condition, "requires_test_data": True}
            text += f" ({condition})"
        steps.append(
            {
                **action,
                "flow_id": edge.get("id"),
                "evidence": edge.get("evidence"),
                "from_screen_id": src.id,
                "to_screen_id": dst.id,
                "text": text,
                "expected": f"App navigates to '{dst_name}'",
            }
        )
        steps.append(_verify(dst.id))
    return steps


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


def _blocking_refs_for_gap(ctx: dict[str, Any], screen_ids: list[int]) -> list[int]:
    ids: list[int] = []
    for sid in screen_ids:
        ids.extend(q.id for q in ctx["open_nav_by_screen"].get(sid, []))
    return sorted(set(ids))


def validate_case(ctx: dict[str, Any], case: TestCase) -> dict[str, Any]:
    """Return complete / incomplete (missing items) / blocked_by_qa (clarification refs)."""
    screens = ctx["screens"]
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
    }
    target = case.screen_id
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
                result["related_clarification_ids"] = _blocking_refs_for_gap(ctx, reach)
        return result

    path = resolve_launch_path(ctx, target)
    if path is None:
        reach = _reachable(ctx, entry)
        refs = _blocking_refs_for_gap(ctx, reach)
        result["status"] = STATUS_BLOCKED
        result["blocking_clarification_ids"] = refs
        result["blocking_gaps"].append(
            {
                "gap": "unreachable_target",
                "key": f"nav-path:unreachable:{target}",
                "reachable_screen_ids": reach,
                "has_existing_clarification": bool(refs),
            }
        )
        return result

    result["path_flow_ids"] = [e.get("id") for e in path]
    result["path_screen_ids"] = [entry] + [e["to_screen_id"] for e in path]
    for e in path:
        action = _edge_action(ctx, e)
        if action is None:
            refs = _blocking_refs_for_gap(ctx, [e["from_screen_id"]])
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
        elif action["kind"] == "tap" and not action.get("figma_locator_found"):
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
        if st["kind"] == "verify_screen" and not st["anchors"]:
            result["warnings"].append(f"No Figma anchor locator for screen '{st['screen_name']}'")

    lines = _step_lines(case.steps)
    all_names = [s.name or s.screen_code for s in screens.values()]
    if not lines or not _CLEAN_STATE_RE.search(lines[0]):
        result["missing"].append("Step 1 must be clean-state app initialization")
    launch_idx = next((i for i, ln in enumerate(lines) if _LAUNCH_RE.search(ln)), None)
    if launch_idx is None:
        result["missing"].append("App launch step missing")
    cursor = launch_idx if launch_idx is not None else -1
    for st in expected[2:]:
        if st["kind"] == "verify_screen":
            idx = next(
                (
                    i
                    for i in range(cursor + 1, len(lines))
                    if _VERIFY_RE.search(lines[i]) and _mentions_screen(lines[i], st["screen_name"], all_names)
                ),
                None,
            )
            if idx is None:
                result["missing"].append(f"Verify step for screen '{st['screen_name']}' missing or out of order")
            else:
                cursor = idx
        elif st.get("kind") == "auto":
            continue
        else:
            token = st.get("locator_key") or f"swipe {st.get('direction')}"
            idx = next((i for i in range(cursor + 1, len(lines)) if token.lower() in lines[i].lower()), None)
            if idx is None:
                result["missing"].append(f"Navigation action '{st['text']}' missing or out of order")
            else:
                cursor = idx

    td = _loads(case.test_data, {})
    meta = td.get("metadata") if isinstance(td.get("metadata"), dict) else {}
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


def resolve_screen_nav_path(ctx: dict[str, Any], screen_id: int | None) -> dict[str, Any]:
    """Launch-to-screen path for generation templates: ``resolved`` with steps, or ``blocked`` with QA refs."""
    probe = TestCase(project_id=ctx["project_id"], case_id="__nav_path_probe__", screen_id=screen_id, steps="")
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
    new_expected = marker + "\n" + _numbered([s["expected"] for s in path_steps])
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
    if test_results:
        new_expected += "\n\nTest results:\n" + test_results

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
    if all(meta.get(k) == v for k, v in new.items()):
        return False
    meta.update(new)
    td["metadata"] = meta
    if validation["status"] == STATUS_COMPLETE and validation["expected_path_steps"]:
        td["navigation_path"] = validation["expected_path_steps"]
    case.test_data = _dumps(td)
    return True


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
    options: list[dict[str, Any]] = []
    evidence: dict[str, Any] = {"rule": NAV_PATH_RULE_ID, "kb_rule_key": NAV_PATH_RULE_KEY}
    screen_id = None
    if kind == "launch_screen":
        cands = _candidate_entry_screens(ctx)
        options = [
            {"label": screens[s].name, "value": str(s), "screen_id": s, "screen_code": screens[s].screen_code}
            for s in cands
        ]
        evidence["candidate_screen_ids"] = cands
        evidence["note"] = "Figma export has no flowStartingPoints/prototypeStartNodeID; candidates are not approvals."
        question = (
            "Which screen is displayed first after a clean app launch (Splash/first screen)? "
            "Figma does not declare a prototype flow starting point."
        )
        reason = f"{NAV_PATH_RULE_ID}: every case must start from the confirmed launch screen."
    elif kind == "edge_action":
        screen_id = gap["from_screen_id"]
        evidence.update({"flow_id": gap["flow_id"], "to_screen_id": gap["to_screen_id"]})
        question = (
            f"On '{screens[gap['from_screen_id']].name}', what exact action (Figma locator tap or swipe direction) "
            f"navigates to '{screens[gap['to_screen_id']].name}'?"
        )
        reason = f"{NAV_PATH_RULE_ID}: navigation edge has no Figma trigger locator or documented gesture."
    elif kind == "unreachable_target":
        screen_id = int(key.rsplit(":", 1)[-1])
        evidence["reachable_screen_ids"] = gap.get("reachable_screen_ids")
        question = (
            f"What is the exact navigation path from app launch to '{screens[screen_id].name}' "
            "(screens, actions and Figma locators)?"
        )
        reason = f"{NAV_PATH_RULE_ID}: no confirmed navigation path reaches this screen from launch."
    else:
        if case is None:
            return None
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

    for tc in cases:
        v = validate_case(ctx, tc)
        before[v["status"]] += 1
        if v["status"] == STATUS_INCOMPLETE and correct and v["correctable"]:
            info = correct_case(ctx, tc, v, actor=actor)
            if info["changed_fields"]:
                corrected.append(tc.case_id)
            if info["requires_reapproval"]:
                reapproval.append(tc.case_id)
            v = validate_case(ctx, tc)
        if v["status"] == STATUS_BLOCKED and create_clarifications:
            for gap in v["blocking_gaps"]:
                if gap.get("has_existing_clarification"):
                    continue
                if gap["gap"] == "launch_screen" or not v["blocking_clarification_ids"] or gap["gap"] == "target_screen":
                    existed = gap["key"] in ctx["clarifs_by_key"]
                    row = _ensure_gap_clarification(db, ctx, gap, tc)
                    if row is not None:
                        if not existed:
                            created_clarifications.append(row.id)
                        if row.id not in v["blocking_clarification_ids"]:
                            v["blocking_clarification_ids"].append(row.id)
            v["blocking_clarification_ids"] = sorted(set(v["blocking_clarification_ids"]))
        if correct:
            _record_status(tc, v)
        counts[v["status"]] += 1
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


def validate_case_by_id(db: Session, project_id: int, case_id: str, *, platform: str = "android") -> dict[str, Any] | None:
    tc = db.scalar(select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == case_id))
    if tc is None:
        return None
    return validate_case(build_nav_path_context(db, project_id, platform=platform), tc)


def nav_path_status_for_case(db: Session, project_id: int, case_id: str, *, platform: str = "android") -> dict[str, Any]:
    """Gate helper: status + human-readable reasons (used by script generation/readiness/execution)."""
    v = validate_case_by_id(db, project_id, case_id, platform=platform)
    if v is None:
        return {"status": STATUS_BLOCKED, "reasons": [f"Test case {case_id} not found"], "validation": None}
    reasons = list(v["missing"])
    if v["status"] == STATUS_BLOCKED:
        refs = ", ".join(_qa_ref(c) for c in v["blocking_clarification_ids"]) or "QA clarification required"
        gaps = ", ".join(g["gap"] for g in v["blocking_gaps"])
        reasons.insert(0, f"Navigation path blocked by QA ({gaps}): {refs}")
    return {"status": v["status"], "reasons": reasons, "validation": v}
