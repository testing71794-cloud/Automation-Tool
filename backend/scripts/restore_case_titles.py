"""Restore test-case titles overwritten by the element-check import stub."""
from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import select

from app.database import SessionLocal, init_db
from app.models import Project, TestCase


def titles_from_workbook(path: Path) -> dict[str, str]:
    wb = load_workbook(path, data_only=True, read_only=True)
    found: dict[str, str] = {}
    if "Test Cases" in wb.sheetnames:
        ws = wb["Test Cases"]
        rows = ws.iter_rows(values_only=True)
        headers = [str(h).strip() if h is not None else "" for h in next(rows)]
        id_idx = headers.index("Test Case ID")
        title_idx = headers.index("Test Case Title")
        for values in rows:
            case_id = values[id_idx]
            title = values[title_idx] if title_idx < len(values) else None
            if case_id and title and str(title).strip():
                found[str(case_id).strip()] = str(title).strip()
    if "E2E Flows" in wb.sheetnames:
        ws = wb["E2E Flows"]
        rows = ws.iter_rows(values_only=True)
        headers = [str(h).strip() if h is not None else "" for h in next(rows)]
        id_idx = headers.index("Case ID")
        title_idx = headers.index("Journey / branch")
        for values in rows:
            case_id = values[id_idx]
            title = values[title_idx] if title_idx < len(values) else None
            if case_id and title and str(title).strip() and str(case_id).strip() not in found:
                found[str(case_id).strip()] = str(title).strip()
    wb.close()
    return found


def main() -> None:
    init_db()
    suite = (
        Path(__file__).resolve().parents[2]
        / "data"
        / "imports"
        / "HP_Sprocket_Sense_E2E_Automation_Ready_Test_Suite.xlsx"
    )
    if not suite.exists():
        nested = list((Path(__file__).resolve().parents[2] / "data" / "imports").rglob(suite.name))
        if not nested:
            raise SystemExit(f"Workbook not found: {suite}")
        suite = nested[0]
    source = titles_from_workbook(suite)
    db = SessionLocal()
    project = db.scalar(select(Project).where(Project.name == "HP Sprocket Sense"))
    if not project:
        raise SystemExit("HP Sprocket Sense project missing")
    rows = list(
        db.scalars(
            select(TestCase).where(
                TestCase.project_id == project.id,
                TestCase.title.like("Auto-created from element checks%"),
            )
        ).all()
    )
    restored = 0
    missing = 0
    for row in rows:
        title = source.get(row.case_id)
        if not title:
            missing += 1
            continue
        row.title = title
        restored += 1
    db.commit()
    print(f"stub_rows={len(rows)} restored={restored} missing_in_workbook={missing}")
    db.close()


if __name__ == "__main__":
    main()
