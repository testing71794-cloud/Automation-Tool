"""DFD navigation helpers for Sprocket Sense screen verification runs.

Brings the app from splash/onboarding (or deep feature screens) to guest Create
home, then opens Create tiles needed by UI cases. Uses Appium only — no ADB dumps.
"""
from __future__ import annotations

import re
import time
from typing import Any

from appium.webdriver.common.appiumby import AppiumBy
from selenium.common.exceptions import WebDriverException

_ALLOW_LABELS = (
    "While using the app",
    "Allow all",
    "Allow",
    "OK",
    "Got it",
    "Got It",
    "Continue",
    "Don't Show Again",
    "Don’t Show Again",
)
# Rate App (MS_03A) — always optional; tap No Thanks / never Rate.
_RATE_DISMISS = (
    "No Thanks",
    "No thanks",
    "Nothanks",
    "NoThanks",
    "No Thank You",
    "Not now",
    "Maybe later",
)

_INSTRUMENTATION_DEAD_MARKERS = (
    "instrumentation process is not running",
    "cannot be proxied to uiautomator2",
    "uiautomator2 server is not running",
    "instrumentation process",
)

# Short-lived window size cache to avoid hammering GET /window/current/size.
_window_size_cache: dict[int, tuple[float, dict[str, int]]] = {}
_WINDOW_SIZE_TTL_S = 8.0
_blob_cache: dict[int, tuple[float, str]] = {}
_BLOB_TTL_S = 0.7


def is_instrumentation_dead(message: str | BaseException | None) -> bool:
    """True when UiAutomator2 instrumentation has crashed / cannot be proxied."""
    low = str(message or "").lower()
    return any(marker in low for marker in _INSTRUMENTATION_DEAD_MARKERS)


class InstrumentationDeadError(WebDriverException):
    """Raised when UiAutomator2 instrumentation is dead mid-navigation."""


def _raise_if_instrumentation_dead(exc: BaseException) -> None:
    if is_instrumentation_dead(exc):
        raise InstrumentationDeadError(str(exc)) from exc


def window_size(driver: Any) -> dict[str, int]:
    """get_window_size with short TTL cache; re-raises InstrumentationDeadError."""
    key = id(driver)
    now = time.time()
    cached = _window_size_cache.get(key)
    if cached and (now - cached[0]) < _WINDOW_SIZE_TTL_S:
        return cached[1]
    try:
        size = driver.get_window_size()
    except Exception as exc:  # noqa: BLE001
        _raise_if_instrumentation_dead(exc)
        raise
    if isinstance(size, dict) and size.get("width") and size.get("height"):
        _window_size_cache[key] = (now, size)
    return size


# Back-compat alias used inside this module.
_window_size = window_size


def clear_nav_caches(driver: Any | None = None) -> None:
    """Drop window/blob caches after session recreate."""
    if driver is None:
        _window_size_cache.clear()
        _blob_cache.clear()
        return
    key = id(driver)
    _window_size_cache.pop(key, None)
    _blob_cache.pop(key, None)


def _blob(driver: Any) -> str:
    """Cheap text/content-desc blob; throttled to avoid huge page-source dumps."""
    key = id(driver)
    now = time.time()
    cached = _blob_cache.get(key)
    if cached and (now - cached[0]) < _BLOB_TTL_S:
        return cached[1]
    try:
        src = driver.page_source or ""
    except Exception as exc:  # noqa: BLE001
        _raise_if_instrumentation_dead(exc)
        return ""
    # Flatten content-desc / text attributes for cheap matching.
    parts = re.findall(r'(?:content-desc|text)="([^"]*)"', src, flags=re.I)
    blob = " ".join(p.replace("&#10;", "\n") for p in parts).lower()
    _blob_cache[key] = (now, blob)
    return blob


def _find_a11y(driver: Any, *labels: str, timeout: float = 1.5):
    end = time.time() + timeout
    last_exc: Exception | None = None
    while time.time() < end:
        for label in labels:
            try:
                el = driver.find_element(AppiumBy.ACCESSIBILITY_ID, label)
                if el:
                    return el
            except Exception as exc:  # noqa: BLE001
                _raise_if_instrumentation_dead(exc)
                last_exc = exc
                continue
        time.sleep(0.35)
    if last_exc:
        raise last_exc
    return None


def _tap_a11y(driver: Any, *labels: str, timeout: float = 2.0) -> bool:
    try:
        el = _find_a11y(driver, *labels, timeout=timeout)
        if el:
            el.click()
            return True
    except InstrumentationDeadError:
        raise
    except Exception:
        pass
    # Soft contains via UiAutomator
    for label in labels:
        needle = label.replace("\n", " ").strip()
        if not needle:
            continue
        try:
            el = driver.find_element(
                AppiumBy.ANDROID_UIAUTOMATOR,
                f'new UiSelector().descriptionContains("{needle[:48]}")',
            )
            el.click()
            return True
        except Exception as exc:  # noqa: BLE001
            _raise_if_instrumentation_dead(exc)
            continue
    return False


def _tap_xy(driver: Any, fx: float, fy: float) -> None:
    size = _window_size(driver)
    x = int(size["width"] * fx)
    y = int(size["height"] * fy)
    try:
        driver.execute_script("mobile: clickGesture", {"x": x, "y": y})
    except Exception as exc:  # noqa: BLE001
        _raise_if_instrumentation_dead(exc)
        try:
            driver.tap([(x, y)], 80)
        except Exception as tap_exc:  # noqa: BLE001
            _raise_if_instrumentation_dead(tap_exc)


def _swipe_left(driver: Any) -> None:
    size = _window_size(driver)
    try:
        driver.execute_script(
            "mobile: swipeGesture",
            {
                "left": int(size["width"] * 0.15),
                "top": int(size["height"] * 0.55),
                "width": int(size["width"] * 0.7),
                "height": 30,
                "direction": "left",
                "percent": 0.9,
            },
        )
    except Exception as exc:  # noqa: BLE001
        _raise_if_instrumentation_dead(exc)
        driver.swipe(
            int(size["width"] * 0.85),
            int(size["height"] * 0.55),
            int(size["width"] * 0.15),
            int(size["height"] * 0.55),
            400,
        )
    time.sleep(0.45)


def _back(driver: Any, times: int = 1) -> None:
    for _ in range(times):
        try:
            driver.back()
        except Exception:
            pass
        time.sleep(0.25)


def _tap_rate_dismiss_controls(driver: Any, *, timeout: float = 0.9) -> bool:
    """Try No Thanks / Not now via a11y + UiSelector text — no page_source."""
    try:
        if _tap_a11y(driver, *_RATE_DISMISS, timeout=timeout):
            return True
    except InstrumentationDeadError:
        raise
    except Exception:
        pass
    for label in _RATE_DISMISS:
        needle = label.replace("\n", " ").strip()
        if not needle:
            continue
        try:
            el = driver.find_element(
                AppiumBy.ANDROID_UIAUTOMATOR,
                f'new UiSelector().text("{needle}")',
            )
            el.click()
            return True
        except Exception as exc:  # noqa: BLE001
            _raise_if_instrumentation_dead(exc)
        try:
            el = driver.find_element(
                AppiumBy.ANDROID_UIAUTOMATOR,
                f'new UiSelector().textContains("{needle[:32]}")',
            )
            el.click()
            return True
        except Exception as exc:  # noqa: BLE001
            _raise_if_instrumentation_dead(exc)
    return False


def dismiss_rate_app_if_present(driver: Any, *, rounds: int = 2) -> bool:
    """Optional Rate App dismiss — tap No Thanks when shown; never fails if absent.

    Prefer direct a11y/text taps (no page_source) so a dead UIA2 dump does not
    crash the case before a recoverable recreate can run. page_source/_blob is
    used as a presence gate before any coordinate fallback — never blind-tap
    mid-screen (that was eating Create/More taps and stranding HM_01B).
    Re-raises InstrumentationDeadError (session is unusable; executor recreates).
    """
    dismissed = False
    for _ in range(max(1, rounds)):
        # Presence gate first — avoid speculative taps that open wrong chrome.
        try:
            b = _blob(driver)
        except InstrumentationDeadError:
            raise
        except Exception:
            return dismissed
        rate_chrome = any(k in b for k in ("rate app", "no thanks", "nothanks"))
        if not rate_chrome:
            return dismissed

        tapped = False
        try:
            tapped = _tap_rate_dismiss_controls(driver, timeout=0.9)
        except InstrumentationDeadError:
            raise
        except Exception:
            tapped = False

        if not tapped:
            # Known Home overlay fallback (left "No Thanks" vs right "Rate")
            # Only after confirmed rate-app chrome — never on bare "not now".
            try:
                _tap_xy(driver, 0.33, 0.60)
                time.sleep(0.35)
                clear_nav_caches(driver)
                still = any(k in _blob(driver) for k in ("rate app", "no thanks", "nothanks"))
                tapped = not still
            except InstrumentationDeadError:
                raise
            except Exception:
                return dismissed
        if tapped:
            dismissed = True
            time.sleep(0.45)
            clear_nav_caches(driver)
        else:
            break
    return dismissed


def dismiss_overlays(driver: Any) -> None:
    """Dismiss Rate App / permission prompts when present."""
    for _ in range(6):
        b = _blob(driver)
        if any(k in b for k in ("rate app", "no thanks", "nothanks")):
            dismiss_rate_app_if_present(driver, rounds=1)
            time.sleep(0.25)
            continue
        # System permission dialogs (media, notifications, nearby devices, etc.)
        permissionish = (
            "while using the app" in b
            or "permissioncontroller" in b
            or "send you notifications" in b
            or ("allow" in b and any(k in b for k in ("permission", "notification", "photo", "video", "bluetooth", "nearby", "location")))
            or ("don't allow" in b or "don’t allow" in b)
        )
        if permissionish:
            if not _tap_a11y(driver, "Allow", "Allow all", "While using the app", "ALLOW", timeout=1.2):
                # Resource-id buttons on Android permissioncontroller
                try:
                    el = driver.find_element(AppiumBy.ID, "com.android.permissioncontroller:id/permission_allow_button")
                    el.click()
                except Exception as exc:  # noqa: BLE001
                    _raise_if_instrumentation_dead(exc)
                    try:
                        el = driver.find_element(AppiumBy.ID, "com.android.permissioncontroller:id/permission_allow_all_button")
                        el.click()
                    except Exception as exc2:  # noqa: BLE001
                        _raise_if_instrumentation_dead(exc2)
                        _tap_a11y(driver, *_ALLOW_LABELS, timeout=0.8)
            time.sleep(0.55)
            clear_nav_caches(driver)
            continue
        if any(x in b for x in ("got it", "don't show again", "don’t show again")):
            _tap_a11y(driver, *_ALLOW_LABELS, timeout=1.0)
            time.sleep(0.45)
            clear_nav_caches(driver)
            continue
        break


def _has_create_tiles(b: str) -> bool:
    return ("quick print" in b) or ("sprocket ai" in b) or ("collage maker" in b)


def _is_more_menu_blob(b: str) -> bool:
    """True when HM_01B More/hamburger sheet is showing (guest or signed-in)."""
    supportish = ("printer help" in b) or ("legal & privacy" in b) or ("order photo paper" in b)
    accountish = ("log in" in b) or ("app settings" in b) or ("sign out" in b)
    # Avoid false positive on Create home promo copy that mentions "settings".
    return supportish and accountish and not _has_create_tiles(b)


def _close_more_menu(driver: Any) -> bool:
    """Leave HM_01B. Close (X) often has no content-desc — use coords / back."""
    clear_nav_caches(driver)
    if _tap_a11y(driver, "Close", "Close button", "Navigate up", timeout=0.7):
        time.sleep(0.45)
        clear_nav_caches(driver)
        return not _is_more_menu_blob(_blob(driver))
    # Device capture: X at ~[40,134][160,244] on 1080x2400 → ~0.09 x 0.08
    try:
        _tap_xy(driver, 0.09, 0.08)
        time.sleep(0.55)
        clear_nav_caches(driver)
        if not _is_more_menu_blob(_blob(driver)):
            return True
    except InstrumentationDeadError:
        raise
    except Exception:
        pass
    _back(driver, 1)
    time.sleep(0.45)
    clear_nav_caches(driver)
    return not _is_more_menu_blob(_blob(driver))


def ensure_guest_create_home(driver: Any, *, max_rounds: int = 14) -> bool:
    """Reach guest Create home (tiles visible), dismissing onboarding/auth/overlays."""
    package = driver.capabilities.get("appPackage")
    for round_i in range(max_rounds):
        dismiss_overlays(driver)
        b = _blob(driver)

        # Stuck on More/hamburger (full-screen, no bottom tabs) — must close first.
        if _is_more_menu_blob(b):
            _close_more_menu(driver)
            dismiss_overlays(driver)
            continue

        if _has_create_tiles(b):
            # Prefer exact Create tab labels — bare "Create" descriptionContains
            # can match deep screens; only use it as last resort.
            if not _tap_a11y(driver, "Create\nTab 2 of 3", "Create Tab 2 of 3", timeout=1.0):
                _tap_a11y(driver, "Create", timeout=0.6)
            dismiss_overlays(driver)
            dismiss_rate_app_if_present(driver)
            if _has_create_tiles(_blob(driver)) and not _is_more_menu_blob(_blob(driver)):
                return True

        # Onboarding carousel
        if "swipe to continue" in b or "welcome to sprocket" in b or "get started" in b:
            if "get started" in b:
                if not _tap_a11y(driver, "Get Started!", "Get Started", timeout=1.5):
                    _tap_xy(driver, 0.5, 0.88)
            else:
                _swipe_left(driver)
            time.sleep(0.5)
            continue

        # Auth gate → guest
        if "sign up later" in b or ("sign up" in b and "i already have an account" in b):
            if not _tap_a11y(driver, "Sign Up Later", timeout=2.0):
                _tap_xy(driver, 0.5, 0.90)
            time.sleep(1.0)
            dismiss_overlays(driver)
            continue

        # Deep feature / gallery → back toward Create
        deep = any(
            k in b
            for k in (
                "select 2 to 4 photos",
                "select 2 photos",
                "select photos",
                "create with ai tools",
                "remove background",
                "print queue",
                "no printers added",
                "photobooth",
                "print now",
                "recents",
            )
        ) and not _has_create_tiles(b)
        if deep:
            _tap_a11y(driver, "Create\nTab 2 of 3", "Create Tab 2 of 3", timeout=0.8)
            _back(driver, 2)
            dismiss_overlays(driver)
            dismiss_rate_app_if_present(driver)
            if _has_create_tiles(_blob(driver)):
                return True
            if round_i >= 3 and package:
                try:
                    driver.activate_app(package)
                except Exception:
                    pass
            continue

        # Generic Create tab tap (avoid bare "Create" soft-match first)
        if not _tap_a11y(driver, "Create\nTab 2 of 3", "Create Tab 2 of 3", timeout=1.0):
            if not _tap_a11y(driver, "Create", timeout=0.6):
                _tap_xy(driver, 0.50, 0.93)
        dismiss_overlays(driver)
        dismiss_rate_app_if_present(driver)
        nb = _blob(driver)
        if _is_more_menu_blob(nb):
            _close_more_menu(driver)
            continue
        if _has_create_tiles(nb):
            return True

        if round_i in {4, 8} and package:
            try:
                driver.activate_app(package)
                time.sleep(1.2)
            except Exception as exc:  # noqa: BLE001
                _raise_if_instrumentation_dead(exc)
        # Back off between heavy nav rounds so UIA2 is less likely to crash.
        time.sleep(0.25 + 0.05 * min(round_i, 6))

    ok = _has_create_tiles(_blob(driver)) and not _is_more_menu_blob(_blob(driver))
    if ok:
        dismiss_rate_app_if_present(driver)
    return ok


# Runtime a11y labels from DFD / discovery (extended via refresh_case_nav_maps).
CREATE_TILE_A11Y: dict[str, str] = {
    "Collage Maker": "Collage Maker\nCombine multiple photos",
    "Sprocket AI": "Sprocket AI\nEnhance with powerful AI tools",
    "Quick Print": "Quick Print\nPrint photos from your gallery",
    "Pre-Cut Stickers": "Pre-Cut Stickers\nPrint stickers of 2 photos",
    "Tile Print": "Tile Print\nPrint a large photo by using \nmultiple sheets of paper",
    "Photobooth": "Photobooth\nSnap a 4-photo collage",
    "Photo ID": "Photo ID\nSnap ID-ready photos",
}


def _tap_create_tile_label(driver: Any, tile_needle: str, *, timeout: float = 1.8) -> bool:
    """Tap a Create tile via exact a11y, then UiSelector descriptionContains."""
    full = CREATE_TILE_A11Y.get(tile_needle, tile_needle)
    for label in (full, tile_needle):
        if label and _tap_a11y(driver, label, timeout=timeout):
            return True
    # Short word (Collage / Sprocket / Quick) as descriptionContains via UiAutomator
    short = tile_needle.split()[0] if tile_needle else ""
    for needle in (tile_needle, short):
        if not needle:
            continue
        try:
            el = driver.find_element(
                AppiumBy.ANDROID_UIAUTOMATOR,
                f'new UiSelector().descriptionContains("{needle[:40]}").clickable(true)',
            )
            el.click()
            return True
        except Exception as exc:  # noqa: BLE001
            _raise_if_instrumentation_dead(exc)
            continue
    return False


def open_create_tile(driver: Any, tile_needle: str) -> bool:
    """From Create home, open a Create tile by accessibility / descriptionContains."""
    if not ensure_guest_create_home(driver):
        return False
    dismiss_overlays(driver)
    dismiss_rate_app_if_present(driver)
    # Bail if Rate/More left us off Create home
    if _is_more_menu_blob(_blob(driver)):
        if not _close_more_menu(driver) or not ensure_guest_create_home(driver, max_rounds=6):
            return False

    opened = _tap_create_tile_label(driver, tile_needle, timeout=2.0)
    if not opened:
        # Scroll Create list both directions and retry (Collage can sit above/below fold)
        for direction in ("up", "down", "up", "down"):
            try:
                size = _window_size(driver)
                driver.execute_script(
                    "mobile: swipeGesture",
                    {
                        "left": int(size["width"] * 0.2),
                        "top": int(size["height"] * 0.35),
                        "width": int(size["width"] * 0.6),
                        "height": int(size["height"] * 0.35),
                        "direction": direction,
                        "percent": 0.65,
                    },
                )
            except InstrumentationDeadError:
                raise
            except Exception:
                pass
            time.sleep(0.45)
            dismiss_overlays(driver)
            if _is_more_menu_blob(_blob(driver)):
                _close_more_menu(driver)
                ensure_guest_create_home(driver, max_rounds=4)
            if _tap_create_tile_label(driver, tile_needle, timeout=1.2):
                opened = True
                break
    if not opened:
        return False
    time.sleep(1.0)
    dismiss_overlays(driver)
    dismiss_rate_app_if_present(driver)
    # Drain media / notification permission if collage/gallery opens the system dialog
    for _ in range(4):
        b = _blob(driver)
        if ("allow" in b and any(k in b for k in ("photo", "video", "permission", "notification"))) or (
            "don't allow" in b or "don’t allow" in b
        ):
            if not _tap_a11y(driver, "Allow all", "While using the app", "Allow", timeout=1.5):
                try:
                    driver.find_element(AppiumBy.ID, "com.android.permissioncontroller:id/permission_allow_button").click()
                except Exception as exc:  # noqa: BLE001
                    _raise_if_instrumentation_dead(exc)
            time.sleep(0.7)
            clear_nav_caches(driver)
            continue
        break
    dismiss_rate_app_if_present(driver)
    # Miss-tap landed on More; destination marker check is in navigate_for_case
    if _is_more_menu_blob(_blob(driver)):
        return False
    # Still on Create home if 2+ tiles remain visible together
    b = _blob(driver)
    tile_hits = sum(1 for k in ("quick print", "sprocket ai", "collage maker") if k in b)
    if tile_hits >= 2:
        return False
    return True


# Static fallbacks — preserved for known-good Create/More smoke cases.
_FALLBACK_CREATE_TILE: dict[str, str] = {
    "SENSE-UI-0078": "Collage Maker",
    "SENSE-UI-0079": "Collage Maker",  # same Collage gallery nav as 0078
    "SENSE-UI-0159": "Sprocket AI",
}
_FALLBACK_MORE_MENU: frozenset[str] = frozenset({"SENSE-UI-0308"})
_FALLBACK_SCREEN_MARKERS: dict[str, tuple[str, ...]] = {
    "SENSE-UI-0078": ("Select 2 to 4 photos", "Next", "Recent"),
    "SENSE-UI-0079": ("Select 2 to 4 photos", "Next", "Recent"),
    "SENSE-UI-0159": ("Create with AI Tools", "Remove\nBackground", "Enhance Photo"),
    "SENSE-UI-0308": ("Log In", "App Settings", "Printer Help", "Legal & Privacy"),
}

# Mutable maps used by executor + navigate_for_case (refreshed from NavFlow DB / dfd_nav_map).
# Keep object identity stable so `from app.automation.nav import CASE_*` stays live.
CASE_CREATE_TILE: dict[str, str] = dict(_FALLBACK_CREATE_TILE)
CASE_MORE_MENU: set[str] = set(_FALLBACK_MORE_MENU)
CASE_SCREEN_MARKERS: dict[str, tuple[str, ...]] = dict(_FALLBACK_SCREEN_MARKERS)
_CASE_NAV_SOURCE: dict[str, str] = {cid: "fallback" for cid in _FALLBACK_CREATE_TILE}
_CASE_NAV_SOURCE["SENSE-UI-0308"] = "fallback"


def refresh_case_nav_maps(*, project_id: int = 1, use_db: bool = True) -> dict[str, Any]:
    """Rebuild CASE_* maps from NavFlow DB (preferred) then dfd_nav_map.json, then fallbacks.

    Never invents targets — only merges explicit case_runtime_nav / runtime.case_nav rows.
    """
    create: dict[str, str] = dict(_FALLBACK_CREATE_TILE)
    more: set[str] = set(_FALLBACK_MORE_MENU)
    markers: dict[str, tuple[str, ...]] = dict(_FALLBACK_SCREEN_MARKERS)
    sources: dict[str, str] = {cid: "fallback" for cid in create}
    sources["SENSE-UI-0308"] = "fallback"

    loaded: dict[str, dict[str, Any]] = {}
    label_updates: dict[str, str] = {}
    try:
        from app.services.nav_flows import (
            case_nav_from_dfd_json,
            create_tile_labels_from_map,
            resolve_case_nav_targets,
        )

        label_updates = create_tile_labels_from_map()
        if use_db:
            loaded = resolve_case_nav_targets(project_id=project_id)
        else:
            loaded = case_nav_from_dfd_json()
    except Exception:
        loaded = {}
        label_updates = {}

    for name, label in label_updates.items():
        if name and label:
            CREATE_TILE_A11Y[str(name)] = str(label)

    for case_id, spec in loaded.items():
        action = spec.get("action")
        src = str(spec.get("source") or "map")
        if action == "more_menu":
            more.add(case_id)
            sources[case_id] = src
            m = spec.get("markers") or ()
            if m:
                markers[case_id] = tuple(m)
        elif action == "create_tile":
            tile = spec.get("tile")
            if not tile:
                continue
            create[case_id] = str(tile)
            sources[case_id] = src
            m = spec.get("markers") or ()
            if m:
                markers[case_id] = tuple(m)

    CASE_CREATE_TILE.clear()
    CASE_CREATE_TILE.update(create)
    CASE_MORE_MENU.clear()
    CASE_MORE_MENU.update(more)
    CASE_SCREEN_MARKERS.clear()
    CASE_SCREEN_MARKERS.update(markers)
    _CASE_NAV_SOURCE.clear()
    _CASE_NAV_SOURCE.update(sources)
    return {
        "create_tile_cases": sorted(CASE_CREATE_TILE),
        "more_menu_cases": sorted(CASE_MORE_MENU),
        "marker_cases": sorted(CASE_SCREEN_MARKERS),
        "sources": dict(_CASE_NAV_SOURCE),
    }


def resolve_case_nav(case_id: str) -> dict[str, Any] | None:
    """Return explicit nav spec for a case, or None when no_nav_required."""
    if case_id in CASE_MORE_MENU:
        return {
            "action": "more_menu",
            "tile": None,
            "markers": CASE_SCREEN_MARKERS.get(case_id) or (),
            "source": _CASE_NAV_SOURCE.get(case_id, "map"),
        }
    tile = CASE_CREATE_TILE.get(case_id)
    if tile:
        return {
            "action": "create_tile",
            "tile": tile,
            "markers": CASE_SCREEN_MARKERS.get(case_id) or (),
            "source": _CASE_NAV_SOURCE.get(case_id, "map"),
        }
    return None


def case_needs_dfd_nav(case_id: str) -> bool:
    """True when navigate_for_case will perform Create-tile or More navigation."""
    return resolve_case_nav(case_id) is not None


# Load JSON (+ DB if available) once at import so executor CASE_* imports stay current.
try:
    refresh_case_nav_maps(project_id=1, use_db=True)
except Exception:
    pass


def _more_menu_visible(driver: Any) -> bool:
    """True when HM_01B hamburger anchors are present."""
    markers = CASE_SCREEN_MARKERS.get("SENSE-UI-0308") or ("Log In", "App Settings", "Printer Help")
    for label in markers:
        try:
            if _find_a11y(driver, label, timeout=1.0):
                return True
        except InstrumentationDeadError:
            raise
        except Exception:
            continue
    # Blob fallback — a11y find can flake while hierarchy clearly shows HM_01B
    try:
        return _is_more_menu_blob(_blob(driver))
    except InstrumentationDeadError:
        raise
    except Exception:
        return False


def open_more_menu(driver: Any) -> bool:
    """From guest home, open the More / hamburger menu (HM_01B)."""
    dismiss_overlays(driver)
    dismiss_rate_app_if_present(driver)
    # Already on HM_01B (common when prior case / session left More open)
    if _more_menu_visible(driver):
        return True
    if not ensure_guest_create_home(driver):
        # ensure may have failed while still on More — treat as success for this case
        if _more_menu_visible(driver):
            return True
        return False
    dismiss_overlays(driver)
    dismiss_rate_app_if_present(driver)
    # Do NOT tap bare "More" — it can match "More AI tools are on their way!".
    opened = _tap_a11y(driver, "More\nTab 1 of 3", "More Tab 1 of 3", timeout=2.5)
    if not opened:
        # Bottom-left tab fallback (More | Create | Printer)
        _tap_xy(driver, 0.17, 0.93)
    time.sleep(1.2)
    dismiss_overlays(driver)
    dismiss_rate_app_if_present(driver)
    clear_nav_caches(driver)
    if _more_menu_visible(driver):
        return True
    # Retry coordinate More tap once (slightly higher — gesture nav inset)
    for fx, fy in ((0.17, 0.93), (0.14, 0.91), (0.20, 0.94)):
        _tap_xy(driver, fx, fy)
        time.sleep(0.9)
        dismiss_overlays(driver)
        dismiss_rate_app_if_present(driver)
        clear_nav_caches(driver)
        if _more_menu_visible(driver):
            return True
    return False


def navigate_for_case(driver: Any, case_id: str) -> tuple[bool, str]:
    """Navigate to the screen required by a screen-verification case.

    Uses NavFlow DB / dfd_nav_map case_runtime_nav via CASE_* maps (refresh_case_nav_maps).
    Cases without an explicit map return no_nav_required (home/onboarding assertions).

    InstrumentationDeadError is returned as a failed nav message (not raised) so
    the executor can recreate the Appium/UIA2 session and retry.
    """
    try:
        dismiss_rate_app_if_present(driver)
        spec = resolve_case_nav(case_id)
        if not spec:
            dismiss_rate_app_if_present(driver)
            return True, "no_nav_required"

        if spec["action"] == "more_menu":
            if not open_more_menu(driver):
                return False, (
                    "Failed to open More/hamburger menu (HM_01B) from guest home — "
                    "expected Log In / App Settings / Printer Help"
                )
            dismiss_rate_app_if_present(driver)
            src = spec.get("source") or "map"
            return True, f"navigated_via_more_menu({src})"

        tile = spec.get("tile")
        if not tile:
            dismiss_rate_app_if_present(driver)
            return True, "no_nav_required"
        if not open_create_tile(driver, str(tile)):
            return False, f"Failed to open Create tile '{tile}' from guest home"
        markers = tuple(spec.get("markers") or ()) or CASE_SCREEN_MARKERS.get(case_id) or ()
        b = _blob(driver)
        if markers and not any(m.lower() in b for m in markers):
            # One more allow/dismiss cycle then re-check
            dismiss_overlays(driver)
            dismiss_rate_app_if_present(driver)
            time.sleep(0.6)
            clear_nav_caches(driver)
            b = _blob(driver)
            if not any(m.lower() in b for m in markers):
                return False, (
                    f"Opened '{tile}' but target markers not visible "
                    f"(expected one of {list(markers)}). Current blob snippet: {b[:180]!r}"
                )
        dismiss_rate_app_if_present(driver)
        src = spec.get("source") or "map"
        return True, f"navigated_via_{str(tile).replace(' ', '_').lower()}({src})"
    except InstrumentationDeadError as exc:
        return False, f"Navigation error for {case_id}: {exc}"
    except WebDriverException as exc:
        return False, f"Navigation error for {case_id}: {exc}"


def soft_recover_find(driver: Any) -> None:
    """Light poke after transient proxy hang — avoid page_source dumps that crash UIA2."""
    clear_nav_caches(driver)
    try:
        _ = _window_size(driver)
    except InstrumentationDeadError:
        # Dead instrumentation cannot be soft-recovered; caller must recreate session.
        return
    except Exception:
        time.sleep(1.5)
        try:
            _ = _window_size(driver)
        except Exception:
            return
    try:
        dismiss_rate_app_if_present(driver, rounds=1)
    except Exception:
        pass
