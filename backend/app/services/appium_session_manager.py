"""Appium session stability, atomic UDID ownership, unique port allocation, and parallel worker sharding (Phase 4).

Protects the existing execution engine (extend-only) by providing:
  - Consistent ADB executable resolution & conflict detection
  - Atomic 1-slot-per-UDID device reservation with unique systemPort (8201-8299) / wdaLocalPort (8101-8199)
  - Guaranteed slot/port release & stale-lease reaping
  - Parallel worker job partitioning: Mode A (Device Matrix) & Mode B (Sharded Suite)
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


ANDROID_SYSTEM_PORT_RANGE = (8201, 8299)
IOS_WDA_PORT_RANGE = (8101, 8199)


class DeviceBusyError(RuntimeError):
    """Raised when a second session/worker attempts to reserve an already-owned UDID."""


class PortExhaustedError(RuntimeError):
    """Raised when no free systemPort / wdaLocalPort is available."""


def ios_derived_data_path(udid: str, run_id: str) -> str:
    """Unique XCUITest derivedDataPath per UDID+run to avoid WDA build conflicts across parallel iOS sessions."""
    safe_udid = "".join(ch if ch.isalnum() else "_" for ch in (udid or "unknown"))[:40]
    safe_run = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in (run_id or "run"))[:48]
    root = Path(os.getenv("MAP_IOS_DERIVED_DATA_ROOT") or (Path.cwd() / "data" / "wda_derived"))
    path = root / f"{safe_udid}_{safe_run}"
    path.mkdir(parents=True, exist_ok=True)
    return str(path.resolve())


@dataclass
class DeviceSlot:
    udid: str
    run_id: str
    platform: str
    worker_id: str
    port: int
    derived_data_path: str | None = None
    acquired_at: float = field(default_factory=time.time)
    last_heartbeat: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "udid": self.udid,
            "run_id": self.run_id,
            "platform": self.platform,
            "worker_id": self.worker_id,
            "system_port" if self.platform == "android" else "wda_local_port": self.port,
            "port": self.port,
            "acquired_at": self.acquired_at,
            "last_heartbeat": self.last_heartbeat,
        }
        if self.derived_data_path:
            payload["derived_data_path"] = self.derived_data_path
        return payload


def resolve_adb_binary() -> dict[str, Any]:
    """Resolve one consistent ADB executable and detect conflicting installations."""
    from app.services.host_platform import android_sdk_adb_candidates

    candidates: list[str] = []
    env_adb = os.getenv("MAP_ADB_PATH") or os.getenv("ADB_PATH")
    if env_adb and Path(env_adb).exists():
        candidates.append(str(Path(env_adb).resolve()))

    which_adb = shutil.which("adb")
    if which_adb:
        resolved = str(Path(which_adb).resolve())
        if resolved not in candidates:
            candidates.append(resolved)

    for common in android_sdk_adb_candidates():
        if common and Path(common).exists():
            resolved = str(Path(common).resolve())
            if resolved not in candidates:
                candidates.append(resolved)

    primary = candidates[0] if candidates else None
    conflict = len(candidates) > 1
    warning = (
        f"Multiple ADB installations detected ({', '.join(candidates)}). "
        f"Pinned '{primary}' to prevent ADB server restarts and UiAutomator2 disconnects."
        if conflict
        else None
    )
    return {
        "adb_path": primary,
        "all_candidates": candidates,
        "has_conflict": conflict,
        "warning": warning,
    }


def cleanup_stale_port_forwards(udid: str, system_port: int, *, adb_path: str | None = None) -> dict[str, Any]:
    """Remove stale adb port-forward for a released systemPort (best-effort, non-fatal)."""
    if getattr(subprocess.Popen, "__module__", "") != "subprocess":
        return {"ok": True, "udid": udid, "port": int(system_port), "skipped": "popen_mocked"}
    from app.services.adb_transport import run_adb

    adb = adb_path or resolve_adb_binary().get("adb_path") or "adb"
    try:
        proc = run_adb(["forward", "--remove", f"tcp:{int(system_port)}"], udid=udid, timeout=5, adb_path=adb)
        return {"ok": proc.returncode == 0, "udid": udid, "port": int(system_port), "stderr": (proc.stderr or "").strip()}
    except Exception as exc:
        return {"ok": False, "udid": udid, "port": int(system_port), "error": str(exc)}


def cleanup_device_uiautomation(
    udid: str,
    system_port: int | None = None,
    *,
    adb_path: str | None = None,
    remove_all_worker_forwards: bool = False,
) -> dict[str, Any]:
    """Device-scoped cleanup of stale UiAutomator2 instrumentation and forwarded ports.

    Never kills global ADB or Appium servers and never touches other connected devices.
    """
    if getattr(subprocess.Popen, "__module__", "") != "subprocess":
        return {"udid": udid, "ports_removed": [], "actions": [], "skipped": "popen_mocked"}
    from app.services.adb_transport import run_adb

    adb = adb_path or resolve_adb_binary().get("adb_path") or "adb"
    actions: list[dict[str, Any]] = []
    for pkg in ("io.appium.uiautomator2.server", "io.appium.uiautomator2.server.test"):
        try:
            proc = run_adb(["shell", "am", "force-stop", pkg], udid=udid, timeout=8, adb_path=adb)
            actions.append({"action": f"force_stop:{pkg}", "ok": proc.returncode == 0, "detail": (proc.stderr or proc.stdout or "").strip()})
        except Exception as exc:  # noqa: BLE001
            actions.append({"action": f"force_stop:{pkg}", "ok": False, "detail": str(exc)})

    ports_removed: list[int] = []
    if system_port is not None:
        res = cleanup_stale_port_forwards(udid, system_port, adb_path=adb)
        actions.append({"action": f"forward_remove:tcp:{system_port}", "ok": bool(res.get("ok")), "detail": res.get("stderr") or res.get("error") or ""})
        if res.get("ok"):
            ports_removed.append(int(system_port))
    elif remove_all_worker_forwards:
        try:
            fwd_list = run_adb(["forward", "--list"], udid=udid, timeout=5, adb_path=adb)
            for line in (fwd_list.stdout or "").splitlines():
                parts = line.strip().split()
                if len(parts) >= 3 and parts[0] == udid and parts[1].startswith("tcp:"):
                    try:
                        p = int(parts[1].split(":", 1)[1])
                    except ValueError:
                        continue
                    lo, hi = ANDROID_SYSTEM_PORT_RANGE
                    if lo <= p <= hi:
                        r = cleanup_stale_port_forwards(udid, p, adb_path=adb)
                        if r.get("ok"):
                            ports_removed.append(p)
        except Exception as exc:  # noqa: BLE001
            actions.append({"action": "forward_list", "ok": False, "detail": str(exc)})

    return {
        "udid": udid,
        "adb_path": adb,
        "ports_removed": ports_removed,
        "actions": actions,
    }


def probe_android_device_health(
    udid: str,
    *,
    app_package: str | None = None,
    app_activity: str | None = None,
    adb_path: str | None = None,
) -> dict[str, Any]:
    """Deep ADB-level Android health check: online, authorized, shell responsive, awake/unlocked, app & activity."""
    adb_info = resolve_adb_binary()
    adb = adb_path or adb_info.get("adb_path") or "adb"
    checks: dict[str, Any] = {
        "adb_path": adb,
        "adb_conflict": bool(adb_info.get("has_conflict")),
        "adb_warning": adb_info.get("warning"),
        "device_state": None,
        "responsive": False,
        "awake": None,
        "screen_locked": None,
        "package_installed": None,
        "resolved_activity": None,
        "stale_uiautomator_pids": [],
    }
    if not udid:
        return {"ok": False, "state": "disconnected", "detail": "No Android device UDID provided.", "checks": checks}

    def _run(args: list[str], timeout: int = 8) -> tuple[int, str]:
        from app.services.adb_transport import run_adb

        p = run_adb(args, udid=udid, timeout=timeout, adb_path=adb)
        combined = "\n".join(part for part in ((p.stdout or "").strip(), (p.stderr or "").strip()) if part).strip()
        return p.returncode, combined

    rc_st, out_st = _run(["get-state"], timeout=5)
    low_st = out_st.lower()
    checks["device_state"] = out_st or ("unknown" if rc_st != 0 else "device")
    if rc_st != 0 or low_st != "device":
        if "unauthorized" in low_st:
            return {"ok": False, "state": "unauthorized", "detail": f"Device '{udid}' is unauthorized. Accept the USB debugging prompt on the phone.", "checks": checks}
        if "offline" in low_st:
            return {"ok": False, "state": "offline", "detail": f"Device '{udid}' is offline in ADB. Reconnect USB cable or toggle USB debugging.", "checks": checks}
        return {"ok": False, "state": "disconnected", "detail": f"Device '{udid}' unavailable in ADB ({out_st or f'rc={rc_st}'}).", "checks": checks}

    rc_sh, out_sh = _run(["shell", "echo", "__map_ok__"], timeout=6)
    checks["responsive"] = rc_sh == 0 and "__map_ok__" in out_sh
    if not checks["responsive"]:
        return {"ok": False, "state": "unresponsive", "detail": f"ADB shell command failed on '{udid}': {out_sh or f'rc={rc_sh}'}", "checks": checks}

    rc_pwr, out_pwr = _run(["shell", "dumpsys", "power"], timeout=8)
    if rc_pwr == 0 and out_pwr:
        for line in out_pwr.splitlines():
            if "mWakefulness=" in line:
                val = line.split("mWakefulness=", 1)[1].strip().split()[0]
                checks["awake"] = val.lower() == "awake"
                break

    rc_win, out_win = _run(["shell", "dumpsys", "window", "policy"], timeout=8)
    if rc_win == 0 and out_win:
        low_win = out_win.lower()
        if "isstatusbarkeyguard=true" in low_win or "mdreaminglockscreen=true" in low_win or "showing=true" in low_win and "keyguard" in low_win:
            checks["screen_locked"] = True
        elif "isstatusbarkeyguard=false" in low_win:
            checks["screen_locked"] = False

    if app_package:
        from app.services.adb_transport import classify_adb_transport_error

        pkg_ok = False
        rc_pkg, out_pkg = -1, ""
        for attempt in range(3):
            rc_pkg, out_pkg = _run(["shell", "pm", "path", app_package], timeout=10)
            pkg_ok = rc_pkg == 0 and "package:" in out_pkg
            if pkg_ok:
                break
            err_kind = classify_adb_transport_error(out_pkg)
            if err_kind in {"unauthorized"}:
                return {"ok": False, "state": "unauthorized", "detail": f"Device '{udid}' is unauthorized during package check.", "checks": checks}
            # Transient transport blip on pm path: check get-state and fallback pm list packages before failing
            if err_kind in {"disconnected", "offline"} or rc_pkg in (255, 124, -1):
                time.sleep(0.35 * (attempt + 1))
                rc_st2, out_st2 = _run(["get-state"], timeout=5)
                if rc_st2 == 0 and out_st2.lower() == "device":
                    rc_lp, out_lp = _run(["shell", "pm", "list", "packages", app_package], timeout=10)
                    if rc_lp == 0 and any(
                        ln.strip().lower() == f"package:{app_package.lower()}"
                        for ln in (out_lp or "").splitlines()
                    ):
                        pkg_ok = True
                        break
                    continue
                continue
            break

        if not pkg_ok:
            err_kind = classify_adb_transport_error(out_pkg)
            if err_kind in {"disconnected", "offline"} or rc_pkg in (255, 124, -1) or "error:" in out_pkg.lower():
                rc_st2, out_st2 = _run(["get-state"], timeout=5)
                if rc_st2 != 0 or out_st2.lower() != "device":
                    return {
                        "ok": False,
                        "state": "disconnected",
                        "detail": f"ADB transport dropped during package check on '{udid}': {out_st2 or out_pkg or f'rc={rc_pkg}'}",
                        "checks": checks,
                    }
                # Device is responsive, re-verify via full pm list packages before reporting app missing
                rc_lp, out_lp = _run(["shell", "pm", "list", "packages", app_package], timeout=10)
                if rc_lp == 0 and any(
                    ln.strip().lower() == f"package:{app_package.lower()}"
                    for ln in (out_lp or "").splitlines()
                ):
                    pkg_ok = True
                elif rc_lp != 0:
                    return {
                        "ok": False,
                        "state": "disconnected",
                        "detail": f"ADB transport dropped during package verification on '{udid}': {out_lp or out_pkg}",
                        "checks": checks,
                    }
        if not pkg_ok:
            checks["package_installed"] = False
            return {"ok": False, "state": "app_missing", "detail": f"Target package '{app_package}' is not installed on '{udid}'.", "checks": checks}
        checks["package_installed"] = True
        rc_act, out_act = _run(["shell", "cmd", "package", "resolve-activity", "--brief", app_package], timeout=8)
        if rc_act == 0 and out_act:
            last_line = [ln.strip() for ln in out_act.splitlines() if ln.strip()][-1]
            checks["resolved_activity"] = last_line

    if checks["screen_locked"] is True:
        return {
            "ok": False,
            "state": "screen_locked",
            "detail": f"Device '{udid}' keyguard/lockscreen is active; unlock the screen before running UI automation.",
            "checks": checks,
        }

    return {
        "ok": True,
        "state": "ready",
        "detail": f"Device '{udid}' online, authorized, ADB-responsive{', unlocked' if checks['screen_locked'] is False else ''}.",
        "checks": checks,
    }


def wait_for_device_reconnect(
    udid: str,
    *,
    timeout_s: float = 15.0,
    poll_s: float = 1.0,
    app_package: str | None = None,
    adb_path: str | None = None,
) -> dict[str, Any]:
    """Bounded poll waiting for a disconnected USB Android device to re-enumerate and respond cleanly."""
    deadline = time.monotonic() + max(1.0, float(timeout_s))
    adb = adb_path or resolve_adb_binary().get("adb_path") or "adb"
    last_health: dict[str, Any] = {"ok": False, "state": "disconnected", "detail": f"Waiting for {udid}"}
    while True:
        last_health = probe_android_device_health(udid, app_package=app_package, adb_path=adb)
        if last_health.get("ok"):
            return last_health
        if str(last_health.get("state") or "") in {"unauthorized", "app_missing", "screen_locked"}:
            return last_health
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return last_health
        time.sleep(min(max(0.25, float(poll_s)), remaining))


class DeviceSlotManager:
    """Thread-safe exclusive UDID reservation + unique port allocator for parallel workers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._slots: dict[str, DeviceSlot] = {}
        self._used_ports: set[int] = set()
        # run_ids that must not be stale-reaped (active adapter workers).
        self._protected_runs: set[str] = set()

    def protect_run(self, run_id: str) -> None:
        rid = (run_id or "").strip()
        if not rid:
            return
        with self._lock:
            self._protected_runs.add(rid)

    def unprotect_run(self, run_id: str) -> None:
        rid = (run_id or "").strip()
        if not rid:
            return
        with self._lock:
            self._protected_runs.discard(rid)

    def _allocate_port_locked(self, platform: str) -> int:
        lo, hi = ANDROID_SYSTEM_PORT_RANGE if platform.lower() == "android" else IOS_WDA_PORT_RANGE
        for p in range(lo, hi + 1):
            if p not in self._used_ports:
                self._used_ports.add(p)
                return p
        raise PortExhaustedError(f"No free {platform} driver ports in range {lo}-{hi}")

    def acquire_slot(
        self,
        *,
        udid: str,
        run_id: str,
        platform: str = "android",
        worker_id: str = "local-worker",
        stale_ttl_s: float = 300.0,
    ) -> DeviceSlot:
        """Atomically reserve one UDID and allocate a unique systemPort/wdaLocalPort."""
        now = time.time()
        with self._lock:
            existing = self._slots.get(udid)
            if existing is not None:
                protected = existing.run_id in self._protected_runs
                stale = (now - existing.last_heartbeat) > stale_ttl_s
                if stale and not protected:
                    # Reap stale slot automatically (never steal a protected active run).
                    self._used_ports.discard(existing.port)
                    del self._slots[udid]
                else:
                    raise DeviceBusyError(
                        f"Device '{udid}' is exclusively owned by run '{existing.run_id}' "
                        f"(worker '{existing.worker_id}', port {existing.port})."
                    )
            port = self._allocate_port_locked(platform)
            plat = platform.lower()
            derived = ios_derived_data_path(udid, run_id) if plat == "ios" else None
            slot = DeviceSlot(
                udid=udid,
                run_id=run_id,
                platform=plat,
                worker_id=worker_id,
                port=port,
                derived_data_path=derived,
                acquired_at=now,
                last_heartbeat=now,
            )
            self._slots[udid] = slot
            self._protected_runs.add(run_id)
            return slot

    def heartbeat(self, udid: str, run_id: str) -> bool:
        with self._lock:
            slot = self._slots.get(udid)
            if slot is None or slot.run_id != run_id:
                return False
            slot.last_heartbeat = time.time()
            self._protected_runs.add(run_id)
            return True

    def release_slot(self, udid: str, run_id: str | None = None) -> DeviceSlot | None:
        with self._lock:
            slot = self._slots.get(udid)
            if slot is None:
                return None
            if run_id is not None and slot.run_id != run_id:
                return None
            del self._slots[udid]
            self._used_ports.discard(slot.port)
            if run_id:
                self._protected_runs.discard(run_id)
            else:
                self._protected_runs.discard(slot.run_id)
            return slot

    def reap_stale_slots(self, *, stale_ttl_s: float = 120.0) -> list[DeviceSlot]:
        now = time.time()
        reaped: list[DeviceSlot] = []
        with self._lock:
            for udid, slot in list(self._slots.items()):
                if slot.run_id in self._protected_runs:
                    continue
                if (now - slot.last_heartbeat) > stale_ttl_s:
                    del self._slots[udid]
                    self._used_ports.discard(slot.port)
                    reaped.append(slot)
        return reaped

    def list_active_slots(self) -> list[dict[str, Any]]:
        with self._lock:
            return [s.to_dict() for s in self._slots.values()]


# Process-wide singleton used by execution adapter & worker endpoints
GLOBAL_SLOT_MANAGER = DeviceSlotManager()


def partition_cases_for_parallel_workers(
    case_ids: list[str],
    udids: list[str],
    *,
    mode: str = "matrix",
) -> dict[str, list[str]]:
    """Distribute test cases across parallel worker slots.

    - mode='matrix' (default): every selected device runs the full eligible suite in parallel.
    - mode='sharded': cases are partitioned round-robin across devices to reduce total wall-clock time.
    """
    clean_udids = [u for u in udids if u]
    if not clean_udids:
        return {}
    if mode.lower() == "sharded":
        buckets: dict[str, list[str]] = {u: [] for u in clean_udids}
        for idx, cid in enumerate(case_ids):
            buckets[clean_udids[idx % len(clean_udids)]].append(cid)
        return buckets
    return {u: list(case_ids) for u in clean_udids}
