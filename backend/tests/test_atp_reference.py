"""ATP workbook reference: xlsx guards, parsing, versioned storage + KB, ATP-sourced answers, missing draft cases."""

from __future__ import annotations

import io
import json
import uuid
import zipfile

import pytest
from sqlalchemy import func, select

from app.config import settings
from app.database import Base, SessionLocal, engine, init_db
from app.models import Element, KnowledgeRecord, Locator, Project, QAClarification, Screen, TestCase
from app.services import atp_reference as atp
from app.services.test_case_sequence import MISSING_LOCATOR_NOTE
from tests.conftest import login_test_client
from tests.test_helpers import ensure_test_admin

HEADER = ["Test Case ID", "Module", "Description", "Steps", "Pos/Neg", "Expected Result",
          "Pass/Fail (Android)", "Actual Result (iOS)", "Comment"]


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()
    ensure_test_admin()


@pytest.fixture(autouse=True)
def _ref_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "reference_docs_dir", tmp_path / "data" / "reference_docs")


def _workbook() -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Main"
    ws.append(HEADER)
    ws.append(["ONBOARDING"])
    ws.append(["Sp_01", "Sign Up with Email", "Verify invalid email validation",
               "1. Launch the application.\n2 Wait for splash screen to complete.\n3. Tap Sign up with Email.\n"
               "4. Verify that the “Sign up with Email” screen is displayed.\n5. Enter an invalid email.",
               "Negative", "The message “Invalid email” is shown. The user should remain on the screen.",
               "Pass", "Pass on 1.0.0 (38)", ""])
    ws.append([None, None, None, "6. Tap Sign Up.", None, "No account is created.", "Fail", None, None])
    ws.append(["Firmware Update 001"])
    ws.append(["SIGN UP"])
    ws.append(["SU 01", "Sign Up Options", "Verify Sign Up Options screen UI", "1. Launch the application.",
               "Positive", "The Sign up title is displayed.", "Pass", "", "Google removed from this build"])
    ws.append([None, None, "Sub case without its own ID", "1. Tap Sign Up Later.", "Positive", "Home is shown.", "", "", ""])
    ws.append(["SU 02", "Somewhere", "Verify unknown behaviour", "1. Tap X.", "Positive", "Y happens.", "", "", ""])
    copy = wb.create_sheet("Copy")
    copy.append(HEADER)
    copy.append(["Sp_01", "Sign Up with Email", "Verify invalid email validation", "", "Negative", "", "Pass", "", ""])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _rezip(data: bytes, *, patch: dict[str, bytes] | None = None, add: dict[str, bytes] | None = None) -> bytes:
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for info in src.infolist():
            z.writestr(info.filename, (patch or {}).get(info.filename, src.read(info)))
        for k, v in (add or {}).items():
            z.writestr(k, v)
    return out.getvalue()


def _seed() -> dict[str, int]:
    with SessionLocal() as db:
        p = Project(name=f"ATP-{uuid.uuid4().hex[:5]}", slug=f"atp-{uuid.uuid4().hex[:6]}")
        db.add(p)
        db.flush()
        email = Screen(project_id=p.id, screen_code="ON_02C", figma_node_id="1:1", name="ON_02C_Sign Up with Email")
        opts = Screen(project_id=p.id, screen_code="ON_02A", figma_node_id="1:2", name="ON_02A_Sign Up Options (iOS)")
        db.add_all([email, opts])
        db.flush()
        db.add(Element(project_id=p.id, screen_id=email.id, element_key="email_field", name="Email Input",
                       type="input", figma_component_node="1:11"))
        db.add(TestCase(project_id=p.id, case_id="AUTO-UI-0001", screen_id=opts.id, title="Verify UI presentation on ON_02A",
                        test_type="UI Verification", approval_status="draft", test_data="{}"))
        q_edge = QAClarification(project_id=p.id, question_key="nav-path:edge-action:9", status="open", category="navigation",
                                 question="Which action?", screen_id=email.id)
        q_loc = QAClarification(project_id=p.id, question_key="locator:missing_screen:1", status="open", category="locator",
                                question="Locator?")
        q_done = QAClarification(project_id=p.id, question_key="behavior:done", status="approved", category="business_logic",
                                 question="Done?", answer="yes")
        q_open = QAClarification(project_id=p.id, question_key="behavior:open", status="open", category="business_logic",
                                 question="Open?")
        db.add_all([q_edge, q_loc, q_done, q_open])
        db.commit()
        return {"project": p.id, "email": email.id, "opts": opts.id}


RULES = [
    {"pattern": "^Sp_01 \\|", "screen": "ON_02C_Sign Up with Email"},
    {"pattern": "^SU 01 \\|", "screen_id": None, "screen": "ON_02A_Sign Up Options (iOS)"},
    {"pattern": "^SU 01 #", "reason": "spans screens"},
]


def test_xlsx_guards_reject_bad_files() -> None:
    good = _workbook()
    atp.validate_xlsx("atp.xlsx", good)
    with pytest.raises(atp.AtpError, match="Allowed: .xlsx"):
        atp.validate_xlsx("atp.xls", good)
    with pytest.raises(atp.AtpError, match="signature"):
        atp.validate_xlsx("atp.xlsx", b"%PDF-1.4 not a workbook")
    with pytest.raises(atp.AtpError, match="DOCTYPE/ENTITY"):
        src = zipfile.ZipFile(io.BytesIO(good))
        wbxml = src.read("xl/workbook.xml")
        atp.validate_xlsx("atp.xlsx", _rezip(good, patch={"xl/workbook.xml": b'<!DOCTYPE x [<!ENTITY a "b">]>' + wbxml}))
    with pytest.raises(atp.AtpError, match="Macro"):
        atp.validate_xlsx("atp.xlsx", _rezip(good, add={"xl/vbaProject.bin": b"\x00"}))
    with pytest.raises(atp.AtpError, match="Unsafe path"):
        atp.validate_xlsx("atp.xlsx", _rezip(good, add={"../evil.xml": b"<x/>"}))


def test_parser_sections_continuations_subcases_and_ignored_pass_fail() -> None:
    sheets = atp.parse_workbook(_workbook())
    main = next(s for s in sheets if s["sheet"] == "Main")
    ids = [c["test_id"] for c in main["cases"]]
    assert ids == ["Sp_01", "Firmware Update 001", "SU 01", "SU 01 #2", "SU 02"]
    assert main["sections"] == {"ONBOARDING": 2, "SIGN UP": 3}
    sp = main["cases"][0]
    assert sp["rows"] == [3, 4] and "6. Tap Sign Up." in sp["steps"] and "No account is created." in sp["expected"]
    assert main["cases"][3]["atp_id_in_sheet"] is False and main["cases"][3]["base_id"] == "SU 01"
    assert any("Pass/Fail" in x for x in main["ignored_columns"]) and any("Actual" in x for x in main["ignored_columns"])
    blob = json.dumps(main["cases"])
    assert "Pass on 1.0.0" not in blob and '"Fail"' not in blob, "historical results must never be parsed"
    dd = atp.dedupe_cases(sheets, {"Main": 1, "Copy": 2})
    assert len(dd["cases"]) == 5 and dd["duplicates"][0]["sheet"] == "Copy"
    assert atp.classify(sp) == "negative" and atp.classify(main["cases"][2]) == "ui"
    assert atp._clean_steps(sp["steps"]) == ["Tap Sign up with Email.", "Verify that the “Sign up with Email” screen is displayed.",
                                            "Enter an invalid email.", "Tap Sign Up."]
    pre, own = atp.split_at_target(atp._clean_steps(sp["steps"]), "ON_02C_Sign Up with Email")
    assert own == ["Enter an invalid email.", "Tap Sign Up."] and len(pre) == 2


def test_store_versioned_reference_with_kb_record_and_dedupe() -> None:
    ids = _seed()
    data = _workbook()
    with SessionLocal() as db:
        res = atp.store_atp_workbook(db, ids["project"], "ATP Sheet.xlsx", data, uploaded_by="qa@x",
                                     sheet_precedence={"Main": 1, "Copy": 2})
        assert res["status"] == "stored"
        rec = db.get(KnowledgeRecord, res["record"]["id"])
        ev = json.loads(rec.evidence_json)
        assert rec.kb_category == "project_requirements" and rec.category == atp.RECORD_CATEGORY
        assert rec.approval_status == "approved" and rec.version == "1"
        assert ev["historical_pass_fail_imported"] is False and ev["inventory"]["unique_cases"] == 5
        folder = settings.reference_docs_dir / db.get(Project, ids["project"]).slug / "atp_sheets" / "v1"
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["sha256"] == ev["sha256"] and manifest["filename"] == "ATP Sheet.xlsx" and manifest["fetched_at"]
        assert (folder / "ATP Sheet.xlsx").read_bytes() == data
        again = atp.store_atp_workbook(db, ids["project"], "ATP Sheet.xlsx", data, uploaded_by="qa@x")
        assert again["status"] == "unchanged"


def test_answer_records_approved_project_requirement_source_without_approving() -> None:
    ids = _seed()
    pid = ids["project"]
    with SessionLocal() as db:
        atp.store_atp_workbook(db, pid, "atp.xlsx", _workbook(), uploaded_by="qa@x", sheet_precedence={"Main": 1, "Copy": 2})
        ev = [{"test_id": "Sp_01", "sheet": "Main", "row": 3, "quote": "The user should remain on the screen"}]
        out = atp.record_atp_answer(db, pid, question_key="nav-path:edge-action:9", answer=f"{ids['email']}|swipe_left",
                                    evidence=ev, confidence="high", reasoning="ATP states it",
                                    answer_meta={"from_screen_id": ids["email"], "swipe_direction": "left"})
        assert out["status"] == "answered"
        q = db.scalar(select(QAClarification).where(QAClarification.project_id == pid,
                                                    QAClarification.question_key == "nav-path:edge-action:9"))
        meta = json.loads(q.answer_meta_json)
        assert q.status == "answered" and q.approved_by is None
        assert meta["resolution_source"] == "Approved Project Requirement" and meta["pending_qa_approval"] is True
        assert meta["atp_evidence"]["sha256"] and meta["atp_evidence"]["items"][0]["row"] == 3
        assert meta["confidence"] == "high" and meta["atp_evidence"]["historical_pass_fail_used"] is False
        with pytest.raises(atp.AtpError, match="Quote not found"):
            atp.record_atp_answer(db, pid, question_key="behavior:open", answer="x", confidence="high", reasoning="r",
                                  evidence=[{"test_id": "Sp_01", "sheet": "Main", "quote": "not in the sheet"}])
        assert db.scalar(select(QAClarification.status).where(QAClarification.project_id == pid,
                                                              QAClarification.question_key == "behavior:open")) == "open"
        with pytest.raises(atp.AtpError, match="locator question"):
            atp.record_atp_answer(db, pid, question_key="locator:missing_screen:1", answer="x", evidence=ev,
                                  confidence="high", reasoning="r")
        skipped = atp.record_atp_answer(db, pid, question_key="behavior:done", answer="no", evidence=ev,
                                        confidence="high", reasoning="r")
        assert skipped["status"] == "skipped"


def test_missing_cases_are_drafts_without_invented_locators() -> None:
    ids = _seed()
    pid = ids["project"]
    with SessionLocal() as db:
        atp.store_atp_workbook(db, pid, "atp.xlsx", _workbook(), uploaded_by="qa@x", sheet_precedence={"Main": 1, "Copy": 2})
        locs_before = db.scalar(select(func.count()).select_from(Locator).where(Locator.project_id == pid))
        res = atp.create_missing_cases(db, pid, RULES)
        assert res["plan_counts"]["existing_equivalent"] == 1  # SU 01 UI == AUTO-UI-0001 on the same screen
        assert res["plan_counts"]["empty"] == 1  # ID-only 'Firmware Update 001' row without steps/expected
        assert res["inserted"] == 3
        assert db.scalar(select(func.count()).select_from(Locator).where(Locator.project_id == pid)) == locs_before
        cases = {c.case_id: c for c in db.scalars(select(TestCase).where(TestCase.project_id == pid,
                                                                         TestCase.case_id.like("AUTO-ATP-%"))).all()}
        sp = next(c for c in cases.values() if c.title.startswith("[ATP: Sp_01]"))
        td = json.loads(sp.test_data)
        assert sp.screen_id == ids["email"] and sp.approval_status == "draft" and sp.test_type == "Negative"
        assert td["metadata"]["atp_source_id"] == "ATP: Sp_01" and td["metadata"]["historical_pass_fail_imported"] is False
        assert "Tap Sign up with Email." not in (sp.steps or "") and "Enter an invalid email." in sp.steps
        assert "error-navigation-same-screen" in sp.expected_result
        manifest = td.get("tc_seq_element_verification") or []
        assert [m["figma_element_name"] for m in manifest] == ["Email Input"]
        assert manifest[0]["value"] is None and manifest[0]["note"] == MISSING_LOCATOR_NOTE
        assert "locator" not in (sp.steps or "").lower() or MISSING_LOCATOR_NOTE in sp.steps
        unmapped = [c for c in cases.values() if c.screen_id is None]
        assert unmapped and all("blocked_by_qa" in (c.automation_readiness or "") for c in unmapped)
        qs = db.scalars(select(QAClarification).where(QAClarification.project_id == pid,
                                                      QAClarification.question_key.like("atp:target-screen:%"))).all()
        listed = {cid for q in qs for cid in json.loads(q.impacted_json)["case_ids"]}
        assert {c.case_id for c in unmapped} <= listed and all(q.status == "open" for q in qs)
        assert db.scalar(select(func.count()).select_from(TestCase).where(
            TestCase.project_id == pid, TestCase.approval_status == "approved")) == 0
        again = atp.create_missing_cases(db, pid, RULES)
        assert again["inserted"] == 0 and again["plan_counts"].get("already_imported") == 3


def test_conflict_cites_both_sources() -> None:
    ids = _seed()
    pid = ids["project"]
    with SessionLocal() as db:
        atp.store_atp_workbook(db, pid, "atp.xlsx", _workbook(), uploaded_by="qa@x", sheet_precedence={"Main": 1, "Copy": 2})
        out = atp.raise_conflict(db, pid, {
            "id": "google", "screen_id": ids["opts"], "question": "Is Google sign up present?",
            "atp_evidence": [{"test_id": "SU 01", "sheet": "Main", "quote": "Google removed from this build"}],
            "other_evidence": {"frame": "ON_02A", "texts": ["Sign up with Google"]}})
        q = db.get(QAClarification, out["id"])
        ev = json.loads(q.evidence_json)
        assert q.status == "open" and q.question_key == "atp:conflict:google"
        assert ev["atp"]["items"][0]["test_id"] == "SU 01" and ev["figma"]["frame"] == "ON_02A"
        assert atp.raise_conflict(db, pid, {"id": "google", "screen_id": ids["opts"], "question": "Is Google sign up present?",
                                            "atp_evidence": [{"test_id": "SU 01", "sheet": "Main", "quote": "Google removed"}],
                                            "other_evidence": {}})["created"] is False


def test_api_upload_list_and_guard() -> None:
    from fastapi.testclient import TestClient

    from app.main import create_app

    pid = _seed()["project"]
    with TestClient(create_app()) as client:
        login_test_client(client)
        res = client.post(f"/api/atp-sheets/upload?project_id={pid}", files={"file": ("atp.xlsx", _workbook(), "application/octet-stream")})
        assert res.status_code == 200, res.text
        bad = client.post(f"/api/atp-sheets/upload?project_id={pid}", files={"file": ("atp.xlsx", b"PK not a zip", "application/octet-stream")})
        assert bad.status_code == 400
        listed = client.get(f"/api/atp-sheets?project_id={pid}").json()
        assert listed["total"] == 1
        rec_id = listed["items"][0]["id"]
        assert client.get(f"/api/atp-sheets/{rec_id}?project_id={pid}").status_code == 200
        other = _seed()["project"]
        assert client.get(f"/api/atp-sheets/{rec_id}?project_id={other}").status_code == 404
