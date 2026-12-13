"""Ingest developer PDF DFD (rendered PNG pages) into P1 and compare to approved v38.

Source: C:/Users/HP/Downloads/HP_Sprocket_Application_Navigation_DFD.pdf
Staging PNGs: data/dfd/_staging/hp-sprocket-app-nav-dfd-dev/page_*.png
Does NOT approve the new DFD as navigation source (compare only).
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import select  # noqa: E402

from app.database import SessionLocal, init_db  # noqa: E402
from app.models import DfdNavigationEdge, DfdScreenMapping, DfdVersion, Project  # noqa: E402
from app.services.dashboard_cache import invalidate_dashboard_cache  # noqa: E402
from app.services.dfd_extraction import extract_version  # noqa: E402
from app.services.dfd_navigation import map_version_screens  # noqa: E402
from app.services.dfd_storage import store_dfd_upload  # noqa: E402

PROJECT_ID = 1
DOC_NAME = "HP Sprocket Application Navigation DFD (dev PDF)"
STAGING = ROOT / "data" / "dfd" / "_staging" / "hp-sprocket-app-nav-dfd-dev"
OUT = ROOT / "logs" / "dev_nav_dfd_pdf_compare.json"
ACTOR = "qa-lead:dev-dfd-pdf-ingest-20261208"


def _norm(s: str | None) -> str:
    return " ".join((s or "").lower().replace("_", " ").split())


def _edge_key(e: DfdNavigationEdge) -> tuple:
    return (_norm(e.source_name), _norm(e.target_name), _norm(e.label), _norm(e.outcome), _norm(e.edge_type))


def _edge_dict(e: DfdNavigationEdge) -> dict:
    return {
        "from": e.source_name,
        "to": e.target_name,
        "label": e.label,
        "outcome": e.outcome,
        "edge_type": e.edge_type,
        "direction": e.direction,
        "status": e.status,
    }


def main() -> int:
    init_db()
    pages = sorted(STAGING.glob("page_*.png"))
    if not pages:
        raise SystemExit(f"No staging PNGs in {STAGING}")

    report: dict = {
        "started": datetime.now(timezone.utc).isoformat(),
        "source_pdf": r"C:\Users\HP\Downloads\HP_Sprocket_Application_Navigation_DFD.pdf",
        "document_name": DOC_NAME,
        "pages": [],
        "compare": {},
    }

    with SessionLocal() as db:
        project = db.get(Project, PROJECT_ID)
        if project is None:
            raise SystemExit("Project 1 missing")

        approved = db.scalar(
            select(DfdVersion).where(
                DfdVersion.project_id == PROJECT_ID,
                DfdVersion.approval_status == "approved",
            )
        )
        report["approved_version"] = (
            {
                "id": approved.id,
                "version_no": approved.version_no,
                "filename": approved.filename,
                "extraction_method": approved.extraction_method,
            }
            if approved
            else None
        )

        new_version_ids: list[int] = []
        for page in pages:
            data = page.read_bytes()
            res = store_dfd_upload(
                db,
                project,
                filename=f"HP_Sprocket_Application_Navigation_DFD__{page.name}",
                data=data,
                actor=ACTOR,
                document_name=DOC_NAME,
            )
            v: DfdVersion = res["version"]
            db.commit()
            extract_info = None
            extract_error = None
            try:
                extract_info = extract_version(db, v, actor=ACTOR, force_ai=True)
                db.commit()
            except Exception as exc:  # noqa: BLE001
                extract_error = f"{type(exc).__name__}: {exc}"
                db.rollback()
            v = db.get(DfdVersion, res["version"].id)
            new_version_ids.append(v.id)
            ext = json.loads(v.extraction_json) if v.extraction_json else {}
            report["pages"].append(
                {
                    "file": page.name,
                    "version_id": v.id,
                    "version_no": v.version_no,
                    "unchanged": res.get("unchanged"),
                    "extraction_status": v.extraction_status,
                    "extraction_method": v.extraction_method,
                    "extract_info": extract_info,
                    "extract_error": extract_error,
                    "screens": ext.get("screens") or [],
                    "starting_point": ext.get("starting_point") or ext.get("start"),
                    "edge_count": len(ext.get("edges") or []),
                    "edges_sample": (ext.get("edges") or [])[:30],
                    "warnings": (ext.get("warnings") or [])[:20],
                    "ai_tokens": ext.get("ai_tokens"),
                    "ai_model": ext.get("ai_model"),
                    "ai_provider": ext.get("ai_provider"),
                    "ai_error": ext.get("error"),
                }
            )

        new_edges = list(
            db.scalars(
                select(DfdNavigationEdge).where(
                    DfdNavigationEdge.project_id == PROJECT_ID,
                    DfdNavigationEdge.version_id.in_(new_version_ids),
                )
            ).all()
        )
        new_pairs = {_edge_key(e): e for e in new_edges}

        approved_edges: list[DfdNavigationEdge] = []
        if approved:
            approved_edges = list(
                db.scalars(
                    select(DfdNavigationEdge).where(
                        DfdNavigationEdge.project_id == PROJECT_ID,
                        DfdNavigationEdge.version_id == approved.id,
                    )
                ).all()
            )
        appr_pairs = {_edge_key(e): e for e in approved_edges}

        only_new = [k for k in new_pairs if k not in appr_pairs]
        only_old = [k for k in appr_pairs if k not in new_pairs]
        both = [k for k in new_pairs if k in appr_pairs]

        map_reports = []
        for vid in new_version_ids:
            v = db.get(DfdVersion, vid)
            if not v or v.extraction_status != "extracted":
                map_reports.append(
                    {
                        "version_id": vid,
                        "skipped": True,
                        "reason": v.extraction_status if v else "missing",
                    }
                )
                continue
            try:
                mr = map_version_screens(db, v)
                db.commit()
                map_reports.append({"version_id": vid, "result": mr})
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                map_reports.append({"version_id": vid, "error": f"{type(exc).__name__}: {exc}"})

        mappings = list(
            db.scalars(
                select(DfdScreenMapping).where(
                    DfdScreenMapping.project_id == PROJECT_ID,
                    DfdScreenMapping.version_id.in_(new_version_ids),
                )
            ).all()
        )

        report["compare"] = {
            "new_version_ids": new_version_ids,
            "new_edge_count": len(new_edges),
            "approved_edge_count": len(approved_edges),
            "overlap_count": len(both),
            "only_in_new_count": len(only_new),
            "only_in_approved_count": len(only_old),
            "only_in_new_sample": [_edge_dict(new_pairs[k]) for k in only_new[:50]],
            "only_in_approved_sample": [_edge_dict(appr_pairs[k]) for k in only_old[:50]],
            "new_screens_union": sorted(
                {
                    s
                    for p in report["pages"]
                    for s in (p.get("screens") or [])
                    if isinstance(s, str) and s.strip()
                }
            ),
            "screen_mapping": map_reports,
            "mapping_status_counts": dict(Counter(m.status for m in mappings)),
            "mappings_sample": [
                {
                    "dfd_screen": m.dfd_screen_name,
                    "status": m.status,
                    "screen_id": m.screen_id,
                    "match_rule": m.match_rule,
                    "is_pseudo": m.is_pseudo,
                }
                for m in mappings[:60]
            ],
        }

        invalidate_dashboard_cache(PROJECT_ID)
        report["finished"] = datetime.now(timezone.utc).isoformat()

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(
        json.dumps(
            {
                "out": str(OUT),
                "pages": [
                    {
                        "file": p["file"],
                        "version_id": p["version_id"],
                        "status": p["extraction_status"],
                        "method": p["extraction_method"],
                        "edges": p["edge_count"],
                        "error": p["extract_error"] or p.get("ai_error"),
                        "provider": p.get("ai_provider"),
                        "tokens": p.get("ai_tokens"),
                    }
                    for p in report["pages"]
                ],
                "compare": {
                    k: report["compare"].get(k)
                    for k in (
                        "new_edge_count",
                        "approved_edge_count",
                        "overlap_count",
                        "only_in_new_count",
                        "only_in_approved_count",
                        "mapping_status_counts",
                        "new_screens_union",
                    )
                },
            },
            indent=2,
            default=str,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
