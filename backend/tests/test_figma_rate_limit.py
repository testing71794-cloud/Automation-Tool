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
from app.services.figma_fetch_strategy import choose_fetch_strategy, list_required_top_level_frame_ids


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


def test_choose_fetch_strategy_matches_official_tiers() -> None:
    # Starter / unknown → single full-file GET (conserve monthly Tier-1 budget).
    assert choose_fetch_strategy(plan_tier="starter", rate_limit_type="low") == "single_file"
    assert choose_fetch_strategy(plan_tier=None, rate_limit_type=None) == "single_file"
    assert choose_fetch_strategy(plan_tier="student", rate_limit_type="low") == "single_file"
    # High-seat Pro/Org/Ent may use incremental with spacing.
    assert choose_fetch_strategy(plan_tier="pro", rate_limit_type="high") == "incremental"
    assert choose_fetch_strategy(plan_tier="enterprise", rate_limit_type="high") == "incremental"
    # Starter never incremental even if header says high.
    assert choose_fetch_strategy(plan_tier="starter", rate_limit_type="high") == "single_file"


def test_single_file_strategy_uses_one_tier1_call(tmp_path: Path, monkeypatch) -> None:
    from app.services.figma_fetch_strategy import fetch_file_via_single_get

    calls: list[str] = []

    class _FakeClient:
        def request(self, method, path, **kwargs):
            calls.append(path)
            if path.endswith("/meta"):
                return FigmaHttpResponse(
                    status_code=200,
                    headers={},
                    content=b"{}",
                    json_data={"file": {"version": "1", "lastModified": "t"}},
                )
            assert "/nodes" not in path
            return FigmaHttpResponse(
                status_code=200,
                headers={"etag": "W/\"x\""},
                content=b"{}",
                json_data={
                    "name": "Demo",
                    "version": "1",
                    "lastModified": "t",
                    "document": {"id": "0:0", "type": "DOCUMENT", "children": []},
                },
            )

    class _DB:
        pass

    assembled, progress, outcome = fetch_file_via_single_get(
        _FakeClient(),  # type: ignore[arg-type]
        file_key="FILEKEY",
        project_slug="demo",
        data_dir=tmp_path,
        db=_DB(),  # type: ignore[arg-type]
        project_id=1,
    )
    assert outcome == "live"
    assert assembled is not None
    assert progress["tier1_calls"] == 1
    assert any(p.endswith("/meta") for p in calls)
    assert any(p.endswith("/files/FILEKEY") for p in calls)
    assert not any("/nodes" in p for p in calls)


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


def test_provider_cooldown_blocks_foreground_and_background() -> None:
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import Project
    from app.services.figma_rate_limit import (
        clear_rate_limit_block,
        is_live_fetch_blocked,
        rate_limit_state,
        record_rate_limit_headers,
    )

    db = SessionLocal()
    project = db.scalar(select(Project).limit(1))
    assert project is not None
    clear_rate_limit_block(db, project.id, credentials_changed=True)
    record_rate_limit_headers(
        db,
        project.id,
        retry_after_sec=400_000,
        headers={"x-figma-plan-tier": "starter", "x-figma-rate-limit-type": "low"},
    )
    # The provider cooldown is persisted across foreground and background calls.
    state = rate_limit_state(db, project.id)
    assert state["limited"] is True
    assert state["sticky_lock_disabled"] is False
    assert state["figma_suggested_until"] is not None
    assert state["last_429_at"] is not None
    # Explicit Fetch must respect the provider cooldown.
    blocked_force, _ = is_live_fetch_blocked(db, project.id, force_live=True)
    assert blocked_force is True
    # Pipelines also respect the full provider cooldown.
    blocked_pipe, pipe_state = is_live_fetch_blocked(db, project.id, force_live=False)
    assert blocked_pipe is True
    assert pipe_state.get("seconds_remaining", 0) > 390000
    clear_rate_limit_block(db, project.id, credentials_changed=True)
    blocked_after, _ = is_live_fetch_blocked(db, project.id, force_live=False)
    assert blocked_after is False
    db.close()


def test_rate_limit_block_until_mock_db() -> None:
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import AppConfig, Project
    from app.services.figma_client import TOKEN_CONFIG_KEY, update_project_figma_config
    from app.services.figma_rate_limit import clear_rate_limit_block

    db = SessionLocal()
    project = db.scalar(select(Project).limit(1))
    assert project is not None
    clear_rate_limit_block(db, project.id, credentials_changed=True)
    blocked, _ = is_live_fetch_blocked(db, project.id, force_live=False)
    assert blocked is False
    record_rate_limit_headers(
        db,
        project.id,
        retry_after_sec=3600,
        headers={"x-figma-plan-tier": "starter", "x-figma-rate-limit-type": "low"},
    )
    # force_live Fetch cannot bypass provider state.
    blocked_force, state_force = is_live_fetch_blocked(db, project.id, force_live=True)
    assert blocked_force is True
    assert state_force.get("limited") is True
    existing = db.scalar(
        select(AppConfig).where(AppConfig.project_id == project.id, AppConfig.key == TOKEN_CONFIG_KEY)
    )
    previous_token = existing.value if existing else None
    try:
        update_project_figma_config(db, project, figma_access_token="figd_test_replacement_token_not_real")
        blocked3, state3 = is_live_fetch_blocked(db, project.id, force_live=True)
        assert blocked3 is False
        assert state3.get("limited") is False
    finally:
        if previous_token:
            update_project_figma_config(db, project, figma_access_token=previous_token)
        else:
            update_project_figma_config(db, project, clear_token=True)
        clear_rate_limit_block(db, project.id, credentials_changed=True)
    db.close()


def test_meta_cache_roundtrip(tmp_path: Path) -> None:
    p = tmp_path / "meta.json"
    save_file_meta(p, {"version": "v1", "etag": "W/\"abc\""})
    assert load_file_meta(p)["version"] == "v1"


def test_me_ping_preserves_rate_limit_and_stores_account(monkeypatch) -> None:
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import Project
    from app.services.figma_client import (
        cached_figma_account,
        figma_connection_status,
        update_project_figma_config,
    )
    from app.services.figma_rate_limit import clear_rate_limit_block, rate_limit_state

    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"id": "123", "email": "qa@example.com", "handle": "qa-lead"}

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            assert url.endswith("/me")
            assert headers and "X-Figma-Token" in headers
            return _Resp()

    monkeypatch.setattr("app.services.figma_client.httpx.Client", _Client)

    db = SessionLocal()
    project = db.scalar(select(Project).limit(1))
    assert project is not None
    previous = None
    from app.models import AppConfig
    from app.services.figma_client import TOKEN_CONFIG_KEY

    existing = db.scalar(
        select(AppConfig).where(AppConfig.project_id == project.id, AppConfig.key == TOKEN_CONFIG_KEY)
    )
    previous = existing.value if existing else None
    try:
        clear_rate_limit_block(db, project.id, credentials_changed=True)
        update_project_figma_config(db, project, figma_access_token="figd_test_account_ping_token_xxx")
        record_rate_limit_headers(
            db,
            project.id,
            retry_after_sec=3600,
            headers={"x-figma-plan-tier": "starter", "x-figma-rate-limit-type": "low"},
        )
        pre = rate_limit_state(db, project.id)
        assert pre["limited"] is True
        assert pre["last_429_at"] is not None
        out = figma_connection_status(db, project.id, ping=True)
        assert out["ok"] is True
        assert out["account"]["email"] == "qa@example.com"
        assert out["account"]["handle"] == "qa-lead"
        assert rate_limit_state(db, project.id)["limited"] is True
        assert cached_figma_account(db, project.id)["email"] == "qa@example.com"
    finally:
        if previous:
            update_project_figma_config(db, project, figma_access_token=previous)
        else:
            update_project_figma_config(db, project, clear_token=True)
        clear_rate_limit_block(db, project.id, credentials_changed=True)
    db.close()
