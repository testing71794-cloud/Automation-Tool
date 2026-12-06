from __future__ import annotations

import time
import traceback

from appium import webdriver
from appium.options.android import UiAutomator2Options
from appium.webdriver.common.appiumby import AppiumBy


def main() -> None:
    options = UiAutomator2Options()
    options.set_capability("platformName", "Android")
    options.set_capability("appium:automationName", "UiAutomator2")
    options.set_capability("appium:udid", "ZA222RFQ75")
    options.set_capability("appium:systemPort", 8221)
    options.set_capability("appium:appPackage", "com.caglobal.hp.sprocket")
    options.set_capability("appium:appActivity", "com.hp.impulse.sprocket.SplashScreen")
    options.set_capability("appium:noReset", True)
    options.set_capability("appium:dontStopAppOnReset", True)
    options.set_capability("appium:newCommandTimeout", 180)
    options.set_capability("appium:uiautomator2ServerInstallTimeout", 120000)
    options.set_capability("appium:adbExecTimeout", 120000)
    options.set_capability("appium:skipLogcatCapture", True)
    options.set_capability("appium:disableWindowAnimation", True)
    options.set_capability("appium:autoGrantPermissions", True)
    driver = None
    try:
        print("Creating session...")
        driver = webdriver.Remote("http://127.0.0.1:4723", options=options)
        print("Session", driver.session_id)
        time.sleep(3)
        print("window", driver.get_window_size())
        time.sleep(1)
        png = driver.get_screenshot_as_png()
        print("screenshot", len(png))
        time.sleep(1)
        src = driver.page_source
        print("source", len(src))
        els = driver.find_elements(AppiumBy.XPATH, "//*")
        print("elements", len(els))
    except Exception:
        traceback.print_exc()
    finally:
        if driver is not None:
            try:
                driver.quit()
                print("quit ok")
            except Exception as exc:
                print("quit failed", exc)


if __name__ == "__main__":
    main()
