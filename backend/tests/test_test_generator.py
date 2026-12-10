"""Unit tests for deterministic test-case generation (portal_test.db only)."""
from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from tests.conftest import login_test_client
from app.models import Element, NavFlow, Project, Screen, TestCase
from app.services.test_generator import generate_test_cases


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _seed_gap_screen(project_id: int) -> None:
    with SessionLocal() as db:
        if not db.scalar(
            select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == "SENSE-UI-0003")
        ):
            db.add(
                TestCase(
                    project_id=project_id,
                    case_id="SENSE-UI-0003",
                    module="Onboarding",
                    scenario="ON_06B_Onboarding Step 1 (Sense)",
                    title="Verify all documented elements on Sense Onboarding Step 1",
                    android_status="pending",
                    ios_status="pending",
                )
            )
        screen = db.scalar(
            select(Screen).where(Screen.project_id == project_id, Screen.screen_code == "CR_99Z")
        )
        if not screen:
            screen = Screen(
                project_id=project_id,
                screen_code="CR_99Z",
                figma_node_id="figma-cr-99z",
                name="CR_99Z_Gap Fill Preview Screen",
            )
            db.add(screen)
            db.flush()
            db.add_all(
                [
                    Element(
                        project_id=project_id,
                        screen_id=screen.id,
                        element_key="btn_print",
                        name="Print Button",
                        type="button",
                    ),
                    Element(
                        project_id=project_id,
                        screen_id=screen.id,
                        element_key="deco_icon",
                        name="Background Ornament",
                        type="icon",
                    ),
                    Element(
                        project_id=project_id,
                        screen_id=screen.id,
                        element_key="title_label",
                        name="Screen Title",
                        type="label",
                    ),
                ]
            )
            db.add(
                NavFlow(
                    project_id=project_id,
                    flow_key="dfd2.home_create.gap_fill",
                    to_screen_id=screen.id,
                    steps_json='{"path":["home","create","CR_99Z"]}',
                    case_ids_json="[]",
                )
            )
        db.commit()


def _active_project_id() -> int:
    with SessionLocal() as db:
        row = db.scalar(select(Project).where(Project.is_active.is_(True))) or db.scalar(select(Project))
        assert row is not None
        return int(row.id)


def _case_counts(project_id: int) -> tuple[int, int]:
    with SessionLocal() as db:
        total = (
            db.scalar(select(func.count()).select_from(TestCase).where(TestCase.project_id == project_id))
            or 0
        )
        sense = (
            db.scalar(
                select(func.count())
                .select_from(TestCase)
                .where(TestCase.project_id == project_id, TestCase.case_id.like("SENSE-%"))
            )
            or 0
        )
        return int(total), int(sense)


def test_generate_dry_run_and_limit_zero() -> None:
    project_id = _active_project_id()
    _seed_gap_screen(project_id)
    client = TestClient(create_app())
    login_test_client(client)

    before, sense_before = _case_counts(project_id)

    dry = client.post("/api/test-cases/generate", json={"dry_run": True, "limit": 10})
    assert dry.status_code == 200, dry.text
    payload = dry.json()
    assert payload["dry_run"] is True
    assert payload["inserted"] == 0
    assert payload["candidate_count"] >= 1
    sample = payload["candidates"][0]
    assert sample["case_id"].startswith("AUTO-UI-")
    assert sample["title"]
    assert sample["navigation_steps"]
    assert sample["execution_steps"]
    assert sample["required_locator_keys"]
    assert sample["android"] is True
    assert sample["ios"] is True

    after, sense_after = _case_counts(project_id)
    assert after == before
    assert sense_after == sense_before

    zero = client.post("/api/test-cases/generate", json={"dry_run": False, "limit": 0})
    assert zero.status_code == 200, zero.text
    assert zero.json()["inserted"] == 0
    assert zero.json()["candidate_count"] == 0

    empty = client.post(
        "/api/test-cases/generate", json={"dry_run": False, "screen_ids": [], "limit": 0}
    )
    assert empty.json()["inserted"] == 0


def test_insert_additive_never_overwrites_sense() -> None:
    project_id = _active_project_id()
    _seed_gap_screen(project_id)
    _, sense_before = _case_counts(project_id)

    with SessionLocal() as db:
        result = generate_test_cases(db, project_id, dry_run=False, limit=2)
        assert result["inserted"] >= 1
        assert all(not cid.upper().startswith("SENSE-") for cid in result["inserted_case_ids"])

    _, sense_after = _case_counts(project_id)
    assert sense_after == sense_before

    with SessionLocal() as db:
        again = generate_test_cases(db, project_id, dry_run=False, limit=2)
        # Second pass should not duplicate the same AUTO ids for the same screen.
        assert again["inserted"] == 0


def test_navigation_candidate_without_nav_flows_and_duplicate_names() -> None:
    """Convert must still propose navigation drafts when the launch path is unknown (NAV-PATH-001),
    and must not collapse two same-named screens into one skipped title."""
    project_id = _active_project_id()
    with SessionLocal() as db:
        screens: list[Screen] = []
        for node_suffix, code_suffix in (("n1", "A"), ("n2", "B")):
            screen = Screen(
                project_id=project_id,
                screen_code=f"DUP_01{code_suffix}",
                figma_node_id=f"dup-node-{node_suffix}",
                name="Duplicate Display Name Screen",
            )
            db.add(screen)
            db.flush()
            db.add(
                Element(
                    project_id=project_id,
                    screen_id=screen.id,
                    element_key=f"btn_go_{code_suffix.lower()}",
                    name="Go",
                    type="button",
                )
            )
            screens.append(screen)
        db.commit()
        ids = [s.id for s in screens]

        dry = generate_test_cases(
            db,
            project_id,
            dry_run=True,
            screen_ids=ids,
            categories=["navigation", "ui"],
        )
        assert dry["candidate_count"] >= 4  # nav+ui per screen
        nav = [c for c in dry["candidates"] if c.get("category") == "navigation"]
        assert len(nav) == 2
        assert all(c.get("clarification_required") for c in nav)
        assert all(c.get("navigation_steps") for c in nav)
        titles = {c.get("title") for c in dry["candidates"]}
        assert len(titles) == len(dry["candidates"])
