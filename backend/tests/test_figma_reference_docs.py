"""Figma export reference docs: validation, parsing, versioning/dedupe, frame mapping, QA, case enrichment, API/RBAC."""

from __future__ import annotations

import io
import json
import uuid
import zipfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.auth.passwords import hash_password
from app.config import settings
from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import Element, KnowledgeRecord, Locator, Project, ProjectMembership, QAClarification, Role, Screen, TestCase, User
from app.services import figma_reference_docs as frd
from tests.conftest import login_test_client
from tests.test_helpers import ensure_test_admin


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()
    ensure_test_admin()


def _pdf(items: list[tuple[float, float, float, str]], *, stamp: str = "1") -> bytes:
    """Minimal valid PDF: one text object per item (x, y, size, text) — like Figma's one-layer-per-BT export."""
    ops = []
    for x, y, size, text in items:
        esc = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops.append(f"BT /F1 {size} Tf {x} {y} Td ({esc}) Tj ET")
    stream = "\n".join(ops).encode("cp1252")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 3000 2000] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        f"<< /Producer (Figma) /CreationDate (D:2026120{stamp}) >>".encode(),
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R /Info 6 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


SIGNUP = [
    (100, 1800, 24, "ON_02A_Sign Up Options (iOS)"),
    (110, 1700, 20, "Sign up"),
    (110, 1650, 14, "Sign up with Apple"),
    (600, 1830, 24, "ON_04A_Forgot Password"),
    (610, 1700, 20, "Forgot Password"),
    (1100, 1800, 24, "HM_01A_Hamburger Menu Logged In"),
    (1110, 1700, 16, "Account Settings"),
    (110, 1300, 14, "Update September 26, 2025 “I already have an account” goes to ON_03A_Log In Options (iOS)"),
]
ERRORS = [
    (100, 1800, 24, "iOS_08_Memory Error"),
    (110, 1700, 20, "Memory Error"),
    (110, 1660, 14, "Restart your sprocket and try printing again."),
    (110, 1600, 16, "OK"),
]


def _seed(name: str) -> dict[str, int]:
    with SessionLocal() as db:
        p = Project(name=f"{name}-{uuid.uuid4().hex[:5]}", slug=f"{name.lower()}-{uuid.uuid4().hex[:6]}")
        db.add(p)
        db.flush()
        a = Screen(project_id=p.id, screen_code="ON_02A", figma_node_id="1:1", name="ON_02A_Sign Up Options (iOS)")
        f1 = Screen(project_id=p.id, screen_code="ON_04A", figma_node_id="1:2", name="ON_04A_Forgot Password")
        f2 = Screen(project_id=p.id, screen_code="ON_04A__1:3", figma_node_id="1:3", name="ON_04A_Forgot Password")
        db.add_all([a, f1, f2])
        db.flush()
        db.add(Element(project_id=p.id, screen_id=a.id, element_key="apple", name="Sign up with Apple", type="button"))
        db.add(TestCase(project_id=p.id, case_id="AUTO-UI-0001", screen_id=a.id, title="Sign up UI", expected_result="Screen shown",
                        approval_status="draft", test_data="{}"))
        db.add(TestCase(project_id=p.id, case_id="AUTO-UI-0002", screen_id=a.id, title="Sign up approved", expected_result="Shown",
                        approval_status="approved", approved_by="qa@x"))
        db.commit()
        return {"project": p.id, "screen": a.id}


def _project(pid: int) -> Project:
    with SessionLocal() as db:
        p = db.get(Project, pid)
        db.expunge(p)
        return p


@pytest.fixture(autouse=True)
def _ref_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "reference_docs_dir", tmp_path / "reference_docs")


def test_validation_rejects_bad_files() -> None:
    with pytest.raises(frd.ReferenceDocError):
        frd.detect_reference_type("x.pdf", b"PK\x03\x04not a pdf")
    with pytest.raises(frd.ReferenceDocError):
        frd.detect_reference_type("x.exe", b"MZ")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../evil.png", b"\x89PNG\r\n\x1a\n")
    with pytest.raises(frd.ReferenceDocError, match="Unsafe path"):
        frd._zip_members(buf.getvalue())
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.svg", b"<svg/>")
    with pytest.raises(frd.ReferenceDocError, match="not allowed"):
        frd._zip_members(buf.getvalue())


def test_parse_frames_navigation_and_platform_errors() -> None:
    parsed = frd.parse_reference_bytes("Signup.pdf", "pdf", _pdf(SIGNUP))
    titles = {f["title"]: f for f in parsed["frames"]}
    assert set(titles) == {"ON_02A_Sign Up Options (iOS)", "ON_04A_Forgot Password", "HM_01A_Hamburger Menu Logged In"}
    assert "Sign up with Apple" in titles["ON_02A_Sign Up Options (iOS)"]["texts"]
    # A neighbour title placed higher (wrapped) must still own its own column's text.
    assert "Forgot Password" in titles["ON_04A_Forgot Password"]["texts"]
    assert "Forgot Password" not in titles["ON_02A_Sign Up Options (iOS)"]["texts"]
    assert titles["ON_02A_Sign Up Options (iOS)"]["platform"] == "ios"
    nav = parsed["documented_navigation"]
    assert any(n["trigger"] == "I already have an account" and n["to_code"] == "ON_03A" for n in nav)
    assert "ON_03A" in parsed["referenced_codes"]

    errs = frd.parse_reference_bytes("iOS Errors.pdf", "pdf", _pdf(ERRORS))["error_messages"]
    assert errs == [{"code": "iOS_08", "title": "iOS_08_Memory Error", "platform": "ios", "heading": "Memory Error",
                     "message": "Restart your sprocket and try printing again.", "button": "OK", "removed_in_design": False}]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ON_05F_Log In - Invalid Email and/or Password.png", b"\x89PNG\r\n\x1a\nxx")
    zp = frd.parse_reference_bytes("Redesign.zip", "zip", buf.getvalue())
    assert [f["title"] for f in zp["frames"]] == ["ON_05F_Log In - Invalid Email and/or Password"]
    assert zp["frames"][0]["image_only"] is True


def test_store_versioning_dedupe_and_sections() -> None:
    ids = _seed("RefStore")
    p = _project(ids["project"])
    with SessionLocal() as db:
        r1 = frd.store_reference_upload(db, p, filename="ON_02_Log In (3).pdf", data=_pdf(SIGNUP, stamp="1"), actor="qa@x")
        assert r1["status"] == "stored"
        rec = r1["record"]
        assert rec.kb_category == "project_requirements" and rec.approval_status == "approved"
        ev = json.loads(rec.evidence_json)
        assert ev["sha256"] and str(settings.reference_docs_dir) in ev["storage_path"]
        assert p.slug in ev["storage_path"] and "figma_exports" in ev["storage_path"]
        # Identical bytes → unchanged; same content with different export metadata → alias, no new version.
        assert frd.store_reference_upload(db, p, filename="copy.pdf", data=_pdf(SIGNUP, stamp="1"))["status"] == "unchanged"
        r2 = frd.store_reference_upload(db, p, filename="ON_02_Log In (4).pdf", data=_pdf(SIGNUP, stamp="2"))
        assert r2["status"] == "duplicate_content" and r2["record"].id == rec.id
        # Same base name, disjoint frames → different Figma section (separate document), not a new version.
        r3 = frd.store_reference_upload(db, p, filename="ON_02_Log In (5).pdf", data=_pdf(ERRORS))
        assert r3["status"] == "stored" and frd.serialize_record(r3["record"])["document"] != "ON_02_Log In"
        # Changed content, overlapping frames → v2; v1 superseded.
        r4 = frd.store_reference_upload(db, p, filename="ON_02_Log In (6).pdf", data=_pdf(SIGNUP + [(1110, 1600, 14, "Log Out")]))
        assert r4["record"].version == "2"
        docs = frd.list_reference_docs(db, p.id)
        v1 = next(d for d in docs if d["id"] == rec.id)
        assert v1["current"] is False and v1["revalidation_status"] == "superseded" and v1["aliases"]


def test_apply_maps_frames_creates_qa_and_enriches_cases_with_isolation() -> None:
    ids = _seed("RefApply")
    other = _seed("RefOther")
    p = _project(ids["project"])
    with SessionLocal() as db:
        frd.store_reference_upload(db, p, filename="Signup.pdf", data=_pdf(SIGNUP))
        res = frd.apply_reference_docs(db, p.id, create_cases=False)
    rep = res["report"]
    assert rep["counts"] == {"mapped": 1, "ambiguous": 1, "missing": 1}
    doc = rep["by_document"][0]
    assert [m["code"] for m in doc["missing"]] == ["HM_01A"]
    assert [m["code"] for m in doc["ambiguous"]] == ["ON_04A"]
    assert set(res["enriched"]["updated_case_ids"]) == {"AUTO-UI-0001", "AUTO-UI-0002"}
    assert res["enriched"]["requires_reapproval_case_ids"] == ["AUTO-UI-0002"]
    with SessionLocal() as db:
        keys = set(db.scalars(select(QAClarification.question_key).where(QAClarification.project_id == p.id)).all())
        assert "figref:ambiguous:ON_04A" in keys and any(k.startswith("figref:missing:") for k in keys)
        tc = db.scalar(select(TestCase).where(TestCase.project_id == p.id, TestCase.case_id == "AUTO-UI-0001"))
        assert frd.REF_BLOCK_START in tc.expected_result and "Sign up with Apple" in tc.expected_result
        assert tc.expected_result.startswith("Screen shown")
        approved = db.scalar(select(TestCase).where(TestCase.project_id == p.id, TestCase.case_id == "AUTO-UI-0002"))
        meta = json.loads(approved.test_data)["metadata"]
        assert approved.approval_status == "draft" and meta["requires_reapproval"] and meta["approval_change_log"]
        assert (db.scalar(select(func.count()).select_from(Locator).where(Locator.project_id == p.id)) or 0) == 0
        untouched = db.scalar(select(TestCase).where(TestCase.project_id == other["project"], TestCase.case_id == "AUTO-UI-0001"))
        assert frd.REF_BLOCK_START not in (untouched.expected_result or "")
        assert not db.scalars(select(QAClarification).where(QAClarification.project_id == other["project"])).all()
    with SessionLocal() as db:
        again = frd.apply_reference_docs(db, p.id, create_cases=False)
    assert again["enriched"]["updated_case_ids"] == [] and again["qa_clarifications"]["created_ids"] == []


def _member(email: str, role_slug: str, pid: int) -> None:
    with SessionLocal() as db:
        role = db.scalar(select(Role).where(Role.slug == role_slug))
        user = db.scalar(select(User).where(User.email == email))
        if not user:
            user = User(email=email, display_name=email, password_hash=hash_password("pw-123456"), is_active=True)
            db.add(user)
            db.flush()
        db.add(ProjectMembership(project_id=pid, user_id=user.id, role_id=role.id))
        db.commit()


def _client(email: str | None = None) -> TestClient:
    client = TestClient(create_app())
    client.__enter__()
    if email:
        login_test_client(client, email, "pw-123456")
    else:
        login_test_client(client)
    return client


def test_api_upload_list_report_and_rbac() -> None:
    ids = _seed("RefApi")
    pid = ids["project"]
    client = _client()
    res = client.post(f"/api/reference-docs/upload?project_id={pid}", files={"file": ("Signup.pdf", _pdf(SIGNUP), "application/pdf")})
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "stored" and res.json()["document"]["frame_count"] == 3
    bad = client.post(f"/api/reference-docs/upload?project_id={pid}", files={"file": ("x.pdf", b"not a pdf", "application/pdf")})
    assert bad.status_code == 400
    listed = client.get(f"/api/reference-docs?project_id={pid}").json()
    assert listed["total"] == 1
    rec_id = listed["items"][0]["id"]
    assert client.get(f"/api/reference-docs/{rec_id}/file?project_id={pid}").status_code == 200
    rep = client.get(f"/api/reference-docs/report?project_id={pid}").json()
    assert rep["counts"]["missing"] == 1 and "mapping" not in rep
    other = _seed("RefApiOther")["project"]
    assert client.get(f"/api/reference-docs/{rec_id}?project_id={other}").status_code == 404

    _member("viewer-ref@test.local", "viewer", pid)
    viewer = _client("viewer-ref@test.local")
    assert viewer.get(f"/api/reference-docs?project_id={pid}").status_code == 200
    up = viewer.post(f"/api/reference-docs/upload?project_id={pid}", files={"file": ("S.pdf", _pdf(SIGNUP), "application/pdf")})
    assert up.status_code == 403
    assert viewer.post(f"/api/reference-docs/apply?project_id={pid}").status_code == 403
