"""Ingest an already-captured device walk (screens.json + XML/PNG artifacts) as draft device captures.

Usage: python scripts/ingest_device_walk.py <walk_dir> --project-id 1 --serial ZA222RFQ75 \
           --model "motorola edge 50 fusion" --app-version 1.0.4
Nothing is approved; ambiguous/unmapped mappings become QA clarifications.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import settings  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.migrations import ensure_device_capture_schema  # noqa: E402
from app.models import Project  # noqa: E402
from app.services.device_capture import PERMISSION_PACKAGES, ingest_capture, serialize_capture  # noqa: E402


def _ts(raw: str | None) -> datetime | None:
    try:
        return datetime.strptime(raw, "%Y-%m-%dT%H:%M:%S%z") if raw else None
    except ValueError:
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("walk_dir")
    ap.add_argument("--project-id", type=int, required=True)
    ap.add_argument("--serial", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--app-version", required=True)
    args = ap.parse_args()
    src = Path(args.walk_dir)
    db_json = json.loads((src / "screens.json").read_text(encoding="utf-8"))
    print(json.dumps(ensure_device_capture_schema(engine), default=str))
    with SessionLocal() as db:
        project = db.get(Project, args.project_id)
        if not project:
            raise SystemExit("project not found")
        app_pkg = project.app_package or "com.caglobal.hp.sprocket"
        dest = settings.backups_dir.parent / "device_captures" / (project.slug or f"project-{project.id}") / f"walk-{src.name}"
        if not dest.exists():
            shutil.copytree(src, dest)
        transitions = db_json.get("transitions", [])
        perms = db_json.get("permission_dialogs", [])
        report, skipped = [], []
        for sig, s in sorted(db_json["screens"].items(), key=lambda kv: kv[1]["seq"]):
            counts = s.get("counts") or {}
            if s["package"] != app_pkg and s["package"] not in PERMISSION_PACKAGES:
                skipped.append({"sig": sig, "reason": f"outside the app ({s['package']})"})
                continue
            if not counts.get("total_nodes"):
                skipped.append({"sig": sig, "reason": "no app nodes (status-bar-only capture)"})
                continue
            xml_file = s.get("page_source_file") or f"{s['name']}.xml"
            png_file = s.get("screenshot_file") or f"{s['name']}.png"
            xml = (dest / xml_file).read_bytes()
            extra = [{"class": e["class"], "package": e["package"], "resource_id": e["resource_id"],
                      "content_desc": e["content_desc"], "text": e["text"],
                      "bounds": "[{},{}][{},{}]".format(*e["bounds"]), "clickable": e["clickable"],
                      "attrs": e.get("attrs") or {}, "scroll_pos": e.get("scroll_pos")}
                     for e in s.get("elements", []) if e.get("scroll_pos") not in (None, "0")]
            partial = bool(s.get("partial_capture")) or "settings" not in s
            gaps = list(s.get("gaps") or [])
            if "settings" not in s:
                gaps.append("captured before full-capture settings (allowInvisibleElements/enableMultiWindows) were applied")
            cap = ingest_capture(
                db, project.id, xml=xml, capture_key=sig, app_package=app_pkg, capture_method="agent_walk",
                window_package=s["package"], activity=s["activity"], app_version=args.app_version,
                device_serial=args.serial, device_model=args.model, captured_at=_ts(s.get("captured_at")),
                page_source_path=str(dest / xml_file),
                screenshot_path=str(dest / png_file) if (dest / png_file).exists() else None,
                screenshot_sha256=s.get("screenshot_sha256"), extra_nodes=extra, partial=partial, gaps=gaps,
                navigation_evidence={"path_from_launch": s.get("path"),
                                     "transitions": [t for t in transitions if sig in (t["from"], t["to"])],
                                     "permission_dialogs": [p for p in perms if sig in (p.get("dialog_screen"), p.get("trigger_screen"))],
                                     "status": "evidence only — not approved navigation"},
            )
            report.append(cap)
        # Rate popup: seen only mid-scroll on the home screen (original capture discarded) → partial capture.
        rate_xml = dest / "S012_e6e0a3214649_scroll0_down1.xml"
        if rate_xml.exists():
            cap = ingest_capture(
                db, project.id, xml=rate_xml.read_bytes(), capture_key="rate_popup:e6e0a3214649", app_package=app_pkg,
                capture_method="agent_walk", window_package=app_pkg, activity="com.hp.impulse.sprocket.MainActivity",
                app_version=args.app_version, device_serial=args.serial, device_model=args.model,
                page_source_path=str(rate_xml), screen_label="Rate App popup", partial=True,
                gaps=["rate popup appeared during home-screen scroll capture; no dedicated screenshot",
                      "dismissed with 'No Thanks' (returned to home); 'Rate' never tapped"],
                navigation_evidence={"trigger_screen": "e6e0a3214649 (home / Create tab)",
                                     "dismissed_with": "No Thanks", "result": "returned to home",
                                     "status": "evidence only — not approved navigation"},
            )
            report.append(cap)
        db.commit()
        out = [serialize_capture(c) for c in report]
        (dest / "ingest_report.json").write_text(json.dumps({"captures": out, "skipped": skipped}, default=str, indent=1),
                                                 encoding="utf-8")
        for c in out:
            print(c["id"], c["capture_key"], c["kind"], (c["screen_label"] or "")[:40].replace("\n", " "), c["counts"].get("total_nodes"),
                  c["mapping_status"], c["suggested_screen_id"], c["mapping_confidence"], c["question_id"], "partial" if c["partial"] else "")
        print("skipped:", skipped)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
