from __future__ import annotations

from pathlib import Path

from sqlalchemy import func, select

from app.database import SessionLocal, init_db
from app.models import ElementCheck, Locator, RequirementMapping, TestCase
from app.services.importer import import_suite_bytes
from app.services.projects import get_active_project
from app.services.script_generator import generate_scripts


def main() -> None:
    init_db()
    db = SessionLocal()
    project = get_active_project(db)
    pid = project.id
    print("PROJECT", project.name)
    suite = Path(__file__).resolve().parents[2] / "data" / "imports" / "HP_Sprocket_Sense_E2E_Automation_Ready_Test_Suite.xlsx"
    result = import_suite_bytes(db, project_id=pid, filename=suite.name, content=suite.read_bytes())
    print("IMPORT", result.model_dump())
    scripts = generate_scripts(
        db,
        project_id=pid,
        case_ids=[
            "SENSE-UI-0003",
            "SENSE-UI-0004",
            "SENSE-UI-0005",
            "SENSE-UI-0006",
            "SENSE-E2E-002",
        ],
        platform="android",
    )
    print("SCRIPTS", len(scripts), "syntax_ok", all(s.syntax_valid for s in scripts))
    for label, model in (("TC", TestCase), ("EC", ElementCheck), ("LOC", Locator), ("REQ", RequirementMapping)):
        print(label, db.scalar(select(func.count()).select_from(model).where(model.project_id == pid)))
    onboarding = db.scalars(
        select(TestCase).where(
            TestCase.project_id == pid,
            TestCase.case_id.in_(["SENSE-UI-0003", "SENSE-UI-0004", "SENSE-UI-0005", "SENSE-UI-0006"]),
        )
    ).all()
    for row in onboarding:
        print(row.case_id, "expected_len", len(row.expected_result or ""), "has_script", row.has_script)
    db.close()


if __name__ == "__main__":
    main()
