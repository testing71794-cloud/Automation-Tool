"""Centralized eligibility for creating QA clarifications (portal-wide).

QA clarifies product requirements — not internal mapping defects or platform N/A.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import QAClarification, TestCase
from app.services.portal_platform import evaluate_case_platform_applicability
from app.services.test_case_canonical import resolve_screen_id_for_case


def clarification_eligible_for_gap(
    db: Session,
    ctx: dict[str, Any],
    gap: dict[str, Any],
    case: TestCase | None,
    *,
    platform: str,
) -> tuple[bool, str]:
    plat = (platform or ctx.get("platform") or "android").strip().lower()
    screens = ctx.get("screens") or {}
    if case is not None and gap.get("gap") == "target_screen":
        resolved = resolve_screen_id_for_case(db, ctx["project_id"], case)
        if resolved is not None:
            return False, "canonical_screen_resolved"
    if case is not None:
        screen = screens.get(case.screen_id) if case.screen_id in screens else None
        if screen is None and case.screen_id is not None:
            screen = screens.get(int(case.screen_id))
        if screen is None:
            resolved = resolve_screen_id_for_case(db, ctx["project_id"], case)
            screen = screens.get(resolved) if resolved is not None else None
        app = evaluate_case_platform_applicability(case, screen, platform=plat)
        if app["status"] == "not_applicable":
            return False, "platform_not_applicable"
    key = str(gap.get("key") or "")
    if key.startswith("locator:missing"):
        return False, "ordinary_missing_locator"
    if gap.get("gap") == "unreachable_target":
        entry = (ctx.get("entry") or {}).get("screen_id")
        target = gap.get("key", "").rsplit(":", 1)[-1]
        if entry is not None and str(target).isdigit():
            tid = int(target)
            reach = set(gap.get("reachable_screen_ids") or [])
            if tid in reach:
                return False, "target_now_reachable"
            from app.services.navigation_completeness import (
                EVIDENCE_MODE_HYBRID,
                EVIDENCE_MODE_SOURCE,
                is_chrome_screen,
            )

            mode = ctx.get("evidence_mode") or ""
            target_sc = screens.get(tid)
            if mode in {EVIDENCE_MODE_SOURCE, EVIDENCE_MODE_HYBRID} and is_chrome_screen(target_sc):
                return False, "source_chrome_present_after_launch"
            if tid not in reach and case is not None:
                screen = screens.get(case.screen_id)
                app = evaluate_case_platform_applicability(case, screen, platform=plat)
                if app["status"] == "not_applicable":
                    return False, "unreachable_due_to_platform_scope"
    return True, "eligible"


def reconcile_internal_mapping_clarifications(db: Session, project_id: int) -> int:
    """Dismiss open internal mapping questions when canonical/source data now resolves them."""
    from app.services.navigation_completeness import (
        EVIDENCE_MODE_DESIGN,
        EVIDENCE_MODE_HYBRID,
        EVIDENCE_MODE_SOURCE,
        LAUNCH_SCREEN_QUESTION_KEY,
        UNREACHABLE_QUESTION_PREFIX,
        build_nav_path_context,
        detect_project_evidence_mode,
        is_chrome_screen,
        resolve_launch_path,
    )
    from app.services.test_case_canonical import resolve_screen_id_for_case

    dismissed = 0
    mode = detect_project_evidence_mode(db, project_id)
    ctx = build_nav_path_context(db, project_id)
    entry = ctx.get("entry") or {}
    rows = list(
        db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.status.in_(("open", "answered")),
            )
        ).all()
    )
    for q in rows:
        key = q.question_key or ""
        if key == LAUNCH_SCREEN_QUESTION_KEY:
            if q.status == "approved":
                continue
            if entry.get("screen_id") is not None and entry.get("source") != "unresolved":
                sid = int(entry["screen_id"])
                sc = ctx["screens"].get(sid)
                q.status = "dismissed"
                q.answer = (
                    q.answer
                    or (
                        f"(Auto-reconciled: launch screen resolved from {entry.get('source')} → "
                        f"{(sc.name if sc else sid)}.)"
                    )
                )
                dismissed += 1
            continue
        if key.startswith(UNREACHABLE_QUESTION_PREFIX):
            if q.status == "approved":
                continue
            # Source/hybrid chrome screens become reachable after launch without a dedicated edge.
            try:
                target_sid = int(key.rsplit(":", 1)[-1])
            except ValueError:
                continue
            sc = ctx["screens"].get(target_sid)
            path = resolve_launch_path(ctx, target_sid) if entry.get("screen_id") is not None else None
            if path is not None or (
                mode in {EVIDENCE_MODE_SOURCE, EVIDENCE_MODE_HYBRID} and is_chrome_screen(sc)
            ):
                q.status = "dismissed"
                q.answer = q.answer or (
                    "(Auto-reconciled: target screen is reachable from source-derived launch / chrome presence.)"
                )
                dismissed += 1
            continue
        if not key.startswith("nav-path:target-screen:"):
            continue
        case_id = key.split(":")[-1]
        tc = db.scalar(select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == case_id))
        if tc and resolve_screen_id_for_case(db, project_id, tc) is not None:
            q.status = "dismissed"
            src_label = (
                "approved design/Figma data"
                if mode == EVIDENCE_MODE_DESIGN
                else "canonical/source screen mapping"
            )
            q.answer = q.answer or f"(Auto-reconciled: screen mapping resolved from {src_label}.)"
            dismissed += 1
    if dismissed:
        db.flush()
    return dismissed


def reconcile_orphan_case_clarifications(db: Session, project_id: int) -> int:
    """Dismiss nav-path questions for missing or superseded test cases (e.g. removed AI drafts)."""
    dismissed = 0
    rows = list(
        db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.status.in_(("open", "answered")),
            )
        ).all()
    )
    for q in rows:
        if q.status == "approved":
            continue
        key = q.question_key or ""
        if not key.startswith("nav-path:target-screen:"):
            continue
        case_id = key.split(":")[-1]
        tc = db.scalar(select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == case_id))
        if tc is None:
            q.status = "dismissed"
            q.answer = q.answer or (
                f"(Auto-reconciled: test case {case_id} no longer exists — orphaned clarification.)"
            )
            dismissed += 1
    if dismissed:
        db.flush()
    return dismissed


def reconcile_ordinary_locator_clarifications(db: Session, project_id: int) -> int:
    """Dismiss open locator-coverage questions that are informational under UI-LOC-001."""
    dismissed = 0
    rows = list(
        db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.status.in_(("open", "answered")),
            )
        ).all()
    )
    for q in rows:
        if q.status == "approved":
            continue
        key = q.question_key or ""
        if not key.startswith("locator:missing"):
            continue
        q.status = "dismissed"
        q.answer = q.answer or (
            "(Auto-reconciled: ordinary missing UI locators are informational under UI-LOC-001 — not QA blockers.)"
        )
        dismissed += 1
    if dismissed:
        db.flush()
    return dismissed