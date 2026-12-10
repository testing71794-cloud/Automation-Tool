"""Regression tests for Figma navigation deduplication, unwired-trigger filtering,
component state changes, connected-screen expansion, and non-blocking partial readiness."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.figma_api_parse import normalize_figma_rest_file
from app.services.figma_fetch_strategy import _expand_connected_screens
from app.services.nav_flows import resolve_navigation


def test_buttons_container_and_duplicate_reactions_and_state_change_cleaned():
    payload = {
        "name": "Nav Audit",
        "version": "1",
        "document": {
            "id": "0:0",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "1:0",
                    "name": "Page 1",
                    "type": "CANVAS",
                    "children": [
                        {
                            "id": "10:1",
                            "name": "ON_03B · Log In Options",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 390, "height": 844},
                            "children": [
                                {
                                    "id": "10:2",
                                    "name": "Buttons",
                                    "type": "FRAME",
                                    "children": [
                                        {"id": "10:3", "name": "auth_login_btn_google", "type": "INSTANCE", "children": []},
                                        {"id": "10:4", "name": "auth_login_btn_continue_email", "type": "INSTANCE", "children": []},
                                    ],
                                },
                                {
                                    "id": "10:5",
                                    "name": "Prototype · Continue with Email",
                                    "type": "FRAME",
                                    "interactions": [
                                        {"trigger": {"type": "ON_CLICK"}, "actions": [{"type": "NODE", "navigation": "NAVIGATE", "destinationId": None}]},
                                        {"trigger": {"type": "ON_CLICK"}, "actions": [{"type": "NODE", "navigation": "NAVIGATE", "destinationId": "99:9"}]},
                                    ],
                                },
                                {
                                    "id": "10:6",
                                    "name": "Password Toggle",
                                    "type": "INSTANCE",
                                    "interactions": [
                                        {"trigger": {"type": "ON_CLICK"}, "actions": [{"type": "NODE", "navigation": "CHANGE_TO", "destinationId": "88:8"}]},
                                    ],
                                },
                            ],
                        },
                    ],
                }
            ],
        },
    }
    export = normalize_figma_rest_file(payload, file_key="FK1")
    screens = [
        SimpleNamespace(id=1, figma_node_id="10:1", name="ON_03B · Log In Options", screen_code="ON_03B", fingerprint="{}", removed_at=None),
    ]
    res = resolve_navigation(screens, export["applicationFlow"]["connections"])
    # Ghost dest=None dropped, CHANGE_TO ignored, Buttons container & unwired google btn not dumped as unresolved
    assert len(res["unresolved"]) == 1
    u = res["unresolved"][0]
    assert u["evidence"] == "figma_reaction"
    assert u["destination_node_id"] == "99:9"
    assert u["resolution_status"] == "missing_destination_screen"


def test_expand_connected_screens_fetches_two_hops_in_batches():
    doc = {
        "type": "DOCUMENT",
        "children": [
            {
                "type": "CANVAS",
                "name": "Scope",
                "children": [
                    {
                        "id": "10:1",
                        "name": "ON_03B",
                        "type": "FRAME",
                        "interactions": [
                            {"trigger": {"type": "ON_CLICK"}, "actions": [{"type": "NODE", "navigation": "NAVIGATE", "destinationId": "20:1"}]},
                        ],
                    }
                ],
            }
        ],
    }

    class FakeClient:
        def __init__(self):
            self.calls = []

        def request(self, method, path, params=None, db=None, project_id=None):
            ids = (params or {}).get("ids", "")
            self.calls.append(ids)
            if ids == "20:1":
                return SimpleNamespace(
                    status_code=200,
                    json_data={
                        "nodes": {
                            "20:1": {
                                "document": {
                                    "id": "20:1",
                                    "name": "ON_03C · Log In with Email",
                                    "type": "FRAME",
                                    "interactions": [
                                        {"trigger": {"type": "ON_CLICK"}, "actions": [{"type": "NODE", "navigation": "NAVIGATE", "destinationId": "30:1"}]},
                                    ],
                                }
                            }
                        }
                    },
                )
            if ids == "30:1":
                return SimpleNamespace(
                    status_code=200,
                    json_data={
                        "nodes": {
                            "30:1": {
                                "document": {
                                    "id": "30:1",
                                    "name": "ON_05F · Log In · Invalid credentials",
                                    "type": "FRAME",
                                    "children": [],
                                }
                            }
                        }
                    },
                )
            return SimpleNamespace(status_code=404, json_data={})

    client = FakeClient()
    progress = {"steps": [], "tier1_calls": 1}
    fetched = _expand_connected_screens(
        client, file_key="FK1", document=doc, db=None, project_id=1, progress=progress
    )
    assert fetched == ["20:1", "30:1"]
    assert client.calls == ["20:1", "30:1"]
    assert len(doc["children"][0]["children"]) == 3
