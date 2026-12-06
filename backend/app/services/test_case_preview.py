"""Dry-run test case generation preview from Figma screens (no writes, no AI).

Reports which screens lack linked cases and proposes additive stubs without
inserting rows. Never replaces or deletes the existing suite.
"""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Element, Screen, TestCase

_CODE_RE = re.compile(r"\b([A-Z]{2}_\d{2}[A-Z](?:\.\d+)?)\b")


def preview_generate_test_cases(
    db: Session,
    project_id: int,
    *,
    dry_run: bool = True,
    limit: int = 100,
) -> dict[str, Any]:
    existing_cases = (
        db.scalar(select(func.count()).select_from(TestCase).where(TestCase.project_id == project_id)) or 0
    )
    screens = list(db.scalars(select(Screen).where(Screen.project_id == project_id).order_by(Screen.screen_code)).all())

    linked_screen_ids = {
        sid
        for sid in db.scalars(
            select(TestCase.screen_id).where(
                TestCase.project_id == project_id,
                TestCase.screen_id.is_not(None),
            )
        ).all()
        if sid is not None
    }

    # Also treat screens mentioned in figma_reference / dfd_reference codes as covered.
    ref_codes: set[str] = set()
    for fig_ref, dfd_ref in db.execute(
        select(TestCase.figma_reference, TestCase.dfd_reference).where(TestCase.project_id == project_id)
    ).all():
        for blob in (fig_ref, dfd_ref):
            if not blob:
                continue
            for match in _CODE_RE.finditer(str(blob)):
                ref_codes.add(match.group(1))

    proposed: list[dict[str, Any]] = []
    screens_without_cases = 0
    for screen in screens:
        covered = screen.id in linked_screen_ids or (bool(screen.screen_code) and screen.screen_code in ref_codes)
        if covered:
            continue
        screens_without_cases += 1
        el_count = (
            db.scalar(
                select(func.count())
                .select_from(Element)
                .where(Element.project_id == project_id, Element.screen_id == screen.id)
            )
            or 0
        )
        stub_id = f"PREVIEW-{screen.screen_code or screen.figma_node_id}"[:120]
        if len(proposed) < limit:
            proposed.append(
                {
                    "case_id": stub_id,
                    "title": f"Verify screen {screen.name or screen.screen_code}",
                    "screen_id": screen.id,
                    "screen_code": screen.screen_code,
                    "figma_node_id": screen.figma_node_id,
                    "element_count": int(el_count),
                    "module": "Figma Preview",
                    "dry_run": True,
                    "note": "Stub only — not inserted while dry_run=true",
                }
            )

    written = 0
    if not dry_run:
        # Additive inserts only for proposed stubs that do not collide on case_id.
        for stub in proposed:
            exists = db.scalar(
                select(TestCase.id).where(
                    TestCase.project_id == project_id,
                    TestCase.case_id == stub["case_id"],
                )
            )
            if exists:
                continue
            db.add(
                TestCase(
                    project_id=project_id,
                    case_id=stub["case_id"],
                    module=stub["module"],
                    title=stub["title"],
                    screen_id=stub["screen_id"],
                    figma_reference=stub["figma_node_id"],
                    dfd_reference=stub["screen_code"],
                    test_type="UI",
                    automation_readiness="preview",
                    android_status="pending",
                    ios_status="pending",
                    has_script=False,
                    steps="1. Navigate to screen\n2. Verify visible elements",
                    expected_result="Screen elements match Figma expectations",
                )
            )
            written += 1
        if written:
            db.commit()

    return {
        "dry_run": dry_run,
        "project_id": project_id,
        "existing_cases": int(existing_cases),
        "screens_total": len(screens),
        "screens_without_cases": screens_without_cases,
        "proposed_count": len(proposed) if dry_run else written,
        "proposed": proposed,
        "written": written,
        "message": (
            f"Dry-run preview: {screens_without_cases} screen(s) without linked cases; "
            f"{len(proposed)} stub(s) proposed. Existing suite ({existing_cases} cases) untouched."
            if dry_run
            else f"Inserted {written} additive preview case(s). Existing suite preserved "
            f"({existing_cases} → {existing_cases + written})."
        ),
    }
