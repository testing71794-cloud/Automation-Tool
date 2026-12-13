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
    import json

    readiness = compute_script_readiness(db, script)
    issues: list[str] = []
    if not Path(script.file_path).is_file():
        issues.append(f"Script file missing on disk: {script.file_path}")
    if not script.syntax_valid:
        issues.append(f"Syntax invalid: {script.syntax_message or 'compile failed'}")
    if readiness == ScriptReadinessStatus.DESIGN_READY:
        # Design-time complete; pending runtime device verification is NOT a design-time blocker.
        pass
    elif readiness == ScriptReadinessStatus.DRAFT:
        issues.append("Draft script — regenerate or verify design-time locators")
    elif readiness == ScriptReadinessStatus.NO_AUTOMATED_UI_COVERAGE:
        issues.append("No Automated UI Coverage: 0 applicable elements with valid Figma or approved developer-provided locators")
    elif readiness in (ScriptReadinessStatus.BLOCKED, ScriptReadinessStatus.PENDING_DEVELOPER_ID) and script.syntax_valid:
        try:
            sem = json.loads(script.semantic_json or "{}")
        except Exception:
            sem = {}
        reasons = sem.get("blocked_reasons") if isinstance(sem, dict) else None
        if isinstance(reasons, list) and reasons:
            issues.extend(str(r) for r in reasons[:5])
        else:
            issues.append("Script blocked on design-time navigation, locator provenance, or unsupported steps")
    return readiness.value, issues


def script_validation_report(
    db: Session,
    project_id: int,
    platform: str | None = None,
    script_ids: list[int] | None = None,
    *,
    simulate: bool = True,
) -> dict[str, Any]:
    from app.services.script_validator import validate_script_full

    query = select(GeneratedScript).where(GeneratedScript.project_id == project_id)
    if platform:
        query = query.where(GeneratedScript.platform == platform)
    if script_ids:
        query = query.where(GeneratedScript.id.in_(script_ids))
    items: list[dict[str, Any]] = []
    counts: dict[str, int] = {s.value: 0 for s in ScriptReadinessStatus}
    val_summary = {
        "static_valid": 0,
        "logic_valid": 0,
        "offline_simulation_passed": 0,
        "design_ready": 0,
        "pending_developer_id": 0,
        "no_automated_ui_coverage": 0,
        "pending_runtime_validation": 0,
        "runtime_verified": 0,
        "validation_failed": 0,
    }
    for row in db.scalars(query.order_by(GeneratedScript.case_id)).all():
        readiness, issues = script_issues(db, row)
        item = validate_script_full(
            db,
            row,
            readiness_status=readiness,
            static_issues=issues,
            simulate=simulate,
        )
        eff_readiness = item["readiness_status"]
        counts[eff_readiness] = counts.get(eff_readiness, 0) + 1
        if item["static_valid"]:
            val_summary["static_valid"] += 1
        if item["logic_valid"]:
            val_summary["logic_valid"] += 1
        if item["offline_simulation_passed"]:
            val_summary["offline_simulation_passed"] += 1
        vs = item["validation_status"]
        if vs == "Design Ready":
            val_summary["design_ready"] += 1
        elif vs == "Pending Developer ID Implementation":
            val_summary["pending_developer_id"] += 1
        elif vs == "No Automated UI Coverage":
            val_summary["no_automated_ui_coverage"] += 1
        elif vs == "Runtime Verified":
            val_summary["runtime_verified"] += 1
        elif vs == "Validation Failed":
            val_summary["validation_failed"] += 1
        if item["pending_runtime_validation"]:
            val_summary["pending_runtime_validation"] += 1
        items.append(item)
    return {
        "project_id": project_id,
        "total": len(items),
        "by_readiness": counts,
        "validation_summary": val_summary,
        "with_issues": sum(1 for i in items if i["issues"]),
        "items": items,
        "source": "sqlite:generated_scripts,locators,execution_results,offline_validator",
    }


def write_csv(dest: Path, header: list[str], rows: list[list[Any]]) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    return dest


_ZIP_REQUIREMENTS_TXT = """Appium-Python-Client>=4.0.0
selenium>=4.20.0
pytest>=8.0.0
"""

_ZIP_README_MD = """# Appium Python / Pytest Automation Package

Exported from the Mobile Automation Portal.

## Setup

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

## Run Tests

Check test discovery from the exported platform folder with `python -m pytest --collect-only`.
Before an authorized device run, start Appium with the platform driver installed and
run the command for the corresponding exported folder:

```bash
cd android
python -m pytest -v --platform android --appium-url http://127.0.0.1:4723 --udid YOUR_DEVICE_UDID --app-package YOUR_APP_PACKAGE
```

```bash
cd ios
python -m pytest -v --platform ios --appium-url http://127.0.0.1:4723 --udid YOUR_DEVICE_UDID --bundle-id YOUR_BUNDLE_ID
```

The environment variable equivalents are `MAP_PLATFORM`, `MAP_APPIUM_URL`,
`MAP_UDID`, `MAP_APP_PACKAGE`, and `MAP_BUNDLE_ID`.
"""


def write_scripts_zip(scripts: list[GeneratedScript], dest: Path) -> tuple[Path, int]:
    """Package runnable Appium Python/Pytest scripts with conftest, helpers, and dependencies."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    added = 0
    seen_arcnames: set[str] = set()
    platforms_seen: set[str] = set()
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        def _add_file(src: Path, arcname: str) -> None:
            if arcname not in seen_arcnames and src.is_file():
                zf.write(src, arcname=arcname)
                seen_arcnames.add(arcname)

        for row in scripts:
            path = Path(row.file_path)
            if not path.is_file():
                continue
            plat = (row.platform or "android").lower()
            platforms_seen.add(plat)
            # Preserve runnable tests/ layout so `from support.helpers import ...` resolves.
            if path.parent.name == "tests":
                plat_root = path.parent.parent
                _add_file(path, f"{plat}/tests/{path.name}")
            else:
                plat_root = path.parent
                _add_file(path, f"{plat}/tests/{path.name}")
            added += 1

            # Include conftest.py and support/ helpers from the generated platform root.
            conftest = plat_root / "conftest.py"
            if conftest.is_file():
                _add_file(conftest, f"{plat}/conftest.py")
            support_dir = plat_root / "support"
            if support_dir.is_dir():
                for sup in sorted(support_dir.glob("*.py")):
                    _add_file(sup, f"{plat}/support/{sup.name}")
            # Page-object scripts import the locator bundle named after their test module.
            for name in ("__init__.py", path.name):
                _add_file(plat_root / "locators" / name, f"{plat}/locators/{name}")

        if added > 0:
            zf.writestr("requirements.txt", _ZIP_REQUIREMENTS_TXT)
            zf.writestr("README.md", _ZIP_README_MD)
            for plat in sorted(platforms_seen):
                zf.writestr(
                    f"{plat}/pytest.ini",
                    "[pytest]\ntestpaths = tests\npythonpath = .\n"
                    "markers =\n"
                    "    e2e: end-to-end journey\n"
                    "    navigation: navigation behavior\n"
                    "    additional: additional coverage\n"
                    "    negative: negative behavior\n"
                    "    screen_verification: screen elements and expected state\n"
                    "    permission: app permissions\n"
                    "    recovery: recovery behavior\n"
                    "    boundary: boundary values\n"
                    "    hardware: hardware-dependent behavior\n"
                    "    regression: regression coverage\n"
                    "    functional: functional behavior\n",
                )
    return dest, added
