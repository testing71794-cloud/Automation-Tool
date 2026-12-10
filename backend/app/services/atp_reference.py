"""ATP test-specification workbooks (.xlsx) — project-scoped, versioned, deterministic.

An ATP workbook is an Approved Project Requirement for expected behaviour (steps + expected results).
It is NEVER a locator source and its historical Actual / Pass / Fail / build columns are never imported
as results or as evidence of a device run. Files live under
``data/reference_docs/<project_slug>/atp_sheets/v<n>/`` with a ``manifest.json``; each version is an approved
``project_requirements`` knowledge record whose evidence holds the SHA-256 and the parsed cases.

* QA answers derived from the ATP are recorded ``answered`` (pending QA approval) with resolution source
  ``Approved Project Requirement`` and the ATP sheet / row / Test ID / quote — never approved here,
  never for locator questions, and only when the quoted text is really in the cited ATP case.
* ATP cases without a portal equivalent become DRAFT cases (``AUTO-ATP-*``) through
  ``test_generator.insert_candidates`` so NAV-PATH-001 and TC-SEQ-001 are applied; a case whose target
  screen is not stated unambiguously stays ``blocked_by_qa`` with a QA clarification.
"""
from __future__ import annotations

import collections
import hashlib
import io
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import KnowledgeRecord, Project, QAClarification, Screen, TestCase

KB_CATEGORY = "project_requirements"
RECORD_CATEGORY = "ATP Test Specification"
SEED_PREFIX = "atp"
KIND = "atp_test_specification"
QA_KEY_PREFIX = "atp"
CASE_PREFIX = "AUTO-ATP"
RESOLUTION_SOURCE = "Approved Project Requirement"
PARSER_VERSION = "atp-xlsx-1"
ATP_MAX_UPLOAD_MB = 50
XLSX_MAX_MEMBERS = 2000
XLSX_MAX_TOTAL_BYTES = 300 * 1024 * 1024
CONFIDENCES = ("high", "medium", "low")
LOCATOR_KEY_PREFIXES = ("locator:", "devloc:", "figref:", "dfd:mapping:")
SHEET_PRECEDENCE_DEFAULT = 9
HISTORICAL_NOTE = ("Historical ATP Actual / Pass / Fail / build values were NOT imported — they are not results "
                   "and not evidence of any device run.")

ID_HEADERS = ("test case id", "test id")
IGNORED_HEADER_HINTS = ("actual", "pass", "fail", "verified", "build", "status", "result", "tester", "date")
ID_ONLY_RE = re.compile(r"(?:[_\-]\s*\d{1,3}|\s0\d{1,2})\s*(?:\([a-z0-9 ]+\)\s*)*$", re.I)
DEFAULT_MAP = {"id": 0, "module": 1, "description": 2, "steps": 3, "type": 4, "expected": 5, "ignored": []}

KIND_TEST_TYPE = {"ui": "UI Verification", "navigation": "Navigation", "functional": "Functional", "positive": "Positive",
                  "negative": "Negative", "boundary": "Boundary", "error": "Error"}
_UI_RE = re.compile(r"\b(ui|user interface|layout|look and feel|appearance|design)\b", re.I)
_NAV_RE = re.compile(r"\b(navigat\w*|redirect\w*|back (button|arrow)|takes? (the )?user to|lands? on)\b", re.I)
_BOUNDARY_RE = re.compile(r"\b(boundary|maximum|minimum|max(imum)? (number|limit)|character limit|limit of|"
                          r"more than \d+|less than \d+|exceed\w*)\b", re.I)
_ERROR_RE = re.compile(r"\b(error|failure|fail(s|ed)?|unable|cannot|can't|not able)\b", re.I)
_LAUNCH_RE = re.compile(r"^(launch|open|start|relaunch)\b.*\b(app|application|sprocket)\b", re.I)
_GENERIC_RE = re.compile(r"^(navigate to|go to|goto|proceed to|move to|open (the )?\S.* screen\b)", re.I)
_LAUNCH_PATH_RE = re.compile(
    r"^(install\b|uninstall\b|clear (app )?data|fresh install|tap the (application|app) icon|"
    r"(wait|confirm|verify)\b.{0,40}\bsplash screen\b|(the )?splash screen (displays|is displayed)|"
    r"complete (the|all)( four)? (splash|onboarding)|swipe\b.{0,40}\bonboarding screens\b.{0,12}\buntil)", re.I)
_STEP_NUM_RE = re.compile(r"^\s*(?:step\s*)?\d{1,2}(?:\s*[.):\-]\s*|\s+(?=[A-Z\"“']))", re.I)


class AtpError(ValueError):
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


def _s(v: Any) -> str:
    if v is None:
        return ""
    return re.sub(r"[ \t\u00a0]+", " ", str(v)).strip()


def _norm(v: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _s(v).lower()).strip()


def _quote_norm(v: Any) -> str:
    t = _s(v).replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
    return re.sub(r"\s+", " ", t).strip().lower()


def max_upload_bytes() -> int:
    return min(int(settings.reference_docs_max_upload_mb), ATP_MAX_UPLOAD_MB) * 1024 * 1024


# ---------------------------------------------------------------- validation

def validate_xlsx(filename: str, data: bytes) -> None:
    """.xlsx only; extension + ZIP signature + OOXML structure; no macros, DOCTYPE/ENTITY, traversal or bombs."""
    if not data:
        raise AtpError("Empty file.")
    if len(data) > max_upload_bytes():
        raise AtpError(f"File exceeds the {max_upload_bytes() // (1024 * 1024)} MB ATP upload limit.")
    if Path(filename or "").suffix.lower() != ".xlsx":
        raise AtpError("Unsupported ATP file type. Allowed: .xlsx (Excel workbook without macros).")
    if data[:4] != b"PK\x03\x04":
        raise AtpError("File content does not match the .xlsx extension (signature check failed).")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise AtpError(f"Invalid .xlsx archive: {exc}") from exc
    infos = [i for i in zf.infolist() if not i.is_dir()]
    if len(infos) > XLSX_MAX_MEMBERS:
        raise AtpError(f".xlsx has more than {XLSX_MAX_MEMBERS} parts.")
    if sum(i.file_size for i in infos) > XLSX_MAX_TOTAL_BYTES:
        raise AtpError(".xlsx uncompressed size exceeds the limit.")
    names = set()
    for info in infos:
        name = info.filename.replace("\\", "/")
        p = PurePosixPath(name)
        if p.is_absolute() or ".." in p.parts or re.match(r"^[A-Za-z]:", name):
            raise AtpError(f"Unsafe path in .xlsx: {name}")
        if p.name.lower() == "vbaproject.bin" or p.suffix.lower() in (".bin", ".exe", ".dll") and "vba" in name.lower():
            raise AtpError("Macro-enabled workbooks are not accepted.")
        names.add(name)
        if p.suffix.lower() in (".xml", ".rels", ".vml"):
            head = zf.read(info).lower()
            if b"<!doctype" in head or b"<!entity" in head:
                raise AtpError(f"XML DOCTYPE/ENTITY declarations are not allowed ({name}).")
    if "[Content_Types].xml" not in names or "xl/workbook.xml" not in names:
        raise AtpError("Not an Excel workbook (missing [Content_Types].xml / xl/workbook.xml).")


# ---------------------------------------------------------------- parsing

def _header_map(cells: list[Any]) -> dict[str, Any] | None:
    low = [_norm(c) for c in cells]
    if not any(x in ID_HEADERS or x.startswith("module") for x in low):
        return None
    if not any("description" in x for x in low):
        return None
    m: dict[str, Any] = {"ignored": []}
    for i, x in enumerate(low):
        if not x:
            continue
        if x in ID_HEADERS:
            m["id"] = i
        elif x.startswith("module") and "module" not in m:
            m["module"] = i
        elif x == "description" and "description" not in m:
            m["description"] = i
        elif x == "steps" and "steps" not in m:
            m["steps"] = i
        elif x in ("pos neg", "positive negative", "type") and "type" not in m:
            m["type"] = i
        elif x.startswith("expected") and "expected" not in m:
            m["expected"] = i
        elif x.startswith("comment") and "comment" not in m:
            m["comment"] = i
        elif "asana" in x and "asana" not in m:
            m["asana"] = i
        elif any(h in x for h in IGNORED_HEADER_HINTS):
            m["ignored"].append(_s(cells[i])[:80])
    m.setdefault("id", 0)
    return m


def parse_workbook(data: bytes) -> list[dict[str, Any]]:
    """Per sheet: cases (Test ID, module, section, description, steps, type, expected, comment, rows).

    Header rows are detected per block; ID-only rows are section headings unless they look like a case ID
    (``Firmware Update 001``); rows without an ID but with a description are sub-cases (``<id> #n``); rows
    with only steps/expected continue the previous case. Columns matching Actual/Pass/Fail/build are listed
    under ``ignored_columns`` and never read.
    """
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    sheets: list[dict[str, Any]] = []
    try:
        for ws in wb.worksheets:
            cmap: dict[str, Any] | None = None
            section: str | None = None
            cases: list[dict[str, Any]] = []
            sections: collections.Counter[str] = collections.Counter()
            ignored: list[str] = []
            cur: dict[str, Any] | None = None
            sub_n: collections.Counter[str] = collections.Counter()
            for r, row in enumerate(ws.iter_rows(values_only=True), 1):
                cells = list(row)
                if not any(_s(c) for c in cells):
                    continue
                hm = _header_map(cells)
                if hm:
                    cmap = hm
                    ignored.extend(x for x in hm["ignored"] if x not in ignored)
                    cur = None
                    continue
                m = cmap or DEFAULT_MAP

                def get(k: str, _m: dict[str, Any] = m, _c: list[Any] = cells) -> str:
                    return _s(_c[_m[k]]) if k in _m and _m[k] < len(_c) else ""

                tid, desc, steps, exp, mod, typ = (get("id"), get("description"), get("steps"), get("expected"),
                                                   get("module"), get("type"))
                if tid and not (desc or steps or exp or mod) and not ID_ONLY_RE.search(tid):
                    section = tid
                    sections[section] += 0
                    cur = None
                    continue
                if tid or desc:
                    if tid:
                        case_id = tid
                        sub_n[tid] = 1
                        base = tid
                    else:
                        if cur is None:
                            continue
                        base = cur["base_id"]
                        sub_n[base] += 1
                        case_id = f"{base} #{sub_n[base]}"
                    cur = {"sheet": ws.title, "row": r, "rows": [r], "test_id": case_id, "base_id": base,
                           "atp_id_in_sheet": bool(tid), "section": section,
                           "module": mod or ((cur or {}).get("module") if not tid else ""),
                           "description": desc, "steps": steps, "type": typ, "expected": exp,
                           "comment": get("comment"), "asana": get("asana")}
                    cases.append(cur)
                    sections[section or ""] += 1
                    continue
                if cur is not None and (steps or exp):
                    cur["rows"].append(r)
                    if steps:
                        cur["steps"] = (cur["steps"] + "\n" + steps).strip()
                    if exp:
                        cur["expected"] = (cur["expected"] + "\n" + exp).strip()
            sheets.append({"sheet": ws.title, "cases": cases, "sections": dict(sections), "ignored_columns": ignored})
    finally:
        wb.close()
    return sheets


def case_key(c: dict[str, Any]) -> str:
    return f"{_norm(c['test_id'])}|{_norm(c['description'])[:160]}"


def dedupe_cases(sheets: list[dict[str, Any]], precedence: dict[str, int] | None = None) -> dict[str, Any]:
    """Unique ATP cases across sheets: same normalised Test ID + description (or one side empty) is one case.

    The sheet with the lowest precedence number is the primary copy; missing steps/expected are merged in.
    """
    prec = precedence or {}
    ordered = sorted(((prec.get(s["sheet"], SHEET_PRECEDENCE_DEFAULT), i, s) for i, s in enumerate(sheets)),
                     key=lambda t: (t[0], t[1]))
    unique: list[dict[str, Any]] = []
    by_id: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    duplicates: list[dict[str, Any]] = []
    for _p, _i, s in ordered:
        for c in s["cases"]:
            nid, nd = _norm(c["test_id"]), _norm(c["description"])
            match = next((u for u in by_id.get(nid, []) if not nd or not _norm(u["description"]) or _norm(u["description"]) == nd), None)
            if match is not None:
                for k in ("steps", "expected", "comment", "module", "type"):
                    if not match.get(k) and c.get(k):
                        match[k] = c[k]
                match["also_in"].append({"sheet": c["sheet"], "row": c["row"]})
                duplicates.append({"test_id": c["test_id"], "sheet": c["sheet"], "row": c["row"],
                                   "primary": {"sheet": match["sheet"], "row": match["row"]}})
                continue
            u = {**c, "also_in": []}
            u["key"] = f"{c['sheet']}!R{c['row']}"
            unique.append(u)
            by_id[nid].append(u)
    return {"cases": unique, "duplicates": duplicates}


def classify(c: dict[str, Any]) -> str:
    """ui / navigation / functional / positive / negative / boundary / error (TC-SEQ-001 within-screen order)."""
    desc = c.get("description") or ""
    typ = _norm(c.get("type"))
    if _UI_RE.search(desc):
        return "ui"
    if _NAV_RE.search(desc):
        return "navigation"
    if _BOUNDARY_RE.search(desc):
        return "boundary"
    if typ.startswith("neg"):
        return "error" if re.search(r"\berror\b", desc, re.I) else "negative"
    if _ERROR_RE.search(desc):
        return "error"
    if typ.startswith("pos"):
        return "positive"
    return "functional"


def platforms(c: dict[str, Any]) -> dict[str, bool]:
    t = f"{c.get('module') or ''} {c.get('description') or ''} {c.get('test_id') or ''}".lower()
    ios, android = bool(re.search(r"\bios\b", t)), bool(re.search(r"\bandroid\b", t))
    if ios and not android:
        return {"android": False, "ios": True}
    if android and not ios:
        return {"android": True, "ios": False}
    return {"android": True, "ios": True}


def build_inventory(sheets: list[dict[str, Any]], dedupe: dict[str, Any]) -> dict[str, Any]:
    return {
        "sheets": [{"sheet": s["sheet"], "cases": len(s["cases"]),
                    "sub_cases_without_id": sum(1 for c in s["cases"] if not c["atp_id_in_sheet"]),
                    "sections": s["sections"], "ignored_columns": s["ignored_columns"]} for s in sheets],
        "total_rows_as_cases": sum(len(s["cases"]) for s in sheets),
        "unique_cases": len(dedupe["cases"]),
        "cross_sheet_duplicates": len(dedupe["duplicates"]),
        "by_kind": dict(collections.Counter(classify(c) for c in dedupe["cases"])),
    }


# ---------------------------------------------------------------- storage + knowledge record

def _atp_dir(project: Project) -> Path:
    return settings.reference_docs_dir / project.slug / "atp_sheets"


def atp_records(db: Session, project_id: int) -> list[KnowledgeRecord]:
    return list(db.scalars(select(KnowledgeRecord).where(
        KnowledgeRecord.project_id == project_id, KnowledgeRecord.kb_category == KB_CATEGORY,
        KnowledgeRecord.category == RECORD_CATEGORY).order_by(KnowledgeRecord.id)).all())


def current_record(db: Session, project_id: int) -> KnowledgeRecord | None:
    rows = [r for r in atp_records(db, project_id) if _loads(r.applicability_json, {}).get("current")]
    return rows[-1] if rows else None


def serialize_record(r: KnowledgeRecord, *, with_cases: bool = False) -> dict[str, Any]:
    ev = _loads(r.evidence_json, {})
    out = {"id": r.id, "title": r.title, "version": r.version, "approval_status": r.approval_status,
           "current": bool(_loads(r.applicability_json, {}).get("current")), "summary": r.summary,
           **{k: ev.get(k) for k in ("filename", "sha256", "size_bytes", "fetched_at", "storage_path", "manifest_path",
                                     "inventory", "historical_pass_fail_imported", "uploaded_by")}}
    if with_cases:
        out["cases"] = ev.get("cases") or []
    return out


def store_atp_workbook(db: Session, project_id: int, filename: str, data: bytes, *, uploaded_by: str,
                       fetched_at: str | None = None, sheet_precedence: dict[str, int] | None = None,
                       source_path: str | None = None) -> dict[str, Any]:
    """Validate → parse → store ``atp_sheets/v<n>/`` + manifest → approved project-requirement KB record."""
    project = db.get(Project, project_id)
    if project is None:
        raise LookupError("Project not found")
    validate_xlsx(filename, data)
    sha = hashlib.sha256(data).hexdigest()
    for r in atp_records(db, project_id):
        if _loads(r.evidence_json, {}).get("sha256") == sha:
            return {"status": "unchanged", "record": serialize_record(r)}
    sheets = parse_workbook(data)
    dd = dedupe_cases(sheets, sheet_precedence)
    if not dd["cases"]:
        raise AtpError("No ATP test cases found (expected a header row with Test Case ID / Module and Description).")
    inventory = build_inventory(sheets, dd)
    version = len(atp_records(db, project_id)) + 1
    folder = _atp_dir(project) / f"v{version}"
    folder.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._ ()\-]+", "_", Path(filename).name)
    (folder / safe).write_bytes(data)
    fetched = fetched_at or _utcnow().isoformat()
    for c in dd["cases"]:
        c["kind"] = classify(c)
        c.update(platforms(c))
    manifest = {"kind": KIND, "project_id": project_id, "project_slug": project.slug, "version": version,
                "filename": Path(filename).name, "stored_as": safe, "sha256": sha, "size_bytes": len(data),
                "fetched_at": fetched, "source_path": source_path, "uploaded_by": uploaded_by,
                "parser_version": PARSER_VERSION, "sheet_precedence": sheet_precedence or {}, "inventory": inventory,
                "historical_pass_fail_imported": False, "note": HISTORICAL_NOTE}
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    (folder / "parsed_cases.json").write_text(json.dumps(dd, indent=1, ensure_ascii=False), encoding="utf-8")
    for r in atp_records(db, project_id):
        app_ = _loads(r.applicability_json, {})
        if app_.get("current"):
            r.applicability_json = _dumps({**app_, "current": False, "superseded_by_version": version})
    root = settings.reference_docs_dir.parent.parent
    rel = lambda p: p.relative_to(root).as_posix() if root in p.parents else str(p)  # noqa: E731
    lines = [f"ATP workbook '{Path(filename).name}' v{version} (SHA-256 {sha[:16]}…): {inventory['unique_cases']} unique cases "
             f"from {inventory['total_rows_as_cases']} sheet rows."]
    lines += [f"- {s['sheet']}: {s['cases']} case(s)" for s in inventory["sheets"]]
    lines.append(HISTORICAL_NOTE)
    lines.append("Locators are never taken from the ATP (Figma JSON/REST or the developer locator document only).")
    rec = KnowledgeRecord(
        project_id=project_id, scope="project", source=f"ATP workbook {Path(filename).name}"[:1024], version=str(version),
        category=RECORD_CATEGORY, title=f"ATP test specification — {Path(filename).name} v{version}"[:512],
        body="\n".join(lines), summary=lines[0][:2000], approval_status="approved", confidence=1.0,
        evidence_ref=rel(folder / safe)[:1024], seed_key=f"{SEED_PREFIX}:{project_id}:{sha[:16]}:v{version}",
        kb_category=KB_CATEGORY,
        evidence_json=_dumps({"kind": KIND, "filename": Path(filename).name, "sha256": sha, "size_bytes": len(data),
                              "fetched_at": fetched, "uploaded_by": uploaded_by, "storage_path": rel(folder / safe),
                              "manifest_path": rel(folder / "manifest.json"), "parsed_path": rel(folder / "parsed_cases.json"),
                              "parser_version": PARSER_VERSION, "inventory": inventory, "cases": dd["cases"],
                              "duplicates": dd["duplicates"], "historical_pass_fail_imported": False,
                              "resolution_source": RESOLUTION_SOURCE, "locator_policy": "not a locator source"}),
        applicability_json=_dumps({"kind": KIND, "project_id": project_id, "current": True, "version": version,
                                   "applies_to": "expected behaviour (steps + expected results) only"}),
        dependency_json=_dumps({"source": "ATP workbook", "sha256": sha}), revalidation_status="current",
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)
    return {"status": "stored", "record": serialize_record(rec)}


def atp_cases(db: Session, project_id: int) -> tuple[KnowledgeRecord | None, list[dict[str, Any]]]:
    rec = current_record(db, project_id)
    return rec, (_loads(rec.evidence_json, {}).get("cases") or []) if rec else []


def find_case(cases: Iterable[dict[str, Any]], test_id: str, *, sheet: str | None = None, row: int | None = None) -> dict[str, Any] | None:
    nid = _norm(test_id)
    hits = [c for c in cases if _norm(c["test_id"]) == nid and (sheet is None or c["sheet"] == sheet)
            and (row is None or row in c["rows"] or row == c["row"])]
    return hits[0] if len(hits) == 1 else None


def _case_text(c: dict[str, Any]) -> str:
    return _quote_norm(" ".join(str(c.get(k) or "") for k in ("description", "steps", "expected", "comment")))


def resolve_evidence(cases: list[dict[str, Any]], items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each item {test_id, quote[, sheet, row]} must name exactly one ATP case containing the quote verbatim."""
    out: list[dict[str, Any]] = []
    for it in items:
        c = find_case(cases, it["test_id"], sheet=it.get("sheet"), row=it.get("row"))
        if c is None:
            raise AtpError(f"ATP case {it['test_id']!r} not found (or not unique) in the stored workbook")
        q = _quote_norm(it["quote"])
        if not q or q not in _case_text(c):
            raise AtpError(f"Quote not found in ATP {c['test_id']} ({c['sheet']}!R{c['row']}): {it['quote']!r}")
        out.append({"test_id": c["test_id"], "sheet": c["sheet"], "row": c["row"], "rows": c["rows"],
                    "section": c.get("section"), "quote": it["quote"]})
    return out


# ---------------------------------------------------------------- QA answers + clarifications

def is_locator_question(q: QAClarification) -> bool:
    return (q.category or "").lower() in ("locator", "locators", "locator_mapping") or any(
        (q.question_key or "").startswith(p) for p in LOCATOR_KEY_PREFIXES)


def record_atp_answer(db: Session, project_id: int, *, question_key: str, answer: str, evidence: list[dict[str, Any]],
                      confidence: str, reasoning: str, answer_meta: dict[str, Any] | None = None,
                      actor: str = "system:atp-reference") -> dict[str, Any]:
    """Answer one open question from the ATP (status ``answered``, never approved)."""
    from app.services.qa_clarifications import _append_history, answer_clarification

    if confidence not in CONFIDENCES:
        raise AtpError(f"confidence must be one of {CONFIDENCES}")
    q = db.scalar(select(QAClarification).where(QAClarification.project_id == project_id,
                                                QAClarification.question_key == question_key))
    if q is None:
        raise LookupError(f"QA question {question_key} not found in project {project_id}")
    if is_locator_question(q):
        raise AtpError(f"QA-{q.id:04d} is a locator question — locators come from Figma or the developer document only")
    if q.status != "open":
        return {"status": "skipped", "id": q.id, "reason": f"question is {q.status}; ATP answers only fill open questions"}
    rec, cases = atp_cases(db, project_id)
    if rec is None:
        raise AtpError("No current ATP workbook is stored for this project")
    items = resolve_evidence(cases, evidence)
    rev = _loads(rec.evidence_json, {})
    atp_ev = {"document": rev.get("filename"), "sha256": rev.get("sha256"), "version": rec.version,
              "knowledge_record_id": rec.id, "items": items, "historical_pass_fail_used": False}
    if confidence == "low":
        meta = _loads(q.answer_meta_json, {})
        meta["atp_suggestion"] = {"suggested_answer": answer, "confidence": confidence, "reasoning": reasoning,
                                  "atp_evidence": atp_ev, "flag": "low confidence — QA must decide"}
        q.answer_meta_json = _dumps(meta)
        _append_history(q, "atp_suggested", actor, f"[low confidence] {answer[:200]}")
        db.commit()
        return {"status": "suggested", "id": q.id}
    meta = {**(answer_meta or {}), "resolution_source": RESOLUTION_SOURCE, "requirement_source": "ATP test specification",
            "resolution_evidence": {"atp": atp_ev, "reasoning": reasoning}, "atp_evidence": atp_ev,
            "confidence": confidence, "pending_qa_approval": True, "auto_resolved": False}
    answer_clarification(db, project_id, q.id, answer=answer, answer_meta=meta, approve=False, actor=actor)
    q = db.get(QAClarification, q.id)
    _append_history(q, "atp_answered", actor, f"{confidence} confidence from ATP "
                    + ", ".join(f"{i['test_id']} ({i['sheet']}!R{i['row']})" for i in items)[:300] + " — pending QA approval")
    db.commit()
    return {"status": "answered", "id": q.id, "question_key": q.question_key, "answer": answer, "confidence": confidence,
            "atp": [f"{i['test_id']} {i['sheet']}!R{i['row']}" for i in items]}


def upsert_clarification(db: Session, project_id: int, key: str, *, actor: str = "system:atp-reference",
                         **fields: Any) -> tuple[QAClarification, bool]:
    from app.services.qa_clarifications import _append_history

    row = db.scalar(select(QAClarification).where(QAClarification.project_id == project_id, QAClarification.question_key == key))
    if row is not None:
        if row.status == "open":
            changed = [k for k in ("question", "reason", "evidence_json", "options_json", "impacted_json")
                       if k in fields and getattr(row, k) != fields[k]]
            for k in changed:
                setattr(row, k, fields[k])
            if changed:
                _append_history(row, "updated", actor, "ATP reference refreshed: " + ", ".join(changed))
        return row, False
    row = QAClarification(project_id=project_id, question_key=key, status="open",
                          history_json=_dumps([{"ts": _utcnow().isoformat(), "action": "created", "actor": actor,
                                                "detail": "ATP test specification comparison"}]), **fields)
    db.add(row)
    db.flush()
    return row, True


def raise_conflict(db: Session, project_id: int, spec: dict[str, Any], *, actor: str = "system:atp-reference") -> dict[str, Any]:
    """ATP vs Figma / approved DFD disagreement → QA clarification citing both sources (never resolved here)."""
    rec, cases = atp_cases(db, project_id)
    if rec is None:
        raise AtpError("No current ATP workbook is stored for this project")
    items = resolve_evidence(cases, spec["atp_evidence"])
    rev = _loads(rec.evidence_json, {})
    screen = db.get(Screen, spec["screen_id"]) if spec.get("screen_id") else None
    if spec.get("screen_id") and (screen is None or screen.project_id != project_id):
        raise AtpError(f"Screen {spec['screen_id']} is not part of project {project_id}")
    ev = {"source": "ATP vs " + spec.get("other_source", "Figma"),
          "atp": {"document": rev.get("filename"), "sha256": rev.get("sha256"), "version": rec.version,
                  "knowledge_record_id": rec.id, "items": items},
          spec.get("other_source_key", "figma"): spec["other_evidence"]}
    opts = spec.get("options") or [{"label": "ATP is correct (current build)", "value": "atp"},
                                   {"label": "Figma is correct", "value": "figma"}]
    row, new = upsert_clarification(
        db, project_id, f"{QA_KEY_PREFIX}:conflict:{spec['id']}", actor=actor, module=(spec.get("module") or "")[:256] or None,
        category=spec.get("category") or "business_logic", screen_id=spec.get("screen_id"),
        requirement_ref=f"ATP {', '.join(i['test_id'] for i in items)}"[:256], priority=spec.get("priority") or "medium",
        question=spec["question"], reason=spec.get("reason") or "The ATP and the design disagree; QA must decide.",
        evidence_json=_dumps(ev), options_json=_dumps(opts),
        impacted_json=_dumps({"nav_flow_ids": [], "case_ids": spec.get("case_ids") or [], "script_ids": []}),
    )
    db.commit()
    return {"id": row.id, "key": row.question_key, "created": new}


# ---------------------------------------------------------------- missing cases

def _clean_steps(steps: str) -> list[str]:
    """ATP steps minus launch / clean-state / generic navigation lines (NAV-PATH-001 builds the path itself)."""
    out: list[str] = []
    for raw in re.split(r"\n+", steps or ""):
        ln = _STEP_NUM_RE.sub("", raw).strip(" -•\t")
        if not ln:
            continue
        if _LAUNCH_RE.match(ln) or _GENERIC_RE.match(ln) or _LAUNCH_PATH_RE.match(ln):
            continue
        out.append(ln)
    return out


_ANCHOR_RE = re.compile(r"\b(verify|wait|confirm|ensure|check)\b.*\b(screen|page|popup|pop up)\b", re.I)


def _screen_phrases(screen_name: str) -> list[str]:
    tail = re.sub(r"^[A-Za-z0-9]+_[0-9A-Z.]+_", "", screen_name or "")
    out = {_norm(tail), _norm(tail.split(" - ")[0]), _norm(re.sub(r"\(.*?\)", "", tail))}
    return [p for p in out if len(p) >= 6]


def split_at_target(steps: list[str], screen_name: str | None) -> tuple[list[str], list[str]]:
    """(preamble, own steps): own steps follow the first step that verifies/waits for the target screen by name.

    NAV-PATH-001 already reaches and verifies the target screen, so the ATP's own route to it is not replayed.
    Without such an anchor (or when it is the final step, i.e. a journey case) every step is kept.
    """
    phrases = _screen_phrases(screen_name or "")
    idx = next((i for i, ln in enumerate(steps) if _ANCHOR_RE.search(ln) and any(p in _norm(ln) for p in phrases)), -1)
    if idx < 0 or idx == len(steps) - 1:
        return [], steps
    return steps[: idx + 1], steps[idx + 1:]


def _expected_lines(expected: str) -> list[str]:
    return [ln for ln in (_STEP_NUM_RE.sub("", x).strip(" -•\t") for x in re.split(r"\n+", expected or "")) if ln]


def map_target_screen(c: dict[str, Any], rules: list[dict[str, Any]], screens_by_name: dict[str, list[int]],
                      active_ids: set[int] | None = None) -> dict[str, Any]:
    """First rule whose regex matches 'test_id | section | module | description' decides the target screen.

    A rule names one screen (``screen_id`` or an exact Figma ``screen`` name) → mapped; ``candidates`` →
    ambiguous (the candidates become QA options, never a silent pick); neither → unmapped.
    """
    text = " | ".join(str(c.get(k) or "") for k in ("test_id", "section", "module", "description"))
    active = active_ids or set()
    for i, r in enumerate(rules):
        if not re.search(r["pattern"], text, re.I):
            continue
        basis = {"rule": i, "pattern": r["pattern"], "basis": r.get("basis")}
        if r.get("candidates"):
            ids = [int(x) for x in r["candidates"] if int(x) in active]
            return {"status": "ambiguous", "candidates": ids, "reason": r.get("reason") or "ATP names a screen family, not one frame", **basis}
        if r.get("screen_id") is not None:
            sid = int(r["screen_id"])
            if sid in active:
                return {"status": "mapped", "screen_id": sid, **basis}
            return {"status": "missing", "candidates": [], "reason": f"screen {sid} is not an active screen", **basis}
        if r.get("screen"):
            ids = screens_by_name.get(r["screen"], [])
            if len(ids) == 1:
                return {"status": "mapped", "screen_id": ids[0], "screen": r["screen"], **basis}
            return {"status": "ambiguous" if ids else "missing", "screen": r["screen"], "candidates": ids,
                    "reason": "screen name is not unique" if ids else "screen name not found", **basis}
        return {"status": "unmapped", "reason": r.get("reason") or "ATP does not identify one Figma screen", **basis}
    return {"status": "unmapped", "rule": None, "reason": "no ATP→screen rule matched"}


def existing_equivalent(db: Session, project_id: int, c: dict[str, Any], mapping: dict[str, Any]) -> str | None:
    """A portal case already covers this ATP case: per-screen UI / navigation cases are equivalent by screen + kind."""
    if mapping.get("status") != "mapped":
        return None
    kinds = {"ui": ("UI Verification", "Screen Verification"), "navigation": ("Navigation",)}.get(c["kind"])
    if not kinds:
        return None
    row = db.scalar(select(TestCase.case_id).where(
        TestCase.project_id == project_id, TestCase.screen_id == mapping["screen_id"], TestCase.test_type.in_(kinds),
        ~TestCase.case_id.like(f"{CASE_PREFIX}-%")).order_by(TestCase.case_id).limit(1))
    return row


def _existing_atp_keys(db: Session, project_id: int) -> dict[str, str]:
    out: dict[str, str] = {}
    for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id.like(f"{CASE_PREFIX}-%"))).all():
        meta = (_loads(tc.test_data, {}) or {}).get("metadata") or {}
        if meta.get("atp_key"):
            out[meta["atp_key"]] = tc.case_id
    return out


def _next_seq(db: Session, project_id: int) -> int:
    nums = [int(m.group(1)) for cid in db.scalars(select(TestCase.case_id).where(TestCase.project_id == project_id)).all()
            if (m := re.match(rf"^{CASE_PREFIX}-(\d+)$", cid or ""))]
    return max(nums, default=0) + 1


def plan_cases(db: Session, project_id: int, rules: list[dict[str, Any]], *, exclude_sections: Iterable[str] = ()) -> dict[str, Any]:
    """Compare every ATP case to the portal: existing equivalent / already imported / new draft candidate."""
    rec, cases = atp_cases(db, project_id)
    if rec is None:
        raise AtpError("No current ATP workbook is stored for this project")
    active = list(db.scalars(select(Screen).where(Screen.project_id == project_id, Screen.removed_at.is_(None))).all())
    by_name: dict[str, list[int]] = collections.defaultdict(list)
    for s in active:
        by_name[s.name].append(s.id)
    active_ids = {s.id for s in active}
    excl = {_norm(x) for x in exclude_sections}
    imported = _existing_atp_keys(db, project_id)
    plan: list[dict[str, Any]] = []
    for c in cases:
        m = map_target_screen(c, rules, by_name, active_ids)
        entry = {"atp_key": c["key"], "test_id": c["test_id"], "section": c.get("section"), "kind": c["kind"],
                 "description": c["description"], "mapping": m}
        if _norm(c.get("section")) in excl:
            entry["decision"] = "excluded_section"
        elif c["key"] in imported:
            entry.update(decision="already_imported", case_id=imported[c["key"]])
        elif not (c.get("description") or c.get("steps") or c.get("expected")):
            entry["decision"] = "empty"
        elif (eq := existing_equivalent(db, project_id, c, m)):
            entry.update(decision="existing_equivalent", case_id=eq)
        else:
            entry["decision"] = "new"
        plan.append(entry)
    return {"record_id": rec.id, "plan": plan, "counts": dict(collections.Counter(p["decision"] for p in plan))}


def _candidate(c: dict[str, Any], m: dict[str, Any], rec: KnowledgeRecord, case_id: str, screen: Screen | None,
               blocked_qa: dict[str, Any] | None) -> dict[str, Any]:
    rev = _loads(rec.evidence_json, {})
    kind = c["kind"]
    target = screen.name if screen else None
    preamble, exe = split_at_target(_clean_steps(c.get("steps") or ""), target)
    exp = _expected_lines(c.get("expected") or "")
    if not exe:
        exe = [f"Perform the ATP scenario: {c['description'] or c['test_id']}"]
    if not exp:
        exp = [f"ATP {c['test_id']} expected behaviour is met (see ATP steps)."]
    if kind in ("negative", "error") and target:
        exp.append(f"Unless the ATP states another destination, the app stays on '{target}' and shows the expected error "
                   "message; no unintended navigation (Approved Knowledge Base Rule: error-navigation-same-screen).")
    if screen is None:
        why = (f"target screen not identified unambiguously from the ATP ({m.get('reason') or m.get('status')}); "
               f"QA {blocked_qa['label'] if blocked_qa else 'clarification'} must name the Figma screen")
    else:
        why = "ATP draft — pending QA approval; locators only from Figma / developer document"
    desc = c.get("description") or c.get("module") or c["test_id"]
    return {
        "case_id": case_id,
        "module": (c.get("module") or c.get("section") or "ATP")[:256],
        "target_screen": target,
        "title": f"[ATP: {c['test_id']}] {desc}"[:1000],
        "preconditions": "Clean app state (NAV-PATH-001); app launched." + (
            f"\nATP precondition context: section '{c['section']}'." if c.get("section") else ""),
        "navigation_steps": [],
        "execution_steps": exe,
        "expected_results": exp,
        "test_type": KIND_TEST_TYPE[kind],
        "priority": "High" if kind in ("negative", "error") else "Medium",
        "category": kind,
        "automation_feasible": "No",
        "blocked_reason": why,
        "screen_code": screen.screen_code if screen else None,
        "automation_readiness": ("blocked_by_qa|target screen" if screen is None else "blocked|ATP draft pending QA approval")[:128],
        "screen_id": screen.id if screen else None,
        "source_trace": f"ATP: {c['test_id']} | {c['sheet']}!R{c['row']} | {rev.get('filename')} v{rec.version} sha256 {str(rev.get('sha256'))[:16]}",
        "android": c.get("android", True),
        "ios": c.get("ios", True),
        "metadata": {
            "source": f"{RESOLUTION_SOURCE} (ATP test specification)", "atp_source_id": f"ATP: {c['test_id']}",
            "atp_key": c["key"], "atp_sheet": c["sheet"], "atp_row": c["row"], "atp_rows": c["rows"],
            "atp_also_in": c.get("also_in") or [], "atp_section": c.get("section"), "atp_module": c.get("module"),
            "atp_type": c.get("type"), "atp_description": c.get("description"), "atp_steps": c.get("steps"),
            "atp_expected": c.get("expected"), "atp_comment": c.get("comment"), "atp_record_id": rec.id,
            "atp_steps_before_target": preamble,
            "atp_sha256": rev.get("sha256"), "atp_version": rec.version, "category": kind,
            "target_screen_mapping": m, "atp_target_screen_question": blocked_qa,
            "historical_pass_fail_imported": False, "locator_source": "Figma / developer document only (none from ATP)",
            "same_screen_on_error": kind in ("negative", "error") and screen is not None,
        },
    }


def create_missing_cases(db: Session, project_id: int, rules: list[dict[str, Any]], *, exclude_sections: Iterable[str] = (),
                         actor: str = "system:atp-reference") -> dict[str, Any]:
    """Draft ``AUTO-ATP-*`` cases for ATP cases with no portal equivalent (idempotent by ATP sheet/row key)."""
    from app.services.test_generator import insert_candidates

    planned = plan_cases(db, project_id, rules, exclude_sections=exclude_sections)
    rec, cases = atp_cases(db, project_id)
    by_key = {c["key"]: c for c in cases}
    new = [p for p in planned["plan"] if p["decision"] == "new"]
    seq = _next_seq(db, project_id)
    groups: dict[str, list[tuple[dict[str, Any], str]]] = collections.defaultdict(list)
    assigned: list[tuple[dict[str, Any], str]] = []
    for p in new:
        cid = f"{CASE_PREFIX}-{seq:04d}"
        seq += 1
        assigned.append((p, cid))
        if p["mapping"]["status"] != "mapped":
            groups[p.get("section") or by_key[p["atp_key"]].get("module") or "ATP"].append((p, cid))
    qa_by_section: dict[str, dict[str, Any]] = {}
    for section, items in sorted(groups.items()):
        cand_ids = sorted({sid for p, _ in items for sid in p["mapping"].get("candidates") or []})
        opts = [{"label": f"{s.name} (screen {s.id})", "value": str(s.id), "screen_id": s.id}
                for s in (db.get(Screen, i) for i in cand_ids) if s is not None]
        opts.append({"label": "Not a single screen — split the case / out of scope", "value": "split_or_out_of_scope"})
        listing = "; ".join(f"{cid} = ATP {p['test_id']}" for p, cid in items[:80]) + (" …" if len(items) > 80 else "")
        row, _new = upsert_clarification(
            db, project_id, f"{QA_KEY_PREFIX}:target-screen:{_norm(section).replace(' ', '-')[:80]}", actor=actor,
            module=section[:256], category="test_case", screen_id=None, requirement_ref=f"ATP section {section}"[:256],
            priority="medium",
            question=(f"Which Figma screen is the target screen of each of these {len(items)} ATP draft case(s) in section "
                      f"'{section}'? The ATP describes the behaviour but does not name one Figma screen: {listing}"),
            reason=("NAV-PATH-001 / TC-SEQ-001 need a confirmed target screen; it is never assumed. The cases stay "
                    "blocked_by_qa until QA names the screen (or splits / descopes the case)."),
            evidence_json=_dumps({"source": "ATP test specification", "atp_record_id": rec.id, "section": section,
                                  "cases": [{"case_id": cid, "atp_test_id": p["test_id"], "atp_key": p["atp_key"],
                                             "mapping": p["mapping"]} for p, cid in items]}),
            options_json=_dumps(opts),
            impacted_json=_dumps({"nav_flow_ids": [], "case_ids": [cid for _, cid in items], "script_ids": []}),
        )
        qa_by_section[section] = {"id": row.id, "label": f"QA-{row.id:04d}", "key": row.question_key}
    db.commit()
    cands = []
    for p, cid in assigned:
        c = by_key[p["atp_key"]]
        screen = db.get(Screen, p["mapping"]["screen_id"]) if p["mapping"]["status"] == "mapped" else None
        qa = None if screen else qa_by_section.get(p.get("section") or c.get("module") or "ATP")
        cands.append(_candidate(c, p["mapping"], rec, cid, screen, qa))
    res = insert_candidates(db, project_id, cands) if cands else {"inserted": 0, "inserted_case_ids": []}
    from app.services.dashboard_cache import invalidate_dashboard_cache

    invalidate_dashboard_cache(project_id)
    return {"plan_counts": planned["counts"], "plan": planned["plan"], "inserted": res.get("inserted", 0),
            "inserted_case_ids": res.get("inserted_case_ids") or [],
            "new_case_map": {cid: p["test_id"] for p, cid in assigned},
            "target_screen_questions": qa_by_section,
            "nav_path": {k: (res.get("nav_path") or {}).get(k) for k in ("after",)} if res.get("nav_path") else None}
