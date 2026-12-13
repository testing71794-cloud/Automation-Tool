"""Universal regression tests for runtime_locator_discovery.py (zero device required)."""
from __future__ import annotations

from app.database import SessionLocal
from app.models import Execution, Locator, Project, Screen, TestCase
from app.services.runtime_locator_discovery import (
    RUNTIME_PROV,
    RUNTIME_SOURCE,
    discover_runtime_candidates_from_xml,
    find_missing_locator_targets,
    match_target_to_runtime_candidates,
    persist_discovered_runtime_locator,
    run_runtime_locator_discovery,
)

SAMPLE_ANDROID_XML = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node class="android.widget.FrameLayout" package="com.example.app" bounds="[0,0][1080,2400]">
    <node class="android.widget.TextView" package="com.android.systemui" text="12:00" displayed="true" bounds="[0,0][100,50]" />
    <node class="android.widget.Button" package="com.example.app" resource-id="auth_recovery_btn_back_to_login"
          content-desc="" text="Back to Log In" clickable="true" enabled="true" displayed="true" bounds="[40,800][500,920]" />
    <node class="android.widget.Button" package="com.example.app" resource-id=""
          content-desc="Continue with Email" text="" clickable="true" enabled="true" displayed="true" bounds="[40,950][500,1070]" />
    <node class="android.widget.TextView" package="com.example.app" resource-id=""
          content-desc="" text="Duplicate Action" clickable="true" enabled="true" displayed="true" bounds="[40,1100][300,1200]" />
    <node class="android.widget.TextView" package="com.example.app" resource-id=""
          content-desc="" text="Duplicate Action" clickable="true" enabled="true" displayed="true" bounds="[320,1100][600,1200]" />
    <node class="android.widget.TextView" package="com.example.app" resource-id=""
          content-desc="" text="Unique Help Label" clickable="false" enabled="true" displayed="true" bounds="[40,1220][500,1300]" />
  </node>
</hierarchy>
"""


def test_selector_priority_systemui_filter_and_uniqueness():
    cands = discover_runtime_candidates_from_xml(SAMPLE_ANDROID_XML, platform="android", app_package="com.example.app")
    # System UI clock must be excluded
    assert all(c["text"] != "12:00" for c in cands)
    # ID beats TEXT/XPATH
    back = next(c for c in cands if c["text"] == "Back to Log In")
    assert back["strategy"] == "ID"
    assert back["value"] == "auth_recovery_btn_back_to_login"
    assert back["is_unique"] is True
    # ACCESSIBILITY_ID beats XPATH
    cont = next(c for c in cands if c["content_desc"] == "Continue with Email")
    assert cont["strategy"] == "ACCESSIBILITY_ID"
    assert cont["is_unique"] is True
    # Duplicate nodes MUST be marked non-unique
    dups = [c for c in cands if c["text"] == "Duplicate Action"]
    assert len(dups) == 2 and all(not d["is_unique"] for d in dups)


def test_semantic_match_and_ambiguity_rejection():
    cands = discover_runtime_candidates_from_xml(SAMPLE_ANDROID_XML, platform="android", app_package="com.example.app")
    # Matches "Back to Log In" -> resource-id="auth_recovery_btn_back_to_login"
    m1 = match_target_to_runtime_candidates(
        {"label": "Back to Log In", "target_kind": "nav_trigger"}, cands
    )
    assert m1["matched"] is True
    assert m1["candidate"]["strategy"] == "ID"
    assert m1["candidate"]["value"] == "auth_recovery_btn_back_to_login"
    # Duplicate label MUST NOT match
    m_dup = match_target_to_runtime_candidates(
        {"label": "Duplicate Action", "target_kind": "nav_trigger"}, cands
    )
    assert m_dup["matched"] is False


def test_recommendation_and_description_boundary_guards():
    from app.services.runtime_locator_discovery import (
        _is_description_fragment,
        _is_recommendation_or_advisory,
    )
    from types import SimpleNamespace

    # Recommendation / AI suggestions are advisory metadata, never locator requirements
    assert _is_recommendation_or_advisory("Recommendation") is True
    assert _is_recommendation_or_advisory("AI Recommendation: use resource-id") is True
    assert _is_recommendation_or_advisory("Semantic suggestion") is True
    assert _is_recommendation_or_advisory("Back to Log In") is False

    # Description text node boundary preserved (onboarding_step_1_description = ONE element)
    locs = [
        SimpleNamespace(
            element_key="onboarding_step_1_description",
            figma_element_name="Description",
            observed_content="Discover an all-new experience with more ways to print, create, and personalize.",
        )
    ]
    assert _is_description_fragment("Create", locs) is True
    assert _is_description_fragment("More", locs) is True
    assert _is_description_fragment("Printer", locs) is True
    assert _is_description_fragment("onboarding_step_1_description", locs) is False


def test_hint_compound_selector_and_xml_artifact(tmp_path):
    xml_with_hint = """<?xml version='1.0' encoding='UTF-8'?>
    <hierarchy rotation="0">
      <node class="android.widget.LinearLayout" package="com.example.app" resource-id="login_form_container" displayed="true" bounds="[0,0][1080,2400]">
        <node class="android.widget.EditText" package="com.example.app" resource-id=""
              content-desc="" text="" hint="Enter Email Address" clickable="true" enabled="true" displayed="true" bounds="[40,300][1000,420]" />
      </node>
    </hierarchy>
    """
    cands = discover_runtime_candidates_from_xml(xml_with_hint, platform="android", app_package="com.example.app")
    email_node = next(c for c in cands if c["hint"] == "Enter Email Address")
    assert email_node["strategy"] == "HINT"
    assert email_node["value"] == "Enter Email Address"
    # Compound selector must use parent resource-id + class + hint, NEVER coordinates
    xp_sels = [s for s in email_node["all_selectors"] if s["strategy"] == "XPATH"]
    assert xp_sels and 'login_form_container' in xp_sels[0]["value"] and '@hint="Enter Email Address"' in xp_sels[0]["value"]

    match = match_target_to_runtime_candidates({"label": "Enter Email Address", "target_kind": "target_element"}, cands)
    assert match["matched"] is True

    # iOS placeholderValue extraction stays separate
    ios_xml = """<XCUIElementTypeApplication>
      <XCUIElementTypeTextField name="" label="" placeholderValue="Enter Email Address" visible="true" enabled="true" />
    </XCUIElementTypeApplication>"""
    ios_cands = discover_runtime_candidates_from_xml(ios_xml, platform="ios")
    assert ios_cands and ios_cands[0]["strategy"] == "IOS_PREDICATE"
    assert 'placeholderValue == "Enter Email Address"' in ios_cands[0]["value"]


def test_persist_preserves_figma_id_and_device_busy_guard(tmp_path):
    db = SessionLocal()
    try:
        proj = Project(name="Runtime Discovery Test Proj", slug=f"rt-disc-{tmp_path.name}")
        db.add(proj)
        db.flush()
        scr = Screen(project_id=proj.id, screen_code="ON_04", name="Forgot Password", figma_node_id="1:100")
        db.add(scr)
        db.flush()
        tc = TestCase(
            project_id=proj.id,
            case_id="RT-001",
            screen_id=scr.id,
            title="Test Back to Log In",
            test_type="Transition",
        )
        db.add(tc)
        # Authoritative Figma locator row that must NEVER be overwritten
        figma_loc = Locator(
            project_id=proj.id,
            case_id="RT-001",
            screen_id=scr.id,
            element_key="back_to_login",
            platform="android",
            strategy="ACCESSIBILITY_ID",
            value="figma_original_id",
            verification_status="figma_extracted",
            source="figma_extract",
            provenance_status="figma_authoritative",
        )
        db.add(figma_loc)
        db.flush()

        cands = discover_runtime_candidates_from_xml(SAMPLE_ANDROID_XML, platform="android", app_package="com.example.app")
        match = match_target_to_runtime_candidates({"label": "Back to Log In", "target_kind": "nav_trigger"}, cands)
        alt = persist_discovered_runtime_locator(
            db,
            project_id=proj.id,
            target={"case_id": "RT-001", "screen_id": scr.id, "element_key": "back_to_login", "label": "Back to Log In", "target_kind": "nav_trigger"},
            match_result=match,
            platform="android",
            app_version="2.0.0",
            device_udid="TEST-UDID",
        )
        db.refresh(figma_loc)
        # Original Figma row is preserved untouched
        assert figma_loc.value == "figma_original_id"
        assert figma_loc.source == "figma_extract"
        # Alternative runtime row is stored separately
        assert alt.id != figma_loc.id
        assert alt.source == RUNTIME_SOURCE
        assert alt.provenance_status == RUNTIME_PROV
        assert alt.verification_status == "verified"
        assert alt.strategy == "ID"
        assert alt.value == "auth_recovery_btn_back_to_login"

        # Active execution guard refuses to interfere
        ex = Execution(project_id=proj.id, run_id="run-busy-test", platform="android", device_udid="BUSY-UDID", status="running")
        db.add(ex)
        db.flush()
        busy_res = run_runtime_locator_discovery(
            db, proj.id, platform="android", device_udid="BUSY-UDID", authorize_device=True
        )
        assert busy_res["ok"] is False
        assert busy_res["status"] == "device_busy"
    finally:
        db.rollback()
        db.close()
