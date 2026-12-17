"""Dev-verified unit tests for Mac portal migration helpers (no live devices)."""
from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

import pytest

from app.services.appium_session_manager import DeviceSlotManager
from app.services.host_platform import (
    android_sdk_adb_candidates,
    host_os,
    ios_inventory_mode,
    is_local_loopback_url,
    is_same_host_appium_url,
    legacy_figma_export_path,
)
from app.services.remote_ios import _parse_ios_inventory_stdout


def test_host_os_known_values():
    assert host_os() in {"darwin", "windows", "linux", "other"}


def test_loopback_url_detection():
    assert is_local_loopback_url("http://127.0.0.1:4723")
    assert is_local_loopback_url("http://localhost:4723/wd/hub")
    assert is_local_loopback_url("http://[::1]:4723")
    assert not is_local_loopback_url("http://100.73.70.14:4723")
    assert not is_local_loopback_url("http://192.168.1.10:4723/wd/hub")


def test_ios_inventory_mode_darwin_local_vs_remote():
    with patch("app.services.host_platform.is_darwin", return_value=True):
        assert ios_inventory_mode("http://127.0.0.1:4723") == "local_mac"
        assert ios_inventory_mode("http://localhost:4723/wd/hub") == "local_mac"
        assert ios_inventory_mode("") == "local_mac"
        assert ios_inventory_mode("http://100.73.70.14:4723") == "remote_mac"
    with patch("app.services.host_platform.is_darwin", return_value=False):
        assert ios_inventory_mode("http://127.0.0.1:4723") == "remote_mac"
        assert ios_inventory_mode("http://100.73.70.14:4723") == "remote_mac"


def test_android_sdk_adb_candidates_macos_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    sdk_adb = home / "Library" / "Android" / "sdk" / "platform-tools" / "adb"
    sdk_adb.parent.mkdir(parents=True)
    sdk_adb.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.delenv("ANDROID_HOME", raising=False)
    monkeypatch.delenv("ANDROID_SDK_ROOT", raising=False)
    with patch("app.services.host_platform.is_windows", return_value=False):
        with patch("app.services.host_platform.host_os", return_value="darwin"):
            with patch("app.services.host_platform.Path.home", return_value=home):
                cands = android_sdk_adb_candidates()
    assert any(Path(c).resolve() == sdk_adb.resolve() for c in cands)
    assert any("homebrew" in c or "usr/local" in c or "Library" in c for c in cands)


def test_android_sdk_adb_candidates_env_unix(tmp_path, monkeypatch):
    root = tmp_path / "sdk"
    adb = root / "platform-tools" / "adb"
    adb.parent.mkdir(parents=True)
    adb.write_text("x", encoding="utf-8")
    monkeypatch.setenv("ANDROID_HOME", str(root))
    with patch("app.services.host_platform.is_windows", return_value=False):
        cands = android_sdk_adb_candidates()
    assert str(adb) in cands or any(Path(c) == adb for c in cands)


def test_legacy_figma_export_env(tmp_path, monkeypatch):
    monkeypatch.delenv("MAP_LEGACY_FIGMA_EXPORT", raising=False)
    assert legacy_figma_export_path() is None
    f = tmp_path / "export.json"
    f.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("MAP_LEGACY_FIGMA_EXPORT", str(f))
    assert legacy_figma_export_path() == f


def test_parse_ios_inventory_respects_offline_section():
    stdout = """
== Devices ==
iPhone X (16.7) (1ec84fbd1b24c8ff03b16aeb2026f68ed6772cbe)
== Devices Offline ==
Old Phone (15.0) (aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa)
== Simulators ==
iPhone 15 (17.0) (BBBBBBBB-BBBB-BBBB-BBBB-BBBBBBBBBBBB)
"""
    found = _parse_ios_inventory_stdout(stdout, source_cmd="xctrace")
    assert "1ec84fbd1b24c8ff03b16aeb2026f68ed6772cbe" in found
    assert found["1ec84fbd1b24c8ff03b16aeb2026f68ed6772cbe"]["status"] == "connected"
    assert found["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"]["status"] == "offline"
    assert "BBBBBBBB-BBBB-BBBB-BBBB-BBBBBBBBBBBB" not in found


def test_slot_heartbeat_prevents_stale_reap_and_protect_run():
    mgr = DeviceSlotManager()
    slot = mgr.acquire_slot(udid="DEV-A", run_id="run-1", platform="android")
    assert slot.port >= 8201
    # Force heartbeat age beyond TTL but protect the run — must not steal.
    slot.last_heartbeat = time.time() - 10_000
    with pytest.raises(Exception):
        mgr.acquire_slot(udid="DEV-A", run_id="run-2", platform="android", stale_ttl_s=1.0)
    assert mgr.heartbeat("DEV-A", "run-1") is True
    reaped = mgr.reap_stale_slots(stale_ttl_s=0.0)
    assert reaped == []
    mgr.unprotect_run("run-1")
    # After unprotect with ancient heartbeat, reap succeeds.
    slot2 = mgr._slots.get("DEV-A")
    if slot2:
        slot2.last_heartbeat = time.time() - 10_000
    reaped2 = mgr.reap_stale_slots(stale_ttl_s=1.0)
    assert len(reaped2) == 1
    assert reaped2[0].run_id == "run-1"


def test_slot_release_clears_protection():
    mgr = DeviceSlotManager()
    mgr.acquire_slot(udid="DEV-B", run_id="run-b", platform="ios")
    mgr.release_slot("DEV-B", "run-b")
    assert mgr.list_active_slots() == []
    # Fresh acquire must succeed after release.
    again = mgr.acquire_slot(udid="DEV-B", run_id="run-b2", platform="ios")
    assert again.run_id == "run-b2"
    mgr.release_slot("DEV-B", "run-b2")


def test_same_host_empty_url_is_local():
    assert is_same_host_appium_url("") is True
    assert is_same_host_appium_url(None) is True
