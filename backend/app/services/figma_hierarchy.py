"""Project -> Module -> Flow -> Screen/State hierarchy builder & Automation ID review service.

All counts are computed directly from live SQLite/PostgreSQL records using bulk GROUP BY
aggregations (zero N+1 queries, zero fabricated metrics, zero AI tokens).
"""
from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models import Element, Locator, NavFlow, QAClarification, Screen, TestCase
from app.services.screen_naming import read_naming_from_fingerprint

VALID_REVIEW_DECISIONS = {"approved", "change_requested", "removed", "needs_clarification"}


def _parse_fp(raw: str | None) -> dict[str, Any]:
    try:
        data = json.loads(raw or "{}")
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def build_project_hierarchy(db: Session, project_id: int) -> dict[str, Any]:
    """Return Project -> Module -> Flow -> Screen/State hierarchy with accurate DB counts at every level."""
    screens = list(
        db.scalars(
            select(Screen)
            .where(Screen.project_id == project_id)
            .order_by(
                Screen.flow_order.asc().nullslast(),
                Screen.screen_order.asc().nullslast(),
                Screen.id.asc(),
            )
        ).all()
    )

    elem_counts = {
        sid: int(cnt)
        for sid, cnt in db.execute(
            select(Element.screen_id, func.count(Element.id))
            .where(Element.project_id == project_id)
            .group_by(Element.screen_id)
        ).all()
        if sid is not None
    }
    loc_counts = {
        sid: int(cnt)
        for sid, cnt in db.execute(
            select(Locator.screen_id, func.count(Locator.id))
            .where(Locator.project_id == project_id)
            .group_by(Locator.screen_id)
        ).all()
        if sid is not None
    }
    verified_loc_counts = {
        sid: int(cnt)
        for sid, cnt in db.execute(
            select(Locator.screen_id, func.count(Locator.id))
            .where(Locator.project_id == project_id, Locator.verification_status == "verified")
            .group_by(Locator.screen_id)
        ).all()
        if sid is not None
    }
    case_counts = {
        sid: int(cnt)
        for sid, cnt in db.execute(
            select(TestCase.screen_id, func.count(TestCase.id))
            .where(TestCase.project_id == project_id)
            .group_by(TestCase.screen_id)
        ).all()
        if sid is not None
    }
    approved_case_counts = {
        sid: int(cnt)
        for sid, cnt in db.execute(
            select(TestCase.screen_id, func.count(TestCase.id))
            .where(TestCase.project_id == project_id, TestCase.approval_status == "approved")
            .group_by(TestCase.screen_id)
        ).all()
        if sid is not None
    }
    nav_out_counts = {
        sid: int(cnt)
        for sid, cnt in db.execute(
            select(NavFlow.from_screen_id, func.count(NavFlow.id))
            .where(NavFlow.project_id == project_id)
            .group_by(NavFlow.from_screen_id)
        ).all()
        if sid is not None
    }

    modules_map: dict[str, dict[str, Any]] = {}
    for sc in screens:
        fp = _parse_fp(sc.fingerprint)
        naming = read_naming_from_fingerprint(sc.fingerprint)
        mod_name = sc.module_name or fp.get("module_name") or naming.get("page_name") or "Default Module"
        mod_node_id = sc.module_node_id or fp.get("module_node_id")
        mod_key = str(mod_node_id or mod_name)

        flow_name = sc.flow_name or fp.get("flow_name") or naming.get("functional_module") or "Unassigned Flow"
        flow_node_id = sc.flow_node_id or fp.get("flow_node_id")
        flow_order = sc.flow_order if sc.flow_order is not None else fp.get("flow_order")
        flow_key = str(flow_node_id or flow_name)

        ec = elem_counts.get(sc.id, 0)
        lc = loc_counts.get(sc.id, 0)
        vlc = verified_loc_counts.get(sc.id, 0)
        tc = case_counts.get(sc.id, 0)
        atc = approved_case_counts.get(sc.id, 0)
        nc = nav_out_counts.get(sc.id, 0)

        mod_entry = modules_map.setdefault(
            mod_key,
            {
                "module_key": mod_key,
                "module_name": mod_name,
                "module_node_id": mod_node_id,
                "flows": {},
                "flow_count": 0,
                "screen_count": 0,
                "element_count": 0,
                "locator_count": 0,
                "verified_locator_count": 0,
                "test_case_count": 0,
                "approved_case_count": 0,
            },
        )
        flow_entry = mod_entry["flows"].setdefault(
            flow_key,
            {
                "flow_key": flow_key,
                "flow_name": flow_name,
                "flow_node_id": flow_node_id,
                "flow_order": flow_order if flow_order is not None else 999,
                "release_tag": fp.get("release_tag"),
                "screens": [],
                "screen_count": 0,
                "element_count": 0,
                "locator_count": 0,
                "verified_locator_count": 0,
                "test_case_count": 0,
                "approved_case_count": 0,
            },
        )

        flow_entry["screens"].append(
            {
                "id": sc.id,
                "screen_code": sc.screen_code,
                "figma_node_id": sc.figma_node_id,
                "viewport_node_id": fp.get("viewport_node_id"),
                "name": sc.name,
                "original_name": naming.get("original_name") or sc.name,
                "display_name": naming.get("display_name") or sc.name,
                "functional_module": naming.get("functional_module"),
                "module_status": naming.get("module_status"),
                "screen_order": sc.screen_order if sc.screen_order is not None else fp.get("screen_order"),
                "has_design_notes": bool(sc.design_notes),
                "design_notes": sc.design_notes,
                "element_count": ec,
                "locator_count": lc,
                "verified_locator_count": vlc,
                "test_case_count": tc,
                "approved_case_count": atc,
                "nav_out_count": nc,
                "needs_revalidation": bool(fp.get("needs_revalidation")),
            }
        )
        for target in (flow_entry, mod_entry):
            target["screen_count"] += 1
            target["element_count"] += ec
            target["locator_count"] += lc
            target["verified_locator_count"] += vlc
            target["test_case_count"] += tc
            target["approved_case_count"] += atc

    modules_out: list[dict[str, Any]] = []
    total_flows = 0
    for mod in modules_map.values():
        flows_list = sorted(mod["flows"].values(), key=lambda f: (f["flow_order"], f["flow_name"]))
        mod["flows"] = flows_list
        mod["flow_count"] = len(flows_list)
        total_flows += len(flows_list)
        modules_out.append(mod)

    return {
        "project_id": project_id,
        "summary": {
            "module_count": len(modules_out),
            "flow_count": total_flows,
            "screen_count": len(screens),
            "element_count": sum(elem_counts.values()),
            "locator_count": sum(loc_counts.values()),
            "verified_locator_count": sum(verified_loc_counts.values()),
            "test_case_count": sum(case_counts.values()),
            "approved_case_count": sum(approved_case_counts.values()),
        },
        "modules": modules_out,
    }


def _lifecycle_stage(loc: Locator) -> str:
    """Distinguish proposed, implemented (Figma/dev), and runtime-verified locators honestly."""
    if loc.verification_status == "verified" and loc.last_verified_at is not None:
        return "runtime_verified"
    if loc.source in {
        "figma_extracted",
        "figma_sync",
        "figma_export",
        "developer_provided",
        "source_code",
    } or loc.verification_status in {
        "figma_extracted",
        "developer_provided",
    }:
        return "implemented_unverified"
    return "proposed"


def build_automation_id_review(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
) -> dict[str, Any]:
    """Return Automation ID review table supporting Gabriel's Dev Mode annotation workflow."""
    screens_by_id = {
        s.id: s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
    }
    locators = list(
        db.scalars(
            select(Locator)
            .where(Locator.project_id == project_id, Locator.platform == platform)
            .order_by(Locator.screen_id.asc().nullslast(), Locator.element_key.asc(), Locator.id.asc())
        ).all()
    )

    # Track legitimate reuse across mutually exclusive screen states vs same-screen duplicates
    value_to_screens: dict[str, set[int]] = {}
    same_screen_counts: dict[tuple[int | None, str], int] = {}
    for loc in locators:
        val = (loc.value or "").strip()
        if not val:
            continue
        if loc.screen_id is not None:
            value_to_screens.setdefault(val, set()).add(loc.screen_id)
        same_screen_counts[(loc.screen_id, val)] = same_screen_counts.get((loc.screen_id, val), 0) + 1

    items: list[dict[str, Any]] = []
    decision_counts = {
        "approved": 0,
        "change_requested": 0,
        "removed": 0,
        "needs_clarification": 0,
        "pending_review": 0,
    }
    stage_counts = {"proposed": 0, "implemented_unverified": 0, "runtime_verified": 0}
    same_screen_dups = 0

    for loc in locators:
        sc = screens_by_id.get(loc.screen_id) if loc.screen_id is not None else None
        val = (loc.value or "").strip()
        shared_ids = sorted(value_to_screens.get(val, set()))
        is_same_screen_dup = same_screen_counts.get((loc.screen_id, val), 0) > 1
        if is_same_screen_dup:
            same_screen_dups += 1
        stage = _lifecycle_stage(loc)
        stage_counts[stage] += 1
        rstatus = loc.review_status or "pending_review"
        decision_counts[rstatus if rstatus in decision_counts else "pending_review"] += 1

        items.append(
            {
                "locator_id": loc.id,
                "screen_id": loc.screen_id,
                "screen_name": sc.name if sc else loc.screen_state,
                "screen_code": sc.screen_code if sc else None,
                "module_name": sc.module_name if sc else None,
                "flow_name": sc.flow_name if sc else None,
                "flow_order": sc.flow_order if sc else None,
                "screen_order": sc.screen_order if sc else None,
                "element_key": loc.element_key,
                "figma_element_name": loc.figma_element_name,
                "figma_element_node_id": loc.figma_element_node_id,
                "figma_screen_node_id": loc.figma_screen_node_id,
                "automation_id": val,
                "strategy": loc.strategy,
                "platform": loc.platform,
                "source": loc.source,
                "provenance_status": loc.provenance_status,
                "verification_status": loc.verification_status,
                "lifecycle_stage": stage,
                "shared_across_screens": len(shared_ids) > 1,
                "shared_screen_count": len(shared_ids),
                "same_screen_duplicate": is_same_screen_dup,
                "review_status": loc.review_status or "pending_review",
                "review_replacement_id": loc.review_replacement_id,
                "review_notes": loc.review_notes,
                "reviewed_by": loc.reviewed_by,
                "reviewed_at": loc.reviewed_at.isoformat() if loc.reviewed_at else None,
            }
        )

    # Sort items in exact Figma visual order (module -> flow_order -> screen_order -> element_key)
    items.sort(
        key=lambda r: (
            r["flow_order"] if r["flow_order"] is not None else 999,
            r["screen_order"] if r["screen_order"] is not None else 999,
            r["screen_name"] or "",
            r["automation_id"],
        )
    )

    return {
        "project_id": project_id,
        "platform": platform,
        "summary": {
            "total": len(items),
            "unique_ids": len(value_to_screens),
            "shared_across_screens": sum(1 for sids in value_to_screens.values() if len(sids) > 1),
            "same_screen_duplicates": same_screen_dups,
            **decision_counts,
            **stage_counts,
        },
        "items": items,
    }


def apply_automation_id_feedback(
    db: Session,
    project_id: int,
    feedback_items: list[dict[str, Any]],
    *,
    actor: str,
) -> dict[str, Any]:
    """Persist Gabriel/Dev spreadsheet review feedback without fabricating runtime verification."""
    now = datetime.now(timezone.utc)
    updated = 0
    clarifications_created = 0
    errors: list[dict[str, Any]] = []

    for item in feedback_items:
        loc_id = int(item["locator_id"])
        decision = str(item.get("decision") or "").strip().lower()
        if decision not in VALID_REVIEW_DECISIONS:
            errors.append({"locator_id": loc_id, "error": f"Invalid decision '{decision}'"})
            continue
        loc = db.get(Locator, loc_id)
        if not loc or loc.project_id != project_id:
            errors.append({"locator_id": loc_id, "error": "Locator not found in active project"})
            continue
        replacement_id = (item.get("replacement_id") or "").strip() or None
        if decision == "change_requested" and not replacement_id:
            errors.append(
                {"locator_id": loc_id, "error": "replacement_id is required when decision is change_requested"}
            )
            continue

        loc.review_status = decision
        loc.review_replacement_id = replacement_id if decision == "change_requested" else None
        loc.review_notes = (item.get("notes") or "").strip() or None
        loc.reviewed_by = actor
        loc.reviewed_at = now
        updated += 1

        if decision == "needs_clarification" and item.get("create_clarification", False):
            qkey = f"auto-id-review:{loc.id}"
            existing_q = db.scalar(
                select(QAClarification).where(
                    QAClarification.project_id == project_id,
                    QAClarification.question_key == qkey,
                )
            )
            if not existing_q:
                sc = db.get(Screen, loc.screen_id) if loc.screen_id else None
                db.add(
                    QAClarification(
                        project_id=project_id,
                        question_key=qkey,
                        module=(sc.flow_name or sc.module_name) if sc else None,
                        category="locator_review",
                        priority="high",
                        status="open",
                        screen_id=loc.screen_id,
                        figma_node_id=loc.figma_element_node_id or loc.figma_screen_node_id,
                        question=f"Clarify Automation ID '{loc.value}' on screen '{sc.name if sc else loc.screen_state}'",
                        reason=loc.review_notes or "Flagged during Automation ID review.",
                        evidence_json=json.dumps(
                            {
                                "locator_id": loc.id,
                                "automation_id": loc.value,
                                "element_name": loc.figma_element_name,
                                "element_node_id": loc.figma_element_node_id,
                            },
                            ensure_ascii=False,
                        ),
                    )
                )
                clarifications_created += 1

    db.commit()
    return {
        "updated": updated,
        "clarifications_created": clarifications_created,
        "errors": errors,
    }


def export_automation_id_review_csv(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
) -> str:
    """Export Automation ID review table as UTF-8 CSV for spreadsheet review."""
    report = build_automation_id_review(db, project_id, platform=platform)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Locator ID",
            "Module",
            "Flow",
            "Screen",
            "Figma Element Name",
            "Element Node ID",
            "Automation ID (Figma)",
            "Lifecycle Stage",
            "Shared Across Screens",
            "Same-Screen Duplicate",
            "Review Decision (approved / change_requested / removed / needs_clarification)",
            "Replacement ID",
            "Review Notes",
            "Reviewed By",
        ]
    )
    for r in report["items"]:
        writer.writerow(
            [
                r["locator_id"],
                r["module_name"] or "",
                r["flow_name"] or "",
                r["screen_name"] or "",
                r["figma_element_name"] or r["element_key"] or "",
                r["figma_element_node_id"] or "",
                r["automation_id"],
                r["lifecycle_stage"],
                "Yes" if r["shared_across_screens"] else "No",
                "Yes" if r["same_screen_duplicate"] else "No",
                r["review_status"],
                r["review_replacement_id"] or "",
                r["review_notes"] or "",
                r["reviewed_by"] or "",
            ]
        )
    return buf.getvalue()


_SCREEN_CODE_PREFIX_RE = __import__("re").compile(r"^([A-Z]{2,3}_\d{2}[A-Z]?(?:\.\d+)?)")


def _extract_screen_code_hint(value: str | None) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    m = _SCREEN_CODE_PREFIX_RE.match(text.replace(" ", "_"))
    return m.group(1).upper() if m else None


def parse_automation_id_workbook(file_bytes: bytes, filename: str) -> list[dict[str, Any]]:
    """Parse an Automation ID reference workbook (.xlsm / .xlsx / .csv) deterministically (0 AI)."""
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    raw_rows: list[tuple[Any, ...]] = []

    if ext in {".xlsx", ".xlsm", ".xltx", ".xltm"}:
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True, read_only=True)
        try:
            sheet_name = (
                "Automation IDs"
                if "Automation IDs" in wb.sheetnames
                else wb.sheetnames[0]
            )
            ws = wb[sheet_name]
            raw_rows = [tuple(r) for r in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
    elif ext == ".csv":
        decoded = file_bytes.decode("utf-8-sig", errors="replace")
        raw_rows = [tuple(r) for r in csv.reader(io.StringIO(decoded))]
    else:
        raise ValueError(f"Unsupported file format '{ext or 'unknown'}'. Upload .xlsm, .xlsx, or .csv.")

    if not raw_rows:
        return []

    headers = [str(h or "").strip().lower() for h in raw_rows[0]]

    def _find_col(*candidates: str) -> int | None:
        for idx, h in enumerate(headers):
            for cand in candidates:
                if cand == h or cand in h:
                    return idx
        return None

    col_screen = _find_col("screen name", "screen")
    col_code = _find_col("screen code", "code")
    col_elem = _find_col("testable element", "element name", "element")
    col_aid = _find_col("automation id", "automation_id", "locator", "testid")
    col_node = _find_col("figma node", "node id", "node_id")
    col_resp = _find_col("dev response", "dev repsonse", "response", "notes")

    if col_aid is None or (col_screen is None and col_code is None):
        raise ValueError(
            "Workbook must include 'Screen name' (or 'Screen code') and 'Automation ID' columns."
        )

    parsed: list[dict[str, Any]] = []
    for row_num, row in enumerate(raw_rows[1:], start=2):
        def _cell(cidx: int | None) -> str:
            if cidx is None or cidx >= len(row):
                return ""
            val = row[cidx]
            return str(val).strip() if val is not None else ""

        screen_name = _cell(col_screen)
        screen_code = _cell(col_code) or _extract_screen_code_hint(screen_name) or ""
        element_name = _cell(col_elem)
        automation_id = _cell(col_aid)
        node_id = _cell(col_node)
        dev_response = _cell(col_resp)
        if not (screen_name or screen_code or automation_id):
            continue
        parsed.append(
            {
                "row_number": row_num,
                "screen_name": screen_name,
                "screen_code": screen_code,
                "element_name": element_name,
                "automation_id": automation_id,
                "figma_node_id": node_id or None,
                "dev_response": dev_response or None,
            }
        )
    return parsed


def reconcile_automation_ids_with_workbook(
    db: Session,
    project_id: int,
    expected_rows: list[dict[str, Any]],
    *,
    platform: str = "android",
) -> dict[str, Any]:
    """Deterministic screen-wise reconciliation without global ID deduplication or ID fabrication."""
    from collections import Counter, defaultdict

    screens = list(
        db.scalars(
            select(Screen)
            .where(Screen.project_id == project_id)
            .order_by(
                Screen.flow_order.asc().nullslast(),
                Screen.screen_order.asc().nullslast(),
                Screen.id.asc(),
            )
        ).all()
    )
    locators = list(
        db.scalars(
            select(Locator)
            .where(Locator.project_id == project_id, Locator.platform == platform)
            .order_by(Locator.screen_id.asc().nullslast(), Locator.id.asc())
        ).all()
    )

    sc_by_id = {s.id: s for s in screens}
    sc_by_name: dict[str, Screen] = {}
    sc_by_node: dict[str, Screen] = {}
    sc_by_code: dict[str, list[Screen]] = defaultdict(list)
    for s in screens:
        if s.name:
            sc_by_name.setdefault(s.name.strip().lower(), s)
        if s.figma_node_id:
            sc_by_node[s.figma_node_id.strip()] = s
        hint = _extract_screen_code_hint(s.name) or (s.screen_code or "").strip().upper()
        if hint:
            sc_by_code[hint].append(s)

    # Group expected rows by canonical screen key (preferring matched Figma Screen id, else normalized name)
    expected_by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
    key_to_screen: dict[str, Screen | None] = {}
    key_to_match_method: dict[str, str] = {}
    key_to_naming_mismatch: dict[str, str | None] = {}

    for row in expected_rows:
        sname = (row.get("screen_name") or "").strip()
        scode = (row.get("screen_code") or _extract_screen_code_hint(sname) or "").strip().upper()
        snode = (row.get("figma_node_id") or "").strip()

        matched_sc: Screen | None = None
        match_method = "unmatched"
        naming_note: str | None = None

        if snode and snode in sc_by_node:
            matched_sc = sc_by_node[snode]
            match_method = "figma_node_id"
            if sname and (matched_sc.name or "").strip().lower() != sname.lower():
                naming_note = f"Excel name '{sname}' differs from Figma name '{matched_sc.name}'"
        elif sname and sname.lower() in sc_by_name:
            matched_sc = sc_by_name[sname.lower()]
            match_method = "exact_screen_name"
        elif scode and sc_by_code.get(scode):
            cand = sc_by_code[scode][0]
            matched_sc = cand
            match_method = "screen_code"
            if sname and (cand.name or "").strip().lower() != sname.lower():
                naming_note = f"Matched by code {scode}: Excel '{sname}' vs Figma '{cand.name}'"

        skey = f"screen:{matched_sc.id}" if matched_sc else f"excel:{sname or scode or row.get('row_number')}"
        key_to_screen[skey] = matched_sc
        key_to_match_method[skey] = match_method
        if naming_note:
            key_to_naming_mismatch[skey] = naming_note
        expected_by_key[skey].append(row)

    # Group fetched locators by screen (preserve every screen-specific occurrence!)
    fetched_by_screen_id: dict[int, list[Locator]] = defaultdict(list)
    unlinked_locators: list[Locator] = []
    id_to_screen_names: dict[str, set[str]] = defaultdict(set)
    for loc in locators:
        val = (loc.value or "").strip()
        if loc.screen_id is not None and loc.screen_id in sc_by_id:
            fetched_by_screen_id[loc.screen_id].append(loc)
            if val:
                id_to_screen_names[val].add(sc_by_id[loc.screen_id].name or sc_by_id[loc.screen_id].screen_code)
            skey = f"screen:{loc.screen_id}"
            key_to_screen.setdefault(skey, sc_by_id[loc.screen_id])
            key_to_match_method.setdefault(skey, "figma_only_extra")
        else:
            unlinked_locators.append(loc)

    # Also include unannotated screens belonging to modules that contain annotated screens (e.g., ON_06C, ON_02G)
    annotated_modules = {
        sc.module_name
        for sc in (key_to_screen.get(k) for k in key_to_screen)
        if sc is not None and sc.module_name
    }
    for s in screens:
        if s.module_name and s.module_name in annotated_modules:
            skey = f"screen:{s.id}"
            key_to_screen.setdefault(skey, s)
            key_to_match_method.setdefault(skey, "unannotated_in_annotated_module")

    # Build screen-wise reconciliation rows
    screen_rows: list[dict[str, Any]] = []
    expected_unique: set[str] = set()
    fetched_unique: set[str] = set()
    total_same_screen_dups = 0
    flow_totals: dict[str, dict[str, int]] = defaultdict(
        lambda: {"expected": 0, "fetched": 0, "matched": 0, "missing": 0, "extra": 0, "screens": 0}
    )

    for skey in sorted(
        key_to_screen.keys(),
        key=lambda k: (
            key_to_screen[k].flow_order if key_to_screen[k] and key_to_screen[k].flow_order is not None else 999,
            key_to_screen[k].screen_order if key_to_screen[k] and key_to_screen[k].screen_order is not None else 999,
            (key_to_screen[k].name if key_to_screen[k] else k) or "",
        ),
    ):
        sc = key_to_screen[skey]
        exp_items = expected_by_key.get(skey, [])
        fet_items = fetched_by_screen_id.get(sc.id, []) if sc else []

        exp_ids = [(r.get("automation_id") or "").strip() for r in exp_items if (r.get("automation_id") or "").strip()]
        fet_ids = [(l.value or "").strip() for l in fet_items if (l.value or "").strip()]

        for aid in exp_ids:
            expected_unique.add(aid)
        for aid in fet_ids:
            fetched_unique.add(aid)

        exp_counter = Counter(exp_ids)
        fet_counter = Counter(fet_ids)
        matched_count = sum((exp_counter & fet_counter).values())

        # Same-screen duplicates in fetched Figma annotations
        same_dups = sorted(aid for aid, cnt in fet_counter.items() if cnt > 1)
        total_same_screen_dups += sum(cnt - 1 for cnt in fet_counter.values() if cnt > 1)

        # Missing & extra IDs with metadata
        missing_counter = exp_counter - fet_counter
        extra_counter = fet_counter - exp_counter

        missing_details: list[dict[str, Any]] = []
        rem_missing = Counter(missing_counter)
        for r in exp_items:
            aid = (r.get("automation_id") or "").strip()
            if aid and rem_missing[aid] > 0:
                rem_missing[aid] -= 1
                missing_details.append(
                    {
                        "automation_id": aid,
                        "element_name": r.get("element_name") or "",
                        "reason": (
                            "Screen not found in Figma"
                            if sc is None
                            else "Dev Mode Automation ID annotation missing in live Figma node"
                        ),
                    }
                )

        extra_details: list[dict[str, Any]] = []
        rem_extra = Counter(extra_counter)
        for l in fet_items:
            aid = (l.value or "").strip()
            if aid and rem_extra[aid] > 0:
                rem_extra[aid] -= 1
                extra_details.append(
                    {
                        "automation_id": aid,
                        "element_name": l.figma_element_name or l.element_key or "",
                        "element_node_id": l.figma_element_node_id,
                    }
                )

        mismatch_reasons: list[str] = []
        if sc is None:
            mismatch_reasons.append("Screen present in workbook but absent in fetched Figma screens")
        if key_to_naming_mismatch.get(skey):
            mismatch_reasons.append(str(key_to_naming_mismatch[skey]))
        if missing_details and sc is not None:
            mismatch_reasons.append(
                f"{len(missing_details)} ID(s) missing Dev Mode annotation in live Figma: "
                + ", ".join(m["automation_id"] for m in missing_details)
            )
        if extra_details:
            mismatch_reasons.append(
                f"{len(extra_details)} additional ID(s) in Figma not listed in workbook: "
                + ", ".join(e["automation_id"] for e in extra_details)
            )
        if same_dups:
            mismatch_reasons.append(f"Same-screen duplicate ID(s): {', '.join(same_dups)}")

        if len(exp_ids) == 0 and len(fet_ids) == 0:
            row_status = "unannotated_no_entries"
        elif sc is None:
            row_status = "screen_missing_in_figma"
        elif missing_details and extra_details:
            row_status = "mismatch"
        elif missing_details:
            row_status = "missing_in_figma"
        elif extra_details:
            row_status = "extra_in_figma"
        elif mismatch_reasons:
            row_status = "naming_mismatch"
        else:
            row_status = "exact_match"

        flow_label = (sc.flow_name if sc else None) or "Unmapped Flow"
        ft = flow_totals[flow_label]
        ft["screens"] += 1
        ft["expected"] += len(exp_ids)
        ft["fetched"] += len(fet_ids)
        ft["matched"] += matched_count
        ft["missing"] += len(missing_details)
        ft["extra"] += len(extra_details)

        screen_rows.append(
            {
                "screen_id": sc.id if sc else None,
                "screen_name": (sc.name if sc else None) or (exp_items[0].get("screen_name") if exp_items else ""),
                "screen_code": (sc.screen_code if sc else None) or (exp_items[0].get("screen_code") if exp_items else ""),
                "figma_node_id": sc.figma_node_id if sc else None,
                "module_name": sc.module_name if sc else None,
                "flow_name": sc.flow_name if sc else None,
                "match_method": key_to_match_method.get(skey),
                "expected_count": len(exp_ids),
                "fetched_count": len(fet_ids),
                "matched_count": matched_count,
                "missing_count": len(missing_details),
                "extra_count": len(extra_details),
                "missing_ids": missing_details,
                "extra_ids": extra_details,
                "same_screen_duplicates": same_dups,
                "mismatch_reasons": mismatch_reasons,
                "status": row_status,
            }
        )

    reused_ids = [
        {"automation_id": aid, "screen_count": len(snames), "screens": sorted(snames)}
        for aid, snames in sorted(id_to_screen_names.items())
        if len(snames) > 1
    ]

    annotated_expected = sum(1 for r in screen_rows if r["expected_count"] > 0)
    annotated_fetched = sum(1 for r in screen_rows if r["fetched_count"] > 0)

    # Evidence-supported component-equivalence proposals (e.g., MS_07C -> ON_06C) and unannotated gap diagnostics.
    # Never marked as figma_authoritative; developer confirmation remains mandatory.
    from app.models import Element

    elements_by_sid: dict[int, list[Element]] = defaultdict(list)
    for el in db.scalars(select(Element).where(Element.project_id == project_id)).all():
        if el.screen_id is not None:
            elements_by_sid[int(el.screen_id)].append(el)

    def _norm_title_tokens(txt: str | None) -> set[str]:
        s = re.sub(r"^[A-Z]{2,5}_\d{1,3}[A-Z]?[_\s-]+", "", (txt or "").strip())
        s = re.sub(r"\([^)]*\)", " ", s)
        noise = {"sense", "modified", "copy", "new", "final", "screen", "page", "state"}
        return {t for t in re.findall(r"[a-z0-9]+", s.lower()) if t not in noise and (len(t) > 1 or t.isdigit())}

    proposed_mappings: list[dict[str, Any]] = []
    gap_diagnostics: list[dict[str, Any]] = []

    unannotated_screens = [s for s in screens if not fetched_by_screen_id.get(s.id)]
    for row in screen_rows:
        if row["status"] == "screen_missing_in_figma" and row["missing_ids"]:
            src_tokens = _norm_title_tokens(row["screen_name"])
            best_sc: Screen | None = None
            best_score = 0
            for cand in unannotated_screens:
                cand_tokens = _norm_title_tokens(cand.name)
                overlap = len(src_tokens & cand_tokens)
                if overlap >= 2 and overlap > best_score:
                    best_score = overlap
                    best_sc = cand
            if best_sc is not None:
                cand_els = elements_by_sid.get(best_sc.id, [])
                for m in row["missing_ids"]:
                    m_toks = _norm_title_tokens(m.get("element_name") or m.get("automation_id"))
                    matched_el = None
                    best_el_score = 0
                    for el in cand_els:
                        el_toks = _norm_title_tokens(f"{el.name or ''} {el.expected_copy or ''}")
                        sc_el = len(m_toks & el_toks)
                        if sc_el > best_el_score:
                            best_el_score = sc_el
                            matched_el = el
                    proposed_mappings.append(
                        {
                            "source_excel_screen": row["screen_name"],
                            "target_screen_id": best_sc.id,
                            "target_screen_code": best_sc.screen_code,
                            "target_screen_name": best_sc.name,
                            "target_screen_node_id": best_sc.figma_node_id,
                            "proposed_automation_id": m["automation_id"],
                            "excel_element_name": m.get("element_name") or "",
                            "matched_figma_element_node_id": matched_el.figma_component_node if matched_el else None,
                            "matched_figma_element_name": (matched_el.name if matched_el else None),
                            "platform": platform,
                            "provenance_status": "proposed_from_component_equivalence",
                            "figma_authoritative": False,
                            "developer_status": "pending_developer_confirmation",
                            "evidence": f"Component/title equivalence ({best_score} shared tokens) between '{row['screen_name']}' and unannotated '{best_sc.name}'",
                        }
                    )

        # Investigate missing annotations on matched screens (e.g. onboarding_link_terms / Privacy Policy trigger)
        if row["screen_id"] is not None and row["missing_ids"]:
            sc_els = elements_by_sid.get(int(row["screen_id"]), [])
            for m in row["missing_ids"]:
                aid = m["automation_id"]
                m_toks = _norm_title_tokens(f"{m.get('element_name') or ''} {aid}")
                cand_el = next(
                    (
                        el
                        for el in sc_els
                        if (
                            ("terms" in aid.lower() or "privacy" in aid.lower())
                            and any(
                                w in f"{el.name or ''} {el.expected_copy or ''}".lower()
                                for w in ("terms", "privacy", "disclaimer")
                            )
                        )
                        or len(m_toks & _norm_title_tokens(f"{el.name or ''} {el.expected_copy or ''}")) >= 2
                    ),
                    None,
                )
                gap_diagnostics.append(
                    {
                        "kind": "missing_figma_annotation",
                        "screen_id": row["screen_id"],
                        "screen_code": row["screen_code"],
                        "screen_name": row["screen_name"],
                        "automation_id": aid,
                        "candidate_figma_element_node_id": cand_el.figma_component_node if cand_el else None,
                        "candidate_figma_element_name": cand_el.name if cand_el else None,
                        "candidate_expected_copy": (cand_el.expected_copy or "")[:160] if cand_el else None,
                        "platform": platform,
                        "provenance_status": "missing_in_figma",
                        "figma_authoritative": False,
                        "developer_status": "pending_developer_confirmation",
                    }
                )

        # Investigate unannotated screens with 0 Excel entries & 0 Figma annotations (e.g. ON_02G Privacy Policy)
        if row["status"] == "unannotated_no_entries" and row["screen_id"] is not None:
            sc_els = elements_by_sid.get(int(row["screen_id"]), [])
            anchor_el = next(
                (
                    el
                    for el in sc_els
                    if any(w in f"{el.name or ''} {el.expected_copy or ''}".lower() for w in ("privacy", "title", "header"))
                ),
                sc_els[0] if sc_els else None,
            )
            gap_diagnostics.append(
                {
                    "kind": "unannotated_destination_screen",
                    "screen_id": row["screen_id"],
                    "screen_code": row["screen_code"],
                    "screen_name": row["screen_name"],
                    "screen_node_id": row["figma_node_id"],
                    "candidate_anchor_node_id": anchor_el.figma_component_node if anchor_el else None,
                    "candidate_anchor_name": anchor_el.name if anchor_el else None,
                    "platform": platform,
                    "provenance_status": "unannotated_in_figma_and_excel",
                    "figma_authoritative": False,
                    "developer_status": "pending_developer_id_implementation",
                }
            )

    return {
        "project_id": project_id,
        "platform": platform,
        "summary": {
            "expected_occurrences": sum(r["expected_count"] for r in screen_rows),
            "fetched_occurrences": len(locators),
            "matched_occurrences": sum(r["matched_count"] for r in screen_rows),
            "expected_unique_ids": len(expected_unique),
            "fetched_unique_ids": len(fetched_unique),
            "annotated_screens_expected": annotated_expected,
            "annotated_screens_fetched": annotated_fetched,
            "missing_count": sum(r["missing_count"] for r in screen_rows),
            "extra_count": sum(r["extra_count"] for r in screen_rows),
            "same_screen_duplicate_count": total_same_screen_dups,
            "legitimate_reused_id_count": len(reused_ids),
            "unlinked_locator_count": len(unlinked_locators),
            "exact_match_screens": sum(r["status"] == "exact_match" for r in screen_rows),
            "discrepancy_screens": sum(
                1 for r in screen_rows if r["status"] not in {"exact_match", "unannotated_no_entries"}
            ),
            "proposed_mapping_count": len(proposed_mappings),
            "gap_diagnostic_count": len(gap_diagnostics),
        },
        "flow_totals": [
            {"flow_name": fname, **counts} for fname, counts in flow_totals.items()
        ],
        "reused_ids": reused_ids,
        "proposed_mappings": proposed_mappings,
        "gap_diagnostics": gap_diagnostics,
        "screens": screen_rows,
    }


def reconciliation_report_to_csv(report: dict[str, Any]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Module",
            "Flow",
            "Screen Name",
            "Figma Node ID",
            "Expected Count",
            "Fetched Count",
            "Matched Count",
            "Missing IDs",
            "Extra IDs",
            "Same-Screen Duplicates",
            "Status",
            "Mismatch Reason",
        ]
    )
    for r in report.get("screens") or []:
        writer.writerow(
            [
                r.get("module_name") or "",
                r.get("flow_name") or "",
                r.get("screen_name") or "",
                r.get("figma_node_id") or "",
                r.get("expected_count", 0),
                r.get("fetched_count", 0),
                r.get("matched_count", 0),
                "; ".join(m.get("automation_id", "") for m in r.get("missing_ids") or []),
                "; ".join(e.get("automation_id", "") for e in r.get("extra_ids") or []),
                "; ".join(r.get("same_screen_duplicates") or []),
                r.get("status") or "",
                " | ".join(r.get("mismatch_reasons") or []),
            ]
        )
    return buf.getvalue()
