"""Fetch visual DFD navigation & adjacent QA Clarification / Gaps & Questions nodes from a Figma URL.

Keeps existing Figma design fetching (`figma_client.fetch_figma_file`) completely
unchanged while reusing the universal Figma token and existing DFD pipeline.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import NavFlow, Project, QAClarification, Screen, TestCase
from app.services.dfd_canonical import (
    DFD_EXTRACTION_VERSION,
    _apply_rt,
    _compose_rt,
    associate_connector_labels,
    classify_dfd_box,
    classify_edge_type,
    extract_platform_tag,
    extract_screen_code,
    parse_canonical_action,
    resolve_connector_geometry,
)
from app.services.dfd_navigation import (
    _screen_code_token,
    normalize_screen_name,
    strip_screen_code_prefix,
)
from app.services.dfd_storage import DfdValidationError, store_dfd_upload
from app.services.figma_api_parse import (
    normalize_figma_node_id,
    normalize_figma_rest_file,
)
from app.services.figma_client import parse_figma_file_key, resolve_figma_token
from app.services.figma_rate_limit import FigmaHttpClient

_QA_NODE_NAME_RE = re.compile(
    r"(?:qa[\s_-]*clarification|clarification[s]?|qa[\s_-]*questions?|q\s*&\s*a|"
    r"open[\s_-]*questions?|gaps?\s*(?:&|and)?\s*questions?|frame\s*naming|"
    r"design\s*notes?|qa\s*notes?|requirements?)",
    re.IGNORECASE,
)
_LEGEND_NAME_RE = re.compile(r"\b(?:legend|key)\b", re.IGNORECASE)
_Q_PREFIX_RE = re.compile(r"^(?:q(?:\d+)?|question)\s*[:.\-]\s*(.+)$", re.IGNORECASE)
_A_PREFIX_RE = re.compile(r"^(?:a(?:\d+)?|answer|resolution|decision)\s*[:.\-]\s*(.+)$", re.IGNORECASE)
_NOTE_PREFIX_RE = re.compile(r"^(?:note|clarification|rule|info|decision)\s*[:.\-]\s*(.+)$", re.IGNORECASE)
_SCREEN_PREFIX_RE = re.compile(r"^(?:screen|page|flow)\s*[:.\-]\s*(.+)$", re.IGNORECASE)
_BULLET_PREFIX_RE = re.compile(r"^(?:[•●▪◦\-*]|\d+[.)])\s+(.+)$")
_NAMING_HEADING_RE = re.compile(r"(?:frame\s*naming|naming\s*(?:cleanup|correction|fixes?))", re.IGNORECASE)
_OPEN_Q_HEADING_RE = re.compile(r"(?:open\s*questions?|gaps?\s*(?:&|and)?\s*questions?|qa\s*questions?)", re.IGNORECASE)
_CONFLICT_HEADING_RE = re.compile(r"(?:conflicts?|discrepanc(?:y|ies)|mismatches?)", re.IGNORECASE)
_CODE_IN_TEXT_RE = re.compile(r"\b([A-Z]{2,4}_\d{2}[A-Z](?:\.\d+)?)\b")
_SPECIAL_STATE_RE = re.compile(r"\b(not\s*designed|end\s*state|exit|tbd|undesigned)\b", re.IGNORECASE)

_DFD_PROGRESS_LOCK = threading.Lock()
_DFD_PROGRESS: dict[int, dict[str, Any]] = {}
_DFD_ACTIVE_LOCKS: dict[int, threading.Lock] = {}
_DFD_ACTIVE_LOCKS_GUARD = threading.Lock()


def _project_fetch_lock(project_id: int) -> threading.Lock:
    with _DFD_ACTIVE_LOCKS_GUARD:
        lock = _DFD_ACTIVE_LOCKS.get(project_id)
        if lock is None:
            lock = threading.Lock()
            _DFD_ACTIVE_LOCKS[project_id] = lock
        return lock


def set_dfd_fetch_progress(
    project_id: int,
    *,
    status: str,
    stage: str,
    label: str,
    percent: int,
    detail: str | None = None,
    file_key: str | None = None,
    scope_node_id: str | None = None,
    bytes_received: int | None = None,
    started_at: float | None = None,
) -> dict[str, Any]:
    now = time.time()
    pct = max(0, min(100, int(percent)))
    with _DFD_PROGRESS_LOCK:
        prev = _DFD_PROGRESS.get(project_id) or {}
        eff_started = started_at if started_at is not None else (prev.get("_started_ts") if status == "running" else now)
        if eff_started is None:
            eff_started = now
        elapsed_s = max(0.0, now - float(eff_started))
        eta_seconds: int | None = None
        if status == "running" and 5 <= pct < 100 and elapsed_s >= 0.2:
            eta_seconds = max(1, int(round(elapsed_s * (100 - pct) / pct)))
        elif status == "completed":
            eta_seconds = 0
        entry = {
            "project_id": project_id,
            "status": status,  # idle | running | completed | failed
            "stage": stage,
            "label": label,
            "detail": detail,
            "percent": pct,
            "file_key": file_key if file_key is not None else prev.get("file_key"),
            "scope_node_id": scope_node_id if scope_node_id is not None else prev.get("scope_node_id"),
            "bytes_received": bytes_received if bytes_received is not None else prev.get("bytes_received"),
            "elapsed_ms": int(elapsed_s * 1000),
            "eta_seconds": eta_seconds,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "_started_ts": eff_started,
        }
        _DFD_PROGRESS[project_id] = entry
        return {k: v for k, v in entry.items() if not k.startswith("_")}


def get_dfd_fetch_progress(project_id: int) -> dict[str, Any]:
    with _DFD_PROGRESS_LOCK:
        entry = _DFD_PROGRESS.get(project_id)
        if not entry:
            return {
                "project_id": project_id,
                "status": "idle",
                "stage": "idle",
                "label": "Idle",
                "detail": None,
                "percent": 0,
                "file_key": None,
                "scope_node_id": None,
                "bytes_received": None,
                "elapsed_ms": 0,
                "eta_seconds": None,
                "updated_at": None,
            }
        now = time.time()
        out = {k: v for k, v in entry.items() if not k.startswith("_")}
        if entry.get("status") == "running" and entry.get("_started_ts"):
            elapsed_s = max(0.0, now - float(entry["_started_ts"]))
            out["elapsed_ms"] = int(elapsed_s * 1000)
            pct = int(out.get("percent") or 0)
            if 5 <= pct < 100 and elapsed_s >= 0.2:
                out["eta_seconds"] = max(1, int(round(elapsed_s * (100 - pct) / pct)))
        return out


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _dumps(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False)


def parse_figma_dfd_url(figma_url: str) -> tuple[str, str | None]:
    """Extract (file_key, optional normalized node_id) from design, file, proto, board, or Dev Mode URLs."""
    raw = (figma_url or "").strip()
    if not raw:
        raise DfdValidationError("Paste a Figma DFD file or node URL first.")
    file_key = parse_figma_file_key(raw)
    if not file_key or not re.fullmatch(r"[A-Za-z0-9]{10,128}", file_key):
        raise DfdValidationError("Invalid Figma URL or file key.")
    node_id: str | None = None
    parsed = urlparse(raw)
    qs = parse_qs(parsed.query)
    raw_node = qs.get("node-id", [None])[0] or qs.get("starting-point-node-id", [None])[0]
    if raw_node:
        decoded = unquote(str(raw_node)).strip()
        if not re.fullmatch(r"\d+[:-]\d+", decoded):
            raise DfdValidationError("Invalid Figma node-id in URL.")
        norm = decoded.replace("-", ":")
        if norm not in {"0:0", "0:1"}:
            node_id = norm
    return file_key, node_id


def _find_node_and_siblings(
    document: dict[str, Any], target_node_id: str
) -> tuple[dict[str, Any] | None, list[str], dict[str, Any]]:
    """Find the page/parent owning target_node_id, relevant sibling node IDs, and hierarchy metadata."""
    owning_canvas: dict[str, Any] | None = None
    parent_container: dict[str, Any] | None = None
    target_node_meta: dict[str, Any] | None = None

    def _walk(node: dict[str, Any], canvas: dict[str, Any] | None, parent: dict[str, Any] | None) -> bool:
        nonlocal owning_canvas, parent_container, target_node_meta
        nid = normalize_figma_node_id(node.get("id"))
        cur_canvas = node if node.get("type") == "CANVAS" else canvas
        if nid == target_node_id:
            owning_canvas = cur_canvas
            parent_container = parent
            target_node_meta = node
            return True
        for child in node.get("children") or []:
            if isinstance(child, dict) and _walk(child, cur_canvas, node):
                return True
        return False

    if not _walk(document, None, None):
        return None, [target_node_id], {"target_found_in_shallow_scan": False, "qa_siblings": []}

    relevant_ids: list[str] = [target_node_id]
    qa_siblings: list[dict[str, str]] = []
    containers = [c for c in (parent_container, owning_canvas) if isinstance(c, dict)]

    def _collect_qa_descendants(container: dict[str, Any], *, depth_left: int = 3) -> None:
        if depth_left < 0:
            return
        for sib in container.get("children") or []:
            if not isinstance(sib, dict):
                continue
            sid = normalize_figma_node_id(sib.get("id"))
            sname = str(sib.get("name") or "").strip()
            if sid and sid != target_node_id and sid not in relevant_ids and sname and _QA_NODE_NAME_RE.search(sname):
                relevant_ids.append(sid)
                qa_siblings.append({"id": sid, "name": sname})
                continue
            if depth_left > 0 and sib.get("type") in {"CANVAS", "SECTION", "GROUP", "FRAME"}:
                _collect_qa_descendants(sib, depth_left=depth_left - 1)

    for container in containers:
        _collect_qa_descendants(container, depth_left=2)

    meta = {
        "target_found_in_shallow_scan": True,
        "page_id": normalize_figma_node_id((owning_canvas or {}).get("id")) if isinstance(owning_canvas, dict) else None,
        "page_name": str((owning_canvas or {}).get("name") or "") if isinstance(owning_canvas, dict) else None,
        "node_name": str((target_node_meta or {}).get("name") or "") if isinstance(target_node_meta, dict) else None,
        "qa_siblings": qa_siblings,
    }
    return owning_canvas, relevant_ids, meta


def _check_figma_http(resp: Any, *, label: str) -> dict[str, Any]:
    if resp.status_code == 401:
        raise DfdValidationError(
            "Figma rejected the universal token (HTTP 401 — invalid or expired token)."
        )
    if resp.status_code == 403:
        raise DfdValidationError(
            "Figma denied access to this DFD file (HTTP 403 — universal token lacks file permission)."
        )
    if resp.status_code == 404:
        raise DfdValidationError(
            f"Figma {label} not found (HTTP 404 — check the URL and node-id)."
        )
    if resp.status_code == 429:
        raise DfdValidationError(
            "Figma API rate limit reached (HTTP 429). Wait for cooldown or upload a DFD export."
        )
    if resp.status_code != 200 or not isinstance(resp.json_data, dict):
        raise DfdValidationError(f"Figma API returned HTTP {resp.status_code} while fetching {label}.")
    return resp.json_data


def fetch_figma_dfd_document(
    db: Session,
    project: Project,
    *,
    figma_url: str,
) -> dict[str, Any]:
    """Fetch DFD node + relevant adjacent siblings (Gaps & Questions, Notes) using the universal token."""
    file_key, node_id = parse_figma_dfd_url(figma_url)
    token = resolve_figma_token(db, project.id)
    if not token:
        raise DfdValidationError(
            "No universal Figma token configured. Configure it in Figma & Flow (or set FIGMA_ACCESS_TOKEN) and retry."
        )

    client = FigmaHttpClient(token)
    discovery_warnings: list[str] = []
    source_meta: dict[str, Any] = {
        "figma_file_key": file_key,
        "figma_node_id": node_id,
        "extraction_version": DFD_EXTRACTION_VERSION,
        "geometry_requested": "paths",
    }
    fetch_timestamp = datetime.now(timezone.utc).isoformat()
    if node_id:
        set_dfd_fetch_progress(
            project.id,
            status="running",
            stage="discovering",
            label="Discovering DFD node & adjacent Gaps & Questions siblings…",
            percent=25,
            file_key=file_key,
            scope_node_id=node_id,
        )
        # Depth=4 discovery finds target nodes nested inside SECTION/GROUP frames as well as
        # adjacent Gaps & Questions / QA sibling nodes without downloading full file trees.
        fetch_ids = [node_id]
        canvas_name = "DFD"
        canvas_id = "0:1"
        try:
            shallow_resp = client.request(
                "GET",
                f"/files/{file_key}",
                params={"depth": 4},
                db=db,
                project_id=project.id,
            )
            if shallow_resp.status_code == 200 and isinstance(shallow_resp.json_data, dict):
                source_meta["figma_version"] = shallow_resp.json_data.get("version")
                source_meta["figma_last_modified"] = shallow_resp.json_data.get("lastModified")
                source_meta["figma_file_name"] = shallow_resp.json_data.get("name")
                shallow_doc = shallow_resp.json_data.get("document")
                if isinstance(shallow_doc, dict):
                    owning_canvas, discovered, disc_meta = _find_node_and_siblings(shallow_doc, node_id)
                    fetch_ids = discovered
                    source_meta.update({k: v for k, v in disc_meta.items() if v is not None})
                    if isinstance(owning_canvas, dict):
                        canvas_name = str(owning_canvas.get("name") or canvas_name)
                        canvas_id = str(owning_canvas.get("id") or canvas_id)
                        # If target had no QA siblings spotted at shallow depth, probe canvas children at depth=3
                        if not disc_meta.get("qa_siblings") and owning_canvas.get("id"):
                            try:
                                c_resp = client.request(
                                    "GET",
                                    f"/files/{file_key}/nodes",
                                    params={"ids": str(owning_canvas["id"]), "depth": 3},
                                    db=db,
                                    project_id=project.id,
                                )
                                if c_resp.status_code == 200 and isinstance(c_resp.json_data, dict):
                                    c_node = ((c_resp.json_data.get("nodes") or {}).get(str(owning_canvas["id"])) or {}).get("document")
                                    if isinstance(c_node, dict):
                                        _, c_discovered, c_meta = _find_node_and_siblings({"id": "0:0", "type": "DOCUMENT", "children": [c_node]}, node_id)
                                        for fid in c_discovered:
                                            if fid not in fetch_ids:
                                                fetch_ids.append(fid)
                                        if c_meta.get("qa_siblings"):
                                            source_meta["qa_siblings"] = c_meta["qa_siblings"]
                            except Exception as exc:
                                discovery_warnings.append(f"Canvas QA sibling lookup warning: {exc}")
            elif shallow_resp.status_code >= 400:
                discovery_warnings.append(
                    f"Sibling discovery returned HTTP {shallow_resp.status_code}; fetched scoped DFD node directly."
                )
        except Exception as exc:
            fetch_ids = [node_id]
            discovery_warnings.append(f"Sibling discovery failed ({exc}); fetched scoped DFD node directly.")

        set_dfd_fetch_progress(
            project.id,
            status="running",
            stage="downloading",
            label=f"Downloading {len(fetch_ids)} Figma DFD / QA node(s) with vector path geometry…",
            percent=45,
            file_key=file_key,
            scope_node_id=node_id,
        )
        resp = client.request(
            "GET",
            f"/files/{file_key}/nodes",
            params={"ids": ",".join(fetch_ids), "geometry": "paths"},
            db=db,
            project_id=project.id,
        )
        data = _check_figma_http(resp, label="DFD node")
        raw_rest_bytes = getattr(resp, "content", None) or json.dumps(data, ensure_ascii=False).encode("utf-8")
        set_dfd_fetch_progress(
            project.id,
            status="running",
            stage="downloaded",
            label="Downloaded Figma DFD & sibling nodes with geometry=paths",
            percent=60,
            file_key=file_key,
            scope_node_id=node_id,
            bytes_received=len(raw_rest_bytes),
        )
        nodes = data.get("nodes") or {}
        if data.get("version") and not source_meta.get("figma_version"):
            source_meta["figma_version"] = data.get("version")
        if data.get("lastModified") and not source_meta.get("figma_last_modified"):
            source_meta["figma_last_modified"] = data.get("lastModified")
        if data.get("name") and not source_meta.get("figma_file_name"):
            source_meta["figma_file_name"] = data.get("name")

        subtrees: list[dict[str, Any]] = []
        primary_found = False
        for fid in fetch_ids:
            entry = nodes.get(fid) or nodes.get(fid.replace(":", "-")) or {}
            st = entry.get("document") if isinstance(entry, dict) else None
            if isinstance(st, dict):
                subtrees.append(st)
                if fid == node_id:
                    primary_found = True
                    source_meta["node_name"] = str(st.get("name") or source_meta.get("node_name") or "")
        if not primary_found or not subtrees:
            raise DfdValidationError(
                f"Selected Figma DFD node {node_id} was not returned by Figma."
            )

        if len(subtrees) == 1 and subtrees[0].get("type") == "DOCUMENT":
            document = subtrees[0]
        elif all(st.get("type") == "CANVAS" for st in subtrees):
            document = {"id": "0:0", "type": "DOCUMENT", "children": subtrees}
        else:
            canvas_children: list[dict[str, Any]] = []
            for st in subtrees:
                if st.get("type") == "CANVAS":
                    canvas_children.extend([c for c in (st.get("children") or []) if isinstance(c, dict)])
                else:
                    canvas_children.append(st)
            document = {
                "id": "0:0",
                "type": "DOCUMENT",
                "children": [
                    {
                        "id": canvas_id,
                        "type": "CANVAS",
                        "name": canvas_name,
                        "children": canvas_children,
                    }
                ],
            }
        rest_payload = {
            "name": data.get("name") or subtrees[0].get("name") or f"DFD {file_key}",
            "version": data.get("version") or source_meta.get("figma_version"),
            "lastModified": data.get("lastModified") or source_meta.get("figma_last_modified"),
            "document": document,
        }
        raw_evidence_payload = {
            "source_metadata": {**source_meta, "fetched_at": fetch_timestamp},
            "fetched_node_ids": fetch_ids,
            "raw_nodes_response": data,
        }
        raw_content_digest_obj: Any = {"fetched_node_ids": fetch_ids, "raw_nodes_response": data}
    else:
        set_dfd_fetch_progress(
            project.id,
            status="running",
            stage="downloading",
            label="Downloading Figma DFD file with vector path geometry…",
            percent=45,
            file_key=file_key,
            scope_node_id=None,
        )
        resp = client.request(
            "GET",
            f"/files/{file_key}",
            params={"geometry": "paths"},
            db=db,
            project_id=project.id,
        )
        data = _check_figma_http(resp, label="DFD file")
        raw_rest_bytes = getattr(resp, "content", None) or json.dumps(data, ensure_ascii=False).encode("utf-8")
        set_dfd_fetch_progress(
            project.id,
            status="running",
            stage="downloaded",
            label="Downloaded Figma DFD file",
            percent=60,
            file_key=file_key,
            scope_node_id=None,
            bytes_received=len(raw_rest_bytes),
        )
        if not isinstance(data.get("document"), dict):
            raise DfdValidationError("Figma response did not contain a valid document tree.")
        source_meta["figma_version"] = data.get("version")
        source_meta["figma_last_modified"] = data.get("lastModified")
        source_meta["figma_file_name"] = data.get("name")
        rest_payload = data
        fetch_ids = []
        raw_evidence_payload = {"source_metadata": {**source_meta, "fetched_at": fetch_timestamp}, "fetched_node_ids": [], "raw_file_response": data}
        raw_content_digest_obj = {"fetched_node_ids": [], "raw_file_response": data}

    source_meta["discovery_warnings"] = discovery_warnings
    raw_content_bytes = json.dumps(raw_content_digest_obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
    source_meta["raw_sha256"] = hashlib.sha256(raw_content_bytes).hexdigest()
    raw_bytes = json.dumps(raw_evidence_payload, ensure_ascii=False).encode("utf-8")

    return {
        "file_key": file_key,
        "node_id": node_id,
        "fetched_node_ids": fetch_ids,
        "rest_payload": rest_payload,
        "source_metadata": source_meta,
        "fetch_timestamp": fetch_timestamp,
        "raw_evidence_bytes": raw_bytes,
    }


def _node_sort_key(node: dict[str, Any], idx: int) -> tuple[float, float, int]:
    box = node.get("absoluteBoundingBox") or {}
    y = float(box.get("y") or 0.0)
    x = float(box.get("x") or 0.0)
    return (round(y / 40.0), x, idx)


def _collect_text_blocks(node: dict[str, Any], out: list[dict[str, Any]]) -> None:
    if node.get("visible") is False:
        return
    ntype = str(node.get("type") or "")
    chars = str(node.get("characters") or "").strip()
    if ntype in {"TEXT", "STICKY", "SHAPE_WITH_TEXT"} and chars:
        out.append(
            {
                "node_id": normalize_figma_node_id(node.get("id")) or str(node.get("id") or ""),
                "name": str(node.get("name") or "").strip(),
                "text": chars,
                "type": ntype,
            }
        )
    children = [c for c in (node.get("children") or []) if isinstance(c, dict)]
    for idx, child in sorted(enumerate(children), key=lambda pair: _node_sort_key(pair[1], pair[0])):
        _collect_text_blocks(child, out)


def _find_qa_clarification_nodes(node: dict[str, Any], out: list[dict[str, Any]]) -> None:
    if node.get("visible") is False:
        return
    name = str(node.get("name") or "").strip()
    if name and _QA_NODE_NAME_RE.search(name):
        out.append(node)
        return
    for child in node.get("children") or []:
        if isinstance(child, dict):
            _find_qa_clarification_nodes(child, out)


def extract_qa_clarification_items(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Deterministically extract open questions, Q&A pairs, notes, conflicts, and naming corrections."""
    qa_nodes: list[dict[str, Any]] = []
    _find_qa_clarification_nodes(document, qa_nodes)
    if not qa_nodes:
        return []

    items: list[dict[str, Any]] = []
    seen_norm: set[str] = set()

    def _add_item(
        *,
        question: str,
        answer: str | None,
        note_type: str,
        category: str,
        node_id: str,
        node_name: str,
        screen_hint: str | None,
    ) -> None:
        q_clean = re.sub(r"\s+", " ", question).strip()
        if not q_clean or len(q_clean) < 4:
            return
        if _QA_NODE_NAME_RE.fullmatch(q_clean):
            return
        norm = q_clean.lower()
        if norm in seen_norm:
            return
        seen_norm.add(norm)
        codes = _CODE_IN_TEXT_RE.findall(q_clean)
        eff_hint = screen_hint or (codes[0] if codes else None)
        items.append(
            {
                "question": q_clean,
                "answer": re.sub(r"\s+", " ", answer).strip() if answer else None,
                "note_type": note_type,
                "category": category,
                "figma_node_id": node_id,
                "node_name": node_name,
                "screen_hint": eff_hint,
                "screen_codes": list(dict.fromkeys(codes)),
            }
        )

    for qa_node in qa_nodes:
        blocks: list[dict[str, Any]] = []
        _collect_text_blocks(qa_node, blocks)
        pending_q: dict[str, Any] | None = None
        current_screen_hint: str | None = None
        section_kind = "open_question"  # open_question | naming_correction | conflict | note

        for blk in blocks:
            lines = [ln.strip() for ln in blk["text"].splitlines() if ln.strip()]
            bname = blk["name"] or str(qa_node.get("name") or "Gaps & questions")
            for line in lines:
                # Section headings inside Gaps & Questions / QA Clarifications
                if _NAMING_HEADING_RE.search(line) and not _BULLET_PREFIX_RE.match(line):
                    if pending_q is not None:
                        _add_item(**pending_q)
                        pending_q = None
                    section_kind = "naming_correction"
                    continue
                if _OPEN_Q_HEADING_RE.search(line) and not _BULLET_PREFIX_RE.match(line):
                    if pending_q is not None:
                        _add_item(**pending_q)
                        pending_q = None
                    section_kind = "open_question"
                    continue
                if _CONFLICT_HEADING_RE.search(line) and not _BULLET_PREFIX_RE.match(line) and len(line) < 60:
                    if pending_q is not None:
                        _add_item(**pending_q)
                        pending_q = None
                    section_kind = "conflict"
                    continue

                m_scr = _SCREEN_PREFIX_RE.match(line)
                if m_scr:
                    current_screen_hint = m_scr.group(1).strip()
                    continue

                m_q = _Q_PREFIX_RE.match(line)
                if m_q:
                    if pending_q is not None:
                        _add_item(**pending_q)
                    pending_q = {
                        "question": m_q.group(1),
                        "answer": None,
                        "note_type": "question",
                        "category": "navigation",
                        "node_id": blk["node_id"],
                        "node_name": bname,
                        "screen_hint": current_screen_hint,
                    }
                    continue

                m_a = _A_PREFIX_RE.match(line)
                if m_a and pending_q is not None:
                    pending_q["answer"] = m_a.group(1)
                    pending_q["note_type"] = "qa_pair"
                    _add_item(**pending_q)
                    pending_q = None
                    continue

                m_note = _NOTE_PREFIX_RE.match(line)
                if m_note:
                    if pending_q is not None:
                        _add_item(**pending_q)
                        pending_q = None
                    note_txt = m_note.group(1)
                    _add_item(
                        question=note_txt,
                        answer=note_txt,
                        note_type="clarification_note",
                        category="business_logic",
                        node_id=blk["node_id"],
                        node_name=bname,
                        screen_hint=current_screen_hint,
                    )
                    continue

                m_bul = _BULLET_PREFIX_RE.match(line)
                if m_bul:
                    if pending_q is not None:
                        _add_item(**pending_q)
                        pending_q = None
                    bul_txt = m_bul.group(1).strip()
                    if section_kind == "naming_correction":
                        _add_item(
                            question=f"Frame naming correction: {bul_txt}",
                            answer=None,
                            note_type="naming_correction",
                            category="naming_correction",
                            node_id=blk["node_id"],
                            node_name=bname,
                            screen_hint=current_screen_hint,
                        )
                    elif section_kind == "conflict":
                        _add_item(
                            question=bul_txt,
                            answer=None,
                            note_type="conflict",
                            category="conflict",
                            node_id=blk["node_id"],
                            node_name=bname,
                            screen_hint=current_screen_hint,
                        )
                    else:
                        _add_item(
                            question=bul_txt,
                            answer=None,
                            note_type="open_question",
                            category="navigation",
                            node_id=blk["node_id"],
                            node_name=bname,
                            screen_hint=current_screen_hint,
                        )
                    continue

                if line.endswith("?"):
                    if pending_q is not None:
                        _add_item(**pending_q)
                    pending_q = {
                        "question": line,
                        "answer": None,
                        "note_type": "open_question",
                        "category": "navigation",
                        "node_id": blk["node_id"],
                        "node_name": bname,
                        "screen_hint": current_screen_hint,
                    }
                    continue

                if pending_q is not None and pending_q["answer"] is None:
                    # Only treat a subsequent unprefixed line as an answer outside open-question/naming sections
                    if pending_q.get("note_type") == "question" and section_kind not in ("open_question", "naming_correction"):
                        pending_q["answer"] = line
                        pending_q["note_type"] = "qa_pair"
                        _add_item(**pending_q)
                        pending_q = None
                    else:
                        _add_item(**pending_q)
                        pending_q = None

        if pending_q is not None:
            _add_item(**pending_q)

    return items


# ---------------------------------------------------------------------------
# Visual DFD geometry + connector extraction (solid vs dashed, direction, labels)
# ---------------------------------------------------------------------------


def _box_of(node: dict[str, Any]) -> dict[str, float] | None:
    b = node.get("absoluteBoundingBox")
    if isinstance(b, dict) and all(k in b for k in ("x", "y", "width", "height")):
        try:
            return {
                "x": float(b["x"]),
                "y": float(b["y"]),
                "w": float(b["width"]),
                "h": float(b["height"]),
            }
        except (TypeError, ValueError):
            return None
    return None


def _point_to_box_dist(px: float, py: float, box: dict[str, float]) -> float:
    dx = max(box["x"] - px, 0.0, px - (box["x"] + box["w"]))
    dy = max(box["y"] - py, 0.0, py - (box["y"] + box["h"]))
    return math.hypot(dx, dy)


def _node_texts_joined(node: dict[str, Any]) -> str:
    parts: list[str] = []

    def _walk(n: dict[str, Any]) -> None:
        if n.get("visible") is False:
            return
        if n.get("type") in {"TEXT", "STICKY", "SHAPE_WITH_TEXT"}:
            c = str(n.get("characters") or "").strip()
            if c:
                parts.append(c)
        for ch in n.get("children") or []:
            if isinstance(ch, dict):
                _walk(ch)

    _walk(node)
    return re.sub(r"\s+", " ", " ".join(parts)).strip()


def _has_dashed_stroke(node: dict[str, Any]) -> bool:
    if node.get("strokeDashes"):
        return True
    for ch in node.get("children") or []:
        if isinstance(ch, dict) and _has_dashed_stroke(ch):
            return True
    return False


def _is_arrow_like(node: dict[str, Any]) -> bool:
    ntype = str(node.get("type") or "")
    name = str(node.get("name") or "").lower()
    if ntype in {"CONNECTOR", "LINE"}:
        return True
    if ntype == "VECTOR":
        # Vectors inside a DFD that are not tiny icons inside a screen box
        box = _box_of(node)
        if box and (box["w"] >= 20 or box["h"] >= 20):
            return True
    if ntype in {"GROUP", "FRAME"} and any(k in name for k in ("arrow", "connector", "edge", "line")):
        # Container frames (e.g. User Flow) have nested FRAME/TEXT screen children; arrows only wrap VECTOR/LINE.
        children = [c for c in (node.get("children") or []) if isinstance(c, dict)]
        if not any(c.get("type") in {"FRAME", "SECTION"} for c in children):
            return True
    return False


def _endpoints_from_vector(
    node: dict[str, Any], *, frame_transform: list[list[float]] | None = None
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """Resolve tail -> tip endpoints using geometric/vector arrowhead topology only (never bbox orientation)."""
    geom = resolve_connector_geometry(node, frame_transform=frame_transform)
    if geom.get("resolved") and geom.get("tail") and geom.get("tip"):
        return geom["tail"], geom["tip"]
    return None


def _extract_visual_dfd_graph_canonical(
    document: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Extract semantically classified DFD boxes, directed connectors, labels, and diagnostics."""
    screen_nodes: list[dict[str, Any]] = []
    screen_by_id: dict[str, dict[str, Any]] = {}
    raw_connectors: list[dict[str, Any]] = []
    label_candidates: list[dict[str, Any]] = []
    container_titles: set[str] = set()

    def _collect(
        node: dict[str, Any],
        *,
        inside_screen: bool = False,
        parent_rt: list[list[float]] | None = None,
        root_origin_applied: bool = False,
    ) -> None:
        if node.get("visible") is False:
            return
        name = str(node.get("name") or "").strip()
        if name and (_QA_NODE_NAME_RE.search(name) or _LEGEND_NAME_RE.search(name)):
            return
        nid = normalize_figma_node_id(node.get("id")) or str(node.get("id") or "")
        ntype = str(node.get("type") or "")
        box = _box_of(node)

        node_rt = node.get("relativeTransform")
        if ntype in {"DOCUMENT", "CANVAS"}:
            cur_rt = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]
        elif not root_origin_applied and ntype == "FRAME" and box:
            cur_rt = [[1.0, 0.0, float(box["x"])], [0.0, 1.0, float(box["y"])]]
            root_origin_applied = True
        elif parent_rt is not None and isinstance(node_rt, list) and len(node_rt) >= 2:
            cur_rt = _compose_rt(parent_rt, node_rt)
        else:
            cur_rt = parent_rt

        if (
            not inside_screen
            and ntype in {"FRAME", "GROUP"}
            and name.lower().startswith("label /")
            and box
        ):
            lbl_txt = _node_texts_joined(node)
            if lbl_txt:
                label_candidates.append(
                    {"id": nid, "name": name, "text": lbl_txt, "box": box, "kind": "label_frame"}
                )
            return

        if not inside_screen and ntype in {"FRAME", "GROUP", "COMPONENT", "INSTANCE", "RECTANGLE", "SHAPE_WITH_TEXT", "SECTION"} and box:
            children = [c for c in (node.get("children") or []) if isinstance(c, dict)]
            box_children = [
                c for c in children
                if c.get("type") in {"FRAME", "COMPONENT", "INSTANCE", "SECTION"}
                and not str(c.get("name") or "").lower().startswith("label /")
                and str(c.get("name") or "").strip().lower() != "legend"
                and not _QA_NODE_NAME_RE.search(str(c.get("name") or ""))
            ]
            has_child_boxes = len(box_children) >= 2 or any(
                extract_screen_code(c.get("name"))
                or _SPECIAL_STATE_RE.search(str(c.get("name") or ""))
                or extract_screen_code(_node_texts_joined(c))
                for c in box_children
            )
            own_text = _node_texts_joined(node) if not has_child_boxes else ""
            box_cls = classify_dfd_box(
                name=name,
                joined_text=own_text,
                node_type=ntype,
                has_child_boxes=has_child_boxes,
            )
            kind = box_cls["kind"]
            if kind in ("legend", "qa_note"):
                return
            if kind == "diagram_container" and name:
                # Strip prefix like "Group / Sign Up" -> "sign up" so its canvas header TEXT isn't mistaken for an arrow label
                stripped_hdr = re.sub(r"^(?:group|section|container|cluster|flow\s*group)\s*/\s*", "", name, flags=re.IGNORECASE).strip().lower()
                if stripped_hdr:
                    container_titles.add(stripped_hdr)
            if box_cls["is_screen_candidate"] and box["w"] >= 50 and box["h"] >= 22:
                label = own_text or name
                code = box_cls.get("screen_code")
                if code and code not in label:
                    label = f"{code} {label}".strip()
                if code and len(name) > len(label) and code in name:
                    label = name
                entry = {
                    "id": nid,
                    "name": label[:240],
                    "raw_name": name[:240],
                    "screen_code": code,
                    "box": box,
                    "box_kind": kind,
                    "platform": box_cls.get("platform") or "unknown",
                    "is_special": bool(box_cls.get("is_special")),
                }
                screen_nodes.append(entry)
                screen_by_id[nid] = entry
                return

        if _is_arrow_like(node):
            raw_connectors.append({"node": node, "parent_rt": parent_rt})
            return

        if ntype in {"TEXT", "STICKY", "SHAPE_WITH_TEXT"} and not inside_screen and box:
            txt = str(node.get("characters") or "").strip()
            clean_txt = re.sub(r"\s+", " ", txt).strip()
            if clean_txt and not _SPECIAL_STATE_RE.fullmatch(clean_txt) and clean_txt.lower() not in container_titles:
                # Also skip full-canvas subtitle/banner lines (>= 900px wide or diagram header title)
                if box["w"] < 650:
                    label_candidates.append(
                        {
                            "id": nid,
                            "name": name,
                            "text": clean_txt,
                            "box": box,
                            "kind": "free_text",
                        }
                    )
            return

        for ch in node.get("children") or []:
            if isinstance(ch, dict):
                _collect(
                    ch,
                    inside_screen=inside_screen,
                    parent_rt=cur_rt,
                    root_origin_applied=root_origin_applied,
                )

    _collect(document, inside_screen=False, parent_rt=None, root_origin_applied=False)

    diag: dict[str, Any] = {
        "screen_boxes_found": len(screen_nodes),
        "application_screens": sum(1 for s in screen_nodes if not s.get("is_special")),
        "decision_nodes": sum(1 for s in screen_nodes if s.get("box_kind") == "decision_node"),
        "error_states": sum(1 for s in screen_nodes if s.get("box_kind") == "error_state"),
        "end_states": sum(1 for s in screen_nodes if s.get("box_kind") == "end_state"),
        "not_designed_states": sum(1 for s in screen_nodes if s.get("box_kind") == "not_designed"),
        "connectors_found": len(raw_connectors),
        "resolved_transitions": 0,
        "unresolved_directions": 0,
        "unresolved_labels": 0,
        "unresolved_endpoints": 0,
        "bidirectional_connectors": 0,
        "platform_branches": 0,
        "conditional_branches": 0,
        "documented_transitions": 0,
        "inferred_transitions": 0,
    }

    if not screen_nodes or not raw_connectors:
        return screen_nodes, [], diag

    def _nearest_screen(pt: tuple[float, float], *, max_dist: float = 160.0) -> tuple[dict[str, Any] | None, float | None]:
        best: dict[str, Any] | None = None
        best_d = max_dist
        for sn in screen_nodes:
            d = _point_to_box_dist(pt[0], pt[1], sn["box"])
            if d < best_d:
                best_d = d
                best = sn
        return best, (round(best_d, 2) if best is not None else None)

    prepared: list[dict[str, Any]] = []
    for item in raw_connectors:
        arrow = item["node"]
        parent_rt = item["parent_rt"]
        aid = normalize_figma_node_id(arrow.get("id")) or str(arrow.get("id") or "")
        dashed = _has_dashed_stroke(arrow)
        geom = resolve_connector_geometry(arrow, frame_transform=parent_rt)

        explicit_lbl = None
        if arrow.get("type") == "CONNECTOR" and isinstance(arrow.get("characters"), str) and arrow["characters"].strip():
            explicit_lbl = re.sub(r"\s+", " ", arrow["characters"]).strip()
        elif arrow.get("type") in {"GROUP", "FRAME"}:
            child_txt = _node_texts_joined(arrow)
            if child_txt:
                explicit_lbl = child_txt

        if not geom.get("resolved") and arrow.get("type") in {"GROUP", "FRAME"}:
            for ch in arrow.get("children") or []:
                if isinstance(ch, dict) and ch.get("type") in {"VECTOR", "LINE", "CONNECTOR"}:
                    ch_geom = resolve_connector_geometry(ch, frame_transform=parent_rt)
                    if ch_geom.get("resolved") or (ch_geom.get("polyline_pts") and not geom.get("polyline_pts")):
                        geom = ch_geom
                        break

        src_scr: dict[str, Any] | None = None
        dst_scr: dict[str, Any] | None = None
        tail_dist: float | None = None
        tip_dist: float | None = None

        if geom.get("from_endpoint_id") or geom.get("to_endpoint_id"):
            src_scr = screen_by_id.get(str(geom.get("from_endpoint_id") or ""))
            dst_scr = screen_by_id.get(str(geom.get("to_endpoint_id") or ""))
            if src_scr is not None:
                tail_dist = 0.0
            if dst_scr is not None:
                tip_dist = 0.0
        elif geom.get("resolved") and geom.get("tail") and geom.get("tip"):
            src_scr, tail_dist = _nearest_screen(geom["tail"])
            dst_scr, tip_dist = _nearest_screen(geom["tip"])

        prepared.append(
            {
                "id": aid,
                "name": str(arrow.get("name") or "").strip(),
                "node": arrow,
                "box": _box_of(arrow),
                "dashed": dashed,
                "geom": geom,
                "polyline_pts": geom.get("polyline_pts") or [],
                "polyline_segs": geom.get("polyline_segs"),
                "explicit_label": explicit_lbl,
                "src_scr": src_scr,
                "dst_scr": dst_scr,
                "tail_dist": tail_dist,
                "tip_dist": tip_dist,
            }
        )

    label_matches = associate_connector_labels(prepared, label_candidates)
    edges: list[dict[str, Any]] = []

    for ci, item in enumerate(prepared):
        geom = item["geom"]
        dashed = bool(item["dashed"])
        src_scr = item["src_scr"]
        dst_scr = item["dst_scr"]
        lmatch = label_matches.get(ci) or {}
        raw_lbl = str(lmatch.get("label") or "").strip()

        direction_resolved = bool(geom.get("resolved"))
        dir_mode = str(geom.get("mode") or "unresolved")
        if dir_mode == "bidirectional":
            diag["bidirectional_connectors"] += 1

        if not direction_resolved and item["box"] is not None:
            pts = item["polyline_pts"] or [(item["box"]["x"], item["box"]["y"])]
            any_near = any(_nearest_screen(pt)[0] is not None for pt in (pts[0], pts[-1]))
            if not any_near:
                continue

        if direction_resolved and src_scr is None and dst_scr is None:
            continue

        src_name = src_scr["name"] if src_scr else "UNRESOLVED_SOURCE"
        dst_name = dst_scr["name"] if dst_scr else "UNRESOLVED_DESTINATION"

        canon = parse_canonical_action(
            label=raw_lbl,
            trigger_type="AFTER_TIMEOUT" if "after_timeout" in str(item["name"]).lower() else None,
            dashed=dashed,
            target_name=dst_name if dst_scr else "",
            source_name=src_name if src_scr else "",
        )

        sem_status = canon["semantic_resolution_status"]
        if not direction_resolved:
            sem_status = "unresolved_direction"
            diag["unresolved_directions"] += 1
        elif src_scr is None or dst_scr is None:
            sem_status = "unresolved_endpoints"
            diag["unresolved_endpoints"] += 1
        elif sem_status == "unresolved_label":
            diag["unresolved_labels"] += 1
        elif not dst_scr.get("is_special") and not src_scr.get("is_special"):
            diag["resolved_transitions"] += 1

        classification = "inferred" if dashed else "documented"
        if sem_status != "resolved" or dst_scr is None or dst_scr.get("is_special") or src_scr is None:
            classification = "unresolved"

        if dashed:
            diag["inferred_transitions"] += 1
        else:
            diag["documented_transitions"] += 1
        if canon["platform"] in ("android", "ios"):
            diag["platform_branches"] += 1
        if canon.get("condition"):
            diag["conditional_branches"] += 1

        edge_type = classify_edge_type(
            dashed=dashed,
            action=canon["action"],
            outcome=canon["outcome"],
            condition=canon.get("condition"),
            is_automatic=bool(canon.get("is_automatic")),
        )

        evidence = {
            "connector_node_id": item["id"],
            "connector_name": item["name"],
            "connector_bbox": item["box"],
            "direction_resolution": dir_mode,
            "tail_point": list(geom["tail"]) if geom.get("tail") else None,
            "tip_point": list(geom["tip"]) if geom.get("tip") else None,
            "tail_dist_px": item["tail_dist"],
            "tip_dist_px": item["tip_dist"],
            "source_box_node_id": src_scr["id"] if src_scr else None,
            "target_box_node_id": dst_scr["id"] if dst_scr else None,
            "source_box_kind": src_scr.get("box_kind") if src_scr else None,
            "target_box_kind": dst_scr.get("box_kind") if dst_scr else None,
            "label_node_id": lmatch.get("label_node_id"),
            "label_source": lmatch.get("label_source"),
            "label_distance_px": lmatch.get("distance_px"),
            "dashed": dashed,
        }

        edges.append(
            {
                "from": src_name,
                "to": dst_name,
                "source_code": (src_scr or {}).get("screen_code") or extract_screen_code(src_name),
                "target_code": (dst_scr or {}).get("screen_code") or extract_screen_code(dst_name),
                "from_node_id": src_scr["id"] if src_scr else None,
                "to_node_id": dst_scr["id"] if dst_scr else None,
                "connector_node_id": item["id"],
                "label": canon["label"],
                "action": canon["action"],
                "direction": canon["direction"],
                "platform": canon["platform"],
                "condition": canon["condition"],
                "outcome": canon["outcome"],
                "is_automatic": canon["is_automatic"],
                "type": edge_type,
                "dashed": dashed,
                "documentation_status": canon["documentation_status"],
                "classification": classification,
                "direction_resolution": dir_mode,
                "semantic_resolution_status": sem_status,
                "evidence_source": f"figma_dfd_visual:{classification}",
                "evidence": evidence,
            }
        )

    return screen_nodes, edges, diag


def _extract_visual_dfd_graph(
    document: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Backwards-compatible 2-tuple wrapper returning (screen_nodes, canonical_edges)."""
    screen_nodes, edges, _ = _extract_visual_dfd_graph_canonical(document)
    return screen_nodes, edges


def build_dfd_json_from_figma(
    rest_payload: dict[str, Any],
    *,
    file_key: str,
    node_id: str | None,
    figma_url: str,
    source_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Convert fetched Figma DFD (prototype interactions + visual DFD geometry) into canonical DFD JSON."""
    normalized = normalize_figma_rest_file(rest_payload, file_key=file_key)
    screens_raw = (normalized.get("analysis") or {}).get("screens") or normalized.get("screens") or []
    conns = (normalized.get("applicationFlow") or {}).get("connections") or []

    screen_by_id: dict[str, dict[str, Any]] = {
        str(s.get("id")): s for s in screens_raw if s.get("id")
    }
    screens_out: list[dict[str, Any]] = [
        {
            "name": str(s.get("name") or s.get("id")),
            "figma_node_id": str(s.get("id")),
            "screen_code": extract_screen_code(s.get("name")),
            "platform": extract_platform_tag(s.get("name")),
            "box_kind": "application_screen",
        }
        for s in screens_raw
        if s.get("id") and s.get("name")
    ]
    seen_screen_names = {s["name"] for s in screens_out}

    edges_out: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, str, str, str, str, str]] = set()
    start_screens: list[str] = []

    for c in conns:
        kind = str(c.get("kind") or "")
        if kind == "flow_starting_point":
            sid = str(c.get("sourceScreenId") or "")
            sname = (screen_by_id.get(sid) or {}).get("name") or c.get("name")
            if sname:
                start_screens.append(str(sname))
            continue

        src_id = str(c.get("sourceScreenId") or c.get("fromScreenId") or "")
        dst_id = str(c.get("destinationScreenId") or c.get("toScreenId") or "")
        src_name = str(
            (screen_by_id.get(src_id) or {}).get("name")
            or c.get("sourceName")
            or c.get("fromName")
            or ""
        ).strip()
        dst_name = str(
            (screen_by_id.get(dst_id) or {}).get("name")
            or c.get("destinationName")
            or c.get("toName")
            or ""
        ).strip()
        if not src_name or not dst_name:
            continue

        trig = c.get("trigger") if isinstance(c.get("trigger"), dict) else {}
        act = c.get("action") if isinstance(c.get("action"), dict) else {}
        trig_type = str(trig.get("type") or c.get("trigger") or "").strip()
        act_type = str(act.get("type") or c.get("actionType") or "").strip()
        raw_lbl = str(
            c.get("label")
            or c.get("transitionLabel")
            or c.get("triggerElementName")
            or (f"{trig_type} -> {act_type}".strip(" ->") if (trig_type or act_type) else "")
        ).strip()
        dashed = bool(c.get("dashed") or c.get("alternative"))
        canon = parse_canonical_action(
            label=raw_lbl,
            raw_action=act_type or c.get("actionType"),
            raw_direction=c.get("direction"),
            raw_condition=c.get("condition"),
            trigger_type=trig_type,
            dashed=dashed,
            target_name=dst_name,
            source_name=src_name,
        )
        classification = "inferred" if dashed else "documented"
        edge_type = classify_edge_type(
            dashed=dashed,
            action=canon["action"],
            outcome=canon["outcome"],
            condition=canon.get("condition"),
            is_automatic=bool(canon.get("is_automatic")),
        )
        conn_id = str(c.get("connectorId") or c.get("triggerElementId") or "")
        dedup_key = (src_name, dst_name, canon["label"], src_id, dst_id, edge_type, conn_id)
        if dedup_key in seen_edges:
            continue
        seen_edges.add(dedup_key)

        edges_out.append(
            {
                "from": src_name,
                "to": dst_name,
                "source_code": extract_screen_code(src_name),
                "target_code": extract_screen_code(dst_name),
                "from_node_id": src_id or None,
                "to_node_id": dst_id or None,
                "connector_node_id": conn_id or None,
                "label": canon["label"],
                "action": canon["action"],
                "direction": canon["direction"],
                "platform": canon["platform"],
                "condition": canon["condition"],
                "outcome": canon["outcome"],
                "is_automatic": canon["is_automatic"],
                "type": edge_type,
                "dashed": dashed,
                "documentation_status": canon["documentation_status"],
                "classification": classification,
                "direction_resolution": "prototype_connection",
                "semantic_resolution_status": canon["semantic_resolution_status"],
                "evidence_source": f"figma_dfd_url:{kind or 'connection'}",
                "evidence": {
                    "connector_node_id": conn_id or None,
                    "trigger_type": trig_type,
                    "trigger_element_id": c.get("triggerElementId"),
                    "dashed": dashed,
                },
            }
        )

    visual_screens, visual_edges, visual_diag = _extract_visual_dfd_graph_canonical(rest_payload["document"])
    decision_nodes: dict[str, dict[str, Any]] = {}
    external_nodes: dict[str, dict[str, Any]] = {}
    for vs in visual_screens:
        bkind = vs.get("box_kind")
        if bkind == "decision_node":
            decision_nodes[vs["name"]] = {"figma_node_id": vs["id"], "kind": bkind}
        elif bkind in ("not_designed", "end_state"):
            external_nodes[vs["name"]] = {"figma_node_id": vs["id"], "kind": bkind}
        if vs["name"] not in seen_screen_names and not vs.get("is_special"):
            screens_out.append(
                {
                    "name": vs["name"],
                    "figma_node_id": vs["id"],
                    "screen_code": vs.get("screen_code"),
                    "platform": vs.get("platform") or "unknown",
                    "box_kind": bkind or "application_screen",
                }
            )
            seen_screen_names.add(vs["name"])
    for ve in visual_edges:
        dedup_key = (
            ve["from"],
            ve["to"],
            ve["label"],
            str(ve.get("from_node_id") or ""),
            str(ve.get("to_node_id") or ""),
            ve["type"],
            str(ve.get("connector_node_id") or ""),
        )
        if dedup_key not in seen_edges:
            seen_edges.add(dedup_key)
            edges_out.append(ve)

    for sname in start_screens:
        edges_out.insert(
            0,
            {
                "from": "START",
                "to": sname,
                "label": "App Launch",
                "action": "launch",
                "platform": "shared",
                "outcome": "positive",
                "type": "navigation",
                "dashed": False,
                "documentation_status": "documented",
                "classification": "documented",
                "direction_resolution": "flow_starting_point",
                "semantic_resolution_status": "resolved",
                "evidence_source": "figma_dfd_url:flowStartingPoints",
            },
        )

    if not edges_out:
        raise DfdValidationError(
            "No DFD navigation connections or visual routes were found at the provided Figma URL. "
            "If the diagram is a flattened image/PDF, upload an SVG/draw.io/JSON export or PNG image."
        )

    canonical_url = f"https://www.figma.com/design/{file_key}" + (
        f"?node-id={node_id.replace(':', '-')}" if node_id else ""
    )
    return {
        "source": "figma_dfd_url",
        "extraction_version": DFD_EXTRACTION_VERSION,
        "figma_url": canonical_url,
        "figma_file_key": file_key,
        "figma_node_id": node_id,
        "source_metadata": source_metadata or {},
        "diagnostics": visual_diag,
        "decision_nodes": decision_nodes,
        "external_nodes": external_nodes,
        "screens": screens_out,
        "edges": edges_out,
    }


def _match_screen_for_qa(
    screens: list[Screen],
    *,
    hint: str | None,
    node_id: str | None,
) -> Screen | None:
    if node_id:
        for s in screens:
            if s.figma_node_id == node_id:
                return s
    if not hint:
        return None
    hint_code = _screen_code_token(hint)
    if hint_code:
        for s in screens:
            if _screen_code_token(s.screen_code) == hint_code or _screen_code_token(s.name) == hint_code:
                return s
    norm_hint = normalize_screen_name(strip_screen_code_prefix(hint))
    for s in screens:
        if normalize_screen_name(s.name) == normalize_screen_name(hint) or (
            norm_hint and normalize_screen_name(strip_screen_code_prefix(s.name)) == norm_hint
        ):
            return s
    return None


def sync_qa_clarification_node_items(
    db: Session,
    project: Project,
    qa_items: list[dict[str, Any]],
    *,
    file_key: str,
    actor: str,
) -> dict[str, int]:
    """Upsert QA Clarification / Gaps & Questions items without duplicating or overwriting existing approvals."""
    if not qa_items:
        return {"extracted": 0, "created": 0, "updated_from_doc": 0, "preserved": 0, "naming_corrections": 0}

    screens = list(db.scalars(select(Screen).where(Screen.project_id == project.id)).all())
    nav_flows = list(db.scalars(select(NavFlow).where(NavFlow.project_id == project.id)).all())
    test_cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project.id)).all())

    existing_rows = list(
        db.scalars(select(QAClarification).where(QAClarification.project_id == project.id)).all()
    )
    by_key = {r.question_key: r for r in existing_rows}
    by_norm_q = {re.sub(r"\s+", " ", (r.question or "")).strip().lower(): r for r in existing_rows}

    created = 0
    updated_from_doc = 0
    preserved = 0
    naming_corrections = 0
    now = _utcnow()

    for item in qa_items:
        q_text = item["question"]
        norm_q = q_text.lower()
        q_key = f"dfd_qa_node:{file_key}:{hashlib.sha1(norm_q.encode('utf-8')).hexdigest()[:16]}"
        matched_screen = _match_screen_for_qa(
            screens,
            hint=item.get("screen_hint"),
            node_id=item.get("figma_node_id"),
        )
        matched_sids: set[int] = set()
        if matched_screen:
            matched_sids.add(matched_screen.id)
        for code in item.get("screen_codes") or []:
            ms = _match_screen_for_qa(screens, hint=code, node_id=None)
            if ms:
                matched_sids.add(ms.id)

        impacted = {
            "nav_flow_ids": sorted(
                nf.id for nf in nav_flows if nf.from_screen_id in matched_sids or nf.to_screen_id in matched_sids
            ),
            "case_ids": sorted(tc.id for tc in test_cases if tc.screen_id in matched_sids),
            "script_ids": [],
        }

        if item.get("category") == "naming_correction":
            naming_corrections += 1

        row = by_key.get(q_key) or by_norm_q.get(norm_q)
        doc_answer = item.get("answer")

        if row is not None:
            # Preserve approved answers and any manual QA answer/history.
            if row.status == "approved" or (row.answer or "").strip():
                preserved += 1
                continue
            if doc_answer:
                meta = _loads(row.answer_meta_json, {})
                meta.update(
                    {
                        "resolution_source": "DFD QA Clarification Node",
                        "auto_resolved": True,
                        "figma_file_key": file_key,
                        "figma_node_id": item.get("figma_node_id"),
                    }
                )
                row.answer = doc_answer
                row.status = "approved"
                row.approved_by = actor
                row.approved_at = now
                row.answer_meta_json = _dumps(meta)
                hist = _loads(row.history_json, [])
                hist.append(
                    {
                        "at": now.isoformat(),
                        "action": "resolved_from_dfd_qa_node",
                        "actor": actor,
                        "detail": f"Documented answer imported from Figma DFD QA Clarification Node ({item.get('figma_node_id')})",
                    }
                )
                row.history_json = _dumps(hist)
                updated_from_doc += 1
            else:
                row.impacted_json = _dumps(impacted)
                preserved += 1
            continue

        is_resolved = bool(doc_answer)
        meta = (
            {
                "resolution_source": "DFD QA Clarification Node",
                "auto_resolved": True,
                "figma_file_key": file_key,
                "figma_node_id": item.get("figma_node_id"),
            }
            if is_resolved
            else {}
        )
        evidence = {
            "source": "figma_dfd_qa_node",
            "figma_file_key": file_key,
            "figma_node_id": item.get("figma_node_id"),
            "node_name": item.get("node_name"),
            "screen_hint": item.get("screen_hint"),
            "screen_codes": item.get("screen_codes") or [],
            "note_type": item.get("note_type"),
        }
        hist = [
            {
                "at": now.isoformat(),
                "action": "imported_from_dfd_qa_node",
                "actor": actor,
                "detail": f"Extracted from Figma DFD QA Clarification Node ({item.get('figma_node_id')})",
            }
        ]
        new_row = QAClarification(
            project_id=project.id,
            question_key=q_key,
            module=matched_screen.name if matched_screen else item.get("screen_hint"),
            screen_id=matched_screen.id if matched_screen else None,
            figma_node_id=item.get("figma_node_id"),
            category=str(item.get("category") or ("navigation" if item.get("screen_hint") else "business_logic")),
            question=q_text,
            reason=f"Extracted from Figma DFD node '{item.get('node_name')}' ({item.get('note_type')})",
            evidence_json=_dumps(evidence),
            options_json=_dumps([]),
            priority="medium",
            status="approved" if is_resolved else "open",
            answer=doc_answer if is_resolved else None,
            answer_meta_json=_dumps(meta),
            approved_by=actor if is_resolved else None,
            approved_at=now if is_resolved else None,
            impacted_json=_dumps(impacted),
            history_json=_dumps(hist),
        )
        db.add(new_row)
        by_key[q_key] = new_row
        by_norm_q[norm_q] = new_row
        created += 1

    db.commit()
    resolved_nav = _resolve_open_nav_from_qa_node(db, project.id, screens=screens, actor=actor)
    return {
        "extracted": len(qa_items),
        "created": created,
        "updated_from_doc": updated_from_doc,
        "preserved": preserved,
        "naming_corrections": naming_corrections,
        "nav_resolved_from_qa_node": resolved_nav,
    }


def _resolve_open_nav_from_qa_node(
    db: Session,
    project_id: int,
    *,
    screens: list[Screen],
    actor: str,
) -> int:
    """Use approved DFD QA Clarification Node answers to resolve matching open navigation questions."""
    from app.services.nav_flows import clarify_nav_flow

    qa_node_answers = [
        r
        for r in db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.question_key.like("dfd_qa_node:%"),
                QAClarification.status == "approved",
            )
        ).all()
        if (r.answer or "").strip() and r.screen_id is not None
    ]
    if not qa_node_answers:
        return 0

    open_nav = list(
        db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.status == "open",
                QAClarification.question_key.like("nav:unresolved:%"),
            )
        ).all()
    )
    if not open_nav:
        return 0

    resolved_count = 0
    now = _utcnow()
    for doc_q in qa_node_answers:
        dest_screen = _match_screen_for_qa(screens, hint=doc_q.answer, node_id=None)
        if dest_screen is None:
            continue
        for nav_q in open_nav:
            if nav_q.status != "open" or nav_q.screen_id != doc_q.screen_id:
                continue
            ev = _loads(nav_q.evidence_json, {})
            flow_id = ev.get("flow_id")
            if flow_id is None:
                continue
            try:
                clarify_nav_flow(
                    db,
                    project_id,
                    flow_id=int(flow_id),
                    to_screen_id=dest_screen.id,
                    from_screen_id=int(nav_q.screen_id),
                    trigger_locator=ev.get("locator_id"),
                    allow_same_screen=dest_screen.id == int(nav_q.screen_id),
                    user=actor,
                )
            except (LookupError, ValueError):
                continue
            meta = _loads(nav_q.answer_meta_json, {})
            meta.update(
                {
                    "to_screen_id": dest_screen.id,
                    "from_screen_id": nav_q.screen_id,
                    "resolution_source": "DFD QA Clarification Node",
                    "auto_resolved": True,
                    "source_qa_node_key": doc_q.question_key,
                }
            )
            nav_q.answer = dest_screen.name
            nav_q.status = "approved"
            nav_q.approved_by = actor
            nav_q.approved_at = now
            nav_q.answer_meta_json = _dumps(meta)
            hist = _loads(nav_q.history_json, [])
            hist.append(
                {
                    "at": now.isoformat(),
                    "action": "resolved_from_dfd_qa_node",
                    "actor": actor,
                    "detail": f"Resolved via DFD QA Clarification Node answer '{doc_q.answer}'",
                }
            )
            nav_q.history_json = _dumps(hist)
            resolved_count += 1
    if resolved_count:
        db.commit()
    return resolved_count


def _fetch_rendered_dfd_image(
    db: Session, project: Project, *, file_key: str, node_id: str
) -> bytes | None:
    """Task 11: Fetch rendered PNG of the DFD node ONLY when structured geometry has unresolved items."""
    token = resolve_figma_token(db, project.id)
    if not token:
        return None
    try:
        client = FigmaHttpClient(token)
        resp = client.request(
            "GET",
            f"/images/{file_key}",
            params={"ids": node_id, "scale": 2, "format": "png"},
            db=db,
            project_id=project.id,
        )
        if resp.status_code != 200 or not isinstance(resp.json_data, dict):
            return None
        img_url = (resp.json_data.get("images") or {}).get(node_id) or (resp.json_data.get("images") or {}).get(
            node_id.replace(":", "-")
        )
        if not img_url:
            return None
        import httpx

        with httpx.Client(timeout=30.0) as hc:
            img_resp = hc.get(str(img_url))
        if img_resp.status_code == 200 and img_resp.content:
            return img_resp.content
    except Exception:
        return None
    return None


def _persist_dfd_source_config(
    db: Session, project: Project, *, dfd_json: dict[str, Any], qa_summary: dict[str, Any], fetched_at: str | None = None
) -> None:
    """Persist independent DFD URL & revision metadata in AppConfig without touching Main Flows config."""
    from app.models import AppConfig

    src_meta = dfd_json.get("source_metadata") or {}
    payload = {
        "figma_url": dfd_json.get("figma_url"),
        "figma_file_key": dfd_json.get("figma_file_key"),
        "figma_node_id": dfd_json.get("figma_node_id"),
        "figma_file_name": src_meta.get("figma_file_name"),
        "page_id": src_meta.get("page_id"),
        "page_name": src_meta.get("page_name"),
        "node_name": src_meta.get("node_name"),
        "figma_version": src_meta.get("figma_version"),
        "figma_last_modified": src_meta.get("figma_last_modified"),
        "fetched_at": fetched_at or src_meta.get("fetched_at"),
        "extraction_version": dfd_json.get("extraction_version"),
        "diagnostics": dfd_json.get("diagnostics") or {},
        "qa_summary": qa_summary,
    }
    row = db.scalar(
        select(AppConfig).where(AppConfig.project_id == project.id, AppConfig.key == "dfd_figma_source")
    )
    val = json.dumps(payload, ensure_ascii=False)
    if row is None:
        db.add(AppConfig(project_id=project.id, key="dfd_figma_source", value=val))
    else:
        row.value = val
    db.commit()


def fetch_dfd_from_figma_url(
    db: Session,
    project: Project,
    *,
    figma_url: str,
    actor: str,
    document_name: str | None = None,
) -> dict[str, Any]:
    """Fetch DFD + adjacent Gaps & Questions / QA Clarification Node from Figma URL and store versioned DFD JSON."""
    lock = _project_fetch_lock(project.id)
    if not lock.acquire(blocking=False):
        raise DfdValidationError("A DFD fetch is already running for this project — wait for it to finish.")
    started_ts = time.time()
    try:
        file_key_preview, node_id_preview = parse_figma_dfd_url(figma_url)
        set_dfd_fetch_progress(
            project.id,
            status="running",
            stage="validating",
            label="Validating Figma DFD URL & universal token…",
            percent=10,
            file_key=file_key_preview,
            scope_node_id=node_id_preview,
            bytes_received=0,
            started_at=started_ts,
        )
        fetched = fetch_figma_dfd_document(db, project, figma_url=figma_url)
        file_key = fetched["file_key"]
        node_id = fetched["node_id"]
        rest_payload = fetched["rest_payload"]

        set_dfd_fetch_progress(
            project.id,
            status="running",
            stage="extracting",
            label="Extracting visual DFD screens, solid/dashed arrows & QA clarifications…",
            percent=75,
            file_key=file_key,
            scope_node_id=node_id,
        )
        qa_items = extract_qa_clarification_items(rest_payload["document"])
        source_meta = fetched.get("source_metadata") or {}
        dfd_json = build_dfd_json_from_figma(
            rest_payload,
            file_key=file_key,
            node_id=node_id,
            figma_url=figma_url.strip(),
            source_metadata=source_meta,
        )

        diag = dfd_json.get("diagnostics") or {}
        needs_visual_fallback = bool(
            (diag.get("unresolved_directions") or 0) > 0 or (diag.get("unresolved_labels") or 0) > 0
        )
        rendered_img_bytes: bytes | None = None
        if needs_visual_fallback and node_id:
            rendered_img_bytes = _fetch_rendered_dfd_image(db, project, file_key=file_key, node_id=node_id)

        set_dfd_fetch_progress(
            project.id,
            status="running",
            stage="persisting",
            label="Persisting DFD version, raw Figma evidence & QA clarifications to SQLite…",
            percent=90,
            file_key=file_key,
            scope_node_id=node_id,
        )
        qa_summary = sync_qa_clarification_node_items(
            db, project, qa_items, file_key=file_key, actor=actor
        )
        scope_suffix = f"_{node_id.replace(':', '-')}" if node_id else ""
        dfd_json["raw_evidence"] = {
            "raw_filename": f"raw_figma_dfd_{file_key}{scope_suffix}.json",
            "raw_sha256": source_meta.get("raw_sha256"),
            "rendered_image_filename": f"rendered_dfd_{file_key}{scope_suffix}.png" if rendered_img_bytes else None,
            "visual_fallback_triggered": needs_visual_fallback,
            "fetched_node_ids": fetched.get("fetched_node_ids") or [],
        }
        raw_bytes = json.dumps(dfd_json, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        filename = f"figma_dfd_{file_key}{scope_suffix}.json"
        stored = store_dfd_upload(
            db,
            project,
            filename=filename,
            data=raw_bytes,
            actor=actor,
            document_name=document_name,
        )
        try:
            from pathlib import Path

            v_dir = Path(stored["version"].storage_path).parent
            if fetched.get("raw_evidence_bytes"):
                (v_dir / dfd_json["raw_evidence"]["raw_filename"]).write_bytes(fetched["raw_evidence_bytes"])
            if rendered_img_bytes and dfd_json["raw_evidence"].get("rendered_image_filename"):
                (v_dir / dfd_json["raw_evidence"]["rendered_image_filename"]).write_bytes(rendered_img_bytes)
        except OSError:
            pass
        _persist_dfd_source_config(
            db, project, dfd_json=dfd_json, qa_summary=qa_summary, fetched_at=fetched.get("fetch_timestamp")
        )
        set_dfd_fetch_progress(
            project.id,
            status="completed",
            stage="completed",
            label=(
                f"DFD v{stored['version'].version_no} persisted "
                f"({len(dfd_json['edges'])} edges, {len(dfd_json['screens'])} screens, "
                f"{qa_summary.get('extracted', 0)} QA items)"
            ),
            percent=100,
            file_key=file_key,
            scope_node_id=node_id,
        )
        return {
            "version": stored["version"],
            "unchanged": stored["unchanged"],
            "file_key": file_key,
            "node_id": node_id,
            "fetched_node_ids": fetched.get("fetched_node_ids") or [],
            "source_metadata": source_meta,
            "diagnostics": diag,
            "edges_found": len(dfd_json["edges"]),
            "screens_found": len(dfd_json["screens"]),
            "qa_clarification_node": qa_summary,
        }
    except Exception as exc:
        set_dfd_fetch_progress(
            project.id,
            status="failed",
            stage="failed",
            label="DFD fetch failed",
            percent=get_dfd_fetch_progress(project.id).get("percent") or 10,
            detail=str(exc),
        )
        raise
    finally:
        lock.release()
