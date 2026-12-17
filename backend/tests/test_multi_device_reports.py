"""Professional multi-device report builders — evidence-backed, no fabricated counts."""
from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from app.database import SessionLocal
from app.models import Execution, ExecutionResult, Project, TestCase
from app.services.execution_multi_device_reports import (
    build_execution_group_summary,
    generate_professional_group_reports,
)


def test_group_summary_matrix_and_professional_artifacts():
    with SessionLocal() as db:
        suffix = uuid4().hex[:8]
        project = Project(name=f"MD Report {suffix}", slug=f"md-report-{suffix}", is_active=True)
        db.add(project)
        db.commit()
        db.refresh(project)

        for j in range(1, 4):
            db.add(
                TestCase(
                    project_id=project.id,
                    case_id=f"AUTO-UI-{j:04d}",
                    title=f"Case {j}",
                    module="Onboarding",
                    test_type="UI Verification",
                    approval_status="approved",
                )
            )
        db.commit()

        batch = f"batch-md-{suffix}"
        runs = []
        for i, (plat, udid, statuses) in enumerate(
            [
                ("android", "ANDROID-1", ["passed", "failed", "passed"]),
                ("ios", "IOS-1", ["passed", "passed", "blocked"]),
            ]
        ):
            ex = Execution(
                project_id=project.id,
                run_id=f"run-md-{suffix}-{i}",
                platform=plat,
                device_udid=udid,
                device_name=f"Device {i}",
                os_version="16",
                app_package="com.example.app",
                status="completed",
                total=3,
                passed=sum(1 for s in statuses if s == "passed"),
                failed=sum(1 for s in statuses if s == "failed"),
                blocked=sum(1 for s in statuses if s == "blocked"),
                skipped=0,
                error_infra=0,
                batch_id=batch,
            )
            db.add(ex)
            db.flush()
            for j, st in enumerate(statuses):
                db.add(
                    ExecutionResult(
                        project_id=project.id,
                        execution_id=ex.id,
                        case_id=f"AUTO-UI-{j + 1:04d}",
                        status=st,
                        message=f"{st} on {udid}",
                        failure_kind="assertion" if st == "failed" else ("qa_blocked" if st == "blocked" else None),
                        duration_s=1.5,
                    )
                )
            runs.append(ex)
        db.commit()
        for ex in runs:
            db.refresh(ex)

        summary = build_execution_group_summary(db, executions=runs, group_id=batch)
        assert summary["overall"]["device_count"] == 2
        assert summary["overall"]["unique_test_cases"] == 3
        assert summary["overall"]["passed"] == 4
        assert summary["overall"]["failed"] == 1
        assert summary["overall"]["blocked"] == 1
        assert summary["overall"]["product_pass_rate"] == 80.0
        assert len(summary["comparison_matrix"]) == 3
        row2 = next(r for r in summary["comparison_matrix"] if r["case_id"] == "AUTO-UI-0002")
        assert row2["cells"][0]["status"] == "failed"
        assert row2["cells"][1]["status"] == "passed"

        out = generate_professional_group_reports(db, summary=summary)
        assert Path(out["report_html"]).is_file()
        assert Path(out["report_excel"]).is_file()
        assert out.get("report_pdf") and Path(out["report_pdf"]).is_file()
        assert Path(out["report_zip"]).is_file()
        html = Path(out["report_html"]).read_text(encoding="utf-8")
        assert "Multi-Device Execution Report" in html
        assert "AUTO-UI-0001" in html
