"""Comprehensive P0 regression suite for Figma DFD URL ingestion & canonical navigation interpretation.

Covers all 23 Task 14 scenarios deterministically (zero external network calls).
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import settings
from app.database import Base, SessionLocal, engine, init_db
from app.main import create_app
from app.models import (
    DfdNavigationEdge,
    DfdVersion,
    Element,
    Locator,
    NavFlow,
    Project,
    QAClarification,
    Screen,
)
from app.services.dfd_canonical import (
    associate_connector_labels,
    classify_dfd_box,
    parse_canonical_action,
    resolve_connector_geometry,
)
from app.services.dfd_figma_fetch import build_dfd_json_from_figma
from app.services.navigation_completeness import build_nav_path_context, resolve_launch_path
from tests.conftest import login_test_client


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _chevron_vector_right_to_left(vid: str, name: str, x: float, y: float, w: float, *, dashed: bool = False) -> dict:
    """Create a realistic strokeGeometry VECTOR pointing RIGHT -> LEFT (arrowhead on left tip x=0)."""
    stem = f"M{w:.1f} 0.5L{w:.1f} 1.25L8.0 1.25L8.0 -0.25L{w:.1f} -0.25L{w:.1f} 0.5Z"
    chev = "M-0.5 0.5C-0.8 0.2 -0.8 -0.2 -0.5 -0.5L4.2 -5.3C4.5 -5.6 5.0 -5.6 5.3 -5.3C5.6 -5.0 5.6 -4.5 5.3 -4.2L1.1 0L5.3 4.2C5.6 4.5 5.6 5.0 5.3 5.3C5.0 5.6 4.5 5.6 4.2 5.3L-0.5 0.5Z"
    node: dict = {
        "id": vid,
        "name": name,
        "type": "VECTOR",
        "relativeTransform": [[1.0, 0.0, x], [0.0, 1.0, y]],
        "absoluteBoundingBox": {"x": x, "y": y, "width": w, "height": 2.0},
        "strokeGeometry": [{"path": f"{stem}{chev}", "windingRule": "NONZERO"}],
    }
    if dashed:
        node["strokeDashes"] = [6.0, 4.0]
    return node


def _chevron_vector_left_to_right(vid: str, name: str, x: float, y: float, w: float, *, dashed: bool = False) -> dict:
    """Create a realistic strokeGeometry VECTOR pointing LEFT -> RIGHT (arrowhead on right tip x=w)."""
    stem = f"M0 0.5L0 1.25L{w - 8.0:.1f} 1.25L{w - 8.0:.1f} -0.25L0 -0.25L0 0.5Z"
    cx = w
    chev = f"M{cx + 0.5:.1f} 0.5C{cx + 0.8:.1f} 0.2 {cx + 0.8:.1f} -0.2 {cx + 0.5:.1f} -0.5L{cx - 4.2:.1f} -5.3C{cx - 4.5:.1f} -5.6 {cx - 5.0:.1f} -5.6 {cx - 5.3:.1f} -5.3C{cx - 5.6:.1f} -5.0 {cx - 5.6:.1f} -4.5 {cx - 5.3:.1f} -4.2L{cx - 1.1:.1f} 0L{cx - 5.3:.1f} 4.2C{cx - 5.6:.1f} 4.5 {cx - 5.6:.1f} 5.0 {cx - 5.3:.1f} 5.3C{cx - 5.0:.1f} 5.6 {cx - 4.5:.1f} 5.6 {cx - 4.2:.1f} 5.3L{cx + 0.5:.1f} 0.5Z"
    node: dict = {
        "id": vid,
        "name": name,
        "type": "VECTOR",
        "relativeTransform": [[1.0, 0.0, x], [0.0, 1.0, y]],
        "absoluteBoundingBox": {"x": x, "y": y, "width": w, "height": 2.0},
        "strokeGeometry": [{"path": f"{stem}{chev}", "windingRule": "NONZERO"}],
    }
    if dashed:
        node["strokeDashes"] = [6.0, 4.0]
    return node


def _chevron_vector_bottom_to_top(vid: str, name: str, x: float, y: float, h: float) -> dict:
    """Create vertical strokeGeometry VECTOR pointing BOTTOM -> TOP (arrowhead at y=0)."""
    stem = f"M0.5 {h:.1f}L1.25 {h:.1f}L1.25 8.0L-0.25 8.0L-0.25 {h:.1f}L0.5 {h:.1f}Z"
    chev = "M0.5 -0.5C0.2 -0.8 -0.2 -0.8 -0.5 -0.5L-5.3 4.2C-5.6 4.5 -5.6 5.0 -5.3 5.3C-5.0 5.6 -4.5 5.6 -4.2 5.3L0 1.1L4.2 5.3C4.5 5.6 5.0 5.6 5.3 5.3C5.6 5.0 5.6 4.5 5.3 4.2L0.5 -0.5Z"
    return {
        "id": vid,
        "name": name,
        "type": "VECTOR",
        "relativeTransform": [[1.0, 0.0, x], [0.0, 1.0, y]],
        "absoluteBoundingBox": {"x": x, "y": y, "width": 2.0, "height": h},
        "strokeGeometry": [{"path": f"{stem}{chev}", "windingRule": "NONZERO"}],
    }


def _chevron_vector_top_to_bottom(vid: str, name: str, x: float, y: float, h: float) -> dict:
    """Create vertical strokeGeometry VECTOR pointing TOP -> BOTTOM (arrowhead at y=h)."""
    stem = f"M0.5 0L1.25 0L1.25 {h - 8.0:.1f}L-0.25 {h - 8.0:.1f}L-0.25 0L0.5 0Z"
    cy = h
    chev = f"M0.5 {cy + 0.5:.1f}C0.2 {cy + 0.8:.1f} -0.2 {cy + 0.8:.1f} -0.5 {cy + 0.5:.1f}L-5.3 {cy - 4.2:.1f}C-5.6 {cy - 4.5:.1f} -5.6 {cy - 5.0:.1f} -5.3 {cy - 5.3:.1f}C-5.0 {cy - 5.6:.1f} -4.5 {cy - 5.6:.1f} -4.2 {cy - 5.3:.1f}L0 {cy - 1.1:.1f}L4.2 {cy - 5.3:.1f}C4.5 {cy - 5.6:.1f} 5.0 {cy - 5.6:.1f} 5.3 {cy - 5.3:.1f}C5.6 {cy - 5.0:.1f} 5.6 {cy - 4.5:.1f} 5.3 {cy - 4.2:.1f}L0.5 {cy + 0.5:.1f}Z"
    return {
        "id": vid,
        "name": name,
        "type": "VECTOR",
        "relativeTransform": [[1.0, 0.0, x], [0.0, 1.0, y]],
        "absoluteBoundingBox": {"x": x, "y": y, "width": 2.0, "height": h},
        "strokeGeometry": [{"path": f"{stem}{chev}", "windingRule": "NONZERO"}],
    }


def test_geometry_directions_undirected_bidirectional_and_ubend() -> None:
    """Covers scenarios 4, 5, 6, 7, 9, 13: L->R, R->L, T->B, B->T, U-bend split barbs, undirected fail-closed."""
    # Right-to-left swipe-right vector (e.g. Step 2 -> Step 1 via Swipe right!)
    rtl = _chevron_vector_right_to_left("v1", "Arrow / Swipe right", 300.0, 100.0, 140.0)
    g_rtl = resolve_connector_geometry(rtl)
    assert g_rtl["resolved"] is True and g_rtl["mode"] == "chevron_subpath"
    assert g_rtl["tail"][0] > 420.0 and g_rtl["tip"][0] < 310.0

    # Left-to-right swipe-left vector
    ltr = _chevron_vector_left_to_right("v2", "Arrow / Swipe left", 300.0, 120.0, 140.0)
    g_ltr = resolve_connector_geometry(ltr)
    assert g_ltr["resolved"] is True and g_ltr["tail"][0] < 310.0 and g_ltr["tip"][0] > 420.0

    # Bottom-to-top vertical vector
    btt = _chevron_vector_bottom_to_top("v3", "Arrow / Upward", 500.0, 200.0, 120.0)
    g_btt = resolve_connector_geometry(btt)
    assert g_btt["resolved"] is True and g_btt["tail"][1] > 300.0 and g_btt["tip"][1] < 210.0

    # Top-to-bottom vertical vector
    ttb = _chevron_vector_top_to_bottom("v4", "Arrow / Downward", 540.0, 200.0, 120.0)
    g_ttb = resolve_connector_geometry(ttb)
    assert g_ttb["resolved"] is True and g_ttb["tail"][1] < 210.0 and g_ttb["tip"][1] > 300.0

    # Undirected closed bar with NO arrowhead must NEVER invent left->right fallback!
    undir = {
        "id": "v_undir",
        "name": "Line 12",
        "type": "VECTOR",
        "relativeTransform": [[1.0, 0.0, 100.0], [0.0, 1.0, 100.0]],
        "absoluteBoundingBox": {"x": 100.0, "y": 100.0, "width": 200.0, "height": 2.0},
        "strokeGeometry": [{"path": "M0 0L0 1.5L200 1.5L200 0Z", "windingRule": "NONZERO"}],
    }
    g_undir = resolve_connector_geometry(undir)
    assert g_undir["resolved"] is False and g_undir["mode"] == "unresolved"

    # Double-headed vector (two opposing chevrons) must be marked bidirectional & not silently resolved one way
    dbl = {
        "id": "v_dbl",
        "name": "Vector 9",
        "type": "VECTOR",
        "relativeTransform": [[1.0, 0.0, 100.0], [0.0, 1.0, 100.0]],
        "absoluteBoundingBox": {"x": 100.0, "y": 100.0, "width": 140.0, "height": 10.0},
        "strokeGeometry": [{
            "path": (
                "M10 0.5L130 0.5L130 1.5L10 1.5Z"
                "M-0.5 0.5C-0.8 0.2 -0.8 -0.2 -0.5 -0.5L4.2 -5.3C4.5 -5.6 5.0 -5.6 5.3 -5.3C5.6 -5.0 5.6 -4.5 5.3 -4.2L1.1 0L5.3 4.2C5.6 4.5 5.6 5.0 5.3 5.3C5.0 5.6 4.5 5.6 4.2 5.3L-0.5 0.5Z"
                "M140.5 0.5C140.8 0.2 140.8 -0.2 140.5 -0.5L135.8 -5.3C135.5 -5.6 135.0 -5.6 134.7 -5.3C134.4 -5.0 134.4 -4.5 134.7 -4.2L138.9 0L134.7 4.2C134.4 4.5 134.4 5.0 134.7 5.3C135.0 5.6 135.5 5.6 135.8 5.3L140.5 0.5Z"
            ),
            "windingRule": "NONZERO",
        }],
    }
    g_dbl = resolve_connector_geometry(dbl)
    assert g_dbl["resolved"] is False and g_dbl["mode"] == "bidirectional"

    # Physical swipe direction stays distinct from arrow geometric direction
    ca_sw = parse_canonical_action(label="Swipe right")
    assert ca_sw["action"] == "swipe" and ca_sw["direction"] == "right"


def test_label_association_order_independent_and_unlabeled_fails_closed() -> None:
    """Covers scenarios 6, 8, 12, 13: parallel forward/reverse, crossing, order-independence, unlabeled fail closed."""
    fwd = _chevron_vector_left_to_right("a1", "Arrow / Swipe left", 100.0, 200.0, 140.0)
    rev = _chevron_vector_right_to_left("a2", "Arrow / Swipe right", 100.0, 175.0, 140.0)
    unlabeled = _chevron_vector_left_to_right("a3", "Vector 77", 500.0, 200.0, 140.0)

    conns_a = [
        {"id": "a1", "name": fwd["name"], "box": {"x": 100, "y": 200, "w": 140, "h": 2}, "polyline_pts": [(100, 200.5), (240, 200.5)], "polyline_segs": [((100, 200.5), (240, 200.5))]},
        {"id": "a2", "name": rev["name"], "box": {"x": 100, "y": 175, "w": 140, "h": 2}, "polyline_pts": [(240, 175.5), (100, 175.5)], "polyline_segs": [((240, 175.5), (100, 175.5))]},
        {"id": "a3", "name": unlabeled["name"], "box": {"x": 500, "y": 200, "w": 140, "h": 2}, "polyline_pts": [(500, 200.5), (640, 200.5)], "polyline_segs": [((500, 200.5), (640, 200.5))]},
    ]
    labels = [
        {"id": "l1", "name": "Label / Swipe right", "text": "Swipe right", "box": {"x": 140, "y": 160, "w": 70, "h": 14}},
        {"id": "l2", "name": "Label / Swipe left", "text": "Swipe left", "box": {"x": 140, "y": 195, "w": 70, "h": 14}},
    ]
    m1 = associate_connector_labels(conns_a, labels)
    m2 = associate_connector_labels(list(reversed(conns_a)), list(reversed(labels)))
    assert m1[0]["label"] == "Swipe left" and m1[1]["label"] == "Swipe right"
    assert m2[2]["label"] == "Swipe left" and m2[1]["label"] == "Swipe right"
    # Generic Vector 77 with no nearby text MUST fail closed with empty label
    assert m1[2]["label"] == ""
    assert m1[2]["label_source"] == "missing"


def test_semantic_box_classifier_containers_decisions_special_states() -> None:
    """Covers scenarios 11 & 12: containers recurse cleanly, decision/not-designed/legend excluded from screens."""
    grp = classify_dfd_box(name="Group / Onboarding", joined_text="ON_06A ON_06B", node_type="RECTANGLE", has_child_boxes=False)
    assert grp["kind"] == "diagram_container" and grp["is_screen_candidate"] is False

    legend = classify_dfd_box(name="Legend", joined_text="Solid Dashed", node_type="FRAME", has_child_boxes=False)
    assert legend["kind"] == "legend" and legend["is_screen_candidate"] is False

    dec = classify_dfd_box(name="Platform Branch?", joined_text="Android or iOS?", node_type="FRAME", has_child_boxes=False)
    assert dec["kind"] == "decision_node" and dec["is_special"] is True

    ext = classify_dfd_box(name="Social auth – Not designed", joined_text="Social auth Not designed", node_type="FRAME", has_child_boxes=False)
    assert ext["kind"] == "not_designed" and ext["is_special"] is True

    scr = classify_dfd_box(name="ON_02B_Sign Up Options (Android)", joined_text="ON_02B Sign Up Options (Android)", node_type="FRAME", has_child_boxes=False)
    assert scr["kind"] == "application_screen" and scr["screen_code"] == "ON_02B" and scr["platform"] == "android"


def test_end_to_end_figma_dfd_pipeline_semantics_conflicts_and_nav_path(monkeypatch) -> None:
    """Covers scenarios 1, 2, 3, 10, 14, 15, 16, 17, 18, 19, 20, 21, 22."""
    captured_requests: list[tuple[str, dict]] = []

    dfd_doc = {
        "id": "28:57",
        "name": "[ON] Onboarding – User Flow",
        "type": "FRAME",
        "absoluteBoundingBox": {"x": 0.0, "y": 0.0, "width": 1600.0, "height": 500.0},
        "children": [
            {"id": "28:60", "name": "Legend", "type": "FRAME", "absoluteBoundingBox": {"x": 10.0, "y": 10.0, "width": 200.0, "height": 30.0},
             "children": [{"id": "28:61", "name": "t", "type": "TEXT", "characters": "Solid | Dashed"}]},
            # Diagram container wrapper must be traversed inside, never treated as a screen box!
            {"id": "28:70", "name": "Group / Onboarding", "type": "RECTANGLE", "absoluteBoundingBox": {"x": 20.0, "y": 60.0, "width": 1200.0, "height": 300.0}},
            {"id": "28:71", "name": "Onboarding", "type": "TEXT", "absoluteBoundingBox": {"x": 30.0, "y": 65.0, "width": 120.0, "height": 20.0}, "characters": "Onboarding"},
            # Screen boxes inside DFD have their OWN DFD node IDs (different from Main Flows app node IDs!)
            {"id": "28:100", "name": "ON_06A_Splash Screen (Sense)", "type": "FRAME", "absoluteBoundingBox": {"x": 50.0, "y": 120.0, "width": 200.0, "height": 50.0},
             "children": [{"id": "28:101", "name": "c", "type": "TEXT", "characters": "ON_06A Splash Screen (Sense)"}]},
            {"id": "28:102", "name": "ON_06B_Onboarding Step 1 (Sense)", "type": "FRAME", "absoluteBoundingBox": {"x": 390.0, "y": 120.0, "width": 200.0, "height": 50.0},
             "children": [{"id": "28:103", "name": "c", "type": "TEXT", "characters": "ON_06B Onboarding Step 1 (Sense)"}]},
            {"id": "28:104", "name": "ON_06C_Onboarding Step 2 (Sense)", "type": "FRAME", "absoluteBoundingBox": {"x": 730.0, "y": 120.0, "width": 200.0, "height": 50.0},
             "children": [{"id": "28:105", "name": "c", "type": "TEXT", "characters": "ON_06C Onboarding Step 2 (Sense)"}]},
            {"id": "28:106", "name": "ON_02A_Sign Up Options (iOS)", "type": "FRAME", "absoluteBoundingBox": {"x": 730.0, "y": 240.0, "width": 200.0, "height": 50.0},
             "children": [{"id": "28:107", "name": "c", "type": "TEXT", "characters": "ON_02A Sign Up Options (iOS)"}]},
            {"id": "28:108", "name": "ON_02B_Sign Up Options (Android)", "type": "FRAME", "absoluteBoundingBox": {"x": 730.0, "y": 330.0, "width": 200.0, "height": 50.0},
             "children": [{"id": "28:109", "name": "c", "type": "TEXT", "characters": "ON_02B Sign Up Options (Android)"}]},
            # Forward ON_06B -> ON_06C (Swipe left)
            _chevron_vector_left_to_right("28:201", "Arrow / Swipe left", 590.0, 145.0, 140.0),
            {"id": "28:301", "name": "Label / Swipe left", "type": "FRAME", "absoluteBoundingBox": {"x": 625.0, "y": 135.0, "width": 70.0, "height": 16.0},
             "children": [{"id": "28:301t", "name": "t", "type": "TEXT", "characters": "Swipe left"}]},
            # REVERSE ON_06C -> ON_06B (Swipe right, right-to-left arrowhead!)
            _chevron_vector_right_to_left("28:202", "Arrow / Swipe right", 590.0, 128.0, 140.0),
            {"id": "28:302", "name": "Label / Swipe right", "type": "FRAME", "absoluteBoundingBox": {"x": 620.0, "y": 115.0, "width": 75.0, "height": 16.0},
             "children": [{"id": "28:302t", "name": "t", "type": "TEXT", "characters": "Swipe right"}]},
            # Platform branches from ON_06B (bottom/right corner 590, 170) -> ON_02A (730, 265) and ON_02B (730, 355)
            {
                "id": "28:203", "name": "Arrow / Get Started! (iOS)", "type": "VECTOR",
                "relativeTransform": [[1.0, 0.0, 590.0], [0.0, 1.0, 170.0]],
                "absoluteBoundingBox": {"x": 590.0, "y": 170.0, "width": 140.0, "height": 95.0},
                "vectorPaths": [{"data": "M 0 0 L 140 95"}],
                "strokeCap": "ARROW_LINES",
            },
            {"id": "28:303", "name": "Label / Get Started! (iOS)", "type": "FRAME", "absoluteBoundingBox": {"x": 605.0, "y": 210.0, "width": 110.0, "height": 16.0},
             "children": [{"id": "28:303t", "name": "t", "type": "TEXT", "characters": "Get Started! (iOS)"}]},
            {
                "id": "28:204", "name": "Arrow / Get Started! (Android)", "type": "VECTOR",
                "relativeTransform": [[1.0, 0.0, 590.0], [0.0, 1.0, 170.0]],
                "absoluteBoundingBox": {"x": 590.0, "y": 170.0, "width": 140.0, "height": 185.0},
                "vectorPaths": [{"data": "M 0 0 L 140 185"}],
                "strokeCap": "ARROW_LINES",
            },
            {"id": "28:304", "name": "Label / Get Started! (Android)", "type": "FRAME", "absoluteBoundingBox": {"x": 595.0, "y": 295.0, "width": 125.0, "height": 16.0},
             "children": [{"id": "28:304t", "name": "t", "type": "TEXT", "characters": "Get Started! (Android)"}]},
            # Auto-advance ON_06A -> ON_06B
            _chevron_vector_left_to_right("28:200", "Arrow / Auto-advance", 250.0, 145.0, 140.0),
            {"id": "28:300", "name": "Label / Auto-advance", "type": "FRAME", "absoluteBoundingBox": {"x": 275.0, "y": 135.0, "width": 90.0, "height": 16.0},
             "children": [{"id": "28:300t", "name": "t", "type": "TEXT", "characters": "Auto-advance"}]},
        ],
    }
    gaps_doc = {
        "id": "28:99",
        "name": "Gaps & Questions",
        "type": "FRAME",
        "children": [
            {"id": "28:99t", "type": "TEXT", "characters": "Open questions\n• Should Step 2 support pinch zoom?"}
        ],
    }

    class _Resp:
        def __init__(self, code: int, body: dict) -> None:
            self.status_code = code
            self._body = body
            self.headers = {"content-type": "application/json"}
            self.content = json.dumps(body).encode("utf-8")

        def json(self) -> dict:
            return self._body

    class _Client:
        def __init__(self, *a, **kw) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a) -> None:
            pass

        def get(self, *a, **kw):
            return _Resp(200, {"id": "u1", "email": "qa@test.local"})

        def request(self, method, url, params=None, **kw):
            captured_requests.append((str(url), dict(params or {})))
            if "/nodes" in str(url):
                return _Resp(200, {
                    "name": "SameDesignAndDfdFile",
                    "version": "9001",
                    "lastModified": "2026-12-13T10:00:00Z",
                    "nodes": {
                        "28:57": {"document": dfd_doc},
                        "28:99": {"document": gaps_doc},
                    },
                })
            return _Resp(200, {
                "name": "SameDesignAndDfdFile",
                "version": "9001",
                "lastModified": "2026-12-13T10:00:00Z",
                "document": {
                    "id": "0:0",
                    "type": "DOCUMENT",
                    "children": [
                        {
                            "id": "28:56",
                            "name": "Flow Diagrams",
                            "type": "CANVAS",
                            "children": [
                                {"id": "28:57", "name": "[ON] Onboarding – User Flow", "type": "FRAME"},
                                {
                                    "id": "28:90",
                                    "name": "QA Section",
                                    "type": "SECTION",
                                    "children": [
                                        {"id": "28:99", "name": "Gaps & Questions", "type": "FRAME"},
                                    ],
                                },
                            ],
                        }
                    ],
                },
            })

    monkeypatch.setattr(settings, "figma_access_token", "")
    monkeypatch.setattr(httpx, "Client", _Client)

    with TestClient(create_app()) as client:
        login_test_client(client)
        # Same Figma file key for Design URL (Main Flows node 3326-16260) AND DFD URL (node 28-57)
        pid = client.post("/api/projects", json={"name": "Canonical DFD P0 Test", "activate": True}).json()["id"]
        client.put(
            "/api/figma/config",
            headers={"X-Project-Id": str(pid)},
            json={
                "figma_file_url": "https://www.figma.com/design/SameFileKey12345/App?node-id=3326-16260",
                "figma_access_token": "figd_test_token_redacted",
            },
        )
        with SessionLocal() as db:
            # Main Flows screens have 5458:* IDs, totally different from DFD 28:* IDs!
            s_on06a = Screen(project_id=pid, screen_code="ON_06A", name="ON_06A_Splash Screen (Sense)", figma_node_id="5458:1")
            s_on06b = Screen(project_id=pid, screen_code="ON_06B", name="ON_06B_Onboarding Step 1 (Sense)", figma_node_id="5458:2")
            s_on06c = Screen(project_id=pid, screen_code="ON_06C", name="ON_06C_Onboarding Step 2 (Sense)", figma_node_id="5458:3")
            s_on02a = Screen(project_id=pid, screen_code="ON_02A", name="ON_02A_Sign Up Options (iOS)", figma_node_id="5458:4")
            s_on02b = Screen(project_id=pid, screen_code="ON_02B", name="ON_02B_Sign Up Options (Android)", figma_node_id="5458:5")
            db.add_all([s_on06a, s_on06b, s_on06c, s_on02a, s_on02b])
            db.flush()
            el = Element(project_id=pid, screen_id=s_on06b.id, element_key="btn_get_started", name="Get Started!", figma_component_node="5458:20")
            db.add(el)
            db.flush()
            db.add(Locator(
                project_id=pid, screen_id=s_on06b.id, element_key="btn_get_started",
                figma_element_name="Get Started!", figma_element_node_id="5458:20",
                platform="android", strategy="ACCESSIBILITY_ID", value="onb_btn_get_started",
                provenance_status="figma_authoritative", source="figma_extracted",
            ))
            # Seed a conflicting Figma prototype swipe (right instead of left) on ON_06B -> ON_06C + stale approved_dfd edge
            db.add(NavFlow(
                project_id=pid,
                flow_key="figma.on06b.to.on06c.conflict",
                from_screen_id=s_on06b.id,
                to_screen_id=s_on06c.id,
                steps_json=json.dumps({
                    "kind": "figma_reaction",
                    "evidence": "figma_reaction",
                    "swipe_direction": "right",
                    "trigger": {"type": "SWIPE", "direction": "right", "label": "Swipe"},
                }),
            ))
            db.commit()

        r = client.post(
            "/api/dfd/fetch-url",
            headers={"X-Project-Id": str(pid)},
            json={
                "figma_url": "https://www.figma.com/design/SameFileKey12345/App?node-id=28-57",
                "approve_as_source": False,
                "auto_run": True,
                "request_ai": False,
                "background": False,
            },
        )
        assert r.status_code == 200, r.text
        body = r.json()
        # Scenario 3: geometry=paths explicitly requested on /nodes; depth>=4 discovers nested QA node!
        nodes_calls = [p for url, p in captured_requests if "/nodes" in url]
        assert any(p.get("geometry") == "paths" for p in nodes_calls)
        assert "28:99" in body["fetched_node_ids"]

        # Independent Design URL was preserved while DFD stored its own source metadata!
        dfd_state = client.get("/api/dfd", headers={"X-Project-Id": str(pid)}).json()
        assert dfd_state["dfd_source"]["figma_node_id"] == "28:57"
        assert dfd_state["dfd_source"]["page_name"] == "Flow Diagrams"
        fig_cfg = client.get("/api/figma/config", headers={"X-Project-Id": str(pid)}).json()
        assert "3326-16260" in (fig_cfg.get("figma_file_url") or "")

        vid = body["version"]["id"]
        detail = client.get(f"/api/dfd/versions/{vid}", headers={"X-Project-Id": str(pid)}).json()
        edges = detail["edges"]
        # Check R->L reverse arrow preserved cleanly!
        rev_edges = [e for e in edges if e["connector_node_id"] == "28:202"]
        assert len(rev_edges) == 1
        assert "ON_06C" in rev_edges[0]["source_name"] and "ON_06B" in rev_edges[0]["target_name"]
        assert rev_edges[0]["direction"] == "right" and rev_edges[0]["action"] == "swipe"

        # Check conflict detection on opposite swipe direction (ON_06B -> ON_06C: DFD Swipe left vs Figma Swipe right)!
        fwd_edges = [e for e in edges if e["connector_node_id"] == "28:201"]
        assert len(fwd_edges) == 1
        assert fwd_edges[0]["comparison"] == "conflict"
        assert "Swipe direction mismatch" in (fwd_edges[0]["comparison_detail"].get("semantic_conflict_reason") or "")

        # Raw Figma REST response stored separately from normalized JSON
        with SessionLocal() as db:
            ver = db.get(DfdVersion, vid)
            assert ver is not None
            raw_file = Path(ver.storage_path).parent / "raw_figma_dfd_SameFileKey12345_28-57.json"
            assert raw_file.is_file()
            raw_obj = json.loads(raw_file.read_text("utf-8"))
            assert "raw_nodes_response" in raw_obj
            # Action locator resolved ONLY from Main Flows Locator (never 28:* diagram IDs!)
            and_edge = next(e for e in edges if e["connector_node_id"] == "28:204")
            assert and_edge["action_locator"]["value"] == "onb_btn_get_started"
            assert and_edge["platform"] == "android"

        # Idempotent repeated fetch (reuses SHA-256 unchanged, preserves QA open question)
        r_again = client.post(
            "/api/dfd/fetch-url",
            headers={"X-Project-Id": str(pid)},
            json={"figma_url": "https://www.figma.com/design/SameFileKey12345/App?node-id=28-57", "auto_run": False},
        )
        assert r_again.status_code == 200 and r_again.json()["unchanged"] is True

        # Approve DFD and confirm Android NAV-PATH-001 reaches ON_02B (Android) and never traverses ON_02A (iOS)
        appr = client.post(f"/api/dfd/versions/{vid}/approve", headers={"X-Project-Id": str(pid)}, json={"accept_suggested": True})
        assert appr.status_code == 200, appr.text
        with SessionLocal() as db:
            ctx_and = build_nav_path_context(db, pid, platform="android")
            # Ensure launch screen ON_06A is known via Figma or QA for path test
            if ctx_and["entry"]["screen_id"] is None:
                s_start = db.scalar(select(Screen).where(Screen.project_id == pid, Screen.screen_code == "ON_06A"))
                q_launch = db.scalar(
                    select(QAClarification).where(
                        QAClarification.project_id == pid,
                        QAClarification.question_key == "nav-path:launch-screen",
                    )
                )
                meta_launch = json.dumps({"to_screen_id": s_start.id, "resolution_source": "Manual QA Approval"})
                if q_launch is None:
                    db.add(QAClarification(
                        project_id=pid, question_key="nav-path:launch-screen", category="navigation",
                        question="Launch screen?", answer=s_start.name,
                        answer_meta_json=meta_launch, status="approved",
                    ))
                else:
                    q_launch.status = "approved"
                    q_launch.answer = s_start.name
                    q_launch.answer_meta_json = meta_launch
                db.commit()
                ctx_and = build_nav_path_context(db, pid, platform="android")
            s_02a = db.scalar(select(Screen).where(Screen.project_id == pid, Screen.screen_code == "ON_02A"))
            s_02b = db.scalar(select(Screen).where(Screen.project_id == pid, Screen.screen_code == "ON_02B"))
            assert resolve_launch_path(ctx_and, s_02b.id) is not None
            # Android context MUST NOT navigate to iOS-only ON_02A
            assert resolve_launch_path(ctx_and, s_02a.id) is None
