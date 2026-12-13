"""Store Figma export files (PDF/PNG/JPG/ZIP) as versioned project references and apply them (deterministic, zero AI).

Steps: SQLite backup (backup API) → snapshot → store + parse each file → missing-screen report → QA clarifications →
enrich test cases on mapped screens → new draft cases for mapped screens without cases → NAV-PATH-001 + TC-SEQ-001 →
snapshot. Locators are never created from these files. Usage:
    python scripts/ingest_figma_reference_docs.py --project-id 1 --out logs/figma_reference_ingest.json FILE [FILE ...]
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import func, select  # noqa: E402

from app.database import SessionLocal, engine  # noqa: E402
from app.migrations import _backup  # noqa: E402
from app.models import Locator, Project, QAClarification, TestCase  # noqa: E402
from app.services.figma_reference_docs import (  # noqa: E402
    apply_reference_docs,
    build_reference_report,
    list_reference_docs,
    parse_record,
    serialize_record,
    store_reference_upload,
)


def snapshot(db, project_id: int) -> dict:
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    qa = collections.Counter(q.status for q in db.scalars(select(QAClarification).where(QAClarification.project_id == project_id)).all())
    return {
        "test_cases": len(cases),
        "approval": dict(collections.Counter(tc.approval_status for tc in cases)),
        "sequence_status": dict(collections.Counter(tc.sequence_status for tc in cases)),
        "with_figma_export_reference": sum(1 for tc in cases if "[Figma export reference]" in (tc.expected_result or "")),
        "qa": dict(qa),
        "locators": int(db.scalar(select(func.count()).select_from(Locator).where(Locator.project_id == project_id)) or 0),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-id", type=int, required=True)
    ap.add_argument("--out", type=Path, default=ROOT / "logs" / "figma_reference_ingest.json")
    ap.add_argument("--actor", default="system:figma-reference-ingest")
    ap.add_argument("--reparse", action="store_true", help="re-parse every stored reference version (after parser fixes)")
    ap.add_argument("files", nargs="*", type=Path)
    args = ap.parse_args()
    if not args.files and not args.reparse:
        ap.error("give FILE(s) and/or --reparse")

    raw = engine.raw_connection()
    try:
        backup = _backup(raw.driver_connection, engine.url.database, "pre-figma-reference-docs")
    finally:
        raw.close()
    out: dict = {"backup": str(backup) if backup else None, "files": []}
    with SessionLocal() as db:
        project = db.get(Project, args.project_id)
        if project is None:
            raise SystemExit(f"Project {args.project_id} not found")
        out["before"] = snapshot(db, project.id)
        for path in args.files:
            t = time.time()
            res = store_reference_upload(db, project, filename=path.name, data=path.read_bytes(), actor=args.actor, parse=True)
            rec = serialize_record(res["record"])
            out["files"].append({"file": path.name, "status": res["status"], "message": res["message"], "document": rec["document"],
                                 "version_no": rec["version_no"], "frames": rec["frame_count"], "error_messages": rec["error_message_count"],
                                 "sha256": rec["sha256"] if res["status"] == "stored" else None, "seconds": round(time.time() - t, 1)})
            print(json.dumps(out["files"][-1], ensure_ascii=False), flush=True)
        if args.reparse:
            for doc in list_reference_docs(db, project.id):
                t = time.time()
                rec = serialize_record(parse_record(db, project.id, doc["id"]))
                out["files"].append({"reparsed": doc["filename"], "document": rec["document"], "version_no": rec["version_no"],
                                     "frames": rec["frame_count"], "parse_status": rec["parse_status"], "seconds": round(time.time() - t, 1)})
                print(json.dumps(out["files"][-1], ensure_ascii=False), flush=True)
        out["apply"] = apply_reference_docs(db, project.id, actor=args.actor)
        out["report"] = build_reference_report(db, project.id)
        out["after"] = snapshot(db, project.id)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("backup", "before", "after")}, indent=1, default=str))
    print(json.dumps({k: v for k, v in out["apply"].items() if k != "report"}, indent=1, default=str)[:4000])


if __name__ == "__main__":
    main()
