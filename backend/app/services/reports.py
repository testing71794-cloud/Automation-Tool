from __future__ import annotations

import html
import json
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Execution, ExecutionResult, Locator, LocatorEvidence, NavFlow, QAClarification, Screen, TestCase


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
    not_executed = sum(1 for r in results if r.status == "not_executed")
    suite = ET.Element(
        "testsuite",
        {
            "name": f"MAP-{execution.platform}-{execution.run_id}",
            "tests": str(execution.total),
            "failures": str(execution.failed),
            "errors": str(execution.error_infra),
            "skipped": str((execution.skipped or 0) + (execution.blocked or 0) + not_executed),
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
        elif result.status in {"error", "error_infra"}:
            error = ET.SubElement(case, "error", {"message": result.failure_kind or "infra"})
            error.text = result.message or ""
        elif result.status in {"skipped", "blocked", "not_executed", "cancelled"}:
            skipped = ET.SubElement(
                case,
                "skipped",
                {"message": _blocked_reason(result) or result.message or result.status},
            )
            skipped.text = result.message or result.failure_kind or ""
    out = _run_dir(execution) / "junit.xml"
    ET.ElementTree(suite).write(out, encoding="utf-8", xml_declaration=True)
    return str(out)


def _classify_run_metrics(execution: Execution, ordered: list[ExecutionResult]) -> dict[str, Any]:
    """Compute honest failure/skip classification and product pass rate (excluding navigation failures)."""
    passed = int(execution.passed or 0)
    failed = int(execution.failed or 0)
    blocked = int(execution.blocked or 0)
    skipped = int(execution.skipped or 0)
    infra = int(execution.error_infra or 0)
    not_executed = sum(1 for r in ordered if r.status == "not_executed")

    nav_failed = 0
    locator_failed = 0
    assertion_failed = 0
    skipped_platform = 0
    skipped_fixture = 0
    skipped_other = 0
    for r in ordered:
        fk = (r.failure_kind or "").strip().lower()
        if r.status == "failed":
            if fk in {"navigation_failure", "navigation"}:
                nav_failed += 1
            elif fk in {"locator_not_found", "locator"}:
                locator_failed += 1
            else:
                assertion_failed += 1
        elif r.status == "skipped":
            if fk == "platform_mismatch":
                skipped_platform += 1
            elif fk == "missing_fixture":
                skipped_fixture += 1
            else:
                skipped_other += 1

    # When ExecutionResult rows exist, exclude navigation_failure (which prevented product assertions from running)
    # from the product pass-rate denominator so navigation issues do not distort product assertion pass rate.
    if ordered:
        valid_product_total = passed + assertion_failed + locator_failed
    else:
        valid_product_total = passed + failed
    product_pass_rate = (
        round((passed / valid_product_total) * 100, 2)
        if valid_product_total
        else None
    )
    # Platform-inapplicable cases are reported separately and are not pass/fail attempts.
    executed = passed + failed + blocked + (skipped - skipped_platform) + infra
    overall_rate = round((passed / executed) * 100, 2) if executed else None
    return {
        "passed": passed,
        "failed": failed,
        "assertion_failed": assertion_failed,
        "locator_failed": locator_failed,
        "navigation_failed": nav_failed,
        "blocked": blocked,
        "skipped": skipped,
        "skipped_platform": skipped_platform,
        "skipped_fixture": skipped_fixture,
        "skipped_other": skipped_other,
        "infra": infra,
        "not_executed": not_executed,
        "valid_product_total": valid_product_total,
        "product_pass_rate": product_pass_rate,
        "executed": executed,
        "overall_rate": overall_rate,
    }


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
        steps_summary = ""
        if r.step_results_json:
            try:
                steps_list = json.loads(r.step_results_json)
                if isinstance(steps_list, list):
                    steps_summary = "; ".join(
                        f"{s.get('step', 'step')}: {s.get('status', '')}"
                        for s in steps_list[:10]
                        if isinstance(s, dict)
                    )
            except json.JSONDecodeError:
                steps_summary = ""
        evidence_parts = []
        if r.screenshot_path:
            evidence_parts.append(f"Screenshot: {Path(r.screenshot_path).name}")
        if r.page_source_path:
            evidence_parts.append(f"XML: {Path(r.page_source_path).name}")
        rows.append(
            "<tr>"
            f"<td>{html.escape(r.case_id)}</td>"
            f"<td>{html.escape((tc.module if tc else None) or '')}</td>"
            f"<td>{tc.dfd_order if tc and tc.dfd_order is not None else ''}</td>"
            f"<td class='{html.escape(r.status)}'>{html.escape(r.status)}</td>"
            f"<td>{html.escape(r.failure_kind or '')}</td>"
            f"<td>{html.escape(reason or r.message or '')}</td>"
            f"<td>{html.escape(steps_summary)}</td>"
            f"<td>{html.escape(r.expected or '')}</td>"
            f"<td>{html.escape(r.actual or '')}</td>"
            f"<td>{html.escape(' | '.join(evidence_parts))}</td>"
            f"<td>{r.duration_s or 0:.2f}s</td>"
            "</tr>"
        )
    metrics = _classify_run_metrics(execution, ordered)
    not_executed = metrics["not_executed"]
    valid_product_total = metrics["valid_product_total"]
    product_pass_rate = metrics["product_pass_rate"]
    executed = metrics["executed"]
    overall_rate = metrics["overall_rate"]
    pass_rate_html = (
        f"<div>Product pass rate (completed valid assertions, excl. navigation failures): {product_pass_rate}% "
        f"(passed / (passed + assertion/locator failed) = {execution.passed}/{valid_product_total})</div>"
        if product_pass_rate is not None
        else "<div>Product pass rate: Not Available — 0 valid product assertion checks completed</div>"
    )
    breakdown_html = (
        f"<div>Failure &amp; Skip Breakdown: assertion={metrics['assertion_failed']}, "
        f"locator={metrics['locator_failed']}, navigation={metrics['navigation_failed']}, "
        f"missing_fixture={metrics['skipped_fixture']}, platform_mismatch={metrics['skipped_platform']}, "
        f"blocked={metrics['blocked']}, infra={metrics['infra']}</div>"
    )
    overall_rate_html = (
        f"<div>Overall run pass rate (incl. blocked/skipped/infra): {overall_rate}% ({execution.passed}/{executed})</div>"
        if overall_rate is not None
        else "<div>Overall run pass rate: n/a</div>"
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
.not_executed{{color:#64748b;font-weight:600}}
.error{{color:#7a271a;font-weight:600}}
</style></head><body>
<h1>{html.escape(title)}</h1>
<div class='meta'>
<div>Project: {html.escape(execution.project.name if execution.project else '')}</div>
<div>Run ID: {html.escape(execution.run_id)}</div>
<div>Platform: {html.escape(execution.platform)}</div>
<div>Device: {html.escape(execution.device_name or '')} ({html.escape(execution.device_udid or '')}) · OS: {html.escape(execution.os_version or 'n/a')}</div>
<div>App / Build: {html.escape(execution.app_package or 'n/a')} · {html.escape(getattr(execution, 'app_build_path', None) or 'installed')}</div>
<div>Execution Mode: {html.escape(getattr(execution, 'execution_mode', None) or 'protected_engine')}{f" · Retry of {html.escape(execution.retry_of_run_id)}" if getattr(execution, 'retry_of_run_id', None) else ''}</div>
<div>Log File: {html.escape(execution.log_path or 'n/a')}</div>
<div>Status: {html.escape(execution.status)}</div>
<div>Passed/Test Failed/Blocked/Skipped/Infra Error/Not Executed: {execution.passed}/{execution.failed}/{execution.blocked}/{execution.skipped}/{execution.error_infra}/{not_executed}</div>
{breakdown_html}
{pass_rate_html}
{overall_rate_html}
<div>Generated: {datetime.now(timezone.utc).isoformat()}</div>
</div>
<div class='note'>Cases ordered by DFD/module order when available. Blocked reasons come from failure_kind + message. No invented suite coverage %.</div>
<table><thead><tr>
<th>Case ID</th><th>Module</th><th>DFD Order</th><th>Status</th><th>Kind</th>
<th>Blocked / Failure Reason</th><th>Step Outcomes</th><th>Expected</th><th>Actual</th><th>Evidence</th><th>Duration</th>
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
    db: Session | None = None,
) -> str:
    """Write 10-sheet enterprise Excel execution workbook (§17) while keeping backwards-compatible columns."""
    meta = meta or {}
    ordered = _ordered_results(results, meta)
    wb = Workbook()

    metrics_xl = _classify_run_metrics(execution, ordered)
    not_executed_xl = metrics_xl["not_executed"]
    product_pass_rate = (
        metrics_xl["product_pass_rate"]
        if metrics_xl["product_pass_rate"] is not None
        else "Not Available"
    )
    pass_rate = metrics_xl["overall_rate"] if metrics_xl["overall_rate"] is not None else "n/a"

    # 1. Execution Summary
    summary = wb.active
    summary.title = "Execution Summary"
    summary.append(["Title", execution_report_title(execution.project.name if execution.project else None)])
    summary.append(["Project", execution.project.name if execution.project else None])
    summary.append(["Run ID", execution.run_id])
    summary.append(["Platform", execution.platform])
    summary.append(["Device", execution.device_name])
    summary.append(["UDID", execution.device_udid])
    summary.append(["OS Version", execution.os_version])
    summary.append(["App Package / Bundle", execution.app_package])
    summary.append(["App Build Path", getattr(execution, "app_build_path", None)])
    summary.append(["Execution Mode", getattr(execution, "execution_mode", None) or "protected_engine"])
    summary.append(["Reset Strategy", getattr(execution, "reset_strategy", None) or "clean_run_start"])
    summary.append(["Clean-State Evidence", getattr(execution, "clean_state_json", None) or "recorded at runtime"])
    summary.append(["Retry Of Run ID", getattr(execution, "retry_of_run_id", None)])
    summary.append(["Log Path", execution.log_path])
    summary.append(["Passed", execution.passed])
    summary.append(["Test Failed", execution.failed])
    summary.append(["Product Assertion Failed", metrics_xl["assertion_failed"]])
    summary.append(["Locator Failed", metrics_xl["locator_failed"]])
    summary.append(["Navigation Failed", metrics_xl["navigation_failed"]])
    summary.append(["Blocked", execution.blocked])
    summary.append(["Skipped", execution.skipped])
    summary.append(["Skipped (Missing Fixture)", metrics_xl["skipped_fixture"]])
    summary.append(["Skipped (Platform Mismatch)", metrics_xl["skipped_platform"]])
    summary.append(["Infrastructure Errors", execution.error_infra])
    summary.append(["Not Executed", not_executed_xl])
    summary.append(["Duration (s)", execution.duration_s])
    summary.append(["Product Pass Rate % (completed valid checks)", product_pass_rate])
    summary.append(["Overall Run Rate % (this run)", pass_rate])
    summary.append(["Note", "Actual run evidence only; never implies physical execution from static validation."])

    # 2. Manual Test Case Results (consolidated sheet for direct manual-sheet comparison)
    ws_manual = wb.create_sheet("Manual Test Case Results")
    ws_manual.append(
        [
            "Manual Case ID",
            "Module",
            "Title / Description",
            "Preconditions",
            "DFD Order",
            "Serial No",
            "Status",
            "Failure Kind",
            "Failure / Blocked Reason",
            "Expected Result",
            "Actual Result",
            "Executed Steps / Outcomes",
            "Duration (s)",
            "Screenshot",
            "Page Source",
        ]
    )
    for r in ordered:
        tc = meta.get(r.case_id)
        ws_manual.append(
            [
                r.case_id,
                tc.module if tc else None,
                tc.title if tc else None,
                tc.preconditions if tc else None,
                tc.dfd_order if tc else None,
                tc.serial_no if tc else None,
                r.status,
                r.failure_kind,
                _blocked_reason(r),
                r.expected or (tc.expected_result if tc else None),
                r.actual or r.message,
                r.step_results_json,
                r.duration_s,
                r.screenshot_path,
                r.page_source_path,
            ]
        )

    # 3. Screen UI Verification (individual element assertion outcomes under parent UI case)
    ws_ui = wb.create_sheet("Screen UI Verification")
    ws_ui.append(["Parent Case ID", "Module / Screen", "Element / Assertion", "Locator", "Status", "Detail"])
    for r in ordered:
        tc = meta.get(r.case_id)
        if not r.step_results_json:
            continue
        try:
            steps = json.loads(r.step_results_json)
        except json.JSONDecodeError:
            steps = []
        if isinstance(steps, list):
            for st in steps:
                if isinstance(st, dict):
                    ws_ui.append(
                        [
                            r.case_id,
                            tc.module if tc else "",
                            st.get("element_key") or st.get("step") or "",
                            st.get("locator") or "",
                            st.get("status") or r.status,
                            st.get("detail") or "",
                        ]
                    )

    # 4. Navigation Results
    ws_nav = wb.create_sheet("Navigation Results")
    ws_nav.append(["Flow ID", "Flow Key", "From Screen", "To Screen", "Resolution Status", "Evidence"])
    if db is not None:
        screens = {s.id: s.name for s in db.scalars(select(Screen).where(Screen.project_id == execution.project_id)).all()}
        for nf in db.scalars(select(NavFlow).where(NavFlow.project_id == execution.project_id)).all():
            ws_nav.append(
                [
                    nf.id,
                    nf.flow_key,
                    screens.get(nf.from_screen_id, nf.from_screen_id or ""),
                    screens.get(nf.to_screen_id, nf.to_screen_id or ""),
                    "resolved" if (nf.from_screen_id and nf.to_screen_id) else "unresolved",
                    (nf.steps_json or "")[:200],
                ]
            )

    # 5. Failed Cases
    ws_fail = wb.create_sheet("Failed Cases")
    ws_fail.append(["Case ID", "Module", "Failure Kind", "Reason", "Expected", "Actual", "Screenshot", "Log"])
    for r in ordered:
        if r.status in {"failed", "error"}:
            tc = meta.get(r.case_id)
            ws_fail.append(
                [
                    r.case_id,
                    tc.module if tc else "",
                    r.failure_kind,
                    _blocked_reason(r),
                    r.expected,
                    r.actual or r.message,
                    r.screenshot_path,
                    r.message or execution.log_path,
                ]
            )

    # 6. Blocked-Skipped Cases
    ws_block = wb.create_sheet("Blocked-Skipped Cases")
    ws_block.append(["Case ID", "Module", "Status", "Kind", "Blocked / Skipped / Not Executed Reason"])
    for r in ordered:
        if r.status in {"blocked", "skipped", "not_executed", "cancelled"}:
            tc = meta.get(r.case_id)
            ws_block.append([r.case_id, tc.module if tc else "", r.status, r.failure_kind, _blocked_reason(r) or r.message or r.status])

    # 7. Device Information
    ws_dev = wb.create_sheet("Device Information")
    ws_dev.append(["Field", "Value"])
    for k, v in (
        ("Platform", execution.platform),
        ("Device Name", execution.device_name),
        ("Device UDID", execution.device_udid),
        ("OS Version", execution.os_version),
        ("Appium URL", execution.appium_url),
        ("App Package / Bundle", execution.app_package),
        ("App Build Path", getattr(execution, "app_build_path", None)),
        ("Reset Strategy", getattr(execution, "reset_strategy", None) or "clean_run_start"),
        ("Clean-State Result", getattr(execution, "clean_state_json", None) or ""),
    ):
        ws_dev.append([k, v])

    # 8. Locator Evidence
    ws_loc = wb.create_sheet("Locator Evidence")
    ws_loc.append(["Locator ID", "Case ID", "Element Key", "Strategy", "Value", "Status", "Latest Evidence"])
    if db is not None:
        ev_by_loc: dict[int, str] = {}
        for ev in db.scalars(select(LocatorEvidence).where(LocatorEvidence.project_id == execution.project_id)).all():
            ev_by_loc[ev.locator_id] = f"{ev.kind}:{ev.result} ({ev.detail or ''})"
        for loc in db.scalars(
            select(Locator).where(Locator.project_id == execution.project_id, Locator.platform == execution.platform)
        ).all():
            ws_loc.append(
                [
                    loc.id,
                    loc.case_id,
                    loc.element_key,
                    loc.strategy,
                    loc.value,
                    loc.verification_status,
                    ev_by_loc.get(loc.id, ""),
                ]
            )

    # 9. QA Clarifications
    ws_qa = wb.create_sheet("QA Clarifications")
    ws_qa.append(["Question ID", "Category", "Status", "Priority", "Question", "Answer", "Approved By"])
    if db is not None:
        for q in db.scalars(select(QAClarification).where(QAClarification.project_id == execution.project_id)).all():
            ws_qa.append([f"QA-{q.id:04d}", q.category, q.status, q.priority, q.question, q.answer, q.approved_by])

    # 10. Logs and Artifacts
    ws_logs = wb.create_sheet("Logs and Artifacts")
    ws_logs.append(["Case ID", "Status", "Screenshot Path", "Page Source Path", "Execution Log / Message"])
    for r in ordered:
        ws_logs.append([r.case_id, r.status, r.screenshot_path, r.page_source_path, r.message or execution.log_path])

    out = _run_dir(execution) / "report.xlsx"
    wb.save(out)
    return str(out)


def generate_all_reports(db: Session, execution: Execution) -> Execution:
    results = list(execution.results)
    meta = _case_meta_map(db, execution, results)
    ordered = _ordered_results(results, meta)
    execution.report_junit = write_junit(execution, ordered)
    execution.report_html = write_html(execution, ordered, meta)
    execution.report_excel = write_excel(execution, ordered, meta, db=db)
    db.commit()
    db.refresh(execution)
    return execution


def generate_batch_consolidated_reports(
    db: Session,
    *,
    batch_id: str,
    project_id: int | None = None,
) -> dict[str, Any]:
    """Build consolidated professional HTML/Excel/PDF/ZIP for a multi-device batch.

    Individual per-run reports remain authoritative; this adds a batch-level rollup only.
    """
    from app.services.execution_multi_device_reports import (
        build_batch_summary,
        generate_professional_group_reports,
    )

    if not batch_id:
        raise ValueError("batch_id is required")
    summary = build_batch_summary(db, batch_id=batch_id, project_id=project_id)
    professional = generate_professional_group_reports(db, summary=summary)
    # Keep stable legacy filenames as copies for existing UI links.
    import shutil

    out_dir = settings.reports_dir / batch_id
    out_dir.mkdir(parents=True, exist_ok=True)
    legacy_html = out_dir / "batch_report.html"
    legacy_excel = out_dir / "batch_report.xlsx"
    if professional.get("report_html"):
        shutil.copy2(professional["report_html"], legacy_html)
    if professional.get("report_excel"):
        shutil.copy2(professional["report_excel"], legacy_excel)
    return {
        "batch_id": batch_id,
        "platforms": professional.get("platforms") or [],
        "totals": {
            "runs": len(professional.get("devices") or []),
            "passed": (professional.get("overall") or {}).get("passed", 0),
            "failed": (professional.get("overall") or {}).get("failed", 0),
            "blocked": (professional.get("overall") or {}).get("blocked", 0),
            "skipped": (professional.get("overall") or {}).get("skipped", 0),
            "error_infra": (professional.get("overall") or {}).get("error_infra", 0),
            "total": (professional.get("overall") or {}).get("total_device_executions", 0),
        },
        "runs": professional.get("devices") or [],
        "report_excel": str(legacy_excel),
        "report_html": str(legacy_html),
        "report_pdf": professional.get("report_pdf"),
        "report_zip": professional.get("report_zip"),
        "summary": professional,
    }
