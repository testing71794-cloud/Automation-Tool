"""Figma file assembly aligned to official REST rate limits.

Docs: https://developers.figma.com/docs/rest-api/rate-limits/

Tier 1 (GET file, GET file nodes, GET image):
  - Starter / View / Collab seats: ~6–20 calls **per month** for that plan's files
  - Pro/Org/Enterprise Dev|Full: per-minute budgets

Burning monthly Tier-1 quota with dozens of `/nodes` batches is what made every
account look "exhausted" on first Fetch. Default strategy:

  1. Prefer disk cache when file version is unchanged (Tier-3 GET /files/{key}/meta)
  2. Starter / low / unknown → **one** full GET /files/{key} (1× Tier 1), then cache
  3. High-seat Pro/Org/Enterprise → optional incremental path with Tier-1 spacing
"""
from __future__ import annotations

import json
import logging
import time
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

log = logging.getLogger(__name__)

# Per official table: Tier 1 Dev/Full on Pro is 10/min → ≥6s between Tier-1 calls.
HIGH_TIER_MIN_INTERVAL_SEC = 6.5
STARTER_LIKE_TIERS = frozenset({"starter", "student", ""})
HIGH_LIMIT_TYPES = frozenset({"high"})


def meta_path_for(project_slug: str, file_key: str, data_dir: Path) -> Path:
    return data_dir / "figma" / project_slug / f"figma_meta_{file_key}.json"


def choose_fetch_strategy(
    *,
    plan_tier: str | None,
    rate_limit_type: str | None,
) -> str:
    """Return 'single_file' (Starter-safe) or 'incremental' (high-seat Pro/Org/Ent)."""
    tier = (plan_tier or "").strip().lower()
    rtype = (rate_limit_type or "").strip().lower()
    if rtype in HIGH_LIMIT_TYPES and tier not in STARTER_LIKE_TIERS and tier in {
        "pro",
        "professional",
        "org",
        "organization",
        "enterprise",
    }:
        return "incremental"
    return "single_file"


def fetch_file_via_single_get(
    client: FigmaHttpClient,
    *,
    file_key: str,
    project_slug: str,
    data_dir: Path,
    db: Session,
    project_id: int,
    force_live_fetch: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any], str]:
    """One Tier-1 GET /files/{key} (full document). Official Starter-safe path."""
    meta_file = meta_path_for(project_slug, file_key, data_dir)
    meta = load_file_meta(meta_file)
    progress: dict[str, Any] = {"strategy": "single_file", "steps": [], "tier1_calls": 0}

    # A fresh snapshot can serve a burst of identical requests without another live call unless forced.
    if not force_live_fetch and meta.get("strategy") == "single_file" and time.time() - float(meta.get("cached_at") or 0) < 30:
        raw_path = meta.get("assembled_raw_path")
        if raw_path and Path(str(raw_path)).is_file():
            try:
                progress["cache_hit"] = "recent_snapshot"
                return json.loads(Path(str(raw_path)).read_text(encoding="utf-8")), progress, "not_modified"
            except (OSError, ValueError):
                pass
    # Tier 3: version check without consuming monthly Tier-1 budget.
    meta_resp = client.request(
        "GET",
        f"/files/{file_key}/meta",
        db=db,
        project_id=project_id,
    )
    progress["steps"].append({"step": "file_meta_tier3", "status": meta_resp.status_code})
    if meta_resp.status_code == 200 and isinstance(meta_resp.json_data, dict):
        file_info = meta_resp.json_data.get("file") if isinstance(meta_resp.json_data.get("file"), dict) else meta_resp.json_data
        version = str((file_info or {}).get("version") or "")
        last_modified = (file_info or {}).get("lastModified")
        raw_path = meta.get("assembled_raw_path")
        if (
            not force_live_fetch
            and version
            and meta.get("version") == version
            and meta.get("lastModified") == last_modified
            and raw_path
            and Path(str(raw_path)).is_file()
        ):
            try:
                cached = json.loads(Path(str(raw_path)).read_text(encoding="utf-8"))
                progress["cache_hit"] = "version_meta"
                return cached, progress, "not_modified"
            except (OSError, json.JSONDecodeError):
                pass
    elif meta_resp.status_code == 429:
        # Still try cache; do not burn Tier 1 if we can avoid it.
        raw_path = meta.get("assembled_raw_path") or meta.get("shallow_raw_path")
        if raw_path and Path(str(raw_path)).is_file():
            try:
                cached = json.loads(Path(str(raw_path)).read_text(encoding="utf-8"))
                progress["cache_hit"] = "tier3_429_served_cache"
                return cached, progress, "not_modified"
            except (OSError, json.JSONDecodeError):
                pass
        return None, progress, "rate_limited"
    elif meta_resp.status_code in (401, 403, 404):
        raise RuntimeError(f"Figma metadata request failed HTTP {meta_resp.status_code}")

    # Exactly one Tier-1 call for the whole file.
    full = client.request(
        "GET",
        f"/files/{file_key}",
        db=db,
        project_id=project_id,
    )
    progress["tier1_calls"] = 1
    progress["steps"].append({"step": "full_file_tier1", "status": full.status_code})
    if full.status_code == 429:
        raw_path = meta.get("assembled_raw_path") or meta.get("shallow_raw_path")
        if raw_path and Path(str(raw_path)).is_file():
            try:
                cached = json.loads(Path(str(raw_path)).read_text(encoding="utf-8"))
                progress["cache_hit"] = "tier1_429_served_cache"
                return cached, progress, "live_shallow"
            except (OSError, json.JSONDecodeError):
                pass
        return None, progress, "rate_limited"
    if full.status_code >= 400 or not full.json_data:
        raise RuntimeError(f"Figma full file request failed HTTP {full.status_code}")

    assembled = full.json_data
    version = str(assembled.get("version") or "")
    last_modified = assembled.get("lastModified")
    dest_dir = data_dir / "figma" / project_slug
    dest_dir.mkdir(parents=True, exist_ok=True)
    raw_path = dest_dir / f"figma_raw_{file_key}.single.json"
    raw_path.write_text(json.dumps(assembled, ensure_ascii=False), encoding="utf-8")
    meta.update(
        {
            "file_key": file_key,
            "version": version,
            "lastModified": last_modified,
            "etag": full.headers.get("etag"),
            "assembled_raw_path": str(raw_path),
            "shallow_raw_path": str(raw_path),
            "plan_tier": full.headers.get("x-figma-plan-tier") or meta.get("plan_tier"),
            "rate_limit_type": full.headers.get("x-figma-rate-limit-type") or meta.get("rate_limit_type"),
            "strategy": "single_file",
            "cached_at": time.time(),
            "outcome": "live",
        }
    )
    save_file_meta(meta_file, meta)
    progress["testable_screens_detected"] = len(
        collect_testable_screen_nodes((assembled.get("document") or {}))
    )
    progress["assembled_frames"] = progress["testable_screens_detected"]
    return assembled, progress, "live"


def _collect_node_ids_and_destinations(node: dict[str, Any]) -> tuple[set[str], set[str]]:
    """Return (present_node_ids, referenced_destination_node_ids) across the document subtree."""
    from app.services.figma_api_parse import _interactions_for, normalize_figma_node_id

    present: set[str] = set()
    dests: set[str] = set()

    def walk(n: dict[str, Any]) -> None:
        if not isinstance(n, dict):
            return
        nid = normalize_figma_node_id(n.get("id"))
        if nid:
            present.add(nid)
        for ix in _interactions_for(n):
            d = ix.get("destinationNodeId")
            if d and not ix.get("stateChange"):
                dests.add(str(d))
        for ch in n.get("children") or []:
            if isinstance(ch, dict):
                walk(ch)

    walk(node)
    return present, dests


def _expand_connected_screens(
    client: FigmaHttpClient,
    *,
    file_key: str,
    document: dict[str, Any],
    db: Session,
    project_id: int,
    progress: dict[str, Any],
    max_hops: int = 2,
    max_total_nodes: int = 25,
) -> list[str]:
    """Auto-discover and batch-fetch missing prototype destination screens within the same file_key."""
    fetched_ids: list[str] = []
    attempted: set[str] = set()
    canvas = (document.get("children") or [None])[0]
    if not isinstance(canvas, dict):
        return fetched_ids
    target_children = canvas.setdefault("children", [])

    for hop in range(max_hops):
        if len(fetched_ids) >= max_total_nodes:
            break
        present, dests = _collect_node_ids_and_destinations(document)
        missing = sorted(d for d in dests if d not in present and d not in attempted)
        remaining = max_total_nodes - len(fetched_ids)
        batch = missing[:remaining]
        if not batch:
            break
        attempted.update(batch)
        resp = client.request(
            "GET",
            f"/files/{file_key}/nodes",
            params={"ids": ",".join(batch)},
            db=db,
            project_id=project_id,
        )
        progress["tier1_calls"] = int(progress.get("tier1_calls") or 0) + 1
        progress.setdefault("steps", []).append(
            {"step": f"connected_screens_hop_{hop + 1}", "requested": len(batch), "status": resp.status_code}
        )
        if resp.status_code != 200 or not isinstance(resp.json_data, dict):
            break
        nodes_map = resp.json_data.get("nodes") or {}
        added_this_hop = 0
        for cid in batch:
            entry = nodes_map.get(cid) or {}
            cnode = entry.get("document")
            if isinstance(cnode, dict) and cnode.get("type") in {"FRAME", "COMPONENT", "INSTANCE", "SECTION", "GROUP"}:
                target_children.append(cnode)
                fetched_ids.append(cid)
                added_this_hop += 1
        if added_this_hop == 0:
            break
    if fetched_ids:
        progress["connected_screens_fetched"] = fetched_ids
    return fetched_ids


def fetch_selected_node(
    client: FigmaHttpClient, *, file_key: str, node_id: str, project_slug: str,
    scope_key: str, data_dir: Path, db: Session, project_id: int,
    force_live_fetch: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any], str]:
    """One exact nodes request (+ bounded connected-screen discovery); preserve original node IDs."""
    meta_file = meta_path_for(project_slug, scope_key, data_dir)
    meta = load_file_meta(meta_file)
    progress: dict[str, Any] = {"strategy": "selected_node", "node_id": node_id, "steps": [], "tier1_calls": 0}
    if not force_live_fetch and time.time() - float(meta.get("cached_at") or 0) < 30:
        path = meta.get("assembled_raw_path")
        if path and Path(str(path)).is_file():
            try:
                cached = json.loads(Path(str(path)).read_text(encoding="utf-8"))
                if cached.get("_portal_scope_node_id") == node_id:
                    progress["cache_hit"] = "recent_scoped_snapshot"
                    return cached, progress, "not_modified"
            except (OSError, ValueError):
                pass
    resp = client.request("GET", f"/files/{file_key}/nodes", params={"ids": node_id}, db=db, project_id=project_id)
    progress["tier1_calls"] = 1
    progress["steps"].append({"step": "selected_node_tier1", "status": resp.status_code})
    if resp.status_code == 429:
        return None, progress, "rate_limited"
    if resp.status_code != 200 or not isinstance(resp.json_data, dict):
        raise RuntimeError(f"Figma selected node request failed HTTP {resp.status_code}")
    payload = resp.json_data
    entry = (payload.get("nodes") or {}).get(node_id) or {}
    node = entry.get("document")
    if not isinstance(node, dict) or str(node.get("id")) != node_id:
        raise RuntimeError("Selected Figma node not returned; check permissions or node URL.")
    if node.get("type") == "DOCUMENT":
        document = node
    elif node.get("type") == "CANVAS":
        document = {"type": "DOCUMENT", "children": [node]}
    elif node.get("type") in {"SECTION", "GROUP", "FRAME", "COMPONENT", "INSTANCE"}:
        document = {"type": "DOCUMENT", "children": [{"type": "CANVAS", "name": "Selected scope (page name unavailable)", "children": [node]}]}
    else:
        raise RuntimeError("Select an application screen, section or page, not an individual element.")
    _expand_connected_screens(
        client,
        file_key=file_key,
        document=document,
        db=db,
        project_id=project_id,
        progress=progress,
    )
    assembled = {k: v for k, v in payload.items() if k != "nodes"}
    assembled.update({"document": document, "_portal_scope_node_id": node_id})
    dest = data_dir / "figma" / project_slug / f"figma_raw_{scope_key}.selected.json"
    save_file_meta(dest, assembled)
    meta.update({"assembled_raw_path": str(dest), "cached_at": time.time(), "strategy": "selected_node", "version": payload.get("version")})
    save_file_meta(meta_file, meta)
    progress["testable_screens_detected"] = len(collect_testable_screen_nodes(document))
    return assembled, progress, "live"


def fetch_figma_document(
    client: FigmaHttpClient,
    *,
    file_key: str,
    project_slug: str,
    data_dir: Path,
    db: Session,
    project_id: int,
    plan_tier: str | None = None,
    rate_limit_type: str | None = None,
    force_live_fetch: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any], str]:
    """Pick Starter-safe single GET vs incremental based on official rate-limit tiers."""
    meta_file = meta_path_for(project_slug, file_key, data_dir)
    meta = load_file_meta(meta_file)
    tier = plan_tier or meta.get("plan_tier")
    rtype = rate_limit_type or meta.get("rate_limit_type")
    strategy = choose_fetch_strategy(plan_tier=str(tier or ""), rate_limit_type=str(rtype or ""))
    if strategy == "single_file":
        return fetch_file_via_single_get(
            client,
            file_key=file_key,
            project_slug=project_slug,
            data_dir=data_dir,
            db=db,
            project_id=project_id,
            force_live_fetch=force_live_fetch,
        )
    return fetch_file_via_incremental_nodes(
        client,
        file_key=file_key,
        project_slug=project_slug,
        data_dir=data_dir,
        db=db,
        project_id=project_id,
        force_live_fetch=force_live_fetch,
    )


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
    force_live_fetch: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any], str]:
    """Returns (assembled_api_payload | None, progress_info, outcome).

    outcome: live | not_modified | rate_limited
    """
    meta_file = meta_path_for(project_slug, file_key, data_dir)
    meta = load_file_meta(meta_file)
    progress: dict[str, Any] = {"steps": []}

    etag = None if force_live_fetch else meta.get("etag")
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
    if not force_live_fetch and meta.get("version") == version and meta.get("lastModified") == last_modified and meta.get("assembled_raw_path"):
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
        # Prefer last successful shallow snapshot over hard-failing the Fetch.
        cached_shallow = meta.get("shallow_raw_path")
        if cached_shallow and Path(str(cached_shallow)).is_file():
            try:
                cached_payload = json.loads(Path(str(cached_shallow)).read_text(encoding="utf-8"))
                progress["shallow_cache_hit"] = True
                return cached_payload, progress, "live_shallow"
            except (OSError, json.JSONDecodeError):
                pass
        # depth=1 metadata often still lists top-level frames — better than zero screens.
        if isinstance(file_meta.get("document"), dict):
            progress["depth1_fallback"] = True
            return file_meta, progress, "live_shallow"
        return None, progress, "rate_limited"
    if shallow.status_code >= 400 or not shallow.json_data:
        raise RuntimeError(f"Figma shallow file request failed HTTP {shallow.status_code}")

    # Persist shallow immediately so a later /nodes 429 still leaves a usable inventory.
    shallow_dir = data_dir / "figma" / project_slug
    shallow_dir.mkdir(parents=True, exist_ok=True)
    shallow_path = shallow_dir / f"figma_shallow_{file_key}.json"
    shallow_path.write_text(json.dumps(shallow.json_data, ensure_ascii=False), encoding="utf-8")
    meta["shallow_raw_path"] = str(shallow_path)
    save_file_meta(meta_file, meta)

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
    shallow_frames_by_id: dict[str, dict[str, Any]] = {}
    for page in canvases:
        for ch in _iter_top_level_frames(page):
            if isinstance(ch, dict) and ch.get("id"):
                shallow_frames_by_id[str(ch["id"])] = ch

    def _fetch_node_ids(id_list: list[str], step_name: str) -> str | None:
        # Small batches for Starter — large /nodes batches are what trip HTTP 429.
        batch_size = 3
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

    def _assemble(outcome_name: str) -> tuple[dict[str, Any], dict[str, Any], str]:
        # Prefer deep /nodes docs; fall back to shallow depth=2 frames so Starter 429
        # still yields a usable screen inventory instead of zero screens.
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
                if fid in placed_ids:
                    continue
                node = nodes_by_id.get(fid) or shallow_frames_by_id.get(fid)
                if node is not None:
                    page_children.append(node)
                    placed_ids.add(fid)
            rebuilt_canvases.append(
                {
                    **{k: v for k, v in page.items() if k != "children"},
                    "children": page_children,
                }
            )
        extra_nodes = [doc for nid, doc in nodes_by_id.items() if nid not in placed_ids]
        if extra_nodes and rebuilt_canvases:
            rebuilt_canvases[0]["children"].extend(extra_nodes)

        assembled_local = {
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
        progress["deep_nodes"] = len(nodes_by_id)
        progress["shallow_fallback_frames"] = max(0, len(placed_ids) - len(nodes_by_id))
        progress["testable_screens_detected"] = len(
            collect_testable_screen_nodes(assembled_local.get("document") or {})
        )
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
                "outcome": outcome_name,
            }
        )
        save_file_meta(meta_file, meta)
        return assembled_local, progress, outcome_name

    nodes_hit_limit = _fetch_node_ids(frame_ids, "nodes_batch") == "rate_limited"
    if nodes_hit_limit:
        progress["shallow_fallback"] = True
        return _assemble("live_shallow")

    # Follow-up fetch for any prototype destinationId outside initial frame scope
    referenced_dests: set[str] = set()
    for doc_node in nodes_by_id.values():
        _collect_referenced_destination_ids(doc_node, referenced_dests)
    missing_dest_ids = sorted(d for d in referenced_dests if d not in nodes_by_id)
    if missing_dest_ids:
        progress["cross_node_destinations_fetched"] = len(missing_dest_ids)
        if _fetch_node_ids(missing_dest_ids, "nodes_cross_dest_batch") == "rate_limited":
            progress["shallow_fallback"] = True
            return _assemble("live_shallow")

    return _assemble("live")