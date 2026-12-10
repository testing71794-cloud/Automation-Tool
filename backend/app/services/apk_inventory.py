"""Bounded, read-only APK inventory. No install, extraction, execution or network access."""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any

MAX_APK_BYTES = 512 * 1024 * 1024
MAX_ENTRIES = 100_000
MAX_MANIFEST = 8 * 1024 * 1024


def inspect_apk(path: Path) -> dict[str, Any]:
    if not path.is_file() or path.suffix.lower() != ".apk":
        raise ValueError("Expected an uploaded APK file")
    if path.stat().st_size > MAX_APK_BYTES:
        raise ValueError("APK exceeds 512 MiB limit")
    try:
        with zipfile.ZipFile(path) as z:
            entries = z.infolist()
            if len(entries) > MAX_ENTRIES:
                raise ValueError("APK has too many ZIP entries")
            names = {i.filename for i in entries}
            if "AndroidManifest.xml" not in names:
                raise ValueError("AndroidManifest.xml is missing")
            if sum(i.filename == "AndroidManifest.xml" for i in entries) != 1:
                raise ValueError("Ambiguous AndroidManifest.xml")
            manifest = z.getinfo("AndroidManifest.xml")
            if manifest.file_size > MAX_MANIFEST:
                raise ValueError("APK manifest exceeds safety limit")
            abis = sorted({n.split("/")[1] for n in names if n.startswith("lib/") and n.count("/") >= 2 and n.endswith(".so")})
            info = {
                "dex_count": sum(bool(re.fullmatch(r"classes(?:\d+)?\.dex", n)) for n in names),
                "native_abis": abis,
                "resource_layout_files": sorted(n for n in names if n.startswith("res/layout") and n.endswith(".xml"))[:500],
                "flutter_detected": any(n.endswith("/libflutter.so") for n in names),
                "manifest_format": "binary_or_xml",
            }
    except (zipfile.BadZipFile, OSError) as exc:
        raise ValueError("Invalid APK archive") from exc
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    result = {
        "sha256": digest.hexdigest(), "size_bytes": path.stat().st_size, **info,
        "package": None, "version_name": None, "version_code": None, "launch_activity": None,
        "permissions": [], "manifest_status": "sdk_tool_unavailable",
        "source": "apk_static_analysis", "runtime_discovery_status": "not_run",
        "limitations": ["Static inventory is not a verified screen or navigation graph.",
                        "Appium discovery and approved expected behavior are required for complete test coverage."],
    }
    # Android SDK's aapt is a trusted locally installed binary, not part of the uploaded APK.
    tool = shutil.which("aapt") or shutil.which("aapt2")
    if not tool:
        return result
    try:
        proc = subprocess.run([tool, "dump", "badging", str(path.resolve())], capture_output=True,
                              text=True, errors="replace", timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        result["manifest_status"] = "sdk_tool_failed"
        return result
    if proc.returncode:
        result["manifest_status"] = "sdk_tool_failed"
        return result
    lines = proc.stdout.splitlines()
    package_line = next((l for l in lines if l.startswith("package:")), "")
    launch_line = next((l for l in lines if l.startswith("launchable-activity:")), "")
    def attr(line: str, key: str) -> str | None:
        match = re.search(r"\b" + re.escape(key) + r"='([^']*)'", line)
        return match.group(1) if match else None
    result.update({
        "package": attr(package_line, "name"), "version_name": attr(package_line, "versionName"),
        "version_code": attr(package_line, "versionCode"), "launch_activity": attr(launch_line, "name"),
        "permissions": sorted({p for l in lines if l.startswith("uses-permission") for p in [attr(l, "name")] if p}),
    })
    result["manifest_status"] = "parsed" if result["package"] else "sdk_tool_failed"
    return result
