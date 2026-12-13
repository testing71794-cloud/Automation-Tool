"""Import an ATP test-specification workbook (.xlsx) into one project (deterministic, zero AI, no device, no Figma).

1. Store the workbook versioned under data/reference_docs/<slug>/atp_sheets/v<n>/ (+ manifest) and register it as an
   approved project-requirement KB record (historical Pass/Fail columns are never read).
2. Record ATP-evidenced answers on open QA questions (status 'answered', pending QA approval — never approved).
3. Raise ATP vs Figma / developer-document conflicts as QA clarifications citing both sources.
4. Create DRAFT AUTO-ATP-* cases for ATP cases without a portal equivalent (NAV-PATH-001 + TC-SEQ-001 applied);
   cases without a confirmed target screen stay blocked_by_qa with a grouped QA question per ATP section.

    python scripts/import_atp_sheet.py --spec scripts/atp_specs/<spec>.json --out logs/x.json [--apply]
Without --apply the run uses a temporary copy of the database and a temporary reference-docs folder.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ACTOR = "system:atp-reference (explicit user request: ATP sheet answers + missing cases)"


def backup_db(src: Path, tag: str) -> str:
    dest = ROOT / "data" / "backups" / f"portal.{tag}-{datetime.now():%Y%m%d-%H%M%S}.db"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(src) as s, sqlite3.connect(dest) as d:
        s.backup(d)
    return str(dest.relative_to(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--keep-dry-db", action="store_true", help="keep the temporary dry-run database for inspection")
    args = ap.parse_args()
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    pid = int(spec["project_id"])
    live_db = Path(os.environ.get("PORTAL_DB_PATH") or ROOT / "data" / "portal.db")
    report: dict = {"project_id": pid, "apply": args.apply, "ai_tokens_used": 0, "spec": args.spec,
                    "historical_pass_fail_imported": False}
    tmp = None
    if args.apply:
        report["backup"] = backup_db(live_db, "pre-atp-import")
    else:
        tmp = Path(tempfile.mkdtemp(prefix="atp_dry_"))
        with sqlite3.connect(live_db) as s, sqlite3.connect(tmp / "portal.db") as d:
            s.backup(d)
        os.environ["PORTAL_DB_PATH"] = str(tmp / "portal.db")
        os.environ["REFERENCE_DOCS_DIR"] = str(tmp / "data" / "reference_docs")
        report["dry_run_db"] = str(tmp / "portal.db")

    sys.path.insert(0, str(ROOT / "backend"))
    from sqlalchemy import func, select

    from app.config import settings
    from app.database import SessionLocal
    from app.models import QAClarification, TestCase
    from app.services import atp_reference as atp
    from app.services import navigation_completeness as nc
    from app.services import test_case_sequence as tcs

    if tmp is not None:
        settings.reference_docs_dir = tmp / "data" / "reference_docs"

    def snapshot(db) -> dict:
        qa = collections.Counter(db.scalars(select(QAClarification.status).where(QAClarification.project_id == pid)).all())
        cases = list(db.scalars(select(TestCase).where(TestCase.project_id == pid)).all())
        blocked = sum(1 for c in cases if "blocked" in (c.automation_readiness or "").lower())
        return {"test_cases": len(cases), "qa_status": dict(qa), "cases_blocked": blocked,
                "atp_cases": sum(1 for c in cases if (c.case_id or "").startswith(f"{atp.CASE_PREFIX}-")),
                "approved_cases": sum(1 for c in cases if (c.approval_status or "").lower() == "approved")}

    wb = Path(spec["workbook"])
    data = wb.read_bytes()
    db = SessionLocal()
    try:
        report["before"] = snapshot(db)
        stored = atp.store_atp_workbook(db, pid, wb.name, data, uploaded_by=ACTOR, source_path=str(wb),
                                        sheet_precedence=spec.get("sheet_precedence"))
        report["workbook"] = stored
        answers = []
        for a in spec.get("answers") or []:
            try:
                answers.append(atp.record_atp_answer(db, pid, question_key=a["question_key"], answer=a["answer"],
                                                     evidence=a["evidence"], confidence=a["confidence"],
                                                     reasoning=a["reasoning"], answer_meta=a.get("answer_meta"), actor=ACTOR))
            except (atp.AtpError, LookupError) as exc:
                answers.append({"status": "error", "question_key": a["question_key"], "error": str(exc)})
        report["answers"] = answers
        report["not_answered"] = spec.get("not_answered") or []
        report["conflicts"] = [atp.raise_conflict(db, pid, c, actor=ACTOR) for c in spec.get("conflicts") or []]
        created = atp.create_missing_cases(db, pid, spec["screen_rules"], exclude_sections=spec.get("exclude_sections") or [],
                                           actor=ACTOR)
        plan = created.pop("plan")
        report["cases"] = created
        report["plan_summary"] = {
            "existing_equivalent": [{"atp": p["test_id"], "case_id": p["case_id"]} for p in plan if p["decision"] == "existing_equivalent"],
            "mapping_status_of_new": dict(collections.Counter(p["mapping"]["status"] for p in plan if p["decision"] == "new")),
        }
        ids = created["inserted_case_ids"]
        rows = list(db.scalars(select(TestCase).where(TestCase.project_id == pid, TestCase.case_id.in_(ids or ["-"]))).all())
        report["new_cases"] = [{"case_id": r.case_id, "atp": created["new_case_map"].get(r.case_id), "screen_id": r.screen_id,
                                "test_type": r.test_type, "readiness": r.automation_readiness, "approval": r.approval_status}
                               for r in sorted(rows, key=lambda r: r.case_id)]
        nav = nc.audit_nav_paths(db, pid)
        seq = tcs.audit_sequence(db, pid)
        report["nav_path_after"] = nav["after"]
        report["tc_seq_after"] = seq["after"]
        report["after"] = snapshot(db)
        report["max_serial"] = db.scalar(select(func.max(TestCase.serial_no)).where(TestCase.project_id == pid))
    finally:
        db.close()
    text = json.dumps(report, indent=2, ensure_ascii=False, default=str)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("before", "after", "answers", "conflicts", "plan_summary", "nav_path_after", "tc_seq_after")
                      if k in report}, indent=1, ensure_ascii=False, default=str)[:12000])
    if tmp is not None and not args.keep_dry_db:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
