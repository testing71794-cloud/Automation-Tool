"""Figma MCP responses (get_metadata XML / get_design_context code) → portal Figma export JSON (deterministic).

Only what Figma reported is kept: frame + layer node ids (exactly as returned, incl. ``I…;…`` instance ids),
layer names and exact text. Locators are never derived here — elements are keyed by Figma node id, so the
locator sync reports them as "no Figma test ID" unless a layer name carries a ``tid:`` value.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from app.services.figma_reference_docs import _norm_name, frame_code

FORMAT = "portal-figma-mcp-export"
_ATTR_RE = re.compile(r'data-(node-id|name)="([^"]*)"')
_FUNC_RE = re.compile(r"^(?:export default )?function (\w+)\(", re.M)
_VOID_TAGS = {"img", "br", "input", "hr"}


# ---------------------------------------------------------------- get_metadata (XML)

def parse_metadata(text: str) -> list[dict[str, Any]]:
    """Flat node list (id, type, name, size, parent chain) from a get_metadata response."""
    xml = text.split("\n\nIMPORTANT:")[0].strip()
    if not xml.startswith("<"):
        return []
    root = ET.fromstring(xml)
    out: list[dict[str, Any]] = []

    def walk(el: ET.Element, parents: list[tuple[str, str]]) -> None:
        out.append({"id": el.get("id"), "type": el.tag, "name": el.get("name"), "hidden": el.get("hidden") == "true",
                    "width": el.get("width"), "height": el.get("height"), "parents": parents,
                    "children": [c.get("id") for c in el]})
        for ch in el:
            walk(ch, parents + [(el.get("id") or "", el.get("name") or "")])

    walk(root, [])
    return out


def metadata_elements(nodes: list[dict[str, Any]], frame_id: str) -> list[dict[str, Any]]:
    """Layer tree under ``frame_id`` (names/types only — get_metadata carries no text content)."""
    by_id = {n["id"]: n for n in nodes}
    frame = by_id.get(frame_id)
    if not frame or not frame["children"]:
        return []
    out: list[dict[str, Any]] = []

    def walk(nid: str, parent: str) -> None:
        n = by_id[nid]
        out.append({"id": nid, "name": n["name"], "type": "text" if n["type"] == "text" else n["type"],
                    "parent_id": parent, "hidden": n["hidden"], "name_source": "layer_name"})
        for c in n["children"]:
            walk(c, nid)

    for c in frame["children"]:
        walk(c, frame_id)
    return out


# ---------------------------------------------------------------- get_design_context (React code with data attributes)

def _scan_tag(src: str, i: int) -> int:
    depth, q, j, n = 0, None, i + 1, len(src)
    while j < n:
        c = src[j]
        if q:
            if c == "\\":
                j += 2
                continue
            if c == q:
                q = None
        elif c in "\"'`":
            q = c
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif c == ">" and depth == 0:
            return j + 1
        j += 1
    return n


def _text(seg: str) -> str:
    seg = re.sub(r'\{\s*"((?:[^"\\]|\\.)*)"\s*\}', r"\1", seg)
    seg = re.sub(r"\{`([^`]*)`\}", r"\1", seg)
    seg = re.sub(r"\{[^{}]*\}", "", seg)
    return re.sub(r"\s+", " ", html.unescape(seg)).replace("\u200b", "").strip()


def _parse_functions(src: str) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    funcs: dict[str, dict[str, Any]] = {}
    by_id: dict[str, dict[str, Any]] = {}
    matches = list(_FUNC_RE.finditer(src))
    for k, fm in enumerate(matches):
        end = matches[k + 1].start() if k + 1 < len(matches) else len(src)
        start = src.find("return (", fm.end(), end)
        if start < 0:
            continue
        close = src.find("\n}\n", start, end)
        body = src[start:close if close > 0 else end]
        root: dict[str, Any] = {"tag": "#root", "children": [], "attrs": {}}
        stack = [root]
        i = 0
        while i < len(body):
            lt = body.find("<", i)
            if lt < 0:
                break
            if lt > i and len(stack) > 1:
                t = _text(body[i:lt])
                if t:
                    stack[-1]["children"].append({"tag": "#text", "text": t})
            if not re.match(r"</?[A-Za-z]", body[lt:lt + 3]):
                i = lt + 1
                continue
            end_tag = _scan_tag(body, lt)
            raw = body[lt:end_tag]
            if raw.startswith("</"):
                if len(stack) > 1:
                    stack.pop()
            else:
                tag = re.match(r"<([A-Za-z][\w.]*)", raw).group(1)
                attrs = dict(_ATTR_RE.findall(raw.split(" style=")[0]))
                node = {"tag": tag, "attrs": attrs, "children": [], "raw": raw[:600]}
                stack[-1]["children"].append(node)
                if attrs.get("node-id"):
                    by_id.setdefault(attrs["node-id"], node)
                if not raw[:-1].rstrip().endswith("/") and tag not in _VOID_TAGS:
                    stack.append(node)
            i = end_tag
        top = [c for c in root["children"] if c.get("tag") != "#text"]
        if top:
            funcs[fm.group(1)] = top[0]
    return funcs, by_id


def _kind(node: dict[str, Any], texts: list[str]) -> str:
    if node["tag"] == "p" or (texts and all(c.get("tag") == "#text" for c in node["children"])):
        return "text"
    kids = [c for c in node["children"] if c.get("tag") != "#text"]
    if node["tag"] == "img" or (len(kids) == 1 and kids[0].get("tag") == "img"):
        return "image"
    return "container"


def _flatten(node: dict[str, Any], funcs: dict[str, dict[str, Any]], out: list[dict[str, Any]], *, parent: str,
             via: str | None, seen: tuple[str, ...], skip_ids: set[str]) -> None:
    for ch in node["children"]:
        tag = ch.get("tag")
        if tag == "#text":
            continue
        if tag[0].isupper() and tag in funcs and tag not in seen:
            froot = funcs[tag]
            if froot["attrs"].get("node-id") in skip_ids:
                continue  # another fetched frame rendered inside this one: it is imported on its own
            before = len(out)
            _flatten({"children": [froot]}, funcs, out, parent=parent, via=tag, seen=seen + (tag,), skip_ids=skip_ids)
            props = {k: v for k, v in re.findall(r'\s(\w+)="([^"]*)"', ch.get("raw", "")) if k != "className"}
            if props and len(out) > before:
                out[before]["component_props"] = props
            continue
        nid = ch["attrs"].get("node-id")
        texts = [c["text"] for c in ch["children"] if c.get("tag") == "#text"]
        if nid:
            el: dict[str, Any] = {"id": nid, "name": ch["attrs"].get("name"), "type": _kind(ch, texts), "parent_id": parent}
            if texts:
                el["text"] = " ".join(texts)
            if via:
                el["via_component"] = via
                el["node_id_is_main_component"] = True
            out.append(el)
            _flatten(ch, funcs, out, parent=nid, via=via, seen=seen, skip_ids=skip_ids)
        else:
            if texts and out and out[-1]["id"] == parent:
                out[-1]["text"] = (out[-1].get("text", "") + " " + " ".join(texts)).strip()
                out[-1]["type"] = "text"
            _flatten(ch, funcs, out, parent=parent, via=via, seen=seen, skip_ids=skip_ids)


def design_context_frames(src: str, frame_ids: list[str] | None = None) -> dict[str, dict[str, Any]]:
    """frame node id → {id, name, elements} for every requested frame present in the code (all named frames if None)."""
    funcs, by_id = _parse_functions(src)
    if frame_ids is None:
        frame_ids = [nid for nid, n in by_id.items() if frame_code(n["attrs"].get("name") or "")]
    targets = set(frame_ids)
    res: dict[str, dict[str, Any]] = {}
    for fid in frame_ids:
        node = by_id.get(fid)
        if node is None:
            continue
        els: list[dict[str, Any]] = []
        _flatten(node, funcs, els, parent=fid, via=None, seen=(), skip_ids=targets)
        counts: dict[str, int] = {}
        for e in els:
            if not e["name"]:
                e["name"] = (e.get("text") or "")[:120] or None
                e["name_source"] = "text" if e.get("text") else "none"
            n = counts.get(e["id"], 0)
            counts[e["id"]] = n + 1
            if n:
                e["id"] = f"{e['id']}#{n}"
        res[fid] = {"id": fid, "name": node["attrs"].get("name"), "elements": els}
    return res


# ---------------------------------------------------------------- frame matching

def match_frames(wanted: list[str], nodes: list[dict[str, Any]], *, page_rank: dict[str, int] | None = None) -> dict[str, dict[str, Any]]:
    """Exact Figma name → normalized name (spacing/punctuation) → same frame code (near match, never imported)."""
    page_rank = page_rank or {}
    exact: dict[str, list[dict[str, Any]]] = {}
    norm: dict[str, list[dict[str, Any]]] = {}
    by_code: dict[str, list[dict[str, Any]]] = {}
    for n in nodes:
        if not n["name"] or n["type"] not in ("symbol", "instance", "frame"):
            continue
        exact.setdefault(n["name"], []).append(n)
        norm.setdefault(frame_code(n["name"]) and (frame_code(n["name"]) + "|" + _norm_name(n["name"])) or "", []).append(n)
        if frame_code(n["name"]):
            by_code.setdefault(frame_code(n["name"]), []).append(n)

    def rank(n: dict[str, Any]) -> tuple[int, int]:
        return (0 if n["type"] == "symbol" else 1 if n["type"] == "instance" else 2, page_rank.get(n.get("source_file") or "", 99))

    out: dict[str, dict[str, Any]] = {}
    for title in wanted:
        code = frame_code(title)
        cands = exact.get(title)
        how = "exact"
        if not cands and code:
            cands = norm.get(code + "|" + _norm_name(title))
            how = "normalized"
        if cands:
            cands = sorted(cands, key=rank)
            out[title] = {"status": "found", "match": how, "node": cands[0], "other_node_ids": [c["id"] for c in cands[1:]]}
        elif code and by_code.get(code):
            out[title] = {"status": "near_match", "candidates": [{"id": c["id"], "name": c["name"], "type": c["type"]} for c in by_code[code]]}
        else:
            out[title] = {"status": "not_found"}
    return out


# ---------------------------------------------------------------- export files

def screen_entry(*, node: dict[str, Any], file_key: str, section: str, fetched_at: str, page: str | None,
                 elements: list[dict[str, Any]], content_source: str, matched_title: str | None = None,
                 match: str | None = None, other_node_ids: list[str] | None = None, platform: str | None = None) -> dict[str, Any]:
    container = node["parents"][-1] if node.get("parents") else None
    return {
        "id": node["id"], "name": node["name"], "originalName": node["name"],
        "rawFigmaNodeId": node["id"], "figmaNodeId": node["id"], "fileKey": file_key, "figmaFileKey": file_key,
        "classification": "frame", "module": section,
        "components": [{"id": e["id"], "name": e.get("name"), "type": e.get("type"), "expectedBehavior": e.get("text")}
                       for e in elements],
        "elements_detail": elements,
        "reactions": [],
        "provenance": {
            "source": "figma_mcp", "figma_file_key": file_key, "figma_screen_node_id": node["id"],
            "figma_node_type": node["type"], "figma_element_name": node["name"], "page": page, "section": section,
            "parent_node_id": container[0] if container else None, "parent_node_name": container[1] if container else None,
            "fetched_at": fetched_at, "content_source": content_source, "elements_fetched": bool(elements),
            "prototype_reactions_available": False, "platform": platform,
            "matched_reference_title": matched_title, "match": match, "other_node_ids": other_node_ids or [],
            "dimensions": {"width": node.get("width"), "height": node.get("height")},
        },
    }


def write_versioned(out_dir: Path, base: str, payload: dict[str, Any]) -> dict[str, Any]:
    """``<base>.v<n>.json``; identical content reuses the latest version (no new file)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, indent=1, ensure_ascii=False, sort_keys=False)
    sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    existing = sorted(out_dir.glob(f"{base}.v*.json"), key=lambda p: int(re.search(r"\.v(\d+)\.json$", p.name).group(1)))
    if existing and hashlib.sha256(existing[-1].read_bytes()).hexdigest() == sha:
        return {"path": str(existing[-1]), "sha256": sha, "version": len(existing), "status": "unchanged"}
    version = len(existing) + 1
    path = out_dir / f"{base}.v{version}.json"
    path.write_text(body, encoding="utf-8")
    return {"path": str(path), "sha256": sha, "version": version, "status": "written"}
