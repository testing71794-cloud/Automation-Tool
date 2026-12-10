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


@dataclass
class DeviceSlot:
    udid: str
    run_id: str
    platform: str
    worker_id: str
    port: int
    acquired_at: float = field(default_factory=time.time)
    last_heartbeat: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "udid": self.udid,
            "run_id": self.run_id,
            "platform": self.platform,
            "worker_id": self.worker_id,
            "system_port" if self.platform == "android" else "wda_local_port": self.port,
            "port": self.port,
            "acquired_at": self.acquired_at,
            "last_heartbeat": self.last_heartbeat,
        }


def resolve_adb_binary() -> dict[str, Any]:
    """Resolve one consistent ADB executable and detect conflicting installations."""
    candidates: list[str] = []
    env_adb = os.getenv("MAP_ADB_PATH") or os.getenv("ADB_PATH")
    if env_adb and Path(env_adb).exists():
        candidates.append(str(Path(env_adb).resolve()))

    which_adb = shutil.which("adb")
    if which_adb:
        resolved = str(Path(which_adb).resolve())
        if resolved not in candidates:
            candidates.append(resolved)

    for common in (
        r"C:\android\platform-tools\adb.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"),
        os.path.expandvars(r"%ANDROID_HOME%\platform-tools\adb.exe"),
        "/usr/local/bin/adb",
        "/opt/homebrew/bin/adb",
    ):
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
    adb = adb_path or resolve_adb_binary().get("adb_path") or "adb"
    try:
        proc = subprocess.run(
            [adb, "-s", udid, "forward", "--remove", f"tcp:{int(system_port)}"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return {"ok": proc.returncode == 0, "udid": udid, "port": int(system_port), "stderr": (proc.stderr or "").strip()}
    except Exception as exc:
        return {"ok": False, "udid": udid, "port": int(system_port), "error": str(exc)}


class DeviceSlotManager:
    """Thread-safe exclusive UDID reservation + unique port allocator for parallel workers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._slots: dict[str, DeviceSlot] = {}
        self._used_ports: set[int] = set()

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
                if (now - existing.last_heartbeat) > stale_ttl_s:
                    # Reap stale slot automatically
                    self._used_ports.discard(existing.port)
                    del self._slots[udid]
                else:
                    raise DeviceBusyError(
                        f"Device '{udid}' is exclusively owned by run '{existing.run_id}' "
                        f"(worker '{existing.worker_id}', port {existing.port})."
                    )
            port = self._allocate_port_locked(platform)
            slot = DeviceSlot(
                udid=udid,
                run_id=run_id,
                platform=platform.lower(),
                worker_id=worker_id,
                port=port,
                acquired_at=now,
                last_heartbeat=now,
            )
            self._slots[udid] = slot
            return slot

    def heartbeat(self, udid: str, run_id: str) -> bool:
        with self._lock:
            slot = self._slots.get(udid)
            if slot is None or slot.run_id != run_id:
                return False
            slot.last_heartbeat = time.time()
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
            return slot

    def reap_stale_slots(self, *, stale_ttl_s: float = 120.0) -> list[DeviceSlot]:
        now = time.time()
        reaped: list[DeviceSlot] = []
        with self._lock:
            for udid, slot in list(self._slots.items()):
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
