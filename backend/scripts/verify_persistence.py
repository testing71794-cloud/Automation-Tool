from __future__ import annotations

import httpx
from sqlalchemy import func, select

from app.database import SessionLocal, init_db
from app.models import Execution, TestCase
from app.services.projects import get_active_project


def main() -> None:
    init_db()
    db = SessionLocal()
    project = get_active_project(db)
    pid = project.id
    tc = db.scalar(select(func.count()).select_from(TestCase).where(TestCase.project_id == pid)) or 0
    ex = db.scalar(select(func.count()).select_from(Execution).where(Execution.project_id == pid)) or 0
    print("PROJECT", project.name)
    print("DB_TC", tc)
    print("DB_EXECUTIONS", ex)
    for cid in ["SENSE-UI-0003", "SENSE-UI-0004", "SENSE-UI-0005", "SENSE-UI-0006"]:
        row = db.scalar(select(TestCase).where(TestCase.project_id == pid, TestCase.case_id == cid))
        print(cid, row.android_status if row else "missing")
    db.close()
    try:
        r = httpx.get("http://127.0.0.1:8000/api/health", timeout=3)
        print("API", r.json())
    except Exception as exc:  # noqa: BLE001
        print("API_DOWN", exc)


if __name__ == "__main__":
    main()