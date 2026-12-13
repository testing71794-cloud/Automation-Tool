"""SQLite backup policy — automatic full DB copies are opt-in only."""
from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)

_TRUTHY = frozenset({"1", "true", "yes", "on"})


def automatic_sqlite_backup_enabled() -> bool:
    """Default False. Set PORTAL_AUTOMATIC_SQLITE_BACKUP=1 to restore migration/hard-delete backups."""
    raw = os.environ.get("PORTAL_AUTOMATIC_SQLITE_BACKUP", "").strip().lower()
    return raw in _TRUTHY


def log_skipped_backup(tag: str, reason: str = "automatic backups disabled") -> None:
    log.info("SQLite backup skipped (%s): %s", tag, reason)