"""Figma REST client gate: spacing, Retry-After, single-flight, cache metadata (no AI)."""
from __future__ import annotations

import json
import logging
import random
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import os
import tempfile
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AppConfig

log = logging.getLogger(__name__)

FIGMA_API_BASE = "https://api.figma.com/v1"

# Starter / low tier: serialized requests with minimum gap (see Figma rate-limit docs).
# Starter plans burn quota fast on incremental /nodes batches — keep spacing conservative.
MIN_REQUEST_INTERVAL_SEC = 3.0
LONG_RETRY_AFTER_THRESHOLD_SEC = 60
MAX_SHORT_BACKOFF_ATTEMPTS = 4
BASE_SHORT_BACKOFF_SEC = 2.0
# Pipeline-only short pause after a real Figma 429 (never a sticky UI lock).
PIPELINE_MEMORY_BACKOFF_SEC = 60
# Legacy AppConfig keys (cleared on read/write; no longer used to block Fetch).
MAX_PORTAL_RATE_LIMIT_BLOCK_SEC = None
FIGMA_SUGGESTED_UNTIL_KEY = "figma_rate_limit_figma_until"
LAST_429_AT_KEY = "figma_last_429_at"
LAST_429_TIER_KEY = "figma_last_429_tier"
LAST_429_TYPE_KEY = "figma_last_429_type"
LAST_429_UPGRADE_LINK_KEY = "figma_last_429_upgrade_link"
LAST_429_RETRY_AFTER_KEY = "figma_last_429_retry_after"

RATE_LIMITED_UNTIL_KEY = "figma_rate_limited_until"
RATE_LIMITED_AT_KEY = "figma_rate_limited_at"
RATE_LIMIT_TIER_KEY = "figma_rate_plan_tier"
RATE_LIMIT_TYPE_KEY = "figma_rate_limit_type"
TOKEN_SAVED_AT_KEY = "figma_token_saved_at"

# In-process backoff for background pipelines only (project_id -> monotonic deadline).
_pipeline_backoff_until: dict[int, float] = {}
_pipeline_backoff_guard = threading.Lock()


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
        try:
            at = parsedate_to_datetime(text)
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            import math
            return max(0, math.ceil((at - datetime.now(timezone.utc)).total_seconds()))
        except (ValueError, TypeError, OverflowError):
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
    # Atomic replace prevents corrupt metadata if another reader or a crash intervenes.
    fd, tmp = tempfile.mkstemp(prefix=meta_path.name + ".", dir=meta_path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, meta_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def rate_limit_state(db: Session | None, project_id: int | None) -> dict[str, Any]:
    """Persist the provider's Retry-After; manual Fetch does not override it."""
    if db is None or project_id is None:
        return {"limited": False, "limited_until": None}
    now = datetime.now(timezone.utc)
    untils = [
        _parse_utc(_get_config_value(db, project_id, k))
        for k in (RATE_LIMITED_UNTIL_KEY, FIGMA_SUGGESTED_UNTIL_KEY)
    ]
    until = max((v for v in untils if v is not None), default=None)
    limited = bool(until and until > now)
    return {
        "limited": limited,
        "limited_until": until.isoformat().replace("+00:00", "Z") if limited else None,
        "sticky_lock_disabled": False,
        "figma_suggested_until": until.isoformat().replace("+00:00", "Z") if until else None,
        "seconds_remaining": max(0, int((until - now).total_seconds())) if until else 0,
        "portal_block_cap_sec": None,
        "last_429_at": _get_config_value(db, project_id, LAST_429_AT_KEY),
        "plan_tier": _get_config_value(db, project_id, LAST_429_TIER_KEY),
        "rate_limit_type": _get_config_value(db, project_id, LAST_429_TYPE_KEY),
        "upgrade_link": _get_config_value(db, project_id, LAST_429_UPGRADE_LINK_KEY),
        "retry_after_sec": _get_config_value(db, project_id, LAST_429_RETRY_AFTER_KEY),
        "docs_url": "https://developers.figma.com/docs/rest-api/rate-limits/",
        "guidance": "Provider Retry-After is respected. Use a saved authorized snapshot or JSON import until expiry.",
    }


def record_rate_limit_headers(
    db: Session,
    project_id: int,
    *,
    retry_after_sec: int | None,
    headers: dict[str, str],
) -> datetime | None:
    """Persist 429 cooldown. If Retry-After is absent, conservatively pause 60 seconds."""
    if retry_after_sec is None:
        retry_after_sec = 60
    now = datetime.now(timezone.utc)
    raw_retry = max(1, int(retry_after_sec))
    figma_until = now + timedelta(seconds=raw_retry)
    prior = _parse_utc(_get_config_value(db, project_id, FIGMA_SUGGESTED_UNTIL_KEY))
    if prior and prior > figma_until:
        figma_until = prior
    # Purge any legacy sticky until keys.
    for key in (RATE_LIMITED_UNTIL_KEY, RATE_LIMITED_AT_KEY, RATE_LIMIT_TIER_KEY, RATE_LIMIT_TYPE_KEY):
        row = db.scalar(select(AppConfig).where(AppConfig.project_id == project_id, AppConfig.key == key))
        if row:
            db.delete(row)
    _upsert_config_value(db, project_id, LAST_429_AT_KEY, now.isoformat().replace("+00:00", "Z"))
    _upsert_config_value(
        db, project_id, FIGMA_SUGGESTED_UNTIL_KEY, figma_until.isoformat().replace("+00:00", "Z")
    )
    tier = headers.get("x-figma-plan-tier")
    rtype = headers.get("x-figma-rate-limit-type")
    upgrade = headers.get("x-figma-upgrade-link")
    if tier:
        _upsert_config_value(db, project_id, LAST_429_TIER_KEY, tier)
    if rtype:
        _upsert_config_value(db, project_id, LAST_429_TYPE_KEY, rtype)
    if upgrade:
        _upsert_config_value(db, project_id, LAST_429_UPGRADE_LINK_KEY, upgrade)
    _upsert_config_value(db, project_id, LAST_429_RETRY_AFTER_KEY, str(raw_retry))
    db.commit()
    with _pipeline_backoff_guard:
        _pipeline_backoff_until[project_id] = time.monotonic() + PIPELINE_MEMORY_BACKOFF_SEC
    log.warning(
        "figma_429_recorded project_id=%s figma_retry_after=%ss pipeline_backoff=%ss (provider cooldown enforced)",
        project_id,
        raw_retry,
        PIPELINE_MEMORY_BACKOFF_SEC,
    )
    return figma_until


def clear_rate_limit_block(db: Session, project_id: int, *, credentials_changed: bool = False) -> None:
    """Clear expired diagnostics only; an active provider cooldown is not a local UI lock."""
    if not credentials_changed and rate_limit_state(db, project_id).get("limited"):
        return
    for key in (
        RATE_LIMITED_UNTIL_KEY,
        RATE_LIMITED_AT_KEY,
        RATE_LIMIT_TIER_KEY,
        RATE_LIMIT_TYPE_KEY,
        FIGMA_SUGGESTED_UNTIL_KEY,
        LAST_429_AT_KEY,
        LAST_429_TIER_KEY,
        LAST_429_TYPE_KEY,
        LAST_429_UPGRADE_LINK_KEY,
        LAST_429_RETRY_AFTER_KEY,
    ):
        row = db.scalar(select(AppConfig).where(AppConfig.project_id == project_id, AppConfig.key == key))
        if row:
            db.delete(row)
    with _pipeline_backoff_guard:
        _pipeline_backoff_until.pop(project_id, None)
    db.commit()


def is_live_fetch_blocked(db: Session, project_id: int, *, force_live: bool) -> tuple[bool, dict[str, Any]]:
    """Neither foreground nor pipeline requests bypass an active provider cooldown."""
    state = rate_limit_state(db, project_id)
    return bool(state.get("limited")), state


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
        if db is not None and project_id is not None:
            blocked, state = is_live_fetch_blocked(db, project_id, force_live=False)
            if blocked:
                return FigmaHttpResponse(429, {"retry-after": str(state.get("seconds_remaining", 0))}, b"", {"status": 429, "err": "Provider cooldown active"})
        from urllib.parse import urlsplit
        url = path if path.startswith("http") else f"{FIGMA_API_BASE}{path}"
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.netloc != "api.figma.com"
                or not parsed.path.startswith("/v1/")):
            raise ValueError("Figma token may only be sent to the official Figma v1 API.")
        headers: dict[str, str] = {"X-Figma-Token": self._token}
        if if_none_match:
            headers["If-None-Match"] = if_none_match

        _wait_request_spacing()
        with httpx.Client(timeout=self._timeout) as client:
            resp = client.request(method, url, headers=headers, params=params)
        hdrs = _header_dict(resp)
        if resp.status_code == 429:
            if db is not None and project_id is not None:
                record_rate_limit_headers(db, project_id, retry_after_sec=parse_retry_after_seconds(hdrs.get("retry-after")), headers=hdrs)
            return FigmaHttpResponse(429, hdrs, resp.content, {"status": 429, "err": "Rate limit exceeded"})
        json_data = None
        if resp.content and "application/json" in hdrs.get("content-type", ""):
            try:
                json_data = resp.json()
            except (ValueError, TypeError):
                pass
        return FigmaHttpResponse(resp.status_code, hdrs, resp.content, json_data)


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
            f"/images/{file_key}",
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