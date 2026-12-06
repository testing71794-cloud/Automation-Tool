"""Low-cost Figma file assembly: shallow file + batched /nodes (no full-file GET)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.services.figma_api_parse import (
    _is_documentation_map_frame,
    _is_testable_screen_frame,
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
        for child in page.get("children") or []:
            if not isinstance(child, dict) or child.get("type") != "FRAME":
                continue
            name = child.get("name") or ""
            if _is_documentation_map_frame(name) or _is_testable_screen_frame(child):
                node_id = str(child.get("id") or "")
                if node_id:
                    ids.append(node_id)
    return ids


def _first_canvas(document: dict[str, Any]) -> dict[str, Any] | None:
    for page in document.get("children") or []:
        if isinstance(page, dict) and page.get("type") == "CANVAS":
            return page
    return None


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
    canvas = _first_canvas(document)
    if not canvas:
        raise RuntimeError("Figma file has no CANVAS page")

    frame_ids = list_required_top_level_frame_ids(document)
    progress["frame_ids"] = frame_ids

    nodes_by_id: dict[str, dict[str, Any]] = {}
    batch_size = 12
    for offset in range(0, len(frame_ids), batch_size):
        chunk = frame_ids[offset : offset + batch_size]
        ids_param = ",".join(chunk)
        nodes_resp = client.request(
            "GET",
            f"/files/{file_key}/nodes",
            params={"ids": ids_param},
            db=db,
            project_id=project_id,
        )
        progress["steps"].append(
            {"step": "nodes_batch", "offset": offset, "count": len(chunk), "status": nodes_resp.status_code}
        )
        if nodes_resp.status_code == 429:
            return None, progress, "rate_limited"
        if nodes_resp.status_code >= 400 or not nodes_resp.json_data:
            raise RuntimeError(f"Figma nodes batch failed HTTP {nodes_resp.status_code}")
        nodes_map = nodes_resp.json_data.get("nodes") or {}
        for nid, wrap in nodes_map.items():
            if isinstance(wrap, dict) and isinstance(wrap.get("document"), dict):
                nodes_by_id[str(nid)] = wrap["document"]

    children: list[dict[str, Any]] = []
    for fid in frame_ids:
        doc_node = nodes_by_id.get(fid)
        if doc_node:
            children.append(doc_node)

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
            "children": [
                {
                    **{k: v for k, v in canvas.items() if k != "children"},
                    "children": children,
                }
            ],
        },
    }
    progress["assembled_frames"] = len(children)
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