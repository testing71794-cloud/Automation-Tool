"""Extended Appium Python helper template emitted into generated project script directories.

Additive to backend/app/automation/helpers_template.py (which remains untouched).
"""
from __future__ import annotations

EXTENDED_HELPERS_MODULE = '''"""Reusable Appium Python helpers generated for Mobile Automation Portal."""
from __future__ import annotations

__HELPER_BUNDLE_VERSION__ = "2026.12.14.1"

import os
import time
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


def _find_with_recovery(driver, strategy: str, value: str, *, timeout: float = 8, visible: bool = True):
    """Validate locator availability within a single shared polling deadline (no timeout multiplication)."""
    configure_android_locator_settings(driver)
    strategies = _candidate_strategies(driver, strategy, value)
    condition = EC.visibility_of_element_located if visible else EC.presence_of_element_located
    deadline = time.monotonic() + max(0.5, float(timeout))
    last_exc: Exception | None = None
    while True:
        for strat in strategies:
            try:
                el = WebDriverWait(driver, 0.25).until(condition(by(strat, value)))
                if el is not None:
                    return el
            except (TimeoutException, StaleElementReferenceException) as exc:
                last_exc = exc
        if time.monotonic() >= deadline:
            break
        time.sleep(0.15)
    raise TimeoutException(
        f"Runtime locator validation failed for exact Figma ID {value!r} (tried {', '.join(strategies)})"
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


def assert_enabled(driver, strategy: str, value: str, timeout: float = 20, label: str = ""):
    el = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    assert el.is_enabled(), f"Element not enabled: {label or value}"
    return el


def assert_disabled(driver, strategy: str, value: str, timeout: float = 20, label: str = ""):
    el = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    assert not el.is_enabled(), f"Element expected disabled but was enabled: {label or value}"
    return el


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
    el = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    el.click()
    return el


def enter_text(driver, strategy: str, value: str, text: str, clear: bool = True, timeout: float = 20, label: str = ""):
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
    time.sleep(0.5)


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
    time.sleep(0.5)


def press_back(driver):
    driver.back()
    time.sleep(0.3)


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


def _probe_any_anchor_visible(driver, anchors: list[tuple[str, str, str]]) -> bool:
    """Fast non-blocking check whether any supplied anchor is currently visible."""
    seen: set[tuple[str, str]] = set()
    for strategy, value, _key in anchors[:3]:
        pair = (strategy, value)
        if pair in seen:
            continue
        seen.add(pair)
        for cand_strategy in _candidate_strategies(driver, strategy, value):
            locator = by(cand_strategy, value)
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


def assert_screen_loaded(
    driver,
    anchors: list[tuple[str, str, str]],
    timeout: float = 20,
    label: str = "",
    *,
    is_transient: bool = False,
    observation_window_s: float | None = None,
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
    is_android = str((getattr(driver, "capabilities", None) or {}).get("platformName") or "").lower() == "android"
    if is_transient and is_android:
        try:
            driver.update_settings({"waitForIdleTimeout": 0})
        except Exception:
            pass
    try:
        for strategy, value, key in deduped[:3]:
            assert_visible(driver, strategy, value, timeout=eff_timeout, label=key)
        if is_transient:
            _capture_transient_evidence(driver, label or "transient_screen")
    finally:
        if is_transient and is_android:
            try:
                driver.update_settings({"waitForIdleTimeout": 10000})
            except Exception:
                pass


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
        wait_total = max(0.2, min(float(timeout_s or 2.0) + max(0.0, float(tolerance_s)), 10.0))
        time.sleep(wait_total)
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
    """Launch target application from its configured entry point after clean-state reset."""
    configure_android_locator_settings(driver)
    caps = driver.capabilities or {}
    package = caps.get("appPackage") or caps.get("bundleId")
    activity = caps.get("appActivity")
    udid = caps.get("udid")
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


def cold_launch_android(driver, app_package: str, app_activity: str | None = None):
    driver.terminate_app(app_package)
    time.sleep(0.5)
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


def _default_test_value_for_field(locator_key: str) -> str:
    low = (locator_key or "").lower()
    if "email" in low:
        return os.getenv("MAP_TEST_EMAIL", "qa.automation@example.com")
    if "password" in low or "pass" in low:
        return os.getenv("MAP_TEST_PASSWORD", "Sprocket@2026!")
    if "name" in low:
        return os.getenv("MAP_TEST_FULL_NAME", "QA Automation")
    return os.getenv("MAP_TEST_INPUT_VALUE", "ValidInput123")


def _resolve_nav_field_value(fld: dict[str, Any]) -> str:
    fref = fld.get("fixture_ref")
    if fref:
        val = os.getenv(str(fref))
        if val is None or val == "":
            import pytest
            pytest.skip(f"Missing approved fixture env var {fref}")
        return str(val)
    if fld.get("test_value") is not None:
        return str(fld["test_value"])
    return _default_test_value_for_field(str(fld.get("locator_key") or ""))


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
        val = _resolve_nav_field_value(fld)
        cache_k = (str(fld["strategy"]), str(fld["value"]))
        if entered_cache.get(cache_k) == val and step.get("kind") == "input":
            continue
        enter_text(driver, fld["strategy"], fld["value"], val, label=key)
        entered_cache[cache_k] = val
        did_type = True
    if did_type and step.get("dismiss_keyboard", True):
        try:
            driver.hide_keyboard()
        except Exception:
            pass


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
            if not os.getenv(str(_st["fixture_ref"])):
                import pytest
                pytest.skip(f"Missing approved fixture env var {_st['fixture_ref']}")
        for _fld in _st.get("input_fields") or []:
            if isinstance(_fld, dict) and _fld.get("fixture_ref"):
                if not os.getenv(str(_fld["fixture_ref"])):
                    import pytest
                    pytest.skip(f"Missing approved fixture env var {_fld['fixture_ref']}")
    final_sync = sync_steps[-1] if sync_steps else None
    if reuse_verified_state and final_sync and final_sync.get("anchors"):
        try:
            assert_screen_loaded(driver, [tuple(a) for a in final_sync["anchors"]], timeout=3,
                                 label=final_sync.get("screen_name", ""))
            return
        except Exception:
            pass
    has_transient_launch = any(
        s.get("kind") == "auto" or bool(s.get("is_transient"))
        for s in path[:3]
    )
    for idx_step, step in enumerate(path):
        kind = step.get("kind")
        if kind == "clean_state_init":
            clean_state_init(driver)
        elif kind == "launch":
            launch_app(driver, async_android=has_transient_launch)
        elif kind == "sync_target":
            anchors = [tuple(a) for a in step.get("anchors") or []]
            if anchors:
                is_trans = bool(step.get("is_transient"))
                obs_win = step.get("observation_window_s")
                assert_screen_loaded(
                    driver,
                    anchors,
                    timeout=float(obs_win) if (is_trans and obs_win) else (7.0 if is_trans else 10.0),
                    label=step.get("screen_name", ""),
                    is_transient=is_trans,
                    observation_window_s=float(obs_win) if obs_win is not None else None,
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
            # Only wait on destination anchor here if next step does not already wait on a locator
            if dst_anchors and (next_step is None or next_step.get("kind") in {"swipe", "auto", "back"}):
                assert_screen_loaded(driver, dst_anchors, timeout=5.0, label=str(step.get("to_screen_id") or "swipe_dest"))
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
        else:
            raise AssertionError(f"NAV-PATH-001: unsupported navigation step kind {kind!r}")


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
