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
_CODE_IN_TEXT_RE = re.compile(r"\b([A-Z]{2,3}_\d{2}[A-Z](?:\.\d+)?)\b")
_SVG_NUM_PAIR_RE = re.compile(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")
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
) -> tuple[dict[str, Any] | None, list[str]]:
    """Find the page/parent owning target_node_id and relevant sibling node IDs (Gaps & Questions, Notes, etc.)."""
    owning_canvas: dict[str, Any] | None = None
    parent_container: dict[str, Any] | None = None

    def _walk(node: dict[str, Any], canvas: dict[str, Any] | None, parent: dict[str, Any] | None) -> bool:
        nonlocal owning_canvas, parent_container
        nid = normalize_figma_node_id(node.get("id"))
        cur_canvas = node if node.get("type") == "CANVAS" else canvas
        if nid == target_node_id:
            owning_canvas = cur_canvas
            parent_container = parent
            return True
        for child in node.get("children") or []:
            if isinstance(child, dict) and _walk(child, cur_canvas, node):
                return True
        return False

    if not _walk(document, None, None):
        return None, [target_node_id]

    relevant_ids: list[str] = [target_node_id]
    containers = [c for c in (parent_container, owning_canvas) if isinstance(c, dict)]
    for container in containers:
        for sib in container.get("children") or []:
            if not isinstance(sib, dict):
                continue
            sid = normalize_figma_node_id(sib.get("id"))
            if not sid or sid in relevant_ids:
                continue
            sname = str(sib.get("name") or "").strip()
            if sname and _QA_NODE_NAME_RE.search(sname):
                relevant_ids.append(sid)
    return owning_canvas, relevant_ids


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
        # Shallow depth=3 discovery on the file to find adjacent Gaps & Questions / QA sibling nodes
        # on the same page/parent without downloading full trees of unrelated pages.
        fetch_ids = [node_id]
        canvas_name = "DFD"
        canvas_id = "0:1"
        try:
            shallow_resp = client.request(
                "GET",
                f"/files/{file_key}",
                params={"depth": 3},
                db=db,
                project_id=project.id,
            )
            if shallow_resp.status_code == 200 and isinstance(shallow_resp.json_data, dict):
                shallow_doc = shallow_resp.json_data.get("document")
                if isinstance(shallow_doc, dict):
                    owning_canvas, discovered = _find_node_and_siblings(shallow_doc, node_id)
                    fetch_ids = discovered
                    if isinstance(owning_canvas, dict):
                        canvas_name = str(owning_canvas.get("name") or canvas_name)
                        canvas_id = str(owning_canvas.get("id") or canvas_id)
        except Exception:
            fetch_ids = [node_id]

        set_dfd_fetch_progress(
            project.id,
            status="running",
            stage="downloading",
            label=f"Downloading {len(fetch_ids)} Figma DFD / QA node(s)…",
            percent=45,
            file_key=file_key,
            scope_node_id=node_id,
        )
        resp = client.request(
            "GET",
            f"/files/{file_key}/nodes",
            params={"ids": ",".join(fetch_ids)},
            db=db,
            project_id=project.id,
        )
        data = _check_figma_http(resp, label="DFD node")
        set_dfd_fetch_progress(
            project.id,
            status="running",
            stage="downloaded",
            label="Downloaded Figma DFD & sibling nodes",
            percent=60,
            file_key=file_key,
            scope_node_id=node_id,
            bytes_received=len(getattr(resp, "content", b"") or b""),
        )
        nodes = data.get("nodes") or {}

        subtrees: list[dict[str, Any]] = []
        primary_found = False
        for fid in fetch_ids:
            entry = nodes.get(fid) or nodes.get(fid.replace(":", "-")) or {}
            st = entry.get("document") if isinstance(entry, dict) else None
            if isinstance(st, dict):
                subtrees.append(st)
                if fid == node_id:
                    primary_found = True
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
            "version": data.get("version"),
            "lastModified": data.get("lastModified"),
            "document": document,
        }
    else:
        set_dfd_fetch_progress(
            project.id,
            status="running",
            stage="downloading",
            label="Downloading Figma DFD file…",
            percent=45,
            file_key=file_key,
            scope_node_id=None,
        )
        resp = client.request(
            "GET",
            f"/files/{file_key}",
            db=db,
            project_id=project.id,
        )
        data = _check_figma_http(resp, label="DFD file")
        set_dfd_fetch_progress(
            project.id,
            status="running",
            stage="downloaded",
            label="Downloaded Figma DFD file",
            percent=60,
            file_key=file_key,
            scope_node_id=None,
            bytes_received=len(getattr(resp, "content", b"") or b""),
        )
        if not isinstance(data.get("document"), dict):
            raise DfdValidationError("Figma response did not contain a valid document tree.")
        rest_payload = data
        fetch_ids = []

    return {
        "file_key": file_key,
        "node_id": node_id,
        "fetched_node_ids": fetch_ids,
        "rest_payload": rest_payload,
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
                    pending_q["answer"] = line
                    pending_q["note_type"] = "qa_pair"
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


def _endpoints_from_vector(node: dict[str, Any]) -> tuple[tuple[float, float], tuple[float, float]] | None:
    box = _box_of(node)
    # Check vectorPaths / strokeGeometry for explicit start -> end coordinates in node local space
    for key in ("vectorPaths", "strokeGeometry", "fillGeometry"):
        paths = node.get(key)
        if isinstance(paths, list) and paths:
            p0 = paths[0]
            data = p0.get("data") if isinstance(p0, dict) else None
            if isinstance(data, str):
                nums = [float(x) for x in _SVG_NUM_PAIR_RE.findall(data)]
                if len(nums) >= 4:
                    ox = box["x"] if box else 0.0
                    oy = box["y"] if box else 0.0
                    return (ox + nums[0], oy + nums[1]), (ox + nums[-2], oy + nums[-1])
    if box is None:
        return None
    if box["w"] >= box["h"]:
        cy = box["y"] + box["h"] / 2.0
        return (box["x"], cy), (box["x"] + box["w"], cy)
    cx = box["x"] + box["w"] / 2.0
    return (cx, box["y"]), (cx, box["y"] + box["h"])


def _extract_visual_dfd_graph(
    document: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract visual screen boxes, arrows (solid vs dashed), and labels from DFD Figma frames."""
    screen_nodes: list[dict[str, Any]] = []
    screen_by_id: dict[str, dict[str, Any]] = {}
    arrows: list[dict[str, Any]] = []
    free_texts: list[dict[str, Any]] = []

    def _collect(node: dict[str, Any], *, inside_screen: bool = False) -> None:
        if node.get("visible") is False:
            return
        name = str(node.get("name") or "").strip()
        if name and (_QA_NODE_NAME_RE.search(name) or _LEGEND_NAME_RE.search(name)):
            return
        nid = normalize_figma_node_id(node.get("id")) or str(node.get("id") or "")
        ntype = str(node.get("type") or "")
        box = _box_of(node)

        if not inside_screen and ntype in {"FRAME", "GROUP", "COMPONENT", "INSTANCE", "RECTANGLE", "SHAPE_WITH_TEXT"} and box:
            joined = _node_texts_joined(node)
            codes = _CODE_IN_TEXT_RE.findall(f"{name} {joined}")
            is_special = bool(_SPECIAL_STATE_RE.search(joined) or _SPECIAL_STATE_RE.search(name))
            # Screen/state box in a visual DFD diagram
            if (codes or is_special) and box["w"] >= 60 and box["h"] >= 24 and len(codes) <= 2:
                label = joined or name
                if codes and codes[0] not in label:
                    label = f"{codes[0]} {label}".strip()
                entry = {
                    "id": nid,
                    "name": label[:240],
                    "screen_code": codes[0] if codes else None,
                    "box": box,
                    "is_special": is_special,
                }
                screen_nodes.append(entry)
                screen_by_id[nid] = entry
                return

        if _is_arrow_like(node):
            arrows.append(node)
            return

        if ntype == "TEXT" and not inside_screen and box:
            txt = str(node.get("characters") or "").strip()
            if txt and not _SPECIAL_STATE_RE.fullmatch(txt):
                free_texts.append({"id": nid, "text": re.sub(r"\s+", " ", txt).strip(), "box": box})
            return

        for ch in node.get("children") or []:
            if isinstance(ch, dict):
                _collect(ch, inside_screen=inside_screen)

    _collect(document, inside_screen=False)

    if not screen_nodes or not arrows:
        return screen_nodes, []

    used_texts: set[int] = set()
    edges: list[dict[str, Any]] = []

    def _nearest_screen(pt: tuple[float, float], *, max_dist: float = 160.0) -> dict[str, Any] | None:
        best: dict[str, Any] | None = None
        best_d = max_dist
        for sn in screen_nodes:
            d = _point_to_box_dist(pt[0], pt[1], sn["box"])
            if d < best_d:
                best_d = d
                best = sn
        return best

    for arrow in arrows:
        dashed = _has_dashed_stroke(arrow)
        classification = "inferred" if dashed else "documented"
        src_scr: dict[str, Any] | None = None
        dst_scr: dict[str, Any] | None = None
        label_txt: str | None = None

        if arrow.get("type") == "CONNECTOR":
            cs = arrow.get("connectorStart") or {}
            ce = arrow.get("connectorEnd") or {}
            s_id = normalize_figma_node_id(cs.get("endpointNodeId"))
            d_id = normalize_figma_node_id(ce.get("endpointNodeId"))
            src_scr = screen_by_id.get(s_id or "")
            dst_scr = screen_by_id.get(d_id or "")
            if isinstance(arrow.get("characters"), str) and arrow["characters"].strip():
                label_txt = re.sub(r"\s+", " ", arrow["characters"]).strip()

        if src_scr is None or dst_scr is None:
            pts = _endpoints_from_vector(arrow)
            if pts:
                p_start, p_end = pts
                src_scr = src_scr or _nearest_screen(p_start)
                dst_scr = dst_scr or _nearest_screen(p_end)

        if src_scr is None and dst_scr is None:
            continue
        if src_scr and dst_scr and src_scr["id"] == dst_scr["id"]:
            # Only keep self-loop if explicitly labeled
            pass

        if not label_txt:
            abox = _box_of(arrow)
            if abox:
                mx = abox["x"] + abox["w"] / 2.0
                my = abox["y"] + abox["h"] / 2.0
                best_idx: int | None = None
                best_d = 180.0
                for idx, ft in enumerate(free_texts):
                    if idx in used_texts:
                        continue
                    d = _point_to_box_dist(mx, my, ft["box"])
                    if d < best_d:
                        best_d = d
                        best_idx = idx
                if best_idx is not None:
                    used_texts.add(best_idx)
                    label_txt = free_texts[best_idx]["text"]

        if dst_scr is None or dst_scr.get("is_special"):
            classification = "unresolved"

        src_name = src_scr["name"] if src_scr else "UNRESOLVED_SOURCE"
        dst_name = dst_scr["name"] if dst_scr else "UNRESOLVED_DESTINATION"
        lbl = label_txt or "Navigate"
        edge_type = "alternative" if dashed else "navigation"
        if "auto" in lbl.lower():
            edge_type = "auto_transition"
        elif any(k in lbl.lower() for k in ("invalid", "error", "fail", "not tied")):
            edge_type = "error"

        edges.append(
            {
                "from": src_name,
                "to": dst_name,
                "from_node_id": src_scr["id"] if src_scr else None,
                "to_node_id": dst_scr["id"] if dst_scr else None,
                "label": lbl,
                "action": lbl,
                "type": edge_type,
                "dashed": dashed,
                "classification": classification,
                "evidence_source": f"figma_dfd_visual:{classification}",
            }
        )

    return screen_nodes, edges


def build_dfd_json_from_figma(
    rest_payload: dict[str, Any],
    *,
    file_key: str,
    node_id: str | None,
    figma_url: str,
) -> dict[str, Any]:
    """Convert fetched Figma DFD (prototype interactions + visual DFD geometry) into DFD JSON."""
    normalized = normalize_figma_rest_file(rest_payload, file_key=file_key)
    screens_raw = (normalized.get("analysis") or {}).get("screens") or normalized.get("screens") or []
    conns = (normalized.get("applicationFlow") or {}).get("connections") or []

    screen_by_id: dict[str, dict[str, Any]] = {
        str(s.get("id")): s for s in screens_raw if s.get("id")
    }
    screens_out: list[dict[str, Any]] = [
        {"name": str(s.get("name") or s.get("id")), "figma_node_id": str(s.get("id"))}
        for s in screens_raw
        if s.get("id") and s.get("name")
    ]
    seen_screen_names = {s["name"] for s in screens_out}

    edges_out: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, str, str, str, str]] = set()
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
        label = str(
            c.get("label")
            or c.get("transitionLabel")
            or c.get("triggerElementName")
            or (f"{trig_type} -> {act_type}".strip(" ->") if (trig_type or act_type) else "")
            or "Navigate"
        ).strip()
        dashed = bool(c.get("dashed") or c.get("alternative"))
        classification = "inferred" if dashed else "documented"
        edge_type = "alternative" if dashed else "navigation"
        if trig_type.upper() == "AFTER_TIMEOUT":
            edge_type = "auto_transition"
        elif c.get("condition"):
            edge_type = "conditional"
        elif "error" in dst_name.lower() or "fail" in label.lower():
            edge_type = "error"

        dedup_key = (src_name, dst_name, label, src_id, dst_id, edge_type)
        if dedup_key in seen_edges:
            continue
        seen_edges.add(dedup_key)

        edges_out.append(
            {
                "from": src_name,
                "to": dst_name,
                "from_node_id": src_id or None,
                "to_node_id": dst_id or None,
                "label": label,
                "action": act_type or label,
                "direction": c.get("direction"),
                "type": edge_type,
                "dashed": dashed,
                "classification": classification,
                "condition": c.get("condition"),
                "evidence_source": f"figma_dfd_url:{kind or 'connection'}",
            }
        )

    # Supplement with visual DFD geometry extraction (connectors, vector arrows, solid/dashed strokes, labels)
    visual_screens, visual_edges = _extract_visual_dfd_graph(rest_payload["document"])
    for vs in visual_screens:
        if vs["name"] not in seen_screen_names and not vs.get("is_special"):
            screens_out.append({"name": vs["name"], "figma_node_id": vs["id"]})
            seen_screen_names.add(vs["name"])
    for ve in visual_edges:
        dedup_key = (
            ve["from"],
            ve["to"],
            ve["label"],
            str(ve.get("from_node_id") or ""),
            str(ve.get("to_node_id") or ""),
            ve["type"],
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
                "type": "navigation",
                "dashed": False,
                "classification": "documented",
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
        "figma_url": canonical_url,
        "figma_file_key": file_key,
        "figma_node_id": node_id,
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
        dfd_json = build_dfd_json_from_figma(
            rest_payload,
            file_key=file_key,
            node_id=node_id,
            figma_url=figma_url.strip(),
        )

        set_dfd_fetch_progress(
            project.id,
            status="running",
            stage="persisting",
            label="Persisting DFD version & QA clarifications to SQLite…",
            percent=90,
            file_key=file_key,
            scope_node_id=node_id,
        )
        qa_summary = sync_qa_clarification_node_items(
            db, project, qa_items, file_key=file_key, actor=actor
        )
        raw_bytes = json.dumps(dfd_json, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        scope_suffix = f"_{node_id.replace(':', '-')}" if node_id else ""
        filename = f"figma_dfd_{file_key}{scope_suffix}.json"
        stored = store_dfd_upload(
            db,
            project,
            filename=filename,
            data=raw_bytes,
            actor=actor,
            document_name=document_name,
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
