"""Compatibility + isolation layer for the installed ``cursor-sdk`` (1.5.x).

* Windows: ``cursor_sdk._bridge._read_discovery`` uses ``os.get_blocking`` / ``os.set_blocking`` and
  ``selectors`` on the bridge's stderr pipe — POSIX-only (AttributeError on Windows/Python 3.11, and
  ``select()`` cannot wait on pipes on any Windows Python). We install a thread-based reader with the
  same contract (returns the discovery mapping, leaves bytes read past it in ``lines``).
* Isolation: the SDK default client launches its bridge with ``workspace=os.getcwd()`` (the portal
  repository). The portal instead launches one dedicated bridge whose workspace is an empty private
  directory and passes that client explicitly to every SDK call.
"""

from __future__ import annotations

import atexit
import os
import tempfile
import threading
from typing import Any, Mapping

_PATCHED = False
_CLIENT: Any = None
_BRIDGE: Any = None
_WORKSPACE: str | None = None
_LOCK = threading.Lock()


def _threaded_read_discovery(process: Any, timeout: float, lines: Any = None) -> Mapping[str, Any]:
    from cursor_sdk._bridge import StderrLines, parse_discovery_line
    from cursor_sdk.errors import CursorSDKError

    if process.stderr is None:
        raise CursorSDKError("Bridge process stderr is unavailable")
    buffered = lines if lines is not None else StderrLines()
    fd = process.stderr.fileno()
    found: dict[str, Any] = {}
    seen: list[str] = []
    done = threading.Event()

    def reader() -> None:
        try:
            while True:
                chunk = os.read(fd, 8192)
                if not chunk:
                    last = buffered.finish()
                    if last is not None:
                        seen.append(last)
                        parsed = parse_discovery_line(last)
                        if parsed is not None:
                            found["discovery"] = parsed
                    return
                buffered.feed(chunk)
                while (line := buffered.pop_line()) is not None:
                    seen.append(line)
                    parsed = parse_discovery_line(line)
                    if parsed is not None:
                        found["discovery"] = parsed
                        return
        except OSError as exc:
            found["error"] = exc
        finally:
            done.set()

    threading.Thread(target=reader, name="cursor-sdk-bridge-discovery", daemon=True).start()
    if not done.wait(timeout):
        raise CursorSDKError("Timed out waiting for bridge discovery")
    if "discovery" in found:
        return found["discovery"]
    status = process.poll()
    raise CursorSDKError(f"Bridge exited before discovery with status {status}: " + "".join(seen)[-800:])


def ensure_patched() -> None:
    global _PATCHED
    if _PATCHED:
        return
    import cursor_sdk._bridge as bridge_mod

    if os.name == "nt" or not hasattr(os, "get_blocking"):
        bridge_mod._read_discovery = _threaded_read_discovery
    _PATCHED = True


def isolated_client() -> Any:
    """One portal-owned bridge + client, workspace = empty private temp dir, no env key fallback."""
    global _CLIENT, _BRIDGE, _WORKSPACE
    with _LOCK:
        if _CLIENT is not None:
            return _CLIENT
        ensure_patched()
        from cursor_sdk._bridge import Bridge
        from cursor_sdk._client import Client

        _WORKSPACE = tempfile.mkdtemp(prefix="portal-ai-bridge-")
        _BRIDGE = Bridge.launch(workspace=_WORKSPACE)
        _CLIENT = Client(_BRIDGE.endpoint, allow_api_key_env_fallback=False)
        return _CLIENT


def reset_client() -> None:
    """Close the portal bridge (used after bridge failures so the next call relaunches)."""
    global _CLIENT, _BRIDGE
    with _LOCK:
        for obj in (_CLIENT, _BRIDGE):
            try:
                if obj is not None:
                    obj.close()
            except Exception:  # noqa: BLE001
                pass
        _CLIENT = None
        _BRIDGE = None


atexit.register(reset_client)
