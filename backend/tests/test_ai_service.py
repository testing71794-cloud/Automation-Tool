"""Centralized AI service (Cursor primary, Gemini fallback) — all providers mocked; no live calls."""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from app.auth.passwords import hash_password
from app.database import SessionLocal, engine, init_db
from app.main import create_app
from app.models import AiJob, AiRequest, AiSetting, AiSuggestion, Project, ProjectMembership, QAClarification, Role, Screen, TestCase, User
from app.services.ai import config_store, jobs, service
from app.services.ai.errors import AiOutputInvalid, AiProviderError, AiQuotaExceeded, AiTransientError, AiUnsupportedInput
from app.services.ai.guard import REPO_ROOT
from app.services.ai.priority import resolve_with_priority
from app.services.ai.providers import CursorProvider, ProviderResult
from app.services.ai.schemas import ExplanationOut, ReportSummaryOut
from tests.conftest import login_test_client
from tests.test_helpers import ensure_test_admin

CURSOR_KEY = "crsr_" + "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6"
GEMINI_KEY = "AIza" + "SyTESTkeyTESTkeyTESTkeyTESTkey1234"


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url)
    init_db()
    ensure_test_admin()


class FakeProvider:
    def __init__(self, name: str, responses: list, models: list[str] | None = None):
        self.name = name
        self.responses = list(responses)
        self.calls: list[tuple] = []
        self.models = models or ["composer-2.5", "gpt-5.4-medium"]

    def configured(self) -> bool:
        return True

    def list_models(self):
        return [{"id": m} for m in self.models]

    def generate(self, prompt, *, model=None, images=None):
        self.calls.append((model, prompt, images))
        r = self.responses.pop(0) if self.responses else ProviderResult(self.name, model, text="{}")
        if isinstance(r, Exception):
            raise r
        return r


def ok(text: str, provider: str = "cursor", model: str = "composer-2.5", tokens: bool = True) -> ProviderResult:
    return ProviderResult(provider, model, text=text, tokens_in=50 if tokens else None, tokens_out=10 if tokens else None,
                          tokens_total=60 if tokens else None, usage_reported=tokens)


@pytest.fixture()
def ai_env(monkeypatch):
    """Configure keys (encrypted) and install fake providers; restore config afterwards."""
    with SessionLocal() as db:
        config_store.save_provider_key(db, "cursor", CURSOR_KEY, "test")
        config_store.update_config(db, {"ai_enabled": True, "cursor_model": "auto", "gemini_fallback_enabled": True,
                                        "modules": {k: True for k in config_store.AI_MODULES}}, "test")
    service._MODEL_CACHE.clear()
    monkeypatch.setattr(service, "_sleep", lambda s: None)
    state: dict = {"cursor": FakeProvider("cursor", []), "gemini": None}
    monkeypatch.setattr(service, "provider_factory", lambda db: (state["cursor"], state["gemini"], [CURSOR_KEY, GEMINI_KEY]))
    yield state
    with SessionLocal() as db:
        for row in db.scalars(select(AiSetting)).all():
            db.delete(row)
        db.commit()


def _project(name="Ai") -> int:
    with SessionLocal() as db:
        p = Project(name=f"{name}-{uuid.uuid4().hex[:6]}", slug=f"{name.lower()}-{uuid.uuid4().hex[:6]}")
        db.add(p)
        db.commit()
        return p.id


def _run(pid, payload=None, schema=ExplanationOut, module="assistant", **kw):
    with SessionLocal() as db:
        return service.run_ai_task(db, project_id=pid, module=module, task="t", instruction="explain",
                                   payload=payload or {"details": "x"}, schema=schema, **kw)


EXPL = json.dumps({"explanation": "Because.", "likely_causes": ["a"]})


def test_priority_order_skips_ai_when_evidence_resolves():
    called = []
    res = resolve_with_priority(deterministic=lambda: None, approved_kb=lambda: "kb-answer",
                                figma_dfd=lambda: called.append("figma") or "x", ai=lambda: called.append("ai"))
    assert res.resolved_by == "approved_kb" and res.result == "kb-answer" and called == []
    assert [t["layer"] for t in res.trace] == ["deterministic", "approved_kb"]
    res2 = resolve_with_priority(deterministic=lambda: None, previous_qa=lambda: None)
    assert res2.resolved_by == "manual_qa"


def test_ai_permanent_kb_rules_seeded():
    from app.models import KnowledgeRecord
    from app.services.knowledge import AI_PRIORITY_RULE_KEY, AI_PROVIDER_RULE_KEY, ensure_ai_kb_rules

    init_db()
    with SessionLocal() as db:
        ensure_ai_kb_rules(db)
        ensure_ai_kb_rules(db)
        rows = db.scalars(select(KnowledgeRecord).where(
            KnowledgeRecord.seed_key.in_([AI_PROVIDER_RULE_KEY, AI_PRIORITY_RULE_KEY]))).all()
        assert len(rows) == 2 and all(r.project_id is None and r.approval_status == "verified" for r in rows)
        assert any("Cursor AI" in r.title for r in rows)


def test_cache_hit_avoids_second_provider_call(ai_env):
    pid = _project()
    ai_env["cursor"].responses = [ok(EXPL)]
    first = _run(pid)
    second = _run(pid)
    assert first.status == "ok" and first.provider == "cursor" and first.tokens_total == 60
    assert second.status == "cached" and len(ai_env["cursor"].calls) == 1
    with SessionLocal() as db:
        hit = db.get(AiRequest, second.request_id)
        assert hit.cache_hit and hit.tokens_total is None


def test_identical_ai_payload_is_not_reused_across_projects(ai_env):
    first_project, second_project = _project("Sense"), _project("LEAVLY")
    ai_env["cursor"].responses = [ok(EXPL), ok(EXPL)]

    first = _run(first_project, payload={"details": "isolated project evidence"})
    second = _run(second_project, payload={"details": "isolated project evidence"})

    assert first.status == second.status == "ok"
    assert len(ai_env["cursor"].calls) == 2
    with SessionLocal() as db:
        rows = db.scalars(select(AiRequest).where(AiRequest.id.in_([first.request_id, second.request_id]))).all()
        assert {row.project_id for row in rows} == {first_project, second_project}
        assert not any(row.cache_hit for row in rows)


def test_retry_transient_then_success_and_unreported_usage_stays_null(ai_env):
    pid = _project()
    ai_env["cursor"].responses = [AiTransientError("blip"), ok(EXPL, tokens=False)]
    out = _run(pid)
    assert out.status == "ok" and len(ai_env["cursor"].calls) == 2
    assert out.tokens_total is None and out.usage_reported is False


def test_quota_switches_cursor_models_without_gemini_fallback(ai_env):
    pid = _project()
    ai_env["cursor"].responses = [AiQuotaExceeded("usage limit")] * 2 + [
        ProviderResult("cursor", "gpt-5.4-medium", data=json.loads(EXPL))
    ]
    out = _run(pid)
    models = [c[0] for c in ai_env["cursor"].calls]
    assert models == ["composer-2.5", "auto", "gpt-5.4-medium"]
    assert out.status == "ok" and out.provider == "cursor" and out.model == "gpt-5.4-medium"
    assert [t["result"] for t in out.fallback_trail] == ["quota_exhausted", "quota_exhausted", "ok"]


def test_quota_exhausted_without_fallback(ai_env):
    pid = _project()
    ai_env["cursor"].responses = [AiQuotaExceeded("credits exhausted")] * 3
    out = _run(pid)
    assert out.status == "quota_exhausted" and "progress saved" in out.message


def test_invalid_json_and_schema_rejected(ai_env):
    pid = _project()
    ai_env["cursor"] = FakeProvider("cursor", [ok("not json at all"), ok("still not json")], models=[])
    with SessionLocal() as db:
        config_store.update_config(db, {"cursor_model": "composer-2.5"}, "t")
    assert _run(pid).status == "invalid_output"
    ai_env["cursor"].responses = [ok(json.dumps({"highlights": []}))] * 2
    out = _run(pid, payload={"m": 1}, schema=ReportSummaryOut, module="report_summary")
    assert out.status == "invalid_output" and "schema" in out.message


def test_locator_fabrication_guard(ai_env):
    pid = _project()
    bad = json.dumps({"explanation": "use this", "xpath": "//android.widget.Button[@text='Go']"})
    ai_env["cursor"].responses = [ok(bad)] * 6
    assert _run(pid, allowed_locators=["login_button"]).status == "invalid_output"
    good = json.dumps({"explanation": "Figma id differs", "locator_id": "login_button"})
    ai_env["cursor"].responses = [ok(good)]
    assert _run(pid, payload={"d": 2}, allowed_locators=["login_button"]).status == "ok"


def test_isolation_blocks_secrets_and_repo_paths_and_prompt_is_clean(ai_env):
    pid = _project()
    for payload in ({"details": f"key {CURSOR_KEY}"}, {"log": f"{REPO_ROOT}\\backend\\app\\main.py"},
                    {"storage_path": "x"}, {"db": "data/portal.db"}):
        out = _run(pid, payload=payload)
        assert out.status == "blocked", payload
    assert ai_env["cursor"].calls == []
    ai_env["cursor"].responses = [ok(EXPL)]
    assert _run(pid, payload={"details": "Login button missing"}).status == "ok"
    prompt = ai_env["cursor"].calls[-1][1]
    for forbidden in (str(REPO_ROOT), "portal.db", CURSOR_KEY, GEMINI_KEY):
        assert forbidden not in prompt
    assert "no tools" in prompt.lower() and "never invent" in prompt.lower()


def test_module_disable_and_not_configured(ai_env):
    pid = _project()
    with SessionLocal() as db:
        config_store.update_config(db, {"modules": {"assistant": False}}, "t")
        assert config_store.module_availability(db, "assistant")["available"] is False
    out = _run(pid)
    assert out.status == "disabled" and ai_env["cursor"].calls == []
    with SessionLocal() as db:
        config_store.update_config(db, {"modules": {"assistant": True}}, "t")
        config_store.clear_provider_key(db, "cursor", "t")
    assert _run(pid).status == "not_configured"


def test_provider_error_message_redacts_key(ai_env):
    pid = _project()
    ai_env["cursor"] = FakeProvider("cursor", [AiProviderError(f"boom {CURSOR_KEY}")] * 2, models=[])
    with SessionLocal() as db:
        config_store.update_config(db, {"cursor_model": "composer-2.5"}, "t")
    out = _run(pid)
    assert out.status == "failed" and CURSOR_KEY not in out.message
    with SessionLocal() as db:
        assert CURSOR_KEY not in (db.get(AiRequest, out.request_id).error_message or "")


def test_cursor_provider_runs_isolated_text_only(monkeypatch, tmp_path):
    import os

    import cursor_sdk

    seen = {}

    class FakeRun:
        def wait(self):
            return SimpleNamespace(status="finished", result=EXPL, usage=SimpleNamespace(input_tokens=7, output_tokens=3, total_tokens=10),
                                   model=SimpleNamespace(id="composer-2.5"), id="run-1", error_code=None, error_message=None)

    class FakeAgent:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def send(self, message):
            seen["message"] = message
            seen["cwd_listing"] = os.listdir(seen["cwd"])
            return FakeRun()

        def get_usage(self, run_id=None):
            raise RuntimeError("feature_unavailable")

    def fake_create(options=None, *, client=None, **kw):
        seen["options"] = options
        seen["client"] = client
        seen["cwd"] = options.local.cwd
        return FakeAgent()

    from app.services.ai import sdk_compat

    client = object()
    monkeypatch.setattr(sdk_compat, "isolated_client", lambda: client)
    monkeypatch.setattr(cursor_sdk.Agent, "create", staticmethod(fake_create))
    res = CursorProvider(CURSOR_KEY).generate("prompt", model="auto", images=[(b"\x89PNG", "image/png")])
    assert seen["client"] is client
    opts = seen["options"]
    assert opts.tools == [] and opts.local.setting_sources == [] and opts.local.load_parent_rules is False
    assert seen["cwd_listing"] == [] and not os.path.exists(seen["cwd"])
    assert str(REPO_ROOT) not in str(seen["cwd"])
    assert res.tokens_total == 10 and res.cost_cents is None and res.usage_reported
    with pytest.raises(AiUnsupportedInput):
        CursorProvider(CURSOR_KEY).generate("p", model="auto", images=[(b"%PDF", "application/pdf")])


def _sdk_signature_guard():
    """Fail loudly if the installed SDK shape the provider relies on changes."""
    import inspect

    import cursor_sdk

    for fn in (cursor_sdk.Cursor.me, cursor_sdk.Cursor.models.list, cursor_sdk.Agent.create):
        params = inspect.signature(fn).parameters
        assert "client" in params and "api_key" in params or fn is cursor_sdk.Agent.create
    assert "client" in inspect.signature(cursor_sdk.Agent.create).parameters
    from cursor_sdk._bridge import Bridge, StderrLines, parse_discovery_line  # noqa: F401
    from cursor_sdk._client import Client  # noqa: F401


@pytest.mark.parametrize("case", ["success", "invalid_key", "no_credits", "network", "bridge", "unexpected"])
def test_cursor_test_connection_real_sdk_shape(monkeypatch, case):
    import cursor_sdk

    from app.services.ai import sdk_compat
    from app.services.ai.errors import AiAuthError, AiError

    _sdk_signature_guard()
    client = object()
    monkeypatch.setattr(sdk_compat, "isolated_client", lambda: client)
    monkeypatch.setattr(sdk_compat, "reset_client", lambda: None)
    errors = {
        "invalid_key": cursor_sdk.AuthenticationError(f"Invalid API key {CURSOR_KEY}", status=401),
        "no_credits": cursor_sdk.CursorAgentError("Usage limit reached: insufficient credits", status=402),
        "network": cursor_sdk.NetworkError("connection refused"),
        "bridge": cursor_sdk.CursorSDKError("Timed out waiting for bridge discovery"),
        "unexpected": AttributeError("module 'os' has no attribute 'get_blocking'"),
    }

    def fake_me(*, client=None, api_key=None):
        assert client is not None and api_key == CURSOR_KEY
        if case in errors:
            raise errors[case]
        return SimpleNamespace(api_key_name="ci-key")

    monkeypatch.setattr(cursor_sdk.Cursor, "me", staticmethod(fake_me))
    monkeypatch.setattr(cursor_sdk.Cursor.models, "list",
                        lambda *, client=None, api_key=None: [SimpleNamespace(id="composer-2.5", display_name="Composer", description="")])
    prov = CursorProvider(CURSOR_KEY)
    if case == "success":
        info = prov.test_connection()
        assert info["api_key_name"] == "ci-key" and info["models"][0]["id"] == "composer-2.5"
        return
    with pytest.raises(AiError) as ei:
        prov.test_connection()
    exc, text = ei.value, str(ei.value)
    assert CURSOR_KEY not in text and "AttributeError" not in text.split("(")[0]
    expected = {"invalid_key": AiAuthError, "no_credits": AiQuotaExceeded, "network": AiTransientError}
    if case in expected:
        assert isinstance(exc, expected[case])
    if case == "unexpected":
        assert text.startswith("Cursor SDK call failed")
    if case == "bridge":
        assert "bridge failed" in text


def test_windows_safe_bridge_discovery_reads_ready_line():
    import subprocess
    import sys

    from cursor_sdk._bridge import READY_LINE_PREFIX, StderrLines

    from app.services.ai.sdk_compat import _threaded_read_discovery

    script = (f"import sys; sys.stderr.write({READY_LINE_PREFIX!r} + '{{\"url\": \"http://127.0.0.1:1\"}}\\nafter\\n');"
              "sys.stderr.flush()")
    proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    lines = StderrLines()
    try:
        assert _threaded_read_discovery(proc, 20, lines) == {"url": "http://127.0.0.1:1"}
    finally:
        proc.wait(10)


# ---------------------------------------------------------------------------
# API: credentials RBAC, masking, no key leakage
# ---------------------------------------------------------------------------


def _client(email=None, password=None) -> TestClient:
    c = TestClient(create_app())
    c.__enter__()
    if email:
        login_test_client(c, email, password)
    else:
        login_test_client(c)
    return c


def _user(role: str, pid: int) -> str:
    email = f"{role}-{uuid.uuid4().hex[:5]}@test.local"
    with SessionLocal() as db:
        r = db.scalar(select(Role).where(Role.slug == role))
        u = User(email=email, display_name=email, password_hash=hash_password("pw-123456"), is_active=True)
        db.add(u)
        db.flush()
        db.add(ProjectMembership(project_id=pid, user_id=u.id, role_id=r.id))
        db.commit()
    return email


def test_credentials_admin_only_masked_encrypted_no_leak(caplog):
    pid = _project("Rbac")
    admin = _client()
    caplog.set_level(logging.DEBUG)
    r = admin.put(f"/api/ai/credentials/cursor?project_id={pid}", json={"api_key": CURSOR_KEY})
    assert r.status_code == 200, r.text
    body = r.text
    assert CURSOR_KEY not in body and r.json()["cursor"]["configured"] and r.json()["cursor"]["key_masked"].startswith("crsr")
    with SessionLocal() as db:
        stored = db.scalar(select(AiSetting).where(AiSetting.key == "cursor_api_key")).value
        assert stored.startswith("fernet:") and CURSOR_KEY not in stored
    for path in ("/api/ai/config", f"/api/ai/requests?project_id={pid}", f"/api/ai/usage?project_id={pid}",
                 "/api/ai/availability?module=assistant"):
        assert CURSOR_KEY not in admin.get(path).text
    lead = _client(_user("qa_lead", pid), "pw-123456")
    assert lead.put(f"/api/ai/credentials/cursor?project_id={pid}", json={"api_key": "crsr_other_key_123456"}).status_code == 403
    assert lead.delete(f"/api/ai/credentials/cursor?project_id={pid}").status_code == 403
    assert lead.put(f"/api/ai/config?project_id={pid}", json={"ai_enabled": False}).status_code == 403
    assert lead.post(f"/api/ai/test-connection?project_id={pid}", json={}).status_code == 403
    assert lead.get("/api/ai/config").status_code == 200 and CURSOR_KEY not in lead.get("/api/ai/config").text
    assert admin.delete(f"/api/ai/credentials/cursor?project_id={pid}").json()["cursor"]["configured"] is False
    assert CURSOR_KEY not in caplog.text


def test_test_connection_uses_identity_and_models_only(monkeypatch):
    pid = _project("Conn")
    admin = _client()
    admin.put(f"/api/ai/credentials/cursor?project_id={pid}", json={"api_key": CURSOR_KEY})
    monkeypatch.setattr(CursorProvider, "test_connection", lambda self: {"api_key_name": "ci", "models": [{"id": "composer-2.5"}]})
    r = admin.post(f"/api/ai/test-connection?project_id={pid}", json={"provider": "cursor"}).json()
    assert r["ok"] and r["tokens_consumed"] == 0 and CURSOR_KEY not in json.dumps(r)
    admin.delete(f"/api/ai/credentials/cursor?project_id={pid}")


# ---------------------------------------------------------------------------
# Module integration + jobs
# ---------------------------------------------------------------------------


def test_review_gap_case_accept_creates_draft_without_touching_approved(ai_env):
    pid = _project("Review")
    with SessionLocal() as db:
        s = Screen(project_id=pid, screen_code="Screen/Login", name="Screen/Login", figma_node_id="1:1", fingerprint="f")
        db.add(s)
        db.flush()
        db.add(TestCase(project_id=pid, case_id="TC-001", title="Valid login", test_type="positive", screen_id=s.id,
                        steps="1. Launch app", approval_status="approved"))
        db.commit()
    gap = {"summary": "Missing negative and UI cases", "findings": [],
           "gap_cases": [{"screen": "Screen/Login", "title": "Login with wrong password shows error", "case_type": "negative",
                          "steps": ["Launch app (clean state)", "Enter wrong password", "Tap Login"],
                          "expected": "Error shown; stays on Screen/Login", "evidence": "NAV-ERROR-STAY-001"}]}
    ai_env["cursor"].responses = [ok(json.dumps(gap))]
    client = _client()
    r = client.post(f"/api/ai/analyse?project_id={pid}", json={"action": "fix_coverage_gaps"}).json()
    assert r["resolved_by"] == "cursor_ai" and r["provider"] == "cursor" and r["model"] == "composer-2.5"
    sug = next(s for s in r["suggestions"] if s["kind"] == "gap_case")
    assert sug["status"] == "pending" and sug["label"].startswith("AI suggestion")
    d = client.post(f"/api/ai/module-suggestions/{sug['id']}/decide?project_id={pid}", json={"action": "accept"}).json()
    new_id = d["affected_records"][0]["case_id"]
    with SessionLocal() as db:
        new = db.scalar(select(TestCase).where(TestCase.project_id == pid, TestCase.case_id == new_id))
        old = db.scalar(select(TestCase).where(TestCase.project_id == pid, TestCase.case_id == "TC-001"))
        assert new.approval_status == "draft" and new_id.startswith("TC-AI-")
        assert old.approval_status == "approved" and old.steps == "1. Launch app"


def test_ai_buttons_disabled_message_when_not_configured():
    pid = _project("Off")
    client = _client()
    r = client.post(f"/api/ai/analyse?project_id={pid}", json={"action": "explain_issue", "title": "x", "details": "y"}).json()
    assert r["resolved_by"] == "manual_qa" and r["ai"]["status"] == "not_configured"
    assert r["availability"]["available"] is False and "Cursor API key" in r["availability"]["reason"]


def _questions(pid: int, n: int) -> list[int]:
    with SessionLocal() as db:
        ids = []
        for i in range(n):
            q = QAClarification(project_id=pid, question_key=f"manual:job:{uuid.uuid4().hex[:6]}", category="business_logic",
                                question=f"What happens on step {i}?", status="open")
            db.add(q)
            db.flush()
            ids.append(q.id)
        db.commit()
        return ids


def test_job_quota_pause_resume_and_cancel(ai_env):
    pid = _project("Job")
    ids = _questions(pid, 10)
    ai_env["cursor"] = FakeProvider("cursor", [AiQuotaExceeded("limit")] * 2, models=[])
    with SessionLocal() as db:
        config_store.update_config(db, {"cursor_model": "composer-2.5"}, "t")
        job = jobs.create_job(db, pid, "qa_suggestions", items=ids, actor="t")
        jid = job.id
    jobs.execute_job(jid)
    with SessionLocal() as db:
        j = db.get(AiJob, jid)
        assert j.status == "paused_quota" and j.done == 0 and len(json.loads(j.progress_json)["remaining"]) == 10
    batch = lambda chunk: ok(json.dumps({"suggestions": [{"id": q, "answer": "INSUFFICIENT_EVIDENCE"} for q in chunk]}))
    ai_env["cursor"].responses = [batch(ids[:8]), batch(ids[8:])]
    with SessionLocal() as db:
        jobs.resume_job(db, pid, jid)
    jobs.execute_job(jid)
    with SessionLocal() as db:
        j = db.get(AiJob, jid)
        assert j.status == "completed" and j.done == 10
        assert db.query(AiSuggestion).filter(AiSuggestion.project_id == pid).count() == 10
        assert db.get(QAClarification, ids[0]).status == "open"
        job2 = jobs.create_job(db, pid, "qa_suggestions", items=_questions(pid, 3), actor="t")
        job2.cancel_requested = True
        db.commit()
        j2 = job2.id
    jobs.execute_job(j2)
    with SessionLocal() as db:
        assert db.get(AiJob, j2).status == "cancelled"


def test_migration_rebuilds_legacy_ai_suggestions(tmp_path):
    from app.migrations import ensure_ai_schema

    path = tmp_path / "legacy.db"
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT);"
        "CREATE TABLE qa_clarifications (id INTEGER PRIMARY KEY);"
        "CREATE TABLE ai_suggestions (id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, clarification_id INTEGER NOT NULL,"
        " cache_key VARCHAR(64) NOT NULL, status VARCHAR(32) NOT NULL, tokens_in INTEGER, tokens_out INTEGER, created_at TIMESTAMP);"
        "INSERT INTO projects VALUES (1,'p'); INSERT INTO qa_clarifications VALUES (5);"
        "INSERT INTO ai_suggestions VALUES (1,1,5,'k','pending',3,4,NULL);"
    )
    con.commit()
    con.close()
    eng = create_engine(f"sqlite:///{path.as_posix()}")
    res = ensure_ai_schema(eng)
    eng.dispose()
    assert res["rebuilt"] == {"ai_suggestions_rows": 1} and set(res["created_tables"]) == {"ai_settings", "ai_requests", "ai_jobs"}
    con = sqlite3.connect(path)
    info = {r[1]: r for r in con.execute("PRAGMA table_info(ai_suggestions)")}
    assert info["clarification_id"][3] == 0 and "module" in info and "payload_json" in info
    assert con.execute("SELECT clarification_id, tokens_in FROM ai_suggestions").fetchone() == (5, 3)
    con.close()



# --- Robustness: timeout / cancellation (mocked runs, no live calls) -------------------------------

class _SlowRun:
    def __init__(self, seconds: float):
        self.seconds, self.cancelled = seconds, False

    def wait(self):
        import time as _t
        end = _t.monotonic() + self.seconds
        while _t.monotonic() < end and not self.cancelled:
            _t.sleep(0.02)
        return SimpleNamespace(status="cancelled" if self.cancelled else "finished")

    def cancel(self):
        self.cancelled = True


def test_wait_run_timeout_cancels_run():
    from app.services.ai.errors import AiTimeout
    from app.services.ai.providers import wait_run

    run = _SlowRun(5)
    with pytest.raises(AiTimeout):
        wait_run(run, timeout_s=0.2, poll_s=0.05)
    assert run.cancelled


def test_wait_run_user_cancellation_and_project_scoped_token():
    import threading
    from app.services.ai import cancellation
    from app.services.ai.errors import AiCancelled
    from app.services.ai.providers import wait_run

    run = _SlowRun(5)
    with cancellation.register("tok-1", 7):
        assert cancellation.cancel("tok-1", 8) is False
        threading.Timer(0.1, lambda: cancellation.cancel("tok-1", 7)).start()
        with pytest.raises(AiCancelled):
            wait_run(run, timeout_s=10, poll_s=0.05)
    assert run.cancelled and cancellation.cancel("tok-1", 7) is False
    fast = _SlowRun(0)
    assert wait_run(fast, timeout_s=5, poll_s=0.05).status == "finished"


def test_timeout_and_cancel_stop_the_fallback_chain(ai_env):
    from app.services.ai import cancellation
    from app.services.ai.errors import AiTimeout

    pid = _project()
    ai_env["cursor"].responses = [AiTimeout("slow")]
    ai_env["gemini"] = FakeProvider("gemini", [ProviderResult("gemini", "g", data=json.loads(EXPL))])
    out = _run(pid, payload={"details": "timeout-case"})
    assert out.status == "timeout" and len(ai_env["cursor"].calls) == 1 and ai_env["gemini"].calls == []
    with cancellation.register("tok-2", pid) as ev:
        ev.set()
        out2 = _run(pid, payload={"details": "cancel-case"})
    assert out2.status == "cancelled" and len(ai_env["cursor"].calls) == 1 and ai_env["gemini"].calls == []


def test_dfd_diff_canonicalizes_ai_box_text():
    from app.services.ai.modules import diff_dfd_edges

    ref = [{"source": "Login", "target": "Home", "action": "Log in"},
           {"source": "Login", "target": "Sign Up", "action": "Create account"},
           {"source": "Home", "target": "Login", "action": "Log out"}]
    ai = [{"source": "Login screen: Log in", "target": "Home screen: Greeting \u2022 3 tip cards", "label": "Log in (valid)"},
          {"source": "Login screen", "target": "Sign Up screen: Create account", "label": "Tap Sign up"},
          {"source": "Home", "target": "Settings", "label": "Gear"}]
    d = diff_dfd_edges(ref, ai)
    c = d["counts"]
    assert c["reference"] == 3 and c["ai"] == 3 and c["extra_in_ai"] == 1 and c["missing_in_ai"] == 1
    assert c["match"] + c["label_diff"] == 2



def test_review_rejects_foreign_screen_and_cancel_route_is_project_scoped():
    from app.services.ai.modules import review_test_cases

    pid = _project()
    with SessionLocal() as db:
        with pytest.raises(LookupError):
            review_test_cases(db, pid, screen_id=987654)
    c = _client()
    r = c.post(f"/api/ai/analyse/cancel?project_id={pid}", json={"client_token": "nope"})
    assert r.status_code == 200 and r.json() == {"cancelled": False}
