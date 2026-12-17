from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import (
    DfdDocument,
    DfdNavigationEdge,
    DfdScreenMapping,
    DfdVersion,
    NavFlow,
    Project,
    QAClarification,
    Screen,
    TestCase,
)
from app.services.dfd_navigation import _screen_code_token, reapply_approved_version
from app.services.navigation_completeness import (
    LAUNCH_SCREEN_QUESTION_KEY,
    UNREACHABLE_QUESTION_PREFIX,
    build_nav_path_context,
    validate_case,
)
from app.services.navigation_resolver import auto_resolve_clarifications


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = Session()
    try:
        yield session
    finally:
        session.close()


def _seed_project(db):
    p = Project(name="NavFixProj", slug="nav-fix-proj")
    db.add(p)
    db.flush()
    s1 = Screen(project_id=p.id, screen_code="ON_06A", name="ON_06A Splash", figma_node_id="1:1")
    s2 = Screen(project_id=p.id, screen_code="ON_03C", name="ON_03C Log In", figma_node_id="1:2")
    s3 = Screen(project_id=p.id, screen_code="ON_04A", name="ON_04A Forgot Password", figma_node_id="1:3")
    s4 = Screen(project_id=p.id, screen_code="CR_01A__26:16263", name="CR_01A_Home - Logged In", figma_node_id="26:16263")
    db.add_all([s1, s2, s3, s4])
    db.flush()
    return p, s1, s2, s3, s4


def test_screen_code_token_handles_double_underscore_and_suffix():
    assert _screen_code_token("CR_01A__26:16263") == "cr_01a"
    assert _screen_code_token("CR_01A_Home - Logged In") == "cr_01a"
    assert _screen_code_token("ON_03C Log In") == "on_03c"


def test_reapply_does_not_auto_approve_inferred_or_drop_unreplaced_edges(db):
    p, s1, s2, s3, s4 = _seed_project(db)
    doc = DfdDocument(project_id=p.id, name="DFD")
    db.add(doc)
    db.flush()
    v1 = DfdVersion(project_id=p.id, document_id=doc.id, version_no=1, filename="v1.json", file_type="json", mime_type="application/json", size_bytes=10, sha256="a"*64, storage_path="v1.json", extraction_status="extracted", approval_status="superseded")
    v2 = DfdVersion(project_id=p.id, document_id=doc.id, version_no=2, filename="v2.json", file_type="json", mime_type="application/json", size_bytes=10, sha256="b"*64, storage_path="v2.json", extraction_status="extracted", approval_status="approved", approved_by="qa")
    db.add_all([v1, v2])
    db.flush()

    # Existing approved_dfd flow from v1 not present in v2, should NOT be superseded if v2 has no replacement
    old_flow = NavFlow(
        project_id=p.id,
        flow_key="dfd.d1.ON_06A->ON_03C.abc",
        from_screen_id=s1.id,
        to_screen_id=s2.id,
        steps_json=json.dumps({
            "kind": "resolved_edge",
            "evidence": "approved_dfd",
            "dfd_version_id": v1.id,
            "trigger": {"type": "ON_CLICK", "label": "Continue"},
        }),
    )
    db.add(old_flow)
    db.flush()

    m2 = DfdScreenMapping(project_id=p.id, version_id=v2.id, dfd_screen_name="ON_03C Log In", normalized_name="on_03c log in", screen_id=s2.id, status="confirmed")
    m3 = DfdScreenMapping(project_id=p.id, version_id=v2.id, dfd_screen_name="ON_04A Forgot Password", normalized_name="on_04a forgot password", screen_id=s3.id, status="confirmed")
    m4 = DfdScreenMapping(project_id=p.id, version_id=v2.id, dfd_screen_name="CR_01A Home - Logged In", normalized_name="cr_01a home logged in", screen_id=s4.id, status="suggested", match_rule="exact_screen_code")
    db.add_all([m2, m3, m4])
    db.flush()

    # Documented solid edge vs inferred dashed (alternative) edge
    e_doc = DfdNavigationEdge(project_id=p.id, version_id=v2.id, seq=1, source_name="ON_03C Log In", target_name="CR_01A Home - Logged In", label="Log In succeeds", action="tap", edge_type="navigation", source_screen_id=s2.id, target_screen_id=s4.id, status="pending_mapping")
    e_inf = DfdNavigationEdge(project_id=p.id, version_id=v2.id, seq=2, source_name="ON_03C Log In", target_name="ON_04A Forgot Password", label="Inferred", action="tap", edge_type="alternative", source_screen_id=s2.id, target_screen_id=s3.id, status="pending_mapping")
    db.add_all([e_doc, e_inf])
    db.commit()

    out = reapply_approved_version(db, v2, actor="qa", accept_suggested=True, create_questions=False)
    db.refresh(e_doc)
    db.refresh(e_inf)
    db.refresh(old_flow)
    assert e_doc.status == "approved"
    assert e_doc.nav_flow_id is not None
    assert e_inf.status == "pending_qa"
    assert e_inf.nav_flow_id is None
    assert not json.loads(old_flow.steps_json).get("superseded_by")
    assert out["summary"]["inferred_pending"] == 1


def test_approved_qa_nav_edge_restoration_and_scoped_back_clarification(db):
    p, s1, s2, s3, _ = _seed_project(db)
    # Launch screen flow
    f_start = NavFlow(
        project_id=p.id,
        flow_key="figma.start",
        from_screen_id=s1.id,
        to_screen_id=s1.id,
        steps_json=json.dumps({"kind": "flow_starting_point"}),
    )
    # Superseded edge referenced by approved QA clarification
    f_12 = NavFlow(
        project_id=p.id,
        flow_key="dfd.d1.ON_06A->ON_03C.1",
        from_screen_id=s1.id,
        to_screen_id=s2.id,
        steps_json=json.dumps({
            "kind": "resolved_edge",
            "evidence": "approved_dfd",
            "trigger": {"type": "AFTER_TIMEOUT", "label": "Auto"},
            "superseded_by": "dfd:v2",
        }),
    )
    # Forward edge from s2 -> s3 without a Figma locator so _edge_action returns None -> tests blocker scoping
    f_23 = NavFlow(
        project_id=p.id,
        flow_key="dfd.d1.ON_03C->ON_04A.1",
        from_screen_id=s2.id,
        to_screen_id=s3.id,
        steps_json=json.dumps({
            "kind": "resolved_edge",
            "evidence": "approved_dfd",
            "trigger": {"type": "ON_CLICK", "label": ""},
        }),
    )
    db.add_all([f_start, f_12, f_23])
    db.flush()

    q_approved = QAClarification(
        project_id=p.id,
        question_key=f"{UNREACHABLE_QUESTION_PREFIX}{s2.id}",
        category="navigation",
        screen_id=s2.id,
        question="How to reach ON_03C?",
        status="approved",
        answer="Confirmed path",
        answer_meta_json=json.dumps({
            "resolution_source": "Approved DFD",
            "to_screen_id": s2.id,
            "revalidation_required": True,
            "resolution_evidence": {"edge_ids": [f_12.id]},
        }),
    )
    q_back = QAClarification(
        project_id=p.id,
        question_key="dfd_qa_node:file:123",
        category="navigation",
        screen_id=s2.id,
        question="Back from email Log In (ON_03C): Confirm Back destination.",
        evidence_json=json.dumps({"screen_codes": ["ON_03C", "ON_02A"]}),
        status="open",
    )
    db.add_all([q_approved, q_back])
    tc = TestCase(
        project_id=p.id,
        case_id="AUTO-UI-0123",
        screen_id=s3.id,
        title="Forgot Password",
        steps="1. Clean state\n2. Launch app",
        expected_result="Works",
        approval_status="draft",
    )
    db.add(tc)
    db.commit()

    # Build context restores f_12 and scopes q_back away from forward edge f_23
    ctx = build_nav_path_context(db, p.id, platform="android")
    db.refresh(f_12)
    assert not json.loads(f_12.steps_json).get("superseded_by")
    v = validate_case(ctx, tc)
    assert q_back.id not in v["blocking_clarification_ids"]

    # auto_resolve_clarifications clears revalidation_required on approved q_approved
    auto_resolve_clarifications(db, p.id, actor="test")
    db.refresh(q_approved)
    assert not json.loads(q_approved.answer_meta_json).get("revalidation_required")


def test_generic_unactionable_nav_clarifications_not_generated_and_dismissed(db):
    from app.services.qa_clarifications import sync_qa_clarifications

    p, s1, s2, _, _ = _seed_project(db)
    # Metadata-like NavFlow with no source, destination, action, or connector context
    f_meta = NavFlow(
        project_id=p.id,
        flow_key="meta.execution_priority",
        from_screen_id=None,
        to_screen_id=None,
        steps_json=json.dumps({"priority": ["auth", "home"]}),
    )
    # Specific unresolved NavFlow with source screen + action label
    f_specific = NavFlow(
        project_id=p.id,
        flow_key="figma.nav.specific",
        from_screen_id=s1.id,
        to_screen_id=None,
        steps_json=json.dumps({"kind": "unresolved", "trigger": {"type": "ON_CLICK", "name": "Continue"}}),
    )
    db.add_all([f_meta, f_specific])
    db.commit()

    sync_qa_clarifications(db, p.id)
    rows = db.query(QAClarification).filter_by(project_id=p.id).all()
    keys = {r.question_key for r in rows}
    assert "nav:unresolved:meta.execution_priority" not in keys
    assert "nav:unresolved:figma.nav.specific" in keys

    # Legacy invalid generic clarification is dismissed while NavFlow record and history are retained
    legacy_q = QAClarification(
        project_id=p.id,
        question_key="nav:unresolved:meta.execution_priority",
        category="navigation",
        screen_id=None,
        question="Which source and destination screens correspond to the 'this user action' transition?",
        evidence_json=json.dumps({"flow_id": f_meta.id, "flow_key": f_meta.flow_key, "action_label": "this user action"}),
        status="open",
        history_json=json.dumps([{"at": "2026-12-11T00:00:00Z", "action": "created", "actor": "system"}]),
    )
    db.add(legacy_q)
    db.commit()

    out = auto_resolve_clarifications(db, p.id, actor="test")
    db.refresh(legacy_q)
    db.refresh(f_meta)
    assert legacy_q.status == "dismissed"
    assert legacy_q.id in out["dismissed_clarification_ids"]
    hist = json.loads(legacy_q.history_json)
    assert len(hist) == 2 and hist[-1]["action"] == "auto_dismissed"
    assert db.get(NavFlow, f_meta.id) is not None


def test_required_navigation_waypoints_force_detour_and_support_back_action(db):
    p = Project(name="Nav Required Waypoint Probe", slug="nav-required-waypoint-probe")
    db.add(p)
    db.flush()
    start = Screen(project_id=p.id, screen_code="ON_06A", name="ON_06A Splash", figma_node_id="201:1")
    privacy = Screen(project_id=p.id, screen_code="ON_02G", name="ON_02G Privacy Policy", figma_node_id="201:2")
    returned = Screen(project_id=p.id, screen_code="ON_06E", name="ON_06E Onboarding", figma_node_id="201:3")
    target = Screen(project_id=p.id, screen_code="ON_02C", name="ON_02C Sign Up with Email", figma_node_id="201:4")
    db.add_all([start, privacy, returned, target])
    db.flush()
    db.add_all([
        NavFlow(project_id=p.id, flow_key="probe.start", from_screen_id=start.id, to_screen_id=start.id,
                steps_json=json.dumps({"kind": "flow_starting_point"})),
        NavFlow(project_id=p.id, flow_key="probe.shortcut", from_screen_id=start.id, to_screen_id=target.id,
                steps_json=json.dumps({"kind": "resolved_edge", "evidence": "approved_dfd",
                                       "trigger": {"type": "AFTER_TIMEOUT"}, "dfd_action": "auto"})),
        NavFlow(project_id=p.id, flow_key="probe.to_privacy", from_screen_id=start.id, to_screen_id=privacy.id,
                steps_json=json.dumps({"kind": "resolved_edge", "evidence": "approved_dfd",
                                       "trigger": {"type": "AFTER_TIMEOUT"}, "dfd_action": "auto"})),
        NavFlow(project_id=p.id, flow_key="probe.back", from_screen_id=privacy.id, to_screen_id=returned.id,
                steps_json=json.dumps({"kind": "resolved_edge", "evidence": "qa_clarification",
                                       "resolution_source": "Manual QA Approval",
                                       "trigger": {"type": "DFD_ACTION", "label": "Back"}, "dfd_action": "back"})),
        NavFlow(project_id=p.id, flow_key="probe.continue", from_screen_id=returned.id, to_screen_id=target.id,
                steps_json=json.dumps({"kind": "resolved_edge", "evidence": "approved_dfd",
                                       "trigger": {"type": "SWIPE", "direction": "left"}, "dfd_action": "swipe"})),
    ])
    tc = TestCase(
        project_id=p.id,
        case_id="AUTO-UI-WAYPOINT-PROBE",
        screen_id=target.id,
        title="Confirmed Privacy Policy return flow",
        test_type="Functional",
        approval_status="draft",
        test_data=json.dumps({"metadata": {"required_navigation_screen_ids": [privacy.id, returned.id]}}),
        steps="",
    )
    db.add(tc)
    db.flush()

    ctx = build_nav_path_context(db, p.id, platform="android")
    first = validate_case(ctx, tc)
    assert first["path_screen_ids"] == [start.id, privacy.id, returned.id, target.id]
    assert [step["kind"] for step in first["expected_path_steps"]].count("back") == 1
    nav_lines = [step["text"] for step in first["expected_path_steps"]]
    tc.steps = "Navigation:\n" + "\n".join(f"{i}. {line}" for i, line in enumerate(nav_lines, 1))
    final = validate_case(ctx, tc)
    assert final["status"] == "complete"
    assert "press Back" in next(step["text"] for step in final["expected_path_steps"] if step["kind"] == "back")
