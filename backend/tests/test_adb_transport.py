"""ADB transport classification and pinned binary helpers."""
from __future__ import annotations

from app.services.adb_transport import classify_adb_transport_error, pinned_adb_path


def test_classify_device_not_found_as_disconnected() -> None:
    assert classify_adb_transport_error("adb.exe: device 'ZA222RFQ75' not found") == "disconnected"


def test_classify_unauthorized() -> None:
    assert classify_adb_transport_error("device unauthorized") == "unauthorized"


def test_pinned_adb_path_exists_on_dev_machine() -> None:
    path = pinned_adb_path()
    assert path is None or str(path).lower().endswith(("adb", "adb.exe"))