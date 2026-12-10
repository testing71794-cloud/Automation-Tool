"""Deterministic Figma change detection (hash + screen/node diffs, no AI)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import FigmaVersion, Project, Screen
from app.services.figma_client import parse_figma_file_key, resolve_figma_token, token_status
from app.services.figma_ingest import (
    _design_node_id,
    _load_screens_from_export,
    _sha256_file,
    resolve_export_path,
)


def _screen_content_hash(screen: dict[str, Any]) -> str:
    if screen.get("contentHash"):
        return str(screen["contentHash"])
    fingerprint = {
        "id": screen.get("id") or screen.get("screen_id"),
        "name": screen.get("name") or screen.get("originalName"),
        "node": screen.get("rawFigmaNodeId") or screen.get("code") or screen.get("figmaNodeId"),
        "components": [
            {
                "id": c.get("id") or c.get("key"),
                "name": c.get("name") or c.get("element_name"),
                "type": c.get("type") or c.get("element_type"),
                "expected": c.get("expectedBehavior") or c.get("expected_copy"),
            }
            for c in (screen.get("components") or [])
            if isinstance(c, dict)
        ],
    }
    blob = json.dumps(fingerprint, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _index_screens(screens: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for sc in screens:
        if not isinstance(sc, dict):
            continue
        node_id = _design_node_id(sc)
        out[node_id] = {
            "node_id": node_id,
            "name": sc.get("name") or sc.get("originalName"),
            "content_hash": _screen_content_hash(sc),
            "element_count": len(sc.get("components") or []),
        }
    return out


def _db_screen_index(db: Session, project_id: int) -> dict[str, dict[str, Any]]:
    rows = db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        fp_hash = None
        if row.fingerprint:
            try:
                fp_hash = hashlib.sha256(row.fingerprint.encode("utf-8")).hexdigest()
            except Exception:  # noqa: BLE001
                fp_hash = hashlib.sha256((row.fingerprint or "").encode("utf-8", errors="ignore")).hexdigest()
        out[row.figma_node_id] = {
            "node_id": row.figma_node_id,
            "name": row.name,
            "content_hash": fp_hash or f"db:{row.id}:{row.updated_at}",
            "element_count": None,
            "screen_code": row.screen_code,
        }
    return out


def _diff_indexes(
    baseline: dict[str, dict[str, Any]],
    candidate: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    base_ids = set(baseline)
    cand_ids = set(candidate)
    added = sorted(cand_ids - base_ids)
    removed = sorted(base_ids - cand_ids)
    changed: list[str] = []
    for node_id in sorted(base_ids & cand_ids):
        if baseline[node_id].get("content_hash") != candidate[node_id].get("content_hash"):
            changed.append(node_id)
    return {
        "screens_added": len(added),
        "screens_removed": len(removed),
        "screens_changed": len(changed),
        "screens_unchanged": len(base_ids & cand_ids) - len(changed),
        "nodes_added": added[:50],
        "nodes_removed": removed[:50],
        "nodes_changed": changed[:50],
        "changed_screen_count": len(added) + len(removed) + len(changed),
        "changed_node_count": len(added) + len(removed) + len(changed),
    }


def check_figma_changes(
    db: Session,
    project: Project,
    *,
    path: str | Path | None = None,
    compare_to: str = "last_export",
) -> dict[str, Any]:
    """Compare candidate export vs last archived export and/or DB screens.

    compare_to:
      - last_export: hash + screen diff vs latest FigmaVersion.export_path (or DB if missing)
      - disk: candidate path vs resolve_export_path() default on-disk export
      - db: candidate vs current Screen fingerprints
    """
    try:
        candidate_path, source_kind = resolve_export_path(path)
    except FileNotFoundError as exc:
        return {
            "ok": False,
            "has_changes": None,
            "message": str(exc),
            "token": token_status(db, project.id),
        }

    candidate_hash = _sha256_file(candidate_path)
    candidate_data = json.loads(candidate_path.read_text(encoding="utf-8"))
    try:
        candidate_screens = _load_screens_from_export(candidate_data, source_kind)
    except ValueError as exc:
        return {
            "ok": False,
            "has_changes": None,
            "candidate_path": str(candidate_path),
            "candidate_hash": candidate_hash,
            "message": str(exc),
            "token": token_status(db, project.id),
        }
    candidate_index = _index_screens(candidate_screens)

    from app.services.figma_ingest import primary_version_clause

    latest = db.scalar(
        select(FigmaVersion)
        .where(FigmaVersion.project_id == project.id, primary_version_clause())
        .order_by(FigmaVersion.fetched_at.desc())
    )

    baseline_kind = compare_to
    baseline_hash: str | None = None
    baseline_path: str | None = None
    baseline_index: dict[str, dict[str, Any]]

    if compare_to == "db" or (compare_to == "last_export" and (not latest or not latest.export_path)):
        baseline_kind = "db_screens"
        baseline_index = _db_screen_index(db, project.id)
        baseline_hash = latest.source_hash if latest else None
        baseline_path = latest.export_path if latest else None
        # DB fingerprints are not contentHash-compatible — compare membership only.
        for node_id, meta in baseline_index.items():
            meta["content_hash"] = f"node:{node_id}"
        for node_id, meta in candidate_index.items():
            meta["content_hash"] = f"node:{node_id}"
    elif compare_to == "disk":
        try:
            disk_path, disk_kind = resolve_export_path(None)
        except FileNotFoundError as exc:
            return {
                "ok": False,
                "has_changes": None,
                "message": str(exc),
                "token": token_status(db, project.id),
            }
        if Path(disk_path).resolve() == Path(candidate_path).resolve() and path:
            # Explicit path vs default disk — if same file, still report.
            pass
        baseline_path = str(disk_path)
        baseline_hash = _sha256_file(disk_path)
        disk_data = json.loads(disk_path.read_text(encoding="utf-8"))
        baseline_index = _index_screens(_load_screens_from_export(disk_data, disk_kind))
        baseline_kind = f"disk:{disk_kind}"
    else:
        # last_export
        if not latest:
            baseline_kind = "none"
            baseline_index = {}
            baseline_hash = None
            baseline_path = None
        elif latest.export_path and Path(latest.export_path).is_file():
            baseline_path = latest.export_path
            baseline_hash = latest.source_hash
            if baseline_hash == candidate_hash:
                baseline_index = candidate_index  # identical file
            else:
                base_data = json.loads(Path(latest.export_path).read_text(encoding="utf-8"))
                # Infer source kind from archived export shape
                kind = "downloads_export"
                if isinstance(base_data, dict) and "figma_screens" in base_data:
                    kind = "coverage_ledger"
                elif isinstance(base_data, dict) and not ((base_data.get("analysis") or {}).get("screens")):
                    if isinstance(base_data.get("screens"), list):
                        kind = "downloads_export"
                baseline_index = _index_screens(_load_screens_from_export(base_data, kind))
            baseline_kind = "last_export"
        else:
            baseline_kind = "db_screens"
            baseline_index = _db_screen_index(db, project.id)
            baseline_hash = latest.source_hash
            baseline_path = latest.export_path

    file_hash_equal = bool(baseline_hash and baseline_hash == candidate_hash)
    if file_hash_equal and baseline_kind in {"last_export", "disk"}:
        diff = {
            "screens_added": 0,
            "screens_removed": 0,
            "screens_changed": 0,
            "screens_unchanged": len(candidate_index),
            "nodes_added": [],
            "nodes_removed": [],
            "nodes_changed": [],
            "changed_screen_count": 0,
            "changed_node_count": 0,
        }
        has_changes = False
        message = "No changes: candidate export hash matches baseline."
    else:
        diff = _diff_indexes(baseline_index, candidate_index)
        has_changes = diff["changed_screen_count"] > 0 or not file_hash_equal
        if not has_changes:
            message = "No screen/node changes detected."
        else:
            message = (
                f"Changes detected: +{diff['screens_added']} / -{diff['screens_removed']} / "
                f"~{diff['screens_changed']} screens "
                f"(nodes changed={diff['changed_node_count']})."
            )

    return {
        "ok": True,
        "has_changes": has_changes,
        "file_hash_equal": file_hash_equal,
        "candidate_path": str(candidate_path),
        "candidate_hash": candidate_hash,
        "candidate_screen_count": len(candidate_index),
        "baseline_kind": baseline_kind,
        "baseline_path": baseline_path,
        "baseline_hash": baseline_hash,
        "baseline_screen_count": len(baseline_index),
        "last_figma_version_id": latest.id if latest else None,
        "file_key": project.figma_file_key
        or (parse_figma_file_key(project.figma_file_url) if project.figma_file_url else None)
        or (latest.file_key if latest else None),
        "diff": diff,
        "message": message,
        "token": token_status(db, project.id),
        "live_fetch_available": bool(resolve_figma_token(db, project.id)),
    }
