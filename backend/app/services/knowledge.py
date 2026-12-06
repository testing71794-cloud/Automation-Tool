"""Knowledge base: deterministic seed from on-disk docs, keyword search (no AI)."""
from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import DATA_DIR, ROOT_DIR, settings
from app.models import KnowledgeRecord

_BODY_MAX = 4000
_SUMMARY_MAX = 280

_BLOCKED_STORE = re.compile(
    r"(figma_access_token|api[_-]?key\s*[:=]|bearer\s+[a-z0-9._-]{20,}|"
    r"secret\s*[:=]|password\s*[:=]\s*\S+|sk-[a-z0-9]{20,})",
    re.IGNORECASE,
)

_REDACT_LINE = re.compile(
    r"(password|passwd|token|secret|api[_-]?key|figma_access)",
    re.IGNORECASE,
)


def _truncate(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:120] or "section"


def _rel_source(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT_DIR.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _sanitize_seed_body(text: str) -> str:
    lines: list[str] = []
    for line in text.splitlines():
        if _REDACT_LINE.search(line) and ("/" in line or "=" in line or "`" in line):
            lines.append("[redacted — sensitive line omitted from knowledge seed]")
        else:
            lines.append(line)
    return _truncate("\n".join(lines), _BODY_MAX)


def contains_blocked_secrets(text: str) -> bool:
    return bool(_BLOCKED_STORE.search(text or ""))


def split_markdown_sections(raw: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    title = "Overview"
    buf: list[str] = []
    for line in raw.splitlines():
        if line.startswith("## "):
            if buf:
                sections.append((title, "\n".join(buf)))
            title = line[3:].strip()
            buf = []
        else:
            buf.append(line)
    if buf:
        sections.append((title, "\n".join(buf)))
    return sections


def _seed_sources() -> list[tuple[Path, str]]:
    paths: list[tuple[Path, str]] = [
        (settings.artifacts_dir / "APP_KNOWLEDGE.md", "app"),
        (DATA_DIR / "suite_build" / "automation_cache" / "dfd_nav_map.md", "dfd"),
        (DATA_DIR / "artifacts" / "conflicts" / "REQUIREMENT_CONFLICTS.md", "requirements"),
    ]
    locator_note = DATA_DIR / "suite_build" / "automation_cache" / "locator_strategy.md"
    if locator_note.is_file():
        paths.append((locator_note, "locators"))
    return paths


def seed_global_knowledge(db: Session) -> dict[str, int]:
    inserted = 0
    updated = 0
    for path, category_prefix in _seed_sources():
        if not path.is_file():
            continue
        rel = _rel_source(path)
        raw = path.read_text(encoding="utf-8", errors="replace")
        for title, body in split_markdown_sections(raw):
            body_clean = _sanitize_seed_body(body)
            if not body_clean.strip():
                continue
            seed_key = f"{rel}#{_slug(title)}"
            existing = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == seed_key))
            summary = _truncate(re.sub(r"\s+", " ", body_clean), _SUMMARY_MAX)
            fields = {
                "project_id": None,
                "scope": "global",
                "source": rel,
                "version": "1",
                "category": f"{category_prefix}:{_slug(title)[:64]}",
                "title": _truncate(title, 500),
                "body": body_clean,
                "summary": summary,
                "approval_status": "verified",
                "confidence": 1.0,
                "evidence_ref": rel,
                "seed_key": seed_key,
            }
            if existing:
                for k, v in fields.items():
                    if k != "seed_key":
                        setattr(existing, k, v)
                updated += 1
            else:
                db.add(KnowledgeRecord(**fields))
                inserted += 1
    if inserted or updated:
        db.commit()
    global_count = len(db.scalars(select(KnowledgeRecord).where(KnowledgeRecord.project_id.is_(None))).all())
    return {"inserted": inserted, "updated": updated, "global_total": global_count}


def list_knowledge_records(
    db: Session,
    *,
    project_id: int,
    q: str | None = None,
    scope: str | None = None,
    category: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[KnowledgeRecord], int]:
    visibility = or_(
        KnowledgeRecord.project_id.is_(None),
        KnowledgeRecord.project_id == project_id,
    )
    query = select(KnowledgeRecord).where(visibility)
    count_base = select(KnowledgeRecord).where(visibility)

    if scope == "global":
        query = select(KnowledgeRecord).where(KnowledgeRecord.project_id.is_(None))
        count_base = query
    elif scope == "project":
        query = select(KnowledgeRecord).where(KnowledgeRecord.project_id == project_id)
        count_base = query

    if category:
        query = query.where(KnowledgeRecord.category.ilike(f"%{category}%"))
        count_base = count_base.where(KnowledgeRecord.category.ilike(f"%{category}%"))

    if q:
        term = f"%{q.strip()}%"
        kw = or_(
            KnowledgeRecord.title.ilike(term),
            KnowledgeRecord.summary.ilike(term),
            KnowledgeRecord.body.ilike(term),
            KnowledgeRecord.category.ilike(term),
            KnowledgeRecord.source.ilike(term),
        )
        query = query.where(kw)
        count_base = count_base.where(kw)

    total = len(db.scalars(count_base).all())
    rows = db.scalars(query.order_by(KnowledgeRecord.updated_at.desc()).offset(offset).limit(limit)).all()
    return list(rows), total


def get_knowledge_record(db: Session, record_id: int, project_id: int) -> KnowledgeRecord | None:
    row = db.get(KnowledgeRecord, record_id)
    if not row:
        return None
    if row.project_id is not None and row.project_id != project_id:
        return None
    return row