"""ZERO-AI deterministic test-case locator remapping & platform-strategy normalization.

Eliminates fabricated slugified locator keys (e.g. ``screen_name``, ``time``, ``notes``,
``prototype_*``, static copy slugs) from ``TestCase.test_data.required_locator_keys`` and
maps every test case to the exact canonical Figma/developer locator IDs of its screen
(supporting shared IDs across multiple screens and test cases).

Never deletes manual edits, never changes case_ids or approval_status, and never fabricates IDs.
"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Element, Locator, Screen, TestCase
from app.services.element_classifier import CATEGORY_INTERACTIVE, classify_element
from app.services.runtime_locator_verifier import default_platform_strategy


def _loads(raw: str | None) -> dict[str, Any]:
    if not raw or not raw.strip().startswith("{"):
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except (TypeError, ValueError):
        return {}


def normalize_figma_locator_strategies(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
) -> dict[str, Any]:
    """Ensure Figma-extracted locators use platform-appropriate strategies and reset false invalids.

    - Never downgrades ``verified`` locators.
    - Resets Figma-extracted rows falsely stamped ``invalid`` when ``last_verified_at`` is NULL
      (i.e. failed under wrong-screen or universal ACCESSIBILITY_ID check without screen verification).
    - Preserves original Figma ID in ``figma_element_name`` and ``notes`` (``figma_id=<raw>``).
    """
    locs = list(
        db.scalars(
            select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
        ).all()
    )
    strategy_updated = 0
    false_invalid_reset = 0
    for loc in locs:
        if (loc.verification_status or "").lower() == "verified":
            continue
        if (loc.source or "") not in {"figma_extract", "figma_draft", "figma_authoritative"}:
            continue
        figma_id = (loc.figma_element_name or loc.element_key or loc.value or "").strip()
        if not figma_id:
            continue
        rec = default_platform_strategy(figma_id, platform=platform)
        if loc.strategy != rec["strategy"]:
            loc.strategy = rec["strategy"]
            strategy_updated += 1
        if (loc.verification_status or "").lower() == "invalid" and loc.last_verified_at is None:
            loc.verification_status = "figma_extracted"
            false_invalid_reset += 1
        notes = loc.notes or ""
        if f"figma_id={figma_id}" not in notes:
            notes = f"{notes.rstrip(';')};figma_id={figma_id}".lstrip(";")
        if rec["disable_id_locator_autocompletion"] and "disable_id_autocompletion=1" not in notes:
            notes = f"{notes.rstrip(';')};disable_id_autocompletion=1".lstrip(";")
        loc.notes = notes
    if strategy_updated or false_invalid_reset:
        db.flush()
    return {
        "strategy_updated": strategy_updated,
        "false_invalid_reset": false_invalid_reset,
    }


_NON_LOCATOR_DESIGN_KEYS = frozenset(
    {
        "screen_name",
        "time",
        "notes",
        "status_bar",
        "battery",
        "signal",
        "wifi",
        "sprocket",
        "backdrop_illustration",
        "home_indicator",
    }
)


def _is_automatable_gesture_or_wait_case(tc: TestCase, td: dict[str, Any], screen: Screen | None) -> bool:
    """True when a case tests an Appium-automatable splash timeout or swipe gesture (no element locator needed)."""
    for act in td.get("actions") or []:
        if not isinstance(act, dict):
            continue
        akind = str(act.get("kind") or "").lower()
        tr_type = str(act.get("trigger_type") or "").upper()
        tr_name = str(act.get("trigger_name") or "").lower()
        if akind == "swipe" or tr_type in {"AFTER_TIMEOUT", "DRAG", "ON_DRAG", "SWIPE", "ON_SWIPE"}:
            return True
        if akind == "verify_figma_transition" and (act.get("direction") or "swipe" in tr_name):
            return True
    title_l = (tc.title or "").lower()
    if screen is not None and "splash" in (screen.name or "").lower():
        if "automatic transition" in title_l or "navigate to" in title_l or "interactive" in title_l:
            return True
    return False


def _is_gesture_or_manual_only_case(tc: TestCase, screen: Screen | None, screen_locs: list[Locator]) -> bool:
    """True when a case only tests automatic splash timeout, pure swipe gestures, or a screen with 0 locators."""
    title_l = (tc.title or "").lower()
    steps_l = (tc.steps or "").lower()
    if screen is not None and "splash" in (screen.name or "").lower() and not screen_locs:
        return True
    if not screen_locs and ("swipe " in title_l or "automatic transition" in title_l or "wait for" in steps_l):
        return True
    return False


def remap_project_test_case_locators(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    case_ids: list[str] | None = None,
    normalize_strategies: bool = True,
    commit: bool = True,
) -> dict[str, Any]:
    """Repair selected test-case references using exact canonical Figma/developer IDs.

    With no ``case_ids`` the historical project-wide behavior remains available;
    approval flows can scope remapping to the cases they actually changed.
    """
    norm_res = (
        normalize_figma_locator_strategies(db, project_id, platform=platform)
        if normalize_strategies
        else {"strategy_updated": 0, "false_invalid_reset": 0}
    )

    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    screen_by_code = {(s.screen_code or "").strip().lower(): s for s in screens.values() if s.screen_code}
    screen_by_node = {(s.figma_node_id or "").strip(): s for s in screens.values() if s.figma_node_id}
    screen_by_name = {(s.name or "").strip().lower(): s for s in screens.values() if s.name}

    def _resolve_case_screen(tc: TestCase) -> Screen | None:
        if tc.screen_id is not None and tc.screen_id in screens:
            return screens[tc.screen_id]
        if tc.figma_reference and tc.figma_reference.strip() in screen_by_node:
            return screen_by_node[tc.figma_reference.strip()]
        hay = f"{tc.scenario or ''} {tc.title or ''}".lower()
        for code, sc in screen_by_code.items():
            if f"[{code}]" in hay or hay.startswith(f"{code} ") or f" {code} " in hay:
                return sc
        for nm, sc in screen_by_name.items():
            if nm and nm in hay:
                return sc
        return None
    locs = list(
        db.scalars(
            select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
        ).all()
    )
    active_locs = [
        l for l in locs
        if (l.verification_status or "").lower() not in {"missing", "stale", "superseded"}
    ]
    locs_by_screen: dict[int, list[Locator]] = {}
    all_active_keys: set[str] = set()
    for l in active_locs:
        all_active_keys.add(l.element_key)
        if l.value:
            all_active_keys.add(l.value)
        if l.screen_id is not None:
            locs_by_screen.setdefault(l.screen_id, []).append(l)

    case_stmt = select(TestCase).where(TestCase.project_id == project_id)
    if case_ids:
        case_stmt = case_stmt.where(TestCase.case_id.in_(case_ids))
    cases = list(db.scalars(case_stmt.order_by(TestCase.id)).all())
    repaired_cases = 0
    fabricated_keys_removed = 0
    mapped_cases = 0
    manual_or_gesture_cases = 0
    unmapped_cases = 0

    for tc in cases:
        td = _loads(tc.test_data)
        old_keys = [str(k).strip() for k in (td.get("required_locator_keys") or []) if str(k).strip()]
        screen = _resolve_case_screen(tc)
        if screen is not None and tc.screen_id != screen.id:
            tc.screen_id = screen.id
        s_locs = locs_by_screen.get(screen.id, []) if screen is not None else []

        # Canonical keys available on this case's target screen
        screen_canonical = list(dict.fromkeys(l.element_key for l in s_locs if l.element_key))
        # Preserve any already-valid canonical keys referenced by the case (e.g. from navigation path screens)
        valid_existing = [k for k in old_keys if k in all_active_keys]
        removed_count = len(old_keys) - len(valid_existing)

        ttype_l = (tc.test_type or "").strip().lower()
        title_l = (tc.title or "").lower()
        steps_l = (tc.steps or "").lower()

        if (
            ttype_l in {"ui verification", "screen verification"}
            or "verify ui" in title_l
            or "verify consolidated ui" in title_l
        ):
            # UI cases verify the target screen only — never drag in other-screen keys left from a bad remap.
            new_keys = list(screen_canonical)
        elif valid_existing:
            new_keys = list(dict.fromkeys(valid_existing))
        elif s_locs:
            # Focused functional / navigation case: match specific element locators mentioned in title/steps,
            # plus screen anchor ID so navigation arrival is verifiable.
            matched: list[str] = []
            screen_ids_only = [l.element_key for l in s_locs if (l.element_key or "").endswith("_screen")]
            matched.extend(screen_ids_only[:1])
            for l in s_locs:
                ek = l.element_key or ""
                obs = (l.observed_content or "").strip().lower()
                toks = [t for t in re.split(r"[^a-z0-9]+", ek.lower()) if len(t) >= 3 and t not in {"auth", "shell", "btn", "field", "link", "screen", "common"}]
                if ek.lower() in steps_l or (obs and len(obs) >= 3 and (obs in title_l or obs in steps_l)):
                    matched.append(ek)
                elif toks and any(t in title_l for t in toks):
                    matched.append(ek)
            new_keys = list(dict.fromkeys(matched or screen_canonical[:3]))
        else:
            new_keys = []

        # Clean fabricated/non-locator assertion keys (e.g. design notes, OS status bar clock, screen_name)
        old_assertions = td.get("assertions")
        cleaned_assertions = old_assertions
        assertions_changed = False
        if isinstance(old_assertions, list) and old_assertions:
            new_assertions = []
            for asrt in old_assertions:
                if not isinstance(asrt, dict):
                    new_assertions.append(asrt)
                    continue
                akey = str(asrt.get("locator_key") or "").strip()
                if akey and akey not in all_active_keys:
                    if akey.lower() in _NON_LOCATOR_DESIGN_KEYS or akey.lower().startswith("prototype_"):
                        assertions_changed = True
                        removed_count += 1
                        continue
                    # Drop fabricated non-Figma slug from locator_key while keeping non-blocking text note
                    asrt_copy = {k: v for k, v in asrt.items() if k != "locator_key"}
                    asrt_copy["figma_element_label"] = akey
                    new_assertions.append(asrt_copy)
                    assertions_changed = True
                    removed_count += 1
                else:
                    new_assertions.append(asrt)
            cleaned_assertions = new_assertions

        if new_keys:
            mapping_status = "mapped"
            mapped_cases += 1
        elif _is_automatable_gesture_or_wait_case(tc, td, screen):
            mapping_status = "automatable_gesture_or_wait"
            manual_or_gesture_cases += 1
        elif _is_gesture_or_manual_only_case(tc, screen, s_locs):
            mapping_status = "manual_or_gesture_no_locator_required"
            manual_or_gesture_cases += 1
        else:
            mapping_status = "unmapped"
            unmapped_cases += 1

        # Promote stale pre-locator 'Manual' automation_tag when the case now has canonical Figma/dev locators
        # or is an Appium-automatable gesture/splash transition (never touches hardware/manual-only cases).
        tag_l = (tc.automation_tag or "").strip().lower()
        read_l = (tc.automation_readiness or "").lower()
        is_hw = "hardware" in read_l or "hardware" in (tc.scope or "").lower()
        tag_promoted = False
        if (
            not is_hw
            and mapping_status in {"mapped", "automatable_gesture_or_wait"}
            and tag_l in {"", "manual"}
        ):
            tc.automation_tag = "Automatable"
            tag_promoted = True

        changed = (
            new_keys != old_keys
            or td.get("locator_mapping_status") != mapping_status
            or assertions_changed
            or tag_promoted
        )
        if changed:
            td["required_locator_keys"] = new_keys
            td["locator_mapping_status"] = mapping_status
            if assertions_changed:
                td["assertions"] = cleaned_assertions
            td["canonical_locator_refs"] = [
                {
                    "locator_id": l.id,
                    "element_key": l.element_key,
                    "figma_id": l.figma_element_name or l.element_key,
                    "strategy": l.strategy,
                    "value": l.value,
                    "verification_status": l.verification_status,
                }
                for l in s_locs
                if l.element_key in new_keys
            ]
            tc.test_data = json.dumps(td, ensure_ascii=False)
            repaired_cases += 1
            fabricated_keys_removed += max(0, removed_count)

    if commit:
        db.commit()
    else:
        db.flush()

    return {
        "project_id": project_id,
        "platform": platform,
        **norm_res,
        "total_cases": len(cases),
        "repaired_cases": repaired_cases,
        "fabricated_keys_removed": fabricated_keys_removed,
        "cases_mapped": mapped_cases,
        "cases_manual_or_gesture": manual_or_gesture_cases,
        "cases_unmapped": unmapped_cases,
    }
