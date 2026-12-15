"""LEAVLY project-scoped QA resolution from LEAVLY_QA_Resolution_Updated.docx.

Applies source-derived answers for QA-1832–1897, sanitizes Sense evidence contamination,
imports Build 3 stakeholder KB, reconciles checklist coverage, and attempts eligible scripts.
Does not auto-approve navigation or provisional locators. Does not touch other projects.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import DATA_DIR
from app.models import KnowledgeRecord, Locator, Project, QAClarification, Screen, TestCase
from app.services.qa_clarifications import answer_clarification, update_clarification_state
from app.services.source_code_onboarding import (
    LEAVLY_ARCHIVE_SHA256,
    DEFAULT_STAGED_ZIP,
    _upsert_element,
    _upsert_locator,
    resolve_archive_path,
)

ACTOR = "leavly_qa_resolution"
DOCX_EXTRACT = DATA_DIR / "source_imports" / "leavly" / "qa_resolution_extracted.txt"
SENSE_CONTAMINATION_MARKERS = (
    "APP_KNOWLEDGE.md",
    "suite_build/automation_cache",
    "dfd_nav_map.md",
    "REQUIREMENT_CONFLICTS.md",
    "sense.demo",
    "Sprocket",
    "printer",
    "ON_05",
    "Rate App",
    "firmware",
)

# Answers keyed by clarification id (QA-1832 … QA-1897). Text from LEAVLY_QA_Resolution_Updated.docx.
ANSWERS: dict[int, dict[str, Any]] = {
    1832: {
        "kind": "answered",
        "answer": (
            "Review and approve source-derived navigation only after checking actual triggers and "
            "platform differences (Android MainActivity.kt; iOS LEAVLYApp.swift / RootView). "
            "Do not auto-approve; navigation remains a genuine gate."
        ),
    },
    1833: {
        "kind": "answered",
        "answer": (
            "Reconcile provisional registry IDs from qa/locators.json / locators.csv; retain pending "
            "approval and runtime-verification status. Do not mark runtime-verified without device evidence."
        ),
    },
    1834: {
        "kind": "answered",
        "answer": (
            "Import common_action_status_message as source-confirmed: Android testTag / ID strategy, "
            "iOS accessibilityIdentifier; runtime verification and QA approval still pending."
        ),
        "import_status_locator": True,
    },
    1835: {
        "kind": "answered",
        "answer": (
            "Home is the initial tab; Android may restore saved tab state; iOS initializes local data "
            "before Home, with an initialization error surface. Evidence: Entry (MainActivity.kt; LEAVLYApp.swift)."
        ),
    },
    1836: {"kind": "na", "answer": "N/A: no Sense onboarding or Get Started flow."},
    1837: {
        "kind": "na",
        "answer": "N/A: no five-second splash requirement; iOS initialization progress is not a timed splash.",
    },
    1838: {"kind": "na", "answer": "N/A: local sample employee identity, no Sense signup."},
    1839: {
        "kind": "answered",
        "answer": (
            "Dashboard native views define Home, PTO metrics, wallet, quick actions, activity and available "
            "time. No Figma supplied. Evidence: DashboardView.kt / DashboardView.swift."
        ),
    },
    1840: {
        "kind": "answered",
        "answer": "Home is Dashboard; no Sprocket AI or signup prerequisite.",
    },
    1841: {"kind": "na", "answer": "N/A: no printer connectivity."},
    1842: {"kind": "na", "answer": "N/A: no gallery/camera permission prerequisite."},
    1843: {
        "kind": "answered",
        "answer": "Marketplace native views and ExchangeRules define implemented scope.",
    },
    1844: {
        "kind": "answered",
        "answer": (
            "Home Buy time or Market tab; search/filter; Buy now opens review; confirm/cancel; own listing "
            "can be cancelled; Sell time opens sell form."
        ),
    },
    1845: {
        "kind": "answered",
        "answer": (
            "Search/filter listings; anonymous identity hidden from other employees. Purchase moves PTO and "
            "funds, removes listing and creates receipt; cancellation releases reservation."
        ),
    },
    1846: {
        "kind": "answered",
        "answer": (
            "Explicit navigation via Market tab or Home Buy time; do not inherit Sense no_nav_required."
        ),
    },
    1847: {
        "kind": "answered",
        "answer": (
            "Implemented and in scope; source evidence replaces unavailable design input for discovery, "
            "not approval."
        ),
    },
    1848: {
        "kind": "answered",
        "answer": "SellView on Android and Sell sheet on iOS define scope.",
    },
    1849: {
        "kind": "answered",
        "answer": (
            "Home or Market Sell time; enter hours and USD rate, optional anonymity, publish. Success "
            "reserves PTO and records receipt; wallet unchanged. Invalid input does not commit."
        ),
    },
    1850: {
        "kind": "answered",
        "answer": "Explicit navigation: Android Sell screen; iOS Market sheet.",
    },
    1851: {"kind": "na", "answer": "N/A: no camera/gallery prerequisite."},
    1852: {"kind": "na", "answer": "N/A: no printer/firmware/battery dependency."},
    1853: {"kind": "na", "answer": "N/A: no Sense guest or account-delete flow."},
    1854: {
        "kind": "answered",
        "answer": "Purchase review is implemented in Marketplace native views.",
    },
    1855: {
        "kind": "answered",
        "answer": "Market: another employee listing, Buy now opens review.",
    },
    1856: {
        "kind": "answered",
        "answer": (
            "Review hours/rate/total and projected balances; Confirm purchase attempts purchase; Cancel "
            "dismisses without mutation."
        ),
    },
    1857: {
        "kind": "answered",
        "answer": (
            "Simulated PTO exchange, not printer checkout. Success moves PTO and demo funds, removes "
            "listing and records receipt; failure shows error."
        ),
    },
    1858: {
        "kind": "answered",
        "answer": (
            "Current sample employee and another employee listing; sufficient demo funds for success. "
            "No printer or external auth."
        ),
    },
    1859: {
        "kind": "answered",
        "answer": "Wallet native views and ExchangeRules define scope.",
    },
    1860: {
        "kind": "answered",
        "answer": "Payments tab or Home Send. Platform labels differ.",
    },
    1861: {
        "kind": "answered",
        "answer": (
            "Display demo balance; choose money/PTO mode, coworker and amount; review then confirm/cancel. "
            "Success updates balances and receipt; invalid input errors. No add-funds flow."
        ),
    },
    1862: {
        "kind": "answered",
        "answer": "In scope; explicit Home Send or Payments tab path.",
    },
    1863: {
        "kind": "answered",
        "answer": "Local sample identity only; no Sense authentication.",
    },
    1864: {
        "kind": "answered",
        "answer": "Wallet native views implement transfer review.",
    },
    1865: {
        "kind": "answered",
        "answer": "Payments: choose mode, recipient, amount, Review transfer.",
    },
    1866: {
        "kind": "answered",
        "answer": (
            "Confirm attempts transfer and dismisses sheet; Cancel dismisses without mutation. Success "
            "updates balances and receipt; invalid input errors."
        ),
    },
    1867: {
        "kind": "answered",
        "answer": "Demo money/PTO donation, not printer or file transfer.",
    },
    1868: {
        "kind": "answered",
        "answer": "Explicit Payments to Review transfer path.",
    },
    1869: {
        "kind": "answered",
        "answer": "Activity native views show newest-first demo receipts and empty state.",
    },
    1870: {
        "kind": "answered",
        "answer": "Activity tab or Home Activity/See all action.",
    },
    1871: {"kind": "na", "answer": "N/A: no Sense signup."},
    1872: {"kind": "na", "answer": "N/A: no gallery/camera prerequisite."},
    1873: {"kind": "na", "answer": "N/A: no printer/firmware dependency."},
    1874: {
        "kind": "answered",
        "answer": "Settings native views define More.",
    },
    1875: {
        "kind": "answered",
        "answer": "App settings only: sample employee, appearance, demo reset.",
    },
    1876: {
        "kind": "answered",
        "answer": "More tab; Android profile shortcut. No external auth or printer.",
    },
    1877: {
        "kind": "answered",
        "answer": (
            "Select employee changes identity; appearance toggle changes theme; confirmed reset restores "
            "seed data; cancellation leaves data unchanged. Do not assume identical persistence across platforms."
        ),
    },
    1878: {"kind": "na", "answer": "N/A: no Rate App dismissal."},
    1879: {"kind": "na", "answer": "N/A: no gallery/camera permissions."},
    1880: {
        "kind": "answered",
        "answer": (
            "Reconcile SettingsTestIdentifiers and actual native views with registry; no fabricated Figma IDs."
        ),
    },
    1881: {
        "kind": "answered",
        "answer": "Application-level operation alert in native entry points and ExchangeViewModel.",
    },
    1882: {"kind": "na", "answer": "N/A: no printer connection state."},
    1883: {
        "kind": "answered",
        "answer": "Operation success/error feedback, not onboarding/pairing.",
    },
    1884: {
        "kind": "answered",
        "answer": (
            "Android Done/Saved or Check your details with error; iOS LEAVLY alert with message. OK dismisses."
        ),
    },
    1885: {
        "kind": "answered",
        "answer": "Operation feedback only, not general network/account/firmware status.",
    },
    1886: {"kind": "na", "answer": "N/A: no Sprocket AI or firmware."},
    1887: {
        "kind": "answered",
        "answer": (
            "common_action_status_message source-confirmed on both platforms; runtime strategy and approval pending."
        ),
        "import_status_locator": True,
    },
    1888: {"kind": "na", "answer": "N/A: Sense login and ON_05F not implemented."},
    1889: {"kind": "na", "answer": "N/A: unrelated Sign Up evidence."},
    1890: {"kind": "na", "answer": "N/A: no Sense Rate App flow."},
    1891: {"kind": "na", "answer": "N/A: no first-launch signup/login."},
    1892: {"kind": "na", "answer": "N/A: no printer pairing/navigation."},
    1893: {
        "kind": "answered",
        "answer": "Use same native alert evidence as QA-1881; consolidate if scope matches.",
    },
    1894: {
        "kind": "answered",
        "answer": "Operation success/error only; not printer or onboarding.",
    },
    1895: {
        "kind": "answered",
        "answer": "Current sample employee; no guest/signup prerequisite.",
    },
    1896: {"kind": "na", "answer": "N/A: firmware/battery out of scope."},
    1897: {"kind": "na", "answer": "N/A: no gallery/camera permission status surface."},
}

BUILD3_KB_BODY = """# LEAVLY Build 3 — stakeholder QA requirements (Tely)
Source: LEAVLY_QA_Resolution_Updated.docx Knowledge Base addendum | LEAVLY only

## Build and execution scope
Use LEAVLY Android v0.3.0 (Build 3), Debug APK, instead of Build 1. Extract app-debug.apk from the artifact ZIP.
Compilation and unit tests passed, as reported by Tely; device execution and artifact verification remain pending.
Initial QA dry run only, not final release sign-off. Sample data only.
APK artifact (external): https://github.com/telyamorinjau-tech/LEAVLY/actions/runs/49398599427/artifacts/16811378266

## Required coverage
- Install, launch, navigate and switch sample users.
- Verify dashboard, search, filters, listing creation/cancellation and anonymous listings.
- Buy 8h at $15/hr ($120); verify both employees' balances and receipts.
- Send $25 and donate 5h; verify balance updates, confirmation, cancellation and invalid inputs.
- Verify dollar inputs (15.00, not 1500), insufficient funds, overselling and duplicate taps.
- Check persistence, reset, offline operation, light/dark mode, rotation, accessibility and layout.
- Verify all 33 Android automation locator entries in Appium Inspector (runtime pending until device available).
- Retest prior 28 dry-run cases and 15 additional UX cases (43 requested checklist cases; not a cap on coverage).

## Reporting
Record Pass / Fail / Blocked / Not run, device model and OS, build, expected and actual results, defects and screenshots.
Preserve execution logs. Verify APK identity before execution; use isolated sample fixtures. No production data or real payments.

## Traceability
Archive SHA-256: {archive_sha}
Native refs: BUILD_3_CHECKLIST.md, locators.csv, locators.json, test_smoke.py under LEAVLY_Native_Initial/qa/
"""

STAKEHOLDER_COVERAGE_CASES = [
    ("SRC-B3-COV-01", "Install, launch, navigate and switch sample users", "dashboard"),
    ("SRC-B3-COV-02", "Dashboard, search, filters, listing create/cancel, anonymous listings", "marketplace"),
    ("SRC-B3-COV-03", "Buy 8h at $15/hr ($120); verify balances and receipts", "purchase_review"),
    ("SRC-B3-COV-04", "Send $25 and donate 5h; confirm/cancel/invalid inputs", "wallet"),
    ("SRC-B3-COV-05", "Dollar inputs 15.00 not 1500; insufficient funds; overselling; duplicate taps", "sell"),
    ("SRC-B3-COV-06", "Persistence, reset, offline, light/dark, rotation, accessibility, layout", "settings"),
    ("SRC-B3-COV-07", "Verify all 33 Android locator registry entries in Appium Inspector", "dashboard"),
]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _dumps(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, default=str)


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def _cnt(db: Session, model, project_id: int) -> int:
    return len(db.scalars(select(model).where(model.project_id == project_id)).all())


def _sanitize_evidence(row: QAClarification) -> bool:
    ev = _loads(row.evidence_json, {})
    if not isinstance(ev, dict):
        return False
    blob = _dumps(ev)
    contaminated = any(
        m.lower() in blob.lower()
        for m in ("APP_KNOWLEDGE", "dfd_nav_map", "suite_build/automation_cache", "sense.demo", "Sprocket")
    )
    refs = ev.get("evidence_refs") if isinstance(ev.get("evidence_refs"), list) else []
    clean_refs = [
        r
        for r in refs
        if isinstance(r, str)
        and not any(m.lower() in r.lower() for m in SENSE_CONTAMINATION_MARKERS)
    ]
    if not contaminated and clean_refs == refs:
        return False
    screen_code = ev.get("screen_code")
    if screen_code and f"figma_screen_node:src:leavly:{screen_code}" not in clean_refs:
        clean_refs.insert(0, f"figma_screen_node:src:leavly:{screen_code}")
    row.evidence_json = _dumps(
        {
            "screen_code": screen_code,
            "evidence_mode": "source_code_only",
            "archive_sha256": LEAVLY_ARCHIVE_SHA256,
            "evidence_refs": clean_refs,
            "contamination_removed": bool(contaminated),
            "note": "Sense APP_KNOWLEDGE / suite_build refs removed; LEAVLY source ZIP is exclusive evidence.",
            "preserved_keys": {k: ev.get(k) for k in ("identifier", "edges") if k in ev},
        }
    )
    if row.reason and any(m.lower() in (row.reason or "").lower() for m in ("printer", "sense", "sprocket", "dfd")):
        row.reason = (
            "LEAVLY source-only evidence; Sense/printer/DFD contamination removed from evidence envelope."
        )
    return True


def _ensure_status_locator(db: Session, project_id: int) -> dict[str, Any]:
    screen = db.scalar(
        select(Screen).where(Screen.project_id == project_id, Screen.screen_code == "operation_status")
    )
    if screen is None:
        screen = db.scalar(
            select(Screen).where(Screen.project_id == project_id, Screen.figma_node_id == "src:leavly:operation_status")
        )
    if screen is None:
        # Attach to app_entry as global status surface if operation_status screen missing.
        screen = db.scalar(select(Screen).where(Screen.project_id == project_id, Screen.screen_code == "app_entry"))
    if screen is None:
        return {"ok": False, "error": "No LEAVLY screen available for common_action_status_message"}
    key = "common_action_status_message"
    _upsert_element(
        db,
        project_id,
        screen,
        element_key=key,
        name=key,
        el_type="status",
    )
    created = []
    for platform, strategy in (("android", "ID"), ("ios", "ACCESSIBILITY_ID")):
        loc = _upsert_locator(db, project_id, screen, key, platform, strategy, key)
        loc.notes = (
            "Source-confirmed from native code (QA-1834/1887); absent from qa/locators.json; "
            "runtime verification pending."
        )
        created.append({"platform": platform, "locator_id": loc.id, "status": loc.verification_status})
    return {"ok": True, "screen_id": screen.id, "locators": created}


def _import_build3_kb(db: Session, project_id: int) -> KnowledgeRecord:
    seed = "kb:leavly:build3-stakeholder-requirements"
    body = BUILD3_KB_BODY.format(archive_sha=LEAVLY_ARCHIVE_SHA256)
    row = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == seed))
    if row:
        row.body = body
        row.title = "LEAVLY Build 3 stakeholder QA requirements (Tely)"
        row.project_id = project_id
        row.approval_status = "draft"
        row.updated_at = _utcnow()
        return row
    row = KnowledgeRecord(
        project_id=project_id,
        scope="project",
        source="LEAVLY_QA_Resolution_Updated.docx",
        version="1",
        category="project_requirements",
        title="LEAVLY Build 3 stakeholder QA requirements (Tely)",
        body=body,
        approval_status="draft",
        seed_key=seed,
        kb_category="project_requirements",
        evidence_json=_dumps(
            {
                "document": "LEAVLY_QA_Resolution_Updated.docx",
                "archive_sha256": LEAVLY_ARCHIVE_SHA256,
                "build": "Android 0.3.0 Build 3",
            }
        ),
    )
    db.add(row)
    return row


def _import_resolution_docx_kb(db: Session, project_id: int) -> KnowledgeRecord | None:
    if not DOCX_EXTRACT.is_file():
        return None
    seed = "kb:leavly:qa-resolution-docx-1832-1897"
    text = DOCX_EXTRACT.read_text(encoding="utf-8")[:20000]
    row = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == seed))
    if row:
        row.body = text
        row.project_id = project_id
        row.updated_at = _utcnow()
        return row
    row = KnowledgeRecord(
        project_id=project_id,
        scope="project",
        source="LEAVLY_QA_Resolution_Updated.docx",
        version="1",
        category="qa_resolution",
        title="LEAVLY QA resolution candidates QA-1832–1897",
        body=text,
        approval_status="draft",
        seed_key=seed,
        kb_category="project_requirements",
        evidence_json=_dumps({"ids": "QA-1832–1897", "archive_sha256": LEAVLY_ARCHIVE_SHA256}),
    )
    db.add(row)
    return row


def _reconcile_checklist_cases(db: Session, project_id: int) -> dict[str, Any]:
    """Map 15 V2 + 15 UX checklist rows and add missing stakeholder coverage cases."""
    existing = {
        tc.case_id: tc
        for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all()
    }
    v2 = [cid for cid in existing if cid.startswith("SRC-V2-")]
    ux = [cid for cid in existing if cid.startswith("SRC-V3-")]
    mapped = len(v2) + len(ux)
    inserted = []
    screens = {
        (s.screen_code or "").lower(): s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
    }
    for case_id, title, screen_code in STAKEHOLDER_COVERAGE_CASES:
        if case_id in existing:
            continue
        scr = screens.get(screen_code)
        tc = TestCase(
            project_id=project_id,
            case_id=case_id,
            module="LEAVLY Build 3 Stakeholder Coverage",
            scenario=title,
            title=title,
            preconditions="Android Build 3 (0.3.0) Debug APK; demo reset; sample data only.",
            steps=f"1. Execute stakeholder coverage: {title}",
            expected_result="Pass/Fail/Blocked/Not run recorded with device, OS, build, expected vs actual.",
            test_type="Manual",
            priority="high",
            automation_tag="Manual Only",
            automation_readiness="Manual Only",
            source_trace=_dumps(
                {
                    "source": "LEAVLY_QA_Resolution_Updated.docx",
                    "archive_sha256": LEAVLY_ARCHIVE_SHA256,
                    "build": "0.3.0",
                }
            ),
            screen_id=scr.id if scr else None,
            sequence_source="stakeholder_build3",
            sequence_status="extracted",
            approval_status="draft",
            android_status="pending",
            ios_status="pending",
        )
        db.add(tc)
        inserted.append(case_id)
    # Tag existing V2/UX as Build-3-retest scope without inventing missing dry-run IDs.
    for cid in list(v2) + list(ux):
        tc = existing[cid]
        meta = _loads(tc.test_data, {})
        if not isinstance(meta, dict):
            meta = {}
        meta.setdefault("build3_retest", True)
        meta.setdefault("requested_checklist_bucket", "v2_or_ux")
        tc.test_data = _dumps(meta)
    return {
        "mapped_checklist_rows": mapped,
        "stakeholder_coverage_inserted": inserted,
        "requested_total": 43,
        "archive_present": mapped,
        "missing_prior_dry_run_ids": max(0, 28 - len(v2)),
        "note": (
            "Archive supplies 15 BUILD_2 + 15 BUILD_3 UX rows (30). Doc requests 28 prior dry-run + 15 UX = 43; "
            f"{max(0, 28 - len(v2))} prior dry-run IDs are not present as distinct rows in the supplied ZIP."
        ),
    }


def _set_android_build3_note(db: Session, project_id: int) -> None:
    seed = "kb:leavly:android-build3-execution-scope"
    body = (
        "Execution scope for LEAVLY Android is Build 3 (v0.3.0) Debug APK, not Build 1. "
        "Device verification of all 33 Android registry locators remains pending until Appium/device access. "
        f"Archive SHA-256 {LEAVLY_ARCHIVE_SHA256}."
    )
    row = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == seed))
    if row:
        row.body = body
        row.project_id = project_id
        return
    db.add(
        KnowledgeRecord(
            project_id=project_id,
            scope="project",
            source="LEAVLY_QA_Resolution_Updated.docx",
            version="1",
            category="execution_scope",
            title="LEAVLY Android Build 3 execution scope",
            body=body,
            approval_status="draft",
            seed_key=seed,
            kb_category="project_requirements",
        )
    )


def apply_leavly_qa_resolution(
    db: Session,
    project_id: int = 8,
    *,
    dry_run: bool = False,
    generate_scripts: bool = True,
) -> dict[str, Any]:
    project = db.get(Project, project_id)
    if not project or (project.slug or "").lower() != "leavly":
        raise ValueError(f"Project {project_id} is not LEAVLY")
    # Confirm archive still available (traceability).
    resolve_archive_path(DEFAULT_STAGED_ZIP)

    before = {
        "qa": _cnt(db, QAClarification, project_id),
        "test_cases": _cnt(db, TestCase, project_id),
        "locators": _cnt(db, Locator, project_id),
        "kb": _cnt(db, KnowledgeRecord, project_id),
        "scripts": 0,
    }
    from app.models import GeneratedScript

    before["scripts"] = _cnt(db, GeneratedScript, project_id)
    p7_before_qa = _cnt(db, QAClarification, 7)
    p7_before_tc = _cnt(db, TestCase, 7)

    rows = {
        r.id: r
        for r in db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.id.between(1832, 1897),
            )
        ).all()
    }
    if len(rows) != 66:
        raise ValueError(f"Expected 66 LEAVLY clarifications QA-1832–1897, found {len(rows)}")

    sanitized = 0
    answered = 0
    dismissed = 0
    skipped = 0
    locator_import: dict[str, Any] | None = None

    if not dry_run:
        for cid, spec in ANSWERS.items():
            row = rows[cid]
            if _sanitize_evidence(row):
                sanitized += 1
        db.flush()
        for cid, spec in ANSWERS.items():
            row = rows[cid]
            meta = {
                "resolution_source": "Source Code Evidence (LEAVLY ZIP + Resolution DOCX)",
                "auto_approved": False,
                "archive_sha256": LEAVLY_ARCHIVE_SHA256,
                "document": "LEAVLY_QA_Resolution_Updated.docx",
                "qa_id_label": f"QA-{cid}",
            }
            # Idempotent: if already resolved with same answer, skip re-write churn.
            if row.status in {"answered", "approved", "dismissed"} and (row.answer or "").strip() == spec["answer"]:
                skipped += 1
                if spec.get("import_status_locator"):
                    locator_import = _ensure_status_locator(db, project_id)
                continue
            answer_clarification(
                db,
                project_id,
                cid,
                answer=spec["answer"],
                answer_meta=meta,
                approve=False,
                actor=ACTOR,
            )
            answered += 1
            db.refresh(row)
            if spec["kind"] == "na":
                update_clarification_state(db, project_id, cid, action="dismiss", actor=ACTOR)
                dismissed += 1
            if spec.get("import_status_locator"):
                locator_import = _ensure_status_locator(db, project_id)
        _import_build3_kb(db, project_id)
        _import_resolution_docx_kb(db, project_id)
        _set_android_build3_note(db, project_id)
        checklist = _reconcile_checklist_cases(db, project_id)
        db.commit()
    else:
        checklist = {"dry_run": True}

    script_result: dict[str, Any] = {"generated": 0, "by_platform": {}, "note": None}
    if generate_scripts and not dry_run:
        from app.services.script_generator import generate_scripts

        by_plat: dict[str, Any] = {}
        total = 0
        for plat in ("android", "ios"):
            try:
                # exclude_manual=False: LEAVLY drafts may still carry Manual Only tags while
                # platform eligibility already reports Automatable after source locator import.
                rows = generate_scripts(
                    db,
                    project_id=project_id,
                    platform=plat,
                    bulk_all=True,
                    exclude_manual=False,
                )
                by_plat[plat] = {"generated": len(rows), "case_ids": [r.case_id for r in rows]}
                total += len(rows)
            except Exception as exc:  # noqa: BLE001
                by_plat[plat] = {"generated": 0, "error": str(exc)}
        script_result = {
            "generated": total,
            "by_platform": by_plat,
            "note": (
                None
                if total
                else "No Automatable cases yet — provisional locators / unanswered nav gates keep eligibility Manual Only or Pending."
            ),
        }
        db.commit()

    after = {
        "qa": _cnt(db, QAClarification, project_id),
        "test_cases": _cnt(db, TestCase, project_id),
        "locators": _cnt(db, Locator, project_id),
        "kb": _cnt(db, KnowledgeRecord, project_id),
        "scripts": _cnt(db, GeneratedScript, project_id),
    }
    qa_status = {}
    for r in db.scalars(select(QAClarification).where(QAClarification.project_id == project_id)).all():
        qa_status[r.status] = qa_status.get(r.status, 0) + 1

    android_locs = len(
        db.scalars(select(Locator).where(Locator.project_id == project_id, Locator.platform == "android")).all()
    )
    return {
        "project_id": project_id,
        "dry_run": dry_run,
        "before": before,
        "after": after,
        "qa_status": qa_status,
        "answered": answered,
        "dismissed_na": dismissed,
        "skipped_idempotent": skipped,
        "evidence_sanitized": sanitized,
        "locator_import": locator_import,
        "checklist": checklist,
        "scripts": script_result,
        "android_locator_rows": android_locs,
        "android_locator_runtime_verification": {
            "required": 33,
            "status": "not_run",
            "reason": "No authorized live Appium/device session; report honestly per DOCX.",
        },
        "project7_unchanged": {
            "qa_before": p7_before_qa,
            "qa_after": _cnt(db, QAClarification, 7),
            "tc_before": p7_before_tc,
            "tc_after": _cnt(db, TestCase, 7),
        },
        "contamination_root_cause": (
            "Scenario-evidence QA rows for LEAVLY attached global Sense seed KB "
            "(data/artifacts/APP_KNOWLEDGE.md, suite_build/automation_cache/dfd_nav_map.md) into evidence_refs. "
            "Current requirement_scenario_resolver._evidence_sources already skips project_id=NULL KB for new work; "
            "this pass sanitized existing LEAVLY rows. Shared knowledge.py/_seed_sources left untouched (Sense-owned)."
        ),
        "deferred_shared_edits": [
            "docs/DEV_LOCK.json held by Codex P7 QA audit — not acquired/released",
            "knowledge.py / requirement_scenario_resolver.py under concurrent P7 edits — not modified",
        ],
    }


def main() -> None:
    import argparse

    from app.database import SessionLocal

    parser = argparse.ArgumentParser()
    parser.add_argument("--project-id", type=int, default=8)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--skip-scripts", action="store_true")
    args = parser.parse_args()
    with SessionLocal() as db:
        out = apply_leavly_qa_resolution(
            db,
            args.project_id,
            dry_run=args.dry_run,
            generate_scripts=not args.skip_scripts,
        )
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()
