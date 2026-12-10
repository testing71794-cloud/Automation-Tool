"""Soft remove / restore / permanent delete of Figma screens (project-scoped).

Soft removal keeps every row: the screen gets ``removed_at`` and its elements, locators and
touching nav flows get ``screen_removed=True``; the global ORM filter then hides them everywhere.
Re-ingest matches screens by (project, figma_node_id) and skips removed ones.
Permanent delete never deletes approved test cases.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.models import (
    DfdNavigationEdge,
    DfdScreenMapping,
    Element,
    ElementCheck,
    ExecutionResult,
    GeneratedScript,
    Locator,
    LocatorEvidence,
    NavFlow,
    QAClarification,
    Screen,
    TestCase,
)
from app.models.removal_filter import INCLUDE_REMOVED
from app.services.dashboard_cache import invalidate_dashboard_cache

_ALL = {INCLUDE_REMOVED: True}


class ScreenRemovalError(ValueError):
    """Request is invalid for the selected screens (400)."""


@dataclass
class PermanentDeleteBlocked(Exception):
    message: str
    approved_cases: list[str]
    draft_cases: list[str]
    draft_cases_with_results: list[str]


def _screens(db: Session, project_id: int, screen_ids: list[int]) -> list[Screen]:
    ids = sorted({int(s) for s in screen_ids})
    if not ids:
        raise ScreenRemovalError("Select at least one screen")
    rows = list(
        db.scalars(
            select(Screen)
            .where(Screen.project_id == project_id, Screen.id.in_(ids))
            .order_by(Screen.screen_code)
            .execution_options(**_ALL)
        ).all()
    )
    missing = sorted(set(ids) - {r.id for r in rows})
    if missing:
        raise ScreenRemovalError(f"Screen(s) not found in this project: {missing}")
    return rows


def _count(db: Session, stmt) -> int:  # noqa: ANN001
    return int(db.scalar(stmt.execution_options(**_ALL)) or 0)


def _cases(db: Session, project_id: int, ids: list[int]) -> list[TestCase]:
    return list(
        db.scalars(
            select(TestCase)
            .where(TestCase.project_id == project_id, TestCase.screen_id.in_(ids))
            .order_by(TestCase.case_id)
        ).all()
    )


def removal_preview(db: Session, project_id: int, screen_ids: list[int]) -> dict[str, Any]:
    screens = _screens(db, project_id, screen_ids)
    ids = [s.id for s in screens]
    cases = _cases(db, project_id, ids)
    approved = [c.case_id for c in cases if (c.approval_status or "").lower() == "approved"]
    nav_out = _count(
        db, select(func.count()).select_from(NavFlow).where(NavFlow.project_id == project_id, NavFlow.from_screen_id.in_(ids))
    )
    nav_in = _count(
        db,
        select(func.count())
        .select_from(NavFlow)
        .where(
            NavFlow.project_id == project_id,
            NavFlow.to_screen_id.in_(ids),
            or_(NavFlow.from_screen_id.is_(None), NavFlow.from_screen_id.not_in(ids)),
        ),
    )
    return {
        "project_id": project_id,
        "screens": [
            {
                "id": s.id,
                "name": s.name,
                "screen_code": s.screen_code,
                "figma_node_id": s.figma_node_id,
                "removed": s.removed_at is not None,
                "removed_at": s.removed_at.isoformat() if s.removed_at else None,
                "removed_by": s.removed_by,
                "removed_reason": s.removed_reason,
            }
            for s in screens
        ],
        "element_count": _count(
            db, select(func.count()).select_from(Element).where(Element.project_id == project_id, Element.screen_id.in_(ids))
        ),
        "locator_count": _count(
            db, select(func.count()).select_from(Locator).where(Locator.project_id == project_id, Locator.screen_id.in_(ids))
        ),
        "nav_edges_out": nav_out,
        "nav_edges_in": nav_in,
        "test_case_count": len(cases),
        "approved_test_cases": approved,
        "draft_test_cases": [c.case_id for c in cases if c.case_id not in set(approved)],
        "open_qa_clarifications": _count(
            db,
            select(func.count())
            .select_from(QAClarification)
            .where(
                QAClarification.project_id == project_id,
                QAClarification.screen_id.in_(ids),
                QAClarification.status == "open",
            ),
        ),
        "dfd_screen_mappings": _count(
            db,
            select(func.count())
            .select_from(DfdScreenMapping)
            .where(DfdScreenMapping.project_id == project_id, DfdScreenMapping.screen_id.in_(ids)),
        ),
    }


def _set_flags(db: Session, project_id: int, ids: list[int], value: bool | None) -> dict[str, int]:
    out: dict[str, int] = {}
    for model in (Element, Locator):
        res = db.execute(
            update(model)
            .where(model.project_id == project_id, model.screen_id.in_(ids))
            .values(screen_removed=value)
            .execution_options(synchronize_session=False)
        )
        out[model.__tablename__] = int(res.rowcount or 0)
    touching = or_(NavFlow.from_screen_id.in_(ids), NavFlow.to_screen_id.in_(ids))
    if value is None:
        still_removed = select(Screen.id).where(Screen.project_id == project_id, Screen.removed_at.isnot(None))
        touching = touching & or_(NavFlow.from_screen_id.is_(None), NavFlow.from_screen_id.not_in(still_removed)) & or_(
            NavFlow.to_screen_id.is_(None), NavFlow.to_screen_id.not_in(still_removed)
        )
    res = db.execute(
        update(NavFlow)
        .where(NavFlow.project_id == project_id, touching)
        .values(screen_removed=value)
        .execution_options(synchronize_session=False, **_ALL)
    )
    out["nav_flows"] = int(res.rowcount or 0)
    return out


def remove_screens(
    db: Session, project_id: int, screen_ids: list[int], *, user: str | None, reason: str | None
) -> dict[str, Any]:
    screens = [s for s in _screens(db, project_id, screen_ids) if s.removed_at is None]
    ids = [s.id for s in screens]
    affected: dict[str, int] = {}
    if ids:
        now = datetime.now(timezone.utc)
        for s in screens:
            s.removed_at = now
            s.removed_by = user
            s.removed_reason = (reason or "").strip() or None
        db.flush()
        affected = _set_flags(db, project_id, ids, True)
    db.commit()
    invalidate_dashboard_cache(project_id)
    return {"removed": len(ids), "already_removed": len(set(screen_ids)) - len(ids), "screen_ids": ids, "inactivated": affected}


def restore_screens(db: Session, project_id: int, screen_ids: list[int]) -> dict[str, Any]:
    screens = [s for s in _screens(db, project_id, screen_ids) if s.removed_at is not None]
    ids = [s.id for s in screens]
    affected: dict[str, int] = {}
    if ids:
        for s in screens:
            s.removed_at = None
            s.removed_by = None
            s.removed_reason = None
        db.flush()
        affected = _set_flags(db, project_id, ids, None)
    db.commit()
    invalidate_dashboard_cache(project_id)
    return {"restored": len(ids), "not_removed": len(set(screen_ids)) - len(ids), "screen_ids": ids, "reactivated": affected}


def delete_screens_permanently(
    db: Session, project_id: int, screen_ids: list[int], *, include_draft_cases: bool = False
) -> dict[str, Any]:
    screens = _screens(db, project_id, screen_ids)
    active = [s.screen_code for s in screens if s.removed_at is None]
    if active:
        raise ScreenRemovalError(f"Only removed screens can be deleted permanently; remove first: {active}")
    ids = [s.id for s in screens]
    cases = _cases(db, project_id, ids)
    approved = [c.case_id for c in cases if (c.approval_status or "").lower() == "approved"]
    drafts = [c.case_id for c in cases if c.case_id not in set(approved)]
    with_results = (
        sorted(
            set(
                db.scalars(
                    select(ExecutionResult.case_id).where(
                        ExecutionResult.project_id == project_id, ExecutionResult.case_id.in_(drafts)
                    )
                ).all()
            )
        )
        if drafts
        else []
    )
    if approved or (drafts and not include_draft_cases) or with_results:
        def _ids(items: list[str]) -> str:
            return ", ".join(items[:20]) + (f" (+{len(items) - 20} more)" if len(items) > 20 else "")

        if approved:
            msg = f"{len(approved)} approved test case(s) reference these screens and are never deleted: {_ids(approved)}"
        elif with_results:
            msg = f"{len(with_results)} draft test case(s) have execution results and cannot be deleted here: {_ids(with_results)}"
        else:
            msg = f"{len(drafts)} draft test case(s) reference these screens; choose the option to also delete them: {_ids(drafts)}"
        raise PermanentDeleteBlocked(msg, approved, drafts, with_results)

    deleted: dict[str, int] = {}

    def _run(key: str, stmt) -> None:  # noqa: ANN001
        res = db.execute(stmt.execution_options(synchronize_session=False, **_ALL))
        deleted[key] = deleted.get(key, 0) + int(res.rowcount or 0)

    try:
        if drafts:
            for model in (ElementCheck, GeneratedScript):
                _run(model.__tablename__, delete(model).where(model.project_id == project_id, model.case_id.in_(drafts)))
            _run("test_cases", delete(TestCase).where(TestCase.project_id == project_id, TestCase.case_id.in_(drafts)))
        loc_ids = select(Locator.id).where(Locator.project_id == project_id, Locator.screen_id.in_(ids))
        _run("locator_evidence", delete(LocatorEvidence).where(LocatorEvidence.project_id == project_id, LocatorEvidence.locator_id.in_(loc_ids)))
        _run("locators", delete(Locator).where(Locator.project_id == project_id, Locator.screen_id.in_(ids)))
        _run("elements", delete(Element).where(Element.project_id == project_id, Element.screen_id.in_(ids)))
        _run(
            "nav_flows",
            delete(NavFlow).where(
                NavFlow.project_id == project_id, or_(NavFlow.from_screen_id.in_(ids), NavFlow.to_screen_id.in_(ids))
            ),
        )
        _run("dfd_screen_mappings", delete(DfdScreenMapping).where(DfdScreenMapping.project_id == project_id, DfdScreenMapping.screen_id.in_(ids)))
        for col in ("source_screen_id", "target_screen_id"):
            res = db.execute(
                update(DfdNavigationEdge)
                .where(DfdNavigationEdge.project_id == project_id, getattr(DfdNavigationEdge, col).in_(ids))
                .values({col: None})
                .execution_options(synchronize_session=False)
            )
            deleted[f"dfd_navigation_edges_unlinked_{col}"] = int(res.rowcount or 0)
        res = db.execute(
            update(QAClarification)
            .where(QAClarification.project_id == project_id, QAClarification.screen_id.in_(ids))
            .values(screen_id=None)
            .execution_options(synchronize_session=False)
        )
        deleted["qa_clarifications_unlinked"] = int(res.rowcount or 0)
        _run("screens", delete(Screen).where(Screen.project_id == project_id, Screen.id.in_(ids)))
        db.commit()
    except Exception:
        db.rollback()
        raise
    invalidate_dashboard_cache(project_id)
    return {"deleted_screens": len(ids), "screen_ids": ids, "deleted": deleted, "deleted_draft_cases": drafts}
