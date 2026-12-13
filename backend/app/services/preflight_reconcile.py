"""Additive preflight reconciliation helper — keeps protected devices.py untouched.

Ensures:
1. Appium version detection reconciles against a healthy running Appium server (/status)
   and local binary/filesystem discovery instead of falsely failing when `appium --version`
   exits non-zero or times out while printing a valid version (e.g. `2.11.5`).
2. Never recommends reinstalling Appium when a compatible version is already detected.
3. Missing UiAutomator2 driver check (skipped by devices.py when CLI returned non-zero) is
   discovered from APPIUM_HOME / ~/.appium or running server metadata without slow CLI spam.
4. Overall PreflightResult.ok is ALWAYS consistent with every mandatory check.
"""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

import httpx

from app.config import settings
from app.schemas import HealthCheckItem, PreflightResult

_SEMVER_RE = re.compile(r"\b(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)\b")

_MANDATORY_CHECKS = {
    "Android device",
    "Selected Android UDID",
    "Application installed",
    "Appium server",
    "Appium",
    "UiAutomator2 driver",
    "iOS Appium host",
    "Locator readiness",
    "Selected tests",
}


def _probe_appium_status(url: str) -> tuple[bool, str | None, dict[str, Any]]:
    """Query {url}/status and return (reachable, version, raw_value)."""
    target = url.rstrip("/")
    try:
        with httpx.Client(timeout=3.0) as client:
            resp = client.get(f"{target}/status")
            if resp.status_code != 200:
                return False, None, {}
            data = resp.json() if resp.headers.get("content-type", "").lower().startswith("application/json") else {}
            value = data.get("value") if isinstance(data, dict) else {}
            if not isinstance(value, dict):
                value = {}
            build = value.get("build") if isinstance(value.get("build"), dict) else {}
            ver = str(build.get("version") or "").strip() or None
            return True, ver, value
    except Exception:  # noqa: BLE001
        return False, None, {}


def _discover_installed_uiautomator2() -> tuple[bool, str]:
    """Fast filesystem check for installed UiAutomator2 driver respecting APPIUM_HOME."""
    candidates: list[Path] = []
    appium_home = os.environ.get("APPIUM_HOME")
    if appium_home:
        candidates.append(Path(appium_home))
    candidates.append(Path.home() / ".appium")
    for root in candidates:
        pkg_json = root / "node_modules" / "appium-uiautomator2-driver" / "package.json"
        if pkg_json.is_file():
            try:
                meta = json.loads(pkg_json.read_text(encoding="utf-8"))
                ver = meta.get("version") or "installed"
                return True, f"uiautomator2@{ver} (detected in {root})"
            except Exception:  # noqa: BLE001
                return True, f"uiautomator2 installed (detected in {root})"
        ext_yaml = root / "node_modules" / ".cache" / "appium" / "extensions.yaml"
        if ext_yaml.is_file():
            try:
                text = ext_yaml.read_text(encoding="utf-8")
                if "uiautomator2" in text.lower():
                    return True, f"uiautomator2 listed in {ext_yaml}"
            except Exception:  # noqa: BLE001
                pass
    return False, "UiAutomator2 driver not detected in APPIUM_HOME or ~/.appium"


def reconcile_preflight_result(
    pf: PreflightResult,
    *,
    platform: str,
    appium_url: str | None = None,
) -> PreflightResult:
    """Reconcile Appium/driver checks and overall ok flag without modifying protected devices.py."""
    url = (
        appium_url
        or (settings.default_appium_url if platform == "android" else settings.ios_appium_url)
    ).rstrip("/")

    server_check = next((c for c in pf.checks if c.name == "Appium server"), None)
    server_ok = bool(server_check and server_check.ok)
    server_version: str | None = None
    if server_ok:
        _ok, server_version, _raw = _probe_appium_status(url)

    appium_bin = shutil.which("appium")
    has_uia2_check = any(c.name == "UiAutomator2 driver" for c in pf.checks)
    updated_checks: list[HealthCheckItem] = []
    appium_reconciled_ok = False

    for chk in pf.checks:
        if chk.name == "Appium" and not chk.ok:
            m = _SEMVER_RE.search(chk.detail or "")
            cli_ver = m.group(1) if m else None
            detected_ver = server_version or cli_ver
            if server_ok and detected_ver:
                updated_checks.append(
                    HealthCheckItem(
                        name="Appium",
                        ok=True,
                        detail=f"{detected_ver} (verified via running Appium server at {url})",
                        remediation=None,
                    )
                )
                appium_reconciled_ok = True
                continue
            if server_ok:
                updated_checks.append(
                    HealthCheckItem(
                        name="Appium",
                        ok=True,
                        detail=f"Running at {url} (CLI check exited non-zero; binary={'found' if appium_bin else 'not on PATH'})",
                        remediation=None,
                    )
                )
                appium_reconciled_ok = True
                continue
            if detected_ver and appium_bin:
                updated_checks.append(
                    HealthCheckItem(
                        name="Appium",
                        ok=False,
                        detail=f"{detected_ver} detected at {appium_bin}, but CLI exited non-zero and server {url} is unreachable",
                        remediation=(
                            f"Verify APPIUM_HOME/PATH and start the existing Appium {detected_ver} server "
                            f"at {url} (reinstallation is not required)."
                        ),
                    )
                )
                continue
        updated_checks.append(chk)

    # If devices.py skipped UiAutomator2 check because CLI exited non-zero, check filesystem directly.
    if platform == "android" and not has_uia2_check and (appium_reconciled_ok or server_ok):
        u_ok, u_detail = _discover_installed_uiautomator2()
        updated_checks.append(
            HealthCheckItem(
                name="UiAutomator2 driver",
                ok=u_ok,
                detail=u_detail,
                remediation=None if u_ok else "Install UiAutomator2 driver: appium driver install uiautomator2",
            )
        )

    # Honest overall readiness: NEVER report ok=True when any mandatory check failed.
    overall_ok = all(c.ok for c in updated_checks if c.name in _MANDATORY_CHECKS)
    return PreflightResult(ok=overall_ok, checks=updated_checks, devices=pf.devices)
