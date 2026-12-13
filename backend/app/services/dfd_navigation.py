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
from typing import Any, NamedTuple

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


_SCREEN_CODE_PREFIX_RE = re.compile(r"^[a-z]{2,4}_\d{2,3}[a-z]?(?:\.\d+)?(?:[\s_-]+|$)", re.IGNORECASE)
_PLATFORM_TAG_RE = re.compile(r"\(\s*(ios|android|web)\s*\)", re.IGNORECASE)


def strip_screen_code_prefix(name: str | None) -> str:
    raw = str(name or "").strip()
    if not raw:
        return ""
    stripped = _SCREEN_CODE_PREFIX_RE.sub("", raw, count=1).strip()
    return stripped or raw


def normalize_screen_name(name: str | None) -> str:
    text = re.sub(r"\([^)]*\)", " ", str(name or ""))
    text = re.sub(r"^\s*(screen|state|map)\s*/", " ", text, flags=re.IGNORECASE)
    words = [w for w in re.split(r"[^a-z0-9]+", text.lower()) if w and w not in {"screen", "page", "the"}]
    return " ".join(words)


def normalize_screen_name_with_platform(name: str | None) -> str:
    raw = str(name or "")
    plats = sorted({m.group(1).lower() for m in _PLATFORM_TAG_RE.finditer(raw)})
    base = normalize_screen_name(raw)
    if not base:
        return ""
    return f"{base} {' '.join(plats)}" if plats else base


def _screen_code_token(name: str | None) -> str | None:
    m = re.match(r"^\s*([a-z]{2,4}_\d{2,3}[a-z]?(?:\.\d+)?)(?=$|[^a-z0-9]|_)", str(name or ""), re.IGNORECASE)
    return m.group(1).lower() if m else None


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
    return {
        s.id: s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
        if s.removed_at is None
    }


def _flow_rows(db: Session, project_id: int) -> list[NavFlow]:
    return list(db.scalars(select(NavFlow).where(NavFlow.project_id == project_id).order_by(NavFlow.id)).all())


# ---------------------------------------------------------------------------
# Screen mapping
# ---------------------------------------------------------------------------


def _approved_kb_mappings(db: Session, project_id: int, screens: dict[int, Screen]) -> dict[str, tuple[int, int]]:
    """normalized compact name → (screen_id, knowledge_record_id) from approved project DFD knowledge.

    Screen ids can be reused after a project data reset, so a recorded mapping only applies while the
    recorded Figma screen name still matches the current screen with that id."""
    out: dict[str, tuple[int, int]] = {}
    for rec in db.scalars(
        select(KnowledgeRecord).where(
            KnowledgeRecord.project_id == project_id,
            KnowledgeRecord.category == "navigation_dfd",
            KnowledgeRecord.approval_status.in_(("approved", "verified")),
        )
    ).all():
        if (rec.revalidation_status or "current") != "current":
            continue
        body = _loads(rec.body, {})
        for key, val in (body.get("figma_screen_mapping") or {}).items():
            if not (isinstance(val, list) and val and isinstance(val[0], int)):
                continue
            current = screens.get(val[0])
            recorded_name = val[1] if len(val) > 1 else None
            if current is None or not recorded_name or recorded_name not in (current.name, current.screen_code):
                continue
            out[_compact(normalize_screen_name(key))] = (val[0], rec.id)
    return out


def reextract_dfd_version_from_storage(db: Session, version: DfdVersion) -> bool:
    """Re-parse a deterministic JSON DFD version from its stored file without losing approvals."""
    from pathlib import Path

    from app.services.dfd_extraction import parse_json_dfd

    if version.file_type != "json" or (version.extraction_method or "").startswith("gemini") or (version.extraction_method or "").startswith("cursor"):
        return False
    path = Path(version.storage_path or "")
    if not path.is_file():
        return False
    data = path.read_bytes()
    if version.sha256 and hashlib.sha256(data).hexdigest() != version.sha256:
        return False
    try:
        result = parse_json_dfd(json.loads(data.decode("utf-8-sig")))
    except (ValueError, UnicodeDecodeError):
        return False

    keep_names = set(result.get("screens") or []) | set(result.get("pseudo_nodes") or [])
    old_edges = list(db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == version.id)).all())
    for oe in old_edges:
        db.delete(oe)
    db.flush()
    for e in result["edges"]:
        canon_detail = {
            "canonical": {
                k: e.get(k)
                for k in (
                    "platform",
                    "connector_node_id",
                    "source_code",
                    "target_code",
                    "from_node_id",
                    "to_node_id",
                    "documentation_status",
                    "direction_resolution",
                    "semantic_resolution_status",
                    "is_automatic",
                    "dashed",
                    "evidence",
                )
                if e.get(k) is not None
            }
        }
        db.add(
            DfdNavigationEdge(
                project_id=version.project_id,
                version_id=version.id,
                seq=e["seq"],
                source_name=e["source"][:512],
                target_name=e["target"][:512],
                action=e.get("action"),
                direction=e.get("direction"),
                label=e.get("label"),
                edge_type=e.get("edge_type") or "navigation",
                outcome=e.get("outcome") or "positive",
                condition=e.get("condition"),
                is_start=bool(e.get("is_start")),
                status="extracted",
                comparison_json=_dumps(canon_detail),
            )
        )
    # Remove obsolete non-QA-confirmed duplicate alias mapping rows (preserve qa_confirmed).
    for m in list(db.scalars(select(DfdScreenMapping).where(DfdScreenMapping.version_id == version.id)).all()):
        if m.match_rule == "qa_confirmed":
            continue
        if m.dfd_screen_name not in keep_names:
            db.delete(m)
    version.extraction_json = _dumps(result | {"edge_count": len(result["edges"])})
    db.flush()
    return True


def map_version_screens(db: Session, version: DfdVersion) -> dict[str, Any]:
    """Create/refresh DfdScreenMapping rows for every DFD node name in the version."""
    project_id = version.project_id
    screens = _screens(db, project_id)
    enrich_edge_provenance(db, version)
    names: list[str] = []
    for e in db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == version.id)).all():
        for n in (e.source_name, e.target_name):
            if n not in names:
                names.append(n)
    extraction = _loads(version.extraction_json, {})
    for n in (extraction.get("screens") or []) + (extraction.get("pseudo_nodes") or []):
        if n not in names:
            names.append(n)
    node_hints = extraction.get("figma_node_ids") if isinstance(extraction.get("figma_node_ids"), dict) else {}
    screen_aliases = extraction.get("screen_aliases") if isinstance(extraction.get("screen_aliases"), dict) else {}
    decision_nodes = extraction.get("decision_nodes") if isinstance(extraction.get("decision_nodes"), dict) else {}
    external_nodes = extraction.get("external_nodes") if isinstance(extraction.get("external_nodes"), dict) else {}
    # Names that differ only by a qualifier, e.g. "X" vs "X (Sense)", share one mapping row. Names with an exact
    # Figma node id are resolved per edge (edge_endpoint_resolver), so the shared row is decided by the others only.
    by_norm: dict[str, list[str]] = {}
    for n in names:
        by_norm.setdefault(normalize_screen_name(n), []).append(n)
    node_resolved_only: set[str] = set()
    for group in by_norm.values():
        hinted = [n for n in group if node_hints.get(n)]
        if hinted and len(hinted) < len(group):
            node_resolved_only.update(hinted)
    names = [n for n in names if n not in node_resolved_only]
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
    kb_maps = _approved_kb_mappings(db, project_id, screens)
    by_compact: dict[str, list[Screen]] = {}
    by_name: dict[str, list[Screen]] = {}
    by_node: dict[str, list[Screen]] = {}
    by_code: dict[str, list[Screen]] = {}
    by_plat_title: dict[str, list[Screen]] = {}
    by_title: dict[str, list[Screen]] = {}
    for s in screens.values():
        if s.figma_node_id:
            by_node.setdefault(s.figma_node_id, []).append(s)
        for code_tok in (_screen_code_token(s.screen_code), _screen_code_token(s.name)):
            if code_tok:
                by_code.setdefault(code_tok, []).append(s)
        name_key = _compact(normalize_screen_name(s.name))
        if name_key:
            by_name.setdefault(name_key, []).append(s)
        stripped = strip_screen_code_prefix(s.name)
        plat_stripped = _compact(normalize_screen_name_with_platform(stripped))
        plat_full = _compact(normalize_screen_name_with_platform(s.name))
        for pk in {plat_stripped, plat_full}:
            if pk:
                by_plat_title.setdefault(pk, []).append(s)
        title_key = _compact(normalize_screen_name(stripped))
        if title_key:
            by_title.setdefault(title_key, []).append(s)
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
        elif row.dfd_screen_name in node_resolved_only and row.status != "confirmed":
            row.dfd_screen_name = name[:512]
        if row.match_rule == "qa_confirmed" or (row.status == "confirmed" and row.confirmed_by):
            if row.status == "confirmed" and (row.screen_id is None or row.screen_id not in screens):
                # Stale mapping whose target screen was removed/deleted: clear and re-evaluate cleanly.
                row.screen_id = None
                row.figma_node_id = None
                row.status = "unmapped"
                row.confirmed_by = None
                row.confirmed_at = None
                row.match_rule = "stale_screen_removed"
            else:
                counts["pseudo" if row.status == "pseudo" else "confirmed"] += 1
                continue
        if name in decision_nodes:
            row.status, row.is_pseudo, row.match_rule, row.screen_id = "pseudo", True, "decision_node", None
            row.confirmed_by, row.confirmed_at = "system:auto-resolver", _utcnow()
            counts["pseudo"] += 1
            continue
        if name in external_nodes:
            row.status, row.is_pseudo, row.match_rule, row.screen_id = "pseudo", True, "external_out_of_scope_node", None
            row.confirmed_by, row.confirmed_at = "system:auto-resolver", _utcnow()
            counts["pseudo"] += 1
            continue
        if is_pseudo_node(name):
            row.status, row.is_pseudo, row.match_rule, row.screen_id = "pseudo", True, "start_marker", None
            counts["pseudo"] += 1
            continue
        if re.search(
            r"(?:^unresolved[_\s-]|gaps?\s*(?:&|and)?\s*questions?|qa[\s_-]*clarifications?|not\s*designed|end\s*state\s*/?\s*exit|\blegend\b)",
            name or "",
            re.IGNORECASE,
        ):
            row.status, row.is_pseudo, row.match_rule, row.screen_id = "pseudo", True, "non_screen_dfd_marker", None
            row.confirmed_by, row.confirmed_at = "system:auto-resolver", _utcnow()
            counts["pseudo"] += 1
            continue
        compact = _compact(norm)
        alias_name = _clean_text_alias(screen_aliases.get(name))
        prev = previous.get(norm)
        code_key = _screen_code_token(name) or _screen_code_token(alias_name)
        code_exact = list({s.id: s for s in by_code.get(code_key or "", [])}.values())
        plat_key = _compact(normalize_screen_name_with_platform(strip_screen_code_prefix(alias_name or name)))
        plat_exact = list({s.id: s for s in by_plat_title.get(plat_key, [])}.values()) if _PLATFORM_TAG_RE.search(alias_name or name) else []
        title_key = _compact(normalize_screen_name(strip_screen_code_prefix(alias_name or name)))
        title_exact = list({s.id: s for s in by_title.get(title_key, [])}.values())
        exact = list({s.id: s for s in by_compact.get(compact, [])}.values())
        name_exact = by_name.get(compact, [])
        if len(exact) > 1 and len(name_exact) == 1:
            exact = name_exact
        if not exact and len(title_exact) == 1:
            exact = title_exact
        elif not exact and len(plat_exact) == 1:
            exact = plat_exact
        node_exact = by_node.get(str(node_hints.get(name) or node_hints.get(alias_name or "") or ""), [])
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
        elif len(node_exact) == 1:
            row.screen_id, row.status, row.match_rule = node_exact[0].id, "suggested", "exact_figma_node_id"
            cands = node_exact
        elif len(code_exact) == 1:
            row.screen_id, row.status, row.match_rule = code_exact[0].id, "suggested", "exact_screen_code"
            cands = code_exact
        elif len(plat_exact) == 1:
            row.screen_id, row.status, row.match_rule = plat_exact[0].id, "suggested", "exact_normalized_name_platform"
            cands = plat_exact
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
            cands = exact or title_exact or fuzzy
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


def _clean_text_alias(val: Any) -> str | None:
    s = str(val or "").strip()
    return s or None


def _mapping_index(db: Session, version_id: int) -> dict[str, DfdScreenMapping]:
    return {
        m.normalized_name: m
        for m in db.scalars(select(DfdScreenMapping).where(DfdScreenMapping.version_id == version_id)).all()
    }


_CITED_PROTOTYPE_RE = re.compile(r"Figma Prototype Connection\s*\(\s*(\d+:\d+)\s*(?:→|->)\s*(\d+:\d+)\s*\)")


class EdgeEndpoint(NamedTuple):
    """Edge endpoint resolved from an exact Figma node id carried by the approved DFD itself."""

    status: str
    screen_id: int
    match_rule: str
    figma_node_id: str


def enrich_edge_provenance(db: Session, version: DfdVersion) -> int:
    """Copy per-edge Figma node ids / evidence from the stored JSON file into an older extraction.

    Only for deterministic JSON versions whose file still has the recorded SHA-256; edges are matched by
    seq + source/target names, nothing else in the extraction changes. Returns the number of edges enriched."""
    from pathlib import Path

    from app.services.dfd_extraction import parse_json_dfd

    extraction = _loads(version.extraction_json, {})
    if version.file_type != "json" or extraction.get("method") != "deterministic_json" or extraction.get("edge_provenance"):
        return 0
    path = Path(version.storage_path or "")
    if not path.is_file():
        return 0
    data = path.read_bytes()
    if version.sha256 and hashlib.sha256(data).hexdigest() != version.sha256:
        return 0
    try:
        parsed = parse_json_dfd(json.loads(data.decode("utf-8")))
    except (ValueError, UnicodeDecodeError):
        return 0
    by_seq = {e["seq"]: e for e in parsed.get("edges") or []}
    enriched = 0
    for e in extraction.get("edges") or []:
        p = by_seq.get(e.get("seq"))
        if not p or p.get("source") != e.get("source") or p.get("target") != e.get("target"):
            continue
        for k in ("from_node_id", "to_node_id", "evidence_source"):
            if p.get(k) and not e.get(k):
                e[k] = p[k]
                enriched += 1
    extraction["edge_provenance"] = {"enriched_fields": enriched, "at": _utcnow().isoformat()}
    version.extraction_json = _dumps(extraction)
    return enriched


def reclassify_version_edges(db: Session, version: DfdVersion) -> int:
    """Recompute canonical semantic roles/actions on a version's stored edges deterministically."""
    from app.services.dfd_canonical import classify_edge_type, parse_canonical_action

    changed = 0
    edges = list(
        db.scalars(
            select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == version.id).order_by(DfdNavigationEdge.seq)
        ).all()
    )
    for e in edges:
        detail = _loads(e.comparison_json, {})
        canon_prev = detail.get("canonical") if isinstance(detail.get("canonical"), dict) else {}
        dashed = bool(canon_prev.get("dashed") or e.edge_type == "alternative")
        canon = parse_canonical_action(
            label=e.label,
            raw_action=e.action,
            raw_direction=e.direction,
            raw_condition=e.condition,
            raw_outcome=e.outcome,
            raw_platform=canon_prev.get("platform"),
            dashed=dashed,
            target_name=e.target_name,
            source_name=e.source_name,
        )
        new_action = canon["action"] if canon.get("override_raw_action") else (e.action or canon["action"])
        new_role = canon.get("semantic_role") or "user_action"
        new_outcome = canon["outcome"] if canon.get("override_raw_action") else (e.outcome or canon["outcome"])
        new_cond = (
            canon["condition"]
            if (canon.get("override_raw_action") and canon.get("condition"))
            else (e.condition if e.condition is not None else canon.get("condition"))
        )
        new_type = classify_edge_type(
            dashed=dashed,
            action=str(new_action or "action"),
            outcome=str(new_outcome or "positive"),
            condition=new_cond,
            is_automatic=bool(canon.get("is_automatic") or new_action == "auto"),
        )
        updated = False
        if new_action != e.action:
            e.action = new_action
            updated = True
        if new_outcome != e.outcome:
            e.outcome = new_outcome
            updated = True
        if new_cond != e.condition:
            e.condition = new_cond
            updated = True
        if new_type != e.edge_type and e.edge_type != "alternative":
            e.edge_type = new_type
            updated = True
        merged_canon = {
            **canon_prev,
            "semantic_role": new_role,
            "is_automatic": bool(canon.get("is_automatic")),
            "is_external": bool(canon.get("is_external")),
            "dashed": dashed,
            "documentation_status": canon_prev.get("documentation_status") or canon.get("documentation_status"),
            "semantic_resolution_status": canon_prev.get("semantic_resolution_status") or canon.get("semantic_resolution_status"),
        }
        if merged_canon != canon_prev:
            detail["canonical"] = merged_canon
            e.comparison_json = _dumps(detail)
            updated = True
        if updated:
            changed += 1
    return changed


def edge_provenance(version: DfdVersion) -> dict[int, dict[str, Any]]:
    """seq → exact Figma node ids of both endpoints as stated by the DFD.

    A register row that cites its Figma prototype connection ("Figma Prototype Connection (A → B)") is
    authoritative over node ids the export resolved by (possibly duplicated) screen name."""
    extraction = _loads(version.extraction_json, {})
    hints = extraction.get("figma_node_ids") if isinstance(extraction.get("figma_node_ids"), dict) else {}
    out: dict[int, dict[str, Any]] = {}
    for e in extraction.get("edges") or []:
        seq = e.get("seq")
        if seq is None:
            continue
        info: dict[str, Any] = {"source": e.get("source"), "target": e.get("target")}
        for side, name_key in (("from", "source"), ("to", "target")):
            node = e.get(f"{side}_node_id") or hints.get(e.get(name_key) or "")
            if node:
                info[f"{side}_node_id"], info[f"{side}_rule"] = str(node), "exact_figma_node_id"
        m = _CITED_PROTOTYPE_RE.search(str(e.get("evidence_source") or ""))
        if m:
            for side, cited in (("from", m.group(1)), ("to", m.group(2))):
                if info.get(f"{side}_node_id") != cited:
                    if info.get(f"{side}_node_id"):
                        info.setdefault("node_id_corrections", []).append(
                            {"side": side, "register_node_id": info[f"{side}_node_id"], "cited_prototype_node_id": cited}
                        )
                    info[f"{side}_node_id"], info[f"{side}_rule"] = cited, "dfd_cited_figma_prototype_connection"
        if any(k in info for k in ("from_node_id", "to_node_id")):
            out[int(seq)] = info
    return out


def edge_endpoint_resolver(db: Session, version: DfdVersion):
    """Return ``resolve(edge) -> (source, target)``: exact Figma node id first, else the name mapping row.

    A QA-confirmed mapping for exactly that DFD name still wins; a node id matching several screens is ignored."""
    idx = _mapping_index(db, version.id)
    prov = edge_provenance(version)
    by_node: dict[str, list[Screen]] = {}
    for s in _screens(db, version.project_id).values():
        if s.figma_node_id:
            by_node.setdefault(s.figma_node_id, []).append(s)

    def _side(name: str, node: str | None, rule: str | None) -> Any:
        row = idx.get(normalize_screen_name(name))
        if row is not None and row.match_rule == "qa_confirmed" and row.dfd_screen_name == name:
            return row
        hits = by_node.get(node or "") or []
        if len(hits) == 1:
            return EdgeEndpoint("confirmed", hits[0].id, rule or "exact_figma_node_id", str(node))
        return row

    def resolve(e: DfdNavigationEdge) -> tuple[Any, Any]:
        p = prov.get(int(e.seq)) if e.seq is not None else None
        if p and (p.get("source") != e.source_name or p.get("target") != e.target_name):
            p = None
        p = p or {}
        return _side(e.source_name, p.get("from_node_id"), p.get("from_rule")), _side(e.target_name, p.get("to_node_id"), p.get("to_rule"))

    resolve.provenance = prov  # type: ignore[attr-defined]
    return resolve


def _endpoint_detail(sm: Any, tm: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for side, ep in (("source", sm), ("target", tm)):
        if isinstance(ep, EdgeEndpoint):
            out[f"{side}_rule"], out[f"{side}_figma_node_id"] = ep.match_rule, ep.figma_node_id
    return out


def _refresh_edge_screens(db: Session, version: DfdVersion) -> None:
    resolve = edge_endpoint_resolver(db, version)
    for e in db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == version.id)).all():
        sm, tm = resolve(e)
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
    if version is not None and version.approval_status == "approved":
        reapply_approved_version(db, version, actor=actor)
    db.refresh(row)
    return row


def auto_confirm_unambiguous_mappings(db: Session, project_id: int, *, actor: str = "system:auto-resolver") -> dict[str, Any]:
    """Confirm unambiguous DFD screen mappings (exact code / node ID / 1-to-1 normalized name) without forcing ambiguity."""
    confirmed = 0
    for version in db.scalars(
        select(DfdVersion)
        .where(DfdVersion.project_id == project_id, DfdVersion.extraction_status == "extracted")
        .order_by(DfdVersion.id)
    ).all():
        changed = False
        for m in db.scalars(select(DfdScreenMapping).where(DfdScreenMapping.version_id == version.id)).all():
            if m.status == "suggested" and m.screen_id is not None:
                m.status = "confirmed"
                if m.match_rule and not m.match_rule.endswith("_auto_resolved"):
                    m.match_rule = f"{m.match_rule}_auto_resolved"
                m.confirmed_by = actor
                m.confirmed_at = _utcnow()
                confirmed += 1
                changed = True
        if changed:
            _refresh_edge_screens(db, version)
    if confirmed:
        db.flush()
    return {"confirmed_mappings": confirmed}


def accept_suggested_mappings(db: Session, version: DfdVersion, actor: str) -> int:
    n = 0
    for m in db.scalars(
        select(DfdScreenMapping).where(DfdScreenMapping.version_id == version.id, DfdScreenMapping.status == "suggested")
    ).all():
        m.status, m.match_rule = "confirmed", f"{m.match_rule or 'exact_normalized_name'}_accepted_by_qa"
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


def _semantic_mismatch_reason(e: DfdNavigationEdge, canon: dict[str, Any], fe: dict[str, Any]) -> str | None:
    """Compare full transition semantics (action type, swipe direction, platform) beyond endpoints."""
    trig = fe.get("trigger") if isinstance(fe.get("trigger"), dict) else {}
    payload = fe.get("payload") if isinstance(fe.get("payload"), dict) else {}
    ttype = str(trig.get("type") or "").upper()
    fdir = str(payload.get("swipe_direction") or trig.get("direction") or "").strip().lower()
    if not fdir and "SWIPE_" in ttype:
        fdir = ttype.split("SWIPE_", 1)[-1].lower()
    if fdir not in ("left", "right", "up", "down"):
        fdir = ""

    # 1. Opposite or conflicting physical swipe direction
    edir = str(e.direction or "").strip().lower()
    if e.action in ("swipe", "swipe_or_tap") and edir and fdir and edir != fdir:
        return f"Swipe direction mismatch: DFD says 'swipe {edir}' vs Figma '{fdir}'"

    # 2. Action mechanism mismatch (e.g. DFD swipe vs Figma tap/click without swipe, or auto vs tap)
    is_figma_swipe = ttype in ("DRAG", "ON_DRAG", "SWIPE", "ON_SWIPE", "SWIPE_LEFT", "SWIPE_RIGHT", "SWIPE_UP", "SWIPE_DOWN") or bool(fdir)
    if e.action == "swipe" and ttype == "AFTER_TIMEOUT":
        return "Action mismatch: DFD specifies swipe gesture vs Figma AFTER_TIMEOUT"
    if e.action == "auto" and is_figma_swipe:
        return "Action mismatch: DFD specifies auto-advance vs Figma swipe gesture"

    # 3. Platform branch mismatch
    e_plat = str(canon.get("platform") or "").strip().lower()
    f_plat = str(payload.get("platform") or "").strip().lower()
    if e_plat in ("android", "ios") and f_plat in ("android", "ios") and e_plat != f_plat:
        return f"Platform mismatch: DFD says '{e_plat}' vs Figma '{f_plat}'"

    return None


def _fe_matches_edge(e: DfdNavigationEdge, canon: dict[str, Any], fe: dict[str, Any]) -> bool:
    """True if existing flow matches (src, dst) AND non-conflicting action semantics."""
    if _semantic_mismatch_reason(e, canon, fe) is not None:
        return False
    trig = fe.get("trigger") if isinstance(fe.get("trigger"), dict) else {}
    if e.label and (trig.get("label") or trig.get("name")):
        return label_matches_trigger(e.label, trig) or (
            str(canon.get("platform") or "") == str((fe.get("payload") or {}).get("platform") or "")
            and not _semantic_mismatch_reason(e, canon, fe)
        )
    return True


def compare_version(db: Session, version: DfdVersion, *, create_questions: bool = True) -> dict[str, Any]:
    reclassify_version_edges(db, version)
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
    resolve = edge_endpoint_resolver(db, version)
    for e in edges:
        prev_detail = _loads(e.comparison_json, {})
        canon = prev_detail.get("canonical") if isinstance(prev_detail.get("canonical"), dict) else {}
        sm, tm = resolve(e)
        detail: dict[str, Any] = {
            "source_mapping": sm.status if sm else None,
            "target_mapping": tm.status if tm else None,
            **_endpoint_detail(sm, tm),
        }
        if canon:
            detail["canonical"] = canon
        corrections = (resolve.provenance.get(int(e.seq)) or {}).get("node_id_corrections") if e.seq is not None else None
        if corrections:
            detail["node_id_corrections"] = corrections
        sem_status = str(canon.get("semantic_resolution_status") or "resolved")
        if e.is_start:
            if tm is None or tm.status not in ("confirmed", "suggested"):
                result = "unmapped"
            elif figma_start is None:
                result = "dfd_only"
                detail["note"] = "Figma has no flow starting point; DFD supplies the launch screen."
            else:
                result = "match" if figma_start == tm.screen_id else "conflict"
                detail["figma_start_screen_id"] = figma_start
        elif sem_status in ("unresolved_direction", "unresolved_label"):
            result = "unresolved_qa"
            detail["unresolved_reason"] = sem_status
        elif not sm or not tm or sm.status not in ("confirmed", "suggested") or tm.status not in ("confirmed", "suggested"):
            result = "unmapped"
        else:
            src, dst = sm.screen_id, tm.screen_id
            dfd_pairs.add((src, dst))
            pair = pair_index.get((src, dst)) or []
            own = [
                m for m in pair
                if m["evidence"] == "approved_dfd"
                and m["payload"].get("dfd_document_id") == version.document_id
                and (not e.label or (m["payload"].get("dfd_label") or "") == (e.label or ""))
            ]
            other = [m for m in pair if m["evidence"] != "approved_dfd"]
            semantic_conflicts = []
            semantic_matches = []
            for m in other:
                reason = _semantic_mismatch_reason(e, canon, m)
                if reason:
                    semantic_conflicts.append((m, reason))
                elif _fe_matches_edge(e, canon, m):
                    semantic_matches.append(m)
            if semantic_conflicts and not semantic_matches:
                fe, reason = semantic_conflicts[0]
                result = "conflict"
                detail["figma_flow_id"] = fe["id"]
                detail["figma_destination_screen_id"] = fe["to"]
                detail["semantic_conflict_reason"] = reason
                conflicts.append({"edge": e, "figma": fe, "src": src, "dfd_dst": dst, "reason": reason})
            elif not semantic_matches and own:
                # Re-verify own flow against current canonical direction/action so fixed DFD edges flag/update stale own rows
                own_reason = _semantic_mismatch_reason(e, canon, own[0])
                if own_reason:
                    detail["stale_own_flow_reason"] = own_reason
                result = "dfd_only"
                detail["applied_flow_id"] = own[0]["id"]
            elif semantic_matches:
                result = "match"
                detail["figma_flow_ids"] = [m["id"] for m in semantic_matches]
                detail["figma_evidence"] = sorted({str(m["evidence"]) for m in semantic_matches})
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


_OCR_NOISE_PATTERNS = re.compile(
    r"(?:"
    r"\b\d{1,2}:\d{2}(?:\s*[AP]M)?\b"                                  # status bar / clock times (9:41, 7:00PM)
    r"|\b[0-9A-F]{2}:[0-9A-F]{2}\b"                                    # MAC/BLE short suffixes (66:FE)
    r"|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\s+\d{1,2}(?:,?\s+20\d{2})?(?:\s+at\s+\d{1,2}:\d{2}\s*[AP]M)?\b"  # dates
    r"|\b(?:Relevant\s+Asana\s+Task|Added\s+Delivery\s+\d+|Update\s+[A-Z][a-z]+\s+\d+|Added\s+[A-Z][a-z]+\s+\d+|Outstanding!)\b"  # design annotations
    r"|\bMore\s+Create\s+Printer\b"                                    # repeated bottom nav bar OCR
    r"|\b\d{1,4}\s+Photos?\b"                                          # gallery count OCR
    r")",
    re.IGNORECASE,
)

AI_HIGH_CONFIDENCE_THRESHOLD = 0.85
AI_MEDIUM_CONFIDENCE_THRESHOLD = 0.50


def has_ocr_noise(raw: str | None) -> bool:
    """Return True when a DFD screen name contains extracted OCR noise (timestamps, dates, annotations, nav dumps)."""
    s = (raw or "").strip()
    if not s:
        return False
    return bool(_OCR_NOISE_PATTERNS.search(s)) or len(s) > 100


_EMBEDDED_SCREEN_CODE_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2,4}_\d{2}[A-Z]?(?:\.\d+)?)(?![A-Za-z0-9])")


def extract_screen_code_universal(raw: str | None) -> str | None:
    """Extract stable screen code (lowercase normalized) from prefix first, then embedded code after headers."""
    tok = _screen_code_token(raw)
    if tok:
        return tok.lower()
    m = _EMBEDDED_SCREEN_CODE_RE.search(raw or "")
    return m.group(1).lower() if m else None


def strip_ocr_noise_from_screen_label(raw: str | None) -> str:
    """Extract a clean screen identifier + concise title by stripping OCR timestamps, dates, annotations, and noise dumps."""
    s = re.sub(r"\s+", " ", (raw or "").strip())
    if not s:
        return ""
    # If a module header + delivery date precedes an embedded screen code, jump directly to the screen code
    m_code = _EMBEDDED_SCREEN_CODE_RE.search(s)
    if m_code and m_code.start() > 0 and not _screen_code_token(s):
        s = s[m_code.start():]
    # Split off obvious annotation tails first ("Added Delivery 7...", "Relevant Asana Task...", "Update ...")
    s = re.split(r"\b(?:Added\s+Delivery\s+\d+|Relevant\s+Asana\s+Task|Update\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec))\b", s, maxsplit=1, flags=re.IGNORECASE)[0]
    cleaned = _OCR_NOISE_PATTERNS.sub(" ", s)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—_,.;:")
    # Cap runaway OCR description strings cleanly at word boundary
    if len(cleaned) > 72:
        cleaned = cleaned[:72].rsplit(" ", 1)[0].strip(" -–—_,.;:")
    return cleaned or s[:72]


def evaluate_ai_recommendation_for_mapping(
    db: Session,
    project_id: int,
    *,
    clarification_id: int | None = None,
    dfd_screen_name: str,
    screens: dict[int, Screen],
) -> dict[str, Any]:
    """Evaluate existing AiSuggestion records for a screen mapping using the source-of-truth hierarchy.

    Returns dict with:
      recommendation_status: 'Auto-Resolved' | 'Evidence Matched' | 'Needs Review' | 'Conflict Detected' | 'Recommended' | 'Rejected' | None
      suggestion_id: int | None
      confidence: float
      suggested_screen_id: int | None
      reasoning: str
    """
    from app.models import AiSuggestion

    stmt = select(AiSuggestion).where(
        AiSuggestion.project_id == project_id,
        AiSuggestion.kind.in_(("qa_answer", "screen_mapping")),
    )
    if clarification_id is not None:
        stmt = stmt.where(AiSuggestion.clarification_id == clarification_id)
    else:
        return {"recommendation_status": None, "suggestion_id": None, "confidence": 0.0, "suggested_screen_id": None, "reasoning": ""}

    sug = db.scalars(stmt.order_by(AiSuggestion.confidence.desc().nullslast(), AiSuggestion.id.desc()).limit(1)).first()
    if sug is None:
        return {"recommendation_status": None, "suggestion_id": None, "confidence": 0.0, "suggested_screen_id": None, "reasoning": ""}
    if (sug.status or "") == "rejected":
        return {"recommendation_status": "Rejected", "suggestion_id": sug.id, "confidence": float(sug.confidence or 0.0), "suggested_screen_id": sug.suggested_screen_id, "reasoning": sug.reasoning or ""}

    conf = float(sug.confidence or 0.0)
    sid = sug.suggested_screen_id
    reasoning = (sug.reasoning or "").strip()
    code_tok = _screen_code_token(dfd_screen_name)

    if sid is not None and sid in screens:
        sc = screens[sid]
        sc_code = _screen_code_token(sc.screen_code) or _screen_code_token(sc.name)
        if code_tok and sc_code and code_tok != sc_code:
            return {
                "recommendation_status": "Conflict Detected",
                "suggestion_id": sug.id,
                "confidence": conf,
                "suggested_screen_id": sid,
                "reasoning": f"AI suggested {sc.screen_code} ({sc.name}) which conflicts with DFD code {code_tok}.",
            }
        if conf >= AI_HIGH_CONFIDENCE_THRESHOLD and reasoning:
            return {
                "recommendation_status": "Auto-Resolved",
                "suggestion_id": sug.id,
                "confidence": conf,
                "suggested_screen_id": sid,
                "reasoning": reasoning,
            }
        if conf >= AI_MEDIUM_CONFIDENCE_THRESHOLD:
            return {
                "recommendation_status": "Needs Review",
                "suggestion_id": sug.id,
                "confidence": conf,
                "suggested_screen_id": sid,
                "reasoning": reasoning,
            }
    return {
        "recommendation_status": "Recommended" if conf > 0 else None,
        "suggestion_id": sug.id,
        "confidence": conf,
        "suggested_screen_id": sid,
        "reasoning": reasoning,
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
    # Index active & removed Figma screen codes so we never raise QA questions for out-of-scope removed screens
    all_proj_screens = list(
        db.scalars(
            select(Screen).where(Screen.project_id == project_id).execution_options(include_removed_screens=True)
        ).all()
    )
    active_codes: set[str] = set()
    removed_codes: set[str] = set()
    for sc in all_proj_screens:
        for tok in (_screen_code_token(sc.screen_code), _screen_code_token(sc.name)):
            if not tok:
                continue
            if sc.removed_at is None:
                active_codes.add(tok)
            else:
                removed_codes.add(tok)

    # Track screen codes that already have a confirmed mapping or approved mapping question
    confirmed_codes: set[str] = set()
    for cm in idx.values():
        if cm.status == "confirmed" and cm.screen_id in screens:
            ct = _screen_code_token(cm.dfd_screen_name)
            if ct:
                confirmed_codes.add(ct)

    created = 0
    for m in idx.values():
        if m.status not in ("ambiguous", "unmapped"):
            continue
        key = f"{MAPPING_QUESTION_PREFIX}{m.normalized_name}"
        if key in existing:
            continue
        code_tok = _screen_code_token(m.dfd_screen_name)
        clean_name = strip_ocr_noise_from_screen_label(m.dfd_screen_name)
        # Skip out-of-scope / soft-removed Figma screens (zero active screens match)
        if code_tok and code_tok not in active_codes and code_tok in removed_codes:
            continue
        # Skip duplicate question when the same stable screen code is already confirmed on an active screen
        if code_tok and code_tok in confirmed_codes:
            continue
        # Evaluate existing AI recommendations before creating a QA question
        ai_eval = evaluate_ai_recommendation_for_mapping(
            db, project_id, dfd_screen_name=m.dfd_screen_name, screens=screens
        )
        if ai_eval.get("recommendation_status") == "Auto-Resolved":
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
            question=f"Which Figma screen does the DFD screen '{clean_name}' correspond to?",
            reason=(
                "Multiple active Figma screens match this DFD screen; confirm the correct mapping."
                if cands
                else "No active Figma screen matches this DFD screen identifier."
            ),
            evidence_json=_dumps({
                "dfd_version_id": version.id,
                "dfd_screen_name": m.dfd_screen_name,
                "clean_screen_name": clean_name,
                "screen_code": code_tok,
                "ocr_noise_detected": has_ocr_noise(m.dfd_screen_name),
                "match_rule": m.match_rule,
                "candidates": cands,
                "dfd_mapping_id": m.id,
                "recommendation_status": ai_eval.get("recommendation_status"),
            }),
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


def _edge_flow_key(doc_id: int, src: Screen, dst: Screen, label: str | None, *, platform: str | None = None, action: str | None = None) -> str:
    h = hashlib.sha1(f"{src.id}|{dst.id}|{label or ''}|{action or ''}|{platform or ''}".encode("utf-8")).hexdigest()[:10]
    return f"dfd.d{doc_id}.{src.screen_code}->{dst.screen_code}.{h}"[:240]


def _trigger_type_for_edge(e: DfdNavigationEdge, semantic_role: str | None) -> str:
    swipe = e.action in ("swipe", "swipe_or_tap") and e.direction
    if swipe:
        return "SWIPE"
    if e.action == "auto" or semantic_role == "automatic_transition":
        return "AFTER_TIMEOUT"
    if semantic_role == "validation_outcome" or e.action == "validation_outcome":
        return "VALIDATION_OUTCOME"
    if semantic_role == "condition":
        return "CONDITION"
    if semantic_role == "state_change":
        return "STATE_CHANGE"
    if e.action == "tap":
        return "ON_CLICK"
    return "DFD_ACTION"


def _apply_version_edges(db: Session, version: DfdVersion, *, actor: str, stamp: datetime) -> tuple[dict[str, int], set[str], set[tuple[int, int]]]:
    """Turn the version's mapped edges into nav flows (Figma match → confirm, DFD-only → approved_dfd edge)."""
    from app.services.nav_flows import _upsert_flow, clarify_nav_flow

    reclassify_version_edges(db, version)

    project_id = version.project_id
    screens = _screens(db, project_id)
    doc = db.get(DfdDocument, version.document_id)
    summary = {"applied_new": 0, "filled_unresolved": 0, "confirmed_figma": 0, "same_screen_error": 0,
               "pending_mapping": 0, "conflicts_pending": 0, "start_edges": 0, "kept_figma": 0, "already_applied": 0,
               "inferred_pending": 0, "unresolved_pending": 0}
    applied_keys: set[str] = set()
    applied_pairs: set[tuple[int, int]] = set()
    resolve = edge_endpoint_resolver(db, version)
    for e in db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == version.id).order_by(DfdNavigationEdge.seq)).all():
        sm, tm = resolve(e)
        detail = _loads(e.comparison_json, {})
        canon = detail.get("canonical") if isinstance(detail.get("canonical"), dict) else {}
        if e.is_start:
            e.status = "approved" if tm is not None and tm.status == "confirmed" else "pending_mapping"
            summary["start_edges" if e.status == "approved" else "pending_mapping"] += 1
            continue
        sem_status = str(canon.get("semantic_resolution_status") or "resolved")
        if sem_status in ("unresolved_direction", "unresolved_label") or e.action == "unresolved":
            e.status = "pending_qa"
            summary["unresolved_pending"] += 1
            continue
        if not (sm and tm and sm.status == "confirmed" and tm.status == "confirmed"):
            e.status = "pending_mapping"
            summary["pending_mapping"] += 1
            continue
        src = screens.get(sm.screen_id) if sm.screen_id is not None else None
        dst = screens.get(tm.screen_id) if tm.screen_id is not None else None
        if src is None or dst is None:
            e.status = "pending_mapping"
            summary["pending_mapping"] += 1
            continue
        dfd_meta = {
            "dfd_document_id": doc.id,
            "dfd_version_id": version.id,
            "dfd_edge_id": e.id,
            "dfd_label": e.label,
            "dfd_edge_type": e.edge_type,
            "dfd_outcome": e.outcome,
            "dfd_action": e.action,
            "dfd_semantic_role": canon.get("semantic_role") or "user_action",
            "dfd_condition": e.condition,
            "platform": canon.get("platform"),
            "connector_node_id": canon.get("connector_node_id"),
            "documentation_status": canon.get("documentation_status"),
            "direction_resolution": canon.get("direction_resolution"),
        }
        swipe = e.action in ("swipe", "swipe_or_tap") and e.direction
        expected_trigger: dict[str, Any] = {
            "type": _trigger_type_for_edge(e, canon.get("semantic_role")),
            "label": e.label,
            "locatorId": None,
        }
        if swipe:
            expected_trigger["direction"] = e.direction
        fill_id = detail.get("fills_unresolved_flow_id")
        if (
            e.edge_type == "alternative"
            and e.comparison != "match"
            and not fill_id
            and not (e.action == "input" and e.outcome == "positive")
        ):
            e.status = "pending_qa"
            summary["inferred_pending"] += 1
            continue
        if e.comparison == "match":
            for fid in detail.get("figma_flow_ids") or []:
                f = db.get(NavFlow, fid)
                if f is None or f.project_id != project_id:
                    continue
                p = _loads(f.steps_json, {})
                p.update({"dfd_confirmed": True, "dfd_confirmed_at": stamp.isoformat(), **dfd_meta})
                f.steps_json = _dumps(p)
                e.nav_flow_id = fid
            e.status = "approved"
            applied_pairs.add((src.id, dst.id))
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
        applied = db.get(NavFlow, int(detail["applied_flow_id"])) if detail.get("applied_flow_id") and e.comparison == "dfd_only" else None
        if applied is not None:
            ap = _loads(applied.steps_json, {})
            cur_trig = ap.get("trigger") if isinstance(ap.get("trigger"), dict) else {}
            if cur_trig.get("locatorId"):
                expected_trigger["locatorId"] = cur_trig["locatorId"]
            ap["trigger"] = expected_trigger
            ap.update(dfd_meta)
            if swipe:
                ap["swipe_direction"] = e.direction
            else:
                ap["swipe_direction"] = None
            applied.steps_json = _dumps(ap)
            e.nav_flow_id = applied.id
            e.status = "approved"
            applied_keys.add(applied.flow_key)
            applied_pairs.add((src.id, dst.id))
            summary["already_applied"] += 1
            continue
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
            applied_pairs.add((src.id, dst.id))
            summary["filled_unresolved"] += 1
            continue
        key = _edge_flow_key(doc.id, src, dst, e.label, platform=canon.get("platform"), action=e.action)
        payload = {
            "kind": "resolved_edge",
            "evidence": "approved_dfd",
            "confidence": "qa_approved_dfd",
            "resolution": "approved_dfd",
            "resolution_source": RESOLUTION_SOURCE_DFD,
            "trigger": expected_trigger,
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
        applied_pairs.add((src.id, dst.id))
        summary["same_screen_error" if src.id == dst.id else "applied_new"] += 1
    return summary, applied_keys, applied_pairs


def reapply_approved_version(
    db: Session,
    version: DfdVersion,
    *,
    actor: str,
    accept_suggested: bool = False,
    create_questions: bool = True,
) -> dict[str, Any]:
    """Re-map, re-compare and re-apply an ALREADY approved version (approval record untouched).

    Edges whose endpoints became mappable after approval (QA mapping, exact node id) are activated now."""
    if version.approval_status != "approved":
        raise ValueError("Only an approved DFD version can be re-applied.")
    map_version_screens(db, version)
    if accept_suggested:
        accept_suggested_mappings(db, version, actor)
    compare = compare_version(db, version, create_questions=create_questions)
    summary, applied_keys, applied_pairs = _apply_version_edges(db, version, actor=version.approved_by or actor, stamp=_utcnow())
    superseded = 0
    for f in _flow_rows(db, version.project_id):
        p = _loads(f.steps_json, {})
        if (
            p.get("dfd_version_id") == version.id
            and p.get("evidence") == "approved_dfd"
            and f.flow_key not in applied_keys
            and (f.from_screen_id, f.to_screen_id) in applied_pairs
            and not p.get("superseded_by")
        ):
            p["superseded_by"] = f"dfd:v{version.version_no}:reextracted"
            f.steps_json = _dumps(p)
            superseded += 1
    db.commit()
    return {
        "version_id": version.id,
        "summary": summary,
        "superseded_stale_dfd_edges": superseded,
        "comparison": compare["counts"],
        "conflicts": compare["conflicts"],
        "reapplied_by": actor,
    }


def approve_version(db: Session, version: DfdVersion, *, actor: str, accept_suggested: bool = False) -> dict[str, Any]:
    if version.extraction_status != "extracted":
        raise ValueError("Extract navigation before approving the DFD.")
    if accept_suggested:
        accept_suggested_mappings(db, version, actor)
    map_version_screens(db, version)
    compare = compare_version(db, version, create_questions=True)
    project_id = version.project_id
    doc = db.get(DfdDocument, version.document_id)
    stamp = _utcnow()
    summary, applied_keys, applied_pairs = _apply_version_edges(db, version, actor=actor, stamp=stamp)
    # Older versions of this document (approved OR previously superseded whose edges may remain):
    # supersede ALL stale DFD-only edges no longer in applied_keys so reversed/bogus edges never linger.
    superseded = 0
    for old in db.scalars(
        select(DfdVersion).where(DfdVersion.document_id == doc.id, DfdVersion.id != version.id, DfdVersion.approval_status == "approved")
    ).all():
        old.approval_status = "superseded"
    for f in _flow_rows(db, project_id):
        p = _loads(f.steps_json, {})
        if (
            p.get("evidence") == "approved_dfd"
            and p.get("dfd_version_id") not in (None, version.id)
            and f.flow_key not in applied_keys
            and not p.get("superseded_by")
        ):
            p.pop("restored_from_superseded_by", None)
            p.pop("restored_by_qa_id", None)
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


def _action_locator_index(db: Session, project_id: int) -> dict[int, list[dict[str, Any]]]:
    """Load active Main-Flows Figma/developer locators grouped by owning screen_id (never DFD diagram IDs)."""
    from app.models import Element, Locator

    elem_names: dict[tuple[int, str], str] = {}
    for sid, ekey, ename in db.execute(
        select(Element.screen_id, Element.element_key, Element.name).where(Element.project_id == project_id)
    ).all():
        if sid is not None and ekey and ename:
            elem_names[(int(sid), str(ekey))] = str(ename)

    rows = db.execute(
        select(
            Locator.screen_id,
            Locator.element_key,
            Locator.figma_element_name,
            Locator.platform,
            Locator.strategy,
            Locator.value,
            Locator.provenance_status,
            Locator.verification_status,
            Locator.screen_removed,
        ).where(Locator.project_id == project_id)
    ).all()
    by_screen: dict[int, list[dict[str, Any]]] = {}
    for sid, ekey, fname, plat, strat, val, prov, vstatus, removed in rows:
        if sid is None or not val or removed or str(vstatus or "").lower() in ("stale", "invalid", "replaced"):
            continue
        ename = fname or elem_names.get((int(sid), str(ekey or ""))) or str(ekey or "")
        by_screen.setdefault(int(sid), []).append(
            {
                "element_name": ename,
                "element_key": str(ekey or ""),
                "platform": plat,
                "strategy": strat,
                "value": val,
                "provenance_status": prov,
                "tokens": _tokens(ename) | _tokens(ekey) | _tokens(val),
            }
        )
    return by_screen


_STATIC_KEY_SUFFIXES = (
    "_screen",
    "_page",
    "_root",
    "_container",
    "_nav_bar",
    "_title",
    "_description",
    "_message",
    "_hint",
    "_indicator",
    "_progression",
)


def _match_action_locator(
    e: DfdNavigationEdge,
    canon: dict[str, Any],
    loc_index: dict[int, list[dict[str, Any]]],
) -> dict[str, Any] | None:
    if not e.source_screen_id or e.action in ("auto", "unresolved", "conditional", "swipe"):
        return None
    cands = loc_index.get(int(e.source_screen_id)) or []
    if not cands:
        return None
    lbl_low = re.sub(r"\s+", " ", str(e.label or "").strip()).lower()
    if not lbl_low:
        return None
    edge_toks = _tokens(e.label)
    if not edge_toks:
        return None
    e_plat = str(canon.get("platform") or "").lower()
    best = None
    best_score = 0
    for loc in cands:
        if e_plat in ("android", "ios") and loc["platform"] != e_plat:
            continue
        ek = loc["element_key"].lower()
        if ek.endswith(_STATIC_KEY_SUFFIXES) or "_label_" in ek:
            continue
        if e.action == "input" and "_btn_" in ek:
            continue
        blob = f"{ek} {loc['value'].lower()} {loc['element_name'].lower()}"
        score = len(edge_toks & loc["tokens"])
        if "get started" in lbl_low and "get_started" in blob:
            score = max(score, 4)
        if ("already have an account" in lbl_low or ("account" in edge_toks and "login" in blob)) and ("link" in blob or "open_login" in blob):
            score = max(score, 4)
        if ("don't have an account" in lbl_low or "dont have an account" in lbl_low) and ("open_signup" in blob or "signup" in blob and "link" in blob):
            score = max(score, 4)
        if ("with email" in lbl_low or "open email" in lbl_low) and ("open_email_form" in blob or "continue_email" in blob):
            score = max(score, 4)
        if ("later" in edge_toks or "without logging" in lbl_low) and ("btn_skip" in blob or "continue_without" in blob):
            score = max(score, 4)
        if ("show" in edge_toks or "hide" in edge_toks or "toggle" in edge_toks) and "password" in edge_toks and "toggle_password" in blob:
            score = max(score, 4)
        if e.action == "back" and ("btn_back" in blob or "_back" in ek):
            score = max(score, 4)
        if "forgot" in edge_toks and "password" in edge_toks and "forgot_password" in blob:
            score = max(score, 4)
        if "recovery" in edge_toks and "send" in edge_toks and "btn_send_email" in blob:
            score = max(score, 4)
        if e.action == "input" and "_input_" in ek:
            if "email" in edge_toks and "email" in ek:
                score = max(score, 4)
            elif "password" in edge_toks and "password" in ek:
                score = max(score, 4)
            elif "form" in edge_toks or "fields" in edge_toks:
                score = max(score, 3)
        if "succeeds" in edge_toks or "failure" in edge_toks or "retry" in edge_toks or "invalid" in edge_toks:
            if "btn_submit" in blob and "failure" in edge_toks:
                score = max(score, 3)
            elif score < 2:
                continue
        if score >= 2 and score > best_score:
            best_score = score
            best = {
                "platform": loc["platform"],
                "strategy": loc["strategy"],
                "value": loc["value"],
                "element_name": loc["element_name"],
                "provenance_status": loc["provenance_status"],
            }
    return best


def serialize_edge(
    e: DfdNavigationEdge,
    screens: dict[int, Screen],
    *,
    loc_index: dict[int, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    comp_detail = _loads(e.comparison_json, {})
    canon = comp_detail.get("canonical") if isinstance(comp_detail.get("canonical"), dict) else {}
    act_loc = _match_action_locator(e, canon, loc_index) if loc_index is not None else None
    return {
        "id": e.id, "seq": e.seq, "source_name": e.source_name, "target_name": e.target_name,
        "source_screen_id": e.source_screen_id, "target_screen_id": e.target_screen_id,
        "source_screen": screens[e.source_screen_id].name if e.source_screen_id in screens else None,
        "target_screen": screens[e.target_screen_id].name if e.target_screen_id in screens else None,
        "source_code": canon.get("source_code"),
        "target_code": canon.get("target_code"),
        "action": e.action,
        "semantic_role": canon.get("semantic_role"),
        "direction": e.direction, "label": e.label, "edge_type": e.edge_type,
        "outcome": e.outcome, "condition": e.condition, "is_start": e.is_start, "status": e.status,
        "platform": canon.get("platform") or "unknown",
        "connector_node_id": canon.get("connector_node_id"),
        "documentation_status": canon.get("documentation_status") or ("inferred" if e.edge_type == "alternative" else "documented"),
        "direction_resolution": canon.get("direction_resolution"),
        "semantic_resolution_status": canon.get("semantic_resolution_status") or ("unresolved_label" if e.action == "unresolved" else "resolved"),
        "is_automatic": bool(canon.get("is_automatic") or e.action == "auto"),
        "evidence": canon.get("evidence"),
        "action_locator": act_loc,
        "comparison": e.comparison, "comparison_detail": comp_detail, "nav_flow_id": e.nav_flow_id,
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
    loc_index = _action_locator_index(db, version.project_id)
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
    serialized_edges = [serialize_edge(e, screens, loc_index=loc_index) for e in edges]
    unresolved_exec = [
        e for e in serialized_edges
        if not e["is_start"] and e.get("semantic_resolution_status") in ("unresolved_direction", "unresolved_label")
    ]
    extraction = _loads(version.extraction_json, {})
    return {
        "version": serialize_version(version, include_extraction=True),
        "diagnostics": extraction.get("diagnostics") or {},
        "source_metadata": extraction.get("source_metadata") or {},
        "raw_evidence": extraction.get("raw_evidence") or {},
        "unresolved_executable_count": len(unresolved_exec),
        "edges": serialized_edges,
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
