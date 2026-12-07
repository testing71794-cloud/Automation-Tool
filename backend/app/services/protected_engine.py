"""Hash/size baseline for protected execution engine files (read-only verification)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from app.config import ROOT_DIR, settings

_BASELINE_NAME = "PROTECTED_ENGINE_BASELINE.json"
_ENGINE_ROOT = ROOT_DIR / "backend" / "app"
_TARGETS: tuple[tuple[str, Path], ...] = (
    ("executor.py", _ENGINE_ROOT / "services" / "executor.py"),
    ("session.py", _ENGINE_ROOT / "automation" / "session.py"),
)


def baseline_path() -> Path:
    return settings.artifacts_dir / _BASELINE_NAME


def _relative_repo_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT_DIR)).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


def _file_fingerprint(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    return {
        "path": _relative_repo_path(path),
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def ensure_baseline_file() -> Path:
    dest = baseline_path()
    if dest.is_file():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "description": "Protected engine integrity baseline — extend-only files; do not mutate baseline when editing these files.",
        "files": [_file_fingerprint(path) for _, path in _TARGETS],
    }
    dest.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return dest


def verify_protected_engine() -> dict[str, Any]:
    ensure_baseline_file()
    recorded = json.loads(baseline_path().read_text(encoding="utf-8"))
    raw_files = recorded.get("files", [])
    recorded_by_name: dict[str, dict[str, Any]] = {}
    if isinstance(raw_files, dict):
        for key, entry in raw_files.items():
            if isinstance(entry, dict):
                name = str(entry.get("path") or key).split("/")[-1]
                recorded_by_name[name] = entry
    elif isinstance(raw_files, list):
        for entry in raw_files:
            if isinstance(entry, dict) and entry.get("path"):
                recorded_by_name[str(entry["path"]).split("/")[-1]] = entry
    mismatches: list[str] = []
    missing: list[str] = []
    current_files: list[dict[str, Any]] = []
    for label, path in _TARGETS:
        if not path.is_file():
            missing.append(label)
            continue
        current = _file_fingerprint(path)
        current_files.append(current)
        baseline = recorded_by_name.get(label)
        if not baseline:
            mismatches.append(f"{label}: not present in baseline")
            continue
        sha_mismatch = baseline.get("sha256") != current["sha256"]
        size_mismatch = (
            baseline.get("size_bytes") is not None
            and baseline.get("size_bytes") != current["size_bytes"]
        )
        if sha_mismatch or size_mismatch:
            mismatches.append(f"{label}: hash or size differs from baseline")
    ok = not mismatches and not missing
    return {
        "ok": ok,
        "baseline_file": _relative_repo_path(baseline_path()),
        "files": current_files,
        "mismatches": mismatches,
        "missing": missing,
    }