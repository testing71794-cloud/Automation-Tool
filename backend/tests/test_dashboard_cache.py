from __future__ import annotations

from threading import Event
import time
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.main import create_app
from app.services.dashboard_cache import dashboard_cache_stats, reset_dashboard_cache_for_tests

from tests.conftest import login_test_client


def test_dashboard_get_hits_in_process_cache() -> None:
    """Two consecutive GETs should rebuild once and serve one cache hit (§24)."""
    client = TestClient(create_app())
    login_test_client(client)
    reset_dashboard_cache_for_tests()
    build_calls = 0

    def counted_build(*args, **kwargs):
        nonlocal build_calls
        build_calls += 1
        from app.services.dashboard import build_dashboard as real_build

        return real_build(*args, **kwargs)

    with patch("app.services.dashboard_cache.build_dashboard", side_effect=counted_build):
        reset_dashboard_cache_for_tests()
        r1 = client.get("/api/dashboard", params={"platform": "android"})
        r2 = client.get("/api/dashboard", params={"platform": "android"})
    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200, r2.text
    body = r1.json()
    assert "last_updated" in body
    assert build_calls == 1
    stats = dashboard_cache_stats()
    assert stats["builds"] == 1
    assert stats["hits"] == 1
    assert stats["misses"] == 1


def test_dashboard_device_inventory_refresh_does_not_block() -> None:
    """An unavailable device probe must not hold the dashboard request open."""
    from app.services import dashboard

    finished = Event()
    release_probe = Event()
    with dashboard._DASHBOARD_DEVICE_LOCK:
        dashboard._DASHBOARD_DEVICE_CACHE.update(
            at=0.0, devices=[], status="not_checked", checked_at=None, refreshing=False
        )

    def slow_android_probe():
        release_probe.wait(2)
        finished.set()
        return []

    with patch.object(dashboard, "list_android_devices", side_effect=slow_android_probe), patch.object(
        dashboard, "list_ios_devices_via_host", return_value=[]
    ):
        started = time.perf_counter()
        assert dashboard._dashboard_connected_devices() == []
        elapsed = time.perf_counter() - started
        assert elapsed < 0.2
        assert dashboard._dashboard_device_inventory_state()["status"] == "checking"
        release_probe.set()
        assert finished.wait(1)
        deadline = time.monotonic() + 1
        while dashboard._dashboard_device_inventory_state()["status"] != "checked" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert dashboard._dashboard_device_inventory_state()["status"] == "checked"
    with dashboard._DASHBOARD_DEVICE_LOCK:
        dashboard._DASHBOARD_DEVICE_CACHE.update(
            at=0.0, devices=[], status="not_checked", checked_at=None, refreshing=False
        )
