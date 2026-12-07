"""Cooperative cancellation for synchronous AI actions (client token → threading.Event, project-scoped)."""
from __future__ import annotations

import contextvars
import threading
from contextlib import contextmanager
from typing import Iterator

_current: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar("ai_cancel_event", default=None)
_registry: dict[str, tuple[int, threading.Event]] = {}
_lock = threading.Lock()


@contextmanager
def register(token: str | None, project_id: int) -> Iterator[threading.Event | None]:
    if not token:
        yield None
        return
    event = threading.Event()
    with _lock:
        _registry[token] = (project_id, event)
    reset = _current.set(event)
    try:
        yield event
    finally:
        _current.reset(reset)
        with _lock:
            _registry.pop(token, None)


def cancel(token: str, project_id: int) -> bool:
    with _lock:
        entry = _registry.get(token)
    if entry is None or entry[0] != project_id:
        return False
    entry[1].set()
    return True


def current_event() -> threading.Event | None:
    return _current.get()


def is_cancelled() -> bool:
    event = _current.get()
    return bool(event and event.is_set())
