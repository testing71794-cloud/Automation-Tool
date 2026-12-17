"""Extended Appium Python helper template emitted into generated project script directories.

Additive to backend/app/automation/helpers_template.py (which remains untouched).
"""
from __future__ import annotations

EXTENDED_HELPERS_MODULE = '''"""Reusable Appium Python helpers generated for Mobile Automation Portal."""
from __future__ import annotations

__HELPER_BUNDLE_VERSION__ = "2026.12.16.4"

import os
import re
import threading
import time
import uuid
from typing import Any

from appium.webdriver.common.appiumby import AppiumBy
from selenium.common.exceptions import (
    NoSuchElementException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait


STRATEGY_MAP = {
    "ACCESSIBILITY_ID": AppiumBy.ACCESSIBILITY_ID,
    "ID": AppiumBy.ID,
    "XPATH": AppiumBy.XPATH,
    "CLASS_NAME": AppiumBy.CLASS_NAME,
    "ANDROID_UIAUTOMATOR": AppiumBy.ANDROID_UIAUTOMATOR,
    "IOS_PREDICATE": AppiumBy.IOS_PREDICATE,
    "IOS_CLASS_CHAIN": AppiumBy.IOS_CLASS_CHAIN,
}


def by(strategy: str, value: str):
    if not strategy or not value:
        raise AssertionError(f"Missing executable locator strategy/value: strategy={strategy!r}, value={value!r}")
    key = str(strategy).upper().replace(" ", "_")
    if key not in STRATEGY_MAP:
        raise ValueError(f"Unsupported locator strategy: {strategy}")
    return STRATEGY_MAP[key], value


def _android_app_package(driver) -> str:
    caps = getattr(driver, "capabilities", None) or {}
    pkg = caps.get("appPackage") or os.getenv("MAP_APP_PACKAGE") or ""
    return str(pkg).strip()


def _candidate_strategies(driver, strategy: str, value: str) -> list[str]:
    """Return ordered platform-appropriate Appium strategies for the exact Figma ID value.

    Never mutates the exact Figma identifier or fabricates XPath fallbacks:
    - Android bare Flutter Semantics ID: try ID (with disableIdLocatorAutocompletion) then ACCESSIBILITY_ID.
    - Android ACCESSIBILITY_ID: try ACCESSIBILITY_ID then ID (if bare).
    - iOS: ACCESSIBILITY_ID.
    """
    primary = strategy.upper().replace(" ", "_")
    plat = str((getattr(driver, "capabilities", None) or {}).get("platformName") or "").lower()
    if plat == "android" and ":" not in (value or ""):
        if primary == "ID":
            return ["ID", "ACCESSIBILITY_ID"]
        if primary == "ACCESSIBILITY_ID":
            return ["ACCESSIBILITY_ID", "ID"]
    return [primary]


def _locator_variants(driver, strategy: str, value: str) -> list[tuple[str, str]]:
    """Ordered (strategy, value) pairs for exact Figma IDs on Android/iOS.

    With UiAutomator2 ``disableIdLocatorAutocompletion=True``, bare Flutter Semantics
    resource-ids match as-is, while native Android views expose ``{package}:id/{name}``.
    Expand bare Android ID lookups to the package-qualified resource-id without inventing
    new identifiers or XPath fallbacks. Exact Figma value is always tried first.
    """
    variants: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(strat: str, val: str) -> None:
        key = (strat, val)
        if not strat or not val or key in seen:
            return
        seen.add(key)
        variants.append(key)

    plat = str((getattr(driver, "capabilities", None) or {}).get("platformName") or "").lower()
    bare = str(value or "")
    for strat in _candidate_strategies(driver, strategy, bare):
        _add(strat, bare)
        if (
            plat == "android"
            and strat == "ID"
            and bare
            and ":id/" not in bare
            and ":" not in bare
        ):
            pkg = _android_app_package(driver)
            if pkg:
                _add(strat, f"{pkg}:id/{bare}")
    return variants


def _find_with_recovery(driver, strategy: str, value: str, *, timeout: float = 8, visible: bool = True):
    """Validate locator availability within a single shared polling deadline (no timeout multiplication)."""
    configure_android_locator_settings(driver)
    variants = _locator_variants(driver, strategy, value)
    condition = EC.visibility_of_element_located if visible else EC.presence_of_element_located
    deadline = time.monotonic() + max(0.5, float(timeout))
    last_exc: Exception | None = None
    tried = ", ".join(f"{s}:{v}" for s, v in variants) or str(value)
    while True:
        for strat, val in variants:
            try:
                el = WebDriverWait(driver, 0.25).until(condition(by(strat, val)))
                if el is not None:
                    return el
            except (TimeoutException, StaleElementReferenceException) as exc:
                last_exc = exc
        if _auto_allow_os_permissions_if_enabled(driver):
            continue
        if time.monotonic() >= deadline:
            break
        time.sleep(0.15)
    raise TimeoutException(
        f"Runtime locator validation failed for exact Figma ID {value!r} (tried {tried})"
    ) from last_exc


def wait_visible(driver, strategy: str, value: str, timeout: float = 8):
    return _find_with_recovery(driver, strategy, value, timeout=timeout, visible=True)


def wait_present(driver, strategy: str, value: str, timeout: float = 8):
    return _find_with_recovery(driver, strategy, value, timeout=timeout, visible=False)


def assert_visible(driver, strategy: str, value: str, timeout: float = 8, label: str = ""):
    try:
        el = wait_visible(driver, strategy, value, timeout=timeout)
        assert el.is_displayed(), f"Element not displayed: {label or value}"
        return el
    except TimeoutException as exc:
        raise AssertionError(f"Element not found/visible: {label or value} ({exc})") from exc


def assert_not_visible(driver, strategy: str, value: str, timeout: float = 5, label: str = ""):
    try:
        WebDriverWait(driver, timeout).until(EC.invisibility_of_element_located(by(strategy, value)))
    except TimeoutException as exc:
        raise AssertionError(f"Element still visible unexpectedly: {label or value}") from exc


def _is_keyboard_shown(driver) -> bool:
    try:
        fn = getattr(driver, "is_keyboard_shown", None)
        return bool(fn()) if callable(fn) else False
    except Exception:
        return False


def assert_keyboard_shown(driver, label: str = "native keyboard") -> None:
    if not _is_keyboard_shown(driver):
        raise AssertionError(f"Expected {label} to be visible")


def assert_focused(driver, strategy: str, value: str, timeout: float = 20, label: str = ""):
    element = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    focused = element.get_attribute("focused")
    if focused is None:
        focused = element.get_attribute("hasFocus")
    if str(focused).strip().lower() != "true":
        raise AssertionError(f"Expected {label or value} to have focus; observed {focused!r}")
    return element


def assert_password_masked(driver, strategy: str, value: str, expected: bool, timeout: float = 20, label: str = ""):
    element = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    observed = element.get_attribute("password")
    if observed is None:
        observed = element.get_attribute("secure")
    if observed is None or str(observed).strip().lower() not in {"true", "false"}:
        raise AssertionError(f"Password masking state is not exposed for {label or value}")
    if (str(observed).strip().lower() == "true") != bool(expected):
        raise AssertionError(f"Expected {label or value} masked={bool(expected)}, observed {observed!r}")
    return element


def hide_keyboard(driver) -> bool:
    """Safely dismiss the soft keyboard if currently shown."""
    try:
        fn = getattr(driver, "hide_keyboard", None)
        if callable(fn):
            if _is_keyboard_shown(driver) or getattr(driver, "capabilities", None):
                fn()
                time.sleep(0.25)
                return True
    except Exception:
        pass
    return False


def _scroll_down_bounded(driver, max_scrolls: int = 2) -> None:
    """Perform a single bounded scroll gesture to bring off-screen form controls into view."""
    plat = str((getattr(driver, "capabilities", None) or {}).get("platformName") or "").lower()
    try:
        size = driver.get_window_size()
        w, h = int(size["width"]), int(size["height"])
    except Exception:
        return
    for _ in range(max(1, int(max_scrolls))):
        try:
            if plat == "android":
                driver.execute_script(
                    "mobile: scrollGesture",
                    {
                        "left": int(w * 0.1),
                        "top": int(h * 0.25),
                        "width": int(w * 0.8),
                        "height": int(h * 0.55),
                        "direction": "down",
                        "percent": 0.65,
                    },
                )
            elif plat == "ios":
                driver.execute_script("mobile: scroll", {"direction": "down"})
            time.sleep(0.25)
            return
        except Exception:
            return


def _find_control_with_obstruction_recovery(driver, strategy: str, value: str, *, timeout: float = 20, label: str = ""):
    """Find a visible control, clearing soft keyboard obstruction or bounded scroll if initially hidden."""
    try:
        return assert_visible(driver, strategy, value, timeout=min(float(timeout), 2.5), label=label)
    except AssertionError:
        if _is_keyboard_shown(driver):
            hide_keyboard(driver)
            try:
                return assert_visible(driver, strategy, value, timeout=min(float(timeout), 3.0), label=label)
            except AssertionError:
                pass
        _scroll_down_bounded(driver, max_scrolls=1)
        return assert_visible(driver, strategy, value, timeout=timeout, label=label)


def assert_enabled(driver, strategy: str, value: str, timeout: float = 20, label: str = ""):
    el = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    assert el.is_enabled(), f"Element not enabled: {label or value}"
    return el


def assert_disabled(driver, strategy: str, value: str, timeout: float = 20, label: str = ""):
    el = _find_control_with_obstruction_recovery(driver, strategy, value, timeout=timeout, label=label)
    if not el.is_enabled():
        return el
    plat = str((getattr(driver, "capabilities", None) or {}).get("platformName") or "").lower()
    if plat == "android":
        try:
            clickable = str(el.get_attribute("clickable") or "").strip().lower()
        except Exception:
            clickable = ""
        if clickable == "false":
            has_clickable_child = False
            try:
                children = el.find_elements(AppiumBy.XPATH, ".//*[@clickable='true']")
                has_clickable_child = any(getattr(c, "is_displayed", lambda: True)() for c in (children or []))
            except Exception:
                has_clickable_child = False
            if not has_clickable_child:
                return el
    raise AssertionError(f"Element expected disabled but was enabled: {label or value}")


def assert_android_editable(driver, strategy: str, value: str, timeout: float = 20, label: str = ""):
    el = assert_enabled(driver, strategy, value, timeout=timeout, label=label)
    input_type = str(el.get_attribute("input-type") or "").strip()
    assert input_type.isdecimal() and int(input_type) > 0, (
        f"Editable text input not exposed: {label or value} (input-type={input_type!r})"
    )
    return el


def assert_text_contains(driver, strategy: str, value: str, expected: str, timeout: float = 20, label: str = ""):
    el = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    actual = (el.text or el.get_attribute("contentDescription") or el.get_attribute("name") or "").strip()
    expected_clean = (expected or "").strip()
    assert expected_clean and actual and expected_clean in actual, (
        f"Text mismatch for {label or value}: expected '{expected_clean}', actual '{actual}'"
    )
    return actual


def assert_text_equals(driver, strategy: str, value: str, expected: str, timeout: float = 20, label: str = ""):
    el = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    actual = (el.text or el.get_attribute("contentDescription") or el.get_attribute("name") or "").strip()
    assert actual == expected, f"Exact text mismatch for {label or value}: expected '{expected}', actual '{actual}'"
    return actual


def _safe_attr(el, *names: str) -> str:
    """Safely read the first non-empty attribute across Android UiAutomator2 and iOS XCUITest."""
    for name in names:
        try:
            val = el.get_attribute(name)
            if val is not None and str(val).strip():
                return str(val).strip()
        except Exception:
            continue
    return ""


def assert_input_placeholder(driver, strategy: str, value: str, expected: str, timeout: float = 20, label: str = ""):
    """Verify an editable input control's placeholder/hint text distinctly from entered text."""
    expected_clean = (expected or "").strip()
    assert expected_clean, f"Missing expected placeholder/hint text for {label or value}"
    el = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    actual = _safe_attr(el, "hint", "placeholderValue", "placeholder")
    if not actual:
        try:
            actual = (el.text or "").strip()
        except Exception:
            actual = ""
    if not actual:
        actual = _safe_attr(el, "contentDescription", "content-desc", "name", "value")
    assert actual and (actual == expected_clean or expected_clean in actual), (
        f"Placeholder/hint mismatch for {label or value}: expected '{expected_clean}', actual '{actual}'"
    )
    return actual


def tap(driver, strategy: str, value: str, timeout: float = 20, label: str = ""):
    _auto_allow_os_permissions_if_enabled(driver)
    el = _find_control_with_obstruction_recovery(driver, strategy, value, timeout=timeout, label=label)
    plat = str((getattr(driver, "capabilities", None) or {}).get("platformName") or "").lower()
    if plat == "android":
        try:
            if str(el.get_attribute("clickable") or "").strip().lower() == "false":
                children = [
                    c for c in (el.find_elements(AppiumBy.XPATH, ".//*[@clickable='true']") or [])
                    if getattr(c, "is_displayed", lambda: True)()
                ]
                if children:
                    children[0].click()
                    return children[0]
        except Exception:
            pass
    el.click()
    return el


def enter_text(
    driver,
    strategy: str,
    value: str,
    text: str,
    clear: bool = True,
    timeout: float = 20,
    label: str = "",
    dismiss_keyboard: bool = False,
):
    _auto_allow_os_permissions_if_enabled(driver)
    el = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    # Flutter/Android EditText ignores send_keys until the control is focused by tap/click.
    try:
        focused = el.get_attribute("focused")
        if (isinstance(focused, str) and focused.lower() == "false") or (focused is False):
            el.click()
            time.sleep(0.1)
    except Exception:
        pass
    if clear:
        try:
            el.clear()
        except Exception:
            pass
    if text:
        el.send_keys(text)
    if dismiss_keyboard:
        hide_keyboard(driver)
    return el


def toggle_control(driver, strategy: str, value: str, timeout: float = 20, label: str = ""):
    el = assert_enabled(driver, strategy, value, timeout=timeout, label=label)
    before = el.get_attribute("checked") or el.get_attribute("value")
    el.click()
    return before


def select_option(driver, strategy: str, value: str, option_text: str | None = None, timeout: float = 20, label: str = ""):
    el = tap(driver, strategy, value, timeout=timeout, label=label)
    if option_text:
        opt = wait_visible(driver, "XPATH", f"//*[@text='{option_text}' or @label='{option_text}']", timeout=timeout)
        opt.click()
    return el


def swipe_direction(driver, direction: str = "left", duration_ms: int = 600):
    d = (direction or "left").strip().lower()
    if d == "right":
        return swipe_right(driver, duration_ms=duration_ms)
    return swipe_left(driver, duration_ms=duration_ms)


def swipe_left(driver, duration_ms: int = 600):
    size = driver.get_window_size()
    start_x = int(size["width"] * 0.85)
    end_x = int(size["width"] * 0.15)
    y = int(size["height"] * 0.65)
    if driver.capabilities.get("platformName", "").lower() == "android":
        driver.execute_script(
            "mobile: swipeGesture",
            {"left": end_x, "top": y - 10, "width": start_x - end_x, "height": 20, "direction": "left", "percent": 0.85},
        )
    else:
        driver.execute_script("mobile: swipe", {"direction": "left"})
    # No fixed settle delay — callers synchronize via destination anchors / assert_screen_loaded.


def swipe_right(driver, duration_ms: int = 600):
    size = driver.get_window_size()
    start_x = int(size["width"] * 0.15)
    end_x = int(size["width"] * 0.85)
    y = int(size["height"] * 0.65)
    if driver.capabilities.get("platformName", "").lower() == "android":
        driver.execute_script(
            "mobile: swipeGesture",
            {"left": start_x, "top": y - 10, "width": end_x - start_x, "height": 20, "direction": "right", "percent": 0.85},
        )
    else:
        driver.execute_script("mobile: swipe", {"direction": "right"})
    # No fixed settle delay — callers synchronize via destination anchors / assert_screen_loaded.


def press_back(driver):
    driver.back()
    # Prefer explicit destination waits at call sites over a fixed post-back sleep.


def _capture_transient_evidence(driver, label: str) -> dict[str, Any]:
    """Capture immediate lightweight evidence (timestamp + screenshot if supported) for transient screens."""
    entry: dict[str, Any] = {"label": label or "transient", "captured_at": time.monotonic(), "screenshot": None}
    artifact_dir = os.getenv("MAP_ARTIFACT_DIR")
    if artifact_dir:
        try:
            safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in (label or "transient"))[:48]
            out_path = os.path.join(artifact_dir, f"transient_{safe}_{int(time.time() * 1000)}.png")
            save_fn = getattr(driver, "save_screenshot", None)
            if callable(save_fn) and save_fn(out_path):
                entry["screenshot"] = out_path
        except Exception:
            pass
    elif callable(getattr(driver, "get_screenshot_as_png", None)):
        try:
            png = driver.get_screenshot_as_png()
            entry["screenshot_bytes"] = len(png) if png else 0
        except Exception:
            pass
    try:
        log = getattr(driver, "_map_transient_evidence", None)
        if not isinstance(log, list):
            log = []
            setattr(driver, "_map_transient_evidence", log)
        log.append(entry)
    except Exception:
        pass
    return entry


def _is_fatal_webdriver_error(exc: Exception) -> bool:
    txt = str(exc or "").lower()
    return any(
        tok in txt
        for tok in (
            "invalid session id",
            "session not created",
            "instrumentation process is not running",
            "instrumentation process cannot be initialized",
            "cannot be proxied to uiautomator2",
            "could not proxy command to the remote server",
            "uiautomation not connected",
            "uiautomationservice",
            "socket hang up",
            "econnreset",
            "connection refused",
        )
    )


def _os_permission_auto_allow_enabled() -> bool:
    raw = str(os.getenv("MAP_ALLOW_OS_PERMISSION_AUTO", "1") or "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _auto_allow_os_permissions_if_enabled(driver) -> bool:
    """Dismiss native OS permission dialogs (incl. notifications) when auto-allow is enabled."""
    if not _os_permission_auto_allow_enabled():
        return False
    if getattr(driver, "_map_permission_auto_disabled", False):
        return False
    return handle_os_permission_dialog_if_present(driver, timeout=1.8, allow_permission_handling=True)


_ANDROID_PERMISSION_PACKAGES = frozenset(
    {
        "com.android.permissioncontroller",
        "com.google.android.permissioncontroller",
        "com.android.packageinstaller",
    }
)
_ANDROID_PERMISSION_ALLOW_IDS = (
    "com.android.permissioncontroller:id/permission_allow_button",
    "com.android.permissioncontroller:id/permission_allow_all_button",
    "com.android.permissioncontroller:id/permission_allow_foreground_only_button",
    "com.google.android.permissioncontroller:id/permission_allow_button",
    "com.google.android.permissioncontroller:id/permission_allow_all_button",
    "com.google.android.permissioncontroller:id/permission_allow_foreground_only_button",
    "com.android.packageinstaller:id/permission_allow_button",
)
_ANDROID_PERMISSION_DIALOG_IDS = (
    "com.android.permissioncontroller:id/grant_dialog",
    "com.google.android.permissioncontroller:id/grant_dialog",
)


def handle_os_permission_dialog_if_present(
    driver,
    *,
    timeout: float = 2.5,
    timeout_s: float | None = None,
    label: str = "",
    allow_permission_handling: bool = True,
) -> bool:
    """Detect and allow a verified native OS runtime permission dialog if present.

    Strictly checks verified OS permission controller identity / native controls.
    Never accepts arbitrary application dialogs and respects allow_permission_handling=False
    for permission-specific test objectives.

    ``timeout_s`` / ``label`` are accepted for generated-script compatibility (label is
    observational only and does not change matching behavior).
    """
    if timeout_s is not None:
        timeout = float(timeout_s)
    _ = label  # retained for call-site diagnostics / generated script kwargs
    if not allow_permission_handling:
        return False
    plat = str((getattr(driver, "capabilities", None) or {}).get("platformName") or "").lower()
    finder = getattr(driver, "find_elements", None)
    if not callable(finder):
        return False

    handled_any = False
    if plat == "android":
        _android_allow_xpaths = (
            "//*[@clickable='true' and (@text='Allow' or @text='ALLOW' or @text='While using the app' or @text='Only this time')]",
            "//*[contains(@resource-id,'permission_allow') and @clickable='true']",
            "//*[contains(@resource-id,'permission_message') and (contains(@text,'notification') or contains(@text,'Notification'))]/ancestor::*[contains(@resource-id,'grant_dialog') or contains(@resource-id,'permission')]//*[@clickable='true' and (@text='Allow' or @text='ALLOW')]",
        )
        for _ in range(3):
            try:
                cur_pkg = str(getattr(driver, "current_package", "") or "").strip().lower()
            except Exception:
                cur_pkg = ""
            allow_el = None
            for res_id in _ANDROID_PERMISSION_ALLOW_IDS:
                try:
                    hits = finder(AppiumBy.ID, res_id) or []
                except WebDriverException as exc:
                    if _is_fatal_webdriver_error(exc):
                        raise
                    hits = []
                for el in hits:
                    try:
                        if not getattr(el, "is_displayed", lambda: True)():
                            continue
                        el_pkg = str(el.get_attribute("package") or cur_pkg or "").strip().lower()
                        if el_pkg and el_pkg not in _ANDROID_PERMISSION_PACKAGES:
                            continue
                        allow_el = el
                        break
                    except Exception:
                        continue
                if allow_el is not None:
                    break
            if allow_el is None and (cur_pkg in _ANDROID_PERMISSION_PACKAGES or not cur_pkg):
                for xpath in _android_allow_xpaths:
                    try:
                        hits = finder(AppiumBy.XPATH, xpath) or []
                        for el in hits:
                            if not getattr(el, "is_displayed", lambda: True)():
                                continue
                            el_pkg = str(el.get_attribute("package") or cur_pkg or "").strip().lower()
                            if el_pkg and el_pkg not in _ANDROID_PERMISSION_PACKAGES:
                                continue
                            allow_el = el
                            break
                        if allow_el is not None:
                            break
                    except Exception:
                        pass
            if allow_el is None:
                break
            allow_el.click()
            handled_any = True
            dismiss_deadline = time.monotonic() + max(0.5, float(timeout))
            while time.monotonic() < dismiss_deadline:
                still_open = False
                for dlg_id in (*_ANDROID_PERMISSION_DIALOG_IDS, *_ANDROID_PERMISSION_ALLOW_IDS[:2]):
                    try:
                        if any(getattr(e, "is_displayed", lambda: True)() for e in (finder(AppiumBy.ID, dlg_id) or [])):
                            still_open = True
                            break
                    except Exception:
                        pass
                if not still_open:
                    break
                time.sleep(0.15)
        return handled_any

    if plat == "ios":
        try:
            alerts = finder(
                AppiumBy.IOS_CLASS_CHAIN,
                "**/XCUIElementTypeAlert/**/XCUIElementTypeButton[`name == 'Allow' OR name == 'Allow While Using App' OR name == 'OK'`]",
            ) or []
            for btn in alerts:
                if getattr(btn, "is_displayed", lambda: True)():
                    btn.click()
                    time.sleep(0.35)
                    handled_any = True
                    break
        except Exception:
            pass
        return handled_any
    return False


def _probe_any_anchor_visible(driver, anchors: list[tuple[str, str, str]]) -> bool:
    """Fast non-blocking check whether any supplied anchor is currently visible."""
    seen: set[tuple[str, str]] = set()
    for strategy, value, _key in anchors[:6]:
        pair = (strategy, value)
        if pair in seen:
            continue
        seen.add(pair)
        for cand_strategy, cand_value in _locator_variants(driver, strategy, value):
            locator = by(cand_strategy, cand_value)
            try:
                finder = getattr(driver, "find_elements", None)
                if callable(finder):
                    elems = finder(*locator)
                    for el in elems or []:
                        if getattr(el, "is_displayed", lambda: True)():
                            return True
                else:
                    el = driver.find_element(*locator)
                    if el is not None and getattr(el, "is_displayed", lambda: True)():
                        return True
            except (NoSuchElementException, StaleElementReferenceException):
                continue
            except WebDriverException as exc:
                if _is_fatal_webdriver_error(exc):
                    raise
                continue
    return False


def _record_observed_transient_anchors(driver, anchors: list[tuple[str, str, str]]) -> None:
    try:
        obs = getattr(driver, "_map_observed_transient_anchors", None)
        if not isinstance(obs, set):
            obs = set()
            setattr(driver, "_map_observed_transient_anchors", obs)
        for strategy, value, _key in anchors:
            obs.add((str(strategy).upper(), str(value)))
            obs.add(str(value))
    except Exception:
        pass


def assert_transient_captured(driver, strategy: str, value: str, timeout: float = 8, label: str = ""):
    """Verify a transient anchor observed during launch without issuing a second post-disappearance lookup."""
    obs = getattr(driver, "_map_observed_transient_anchors", None)
    if isinstance(obs, set) and ((str(strategy).upper(), str(value)) in obs or str(value) in obs):
        return True
    return assert_visible(driver, strategy, value, timeout=timeout, label=label)


def assert_screen_loaded(
    driver,
    anchors: list[tuple[str, str, str]],
    timeout: float = 20,
    label: str = "",
    *,
    is_transient: bool = False,
    observation_window_s: float | None = None,
    require_all: bool = False,
    handle_os_permissions: bool = False,
    downstream_anchors: list[tuple[str, str, str]] | None = None,
):
    if not anchors:
        raise AssertionError(f"No screen anchors supplied for {label or 'screen'}")
    eff_timeout = float(timeout)
    if is_transient or observation_window_s is not None:
        eff_timeout = min(eff_timeout, max(1.0, float(observation_window_s or 6.0)), 8.0)
    deduped: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for strategy, value, key in anchors:
        pair = (strategy, value)
        if pair in seen:
            continue
        seen.add(pair)
        deduped.append((strategy, value, key))

    if is_transient:
        obs = getattr(driver, "_map_observed_transient_anchors", None)
        if isinstance(obs, set) and any((str(s).upper(), str(v)) in obs or str(v) in obs for s, v, _k in deduped):
            return
        deadline = time.monotonic() + max(0.5, eff_timeout)
        dst_list = [tuple(a) for a in (downstream_anchors or [])]
        while True:
            if _probe_any_anchor_visible(driver, deduped):
                _record_observed_transient_anchors(driver, deduped)
                _capture_transient_evidence(driver, label or "transient_screen")
                return
            if dst_list and _probe_any_anchor_visible(driver, dst_list):
                raise AssertionError(
                    f"Element not found/visible: {deduped[0][2] or deduped[0][1]} "
                    f"(Transient screen anchor was not observed during launch window before downstream screen appeared)"
                )
            if time.monotonic() >= deadline:
                raise AssertionError(
                    f"Element not found/visible: {deduped[0][2] or deduped[0][1]} "
                    f"(Runtime locator validation failed for exact Figma ID {deduped[0][1]!r})"
                )
            time.sleep(0.05)

    if require_all:
        for strategy, value, key in deduped[:3]:
            assert_visible(driver, strategy, value, timeout=eff_timeout, label=key)
        return

    deadline = time.monotonic() + max(0.5, eff_timeout)
    while True:
        if _probe_any_anchor_visible(driver, deduped):
            return
        if handle_os_permissions and handle_os_permission_dialog_if_present(driver, allow_permission_handling=True):
            if _probe_any_anchor_visible(driver, deduped):
                return
        elif _auto_allow_os_permissions_if_enabled(driver) and _probe_any_anchor_visible(driver, deduped):
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(0.15)
    tried = ", ".join(k or v for _s, v, k in deduped[:4])
    raise AssertionError(
        f"Element not found/visible: {deduped[0][2] or deduped[0][1]} "
        f"(Runtime locator validation failed for exact Figma ID {deduped[0][1]!r}; checked anchors: {tried})"
    )


def assert_hyperlink_destination_opened(
    driver,
    timeout: float = 12,
    label: str = "hyperlink destination",
    *,
    source_package: str | None = None,
):
    """Verify a tapped hyperlink opened a page (in-app WebView or external browser).

    QA-approved when destination screens have no Automation IDs — observes page-open
    success only. Does not invent or persist production locators.
    """
    deadline = time.monotonic() + max(1.0, float(timeout))
    pkg = (source_package or os.getenv("MAP_APP_PACKAGE") or "").strip()
    browser_packages = {
        "com.android.chrome",
        "com.chrome.beta",
        "com.android.browser",
        "com.sec.android.app.sbrowser",
        "com.microsoft.emmx",
        "org.mozilla.firefox",
        "com.apple.mobilesafari",
    }
    last_detail = "no webview/browser evidence yet"
    while time.monotonic() < deadline:
        try:
            # In-app WebView (Android / iOS class probes — observational only)
            for strategy, value in (
                ("CLASS_NAME", "android.webkit.WebView"),
                ("CLASS_NAME", "XCUIElementTypeWebView"),
                ("IOS_CLASS_CHAIN", "**/XCUIElementTypeWebView"),
            ):
                try:
                    els = driver.find_elements(*by(strategy, value))
                    if any(getattr(el, "is_displayed", lambda: True)() for el in (els or [])[:3]):
                        return
                except Exception:  # noqa: BLE001
                    pass
            # External browser / package change
            cur_pkg = ""
            try:
                cur_pkg = str(driver.current_package or "")
            except Exception:  # noqa: BLE001
                cur_pkg = ""
            if cur_pkg and cur_pkg in browser_packages:
                return
            if pkg and cur_pkg and cur_pkg != pkg:
                return
            # Common title text when page opened in-app without Automation IDs
            try:
                page = getattr(driver, "page_source", None)
                src = page() if callable(page) else page
                if isinstance(src, str) and ("Privacy Policy" in src or "WebView" in src or "WKWebView" in src):
                    return
            except Exception:  # noqa: BLE001
                pass
            last_detail = f"package={cur_pkg or 'unknown'}"
        except Exception as exc:  # noqa: BLE001
            last_detail = str(exc)[:160]
        time.sleep(0.2)
    raise AssertionError(
        f"Hyperlink destination did not open successfully for {label!r} ({last_detail})"
    )


def assert_no_unintended_navigation(
    driver,
    anchors: list[tuple[str, str, str]],
    expected_screen_label: str = "",
    timeout: float = 10,
):
    """Approved Knowledge Base Rule assertion: confirm the device remained on the source screen
    after a validation error, negative scenario, or unsuccessful action (no unintended navigation).
    """
    if not anchors:
        raise AssertionError(
            f"No source screen anchors supplied to confirm no unintended navigation on {expected_screen_label or 'screen'}"
        )
    assert_screen_loaded(
        driver,
        anchors,
        timeout=timeout,
        label=f"{expected_screen_label or 'source_screen'} (no unintended navigation)",
        require_all=False,
    )


def configure_android_locator_settings(driver):
    """Apply disableIdLocatorAutocompletion=True once per Android driver session.

    Calling update_settings before every find_element creates unnecessary UiAutomator2
    IPC churn and can destabilize instrumentation on Android 15/16.
    """
    if getattr(driver, "_map_android_locator_settings_applied", False):
        return
    try:
        if str(driver.capabilities.get("platformName") or "").lower() == "android":
            driver.update_settings({"disableIdLocatorAutocompletion": True})
            try:
                setattr(driver, "_map_android_locator_settings_applied", True)
            except Exception:
                pass
    except Exception:
        pass


def wait_for_auto_transition(
    driver,
    timeout_s: float = 2.0,
    *,
    tolerance_s: float = 1.0,
    source_anchors: list[tuple[str, str, str]] | None = None,
    destination_anchors: list[tuple[str, str, str]] | None = None,
    min_duration_s: float | None = None,
    max_duration_s: float | None = None,
    label: str = "",
    poll_interval_s: float = 0.15,
) -> dict[str, Any]:
    """Wait for an automatic DFD/Figma AFTER_TIMEOUT transition (e.g. 5s splash screen).

    When source/destination anchors are provided, polls for source disappearance and
    destination appearance within a bounded observation window and verifies elapsed time.
    """
    start_ts = time.monotonic()
    src_list = [tuple(a) for a in (source_anchors or [])]
    dst_list = [tuple(a) for a in (destination_anchors or [])]
    _capture_transient_evidence(driver, f"{label or 'auto_transition'}_start")

    if not src_list and not dst_list:
        # No anchors available: poll the deadline instead of a single blocking sleep so the
        # helper stays interruptible and consistent with the anchored path. Prefer supplying
        # source/destination anchors from approved DFD/Figma so this branch is unused.
        wait_total = max(0.2, min(float(timeout_s or 2.0) + max(0.0, float(tolerance_s)), 10.0))
        deadline = start_ts + wait_total
        while time.monotonic() < deadline:
            time.sleep(min(0.15, max(0.05, deadline - time.monotonic())))
        elapsed = round(time.monotonic() - start_ts, 3)
        return {
            "transitioned": True,
            "elapsed_s": elapsed,
            "source_disappeared": None,
            "destination_appeared": None,
        }

    eff_max = (
        max(0.5, float(max_duration_s))
        if max_duration_s is not None
        else max(1.0, min(float(timeout_s or 5.0) + max(0.0, float(tolerance_s)), 15.0))
    )
    deadline = start_ts + eff_max
    src_gone = not src_list
    dst_visible = not dst_list
    while True:
        if dst_list:
            dst_visible = _probe_any_anchor_visible(driver, dst_list)
            src_gone = (not src_list) or (dst_visible and not _probe_any_anchor_visible(driver, src_list))
        else:
            src_gone = (not src_list) or (not _probe_any_anchor_visible(driver, src_list))
            dst_visible = True
        if src_gone and dst_visible:
            elapsed = round(time.monotonic() - start_ts, 3)
            _capture_transient_evidence(driver, f"{label or 'auto_transition'}_done")
            if min_duration_s is not None and elapsed + max(0.0, float(tolerance_s)) < float(min_duration_s):
                raise AssertionError(
                    f"Auto-transition '{label or 'transient'}' completed too early ({elapsed}s < {min_duration_s}s)"
                )
            return {
                "transitioned": True,
                "elapsed_s": elapsed,
                "source_disappeared": src_gone,
                "destination_appeared": dst_visible,
            }
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            elapsed = round(time.monotonic() - start_ts, 3)
            _capture_transient_evidence(driver, f"{label or 'auto_transition'}_timeout")
            raise AssertionError(
                f"Auto-transition '{label or 'transient'}' did not complete within {eff_max}s "
                f"(elapsed={elapsed}s, source_disappeared={src_gone}, destination_appeared={dst_visible})"
            )
        time.sleep(min(max(0.05, float(poll_interval_s)), remaining))


def launch_app(driver, *, async_android: bool = False):
    """Launch target application from its configured entry point after clean-state reset.

    For dedicated/transient splash observation, prefer non-blocking ``am start`` so
    Appium can poll splash anchors immediately instead of waiting on a blocking
    activate_app/start_activity round-trip. Session must be created with
    ``appium:autoLaunch=False`` so the driver does not launch before observation starts.
    """
    configure_android_locator_settings(driver)
    caps = driver.capabilities or {}
    package = caps.get("appPackage") or caps.get("bundleId") or os.getenv("MAP_APP_PACKAGE")
    activity = caps.get("appActivity") or os.getenv("MAP_APP_ACTIVITY")
    udid = caps.get("udid") or os.getenv("MAP_UDID") or os.getenv("ANDROID_SERIAL")
    if not package:
        raise AssertionError("NAV-PATH-001: launch requires appPackage/bundleId capability")
    if async_android and str(caps.get("platformName") or "").lower() == "android" and udid and activity:
        import subprocess
        comp = f"{package}/{activity}"
        adb_cmd = os.environ.get("MAP_ADB_PATH") or os.environ.get("ADB_PATH") or "adb"
        subprocess.Popen(
            [adb_cmd, "-s", str(udid), "shell", "am", "start", "-n", comp],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        return
    start_activity = getattr(driver, "start_activity", None)
    if str(caps.get("platformName") or "").lower() == "android" and activity and callable(start_activity):
        start_activity(package, activity)
    else:
        driver.activate_app(package)
    _auto_allow_os_permissions_if_enabled(driver)


def cold_launch_android(driver, app_package: str, app_activity: str | None = None):
    driver.terminate_app(app_package)
    # Brief poll for process stop instead of a fixed half-second sleep.
    deadline = time.monotonic() + 0.5
    while time.monotonic() < deadline:
        try:
            state = driver.query_app_state(app_package)
            if int(state) in {0, 1}:  # NOT_INSTALLED / NOT_RUNNING
                break
        except Exception:
            break
        time.sleep(0.05)
    if app_activity:
        driver.start_activity(app_package, app_activity)
    else:
        driver.activate_app(app_package)


def clean_state_init(driver):
    """NAV-PATH-001 step 1: guarantee verified clean state before launch.

    When MAP_PRE_SESSION_CLEAN_STATE=1 is set by the execution adapter, ADB pre-session
    clean-state reset has already cleared app data outside UiAutomator2 (avoiding
    Android 16 instrumentation crashes caused by in-session mobile: clearApp), so we
    only ensure the app is stopped before fresh launch on subsequent cases.
    """
    try:
        setattr(driver, "_map_entered_nav_fields", {})
        setattr(driver, "_map_run_signup_email", None)
    except Exception:
        pass
    caps = driver.capabilities or {}
    package = caps.get("appPackage") or caps.get("bundleId")
    if not package:
        raise AssertionError("NAV-PATH-001: clean-state init requires appPackage/bundleId capability")
    if os.getenv("MAP_PRESERVE_APP_STATE") == "1":
        return
    if os.getenv("MAP_PRE_SESSION_CLEAN_STATE") == "1" and not getattr(driver, "_map_pre_clean_consumed", False):
        setattr(driver, "_map_pre_clean_consumed", True)
        return
    driver.terminate_app(package)
    if str(caps.get("platformName") or "").lower() == "android":
        driver.execute_script("mobile: clearApp", {"appId": package})
    _auto_allow_os_permissions_if_enabled(driver)


_SIGNUP_EMAIL_TS_LOCK = threading.Lock()
_LAST_SIGNUP_EPOCH_MS = 0


def _next_signup_epoch_ms() -> str:
    global _LAST_SIGNUP_EPOCH_MS
    with _SIGNUP_EMAIL_TS_LOCK:
        now_ms = int(time.time() * 1000)
        if now_ms <= _LAST_SIGNUP_EPOCH_MS:
            now_ms = _LAST_SIGNUP_EPOCH_MS + 1
        _LAST_SIGNUP_EPOCH_MS = now_ms
        return str(now_ms)


def _signup_token(raw: str | None, *, max_len: int = 8) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]", "", str(raw or "").lower())
    if not cleaned:
        return "x"
    return cleaned[-max_len:] if len(cleaned) > max_len else cleaned


def _build_unique_signup_suffix() -> str:
    device = _signup_token(os.getenv("MAP_DEVICE_UDID"), max_len=8)
    run = _signup_token(os.getenv("MAP_RUN_ID"), max_len=8)
    case = _signup_token(os.getenv("MAP_CASE_ID"), max_len=10)
    epoch = _next_signup_epoch_ms()
    uniq = uuid.uuid4().hex[:10]
    return f"{device}.{run}.{case}.{epoch}.{uniq}"


def _format_signup_email_from_suffix(suffix: str) -> str:
    tmpl = str(os.getenv("MAP_SIGNUP_EMAIL_TEMPLATE") or "").strip()
    if tmpl and "{suffix}" in tmpl:
        return tmpl.replace("{suffix}", suffix)
    local_part, _, domain = tmpl.partition("@")
    if local_part and domain:
        return f"{local_part}.{suffix}@{domain}"
    return f"appium.signup.{suffix}@yopmail.com"


def _synthetic_unique_signup_email(driver=None) -> str:
    if driver is not None:
        cached = getattr(driver, "_map_run_signup_email", None)
        if isinstance(cached, str) and cached:
            return cached
    email = _format_signup_email_from_suffix(_build_unique_signup_suffix())
    if driver is not None:
        try:
            setattr(driver, "_map_run_signup_email", email)
        except Exception:
            pass
    return email


def resolve_signup_email(driver=None) -> str:
    """Resolve pinned signup email (env) or generate a device/run/case-unique address for this flow."""
    pinned = (os.getenv("FIXTURE_SIGNUP_EMAIL") or "").strip()
    if pinned:
        if driver is not None:
            try:
                setattr(driver, "_map_run_signup_email", pinned)
            except Exception:
                pass
        return pinned
    return _synthetic_unique_signup_email(driver)


def _default_test_value_for_field(locator_key: str, *, driver=None) -> str:
    low = (locator_key or "").lower()
    if "email" in low:
        if "signup" in low or "register" in low:
            return os.getenv("FIXTURE_SIGNUP_EMAIL") or _synthetic_unique_signup_email(driver)
        return os.getenv("FIXTURE_VALID_EMAIL") or os.getenv("FIXTURE_EXISTING_EMAIL") or os.getenv("MAP_TEST_EMAIL", "qa.user.valid@example.com")
    if "password" in low or "pass" in low:
        return os.getenv("FIXTURE_VALID_PASSWORD") or os.getenv("MAP_TEST_PASSWORD", "Sprocket@2026!")
    if "name" in low:
        return os.getenv("MAP_TEST_FULL_NAME", "QA Automation")
    return os.getenv("MAP_TEST_INPUT_VALUE", "ValidInput123")


def _resolve_nav_field_value(fld: dict[str, Any], *, driver=None) -> str:
    if fld.get("synthetic_unique_email"):
        return _synthetic_unique_signup_email(driver)
    fref = fld.get("fixture_ref")
    if fref:
        val = os.getenv(str(fref))
        if val is None or val == "":
            if str(fref) == "FIXTURE_SIGNUP_EMAIL":
                return _synthetic_unique_signup_email(driver)
            import pytest
            pytest.skip(f"Missing approved fixture env var {fref}")
        return str(val)
    if fld.get("test_value") is not None:
        return str(fld["test_value"])
    return _default_test_value_for_field(str(fld.get("locator_key") or ""), driver=driver)


def fill_input_fields(driver, step: dict[str, Any]):
    """Enter parameterized valid/fixture test data into Figma-located input fields."""
    fields = step.get("input_fields") or []
    if not fields and step.get("strategy") and step.get("value"):
        fields = [
            {
                "locator_key": step.get("locator_key") or "input",
                "strategy": step["strategy"],
                "value": step["value"],
                **({"fixture_ref": step["fixture_ref"]} if step.get("fixture_ref") else {}),
                **({"test_value": step["test_value"]} if step.get("test_value") is not None else {}),
            }
        ]
    entered_cache = getattr(driver, "_map_entered_nav_fields", None)
    if not isinstance(entered_cache, dict):
        entered_cache = {}
        try:
            setattr(driver, "_map_entered_nav_fields", entered_cache)
        except Exception:
            pass
    did_type = False
    for fld in fields:
        key = str(fld.get("locator_key") or "")
        val = _resolve_nav_field_value(fld, driver=driver)
        cache_k = (str(fld["strategy"]), str(fld["value"]))
        if entered_cache.get(cache_k) == val and step.get("kind") == "input":
            continue
        enter_text(driver, fld["strategy"], fld["value"], val, label=key)
        entered_cache[cache_k] = val
        did_type = True
    if did_type and step.get("dismiss_keyboard", True):
        hide_keyboard(driver)


def _is_skip_splash_verification() -> bool:
    """Return True when SKIP_SPLASH_VERIFICATION is enabled via env var or project_settings.json."""
    raw = os.getenv("SKIP_SPLASH_VERIFICATION")
    if raw is not None and str(raw).strip() != "":
        return str(raw).strip().lower() in {"1", "true", "yes", "on"}
    try:
        import json as _json
        from pathlib import Path as _Path
        cfg_path = _Path(__file__).resolve().parents[1] / "project_settings.json"
        if cfg_path.is_file():
            data = _json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "SKIP_SPLASH_VERIFICATION" in data:
                return bool(data["SKIP_SPLASH_VERIFICATION"])
    except Exception:
        pass
    return False


def run_navigation_path(
    driver,
    path: list[dict[str, Any]],
    reuse_verified_state: bool | None = None,
    *,
    dedicated_objective: bool = False,
    handle_os_permissions: bool = True,
):
    """NAV-PATH-001 shared path executor: reach the target through actionable transitions and minimum sync.

    Intermediate screens are never verified independently — each actionable step synchronizes
    directly on its next actionable locator or destination state anchor (no blind sleeps).
    Dedicated splash UI/transition objectives (`dedicated_objective=True`) are preserved even when
    intermediate splash checks are skipped for navigation to downstream screens.
    """
    if reuse_verified_state is None:
        reuse_verified_state = os.getenv("MAP_REUSE_VERIFIED_STATE") == "1"
    configure_android_locator_settings(driver)
    prev_perm_disabled = bool(getattr(driver, "_map_permission_auto_disabled", False))
    if not handle_os_permissions:
        try:
            setattr(driver, "_map_permission_auto_disabled", True)
        except Exception:
            pass
    try:
        setattr(driver, "_map_run_signup_email", None)
        setattr(driver, "_map_observed_transient_anchors", set())
    except Exception:
        pass
    sync_steps = [s for s in path if s.get("kind") in {"sync_target", "verify_screen"}]
    skip_splash = _is_skip_splash_verification()
    is_splash_only = bool(sync_steps) and all(
        bool(s.get("is_transient")) or "splash" in str(s.get("screen_name", "")).lower()
        for s in sync_steps
    )
    if skip_splash and is_splash_only and not dedicated_objective:
        import pytest
        pytest.skip("SKIP_SPLASH_VERIFICATION=true: Splash screen verification disabled for this project")
    # Fixture preflight: fail fast before clean_state_init / app launch if required fixture env vars are absent.
    for _st in path:
        if _st.get("fixture_ref"):
            if str(_st["fixture_ref"]) != "FIXTURE_SIGNUP_EMAIL" and not os.getenv(str(_st["fixture_ref"])):
                import pytest
                pytest.skip(f"Missing approved fixture env var {_st['fixture_ref']}")
        for _fld in _st.get("input_fields") or []:
            if isinstance(_fld, dict) and _fld.get("fixture_ref"):
                if str(_fld["fixture_ref"]) != "FIXTURE_SIGNUP_EMAIL" and not os.getenv(str(_fld["fixture_ref"])):
                    import pytest
                    pytest.skip(f"Missing approved fixture env var {_fld['fixture_ref']}")
    final_sync = sync_steps[-1] if sync_steps else None
    if reuse_verified_state and final_sync and final_sync.get("anchors"):
        try:
            assert_screen_loaded(
                driver,
                [tuple(a) for a in final_sync["anchors"]],
                timeout=3,
                label=final_sync.get("screen_name", ""),
                handle_os_permissions=handle_os_permissions,
            )
            try:
                setattr(driver, "_map_permission_auto_disabled", prev_perm_disabled)
            except Exception:
                pass
            return
        except Exception:
            pass
    has_transient_launch = any(
        s.get("kind") == "auto" or bool(s.get("is_transient"))
        for s in path[:3]
    )
    for idx_step, step in enumerate(path):
        kind = step.get("kind")
        try:
            if kind == "clean_state_init":
                clean_state_init(driver)
            elif kind == "launch":
                if has_transient_launch or dedicated_objective:
                    _capture_transient_evidence(driver, "launch_start")
                launch_app(driver, async_android=has_transient_launch or dedicated_objective)
            elif kind == "sync_target":
                anchors = [tuple(a) for a in step.get("anchors") or []]
                if anchors:
                    is_trans = bool(step.get("is_transient"))
                    obs_win = step.get("observation_window_s")
                    dst_anchors = [tuple(a) for a in step.get("auto_destination_anchors") or []]
                    assert_screen_loaded(
                        driver,
                        anchors,
                        timeout=float(obs_win) if (is_trans and obs_win) else (7.0 if is_trans else 10.0),
                        label=step.get("screen_name", ""),
                        is_transient=is_trans,
                        observation_window_s=float(obs_win) if obs_win is not None else None,
                        require_all=False,
                        handle_os_permissions=handle_os_permissions and not is_trans,
                        downstream_anchors=dst_anchors,
                    )
            elif kind == "verify_screen":
                # Legacy compatibility: never assert intermediate screens; synchronize ONLY on final target.
                is_final_target = idx_step == len(path) - 1
                anchors = [tuple(a) for a in step.get("anchors") or []]
                if is_final_target and anchors:
                    is_trans = bool(step.get("is_transient"))
                    obs_win = step.get("observation_window_s")
                    assert_screen_loaded(
                        driver,
                        anchors,
                        timeout=float(obs_win) if (is_trans and obs_win) else (7.0 if is_trans else 10.0),
                        label=step.get("screen_name", ""),
                        is_transient=is_trans,
                        observation_window_s=float(obs_win) if obs_win is not None else None,
                        require_all=False,
                        handle_os_permissions=handle_os_permissions and not is_trans,
                    )
            elif kind == "tap":
                if not step.get("strategy") or not step.get("value"):
                    trig = step.get("trigger_name") or step.get("locator_key") or "unnamed transition"
                    raise AssertionError(
                        f"NAV-PATH-001: Missing executable locator for navigation tap step '{trig}' "
                        f"(from screen {step.get('from_screen_id')} -> {step.get('to_screen_id')})"
                    )
                tap(driver, step["strategy"], step["value"], label=step.get("locator_key", ""))
            elif kind == "input":
                fill_input_fields(driver, step)
            elif kind == "input_and_submit":
                fill_input_fields(driver, step)
                sub = step.get("submit_locator") if isinstance(step.get("submit_locator"), dict) else None
                if sub and sub.get("strategy") and sub.get("value"):
                    tap(driver, sub["strategy"], sub["value"], label=sub.get("locator_key", ""))
            elif kind == "condition_prerequisite":
                cond_lbl = step.get("condition") or step.get("trigger_name") or "uncontrolled condition"
                raise AssertionError(
                    f"NAV-PATH-001: Unsatisfied prerequisite condition '{cond_lbl}' "
                    f"(from screen {step.get('from_screen_id')} -> {step.get('to_screen_id')})"
                )
            elif kind == "swipe":
                swipe_direction(driver, direction=step["direction"])
                dst_anchors = [tuple(a) for a in step.get("destination_anchors") or []]
                next_step = path[idx_step + 1] if idx_step + 1 < len(path) else None
                # Explicit destination wait when the next step will not already synchronize.
                if dst_anchors and (next_step is None or next_step.get("kind") in {"swipe", "auto", "back"}):
                    assert_screen_loaded(
                        driver,
                        dst_anchors,
                        timeout=5.0,
                        label=str(step.get("to_screen_id") or "swipe_dest"),
                    )
            elif kind == "auto":
                t_ms = step.get("timeout_ms")
                exp_s = step.get("expected_duration_s")
                if isinstance(exp_s, (int, float)) and exp_s > 0:
                    wait_s = float(exp_s)
                elif isinstance(t_ms, (int, float)) and t_ms > 0:
                    wait_s = (float(t_ms) / 1000.0) if t_ms > 100 else float(t_ms)
                else:
                    wait_s = 5.0
                wait_for_auto_transition(
                    driver,
                    timeout_s=wait_s,
                    tolerance_s=1.5,
                    source_anchors=step.get("source_anchors"),
                    destination_anchors=step.get("destination_anchors"),
                    max_duration_s=step.get("observation_window_s"),
                    label=step.get("text", "auto_transition"),
                )
            elif kind == "back":
                press_back(driver)
                dst_anchors = [tuple(a) for a in step.get("destination_anchors") or []]
                if dst_anchors:
                    assert_screen_loaded(
                        driver,
                        dst_anchors,
                        timeout=5.0,
                        label=str(step.get("to_screen_id") or "back_dest"),
                    )
            else:
                raise AssertionError(f"NAV-PATH-001: unsupported navigation step kind {kind!r}")
        except BaseException as exc:
            if type(exc).__name__ in {"Skipped", "SkipTest"}:
                raise
            if isinstance(exc, WebDriverException) and _is_fatal_webdriver_error(exc):
                raise
            msg = str(exc)
            if "NAV-PATH-001" in msg:
                raise
            raise AssertionError(
                f"NAV-PATH-001 navigation failure at step {idx_step + 1} ({kind}): {msg}"
            ) from exc
    try:
        setattr(driver, "_map_permission_auto_disabled", prev_perm_disabled)
    except Exception:
        pass


class SoftAssertionCollector:
    """Aggregated / soft assertion collector for single-screen comprehensive UI verification (§6).

    Records individual element assertion outcomes so one failed element does not abort
    remaining independent element checks on the same screen; raises AssertionError at finalize()
    if any mandatory assertion failed.
    """

    def __init__(self, screen_name: str, case_id: str) -> None:
        self.screen_name = screen_name
        self.case_id = case_id
        self.outcomes: list[dict[str, Any]] = []

    def check(
        self,
        element_key: str,
        fn,
        *args,
        figma_node_id: str | None = None,
        locator: str | None = None,
        mandatory: bool = True,
        **kwargs,
    ) -> dict[str, Any]:
        try:
            fn(*args, **kwargs)
            outcome = {
                "element_key": element_key,
                "figma_node_id": figma_node_id,
                "locator": locator,
                "mandatory": mandatory,
                "status": "passed",
                "detail": "OK",
            }
        except Exception as exc:  # noqa: BLE001
            outcome = {
                "element_key": element_key,
                "figma_node_id": figma_node_id,
                "locator": locator,
                "mandatory": mandatory,
                "status": "failed",
                "detail": str(exc),
            }
        self.outcomes.append(outcome)
        return outcome

    def finalize(self) -> list[dict[str, Any]]:
        mandatory_failures = [o for o in self.outcomes if o["status"] == "failed" and o.get("mandatory", True)]
        if mandatory_failures:
            summary = "; ".join(f"{f['element_key']}: {f['detail']}" for f in mandatory_failures[:10])
            raise AssertionError(
                f"Screen UI verification failed for {self.case_id} ({self.screen_name}) — "
                f"{len(mandatory_failures)}/{len(self.outcomes)} mandatory check(s) failed: {summary}"
            )
        return self.outcomes
'''
