from __future__ import annotations

import traceback
import time

from appium import webdriver
from appium.options.android import UiAutomator2Options


def main() -> None:
    options = UiAutomator2Options()
    options.set_capability("platformName", "Android")
    options.set_capability("appium:automationName", "UiAutomator2")
    options.set_capability("appium:udid", "ZA222RFQ75")
    options.set_capability("appium:systemPort", 8217)
    options.set_capability("appium:appPackage", "com.caglobal.hp.sprocket")
    options.set_capability("appium:appActivity", "com.hp.impulse.sprocket.SplashScreen")
    options.set_capability("appium:noReset", True)
    options.set_capability("appium:newCommandTimeout", 120)
    options.set_capability("appium:uiautomator2ServerInstallTimeout", 120000)
    options.set_capability("appium:adbExecTimeout", 120000)
    options.set_capability("appium:autoGrantPermissions", True)
    print("Creating session...")
    try:
        driver = webdriver.Remote("http://127.0.0.1:4723", options=options)
        print("Session OK", driver.session_id)
        print("Page source bytes", len(driver.page_source or ""))
        png = driver.get_screenshot_as_png()
        print("Screenshot bytes", len(png))
        time.sleep(1)
        driver.quit()
        print("Quit OK")
    except Exception:
        traceback.print_exc()


if __name__ == "__main__":
    main()
