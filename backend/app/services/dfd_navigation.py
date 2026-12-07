"""DFD ↔ Figma screen mapping, navigation comparison, QA conflicts and DFD approval (zero AI).

Rules:
* Never map silently by similar names: exact normalized-name matches are ``suggested``; fuzzy or
  multi-candidate matches are ``ambiguous`` and asked to QA; only QA (or a previously confirmed /
  approved-knowledge mapping in the same project) produces ``confirmed``.
* Figma prototype navigation outranks the DFD; the approved DFD only fills gaps. Disagreements
  create QA clarifications with evidence from both sources.
* DFD edges never carry locators — Figma remains the exclusive locator source.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    DfdDocument,
    DfdNavigationEdge,
    DfdScreenMapping,
    DfdVersion,
    KnowledgeRecord,
    NavFlow,
    QAClarification,
    Screen,
)
from app.services.dfd_extraction import is_pseudo_node

RESOLUTION_SOURCE_DFD = "Approved DFD"
FIGMA_EVIDENCE = {"figma_reaction", "documentation_connector", "documentation_map_row", "tid_name_match", "flow_starting_point"}
MAPPING_QUESTION_PREFIX = "dfd:mapping:"
CONFLICT_QUESTION_PREFIX = "dfd:conflict:"
_STOP = {"tid", "btn", "button", "link", "txt", "screen", "the", "an", "a", "on", "to", "tap", "click", "and", "or",
         "show", "stay", "input", "page", "state", "region", "prototype", "dashed", "of", "in", "for"}
_COMPACT_STOP = {"tid", "btn", "button", "link", "txt", "the", "a", "an", "tap", "click", "on", "dashed"}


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


def normalize_screen_name(name: str | None) -> str:
    text = re.sub(r"\([^)]*\)", " ", str(name or ""))
    text = re.sub(r"^\s*(screen|state|map)\s*/", " ", text, flags=re.IGNORECASE)
    words = [w for w in re.split(r"[^a-z0-9]+", text.lower()) if w and w not in {"screen", "page", "the"}]
    return " ".join(words)


def _compact(norm: str) -> str:
    return norm.replace(" ", "")


def _tokens(text: str | None) -> set[str]:
    raw = str(text or "")
    raw = re.sub(r"^(tid:|Screen/|State/)", "", raw)
    return {t for t in re.split(r"[^a-z0-9]+", raw.lower()) if len(t) >= 3 and t not in _STOP}


def label_matches_trigger(label: str | None, trigger: dict[str, Any]) -> bool:
    """DFD connector label ↔ Figma trigger (locator/name/label): token overlap or compact containment."""
    texts = [str(trigger.get(k) or "") for k in ("locatorId", "label", "name")]
    if not label or not any(texts):
        return False
    if _tokens(label) & set().union(*(_tokens(t) for t in texts)):
        return True
    words = [w for w in re.split(r"[^a-z0-9]+", label.lower()) if w and w not in _COMPACT_STOP]
    compact = "".join(words)
    return len(compact) >= 4 and any(compact in re.sub(r"[^a-z0-9]+", "", t.lower()) for t in texts)


def _screens(db: Session, project_id: int) -> dict[int, Screen]:
    return {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}


def _flow_rows(db: Session, project_id: int) -> list[NavFlow]:
    return list(db.scalars(select(NavFlow).where(NavFlow.project_id == project_id).order_by(NavFlow.id)).all())


# ---------------------------------------------------------------------------
# Screen mapping
# ---------------------------------------------------------------------------


def _approved_kb_mappings(db: Session, project_id: int) -> dict[str, tuple[int, int]]:
    """normalized compact name → (screen_id, knowledge_record_id) from approved project DFD knowledge."""
    out: dict[str, tuple[int, int]] = {}
    for rec in db.scalars(
        select(KnowledgeRecord).where(
            KnowledgeRecord.project_id == project_id,
            KnowledgeRecord.category == "navigation_dfd",
            KnowledgeRecord.approval_status.in_(("approved", "verified")),
        )
    ).all():
        body = _loads(rec.body, {})
        for key, val in (body.get("figma_screen_mapping") or {}).items():
            if isinstance(val, list) and val and isinstance(val[0], int):
                out[_compact(normalize_screen_name(key))] = (val[0], rec.id)
    return out


def map_version_screens(db: Session, version: DfdVersion) -> dict[str, Any]:
    """Create/refresh DfdScreenMapping rows for every DFD node name in the version."""
    project_id = version.project_id
    screens = _screens(db, project_id)
    names: list[str] = []
    for e in db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == version.id)).all():
        for n in (e.source_name, e.target_name):
            if n not in names:
                names.append(n)
    for n in (_loads(version.extraction_json, {}).get("screens") or []):
        if n not in names:
            names.append(n)
    existing = {
        m.normalized_name: m
        for m in db.scalars(select(DfdScreenMapping).where(DfdScreenMapping.version_id == version.id)).all()
    }
    previous: dict[str, DfdScreenMapping] = {}
    for m in db.scalars(
        select(DfdScreenMapping)
        .where(
            DfdScreenMapping.project_id == project_id,
            DfdScreenMapping.version_id != version.id,
            DfdScreenMapping.status == "confirmed",
        )
        .order_by(DfdScreenMapping.id)
    ).all():
        previous[m.normalized_name] = m
    kb_maps = _approved_kb_mappings(db, project_id)
    by_compact: dict[str, list[Screen]] = {}
    by_name: dict[str, list[Screen]] = {}
    for s in screens.values():
        name_key = _compact(normalize_screen_name(s.name))
        if name_key:
            by_name.setdefault(name_key, []).append(s)
        keys = {name_key, _compact(normalize_screen_name(s.screen_code))}
        for k in keys:
            if k:
                by_compact.setdefault(k, []).append(s)
    counts = {"confirmed": 0, "suggested": 0, "ambiguous": 0, "unmapped": 0, "pseudo": 0}
    for name in names:
        norm = normalize_screen_name(name)
        row = existing.get(norm)
        if row is None:
            row = DfdScreenMapping(project_id=project_id, version_id=version.id, dfd_screen_name=name[:512], normalized_name=norm)
            db.add(row)
            existing[norm] = row
        if row.match_rule == "qa_confirmed" or (row.status == "confirmed" and row.confirmed_by):
            counts["pseudo" if row.status == "pseudo" else "confirmed"] += 1
            continue
        if is_pseudo_node(name):
            row.status, row.is_pseudo, row.match_rule, row.screen_id = "pseudo", True, "start_marker", None
            counts["pseudo"] += 1
            continue
        compact = _compact(norm)
        prev = previous.get(norm)
        exact = list({s.id: s for s in by_compact.get(compact, [])}.values())
        name_exact = by_name.get(compact, [])
        if len(exact) > 1 and len(name_exact) == 1:
            exact = name_exact
        cands: list[Screen] = []
        if prev is not None and prev.screen_id in screens:
            row.screen_id, row.status = prev.screen_id, "confirmed"
            row.match_rule = f"previous_confirmed_mapping:v{prev.version_id}"
            row.confirmed_by = prev.confirmed_by
            row.confirmed_at = prev.confirmed_at
        elif compact in kb_maps and kb_maps[compact][0] in screens:
            sid, rec_id = kb_maps[compact]
            row.screen_id, row.status = sid, "confirmed"
            row.match_rule = f"approved_project_dfd_knowledge:#{rec_id}"
            row.confirmed_by = f"knowledge_record:{rec_id}"
            row.confirmed_at = _utcnow()
        elif len(exact) == 1:
            row.screen_id, row.status, row.match_rule = exact[0].id, "suggested", "exact_normalized_name"
            cands = exact
        else:
            want = set(norm.split())
            fuzzy = [
                s for s in screens.values()
                if want and (
                    set(normalize_screen_name(s.name).split()) <= want
                    or want <= set(normalize_screen_name(s.name).split())
                )
                and normalize_screen_name(s.name)
            ]
            cands = exact or fuzzy
            row.screen_id = None
            row.status = "ambiguous" if cands else "unmapped"
            row.match_rule = "multiple_exact_matches" if len(exact) > 1 else ("fuzzy_name_needs_qa" if fuzzy else "no_match")
        row.figma_node_id = screens[row.screen_id].figma_node_id if row.screen_id in screens else None
        row.candidates_json = _dumps(
            [{"screen_id": s.id, "name": s.name, "screen_code": s.screen_code, "figma_node_id": s.figma_node_id} for s in cands[:8]]
        )
        counts[row.status] += 1
    db.flush()
    _refresh_edge_screens(db, version)
    db.commit()
    return {"version_id": version.id, "mapping_counts": counts, "total": len(names)}


def _mapping_index(db: Session, version_id: int) -> dict[str, DfdScreenMapping]:
    return {
        m.normalized_name: m
        for m in db.scalars(select(DfdScreenMapping).where(DfdScreenMapping.version_id == version_id)).all()
    }


def _refresh_edge_screens(db: Session, version: DfdVersion) -> None:
    idx = _mapping_index(db, version.id)
    for e in db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == version.id)).all():
        sm, tm = idx.get(normalize_screen_name(e.source_name)), idx.get(normalize_screen_name(e.target_name))
        e.source_screen_id = sm.screen_id if sm else None
        e.target_screen_id = tm.screen_id if tm else None


def confirm_mapping(
    db: Session, project_id: int, mapping_id: int, *, screen_id: int | None, actor: str, not_a_screen: bool = False
) -> DfdScreenMapping:
    row = db.get(DfdScreenMapping, mapping_id)
    if row is None or row.project_id != project_id:
        raise LookupError("DFD screen mapping not found")
    if not_a_screen:
        row.screen_id, row.figma_node_id, row.status = None, None, "pseudo"
        row.is_pseudo = True
    else:
        screen = db.get(Screen, int(screen_id)) if screen_id is not None else None
        if screen is None or screen.project_id != project_id:
            raise ValueError("Pick a Figma screen from this project")
        row.screen_id, row.figma_node_id, row.status = screen.id, screen.figma_node_id, "confirmed"
    row.match_rule = "qa_confirmed"
    row.confirmed_by = actor
    row.confirmed_at = _utcnow()
    version = db.get(DfdVersion, row.version_id)
    _refresh_edge_screens(db, version)
    q = db.scalar(
        select(QAClarification).where(
            QAClarification.project_id == project_id,
            QAClarification.question_key == f"{MAPPING_QUESTION_PREFIX}{row.normalized_name}",
        )
    )
    if q is not None and q.status in ("open", "answered"):
        q.answer = "Not a Figma screen" if not_a_screen else str(row.screen_id)
        q.answer_meta_json = _dumps({"to_screen_id": row.screen_id, "resolution_source": "Manual QA Approval", "dfd_mapping_id": row.id})
        q.status, q.approved_by, q.approved_at = "approved", actor, _utcnow()
    db.commit()
    db.refresh(row)
    return row


def accept_suggested_mappings(db: Session, version: DfdVersion, actor: str) -> int:
    n = 0
    for m in db.scalars(
        select(DfdScreenMapping).where(DfdScreenMapping.version_id == version.id, DfdScreenMapping.status == "suggested")
    ).all():
        m.status, m.match_rule = "confirmed", "exact_normalized_name_accepted_by_qa"
        m.confirmed_by, m.confirmed_at = actor, _utcnow()
        n += 1
    _refresh_edge_screens(db, version)
    db.commit()
    return n


# ---------------------------------------------------------------------------
# Figma comparison
# ---------------------------------------------------------------------------


def _figma_edges(db: Session, project_id: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int | None]:
    resolved: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    start_sid: int | None = None
    for f in _flow_rows(db, project_id):
        p = _loads(f.steps_json, {})
        if p.get("superseded_by"):
            continue
        if p.get("kind") == "flow_starting_point" and f.from_screen_id:
            start_sid = start_sid or f.from_screen_id
            continue
        trig = p.get("trigger") if isinstance(p.get("trigger"), dict) else {}
        toks = _tokens(trig.get("locatorId")) | _tokens(trig.get("label")) | _tokens(trig.get("name"))
        entry = {"id": f.id, "flow_key": f.flow_key, "from": f.from_screen_id, "to": f.to_screen_id,
                 "evidence": p.get("evidence"), "trigger": trig, "tokens": toks, "payload": p}
        if p.get("kind") == "unresolved" and p.get("resolution") == "clarified":
            continue
        if f.from_screen_id and f.to_screen_id:
            resolved.append(entry)
        elif f.from_screen_id:
            unresolved.append(entry)
    return resolved, unresolved, start_sid


def _conflict_key(src: int, figma_dst: int, dfd_dst: int) -> str:
    return f"{CONFLICT_QUESTION_PREFIX}{src}:{figma_dst}:{dfd_dst}"


def _answered_screen(db: Session, q: QAClarification) -> int | None:
    meta = _loads(q.answer_meta_json, {})
    if meta.get("to_screen_id") is not None:
        return int(meta["to_screen_id"])
    ans = (q.answer or "").strip()
    if ans.isdigit():
        return int(ans)
    for o in _loads(q.options_json, []):
        if isinstance(o, dict) and str(o.get("label") or "").strip().lower() == ans.lower() and o.get("screen_id"):
            return int(o["screen_id"])
    return None


def compare_version(db: Session, version: DfdVersion, *, create_questions: bool = True) -> dict[str, Any]:
    project_id = version.project_id
    screens = _screens(db, project_id)
    idx = _mapping_index(db, version.id)
    resolved, unresolved, figma_start = _figma_edges(db, project_id)
    pair_index: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for fe in resolved:
        pair_index.setdefault((fe["from"], fe["to"]), []).append(fe)
    counts: dict[str, int] = {}
    conflicts: list[dict[str, Any]] = []
    dfd_pairs: set[tuple[int, int]] = set()
    edges = list(db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == version.id).order_by(DfdNavigationEdge.seq)).all())
    for e in edges:
        sm = idx.get(normalize_screen_name(e.source_name))
        tm = idx.get(normalize_screen_name(e.target_name))
        detail: dict[str, Any] = {"source_mapping": sm.status if sm else None, "target_mapping": tm.status if tm else None}
        if e.is_start:
            if tm is None or tm.status not in ("confirmed", "suggested"):
                result = "unmapped"
            elif figma_start is None:
                result = "dfd_only"
                detail["note"] = "Figma has no flow starting point; DFD supplies the launch screen."
            else:
                result = "match" if figma_start == tm.screen_id else "conflict"
                detail["figma_start_screen_id"] = figma_start
        elif not sm or not tm or sm.status not in ("confirmed", "suggested") or tm.status not in ("confirmed", "suggested"):
            result = "unmapped"
        else:
            src, dst = sm.screen_id, tm.screen_id
            dfd_pairs.add((src, dst))
            matches = pair_index.get((src, dst)) or []
            if matches:
                result = "match"
                detail["figma_flow_ids"] = [m["id"] for m in matches]
                detail["figma_evidence"] = sorted({str(m["evidence"]) for m in matches})
            elif src == dst and e.outcome == "negative":
                result = "kb_rule_consistent"
                detail["kb_rule"] = "NAV-ERROR-STAY-001"
            else:
                rival = [
                    fe for fe in resolved
                    if fe["from"] == src and fe["to"] != dst and label_matches_trigger(e.label, fe["trigger"])
                    and str(fe["evidence"]) in FIGMA_EVIDENCE
                ]
                if rival:
                    result = "conflict"
                    fe = rival[0]
                    detail["figma_flow_id"] = fe["id"]
                    detail["figma_destination_screen_id"] = fe["to"]
                    conflicts.append({"edge": e, "figma": fe, "src": src, "dfd_dst": dst})
                else:
                    result = "dfd_only"
                    fills = [u for u in unresolved if u["from"] == src and label_matches_trigger(e.label, u["trigger"]) and u["trigger"].get("locatorId")]
                    if len(fills) == 1:
                        detail["fills_unresolved_flow_id"] = fills[0]["id"]
                        detail["figma_trigger_locator"] = fills[0]["trigger"].get("locatorId")
            if result == "conflict":
                key = _conflict_key(src, detail["figma_destination_screen_id"], dst)
                q = db.scalar(select(QAClarification).where(QAClarification.project_id == project_id, QAClarification.question_key == key))
                if q is not None and q.status == "approved":
                    chosen = _answered_screen(db, q)
                    detail["qa_resolution"] = {"clarification_id": q.id, "chosen_screen_id": chosen}
                    result = "resolved_dfd" if chosen == dst else "resolved_figma"
        e.comparison = result
        e.comparison_json = _dumps(detail)
        counts[result] = counts.get(result, 0) + 1
    figma_only = [
        {"flow_id": fe["id"], "from_screen_id": fe["from"], "to_screen_id": fe["to"], "evidence": fe["evidence"]}
        for fe in resolved
        if (fe["from"], fe["to"]) not in dfd_pairs
        and any(m.screen_id == fe["from"] for m in idx.values())
        and any(m.screen_id == fe["to"] for m in idx.values())
        and fe["from"] != fe["to"]
    ]
    created = 0
    if create_questions:
        created = _ensure_dfd_questions(db, version, idx, conflicts, screens)
    db.commit()
    return {
        "version_id": version.id,
        "counts": counts,
        "conflicts": len(conflicts),
        "figma_only_edges": figma_only,
        "figma_start_screen_id": figma_start,
        "questions_created": created,
    }


def _ensure_dfd_questions(
    db: Session,
    version: DfdVersion,
    idx: dict[str, DfdScreenMapping],
    conflicts: list[dict[str, Any]],
    screens: dict[int, Screen],
) -> int:
    from app.services.qa_clarifications import _append_history

    project_id = version.project_id
    existing = {
        q.question_key: q
        for q in db.scalars(select(QAClarification).where(QAClarification.project_id == project_id)).all()
    }
    created = 0
    for m in idx.values():
        if m.status not in ("ambiguous", "unmapped"):
            continue
        key = f"{MAPPING_QUESTION_PREFIX}{m.normalized_name}"
        if key in existing:
            continue
        cands = _loads(m.candidates_json, [])
        pool = cands or [{"screen_id": s.id, "name": s.name} for s in sorted(screens.values(), key=lambda s: s.name or "")]
        options = [{"label": c["name"], "value": str(c["screen_id"]), "screen_id": c["screen_id"]} for c in pool[:25]]
        options.append({"label": "Not a Figma screen (flow marker / external)", "value": "not_a_screen"})
        q = QAClarification(
            project_id=project_id,
            question_key=key,
            module="DFD & Navigation",
            category="screen_mapping",
            question=f"Which Figma screen does the DFD screen '{m.dfd_screen_name}' correspond to?",
            reason=(
                "DFD screen names are never mapped to Figma silently; "
                + ("several Figma screens are plausible." if cands else "no Figma screen name matches.")
            ),
            evidence_json=_dumps({"dfd_version_id": version.id, "dfd_screen_name": m.dfd_screen_name, "match_rule": m.match_rule, "candidates": cands, "dfd_mapping_id": m.id}),
            options_json=_dumps(options),
            priority="high",
            status="open",
            impacted_json=_dumps({"nav_flow_ids": [], "case_ids": [], "script_ids": []}),
        )
        _append_history(q, "created", "system", "DFD screen mapping requires QA confirmation")
        db.add(q)
        existing[key] = q
        created += 1
    for c in conflicts:
        e, fe = c["edge"], c["figma"]
        key = _conflict_key(c["src"], fe["to"], c["dfd_dst"])
        if key in existing:
            continue
        src_name = screens[c["src"]].name if c["src"] in screens else e.source_name
        fig_name = screens[fe["to"]].name if fe["to"] in screens else str(fe["to"])
        dfd_name = screens[c["dfd_dst"]].name if c["dfd_dst"] in screens else e.target_name
        q = QAClarification(
            project_id=project_id,
            question_key=key,
            module=src_name,
            screen_id=c["src"],
            figma_node_id=screens[c["src"]].figma_node_id if c["src"] in screens else None,
            category="navigation",
            question=(
                f"Figma and the DFD disagree: on '{src_name}', '{e.label or e.action}' leads to '{fig_name}' in Figma "
                f"but to '{dfd_name}' in the DFD. Which destination is correct?"
            ),
            reason="Figma prototype navigation and the uploaded DFD conflict — never assumed.",
            evidence_json=_dumps({
                "figma": {"flow_id": fe["id"], "flow_key": fe["flow_key"], "evidence": fe["evidence"], "trigger": fe["trigger"], "destination_screen_id": fe["to"]},
                "dfd": {"version_id": version.id, "edge_id": e.id, "label": e.label, "source": e.source_name, "target": e.target_name, "destination_screen_id": c["dfd_dst"]},
            }),
            options_json=_dumps([
                {"label": fig_name, "value": str(fe["to"]), "screen_id": fe["to"], "source": "Figma"},
                {"label": dfd_name, "value": str(c["dfd_dst"]), "screen_id": c["dfd_dst"], "source": "DFD"},
            ]),
            priority="high",
            status="open",
            impacted_json=_dumps({"nav_flow_ids": [fe["id"]], "case_ids": [], "script_ids": []}),
        )
        _append_history(q, "created", "system", "Figma vs DFD navigation conflict")
        db.add(q)
        existing[key] = q
        created += 1
    db.flush()
    return created


# ---------------------------------------------------------------------------
# Approval → nav_flows (gap filling only)
# ---------------------------------------------------------------------------


def _edge_flow_key(doc_id: int, src: Screen, dst: Screen, label: str | None) -> str:
    h = hashlib.sha1(f"{src.id}|{dst.id}|{label or ''}".encode("utf-8")).hexdigest()[:10]
    return f"dfd.d{doc_id}.{src.screen_code}->{dst.screen_code}.{h}"[:240]


def approve_version(db: Session, version: DfdVersion, *, actor: str, accept_suggested: bool = False) -> dict[str, Any]:
    from app.services.nav_flows import _upsert_flow, clarify_nav_flow

    if version.extraction_status != "extracted":
        raise ValueError("Extract navigation before approving the DFD.")
    if accept_suggested:
        accept_suggested_mappings(db, version, actor)
    map_version_screens(db, version)
    compare = compare_version(db, version, create_questions=True)
    project_id = version.project_id
    screens = _screens(db, project_id)
    idx = _mapping_index(db, version.id)
    doc = db.get(DfdDocument, version.document_id)
    stamp = _utcnow()
    summary = {"applied_new": 0, "filled_unresolved": 0, "confirmed_figma": 0, "same_screen_error": 0,
               "pending_mapping": 0, "conflicts_pending": 0, "start_edges": 0, "kept_figma": 0}
    applied_keys: set[str] = set()
    for e in db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == version.id).order_by(DfdNavigationEdge.seq)).all():
        sm = idx.get(normalize_screen_name(e.source_name))
        tm = idx.get(normalize_screen_name(e.target_name))
        detail = _loads(e.comparison_json, {})
        if e.is_start:
            e.status = "approved" if tm is not None and tm.status == "confirmed" else "pending_mapping"
            summary["start_edges" if e.status == "approved" else "pending_mapping"] += 1
            continue
        if not (sm and tm and sm.status == "confirmed" and tm.status == "confirmed"):
            e.status = "pending_mapping"
            summary["pending_mapping"] += 1
            continue
        src, dst = screens[sm.screen_id], screens[tm.screen_id]
        dfd_meta = {"dfd_document_id": doc.id, "dfd_version_id": version.id, "dfd_edge_id": e.id, "dfd_label": e.label,
                    "dfd_edge_type": e.edge_type, "dfd_outcome": e.outcome}
        if e.comparison == "match":
            for fid in detail.get("figma_flow_ids") or []:
                f = db.get(NavFlow, fid)
                p = _loads(f.steps_json, {})
                p.update({"dfd_confirmed": True, "dfd_confirmed_at": stamp.isoformat(), **dfd_meta})
                f.steps_json = _dumps(p)
                e.nav_flow_id = fid
            e.status = "approved"
            summary["confirmed_figma"] += 1
            continue
        if e.comparison in ("conflict",):
            e.status = "conflict"
            summary["conflicts_pending"] += 1
            continue
        if e.comparison == "resolved_figma":
            e.status = "rejected"
            summary["kept_figma"] += 1
            continue
        fill_id = detail.get("fills_unresolved_flow_id")
        if fill_id and e.comparison == "dfd_only":
            edge = clarify_nav_flow(
                db, project_id, int(fill_id), to_screen_id=dst.id, from_screen_id=src.id,
                trigger_locator=detail.get("figma_trigger_locator"), user=actor, allow_same_screen=src.id == dst.id,
                evidence="approved_dfd", resolution_source=RESOLUTION_SOURCE_DFD,
                extra_steps={**dfd_meta, "dfd_confirmed": True, "swipe_direction": e.direction} if e.direction else {**dfd_meta, "dfd_confirmed": True},
            )
            e.nav_flow_id = edge.id
            e.status = "approved"
            applied_keys.add(edge.flow_key)
            summary["filled_unresolved"] += 1
            continue
        swipe = e.action in ("swipe", "swipe_or_tap") and e.direction
        trigger: dict[str, Any] = {
            "type": "SWIPE" if swipe else ("AFTER_TIMEOUT" if e.action == "auto" else "DFD_ACTION"),
            "label": e.label,
            "locatorId": None,
        }
        if swipe:
            trigger["direction"] = e.direction
        key = _edge_flow_key(doc.id, src, dst, e.label)
        payload = {
            "kind": "resolved_edge",
            "evidence": "approved_dfd",
            "confidence": "qa_approved_dfd",
            "resolution": "approved_dfd",
            "resolution_source": RESOLUTION_SOURCE_DFD,
            "trigger": trigger,
            "from_code": src.screen_code,
            "to_code": dst.screen_code,
            "same_screen_stay": src.id == dst.id,
            "swipe_direction": e.direction if swipe else None,
            "dfd_confirmed": True,
            "approved_by": actor,
            "approved_at": stamp.isoformat(),
            "locator_note": "DFD edges carry no locators; Figma remains the exclusive locator source.",
            **dfd_meta,
        }
        flow = _upsert_flow(db, project_id, key, steps=payload, from_screen_id=src.id, to_screen_id=dst.id)
        db.flush()
        e.nav_flow_id = flow.id
        e.status = "approved"
        applied_keys.add(key)
        summary["same_screen_error" if src.id == dst.id else "applied_new"] += 1
    # Older approved versions of this document: supersede DFD-only edges that are no longer present.
    superseded = 0
    for old in db.scalars(
        select(DfdVersion).where(DfdVersion.document_id == doc.id, DfdVersion.id != version.id, DfdVersion.approval_status == "approved")
    ).all():
        old.approval_status = "superseded"
        for f in _flow_rows(db, project_id):
            p = _loads(f.steps_json, {})
            if p.get("dfd_version_id") == old.id and p.get("evidence") == "approved_dfd" and f.flow_key not in applied_keys and not p.get("superseded_by"):
                p["superseded_by"] = f"dfd:v{version.version_no}"
                f.steps_json = _dumps(p)
                superseded += 1
    version.approval_status = "approved"
    version.approved_by = actor
    version.approved_at = stamp
    doc.approved_version_id = version.id
    db.commit()
    from app.services.navigation_resolver import auto_resolve_clarifications
    from app.services.kb_lifecycle import detect_outdated_answers

    resolution = auto_resolve_clarifications(db, project_id, actor="system:dfd-approval")
    outdated = detect_outdated_answers(db, project_id)
    from app.services.dashboard_cache import invalidate_dashboard_cache

    invalidate_dashboard_cache(project_id)
    message = (
        f"DFD v{version.version_no} approved: {summary['applied_new']} new edge(s), {summary['filled_unresolved']} Figma gap(s) filled, "
        f"{summary['confirmed_figma']} Figma edge(s) confirmed; {summary['pending_mapping']} awaiting mapping, "
        f"{summary['conflicts_pending']} conflict(s) awaiting QA; {resolution.get('resolved', 0)} question(s) auto-resolved."
    )
    return {"version_id": version.id, "summary": summary, "superseded_old_dfd_edges": superseded,
            "comparison": compare["counts"], "auto_resolution": resolution, "revalidation": outdated, "message": message}


def approved_version(db: Session, project_id: int) -> DfdVersion | None:
    return db.scalar(
        select(DfdVersion)
        .where(DfdVersion.project_id == project_id, DfdVersion.approval_status == "approved")
        .order_by(DfdVersion.approved_at.desc(), DfdVersion.id.desc())
    )


# ---------------------------------------------------------------------------
# Read models
# ---------------------------------------------------------------------------


def serialize_edge(e: DfdNavigationEdge, screens: dict[int, Screen]) -> dict[str, Any]:
    return {
        "id": e.id, "seq": e.seq, "source_name": e.source_name, "target_name": e.target_name,
        "source_screen_id": e.source_screen_id, "target_screen_id": e.target_screen_id,
        "source_screen": screens[e.source_screen_id].name if e.source_screen_id in screens else None,
        "target_screen": screens[e.target_screen_id].name if e.target_screen_id in screens else None,
        "action": e.action, "direction": e.direction, "label": e.label, "edge_type": e.edge_type,
        "outcome": e.outcome, "condition": e.condition, "is_start": e.is_start, "status": e.status,
        "comparison": e.comparison, "comparison_detail": _loads(e.comparison_json, {}), "nav_flow_id": e.nav_flow_id,
    }


def serialize_mapping(m: DfdScreenMapping, screens: dict[int, Screen]) -> dict[str, Any]:
    return {
        "id": m.id, "dfd_screen_name": m.dfd_screen_name, "normalized_name": m.normalized_name,
        "screen_id": m.screen_id, "screen_name": screens[m.screen_id].name if m.screen_id in screens else None,
        "figma_node_id": m.figma_node_id, "status": m.status, "match_rule": m.match_rule,
        "candidates": _loads(m.candidates_json, []), "is_pseudo": m.is_pseudo,
        "confirmed_by": m.confirmed_by, "confirmed_at": m.confirmed_at.isoformat() if m.confirmed_at else None,
    }


def version_detail(db: Session, version: DfdVersion, *, filters: dict[str, str | None] | None = None) -> dict[str, Any]:
    from app.services.dfd_storage import serialize_version

    screens = _screens(db, version.project_id)
    stmt = select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == version.id)
    f = filters or {}
    if f.get("edge_type"):
        stmt = stmt.where(DfdNavigationEdge.edge_type == f["edge_type"])
    if f.get("comparison"):
        stmt = stmt.where(DfdNavigationEdge.comparison == f["comparison"])
    if f.get("status"):
        stmt = stmt.where(DfdNavigationEdge.status == f["status"])
    edges = list(db.scalars(stmt.order_by(DfdNavigationEdge.seq)).all())
    if f.get("screen"):
        needle = str(f["screen"]).lower()
        edges = [e for e in edges if needle in e.source_name.lower() or needle in e.target_name.lower()]
    maps = list(db.scalars(select(DfdScreenMapping).where(DfdScreenMapping.version_id == version.id).order_by(DfdScreenMapping.id)).all())
    return {
        "version": serialize_version(version, include_extraction=True),
        "edges": [serialize_edge(e, screens) for e in edges],
        "mappings": [serialize_mapping(m, screens) for m in maps],
        "figma_screens": [{"id": s.id, "name": s.name, "screen_code": s.screen_code, "figma_node_id": s.figma_node_id} for s in sorted(screens.values(), key=lambda s: s.id)],
    }


def export_mapping(db: Session, version: DfdVersion, fmt: str) -> tuple[str, str]:
    detail = version_detail(db, version)
    if fmt == "json":
        return json.dumps({"version": detail["version"], "mappings": detail["mappings"], "edges": detail["edges"]}, indent=2, default=str), "application/json"
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Seq", "DFD Source", "Figma Source", "DFD Destination", "Figma Destination", "Action", "Direction",
                "Label", "Edge Type", "Outcome", "Start", "Status", "Figma Comparison", "Nav Flow ID"])
    for e in detail["edges"]:
        w.writerow([e["seq"], e["source_name"], e["source_screen"] or "", e["target_name"], e["target_screen"] or "",
                    e["action"] or "", e["direction"] or "", e["label"] or "", e["edge_type"], e["outcome"],
                    "yes" if e["is_start"] else "", e["status"], e["comparison"] or "", e["nav_flow_id"] or ""])
    w.writerow([])
    w.writerow(["DFD Screen", "Mapping Status", "Figma Screen", "Figma Node ID", "Match Rule"])
    for m in detail["mappings"]:
        w.writerow([m["dfd_screen_name"], m["status"], m["screen_name"] or "", m["figma_node_id"] or "", m["match_rule"] or ""])
    return buf.getvalue(), "text/csv; charset=utf-8"
