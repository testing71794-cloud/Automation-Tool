"""Requirement traceability matrix from SQLite joins — empty matrix OK."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import Workbook
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Element, Execution, ExecutionResult, FigmaVersion, GeneratedScript, Locator, Screen, TestCase

RTM_COLUMNS: tuple[str, ...] = (
    "figma_version",
    "figma_file_key",
    "screen_code",
    "screen_name",
    "element_key",
    "element_name",
    "case_id",
    "case_title",
    "locator_platform",
    "locator_strategy",
    "locator_value",
    "locator_verification",
    "script_platform",
    "script_syntax_valid",
    "last_result_status",
    "last_result_run_id",
)


def _latest_results(db: Session, project_id: int) -> dict[str, tuple[ExecutionResult, str | None]]:
    sub = (
        select(
            ExecutionResult.case_id,
            func.max(ExecutionResult.id).label("max_id"),
        )
        .where(ExecutionResult.project_id == project_id)
        .group_by(ExecutionResult.case_id)
        .subquery()
    )
    rows = db.execute(
        select(ExecutionResult, Execution.run_id)
        .join(sub, ExecutionResult.id == sub.c.max_id)
        .join(Execution, ExecutionResult.execution_id == Execution.id)
        .where(ExecutionResult.project_id == project_id)
    ).all()
    return {r.case_id: (r, run_id) for r, run_id in rows}


def build_traceability_rows(db: Session, project_id: int) -> list[dict[str, Any]]:
    latest = _latest_results(db, project_id)
    stmt = (
        select(Element, Screen, FigmaVersion)
        .join(Screen, Element.screen_id == Screen.id)
        .outerjoin(FigmaVersion, Screen.figma_version_id == FigmaVersion.id)
        .where(Element.project_id == project_id)
        .order_by(Screen.screen_code, Element.element_key)
    )
    design_rows = db.execute(stmt).all()
    if not design_rows:
        return []

    case_by_screen: dict[int, list[TestCase]] = {}
    for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all():
        if tc.screen_id is not None:
            case_by_screen.setdefault(tc.screen_id, []).append(tc)

    locators_by_case: dict[str, list[Locator]] = {}
    for loc in db.scalars(select(Locator).where(Locator.project_id == project_id)).all():
        if loc.case_id:
            locators_by_case.setdefault(loc.case_id, []).append(loc)

    scripts_by_case: dict[str, list[GeneratedScript]] = {}
    for script in db.scalars(select(GeneratedScript).where(GeneratedScript.project_id == project_id)).all():
        scripts_by_case.setdefault(script.case_id, []).append(script)

    out: list[dict[str, Any]] = []
    for element, screen, fv in design_rows:
        cases = case_by_screen.get(screen.id) or [None]
        for tc in cases:
            case_id = tc.case_id if tc else None
            locs = locators_by_case.get(case_id or "", [])
            locs = [l for l in locs if l.element_key == element.element_key] if case_id else []
            scripts = scripts_by_case.get(case_id or "", []) if case_id else []
            result_pair = latest.get(case_id) if case_id else None

            if locs:
                for loc in locs:
                    for script in scripts or [None]:
                        out.append(_rtm_row(element, screen, fv, tc, loc, script, result_pair))
            elif scripts:
                for script in scripts:
                    out.append(_rtm_row(element, screen, fv, tc, None, script, result_pair))
            else:
                out.append(_rtm_row(element, screen, fv, tc, None, None, result_pair))
    return out


def _rtm_row(
    element: Element,
    screen: Screen,
    fv: FigmaVersion | None,
    tc: TestCase | None,
    loc: Locator | None,
    script: GeneratedScript | None,
    result_pair: tuple[ExecutionResult, str | None] | None,
) -> dict[str, Any]:
    result = result_pair[0] if result_pair else None
    run_id = result_pair[1] if result_pair else None
    return {
        "figma_version": (fv.version_id if fv and fv.version_id else fv.source_hash if fv else None),
        "figma_file_key": fv.file_key if fv else None,
        "screen_code": screen.screen_code,
        "screen_name": screen.name,
        "element_key": element.element_key,
        "element_name": element.name,
        "case_id": tc.case_id if tc else None,
        "case_title": tc.title if tc else None,
        "locator_platform": loc.platform if loc else None,
        "locator_strategy": loc.strategy if loc else None,
        "locator_value": loc.value if loc else None,
        "locator_verification": loc.verification_status if loc else None,
        "script_platform": script.platform if script else None,
        "script_syntax_valid": script.syntax_valid if script else None,
        "last_result_status": result.status if result else None,
        "last_result_run_id": run_id,
    }


def build_traceability_matrix(db: Session, project_id: int, project_name: str) -> dict[str, Any]:
    rows = build_traceability_rows(db, project_id)
    return {
        "project_id": project_id,
        "project_name": project_name,
        "row_count": len(rows),
        "columns": list(RTM_COLUMNS),
        "rows": rows,
    }


def write_traceability_workbook(db: Session, project_id: int, dest: Path) -> Path:
    matrix = build_traceability_rows(db, project_id)
    dest.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "RTM"
    ws.append(list(RTM_COLUMNS))
    for row in matrix:
        ws.append([row.get(c) for c in RTM_COLUMNS])
    wb.save(dest)
    return dest