"""Write analyst-prepared QA drafts into qa_clarifications as ANSWERS PENDING APPROVAL (never approved).

High/medium drafts → status 'answered' (resolution source 'AI-drafted (Cursor agent) — pending QA approval');
low drafts stay 'open' with the suggestion in answer_meta.ai_draft. Only currently-open, unanswered questions
are touched. A sqlite3 backup-API copy of the DB is written to data/backups/ first. Zero portal AI tokens.
Point PORTAL_DB_PATH at a copy for a dry run. Usage:
    python scripts/draft_qa_answers_from_evidence.py --drafts logs/qa_analyst_drafts_20261207.json --out logs/qa_analyst_drafts_applied.json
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

from app.config import settings  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.models import QAClarification  # noqa: E402


def backup_db() -> str | None:
    url = settings.database_url
    if not url.startswith("sqlite"):
        return None
    src = Path(url.split("///", 1)[1])
    dest_dir = ROOT / "data" / "backups"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{src.stem}.pre-analyst-qa-drafts-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
    with sqlite3.connect(str(src)) as s, sqlite3.connect(str(dest)) as d:
        s.backup(d)
    return str(dest)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--drafts", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    from app.services.qa_clarifications import record_analyst_draft

    payload = json.loads(args.drafts.read_text(encoding="utf-8"))
    pid = int(payload["project_id"])
    drafted_by = payload.get("drafted_by") or "AI-drafted (Cursor agent)"
    out: dict = {"project_id": pid, "ai_tokens_used": 0, "backup": backup_db(), "written": [], "skipped": []}
    with SessionLocal() as db:
        for d in payload["drafts"]:
            row = db.get(QAClarification, int(d["id"]))
            if row is None or row.project_id != pid:
                out["skipped"].append({"id": d["id"], "reason": "not in project"})
                continue
            if row.status != "open" or (row.answer or "").strip():
                out["skipped"].append({"id": d["id"], "reason": f"status {row.status} / already answered"})
                continue
            meta = {"answer_label": d.get("answer_label")}
            if d.get("to_screen_id") is not None:
                meta["to_screen_id"] = int(d["to_screen_id"])
            if d.get("not_a_screen"):
                meta["not_a_screen"] = True
            res = record_analyst_draft(
                db, pid, row.id, answer=str(d["answer"]), confidence=d["confidence"], reasoning=d["reasoning"],
                evidence=list(d.get("evidence") or []), answer_meta=meta, drafted_by=drafted_by,
            )
            out["written"].append({"id": row.id, "key": row.question_key, "category": row.category,
                                   "confidence": d["confidence"], "status": res["status"]})
    out["by_confidence"] = dict(collections.Counter(w["confidence"] for w in out["written"]))
    out["by_status"] = dict(collections.Counter(w["status"] for w in out["written"]))
    out["by_category"] = dict(collections.Counter(f"{w['category']}:{w['confidence']}" for w in out["written"]))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("backup", "by_confidence", "by_status", "by_category")}, indent=1))
    print("skipped:", len(out["skipped"]), out["skipped"][:10])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
