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


def _all_table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {n: conn.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}


def full_reset_keep_project_and_kb(slug: str, new_name: str) -> int:
    """Full reset of project ``slug`` (rows + Figma data) keeping the project row, all
    knowledge_records, auth tables, app_configs and ai_settings. Archived throwaway projects
    without knowledge records are cleared and deleted. The Figma raw cache is kept."""
    import shutil

    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import Session

    sys.path.insert(0, str(ROOT / "backend"))
    from app.services.project_data_clear import full_project_reset

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    backup_path = BACKUPS_DIR / f"portal.pre-full-clear-{stamp}.db"
    src = sqlite3.connect(DB_PATH)
    src.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    dest = sqlite3.connect(backup_path)
    src.backup(dest)
    integrity = dest.execute("PRAGMA integrity_check").fetchone()[0]
    dest.close()
    pre = _all_table_counts(src)
    src.close()
    if integrity != "ok":
        print(f"Backup integrity_check failed: {integrity}", file=sys.stderr)
        return 1

    engine = create_engine(f"sqlite:///{DB_PATH.as_posix()}", future=True)

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _rec) -> None:  # noqa: ANN001
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    from sqlalchemy import text

    result: dict = {"backup": str(backup_path.relative_to(ROOT)), "backup_integrity": integrity, "pre_counts": pre}
    with Session(engine) as db:
        projects = db.execute(text("SELECT id, slug, is_active FROM projects")).all()
        main_id = next(p.id for p in projects if p.slug == slug)
        result["main_project"] = full_project_reset(db, main_id, commit=False).as_dict()
        others: list[dict] = []
        for p in projects:
            if p.id == main_id:
                continue
            archived = db.execute(
                text("SELECT 1 FROM app_configs WHERE project_id=:pid AND key='project_archived' AND value='true'"),
                {"pid": p.id},
            ).first() is not None or not p.is_active
            kb = db.execute(text("SELECT COUNT(*) FROM knowledge_records WHERE project_id=:pid"), {"pid": p.id}).scalar()
            entry = {"id": p.id, "slug": p.slug, "archived": archived, "knowledge_records": kb}
            entry["cleared"] = full_project_reset(db, p.id, commit=False).deleted
            if archived and not kb:
                for t in ("app_configs", "project_memberships"):
                    db.execute(text(f'DELETE FROM "{t}" WHERE project_id=:pid'), {"pid": p.id})
                db.execute(text("DELETE FROM projects WHERE id=:pid"), {"pid": p.id})
                entry["project_row"] = "deleted"
            else:
                entry["project_row"] = "kept"
            others.append(entry)
        db.execute(text("UPDATE projects SET name=:n WHERE id=:pid"), {"n": new_name, "pid": main_id})
        db.commit()
    engine.dispose()
    result["other_projects"] = others

    moved_root = BACKUPS_DIR / f"files-pre-full-clear-{stamp}"
    moved: list[str] = []
    for sub in (ROOT / "data" / "scripts" / "projects" / slug, ROOT / "data" / "dfd" / slug):
        if sub.is_dir() and any(sub.iterdir()):
            target = moved_root / sub.relative_to(ROOT / "data")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(sub), str(target))
            moved.append(f"{sub.relative_to(ROOT).as_posix()} -> {target.relative_to(ROOT).as_posix()}")
    result["files_moved"] = moved
    result["figma_cache_kept"] = (FIGMA_DIR / slug).relative_to(ROOT).as_posix()

    conn = sqlite3.connect(DB_PATH)
    result["post_counts"] = _all_table_counts(conn)
    result["integrity_check"] = conn.execute("PRAGMA integrity_check").fetchone()[0]
    result["foreign_key_check"] = conn.execute("PRAGMA foreign_key_check").fetchall()
    conn.close()
    print(json.dumps(result, indent=2, default=str))
    return 0


def main() -> int:
    if "--full-reset-keep-project-and-kb" in sys.argv:
        args = [a for a in sys.argv[1:] if not a.startswith("--")]
        return full_reset_keep_project_and_kb(args[0] if args else "hp-sprocket-sense",
                                              args[1] if len(args) > 1 else "HP Sprocket Sense")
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