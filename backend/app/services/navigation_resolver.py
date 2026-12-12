"""Deterministic navigation resolution & QA auto-resolution (zero AI tokens).

Priority: (1) Figma prototype connections, (2) approved project DFD, (3) approved project
requirements (project knowledge, kb_category ``project_requirements``), (4) previous QA answers,
(5) global Approved Knowledge Base Rules (NAV-ERROR-STAY-001, NAV-PATH-001),
(6) AI suggestions — never auto-applied (QA approval required).

A question is auto-resolved only with clear, applicable, authoritative evidence; the resolution
source is recorded on the clarification. Idempotent: approved/dismissed rows are never touched and
rows explicitly reopened by QA are left for QA.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import DfdNavigationEdge, DfdScreenMapping, DfdVersion, KnowledgeRecord, NavFlow, QAClarification, Screen, TestCase
from app.services.dfd_navigation import (
    CONFLICT_QUESTION_PREFIX,
    MAPPING_QUESTION_PREFIX,
    RESOLUTION_SOURCE_DFD,
    _compact,
    _refresh_edge_screens,
    _tokens,
    approved_version,
    auto_confirm_unambiguous_mappings,
    label_matches_trigger,
    map_version_screens,
    normalize_screen_name,
    normalize_screen_name_with_platform,
    reapply_approved_version,
    reextract_dfd_version_from_storage,
    strip_screen_code_prefix,
)
from app.services.knowledge import RESOLUTION_SOURCE_KB_RULE

SOURCE_FIGMA = "Figma"
SOURCE_DFD = RESOLUTION_SOURCE_DFD
SOURCE_REQUIREMENTS = "Approved Project Requirement"
SOURCE_KB_RULE = RESOLUTION_SOURCE_KB_RULE
SOURCE_PREVIOUS_QA = "Previous QA Resolution"
SOURCE_MANUAL = "Manual QA Approval"
RESOLUTION_SOURCES = (SOURCE_FIGMA, SOURCE_DFD, SOURCE_REQUIREMENTS, SOURCE_KB_RULE, SOURCE_PREVIOUS_QA, SOURCE_MANUAL)
AUTO_SOURCES = (SOURCE_FIGMA, SOURCE_DFD, SOURCE_REQUIREMENTS, SOURCE_KB_RULE, SOURCE_PREVIOUS_QA)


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


def question_hash(text: str | None) -> str:
    norm = re.sub(r"\s+", " ", (text or "").strip().lower())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]


def _was_reopened(row: QAClarification) -> bool:
    hist = _loads(row.history_json, [])
    return bool(hist) and isinstance(hist[-1], dict) and hist[-1].get("action") == "reopened"


def _approve(
    db: Session,
    row: QAClarification,
    *,
    answer: str,
    source: str,
    evidence: dict[str, Any],
    actor: str,
    to_screen_id: int | None = None,
) -> None:
    from app.services.kb_lifecycle import record_qa_answer_knowledge
    from app.services.qa_clarifications import _append_history

    if source == SOURCE_DFD:
        v = approved_version(db, row.project_id)
        if v is not None:
            evidence = {**evidence, "dfd_version_id": v.id, "dfd_version_no": v.version_no, "dfd_sha256": v.sha256}
    meta = _loads(row.answer_meta_json, {})
    meta.update({"resolution_source": source, "auto_resolved": True, "resolution_evidence": evidence})
    if to_screen_id is not None:
        meta["to_screen_id"] = int(to_screen_id)
    row.answer = answer
    row.answer_meta_json = _dumps(meta)
    row.status = "approved"
    row.approved_by = actor
    row.approved_at = _utcnow()
    _append_history(row, "auto_resolved", actor, f"{source}: {answer[:200]}")
    db.flush()
    record_qa_answer_knowledge(db, row, actor=actor)


def _dismiss(
    db: Session,
    row: QAClarification,
    *,
    answer: str,
    source: str,
    evidence: dict[str, Any],
    actor: str,
    classification: str,
) -> None:
    from app.services.qa_clarifications import _append_history

    meta = _loads(row.answer_meta_json, {})
    meta.update(
        {
            "resolution_source": source,
            "auto_resolved": True,
            "classification": classification,
            "resolution_evidence": {**evidence, "classification": classification},
        }
    )
    row.answer = answer
    row.answer_meta_json = _dumps(meta)
    row.status = "dismissed"
    row.approved_by = actor
    row.approved_at = _utcnow()
    _append_history(row, "auto_dismissed", actor, f"{source} ({classification}): {answer[:180]}")
    db.flush()


def _approved_dfd_edges(db: Session, project_id: int) -> list[DfdNavigationEdge]:
    v = approved_version(db, project_id)
    if v is None:
        return []
    return list(
        db.scalars(
            select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == v.id, DfdNavigationEdge.status == "approved")
        ).all()
    )


def _resolve_unresolved_nav(db: Session, row: QAClarification, screens: dict[int, Screen], dfd_edges: list[DfdNavigationEdge], actor: str) -> str | None:
    from app.services.nav_flows import clarify_nav_flow

    ev = _loads(row.evidence_json, {})
    flow_id = ev.get("flow_id")
    flow = db.get(NavFlow, int(flow_id)) if flow_id is not None else None
    if flow is None or flow.project_id != row.project_id:
        return None
    payload = _loads(flow.steps_json, {})
    clarified_key = payload.get("clarified_edge")
    if payload.get("resolution") == "clarified" and clarified_key:
        edge = db.scalar(select(NavFlow).where(NavFlow.project_id == row.project_id, NavFlow.flow_key == clarified_key))
        src_label = str(payload.get("resolution_source") or "")
        source = {RESOLUTION_SOURCE_DFD: SOURCE_DFD, RESOLUTION_SOURCE_KB_RULE: SOURCE_KB_RULE}.get(src_label)
        if edge is not None and edge.to_screen_id in screens and source:
            ep = _loads(edge.steps_json, {})
            ev_out = {"nav_flow_id": edge.id, "flow_key": edge.flow_key}
            if ep.get("dfd_edge_id") is not None:
                ev_out.update({"dfd_edge_id": ep.get("dfd_edge_id"), "dfd_label": ep.get("dfd_label")})
            _approve(db, row, answer=screens[edge.to_screen_id].name or str(edge.to_screen_id), source=source,
                     evidence=ev_out, actor=actor, to_screen_id=edge.to_screen_id)
            return source
        return None
    if flow.from_screen_id is None:
        ev_action = str(ev.get("action_label") or "").strip().lower()
        has_ctx = bool(
            ev.get("source_screen")
            or ev.get("destination_screen")
            or (ev.get("candidate_screens") or [])
            or (ev_action and ev_action != "this user action")
            or ev.get("connector_name")
            or ev.get("locator_id")
        )
        if flow.to_screen_id is None and (not has_ctx or "this user action" in (row.question or "").lower()):
            _dismiss(
                db,
                row,
                reason="Invalid generic clarification: lacks identifiable source, destination, action, or connector context; unresolved navigation record retained.",
                actor=actor,
                evidence={"flow_id": flow.id, "flow_key": flow.flow_key, "classification": "invalid_generic_clarification"},
            )
            return "Automatic Audit"
        return None
    trig = payload.get("trigger") if isinstance(payload.get("trigger"), dict) else {}
    toks = _tokens(trig.get("locatorId")) | _tokens(trig.get("label")) | _tokens(trig.get("name")) | _tokens(ev.get("locator_id"))
    is_gesture = str(trig.get("type") or "").upper() in ("ON_DRAG", "SWIPE", "ON_SWIPE") or "swipe" in toks
    cands = []
    for e in dfd_edges:
        if e.source_screen_id != flow.from_screen_id or e.target_screen_id is None or e.is_start:
            continue
        if is_gesture:
            want_dir = (trig.get("direction") or "").lower()
            if e.action in ("swipe", "swipe_or_tap") and e.direction and (not want_dir or want_dir == e.direction):
                if want_dir or ({e.direction} & toks):
                    cands.append(e)
        elif label_matches_trigger(e.label, {**trig, "locatorId": trig.get("locatorId") or ev.get("locator_id")}):
            cands.append(e)
    targets = {e.target_screen_id for e in cands}
    if len(targets) != 1:
        return None
    e = cands[0]
    dst = e.target_screen_id
    extra = {"dfd_edge_id": e.id, "dfd_label": e.label, "dfd_confirmed": True}
    if is_gesture and e.direction:
        extra["swipe_direction"] = e.direction
    edge = clarify_nav_flow(
        db, row.project_id, flow.id, to_screen_id=dst, from_screen_id=flow.from_screen_id,
        trigger_locator=trig.get("locatorId"), user=actor, allow_same_screen=dst == flow.from_screen_id,
        evidence="approved_dfd", resolution_source=RESOLUTION_SOURCE_DFD, extra_steps=extra,
    )
    _approve(db, row, answer=screens[dst].name or str(dst), source=SOURCE_DFD,
             evidence={"dfd_edge_id": e.id, "dfd_label": e.label, "nav_flow_id": edge.id}, actor=actor, to_screen_id=dst)
    return SOURCE_DFD


def _resolve_launch(db: Session, row: QAClarification, screens: dict[int, Screen], dfd_edges: list[DfdNavigationEdge], actor: str) -> str | None:
    for f in db.scalars(select(NavFlow).where(NavFlow.project_id == row.project_id)).all():
        p = _loads(f.steps_json, {})
        if p.get("kind") == "flow_starting_point" and f.from_screen_id in screens:
            _approve(db, row, answer=screens[f.from_screen_id].name or "", source=SOURCE_FIGMA,
                     evidence={"nav_flow_id": f.id, "kind": "flow_starting_point"}, actor=actor, to_screen_id=f.from_screen_id)
            return SOURCE_FIGMA
    starts = {e.target_screen_id for e in dfd_edges if e.is_start and e.target_screen_id in screens}
    if len(starts) == 1:
        sid = starts.pop()
        _approve(db, row, answer=screens[sid].name or str(sid), source=SOURCE_DFD,
                 evidence={"dfd_start_edges": [e.id for e in dfd_edges if e.is_start]}, actor=actor, to_screen_id=sid)
        return SOURCE_DFD
    if dfd_edges:
        sources = {e.source_screen_id for e in dfd_edges if e.source_screen_id in screens and not e.is_start}
        targets = {e.target_screen_id for e in dfd_edges if e.target_screen_id in screens and e.source_screen_id != e.target_screen_id}
        roots = sources - targets
        if len(roots) == 1:
            sid = roots.pop()
            _approve(
                db,
                row,
                answer=screens[sid].name or str(sid),
                source=SOURCE_DFD,
                evidence={"dfd_root_screen_id": sid, "reason": "Unique root screen in documented DFD"},
                actor=actor,
                to_screen_id=sid,
            )
            return SOURCE_DFD
    return None


_ADVANCE_BUTTON_RE = re.compile(r"\b(next|get started)\b", re.IGNORECASE)
_DURATION_RE = re.compile(r"\b(?:after|for|in)\s+(\d+(?:\.\d+)?)\s*(ms|milliseconds?|s|secs?|seconds?)\b", re.IGNORECASE)


def _figma_forward_edges(db: Session, project_id: int, sid: int | None) -> list[tuple[NavFlow, dict[str, Any]]]:
    out = []
    for f in db.scalars(select(NavFlow).where(NavFlow.project_id == project_id, NavFlow.from_screen_id == sid)).all():
        p = _loads(f.steps_json, {})
        if p.get("superseded_by") or p.get("evidence") != "figma_reaction" or f.to_screen_id in (None, sid):
            continue
        out.append((f, p.get("trigger") if isinstance(p.get("trigger"), dict) else {}))
    return out


def _resolve_onboarding(db: Session, row: QAClarification, dfd_edges: list[DfdNavigationEdge], actor: str) -> str | None:
    """Figma prototype first (ON_DRAG_LEFT / Next or Get Started tap), then the approved DFD."""
    sid = row.screen_id
    figma = _figma_forward_edges(db, row.project_id, sid)
    f_swipe = [f for f, t in figma if str(t.get("type") or "").upper() in ("ON_DRAG_LEFT", "SWIPE_LEFT")
               or (str(t.get("type") or "").upper() in ("ON_DRAG", "SWIPE") and str(t.get("direction") or "").lower() == "left")]
    f_tap = [f for f, t in figma if str(t.get("type") or "").upper() == "ON_CLICK" and _ADVANCE_BUTTON_RE.search(str(t.get("name") or t.get("label") or ""))]
    forward = [e for e in dfd_edges if e.source_screen_id == sid and e.target_screen_id not in (None, sid)
               and e.edge_type not in ("alternative", "error") and not e.is_start]
    d_swipe = [e for e in forward if e.action in ("swipe", "swipe_or_tap") and e.direction == "left"]
    d_tap = [e for e in forward if e.action in ("tap", "swipe_or_tap") and _ADVANCE_BUTTON_RE.search(e.label or "")]
    if f_swipe or f_tap:
        swipe_left, tap, source = bool(f_swipe), bool(f_tap), SOURCE_FIGMA
    elif d_swipe or d_tap:
        swipe_left, tap, source = bool(d_swipe), bool(d_tap), SOURCE_DFD
    else:
        return None
    answer = "both_swipe_left_and_tap" if swipe_left and tap else ("swipe_left" if swipe_left else "button_tap")
    evidence: dict[str, Any] = {"dfd_edge_ids": [e.id for e in d_swipe + d_tap]}
    if source == SOURCE_FIGMA:
        trig = {f.id: t for f, t in figma}
        evidence["nav_flow_ids"] = [f.id for f in f_swipe + f_tap]
        evidence["figma_triggers"] = [{"nav_flow_id": f.id, "type": trig[f.id].get("type"), "name": trig[f.id].get("name"),
                                       "to_screen_id": f.to_screen_id} for f in f_swipe + f_tap]
    _approve(db, row, answer=answer, source=source, evidence=evidence, actor=actor)
    return source


def _duration_seconds(text: str | None) -> float | None:
    m = _DURATION_RE.search(text or "")
    if not m:
        return None
    val = float(m.group(1))
    return val / 1000.0 if m.group(2).lower().startswith("m") else val


def _resolve_splash(db: Session, row: QAClarification, screens: dict[int, Screen], dfd_edges: list[DfdNavigationEdge], actor: str) -> str | None:
    """Splash timing + next screen: only when BOTH are explicit for exactly this screen and all sources agree."""
    sid = row.screen_id
    figma = [(f, t) for f, t in _figma_forward_edges(db, row.project_id, sid) if str(t.get("type") or "").upper() == "AFTER_TIMEOUT"]
    dfd = [e for e in dfd_edges if e.source_screen_id == sid and e.target_screen_id not in (None, sid) and e.action == "auto" and not e.is_start]
    targets = {f.to_screen_id for f, _ in figma} | {e.target_screen_id for e in dfd}
    if len(targets) != 1:
        return None
    dst = next(iter(targets))
    durations = {round(float(t["timeout"]) / 1000.0, 3) for _, t in figma if isinstance(t.get("timeout"), (int, float))}
    durations |= {d for d in (_duration_seconds(e.label) for e in dfd) if d is not None}
    if len(durations) != 1:
        # Honest partial evidence: never fabricate splash duration when Figma/DFD only name the next screen.
        if dst in screens:
            ev = _loads(row.evidence_json, {})
            ev.update(
                {
                    "known_destination_screen_id": dst,
                    "known_destination_screen": screens[dst].name,
                    "known_destination_source": SOURCE_FIGMA if figma else SOURCE_DFD,
                    "missing_detail": "Exact splash display duration (in seconds) is not documented in Figma or DFD.",
                }
            )
            row.evidence_json = _dumps(ev)
        return None
    secs = durations.pop()
    source = SOURCE_FIGMA if figma and any(isinstance(t.get("timeout"), (int, float)) for _, t in figma) else SOURCE_DFD
    _approve(db, row, answer=f"Visible for {secs:g} s, then automatically shows '{screens[dst].name}'.", source=source,
             evidence={"nav_flow_ids": [f.id for f, _ in figma], "dfd_edge_ids": [e.id for e in dfd], "duration_seconds": secs},
             actor=actor, to_screen_id=dst)
    return source


def _resolve_conflict(db: Session, row: QAClarification, screens: dict[int, Screen], actor: str) -> str | None:
    """A Figma ↔ DFD conflict whose DFD edge now matches Figma (e.g. corrected endpoint node id) is no conflict."""
    ev = _loads(row.evidence_json, {})
    dfd = ev.get("dfd") if isinstance(ev.get("dfd"), dict) else {}
    fig = ev.get("figma") if isinstance(ev.get("figma"), dict) else {}
    edge = db.get(DfdNavigationEdge, int(dfd["edge_id"])) if dfd.get("edge_id") is not None else None
    if edge is None or edge.project_id != row.project_id or edge.comparison != "match":
        return None
    detail = _loads(edge.comparison_json, {})
    dst = fig.get("destination_screen_id")
    if dst not in screens or edge.target_screen_id != dst or fig.get("flow_id") not in (detail.get("figma_flow_ids") or []):
        return None
    _approve(db, row, answer=screens[dst].name or str(dst), source=SOURCE_FIGMA,
             evidence={"nav_flow_id": fig.get("flow_id"), "dfd_edge_id": edge.id, "dfd_comparison": "match",
                       "node_id_corrections": detail.get("node_id_corrections") or [],
                       "note": "The approved DFD edge resolves to the same Figma destination; the conflict no longer exists."},
             actor=actor, to_screen_id=dst)
    return SOURCE_FIGMA


def _raw_title_key(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _match_screen_by_normalized_name(
    raw_name: str,
    norm: str,
    screens: dict[int, Screen],
    aliases: dict[str, str] | None = None,
) -> Screen | None:
    """Deterministically match a DFD screen title/code to a unique Figma Screen without forcing ambiguous ties."""
    if aliases:
        alias_target = aliases.get(raw_name) or aliases.get(raw_name.strip())
        if alias_target:
            al_code = alias_target.strip().lower()
            alias_code_hits = [s for s in screens.values() if (s.screen_code or "").lower() == al_code]
            if len(alias_code_hits) == 1:
                return alias_code_hits[0]
    raw_code = (raw_name or "").strip().lower()
    if raw_code:
        code_hits = [s for s in screens.values() if (s.screen_code or "").lower() == raw_code]
        if len(code_hits) == 1:
            return code_hits[0]
    exact_raw = _raw_title_key(strip_screen_code_prefix(raw_name))
    if exact_raw:
        raw_hits = [
            s
            for s in screens.values()
            if _raw_title_key(strip_screen_code_prefix(s.name)) == exact_raw or _raw_title_key(s.name) == exact_raw
        ]
        if len(raw_hits) == 1:
            return raw_hits[0]
    want_plat = _compact(normalize_screen_name_with_platform(strip_screen_code_prefix(raw_name)))
    if want_plat and any(tag in (raw_name or "").lower() for tag in ("(ios)", "(android)", "(web)")):
        plat_hits = [
            s
            for s in screens.values()
            if _compact(normalize_screen_name_with_platform(strip_screen_code_prefix(s.name))) == want_plat
            or _compact(normalize_screen_name_with_platform(s.name)) == want_plat
        ]
        if len(plat_hits) == 1:
            return plat_hits[0]
    want_title = _compact(normalize_screen_name(strip_screen_code_prefix(raw_name))) or _compact(norm)
    if not want_title:
        return None
    title_hits = [
        s
        for s in screens.values()
        if _compact(normalize_screen_name(strip_screen_code_prefix(s.name))) == want_title
        or _compact(normalize_screen_name(s.name)) == want_title
    ]
    return title_hits[0] if len(title_hits) == 1 else None


_NON_SCREEN_MAPPING_RE = re.compile(
    r"(?:unresolved[\s_-]*(?:source|destination)|gaps?\s*(?:&|and)?\s*questions?|qa[\s_-]*clarifications?|"
    r"not\s*designed|end\s*state\s*/?\s*exit|\blegend\b)",
    re.IGNORECASE,
)
_SYSTEM_KEYBOARD_RE = re.compile(
    r"\b(?:system[\s_-]*keyboard|ios[\s_-]*keyboard|android[\s_-]*keyboard|keyboard[\s_-]*(?:key|return|shift|backspace|spacebar|done|next|emoji|dictation))\b",
    re.IGNORECASE,
)


def _dismiss(
    db: Session,  # noqa: ARG001
    row: QAClarification,
    *,
    reason: str,
    actor: str,
    evidence: dict[str, Any] | None = None,
) -> None:
    now = _utcnow()
    meta = _loads(row.answer_meta_json, {})
    meta.update(
        {
            "resolution_source": "Automatic Audit",
            "auto_dismissed": True,
            "dismiss_reason": reason,
            "resolution_evidence": evidence or {},
        }
    )
    row.answer = reason
    row.answer_meta_json = _dumps(meta)
    row.status = "dismissed"
    row.approved_by = actor
    row.approved_at = now
    hist = _loads(row.history_json, [])
    hist.append({"at": now.isoformat(), "action": "auto_dismissed", "actor": actor, "detail": reason[:200]})
    row.history_json = _dumps(hist)


def _resolve_mapping(db: Session, row: QAClarification, screens: dict[int, Screen], actor: str) -> str | None:
    from app.services.dfd_navigation import (
        _screen_code_token,
        evaluate_ai_recommendation_for_mapping,
        extract_screen_code_universal,
        has_ocr_noise,
        strip_ocr_noise_from_screen_label,
    )

    norm = row.question_key[len(MAPPING_QUESTION_PREFIX):]
    ev = _loads(row.evidence_json, {})
    dfd_name = str(ev.get("dfd_screen_name") or norm)
    clean_name = strip_ocr_noise_from_screen_label(dfd_name)
    code_tok = extract_screen_code_universal(dfd_name) or extract_screen_code_universal(clean_name)
    ocr_noisy = has_ocr_noise(dfd_name)
    m = db.scalar(
        select(DfdScreenMapping)
        .where(
            DfdScreenMapping.project_id == row.project_id,
            DfdScreenMapping.normalized_name == norm,
            DfdScreenMapping.status.in_(("confirmed", "pseudo")),
            DfdScreenMapping.confirmed_by.is_not(None),
        )
        .order_by(DfdScreenMapping.id.desc())
    )
    if m is None:
        m = db.scalar(
            select(DfdScreenMapping)
            .where(
                DfdScreenMapping.project_id == row.project_id,
                DfdScreenMapping.normalized_name == norm,
            )
            .order_by(DfdScreenMapping.id.desc())
        )
    if _NON_SCREEN_MAPPING_RE.search(dfd_name) or _NON_SCREEN_MAPPING_RE.search(norm) or _NON_SCREEN_MAPPING_RE.search(row.question or ""):
        if m is not None and m.status != "pseudo":
            m.status = "pseudo"
            m.is_pseudo = True
            m.screen_id = None
            m.match_rule = "non_screen_dfd_marker"
            m.confirmed_by = actor
            m.confirmed_at = _utcnow()
            db.flush()
        reason = (
            "Extraction defect (UNRESOLVED_SOURCE/UNRESOLVED_DESTINATION) — not an actual screen."
            if "unresolved" in dfd_name.lower() or "unresolved" in norm.lower()
            else (
                "Undesigned/exit state — not an application screen."
                if "not designed" in dfd_name.lower() or "not designed" in norm.lower()
                else "Documentation/clarification node — not an application screen."
            )
        )
        _dismiss(db, row, reason=reason, actor=actor, evidence={"dfd_screen_name": dfd_name, "dfd_mapping_id": m.id if m else None})
        return "Automatic Audit"

    # Evaluate existing AI Recommendation before falling back to manual QA
    ai_eval = evaluate_ai_recommendation_for_mapping(
        db,
        row.project_id,
        clarification_id=row.id,
        dfd_screen_name=clean_name or dfd_name,
        screens=screens,
    )
    if ai_eval.get("recommendation_status") == "Auto-Resolved" and ai_eval.get("suggested_screen_id") in screens:
        sc = screens[int(ai_eval["suggested_screen_id"])]
        if m is not None and m.status != "confirmed":
            m.screen_id = sc.id
            m.figma_node_id = sc.figma_node_id
            m.status = "confirmed"
            m.confirmed_by = actor
            m.confirmed_at = _utcnow()
            m.match_rule = "ai_recommendation_high_confidence"
            db.flush()
        _approve(
            db,
            row,
            answer=sc.name or str(sc.id),
            source="Evidence-Backed AI Recommendation",
            evidence={
                "dfd_mapping_id": m.id if m else None,
                "screen_code": code_tok,
                "clean_screen_name": clean_name,
                "ocr_noise_detected": ocr_noisy,
                "recommendation_status": "Auto-Resolved",
                "ai_suggestion_id": ai_eval.get("suggestion_id"),
                "confidence": ai_eval.get("confidence"),
                "reasoning": ai_eval.get("reasoning"),
            },
            actor=actor,
            to_screen_id=sc.id,
        )
        return "Evidence-Backed AI Recommendation"

    # Try exact screen_code or clean normalized name match against ACTIVE Screen rows
    code_hits = [
        s for s in screens.values()
        if code_tok and (_screen_code_token(s.screen_code) == code_tok or _screen_code_token(s.name) == code_tok)
    ]
    if m is None and code_tok and not code_hits:
        # Orphaned DFD mapping question (no DfdScreenMapping row exists) — check if it only matches removed/out-of-scope Figma screens
        removed_match = db.scalar(
            select(Screen.id)
            .where(Screen.project_id == row.project_id, Screen.removed_at.is_not(None))
            .where(
                (Screen.screen_code == code_tok)
                | (Screen.screen_code.like(f"{code_tok}__%"))
                | (Screen.name.like(f"{code_tok}%"))
            )
            .execution_options(include_removed_screens=True)
            .limit(1)
        )
        if removed_match is not None:
            cls = "out_of_scope_removed_figma_screen_ocr" if ocr_noisy else "out_of_scope_removed_figma_screen"
            reason = (
                f"Orphaned screen-mapping question for '{clean_name}' ({code_tok}): "
                "no active Figma screen matches (only soft-removed/out-of-scope screen exists)."
                + (" Contains OCR noise." if ocr_noisy else "")
            )
            _dismiss(
                db,
                row,
                reason=reason,
                actor=actor,
                evidence={
                    "dfd_screen_name": dfd_name,
                    "clean_screen_name": clean_name,
                    "screen_code": code_tok,
                    "classification": cls,
                    "ocr_noise_detected": ocr_noisy,
                    "recommendation_status": ai_eval.get("recommendation_status"),
                    "removed_screen_id": removed_match,
                },
            )
            return "Automatic Audit"

    if m is not None and m.status != "confirmed":
        from app.services.dfd_navigation import strip_screen_code_prefix

        norm_title = normalize_screen_name(strip_screen_code_prefix(clean_name or dfd_name))
        name_hits = [
            s for s in screens.values()
            if normalize_screen_name(s.name) == normalize_screen_name(clean_name or dfd_name)
            or (norm_title and normalize_screen_name(strip_screen_code_prefix(s.name)) == norm_title)
        ]
        matched = code_hits[0] if len(code_hits) == 1 else (name_hits[0] if len(name_hits) == 1 else None)
        if matched is not None:
            m.screen_id = matched.id
            m.figma_node_id = matched.figma_node_id
            m.status = "confirmed"
            m.confirmed_by = actor
            m.confirmed_at = _utcnow()
            m.match_rule = "exact_screen_code_auto_resolved" if len(code_hits) == 1 else "exact_normalized_name_auto_resolved"
            db.flush()
    elif m is None and len(code_hits) == 1:
        sc = code_hits[0]
        _approve(
            db,
            row,
            answer=sc.name or str(sc.id),
            source=SOURCE_DFD,
            evidence={
                "screen_code": code_tok,
                "clean_screen_name": clean_name,
                "ocr_noise_detected": ocr_noisy,
                "match_rule": "exact_screen_code_auto_resolved",
                "classification": "ocr_cleaned_code_match",
                "recommendation_status": ai_eval.get("recommendation_status") or "Evidence Matched",
            },
            actor=actor,
            to_screen_id=sc.id,
        )
        return SOURCE_DFD
    if m is not None and m.status == "suggested" and m.screen_id in screens and (m.match_rule or "").startswith("exact_"):
        m.status = "confirmed"
        m.confirmed_by = actor
        m.confirmed_at = _utcnow()
        if m.match_rule and not m.match_rule.endswith("_auto_resolved"):
            m.match_rule = f"{m.match_rule}_auto_resolved"
        db.flush()
    if m is not None:
        if m.status == "pseudo" and m.confirmed_by:
            rule = m.match_rule or "pseudo_node"
            _approve(
                db,
                row,
                answer=f"Not a Figma screen ({rule}) — preserved as DFD routing/external reference",
                source=SOURCE_DFD,
                evidence={"dfd_mapping_id": m.id, "match_rule": rule, "classification": "obsolete_pseudo_or_external", "confidence": "high"},
                actor=actor,
                to_screen_id=None,
            )
            return SOURCE_DFD
        if m.status == "confirmed" and m.confirmed_by and m.screen_id in screens:
            rule = m.match_rule or ""
            if rule.startswith("exact_figma_node_id"):
                src = SOURCE_FIGMA
            elif rule == "qa_confirmed":
                src = SOURCE_PREVIOUS_QA
            else:
                src = SOURCE_DFD
            sc = screens[m.screen_id]
            _approve(
                db,
                row,
                answer=sc.name or str(m.screen_id),
                source=src,
                evidence={
                    "dfd_mapping_id": m.id,
                    "match_rule": rule,
                    "screen_code": sc.screen_code,
                    "figma_node_id": sc.figma_node_id,
                    "confidence": "high",
                },
                actor=actor,
                to_screen_id=m.screen_id,
            )
            return src
        return None
    # Reconcile obsolete duplicate display-name mapping questions removed after DFD code+name deduplication
    qev = _loads(row.evidence_json, {})
    raw_dfd_name = str(qev.get("dfd_screen_name") or norm)
    aliases: dict[str, str] = {}
    av = approved_version(db, row.project_id)
    if av is not None and av.extraction_json:
        av_ext = _loads(av.extraction_json, {})
        if isinstance(av_ext.get("screen_aliases"), dict):
            aliases = av_ext["screen_aliases"]
    matched_screen = _match_screen_by_normalized_name(raw_dfd_name, norm, screens, aliases=aliases)
    if matched_screen is not None:
        _approve(
            db,
            row,
            answer=f"{matched_screen.name} ({matched_screen.screen_code})",
            source=SOURCE_DFD,
            evidence={
                "reconciled_screen_id": matched_screen.id,
                "screen_code": matched_screen.screen_code,
                "figma_node_id": matched_screen.figma_node_id,
                "dfd_screen_name": raw_dfd_name,
                "classification": "duplicate_alias_reconciled",
                "confidence": "high",
            },
            actor=actor,
            to_screen_id=matched_screen.id,
        )
        return SOURCE_DFD
    return None


def _resolve_edge_action(db: Session, row: QAClarification, ctx: dict[str, Any], actor: str) -> str | None:
    from app.services.navigation_completeness import EDGE_ACTION_QUESTION_PREFIX, _edge_action

    key = row.question_key or ""
    try:
        flow_id = int(key[len(EDGE_ACTION_QUESTION_PREFIX):])
    except ValueError:
        return None
    edge = next((e for adj in ctx["adj"].values() for e in adj if e.get("id") == flow_id), None)
    if edge is None:
        flow = db.get(NavFlow, flow_id)
        payload = _loads(flow.steps_json, {}) if flow else {}
        if flow is None or flow.project_id != row.project_id or payload.get("superseded_by"):
            _dismiss(
                db,
                row,
                answer="Navigation edge was superseded or removed after DFD/Figma reconciliation.",
                source=SOURCE_DFD,
                evidence={"flow_id": flow_id},
                actor=actor,
                classification="obsolete_edge",
            )
            return SOURCE_DFD
        edge = {
            "id": flow.id,
            "flow_key": flow.flow_key,
            "from_screen_id": flow.from_screen_id,
            "to_screen_id": flow.to_screen_id,
            "evidence": payload.get("evidence"),
            "trigger_locator": (payload.get("trigger") or {}).get("locatorId") if isinstance(payload.get("trigger"), dict) else None,
            "payload": payload,
        }
    act = _edge_action(ctx, edge)
    if not act:
        return None
    src_label = SOURCE_DFD if edge.get("evidence") == "approved_dfd" else SOURCE_FIGMA
    kind = act.get("kind")
    detail = act.get("locator_key") or act.get("trigger_name") or act.get("direction") or "auto transition"
    _approve(
        db,
        row,
        answer=f"Navigation action resolved ({kind}: {detail}).",
        source=src_label,
        evidence={"flow_id": flow_id, "resolved_action": act, "edge_evidence": edge.get("evidence"), "confidence": "high"},
        actor=actor,
        to_screen_id=edge.get("to_screen_id"),
    )
    return src_label


def _resolve_unreachable(
    db: Session,
    row: QAClarification,
    ctx: dict[str, Any],
    screens: dict[int, Screen],
    actor: str,
) -> str | None:
    from app.services.navigation_completeness import UNREACHABLE_QUESTION_PREFIX, resolve_launch_path

    key = row.question_key or ""
    raw_id = key[len(UNREACHABLE_QUESTION_PREFIX):]
    sid = int(raw_id) if raw_id.isdigit() else row.screen_id
    if sid is None or sid not in screens:
        _dismiss(
            db,
            row,
            answer="Screen is no longer active in this project.",
            source=SOURCE_FIGMA,
            evidence={"screen_id": sid},
            actor=actor,
            classification="obsolete_screen",
        )
        return SOURCE_FIGMA
    path = resolve_launch_path(ctx, sid)
    if path is None:
        return None
    entry_id = ctx["entry"]["screen_id"]
    path_sids = ([entry_id] if entry_id is not None else []) + [e["to_screen_id"] for e in path]
    path_codes = [screens[s].screen_code for s in path_sids if s in screens]
    chain = " -> ".join(path_codes) if path_codes else (screens[sid].name or str(sid))
    all_figma = bool(path) and all(e.get("evidence") != "approved_dfd" for e in path)
    src_label = SOURCE_FIGMA if all_figma else SOURCE_DFD
    _approve(
        db,
        row,
        answer=f"Reachable from launch screen via confirmed path ({len(path)} step(s)): {chain}",
        source=src_label,
        evidence={
            "screen_id": sid,
            "path_length": len(path),
            "path_screen_ids": path_sids,
            "path_codes": path_codes,
            "edge_ids": [e.get("id") for e in path],
            "confidence": "high",
        },
        actor=actor,
        to_screen_id=sid,
    )
    return src_label


def _resolve_missing_locator_screen(
    db: Session,
    row: QAClarification,
    missing_by_screen: dict[int, list[dict[str, Any]]],
    screens: dict[int, Screen],
    actor: str,
) -> str | None:
    from app.models import Element

    key = row.question_key or ""
    raw_id = key[len("locator:missing_screen:"):]
    sid = int(raw_id) if raw_id.isdigit() else row.screen_id
    if sid is None or sid not in screens:
        _dismiss(
            db,
            row,
            answer="Screen is no longer active in this project.",
            source=SOURCE_FIGMA,
            evidence={"screen_id": sid},
            actor=actor,
            classification="obsolete_screen",
        )
        return SOURCE_FIGMA
    remaining = missing_by_screen.get(sid) or []
    if remaining:
        return None
    elem_count = db.query(Element).filter(Element.project_id == row.project_id, Element.screen_id == sid).count()
    if elem_count == 0:
        return None
    _dismiss(
        db,
        row,
        answer="Resolved: remaining elements on this screen are OS/non-mandatory controls (0 missing app Automation IDs).",
        source=SOURCE_FIGMA,
        evidence={"screen_id": sid, "mandatory_missing_count": 0, "screen_element_count": elem_count},
        actor=actor,
        classification="obsolete_os_element",
    )
    return SOURCE_FIGMA


def _answer_matches_screen(db: Session, project_id: int, answer: str, screen_id: Any) -> bool:
    """A recorded screen answer still applies only if that screen id still is the answered screen
    (ids can be reused after a project data reset)."""
    try:
        screen = db.get(Screen, int(screen_id))
    except (TypeError, ValueError):
        return False
    if screen is None or screen.project_id != project_id:
        return False
    low = answer.strip().lower()
    return low in {(screen.name or "").lower(), (screen.screen_code or "").lower(), str(screen.id)}


def _knowledge_answer(db: Session, row: QAClarification) -> tuple[KnowledgeRecord, str] | None:
    """Approved project requirement or previous QA answer that applies to exactly this question."""
    qh = question_hash(row.question)
    recs = db.scalars(
        select(KnowledgeRecord).where(
            or_(KnowledgeRecord.project_id == row.project_id, KnowledgeRecord.project_id.is_(None)),
            KnowledgeRecord.kb_category.in_(("project_requirements", "qa_answers")),
            KnowledgeRecord.approval_status.in_(("approved", "verified")),
        )
    ).all()
    hits: list[tuple[KnowledgeRecord, str]] = []
    for r in recs:
        if (r.revalidation_status or "current") != "current":
            continue
        app = _loads(r.applicability_json, {})
        same_key = app.get("question_key") == row.question_key and app.get("question_hash") == qh
        if r.project_id is None:
            # Global records never carry project-specific screen answers into other projects.
            if app.get("to_screen_id") is not None or app.get("question_hash") != qh:
                continue
        elif not same_key:
            continue
        ans = _loads(r.evidence_json, {}).get("answer")
        if ans and app.get("to_screen_id") is not None and not _answer_matches_screen(db, row.project_id, str(ans), app["to_screen_id"]):
            continue
        if ans:
            hits.append((r, str(ans)))
    answers = {a for _, a in hits}
    if len(answers) != 1:
        return None
    req = [h for h in hits if h[0].kb_category == "project_requirements"]
    return (req or hits)[0]


def auto_resolve_clarifications(db: Session, project_id: int, *, actor: str = "system:auto-resolver") -> dict[str, Any]:
    from app.services.locator_failure_recovery import auto_resolve_technical_clarifications
    from app.services.locator_management import discover_missing_locators
    from app.services.nav_error_kb_rule import apply_kb_error_navigation_rule
    from app.services.navigation_completeness import (
        EDGE_ACTION_QUESTION_PREFIX,
        LAUNCH_SCREEN_QUESTION_KEY,
        UNREACHABLE_QUESTION_PREFIX,
        build_nav_path_context,
    )

    screens = {
        s.id: s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
        if s.removed_at is None
    }
    dfd_edges = _approved_dfd_edges(db, project_id)
    missing_res = discover_missing_locators(db, project_id, platform="android")
    missing_by_screen: dict[int, list[dict[str, Any]]] = {}
    for m in missing_res.get("missing_elements") or []:
        if m.get("screen_id") is not None:
            missing_by_screen.setdefault(int(m["screen_id"]), []).append(m)

    by_source: dict[str, int] = {}
    resolved_ids: list[int] = []
    dismissed_ids: list[int] = []
    rows = list(
        db.scalars(
            select(QAClarification)
            .where(QAClarification.project_id == project_id, QAClarification.status.in_(("open", "answered")))
            .order_by(QAClarification.id)
        ).all()
    )
    # Phase 1: resolve direct graph-modifying items first (nav:unresolved, launch, mapping, onboarding, splash, conflict, missing_screen)
    phase2_rows: list[QAClarification] = []
    for row in rows:
        if _was_reopened(row):
            continue
        source: str | None = None
        key = row.question_key or ""
        if key.startswith("nav:unresolved:"):
            source = _resolve_unresolved_nav(db, row, screens, dfd_edges, actor)
        elif key == LAUNCH_SCREEN_QUESTION_KEY:
            source = _resolve_launch(db, row, screens, dfd_edges, actor)
        elif key.startswith("behavior:onboarding:"):
            source = _resolve_onboarding(db, row, dfd_edges, actor)
        elif key.startswith("behavior:splash:"):
            source = _resolve_splash(db, row, screens, dfd_edges, actor)
        elif key.startswith(CONFLICT_QUESTION_PREFIX):
            source = _resolve_conflict(db, row, screens, actor)
        elif key.startswith(MAPPING_QUESTION_PREFIX):
            source = _resolve_mapping(db, row, screens, actor)
        elif key.startswith("locator:missing_screen:"):
            source = _resolve_missing_locator_screen(db, row, missing_by_screen, screens, actor)
        elif key.startswith("locator:") and _SYSTEM_KEYBOARD_RE.search(f"{row.question or ''} {row.evidence_json or ''}"):
            _dismiss(
                db,
                row,
                reason="System keyboard control — excluded from mandatory application automation ID requirements.",
                actor=actor,
                evidence={"question_key": key},
            )
            source = "Automatic Audit"
        elif key.startswith(EDGE_ACTION_QUESTION_PREFIX) or key.startswith(UNREACHABLE_QUESTION_PREFIX):
            phase2_rows.append(row)
            continue
        if source is None and row.status != "approved":
            hit = _knowledge_answer(db, row)
            if hit is not None:
                rec, ans = hit
                src = SOURCE_REQUIREMENTS if rec.kb_category == "project_requirements" else SOURCE_PREVIOUS_QA
                if key.startswith("nav:unresolved:") or key == LAUNCH_SCREEN_QUESTION_KEY:
                    from app.services.qa_clarifications import answer_clarification

                    meta = {"resolution_source": src, "auto_resolved": True, "knowledge_record_id": rec.id}
                    to_sid = _loads(rec.applicability_json, {}).get("to_screen_id")
                    if to_sid is not None:
                        meta["to_screen_id"] = to_sid
                    out = answer_clarification(db, project_id, row.id, answer=ans, answer_meta=meta, approve=True, actor=actor)
                    source = src if out.get("status") == "approved" else None
                else:
                    _approve(db, row, answer=ans, source=src, evidence={"knowledge_record_id": rec.id}, actor=actor)
                    source = src
        if source:
            by_source[source] = by_source.get(source, 0) + 1
            if row.status == "dismissed":
                dismissed_ids.append(row.id)
            else:
                resolved_ids.append(row.id)

    db.flush()
    # Phase 2: build navigation completeness context AFTER Phase 1 edge/launch resolutions
    nav_ctx = build_nav_path_context(db, project_id)
    for row in phase2_rows:
        source = None
        key = row.question_key or ""
        if key.startswith(EDGE_ACTION_QUESTION_PREFIX):
            source = _resolve_edge_action(db, row, nav_ctx, actor)
        elif key.startswith(UNREACHABLE_QUESTION_PREFIX):
            source = _resolve_unreachable(db, row, nav_ctx, screens, actor)
        if source is None and row.status != "approved":
            hit = _knowledge_answer(db, row)
            if hit is not None:
                rec, ans = hit
                src = SOURCE_REQUIREMENTS if rec.kb_category == "project_requirements" else SOURCE_PREVIOUS_QA
                _approve(db, row, answer=ans, source=src, evidence={"knowledge_record_id": rec.id}, actor=actor)
                source = src
        if source:
            by_source[source] = by_source.get(source, 0) + 1
            if row.status == "dismissed":
                dismissed_ids.append(row.id)
            else:
                resolved_ids.append(row.id)

    # Revalidate approved unreachable-screen clarifications flagged for revalidation when active path is confirmed.
    from app.services.navigation_completeness import resolve_launch_path as _resolve_launch_path

    for approved_row in db.scalars(
        select(QAClarification).where(
            QAClarification.project_id == project_id,
            QAClarification.status == "approved",
            QAClarification.question_key.like(f"{UNREACHABLE_QUESTION_PREFIX}%"),
        )
    ).all():
        meta = _loads(approved_row.answer_meta_json, {})
        if not meta.get("revalidation_required"):
            continue
        raw_id = (approved_row.question_key or "")[len(UNREACHABLE_QUESTION_PREFIX):]
        sid = int(raw_id) if raw_id.isdigit() else approved_row.screen_id
        if sid is None or sid not in screens:
            continue
        path = _resolve_launch_path(nav_ctx, sid)
        if path is None:
            continue
        entry_id = nav_ctx["entry"]["screen_id"]
        path_sids = ([entry_id] if entry_id is not None else []) + [e["to_screen_id"] for e in path]
        path_codes = [screens[s].screen_code for s in path_sids if s in screens]
        meta.pop("revalidation_required", None)
        meta.pop("revalidation_reasons", None)
        meta["revalidated_at"] = _utcnow().isoformat()
        meta["revalidated_by"] = actor
        meta["resolution_evidence"] = {
            **(meta.get("resolution_evidence") if isinstance(meta.get("resolution_evidence"), dict) else {}),
            "screen_id": sid,
            "path_length": len(path),
            "path_screen_ids": path_sids,
            "path_codes": path_codes,
            "edge_ids": [e.get("id") for e in path],
        }
        approved_row.answer_meta_json = _dumps(meta)

    db.commit()
    kb = apply_kb_error_navigation_rule(db, project_id, regenerate_impacted=False)
    kb_count = int(kb.get("resolved_clarification_count", 0) or 0)
    if kb_count:
        by_source[SOURCE_KB_RULE] = by_source.get(SOURCE_KB_RULE, 0) + kb_count
    tech = auto_resolve_technical_clarifications(db, project_id, platform="android", commit=True)
    tech_count = int(tech.get("resolved_count", 0) or 0)
    if tech_count:
        by_source[SOURCE_FIGMA] = by_source.get(SOURCE_FIGMA, 0) + tech_count
    open_left = db.query(QAClarification).filter(
        QAClarification.project_id == project_id, QAClarification.status == "open"
    ).count()
    return {
        "project_id": project_id,
        "resolved": sum(by_source.values()),
        "by_source": by_source,
        "resolved_clarification_ids": resolved_ids,
        "dismissed_clarification_ids": dismissed_ids,
        "open_remaining": open_left,
        "ai_tokens_used": 0,
    }


def _project_snapshot(db: Session, project_id: int) -> dict[str, Any]:
    from app.services.navigation_completeness import _reachable, build_nav_path_context

    q_rows = list(db.scalars(select(QAClarification).where(QAClarification.project_id == project_id)).all())
    by_status: dict[str, int] = {}
    for r in q_rows:
        by_status[r.status] = by_status.get(r.status, 0) + 1
    ctx = build_nav_path_context(db, project_id)
    entry_id = ctx["entry"]["screen_id"]
    reach = _reachable(ctx, entry_id) if entry_id is not None else []
    total_screens = len(ctx["screens"])
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    tc_nav: dict[str, int] = {}
    tc_approval: dict[str, int] = {}
    for tc in cases:
        td = _loads(tc.test_data, {})
        meta = td.get("metadata") if isinstance(td.get("metadata"), dict) else {}
        np = meta.get("nav_path_status")
        key = str(np) if np else "unvalidated"
        tc_nav[key] = tc_nav.get(key, 0) + 1
        tc_approval[tc.approval_status or "draft"] = tc_approval.get(tc.approval_status or "draft", 0) + 1
    return {
        "clarifications": {
            "total": len(q_rows),
            "open": by_status.get("open", 0),
            "answered": by_status.get("answered", 0),
            "approved": by_status.get("approved", 0),
            "dismissed": by_status.get("dismissed", 0),
        },
        "navigation": {
            "total_screens": total_screens,
            "reachable_screens": len(reach),
            "launch_screen_id": entry_id,
            "coverage_pct": round((len(reach) / total_screens) * 100.0, 1) if total_screens else 0.0,
        },
        "test_cases": {
            "total": len(cases),
            "by_approval": tc_approval,
            "by_nav_path_status": tc_nav,
        },
    }


def _clarification_audit_breakdown(db: Session, project_id: int, before_rows: dict[int, str]) -> dict[str, Any]:
    rows = list(db.scalars(select(QAClarification).where(QAClarification.project_id == project_id).order_by(QAClarification.id)).all())
    counts = {
        "auto_resolved": 0,
        "already_approved": 0,
        "duplicates_obsolete": 0,
        "inferred_needs_confirmation": 0,
        "genuine_missing": 0,
        "conflicting": 0,
    }
    by_source: dict[str, int] = {}
    remaining_open: list[dict[str, Any]] = []
    for r in rows:
        meta = _loads(r.answer_meta_json, {})
        src = meta.get("resolution_source")
        ev = meta.get("resolution_evidence") if isinstance(meta.get("resolution_evidence"), dict) else {}
        cls = ev.get("classification") or meta.get("classification") or ""
        if src:
            by_source[src] = by_source.get(src, 0) + 1
        if r.status == "approved":
            if before_rows.get(r.id) == "approved":
                counts["already_approved"] += 1
            elif cls in ("obsolete_pseudo_or_external", "duplicate_alias_reconciled"):
                counts["duplicates_obsolete"] += 1
            else:
                counts["auto_resolved"] += 1
        elif r.status == "dismissed":
            counts["duplicates_obsolete"] += 1
        elif r.status == "answered":
            counts["inferred_needs_confirmation"] += 1
        elif r.status == "open":
            if (r.question_key or "").startswith(CONFLICT_QUESTION_PREFIX):
                counts["conflicting"] += 1
            else:
                counts["genuine_missing"] += 1
            remaining_open.append(
                {
                    "id": r.id,
                    "question_id": f"QA-{r.id:04d}",
                    "question_key": r.question_key,
                    "category": r.category,
                    "screen_id": r.screen_id,
                    "question": r.question,
                    "reason": r.reason,
                }
            )
    return {
        "classification_counts": counts,
        "by_source": by_source,
        "remaining_open_items": remaining_open,
    }


def reevaluate_and_reconcile_project(
    db: Session,
    project_id: int,
    *,
    reevaluate_dfd: bool = True,
    actor: str = "system:auto-resolver",
) -> dict[str, Any]:
    """Deterministically re-evaluate Figma + DFD + KB evidence, auto-resolve unambiguous questions,
    revalidate impacted test cases (preserving approved cases), and return full audit metrics (0 AI tokens)."""
    from app.services.dashboard_cache import invalidate_dashboard_cache
    from app.services.navigation_completeness import apply_nav_path_rule
    from app.services.test_case_sequence import apply_sequence_rule

    before_rows = {
        r.id: r.status
        for r in db.scalars(select(QAClarification).where(QAClarification.project_id == project_id)).all()
    }
    before = _project_snapshot(db, project_id)

    dfd_updated_versions: list[int] = []
    if reevaluate_dfd:
        for v in db.scalars(
            select(DfdVersion)
            .where(DfdVersion.project_id == project_id, DfdVersion.approval_status.in_(("approved", "pending", "extracted", None)))
            .order_by(DfdVersion.id)
        ).all():
            if v.approval_status == "superseded":
                continue
            reextracted = reextract_dfd_version_from_storage(db, v)
            map_version_screens(db, v)
            if v.approval_status == "approved":
                reapply_approved_version(db, v, actor=actor, accept_suggested=True, create_questions=False)
                dfd_updated_versions.append(v.id)
            elif reextracted:
                dfd_updated_versions.append(v.id)

    res = auto_resolve_clarifications(db, project_id, actor=actor)
    draft_case_ids = [
        tc.case_id
        for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all()
        if (tc.approval_status or "") != "approved"
    ]
    if draft_case_ids:
        nav_reval = apply_nav_path_rule(
            db,
            project_id,
            case_ids=draft_case_ids,
            correct=True,
            create_clarifications=False,
            regenerate_scripts=False,
            actor=actor,
        )
        seq_reval = apply_sequence_rule(
            db,
            project_id,
            case_ids=draft_case_ids,
            correct=True,
            create_clarifications=False,
            actor=actor,
        )
    else:
        nav_reval = {"counts": {}}
        seq_reval = {"counts": {}}
    invalidate_dashboard_cache(project_id)

    after = _project_snapshot(db, project_id)
    audit = _clarification_audit_breakdown(db, project_id, before_rows)
    return {
        "project_id": project_id,
        "reevaluate_dfd": reevaluate_dfd,
        "dfd_updated_versions": dfd_updated_versions,
        "resolved_this_run": res["resolved"],
        "auto_resolution": res,
        "before": before,
        "after": after,
        "test_case_revalidation": {
            "nav_path_complete": nav_reval.get("after", {}),
            "sequence_complete": seq_reval.get("counts", {}),
        },
        **audit,
        "ai_tokens_used": 0,
        "message": (
            f"Re-evaluated with 0 AI tokens: open questions {before['clarifications']['open']} → "
            f"{after['clarifications']['open']}; reachable screens {before['navigation']['reachable_screens']}/"
            f"{before['navigation']['total_screens']} → {after['navigation']['reachable_screens']}/"
            f"{after['navigation']['total_screens']}."
        ),
    }
