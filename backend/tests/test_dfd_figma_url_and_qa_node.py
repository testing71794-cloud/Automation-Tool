"""Regression tests for DFD Figma URL fetching, visual DFD geometry, and Gaps & Questions node."""
from __future__ import annotations

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import settings
from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import NavFlow, QAClarification, Screen
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _mock_figma_dfd_and_sibling(monkeypatch, *, file_key: str, dfd_node: dict, gaps_node: dict, fail_status: int | None = None) -> None:
    class _FakeResp:
        def __init__(self, status_code: int, payload: dict) -> None:
            self.status_code = status_code
            self._payload = payload
            self.headers = {"content-type": "application/json"}
            self.content = b"{}"

        def json(self):
            return self._payload

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:  # noqa: ANN002
            pass

        def get(self, *args, **kwargs):  # noqa: ANN002, ANN003
            return _FakeResp(200, {"id": "usr_1", "email": "qa@example.com", "handle": "qa"})

        def request(self, method, url, params=None, **kwargs):  # noqa: ANN001, ANN003
            if fail_status is not None:
                return _FakeResp(fail_status, {"status": fail_status, "err": "Mocked failure"})
            if "/nodes" in str(url):
                ids = str((params or {}).get("ids") or "")
                nodes_map = {}
                if "10:1" in ids:
                    nodes_map["10:1"] = {"document": dfd_node}
                if "10:90" in ids:
                    nodes_map["10:90"] = {"document": gaps_node}
                return _FakeResp(200, {"name": "[ON] Onboarding - User Flow", "version": "10", "nodes": nodes_map})
            # Shallow depth=3 response with DFD node (10:1) and adjacent Gaps & questions sibling (10:90)
            return _FakeResp(
                200,
                {
                    "name": "[ON] Onboarding - User Flow",
                    "version": "10",
                    "document": {
                        "id": "0:0",
                        "type": "DOCUMENT",
                        "children": [
                            {
                                "id": "10:0",
                                "name": "Onboarding DFD Page",
                                "type": "CANVAS",
                                "children": [
                                    {"id": "10:1", "name": "[ON] Onboarding – User Flow", "type": "FRAME"},
                                    {"id": "10:90", "name": "Gaps & questions", "type": "FRAME"},
                                    {"id": "99:99", "name": "Unrelated Archive", "type": "FRAME"},
                                ],
                            }
                        ],
                    },
                },
            )

    monkeypatch.setattr(httpx, "Client", _FakeClient)


def _sample_visual_dfd_frame(*, extra_edge: bool = False) -> dict:
    children: list[dict] = [
        # Legend (must not be treated as a screen)
        {
            "id": "10:5",
            "name": "Legend",
            "type": "FRAME",
            "absoluteBoundingBox": {"x": 0, "y": -200, "width": 500, "height": 80},
            "children": [
                {"id": "10:6", "name": "Legend Text", "type": "TEXT", "characters": "Solid = documented | Dashed = inferred"}
            ],
        },
        # Screen boxes
        {
            "id": "10:10",
            "name": "ON_06A_Splash",
            "type": "FRAME",
            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 180, "height": 60},
            "children": [{"id": "10:10a", "name": "t", "type": "TEXT", "characters": "ON_06A Splash Screen (Sense)"}],
        },
        {
            "id": "10:11",
            "name": "ON_06B_Step1",
            "type": "FRAME",
            "absoluteBoundingBox": {"x": 300, "y": 0, "width": 180, "height": 60},
            "children": [{"id": "10:11a", "name": "t", "type": "TEXT", "characters": "ON_06B Onboarding Step 1 (Sense)"}],
        },
        {
            "id": "10:20",
            "name": "ON_02A_SignUp_iOS",
            "type": "FRAME",
            "absoluteBoundingBox": {"x": 600, "y": 0, "width": 180, "height": 60},
            "children": [{"id": "10:20a", "name": "t", "type": "TEXT", "characters": "ON_02A Sign Up Options (iOS)"}],
        },
        {
            "id": "10:21",
            "name": "ON_02B_SignUp_Android",
            "type": "FRAME",
            "absoluteBoundingBox": {"x": 600, "y": 140, "width": 180, "height": 60},
            "children": [{"id": "10:21a", "name": "t", "type": "TEXT", "characters": "ON_02B Sign Up Options (Android)"}],
        },
        {
            "id": "10:30",
            "name": "ON_03C_LogIn_Email",
            "type": "FRAME",
            "absoluteBoundingBox": {"x": 900, "y": 0, "width": 180, "height": 60},
            "children": [{"id": "10:30a", "name": "t", "type": "TEXT", "characters": "ON_03C Log In with Email"}],
        },
        {
            "id": "10:40",
            "name": "CR_01A_Home",
            "type": "FRAME",
            "absoluteBoundingBox": {"x": 1200, "y": 0, "width": 180, "height": 60},
            "children": [{"id": "10:40a", "name": "t", "type": "TEXT", "characters": "CR_01A Home - Logged In"}],
        },
        # Solid arrow: ON_06A -> ON_06B
        {
            "id": "10:50",
            "name": "Arrow Auto-advance",
            "type": "VECTOR",
            "absoluteBoundingBox": {"x": 185, "y": 28, "width": 110, "height": 4},
            "vectorPaths": [{"data": "M 0 2 L 110 2"}],
        },
        {
            "id": "10:51",
            "name": "lbl",
            "type": "TEXT",
            "absoluteBoundingBox": {"x": 200, "y": 5, "width": 80, "height": 20},
            "characters": "Auto-advance",
        },
        # Solid arrow: ON_06B -> ON_02A (iOS)
        {
            "id": "10:52",
            "name": "Arrow Get Started iOS",
            "type": "VECTOR",
            "absoluteBoundingBox": {"x": 485, "y": 28, "width": 110, "height": 4},
            "vectorPaths": [{"data": "M 0 2 L 110 2"}],
        },
        {
            "id": "10:53",
            "name": "lbl",
            "type": "TEXT",
            "absoluteBoundingBox": {"x": 495, "y": 5, "width": 90, "height": 20},
            "characters": "Get Started! (iOS)",
        },
        # Dashed arrow (inferred): ON_03C -> CR_01A
        {
            "id": "10:54",
            "name": "Arrow Login Succeeds",
            "type": "VECTOR",
            "strokeDashes": [6, 6],
            "absoluteBoundingBox": {"x": 1085, "y": 28, "width": 110, "height": 4},
            "vectorPaths": [{"data": "M 0 2 L 110 2"}],
        },
        {
            "id": "10:55",
            "name": "lbl",
            "type": "TEXT",
            "absoluteBoundingBox": {"x": 1095, "y": 5, "width": 90, "height": 20},
            "characters": "Log In succeeds",
        },
    ]
    if extra_edge:
        children.extend(
            [
                {
                    "id": "10:56",
                    "name": "Arrow Get Started Android",
                    "type": "VECTOR",
                    "absoluteBoundingBox": {"x": 480, "y": 60, "width": 120, "height": 100},
                    "vectorPaths": [{"data": "M 0 0 L 120 100"}],
                },
                {
                    "id": "10:57",
                    "name": "lbl",
                    "type": "TEXT",
                    "absoluteBoundingBox": {"x": 500, "y": 95, "width": 100, "height": 20},
                    "characters": "Get Started! (Android)",
                },
            ]
        )
    return {
        "id": "10:1",
        "name": "[ON] Onboarding – User Flow",
        "type": "FRAME",
        "absoluteBoundingBox": {"x": 0, "y": -250, "width": 1500, "height": 600},
        "children": children,
    }


def _sample_gaps_and_questions_node() -> dict:
    return {
        "id": "10:90",
        "name": "Gaps & questions",
        "type": "FRAME",
        "absoluteBoundingBox": {"x": 1600, "y": 0, "width": 500, "height": 600},
        "children": [
            {
                "id": "10:91",
                "name": "Open Questions Block",
                "type": "TEXT",
                "characters": (
                    "Onboarding flow: Open questions\n"
                    "• Back from email Log In (ON_03C): The control says “Back to Log In Options,” "
                    "but the handoff note points to Sign Up Options (ON_02A / ON_02B). Confirm the destination on iOS and Android.\n"
                    "• Successful email Log In: Confirm that success leads to CR_01A_Home - Logged In. "
                    "The diagram shows this as an assumption.\n"
                    "• Social Sign Up and Log In: Confirm the Google, Facebook, and Apple authorization paths where available, "
                    "including what happens on success, cancellation, and failure.\n"
                    "• Password visible (ON_02F / ON_03F): Confirm that submitting with the password visible follows "
                    "the same success and error paths as submitting with it hidden.\n"
                    "• Password recovery: Confirm the ON_04A → ON_04B → ON_04C sequence and whether “No account found” "
                    "(ON_05H) appears after tapping Send Recovery Email. Invalid format (ON_05I) is already documented.\n"
                    "• Correcting errors: Confirm where users return after correcting invalid credentials or sign-up field "
                    "errors when the diagram shows an inferred transition. Retrying after a Sign Up or Log In error toast is already documented.\n"
                    "FRAME NAMING CLEANUP\n"
                    "• ON_04B: Replace “Entering Password” with “Entering Email” to match the field shown.\n"
                    "• ON_04D: Replace “Forgot Password Email Input” with “Recovery Email Sent” to distinguish it from ON_04C."
                ),
            }
        ],
    }


def test_dfd_visual_fetch_sibling_gaps_and_safe_failure(monkeypatch) -> None:
    monkeypatch.setattr(settings, "figma_access_token", "")
    _mock_figma_dfd_and_sibling(
        monkeypatch,
        file_key="AbCdEfGhIjKlMnOp",
        dfd_node=_sample_visual_dfd_frame(extra_edge=False),
        gaps_node=_sample_gaps_and_questions_node(),
    )

    with TestClient(create_app()) as client:
        login_test_client(client)
        pid = client.post(
            "/api/projects",
            json={"name": "Visual DFD Test App", "activate": True},
        ).json()["id"]

        client.put(
            "/api/figma/config",
            headers={"X-Project-Id": str(pid)},
            json={"figma_access_token": "figd_universal_dfd_test_token_12345"},
        )

        # Seed existing Figma screens (different internal figma_node_ids from the DFD file!)
        with SessionLocal() as db:
            db.add_all(
                [
                    Screen(project_id=pid, screen_code="ON_06A", name="ON_06A_Splash Screen (Sense)", figma_node_id="900:1"),
                    Screen(project_id=pid, screen_code="ON_06B", name="ON_06B_Onboarding Step 1 (Sense)", figma_node_id="900:2"),
                    Screen(project_id=pid, screen_code="ON_02A", name="ON_02A_Sign Up Options (iOS)", figma_node_id="900:3"),
                    Screen(project_id=pid, screen_code="ON_02B", name="ON_02B_Sign Up Options (Android)", figma_node_id="900:4"),
                    Screen(project_id=pid, screen_code="ON_03C", name="ON_03C_Log In with Email", figma_node_id="900:5"),
                    Screen(project_id=pid, screen_code="CR_01A", name="CR_01A_Home - Logged In", figma_node_id="900:6"),
                    Screen(project_id=pid, screen_code="ON_04B", name="ON_04B_Forgot Password - Entering Password", figma_node_id="900:7"),
                ]
            )
            db.commit()

        # Fetch DFD from Dev Mode node URL -> discovers 10:1 AND adjacent sibling 10:90 (Gaps & questions)
        r1 = client.post(
            "/api/dfd/fetch-url",
            headers={"X-Project-Id": str(pid)},
            json={
                "figma_url": "https://www.figma.com/design/AbCdEfGhIjKlMnOp/Demo?node-id=10-1&m=dev",
                "approve_as_source": False,
                "auto_run": True,
                "request_ai": False,
                "background": False,
            },
        )
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert d1["status"] if "status" in d1 else True
        assert set(d1["fetched_node_ids"]) == {"10:1", "10:90"}
        assert d1["edges_found"] == 3
        # 6 open questions + 2 frame naming corrections = 8 items
        assert d1["qa_clarification_node"]["extracted"] == 8
        assert d1["qa_clarification_node"]["naming_corrections"] == 2

        v1_id = d1["version"]["id"]
        detail = client.get(f"/api/dfd/versions/{v1_id}", headers={"X-Project-Id": str(pid)}).json()
        edges = detail["edges"]
        assert len(edges) == 3
        # Solid vs dashed distinction preserved (ON_03C -> CR_01A is dashed / alternative)
        dashed_edges = [e for e in edges if e.get("edge_type") == "alternative"]
        solid_edges = [e for e in edges if e.get("edge_type") != "alternative"]
        assert len(dashed_edges) == 1
        assert len(solid_edges) == 2

        # Screen mappings resolved across different Figma file node IDs via screen_code!
        mapped_names = [
            m["screen_name"]
            for m in detail["mappings"]
            if m.get("screen_id") is not None and m.get("status") in ("confirmed", "suggested")
        ]
        for code in ("ON_06A", "ON_06B", "ON_02A", "ON_03C", "CR_01A"):
            assert any(code in (n or "") for n in mapped_names), f"Missing mapping for {code}: {detail['mappings']}"

        with SessionLocal() as db:
            qas = db.scalars(select(QAClarification).where(QAClarification.project_id == pid)).all()
            naming = [q for q in qas if q.category == "naming_correction"]
            open_qs = [q for q in qas if q.question_key.startswith("dfd_qa_node:") and q.category != "naming_correction"]
            assert len(naming) == 2
            assert len(open_qs) == 6
            # None are auto-answered or auto-approved; ON_04B screen was NOT auto-renamed
            assert all(q.status == "open" and not q.answer for q in naming + open_qs)
            on04b = db.scalar(select(Screen).where(Screen.project_id == pid, Screen.screen_code == "ON_04B"))
            assert on04b is not None and "Entering Password" in on04b.name

        # Re-fetching same URL does not duplicate versions or QA clarifications
        r2 = client.post(
            "/api/dfd/fetch-url",
            headers={"X-Project-Id": str(pid)},
            json={"figma_url": "https://www.figma.com/design/AbCdEfGhIjKlMnOp/Demo?node-id=10-1", "auto_run": False},
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["unchanged"] is True
        assert r2.json()["qa_clarification_node"]["created"] == 0

        # Failed fetch (HTTP 403) preserves existing DFD version & QA clarifications
        _mock_figma_dfd_and_sibling(
            monkeypatch,
            file_key="AbCdEfGhIjKlMnOp",
            dfd_node=_sample_visual_dfd_frame(extra_edge=True),
            gaps_node=_sample_gaps_and_questions_node(),
            fail_status=403,
        )
        r_fail = client.post(
            "/api/dfd/fetch-url",
            headers={"X-Project-Id": str(pid)},
            json={"figma_url": "https://www.figma.com/design/AbCdEfGhIjKlMnOp/Demo?node-id=10-1", "auto_run": False},
        )
        assert r_fail.status_code == 400
        assert "403" in r_fail.text
        detail_after = client.get(f"/api/dfd/versions/{v1_id}", headers={"X-Project-Id": str(pid)}).json()
        assert len(detail_after["edges"]) == 3

        # Progress endpoint reflects failed state after failed fetch
        prog_fail = client.get("/api/dfd/fetch-url/progress", headers={"X-Project-Id": str(pid)}).json()
        assert prog_fail["status"] == "failed"


def test_dfd_fetch_progress_and_qa_auto_dismiss_rules(monkeypatch) -> None:
    monkeypatch.setattr(settings, "figma_access_token", "")
    _mock_figma_dfd_and_sibling(
        monkeypatch,
        file_key="AbCdEfGhIjKlMnOp",
        dfd_node=_sample_visual_dfd_frame(extra_edge=False),
        gaps_node=_sample_gaps_and_questions_node(),
    )

    with TestClient(create_app()) as client:
        login_test_client(client)
        pid = client.post(
            "/api/projects",
            json={"name": "QA Auto Dismiss Test App", "activate": True},
        ).json()["id"]

        with SessionLocal() as db:
            db.add_all(
                [
                    Screen(project_id=pid, screen_code="CR_01A", name="CR_01A_Home - Logged In", figma_node_id="800:1"),
                    QAClarification(
                        project_id=pid,
                        question_key="dfd:mapping:unresolved destination",
                        category="screen_mapping",
                        question="Which Figma screen does the DFD screen 'UNRESOLVED_DESTINATION' correspond to?",
                        status="open",
                    ),
                    QAClarification(
                        project_id=pid,
                        question_key="dfd:mapping:unresolved source",
                        category="screen_mapping",
                        question="Which Figma screen does the DFD screen 'UNRESOLVED_SOURCE' correspond to?",
                        status="open",
                    ),
                    QAClarification(
                        project_id=pid,
                        question_key="dfd:mapping:gaps questions",
                        category="screen_mapping",
                        question="Which Figma screen does the DFD screen 'Gaps & questions' correspond to?",
                        status="open",
                    ),
                    QAClarification(
                        project_id=pid,
                        question_key="dfd:mapping:social provider authorization not designed",
                        category="screen_mapping",
                        question="Which Figma screen does the DFD screen 'Social provider authorization Not designed' correspond to?",
                        status="open",
                    ),
                    QAClarification(
                        project_id=pid,
                        question_key="dfd:mapping:cr 01a home logged in",
                        category="screen_mapping",
                        question="Which Figma screen does the DFD screen 'CR_01A Home - Logged In' correspond to?",
                        status="open",
                    ),
                    QAClarification(
                        project_id=pid,
                        question_key="locator:missing:sys_kb_1",
                        category="locator",
                        question="Missing Automation ID for iOS system keyboard return_key",
                        status="open",
                    ),
                ]
            )
            db.commit()

        client.put(
            "/api/figma/config",
            headers={"X-Project-Id": str(pid)},
            json={"figma_access_token": "figd_universal_dfd_test_token_12345"},
        )
        res = client.post("/api/clarifications/auto-resolve", headers={"X-Project-Id": str(pid)})
        assert res.status_code == 200, res.text
        body = res.json()
        data = body.get("auto_resolution") if isinstance(body.get("auto_resolution"), dict) else body
        assert len(data["dismissed_clarification_ids"]) == 5
        assert len(data["resolved_clarification_ids"]) >= 1

        with SessionLocal() as db:
            rows = {
                r.question_key: r
                for r in db.scalars(select(QAClarification).where(QAClarification.project_id == pid)).all()
            }
            for k in (
                "dfd:mapping:unresolved destination",
                "dfd:mapping:unresolved source",
                "dfd:mapping:gaps questions",
                "dfd:mapping:social provider authorization not designed",
                "locator:missing:sys_kb_1",
            ):
                assert rows[k].status == "dismissed"
            assert rows["dfd:mapping:cr 01a home logged in"].status == "approved"
            assert "CR_01A" in (rows["dfd:mapping:cr 01a home logged in"].answer or "")

        # Verify completed progress after successful DFD fetch
        r_ok = client.post(
            "/api/dfd/fetch-url",
            headers={"X-Project-Id": str(pid)},
            json={"figma_url": "https://www.figma.com/design/AbCdEfGhIjKlMnOp/Demo?node-id=10-1", "auto_run": False},
        )
        assert r_ok.status_code == 200, r_ok.text
        prog_ok = client.get("/api/dfd/fetch-url/progress", headers={"X-Project-Id": str(pid)}).json()
        assert prog_ok["status"] == "completed"
        assert prog_ok["percent"] == 100
        assert prog_ok["eta_seconds"] == 0


def test_dfd_auto_resolve_handles_stale_deleted_screen_id(monkeypatch) -> None:
    from app.models import DfdScreenMapping, DfdVersion

    monkeypatch.setattr(settings, "figma_access_token", "")
    _mock_figma_dfd_and_sibling(
        monkeypatch,
        file_key="AbCdEfGhIjKlMnOp",
        dfd_node=_sample_visual_dfd_frame(extra_edge=False),
        gaps_node=_sample_gaps_and_questions_node(),
    )

    with TestClient(create_app()) as client:
        login_test_client(client)
        pid = client.post(
            "/api/projects",
            json={"name": "Stale Screen Mapping Test", "activate": True},
        ).json()["id"]
        client.put(
            "/api/figma/config",
            headers={"X-Project-Id": str(pid)},
            json={"figma_access_token": "figd_universal_dfd_test_token_12345"},
        )
        with SessionLocal() as db:
            db.add_all(
                [
                    Screen(project_id=pid, screen_code="ON_06A", name="ON_06A_Splash Screen (Sense)", figma_node_id="700:1"),
                    Screen(project_id=pid, screen_code="ON_06B", name="ON_06B_Onboarding Step 1 (Sense)", figma_node_id="700:2"),
                ]
            )
            db.commit()

        r = client.post(
            "/api/dfd/fetch-url",
            headers={"X-Project-Id": str(pid)},
            json={
                "figma_url": "https://www.figma.com/design/AbCdEfGhIjKlMnOp/Demo?node-id=10-1",
                "approve_as_source": True,
                "auto_run": True,
                "request_ai": False,
                "background": False,
            },
        )
        assert r.status_code == 200, r.text
        vid = r.json()["version"]["id"]

        # Soft-remove the mapped screen (like POST /api/projects/{id}/screens/remove)
        with SessionLocal() as db:
            from datetime import datetime, timezone

            m = db.scalar(
                select(DfdScreenMapping).where(
                    DfdScreenMapping.version_id == vid,
                    DfdScreenMapping.status == "confirmed",
                    DfdScreenMapping.screen_id.is_not(None),
                )
            )
            assert m is not None
            scr = db.get(Screen, m.screen_id)
            assert scr is not None
            scr.removed_at = datetime.now(timezone.utc)
            db.commit()

        # Re-running auto-resolve must not raise KeyError: 999999 and must complete cleanly & idempotently
        for _ in range(2):
            re_run = client.post(
                f"/api/dfd/versions/{vid}/auto-resolve",
                headers={"X-Project-Id": str(pid)},
                json={"approve": False, "request_ai": False, "background": False},
            )
            assert re_run.status_code == 200, re_run.text
            res_body = re_run.json()["result"]
            assert res_body["status"] == "completed"
            assert "regenerate" in res_body["stages"]
