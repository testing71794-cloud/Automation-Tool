from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.locator_recovery import suggest_recovery_candidates
from tests.conftest import login_test_client

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "locator_recovery_hierarchy.xml"


def test_suggest_recovery_deterministic_from_fixture_xml() -> None:
    xml = FIXTURE.read_text(encoding="utf-8")
    stale = "com.example.app:id/welcome_title_old"

    first = suggest_recovery_candidates(
        hierarchy_xml=xml,
        stale_strategy="ID",
        stale_value=stale,
        element_key="welcome_title",
        platform="android",
    )
    second = suggest_recovery_candidates(
        hierarchy_xml=xml,
        stale_strategy="ID",
        stale_value=stale,
        element_key="welcome_title",
        platform="android",
    )

    assert first == second
    assert first["requires_approval"] is True
    assert first["auto_substitute"] is False
    assert first["candidates"]
    top = first["candidates"][0]
    assert "welcome_title" in top["value"] or "welcome" in top["value"].lower()
    assert top["score"] >= 55


def test_recovery_api_never_auto_substitutes() -> None:
    client = TestClient(create_app())
    login_test_client(client)
    xml = FIXTURE.read_text(encoding="utf-8")
    r = client.post(
        "/api/locators/recovery/suggest",
        json={
            "hierarchy_xml": xml,
            "stale_strategy": "ACCESSIBILITY_ID",
            "stale_value": "welcome_title_stale",
            "element_key": "welcome_title",
            "platform": "android",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["requires_approval"] is True
    assert body["auto_substitute"] is False
    assert "never substitute" in body["disclaimer"].lower()


def test_recovery_rejects_empty_hierarchy() -> None:
    with pytest.raises(ValueError, match="hierarchy_xml"):
        suggest_recovery_candidates(
            hierarchy_xml="",
            stale_strategy="ID",
            stale_value="x",
        )