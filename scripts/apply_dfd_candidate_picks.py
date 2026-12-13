"""Apply agent-picked Figma candidates to unmapped DFD screen nodes (candidates only, no confirmation).

- Mapping rows that are still `unmapped` become `ambiguous` with ranked candidates and match_rule
  `agent_candidates_needs_qa`. Nothing is confirmed; QA must pick one (or "Not a Figma screen").
- The open `dfd:mapping:*` question for each row gets the curated options (replacing the generic
  first-25 screen list) and a history entry. Approved/answered questions are never touched.
- Dry run by default. `--apply` takes a SQLite backup first (backup API, WAL-safe).

Usage:
    python scripts/apply_dfd_candidate_picks.py                # dry run
    python scripts/apply_dfd_candidate_picks.py --apply --out logs/dfd_candidate_picks_20261207.json

Re-run after any DFD re-map: map_version_screens recomputes unmapped rows and clears candidates.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

SPEC = ROOT / "scripts" / "dfd_candidate_specs" / "hp-sprocket-sense-dfd-v38.json"


def backup_db(db_path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = ROOT / "data" / "backups" / f"portal.pre-dfd-candidate-picks-{stamp}.db"
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(db_path))
    dst = sqlite3.connect(str(dest))
    with dst:
        src.backup(dst)
    dst.close()
    src.close()
    return dest


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    spec = json.loads(SPEC.read_text(encoding="utf-8"))
    project_id, version_id = spec["project_id"], spec["dfd_version_id"]

    from app.database import SessionLocal
    from app.models import DfdScreenMapping, QAClarification, Screen
    from app.services.dfd_navigation import normalize_screen_name
    from app.services.qa_clarifications import _append_history
    from sqlalchemy import select

    report: dict = {"project_id": project_id, "dfd_version_id": version_id, "applied": args.apply,
                    "mappings": [], "questions": [], "errors": []}

    with SessionLocal() as db:
        screens = {s.id: s for s in db.scalars(select(Screen).where(
            Screen.project_id == project_id, Screen.removed_at.is_(None))).all()}

        for pick in spec["picks"]:
            row = db.get(DfdScreenMapping, pick["mapping_id"])
            if row is None or row.project_id != project_id or row.version_id != version_id:
                report["errors"].append({"mapping_id": pick["mapping_id"], "error": "mapping not found for project/version"})
                continue
            if row.dfd_screen_name != pick["dfd_screen_name"]:
                report["errors"].append({"mapping_id": pick["mapping_id"], "error": "name mismatch", "db": row.dfd_screen_name})
                continue
            if row.status != "unmapped":
                report["mappings"].append({"mapping_id": row.id, "skipped": f"status is {row.status}"})
                continue
            cands = []
            bad = [c["screen_id"] for c in pick["candidates"] if c["screen_id"] not in screens]
            if bad:
                report["errors"].append({"mapping_id": row.id, "error": "candidate screen not active", "screen_ids": bad})
                continue
            for c in pick["candidates"]:
                s = screens[c["screen_id"]]
                cands.append({"screen_id": s.id, "name": s.name, "screen_code": s.screen_code,
                              "figma_node_id": s.figma_node_id, "confidence": c["confidence"], "reason": c["reason"]})
            report["mappings"].append({"mapping_id": row.id, "dfd_screen_name": row.dfd_screen_name,
                                       "status_after": "ambiguous", "candidates": [c["screen_id"] for c in cands]})
            if args.apply:
                row.status = "ambiguous"
                row.match_rule = "agent_candidates_needs_qa"
                row.screen_id = None
                row.figma_node_id = None
                row.candidates_json = json.dumps(cands, ensure_ascii=False)

            key = f"dfd:mapping:{normalize_screen_name(row.dfd_screen_name)}"
            q = db.scalar(select(QAClarification).where(
                QAClarification.project_id == project_id, QAClarification.question_key == key))
            if q is None or q.status != "open":
                report["questions"].append({"key": key, "skipped": "no open question" if q is None else f"status {q.status}"})
                continue
            options = [{"label": c["name"], "value": str(c["screen_id"]), "screen_id": c["screen_id"],
                        "confidence": c["confidence"], "reason": c["reason"]} for c in cands]
            options.append({"label": "Not a Figma screen (flow marker / external)", "value": "not_a_screen"})
            report["questions"].append({"key": key, "clarification_id": q.id, "options": len(options)})
            if args.apply:
                evidence = json.loads(q.evidence_json or "{}")
                evidence["candidates"] = cands
                evidence["candidate_source"] = "agent-picked from Figma screen names (candidates only, QA must confirm)"
                q.evidence_json = json.dumps(evidence, ensure_ascii=False)
                q.options_json = json.dumps(options, ensure_ascii=False)
                q.reason = ("Candidates were picked from Figma screen names because no single exact match exists. "
                            "Choose one, or 'Not a Figma screen'. Nothing is confirmed until you approve.")
                _append_history(q, "updated", "system:dfd-candidate-picks",
                                "Curated candidates attached (replaces generic first-25 options)")

        if args.apply:
            db_path = Path(os.environ.get("PORTAL_DB_PATH", ROOT / "data" / "portal.db"))
            report["backup"] = str(backup_db(db_path))
            db.commit()

    text = json.dumps(report, indent=2, ensure_ascii=False, default=str)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    print(f"mappings={len(report['mappings'])} questions={len(report['questions'])} errors={len(report['errors'])} applied={args.apply}")
    if report.get("backup"):
        print("backup:", report["backup"])
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
