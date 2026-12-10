"""DFD upload → automatic navigation-question resolution (approved DFD only) → Cursor AI suggestions.

Cursor is mocked (no live calls). Uses the Demo-like seed from test_dfd_kb_ai_qa (throwaway projects).
"""
from __future__ import annotations

import json
import re
import time

import pytest
from sqlalchemy import select

from app.database import SessionLocal, engine, init_db
from app.models import AiSetting, AiSuggestion, NavFlow, QAClarification
from app.services.ai import config_store, service
from app.services.ai.providers import ProviderResult
from tests.conftest import login_test_client
from tests.test_dfd_kb_ai_qa import FIX, _client, _member, _seed, _upload
from tests.test_helpers import ensure_test_admin

CURSOR_KEY = "crsr_" + "f1e2d3c4b5a6f7e8d9c0b1a2f3e4d5c6"
MOMENTS = (FIX / "moments_dfd.json").read_bytes()


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    init_db()
    ensure_test_admin()


class FakeCursor:
    """Answers every question id in the batch with INSUFFICIENT_EVIDENCE (or a fixed option) — never approves."""

    name = "cursor"

    def __init__(self) -> None:
        self.calls = 0

    def configured(self) -> bool:
        return True

    def list_models(self):
        return [{"id": "composer-2.5"}]

    def generate(self, prompt, *, model=None, images=None):
        self.calls += 1
        inp = prompt.split("INPUT:", 1)[1]
        ids = sorted({int(x) for x in re.findall(r'"id":\s*(\d+)', inp)})
        data = {"suggestions": [{"id": i, "answer": "INSUFFICIENT_EVIDENCE", "reasoning": "mock", "model_confidence": 0} for i in ids]}
        return ProviderResult("cursor", model or "composer-2.5", text=json.dumps(data), tokens_in=40, tokens_out=8,
                              tokens_total=48, usage_reported=True)


@pytest.fixture()
def cursor(monkeypatch):
    with SessionLocal() as db:
        config_store.save_provider_key(db, "cursor", CURSOR_KEY, "test")
        config_store.update_config(db, {"ai_enabled": True, "cursor_model": "auto", "gemini_fallback_enabled": False,
                                        "modules": {k: True for k in config_store.AI_MODULES}}, "test")
    service._MODEL_CACHE.clear()
    monkeypatch.setattr(service, "_sleep", lambda s: None)
    fake = FakeCursor()
    monkeypatch.setattr(service, "provider_factory", lambda db: (fake, None, [CURSOR_KEY]))
    yield fake
    with SessionLocal() as db:
        for row in db.scalars(select(AiSetting)).all():
            db.delete(row)
        db.commit()


def _upload_run(client, pid, *, approve: bool, request_ai: bool = True, data: bytes = MOMENTS, name: str = "moments.json"):
    return client.post(
        f"/api/dfd/upload?project_id={pid}",
        files={"file": (name, data)},
        data={"approve_as_source": str(approve).lower(), "request_ai": str(request_ai).lower(), "background": "false"},
    )


def _rows(pid: int) -> list[QAClarification]:
    with SessionLocal() as db:
        return list(db.scalars(select(QAClarification).where(QAClarification.project_id == pid)).all())


def test_upload_and_approve_auto_resolves_supported_questions(cursor):
    ids = _seed("PipeAppr")
    pid = ids["project"]
    client = _client()
    assert client.post(f"/api/clarifications/sync?project_id={pid}").status_code == 200
    r = _upload_run(client, pid, approve=True, request_ai=False)
    assert r.status_code == 200, r.text
    res = r.json()["pipeline"]["result"]
    assert res["status"] == "completed" and res["approval_status"] == "approved"
    assert res["edges_extracted"] == 15 and res["extraction"]["method"] == "deterministic_json"
    assert res["auto_resolution"]["by_source"].get("Approved DFD", 0) >= 1
    assert res["mapping"].get("ambiguous", 0) >= 1  # never silent: 'Onboarding 1' stays with QA
    assert res["ai"]["status"] == "skipped" and cursor.calls == 0
    with SessionLocal() as db:
        logout_q = db.scalar(select(QAClarification).where(
            QAClarification.project_id == pid, QAClarification.question_key == "nav:unresolved:figma.nav.unresolved.logout"))
        meta = json.loads(logout_q.answer_meta_json)
        assert logout_q.status == "approved" and meta["resolution_source"] == "Approved DFD"
        ev = meta["resolution_evidence"]
        assert ev["dfd_edge_id"] and ev["dfd_version_id"] == res["version_id"] and len(ev["dfd_sha256"]) == 64
        mapping_q = db.scalar(select(QAClarification).where(
            QAClarification.project_id == pid, QAClarification.question_key == "dfd:mapping:onboarding 1"))
        assert mapping_q is not None and mapping_q.status == "open"
        flow = db.scalar(select(NavFlow).where(NavFlow.project_id == pid, NavFlow.from_screen_id == ids["Screen/Home"],
                                               NavFlow.to_screen_id == ids["Screen/Login"]))
        assert json.loads(flow.steps_json)["trigger"]["locatorId"] == "tid:home_logout_btn"  # Figma locator kept


def test_upload_without_approval_resolves_nothing(cursor):
    ids = _seed("PipePending")
    pid = ids["project"]
    client = _client()
    client.post(f"/api/clarifications/sync?project_id={pid}")
    before = {q.id: q.status for q in _rows(pid)}
    res = _upload_run(client, pid, approve=False).json()["pipeline"]["result"]
    assert res["status"] == "pending_approval" and res["can_approve"] is True
    assert res["auto_resolution"]["resolved"] == 0 and res["ai"]["status"] == "skipped"
    assert res["edges_extracted"] == 15 and "Approve & Resolve" in res["message"]
    after = {q.id: q.status for q in _rows(pid)}
    assert all(after[i] == s for i, s in before.items())
    assert not any(q.status == "approved" for q in _rows(pid))
    assert cursor.calls == 0
    vid = res["version_id"]
    res2 = client.post(f"/api/dfd/versions/{vid}/auto-resolve?project_id={pid}",
                       json={"approve": True, "request_ai": False, "background": False}).json()["result"]
    assert res2["status"] == "completed" and res2["auto_resolution"]["by_source"].get("Approved DFD", 0) >= 1


def test_remaining_questions_get_ai_suggestions_not_approvals_and_rerun_is_idempotent(cursor):
    ids = _seed("PipeAi")
    pid = ids["project"]
    client = _client()
    client.post(f"/api/clarifications/sync?project_id={pid}")
    res = _upload_run(client, pid, approve=True).json()["pipeline"]["result"]
    open_ids = {q.id for q in _rows(pid) if q.status == "open"}
    assert open_ids and res["ai"]["created"] == len(open_ids) and cursor.calls >= 1
    assert res["ai"]["tokens_in"] > 0 and res["open_remaining"] == len(open_ids)
    assert res["needs_manual_qa"] == len(open_ids)  # all mock answers are INSUFFICIENT_EVIDENCE
    with SessionLocal() as db:
        sugg = list(db.scalars(select(AiSuggestion).where(AiSuggestion.project_id == pid)).all())
        assert sugg and all(s.status == "pending" for s in sugg)
        assert {s.clarification_id for s in sugg} == open_ids
    assert all(q.status == "open" for q in _rows(pid) if q.id in open_ids)  # never auto-approved
    calls = cursor.calls
    vid = res["version_id"]
    again = client.post(f"/api/dfd/versions/{vid}/auto-resolve?project_id={pid}",
                        json={"approve": False, "background": False}).json()["result"]
    assert again["status"] == "completed" and again["auto_resolution"]["resolved"] == 0
    assert again["ai"]["created"] == 0 and cursor.calls == calls


def test_conflict_becomes_question_with_both_evidences(cursor):
    ids = _seed("PipeConf")
    pid = ids["project"]
    with SessionLocal() as db:
        db.add(NavFlow(project_id=pid, flow_key="figma.nav.signup-login", from_screen_id=ids["Screen/Signup"],
                       to_screen_id=ids["Screen/Login"], steps_json=json.dumps({"kind": "resolved_edge", "evidence": "figma_reaction",
                       "trigger": {"type": "ON_CLICK", "locatorId": "tid:signup_login_link"}})))
        db.commit()
    client = _client()
    data = json.dumps({"edges": [["Sign Up screen", "Home screen", "Log in link"]]}).encode()
    res = _upload_run(client, pid, approve=True, data=data, name="conflict.json").json()["pipeline"]["result"]
    assert res["comparison"]["conflicts"] == 1 and res["approval"]["summary"]["conflicts_pending"] == 1
    with SessionLocal() as db:
        q = db.scalar(select(QAClarification).where(QAClarification.project_id == pid, QAClarification.question_key.like("dfd:conflict:%")))
        ev = json.loads(q.evidence_json)
        assert q.status == "open"
        assert ev["figma"]["destination_screen_id"] == ids["Screen/Login"] and ev["dfd"]["destination_screen_id"] == ids["Screen/Home"]
        assert db.scalar(select(AiSuggestion).where(AiSuggestion.clarification_id == q.id)).status == "pending"
        figma_edge = db.scalar(select(NavFlow).where(NavFlow.project_id == pid, NavFlow.flow_key == "figma.nav.signup-login"))
        assert figma_edge.to_screen_id == ids["Screen/Login"]  # Figma edge untouched


def test_pipeline_project_isolation(cursor):
    a, b = _seed("PipeIsoA"), _seed("PipeIsoB")
    client = _client()
    for p in (a, b):
        client.post(f"/api/clarifications/sync?project_id={p['project']}")
    before_b = {q.id: (q.status, q.answer) for q in _rows(b["project"])}
    res = _upload_run(client, a["project"], approve=True).json()["pipeline"]["result"]
    assert res["auto_resolution"]["resolved"] >= 1
    assert {q.id: (q.status, q.answer) for q in _rows(b["project"])} == before_b
    with SessionLocal() as db:
        assert db.scalar(select(AiSuggestion).where(AiSuggestion.project_id == b["project"])) is None
    vid = res["version_id"]
    assert client.post(f"/api/dfd/versions/{vid}/auto-resolve?project_id={b['project']}", json={"background": False}).status_code == 404


def test_background_job_progress_and_project_scoped_polling(cursor):
    ids = _seed("PipeJob")
    pid, other = ids["project"], _seed("PipeJobOther")["project"]
    client = _client()
    r = client.post(f"/api/dfd/upload?project_id={pid}", files={"file": ("m.json", MOMENTS)},
                    data={"approve_as_source": "true", "request_ai": "false"})
    job = r.json()["pipeline"]["job"]
    assert job["status"] == "running" and job["stages"][0] == "validate"
    assert client.get(f"/api/dfd/pipeline/{job['job_id']}?project_id={other}").status_code == 404
    for _ in range(100):
        job = client.get(f"/api/dfd/pipeline/{job['job_id']}?project_id={pid}").json()
        if job["status"] != "running":
            break
        time.sleep(0.1)
    assert job["status"] == "completed", job
    assert job["result"]["auto_resolution"]["by_source"].get("Approved DFD", 0) >= 1
    assert [e["stage"] for e in job["log"]][:4] == ["validate", "extract", "map", "compare"]


def test_manual_steps_refused_while_pipeline_runs():
    from app.services import dfd_pipeline

    ids = _seed("PipeBusy")
    pid = ids["project"]
    client = _client()
    vid = _upload(client, pid, "m.json", MOMENTS).json()["version"]["id"]
    fake_job = {"job_id": "busy0001", "project_id": pid, "version_id": vid, "status": "running", "stage": "map",
                "cancel_requested": False}
    dfd_pipeline._JOBS["busy0001"] = fake_job
    try:
        for path in (f"/api/dfd/versions/{vid}/extract", f"/api/dfd/versions/{vid}/compare",
                     f"/api/dfd/versions/{vid}/approve", "/api/dfd/resolve-questions"):
            r = client.post(f"{path}?project_id={pid}", json={})
            assert r.status_code == 409 and "busy0001" in r.json()["detail"], (path, r.text)
        assert dfd_pipeline.start_pipeline_job(pid, vid, actor="t")["job_id"] == "busy0001"
    finally:
        dfd_pipeline._JOBS.pop("busy0001", None)


def test_cancel_before_start_stops_pipeline():
    from app.services.dfd_pipeline import PipelineCancelled, run_dfd_pipeline

    ids = _seed("PipeCancel")
    pid = ids["project"]
    client = _client()
    vid = _upload(client, pid, "m.json", MOMENTS).json()["version"]["id"]
    with SessionLocal() as db, pytest.raises(PipelineCancelled):
        run_dfd_pipeline(db, pid, vid, actor="t", approve=True, can_approve=True, cancel_check=lambda: True)
    assert not any(q.status == "approved" for q in _rows(pid))


def test_pipeline_rbac(cursor):
    ids = _seed("PipeRbac")
    pid = ids["project"]
    _member(f"eng-{pid}@test.local", "qa_engineer", pid)
    _member(f"view-{pid}@test.local", "viewer", pid)
    from fastapi.testclient import TestClient

    from app.main import create_app

    eng = TestClient(create_app())
    eng.__enter__()
    login_test_client(eng, f"eng-{pid}@test.local", "pw-123456")
    assert eng.get(f"/api/dfd?project_id={pid}").json()["can_approve"] is False
    assert _upload_run(eng, pid, approve=True).status_code == 403
    res = _upload_run(eng, pid, approve=False, request_ai=False).json()["pipeline"]["result"]
    assert res["status"] == "pending_approval" and res["can_approve"] is False and "QA Lead" in res["message"]
    vid = res["version_id"]
    assert eng.post(f"/api/dfd/versions/{vid}/auto-resolve?project_id={pid}", json={"approve": True, "background": False}).status_code == 403
    viewer = TestClient(create_app())
    viewer.__enter__()
    login_test_client(viewer, f"view-{pid}@test.local", "pw-123456")
    assert _upload_run(viewer, pid, approve=False).status_code == 403
    assert viewer.post(f"/api/dfd/versions/{vid}/auto-resolve?project_id={pid}", json={"background": False}).status_code == 403
