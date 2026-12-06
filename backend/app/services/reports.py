from __future__ import annotations

import html
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Execution, ExecutionResult, TestCase


def execution_report_title(project_name: str | None) -> str:
    name = (project_name or "").strip()
    if name:
        return f"{name} — Execution Summary"
    return "Execution Summary"


def _run_dir(execution: Execution) -> Path:
    path = settings.reports_dir / execution.run_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _case_meta_map(db: Session, execution: Execution, results: list[ExecutionResult]) -> dict[str, TestCase]:
    case_ids = [r.case_id for r in results]
    if not case_ids:
        return {}
    rows = db.scalars(
        select(TestCase).where(
            TestCase.project_id == execution.project_id,
            TestCase.case_id.in_(case_ids),
        )
    ).all()
    return {tc.case_id: tc for tc in rows}


def _ordered_results(
    results: list[ExecutionResult], meta: dict[str, TestCase]
) -> list[ExecutionResult]:
    def sort_key(r: ExecutionResult) -> tuple:
        tc = meta.get(r.case_id)
        dfd = tc.dfd_order if tc and tc.dfd_order is not None else 10**9
        serial = tc.serial_no if tc and tc.serial_no is not None else 10**9
        module = (tc.module or "") if tc else ""
        return (dfd, module, serial, r.case_id)

    return sorted(results, key=sort_key)


def _blocked_reason(result: ExecutionResult) -> str:
    """Human-readable blocked/skipped/fail reason — never invent coverage."""
    if result.status not in {"blocked", "skipped", "failed", "error"}:
        return ""
    parts = [p for p in (result.failure_kind, result.message) if p]
    return " — ".join(parts)


def write_junit(execution: Execution, results: list[ExecutionResult]) -> str:
    suite = ET.Element(
        "testsuite",
        {
            "name": f"MAP-{execution.platform}-{execution.run_id}",
            "tests": str(execution.total),
            "failures": str(execution.failed),
            "errors": str(execution.error_infra),
            "skipped": str(execution.skipped + execution.blocked),
            "time": str(execution.duration_s or 0),
        },
    )
    for result in results:
        case = ET.SubElement(
            suite,
            "testcase",
            {
                "classname": execution.platform,
                "name": result.case_id,
                "time": str(result.duration_s or 0),
            },
        )
        if result.status == "failed":
            failure = ET.SubElement(case, "failure", {"message": result.failure_kind or "failed"})
            failure.text = result.message or ""
        elif result.status == "error":
            error = ET.SubElement(case, "error", {"message": result.failure_kind or "infra"})
            error.text = result.message or ""
        elif result.status in {"skipped", "blocked"}:
            skipped = ET.SubElement(
                case,
                "skipped",
                {"message": _blocked_reason(result) or result.status},
            )
            skipped.text = result.message or result.failure_kind or ""
    out = _run_dir(execution) / "junit.xml"
    ET.ElementTree(suite).write(out, encoding="utf-8", xml_declaration=True)
    return str(out)


def write_html(
    execution: Execution,
    results: list[ExecutionResult],
    meta: dict[str, TestCase] | None = None,
) -> str:
    meta = meta or {}
    ordered = _ordered_results(results, meta)
    rows = []
    for r in ordered:
        tc = meta.get(r.case_id)
        reason = _blocked_reason(r)
        rows.append(
            "<tr>"
            f"<td>{html.escape(r.case_id)}</td>"
            f"<td>{html.escape((tc.module if tc else None) or '')}</td>"
            f"<td>{tc.dfd_order if tc and tc.dfd_order is not None else ''}</td>"
            f"<td class='{html.escape(r.status)}'>{html.escape(r.status)}</td>"
            f"<td>{html.escape(r.failure_kind or '')}</td>"
            f"<td>{html.escape(reason or r.message or '')}</td>"
            f"<td>{html.escape(r.expected or '')}</td>"
            f"<td>{html.escape(r.actual or '')}</td>"
            f"<td>{r.duration_s or 0:.2f}s</td>"
            "</tr>"
        )
    executed = (
        (execution.passed or 0)
        + (execution.failed or 0)
        + (execution.blocked or 0)
        + (execution.skipped or 0)
        + (execution.error_infra or 0)
    )
    pass_rate = (
        round((execution.passed / executed) * 100, 2) if executed and execution.passed is not None else None
    )
    pass_rate_html = (
        f"<div>Pass rate (this run): {pass_rate}% "
        f"(passed ÷ passed+failed+blocked+skipped+infra = {execution.passed}/{executed})</div>"
        if pass_rate is not None
        else "<div>Pass rate (this run): n/a — no executed cases</div>"
    )
    title = execution_report_title(execution.project.name if execution.project else None)
    body = f"""<!DOCTYPE html>
<html><head><meta charset='utf-8'><title>{html.escape(title)}</title>
<style>
body{{font-family:Segoe UI,Arial,sans-serif;margin:24px;background:#f7f9fc;color:#0f1c2e}}
h1{{color:#0b1f3a}}
.meta{{margin-bottom:16px}}
.note{{color:#475467;font-size:13px;margin-bottom:12px}}
table{{border-collapse:collapse;width:100%;background:#fff}}
th,td{{border:1px solid #d5dee9;padding:8px;text-align:left;font-size:13px}}
th{{background:#0b1f3a;color:#fff}}
.passed{{color:#0a7a3e;font-weight:600}}
.failed{{color:#b42318;font-weight:600}}
.blocked{{color:#b54708;font-weight:600}}
.skipped{{color:#475467;font-weight:600}}
.error{{color:#7a271a;font-weight:600}}
</style></head><body>
<h1>{html.escape(title)}</h1>
<div class='meta'>
<div>Project: {html.escape(execution.project.name if execution.project else '')}</div>
<div>Run ID: {html.escape(execution.run_id)}</div>
<div>Platform: {html.escape(execution.platform)}</div>
<div>Device: {html.escape(execution.device_name or '')} ({html.escape(execution.device_udid or '')})</div>
<div>Status: {html.escape(execution.status)}</div>
<div>Passed/Failed/Blocked/Skipped/Infra: {execution.passed}/{execution.failed}/{execution.blocked}/{execution.skipped}/{execution.error_infra}</div>
{pass_rate_html}
<div>Generated: {datetime.now(timezone.utc).isoformat()}</div>
</div>
<div class='note'>Cases ordered by DFD/module order when available. Blocked reasons come from failure_kind + message. No invented suite coverage %.</div>
<table><thead><tr>
<th>Case ID</th><th>Module</th><th>DFD Order</th><th>Status</th><th>Kind</th>
<th>Blocked / Failure Reason</th><th>Expected</th><th>Actual</th><th>Duration</th>
</tr></thead>
<tbody>{''.join(rows)}</tbody></table>
</body></html>"""
    out = _run_dir(execution) / "report.html"
    out.write_text(body, encoding="utf-8")
    return str(out)


def write_excel(
    execution: Execution,
    results: list[ExecutionResult],
    meta: dict[str, TestCase] | None = None,
) -> str:
    meta = meta or {}
    ordered = _ordered_results(results, meta)
    wb = Workbook()
    ws = wb.active
    ws.title = "Results"
    ws.append(
        [
            "Case ID",
            "Module",
            "DFD Order",
            "Serial No",
            "Status",
            "Failure Kind",
            "Blocked / Failure Reason",
            "Message",
            "Expected",
            "Actual",
            "Duration (s)",
            "Screenshot",
            "Page Source",
        ]
    )
    for r in ordered:
        tc = meta.get(r.case_id)
        ws.append(
            [
                r.case_id,
                tc.module if tc else None,
                tc.dfd_order if tc else None,
                tc.serial_no if tc else None,
                r.status,
                r.failure_kind,
                _blocked_reason(r),
                r.message,
                r.expected,
                r.actual,
                r.duration_s,
                r.screenshot_path,
                r.page_source_path,
            ]
        )
    summary = wb.create_sheet("Summary")
    summary.append(["Title", execution_report_title(execution.project.name if execution.project else None)])
    summary.append(["Project", execution.project.name if execution.project else None])
    summary.append(["Run ID", execution.run_id])
    summary.append(["Platform", execution.platform])
    summary.append(["Device", execution.device_name])
    summary.append(["UDID", execution.device_udid])
    summary.append(["Passed", execution.passed])
    summary.append(["Failed", execution.failed])
    summary.append(["Blocked", execution.blocked])
    summary.append(["Skipped", execution.skipped])
    summary.append(["Infra Errors", execution.error_infra])
    summary.append(["Duration (s)", execution.duration_s])
    executed = (
        (execution.passed or 0)
        + (execution.failed or 0)
        + (execution.blocked or 0)
        + (execution.skipped or 0)
        + (execution.error_infra or 0)
    )
    if executed:
        summary.append(
            [
                "Pass rate % (this run)",
                round((execution.passed or 0) / executed * 100, 2),
            ]
        )
        summary.append(
            [
                "Pass rate denominator",
                "passed+failed+blocked+skipped+infra (this run only)",
            ]
        )
    else:
        summary.append(["Pass rate % (this run)", "n/a"])
    summary.append(["Note", "No suite automation coverage % invented in this report."])
    summary.append(["Ordering", "Results sheet sorted by dfd_order, module, serial_no, case_id."])
    out = _run_dir(execution) / "report.xlsx"
    wb.save(out)
    return str(out)


def generate_all_reports(db: Session, execution: Execution) -> Execution:
    results = list(execution.results)
    meta = _case_meta_map(db, execution, results)
    ordered = _ordered_results(results, meta)
    execution.report_junit = write_junit(execution, ordered)
    execution.report_html = write_html(execution, ordered, meta)
    execution.report_excel = write_excel(execution, ordered, meta)
    db.commit()
    db.refresh(execution)
    return execution
