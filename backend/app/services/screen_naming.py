"""Accurate screen display naming and functional module classification.

Does not classify solely by parent page/section/generic prefix. Preserves original
Figma names and node IDs separately from normalized display names. Ambiguous
assignments are flagged for QA confirmation — never assumed as final.
"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Screen

# Frame code prefix → default functional module (project-agnostic heuristics).
# Project-specific overrides live in project_scope config `module_overrides`.
_CODE_MODULE_HINTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^ON_0?1", re.I), "Splash"),
    (re.compile(r"^ON_0?6", re.I), "Onboarding"),
    (re.compile(r"^ON_0?2", re.I), "Sign Up"),
    (re.compile(r"^ON_0?3", re.I), "Login"),
    (re.compile(r"^ON_0?4", re.I), "Forgot Password"),
    (re.compile(r"^ON_0?5", re.I), "Authentication"),
    (re.compile(r"^MS_0?7|^MS_07", re.I), "Home"),
    (re.compile(r"^MS_", re.I), "Main"),
    (re.compile(r"^CR_", re.I), "Create"),
    (re.compile(r"^PR_", re.I), "Print"),
    (re.compile(r"^DE_", re.I), "Devices"),
    (re.compile(r"^HM_", re.I), "Hamburger Menu"),
    (re.compile(r"^AD_|^iOS_", re.I), "Errors"),
)

_CODE_RE = re.compile(
    r"^((?:[A-Z]{2}|iOS)_\d{2}[A-Z]?(?:\.\d+[A-Z]?)?)(?:[_/\-\s]+|$)",
    re.IGNORECASE,
)
_SCREEN_STATE_PREFIX = re.compile(r"^(Screen|State)/\s*", re.IGNORECASE)
_SECTION_PREFIXES = (
    "onboarding",
    "authentication",
    "auth",
    "home",
    "create",
    "print",
    "devices",
    "settings",
    "errors",
    "main flows",
    "main flow",
)


def _strip_section_noise(text: str) -> str:
    low = text.strip()
    for prefix in _SECTION_PREFIXES:
        for sep in ("/", " - ", " – ", ": ", " | "):
            needle = prefix + sep
            if low.lower().startswith(needle):
                return text[len(needle) :].strip() or text.strip()
    return text.strip()


def classify_screen_name(
    original_name: str | None,
    *,
    page_name: str | None = None,
    section_name: str | None = None,
    module_overrides: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Derive preferred display name + functional module from screen functionality.

    Example:
      Original: ON_02C_Sign Up with Email
      Functional module: Sign Up
      Parent section: Onboarding (page context only — not the module)
      Preferred display: 02C_Sign Up with Email
    """
    raw = (original_name or "").strip()
    page = (page_name or "").strip() or None
    overrides = module_overrides or {}

    without_state = _SCREEN_STATE_PREFIX.sub("", raw).strip() or raw
    cleaned = _strip_section_noise(without_state)

    code: str | None = None
    remainder = cleaned
    m = _CODE_RE.match(cleaned)
    if m:
        code = m.group(1)
        remainder = cleaned[m.end() :].lstrip("_/- ").strip()

    # Preferred display: drop leading module letter-group when code present
    # ON_02C_Sign Up with Email → 02C_Sign Up with Email
    display = cleaned
    if code:
        code_body = re.sub(r"^[A-Za-z]+_", "", code)
        if remainder:
            display = f"{code_body}_{remainder}" if not remainder.startswith(code_body) else remainder
            if not display.lower().startswith(code_body.lower()):
                display = f"{code_body}_{remainder}"
        else:
            display = code_body or code

    functional_module: str | None = None
    module_status = "suggested"
    confidence = "medium"
    reasons: list[str] = []

    # Explicit override by exact original name or code
    for key in filter(None, [raw, cleaned, code]):
        if key in overrides:
            functional_module = overrides[key]
            module_status = "confirmed"
            confidence = "high"
            reasons.append(f"project_override:{key}")
            break

    # Specific functional name wins over parent or frame-code prefix.
    if not functional_module:
        low = remainder.lower()
        patterns = (
            (r"\bforgot\s+password|\bpassword\s+(?:reset|recovery)", "Forgot Password"),
            (r"\bsign[ -]?up\b|\bregister\b|\bverify\s+email\b", "Sign Up"),
            (r"\blog[ -]?in\b|\bsign[ -]?in\b", "Login"),
            (r"\bonboarding\b", "Onboarding"),
            (r"\bsplash\b", "Splash"),
            (r"\bcollage\b", "Collage"),
            (r"\bpre[ -]?cut\b|\bsticker", "Pre-Cut Stickers"),
            (r"\bquick\s+print\b", "Quick Print"),
            (r"\bprint(?:ing)?\b", "Print"),
            (r"\bfirmware\b", "Firmware"),
            (r"\bprinter\b|\bdevice[s]?\b", "Devices"),
            (r"\bsettings\b", "Settings"),
            (r"\bhome\b", "Home"),
        )
        hits = [mod for pattern, mod in patterns if re.search(pattern, low)]
        if hits:
            functional_module = hits[0]
            reasons.append(f"name_token:{functional_module}")
            # Broad Print and Home words can describe states of a more specific module.
            specific = [h for h in hits if h not in {"Print", "Home", "Devices"}]
            if len(specific) > 1:
                module_status = "ambiguous"
                confidence = "low"
                reasons.append(f"ambiguous_tokens:{','.join(hits)}")

    if not functional_module and code:
        for pattern, module in _CODE_MODULE_HINTS:
            if pattern.search(code):
                functional_module = module
                module_status = "ambiguous"
                confidence = "low"
                reasons.append(f"code_hint:{code}->{module}")
                break

    if not functional_module and section_name:
        sec_clean = re.sub(r"^\d{1,3}(?:\.\d+)?\s*[–\-:|/]\s*", "", section_name.strip()).strip()
        if sec_clean:
            functional_module = sec_clean
            module_status = "suggested"
            confidence = "medium"
            reasons.append(f"flow_section:{sec_clean}")

    # Page name is context only — never sole classifier
    page_module = None
    if page:
        page_low = page.lower()
        for prefix in _SECTION_PREFIXES:
            if prefix in page_low:
                page_module = prefix.title() if prefix != "auth" else "Authentication"
                break

    if not functional_module and page_module:
        functional_module = page_module
        module_status = "ambiguous"
        confidence = "low"
        reasons.append(f"page_fallback:{page}")

    if not functional_module:
        functional_module = "Unclassified"
        module_status = "ambiguous"
        confidence = "low"
        reasons.append("no_evidence")

    # Conflict: code hint vs page section (e.g. Sign Up under Onboarding page)
    if (
        module_status != "confirmed"
        and page_module
        and functional_module
        and page_module.lower() not in {functional_module.lower(), "onboarding", "create", "authentication", "main flows", "main flow"}
        and functional_module.lower() not in page_module.lower()
        and page_module.lower() not in functional_module.lower()
    ):
        # Onboarding page hosting Sign Up screens is expected — not ambiguous.
        if not (page_module.lower() == "onboarding" and functional_module in {"Sign Up", "Login", "Splash", "Forgot Password", "Authentication"}):
            module_status = "ambiguous"
            confidence = "low"
            reasons.append(f"page_module_mismatch:{page_module}!={functional_module}")

    return {
        "original_name": raw or None,
        "display_name": display or raw or None,
        "functional_module": functional_module,
        "module_status": module_status,
        "module_confidence": confidence,
        "screen_code_hint": code,
        "page_name": page,
        "page_section": page_module,
        "reasons": reasons,
    }


def fingerprint_naming(fp: dict[str, Any] | None, naming: dict[str, Any]) -> dict[str, Any]:
    out = dict(fp or {})
    out["original_name"] = naming.get("original_name")
    out["display_name"] = naming.get("display_name")
    out["functional_module"] = naming.get("functional_module")
    out["module_status"] = naming.get("module_status")
    out["module_confidence"] = naming.get("module_confidence")
    out["page_name"] = naming.get("page_name")
    out["naming_reasons"] = naming.get("reasons")
    return out


def read_naming_from_fingerprint(fingerprint: str | None) -> dict[str, Any]:
    try:
        data = json.loads(fingerprint or "{}")
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {
        "original_name": data.get("original_name"),
        "display_name": data.get("display_name"),
        "functional_module": data.get("functional_module") or data.get("module"),
        "module_status": data.get("module_status") or "suggested",
        "module_confidence": data.get("module_confidence") or "medium",
        "page_name": data.get("page_name"),
        "reasons": data.get("naming_reasons") or [],
    }


def apply_screen_classification(
    db: Session,
    project_id: int,
    *,
    module_overrides: dict[str, str] | None = None,
    rename_display_only: bool = True,
) -> dict[str, Any]:
    """Persist classification into screen.fingerprint. Never duplicates screens or drops locators.

    When UX renames a screen, only display_name is updated (original_name + figma_node_id kept).
    """
    screens = list(db.scalars(select(Screen).where(Screen.project_id == project_id)).all())
    updated = ambiguous = 0
    samples: list[dict[str, Any]] = []
    for screen in screens:
        try:
            fp = json.loads(screen.fingerprint or "{}")
        except Exception:
            fp = {}
        if not isinstance(fp, dict):
            fp = {}
        existing_display = fp.get("display_name")
        page_name = fp.get("page_name")
        naming = classify_screen_name(
            screen.name,
            page_name=page_name if isinstance(page_name, str) else None,
            section_name=screen.flow_name or screen.module_name,
            module_overrides=module_overrides,
        )
        # Preserve a QA/UX-confirmed display rename
        if rename_display_only and fp.get("display_name_locked") and existing_display:
            naming["display_name"] = existing_display
        fp = fingerprint_naming(fp, naming)
        if naming.get("module_status") == "ambiguous":
            ambiguous += 1
        screen.fingerprint = json.dumps(fp, ensure_ascii=False, separators=(",", ":"))
        updated += 1
        if len(samples) < 12:
            samples.append(
                {
                    "screen_id": screen.id,
                    "screen_code": screen.screen_code,
                    "original_name": naming["original_name"],
                    "display_name": naming["display_name"],
                    "functional_module": naming["functional_module"],
                    "module_status": naming["module_status"],
                }
            )
    db.commit()
    return {
        "project_id": project_id,
        "screens_classified": updated,
        "ambiguous_modules": ambiguous,
        "samples": samples,
    }


def set_screen_display_name(
    db: Session,
    project_id: int,
    screen_id: int,
    display_name: str,
    *,
    lock: bool = True,
) -> dict[str, Any]:
    """UX rename: update display name without duplicating cases or breaking node refs."""
    screen = db.scalar(
        select(Screen).where(Screen.project_id == project_id, Screen.id == screen_id)
    )
    if screen is None:
        raise ValueError(f"Screen {screen_id} not found in project {project_id}")
    try:
        fp = json.loads(screen.fingerprint or "{}")
    except Exception:
        fp = {}
    if not isinstance(fp, dict):
        fp = {}
    if not fp.get("original_name"):
        fp["original_name"] = screen.name
    fp["display_name"] = display_name.strip()
    fp["display_name_locked"] = bool(lock)
    screen.fingerprint = json.dumps(fp, ensure_ascii=False, separators=(",", ":"))
    db.commit()
    return {
        "screen_id": screen.id,
        "figma_node_id": screen.figma_node_id,
        "original_name": fp.get("original_name") or screen.name,
        "display_name": fp["display_name"],
        "locked": bool(lock),
    }
