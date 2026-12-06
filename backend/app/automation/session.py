from __future__ import annotations

import subprocess
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator

import httpx
from appium import webdriver
from appium.options.android import UiAutomator2Options
from appium.options.ios import XCUITestOptions
from selenium.common.exceptions import InvalidSessionIdException, WebDriverException

from app.config import settings
from app.services.devices import allocate_android_system_port, allocate_ios_wda_port


_device_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()


def _lock_for(udid: str) -> threading.RLock:
    with _locks_guard:
        if udid not in _device_locks:
            _device_locks[udid] = threading.RLock()
        return _device_locks[udid]


@dataclass
class SessionRequest:
    platform: str
    appium_url: str
    udid: str
    app_package: str | None = None
    app_activity: str | None = None
    app_path: str | None = None
    bundle_id: str | None = None
    no_reset: bool = True


class DeviceBusyError(RuntimeError):
    pass


def _adb(udid: str, *args: str, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["adb", "-s", udid, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _prepare_android_device(udid: str, app_package: str | None = None) -> None:
    """Clear stale instrumentation on the owned device only. Does not kill Appium servers."""
    for pkg in (
        "io.appium.uiautomator2.server",
        "io.appium.uiautomator2.server.test",
    ):
        _adb(udid, "shell", "am", "force-stop", pkg)
    # Ensure device is awake; do not clear app data.
    _adb(udid, "shell", "input", "keyevent", "KEYCODE_WAKEUP")
    # Pre-grant common runtime permissions so notification/media dialogs do not block DFD nav.
    if app_package:
        for perm in (
            "android.permission.POST_NOTIFICATIONS",
            "android.permission.READ_MEDIA_IMAGES",
            "android.permission.READ_MEDIA_VIDEO",
            "android.permission.READ_EXTERNAL_STORAGE",
            "android.permission.CAMERA",
            "android.permission.BLUETOOTH_CONNECT",
            "android.permission.BLUETOOTH_SCAN",
            "android.permission.ACCESS_FINE_LOCATION",
        ):
            _adb(udid, "shell", "pm", "grant", app_package, perm, timeout=10)
    time.sleep(0.8)


def _delete_stale_sessions_for_udid(appium_url: str, udid: str) -> None:
    """Delete orphaned sessions for this UDID on the configured Appium endpoint only."""
    base = appium_url.rstrip("/")
    try:
        with httpx.Client(timeout=5.0) as client:
            resp = client.get(f"{base}/sessions")
            if resp.status_code != 200:
                return
            sessions = resp.json().get("value") or []
            for item in sessions:
                caps = item.get("capabilities") or {}
                if caps.get("udid") == udid or caps.get("appium:udid") == udid:
                    sid = item.get("id")
                    if sid:
                        client.delete(f"{base}/session/{sid}")
    except Exception:
        pass


def _validate_ready(driver: Any) -> None:
    last_error: Exception | None = None
    for attempt in range(5):
        try:
            _ = driver.get_window_size()
            png = driver.get_screenshot_as_png()
            if not png:
                raise RuntimeError("Empty screenshot")
            src = driver.page_source
            if not src or "<hierarchy" not in src and "<AppiumAUT" not in src and len(src) < 50:
                # Still accept non-empty sources from iOS/Android variants.
                if not src:
                    raise RuntimeError("Empty page source")
            return
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            time.sleep(1.2 * (attempt + 1))
    assert last_error is not None
    raise last_error


class AppiumSessionManager:
    """Exclusive ownership + bounded recovery for Appium sessions."""

    def __init__(self) -> None:
        self._drivers: dict[str, Any] = {}

    def soft_recover_android(self, udid: str) -> None:
        """Gentle on-device poke after transient proxy / socket hang up mid-find.

        Does NOT force-stop UiAutomator2 (that would kill the live Appium session).
        Wake the device and give the proxy a short breather before the next find.
        """
        try:
            _adb(udid, "shell", "input", "keyevent", "KEYCODE_WAKEUP")
            time.sleep(1.2)
        except Exception:
            # Soft recover must never raise into the case loop.
            pass

    def recreate_driver(self, req: SessionRequest) -> Any:
        """Replace a dead Appium/UiAutomator2 session while still holding device ownership."""
        old = self._drivers.pop(req.udid, None)
        if old is not None:
            self._safe_quit(old)
        # Force-stop dead instrumentation before a fresh UiAutomator2 session.
        if req.platform == "android":
            _prepare_android_device(req.udid, req.app_package)
            time.sleep(1.0)
        driver = self._create_driver(req)
        self._drivers[req.udid] = driver
        return driver

    def _build_options(self, req: SessionRequest):
        if req.platform == "android":
            options = UiAutomator2Options()
            options.set_capability("platformName", "Android")
            options.set_capability("appium:automationName", "UiAutomator2")
            options.set_capability("appium:udid", req.udid)
            options.set_capability("appium:systemPort", allocate_android_system_port(req.udid))
            options.set_capability("appium:newCommandTimeout", settings.command_timeout_s)
            options.set_capability("appium:autoGrantPermissions", True)
            options.set_capability("appium:noReset", req.no_reset)
            options.set_capability("appium:dontStopAppOnReset", True)
            options.set_capability("appium:disableWindowAnimation", True)
            options.set_capability("appium:skipLogcatCapture", True)
            options.set_capability("appium:uiautomator2ServerInstallTimeout", 120000)
            options.set_capability("appium:uiautomator2ServerLaunchTimeout", 120000)
            options.set_capability("appium:adbExecTimeout", 120000)
            if req.app_path:
                options.set_capability("appium:app", req.app_path)
            if req.app_package:
                options.set_capability("appium:appPackage", req.app_package)
            if req.app_activity:
                options.set_capability("appium:appActivity", req.app_activity)
            return options

        options = XCUITestOptions()
        options.set_capability("platformName", "iOS")
        options.set_capability("appium:automationName", "XCUITest")
        options.set_capability("appium:udid", req.udid)
        options.set_capability("appium:wdaLocalPort", allocate_ios_wda_port(req.udid))
        options.set_capability("appium:newCommandTimeout", settings.command_timeout_s)
        options.set_capability("appium:noReset", req.no_reset)
        if req.bundle_id:
            options.set_capability("appium:bundleId", req.bundle_id)
        if req.app_path:
            options.set_capability("appium:app", req.app_path)
        return options

    def _ensure_android_app_foreground(self, driver: Any, req: SessionRequest) -> None:
        """Force the target package into the foreground after session create.

        Wrong/missing appActivity often leaves the session on the launcher, so
        Start Execution appears to 'do nothing' on the real device.
        """
        if req.platform != "android" or not req.app_package:
            return
        package = req.app_package
        try:
            current = (driver.current_package or "").strip()
        except Exception:
            current = ""
        if current == package:
            return
        try:
            driver.activate_app(package)
            time.sleep(1.5)
        except Exception:
            if req.app_activity:
                try:
                    driver.execute_script(
                        "mobile: startActivity",
                        {"component": f"{package}/{req.app_activity}"},
                    )
                    time.sleep(1.5)
                except Exception:
                    pass

    def _create_driver(self, req: SessionRequest):
        if req.platform == "android":
            _delete_stale_sessions_for_udid(req.appium_url, req.udid)
            _prepare_android_device(req.udid, app_package=req.app_package)
        options = self._build_options(req)
        driver = webdriver.Remote(req.appium_url, options=options)
        time.sleep(1.5)
        self._ensure_android_app_foreground(driver, req)
        _validate_ready(driver)
        return driver

    def _safe_quit(self, driver: Any) -> None:
        done = threading.Event()

        def _quit() -> None:
            try:
                driver.quit()
            except Exception:
                pass
            finally:
                done.set()

        thread = threading.Thread(target=_quit, daemon=True)
        thread.start()
        if not done.wait(timeout=12):
            # Bounded teardown — do not hang device ownership forever.
            return

    @contextmanager
    def session(self, req: SessionRequest) -> Iterator[Any]:
        lock = _lock_for(req.udid)
        # Wait briefly for a previous run to release ownership instead of failing instantly.
        wait_s = max(5, min(int(settings.session_startup_timeout_s), 90))
        acquired = lock.acquire(blocking=True, timeout=wait_s)
        if not acquired:
            raise DeviceBusyError(
                f"Device {req.udid} is already owned by another automation session "
                f"(waited {wait_s}s). Cancel the active run or retry shortly."
            )
        driver = None
        try:
            last_error: Exception | None = None
            for attempt in range(settings.recovery_attempts + 1):
                try:
                    driver = self._create_driver(req)
                    self._drivers[req.udid] = driver
                    yield driver
                    return
                except (InvalidSessionIdException, WebDriverException, ConnectionError, OSError, RuntimeError) as exc:
                    last_error = exc
                    if driver is not None:
                        self._safe_quit(driver)
                        driver = None
                    if attempt >= settings.recovery_attempts:
                        break
                    time.sleep(2.0 * (attempt + 1))
            assert last_error is not None
            raise last_error
        finally:
            if driver is not None:
                self._safe_quit(driver)
            self._drivers.pop(req.udid, None)
            if req.platform == "android":
                try:
                    # Best-effort instrumentation release with a hard bound.
                    done = threading.Event()

                    def _cleanup() -> None:
                        try:
                            _prepare_android_device(req.udid)
                        finally:
                            done.set()

                    threading.Thread(target=_cleanup, daemon=True).start()
                    done.wait(timeout=8)
                except Exception:
                    pass
            lock.release()


session_manager = AppiumSessionManager()
