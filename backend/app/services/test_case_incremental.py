"""Incremental test-case generation: source fingerprints and preview counts.

Deterministic only — no AI. Preserves historical rows; active-case indexes drive dedupe.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import AppConfig, DfdVersion, Element, FigmaVersion, Screen, TestCase
from app.services.universal_tc_rules import is_active_case

_GEN_FP_PREFIX = "test_case_generation_source_fp:"


def generation_source_fingerprint_key(project_id: int) -> str:
    return f"{_GEN_FP_PREFIX}{int(project_id)}"


def compute_generation_source_fingerprint(db: Session, project_id: int) -> str:
    """Hash approved design inputs + inventory shape (screens/elements/nav), not stale case rows."""
    pid = int(project_id)
    figma = db.scalar(
        select(FigmaVersion)
        .where(FigmaVersion.project_id == pid)
        .order_by(FigmaVersion.id.desc())
        .limit(1)
    )
    dfd = db.scalar(
        select(DfdVersion)
        .where(DfdVersion.project_id == pid, DfdVersion.approval_status == "approved")
        .order_by(DfdVersion.version_no.desc())
        .limit(1)
    )
    screen_count = (
        db.scalar(
            select(func.count())
            .select_from(Screen)
            .where(Screen.project_id == pid, Screen.removed_at.is_(None))
        )
        or 0
    )
    element_count = (
        db.scalar(select(func.count()).select_from(Element).where(Element.project_id == pid)) or 0
    )
    from app.models import NavFlow

    nav_count = (
        db.scalar(select(func.count()).select_from(NavFlow).where(NavFlow.project_id == pid)) or 0
    )
    payload = {
        "figma_file_key": getattr(figma, "file_key", None),
        "figma_version_id": getattr(figma, "version_id", None),
        "figma_source_hash": getattr(figma, "source_hash", None),
        "dfd_version_no": getattr(dfd, "version_no", None) if dfd else None,
        "dfd_file_sha256": getattr(dfd, "sha256", None) if dfd else None,
        "screen_count": int(screen_count),
        "element_count": int(element_count),
        "nav_flow_count": int(nav_count),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def get_stored_generation_source_fingerprint(db: Session, project_id: int) -> str | None:
    pid = int(project_id)
    key = generation_source_fingerprint_key(pid)
    row = db.scalar(select(AppConfig).where(AppConfig.project_id == pid, AppConfig.key == key))
    if not row or not (row.value or "").strip():
        return None
    return row.value.strip()


def store_generation_source_fingerprint(db: Session, project_id: int, fingerprint: str) -> None:
    pid = int(project_id)
    key = generation_source_fingerprint_key(pid)
    row = db.scalar(select(AppConfig).where(AppConfig.project_id == pid, AppConfig.key == key))
    if row:
        row.value = fingerprint
    else:
        db.add(AppConfig(project_id=pid, key=key, value=fingerprint))
    db.flush()


def clear_generation_source_fingerprint(db: Session, project_id: int) -> None:
    pid = int(project_id)
    key = generation_source_fingerprint_key(pid)
    row = db.scalar(select(AppConfig).where(AppConfig.project_id == pid, AppConfig.key == key))
    if row:
        db.delete(row)
        db.flush()


def _case_counts(db: Session, project_id: int) -> dict[str, int]:
    rows = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    active = [r for r in rows if is_active_case(r)]
    historical = len(rows) - len(active)
    removed_screen_ids = {
        s.id
        for s in db.scalars(
            select(Screen).where(Screen.project_id == project_id, Screen.removed_at.isnot(None))
        ).all()
    }
    obsolete = sum(1 for r in active if r.screen_id is not None and int(r.screen_id) in removed_screen_ids)
    return {
        "existing_total": len(rows),
        "existing_active": len(active),
        "existing_historical": historical,
        "obsolete_for_review": obsolete,
    }


def build_generation_preview(
    db: Session,
    project_id: int,
    built: dict[str, Any],
) -> dict[str, Any]:
    """Attach honest preview breakdown to a generate_candidates / generate_test_cases payload."""
    counts = _case_counts(db, project_id)
    fp_now = compute_generation_source_fingerprint(db, project_id)
    fp_stored = get_stored_generation_source_fingerprint(db, project_id)
    skipped_dup = int(built.get("skipped_duplicate_inventory") or 0)
    skipped_gap = int(built.get("skipped_gaps_already_covered") or 0)
    cov = built.get("coverage_report") or {}
    blocked = cov.get("blocked") if isinstance(cov, dict) else []
    clarification = cov.get("clarification_required") if isinstance(cov, dict) else []
    new_n = int(built.get("candidate_count") or 0)
    skipped_loc = int(built.get("skipped_locator_excluded_ui") or 0)
    duplicates_excluded = (
        skipped_dup
        + int(built.get("skipped_existing_title") or 0)
        + skipped_gap
    )
    unchanged_active = max(0, counts["existing_active"] - counts["obsolete_for_review"])
    preview = {
        **counts,
        "unchanged_active_cases": unchanged_active,
        "new_cases_to_generate": new_n,
        "existing_cases_requiring_review": counts["obsolete_for_review"],
        "duplicate_candidates_excluded": duplicates_excluded,
        "locator_excluded_ui_screens": skipped_loc,
        "blocked_by_requirements_or_qa": len(blocked or []) + len(clarification or []),
        "source_fingerprint_current": fp_now,
        "source_fingerprint_stored": fp_stored,
        "source_unchanged_since_last_insert": bool(fp_stored and fp_stored == fp_now),
    }
    return preview