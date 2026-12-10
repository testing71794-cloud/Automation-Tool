"""Global AI configuration (ai_settings): provider keys (encrypted), model, fallback, module toggles."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import AiSetting
from app.services.ai.keystore import decrypt_secret, encrypt_secret, mask_secret

AUTO_MODEL = "auto"

# Module key -> label. Every AI call site declares one of these; each can be disabled independently.
AI_MODULES: dict[str, str] = {
    "dfd_analysis": "DFD image/PDF analysis",
    "qa_suggestions": "QA clarification suggestions",
    "test_case_review": "Test case review & coverage gaps",
    "script_review": "Script semantic validation",
    "failure_analysis": "Automation failure root-cause analysis",
    "report_summary": "Report summaries",
    "locator_mismatch": "Locator mismatch explanation (explain only)",
    "navigation_analysis": "Unresolved navigation path analysis (planned)",
    "kb_improvement": "Knowledge base improvement suggestions (planned)",
    "assistant": "Contextual portal assistance (Explain Issue)",
}

SECRET_KEYS = {"cursor_api_key", "gemini_api_key"}


def _row(db: Session, key: str) -> AiSetting | None:
    return db.scalar(select(AiSetting).where(AiSetting.key == key))


def _get(db: Session, key: str) -> str | None:
    row = _row(db, key)
    return row.value if row else None


def _set(db: Session, key: str, value: str | None, actor: str | None) -> None:
    row = _row(db, key)
    if row is None:
        row = AiSetting(key=key, is_secret=key in SECRET_KEYS)
        db.add(row)
    row.value = value
    row.updated_by = actor


def provider_key(db: Session, provider: str) -> tuple[str | None, str]:
    """Return (key, source) — stored encrypted key first, then environment. Never log the key."""
    stored = decrypt_secret(_get(db, f"{provider}_api_key"))
    if stored:
        return stored, "portal_settings"
    env = (getattr(settings, f"{provider}_api_key", None) or "").strip()
    if env:
        return env, "environment"
    return None, "none"


def save_provider_key(db: Session, provider: str, value: str, actor: str | None) -> None:
    if provider not in ("cursor", "gemini"):
        raise ValueError("provider must be cursor or gemini")
    text = (value or "").strip()
    if len(text) < 8 or any(c.isspace() for c in text):
        raise ValueError("API key looks invalid (empty, too short or contains whitespace).")
    _set(db, f"{provider}_api_key", encrypt_secret(text), actor)
    db.commit()


def clear_provider_key(db: Session, provider: str, actor: str | None) -> None:
    row = _row(db, f"{provider}_api_key")
    if row is not None:
        db.delete(row)
        db.commit()


def _bool(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def modules_state(db: Session) -> dict[str, bool]:
    try:
        stored = json.loads(_get(db, "modules") or "{}")
    except json.JSONDecodeError:
        stored = {}
    return {k: bool(stored.get(k, True)) for k in AI_MODULES}


def get_config(db: Session) -> dict[str, Any]:
    return {
        "ai_enabled": _bool(_get(db, "ai_enabled"), True),
        "cursor_model": _get(db, "cursor_model") or settings.cursor_model or AUTO_MODEL,
        "gemini_fallback_enabled": _bool(_get(db, "gemini_fallback_enabled"), True),
        "modules": modules_state(db),
    }


def update_config(db: Session, payload: dict[str, Any], actor: str | None) -> dict[str, Any]:
    if "ai_enabled" in payload:
        _set(db, "ai_enabled", "true" if payload["ai_enabled"] else "false", actor)
    if "cursor_model" in payload:
        model = str(payload["cursor_model"] or AUTO_MODEL).strip()
        if not model or len(model) > 128 or any(c.isspace() for c in model):
            raise ValueError("Invalid model id")
        _set(db, "cursor_model", model, actor)
    if "gemini_fallback_enabled" in payload:
        _set(db, "gemini_fallback_enabled", "true" if payload["gemini_fallback_enabled"] else "false", actor)
    if isinstance(payload.get("modules"), dict):
        current = modules_state(db)
        for k, v in payload["modules"].items():
            if k not in AI_MODULES:
                raise ValueError(f"Unknown AI module: {k}")
            current[k] = bool(v)
        _set(db, "modules", json.dumps(current), actor)
    db.commit()
    return get_config(db)


def public_config(db: Session) -> dict[str, Any]:
    """Masked view safe for any authenticated user (never the raw key)."""
    cfg = get_config(db)
    cursor_key, cursor_src = provider_key(db, "cursor")
    gemini_key, gemini_src = provider_key(db, "gemini")
    return {
        **cfg,
        "active_provider": "gemini",
        "gemini_only": True,
        "module_labels": AI_MODULES,
        "cursor": {"configured": bool(cursor_key), "key_masked": mask_secret(cursor_key), "key_source": cursor_src, "deprecated": True},
        "gemini": {
            "configured": bool(gemini_key),
            "key_masked": mask_secret(gemini_key),
            "key_source": gemini_src,
            "model": settings.gemini_model,
        },
        "processing_priority": PROCESSING_PRIORITY,
    }


def module_availability(db: Session, module: str) -> dict[str, Any]:
    """Whether contextual AI buttons for a module should be enabled, with a clear reason (Gemini-only runtime)."""
    cfg = get_config(db)
    cursor_ok = bool(provider_key(db, "cursor")[0])
    gemini_ok = cfg["gemini_fallback_enabled"] and bool(provider_key(db, "gemini")[0])
    if module not in AI_MODULES:
        return {"module": module, "available": False, "reason": "Unknown AI module"}
    if not cfg["ai_enabled"]:
        return {"module": module, "available": False, "reason": "AI is disabled in Settings → AI Configuration"}
    if not cfg["modules"].get(module, True):
        return {"module": module, "available": False, "reason": f"AI is disabled for '{AI_MODULES[module]}'"}
    if not gemini_ok and not cursor_ok:
        return {
            "module": module,
            "available": False,
            "reason": "No AI provider configured — configure a Gemini API key in Settings → AI Configuration.",
        }
    return {
        "module": module,
        "available": True,
        "reason": None,
        "providers": [p for p, ok in (("gemini", gemini_ok), ("cursor", cursor_ok)) if ok],
    }


PROCESSING_PRIORITY = [
    {"rank": 1, "source": "deterministic", "label": "Deterministic logic"},
    {"rank": 2, "source": "approved_kb", "label": "Approved knowledge base rules"},
    {"rank": 3, "source": "figma_dfd", "label": "Figma + approved DFD"},
    {"rank": 4, "source": "previous_qa", "label": "Previous approved QA answers"},
    {"rank": 5, "source": "gemini_ai", "label": "Gemini AI (portal runtime provider)"},
    {"rank": 6, "source": "manual_qa", "label": "Manual QA clarification"},
]
