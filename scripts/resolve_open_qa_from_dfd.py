"""Re-apply the approved DFD to one project and resolve DFD-answerable QA questions (deterministic, zero AI).

Steps: snapshot → diagnosis (before) → re-apply approved DFD (node-id endpoints, newly mapped edges) →
QA sync (locator queue tags) → auto-resolution → attach diagnosis evidence → NAV-PATH-001 + TC-SEQ-001
→ snapshot. Point PORTAL_DB_PATH at a copy for a dry run. Usage:
    python scripts/resolve_open_qa_from_dfd.py --project-id 1 --out logs/resolve_qa_from_dfd.json
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import select  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.models import QAClarification, TestCase  # noqa: E402


def snapshot(db, project_id: int) -> dict:
    qa = list(db.scalars(select(QAClarification).where(QAClarification.project_id == project_id)).all())
    open_by_cat = collections.Counter(q.category for q in qa if q.status == "open")
    approved_by_src = collections.Counter(
        (json.loads(q.answer_meta_json or "{}") or {}).get("resolution_source") or "Manual QA Approval"
        for q in qa if q.status == "approved"
    )
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    nav = collections.Counter()
    for tc in cases:
        meta = (json.loads(tc.test_data or "{}") or {}).get("metadata") or {}
        nav[meta.get("nav_path_status") or "unknown"] += 1
    return {
        "qa_total": len(qa),
        "qa_open_by_category": dict(open_by_cat),
        "qa_open": sum(open_by_cat.values()),
        "qa_approved_by_source": dict(approved_by_src),
        "cases": len(cases),
        "cases_nav_path_status": dict(nav),
        "cases_sequence_status": dict(collections.Counter(tc.sequence_status or "unknown" for tc in cases)),
        "cases_approval_status": dict(collections.Counter(tc.approval_status or "unknown" for tc in cases)),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-id", type=int, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--actor", default="system:resolve-qa-from-dfd")
    args = ap.parse_args()

    from app.services.dfd_navigation import approved_version, reapply_approved_version
    from app.services.dfd_qa_diagnosis import diagnose_open_questions
    from app.services.navigation_completeness import apply_nav_path_rule
    from app.services.navigation_resolver import auto_resolve_clarifications
    from app.services.qa_clarifications import sync_qa_clarifications
    from app.services.test_case_sequence import apply_sequence_rule

    pid = args.project_id
    out: dict = {"project_id": pid, "ai_tokens_used": 0}
    with SessionLocal() as db:
        out["before"] = snapshot(db, pid)
        before = diagnose_open_questions(db, pid)
        out["diagnosis_before"] = {k: v for k, v in before.items() if k != "items"}
        v = approved_version(db, pid)
        if v is None:
            print("No approved DFD version for this project.")
            return 1
        out["reapply"] = reapply_approved_version(db, v, actor=args.actor)
        out["sync"] = sync_qa_clarifications(db, pid)
        out["auto_resolution"] = auto_resolve_clarifications(db, pid, actor=args.actor)
        after = diagnose_open_questions(db, pid, attach=True, actor=args.actor)
        out["diagnosis_after"] = {k: v for k, v in after.items() if k != "items"}
        out["diagnosis_items"] = after["items"]
        nav = apply_nav_path_rule(db, pid, actor=args.actor)
        out["nav_path"] = {k: nav.get(k) for k in ("total_cases", "before", "after", "corrected_case_ids",
                                                   "requires_reapproval_case_ids", "created_clarification_ids", "top_blocking_questions")}
        seq = apply_sequence_rule(db, pid, actor=args.actor)
        out["sequence"] = {k: v for k, v in seq.items() if k not in ("cases", "failing", "items")}
        out["after"] = snapshot(db, pid)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("before", "after", "auto_resolution")}, indent=1, default=str))
    print("reapply:", json.dumps(out["reapply"], default=str))
    print("diagnosis_after:", json.dumps(out["diagnosis_after"]["by_category_reason"], default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
