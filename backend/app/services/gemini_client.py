"""Gemini REST client — optional fallback provider behind ``app.services.ai`` (Cursor is primary).

Used only where deterministic processing cannot work. The API key is sent in a header, never in URLs, logs, responses or the database.
Token usage is taken from Gemini's ``usageMetadata`` — never estimated.
"""
from __future__ import annotations

import base64
import json
import re
from typing import Any

import httpx

from app.config import settings

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_INLINE_LIMIT_BYTES = 15 * 1024 * 1024
_RETRY_STATUSES = {404, 429, 500, 502, 503, 504}


class GeminiUnavailable(RuntimeError):
    """Gemini is not configured (no key) — callers must report this honestly, not fabricate output."""


class GeminiError(RuntimeError):
    pass


def _models() -> list[str]:
    models = [settings.gemini_model.strip()] if settings.gemini_model else []
    for m in (settings.gemini_fallback_models or "").split(","):
        m = m.strip()
        if m and m not in models:
            models.append(m)
    return models


def gemini_status() -> dict[str, Any]:
    return {
        "provider": "gemini",
        "configured": bool((settings.gemini_api_key or "").strip()),
        "model": settings.gemini_model,
        "fallback_models": _models()[1:],
    }


def _extract_json(text: str) -> Any:
    text = (text or "").strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    return json.loads(text)


def generate_json(
    prompt: str,
    *,
    inline_file: tuple[bytes, str] | None = None,
    temperature: float = 0.1,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Call Gemini and parse a JSON response. Returns data + model + real token usage."""
    key = (api_key or settings.gemini_api_key or "").strip()
    if not key:
        raise GeminiUnavailable("Gemini is not configured (set GEMINI_API_KEY in data/config/.env).")
    parts: list[dict[str, Any]] = [{"text": prompt}]
    if inline_file is not None:
        data, mime = inline_file
        if len(data) > _INLINE_LIMIT_BYTES:
            raise GeminiError("File is too large for inline Gemini analysis (limit 15 MB).")
        parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode("ascii")}})
    body = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
    }
    last_error = "no Gemini model configured"
    for model in _models():
        try:
            resp = httpx.post(
                _ENDPOINT.format(model=model),
                json=body,
                headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                timeout=settings.gemini_timeout_s,
            )
        except httpx.HTTPError as exc:
            last_error = f"{model}: network error ({type(exc).__name__})"
            continue
        if resp.status_code in _RETRY_STATUSES:
            last_error = f"{model}: HTTP {resp.status_code}"
            continue
        if resp.status_code != 200:
            raise GeminiError(f"Gemini request failed ({model}: HTTP {resp.status_code}).")
        payload = resp.json()
        usage = payload.get("usageMetadata") or {}
        candidates = payload.get("candidates") or []
        text = ""
        if candidates:
            text = "".join(p.get("text", "") for p in (candidates[0].get("content") or {}).get("parts") or [])
        try:
            data = _extract_json(text)
        except (json.JSONDecodeError, TypeError) as exc:
            raise GeminiError(f"Gemini returned non-JSON output ({model}).") from exc
        return {
            "data": data,
            "model": model,
            "tokens_in": int(usage.get("promptTokenCount") or 0),
            "tokens_out": int(usage.get("candidatesTokenCount") or 0),
            "tokens_total": int(usage.get("totalTokenCount") or 0),
        }
    raise GeminiError(f"Gemini unavailable after model fallback ({last_error}).")
