"""Portal-wide remote iOS Appium configuration and connected-device inventory helpers.

Default UX: one global Mac Appium URL for the whole portal + Execution selects any
connected iPhone from the inventory. Optional per-project AppConfig overrides remain
for edge cases; a fixed project UDID is never required to run.
"""
from __future__ import annotations

import logging
import re
import subprocess
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import AiSetting, AppConfig
from app.schemas import DeviceInfo, HealthCheckItem, PreflightResult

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
        raise ValueError("Remote iOS Appium URL must be an absolute http(s) URL")
    if parsed.query or parsed.fragment:
        raise ValueError("Remote iOS Appium URL cannot include a query or fragment")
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
    """Save portal-wide Appium URL by default; optional preferred UDID; optional project override."""
    url = normalize_appium_url(appium_url)
    udid = (device_udid or "").strip() or None
    ssh = (ssh_user or "").strip() or None

    if project_override:
        if project_id is None:
            raise ValueError("project_id is required when saving a per-project iOS Appium override")
        values = {IOS_APPIUM_URL_KEY: url}
        if udid:
            values[IOS_DEVICE_UDID_KEY] = udid
        rows = {
            row.key: row
            for row in db.scalars(
                select(AppConfig).where(
                    AppConfig.project_id == project_id,
                    AppConfig.key.in_(list(values.keys()) + [IOS_DEVICE_UDID_KEY]),
                )
            ).all()
        }
        for key, value in values.items():
            row = rows.get(key)
            if row:
                row.value = value
            else:
                db.add(AppConfig(project_id=project_id, key=key, value=value))
        if not udid and IOS_DEVICE_UDID_KEY in rows:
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


def _ssh_list_ios_udids(*, host: str, user: str, timeout_s: float = 8.0) -> list[dict[str, str]]:
    """Best-effort inventory via key-based SSH (no password). Never invent UDIDs."""
    target = f"{user}@{host}"
    commands = (
        ["idevice_id", "-l"],
        ["xcrun", "xctrace", "list", "devices"],
    )
    found: dict[str, dict[str, str]] = {}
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
        for line in (proc.stdout or "").splitlines():
            text = line.strip()
            if not text:
                continue
            # idevice_id -l → bare UDID lines
            if _UDID_RE.match(text):
                found[text] = {"udid": text, "name": text, "os_version": "Unknown"}
                continue
            # xctrace: "iPhone XR (18.x) (00008020-...)"
            m = re.search(r"^(?P<name>.+?)\s+\((?P<os>[^)]+)\)\s+\((?P<udid>[0-9A-Fa-f-]{25,40})\)\s*$", text)
            if m and _UDID_RE.match(m.group("udid")):
                found[m.group("udid")] = {
                    "udid": m.group("udid"),
                    "name": m.group("name").strip(),
                    "os_version": m.group("os").strip(),
                }
    return list(found.values())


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

    ssh_user = get_global_ios_ssh_user(db)
    host = _host_from_appium_url(appium_url)
    if ssh_user and host:
        for item in _ssh_list_ios_udids(host=host, user=ssh_user):
            udid = item["udid"]
            if udid in rows and rows[udid].get("status") == "connected":
                # Enrich name/os when SSH has better labels.
                if item.get("name") and rows[udid].get("name") == udid:
                    rows[udid]["name"] = item["name"]
                    rows[udid]["model"] = item["name"]
                if item.get("os_version") and rows[udid].get("os_version") == "Unknown":
                    rows[udid]["os_version"] = item["os_version"]
                continue
            rows[udid] = {
                "udid": udid,
                "name": item.get("name") or udid,
                "model": item.get("name") or udid,
                "platform": "ios",
                "os_version": item.get("os_version") or "Unknown",
                "status": "connected",
                "is_emulator": False,
                "app_installed": None,
                "execution_mode": "ios_host",
                "device_source": "mac_ssh_inventory",
                "action_hint": None,
            }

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
    """Check remote Mac Appium and selected iPhone without requiring a fixed project UDID match."""
    url = normalize_appium_url(appium_url)
    status_ok = False
    server_version: str | None = None
    detail = "Remote Appium status request failed"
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
            f"Remote Appium {server_version} ready at {url}"
            if status_ok and server_version
            else (f"Remote Appium ready at {url}" if status_ok else f"HTTP {response.status_code}: {value.get('message') or 'not ready'}")
        )
    except Exception as exc:  # noqa: BLE001
        detail = f"Remote Appium unavailable at {url}: {exc}"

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
        device_detail = f"Selected connected iPhone UDID: {target} (XCUITest/WDA session verification is separate)"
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
        device_detail = f"Selected iPhone UDID: {target}{hint} (session verification is separate)"
        device_remediation = None
        device_status = "selected"

    checks = [
        HealthCheckItem(name="Appium server", ok=status_ok, detail=detail, remediation=None if status_ok else "Check remote Mac Appium and preserve its configured URL path, such as /wd/hub."),
        HealthCheckItem(name="Appium", ok=status_ok, detail=detail, remediation=None if status_ok else "Start or recover Appium on the configured Mac host."),
        HealthCheckItem(name="iOS Appium host", ok=status_ok, detail=detail, remediation=None if status_ok else "Check Mac host reachability, Appium, Xcode, and the XCUITest driver."),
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
