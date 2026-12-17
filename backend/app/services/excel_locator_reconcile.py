"""Generic Excel (.xlsx/.xlsm) developer locator reconciliation with multi-signal screen-alias resolution.

Rules enforced:
- Deterministic processing; project-scoped across all projects.
- Screen-name alias resolution uses exact/normalized name, screen code prefix, semantic title
  tokens, numeric step tokens, Figma element copy/name/type overlap, and sibling locator tokens.
- Preserves repeated Automation IDs across different screen states (keyed per screen + platform).
- Never overwrites or downgrades Figma-authoritative locators (`source='figma_extract'`).
- Never invents IDs and never marks Excel-sourced locators as `figma_authoritative` — all newly
  imported Excel locators are stored with `source='developer_provided'`,
  `provenance_status='developer_provided'`, `verification_status='developer_provided'`,
  and full source provenance in `notes`.
- Automatically updates affected test cases (preserving case IDs and approvals) and regenerates
  affected scripts after successful reconciliation.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
from datetime import datetime, timezone
from typing import Any

from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Element, FigmaVersion, KnowledgeRecord, Locator, Project, Screen, TestCase
from app.services.developer_locators import (
    KB_CATEGORY,
    LABEL,
    PLATFORM_STRATEGY,
    PROV,
    RESOLUTION_SOURCE,
    SOURCE,
    STATUS,
    ensure_locator_priority_kb_rule,
)

_CODE_PREFIX_RE = re.compile(r"^([A-Z]{2,5}_\d{1,3}[A-Z]?)(?:[_\s-]+|$)")
_NOISE_WORDS = frozenset({
    "sense", "modified", "copy", "new", "final", "v1", "v2", "v3", "screen", "page", "state",
})
_STOP_WORDS = frozenset({"the", "and", "or", "to", "of", "in", "on", "for", "a", "an", "with", "by", "your", "our"})
_PLATFORM_HINTS = {
    "ios": ("(ios)", " ios ", "ios only", "apple"),
    "android": ("(android)", " android ", "android only"),
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


def _extract_code(name: str) -> str:
    m = _CODE_PREFIX_RE.match((name or "").strip())
    return m.group(1).upper() if m else ""


def _strip_code_and_noise(name: str) -> str:
    s = _CODE_PREFIX_RE.sub("", (name or "").strip())
    s = re.sub(r"\([^)]*\)", " ", s)
    toks = [t for t in re.findall(r"[a-z0-9]+", s.lower()) if t not in _NOISE_WORDS]
    return " ".join(toks)


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(t) > 1 or t.isdigit()} - _STOP_WORDS


def _platform_tag(screen_name: str) -> str | None:
    low = f" {(screen_name or '').lower()} "
    if "(ios)" in low or " ios " in low:
        return "ios"
    if "(android)" in low or " android " in low:
        return "android"
    return None


def parse_excel_locator_mappings(file_bytes: bytes, filename: str) -> dict[str, Any]:
    """Deterministically parse an .xlsx/.xlsm developer Automation ID workbook."""
    sha256 = hashlib.sha256(file_bytes).hexdigest()
    wb = load_workbook(io.BytesIO(file_bytes), data_only=True)
    ws = wb.active
    headers = [str(ws.cell(1, c).value or "").strip() for c in range(1, ws.max_column + 1)]
    low_headers = [h.lower() for h in headers]

    def _find_col(*needles: str, fallback: int | None = None) -> int | None:
        for n in needles:
            for idx, h in enumerate(low_headers):
                if n in h:
                    return idx
        return fallback

    scr_idx = _find_col("screen", fallback=0)
    el_idx = _find_col("element", "component", "control", fallback=1)
    id_idx = _find_col("automation id", "test id", "locator", "id", fallback=2)
    resp_idx = _find_col("dev", "response", "note", "comment", fallback=None)

    rows: list[dict[str, Any]] = []
    for r in range(2, ws.max_row + 1):
        vals = [ws.cell(r, c).value for c in range(1, ws.max_column + 1)]
        if not any(v is not None and str(v).strip() for v in vals):
            continue
        sname = str(vals[scr_idx] or "").strip() if scr_idx is not None and scr_idx < len(vals) else ""
        ename = str(vals[el_idx] or "").strip() if el_idx is not None and el_idx < len(vals) else ""
        aid = str(vals[id_idx] or "").strip() if id_idx is not None and id_idx < len(vals) else ""
        dev_resp = str(vals[resp_idx] or "").strip() if resp_idx is not None and resp_idx < len(vals) else ""
        rows.append({
            "row_number": r,
            "excel_screen": sname,
            "excel_element": ename,
            "automation_id": aid,
            "dev_response": dev_resp,
        })

    unique_ids = sorted({r["automation_id"] for r in rows if r["automation_id"]})
    unique_screens = sorted({r["excel_screen"] for r in rows if r["excel_screen"]})
    return {
        "filename": filename,
        "sha256": sha256,
        "sheet_name": ws.title,
        "headers": headers,
        "rows": rows,
        "total_mappings": len(rows),
        "unique_ids": len(unique_ids),
        "unique_screens": len(unique_screens),
    }


def resolve_screen_alias(
    excel_screen: str,
    excel_rows: list[dict[str, Any]],
    screens: list[Screen],
    elements_by_screen: dict[int, list[Element]],
    locators_by_screen: dict[int, list[Locator]],
) -> dict[str, Any]:
    """Resolve an Excel screen name to a Figma Screen using name, code, content, and component signals."""
    norm_target = _norm_ws(excel_screen)
    # Tier 1: exact / normalized screen name
    exact = [s for s in screens if _norm_ws(s.name) == norm_target]
    if len(exact) == 1:
        return {
            "screen": exact[0],
            "method": "exact_name",
            "confidence": 1.0,
            "evidence": [f"Exact screen name match: '{exact[0].name}'"],
        }

    # Tier 2: unique screen code prefix match (e.g. ON_06C)
    code = _extract_code(excel_screen)
    if code:
        by_code = [s for s in screens if _extract_code(s.name) == code]
        if len(by_code) == 1:
            return {
                "screen": by_code[0],
                "method": "code_prefix",
                "confidence": 0.95,
                "evidence": [f"Unique screen code match '{code}' -> '{by_code[0].name}'"],
            }

    # Tier 3: multi-signal alias resolution (title semantics + numeric step + element content + locator overlap)
    xl_title_clean = _strip_code_and_noise(excel_screen)
    xl_title_toks = _tokens(xl_title_clean)
    xl_nums = {t for t in xl_title_toks if t.isdigit()}
    xl_plat = _platform_tag(excel_screen)
    xl_aids = {r["automation_id"] for r in excel_rows if r.get("automation_id")}
    xl_content_toks: set[str] = set()
    for r in excel_rows:
        xl_content_toks |= _tokens(r.get("excel_element") or "")
        xl_content_toks |= _tokens((r.get("automation_id") or "").replace("_", " "))

    scored: list[tuple[float, Screen, list[str]]] = []
    for s in screens:
        # Respect explicit platform variants (iOS vs Android) so we never cross-map them
        s_plat = _platform_tag(s.name)
        if xl_plat and s_plat and xl_plat != s_plat:
            continue

        s_title_clean = _strip_code_and_noise(s.name)
        s_title_toks = _tokens(s_title_clean)
        s_nums = {t for t in s_title_toks if t.isdigit()}
        # If both specify a step number and they differ (e.g. Step 2 vs Step 3), disqualify
        if xl_nums and s_nums and xl_nums != s_nums:
            continue

        evidence: list[str] = []
        score = 0.0

        # Signal A: cleaned semantic title similarity (strongest alias signal)
        if xl_title_clean and s_title_clean and xl_title_clean == s_title_clean:
            score += 0.55
            evidence.append(f"Normalized title match: '{xl_title_clean}'")
        elif xl_title_toks and s_title_toks:
            inter = xl_title_toks & s_title_toks
            union = xl_title_toks | s_title_toks
            jacc = len(inter) / max(1, len(union))
            if jacc > 0:
                score += 0.45 * jacc
                evidence.append(f"Title token overlap ({len(inter)}/{len(union)}): {sorted(inter)}")

        # Signal B: Figma element copy/name content overlap with Excel testable elements
        s_els = elements_by_screen.get(s.id, [])
        s_el_toks: set[str] = set()
        for el in s_els:
            s_el_toks |= _tokens(el.name or "")
            s_el_toks |= _tokens(el.expected_copy or "")
            s_el_toks |= _tokens(el.type or "")
        el_inter = xl_content_toks & s_el_toks
        if el_inter:
            el_ratio = len(el_inter) / max(1, len(xl_content_toks))
            score += 0.35 * min(1.0, el_ratio * 2.0)
            evidence.append(f"Figma element content overlap: {sorted(el_inter)[:8]}")

        # Signal C: existing locator value overlap (or zero-locator gap boost when title+content match)
        s_locs = locators_by_screen.get(s.id, [])
        existing_vals = {l.value for l in s_locs if l.value}
        loc_inter = xl_aids & existing_vals
        if loc_inter:
            score += 0.30 * (len(loc_inter) / max(1, len(xl_aids)))
            evidence.append(f"Existing locator overlap: {len(loc_inter)}/{len(xl_aids)}")
        elif len(s_locs) == 0 and score >= 0.45:
            # Unpopulated Figma screen matching title + element content gets a small tie-breaker
            score += 0.10
            evidence.append(f"Target Figma screen '{s.name}' (node {s.figma_node_id}) currently has 0 locators")

        if score > 0:
            scored.append((round(score, 4), s, evidence))

    scored.sort(key=lambda x: x[0], reverse=True)
    if not scored:
        return {"screen": None, "method": "unresolved", "confidence": 0.0, "evidence": ["No candidate Figma screen matched"]}

    top_score, top_screen, top_ev = scored[0]
    runner_up = scored[1][0] if len(scored) > 1 else 0.0
    if top_score >= 0.55 and (top_score - runner_up) >= 0.15:
        return {
            "screen": top_screen,
            "method": "alias_content_semantic",
            "confidence": min(0.95, top_score),
            "evidence": top_ev + [f"Figma node: {top_screen.figma_node_id} (score={top_score:.2f}, margin={top_score - runner_up:.2f})"],
        }

    return {
        "screen": None,
        "method": "ambiguous" if top_score >= 0.40 else "unresolved",
        "confidence": top_score,
        "evidence": [
            f"Top candidate '{top_screen.name}' score={top_score:.2f} (runner_up={runner_up:.2f}) below deterministic threshold"
        ],
    }


def match_element_on_screen(
    excel_element: str,
    automation_id: str,
    screen_elements: list[Element],
) -> tuple[Element | None, str]:
    """Deterministically attach an Excel locator row to the best matching Figma Element on its screen."""
    if not screen_elements:
        return None, "screen has no extracted Figma elements"

    el_toks = _tokens(excel_element)
    id_toks = _tokens(automation_id.replace("_", " "))
    low_label = (excel_element or "").lower()
    low_id = (automation_id or "").lower()

    best: tuple[float, Element, str] | None = None
    second_score = 0.0
    for el in screen_elements:
        copy_low = (el.expected_copy or "").lower()
        name_low = (el.name or "").lower()
        etype = (el.type or "").lower()
        copy_toks = _tokens(el.expected_copy or "")
        name_toks = _tokens(el.name or "")

        score = 0.0
        reason_bits: list[str] = []

        # Direct copy/label token overlap
        ov_copy = el_toks & copy_toks
        if ov_copy:
            score += 0.50 * (len(ov_copy) / max(1, len(el_toks)))
            reason_bits.append(f"copy_overlap={sorted(ov_copy)}")

        ov_name = (el_toks | id_toks) & name_toks
        if ov_name:
            score += 0.30 * (len(ov_name) / max(1, len(name_toks)))
            reason_bits.append(f"name_overlap={sorted(ov_name)}")

        # Role / semantic hints
        if ("title" in low_id or "heading" in low_label) and (name_low in {"feature", "title", "heading"} or "heading" in name_low):
            score += 0.45
            reason_bits.append("role=heading/feature")
        if ("swipe" in low_id or "swipe" in low_label) and "swipe" in copy_low:
            score += 0.70
            reason_bits.append("copy_contains=swipe")
        if ("description" in low_id or "description" in low_label) and name_low == "description" and "swipe" not in copy_low:
            score += 0.55
            reason_bits.append("role=description")
        if ("terms" in low_id or "terms" in low_label) and ("terms" in copy_low or name_low == "disclaimer"):
            score += 0.70
            reason_bits.append("copy_contains=terms/disclaimer")
        if ("indicator" in low_id or "progress" in low_label) and (etype == "indicator" or "progress" in name_low):
            score += 0.65
            reason_bits.append("role=indicator")
        if ("btn" in low_id or "button" in low_label) and etype == "button":
            score += 0.25
            reason_bits.append("type=button")
        if ("input" in low_id or "field" in low_label) and etype in {"input", "textfield", "text_field"}:
            score += 0.25
            reason_bits.append("type=input")
        if "toggle" in low_id and etype in {"toggle", "switch"}:
            score += 0.40
            reason_bits.append("type=toggle")

        # Ignore status-bar clock elements
        if name_low == "time" and copy_low == "9:41":
            score = 0.0

        if score > 0:
            if best is None or score > best[0]:
                if best is not None:
                    second_score = max(second_score, best[0])
                best = (score, el, ", ".join(reason_bits))
            else:
                second_score = max(second_score, score)

    if best and best[0] >= 0.40 and (best[0] - second_score) >= 0.10:
        return best[1], f"matched Element #{best[1].id} ({best[1].figma_component_node}): {best[2]}"
    return None, "screen-level attachment (no unique Figma Element node matched)"


def _platforms_for_screen(excel_screen: str, default_platforms: tuple[str, ...]) -> list[str]:
    ptag = _platform_tag(excel_screen)
    if ptag == "ios":
        return ["ios"] if "ios" in default_platforms else list(default_platforms)
    if ptag == "android":
        return ["android"] if "android" in default_platforms else list(default_platforms)
    return list(default_platforms)


def reconcile_excel_locators(
    db: Session,
    project_id: int,
    *,
    file_bytes: bytes,
    filename: str,
    platforms: tuple[str, ...] = ("android",),
    apply: bool = True,
    update_cases_and_scripts: bool = True,
    actor: str = "system",
) -> dict[str, Any]:
    """Reconcile all Excel locator mappings against Figma & DB records for a project."""
    project = db.get(Project, project_id)
    if not project:
        raise ValueError(f"Project {project_id} not found")

    parsed = parse_excel_locator_mappings(file_bytes, filename)
    screens = list(db.scalars(select(Screen).where(Screen.project_id == project_id).order_by(Screen.id)).all())
    elements = list(db.scalars(select(Element).where(Element.project_id == project_id).order_by(Element.id)).all())
    all_locators = list(db.scalars(select(Locator).where(Locator.project_id == project_id).order_by(Locator.id)).all())

    elements_by_screen: dict[int, list[Element]] = {}
    for el in elements:
        if el.screen_id is not None:
            elements_by_screen.setdefault(el.screen_id, []).append(el)

    locators_by_screen: dict[int, list[Locator]] = {}
    for loc in all_locators:
        if loc.screen_id is not None:
            locators_by_screen.setdefault(loc.screen_id, []).append(loc)

    version_cache: dict[int, FigmaVersion | None] = {}

    def _screen_version(sc: Screen) -> FigmaVersion | None:
        if sc.figma_version_id is None:
            return None
        if sc.figma_version_id not in version_cache:
            version_cache[sc.figma_version_id] = db.get(FigmaVersion, sc.figma_version_id)
        return version_cache[sc.figma_version_id]

    # Group Excel rows by Excel screen name to resolve each screen once using all its rows
    rows_by_excel_screen: dict[str, list[dict[str, Any]]] = {}
    for row in parsed["rows"]:
        rows_by_excel_screen.setdefault(row["excel_screen"], []).append(row)

    screen_resolutions: dict[str, dict[str, Any]] = {}
    for xl_scr, xl_rows in rows_by_excel_screen.items():
        screen_resolutions[xl_scr] = resolve_screen_alias(
            xl_scr, xl_rows, screens, elements_by_screen, locators_by_screen
        )

    matched_records: list[dict[str, Any]] = []
    refreshed_records: list[dict[str, Any]] = []
    inserted_records: list[dict[str, Any]] = []
    conflicting_records: list[dict[str, Any]] = []
    unresolved_records: list[dict[str, Any]] = []
    affected_screen_ids: set[int] = set()

    for row in parsed["rows"]:
        xl_scr = row["excel_screen"]
        xl_el = row["excel_element"]
        aid = row["automation_id"]
        res = screen_resolutions[xl_scr]
        sc: Screen | None = res["screen"]

        if not aid:
            unresolved_records.append({**row, "reason": "Empty Automation ID in Excel"})
            continue
        if sc is None:
            unresolved_records.append({
                **row,
                "reason": f"Screen alias unresolved ({res['method']}): {'; '.join(res['evidence'])}",
            })
            continue

        target_plats = _platforms_for_screen(xl_scr, platforms)
        sc_els = elements_by_screen.get(sc.id, [])
        matched_el, el_reason = match_element_on_screen(xl_el, aid, sc_els)
        ver = _screen_version(sc)

        for plat in target_plats:
            sc_locs = [l for l in locators_by_screen.get(sc.id, []) if l.platform == plat]
            by_val = {l.value: l for l in sc_locs if l.value}
            by_key = {l.element_key: l for l in sc_locs if l.element_key}

            if aid in by_val:
                existing = by_val[aid]
                # A newer, project-scoped developer document can restore a matching
                # developer row whose status was corrupted by runtime diagnostics.
                # Never refresh Figma rows or rows already superseded by a higher source.
                if existing.source == SOURCE and existing.provenance_status not in {
                    "superseded_by_figma", "superseded_by_developer", "not_in_app",
                    "retired_not_in_current_doc", "removed_in_figma",
                }:
                    element_node = matched_el.figma_component_node if matched_el else None
                    node_matches = not (
                        existing.figma_element_node_id
                        and element_node
                        and existing.figma_element_node_id != element_node
                    )
                    prior_notes = existing.notes or ""
                    try:
                        prior_payload = json.loads(prior_notes)
                    except (TypeError, json.JSONDecodeError):
                        prior_payload = {}
                    document_changed = (
                        str(prior_payload.get("doc_sha256") or "") != parsed["sha256"]
                        or str(prior_payload.get("doc_name") or "") != parsed["filename"]
                    )
                    needs_refresh = (
                        existing.verification_status not in {"developer_provided", "verified", "mapped", "imported"}
                        or existing.provenance_status != PROV
                        or existing.strategy != PLATFORM_STRATEGY.get(plat, "ID")
                        or document_changed
                    )
                    if node_matches and needs_refresh:
                        refresh_info = {
                            **row,
                            "platform": plat,
                            "screen_id": sc.id,
                            "screen_name": sc.name,
                            "screen_match_method": res["method"],
                            "locator_id": existing.id,
                            "previous_status": existing.verification_status,
                            "previous_provenance": existing.provenance_status,
                            "status": "refreshed_developer_provided" if apply else "would_refresh_developer_provided",
                        }
                        if apply:
                            notes_payload = {
                                "label": LABEL,
                                "resolution_source": RESOLUTION_SOURCE,
                                "doc_name": parsed["filename"],
                                "doc_sha256": parsed["sha256"],
                                "sheet_name": parsed["sheet_name"],
                                "excel_row": row["row_number"],
                                "excel_screen": xl_scr,
                                "excel_element": xl_el,
                                "screen_match_method": res["method"],
                                "screen_match_evidence": res["evidence"],
                                "element_match_reason": el_reason,
                                "previous_mapping_notes": prior_notes,
                            }
                            existing.strategy = PLATFORM_STRATEGY.get(plat, "ID")
                            existing.verification_status = STATUS
                            existing.provenance_status = PROV
                            existing.figma_screen_node_id = existing.figma_screen_node_id or sc.figma_node_id
                            existing.figma_element_node_id = existing.figma_element_node_id or element_node
                            existing.figma_element_name = existing.figma_element_name or (matched_el.name if matched_el else xl_el)
                            existing.notes = json.dumps(notes_payload, ensure_ascii=False)
                            affected_screen_ids.add(sc.id)
                        refreshed_records.append(refresh_info)
                matched_records.append({
                    **row,
                    "platform": plat,
                    "screen_id": sc.id,
                    "screen_name": sc.name,
                    "screen_match_method": res["method"],
                    "locator_id": existing.id,
                    "existing_source": existing.source,
                    "existing_provenance": existing.provenance_status,
                    "status": "matched",
                })
                continue

            # Check conflict: same element_key or same figma_element_node_id on this screen has a DIFFERENT value
            conflict_loc = by_key.get(aid)
            if conflict_loc is None and matched_el and matched_el.figma_component_node:
                for l in sc_locs:
                    if l.figma_element_node_id == matched_el.figma_component_node and l.value != aid:
                        conflict_loc = l
                        break
            if conflict_loc is not None and conflict_loc.source == "figma_extract":
                conflicting_records.append({
                    **row,
                    "platform": plat,
                    "screen_id": sc.id,
                    "screen_name": sc.name,
                    "locator_id": conflict_loc.id,
                    "figma_value": conflict_loc.value,
                    "excel_value": aid,
                    "reason": "Conflicts with existing Figma-authoritative locator on same element; Figma preserved",
                })
                continue

            # Missing in DB for this (screen, platform) -> insert as developer_provided (NEVER figma_authoritative)
            rec_info = {
                **row,
                "platform": plat,
                "screen_id": sc.id,
                "screen_name": sc.name,
                "screen_node_id": sc.figma_node_id,
                "screen_match_method": res["method"],
                "screen_match_evidence": res["evidence"],
                "figma_element_node_id": matched_el.figma_component_node if matched_el else None,
                "element_match_reason": el_reason,
                "source": SOURCE,
                "provenance_status": PROV,
                "verification_status": STATUS,
                "status": "inserted" if apply else "missing_would_insert",
            }
            if apply:
                notes_payload = {
                    "label": LABEL,
                    "resolution_source": RESOLUTION_SOURCE,
                    "doc_name": parsed["filename"],
                    "doc_sha256": parsed["sha256"],
                    "sheet_name": parsed["sheet_name"],
                    "excel_row": row["row_number"],
                    "excel_screen": xl_scr,
                    "excel_element": xl_el,
                    "screen_match_method": res["method"],
                    "screen_match_evidence": res["evidence"],
                    "element_match_reason": el_reason,
                }
                new_loc = Locator(
                    project_id=project_id,
                    screen_id=sc.id,
                    element_key=aid,
                    platform=plat,
                    strategy=PLATFORM_STRATEGY.get(plat, "ID"),
                    value=aid,
                    screen_state=sc.name,
                    verification_status=STATUS,
                    source=SOURCE,
                    figma_file_key=ver.file_key if ver else None,
                    figma_version_id=ver.id if ver else None,
                    figma_screen_node_id=sc.figma_node_id,
                    figma_element_node_id=matched_el.figma_component_node if matched_el else None,
                    figma_element_name=matched_el.name if matched_el else xl_el,
                    provenance_status=PROV,
                    notes=json.dumps(notes_payload, ensure_ascii=False),
                )
                db.add(new_loc)
                db.flush()
                locators_by_screen.setdefault(sc.id, []).append(new_loc)
                rec_info["locator_id"] = new_loc.id
                affected_screen_ids.add(sc.id)
            inserted_records.append(rec_info)

    # Record versioned KnowledgeRecord for the imported Excel document
    kb_record_id: int | None = None
    if apply:
        ensure_locator_priority_kb_rule(db)
        kb_key = f"dev-excel:{project_id}:{parsed['sha256'][:12]}"
        kb = db.scalar(
            select(KnowledgeRecord).where(
                KnowledgeRecord.project_id == project_id,
                KnowledgeRecord.seed_key == kb_key,
            )
        )
        summary_text = (
            f"Excel developer locator reconciliation ({parsed['filename']}, sha256={parsed['sha256'][:12]}): "
            f"{parsed['total_mappings']} mappings, {parsed['unique_ids']} unique IDs, {parsed['unique_screens']} screens; "
            f"matched={len(matched_records)}, inserted={len(inserted_records)}, "
            f"conflicting={len(conflicting_records)}, unresolved={len(unresolved_records)}."
        )
        meta_json = json.dumps({
            "kind": "developer_excel_reconciliation",
            "filename": parsed["filename"],
            "sha256": parsed["sha256"],
            "total_mappings": parsed["total_mappings"],
            "unique_ids": parsed["unique_ids"],
            "unique_screens": parsed["unique_screens"],
            "matched": len(matched_records),
            "inserted": len(inserted_records),
            "conflicting": len(conflicting_records),
            "unresolved": len(unresolved_records),
            "actor": actor,
            "reconciled_at": _utcnow().isoformat(),
        }, ensure_ascii=False)
        if kb is None:
            kb = KnowledgeRecord(
                project_id=project_id,
                scope="project",
                source=f"developer_excel:{parsed['filename']}"[:1024],
                version="1",
                category="Developer Locator Document",
                kb_category=KB_CATEGORY,
                title=f"Developer Excel Locator Map — {parsed['filename']}"[:512],
                body=summary_text,
                summary=(
                    f"{parsed['total_mappings']} mappings, {parsed['unique_ids']} unique IDs, "
                    f"{parsed['unique_screens']} screens"
                )[:512],
                approval_status="approved",
                confidence=1.0,
                seed_key=kb_key[:512],
                evidence_json=meta_json,
                applicability_json=json.dumps({"kind": "developer_excel_reconciliation", "project_id": project_id}),
                revalidation_status="current",
            )
            db.add(kb)
            db.flush()
        else:
            kb.body = summary_text
            kb.evidence_json = meta_json
        kb_record_id = kb.id
        db.commit()

    # Automatically update affected test cases and regenerate affected scripts
    post_update: dict[str, Any] = {"affected_case_ids": [], "scripts_regenerated": 0}
    if apply and update_cases_and_scripts and affected_screen_ids:
        from app.services.automation_eligibility import recalculate_project_eligibility
        from app.services.navigation_completeness import apply_nav_path_rule, refresh_approved_nav_text
        from app.services.script_generator import generate_scripts
        from app.services.test_case_sequence import apply_sequence_rule

        affected_screens = [db.get(Screen, sid) for sid in sorted(affected_screen_ids)]
        affected_names = {s.name for s in affected_screens if s}
        affected_codes = {_extract_code(n) for n in affected_names if _extract_code(n)}

        all_cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
        prior_approvals = {tc.case_id: tc.approval_status for tc in all_cases}
        affected_case_ids: list[str] = []
        for tc in all_cases:
            ref = f"{tc.figma_reference or ''} {tc.module or ''} {tc.title or ''} {tc.steps or ''}"
            if any(n in ref for n in affected_names) or any(c and c in ref for c in affected_codes):
                affected_case_ids.append(tc.case_id)

        apply_nav_path_rule(db, project_id, platform="android")
        apply_sequence_rule(db, project_id)
        if affected_case_ids:
            refresh_approved_nav_text(db, project_id, platform="android", actor=actor, case_ids=affected_case_ids)
        # Preserve existing approved statuses across reconciliation updates
        for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all():
            if prior_approvals.get(tc.case_id) == "approved" and tc.approval_status != "approved":
                tc.approval_status = "approved"
        recalculate_project_eligibility(db, project_id)
        db.commit()

        regen_count = 0
        if affected_case_ids:
            for plat in platforms:
                scripts = generate_scripts(db, project_id=project_id, platform=plat, case_ids=affected_case_ids)
                regen_count += len(scripts)
            recalculate_project_eligibility(db, project_id)
            db.commit()

        post_update = {
            "affected_screen_ids": sorted(affected_screen_ids),
            "affected_screen_names": sorted(affected_names),
            "affected_case_ids": sorted(affected_case_ids),
            "scripts_regenerated": regen_count,
        }

    # Summarize screen alias resolutions for reporting
    alias_summary = [
        {
            "excel_screen": xl_scr,
            "resolved_screen_id": r["screen"].id if r["screen"] else None,
            "resolved_screen_name": r["screen"].name if r["screen"] else None,
            "method": r["method"],
            "confidence": r["confidence"],
            "evidence": r["evidence"],
            "row_count": len(rows_by_excel_screen[xl_scr]),
        }
        for xl_scr, r in sorted(screen_resolutions.items())
    ]

    return {
        "project_id": project_id,
        "filename": parsed["filename"],
        "sha256": parsed["sha256"],
        "applied": apply,
        "kb_record_id": kb_record_id,
        "totals": {
            "source_mappings": parsed["total_mappings"],
            "unique_ids": parsed["unique_ids"],
            "source_screens": parsed["unique_screens"],
            "matched_existing": len(matched_records),
            "refreshed_developer_provided": len(refreshed_records),
            "inserted_developer_provided": len(inserted_records),
            "conflicting": len(conflicting_records),
            "unresolved": len(unresolved_records),
        },
        "screen_alias_resolutions": alias_summary,
        "refreshed": refreshed_records,
        "inserted": inserted_records,
        "conflicting": conflicting_records,
        "unresolved": unresolved_records,
        "post_update": post_update,
    }
