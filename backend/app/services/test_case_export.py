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
            keys = meta.get("required_locator_keys") or []
            case_data = meta.get("case_specific_data")
            if case_data:
                return str(case_data)
            if keys:
                return "N/A"
            return "N/A"
        except json.JSONDecodeError:
            return raw
    return raw


def test_case_to_excel_row(tc: TestCase) -> list[Any]:
    """Map a TestCase ORM row to the 19 Master Spec columns (order fixed)."""
    android_actual = tc.android_status if tc.android_status not in ("pending",) else "Not Executed"
    ios_actual = tc.ios_status if tc.ios_status not in ("pending",) else "Not Executed"
    approval = (getattr(tc, "approval_status", None) or "").strip().lower()
    if approval == "approved":
        tc_status = "Approved"
    elif approval == "rejected":
        tc_status = "Rejected"
    else:
        tc_status = "Draft" if (tc.automation_tag or "").lower() == "generated" else (approval.title() if approval else "")
    return [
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


def write_test_cases_workbook(db: Session, project_id: int, dest: Path) -> str:
    rows = list(
        db.scalars(
            select(TestCase)
            .where(TestCase.project_id == project_id)
            .order_by(TestCase.dfd_order, TestCase.serial_no, TestCase.case_id)
        ).all()
    )
    wb = Workbook()
    ws = wb.active
    ws.title = "Test Cases"
    ws.append(list(MASTER_SPEC_EXCEL_COLUMNS))
    for tc in rows:
        ws.append(test_case_to_excel_row(tc))
    dest.parent.mkdir(parents=True, exist_ok=True)
    wb.save(dest)
    return str(dest)