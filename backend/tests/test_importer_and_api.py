from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import settings
from app.database import Base, engine, init_db
from app.main import create_app
from tests.conftest import login_test_client


ROOT = Path(__file__).resolve().parents[2]
SUITE = ROOT / "data" / "imports" / "HP_Sprocket_Sense_E2E_Automation_Ready_Test_Suite.xlsx"
PROJECT = "HP Sprocket Sense"


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def test_health_and_import_and_scripts() -> None:
    assert SUITE.exists(), "Workbook missing — copy into data/imports"
    client = TestClient(create_app())
    assert client.get("/api/health").json()["status"] == "ok"
    login_test_client(client)

    active = client.get("/api/projects/active").json()
    assert active["name"] == PROJECT
    assert active["is_active"] is True

    with SUITE.open("rb") as fh:
        resp = client.post("/api/import", files={"file": (SUITE.name, fh, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["duplicate"] is False
    assert payload["project_id"] == active["id"]
    assert payload["test_cases_upserted"] > 1000
    assert payload["element_checks_upserted"] > 1000
    assert payload["locators_imported"] > 0

    # Duplicate import must be skipped
    with SUITE.open("rb") as fh:
        dup = client.post("/api/import", files={"file": (SUITE.name, fh, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert dup.json()["duplicate"] is True

    cases = client.get("/api/test-cases", params={"q": "SENSE-UI-0003"}).json()
    assert cases["project_name"] == PROJECT
    assert cases["total"] >= 1
    assert cases["items"][0]["case_id"] == "SENSE-UI-0003"
    assert cases["items"][0]["project_id"] == active["id"]
    assert cases["items"][0]["expected_result"]

    checks = client.get("/api/test-cases/SENSE-UI-0003/element-checks").json()
    assert isinstance(checks, list)

    locs = client.get("/api/locators", params={"case_id": "SENSE-UI-0003", "platform": "android"}).json()
    assert locs["total"] >= 3

    gen = client.post(
        "/api/scripts/generate",
        json={"case_ids": ["SENSE-UI-0003", "SENSE-UI-0004", "SENSE-UI-0005", "SENSE-UI-0006", "SENSE-E2E-002"], "platform": "android"},
    )
    assert gen.status_code == 200, gen.text
    scripts = gen.json()
    assert len(scripts) == 5
    assert all(s["syntax_valid"] for s in scripts)
    assert "assert_visible" in (scripts[0]["content"] or "")
    project_dir = (settings.scripts_dir / "projects" / active["slug"]).resolve()
    assert all(Path(s["file_path"]).resolve().is_relative_to(project_dir) for s in scripts)

    dash = client.get("/api/dashboard").json()
    assert dash["project_name"] == PROJECT
    assert dash["total"] > 1000
    assert dash["automated"] >= 5
    assert dash["total_cases"] == dash["total"]
    assert "automation_eligible" in dash
    assert "scripts_generated" in dash
    assert "scripts_syntax_valid" in dash
    assert "locators_verified_cases" in dash
    assert "cases_with_locators" in dash
    assert "figma_screens" in dash and "figma_elements" in dash and "nav_flows" in dash
    assert "last_run" in dash and "ratios" in dash and "meta" in dash
    assert dash["meta"]["denominators"]["script_generation_pct"]
    assert dash["locators_verified_cases"] <= dash["total_cases"]
    # No fake device claims
    assert isinstance(dash["connected_devices"], list)

    # Preflight without device should report failure honestly
    pf = client.post(
        "/api/execution/preflight",
        json={"platform": "android", "case_ids": ["SENSE-UI-0003"], "app_package": "com.caglobal.hp.sprocket"},
    )
    assert pf.status_code == 200
    body = pf.json()
    assert "checks" in body


def test_projects_isolate_data_and_allow_same_case_ids() -> None:
    client = TestClient(create_app())
    login_test_client(client)
    hp = client.get("/api/projects/active").json()
    assert hp["name"] == PROJECT

    created = client.post("/api/projects", json={"name": "Second App"})
    assert created.status_code == 200, created.text
    other = created.json()
    assert other["is_active"] is False
    assert client.post("/api/projects", json={"name": "second app"}).status_code == 400

    suite = b'{"test_cases": [{"Test Case ID": "SENSE-UI-0003", "Module": "99 Other", "Test Case Title": "Other app case"}]}'
    resp = client.post(
        "/api/import",
        params={"project_id": other["id"]},
        files={"file": ("other.json", suite, "application/json")},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["project_id"] == other["id"]

    other_cases = client.get("/api/test-cases", params={"project_id": other["id"]}).json()
    assert other_cases["total"] == 1
    assert other_cases["items"][0]["title"] == "Other app case"
    assert other_cases["modules"] == ["99 Other"]

    # Same case ID in the default project is untouched.
    hp_case = client.get("/api/test-cases/SENSE-UI-0003").json()
    assert hp_case["project_id"] == hp["id"]
    assert hp_case["title"] != "Other app case"

    assert client.get("/api/dashboard", params={"project_id": other["id"]}).json()["total"] == 1
    assert client.get("/api/locators", params={"project_id": other["id"]}).json()["total"] == 0
    assert client.get("/api/scripts", params={"project_id": other["id"]}).json() == []
    assert client.get("/api/test-cases", params={"project_id": 9999}).status_code == 404

    # Scripts from another project are not reachable through this project's scope.
    hp_script = client.get("/api/scripts").json()[0]
    assert client.get(f"/api/scripts/{hp_script['id']}", params={"project_id": other["id"]}).status_code == 404

    # Activating switches the default scope; switch back afterwards.
    assert client.post(f"/api/projects/{other['id']}/activate").json()["is_active"] is True
    assert client.get("/api/dashboard").json()["project_name"] == "Second App"
    client.post(f"/api/projects/{hp['id']}/activate")
    assert client.get("/api/dashboard").json()["project_name"] == PROJECT

    listing = {p["name"]: p for p in client.get("/api/projects").json()}
    assert listing[PROJECT]["counts"]["test_cases"] > 1000
    assert listing["Second App"]["counts"]["test_cases"] == 1
