"""Regression tests for Figma fetch HTTP 401/403/404/500 handling, progress reporting, and nav_error_kb_rule list path."""
from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from app.config import settings
from app.database import Base, engine, init_db
from app.main import create_app
from app.services.nav_error_kb_rule import is_error_or_unsuccessful_navigation
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _mock_figma_http(monkeypatch, *, status_code: int, payload: dict | None = None) -> None:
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


def test_nav_error_kb_rule_handles_list_path_without_500() -> None:
    applies, reason = is_error_or_unsuccessful_navigation(
        source_screen_name="ON_03E_Log In - Form Fields Filled",
        source_screen_code="ON_03E",
        destination_screen_id=None,
        payload={"path": ["ON_03E", "ON_05F"], "trigger": {"label": "Invalid password"}},
    )
    assert applies is True
    assert "remain" in reason.lower() or "same screen" in reason.lower()


def test_figma_fetch_401_403_404_500_preserves_config_and_progress(monkeypatch) -> None:
    monkeypatch.setattr(settings, "figma_access_token", "")
    _mock_figma_http(monkeypatch, status_code=200, payload={"id": "u1", "email": "qa@example.com", "handle": "qa"})

    with TestClient(create_app()) as client:
        login_test_client(client)
        pid = client.post(
            "/api/projects",
            json={
                "name": "Figma Fetch Error App",
                "figma_file_url": "https://www.figma.com/design/ValidFileKey123456/Valid?node-id=1-2",
                "activate": True,
            },
        ).json()["id"]

        client.put(
            "/api/figma/config",
            headers={"X-Project-Id": str(pid)},
            json={"figma_access_token": "figd_universal_fetch_err_token_12345"},
        )

        for code, expected_word in (
            (404, "not found"),
            (401, "invalid or expired"),
            (403, "lacks permission"),
            (500, "server error"),
        ):
            _mock_figma_http(monkeypatch, status_code=code, payload={"status": code, "err": f"HTTP {code}"})
            resp = client.post(
                "/api/figma/fetch",
                headers={"X-Project-Id": str(pid)},
                json={
                    "file_url": "https://www.figma.com/design/MissingFileKey1234/Broken?node-id=99-99",
                    "persist_config": True,
                    "force_live_fetch": True,
                },
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["ok"] is False
            assert body["http_status"] == code
            assert expected_word in body["message"].lower()

            # Progress must NEVER report 100% on failure
            prog = client.get("/api/figma/fetch/progress", headers={"X-Project-Id": str(pid)}).json()
            assert prog["status"] == "failed"
            assert prog["percent"] < 100

            # Previous valid project Figma URL & file key must be preserved on failure
            cfg = client.get("/api/figma/config", headers={"X-Project-Id": str(pid)}).json()
            assert cfg["figma_file_key"] == "ValidFileKey123456"
