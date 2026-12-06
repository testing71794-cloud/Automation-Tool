"""In-process versioned cache for GET /api/dashboard (§24). No AI; SQLite aggregates only."""

from __future__ import annotations

import time
from threading import Lock

from sqlalchemy.orm import Session

from app.models import Project
from app.schemas import DashboardStats
from app.services.dashboard import build_dashboard

TTL_S = 30.0

_lock = Lock()
_project_versions: dict[int, int] = {}
_entries: dict[tuple[int, str], tuple[float, int, DashboardStats]] = {}
_hits = 0
_misses = 0
_builds = 0


def _project_version(project_id: int) -> int:
    return _project_versions.get(project_id, 0)


def invalidate_dashboard_cache(project_id: int | None = None) -> None:
    """Bump cache version so stale entries are ignored (call after dashboard-affecting writes)."""
    with _lock:
        if project_id is None:
            for pid in list(_project_versions):
                _project_versions[pid] = _project_versions.get(pid, 0) + 1
            return
        _project_versions[project_id] = _project_versions.get(project_id, 0) + 1


def reset_dashboard_cache_for_tests() -> None:
    """Clear cache state between isolated tests."""
    global _hits, _misses, _builds
    with _lock:
        _project_versions.clear()
        _entries.clear()
        _hits = 0
        _misses = 0
        _builds = 0


def dashboard_cache_stats() -> dict[str, int]:
    with _lock:
        return {"hits": _hits, "misses": _misses, "builds": _builds}


def get_dashboard_stats(db: Session, project: Project, platform: str = "android") -> DashboardStats:
    """Return cached dashboard summary when version + TTL are valid; otherwise rebuild."""
    global _hits, _misses, _builds
    plat = (platform or "android").strip().lower()
    key = (project.id, plat)
    now = time.monotonic()
    with _lock:
        entry = _entries.get(key)
        ver = _project_version(project.id)
        if entry is not None:
            stored_at, stored_ver, stats = entry
            if stored_ver == ver and (now - stored_at) < TTL_S:
                _hits += 1
                return stats
        _misses += 1

    stats = build_dashboard(db, project, platform=plat)
    with _lock:
        _builds += 1
        _entries[key] = (now, _project_version(project.id), stats)
    return stats