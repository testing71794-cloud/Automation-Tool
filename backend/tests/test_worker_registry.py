from __future__ import annotations

from fastapi.testclient import TestClient

from app.database import Base, engine, init_db
from app.main import create_app
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_worker_register_reserve_conflict_and_release() -> None:
    client = TestClient(create_app())
    login_test_client(client)

    reg = client.post(
        "/api/workers/register",
        json={
            "display_name": "Lab PC",
            "project_ids": [1],
            "capabilities": {"os": "windows", "adb_port": 5037},
            "devices": [
                {
                    "udid": "emu-5554",
                    "platform": "android",
                    "device_name": "Pixel Test",
                    "capabilities": {"appium_port": 4723, "sdk": "34"},
                }
            ],
        },
    )
    assert reg.status_code == 200, reg.text
    body = reg.json()
    worker_id = body["worker_id"]
    token = body["auth_token"]
    assert worker_id in token

    hb = client.post(
        f"/api/workers/{worker_id}/heartbeat",
        headers=_auth_headers(token),
        json={"status": "online", "devices": [{"udid": "emu-5554", "platform": "android"}]},
    )
    assert hb.status_code == 200, hb.text

    listed = client.get("/api/workers")
    assert listed.status_code == 200, listed.text
    workers = listed.json()
    assert workers["total"] >= 1
    caps = workers["items"][0]["devices"][0]["capabilities"]
    assert "adb_port" not in caps
    assert "appium_port" not in caps

    reserve_a = client.post(
        "/api/workers/devices/emu-5554/reserve",
        headers=_auth_headers(token),
        json={"holder_id": "job-a"},
    )
    assert reserve_a.status_code == 200, reserve_a.text
    assert reserve_a.json()["holder_id"] == "job-a"

    reserve_b = client.post(
        "/api/workers/devices/emu-5554/reserve",
        headers=_auth_headers(token),
        json={"holder_id": "job-b"},
    )
    assert reserve_b.status_code == 409, reserve_b.text

    idempotent = client.post(
        "/api/workers/devices/emu-5554/reserve",
        headers=_auth_headers(token),
        json={"holder_id": "job-a"},
    )
    assert idempotent.status_code == 200, idempotent.text

    release_wrong = client.post(
        "/api/workers/devices/emu-5554/release",
        headers=_auth_headers(token),
        json={"holder_id": "job-b"},
    )
    assert release_wrong.status_code == 409, release_wrong.text

    release_ok = client.post(
        "/api/workers/devices/emu-5554/release",
        headers=_auth_headers(token),
        json={"holder_id": "job-a"},
    )
    assert release_ok.status_code == 200, release_ok.text

    reserve_after = client.post(
        "/api/workers/devices/emu-5554/reserve",
        headers=_auth_headers(token),
        json={"holder_id": "job-c"},
    )
    assert reserve_after.status_code == 200, reserve_after.text