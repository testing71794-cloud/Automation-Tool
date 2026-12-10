"""Analyst/AI drafts are stored pending approval (never approved), and approving a DFD screen-mapping
answer through the generic approve / Resolve Selected path confirms the DFD mapping and re-applies the
approved DFD. Throwaway projects only; no AI, no live Figma."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from app.database import SessionLocal
from app.models import DfdScreenMapping, KnowledgeRecord, QAClarification
from app.services.qa_clarifications import AI_DRAFT_SOURCE, record_analyst_draft, resolve_selected_clarifications
from tests.test_dfd_qa_from_dfd import _approve_dfd, _edges, _question, _seed, setup_module  # noqa: F401

MAPPING_KEY = "dfd:mapping:on 04d confirm"


def _mapping_question(db, pid: int) -> QAClarification:
    return db.scalar(select(QAClarification).where(QAClarification.project_id == pid, QAClarification.question_key == MAPPING_KEY))


def test_drafts_stay_pending_and_low_confidence_cannot_be_bulk_approved():
    ids = _seed()
    pid = ids["project"]
    _approve_dfd(pid)
    with SessionLocal() as db:
        q = _mapping_question(db, pid)
        out = record_analyst_draft(db, pid, q.id, answer=str(ids["confirm"]), confidence="high", reasoning="r",
                                   evidence=["Figma flow"], answer_meta={"to_screen_id": ids["confirm"]})
        assert out["status"] == "answered" and out["resolution_source"] == AI_DRAFT_SOURCE
        assert out["ai_draft"]["confidence"] == "high" and out["ai_draft"]["status"] == "pending_qa"
        assert any(h["action"] == "ai_drafted" for h in out["history"])
        assert db.get(DfdScreenMapping, json.loads(q.evidence_json)["dfd_mapping_id"]).status != "confirmed"

        low_id = _question(db, pid, "manual:navigation:low", None)
        low = record_analyst_draft(db, pid, low_id, answer="maybe 12", confidence="low", reasoning="weak", evidence=[])
        assert low["status"] == "open" and not low["answer"]
        assert low["ai_draft"]["suggested_answer"] == "maybe 12" and "QA must decide" in low["ai_draft"]["flag"]
        res = resolve_selected_clarifications(db, pid, ids=[low_id], actor="qa@test")
        assert res["approved"] == 0 and res["skipped_unanswered"] == 1

        db.get(QAClarification, low_id).status = "approved"
        db.commit()
        with pytest.raises(ValueError):
            record_analyst_draft(db, pid, low_id, answer="x", confidence="high", reasoning="r", evidence=[])


def test_bulk_approving_a_mapping_draft_confirms_the_dfd_mapping_and_reapplies_edges():
    ids = _seed()
    pid = ids["project"]
    vid = _approve_dfd(pid)
    with SessionLocal() as db:
        assert _edges(db, vid)["Back"].status == "pending_mapping"
        q = _mapping_question(db, pid)
        record_analyst_draft(db, pid, q.id, answer=str(ids["confirm"]), confidence="high", reasoning="r",
                             evidence=["Figma flow"], answer_meta={"to_screen_id": ids["confirm"]})
        res = resolve_selected_clarifications(db, pid, ids=[q.id], actor="qa@test")
        assert res["approved"] == 1 and not res["not_approved"]
        db.expire_all()
        row = db.get(QAClarification, q.id)
        meta = json.loads(row.answer_meta_json)
        assert row.status == "approved" and row.approved_by == "qa@test"
        assert meta["resolution_source"] == "Manual QA Approval"
        assert meta["ai_draft"]["status"] == "approved_by_qa" and meta["ai_draft"]["decided_by"] == "qa@test"
        m = db.get(DfdScreenMapping, json.loads(row.evidence_json)["dfd_mapping_id"])
        assert (m.status, m.screen_id, m.match_rule) == ("confirmed", ids["confirm"], "qa_confirmed")
        back = _edges(db, vid)["Back"]
        assert back.source_screen_id == ids["confirm"] and back.status == "approved"
        assert db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.project_id == pid,
                                                       KnowledgeRecord.body.contains(row.answer))) is not None


def test_not_a_screen_mapping_answer_marks_pseudo_and_bad_screen_is_not_approved():
    ids = _seed()
    pid = ids["project"]
    _approve_dfd(pid)
    with SessionLocal() as db:
        q = _mapping_question(db, pid)
        record_analyst_draft(db, pid, q.id, answer="999999", confidence="medium", reasoning="r", evidence=[])
        res = resolve_selected_clarifications(db, pid, ids=[q.id], actor="qa@test")
        assert res["approved"] == 0 and res["not_approved"]
        assert db.get(QAClarification, q.id).status == "answered"
        record_analyst_draft(db, pid, q.id, answer="not_a_screen", confidence="medium", reasoning="r", evidence=[],
                             answer_meta={"not_a_screen": True})
        res = resolve_selected_clarifications(db, pid, ids=[q.id], actor="qa@test")
        assert res["approved"] == 1
        db.expire_all()
        m = db.get(DfdScreenMapping, json.loads(db.get(QAClarification, q.id).evidence_json)["dfd_mapping_id"])
        assert m.status == "pseudo" and m.is_pseudo and m.screen_id is None
