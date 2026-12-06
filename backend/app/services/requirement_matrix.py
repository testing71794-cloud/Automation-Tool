"""Master Spec §32 — requirement → implementation → test → evidence matrix."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from openpyxl import Workbook

from app.config import ROOT_DIR

_MATRIX_JSON = ROOT_DIR / "docs" / "REQUIREMENT_MATRIX.json"
_MATRIX_MD = ROOT_DIR / "docs" / "IMPLEMENTATION_STATUS.md"
_COLUMNS = ("spec_section", "requirement", "implementation", "test", "evidence", "status")


def _load_json_matrix() -> dict[str, Any] | None:
    if not _MATRIX_JSON.is_file():
        return None
    return json.loads(_MATRIX_JSON.read_text(encoding="utf-8"))


def _parse_implementation_status_md() -> list[dict[str, Any]]:
    if not _MATRIX_MD.is_file():
        return []
    text = _MATRIX_MD.read_text(encoding="utf-8")
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.startswith("|") or line.startswith("| Spec") or line.startswith("|--------"):
            continue
        parts = [p.strip() for p in line.strip("|").split("|")]
        if len(parts) < 4:
            continue
        spec_cell, area, status, notes = parts[0], parts[1], parts[2], parts[3] if len(parts) > 3 else ""
        spec_section = re.sub(r"[^\d\-+]", "", spec_cell.split()[0]) if spec_cell else ""
        rows.append(
            {
                "spec_section": spec_section or spec_cell,
                "requirement": area,
                "implementation": notes,
                "test": "see backend/tests",
                "evidence": "docs/IMPLEMENTATION_STATUS.md",
                "status": status.replace("**", "").strip(),
            }
        )
    return rows


def build_requirement_matrix() -> dict[str, Any]:
    payload = _load_json_matrix()
    if payload and payload.get("rows"):
        rows = payload["rows"]
        source = str(_MATRIX_JSON.relative_to(ROOT_DIR)).replace("\\", "/")
        version = payload.get("version", 1)
        legend = payload.get("status_legend", [])
    else:
        rows = _parse_implementation_status_md()
        source = str(_MATRIX_MD.relative_to(ROOT_DIR)).replace("\\", "/")
        version = 1
        legend = [
            "IMPLEMENTED & DEVELOPMENT VERIFIED",
            "IMPLEMENTED — ACTUAL PROJECT VALIDATION PENDING",
            "BLOCKED — EXTERNAL DEPENDENCY",
            "NOT IMPLEMENTED",
        ]

    by_status: dict[str, int] = {}
    for row in rows:
        st = row.get("status", "UNKNOWN")
        by_status[st] = by_status.get(st, 0) + 1

    return {
        "version": version,
        "source": source,
        "status_legend": legend,
        "row_count": len(rows),
        "columns": list(_COLUMNS),
        "summary": by_status,
        "rows": rows,
    }


def write_requirement_matrix_workbook(dest: Path) -> Path:
    matrix = build_requirement_matrix()
    dest.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Requirements"
    ws.append(list(_COLUMNS))
    for row in matrix["rows"]:
        ws.append([row.get(c) for c in _COLUMNS])
    wb.save(dest)
    return dest