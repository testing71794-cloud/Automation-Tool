"""DFD navigation extraction — deterministic first; AI vision (Cursor primary, Gemini fallback via
``app.services.ai``) only for raster images / PDFs, cached by file hash.

* JSON navigation files, draw.io XML and SVG (text + connector/arrow geometry) are parsed
  deterministically (zero AI tokens).
* PNG/JPG/PDF: reuse a cached extraction for the same SHA-256 in this project, or an approved
  project DFD knowledge record for the same image bytes; only otherwise call Gemini.
* Extracted edges are stored with status ``extracted`` until QA approves the DFD.
* DFDs never produce locators — Figma is the exclusive locator source.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import math
import re
import urllib.parse
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import DfdNavigationEdge, DfdScreenMapping, DfdVersion, KnowledgeRecord
from app.services.dfd_storage import DfdValidationError, _local, safe_parse_xml

_PSEUDO_RE = re.compile(
    r"^\s*(start|begin|entry)\s*$|\blaunch(?:es)? (?:the )?app\b|\bapp launch\b|\bclean[\s-]*state\b|\bopen (?:the )?app\b",
    re.IGNORECASE,
)
_ERROR_RE = re.compile(
    r"\b(invalid|error|fail(?:ed|ure)?|incorrect|wrong|duplicate|denied|unsuccessful|no account found|already registered|stay(?:s)? on|remain(?:s)? on|show error)\b",
    re.IGNORECASE,
)
_AUTO_RE = re.compile(
    r"\b(auto(?:matic(?:ally)?)?|after\s+\d+\s*(?:ms|s|sec|seconds)?|timeout|timer|delay)\b"
    r"|\bsplash\s+(?:completes?|finishes?|ends?|loads?|auto[- ]?advances?)\b"
    r"|\bauto[- ]?advances?\b|\bautomatically\s+(?:advances?|transitions?|navigates?|redirects?)\b",
    re.IGNORECASE,
)
_ALT_RE = re.compile(r"\b(skip|alternative|alternate|optional)\b|\(dashed\)", re.IGNORECASE)
_COND_RE = re.compile(r"\b(if|when|unless|valid|first launch|returning|condition)\b|\?", re.IGNORECASE)
_NODE_ID_RE = re.compile(r"^\d+:\d+$")
_SWIPE_RE = re.compile(r"\bswipe\s*(left|right|up|down)?\b", re.IGNORECASE)
_TAP_RE = re.compile(
    r"\b(tap|click|press|button|link|next|skip|get started|log\s?in|log\s?out|sign\s?up|sign\s?in|"
    r"create|submit|continue|back|close|done|got it|ok|cancel|confirm|forgot password|"
    r"show password|hide password|toggle password|already have an account|don['\u2019]?t have an account|"
    r"terms|privacy|send recovery|resend|retry|dismiss|sign up later|apple|google|facebook)\b",
    re.IGNORECASE,
)
_INPUT_RE = re.compile(
    r"\b(focus|fill|enter|type|select|valid|correct|change|edit|clear|input|field|keyboard|"
    r"succeeds|success|failure|invalid|error|no account found|already registered|authorization)\b",
    re.IGNORECASE,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _clean_text(raw: Any) -> str:
    text = html.unescape(str(raw or ""))
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def is_pseudo_node(name: str) -> bool:
    return bool(_PSEUDO_RE.search(name or ""))


def classify_label(label: str | None, *, dashed: bool = False, self_loop: bool = False) -> dict[str, Any]:
    """Deterministic action / direction / branch classification of a connector label."""
    text = _clean_text(label)
    swipe = _SWIPE_RE.search(text)
    tap = _TAP_RE.search(text)
    direction = swipe.group(1).lower() if swipe and swipe.group(1) else None
    if _AUTO_RE.search(text):
        action = "auto"
    elif swipe and tap:
        action = "swipe_or_tap"
    elif swipe:
        action = "swipe"
    elif tap:
        action = "tap"
    elif _INPUT_RE.search(text):
        action = "input"
    else:
        action = "unspecified" if text else None
    if _ERROR_RE.search(text) or (self_loop and not text):
        edge_type, outcome = "error", "negative"
    elif action == "auto":
        edge_type, outcome = "auto_transition", "positive"
    elif dashed or _ALT_RE.search(text):
        edge_type, outcome = "alternative", "positive"
    elif _COND_RE.search(text):
        edge_type, outcome = "conditional", "positive"
    else:
        edge_type, outcome = "navigation", "positive"
    condition = text if edge_type in ("conditional", "error") else None
    return {"action": action, "direction": direction, "edge_type": edge_type, "outcome": outcome, "condition": condition}


def _finalize(
    nodes: list[str],
    raw_edges: list[dict[str, Any]],
    *,
    start: str | None,
    method: str,
    warnings: list[str],
    extra_pseudo: set[str] | None = None,
) -> dict[str, Any]:
    """Normalize raw (source, target, label, dashed) edges into canonical stored extraction structure."""
    from app.services.dfd_canonical import classify_edge_type, extract_screen_code, parse_canonical_action

    seen_nodes: list[str] = []
    for n in nodes + [e["source"] for e in raw_edges] + [e["target"] for e in raw_edges]:
        n = _clean_text(n)
        if n and n not in seen_nodes:
            seen_nodes.append(n)
    pseudo_set = {n for n in seen_nodes if is_pseudo_node(n)} | {n for n in (extra_pseudo or set()) if n}
    pseudo = [n for n in seen_nodes if n in pseudo_set]
    for p in sorted(pseudo_set):
        if p not in pseudo:
            pseudo.append(p)
    screens = [n for n in seen_nodes if n not in pseudo_set]
    edges: list[dict[str, Any]] = []
    for idx, e in enumerate(raw_edges):
        src, dst = _clean_text(e["source"]), _clean_text(e["target"])
        if not src or not dst:
            warnings.append(f"Edge #{idx + 1} skipped: missing source or destination.")
            continue
        label = _clean_text(e.get("label"))
        dashed = bool(e.get("dashed"))
        canon = parse_canonical_action(
            label=label,
            raw_action=e.get("action"),
            raw_direction=e.get("direction"),
            raw_condition=e.get("condition"),
            raw_outcome=e.get("outcome"),
            raw_platform=e.get("platform"),
            dashed=dashed,
            target_name=dst,
            source_name=src,
            target_box_kind=e.get("target_box_kind"),
            source_box_kind=e.get("source_box_kind"),
        )
        dashed = bool(dashed or canon.get("dashed"))
        resolved_action = canon["action"] if canon.get("override_raw_action") else (e.get("action") or canon["action"])
        cls = {
            "action": resolved_action,
            "semantic_role": canon.get("semantic_role") or "user_action",
            "direction": e.get("direction") or canon["direction"],
            "outcome": canon["outcome"] if canon.get("override_raw_action") else (e.get("outcome") or canon["outcome"]),
            "condition": canon["condition"] if (canon.get("override_raw_action") and canon.get("condition")) else (e.get("condition") if e.get("condition") is not None else canon["condition"]),
            "platform": e.get("platform") or canon["platform"],
            "is_automatic": bool(e.get("is_automatic") or canon["is_automatic"]),
            "dashed": dashed,
            "documentation_status": e.get("documentation_status") or canon["documentation_status"],
            "semantic_resolution_status": e.get("semantic_resolution_status") or canon["semantic_resolution_status"],
            "direction_resolution": e.get("direction_resolution") or "unknown",
        }
        cls["edge_type"] = e.get("edge_type") or classify_edge_type(
            dashed=dashed,
            action=str(cls["action"] or "action"),
            outcome=str(cls["outcome"] or "positive"),
            condition=cls.get("condition"),
            is_automatic=bool(cls.get("is_automatic")),
        )
        if cls["semantic_resolution_status"] == "unresolved_label" and src not in pseudo_set:
            warnings.append(f"Connector from '{src}' to '{dst}' has no action label — failed closed (QA required).")
        elif cls["semantic_resolution_status"] == "unresolved_direction":
            warnings.append(f"Connector '{label or e.get('connector_node_id') or idx + 1}' has unresolved arrow direction — visual fallback / QA required.")

        provenance_keys = (
            "from_node_id",
            "to_node_id",
            "connector_node_id",
            "source_code",
            "target_code",
            "evidence_source",
            "evidence",
        )
        provenance = {k: e[k] for k in provenance_keys if e.get(k) is not None}
        provenance.setdefault("source_code", extract_screen_code(src))
        provenance.setdefault("target_code", extract_screen_code(dst))
        edges.append(
            {
                "seq": len(edges) + 1,
                "source": src,
                "target": dst,
                "label": label or None,
                "is_start": src in pseudo_set and (is_pseudo_node(src) or src.lower() in {"start", "begin", "entry"}),
                **cls,
                **provenance,
            }
        )
    starting_point = _clean_text(start) if start else None
    if not starting_point:
        starts = [e["target"] for e in edges if e["is_start"] and e["target"] not in pseudo_set]
        if len(set(starts)) == 1:
            starting_point = starts[0]
        elif len(set(starts)) > 1:
            warnings.append(f"Multiple start targets in DFD ({', '.join(sorted(set(starts)))}) — QA must confirm.")
        else:
            incoming = {e["target"] for e in edges if e["source"] != e["target"]}
            roots = [s for s in screens if s not in incoming]
            if len(roots) == 1:
                starting_point = roots[0]
                warnings.append(f"Starting point inferred as the only screen without incoming edges: {roots[0]}.")
            else:
                warnings.append("No explicit starting point in DFD — QA must confirm the launch screen.")
    counts: dict[str, int] = {}
    for e in edges:
        counts[e["edge_type"]] = counts.get(e["edge_type"], 0) + 1
    return {
        "method": method,
        "starting_point": starting_point,
        "screens": screens,
        "pseudo_nodes": pseudo,
        "edges": edges,
        "counts_by_type": counts,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------


def parse_json_dfd(obj: Any) -> dict[str, Any]:
    warnings: list[str] = []
    if isinstance(obj, list):
        obj = {"edges": obj}
    if not isinstance(obj, dict):
        raise DfdValidationError("JSON navigation file must be an object or an edge list.")
    items = next((obj[k] for k in ("edges", "navigation", "transitions", "connections", "flows") if isinstance(obj.get(k), list)), None)
    if items is None:
        raise DfdValidationError("JSON navigation file needs an 'edges' (or navigation/transitions/connections) list.")
    raw: list[dict[str, Any]] = []
    node_ids: dict[str, str] = {}

    def _node_hint(name: Any, node_id: Any) -> None:
        name, node_id = _clean_text(name), str(node_id or "").strip()
        if name and node_id and _NODE_ID_RE.match(node_id):
            node_ids.setdefault(name, node_id)

    for item in items:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            raw.append({"source": item[0], "target": item[1], "label": item[2] if len(item) > 2 else None})
        elif isinstance(item, dict):
            src = item.get("from") or item.get("source") or item.get("source_screen") or item.get("from_screen")
            dst = item.get("to") or item.get("target") or item.get("destination") or item.get("destination_screen") or item.get("to_screen")
            _node_hint(src, item.get("from_node_id"))
            _node_hint(dst, item.get("to_node_id"))
            ev = item.get("evidence") if isinstance(item.get("evidence"), dict) else {}
            from_node, to_node = str(item.get("from_node_id") or "").strip(), str(item.get("to_node_id") or "").strip()
            raw_lbl = item.get("label") if "label" in item else (item.get("action") if item.get("action") != "unresolved" else "")
            if raw_lbl in (None, "") and item.get("trigger") and "label" not in item:
                raw_lbl = item.get("trigger")
            raw.append(
                {
                    "source": src,
                    "target": dst,
                    "label": raw_lbl,
                    "action": item.get("action"),
                    "dashed": bool(item.get("dashed") or item.get("alternative")),
                    "direction": (item.get("direction") or None),
                    "platform": item.get("platform"),
                    "edge_type": item.get("type") if item.get("type") in ("navigation", "auto_transition", "conditional", "alternative", "error") else None,
                    "outcome": item.get("outcome") if item.get("outcome") in ("positive", "negative") else None,
                    "condition": item.get("condition"),
                    "is_automatic": bool(item.get("is_automatic")),
                    "documentation_status": item.get("documentation_status"),
                    "direction_resolution": item.get("direction_resolution"),
                    "semantic_resolution_status": item.get("semantic_resolution_status"),
                    "connector_node_id": item.get("connector_node_id") or ev.get("connector_node_id"),
                    "source_code": item.get("source_code"),
                    "target_code": item.get("target_code"),
                    "from_node_id": from_node if _NODE_ID_RE.match(from_node) else None,
                    "to_node_id": to_node if _NODE_ID_RE.match(to_node) else None,
                    "evidence_source": _clean_text(ev.get("evidenceSource") or item.get("evidence_source")) or None,
                    "evidence": ev or None,
                }
            )

    edge_nodes = {_clean_text(r["source"]) for r in raw} | {_clean_text(r["target"]) for r in raw}
    screens: list[str] = []
    screen_aliases: dict[str, str] = {}
    for s in obj.get("screens") or []:
        if isinstance(s, str):
            sc = _clean_text(s)
            if sc:
                screens.append(sc)
        elif isinstance(s, dict):
            code = _clean_text(s.get("code"))
            name = _clean_text(s.get("name"))
            if code and name:
                screen_aliases[code] = name
                screen_aliases[name] = code
                _node_hint(code, s.get("figma_node_id"))
                _node_hint(name, s.get("figma_node_id"))
                canonical = code if (code in edge_nodes or name not in edge_nodes) else name
                screens.append(canonical)
            else:
                canonical = name or code
                if canonical:
                    _node_hint(canonical, s.get("figma_node_id"))
                    screens.append(canonical)

    # Parse external_or_decision_nodes (start markers, routing decision pseudo-nodes, out-of-scope external targets)
    raw_ext = obj.get("external_or_decision_nodes")
    ext_map: dict[str, str] = {}
    if isinstance(raw_ext, dict):
        ext_map = {_clean_text(k): _clean_text(v) for k, v in raw_ext.items() if _clean_text(k)}
    elif isinstance(raw_ext, list):
        for item in raw_ext:
            if isinstance(item, str) and _clean_text(item):
                ext_map[_clean_text(item)] = _clean_text(item)
            elif isinstance(item, dict):
                k = _clean_text(item.get("id") or item.get("key") or item.get("name") or item.get("code"))
                if k:
                    ext_map[k] = _clean_text(item.get("name") or item.get("description") or k)

    start_nodes: dict[str, str] = {}
    decision_nodes: dict[str, str] = {}
    external_nodes: dict[str, str] = {}
    incoming_nodes = {_clean_text(r["target"]) for r in raw}
    outgoing_nodes = {_clean_text(r["source"]) for r in raw}
    for key, desc in ext_map.items():
        if is_pseudo_node(key) or is_pseudo_node(desc):
            start_nodes[key] = desc
        elif key in incoming_nodes and key in outgoing_nodes:
            decision_nodes[key] = desc
        else:
            external_nodes[key] = desc

    # Deterministically bridge decision nodes (e.g., ON_06E -> platform -> ON_02A / ON_02B)
    # and preserve provenance without leaving broken pseudo-screen gaps.
    if decision_nodes:
        bridged_raw: list[dict[str, Any]] = [
            r
            for r in raw
            if _clean_text(r["source"]) not in decision_nodes and _clean_text(r["target"]) not in decision_nodes
        ]
        for dnode, ddesc in decision_nodes.items():
            ins = [r for r in raw if _clean_text(r["target"]) == dnode]
            outs = [r for r in raw if _clean_text(r["source"]) == dnode]
            for in_e in ins:
                for out_e in outs:
                    src_name = _clean_text(in_e["source"])
                    dst_name = _clean_text(out_e["target"])
                    if not src_name or not dst_name or src_name == dst_name:
                        continue
                    in_lbl = _clean_text(in_e.get("label"))
                    out_lbl = _clean_text(out_e.get("label"))
                    combined_lbl = f"{in_lbl} ({out_lbl})" if (in_lbl and out_lbl) else (in_lbl or out_lbl)
                    bridged_raw.append(
                        {
                            "source": src_name,
                            "target": dst_name,
                            "label": combined_lbl,
                            "dashed": bool(in_e.get("dashed") or out_e.get("dashed")),
                            "direction": in_e.get("direction") or out_e.get("direction"),
                            "edge_type": out_e.get("edge_type") or in_e.get("edge_type"),
                            "outcome": out_e.get("outcome") or in_e.get("outcome"),
                            "condition": out_lbl or in_e.get("condition"),
                            "from_node_id": in_e.get("from_node_id"),
                            "to_node_id": out_e.get("to_node_id"),
                            "evidence_source": f"Bridged via DFD decision node '{dnode}' ({ddesc})",
                        }
                    )
        raw = bridged_raw

    extra_pseudo = set(start_nodes) | set(decision_nodes) | set(external_nodes)
    start = obj.get("start") or obj.get("starting_point") or obj.get("launch_screen")
    result = _finalize(screens, raw, start=start, method="deterministic_json", warnings=warnings, extra_pseudo=extra_pseudo)
    if node_ids:
        result["figma_node_ids"] = node_ids
    if screen_aliases:
        result["screen_aliases"] = screen_aliases
    # Merge canonical decision / external nodes emitted by visual Figma extraction as well
    if isinstance(obj.get("decision_nodes"), dict):
        for k, v in obj["decision_nodes"].items():
            decision_nodes.setdefault(str(k), str(v.get("kind") if isinstance(v, dict) else v))
    if isinstance(obj.get("external_nodes"), dict):
        for k, v in obj["external_nodes"].items():
            external_nodes.setdefault(str(k), str(v.get("kind") if isinstance(v, dict) else v))
    if decision_nodes:
        result["decision_nodes"] = decision_nodes
    if external_nodes:
        result["external_nodes"] = external_nodes
    for passthrough_key in ("source_metadata", "diagnostics", "raw_evidence", "figma_url", "figma_file_key", "figma_node_id", "extraction_version"):
        if obj.get(passthrough_key) is not None:
            result[passthrough_key] = obj[passthrough_key]
    return result


# ---------------------------------------------------------------------------
# draw.io
# ---------------------------------------------------------------------------


def _drawio_models(data: bytes) -> list[Any]:
    root = safe_parse_xml(data)
    if _local(root.tag) == "mxgraphmodel":
        return [root]
    models = []
    for diagram in root.iter():
        if _local(diagram.tag) != "diagram":
            continue
        inner = next((c for c in diagram if _local(c.tag) == "mxgraphmodel"), None)
        if inner is not None:
            models.append(inner)
            continue
        text = (diagram.text or "").strip()
        if not text:
            continue
        try:
            raw = zlib.decompress(base64.b64decode(text), -15)
            models.append(safe_parse_xml(urllib.parse.unquote(raw.decode("utf-8")).encode("utf-8")))
        except (ValueError, zlib.error, UnicodeDecodeError) as exc:
            raise DfdValidationError(f"Compressed draw.io diagram could not be decoded: {exc}") from exc
    return models


def parse_drawio(data: bytes) -> dict[str, Any]:
    vertices: dict[str, dict[str, Any]] = {}
    edges: dict[str, dict[str, Any]] = {}
    for model in _drawio_models(data):
        for el in model.iter():
            tag = _local(el.tag)
            if tag in ("userobject", "object"):
                cell = next((c for c in el if _local(c.tag) == "mxcell"), None)
                if cell is None:
                    continue
                cid, value, attrs = el.get("id"), el.get("label") or el.get("value"), cell.attrib
            elif tag == "mxcell":
                cid, value, attrs = el.get("id"), el.get("value"), el.attrib
            else:
                continue
            if not cid:
                continue
            style = attrs.get("style") or ""
            if attrs.get("edge") == "1":
                edges[cid] = {
                    "source": attrs.get("source"),
                    "target": attrs.get("target"),
                    "label": _clean_text(value),
                    "dashed": "dashed=1" in style,
                }
            elif attrs.get("vertex") == "1":
                vertices[cid] = {"label": _clean_text(value), "parent": attrs.get("parent"), "style": style}
    for v in vertices.values():
        if v["parent"] in edges and v["label"]:
            e = edges[v["parent"]]
            e["label"] = f"{e['label']} {v['label']}".strip()
    raw = []
    used: list[str] = []
    for e in edges.values():
        src, dst = vertices.get(e["source"] or ""), vertices.get(e["target"] or "")
        if not src or not dst or not src["label"] or not dst["label"]:
            continue
        raw.append({"source": src["label"], "target": dst["label"], "label": e["label"], "dashed": e["dashed"]})
        used.extend([src["label"], dst["label"]])
    warnings = []
    dangling = sum(1 for e in edges.values() if not (vertices.get(e["source"] or "") and vertices.get(e["target"] or "")))
    if dangling:
        warnings.append(f"{dangling} draw.io connector(s) without both endpoints attached were ignored.")
    return _finalize(used, raw, start=None, method="deterministic_drawio", warnings=warnings)


# ---------------------------------------------------------------------------
# SVG (text + connector/arrow geometry)
# ---------------------------------------------------------------------------

_NUM = re.compile(r"-?\d*\.?\d+(?:e-?\d+)?", re.IGNORECASE)


def _f(val: Any, default: float = 0.0) -> float:
    try:
        return float(str(val).replace("px", ""))
    except (TypeError, ValueError):
        return default


def _translate(transform: str | None) -> tuple[float, float]:
    if not transform:
        return 0.0, 0.0
    tx = ty = 0.0
    for kind, args in re.findall(r"(translate|matrix)\s*\(([^)]*)\)", transform):
        nums = [float(n) for n in _NUM.findall(args)]
        if kind == "translate" and nums:
            tx += nums[0]
            ty += nums[1] if len(nums) > 1 else 0.0
        elif kind == "matrix" and len(nums) == 6:
            tx += nums[4]
            ty += nums[5]
    return tx, ty


def _path_points(d: str) -> tuple[list[tuple[float, float]], bool]:
    """Absolute-coordinate points of a path (relative commands resolved for M/L/H/V/C)."""
    tokens = re.findall(r"[MLHVCSQTAZmlhvcsqtaz]|-?\d*\.?\d+(?:e-?\d+)?", d or "")
    pts: list[tuple[float, float]] = []
    x = y = 0.0
    cmd = "M"
    i = 0
    closed = False
    arity = {"M": 2, "L": 2, "T": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "A": 7}
    while i < len(tokens):
        t = tokens[i]
        if re.match(r"[A-Za-z]", t):
            cmd = t
            i += 1
            if cmd in "Zz":
                closed = True
            continue
        n = arity.get(cmd.upper(), 2)
        args = [float(v) for v in tokens[i : i + n]]
        i += n
        if len(args) < n:
            break
        rel = cmd.islower()
        up = cmd.upper()
        if up == "H":
            x = x + args[0] if rel else args[0]
        elif up == "V":
            y = y + args[0] if rel else args[0]
        else:
            nx, ny = args[-2], args[-1]
            x, y = (x + nx, y + ny) if rel else (nx, ny)
        pts.append((x, y))
        if cmd == "M":
            cmd = "L"
        elif cmd == "m":
            cmd = "l"
    return pts, closed


def parse_svg(data: bytes) -> dict[str, Any]:
    root = safe_parse_xml(data)
    shapes: list[dict[str, Any]] = []
    texts: list[dict[str, Any]] = []
    connectors: list[dict[str, Any]] = []
    heads: list[tuple[float, float]] = []

    def walk(el: Any, ox: float, oy: float) -> None:
        tx, ty = _translate(el.get("transform"))
        ox, oy = ox + tx, oy + ty
        tag = _local(el.tag)
        style = (el.get("style") or "") + ";" + " ".join(f"{k}={v}" for k, v in el.attrib.items())
        marker_end = "marker-end" in style
        marker_start = "marker-start" in style
        dashed = "dasharray" in style
        if tag == "rect":
            x, y, w, h = _f(el.get("x")) + ox, _f(el.get("y")) + oy, _f(el.get("width")), _f(el.get("height"))
            if w > 4 and h > 4:
                shapes.append({"box": (x, y, x + w, y + h)})
        elif tag in ("ellipse", "circle"):
            cx, cy = _f(el.get("cx")) + ox, _f(el.get("cy")) + oy
            rx = _f(el.get("rx") or el.get("r"))
            ry = _f(el.get("ry") or el.get("r"))
            if rx > 4 and ry > 4:
                shapes.append({"box": (cx - rx, cy - ry, cx + rx, cy + ry)})
        elif tag in ("polygon", "polyline", "line", "path"):
            if tag == "line":
                pts = [(_f(el.get("x1")) + ox, _f(el.get("y1")) + oy), (_f(el.get("x2")) + ox, _f(el.get("y2")) + oy)]
                closed = False
            elif tag == "path":
                rel_pts, closed = _path_points(el.get("d") or "")
                pts = [(px + ox, py + oy) for px, py in rel_pts]
            else:
                nums = [float(n) for n in _NUM.findall(el.get("points") or "")]
                pts = [(nums[i] + ox, nums[i + 1] + oy) for i in range(0, len(nums) - 1, 2)]
                closed = tag == "polygon"
            if len(pts) >= 2:
                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                w, h = max(xs) - min(xs), max(ys) - min(ys)
                if closed and w <= 20 and h <= 20 and len(pts) <= 5:
                    heads.append(((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2))
                elif closed and w > 20 and h > 20:
                    shapes.append({"box": (min(xs), min(ys), max(xs), max(ys))})
                elif not closed:
                    connectors.append({"pts": pts, "end": marker_end, "start": marker_start, "dashed": dashed})
        elif tag == "text":
            content = _clean_text(" ".join(t for t in el.itertext()))
            if content:
                first = next((c for c in el if _local(c.tag) == "tspan" and c.get("x")), None)
                x = _f(el.get("x") if el.get("x") is not None else (first.get("x") if first is not None else 0)) + ox
                y = _f(el.get("y") if el.get("y") is not None else (first.get("y") if first is not None else 0)) + oy
                texts.append({"text": content, "pt": (x, y)})
            return
        for child in el:
            walk(child, ox, oy)

    walk(root, 0.0, 0.0)

    def inside(pt: tuple[float, float], box: tuple[float, float, float, float], pad: float = 0.0) -> bool:
        return box[0] - pad <= pt[0] <= box[2] + pad and box[1] - pad <= pt[1] <= box[3] + pad

    def area(box: tuple[float, float, float, float]) -> float:
        return (box[2] - box[0]) * (box[3] - box[1])

    for t in texts:
        owners = [s for s in shapes if inside(t["pt"], s["box"], 2)]
        t["owner"] = min(owners, key=lambda s: area(s["box"])) if owners else None
        if t["owner"] is not None:
            t["owner"].setdefault("texts", []).append(t)
    nodes = [s for s in shapes if s.get("texts")]
    for n in nodes:
        n["label"] = " ".join(t["text"] for t in sorted(n["texts"], key=lambda t: (t["pt"][1], t["pt"][0])))

    def node_at(pt: tuple[float, float]) -> dict[str, Any] | None:
        hits = [n for n in nodes if inside(pt, n["box"], 15)]
        return min(hits, key=lambda n: area(n["box"])) if hits else None

    def dist(a: tuple[float, float], b: tuple[float, float]) -> float:
        return math.hypot(a[0] - b[0], a[1] - b[1])

    free = [t for t in texts if t["owner"] is None]
    raw: list[dict[str, Any]] = []
    edge_meta: list[dict[str, Any]] = []
    warnings: list[str] = []
    for c in connectors:
        a, b = c["pts"][0], c["pts"][-1]
        if c["start"] and not c["end"]:
            a, b = b, a
        elif not c["start"] and not c["end"]:
            near_a = min((dist(a, h) for h in heads), default=1e9)
            near_b = min((dist(b, h) for h in heads), default=1e9)
            if min(near_a, near_b) > 14:
                continue
            if near_a < near_b:
                a, b = b, a
        src, dst = node_at(a), node_at(b)
        if src is None or dst is None:
            warnings.append("A connector without shapes at both ends was ignored.")
            continue
        edge_meta.append({"src": src, "dst": dst, "pts": c["pts"], "dashed": c["dashed"], "labels": []})
    for t in free:
        best, best_d = None, 60.0
        for em in edge_meta:
            pts = em["pts"]
            samples = pts + [((pts[i][0] + pts[i + 1][0]) / 2, (pts[i][1] + pts[i + 1][1]) / 2) for i in range(len(pts) - 1)]
            d = min(dist(t["pt"], p) for p in samples)
            if d < best_d:
                best, best_d = em, d
        if best is not None:
            best["labels"].append(t["text"])
    for em in edge_meta:
        raw.append({"source": em["src"]["label"], "target": em["dst"]["label"], "label": " ".join(em["labels"]), "dashed": em["dashed"]})
    return _finalize([n["label"] for n in nodes], raw, start=None, method="deterministic_svg", warnings=warnings)


# ---------------------------------------------------------------------------
# Raster / PDF (cache → approved knowledge record → Gemini)
# ---------------------------------------------------------------------------

GEMINI_DFD_PROMPT = (
    "You are reading a mobile application navigation Data Flow Diagram (DFD). Return ONLY JSON: "
    '{"starting_point": string|null, "screens": [string], "edges": [{"from": string, "to": string, '
    '"label": string, "dashed": boolean}], "notes": [string]}. Rules: copy screen names and connector '
    "labels exactly as drawn; include every arrow (also arrows that loop back to the same screen and "
    "dashed/alternative arrows); arrow direction is from tail to arrowhead; do not invent screens, "
    "edges, swipe directions or UI element identifiers; if something is unreadable add a note instead."
)


class DfdAiUnavailable(RuntimeError):
    pass


class DfdAiFailed(RuntimeError):
    pass


def _kb_record_for_image(db: Session, project_id: int, sha: str) -> KnowledgeRecord | None:
    for rec in db.scalars(
        select(KnowledgeRecord).where(
            KnowledgeRecord.project_id == project_id,
            KnowledgeRecord.category == "navigation_dfd",
            KnowledgeRecord.approval_status.in_(("approved", "verified")),
        )
    ).all():
        try:
            body = json.loads(rec.body)
        except json.JSONDecodeError:
            continue
        img = body.get("image_path") if isinstance(body, dict) else None
        if img and Path(img).is_file() and hashlib.sha256(Path(img).read_bytes()).hexdigest() == sha:
            return rec
    return None


def _extract_raster(db: Session, version: DfdVersion, data: bytes, *, force_ai: bool = False) -> dict[str, Any]:
    if force_ai:
        return _ai_raster(db, version, data)
    cached = db.scalar(
        select(DfdVersion).where(
            DfdVersion.project_id == version.project_id,
            DfdVersion.sha256 == version.sha256,
            DfdVersion.id != version.id,
            DfdVersion.extraction_status == "extracted",
        )
    )
    if cached is not None and cached.extraction_json:
        result = json.loads(cached.extraction_json)
        result["method"] = "cached_by_hash"
        result["cached_from_version_id"] = cached.id
        result["ai_tokens"] = {"in": 0, "out": 0}
        return result
    rec = _kb_record_for_image(db, version.project_id, version.sha256)
    if rec is not None:
        body = json.loads(rec.body)
        result = parse_json_dfd({"edges": body.get("edges") or []})
        result["method"] = "approved_knowledge_record"
        result["knowledge_record_id"] = rec.id
        result["ai_tokens"] = {"in": 0, "out": 0}
        return result
    return _ai_raster(db, version, data)


def _ai_raster(db: Session, version: DfdVersion, data: bytes) -> dict[str, Any]:
    """AI vision extraction via the central AI service (cached by image hash + sha256 source version)."""
    from app.services.ai.schemas import DfdExtractionOut
    from app.services.ai.service import run_ai_task

    outcome = run_ai_task(
        db, project_id=version.project_id, module="dfd_analysis", task="dfd_raster_extract",
        instruction=GEMINI_DFD_PROMPT, payload={"file_type": version.file_type, "mime_type": version.mime_type},
        schema=DfdExtractionOut, images=[(data, version.mime_type)], source_versions={"sha256": version.sha256},
    )
    if not outcome.ok:
        hint = ""
        if version.file_type == "pdf" and outcome.status in ("not_configured", "failed"):
            hint = " Cursor SDK accepts PNG/JPG images only — upload PNG/JPG/SVG/draw.io/JSON."
        if outcome.status in ("not_configured", "disabled", "quota_exhausted", "blocked"):
            raise DfdAiUnavailable(outcome.message + hint)
        raise DfdAiFailed(outcome.message + hint)
    payload = outcome.data or {}
    result = parse_json_dfd({"edges": payload.get("edges") or [], "screens": payload.get("screens") or [], "start": payload.get("starting_point")})
    result["method"] = f"{outcome.provider}_vision"
    result["warnings"] = list(result.get("warnings") or []) + [str(n) for n in payload.get("notes") or []]
    result["ai_model"] = outcome.model
    result["ai_provider"] = outcome.provider
    result["ai_request_id"] = outcome.request_id
    result["ai_cache"] = outcome.status == "cached"
    used = outcome.status == "ok"
    result["ai_tokens"] = {"in": int(outcome.tokens_in or 0) if used else 0, "out": int(outcome.tokens_out or 0) if used else 0}
    result["ai_usage_reported"] = outcome.usage_reported
    return result


def extract_version(db: Session, version: DfdVersion, *, actor: str | None = None, force_ai: bool = False) -> dict[str, Any]:
    """Extract navigation from a stored DFD version and persist edges (status ``extracted``)."""
    if version.approval_status == "approved":
        raise ValueError("Approved DFD versions are immutable — upload a new version to re-extract.")
    data = Path(version.storage_path).read_bytes()
    try:
        if version.file_type == "json":
            result = parse_json_dfd(json.loads(data.decode("utf-8-sig")))
        elif version.file_type == "drawio":
            result = parse_drawio(data)
        elif version.file_type == "svg":
            result = parse_svg(data)
            if not result["edges"]:
                result["warnings"].append("No connectors recognised in SVG geometry — QA review required.")
        else:
            result = _extract_raster(db, version, data, force_ai=force_ai)
    except DfdAiUnavailable as exc:
        version.extraction_status = "ai_unavailable"
        version.extraction_method = "ai_vision"
        version.extraction_json = json.dumps({"method": "ai_vision", "error": str(exc), "edges": [], "screens": []})
        db.commit()
        return {"status": "ai_unavailable", "message": str(exc), "edges": 0}
    except DfdAiFailed as exc:
        version.extraction_status = "failed"
        version.extraction_json = json.dumps({"method": "ai_vision", "error": str(exc), "edges": [], "screens": []})
        db.commit()
        return {"status": "failed", "message": str(exc), "edges": 0}

    db.execute(delete(DfdNavigationEdge).where(DfdNavigationEdge.version_id == version.id))
    db.execute(delete(DfdScreenMapping).where(DfdScreenMapping.version_id == version.id))
    for e in result["edges"]:
        canon_detail = {
            "canonical": {
                k: e.get(k)
                for k in (
                    "platform",
                    "connector_node_id",
                    "source_code",
                    "target_code",
                    "from_node_id",
                    "to_node_id",
                    "documentation_status",
                    "direction_resolution",
                    "semantic_resolution_status",
                    "is_automatic",
                    "dashed",
                    "evidence",
                )
                if e.get(k) is not None
            }
        }
        db.add(
            DfdNavigationEdge(
                project_id=version.project_id,
                version_id=version.id,
                seq=e["seq"],
                source_name=e["source"][:512],
                target_name=e["target"][:512],
                action=e.get("action"),
                direction=e.get("direction"),
                label=e.get("label"),
                edge_type=e.get("edge_type") or "navigation",
                outcome=e.get("outcome") or "positive",
                condition=e.get("condition"),
                is_start=bool(e.get("is_start")),
                status="extracted",
                comparison_json=json.dumps(canon_detail, ensure_ascii=False, default=str),
            )
        )
    tokens = result.get("ai_tokens") or {"in": 0, "out": 0}
    version.ai_tokens_in = int(tokens.get("in") or 0)
    version.ai_tokens_out = int(tokens.get("out") or 0)
    version.ai_model = result.get("ai_model")
    version.extraction_status = "extracted"
    version.extraction_method = result["method"]
    version.extraction_json = json.dumps(result | {"edge_count": len(result["edges"])}, default=str)
    db.commit()
    return {
        "status": "extracted",
        "method": result["method"],
        "edges": len(result["edges"]),
        "screens": len(result["screens"]),
        "starting_point": result.get("starting_point"),
        "warnings": result.get("warnings") or [],
        "ai_tokens": tokens,
        "ai": {k: result.get(k) for k in ("ai_provider", "ai_model", "ai_request_id", "ai_cache", "ai_usage_reported")
               if result.get(k) is not None} or None,
    }
