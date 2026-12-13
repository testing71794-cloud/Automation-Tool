"""Universal automatic runtime locator discovery & verification service.

Design principles (all projects, Android & iOS, zero project-specific hardcoding):
1. Figma Automation IDs remain the primary authoritative source and are NEVER overwritten.
2. Discovered runtime locators are stored SEPARATELY as verified alternatives
   (``source='runtime_discovered'``, ``provenance_status='runtime_verified_alternative'``),
   carrying platform, app_version, confidence, uniqueness count, and XML evidence.
3. Priority of runtime selectors:
   ID (resource-id) > ACCESSIBILITY_ID (content-desc / iOS name) > TEXT (unique label,
   never EditText) > IOS_PREDICATE (iOS label) > XPATH (strictly last resort, relative
   attribute/text only — NEVER index-based absolute paths).
4. Strict uniqueness & confidence guard: never invent locators or accept ambiguous matches.
5. Distinguishes clickable controls from validation messages / automatic transitions
   using ``_is_non_interactive_trigger_label`` so non-interactive responses never demand
   clickable Automation IDs.
6. Caches verified mappings (matching platform + app_version) and skips already-verified
   targets to minimize runtime overhead.
7. Non-destructive device access: refuses to interfere with active execution runs; supports
   both offline XML analysis and authorized live Appium/ADB page_source capture.
8. Automatically refreshes affected generated scripts after successful discovery.
"""
from __future__ import annotations

import json
import re
import subprocess
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import DATA_DIR
from app.models import Execution, GeneratedScript, Locator, LocatorEvidence, Screen, TestCase
from app.services.script_generator import _is_non_interactive_trigger_label, generate_scripts
from app.services.script_readiness import compute_script_readiness
from app.services.universal_tc_rules import is_active_case

RUNTIME_SOURCE = "runtime_discovered"
RUNTIME_PROV = "runtime_verified_alternative"
RUNTIME_KEY_SUFFIX = "__runtime"
SYSTEM_UI_PACKAGES = frozenset({"com.android.systemui"})
MIN_MATCH_CONFIDENCE = 0.72
AMBIGUITY_MARGIN = 0.10

_PREFIX_TOKENS = frozenset({
    "auth", "btn", "button", "lbl", "label", "txt", "text", "input", "field",
    "fld", "error", "err", "msg", "message", "icon", "img", "screen", "scr",
    "nav", "tab", "link", "chk", "checkbox", "tgl", "toggle", "sw", "switch",
    "dlg", "dialog", "modal", "hdr", "header", "ftr", "footer", "card", "row",
    "section", "container", "wrapper", "view", "grp", "group",
})

_STOP_WORDS = frozenset({"the", "a", "an", "of", "on", "at", "in", "for", "and", "or", "is", "are"})

_APPROVED_REGISTRY_STATUSES = frozenset({
    "verified",
    "device_captured_approved",
    "developer_provided",
    "imported",
})

_VIRTUAL_KEYBOARD_RE = re.compile(
    r"^(?:[a-zA-Z0-9]|abc|123|space|return|shift|delete|backspace|emoji|globe|"
    r"done|go|send|search|next|the|to|and|of|in|for|is|it|you|on|at|"
    r"[!@#$%^&*()_+\-=\[\]{};':\",./<>?\\|`~]+|"
    r"[\uE000-\uF8FF\U000F0000-\U000FFFFD\U00100000-\U0010FFFD]+)$",
    re.IGNORECASE,
)

_GENERIC_ACTION_STATE_RE = re.compile(
    r"^(?:tap|click|press|enter|type|fill|select|choose|toggle|swipe|scroll|navigate|go\s+to|open|all\s+fields\s+filled|form\s+filled|valid\s+input|invalid\s+input)\b",
    re.IGNORECASE,
)

_EXPLICIT_CONTROL_LABELS = frozenset({
    "back to log in", "back to login", "sign up", "log in", "login", "send email",
    "send reset link", "continue", "skip", "cancel", "done", "save", "submit",
})


def _is_virtual_keyboard_key(label: str) -> bool:
    """Exclude OS virtual keyboard keys, autocomplete chips, and private-use glyph icons."""
    s = (label or "").strip()
    if not s:
        return False
    return bool(_VIRTUAL_KEYBOARD_RE.match(s))


def _is_generic_action_or_state(label: str) -> bool:
    """Exclude generic action descriptions ('Tap form field') and state conditions ('All fields filled')."""
    s = (label or "").strip()
    if not s:
        return False
    if s.lower() in _EXPLICIT_CONTROL_LABELS:
        return False
    return bool(_GENERIC_ACTION_STATE_RE.match(s)) and len(s.split()) <= 5


_RECOMMENDATION_ADVISORY_RE = re.compile(
    r"^(?:ai[\s_-]*)?(?:recommendation|recommendations|advisory|suggestion|semantic[\s_-]*suggestion|inferred[\s_-]*control|extracted[\s_-]*keyword)s?(?:\b|:)",
    re.IGNORECASE,
)


def _is_recommendation_or_advisory(label: str, source_reason: str = "") -> bool:
    """Treat Recommendation / AI suggestions / inferred keywords strictly as advisory metadata,
    NEVER as actual UI elements or locator requirements."""
    s = (label or "").strip()
    sr = (source_reason or "").strip().lower()
    if s and _RECOMMENDATION_ADVISORY_RE.match(s):
        return True
    if any(k in sr for k in ("ai recommendation", "semantic suggestion", "inferred control", "advisory metadata")):
        return True
    return False


def _is_description_fragment(label: str, screen_locs: list[Locator]) -> bool:
    """Preserve complete Figma text-node boundaries (e.g. onboarding_step_1_description = ONE element).
    Excludes isolated 1-word fragments/stems that appear only inside an existing description/text node
    whose own authoritative locator covers the entire sentence (unless the fragment itself has a locator)."""
    raw = (label or "").strip().lower()
    if not raw or " " in raw or len(raw) < 3:
        return False
    stem = raw.rstrip("s")
    if stem.endswith("er") and len(stem) >= 5:
        stem = stem[:-2]
    for loc in screen_locs:
        # Never exclude if this fragment actually has its own authoritative locator on this screen
        if _normalize_phrase(loc.element_key) == _normalize_phrase(raw) or _normalize_phrase(loc.figma_element_name) == _normalize_phrase(raw):
            return False
    for loc in screen_locs:
        copy = (loc.observed_content or "").strip().lower()
        key_l = (loc.element_key or "").lower()
        if not copy or len(copy.split()) < 4:
            continue
        if any(k in key_l for k in ("description", "desc", "body", "subtitle", "message", "copy", "label", "instructions")):
            words = set(re.findall(r"[a-z0-9]+", copy))
            if raw in words or (stem and len(stem) >= 4 and stem in words):
                return True
    return False


def _is_platform_mismatch(screen_name: str | None, platform: str) -> bool:
    """Never require iOS-only Figma screens on Android or Android-only screens on iOS."""
    sn = (screen_name or "").lower()
    plat = (platform or "android").strip().lower()
    if plat == "android":
        if "(ios)" in sn or "ios only" in sn or sn.endswith(" ios"):
            return True
    elif plat == "ios":
        if "(android)" in sn or "android only" in sn or sn.endswith(" android"):
            return True
    return False


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_phrase(value: str | None) -> str:
    """Normalize text for deterministic matching (handles 'Log In' vs 'login' etc.)."""
    s = re.sub(r"^prototype\s*[·:\-/]\s*", "", (value or "").strip(), flags=re.IGNORECASE)
    s = re.sub(r"\blog\s+in\b", "login", s, flags=re.IGNORECASE)
    s = re.sub(r"\bsign\s+up\b", "signup", s, flags=re.IGNORECASE)
    s = re.sub(r"\bsign\s+in\b", "signin", s, flags=re.IGNORECASE)
    s = re.sub(r"[^a-zA-Z0-9]+", " ", s).strip().lower()
    return s


def _semantic_tokens(value: str | None, *, drop_prefixes: bool = True) -> set[str]:
    norm = _normalize_phrase(value)
    if not norm:
        return set()
    raw = norm.split()
    if drop_prefixes:
        filtered = [t for t in raw if t not in _PREFIX_TOKENS and t not in _STOP_WORDS]
        return set(filtered or raw)
    return {t for t in raw if t not in _STOP_WORDS} or set(raw)


def _infer_expected_role(label: str, kind: str = "") -> str:
    low = (label or "").lower()
    if kind == "nav_trigger":
        return "interactive"
    if any(k in low for k in ("btn_", "button", "link", "tab", "cta", "submit", "continue", "back", "skip", "cancel")):
        return "interactive"
    if any(k in low for k in ("input_", "field_", "edit", "email", "password", "search")):
        return "input"
    if any(k in low for k in ("error_", "validation", "msg_", "label_", "title", "heading", "instructions")):
        return "text"
    return "any"


def _build_compound_selector(node: dict[str, Any], platform: str) -> str | None:
    """Validated compound selector combining parent context + class + text/content-desc/hint.
    NEVER uses coordinates or brittle index-based absolute paths."""
    cls = (node.get("class") or "*").strip()
    if platform == "ios":
        lbl = (node.get("label") or node.get("name") or "").strip()
        hint = (node.get("hint") or "").strip()
        preds: list[str] = []
        if lbl and '"' not in lbl:
            preds.append(f'@label="{lbl}"')
        if hint and '"' not in hint:
            preds.append(f'@placeholderValue="{hint}"')
        if preds:
            return f'//{cls}[{" and ".join(preds)}]'
        return None
    desc = (node.get("content_desc") or "").strip()
    txt = (node.get("text") or "").strip()
    hint = (node.get("hint") or "").strip()
    parent_rid = (node.get("parent_resource_id") or "").strip()
    parent_desc = (node.get("parent_desc") or "").strip()
    preds = []
    if desc and '"' not in desc:
        preds.append(f'@content-desc="{desc}"')
    elif txt and '"' not in txt and "EditText" not in cls:
        preds.append(f'@text="{txt}"')
    elif hint and '"' not in hint:
        preds.append(f'@hint="{hint}"')
    if not preds:
        return None
    child_expr = f'{cls}[{" and ".join(preds)}]'
    if parent_rid and '"' not in parent_rid and not parent_rid.startswith("android:id/"):
        return f'//*[@resource-id="{parent_rid}"]//{child_expr}'
    if parent_desc and '"' not in parent_desc:
        return f'//*[@content-desc="{parent_desc}"]//{child_expr}'
    return f'//{child_expr}'


def _build_safe_relative_xpath(node: dict[str, Any], platform: str) -> str | None:
    """Last-resort relative XPath using stable text/description/hint + class (NEVER index-based)."""
    return _build_compound_selector(node, platform)


def _save_hierarchy_xml_artifact(project_id: int, platform: str, xml_source: str, app_version: str) -> str | None:
    """Persist full captured UI hierarchy XML as auditable evidence (separated by project & platform)."""
    try:
        out_dir = DATA_DIR / "locator_evidence" / str(project_id) / (platform or "android").lower()
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = _utcnow().strftime("%Y%m%d_%H%M%S_%f")
        safe_ver = re.sub(r"[^A-Za-z0-9._-]+", "_", app_version or "unknown")
        path = out_dir / f"hierarchy_{safe_ver}_{ts}.xml"
        path.write_text(xml_source, encoding="utf-8")
        return str(path)
    except Exception:  # noqa: BLE001
        return None


def _capture_xml_and_version_via_adb(device_udid: str, app_package: str | None) -> tuple[str, str]:
    """Non-destructive ADB uiautomator dump + package versionName lookup."""
    dump_path = "/sdcard/map_runtime_discovery.xml"
    subprocess.run(
        ["adb", "-s", device_udid, "shell", "uiautomator", "dump", dump_path],
        capture_output=True, text=True, timeout=20, check=False,
    )
    cat = subprocess.run(
        ["adb", "-s", device_udid, "shell", "cat", dump_path],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, check=False,
    )
    subprocess.run(
        ["adb", "-s", device_udid, "shell", "rm", "-f", dump_path],
        capture_output=True, text=True, timeout=10, check=False,
    )
    xml_text = (cat.stdout or "").strip()
    app_version = "unknown"
    if app_package:
        ver = subprocess.run(
            ["adb", "-s", device_udid, "shell", "dumpsys", "package", app_package],
            capture_output=True, text=True, timeout=15, check=False,
        )
        m = re.search(r"versionName=([^\s]+)", ver.stdout or "")
        if m:
            app_version = m.group(1).strip()
    return xml_text, app_version


def _has_active_execution_on_device(db: Session, device_udid: str | None) -> Execution | None:
    if not device_udid:
        return None
    return db.scalar(
        select(Execution).where(
            Execution.device_udid == device_udid,
            Execution.status.in_(["queued", "pending", "running", "cancelling"]),
        ).limit(1)
    )


def discover_runtime_candidates_from_xml(
    xml_source: str,
    *,
    platform: str = "android",
    app_package: str | None = None,
) -> list[dict[str, Any]]:
    """Extract & uniqueness-score runtime locator candidates from Android/iOS XML hierarchy."""
    if not xml_source or not xml_source.strip():
        return []
    upper = xml_source.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise ValueError("Unsafe XML declarations (DOCTYPE/ENTITY) are not allowed.")
    try:
        root = ET.fromstring(xml_source.lstrip("\ufeff \t\r\n"))
    except ET.ParseError as exc:
        raise ValueError(f"Invalid page_source XML: {exc}") from exc

    plat = (platform or "android").strip().lower()
    raw_nodes: list[dict[str, Any]] = []

    def _walk(elem: ET.Element, parent_info: dict[str, str] | None) -> None:
        a = dict(elem.attrib or {})
        pkg = (a.get("package") or "").strip()
        if plat == "android" and pkg in SYSTEM_UI_PACKAGES:
            return
        cls = (a.get("class") or elem.tag or "").strip()
        rid = (a.get("resource-id") or "").strip()
        desc = (a.get("content-desc") or "").strip()
        txt = (a.get("text") or "").strip()
        hint = (a.get("hint") or a.get("placeholderValue") or "").strip()
        name = (a.get("name") or "").strip()
        label = (a.get("label") or "").strip()
        info = {
            "class": cls,
            "package": pkg,
            "resource_id": rid,
            "bare_resource_id": rid.split(":id/", 1)[-1] if ":id/" in rid else rid,
            "content_desc": desc,
            "text": txt,
            "hint": hint,
            "name": name,
            "label": label,
            "clickable": str(a.get("clickable", "false")).lower() == "true",
            "enabled": str(a.get("enabled", "true")).lower() != "false",
            "displayed": str(a.get("displayed", a.get("visible", "true"))).lower() != "false",
            "bounds": (a.get("bounds") or "").strip(),
            "parent_class": (parent_info or {}).get("class", ""),
            "parent_resource_id": (parent_info or {}).get("resource_id", ""),
            "parent_desc": (parent_info or {}).get("content_desc", ""),
        }
        if info["displayed"] and rid != "android:id/content":
            if app_package and pkg and plat == "android" and pkg != app_package:
                pass
            else:
                if rid or desc or txt or hint or name or label:
                    raw_nodes.append(info)
        for child in list(elem):
            _walk(child, info)

    _walk(root, None)

    # Count uniqueness per (strategy, value) across all displayed app nodes
    counts: dict[tuple[str, str], int] = {}

    def _selectors_for_node(n: dict[str, Any]) -> list[tuple[str, str, int]]:
        """Return ordered [(strategy, value, priority_rank)] with XPath strictly last resort."""
        sels: list[tuple[str, str, int]] = []
        if plat == "ios":
            if n["name"]:
                sels.append(("ACCESSIBILITY_ID", n["name"], 1))
            if n["label"]:
                sels.append(("IOS_PREDICATE", f'label == "{n["label"]}"', 3))
            if n["hint"]:
                sels.append(("IOS_PREDICATE", f'placeholderValue == "{n["hint"]}"', 3))
        else:
            if n["resource_id"] and not n["resource_id"].startswith("android:id/"):
                sels.append(("ID", n["resource_id"], 1))
            if n["content_desc"]:
                sels.append(("ACCESSIBILITY_ID", n["content_desc"], 2))
            if n["text"] and "EditText" not in n["class"]:
                sels.append(("TEXT", n["text"], 3))
            if n["hint"]:
                sels.append(("HINT", n["hint"], 3))
        # Validated compound selector (last resort; NEVER coordinates or index-based absolute XPath)
        if not any(s[2] <= 2 for s in sels):
            xp = _build_compound_selector(n, plat)
            if xp:
                sels.append(("XPATH", xp, 4))
        return sels

    node_sels = [_selectors_for_node(n) for n in raw_nodes]
    for sels in node_sels:
        for strat, val, _rank in sels:
            counts[(strat, val)] = counts.get((strat, val), 0) + 1

    candidates: list[dict[str, Any]] = []
    for node, sels in zip(raw_nodes, node_sels):
        if not sels:
            continue
        # Prefer unique selector with lowest priority rank (ID > ACCESSIBILITY_ID > TEXT > XPATH)
        unique_sels = [s for s in sels if counts.get((s[0], s[1]), 0) == 1]
        chosen = sorted(unique_sels or sels, key=lambda s: s[2])[0]
        strat, val, rank = chosen
        candidates.append({
            **node,
            "strategy": strat,
            "value": val,
            "priority_rank": rank,
            "uniqueness_count": counts.get((strat, val), 0),
            "is_unique": counts.get((strat, val), 0) == 1,
            "all_selectors": [
                {"strategy": s[0], "value": s[1], "count": counts.get((s[0], s[1]), 0)}
                for s in sels
            ],
        })
    return candidates


def match_target_to_runtime_candidates(
    target: dict[str, Any],
    candidates: list[dict[str, Any]],
) -> dict[str, Any]:
    """Deterministically match a single missing target against runtime XML candidates.
    Rejects ambiguous or low-confidence matches (fail-closed)."""
    label = str(target.get("label") or target.get("element_key") or "").strip()
    figma_id = str(target.get("figma_value") or "").strip()
    target_norm = _normalize_phrase(label)
    target_tokens = _semantic_tokens(label)
    figma_tokens = _semantic_tokens(figma_id) if figma_id else set()
    role = _infer_expected_role(label, str(target.get("target_kind") or ""))

    scored: list[tuple[float, str, dict[str, Any]]] = []
    for cand in candidates:
        if not cand.get("is_unique"):
            continue
        score = 0.0
        reason = ""
        c_rid = cand.get("resource_id") or ""
        c_bare = cand.get("bare_resource_id") or ""
        c_desc = cand.get("content_desc") or ""
        c_txt = cand.get("text") or ""
        c_hint = cand.get("hint") or ""
        c_name = cand.get("name") or ""
        c_lbl = cand.get("label") or ""

        # 1. Exact ID match against Figma ID / element key
        if figma_id and figma_id in {c_rid, c_bare, c_desc, c_name}:
            score, reason = 1.0, "exact_id_match"
        else:
            # 2. Exact normalized text/desc/hint/label match
            cand_phrases = [_normalize_phrase(x) for x in (c_desc, c_txt, c_hint, c_lbl, c_name, c_bare) if x]
            if target_norm and target_norm in cand_phrases:
                score, reason = 0.94, "exact_normalized_text_desc_or_hint"
            else:
                # 3. Semantic token overlap (e.g. "Back to Log In" <-> "btn_back_to_login")
                cand_toks = set()
                for x in (c_bare, c_desc, c_txt, c_hint, c_lbl, c_name):
                    cand_toks |= _semantic_tokens(x)
                ref_toks = target_tokens | figma_tokens
                if ref_toks and cand_toks:
                    overlap = len(ref_toks & cand_toks)
                    union = len(ref_toks | cand_toks)
                    jaccard = overlap / union if union else 0.0
                    recall = overlap / len(ref_toks)
                    if recall >= 0.8 and jaccard >= 0.5:
                        score = round(min(0.88, 0.55 + 0.35 * jaccard), 3)
                        reason = "semantic_token_match"
                    elif overlap >= 2 and jaccard >= 0.65:
                        score = round(min(0.85, 0.50 + 0.35 * jaccard), 3)
                        reason = "partial_token_match"

        if score <= 0:
            continue
        # Role / interactivity bonus (never forces a mismatch)
        cls_low = (cand.get("class") or "").lower()
        if role == "interactive" and cand.get("clickable"):
            score = min(1.0, score + 0.04)
        elif role == "input" and "edittext" in cls_low:
            score = min(1.0, score + 0.05)
        elif role == "text" and ("textview" in cls_low or "statictext" in cls_low):
            score = min(1.0, score + 0.03)
        # Prefer stable native attributes over XPath
        if cand.get("strategy") == "XPATH":
            score = max(0.0, score - 0.08)

        scored.append((round(score, 3), reason, cand))

    if not scored:
        return {"matched": False, "reason": "no_unique_runtime_candidate", "confidence": 0.0}

    scored.sort(key=lambda x: (-x[0], x[2].get("priority_rank", 9)))
    best_score, best_reason, best_cand = scored[0]
    if best_score < MIN_MATCH_CONFIDENCE:
        return {
            "matched": False,
            "reason": f"below_confidence_threshold ({best_score:.2f} < {MIN_MATCH_CONFIDENCE})",
            "confidence": best_score,
        }
    if len(scored) > 1 and (best_score - scored[1][0]) < AMBIGUITY_MARGIN:
        return {
            "matched": False,
            "reason": f"ambiguous_match ({best_score:.2f} vs {scored[1][0]:.2f})",
            "confidence": best_score,
        }
    return {
        "matched": True,
        "confidence": best_score,
        "matched_via": best_reason,
        "candidate": best_cand,
    }


def find_missing_locator_targets(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    app_version: str | None = None,
    case_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Identify missing, unverified, or blocked target-screen & intermediate nav locator targets.
    Caches already-verified runtime alternatives (matching platform + app_version)."""
    plat = (platform or "android").strip().lower()
    stmt = select(TestCase).where(TestCase.project_id == project_id)
    if case_ids:
        stmt = stmt.where(TestCase.case_id.in_(case_ids))
    cases = [c for c in db.scalars(stmt).all() if is_active_case(c)]

    screens_map = {
        s.id: s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
    }
    scripts = {
        s.case_id: s
        for s in db.scalars(
            select(GeneratedScript).where(
                GeneratedScript.project_id == project_id,
                GeneratedScript.platform == plat,
            )
        ).all()
    }
    all_locs = list(
        db.scalars(
            select(Locator).where(
                Locator.project_id == project_id,
                Locator.platform == plat,
            )
        ).all()
    )
    figma_by_screen_norm: dict[tuple[Any, str], Locator] = {}
    runtime_alt_by_screen_norm: dict[tuple[Any, str], Locator] = {}
    approved_by_exact_key: dict[str, Locator] = {}
    approved_by_norm_value: dict[str, Locator] = {}
    superseded_by_screen_norm: dict[tuple[Any, str], Locator] = {}
    active_by_screen: dict[Any, list[Locator]] = {}
    screen_by_norm_name: dict[str, Any] = {}
    for s in screens_map.values():
        if s.name:
            screen_by_norm_name[_normalize_phrase(s.name)] = s.id
        if getattr(s, "screen_code", None):
            screen_by_norm_name[_normalize_phrase(s.screen_code)] = s.id
    for l in all_locs:
        nk = (l.screen_id, _normalize_phrase(l.figma_element_name or l.element_key))
        if (l.provenance_status or "") in {"superseded_by_figma", "superseded_by_sheet"} or (l.verification_status or "") == "superseded":
            if l.element_key:
                superseded_by_screen_norm[(l.screen_id, _normalize_phrase(l.element_key))] = l
            if l.value:
                superseded_by_screen_norm[(l.screen_id, _normalize_phrase(l.value))] = l
            continue
        if l.source == RUNTIME_SOURCE:
            runtime_alt_by_screen_norm[nk] = l
        else:
            figma_by_screen_norm[nk] = l
        if l.screen_id is not None:
            active_by_screen.setdefault(l.screen_id, []).append(l)
        if (l.verification_status or "") in _APPROVED_REGISTRY_STATUSES:
            if l.element_key:
                approved_by_exact_key[l.element_key.strip()] = l
            if l.value:
                approved_by_norm_value[_normalize_phrase(l.value)] = l

    def _find_superseded_replacement(screen_id: Any, label: str, element_key: str) -> tuple[Locator, Locator | None] | None:
        raw_norm = _normalize_phrase(label)
        key_norm = _normalize_phrase(element_key)
        stripped = re.sub(r"^device:[A-Z_]+:", "", (label or "").strip(), flags=re.IGNORECASE)
        stripped_norm = _normalize_phrase(stripped)
        sup_row = (
            superseded_by_screen_norm.get((screen_id, raw_norm))
            or superseded_by_screen_norm.get((screen_id, key_norm))
            or superseded_by_screen_norm.get((screen_id, stripped_norm))
        )
        if sup_row is None:
            return None
        # Match active Figma replacement on the same screen by token overlap
        tokens = _semantic_tokens(f"{stripped} {sup_row.value or ''} {sup_row.element_key or ''}")
        best_loc: Locator | None = None
        best_score = 0.0
        for cand in active_by_screen.get(screen_id, []):
            ctokens = _semantic_tokens(f"{cand.value or ''} {cand.figma_element_name or ''}")
            if not ctokens or not tokens:
                continue
            overlap = len(tokens & ctokens)
            if overlap == 0:
                continue
            score = overlap / max(1, len(ctokens))
            if "btn" in (cand.value or "").lower():
                score += 0.25
            if score > best_score:
                best_score = score
                best_loc = cand
        return sup_row, best_loc

    def _find_compound_hyperlink_matches(screen_id: Any, label: str) -> list[Locator]:
        norm_lbl = _normalize_phrase(label)
        if not norm_lbl or len(norm_lbl.split()) < 4:
            return []
        matched: list[Locator] = []
        for cand in active_by_screen.get(screen_id, []):
            val_l = (cand.value or "").lower()
            if "_link_" not in val_l and "link" not in _semantic_tokens(cand.figma_element_name or ""):
                continue
            # Extract trailing semantic words after _link_ (e.g., onboarding_link_privacy_policy -> privacy policy)
            suffix = val_l.split("_link_", 1)[-1] if "_link_" in val_l else (cand.figma_element_name or "")
            stokens = [t for t in _semantic_tokens(suffix) if t not in {"link", "btn", "open", "view"}]
            if stokens and any(t in norm_lbl for t in stokens):
                matched.append(cand)
        return matched if len(matched) >= 2 else []

    def _find_authoritative_trigger_matches(screen_ids: list[Any], trig_label: str) -> list[Locator]:
        parts = [p.strip() for p in re.split(r"\s*/\s*", trig_label or "") if p.strip()]
        if not parts:
            return []
        # Skip iOS-only sign-in options inside slash-separated compound triggers when evaluating Android
        if plat == "android" and len(parts) > 1:
            android_parts = [p for p in parts if not re.search(r"\bapple\b", p, re.IGNORECASE)]
            if android_parts:
                parts = android_parts
        resolved: list[Locator] = []
        for part in parts:
            ptokens = _semantic_tokens(part)
            if not ptokens:
                return []
            best: Locator | None = None
            best_score = 0.0
            for sid in screen_ids:
                for cand in active_by_screen.get(sid, []):
                    val_l = (cand.value or "").lower()
                    if not ("_btn_" in val_l or "_link_" in val_l or "_tab_" in val_l):
                        continue
                    ctokens = _semantic_tokens(f"{cand.value or ''} {cand.figma_element_name or ''}")
                    overlap = len(ptokens & ctokens)
                    if overlap == 0:
                        continue
                    score = overlap / len(ptokens)
                    if score > best_score:
                        best_score = score
                        best = cand
            if best is None or best_score < 0.5:
                return []
            if best not in resolved:
                resolved.append(best)
        return resolved
    unverified_figma_count = sum(
        1 for l in all_locs
        if l.source != RUNTIME_SOURCE and (l.verification_status or "") in {"figma_extracted", "unverified", "discovered", "stale", "missing"}
    )
    figma_total_count = sum(1 for l in all_locs if l.source != RUNTIME_SOURCE)
    approved_total_count = sum(1 for l in all_locs if (l.verification_status or "") in _APPROVED_REGISTRY_STATUSES)
    verified_cache_keys = {
        (l.screen_id, _normalize_phrase(l.figma_element_name or l.element_key))
        for l in all_locs
        if (l.verification_status or "") in _APPROVED_REGISTRY_STATUSES
        and (not app_version or (l.xml_evidence and app_version in l.xml_evidence))
    }

    def _find_approved_registry_match(label: str, element_key: str) -> Locator | None:
        raw_lbl = (label or "").strip()
        if raw_lbl in approved_by_exact_key:
            return approved_by_exact_key[raw_lbl]
        if element_key and element_key.strip() in approved_by_exact_key:
            return approved_by_exact_key[element_key.strip()]
        norm = _normalize_phrase(raw_lbl)
        if norm and norm in approved_by_norm_value:
            return approved_by_norm_value[norm]
        return None

    def _screen_name(sid: Any) -> str:
        s = screens_map.get(sid)
        if s is None:
            return "Unknown screen"
        return f"{s.screen_code} — {s.name}" if getattr(s, "screen_code", None) else (s.name or str(sid))

    def _enrich(
        *,
        case_id: str,
        screen_id: Any,
        label: str,
        element_key: str,
        target_kind: str,
        interactivity: str,
        runtime_status: str,
        source_reason: str,
    ) -> dict[str, Any]:
        nk = (screen_id, _normalize_phrase(label))
        fig = figma_by_screen_norm.get(nk)
        alt = runtime_alt_by_screen_norm.get(nk)
        return {
            "target_kind": target_kind,
            "case_id": case_id,
            "screen_id": screen_id,
            "screen_name": _screen_name(screen_id),
            "label": label,
            "element_key": element_key,
            "figma_value": fig.value if fig else "",
            "expected_figma_id": fig.value if fig else "",
            "platform": plat,
            "interactivity": interactivity,
            "current_locator_status": fig.verification_status if fig else "missing",
            "runtime_discovery_status": runtime_status,
            "existing_runtime_alternative": f"{alt.strategy}: {alt.value}" if alt else None,
            "source_reason": source_reason,
            "unresolved_reason": source_reason,
        }

    locs_by_screen: dict[Any, list[Locator]] = {}
    for l in all_locs:
        if l.screen_id is not None:
            locs_by_screen.setdefault(l.screen_id, []).append(l)

    targets: list[dict[str, Any]] = []
    non_interactive_skipped: list[dict[str, Any]] = []
    cached_verified: list[dict[str, Any]] = []
    excluded_keyboard: list[dict[str, Any]] = []
    excluded_platform_mismatch: list[dict[str, Any]] = []
    excluded_generic_action: list[dict[str, Any]] = []
    excluded_recommendation: list[dict[str, Any]] = []
    excluded_description_fragment: list[dict[str, Any]] = []
    reused_approved: list[dict[str, Any]] = []
    seen_targets: set[tuple[Any, str, str]] = set()

    for tc in cases:
        scr_name = _screen_name(tc.screen_id)
        gs = scripts.get(tc.case_id)
        sem = {}
        if gs and gs.semantic_json:
            try:
                sem = json.loads(gs.semantic_json)
            except json.JSONDecodeError:
                sem = {}

        def _classify_and_route(
            *,
            label: str,
            element_key: str,
            target_kind: str,
            source_reason: str,
        ) -> None:
            tkey = (tc.screen_id, target_kind, _normalize_phrase(label))
            if tkey in seen_targets:
                return
            seen_targets.add(tkey)
            if _is_recommendation_or_advisory(label, source_reason):
                excluded_recommendation.append(
                    _enrich(
                        case_id=tc.case_id,
                        screen_id=tc.screen_id,
                        label=label,
                        element_key=element_key,
                        target_kind=target_kind,
                        interactivity="advisory_recommendation",
                        runtime_status="excluded_advisory_metadata",
                        source_reason="Recommendation/AI suggestion is advisory metadata — not a locator requirement",
                    )
                )
                return
            if target_kind == "target_element" and _is_description_fragment(label, locs_by_screen.get(tc.screen_id, [])):
                excluded_description_fragment.append(
                    _enrich(
                        case_id=tc.case_id,
                        screen_id=tc.screen_id,
                        label=label,
                        element_key=element_key,
                        target_kind=target_kind,
                        interactivity="description_fragment",
                        runtime_status="excluded_description_fragment",
                        source_reason="Preserved inside complete Figma text-node description boundary — not a separate element",
                    )
                )
                return
            if _is_platform_mismatch(scr_name, plat):
                excluded_platform_mismatch.append(
                    _enrich(
                        case_id=tc.case_id,
                        screen_id=tc.screen_id,
                        label=label,
                        element_key=element_key,
                        target_kind=target_kind,
                        interactivity="platform_mismatch",
                        runtime_status="excluded_platform_mismatch",
                        source_reason=f"Screen is not applicable to platform '{plat}'",
                    )
                )
                return
            if _is_virtual_keyboard_key(label):
                excluded_keyboard.append(
                    _enrich(
                        case_id=tc.case_id,
                        screen_id=tc.screen_id,
                        label=label,
                        element_key=element_key,
                        target_kind=target_kind,
                        interactivity="virtual_keyboard_key",
                        runtime_status="excluded_use_keyboard_api",
                        source_reason="OS virtual keyboard key — use Appium text-entry/keyboard API instead",
                    )
                )
                return
            if _is_generic_action_or_state(label):
                excluded_generic_action.append(
                    _enrich(
                        case_id=tc.case_id,
                        screen_id=tc.screen_id,
                        label=label,
                        element_key=element_key,
                        target_kind=target_kind,
                        interactivity="generic_action_or_state",
                        runtime_status="excluded_action_description",
                        source_reason="Action description or state condition — not a separate UI control",
                    )
                )
                return
            if target_kind == "nav_trigger" and _is_non_interactive_trigger_label(label):
                non_interactive_skipped.append(
                    _enrich(
                        case_id=tc.case_id,
                        screen_id=tc.screen_id,
                        label=label,
                        element_key=element_key,
                        target_kind=target_kind,
                        interactivity="non_interactive_validation_or_system",
                        runtime_status="skipped_non_interactive",
                        source_reason="non_interactive_validation_or_system_response",
                    )
                )
                return
            approved_match = _find_approved_registry_match(label, element_key)
            if approved_match is not None:
                row = _enrich(
                    case_id=tc.case_id,
                    screen_id=tc.screen_id,
                    label=label,
                    element_key=element_key,
                    target_kind=target_kind,
                    interactivity="interactive_control" if target_kind == "nav_trigger" else "target_element",
                    runtime_status="reused_approved_registry",
                    source_reason=f"Matched approved locator ({approved_match.source}/{approved_match.verification_status})",
                )
                row["existing_runtime_alternative"] = f"{approved_match.strategy}: {approved_match.value}"
                row["current_locator_status"] = approved_match.verification_status
                reused_approved.append(row)
                cached_verified.append(row)
                return
            if target_kind == "target_element":
                sup_hit = _find_superseded_replacement(tc.screen_id, label, element_key)
                if sup_hit is not None:
                    _sup_row, repl_loc = sup_hit
                    repl_desc = f"{repl_loc.strategy}: {repl_loc.value}" if repl_loc else "superseded by Figma"
                    row = _enrich(
                        case_id=tc.case_id,
                        screen_id=tc.screen_id,
                        label=label,
                        element_key=element_key,
                        target_kind=target_kind,
                        interactivity="target_element",
                        runtime_status="superseded_by_figma_authoritative",
                        source_reason=f"Stale device-captured reference superseded by authoritative Figma locator ({repl_desc})",
                    )
                    row["existing_runtime_alternative"] = repl_desc
                    row["current_locator_status"] = repl_loc.verification_status if repl_loc else "superseded"
                    reused_approved.append(row)
                    cached_verified.append(row)
                    return
                link_hits = _find_compound_hyperlink_matches(tc.screen_id, label)
                if link_hits:
                    ids_str = ", ".join(lh.value for lh in link_hits if lh.value)
                    row = _enrich(
                        case_id=tc.case_id,
                        screen_id=tc.screen_id,
                        label=label,
                        element_key=element_key,
                        target_kind=target_kind,
                        interactivity="compound_hyperlink_container",
                        runtime_status="resolved_via_hyperlink_locators",
                        source_reason=f"Disclaimer hyperlinks already have authoritative locators ({ids_str})",
                    )
                    row["existing_runtime_alternative"] = ids_str
                    row["current_locator_status"] = "figma_extracted"
                    reused_approved.append(row)
                    cached_verified.append(row)
                    return
                # Screen-code anchor target (e.g. 'ON_02G'): resolve if that screen already has verified/active anchor locators
                target_sc = screens_map.get(tc.screen_id)
                sc_code_base = (getattr(target_sc, "screen_code", "") or "").split("__")[0].strip().lower()
                if sc_code_base and label.strip().lower() == sc_code_base:
                    anchor_locs = [
                        al for al in active_by_screen.get(tc.screen_id, [])
                        if (al.verification_status or "") in _APPROVED_REGISTRY_STATUSES
                    ]
                    if anchor_locs:
                        ids_str = ", ".join(f"{al.strategy}: {al.value}" for al in anchor_locs[:3])
                        row = _enrich(
                            case_id=tc.case_id,
                            screen_id=tc.screen_id,
                            label=label,
                            element_key=element_key,
                            target_kind=target_kind,
                            interactivity="screen_anchor",
                            runtime_status="resolved_via_verified_screen_anchor",
                            source_reason=f"Screen anchor '{label}' covered by verified runtime locator(s) ({ids_str})",
                        )
                        row["existing_runtime_alternative"] = ids_str
                        row["current_locator_status"] = anchor_locs[0].verification_status
                        reused_approved.append(row)
                        cached_verified.append(row)
                        return
            if target_kind == "nav_trigger":
                candidate_sids = [tc.screen_id]
                # Also look up any source screen named in the case's step referencing this trigger
                for step_line in (tc.steps or "").splitlines():
                    if label.lower() in step_line.lower():
                        sm = re.search(r"On '([^']+)'", step_line)
                        if sm:
                            snorm = _normalize_phrase(sm.group(1))
                            ref_sid = screen_by_norm_name.get(snorm)
                            if ref_sid is not None and ref_sid not in candidate_sids:
                                candidate_sids.insert(0, ref_sid)
                            # Also check sibling platform screen code (e.g. ON_02A -> ON_02B) when running Android
                            if plat == "android":
                                ref_sc = screens_map.get(ref_sid) if ref_sid else None
                                if ref_sc and "(ios)" in (ref_sc.name or "").lower():
                                    base_prefix = (ref_sc.screen_code or "")[:5]
                                    for other in screens_map.values():
                                        if (other.screen_code or "").startswith(base_prefix) and "(android)" in (other.name or "").lower():
                                            if other.id not in candidate_sids:
                                                candidate_sids.insert(0, other.id)
                trig_hits = _find_authoritative_trigger_matches(candidate_sids, label)
                if trig_hits:
                    ids_str = ", ".join(th.value for th in trig_hits if th.value)
                    row = _enrich(
                        case_id=tc.case_id,
                        screen_id=tc.screen_id,
                        label=label,
                        element_key=element_key,
                        target_kind=target_kind,
                        interactivity="interactive_control",
                        runtime_status="reused_authoritative_trigger",
                        source_reason=f"Navigation trigger already covered by authoritative locator(s) ({ids_str})",
                    )
                    row["existing_runtime_alternative"] = ids_str
                    row["current_locator_status"] = trig_hits[0].verification_status
                    reused_approved.append(row)
                    cached_verified.append(row)
                    return
            if (tc.screen_id, _normalize_phrase(label)) in verified_cache_keys:
                cached_verified.append(
                    _enrich(
                        case_id=tc.case_id,
                        screen_id=tc.screen_id,
                        label=label,
                        element_key=element_key,
                        target_kind=target_kind,
                        interactivity="interactive_control" if target_kind == "nav_trigger" else "target_element",
                        runtime_status="cached_verified",
                        source_reason="already_verified_for_app_version",
                    )
                )
                return
            targets.append(
                _enrich(
                    case_id=tc.case_id,
                    screen_id=tc.screen_id,
                    label=label,
                    element_key=element_key,
                    target_kind=target_kind,
                    interactivity="interactive_control" if target_kind == "nav_trigger" else "target_element",
                    runtime_status="pending_discovery",
                    source_reason=source_reason,
                )
            )

        # 1. Intermediate navigation trigger blockers from NAV-PATH-001
        for reason in sem.get("blocked_reasons") or []:
            m = re.search(r"trigger '([^']+)' has no Automation ID", str(reason))
            if not m:
                continue
            trig = m.group(1).strip()
            el_key = re.sub(r"[^a-z0-9]+", "_", trig.lower()).strip("_") or "nav_trigger"
            _classify_and_route(
                label=trig,
                element_key=el_key,
                target_kind="nav_trigger",
                source_reason=str(reason),
            )

        # 2. Target-screen missing locators reported by script compiler
        for ml in sem.get("missing_locators") or []:
            ml_s = str(ml).strip()
            if not ml_s:
                continue
            _classify_and_route(
                label=ml_s,
                element_key=ml_s,
                target_kind="target_element",
                source_reason=f"Missing locator for {tc.case_id}",
            )

    raw_total = (
        len(targets)
        + len(non_interactive_skipped)
        + len(excluded_keyboard)
        + len(excluded_platform_mismatch)
        + len(excluded_generic_action)
        + len(excluded_recommendation)
        + len(excluded_description_fragment)
        + len(reused_approved)
    )
    return {
        "project_id": project_id,
        "platform": plat,
        "app_version": app_version,
        "raw_target_count_before_reconciliation": raw_total,
        "target_count": len(targets),
        "non_interactive_skipped_count": len(non_interactive_skipped),
        "excluded_keyboard_count": len(excluded_keyboard),
        "excluded_platform_mismatch_count": len(excluded_platform_mismatch),
        "excluded_generic_action_count": len(excluded_generic_action),
        "excluded_recommendation_count": len(excluded_recommendation),
        "excluded_description_fragment_count": len(excluded_description_fragment),
        "reused_approved_count": len(reused_approved),
        "cached_verified_count": len(cached_verified),
        "unverified_figma_count": unverified_figma_count,
        "readiness_dimensions": {
            "figma_id_readiness": {
                "total_figma_ids": figma_total_count,
                "unverified_figma_ids": unverified_figma_count,
            },
            "locator_mapping_completeness": {
                "approved_registry_locators": approved_total_count,
                "reused_approved_in_scan": len(reused_approved),
            },
            "runtime_locator_availability": {
                "genuine_unresolved_targets": len(targets),
                "cached_verified_targets": len(cached_verified),
            },
            "execution_readiness": {
                "blocked_by_missing_locator": len(targets),
                "note": "Manual validity, Figma mapping, runtime availability, and execution readiness are tracked separately.",
            },
        },
        "targets": targets,
        "non_interactive_skipped": non_interactive_skipped,
        "excluded_keyboard": excluded_keyboard,
        "excluded_platform_mismatch": excluded_platform_mismatch,
        "excluded_generic_action": excluded_generic_action,
        "excluded_recommendation": excluded_recommendation,
        "excluded_description_fragment": excluded_description_fragment,
        "reused_approved": reused_approved,
        "cached_verified": cached_verified,
    }


def persist_discovered_runtime_locator(
    db: Session,
    *,
    project_id: int,
    target: dict[str, Any],
    match_result: dict[str, Any],
    platform: str,
    app_version: str,
    device_udid: str | None = None,
    artifact_path: str | None = None,
) -> Locator:
    """Persist discovered runtime selector SEPARATELY from authoritative Figma locators."""
    cand = match_result["candidate"]
    base_key = str(target.get("element_key") or "element")
    alt_key = base_key if base_key.endswith(RUNTIME_KEY_SUFFIX) else f"{base_key}{RUNTIME_KEY_SUFFIX}"
    case_id = target.get("case_id")
    now = _utcnow()

    existing = db.scalar(
        select(Locator).where(
            Locator.project_id == project_id,
            Locator.case_id == case_id,
            Locator.element_key == alt_key,
            Locator.platform == platform,
        )
    )
    meta = {
        "app_version": app_version,
        "device_udid": device_udid,
        "confidence": match_result["confidence"],
        "matched_via": match_result["matched_via"],
        "uniqueness_count": cand.get("uniqueness_count", 1),
        "target_kind": target.get("target_kind"),
        "figma_id_preserved": True,
        "is_xpath_last_resort": cand.get("strategy") == "XPATH",
    }
    evidence_str = f"{platform}:{app_version}:{cand['strategy']}={cand['value']}"
    if existing:
        existing.strategy = cand["strategy"]
        existing.value = cand["value"]
        existing.verification_status = "verified"
        existing.last_verified_at = now
        existing.xml_evidence = evidence_str[:512]
        existing.observed_content = (cand.get("text") or cand.get("content_desc") or cand.get("label") or "")[:500]
        existing.notes = json.dumps(meta, ensure_ascii=False)
        loc = existing
    else:
        loc = Locator(
            project_id=project_id,
            case_id=case_id,
            screen_id=target.get("screen_id"),
            element_key=alt_key,
            platform=platform,
            strategy=cand["strategy"],
            value=cand["value"],
            observed_content=(cand.get("text") or cand.get("content_desc") or cand.get("label") or "")[:500],
            xml_evidence=evidence_str[:512],
            verification_status="verified",
            last_verified_at=now,
            source=RUNTIME_SOURCE,
            provenance_status=RUNTIME_PROV,
            figma_element_name=str(target.get("label") or "")[:512],
            notes=json.dumps(meta, ensure_ascii=False),
        )
        db.add(loc)
    db.flush()
    db.add(
        LocatorEvidence(
            project_id=project_id,
            locator_id=loc.id,
            kind="runtime_discovery",
            result="verified",
            device_udid=device_udid,
            artifact_path=artifact_path,
            detail=json.dumps(
                {
                    **meta,
                    "case_id": case_id,
                    "screen_id": target.get("screen_id"),
                    "platform": platform,
                    "strategy": cand["strategy"],
                    "value": cand["value"],
                    "observed_text": (cand.get("text") or cand.get("content_desc") or "")[:500],
                },
                ensure_ascii=False,
            ),
        )
    )
    return loc


def run_runtime_locator_discovery(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    device_udid: str | None = None,
    app_package: str | None = None,
    app_version: str | None = None,
    xml_source: str | None = None,
    case_ids: list[str] | None = None,
    authorize_device: bool = False,
    refresh_scripts: bool = True,
) -> dict[str, Any]:
    """Run deterministic XML or authorized live-device runtime locator discovery.

    Refuses to interfere with active device execution runs.
    """
    if authorize_device and device_udid:
        active = _has_active_execution_on_device(db, device_udid)
        if active is not None:
            return {
                "ok": False,
                "status": "device_busy",
                "message": (
                    f"Device {device_udid} has active execution {active.run_id} ({active.status}). "
                    "Discovery aborted to avoid interfering with the running session."
                ),
                "discovered": [],
                "unresolved": [],
            }

    eff_xml = xml_source
    eff_ver = app_version or "unknown"
    if not eff_xml and authorize_device and device_udid:
        eff_xml, detected_ver = _capture_xml_and_version_via_adb(device_udid, app_package)
        if detected_ver != "unknown":
            eff_ver = detected_ver

    target_report = find_missing_locator_targets(
        db, project_id, platform=platform, app_version=eff_ver if eff_ver != "unknown" else None, case_ids=case_ids
    )
    if not eff_xml:
        return {
            "ok": False,
            "status": "no_xml_source",
            "message": "No page_source XML provided and live device capture was not authorized.",
            **target_report,
            "discovered": [],
            "unresolved": target_report["targets"],
        }

    artifact_path = _save_hierarchy_xml_artifact(project_id, platform, eff_xml, eff_ver)
    candidates = discover_runtime_candidates_from_xml(eff_xml, platform=platform, app_package=app_package)
    discovered: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    affected_cases: set[str] = set()

    # Snapshot readiness BEFORE discovery for every target case
    readiness_before: dict[str, str] = {}
    for target in target_report["targets"]:
        cid = target.get("case_id")
        if cid and cid not in readiness_before:
            gs = db.scalar(
                select(GeneratedScript).where(
                    GeneratedScript.project_id == project_id,
                    GeneratedScript.case_id == cid,
                    GeneratedScript.platform == platform,
                )
            )
            if gs is not None:
                readiness_before[str(cid)] = compute_script_readiness(db, gs).value

    for target in target_report["targets"]:
        match = match_target_to_runtime_candidates(target, candidates)
        if match.get("matched"):
            loc = persist_discovered_runtime_locator(
                db,
                project_id=project_id,
                target=target,
                match_result=match,
                platform=platform,
                app_version=eff_ver,
                device_udid=device_udid,
                artifact_path=artifact_path,
            )
            discovered.append({
                "locator_id": loc.id,
                "case_id": target.get("case_id"),
                "target_kind": target.get("target_kind"),
                "label": target.get("label"),
                "strategy": loc.strategy,
                "value": loc.value,
                "confidence": match["confidence"],
                "matched_via": match["matched_via"],
                "app_version": eff_ver,
                "platform": platform,
                "source": RUNTIME_SOURCE,
                "provenance_status": RUNTIME_PROV,
                "artifact_path": artifact_path,
            })
            if target.get("case_id"):
                affected_cases.add(str(target["case_id"]))
        else:
            reason = match.get("reason") or "not_found_on_current_screen"
            missing_attrs = (
                ["resource-id", "content-desc", "text/hint"]
                if "no_unique_runtime_candidate" in reason
                else ["unique_selector_or_disambiguation"]
            )
            unresolved.append({
                **target,
                "unresolved_reason": reason,
                "missing_attributes": missing_attrs,
                "retained_status": "Pending Developer ID Implementation",
                "confidence": match.get("confidence", 0.0),
            })

    db.commit()

    refreshed_scripts = 0
    if refresh_scripts and affected_cases:
        try:
            gen_res = generate_scripts(
                db, project_id=project_id, case_ids=list(sorted(affected_cases)), platform=platform
            )
            refreshed_scripts = len(gen_res or [])
        except Exception:
            refreshed_scripts = 0

    readiness_changes: list[dict[str, str]] = []
    for cid in sorted(affected_cases):
        gs = db.scalar(
            select(GeneratedScript).where(
                GeneratedScript.project_id == project_id,
                GeneratedScript.case_id == cid,
                GeneratedScript.platform == platform,
            )
        )
        after_status = compute_script_readiness(db, gs).value if gs is not None else "Unchanged"
        readiness_changes.append({
            "case_id": cid,
            "before": readiness_before.get(cid, "Unknown"),
            "after": after_status,
        })

    return {
        "ok": True,
        "status": "completed",
        "project_id": project_id,
        "platform": platform,
        "device_udid": device_udid,
        "app_version": eff_ver,
        "artifact_path": artifact_path,
        "xml_candidate_count": len(candidates),
        "target_count": target_report["target_count"],
        "non_interactive_skipped_count": target_report["non_interactive_skipped_count"],
        "cached_verified_count": target_report["cached_verified_count"],
        "discovered_count": len(discovered),
        "unresolved_count": len(unresolved),
        "refreshed_scripts_count": refreshed_scripts,
        "readiness_changes": readiness_changes,
        "discovered": discovered,
        "unresolved": unresolved,
        "non_interactive_skipped": target_report["non_interactive_skipped"],
    }
