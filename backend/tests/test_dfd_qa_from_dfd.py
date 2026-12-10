"""Resolve open QA questions only where the approved DFD (or Figma) genuinely supports the answer.

Node-exact DFD endpoints, cited Figma prototype connections, name-collision guard, re-applying an approved
version after mappings improve, onboarding/splash/conflict resolution, locator queue tags and the diagnosis.
No AI, no live Figma; throwaway projects only.
"""
from __future__ import annotations

import json
import uuid

from sqlalchemy import func, select

from app.database import SessionLocal, engine, init_db
from app.models import DfdNavigationEdge, DfdScreenMapping, DfdVersion, NavFlow, Project, QAClarification, Screen
from app.services.dfd_navigation import CONFLICT_QUESTION_PREFIX, reapply_approved_version
from app.services.dfd_qa_diagnosis import diagnose_open_questions
from app.services.navigation_resolver import auto_resolve_clarifications
from app.services.qa_clarifications import BLOCKED_FIGMA_NO_TEST_IDS, locator_block_evidence
from tests.test_dfd_kb_ai_qa import _client
from tests.test_helpers import ensure_test_admin

SCREENS = {
    "splash": ("ON_01A_Splash", "20:1"),
    "splash_dup": ("ON_01A_Splash", "20:2"),
    "step1": ("ON_01B_Step 1", "30:1"),
    "step1_dup": ("ON_01B_Step 1", "30:9"),
    "home": ("HM_01_Home", "40:1"),
    "sense": ("ON_06A_Splash (Sense)", "50:1"),
    "sense_next": ("ON_06B_Onboarding 1 (Sense)", "50:2"),
    "confirm": ("ON_04D_Confirm", "60:1"),
    "confirm_c": ("ON_04D_Confirm (Confirmation)", "60:2"),
}

DFD = {
    "edges": [
        {"from": "ON_01A_Splash", "to": "ON_01B_Step 1", "from_node_id": "20:1", "to_node_id": "30:9",
         "label": "Automatic transition", "type": "auto_transition",
         "evidence": {"evidenceSource": "Figma Prototype Connection (20:1 → 30:1)"}},
        {"from": "ON_04D_Confirm (Confirmation)", "to": "HM_01_Home", "from_node_id": "60:2", "to_node_id": "40:1", "label": "Done"},
        {"from": "ON_04D_Confirm", "to": "HM_01_Home", "label": "Back"},
        {"from": "HM_01_Home", "to": "HM_02_Settings", "from_node_id": "40:1", "to_node_id": "70:1", "label": "Settings"},
    ]
}


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    init_db()
    ensure_test_admin()


def _seed() -> dict[str, int]:
    with SessionLocal() as db:
        p = Project(name=f"QaFromDfd-{uuid.uuid4().hex[:5]}", slug=f"qafromdfd-{uuid.uuid4().hex[:6]}")
        db.add(p)
        db.flush()
        ids: dict[str, int] = {"project": p.id}
        for key, (name, node) in SCREENS.items():
            s = Screen(project_id=p.id, screen_code=f"{key}__{node}", name=name, figma_node_id=node, fingerprint="fp")
            db.add(s)
            db.flush()
            ids[key] = s.id

        def flow(key: str, src: int, dst: int, trigger: dict) -> int:
            f = NavFlow(project_id=p.id, flow_key=key, from_screen_id=src, to_screen_id=dst,
                        steps_json=json.dumps({"kind": "resolved_edge", "evidence": "figma_reaction", "trigger": trigger}))
            db.add(f)
            db.flush()
            return f.id

        ids["f_splash"] = flow("figma.splash", ids["splash"], ids["step1"], {"type": "AFTER_TIMEOUT"})
        ids["f_get_started"] = flow("figma.get-started", ids["step1"], ids["home"], {"type": "ON_CLICK", "name": "Get Started Button"})
        ids["f_sense"] = flow("figma.sense", ids["sense"], ids["sense_next"], {"type": "AFTER_TIMEOUT", "timeout": 3000})
        db.commit()
        return ids


def _approve_dfd(pid: int) -> int:
    client = _client()
    r = client.post(
        f"/api/dfd/upload?project_id={pid}",
        files={"file": ("pack.json", json.dumps(DFD).encode("utf-8"))},
        data={"approve_as_source": "true", "request_ai": "false", "background": "false"},
    )
    assert r.status_code == 200, r.text
    res = r.json()["pipeline"]["result"]
    assert res["approval_status"] == "approved"
    return int(res["version_id"])


def _edges(db, vid: int) -> dict[str, DfdNavigationEdge]:
    return {e.label: e for e in db.scalars(select(DfdNavigationEdge).where(DfdNavigationEdge.version_id == vid)).all()}


def _question(db, pid: int, key: str, screen_id: int | None, category: str = "navigation", evidence: dict | None = None) -> int:
    q = db.scalar(select(QAClarification).where(QAClarification.project_id == pid, QAClarification.question_key == key))
    if q is None:
        q = QAClarification(project_id=pid, question_key=key, screen_id=screen_id, category=category, question=f"Q {key}",
                            status="open", evidence_json=json.dumps(evidence or {}))
        db.add(q)
    elif evidence is not None:
        q.evidence_json = json.dumps(evidence)
    db.commit()
    return q.id


def test_node_ids_and_cited_prototype_resolve_endpoints_without_silent_mapping():
    ids = _seed()
    vid = _approve_dfd(ids["project"])
    with SessionLocal() as db:
        e = _edges(db, vid)
        auto = e["Automatic transition"]
        # Duplicate-named frames resolved by node id; the cited prototype connection corrects the register's to-node.
        assert (auto.source_screen_id, auto.target_screen_id) == (ids["splash"], ids["step1"])
        assert auto.comparison == "match" and auto.status == "approved"
        detail = json.loads(auto.comparison_json)
        assert detail["node_id_corrections"] == [{"side": "to", "register_node_id": "30:9", "cited_prototype_node_id": "30:1"}]
        # Node-exact edge applies despite the normalized-name collision with the name-only row.
        done = e["Done"]
        assert done.source_screen_id == ids["confirm_c"] and done.status == "approved"
        # The name-only row stays with QA: never mapped silently to either frame.
        back = e["Back"]
        assert back.status == "pending_mapping" and back.source_screen_id is None
        m = db.scalar(select(DfdScreenMapping).where(DfdScreenMapping.version_id == vid,
                                                     DfdScreenMapping.normalized_name == "on 04d confirm"))
        assert m.status != "confirmed" and m.dfd_screen_name == "ON_04D_Confirm"
        q = db.scalar(select(QAClarification).where(QAClarification.project_id == ids["project"],
                                                    QAClarification.question_key == "dfd:mapping:on 04d confirm"))
        assert q is not None and q.status == "open"


def test_reapply_activates_newly_mapped_edges_idempotently_and_keeps_approval():
    ids = _seed()
    pid = ids["project"]
    vid = _approve_dfd(pid)
    with SessionLocal() as db:
        assert _edges(db, vid)["Settings"].status == "pending_mapping"
        v = db.get(DfdVersion, vid)
        approved = (v.approval_status, v.approved_by, v.approved_at)
        s = Screen(project_id=pid, screen_code="settings__70:1", name="HM_02_Settings", figma_node_id="70:1", fingerprint="fp")
        db.add(s)
        db.commit()
        out = reapply_approved_version(db, v, actor="test:reapply")
        assert out["summary"]["applied_new"] == 1
        edge = _edges(db, vid)["Settings"]
        assert edge.status == "approved" and edge.target_screen_id == s.id
        flow = db.get(NavFlow, edge.nav_flow_id)
        assert json.loads(flow.steps_json)["evidence"] == "approved_dfd"
        n_flows = db.scalar(select(func.count()).select_from(NavFlow).where(NavFlow.project_id == pid))
        again = reapply_approved_version(db, db.get(DfdVersion, vid), actor="test:reapply")
        assert again["summary"]["applied_new"] == 0 and again["summary"]["already_applied"] >= 1
        # Its own DFD-derived flows are never counted as Figma confirmations.
        assert again["comparison"].get("dfd_only", 0) >= 1
        assert db.scalar(select(func.count()).select_from(NavFlow).where(NavFlow.project_id == pid)) == n_flows
        v = db.get(DfdVersion, vid)
        assert (v.approval_status, v.approved_by, v.approved_at) == approved


def test_onboarding_splash_and_stale_conflict_resolve_only_on_explicit_evidence():
    ids = _seed()
    pid = ids["project"]
    vid = _approve_dfd(pid)
    with SessionLocal() as db:
        auto = _edges(db, vid)["Automatic transition"]
        q_onb = _question(db, pid, f"behavior:onboarding:{ids['step1']}", ids["step1"])
        q_splash = _question(db, pid, f"behavior:splash:{ids['splash']}", ids["splash"], category="business_logic")
        q_sense = _question(db, pid, f"behavior:splash:{ids['sense']}", ids["sense"], category="business_logic")
        q_conf = _question(db, pid, f"{CONFLICT_QUESTION_PREFIX}{ids['splash']}:{ids['step1']}:{ids['step1_dup']}", ids["splash"],
                           evidence={"figma": {"flow_id": ids["f_splash"], "destination_screen_id": ids["step1"]},
                                     "dfd": {"edge_id": auto.id}})
        res = auto_resolve_clarifications(db, pid, actor="test")
        assert res["ai_tokens_used"] == 0
        rows = {q.id: q for q in db.scalars(select(QAClarification).where(QAClarification.project_id == pid)).all()}
        onb = rows[q_onb]
        assert onb.status == "approved" and onb.answer == "button_tap"
        assert json.loads(onb.answer_meta_json)["resolution_source"] == "Figma"
        # No duration anywhere for this frame → stays with QA (never assumed).
        assert rows[q_splash].status == "open"
        sense = rows[q_sense]
        assert sense.status == "approved" and "3 s" in sense.answer
        conf = rows[q_conf]
        meta = json.loads(conf.answer_meta_json)
        assert conf.status == "approved" and meta["resolution_source"] == "Figma" and meta["to_screen_id"] == ids["step1"]


def test_locator_questions_tagged_and_filterable_never_answered_from_dfd():
    ids = _seed()
    pid = ids["project"]
    _approve_dfd(pid)
    with SessionLocal() as db:
        ev = {"missing_count": 3, **locator_block_evidence(False)}
        assert ev["blocked_category"] == BLOCKED_FIGMA_NO_TEST_IDS and ev["blocked_label"] == "blocked: Figma has no test IDs"
        loc = _question(db, pid, f"locator:missing_screen:{ids['home']}", ids["home"], category="locator", evidence=ev)
        auto_resolve_clarifications(db, pid, actor="test")
        assert db.get(QAClarification, loc).status == "open"
        diag = diagnose_open_questions(db, pid, attach=True, actor="test")
        assert diag["ai_tokens_used"] == 0 and diag["locator_blocked_figma_no_test_ids"] == 1
        item = next(i for i in diag["items"] if i["clarification_id"] == loc)
        assert item["reason"] == "locators_come_only_from_figma" and item["answerable_from_dfd"] is False
        mapping = next(i for i in diag["items"] if i["question_key"] == "dfd:mapping:on 04d confirm")
        assert mapping["answerable_from_dfd"] is False
        assert "dfd_diagnosis" in json.loads(db.get(QAClarification, loc).evidence_json)
    client = _client()
    blocked = client.get(f"/api/clarifications?project_id={pid}&blocked_category={BLOCKED_FIGMA_NO_TEST_IDS}").json()["items"]
    assert [i["id"] for i in blocked] == [loc] and blocked[0]["blocked_category"] == BLOCKED_FIGMA_NO_TEST_IDS
    rest = client.get(f"/api/clarifications?project_id={pid}&blocked_category=none").json()["items"]
    assert loc not in {i["id"] for i in rest} and rest
    r = client.get(f"/api/dfd/qa-diagnosis?project_id={pid}")
    assert r.status_code == 200 and r.json()["open_questions"] >= 1
