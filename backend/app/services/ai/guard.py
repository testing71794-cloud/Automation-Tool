"""Isolation and locator-fabrication guards for runtime AI.

* Inputs: only compact, explicit analysis JSON — never repo source paths, the DB, credentials or
  other projects. Payloads containing secrets/paths are rejected before any provider call.
* Outputs: AI may never introduce locators. Any locator-like field must reference a value that
  already exists in the project's Figma-derived locator set, otherwise the output is rejected.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable

from app.config import settings
from app.services.ai.errors import AiIsolationError, AiOutputInvalid

REPO_ROOT = Path(__file__).resolve().parents[4]

_SECRET_PATTERNS = [
    re.compile(r"\bcrsr_[A-Za-z0-9]{16,}"),
    re.compile(r"\bkey_[A-Za-z0-9]{32,}"),
    re.compile(r"\bfigd_[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bfernet:[A-Za-z0-9_\-=]{20,}"),
]
_FORBIDDEN_KEYS = {"storage_path", "export_path", "script_path", "file_path", "password", "password_hash",
                   "api_key", "token", "access_token", "secret", "session_cookie", "database_url"}
LOCATOR_KEYS = {"locator", "locator_id", "locator_value", "xpath", "accessibility_id", "resource_id",
                "test_id", "testid", "selector", "ios_predicate", "class_chain"}


def _walk(value: Any, path: str = "$"):
    if isinstance(value, dict):
        for k, v in value.items():
            yield path, str(k), v
            yield from _walk(v, f"{path}.{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _walk(v, f"{path}[{i}]")


def assert_safe_payload(payload: Any, *, known_secrets: Iterable[str] = ()) -> str:
    """Serialize and validate an AI input payload; returns compact JSON or raises AiIsolationError."""
    for path, key, _ in _walk(payload):
        if key.lower() in _FORBIDDEN_KEYS:
            raise AiIsolationError(f"AI payload field '{key}' at {path} is not allowed (paths/credentials).")
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    for pat in _SECRET_PATTERNS:
        if pat.search(text):
            raise AiIsolationError("AI payload contains a credential-like value; request blocked.")
    for secret in known_secrets:
        if secret and len(secret) >= 8 and secret in text:
            raise AiIsolationError("AI payload contains a configured credential; request blocked.")
    low = text.lower().replace("\\\\", "/").replace("\\", "/")
    forbidden_paths = {str(REPO_ROOT).lower().replace("\\", "/"), "portal.db", "config/.env", "ai_secret.key"}
    try:
        forbidden_paths.add(str(settings.config_dir).lower().replace("\\", "/"))
    except Exception:  # noqa: BLE001
        pass
    for frag in forbidden_paths:
        if frag and frag in low:
            raise AiIsolationError("AI payload references repository/database/config paths; request blocked.")
    if len(text.encode("utf-8")) > settings.ai_max_input_kb * 1024:
        raise AiIsolationError(f"AI payload exceeds {settings.ai_max_input_kb} KB; compact the input.")
    return text


def scrub_text(text: str | None, limit: int = 4000) -> str:
    """Remove repo/config/DB paths and credential-like values from logs or scripts before analysis."""
    out = str(text or "")
    roots = {str(REPO_ROOT), str(REPO_ROOT).replace("\\", "/"), str(REPO_ROOT).replace("\\", "\\\\")}
    try:
        cfg = str(settings.config_dir)
        roots |= {cfg, cfg.replace("\\", "/"), cfg.replace("\\", "\\\\")}
    except Exception:  # noqa: BLE001
        pass
    for root in sorted(roots, key=len, reverse=True):
        if root:
            out = re.sub(re.escape(root), "<workspace>", out, flags=re.IGNORECASE)
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[redacted]", out)
    out = re.sub(r"portal\.db|ai_secret\.key|config[\\/]+\.env", "<redacted>", out, flags=re.IGNORECASE)
    return out[-limit:] if len(out) > limit else out


def reject_fabricated_locators(data: Any, allowed_values: Iterable[str] | None) -> None:
    """Reject AI output that proposes any locator not already defined by Figma for this project."""
    allowed = {str(v) for v in (allowed_values or []) if v}
    for path, key, value in _walk(data):
        if key.lower() in LOCATOR_KEYS and value not in (None, "", [], {}):
            values = value if isinstance(value, list) else [value]
            for v in values:
                if not isinstance(v, str) or v not in allowed:
                    raise AiOutputInvalid(
                        f"AI output proposed a locator at {path}.{key} that is not a Figma-defined locator; "
                        "AI never creates or replaces locators."
                    )
