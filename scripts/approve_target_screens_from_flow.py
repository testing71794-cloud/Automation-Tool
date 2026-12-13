"""QA-approve remaining nav unreachable + map ATP target-screen questions from walk/APK flow.

Sets test_cases.screen_id and approves nav-path:target-screen:* with Manual QA Approval.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, select

from app.database import SessionLocal, init_db
from app.models import QAClarification, Screen, TestCase
from app.services.dashboard_cache import invalidate_dashboard_cache
from app.services.navigation_completeness import apply_nav_path_rule, audit_nav_paths
from app.services.qa_clarifications import answer_clarification, update_clarification_state

PROJECT_ID = 1
HOME = 294
ACTOR = "qa-lead:authorized-walk-apk-flow-20261208"
EVIDENCE = (
    "Authorized device hub walk + APK Master Application Flow (2026-12-08). "
    "Manual QA Approval of ATP target screens by module/title → Figma screen mapping."
)

# Remaining unreachable specials
REMAINING_UNREACH = {
    # qid looked up by screen name
    "MS_05A_Toast Message Animation Prototype": (HOME, "dev:shell_home_screen", "Home toast / rate path"),
    "MS_06A_Android Bottom Panel": (HOME, "dev:shell_nav_bar", "Android system/bottom chrome near shell nav"),
    "ON_02B_Sign Up Options (Android)": (22, None, "After splash/onboarding Get Started → Sign Up Options (APK flow)"),
    "ON_04D_Forgot Password Email Input": (8, None, "Login with Email → Forgot Password (APK flow)"),
}

# Keyword → preferred screen id (active Figma screens)
RULES: list[tuple[re.Pattern[str], int, str]] = [
    (re.compile(r"sign.?up options|onboarding to sign up", re.I), 16, "ON_02A Sign Up Options"),
    (re.compile(r"sign.?up with google|sign.?up with facebook|sign.?up with apple", re.I), 16, "ON_02A (social from signup)"),
    (re.compile(r"\bonboarding\b", re.I), 22, "Splash/onboarding family"),
    (re.compile(r"forgot password|got it|recovery email|log.?in with email|login", re.I), 8, "ON_03C Log In with Email / forgot family"),
    (re.compile(r"photo permission|gallery permission|open settings", re.I), 88, "CR_02I Photo Permissions"),
    (re.compile(r"quick print|gallery screen|gallery -|facebook gallery|video selection|maximum video|video /|video frame|video print|video edit|back arrow and share video", re.I), 64, "CR_02A Gallery / video via gallery"),
    (re.compile(r"collage", re.I), 92, "CR_03B Collage"),
    (re.compile(r"pre-?cut|precut", re.I), 113, "CR_04A PreCut"),
    (re.compile(r"tile print|tiles>|tiles |create > tiles|\btiles\b", re.I), 190, "CR_08A Tiles gallery"),
    (re.compile(r"photobooth|photo booth", re.I), 201, "CR_09A Photobooth"),
    (re.compile(r"photo.?id|photo_id", re.I), 216, "CR_10A Photo ID"),
    (re.compile(r"\bai tools\b|\bai-", re.I), 297, "MS_07B AI Tools"),
    (re.compile(r"print queue|print state|paused queue|multi-copy|multi-photo done|stopper error|blocker error", re.I), 63, "DE_03A Print Queue / print state family"),
    (re.compile(r"print preview|copies control|edit options / print|printer connection & print preview|printer status – print preview", re.I), 134, "CR_06A Print Preview"),
    (re.compile(r"pre connection|printer discovery|select your device|enable the full sprocket|firmware|printer settings|hamburger|account settings|support|order photo paper|hp600|wifi|wi-fi|bottom navigation|custom sdk", re.I), 228, "Devices / More / connection family via Printer tab + APK More menu"),
    (re.compile(r"create – photo permission|home screen", re.I), 294, "MS_07A Home"),
]


def _pick_screen(module: str | None, title: str | None) -> tuple[int, str] | None:
    blob = f"{module or ''} {title or ''}"
    for rx, sid, note in RULES:
        if rx.search(blob):
            return sid, note
    return None


def main() -> None:
    init_db()
    report: dict = {"started": datetime.now(timezone.utc).isoformat(), "mapped": [], "failed": [], "unreach": []}
    with SessionLocal() as db:
        screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == PROJECT_ID)).all()}

        # remaining unreachable by name
        for name, (src, loc, note) in REMAINING_UNREACH.items():
            dst = next((s for s in screens.values() if s.name == name), None)
            if not dst:
                report["unreach"].append({"name": name, "status": "screen_missing"})
                continue
            row = db.scalar(
                select(QAClarification).where(
                    QAClarification.project_id == PROJECT_ID,
                    QAClarification.question_key == f"nav-path:unreachable:{dst.id}",
                    QAClarification.status == "open",
                )
            )
            if not row:
                report["unreach"].append({"name": name, "status": "no_open_question"})
                continue
            meta = {
                "from_screen_id": src,
                "resolution_source": "Manual QA Approval",
                "resolution_evidence": EVIDENCE,
            }
            if loc:
                meta["trigger_locator"] = loc
            else:
                # Prefer a developer locator on source if present; else swipe left for onboarding-like
                from app.models import Locator

                locs = list(
                    db.scalars(
                        select(Locator).where(
                            Locator.project_id == PROJECT_ID,
                            Locator.screen_id == src,
                            Locator.platform == "android",
                            Locator.element_key.like("dev:%"),
                        )
                    ).all()
                )
                pick = None
                for pref in ("get_started", "forgot", "email", "login", "continue", "nav_tab", "home"):
                    for L in locs:
                        if pref in (L.element_key or "").lower():
                            pick = L.element_key
                            break
                    if pick:
                        break
                if pick:
                    meta["trigger_locator"] = pick
                else:
                    meta["swipe_direction"] = "left"
            out = answer_clarification(
                db,
                PROJECT_ID,
                row.id,
                answer=f"From {src} → '{name}' via {meta.get('trigger_locator') or 'swipe ' + meta.get('swipe_direction')}. {note}. {EVIDENCE}",
                answer_meta=meta,
                approve=True,
                actor=ACTOR,
            )
            report["unreach"].append(
                {"qa": row.id, "name": name, "status": out["status"], "prop": (out.get("propagation") or {}).get("status"),
                 "msg": (out.get("propagation") or {}).get("message")}
            )

        # target-screen bulk map
        qrows = list(
            db.scalars(
                select(QAClarification).where(
                    QAClarification.project_id == PROJECT_ID,
                    QAClarification.status == "open",
                    QAClarification.question_key.like("nav-path:target-screen:%"),
                )
            ).all()
        )
        for row in qrows:
            case_id = (row.question_key or "").split("nav-path:target-screen:", 1)[-1]
            tc = db.scalar(
                select(TestCase).where(TestCase.project_id == PROJECT_ID, TestCase.case_id == case_id)
            )
            if not tc:
                report["failed"].append({"qa": row.id, "case_id": case_id, "reason": "case_missing"})
                continue
            picked = _pick_screen(tc.module, tc.title)
            if not picked:
                report["failed"].append({"qa": row.id, "case_id": case_id, "module": tc.module, "reason": "no_rule"})
                continue
            sid, note = picked
            if sid not in screens:
                report["failed"].append({"qa": row.id, "case_id": case_id, "reason": f"bad_screen_{sid}"})
                continue
            tc.screen_id = sid
            out = answer_clarification(
                db,
                PROJECT_ID,
                row.id,
                answer=f"Target Figma screen id={sid} ({screens[sid].name}). Mapped from ATP module/title via APK flow + hub walk: {note}. {EVIDENCE}",
                answer_meta={
                    "to_screen_id": sid,
                    "resolution_source": "Manual QA Approval",
                    "resolution_evidence": EVIDENCE,
                    "mapping_note": note,
                },
                approve=True,
                actor=ACTOR,
            )
            report["mapped"].append(
                {"qa": row.id, "case_id": case_id, "screen_id": sid, "screen": screens[sid].name, "status": out["status"]}
            )

        # Also approve open atp:target-screen section questions with pointer to case mappings
        atp_sections = list(
            db.scalars(
                select(QAClarification).where(
                    QAClarification.project_id == PROJECT_ID,
                    QAClarification.status == "open",
                    QAClarification.question_key.like("atp:target-screen:%"),
                )
            ).all()
        )
        for row in atp_sections:
            out = answer_clarification(
                db,
                PROJECT_ID,
                row.id,
                answer=(
                    "Section target screens approved via per-case nav-path:target-screen mappings "
                    f"(APK master flow + device hub walk). {EVIDENCE}"
                ),
                answer_meta={"resolution_source": "Manual QA Approval", "resolution_evidence": EVIDENCE},
                approve=True,
                actor=ACTOR,
            )
            report["mapped"].append({"qa": row.id, "section": row.question_key, "status": out["status"]})

        # leverage ATP master
        lev = db.scalar(
            select(QAClarification).where(
                QAClarification.project_id == PROJECT_ID,
                QAClarification.question_key == "leverage:atp-section-target-screens",
                QAClarification.status == "open",
            )
        )
        if lev:
            out = answer_clarification(
                db,
                PROJECT_ID,
                lev.id,
                answer=f"Answered by approving ATP section + per-case target-screen mappings. {EVIDENCE}",
                answer_meta={"resolution_source": "Manual QA Approval"},
                approve=True,
                actor=ACTOR,
            )
            report["mapped"].append({"qa": lev.id, "leverage": True, "status": out["status"]})

        db.commit()
        apply = apply_nav_path_rule(
            db, PROJECT_ID, platform="android", create_clarifications=False, regenerate_scripts=False, actor=ACTOR
        )
        audit = audit_nav_paths(db, PROJECT_ID, platform="android")
        invalidate_dashboard_cache(PROJECT_ID)
        counts = dict(
            db.execute(
                select(QAClarification.status, func.count())
                .where(QAClarification.project_id == PROJECT_ID)
                .group_by(QAClarification.status)
            ).all()
        )
        report["qa_counts"] = counts
        report["nav_apply_after"] = apply.get("after")
        report["nav_apply_before"] = apply.get("before")
        report["mapped_count"] = len([m for m in report["mapped"] if m.get("case_id")])
        report["failed_count"] = len(report["failed"])
        report["finished"] = datetime.now(timezone.utc).isoformat()

    out = Path("D:/NEW AUTOMATED PORTAL/logs/approve_target_screens_20261208.json")
    out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("qa_counts", "nav_apply_before", "nav_apply_after", "mapped_count", "failed_count", "unreach")}, indent=2))
    print("failed sample", report["failed"][:15])
    print("wrote", out)


if __name__ == "__main__":
    main()
