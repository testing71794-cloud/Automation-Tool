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
from selenium.common.exceptions import TimeoutException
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


def wait_visible(driver, strategy: str, value: str, timeout: float = 20):
    return WebDriverWait(driver, timeout).until(EC.visibility_of_element_located(by(strategy, value)))


def wait_present(driver, strategy: str, value: str, timeout: float = 20):
    return WebDriverWait(driver, timeout).until(EC.presence_of_element_located(by(strategy, value)))


def assert_visible(driver, strategy: str, value: str, timeout: float = 20, label: str = ""):
    try:
        el = wait_visible(driver, strategy, value, timeout=timeout)
        assert el.is_displayed(), f"Element not displayed: {label or value}"
        return el
    except TimeoutException as exc:
        raise AssertionError(f"Element not found/visible: {label or value}") from exc


def assert_not_visible(driver, strategy: str, value: str, timeout: float = 5, label: str = ""):
    try:
        WebDriverWait(driver, timeout).until(EC.invisibility_of_element_located(by(strategy, value)))
    except TimeoutException as exc:
        raise AssertionError(f"Element still visible unexpectedly: {label or value}") from exc


def assert_enabled(driver, strategy: str, value: str, timeout: float = 20, label: str = ""):
    el = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    assert el.is_enabled(), f"Element not enabled: {label or value}"
    return el


def assert_text_contains(driver, strategy: str, value: str, expected: str, timeout: float = 20, label: str = ""):
    el = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    actual = (el.text or el.get_attribute("contentDescription") or el.get_attribute("name") or "").strip()
    assert expected in actual or actual in expected, (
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


def launch_app(driver):
    package = driver.capabilities.get("appPackage") or driver.capabilities.get("bundleId")
    if package:
        try:
            driver.activate_app(package)
        except Exception:
            pass


def cold_launch_android(driver, app_package: str, app_activity: str | None = None):
    driver.terminate_app(app_package)
    time.sleep(0.5)
    if app_activity:
        driver.start_activity(app_package, app_activity)
    else:
        driver.activate_app(app_package)


def clean_state_init(driver):
    """NAV-PATH-001 step 1: terminate the app and clear its data (Android) before launch."""
    caps = driver.capabilities
    package = caps.get("appPackage") or caps.get("bundleId")
    if not package:
        raise AssertionError("NAV-PATH-001: clean-state init requires appPackage/bundleId capability")
    try:
        driver.terminate_app(package)
    except Exception:
        pass
    if str(caps.get("platformName") or "").lower() == "android":
        driver.execute_script("mobile: clearApp", {"appId": package})


def run_navigation_path(driver, path: list[dict[str, Any]], reuse_verified_state: bool | None = None):
    """NAV-PATH-001 shared path executor: clean state, launch, then verify every screen before each action.

    With reuse_verified_state (continuous journeys, MAP_REUSE_VERIFIED_STATE=1) the full path is skipped
    only when the final target screen is already verified on the device; otherwise the full path runs.
    """
    if reuse_verified_state is None:
        reuse_verified_state = os.getenv("MAP_REUSE_VERIFIED_STATE") == "1"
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
            assert_screen_loaded(driver, [tuple(a) for a in step.get("anchors") or []],
                                 label=step.get("screen_name", ""))
        elif kind == "tap":
            tap(driver, step["strategy"], step["value"], label=step.get("locator_key", ""))
        elif kind == "swipe":
            swipe_direction(driver, direction=step["direction"])
        elif kind == "auto":
            pass  # Figma after-timeout transition; the next verify_screen waits explicitly.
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
