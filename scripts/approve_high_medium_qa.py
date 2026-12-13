"""Approve the QA lead's scope for a project: High/Medium analyst drafts + direction answers (Manual QA Approval).

QA lead statement: "approve the scope 'High and medium drafts, the 9 direction answers, and the Sign Up Later answer'
for project 1 (HP Sprocket Sense)". Every item goes through qa_clarifications.answer_clarification(approve=True), so
KB versioning, evidence, history, nav-flow / DFD-mapping propagation run exactly as for a human approval. Items that
fail validation are skipped and reported (never forced). Afterwards the approved DFD is re-applied and NAV-PATH-001 /
TC-SEQ-001 are recomputed. Deterministic, zero AI tokens, no device, no live Figma.

    python scripts/approve_high_medium_qa.py --project-id 1 --out logs/approve_high_medium_20261207.json
Point PORTAL_DB_PATH at a copy for a dry run.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import select  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.models import KnowledgeRecord, QAClarification, Screen, TestCase  # noqa: E402
from app.services import navigation_completeness as nc  # noqa: E402
from app.services import test_case_sequence as tcs  # noqa: E402
from app.services.dfd_navigation import approved_version  # noqa: E402
from app.services.qa_clarifications import answer_clarification  # noqa: E402

QA_STATEMENT = ("approve the scope 'High and medium drafts, the 9 direction answers, and the Sign Up Later answer' "
                "for project 1 (HP Sprocket Sense)")
STATED_AT = "2026-12-07T19:24:00+05:30"
STATED_BY = "QA lead (explicit instruction relayed by the portal user)"
ACTOR = "qa-lead"
SOURCE = "Manual QA Approval"
SIGN_UP_LATER_QA_ID = 317

# Explicitly out of scope even when answered with a High/Medium draft (QA lead's exclusion list).
EXCLUDED_IDS = set(range(285, 293)) | set(range(323, 330)) | {313, 318, 319, 320, 321, 322}
EXCLUDED_KEY_PREFIXES = ("figref:missing:",)


def _loads(raw, default):
    try:
        val = json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default
    return val if isinstance(val, type(default)) else default


def _ref(qid: int) -> str:
    return f"QA-{qid:04d}"


def snapshot(db, pid: int) -> dict:
    qa = list(db.scalars(select(QAClarification).where(QAClarification.project_id == pid)).all())
    nav = nc.audit_nav_paths(db, pid)
    seq = tcs.audit_sequence(db, pid)
    nav_blocked = {b["case_id"] for b in nav["blocked"]}
    seq_failing = {f["case_id"] for f in seq["failing"]}
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == pid)).all())
    ready = [tc.case_id for tc in cases if tc.case_id not in nav_blocked and tc.case_id not in seq_failing]
    gaps = collections.Counter(g for b in nav["blocked"] for g in set(b["gaps"]))
    seq_blockers = collections.Counter(cid for f in seq["failing"] for cid in f["blocking_clarification_ids"])
    return {
        "qa_status": dict(collections.Counter(q.status for q in qa)),
        "qa_total": len(qa),
        "test_cases_total": len(cases),
        "test_cases_blocked_nav_or_seq": len(nav_blocked | seq_failing),
        "test_cases_ready_nav_and_seq": len(ready),
        "approval_status": dict(collections.Counter(tc.approval_status for tc in cases)),
        "nav_path": {"entry": nav["entry"], "after": nav["after"], "blocked_by_gap": dict(gaps),
                     "top_blocking_questions": [{k: q[k] for k in ("ref", "blocked_case_count", "question")}
                                                for q in nav["top_blocking_questions"][:10]]},
        "tc_seq": {"entry": seq["entry"], "sequence": seq["sequence"], "after": seq["after"],
                   "failing_by_gap": seq["failing_by_gap"],
                   "top_blocking_questions": [{"ref": _ref(cid), "blocked_case_count": n}
                                              for cid, n in seq_blockers.most_common(10)]},
    }


def select_scope(db, pid: int) -> tuple[list[QAClarification], list[dict]]:
    rows = list(db.scalars(select(QAClarification).where(QAClarification.project_id == pid,
                                                         QAClarification.status == "answered")
                           .order_by(QAClarification.id)).all())
    scope, skipped = [], []
    for q in rows:
        meta = _loads(q.answer_meta_json, {})
        conf = (meta.get("ai_draft") or {}).get("confidence") if isinstance(meta.get("ai_draft"), dict) else None
        is_direction = bool(meta.get("direction_source_order")) and meta.get("pending_qa_approval") is True
        cats = [c for c, ok in (("ai_draft_" + str(conf), conf in ("high", "medium")), ("direction_answer", is_direction)) if ok]
        if not cats:
            skipped.append({"ref": _ref(q.id), "question_key": q.question_key, "reason": f"not in scope (confidence={conf})"})
            continue
        if q.id in EXCLUDED_IDS or (q.question_key or "").startswith(EXCLUDED_KEY_PREFIXES):
            skipped.append({"ref": _ref(q.id), "question_key": q.question_key, "confidence": conf,
                            "reason": "explicitly excluded by the QA lead (ambiguous duplicate-screen / reserved range) — left answered"})
            continue
        scope.append((q, cats, conf))
    return scope, skipped


def validate(db, pid: int, q: QAClarification) -> list[str]:
    problems = []
    meta = _loads(q.answer_meta_json, {})
    if not (q.answer or "").strip():
        problems.append("answer missing")
    for label, sid in (("screen_id", q.screen_id), ("to_screen_id", meta.get("to_screen_id")),
                       ("from_screen_id", meta.get("from_screen_id"))):
        if sid is None:
            continue
        s = db.get(Screen, int(sid))
        if s is None or s.project_id != pid:
            problems.append(f"{label} {sid} not in project")
        elif s.removed_at is not None:
            problems.append(f"{label} {sid} ({s.name}) was removed")
    if (q.answer or "").strip().isdigit() and meta.get("to_screen_id") not in (None, int(q.answer.strip())):
        problems.append(f"answer {q.answer} disagrees with to_screen_id {meta.get('to_screen_id')}")
    corr = meta.get("direction_corroboration") or {}
    if not (q.question_key or "").startswith("dfd:conflict:"):
        for src, c in corr.items():
            if isinstance(c, dict) and (c.get("conflict") or (c.get("answer") and str(c.get("answer")) != (q.answer or "").strip())):
                problems.append(f"conflicting evidence from {src}: {c.get('answer')}")
    draft = meta.get("ai_draft") if isinstance(meta.get("ai_draft"), dict) else {}
    if draft.get("answer") and str(draft["answer"]).strip() != (q.answer or "").strip():
        problems.append(f"stored answer differs from the reviewed draft ({draft['answer']!r})")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-id", type=int, default=1)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    pid = args.project_id
    db = SessionLocal()
    report: dict = {"project_id": pid, "db": os.environ.get("PORTAL_DB_PATH") or "data/portal.db", "ai_tokens_used": 0,
                    "qa_statement": QA_STATEMENT, "stated_by": STATED_BY, "stated_at": STATED_AT,
                    "resolution_source": SOURCE, "items": []}
    try:
        before = snapshot(db, pid)
        sul = db.get(QAClarification, SIGN_UP_LATER_QA_ID)
        sul_meta = _loads(sul.answer_meta_json, {}) if sul else {}
        report["sign_up_later_check"] = {
            "ref": _ref(SIGN_UP_LATER_QA_ID), "question_key": sul.question_key if sul else None,
            "status": sul.status if sul else None, "answer": sul.answer if sul else None,
            "answer_label": sul_meta.get("answer_label"), "resolution_source": sul_meta.get("resolution_source"),
            "ok": bool(sul and sul.project_id == pid and sul.status == "approved" and sul_meta.get("resolution_source") == SOURCE),
            "action": "verified only — not re-approved",
        }
        scope, skipped = select_scope(db, pid)
        report["skipped_answered"] = skipped
        recorded_at = datetime.now(timezone.utc).isoformat()
        for q, cats, conf in scope:
            meta = _loads(q.answer_meta_json, {})
            item = {"ref": _ref(q.id), "question_key": q.question_key, "categories": cats, "confidence": conf,
                    "answer": q.answer, "answer_label": meta.get("answer_label"),
                    "pre_approval_source": meta.get("resolution_source")}
            problems = validate(db, pid, q)
            if problems:
                item.update(result="skipped_validation", problems=problems)
                report["items"].append(item)
                continue
            evidence = {
                "qa_statement": QA_STATEMENT, "stated_by": STATED_BY, "stated_at": STATED_AT, "recorded_at": recorded_at,
                "approval_scope": cats, "pre_approval_resolution_source": meta.get("resolution_source"),
                "pre_approval_evidence": meta.get("direction_evidence") or (meta.get("ai_draft") or {}).get("reasoning"),
                "ai_draft_confidence": conf,
            }
            out = answer_clarification(db, pid, q.id, answer=q.answer or "",
                                       answer_meta={"resolution_source": SOURCE, "resolution_evidence": evidence,
                                                    "pending_qa_approval": False},
                                       approve=True, actor=ACTOR)
            db.refresh(q)
            kb = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == f"project:{pid}:qa:{q.question_key}"[:512]))
            item.update(result="approved" if out["status"] == "approved" else "not_approved", status=out["status"],
                        propagation=out.get("propagation"), approved_at=q.approved_at.isoformat() if q.approved_at else None,
                        final_source=_loads(q.answer_meta_json, {}).get("resolution_source"),
                        kb_record_id=kb.id if kb else None, kb_version=kb.version if kb else None)
            report["items"].append(item)

        v = approved_version(db, pid)
        if v is not None:
            from app.services.dfd_navigation import reapply_approved_version

            cmp_ = reapply_approved_version(db, v, actor=ACTOR)
            report["dfd_reapply"] = {"version_id": v.id, "counts": cmp_.get("comparison"), "summary": cmp_.get("summary")}
        nav = nc.apply_nav_path_rule(db, pid, actor=ACTOR)
        seq = tcs.apply_sequence_rule(db, pid, actor=ACTOR)
        report["nav_path_apply"] = {k: nav[k] for k in ("entry", "before", "after", "corrected_case_ids",
                                                        "requires_reapproval_case_ids", "created_clarification_ids")}
        report["tc_seq_apply"] = {k: seq[k] for k in ("before", "after", "resequenced", "corrected_case_ids",
                                                      "requires_reapproval_case_ids", "created_clarification_ids",
                                                      "failing_by_gap")}
        after = snapshot(db, pid)
        report["before"], report["after"] = before, after
        res = collections.Counter(i["result"] for i in report["items"])
        by_cat = collections.Counter(c for i in report["items"] if i["result"] == "approved" for c in i["categories"])
        report["summary"] = {"results": dict(res), "approved_by_category": dict(by_cat), "in_scope": len(scope),
                             "skipped_answered": len(skipped)}
    finally:
        db.close()
    text = json.dumps(report, indent=2, ensure_ascii=False, default=str)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(json.dumps(report.get("summary"), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
