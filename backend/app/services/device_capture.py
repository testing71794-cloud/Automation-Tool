"""Device-captured screens & locators — QA-approved fallback when Figma has no test IDs (schema v14).

"Figma defines. Appium verifies. QA clarifies discrepancies." — controlled, user-approved exception:
- Captures are evidence (source ``device_captured``, label "Captured from device"), never shown as Figma.
- Only stable native attributes become locator candidates: resource-id, content-desc (accessibility id),
  and text for static labels. No XPath, no index/absolute paths. Nodes without a stable attribute are kept
  and listed as "no stable locator — needs QA/dev test ID".
- Screen mapping is never silent: a clear text/element overlap → ``suggested``; close/low-confidence
  candidates → ``ambiguous``; nothing → ``unmapped``. Ambiguous/unmapped captures get a QA clarification.
- Everything stays ``draft`` until QA approves the mapping. Only approved captures produce Locator rows
  (``provenance_status=device_captured_approved``); a Figma or developer-provided locator for the same
  element supersedes the device value.
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DeviceCapture, DeviceCapturedElement, Element, Locator, QAClarification, Screen

SOURCE = "device_captured"
LABEL = "Captured from device"
PROV_APPROVED = "device_captured_approved"
PROV_SUPERSEDED = "superseded_by_figma"
STATUS_APPROVED = "device_captured_approved"
CAPTURE_METHODS = frozenset({"agent_walk", "qa_guided", "appium_inspector"})
ALLOWED_STRATEGIES = frozenset({"ID", "ACCESSIBILITY_ID", "TEXT"})
SUPERSEDING_SOURCES = frozenset({"figma_extract", "figma_draft", "figma_authoritative", "import", "manual",
                                 "developer_provided"})
MAX_XML_BYTES = 5 * 1024 * 1024
SYSTEM_UI_PACKAGE = "com.android.systemui"
PERMISSION_PACKAGES = frozenset({"com.google.android.permissioncontroller", "com.android.permissioncontroller"})
RATE_RE = re.compile(r"(rate app|rate us|rate this app|enjoying|leave a review|write a review)", re.I)
_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
_CODE_PREFIX_RE = re.compile(r"^[A-Z0-9]+_[0-9A-Z.]+_")
_STOP = frozenset({"the", "and", "with", "for", "your", "you", "are", "our", "from", "this", "that", "all", "new",
                   "more", "screen", "tab", "android", "ios", "sense", "sprocket"})


class CaptureValidationError(ValueError):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _dumps(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, default=str)


def _loads(raw: str | None, default: Any) -> Any:
    try:
        return json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default


def parse_page_source(xml: str | bytes) -> list[dict[str, Any]]:
    """Parse a UiAutomator2 / Appium Inspector page source into node dicts (every node, every attribute)."""
    raw = xml.encode("utf-8") if isinstance(xml, str) else xml
    if len(raw) > MAX_XML_BYTES:
        raise CaptureValidationError(f"Page source exceeds {MAX_XML_BYTES // (1024 * 1024)} MB limit.")
    head = raw.lstrip()[:64]
    if not head.startswith(b"<"):
        raise CaptureValidationError("Page source is not XML.")
    upper = raw.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise CaptureValidationError("XML DOCTYPE/ENTITY declarations are not allowed.")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise CaptureValidationError(f"Invalid XML: {exc}") from exc
    nodes: list[dict[str, Any]] = []
    for i, n in enumerate(root.iter()):
        a = dict(n.attrib)
        if "bounds" not in a and "class" not in a:
            continue
        nodes.append({
            "node_index": i,
            "class": a.get("class") or n.tag,
            "package": a.get("package", ""),
            "resource_id": a.get("resource-id", ""),
            "content_desc": a.get("content-desc", ""),
            "text": a.get("text", ""),
            "bounds": a.get("bounds", ""),
            "clickable": a.get("clickable") == "true",
            "attrs": a,
        })
    return nodes


def locator_for_node(node: dict[str, Any], app_package: str) -> tuple[str | None, str | None, str]:
    """Return (strategy, value, stability). Stable native attributes only; never XPath."""
    pkg = node.get("package") or ""
    if pkg == SYSTEM_UI_PACKAGE:
        return None, None, "system_ui"
    rid = (node.get("resource_id") or "").strip()
    if rid and not rid.startswith("android:id/"):
        return "ID", rid, "resource_id"
    desc = node.get("content_desc") or ""
    if desc.strip():
        return "ACCESSIBILITY_ID", desc, "content_desc"
    text = node.get("text") or ""
    if text.strip() and "EditText" not in (node.get("class") or ""):
        return "TEXT", text, "text_label"
    if rid:
        return None, None, "generic_framework_id"
    return None, None, "none"


def classify_kind(window_package: str | None, app_package: str, nodes: list[dict[str, Any]]) -> str:
    if window_package in PERMISSION_PACKAGES or any(n.get("package") in PERMISSION_PACKAGES for n in nodes):
        return "permission_dialog"
    if any(RATE_RE.search(f"{n.get('content_desc', '')} {n.get('text', '')}") for n in nodes
           if n.get("package") != SYSTEM_UI_PACKAGE):
        return "rate_popup"
    if window_package and window_package != app_package:
        return "external"
    return "app_screen"


def element_counts(nodes: list[dict[str, Any]]) -> dict[str, int]:
    app = [n for n in nodes if n.get("package") != SYSTEM_UI_PACKAGE]
    return {
        "total_nodes": len(app),
        "with_resource_id": sum(1 for n in app if n.get("resource_id")),
        "with_content_desc": sum(1 for n in app if n.get("content_desc")),
        "text_only": sum(1 for n in app if n.get("text") and not n.get("resource_id") and not n.get("content_desc")),
        "no_stable_attribute": sum(1 for n in app if not (n.get("resource_id") or n.get("content_desc") or n.get("text"))),
        "system_ui_nodes": len(nodes) - len(app),
    }


# --- mapping -------------------------------------------------------------------------------------------

def _tokens(s: str | None) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(t) >= 3 and t not in _STOP}


def _norm(s: str | None) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (s or "").lower()))


def _labels(nodes: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for n in nodes:
        if n.get("package") == SYSTEM_UI_PACKAGE:
            continue
        for v in (n.get("content_desc"), n.get("text")):
            for line in (v or "").split("\n"):
                if line.strip():
                    out.append(line.strip())
    return out


def _screen_title(name: str | None) -> str:
    return _CODE_PREFIX_RE.sub("", name or "").strip()


def score_candidates(db: Session, project_id: int, nodes: list[dict[str, Any]], *, platform: str = "android",
                     limit: int = 5) -> list[dict[str, Any]]:
    labels = _labels(nodes)
    cap_tokens: set[str] = set()
    for lab in labels:
        cap_tokens |= _tokens(lab)
    norm_labels = {_norm(lab) for lab in labels if len(lab) <= 60}
    screens = list(db.scalars(select(Screen).where(Screen.project_id == project_id)).all())
    els_by_screen: dict[int, list[Element]] = {}
    for el in db.scalars(select(Element).where(Element.project_id == project_id)).all():
        els_by_screen.setdefault(el.screen_id, []).append(el)
    out = []
    for sc in screens:
        title = _screen_title(sc.name)
        name_tokens = _tokens(title)
        fig_tokens: set[str] = set()
        for el in els_by_screen.get(sc.id, []):
            fig_tokens |= _tokens(el.expected_copy) | _tokens(el.name)
        name_score = len(name_tokens & cap_tokens) / len(name_tokens) if name_tokens else 0.0
        text_score = len(fig_tokens & cap_tokens) / len(cap_tokens) if (fig_tokens and cap_tokens) else 0.0
        base = 0.5 * name_score + 0.5 * text_score if fig_tokens else 0.7 * name_score
        title_norm = _norm(re.sub(r"\(.*?\)", "", title))
        bonus = 0.3 if title_norm and title_norm in norm_labels else 0.0
        low = (sc.name or "").lower()
        if platform == "android" and "(ios)" in low:
            bonus -= 0.3
        if platform == "android" and "(android)" in low:
            bonus += 0.05
        score = round(max(0.0, min(1.0, base + bonus)), 3)
        if score > 0:
            out.append({"screen_id": sc.id, "screen_name": sc.name, "figma_node_id": sc.figma_node_id,
                        "score": score, "name_score": round(name_score, 3), "text_score": round(text_score, 3),
                        "figma_elements": len(els_by_screen.get(sc.id, []))})
    out.sort(key=lambda c: (-c["score"], c["screen_id"]))
    return out[:limit]


def decide_mapping(candidates: list[dict[str, Any]]) -> tuple[str, dict[str, Any] | None, list[dict[str, Any]]]:
    """Return (mapping_status, best, close_candidates). Never silent: ties/low confidence → ambiguous."""
    if not candidates or candidates[0]["score"] < 0.25:
        return "unmapped", None, []
    best = candidates[0]
    close = [c for c in candidates if c["score"] >= best["score"] - 0.08]
    if len(close) > 1 or best["score"] < 0.45:
        return "ambiguous", best, close or [best]
    return "suggested", best, [best]


def match_elements(db: Session, project_id: int, screen_id: int | None,
                   nodes: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[int, int]]:
    """Mark every Figma element matched/unmatched and every captured node matched/extra (by label copy)."""
    figma = list(db.scalars(select(Element).where(Element.project_id == project_id,
                                                  Element.screen_id == screen_id)).all()) if screen_id else []
    node_to_element: dict[int, int] = {}
    matched, unmatched = [], []
    for el in figma:
        targets = {t for t in (_norm(el.expected_copy), _norm(el.name)) if len(t) >= 3}
        hit = None
        for n in nodes:
            if n.get("package") == SYSTEM_UI_PACKAGE or n["node_index"] in node_to_element:
                continue
            labs = {_norm(line) for v in (n.get("content_desc"), n.get("text")) for line in (v or "").split("\n")}
            labs.discard("")
            if targets & labs or any(t in lab for t in targets for lab in labs if len(t) >= 6):
                hit = n
                break
        info = {"element_id": el.id, "name": el.name, "figma_node_id": el.figma_component_node, "type": el.type}
        if hit:
            node_to_element[hit["node_index"]] = el.id
            matched.append({**info, "captured_node_index": hit["node_index"]})
        else:
            unmatched.append(info)
    app_nodes = [n for n in nodes if n.get("package") != SYSTEM_UI_PACKAGE]
    return {
        "screen_id": screen_id,
        "figma_total": len(figma),
        "figma_matched": matched,
        "figma_unmatched": unmatched,
        "captured_total": len(app_nodes),
        "captured_matched": sum(1 for n in app_nodes if n["node_index"] in node_to_element),
        "captured_extra": sum(1 for n in app_nodes if n["node_index"] not in node_to_element),
        "note": None if figma else "Mapped Figma screen has no extracted elements — element coverage cannot be confirmed.",
    }, node_to_element


def _mapping_question(db: Session, project_id: int, cap: DeviceCapture, status: str,
                      close: list[dict[str, Any]]) -> QAClarification:
    key = f"device-capture:mapping:{cap.capture_key}"
    existing = db.scalar(select(QAClarification).where(QAClarification.project_id == project_id,
                                                       QAClarification.question_key == key))
    if existing:
        return existing
    options = [{"label": f"{c['screen_name']} (score {c['score']})", "value": str(c["screen_id"])} for c in close]
    if cap.kind in {"permission_dialog", "rate_popup"}:
        options.append({"label": "Not in Figma (OS/system dialog) — keep as system-dialog locators", "value": "not_in_figma"})
    options.append({"label": "Reject this capture", "value": "reject"})
    label = cap.screen_label or (_loads(cap.key_text_json, []) or ["?"])[0]
    reason = ("Several Figma screens match the captured text equally well" if status == "ambiguous" and len(close) > 1
              else "No Figma screen matches the captured text with enough confidence")
    row = QAClarification(
        project_id=project_id,
        question_key=key,
        module="Device capture",
        screen_id=close[0]["screen_id"] if close else None,
        category="locator",
        question=(f"Which Figma screen is the device-captured screen '{label[:80]}' ({cap.activity or 'unknown activity'}, "
                  f"{cap.kind.replace('_', ' ')})? {reason}; the mapping is not assumed."),
        reason=("Device-captured locators (Captured from device) may only be used after QA approves the screen mapping; "
                "Figma stays the primary locator source."),
        evidence_json=_dumps({"source": SOURCE, "capture_id": cap.id, "capture_key": cap.capture_key,
                              "candidates": close, "key_text": _loads(cap.key_text_json, [])[:12],
                              "page_source_path": cap.page_source_path, "screenshot_path": cap.screenshot_path}),
        options_json=_dumps(options),
        priority="medium",
        status="open",
        history_json=_dumps([{"ts": _utcnow().isoformat(), "action": "created", "actor": "system",
                              "detail": "device capture screen mapping"}]),
    )
    db.add(row)
    db.flush()
    return row


# --- ingest ------------------------------------------------------------------------------------------

def ingest_capture(db: Session, project_id: int, *, xml: str | bytes, capture_key: str, app_package: str,
                   capture_method: str, window_package: str | None = None, activity: str | None = None,
                   app_version: str | None = None, device_serial: str | None = None,
                   device_model: str | None = None, captured_at: datetime | None = None,
                   page_source_path: str | None = None, screenshot_path: str | None = None,
                   screenshot_sha256: str | None = None, screen_label: str | None = None,
                   extra_nodes: list[dict[str, Any]] | None = None, partial: bool = False,
                   gaps: list[str] | None = None, navigation_evidence: Any = None,
                   platform: str = "android") -> DeviceCapture:
    """Store one capture (all nodes) as draft + suggested mapping. Idempotent per (key, source hash)."""
    import hashlib

    if capture_method not in CAPTURE_METHODS:
        raise CaptureValidationError(f"capture_method must be one of {sorted(CAPTURE_METHODS)}")
    raw = xml.encode("utf-8") if isinstance(xml, str) else xml
    nodes = parse_page_source(raw)
    if extra_nodes:
        seen = {(n["class"], n["resource_id"], n["content_desc"], n["text"]) for n in nodes}
        base = max((n["node_index"] for n in nodes), default=0) + 1
        for i, n in enumerate(extra_nodes):
            k = (n.get("class"), n.get("resource_id"), n.get("content_desc"), n.get("text"))
            if k not in seen:
                seen.add(k)
                nodes.append({**n, "node_index": base + i})
    digest = hashlib.sha256(raw).hexdigest()
    existing = db.scalar(select(DeviceCapture).where(DeviceCapture.project_id == project_id,
                                                     DeviceCapture.capture_key == capture_key,
                                                     DeviceCapture.page_source_sha256 == digest))
    if existing:
        return existing
    kind = classify_kind(window_package, app_package, nodes)
    labels = _labels(nodes)
    candidates = score_candidates(db, project_id, nodes, platform=platform)
    status, best, close = decide_mapping(candidates)
    cap = DeviceCapture(
        project_id=project_id, capture_key=capture_key, screen_label=screen_label or (labels[0] if labels else None),
        kind=kind, activity=activity, app_package=app_package, window_package=window_package,
        app_version=app_version, device_serial=device_serial, device_model=device_model,
        capture_method=capture_method, captured_at=captured_at or _utcnow(), page_source_sha256=digest,
        page_source_path=page_source_path, screenshot_path=screenshot_path, screenshot_sha256=screenshot_sha256,
        key_text_json=_dumps(labels[:20]), counts_json=_dumps(element_counts(nodes)), gaps_json=_dumps(gaps or []),
        navigation_evidence_json=_dumps(navigation_evidence) if navigation_evidence is not None else None,
        partial=partial, os_owned=bool(window_package and window_package != app_package),
        suggested_screen_id=best["screen_id"] if best else None,
        mapping_confidence=best["score"] if best else None, mapping_status=status,
        mapping_candidates_json=_dumps(candidates), review_status="draft",
    )
    db.add(cap)
    db.flush()
    match, node_to_el = match_elements(db, project_id, cap.suggested_screen_id, nodes)
    no_stable = []
    for n in nodes:
        strategy, value, stability = locator_for_node(n, app_package)
        if stability in {"none", "generic_framework_id"}:
            no_stable.append({"node_index": n["node_index"], "class": n["class"], "bounds": n.get("bounds"),
                              "resource_id": n.get("resource_id") or None})
        db.add(DeviceCapturedElement(
            project_id=project_id, capture_id=cap.id, node_index=n["node_index"], class_name=n.get("class"),
            package=n.get("package"), resource_id=n.get("resource_id") or None,
            content_desc=n.get("content_desc") or None, text=n.get("text") or None, bounds=n.get("bounds"),
            clickable=bool(n.get("clickable")), scroll_pos=n.get("scroll_pos"),
            attrs_json=_dumps(n.get("attrs") or {}), locator_strategy=strategy, locator_value=value,
            stability=stability, os_owned=bool(n.get("package") and n.get("package") != app_package),
            figma_element_id=node_to_el.get(n["node_index"]),
            match_status="matched" if n["node_index"] in node_to_el else "extra", status="draft",
        ))
    match["no_stable_locator"] = no_stable
    cap.element_match_json = _dumps(match)
    if status != "suggested":
        cap.qa_clarification_id = _mapping_question(db, project_id, cap, status, close).id
    db.flush()
    return cap


# --- review / link -------------------------------------------------------------------------------------

def scoped_capture(db: Session, project_id: int, capture_id: int) -> DeviceCapture:
    cap = db.get(DeviceCapture, capture_id)
    if not cap or cap.project_id != project_id:
        raise LookupError("Device capture not found in this project")
    return cap


def decide_capture(db: Session, project_id: int, capture_id: int, *, action: str, actor: str,
                   screen_id: int | None = None, note: str | None = None) -> dict[str, Any]:
    """QA decision: approve (optionally with screen_id), remap (stays draft), reject, not_in_figma."""
    cap = scoped_capture(db, project_id, capture_id)
    elements = list(db.scalars(select(DeviceCapturedElement).where(DeviceCapturedElement.capture_id == cap.id)).all())
    if screen_id is not None:
        sc = db.get(Screen, screen_id)
        if not sc or sc.project_id != project_id:
            raise LookupError("Screen not found in this project")
    if action == "remap":
        if screen_id is None:
            raise ValueError("remap requires screen_id")
        cap.suggested_screen_id, cap.mapping_status = screen_id, "suggested"
        nodes = [{"node_index": e.node_index, "package": e.package or "", "content_desc": e.content_desc or "",
                  "text": e.text or ""} for e in elements]
        match, node_to_el = match_elements(db, project_id, screen_id, nodes)
        match["no_stable_locator"] = _loads(cap.element_match_json, {}).get("no_stable_locator", [])
        cap.element_match_json = _dumps(match)
        for e in elements:
            e.figma_element_id = node_to_el.get(e.node_index)
            e.match_status = "matched" if e.figma_element_id else "extra"
    elif action == "not_in_figma":
        cap.mapping_status, cap.suggested_screen_id = "not_in_figma", None
    elif action == "approve":
        target = screen_id or cap.suggested_screen_id
        if target is None and cap.mapping_status != "not_in_figma":
            raise ValueError("approve requires a mapped Figma screen (or mark the capture not_in_figma first)")
        if screen_id is not None and screen_id != cap.suggested_screen_id:
            decide_capture(db, project_id, capture_id, action="remap", actor=actor, screen_id=screen_id)
        cap.review_status, cap.approved_screen_id = "approved", target
        for e in elements:
            if e.locator_strategy and e.status == "draft":
                e.status = "approved"
    elif action == "reject":
        cap.review_status = "rejected"
        for e in elements:
            e.status = "rejected"
            if e.locator_id:
                loc = db.get(Locator, e.locator_id)
                if loc and loc.source == SOURCE:
                    loc.verification_status, loc.provenance_status = "rejected", "device_captured_rejected"
    else:
        raise ValueError("action must be approve | remap | reject | not_in_figma")
    cap.reviewed_by, cap.reviewed_at, cap.review_note = actor, _utcnow(), note or cap.review_note
    if cap.qa_clarification_id and action in {"approve", "reject"}:
        q = db.get(QAClarification, cap.qa_clarification_id)
        if q and q.project_id == project_id and q.status == "open":
            q.status, q.answer = "approved", f"{action}:{cap.approved_screen_id or ''}"
            q.approved_by, q.approved_at = actor, _utcnow()
    linked = link_approved_capture(db, project_id, cap.id) if action == "approve" else {"created": 0}
    db.flush()
    return {"capture": serialize_capture(cap), "linked": linked}


def _superseding_locator(db: Session, project_id: int, figma_node: str | None, screen_id: int | None,
                         platform: str) -> Locator | None:
    if not figma_node:
        return None
    return db.scalar(select(Locator).where(
        Locator.project_id == project_id, Locator.platform == platform,
        Locator.figma_element_node_id == figma_node, Locator.source.in_(SUPERSEDING_SOURCES)).limit(1))


def link_approved_capture(db: Session, project_id: int, capture_id: int, *, platform: str = "android") -> dict[str, int]:
    """Create device_captured Locator rows for an APPROVED capture (skips elements Figma/dev already cover)."""
    cap = scoped_capture(db, project_id, capture_id)
    if cap.review_status != "approved":
        raise ValueError("Only QA-approved captures can be linked to locators")
    sc = db.get(Screen, cap.approved_screen_id) if cap.approved_screen_id else None
    created = superseded = 0
    for e in db.scalars(select(DeviceCapturedElement).where(DeviceCapturedElement.capture_id == cap.id,
                                                            DeviceCapturedElement.status == "approved")).all():
        if e.locator_strategy not in ALLOWED_STRATEGIES or not e.locator_value:
            continue
        fig = db.get(Element, e.figma_element_id) if e.figma_element_id else None
        if _superseding_locator(db, project_id, fig.figma_component_node if fig else None, cap.approved_screen_id, platform):
            e.status = "superseded_by_figma"
            superseded += 1
            continue
        case_id = f"FIGMA-SCREEN-{sc.id}" if sc else f"DEVICE-CAPTURE-{cap.id}"
        key = f"device:{e.locator_strategy}:{e.locator_value}"[:256]
        loc = db.scalar(select(Locator).where(Locator.project_id == project_id, Locator.case_id == case_id,
                                              Locator.element_key == key, Locator.platform == platform))
        if loc and loc.source != SOURCE:
            e.status = "superseded_by_figma"
            superseded += 1
            continue
        if not loc:
            loc = Locator(project_id=project_id, case_id=case_id, element_key=key, platform=platform)
            db.add(loc)
            created += 1
        loc.strategy, loc.value = e.locator_strategy, e.locator_value
        loc.screen_id = sc.id if sc else None
        loc.screen_state = sc.name if sc else cap.screen_label
        loc.observed_content = e.content_desc or e.text
        loc.xml_evidence = (cap.page_source_path or "")[:512]
        loc.verification_status, loc.provenance_status, loc.source = STATUS_APPROVED, PROV_APPROVED, SOURCE
        loc.figma_screen_node_id = sc.figma_node_id if sc else None
        loc.figma_element_node_id = fig.figma_component_node if fig else None
        loc.figma_element_name = fig.name if fig else None
        loc.notes = _dumps({"label": LABEL, "capture_id": cap.id, "device_serial": cap.device_serial,
                            "device_model": cap.device_model, "app_package": cap.app_package,
                            "app_version": cap.app_version, "captured_at": cap.captured_at,
                            "capture_method": cap.capture_method, "os_owned": e.os_owned,
                            "approved_by": cap.reviewed_by})
        db.flush()
        e.locator_id = loc.id
    return {"created": created, "superseded": superseded}


def supersede_device_locators(db: Session, project_id: int, *, platform: str = "android") -> int:
    """Figma (or developer-provided) locators win: retire device_captured rows for the same Figma element."""
    n = 0
    for loc in db.scalars(select(Locator).where(Locator.project_id == project_id, Locator.platform == platform,
                                                Locator.source == SOURCE,
                                                Locator.provenance_status == PROV_APPROVED)).all():
        if _superseding_locator(db, project_id, loc.figma_element_node_id, loc.screen_id, platform):
            loc.provenance_status, loc.verification_status = PROV_SUPERSEDED, "superseded"
            n += 1
    return n


def device_locator_issue(loc: Locator) -> str | None:
    """Readiness rule for device_captured rows: only QA-approved, non-superseded, stable strategies."""
    if loc.source != SOURCE:
        return None
    if (loc.strategy or "").upper() not in ALLOWED_STRATEGIES:
        return f"Device-captured locator '{loc.element_key}' uses disallowed strategy '{loc.strategy}' (stable native attributes only)."
    if loc.provenance_status != PROV_APPROVED or (loc.verification_status or "").lower() not in {STATUS_APPROVED, "verified"}:
        return (f"Device-captured locator '{loc.element_key}' is not QA-approved "
                f"(provenance={loc.provenance_status}, status={loc.verification_status}).")
    return None


def serialize_capture(cap: DeviceCapture, *, with_elements: bool = False, db: Session | None = None) -> dict[str, Any]:
    out = {
        "id": cap.id, "capture_key": cap.capture_key, "label": LABEL, "source": SOURCE,
        "screen_label": cap.screen_label, "kind": cap.kind, "activity": cap.activity,
        "app_package": cap.app_package, "window_package": cap.window_package, "app_version": cap.app_version,
        "device_serial": cap.device_serial, "device_model": cap.device_model, "capture_method": cap.capture_method,
        "captured_at": cap.captured_at, "page_source_path": cap.page_source_path,
        "screenshot_path": cap.screenshot_path, "counts": _loads(cap.counts_json, {}),
        "gaps": _loads(cap.gaps_json, []), "partial": cap.partial, "os_owned": cap.os_owned,
        "suggested_screen_id": cap.suggested_screen_id, "mapping_confidence": cap.mapping_confidence,
        "mapping_status": cap.mapping_status, "candidates": _loads(cap.mapping_candidates_json, []),
        "element_match": _loads(cap.element_match_json, {}),
        "qa_clarification_id": cap.qa_clarification_id,
        "question_id": f"QA-{cap.qa_clarification_id:04d}" if cap.qa_clarification_id else None,
        "review_status": cap.review_status, "approved_screen_id": cap.approved_screen_id,
        "reviewed_by": cap.reviewed_by, "reviewed_at": cap.reviewed_at,
    }
    if with_elements and db is not None:
        out["elements"] = [{
            "id": e.id, "node_index": e.node_index, "class": e.class_name, "package": e.package,
            "resource_id": e.resource_id, "content_desc": e.content_desc, "text": e.text, "bounds": e.bounds,
            "clickable": e.clickable, "scroll_pos": e.scroll_pos, "locator_strategy": e.locator_strategy,
            "locator_value": e.locator_value, "stability": e.stability, "os_owned": e.os_owned,
            "figma_element_id": e.figma_element_id, "match_status": e.match_status, "status": e.status,
            "locator_id": e.locator_id,
        } for e in db.scalars(select(DeviceCapturedElement).where(DeviceCapturedElement.capture_id == cap.id)
                              .order_by(DeviceCapturedElement.node_index)).all()]
    return out
