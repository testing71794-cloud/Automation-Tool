"""Portal-wide iOS Appium configuration and connected-device inventory helpers.

Supports:
  - Local macOS portal host (Darwin + loopback Appium): USB inventory via local
    idevice_id / xctrace / devicectl — Remote Mac URL is optional.
  - Remote Mac (Windows portal or non-local URL): HTTP Appium + optional SSH inventory.

Optional per-project AppConfig overrides remain for edge cases; a fixed project
UDID is never required to run.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import AiSetting, AppConfig
from app.schemas import DeviceInfo, HealthCheckItem, PreflightResult
from app.services.host_platform import ios_inventory_mode, is_darwin

log = logging.getLogger(__name__)

# Project-scoped AppConfig keys (optional overrides / preferred UDID hint).
IOS_APPIUM_URL_KEY = "ios_appium_url"
IOS_DEVICE_UDID_KEY = "ios_device_udid"

# Portal-wide admin store (ai_settings) — not AI secrets; reused as the global settings table.
GLOBAL_IOS_APPIUM_URL_KEY = "remote_ios_appium_url"
GLOBAL_IOS_PREFERRED_UDID_KEY = "remote_ios_preferred_udid"
GLOBAL_IOS_SSH_USER_KEY = "remote_ios_ssh_user"

_UDID_RE = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}$|^[0-9A-Fa-f]{40}$")


def normalize_appium_url(value: str) -> str:
    raw = (value or "").strip()
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("iOS Appium URL must be an absolute http(s) URL")
    if parsed.query or parsed.fragment:
        raise ValueError("iOS Appium URL cannot include a query or fragment")
    # Keep path prefixes such as /wd/hub; only discard redundant trailing slashes.
    path = parsed.path.rstrip("/")
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _ai_get(db: Session, key: str) -> str | None:
    row = db.scalar(select(AiSetting).where(AiSetting.key == key))
    if not row or row.value is None:
        return None
    text = str(row.value).strip()
    return text or None


def _ai_set(db: Session, key: str, value: str | None, actor: str | None = None) -> None:
    row = db.scalar(select(AiSetting).where(AiSetting.key == key))
    if value is None or not str(value).strip():
        if row is not None:
            db.delete(row)
        return
    if row is None:
        row = AiSetting(key=key, is_secret=False)
        db.add(row)
    row.value = str(value).strip()
    row.updated_by = actor


def _project_config_rows(db: Session, project_id: int) -> dict[str, str]:
    rows = db.scalars(
        select(AppConfig).where(
            AppConfig.project_id == project_id,
            AppConfig.key.in_([IOS_APPIUM_URL_KEY, IOS_DEVICE_UDID_KEY]),
        )
    ).all()
    return {row.key: row.value for row in rows}


def _seed_global_from_projects(db: Session) -> str | None:
    """One-time seed: if global URL empty, promote any existing project ios_appium_url."""
    existing = _ai_get(db, GLOBAL_IOS_APPIUM_URL_KEY)
    if existing:
        return existing
    rows = db.scalars(
        select(AppConfig)
        .where(AppConfig.key == IOS_APPIUM_URL_KEY)
        .order_by(AppConfig.updated_at.desc())
    ).all()
    for row in rows:
        raw = (row.value or "").strip()
        if not raw:
            continue
        try:
            url = normalize_appium_url(raw)
        except ValueError:
            continue
        _ai_set(db, GLOBAL_IOS_APPIUM_URL_KEY, url, actor="system_seed_from_project")
        preferred = db.scalar(
            select(AppConfig).where(
                AppConfig.project_id == row.project_id,
                AppConfig.key == IOS_DEVICE_UDID_KEY,
            )
        )
        if preferred and (preferred.value or "").strip() and not _ai_get(db, GLOBAL_IOS_PREFERRED_UDID_KEY):
            _ai_set(
                db,
                GLOBAL_IOS_PREFERRED_UDID_KEY,
                preferred.value.strip(),
                actor="system_seed_from_project",
            )
        db.commit()
        return url
    return None


def get_global_ios_appium_url(db: Session) -> str | None:
    return _ai_get(db, GLOBAL_IOS_APPIUM_URL_KEY) or _seed_global_from_projects(db)


def get_global_ios_preferred_udid(db: Session) -> str | None:
    return _ai_get(db, GLOBAL_IOS_PREFERRED_UDID_KEY)


def get_global_ios_ssh_user(db: Session) -> str | None:
    return _ai_get(db, GLOBAL_IOS_SSH_USER_KEY)


def resolve_ios_appium_url(
    db: Session,
    *,
    project_id: int | None = None,
    explicit_url: str | None = None,
) -> str:
    """Priority: explicit → optional project override → portal global → process default."""
    if (explicit_url or "").strip():
        return normalize_appium_url(explicit_url or "")
    if project_id is not None:
        project_url = _project_config_rows(db, project_id).get(IOS_APPIUM_URL_KEY)
        if (project_url or "").strip():
            try:
                return normalize_appium_url(project_url or "")
            except ValueError:
                pass
    global_url = get_global_ios_appium_url(db)
    if global_url:
        return normalize_appium_url(global_url)
    return normalize_appium_url(settings.ios_appium_url)


def get_ios_execution_config(db: Session, project_id: int | None = None) -> dict[str, Any]:
    """Resolved iOS execution settings (portal-wide by default).

    ``device_udid`` is an optional preferred hint only — Execution selection drives the run.
    """
    project_rows: dict[str, str] = {}
    if project_id is not None:
        project_rows = _project_config_rows(db, project_id)

    project_url_raw = (project_rows.get(IOS_APPIUM_URL_KEY) or "").strip() or None
    project_udid = (project_rows.get(IOS_DEVICE_UDID_KEY) or "").strip() or None
    global_url = get_global_ios_appium_url(db)
    global_preferred = get_global_ios_preferred_udid(db)

    if project_url_raw:
        try:
            resolved_url = normalize_appium_url(project_url_raw)
            url_scope = "project_override"
        except ValueError:
            resolved_url = resolve_ios_appium_url(db, project_id=None)
            url_scope = "global" if global_url else "env_default"
    elif global_url:
        resolved_url = normalize_appium_url(global_url)
        url_scope = "global"
    else:
        resolved_url = normalize_appium_url(settings.ios_appium_url)
        url_scope = "env_default"

    preferred = project_udid or global_preferred
    return {
        "appium_url": resolved_url,
        "device_udid": preferred,  # preferred hint (backward-compatible key)
        "preferred_device_udid": preferred,
        "url_scope": url_scope,
        "global_appium_url": global_url,
        "project_appium_url": project_url_raw,
        "project_preferred_udid": project_udid,
        "global_preferred_udid": global_preferred,
        "ssh_user": get_global_ios_ssh_user(db),
    }


def save_ios_execution_config(
    db: Session,
    project_id: int | None = None,
    *,
    appium_url: str,
    device_udid: str | None = None,
    ssh_user: str | None = None,
    project_override: bool = False,
    actor: str | None = None,
) -> dict[str, Any]:
    """Save portal-wide Appium URL by default; optional preferred UDID; optional project override.

    Empty appium_url clears the global/override so the process default
    (typically http://127.0.0.1:4723) is used — required for local macOS hosts.
    """
    raw_url = (appium_url or "").strip()
    url = normalize_appium_url(raw_url) if raw_url else None
    udid = (device_udid or "").strip() or None
    ssh = (ssh_user or "").strip() or None

    if project_override:
        if project_id is None:
            raise ValueError("project_id is required when saving a per-project iOS Appium override")
        rows = {
            row.key: row
            for row in db.scalars(
                select(AppConfig).where(
                    AppConfig.project_id == project_id,
                    AppConfig.key.in_([IOS_APPIUM_URL_KEY, IOS_DEVICE_UDID_KEY]),
                )
            ).all()
        }
        if url is None:
            if IOS_APPIUM_URL_KEY in rows:
                db.delete(rows[IOS_APPIUM_URL_KEY])
        else:
            row = rows.get(IOS_APPIUM_URL_KEY)
            if row:
                row.value = url
            else:
                db.add(AppConfig(project_id=project_id, key=IOS_APPIUM_URL_KEY, value=url))
        if udid:
            row = rows.get(IOS_DEVICE_UDID_KEY)
            if row:
                row.value = udid
            else:
                db.add(AppConfig(project_id=project_id, key=IOS_DEVICE_UDID_KEY, value=udid))
        elif IOS_DEVICE_UDID_KEY in rows:
            db.delete(rows[IOS_DEVICE_UDID_KEY])
    else:
        _ai_set(db, GLOBAL_IOS_APPIUM_URL_KEY, url, actor=actor)
        _ai_set(db, GLOBAL_IOS_PREFERRED_UDID_KEY, udid, actor=actor)
        if ssh_user is not None:
            _ai_set(db, GLOBAL_IOS_SSH_USER_KEY, ssh, actor=actor)

    db.commit()
    return get_ios_execution_config(db, project_id)


def _host_from_appium_url(appium_url: str) -> str | None:
    try:
        return urlsplit(normalize_appium_url(appium_url)).hostname
    except ValueError:
        return None


def _parse_ios_inventory_stdout(stdout: str, *, source_cmd: str) -> dict[str, dict[str, str]]:
    """Parse idevice_id / xctrace list devices output. Never invents UDIDs."""
    found: dict[str, dict[str, str]] = {}
    default_status = "connected"
    section_status = default_status
    for line in (stdout or "").splitlines():
        text = line.strip()
        if not text:
            continue
        low = text.lower().strip("=").strip()
        if low.startswith("devices offline") or low.startswith("offline devices"):
            section_status = "offline"
            continue
        if low.startswith("simulators"):
            section_status = "simulator"
            continue
        if low == "devices" or low.startswith("== devices"):
            section_status = "connected"
            continue
        # idevice_id -l → bare UDID lines
        if _UDID_RE.match(text):
            prev = found.get(text)
            if prev and prev.get("status") == "connected" and section_status != "connected":
                continue
            found[text] = {"udid": text, "name": text, "os_version": "Unknown", "status": section_status}
            continue
        # xctrace: "iPhone XR (18.x) (00008020-...)"
        m = re.search(r"^(?P<name>.+?)\s+\((?P<os>[^)]+)\)\s+\((?P<udid>[0-9A-Fa-f-]{25,40})\)\s*$", text)
        if m and _UDID_RE.match(m.group("udid")):
            udid = m.group("udid")
            prev = found.get(udid)
            if prev and prev.get("status") == "connected" and section_status != "connected":
                continue
            if section_status == "simulator":
                continue
            found[udid] = {
                "udid": udid,
                "name": m.group("name").strip(),
                "os_version": m.group("os").strip(),
                "status": section_status if section_status in {"connected", "offline"} else "offline",
            }
    return found


def _merge_ios_udid_maps(*maps: dict[str, dict[str, str]]) -> list[dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for part in maps:
        for udid, row in part.items():
            prev = found.get(udid)
            if prev and prev.get("status") == "connected" and row.get("status") != "connected":
                # Keep connected; enrich labels if missing.
                if row.get("name") and prev.get("name") == udid:
                    prev["name"] = row["name"]
                if row.get("os_version") and prev.get("os_version") == "Unknown":
                    prev["os_version"] = row["os_version"]
                continue
            found[udid] = dict(row)
    return list(found.values())


def _local_list_ios_udids(*, timeout_s: float = 8.0) -> list[dict[str, str]]:
    """Best-effort USB inventory on the local macOS portal host. Never invents UDIDs."""
    commands = (
        ["idevice_id", "-l"],
        ["xcrun", "xctrace", "list", "devices"],
    )
    maps: list[dict[str, dict[str, str]]] = []
    for cmd in commands:
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.info("iOS local inventory skipped (%s): %s", " ".join(cmd), exc)
            continue
        if proc.returncode != 0:
            continue
        maps.append(_parse_ios_inventory_stdout(proc.stdout or "", source_cmd=cmd[0]))
    return _merge_ios_udid_maps(*maps)


def _ssh_list_ios_udids(*, host: str, user: str, timeout_s: float = 8.0) -> list[dict[str, str]]:
    """Best-effort inventory via key-based SSH (no password). Never invent UDIDs.

    Respects xctrace section headers so "== Devices Offline ==" rows are not
    reported as connected (that previously inflated Connected iPhones 7/7).
    """
    target = f"{user}@{host}"
    commands = (
        ["idevice_id", "-l"],
        ["xcrun", "xctrace", "list", "devices"],
    )
    maps: list[dict[str, dict[str, str]]] = []
    for cmd in commands:
        try:
            proc = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=accept-new", target, *cmd],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.info("iOS SSH inventory skipped for %s (%s): %s", target, " ".join(cmd), exc)
            continue
        if proc.returncode != 0:
            continue
        maps.append(_parse_ios_inventory_stdout(proc.stdout or "", source_cmd=cmd[0]))
    return _merge_ios_udid_maps(*maps)


def ios_device_inventory(
    db: Session,
    *,
    appium_url: str,
    configured_udid: str | None = None,
    bundle_id: str | None = None,
    include_preferred_stub: bool = True,
) -> list[dict[str, Any]]:
    """Return discovered Mac-host devices; preferred UDID is optional hint, not the only target."""
    from app.services.devices import list_ios_devices_via_host
    from app.services.worker_registry import list_workers

    rows: dict[str, dict[str, Any]] = {}
    for device in list_ios_devices_via_host(appium_url=appium_url, bundle_id=bundle_id):
        if device.udid == "configured-host" or device.status == "host_ready":
            continue
        status = str(device.status or "").lower()
        connected_like = status in {"connected", "available", "online", "idle", "ready"}
        rows[device.udid] = {
            "udid": device.udid,
            "name": device.name or device.udid,
            "model": device.name or device.udid,
            "platform": "ios",
            "os_version": device.os_version or "Unknown",
            "status": "connected" if connected_like else device.status,
            "is_emulator": False,
            "app_installed": device.app_installed,
            "execution_mode": "ios_host",
            "device_source": "remote_appium_inventory",
            "action_hint": None,
        }

    mode = ios_inventory_mode(appium_url)
    host = _host_from_appium_url(appium_url)
    ssh_user = get_global_ios_ssh_user(db)

    def _ingest_tool_inventory(items: list[dict[str, str]], *, source: str) -> None:
        for item in items:
            udid = item["udid"]
            tool_status = str(item.get("status") or "connected").lower()
            if tool_status not in {"connected", "offline"}:
                tool_status = "offline"
            if udid in rows and rows[udid].get("status") == "connected":
                if item.get("name") and rows[udid].get("name") == udid:
                    rows[udid]["name"] = item["name"]
                    rows[udid]["model"] = item["name"]
                if item.get("os_version") and rows[udid].get("os_version") == "Unknown":
                    rows[udid]["os_version"] = item["os_version"]
                continue
            if udid in rows and rows[udid].get("status") == "connected" and tool_status != "connected":
                continue
            rows[udid] = {
                "udid": udid,
                "name": item.get("name") or udid,
                "model": item.get("name") or udid,
                "platform": "ios",
                "os_version": item.get("os_version") or "Unknown",
                "status": tool_status,
                "is_emulator": False,
                "app_installed": None,
                "execution_mode": "local_usb" if source == "mac_local_inventory" else "ios_host",
                "device_source": source,
                "action_hint": (
                    None
                    if tool_status == "connected"
                    else "Reported offline by Mac xctrace inventory — reconnect USB/trust, then Refresh Devices."
                ),
            }

    if mode == "local_mac":
        _ingest_tool_inventory(_local_list_ios_udids(), source="mac_local_inventory")
    elif ssh_user and host:
        _ingest_tool_inventory(_ssh_list_ios_udids(host=host, user=ssh_user), source="mac_ssh_inventory")

    for worker in list_workers(db):
        worker_online = worker.get("status") == "online"
        for device in worker.get("devices") or []:
            if str(device.get("platform") or "").lower() != "ios":
                continue
            udid = str(device.get("udid") or "").strip()
            if not udid:
                continue
            status = str(device.get("status") or "offline")
            connected = worker_online and status in {"available", "connected", "online", "idle", "ready"}
            # Prefer already-connected inventory rows over offline worker echoes.
            if udid in rows and rows[udid].get("status") == "connected" and not connected:
                continue
            rows[udid] = {
                "udid": udid,
                "name": device.get("device_name") or udid,
                "model": device.get("device_name") or udid,
                "platform": "ios",
                "os_version": (device.get("capabilities") or {}).get("platformVersion") or "Unknown",
                "status": "connected" if connected else status,
                "is_emulator": False,
                "app_installed": None,
                "execution_mode": "ios_host",
                "device_source": "mac_worker_heartbeat",
                "worker_id": worker.get("id"),
                "action_hint": None if worker_online else "Remote Mac worker is offline or stale.",
            }

    preferred = (configured_udid or "").strip() or None
    if include_preferred_stub and preferred and preferred not in rows:
        rows[preferred] = {
            "udid": preferred,
            "name": "Preferred iPhone (not in live inventory)",
            "model": "Preferred iPhone",
            "platform": "ios",
            "os_version": "Unknown",
            "status": "configured",
            "is_emulator": False,
            "app_installed": None,
            "execution_mode": "ios_host",
            "device_source": "preferred_configuration",
            "action_hint": (
                "Preferred UDID only — not reported as connected. "
                "Select a connected device from the list when available, or verify USB/trust on the Mac."
            ),
        }
    return list(rows.values())


def preflight_remote_ios(
    *,
    appium_url: str,
    device_udid: str | None,
    configured_device_udid: str | None = None,
    connected_udids: list[str] | None = None,
    case_ids: list[str] | None = None,
    locator_ready: bool | None = None,
) -> PreflightResult:
    """Check Mac Appium (local or remote) and selected iPhone without requiring a fixed project UDID match."""
    url = normalize_appium_url(appium_url)
    local_mode = ios_inventory_mode(url) == "local_mac"
    host_label = "Local Mac Appium" if local_mode else "Remote Mac Appium"
    status_ok = False
    server_version: str | None = None
    detail = f"{host_label} status request failed"
    try:
        response = httpx.get(f"{url}/status", timeout=4.0)
        status_ok = response.status_code == 200
        body = response.json() if response.headers.get("content-type", "").lower().startswith("application/json") else {}
        value = body.get("value") if isinstance(body, dict) else {}
        value = value if isinstance(value, dict) else {}
        build = value.get("build") if isinstance(value.get("build"), dict) else {}
        server_version = str(build.get("version") or value.get("version") or "").strip() or None
        status_ok = status_ok and bool(value.get("ready", True))
        detail = (
            f"{host_label} {server_version} ready at {url}"
            if status_ok and server_version
            else (f"{host_label} ready at {url}" if status_ok else f"HTTP {response.status_code}: {value.get('message') or 'not ready'}")
        )
    except Exception as exc:  # noqa: BLE001
        detail = f"{host_label} unavailable at {url}: {exc}"

    target = (device_udid or "").strip()
    preferred = (configured_device_udid or "").strip()
    connected_set = {u.strip() for u in (connected_udids or []) if (u or "").strip()}

    if not target:
        device_ok = False
        device_detail = "No iPhone selected — choose a connected device in Automation Execution"
        device_remediation = "Select any connected iPhone from the Execution device list."
        device_status = "missing"
    elif connected_set and target in connected_set:
        device_ok = True
        device_detail = (
            f"Selected connected iPhone UDID: {target} "
            "(XCUITest/WDA session verification runs automatically on Start Execution)"
        )
        device_remediation = None
        device_status = "connected"
    elif connected_set and target not in connected_set:
        # Soft-allow: inventory may be incomplete without device-farm/SSH; do not hard-block other phones.
        device_ok = True
        device_detail = (
            f"Selected iPhone UDID {target} is not in the current connected inventory "
            f"({len(connected_set)} reported). Session verification will confirm reachability."
        )
        device_remediation = "Refresh devices on the Mac host, or enable SSH inventory in Settings if needed."
        device_status = "selected"
    else:
        device_ok = True
        hint = f" (preferred was {preferred})" if preferred and preferred != target else ""
        device_detail = (
            f"Selected iPhone UDID: {target}{hint} "
            "(session verification runs automatically on Start Execution)"
        )
        device_remediation = None
        device_status = "selected"

    checks = [
        HealthCheckItem(
            name="Appium server",
            ok=status_ok,
            detail=detail,
            remediation=None
            if status_ok
            else (
                "Start local Appium (`appium --address 127.0.0.1 --port 4723`) with the XCUITest driver."
                if local_mode
                else "Check remote Mac Appium and preserve its configured URL path, such as /wd/hub."
            ),
        ),
        HealthCheckItem(
            name="Appium",
            ok=status_ok,
            detail=detail,
            remediation=None if status_ok else "Start or recover Appium on the configured Mac host.",
        ),
        HealthCheckItem(
            name="iOS Appium host",
            ok=status_ok,
            detail=detail,
            remediation=None if status_ok else "Check Mac host reachability, Appium, Xcode, and the XCUITest driver.",
        ),
        HealthCheckItem(
            name="iOS selected device",
            ok=device_ok,
            detail=device_detail,
            remediation=device_remediation,
        ),
    ]
    if locator_ready is not None:
        checks.append(
            HealthCheckItem(
                name="Locator readiness",
                ok=locator_ready,
                detail="Required iOS locators present" if locator_ready else "One or more selected cases lack usable iOS locators",
                remediation=None if locator_ready else "Resolve iOS locator mapping without substituting Android locators.",
            )
        )
    if case_ids is not None:
        checks.append(
            HealthCheckItem(
                name="Selected tests",
                ok=bool(case_ids),
                detail=f"{len(case_ids)} case(s) selected",
                remediation=None if case_ids else "Select at least one iOS test case, module, or eligible suite.",
            )
        )
    devices = (
        [
            DeviceInfo(
                platform="ios",
                udid=target,
                name="Selected iPhone (session verification pending)",
                status=device_status,
                details={"session_verified": False, "preferred_udid": preferred or None},
            )
        ]
        if device_ok and target
        else []
    )
    mandatory = {"Appium server", "Appium", "iOS Appium host", "iOS selected device", "Selected tests", "Locator readiness"}
    return PreflightResult(ok=all(c.ok for c in checks if c.name in mandatory), checks=checks, devices=devices)


def _ssh_run_remote(
    *,
    host: str,
    user: str,
    remote_argv: list[str],
    timeout_s: float = 25.0,
) -> subprocess.CompletedProcess[str]:
    target = f"{user}@{host}"
    return subprocess.run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
            "-o",
            "StrictHostKeyChecking=accept-new",
            target,
            *remote_argv,
        ],
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )


def _walk_devicectl_apps(payload: Any) -> tuple[list[dict[str, str]], int | None]:
    """Walk xcrun devicectl JSON and collect unique bundle IDs (never invent)."""
    apps: list[dict[str, str]] = []
    seen: set[str] = set()

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            bid = (
                node.get("bundleIdentifier")
                or node.get("bundleID")
                or node.get("CFBundleIdentifier")
                or node.get("bundleId")
            )
            if bid:
                app_id = str(bid).strip()
                if app_id and app_id not in seen:
                    seen.add(app_id)
                    name = str(
                        node.get("name")
                        or node.get("CFBundleDisplayName")
                        or node.get("displayName")
                        or node.get("url")
                        or ""
                    ).strip()
                    apps.append({"bundle_id": app_id, "name": name})
            for value in node.values():
                _walk(value)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(payload)
    result_block = payload.get("result") if isinstance(payload, dict) else {}
    listed = result_block.get("apps") if isinstance(result_block, dict) else None
    raw_count = len(listed) if isinstance(listed, list) else None
    return apps, raw_count


def list_installed_ios_apps_local(
    *,
    device_udid: str,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """List installed apps via local xcrun devicectl on the Darwin portal host."""
    udid = (device_udid or "").strip()
    if not udid:
        return {"ok": False, "apps": [], "error": "device_udid is required", "method": None}
    if not is_darwin():
        return {
            "ok": False,
            "apps": [],
            "error": "Local devicectl app listing requires a macOS portal host",
            "method": None,
        }

    out_path = Path("/tmp") / f"portal_ios_apps_{re.sub(r'[^A-Za-z0-9]+', '_', udid)}.json"
    try:
        proc = subprocess.run(
            [
                "xcrun",
                "devicectl",
                "device",
                "info",
                "apps",
                "--device",
                udid,
                "--include-all-apps",
                "--json-output",
                str(out_path),
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "apps": [], "error": f"Local app listing failed: {exc}", "method": "devicectl_local"}

    if proc.returncode != 0:
        detail = ((proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}")[:500]
        return {"ok": False, "apps": [], "error": detail, "method": "devicectl_local"}

    try:
        payload = json.loads(out_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "apps": [], "error": f"Invalid local app JSON: {exc}", "method": "devicectl_local"}

    apps, raw_count = _walk_devicectl_apps(payload)
    return {
        "ok": True,
        "apps": apps,
        "count": len(apps),
        "raw_listed_count": raw_count,
        "device_udid": udid,
        "method": "devicectl_local",
        "error": None,
    }


def list_installed_ios_apps_via_ssh(
    *,
    appium_url: str,
    device_udid: str,
    ssh_user: str | None = None,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """List installed apps on a connected iPhone via Mac SSH + xcrun devicectl.

    Never invents bundle IDs. Returns structured evidence so callers can validate
    the configured iOS bundle without guessing from Android package names.
    """
    udid = (device_udid or "").strip()
    user = (ssh_user or "").strip()
    host = _host_from_appium_url(appium_url or "")
    if not udid:
        return {"ok": False, "apps": [], "error": "device_udid is required", "method": None}
    if not user or not host:
        return {
            "ok": False,
            "apps": [],
            "error": "SSH user/host unavailable for installed-app listing",
            "method": None,
        }

    remote_json = f"/tmp/portal_ios_apps_{re.sub(r'[^A-Za-z0-9]+', '_', udid)}.json"
    try:
        proc = _ssh_run_remote(
            host=host,
            user=user,
            remote_argv=[
                "xcrun",
                "devicectl",
                "device",
                "info",
                "apps",
                "--device",
                udid,
                "--include-all-apps",
                "--json-output",
                remote_json,
            ],
            timeout_s=timeout_s,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "apps": [], "error": f"SSH app listing failed: {exc}", "method": "devicectl"}

    if proc.returncode != 0:
        detail = ((proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}")[:500]
        return {"ok": False, "apps": [], "error": detail, "method": "devicectl"}

    # Prefer a plain remote cat — avoid nested python -c quoting through SSH/zsh.
    try:
        cat = _ssh_run_remote(
            host=host,
            user=user,
            remote_argv=["/bin/cat", remote_json],
            timeout_s=min(timeout_s, 15.0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "apps": [], "error": f"SSH read of app JSON failed: {exc}", "method": "devicectl"}
    if cat.returncode != 0 or not (cat.stdout or "").strip():
        return {
            "ok": False,
            "apps": [],
            "error": ((cat.stderr or cat.stdout or "empty app JSON").strip())[:500],
            "method": "devicectl",
        }

    try:
        payload = json.loads(cat.stdout)
    except json.JSONDecodeError as exc:
        return {"ok": False, "apps": [], "error": f"Invalid app JSON: {exc}", "method": "devicectl"}

    apps, raw_count = _walk_devicectl_apps(payload)
    return {
        "ok": True,
        "apps": apps,
        "count": len(apps),
        "raw_listed_count": raw_count,
        "device_udid": udid,
        "method": "devicectl",
        "error": None,
    }


def list_installed_ios_apps(
    *,
    appium_url: str,
    device_udid: str,
    ssh_user: str | None = None,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """List installed iOS apps using local Darwin toolchain or remote SSH as appropriate."""
    if ios_inventory_mode(appium_url) == "local_mac":
        local = list_installed_ios_apps_local(device_udid=device_udid, timeout_s=timeout_s)
        if local.get("ok"):
            return local
        # Fall through to SSH when local listing fails but SSH is configured (hybrid setups).
    return list_installed_ios_apps_via_ssh(
        appium_url=appium_url,
        device_udid=device_udid,
        ssh_user=ssh_user,
        timeout_s=timeout_s,
    )


def match_installed_ios_bundle(
    apps: list[dict[str, str]],
    *,
    configured_bundle_id: str | None = None,
    project_name_hint: str | None = None,
) -> dict[str, Any]:
    """Match an installed bundle from evidence only — never invent identifiers."""
    rows = [a for a in apps if isinstance(a, dict) and str(a.get("bundle_id") or "").strip()]
    configured = (configured_bundle_id or "").strip() or None
    if configured:
        exact = next((a for a in rows if a["bundle_id"] == configured), None)
        if exact:
            return {
                "matched": True,
                "bundle_id": exact["bundle_id"],
                "name": exact.get("name") or "",
                "reason": "exact_configured",
                "candidates": [exact],
            }
        return {
            "matched": False,
            "bundle_id": None,
            "name": None,
            "reason": "configured_missing",
            "candidates": rows[:12],
        }

    tokens = [t.lower() for t in re.findall(r"[a-z0-9]+", project_name_hint or "") if len(t) >= 4]
    skip = {"test", "demo", "live", "new", "app", "ios", "android"}
    tokens = [t for t in tokens if t not in skip]
    if not tokens:
        return {
            "matched": False,
            "bundle_id": None,
            "name": None,
            "reason": "no_tokens",
            "candidates": rows[:12],
        }
    hits = []
    for row in rows:
        blob = f"{row.get('bundle_id')} {row.get('name')}".lower()
        if any(tok in blob for tok in tokens):
            hits.append(row)
    if len(hits) == 1:
        hit = hits[0]
        return {
            "matched": True,
            "bundle_id": hit["bundle_id"],
            "name": hit.get("name") or "",
            "reason": "unique_project_token",
            "candidates": hits,
        }
    return {
        "matched": False,
        "bundle_id": None,
        "name": None,
        "reason": "ambiguous_or_missing",
        "candidates": hits[:12] or rows[:12],
    }


def validate_ios_app_on_device(
    db: Session,
    *,
    project: Any,
    appium_url: str,
    device_udid: str,
    bundle_id: str | None,
) -> dict[str, Any]:
    """Validate configured iOS bundle against installed-app evidence on the selected iPhone.

    Returns actionable installation guidance when the listing succeeds and the app is absent.
    """
    from app.models import Project

    proj = project if isinstance(project, Project) else None
    android_pkg = (getattr(proj, "app_package", None) or "").strip() or None
    configured = (bundle_id or "").strip() or None
    collision = bool(configured and android_pkg and configured == android_pkg)
    if collision:
        configured = None

    ssh_user = get_global_ios_ssh_user(db)
    listing = list_installed_ios_apps(
        appium_url=appium_url,
        device_udid=device_udid,
        ssh_user=ssh_user,
    )
    apps = listing.get("apps") or []
    match = match_installed_ios_bundle(
        apps,
        configured_bundle_id=configured,
        project_name_hint=(getattr(proj, "name", None) or getattr(proj, "slug", None) or ""),
    )

    out: dict[str, Any] = {
        "ok": False,
        "installed": None,
        "bundle_id": configured or match.get("bundle_id"),
        "listing": {
            "ok": bool(listing.get("ok")),
            "count": listing.get("count"),
            "raw_listed_count": listing.get("raw_listed_count"),
            "method": listing.get("method"),
            "error": listing.get("error"),
        },
        "match": match,
        "android_package_collision": collision,
        "detail": "",
        "remediation": None,
    }

    if collision:
        out["detail"] = (
            f"Configured iOS bundle ID incorrectly reuses the Android package name '{android_pkg}'. "
            "Set a verified iOS bundle ID for this project (separate from Android package/activity)."
        )
        out["remediation"] = (
            "Clear the iOS Bundle ID field, list installed apps on the selected iPhone, "
            "then save the exact installed Sprocket bundle ID — do not copy the Android package."
        )
        return out

    if not listing.get("ok"):
        if not configured:
            out["detail"] = (
                f"iOS Bundle ID is not configured, and installed-app listing for {device_udid} failed "
                f"({listing.get('error') or 'unknown error'}). Cannot start without a verified iOS Bundle ID."
            )
            out["remediation"] = (
                "Set the project iOS Bundle ID to the exact installed app identifier "
                "(from the IPA / Xcode PRODUCT_BUNDLE_IDENTIFIER). Do not reuse the Android package name."
            )
            out["ok"] = False
            out["installed"] = None
            return out
        out["detail"] = (
            f"Could not list installed apps on {device_udid}: {listing.get('error') or 'unknown error'}. "
            f"Bundle ID '{configured}' will be verified by XCUITest/WDA session activation on Start."
        )
        out["remediation"] = (
            "On a local Mac portal host, ensure `xcrun devicectl device info apps` works for this UDID. "
            "For a remote Mac, ensure the SSH user can run the same command, "
            "or verify the bundle via a successful XCUITest session."
        )
        # Inconclusive listing is not a hard false installed flag.
        out["ok"] = True
        out["installed"] = None
        return out

    if int(listing.get("count") or 0) == 0:
        # Empty successful listings are common on recent Xcode/CoreDevice hosts and are NOT
        # reliable proof that zero apps are installed. Treat as inconclusive.
        if not configured:
            out["detail"] = (
                f"iOS Bundle ID is not configured for this project. Installed-app listing for "
                f"{device_udid} also returned 0 apps (listing may be incomplete). "
                "Set a verified iOS Bundle ID before Start Execution."
            )
            out["remediation"] = (
                "Enter the exact iOS bundle ID from the IPA / Xcode PRODUCT_BUNDLE_IDENTIFIER "
                "(for Sprocket builds this is typically com.sprocket.panoramas once installed). "
                "Do not reuse the Android package name."
            )
            out["ok"] = False
            out["installed"] = None
            return out
        out["detail"] = (
            f"Installed-app listing for {device_udid} returned 0 apps via xcrun devicectl "
            f"(incomplete listing is common and is not treated as proof of absence). "
            f"Bundle ID '{configured}' will be verified by XCUITest/WDA session activation on Start."
        )
        out["remediation"] = (
            "If Start fails with app-not-installed, install the IPA on this iPhone and retry. "
            "Empty app listing alone is not a hard block when Bundle ID is set."
        )
        out["ok"] = True
        out["installed"] = None
        return out

    if configured and match.get("reason") == "configured_missing":
        candidates = match.get("candidates") or []
        sample = "; ".join(
            f"{c.get('bundle_id')}" + (f" ({c.get('name')})" if c.get("name") else "")
            for c in candidates[:8]
        )
        out["detail"] = (
            f"iOS app '{configured}' is not installed on {device_udid}."
            + (f" Installed candidates: {sample}" if sample else "")
        )
        out["remediation"] = (
            f"Install the app with bundle ID '{configured}' on this iPhone, or update the project "
            "iOS Bundle ID to an installed app from the device listing."
        )
        out["ok"] = False
        out["installed"] = False
        return out

    if match.get("matched") and match.get("bundle_id"):
        out["ok"] = True
        out["installed"] = True
        out["bundle_id"] = match["bundle_id"]
        out["detail"] = (
            f"Confirmed installed on {device_udid}: {match['bundle_id']}"
            + (f" ({match.get('name')})" if match.get("name") else "")
        )
        return out

    out["detail"] = (
        f"Could not uniquely match an installed iOS app for project "
        f"'{getattr(proj, 'name', '')}' on {device_udid}. Set the verified iOS Bundle ID explicitly."
    )
    out["remediation"] = "Use installed-app evidence from the selected iPhone; never copy the Android package name."
    out["ok"] = False
    out["installed"] = False
    return out

