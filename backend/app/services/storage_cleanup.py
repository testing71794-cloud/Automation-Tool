"""Authorized storage reclamation — dependency-aware, project-scoped."""
from __future__ import annotations

import logging
import re
import shutil
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.config import DATA_DIR, settings
from app.models import Element, Locator, LocatorEvidence, NavFlow, Project, Screen, TestCase

log = logging.getLogger(__name__)

def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for f in path.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return total


def measure_data_storage() -> dict[str, Any]:
    """Byte sizes for ``data/`` top-level folders (no repo scan)."""
    out: dict[str, int] = {"data_total": _dir_size_bytes(DATA_DIR)}
    if DATA_DIR.is_dir():
        for child in DATA_DIR.iterdir():
            if child.is_dir():
                out[child.name] = _dir_size_bytes(child)
            elif child.is_file():
                out[f"file:{child.name}"] = child.stat().st_size
    return out


def _delete_tree_contents(path: Path) -> tuple[int, int]:
    """Delete all children under path; return (files_deleted, bytes_freed)."""
    if not path.exists():
        return 0, 0
    files = sum(1 for _ in path.rglob("*") if _.is_file())
    bytes_before = _dir_size_bytes(path)
    for child in list(path.iterdir()):
        if child.is_dir():
            shutil.rmtree(child, ignore_errors=True)
        else:
            try:
                child.unlink()
            except OSError:
                pass
    bytes_after = _dir_size_bytes(path)
    return files, max(0, bytes_before - bytes_after)


def purge_backup_artifacts() -> dict[str, int]:
    """Remove all historical backups (DB copies and nested script trees)."""
    backups = settings.backups_dir
    backups.mkdir(parents=True, exist_ok=True)
    files, freed = _delete_tree_contents(backups)
    return {"backup_files_deleted": files, "bytes_freed": freed}


def purge_non_project_figma_dirs(keep_slug: str) -> dict[str, int]:
    figma_root = DATA_DIR / "figma"
    if not figma_root.is_dir():
        return {"figma_dirs_removed": 0, "bytes_freed": 0}
    removed = 0
    freed = 0
    for child in list(figma_root.iterdir()):
        if not child.is_dir() or child.name == keep_slug:
            continue
        freed += _dir_size_bytes(child)
        shutil.rmtree(child, ignore_errors=True)
        removed += 1
    return {"figma_dirs_removed": removed, "bytes_freed": freed}


def dedupe_figma_project_cache(slug: str, db: Session, project_id: int) -> dict[str, int]:
    """Keep selected/canonical raw files per node; drop superseded hash variants."""
    cache_dir = DATA_DIR / "figma" / slug
    if not cache_dir.is_dir():
        return {"figma_files_deleted": 0, "bytes_freed": 0}

    active_keys = {
        str(r[0])
        for r in db.execute(
            text(
                "SELECT DISTINCT fv.file_key FROM figma_versions fv "
                "JOIN screens s ON s.figma_version_id = fv.id "
                "WHERE s.project_id = :pid AND s.removed_at IS NULL"
            ),
            {"pid": project_id},
        ).all()
        if r[0]
    }

    keep_names: set[str] = set()
    fv_rows = db.execute(
        text("SELECT source_hash FROM figma_versions WHERE project_id = :pid ORDER BY id DESC"),
        {"pid": project_id},
    ).all()
    for (sh,) in fv_rows:
        if sh:
            keep_names.add(str(sh))

    groups: dict[str, list[Path]] = defaultdict(list)
    for f in cache_dir.iterdir():
        if not f.is_file():
            continue
        name = f.name
        if name.endswith(".selected.json"):
            keep_names.add(name)
            base = name[: -len(".selected.json")]
            groups[base].append(f)
            continue
        m = re.match(r"^(figma_(?:raw|api)_[^.]+(?:\.[^.]+)*)", name)
        if m:
            groups[m.group(1)].append(f)

    deleted = 0
    freed = 0
    for f in list(cache_dir.iterdir()):
        if not f.is_file():
            continue
        if f.name.startswith("figma_") and active_keys and not any(k in f.name for k in active_keys):
            try:
                freed += f.stat().st_size
                f.unlink()
                deleted += 1
            except OSError:
                pass

    for base, paths in groups.items():
        selected = [p for p in paths if p.name.endswith(".selected.json")]
        if selected:
            keep = max(selected, key=lambda p: p.stat().st_mtime)
        else:
            keep = max(paths, key=lambda p: p.stat().st_mtime)
        for p in paths:
            if p == keep:
                continue
            if any(h in p.name for h in keep_names if len(str(h)) > 8):
                continue
            try:
                freed += p.stat().st_size
                p.unlink()
                deleted += 1
            except OSError:
                pass

    for f in list(cache_dir.iterdir()):
        if not f.is_file() or f.suffix != ".json":
            continue
        if f.name in keep_names or f.name.endswith(".selected.json"):
            continue
        stem = f.stem
        if any((cache_dir / f"{stem}.selected.json").exists() for _ in [0]):
            try:
                freed += f.stat().st_size
                f.unlink()
                deleted += 1
            except OSError:
                pass
    return {"figma_files_deleted": deleted, "bytes_freed": freed}


def purge_ephemeral_data_dirs() -> dict[str, int]:
    """suite_build / pytest workspaces under data — not project authoritative state."""
    total_files = 0
    total_freed = 0
    for name in ("suite_build",):
        p = DATA_DIR / name
        if p.is_dir():
            n, b = _delete_tree_contents(p)
            total_files += n
            total_freed += b
            p.mkdir(parents=True, exist_ok=True)
    return {"ephemeral_files_deleted": total_files, "bytes_freed": total_freed}


def _orphan_project_ids(db: Session, keep_project_id: int) -> list[int]:
    ids = [r[0] for r in db.execute(text("SELECT id FROM projects")).all()]
    return [i for i in ids if i != keep_project_id]


def purge_orphan_project_rows(db: Session, keep_project_id: int) -> dict[str, int]:
    """Hard-delete DB rows for projects other than ``keep_project_id``."""
    from app.services.projects import _project_scoped_tables_reverse_fk

    deleted: dict[str, int] = {}
    orphan_ids = _orphan_project_ids(db, keep_project_id)
    if not orphan_ids:
        return deleted
    tables = _project_scoped_tables_reverse_fk(db)
    for pid in orphan_ids:
        for table in tables:
            res = db.execute(text(f'DELETE FROM "{table}" WHERE project_id = :pid'), {"pid": pid})
            cnt = int(res.rowcount or 0)
            if cnt:
                deleted[table] = deleted.get(table, 0) + cnt
        res = db.execute(text('DELETE FROM "projects" WHERE id = :pid'), {"pid": pid})
        deleted["projects"] = deleted.get("projects", 0) + int(res.rowcount or 0)
    return deleted


def purge_soft_removed_screens(db: Session, project_id: int) -> dict[str, Any]:
    """Remove screens with ``removed_at`` set when no active test case references them."""
    removed_ids = {
        int(r[0])
        for r in db.execute(
            text(
                "SELECT id FROM screens WHERE project_id = :pid AND removed_at IS NOT NULL"
            ),
            {"pid": project_id},
        ).all()
    }
    if not removed_ids:
        return {"screens_removed": 0, "blocked_by_test_cases": [], "detail": {}}

    blocked_cases = list(
        db.scalars(
            select(TestCase).where(
                TestCase.project_id == project_id,
                TestCase.screen_id.in_(removed_ids),
            )
        ).all()
    )
    blocked_ids = {tc.screen_id for tc in blocked_cases if tc.screen_id}
    purge_ids = removed_ids - blocked_ids
    if not purge_ids:
        return {
            "screens_removed": 0,
            "blocked_by_test_cases": [tc.case_id for tc in blocked_cases],
            "detail": {},
        }

    detail: dict[str, int] = {}

    loc_ids = list(db.scalars(select(Locator.id).where(Locator.screen_id.in_(purge_ids))).all())
    if loc_ids:
        res = db.execute(delete(LocatorEvidence).where(LocatorEvidence.locator_id.in_(loc_ids)))
        detail["locator_evidence"] = int(res.rowcount or 0)
        res = db.execute(delete(Locator).where(Locator.id.in_(loc_ids)))
        detail["locators"] = int(res.rowcount or 0)

    res = db.execute(delete(Element).where(Element.screen_id.in_(purge_ids)))
    detail["elements"] = int(res.rowcount or 0)

    res = db.execute(
        delete(NavFlow).where(
            NavFlow.project_id == project_id,
            (NavFlow.from_screen_id.in_(purge_ids)) | (NavFlow.to_screen_id.in_(purge_ids)),
        )
    )
    detail["nav_flows"] = int(res.rowcount or 0)

    ids_csv = ",".join(str(i) for i in purge_ids)
    for table, col in (
        ("dfd_navigation_edges", "source_screen_id"),
        ("dfd_navigation_edges", "target_screen_id"),
        ("dfd_screen_mappings", "screen_id"),
    ):
        try:
            res = db.execute(
                text(f'DELETE FROM "{table}" WHERE project_id = :pid AND {col} IN ({ids_csv})'),
                {"pid": project_id},
            )
            detail[table] = detail.get(table, 0) + int(res.rowcount or 0)
        except Exception as exc:
            log.warning("Skip %s purge: %s", table, exc)

    res = db.execute(
        text(f"DELETE FROM screens WHERE id IN ({ids_csv})"),
    )
    detail["screens"] = int(res.rowcount or 0)

    return {
        "screens_removed": detail.get("screens", 0),
        "blocked_by_test_cases": [tc.case_id for tc in blocked_cases],
        "detail": detail,
        "purge_screen_ids_count": len(purge_ids),
    }


def sqlite_integrity_and_vacuum(db_file: Path) -> dict[str, Any]:
    conn = sqlite3.connect(str(db_file))
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        fk_offenders = conn.execute("PRAGMA foreign_key_check").fetchall()
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("VACUUM")
        page_count = conn.execute("PRAGMA page_count").fetchone()[0]
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        return {
            "integrity_check": integrity,
            "foreign_key_violations": len(fk_offenders),
            "db_bytes_after_vacuum": page_count * page_size,
        }
    finally:
        conn.close()


def run_authorized_project_cleanup(
    db: Session,
    project_id: int,
    *,
    slug: str | None = None,
) -> dict[str, Any]:
    """Full authorized cleanup for one active project (files + DB + vacuum). No new backups."""
    project = db.get(Project, project_id)
    if not project:
        raise ValueError(f"project {project_id} not found")
    slug = slug or project.slug or f"project-{project_id}"

    before = measure_data_storage()
    file_stats: dict[str, Any] = {}
    file_stats.update(purge_backup_artifacts())
    file_stats.update(purge_non_project_figma_dirs(slug))
    file_stats.update(purge_ephemeral_data_dirs())

    db_stats: dict[str, Any] = {}
    db_stats["orphan_rows"] = purge_orphan_project_rows(db, project_id)
    db_stats["soft_removed_screens"] = purge_soft_removed_screens(db, project_id)
    db.commit()

    db_stats["figma_cache"] = dedupe_figma_project_cache(slug, db, project_id)

    db_path = Path(settings.database_url.replace("sqlite:///", ""))
    if not db_path.is_absolute():
        db_path = DATA_DIR / "portal.db"
    db_stats["sqlite"] = sqlite_integrity_and_vacuum(db_path)

    after = measure_data_storage()
    return {
        "project_id": project_id,
        "slug": slug,
        "before_bytes": before.get("data_total", 0),
        "after_bytes": after.get("data_total", 0),
        "recovered_bytes": max(0, before.get("data_total", 0) - after.get("data_total", 0)),
        "before": before,
        "after": after,
        "file_stats": file_stats,
        "db_stats": db_stats,
        "completed_at": datetime.now(timezone.utc).isoformat(),
    }