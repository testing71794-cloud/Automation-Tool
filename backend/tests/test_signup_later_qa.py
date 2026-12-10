"""Regression: a QA-approved Figma-vs-DFD navigation conflict stays resolved and developer IDs drive the QA edge."""
from __future__ import annotations

import json

from sqlalchemy import select

from app.database import SessionLocal
from app.models import (
    DfdDocument,
    DfdNavigationEdge,
    DfdScreenMapping,
    DfdVersion,
    KnowledgeRecord,
    Locator,
    NavFlow,
    QAClarification,
    Screen,
)
from app.services.dfd_navigation import _conflict_key, compare_version, normalize_screen_name
from app.services.navigation_completeness import _edge_action, build_nav_path_context
from app.services.projects import create_project
from app.services.qa_clarifications import answer_clarification

DEV_KEY = "dev:auth_signup_btn_continue_without_login"


def _seed(db) -> dict:
    pid = create_project(db, name="Sign Up Later QA", activate=False).id
    s = {}
    for i, (k, name) in enumerate((("opts", "Sign Up Options"), ("email", "Sign Up with Email"), ("home", "Home")), start=1):
        s[k] = Screen(project_id=pid, screen_code=f"{k}_{pid}", figma_node_id=f"{pid}:{i}", name=name)
        db.add(s[k])
    db.flush()
    db.add(NavFlow(project_id=pid, flow_key=f"figma.nav.edge.opts->email.{pid}", from_screen_id=s["opts"].id,
                   to_screen_id=s["email"].id, steps_json=json.dumps({
                       "kind": "resolved_edge", "evidence": "figma_reaction",
                       "trigger": {"type": "ON_CLICK", "locatorId": None, "name": "Sign up with Email Button"}})))
    doc = DfdDocument(project_id=pid, name="dfd")
    db.add(doc)
    db.flush()
    ver = DfdVersion(project_id=pid, document_id=doc.id, version_no=1, filename="d.json", file_type="json",
                     mime_type="application/json", size_bytes=1, sha256="0" * 64, storage_path="x", approval_status="approved")
    db.add(ver)
    db.flush()
    for name, sid in (("Sign Up Options", s["opts"].id), ("Home", s["home"].id)):
        db.add(DfdScreenMapping(project_id=pid, version_id=ver.id, dfd_screen_name=name, normalized_name=normalize_screen_name(name),
                                screen_id=sid, status="confirmed", match_rule="qa_confirmed"))
    edge = DfdNavigationEdge(project_id=pid, version_id=ver.id, seq=1, source_name="Sign Up Options", target_name="Home",
                             action="tap", label="Tap Sign Up Later", edge_type="navigation", outcome="positive",
                             status="approved")
    db.add(edge)
    db.add(Locator(project_id=pid, screen_id=s["opts"].id, element_key=DEV_KEY, platform="android", strategy="ID",
                   value="auth_signup_btn_continue_without_login", verification_status="developer_provided",
                   source="developer_provided", provenance_status="developer_provided"))
    db.commit()
    return {"pid": pid, "ids": {k: v.id for k, v in s.items()}, "ver": ver, "edge_id": edge.id}


def _conflicts(db, pid: int, key: str) -> list[QAClarification]:
    return list(db.scalars(select(QAClarification).where(QAClarification.project_id == pid,
                                                         QAClarification.question_key == key)).all())


def test_approved_sign_up_later_conflict_is_not_re_raised_and_qa_edge_is_executable() -> None:
    with SessionLocal() as db:
        seed = _seed(db)
        pid, ids, ver = seed["pid"], seed["ids"], seed["ver"]
        key = _conflict_key(ids["opts"], ids["email"], ids["home"])

        compare_version(db, ver)
        (q,) = _conflicts(db, pid, key)
        assert q.status == "open"

        out = answer_clarification(
            db, pid, q.id, answer=str(ids["home"]), approve=True, actor="qa-lead",
            answer_meta={"to_screen_id": ids["home"], "resolution_source": "Manual QA Approval",
                         "resolution_evidence": {"qa_statement": "Sign Up Later will redirect to home"}},
        )
        assert out["status"] == "approved"
        rec = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == f"project:{pid}:qa:{key}"))
        assert rec is not None and json.loads(rec.evidence_json)["resolution_source"] == "Manual QA Approval"

        compare_version(db, ver)
        assert db.get(DfdNavigationEdge, seed["edge_id"]).comparison == "resolved_dfd"
        assert [x.status for x in _conflicts(db, pid, key)] == ["approved"]

        db.add(NavFlow(project_id=pid, flow_key=f"figma.nav.clarified.qa.opts->home.{pid}", from_screen_id=ids["opts"],
                       to_screen_id=ids["home"], steps_json=json.dumps({
                           "kind": "resolved_edge", "evidence": "qa_clarification", "resolution_source": "Manual QA Approval",
                           "qa_clarification_id": q.id, "trigger": {"type": "ON_CLICK", "locatorId": DEV_KEY}})))
        db.commit()
        compare_version(db, ver)
        assert db.get(DfdNavigationEdge, seed["edge_id"]).comparison == "match"
        assert [x.status for x in _conflicts(db, pid, key)] == ["approved"]

        ctx = build_nav_path_context(db, pid)
        qa_edge = next(e for e in ctx["adj"][ids["opts"]] if e["to_screen_id"] == ids["home"])
        action = _edge_action(ctx, qa_edge)
        assert action["kind"] == "tap" and action["locator_key"] == DEV_KEY
        assert action["figma_locator_found"] and action["locator_source"] == "developer_provided"
        email_edge = next(e for e in ctx["adj"][ids["opts"]] if e["to_screen_id"] == ids["email"])
        email_act = _edge_action(ctx, email_edge)
        # Named Figma prototype trigger without Automation ID is manual-only (never automatable)
        assert email_act is None or (
            email_act["figma_locator_found"] is False
            and email_act["locator_key"] is None
            and email_act["manual_only"] is True
        )
