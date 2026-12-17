from __future__ import annotations

from datetime import datetime, timedelta

from app.services.script_readiness import _runtime_verified


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _Session:
    def __init__(self):
        self.info = {}
        self.execute_calls = 0

    def execute(self, _query):
        self.execute_calls += 1
        now = datetime(2026, 12, 15, 12, 0, 0)
        rows = [("CASE-1", now, 2), ("CASE-2", None, 1)] if self.execute_calls == 1 else []
        return _Rows(rows)


def test_runtime_pass_evidence_is_batched_per_project_platform() -> None:
    db = _Session()
    generated_at = datetime(2026, 12, 15, 11, 0, 0)
    assert _runtime_verified(db, 7, "CASE-1", "android", generated_at)
    assert not _runtime_verified(db, 7, "CASE-1", "android", datetime(2026, 12, 15, 13, 0, 0))
    assert not _runtime_verified(db, 7, "CASE-2", "android", generated_at)
    assert _runtime_verified(db, 7, "CASE-2", "android", None)
    assert not _runtime_verified(db, 7, "CASE-1", "ios", generated_at)
    assert db.execute_calls == 2
