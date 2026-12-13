"""Permanently remove same-name / different-node-id duplicate screens in one project.

Keep rule (explicit map below): prefer confirmed DFD + live nav + cleaner screen_code.
Before delete: retarget nav_flows, test_cases, locators (non-duplicate keys), elements,
DFD mappings/edges, and QA screen_id/answers that point at the removed id.
Then soft-remove and permanently delete (including draft cases on the removed copies).

Usage:
  python scripts/dedupe_same_name_screens.py --project-id 1 --out logs/x.json
  python scripts/dedupe_same_name_screens.py --project-id 1 --apply --out logs/x.json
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

# keep_id: [remove_ids...]
KEEP_MAP: dict[int, list[int]] = {
    64: [191],          # CR_02A_Gallery
    146: [147, 148, 149],  # CR_06G_Print Preview Gestures
    212: [213],         # CR_09G_Photobooth Result
    44: [45],           # ON_01B.1
    7: [49],            # ON_03B
    20: [23],           # ON_06B (Sense canonical; retarget approved QA from 23)
    24: [46],           # ON_06C
    25: [47],           # ON_06D
    35: [48],           # ON_06E
}


def backup_db() -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = ROOT / "data" / "backups" / f"portal.pre-dedupe-same-name-{stamp}.db"
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = Path(os.environ.get("PORTAL_DB_PATH", ROOT / "data" / "portal.db"))
    s = sqlite3.connect(str(src))
    d = sqlite3.connect(str(dest))
    with d:
        s.backup(d)
    d.close()
    s.close()
    return dest


def _replace_id(text: str | None, old: int, new: int) -> str | None:
    if text is None:
        return None
    out = text
    # exact answer forms: "23", "23|swipe_left"
    if out.strip() == str(old):
        return str(new)
    out = re.sub(rf"(?<!\d){old}\|", f"{new}|", out)
    # JSON-ish screen_id fields
    out = out.replace(f'"screen_id": {old}', f'"screen_id": {new}')
    out = out.replace(f'"screen_id":{old}', f'"screen_id":{new}')
    out = out.replace(f'"from_screen_id": {old}', f'"from_screen_id": {new}')
    out = out.replace(f'"from_screen_id":{old}', f'"from_screen_id":{new}')
    out = out.replace(f'"to_screen_id": {old}', f'"to_screen_id": {new}')
    out = out.replace(f'"to_screen_id":{old}', f'"to_screen_id":{new}')
    out = out.replace(f'"value": "{old}"', f'"value": "{new}"')
    out = out.replace(f'"value":"{old}"', f'"value":"{new}"')
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-id", type=int, required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    from sqlalchemy import delete, or_, select
    from app.database import SessionLocal
    from app.models import (
        DfdNavigationEdge,
        DfdScreenMapping,
        Element,
        Locator,
        NavFlow,
        QAClarification,
        Screen,
        TestCase,
    )
    from app.services.screen_removal import delete_screens_permanently, remove_screens

    pid = args.project_id
    report: dict = {"project_id": pid, "applied": args.apply, "groups": [], "errors": []}

    with SessionLocal() as db:
        for keep_id, remove_ids in KEEP_MAP.items():
            keep = db.get(Screen, keep_id)
            if keep is None or keep.project_id != pid or keep.removed_at is not None:
                report["errors"].append({"keep": keep_id, "error": "keep screen missing or removed"})
                continue
            group = {"name": keep.name, "keep": keep_id, "remove": [], "retarget": {}}
            for rid in remove_ids:
                rem = db.get(Screen, rid)
                if rem is None or rem.project_id != pid or rem.removed_at is not None:
                    report["errors"].append({"remove": rid, "error": "remove screen missing or already removed"})
                    continue
                if rem.name != keep.name:
                    report["errors"].append({"remove": rid, "error": f"name mismatch keep={keep.name!r} rem={rem.name!r}"})
                    continue
                group["remove"].append({"id": rid, "node": rem.figma_node_id, "code": rem.screen_code})

                # nav flows
                navs = list(db.scalars(select(NavFlow).where(
                    NavFlow.project_id == pid,
                    or_(NavFlow.from_screen_id == rid, NavFlow.to_screen_id == rid),
                )).all())
                for n in navs:
                    if n.from_screen_id == rid:
                        n.from_screen_id = keep_id
                    if n.to_screen_id == rid:
                        n.to_screen_id = keep_id
                group["retarget"]["nav_flows"] = group["retarget"].get("nav_flows", 0) + len(navs)

                # test cases
                cases = list(db.scalars(select(TestCase).where(TestCase.project_id == pid, TestCase.screen_id == rid)).all())
                for tc in cases:
                    tc.screen_id = keep_id
                group["retarget"]["test_cases"] = group["retarget"].get("test_cases", 0) + len(cases)

                # elements: move only if keep has none, else leave for delete
                keep_el = db.scalar(select(Element.id).where(Element.project_id == pid, Element.screen_id == keep_id).limit(1))
                els = list(db.scalars(select(Element).where(Element.project_id == pid, Element.screen_id == rid)).all())
                moved_el = 0
                if keep_el is None:
                    for e in els:
                        e.screen_id = keep_id
                        moved_el += 1
                group["retarget"]["elements_moved"] = group["retarget"].get("elements_moved", 0) + moved_el

                # locators: reassign if keep lacks same (element_key, platform)
                keep_keys = {
                    (l.element_key, l.platform)
                    for l in db.scalars(select(Locator).where(Locator.project_id == pid, Locator.screen_id == keep_id)).all()
                }
                locs = list(db.scalars(select(Locator).where(Locator.project_id == pid, Locator.screen_id == rid)).all())
                moved_loc = 0
                for loc in locs:
                    key = (loc.element_key, loc.platform)
                    if key not in keep_keys:
                        loc.screen_id = keep_id
                        keep_keys.add(key)
                        moved_loc += 1
                group["retarget"]["locators_moved"] = group["retarget"].get("locators_moved", 0) + moved_loc

                # DFD mappings
                maps = list(db.scalars(select(DfdScreenMapping).where(
                    DfdScreenMapping.project_id == pid, DfdScreenMapping.screen_id == rid)).all())
                for m in maps:
                    m.screen_id = keep_id
                    if m.figma_node_id and keep.figma_node_id:
                        m.figma_node_id = keep.figma_node_id
                group["retarget"]["dfd_mappings"] = group["retarget"].get("dfd_mappings", 0) + len(maps)

                # DFD edges
                edges = list(db.scalars(select(DfdNavigationEdge).where(
                    DfdNavigationEdge.project_id == pid,
                    or_(DfdNavigationEdge.source_screen_id == rid, DfdNavigationEdge.target_screen_id == rid),
                )).all())
                for e in edges:
                    if e.source_screen_id == rid:
                        e.source_screen_id = keep_id
                    if e.target_screen_id == rid:
                        e.target_screen_id = keep_id
                group["retarget"]["dfd_edges"] = group["retarget"].get("dfd_edges", 0) + len(edges)

                # QA clarifications
                qas = list(db.scalars(select(QAClarification).where(QAClarification.project_id == pid)).all())
                qa_changed = 0
                for q in qas:
                    changed = False
                    if q.screen_id == rid:
                        q.screen_id = keep_id
                        changed = True
                    for field in ("answer", "answer_meta_json", "options_json", "evidence_json", "impacted_json"):
                        old = getattr(q, field)
                        new = _replace_id(old, rid, keep_id)
                        if new != old:
                            setattr(q, field, new)
                            changed = True
                    if changed:
                        qa_changed += 1
                group["retarget"]["qa_rows"] = group["retarget"].get("qa_rows", 0) + qa_changed

            report["groups"].append(group)

        if report["errors"]:
            db.rollback()
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
            print("errors", len(report["errors"]))
            return 1

        remove_all = [rid for ids in KEEP_MAP.values() for rid in ids]
        if args.apply:
            report["backup"] = str(backup_db())
            soft = remove_screens(
                db, pid, remove_all, user="qa-lead",
                reason="Same-name duplicate with different Figma node id; retargeted to kept copy; QA lead 2026-12-08",
            )
            db.flush()
            hard = delete_screens_permanently(db, pid, remove_all, include_draft_cases=True)
            db.commit()
            report["soft_remove"] = soft
            report["permanent_delete"] = {
                "deleted_screens": hard.get("deleted_screens"),
                "deleted": hard.get("deleted"),
                "deleted_draft_case_count": len(hard.get("deleted_draft_cases") or []),
            }
        else:
            db.rollback()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(
        f"groups={len(report['groups'])} remove={sum(len(g['remove']) for g in report['groups'])} "
        f"errors={len(report['errors'])} applied={args.apply}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
