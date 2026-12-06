HELPERS_MODULE = '''"""Reusable Appium helpers generated for Mobile Automation Portal."""
from __future__ import annotations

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


def assert_text_contains(driver, strategy: str, value: str, expected: str, timeout: float = 20, label: str = ""):
    el = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    actual = (el.text or el.get_attribute("contentDescription") or el.get_attribute("name") or "").strip()
    assert expected in actual or actual in expected, f"Text mismatch for {label or value}: expected '{expected}', actual '{actual}'"
    return actual


def swipe_left(driver, duration_ms: int = 600):
    size = driver.get_window_size()
    start_x = int(size["width"] * 0.85)
    end_x = int(size["width"] * 0.15)
    y = int(size["height"] * 0.65)
    driver.execute_script(
        "mobile: swipeGesture",
        {"left": end_x, "top": y - 10, "width": start_x - end_x, "height": 20, "direction": "left", "percent": 0.85},
    ) if driver.capabilities.get("platformName", "").lower() == "android" else driver.execute_script(
        "mobile: swipe",
        {"direction": "left"},
    )
    time.sleep(0.8)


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
    time.sleep(0.8)


def tap(driver, strategy: str, value: str, timeout: float = 20, label: str = ""):
    el = assert_visible(driver, strategy, value, timeout=timeout, label=label)
    el.click()
    return el


def launch_app(driver):
    # Prefer activate over resetting app data.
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
'''
