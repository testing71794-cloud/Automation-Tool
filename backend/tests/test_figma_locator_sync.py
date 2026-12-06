"""Figma element → locator repository sync (Moments tid contract)."""
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import SessionLocal
from app.main import app
from app.models import Element, Locator, Project, Screen
from app.services.locator_discovery import sync_figma_extracted_locators
from app.services.test_generator import _locator_key_for
from tests.conftest import login_test_client


def test_locator_key_preserves_tid() -> None:
    el = Element(
        project_id=1,
        screen_id=1,
        element_key="tid:onboarding_skip_btn",
        name="tid:onboarding_skip_btn",
        type="FRAME",
    )
    assert _locator_key_for(el) == "tid:onboarding_skip_btn"


def test_sync_figma_extracted_preserves_exact_tid() -> None:
    with TestClient(app) as client:
        login_test_client(client)
        db = SessionLocal()
        try:
            project = Project(name="Moments Sync", slug="moments-sync-test")
            db.add(project)
            db.flush()
            screen = Screen(
                project_id=project.id,
                screen_code="2:2",
                name="Screen/Onboarding",
                figma_node_id="2:2",
            )
            db.add(screen)
            db.flush()
            for key in (
                "tid:onboarding_root",
                "tid:onboarding_skip_btn",
                "tid:onboarding_next_btn",
            ):
                db.add(
                    Element(
                        project_id=project.id,
                        screen_id=screen.id,
                        element_key=key,
                        name=key,
                        type="FRAME",
                        figma_component_node="9:9",
                    )
                )
            db.commit()

            stats = sync_figma_extracted_locators(db, project.id, platform="android")
            db.commit()
            assert stats["unique_values"] == 3
            assert stats["created"] == 3

            rows = list(
                db.scalars(
                    select(Locator).where(
                        Locator.project_id == project.id,
                        Locator.source == "figma_extract",
                    )
                ).all()
            )
            assert len(rows) == 3
            values = {r.value for r in rows}
            assert values == {
                "tid:onboarding_root",
                "tid:onboarding_skip_btn",
                "tid:onboarding_next_btn",
            }
            assert all(r.verification_status == "figma_extracted" for r in rows)
            # Figma node ids must never become Appium values.
            assert "9:9" not in values
            assert all(str(r.case_id).startswith("FIGMA-SCREEN-") for r in rows)
        finally:
            db.close()
