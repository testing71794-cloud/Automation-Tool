"""Automatic SQLite backup policy (opt-in only)."""
from __future__ import annotations

import os

from app.services.db_backup_policy import automatic_sqlite_backup_enabled


def test_automatic_sqlite_backup_disabled_by_default(monkeypatch):
    monkeypatch.delenv("PORTAL_AUTOMATIC_SQLITE_BACKUP", raising=False)
    assert automatic_sqlite_backup_enabled() is False


def test_automatic_sqlite_backup_enabled_when_env_set(monkeypatch):
    monkeypatch.setenv("PORTAL_AUTOMATIC_SQLITE_BACKUP", "1")
    assert automatic_sqlite_backup_enabled() is True