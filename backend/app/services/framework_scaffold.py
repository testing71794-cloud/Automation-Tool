"""Ensure §14 page-object directory layout under a project platform root."""

from __future__ import annotations

import shutil
from pathlib import Path

from app.config import settings

FRAMEWORK_SUBDIRS = (
    "core",
    "pages",
    "navigation",
    "locators",
    "test_data",
    "tests",
    "tests/fixtures",
    "artifacts",
)


def framework_template_root() -> Path:
    return settings.scripts_dir / "framework"


def ensure_framework_layout(platform_root: Path, *, seed_from_template: bool = True) -> dict[str, Path]:
    """Create framework subdirs under platform_root; optionally copy template stubs once."""
    template = framework_template_root()
    paths: dict[str, Path] = {}
    for rel in FRAMEWORK_SUBDIRS:
        dest = platform_root / rel
        dest.mkdir(parents=True, exist_ok=True)
        paths[rel.replace("/", "_")] = dest
    if seed_from_template and template.is_dir():
        for sub in ("core", "pages", "navigation", "locators", "test_data"):
            src = template / sub
            dst = platform_root / sub
            if not src.is_dir():
                continue
            for item in src.iterdir():
                target = dst / item.name
                if target.exists():
                    continue
                if item.is_dir():
                    shutil.copytree(item, target)
                else:
                    shutil.copy2(item, target)
    readme = platform_root / "FRAMEWORK_LAYOUT.md"
    if not readme.exists() and (template / "README.md").exists():
        shutil.copy2(template / "README.md", readme)
    for sub in FRAMEWORK_SUBDIRS:
        pkg = platform_root / sub
        if sub.endswith("fixtures") or sub == "artifacts":
            continue
        init = pkg / "__init__.py"
        if pkg.is_dir() and not init.exists():
            init.write_text("", encoding="utf-8")
    return paths