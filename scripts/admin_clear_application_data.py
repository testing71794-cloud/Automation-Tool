"""One-shot clear of operational portal data; keeps project name + auth tables."""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "portal.db"
BACKUPS_DIR = ROOT / "data" / "backups"
FIGMA_DIR = ROOT / "data" / "figma"

COUNT_TABLES = [
    "projects",
    "test_cases",
    "element_checks",
    "requirement_mappings",
    "locators",
    "generated_scripts",
    "executions",
    "execution_results",
    "test_suite_imports",
    "figma_versions",
    "screens",
    "elements",
    "nav_flows",
    "app_configs",
    "orchestration_jobs",
    "knowledge_records",
    "users",
    "roles",
    "project_memberships",
]

DELETE_BY_PROJECT = [
    "execution_results",
    "executions",
    "generated_scripts",
    "element_checks",
    "test_cases",
    "locators",
    "requirement_mappings",
    "test_suite_imports",
    "nav_flows",
    "elements",
    "screens",
    "figma_versions",
    "app_configs",
    "orchestration_jobs",
]


def table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    out: dict[str, int] = {}
    for name in COUNT_TABLES:
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone():
            continue
        out[name] = conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
    return out


def main() -> int:
    if not DB_PATH.is_file():
        print(f"Missing database: {DB_PATH}", file=sys.stderr)
        return 1

    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = BACKUPS_DIR / f"portal.pre-clear-{stamp}.db"
    readme_path = BACKUPS_DIR / f"portal.pre-clear-{stamp}.README.md"

    src = sqlite3.connect(DB_PATH)
    try:
        src.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        pass

    pre = table_counts(src)
    projects_before = [
        dict(zip(("id", "name", "slug"), row))
        for row in src.execute("SELECT id, name, slug FROM projects").fetchall()
    ]

    dest = sqlite3.connect(backup_path)
    try:
        src.backup(dest)
    finally:
        dest.close()

    readme_lines = [
        f"# Pre-clear backup — {stamp}",
        "",
        f"Source: `{DB_PATH.relative_to(ROOT)}`",
        f"Backup: `{backup_path.name}`",
        "",
        "## Row counts before clear",
        "",
        "| table | count |",
        "| --- | ---: |",
    ]
    for t in COUNT_TABLES:
        if t in pre:
            readme_lines.append(f"| {t} | {pre[t]} |")
    readme_lines.extend(["", "## Projects retained (name only goal)", ""])
    for p in projects_before:
        readme_lines.append(f"- `{p['name']}` (id={p['id']}, slug={p['slug']})")
    readme_path.write_text("\n".join(readme_lines) + "\n", encoding="utf-8")

    deleted: dict[str, int] = {}
    src.isolation_level = None
    src.execute("PRAGMA foreign_keys=OFF")
    src.execute("BEGIN IMMEDIATE")
    try:
        project_ids = [r[0] for r in src.execute("SELECT id FROM projects").fetchall()]
        for pid in project_ids:
            for table in DELETE_BY_PROJECT:
                cols = [r[1] for r in src.execute(f'PRAGMA table_info("{table}")')]
                if "project_id" not in cols:
                    continue
                cur = src.execute(f'DELETE FROM "{table}" WHERE project_id = ?', (pid,))
                deleted[table] = deleted.get(table, 0) + cur.rowcount

            src.execute(
                """
                UPDATE projects SET
                    description = NULL,
                    app_package = NULL,
                    bundle_id = NULL,
                    figma_file_url = NULL,
                    figma_file_key = NULL
                WHERE id = ?
                """,
                (pid,),
            )

        cur = src.execute("DELETE FROM knowledge_records WHERE project_id IS NOT NULL")
        deleted["knowledge_records_project"] = cur.rowcount

        src.execute("COMMIT")
    except Exception:
        src.execute("ROLLBACK")
        raise
    finally:
        src.execute("PRAGMA foreign_keys=ON")
        src.isolation_level = ""

    post = table_counts(src)
    src.close()

    figma_removed: list[str] = []
    if FIGMA_DIR.is_dir():
        for p in sorted(FIGMA_DIR.rglob("*")):
            if p.is_file():
                rel = p.relative_to(ROOT).as_posix()
                p.unlink()
                figma_removed.append(rel)

    result = {
        "backup": str(backup_path.relative_to(ROOT)),
        "readme": str(readme_path.relative_to(ROOT)),
        "pre_counts": pre,
        "deleted": deleted,
        "post_counts": post,
        "projects": projects_before,
        "figma_files_removed": figma_removed,
    }
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())