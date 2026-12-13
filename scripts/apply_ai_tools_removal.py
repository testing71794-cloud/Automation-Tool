"""QA lead decision 2026-12-07: only the listed AI tools stay in the app; every other AI tool is deleted.

Deterministic, zero AI, no device, no live Figma. Nothing is deleted:
  * AI tool screens that exist only for a removed tool are soft-removed via screen_removal.remove_screens (reversible).
  * Developer identifiers of removed tools are marked ``not_in_app`` (spec ``not_in_app`` section, rows kept).
  * Test cases whose only purpose is a removed tool get scope ``out_of_scope — …``; stale 'Coming Soon' UI cases get
    ``needs_revalidation — …``. The previous scope is kept in test_data.metadata.scope_history. Approval is untouched.
  * QA question statuses are not changed (no 'out of scope' QA status exists); removed-tool questions are listed.
Default is a dry run on a temp copy of the DB; ``--apply`` writes to the live DB after a sqlite3-API backup.
    python scripts/apply_ai_tools_removal.py --spec scripts/ai_tools_removal_specs/hp-sprocket-sense-20261207.json --out logs/x.json [--apply]
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE_DB = Path(os.environ.get("PORTAL_DB_PATH") or ROOT / "data" / "portal.db")


def _copy_db(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(src) as s, sqlite3.connect(dest) as d:
        s.backup(d)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-id", type=int, default=1)
    ap.add_argument("--spec", required=True)
    ap.add_argument("--dev-spec", default=str(ROOT / "scripts" / "developer_locator_specs" / "hp-sprocket-sense.json"))
    ap.add_argument("--out", default=None)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    report: dict = {"project_id": args.project_id, "apply": args.apply, "ai_tokens_used": 0}
    if args.apply:
        dest = ROOT / "data" / "backups" / f"portal.pre-ai-tools-removal-{datetime.now():%Y%m%d-%H%M%S}.db"
        _copy_db(LIVE_DB, dest)
        report["backup"] = str(dest.relative_to(ROOT))
    else:
        tmp = Path(tempfile.mkdtemp(prefix="ai-removal-")) / "portal.db"
        _copy_db(LIVE_DB, tmp)
        os.environ["PORTAL_DB_PATH"] = str(tmp)
        report["dry_run_db"] = str(tmp)
    sys.path.insert(0, str(ROOT / "backend"))
    run(args, report)
    text = json.dumps(report, indent=2, ensure_ascii=False, default=str)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


def run(args, report: dict) -> None:  # noqa: ANN001
    from sqlalchemy import func, select

    from app.database import SessionLocal
    from app.models import KnowledgeRecord, Locator, QAClarification, Screen, TestCase
    from app.services import developer_locators as dl
    from app.services import navigation_completeness as nc
    from app.services import test_case_sequence as tcs
    from app.services.dashboard_cache import invalidate_dashboard_cache
    from app.services.screen_removal import remove_screens

    pid = args.project_id
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    dev_spec = json.loads(Path(args.dev_spec).read_text(encoding="utf-8"))
    nia = dev_spec.get("not_in_app") or {}
    nia_ids: dict[str, str] = nia.get("identifiers") or {}
    actor = spec["actor"]
    now = datetime.now(timezone.utc).isoformat()

    db = SessionLocal()
    try:
        rec = dl.current_record(db, pid)
        doc_text = Path(rec.evidence_ref).read_text(encoding="utf-8")
        doc_ids = set(re.findall(r"`([a-z][a-z0-9]+(?:_[a-z0-9{}]+)+)`", doc_text))

        def unmatched() -> dict:
            have: set[str] = set()
            for ek, val in db.execute(select(Locator.element_key, Locator.value).where(Locator.project_id == pid)).all():
                for k in {ek or "", val or ""}:
                    m = re.search(r"([a-z][a-z0-9]+(?:_[a-z0-9]+)+)", k)
                    if m:
                        have.add(m.group(1))
            raw = sorted(i for i in doc_ids if i not in have)
            return {"raw_not_in_portal": len(raw), "not_in_app_excluded": sorted(i for i in raw if i in nia_ids),
                    "unmatched": [i for i in raw if i not in nia_ids], "unmatched_count": len([i for i in raw if i not in nia_ids]),
                    "unmatched_ai": [i for i in raw if i.startswith("ai_") and i not in nia_ids]}

        def snapshot() -> dict:
            nav = nc.audit_nav_paths(db, pid)
            seq = tcs.audit_sequence(db, pid)
            cases = list(db.scalars(select(TestCase).where(TestCase.project_id == pid)).all())
            qa = collections.Counter(db.scalars(select(QAClarification.status).where(QAClarification.project_id == pid)).all())
            scope = collections.Counter(
                "out_of_scope" if (c.scope or "").startswith("out_of_scope") else
                "needs_revalidation" if (c.scope or "").startswith("needs_revalidation") else "in_scope" for c in cases)
            dev_prov = collections.Counter(db.scalars(select(Locator.provenance_status).where(
                Locator.project_id == pid, Locator.source == dl.SOURCE)).all())
            return {
                "screens_active": int(db.scalar(select(func.count()).select_from(Screen).where(
                    Screen.project_id == pid, Screen.removed_at.is_(None))) or 0),
                "test_cases": len(cases), "test_case_scope": dict(scope),
                "approval_status": dict(collections.Counter(c.approval_status for c in cases)),
                "nav_path": nav["after"], "tc_seq": seq["after"], "qa_status": dict(qa),
                "developer_locator_provenance": dict(dev_prov), "developer_identifiers": unmatched() | {"unmatched": None},
            }

        before_unmatched = unmatched()
        report["before"] = snapshot()
        report["before_unmatched_ids"] = before_unmatched["unmatched"]

        # 1. screens — only screens whose sole purpose is a removed tool
        screen_ids = [int(s) for s in spec.get("remove_screen_ids") or []]
        report["screen_decisions"] = spec.get("screen_decisions")
        if screen_ids:
            report["screen_removal"] = remove_screens(db, pid, screen_ids, user=actor, reason=spec["reason"])
        else:
            report["screen_removal"] = {"removed": 0, "note": "no active portal screen exists only for a removed AI tool"}

        # 2. developer identifiers of removed tools -> not_in_app (rows kept)
        decision = {k: v for k, v in nia.items() if k != "identifiers"}
        marked = []
        for loc in db.scalars(select(Locator).where(Locator.project_id == pid, Locator.source == dl.SOURCE,
                                                    Locator.value.in_(list(nia_ids)))).all():
            if loc.provenance_status != dl.PROV:
                continue
            notes = dl._loads(loc.notes, {})
            notes["not_in_app"] = {**decision, "reason": nia_ids[loc.value], "previous_provenance_status": loc.provenance_status,
                                   "previous_verification_status": loc.verification_status}
            loc.provenance_status, loc.verification_status, loc.notes = dl.PROV_NOT_IN_APP, "stale", dl._dumps(notes)
            marked.append({"id": loc.id, "value": loc.value, "platform": loc.platform, "screen_id": loc.screen_id})
        report["developer_locators_marked_not_in_app"] = marked

        # 3. test cases — scope only, approval untouched
        def set_scope(case_ids: list[str], prefix: str, reason: str) -> list[dict]:
            done = []
            for tc in db.scalars(select(TestCase).where(TestCase.project_id == pid, TestCase.case_id.in_(case_ids))).all():
                if (tc.scope or "").startswith(prefix):
                    continue
                new_scope = f"{prefix} — {reason}" + (f" | previous scope: {tc.scope}" if tc.scope else "")
                td = dl._loads(tc.test_data, {})
                td = td if isinstance(td, dict) else {}
                meta = dict(td.get("metadata") or {})
                hist = list(meta.get("scope_history") or [])
                hist.append({"ts": now, "previous_scope": tc.scope, "new_scope": new_scope, "actor": actor,
                             "statement": nia.get("statement"), "resolution_source": "Manual QA Approval"})
                meta["scope_history"] = hist
                meta["scope_status"] = prefix
                td["metadata"] = meta
                tc.test_data = dl._dumps(td)
                tc.scope = new_scope
                done.append({"case_id": tc.case_id, "approval_status": tc.approval_status, "module": tc.module})
            return done

        report["cases_out_of_scope"] = set_scope(spec.get("out_of_scope_case_ids") or [], "out_of_scope", spec["out_of_scope_reason"])
        report["cases_needs_revalidation"] = set_scope(spec.get("needs_revalidation_case_ids") or [], "needs_revalidation",
                                                       spec["needs_revalidation_reason"])
        report["case_judgements"] = spec.get("case_judgements")

        # 4. decision record (approved project requirement, Manual QA Approval)
        seed = f"project:{pid}:qa-decision:ai-tools-removed-20261207"
        kb = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == seed))
        body = {"statement": nia.get("statement"), "decided_by": nia.get("decided_by"), "decided_at": nia.get("decided_at"),
                "enabled_tools": nia.get("enabled_tools"), "count_discrepancy": spec.get("count_discrepancy"),
                "removed_tools": spec.get("removed_tools"), "not_in_app_identifiers": nia_ids,
                "screen_decisions": spec.get("screen_decisions"), "identifier_judgements": spec.get("identifier_judgements")}
        if kb is None:
            kb = KnowledgeRecord(project_id=pid, scope="project", seed_key=seed, category="QA Scope Decision",
                                 kb_category=dl.KB_CATEGORY, version="1", approval_status="approved", confidence=1.0,
                                 revalidation_status="current")
            db.add(kb)
        kb.source = f"QA lead statement {nia.get('decided_at')} (Manual QA Approval)"
        kb.title = "AI tools removed from app — only the listed AI tools stay enabled (QA lead 2026-12-07)"
        kb.body = json.dumps(body, indent=1, ensure_ascii=False)
        kb.summary = f"Enabled AI tools: {', '.join(nia.get('enabled_tools') or [])}. Every other AI tool is deleted from the app."
        kb.evidence_json = json.dumps({"statement": nia.get("statement"), "developer_doc_record": rec.id,
                                       "developer_spec": str(Path(args.dev_spec).relative_to(ROOT))}, ensure_ascii=False)
        db.flush()
        report["kb_record"] = {"id": kb.id, "seed_key": seed}
        db.commit()

        # 5. NAV-PATH-001 / TC-SEQ-001 for the affected cases
        on_screens = db.scalars(select(TestCase.case_id).where(
            TestCase.project_id == pid, TestCase.screen_id.in_(spec.get("affected_screen_ids") or []))).all()
        affected = sorted(set(spec.get("affected_case_ids") or []) | set(on_screens))
        report["affected_case_ids"] = affected
        # No new questions: the ATP cases' target-screen gaps already have grouped questions (atp:target-screen:*).
        nav = nc.apply_nav_path_rule(db, pid, case_ids=affected, actor=actor, create_clarifications=False)
        seq = tcs.apply_sequence_rule(db, pid, case_ids=affected, actor=actor, create_clarifications=False)
        db.commit()
        report["nav_path_apply"] = {k: nav.get(k) for k in ("before", "after", "corrected_case_ids", "created_clarification_ids")}
        report["tc_seq_apply"] = {k: seq.get(k) for k in ("before", "after", "corrected_case_ids", "created_clarification_ids")}

        # 6. QA questions about removed tools (statuses unchanged)
        qa_ids = spec.get("qa_removed_tool_question_ids") or []
        report["qa_removed_tool_questions_unchanged"] = [
            {"id": f"QA-{q.id:04d}", "key": q.question_key, "status": q.status}
            for q in db.scalars(select(QAClarification).where(QAClarification.project_id == pid,
                                                              QAClarification.id.in_(qa_ids))).all()]
        invalidate_dashboard_cache(pid)
        after_unmatched = unmatched()
        report["after"] = snapshot()
        report["after_unmatched_ids"] = after_unmatched["unmatched"]
        report["unmatched_developer_identifiers"] = {
            "before": before_unmatched["raw_not_in_portal"], "after": after_unmatched["unmatched_count"],
            "dropped_not_in_app": after_unmatched["not_in_app_excluded"],
            "ai_still_unmatched_kept_tools": after_unmatched["unmatched_ai"]}

        if not args.apply:
            # Re-import check: a full developer re-apply with the updated spec must keep the decision.
            parsed = json.loads(rec.evidence_json)["parsed"]
            mapping = dl.build_mapping(db, pid, parsed, dev_spec)
            re_apply = dl.apply_developer_locators(db, pid, rec, mapping)
            prov = collections.Counter(db.scalars(select(Locator.provenance_status).where(
                Locator.project_id == pid, Locator.source == dl.SOURCE, Locator.value.in_(list(nia_ids)))).all())
            report["reimport_check"] = {
                "apply_result": {k: v for k, v in re_apply.items() if k != "doc"},
                "not_in_app_rows_provenance_after_reimport": dict(prov),
                "identifier_status_counts": mapping["identifier_status_counts"]}
            db.rollback()
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
