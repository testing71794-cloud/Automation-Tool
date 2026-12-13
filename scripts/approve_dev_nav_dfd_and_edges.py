"""Consolidate dev PDF DFD pages → one JSON version, approve it, resolve ON_02B edge actions.

Does not un-approve v38 (different document). Newest approved becomes primary for reapply.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import select  # noqa: E402

from app.database import SessionLocal, init_db  # noqa: E402
from app.models import DfdVersion, Project, QAClarification  # noqa: E402
from app.services.dashboard_cache import invalidate_dashboard_cache  # noqa: E402
from app.services.dfd_extraction import extract_version  # noqa: E402
from app.services.dfd_navigation import approve_version, map_version_screens  # noqa: E402
from app.services.dfd_storage import store_dfd_upload  # noqa: E402
from app.services.navigation_completeness import apply_nav_path_rule  # noqa: E402
from app.services.qa_clarifications import answer_clarification  # noqa: E402

PROJECT_ID = 1
DOC = "HP Sprocket Application Navigation DFD (dev PDF)"
ACTOR = "qa-lead:dev-dfd-approve-20261208"
EVIDENCE = (
    "Authorized: developer Application Navigation DFD PDF "
    "(versions page_01..04 / consolidated) + device walk ZA222RFQ75 "
    "Sign Up Options labels (Sign up with Email, I already have an account)."
)
OUT = ROOT / "logs" / "approve_dev_nav_dfd.json"


def main() -> int:
    init_db()
    report: dict = {"started": datetime.now(timezone.utc).isoformat(), "steps": []}
    with SessionLocal() as db:
        project = db.get(Project, PROJECT_ID)
        pages = list(
            db.scalars(
                select(DfdVersion)
                .where(DfdVersion.project_id == PROJECT_ID, DfdVersion.id.in_([40, 41, 42, 43]))
                .order_by(DfdVersion.id)
            ).all()
        )
        if len(pages) != 4:
            raise SystemExit(f"Expected versions 40-43, found {[p.id for p in pages]}")

        screens: list[str] = []
        edges: list[dict] = []
        notes: list[str] = []
        start = None
        for p in pages:
            ext = json.loads(p.extraction_json or "{}")
            if start is None:
                start = ext.get("starting_point") or ext.get("start")
            for s in ext.get("screens") or []:
                if s not in screens:
                    screens.append(s)
            for e in ext.get("edges") or []:
                edges.append(e)
            notes.extend(ext.get("warnings") or [])
            notes.append(f"Merged from DFD version {p.id} ({p.filename})")

        payload = {
            "starting_point": start,
            "screens": screens,
            "edges": [
                {
                    "from": e.get("source") or e.get("from"),
                    "to": e.get("target") or e.get("to"),
                    "label": e.get("label") or "",
                    "dashed": bool(e.get("dashed")),
                }
                for e in edges
                if (e.get("source") or e.get("from")) and (e.get("target") or e.get("to"))
            ],
            "notes": notes,
            "source": "HP_Sprocket_Application_Navigation_DFD.pdf pages 1-4 consolidated",
        }
        raw = json.dumps(payload, indent=2).encode("utf-8")
        stored = store_dfd_upload(
            db,
            project,
            filename="HP_Sprocket_Application_Navigation_DFD_consolidated.json",
            data=raw,
            actor=ACTOR,
            document_name=DOC,
        )
        v = stored["version"]
        db.commit()
        extract_info = extract_version(db, v, actor=ACTOR)
        db.commit()
        map_info = map_version_screens(db, v)
        db.commit()
        report["steps"].append(
            {
                "consolidated_version_id": v.id,
                "unchanged": stored.get("unchanged"),
                "extract": extract_info,
                "map": map_info,
                "edge_count": len(payload["edges"]),
                "screen_count": len(screens),
            }
        )

        # Approve consolidated PDF DFD (does not supersede v38 — different document)
        approved = approve_version(db, v, actor=ACTOR, accept_suggested=False)
        report["steps"].append({"approve": approved})

        # Resolve ON_02B edge actions from device + DFD evidence
        # QA-1110: I already have an account → login (developer locator exists)
        row1110 = db.get(QAClarification, 1110)
        if row1110 and row1110.status == "open":
            out = answer_clarification(
                db,
                PROJECT_ID,
                1110,
                answer=(
                    "From ON_02B tap developer locator auth_signup_link_login "
                    "('I already have an account') → ON_03B Log In Options. "
                    f"{EVIDENCE}"
                ),
                answer_meta={
                    "from_screen_id": 17,
                    "trigger_locator": "dev:auth_signup_link_login",
                    "resolution_source": "Device Navigation Observation",
                    "resolution_evidence": EVIDENCE,
                    "device_serial": "ZA222RFQ75",
                },
                approve=True,
                actor=ACTOR,
            )
            report["steps"].append({"qa": 1110, "status": out["status"], "prop": out.get("propagation")})

        # QA-1109: Sign up with Email — no Semantics ID in developer doc; device content-desc
        row1109 = db.get(QAClarification, 1109)
        if row1109 and row1109.status == "open":
            out = answer_clarification(
                db,
                PROJECT_ID,
                1109,
                answer=(
                    "From ON_02B tap content-desc 'Sign up with Email' → ON_02C. "
                    "Developer document has no auth_signup_btn_email Semantics ID; "
                    f"device + DFD auth options path. {EVIDENCE}"
                ),
                answer_meta={
                    "from_screen_id": 17,
                    "device_content_desc": "Sign up with Email",
                    "resolution_source": "Device Navigation Observation",
                    "resolution_evidence": EVIDENCE,
                    "device_serial": "ZA222RFQ75",
                },
                approve=True,
                actor=ACTOR,
            )
            report["steps"].append({"qa": 1109, "status": out["status"], "prop": out.get("propagation")})

        db.commit()
        nav = apply_nav_path_rule(
            db,
            PROJECT_ID,
            platform="android",
            correct=True,
            create_clarifications=True,
            regenerate_scripts=False,
            actor=ACTOR,
        )
        report["nav_path"] = {
            "before": nav.get("before"),
            "after": nav.get("after"),
            "blocked": len(nav.get("blocked") or []),
            "top": (nav.get("top_blocking_questions") or [])[:8],
        }

        # Status snapshot
        approved_rows = db.execute(
            select(DfdVersion).where(
                DfdVersion.project_id == PROJECT_ID,
                DfdVersion.approval_status == "approved",
            )
        ).scalars().all()
        report["approved_versions"] = [
            {"id": x.id, "filename": x.filename, "approved_by": x.approved_by, "approved_at": x.approved_at}
            for x in approved_rows
        ]
        open_nav = db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == PROJECT_ID,
                QAClarification.status == "open",
                QAClarification.question_key.like("nav-path:%"),
            )
        ).all()
        report["open_nav_path"] = [{"id": q.id, "key": q.question_key} for q in open_nav]
        invalidate_dashboard_cache(PROJECT_ID)
        report["finished"] = datetime.now(timezone.utc).isoformat()

    OUT.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
