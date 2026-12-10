"""Figma export reference documents (PDF / PNG / JPG / ZIP) — project-scoped, versioned, deterministic.

Figma PDF/PNG exports are the source of truth for screen content, documented flows, expected copy and
(platform-specific) error messages. They are NEVER a locator source: locators, test IDs and screen node
provenance come only from Figma JSON/REST. Frames are mapped to imported screens by exact frame code + name;
ambiguous or missing frames become QA clarifications / a missing-screens report, never silent mappings.

Files live under ``data/reference_docs/<project_slug>/figma_exports/<document>/v<n>/``; each version is an
approved ``project_requirements`` knowledge record (evidence: SHA-256, content hash, parsed frames).
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import threading
import zipfile
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import DfdDocument, DfdScreenMapping, Element, KnowledgeRecord, Locator, Project, QAClarification, Screen, TestCase

KB_CATEGORY = "project_requirements"
RECORD_CATEGORY = "Figma Export Reference"
SEED_PREFIX = "figma-ref"
KIND = "figma_export_reference"
QA_KEY_PREFIX = "figref"
CASE_PREFIX = "AUTO-REF"
REF_BLOCK_START = "[Figma export reference]"
REF_BLOCK_END = "[/Figma export reference]"
SYNC_PARSE_MAX_BYTES = 30 * 1024 * 1024

ALLOWED = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "zip": "application/zip"}
ZIP_MEMBER_TYPES = {"pdf", "png", "jpg", "jpeg"}
ZIP_MAX_MEMBERS = 500
ZIP_MAX_TOTAL_BYTES = 1024 * 1024 * 1024

_CODE = r"(?:[A-Z]{2,5}\d{0,3}|iOS)_\d{2}[A-Z]{0,2}(?:\.\d{1,2})?"
CODE_RE = re.compile(rf"\b({_CODE})(?=[_ ])")
TITLE_RE = re.compile(rf"^({_CODE})_(.+)$")
SPLIT_RE = re.compile(rf"(?=\b{_CODE}_)")
NAV_RE = re.compile(
    r"[“\"]([^”\"]{1,80})[”\"][^“\"]{0,40}?\b(?:goes to|leads to|takes the user to|takes user to|sends (?:the )?user (?:back )?to|"
    rf"navigates to|opens)\s+(?:the\s+)?({_CODE})"
)
NOTE_HINTS = ("update", "goes to", "leads to", "takes the user", "displayed", "tap", "removed", "error", "button", "pop up", "toast")
NOISE = {"9:41", "“The”", "the", "to", "space", "return", "ABC", "Notes", "Primary", "Not needed"}


class ReferenceDocError(ValueError):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _dumps(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, default=str)


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return default


def max_upload_bytes() -> int:
    return int(settings.reference_docs_max_upload_mb) * 1024 * 1024


# ---------------------------------------------------------------- validation

def detect_reference_type(filename: str, data: bytes) -> str:
    """Extension AND magic bytes must agree; returns pdf | png | jpg | zip."""
    if not data:
        raise ReferenceDocError("Empty file.")
    if len(data) > max_upload_bytes():
        raise ReferenceDocError(f"File exceeds the {settings.reference_docs_max_upload_mb} MB reference upload limit.")
    ext = Path(filename or "").suffix.lower().lstrip(".")
    if ext not in ALLOWED:
        raise ReferenceDocError("Unsupported reference file type. Allowed: PDF, PNG, JPG, JPEG, ZIP (of PDF/PNG/JPG).")
    ok = {
        "pdf": data[:5] == b"%PDF-",
        "png": data.startswith(b"\x89PNG\r\n\x1a\n"),
        "jpg": data[:3] == b"\xff\xd8\xff",
        "jpeg": data[:3] == b"\xff\xd8\xff",
        "zip": data[:4] == b"PK\x03\x04",
    }[ext]
    if not ok:
        raise ReferenceDocError(f"File content does not match the .{ext} extension (signature check failed).")
    return "jpg" if ext == "jpeg" else ext


def _zip_members(data: bytes) -> list[tuple[str, str, bytes]]:
    """Validated (posix path, type, bytes) members; rejects traversal, nested archives and bombs."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ReferenceDocError(f"Invalid ZIP archive: {exc}") from exc
    infos = [i for i in zf.infolist() if not i.is_dir()]
    if len(infos) > ZIP_MAX_MEMBERS:
        raise ReferenceDocError(f"ZIP has more than {ZIP_MAX_MEMBERS} files.")
    if sum(i.file_size for i in infos) > ZIP_MAX_TOTAL_BYTES:
        raise ReferenceDocError("ZIP uncompressed size exceeds the limit.")
    out: list[tuple[str, str, bytes]] = []
    for info in infos:
        name = info.filename.replace("\\", "/")
        p = PurePosixPath(name)
        if p.is_absolute() or ".." in p.parts or re.match(r"^[A-Za-z]:", name):
            raise ReferenceDocError(f"Unsafe path in ZIP: {name}")
        if p.parts and (p.parts[0] == "__MACOSX" or p.name.startswith("._") or p.name in (".DS_Store", "Thumbs.db")):
            continue
        ext = p.suffix.lower().lstrip(".")
        if ext not in ZIP_MEMBER_TYPES:
            raise ReferenceDocError(f"ZIP member type not allowed: {name} (allowed: PDF, PNG, JPG).")
        blob = zf.read(info)
        detect_reference_type(p.name, blob)
        out.append((name, "jpg" if ext == "jpeg" else ext, blob))
    if not out:
        raise ReferenceDocError("ZIP contains no PDF/PNG/JPG files.")
    return out


# ---------------------------------------------------------------- parsing

def frame_code(title: str) -> str | None:
    t = re.sub(r"\s*\.\s*(?=\d)", ".", title or "")
    m = re.match(rf"^({_CODE})", t)
    return m.group(1) if m else None


def _norm_name(s: str) -> str:
    s = re.sub(r"\s*\.\s*(?=\d)", ".", s or "")
    parts = s.split("_", 2)
    tail = parts[2] if len(parts) == 3 and frame_code(s) else s
    return re.sub(r"[^a-z0-9]+", "", tail.lower())


Run = tuple[int, float, float, float, str]  # (text object id, x, y, size, text)


def _pdf_runs(data: bytes) -> tuple[int, list[Run]]:
    """Positioned text runs; each PDF text object (BT…ET) is one Figma text layer."""
    from pypdf import PdfReader
    from pypdf import apply_configuration

    runs: list[Run] = []
    state = {"bt": 0}

    def before(op, args, cm, tm):  # noqa: ANN001
        if op == b"BT":
            state["bt"] += 1

    # Figma exports one huge canvas page; raise pypdf's parsing budget within fixed bounds (no code is executed).
    with apply_configuration(
        stream_parsing_work_maximum_count=100_000_000,
        maximum_declared_stream_length=400_000_000,
        zlib_maximum_output_length=800_000_000,
        array_based_stream_maximum_output_length=800_000_000,
    ):
        reader = PdfReader(io.BytesIO(data))
        for page_no, page in enumerate(reader.pages):
            y_off = -page_no * 1_000_000

            def visit(text, cm, tm, font, size, _off=y_off):  # noqa: ANN001
                if not text or not text.strip():
                    return
                x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
                y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
                scale = (abs(tm[0] * cm[0]) or 1.0)
                runs.append((state["bt"] + _off, x, y + _off, float(size or 10) * scale, text))

            page.extract_text(visitor_text=visit, visitor_operand_before=before)
        return len(reader.pages), runs


def _blocks(runs: list[Run]) -> list[dict[str, Any]]:
    """One block per text layer: runs on one baseline are concatenated, wrapped lines joined by a space."""
    by_obj: dict[int, list[Run]] = {}
    for r in runs:
        by_obj.setdefault(r[0], []).append(r)
    blocks: list[dict[str, Any]] = []
    for items in by_obj.values():
        lines: list[list[Run]] = []
        for r in items:  # content-stream order: left → right, top → bottom
            if lines and abs(lines[-1][-1][2] - r[2]) <= max(1.5, r[3] * 0.3):
                lines[-1].append(r)
            else:
                lines.append([r])
        text = " ".join("".join(r[4] for r in ln) for ln in lines)
        text = re.sub(r"\s+", " ", text).strip()
        if text:
            blocks.append({"x": min(r[1] for r in items), "y": max(r[2] for r in items), "size": items[0][3], "text": text})
    return blocks


def _clean_title(t: str) -> str:
    t = re.sub(r"\s*\.\s*(?=\d)", ".", t)
    return re.sub(r"\s+", " ", t).strip()


def parse_text_layout(runs: list[Run], *, source_name: str = "") -> dict[str, Any]:
    """Deterministic frame extraction from positioned text (PDF y axis points up)."""
    blocks = _blocks(runs)
    titles: list[dict[str, Any]] = []
    for b in blocks:
        if len(b["text"]) > 200:
            continue
        parts = [p.strip() for p in SPLIT_RE.split(b["text"]) if p.strip()]
        if not parts or not TITLE_RE.match(_clean_title(parts[0])):
            continue
        for p in parts:
            m = TITLE_RE.match(_clean_title(p))
            if m and len(p) < 100:
                titles.append({"code": m.group(1), "title": f"{m.group(1)}_{m.group(2).strip()}", "x": b["x"], "y": b["y"]})
    # Side-by-side titles in one merged line: spread them using the next title's x when available.
    frames: dict[str, dict[str, Any]] = {}
    notes: list[dict[str, Any]] = []
    for b in blocks:
        txt = b["text"]
        if txt in NOISE or len(txt) <= 1:
            continue
        if TITLE_RE.match(_clean_title(txt)) and len(txt) < 100:
            continue
        cands = [t for t in titles if t["y"] > b["y"] and t["x"] - 25 <= b["x"] <= t["x"] + 520 and t["y"] - b["y"] < 1500]
        owner = None
        if cands:
            # Frames form a grid: take the nearest title column to the left, then the nearest title above in it
            # (a wrapped neighbour title sits higher, so vertical distance alone picks the wrong column).
            col_x = max(t["x"] for t in cands)
            owner = min((t for t in cands if t["x"] >= col_x - 40), key=lambda t: t["y"] - b["y"])
        is_note = len(txt) > 40 and any(h in txt.lower() for h in NOTE_HINTS)
        if owner is None:
            if is_note:
                notes.append({"frame": None, "text": txt})
            continue
        f = frames.setdefault(owner["title"], {"code": owner["code"], "title": owner["title"], "texts": [], "notes": []})
        (f["notes"] if is_note and len(txt) > 80 else f["texts"]).append(txt)
    for t in titles:
        frames.setdefault(t["title"], {"code": t["code"], "title": t["title"], "texts": [], "notes": []})
    all_text = " ".join(b["text"] for b in blocks)
    nav: list[dict[str, Any]] = []
    for f in frames.values():
        for n in f["notes"] + f["texts"]:
            for trig, dest in NAV_RE.findall(n):
                nav.append({"from_code": f["code"], "trigger": trig.strip(), "to_code": dest, "evidence": n[:400]})
    for n in notes:
        for trig, dest in NAV_RE.findall(n["text"]):
            nav.append({"from_code": None, "trigger": trig.strip(), "to_code": dest, "evidence": n["text"][:400]})
    return {
        "frames": sorted(frames.values(), key=lambda f: f["title"]),
        "unassigned_notes": notes[:200],
        "documented_navigation": nav,
        "referenced_codes": sorted(set(CODE_RE.findall(all_text))),
        "text_sha256": hashlib.sha256(all_text.encode("utf-8")).hexdigest(),
        "source": source_name,
    }


def _platform_for(source_name: str, title: str) -> str | None:
    s = f"{source_name} {title}".lower()
    if "(ios)" in s or title.startswith("iOS_") or "ios error" in s:
        return "ios"
    if "(android)" in s or title.startswith("AD_") or "android error" in s:
        return "android"
    return None


def _error_messages(parsed: dict[str, Any], source_name: str) -> list[dict[str, Any]]:
    if "error" not in source_name.lower():
        return []
    out: list[dict[str, Any]] = []
    for f in parsed["frames"]:
        texts = [t for t in f["texts"] if not t.lower().startswith(("update", "removed", "updated", "relevant asana"))]
        if not texts:
            continue
        button = next((t for t in reversed(texts) if t in ("OK", "Resume", "Cancel", "Retry", "Try Again")), None)
        body = [t for t in texts[1:] if t != button]
        removed = any(n.lower().startswith("removed") or " removed " in n.lower() for n in f["texts"] + f["notes"])
        out.append({
            "code": f["code"], "title": f["title"], "platform": "android" if "android" in source_name.lower() else "ios",
            "heading": texts[0], "message": " ".join(body).strip(), "button": button, "removed_in_design": removed,
        })
    return out


def parse_reference_bytes(filename: str, file_type: str, data: bytes) -> dict[str, Any]:
    """Parse one file (PDF text layout, image filename, or every ZIP member)."""
    if file_type == "pdf":
        pages, runs = _pdf_runs(data)
        parsed = parse_text_layout(runs, source_name=filename)
        parsed["page_count"] = pages
        parsed["image_only"] = not runs
        parsed["error_messages"] = _error_messages(parsed, filename)
        for f in parsed["frames"]:
            f["platform"] = _platform_for(filename, f["title"])
            f["source_file"] = filename
        return parsed
    if file_type in ("png", "jpg"):
        # Frame names may contain "/" (e.g. "and/or"), which ZIP tools turn into folders — keep the whole name.
        full = filename.replace("\\", "/").rsplit(".", 1)[0]
        m = re.search(rf"{_CODE}_", full)
        stem = full[m.start():] if m else PurePosixPath(full).name
        code = frame_code(stem)
        frames = [{"code": code, "title": _clean_title(stem), "texts": [], "notes": [], "image_only": True,
                   "platform": _platform_for(filename, stem), "source_file": filename}] if code else []
        return {"frames": frames, "unassigned_notes": [], "documented_navigation": [], "referenced_codes": [code] if code else [],
                "text_sha256": hashlib.sha256(data).hexdigest(), "image_only": True, "page_count": 1, "error_messages": []}
    if file_type == "zip":
        merged: dict[str, Any] = {"frames": [], "unassigned_notes": [], "documented_navigation": [], "referenced_codes": [],
                                  "error_messages": [], "members": [], "image_only": True}
        for name, mtype, blob in _zip_members(data):
            sub = parse_reference_bytes(name, mtype, blob)
            merged["members"].append({"name": name, "type": mtype, "bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest(),
                                      "frames": [f["title"] for f in sub["frames"]]})
            for k in ("frames", "unassigned_notes", "documented_navigation", "error_messages"):
                merged[k].extend(sub.get(k) or [])
            merged["referenced_codes"] = sorted(set(merged["referenced_codes"]) | set(sub.get("referenced_codes") or []))
            merged["image_only"] = merged["image_only"] and bool(sub.get("image_only"))
        merged["text_sha256"] = hashlib.sha256(_dumps(sorted(m["sha256"] for m in merged["members"])).encode()).hexdigest()
        merged["page_count"] = len(merged["members"])
        return merged
    raise ReferenceDocError(f"Unsupported type {file_type}")


# ---------------------------------------------------------------- storage

def _safe(name: str, default: str = "file") -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name or default).strip("._")[:120] or default


def _document_base(filename: str) -> str:
    stem = Path(filename or "reference").stem
    return re.sub(r"\s*\(\d+\)\s*$", "", stem).strip() or "reference"


def _records(db: Session, project_id: int) -> list[KnowledgeRecord]:
    return list(db.scalars(
        select(KnowledgeRecord).where(KnowledgeRecord.project_id == project_id, KnowledgeRecord.seed_key.like(f"{SEED_PREFIX}:{project_id}:%"))
        .order_by(KnowledgeRecord.id)
    ).all())


def _codes(parsed: dict[str, Any] | None) -> set[str]:
    return {f["code"] for f in (parsed or {}).get("frames") or [] if f.get("code")}


def serialize_record(r: KnowledgeRecord, *, include_parsed: bool = False) -> dict[str, Any]:
    ev = _loads(r.evidence_json, {})
    app = _loads(r.applicability_json, {})
    out = {
        "id": r.id, "project_id": r.project_id, "document": app.get("document"), "version_no": int(r.version or 1),
        "current": bool(app.get("current")), "filename": ev.get("filename"), "aliases": ev.get("aliases") or [],
        "file_type": ev.get("file_type"), "size_bytes": ev.get("size_bytes"), "sha256": ev.get("sha256"),
        "content_sha256": ev.get("content_sha256"), "parse_status": ev.get("parse_status"), "parse_error": ev.get("parse_error"),
        "frame_count": len((ev.get("parsed") or {}).get("frames") or []),
        "error_message_count": len((ev.get("parsed") or {}).get("error_messages") or []),
        "approval_status": r.approval_status, "revalidation_status": r.revalidation_status,
        "uploaded_by": ev.get("uploaded_by"), "uploaded_at": ev.get("uploaded_at"), "title": r.title,
    }
    if include_parsed:
        out["parsed"] = ev.get("parsed")
    return out


def _body_for(document: str, version_no: int, parsed: dict[str, Any] | None) -> str:
    if not parsed:
        return f"Figma export reference '{document}' v{version_no} (parsing pending)."
    lines = [f"Figma export reference '{document}' v{version_no} — source of truth for screen content, flows and copy "
             "(never a locator source).", f"Frames ({len(parsed.get('frames') or [])}):"]
    for f in (parsed.get("frames") or [])[:400]:
        txt = " | ".join(f.get("texts") or [])[:300]
        lines.append(f"- {f['title']}" + (f": {txt}" if txt else " (image only)"))
    for e in (parsed.get("error_messages") or [])[:200]:
        lines.append(f"* [{e['platform']}] {e['code']}: {e['heading']} — {e['message']} [{e.get('button') or ''}]")
    return "\n".join(lines)


def _apply_parsed(rec: KnowledgeRecord, parsed: dict[str, Any] | None, error: str | None = None) -> None:
    ev = _loads(rec.evidence_json, {})
    app = _loads(rec.applicability_json, {})
    ev["parsed"] = parsed
    ev["parse_status"] = "failed" if error else ("parsed" if parsed is not None else "pending")
    ev["parse_error"] = error
    if parsed is not None:
        ev["content_sha256"] = parsed.get("text_sha256")
        app["screen_codes"] = sorted(_codes(parsed))
    rec.evidence_json = _dumps(ev)
    rec.applicability_json = _dumps(app)
    rec.body = _body_for(app.get("document") or "", int(rec.version or 1), parsed)
    rec.summary = (f"{len((parsed or {}).get('frames') or [])} frames, "
                   f"{len((parsed or {}).get('error_messages') or [])} error messages") if parsed else ev["parse_status"]


def store_reference_upload(
    db: Session, project: Project, *, filename: str, data: bytes, actor: str | None = None,
    parse: bool | None = None,
) -> dict[str, Any]:
    """Validate, hash, dedupe, version and register one Figma export file for ``project`` (commits)."""
    file_type = detect_reference_type(filename, data)
    if file_type == "zip":
        _zip_members(data)
    sha = hashlib.sha256(data).hexdigest()
    records = _records(db, project.id)
    for r in records:
        ev = _loads(r.evidence_json, {})
        if ev.get("sha256") == sha:
            return {"record": r, "status": "unchanged", "message": f"Identical file already stored as {serialize_record(r)['document']} v{r.version}."}
    do_parse = parse if parse is not None else len(data) <= SYNC_PARSE_MAX_BYTES
    parsed = parse_reference_bytes(filename, file_type, data) if do_parse else None
    base = _document_base(filename)
    content_sha = parsed.get("text_sha256") if parsed else None
    if content_sha:
        for r in records:
            ev = _loads(r.evidence_json, {})
            if ev.get("content_sha256") == content_sha and _loads(r.applicability_json, {}).get("current"):
                aliases = list(ev.get("aliases") or [])
                if not any(a.get("sha256") == sha for a in aliases):
                    aliases.append({"filename": Path(filename).name, "sha256": sha, "size_bytes": len(data),
                                    "uploaded_by": actor, "uploaded_at": _utcnow().isoformat()})
                ev["aliases"] = aliases
                r.evidence_json = _dumps(ev)
                db.commit()
                return {"record": r, "status": "duplicate_content",
                        "message": f"Same content as {serialize_record(r)['document']} v{r.version} (only export metadata differs) — recorded as alias."}
    # Same base name but a disjoint frame set is a different Figma section, not a newer version.
    document = base
    same = [r for r in records if _loads(r.applicability_json, {}).get("document") == base and _loads(r.applicability_json, {}).get("current")]
    if same and parsed:
        prev_codes = set(_loads(same[-1].applicability_json, {}).get("screen_codes") or [])
        new_codes = _codes(parsed)
        if prev_codes and new_codes and not (prev_codes & new_codes):
            groups = sorted({c.split(".")[0][:-1] if c[-1].isalpha() else c for c in new_codes})
            document = f"{base} [{', '.join(groups[:3])}]"
    versions = [r for r in records if _loads(r.applicability_json, {}).get("document") == document]
    version_no = max((int(r.version or 0) for r in versions), default=0) + 1
    folder = settings.reference_docs_dir / project.slug / "figma_exports" / _safe(document, "reference") / f"v{version_no}"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / _safe(Path(filename).name)
    dest.write_bytes(data)
    for r in versions:
        app = _loads(r.applicability_json, {})
        if app.get("current"):
            app["current"] = False
            r.applicability_json = _dumps(app)
            r.revalidation_status = "superseded"
    rec = KnowledgeRecord(
        project_id=project.id, scope="project", source=f"figma_export:{Path(filename).name}"[:1024], version=str(version_no),
        category=RECORD_CATEGORY, title=f"Figma export: {document} (v{version_no})"[:512], body="",
        approval_status="approved", confidence=1.0, evidence_ref=str(dest)[:1024],
        seed_key=f"{SEED_PREFIX}:{project.id}:{_safe(document)}:v{version_no}"[:512], kb_category=KB_CATEGORY,
        evidence_json=_dumps({
            "kind": KIND, "filename": Path(filename).name, "file_type": file_type, "mime_type": ALLOWED[file_type],
            "size_bytes": len(data), "sha256": sha, "storage_path": str(dest), "uploaded_by": actor,
            "uploaded_at": _utcnow().isoformat(), "aliases": [],
            "locator_policy": "Reference only — locators come exclusively from Figma JSON/REST with node provenance.",
        }),
        applicability_json=_dumps({"kind": KIND, "document": document, "current": True, "project_id": project.id}),
        dependency_json=_dumps({"previous_version_ids": [r.id for r in versions]}),
        revalidation_status="current",
    )
    _apply_parsed(rec, parsed)
    db.add(rec)
    db.commit()
    db.refresh(rec)
    return {"record": rec, "status": "stored", "message": f"Stored {Path(filename).name} as {document} v{version_no}."}


def parse_record(db: Session, project_id: int, record_id: int) -> KnowledgeRecord:
    rec = scoped_record(db, project_id, record_id)
    ev = _loads(rec.evidence_json, {})
    try:
        data = Path(ev["storage_path"]).read_bytes()
        _apply_parsed(rec, parse_reference_bytes(ev["filename"], ev["file_type"], data))
    except Exception as exc:  # noqa: BLE001 — parse failure is recorded on the record, never raised to the job runner
        _apply_parsed(rec, None, error=str(exc)[:500])
    db.commit()
    return rec


def parse_in_background(project_id: int, record_id: int) -> None:
    from app.database import SessionLocal

    def _run() -> None:
        with SessionLocal() as db:
            parse_record(db, project_id, record_id)

    threading.Thread(target=_run, name=f"refdoc-parse-{record_id}", daemon=True).start()


def scoped_record(db: Session, project_id: int, record_id: int) -> KnowledgeRecord:
    rec = db.get(KnowledgeRecord, record_id)
    if rec is None or rec.project_id != project_id or not (rec.seed_key or "").startswith(f"{SEED_PREFIX}:{project_id}:"):
        raise LookupError("Reference document not found")
    return rec


def stored_file(rec: KnowledgeRecord) -> tuple[Path, str, str]:
    """(path, mime, download name) of a stored version; LookupError if the file is gone."""
    ev = _loads(rec.evidence_json, {})
    path = Path(ev.get("storage_path") or "")
    if not path.is_file():
        raise LookupError("Stored file is missing")
    return path, ALLOWED.get(ev.get("file_type") or "", "application/octet-stream"), ev.get("filename") or path.name


def list_reference_docs(db: Session, project_id: int) -> list[dict[str, Any]]:
    return [serialize_record(r) for r in _records(db, project_id)]


# ---------------------------------------------------------------- frame index & screen mapping

def reference_frames(db: Session, project_id: int) -> dict[str, dict[str, Any]]:
    """code -> merged frame evidence across CURRENT reference versions (texts from PDFs win over images)."""
    out: dict[str, dict[str, Any]] = {}
    for r in _records(db, project_id):
        app = _loads(r.applicability_json, {})
        if not app.get("current"):
            continue
        ev = _loads(r.evidence_json, {})
        parsed = ev.get("parsed") or {}
        errs = {e["code"]: e for e in parsed.get("error_messages") or []}
        for f in parsed.get("frames") or []:
            code = f.get("code")
            if not code:
                continue
            cur = out.setdefault(code, {"code": code, "titles": [], "texts": [], "notes": [], "sources": [], "platforms": set(),
                                        "error_messages": [], "image_only": True})
            if f["title"] not in cur["titles"]:
                cur["titles"].append(f["title"])
            cur["texts"] += [t for t in f.get("texts") or [] if t not in cur["texts"]]
            cur["notes"] += [t for t in f.get("notes") or [] if t not in cur["notes"]]
            src = {"record_id": r.id, "document": app.get("document"), "version_no": int(r.version or 1), "file": ev.get("filename")}
            if src not in cur["sources"]:
                cur["sources"].append(src)
            if f.get("platform"):
                cur["platforms"].add(f["platform"])
            if code in errs and errs[code] not in cur["error_messages"]:
                cur["error_messages"].append(errs[code])
            cur["image_only"] = cur["image_only"] and bool(f.get("image_only") or not f.get("texts"))
        for nav in parsed.get("documented_navigation") or []:
            if nav.get("from_code") in out:
                out[nav["from_code"]].setdefault("navigation", [])
                if nav not in out[nav["from_code"]]["navigation"]:
                    out[nav["from_code"]]["navigation"].append(nav)
    for v in out.values():
        v["platforms"] = sorted(v["platforms"])
        v["title"] = v["titles"][0]
    return out


def _screen_index(db: Session, project_id: int) -> dict[str, list[Screen]]:
    idx: dict[str, list[Screen]] = {}
    for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all():
        code = frame_code(s.name or "") or (s.screen_code or "").split("__")[0]
        if code:
            idx.setdefault(code, []).append(s)
    return idx


def map_frame(frame: dict[str, Any], screens_by_code: dict[str, list[Screen]]) -> dict[str, Any]:
    """Exact code + unique normalized-name match → mapped; several candidates → ambiguous; none → missing."""
    cands = screens_by_code.get(frame["code"], [])
    if not cands:
        return {"status": "missing", "screen_id": None, "candidates": []}
    wanted = {_norm_name(t) for t in frame["titles"]}
    exact = [s for s in cands if _norm_name(s.name or "") in wanted]
    cand_out = [{"screen_id": s.id, "name": s.name, "figma_node_id": s.figma_node_id} for s in cands]
    if len(exact) == 1:
        return {"status": "mapped", "screen_id": exact[0].id, "match_rule": "frame code + exact name", "candidates": cand_out}
    if not exact and len(cands) == 1:
        sim = max(SequenceMatcher(None, _norm_name(cands[0].name or ""), w).ratio() for w in wanted)
        if sim >= 0.8:
            return {"status": "mapped", "screen_id": cands[0].id, "match_rule": f"frame code + similar name ({sim:.2f})", "candidates": cand_out}
    return {"status": "ambiguous", "screen_id": None, "candidates": cand_out,
            "reason": "several imported screens share this frame name" if len(exact) > 1 else "frame code matches but names differ"}


def build_reference_report(db: Session, project_id: int) -> dict[str, Any]:
    """Frame ↔ screen mapping, missing screens (grouped by document) and Figma data gaps (read-only)."""
    frames = reference_frames(db, project_id)
    by_code = _screen_index(db, project_id)
    screen_ids = [s.id for ss in by_code.values() for s in ss]
    el_counts: dict[int, int] = {}
    for sid in db.scalars(select(Element.screen_id).where(Element.project_id == project_id)).all():
        el_counts[sid] = el_counts.get(sid, 0) + 1
    loc_counts: dict[int, int] = {}
    for sid in db.scalars(select(Locator.screen_id).where(Locator.project_id == project_id)).all():
        if sid is not None:
            loc_counts[sid] = loc_counts.get(sid, 0) + 1
    case_counts: dict[int, int] = {}
    for sid in db.scalars(select(TestCase.screen_id).where(TestCase.project_id == project_id)).all():
        if sid is not None:
            case_counts[sid] = case_counts.get(sid, 0) + 1
    docs: dict[str, dict[str, Any]] = {}
    mapping: dict[str, dict[str, Any]] = {}
    for code, f in sorted(frames.items()):
        m = map_frame(f, by_code)
        sid = m.get("screen_id")
        m.update({"code": code, "title": f["title"], "platforms": f["platforms"], "image_only": f["image_only"],
                  "elements": el_counts.get(sid, 0) if sid else None, "locators": loc_counts.get(sid, 0) if sid else None,
                  "test_cases": case_counts.get(sid, 0) if sid else None,
                  "removed_in_design": any(e.get("removed_in_design") for e in f["error_messages"])})
        mapping[code] = m
        for src in f["sources"]:
            d = docs.setdefault(src["document"], {"document": src["document"], "file": src["file"], "frames": 0, "mapped": [],
                                                  "ambiguous": [], "missing": [], "no_element_data": [], "no_locators": 0})
            d["frames"] += 1
            entry = {"code": code, "title": f["title"], "screen_id": sid, "platforms": f["platforms"]}
            if m["status"] == "missing":
                d["missing"].append(entry | {"removed_in_design": m["removed_in_design"]})
            elif m["status"] == "ambiguous":
                d["ambiguous"].append(entry | {"candidates": m["candidates"], "reason": m.get("reason")})
            else:
                d["mapped"].append(entry)
                if not el_counts.get(sid):
                    d["no_element_data"].append(entry)
                elif not loc_counts.get(sid):
                    d["no_locators"] += 1
    referenced: dict[str, set[str]] = {}
    for r in _records(db, project_id):
        if not _loads(r.applicability_json, {}).get("current"):
            continue
        parsed = _loads(r.evidence_json, {}).get("parsed") or {}
        doc = _loads(r.applicability_json, {}).get("document")
        for c in parsed.get("referenced_codes") or []:
            if c not in frames and c not in by_code:
                referenced.setdefault(c, set()).add(doc)
    dfd_unmapped: list[dict[str, Any]] = []
    for d in db.scalars(select(DfdDocument).where(DfdDocument.project_id == project_id)).all():
        vid = d.approved_version_id or d.current_version_id
        if not vid:
            continue
        for mp in db.scalars(select(DfdScreenMapping).where(DfdScreenMapping.project_id == project_id, DfdScreenMapping.version_id == vid,
                                                           DfdScreenMapping.status == "unmapped")).all():
            if not mp.is_pseudo:
                dfd_unmapped.append({"dfd_screen_name": mp.dfd_screen_name, "dfd_version_id": vid,
                                     "in_reference_docs": frame_code(mp.dfd_screen_name or "") in frames})
    counts = {k: sum(1 for m in mapping.values() if m["status"] == k) for k in ("mapped", "ambiguous", "missing")}
    return {
        "project_id": project_id,
        "frames_total": len(mapping),
        "counts": counts,
        "mapped_without_element_data": sum(1 for m in mapping.values() if m["status"] == "mapped" and not m["elements"]),
        "mapped_without_locators": sum(1 for m in mapping.values() if m["status"] == "mapped" and not m["locators"]),
        "by_document": sorted(docs.values(), key=lambda d: d["document"]),
        "referenced_but_absent": [{"code": c, "documents": sorted(v)} for c, v in sorted(referenced.items())],
        "dfd_unmapped_screens": dfd_unmapped,
        "mapping": mapping,
        "screen_ids_considered": len(screen_ids),
    }


# ---------------------------------------------------------------- QA clarifications

def _upsert_qa(db: Session, project_id: int, key: str, **fields: Any) -> tuple[QAClarification, bool]:
    row = db.scalar(select(QAClarification).where(QAClarification.project_id == project_id, QAClarification.question_key == key))
    if row is not None:
        if row.status == "open":
            links = _loads(row.evidence_json, {}).get("figma_import_links")
            if links and "evidence_json" in fields:
                fields = {**fields, "evidence_json": _dumps({**_loads(fields["evidence_json"], {}), "figma_import_links": links})}
            for k in ("question", "reason", "evidence_json", "options_json", "impacted_json"):
                if k in fields:
                    setattr(row, k, fields[k])
        return row, False
    row = QAClarification(project_id=project_id, question_key=key, status="open",
                          history_json=_dumps([{"ts": _utcnow().isoformat(), "action": "created", "actor": "system:figma-reference",
                                                "detail": "Figma export reference comparison"}]), **fields)
    db.add(row)
    db.flush()
    return row, True


def ensure_reference_clarifications(db: Session, project_id: int, report: dict[str, Any]) -> dict[str, Any]:
    """One question per ambiguous frame mapping; one per document listing frames missing from the Figma JSON."""
    created: list[int] = []
    existing: list[int] = []
    for code, m in sorted(report["mapping"].items()):
        if m["status"] != "ambiguous":
            continue
        opts = [{"label": f"{c['name']} (screen {c['screen_id']}, node {c['figma_node_id']})", "value": str(c["screen_id"])} for c in m["candidates"]]
        opts.append({"label": "None of these — frame is not imported yet", "value": "none"})
        row, new = _upsert_qa(
            db, project_id, f"{QA_KEY_PREFIX}:ambiguous:{code}", module=m["title"][:256], category="screen_mapping",
            screen_id=None, requirement_ref=f"Figma export frame {m['title']}"[:256], priority="medium",
            question=(f"Which imported Figma screen is the Figma export frame '{m['title']}'? "
                      f"Candidates: {', '.join(o['label'] for o in opts[:-1])}."),
            reason=f"Frame mapping is never silent: {m.get('reason')}.",
            evidence_json=_dumps({"source": "Figma export reference", "frame": m}),
            options_json=_dumps(opts),
            impacted_json=_dumps({"nav_flow_ids": [], "case_ids": [], "script_ids": []}),
        )
        (created if new else existing).append(row.id)
    for d in report["by_document"]:
        missing = [x for x in d["missing"] if not x.get("removed_in_design")]
        nodata = d["no_element_data"]
        if not missing and not nodata:
            continue
        lines = [f"{x['title']}" for x in missing] + [f"{x['title']} (imported, but no child nodes/elements)" for x in nodata]
        row, new = _upsert_qa(
            db, project_id, f"{QA_KEY_PREFIX}:missing:{_safe(d['document'])}", module=d["document"][:256], category="missing_screen",
            requirement_ref=f"Figma export {d['file']}"[:256], priority="high",
            question=(f"Please provide the Figma JSON (frames with child nodes) for {len(lines)} frame(s) shown in "
                      f"'{d['file']}' that are missing from the imported Figma file: " + "; ".join(lines[:60])
                      + (" …" if len(lines) > 60 else "")),
            reason=("Expected content and flows are known from the Figma export, but screens/elements/locators can only come "
                    "from Figma JSON/REST — test cases for these frames stay blocked until the frames are imported."),
            evidence_json=_dumps({"source": "Figma export reference", "document": d["document"], "missing": missing, "no_element_data": nodata}),
            options_json=_dumps([{"label": "Will provide Figma JSON", "value": "provide"}, {"label": "Out of scope for this project", "value": "out_of_scope"}]),
            impacted_json=_dumps({"nav_flow_ids": [], "case_ids": [], "script_ids": []}),
        )
        (created if new else existing).append(row.id)
    db.commit()
    return {"created_ids": created, "existing_ids": existing}


def link_imported_frames(db: Session, project_id: int, report: dict[str, Any], *, source: dict[str, Any],
                         actor: str = "system:figma-reference") -> dict[str, Any]:
    """Link newly imported Figma frames to open ``figref:missing:*`` questions (run before the apply refresh).

    A question is approved (resolution source ``Figma``) only when every frame it lists is now imported with
    element data; otherwise the linked frames are recorded in its history and it stays open.
    """
    from app.services.qa_clarifications import _append_history, answer_clarification

    docs = {f"{QA_KEY_PREFIX}:missing:{_safe(d['document'])}": d for d in report["by_document"]}
    closed: list[int] = []
    partial: list[dict[str, Any]] = []
    untouched: list[int] = []
    for q in db.scalars(select(QAClarification).where(QAClarification.project_id == project_id, QAClarification.status == "open",
                                                      QAClarification.question_key.like(f"{QA_KEY_PREFIX}:missing:%"))).all():
        d = docs.get(q.question_key)
        if d is None:
            untouched.append(q.id)
            continue
        ev = _loads(q.evidence_json, {})
        listed = {x["code"] for x in (ev.get("missing") or []) + (ev.get("no_element_data") or [])}
        remaining = {x["code"] for x in d["missing"] if not x.get("removed_in_design")} | {x["code"] for x in d["no_element_data"]}
        m = report["mapping"]
        linked = [{"code": c, "title": m[c]["title"], "status": m[c]["status"], "screen_id": m[c].get("screen_id"),
                   "candidates": [x["screen_id"] for x in m[c].get("candidates") or []]}
                  for c in sorted(listed - remaining) if c in m]
        if not linked:
            untouched.append(q.id)
            continue
        evidence = {"source": source, "linked_frames": linked, "still_missing": sorted(remaining & listed)}
        if not remaining:
            answer_clarification(
                db, project_id, q.id,
                answer=(f"provide — {len(linked)} frame(s) imported from Figma file {source.get('file_key')} via "
                        f"{source.get('via')} ({source.get('fetched_at')}); "
                        f"{sum(1 for x in linked if x['status'] == 'ambiguous')} share a name with another frame and stay "
                        "open as screen-mapping questions."),
                answer_meta={"resolution_source": "Figma", "auto_resolved": True, "resolution_evidence": evidence},
                approve=True, actor=actor,
            )
            closed.append(q.id)
        else:
            _append_history(q, "frames_linked", actor,
                            f"{len(linked)} frame(s) imported from Figma ({source.get('via')}); "
                            f"{len(remaining & listed)} still missing or without element data")
            ev["figma_import_links"] = (ev.get("figma_import_links") or []) + [evidence]
            q.evidence_json = _dumps(ev)
            partial.append({"id": q.id, "linked": len(linked), "remaining": len(remaining & listed)})
    db.commit()
    return {"closed": closed, "partial": partial, "untouched": untouched}


# ---------------------------------------------------------------- test case enrichment

def _ref_block(frame: dict[str, Any]) -> str:
    src = frame["sources"][0]
    lines = [REF_BLOCK_START,
             f"Source of truth: Figma export '{src['document']}' v{src['version_no']} ({src['file']}), frame {frame['title']}."]
    texts = [t for t in frame["texts"] if len(t) <= 300][:40]
    if texts:
        lines.append("Expected visible text (exact copy from the Figma export):")
        lines += [f"- {t}" for t in texts]
    for e in frame["error_messages"]:
        lines.append(f"Expected {e['platform']} error: '{e['heading']}' — '{e['message']}'" + (f" [button: {e['button']}]" if e.get("button") else ""))
    for n in (frame.get("navigation") or [])[:12]:
        lines.append(f"Documented navigation: tapping '{n['trigger']}' leads to {n['to_code']}.")
    notes = [n for n in frame["notes"] if len(n) <= 600][:6]
    if notes:
        lines.append("Designer notes:")
        lines += [f"- {n}" for n in notes]
    lines.append("Locators are not taken from this export (Figma JSON/REST only).")
    lines.append(REF_BLOCK_END)
    return "\n".join(lines)


def _with_block(text: str | None, block: str) -> str:
    base = text or ""
    pat = re.compile(re.escape(REF_BLOCK_START) + r".*?" + re.escape(REF_BLOCK_END), re.S)
    if pat.search(base):
        return pat.sub(lambda _m: block, base)
    return (base.rstrip() + "\n\n" + block) if base.strip() else block


def enrich_test_cases(db: Session, project_id: int, report: dict[str, Any], *, actor: str = "system:figma-reference") -> dict[str, Any]:
    """Add the export's expected content to every case on an unambiguously mapped screen (IDs preserved)."""
    frames = reference_frames(db, project_id)
    by_screen = {m["screen_id"]: frames[c] for c, m in report["mapping"].items() if m["status"] == "mapped" and c in frames}
    updated: list[str] = []
    reapproval: list[str] = []
    for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id, TestCase.screen_id.in_(list(by_screen) or [-1]))).all():
        frame = by_screen[tc.screen_id]
        block = _ref_block(frame)
        base = tc.expected_result
        if (tc.case_id or "").startswith(f"{CASE_PREFIX}-") and (tc.approval_status or "").lower() != "approved":
            # Service-owned draft: the export content lives only in the refreshable block.
            base = "\n".join(f"{i}. {line}" for i, line in enumerate(_own_expected_lines(tc.scenario), 1))
        new_expected = _with_block(base, block)
        td = _loads(tc.test_data, {}) if (tc.test_data or "").strip().startswith("{") else {}
        ref = {"frame_code": frame["code"], "frame_title": frame["title"], "sources": frame["sources"],
               "expected_texts": frame["texts"][:60], "error_messages": frame["error_messages"],
               "documented_navigation": (frame.get("navigation") or [])[:20], "applied_at": _utcnow().isoformat()}
        old_ref = {k: v for k, v in (td.get("figma_export_reference") or {}).items() if k != "applied_at"}
        if new_expected == (tc.expected_result or "") and old_ref == {k: v for k, v in ref.items() if k != "applied_at"}:
            continue
        meta = dict(td.get("metadata") or {}) if isinstance(td.get("metadata"), dict) else {}
        if (tc.approval_status or "").lower() == "approved":
            log = list(meta.get("approval_change_log") or [])
            log.append({"ts": _utcnow().isoformat(), "fields": ["expected_result"], "previous_expected_result": tc.expected_result,
                        "previous_approved_by": tc.approved_by,
                        "previous_approved_at": tc.approved_at.isoformat() if tc.approved_at else None,
                        "source": "Approved Project Requirement (Figma export reference)", "approval_preserved": False,
                        "requires_reapproval": True, "actor": actor})
            meta["approval_change_log"] = log
            meta["requires_reapproval"] = True
            tc.approval_status = "draft"
            tc.approved_at = None
            reapproval.append(tc.case_id)
        td["metadata"] = meta
        td["figma_export_reference"] = ref
        tc.test_data = _dumps(td)
        tc.expected_result = new_expected
        updated.append(tc.case_id)
    db.commit()
    return {"updated_case_ids": updated, "requires_reapproval_case_ids": reapproval, "screens_with_reference": len(by_screen)}


def _own_expected_lines(screen_name: str | None) -> list[str]:
    return [f"Screen '{screen_name}' is displayed.",
            "Every text in the Figma export reference below is displayed with the exact copy (SoftAssertionCollector)."]


def _next_ref_seq(db: Session, project_id: int) -> int:
    nums = [int(m.group(1)) for cid in db.scalars(select(TestCase.case_id).where(TestCase.project_id == project_id)).all()
            if (m := re.match(rf"^{CASE_PREFIX}-(\d+)$", cid or ""))]
    return max(nums, default=0) + 1


def create_reference_cases(db: Session, project_id: int, report: dict[str, Any]) -> dict[str, Any]:
    """New DRAFT screen-content cases for mapped screens that have no test case yet (one per screen, idempotent)."""
    from app.services.test_generator import insert_candidates

    frames = reference_frames(db, project_id)
    existing_refs = {(_loads(tc.test_data, {}) or {}).get("metadata", {}).get("figma_reference_frame")
                     for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id.like(f"{CASE_PREFIX}-%"))).all()
                     if (tc.test_data or "").startswith("{")}
    seq = _next_ref_seq(db, project_id)
    cands: list[dict[str, Any]] = []
    for code, m in sorted(report["mapping"].items(), key=lambda kv: kv[0]):
        if m["status"] != "mapped" or m["test_cases"] or code in existing_refs or code not in frames:
            continue
        f = frames[code]
        if not f["texts"] and not f["error_messages"]:
            continue
        screen = db.get(Screen, m["screen_id"])
        no_elements = not m["elements"]
        blocked = ("no Figma element data — the imported frame has no child nodes, so locators cannot be derived "
                   "(never from the PDF export)") if no_elements else "no Figma test IDs"
        expected = _own_expected_lines(screen.name)
        cands.append({
            "case_id": f"{CASE_PREFIX}-{seq:04d}", "module": (screen.name or code).split("_")[0], "target_screen": screen.name,
            "title": f"Verify {screen.name} content matches the Figma export (all texts)",
            "preconditions": "Clean app state (NAV-PATH-001); app launched.",
            "navigation_steps": [], "execution_steps": [f"Verify every element of '{screen.name}' (SoftAssertionCollector) against the Figma export copy."],
            "expected_results": expected, "test_type": "Screen Verification", "priority": "Medium", "category": "ui",
            "automation_feasible": "No", "blocked_reason": blocked, "screen_code": screen.screen_code,
            "automation_readiness": f"blocked|{blocked}", "screen_id": screen.id,
            "source_trace": f"Figma export reference: {f['sources'][0]['file']} v{f['sources'][0]['version_no']} frame {f['title']}",
            "android": "ios" not in f["platforms"] or "android" in f["platforms"],
            "ios": "android" not in f["platforms"] or "ios" in f["platforms"],
            "metadata": {"figma_reference_frame": code, "source": "Approved Project Requirement (Figma export reference)"},
        })
        seq += 1
    res = insert_candidates(db, project_id, cands) if cands else {"inserted": 0, "inserted_case_ids": []}
    if res.get("inserted_case_ids"):
        enrich_test_cases(db, project_id, report)
    return res


def apply_reference_docs(db: Session, project_id: int, *, actor: str = "system:figma-reference", create_cases: bool = True) -> dict[str, Any]:
    """Report → QA clarifications → enrich existing cases → new draft cases → re-run NAV-PATH-001 / TC-SEQ-001 gates."""
    from app.services.navigation_completeness import apply_nav_path_rule
    from app.services.test_case_sequence import apply_sequence_rule

    report = build_reference_report(db, project_id)
    qa = ensure_reference_clarifications(db, project_id, report)
    enriched = enrich_test_cases(db, project_id, report, actor=actor)
    created = create_reference_cases(db, project_id, report) if create_cases else {"inserted": 0, "inserted_case_ids": []}
    touched = sorted(set(enriched["updated_case_ids"]) | set(created.get("inserted_case_ids") or []))
    nav = apply_nav_path_rule(db, project_id, case_ids=touched, create_clarifications=False, regenerate_scripts=False, actor=actor) if touched else None
    seq = apply_sequence_rule(db, project_id, create_clarifications=False, case_ids=touched, actor=actor) if touched else None
    from app.services.dashboard_cache import invalidate_dashboard_cache

    invalidate_dashboard_cache(project_id)
    return {
        "report": {k: v for k, v in report.items() if k != "mapping"},
        "qa_clarifications": qa,
        "enriched": enriched,
        "created": {k: created.get(k) for k in ("inserted", "inserted_case_ids")},
        "nav_path": {k: nav[k] for k in ("after", "blocked") if k in nav} if nav else None,
        "tc_seq": {k: seq[k] for k in ("after", "failing_by_gap") if k in seq} if seq else None,
    }
