"""Tests for universal (application-level) Figma token management."""
from __future__ import annotations

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import settings
from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import AiSetting, AppConfig, Project
from app.services.figma_client import resolve_figma_token
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _mock_httpx_client(monkeypatch, status_code: int, payload: dict | None = None):
    class _FakeResp:
        def __init__(self) -> None:
            self.status_code = status_code
            self._payload = payload or {}
            self.headers = {"content-type": "application/json"}
            self.content = b"{}"

        def json(self):
            return self._payload

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:  # noqa: ANN002
            pass

        def get(self, *args, **kwargs):  # noqa: ANN002, ANN003
            return _FakeResp()

        def request(self, *args, **kwargs):  # noqa: ANN002, ANN003
            return _FakeResp()

    monkeypatch.setattr(httpx, "Client", _FakeClient)


def test_universal_token_lifecycle_reuse_and_project_delete(monkeypatch) -> None:
    monkeypatch.setattr(settings, "figma_access_token", "")
    _mock_httpx_client(
        monkeypatch,
        200,
        {"id": "usr_123", "email": "qa@example.com", "handle": "qa_lead"},
    )

    with TestClient(create_app()) as client:
        login_test_client(client)

        # Create two projects.
        p1 = client.post(
            "/api/projects",
            json={"name": "Universal Token App 1", "activate": True},
        ).json()["id"]
        p2 = client.post(
            "/api/projects",
            json={"name": "Universal Token App 2", "activate": False},
        ).json()["id"]

        # Initially unconfigured on both projects; fetch prompts for universal token.
        cfg1_empty = client.get("/api/figma/config", headers={"X-Project-Id": str(p1)}).json()
        assert cfg1_empty["token_configured"] is False
        assert cfg1_empty["token_source"] is None

        fetch_no_tok = client.post(
            "/api/figma/fetch",
            headers={"X-Project-Id": str(p1)},
            json={"file_key": "AbCdEfGhIjKlMnOp"},
        ).json()
        assert fetch_no_tok["ok"] is False
        assert fetch_no_tok["mode"] == "export_only"
        assert "universal Figma token" in fetch_no_tok["message"]

        # Configure universal token on Project 1.
        token_v1 = "figd_universal_secret_token_v1_12345"
        saved = client.put(
            "/api/figma/config",
            headers={"X-Project-Id": str(p1)},
            json={"figma_access_token": token_v1},
        )
        assert saved.status_code == 200, saved.text
        s_json = saved.json()
        assert s_json["token_configured"] is True
        assert s_json["token_source"] == "universal"
        assert s_json["token_masked"] == "••••••••2345"
        assert token_v1 not in saved.text
        assert s_json["account"]["email"] == "qa@example.com"

        # Verify encrypted at rest in ai_settings (not plaintext).
        with SessionLocal() as db:
            row = db.scalar(select(AiSetting).where(AiSetting.key == "figma_access_token"))
            assert row is not None
            assert row.is_secret is True
            assert row.value is not None and row.value.startswith("fernet:")
            assert token_v1 not in row.value
            assert resolve_figma_token(db, p1) == token_v1
            assert resolve_figma_token(db, p2) == token_v1

        # Existing Project 2 and a newly created Project 3 automatically reuse the same token.
        cfg2 = client.get("/api/figma/config", headers={"X-Project-Id": str(p2)}).json()
        assert cfg2["token_configured"] is True
        assert cfg2["token_source"] == "universal"
        assert cfg2["token_masked"] == "••••••••2345"
        assert cfg2["account"]["email"] == "qa@example.com"

        p3 = client.post(
            "/api/projects",
            json={"name": "Universal Token App 3", "activate": False},
        ).json()["id"]
        cfg3 = client.get("/api/figma/config", headers={"X-Project-Id": str(p3)}).json()
        assert cfg3["token_configured"] is True
        assert cfg3["token_masked"] == "••••••••2345"

        # Clear project data on Project 1 -> universal token remains intact.
        for mod in ("figma_flow", "all_non_figma"):
            clr = client.post(
                f"/api/projects/{p1}/clear-module-data",
                json={"module": mod, "confirm": "CLEAR"},
            )
            assert clr.status_code == 200, clr.text
        cfg2_after_clr = client.get("/api/figma/config", headers={"X-Project-Id": str(p2)}).json()
        assert cfg2_after_clr["token_configured"] is True
        assert cfg2_after_clr["token_masked"] == "••••••••2345"

        # Hard-delete Project 2 -> universal token remains intact for Project 1 and Project 3.
        del_p2 = client.delete(
            f"/api/projects/{p2}",
            params={"confirm": "DELETE"},
        )
        assert del_p2.status_code == 200, del_p2.text
        cfg3_after_del = client.get("/api/figma/config", headers={"X-Project-Id": str(p3)}).json()
        assert cfg3_after_del["token_configured"] is True
        assert cfg3_after_del["token_masked"] == "••••••••2345"

        # Replace universal token from Project 3 -> reflected on Project 1 too.
        token_v2 = "figd_universal_secret_token_v2_9876"
        upd = client.put(
            "/api/figma/config",
            headers={"X-Project-Id": str(p3)},
            json={"figma_access_token": token_v2},
        )
        assert upd.status_code == 200, upd.text
        cfg1_after_upd = client.get("/api/figma/config", headers={"X-Project-Id": str(p1)}).json()
        assert cfg1_after_upd["token_masked"] == "••••••••9876"

        # Invalid/expired token (401) and lacking file access (403) report clear errors.
        _mock_httpx_client(monkeypatch, 401, {"status": 401, "err": "Invalid token"})
        conn_401 = client.get(
            "/api/figma/connection-status?ping=true",
            headers={"X-Project-Id": str(p1)},
        ).json()
        assert conn_401["ok"] is False
        assert conn_401["http_status"] == 401
        assert "invalid or expired" in conn_401["message"].lower()

        _mock_httpx_client(monkeypatch, 403, {"status": 403, "err": "Forbidden"})
        fetch_403 = client.post(
            "/api/figma/fetch",
            headers={"X-Project-Id": str(p1)},
            json={"file_key": "AbCdEfGhIjKlMnOp", "force_live_fetch": True},
        ).json()
        assert fetch_403["ok"] is False
        assert fetch_403["http_status"] == 403
        assert "lacks permission" in fetch_403["message"].lower()

        # Remove universal token -> cleared across all projects.
        rem = client.put(
            "/api/figma/config",
            headers={"X-Project-Id": str(p1)},
            json={"clear_token": True},
        )
        assert rem.status_code == 200, rem.text
        assert rem.json()["token_configured"] is False
        cfg3_after_rem = client.get("/api/figma/config", headers={"X-Project-Id": str(p3)}).json()
        assert cfg3_after_rem["token_configured"] is False


def test_legacy_project_token_migrates_to_encrypted_universal_token(monkeypatch) -> None:
    monkeypatch.setattr(settings, "figma_access_token", "")
    legacy_token = "figd_legacy_project_token_5555"

    with SessionLocal() as db:
        # Clear any existing universal token rows.
        for row in db.scalars(select(AiSetting).where(AiSetting.key.like("figma_%"))).all():
            db.delete(row)
        proj = Project(name="Legacy Migration App", slug="legacy-migration-app", is_active=False)
        db.add(proj)
        db.flush()
        db.add(AppConfig(project_id=proj.id, key="figma_access_token", value=legacy_token))
        db.add(AppConfig(project_id=proj.id, key="figma_token_saved_at", value="2026-12-01T00:00:00Z"))
        db.commit()
        pid = proj.id

    with SessionLocal() as db:
        resolved = resolve_figma_token(db, pid)
        assert resolved == legacy_token
        migrated = db.scalar(select(AiSetting).where(AiSetting.key == "figma_access_token"))
        assert migrated is not None
        assert migrated.is_secret is True
        assert migrated.value is not None and migrated.value.startswith("fernet:")
        assert legacy_token not in migrated.value
