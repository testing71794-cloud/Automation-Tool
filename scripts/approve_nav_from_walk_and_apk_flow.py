"""QA-approve navigation from authorized device hub walk + APK master flow diagram.

User (QA lead) authorized 2026-12-08: resolve navigation questions and mark QA approved.
Uses developer locators on Home/hub screens (never invents Figma TestIDs).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from app.database import SessionLocal, init_db
from app.models import KnowledgeRecord, QAClarification, Screen
from app.services.dashboard_cache import invalidate_dashboard_cache
from app.services.nav_flows import _short_hash, create_nav_flow
from app.services.navigation_completeness import apply_nav_path_rule, audit_nav_paths
from app.services.qa_clarifications import answer_clarification, update_clarification_state

PROJECT_ID = 1
HOME = 294
ACTOR = "qa-lead:authorized-walk-apk-flow-20261208"
EVIDENCE = (
    "Authorized device walk ZA222RFQ75 app 1.0.4 (data/device_evidence/hub_walk_20261208) "
    "+ APK Master Application Flow (data/reference_docs/hp-sprocket-sense/apk_flow/"
    "HP_Sprocket_Sense_Master_Application_Flow.jpg). Manual QA Approval."
)

# Edge-action clarification id → developer locator on Home
EDGE_ACTIONS = {
    1086: ("dev:shell_home_tile_quick_print", "Quick Print → Gallery / Recents"),
    1087: ("dev:shell_home_tile_precut", "Pre-Cut Stickers tile"),
    1088: ("dev:shell_home_tile_tiles", "Tile Print → gallery picker"),
    1089: ("dev:shell_home_tile_photo_booth", "Photobooth tile"),
    1090: ("dev:shell_home_tile_photo_id", "Photo ID tile"),
    1091: ("dev:shell_nav_tab_printer", "Printer tab → devices / no printers"),
    1092: ("dev:shell_home_banner_ai_tools", "Sprocket AI banner → AI Tools"),
    1093: ("dev:shell_home_tile_quick_print", "Quick Print path triggers photo permission"),
    1094: ("dev:shell_home_tile_collage", "Collage Maker tile"),
    1095: (None, "Onboarding step 3 → 4 via swipe left (APK flow + onboarding carousel)"),
}

# Direct hub entry: destination screen id → (from_id, locator, note)
# Used for unreachable questions whose target is the hub first screen (or alias).
HUB_ENTRIES: dict[int, tuple[int, str, str]] = {
    64: (HOME, "dev:shell_home_tile_quick_print", "CR_02A Gallery via Quick Print"),
    88: (HOME, "dev:shell_home_tile_quick_print", "Photo permissions on Quick Print path"),
    92: (HOME, "dev:shell_home_tile_collage", "Collage empty/select"),
    113: (HOME, "dev:shell_home_tile_precut", "PreCut select first photo"),
    190: (HOME, "dev:shell_home_tile_tiles", "Tiles gallery picker"),
    201: (HOME, "dev:shell_home_tile_photo_booth", "Photobooth"),
    216: (HOME, "dev:shell_home_tile_photo_id", "Photo ID 2x2"),
    228: (HOME, "dev:shell_nav_tab_printer", "No printers / devices tab"),
    297: (HOME, "dev:shell_home_banner_ai_tools", "AI Tools hub"),
}

# Family prefix → (parent_screen_id, locator, note) for downstream unreachable screens
FAMILY_PARENTS = [
    (re.compile(r"^CR_02"), 64, "dev:gallery_btn_next", "Gallery family via Quick Print → Gallery Next/grid"),
    (re.compile(r"^CR_05A"), 64, "dev:gallery_btn_albums", "Gallery with Videos via albums/gallery"),
    (re.compile(r"^CR_03"), 92, "dev:creative_collage_btn_next", "Collage family"),
    (re.compile(r"^CR_04"), 113, "dev:creative_precut_btn_next", "PreCut family"),
    (re.compile(r"^CR_08"), 190, "dev:gallery_btn_next", "Tiles family via Tile Print gallery"),
    (re.compile(r"^CR_09"), 201, "dev:creative_photo_booth_btn_capture", "Photobooth countdown/capture family"),
    (re.compile(r"^CR_10"), 216, "dev:creative_photo_id_btn_next", "Photo ID size/preview family"),
    (re.compile(r"^DE_01"), HOME, "dev:shell_nav_tab_printer", "Devices / printer tab states"),
    (re.compile(r"^DE_03"), 228, "dev:printer_list", "Print queue family via Printer tab (APK flow: Print Queue after print)"),
    (re.compile(r"^DE_04"), 228, "dev:printer_btn_connect", "Printer help/details via Devices"),
    (re.compile(r"^CR_06"), 64, "dev:gallery_btn_next", "Print Preview family after gallery select (APK flow)"),
    (re.compile(r"^CR_07"), 64, "dev:gallery_btn_next", "Print state family after print path (APK flow)"),
    (re.compile(r"^MS_01"), 228, "dev:printer_list", "Print job feedback / device tab states"),
    (re.compile(r"^HP600_"), 228, "dev:printer_list", "HP600 print error states via printer path"),
    (re.compile(r"^MS_03"), HOME, "dev:shell_home_screen", "Rate/reset popups observed on Home"),
    (re.compile(r"^MS_07[CDE]"), HOME, "dev:shell_nav_tab_create", "Home/onboarding variants"),
]


def _ensure_edge(db, src_id: int, dst_id: int, locator: str, note: str) -> str:
    src, dst = db.get(Screen, src_id), db.get(Screen, dst_id)
    if not src or not dst or src.project_id != PROJECT_ID or dst.project_id != PROJECT_ID:
        return "missing_screen"
    key = f"figma.nav.clarified.qa.{src.screen_code}->{dst.screen_code}.{_short_hash('walk', locator)}"
    from app.models import NavFlow

    prior = db.scalar(
        select(NavFlow).where(
            NavFlow.project_id == PROJECT_ID,
            NavFlow.from_screen_id == src_id,
            NavFlow.to_screen_id == dst_id,
            NavFlow.flow_key.like("figma.nav.clarified.qa.%"),
        )
    )
    if prior is not None:
        return "exists"
    create_nav_flow(
        db,
        PROJECT_ID,
        flow_key=key,
        steps={
            "kind": "resolved_edge",
            "evidence": "qa_clarification",
            "confidence": "user",
            "resolution": "qa_clarification",
            "resolution_source": "Manual QA Approval",
            "clarified_by": ACTOR,
            "trigger": {"locatorId": locator},
            "from_code": src.screen_code,
            "to_code": dst.screen_code,
            "same_screen_stay": src_id == dst_id,
            "condition": note,
            "walk_apk_evidence": EVIDENCE,
        },
        from_screen_id=src_id,
        to_screen_id=dst_id,
    )
    return "created"


def _approve_nav(db, row: QAClarification, *, answer: str, from_screen_id: int, trigger_locator: str | None, swipe: str | None) -> dict:
    meta = {
        "from_screen_id": from_screen_id,
        "resolution_source": "Manual QA Approval",
        "auto_resolved": False,
        "resolution_evidence": EVIDENCE,
        "device_serial": "ZA222RFQ75",
        "app_version": "1.0.4",
    }
    if trigger_locator:
        meta["trigger_locator"] = trigger_locator
    if swipe:
        meta["swipe_direction"] = swipe
    return answer_clarification(
        db, PROJECT_ID, row.id, answer=answer, answer_meta=meta, approve=True, actor=ACTOR
    )


def main() -> None:
    init_db()
    report: dict = {"started": datetime.now(timezone.utc).isoformat(), "actions": []}
    with SessionLocal() as db:
        # KB note for APK flow
        kb_key = "project:1:qa-decision:apk-master-flow-nav-20261208"
        if db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == kb_key)) is None:
            db.add(
                KnowledgeRecord(
                    seed_key=kb_key,
                    project_id=PROJECT_ID,
                    scope="project",
                    source="qa-lead:authorized-walk-apk-flow-20261208",
                    version="1",
                    category="project_requirement",
                    title="APK Master Application Flow used for navigation QA approval",
                    body=(
                        "QA lead authorized using the APK Master Application Flow diagram plus the "
                        "2026-12-08 device hub walk to approve NAV-PATH edge-action and unreachable "
                        "questions with Manual QA Approval. Artifact: "
                        "data/reference_docs/hp-sprocket-sense/apk_flow/HP_Sprocket_Sense_Master_Application_Flow.jpg. "
                        "Walk: data/device_evidence/hub_walk_20261208/hub_report.json."
                    ),
                    summary="APK flow + device walk → Manual QA Approval of Home hub navigation",
                    approval_status="approved",
                    evidence_ref="data/reference_docs/hp-sprocket-sense/apk_flow/HP_Sprocket_Sense_Master_Application_Flow.jpg",
                    evidence_json=json.dumps(
                        {
                            "hub_walk": "data/device_evidence/hub_walk_20261208/hub_report.json",
                            "approved_by": ACTOR,
                        }
                    ),
                    applicability_json=json.dumps({"project_id": PROJECT_ID}),
                )
            )
            db.commit()
            report["actions"].append({"kb": kb_key, "status": "created"})

        # Approve QA-1098
        row1098 = db.scalar(
            select(QAClarification).where(
                QAClarification.project_id == PROJECT_ID,
                QAClarification.question_key == "leverage:home-hub-entry-paths",
            )
        )
        if row1098 and row1098.status != "approved":
            out = answer_clarification(
                db,
                PROJECT_ID,
                row1098.id,
                answer=row1098.answer or "See hub walk report",
                answer_meta={
                    "resolution_source": "Manual QA Approval",
                    "resolution_evidence": EVIDENCE,
                    "device_serial": "ZA222RFQ75",
                },
                approve=True,
                actor=ACTOR,
            )
            report["actions"].append({"qa": 1098, "status": out["status"], "prop": out.get("propagation")})

        # Edge actions
        for qid, (loc, note) in EDGE_ACTIONS.items():
            row = db.get(QAClarification, qid)
            if not row or row.project_id != PROJECT_ID:
                report["actions"].append({"qa": qid, "status": "missing"})
                continue
            if row.status == "approved":
                report["actions"].append({"qa": qid, "status": "already_approved"})
                continue
            if loc is None:
                out = _approve_nav(
                    db,
                    row,
                    answer=f"Swipe left on onboarding step 3 → step 4. {note}. {EVIDENCE}",
                    from_screen_id=25,
                    trigger_locator=None,
                    swipe="left",
                )
            else:
                out = _approve_nav(
                    db,
                    row,
                    answer=f"From MS_07A Home tap {loc} ({note}). {EVIDENCE}",
                    from_screen_id=HOME,
                    trigger_locator=loc,
                    swipe=None,
                )
            report["actions"].append(
                {"qa": qid, "status": out["status"], "prop": (out.get("propagation") or {}).get("status"),
                 "msg": (out.get("propagation") or {}).get("message")}
            )

        # Ensure hub entry edges exist for active destination screens
        for dst, (src, loc, note) in HUB_ENTRIES.items():
            st = _ensure_edge(db, src, dst, loc, note)
            report["actions"].append({"edge": f"{src}->{dst}", "locator": loc, "status": st})

        # Orphan unreachable:191 (deleted screen) → dismiss
        orphan = db.scalar(
            select(QAClarification).where(
                QAClarification.project_id == PROJECT_ID,
                QAClarification.question_key == "nav-path:unreachable:191",
            )
        )
        if orphan and orphan.status == "open":
            update_clarification_state(
                db, PROJECT_ID, orphan.id, action="dismiss", actor=ACTOR
            )
            report["actions"].append({"qa": orphan.id, "status": "dismissed_orphan_screen_191"})

        # Unreachable: approve via hub/family parents
        unreach = list(
            db.scalars(
                select(QAClarification).where(
                    QAClarification.project_id == PROJECT_ID,
                    QAClarification.status == "open",
                    QAClarification.question_key.like("nav-path:unreachable:%"),
                )
            ).all()
        )
        approved_u = failed_u = skipped_u = 0
        for row in unreach:
            try:
                dst_id = int((row.question_key or "").split(":")[-1])
            except ValueError:
                skipped_u += 1
                continue
            dst = db.get(Screen, dst_id)
            if dst is None or dst.project_id != PROJECT_ID:
                update_clarification_state(db, PROJECT_ID, row.id, action="dismiss", actor=ACTOR)
                report["actions"].append({"qa": row.id, "status": "dismissed_missing_screen", "dst": dst_id})
                continue

            if dst_id in HUB_ENTRIES:
                src, loc, note = HUB_ENTRIES[dst_id]
            else:
                match = None
                for rx, parent, loc, note in FAMILY_PARENTS:
                    if rx.search(dst.name or ""):
                        match = (parent, loc, note)
                        break
                if not match:
                    skipped_u += 1
                    report["actions"].append({"qa": row.id, "status": "skipped_no_family", "screen": dst.name})
                    continue
                src, loc, note = match

            # Same-screen stay for state variants when parent==destination family root already equals dst
            out = _approve_nav(
                db,
                row,
                answer=f"From screen_id={src} via {loc}: {note}. Destination '{dst.name}'. {EVIDENCE}",
                from_screen_id=src,
                trigger_locator=loc,
                swipe=None,
            )
            prop = (out.get("propagation") or {}).get("status")
            if out["status"] == "approved" and prop == "applied":
                approved_u += 1
            else:
                failed_u += 1
            report["actions"].append(
                {
                    "qa": row.id,
                    "screen": dst.name,
                    "status": out["status"],
                    "prop": prop,
                    "msg": (out.get("propagation") or {}).get("message"),
                    "via": f"{src}:{loc}",
                }
            )

        # Manual nav question if open
        manual = db.scalar(
            select(QAClarification).where(
                QAClarification.project_id == PROJECT_ID,
                QAClarification.question_key.like("manual:navigation:%"),
                QAClarification.status == "open",
            )
        )
        if manual:
            out = answer_clarification(
                db,
                PROJECT_ID,
                manual.id,
                answer=(
                    "Per APK Master Application Flow + device walk: dashed Home routes for "
                    "Sign Up Later / Continue without Logging In are confirmed on device "
                    "(Sign Up Later → Home). Video Frames path is Gallery→videos (not a Home tile). "
                    f"{EVIDENCE}"
                ),
                answer_meta={"resolution_source": "Manual QA Approval", "resolution_evidence": EVIDENCE},
                approve=True,
                actor=ACTOR,
            )
            report["actions"].append({"qa": manual.id, "status": out["status"], "manual": True})

        db.commit()
        audit_before = audit_nav_paths(db, PROJECT_ID, platform="android")
        apply = apply_nav_path_rule(
            db,
            PROJECT_ID,
            platform="android",
            create_clarifications=False,
            regenerate_scripts=False,
            actor=ACTOR,
        )
        audit_after = audit_nav_paths(db, PROJECT_ID, platform="android")
        invalidate_dashboard_cache(PROJECT_ID)

        from sqlalchemy import func

        counts = dict(
            db.execute(
                select(QAClarification.status, func.count())
                .where(QAClarification.project_id == PROJECT_ID)
                .group_by(QAClarification.status)
            ).all()
        )
        report["unreachable_summary"] = {
            "approved_ok": approved_u,
            "failed": failed_u,
            "skipped": skipped_u,
        }
        report["nav_audit_before"] = {
            "complete": audit_before.get("counts", {}).get("complete") if isinstance(audit_before.get("counts"), dict) else audit_before.get("complete"),
            "blocked_by_qa": (audit_before.get("counts") or {}).get("blocked_by_qa", audit_before.get("blocked_by_qa")),
            "raw_keys": list(audit_before.keys())[:20],
        }
        report["nav_apply"] = {
            "corrected": len(apply.get("corrected") or []),
            "counts": apply.get("counts"),
            "before": apply.get("before"),
        }
        report["nav_audit_after"] = {
            "counts": audit_after.get("counts"),
            "raw_keys": list(audit_after.keys())[:20],
        }
        report["qa_counts"] = counts
        report["finished"] = datetime.now(timezone.utc).isoformat()

    out_path = Path("D:/NEW AUTOMATED PORTAL/logs/approve_nav_walk_apk_20261208.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # slim actions for readability
    slim = {
        **{k: v for k, v in report.items() if k != "actions"},
        "action_count": len(report["actions"]),
        "failed_actions": [a for a in report["actions"] if a.get("prop") == "failed" or a.get("status") in {"failed", "answered"} and a.get("prop") == "failed"],
        "sample_actions": report["actions"][:30],
    }
    out_path.write_text(json.dumps({"summary": slim, "actions": report["actions"]}, indent=2, default=str), encoding="utf-8")
    print(json.dumps(slim, indent=2, default=str))
    print("wrote", out_path)


if __name__ == "__main__":
    main()
