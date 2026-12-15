"""Universal single-screen live Figma refresh service (all projects).

Fetches the latest node document for ONE screen directly from live Figma REST
(`GET /v1/files/{file_key}/nodes?ids={screen_figma_node_id}`), restores the
screen if it was previously soft-removed, updates its Element rows and exact
Figma Automation IDs, and re-syncs `figma_extracted` locators while preserving
existing approved/verified runtime or developer evidence.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Element, FigmaVersion, Locator, NavFlow, Project, Screen
from app.services.dashboard_cache import invalidate_dashboard_cache
from app.services.figma_api_parse import (
    _extract_screen,
    layer_name_automation_id,
    normalize_figma_node_id,
)
from app.services.figma_client import resolve_figma_token
from app.services.figma_rate_limit import FigmaHttpClient


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _resolve_file_key_for_screen(db: Session, project_id: int, screen: Screen) -> str | None:
    """Resolve the Figma file_key for a screen from its version row or latest project fetch."""
    if screen.figma_version_id:
        fv = db.get(FigmaVersion, screen.figma_version_id)
        if fv and fv.file_key and "," not in fv.file_key:
            return fv.file_key.strip()
    # Fall back to latest single-file FigmaVersion for the project
    for fv in db.scalars(
        select(FigmaVersion)
        .where(FigmaVersion.project_id == project_id)
        .order_by(FigmaVersion.id.desc())
    ).all():
        fk = (fv.file_key or "").strip()
        if fk and "," not in fk:
            return fk
    return None


def _upsert_elements_from_live_node(
    db: Session,
    *,
    project_id: int,
    screen: Screen,
    doc_node: dict[str, Any],
) -> tuple[int, int]:
    """Deterministically extract Element rows from a live Figma node document using `_extract_screen`.
    Returns (inserted_or_updated_count, automation_id_count)."""
    node_to_screen: dict[str, str] = {}
    extracted_rows, _id_report = _extract_screen(
        doc_node,
        page_name=screen.module_name,
        parent_screen_id=None,
        node_to_screen=node_to_screen,
    )
    records: list[dict[str, Any]] = []
    if extracted_rows:
        records = list(extracted_rows[0].get("components") or [])
    all_existing = list(
        db.scalars(
            select(Element)
            .where(
                Element.project_id == project_id,
                Element.screen_id == screen.id,
            )
            .execution_options(include_removed_screens=True)
        ).all()
    )
    existing_by_node = {
        (e.figma_component_node or "").strip(): e
        for e in all_existing
        if e.figma_component_node
    }
    existing_by_key = {(e.element_key or "").strip(): e for e in all_existing if e.element_key}
    updated = 0
    aid_count = 0
    seen_keys: set[str] = set()
    for rec in records:
        node_id = str(rec.get("figmaNodeId") or rec.get("id") or rec.get("nodeId") or "").strip()
        if not node_id:
            continue
        name = str(rec.get("name") or rec.get("label") or "").strip()[:512]
        copy = str(rec.get("text") or rec.get("expectedCopy") or "").strip() or None
        aid = str(rec.get("automationId") or rec.get("locatorId") or "").strip() or layer_name_automation_id(name)
        if aid:
            aid_count += 1
        raw_key = (aid or name or node_id).strip()[:240]
        el = existing_by_node.get(node_id) or existing_by_key.get(raw_key)
        el_key = el.element_key if el is not None and not aid else raw_key
        n = 1
        while el_key in seen_keys or (el is None and el_key in existing_by_key):
            n += 1
            el_key = f"{raw_key}#{n}"
        seen_keys.add(el_key)

        bounds_obj = rec.get("bounds") if isinstance(rec.get("bounds"), dict) else {}
        bounds_obj = dict(bounds_obj)
        bounds_obj["_portal"] = {
            "automationId": aid or None,
            "locatorId": aid or None,
            "refreshedFromLiveFigma": True,
            "refreshedAt": _utcnow().isoformat(),
        }
        if el is not None:
            el.figma_component_node = node_id
            el.name = name or el.name
            el.expected_copy = copy if copy is not None else el.expected_copy
            el.bounds = json.dumps(bounds_obj, ensure_ascii=False)
            el.screen_removed = False
            if el_key != el.element_key and el_key not in existing_by_key:
                existing_by_key.pop(el.element_key, None)
                el.element_key = el_key
            existing_by_key[el.element_key] = el
            existing_by_node[node_id] = el
        else:
            el = Element(
                project_id=project_id,
                screen_id=screen.id,
                element_key=el_key,
                name=name or el_key,
                expected_copy=copy,
                figma_component_node=node_id,
                bounds=json.dumps(bounds_obj, ensure_ascii=False),
                screen_removed=False,
            )
            db.add(el)
            existing_by_key[el_key] = el
            existing_by_node[node_id] = el
        updated += 1
    return updated, aid_count


def refresh_screen_from_figma(
    db: Session,
    project_id: int,
    screen_id: int,
    *,
    file_key: str | None = None,
    platform: str = "android",
    restore_if_removed: bool = True,
) -> dict[str, Any]:
    """Fetch latest changes for ONE screen from live Figma REST and sync its locators."""
    screen = db.scalar(
        select(Screen)
        .where(Screen.id == screen_id, Screen.project_id == project_id)
        .execution_options(include_removed_screens=True)
    )
    if screen is None:
        return {"ok": False, "status": "not_found", "message": f"Screen #{screen_id} not found in project {project_id}."}

    node_id = normalize_figma_node_id(screen.figma_node_id)
    if not node_id:
        return {"ok": False, "status": "no_figma_node", "message": f"Screen '{screen.name}' has no Figma node ID."}

    eff_file_key = (file_key or "").strip() or _resolve_file_key_for_screen(db, project_id, screen)
    if not eff_file_key:
        return {"ok": False, "status": "no_file_key", "message": "No Figma file key configured for this screen/project."}

    token = resolve_figma_token(db)
    if not token:
        return {"ok": False, "status": "no_token", "message": "No Figma access token configured in portal settings."}

    client = FigmaHttpClient(token)
    resp = client.request(
        "GET",
        f"/files/{eff_file_key}/nodes",
        params={"ids": node_id},
        db=db,
        project_id=project_id,
    )
    if resp.status_code == 429:
        return {
            "ok": False,
            "status": "rate_limited",
            "screen_id": screen.id,
            "screen_name": screen.name,
            "figma_node_id": node_id,
            "file_key": eff_file_key,
            "message": "Figma API rate-limited (HTTP 429). Retry later; existing data preserved.",
        }
    if resp.status_code >= 400 or not resp.json_data:
        return {
            "ok": False,
            "status": "figma_error",
            "http_status": resp.status_code,
            "screen_id": screen.id,
            "screen_name": screen.name,
            "figma_node_id": node_id,
            "file_key": eff_file_key,
            "message": f"Figma API request failed (HTTP {resp.status_code}).",
        }

    nodes_map = resp.json_data.get("nodes") or {}
    entry = nodes_map.get(node_id) or {}
    doc_node = entry.get("document") if isinstance(entry, dict) else None
    if not isinstance(doc_node, dict):
        return {
            "ok": False,
            "status": "node_missing_in_figma",
            "screen_id": screen.id,
            "figma_node_id": node_id,
            "file_key": eff_file_key,
            "message": f"Node {node_id} was not returned by Figma file {eff_file_key}.",
        }

    restored = False
    if restore_if_removed and screen.removed_at is not None:
        screen.removed_at = None
        screen.removed_by = None
        screen.removed_reason = None
        restored = True
        for loc_row in db.scalars(
            select(Locator).where(Locator.project_id == project_id, Locator.screen_id == screen.id)
        ).all():
            loc_row.screen_removed = False
        for nf_row in db.scalars(
            select(NavFlow).where(
                NavFlow.project_id == project_id,
                (NavFlow.from_screen_id == screen.id) | (NavFlow.to_screen_id == screen.id),
            )
        ).all():
            nf_row.screen_removed = False

    if doc_node.get("name"):
        screen.name = str(doc_node["name"])[:512]
    elements_updated, aid_count = _upsert_elements_from_live_node(
        db, project_id=project_id, screen=screen, doc_node=doc_node
    )
    db.commit()

    from app.services.figma_locator_sync import sync_figma_locators_for_platforms

    # Refresh both platform locator rows from the same Figma evidence (strategy differs by platform).
    multi = sync_figma_locators_for_platforms(db, project_id, platforms=("android", "ios"))
    sync_res = (multi.get("by_platform") or {}).get((platform or "android").strip().lower(), multi)
    sync_res = {**sync_res, "multi_platform": {"platforms": multi.get("platforms"), "added_count": multi.get("added_count")}}
    invalidate_dashboard_cache(project_id)

    return {
        "ok": True,
        "status": "refreshed_live",
        "source": "live_figma",
        "project_id": project_id,
        "screen_id": screen.id,
        "screen_code": screen.screen_code,
        "screen_name": screen.name,
        "figma_node_id": node_id,
        "file_key": eff_file_key,
        "restored_from_removed": restored,
        "elements_updated": elements_updated,
        "automation_ids_found": aid_count,
        "locator_sync": {
            "inserted": sync_res.get("inserted", 0),
            "updated": sync_res.get("updated", 0),
            "total_screen_locators": len(
                list(
                    db.scalars(
                        select(Locator.id).where(
                            Locator.project_id == project_id,
                            Locator.screen_id == screen.id,
                            Locator.platform == platform,
                        )
                    ).all()
                )
            ),
        },
        "message": (
            f"Refreshed '{screen.name}' ({node_id}) from live Figma: "
            f"{elements_updated} element(s), {aid_count} Automation ID(s)"
            + (" (restored from removed)" if restored else "")
            + "."
        ),
    }
