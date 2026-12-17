"""Cross-platform host detection and path helpers for local macOS-first execution.

Windows and remote-Mac Appium remain fully supported. When the portal runs on
Darwin with a loopback Appium URL, inventory and toolchain commands run locally
(ADB / idevice_id / xctrace / devicectl) instead of requiring SSH to another Mac.
"""
from __future__ import annotations

import os
import socket
import sys
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

HostOs = Literal["darwin", "windows", "linux", "other"]
IosInventoryMode = Literal["local_mac", "remote_mac"]


def host_os() -> HostOs:
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    return "other"


def is_darwin() -> bool:
    return host_os() == "darwin"


def is_windows() -> bool:
    return host_os() == "windows"


def is_local_loopback_host(host: str | None) -> bool:
    h = (host or "").strip().lower().rstrip(".")
    if not h:
        return False
    if h in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        return True
    # IPv6 loopback variants
    if h in {"[::1]", "::ffff:127.0.0.1"}:
        return True
    return False


def is_local_loopback_url(url: str | None) -> bool:
    raw = (url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlsplit(raw if "://" in raw else f"http://{raw}")
    except ValueError:
        return False
    return is_local_loopback_host(parsed.hostname)


def _hostname_aliases() -> set[str]:
    aliases: set[str] = {"localhost", "127.0.0.1", "::1"}
    try:
        hn = (socket.gethostname() or "").strip().lower()
        if hn:
            aliases.add(hn)
            aliases.add(hn.split(".")[0])
    except OSError:
        pass
    try:
        fqdn = (socket.getfqdn() or "").strip().lower()
        if fqdn:
            aliases.add(fqdn)
            aliases.add(fqdn.split(".")[0])
    except OSError:
        pass
    return {a for a in aliases if a}


def is_same_host_appium_url(url: str | None) -> bool:
    """True when the Appium URL points at this machine (loopback or local hostname)."""
    raw = (url or "").strip()
    if not raw:
        # Empty URL resolves to process default (typically localhost) — treat as local.
        return True
    try:
        parsed = urlsplit(raw if "://" in raw else f"http://{raw}")
    except ValueError:
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    if is_local_loopback_host(host):
        return True
    return host in _hostname_aliases()


def ios_inventory_mode(appium_url: str | None = None) -> IosInventoryMode:
    """local_mac when portal is Darwin and Appium URL targets this Mac; else remote_mac."""
    if is_darwin() and is_same_host_appium_url(appium_url):
        return "local_mac"
    return "remote_mac"


def android_sdk_root() -> Path | None:
    for key in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        raw = (os.environ.get(key) or "").strip()
        if raw:
            path = Path(raw).expanduser()
            if path.is_dir():
                return path
    # Common defaults when env vars are unset
    home = Path.home()
    candidates = [
        home / "Library" / "Android" / "sdk",  # macOS Android Studio
        home / "Android" / "Sdk",  # Linux Android Studio
        Path(os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk")) if is_windows() else None,
    ]
    for c in candidates:
        if c is not None and c.is_dir():
            return c
    return None


def android_sdk_adb_candidates() -> list[str]:
    """Ordered ADB path candidates for the current host (cross-platform).

    Env overrides (MAP_ADB_PATH / ADB_PATH) and shutil.which are applied by
    resolve_adb_binary(); this list covers known install locations only.
    """
    out: list[str] = []
    seen: set[str] = set()

    def _add(path: str | Path | None) -> None:
        if path is None:
            return
        text = str(path).strip()
        if not text or text in seen:
            return
        seen.add(text)
        out.append(text)

    sdk = android_sdk_root()
    if sdk is not None:
        if is_windows():
            _add(sdk / "platform-tools" / "adb.exe")
        else:
            _add(sdk / "platform-tools" / "adb")

    # Explicit env expansion (Unix $VAR and Windows %VAR%)
    for key in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        raw = (os.environ.get(key) or "").strip()
        if not raw:
            continue
        base = Path(raw).expanduser()
        _add(base / "platform-tools" / ("adb.exe" if is_windows() else "adb"))

    if is_windows():
        _add(r"C:\android\platform-tools\adb.exe")
        local = os.environ.get("LOCALAPPDATA") or ""
        if local:
            _add(Path(local) / "Android" / "Sdk" / "platform-tools" / "adb.exe")
        # Keep %VAR% form for expandvars callers that pass through resolve
        _add(os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"))
        _add(os.path.expandvars(r"%ANDROID_HOME%\platform-tools\adb.exe"))
    else:
        home = Path.home()
        _add(home / "Library" / "Android" / "sdk" / "platform-tools" / "adb")
        _add(home / "Android" / "Sdk" / "platform-tools" / "adb")
        _add("/opt/homebrew/bin/adb")
        _add("/usr/local/bin/adb")
        _add("/usr/bin/adb")

    return out


def legacy_figma_export_path() -> Path | None:
    """Optional legacy Figma JSON fallback — never hardcode a Windows user path."""
    raw = (os.environ.get("MAP_LEGACY_FIGMA_EXPORT") or "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    return path if path.is_file() else None
