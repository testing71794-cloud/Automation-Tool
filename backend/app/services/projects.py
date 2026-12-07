from __future__ import annotations

import re
import shutil
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import settings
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
        "scripts": count(GeneratedScript),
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
