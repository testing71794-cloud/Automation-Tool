"""Figma REST client gate: spacing, Retry-After, single-flight, cache metadata (no AI)."""
from __future__ import annotations

import json
import logging
import random
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AppConfig

log = logging.getLogger(__name__)

FIGMA_API_BASE = "https://api.figma.com/v1"

# Starter / low tier: serialized requests with minimum gap (see Figma rate-limit docs).
MIN_REQUEST_INTERVAL_SEC = 1.25
LONG_RETRY_AFTER_THRESHOLD_SEC = 60
MAX_SHORT_BACKOFF_ATTEMPTS = 4
BASE_SHORT_BACKOFF_SEC = 2.0

RATE_LIMITED_UNTIL_KEY = "figma_rate_limited_until"
RATE_LIMIT_TIER_KEY = "figma_rate_plan_tier"
RATE_LIMIT_TYPE_KEY = "figma_rate_limit_type"


def _parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _get_config_value(db: Session, project_id: int, key: str) -> str | None:
    row = db.scalar(
        select(AppConfig).where(AppConfig.project_id == project_id, AppConfig.key == key)
    )
    if row and (row.value or "").strip():
        return row.value.strip()
    return None


def _upsert_config_value(db: Session, project_id: int, key: str, value: str) -> None:
    row = db.scalar(
        select(AppConfig).where(AppConfig.project_id == project_id, AppConfig.key == key)
    )
    if row:
        row.value = value
    else:
        db.add(AppConfig(project_id=project_id, key=key, value=value))


_token_lock = threading.Lock()
_last_request_monotonic = 0.0
_file_locks: dict[str, threading.Lock] = {}
_file_locks_guard = threading.Lock()


@dataclass
class FigmaHttpResponse:
    status_code: int
    headers: dict[str, str]
    content: bytes
    json_data: dict[str, Any] | None = None


def _header_dict(resp: httpx.Response) -> dict[str, str]:
    return {k.lower(): v for k, v in resp.headers.items()}


def parse_retry_after_seconds(header: str | None) -> int | None:
    if not header:
        return None
    text = str(header).strip()
    if not text:
        return None
    try:
        return max(0, int(text))
    except ValueError:
        return None


def load_file_meta(meta_path: Path) -> dict[str, Any]:
    if not meta_path.is_file():
        return {}
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_file_meta(meta_path: Path, data: dict[str, Any]) -> None:
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def rate_limit_state(db: Session | None, project_id: int | None) -> dict[str, Any]:
    """Current rate-limit window from AppConfig (no live Figma call)."""
    if db is None or project_id is None:
        return {"limited": False, "limited_until": None}
    until_raw = _get_config_value(db, project_id, RATE_LIMITED_UNTIL_KEY)
    until = _parse_utc(until_raw)
    now = datetime.now(timezone.utc)
    limited = bool(until and until > now)
    return {
        "limited": limited,
        "limited_until": until.isoformat().replace("+00:00", "Z") if until else None,
        "seconds_remaining": int((until - now).total_seconds()) if until and limited else 0,
        "plan_tier": _get_config_value(db, project_id, RATE_LIMIT_TIER_KEY),
        "rate_limit_type": _get_config_value(db, project_id, RATE_LIMIT_TYPE_KEY),
    }


def record_rate_limit_headers(
    db: Session,
    project_id: int,
    *,
    retry_after_sec: int | None,
    headers: dict[str, str],
) -> datetime | None:
    if retry_after_sec is None:
        return None
    until = datetime.now(timezone.utc) + timedelta(seconds=retry_after_sec)
    _upsert_config_value(db, project_id, RATE_LIMITED_UNTIL_KEY, until.isoformat().replace("+00:00", "Z"))
    tier = headers.get("x-figma-plan-tier")
    rtype = headers.get("x-figma-rate-limit-type")
    if tier:
        _upsert_config_value(db, project_id, RATE_LIMIT_TIER_KEY, tier)
    if rtype:
        _upsert_config_value(db, project_id, RATE_LIMIT_TYPE_KEY, rtype)
    db.commit()
    return until


def clear_rate_limit_block(db: Session, project_id: int) -> None:
    _upsert_config_value(db, project_id, RATE_LIMITED_UNTIL_KEY, "")
    db.commit()


def is_live_fetch_blocked(db: Session, project_id: int, *, force_live: bool) -> tuple[bool, dict[str, Any]]:
    state = rate_limit_state(db, project_id)
    if force_live:
        return False, state
    if state.get("limited"):
        return True, state
    return False, state


def _wait_request_spacing() -> None:
    global _last_request_monotonic
    with _token_lock:
        now = time.monotonic()
        wait = MIN_REQUEST_INTERVAL_SEC - (now - _last_request_monotonic)
        if wait > 0:
            time.sleep(wait)
        _last_request_monotonic = time.monotonic()


def file_fetch_lock(file_key: str) -> threading.Lock:
    with _file_locks_guard:
        lock = _file_locks.get(file_key)
        if lock is None:
            lock = threading.Lock()
            _file_locks[file_key] = lock
        return lock


class FigmaHttpClient:
    """Serialized, spaced Figma REST calls for one token (per process)."""

    def __init__(self, token: str, *, timeout: float = 120.0) -> None:
        self._token = token
        self._timeout = timeout

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        if_none_match: str | None = None,
        db: Session | None = None,
        project_id: int | None = None,
    ) -> FigmaHttpResponse:
        url = path if path.startswith("http") else f"{FIGMA_API_BASE}{path}"
        headers: dict[str, str] = {"X-Figma-Token": self._token}
        if if_none_match:
            headers["If-None-Match"] = if_none_match

        attempt = 0
        while True:
            _wait_request_spacing()
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.request(method, url, headers=headers, params=params)
            hdrs = _header_dict(resp)
            if resp.status_code != 429:
                json_data = None
                if resp.content and "application/json" in hdrs.get("content-type", ""):
                    try:
                        json_data = resp.json()
                    except json.JSONDecodeError:
                        json_data = None
                return FigmaHttpResponse(
                    status_code=resp.status_code,
                    headers=hdrs,
                    content=resp.content,
                    json_data=json_data,
                )

            retry_after = parse_retry_after_seconds(hdrs.get("retry-after"))
            if db is not None and project_id is not None and retry_after is not None:
                record_rate_limit_headers(db, project_id, retry_after_sec=retry_after, headers=hdrs)

            if retry_after is not None and retry_after > LONG_RETRY_AFTER_THRESHOLD_SEC:
                return FigmaHttpResponse(
                    status_code=429,
                    headers=hdrs,
                    content=resp.content,
                    json_data={"status": 429, "err": "Rate limit exceeded"},
                )

            attempt += 1
            if attempt > MAX_SHORT_BACKOFF_ATTEMPTS:
                return FigmaHttpResponse(
                    status_code=429,
                    headers=hdrs,
                    content=resp.content,
                    json_data={"status": 429, "err": "Rate limit exceeded"},
                )
            delay = min(
                LONG_RETRY_AFTER_THRESHOLD_SEC,
                BASE_SHORT_BACKOFF_SEC * (2 ** (attempt - 1)) + random.uniform(0, 0.5),
            )
            time.sleep(delay)


def request_figma_images_batch(
    client: FigmaHttpClient,
    file_key: str,
    node_ids: list[str],
    *,
    fmt: str = "png",
    scale: float = 1.0,
    images_cache_dir: Path,
    db: Session | None = None,
    project_id: int | None = None,
) -> dict[str, str | None]:
    """GET /v1/images — batched, file-cached URLs (no download)."""
    if not node_ids:
        return {}
    images_cache_dir.mkdir(parents=True, exist_ok=True)
    out: dict[str, str | None] = {}
    batch_size = 40
    for offset in range(0, len(node_ids), batch_size):
        chunk = node_ids[offset : offset + batch_size]
        cache_key = hashlib_name(f"{file_key}:{fmt}:{scale}:{','.join(chunk)}")
        cache_file = images_cache_dir / f"images_{cache_key}.json"
        if cache_file.is_file():
            try:
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                if isinstance(cached, dict):
                    out.update({k: cached.get(k) for k in chunk})
                    continue
            except (OSError, json.JSONDecodeError):
                pass
        ids_param = ",".join(chunk)
        resp = client.request(
            "GET",
            f"/files/{file_key}/images",
            params={"ids": ids_param, "format": fmt, "scale": scale},
            db=db,
            project_id=project_id,
        )
        if resp.status_code != 200 or not resp.json_data:
            for nid in chunk:
                out.setdefault(nid, None)
            continue
        images = resp.json_data.get("images") or {}
        if isinstance(images, dict):
            cache_file.write_text(json.dumps(images, ensure_ascii=False), encoding="utf-8")
            out.update({k: images.get(k) for k in chunk})
    return out


def hashlib_name(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]