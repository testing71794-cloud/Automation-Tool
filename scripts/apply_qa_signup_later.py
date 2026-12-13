"""Record the QA lead's Sign Up Options navigation answer (Manual QA Approval) and re-run NAV-PATH-001 / TC-SEQ-001.

QA answer: "Sign Up Later will redirect to home and go to ON_02C if the user selects Sign up with Email".
* ON_02A / ON_02B  tap 'Sign Up Later'      -> MS_07A Home (DFD destination is correct for this action)
* ON_02A / ON_02B  tap 'Sign up with Email' -> ON_02C (Figma link belongs to this action)
* The Figma 'Sign up with Email Button' -> ON_02C link must never be paired with 'Sign Up Later' again.

Deterministic, zero AI, no device, no live Figma. Point PORTAL_DB_PATH at a copy for a dry run.
    python scripts/apply_qa_signup_later.py --project-id 1 --out logs/qa_signup_later_20261207.json
    python scripts/apply_qa_signup_later.py --project-id 1 --approve-answered-first   # simulation on a copy only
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
from app.models import DfdNavigationEdge, NavFlow, QAClarification, Screen, TestCase  # noqa: E402
from app.services import navigation_completeness as nc  # noqa: E402
from app.services import test_case_sequence as tcs  # noqa: E402
from app.services.dfd_navigation import _conflict_key, approved_version  # noqa: E402
from app.services.nav_flows import _short_hash, create_nav_flow  # noqa: E402
from app.services.qa_clarifications import answer_clarification  # noqa: E402

QA_STATEMENT = "Sign Up Later will redirect to home and go to ON_02C if the user selects Sign up with Email"
STATED_AT = "2026-12-07T18:26:00+05:30"
STATED_BY = "QA lead (explicit answer relayed by the portal user)"
ACTOR = "qa-lead"
SIGN_UP_LATER_DEV_KEY = "dev:auth_signup_btn_continue_without_login"
SIGN_UP_OPTIONS = {"ON_02A": "ios", "ON_02B": "android"}
HOME_CODE, EMAIL_CODE = "MS_07A", "ON_02C"


def _loads(raw, default):
    try:
        val = json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default
    return val if isinstance(val, type(default)) else default


def _screen(db, pid: int, code: str) -> Screen:
    rows = [s for s in db.scalars(select(Screen).where(Screen.project_id == pid)).all() if s.screen_code == code]
    if len(rows) != 1:
        raise SystemExit(f"Expected exactly one screen with code {code}, found {len(rows)}")
    return rows[0]


def snapshot(db, pid: int) -> dict:
    qa = list(db.scalars(select(QAClarification).where(QAClarification.project_id == pid)).all())
    nav = nc.audit_nav_paths(db, pid)
    seq = tcs.audit_sequence(db, pid)
    gaps = collections.Counter(g for b in nav["blocked"] for g in set(b["gaps"]))
    per_case = {b["case_id"]: {"gaps": sorted(set(b["gaps"])), "blocking": b["blocking_clarification_ids"]} for b in nav["blocked"]}
    seq_case = {f["case_id"]: {"status": f["status"], "gaps": f["gaps"], "blocking": f["blocking_clarification_ids"]} for f in seq["failing"]}
    seq_blockers = collections.Counter(cid for f in seq["failing"] for cid in f["blocking_clarification_ids"])
    return {
        "qa_status": dict(collections.Counter(q.status for q in qa)),
        "qa_total": len(qa),
        "nav_path": {"entry": nav["entry"], "after": nav["after"], "blocked_by_gap": dict(gaps),
                     "top_blocking_questions": nav["top_blocking_questions"][:10]},
        "tc_seq": {"entry": seq["entry"], "sequence": seq["sequence"], "after": seq["after"], "failing_by_gap": seq["failing_by_gap"],
                   "top_blocking_questions": [{"ref": f"QA-{cid:04d}", "blocked_case_count": n} for cid, n in seq_blockers.most_common(10)]},
        "_nav_case": per_case,
        "_seq_case": seq_case,
    }


def approve_answered_drafts(db, pid: int) -> int:
    """Simulation only: approve every pending answered draft (never run on the live DB)."""
    n = 0
    for q in list(db.scalars(select(QAClarification).where(QAClarification.project_id == pid, QAClarification.status == "answered")).all()):
        out = answer_clarification(db, pid, q.id, answer=q.answer or "", answer_meta=_loads(q.answer_meta_json, {}), approve=True, actor="simulation")
        n += out["status"] == "approved"
    v = approved_version(db, pid)
    if v is not None:
        from app.services.dfd_navigation import reapply_approved_version

        reapply_approved_version(db, v, actor="simulation")
    return n


def _evidence(decisions: list[dict]) -> dict:
    return {
        "qa_statement": QA_STATEMENT,
        "stated_by": STATED_BY,
        "stated_at": STATED_AT,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "decisions": decisions,
        "note": ("The Figma prototype link to ON_02C is the 'Sign up with Email Button' reaction; the DFD 'Tap Sign Up Later' "
                 "row was paired with it only by label-token overlap ('sign'). QA: Sign Up Later -> Home, Sign up with Email -> ON_02C."),
    }


def ensure_conflict_question(db, pid: int, src: Screen, email: Screen, home: Screen) -> QAClarification:
    """Find (or create in the detector's own shape) the Figma-vs-DFD conflict question for Sign Up Later."""
    key = _conflict_key(src.id, email.id, home.id)
    q = db.scalar(select(QAClarification).where(QAClarification.project_id == pid, QAClarification.question_key == key))
    if q is not None:
        return q
    from app.services.qa_clarifications import _append_history

    fig = next(f for f in db.scalars(select(NavFlow).where(NavFlow.project_id == pid, NavFlow.from_screen_id == src.id,
                                                          NavFlow.to_screen_id == email.id)).all()
               if (_loads(f.steps_json, {}).get("evidence") == "figma_reaction"))
    dfd = [e for e in db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.project_id == pid,
                                                                 DfdNavigationEdge.source_screen_id == src.id)).all()
           if "sign up later" in (e.label or "").lower()]
    fp = _loads(fig.steps_json, {})
    q = QAClarification(
        project_id=pid,
        question_key=key,
        module=src.name,
        screen_id=src.id,
        figma_node_id=src.figma_node_id,
        category="navigation",
        question=(f"Figma and the DFD disagree: on '{src.name}', 'Tap Sign Up Later' leads to '{email.name}' in Figma "
                  f"but to '{home.name}' in the DFD. Which destination is correct?"),
        reason="Figma prototype navigation and the uploaded DFD conflict — never assumed.",
        evidence_json=json.dumps({
            "figma": {"flow_id": fig.id, "flow_key": fig.flow_key, "evidence": fp.get("evidence"), "trigger": fp.get("trigger"),
                      "destination_screen_id": email.id},
            "dfd": [{"version_id": e.version_id, "edge_id": e.id, "seq": e.seq, "label": e.label, "source": e.source_name,
                     "target": e.target_name, "destination_screen_id": home.id} for e in dfd],
        }, ensure_ascii=False),
        options_json=json.dumps([
            {"label": email.name, "value": str(email.id), "screen_id": email.id, "source": "Figma"},
            {"label": home.name, "value": str(home.id), "screen_id": home.id, "source": "DFD"},
        ], ensure_ascii=False),
        priority="high",
        status="open",
        impacted_json=json.dumps({"nav_flow_ids": [fig.id], "case_ids": [], "script_ids": []}),
    )
    _append_history(q, "created", "system", "Figma vs DFD navigation conflict (raised for the QA lead's answer)")
    db.add(q)
    db.commit()
    db.refresh(q)
    return q


def ensure_qa_edge(db, pid: int, q: QAClarification, src: Screen, home: Screen, platform: str) -> NavFlow:
    dfd = _loads(q.evidence_json, {}).get("dfd") or []
    dfd = [dfd] if isinstance(dfd, dict) else dfd
    dfd_ids = [d["edge_id"] for d in dfd if isinstance(d, dict) and d.get("edge_id")] if src.screen_code == "ON_02A" else []
    body = {
        "kind": "resolved_edge",
        "evidence": "qa_clarification",
        "confidence": "user",
        "resolution": "qa_clarification",
        "resolution_source": "Manual QA Approval",
        "clarified_by": ACTOR,
        "qa_clarification_id": q.id,
        "trigger": {"type": "ON_CLICK", "locatorId": SIGN_UP_LATER_DEV_KEY, "label": "Sign Up Later",
                    "locator_source": "developer_provided", "platform": platform},
        "from_code": src.screen_code,
        "to_code": home.screen_code,
        "same_screen_stay": False,
        "qa_statement": QA_STATEMENT,
        "qa_stated_at": STATED_AT,
        "dfd_corroboration_edge_ids": dfd_ids,
        "locator_note": "Trigger identifier from the developer locator document (LOC-PRIORITY-001); Figma has no test ID for it.",
    }
    key = f"figma.nav.clarified.qa.{src.screen_code}->{home.screen_code}.{_short_hash('sign-up-later', q.id)}"
    return create_nav_flow(db, pid, flow_key=key, steps=body, from_screen_id=src.id, to_screen_id=home.id)


def annotate_email_edges(db, pid: int, q: QAClarification, srcs: list[Screen], email: Screen, home: Screen) -> list[int]:
    ids = []
    for src in srcs:
        for f in db.scalars(select(NavFlow).where(NavFlow.project_id == pid, NavFlow.from_screen_id == src.id,
                                                  NavFlow.to_screen_id == email.id)).all():
            p = _loads(f.steps_json, {})
            if p.get("evidence") != "figma_reaction" or p.get("superseded_by"):
                continue
            p["qa_confirmed_action"] = {"action": "Sign up with Email", "clarification_id": q.id,
                                        "resolution_source": "Manual QA Approval", "stated_at": STATED_AT}
            p["qa_overrides"] = [{"dfd_action": "Sign Up Later", "figma_destination_screen_id": email.id,
                                  "status": "overridden_by_qa", "qa_destination_screen_id": home.id, "clarification_id": q.id,
                                  "note": "This Figma link is valid only for 'Sign up with Email'; 'Sign Up Later' goes to Home."}]
            f.steps_json = json.dumps(p, ensure_ascii=False)
            ids.append(f.id)
    db.commit()
    return ids


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-id", type=int, default=1)
    ap.add_argument("--out", default=None)
    ap.add_argument("--approve-answered-first", action="store_true", help="simulation on a DB copy only")
    args = ap.parse_args()
    pid = args.project_id
    db = SessionLocal()
    report: dict = {"project_id": pid, "db": os.environ.get("PORTAL_DB_PATH") or "data/portal.db", "ai_tokens_used": 0}
    try:
        if args.approve_answered_first:
            if not os.environ.get("PORTAL_DB_PATH"):
                raise SystemExit("--approve-answered-first is a simulation: set PORTAL_DB_PATH to a throwaway copy")
            report["simulation_drafts_approved"] = approve_answered_drafts(db, pid)
        a, b = _screen(db, pid, "ON_02A"), _screen(db, pid, "ON_02B")
        email, home = _screen(db, pid, EMAIL_CODE), _screen(db, pid, HOME_CODE)
        before = snapshot(db, pid)

        q = ensure_conflict_question(db, pid, a, email, home)
        decisions = [
            {"screen": a.name, "action": "Sign Up Later", "destination_screen_id": home.id, "destination": home.name, "winner": "DFD"},
            {"screen": b.name, "action": "Sign Up Later", "destination_screen_id": home.id, "destination": home.name, "winner": "DFD"},
            {"screen": a.name, "action": "Sign up with Email", "destination_screen_id": email.id, "destination": email.name, "winner": "Figma"},
            {"screen": b.name, "action": "Sign up with Email", "destination_screen_id": email.id, "destination": email.name, "winner": "Figma"},
            {"screen": a.name, "action": "Sign Up Later", "figma_destination_screen_id": email.id, "status": "overridden_by_qa"},
        ]
        out = answer_clarification(
            db, pid, q.id, answer=str(home.id),
            answer_meta={"answer_label": home.name, "to_screen_id": home.id, "from_screen_id": a.id,
                         "applies_to_screen_ids": [a.id, b.id], "resolution_source": "Manual QA Approval",
                         "resolution_evidence": _evidence(decisions)},
            approve=True, actor=ACTOR,
        )
        report["clarification"] = {"ref": out["question_id"], "status": out["status"], "propagation": out["propagation"]}
        edges = [ensure_qa_edge(db, pid, q, a, home, "ios"), ensure_qa_edge(db, pid, q, b, home, "android")]
        report["qa_edges"] = [{"flow_id": e.id, "flow_key": e.flow_key, "from": e.from_screen_id, "to": e.to_screen_id} for e in edges]
        report["figma_email_edges_annotated"] = annotate_email_edges(db, pid, q, [a, b], email, home)

        v = approved_version(db, pid)
        if v is not None:
            from app.services.dfd_navigation import reapply_approved_version

            cmp_ = reapply_approved_version(db, v, actor=ACTOR)
            cmp_["counts"] = cmp_.pop("comparison")
            rows = [e for e in db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == v.id,
                                                                          DfdNavigationEdge.source_screen_id.in_((a.id, b.id)))).all()]
            report["dfd_compare"] = {"version_id": v.id, "counts": cmp_["counts"], "apply_summary": cmp_["summary"],
                                     "sign_up_options_edges": [{"edge_id": e.id, "label": e.label, "target": e.target_name,
                                                                "target_screen_id": e.target_screen_id, "comparison": e.comparison}
                                                               for e in rows]}
        still_open = [x.id for x in db.scalars(select(QAClarification).where(
            QAClarification.project_id == pid, QAClarification.question_key.like(f"dfd:conflict:{a.id}:{email.id}:%"),
            QAClarification.status.in_(("open", "answered")))).all()]
        report["sign_up_later_conflicts_still_open"] = still_open

        nav = nc.apply_nav_path_rule(db, pid, actor=ACTOR)
        seq = tcs.apply_sequence_rule(db, pid, actor=ACTOR)
        report["nav_path_apply"] = {k: nav[k] for k in ("before", "after", "corrected_case_ids", "requires_reapproval_case_ids",
                                                        "created_clarification_ids")}
        report["tc_seq_apply"] = {k: seq[k] for k in ("before", "after", "resequenced", "corrected_case_ids",
                                                      "requires_reapproval_case_ids", "created_clarification_ids", "failing_by_gap")}
        after = snapshot(db, pid)

        changed_nav = [c for c in set(before["_nav_case"]) | set(after["_nav_case"]) if before["_nav_case"].get(c) != after["_nav_case"].get(c)]
        changed_seq = [c for c in set(before["_seq_case"]) | set(after["_seq_case"]) if before["_seq_case"].get(c) != after["_seq_case"].get(c)]
        ctx = tcs.build_sequence_context(db, pid)
        via = collections.Counter()
        for tc in db.scalars(select(TestCase).where(TestCase.project_id == pid)).all():
            path = (ctx["sequence"]["screens"].get(tc.screen_id) or {}).get("path_screen_ids") or []
            pairs = set(zip(path, path[1:]))
            if (a.id, home.id) in pairs or (b.id, home.id) in pairs:
                via["sign_up_later"] += 1
            if (a.id, email.id) in pairs or (b.id, email.id) in pairs:
                via["sign_up_with_email"] += 1
        report["cases_routed_via"] = dict(via)
        report["nav_cases_changed"] = len(changed_nav)
        report["seq_cases_changed"] = len(changed_seq)
        report["nav_cases_changed_sample"] = {c: {"before": before["_nav_case"].get(c), "after": after["_nav_case"].get(c)} for c in sorted(changed_nav)[:15]}
        report["seq_cases_changed_sample"] = {c: {"before": before["_seq_case"].get(c), "after": after["_seq_case"].get(c)} for c in sorted(changed_seq)[:15]}
        for snap in (before, after):
            snap.pop("_nav_case"); snap.pop("_seq_case")
        report["before"], report["after"] = before, after
    finally:
        db.close()
    text = json.dumps(report, indent=2, ensure_ascii=False, default=str)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
