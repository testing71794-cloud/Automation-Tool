"""Soft-remove repeated same-name screens of one project (reversible via POST /api/projects/{id}/screens/restore).

Only the screen names passed with --names are acted on; every other exact-name duplicate group is reported only.
Keep rule per group: most elements -> most linked test cases + QA references -> lowest screen id.
A copy referenced by an approved test case or approved QA clarification is never removed (reported as blocked).
Deterministic, zero AI, no device, no live Figma. Uses screen_removal.remove_screens (soft remove, rows kept).
    python scripts/remove_duplicate_screens.py --project-id 1 --names-file <json list> --out logs/x.json [--apply]
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import func, or_, select  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.models import (  # noqa: E402
    DfdNavigationEdge,
    DfdScreenMapping,
    Element,
    Locator,
    NavFlow,
    QAClarification,
    Screen,
    TestCase,
)
from app.services import navigation_completeness as nc  # noqa: E402
from app.services import test_case_sequence as tcs  # noqa: E402
from app.services.screen_removal import remove_screens  # noqa: E402

ACTOR = "portal-user (explicit request: repeated screens)"


def backup_db(tag: str) -> str:
    src = Path(os.environ.get("PORTAL_DB_PATH") or ROOT / "data" / "portal.db")
    dest = ROOT / "data" / "backups" / f"portal.{tag}-{datetime.now():%Y%m%d-%H%M%S}.db"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(src) as s, sqlite3.connect(dest) as d:
        s.backup(d)
    return str(dest.relative_to(ROOT))


def _count(db, model, *where) -> int:
    return int(db.scalar(select(func.count()).select_from(model).where(*where)) or 0)


def links(db, pid: int, s: Screen) -> dict:
    node = s.figma_node_id or "\u0000"
    like = f"%{node}%"
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == pid, or_(
        TestCase.screen_id == s.id, TestCase.steps.like(like), TestCase.figma_reference.like(like),
        TestCase.source_trace.like(like)))).all())
    qa = list(db.scalars(select(QAClarification).where(QAClarification.project_id == pid, or_(
        QAClarification.screen_id == s.id, QAClarification.figma_node_id == node, QAClarification.evidence_json.like(like),
        QAClarification.impacted_json.like(like), QAClarification.answer_meta_json.like(like)))).all())
    maps = list(db.scalars(select(DfdScreenMapping).where(DfdScreenMapping.project_id == pid, DfdScreenMapping.screen_id == s.id)).all())
    edges = list(db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.project_id == pid, or_(
        DfdNavigationEdge.source_screen_id == s.id, DfdNavigationEdge.target_screen_id == s.id))).all())
    return {
        "elements": _count(db, Element, Element.project_id == pid, Element.screen_id == s.id),
        "locators": _count(db, Locator, Locator.project_id == pid, Locator.screen_id == s.id),
        "nav_flows": _count(db, NavFlow, NavFlow.project_id == pid, or_(NavFlow.from_screen_id == s.id, NavFlow.to_screen_id == s.id)),
        "test_cases": [c.case_id for c in cases],
        "approved_test_cases": [c.case_id for c in cases if (c.approval_status or "").lower() == "approved"],
        "draft_test_cases": [c.case_id for c in cases if (c.approval_status or "").lower() != "approved"],
        "qa_refs": [f"QA-{q.id:04d}:{q.status}" for q in qa],
        "qa_direct": [f"QA-{q.id:04d}:{q.status}" for q in qa if q.screen_id == s.id],
        "approved_qa": [f"QA-{q.id:04d}" for q in qa if q.status == "approved"],
        "dfd_mappings": [f"{m.id}:{m.status}" for m in maps],
        "dfd_edges": dict(collections.Counter(e.status for e in edges)),
    }


def snapshot(db, pid: int) -> dict:
    nav = nc.audit_nav_paths(db, pid)
    seq = tcs.audit_sequence(db, pid)
    qa = collections.Counter(db.scalars(select(QAClarification.status).where(QAClarification.project_id == pid)).all())
    return {
        "screens_active": _count(db, Screen, Screen.project_id == pid, Screen.removed_at.is_(None)),
        "test_cases": _count(db, TestCase, TestCase.project_id == pid),
        "qa_status": dict(qa),
        "nav_path_after": nav["after"],
        "tc_seq_after": seq["after"],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-id", type=int, default=1)
    ap.add_argument("--names-file", required=True, help="JSON list of exact screen names to de-duplicate")
    ap.add_argument("--out", default=None)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    pid = args.project_id
    wanted = set(json.loads(Path(args.names_file).read_text(encoding="utf-8")))
    report: dict = {"project_id": pid, "apply": args.apply, "ai_tokens_used": 0}
    if args.apply:
        report["backup"] = backup_db("pre-remove-duplicate-screens")
    db = SessionLocal()
    try:
        report["before"] = snapshot(db, pid)
        active = list(db.scalars(select(Screen).where(Screen.project_id == pid, Screen.removed_at.is_(None))).all())
        groups: dict[str, list[Screen]] = collections.defaultdict(list)
        for s in active:
            groups[s.name].append(s)
        dupes = {n: sorted(g, key=lambda s: s.id) for n, g in groups.items() if len(g) > 1}
        report["requested_names_without_duplicates"] = sorted(n for n in wanted if n not in dupes)
        report["other_duplicate_groups_not_touched"] = {
            n: [s.id for s in g] for n, g in sorted(dupes.items()) if n not in wanted
        }
        decisions, to_remove = [], []
        for name in sorted(n for n in dupes if n in wanted):
            info = {s.id: links(db, pid, s) for s in dupes[name]}
            keep = sorted(dupes[name], key=lambda s: (-info[s.id]["elements"],
                                                      -(len(info[s.id]["test_cases"]) + len(info[s.id]["qa_direct"])), s.id))[0]
            for s in dupes[name]:
                if s.id == keep.id:
                    continue
                li = info[s.id]
                blocked = li["approved_test_cases"] or li["approved_qa"]
                d = {"name": name, "kept_id": keep.id, "kept_code": keep.screen_code, "removed_id": None if blocked else s.id,
                     "candidate_id": s.id, "candidate_code": s.screen_code, "kept_links": info[keep.id], "candidate_links": li}
                if blocked:
                    d["blocked_reason"] = f"approved links: cases {li['approved_test_cases']} qa {li['approved_qa']}"
                else:
                    d["reason"] = ("same name as kept copy; kept copy chosen by elements "
                                   f"{info[keep.id]['elements']} vs {li['elements']}, direct TC+QA links "
                                   f"{len(info[keep.id]['test_cases']) + len(info[keep.id]['qa_direct'])} vs "
                                   f"{len(li['test_cases']) + len(li['qa_direct'])}, then lowest id")
                    to_remove.append(s.id)
                decisions.append(d)
        report["decisions"] = decisions
        report["draft_cases_needing_relink"] = sorted({c for d in decisions if d["removed_id"] for c in d["candidate_links"]["draft_test_cases"]})
        if args.apply and to_remove:
            report["removal"] = remove_screens(db, pid, to_remove, user=ACTOR,
                                               reason="Repeated same-name screen (duplicate copy); user request")
            nav = nc.apply_nav_path_rule(db, pid, actor=ACTOR)
            seq = tcs.apply_sequence_rule(db, pid, actor=ACTOR)
            report["nav_path_apply"] = {k: nav.get(k) for k in ("before", "after", "corrected_case_ids", "created_clarification_ids")}
            report["tc_seq_apply"] = {k: seq.get(k) for k in ("before", "after", "corrected_case_ids", "created_clarification_ids")}
            report["after"] = snapshot(db, pid)
    finally:
        db.close()
    text = json.dumps(report, indent=2, ensure_ascii=False, default=str)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
