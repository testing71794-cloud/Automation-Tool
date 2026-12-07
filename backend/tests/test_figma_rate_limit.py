"""Figma rate limiter, incremental fetch mocks (no live file API)."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from app.services.figma_rate_limit import (
    FigmaHttpClient,
    FigmaHttpResponse,
    file_fetch_lock,
    is_live_fetch_blocked,
    parse_retry_after_seconds,
    record_rate_limit_headers,
    save_file_meta,
    load_file_meta,
)
from app.services.figma_fetch_strategy import list_required_top_level_frame_ids


def test_parse_retry_after() -> None:
    assert parse_retry_after_seconds("120") == 120
    assert parse_retry_after_seconds(None) is None


def test_single_flight_lock_serializes() -> None:
    lock = file_fetch_lock("FILEKEY")
    acquired = []

    def worker() -> None:
        with lock:
            acquired.append(time.monotonic())
            time.sleep(0.05)

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert len(acquired) == 2
    assert acquired[1] - acquired[0] >= 0.04


def test_long_retry_after_no_client_loop(monkeypatch) -> None:
    calls = {"n": 0}

    def fake_request(self, method, url, **kwargs):
        calls["n"] += 1
        return FigmaHttpResponse(
            status_code=429,
            headers={"retry-after": "3600", "x-figma-plan-tier": "starter"},
            content=b'{"status":429}',
            json_data={"status": 429},
        )

    monkeypatch.setattr("httpx.Client.request", fake_request)
    monkeypatch.setattr("app.services.figma_rate_limit._wait_request_spacing", lambda: None)
    client = FigmaHttpClient("figd_test_token_1234567890")
    resp = client.request("GET", "/files/abc")
    assert resp.status_code == 429
    assert calls["n"] == 1


def test_shallow_frame_id_list() -> None:
    doc = {
        "children": [
            {
                "type": "CANVAS",
                "children": [
                    {"type": "FRAME", "id": "2:2", "name": "Screen/Onboarding"},
                    {"type": "FRAME", "id": "6:2", "name": "Navigation Map — Android"},
                    {"type": "FRAME", "id": "9:9", "name": "Checkout"},
                    {"type": "FRAME", "id": "10:1", "name": "Cover"},
                    {"type": "FRAME", "id": "10:2", "name": "Style Guide"},
                ],
            }
        ]
    }
    ids = list_required_top_level_frame_ids(doc)
    # Parser v2 extracts all testable app screens (not restricted to Screen/State prefix)
    # plus documentation maps, while excluding non-screen frames like Cover / Style Guide.
    assert ids == ["2:2", "6:2", "9:9"]


def test_rate_limit_block_until_mock_db() -> None:
    from app.database import SessionLocal
    from app.models import Project

    db = SessionLocal()
    project = db.scalar(__import__("sqlalchemy").select(Project).limit(1))
    assert project is not None
    blocked, _ = is_live_fetch_blocked(db, project.id, force_live=False)
    assert blocked is False
    record_rate_limit_headers(
        db,
        project.id,
        retry_after_sec=3600,
        headers={"x-figma-plan-tier": "starter", "x-figma-rate-limit-type": "low"},
    )
    blocked2, state2 = is_live_fetch_blocked(db, project.id, force_live=False)
    assert blocked2 is True
    assert state2.get("limited") is True
    assert state2.get("plan_tier") == "starter"
    db.close()


def test_meta_cache_roundtrip(tmp_path: Path) -> None:
    p = tmp_path / "meta.json"
    save_file_meta(p, {"version": "v1", "etag": "W/\"abc\""})
    assert load_file_meta(p)["version"] == "v1"