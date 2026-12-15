"""Acceptance tests for permanent KB rule NAV-PATH-001 (self-contained launch-to-target navigation)."""
from __future__ import annotations

import ast
import json

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.database import SessionLocal
from app.main import create_app
from app.models import KnowledgeRecord, Locator, NavFlow, QAClarification, Screen, TestCase
from app.services.execution_plan_builder import build_execution_plan
from app.services.knowledge import NAV_PATH_RULE_KEY, RESOLUTION_SOURCE_KB_RULE, ensure_nav_path_kb_rule
from app.services.navigation_completeness import (
    LAUNCH_SCREEN_QUESTION_KEY,
    STATUS_BLOCKED,
    STATUS_COMPLETE,
    STATUS_INCOMPLETE,
    apply_nav_path_rule,
    build_nav_path_context,
    validate_case,
)
from app.services.projects import create_project
from app.services.script_generator import generate_script_for_case, read_script_content
from app.services.script_readiness import ScriptReadinessStatus, compute_script_readiness
from tests.conftest import login_test_client

GOOD_HOME_STEPS = (
    "Navigation:\n"
    "1. Initialize clean app state (clean_run_start)\n"
    "2. Launch the application\n"
    "3. Wait for and verify 'Screen/Onboarding' is displayed\n"
    "4. On 'Screen/Onboarding', tap 'tid:onboarding_skip_btn'\n"
    "5. Wait for and verify 'Screen/Login' is displayed\n"
    "6. On 'Screen/Login', tap 'tid:login_signup_link'\n"
    "7. Wait for and verify 'Screen/Signup' is displayed\n"
    "8. On 'Screen/Signup', tap 'tid:signup_later_btn'\n"
    "9. Wait for and verify 'Screen/Home' is displayed\n\n"
    "Execution:\n"
    "1. Verify 'tid:home_root' is visible"
)


def _loc(pid: int, sid: int, key: str, case_id: str, node: str) -> Locator:
    return Locator(
        project_id=pid,
        case_id=case_id,
        screen_id=sid,
        element_key=key,
        platform="android",
        strategy="ACCESSIBILITY_ID",
        value=key,
        verification_status="figma_extracted",
        source="figma_extract",
        figma_element_node_id=node,
        provenance_status="figma_authoritative",
    )


def _edge(pid: int, key: str, src: int, dst: int, *, locator: str | None, evidence: str = "figma_reaction") -> NavFlow:
    trigger = {"type": "ON_CLICK", "locatorId": locator} if locator else {"type": None, "label": None}
    return NavFlow(
        project_id=pid,
        flow_key=key,
        from_screen_id=src,
        to_screen_id=dst,
        steps_json=json.dumps({"kind": "resolved_edge", "evidence": evidence, "trigger": trigger}),
    )


def approve_branch_order(db, pid: int, parent: int, order: list[int]) -> QAClarification:
    """QA-approved TC-SEQ-001 branch order (Figma defines the connections, not the sibling order)."""
    q = QAClarification(
        project_id=pid,
        question_key=f"tc-seq:order:{parent}",
        screen_id=parent,
        category="navigation",
        question="Branch order?",
        status="approved",
        answer=",".join(str(i) for i in order),
        answer_meta_json=json.dumps({"order": order}),
    )
    db.add(q)
    return q


def _seed(db, name: str, *, confirm_launch: bool = True) -> dict:
    pid = create_project(db, name=name, activate=False).id
    names = {
        "onb": "Screen/Onboarding",
        "onb2": "State/Onboarding Page 2",
        "login": "Screen/Login",
        "err": "State/Login Error",
        "signup": "Screen/Signup",
        "home": "Screen/Home",
    }
    s = {}
    for i, (k, n) in enumerate(names.items(), start=1):
        s[k] = Screen(project_id=pid, screen_code=f"{k}_{pid}", figma_node_id=f"{pid}:{i}", name=n)
        db.add(s[k])
    db.flush()
    ids = {k: v.id for k, v in s.items()}
    fig = f"FIGMA-{pid}"
    db.add_all(
        [
            _loc(pid, ids["onb"], "tid:onboarding_root", fig + "-1", "9:1"),
            _loc(pid, ids["onb"], "tid:onboarding_skip_btn", fig + "-1", "9:2"),
            _loc(pid, ids["onb2"], "tid:onboarding_root", fig + "-2", "9:3"),
            _loc(pid, ids["login"], "tid:login_root", fig + "-3", "9:4"),
            _loc(pid, ids["login"], "tid:login_signup_link", fig + "-3", "9:5"),
            _loc(pid, ids["login"], "tid:login_submit_btn", fig + "-3", "9:6"),
            _loc(pid, ids["err"], "tid:login_root", fig + "-4", "9:7"),
            _loc(pid, ids["signup"], "tid:signup_root", fig + "-5", "9:8"),
            _loc(pid, ids["signup"], "tid:signup_later_btn", fig + "-5", "9:9"),
            _loc(pid, ids["home"], "tid:home_root", fig + "-6", "9:10"),
            _loc(pid, ids["home"], "tid:home_root", "NP-HOME", "9:10"),
        ]
    )
    db.add_all(
        [
            _edge(pid, f"e1.{pid}", ids["onb"], ids["login"], locator="tid:onboarding_skip_btn"),
            _edge(pid, f"e2.{pid}", ids["login"], ids["signup"], locator="tid:login_signup_link"),
            _edge(pid, f"e3.{pid}", ids["signup"], ids["home"], locator="tid:signup_later_btn"),
            _edge(pid, f"e4.{pid}", ids["login"], ids["err"], locator="tid:login_submit_btn"),
            _edge(pid, f"e5.{pid}", ids["onb"], ids["onb2"], locator=None, evidence="documentation_map_row"),
            _edge(pid, f"e6.{pid}", ids["err"], ids["err"], locator="tid:login_submit_btn", evidence="approved_kb_rule"),
        ]
    )
    swipe_q = QAClarification(
        project_id=pid,
        question_key="behavior:onboarding:1",
        screen_id=ids["onb"],
        category="navigation",
        question="On 'Screen/Onboarding', does onboarding advance via swipe or Next? Confirm swipe direction.",
        status="open",
    )
    db.add(swipe_q)
    approve_branch_order(db, pid, ids["onb"], [ids["login"], ids["onb2"]])
    approve_branch_order(db, pid, ids["login"], [ids["signup"], ids["err"]])
    if confirm_launch:
        db.add(
            QAClarification(
                project_id=pid,
                question_key=LAUNCH_SCREEN_QUESTION_KEY,
                category="navigation",
                question="Launch screen?",
                status="approved",
                answer="Screen/Onboarding",
                answer_meta_json=json.dumps({"to_screen_id": ids["onb"]}),
            )
        )
    db.flush()
    return {"pid": pid, "ids": ids, "swipe_q": swipe_q.id}


def _case(pid: int, case_id: str, sid: int, steps: str, **kw) -> TestCase:
    return TestCase(
        project_id=pid,
        case_id=case_id,
        screen_id=sid,
        title=kw.pop("title", f"Verify {case_id}"),
        test_type=kw.pop("test_type", "Screen Verification"),
        steps=steps,
        expected_result=kw.pop("expected_result", "Screen is displayed"),
        approval_status=kw.pop("approval_status", "draft"),
        **kw,
    )


def test_kb_entry_idempotent_global_verified() -> None:
    with SessionLocal() as db:
        a = ensure_nav_path_kb_rule(db)
        b = ensure_nav_path_kb_rule(db)
        assert a.id == b.id
        n = db.scalar(select(func.count()).select_from(KnowledgeRecord).where(KnowledgeRecord.seed_key == NAV_PATH_RULE_KEY))
        assert n == 1
        assert a.scope == "global" and a.project_id is None and a.approval_status == "verified"
        assert "NAV-PATH-001" in a.title


def test_validator_statuses() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "NavPath Validator")
        pid, ids = seed["pid"], seed["ids"]
        good = _case(pid, "NP-HOME", ids["home"], GOOD_HOME_STEPS)
        missing_mid = _case(pid, "NP-MID", ids["home"], GOOD_HOME_STEPS.replace("6. On 'Screen/Login', tap 'tid:login_signup_link'\n", ""))
        generic = _case(pid, "NP-GEN", ids["home"], "1. Initialize clean app state\n2. Launch app\n3. Navigate to Home\n4. Verify 'Screen/Home'")
        no_launch = _case(pid, "NP-NOL", ids["onb"], "1. Verify 'Screen/Onboarding' is displayed")
        swipe = _case(pid, "NP-SWIPE", ids["onb2"], "1. Initialize clean app state\n2. Launch app")
        err = _case(
            pid,
            "NP-ERR",
            ids["err"],
            "1. Initialize clean app state\n2. Launch app",
            test_type="Additional",
            test_data=json.dumps({"metadata": {"same_screen_on_error": True}}),
        )
        db.add_all([good, missing_mid, generic, no_launch, swipe, err])
        db.flush()
        ctx = build_nav_path_context(db, pid)
        assert ctx["entry"]["source"] == "qa_clarification"

        v = validate_case(ctx, good)
        assert v["status"] == STATUS_COMPLETE, v["missing"]
        assert len(v["path_flow_ids"]) == 3

        v = validate_case(ctx, missing_mid)
        assert v["status"] == STATUS_INCOMPLETE
        assert any("tid:login_signup_link" in m for m in v["missing"])

        v = validate_case(ctx, generic)
        assert v["status"] == STATUS_INCOMPLETE and v["generic_steps"] == ["Navigate to Home"]

        v = validate_case(ctx, no_launch)
        assert v["status"] == STATUS_INCOMPLETE
        assert "Step 1 must be clean-state app initialization" in v["missing"]
        assert "App launch step missing" in v["missing"]

        v = validate_case(ctx, swipe)
        assert v["status"] == STATUS_BLOCKED
        assert seed["swipe_q"] in v["blocking_clarification_ids"]
        assert v["blocking_gaps"][0]["gap"] == "edge_action"

        v = validate_case(ctx, err)
        assert v["status"] == STATUS_INCOMPLETE
        assert any("stays on the source screen" in m for m in v["missing"])
        db.rollback()


def test_apply_corrects_logs_reapproval_and_isolates_projects() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "NavPath Apply A")
        other = _seed(db, "NavPath Apply B")
        pid, ids = seed["pid"], seed["ids"]
        db.add_all(
            [
                _case(
                    pid,
                    "NP-ERR",
                    ids["err"],
                    "Navigation:\n1. Launch app\n2. Open screen State/Login Error\n\nExecution:\n1. Tap 'tid:login_submit_btn'",
                    test_type="Additional",
                    approval_status="approved",
                    approved_by="qa@x",
                    expected_result="Error is shown",
                    test_data=json.dumps({"metadata": {"same_screen_on_error": True}}),
                ),
                _case(pid, "NP-SWIPE", ids["onb2"], "1. Navigate to Onboarding 2", approval_status="approved"),
                _case(other["pid"], "NP-ERR", other["ids"]["err"], "1. Navigate to error", approval_status="approved"),
            ]
        )
        db.commit()
        q_before = db.scalar(select(func.count()).select_from(QAClarification).where(QAClarification.project_id == pid))

        res = apply_nav_path_rule(db, pid, actor="tester")
        assert res["corrected_case_ids"] == ["NP-ERR"]
        assert res["requires_reapproval_case_ids"] == ["NP-ERR"]
        assert res["after"][STATUS_COMPLETE] == 1 and res["after"][STATUS_BLOCKED] == 1
        assert res["created_clarification_ids"] == []  # swipe gap already has an open QA question
        assert db.scalar(select(func.count()).select_from(QAClarification).where(QAClarification.project_id == pid)) == q_before

        tc = db.scalar(select(TestCase).where(TestCase.project_id == pid, TestCase.case_id == "NP-ERR"))
        assert tc.approval_status == "draft"
        meta = json.loads(tc.test_data)["metadata"]
        assert meta["requires_reapproval"] is True
        assert meta["approval_change_log"][-1]["previous_approved_by"] == "qa@x"
        assert tc.steps.startswith("Navigation:\n1. Initialize clean app state")
        assert "tap 'tid:login_submit_btn'" in tc.steps and "Open screen" not in tc.steps
        assert RESOLUTION_SOURCE_KB_RULE in tc.expected_result
        blocked = db.scalar(select(TestCase).where(TestCase.project_id == pid, TestCase.case_id == "NP-SWIPE"))
        assert blocked.approval_status == "approved"
        assert json.loads(blocked.test_data)["metadata"]["nav_path_status"] == STATUS_BLOCKED

        untouched = db.scalar(select(TestCase).where(TestCase.project_id == other["pid"], TestCase.case_id == "NP-ERR"))
        assert untouched.steps == "1. Navigate to error" and untouched.approval_status == "approved"

        again = apply_nav_path_rule(db, pid, actor="tester")
        assert again["corrected_case_ids"] == [] and again["after"] == res["after"]


def test_launch_screen_unresolved_creates_single_clarification() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "NavPath NoLaunch", confirm_launch=False)
        pid, ids = seed["pid"], seed["ids"]
        db.add(_case(pid, "NP-HOME", ids["home"], GOOD_HOME_STEPS))
        db.commit()
        res = apply_nav_path_rule(db, pid)
        assert res["after"][STATUS_BLOCKED] == 1
        assert len(res["created_clarification_ids"]) == 1
        q = db.get(QAClarification, res["created_clarification_ids"][0])
        assert q.question_key == LAUNCH_SCREEN_QUESTION_KEY and q.status == "open"
        assert apply_nav_path_rule(db, pid)["created_clarification_ids"] == []


def test_approval_script_and_execution_gates() -> None:
    client = TestClient(create_app())
    login_test_client(client)
    with SessionLocal() as db:
        seed = _seed(db, "NavPath Gates")
        pid, ids = seed["pid"], seed["ids"]
        db.add_all(
            [
                _case(pid, "NP-HOME", ids["home"], GOOD_HOME_STEPS),
                _case(pid, "NP-GEN", ids["home"], "1. Navigate to Home"),
                _case(pid, "NP-SWIPE", ids["onb2"], "1. Initialize clean app state\n2. Launch app"),
            ]
        )
        db.commit()

    r = client.post("/api/test-cases/approve", params={"project_id": pid}, json={"case_ids": ["NP-HOME", "NP-GEN", "NP-SWIPE"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["case_ids"] == ["NP-HOME"]
    rejected = {x["case_id"]: x for x in body["nav_path_rejected"]}
    assert set(rejected) == {"NP-GEN", "NP-SWIPE"} and body["nav_path_warnings"] == []
    assert rejected["NP-SWIPE"]["nav_path_status"] == STATUS_BLOCKED
    assert "no Figma action — answer and approve QA-" in rejected["NP-SWIPE"]["reasons"][0]

    r2 = client.post(
        "/api/test-cases/approve",
        params={"project_id": pid},
        json={"case_ids": ["NP-SWIPE", "NP-GEN"], "admin_override_nav_path": True},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["case_ids"] == ["NP-SWIPE"]
    assert [x["case_id"] for x in r2.json()["nav_path_warnings"]] == ["NP-SWIPE"]
    assert [x["case_id"] for x in r2.json()["nav_path_rejected"]] == ["NP-GEN"]

    audit = client.get("/api/test-cases/nav-path/audit", params={"project_id": pid})
    assert audit.status_code == 200 and audit.json()["after"] == {STATUS_COMPLETE: 1, STATUS_INCOMPLETE: 1, STATUS_BLOCKED: 1}
    one = client.get("/api/test-cases/NP-SWIPE/nav-path", params={"project_id": pid})
    assert one.status_code == 200 and one.json()["status"] == STATUS_BLOCKED

    with SessionLocal() as db:
        cases = {c.case_id: c for c in db.scalars(select(TestCase).where(TestCase.project_id == pid)).all()}
        s_ok = generate_script_for_case(db, cases["NP-HOME"])
        code = read_script_content(s_ok)
        ast.parse(code)
        assert "run_navigation_path(driver, NAV_PATH)" in code and "tid:signup_later_btn" in code
        assert json.loads(s_ok.semantic_json)["nav_path"]["status"] == STATUS_COMPLETE
        assert compute_script_readiness(db, s_ok) == ScriptReadinessStatus.READY_FOR_EXECUTION  # Ready without prior device run; Runtime Verified still requires pass

        s_blk = generate_script_for_case(db, cases["NP-SWIPE"])
        sem = json.loads(s_blk.semantic_json)
        assert sem["blocked"] is True and "NAV-PATH-001" in sem["blocked_reasons"][0]
        assert "pytest.skip" in read_script_content(s_blk) and "NAV_PATH =" not in read_script_content(s_blk)
        assert compute_script_readiness(db, s_blk) == ScriptReadinessStatus.BLOCKED

        s_gen = generate_script_for_case(db, cases["NP-GEN"])
        assert json.loads(s_gen.semantic_json)["nav_path"]["draft_only"] is True
        assert compute_script_readiness(db, s_gen) == ScriptReadinessStatus.BLOCKED

        plan = build_execution_plan(db, pid, persist=False)
        by_case = {c["case_id"]: c for lst in [plan["blocked_cases"]] for c in lst}
        assert any("NAV-PATH-001" in b for b in by_case["NP-SWIPE"]["blockers"])
        assert any("NAV-PATH-001" in b for b in by_case["NP-GEN"]["blockers"])
        assert "NP-HOME" not in by_case  # Design Ready: runtime locator verification is diagnostic only, never a plan blocker
        assert plan["summary"]["nav_path_status_counts"] == {STATUS_COMPLETE: 1, STATUS_INCOMPLETE: 1, STATUS_BLOCKED: 1}


def test_dfd_conditional_edge_requires_test_data() -> None:
    with SessionLocal() as db:
        seed = _seed(db, "NavPath DFD Condition")
        pid, ids = seed["pid"], seed["ids"]
        e3 = db.scalar(select(NavFlow).where(NavFlow.project_id == pid, NavFlow.flow_key == f"e3.{pid}"))
        payload = json.loads(e3.steps_json)
        payload.update({"evidence": "approved_dfd", "condition": "after entering valid credentials — QA-provided test data"})
        e3.steps_json = json.dumps(payload)
        db.add(_case(pid, "NP-HOME", ids["home"], GOOD_HOME_STEPS))
        db.commit()
        ctx = build_nav_path_context(db, pid)
        case = db.scalar(select(TestCase).where(TestCase.project_id == pid, TestCase.case_id == "NP-HOME"))
        v = validate_case(ctx, case)
        assert v["status"] == STATUS_COMPLETE
        tap = next(s for s in v["expected_path_steps"] if s.get("locator_key") == "tid:signup_later_btn")
        assert tap["requires_test_data"] is True and "valid credentials" in tap["text"]
        script = generate_script_for_case(db, case)
        sem = json.loads(script.semantic_json)
        assert any("test data" in r for r in sem["blocked_reasons"])
        assert compute_script_readiness(db, script) == ScriptReadinessStatus.BLOCKED
