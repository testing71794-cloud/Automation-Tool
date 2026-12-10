"""Global ORM filter hiding soft-removed screens and their inactive elements/locators/nav flows.

Every ORM SELECT excludes ``screens.removed_at IS NOT NULL`` and rows flagged ``screen_removed``
unless the statement opts in with ``.execution_options(include_removed_screens=True)``.
Raw ``text()`` SQL is not filtered.
"""
from __future__ import annotations

from sqlalchemy import event
from sqlalchemy.orm import ORMExecuteState, Session, with_loader_criteria

from app.models.entities import Element, Locator, NavFlow, Screen

INCLUDE_REMOVED = "include_removed_screens"


@event.listens_for(Session, "do_orm_execute")
def _hide_removed_screens(state: ORMExecuteState) -> None:
    if not state.is_select or state.is_column_load or state.execution_options.get(INCLUDE_REMOVED):
        return
    state.statement = state.statement.options(
        with_loader_criteria(Screen, lambda cls: cls.removed_at.is_(None), include_aliases=True),
        with_loader_criteria(Element, lambda cls: cls.screen_removed.isnot(True), include_aliases=True),
        with_loader_criteria(Locator, lambda cls: cls.screen_removed.isnot(True), include_aliases=True),
        with_loader_criteria(NavFlow, lambda cls: cls.screen_removed.isnot(True), include_aliases=True),
    )
