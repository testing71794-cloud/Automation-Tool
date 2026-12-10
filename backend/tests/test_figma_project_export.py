"""Project export (figmaNodes + analysis.screens with Figma node metadata) → parser v2 shape."""
from __future__ import annotations

from app.models import Element
from app.services.figma_api_parse import is_figma_project_export, normalize_any_figma_json
from app.services.locator_discovery import _exact_figma_locator_value


def _row(dv: str, code: str, name: str, comps: list[dict], **extra) -> dict:
    return {
        "id": f"scr-{dv}-{code}",
        "designVersionId": dv,
        "code": code,
        "name": name,
        "screenCodePrefix": name.split("_")[0] + "_" + name.split("_")[1][:3],
        "components": comps,
        "metadataJson": {"rawFigmaNodeId": code, "pageName": "Content", "parentNodeId": "1:1", "classification": "SCREEN"},
        **extra,
    }


def _fixture() -> dict:
    sign_in_btn = {
        "id": "uic-1",
        "figmaNodeId": "I10:2;3:4",
        "figmaNodeType": "INSTANCE",
        "name": "Button: Sign In",
        "hierarchyPath": "ON_01A_Login > Footer > Sign In Button",
        "textContent": None,
        "bounds": {"x": 1, "y": 2, "width": 3, "height": 4},
    }
    title = {
        "id": "uic-2",
        "figmaNodeId": "10:3",
        "figmaNodeType": "TEXT",
        "name": 'Title: "Welcome"',
        "hierarchyPath": "ON_01A_Login > Title",
        "textContent": "Welcome",
    }
    ai_only = {"id": "uic-3", "name": "Enabled Sign Up Button", "type": "button"}
    return {
        "exportedAt": "2026-12-02T00:00:00Z",
        "figmaNodes": [{"id": "dvA", "fileKey": "FILE_A"}, {"id": "dvB", "fileKey": "FILE_B"}],
        "analysis": {
            "screens": [
                _row(
                    "dvA",
                    "10:1",
                    "ON_01A_Login",
                    [ai_only],
                    prototypeTransitionsJson=[
                        {"sourceNodeId": "10:1", "sourceNodeName": "Sign In", "targetNodeId": "10:5", "triggerType": "ON_CLICK", "transitionType": "NAVIGATE"},
                        {"sourceNodeId": "10:1", "sourceNodeName": "Help", "targetNodeId": "99:9", "triggerType": "ON_CLICK", "transitionType": "NAVIGATE"},
                    ],
                ),
                _row("dvB", "10:1", "ON_01A_Login", [sign_in_btn, title]),
                _row("dvB", "10:5", "ON_01B_Home", []),
                _row("dvB", "10:9", "ON_01 Main", [{"id": "uic-4", "name": "Section Header"}]),
                _row("dvB", "10:11", "ON_01C_Old", [], isArchived=True),
            ]
        },
        "applicationFlow": {"transitions": [{"fromScreenName": "ON_01B_Home", "toScreenName": "ON_01A_Login"}]},
        "testCases": [{"id": "tc-1"}],
    }


def test_project_export_screens_elements_and_navigation() -> None:
    data = _fixture()
    assert is_figma_project_export(data)
    out = normalize_any_figma_json(data)
    screens = {s["id"]: s for s in out["analysis"]["screens"]}
    summary = out["applicationFlow"]["summary"]

    assert set(screens) == {"10:1", "10:5"}
    assert summary["screenRule"] == "auto_screen_code"
    reasons = {e["name"]: e["reason"] for e in summary["excludedFrames"]}
    assert reasons == {"ON_01 Main": "section_or_documentation_frame", "ON_01C_Old": "archived"}

    login = screens["10:1"]
    assert login["fileKey"] == "FILE_B"
    assert login["provenance"]["also_in_file_keys"] == ["FILE_A"]
    assert summary["mergedCrossFileDuplicates"][0]["id"] == "10:1"
    assert [e["id"] for e in login["components"]] == ["I10:2;3:4", "10:3"]
    assert login["components"][0]["name"] == "Sign In Button"
    assert login["components"][1]["expected_copy"] == "Welcome"
    assert all(e["locatorId"] is None for e in login["components"])
    assert summary["componentsWithoutFigmaNodeId"] == 0
    assert summary["uniqueLocatorIdCount"] == 0

    conns = out["applicationFlow"]["connections"]
    assert {c["destinationNodeId"] for c in conns} == {"10:5", "99:9"}  # kept from the merged FILE_A copy
    assert all(c["sourceScreenId"] == "10:1" for c in conns)
    assert "testCases" not in out


def test_project_export_navigation_resolved_and_missing() -> None:
    data = _fixture()
    data["analysis"]["screens"] = [data["analysis"]["screens"][0], data["analysis"]["screens"][2]]
    out = normalize_any_figma_json(data)
    conns = out["applicationFlow"]["connections"]
    summary = out["applicationFlow"]["summary"]
    by_dest = {c["destinationNodeId"]: c for c in conns}
    assert by_dest["10:5"]["destinationScreenId"] == "10:5"
    assert by_dest["10:5"]["navigation"] == "NAVIGATE"
    assert by_dest["99:9"]["destinationScreenId"] is None
    assert summary["missingDestinationNodeCount"] == 1


def test_instance_node_id_is_never_a_locator_value() -> None:
    for key in ("I10:2;3:4", "10:3", "10:3#2", "I1:2;3:4;5:6"):
        el = Element(project_id=1, screen_id=1, element_key=key, name="Sign In Button", type="INSTANCE")
        assert _exact_figma_locator_value(el) is None, key
    el = Element(project_id=1, screen_id=1, element_key="tid:login_btn", name="tid:login_btn", type="FRAME")
    assert _exact_figma_locator_value(el) == "tid:login_btn"
