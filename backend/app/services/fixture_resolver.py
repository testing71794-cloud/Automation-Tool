"""Reusable fixture resolution and preflight inspection (zero hardcoded secrets).

Resolution priority (strict):
  1. Explicit process environment variables (FIXTURE_*)
  2. Project-scoped AppConfig (`qa_fixtures` JSON, optional secret decryption)
  3. Local gitignored fixture config (`data/config/auth_fixtures.local.json`)
  4. Approved safe synthetic validation data (non-registered negative/signup inputs only)

Never hardcodes passwords/credentials, never invents registered accounts, and never exposes
resolved secrets in logs, preflight summaries, or error messages.
"""
from __future__ import annotations

import ast
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import AppConfig

_FIXTURE_RE = re.compile(r"\bFIXTURE_[A-Z0-9_]+\b")
_SECRET_KEYS = frozenset({"FIXTURE_VALID_PASSWORD", "FIXTURE_INVALID_PASSWORD"})
_SYNTHETIC_SAFE_KEYS = frozenset(
    {
        "FIXTURE_SIGNUP_EMAIL",
        "FIXTURE_INVALID_PASSWORD",
    }
)


def _load_local_fixture_file(path: Path | None = None) -> dict[str, Any]:
    target = path or (settings.config_dir / "auth_fixtures.local.json")
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _load_project_fixture_config(db: Session | None, project_id: int | None) -> dict[str, Any]:
    if db is None or project_id is None:
        return {}
    row = db.scalar(
        select(AppConfig).where(
            AppConfig.project_id == project_id,
            AppConfig.key == "qa_fixtures",
        )
    )
    if row is None or not row.value:
        return {}
    try:
        data = json.loads(row.value)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


_SIGNUP_TS_LOCK = threading.Lock()
_LAST_SIGNUP_EPOCH_MS = 0


def _next_epoch_ms_suffix() -> str:
    global _LAST_SIGNUP_EPOCH_MS
    with _SIGNUP_TS_LOCK:
        now_ms = int(time.time() * 1000)
        if now_ms <= _LAST_SIGNUP_EPOCH_MS:
            now_ms = _LAST_SIGNUP_EPOCH_MS + 1
        _LAST_SIGNUP_EPOCH_MS = now_ms
        return str(now_ms)


def _signup_token(raw: str | None, *, max_len: int = 8) -> str:
    """Alphanumeric token fragment for email uniqueness (device / run / case)."""
    cleaned = re.sub(r"[^a-zA-Z0-9]", "", str(raw or "").lower())
    if not cleaned:
        return "x" * min(max_len, 1)
    return cleaned[-max_len:] if len(cleaned) > max_len else cleaned


def build_unique_signup_suffix(
    *,
    device_udid: str | None = None,
    run_id: str | None = None,
    case_id: str | None = None,
) -> str:
    """Build a collision-resistant signup suffix for parallel Android/iOS/retries.

    Combines device + run + case + epoch-ms + UUID so concurrent workers never share
    the same synthetic email while preserving the approved domain via the template.
    """
    device = _signup_token(device_udid if device_udid is not None else os.getenv("MAP_DEVICE_UDID"), max_len=8)
    run = _signup_token(run_id if run_id is not None else os.getenv("MAP_RUN_ID"), max_len=8)
    case = _signup_token(case_id if case_id is not None else os.getenv("MAP_CASE_ID"), max_len=10)
    epoch = _next_epoch_ms_suffix()
    uniq = uuid.uuid4().hex[:10]
    return f"{device}.{run}.{case}.{epoch}.{uniq}"


def format_synthetic_signup_email(
    template: str | None = None,
    *,
    device_udid: str | None = None,
    run_id: str | None = None,
    case_id: str | None = None,
) -> str:
    """Format a unique synthetic signup email, preserving the approved domain/template."""
    suffix = build_unique_signup_suffix(device_udid=device_udid, run_id=run_id, case_id=case_id)
    tmpl = str(template or "").strip() or "appium.signup.{suffix}@yopmail.com"
    if "{suffix}" in tmpl:
        return tmpl.replace("{suffix}", suffix)
    local_part, _, domain = tmpl.partition("@")
    if local_part and domain:
        return f"{local_part}.{suffix}@{domain}"
    return f"appium.signup.{suffix}@yopmail.com"


def _synthetic_value_for(
    key: str,
    *,
    local_cfg: dict[str, Any] | None = None,
    project_cfg: dict[str, Any] | None = None,
) -> tuple[str | None, str | None]:
    """Return (value, source_label) for safe synthetic validation inputs when approved."""
    signup_cfg = (local_cfg or {}).get("signup") if isinstance((local_cfg or {}).get("signup"), dict) else {}
    proj_signup = (project_cfg or {}).get("signup") if isinstance((project_cfg or {}).get("signup"), dict) else {}
    if key == "FIXTURE_SIGNUP_EMAIL":
        tmpl = str(
            proj_signup.get("email_template")
            or signup_cfg.get("email_template")
            or "appium.signup.{suffix}@yopmail.com"
        ).strip()
        return format_synthetic_signup_email(tmpl), "synthetic_approved"
    if key == "FIXTURE_INVALID_PASSWORD":
        return "WrongPass!999", "synthetic_approved"
    return None, None


def _unregistered_email_from_template(local_cfg: dict[str, Any], project_cfg: dict[str, Any]) -> str | None:
    """Build an unregistered email from an approved QA template (never a registered account)."""
    login_cfg = local_cfg.get("login") if isinstance(local_cfg.get("login"), dict) else {}
    proj_login = project_cfg.get("login") if isinstance(project_cfg.get("login"), dict) else {}
    tmpl = str(
        proj_login.get("unregistered_email_template")
        or project_cfg.get("unregistered_email_template")
        or login_cfg.get("unregistered_email_template")
        or local_cfg.get("unregistered_email_template")
        or ""
    ).strip()
    if not tmpl:
        return None
    suffix = uuid.uuid4().hex[:10]
    if "{suffix}" in tmpl:
        return tmpl.replace("{suffix}", suffix)
    local_part, _, domain = tmpl.partition("@")
    if local_part and domain:
        # Pattern like nitesh(randomtext)@yopmail.com → nitesh.<suffix>@yopmail.com
        return f"{local_part}.{suffix}@{domain}"
    return None


def resolve_fixture_values(
    db: Session | None = None,
    project_id: int | None = None,
    required_keys: list[str] | set[str] | None = None,
    *,
    allow_synthetic_validation: bool | None = None,
    local_config_path: Path | None = None,
    environ: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Resolve required FIXTURE_* values without exposing secrets in metadata.

    Returns:
      - resolved_env: dict[str, str] (secret-bearing; pass to subprocess env only, never log)
      - sources: dict[str, str] (env | project_config | local_fixture_config | synthetic_approved | missing)
      - missing: list[str]
    """
    env_map = environ if environ is not None else os.environ
    keys = sorted({str(k).strip() for k in (required_keys or []) if str(k).strip()})
    proj_cfg = _load_project_fixture_config(db, project_id)
    local_cfg = _load_local_fixture_file(local_config_path)

    if allow_synthetic_validation is None:
        raw_syn = env_map.get("MAP_ALLOW_SYNTHETIC_FIXTURES")
        if raw_syn is not None and str(raw_syn).strip() != "":
            allow_synthetic = str(raw_syn).strip().lower() in {"1", "true", "yes", "on"}
        elif "allow_synthetic_validation" in proj_cfg:
            allow_synthetic = bool(proj_cfg.get("allow_synthetic_validation"))
        else:
            allow_synthetic = True
    else:
        allow_synthetic = bool(allow_synthetic_validation)

    login_cfg = local_cfg.get("login") if isinstance(local_cfg.get("login"), dict) else {}
    signup_cfg = local_cfg.get("signup") if isinstance(local_cfg.get("signup"), dict) else {}
    proj_login = proj_cfg.get("login") if isinstance(proj_cfg.get("login"), dict) else {}

    def _from_local_cfg(key: str) -> str | None:
        if key in local_cfg and isinstance(local_cfg[key], str) and local_cfg[key].strip():
            return local_cfg[key].strip()
        if key in {"FIXTURE_EXISTING_EMAIL", "FIXTURE_VALID_EMAIL"}:
            val = str(login_cfg.get("email") or "").strip()
            return val or None
        if key == "FIXTURE_VALID_PASSWORD":
            val = str(login_cfg.get("password") or signup_cfg.get("password") or "").strip()
            return val or None
        if key == "FIXTURE_INVALID_PASSWORD":
            val = str(login_cfg.get("invalid_password") or "").strip()
            return val or None
        if key == "FIXTURE_UNREGISTERED_EMAIL":
            val = str(login_cfg.get("unregistered_email") or "").strip()
            return val or None
        return None

    def _from_project_cfg(key: str) -> str | None:
        val = proj_cfg.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if key in {"FIXTURE_EXISTING_EMAIL", "FIXTURE_VALID_EMAIL"}:
            v = str(proj_login.get("email") or "").strip()
            return v or None
        if key == "FIXTURE_VALID_PASSWORD":
            v = str(proj_login.get("password") or "").strip()
            return v or None
        return None

    resolved_env: dict[str, str] = {}
    sources: dict[str, str] = {}
    missing: list[str] = []

    for key in keys:
        env_val = (env_map.get(key) or "").strip()
        if env_val:
            resolved_env[key] = env_val
            sources[key] = "env"
            continue
        proj_val = _from_project_cfg(key)
        if proj_val:
            resolved_env[key] = proj_val
            sources[key] = "project_config"
            continue
        loc_val = _from_local_cfg(key)
        if loc_val:
            resolved_env[key] = loc_val
            sources[key] = "local_fixture_config"
            continue
        if key == "FIXTURE_UNREGISTERED_EMAIL":
            tmpl_val = _unregistered_email_from_template(local_cfg, proj_cfg)
            if tmpl_val:
                resolved_env[key] = tmpl_val
                sources[key] = "local_fixture_template"
                continue
        if allow_synthetic and key in _SYNTHETIC_SAFE_KEYS:
            syn_val, syn_src = _synthetic_value_for(key, local_cfg=local_cfg, project_cfg=proj_cfg)
            if syn_val:
                resolved_env[key] = syn_val
                sources[key] = syn_src or "synthetic_approved"
                continue
        sources[key] = "missing"
        missing.append(key)

    # Also pass signup template to runtime helper when present so fresh signup emails never collide
    signup_tmpl = str(
        (proj_cfg.get("signup") or {}).get("email_template")
        or signup_cfg.get("email_template")
        or ""
    ).strip()
    if signup_tmpl and not (env_map.get("MAP_SIGNUP_EMAIL_TEMPLATE") or "").strip():
        resolved_env["MAP_SIGNUP_EMAIL_TEMPLATE"] = signup_tmpl

    return {
        "resolved_env": resolved_env,
        "sources": sources,
        "missing": missing,
    }


def extract_script_fixture_dependencies(script_path: Path) -> list[str]:
    """Inspect a generated script file for all required FIXTURE_* keys (never misses runtime vars)."""
    if not script_path.is_file():
        return []
    try:
        source = script_path.read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001
        return []
    found = set(_FIXTURE_RE.findall(source))
    try:
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for m in _FIXTURE_RE.findall(node.value):
                    found.add(m)
    except SyntaxError:
        pass
    return sorted(found)


def preflight_script_fixtures(
    db: Session | None,
    project_id: int | None,
    script_items: list[dict[str, Any]],
    *,
    allow_synthetic_validation: bool | None = None,
    local_config_path: Path | None = None,
    environ: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Preflight ALL fixture dependencies across selected scripts and return structured diagnostics."""
    cases_by_fixture: dict[str, list[str]] = {}
    all_keys: set[str] = set()
    for item in script_items:
        cid = str(item.get("case_id") or "")
        fp = item.get("file_path")
        if not fp:
            continue
        deps = extract_script_fixture_dependencies(Path(fp))
        for dep in deps:
            all_keys.add(dep)
            if cid:
                cases_by_fixture.setdefault(dep, []).append(cid)

    res = resolve_fixture_values(
        db,
        project_id,
        sorted(all_keys),
        allow_synthetic_validation=allow_synthetic_validation,
        local_config_path=local_config_path,
        environ=environ,
    )
    missing_details = [
        {
            "fixture": key,
            "affected_case_count": len(cases_by_fixture.get(key, [])),
            "affected_case_ids": sorted(set(cases_by_fixture.get(key, []))),
            "is_secret": key in _SECRET_KEYS,
            "action": (
                f"Configure '{key}' in environment, Project QA Fixtures, or data/config/auth_fixtures.local.json"
            ),
        }
        for key in res["missing"]
    ]
    return {
        "ok": len(res["missing"]) == 0,
        "required_fixtures": sorted(all_keys),
        "sources": res["sources"],
        "missing_fixtures": res["missing"],
        "missing_details": missing_details,
        "cases_by_fixture": {k: sorted(set(v)) for k, v in sorted(cases_by_fixture.items())},
        "resolved_env": res["resolved_env"],
    }


def redact_fixture_values(text: str | None, resolved_env: dict[str, str] | None) -> str:
    """Redact any resolved credential/secret values from logs or messages."""
    out = str(text or "")
    if not out or not resolved_env:
        return out
    for k, v in resolved_env.items():
        if not v or len(v) < 3:
            continue
        if k in _SECRET_KEYS or "PASSWORD" in k or "SECRET" in k or "TOKEN" in k:
            out = out.replace(v, "***REDACTED***")
    return out
