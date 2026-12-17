"""Professional multi-device execution summaries and downloadable reports.

Additive to reports.py — does not alter protected executor pass/fail semantics.
All metrics are derived from stored Execution / ExecutionResult rows only.
"""
from __future__ import annotations

import html
import json
import platform as py_platform
import re
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.config import settings
from app.models import Execution, ExecutionResult, Project, TestCase

try:
    from fpdf import FPDF
except ImportError:  # pragma: no cover
    FPDF = None  # type: ignore[misc, assignment]


STATUS_COLORS = {
    "passed": "#0a7a3e",
    "failed": "#b42318",
    "blocked": "#b54708",
    "skipped": "#b54708",
    "running": "#175cd3",
    "pending": "#64748b",
    "queued": "#64748b",
    "not_executed": "#64748b",
    "not_applicable": "#64748b",
    "error": "#7a271a",
    "error_infra": "#7a271a",
    "cancelled": "#64748b",
}


def _safe_name(value: str | None, fallback: str = "portal") -> str:
    text = re.sub(r"[^A-Za-z0-9._-]+", "_", (value or "").strip())[:80]
    return text or fallback


def report_basename(*, project_name: str | None, date_s: str, platform: str | None, run_or_batch: str) -> str:
    return f"{_safe_name(project_name)}_{date_s}_{_safe_name(platform or 'multi')}_{_safe_name(run_or_batch)}"


def _pct(num: int, den: int) -> float | None:
    if den <= 0:
        return None
    return round(100.0 * num / den, 1)


def _dt_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _local_tz_name() -> str:
    try:
        return datetime.now().astimezone().tzname() or "local"
    except Exception:  # noqa: BLE001
        return "UTC"


def _case_titles(db: Session, project_id: int, case_ids: list[str]) -> dict[str, dict[str, Any]]:
    if not case_ids:
        return {}
    rows = db.scalars(
        select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id.in_(case_ids))
    ).all()
    out: dict[str, dict[str, Any]] = {}
    for tc in rows:
        out[tc.case_id] = {
            "title": tc.title or tc.case_id,
            "module": tc.module or "",
            "category": tc.test_type or tc.module or "",
            "dfd_order": tc.dfd_order,
            "serial_no": tc.serial_no,
        }
    return out


def _device_label(ex: Execution) -> str:
    return (ex.device_name or ex.device_udid or "device").strip() or "device"


def build_execution_group_summary(
    db: Session,
    *,
    executions: list[Execution],
    group_id: str | None = None,
) -> dict[str, Any]:
    """Build a device-wise + case comparison summary from one or more Execution rows."""
    if not executions:
        raise LookupError("No executions provided")

    project = executions[0].project
    if project is None and executions[0].project_id:
        project = db.get(Project, executions[0].project_id)

    devices: list[dict[str, Any]] = []
    matrix_map: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    all_case_ids: set[str] = set()
    category_counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    totals = {
        "passed": 0,
        "failed": 0,
        "blocked": 0,
        "skipped": 0,
        "error_infra": 0,
        "not_executed": 0,
        "not_applicable": 0,
        "total_device_executions": 0,
        "running": 0,
        "pending": 0,
    }
    platform_totals: dict[str, dict[str, int]] = defaultdict(
        lambda: {"passed": 0, "failed": 0, "blocked": 0, "skipped": 0, "error_infra": 0, "total": 0}
    )

    starts = [ex.started_at for ex in executions if ex.started_at]
    ends = [ex.finished_at for ex in executions if ex.finished_at]
    wall_start = min(starts) if starts else None
    wall_end = max(ends) if ends else None
    wall_duration_s = None
    if wall_start and wall_end:
        wall_duration_s = max(0.0, (wall_end - wall_start).total_seconds())

    for ex in executions:
        results = list(
            db.scalars(select(ExecutionResult).where(ExecutionResult.execution_id == ex.id)).all()
        )
        status_counts = defaultdict(int)
        for r in results:
            st = (r.status or "pending").lower()
            status_counts[st] += 1
            all_case_ids.add(r.case_id)
            matrix_map[r.case_id][ex.run_id] = {
                "status": st,
                "message": r.message or "",
                "failure_kind": r.failure_kind or "",
                "duration_s": r.duration_s,
                "screenshot_path": r.screenshot_path,
                "expected": r.expected,
                "actual": r.actual,
                "run_id": ex.run_id,
                "device_udid": ex.device_udid,
                "platform": ex.platform,
            }
            cat = "Uncategorized"
            category_counts[cat][st] += 1  # refined after titles load

        passed = int(ex.passed or status_counts.get("passed", 0) or 0)
        failed = int(ex.failed or status_counts.get("failed", 0) or 0)
        blocked = int(ex.blocked or status_counts.get("blocked", 0) or 0)
        skipped = int(ex.skipped or status_counts.get("skipped", 0) or 0)
        infra = int(ex.error_infra or status_counts.get("error", 0) + status_counts.get("error_infra", 0) or 0)
        not_exec = int(status_counts.get("not_executed", 0))
        total = int(ex.total or len(results) or 0)
        completed = passed + failed + blocked + skipped + infra + not_exec
        product_den = passed + failed
        completion_den = total
        plat = (ex.platform or "unknown").lower()
        platform_totals[plat]["passed"] += passed
        platform_totals[plat]["failed"] += failed
        platform_totals[plat]["blocked"] += blocked
        platform_totals[plat]["skipped"] += skipped
        platform_totals[plat]["error_infra"] += infra
        platform_totals[plat]["total"] += total

        totals["passed"] += passed
        totals["failed"] += failed
        totals["blocked"] += blocked
        totals["skipped"] += skipped
        totals["error_infra"] += infra
        totals["not_executed"] += not_exec
        totals["total_device_executions"] += total
        totals["running"] += status_counts.get("running", 0)
        totals["pending"] += status_counts.get("pending", 0) + status_counts.get("queued", 0)

        devices.append(
            {
                "run_id": ex.run_id,
                "execution_id": ex.id,
                "project_id": ex.project_id,
                "platform": ex.platform,
                "device_udid": ex.device_udid,
                "device_name": _device_label(ex),
                "os_version": ex.os_version,
                "app_package": ex.app_package,
                "app_build_path": getattr(ex, "app_build_path", None),
                "execution_mode": getattr(ex, "execution_mode", None) or "script_adapter",
                "status": ex.status,
                "batch_id": ex.batch_id,
                "passed": passed,
                "failed": failed,
                "blocked": blocked,
                "skipped": skipped,
                "error_infra": infra,
                "not_executed": not_exec,
                "total": total,
                "completed": completed,
                "progress_pct": _pct(completed, total) or 0.0,
                "product_pass_rate": _pct(passed, product_den),
                "completion_rate": _pct(completed, completion_den),
                "duration_s": ex.duration_s,
                "started_at": _dt_iso(ex.started_at),
                "finished_at": _dt_iso(ex.finished_at),
                "report_html": ex.report_html,
                "report_excel": ex.report_excel,
                "report_junit": ex.report_junit,
                "log_path": ex.log_path,
                "connectivity": "online" if ex.status in {"running", "completed", "passed"} else ex.status,
            }
        )

    titles = _case_titles(db, executions[0].project_id, sorted(all_case_ids))
    # Rebuild category counts with real categories
    category_counts = defaultdict(lambda: defaultdict(int))
    for case_id, per_run in matrix_map.items():
        cat = titles.get(case_id, {}).get("category") or titles.get(case_id, {}).get("module") or "Uncategorized"
        for cell in per_run.values():
            category_counts[cat][str(cell.get("status") or "pending")] += 1

    # Ordered matrix rows
    def _case_sort(cid: str) -> tuple:
        meta = titles.get(cid) or {}
        dfd = meta.get("dfd_order")
        serial = meta.get("serial_no")
        return (
            dfd if dfd is not None else 10**9,
            serial if serial is not None else 10**9,
            cid,
        )

    matrix_rows: list[dict[str, Any]] = []
    for cid in sorted(all_case_ids, key=_case_sort):
        cells = []
        for ex in executions:
            cell = matrix_map[cid].get(ex.run_id) or {
                "status": "not_applicable",
                "message": "Not executed on this device",
                "run_id": ex.run_id,
                "device_udid": ex.device_udid,
                "platform": ex.platform,
            }
            cells.append(cell)
        matrix_rows.append(
            {
                "case_id": cid,
                "title": (titles.get(cid) or {}).get("title") or cid,
                "module": (titles.get(cid) or {}).get("module") or "",
                "category": (titles.get(cid) or {}).get("category") or "",
                "cells": cells,
            }
        )

    unique_cases = len(all_case_ids)
    product_den = totals["passed"] + totals["failed"]
    completion_den = totals["total_device_executions"]
    formulas = {
        "product_pass_rate": "passed / (passed + failed) — product assertion outcomes only; excludes blocked, skipped, infra, N/A",
        "execution_completion_rate": "(passed + failed + blocked + skipped + infra + not_executed) / total_device_executions",
        "device_product_pass_rate": "per-device passed / (passed + failed)",
        "platform_product_pass_rate": "sum(platform passed) / sum(platform passed + failed)",
    }

    android = platform_totals.get("android") or {}
    ios = platform_totals.get("ios") or {}
    platforms = sorted({(ex.platform or "").lower() for ex in executions if ex.platform})
    batch_id = group_id or next((ex.batch_id for ex in executions if ex.batch_id), None)
    date_s = datetime.now(timezone.utc).strftime("%Y%m%d")
    basename = report_basename(
        project_name=project.name if project else None,
        date_s=date_s,
        platform="-".join(platforms) if platforms else "multi",
        run_or_batch=batch_id or executions[0].run_id,
    )

    return {
        "report_id": f"rpt-{batch_id or executions[0].run_id}",
        "group_id": batch_id or executions[0].run_id,
        "batch_id": batch_id,
        "project": {
            "id": project.id if project else executions[0].project_id,
            "name": project.name if project else "",
            "slug": getattr(project, "slug", None) if project else None,
        },
        "application": {
            "packages": sorted({(ex.app_package or "") for ex in executions if ex.app_package}),
            "builds": sorted(
                {
                    str(getattr(ex, "app_build_path", None) or "")
                    for ex in executions
                    if getattr(ex, "app_build_path", None)
                }
            ),
        },
        "environment": {
            "host_os": f"{py_platform.system()} {py_platform.release()}",
            "python": py_platform.python_version(),
            "framework": "Appium Python — Deterministic Figma-to-Execution QA Platform",
            "timezone": _local_tz_name(),
            "generated_at": datetime.now(timezone.utc).isoformat(),
        },
        "timeline": {
            "start": _dt_iso(wall_start),
            "end": _dt_iso(wall_end),
            "wall_clock_duration_s": wall_duration_s,
            "parallel_run_count": len(executions),
        },
        "devices": devices,
        "platforms": platforms,
        "platform_summaries": {
            plat: {
                **vals,
                "product_pass_rate": _pct(vals["passed"], vals["passed"] + vals["failed"]),
            }
            for plat, vals in platform_totals.items()
        },
        "android_summary": {
            **android,
            "product_pass_rate": _pct(android.get("passed", 0), android.get("passed", 0) + android.get("failed", 0)),
        }
        if android
        else None,
        "ios_summary": {
            **ios,
            "product_pass_rate": _pct(ios.get("passed", 0), ios.get("passed", 0) + ios.get("failed", 0)),
        }
        if ios
        else None,
        "overall": {
            **totals,
            "unique_test_cases": unique_cases,
            "device_count": len(devices),
            "selected_devices": len(devices),
            "connected_devices": sum(1 for d in devices if d.get("status") in {"running", "completed", "passed"}),
            "product_pass_rate": _pct(totals["passed"], product_den),
            "execution_completion_rate": _pct(
                totals["passed"]
                + totals["failed"]
                + totals["blocked"]
                + totals["skipped"]
                + totals["error_infra"]
                + totals["not_executed"],
                completion_den,
            ),
        },
        "formulas": formulas,
        "category_coverage": {
            cat: dict(counts) for cat, counts in sorted(category_counts.items(), key=lambda x: x[0].lower())
        },
        "comparison_matrix": matrix_rows,
        "unresolved_blockers": [
            {
                "case_id": row["case_id"],
                "title": row["title"],
                "device_udid": cell.get("device_udid"),
                "platform": cell.get("platform"),
                "status": cell.get("status"),
                "message": cell.get("message"),
                "failure_kind": cell.get("failure_kind"),
                "run_id": cell.get("run_id"),
            }
            for row in matrix_rows
            for cell in row["cells"]
            if str(cell.get("status") or "") in {"failed", "blocked", "error", "error_infra"}
        ],
        "filename_base": basename,
        "run_ids": [ex.run_id for ex in executions],
    }


def build_batch_summary(db: Session, *, batch_id: str, project_id: int | None = None) -> dict[str, Any]:
    q = (
        select(Execution)
        .options(joinedload(Execution.project))
        .where(Execution.batch_id == batch_id)
        .order_by(Execution.created_at.asc())
    )
    if project_id is not None:
        q = q.where(Execution.project_id == project_id)
    executions = list(db.scalars(q).unique().all())
    if not executions:
        raise LookupError(f"No executions found for batch '{batch_id}'")
    return build_execution_group_summary(db, executions=executions, group_id=batch_id)


def build_run_summary(db: Session, *, run_id: str, project_id: int | None = None) -> dict[str, Any]:
    q = select(Execution).options(joinedload(Execution.project)).where(Execution.run_id == run_id)
    if project_id is not None:
        q = q.where(Execution.project_id == project_id)
    ex = db.scalars(q).first()
    if not ex:
        raise LookupError(f"Execution '{run_id}' not found")
    # If this run belongs to a batch, return the full batch summary so matrix has all devices.
    if ex.batch_id:
        return build_batch_summary(db, batch_id=ex.batch_id, project_id=project_id)
    return build_execution_group_summary(db, executions=[ex], group_id=ex.run_id)


def _kpi_card(label: str, value: Any, color: str) -> str:
    return (
        f"<div class='kpi' style='border-top:4px solid {color}'>"
        f"<div class='kpi-label'>{html.escape(label)}</div>"
        f"<div class='kpi-value'>{html.escape(str(value))}</div>"
        f"</div>"
    )


def _donut_svg(passed: int, failed: int, blocked: int, skipped: int, infra: int) -> str:
    parts = [
        ("#0a7a3e", passed),
        ("#b42318", failed),
        ("#b54708", blocked + skipped),
        ("#7a271a", infra),
    ]
    total = sum(v for _, v in parts) or 1
    # Conic-gradient style via SVG arcs is complex; use simple stacked bar instead for reliability.
    spans = []
    for color, val in parts:
        if val <= 0:
            continue
        spans.append(f"<div style='flex:{val};background:{color};height:14px' title='{val}'></div>")
    bar_inner = "".join(spans) or "<div style='flex:1;background:#e2e8f0;height:14px'></div>"
    return (
        "<div class='bar-chart' style='display:flex;width:100%;border-radius:8px;overflow:hidden;border:1px solid #d5dee9'>"
        f"{bar_inner}"
        "</div>"
        f"<div class='muted' style='margin-top:6px;font-size:12px'>Passed {passed} · Failed {failed} · "
        f"Blocked/Skipped {blocked + skipped} · Infra {infra}</div>"
    )


def write_professional_html(summary: dict[str, Any], *, out_path: Path) -> str:
    project = summary.get("project") or {}
    overall = summary.get("overall") or {}
    devices = summary.get("devices") or []
    matrix = summary.get("comparison_matrix") or []
    blockers = summary.get("unresolved_blockers") or []
    formulas = summary.get("formulas") or {}
    env = summary.get("environment") or {}
    timeline = summary.get("timeline") or {}
    title = f"{project.get('name') or 'Project'} — Multi-Device Execution Report"

    device_cards = "".join(
        "<div class='device-card'>"
        f"<div class='device-title'>{html.escape(str(d.get('device_name') or ''))}</div>"
        f"<div class='muted'>{html.escape(str(d.get('platform') or '').upper())} · "
        f"{html.escape(str(d.get('device_udid') or ''))}</div>"
        f"<div>OS {html.escape(str(d.get('os_version') or 'n/a'))} · Status "
        f"<span class='st-{html.escape(str(d.get('status') or ''))}'>{html.escape(str(d.get('status') or ''))}</span></div>"
        f"<div>Run <code>{html.escape(str(d.get('run_id') or ''))}</code></div>"
        f"<div class='progress'><div style='width:{float(d.get('progress_pct') or 0):.0f}%'></div></div>"
        f"<div class='muted'>{d.get('passed', 0)}P / {d.get('failed', 0)}F / {d.get('blocked', 0)}B / "
        f"{d.get('skipped', 0)}S / {d.get('error_infra', 0)}I · "
        f"Pass rate {d.get('product_pass_rate') if d.get('product_pass_rate') is not None else 'n/a'}%</div>"
        "</div>"
        for d in devices
    )

    # Matrix header
    header_cols = "".join(
        f"<th>{html.escape(str(d.get('device_name') or d.get('device_udid') or d.get('run_id')))}<br/>"
        f"<span class='muted'>{html.escape(str(d.get('platform') or '').upper())}</span></th>"
        for d in devices
    )
    matrix_body = []
    for row in matrix:
        cells_html = []
        for cell in row.get("cells") or []:
            st = str(cell.get("status") or "pending")
            cells_html.append(
                f"<td class='st-{html.escape(st)}' title='{html.escape(str(cell.get('message') or ''))}'>"
                f"{html.escape(st)}</td>"
            )
        matrix_body.append(
            "<tr>"
            f"<td><code>{html.escape(row.get('case_id') or '')}</code></td>"
            f"<td>{html.escape(row.get('title') or '')}</td>"
            f"{''.join(cells_html)}"
            "</tr>"
        )

    blocker_rows = "".join(
        "<tr>"
        f"<td><code>{html.escape(str(b.get('case_id') or ''))}</code></td>"
        f"<td>{html.escape(str(b.get('device_udid') or ''))}</td>"
        f"<td class='st-{html.escape(str(b.get('status') or ''))}'>{html.escape(str(b.get('status') or ''))}</td>"
        f"<td>{html.escape(str(b.get('failure_kind') or ''))}</td>"
        f"<td>{html.escape(str(b.get('message') or ''))}</td>"
        "</tr>"
        for b in blockers[:200]
    ) or "<tr><td colspan='5' class='muted'>No unresolved product/infra failures in this group.</td></tr>"

    cat_rows = "".join(
        "<tr>"
        f"<td>{html.escape(cat)}</td>"
        f"<td>{sum(counts.values())}</td>"
        f"<td>{counts.get('passed', 0)}</td>"
        f"<td>{counts.get('failed', 0)}</td>"
        f"<td>{counts.get('blocked', 0) + counts.get('skipped', 0)}</td>"
        f"<td>{counts.get('error', 0) + counts.get('error_infra', 0)}</td>"
        "</tr>"
        for cat, counts in (summary.get("category_coverage") or {}).items()
    ) or "<tr><td colspan='6' class='muted'>No category breakdown available.</td></tr>"

    body = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{html.escape(title)}</title>
<style>
:root {{ --navy:#0b1f3a; --ink:#0f1c2e; --muted:#475467; --line:#d5dee9; --bg:#f4f7fb; --card:#fff; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; font-family:'Segoe UI',Calibri,Arial,sans-serif; color:var(--ink); background:var(--bg); }}
.cover {{ background:linear-gradient(135deg,#0b1f3a 0%,#163a66 55%,#1d4f91 100%); color:#fff; padding:48px 40px 36px; }}
.cover h1 {{ margin:0 0 8px; font-size:28px; letter-spacing:-0.02em; }}
.cover .sub {{ opacity:.9; font-size:14px; }}
.wrap {{ padding:28px 40px 48px; max-width:1200px; margin:0 auto; }}
h2 {{ color:var(--navy); border-bottom:2px solid var(--navy); padding-bottom:6px; margin-top:28px; }}
.kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:12px; margin:16px 0; }}
.kpi {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px; }}
.kpi-label {{ font-size:11px; text-transform:uppercase; letter-spacing:.04em; color:var(--muted); }}
.kpi-value {{ font-size:24px; font-weight:700; margin-top:4px; color:var(--navy); }}
.device-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(240px,1fr)); gap:12px; }}
.device-card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px; }}
.device-title {{ font-weight:700; color:var(--navy); }}
.muted {{ color:var(--muted); font-size:12px; }}
.progress {{ height:8px; background:#e8eef6; border-radius:99px; overflow:hidden; margin:8px 0; }}
.progress > div {{ height:100%; background:#175cd3; }}
table {{ width:100%; border-collapse:collapse; background:var(--card); margin-top:10px; }}
th,td {{ border:1px solid var(--line); padding:8px 10px; font-size:12px; text-align:left; vertical-align:top; }}
th {{ background:var(--navy); color:#fff; }}
tbody tr:nth-child(even) {{ background:#f8fafc; }}
.st-passed {{ color:#0a7a3e; font-weight:700; }}
.st-failed,.st-error,.st-error_infra {{ color:#b42318; font-weight:700; }}
.st-blocked,.st-skipped {{ color:#b54708; font-weight:700; }}
.st-running {{ color:#175cd3; font-weight:700; }}
.st-pending,.st-queued,.st-not_executed,.st-not_applicable,.st-cancelled {{ color:#64748b; font-weight:600; }}
.formulas {{ background:#eef4fb; border:1px solid #c9daf0; border-radius:10px; padding:12px; font-size:12px; }}
footer {{ margin-top:32px; padding-top:12px; border-top:1px solid var(--line); color:var(--muted); font-size:11px; }}
@media print {{
  body {{ background:#fff; }}
  .cover {{ -webkit-print-color-adjust:exact; print-color-adjust:exact; }}
  .wrap {{ padding:12px; max-width:none; }}
  table {{ page-break-inside:auto; }}
  tr {{ page-break-inside:avoid; }}
}}
</style></head><body>
<section class="cover">
  <div class="sub">Mobile Automation Enterprise QA Portal</div>
  <h1>{html.escape(title)}</h1>
  <div class="sub">Report ID {html.escape(str(summary.get('report_id') or ''))} · Group {html.escape(str(summary.get('group_id') or ''))}</div>
  <div class="sub">Generated {html.escape(str(env.get('generated_at') or ''))} · TZ {html.escape(str(env.get('timezone') or ''))}</div>
</section>
<div class="wrap">
  <h2>1. Executive Summary</h2>
  <div class="kpis">
    {_kpi_card('Devices', overall.get('device_count', 0), '#175cd3')}
    {_kpi_card('Unique Cases', overall.get('unique_test_cases', 0), '#0b1f3a')}
    {_kpi_card('Passed', overall.get('passed', 0), '#0a7a3e')}
    {_kpi_card('Failed', overall.get('failed', 0), '#b42318')}
    {_kpi_card('Blocked', overall.get('blocked', 0), '#b54708')}
    {_kpi_card('Skipped', overall.get('skipped', 0), '#b54708')}
    {_kpi_card('Infra Errors', overall.get('error_infra', 0), '#7a271a')}
    {_kpi_card('Product Pass %', overall.get('product_pass_rate') if overall.get('product_pass_rate') is not None else 'n/a', '#0a7a3e')}
  </div>
  {_donut_svg(int(overall.get('passed') or 0), int(overall.get('failed') or 0), int(overall.get('blocked') or 0), int(overall.get('skipped') or 0), int(overall.get('error_infra') or 0))}
  <div class="formulas">
    <strong>Metric formulas (honest)</strong>
    <ul>
      <li>Product pass rate: {html.escape(formulas.get('product_pass_rate', ''))}</li>
      <li>Execution completion rate: {html.escape(formulas.get('execution_completion_rate', ''))} = {overall.get('execution_completion_rate') if overall.get('execution_completion_rate') is not None else 'n/a'}%</li>
    </ul>
    <div>Wall-clock: {html.escape(str(timeline.get('start') or 'n/a'))} → {html.escape(str(timeline.get('end') or 'n/a'))}
    ({timeline.get('wall_clock_duration_s') if timeline.get('wall_clock_duration_s') is not None else 'n/a'}s) · Host {html.escape(str(env.get('host_os') or ''))} · {html.escape(str(env.get('framework') or ''))}</div>
  </div>

  <h2>2. Device Comparison</h2>
  <div class="device-grid">{device_cards}</div>

  <h2>3. Test Case × Device Matrix</h2>
  <table>
    <thead><tr><th>Case ID</th><th>Test Case</th>{header_cols}</tr></thead>
    <tbody>{''.join(matrix_body)}</tbody>
  </table>

  <h2>4. Category Coverage</h2>
  <table>
    <thead><tr><th>Category</th><th>Total</th><th>Passed</th><th>Failed</th><th>Blocked/Skipped</th><th>Infra</th></tr></thead>
    <tbody>{cat_rows}</tbody>
  </table>

  <h2>5. Unresolved Blockers / Failures</h2>
  <table>
    <thead><tr><th>Case</th><th>Device</th><th>Status</th><th>Kind</th><th>Message</th></tr></thead>
    <tbody>{blocker_rows}</tbody>
  </table>

  <h2>6. Final Summary</h2>
  <p>Platforms: {html.escape(', '.join(summary.get('platforms') or []) or 'n/a')}.
  Runs: {html.escape(', '.join(summary.get('run_ids') or []))}.
  Application packages: {html.escape(', '.join((summary.get('application') or {}).get('packages') or []) or 'n/a')}.</p>
  <footer>Page generated by Mobile Automation Portal · Evidence-backed counts only · No fabricated pass rates</footer>
</div>
</body></html>"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(body, encoding="utf-8")
    return str(out_path)


def write_professional_excel(summary: dict[str, Any], *, out_path: Path) -> str:
    wb = Workbook()
    navy = PatternFill("solid", fgColor="0B1F3A")
    header_font = Font(color="FFFFFF", bold=True)
    thin = Border(
        left=Side(style="thin", color="D5DEE9"),
        right=Side(style="thin", color="D5DEE9"),
        top=Side(style="thin", color="D5DEE9"),
        bottom=Side(style="thin", color="D5DEE9"),
    )
    alt = PatternFill("solid", fgColor="F8FAFC")

    def _style_header(ws, cols: int) -> None:
        for col in range(1, cols + 1):
            cell = ws.cell(1, col)
            cell.fill = navy
            cell.font = header_font
            cell.alignment = Alignment(wrap_text=True, vertical="center")

    def _autosize(ws) -> None:
        for col in ws.columns:
            letter = get_column_letter(col[0].column)
            width = 12
            for cell in col[:40]:
                width = max(width, min(48, len(str(cell.value or "")) + 2))
            ws.column_dimensions[letter].width = width

    # Summary
    ws = wb.active
    ws.title = "Summary"
    project = summary.get("project") or {}
    overall = summary.get("overall") or {}
    env = summary.get("environment") or {}
    timeline = summary.get("timeline") or {}
    rows = [
        ("Project", project.get("name")),
        ("Project ID", project.get("id")),
        ("Report ID", summary.get("report_id")),
        ("Group / Batch ID", summary.get("group_id")),
        ("Run IDs", ", ".join(summary.get("run_ids") or [])),
        ("Platforms", ", ".join(summary.get("platforms") or [])),
        ("Host OS", env.get("host_os")),
        ("Framework", env.get("framework")),
        ("Timezone", env.get("timezone")),
        ("Start", timeline.get("start")),
        ("End", timeline.get("end")),
        ("Wall-clock duration (s)", timeline.get("wall_clock_duration_s")),
        ("Devices", overall.get("device_count")),
        ("Unique test cases", overall.get("unique_test_cases")),
        ("Device-level executions", overall.get("total_device_executions")),
        ("Passed", overall.get("passed")),
        ("Failed", overall.get("failed")),
        ("Blocked", overall.get("blocked")),
        ("Skipped", overall.get("skipped")),
        ("Infrastructure errors", overall.get("error_infra")),
        ("Product pass rate %", overall.get("product_pass_rate")),
        ("Execution completion rate %", overall.get("execution_completion_rate")),
        ("Formula: product pass rate", (summary.get("formulas") or {}).get("product_pass_rate")),
        ("Formula: completion rate", (summary.get("formulas") or {}).get("execution_completion_rate")),
        ("Generated at", env.get("generated_at")),
    ]
    ws.append(["Field", "Value"])
    _style_header(ws, 2)
    for i, (k, v) in enumerate(rows, start=2):
        ws.append([k, v])
        if i % 2 == 0:
            ws.cell(i, 1).fill = alt
            ws.cell(i, 2).fill = alt
        ws.cell(i, 1).border = thin
        ws.cell(i, 2).border = thin
    _autosize(ws)

    # Device Results
    ws_d = wb.create_sheet("Device Results")
    d_headers = [
        "Run ID",
        "Platform",
        "Device Name",
        "UDID",
        "OS",
        "App Package/Bundle",
        "Status",
        "Passed",
        "Failed",
        "Blocked",
        "Skipped",
        "Infra",
        "Total",
        "Product Pass %",
        "Completion %",
        "Duration (s)",
        "Started",
        "Finished",
    ]
    ws_d.append(d_headers)
    _style_header(ws_d, len(d_headers))
    for d in summary.get("devices") or []:
        ws_d.append(
            [
                d.get("run_id"),
                d.get("platform"),
                d.get("device_name"),
                d.get("device_udid"),
                d.get("os_version"),
                d.get("app_package"),
                d.get("status"),
                d.get("passed"),
                d.get("failed"),
                d.get("blocked"),
                d.get("skipped"),
                d.get("error_infra"),
                d.get("total"),
                d.get("product_pass_rate"),
                d.get("completion_rate"),
                d.get("duration_s"),
                d.get("started_at"),
                d.get("finished_at"),
            ]
        )
    _autosize(ws_d)

    # Comparison matrix
    ws_m = wb.create_sheet("Test Case Comparison")
    devices = summary.get("devices") or []
    m_headers = ["Case ID", "Test Case Name", "Category"] + [
        f"{d.get('device_name') or d.get('device_udid')} ({d.get('platform')})" for d in devices
    ]
    ws_m.append(m_headers)
    _style_header(ws_m, len(m_headers))
    for row in summary.get("comparison_matrix") or []:
        ws_m.append(
            [row.get("case_id"), row.get("title"), row.get("category")]
            + [((c or {}).get("status") or "not_applicable") for c in (row.get("cells") or [])]
        )
    _autosize(ws_m)

    # Failure details
    ws_f = wb.create_sheet("Failure Details")
    f_headers = ["Case ID", "Title", "Platform", "Device", "Run ID", "Status", "Failure Kind", "Message"]
    ws_f.append(f_headers)
    _style_header(ws_f, len(f_headers))
    for b in summary.get("unresolved_blockers") or []:
        ws_f.append(
            [
                b.get("case_id"),
                b.get("title"),
                b.get("platform"),
                b.get("device_udid"),
                b.get("run_id"),
                b.get("status"),
                b.get("failure_kind"),
                b.get("message"),
            ]
        )
    if not (summary.get("unresolved_blockers") or []):
        ws_f.append(["—", "No unresolved failures", "", "", "", "", "", ""])
    _autosize(ws_f)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return str(out_path)


def write_professional_pdf(summary: dict[str, Any], *, out_path: Path) -> str:
    if FPDF is None:
        raise RuntimeError("fpdf2 is required for PDF report generation")

    def _safe(text: Any) -> str:
        # Helvetica core fonts are Latin-1; strip unsupported glyphs.
        return str(text or "").encode("latin-1", "replace").decode("latin-1")

    class _PDF(FPDF):
        def header(self) -> None:
            self.set_fill_color(11, 31, 58)
            self.rect(0, 0, 210, 14, "F")
            self.set_xy(10, 4)
            self.set_text_color(255, 255, 255)
            self.set_font("Helvetica", "B", 10)
            self.cell(190, 6, "Mobile Automation Enterprise QA Portal", align="L")
            self.set_text_color(15, 28, 46)
            self.set_y(18)

        def footer(self) -> None:
            self.set_y(-12)
            self.set_font("Helvetica", "", 8)
            self.set_text_color(100, 116, 139)
            self.cell(0, 8, f"Page {self.page_no()} | Evidence-backed counts only", align="C")

    pdf = _PDF(orientation="P", unit="mm", format="A4")
    pdf.set_left_margin(12)
    pdf.set_right_margin(12)
    pdf.set_auto_page_break(auto=True, margin=16)
    pdf.add_page()
    project = summary.get("project") or {}
    overall = summary.get("overall") or {}
    env = summary.get("environment") or {}
    usable = pdf.epw

    pdf.set_font("Helvetica", "B", 14)
    pdf.multi_cell(usable, 7, _safe(f"{project.get('name') or 'Project'} - Multi-Device Execution Report"))
    pdf.set_font("Helvetica", "", 9)
    pdf.multi_cell(
        usable,
        5,
        _safe(
            f"Report {summary.get('report_id')} | Group {summary.get('group_id')} | Generated {env.get('generated_at')}"
        ),
    )
    pdf.ln(2)

    pdf.set_font("Helvetica", "B", 11)
    pdf.multi_cell(usable, 6, "Executive Summary")
    pdf.set_font("Helvetica", "", 9)
    lines = [
        f"Devices: {overall.get('device_count')} | Unique cases: {overall.get('unique_test_cases')}",
        f"Passed {overall.get('passed')} | Failed {overall.get('failed')} | Blocked {overall.get('blocked')} | "
        f"Skipped {overall.get('skipped')} | Infra {overall.get('error_infra')}",
        f"Product pass rate: {overall.get('product_pass_rate') if overall.get('product_pass_rate') is not None else 'n/a'}% "
        f"(passed/(passed+failed))",
        f"Completion rate: {overall.get('execution_completion_rate') if overall.get('execution_completion_rate') is not None else 'n/a'}%",
        f"Host: {env.get('host_os')} | Framework: Appium Python",
    ]
    for line in lines:
        pdf.multi_cell(usable, 4.5, _safe(line))

    pdf.ln(1)
    pdf.set_font("Helvetica", "B", 11)
    pdf.multi_cell(usable, 6, "Devices")
    pdf.set_font("Helvetica", "", 8)
    for d in summary.get("devices") or []:
        pdf.multi_cell(
            usable,
            4,
            _safe(
                f"- {d.get('device_name')} [{d.get('platform')}] {d.get('device_udid')} | "
                f"{d.get('passed')}P/{d.get('failed')}F/{d.get('blocked')}B/{d.get('skipped')}S/{d.get('error_infra')}I | "
                f"run {d.get('run_id')}"
            ),
        )

    pdf.ln(1)
    pdf.set_font("Helvetica", "B", 11)
    pdf.multi_cell(usable, 6, "Case x Device Matrix (status)")
    pdf.set_font("Helvetica", "", 8)
    devices = summary.get("devices") or []
    for row in (summary.get("comparison_matrix") or [])[:80]:
        statuses = " | ".join(
            f"{str((devices[i].get('device_name') if i < len(devices) else 'dev') or 'dev')[:10]}={(c or {}).get('status')}"
            for i, c in enumerate(row.get("cells") or [])
        )
        pdf.multi_cell(usable, 4, _safe(f"{row.get('case_id')}: {statuses}"))

    blockers = summary.get("unresolved_blockers") or []
    pdf.ln(1)
    pdf.set_font("Helvetica", "B", 11)
    pdf.multi_cell(usable, 6, "Unresolved Failures / Blockers")
    pdf.set_font("Helvetica", "", 8)
    if not blockers:
        pdf.multi_cell(usable, 4, "None.")
    for b in blockers[:40]:
        msg = str(b.get("message") or "")[:160]
        pdf.multi_cell(
            usable,
            4,
            _safe(
                f"- {b.get('case_id')} on {b.get('device_udid')} [{b.get('status')}] {b.get('failure_kind')}: {msg}"
            ),
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(out_path))
    return str(out_path)


def write_evidence_zip(db: Session, summary: dict[str, Any], *, out_path: Path) -> str:
    """ZIP professional reports + per-run HTML/Excel/logs + case screenshots when present."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    html_path = out_path.with_suffix(".html")
    excel_path = out_path.with_name(out_path.stem + ".xlsx")
    pdf_path = out_path.with_suffix(".pdf")
    write_professional_html(summary, out_path=html_path)
    write_professional_excel(summary, out_path=excel_path)
    try:
        write_professional_pdf(summary, out_path=pdf_path)
    except Exception:  # noqa: BLE001
        pdf_path = None  # type: ignore[assignment]

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(html_path, arcname=f"reports/{html_path.name}")
        zf.write(excel_path, arcname=f"reports/{excel_path.name}")
        if pdf_path and Path(pdf_path).is_file():
            zf.write(pdf_path, arcname=f"reports/{Path(pdf_path).name}")
        zf.writestr("reports/summary.json", json.dumps(summary, indent=2, default=str))

        for d in summary.get("devices") or []:
            run_id = d.get("run_id")
            for label, path in (
                ("html", d.get("report_html")),
                ("excel", d.get("report_excel")),
                ("junit", d.get("report_junit")),
                ("log", d.get("log_path")),
            ):
                if not path:
                    continue
                p = Path(path)
                if p.is_file():
                    zf.write(p, arcname=f"devices/{run_id}/{label}_{p.name}")
            # Case screenshots under reports_dir/run_id
            run_dir = settings.reports_dir / str(run_id)
            if run_dir.is_dir():
                for shot in run_dir.rglob("*.png"):
                    rel = shot.relative_to(run_dir)
                    zf.write(shot, arcname=f"devices/{run_id}/evidence/{rel.as_posix()}")

    return str(out_path)


def generate_professional_group_reports(
    db: Session,
    *,
    summary: dict[str, Any],
) -> dict[str, Any]:
    """Write HTML/Excel/PDF/ZIP for a group summary under data/reports/<group_id>/."""
    group_id = str(summary.get("group_id") or summary.get("batch_id") or "group")
    base = _safe_name(summary.get("filename_base") or group_id)
    out_dir = settings.reports_dir / group_id
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / f"{base}.html"
    excel_path = out_dir / f"{base}.xlsx"
    pdf_path = out_dir / f"{base}.pdf"
    zip_path = out_dir / f"{base}_evidence.zip"

    write_professional_html(summary, out_path=html_path)
    write_professional_excel(summary, out_path=excel_path)
    pdf_ok = None
    try:
        pdf_ok = write_professional_pdf(summary, out_path=pdf_path)
    except Exception as exc:  # noqa: BLE001
        pdf_ok = None
        (out_dir / f"{base}_pdf_error.txt").write_text(str(exc), encoding="utf-8")
    zip_ok = write_evidence_zip(db, summary, out_path=zip_path)

    return {
        **summary,
        "report_html": str(html_path),
        "report_excel": str(excel_path),
        "report_pdf": pdf_ok,
        "report_zip": zip_ok,
    }
