"""Import a developer locator document (e.g. Flutter QA automation identifiers) into ONE project.

Steps: snapshot -> SQLite backup (backup API) -> store versioned doc (SHA-256) + KB rule -> deterministic mapping
(spec JSON) -> developer_provided locators (Android ID / iOS ACCESSIBILITY_ID, exact values) -> QA questions for
ambiguity / shorthand / doc gaps -> close locator questions the doc fully answers -> direction answers (strict
DFD -> Figma -> device order) -> attach to test cases -> NAV-PATH-001 + TC-SEQ-001 re-apply -> snapshot.
Zero AI, no device, no live Figma. Point PORTAL_DB_PATH at a copy for a dry run (use --no-backup there).

    python scripts/import_developer_locators.py --project-id 1 --doc "C:/path/QA_AUTOMATION_IDENTIFIERS 1.md" \
        --spec scripts/developer_locator_specs/hp-sprocket-sense.json --out logs/developer_locators_import.json
"""
from __future__ import annotations

import argparse
import collections
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import select  # noqa: E402

from app.config import settings  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.models import Locator, Project, QAClarification, TestCase  # noqa: E402


def snapshot(db, project_id: int) -> dict:
    qa = list(db.scalars(select(QAClarification).where(QAClarification.project_id == project_id)).all())
    open_by_cat = collections.Counter(q.category for q in qa if q.status == "open")
    status_by_cat = collections.Counter(f"{q.category}:{q.status}" for q in qa)
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    nav = collections.Counter()
    for tc in cases:
        meta = (json.loads(tc.test_data or "{}") or {}).get("metadata") or {}
        nav[meta.get("nav_path_status") or "unknown"] += 1
    locs = collections.Counter(
        f"{l.source}|{l.platform}|{l.provenance_status}"
        for l in db.scalars(select(Locator).where(Locator.project_id == project_id)).all()
    )
    return {
        "qa_open": sum(open_by_cat.values()),
        "qa_open_by_category": dict(open_by_cat),
        "qa_status_by_category": dict(status_by_cat),
        "cases": len(cases),
        "cases_nav_path_status": dict(nav),
        "cases_sequence_status": dict(collections.Counter(tc.sequence_status or "unknown" for tc in cases)),
        "cases_approval_status": dict(collections.Counter(tc.approval_status or "unknown" for tc in cases)),
        "cases_automation_readiness": dict(collections.Counter((tc.automation_readiness or "")[:60] for tc in cases)),
        "locators": dict(locs),
    }


def backup_db(tag: str) -> str | None:
    url = settings.database_url
    if not url.startswith("sqlite:///"):
        return None
    src_path = Path(url.replace("sqlite:///", "", 1))
    dest = ROOT / "data" / "backups" / f"portal.pre-{tag}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(src_path))
    dst = sqlite3.connect(str(dest))
    with dst:
        src.backup(dst)
    ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
    src.close()
    dst.close()
    if ok != "ok":
        raise SystemExit(f"Backup integrity check failed: {ok}")
    return str(dest)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-id", type=int, required=True)
    ap.add_argument("--doc", type=Path, required=True)
    ap.add_argument("--spec", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--actor", default="system:developer-locators")
    ap.add_argument("--no-backup", action="store_true")
    ap.add_argument("--skip-direction", action="store_true")
    args = ap.parse_args()

    from app.services import developer_locators as dl
    from app.services.direction_answers import record_direction_answer
    from app.services.navigation_completeness import apply_nav_path_rule
    from app.services.test_case_sequence import apply_sequence_rule

    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    out: dict = {"started_at": datetime.now().isoformat(timespec="seconds"), "database": settings.database_url}
    out["backup"] = None if args.no_backup else backup_db("developer-locators")
    with SessionLocal() as db:
        project = db.get(Project, args.project_id)
        if project is None:
            raise SystemExit(f"Project {args.project_id} not found")
        out["before"] = snapshot(db, project.id)
        stored = dl.store_developer_doc(db, project, filename=args.doc.name, data=args.doc.read_bytes(), actor=args.actor)
        rec = stored["record"]
        dl.ensure_locator_priority_kb_rule(db)
        db.commit()
        parsed = json.loads(rec.evidence_json)["parsed"]
        out["doc"] = {**dl.doc_ref(rec), "store_status": stored["status"], "counts": parsed["counts"]}
        report = dl.build_mapping(db, project.id, parsed, spec)
        out["locators"] = dl.apply_developer_locators(db, project.id, rec, report, actor=args.actor)
        out["qa_created"] = dl.ensure_mapping_clarifications(db, project.id, rec, report, spec)
        db.commit()
        out["locator_questions"] = dl.close_answered_locator_questions(db, project.id, rec, actor=args.actor)
        db.commit()
        out["direction_answers"] = []
        if not args.skip_direction:
            for item in spec.get("direction_answers") or []:
                out["direction_answers"].append(
                    record_direction_answer(db, project.id, item["question_key"], item["candidates"],
                                            approve=bool(item.get("approve")), actor=args.actor))
            db.commit()
        out["test_cases"] = dl.attach_to_test_cases(db, project.id, rec, actor=args.actor)
        db.commit()
        nav = apply_nav_path_rule(db, project.id, regenerate_scripts=False, actor=args.actor)
        out["nav_path"] = {k: nav.get(k) for k in ("before", "after", "corrected_case_ids", "requires_reapproval_case_ids")
                           if k in nav}
        seq = apply_sequence_rule(db, project.id, actor=args.actor)
        out["tc_seq"] = {k: seq.get(k) for k in ("before", "after", "failing_by_gap", "element_verifications_added",
                                                 "requires_reapproval_case_ids", "resequenced")}
        out["tc_seq"]["corrected"] = len(seq.get("corrected_case_ids") or [])
        out["mapping"] = {
            "screens": report["screens"],
            "identifier_status_counts": report["identifier_status_counts"],
            "figma_elements_with_developer_identifier": report["figma_elements_with_developer_identifier"],
            "figma_elements_without_developer_identifier": report["figma_elements_without_developer_identifier"],
            "figma_screens_without_developer_identifier": report["figma_screens_without_developer_identifier"],
            "identifiers": report["identifiers"],
        }
        out["after"] = snapshot(db, project.id)
    out["finished_at"] = datetime.now().isoformat(timespec="seconds")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    brief = {k: out[k] for k in ("backup", "doc", "locators", "qa_created", "direction_answers", "test_cases",
                                 "nav_path", "tc_seq")}
    brief["locator_questions"] = {k: len(v) for k, v in out["locator_questions"].items()}
    brief["identifier_status_counts"] = out["mapping"]["identifier_status_counts"]
    brief["before"], brief["after"] = out["before"], out["after"]
    print(json.dumps(brief, indent=1, default=str)[:12000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
