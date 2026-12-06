from __future__ import annotations

from datetime import datetime, timezone

from app.database import SessionLocal, init_db
from app.models import Execution
from app.services.reports import generate_all_reports
from sqlalchemy import select


def main() -> None:
    init_db()
    db = SessionLocal()
    runs = db.scalars(select(Execution).where(Execution.status == "running")).all()
    for execution in runs:
        execution.status = "completed"
        execution.finished_at = datetime.now(timezone.utc)
        if execution.started_at:
            started = execution.started_at
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            execution.duration_s = (execution.finished_at - started).total_seconds()
        generate_all_reports(db, execution)
        print("completed", execution.run_id, execution.passed, execution.failed)
    db.commit()
    db.close()


if __name__ == "__main__":
    main()
