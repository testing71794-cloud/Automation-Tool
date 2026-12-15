"""DFD integration, knowledge-base lifecycle and AI-assisted QA resolution (Gemini always mocked)."""

from __future__ import annotations

import base64
import json
import urllib.parse
import uuid
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.auth.passwords import hash_password
from app.config import settings
from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import (
    AiSuggestion,
    DfdNavigationEdge,
    DfdScreenMapping,
    DfdVersion,
    KnowledgeRecord,
    Locator,
    NavFlow,
    Project,
    ProjectMembership,
    QAClarification,
    Role,
    Screen,
)
from app.services import gemini_client
from app.services.dfd_extraction import classify_label, parse_drawio, parse_json_dfd, parse_svg
from app.services.dfd_storage import DfdValidationError, detect_file_type, sanitize_upload
from tests.conftest import login_test_client
from tests.test_helpers import ensure_test_admin

FIX = Path(__file__).parent / "fixtures"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64

# Demo-like Figma screens (same names/codes as the Moments file), no Demo data touched.
SCREENS = [
    ("Screen/Onboarding", "Screen/Onboarding", "2:2"),
    ("State/Onboarding", "State/Onboarding Page 2", "2:19"),
    ("State/Onboarding__2:36", "State/Onboarding Page 3", "2:36"),
    ("Screen/Login", "Screen/Login", "2:53"),
    ("State/Login", "State/Login Error", "2:70"),
    ("Screen/Signup", "Screen/Signup", "2:88"),
    ("Screen/Home", "Screen/Home", "2:137"),
    ("State/Home", "State/Home After Signup", "7:2"),
]


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()
    ensure_test_admin()


def _seed(name: str) -> dict[str, int]:
    with SessionLocal() as db:
        p = Project(name=f"{name}-{uuid.uuid4().hex[:5]}", slug=f"{name.lower()}-{uuid.uuid4().hex[:6]}")
        db.add(p)
        db.flush()
        ids: dict[str, int] = {"project": p.id}
        for code, sname, node in SCREENS:
            s = Screen(project_id=p.id, screen_code=code, name=sname, figma_node_id=node, fingerprint="fp1")
            db.add(s)
            db.flush()
            ids[sname] = s.id
        ob, login, signup, home = ids["Screen/Onboarding"], ids["Screen/Login"], ids["Screen/Signup"], ids["Screen/Home"]

        def flow(key: str, src: int | None, dst: int | None, payload: dict) -> int:
            f = NavFlow(project_id=p.id, flow_key=key, from_screen_id=src, to_screen_id=dst, steps_json=json.dumps(payload))
            db.add(f)
            db.flush()
            return f.id

        ids["flow_login_signup"] = flow("figma.nav.login-signup", login, signup, {
            "kind": "resolved_edge", "evidence": "figma_reaction",
            "trigger": {"type": "ON_CLICK", "locatorId": "tid:login_create_account_link"}})
        ids["flow_home_logout"] = flow("figma.nav.unresolved.logout", home, None, {
            "kind": "unresolved", "evidence": "tid_trigger",
            "trigger": {"type": "ON_CLICK", "locatorId": "tid:home_logout_btn"}})
        ids["flow_ob_skip"] = flow("figma.nav.unresolved.skip", ob, None, {
            "kind": "unresolved", "evidence": "tid_trigger",
            "trigger": {"type": "ON_CLICK", "locatorId": "tid:onboarding_skip_btn"}})
        for sid, key in ((ob, "tid:onboarding_skip_btn"), (home, "tid:home_logout_btn"), (login, "tid:login_create_account_link")):
            db.add(Locator(project_id=p.id, element_key=key, platform="android", strategy="accessibility_id",
                           value=key.split(":")[1], source="figma_extract", provenance_status="figma_authoritative",
                           verification_status="figma_extracted", screen_id=sid, figma_element_node_id="9:9"))
        db.commit()
        return ids


def _client() -> TestClient:
    client = TestClient(create_app())
    client.__enter__()
    login_test_client(client)
    return client


def _upload(client: TestClient, pid: int, name: str, data: bytes):
    return client.post(f"/api/dfd/upload?project_id={pid}", files={"file": (name, data)}, data={"auto_run": "false"})


def _member(email: str, role: str, pid: int) -> None:
    with SessionLocal() as db:
        r = db.scalar(select(Role).where(Role.slug == role))
        u = User(email=email, display_name=email, password_hash=hash_password("pw-123456"), is_active=True)
        db.add(u)
        db.flush()
        db.add(ProjectMembership(project_id=pid, user_id=u.id, role_id=r.id))
        db.commit()


from app.models import User  # noqa: E402


# ---------------------------------------------------------------------------
# Upload validation & sanitization
# ---------------------------------------------------------------------------


def test_type_signature_and_size_validation(monkeypatch):
    assert detect_file_type("a.png", PNG_BYTES) == ("png", "image/png")
    assert detect_file_type("a.JPEG", b"\xff\xd8\xff\xe0" + b"0" * 10)[0] == "jpg"
    assert detect_file_type("a.pdf", b"%PDF-1.7\n...")[0] == "pdf"
    assert detect_file_type("a.json", b'{"edges": []}')[0] == "json"
    assert detect_file_type("a.xml", (FIX / "moments_dfd.drawio").read_bytes())[0] == "drawio"
    for name, data in (("a.png", b"%PDF-1.4"), ("a.pdf", PNG_BYTES), ("a.exe", b"MZ"), ("a.xml", b"<root/>"), ("a.svg", b"hello")):
        with pytest.raises(DfdValidationError):
            detect_file_type(name, data)
    monkeypatch.setattr(settings, "dfd_max_upload_mb", 1)
    with pytest.raises(DfdValidationError, match="limit"):
        detect_file_type("big.png", PNG_BYTES + b"\x00" * (1024 * 1024))


def test_malicious_svg_is_sanitized():
    evil = (
        b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" onload="alert(1)">'
        b'<script>alert(1)</script><foreignObject><div>x</div></foreignObject>'
        b'<a xlink:href="javascript:alert(1)"><rect width="10" height="10" onclick="x()"/></a>'
        b'<image href="https://evil.example/x.png"/><use href="http://evil/#a"/>'
        b'<set attributeName="onmouseover" to="alert(1)"/>'
        b'<style>@import url(https://evil/x.css); rect{fill:url(http://evil/p)}</style>'
        b'<rect style="fill:url(https://evil/p)" width="5" height="5"/><text>Login</text></svg>'
    )
    clean, notes = sanitize_upload("svg", evil)
    low = clean.lower()
    for bad in (b"<script", b"onload", b"onclick", b"foreignobject", b"javascript:", b"evil", b"<set", b"@import"):
        assert bad not in low, bad
    assert b"Login" in clean and notes


@pytest.mark.parametrize("payload", [
    b'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///c:/windows/win.ini">]><svg xmlns="http://www.w3.org/2000/svg"><text>&xxe;</text></svg>',
    b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;">]><svg xmlns="http://www.w3.org/2000/svg">&lol2;</svg>',
])
def test_xxe_and_entity_expansion_rejected(payload):
    with pytest.raises(DfdValidationError, match="DOCTYPE"):
        sanitize_upload("svg", payload)
    drawio = payload.replace(b"<svg", b"<mxfile").replace(b"</svg>", b"</mxfile>")
    with pytest.raises(DfdValidationError):
        sanitize_upload("drawio", drawio)


def test_upload_api_versions_hash_and_isolation():
    a, b = _seed("UpA"), _seed("UpB")
    client = _client()
    data = (FIX / "moments_dfd.json").read_bytes()
    r1 = _upload(client, a["project"], "moments.json", data)
    assert r1.status_code == 200, r1.text
    v1 = r1.json()["version"]
    assert v1["version_no"] == 1 and len(v1["sha256"]) == 64
    assert _upload(client, a["project"], "moments.json", data).json()["unchanged"] is True
    r2 = _upload(client, a["project"], "moments_v2.json", data.replace(b"Log out", b"Sign out"))
    assert r2.json()["version"]["version_no"] == 2
    with SessionLocal() as db:
        stored = Path(db.get(DfdVersion, v1["id"]).storage_path)
    assert stored.is_file() and Path(settings.dfd_dir) in stored.parents
    assert _upload(client, a["project"], "x.png", b"not a png").status_code == 400
    # project isolation: version of A is invisible from B
    assert client.get(f"/api/dfd/versions/{v1['id']}?project_id={b['project']}").status_code == 404
    assert client.get(f"/api/dfd/versions/{v1['id']}/file?project_id={b['project']}").status_code == 404
    f = client.get(f"/api/dfd/versions/{v1['id']}/file?project_id={a['project']}")
    assert f.status_code == 200 and f.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in f.headers["content-security-policy"]
    state = client.get(f"/api/dfd?project_id={a['project']}").json()
    assert len(state["documents"][0]["versions"]) == 2


# ---------------------------------------------------------------------------
# Deterministic extraction
# ---------------------------------------------------------------------------


def test_json_fixture_extraction():
    res = parse_json_dfd(json.loads((FIX / "moments_dfd.json").read_text(encoding="utf-8")))
    assert res["method"] == "deterministic_json"
    assert res["starting_point"] == "Onboarding 1"
    assert res["pseudo_nodes"] == ["Clean state / Launch app"]
    assert len(res["edges"]) == 15
    by_label = {(e["source"], e["label"]): e for e in res["edges"]}
    sw = by_label[("Onboarding 1", "Swipe left / Next")]
    assert (sw["action"], sw["direction"], sw["edge_type"]) == ("swipe_or_tap", "left", "navigation")
    assert by_label[("Onboarding 2", "Swipe right")]["direction"] == "right"
    err = by_label[("Login screen", "Invalid input / credentials: show error; stay on Login")]
    assert (err["edge_type"], err["outcome"], err["target"]) == ("error", "negative", "Login screen")
    assert by_label[("Onboarding 1", "Skip (dashed)")]["edge_type"] == "alternative"
    assert by_label[("Login screen", "Valid credentials")]["edge_type"] == "conditional"
    assert res["counts_by_type"]["error"] == 2
    assert classify_label("After 3s auto")["edge_type"] == "auto_transition"


def test_drawio_plain_and_compressed():
    raw = (FIX / "moments_dfd.drawio").read_bytes()
    res = parse_drawio(raw)
    labels = {(e["source"], e["target"]): e for e in res["edges"]}
    assert len(res["edges"]) == 5
    assert labels[("Onboarding 1", "Onboarding 2")]["label"] == "Swipe left / Next"
    assert labels[("Onboarding 1", "Login screen")]["edge_type"] == "alternative"
    assert labels[("Login screen", "Login screen")]["outcome"] == "negative"
    assert res["starting_point"] == "Onboarding 1"
    assert any("dangling" in w or "without both endpoints" in w for w in res["warnings"])
    model = raw.split(b"<mxGraphModel>")[1].split(b"</mxGraphModel>")[0]
    xml = b"<mxGraphModel>" + model + b"</mxGraphModel>"
    comp = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = base64.b64encode(comp.compress(urllib.parse.quote(xml.decode()).encode()) + comp.flush()).decode()
    compressed = f'<mxfile><diagram id="x">{packed}</diagram></mxfile>'.encode()
    assert len(parse_drawio(compressed)["edges"]) == 5


def test_svg_geometry_extraction():
    res = parse_svg((FIX / "moments_dfd.svg").read_bytes())
    edges = {(e["source"], e["target"]): e for e in res["edges"]}
    assert set(edges) == {("Onboarding 1", "Login screen"), ("Login screen", "Home screen"), ("Home screen", "Login screen")}
    assert edges[("Onboarding 1", "Login screen")]["label"] == "Skip"
    assert edges[("Login screen", "Home screen")]["label"] == "Valid credentials"
    assert edges[("Home screen", "Login screen")]["label"] == "Log out"


# ---------------------------------------------------------------------------
# Mapping, comparison, approval, auto-resolution, NAV-PATH integration
# ---------------------------------------------------------------------------


def _extracted(client: TestClient, pid: int, name: str = "moments.json", data: bytes | None = None) -> int:
    r = _upload(client, pid, name, data or (FIX / "moments_dfd.json").read_bytes())
    vid = r.json()["version"]["id"]
    ex = client.post(f"/api/dfd/versions/{vid}/extract?project_id={pid}")
    assert ex.status_code == 200, ex.text
    return vid


def test_mapping_never_silent_and_compare_with_figma():
    ids = _seed("Map")
    pid = ids["project"]
    client = _client()
    vid = _extracted(client, pid)
    detail = client.get(f"/api/dfd/versions/{vid}?project_id={pid}").json()
    maps = {m["dfd_screen_name"]: m for m in detail["mappings"]}
    assert maps["Clean state / Launch app"]["status"] == "pseudo"
    assert maps["Onboarding 2"]["status"] == "suggested" and maps["Onboarding 2"]["screen_id"] == ids["State/Onboarding Page 2"]
    assert maps["Login screen"]["status"] == "suggested" and maps["Login screen"]["screen_id"] == ids["Screen/Login"]
    assert maps["Sign Up screen"]["status"] == "suggested"
    assert maps["Onboarding 1"]["status"] == "ambiguous" and maps["Onboarding 1"]["screen_id"] is None
    assert not any(m["status"] == "confirmed" for m in maps.values())
    cmp = client.post(f"/api/dfd/versions/{vid}/compare?project_id={pid}").json()
    assert cmp["counts"]["match"] >= 1 and cmp["counts"]["kb_rule_consistent"] == 2
    assert cmp["questions_created"] >= 1
    edges = {(e["source_name"], e["label"]): e for e in client.get(f"/api/dfd/versions/{vid}?project_id={pid}").json()["edges"]}
    assert edges[("Login screen", "Create an account")]["comparison"] == "match"
    logout = edges[("Home screen", "Log out")]
    assert logout["comparison"] == "dfd_only"
    assert logout["comparison_detail"]["fills_unresolved_flow_id"] == ids["flow_home_logout"]
    with SessionLocal() as db:
        q = db.scalar(select(QAClarification).where(QAClarification.project_id == pid, QAClarification.question_key == "dfd:mapping:onboarding 1"))
        assert q is not None and q.status == "open"
    # idempotent: comparing again creates no duplicate questions
    assert client.post(f"/api/dfd/versions/{vid}/compare?project_id={pid}").json()["questions_created"] == 0


def test_conflict_creates_qa_with_evidence_from_both():
    ids = _seed("Conf")
    pid = ids["project"]
    with SessionLocal() as db:
        db.add(NavFlow(project_id=pid, flow_key="figma.nav.signup-login", from_screen_id=ids["Screen/Signup"],
                       to_screen_id=ids["Screen/Login"], steps_json=json.dumps({"kind": "resolved_edge", "evidence": "figma_reaction",
                       "trigger": {"type": "ON_CLICK", "locatorId": "tid:signup_login_link"}})))
        db.commit()
    client = _client()
    data = json.dumps({"edges": [["Sign Up screen", "Home screen", "Log in link"]]}).encode()
    vid = _extracted(client, pid, "conflict.json", data)
    cmp = client.post(f"/api/dfd/versions/{vid}/compare?project_id={pid}").json()
    assert cmp["counts"].get("conflict") == 1
    with SessionLocal() as db:
        q = db.scalar(select(QAClarification).where(QAClarification.project_id == pid, QAClarification.question_key.like("dfd:conflict:%")))
        ev = json.loads(q.evidence_json)
        assert ev["figma"]["destination_screen_id"] == ids["Screen/Login"]
        assert ev["dfd"]["destination_screen_id"] == ids["Screen/Home"]
    client.post(f"/api/dfd/versions/{vid}/accept-suggested?project_id={pid}")
    appr = client.post(f"/api/dfd/versions/{vid}/approve?project_id={pid}", json={}).json()
    assert appr["summary"]["conflicts_pending"] == 1 and appr["summary"]["applied_new"] == 0


def test_approve_fills_gaps_and_auto_resolves_questions():
    from app.services.navigation_completeness import _edge_action, build_nav_path_context, resolve_launch_path

    ids = _seed("Appr")
    pid = ids["project"]
    client = _client()
    assert client.post(f"/api/clarifications/sync?project_id={pid}").status_code == 200
    with SessionLocal() as db:
        open_keys = {q.question_key for q in db.scalars(select(QAClarification).where(QAClarification.project_id == pid))}
    assert "nav-path:launch-screen" in open_keys
    vid = _extracted(client, pid)
    detail = client.get(f"/api/dfd/versions/{vid}?project_id={pid}").json()
    ob1 = next(m for m in detail["mappings"] if m["dfd_screen_name"] == "Onboarding 1")
    r = client.post(f"/api/dfd/mappings/{ob1['id']}/confirm?project_id={pid}", json={"screen_id": ids["Screen/Onboarding"]})
    assert r.status_code == 200 and r.json()["status"] == "confirmed"
    # without accepting suggestions, edges with suggested endpoints stay unapplied
    assert client.post(f"/api/dfd/versions/{vid}/approve?project_id={pid}", json={"accept_suggested": True}).status_code == 200
    with SessionLocal() as db:
        flows = list(db.scalars(select(NavFlow).where(NavFlow.project_id == pid)))
        dfd_flows = [f for f in flows if json.loads(f.steps_json or "{}").get("evidence") == "approved_dfd"]
        assert dfd_flows and all(json.loads(f.steps_json)["trigger"].get("locatorId") in (None, "tid:home_logout_btn", "tid:onboarding_skip_btn") for f in dfd_flows)
        logout = [f for f in dfd_flows if f.from_screen_id == ids["Screen/Home"] and f.to_screen_id == ids["Screen/Login"]]
        assert logout and json.loads(logout[0].steps_json)["trigger"]["locatorId"] == "tid:home_logout_btn"
        assert json.loads(logout[0].steps_json)["resolution_source"] == "Approved DFD"
        figma_edge = db.get(NavFlow, ids["flow_login_signup"])
        assert json.loads(figma_edge.steps_json)["evidence"] == "figma_reaction"
        assert json.loads(figma_edge.steps_json)["dfd_confirmed"] is True
        launch = db.scalar(select(QAClarification).where(QAClarification.project_id == pid, QAClarification.question_key == "nav-path:launch-screen"))
        assert launch.status == "approved"
        assert json.loads(launch.answer_meta_json)["resolution_source"] == "Approved DFD"
        assert json.loads(launch.answer_meta_json)["to_screen_id"] == ids["Screen/Onboarding"]
        kb = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == f"project:{pid}:qa:nav-path:launch-screen"))
        assert kb is not None and kb.kb_category == "qa_answers" and kb.scope == "project"
        ctx = build_nav_path_context(db, pid)
        assert ctx["entry"]["screen_id"] == ids["Screen/Onboarding"]
        path = resolve_launch_path(ctx, ids["Screen/Login"])
        # NAV-PATH prefers documented non-alternative edges; dashed Skip is retained but not shortest primary.
        assert path is not None and len(path) >= 1
        assert path[-1]["to_screen_id"] == ids["Screen/Login"]
        skip = [
            e
            for e in ctx["adj"].get(ids["Screen/Onboarding"], [])
            if e["to_screen_id"] == ids["Screen/Login"]
        ]
        assert skip, "Approved DFD Skip alternative Onboarding→Login must remain available"
        skip_action = _edge_action(ctx, skip[0])
        assert skip_action["kind"] == "tap" and skip_action["locator_key"] == "tid:onboarding_skip_btn" and skip_action["figma_locator_found"]
        swipe = [e for e in ctx["adj"].get(ids["Screen/Onboarding"], []) if e["to_screen_id"] == ids["State/Onboarding Page 2"]]
        assert swipe and _edge_action(ctx, swipe[0]) == {"kind": "swipe", "direction": "left"}
    again = client.post(f"/api/dfd/resolve-questions?project_id={pid}").json()
    assert again["by_source"].get("Approved DFD", 0) == 0 and again["ai_tokens_used"] == 0
    csv_resp = client.get(f"/api/dfd/versions/{vid}/export?project_id={pid}&format=csv")
    assert csv_resp.status_code == 200 and "Figma Comparison" in csv_resp.text
    js = client.get(f"/api/dfd/versions/{vid}/export?project_id={pid}&format=json").json()
    assert len(js["edges"]) == 15
    metrics = client.get(f"/api/dfd/metrics?project_id={pid}").json()
    assert metrics["source"] == "sqlite" and metrics["ai_tokens_used"] == 0
    assert metrics["metrics"]["dfd_navigation"]["value"] == 14
    assert metrics["metrics"]["questions_auto_resolved"]["value"] >= 1
    assert metrics["metrics"]["navigation_coverage"]["reachable"] >= 3


# ---------------------------------------------------------------------------
# Raster extraction (mocked Gemini) and hash cache
# ---------------------------------------------------------------------------


def test_raster_extraction_ai_unavailable_then_mocked_and_cached(monkeypatch):
    ids = _seed("Raster")
    pid = ids["project"]
    client = _client()
    vid = _upload(client, pid, "dfd.png", PNG_BYTES).json()["version"]["id"]
    plan = client.post(f"/api/dfd/versions/{vid}/analyse?project_id={pid}").json()
    assert plan["requires_ai"] is True
    assert plan["ai"]["available"] is False
    res = client.post(f"/api/dfd/versions/{vid}/extract?project_id={pid}").json()
    assert res["status"] == "ai_unavailable"
    calls: list[str] = []

    class _FakeCursor:
        name = "cursor"
        api_key = "test-key"

        def configured(self) -> bool:
            return True

        def list_models(self):
            return [{"id": "cursor-mock"}]

        def generate(self, prompt, *, model=None, images=None):
            from app.services.ai.providers import ProviderResult

            mime = images[0][1] if images else None
            calls.append(mime)
            return ProviderResult(
                provider="cursor",
                model="cursor-mock",
                data={
                    "starting_point": "Login screen",
                    "screens": ["Login screen", "Home screen"],
                    "edges": [{"from": "Login screen", "to": "Home screen", "label": "Valid credentials"}],
                    "notes": [],
                },
                tokens_in=120,
                tokens_out=30,
                tokens_total=150,
                usage_reported=True,
            )

    from app.services.ai import service as ai_service

    monkeypatch.setattr(ai_service, "provider_factory", lambda db: (_FakeCursor(), None, ["test-key"]))
    monkeypatch.setattr(
        "app.services.ai.config_store.module_availability",
        lambda db, module: {"module": module, "available": True, "reason": "test"},
    )
    res = client.post(f"/api/dfd/versions/{vid}/extract?project_id={pid}").json()
    assert res["status"] == "extracted" and res["method"] == "cursor_vision" and res["ai_tokens"] == {"in": 120, "out": 30}
    assert calls == ["image/png"]
    vid2 = client.post(f"/api/dfd/upload?project_id={pid}", files={"file": ("same.png", PNG_BYTES)}, data={"document_name": "Copy", "auto_run": "false"}).json()["version"]["id"]
    res2 = client.post(f"/api/dfd/versions/{vid2}/extract?project_id={pid}").json()
    assert res2["method"] == "cached_by_hash" and res2["ai_tokens"] == {"in": 0, "out": 0}
    assert len(calls) == 1
    usage = client.get(f"/api/ai/status?project_id={pid}").json()["usage"]
    assert usage["dfd_analysis_tokens_in"] == 120 and "key" not in json.dumps(usage).lower()


# ---------------------------------------------------------------------------
# AI suggestions (mocked Gemini), decisions, KB lifecycle
# ---------------------------------------------------------------------------


def _manual_question(pid: int, screen_id: int, key: str = "manual:test:1", text: str = "What happens after tapping Login with valid data?") -> int:
    with SessionLocal() as db:
        q = QAClarification(project_id=pid, question_key=key, category="business_logic", question=text,
                            screen_id=screen_id, status="open",
                            options_json=json.dumps([{"label": "Screen/Home", "value": "x"}]))
        db.add(q)
        db.commit()
        return q.id


def test_ai_suggestions_not_configured_then_mocked_batched_cached(monkeypatch):
    ids = _seed("Ai")
    pid = ids["project"]
    qid = _manual_question(pid, ids["Screen/Login"])
    qid2 = _manual_question(pid, ids["Screen/Signup"], key="manual:test:2", text="What does Sign Up show on duplicate email?")
    client = _client()
    r = client.post(f"/api/ai/suggestions/generate?project_id={pid}", json={"clarification_ids": [qid, qid2]}).json()
    assert r["status"] == "ai_not_configured" and r["created"] == 0
    calls: list[str] = []

    class _FakeCursor:
        name = "cursor"
        api_key = "test-key"

        def configured(self) -> bool:
            return True

        def list_models(self):
            return [{"id": "cursor-mock"}]

        def generate(self, prompt, *, model=None, images=None):
            from app.services.ai.providers import ProviderResult

            calls.append(prompt)
            return ProviderResult(
                provider="cursor",
                model="cursor-mock",
                data={
                    "suggestions": [
                        {"id": qid, "answer": "Screen/Home", "reasoning": "Valid login leads home", "model_confidence": 0.9},
                        {"id": qid2, "answer": "INSUFFICIENT_EVIDENCE", "reasoning": "No evidence"},
                    ]
                },
                tokens_in=101,
                tokens_out=21,
                tokens_total=122,
                usage_reported=True,
            )

    from app.services.ai import service as ai_service

    monkeypatch.setattr(ai_service, "provider_factory", lambda db: (_FakeCursor(), None, ["test-key"]))
    # module_availability must see a configured Cursor key for generation to proceed
    monkeypatch.setattr(
        "app.services.ai.config_store.module_availability",
        lambda db, module: {"module": module, "available": True, "reason": "test"},
    )
    r = client.post(f"/api/ai/suggestions/generate?project_id={pid}", json={"clarification_ids": [qid, qid2]}).json()
    assert r["created"] == 2 and r["batches"] == 1 and len(calls) == 1
    assert (r["tokens_in"], r["tokens_out"]) == (101, 21)
    again = client.post(f"/api/ai/suggestions/generate?project_id={pid}", json={"clarification_ids": [qid, qid2]}).json()
    assert again["created"] == 0 and again["cached_reused"] == 2 and len(calls) == 1
    items = client.get(f"/api/ai/suggestions?project_id={pid}&status=pending").json()["items"]
    s1 = next(i for i in items if i["clarification_id"] == qid)
    s2 = next(i for i in items if i["clarification_id"] == qid2)
    assert s1["label"].startswith("AI suggestion") and s1["suggested_screen_id"] == ids["Screen/Home"]
    assert 0 < s1["confidence"] <= 0.95 and s1["confidence_basis"]
    assert s2["confidence"] == 0.0
    assert sum(i["tokens_in"] for i in items) == 101
    with SessionLocal() as db:
        assert db.get(QAClarification, qid).status == "open"  # never auto-approved
    assert client.post(f"/api/ai/suggestions/{s2['id']}/decide?project_id={pid}", json={"action": "accept"}).status_code == 400
    assert client.post(f"/api/ai/suggestions/{s2['id']}/decide?project_id={pid}", json={"action": "reject"}).json()["status"] == "rejected"
    acc = client.post(f"/api/ai/suggestions/{s1['id']}/decide?project_id={pid}", json={"action": "edit", "answer": "Screen/Home (greeting)"})
    assert acc.status_code == 200 and acc.json()["status"] == "edited"
    with SessionLocal() as db:
        q = db.get(QAClarification, qid)
        meta = json.loads(q.answer_meta_json)
        assert q.status == "approved" and meta["resolution_source"] == "Manual QA Approval" and meta["ai_assisted"]
        kb = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == f"project:{pid}:qa:manual:test:1"))
        ev = json.loads(kb.evidence_json)
        assert ev["answer"] == "Screen/Home (greeting)" and ev["ai_suggestion_id"] == s1["id"]
        assert json.loads(kb.dependency_json)["screen_fingerprint"]


def test_save_knowledge_rbac_global_and_screen_specific_guard():
    ids = _seed("Kb")
    pid = ids["project"]
    qid = _manual_question(pid, ids["Screen/Login"], key="manual:kb:1", text="Is the password field masked?")
    client = _client()
    client.post(f"/api/clarifications/{qid}/answer?project_id={pid}", json={"answer": "Yes, always masked", "approve": True})
    r = client.post(f"/api/clarifications/{qid}/save-knowledge?project_id={pid}", json={"scope": "global", "kb_category": "validation_rules"})
    assert r.status_code == 200, r.text
    with SessionLocal() as db:
        rec = db.get(KnowledgeRecord, r.json()["knowledge_id"])
        assert rec.project_id is None and rec.kb_category == "validation_rules" and rec.scope == "global"
    _member("eng-kb@test.local", "qa_engineer", pid)
    _member("lead-kb@test.local", "qa_lead", pid)
    with TestClient(create_app()) as c2:
        login_test_client(c2, "eng-kb@test.local", "pw-123456")
        assert c2.post(f"/api/clarifications/{qid}/save-knowledge?project_id={pid}", json={"scope": "global"}).status_code == 403
    with TestClient(create_app()) as c3:
        login_test_client(c3, "lead-kb@test.local", "pw-123456")
        assert c3.post(f"/api/clarifications/{qid}/save-knowledge?project_id={pid}", json={"scope": "project"}).status_code == 200
    with SessionLocal() as db:
        q = db.get(QAClarification, qid)
        q.answer_meta_json = json.dumps({"to_screen_id": ids["Screen/Home"], "resolution_source": "Manual QA Approval"})
        db.commit()
    assert client.post(f"/api/clarifications/{qid}/save-knowledge?project_id={pid}", json={"scope": "global"}).status_code == 400
    cats = client.get(f"/api/knowledge/categories?project_id={pid}").json()
    assert {c["key"] for c in cats["categories"]} >= {"qa_answers", "navigation_rules", "validation_rules", "figma_locator_standards"}


def test_previous_qa_resolution_reused_and_project_isolated():
    from app.services.navigation_resolver import auto_resolve_clarifications

    a, b = _seed("PrevA"), _seed("PrevB")
    key, text = "behavior:custom:1", "Does the Home greeting include the user's first name?"
    qa = _manual_question(a["project"], a["Screen/Home"], key=key, text=text)
    qb = _manual_question(b["project"], b["Screen/Home"], key=key, text=text)
    client = _client()
    client.post(f"/api/clarifications/{qa}/answer?project_id={a['project']}", json={"answer": "Yes", "approve": True})
    with SessionLocal() as db:
        assert auto_resolve_clarifications(db, b["project"])["resolved"] == 0  # no leakage across projects
        assert db.get(QAClarification, qb).status == "open"
        db.delete(db.get(QAClarification, qa))
        db.commit()
    qa2 = _manual_question(a["project"], a["Screen/Home"], key=key, text=text)
    with SessionLocal() as db:
        res = auto_resolve_clarifications(db, a["project"])
        assert res["by_source"].get("Previous QA Resolution") == 1
        row = db.get(QAClarification, qa2)
        assert row.status == "approved" and row.answer == "Yes"
        assert auto_resolve_clarifications(db, a["project"])["resolved"] == 0  # idempotent


def test_stale_screen_answers_and_dfd_mappings_not_reused_after_screen_id_reuse():
    from app.services.dfd_navigation import _approved_kb_mappings
    from app.services.navigation_resolver import _answer_matches_screen

    ids = _seed("Reuse")
    pid, login = ids["project"], ids["Screen/Login"]
    with SessionLocal() as db:
        assert _answer_matches_screen(db, pid, "Screen/Login", login)
        assert not _answer_matches_screen(db, pid, "Screen/Onboarding", login)  # id now belongs to another screen
        db.add(KnowledgeRecord(project_id=pid, scope="project", source="dfd", category="navigation_dfd", title="old app DFD",
                               body=json.dumps({"figma_screen_mapping": {"Welcome": [login, "Screen/Onboarding"],
                                                                         "Log in": [login, "Screen/Login"]}}),
                               approval_status="approved", seed_key=f"project:{pid}:nav-dfd:old"))
        db.commit()
        screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == pid))}
        maps = _approved_kb_mappings(db, pid, screens)
    assert "welcome" not in maps and maps["login"][0] == login


def test_outdated_answers_flagged_only_for_changed_screen():
    ids = _seed("Reval")
    pid = ids["project"]
    q1 = _manual_question(pid, ids["Screen/Home"], key="manual:rv:1", text="Q1?")
    q2 = _manual_question(pid, ids["Screen/Login"], key="manual:rv:2", text="Q2?")
    client = _client()
    for q in (q1, q2):
        client.post(f"/api/clarifications/{q}/answer?project_id={pid}", json={"answer": "A", "approve": True})
    with SessionLocal() as db:
        db.get(Screen, ids["Screen/Home"]).fingerprint = "fp2-changed"
        db.commit()
    res = client.post(f"/api/knowledge/revalidation/check?project_id={pid}").json()
    assert res["flagged"] == 1
    items = {i["id"]: i for i in client.get(f"/api/clarifications?project_id={pid}").json()["items"]}
    assert items[q1]["revalidation_required"] is True and items[q2]["revalidation_required"] is False
    client.post(f"/api/clarifications/{q1}/answer?project_id={pid}", json={"answer": "A2", "approve": True})
    items = {i["id"]: i for i in client.get(f"/api/clarifications?project_id={pid}").json()["items"]}
    assert items[q1]["revalidation_required"] is False
    filt = client.get(f"/api/clarifications?project_id={pid}&resolution_source=Manual QA Approval").json()
    assert filt["total"] == 2


def test_dfd_rbac():
    ids = _seed("DfdRbac")
    pid = ids["project"]
    _member("viewer-dfd@test.local", "viewer", pid)
    _member("eng-dfd@test.local", "qa_engineer", pid)
    data = (FIX / "moments_dfd.json").read_bytes()
    with TestClient(create_app()) as c:
        login_test_client(c, "viewer-dfd@test.local", "pw-123456")
        assert c.get(f"/api/dfd?project_id={pid}").status_code == 200
        assert _upload(c, pid, "m.json", data).status_code == 403
    with TestClient(create_app()) as c:
        login_test_client(c, "eng-dfd@test.local", "pw-123456")
        vid = _upload(c, pid, "m.json", data).json()["version"]["id"]
        assert c.post(f"/api/dfd/versions/{vid}/extract?project_id={pid}").status_code == 200
        assert c.post(f"/api/dfd/versions/{vid}/approve?project_id={pid}", json={}).status_code == 403
        other = _seed("DfdRbacOther")["project"]
        assert c.get(f"/api/dfd?project_id={other}").status_code == 403


def test_clear_tool_removes_dfd_and_ai_rows_but_keeps_figma():
    ids = _seed("Clear")
    pid = ids["project"]
    client = _client()
    vid = _extracted(client, pid)
    qid = _manual_question(pid, ids["Screen/Login"], key="manual:clear:1")
    with SessionLocal() as db:
        db.add(AiSuggestion(project_id=pid, clarification_id=qid, cache_key="k-clear", status="pending", suggested_answer="x"))
        db.commit()
    assert client.post(f"/api/projects/{pid}/clear-module-data", json={"module": "dfd", "confirm": "CLEAR"}).status_code == 200
    res = client.post(f"/api/projects/{pid}/clear-module-data", json={"module": "all_non_figma", "confirm": "CLEAR"})
    assert res.status_code == 200, res.text
    with SessionLocal() as db:
        for model in (DfdVersion, DfdNavigationEdge, DfdScreenMapping, AiSuggestion, QAClarification):
            assert db.scalar(select(func.count()).select_from(model).where(model.project_id == pid)) == 0
        assert db.scalar(select(func.count()).select_from(Screen).where(Screen.project_id == pid)) == len(SCREENS)
        assert db.get(DfdVersion, vid) is None


# ---------------------------------------------------------------------------
# Cached Figma import: flat legacy export must go through the top-level screen filter
# ---------------------------------------------------------------------------


def test_cached_flat_export_import_uses_top_level_screens(tmp_path, monkeypatch):
    from app.services import figma_ingest

    flat = {
        "fileKey": "FLATKEY",
        "analysis": {"screens": [
            {"id": "1:1", "name": "Screen/Login", "components": [{"id": "1:2", "name": "Card", "type": "FRAME"}]},
            {"id": "1:2", "name": "Card", "components": [{"id": "1:3", "name": "tid:login_btn", "type": "INSTANCE"}]},
            {"id": "1:10", "name": "Screen/Home", "components": [{"id": "1:11", "name": "tid:home_title", "type": "TEXT"}]},
        ]},
    }
    src = tmp_path / "flat.json"
    src.write_text(json.dumps(flat), encoding="utf-8")
    monkeypatch.setattr(figma_ingest, "_archive_export", lambda slug, source, h: source)
    pid = _seed("Flat")["project"]
    with SessionLocal() as db:
        before = db.scalar(select(func.count()).select_from(Screen).where(Screen.project_id == pid))
        res = figma_ingest.ingest_figma_export(db, pid, project_slug="flat", path=src, seed_nav_flows=False)
        names = {s.name for s in db.scalars(select(Screen).where(Screen.project_id == pid, Screen.figma_node_id.in_(["1:1", "1:2", "1:10"])))}
    assert "Card" not in names and {"Screen/Login", "Screen/Home"} <= names
    assert res["screens_upserted"] == 2 and before == len(SCREENS)


def test_real_cached_moments_export_imports_14_screens(monkeypatch):
    from app.services import figma_ingest

    src = Path(__file__).resolve().parents[2] / "data" / "figma" / "hp-sprocket-sense" / "figma_api_WY9d71ql3NuBFCcrBKkWv1.c739a6861b2f.json"
    if not src.is_file():
        pytest.skip("cached Moments export not present")
    monkeypatch.setattr(figma_ingest, "_archive_export", lambda slug, source, h: source)
    with SessionLocal() as db:
        p = Project(name=f"Cached-{uuid.uuid4().hex[:5]}", slug=f"cached-{uuid.uuid4().hex[:6]}")
        db.add(p)
        db.commit()
        res = figma_ingest.ingest_figma_export(db, p.id, project_slug=p.slug, path=src, seed_nav_flows=False)
        assert res["screens_upserted"] == 14
        assert db.scalar(select(func.count()).select_from(Screen).where(Screen.project_id == p.id)) == 14


def test_json_figma_node_ids_disambiguate_duplicate_screen_names():
    ids = _seed("Node")
    pid = ids["project"]
    with SessionLocal() as db:
        dup = Screen(project_id=pid, screen_code="Screen/Login__9:53", name="Screen/Login", figma_node_id="9:53", fingerprint="fp1")
        db.add(dup)
        db.commit()
        dup_id = dup.id
    doc = {"start": "Screen/Onboarding", "screens": [{"name": "Screen/Login [node 9:53]", "figma_node_id": "9:53"}],
           "edges": [{"from": "Screen/Onboarding", "to": "Screen/Login [node 9:53]", "label": "Swipe left", "to_node_id": "9:53"},
                     {"from": "Screen/Onboarding", "to": "Screen/Login", "label": "Log in"}]}
    assert parse_json_dfd(doc)["figma_node_ids"] == {"Screen/Login [node 9:53]": "9:53"}
    client = _client()
    vid = _extracted(client, pid, "nodes.json", json.dumps(doc).encode())
    maps = {m["dfd_screen_name"]: m for m in client.get(f"/api/dfd/versions/{vid}?project_id={pid}").json()["mappings"]}
    node_map = maps["Screen/Login [node 9:53]"]
    assert node_map["status"] == "suggested" and node_map["screen_id"] == dup_id and node_map["match_rule"] == "exact_figma_node_id"
    assert maps["Screen/Login"]["status"] == "ambiguous" and maps["Screen/Login"]["screen_id"] is None
    from app.services.dfd_navigation import accept_suggested_mappings

    with SessionLocal() as db:
        accept_suggested_mappings(db, db.get(DfdVersion, vid), "qa-lead")
        m = db.scalar(select(DfdScreenMapping).where(DfdScreenMapping.version_id == vid, DfdScreenMapping.screen_id == dup_id))
        assert m.status == "confirmed" and m.match_rule == "exact_figma_node_id_accepted_by_qa"


def test_ai_evidence_is_trimmed_to_relevant_options_and_dfd_context():
    from app.services.qa_ai_suggestions import AI_MAX_OPTIONS, build_evidence

    ids = _seed("Trim")
    pid = ids["project"]
    with SessionLocal() as db:
        screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == pid))}
        many = [{"label": f"From 'X': swipe {i}", "value": f"x|{i}", "from_screen_id": 1} for i in range(80)]
        q = QAClarification(project_id=pid, question_key="nav-path:unreachable:1", category="navigation",
                            question="How is 'Screen/Home' reached?", status="open", options_json=json.dumps(many),
                            evidence_json=json.dumps({"reachable_screen_ids": list(range(50))}))
        m = QAClarification(project_id=pid, question_key="dfd:mapping:home tab", category="screen_mapping",
                            question="Which Figma screen does the DFD screen 'Home tab' correspond to?", status="open",
                            options_json=json.dumps([{"label": s.name, "value": str(s.id), "screen_id": s.id} for s in screens.values()]
                                                    + [{"label": "Not a Figma screen", "value": "not_a_screen"}]),
                            evidence_json=json.dumps({"dfd_screen_name": "Home tab", "candidates": []}))
        db.add_all([q, m])
        db.commit()
        ev = build_evidence(db, pid, q, screens)
        assert len(ev["options"]) <= AI_MAX_OPTIONS
        assert len(ev["figma"]["question_evidence"]["reachable_screen_ids"]) == AI_MAX_OPTIONS
        evm = build_evidence(db, pid, m, screens)
        labels = [o["label"] for o in evm["options"]]
        assert len(labels) <= AI_MAX_OPTIONS and "Not a Figma screen" in labels
        assert labels[0] in ("Screen/Home", "State/Home After Signup")
