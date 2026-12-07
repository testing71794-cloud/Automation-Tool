"""Low-cost Figma file assembly: shallow file + batched /nodes (no full-file GET)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.services.figma_api_parse import (
    _is_documentation_map_frame,
    _is_testable_screen_frame,
    _iter_top_level_frames,
    collect_testable_screen_nodes,
)
from app.services.figma_rate_limit import FigmaHttpClient, load_file_meta, save_file_meta


def meta_path_for(project_slug: str, file_key: str, data_dir: Path) -> Path:
    return data_dir / "figma" / project_slug / f"figma_meta_{file_key}.json"


def list_required_top_level_frame_ids(document: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    for page in document.get("children") or []:
        if not isinstance(page, dict) or page.get("type") != "CANVAS":
            continue
        for child in _iter_top_level_frames(page):
            if not isinstance(child, dict):
                continue
            name = child.get("name") or ""
            if _is_documentation_map_frame(name) or _is_testable_screen_frame(child):
                node_id = str(child.get("id") or "")
                if node_id:
                    ids.append(node_id)
    return ids


def _collect_referenced_destination_ids(node: dict[str, Any], out: set[str]) -> None:
    """Recursively collect Figma prototype destinationId / transitionNodeID from fetched nodes."""
    if not isinstance(node, dict):
        return
    for key in ("interactions", "reactions"):
        for item in node.get(key) or []:
            if not isinstance(item, dict):
                continue
            acts = item.get("actions") or ([item.get("action")] if isinstance(item.get("action"), dict) else [])
            for act in acts:
                if not isinstance(act, dict):
                    continue
                if act.get("type") == "CONDITIONAL":
                    for blk in act.get("conditionalBlocks") or []:
                        if isinstance(blk, dict):
                            for sub in blk.get("actions") or []:
                                if isinstance(sub, dict):
                                    d = sub.get("destinationId") or sub.get("transitionNodeID")
                                    if d:
                                        out.add(str(d))
                else:
                    d = act.get("destinationId") or act.get("transitionNodeID")
                    if d:
                        out.add(str(d))
    if node.get("transitionNodeID"):
        out.add(str(node["transitionNodeID"]))
    for ch in node.get("children") or []:
        if isinstance(ch, dict):
            _collect_referenced_destination_ids(ch, out)


def _all_canvases(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for p in (document.get("children") or []) if isinstance(p, dict) and p.get("type") == "CANVAS"]


def fetch_file_via_incremental_nodes(
    client: FigmaHttpClient,
    *,
    file_key: str,
    project_slug: str,
    data_dir: Path,
    db: Session,
    project_id: int,
) -> tuple[dict[str, Any] | None, dict[str, Any], str]:
    """Returns (assembled_api_payload | None, progress_info, outcome).

    outcome: live | not_modified | rate_limited
    """
    meta_file = meta_path_for(project_slug, file_key, data_dir)
    meta = load_file_meta(meta_file)
    progress: dict[str, Any] = {"steps": []}

    etag = meta.get("etag")
    head = client.request(
        "GET",
        f"/files/{file_key}",
        params={"depth": 1},
        if_none_match=etag,
        db=db,
        project_id=project_id,
    )
    progress["steps"].append({"step": "metadata", "status": head.status_code})
    if head.status_code == 429:
        return None, progress, "rate_limited"
    if head.status_code == 304:
        return None, {**progress, "not_modified": True}, "not_modified"
    if head.status_code >= 400 or not head.json_data:
        raise RuntimeError(f"Figma metadata request failed HTTP {head.status_code}")

    file_meta = head.json_data
    version = str(file_meta.get("version") or "")
    last_modified = file_meta.get("lastModified")
    if meta.get("version") == version and meta.get("lastModified") == last_modified and meta.get("assembled_raw_path"):
        raw_path = Path(str(meta["assembled_raw_path"]))
        if raw_path.is_file():
            return json.loads(raw_path.read_text(encoding="utf-8")), {**progress, "cache_hit": "version"}, "not_modified"

    shallow = client.request(
        "GET",
        f"/files/{file_key}",
        params={"depth": 2},
        db=db,
        project_id=project_id,
    )
    progress["steps"].append({"step": "shallow_depth_2", "status": shallow.status_code})
    if shallow.status_code == 429:
        return None, progress, "rate_limited"
    if shallow.status_code >= 400 or not shallow.json_data:
        raise RuntimeError(f"Figma shallow file request failed HTTP {shallow.status_code}")

    document = shallow.json_data.get("document") or {}
    canvases = _all_canvases(document)
    if not canvases:
        raise RuntimeError("Figma file has no CANVAS page")

    frame_ids = list_required_top_level_frame_ids(document)
    # Also ensure flowStartingPoints & prototypeStartNodeID from every canvas are included
    seen_fids = set(frame_ids)
    for page in canvases:
        for fsp in page.get("flowStartingPoints") or []:
            nid = str(fsp.get("nodeId") or "") if isinstance(fsp, dict) else ""
            if nid and nid not in seen_fids:
                seen_fids.add(nid)
                frame_ids.append(nid)
        legacy_start = str(page.get("prototypeStartNodeID") or "")
        if legacy_start and legacy_start not in seen_fids:
            seen_fids.add(legacy_start)
            frame_ids.append(legacy_start)
    progress["frame_ids"] = list(frame_ids)

    nodes_by_id: dict[str, dict[str, Any]] = {}

    def _fetch_node_ids(id_list: list[str], step_name: str) -> str | None:
        batch_size = 12
        for offset in range(0, len(id_list), batch_size):
            chunk = id_list[offset : offset + batch_size]
            nodes_resp = client.request(
                "GET",
                f"/files/{file_key}/nodes",
                params={"ids": ",".join(chunk)},
                db=db,
                project_id=project_id,
            )
            progress["steps"].append(
                {"step": step_name, "offset": offset, "count": len(chunk), "status": nodes_resp.status_code}
            )
            if nodes_resp.status_code == 429:
                return "rate_limited"
            if nodes_resp.status_code >= 400 or not nodes_resp.json_data:
                raise RuntimeError(f"Figma nodes batch failed HTTP {nodes_resp.status_code}")
            nodes_map = nodes_resp.json_data.get("nodes") or {}
            for nid, wrap in nodes_map.items():
                if isinstance(wrap, dict) and isinstance(wrap.get("document"), dict):
                    nodes_by_id[str(nid)] = wrap["document"]
        return None

    if _fetch_node_ids(frame_ids, "nodes_batch") == "rate_limited":
        return None, progress, "rate_limited"

    # Follow-up fetch for any prototype destinationId outside initial frame scope
    referenced_dests: set[str] = set()
    for doc_node in nodes_by_id.values():
        _collect_referenced_destination_ids(doc_node, referenced_dests)
    missing_dest_ids = sorted(d for d in referenced_dests if d not in nodes_by_id)
    if missing_dest_ids:
        progress["cross_node_destinations_fetched"] = len(missing_dest_ids)
        if _fetch_node_ids(missing_dest_ids, "nodes_cross_dest_batch") == "rate_limited":
            return None, progress, "rate_limited"

    # Rebuild ALL canvases preserving flowStartingPoints and prototypeStartNodeID
    placed_ids: set[str] = set()
    rebuilt_canvases: list[dict[str, Any]] = []
    for page in canvases:
        page_fids = [
            str(ch.get("id") or "")
            for ch in _iter_top_level_frames(page)
            if isinstance(ch, dict) and ch.get("id")
        ]
        page_children: list[dict[str, Any]] = []
        for fid in page_fids:
            if fid in nodes_by_id and fid not in placed_ids:
                page_children.append(nodes_by_id[fid])
                placed_ids.add(fid)
        rebuilt_canvases.append(
            {
                **{k: v for k, v in page.items() if k != "children"},
                "children": page_children,
            }
        )
    # Attach any cross-node destination frames that lived outside top-level canvases
    extra_nodes = [doc for nid, doc in nodes_by_id.items() if nid not in placed_ids]
    if extra_nodes and rebuilt_canvases:
        rebuilt_canvases[0]["children"].extend(extra_nodes)

    assembled = {
        "name": shallow.json_data.get("name") or file_meta.get("name"),
        "version": version,
        "lastModified": last_modified,
        "role": shallow.json_data.get("role"),
        "editorType": shallow.json_data.get("editorType"),
        "document": {
            "id": document.get("id") or "0:0",
            "name": document.get("name") or "Document",
            "type": "DOCUMENT",
            "children": rebuilt_canvases,
        },
    }
    progress["assembled_frames"] = sum(len(c.get("children") or []) for c in rebuilt_canvases)
    progress["testable_screens_detected"] = len(collect_testable_screen_nodes(assembled.get("document") or {}))

    etag_out = shallow.headers.get("etag") or head.headers.get("etag")
    meta.update(
        {
            "file_key": file_key,
            "version": version,
            "lastModified": last_modified,
            "etag": etag_out,
            "plan_tier": shallow.headers.get("x-figma-plan-tier") or head.headers.get("x-figma-plan-tier"),
            "rate_limit_type": shallow.headers.get("x-figma-rate-limit-type")
            or head.headers.get("x-figma-rate-limit-type"),
        }
    )
    save_file_meta(meta_file, meta)
    return assembled, progress, "live"