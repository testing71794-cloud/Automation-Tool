from __future__ import annotations

from app.schemas import DeviceInfo
from app.services.devices import pick_android_device, preflight


def _dev(
    udid: str,
    *,
    installed: bool | None = None,
    name: str | None = None,
    related: list[str] | None = None,
) -> DeviceInfo:
    return DeviceInfo(
        platform="android",
        udid=udid,
        name=name or udid,
        os_version="14",
        status="connected",
        app_installed=installed,
        details={"related_packages": related or [], "matched_package": udid if installed else None},
    )


def test_pick_prefers_physical_with_app_over_emulator() -> None:
    emu = _dev("emulator-5554", installed=False, name="sdk_gphone64_x86_64")
    phone = _dev("ZA222RFQ75", installed=True, name="motorola_edge_50_fusion")
    chosen = pick_android_device([emu, phone])
    assert chosen is not None
    assert chosen.udid == "ZA222RFQ75"


def test_pick_honors_explicit_udid_even_without_app() -> None:
    emu = _dev("emulator-5554", installed=False)
    phone = _dev("ZA222RFQ75", installed=True)
    chosen = pick_android_device([emu, phone], preferred_udid="emulator-5554")
    assert chosen is not None
    assert chosen.udid == "emulator-5554"


def test_preflight_auto_detect_passes_when_physical_has_app(monkeypatch) -> None:
    emu = _dev("emulator-5554", installed=False, name="sdk_gphone64_x86_64")
    phone = _dev(
        "ZA222RFQ75",
        installed=True,
        name="motorola_edge_50_fusion",
        related=[],
    )
    phone.details["matched_package"] = "com.caglobal.hp.sprocket"

    monkeypatch.setattr("app.services.devices.dependency_health", lambda: [])
    monkeypatch.setattr(
        "app.services.devices.list_android_devices",
        lambda app_package=None: [emu, phone],
    )

    # Avoid real Appium probe.
    class _FakeResp:
        status_code = 200

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url):
            return _FakeResp()

    monkeypatch.setattr("app.services.devices.httpx.Client", _FakeClient)

    result = preflight(
        platform="android",
        device_udid=None,
        app_package="com.caglobal.hp.sprocket",
        case_ids=["SENSE-UI-0003"],
        locator_ready=True,
    )
    app_check = next(c for c in result.checks if c.name == "Application installed")
    assert app_check.ok is True
    assert "ZA222RFQ75" in app_check.detail


def test_preflight_explicit_emulator_without_app_fails_but_hints_physical(monkeypatch) -> None:
    emu = _dev("emulator-5554", installed=False, name="sdk_gphone64_x86_64")
    phone = _dev("ZA222RFQ75", installed=True, name="motorola_edge_50_fusion")
    phone.details["matched_package"] = "com.caglobal.hp.sprocket"

    monkeypatch.setattr("app.services.devices.dependency_health", lambda: [])
    monkeypatch.setattr(
        "app.services.devices.list_android_devices",
        lambda app_package=None: [emu, phone],
    )

    class _FakeResp:
        status_code = 200

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, url):
            return _FakeResp()

    monkeypatch.setattr("app.services.devices.httpx.Client", _FakeClient)

    result = preflight(
        platform="android",
        device_udid="emulator-5554",
        app_package="com.caglobal.hp.sprocket",
        case_ids=["SENSE-UI-0003"],
        locator_ready=True,
    )
    app_check = next(c for c in result.checks if c.name == "Application installed")
    assert app_check.ok is False
    assert "emulator-5554" in app_check.detail
    assert "ZA222RFQ75" in (app_check.detail + (app_check.remediation or ""))
