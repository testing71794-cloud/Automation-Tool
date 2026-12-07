"""DFD upload validation, sanitization and versioned storage (strict project isolation).

Files live under ``data/dfd/<project_slug>/d<document>-v<version>/``. Type is validated by
extension AND magic bytes; SVG is sanitized (scripts, event handlers, external references and
foreignObject removed); XML (SVG / draw.io) with DOCTYPE or ENTITY declarations is rejected
(XXE / entity-expansion defence); PDFs are stored as opaque bytes and never executed.
"""
from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import DfdDocument, DfdNavigationEdge, DfdScreenMapping, DfdVersion, Project

ALLOWED_EXTENSIONS = {
    "png": ("png", "image/png"),
    "jpg": ("jpg", "image/jpeg"),
    "jpeg": ("jpg", "image/jpeg"),
    "pdf": ("pdf", "application/pdf"),
    "svg": ("svg", "image/svg+xml"),
    "drawio": ("drawio", "application/vnd.jgraph.mxfile"),
    "xml": ("drawio", "application/vnd.jgraph.mxfile"),
    "json": ("json", "application/json"),
}
DEFAULT_DOCUMENT_NAME = "Navigation DFD"

_SVG_NS = "http://www.w3.org/2000/svg"
_XLINK_NS = "http://www.w3.org/1999/xlink"
_DANGEROUS_SVG_TAGS = {"script", "foreignobject", "iframe", "embed", "object", "audio", "video", "handler", "listener", "set"}
_SAFE_DATA_IMAGE = re.compile(r"^data:image/(png|jpe?g|gif|webp);base64,", re.IGNORECASE)
_CSS_BAD = re.compile(r"(@import[^;]*;?|expression\s*\(|javascript:|url\(\s*['\"]?(?!#)[^)]*\))", re.IGNORECASE)
_DTD_RE = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)


class DfdValidationError(ValueError):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def max_upload_bytes() -> int:
    return int(settings.dfd_max_upload_mb) * 1024 * 1024


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def safe_parse_xml(data: bytes) -> ET.Element:
    """Parse XML with DTD/entity declarations forbidden (equivalent to defusedxml forbid_dtd)."""
    if _DTD_RE.search(data):
        raise DfdValidationError("XML with DOCTYPE/ENTITY declarations is not allowed (XXE protection).")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise DfdValidationError(f"Malformed XML: {exc}") from exc


def _text_head(data: bytes, n: int = 4096) -> str:
    head = data[:n]
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:]
    return head.decode("utf-8", errors="replace").lstrip()


def detect_file_type(filename: str, data: bytes) -> tuple[str, str]:
    """Return (file_type, mime) or raise; extension and content signature must agree."""
    if not data:
        raise DfdValidationError("Empty file.")
    if len(data) > max_upload_bytes():
        raise DfdValidationError(f"File exceeds the {settings.dfd_max_upload_mb} MB DFD upload limit.")
    ext = Path(filename or "").suffix.lower().lstrip(".")
    if ext not in ALLOWED_EXTENSIONS:
        raise DfdValidationError(
            "Unsupported DFD file type. Allowed: PNG, JPG, JPEG, PDF, SVG, Draw.io (.drawio/.xml), JSON."
        )
    file_type, mime = ALLOWED_EXTENSIONS[ext]
    head = _text_head(data)
    ok = {
        "png": data.startswith(b"\x89PNG\r\n\x1a\n"),
        "jpg": data[:3] == b"\xff\xd8\xff",
        "pdf": data[:5] == b"%PDF-",
        "svg": "<svg" in head.lower() and head.startswith("<"),
        "drawio": head.startswith("<") and ("<mxfile" in head or "<mxGraphModel" in head),
        "json": head[:1] in ("{", "["),
    }[file_type]
    if not ok:
        raise DfdValidationError(f"File content does not match the .{ext} extension (signature check failed).")
    return file_type, mime


def sanitize_svg(data: bytes) -> tuple[bytes, list[str]]:
    root = safe_parse_xml(data)
    if _local(root.tag) != "svg":
        raise DfdValidationError("SVG root element must be <svg>.")
    notes: list[str] = []

    def clean(el: ET.Element) -> None:
        for child in list(el):
            name = _local(child.tag)
            attr_name = (child.get("attributeName") or "").lower()
            if name in _DANGEROUS_SVG_TAGS or (name.startswith("animate") and ("href" in attr_name or attr_name.startswith("on"))):
                el.remove(child)
                notes.append(f"removed <{name}>")
                continue
            if name == "style" and child.text and _CSS_BAD.search(child.text):
                child.text = _CSS_BAD.sub("", child.text)
                notes.append("stripped external/script CSS from <style>")
            clean(child)
        for attr in list(el.attrib):
            low = _local(attr)
            val = el.attrib[attr]
            if low.startswith("on"):
                del el.attrib[attr]
                notes.append(f"removed {low} handler")
            elif low == "href":
                if not (val.startswith("#") or (_local(el.tag) == "image" and _SAFE_DATA_IMAGE.match(val))):
                    del el.attrib[attr]
                    notes.append("removed external href")
            elif low == "style" and _CSS_BAD.search(val):
                el.attrib[attr] = _CSS_BAD.sub("", val)
                notes.append("stripped external/script CSS from style attribute")
            elif "javascript:" in val.lower():
                del el.attrib[attr]
                notes.append(f"removed javascript: in {low}")

    clean(root)
    ET.register_namespace("", _SVG_NS)
    ET.register_namespace("xlink", _XLINK_NS)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True), sorted(set(notes))


def sanitize_upload(file_type: str, data: bytes) -> tuple[bytes, list[str]]:
    if file_type == "svg":
        return sanitize_svg(data)
    if file_type == "drawio":
        root = safe_parse_xml(data)
        if _local(root.tag) not in ("mxfile", "mxgraphmodel"):
            raise DfdValidationError("Draw.io XML root must be <mxfile> or <mxGraphModel>.")
        return data, ["draw.io XML parsed without DTD/entities"]
    if file_type == "json":
        try:
            json.loads(data.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise DfdValidationError(f"Invalid JSON navigation file: {exc}") from exc
        return data, []
    if file_type == "pdf":
        return data, ["PDF stored as opaque bytes; never executed; previewed in a sandboxed frame"]
    return data, []


def _safe_filename(name: str, file_type: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name or "dfd").stem).strip("._")[:100] or "dfd"
    ext = Path(name or "").suffix.lower().lstrip(".") or file_type
    return f"{stem}.{ext}"


def get_or_create_document(db: Session, project_id: int, name: str | None, actor: str | None) -> DfdDocument:
    doc_name = (name or DEFAULT_DOCUMENT_NAME).strip()[:256] or DEFAULT_DOCUMENT_NAME
    doc = db.scalar(select(DfdDocument).where(DfdDocument.project_id == project_id, DfdDocument.name == doc_name))
    if doc is None:
        doc = DfdDocument(project_id=project_id, name=doc_name, created_by=actor)
        db.add(doc)
        db.flush()
    return doc


def scoped_version(db: Session, project_id: int, version_id: int) -> DfdVersion:
    row = db.get(DfdVersion, version_id)
    if row is None or row.project_id != project_id:
        raise LookupError("DFD version not found")
    return row


def store_dfd_upload(
    db: Session,
    project: Project,
    *,
    filename: str,
    data: bytes,
    actor: str | None = None,
    document_name: str | None = None,
) -> dict[str, Any]:
    """Validate, sanitize, hash and store a new DFD version (unchanged bytes reuse the current version)."""
    file_type, mime = detect_file_type(filename, data)
    clean, notes = sanitize_upload(file_type, data)
    sha = hashlib.sha256(clean).hexdigest()
    doc = get_or_create_document(db, project.id, document_name, actor)
    if doc.current_version_id:
        current = db.get(DfdVersion, doc.current_version_id)
        if current is not None and current.sha256 == sha:
            db.commit()
            return {"version": current, "unchanged": True}
    next_no = int(
        db.scalar(select(func.max(DfdVersion.version_no)).where(DfdVersion.document_id == doc.id)) or 0
    ) + 1
    folder = settings.dfd_dir / project.slug / f"d{doc.id}-v{next_no}"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / _safe_filename(filename, file_type)
    dest.write_bytes(clean)
    version = DfdVersion(
        project_id=project.id,
        document_id=doc.id,
        version_no=next_no,
        filename=Path(filename).name[:512],
        file_type=file_type,
        mime_type=mime,
        size_bytes=len(clean),
        sha256=sha,
        storage_path=str(dest),
        sanitize_notes=json.dumps(notes),
        extraction_status="pending",
        uploaded_by=actor,
    )
    db.add(version)
    db.flush()
    doc.current_version_id = version.id
    db.commit()
    db.refresh(version)
    return {"version": version, "unchanged": False}


def serialize_version(v: DfdVersion, *, include_extraction: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": v.id,
        "project_id": v.project_id,
        "document_id": v.document_id,
        "version_no": v.version_no,
        "filename": v.filename,
        "file_type": v.file_type,
        "mime_type": v.mime_type,
        "size_bytes": v.size_bytes,
        "sha256": v.sha256,
        "sanitize_notes": json.loads(v.sanitize_notes) if v.sanitize_notes else [],
        "extraction_status": v.extraction_status,
        "extraction_method": v.extraction_method,
        "ai_model": v.ai_model,
        "ai_tokens_in": v.ai_tokens_in or 0,
        "ai_tokens_out": v.ai_tokens_out or 0,
        "approval_status": v.approval_status,
        "approved_by": v.approved_by,
        "approved_at": v.approved_at.isoformat() if v.approved_at else None,
        "uploaded_by": v.uploaded_by,
        "created_at": v.created_at.isoformat() if v.created_at else None,
    }
    if include_extraction:
        out["extraction"] = json.loads(v.extraction_json) if v.extraction_json else None
    return out


def list_dfd_state(db: Session, project_id: int) -> dict[str, Any]:
    docs = list(db.scalars(select(DfdDocument).where(DfdDocument.project_id == project_id).order_by(DfdDocument.id)).all())
    out_docs = []
    for d in docs:
        versions = list(
            db.scalars(
                select(DfdVersion).where(DfdVersion.document_id == d.id).order_by(DfdVersion.version_no.desc())
            ).all()
        )
        out_docs.append(
            {
                "id": d.id,
                "name": d.name,
                "current_version_id": d.current_version_id,
                "approved_version_id": d.approved_version_id,
                "versions": [serialize_version(v) for v in versions],
            }
        )
    return {
        "project_id": project_id,
        "documents": out_docs,
        "limits": {"max_upload_mb": settings.dfd_max_upload_mb, "allowed_extensions": sorted(ALLOWED_EXTENSIONS)},
    }


def version_counts(db: Session, version_id: int) -> dict[str, int]:
    edges = db.scalar(select(func.count()).select_from(DfdNavigationEdge).where(DfdNavigationEdge.version_id == version_id)) or 0
    maps = db.scalar(select(func.count()).select_from(DfdScreenMapping).where(DfdScreenMapping.version_id == version_id)) or 0
    return {"edges": int(edges), "mappings": int(maps)}
