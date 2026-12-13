"""Canonical screen mapping for test cases (portal-wide single source of truth in test_data)."""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import FigmaVersion, Screen, TestCase
from app.services.portal_platform import screen_platform_scope

CANONICAL_KEY = "canonical_mapping"
_CODE_RE = re.compile(r"\b([A-Z]{2}_\d{2}[A-Z](?:\.\d+)?)\b")
_NODE_RE = re.compile(r"\b(\d+:\d+)\b")


def _loads(raw: str | None, default: Any = None) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _dumps(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True)


def resolve_screen_id_for_case(db: Session, project_id: int, case: TestCase) -> int | None:
    """Deterministic screen association from approved portal data only."""
    if case.screen_id is not None:
        row = db.get(Screen, int(case.screen_id))
        if row and row.project_id == project_id and row.removed_at is None:
            return int(row.id)

    td = _loads(case.test_data, {})
    if isinstance(td, dict):
        meta = td.get("metadata") if isinstance(td.get("metadata"), dict) else {}
        canon = meta.get(CANONICAL_KEY) if isinstance(meta.get(CANONICAL_KEY), dict) else {}
        for key in ("target_screen_id", "verification_screen_id", "source_screen_id"):
            sid = canon.get(key)
            if sid is not None:
                row = db.get(Screen, int(sid))
                if row and row.project_id == project_id and row.removed_at is None:
                    return int(row.id)

    fig_ref = (case.figma_reference or "").strip()
    if fig_ref:
        node = _NODE_RE.search(fig_ref)
        if node:
            sc = db.scalar(
                select(Screen).where(
                    Screen.project_id == project_id,
                    Screen.figma_node_id == node.group(1),
                    Screen.removed_at.is_(None),
                )
            )
            if sc:
                return int(sc.id)
        for match in _CODE_RE.finditer(fig_ref):
            code = match.group(1)
            sc = db.scalar(
                select(Screen).where(
                    Screen.project_id == project_id,
                    Screen.screen_code == code,
                    Screen.removed_at.is_(None),
                )
            )
            if sc:
                return int(sc.id)

    scenario = (case.scenario or case.title or "").strip()
    if scenario:
        screens = list(
            db.scalars(select(Screen).where(Screen.project_id == project_id, Screen.removed_at.is_(None))).all()
        )
        norm = scenario.lower()
        for sc in screens:
            labels = {str(sc.name or "").lower(), str(sc.screen_code or "").lower()}
            if norm in labels or any(lbl and lbl in norm for lbl in labels if lbl):
                return int(sc.id)
    return None


def build_canonical_mapping(
    db: Session,
    project_id: int,
    case: TestCase,
    *,
    platform: str,
    target_screen_id: int | None = None,
    nav_validation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sid = target_screen_id if target_screen_id is not None else resolve_screen_id_for_case(db, project_id, case)
    screen = db.get(Screen, int(sid)) if sid is not None else None
    fv = db.scalar(
        select(FigmaVersion).where(FigmaVersion.project_id == project_id).order_by(FigmaVersion.id.desc()).limit(1)
    )
    scope = sorted(screen_platform_scope(screen))
    mapping: dict[str, Any] = {
        "target_screen_id": sid,
        "verification_screen_id": sid,
        "source_screen_id": None,
        "figma_file_key": getattr(fv, "file_key", None) if fv else None,
        "figma_node_id": getattr(screen, "figma_node_id", None) if screen else None,
        "screen_code": getattr(screen, "screen_code", None) if screen else None,
        "platform": platform,
        "platform_scope": scope,
        "nav_path_flow_ids": (nav_validation or {}).get("path_flow_ids") or [],
        "evidence": {"resolver": "portal_canonical", "figma_version_id": getattr(fv, "version_id", None)},
    }
    if nav_validation:
        mapping["source_screen_id"] = nav_validation.get("entry_screen_id")
    return mapping


def reconcile_case_canonical_mapping(
    db: Session,
    project_id: int,
    case: TestCase,
    *,
    platform: str = "android",
    nav_validation: dict[str, Any] | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Repair screen_id + canonical_mapping when uniquely resolvable."""
    resolved_sid = resolve_screen_id_for_case(db, project_id, case)
    changed = False
    if resolved_sid is not None and case.screen_id != resolved_sid:
        case.screen_id = resolved_sid
        changed = True
    canon = build_canonical_mapping(
        db, project_id, case, platform=platform, target_screen_id=resolved_sid, nav_validation=nav_validation
    )
    td = _loads(case.test_data, {})
    if not isinstance(td, dict):
        td = {}
    meta = dict(td.get("metadata") or {}) if isinstance(td.get("metadata"), dict) else {}
    prev = meta.get(CANONICAL_KEY)
    if prev != canon:
        meta[CANONICAL_KEY] = canon
        if len(canon.get("platform_scope") or []) == 1:
            meta["platform_variant"] = canon["platform_scope"][0]
        td["metadata"] = meta
        case.test_data = _dumps(td)
        changed = True
    if persist and changed:
        db.flush()
    return {"changed": changed, "screen_id": case.screen_id, "canonical_mapping": canon, "ambiguous": resolved_sid is None}


def reconcile_project_canonical_mappings(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    case_ids: list[str] | None = None,
) -> int:
    """Repair canonical associations for many cases (imports, repair, batch refresh)."""
    stmt = select(TestCase).where(TestCase.project_id == project_id)
    if case_ids:
        stmt = stmt.where(TestCase.case_id.in_(case_ids))
    changed = 0
    for tc in db.scalars(stmt).all():
        out = reconcile_case_canonical_mapping(db, project_id, tc, platform=platform, persist=True)
        if out.get("changed"):
            changed += 1
    return changed