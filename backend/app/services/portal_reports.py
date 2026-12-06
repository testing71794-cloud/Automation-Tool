"""Deterministic non-device reports (coverage, locators, script validation) — SQLite only, zero AI."""
from __future__ import annotations

import csv
import zipfile
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import GeneratedScript, Locator, Screen
from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness
from app.services.test_coverage_inventory import build_coverage_inventory, build_coverage_report

LOCATOR_STATUS_LABELS: dict[str, str] = {
    "figma_extracted": "Figma Extracted",
    "verified": "Runtime Verified",
    "unverified": "Unverified",
    "missing": "Missing",
    "duplicate": "Duplicate",
    "stale": "Stale",
    "imported": "Imported (unverified)",
    "discovered": "Discovered (unverified)",
    "invalid": "Invalid",
}


def coverage_report(db: Session, project_id: int, screen_ids: list[int] | None = None) -> dict[str, Any]:
    ids = screen_ids or list(db.scalars(select(Screen.id).where(Screen.project_id == project_id)).all())
    inventory = build_coverage_inventory(db, project_id, screen_ids=ids)
    report = build_coverage_report(inventory, [])
    dims = report["dimension_metrics"]
    unresolved = sum(m["unresolved"] for m in dims.values())
    return {
        "project_id": project_id,
        "screen_count": len(ids),
        "inventory_item_count": len(inventory.get("items") or []),
        "dimension_metrics": dims,
        "dimension_items": report["dimension_items"],
        "unresolved_total": unresolved,
        "fully_covered": bool(inventory.get("items")) and unresolved == 0,
        "source": "sqlite:screens,elements,nav_flows,test_cases,requirement_mappings",
    }


def locator_report(db: Session, project_id: int) -> dict[str, Any]:
    rows = db.execute(
        select(Locator.platform, Locator.verification_status, func.count())
        .where(Locator.project_id == project_id)
        .group_by(Locator.platform, Locator.verification_status)
    ).all()
    by_status: dict[str, int] = {}
    by_platform: dict[str, dict[str, int]] = {}
    for platform, status, n in rows:
        by_status[status] = by_status.get(status, 0) + n
        by_platform.setdefault(platform, {})[status] = n
    total = sum(by_status.values())
    mapped = db.scalar(
        select(func.count()).where(Locator.project_id == project_id, Locator.screen_id.is_not(None))
    ) or 0
    return {
        "project_id": project_id,
        "total": total,
        "by_status": by_status,
        "by_status_label": {LOCATOR_STATUS_LABELS.get(k, k): v for k, v in by_status.items()},
        "by_platform": by_platform,
        "runtime_verified": by_status.get("verified", 0),
        "screen_mapped": mapped,
        "screen_unmapped": total - mapped,
        "source": "sqlite:locators",
    }


def script_issues(db: Session, script: GeneratedScript) -> tuple[str, list[str]]:
    readiness = compute_script_readiness(db, script)
    issues: list[str] = []
    if not Path(script.file_path).is_file():
        issues.append(f"Script file missing on disk: {script.file_path}")
    if not script.syntax_valid:
        issues.append(f"Syntax invalid: {script.syntax_message or 'compile failed'}")
    if readiness == ScriptReadinessStatus.DRAFT:
        issues.append("Only Figma-extracted/unverified locators — runtime locator verification required (device)")
    elif readiness == ScriptReadinessStatus.BLOCKED and script.syntax_valid:
        issues.append("No verified/imported locator mapped for this case/platform")
    return readiness.value, issues


def script_validation_report(
    db: Session, project_id: int, platform: str | None = None, script_ids: list[int] | None = None
) -> dict[str, Any]:
    query = select(GeneratedScript).where(GeneratedScript.project_id == project_id)
    if platform:
        query = query.where(GeneratedScript.platform == platform)
    if script_ids:
        query = query.where(GeneratedScript.id.in_(script_ids))
    items: list[dict[str, Any]] = []
    counts: dict[str, int] = {s.value: 0 for s in ScriptReadinessStatus}
    for row in db.scalars(query.order_by(GeneratedScript.case_id)).all():
        readiness, issues = script_issues(db, row)
        counts[readiness] = counts.get(readiness, 0) + 1
        items.append(
            {
                "script_id": row.id,
                "case_id": row.case_id,
                "platform": row.platform,
                "syntax_valid": row.syntax_valid,
                "readiness_status": readiness,
                "issues": issues,
            }
        )
    return {
        "project_id": project_id,
        "total": len(items),
        "by_readiness": counts,
        "with_issues": sum(1 for i in items if i["issues"]),
        "items": items,
        "source": "sqlite:generated_scripts,locators,execution_results",
    }


def write_csv(dest: Path, header: list[str], rows: list[list[Any]]) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    return dest


def write_scripts_zip(scripts: list[GeneratedScript], dest: Path) -> tuple[Path, int]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    added = 0
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        for row in scripts:
            path = Path(row.file_path)
            if path.is_file():
                zf.write(path, arcname=f"{row.platform}/{path.name}")
                added += 1
    return dest, added
