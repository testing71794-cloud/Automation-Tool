"""Non-device portal reports, coverage dimensions, locator honesty (portal_test.db only)."""
from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import Element, Project, Screen
from app.services.test_coverage_inventory import _floor_pct, build_coverage_inventory, build_coverage_report
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _project_id() -> int:
    with SessionLocal() as db:
        row = db.scalar(select(Project).where(Project.is_active.is_(True))) or db.scalar(select(Project))
        assert row is not None
        return int(row.id)


def _seed_screen(pid: int) -> int:
    tag = uuid.uuid4().hex[:8]
    with SessionLocal() as db:
        s = Screen(project_id=pid, screen_code=f"RP_01_{tag}", figma_node_id=f"n-{tag}", name="Reports")
        db.add(s)
        db.flush()
        db.add(Element(project_id=pid, screen_id=s.id, element_key="tid_go", name="Go", type="button"))
        db.commit()
        return int(s.id)


def test_floor_pct_never_rounds_to_100() -> None:
    assert _floor_pct(9999, 10000) == 99.9
    assert _floor_pct(0, 0) == 0.0
    assert _floor_pct(3, 3) == 100.0


def test_dimension_metrics_five_dimensions() -> None:
    pid = _project_id()
    sid = _seed_screen(pid)
    with SessionLocal() as db:
        inv = build_coverage_inventory(db, pid, screen_ids=[sid])
        report = build_coverage_report(inv, [])
    dims = report["dimension_metrics"]
    assert set(dims) == {"navigation", "functional", "ui", "element", "requirement"}
    assert dims["element"]["total"] >= 1
    for m in dims.values():
        assert m["covered"] + m["proposed"] + m["unresolved"] == m["total"]
        if m["unresolved"]:
            assert m["pct"] < 100.0


def test_report_endpoints_and_locator_honesty() -> None:
    _seed_screen(_project_id())
    client = TestClient(create_app())
    login_test_client(client)
    for path in ("/api/reports/coverage", "/api/reports/locators", "/api/reports/scripts", "/api/scripts/validation"):
        res = client.get(path)
        assert res.status_code == 200, (path, res.text)
    cov = client.get("/api/reports/coverage").json()
    assert cov["fully_covered"] is False or cov["unresolved_total"] == 0
    assert client.get("/api/reports/coverage/download").status_code == 200
    assert client.get("/api/reports/locators/download").status_code == 200

    tag = uuid.uuid4().hex[:6]
    bad = client.post(
        "/api/locators",
        json={"element_key": f"k_{tag}", "platform": "android", "strategy": "ID", "value": "x", "verification_status": "verified"},
    )
    assert bad.status_code == 400
    imp = client.post(
        "/api/locators/import",
        json={
            "items": [
                {"case_id": f"C-{tag}", "element_key": f"k_{tag}", "platform": "android", "strategy": "ID", "value": "x"},
                {"case_id": f"C-{tag}", "element_key": f"v_{tag}", "platform": "android", "strategy": "ID", "value": "y", "verification_status": "verified"},
            ]
        },
    )
    assert imp.status_code == 200, imp.text
    body = imp.json()
    assert body["inserted"] == 1
    assert len(body["errors"]) == 1
    again = client.post(
        "/api/locators/import",
        json={"items": [{"case_id": f"C-{tag}", "element_key": f"k_{tag}", "platform": "android", "strategy": "ID", "value": "x"}]},
    ).json()
    assert again["inserted"] == 0 and len(again["skipped_existing"]) == 1
