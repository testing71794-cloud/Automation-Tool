"""Device-captured locators: provenance, draft-until-approved, readiness gate, Figma supersedes, QA ambiguity, isolation."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.database import Base, SessionLocal, engine, init_db
from app.models import (
    DeviceCapturedElement,
    Element,
    FigmaVersion,
    GeneratedScript,
    Locator,
    Project,
    QAClarification,
    Screen,
    TestCase,
)
from app.services.device_capture import (
    PROV_APPROVED,
    SOURCE,
    CaptureValidationError,
    decide_capture,
    ingest_capture,
    link_approved_capture,
    parse_page_source,
    scoped_capture,
    supersede_device_locators,
)
from app.services.figma_locator_sync import validate_script_figma_provenance

PKG = "com.example.app"


def _xml(*nodes: str) -> str:
    body = "".join(nodes)
    return (f"<?xml version='1.0' encoding='UTF-8'?><hierarchy rotation='0'>"
            f"<android.widget.FrameLayout package='{PKG}' class='android.widget.FrameLayout' bounds='[0,0][1080,2400]'>"
            f"{body}</android.widget.FrameLayout></hierarchy>")


def _node(desc: str = "", rid: str = "", text: str = "", cls: str = "android.view.View") -> str:
    return (f"<{cls} package='{PKG}' class='{cls}' resource-id='{rid}' content-desc='{desc}' text='{text}' "
            f"clickable='true' bounds='[0,0][100,100]'/>")


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _seed(db, *, duplicate_login: bool = False) -> dict[str, int]:
    p = Project(name=f"dc-{uuid.uuid4().hex[:6]}", slug=f"dc-{uuid.uuid4().hex[:6]}", app_package=PKG)
    db.add(p)
    db.flush()
    fv = FigmaVersion(project_id=p.id, file_key="FK", source_hash=uuid.uuid4().hex)
    db.add(fv)
    db.flush()
    login = Screen(project_id=p.id, screen_code="LOGIN", figma_node_id="1:1", name="ON_03C_Log In with Email",
                   figma_version_id=fv.id)
    home = Screen(project_id=p.id, screen_code="HOME", figma_node_id="1:10", name="PR_01A_Home Dashboard",
                  figma_version_id=fv.id)
    db.add_all([login, home])
    db.flush()
    if duplicate_login:
        db.add(Screen(project_id=p.id, screen_code="LOGIN2", figma_node_id="1:2", name="ON_03C_Log In with Email",
                      figma_version_id=fv.id))
    el = Element(project_id=p.id, screen_id=login.id, element_key="forgot", figma_component_node="5:5",
                 name="Forgot password?", type="link", expected_copy="Forgot password?")
    db.add(el)
    db.flush()
    return {"project": p.id, "login": login.id, "home": home.id, "element": el.id}


LOGIN_XML = _xml(_node(desc="Log In with Email"), _node(desc="Forgot password?"), _node(rid=f"{PKG}:id/email"),
                 _node(cls="android.widget.EditText"))


def test_parse_rejects_doctype_and_non_xml() -> None:
    with pytest.raises(CaptureValidationError):
        parse_page_source("<!DOCTYPE x [<!ENTITY a 'b'>]><hierarchy/>")
    with pytest.raises(CaptureValidationError):
        parse_page_source("not xml")
    assert len(parse_page_source(LOGIN_XML)) == 5


def test_ingest_is_draft_with_provenance_and_suggested_mapping() -> None:
    with SessionLocal() as db:
        ids = _seed(db)
        cap = ingest_capture(db, ids["project"], xml=LOGIN_XML, capture_key="k1", app_package=PKG,
                             capture_method="agent_walk", window_package=PKG, activity=".Main",
                             device_serial="SER", device_model="Model", app_version="1.0")
        assert cap.review_status == "draft"
        assert cap.mapping_status == "suggested" and cap.suggested_screen_id == ids["login"]
        els = list(db.scalars(select(DeviceCapturedElement).where(DeviceCapturedElement.capture_id == cap.id)).all())
        by = {(e.locator_strategy, e.locator_value): e for e in els}
        assert ("ID", f"{PKG}:id/email") in by and ("ACCESSIBILITY_ID", "Forgot password?") in by
        assert by[("ACCESSIBILITY_ID", "Forgot password?")].match_status == "matched"
        assert any(e.stability == "none" for e in els)  # EditText without attributes is kept, not dropped
        assert all((e.locator_strategy or "") != "XPATH" for e in els)
        assert db.scalar(select(Locator).where(Locator.project_id == ids["project"], Locator.source == SOURCE)) is None
        db.rollback()


def test_ambiguous_mapping_creates_qa_question() -> None:
    with SessionLocal() as db:
        ids = _seed(db, duplicate_login=True)
        cap = ingest_capture(db, ids["project"], xml=LOGIN_XML, capture_key="amb", app_package=PKG,
                             capture_method="agent_walk", window_package=PKG)
        assert cap.mapping_status == "ambiguous"
        q = db.get(QAClarification, cap.qa_clarification_id)
        assert q and q.status == "open" and q.project_id == ids["project"]
        db.rollback()


def _script(db, project_id: int, case_id: str) -> GeneratedScript:
    if db.scalar(select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == case_id)) is None:
        db.add(TestCase(project_id=project_id, case_id=case_id, title=case_id))
        db.flush()
    s = GeneratedScript(project_id=project_id, case_id=case_id, file_path="x.py", content_hash="h", syntax_valid=True)
    db.add(s)
    db.flush()
    return s


def test_readiness_accepts_only_approved_device_locators_and_figma_supersedes() -> None:
    with SessionLocal() as db:
        ids = _seed(db)
        pid = ids["project"]
        cap = ingest_capture(db, pid, xml=LOGIN_XML, capture_key="k2", app_package=PKG,
                             capture_method="qa_guided", window_package=PKG)
        draft = Locator(project_id=pid, case_id="C-DRAFT", element_key="d", platform="android", strategy="ACCESSIBILITY_ID",
                        value="x", source=SOURCE, provenance_status="device_captured_draft", verification_status="unverified")
        db.add(draft)
        db.flush()
        assert any("not QA-approved" in i for i in validate_script_figma_provenance(db, _script(db, pid, "C-DRAFT")))

        decide_capture(db, pid, cap.id, action="approve", actor="qa@test")
        link_approved_capture(db, pid, cap.id)
        locs = list(db.scalars(select(Locator).where(Locator.project_id == pid, Locator.source == SOURCE,
                                                     Locator.provenance_status == PROV_APPROVED)).all())
        assert locs and all(loc.case_id == f"FIGMA-SCREEN-{ids['login']}" for loc in locs)
        assert validate_script_figma_provenance(db, _script(db, pid, f"FIGMA-SCREEN-{ids['login']}")) == []

        xpath = Locator(project_id=pid, case_id="C-XP", element_key="xp", platform="android", strategy="XPATH",
                        value="//a", source=SOURCE, provenance_status=PROV_APPROVED, verification_status="device_captured_approved")
        db.add(xpath)
        db.flush()
        assert validate_script_figma_provenance(db, _script(db, pid, "C-XP"))

        db.add(Locator(project_id=pid, case_id=f"FIGMA-SCREEN-{ids['login']}", element_key="tid-forgot", platform="android",
                       strategy="ACCESSIBILITY_ID", value="forgot_btn", source="figma_extract",
                       figma_element_node_id="5:5", verification_status="figma_extracted"))
        db.flush()
        assert supersede_device_locators(db, pid) == 1
        sup = db.scalar(select(Locator).where(Locator.project_id == pid, Locator.source == SOURCE,
                                              Locator.figma_element_node_id == "5:5"))
        assert sup.provenance_status == "superseded_by_figma"
        db.rollback()


def test_project_isolation() -> None:
    with SessionLocal() as db:
        a, b = _seed(db), _seed(db)
        cap = ingest_capture(db, a["project"], xml=LOGIN_XML, capture_key="iso", app_package=PKG,
                             capture_method="appium_inspector", window_package=PKG)
        with pytest.raises(LookupError):
            scoped_capture(db, b["project"], cap.id)
        with pytest.raises(LookupError):
            decide_capture(db, b["project"], cap.id, action="approve", actor="x")
        assert cap.suggested_screen_id in {a["login"], a["home"]}
        db.rollback()
