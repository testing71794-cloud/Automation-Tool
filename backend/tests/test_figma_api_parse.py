"""Figma REST normalize — deterministic screen/locator extraction."""
from __future__ import annotations

from app.services.figma_api_parse import normalize_figma_rest_file


def _demo_file_payload() -> dict:
    """Minimal shape matching WY9d71ql3NuBFCcrBKkWv1 demo file (Page 1 top-level frames)."""
    screen_names = [
        "Screen/Onboarding",
        "State/Onboarding Page 2",
        "State/Onboarding Page 3",
        "Screen/Login",
        "State/Login Error",
        "Screen/Signup",
        "State/Signup Error",
        "Screen/Home",
        "State/Login Valid Input",
        "State/Login Invalid Credentials",
        "State/Login Invalid Email",
        "State/Login Email Error",
        "State/Signup Valid Input",
        "State/Home After Signup",
    ]
    children = []
    for i, name in enumerate(screen_names):
        sid = f"2:{2 + i * 17}"
        children.append(
            {
                "id": sid,
                "name": name,
                "type": "FRAME",
                "absoluteBoundingBox": {"x": 0, "y": 0, "width": 390, "height": 844},
                "children": [
                    {
                        "id": f"{sid}-btn",
                        "name": f"tid:demo_{i}_btn",
                        "type": "FRAME",
                        "visible": True,
                    }
                ],
                "reactions": [
                    {
                        "trigger": {"type": "ON_CLICK"},
                        "actions": [
                            {
                                "type": "NODE",
                                "destinationId": screen_names[(i + 1) % len(screen_names)],
                                "navigation": "NAVIGATE",
                            }
                        ],
                    }
                ],
            }
        )
    children.append(
        {
            "id": "6:2",
            "name": "Navigation Map — Android source behavior",
            "type": "FRAME",
            "children": [
                {"id": "6:3", "type": "CONNECTOR", "connectorStart": {"endpointNodeId": "2:2"}, "connectorEnd": {"endpointNodeId": "2:53"}},
            ],
        }
    )
    return {
        "name": "Moments — Appium locator contract demo",
        "version": "1",
        "document": {
            "id": "0:0",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "0:1",
                    "name": "Page 1",
                    "type": "CANVAS",
                    "children": children,
                }
            ],
        },
    }


def test_normalize_collects_screen_state_frames_only() -> None:
    normalized = normalize_figma_rest_file(_demo_file_payload(), file_key="WY9d71ql3NuBFCcrBKkWv1")
    screens = normalized["analysis"]["screens"]
    assert len(screens) == 14
    assert all(
        (s.get("name") or "").startswith(("Screen/", "State/"))
        for s in screens
    )
    assert normalized["analysis"]["summary"]["uniqueLocatorIds"] == 14
    assert int(normalized["analysis"]["summary"]["prototypeReactionCount"]) >= 14


def test_parse_figma_file_key_design_url() -> None:
    from app.services.figma_client import parse_figma_file_key

    url = "https://www.figma.com/design/WY9d71ql3NuBFCcrBKkWv1/Moments"
    assert parse_figma_file_key(url) == "WY9d71ql3NuBFCcrBKkWv1"