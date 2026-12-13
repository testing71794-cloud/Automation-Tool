"""Acceptance tests for permanent KB rule TC-SEQ-001 (navigation-sequence ordering + verify every element)."""
from __future__ import annotations

import ast
import json

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.database import SessionLocal
from app.main import create_app
from app.models import (
    DfdDocument,
    DfdNavigationEdge,
    DfdVersion,
    Element,
    KnowledgeRecord,
    QAClarification,
    TestCase,
)
from app.services.execution_plan_builder import build_execution_plan
from app.services.knowledge import TC_SEQ_RULE_KEY, ensure_tc_seq_kb_rule, seed_global_knowledge
from app.services.navigation_completeness import (
    LAUNCH_SCREEN_QUESTION_KEY,
    STATUS_BLOCKED,
    STATUS_COMPLETE,
    STATUS_INCOMPLETE,
    apply_nav_path_rule,
)
from app.services.script_generator import generate_script_for_case, read_script_content
from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness
from app.services.test_case_sequence import (
    MISSING_LOCATOR_NOTE,
    SOURCE_DFD,
    SOURCE_FIGMA,
    SOURCE_PENDING,
    SOURCE_QA,
    apply_sequence_rule,
    build_sequence_context,
    case_rank,
    validate_sequence_case,
)
from app.services.test_generator import approve_test_cases
from tests.conftest import login_test_client
from tests.test_nav_path_001 import GOOD_HOME_STEPS, _case, _edge, _seed


def _drop_order_answers(db, pid: int) -> None:
    for q in db.scalars(select(QAClarification).where(QAClarification.project_id == pid,
                                                     QAClarification.question_key.like("tc-seq:order:%"))).all():
        db.delete(q)
    db.flush()


def _approved_dfd(db, pid: int, edges: list[tuple[int, int | None, int, bool]]) -> None:
    """edges: (seq, source_screen_id, target_screen_id, is_start) in an approved DFD version."""
    doc = DfdDocument(project_id=pid, name=f"dfd-{pid}")
    db.add(doc)
    db.flush()
    ver = DfdVersion(project_id=pid, document_id=doc.id, version_no=1, filename="d.json", file_type="json",
                     mime_type="application/json", size_bytes=1, sha256="0" * 64, storage_path="x",
                     approval_status="approved")
    db.add(ver)
    db.flush()
    for seq, src, dst, start in edges:
        db.add(DfdNavigationEdge(project_id=pid, version_id=ver.id, seq=seq, source_name=str(src), target_name=str(dst),
                                 source_screen_id=src, target_screen_id=dst, is_start=start, status="approved"))
    db.flush()


def test_kb_rule_is_idempotent_global_and_linked() -> None:
    with SessionLocal() as db:
        a = ensure_tc_seq_kb_rule(db)
        b = ensure_tc_seq_kb_rule(db)
        seed_global_knowledge(db)
        assert a.id == b.id and a.scope == "global" and a.project_id is None and a.approval_status == "verified"
        n = db.scalar(select(func.count()).select_from(KnowledgeRecord).where(KnowledgeRecord.seed_key == TC_SEQ_RULE_KEY))
        assert n == 1
        deps = json.loads(a.dependency_json)
        keys = {r["kb_key"] for r in deps["rules"]}
        assert "kb:permanent-rule:nav-path-001-self-contained-launch-path" in keys
        assert "kb:permanent-rule:error-navigation-same-screen" in keys
        assert deps["sequence_source_priority"] == ["Figma", "Approved DFD", "QA"]


def test_sequence_follows_figma_and_orders_cases_within_screen() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "TCSeq Figma Order")
        pid, ids = seed["pid"], seed["ids"]
        db.add_all(
            [
                _case(pid, "Z-HOME-NEG", ids["home"], GOOD_HOME_STEPS, title="Negative: invalid input on Home",
                      test_type="Additional"),
                _case(pid, "Z-HOME-UI", ids["home"], GOOD_HOME_STEPS, title="Verify UI presentation on Home",
                      test_type="UI Verification"),
                _case(pid, "A-LOGIN", ids["login"], "1. Launch", test_type="Screen Verification"),
                _case(pid, "M-ONB", ids["onb"], "1. Launch", test_type="Navigation"),
            ]
        )
        db.commit()
        apply_nav_path_rule(db, pid, regenerate_scripts=False)
        res = apply_sequence_rule(db, pid)
        assert res["sequence"]["entry_screen_id"] == ids["onb"] and res["sequence"]["provisional"] is False
        cases = sorted(db.scalars(select(TestCase).where(TestCase.project_id == pid)).all(), key=lambda c: c.sequence_index)
        # Screen order follows the launch tree (Onboarding → Login → Signup → Home); within Home: UI before negative.
        assert [c.case_id for c in cases] == ["M-ONB", "A-LOGIN", "Z-HOME-UI", "Z-HOME-NEG"]
        by = {c.case_id: c for c in cases}
        assert by["Z-HOME-UI"].sequence_status == "resolved"
        assert by["M-ONB"].sequence_source == SOURCE_QA  # launch screen came from the approved QA answer
        assert by["A-LOGIN"].sequence_source == SOURCE_QA  # Onboarding's branch order came from the QA answer
        assert by["Z-HOME-UI"].sequence_source == SOURCE_FIGMA  # single Figma connection from Signup
        meta = json.loads(by["Z-HOME-UI"].test_data)["metadata"]
        assert meta["tc_seq_path_screen_ids"] == [ids["onb"], ids["login"], ids["signup"], ids["home"]]
        assert case_rank(by["Z-HOME-UI"]) < case_rank(by["Z-HOME-NEG"])
        # Case IDs are never renumbered; re-running is idempotent.
        assert apply_sequence_rule(db, pid)["resequenced"] == 0


def test_independent_figma_branches_auto_order_without_qa() -> None:
    # Decided rule (2026-12-10): independent Figma/QA/DFD-sourced branches get a deterministic
    # name-priority order and never raise a branch-order QA question.
    with SessionLocal() as db:
        seed = _seed(db, "TCSeq Independent")
        pid, ids = seed["pid"], seed["ids"]
        _drop_order_answers(db, pid)
        db.add(_case(pid, "AMB-HOME", ids["home"], GOOD_HOME_STEPS))
        db.commit()
        res = apply_sequence_rule(db, pid)
        keys = {db.get(QAClarification, i).question_key for i in res["created_clarification_ids"]}
        assert not any(k.startswith("tc-seq:order:") for k in keys)
        tc = db.scalar(select(TestCase).where(TestCase.project_id == pid, TestCase.case_id == "AMB-HOME"))
        assert tc.sequence_status == "resolved"
        assert apply_sequence_rule(db, pid)["created_clarification_ids"] == []

def test_dfd_orders_branches_and_provides_launch_when_figma_does_not() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "TCSeq DFD Fallback", confirm_launch=False)
        pid, ids = seed["pid"], seed["ids"]
        _drop_order_answers(db, pid)
        # Approved DFD: start → Onboarding; Onboarding: Page 2 (seq 2) before Login (seq 3); Login: Error (4), Signup (5).
        _approved_dfd(db, pid, [(1, None, ids["onb"], True), (2, ids["onb"], ids["onb2"], False),
                                (3, ids["onb"], ids["login"], False), (4, ids["login"], ids["err"], False),
                                (5, ids["login"], ids["signup"], False)])
        db.add_all([_case(pid, "D-ERR", ids["err"], "1. x"), _case(pid, "D-ONB2", ids["onb2"], "1. x"),
                    _case(pid, "D-SIGNUP", ids["signup"], "1. x")])
        db.commit()
        ctx = build_sequence_context(db, pid)
        assert ctx["entry"]["source"] == "approved_dfd_start" and ctx["sequence"]["ambiguities"] == []
        apply_sequence_rule(db, pid)
        cases = sorted(db.scalars(select(TestCase).where(TestCase.project_id == pid)).all(), key=lambda c: c.sequence_index)
        assert [c.case_id for c in cases] == ["D-ONB2", "D-ERR", "D-SIGNUP"]
        assert {c.sequence_source for c in cases} == {SOURCE_DFD}
        assert all(c.sequence_status == "resolved" for c in cases)


def test_launch_unresolved_and_conflict_block_sequence() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "TCSeq Launch Missing", confirm_launch=False)
        pid, ids = seed["pid"], seed["ids"]
        db.add(_case(pid, "LM-HOME", ids["home"], GOOD_HOME_STEPS))
        db.add(QAClarification(project_id=pid, question_key=f"dfd:conflict:{ids['signup']}:{ids['home']}:{ids['err']}",
                               screen_id=ids["signup"], category="navigation", question="Conflict?", status="open"))
        db.commit()
        res = apply_sequence_rule(db, pid)
        f = next(x for x in res["failing"] if x["case_id"] == "LM-HOME")
        assert f["status"] == STATUS_BLOCKED and {"launch_screen", "figma_dfd_conflict"} <= set(f["gaps"])
        launch_q = db.scalar(select(QAClarification).where(QAClarification.project_id == pid,
                                                           QAClarification.question_key == LAUNCH_SCREEN_QUESTION_KEY))
        assert launch_q.id in f["blocking_clarification_ids"]
        assert res["sequence"]["provisional"] is True  # provisional order only, never reported as resolved


def test_every_element_listed_and_missing_locators_blocked_not_invented() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "TCSeq Elements")
        pid, ids = seed["pid"], seed["ids"]
        db.add_all(
            [
                Element(project_id=pid, screen_id=ids["home"], element_key="tid:home_root", name="Home root", type="frame",
                        figma_component_node="9:10"),
                Element(project_id=pid, screen_id=ids["home"], element_key="hero_image", name="Hero image", type="image",
                        figma_component_node="9:77"),
                Element(project_id=pid, screen_id=ids["login"], element_key="other", name="Other screen", type="text"),
            ]
        )
        tc = _case(pid, "EL-HOME", ids["home"], GOOD_HOME_STEPS, approval_status="approved", test_type="UI Verification")
        db.add(tc)
        db.commit()
        ctx = build_sequence_context(db, pid)
        v = validate_sequence_case(ctx, tc)
        assert v["status"] == STATUS_INCOMPLETE and "1 of 1 locator-supported element(s)" in v["missing"][0]

        res = apply_sequence_rule(db, pid, actor="tester")
        db.refresh(tc)
        assert res["element_verifications_added"] == 1 and "EL-HOME" in res["requires_reapproval_case_ids"]
        td = json.loads(tc.test_data)
        items = {m["element_key"]: m for m in td["tc_seq_element_verification"]}
        assert set(items) == {"tid:home_root"}  # UI-LOC-001: eligible locator-supported only; excluded stored in metadata
        assert items["tid:home_root"]["automation"] == "figma_locator" and items["tid:home_root"]["value"] == "tid:home_root"
        excluded = {m["element_key"]: m for m in td["metadata"]["excluded_elements_without_locator"]}
        assert "hero_image" in excluded and excluded["hero_image"]["automation"] == "excluded_no_locator"
        assert "[TC-SEQ-001] Verify 1 locator-supported elements of 'Screen/Home'" in tc.steps
        assert tc.approval_status == "draft" and td["metadata"]["approval_change_log"][-1]["kb_rule_key"] == TC_SEQ_RULE_KEY
        assert validate_sequence_case(build_sequence_context(db, pid), tc)["status"] == STATUS_COMPLETE

        # Script verifies the Figma-located element via SoftAssertionCollector; excluded elements are informational only.
        script = generate_script_for_case(db, tc)
        code = read_script_content(script)
        ast.parse(code)
        sem = json.loads(script.semantic_json)
        assert sem["tc_seq"]["status"] == STATUS_COMPLETE and sem["tc_seq"]["element_total"] == 1
        assert sem["tc_seq"]["elements_excluded_without_locator"] == 1
        assert sem["tc_seq"]["elements_blocked_for_automation"] == 0
        assert "BLOCKED FOR AUTOMATION" not in code
        assert "SoftAssertionCollector(" in code
        assert "hero_image" not in code.split("def test_", 1)[1]


def test_gates_at_approval_script_and_execution() -> None:
    client = TestClient(create_app())
    login_test_client(client)
    with SessionLocal() as db:
        seed = _seed(db, "TCSeq Gates")
        pid, ids = seed["pid"], seed["ids"]
        db.add(Element(project_id=pid, screen_id=ids["home"], element_key="tid:home_root", name="Home root", type="frame"))
        db.add_all([
            _case(pid, "G-OK", ids["home"], GOOD_HOME_STEPS, test_type="UI Verification"),
            _case(pid, "G-MISS", ids["home"], GOOD_HOME_STEPS, test_type="UI Verification"),
        ])
        db.commit()
        apply_sequence_rule(db, pid, case_ids=["G-OK"])

    r = client.post("/api/test-cases/approve", params={"project_id": pid}, json={"case_ids": ["G-OK", "G-MISS"]})
    body = r.json()
    assert body["case_ids"] == ["G-OK"]
    rej = body["nav_path_rejected"][0]
    assert rej["case_id"] == "G-MISS" and rej["rule"] == "TC-SEQ-001" and rej["nav_path_status"] == STATUS_INCOMPLETE
    assert any("not verified ('Home root')" in x for x in rej["reasons"]), rej["reasons"]

    lst = client.get("/api/test-cases", params={"project_id": pid}).json()["items"]
    assert [i["case_id"] for i in lst] == ["G-OK", "G-MISS"] and lst[0]["sequence_index"] == 1
    flt = client.get("/api/test-cases", params={"project_id": pid, "sequence_status": "blocked_by_qa"}).json()
    assert flt["total"] == 0
    one = client.get("/api/test-cases/G-MISS/sequence", params={"project_id": pid}).json()
    assert one["status"] == STATUS_INCOMPLETE and one["validation"]["element_total"] == 1
    assert client.get("/api/test-cases/sequence/audit", params={"project_id": pid}).json()["after"][STATUS_INCOMPLETE] == 1

    with SessionLocal() as db:
        cases = {c.case_id: c for c in db.scalars(select(TestCase).where(TestCase.project_id == pid)).all()}
        s_miss = generate_script_for_case(db, cases["G-MISS"])
        sem = json.loads(s_miss.semantic_json)
        assert sem["blocked"] is True and any(x.startswith("TC-SEQ-001") for x in sem["blocked_reasons"])
        assert compute_script_readiness(db, s_miss) == ScriptReadinessStatus.BLOCKED
        s_ok = generate_script_for_case(db, cases["G-OK"])
        assert json.loads(s_ok.semantic_json)["tc_seq"]["status"] == STATUS_COMPLETE
        assert compute_script_readiness(db, s_ok) != ScriptReadinessStatus.BLOCKED

        plan = build_execution_plan(db, pid, persist=False)
        entries = {c["case_id"]: c for j in plan["journeys"] for st in j["steps"]
                   for grp in st["execution_groups"].values() for c in grp}
        assert any(b.startswith("TC-SEQ-001") for b in entries["G-MISS"]["blockers"])
        assert not any(b.startswith("TC-SEQ-001") for b in entries["G-OK"]["blockers"])
        assert entries["G-OK"]["sequence_index"] == 1
        assert plan["summary"]["tc_seq_status_counts"] == {STATUS_COMPLETE: 1, STATUS_INCOMPLETE: 1}
        assert plan["journeys"][0]["steps"][0]["screen_id"] == ids["onb"]  # journeys start at the launch screen


def test_project_isolation() -> None:
    with SessionLocal() as db:
        a = _seed(db, "TCSeq Iso A")
        b = _seed(db, "TCSeq Iso B")
        db.add(Element(project_id=a["pid"], screen_id=a["ids"]["home"], element_key="tid:home_root", name="A root"))
        db.add(_case(a["pid"], "ISO-1", a["ids"]["home"], GOOD_HOME_STEPS))
        db.add(_case(b["pid"], "ISO-1", b["ids"]["home"], GOOD_HOME_STEPS))
        _drop_order_answers(db, b["pid"])
        db.commit()
        res_a = apply_sequence_rule(db, a["pid"])
        assert res_a["total_cases"] == 1 and res_a["created_clarification_ids"] == []
        tb = db.scalar(select(TestCase).where(TestCase.project_id == b["pid"], TestCase.case_id == "ISO-1"))
        assert tb.sequence_index is None and "tc_seq_element_verification" not in (tb.test_data or "")
        assert db.scalar(select(func.count()).select_from(QAClarification).where(
            QAClarification.project_id == b["pid"], QAClarification.question_key.like("tc-seq:%"))) == 0
        res_b = apply_sequence_rule(db, b["pid"])
        # Independent Figma branches are auto-ordered (decided rule): no branch-order question for project B either.
        assert res_b["created_clarification_ids"] == []
        ta = db.scalar(select(TestCase).where(TestCase.project_id == a["pid"], TestCase.case_id == "ISO-1"))
        assert ta.sequence_status == "resolved"


def test_generation_emits_sequence_and_element_verification() -> None:
    client = TestClient(create_app())
    login_test_client(client)
    with SessionLocal() as db:
        seed = _seed(db, "TCSeq Generate")
        pid, ids = seed["pid"], seed["ids"]
        for sid, key in ((ids["home"], "tid:home_root"), (ids["login"], "tid:login_root"), (ids["onb"], "tid:onboarding_root")):
            db.add(Element(project_id=pid, screen_id=sid, element_key=key, name=key, type="button"))
        db.commit()
    r = client.post("/api/test-cases/generate", params={"project_id": pid},
                    json={"dry_run": False, "screen_ids": [ids["home"], ids["login"], ids["onb"]],
                          "categories": ["navigation", "functional", "ui", "additional"]})
    assert r.status_code == 200, r.text
    assert r.json()["tc_seq"]["rule"] == "TC-SEQ-001"
    with SessionLocal() as db:
        cases = sorted(db.scalars(select(TestCase).where(TestCase.project_id == pid)).all(), key=lambda c: c.sequence_index)
        screens_in_order = list(dict.fromkeys(c.screen_id for c in cases))
        assert screens_in_order == [ids["onb"], ids["login"], ids["home"]]
        first_home = next(c for c in cases if c.screen_id == ids["home"])
        assert case_rank(first_home) == 0  # comprehensive UI case first within the screen
        serials = [c.serial_no for c in cases]
        assert serials == sorted(serials)  # inserted in sequence order
        # Full element verification lives in the screen's comprehensive UI case (suite_level_ui_case scope);
        # every UI case carries it, other cases of that screen delegate to it (AGENTS.md single-screen UI rule).
        ui_cases = [c for c in cases if case_rank(c) == 0]
        assert ui_cases and all("tc_seq_element_verification" in (c.test_data or "") for c in ui_cases)
        assert all("SoftAssertionCollector" in (c.steps or "") for c in ui_cases)


def test_edge_from_qa_answer_is_sequence_source_qa() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "TCSeq QA Edge")
        pid, ids = seed["pid"], seed["ids"]
        from app.models import Screen

        extra = Screen(project_id=pid, screen_code=f"x_{pid}", figma_node_id=f"{pid}:50", name="Screen/Extra")
        db.add(extra)
        db.flush()
        db.add(_edge(pid, f"qa.{pid}", ids["home"], extra.id, locator="tid:home_root", evidence="qa_clarification"))
        db.add(_case(pid, "QA-X", extra.id, "1. x"))
        db.commit()
        apply_sequence_rule(db, pid)
        tc = db.scalar(select(TestCase).where(TestCase.project_id == pid, TestCase.case_id == "QA-X"))
        assert tc.sequence_status == "resolved" and tc.sequence_source == SOURCE_QA
