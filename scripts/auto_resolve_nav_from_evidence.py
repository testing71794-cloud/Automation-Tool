"""Resolve navigation questions that have deterministic evidence (no AI, no invented edges).

1. Figma ON_DRAG_* / named swipe reactions already on nav_flows become executable swipes
   (via navigation_completeness._edge_action fix). Re-run NAV-PATH-001 so edge-action gaps clear.
2. Open nav-path:target-screen:AUTO-ATP-* questions: if the ATP title/description uniquely names
   one active Figma screen, set the case screen_id and approve the answer (source = ATP text + Figma).
3. Open nav-path:unreachable:* where a single inbound Figma edge from a currently reachable screen
   has a usable action: answer with from|swipe_* or from|locator and approve (source = Figma).

Usage:
  python scripts/auto_resolve_nav_from_evidence.py --project-id 1 --out logs/x.json
  python scripts/auto_resolve_nav_from_evidence.py --project-id 1 --apply --out logs/x.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def backup_db() -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = ROOT / "data" / "backups" / f"portal.pre-auto-nav-{stamp}.db"
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = Path(os.environ.get("PORTAL_DB_PATH", ROOT / "data" / "portal.db"))
    s = sqlite3.connect(str(src))
    d = sqlite3.connect(str(dest))
    with d:
        s.backup(d)
    d.close()
    s.close()
    return dest


def _unique_screen_from_atp_text(screens: list, title: str, meta: dict) -> tuple[int, str] | None:
    text = " ".join(
        [
            title or "",
            meta.get("atp_description") or "",
            meta.get("atp_expected") or "",
            meta.get("atp_steps") or "",
        ]
    )
    text_l = text.lower()
    hits: list[tuple[int, str, str]] = []
    for sid, name, code in screens:
        name = name or ""
        code = code or ""
        if code and re.search(rf"\b{re.escape(code)}\b", text, re.I):
            hits.append((sid, name, "code"))
            continue
        # Match distinctive trailing title after the code prefix, min length 10
        short = re.sub(r"^[A-Za-z0-9_.]+_", "", name)
        if len(short) >= 10 and short.lower() in text_l:
            hits.append((sid, name, "name"))
    # Prefer exact one hit; if multiple, keep only if all same screen id
    ids = {h[0] for h in hits}
    if len(ids) == 1:
        h = hits[0]
        return h[0], f"Unique match via {h[2]} against ATP text → {h[1]}"
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-id", type=int, required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    from sqlalchemy import select
    from app.database import SessionLocal
    from app.models import NavFlow, QAClarification, Screen, TestCase
    from app.services.navigation_completeness import (
        _edge_action,
        apply_nav_path_rule,
        build_nav_path_context,
    )
    from app.services.qa_clarifications import answer_clarification
    from app.services.test_case_sequence import apply_sequence_rule

    pid = args.project_id
    report: dict = {
        "project_id": pid,
        "applied": args.apply,
        "atp_target": [],
        "unreachable": [],
        "edge_action_closed": [],
        "skipped": [],
        "before": {},
        "after": {},
    }

    with SessionLocal() as db:
        open_q = list(db.scalars(select(QAClarification).where(
            QAClarification.project_id == pid, QAClarification.status == "open")).all())
        report["before"] = {
            "open": len(open_q),
            "open_nav": sum(1 for q in open_q if q.category == "navigation"),
        }
        screens = list(db.execute(
            select(Screen.id, Screen.name, Screen.screen_code).where(
                Screen.project_id == pid, Screen.removed_at.is_(None))
        ).all())
        screen_by_id = {s.id: s for s in db.scalars(select(Screen).where(
            Screen.project_id == pid, Screen.removed_at.is_(None))).all()}

        # --- ATP unique target screens ---
        for q in [q for q in open_q if (q.question_key or "").startswith("nav-path:target-screen:AUTO-ATP-")]:
            case_id = (q.question_key or "").rsplit(":", 1)[-1]
            tc = db.scalar(select(TestCase).where(TestCase.project_id == pid, TestCase.case_id == case_id))
            if tc is None:
                report["skipped"].append({"key": q.question_key, "reason": "case missing"})
                continue
            td = json.loads(tc.test_data or "{}") if tc.test_data else {}
            meta = td.get("metadata") if isinstance(td.get("metadata"), dict) else {}
            hit = _unique_screen_from_atp_text(screens, tc.title or "", meta)
            if not hit:
                continue
            sid, why = hit
            report["atp_target"].append({"clarification_id": q.id, "case_id": case_id, "screen_id": sid, "why": why})
            if args.apply:
                tc.screen_id = sid
                answer_clarification(
                    db, pid, q.id,
                    answer=str(sid),
                    answer_meta={
                        "resolution_source": "Approved Project Requirement",
                        "requirement_source": "ATP title/description unique Figma screen match",
                        "resolution_evidence": {"match": why, "case_id": case_id, "screen_id": sid},
                    },
                    approve=True,
                    actor="system:auto-nav-from-evidence",
                )

        if args.apply:
            db.flush()

        # --- Rebuild nav context; close edge-action when Figma swipe now resolves ---
        ctx = build_nav_path_context(db, pid, platform="android")
        for q in [q for q in open_q if (q.question_key or "").startswith("nav-path:edge-action:")]:
            flow_id = int((q.question_key or "").rsplit(":", 1)[-1])
            # find edge in ctx adjacency graph
            edge = None
            for edges in (ctx.get("adj") or {}).values():
                for e in edges:
                    if e.get("id") == flow_id:
                        edge = e
                        break
            if edge is None:
                flow = db.get(NavFlow, flow_id)
                if flow is None:
                    continue
                payload = json.loads(flow.steps_json or "{}")
                edge = {
                    "id": flow.id,
                    "from_screen_id": flow.from_screen_id,
                    "to_screen_id": flow.to_screen_id,
                    "payload": payload,
                    "trigger_locator": (payload.get("trigger") or {}).get("locatorId"),
                    "evidence": payload.get("evidence"),
                }
            action = _edge_action(ctx, edge)
            if not action:
                continue
            meta: dict = {
                "resolution_source": "Figma",
                "from_screen_id": edge["from_screen_id"],
                "resolution_evidence": {
                    "nav_flow_id": flow_id,
                    "figma_trigger": (edge.get("payload") or {}).get("trigger"),
                    "action": action,
                },
            }
            if action.get("kind") == "swipe":
                ans = f"{edge['from_screen_id']}|swipe_{action['direction']}"
                meta["swipe_direction"] = action["direction"]
            elif action.get("kind") == "tap" and action.get("locator_key"):
                ans = f"{edge['from_screen_id']}|{action['locator_key']}"
                meta["trigger_locator"] = action["locator_key"]
                if action.get("locator_source") == "developer_provided" or str(action.get("locator_key")).startswith("dev:"):
                    meta["resolution_source"] = "Developer Locator Document"
            elif action.get("kind") == "auto":
                ans = f"{edge['from_screen_id']}|auto"
            else:
                continue
            report["edge_action_closed"].append({
                "clarification_id": q.id, "flow_id": flow_id, "answer": ans, "source": meta["resolution_source"],
            })
            if args.apply:
                answer_clarification(
                    db, pid, q.id,
                    answer=ans,
                    answer_meta=meta,
                    approve=True,
                    actor="system:auto-nav-from-evidence",
                )

        if not args.apply:
            db.rollback()
        else:
            db.flush()
            ctx = build_nav_path_context(db, pid, platform="android")
            reach = set()
            for q in open_q:
                if (q.question_key or "").startswith("nav-path:unreachable:"):
                    ev = json.loads(q.evidence_json or "{}")
                    ids = ev.get("reachable_screen_ids") or []
                    if ids:
                        reach = set(ids)
                        break
            entry = (ctx.get("entry") or {}).get("screen_id")
            if entry:
                from collections import deque
                dq = deque([entry])
                seen = {entry}
                while dq:
                    cur = dq.popleft()
                    for e in (ctx.get("adj") or {}).get(cur) or []:
                        if _edge_action(ctx, e) is None:
                            continue
                        dst = e.get("to_screen_id")
                        if dst and dst not in seen:
                            seen.add(dst)
                            dq.append(dst)
                reach |= seen

            open_unreach = list(db.scalars(select(QAClarification).where(
                QAClarification.project_id == pid,
                QAClarification.status == "open",
                QAClarification.question_key.like("nav-path:unreachable:%"),
            )).all())
            for q in open_unreach:
                sid = q.screen_id
                if sid is None:
                    try:
                        sid = int((q.question_key or "").rsplit(":", 1)[-1])
                    except ValueError:
                        continue
                candidates = []
                for src in reach:
                    for e in (ctx.get("adj") or {}).get(src) or []:
                        if e.get("to_screen_id") != sid:
                            continue
                        action = _edge_action(ctx, e)
                        if not action:
                            continue
                        if action.get("kind") == "swipe":
                            val = f"{src}|swipe_{action['direction']}"
                        elif action.get("kind") == "tap" and action.get("locator_key"):
                            val = f"{src}|{action['locator_key']}"
                        elif action.get("kind") == "auto":
                            val = f"{src}|auto"
                        else:
                            continue
                        candidates.append((val, src, action, e.get("id")))
                vals = {c[0] for c in candidates}
                if len(vals) != 1:
                    continue
                val, src, action, flow_id = candidates[0]
                report["unreachable"].append({
                    "clarification_id": q.id, "screen_id": sid, "answer": val, "flow_id": flow_id,
                })
                answer_clarification(
                    db, pid, q.id,
                    answer=val,
                    answer_meta={
                        "resolution_source": "Figma",
                        "from_screen_id": src,
                        "swipe_direction": action.get("direction"),
                        "trigger_locator": action.get("locator_key"),
                        "resolution_evidence": {"nav_flow_id": flow_id, "action": action},
                    },
                    approve=True,
                    actor="system:auto-nav-from-evidence",
                )

            report["backup"] = str(backup_db())
            nav = apply_nav_path_rule(db, pid, actor="system:auto-nav-from-evidence")
            seq = apply_sequence_rule(db, pid, actor="system:auto-nav-from-evidence")
            db.commit()
            report["nav_path"] = {
                "before": nav.get("before"),
                "after": nav.get("after"),
                "corrected": len(nav.get("corrected_case_ids") or []),
                "created_clarifications": len(nav.get("created_clarification_ids") or []),
            }
            report["sequence"] = {
                "before": seq.get("before"),
                "after": seq.get("after"),
            }

        open_after = list(db.scalars(select(QAClarification).where(
            QAClarification.project_id == pid, QAClarification.status == "open")).all())
        report["after"] = {
            "open": len(open_after),
            "open_nav": sum(1 for q in open_after if q.category == "navigation"),
            "by_status": {},
        }
        from collections import Counter
        all_q = list(db.scalars(select(QAClarification).where(QAClarification.project_id == pid)).all())
        report["after"]["by_status"] = dict(Counter(q.status for q in all_q))

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(
        f"atp={len(report['atp_target'])} edge={len(report['edge_action_closed'])} "
        f"unreach={len(report['unreachable'])} open {report['before'].get('open')} -> {report['after'].get('open')} "
        f"applied={args.apply}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
