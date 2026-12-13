from __future__ import annotations

import re
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, inspect, select, text, update
from sqlalchemy.orm import Session

from app.config import DATA_DIR, settings
from app.models import (
    AppConfig,
    Element,
    ElementCheck,
    Execution,
    GeneratedScript,
    Locator,
    NavFlow,
    Project,
    RequirementMapping,
    Screen,
    TestCase,
    TestSuiteImport,
)


class ProjectNotFound(LookupError):
    pass


class ProjectHasActiveJob(RuntimeError):
    def __init__(self, table: str, job_id: str) -> None:
        self.table = table
        self.job_id = job_id
        super().__init__(
            f"A job is running for this project ({table} {job_id}); wait for it to finish or cancel it first."
        )


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug or "project"


def _unique_slug(db: Session, name: str) -> str:
    base = slugify(name)
    slug = base
    n = 2
    while db.scalar(select(Project.id).where(Project.slug == slug)):
        slug = f"{base}-{n}"
        n += 1
    return slug


def create_project(
    db: Session,
    *,
    name: str,
    description: str | None = None,
    app_package: str | None = None,
    bundle_id: str | None = None,
    figma_file_url: str | None = None,
    figma_file_key: str | None = None,
    activate: bool = False,
) -> Project:
    name = name.strip()
    if not name:
        raise ValueError("Project name is required")
    if db.scalar(select(Project.id).where(func.lower(Project.name) == name.lower())):
        raise ValueError(f"Project '{name}' already exists")
    project = Project(
        name=name,
        slug=_unique_slug(db, name),
        description=description,
        app_package=app_package,
        bundle_id=bundle_id,
        figma_file_url=figma_file_url,
        figma_file_key=figma_file_key,
        is_active=False,
    )
    db.add(project)
    db.flush()
    if activate:
        activate_project(db, project.id)
    db.commit()
    db.refresh(project)
    return project


def activate_project(db: Session, project_id: int) -> Project:
    project = db.get(Project, project_id)
    if not project:
        raise ProjectNotFound(project_id)
    db.execute(update(Project).where(Project.id != project_id).values(is_active=False))
    project.is_active = True
    db.commit()
    db.refresh(project)
    return project


def ensure_default_project(db: Session) -> Project:
    """Guarantee at least one project exists and exactly one is active."""
    projects = list(db.scalars(select(Project).order_by(Project.id)).all())
    if not projects:
        project = Project(
            name=settings.default_project_name,
            slug=slugify(settings.default_project_name),
            description="Default project; holds all pre-existing portal data.",
            app_package=settings.default_project_app_package,
            is_active=True,
        )
        db.add(project)
        db.commit()
        db.refresh(project)
        return project
    active = [p for p in projects if p.is_active]
    if len(active) == 1:
        return active[0]
    preferred = next((p for p in projects if p.name == settings.default_project_name), projects[0])
    return activate_project(db, preferred.id)


def legacy_owner_project(db: Session) -> Project:
    """Project that owns data created before project scoping existed."""
    active = ensure_default_project(db)
    named = db.scalar(select(Project).where(Project.name == settings.default_project_name))
    return named or active


def get_active_project(db: Session) -> Project:
    project = db.scalar(select(Project).where(Project.is_active.is_(True)).order_by(Project.id))
    return project or ensure_default_project(db)


def resolve_project(db: Session, project_id: int | None = None) -> Project:
    if project_id is not None:
        project = db.get(Project, project_id)
        if not project:
            raise ProjectNotFound(project_id)
        return project
    return get_active_project(db)


def update_project(
    db: Session,
    project_id: int,
    *,
    name: str | None = None,
    description: str | None = None,
    app_package: str | None = None,
    bundle_id: str | None = None,
    figma_file_url: str | None = None,
    figma_file_key: str | None = None,
    archived: bool | None = None,
) -> Project:
    project = db.get(Project, project_id)
    if not project:
        raise ProjectNotFound(project_id)
    if name is not None:
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("Project name cannot be empty")
        conflict = db.scalar(
            select(Project.id).where(func.lower(Project.name) == cleaned.lower(), Project.id != project_id)
        )
        if conflict:
            raise ValueError(f"Project '{cleaned}' already exists")
        project.name = cleaned
    if description is not None:
        project.description = description
    if app_package is not None:
        project.app_package = app_package or None
    if bundle_id is not None:
        project.bundle_id = bundle_id or None
    if figma_file_url is not None:
        project.figma_file_url = figma_file_url or None
    if figma_file_key is not None:
        project.figma_file_key = figma_file_key or None
    if archived is not None:
        cfg = db.scalar(
            select(AppConfig).where(AppConfig.project_id == project_id, AppConfig.key == "project_archived")
        )
        val = "true" if archived else "false"
        if cfg:
            cfg.value = val
        else:
            db.add(AppConfig(project_id=project_id, key="project_archived", value=val))
    db.commit()
    db.refresh(project)
    return project


def is_project_archived(db: Session, project_id: int) -> bool:
    cfg = db.scalar(
        select(AppConfig).where(AppConfig.project_id == project_id, AppConfig.key == "project_archived")
    )
    return bool(cfg and cfg.value.strip().lower() == "true")


def project_counts(db: Session, project_id: int) -> dict[str, int]:
    def count(model) -> int:  # noqa: ANN001
        return db.scalar(select(func.count()).select_from(model).where(model.project_id == project_id)) or 0

    verified_locators = (
        db.scalar(
            select(func.count())
            .select_from(Locator)
            .where(Locator.project_id == project_id, Locator.verification_status == "verified")
        )
        or 0
    )
    approved_cases = (
        db.scalar(
            select(func.count())
            .select_from(TestCase)
            .where(TestCase.project_id == project_id, TestCase.approval_status == "approved")
        )
        or 0
    )
    cases_with_scripts = (
        db.scalar(
            select(func.count(func.distinct(GeneratedScript.case_id))).where(
                GeneratedScript.project_id == project_id
            )
        )
        or 0
    )
    android_scripts = (
        db.scalar(
            select(func.count(func.distinct(GeneratedScript.case_id))).where(
                GeneratedScript.project_id == project_id,
                GeneratedScript.platform == "android",
            )
        )
        or 0
    )
    ios_scripts = (
        db.scalar(
            select(func.count(func.distinct(GeneratedScript.case_id))).where(
                GeneratedScript.project_id == project_id,
                GeneratedScript.platform == "ios",
            )
        )
        or 0
    )
    total_script_files = count(GeneratedScript)

    return {
        "screens": count(Screen),
        "elements": count(Element),
        "nav_flows": count(NavFlow),
        "test_cases": count(TestCase),
        "approved_cases": int(approved_cases),
        "element_checks": count(ElementCheck),
        "requirements": count(RequirementMapping),
        "locators": count(Locator),
        "verified_locators": int(verified_locators),
        # Separate unique cases with scripts from per-platform and total generated files
        "scripts": int(cases_with_scripts),
        "cases_with_scripts": int(cases_with_scripts),
        "android_scripts": int(android_scripts),
        "ios_scripts": int(ios_scripts),
        "total_script_files": int(total_script_files),
        "executions": count(Execution),
        "imports": count(TestSuiteImport),
        "archived": 1 if is_project_archived(db, project_id) else 0,
    }


def project_scripts_root(project: Project) -> Path:
    return settings.scripts_dir / "projects" / project.slug


def project_platform_dir(project: Project, platform: str) -> Path:
    return project_scripts_root(project) / platform


def relocate_legacy_scripts(db: Session, project: Project) -> int:
    """Copy scripts generated before project scoping (data/scripts/<platform>/...) into the
    project's folder and repoint their rows. Originals are left in place."""
    moved = 0
    legacy_root = settings.scripts_dir.resolve()
    rows = db.scalars(select(GeneratedScript).where(GeneratedScript.project_id == project.id)).all()
    for row in rows:
        src = Path(row.file_path)
        try:
            rel = src.resolve().relative_to(legacy_root)
        except ValueError:
            continue
        if rel.parts and rel.parts[0] == "projects":
            continue
        platform = rel.parts[0]
        legacy_platform_dir = legacy_root / platform
        dest_platform_dir = project_platform_dir(project, platform)
        dest = dest_platform_dir / Path(*rel.parts[1:])
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src.exists() and not dest.exists():
            shutil.copy2(src, dest)
        support = legacy_platform_dir / "support"
        if support.is_dir() and not (dest_platform_dir / "support").exists():
            shutil.copytree(support, dest_platform_dir / "support")
        conftest = legacy_platform_dir / "conftest.py"
        if conftest.exists() and not (dest_platform_dir / "conftest.py").exists():
            shutil.copy2(conftest, dest_platform_dir / "conftest.py")
        if dest.exists():
            row.file_path = str(dest)
            moved += 1
    if moved:
        db.commit()
    return moved


def _project_disk_dirs(slug: str) -> list[Path]:
    """Return existing project-scoped artifact directories strictly contained under DATA_DIR / scripts_dir."""
    safe_slug = (slug or "").strip()
    if not safe_slug or "/" in safe_slug or "\\" in safe_slug or ".." in safe_slug:
        return []
    candidates = [
        DATA_DIR / "figma" / safe_slug,
        DATA_DIR / "dfd" / safe_slug,
        DATA_DIR / "reference_docs" / safe_slug,
        DATA_DIR / "device_evidence" / safe_slug,
        DATA_DIR / "uploads" / safe_slug,
        settings.scripts_dir / "projects" / safe_slug,
    ]
    allowed_roots = (DATA_DIR.resolve(), settings.scripts_dir.resolve())
    out: list[Path] = []
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if not any(resolved == root or root in resolved.parents for root in allowed_roots):
            continue
        if resolved.exists() and resolved.is_dir():
            out.append(resolved)
    return out


def _project_scoped_tables_reverse_fk(db: Session) -> list[str]:
    """Return all DB tables with a project_id column in reverse FK order (children before parents)."""
    from app.database import Base
    import app.models  # noqa: F401

    insp = inspect(db.get_bind())
    ordered: list[str] = []
    seen: set[str] = set()
    for table in reversed(Base.metadata.sorted_tables):
        if table.name == "projects":
            continue
        if "project_id" in table.c and insp.has_table(table.name):
            ordered.append(table.name)
            seen.add(table.name)
    for tname in insp.get_table_names():
        if tname == "projects" or tname in seen or tname.startswith("sqlite_"):
            continue
        cols = {c["name"] for c in insp.get_columns(tname)}
        if "project_id" in cols:
            ordered.append(tname)
            seen.add(tname)
    return ordered


def _backup_sqlite_before_hard_delete(db: Session, project_id: int, slug: str) -> str | None:
    from app.services.db_backup_policy import automatic_sqlite_backup_enabled, log_skipped_backup

    if not automatic_sqlite_backup_enabled():
        log_skipped_backup(f"pre-hard-delete-p{project_id}")
        return None
    bind = db.get_bind()
    if bind.dialect.name != "sqlite":
        return None
    db_file = bind.url.database
    if not db_file or db_file == ":memory:":
        return None
    src_path = Path(db_file)
    if not src_path.is_file():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    safe_slug = re.sub(r"[^a-z0-9_-]+", "-", (slug or "project").lower()).strip("-")[:40] or "project"
    settings.backups_dir.mkdir(parents=True, exist_ok=True)
    dst_path = settings.backups_dir / f"portal.pre-hard-delete-p{project_id}-{safe_slug}-{stamp}.db"
    src_conn = sqlite3.connect(str(src_path))
    dst_conn = sqlite3.connect(str(dst_path))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    return str(dst_path)


def preview_hard_delete_project(db: Session, project_id: int) -> dict[str, object]:
    from app.services.project_data_clear import find_active_job

    project = db.get(Project, project_id)
    if not project:
        raise ProjectNotFound(project_id)
    row_counts: dict[str, int] = {}
    for table in _project_scoped_tables_reverse_fk(db):
        cnt = int(
            db.execute(text(f'SELECT COUNT(*) FROM "{table}" WHERE project_id = :pid'), {"pid": project_id}).scalar()
            or 0
        )
        if cnt > 0:
            row_counts[table] = cnt
    active = find_active_job(db, project_id)
    disk_dirs = [str(p) for p in _project_disk_dirs(project.slug)]
    return {
        "project_id": project.id,
        "project_name": project.name,
        "slug": project.slug,
        "is_active": bool(project.is_active),
        "row_counts": row_counts,
        "total_rows": sum(row_counts.values()) + 1,
        "disk_dirs": disk_dirs,
        "active_job": {"table": active.table, "job_id": active.job_id} if active else None,
    }


def hard_delete_project(
    db: Session,
    project_id: int,
    *,
    delete_files: bool = True,
    create_backup: bool = False,
) -> dict[str, object]:
    """Permanently delete a project row, every DB record associated with its project_id,
    and its project-scoped disk folders. Preserves all other projects and global KB records.
    """
    from app.services.dashboard_cache import invalidate_dashboard_cache
    from app.services.project_data_clear import find_active_job

    project = db.get(Project, project_id)
    if not project:
        raise ProjectNotFound(project_id)
    active = find_active_job(db, project_id)
    if active:
        raise ProjectHasActiveJob(active.table, active.job_id)

    proj_name = project.name
    proj_slug = project.slug
    was_active = bool(project.is_active)

    backup_path = _backup_sqlite_before_hard_delete(db, project_id, proj_slug) if create_backup else None

    deleted_rows: dict[str, int] = {}
    tables = _project_scoped_tables_reverse_fk(db)
    try:
        for table in tables:
            res = db.execute(text(f'DELETE FROM "{table}" WHERE project_id = :pid'), {"pid": project_id})
            cnt = int(res.rowcount or 0)
            if cnt > 0:
                deleted_rows[table] = cnt
        res_proj = db.execute(text('DELETE FROM "projects" WHERE id = :pid'), {"pid": project_id})
        deleted_rows["projects"] = int(res_proj.rowcount or 0)

        next_active_id: int | None = None
        if was_active:
            remaining = list(db.scalars(select(Project).order_by(Project.id)).all())
            if remaining:
                non_archived = [p for p in remaining if not is_project_archived(db, p.id)]
                chosen = non_archived[0] if non_archived else remaining[0]
                chosen.is_active = True
                next_active_id = chosen.id

        db.commit()
    except Exception:
        db.rollback()
        raise

    removed_dirs: list[str] = []
    if delete_files:
        for d in _project_disk_dirs(proj_slug):
            try:
                shutil.rmtree(d)
                removed_dirs.append(str(d))
            except OSError:
                pass

    invalidate_dashboard_cache(project_id)
    if next_active_id is not None:
        invalidate_dashboard_cache(next_active_id)

    return {
        "deleted_project_id": project_id,
        "deleted_project_name": proj_name,
        "slug": proj_slug,
        "deleted_rows": deleted_rows,
        "total_deleted_rows": sum(deleted_rows.values()),
        "removed_dirs": removed_dirs,
        "backup_path": backup_path,
        "next_active_project_id": next_active_id,
        "message": (
            f"Permanently deleted project '{proj_name}' and {sum(deleted_rows.values())} database record(s)"
            + (f" (+ {len(removed_dirs)} artifact folder(s))." if removed_dirs else ".")
        ),
    }
