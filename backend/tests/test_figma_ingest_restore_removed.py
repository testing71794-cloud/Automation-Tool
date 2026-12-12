"""Regression tests for ingest_figma_export restore_removed and duplicate figma_component_node safety."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from app.database import Base, SessionLocal, engine, init_db
from app.models import Element, Project, Screen
from app.services.figma_ingest import ingest_figma_export


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _payload(screen_node: str, screen_name: str, elem_node: str, elem_key: str) -> dict:
    return {
        "exportedAt": "2026-12-12T10:33:26.000000+00:00",
        "source": "figma_api",
        "fileKey": "HeaWV0034supsHU5jV92Ma",
        "_portal_scope_node_id": "3326:16260",
        "analysis": {
            "screens": [
                {
                    "id": screen_node,
                    "figmaNodeId": screen_node,
                    "name": screen_name,
                    "flowName": "01 – Main",
                    "components": [
                        {
                            "id": elem_node,
                            "name": "Time",
                            "type": "text",
                            "automationId": elem_key if not elem_key.startswith("I") else None,
                            "bounds": {"x": 10, "y": 20, "width": 50, "height": 17},
                        }
                    ],
                }
            ]
        },
    }


def test_ingest_skips_removed_by_default_and_restores_when_requested(tmp_path: Path) -> None:
    snap = tmp_path / "scoped.json"
    snap.write_text(
        json.dumps(_payload("3326:16263", "CR_01A_Home - Logged In", "I3326:16263;1828:4905", "I3326:16263;1828:4905")),
        encoding="utf-8",
    )

    with SessionLocal() as db:
        proj = Project(name="Restore Test", slug="restore-test", is_active=True)
        db.add(proj)
        db.commit()
        db.refresh(proj)

        first = ingest_figma_export(db, proj.id, project_slug=proj.slug, path=snap, seed_nav_flows=False)
        assert first["screens_upserted"] == 1
        assert first["screens_restored"] == 0
        assert first["screens_skipped_removed"] == 0

        sc = db.scalar(select(Screen).where(Screen.project_id == proj.id, Screen.figma_node_id == "3326:16263"))
        assert sc is not None
        # Add a duplicate Element sharing the same figma_component_node (simulating prior single-screen refresh)
        db.add(
            Element(
                project_id=proj.id,
                screen_id=sc.id,
                element_key="Time",
                figma_component_node="I3326:16263;1828:4905",
                name="Time",
                type="text",
                screen_removed=True,
            )
        )
        # Soft-remove screen and its elements
        sc.removed_at = datetime.now(timezone.utc)
        sc.removed_by = "qa@test.local"
        for el in db.scalars(
            select(Element).where(Element.project_id == proj.id, Element.screen_id == sc.id)
        ).all():
            el.screen_removed = True
        db.commit()

        # Default behavior still respects soft-removal and reports it honestly
        skipped = ingest_figma_export(
            db, proj.id, project_slug=proj.slug, path=snap, seed_nav_flows=False, restore_removed=False
        )
        assert skipped["screens_upserted"] == 0
        assert skipped["screens_skipped_removed"] == 1
        assert skipped["screens_restored"] == 0
        assert "skipped 1 previously removed" in skipped["message"]

        # Scoped-node restore brings the screen back without IntegrityError on duplicate node IDs
        restored = ingest_figma_export(
            db, proj.id, project_slug=proj.slug, path=snap, seed_nav_flows=False, restore_removed=True
        )
        assert restored["screens_upserted"] == 1
        assert restored["screens_restored"] == 1
        assert restored["screens_skipped_removed"] == 0
        assert "restored 1 previously removed" in restored["message"]

        refreshed_sc = db.scalar(
            select(Screen).where(Screen.project_id == proj.id, Screen.figma_node_id == "3326:16263")
        )
        assert refreshed_sc is not None
        assert refreshed_sc.removed_at is None
