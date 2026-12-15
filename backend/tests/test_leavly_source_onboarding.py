"""LEAVLY source-only onboarding — idempotent dry-run and archive guards."""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import Project, Screen
from app.services.source_code_onboarding import (
    LEAVLY_ARCHIVE_SHA256,
    DEFAULT_STAGED_ZIP,
    SourceOnboardingError,
    import_leavly_source,
    load_source_inventory,
    resolve_archive_path,
    sha256_file,
)


def test_staged_archive_hash_matches():
    assert DEFAULT_STAGED_ZIP.is_file()
    assert sha256_file(DEFAULT_STAGED_ZIP) == LEAVLY_ARCHIVE_SHA256


def test_manifest_has_inventory():
    inv = load_source_inventory()
    assert inv.get("project_name") == "LEAVLY"
    assert len(inv.get("screens") or []) >= 5
    assert len(inv.get("navigation_edges") or []) >= 5


def test_import_dry_run_on_leavly_project():
    from app.database import SessionLocal
    from app.services.projects import create_project

    with SessionLocal() as db:
        project = db.scalar(select(Project).where(Project.slug == "leavly"))
        if project is None:
            project = create_project(db, name="LEAVLY", activate=False)
            assert project.slug == "leavly"
        out = import_leavly_source(db, project.id, dry_run=True, generate_cases=False)
        assert out["dry_run"] is True
        assert out["imported_locators"] > 0
        assert out["skipped_template_locators"] >= 1
        other = create_project(db, name="LEAVLY Non-import Target", activate=False)
        with pytest.raises(SourceOnboardingError):
            import_leavly_source(db, other.id, dry_run=True, generate_cases=False)


def test_resolve_archive_rejects_missing(tmp_path: Path):
    with pytest.raises(SourceOnboardingError):
        resolve_archive_path(tmp_path / "missing.zip")