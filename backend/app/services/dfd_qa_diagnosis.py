"""Why is an open QA question (not) answerable from the approved DFD? Deterministic, zero AI.

For every open clarification of one project this classifies the question, states the reason it is
still open and attaches the DFD-pack evidence QA needs (``evidence.dfd_diagnosis``, preserved across
clarification syncs):

* screen-pack inventory node ids (read-only; a DFD screen maps only on an exact, unique node id),
* launch-screen candidate analysis (DFD start name ↔ Figma frames; a recommendation is never approved),
* AI-inferred register rows from draft DFD documents, labelled "AI-inferred, needs QA review".

Locator questions are never answered from the DFD — Figma is the exclusive locator source.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DfdNavigationEdge, DfdScreenMapping, DfdVersion, NavFlow, QAClarification, Screen
from app.services.dfd_navigation import (
    CONFLICT_QUESTION_PREFIX,
    MAPPING_QUESTION_PREFIX,
    approved_version,
    edge_provenance,
    normalize_screen_name,
)
from app.services.qa_clarifications import (
    BLOCKED_FIGMA_NO_TEST_IDS,
    _append_history,
    figma_locator_screen_ids,
    locator_block_evidence,
)

AI_INFERRED_LABEL = "AI-inferred, needs QA review"
_MAX_AI_ROWS = 5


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


def _raw_tokens(name: str | None) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", str(name or "").lower()) if t and t not in {"screen", "the"}}


def _stored_json(v: DfdVersion) -> Any:
    path = Path(v.storage_path or "")
    if v.file_type != "json" or not path.is_file():
        return None
    data = path.read_bytes()
    if v.sha256 and hashlib.sha256(data).hexdigest() != v.sha256:
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None


def _pack_inventory(db: Session, project_id: int, doc_id: int | None) -> dict[str, list[dict[str, Any]]]:
    """Exact screen name → inventory rows (node id, module, type) from the approved document's pack files."""
    out: dict[str, list[dict[str, Any]]] = {}
    if doc_id is None:
        return out
    for v in db.scalars(select(DfdVersion).where(DfdVersion.project_id == project_id, DfdVersion.document_id == doc_id)).all():
        obj = _stored_json(v)
        inv = obj.get("sourceScreenInventory") if isinstance(obj, dict) else None
        if not isinstance(inv, list):
            continue
        seen: set[tuple[str, str]] = set()
        for r in inv:
            name, node = str(r.get("screenName") or "").strip(), str(r.get("figmaNodeId") or "").strip()
            if name and node and (name, node) not in seen:
                seen.add((name, node))
                out.setdefault(name, []).append({"figma_node_id": node, "module": r.get("moduleName"), "node_type": r.get("nodeType"),
                                                 "reconciliation_source": r.get("reconciliationSource"),
                                                 "source_file": v.filename, "dfd_version_id": v.id,
                                                 "version_approved": v.approval_status == "approved"})
        break
    return out


def _ai_inferred_rows(db: Session, project_id: int) -> list[dict[str, Any]]:
    """Register rows marked AI_INFERRED in draft (unapproved) DFD documents — evidence only."""
    rows: list[dict[str, Any]] = []
    for v in db.scalars(select(DfdVersion).where(DfdVersion.project_id == project_id, DfdVersion.approval_status != "approved")).all():
        obj = _stored_json(v)
        edges = obj.get("edges") if isinstance(obj, dict) else None
        if not isinstance(edges, list):
            continue
        for e in edges:
            ev = e.get("evidence") if isinstance(e.get("evidence"), dict) else {}
            if ev.get("connectionStatus") != "AI_INFERRED":
                continue
            rows.append({
                "label": AI_INFERRED_LABEL,
                "dfd_version_id": v.id,
                "record_id": ev.get("record_id"),
                "from": e.get("from"), "to": e.get("to"), "trigger": e.get("label"),
                "from_node_id": e.get("from_node_id"), "to_node_id": e.get("to_node_id"),
                "evidence_source": ev.get("evidenceSource"),
            })
    return rows


def _launch_analysis(db: Session, project_id: int, version: DfdVersion | None, screens: dict[int, Screen]) -> dict[str, Any]:
    if version is None:
        return {"reason": "no_approved_dfd"}
    start_edges = list(db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == version.id, DfdNavigationEdge.is_start.is_(True))).all())
    names = sorted({e.target_name for e in start_edges})
    if len(names) != 1:
        return {"reason": "dfd_start_missing_or_multiple", "dfd_start_names": names}
    start = names[0]
    want = _raw_tokens(start)
    cands = [s for s in screens.values() if want and want <= _raw_tokens(s.name)]
    figma_auto: dict[int, list[int]] = {}
    for f in db.scalars(select(NavFlow).where(NavFlow.project_id == project_id)).all():
        p = _loads(f.steps_json, {})
        trig = p.get("trigger") if isinstance(p.get("trigger"), dict) else {}
        if p.get("evidence") == "figma_reaction" and str(trig.get("type") or "").upper() == "AFTER_TIMEOUT" and f.to_screen_id:
            figma_auto.setdefault(f.from_screen_id, []).append(f.id)
    dfd_auto: dict[int, list[int]] = {}
    for e in db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == version.id, DfdNavigationEdge.action == "auto")).all():
        if e.status == "approved" and e.source_screen_id:
            dfd_auto.setdefault(e.source_screen_id, []).append(e.id)
    rows = []
    for s in sorted(cands, key=lambda x: x.id):
        rows.append({"screen_id": s.id, "name": s.name, "figma_node_id": s.figma_node_id,
                     "figma_auto_transition_flow_ids": figma_auto.get(s.id, []),
                     "approved_dfd_auto_edge_ids": dfd_auto.get(s.id, [])})
    strong = [r for r in rows if r["figma_auto_transition_flow_ids"] and r["approved_dfd_auto_edge_ids"]]
    out: dict[str, Any] = {
        "dfd_start_name": start,
        "dfd_start_edge_ids": [e.id for e in start_edges],
        "rule": "Candidates = Figma frames whose name contains every word of the DFD start name, incl. qualifiers.",
        "candidates": rows,
        "reason": "dfd_start_name_matches_multiple_frames" if len(rows) > 1 else ("dfd_start_name_unmapped" if not rows else "single_candidate"),
        "pack_states_exact_node_id": False,
    }
    if len(strong) == 1:
        out["recommendation"] = {
            "screen_id": strong[0]["screen_id"],
            "name": strong[0]["name"],
            "figma_node_id": strong[0]["figma_node_id"],
            "status": "recommendation_only_not_approved",
            "why": "Only candidate with both a Figma AFTER_TIMEOUT prototype transition and an approved, node-exact DFD "
                   "auto-transition, matching the DFD start edge 'Splash -> Onboarding 1: Automatic transition'.",
        }
    return out


def _mapping_reason(m: DfdScreenMapping | None, inventory: dict[str, list[dict[str, Any]]], screens_by_node: dict[str, Screen],
                    raw_names: list[str]) -> dict[str, Any]:
    if m is None:
        return {"reason": "mapping_row_missing", "answerable_from_dfd": False}
    inv_rows = [r for n in raw_names for r in inventory.get(n, [])]
    in_figma = sorted({r["figma_node_id"] for r in inv_rows if r["figma_node_id"] in screens_by_node})
    out: dict[str, Any] = {"dfd_names": raw_names, "mapping_status": m.status, "match_rule": m.match_rule,
                           "inventory_rows": inv_rows[:8]}
    if m.status == "confirmed":
        out.update(reason="mapped", answerable_from_dfd=True)
    elif len(in_figma) == 1 and len({r["figma_node_id"] for r in inv_rows}) == 1:
        approved = all(r.get("version_approved") for r in inv_rows)
        out.update(reason="inventory_unique_node_id" if approved else "draft_inventory_unique_node_id",
                   answerable_from_dfd=approved, inventory_screen_id=screens_by_node[in_figma[0]].id)
        if not approved:
            out["detail"] = ("Only a draft (unapproved) pack inventory gives this name a single node id — "
                             "evidence for the QA answer, not an approval source.")
    elif len(in_figma) > 1:
        out.update(reason="duplicate_named_frames_in_figma", answerable_from_dfd=False,
                   detail=f"The pack inventory lists {len(in_figma)} Figma frames with this exact name; DFD rows using the name carry no node id.")
    elif inv_rows:
        out.update(reason="inventory_node_not_in_figma_export", answerable_from_dfd=False,
                   detail="The pack inventory node id is not a screen in the imported Figma export.")
    elif m.match_rule == "fuzzy_name_needs_qa" or m.status == "ambiguous":
        out.update(reason="feature_level_name_fuzzy_only", answerable_from_dfd=False,
                   detail="Feature-level DFD node without a Figma node id; only fuzzy name candidates exist.")
    else:
        out.update(reason="feature_level_name_no_figma_frame", answerable_from_dfd=False,
                   detail="Feature-level DFD node (module diagram) — no Figma frame or inventory node with this name.")
    return out


def diagnose_open_questions(db: Session, project_id: int, *, attach: bool = False, actor: str = "system:dfd-diagnosis") -> dict[str, Any]:
    from app.services.navigation_completeness import LAUNCH_SCREEN_QUESTION_KEY

    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    screens_by_node = {s.figma_node_id: s for s in screens.values() if s.figma_node_id}
    version = approved_version(db, project_id)
    doc_id = version.document_id if version is not None else None
    inventory = _pack_inventory(db, project_id, doc_id)
    ai_rows = _ai_inferred_rows(db, project_id)
    ai_by_node: dict[str, list[dict[str, Any]]] = {}
    for r in ai_rows:
        for n in (r.get("from_node_id"), r.get("to_node_id")):
            if n:
                ai_by_node.setdefault(str(n), []).append(r)
    mappings = {m.normalized_name: m for m in db.scalars(select(DfdScreenMapping).where(DfdScreenMapping.version_id == (version.id if version else -1))).all()}
    raw_names: dict[str, list[str]] = {}
    edges = list(db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == (version.id if version else -1))).all())
    for e in edges:
        for n in (e.source_name, e.target_name):
            lst = raw_names.setdefault(normalize_screen_name(n), [])
            if n not in lst:
                lst.append(n)
    prov = edge_provenance(version) if version is not None else {}
    node_resolved_names = {e.source_name for e in edges if (prov.get(int(e.seq or 0)) or {}).get("from_node_id")} | {
        e.target_name for e in edges if (prov.get(int(e.seq or 0)) or {}).get("to_node_id")}
    launch = _launch_analysis(db, project_id, version, screens)
    figma_locator_screens = figma_locator_screen_ids(db, project_id)
    approved_by_screen: dict[int, list[int]] = {}
    for e in edges:
        if e.status == "approved" and e.source_screen_id:
            approved_by_screen.setdefault(e.source_screen_id, []).append(e.id)

    items: list[dict[str, Any]] = []
    rows = list(db.scalars(select(QAClarification).where(QAClarification.project_id == project_id, QAClarification.status == "open").order_by(QAClarification.id)).all())
    for q in rows:
        key = q.question_key or ""
        diag: dict[str, Any] = {"dfd_version_id": version.id if version else None}
        if q.category == "locator":
            diag.update(reason="locators_come_only_from_figma", answerable_from_dfd=False,
                        **locator_block_evidence(q.screen_id in figma_locator_screens))
        elif key.startswith(MAPPING_QUESTION_PREFIX):
            norm = key[len(MAPPING_QUESTION_PREFIX):]
            names = raw_names.get(norm) or ([mappings[norm].dfd_screen_name] if norm in mappings else [])
            unresolved = [n for n in names if n not in node_resolved_names] or names
            diag.update(_mapping_reason(mappings.get(norm), inventory, screens_by_node, unresolved))
            resolved_variants = [n for n in names if n in node_resolved_names and n not in unresolved]
            if resolved_variants:
                diag["resolved_by_node_id"] = resolved_variants
        elif key == LAUNCH_SCREEN_QUESTION_KEY:
            diag.update(launch, answerable_from_dfd=False)
        elif key.startswith(CONFLICT_QUESTION_PREFIX):
            diag.update(reason="figma_and_dfd_disagree", answerable_from_dfd=False,
                        detail="Figma prototype and an approved DFD record name different destinations; QA must choose.")
        elif key.startswith("manual:navigation:"):
            diag.update(reason="dfd_marks_route_qa_review_required", answerable_from_dfd=False,
                        detail="The approved DFD draws this route dashed (QA_REVIEW_REQUIRED) without a destination screen.")
        elif key.startswith("behavior:splash:"):
            diag.update(reason="splash_duration_not_stated_for_this_frame", answerable_from_dfd=False,
                        detail="No Figma timeout value and no node-exact DFD record states this frame's duration.",
                        approved_dfd_edge_ids_from_screen=approved_by_screen.get(q.screen_id or -1, []))
        elif key.startswith("behavior:onboarding:") or key.startswith("nav:unresolved:"):
            sc = screens.get(q.screen_id or -1)
            same_name = [s.id for s in screens.values() if sc and s.name == sc.name and s.id != sc.id]
            diag.update(reason="duplicate_named_frame_dfd_rows_name_only" if same_name else "no_approved_dfd_edge_for_screen",
                        answerable_from_dfd=False, same_name_screen_ids=same_name,
                        approved_dfd_edge_ids_from_screen=approved_by_screen.get(q.screen_id or -1, []))
        else:
            diag.update(reason="not_a_dfd_question", answerable_from_dfd=False)
        if q.category != "locator":
            nodes = {screens[q.screen_id].figma_node_id} if q.screen_id in screens else set()
            if key.startswith(MAPPING_QUESTION_PREFIX):
                for opt in _loads(q.options_json, []):
                    if isinstance(opt, dict) and opt.get("screen_id") in screens:
                        nodes.add(screens[opt["screen_id"]].figma_node_id)
            related = [r for n in nodes if n for r in ai_by_node.get(n, [])][:_MAX_AI_ROWS]
            if related:
                diag["ai_inferred_register_rows"] = related
        items.append({"clarification_id": q.id, "question_id": f"QA-{q.id:04d}", "category": q.category, "question_key": key, **diag})
        if attach:
            ev = _loads(q.evidence_json, {})
            ev["dfd_diagnosis"] = {k: v for k, v in diag.items() if k not in ("blocked_category", "blocked_label", "recommended_path")}
            if q.category == "locator":
                ev.update(locator_block_evidence(q.screen_id in figma_locator_screens))
            q.evidence_json = _dumps(ev)
            if key.startswith(MAPPING_QUESTION_PREFIX) and diag.get("resolved_by_node_id") and diag.get("dfd_names"):
                text = (f"Which Figma screen does the DFD screen '{diag['dfd_names'][0]}' correspond to? "
                        f"('{diag['resolved_by_node_id'][0]}' is already mapped by its exact Figma node id.)")
                if q.question != text:
                    q.question = text
                    _append_history(q, "rescoped", actor, "Name variant resolved by exact Figma node id; question narrowed to the remaining DFD name")

    summary: dict[str, dict[str, int]] = {}
    for it in items:
        cat = summary.setdefault(it["category"], {})
        cat[it["reason"]] = cat.get(it["reason"], 0) + 1
    if attach:
        db.commit()
    return {
        "project_id": project_id,
        "approved_dfd_version_id": version.id if version else None,
        "open_questions": len(items),
        "by_category_reason": summary,
        "answerable_from_dfd": sum(1 for it in items if it.get("answerable_from_dfd")),
        "locator_blocked_figma_no_test_ids": sum(1 for it in items if it.get("blocked_category") == BLOCKED_FIGMA_NO_TEST_IDS),
        "ai_inferred_rows_available": len(ai_rows),
        "launch_screen": launch,
        "items": items,
        "ai_tokens_used": 0,
    }
