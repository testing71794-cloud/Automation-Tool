"""Figma API client + project-level file config + universal token helpers.

Universal token is read from FIGMA_ACCESS_TOKEN / settings.figma_access_token or
application-level AiSetting (key=figma_access_token, Fernet-encrypted).
The token value is never logged or returned.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, parse_qs

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import DATA_DIR, settings
from app.models import AiSetting, AppConfig, FigmaVersion, Project
from app.services.ai.keystore import decrypt_secret, encrypt_secret
from app.services.figma_api_parse import normalize_figma_rest_file, rebuild_export_from_legacy_flat
from app.services.figma_fetch_strategy import fetch_figma_document, meta_path_for, fetch_selected_node
from app.services.figma_rate_limit import (
    FigmaHttpClient,
    file_fetch_lock,
    is_live_fetch_blocked,
    load_file_meta,
    rate_limit_state,
    save_file_meta,
)

log = logging.getLogger(__name__)

FIGMA_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?figma\.com/(?:file|design|proto|board)/([A-Za-z0-9]+)(?:[/?#]|$)",
    re.IGNORECASE,
)
TOKEN_CONFIG_KEY = "figma_access_token"
TOKEN_SAVED_AT_KEY = "figma_token_saved_at"
ACCOUNT_ID_KEY = "figma_account_id"
ACCOUNT_EMAIL_KEY = "figma_account_email"
ACCOUNT_HANDLE_KEY = "figma_account_handle"
ACCOUNT_CHECKED_AT_KEY = "figma_account_checked_at"

# Thread-safe in-memory real-time progress per project_id for GET /api/figma/fetch/progress.
_FETCH_PROGRESS_LOCK = threading.Lock()
_FETCH_PROGRESS: dict[int, dict[str, Any]] = {}


def set_fetch_progress(
    project_id: int,
    *,
    status: str,
    stage: str,
    label: str,
    percent: int,
    detail: str | None = None,
    file_key: str | None = None,
    scope_node_id: str | None = None,
    bytes_received: int | None = None,
    started_at: float | None = None,
) -> dict[str, Any]:
    now = time.time()
    with _FETCH_PROGRESS_LOCK:
        prev = _FETCH_PROGRESS.get(project_id) or {}
        eff_started = started_at if started_at is not None else (prev.get("_started_ts") if status == "running" else now)
        if eff_started is None:
            eff_started = now
        entry = {
            "project_id": project_id,
            "status": status,  # idle | running | completed | warning | rate_limited | failed
            "stage": stage,
            "label": label,
            "detail": detail,
            "percent": max(0, min(100, int(percent))),
            "file_key": file_key if file_key is not None else prev.get("file_key"),
            "scope_node_id": scope_node_id if scope_node_id is not None else prev.get("scope_node_id"),
            "bytes_received": bytes_received if bytes_received is not None else prev.get("bytes_received"),
            "elapsed_ms": int(max(0.0, (now - float(eff_started)) * 1000)),
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "_started_ts": eff_started,
        }
        _FETCH_PROGRESS[project_id] = entry
        return {k: v for k, v in entry.items() if not k.startswith("_")}


def get_fetch_progress(project_id: int) -> dict[str, Any]:
    with _FETCH_PROGRESS_LOCK:
        entry = _FETCH_PROGRESS.get(project_id)
        if not entry:
            return {
                "project_id": project_id,
                "status": "idle",
                "stage": "idle",
                "label": "Idle",
                "detail": None,
                "percent": 0,
                "file_key": None,
                "scope_node_id": None,
                "bytes_received": None,
                "elapsed_ms": 0,
                "updated_at": None,
            }
        now = time.time()
        out = {k: v for k, v in entry.items() if not k.startswith("_")}
        if entry.get("status") == "running" and entry.get("_started_ts"):
            out["elapsed_ms"] = int(max(0.0, (now - float(entry["_started_ts"])) * 1000))
        return out
TOKEN_VALIDITY_DAYS = 90
FIGMA_API_BASE = "https://api.figma.com/v1"


def _mask_token(token: str | None) -> str | None:
    """Return a masked token preview (never the full value)."""
    if not token:
        return None
    text = token.strip()
    if not text:
        return None
    if len(text) <= 4:
        return "••••"
    return f"••••••••{text[-4:]}"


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


def _get_universal_value(db: Session, key: str, *, decrypt: bool = False) -> str | None:
    row = db.scalar(select(AiSetting).where(AiSetting.key == key))
    if not row or not (row.value or "").strip():
        return None
    raw = row.value.strip()
    if decrypt and raw.startswith("fernet:"):
        return decrypt_secret(raw)
    return raw


def _upsert_universal_value(
    db: Session, key: str, value: str, *, is_secret: bool = False
) -> None:
    stored_val = encrypt_secret(value) if is_secret else value
    row = db.scalar(select(AiSetting).where(AiSetting.key == key))
    if row:
        row.value = stored_val
        row.is_secret = is_secret
    else:
        db.add(AiSetting(key=key, value=stored_val, is_secret=is_secret))


def _delete_universal_key(db: Session, key: str) -> None:
    row = db.scalar(select(AiSetting).where(AiSetting.key == key))
    if row:
        db.delete(row)


def _migrate_legacy_project_tokens(db: Session) -> None:
    """Idempotently promote legacy per-project AppConfig Figma token to encrypted universal AiSetting."""
    if db.scalar(select(AiSetting.id).where(AiSetting.key == TOKEN_CONFIG_KEY)):
        return
    legacy = db.scalar(
        select(AppConfig)
        .where(AppConfig.key == TOKEN_CONFIG_KEY)
        .order_by(AppConfig.updated_at.desc(), AppConfig.id.desc())
    )
    if not legacy or not (legacy.value or "").strip():
        return
    raw_token = legacy.value.strip()
    _upsert_universal_value(db, TOKEN_CONFIG_KEY, raw_token, is_secret=True)
    saved_at = _get_config_value(db, legacy.project_id, TOKEN_SAVED_AT_KEY)
    if saved_at:
        _upsert_universal_value(db, TOKEN_SAVED_AT_KEY, saved_at, is_secret=False)
    for acct_key in (ACCOUNT_ID_KEY, ACCOUNT_EMAIL_KEY, ACCOUNT_HANDLE_KEY, ACCOUNT_CHECKED_AT_KEY):
        acct_val = _get_config_value(db, legacy.project_id, acct_key)
        if acct_val:
            _upsert_universal_value(db, acct_key, acct_val, is_secret=False)
    db.commit()


def _clear_cached_figma_account(db: Session, project_id: int | None = None) -> None:  # noqa: ARG001
    for key in (ACCOUNT_ID_KEY, ACCOUNT_EMAIL_KEY, ACCOUNT_HANDLE_KEY, ACCOUNT_CHECKED_AT_KEY):
        _delete_universal_key(db, key)


def _store_figma_account(
    db: Session, project_id: int | None, payload: dict[str, Any]  # noqa: ARG001
) -> dict[str, Any]:
    """Persist non-secret /v1/me fields universally for UI (never stores the token)."""
    account_id = str(payload.get("id") or "").strip() or None
    email = str(payload.get("email") or "").strip() or None
    handle = str(payload.get("handle") or "").strip() or None
    checked_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    if account_id:
        _upsert_universal_value(db, ACCOUNT_ID_KEY, account_id)
    else:
        _delete_universal_key(db, ACCOUNT_ID_KEY)
    if email:
        _upsert_universal_value(db, ACCOUNT_EMAIL_KEY, email)
    else:
        _delete_universal_key(db, ACCOUNT_EMAIL_KEY)
    if handle:
        _upsert_universal_value(db, ACCOUNT_HANDLE_KEY, handle)
    else:
        _delete_universal_key(db, ACCOUNT_HANDLE_KEY)
    _upsert_universal_value(db, ACCOUNT_CHECKED_AT_KEY, checked_at)
    db.commit()
    return {
        "id": account_id,
        "email": email,
        "handle": handle,
        "checked_at": checked_at,
    }


def cached_figma_account(db: Session | None, project_id: int | None = None) -> dict[str, Any] | None:  # noqa: ARG001
    if db is None:
        return None
    _migrate_legacy_project_tokens(db)
    email = _get_universal_value(db, ACCOUNT_EMAIL_KEY)
    handle = _get_universal_value(db, ACCOUNT_HANDLE_KEY)
    account_id = _get_universal_value(db, ACCOUNT_ID_KEY)
    checked_at = _get_universal_value(db, ACCOUNT_CHECKED_AT_KEY)
    if not any((email, handle, account_id)):
        return None
    return {
        "id": account_id,
        "email": email,
        "handle": handle,
        "checked_at": checked_at,
    }


def parse_figma_file_key(url_or_key: str | None) -> str | None:
    if not url_or_key:
        return None
    text = url_or_key.strip()
    if not text:
        return None
    match = FIGMA_URL_RE.search(text)
    if match:
        return match.group(1)
    # Bare file key
    if re.fullmatch(r"[A-Za-z0-9]{10,128}", text):
        return text
    # Path-like leftover
    path = urlparse(text).path.strip("/")
    parts = path.split("/")
    if len(parts) >= 2 and parts[0] in {"file", "design", "proto", "board"}:
        return parts[1]
    return None


def resolve_figma_token(db: Session | None = None, project_id: int | None = None) -> str | None:  # noqa: ARG001
    """Return universal token from env/settings first, then encrypted application AiSetting. Never log value."""
    env_token = (settings.figma_access_token or "").strip()
    if env_token:
        return env_token
    if db is not None:
        _migrate_legacy_project_tokens(db)
        stored = _get_universal_value(db, TOKEN_CONFIG_KEY, decrypt=True)
        if stored:
            return stored
    return None


def _token_format_ok(token: str | None) -> bool:
    if not token:
        return False
    text = token.strip()
    if len(text) < 16:
        return False
    if text.startswith("figd_"):
        return len(text) >= 20
    return True


def figma_connection_status(
    db: Session,
    project_id: int,
    *,
    ping: bool = False,
) -> dict[str, Any]:
    """Dry token/expiry validation; optional GET /v1/me (no file JSON download)."""
    status = token_status(db, project_id)
    rl = rate_limit_state(db, project_id)
    account = cached_figma_account(db, project_id)
    base: dict[str, Any] = {
        "configured": bool(status.get("configured")),
        "expired": bool(status.get("expired")),
        "source": status.get("source"),
        "token_masked": status.get("token_masked"),
        "expires_at": status.get("expires_at"),
        "days_remaining": status.get("days_remaining"),
        "seconds_remaining": status.get("seconds_remaining"),
        "validity_days": status.get("validity_days"),
        "message": status.get("hint"),
        "ping_mode": "me" if ping else "dry",
        "rate_limit": rl,
        "account": account,
        "fetch_strategy": "incremental_nodes",
    }
    if not status.get("configured"):
        return {**base, "ok": False, "message": "No Figma token configured — paste a token and Save."}
    if status.get("expired"):
        return {
            **base,
            "ok": False,
            "message": f"Token expired after {TOKEN_VALIDITY_DAYS} days — paste a new token and Update.",
        }
    token = resolve_figma_token(db, project_id)
    if not _token_format_ok(token):
        return {
            **base,
            "ok": False,
            "message": "Token present but format looks invalid (expected figd_… personal access token).",
        }
    if not ping:
        return {
            **base,
            "ok": True,
            "message": "Token configured and format OK (dry validation — no Figma file fetch).",
        }
    assert token is not None
    try:
        with httpx.Client(timeout=12.0) as client:
            resp = client.get(f"{FIGMA_API_BASE}/me", headers={"X-Figma-Token": token})
        if resp.status_code == 200:
            # /me uses a separate endpoint and does not prove file quota recovered.
            me: dict[str, Any] = {}
            try:
                raw = resp.json()
                if isinstance(raw, dict):
                    me = raw
            except Exception:
                me = {}
            account = _store_figma_account(db, project_id, me)
            label = account.get("email") or account.get("handle") or account.get("id") or "unknown"
            return {
                **base,
                "ok": True,
                "message": f"Figma API reachable (GET /v1/me OK) · account {label}.",
                "http_status": 200,
                "account": account,
                "rate_limit": rate_limit_state(db, project_id),
            }
        if resp.status_code in (401, 403):
            _clear_cached_figma_account(db, project_id)
            db.commit()
            msg = (
                "Figma rejected the universal token (HTTP 401 — invalid or expired token)."
                if resp.status_code == 401
                else "Figma denied access (HTTP 403 — token lacks required permissions or is expired)."
            )
            return {
                **base,
                "ok": False,
                "message": msg,
                "http_status": resp.status_code,
                "account": None,
            }
        return {
            **base,
            "ok": False,
            "message": f"Figma API returned HTTP {resp.status_code}.",
            "http_status": resp.status_code,
        }
    except httpx.HTTPError as exc:
        log.warning("figma_connection_ping_failed", extra={"error": type(exc).__name__})
        return {**base, "ok": False, "message": f"Could not reach Figma API: {type(exc).__name__}"}

def token_status(db: Session | None = None, project_id: int | None = None) -> dict[str, Any]:  # noqa: ARG001
    """Universal token presence + masked preview + 90-day expiry metadata. Never returns full token."""
    env_token = (settings.figma_access_token or "").strip() or None
    stored_token: str | None = None
    saved_at: datetime | None = None
    if db is not None:
        _migrate_legacy_project_tokens(db)
        stored_token = _get_universal_value(db, TOKEN_CONFIG_KEY, decrypt=True)
        saved_at = _parse_utc(_get_universal_value(db, TOKEN_SAVED_AT_KEY))

    # Prefer env for live API use, but expiry countdown tracks portal-saved universal tokens.
    token = env_token or stored_token
    source = "env" if env_token else ("universal" if stored_token else None)

    expires_at: datetime | None = None
    days_remaining: float | None = None
    seconds_remaining: int | None = None
    expired = False
    now = datetime.now(timezone.utc)

    # 90-day validity applies when a token was saved via the portal (app_config).
    clock_token = stored_token
    if clock_token and saved_at:
        expires_at = saved_at + timedelta(days=TOKEN_VALIDITY_DAYS)
        delta = expires_at - now
        seconds_remaining = int(delta.total_seconds())
        days_remaining = round(seconds_remaining / 86400.0, 4)
        expired = seconds_remaining <= 0
    elif clock_token and not saved_at:
        # Legacy row without saved_at — treat as needing renew to start the clock.
        expired = False
        days_remaining = None
        seconds_remaining = None

    masked = _mask_token(stored_token or env_token)
    configured = bool(token)
    if not configured:
        hint = (
            "Paste a universal Figma personal access token below and Save (encrypted at application level, "
            "reused across all projects). Or set FIGMA_ACCESS_TOKEN in data/config/.env."
        )
    elif expired:
        hint = (
            f"Saved token expired after {TOKEN_VALIDITY_DAYS} days — paste a new token and Save to renew."
        )
    elif source == "env" and not stored_token:
        hint = "Token present from environment; live Figma API fetch is available."
    elif expires_at and seconds_remaining is not None and seconds_remaining > 0:
        days = max(0, seconds_remaining // 86400)
        hours = max(0, (seconds_remaining % 86400) // 3600)
        hint = f"Token saved; {days}d {hours}h remaining of {TOKEN_VALIDITY_DAYS}-day validity."
    else:
        hint = "Token present; live Figma API fetch is available."

    return {
        "configured": configured,
        "source": source,
        "hint": hint,
        "token_masked": masked,
        "saved_at": saved_at.isoformat().replace("+00:00", "Z") if saved_at else None,
        "expires_at": expires_at.isoformat().replace("+00:00", "Z") if expires_at else None,
        "days_remaining": days_remaining,
        "seconds_remaining": seconds_remaining,
        "expired": expired,
        "validity_days": TOKEN_VALIDITY_DAYS,
    }


def get_project_figma_config(project: Project) -> dict[str, Any]:
    return {
        "project_id": project.id,
        "figma_file_url": project.figma_file_url,
        "figma_file_key": project.figma_file_key,
        "token": token_status(None, None),  # env-only here; routes enrich with db
    }


def update_project_figma_config(
    db: Session,
    project: Project,
    *,
    figma_file_url: str | None = None,
    figma_file_key: str | None = None,
    figma_access_token: str | None = None,
    clear_token: bool = False,
) -> Project:
    if figma_file_url is not None:
        project.figma_file_url = figma_file_url.strip() or None
        derived = parse_figma_file_key(project.figma_file_url)
        if derived and not figma_file_key:
            project.figma_file_key = derived
    if figma_file_key is not None:
        project.figma_file_key = figma_file_key.strip() or None
    elif project.figma_file_url and not project.figma_file_key:
        project.figma_file_key = parse_figma_file_key(project.figma_file_url)

    prior_effective_token = resolve_figma_token(db, project.id)
    if clear_token:
        for key in (
            TOKEN_CONFIG_KEY,
            TOKEN_SAVED_AT_KEY,
            ACCOUNT_ID_KEY,
            ACCOUNT_EMAIL_KEY,
            ACCOUNT_HANDLE_KEY,
            ACCOUNT_CHECKED_AT_KEY,
        ):
            _delete_universal_key(db, key)
        # Remove any legacy per-project rows too so a cleared token cannot resurrect via migration.
        db.execute(
            delete(AppConfig).where(
                AppConfig.key.in_(
                    (
                        TOKEN_CONFIG_KEY,
                        TOKEN_SAVED_AT_KEY,
                        ACCOUNT_ID_KEY,
                        ACCOUNT_EMAIL_KEY,
                        ACCOUNT_HANDLE_KEY,
                        ACCOUNT_CHECKED_AT_KEY,
                    )
                )
            )
        )
        # Old account's cached 429 window must not block a replacement token.
        from app.services.figma_rate_limit import clear_rate_limit_block

        db.flush()
        if prior_effective_token != resolve_figma_token(db, project.id):
            clear_rate_limit_block(db, project.id, credentials_changed=True)
    elif figma_access_token is not None:
        value = figma_access_token.strip()
        if value:
            # Never log the token. Saving resets the 90-day validity clock (UTC).
            _upsert_universal_value(db, TOKEN_CONFIG_KEY, value, is_secret=True)
            _upsert_universal_value(
                db,
                TOKEN_SAVED_AT_KEY,
                datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            )
            # Account cache is stale until the next /v1/me ping.
            _clear_cached_figma_account(db, project.id)
            # New token (often a different Figma account) gets a fresh rate-limit budget.
            from app.services.figma_rate_limit import clear_rate_limit_block

            db.flush()
            if prior_effective_token != resolve_figma_token(db, project.id):
                clear_rate_limit_block(db, project.id, credentials_changed=True)

    db.commit()
    db.refresh(project)
    return project

def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_figma_api_file(payload: dict[str, Any], *, file_key: str) -> dict[str, Any]:
    """Convert Figma REST file JSON into ingest-compatible export shape."""
    return normalize_figma_rest_file(payload, file_key=file_key)


def _summary_counts(normalized: dict[str, Any]) -> tuple[int, int, int]:
    summary = (normalized.get("analysis") or {}).get("summary") or {}
    flow_summary = (normalized.get("applicationFlow") or {}).get("summary") or {}
    screen_count = int(summary.get("screenCount") or 0)
    locator_id_count = int(summary.get("uniqueLocatorIds") or flow_summary.get("uniqueLocatorIdCount") or 0)
    reaction_count = int(
        summary.get("prototypeReactionCount") or flow_summary.get("prototypeReactionCount") or 0
    )
    return screen_count, locator_id_count, reaction_count


def _archive_normalized_fetch(
    db: Session,
    project: Project,
    *,
    key: str,
    normalized: dict[str, Any],
    source_hash: str,
    version_hint: str | None,
    http_status: int,
    response_bytes: int,
    source_note: str,
    scope_node_id: str | None = None,
) -> dict[str, Any]:
    if scope_node_id:
        normalized["_portal_scope_node_id"] = scope_node_id
        source_note = f"supplement:scoped_node:{scope_node_id}"
    screen_count, locator_id_count, reaction_count = _summary_counts(normalized)
    if screen_count <= 0:
        return {
            "ok": False,
            "mode": "parse_empty",
            "file_key": key,
            "screens": 0,
            "locator_ids": locator_id_count,
            "prototype_reactions": reaction_count,
            "message": (
                f"Figma file {key} parsed ({source_note}) but 0 testable Screen/State frames were found."
            ),
            "token": {"configured": True, "source": token_status(db, project.id).get("source")},
        }

    dest_dir = DATA_DIR / "figma" / project.slug
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"figma_api_{key}.{source_hash[:12]}.json"
    dest.write_text(json.dumps(normalized, ensure_ascii=False), encoding="utf-8")

    version = db.scalar(
        select(FigmaVersion).where(
            FigmaVersion.project_id == project.id,
            FigmaVersion.file_key == key,
            FigmaVersion.source_hash == source_hash,
        )
    )
    version_id = version_hint or str(normalized.get("exportedAt") or "")
    if version:
        version.export_path = str(dest)
        version.fetched_at = datetime.now(timezone.utc)
        version.version_id = version_id
        version.notes = source_note
    else:
        version = FigmaVersion(
            project_id=project.id,
            file_key=key,
            version_id=version_id,
            source_hash=source_hash,
            export_path=str(dest),
            notes=source_note,
            fetched_at=datetime.now(timezone.utc),
        )
        db.add(version)
    db.commit()
    db.refresh(version)

    element_count = sum(
        len(s.get("components") or [])
        for s in (normalized.get("analysis") or {}).get("screens") or []
        if isinstance(s, dict)
    )
    return {
        "ok": True,
        "mode": "figma_api" if source_note.startswith("fetch:") else "figma_cache",
        "file_key": key,
        "source_hash": source_hash,
        "scope_node_id": scope_node_id,
        "export_path": str(dest),
        "figma_version_id": version.id,
        "screens": screen_count,
        "elements": element_count,
        "locator_ids": locator_id_count,
        "prototype_reactions": reaction_count,
        "http_status": http_status,
        "response_bytes": response_bytes,
        "message": (
            f"Figma file {key}: {screen_count} screens, "
            f"{locator_id_count} locator ids, {reaction_count} prototype reactions "
            f"({source_note}) → {dest.name}"
        ),
        "token": {"configured": True, "source": token_status(db, project.id).get("source")},
    }


def _reparse_from_local_cache(
    db: Session,
    project: Project,
    *,
    key: str,
    scope_key: str | None = None,
) -> dict[str, Any] | None:
    dest_dir = DATA_DIR / "figma" / project.slug
    if not dest_dir.is_dir():
        return None

    raw_paths = sorted(dest_dir.glob(f"figma_raw_{scope_key or key}.*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for raw_path in raw_paths:
        try:
            raw_bytes = raw_path.read_bytes()
            api_payload = json.loads(raw_bytes.decode("utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        normalized = normalize_figma_api_file(api_payload, file_key=key)
        digest = _sha256_bytes(raw_bytes)
        return _archive_normalized_fetch(
            db,
            project,
            key=key,
            normalized=normalized,
            source_hash=digest,
            version_hint=str(api_payload.get("version") or ""),
            http_status=200,
            response_bytes=len(raw_bytes),
            source_note="fetch:figma_raw_cache",
            scope_node_id=api_payload.get("_portal_scope_node_id"),
        )

    legacy_paths = sorted(dest_dir.glob(f"figma_api_{key}.*.json") if not scope_key or scope_key == key else [], key=lambda p: p.stat().st_mtime, reverse=True)
    for legacy_path in legacy_paths:
        try:
            legacy = json.loads(legacy_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        legacy_screens = int((legacy.get("analysis") or {}).get("summary", {}).get("screenCount") or 0)
        if legacy_screens <= 20:
            continue
        try:
            normalized = rebuild_export_from_legacy_flat(legacy, file_key=key)
        except ValueError:
            continue
        digest = _sha256_bytes(json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode("utf-8"))
        return _archive_normalized_fetch(
            db,
            project,
            key=key,
            normalized=normalized,
            source_hash=digest,
            version_hint=str(legacy_path.stem),
            http_status=200,
            response_bytes=legacy_path.stat().st_size,
            source_note="fetch:legacy_flat_rebuild",
        )
    return None


def _attach_fetch_context(
    result: dict[str, Any],
    *,
    data_source: str,
    rate_limit: dict[str, Any] | None = None,
    progress: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result["data_source"] = data_source
    if rate_limit is not None:
        result["rate_limit"] = rate_limit
    if progress is not None:
        result["progress"] = progress
    return result


def _serve_cached_fetch(
    db: Session,
    project: Project,
    *,
    key: str,
    data_source: str,
    message_prefix: str,
    rate_limit: dict[str, Any] | None = None,
    scope_key: str | None = None,
) -> dict[str, Any] | None:
    cached = _reparse_from_local_cache(db, project, key=key, scope_key=scope_key)
    if cached and cached.get("ok"):
        cached["rate_limited_live_fetch"] = data_source == "cache"
        cached["message"] = f"{message_prefix} ({cached.get('screens')} screens)."
        return _attach_fetch_context(cached, data_source=data_source, rate_limit=rate_limit)
    return None


def fetch_figma_file(
    db: Session,
    project: Project,
    *,
    file_key: str | None = None,
    file_url: str | None = None,
    persist_config: bool = True,
    force_live_fetch: bool = False,
) -> dict[str, Any]:
    """Pull a Figma file via REST API when token is configured.

    Without a token, returns a clear non-secret message and does not raise for missing auth
    so callers can fall back to ingest-from-export.
    """
    url_key = parse_figma_file_key(file_url)
    if file_key and url_key and file_key != url_key:
        return {"ok": False, "mode": "blocked", "message": "Figma URL and file key disagree."}
    key = file_key or url_key or project.figma_file_key
    if not key and file_url:
        key = parse_figma_file_key(file_url)
    if not key and project.figma_file_url:
        key = parse_figma_file_key(project.figma_file_url)
    if not key:
        return {
            "ok": False,
            "mode": "blocked",
            "message": "No Figma file_key or URL configured for this project. "
            "Set figma_file_url / figma_file_key via PUT /api/figma/config, then retry.",
            "token": token_status(db, project.id),
        }

    token = resolve_figma_token(db, project.id)
    if not token:
        return {
            "ok": False,
            "mode": "export_only",
            "file_key": key,
            "message": "No universal Figma token configured. Configure it in Figma & Flow "
            "(or set FIGMA_ACCESS_TOKEN in data/config/.env) and retry fetch.",
            "token": token_status(db, project.id),
        }

    if not re.fullmatch(r"[A-Za-z0-9]{10,128}", key):
        return {"ok": False, "mode": "blocked", "message": "Invalid Figma file key."}
    scope_url = file_url if file_url is not None else project.figma_file_url
    node_id = None
    if scope_url and parse_figma_file_key(scope_url) == key:
        raw_node = parse_qs(urlparse(scope_url).query).get("node-id", [None])[0]
        if raw_node:
            if not re.fullmatch(r"\d+[:-]\d+", raw_node):
                return {"ok": False, "mode": "blocked", "message": "Invalid selected Figma node ID."}
            node_id = raw_node.replace("-", ":")
            if node_id in {"0:0", "0:1"}:
                node_id = None
    # Selected-node caches are isolated from full-file caches and from other credentials.
    scope_key = key + ("_node_" + node_id.replace(":", "-") + "_" + hashlib.sha256(token.encode()).hexdigest()[:16] if node_id else "")

    started_ts = time.time()
    set_fetch_progress(
        project.id,
        status="running",
        stage="validating",
        label="Validating Figma URL, token & rate-limit state…",
        percent=10,
        file_key=key,
        scope_node_id=node_id,
        bytes_received=0,
        started_at=started_ts,
    )
    blocked, rl_state = is_live_fetch_blocked(db, project.id, force_live=force_live_fetch)
    if blocked:
        set_fetch_progress(
            project.id,
            status="running",
            stage="cache",
            label="Rate-limit window active; checking cached Figma snapshot…",
            percent=65,
            file_key=key,
            scope_node_id=node_id,
        )
        served = _serve_cached_fetch(
            db,
            project,
            key=key,
            scope_key=scope_key,
            data_source="cache",
            message_prefix="Figma live fetch blocked until rate-limit window ends; served cache",
            rate_limit=rl_state,
        )
        if served:
            return served
        until = rl_state.get("limited_until") or "unknown"
        return _attach_fetch_context(
            {
                "ok": False,
                "mode": "rate_limited",
                "file_key": key,
                "message": (
                    f"Figma API rate-limited until {until}. Use cache or JSON import; retry only when the provider window has passed."
                ),
                "http_status": 429,
                "token": {"configured": True, "source": token_status(db, project.id).get("source")},
            },
            data_source="blocked",
            rate_limit=rl_state,
        )

    lock = file_fetch_lock(key)
    with lock:
        # Recheck after waiting for another fetch, which may have received a 429.
        blocked_again, state_again = is_live_fetch_blocked(db, project.id, force_live=force_live_fetch)
        if blocked_again:
            served = _serve_cached_fetch(db, project, key=key, scope_key=scope_key, data_source="cache",
                message_prefix="Figma provider cooldown active; served matching cache", rate_limit=state_again)
            return served or _attach_fetch_context({"ok": False, "mode": "rate_limited", "file_key": key,
                "http_status": 429, "message": "Figma provider cooldown active; use JSON import or retry after expiry."},
                data_source="blocked", rate_limit=state_again)
        try:
            http = FigmaHttpClient(token)
            if node_id:
                set_fetch_progress(
                    project.id,
                    status="running",
                    stage="downloading",
                    label=f"Downloading selected Figma node {node_id}…",
                    percent=30,
                    file_key=key,
                    scope_node_id=node_id,
                )
                assembled, progress, outcome = fetch_selected_node(
                    http, file_key=key, node_id=node_id, project_slug=project.slug,
                    scope_key=scope_key, data_dir=DATA_DIR, db=db, project_id=project.id,
                    force_live_fetch=force_live_fetch)
            else:
                set_fetch_progress(
                    project.id,
                    status="running",
                    stage="downloading",
                    label=f"Downloading Figma file {key}…",
                    percent=30,
                    file_key=key,
                    scope_node_id=None,
                )
                assembled, progress, outcome = fetch_figma_document(
                http,
                file_key=key,
                project_slug=project.slug,
                data_dir=DATA_DIR,
                db=db,
                project_id=project.id,
                force_live_fetch=force_live_fetch,
            )
        except httpx.HTTPError as exc:
            log.warning("Figma incremental fetch failed file_key=%s: %s", key, type(exc).__name__)
            served = _serve_cached_fetch(
                db,
                project,
                key=key,
                scope_key=scope_key,
                data_source="cache",
                message_prefix="Figma request failed; served cache",
                rate_limit=rate_limit_state(db, project.id),
            )
            if served:
                return served
            return {
                "ok": False,
                "mode": "api_error",
                "file_key": key,
                "message": f"Figma API request failed ({type(exc).__name__}). Check network and retry.",
                "token": {"configured": True, "source": token_status(db, project.id).get("source")},
            }
        except RuntimeError as exc:
            err_msg = str(exc)
            if re.search(r"HTTP 401\b", err_msg):
                return {
                    "ok": False,
                    "mode": "api_error",
                    "file_key": key,
                    "http_status": 401,
                    "message": "Figma rejected the universal token (HTTP 401 — invalid or expired token). Update the universal token and retry.",
                }
            if re.search(r"HTTP 403\b", err_msg):
                return {
                    "ok": False,
                    "mode": "api_error",
                    "file_key": key,
                    "http_status": 403,
                    "message": "Figma denied access to this file (HTTP 403 — universal token lacks permission for this Figma file or is expired).",
                }
            if re.search(r"HTTP 404\b|Selected Figma node not returned", err_msg):
                return {
                    "ok": False,
                    "mode": "api_error",
                    "file_key": key,
                    "http_status": 404,
                    "message": (
                        "Figma file or selected node not found (HTTP 404). "
                        "Verify the Figma URL, file key, node-id, and that the file is accessible to the configured universal token."
                    ),
                }
            if re.search(r"Select an application screen", err_msg):
                return {"ok": False, "mode": "api_error", "file_key": key, "http_status": 400, "message": err_msg}
            m_5xx = re.search(r"HTTP (5\d\d)\b", err_msg)
            if m_5xx:
                code_5xx = int(m_5xx.group(1))
                served = _serve_cached_fetch(
                    db,
                    project,
                    key=key,
                    scope_key=scope_key,
                    data_source="cache",
                    message_prefix=f"Figma upstream error HTTP {code_5xx}; served cached snapshot",
                    rate_limit=rate_limit_state(db, project.id),
                )
                if served:
                    return served
                return {
                    "ok": False,
                    "mode": "api_error",
                    "file_key": key,
                    "http_status": code_5xx,
                    "message": f"Figma API returned server error HTTP {code_5xx}. Existing project data was preserved; retry shortly.",
                    "token": {"configured": True, "source": token_status(db, project.id).get("source")},
                }
            served = _serve_cached_fetch(
                db,
                project,
                key=key,
                scope_key=scope_key,
                data_source="cache",
                message_prefix=str(exc) + "; served cache",
                rate_limit=rate_limit_state(db, project.id),
            )
            if served:
                return served
            return {
                "ok": False,
                "mode": "api_error",
                "file_key": key,
                "message": str(exc),
                "token": {"configured": True, "source": token_status(db, project.id).get("source")},
            }

        rl_now = rate_limit_state(db, project.id)
        if outcome == "rate_limited":
            served = _serve_cached_fetch(
                db,
                project,
                key=key,
                scope_key=scope_key,
                data_source="cache",
                message_prefix="Figma rate-limited during incremental fetch; served cache",
                rate_limit=rl_now,
            )
            if served:
                return _attach_fetch_context(served, data_source="cache", rate_limit=rl_now, progress=progress)
            figma_until = rl_now.get("figma_suggested_until")
            upgrade = rl_now.get("upgrade_link")
            account = cached_figma_account(db, project.id)
            acct = (account or {}).get("email") or (account or {}).get("handle") or "current Figma account"
            return _attach_fetch_context(
                {
                    "ok": False,
                    "mode": "rate_limited",
                    "file_key": key,
                    "http_status": 429,
                    "message": (
                        f"Figma provider rate limit reached for {acct} "
                        f"(plan {rl_now.get('plan_tier') or 'unknown'}, seat type "
                        f"{rl_now.get('rate_limit_type') or 'unknown'}). "
                        "Provider budgets depend on the owning plan and seat — this portal uses "
                        "one scoped node GET or full-file GET + cache. Serve cache / Ingest JSON, or upgrade seat. "
                        "Docs: https://developers.figma.com/docs/rest-api/rate-limits/"
                        + (f" · Retry-After until {figma_until}" if figma_until else "")
                        + (f" · Upgrade: {upgrade}" if upgrade else "")
                    ),
                    "token": {"configured": True, "source": token_status(db, project.id).get("source")},
                    "account": account,
                    "upgrade_link": upgrade,
                },
                data_source="rate_limited",
                rate_limit=rl_now,
                progress=progress,
            )

        if outcome == "live_shallow":
            return _attach_fetch_context({
                "ok": False, "mode": "partial_snapshot", "file_key": key,
                "message": "Figma returned an incomplete snapshot; existing project data has not been superseded. Use a complete export or retry after the cooldown.",
            }, data_source="blocked", rate_limit=rl_now, progress=progress)

        if outcome == "not_modified" or assembled is None:
            meta = load_file_meta(meta_path_for(project.slug, scope_key, DATA_DIR))
            raw_path_text = meta.get("assembled_raw_path")
            if raw_path_text:
                raw_path = Path(str(raw_path_text))
                if raw_path.is_file():
                    assembled = json.loads(raw_path.read_text(encoding="utf-8"))
            if assembled is None:
                served = _serve_cached_fetch(
                    db,
                    project,
                    key=key,
                    scope_key=scope_key,
                    data_source="cache",
                    message_prefix="Figma file unchanged; served cache",
                    rate_limit=rl_now,
                )
                if served:
                    return _attach_fetch_context(served, data_source="cache", rate_limit=rl_now, progress=progress)

        assert assembled is not None
        raw = json.dumps(assembled, ensure_ascii=False).encode("utf-8")
        source_hash = _sha256_bytes(raw)
        set_fetch_progress(
            project.id,
            status="running",
            stage="parsing",
            label="Parsing screens, elements, annotations & navigation routes…",
            percent=65,
            file_key=key,
            scope_node_id=node_id,
            bytes_received=len(raw),
        )
        dest_dir = DATA_DIR / "figma" / project.slug
        dest_dir.mkdir(parents=True, exist_ok=True)
        raw_dest = dest_dir / f"figma_raw_{scope_key}.{source_hash[:12]}.json"
        if not raw_dest.exists():
            raw_dest.write_bytes(raw)

        meta_file = meta_path_for(project.slug, scope_key, DATA_DIR)
        meta = load_file_meta(meta_file)
        meta["assembled_raw_path"] = str(raw_dest)
        save_file_meta(meta_file, meta)

        normalized = normalize_figma_api_file(assembled, file_key=key)
        scope_validation = normalized.get("scopeValidation") or (
            (normalized.get("applicationFlow") or {}).get("summary") or {}
        ).get("scopeValidation")
        note = (
            "fetch:figma_shallow_fallback"
            if outcome == "live_shallow"
            else "fetch:figma_incremental"
        )
        set_fetch_progress(
            project.id,
            status="running",
            stage="archiving",
            label="Archiving normalized Figma snapshot…",
            percent=78,
            file_key=key,
            scope_node_id=node_id,
            bytes_received=len(raw),
        )
        if persist_config:
            if file_url:
                project.figma_file_url = file_url.strip() or project.figma_file_url
            project.figma_file_key = key
            db.commit()
            db.refresh(project)
        result = _archive_normalized_fetch(
            db,
            project,
            key=key,
            normalized=normalized,
            source_hash=source_hash,
            version_hint=str(assembled.get("version") or ""),
            http_status=200,
            response_bytes=len(raw),
            source_note=note,
            scope_node_id=node_id,
        )
        if isinstance(scope_validation, dict):
            result["scope_validation"] = scope_validation
            if scope_validation.get("status") == "navigation_only_scope":
                result["mode"] = "navigation_only_scope"
                result["message"] = scope_validation.get("warning") or result.get("message")
        if outcome == "live_shallow" and result.get("ok"):
            screens_n = result.get("screens")
            result["message"] = (
                f"{result.get('message') or 'Figma shallow inventory saved'} "
                f"· Starter /nodes quota hit mid-fetch; kept depth-2 screen inventory"
                f"{f' ({screens_n} screens)' if screens_n is not None else ''}. "
                "Re-Fetch later or Ingest a full JSON export for deep elements/locators."
            )
            result["mode"] = "live_shallow"
        data_src = (
            "cache"
            if outcome == "not_modified"
            else ("live_shallow" if outcome == "live_shallow" else "live")
        )
        return _attach_fetch_context(result, data_source=data_src, rate_limit=rl_now, progress=progress)
