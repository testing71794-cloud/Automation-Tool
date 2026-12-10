"""ZERO-AI Figma preview + prototype metadata from archived exports only (never inferred)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import DATA_DIR
from app.models import FigmaVersion, Screen
from app.services.figma_ingest import FIGMA_SCREENS_SUMMARY, _load_screens_from_export

_PREVIEW_FIELD_KEYS = (
    "previewUrl",
    "previewPath",
    "preview_path",
    "imagePath",
    "image_path",
    "thumbnailUrl",
    "screenshotPath",
    "png_path",
)

_TRANSITION_FIELD_KEYS = (
    "prototypeTransitions",
    "prototypeTransitionsJson",
    "prototype_links",
)

_CONNECTION_PASS_THROUGH = frozenset(
    {
        "id",
        "type",
        "trigger",
        "action",
        "destinationId",
        "destinationNodeId",
        "destinationName",
        "transition",
        "navigation",
        "gesture",
        "overlay",
    }
)


def _normalize_key(value: str | None) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    return text.lower() if text else None


def _node_id_variants(value: str | None) -> set[str]:
    nk = _normalize_key(value)
    if not nk:
        return set()
    variants = {nk}
    if ":" in nk:
        variants.add(nk.replace(":", "-", 1))
    elif "-" in nk:
        left, right = nk.split("-", 1)
        if left.isdigit() and right.isdigit():
            variants.add(f"{left}:{right}")
    return variants


def _screen_match_keys(screen: Screen) -> set[str]:
    keys: set[str] = set()
    for val in (screen.figma_node_id, screen.screen_code, screen.name):
        keys.update(_node_id_variants(val))
    return keys


def _export_match_keys(row: dict[str, Any]) -> set[str]:
    keys: set[str] = set()
    for field in (
        "id",
        "screen_id",
        "rawFigmaNodeId",
        "code",
        "figmaNodeId",
        "node",
        "name",
        "originalName",
        "displayScreenName",
    ):
        keys.update(_node_id_variants(row.get(field)))
    return keys


def _find_export_row(export_screens: list[dict[str, Any]], screen: Screen) -> dict[str, Any] | None:
    want = _screen_match_keys(screen)
    if not want:
        return None
    for row in export_screens:
        if want & _export_match_keys(row):
            return row
    return None


def _safe_data_file(path_text: str) -> Path | None:
    text = path_text.strip()
    if not text:
        return None
    if text.lower().startswith(("http://", "https://", "data:")):
        return None
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = (DATA_DIR / text).resolve()
    else:
        candidate = candidate.resolve()
    try:
        candidate.relative_to(DATA_DIR.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def preview_file_api_url(rel_to_data: str) -> str:
    normalized = rel_to_data.replace("\\", "/").lstrip("/")
    return f"/api/figma/preview-file?path={quote(normalized, safe='/')}"


def resolve_preview_ref(value: str | None) -> tuple[str | None, str | None]:
    """Return (preview_url, source_field_hint). HTTP(S) passthrough; local files under data/."""
    if not value or not str(value).strip():
        return None, None
    text = str(value).strip()
    if text.lower().startswith(("http://", "https://")):
        return text, "remote_url"
    local = _safe_data_file(text)
    if local:
        rel = local.resolve().relative_to(DATA_DIR.resolve())
        return preview_file_api_url(str(rel)), "local_file"
    return None, None


def _first_preview_from_mapping(row: dict[str, Any]) -> tuple[str | None, str | None]:
    for key in _PREVIEW_FIELD_KEYS:
        if key not in row:
            continue
        url, kind = resolve_preview_ref(row.get(key))
        if url:
            return url, key if kind else key
    return None, None


def _parse_transition_list(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    data = raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return []
    if not isinstance(data, list):
        return []
    out: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        cleaned = {k: item[k] for k in _CONNECTION_PASS_THROUGH if k in item}
        if cleaned:
            out.append(cleaned)
    return out


def prototype_connections_from_export(export_row: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not export_row:
        return []
    for key in _TRANSITION_FIELD_KEYS:
        if key in export_row:
            return _parse_transition_list(export_row.get(key))
    return []


def _load_screens_from_path(path: Path) -> list[dict[str, Any]] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    try:
        kind = "coverage_ledger" if path.name == "coverage_ledger.json" else "export"
        if isinstance(data, list):
            kind = "suite_build_summary"
        elif isinstance(data, dict) and isinstance(data.get("document"), dict):
            from app.services.figma_api_parse import normalize_any_figma_json

            data = normalize_any_figma_json(data)
        return _load_screens_from_export(data, kind)
    except (ValueError, TypeError):
        return None


def _load_export_screens(
    db: Session,
    project_id: int,
    *,
    preferred_version_id: int | None = None,
    screen: Screen | None = None,
) -> tuple[list[dict[str, Any]], str | None, int | None]:
    """Resolve screen preview against the exact imported snapshot first, then all project versions."""
    versions = list(
        db.scalars(
            select(FigmaVersion)
            .where(FigmaVersion.project_id == project_id, FigmaVersion.export_path.is_not(None))
            .order_by(FigmaVersion.fetched_at.desc(), FigmaVersion.id.desc())
        ).all()
    )
    ordered: list[FigmaVersion] = []
    if preferred_version_id is not None:
        exact = [v for v in versions if v.id == preferred_version_id]
        rest = [v for v in versions if v.id != preferred_version_id]
        ordered = exact + rest
    else:
        ordered = versions

    seen: set[str] = set()
    first_non_empty: tuple[list[dict[str, Any]], str, int | None] | None = None
    for ver in ordered:
        if not ver.export_path:
            continue
        path = Path(ver.export_path)
        key = str(path.resolve())
        if key in seen:
            continue
        seen.add(key)
        screens = _load_screens_from_path(path)
        if screens is None:
            continue
        if screen is not None and _find_export_row(screens, screen) is not None:
            return screens, str(path), ver.id
        if first_non_empty is None and screens:
            first_non_empty = (screens, str(path), ver.id)

    if first_non_empty is not None:
        return first_non_empty

    # Legacy fallback only when project has no archived FigmaVersion rows at all.
    if not versions and FIGMA_SCREENS_SUMMARY.is_file():
        screens = _load_screens_from_path(FIGMA_SCREENS_SUMMARY)
        if screens:
            return screens, str(FIGMA_SCREENS_SUMMARY), None
    return [], None, None


def export_screens_for_project(db: Session, project_id: int) -> tuple[list[dict[str, Any]], str | None]:
    screens, source, _vid = _load_export_screens(db, project_id)
    return screens, source


def element_preview_from_component(comp: dict[str, Any]) -> tuple[str | None, str | None]:
    return _first_preview_from_mapping(comp)


def build_screen_preview(db: Session, screen: Screen) -> dict[str, Any]:
    export_screens, export_source, snapshot_version_id = _load_export_screens(
        db,
        screen.project_id,
        preferred_version_id=screen.figma_version_id,
        screen=screen,
    )
    export_row = _find_export_row(export_screens, screen)

    preview_url, preview_field = _first_preview_from_mapping(export_row or {})
    connections = prototype_connections_from_export(export_row)

    unavailable: str | None = None
    if not export_screens:
        unavailable = (
            "No archived Figma export for this project. Fetch or ingest a file to enable previews."
        )
    elif not export_row:
        unavailable = "Screen not found in the imported Figma snapshot — preview unavailable."
    elif not preview_url:
        unavailable = "No preview image path in archived export for this screen."

    components_by_key: dict[str, dict[str, Any]] = {}
    if export_row:
        for comp in export_row.get("components") or []:
            if not isinstance(comp, dict):
                continue
            for ident in (
                comp.get("id"),
                comp.get("component_node"),
                comp.get("element_key"),
                comp.get("name"),
            ):
                nk = _normalize_key(str(ident) if ident is not None else None)
                if nk and nk not in components_by_key:
                    components_by_key[nk] = comp

    return {
        "screen_id": screen.id,
        "figma_node_id": screen.figma_node_id,
        "screen_code": screen.screen_code,
        "name": screen.name,
        "export_matched": export_row is not None,
        "export_source": export_source,
        "snapshot_version_id": snapshot_version_id,
        "preview_url": preview_url,
        "preview_field": preview_field,
        "preview_available": bool(preview_url),
        "preview_unavailable_reason": None if preview_url else unavailable,
        "prototype_connections": connections,
        "prototype_connections_source": "archived_export" if connections else None,
        "prototype_connections_note": (
            None
            if connections
            else (
                "No Figma prototype connections in archived export for this screen "
                "(connections are never inferred)."
            )
        ),
        "export_component_index_size": len(components_by_key),
        "export_component_by_key": components_by_key,
    }


def enrich_element_previews(
    preview_ctx: dict[str, Any], elements: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    index: dict[str, dict[str, Any]] = preview_ctx.get("export_component_by_key") or {}
    enriched: list[dict[str, Any]] = []
    for el in elements:
        row = dict(el)
        comp = None
        for ident in (el.get("figma_component_node"), el.get("element_key"), el.get("name")):
            nk = _normalize_key(str(ident) if ident is not None else None)
            if nk and nk in index:
                comp = index[nk]
                break
        url, field = element_preview_from_component(comp or {})
        row["preview_url"] = url
        row["preview_field"] = field
        row["text"] = el.get("expected_copy")
        enriched.append(row)
    return enriched