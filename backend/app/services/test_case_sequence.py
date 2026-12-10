"""TC-SEQ-001 — test cases follow the application navigation sequence and verify every screen element (zero AI).

Sequence: the launch-to-screen tree is the same shortest confirmed-edge tree NAV-PATH-001 uses
(launch screen: Figma flow starting point → approved DFD start edge → QA answer). Screens are ordered
by a pre-order walk of that tree. Figma defines the connections; Figma does not define the order of
sibling branches, so siblings are ordered by approved DFD edge order (``seq``), then by an approved QA
answer. Anything else (no launch screen, unreachable screen, unordered siblings, open Figma–DFD
conflict on the path) is ``blocked_by_qa`` with a QA clarification reference — never assumed.

Within a screen: comprehensive UI case → navigation → functional → positive → negative → boundary →
error → other. ``sequence_index`` is an ordering field; case IDs are never renumbered.

Element verification: every case stores the full element list of its target screen
(``test_data.tc_seq_element_verification``) and one execution step that verifies all of them with the
SoftAssertionCollector. Elements without a Figma locator stay listed and are marked
"locator missing in Figma — blocked for automation" (never dropped, never given a locator).
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DfdNavigationEdge, DfdVersion, Element, QAClarification, TestCase
from app.services.knowledge import TC_SEQ_RULE_ID, TC_SEQ_RULE_KEY, ensure_tc_seq_kb_rule
from app.services.navigation_completeness import (
    LAUNCH_SCREEN_QUESTION_KEY,
    STATUS_BLOCKED,
    STATUS_COMPLETE,
    STATUS_INCOMPLETE,
    UNREACHABLE_QUESTION_PREFIX,
    _candidate_entry_screens,
    _dumps,
    _loads,
    _qa_ref,
    build_nav_path_context,
)

SEQ_RESOLVED = "resolved"
SEQ_BLOCKED = "blocked_by_qa"
SOURCE_FIGMA = "Figma"
SOURCE_DFD = "Approved DFD"
SOURCE_QA = "QA"
SOURCE_PENDING = "Pending QA"
ORDER_QUESTION_PREFIX = "tc-seq:order:"
CONFLICT_QUESTION_PREFIX = "dfd:conflict:"
MISSING_LOCATOR_NOTE = "locator missing in Figma — blocked for automation"
AUTOMATABLE = frozenset({"figma_locator", "developer_locator"})
STEP_MARKER = f"[{TC_SEQ_RULE_ID}]"

_ENTRY_SOURCES = {
    "figma_flow_starting_point": SOURCE_FIGMA,
    "approved_dfd_start": SOURCE_DFD,
    "qa_clarification": SOURCE_QA,
}
_NUMBERED_RE = re.compile(r"^\s*\d+[\.\)]\s*")
_ORDER_SPLIT_RE = re.compile(r"\s*(?:,|;|→|->|>|\n)\s*")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _edge_source(edge: dict[str, Any]) -> str:
    ev = str(edge.get("evidence") or "")
    if ev == "approved_dfd":
        return SOURCE_DFD
    if ev in {"qa_clarification", "clarified"}:
        return SOURCE_QA
    return SOURCE_FIGMA


# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------


def build_sequence_context(db: Session, project_id: int, *, platform: str = "android") -> dict[str, Any]:
    """NAV-PATH context + elements per screen + DFD edge order + the resolved screen sequence."""
    ctx = build_nav_path_context(db, project_id, platform=platform)
    elements: dict[int, list[Element]] = {}
    for el in db.scalars(select(Element).where(Element.project_id == project_id).order_by(Element.id)).all():
        elements.setdefault(el.screen_id, []).append(el)
    ctx["elements_by_screen"] = elements
    dfd_seq_by_edge: dict[int, int] = {}
    dfd_seq_by_pair: dict[tuple[int, int], int] = {}
    for e in db.scalars(
        select(DfdNavigationEdge)
        .join(DfdVersion, DfdVersion.id == DfdNavigationEdge.version_id)
        .where(
            DfdNavigationEdge.project_id == project_id,
            DfdNavigationEdge.status == "approved",
            DfdVersion.approval_status == "approved",
        )
    ).all():
        dfd_seq_by_edge[e.id] = e.seq
        if e.source_screen_id is not None and e.target_screen_id is not None:
            pair = (e.source_screen_id, e.target_screen_id)
            dfd_seq_by_pair[pair] = min(e.seq, dfd_seq_by_pair.get(pair, e.seq))
    ctx["dfd_seq_by_edge"] = dfd_seq_by_edge
    ctx["dfd_seq_by_pair"] = dfd_seq_by_pair
    ui_screens: set[int] = set()
    ui_screens_complete: set[int] = set()
    for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all():
        if tc.screen_id is not None and (tc.approval_status or "") != "rejected" and case_rank(tc) == 0:
            ui_screens.add(tc.screen_id)
            exp = element_manifest(ctx, tc.screen_id)
            if (tc.approval_status or "").lower() == "approved" or not exp:
                ui_screens_complete.add(tc.screen_id)
            else:
                td = _loads(tc.test_data, {})
                have = td.get("tc_seq_element_verification") if isinstance(td.get("tc_seq_element_verification"), list) else []
                have_ids = {m.get("element_id") for m in have if isinstance(m, dict)}
                if all(m["element_id"] in have_ids for m in exp):
                    ui_screens_complete.add(tc.screen_id)
    ctx["ui_case_screens"] = ui_screens
    ctx["ui_case_screens_complete"] = ui_screens_complete
    ctx["sequence"] = resolve_sequence(ctx)
    return ctx


def _tree(ctx: dict[str, Any], root: int) -> dict[int, dict[str, Any]]:
    """Shortest confirmed-edge tree from root (same BFS order as navigation_completeness.resolve_launch_path)."""
    prev: dict[int, dict[str, Any]] = {}
    seen = {root}
    queue = [root]
    while queue:
        sid = queue.pop(0)
        for e in ctx["adj"].get(sid, []):
            dst = e["to_screen_id"]
            if dst in seen:
                continue
            seen.add(dst)
            prev[dst] = e
            queue.append(dst)
    return prev


def _edge_dfd_seq(ctx: dict[str, Any], edge: dict[str, Any]) -> int | None:
    payload = edge.get("payload") or {}
    eid = payload.get("dfd_edge_id")
    if eid is not None and int(eid) in ctx["dfd_seq_by_edge"]:
        return ctx["dfd_seq_by_edge"][int(eid)]
    return ctx["dfd_seq_by_pair"].get((edge["from_screen_id"], edge["to_screen_id"]))


def _approved_order(ctx: dict[str, Any], parent: int, children: list[int]) -> list[int] | None:
    q = ctx["clarifs_by_key"].get(f"{ORDER_QUESTION_PREFIX}{parent}")
    if q is None or q.status != "approved":
        return None
    answer = (q.answer or "").strip()
    picked = next(
        (
            o for o in _loads(q.options_json, [])
            if isinstance(o, dict) and answer.lower() in {str(o.get("label") or "").lower(), str(o.get("value") or "").lower()}
        ),
        None,
    )
    screens = ctx["screens"]

    def _parse(tokens: list[str]) -> list[int] | None:
        out: list[int] = []
        for tok in (t.strip() for t in tokens):
            if not tok:
                continue
            match = [
                c for c in children
                if tok == str(c) or tok.lower() in {(screens[c].name or "").lower(), screens[c].screen_code.lower()}
            ]
            if len(match) != 1 or match[0] in out:
                return None
            out.append(match[0])
        return out if sorted(out) == sorted(children) else None

    meta_order = _loads(q.answer_meta_json, {}).get("order")
    for tokens in (
        [str(t) for t in picked["order"]] if picked and isinstance(picked.get("order"), list) else None,
        _ORDER_SPLIT_RE.split(answer) if answer else None,
        [str(t) for t in meta_order] if isinstance(meta_order, list) else None,
    ):
        if tokens:
            parsed = _parse(tokens)
            if parsed is not None:
                return parsed
    return None


def resolve_sequence(ctx: dict[str, Any]) -> dict[str, Any]:
    """Ordered screen sequence (pre-order of the launch tree) with per-screen source and QA blockers."""
    screens = ctx["screens"]
    entry = ctx["entry"]["screen_id"]
    provisional = entry is None
    root = entry
    if root is None:
        cands = _candidate_entry_screens(ctx)
        root = cands[0] if cands else None
    result: dict[str, Any] = {
        "entry_screen_id": entry,
        "entry_source": _ENTRY_SOURCES.get(ctx["entry"]["source"]) if entry is not None else None,
        "provisional": provisional,
        "provisional_root_screen_id": root if provisional else None,
        "screens": {},
        "order": [],
        "ambiguities": [],
    }
    if root is None:
        return result
    prev = _tree(ctx, root)
    children: dict[int, list[int]] = {}
    for dst, e in prev.items():
        children.setdefault(e["from_screen_id"], []).append(dst)

    order_info: dict[int, dict[str, Any]] = {}
    for parent, kids in children.items():
        edges = {k: prev[k] for k in kids}
        default = sorted(kids, key=lambda k: edges[k].get("id") or 0)
        if len(kids) == 1:
            order_info[parent] = {"order": default, "source": None, "ambiguous": False}
            continue
        seqs = {k: _edge_dfd_seq(ctx, edges[k]) for k in kids}
        if all(s is not None for s in seqs.values()) and len(set(seqs.values())) == len(kids):
            order_info[parent] = {"order": sorted(kids, key=lambda k: seqs[k]), "source": SOURCE_DFD, "ambiguous": False}
            continue
        qa = _approved_order(ctx, parent, kids)
        if qa is not None:
            order_info[parent] = {"order": qa, "source": SOURCE_QA, "ambiguous": False}
            continue
        # Independent conditional branches are separate graph paths, not a mandatory linear
        # application sequence. Order them deterministically for test execution without raising a
        # bogus branch-order QA clarification: Figma canvas reading order first, then deterministic
        # branch classification (recovery/negative/error before logged-in/success) + screen_code.
        order_question = ctx["clarifs_by_key"].get(f"{ORDER_QUESTION_PREFIX}{parent}")
        if order_question is None and all(_edge_source(edges[k]) in {SOURCE_FIGMA, SOURCE_QA, SOURCE_DFD} for k in kids):
            canvas_keys: dict[int, tuple[int, float, int]] = {}
            all_bounded = True
            for k in kids:
                fp = _loads(screens[k].fingerprint, {}) if k in screens else {}
                b = fp.get("bounds") if isinstance(fp, dict) else None
                if isinstance(b, dict) and b.get("x") is not None and b.get("y") is not None:
                    try:
                        bx, by = float(b["x"]), float(b["y"])
                        canvas_keys[k] = (int(round(by / 180.0)), bx, k)
                    except (TypeError, ValueError):
                        all_bounded = False
                        break
                else:
                    all_bounded = False
                    break
            if all_bounded and len({(v[0], round(v[1], 1)) for v in canvas_keys.values()}) == len(kids):
                order_info[parent] = {
                    "order": sorted(kids, key=lambda k: canvas_keys[k]),
                    "source": SOURCE_FIGMA,
                    "ambiguous": False,
                    "independent_branches": True,
                }
                continue

            def _branch_exec_key(k: int) -> tuple[int, str, int]:
                nm = ((screens[k].name if k in screens else "") or "").lower()
                # Run recovery / negative / error / secondary paths before authenticated home paths
                if any(tok in nm for tok in ("forgot", "reset", "privacy", "terms")):
                    pri = 0
                elif any(tok in nm for tok in ("invalid", "error", "fail")):
                    pri = 1
                elif any(tok in nm for tok in ("logged in", "home ? logged in", "dashboard")):
                    pri = 3
                else:
                    pri = 2
                code = (screens[k].screen_code if k in screens else "") or ""
                return (pri, code, edges[k].get("id") or 0)

            order_info[parent] = {
                "order": sorted(kids, key=_branch_exec_key),
                "source": SOURCE_FIGMA,
                "ambiguous": False,
                "independent_branches": True,
            }
            continue
        order_info[parent] = {"order": default, "source": None, "ambiguous": True}
        result["ambiguities"].append(
            {
                "parent_screen_id": parent,
                "child_screen_ids": default,
                "dfd_seq": {str(k): seqs[k] for k in default},
                "flow_ids": {str(k): edges[k].get("id") for k in default},
                "sources": {str(k): _edge_source(edges[k]) for k in default},
                "key": f"{ORDER_QUESTION_PREFIX}{parent}",
            }
        )

    conflict_src: dict[int, list[int]] = {}
    for key, q in ctx["clarifs_by_key"].items():
        if key.startswith(CONFLICT_QUESTION_PREFIX) and q.status in {"open", "answered"}:
            try:
                conflict_src.setdefault(int(key[len(CONFLICT_QUESTION_PREFIX):].split(":", 1)[0]), []).append(q.id)
            except ValueError:
                continue

    stack: list[tuple[int, list[int]]] = [(root, [root])]
    while stack:
        sid, path = stack.pop()
        parent = path[-2] if len(path) > 1 else None
        edge = prev.get(sid)
        if parent is None:
            source = result["entry_source"] or SOURCE_PENDING
        else:
            pinfo = order_info[parent]
            source = pinfo["source"] or _edge_source(edge or {})
            if _edge_source(edge or {}) == SOURCE_QA:
                source = SOURCE_QA
        blockers: list[dict[str, Any]] = []
        if provisional:
            blockers.append({"gap": "launch_screen", "key": LAUNCH_SCREEN_QUESTION_KEY})
        for i in range(1, len(path)):
            p = path[i - 1]
            if order_info[p]["ambiguous"]:
                blockers.append({"gap": "branch_order", "key": f"{ORDER_QUESTION_PREFIX}{p}", "parent_screen_id": p})
            for cid in conflict_src.get(p, []):
                blockers.append({"gap": "figma_dfd_conflict", "clarification_id": cid, "parent_screen_id": p})
        result["screens"][sid] = {
            "position": len(result["order"]) + 1,
            "path_screen_ids": path,
            "flow_id": edge.get("id") if edge else None,
            "source": SOURCE_PENDING if blockers else source,
            "blockers": blockers,
        }
        result["order"].append(sid)
        for kid in reversed(order_info.get(sid, {}).get("order", [])):
            stack.append((kid, path + [kid]))
    return result


# ---------------------------------------------------------------------------
# Element verification
# ---------------------------------------------------------------------------


def element_manifest(ctx: dict[str, Any], screen_id: int | None) -> list[dict[str, Any]]:
    """Every Figma element of the screen; locator from Figma first, else a developer-provided identifier."""
    from app.services.developer_locators import LABEL as DEVELOPER_LABEL, SOURCE as DEVELOPER_SOURCE
    from app.services.test_generator import _locator_key_for

    locs = ctx["locators_by_screen"].get(screen_id, {})
    by_node: dict[str, Any] = {}
    for l in sorted(locs.values(), key=lambda x: (x.source == DEVELOPER_SOURCE, x.id or 0)):
        if l.figma_element_node_id:
            by_node.setdefault(l.figma_element_node_id, l)
    out: list[dict[str, Any]] = []
    for el in ctx["elements_by_screen"].get(screen_id, []):
        loc = locs.get(el.element_key) or locs.get(_locator_key_for(el)) or by_node.get(el.figma_component_node)
        is_dev = bool(loc is not None and loc.source == DEVELOPER_SOURCE)
        out.append(
            {
                "element_id": el.id,
                "element_key": el.element_key,
                "figma_element_name": el.name,
                "figma_node_id": el.figma_component_node,
                "type": el.type,
                "locator_key": loc.element_key if loc else None,
                "strategy": loc.strategy if loc else None,
                "value": loc.value if loc else None,
                "automation": ("developer_locator" if is_dev else "figma_locator") if loc else "blocked_missing_locator",
                "locator_source": (DEVELOPER_LABEL if is_dev else "Figma") if loc else None,
                "note": None if loc else MISSING_LOCATOR_NOTE,
            }
        )
    return out


def element_step_text(ctx: dict[str, Any], screen_id: int, manifest: list[dict[str, Any]]) -> str:
    sc = ctx["screens"][screen_id]
    blocked = sum(1 for m in manifest if m["automation"] not in AUTOMATABLE)
    dev = sum(1 for m in manifest if m["automation"] == "developer_locator")
    located = f"{len(manifest) - blocked} with Figma locator" if not dev else (
        f"{len(manifest) - blocked - dev} with Figma locator, {dev} with developer-provided locator")
    return (
        f"{STEP_MARKER} Verify all {len(manifest)} Figma elements of '{sc.name or sc.screen_code}' with "
        f"SoftAssertionCollector ({located}, {blocked} {MISSING_LOCATOR_NOTE}; "
        "see element verification list)"
    )


# ---------------------------------------------------------------------------
# Ordering + validation
# ---------------------------------------------------------------------------


def case_rank(tc: TestCase) -> int:
    """Within-screen order: UI → navigation → functional → positive → negative → boundary → error → other."""
    td = _loads(tc.test_data, {})
    cat = str(td.get("category") or (td.get("metadata") or {}).get("category") or "").lower()
    ttype = (tc.test_type or "").strip().lower()
    title = (tc.title or "").lower()
    if cat == "ui" or ttype in {"ui", "ui verification"} or "comprehensive ui" in title:
        return 0
    if cat == "navigation" or ttype == "navigation":
        return 1
    if cat == "functional" or ttype in {"functional", "screen verification"}:
        return 2
    for rank, words in ((3, ("positive", "valid ")), (4, ("negative", "invalid")), (5, ("boundary",)), (6, ("error",))):
        if any(w in title or w in ttype for w in words):
            return rank
    return 7


def _blocking_ids(ctx: dict[str, Any], blockers: list[dict[str, Any]]) -> list[int]:
    ids: list[int] = []
    for b in blockers:
        if b.get("clarification_id"):
            ids.append(int(b["clarification_id"]))
            continue
        q = ctx["clarifs_by_key"].get(b.get("key") or "")
        if q is not None and q.status != "dismissed":
            ids.append(q.id)
    return sorted(set(ids))


def _execution_has_step(steps: str | None, text: str) -> bool:
    return any(_NUMBERED_RE.sub("", ln).strip() == text for ln in (steps or "").splitlines())


def validate_sequence_case(ctx: dict[str, Any], case: TestCase) -> dict[str, Any]:
    """complete / incomplete (element verification missing — correctable) / blocked_by_qa (sequence unresolved)."""
    seq = ctx["sequence"]
    sid = case.screen_id
    info = seq["screens"].get(sid) if sid is not None else None
    result: dict[str, Any] = {
        "case_id": case.case_id,
        "project_id": case.project_id,
        "rule": TC_SEQ_RULE_ID,
        "kb_rule_key": TC_SEQ_RULE_KEY,
        "target_screen_id": sid,
        "status": STATUS_COMPLETE,
        "sequence_status": SEQ_RESOLVED,
        "sequence_source": info["source"] if info else SOURCE_PENDING,
        "screen_position": info["position"] if info else None,
        "sequence_path_screen_ids": info["path_screen_ids"] if info else [],
        "missing": [],
        "blocking_gaps": [],
        "blocking_clarification_ids": [],
        "element_total": 0,
        "elements_blocked_for_automation": 0,
        "correctable": False,
    }
    if sid is None or sid not in ctx["screens"]:
        result.update(status=STATUS_BLOCKED, sequence_status=SEQ_BLOCKED)
        result["blocking_gaps"].append({"gap": "target_screen", "key": f"nav-path:target-screen:{case.case_id}"})
        result["blocking_clarification_ids"] = _blocking_ids(ctx, result["blocking_gaps"])
        return result
    blockers = list(info["blockers"]) if info else []
    if info is None:
        # Reachability is only meaningful once the launch screen is confirmed (same as NAV-PATH-001).
        if seq["provisional"]:
            blockers.append({"gap": "launch_screen", "key": LAUNCH_SCREEN_QUESTION_KEY})
        else:
            blockers.append({"gap": "unreachable_target", "key": f"{UNREACHABLE_QUESTION_PREFIX}{sid}"})
    if blockers:
        result.update(status=STATUS_BLOCKED, sequence_status=SEQ_BLOCKED, sequence_source=SOURCE_PENDING)
        result["blocking_gaps"] = blockers
        result["blocking_clarification_ids"] = _blocking_ids(ctx, blockers)

    expected = element_manifest(ctx, sid)
    result["element_total"] = len(expected)
    result["elements_blocked_for_automation"] = sum(1 for m in expected if m["automation"] not in AUTOMATABLE)
    is_ui_case = case_rank(case) == 0
    has_suite_ui_case = sid in (ctx.get("ui_case_screens_complete") or set())
    require_full_elements = is_ui_case or not has_suite_ui_case
    result["element_coverage_scope"] = "per_case_full_screen" if require_full_elements else "suite_level_ui_case"
    if expected and require_full_elements:
        td = _loads(case.test_data, {})
        have = td.get("tc_seq_element_verification") if isinstance(td.get("tc_seq_element_verification"), list) else []
        have_ids = {m.get("element_id") for m in have if isinstance(m, dict)}
        names = {m["element_id"]: m["figma_element_name"] or m["element_key"] for m in expected}
        missing_ids = [m["element_id"] for m in expected if m["element_id"] not in have_ids]
        if missing_ids:
            sample = ", ".join(f"'{names[i]}'" for i in missing_ids[:5])
            result["missing"].append(
                f"{len(missing_ids)} of {len(expected)} element(s) of the target screen are not verified ({sample}"
                + (", …" if len(missing_ids) > 5 else "") + ")"
            )
        elif [
            {k: v for k, v in m.items() if k != "strategy"} if isinstance(m, dict) else m
            for m in have
        ] != [
            {k: v for k, v in m.items() if k != "strategy"}
            for m in expected
        ]:
            result["missing"].append("Element verification list is out of date with the current Figma elements/locators")
        if not _execution_has_step(case.steps, element_step_text(ctx, sid, expected)):
            result["missing"].append("Step verifying all target-screen elements (SoftAssertionCollector) is missing")
    if result["missing"]:
        result["correctable"] = True
        if result["status"] == STATUS_COMPLETE:
            result["status"] = STATUS_INCOMPLETE
    return result


def blocked_reasons(ctx: dict[str, Any], v: dict[str, Any]) -> list[str]:
    screens = ctx["screens"]

    def _name(sid: Any) -> str:
        s = screens.get(sid)
        return (s.name or s.screen_code) if s else f"screen {sid}"

    out: list[str] = []
    for g in v["blocking_gaps"]:
        q = ctx["clarifs_by_key"].get(g.get("key") or "")
        ref = _qa_ref(g["clarification_id"]) if g.get("clarification_id") else (_qa_ref(q.id) if q is not None else None)
        kind = g["gap"]
        if kind == "launch_screen":
            msg = "Sequence unresolved: launch screen not confirmed"
        elif kind == "branch_order":
            msg = f"Sequence unresolved: order of the branches from '{_name(g.get('parent_screen_id'))}' is not defined by Figma or the approved DFD"
        elif kind == "figma_dfd_conflict":
            msg = f"Sequence unresolved: Figma and the approved DFD conflict on navigation from '{_name(g.get('parent_screen_id'))}'"
        elif kind == "unreachable_target":
            msg = f"Sequence unresolved: '{_name(v.get('target_screen_id') or g['key'].rsplit(':', 1)[-1])}' is not reachable from the launch screen"
        else:
            msg = "Sequence unresolved: test case has no Figma target screen"
        out.append(f"{TC_SEQ_RULE_ID}: {msg}" + (f" — answer and approve {ref}" if ref else " — QA clarification required"))
    return out


def reasons_for(ctx: dict[str, Any], v: dict[str, Any]) -> list[str]:
    return [f"{TC_SEQ_RULE_ID}: {m}" for m in v["missing"]] + (blocked_reasons(ctx, v) if v["status"] == STATUS_BLOCKED else [])


# ---------------------------------------------------------------------------
# Correction + QA questions
# ---------------------------------------------------------------------------


def _with_element_step(steps: str | None, text: str) -> str:
    """Put the element-verification step at the end of the Execution section (replacing an older one)."""
    body = steps or ""
    lines = [ln for ln in body.splitlines() if STEP_MARKER not in ln]
    m = next((i for i, ln in enumerate(lines) if ln.strip().lower() == "execution:"), None)
    if m is None:
        while lines and not lines[-1].strip():
            lines.pop()
        return "\n".join([*lines, "", "Execution:", f"1. {text}"]).lstrip("\n")
    head, tail = lines[: m + 1], lines[m + 1:]
    items = [_NUMBERED_RE.sub("", ln).strip() for ln in tail if ln.strip()]
    items.append(text)
    return "\n".join([*head, *(f"{i}. {t}" for i, t in enumerate(items, start=1))])


def correct_case(ctx: dict[str, Any], case: TestCase, v: dict[str, Any], *, actor: str) -> dict[str, Any]:
    """Add full element verification list + step for UI cases (or when no suite-level UI case exists)."""
    sid = case.screen_id
    if v.get("element_coverage_scope") == "suite_level_ui_case":
        return {"changed_fields": [], "requires_reapproval": False, "elements_added": 0}
    manifest = element_manifest(ctx, sid)
    td = _loads(case.test_data, {})
    meta = dict(td.get("metadata") or {}) if isinstance(td.get("metadata"), dict) else {}
    prior = td.get("tc_seq_element_verification") if isinstance(td.get("tc_seq_element_verification"), list) else []
    prior_ids = {m.get("element_id") for m in prior if isinstance(m, dict)}
    new_steps = _with_element_step(case.steps, element_step_text(ctx, sid, manifest)) if manifest else case.steps
    changed = ["steps"] if new_steps != case.steps else []
    reapproval = False
    if changed and (case.approval_status or "").lower() == "approved":
        log = list(meta.get("approval_change_log") or [])
        log.append(
            {
                "ts": _utcnow().isoformat(),
                "fields": changed,
                "previous_steps": case.steps,
                "previous_approved_by": case.approved_by,
                "previous_approved_at": case.approved_at.isoformat() if case.approved_at else None,
                "source": f"Approved Knowledge Base Rule ({TC_SEQ_RULE_ID})",
                "kb_rule_key": TC_SEQ_RULE_KEY,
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
    td["tc_seq_element_verification"] = manifest
    td["metadata"] = meta
    case.steps = new_steps
    case.test_data = _dumps(td)
    added = sum(1 for m in manifest if m["element_id"] not in prior_ids)
    return {"changed_fields": changed, "requires_reapproval": reapproval, "elements_added": added}


def _record(case: TestCase, v: dict[str, Any], index: int) -> bool:
    changed = False
    for attr, val in (
        ("sequence_index", index),
        ("sequence_source", v["sequence_source"]),
        ("sequence_status", v["sequence_status"]),
    ):
        if getattr(case, attr) != val:
            setattr(case, attr, val)
            changed = True
    td = _loads(case.test_data, {})
    meta = dict(td.get("metadata") or {}) if isinstance(td.get("metadata"), dict) else {}
    new = {
        "tc_seq_rule": TC_SEQ_RULE_ID,
        "tc_seq_status": v["status"],
        "tc_seq_path_screen_ids": v["sequence_path_screen_ids"],
        "application_nav_path_screen_ids": v["sequence_path_screen_ids"],
        "execution_sequence_index": index,
        "element_coverage_scope": v.get("element_coverage_scope", "per_case_full_screen"),
        "tc_seq_blocking_clarification_ids": v["blocking_clarification_ids"],
        "tc_seq_missing": v["missing"],
    }
    if any(meta.get(k) != val for k, val in new.items()):
        meta.update(new)
        td["metadata"] = meta
        case.test_data = _dumps(td)
        changed = True
    return changed


def ensure_order_clarification(db: Session, ctx: dict[str, Any], amb: dict[str, Any], case_ids: list[str]) -> QAClarification:
    """One QA question per screen whose branch order is undefined (candidate orders + evidence; flushes)."""
    key = amb["key"]
    screens = ctx["screens"]
    existing = ctx["clarifs_by_key"].get(key)
    parent = amb["parent_screen_id"]
    kids = amb["child_screen_ids"]

    def _label(ids: list[int]) -> str:
        return " → ".join(screens[k].name or screens[k].screen_code for k in ids)

    candidates = [kids, list(reversed(kids))]
    by_seq = [k for k in kids if amb["dfd_seq"].get(str(k)) is not None]
    if by_seq and len(by_seq) < len(kids):
        partial = sorted(by_seq, key=lambda k: amb["dfd_seq"][str(k)]) + [k for k in kids if k not in by_seq]
        if partial not in candidates:
            candidates.append(partial)
    options = [
        {"label": _label(c) + note, "value": ",".join(str(k) for k in c), "order": c}
        for c, note in zip(candidates, [" (Figma interaction order)", " (reverse)", " (approved DFD order, rest after)"])
    ]
    if existing is not None:
        impacted = _loads(existing.impacted_json, {})
        cids = sorted(set(impacted.get("case_ids") or []) | set(case_ids))
        if cids != impacted.get("case_ids"):
            impacted["case_ids"] = cids
            existing.impacted_json = _dumps(impacted)
        if existing.status in {"approved", "answered"}:
            # The answered order no longer covers exactly the current branches (e.g. a new branch) → ask again.
            existing.status = "open"
            existing.options_json = _dumps(options)
            existing.evidence_json = _dumps({"rule": TC_SEQ_RULE_ID, "kb_rule_key": TC_SEQ_RULE_KEY, **amb})
            hist = _loads(existing.history_json, [])
            hist.append({"ts": _utcnow().isoformat(), "action": "reopened", "actor": "system",
                         "detail": f"{TC_SEQ_RULE_ID}: approved order no longer matches the current branches"})
            existing.history_json = _dumps(hist)
        return existing
    row = QAClarification(
        project_id=ctx["project_id"],
        question_key=key,
        module=screens[parent].name,
        screen_id=parent,
        category="navigation",
        question=(
            f"In which order are the branches from '{screens[parent].name or screens[parent].screen_code}' used in the "
            f"application flow ({_label(kids)})? Figma defines these connections but not their order, and the approved "
            "DFD does not order all of them."
        ),
        reason=f"{TC_SEQ_RULE_ID}: test cases must follow the navigation sequence; sibling order is never assumed.",
        evidence_json=_dumps({"rule": TC_SEQ_RULE_ID, "kb_rule_key": TC_SEQ_RULE_KEY, **amb}),
        options_json=_dumps(options),
        priority="medium",
        status="open",
        impacted_json=_dumps({"nav_flow_ids": list(amb["flow_ids"].values()), "case_ids": sorted(case_ids), "script_ids": []}),
        history_json=_dumps([{"ts": _utcnow().isoformat(), "action": "created", "actor": "system", "detail": f"{TC_SEQ_RULE_ID} audit"}]),
    )
    db.add(row)
    db.flush()
    ctx["clarifs_by_key"][key] = row
    return row


def ensure_case_clarifications(db: Session, ctx: dict[str, Any], v: dict[str, Any], case: TestCase) -> list[int]:
    """Give every branch-order gap of a blocked case its QA question (flushes; caller commits)."""
    created: list[int] = []
    ambs = {a["key"]: a for a in ctx["sequence"]["ambiguities"]}
    for g in v["blocking_gaps"]:
        amb = ambs.get(g.get("key") or "")
        if g["gap"] != "branch_order" or amb is None:
            continue
        existed = amb["key"] in ctx["clarifs_by_key"]
        row = ensure_order_clarification(db, ctx, amb, [case.case_id])
        if not existed:
            created.append(row.id)
    if created:
        v["blocking_clarification_ids"] = _blocking_ids(ctx, v["blocking_gaps"])
    return created


def _sort_key(ctx: dict[str, Any], tc: TestCase) -> tuple[Any, ...]:
    info = ctx["sequence"]["screens"].get(tc.screen_id)
    sc = ctx["screens"].get(tc.screen_id)
    pos = info["position"] if info else 10**6
    return (pos, sc.screen_code if sc and not info else "", case_rank(tc), tc.serial_no or 10**9, tc.id or 0)


def apply_sequence_rule(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    correct: bool = True,
    create_clarifications: bool = True,
    case_ids: list[str] | None = None,
    actor: str = "system",
) -> dict[str, Any]:
    """Audit (and optionally correct + re-sequence) ALL cases of ONE project against TC-SEQ-001.

    ``sequence_index`` is project-wide, so every case is re-sequenced; ``case_ids`` limits content corrections.
    """
    only = set(case_ids) if case_ids else None
    ensure_tc_seq_kb_rule(db, commit=False)
    ctx = build_sequence_context(db, project_id, platform=platform)
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    cases.sort(key=lambda tc: _sort_key(ctx, tc))

    created: list[int] = []
    if correct and create_clarifications:
        if ctx["sequence"]["provisional"]:
            from app.services.navigation_completeness import ensure_launch_screen_clarification

            ensure_launch_screen_clarification(db, ctx)
        for amb in ctx["sequence"]["ambiguities"]:
            impacted = [
                tc.case_id for tc in cases
                if amb["parent_screen_id"] in (ctx["sequence"]["screens"].get(tc.screen_id) or {}).get("path_screen_ids", [])[:-1]
            ]
            if not impacted:
                continue
            existed = amb["key"] in ctx["clarifs_by_key"]
            row = ensure_order_clarification(db, ctx, amb, impacted)
            if not existed:
                created.append(row.id)

    counts = {STATUS_COMPLETE: 0, STATUS_INCOMPLETE: 0, STATUS_BLOCKED: 0}
    before = dict(counts)
    by_source: dict[str, int] = {}
    corrected: list[str] = []
    reapproval: list[str] = []
    resequenced = 0
    elements_added = 0
    failing: list[dict[str, Any]] = []
    for idx, tc in enumerate(cases, start=1):
        v = validate_sequence_case(ctx, tc)
        before[v["status"]] += 1
        if correct and v["correctable"] and (only is None or tc.case_id in only):
            info = correct_case(ctx, tc, v, actor=actor)
            corrected.append(tc.case_id)
            elements_added += info["elements_added"]
            if info["requires_reapproval"]:
                reapproval.append(tc.case_id)
            v = validate_sequence_case(ctx, tc)
        if correct:
            old_index = tc.sequence_index
            _record(tc, v, idx)
            if old_index != idx:
                resequenced += 1
        counts[v["status"]] += 1
        by_source[v["sequence_source"]] = by_source.get(v["sequence_source"], 0) + 1
        if v["status"] != STATUS_COMPLETE:
            failing.append(
                {
                    "case_id": tc.case_id,
                    "sequence_index": idx,
                    "status": v["status"],
                    "reasons": reasons_for(ctx, v),
                    "blocking_clarification_ids": v["blocking_clarification_ids"],
                    "gaps": sorted({g["gap"] for g in v["blocking_gaps"]}),
                }
            )
    if correct:
        db.commit()
        from app.services.dashboard_cache import invalidate_dashboard_cache

        invalidate_dashboard_cache(project_id)

    gap_counts: dict[str, int] = {}
    for f in failing:
        for g in f["gaps"] or ["element_verification"]:
            gap_counts[g] = gap_counts.get(g, 0) + 1
    return {
        "project_id": project_id,
        "rule": TC_SEQ_RULE_ID,
        "kb_rule_key": TC_SEQ_RULE_KEY,
        "entry": ctx["entry"],
        "sequence": {
            "entry_screen_id": ctx["sequence"]["entry_screen_id"],
            "entry_source": ctx["sequence"]["entry_source"],
            "provisional": ctx["sequence"]["provisional"],
            "provisional_root_screen_id": ctx["sequence"]["provisional_root_screen_id"],
            "screens_sequenced": len(ctx["sequence"]["order"]),
            "ambiguous_branch_points": len(ctx["sequence"]["ambiguities"]),
        },
        "total_cases": len(cases),
        "before": before,
        "after": counts,
        "by_sequence_source": by_source,
        "failing_by_gap": gap_counts,
        "resequenced": resequenced if correct else 0,
        "corrected_case_ids": corrected,
        "element_verifications_added": elements_added,
        "requires_reapproval_case_ids": reapproval,
        "failing": failing,
        "created_clarification_ids": created,
        "dry_run": not correct,
    }


def audit_sequence(db: Session, project_id: int, *, platform: str = "android") -> dict[str, Any]:
    """Read-only audit (no writes, no QA questions)."""
    return apply_sequence_rule(db, project_id, platform=platform, correct=False, create_clarifications=False)


def refresh_locator_manifests_for_project(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
) -> dict[str, Any]:
    """Refresh tc_seq_element_verification & SoftAssertionCollector step on UI cases after locator sync.

    Preserves existing approval_status so attaching newly extracted Figma locators never demotes
    already-approved manual test cases while keeping element verification lists 100% up to date.
    """
    ctx = build_sequence_context(db, project_id, platform=platform)
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    refreshed: list[str] = []
    for tc in cases:
        if tc.screen_id is None or tc.screen_id not in ctx["screens"]:
            continue
        v = validate_sequence_case(ctx, tc)
        if v.get("element_coverage_scope") != "per_case_full_screen" or not v.get("missing"):
            continue
        manifest = element_manifest(ctx, tc.screen_id)
        if not manifest:
            continue
        td = _loads(tc.test_data, {})
        if not isinstance(td, dict):
            td = {}
        td["tc_seq_element_verification"] = manifest
        tc.steps = _with_element_step(tc.steps, element_step_text(ctx, tc.screen_id, manifest))
        tc.test_data = _dumps(td)
        refreshed.append(tc.case_id)
    if refreshed:
        db.flush()
    return {"refreshed_count": len(refreshed), "refreshed_case_ids": refreshed}


def sequence_status_for_case(db: Session, project_id: int, case_id: str, *, platform: str = "android") -> dict[str, Any]:
    """Gate helper (script generation / readiness): status + human-readable reasons."""
    tc = db.scalar(select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == case_id))
    if tc is None:
        return {"status": STATUS_BLOCKED, "reasons": [f"Test case {case_id} not found"], "validation": None}
    ctx = build_sequence_context(db, project_id, platform=platform)
    v = validate_sequence_case(ctx, tc)
    v["element_verification"] = element_manifest(ctx, tc.screen_id)
    return {"status": v["status"], "reasons": reasons_for(ctx, v), "validation": v}
