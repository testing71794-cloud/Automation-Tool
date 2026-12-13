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
    blob = f"{screen.name or ''} {screen.screen_code or ''} {screen.design_notes or ''}"
    tag = extract_platform_tag(blob)
    if tag == "android":
        return {"android"}
    if tag == "ios":
        return {"ios"}
    if tag == "shared":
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


def apply_platform_status_columns(case: TestCase, platform: str, applicability: dict[str, Any]) -> None:
    if applicability.get("status") != "not_applicable":
        return
    plat = normalize_platform(platform)
    if plat == "android":
        case.android_status = "not_applicable"
    elif plat == "ios":
        case.ios_status = "not_applicable"