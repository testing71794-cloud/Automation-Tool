"""Developer-provided locator documents (e.g. Flutter automation identifier maps) — project-scoped, versioned.

Locator source priority (all QA-traceable): Figma test IDs > developer-provided > device-captured.
"Figma defines. Appium verifies. QA clarifies discrepancies." A developer document never invents a Figma
screen or element: identifiers are attached to an imported Figma screen (and to a Figma element when one is
identifiable); ambiguous attachments become QA clarifications, doc screens absent from Figma are reported.

Values are preserved exactly as written in the document. Shorthand rows (``a_btn_back`` / ``_close``) are
expanded only when the suffix is a single token replacing the final token; any other shorthand is listed for
developer confirmation and never stored as a locator. Index/wildcard templates (``gallery_photo_item_{n}``,
``settings_dialog_delete_account_*``) are documented but not stored as locators.

Flutter exposure: ``Semantics.identifier`` -> Android ``resource-id`` (Appium UiAutomator2 ``ID``) and iOS
``accessibilityIdentifier`` (Appium XCUITest ``ACCESSIBILITY_ID``); ``ValueKey`` is Flutter-driver only.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Element, FigmaVersion, KnowledgeRecord, Locator, Project, QAClarification, Screen, TestCase

SOURCE = "developer_provided"
LABEL = "Provided by developer"
PROV = "developer_provided"
STATUS = "developer_provided"
PROV_SUPERSEDED_BY_FIGMA = "superseded_by_figma"
PROV_SUPERSEDED_BY_DEVELOPER = "superseded_by_developer"
PROV_NOT_IN_APP = "not_in_app"
RESOLUTION_SOURCE = "Developer Locator Document"
KB_CATEGORY = "project_requirements"
RECORD_CATEGORY = "Developer Locator Document"
SEED_PREFIX = "dev-locdoc"
KIND = "developer_locator_document"
QA_PREFIX = "devloc"
PLATFORMS = ("android", "ios")
PLATFORM_STRATEGY = {"android": "ID", "ios": "ACCESSIBILITY_ID"}
FLUTTER_EXPOSURE = {
    "android": "Flutter Semantics.identifier -> resource-id (Appium UiAutomator2 By.ID)",
    "ios": "Flutter Semantics.identifier -> accessibilityIdentifier (Appium XCUITest ACCESSIBILITY_ID)",
}
ALLOWED_EXTENSIONS = {".md", ".markdown", ".txt"}
MAX_DOC_BYTES = 2 * 1024 * 1024
DEV_STEP_MARKER = "[DEV-LOC]"
LOCATOR_PRIORITY_RULE_KEY = "kb:permanent-rule:locator-source-priority"
LOCATOR_PRIORITY_RULE_ID = "LOC-PRIORITY-001"
ACTIONABLE_TYPES = frozenset({"button", "input", "textfield", "text_field", "checkbox", "dropdown", "toggle", "switch",
                              "tab", "radio", "slider"})
NAV_TAB_NAMES = frozenset({"more", "create", "printer"})
INTERACTIVE_NAME_HINTS = ("button", "overflow", "option", "dropdown", "toggle", "checkbox", "queue item", "ai tool",
                          "shutter", "menu", "selector", "switch", "slider", "carousel", "tile", "link", "primary",
                          "secondary", "pause", "resume", "card", "mode", "scroll")

_ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9{}*]+)+$")
_TICK_RE = re.compile(r"`([^`]+)`")
_DOMAIN_PREFIXES = ("auth_", "shell_", "settings_", "gallery_", "print_", "printer_", "creative_", "ai_", "common_")


class DeveloperDocError(ValueError):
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


# ---------------------------------------------------------------------------------------------- parsing


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def expand_shorthand(base: str, suffix: str) -> tuple[list[str], str]:
    """(candidates, kind). Single-token suffix replaces the final token; anything else needs confirmation."""
    stoks = [t for t in suffix.strip("_").split("_") if t]
    btoks = base.split("_")
    if len(stoks) == 1 and len(btoks) > 1:
        return ["_".join(btoks[:-1] + stoks)], "expanded"
    cands = {
        "_".join(btoks[:-1] + stoks),
        "_".join(btoks[: max(1, len(btoks) - len(stoks))] + stoks),
        base + "_" + "_".join(stoks),
    }
    return sorted(cands), "needs_developer_confirmation"


def _platforms_for(element: str, action: str) -> list[str]:
    txt = f"{element} {action}".lower()
    if "(ios)" in txt or "ios permission" in txt:
        return ["ios"]
    if "(android)" in txt:
        return ["android"]
    return list(PLATFORMS)


def _is_screen_row(identifier: str, element: str) -> bool:
    el = element.strip().lower()
    return el.startswith("screen") or el == "screens" or identifier.endswith("_screen") or identifier.endswith("_page")


def parse_identifier_doc(text: str) -> dict[str, Any]:
    """Deterministic parse of a markdown identifier map (tables with an ``ID`` column + route table)."""
    lines = text.splitlines()
    section = ""
    header: list[str] | None = None
    identifiers: list[dict[str, Any]] = []
    unconfirmed: list[dict[str, Any]] = []
    templates: list[dict[str, Any]] = []
    routes: list[dict[str, Any]] = []
    flows: list[dict[str, Any]] = []
    seen: set[str] = set()
    examples: list[dict[str, Any]] = []
    in_code = False

    def _add(entry: dict[str, Any]) -> None:
        if entry["id"] in seen:
            return
        seen.add(entry["id"])
        identifiers.append(entry)

    for no, raw in enumerate(lines, start=1):
        line = raw.rstrip()
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        if line.startswith("#"):
            section = line.lstrip("#").strip()
            header = None
            continue
        if not line.strip().startswith("|"):
            header = None
            if not in_code:
                for tok in _TICK_RE.findall(line):
                    if _ID_RE.match(tok) and tok.startswith(_DOMAIN_PREFIXES) and "{" not in tok and "*" not in tok:
                        examples.append({"id": tok, "kind": "exact_example", "section": section, "line": no,
                                         "raw": tok, "module": None, "element": None, "action": None,
                                         "platforms": list(PLATFORMS),
                                         "is_screen": tok.endswith("_screen") or tok.endswith("_page")})
            continue
        cells = _cells(line)
        if header is None:
            header = [c.strip("`").lower() for c in cells]
            continue
        if all(set(c) <= {"-", ":", " "} for c in cells):
            continue
        h0 = header[0]
        if h0.startswith("`apppages` route") or h0.startswith("apppages route") or "route" in h0:
            ids = _TICK_RE.findall(cells[1]) if len(cells) > 1 else []
            route = (_TICK_RE.findall(cells[0]) or [cells[0]])[0]
            routes.append({"route": route, "screen_ids": ids, "line": no, "raw": cells[1] if len(cells) > 1 else ""})
            continue
        if h0.startswith("start id"):
            flows.append({"start": _TICK_RE.findall(cells[0]), "next": cells[1] if len(cells) > 1 else "",
                          "print_path": cells[2] if len(cells) > 2 else "", "line": no})
            continue
        if h0 != "id":
            continue
        toks = _TICK_RE.findall(cells[0])
        if not toks:
            continue
        has_module = len(header) >= 4
        module = cells[1] if has_module and len(cells) > 1 else None
        element = cells[2] if has_module and len(cells) > 2 else (cells[1] if len(cells) > 1 else "")
        action = cells[3] if has_module and len(cells) > 3 else (cells[2] if len(cells) > 2 else "")
        platforms = _platforms_for(element, action)
        base = toks[0]
        for i, tok in enumerate(toks):
            common = {"section": section, "line": no, "raw": cells[0], "module": module, "element": element,
                      "action": action, "platforms": platforms}
            if tok.startswith("_"):
                cands, kind = expand_shorthand(base, tok)
                if kind == "expanded":
                    _add({"id": cands[0], "kind": "expanded", "expanded_from": f"{base} / {tok}",
                          "is_screen": _is_screen_row(cands[0], element), **common})
                else:
                    unconfirmed.append({"shorthand": f"{base} / {tok}", "candidates": cands, **common})
                continue
            if "{" in tok or "*" in tok:
                templates.append({"template": tok, "kind": "dynamic" if "{" in tok else "wildcard", **common})
                continue
            if i == 0 or not tok.startswith("_"):
                base = tok
            _add({"id": tok, "kind": "exact", "is_screen": _is_screen_row(tok, element) and (i == 0 or tok.endswith("_screen")),
                  **common})

    for ex in examples:
        _add(ex)
    screens = [i for i in identifiers if i.get("is_screen")]
    label_to_screen: dict[str, str] = {}
    for s in screens:
        if s.get("module") and s["module"] not in label_to_screen:
            label_to_screen[s["module"]] = s["id"]
    by_platform = {p: sum(1 for i in identifiers if p in i["platforms"]) for p in PLATFORMS}
    return {
        "identifiers": identifiers,
        "screen_identifiers": [s["id"] for s in screens],
        "module_label_to_screen": label_to_screen,
        "unconfirmed_shorthand": unconfirmed,
        "templates": templates,
        "routes": routes,
        "flows": flows,
        "counts": {
            "identifiers": len(identifiers),
            "exact": sum(1 for i in identifiers if i["kind"] == "exact"),
            "expanded": sum(1 for i in identifiers if i["kind"] == "expanded"),
            "exact_example": sum(1 for i in identifiers if i["kind"] == "exact_example"),
            "screens": len(screens),
            "unconfirmed_shorthand": len(unconfirmed),
            "templates": len(templates),
            "by_platform": by_platform,
        },
        "flutter_exposure": FLUTTER_EXPOSURE,
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }


# ---------------------------------------------------------------------------------------------- storage


def _records(db: Session, project_id: int) -> list[KnowledgeRecord]:
    return list(db.scalars(
        select(KnowledgeRecord).where(KnowledgeRecord.project_id == project_id,
                                      KnowledgeRecord.seed_key.like(f"{SEED_PREFIX}:{project_id}:%"))
        .order_by(KnowledgeRecord.id)
    ).all())


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name or "doc").strip("._")[:120] or "doc"


def validate_doc_bytes(filename: str, data: bytes) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise DeveloperDocError(f"Unsupported developer locator document type '{ext}' (allowed: .md, .markdown, .txt)")
    if len(data) > MAX_DOC_BYTES:
        raise DeveloperDocError("Developer locator document exceeds the 2 MB limit")
    if b"\x00" in data:
        raise DeveloperDocError("Developer locator document must be text")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise DeveloperDocError("Developer locator document must be UTF-8 text") from exc


def current_record(db: Session, project_id: int) -> KnowledgeRecord | None:
    cur = [r for r in _records(db, project_id) if _loads(r.applicability_json, {}).get("current")]
    return cur[-1] if cur else None


def store_developer_doc(db: Session, project: Project, *, filename: str, data: bytes,
                        actor: str | None = None) -> dict[str, Any]:
    """Validate, hash, dedupe, version and register a developer locator document (flushes; caller commits)."""
    text = validate_doc_bytes(filename, data)
    sha = hashlib.sha256(data).hexdigest()
    records = _records(db, project.id)
    for r in records:
        if _loads(r.evidence_json, {}).get("sha256") == sha:
            return {"record": r, "status": "unchanged", "parsed": _loads(r.evidence_json, {}).get("parsed")}
    parsed = parse_identifier_doc(text)
    document = re.sub(r"\s*\(?\d+\)?\s*$", "", Path(filename).stem).strip() or "developer_locators"
    versions = [r for r in records if _loads(r.applicability_json, {}).get("document") == document]
    version_no = max((int(r.version or 0) for r in versions), default=0) + 1
    folder = settings.reference_docs_dir / project.slug / "developer_locators" / _safe(document) / f"v{version_no}"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / _safe(Path(filename).name)
    dest.write_bytes(data)
    for r in versions:
        app = _loads(r.applicability_json, {})
        if app.get("current"):
            app["current"] = False
            r.applicability_json = _dumps(app)
            r.revalidation_status = "superseded"
    c = parsed["counts"]
    rec = KnowledgeRecord(
        project_id=project.id, scope="project", source=f"developer_doc:{Path(filename).name}"[:1024],
        version=str(version_no), category=RECORD_CATEGORY,
        title=f"Developer locator document: {document} (v{version_no})"[:512],
        body=(f"Developer-provided automation identifiers ({LABEL}). {c['identifiers']} identifiers "
              f"({c['by_platform']['android']} Android / {c['by_platform']['ios']} iOS), {c['screens']} screen IDs, "
              f"{c['unconfirmed_shorthand']} shorthand rows need developer confirmation, {c['templates']} templates. "
              f"Exposure: {FLUTTER_EXPOSURE['android']}; {FLUTTER_EXPOSURE['ios']}. Priority: Figma test IDs > "
              "developer-provided > device-captured."),
        summary=f"{c['identifiers']} identifiers, {c['screens']} screens",
        approval_status="approved", confidence=1.0, evidence_ref=str(dest)[:1024],
        seed_key=f"{SEED_PREFIX}:{project.id}:{_safe(document)}:v{version_no}"[:512], kb_category=KB_CATEGORY,
        evidence_json=_dumps({
            "kind": KIND, "filename": Path(filename).name, "size_bytes": len(data), "sha256": sha,
            "storage_path": str(dest), "uploaded_by": actor, "uploaded_at": _utcnow().isoformat(),
            "parsed": parsed, "label": LABEL,
            "locator_policy": "Figma test IDs > developer-provided > device-captured; values preserved exactly.",
        }),
        applicability_json=_dumps({"kind": KIND, "document": document, "current": True, "project_id": project.id}),
        dependency_json=_dumps({"previous_version_ids": [r.id for r in versions],
                                "rules": [{"rule_id": LOCATOR_PRIORITY_RULE_ID, "kb_key": LOCATOR_PRIORITY_RULE_KEY}]}),
        revalidation_status="current",
    )
    db.add(rec)
    db.flush()
    return {"record": rec, "status": "stored", "parsed": parsed}


def doc_ref(rec: KnowledgeRecord) -> dict[str, Any]:
    ev = _loads(rec.evidence_json, {})
    return {"record_id": rec.id, "document": _loads(rec.applicability_json, {}).get("document"),
            "version": int(rec.version or 1), "filename": ev.get("filename"), "sha256": ev.get("sha256")}


def ensure_locator_priority_kb_rule(db: Session) -> KnowledgeRecord:
    """Global rule: Figma test IDs > developer-provided > device-captured (flushes)."""
    body = (
        "Locator source priority for every project: (1) Figma test IDs / accessibility IDs with node provenance; "
        "(2) developer-provided identifiers from a versioned developer locator document (label 'Provided by "
        "developer', doc name + SHA-256 + line reference, iOS and Android stored separately, values preserved "
        "exactly, no invented XPath); (3) QA-approved device-captured locators. A higher source supersedes a lower "
        "one for the same Figma element (rows kept, marked superseded). Developer identifiers attach only to "
        "imported Figma screens/elements; ambiguous attachments become QA clarifications; doc screens absent from "
        "Figma are reported, never invented. All sources stay QA-traceable."
    )
    row = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == LOCATOR_PRIORITY_RULE_KEY))
    fields = {
        "project_id": None, "scope": "global", "source": "docs/PROJECT_RULES.md", "version": "1",
        "category": "locators:permanent-rules", "title": f"{LOCATOR_PRIORITY_RULE_ID}: locator source priority",
        "body": body, "summary": body[:240], "approval_status": "verified", "confidence": 1.0,
        "evidence_ref": "AGENTS.md#strict-figma-based-locator-source-of-truth",
        "applicability_json": _dumps({"projects": "all", "rule_id": LOCATOR_PRIORITY_RULE_ID}),
        "dependency_json": _dumps({"priority": ["figma_extract", SOURCE, "device_captured"]}),
    }
    if row is None:
        row = KnowledgeRecord(seed_key=LOCATOR_PRIORITY_RULE_KEY, **fields)
        db.add(row)
    else:
        for k, v in fields.items():
            if getattr(row, k) != v:
                setattr(row, k, v)
    db.flush()
    return row


# ---------------------------------------------------------------------------------------------- mapping


def _code_base(code: str) -> str:
    return (code or "").split("__", 1)[0]


def _screens_by_code(db: Session, project_id: int) -> dict[str, list[Screen]]:
    """Index by exact ``screen_code`` and by ``<base>*`` (all duplicate-named frames sharing the code)."""
    out: dict[str, list[Screen]] = {}
    for s in db.scalars(select(Screen).where(Screen.project_id == project_id).order_by(Screen.id)).all():
        out.setdefault(s.screen_code, []).append(s)
        out.setdefault(_code_base(s.screen_code) + "*", []).append(s)
    return out


def _resolve_codes(codes: list[str], by_code: dict[str, list[Screen]]) -> tuple[list[Screen], list[str]]:
    """``CODE`` = exact screen_code; ``CODE*`` = every frame whose code starts with CODE (duplicate copies)."""
    found: list[Screen] = []
    missing: list[str] = []
    for c in codes or []:
        hits = by_code.get(c, [])
        if hits:
            found.extend(s for s in hits if s not in found)
        else:
            missing.append(c)
    return found, missing


def _element_matches(el: Element, spec: dict[str, Any]) -> bool:
    name = (el.name or "").strip().lower()
    copy = (el.expected_copy or "").strip().lower()
    if spec.get("type") and (el.type or "").lower() != spec["type"].lower():
        return False
    if "name" in spec and name != str(spec["name"]).lower():
        return False
    if "text" in spec and copy != str(spec["text"]).lower():
        return False
    return "name" in spec or "text" in spec


def build_mapping(db: Session, project_id: int, parsed: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """Deterministic doc-screen -> Figma-screen and identifier -> Figma-element mapping report (read-only)."""
    by_code = _screens_by_code(db, project_id)
    elements: dict[int, list[Element]] = {}
    for el in db.scalars(select(Element).where(Element.project_id == project_id).order_by(Element.id)).all():
        elements.setdefault(el.screen_id, []).append(el)
    label_to_screen = {**parsed.get("module_label_to_screen", {}), **(spec.get("module_aliases") or {})}
    screen_specs: dict[str, Any] = spec.get("screens") or {}
    element_specs: dict[str, Any] = spec.get("elements") or {}
    owner_override: dict[str, Any] = spec.get("identifier_screen") or {}
    target_codes: dict[str, list[str]] = spec.get("identifier_codes") or {}
    conditional: dict[str, str] = spec.get("conditional") or {}
    shared_sections = tuple(spec.get("shared_sections") or ())
    ambiguous_ids = {a["identifier"]: a for a in spec.get("ambiguous") or []}
    nia_spec = spec.get("not_in_app") or {}
    not_in_app: dict[str, str] = nia_spec.get("identifiers") or {}
    nia_decision = {k: v for k, v in nia_spec.items() if k != "identifiers"}

    screens_out: dict[str, dict[str, Any]] = {}
    for sid_doc in parsed.get("screen_identifiers") or []:
        sspec = screen_specs.get(sid_doc)
        entry: dict[str, Any] = {"doc_screen": sid_doc, "status": "missing_in_figma", "platform_screens": {},
                                 "missing_codes": [], "evidence": None, "identifiers": []}
        if sid_doc in not_in_app:
            entry["status"] = PROV_NOT_IN_APP
            entry["evidence"] = not_in_app[sid_doc]
            entry["not_in_app"] = {**nia_decision, "reason": not_in_app[sid_doc]}
        elif sid_doc in ambiguous_ids:
            entry["status"] = "ambiguous"
            entry["evidence"] = ambiguous_ids[sid_doc].get("reason")
        elif sspec:
            if sspec.get("not_a_screen"):
                entry["status"] = "not_a_screen"
                entry["evidence"] = sspec.get("evidence")
            else:
                miss: list[str] = []
                for p in PLATFORMS:
                    codes = list(sspec.get("both") or []) + list(sspec.get(p) or [])
                    found, missing = _resolve_codes(codes, by_code)
                    miss.extend(missing)
                    entry["platform_screens"][p] = [s.id for s in found]
                entry["missing_codes"] = sorted(set(miss))
                entry["evidence"] = sspec.get("evidence")
                if any(entry["platform_screens"].values()):
                    entry["status"] = "mapped"
                if sspec.get("missing_in_figma_note"):
                    entry["missing_in_figma_note"] = sspec["missing_in_figma_note"]
        screens_out[sid_doc] = entry

    ids_out: list[dict[str, Any]] = []
    for ident in parsed.get("identifiers") or []:
        iid = ident["id"]
        owner = owner_override.get(iid) or (iid if ident.get("is_screen") else label_to_screen.get(ident.get("module") or ""))
        row: dict[str, Any] = {"id": iid, "kind": ident["kind"], "line": ident["line"], "section": ident["section"],
                               "element": ident.get("element"), "doc_screen": owner, "platforms": ident["platforms"],
                               "status": "unassigned", "targets": []}
        if iid in not_in_app:
            row["status"] = PROV_NOT_IN_APP
            row["not_in_app"] = {**nia_decision, "reason": not_in_app[iid]}
        elif iid in ambiguous_ids:
            row["status"] = "ambiguous"
            row["ambiguity"] = ambiguous_ids[iid]
        elif iid in conditional:
            row["status"] = "conditional_not_observed"
            row["note"] = conditional[iid]
        elif (isinstance(owner, dict) and owner.get("shared")) or (
                not owner and shared_sections and str(ident.get("section") or "").startswith(shared_sections)):
            row["status"] = "shared"
            row["doc_screen"] = None
        elif owner and owner in screens_out:
            sc = screens_out[owner]
            # A not-in-app owner screen does not remove identifiers QA kept (e.g. CTAs shared with kept tools).
            row["status"] = "missing_in_figma" if sc["status"] == PROV_NOT_IN_APP else sc["status"]
            if sc["status"] == "mapped":
                espec = element_specs.get(iid) or []
                allowed = None
                if iid in target_codes:
                    allowed = {s.id for s in _resolve_codes(target_codes[iid], by_code)[0]}
                absent: list[int] = []
                for p in ident["platforms"]:
                    for fsid in sc["platform_screens"].get(p, []):
                        if allowed is not None and fsid not in allowed:
                            continue
                        match: Element | None = None
                        if espec:
                            for el in elements.get(fsid, []):
                                if any(_element_matches(el, s) for s in espec):
                                    match = el
                                    break
                            if match is None and elements.get(fsid):
                                absent.append(fsid)
                                continue
                        row["targets"].append({"platform": p, "screen_id": fsid, "element_id": match.id if match else None,
                                               "element_name": match.name if match else None,
                                               "element_match": "matched" if match else (
                                                   "screen_identifier" if ident.get("is_screen") else
                                                   ("not_in_figma_export" if not elements.get(fsid) else "not_identified"))})
                if absent:
                    row["absent_on_figma_screens"] = sorted(set(absent))
                if not row["targets"]:
                    row["status"] = "no_matching_figma_element"
        elif owner:
            row["status"] = "doc_screen_not_listed"
        ids_out.append(row)
        if owner and isinstance(owner, str) and owner in screens_out:
            screens_out[owner]["identifiers"].append(iid)

    # Elements attached by element spec on screens beyond the owner screen (e.g. bottom nav on every screen with a Navbar)
    for iid, extra in (spec.get("element_everywhere") or {}).items():
        row = next((r for r in ids_out if r["id"] == iid), None)
        if row is None or row["status"] == PROV_NOT_IN_APP:
            continue
        need = (extra.get("requires_element") or "").lower()
        espec = element_specs.get(iid) or []
        have = {(t["platform"], t["screen_id"]) for t in row["targets"]}
        for fsid, els in elements.items():
            if need and not any((e.name or "").strip().lower() == need for e in els):
                continue
            match = next((e for e in els if any(_element_matches(e, s) for s in espec)), None)
            if match is None:
                continue
            for p in row["platforms"]:
                if (p, fsid) not in have:
                    row["targets"].append({"platform": p, "screen_id": fsid, "element_id": match.id,
                                           "element_name": match.name, "element_match": "matched",
                                           "attached_by": f"element present on screen ({need or 'label'})"})
        if row["targets"] and row["status"] != "ambiguous":
            row["status"] = "mapped"

    mapped_screen_ids = {t["screen_id"] for r in ids_out for t in r["targets"]}
    all_screens = list({s.id: s for lst in by_code.values() for s in lst}.values())
    all_screens.sort(key=lambda s: s.id)
    no_dev = [{"screen_id": s.id, "screen_code": s.screen_code, "name": s.name} for s in all_screens if s.id not in mapped_screen_ids]
    located_elements = {t["element_id"] for r in ids_out for t in r["targets"] if t.get("element_id")}
    elements_without = sum(1 for lst in elements.values() for e in lst if e.id not in located_elements)
    status_counts: dict[str, int] = {}
    for r in ids_out:
        status_counts[r["status"]] = status_counts.get(r["status"], 0) + 1
    return {
        "screens": screens_out,
        "identifiers": ids_out,
        "identifier_status_counts": status_counts,
        "figma_screens_without_developer_identifier": no_dev,
        "figma_elements_without_developer_identifier": elements_without,
        "figma_elements_with_developer_identifier": len(located_elements),
        "ambiguous": list(ambiguous_ids.values()),
    }


# ---------------------------------------------------------------------------------------------- locators


def _figma_file_key(db: Session, sc: Screen, cache: dict[int, str | None]) -> str | None:
    if sc.figma_version_id is None:
        return None
    if sc.figma_version_id not in cache:
        fv = db.get(FigmaVersion, sc.figma_version_id)
        cache[sc.figma_version_id] = getattr(fv, "file_key", None) if fv else None
    return cache[sc.figma_version_id]


def _figma_superseding(
    db: Session,
    project_id: int,
    platform: str,
    node: str | None,
    *,
    screen_id: int | None = None,
    value: str | None = None,
) -> Locator | None:
    from app.services.figma_locator_sync import FIGMA_PROVENANCE_SOURCES

    if node:
        hit = db.scalar(
            select(Locator)
            .where(
                Locator.project_id == project_id,
                Locator.platform == platform,
                Locator.figma_element_node_id == node,
                Locator.source.in_(FIGMA_PROVENANCE_SOURCES),
            )
            .limit(1)
        )
        if hit is not None:
            return hit
    if screen_id is not None and value:
        return db.scalar(
            select(Locator)
            .where(
                Locator.project_id == project_id,
                Locator.platform == platform,
                Locator.screen_id == screen_id,
                Locator.value == value,
                Locator.source.in_(FIGMA_PROVENANCE_SOURCES),
            )
            .limit(1)
        )
    return None


def apply_developer_locators(db: Session, project_id: int, rec: KnowledgeRecord, report: dict[str, Any],
                             *, actor: str = "system:developer-locators") -> dict[str, Any]:
    """Upsert one Locator row per (identifier, platform, Figma screen); never overwrites Figma/other sources."""
    ref = doc_ref(rec)
    parsed = _loads(rec.evidence_json, {}).get("parsed") or {}
    by_id = {i["id"]: i for i in parsed.get("identifiers") or []}
    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    elements = {e.id: e for e in db.scalars(select(Element).where(Element.project_id == project_id)).all()}
    fk_cache: dict[int, str | None] = {}
    created = updated = unchanged = skipped_other_source = superseded_by_figma = 0
    seen: set[int] = set()
    for row in report["identifiers"]:
        if row["status"] != "mapped":
            continue
        ident = by_id.get(row["id"]) or {}
        for t in row["targets"]:
            sc = screens.get(t["screen_id"])
            if sc is None or sc.project_id != project_id:
                continue
            el = elements.get(t["element_id"]) if t.get("element_id") else None
            p = t["platform"]
            case_id = f"FIGMA-SCREEN-{sc.id}"
            key = f"dev:{row['id']}"[:256]
            loc = db.scalar(select(Locator).where(Locator.project_id == project_id, Locator.case_id == case_id,
                                                  Locator.element_key == key, Locator.platform == p))
            if loc is not None and loc.source != SOURCE:
                skipped_other_source += 1
                continue
            notes = {
                "label": LABEL, **ref, "line": ident.get("line"), "section": ident.get("section"),
                "doc_cell": ident.get("raw"), "doc_element": ident.get("element"), "doc_action": ident.get("action"),
                "doc_screen": row.get("doc_screen"), "identifier_kind": ident.get("kind"),
                "expanded_from": ident.get("expanded_from"), "flutter_exposure": FLUTTER_EXPOSURE[p],
                "flutter_value_key": row["id"], "figma_element_match": t.get("element_match"),
                "attached_by": t.get("attached_by"),
            }
            values = {
                "strategy": PLATFORM_STRATEGY[p], "value": row["id"], "screen_id": sc.id, "screen_state": sc.name,
                "observed_content": ident.get("element"), "source": SOURCE,
                "figma_file_key": _figma_file_key(db, sc, fk_cache), "figma_version_id": sc.figma_version_id,
                "figma_screen_node_id": sc.figma_node_id,
                "figma_element_node_id": el.figma_component_node if el else None,
                "figma_element_name": el.name if el else None, "notes": _dumps(notes),
            }
            fig = _figma_superseding(
                db,
                project_id,
                p,
                values["figma_element_node_id"],
                screen_id=sc.id,
                value=row["id"],
            )
            prov, status = (PROV_SUPERSEDED_BY_FIGMA, "superseded") if fig else (PROV, STATUS)
            values["provenance_status"], values["verification_status"] = prov, status
            if fig:
                superseded_by_figma += 1
            if loc is None:
                loc = Locator(project_id=project_id, case_id=case_id, element_key=key, platform=p, **values)
                db.add(loc)
                created += 1
            elif any(getattr(loc, k) != v for k, v in values.items()):
                for k, v in values.items():
                    setattr(loc, k, v)
                updated += 1
            else:
                unchanged += 1
            db.flush()
            seen.add(loc.id)
    retired = not_in_app = 0
    nia = {r["id"]: r["not_in_app"] for r in report["identifiers"] if r["status"] == PROV_NOT_IN_APP}
    for loc in db.scalars(select(Locator).where(Locator.project_id == project_id, Locator.source == SOURCE)).all():
        if loc.id in seen or loc.provenance_status != PROV:
            continue
        if loc.value in nia:
            notes = _loads(loc.notes, {})
            notes["not_in_app"] = nia[loc.value]
            loc.provenance_status, loc.verification_status, loc.notes = PROV_NOT_IN_APP, "stale", _dumps(notes)
            not_in_app += 1
        else:
            loc.provenance_status, loc.verification_status = "retired_not_in_current_doc", "stale"
            retired += 1
    device = supersede_device_captured(db, project_id)
    return {"created": created, "updated": updated, "unchanged": unchanged, "retired": retired, "not_in_app": not_in_app,
            "skipped_other_source": skipped_other_source, "superseded_by_figma": superseded_by_figma,
            "device_captured_superseded": device, "doc": ref}


def supersede_device_captured(db: Session, project_id: int) -> int:
    """Developer locators win over device-captured rows on the same screen (+ same Figma element when known)."""
    from app.services.device_capture import PROV_APPROVED, SOURCE as DEVICE_SOURCE

    dev = db.scalars(select(Locator).where(Locator.project_id == project_id, Locator.source == SOURCE,
                                           Locator.provenance_status == PROV)).all()
    dev_keys = {(l.platform, l.screen_id, l.figma_element_node_id) for l in dev}
    dev_screens = {(l.platform, l.screen_id) for l in dev}
    n = 0
    for loc in db.scalars(select(Locator).where(Locator.project_id == project_id, Locator.source == DEVICE_SOURCE,
                                               Locator.provenance_status == PROV_APPROVED)).all():
        hit = ((loc.platform, loc.screen_id, loc.figma_element_node_id) in dev_keys if loc.figma_element_node_id
               else (loc.platform, loc.screen_id) in dev_screens)
        if hit:
            loc.provenance_status, loc.verification_status = PROV_SUPERSEDED_BY_DEVELOPER, "superseded"
            n += 1
    return n


def developer_locator_issue(loc: Locator) -> str | None:
    """Readiness rule for developer rows: current doc, platform strategy, exact non-empty value, no XPath."""
    if loc.source != SOURCE:
        return None
    if loc.provenance_status != PROV:
        return f"Developer locator '{loc.element_key}' is {loc.provenance_status} — not usable."
    if (loc.strategy or "").upper() != PLATFORM_STRATEGY.get(loc.platform or "", ""):
        return (f"Developer locator '{loc.element_key}' uses strategy '{loc.strategy}' "
                f"(expected {PLATFORM_STRATEGY.get(loc.platform or '', '?')} on {loc.platform}).")
    if not (loc.value or "").strip():
        return f"Developer locator '{loc.element_key}' has an empty value."
    return None


def is_usable_developer_locator(loc: Locator) -> bool:
    return loc.source == SOURCE and developer_locator_issue(loc) is None


# ---------------------------------------------------------------------------------------------- QA


def _upsert_qa(db: Session, project_id: int, key: str, **fields: Any) -> tuple[QAClarification, bool]:
    from app.services.qa_clarifications import _append_history

    row = db.scalar(select(QAClarification).where(QAClarification.project_id == project_id,
                                                  QAClarification.question_key == key))
    if row is not None:
        if row.status == "open":
            for k in ("evidence_json", "options_json"):
                if k in fields:
                    setattr(row, k, fields[k])
        return row, False
    row = QAClarification(project_id=project_id, question_key=key, status="open", **fields)
    _append_history(row, "created", "system:developer-locators", "Developer locator document mapping")
    db.add(row)
    db.flush()
    return row, True


def ensure_mapping_clarifications(db: Session, project_id: int, rec: KnowledgeRecord, report: dict[str, Any],
                                  spec: dict[str, Any]) -> dict[str, Any]:
    """Ambiguous attachments, shorthand needing confirmation and doc gaps -> QA questions (never silent)."""
    ref = doc_ref(rec)
    parsed = _loads(rec.evidence_json, {}).get("parsed") or {}
    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    by_code = _screens_by_code(db, project_id)
    created: list[int] = []
    existing: list[int] = []
    for amb in report.get("ambiguous") or []:
        cands = []
        for c in amb.get("candidates") or []:
            found, _ = _resolve_codes(c.get("codes") or [], by_code)
            cands.append({"label": c.get("label"), "doc_screen": c.get("doc_screen"),
                          "figma_screens": [{"screen_id": s.id, "name": s.name} for s in found]})
        opts = [{"label": f"{c['label']}", "value": c.get("doc_screen") or c["label"],
                 "screen_ids": [f["screen_id"] for f in c["figma_screens"]]} for c in cands]
        first_sid = next((f["screen_id"] for c in cands for f in c["figma_screens"]), None)
        row, new = _upsert_qa(
            db, project_id, f"{QA_PREFIX}:ambiguous:{amb['identifier']}",
            category="screen_mapping" if amb.get("kind") == "screen" else "locator",
            module=screens[first_sid].name if first_sid in screens else "Developer locator document",
            screen_id=first_sid, figma_node_id=screens[first_sid].figma_node_id if first_sid in screens else None,
            requirement_ref=f"{ref['filename']}#L{amb.get('line') or ''}",
            question=amb["question"], reason=amb.get("reason") or "Developer identifier attachment is ambiguous — never assumed.",
            evidence_json=_dumps({"developer_doc": ref, "identifier": amb["identifier"], "candidates": cands,
                                  "device_evidence": amb.get("device_evidence"), "label": LABEL}),
            options_json=_dumps(opts), priority="medium",
            impacted_json=_dumps({"nav_flow_ids": [], "case_ids": [], "script_ids": []}),
        )
        (created if new else existing).append(row.id)
    unconfirmed = parsed.get("unconfirmed_shorthand") or []
    if unconfirmed:
        lines = [f"L{u['line']}: {u['shorthand']} -> {' | '.join(u['candidates'])}" for u in unconfirmed]
        row, new = _upsert_qa(
            db, project_id, f"{QA_PREFIX}:shorthand-confirmation",
            category="locator", module="Developer locator document", screen_id=None, figma_node_id=None,
            requirement_ref=ref["filename"],
            question=(f"The developer document '{ref['filename']}' abbreviates {len(unconfirmed)} identifier(s) with a "
                      "multi-token suffix, so the exact value cannot be derived. Please confirm the exact Dart constant "
                      "for each: " + "; ".join(lines[:40])),
            reason="Locator values must be preserved exactly — abbreviated identifiers are not stored until confirmed.",
            evidence_json=_dumps({"developer_doc": ref, "unconfirmed": unconfirmed, "label": LABEL}),
            options_json=_dumps([{"label": "Developer confirms exact values (paste list)", "value": "confirm"}]),
            priority="medium", impacted_json=_dumps({"nav_flow_ids": [], "case_ids": [], "script_ids": []}),
        )
        (created if new else existing).append(row.id)
    for gap in spec.get("doc_gaps") or []:
        found, _ = _resolve_codes(gap.get("codes") or [], by_code)
        sid = found[0].id if found else None
        row, new = _upsert_qa(
            db, project_id, f"{QA_PREFIX}:gap:{gap['key']}",
            category="locator", module=found[0].name if found else "Developer locator document", screen_id=sid,
            figma_node_id=found[0].figma_node_id if found else None, requirement_ref=ref["filename"],
            question=gap["question"], reason=gap.get("reason") or "Element visible in the app has no developer identifier.",
            evidence_json=_dumps({"developer_doc": ref, "device_evidence": gap.get("device_evidence"),
                                  "figma_screens": [{"screen_id": s.id, "name": s.name} for s in found], "label": LABEL}),
            options_json=_dumps([{"label": "Developer provides identifier", "value": "provide_identifier"},
                                 {"label": "Element shares an existing identifier (name it)", "value": "shared_identifier"}]),
            priority="medium", impacted_json=_dumps({"nav_flow_ids": [], "case_ids": [], "script_ids": []}),
        )
        (created if new else existing).append(row.id)
    return {"created": created, "existing": existing}


def _actionable(el: Element, has_navbar: bool) -> bool:
    name = (el.name or "").strip().lower()
    if name in {"notes", "screen name", "hifi icon"}:
        return False
    if (el.type or "").lower() in ACTIONABLE_TYPES or any(h in name for h in INTERACTIVE_NAME_HINTS):
        return True
    return has_navbar and name in NAV_TAB_NAMES and (el.type or "").lower() == "text"


def locator_question_coverage(db: Session, project_id: int, screen_id: int) -> dict[str, Any]:
    """Developer coverage of a screen's actionable Figma elements (android rows; identifiers are platform-identical)."""
    els = list(db.scalars(select(Element).where(Element.project_id == project_id, Element.screen_id == screen_id)
                          .order_by(Element.id)).all())
    has_navbar = any((e.name or "").strip().lower() == "navbar" for e in els)
    dev_nodes: dict[str, str] = {}
    screen_identifiers: set[str] = set()
    for loc in db.scalars(select(Locator).where(Locator.project_id == project_id, Locator.screen_id == screen_id,
                                               Locator.source == SOURCE, Locator.provenance_status == PROV)).all():
        if loc.figma_element_node_id:
            dev_nodes.setdefault(loc.figma_element_node_id, loc.value)
        if loc.value.endswith(("_screen", "_page")):
            screen_identifiers.add(loc.value)
    actionable = [e for e in els if _actionable(e, has_navbar)]
    covered = [{"element_id": e.id, "name": e.name, "type": e.type, "identifier": dev_nodes[e.figma_component_node]}
               for e in actionable if e.figma_component_node in dev_nodes]
    missing = [{"element_id": e.id, "name": e.name, "type": e.type, "copy": (e.expected_copy or "")[:60]}
               for e in actionable if e.figma_component_node not in dev_nodes]
    other = [e for e in els if e not in actionable]
    return {"elements": len(els), "actionable": len(actionable), "covered": covered, "missing_actionable": missing,
            "non_actionable": len(other),
            "non_actionable_with_identifier": sum(1 for e in other if e.figma_component_node in dev_nodes),
            "screen_identifiers": sorted(screen_identifiers),
            "any_developer_identifier": bool(dev_nodes or screen_identifiers)}


def close_answered_locator_questions(db: Session, project_id: int, rec: KnowledgeRecord,
                                     *, actor: str = "system:developer-locators") -> dict[str, Any]:
    """Approve ``locator:missing_screen:*`` questions only when the doc covers every actionable Figma element."""
    from app.services.qa_clarifications import answer_clarification

    ref = doc_ref(rec)
    closed: list[int] = []
    partial: list[int] = []
    untouched: list[int] = []
    rows = list(db.scalars(select(QAClarification).where(
        QAClarification.project_id == project_id, QAClarification.status == "open",
        QAClarification.question_key.like("locator:missing_screen:%"))).all())
    for q in rows:
        if q.screen_id is None:
            untouched.append(q.id)
            continue
        cov = locator_question_coverage(db, project_id, q.screen_id)
        ev = _loads(q.evidence_json, {})
        ev["developer_locator_coverage"] = {**cov, "developer_doc": ref}
        if cov["screen_identifiers"] and cov["actionable"] and not cov["missing_actionable"]:
            q.evidence_json = _dumps(ev)
            ids = ", ".join(f"{c['name']} = {c['identifier']}" for c in cov["covered"][:12])
            answer_clarification(
                db, project_id, q.id,
                answer=(f"provide_locators — {RESOLUTION_SOURCE} '{ref['filename']}' v{ref['version']} "
                        f"(sha256 {ref['sha256'][:12]}…) gives screen identifier {', '.join(cov['screen_identifiers'])} and "
                        f"identifiers for all {cov['actionable']} actionable elements ({ids}). {cov['non_actionable']} non-actionable layers (text, containers, design notes) have "
                        "no developer identifier and are verified by visible content."),
                answer_meta={"resolution_source": RESOLUTION_SOURCE, "resolution_category": "Approved Project Requirement",
                             "auto_resolved": True, "resolution_evidence": {"developer_doc": ref, "coverage": cov}},
                approve=True, actor=actor,
            )
            closed.append(q.id)
        elif cov["any_developer_identifier"]:
            ev["blocked_category"] = "developer_doc_partial"
            ev["blocked_label"] = (f"partially answered by developer doc: {len(cov['missing_actionable'])} actionable "
                                   "element(s) still have no identifier")
            q.evidence_json = _dumps(ev)
            partial.append(q.id)
        else:
            q.evidence_json = _dumps(ev)
            untouched.append(q.id)
    db.flush()
    return {"closed": closed, "partial": partial, "no_developer_identifier": untouched}


# ---------------------------------------------------------------------------------------------- test cases


def _with_dev_step(steps: str | None, text: str) -> str:
    body = steps or ""
    lines = [ln for ln in body.splitlines() if DEV_STEP_MARKER not in ln]
    num = re.compile(r"^\s*\d+[.)]\s*")
    m = next((i for i, ln in enumerate(lines) if ln.strip().lower() == "execution:"), None)
    if m is None:
        while lines and not lines[-1].strip():
            lines.pop()
        return "\n".join([*lines, "", "Execution:", f"1. {text}"]).lstrip("\n")
    head, tail = lines[: m + 1], lines[m + 1:]
    items = [num.sub("", ln).strip() for ln in tail if ln.strip()]
    tc_seq = [i for i in items if i.startswith("[TC-SEQ-001]")]
    items = [i for i in items if not i.startswith("[TC-SEQ-001]")] + [text] + tc_seq
    return "\n".join([*head, *(f"{i}. {t}" for i, t in enumerate(items, start=1))])


def attach_to_test_cases(db: Session, project_id: int, rec: KnowledgeRecord,
                         *, actor: str = "system:developer-locators") -> dict[str, Any]:
    """Attach the target screen's developer identifiers (Android + iOS) to every case; approvals preserved."""
    ref = doc_ref(rec)
    by_screen: dict[int, dict[str, list[dict[str, Any]]]] = {}
    for loc in db.scalars(select(Locator).where(Locator.project_id == project_id, Locator.source == SOURCE,
                                               Locator.provenance_status == PROV).order_by(Locator.id)).all():
        if loc.screen_id is None:
            continue
        n = _loads(loc.notes, {})
        by_screen.setdefault(loc.screen_id, {"android": [], "ios": []}).setdefault(loc.platform, []).append({
            "identifier": loc.value, "strategy": loc.strategy, "element": loc.observed_content,
            "figma_element_name": loc.figma_element_name, "figma_element_node_id": loc.figma_element_node_id,
            "doc_line": n.get("line"),
        })
    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    changed = steps_changed = approved_kept = 0
    for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all():
        td = _loads(tc.test_data, {})
        if not isinstance(td, dict):
            td = {}
        data = by_screen.get(tc.screen_id or -1)
        new_block = None
        if data:
            new_block = {"label": LABEL, "resolution_source": RESOLUTION_SOURCE, "doc": ref,
                         "screen_id": tc.screen_id, "android": data.get("android", []), "ios": data.get("ios", [])}
        if td.get("developer_locators") == new_block:
            continue
        if new_block is None:
            td.pop("developer_locators", None)
        else:
            td["developer_locators"] = new_block
        tc.test_data = _dumps(td)
        changed += 1
        is_approved = (tc.approval_status or "").lower() == "approved"
        if is_approved:
            approved_kept += 1
            continue
        if new_block:
            sc = screens.get(tc.screen_id)
            screen_ids = [d["identifier"] for d in new_block["android"] + new_block["ios"]
                          if d["identifier"].endswith(("_screen", "_page"))]
            text = (f"{DEV_STEP_MARKER} Verify developer-provided identifiers of '{(sc.name if sc else tc.screen_id)}' "
                    f"({len(new_block['android'])} Android resource-id / {len(new_block['ios'])} iOS accessibility id"
                    + (f"; screen identifier {sorted(set(screen_ids))[0]}" if screen_ids else "")
                    + f"; source: {RESOLUTION_SOURCE} '{ref['filename']}' v{ref['version']})")
            new_steps = _with_dev_step(tc.steps, text)
        else:
            new_steps = "\n".join(ln for ln in (tc.steps or "").splitlines() if DEV_STEP_MARKER not in ln)
        if new_steps != tc.steps:
            tc.steps = new_steps
            steps_changed += 1
    db.flush()
    return {"cases_updated": changed, "steps_changed": steps_changed, "approved_cases_test_data_only": approved_kept}
