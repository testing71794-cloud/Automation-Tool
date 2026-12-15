"""Runtime locator discovery import + screen/figma mapping.

Imports automation_cache screens/*/elements.json (and locator_repository.json)
into project-scoped Locator rows via idempotent upsert. Never deletes verified
locators; never treats Figma node IDs as Appium locator values.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import DATA_DIR
from app.models import Element, ElementCheck, Locator, Screen, TestCase
from app.services.locator_coverage import build_locator_coverage
from app.services.test_generator import _is_actionable, _locator_key_for

CACHE_DIR = DATA_DIR / "suite_build" / "automation_cache"
SCREENS_DIR = CACHE_DIR / "screens"
LOCATOR_REPO = CACHE_DIR / "locator_repository.json"

CODE_RE = re.compile(r"\b([A-Z]{2}_\d{2}[A-Z]?(?:\.\d+[A-Z]?)?)")
FP_RE = re.compile(r"\bfp=([A-Za-z0-9_]+)")
LABEL_RE = re.compile(r"\blabel=([^;]+)")
FIGMA_EL_RE = re.compile(r"\bfigma_el_key=([^\s;]+)")

# Discovery label → Figma/screen codes (additive mapping evidence only).
LABEL_TO_CODES: dict[str, list[str]] = {
    "splash": ["ON_06A"],
    "sah_start": ["ON_06A"],
    "onboarding_welcome": ["ON_06B"],
    "onboarding::Welcome to Sprocket Sense!": ["ON_06B"],
    "onboarding::AI Editing & Generation": ["ON_06C"],
    "onboarding::Inkless & Seamless": ["ON_06D"],
    "onboarding::Unleash Your Creativity": ["ON_06E"],
    "sah_onboarding_get_started_3": ["ON_06E"],
    "signup_options": ["ON_02A", "ON_02B"],
    "signup_email_form": ["ON_02C", "ON_02D", "ON_02E", "ON_02F", "ON_02G", "ON_02H"],
    "sah_signup_form": ["ON_02C", "ON_02D", "ON_02E"],
    "signup_submit_result": ["ON_02E", "ON_02H"],
    "login_options": ["ON_03A", "ON_03B"],
    "more_login_options": ["ON_03A", "ON_03B"],
    "login_email_form": ["ON_03C"],
    "acc_login_form": ["ON_03C"],
    "forgot_password": ["ON_04A", "ON_04B"],
    "forgot_password_email": ["ON_04C", "ON_04D"],
    "permission_popup": ["MS_04"],
    "postperm_start": ["MS_04", "CR_01A", "PR_01A"],
    "guest_home_create": ["CR_01A", "PR_01A"],
    "create_tab_home": ["CR_01A", "PR_01A"],
    "final_create_home": ["CR_01A", "PR_01A"],
    "create_quick_print": ["CR_02A", "CR_02B", "CR_02A.1", "CR_02E"],
    "create_quick_print_gallery": ["CR_02A", "CR_02B", "CR_02E"],
    "qp_gallery_picker": ["CR_02A", "CR_02B"],
    "create_collage": ["CR_03"],
    "create_collage_gallery": ["CR_03"],
    "create_stickers": ["CR_04"],
    "create_stickers_gallery": ["CR_04"],
    "create_tile": ["CR_08"],
    "create_tile_gallery": ["CR_08"],
    "create_photobooth": ["CR_09"],
    "create_photobooth_camera": ["CR_09"],
    "create_photo_id": ["CR_10"],
    "create_photo_id_camera": ["CR_10"],
    "create_ai": ["CR_12A"],
    "create_ai_gallery": ["CR_12A"],
    "create_video_frames": ["CR_05"],
    "create_video_frames_gallery": ["CR_05"],
    "create_video_frames_preview": ["CR_05"],
    "qp_print_preview": ["CR_06A", "PR_01B"],
    "qp_custom_sdk_edit": ["CR_06A", "PR_01B", "CR_12A"],
    "more_tab": ["HM_01A", "HM_01B"],
    "more_app_settings": ["App Settings"],
    "more_settings": ["App Settings"],
    "more_printer_help": ["DE_04"],
    "more_legal": ["ON_02G"],
    "more_legal_alt": ["ON_02G"],
    "printer_tab": ["DE_00A", "DE_00B", "DE_00C", "DE_00D", "MS_07"],
    "printer_device_detail_or_settings": ["DE_02A"],
    "print_queue": ["DE_03A", "DE_03B", "DE_03C", "DE_03I"],
    "print_history": ["DE_03L"],
    "rate_app_popup": ["MS_03"],
}

PROTECTED_STATUSES = frozenset({"verified"})
STATUS_RANK = {
    "verified": 0,
    "imported": 1,
    "discovered": 2,
    "figma_extracted": 3,
    "unverified": 4,
    "failed": 5,
    "invalid": 6,
    "duplicate": 7,
    "missing": 8,
    "stale": 9,
}
FIGMA_REPO_CASE_PREFIX = "FIGMA-SCREEN-"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _norm(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _strip_fp_suffix(element_key: str | None) -> str:
    key = (element_key or "").strip()
    if "__" in key:
        base, suffix = key.rsplit("__", 1)
        if len(suffix) >= 6 and re.fullmatch(r"[A-Za-z0-9]+", suffix or ""):
            return base
    return key


def _portal_status(el: dict[str, Any]) -> str:
    v = (el.get("verification_status") or "discovered").strip().lower()
    if v == "verified":
        return "verified"
    if v in {"failed", "invalid"}:
        return "invalid"
    if v == "skipped":
        return "skipped"
    if v in {"discovered", "imported", "unverified", "stale"}:
        return "discovered" if v == "unverified" else v
    return "discovered"


def _usable_elements(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for el in elements or []:
        if not isinstance(el, dict):
            continue
        if el.get("resource_id") == "android:id/content":
            continue
        if _portal_status(el) == "skipped":
            continue
        strategy = (el.get("strategy") or "").upper()
        if strategy not in {"ACCESSIBILITY_ID", "ID", "XPATH"}:
            continue
        if strategy == "XPATH" and not el.get("clickable"):
            continue
        value = str(el.get("value") or "").strip()
        if not value:
            continue
        # Never treat Figma node ids as Appium values.
        if value.startswith("scr-") or re.fullmatch(r"\d+:\d+", value):
            continue
        key = (strategy, value)
        if key in seen:
            continue
        seen.add(key)
        out.append(el)
    return out


def _element_key(el: dict[str, Any], fp: str) -> str:
    base = str(el.get("element_key") or "el")
    base = re.sub(r"[^A-Za-z0-9_]+", "_", base)[:120].strip("_") or "el"
    return f"{base}__{fp[:8]}"[:256]


def load_cache_screens() -> dict[str, dict[str, Any]]:
    """Merge locator_repository.json with per-screen elements.json (prefer richer verify data)."""
    screens: dict[str, dict[str, Any]] = {}
    if LOCATOR_REPO.is_file():
        try:
            repo = json.loads(LOCATOR_REPO.read_text(encoding="utf-8"))
        except Exception:
            repo = {}
        for fp, entry in (repo.get("screens") or {}).items():
            if not isinstance(entry, dict):
                continue
            row = dict(entry)
            row["fingerprint"] = str(fp)
            screens[str(fp)] = row

    if SCREENS_DIR.is_dir():
        for d in SCREENS_DIR.iterdir():
            if not d.is_dir():
                continue
            fp = d.name
            els_path = d / "elements.json"
            if not els_path.is_file():
                continue
            try:
                els = json.loads(els_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(els, list):
                continue
            entry = screens.get(fp) or {"fingerprint": fp, "label": fp}
            has_verify = any(isinstance(e, dict) and e.get("verification_status") for e in els)
            if has_verify or not entry.get("elements"):
                entry["elements"] = els
            entry.setdefault("xml_path", str(d / "page_source.xml"))
            entry.setdefault("label", entry.get("label") or fp)
            entry["fingerprint"] = fp
            screens[fp] = entry
    return screens


def _build_screen_lookup(db: Session, project_id: int) -> dict[str, int]:
    lookup: dict[str, int] = {}
    for row in db.scalars(select(Screen).where(Screen.project_id == project_id)).all():
        code = (row.screen_code or "").strip()
        if code:
            lookup.setdefault(code.lower(), row.id)
            lookup.setdefault(code.split("_")[0].lower() + "_" + code.split("_", 1)[-1].lower(), row.id)
        name = (row.name or "").strip()
        if name:
            lookup.setdefault(name.lower(), row.id)
            head = name.split(" ", 1)[0].strip()
            if head:
                lookup.setdefault(head.lower(), row.id)
    return lookup


def _codes_from_text(text: str | None) -> list[str]:
    if not text:
        return []
    # Prefer leading frame before brackets / ranges.
    head = text.split("[", 1)[0].strip()
    if ".." in head:
        head = head.split("..", 1)[0].strip()
    return CODE_RE.findall(head) or CODE_RE.findall(text)


def _codes_for_label(label: str | None) -> list[str]:
    if not label:
        return []
    if label in LABEL_TO_CODES:
        return [c for c in LABEL_TO_CODES[label] if CODE_RE.fullmatch(c) or re.match(r"^[A-Z]{2}_\d{2}", c)]
    for key, codes in LABEL_TO_CODES.items():
        if label.startswith(key) or key.startswith(label):
            return [c for c in codes if CODE_RE.fullmatch(c) or re.match(r"^[A-Z]{2}_\d{2}", c)]
    return _codes_from_text(label)


def _resolve_screen_id(lookup: dict[str, int], codes: list[str], phrases: list[str] | None = None) -> int | None:
    for code in codes:
        sid = lookup.get(code.lower())
        if sid:
            return sid
    for phrase in phrases or []:
        key = _norm(phrase)
        if not key:
            continue
        if key in lookup:
            return lookup[key]
        for name, sid in lookup.items():
            if key in name or name in key:
                return sid
    return None


def _extract_fp(notes: str | None, case_id: str | None = None) -> str | None:
    if notes:
        m = FP_RE.search(notes)
        if m:
            return m.group(1)
    if case_id and case_id.startswith("SCREEN-"):
        return case_id[len("SCREEN-") :]
    return None


def _extract_label(notes: str | None, screen_state: str | None = None) -> str | None:
    if notes:
        m = LABEL_RE.search(notes)
        if m:
            return m.group(1).strip()
    if screen_state and screen_state.strip():
        return screen_state.strip()
    return None


def _merge_notes(existing: str | None, *parts: str) -> str | None:
    chunks: list[str] = []
    blob = existing or ""
    if blob:
        chunks.append(blob)
    for part in parts:
        p = (part or "").strip()
        if not p:
            continue
        key = p.split("=", 1)[0] if "=" in p else p
        if key and re.search(rf"(?:^|;)\s*{re.escape(key)}=", blob):
            continue
        if p in blob:
            continue
        chunks.append(p)
    out = ";".join(chunks).strip(";").strip()
    return out[:2000] or None


def _should_upgrade_status(current: str | None, incoming: str) -> bool:
    cur = (current or "unverified").lower()
    if cur in PROTECTED_STATUSES and incoming != "verified":
        return False
    return STATUS_RANK.get(incoming, 99) <= STATUS_RANK.get(cur, 99)


def _upsert_locator(
    existing: dict[tuple[str | None, str, str], Locator],
    *,
    project_id: int,
    case_id: str,
    element_key: str,
    platform: str,
    strategy: str,
    value: str,
    screen_state: str | None,
    observed_content: str | None,
    xml_evidence: str | None,
    verification_status: str,
    notes: str | None,
    source: str,
    screen_id: int | None,
    db: Session,
) -> str:
    identity = (case_id, element_key, platform)
    row = existing.get(identity)
    now = _utcnow()
    if row:
        protected = (row.verification_status or "").lower() in PROTECTED_STATUSES
        if not protected:
            row.strategy = strategy
            row.value = value
            if _should_upgrade_status(row.verification_status, verification_status):
                row.verification_status = verification_status
            if verification_status == "verified":
                row.last_verified_at = now
            row.source = source or row.source
            if screen_state:
                row.screen_state = screen_state[:512]
            if observed_content is not None:
                row.observed_content = observed_content[:2000] if observed_content else row.observed_content
            if xml_evidence:
                row.xml_evidence = xml_evidence[:512]
        else:
            # Verified: never downgrade / rewrite locator identity; additive metadata only.
            if verification_status == "verified":
                row.last_verified_at = row.last_verified_at or now
            if screen_state and not row.screen_state:
                row.screen_state = screen_state[:512]
            if xml_evidence and not row.xml_evidence:
                row.xml_evidence = xml_evidence[:512]
        if screen_id and not row.screen_id:
            row.screen_id = screen_id
        row.notes = _merge_notes(row.notes, notes or "")
        return "updated"

    obj = Locator(
        project_id=project_id,
        case_id=case_id,
        element_key=element_key,
        platform=platform,
        strategy=strategy,
        value=value,
        screen_state=(screen_state or "")[:512] or None,
        observed_content=(observed_content or "")[:2000] or None,
        xml_evidence=(xml_evidence or "")[:512] or None,
        verification_status=verification_status,
        last_verified_at=now if verification_status == "verified" else None,
        notes=notes,
        source=source,
        screen_id=screen_id,
    )
    db.add(obj)
    existing[identity] = obj
    return "created"


def import_cache_locators(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    screen_lookup: dict[str, int] | None = None,
) -> dict[str, Any]:
    cache = load_cache_screens()
    lookup = screen_lookup or _build_screen_lookup(db, project_id)
    existing = {
        (l.case_id, l.element_key, l.platform): l
        for l in db.scalars(select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)).all()
    }
    created = updated = skipped = 0
    screens_seen = 0
    for fp, entry in cache.items():
        screens_seen += 1
        label = (entry.get("label") or fp or "").strip()
        codes = _codes_for_label(label)
        screen_id = _resolve_screen_id(lookup, codes, [label])
        case_id = f"SCREEN-{fp}"
        xml_path = entry.get("xml_path")
        for el in _usable_elements(list(entry.get("elements") or [])):
            status = _portal_status(el)
            if status == "skipped":
                skipped += 1
                continue
            strategy = str(el.get("strategy") or "").upper()
            value = str(el.get("value") or "")
            ek = _element_key(el, fp)
            notes = f"fp={fp};label={label};verify={el.get('verify_detail') or ''}"
            observed = el.get("content_desc") or el.get("text")
            action = _upsert_locator(
                existing,
                project_id=project_id,
                case_id=case_id,
                element_key=ek,
                platform=platform,
                strategy=strategy,
                value=value,
                screen_state=label[:512] if label else None,
                observed_content=str(observed) if observed else None,
                xml_evidence=str(xml_path) if xml_path else None,
                verification_status=status,
                notes=notes,
                source="runtime_discovery",
                screen_id=screen_id,
                db=db,
            )
            if action == "created":
                created += 1
            else:
                updated += 1
    return {
        "cache_screens": screens_seen,
        "created": created,
        "updated": updated,
        "skipped": skipped,
    }


def link_screen_ids(db: Session, project_id: int) -> dict[str, int]:
    """Additive screen_id linking for test_cases and locators. Never clears existing links."""
    lookup = _build_screen_lookup(db, project_id)
    cases_linked = locators_linked = 0

    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    case_screen: dict[str, int] = {}
    for tc in cases:
        if tc.screen_id:
            case_screen[tc.case_id] = tc.screen_id
            continue
        codes = _codes_from_text(tc.dfd_reference) or _codes_from_text(tc.figma_reference)
        if not codes:
            codes = _codes_from_text(tc.title) or _codes_from_text(tc.module)
        # Prefer first code that exists in Screens.
        sid = _resolve_screen_id(lookup, codes)
        if sid:
            tc.screen_id = sid
            case_screen[tc.case_id] = sid
            cases_linked += 1

    locators = list(db.scalars(select(Locator).where(Locator.project_id == project_id)).all())
    for loc in locators:
        if loc.screen_id:
            continue
        sid: int | None = None
        if loc.case_id and loc.case_id in case_screen:
            sid = case_screen[loc.case_id]
        if not sid:
            label = _extract_label(loc.notes, loc.screen_state)
            codes = _codes_for_label(label) if label else []
            if not codes:
                codes = _codes_from_text(loc.screen_state) or _codes_from_text(loc.notes)
            sid = _resolve_screen_id(lookup, codes, [label] if label else None)
        if sid:
            loc.screen_id = sid
            locators_linked += 1

    return {"cases_linked": cases_linked, "locators_linked": locators_linked}


def _figma_element_tokens(el: Element) -> set[str]:
    """Human-readable tokens from Figma Element metadata (never node ids)."""
    tokens: set[str] = set()
    for raw in (el.name, el.expected_copy, el.element_key):
        text = (raw or "").strip()
        if not text:
            continue
        tokens.add(_norm(text))
        for quoted in re.findall(r'"([^"]{2,})"', text):
            tokens.add(_norm(quoted))
        # Prefix forms: Feature: "Welcome..." / Description: Swipe...
        if ":" in text:
            tail = text.split(":", 1)[1].strip().strip('"').strip()
            if len(tail) >= 2:
                tokens.add(_norm(tail))
    # Drop opaque design ids / uic keys — not usable as Appium evidence.
    return {
        t
        for t in tokens
        if t
        and not t.startswith("uic-")
        and not t.startswith("scr-")
        and not re.fullmatch(r"\d+:\d+", t)
        and len(t) >= 2
    }


def _draft_a11y_value(el: Element, screen: Screen | None) -> str | None:
    """Proposed ACCESSIBILITY_ID from human-readable Figma metadata (never node ids)."""
    for raw in (el.name, el.expected_copy):
        text = (raw or "").strip()
        if not text:
            continue
        line = text.split("\n", 1)[0].strip().strip('"').strip()
        if not line:
            continue
        if line.startswith(("uic-", "scr-")) or re.fullmatch(r"\d+:\d+", line):
            continue
        if el.element_key and line == el.element_key.strip() and line.startswith("uic-"):
            continue
        return line[:512]
    key = (el.element_key or "").strip()
    if key and not key.startswith(("uic-", "scr-")) and not re.fullmatch(r"\d+:\d+", key):
        return key[:512]
    name = (el.name or "").strip()
    if name and screen and (screen.screen_code or "").strip():
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", name).strip("_").lower()
        code = (screen.screen_code or "").strip().lower()
        if slug and code:
            return f"{code}_{slug}"[:512]
    return None


def _exact_figma_locator_value(el: Element) -> str | None:
    """Use provenance-aware annotation and explicit locator parsing first."""
    from app.services.figma_locator_sync import extract_exact_figma_locator
    exact = extract_exact_figma_locator(el)
    if exact:
        return exact[1]
    try:
        bounds = json.loads(el.bounds or "{}")
    except (ValueError, TypeError):
        bounds = {}
    if isinstance(bounds, dict) and isinstance(bounds.get("_portal"), dict):
        # No explicit identifier in a modern export: do not invent one.
        return None
    # Legacy import fallback remains for historic unstructured exports only.
    key = (el.element_key or "").strip()
    if key.lower().startswith("tid:"):
        return key[:512]
    name = (el.name or "").strip()
    if name.lower().startswith("tid:"):
        tid = name.split()[0] if name.split() else name
        if tid.lower().startswith("tid:"):
            return tid[:512]
    is_node_id = bool(re.fullmatch(r"I?\d+:\d+(;\d+:\d+)*(#\d+)?", key))
    if key and not key.startswith(("uic-", "scr-")) and not is_node_id:
        return key[:512]
    if is_node_id:
        # Parser v2 keys elements without a TestID/accessibility ID by node id: report as missing.
        return None
    return _draft_a11y_value(el, None)


def sync_figma_extracted_locators(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
) -> dict[str, Any]:
    """Sync Element rows → Locator Repository as figma_extracted (never runtime-verified).

    One row per (screen_id, element_key, platform) under case_id FIGMA-SCREEN-{screen_id}.
    Preserves exact tid values. Marks stale only for prior figma_extracted rows removed from
    current elements. Never deletes or rewrites verified/imported runtime mappings.
    """
    screens = {
        s.id: s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
    }
    elements = list(db.scalars(select(Element).where(Element.project_id == project_id)).all())
    existing = {
        (l.case_id, l.element_key, l.platform): l
        for l in db.scalars(
            select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
        ).all()
    }

    # Duplicate = same exact value more than once on the *same* screen.
    # Cross-screen reuse (State/* variants sharing tid:) is expected → figma_extracted + note.
    value_per_screen: dict[tuple[int, str], int] = {}
    for el in elements:
        val = _exact_figma_locator_value(el)
        if not val or el.screen_id is None:
            continue
        key = (int(el.screen_id), val)
        value_per_screen[key] = value_per_screen.get(key, 0) + 1
    duplicate_pairs = {k for k, n in value_per_screen.items() if n > 1}
    value_screens: dict[str, set[int]] = {}
    for (sid, val), _n in value_per_screen.items():
        value_screens.setdefault(val, set()).add(sid)
    shared_across_screens = {v for v, sids in value_screens.items() if len(sids) > 1}

    created = updated = skipped = stale_marked = 0
    current_identities: set[tuple[str, str, str]] = set()
    unique_values: set[str] = set()

    for el in elements:
        if el.screen_id is None or el.screen_id not in screens:
            skipped += 1
            continue
        value = _exact_figma_locator_value(el)
        if not value:
            skipped += 1
            continue
        screen = screens[el.screen_id]
        case_id = f"{FIGMA_REPO_CASE_PREFIX}{el.screen_id}"
        element_key = (el.element_key or value)[:256]
        unique_values.add(value)
        is_dup = (int(el.screen_id), value) in duplicate_pairs
        status = "duplicate" if is_dup else "figma_extracted"
        notes = (
            f"figma_el_key={el.element_key};source=figma_extract;"
            f"figma_node={el.figma_component_node or ''};"
            f"type={el.type or ''};never_appium_verified=1"
        )
        try:
            bounds_obj = json.loads(el.bounds or "{}")
        except Exception:
            bounds_obj = {}
        portal_meta = bounds_obj.get("_portal") if isinstance(bounds_obj, dict) else None
        if isinstance(portal_meta, dict):
            if portal_meta.get("locatorScope"):
                notes = _merge_notes(notes, f"locator_scope={portal_meta.get('locatorScope')}")
            if portal_meta.get("locatorSource"):
                notes = _merge_notes(notes, f"locator_source={portal_meta.get('locatorSource')}")
            if portal_meta.get("sourceAnnotation"):
                notes = _merge_notes(
                    notes, f"source_annotation={str(portal_meta.get('sourceAnnotation'))[:180]}"
                )
            if portal_meta.get("automationId"):
                notes = _merge_notes(notes, f"automation_id={portal_meta.get('automationId')}")
        if is_dup:
            notes = _merge_notes(notes, "duplicate=same_value_same_screen")
        elif value in shared_across_screens:
            notes = _merge_notes(notes, "shared_across_screens=1")
        from app.services.runtime_locator_verifier import default_platform_strategy

        plat_strat = default_platform_strategy(value, platform=platform)
        notes = _merge_notes(notes, f"figma_id={value}")
        if plat_strat["disable_id_locator_autocompletion"]:
            notes = _merge_notes(notes, "disable_id_autocompletion=1")
        screen_label = (screen.name or screen.screen_code or "")[:512]
        action = _upsert_locator(
            existing,
            project_id=project_id,
            case_id=case_id,
            element_key=element_key,
            platform=platform,
            strategy=plat_strat["strategy"],
            value=value,
            screen_state=screen_label or None,
            observed_content=(el.expected_copy or el.name or "")[:2000] or None,
            xml_evidence=None,
            verification_status=status,
            notes=notes,
            source="figma_extract",
            screen_id=el.screen_id,
            db=db,
        )
        row = existing.get((case_id, element_key, platform))
        if row:
            if not row.figma_screen_node_id and screen.figma_node_id:
                row.figma_screen_node_id = screen.figma_node_id
            if not row.figma_element_node_id and el.figma_component_node:
                row.figma_element_node_id = el.figma_component_node
            if not row.figma_element_name:
                row.figma_element_name = value
            if (row.verification_status or "").lower() not in PROTECTED_STATUSES:
                if (row.source or "").lower() in {"figma_extract", "figma_draft"}:
                    row.verification_status = status
                    row.value = value
                    row.strategy = plat_strat["strategy"]
                    row.figma_element_name = value
        current_identities.add((case_id, element_key, platform))
        if action == "created":
            created += 1
        else:
            updated += 1

    # Invalidate only prior figma_extract rows missing from current element set.
    for identity, row in list(existing.items()):
        if identity in current_identities:
            continue
        if (row.source or "").lower() not in {"figma_extract", "figma_draft"}:
            continue
        status = (row.verification_status or "").lower()
        if status in PROTECTED_STATUSES or status in {"imported", "discovered"}:
            continue
        if status == "stale":
            continue
        if not str(row.case_id or "").startswith(FIGMA_REPO_CASE_PREFIX):
            continue
        row.verification_status = "stale"
        row.notes = _merge_notes(row.notes, "stale=missing_from_figma_elements")
        stale_marked += 1

    return {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "stale_marked": stale_marked,
        "unique_values": len(unique_values),
        "duplicate_pairs": len(duplicate_pairs),
        "shared_across_screens": len(shared_across_screens),
        "elements_seen": len(elements),
    }


def propose_figma_draft_locators(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
) -> dict[str, int]:
    """Draft ACCESSIBILITY_ID rows for AUTO-UI cases from DB Elements (unverified only)."""
    cases = list(
        db.scalars(
            select(TestCase).where(
                TestCase.project_id == project_id,
                TestCase.case_id.like("AUTO-UI-%"),
            )
        ).all()
    )
    if not cases:
        return {"created": 0, "updated": 0, "skipped": 0, "cases_touched": 0}

    screens = {
        s.id: s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
    }
    elements_by_screen: dict[int, list[Element]] = {}
    for el in db.scalars(select(Element).where(Element.project_id == project_id)).all():
        elements_by_screen.setdefault(el.screen_id, []).append(el)

    existing = {
        (l.case_id, l.element_key, l.platform): l
        for l in db.scalars(
            select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
        ).all()
    }

    created = updated = skipped = 0
    cases_touched: set[str] = set()

    for tc in cases:
        if not tc.screen_id:
            skipped += 1
            continue
        screen = screens.get(tc.screen_id)
        actionable = [el for el in elements_by_screen.get(tc.screen_id) or [] if _is_actionable(el)]
        key_to_el = {_locator_key_for(el): el for el in actionable}

        required: list[str] = []
        raw_td = (tc.test_data or "").strip()
        if raw_td and raw_td != "N/A":
            try:
                payload = json.loads(raw_td)
                if isinstance(payload, dict):
                    required = list(payload.get("required_locator_keys") or [])
            except Exception:
                required = []

        targets = [k for k in required if k] if required else list(key_to_el.keys())[:40]
        if not targets:
            skipped += 1
            continue

        screen_label = (screen.name or screen.screen_code or "") if screen else ""
        for ek in targets:
            el = key_to_el.get(ek)
            if not el:
                skipped += 1
                continue
            value = _exact_figma_locator_value(el) or _draft_a11y_value(el, screen)
            if not value:
                skipped += 1
                continue
            notes = f"figma_el_key={el.element_key};draft=proposed;never_appium_verified=1"
            action = _upsert_locator(
                existing,
                project_id=project_id,
                case_id=tc.case_id,
                element_key=(el.element_key or ek)[:256],
                platform=platform,
                strategy="ACCESSIBILITY_ID",
                value=value,
                screen_state=screen_label[:512] if screen_label else None,
                observed_content=(el.expected_copy or el.name or "")[:2000] or None,
                xml_evidence=None,
                verification_status="figma_extracted",
                notes=notes,
                source="figma_draft",
                screen_id=tc.screen_id,
                db=db,
            )
            if action == "created":
                created += 1
                cases_touched.add(tc.case_id)
            else:
                updated += 1
                cases_touched.add(tc.case_id)

    return {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "cases_touched": len(cases_touched),
    }


def map_figma_elements(db: Session, project_id: int) -> dict[str, int]:
    """Map Figma Element ↔ locator by screen context + name/key evidence.

    Records figma_el_key in locator notes. Never copies figma node ids into strategy/value.
    """
    elements = list(db.scalars(select(Element).where(Element.project_id == project_id)).all())
    by_screen: dict[int, list[Element]] = {}
    for el in elements:
        by_screen.setdefault(el.screen_id, []).append(el)

    mapped = checks_updated = 0
    locators = list(
        db.scalars(
            select(Locator).where(Locator.project_id == project_id, Locator.screen_id.is_not(None))
        ).all()
    )
    for loc in locators:
        if not loc.screen_id:
            continue
        if loc.notes and FIGMA_EL_RE.search(loc.notes):
            continue
        candidates = by_screen.get(loc.screen_id) or []
        if not candidates:
            continue
        loc_tokens = {
            t
            for t in {
                _norm(_strip_fp_suffix(loc.element_key)),
                _norm(loc.observed_content),
                _norm(loc.value) if (loc.strategy or "").upper() == "ACCESSIBILITY_ID" else "",
            }
            if t and len(t) >= 2
        }
        if not loc_tokens:
            continue
        match: Element | None = None
        for el in candidates:
            keys = _figma_element_tokens(el)
            if not keys:
                continue
            if loc_tokens & keys:
                match = el
                break
            # Containment for long descriptions truncated on either side.
            for lt in loc_tokens:
                if any(lt in k or k in lt for k in keys if len(lt) >= 8 and len(k) >= 8):
                    match = el
                    break
            if match:
                break
        if not match:
            continue
        # Evidence only — never use figma_component_node as Appium locator.
        loc.notes = _merge_notes(loc.notes, f"figma_el_key={match.element_key}")
        mapped += 1

    # Soft-update element_checks when screen/name evidence aligns.
    checks = list(db.scalars(select(ElementCheck).where(ElementCheck.project_id == project_id)).all())
    locs_by_case: dict[str, list[Locator]] = {}
    for loc in locators:
        if loc.case_id:
            locs_by_case.setdefault(loc.case_id, []).append(loc)

    for check in checks:
        status = (check.runtime_mapping_status or "").lower()
        if status in {"mapped", "runtime_mapped"}:
            continue
        case_locs = locs_by_case.get(check.case_id) or []
        if not case_locs:
            continue
        name = _norm(check.element_name)
        if not name:
            continue
        hit = any(
            name
            in {
                _norm(loc.observed_content),
                _norm(loc.value),
                _norm(_strip_fp_suffix(loc.element_key)),
            }
            for loc in case_locs
        )
        if hit:
            check.runtime_mapping_status = "runtime_mapped"
            checks_updated += 1

    return {"locators_mapped": mapped, "element_checks_mapped": checks_updated}


def flag_stale_locators(db: Session, project_id: int, *, platform: str = "android") -> dict[str, int]:
    """Mark locators missing from current cache for their fingerprint. Never deletes."""
    cache = load_cache_screens()
    present: dict[str, set[tuple[str, str]]] = {}
    for fp, entry in cache.items():
        present[fp] = {
            (str(el.get("strategy") or "").upper(), str(el.get("value") or ""))
            for el in _usable_elements(list(entry.get("elements") or []))
        }

    marked = candidates = 0
    rows = list(
        db.scalars(
            select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
        ).all()
    )
    for loc in rows:
        fp = _extract_fp(loc.notes, loc.case_id)
        if not fp or fp not in present:
            continue
        key = ((loc.strategy or "").upper(), loc.value or "")
        if key in present[fp]:
            continue
        status = (loc.verification_status or "").lower()
        if status in PROTECTED_STATUSES:
            if loc.notes and "stale_candidate" in loc.notes:
                continue
            loc.notes = _merge_notes(loc.notes, "stale_candidate=1")
            candidates += 1
            continue
        if status == "stale":
            continue
        loc.verification_status = "stale"
        loc.notes = _merge_notes(loc.notes, "stale=missing_from_cache")
        marked += 1
    return {"stale_marked": marked, "verified_stale_candidates": candidates}


def discover_and_map(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    link_screens: bool = True,
    map_elements: bool = True,
    flag_stale: bool = True,
    allow_legacy_cache: bool = False,
) -> dict[str, Any]:
    """Strict Figma-first locator synchronization.

    Appium runtime caches MUST NOT auto-create production locators or remap screens (§3).
    Delegates to figma_locator_sync.sync_locators_strict_from_figma by default.
    """
    from app.services.figma_locator_sync import sync_figma_locators_for_platforms

    before_cases = db.scalar(select(func.count()).select_from(TestCase).where(TestCase.project_id == project_id)) or 0
    before_locators = db.scalar(select(func.count()).select_from(Locator).where(Locator.project_id == project_id)) or 0
    before_loc_linked = (
        db.scalar(
            select(func.count()).select_from(Locator).where(
                Locator.project_id == project_id, Locator.screen_id.is_not(None)
            )
        )
        or 0
    )
    before_case_linked = (
        db.scalar(
            select(func.count()).select_from(TestCase).where(
                TestCase.project_id == project_id, TestCase.screen_id.is_not(None)
            )
        )
        or 0
    )

    import_stats = (
        import_cache_locators(db, project_id, platform=platform)
        if allow_legacy_cache
        else {"created": 0, "updated": 0, "skipped": 0, "policy": "disabled_figma_single_source_of_truth"}
    )
    link_stats = link_screen_ids(db, project_id) if (link_screens and allow_legacy_cache) else {"cases_linked": 0, "locators_linked": 0}
    # Figma Automation IDs are shared evidence: sync both platforms with platform-specific strategies.
    # Keep the requested platform first so callers that inspect single-platform fields still see it.
    plat = (platform or "android").strip().lower()
    ordered = (plat, "ios") if plat == "android" else ((plat, "android") if plat == "ios" else ("android", "ios"))
    multi = sync_figma_locators_for_platforms(db, project_id, platforms=ordered)
    figma_sync_stats = {
        **(multi.get("by_platform") or {}).get(plat, {}),
        "multi_platform": multi,
        "added_count": multi.get("added_count", 0),
        "modified_count": multi.get("modified_count", 0),
        "removed_count": multi.get("removed_count", 0),
        "marked_stale_count": multi.get("marked_stale_count", 0),
    }
    draft_stats: dict[str, int] = {"created": 0, "updated": 0, "skipped": 0, "cases_touched": 0}
    map_stats = {"locators_mapped": 0, "element_checks_mapped": 0}
    stale_stats = {
        "stale_marked": figma_sync_stats.get("marked_stale_count", 0),
        "verified_stale_candidates": 0,
    }

    db.commit()

    after_cases = db.scalar(select(func.count()).select_from(TestCase).where(TestCase.project_id == project_id)) or 0
    after_locators = db.scalar(select(func.count()).select_from(Locator).where(Locator.project_id == project_id)) or 0
    after_loc_linked = (
        db.scalar(
            select(func.count()).select_from(Locator).where(
                Locator.project_id == project_id, Locator.screen_id.is_not(None)
            )
        )
        or 0
    )
    after_case_linked = (
        db.scalar(
            select(func.count()).select_from(TestCase).where(
                TestCase.project_id == project_id, TestCase.screen_id.is_not(None)
            )
        )
        or 0
    )

    sample_links = []
    for loc in db.scalars(
        select(Locator)
        .where(Locator.project_id == project_id, Locator.screen_id.is_not(None))
        .limit(8)
    ).all():
        screen = db.get(Screen, loc.screen_id) if loc.screen_id else None
        sample_links.append(
            {
                "locator_id": loc.id,
                "case_id": loc.case_id,
                "element_key": loc.element_key,
                "screen_id": loc.screen_id,
                "screen_code": screen.screen_code if screen else None,
                "figma_el_key": (FIGMA_EL_RE.search(loc.notes or "").group(1) if loc.notes and FIGMA_EL_RE.search(loc.notes or "") else None),
            }
        )

    coverage = build_locator_coverage(db, project_id)
    return {
        "project_id": project_id,
        "platform": platform,
        "before": {
            "cases": int(before_cases),
            "locators": int(before_locators),
            "locators_with_screen_id": int(before_loc_linked),
            "cases_with_screen_id": int(before_case_linked),
        },
        "after": {
            "cases": int(after_cases),
            "locators": int(after_locators),
            "locators_with_screen_id": int(after_loc_linked),
            "cases_with_screen_id": int(after_case_linked),
        },
        "import": import_stats,
        "link": link_stats,
        "figma_extract": figma_sync_stats,
        "figma_draft": draft_stats,
        "figma_map": map_stats,
        "stale": stale_stats,
        "sample_screen_links": sample_links,
        "coverage": coverage,
        "preserved_case_count": int(after_cases) == int(before_cases),
    }
