"""Master Spec section 10 — 19-column test case Excel row mapping."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import TestCase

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
)


def test_case_to_excel_row(tc: TestCase, *, include_sequence: bool = False) -> list[Any]:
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
    row = [
        tc.case_id,
        tc.figma_reference or "",
        tc.module or "",
        tc.title or "",
        tc.test_type or "",
        tc.preconditions or "",
        _test_data_cell(tc),
        tc.steps or "",
        tc.expected_result or "",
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
        seq_idx = getattr(tc, "sequence_index", None)
        if seq_idx is None:
            seq_idx = getattr(tc, "dfd_order", None)
        seq_src = getattr(tc, "sequence_source", None) or ""
        readiness = getattr(tc, "automation_readiness", None) or ""
        row.extend([seq_idx if seq_idx is not None else "", seq_src, readiness])
    return row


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
) -> str:
    stmt = select(TestCase).where(TestCase.project_id == project_id)
    if case_ids:
        cleaned = [c.strip() for c in case_ids if c and c.strip()]
        if cleaned:
            stmt = stmt.where(TestCase.case_id.in_(cleaned))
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
    if q and q.strip():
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
    wb = Workbook()
    ws = wb.active
    ws.title = "Test Cases"
    ws.append(list(EXTENDED_EXCEL_COLUMNS))
    for tc in rows:
        ws.append(test_case_to_excel_row(tc, include_sequence=True))
    dest.parent.mkdir(parents=True, exist_ok=True)
    wb.save(dest)
    return str(dest)