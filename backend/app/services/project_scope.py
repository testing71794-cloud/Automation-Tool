"""Project-specific generation scope (include/exclude) without hardcoded product rules.

Sense-only filtering is expressed as a named preset applied through project config —
other applications use their own presets or custom patterns. Excluded screens are soft-
removed with an explicit reason; source Figma records are never deleted.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AppConfig, Screen
from app.models.removal_filter import INCLUDE_REMOVED
from app.services.screen_removal import remove_screens, restore_screens

SCOPE_CONFIG_KEY = "project_scope_config"
SCOPE_REASON_PREFIX = "scope_exclude:"

# Named presets — selected by config, never hard-wired into generation engines.
SCOPE_PRESETS: dict[str, dict[str, Any]] = {
    "all_imported": {
        "label": "All imported screens",
        "description": "No include/exclude filters — every imported screen stays in generation scope.",
        "include_name_regex": [],
        "exclude_name_regex": [],
        "include_page_regex": [],
        "exclude_page_regex": [],
        "include_code_prefixes": [],
        "exclude_code_prefixes": [],
        "soft_exclude": True,
    },
    "sprocket_sense_poc": {
        "label": "HP Sprocket Sense — initial POC (Splash→auth/Home)",
        "description": (
            "Include Sense splash, onboarding 1–4, sign-up/login/forgot-password and Home. "
            "Exclude regular Sprocket, obsolete designs, unrelated printers, non-release features."
        ),
        "include_name_regex": [
            r"(?i)\bON_0?1",  # splash family
            r"(?i)\bON_0?6",  # onboarding 1–4 / get started
            r"(?i)\bON_0?2",  # sign up
            r"(?i)\bON_0?3",  # login
            r"(?i)\bON_0?4",  # forgot password
            r"(?i)\bON_0?5",  # auth variants
            r"(?i)\bMS_0?7",  # Home
            r"(?i)\bsplash\b",
            r"(?i)sign\s*up",
            r"(?i)\blog\s*in\b",
            r"(?i)forgot\s*password",
            r"(?i)\bhome\b",
            r"(?i)get\s*started",
            r"(?i)onboarding",
        ],
        "exclude_name_regex": [
            r"(?i)hp\s*600",
            r"(?i)obsolete",
            r"(?i)deprecated",
            r"(?i)coming\s*soon",
            r"(?i)non[- ]?release",
            r"(?i)printer\s*setup",
            r"(?i)firmware",
            r"(?i)bluetooth",
            r"(?i)\bmoments\b",
        ],
        "include_page_regex": [],
        "exclude_page_regex": [
            r"(?i)hp\s*600",
            r"(?i)obsolete",
            r"(?i)archive",
        ],
        "include_code_prefixes": [
            "ON_01",
            "ON_02",
            "ON_03",
            "ON_04",
            "ON_05",
            "ON_06",
            "MS_07",
        ],
        "exclude_code_prefixes": ["HP600", "DE_", "HM_", "CR_", "PR_"],
        "soft_exclude": True,
        "module_overrides": {},
    },
}


def list_presets() -> list[dict[str, Any]]:
    return [
        {"id": key, "label": val["label"], "description": val.get("description")}
        for key, val in SCOPE_PRESETS.items()
    ]


def default_scope_config() -> dict[str, Any]:
    base = dict(SCOPE_PRESETS["all_imported"])
    base["preset"] = "all_imported"
    base["enabled"] = False
    return base


def get_scope_config(db: Session, project_id: int) -> dict[str, Any]:
    row = db.scalar(
        select(AppConfig).where(AppConfig.project_id == project_id, AppConfig.key == SCOPE_CONFIG_KEY)
    )
    if not row or not row.value:
        return default_scope_config()
    try:
        data = json.loads(row.value)
    except Exception:
        return default_scope_config()
    if not isinstance(data, dict):
        return default_scope_config()
    out = default_scope_config()
    out.update(data)
    return out


def save_scope_config(db: Session, project_id: int, config: dict[str, Any]) -> dict[str, Any]:
    preset = str(config.get("preset") or "").strip()
    if preset and preset in SCOPE_PRESETS and config.get("use_preset_defaults"):
        merged = dict(SCOPE_PRESETS[preset])
        merged["preset"] = preset
        merged["enabled"] = bool(config.get("enabled", True))
        if isinstance(config.get("module_overrides"), dict):
            merged["module_overrides"] = config["module_overrides"]
        config = merged
    else:
        config = {**default_scope_config(), **config}
        if preset:
            config["preset"] = preset

    payload = json.dumps(config, ensure_ascii=False)
    row = db.scalar(
        select(AppConfig).where(AppConfig.project_id == project_id, AppConfig.key == SCOPE_CONFIG_KEY)
    )
    if row:
        row.value = payload
        row.updated_at = datetime.now(timezone.utc)
    else:
        db.add(AppConfig(project_id=project_id, key=SCOPE_CONFIG_KEY, value=payload))
    db.commit()
    return get_scope_config(db, project_id)


def _compile_patterns(patterns: list[str] | None) -> list[re.Pattern[str]]:
    out: list[re.Pattern[str]] = []
    for raw in patterns or []:
        try:
            out.append(re.compile(str(raw)))
        except re.error:
            continue
    return out


def _page_name(screen: Screen) -> str:
    try:
        fp = json.loads(screen.fingerprint or "{}")
    except Exception:
        fp = {}
    if isinstance(fp, dict) and isinstance(fp.get("page_name"), str):
        return fp["page_name"]
    return ""


def evaluate_screen(screen: Screen, config: dict[str, Any]) -> dict[str, Any]:
    """Return in_scope / out_of_scope decision with reason. Never invents connections."""
    if not config.get("enabled"):
        return {
            "screen_id": screen.id,
            "screen_code": screen.screen_code,
            "in_scope": True,
            "reason": "scope_disabled",
        }

    name = screen.name or ""
    code = screen.screen_code or ""
    page = _page_name(screen)
    hay = f"{name} {code} {page}"

    for pat in _compile_patterns(config.get("exclude_page_regex")):
        if pat.search(page):
            return {
                "screen_id": screen.id,
                "screen_code": code,
                "in_scope": False,
                "reason": f"exclude_page:{pat.pattern}",
            }
    for prefix in config.get("exclude_code_prefixes") or []:
        if code.upper().startswith(str(prefix).upper()) or name.upper().startswith(str(prefix).upper()):
            # Allow if also explicitly included by a stronger include_code match later —
            # exclusion of CR_/DE_ is intentional for Sense POC; check includes first below.
            pass

    include_code = [str(p).upper() for p in (config.get("include_code_prefixes") or [])]
    exclude_code = [str(p).upper() for p in (config.get("exclude_code_prefixes") or [])]
    include_name = _compile_patterns(config.get("include_name_regex"))
    exclude_name = _compile_patterns(config.get("exclude_name_regex"))
    include_page = _compile_patterns(config.get("include_page_regex"))

    for pat in exclude_name:
        if pat.search(hay):
            # Still allow if an include_code prefix matches (Sense ON_* beats "moments" false hits)
            if include_code and any(
                code.upper().startswith(p) or name.upper().startswith(p) for p in include_code
            ):
                break
            return {
                "screen_id": screen.id,
                "screen_code": code,
                "in_scope": False,
                "reason": f"exclude_name:{pat.pattern}",
            }

    matched_include = False
    if include_code:
        if any(code.upper().startswith(p) or name.upper().startswith(p) for p in include_code):
            matched_include = True
    if include_name and any(p.search(hay) for p in include_name):
        matched_include = True
    if include_page and any(p.search(page) for p in include_page):
        matched_include = True

    # If any include lists are configured, require a match
    has_includes = bool(include_code or include_name or include_page)
    if has_includes and not matched_include:
        for prefix in exclude_code:
            if code.upper().startswith(prefix) or name.upper().startswith(prefix):
                return {
                    "screen_id": screen.id,
                    "screen_code": code,
                    "in_scope": False,
                    "reason": f"exclude_code:{prefix}",
                }
        return {
            "screen_id": screen.id,
            "screen_code": code,
            "in_scope": False,
            "reason": "not_in_include_lists",
        }

    if matched_include:
        return {
            "screen_id": screen.id,
            "screen_code": code,
            "in_scope": True,
            "reason": "include_match",
        }

    for prefix in exclude_code:
        if code.upper().startswith(prefix) or name.upper().startswith(prefix):
            return {
                "screen_id": screen.id,
                "screen_code": code,
                "in_scope": False,
                "reason": f"exclude_code:{prefix}",
            }

    return {
        "screen_id": screen.id,
        "screen_code": code,
        "in_scope": True,
        "reason": "default_include",
    }


def preview_scope(db: Session, project_id: int, config: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = config or get_scope_config(db, project_id)
    screens = list(
        db.scalars(
            select(Screen)
            .where(Screen.project_id == project_id)
            .execution_options(**{INCLUDE_REMOVED: True})
        ).all()
    )
    included: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for screen in screens:
        decision = evaluate_screen(screen, cfg)
        item = {
            **decision,
            "name": screen.name,
            "already_removed": screen.removed_at is not None,
            "removed_reason": screen.removed_reason,
        }
        (included if decision["in_scope"] else excluded).append(item)
    return {
        "project_id": project_id,
        "enabled": bool(cfg.get("enabled")),
        "preset": cfg.get("preset"),
        "included_count": len(included),
        "excluded_count": len(excluded),
        "included": included[:200],
        "excluded": excluded[:200],
    }


def apply_scope(
    db: Session,
    project_id: int,
    *,
    user: str | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Soft-exclude out-of-scope screens; restore previously scope-excluded screens that are now in scope."""
    cfg = config or get_scope_config(db, project_id)
    if config is not None:
        cfg = save_scope_config(db, project_id, {**cfg, **config, "enabled": True})
    elif not cfg.get("enabled"):
        cfg = save_scope_config(db, project_id, {**cfg, "enabled": True})

    screens = list(
        db.scalars(
            select(Screen)
            .where(Screen.project_id == project_id)
            .execution_options(**{INCLUDE_REMOVED: True})
        ).all()
    )
    to_exclude: list[int] = []
    to_restore: list[int] = []
    retained: list[dict[str, Any]] = []
    for screen in screens:
        decision = evaluate_screen(screen, cfg)
        if decision["in_scope"]:
            if screen.removed_at is not None and (screen.removed_reason or "").startswith(SCOPE_REASON_PREFIX):
                to_restore.append(screen.id)
        else:
            reason = f"{SCOPE_REASON_PREFIX}{decision['reason']}"
            retained.append(
                {
                    "screen_id": screen.id,
                    "screen_code": screen.screen_code,
                    "name": screen.name,
                    "reason": decision["reason"],
                }
            )
            if screen.removed_at is None:
                to_exclude.append(screen.id)
            elif screen.removed_at is not None and not (screen.removed_reason or "").startswith(SCOPE_REASON_PREFIX):
                # Already removed for another reason — leave alone, still report
                pass

    removed = {"removed": 0, "screen_ids": []}
    restored = {"restored": 0, "screen_ids": []}
    if to_exclude:
        removed = remove_screens(
            db,
            project_id,
            to_exclude,
            user=user or "project_scope",
            reason=f"{SCOPE_REASON_PREFIX}preset={cfg.get('preset') or 'custom'}",
        )
        # Rewrite per-screen reasons for auditability
        for sid, item in zip(to_exclude, retained):
            row = db.scalar(
                select(Screen)
                .where(Screen.project_id == project_id, Screen.id == sid)
                .execution_options(**{INCLUDE_REMOVED: True})
            )
            if row and row.removed_at is not None:
                row.removed_reason = f"{SCOPE_REASON_PREFIX}{item['reason']}"
        db.commit()
    if to_restore:
        restored = restore_screens(db, project_id, to_restore)

    preview = preview_scope(db, project_id, cfg)
    return {
        "project_id": project_id,
        "preset": cfg.get("preset"),
        "excluded_now": removed.get("removed", 0),
        "restored_now": restored.get("restored", 0),
        "retained_excluded_records": retained[:200],
        "preview": preview,
        "message": (
            f"Scope applied ({cfg.get('preset')}): excluded {removed.get('removed', 0)}, "
            f"restored {restored.get('restored', 0)}. Source rows retained."
        ),
    }
