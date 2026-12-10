"""Extended Appium Python helper template emitted into generated project script directories.

Additive to backend/app/automation/helpers_template.py (which remains untouched).
"""
from __future__ import annotations

EXTENDED_HELPERS_MODULE = '''"""Reusable Appium Python helpers generated for Mobile Automation Portal."""
from __future__ import annotations

import os
import time
from typing import Any

from appium.webdriver.common.appiumby import AppiumBy
from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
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
    key = strategy.upper().replace(" ", "_")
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


def _find_with_recovery(driver, strategy: str, value: str, *, timeout: float = 20, visible: bool = True):
    """Automatically validate locator availability during execution with strategy fallback & bounded retry."""
    configure_android_locator_settings(driver)
    strategies = _candidate_strategies(driver, strategy, value)
    condition = EC.visibility_of_element_located if visible else EC.presence_of_element_located
    last_exc: Exception | None = None
    for attempt in range(2):
        for idx, strat in enumerate(strategies):
            per_timeout = timeout if (idx == 0 and attempt == 0) else min(float(timeout), 4.0)
            try:
                return WebDriverWait(driver, per_timeout).until(condition(by(strat, value)))
            except (TimeoutException, StaleElementReferenceException) as exc:
                last_exc = exc
    raise TimeoutException(
        f"Runtime locator validation failed for exact Figma ID {value!r} (tried {', '.join(strategies)})"
    ) from last_exc


def wait_visible(driver, strategy: str, value: str, timeout: float = 20):
    return _find_with_recovery(driver, strategy, value, timeout=timeout, visible=True)


def wait_present(driver, strategy: str, value: str, timeout: float = 20):
    return _find_with_recovery(driver, strategy, value, timeout=timeout, visible=False)


def assert_visible(driver, strategy: str, value: str, timeout: float = 20, label: str = ""):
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
    assert expected and expected in actual, (
        f"Text mismatch for {label or value}: expected '{expected}', actual '{actual}'"
    )
    return actual


def assert_text_equals(driver, strategy: str, value: str, expected: str, timeout: float = 20, label: str = ""):
    el = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    actual = (el.text or el.get_attribute("contentDescription") or el.get_attribute("name") or "").strip()
    assert actual == expected, f"Exact text mismatch for {label or value}: expected '{expected}', actual '{actual}'"
    return actual


def tap(driver, strategy: str, value: str, timeout: float = 20, label: str = ""):
    el = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    el.click()
    return el


def enter_text(driver, strategy: str, value: str, text: str, clear: bool = True, timeout: float = 20, label: str = ""):
    el = assert_visible(driver, strategy, value, timeout=timeout, label=label)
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


def assert_screen_loaded(driver, anchors: list[tuple[str, str, str]], timeout: float = 20, label: str = ""):
    if not anchors:
        raise AssertionError(f"No screen anchors supplied for {label or 'screen'}")
    for strategy, value, key in anchors[:3]:
        assert_visible(driver, strategy, value, timeout=timeout, label=key)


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


def wait_for_auto_transition(driver, timeout_s: float = 2.0, *, tolerance_s: float = 1.0):
    """Wait for an automatic DFD/Figma AFTER_TIMEOUT transition (e.g. 5s splash screen)
    with requirement-based tolerance, rather than hardcoded per-app sleeps."""
    wait_total = max(0.2, min(float(timeout_s or 2.0) + max(0.0, float(tolerance_s)), 30.0))
    time.sleep(wait_total)


def launch_app(driver):
    """Launch target application from its configured entry point after clean-state reset."""
    configure_android_locator_settings(driver)
    caps = driver.capabilities or {}
    package = caps.get("appPackage") or caps.get("bundleId")
    activity = caps.get("appActivity")
    if not package:
        raise AssertionError("NAV-PATH-001: launch requires appPackage/bundleId capability")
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


def fill_input_fields(driver, step: dict[str, Any]):
    """Enter parameterized valid test data into Figma-located input fields and optionally dismiss keyboard."""
    fields = step.get("input_fields") or []
    if not fields and step.get("strategy") and step.get("value"):
        fields = [
            {
                "locator_key": step.get("locator_key") or "input",
                "strategy": step["strategy"],
                "value": step["value"],
            }
        ]
    for fld in fields:
        key = str(fld.get("locator_key") or "")
        val = fld.get("test_value") or _default_test_value_for_field(key)
        enter_text(driver, fld["strategy"], fld["value"], str(val), label=key)
    if step.get("dismiss_keyboard", True):
        try:
            driver.hide_keyboard()
        except Exception:
            pass


def run_navigation_path(driver, path: list[dict[str, Any]], reuse_verified_state: bool | None = None):
    """NAV-PATH-001 shared path executor: clean state, launch, then verify every screen before each action.

    With reuse_verified_state (continuous journeys, MAP_REUSE_VERIFIED_STATE=1) the full path is skipped
    only when the final target screen is already verified on the device; otherwise the full path runs.
    """
    if reuse_verified_state is None:
        reuse_verified_state = os.getenv("MAP_REUSE_VERIFIED_STATE") == "1"
    configure_android_locator_settings(driver)
    verify_steps = [s for s in path if s.get("kind") == "verify_screen"]
    if reuse_verified_state and verify_steps and verify_steps[-1].get("anchors"):
        try:
            assert_screen_loaded(driver, [tuple(a) for a in verify_steps[-1]["anchors"]], timeout=3,
                                 label=verify_steps[-1].get("screen_name", ""))
            return
        except Exception:
            pass
    for step in path:
        kind = step.get("kind")
        if kind == "clean_state_init":
            clean_state_init(driver)
        elif kind == "launch":
            launch_app(driver)
        elif kind == "verify_screen":
            anchors = [tuple(a) for a in step.get("anchors") or []]
            if not anchors and step.get("is_transient"):
                wait_for_auto_transition(driver, timeout_s=1.0, tolerance_s=0.0)
            else:
                assert_screen_loaded(driver, anchors, label=step.get("screen_name", ""))
        elif kind == "tap":
            tap(driver, step["strategy"], step["value"], label=step.get("locator_key", ""))
        elif kind == "input":
            fill_input_fields(driver, step)
        elif kind == "swipe":
            swipe_direction(driver, direction=step["direction"])
        elif kind == "auto":
            t_ms = step.get("timeout_ms")
            wait_s = (
                (float(t_ms) / 1000.0)
                if isinstance(t_ms, (int, float)) and t_ms > 100
                else (float(t_ms) if isinstance(t_ms, (int, float)) and t_ms > 0 else 1.5)
            )
            wait_for_auto_transition(driver, timeout_s=wait_s, tolerance_s=0.5)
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
