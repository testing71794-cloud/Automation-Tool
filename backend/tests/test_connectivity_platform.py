from __future__ import annotations

from fastapi.testclient import TestClient

from app.database import Base, engine, init_db
from app.main import create_app
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def test_figma_connection_status_dry_without_token() -> None:
    client = TestClient(create_app())
    login_test_client(client)
    resp = client.get("/api/figma/connection-status")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body.get("configured") is False
    assert body.get("ok") is False
    assert "ping_mode" in body


def test_devices_connectivity_no_sessions() -> None:
    client = TestClient(create_app())
    login_test_client(client)
    resp = client.get("/api/devices/connectivity")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "adb" in body
    assert "appium" in body
    assert "ios" in body
    assert "workers" in body
    assert "android" in body
    assert "usb_note" in body["android"]