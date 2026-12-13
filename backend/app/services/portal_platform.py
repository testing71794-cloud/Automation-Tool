"""Global platform applicability (all projects, all platforms).

Resolves whether a screen or test case applies to a target automation platform
before navigation validation, QA generation, approvals, coverage, and scripts.
"""
from __future__ import annotations

from typing import Any, Literal

from app.models import Screen, TestCase
from app.services.dfd_canonical import extract_platform_tag
from app.services.universal_tc_rules import detect_screen_platform

ApplicabilityStatus = Literal["applicable", "not_applicable", "ambiguous"]

CONFIGURED_PLATFORMS: tuple[str, ...] = ("android", "ios")


def normalize_platform(platform: str | None) -> str:
    p = (platform or "android").strip().lower()
    return p if p in CONFIGURED_PLATFORMS else "android"


def screen_platform_scope(screen: Screen | None) -> set[str]:
    """Return applicable platforms for a screen from authoritative metadata only."""
    if screen is None:
        return set(CONFIGURED_PLATFORMS)
    # Screen name + code are authoritative; design_notes often mention cross-platform behavior
    # ("identical to iOS") and must not widen scope when the frame is explicitly tagged.
    label_blob = f"{screen.name or ''} {screen.screen_code or ''}"
    tag = extract_platform_tag(label_blob)
    if tag == "android":
        return {"android"}
    if tag == "ios":
        return {"ios"}
    if tag == "shared":
        return set(CONFIGURED_PLATFORMS)
    tag_notes = extract_platform_tag(f"{label_blob} {screen.design_notes or ''}")
    if tag_notes == "android":
        return {"android"}
    if tag_notes == "ios":
        return {"ios"}
    if tag_notes == "shared":
        return set(CONFIGURED_PLATFORMS)
    legacy = detect_screen_platform(screen)
    if legacy == "ios":
        return {"ios"}
    if legacy == "android":
        return {"android"}
    return set(CONFIGURED_PLATFORMS)


def evaluate_case_platform_applicability(
    case: TestCase,
    screen: Screen | None,
    *,
    platform: str,
) -> dict[str, Any]:
    """Classify case for one platform. Ambiguous only when metadata conflicts."""
    plat = normalize_platform(platform)
    scope = screen_platform_scope(screen)
    if plat in scope:
        return {
            "status": "applicable",
            "platform": plat,
            "screen_scope": sorted(scope),
            "reason": None,
        }
    if scope and plat not in scope and len(scope) < len(CONFIGURED_PLATFORMS):
        return {
            "status": "not_applicable",
            "platform": plat,
            "screen_scope": sorted(scope),
            "reason": (
                f"Screen is scoped to {', '.join(sorted(scope))} per Figma/DFD metadata; "
                f"not applicable on {plat}."
            ),
        }
    return {
        "status": "ambiguous",
        "platform": plat,
        "screen_scope": sorted(scope),
        "reason": "Platform scope could not be confirmed from approved design metadata.",
    }


def platform_scope_export_label(scope: set[str] | list[str] | None) -> str:
    normalized = {str(p).strip().lower() for p in (scope or []) if p}
    if normalized == {"android"}:
        return "Android"
    if normalized == {"ios"}:
        return "iOS"
    if normalized >= set(CONFIGURED_PLATFORMS):
        return "Both"
    if not normalized:
        return "Both"
    return " / ".join(sorted(p.title() for p in normalized))


def case_platform_export_label(case: TestCase | None, screen: Screen | None, test_data: dict[str, Any] | None = None) -> str:
    """Export / UI label from canonical target screen scope (all test types)."""
    td = test_data or {}
    meta = td.get("metadata") if isinstance(td.get("metadata"), dict) else {}
    canon = meta.get("canonical_mapping") if isinstance(meta.get("canonical_mapping"), dict) else {}
    if canon.get("platform_scope"):
        return platform_scope_export_label(canon.get("platform_scope"))
    pv = str(meta.get("platform_variant") or canon.get("platform") or "").strip().lower()
    if pv == "android":
        return "Android"
    if pv == "ios":
        return "iOS"
    if pv == "shared":
        return "Both"
    return platform_scope_export_label(screen_platform_scope(screen))


def draft_case_ids_applicable_on_platform(
    db: Any,
    project_id: int,
    *,
    platform: str,
) -> list[str]:
    """Draft case IDs that are not ``not_applicable`` on the target platform (for list filters)."""
    from sqlalchemy import or_, select

    screens = {
        s.id: s
        for s in db.scalars(
            select(Screen).where(Screen.project_id == project_id, Screen.removed_at.is_(None))
        ).all()
    }
    plat = normalize_platform(platform)
    ids: list[str] = []
    rows = db.scalars(
        select(TestCase).where(
            TestCase.project_id == project_id,
            or_(TestCase.approval_status == "draft", TestCase.approval_status.is_(None)),
        )
    ).all()
    for tc in rows:
        ev = evaluate_case_platform_applicability(tc, screens.get(tc.screen_id), platform=plat)
        if ev.get("status") != "not_applicable":
            ids.append(tc.case_id)
    return ids


def apply_platform_status_columns(case: TestCase, platform: str, applicability: dict[str, Any]) -> None:
    if applicability.get("status") != "not_applicable":
        return
    plat = normalize_platform(platform)
    if plat == "android":
        case.android_status = "not_applicable"
    elif plat == "ios":
        case.ios_status = "not_applicable"