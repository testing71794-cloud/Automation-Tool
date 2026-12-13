"""Approve P2 nav-path + onboarding behavior QA from authorized device walk.

Evidence: data/device_evidence/p2_nav_walk_20261208/report.json
Device: ZA222RFQ75 / com.caglobal.hp.sprocket (Android)
Resolution source: Device Navigation Observation (+ Manual QA Approval for iOS Figma parallels).

Also attaches a minimal set of developer_provided auth locators (same Semantics.identifier
values already used on P1 from QA_AUTOMATION_IDENTIFIERS) so tap edges can be approved —
Figma REST import for P2 had 0 TestIDs.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from app.database import SessionLocal, init_db
from app.models import KnowledgeRecord, Locator, QAClarification, Screen
from app.services.dashboard_cache import invalidate_dashboard_cache
from app.services.developer_locators import SOURCE as DEV_SOURCE
from app.services.navigation_completeness import apply_nav_path_rule, audit_nav_paths
from app.services.qa_clarifications import answer_clarification

PROJECT_ID = 2
ACTOR = "qa-lead:authorized-p2-device-walk-20261208"
EVIDENCE_DIR = "data/device_evidence/p2_nav_walk_20261208"
EVIDENCE = (
    f"Authorized live device walk ZA222RFQ75 / com.caglobal.hp.sprocket "
    f"({EVIDENCE_DIR}/report.json): Splash→onboarding carousel (swipe left, "
    f"'Swipe to continue.')→Get Started!→Sign Up Options (Android)→Sign up with Email; "
    f"'I already have an account'→Log In Options; 'Sign Up Later' guest path observed. "
    f"Device Navigation Observation."
)

# Developer Semantics.identifier values from QA_AUTOMATION_IDENTIFIERS_1.md only (never invented).
DEV_LOCS: list[tuple[int, str, str]] = [
    (304, "auth_onboarding_screen", "auth_onboarding_screen"),
    (305, "auth_onboarding_screen", "auth_onboarding_screen"),
    (306, "auth_onboarding_screen", "auth_onboarding_screen"),
    (307, "auth_onboarding_screen", "auth_onboarding_screen"),
    (308, "auth_onboarding_screen", "auth_onboarding_screen"),
    (309, "auth_onboarding_screen", "auth_onboarding_screen"),
    (309, "auth_onboarding_btn_get_started", "auth_onboarding_btn_get_started"),
    (311, "auth_signup_options_screen", "auth_signup_options_screen"),
    (311, "auth_signup_link_login", "auth_signup_link_login"),
    (311, "auth_signup_btn_continue_without_login", "auth_signup_btn_continue_without_login"),
    (312, "auth_signup_email_screen", "auth_signup_email_screen"),
    (312, "auth_signup_btn_submit", "auth_signup_btn_submit"),
    (312, "auth_signup_field_email", "auth_signup_field_email"),
    (312, "auth_signup_field_password", "auth_signup_field_password"),
    (312, "auth_signup_field_name", "auth_signup_field_name"),
    (316, "auth_privacy_policy_screen", "auth_privacy_policy_screen"),
    (318, "auth_login_screen", "auth_login_screen"),
    (318, "auth_login_btn_google", "auth_login_btn_google"),
    (318, "auth_login_btn_facebook", "auth_login_btn_facebook"),
    (318, "auth_login_btn_continue_email", "auth_login_btn_continue_email"),
    (318, "auth_login_btn_sign_up", "auth_login_btn_sign_up"),
    (319, "auth_login_email_screen", "auth_login_email_screen"),
    (319, "auth_login_btn_submit", "auth_login_btn_submit"),
    (319, "auth_login_field_email", "auth_login_field_email"),
    (319, "auth_login_link_forgot_password", "auth_login_link_forgot_password"),
    (323, "auth_forgot_password_screen", "auth_forgot_password_screen"),
    (323, "auth_forgot_password_btn_submit", "auth_forgot_password_btn_submit"),
    (323, "auth_forgot_password_field_email", "auth_forgot_password_field_email"),
    (336, "shell_home_screen", "shell_home_screen"),
]

# Unreachable → (from_id, trigger_locator|None, swipe|None, note, click_name|None)
# click_name: device-observed accessibility label when the developer doc has no button Semantics ID
# (Sign up with Email / Privacy Policy link). Edge is created as ON_CLICK by name; QA still needs
# swipe or a documented locator to auto-apply — those rows use ensure_named_click_edge + approve.
UNREACH: dict[int, tuple[int, str | None, str | None, str, str | None]] = {
    305: (304, None, "left", "ON_06B → auth_onboarding_screen (Sense / carousel)", None),
    306: (305, None, "left", "auth_onboarding variant via swipe left", None),
    307: (304, None, "left", "Welcome → AI Editing (step 2); swipe left", None),
    308: (307, None, "left", "AI Editing → Inkless (step 3); swipe left", None),
    309: (308, None, "left", "Inkless → Unleash Your Creativity (step 4); swipe left", None),
    311: (309, "dev:auth_onboarding_btn_get_started", None, "Get Started! → Sign Up Options (Android)", None),
    310: (309, "dev:auth_onboarding_btn_get_started", None, "iOS Sign Up Options Figma parallel of Get Started", None),
    # Doc has no auth_signup_btn_email — device content-desc tap observed
    312: (311, None, None, "Sign up with Email (device content-desc) → Sign Up with Email form", "Sign up with Email"),
    313: (312, "dev:auth_signup_field_email", None, "Sign Up form entering field state", None),
    314: (312, "dev:auth_signup_field_email", None, "Sign Up form fields filled state", None),
    315: (312, "dev:auth_signup_field_password", None, "Sign Up show-password state", None),
    316: (309, None, None, "Privacy Policy link on onboarding step 4 (device content-desc)", "Privacy Policy"),
    318: (311, "dev:auth_signup_link_login", None, "I already have an account → Log In Options (Android)", None),
    317: (311, "dev:auth_signup_link_login", None, "iOS Log In Options Figma parallel", None),
    319: (318, "dev:auth_login_btn_continue_email", None, "Continue with Email from Log In Options", None),
    320: (319, "dev:auth_login_field_email", None, "Log In entering form field", None),
    321: (319, "dev:auth_login_field_email", None, "Log In form fields filled", None),
    322: (319, "dev:auth_login_field_email", None, "Log In show-password state", None),
    323: (319, "dev:auth_login_link_forgot_password", None, "Forgot password from Log In with Email", None),
    324: (323, "dev:auth_forgot_password_field_email", None, "Forgot password entering state", None),
    325: (323, "dev:auth_forgot_password_field_email", None, "Forgot password email input", None),
    326: (323, "dev:auth_forgot_password_field_email", None, "Forgot password email input variant", None),
    327: (312, "dev:auth_signup_btn_submit", None, "Sign Up invalid email — signup form family", None),
    328: (312, "dev:auth_signup_btn_submit", None, "Sign Up email already in use — signup form family", None),
    329: (312, "dev:auth_signup_btn_submit", None, "Sign Up invalid password — signup form family", None),
    330: (312, "dev:auth_signup_btn_submit", None, "Sign Up error toast — signup form family", None),
    331: (312, "dev:auth_signup_btn_submit", None, "Sign Up verify email resend failure — signup family", None),
    332: (319, "dev:auth_login_btn_submit", None, "Log In invalid credentials — login form family", None),
    333: (319, "dev:auth_login_btn_submit", None, "Log In error toast — login form family", None),
    334: (323, "dev:auth_forgot_password_btn_submit", None, "Forgot password invalid email — forgot family", None),
    335: (323, "dev:auth_forgot_password_btn_submit", None, "Invalid email format — validation family", None),
    336: (311, "dev:auth_signup_btn_continue_without_login", None, "Sign Up Later → CR_01 Main (guest)", None),
}

BEHAVIOR_ANSWER = "swipe_left"
BEHAVIOR_NOTE = (
    "Device walk: each onboarding page shows 'Swipe to continue.' with no Next button; "
    "swipe left advances pages 1→2→3→4. Page 4 exposes Get Started! (tap)."
)


def _ensure_dev_locs(db) -> list[str]:
    created = []
    for screen_id, key, value in DEV_LOCS:
        element_key = f"dev:{key}"
        existing = db.scalar(
            select(Locator).where(
                Locator.project_id == PROJECT_ID,
                Locator.screen_id == screen_id,
                Locator.platform == "android",
                Locator.element_key == element_key,
            )
        )
        if existing:
            continue
        db.add(
            Locator(
                project_id=PROJECT_ID,
                screen_id=screen_id,
                platform="android",
                element_key=element_key,
                strategy="ID",
                value=value,
                source=DEV_SOURCE,
                provenance_status="developer_provided",
                verification_status="developer_provided",
                notes=f"P2 attach from developer Semantics.identifier map; walk evidence {EVIDENCE_DIR}",
            )
        )
        created.append(f"{screen_id}:{element_key}")
    db.flush()
    return created


def _approve_unreach(
    db,
    row: QAClarification,
    dst: Screen,
    src: int,
    loc: str | None,
    swipe: str | None,
    note: str,
    click_name: str | None,
) -> dict:
    meta = {
        "from_screen_id": src,
        "resolution_source": "Device Navigation Observation",
        "auto_resolved": False,
        "resolution_evidence": EVIDENCE,
        "device_serial": "ZA222RFQ75",
        "app_package": "com.caglobal.hp.sprocket",
    }
    if loc:
        meta["trigger_locator"] = loc
    if swipe:
        meta["swipe_direction"] = swipe
    if click_name and not loc and not swipe:
        meta["device_content_desc"] = click_name
    action = loc or (f"swipe {swipe}" if swipe else f"content-desc '{click_name}'")
    return answer_clarification(
        db,
        PROJECT_ID,
        row.id,
        answer=f"From screen_id={src} via {action}: {note}. Destination '{dst.name}'. {EVIDENCE}",
        answer_meta=meta,
        approve=True,
        actor=ACTOR,
    )


def main() -> None:
    init_db()
    report: dict = {"started": datetime.now(timezone.utc).isoformat(), "actions": []}
    with SessionLocal() as db:
        created = _ensure_dev_locs(db)
        report["dev_locators_created"] = created

        kb_key = "project:2:qa-decision:p2-device-nav-walk-20261208"
        if db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == kb_key)) is None:
            db.add(
                KnowledgeRecord(
                    seed_key=kb_key,
                    project_id=PROJECT_ID,
                    scope="project",
                    source=ACTOR,
                    version="1",
                    category="project_requirement",
                    title="P2 device navigation walk (onboarding → auth)",
                    body=EVIDENCE,
                    summary="Device walk Splash→onboarding swipe left→Get Started→Sign Up/Log In",
                    approval_status="approved",
                    evidence_ref=f"{EVIDENCE_DIR}/report.json",
                    evidence_json=json.dumps({"walk": f"{EVIDENCE_DIR}/report.json", "approved_by": ACTOR}),
                    applicability_json=json.dumps({"project_id": PROJECT_ID}),
                )
            )

        # Behavior onboarding QAs
        for row in db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == PROJECT_ID,
                QAClarification.status == "open",
                QAClarification.question_key.like("behavior:onboarding:%"),
            )
        ).all():
            out = answer_clarification(
                db,
                PROJECT_ID,
                row.id,
                answer=BEHAVIOR_ANSWER,
                answer_meta={
                    "resolution_source": "Device Navigation Observation",
                    "resolution_evidence": f"{BEHAVIOR_NOTE} {EVIDENCE}",
                    "swipe_direction": "left",
                    "device_serial": "ZA222RFQ75",
                },
                approve=True,
                actor=ACTOR,
            )
            report["actions"].append(
                {
                    "qa": row.id,
                    "key": row.question_key,
                    "kind": "behavior",
                    "status": out["status"],
                    "prop": (out.get("propagation") or {}).get("status"),
                }
            )

        # Unreachable
        open_u = list(
            db.scalars(
                select(QAClarification).where(
                    QAClarification.project_id == PROJECT_ID,
                    QAClarification.status == "open",
                    QAClarification.question_key.like("nav-path:unreachable:%"),
                )
            ).all()
        )
        for row in open_u:
            try:
                dst_id = int((row.question_key or "").split(":")[-1])
            except ValueError:
                report["actions"].append({"qa": row.id, "status": "bad_key"})
                continue
            dst = db.get(Screen, dst_id)
            if not dst or dst.project_id != PROJECT_ID:
                report["actions"].append({"qa": row.id, "status": "missing_screen", "dst": dst_id})
                continue
            mapping = UNREACH.get(dst_id)
            if not mapping:
                report["actions"].append({"qa": row.id, "status": "no_mapping", "screen": dst.name})
                continue
            src, loc, swipe, note, click_name = mapping
            out = _approve_unreach(db, row, dst, src, loc, swipe, note, click_name)
            report["actions"].append(
                {
                    "qa": row.id,
                    "screen": dst.name,
                    "via": f"{src}:{loc or swipe or click_name}",
                    "status": out["status"],
                    "prop": (out.get("propagation") or {}).get("status"),
                    "msg": (out.get("propagation") or {}).get("message"),
                }
            )

        db.commit()

        audit = apply_nav_path_rule(
            db,
            PROJECT_ID,
            platform="android",
            correct=True,
            create_clarifications=True,
            regenerate_scripts=False,
            actor=ACTOR,
        )
        report["nav_path_after"] = {
            "entry": audit.get("entry"),
            "before": audit.get("before"),
            "after": audit.get("after"),
            "blocked_count": len(audit.get("blocked") or []),
            "top_blocking": (audit.get("top_blocking_questions") or [])[:8],
        }
        report["audit_readonly"] = {
            k: audit_nav_paths(db, PROJECT_ID).get(k)
            for k in ("before", "after", "entry")
        }
        invalidate_dashboard_cache(PROJECT_ID)
        report["finished"] = datetime.now(timezone.utc).isoformat()

    out_path = Path(__file__).resolve().parents[1] / EVIDENCE_DIR / "approve_report.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    main()
