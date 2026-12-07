"""Project-scoped Figma ingest: shared legacy sources need explicit consent (no cross-project leaks)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select

from app.database import Base, SessionLocal, engine, init_db
from app.models import NavFlow, Project
from app.services import figma_ingest, nav_flows


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _project(db) -> Project:
    p = Project(name=f"Scope-{uuid.uuid4().hex[:5]}", slug=f"scope-{uuid.uuid4().hex[:6]}")
    db.add(p)
    db.commit()
    return p


def test_resolve_without_project_archive_requires_consent():
    with SessionLocal() as db:
        p = _project(db)
        with pytest.raises(figma_ingest.GlobalLegacySourceRequired):
            figma_ingest.resolve_export_path(None, db=db, project_id=p.id)
        with pytest.raises(figma_ingest.GlobalLegacySourceRequired):
            figma_ingest.ingest_figma_export(db, p.id, project_slug=p.slug)


def test_global_dfd_map_skipped_without_consent(tmp_path, monkeypatch):
    legacy = tmp_path / "dfd_nav_map.json"
    legacy.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(nav_flows, "DEFAULT_DFD_NAV_MAP", legacy)
    with SessionLocal() as db:
        p = _project(db)
        res = nav_flows.seed_nav_flows_from_dfd_map(db, p.id, allow_global_legacy=False)
        assert res["upserted"] == 0 and res["missing"] is True and "consent" in res["message"]
        assert db.scalar(select(func.count()).select_from(NavFlow).where(NavFlow.project_id == p.id)) == 0


def test_ingest_api_returns_409_without_consent(tmp_path):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.conftest import login_test_client
    from tests.test_helpers import ensure_test_admin

    ensure_test_admin()
    with SessionLocal() as db:
        p = _project(db)
        pid = p.id
    client = TestClient(create_app())
    login_test_client(client)
    res = client.post(f"/api/figma/ingest?project_id={pid}", json={"seed_nav_flows": True})
    assert res.status_code == 409, res.text
