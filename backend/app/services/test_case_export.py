"""Master Spec section 10 — 19-column test case Excel row mapping."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session

from app.models import Screen, TestCase

# Exact column order per MASTER_SPECIFICATION.md section 10.
MASTER_SPEC_EXCEL_COLUMNS: tuple[str, ...] = (
    "Test Case ID",
    "Requirement / Figma Reference",
    "Feature / Module",
    "Test Case Title",
    "Test Type",
    "Preconditions",
    "Test Data",
    "Execution Steps",
    "Expected Result",
    "Priority",
    "Actual Result (Android)",
    "Actual Result (iOS)",
    "Asana Ticket Link",
    "Android Build Link",
    "iOS Build No.",
    "Automation Feasible?",
    "Assigned QC",
    "TC Status",
    "Reviewer Comments",
)


def _automation_feasible_from_row(tc: TestCase) -> str:
    raw = (tc.test_data or "").strip()
    if raw.startswith("{"):
        try:
            meta = json.loads(raw)
            md = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else {}
            if md.get("coverage_status") == "no_automated_ui_coverage":
                return "No Automated UI Coverage"
            val = meta.get("automation_feasible")
            if val:
                return str(val)
        except json.JSONDecodeError:
            pass
    readiness = (tc.automation_readiness or "").lower()
    scope = (tc.scope or "").lower()
    if scope.startswith("out_of_scope"):
        return "No — out of scope"
    if scope.startswith("needs_revalidation"):
        return "No — needs revalidation"
    if "hardware" in readiness or "hardware" in scope or "printer" in scope:
        return "No — hardware blocked"
    tag = (tc.automation_tag or "").strip()
    if tag.lower() in {"manual", "no"}:
        return "No"
    if tag.lower() in {"automation", "yes", "generated"}:
        return "Yes"
    if "needs_locators" in readiness:
        return "Yes — pending locators"
    return "Yes"


def _test_data_cell(tc: TestCase) -> str:
    raw = (tc.test_data or "").strip()
    if not raw:
        return "N/A"
    if raw.upper() == "N/A":
        return "N/A"
    if raw.startswith("{"):
        try:
            meta = json.loads(raw)
            parts: list[str] = []
            case_data = meta.get("case_specific_data") or meta.get("inputs") or meta.get("sample_data")
            if case_data:
                parts.append(json.dumps(case_data, ensure_ascii=False) if isinstance(case_data, (dict, list)) else str(case_data))
            keys = meta.get("required_locator_keys") or []
            if keys:
                parts.append("Locators: " + ", ".join(str(k) for k in keys[:12]) + (f" (+{len(keys) - 12} more)" if len(keys) > 12 else ""))
            return " | ".join(parts) if parts else "N/A"
        except json.JSONDecodeError:
            return raw
    return raw


EXTENDED_EXCEL_COLUMNS: tuple[str, ...] = MASTER_SPEC_EXCEL_COLUMNS + (
    "DFD Sequence",
    "Sequence Source",
    "Automation Readiness",
    "Lifecycle Status",
    "Platform Applicability",
    "Scenario ID",
    "Scenario Type",
)


def test_case_scenario_type(tc: TestCase) -> str:
    """Return the specific scenario family, falling back to the legacy test type."""
    try:
        payload = json.loads(tc.test_data or "{}")
    except (TypeError, ValueError):
        payload = {}
    meta = payload.get("metadata") if isinstance(payload, dict) else {}
    test_type = re.sub(r"[-\s]+", "_", str(tc.test_type or "").strip().lower())
    # Preserve canonical legacy categories when old metadata only says "navigation".
    if test_type in {"ui_verification", "positive", "negative", "field_validation", "transition"}:
        return test_type
    raw = (meta.get("scenario_type") or meta.get("category")) if isinstance(meta, dict) else None
    raw = str(raw or test_type).strip().lower()
    return re.sub(r"[-\s]+", "_", raw)


def filter_test_case_query_by_scenario_type(db: Session, query: Select, scenario_type: str | None) -> Select:
    """Portable scenario-family filtering for JSON text stored across SQLite/PostgreSQL."""
    wanted = re.sub(r"[-\s]+", "_", str(scenario_type or "").strip().lower())
    if not wanted:
        return query
    matching = [
        tc.case_id for tc in db.scalars(query).all()
        if test_case_scenario_type(tc) == wanted
    ]
    return query.where(TestCase.case_id.in_(matching or ["__no_scenario_type_match__"]))


def test_case_to_excel_row(tc: TestCase, *, include_sequence: bool = False, screen: Screen | None = None) -> list[Any]:
    """Map a TestCase ORM row to the 19 Master Spec columns (plus optional DFD sequence columns)."""
    android_actual = tc.android_status if tc.android_status not in ("pending",) else "Not Executed"
    ios_actual = tc.ios_status if tc.ios_status not in ("pending",) else "Not Executed"
    approval = (getattr(tc, "approval_status", None) or "").strip().lower()
    if approval == "approved":
        tc_status = "Approved"
    elif approval == "rejected":
        tc_status = "Rejected"
    else:
        tc_status = "Draft" if (tc.automation_tag or "").lower() == "generated" else (approval.title() if approval else "")
    raw_exp = tc.expected_result or ""
    if "Navigation path (NAV-PATH-001):" in raw_exp and "\n\nTest results:\n" in raw_exp:
        raw_exp = raw_exp.split("\n\nTest results:\n", 1)[1].strip()
    row = [
        tc.case_id,
        tc.figma_reference or "",
        tc.module or "",
        tc.title or "",
        tc.test_type or "",
        tc.preconditions or "",
        _test_data_cell(tc),
        tc.steps or "",
        raw_exp,
        tc.priority or "",
        android_actual,
        ios_actual,
        "",
        "",
        "",
        _automation_feasible_from_row(tc),
        "",
        tc_status,
        "",
    ]
    if include_sequence:
        from app.services.universal_tc_rules import case_lifecycle_status

        seq_idx = getattr(tc, "sequence_index", None)
        if seq_idx is None:
            seq_idx = getattr(tc, "dfd_order", None)
        seq_src = getattr(tc, "sequence_source", None) or ""
        readiness = getattr(tc, "automation_readiness", None) or ""
        lifecycle = case_lifecycle_status(tc)
        td_raw = (tc.test_data or "").strip()
        scen_id = ""
        plat = "Both"
        if td_raw.startswith("{"):
            try:
                from app.services.portal_platform import case_platform_export_label

                parsed = json.loads(td_raw) or {}
                meta = parsed.get("metadata") if isinstance(parsed.get("metadata"), dict) else {}
                scen_id = str(meta.get("scenario_id") or "")
                plat = case_platform_export_label(tc, screen, parsed if isinstance(parsed, dict) else {})
            except (json.JSONDecodeError, TypeError):
                pass
        row.extend([
            seq_idx if seq_idx is not None else "", seq_src, readiness, lifecycle, plat, scen_id,
            test_case_scenario_type(tc),
        ])
    return row


def test_case_list_query(
    project_id: int,
    *,
    q: str | None = None,
    module: str | None = None,
    figma_flow: str | None = None,
    approval_status: str | None = None,
    status: str | None = None,
    platform: str = "android",
    test_type: str | None = None,
    priority: str | None = None,
    has_script: bool | None = None,
    sequence_status: str | None = None,
) -> Select:
    query = select(TestCase).where(TestCase.project_id == project_id)
    if sequence_status == "unsequenced":
        query = query.where(TestCase.sequence_status.is_(None))
    elif sequence_status:
        query = query.where(TestCase.sequence_status == sequence_status)
    if approval_status:
        ap_norm = approval_status.strip().lower()
        if ap_norm == "draft":
            query = query.where(or_(TestCase.approval_status == "draft", TestCase.approval_status.is_(None)))
        else:
            query = query.where(TestCase.approval_status == ap_norm)
    if figma_flow:
        matching_screens = select(Screen.id).where(
            Screen.project_id == project_id,
            Screen.removed_at.is_(None),
            Screen.flow_name == figma_flow,
        )
        query = query.where(TestCase.screen_id.in_(matching_screens))
    if q:
        like = f"%{q}%"
        query = query.where(
            or_(
                TestCase.case_id.ilike(like),
                TestCase.title.ilike(like),
                TestCase.module.ilike(like),
                TestCase.scenario.ilike(like),
            )
        )
    if module:
        query = query.where(TestCase.module == module)
    if test_type:
        query = query.where(TestCase.test_type == test_type)
    if priority:
        query = query.where(TestCase.priority == priority)
    if has_script is not None:
        query = query.where(TestCase.has_script.is_(has_script))
    if status:
        col = TestCase.android_status if platform == "android" else TestCase.ios_status
        query = query.where(col == status)
    return query


def write_test_cases_workbook(
    db: Session,
    project_id: int,
    dest: Path,
    *,
    case_ids: list[str] | None = None,
    module: str | None = None,
    category: str | None = None,
    approval_status: str | None = None,
    automation_readiness: str | None = None,
    q: str | None = None,
    query: Select | None = None,
    automation_eligible: bool | None = None,
    platform: str = "android",
    include_historical: bool = False,
) -> str:
    stmt = query if query is not None else select(TestCase).where(TestCase.project_id == project_id)
    stmt = stmt.where(TestCase.project_id == project_id)
    if case_ids is not None:
        stmt = stmt.where(TestCase.case_id.in_([c.strip() for c in case_ids if c and c.strip()]))
    if module:
        stmt = stmt.where(TestCase.module == module)
    if category:
        stmt = stmt.where(TestCase.test_type == category)
    if approval_status:
        stmt = stmt.where(TestCase.approval_status == approval_status)
    if automation_readiness:
        stmt = stmt.where(TestCase.automation_readiness == automation_readiness)
    rows = list(
        db.scalars(
            stmt.order_by(
                TestCase.sequence_index.is_(None),
                TestCase.sequence_index,
                TestCase.dfd_order,
                TestCase.serial_no,
                TestCase.case_id,
            )
        ).all()
    )
    if query is None and q and q.strip():
        needle = q.strip().lower()
        rows = [
            tc
            for tc in rows
            if needle in (tc.case_id or "").lower()
            or needle in (tc.title or "").lower()
            or needle in (tc.module or "").lower()
            or needle in (tc.figma_reference or "").lower()
            or needle in (tc.steps or "").lower()
        ]
    if automation_eligible is not None:
        from app.services.automation_eligibility import evaluate_platform_locator_eligibility

        rows = [
            row for row in rows
            if (evaluate_platform_locator_eligibility(db, row, platform=platform).get("status") == "Automatable") == automation_eligible
        ]
    if not include_historical and case_ids is None and not automation_readiness:
        from app.services.universal_tc_rules import is_active_case

        rows = [row for row in rows if is_active_case(row)]
    screens_by_id = {
        int(s.id): s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id, Screen.removed_at.is_(None))).all()
    }
    wb = Workbook()
    ws = wb.active
    ws.title = "Test Cases"
    ws.append(list(EXTENDED_EXCEL_COLUMNS))
    for tc in rows:
        sc = screens_by_id.get(int(tc.screen_id)) if tc.screen_id is not None else None
        ws.append(test_case_to_excel_row(tc, include_sequence=True, screen=sc))
    dest.parent.mkdir(parents=True, exist_ok=True)
    wb.save(dest)
    return str(dest)
