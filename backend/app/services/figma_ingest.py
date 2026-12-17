"""Deterministic Figma export → Screens/Elements ingest (no paid AI)."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import DATA_DIR
from app.models import AppConfig, Element, FigmaVersion, Locator, NavFlow, QAClarification, Screen, TestCase

SCOPE_VALIDATION_KEY = "figma_scope_validation_last"

# Supplement exports (e.g. frames fetched via the Figma MCP) add screens next to the primary
# export; they must never become the project's "latest export" for re-ingest/nav/locator sync.
SUPPLEMENT_NOTE_PREFIX = "supplement:"


def primary_version_clause():
    return or_(FigmaVersion.notes.is_(None), FigmaVersion.notes.not_like(f"{SUPPLEMENT_NOTE_PREFIX}%"))

# Optional legacy fallback via MAP_LEGACY_FIGMA_EXPORT (never a hardcoded Windows path).
def _legacy_figma_export() -> Path | None:
    from app.services.host_platform import legacy_figma_export_path

    return legacy_figma_export_path()


DEFAULT_FIGMA_EXPORT = _legacy_figma_export()  # Path | None — may be absent on any host
SUITE_BUILD_DIR = DATA_DIR / "suite_build"
COVERAGE_LEDGER = SUITE_BUILD_DIR / "coverage_ledger.json"
FIGMA_SCREENS_SUMMARY = SUITE_BUILD_DIR / "figma_screens_summary.json"

_SCREEN_CODE_RE = re.compile(r"^([A-Z]{2}_\d{2}[A-Z](?:\.\d+)?)")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _json_dumps(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class GlobalLegacySourceRequired(FileNotFoundError):
    """No project-scoped source exists; the shared legacy (HP Sprocket) source needs explicit consent."""

    code = "global_legacy_source_requires_confirmation"


def _project_archived_export(db: Session, project_id: int) -> Path | None:
    rows = db.scalars(
        select(FigmaVersion)
        .where(FigmaVersion.project_id == project_id, FigmaVersion.export_path.is_not(None), primary_version_clause())
        .order_by(FigmaVersion.id.desc())
    ).all()
    for fv in rows:
        p = Path(fv.export_path)
        if p.is_file() and p.suffix.lower() == ".json":
            return p
    return None


def resolve_export_path(
    path: str | Path | None = None,
    *,
    db: Session | None = None,
    project_id: int | None = None,
    allow_global_legacy: bool | None = None,
) -> tuple[Path, str]:
    """Return (path, source_kind).

    Order: explicit path -> the project's own latest archived Figma export -> shared legacy
    sources (Downloads export / data/suite_build), which are only used with explicit consent when a
    project is given so one project's Figma data is never ingested into another project silently.
    """
    if path:
        candidate = Path(path)
        if not candidate.is_file():
            raise FileNotFoundError(f"Figma export not found: {candidate}")
        return candidate, "explicit"

    if db is not None and project_id is not None:
        archived = _project_archived_export(db, project_id)
        if archived is not None:
            return archived, "project_archive"
        if not allow_global_legacy:
            raise GlobalLegacySourceRequired(
                "No Figma export archived for this project. Use Fetch from Figma or Import Figma JSON, "
                "or confirm loading the shared legacy source (data/suite_build / Downloads export)."
            )

    legacy = DEFAULT_FIGMA_EXPORT if DEFAULT_FIGMA_EXPORT is not None else _legacy_figma_export()
    if legacy is not None and legacy.is_file():
        return legacy, "downloads_export"

    if FIGMA_SCREENS_SUMMARY.is_file():
        return FIGMA_SCREENS_SUMMARY, "suite_build_summary"

    if COVERAGE_LEDGER.is_file():
        return COVERAGE_LEDGER, "coverage_ledger"

    raise FileNotFoundError(
        "No Figma export found. Expected Downloads JSON, figma_screens_summary.json, "
        "or coverage_ledger.json under data/suite_build."
    )


def _extract_screen_code(name: str | None, screen_id: str, used: set[str]) -> str:
    base = None
    if name:
        compact = name.replace(" ", "_")
        match = _SCREEN_CODE_RE.match(compact)
        if match:
            base = match.group(1)
        else:
            token = name.split(" ")[0].strip()
            if token:
                base = token[:120]
    if not base:
        base = screen_id[:120]
    code = base
    if code in used:
        suffix = screen_id[-8:] if len(screen_id) >= 8 else screen_id
        code = f"{base}__{suffix}"
    used.add(code)
    return code


def _archive_export(project_slug: str, source: Path, source_hash: str) -> Path:
    dest_dir = DATA_DIR / "figma" / project_slug
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{source.stem}.{source_hash[:12]}{source.suffix or '.json'}"
    if not dest.exists():
        shutil.copy2(source, dest)
    return dest


def _load_screens_from_export(data: dict[str, Any] | list[Any], source_kind: str) -> list[dict[str, Any]]:
    if source_kind == "coverage_ledger":
        assert isinstance(data, dict)
        rows = data.get("figma_screens") or []
        elements = data.get("figma_elements") or []
        by_screen: dict[str, list[dict[str, Any]]] = {}
        for el in elements:
            sname = el.get("screen_name") or ""
            by_screen.setdefault(sname, []).append(
                {
                    "id": el.get("component_node") or el.get("key"),
                    "name": el.get("element_name"),
                    "type": el.get("element_type"),
                    "expectedBehavior": el.get("expected_copy") or el.get("expected_state"),
                    "visible": True,
                }
            )
        screens: list[dict[str, Any]] = []
        for row in rows:
            name = row.get("name")
            screens.append(
                {
                    "id": row.get("screen_id") or row.get("key"),
                    "name": name,
                    "originalName": name,
                    "code": row.get("node"),
                    "rawFigmaNodeId": row.get("node"),
                    "figmaNodeId": row.get("node"),
                    "screenCodePrefix": None,
                    "fileKey": None,
                    "components": by_screen.get(name or "", []),
                    "bounds": None,
                }
            )
        return screens

    if isinstance(data, list):
        return [
            {
                **row,
                "components": row.get("components") or [],
                "rawFigmaNodeId": row.get("rawFigmaNodeId") or row.get("code") or row.get("figmaNodeId"),
            }
            for row in data
            if isinstance(row, dict)
        ]

    analysis = data.get("analysis") if isinstance(data, dict) else None
    if isinstance(analysis, dict) and isinstance(analysis.get("screens"), list):
        return list(analysis["screens"])
    if isinstance(data, dict) and isinstance(data.get("screens"), list):
        return list(data["screens"])
    raise ValueError("Unsupported Figma JSON shape: no analysis.screens")


def _file_keys_from_payload(data: Any, screens: list[dict[str, Any]]) -> str:
    keys: list[str] = []
    if isinstance(data, dict):
        for node in data.get("figmaNodes") or []:
            fk = node.get("fileKey")
            if fk and fk not in keys:
                keys.append(str(fk))
    for sc in screens:
        fk = sc.get("fileKey") or sc.get("figmaFileKey")
        if fk and str(fk) not in keys:
            keys.append(str(fk))
    return ",".join(keys) if keys else "unknown"


def _version_id_from_payload(data: Any, source: Path) -> str:
    if isinstance(data, dict):
        exported = data.get("exportedAt")
        if exported:
            return str(exported)
        nodes = data.get("figmaNodes") or []
        versions = [str(n.get("versionNumber")) for n in nodes if n.get("versionNumber") is not None]
        if versions:
            return "v:" + ",".join(sorted(set(versions)))
    return source.stem


def _from_supplement(screen: Screen) -> bool:
    """Screens created by an earlier supplement (e.g. frame-only MCP frames) may receive their elements later."""
    try:
        prov = (json.loads(screen.fingerprint or "{}") or {}).get("provenance") or {}
    except (TypeError, ValueError):
        return False
    return prov.get("source") == "figma_mcp"


def _design_node_id(screen: dict[str, Any]) -> str:
    """Stable unique node id for upsert: export screen id, else raw/code."""
    for key in ("id", "screen_id"):
        val = screen.get(key)
        if val:
            return str(val).strip()
    for key in ("rawFigmaNodeId", "code", "node", "figmaNodeId"):
        val = screen.get(key)
        if val:
            return str(val).strip()
    return hashlib.sha1(json.dumps(screen, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:24]


def ingest_figma_export(
    db: Session,
    project_id: int,
    *,
    project_slug: str = "hp-sprocket-sense",
    path: str | Path | None = None,
    seed_nav_flows: bool = True,
    allow_global_legacy: bool = False,
    supplement: str | None = None,
    restore_removed: bool = False,
) -> dict[str, Any]:
    """``supplement`` (label) adds only screens whose node id is new; existing screens are left untouched
    and nav flows are not reseeded, so a partial export never shadows the primary one.

    When ``restore_removed=True`` (e.g. an explicit scoped-node Figma fetch), previously soft-removed
    screens that match an incoming ``figma_node_id`` are restored along with their elements/locators/nav
    edges so newly fetched screens immediately appear in the portal.
    """
    if supplement and not path:
        raise ValueError("A supplement import needs an explicit export path.")
    if supplement:
        seed_nav_flows = False
    source, source_kind = resolve_export_path(
        path, db=db, project_id=project_id, allow_global_legacy=allow_global_legacy
    )
    source_hash = _sha256_file(source)
    data = json.loads(source.read_text(encoding="utf-8"))
    if (
        source_kind != "coverage_ledger"
        and isinstance(data, dict)
        and (isinstance(data.get("document"), dict) or (data.get("analysis") or {}).get("screens"))
    ):
        # Raw REST JSON and flat frame-walk exports list every nested frame as a row; only the
        # recursive parser applies the top-level screen filter (same path as live fetch).
        from app.services.figma_api_parse import normalize_any_figma_json

        data = normalize_any_figma_json(data)
    screens_payload = _load_screens_from_export(data, source_kind)
    archived = _archive_export(project_slug, source, source_hash)

    file_key = _file_keys_from_payload(data, screens_payload)
    version_id = _version_id_from_payload(data, source)

    existing_version = db.scalar(
        select(FigmaVersion).where(
            FigmaVersion.project_id == project_id,
            FigmaVersion.file_key == file_key,
            FigmaVersion.source_hash == source_hash,
        )
    )
    scoped_node_id = data.get("_portal_scope_node_id") if isinstance(data, dict) else None
    # Partial scope is an independent version. Never shadow the full-file baseline.
    notes = (f"{SUPPLEMENT_NOTE_PREFIX}{supplement}" if supplement else
             f"{SUPPLEMENT_NOTE_PREFIX}scoped_node:{scoped_node_id}" if scoped_node_id else None)
    if existing_version:
        version = existing_version
        version.export_path = str(archived)
        version.fetched_at = datetime.now(timezone.utc)
        version.version_id = version_id
        version.notes = notes or f"re-ingest:{source_kind}"
    else:
        version = FigmaVersion(
            project_id=project_id,
            file_key=file_key,
            version_id=version_id,
            fetched_at=datetime.now(timezone.utc),
            source_hash=source_hash,
            export_path=str(archived),
            notes=notes or f"ingest:{source_kind}",
        )
        db.add(version)
        db.flush()

    existing_by_node = {
        row.figma_node_id: row
        for row in db.scalars(
            select(Screen).where(Screen.project_id == project_id).execution_options(include_removed_screens=True)
        ).all()
    }
    used_codes = {row.screen_code for row in existing_by_node.values()}

    screens_skipped_removed = 0
    screens_restored = 0
    screens_skipped_existing: list[str] = []
    screens_upserted = 0
    elements_upserted = 0
    stale_elements: list[dict[str, Any]] = []
    reconciled_containers: list[dict[str, Any]] = []

    # Reconcile previously misclassified module/flow container screens before upserting child screens.
    incoming_screen_nodes = {_design_node_id(sc) for sc in screens_payload}
    incoming_container_nodes: set[str] = set()
    for sc in screens_payload:
        for ckey in ("moduleNodeId", "flowNodeId"):
            cval = str(sc.get(ckey) or "").strip()
            if cval and cval not in incoming_screen_nodes:
                incoming_container_nodes.add(cval)

    if incoming_container_nodes:
        now_reconcile = datetime.now(timezone.utc)
        for cnode in sorted(incoming_container_nodes):
            misclassified = existing_by_node.get(cnode)
            if misclassified is None or misclassified.removed_at is not None:
                continue
            misclassified.removed_at = now_reconcile
            misclassified.removed_by = "system:hierarchy_reconciliation"
            misclassified.removed_reason = (
                "Reclassified from flattened screen to Figma module/flow container during hierarchical extraction."
            )
            for el_row in db.scalars(
                select(Element).where(Element.project_id == project_id, Element.screen_id == misclassified.id)
            ).all():
                el_row.screen_removed = True
            for loc_row in db.scalars(
                select(Locator).where(Locator.project_id == project_id, Locator.screen_id == misclassified.id)
            ).all():
                loc_row.screen_removed = True
                loc_row.provenance_status = "reclassified_container"
            for nf_row in db.scalars(
                select(NavFlow).where(
                    NavFlow.project_id == project_id,
                    or_(NavFlow.from_screen_id == misclassified.id, NavFlow.to_screen_id == misclassified.id),
                )
            ).all():
                nf_row.screen_removed = True
            flagged_case_ids: list[str] = []
            for tc_row in db.scalars(
                select(TestCase).where(TestCase.project_id == project_id, TestCase.screen_id == misclassified.id)
            ).all():
                tc_row.scope = "needs_revalidation"
                flagged_case_ids.append(tc_row.case_id)
            reconciled_containers.append(
                {
                    "screen_id": misclassified.id,
                    "figma_node_id": misclassified.figma_node_id,
                    "name": misclassified.name,
                    "flagged_case_ids": flagged_case_ids,
                }
            )
        if reconciled_containers:
            db.flush()

    for sc in screens_payload:
        node_id = _design_node_id(sc)
        name = sc.get("name") or sc.get("originalName") or sc.get("displayScreenName")
        raw_node = sc.get("rawFigmaNodeId") or sc.get("code") or sc.get("node") or sc.get("figmaNodeId")
        module_name = sc.get("moduleName") or None
        module_node_id = sc.get("moduleNodeId") or None
        flow_name = sc.get("flowName") or None
        flow_node_id = sc.get("flowNodeId") or None
        flow_order = sc.get("flowOrder")
        screen_order = sc.get("screenOrder")
        design_notes = sc.get("designNotes") or None
        fingerprint_obj = {
            "design_id": sc.get("id") or sc.get("screen_id"),
            "raw_node": raw_node,
            "viewport_node_id": sc.get("viewportNodeId"),
            "wrapper_name": sc.get("wrapperName"),
            "file_key": sc.get("fileKey") or sc.get("figmaFileKey"),
            "classification": sc.get("classification"),
            "module": sc.get("functionalModule") or sc.get("module") or sc.get("figma_module"),
            "module_name": module_name,
            "module_node_id": module_node_id,
            "flow_name": flow_name,
            "flow_node_id": flow_node_id,
            "flow_order": flow_order,
            "screen_order": screen_order,
            "release_tag": sc.get("releaseTag"),
            "original_name": sc.get("originalName") or name,
            "display_name": sc.get("displayName") or name,
            "functional_module": sc.get("functionalModule") or sc.get("module") or sc.get("figma_module"),
            "module_status": sc.get("moduleStatus") or "suggested",
            "module_confidence": sc.get("moduleConfidence") or "medium",
            "page_name": sc.get("pageName"),
            "bounds": sc.get("bounds"),
        }
        if isinstance(sc.get("provenance"), dict):
            fingerprint_obj["provenance"] = sc["provenance"]

        existing = existing_by_node.get(node_id)
        if existing is not None and existing.removed_at is not None:
            if not restore_removed:
                screens_skipped_removed += 1
                continue
            existing.removed_at = None
            existing.removed_by = None
            existing.removed_reason = None
            for el_row in db.scalars(
                select(Element)
                .where(Element.project_id == project_id, Element.screen_id == existing.id)
                .execution_options(include_removed_screens=True)
            ).all():
                el_row.screen_removed = False
            for loc_row in db.scalars(
                select(Locator)
                .where(Locator.project_id == project_id, Locator.screen_id == existing.id)
                .execution_options(include_removed_screens=True)
            ).all():
                loc_row.screen_removed = False
            for nf_row in db.scalars(
                select(NavFlow)
                .where(
                    NavFlow.project_id == project_id,
                    or_(NavFlow.from_screen_id == existing.id, NavFlow.to_screen_id == existing.id),
                )
                .execution_options(include_removed_screens=True)
            ).all():
                nf_row.screen_removed = False
            db.flush()
            screens_restored += 1
        if existing is not None and supplement and not _from_supplement(existing):
            screens_skipped_existing.append(node_id)
            continue
        if existing:
            screen_code = existing.screen_code
        else:
            preferred = sc.get("screenCodePrefix")
            # Temporarily free nothing — generate unique code
            screen_code = _extract_screen_code(
                preferred or (name if isinstance(name, str) else None),
                node_id,
                used_codes,
            )
            # If code collides with another row's code under different node, extractor already disambiguated.

        bounds = sc.get("bounds")
        if existing:
            existing.figma_version_id = version.id
            existing.name = name
            existing.module_name = module_name
            existing.module_node_id = module_node_id
            existing.flow_name = flow_name
            existing.flow_node_id = flow_node_id
            existing.flow_order = flow_order
            existing.screen_order = screen_order
            existing.design_notes = design_notes
            # Preserve explicit display-name/functional-module approvals across refresh.
            try:
                old_fp = json.loads(existing.fingerprint or "{}")
            except (ValueError, TypeError):
                old_fp = {}
            if isinstance(old_fp, dict) and old_fp.get("display_name_locked"):
                fingerprint_obj["display_name_locked"] = True
                fingerprint_obj["display_name"] = old_fp.get("display_name") or fingerprint_obj["display_name"]
            existing.fingerprint = _json_dumps(fingerprint_obj)
            screen = existing
        else:
            screen = Screen(
                project_id=project_id,
                figma_version_id=version.id,
                screen_code=screen_code,
                figma_node_id=node_id,
                name=name,
                module_name=module_name,
                module_node_id=module_node_id,
                flow_name=flow_name,
                flow_node_id=flow_node_id,
                flow_order=flow_order,
                screen_order=screen_order,
                design_notes=design_notes,
                fingerprint=_json_dumps(fingerprint_obj),
            )
            db.add(screen)
            db.flush()
            existing_by_node[node_id] = screen
        screens_upserted += 1

        components = sc.get("components") or []
        if not components and source_kind == "suite_build_summary":
            continue

        seen_keys: set[str] = set()
        for idx, comp in enumerate(components):
            if not isinstance(comp, dict):
                continue
            element_key = str(
                comp.get("automationId")
                or comp.get("locatorId")
                or comp.get("id")
                or comp.get("key")
                or f"el-{idx}"
            )
            if element_key in seen_keys:
                element_key = f"{element_key}#{idx}"
            seen_keys.add(element_key)
            expected = (
                comp.get("expectedBehavior")
                or comp.get("expected_copy")
                or comp.get("validationRules")
                or comp.get("expected_state")
            )
            # Provenance for Automation ID annotations (never invent; never use node id as value).
            bounds_payload = comp.get("bounds") if comp.get("bounds") is not None else bounds
            if isinstance(bounds_payload, dict):
                meta_bounds = dict(bounds_payload)
            elif bounds_payload is None:
                meta_bounds = {}
            else:
                meta_bounds = {"absoluteBoundingBox": bounds_payload}
            if (
                comp.get("sourceAnnotation")
                or comp.get("locatorSource")
                or comp.get("automationId")
                or comp.get("locatorId")
            ):
                meta_bounds["_portal"] = {
                    "automationId": comp.get("automationId"),
                    "locatorId": comp.get("locatorId"),
                    "locatorScope": comp.get("locatorScope"),
                    "sourceAnnotation": comp.get("sourceAnnotation"),
                    "locatorSource": comp.get("locatorSource"),
                    "parentHierarchy": comp.get("parentHierarchy"),
                    "isComponentInstance": comp.get("isComponentInstance"),
                    "nestedMappingStatus": comp.get("nestedMappingStatus"),
                }
            comp_node_id = str(comp.get("id") or comp.get("component_node") or "") or None
            el_existing = db.scalar(
                select(Element)
                .where(
                    Element.project_id == project_id,
                    Element.screen_id == screen.id,
                    Element.element_key == element_key,
                )
                .execution_options(include_removed_screens=True)
            )
            if not el_existing and comp_node_id:
                el_existing = db.scalars(
                    select(Element)
                    .where(
                        Element.project_id == project_id,
                        Element.screen_id == screen.id,
                        Element.figma_component_node == comp_node_id,
                    )
                    .execution_options(include_removed_screens=True)
                    .order_by(Element.id.asc())
                    .limit(1)
                ).first()
            el_payload = {
                "figma_component_node": comp_node_id,
                "name": comp.get("name") or comp.get("element_name"),
                "type": comp.get("role") or comp.get("type") or comp.get("element_type"),
                "expected_copy": expected,
                "bounds": _json_dumps(meta_bounds if meta_bounds else bounds_payload),
            }
            if el_existing:
                if el_existing.element_key != element_key:
                    key_conflict = db.scalar(
                        select(Element.id)
                        .where(
                            Element.project_id == project_id,
                            Element.screen_id == screen.id,
                            Element.element_key == element_key,
                            Element.id != el_existing.id,
                        )
                        .execution_options(include_removed_screens=True)
                    )
                    if key_conflict is None:
                        el_existing.element_key = element_key
                for key, value in el_payload.items():
                    setattr(el_existing, key, value)
            else:
                db.add(
                    Element(
                        project_id=project_id,
                        screen_id=screen.id,
                        element_key=element_key,
                        **el_payload,
                    )
                )
            elements_upserted += 1

        if components:
            for old in db.scalars(
                select(Element).where(Element.project_id == project_id, Element.screen_id == screen.id)
            ).all():
                if old.element_key not in seen_keys:
                    stale_elements.append(
                        {"screen_id": screen.id, "screen": screen.name, "element_key": old.element_key}
                    )

    db.commit()
    db.refresh(version)

    # Persist latest selected-node scope validation so readiness & UI show accurate scope warnings.
    scope_validation: dict[str, Any] | None = None
    if isinstance(data, dict):
        sv = data.get("scopeValidation") or ((data.get("applicationFlow") or {}).get("summary") or {}).get("scopeValidation")
        if isinstance(sv, dict):
            scope_validation = dict(sv)
            sv_payload = json.dumps(scope_validation, ensure_ascii=False)
            sv_row = db.scalar(
                select(AppConfig).where(AppConfig.project_id == project_id, AppConfig.key == SCOPE_VALIDATION_KEY)
            )
            if sv_row:
                sv_row.value = sv_payload
                sv_row.updated_at = datetime.now(timezone.utc)
            else:
                db.add(AppConfig(project_id=project_id, key=SCOPE_VALIDATION_KEY, value=sv_payload))
            db.commit()

    nav_result: dict[str, Any] | None = None
    multi_node_merge: dict[str, Any] | None = None
    if seed_nav_flows:
        from app.services.nav_flows import (
            re_resolve_visual_navigation_routes,
            seed_nav_flows_from_dfd_map,
            seed_nav_flows_from_figma_export,
        )

        if isinstance(data, dict) and (data.get("applicationFlow") or {}).get("connections"):
            nav_result = seed_nav_flows_from_figma_export(db, project_id, data)
        if screens_upserted > 0:
            multi_node_merge = re_resolve_visual_navigation_routes(db, project_id)
        if (
            not scoped_node_id
            and (scope_validation or {}).get("status") != "navigation_only_scope"
            and (not nav_result or int(nav_result.get("upserted") or 0) == 0)
        ):
            nav_result = seed_nav_flows_from_dfd_map(db, project_id, allow_global_legacy=allow_global_legacy)

    from app.services.locator_discovery import sync_figma_extracted_locators
    from app.services.screen_naming import apply_screen_classification
    from app.services.figma_readiness import build_figma_readiness_report
    from app.services.project_scope import get_scope_config

    from app.services.dashboard_cache import invalidate_dashboard_cache
    from app.services.test_case_locator_mapper import remap_project_test_case_locators
    from app.services.test_case_sequence import refresh_locator_manifests_for_project

    locator_sync = sync_figma_extracted_locators(db, project_id, platform="android")
    remap_project_test_case_locators(db, project_id, platform="android", commit=False)
    manifest_refresh = refresh_locator_manifests_for_project(db, project_id, platform="android")
    db.commit()
    invalidate_dashboard_cache(project_id)

    scope_cfg = get_scope_config(db, project_id)
    classification = apply_screen_classification(
        db,
        project_id,
        module_overrides=scope_cfg.get("module_overrides") if isinstance(scope_cfg.get("module_overrides"), dict) else None,
    )
    readiness = build_figma_readiness_report(db, project_id)
    auto_res: dict[str, Any] | None = None
    if db.scalar(select(QAClarification.id).where(QAClarification.project_id == project_id).limit(1)) is not None:
        from app.services.navigation_resolver import auto_resolve_clarifications

        auto_res = auto_resolve_clarifications(db, project_id, actor="system:figma-ingest")

    return {
        "project_id": project_id,
        "source_path": str(source),
        "source_kind": source_kind,
        "archived_path": str(archived),
        "source_hash": source_hash,
        "figma_version_id": version.id,
        "file_key": file_key,
        "version_id": version_id,
        "screens_upserted": screens_upserted,
        "screens_restored": screens_restored,
        "screens_skipped_removed": screens_skipped_removed,
        "screens_skipped_existing": screens_skipped_existing,
        "supplement": supplement,
        "elements_upserted": elements_upserted,
        "nav_flows": nav_result,
        "multi_node_merge": multi_node_merge,
        "scope_validation": scope_validation,
        "locators": locator_sync,
        "stale_elements": stale_elements,
        "reconciled_containers": reconciled_containers,
        "auto_resolution": auto_res,
        "classification": classification,
        "hierarchy": ((data.get("analysis") or {}).get("hierarchy") if isinstance(data, dict) else None),
        "figma_readiness": {
            "overall_status": readiness.get("overall_status"),
            "blocker_issues": readiness.get("summary", {}).get("blocker_issues"),
            "major_issues": readiness.get("summary", {}).get("major_issues"),
            "screens_active": readiness.get("summary", {}).get("screens_active"),
        },
        "id_report": ((data.get("analysis") or {}).get("idReport") if isinstance(data, dict) else None),
        "parse_summary": ((data.get("applicationFlow") or {}).get("summary") if isinstance(data, dict) else None),
        "message": (
            f"Navigation-only scope: 0 mobile screens / 0 UI elements; preserved "
            f"{(scope_validation or {}).get('navigationRouteCandidates', 0)} visual navigation route candidate(s). "
            "Import actual screen frames."
            if (scope_validation or {}).get("status") == "navigation_only_scope" and screens_upserted == 0
            else (
                f"Ingested {screens_upserted} screens / {elements_upserted} elements from {source_kind}"
                + (f" (restored {screens_restored} previously removed)" if screens_restored else "")
                + (
                    f" (skipped {screens_skipped_removed} previously removed — restore or re-fetch scoped node to display)"
                    if screens_skipped_removed
                    else ""
                )
                + f"; locators figma_extracted unique={locator_sync.get('unique_values', 0)}; "
                f"readiness={readiness.get('overall_status')}"
            )
        ),
    }


def reprocess_cached_figma(
    db: Session,
    project_id: int,
    *,
    project_slug: str,
    path: str | Path | None = None,
    seed_nav_flows: bool = True,
) -> dict[str, Any]:
    """Reprocess the latest cached Figma JSON without live Figma API calls.

    Flags previously imported screens that are no longer valid in the reprocessed snapshot
    (and any test cases linked to them) with ``needs_revalidation`` without deleting approved data.
    """
    source: Path | None = Path(path) if path else None
    if source is not None and not source.is_file():
        raise FileNotFoundError(f"Cached Figma JSON not found: {source}")
    if source is None:
        proj_dir = DATA_DIR / "figma" / project_slug
        candidates: list[Path] = []
        if proj_dir.is_dir():
            for pattern in ("figma_raw_*.selected.json", "figma_raw_*.json"):
                candidates.extend(p for p in proj_dir.glob(pattern) if p.is_file())
        if candidates:
            source = max(candidates, key=lambda p: p.stat().st_mtime)
        else:
            source, _ = resolve_export_path(None, db=db, project_id=project_id, allow_global_legacy=False)

    prior_screens = list(db.scalars(select(Screen).where(Screen.project_id == project_id)).all())
    prior_by_node = {str(s.figma_node_id): s for s in prior_screens if s.figma_node_id}

    raw_data = json.loads(source.read_text(encoding="utf-8"))
    from app.services.figma_api_parse import normalize_any_figma_json

    normalized = normalize_any_figma_json(raw_data) if isinstance(raw_data, dict) else raw_data
    valid_node_ids = {
        _design_node_id(sc)
        for sc in _load_screens_from_export(normalized, "explicit")
    }

    ingest_res = ingest_figma_export(
        db,
        project_id,
        project_slug=project_slug,
        path=source,
        seed_nav_flows=seed_nav_flows,
    )

    flagged_screens: list[dict[str, Any]] = []
    flagged_screen_ids: list[int] = []
    now_iso = datetime.now(timezone.utc).isoformat()
    for node_id, sc in prior_by_node.items():
        if node_id in valid_node_ids:
            continue
        try:
            fp = json.loads(sc.fingerprint or "{}")
            if not isinstance(fp, dict):
                fp = {}
        except (TypeError, ValueError):
            fp = {}
        fp["needs_revalidation"] = True
        fp["revalidation_reason"] = "excluded_in_reprocessed_snapshot"
        fp["revalidation_flagged_at"] = now_iso
        sc.fingerprint = _json_dumps(fp)
        flagged_screen_ids.append(sc.id)
        flagged_screens.append(
            {
                "screen_id": sc.id,
                "screen_code": sc.screen_code,
                "figma_node_id": sc.figma_node_id,
                "name": sc.name,
                "reason": "excluded_in_reprocessed_snapshot",
            }
        )

    flagged_cases: list[dict[str, Any]] = []
    if flagged_screen_ids:
        affected = list(
            db.scalars(
                select(TestCase).where(
                    TestCase.project_id == project_id,
                    TestCase.screen_id.in_(flagged_screen_ids),
                )
            ).all()
        )
        for tc in affected:
            tc.scope = "needs_revalidation"
            flagged_cases.append(
                {
                    "case_id": tc.case_id,
                    "screen_id": tc.screen_id,
                    "approval_status": tc.approval_status,
                    "scope": tc.scope,
                }
            )
    if flagged_screens or flagged_cases:
        db.commit()

    return {
        **ingest_res,
        "reprocessed_from_cache": True,
        "live_figma_calls": 0,
        "flagged_invalid_screens": flagged_screens,
        "flagged_invalid_screen_count": len(flagged_screens),
        "flagged_affected_cases": flagged_cases,
        "flagged_affected_case_count": len(flagged_cases),
    }


def list_figma_versions(db: Session, project_id: int) -> list[FigmaVersion]:
    return list(
        db.scalars(
            select(FigmaVersion)
            .where(FigmaVersion.project_id == project_id)
            .order_by(FigmaVersion.fetched_at.desc())
        ).all()
    )


def create_figma_version(
    db: Session,
    project_id: int,
    *,
    file_key: str,
    source_hash: str | None = None,
    version_id: str | None = None,
    export_path: str | None = None,
    notes: str | None = None,
) -> FigmaVersion:
    digest = source_hash or _sha256_text(f"{file_key}:{version_id}:{export_path}:{notes}")
    existing = db.scalar(
        select(FigmaVersion).where(
            FigmaVersion.project_id == project_id,
            FigmaVersion.file_key == file_key,
            FigmaVersion.source_hash == digest,
        )
    )
    if existing:
        if version_id:
            existing.version_id = version_id
        if export_path:
            existing.export_path = export_path
        if notes:
            existing.notes = notes
        existing.fetched_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(existing)
        return existing
    row = FigmaVersion(
        project_id=project_id,
        file_key=file_key,
        version_id=version_id,
        source_hash=digest,
        export_path=export_path,
        notes=notes,
        fetched_at=datetime.now(timezone.utc),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row
