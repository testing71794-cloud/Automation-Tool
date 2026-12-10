"""Developer-provided locators: provenance, per-platform storage, readiness, priority, QA ambiguity, isolation, directions."""

from __future__ import annotations

import json
import uuid

from sqlalchemy import select

from app.database import Base, SessionLocal, engine, init_db
from app.models import Element, FigmaVersion, GeneratedScript, Locator, Project, QAClarification, Screen, TestCase
from app.services import developer_locators as dl
from app.services.device_capture import PROV_APPROVED, SOURCE as DEVICE_SOURCE, STATUS_APPROVED
from app.services.direction_answers import SOURCE_DEVICE, SOURCE_DFD, SOURCE_FIGMA, choose_direction_answer, record_direction_answer
from app.services.figma_locator_sync import validate_script_figma_provenance
from app.services.script_readiness import _locator_requirement_met

DOC = """# Identifiers
Flutter `Semantics.identifier` maps to Android resource-id and iOS accessibilityIdentifier.

## 3.1 Auth
| ID | Module | Element | Action |
|---|---|---|---|
| `auth_login_screen` | Log In | Screen | — |
| `auth_login_btn_email` | Log In | Email button | Tap |
| `auth_login_btn_apple` | Log In | Apple button (iOS) | Tap |
| `auth_login_btn_google` / `_facebook` | Log In | Google / Facebook | Tap |
| `auth_login_input_email` / `_pwd_field` | Log In | Inputs | Type |
| `gallery_photo_item_{n}` | Gallery | Photo | Tap |
"""

SPEC = {
    "screens": {"auth_login_screen": {"both": ["LOGIN"]}},
    "elements": {"auth_login_btn_email": [{"name": "Email button"}]},
    "ambiguous": [{"identifier": "auth_login_btn_google", "kind": "element", "line": 9,
                   "question": "Which Figma element is the Google button?", "reason": "Two candidates",
                   "candidates": [{"label": "Login", "codes": ["LOGIN"]}, {"label": "Signup", "codes": ["SIGNUP"]}]}],
}


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _seed(db) -> dict[str, int]:
    slug = f"dl-{uuid.uuid4().hex[:6]}"
    p = Project(name=slug, slug=slug, app_package="com.example.app")
    db.add(p)
    db.flush()
    fv = FigmaVersion(project_id=p.id, file_key="FK", source_hash=uuid.uuid4().hex)
    db.add(fv)
    db.flush()
    login = Screen(project_id=p.id, screen_code="LOGIN", figma_node_id="1:1", name="ON_03C_Log In", figma_version_id=fv.id)
    signup = Screen(project_id=p.id, screen_code="SIGNUP", figma_node_id="1:2", name="ON_02C_Sign Up", figma_version_id=fv.id)
    db.add_all([login, signup])
    db.flush()
    db.add(Element(project_id=p.id, screen_id=login.id, element_key="email_btn", figma_component_node="5:5",
                   name="Email button", type="button", expected_copy="Log In with Email"))
    db.add(TestCase(project_id=p.id, case_id="TC-LOGIN-UI", screen_id=login.id, title="Login UI", approval_status="draft",
                    steps="Execution:\n1. Launch app", test_data="{}"))
    db.flush()
    return {"project": p.id, "login": login.id, "signup": signup.id}


def _import(db, pid: int):
    project = db.get(Project, pid)
    rec = dl.store_developer_doc(db, project, filename="QA_AUTOMATION_IDENTIFIERS 1.md", data=DOC.encode())["record"]
    report = dl.build_mapping(db, pid, json.loads(rec.evidence_json)["parsed"], SPEC)
    applied = dl.apply_developer_locators(db, pid, rec, report)
    return rec, report, applied


def test_parse_preserves_values_platforms_and_flags_shorthand() -> None:
    parsed = dl.parse_identifier_doc(DOC)
    by = {i["id"]: i for i in parsed["identifiers"]}
    assert by["auth_login_btn_apple"]["platforms"] == ["ios"]
    assert by["auth_login_btn_email"]["platforms"] == ["android", "ios"]
    assert by["auth_login_btn_facebook"]["kind"] == "expanded"
    assert parsed["unconfirmed_shorthand"] and "auth_login_input_pwd_field" not in by
    assert parsed["templates"][0]["template"] == "gallery_photo_item_{n}"
    assert parsed["screen_identifiers"] == ["auth_login_screen"]


def test_store_is_versioned_and_deduped_by_sha() -> None:
    with SessionLocal() as db:
        ids = _seed(db)
        project = db.get(Project, ids["project"])
        a = dl.store_developer_doc(db, project, filename="ids.md", data=DOC.encode())
        b = dl.store_developer_doc(db, project, filename="ids.md", data=DOC.encode())
        assert a["status"] == "stored" and b["status"] == "unchanged" and a["record"].id == b["record"].id
        c = dl.store_developer_doc(db, project, filename="ids.md", data=(DOC + "\n").encode())
        assert c["record"].version == "2" and json.loads(c["record"].evidence_json)["sha256"] != json.loads(a["record"].evidence_json)["sha256"]
        db.rollback()


def test_developer_provenance_and_platform_storage() -> None:
    with SessionLocal() as db:
        ids = _seed(db)
        pid = ids["project"]
        rec, _, applied = _import(db, pid)
        assert applied["created"] > 0
        rows = list(db.scalars(select(Locator).where(Locator.project_id == pid, Locator.source == dl.SOURCE)).all())
        email = {r.platform: r for r in rows if r.value == "auth_login_btn_email"}
        assert email["android"].strategy == "ID" and email["ios"].strategy == "ACCESSIBILITY_ID"
        assert email["android"].figma_element_node_id == "5:5" and email["android"].provenance_status == dl.PROV
        notes = json.loads(email["ios"].notes)
        assert notes["label"] == dl.LABEL and notes["line"] and notes["sha256"] == json.loads(rec.evidence_json)["sha256"]
        apple = [r for r in rows if r.value == "auth_login_btn_apple"]
        assert [r.platform for r in apple] == ["ios"]
        assert all((r.strategy or "").upper() != "XPATH" for r in rows)
        assert not any(r.value == "auth_login_btn_google" for r in rows)  # ambiguous -> not attached
        db.rollback()


def test_readiness_accepts_developer_locators() -> None:
    with SessionLocal() as db:
        ids = _seed(db)
        pid = ids["project"]
        _import(db, pid)
        assert _locator_requirement_met(db, pid, "TC-LOGIN-UI", "android") == (True, False)
        assert _locator_requirement_met(db, pid, "TC-LOGIN-UI", "ios") == (True, False)
        db.add(TestCase(project_id=pid, case_id="TC-DEV", screen_id=ids["login"], title="Dev locator case"))
        dev = Locator(project_id=pid, case_id="TC-DEV", element_key="dev:auth_login_btn_email", platform="android",
                      strategy="ID", value="auth_login_btn_email", source=dl.SOURCE, screen_id=ids["login"],
                      figma_element_node_id="5:5", provenance_status=dl.PROV, verification_status=dl.STATUS)
        db.add(dev)
        db.flush()
        s = GeneratedScript(project_id=pid, case_id="TC-DEV", file_path="x.py", content_hash="h", syntax_valid=True)
        db.add(s)
        db.flush()
        assert validate_script_figma_provenance(db, s) == []
        dev.provenance_status = "retired_not_in_current_doc"
        assert any("not usable" in i for i in validate_script_figma_provenance(db, s))
        dev.provenance_status, dev.strategy = dl.PROV, "XPATH"
        assert dl.developer_locator_issue(dev)
        db.rollback()


def test_developer_supersedes_device_and_figma_supersedes_developer() -> None:
    with SessionLocal() as db:
        ids = _seed(db)
        pid = ids["project"]
        dev_row = Locator(project_id=pid, case_id=f"FIGMA-SCREEN-{ids['login']}", element_key="dc-email", platform="android",
                          strategy="ACCESSIBILITY_ID", value="Log In with Email", source=DEVICE_SOURCE, screen_id=ids["login"],
                          figma_element_node_id="5:5", provenance_status=PROV_APPROVED, verification_status=STATUS_APPROVED)
        db.add(dev_row)
        db.flush()
        _, _, applied = _import(db, pid)
        assert applied["device_captured_superseded"] == 1
        assert dev_row.provenance_status == dl.PROV_SUPERSEDED_BY_DEVELOPER

        db.add(Locator(project_id=pid, case_id=f"FIGMA-SCREEN-{ids['login']}", element_key="tid-email", platform="android",
                       strategy="ACCESSIBILITY_ID", value="Email Button", source="figma_extract", screen_id=ids["login"],
                       figma_element_node_id="5:5", verification_status="figma_extracted"))
        db.flush()
        rec = dl.current_record(db, pid)
        report = dl.build_mapping(db, pid, json.loads(rec.evidence_json)["parsed"], SPEC)
        out = dl.apply_developer_locators(db, pid, rec, report)
        assert out["superseded_by_figma"] >= 1
        row = db.scalar(select(Locator).where(Locator.project_id == pid, Locator.source == dl.SOURCE,
                                              Locator.platform == "android", Locator.value == "auth_login_btn_email"))
        assert row.provenance_status == dl.PROV_SUPERSEDED_BY_FIGMA
        db.rollback()


def test_not_in_app_decision_keeps_rows_and_marks_them_unusable() -> None:
    with SessionLocal() as db:
        ids = _seed(db)
        pid = ids["project"]
        rec, _, _ = _import(db, pid)
        apple = db.scalar(select(Locator).where(Locator.project_id == pid, Locator.source == dl.SOURCE,
                                                Locator.value == "auth_login_btn_apple"))
        assert apple.provenance_status == dl.PROV
        spec = {**SPEC, "not_in_app": {"decided_by": "qa-lead", "identifiers": {
            "auth_login_btn_apple": "Apple sign-in removed", "auth_login_screen": "screen removed"}}}
        report = dl.build_mapping(db, pid, json.loads(rec.evidence_json)["parsed"], spec)
        rows = {r["id"]: r for r in report["identifiers"]}
        assert rows["auth_login_btn_apple"]["status"] == dl.PROV_NOT_IN_APP
        assert rows["auth_login_btn_apple"]["not_in_app"] == {"decided_by": "qa-lead", "reason": "Apple sign-in removed"}
        assert report["screens"]["auth_login_screen"]["status"] == dl.PROV_NOT_IN_APP
        # identifiers owned by a not-in-app screen but not listed are not removed with it
        assert rows["auth_login_btn_email"]["status"] == "missing_in_figma"
        out = dl.apply_developer_locators(db, pid, rec, report)
        assert out["not_in_app"] >= 1
        db.flush()
        assert apple.provenance_status == dl.PROV_NOT_IN_APP and apple.verification_status == "stale"
        assert json.loads(apple.notes)["not_in_app"]["reason"] == "Apple sign-in removed"
        assert "not usable" in (dl.developer_locator_issue(apple) or "")
        db.rollback()


def test_out_of_scope_case_is_not_automation_feasible() -> None:
    from app.services.test_case_export import _automation_feasible_from_row

    assert _automation_feasible_from_row(TestCase(scope="out_of_scope — tool removed")) == "No — out of scope"
    assert _automation_feasible_from_row(TestCase(scope="needs_revalidation — stale frame")) == "No — needs revalidation"


def test_ambiguity_creates_qa_with_both_candidates() -> None:
    with SessionLocal() as db:
        ids = _seed(db)
        pid = ids["project"]
        rec, report, _ = _import(db, pid)
        dl.ensure_mapping_clarifications(db, pid, rec, report, SPEC)
        q = db.scalar(select(QAClarification).where(QAClarification.project_id == pid,
                                                    QAClarification.question_key == "devloc:ambiguous:auth_login_btn_google"))
        assert q is not None and q.status == "open"
        labels = [c["label"] for c in json.loads(q.evidence_json)["candidates"]]
        assert labels == ["Login", "Signup"]
        assert db.scalar(select(QAClarification).where(QAClarification.project_id == pid,
                                                       QAClarification.question_key == "devloc:shorthand-confirmation"))
        db.rollback()


def test_project_isolation() -> None:
    with SessionLocal() as db:
        a, b = _seed(db), _seed(db)
        rec, report, _ = _import(db, a["project"])
        dl.ensure_mapping_clarifications(db, a["project"], rec, report, SPEC)
        assert db.scalar(select(Locator).where(Locator.project_id == b["project"], Locator.source == dl.SOURCE)) is None
        assert db.scalar(select(QAClarification).where(QAClarification.project_id == b["project"],
                                                       QAClarification.question_key.like("devloc:%"))) is None
        assert dl.current_record(db, b["project"]) is None
        db.rollback()


def test_direction_source_order_and_device_never_auto_approved() -> None:
    dfd = {"answer": "swipe_left", "evidence": "DFD edge"}
    fig = {"answer": "swipe_right", "evidence": "Figma reaction"}
    dev = {"answer": "swipe_left", "evidence": "device"}
    assert choose_direction_answer({SOURCE_DFD: dfd, SOURCE_FIGMA: fig, SOURCE_DEVICE: dev})[0] == SOURCE_DFD
    assert choose_direction_answer({SOURCE_DFD: {**dfd, "conflict": True}, SOURCE_FIGMA: fig})[0] == SOURCE_FIGMA
    assert choose_direction_answer({SOURCE_DEVICE: dev})[0] == SOURCE_DEVICE
    assert choose_direction_answer({}) is None
    with SessionLocal() as db:
        ids = _seed(db)
        pid = ids["project"]
        db.add_all([QAClarification(project_id=pid, question_key="nav:swipe:1", question="Swipe?", status="open"),
                    QAClarification(project_id=pid, question_key="nav:swipe:2", question="Swipe?", status="open")])
        db.flush()
        r1 = record_direction_answer(db, pid, "nav:swipe:1", {SOURCE_DEVICE: dev}, approve=True)
        assert r1["source"] == SOURCE_DEVICE and r1["status"] == "answered"
        r2 = record_direction_answer(db, pid, "nav:swipe:2", {SOURCE_DFD: dfd, SOURCE_DEVICE: dev})
        q2 = db.scalar(select(QAClarification).where(QAClarification.project_id == pid,
                                                     QAClarification.question_key == "nav:swipe:2"))
        assert r2["source"] == SOURCE_DFD and q2.status == "answered"
        meta = json.loads(q2.answer_meta_json or "{}")
        assert meta["resolution_source"] == SOURCE_DFD and SOURCE_DEVICE in meta["direction_corroboration"]
        db.rollback()
