"""Regression tests for GET /api/test-cases, GET /api/locators filtering/pagination, and script eligibility on approval."""

from __future__ import annotations

import json
import uuid
from io import BytesIO

from openpyxl import load_workbook

from app.api.routes import export_test_cases_excel, list_locators, list_test_cases
from app.database import Base, SessionLocal, engine, init_db
from app.models import GeneratedScript, Locator, Project, QAClarification, Screen, TestCase
from app.services.navigation_completeness import LAUNCH_SCREEN_QUESTION_KEY
from app.services.script_generator import is_case_manual_only
from app.services.test_generator import approve_test_cases


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()


def _project(db, name: str) -> Project:
    p = Project(name=f"{name}-{uuid.uuid4().hex[:6]}", slug=f"{name.lower()}-{uuid.uuid4().hex[:6]}")
    db.add(p)
    db.flush()
    return p


def test_test_cases_summary_filters_pagination_and_isolation() -> None:
    with SessionLocal() as db:
        p = _project(db, "TCFilter")
        other = _project(db, "TCOther")

        sc1 = Screen(
            project_id=p.id,
            screen_code="ON_06A",
            name="Splash Screen (Sense)",
            module_name="[ON] Onboarding",
            flow_name="06 – Sense",
            flow_order=1,
            figma_node_id="10:1",
        )
        sc2 = Screen(
            project_id=p.id,
            screen_code="ON_02A",
            name="Sign Up With Email",
            module_name="[ON] Onboarding",
            flow_name="02 – Sign Up",
            flow_order=2,
            figma_node_id="10:2",
        )
        db.add_all([sc1, sc2])
        db.flush()

        for idx in range(1, 61):
            if idx <= 55:
                ap = "approved"
            elif idx <= 58:
                ap = "draft"
            else:
                ap = "rejected"

            mod = "Splash" if idx <= 20 else ("Sign Up" if idx <= 45 else "Login")
            sc_id = sc1.id if idx <= 20 else sc2.id
            tag = "Manual" if idx % 10 == 0 else "Automatable"
            seq_status = None if idx == 60 else ("blocked_missing_nav" if idx == 59 else "ordered")
            has_script = idx in (1, 2)

            db.add(
                TestCase(
                    project_id=p.id,
                    screen_id=sc_id,
                    case_id=f"TC-FLT-{idx:03d}",
                    title=f"Case {idx:03d} for {mod}",
                    module=mod,
                    approval_status=ap,
                    automation_tag=tag,
                    sequence_index=idx,
                    sequence_status=seq_status,
                    has_script=has_script,
                )
            )

        db.add(
            GeneratedScript(
                project_id=p.id,
                case_id="TC-FLT-001",
                platform="android",
                script_kind="pytest",
                file_path="scripts/tc_flt_001.py",
                content_hash="h1",
            )
        )
        db.add(
            GeneratedScript(
                project_id=p.id,
                case_id="TC-FLT-002",
                platform="android",
                script_kind="pytest",
                file_path="scripts/tc_flt_002.py",
                content_hash="h2",
            )
        )

        # Sibling project cases must stay isolated from summary and items
        for j in range(1, 6):
            db.add(
                TestCase(
                    project_id=other.id,
                    case_id=f"OTHER-{j:03d}",
                    title="Other draft",
                    module="OtherMod",
                    approval_status="draft",
                    automation_tag="Automatable",
                    sequence_index=j,
                )
            )
        db.commit()

        # 1. Multi-page full listing (page_size=25 -> 3 pages: 25, 25, 10)
        p1 = list_test_cases(page=1, page_size=25, project=p, db=db)
        p2 = list_test_cases(page=2, page_size=25, project=p, db=db)
        p3 = list_test_cases(page=3, page_size=25, project=p, db=db)
        assert p1["total"] == 60
        assert len(p1["items"]) == 25
        assert len(p2["items"]) == 25
        assert len(p3["items"]) == 10
        all_ids = [r["case_id"] for r in (*p1["items"], *p2["items"], *p3["items"])]
        assert len(set(all_ids)) == 60
        assert all_ids[0] == "TC-FLT-001" and all_ids[-1] == "TC-FLT-060"
        export = export_test_cases_excel(
            case_ids=None, figma_flow="02 – Sign Up", approval_status="approved",
            automation_eligible=True, project=p, db=db,
        )
        sheet = load_workbook(BytesIO(export.body), read_only=True).active
        exported_ids = [row[0] for row in sheet.iter_rows(min_row=2, values_only=True)]
        matching = list_test_cases(
            figma_flow="02 – Sign Up", approval_status="approved", automation_eligible=True,
            page=1, page_size=50, project=p, db=db,
        )
        assert len(exported_ids) > 25
        assert exported_ids == [row["case_id"] for row in matching["items"]]

        # Project-wide summary never reflects sibling project and lists Figma flows in flow_order
        assert p1["summary"]["total"] == 60
        assert p1["summary"]["approved"] == 55
        assert p1["summary"]["draft"] == 3
        assert p1["summary"]["rejected"] == 2
        assert p1["summary"]["with_scripts"] == 2
        assert p1["summary"]["modules_count"] == 3
        assert p1["summary"]["figma_flows"] == ["06 – Sense", "02 – Sign Up"]
        # Approved cases exclude idx 10,20,30,40,50 (Manual) -> 50 automatable_approved
        assert p1["summary"]["automatable_approved"] == 50

        # 2. Approval filter happens BEFORE pagination while summary remains project-wide
        drafts = list_test_cases(approval_status="draft", page=1, page_size=25, project=p, db=db)
        assert drafts["total"] == 3
        assert [r["case_id"] for r in drafts["items"]] == ["TC-FLT-056", "TC-FLT-057", "TC-FLT-058"]
        assert drafts["summary"]["total"] == 60
        assert drafts["summary"]["approved"] == 55
        assert drafts["summary"]["draft"] == 3

        # Zero-match filter must report total=0 and items=[] without hiding project summary
        zero_drafts = list_test_cases(approval_status="draft", module="Splash", page=1, page_size=25, project=p, db=db)
        assert zero_drafts["total"] == 0
        assert zero_drafts["items"] == []
        assert zero_drafts["summary"]["total"] == 60

        # 3. Figma flow filter & metadata enrichment
        sense_cases = list_test_cases(figma_flow="06 – Sense", page=1, page_size=50, project=p, db=db)
        assert sense_cases["total"] == 20
        assert all(r["figma_flow_name"] == "06 – Sense" for r in sense_cases["items"])
        assert all(r["figma_module_name"] == "[ON] Onboarding" for r in sense_cases["items"])

        # 4. Combined filters: approved + Sign Up + automation_eligible + q
        elig_signup = list_test_cases(
            approval_status="approved",
            module="Sign Up",
            automation_eligible=True,
            page=1,
            page_size=50,
            project=p,
            db=db,
        )
        # Sign Up is idx 21..45 (25 total, all approved; idx 30 and 40 are Manual -> 23 eligible)
        assert elig_signup["total"] == 23
        assert all(not r["is_manual_only"] for r in elig_signup["items"])

        manual_only = list_test_cases(automation_eligible=False, page=1, page_size=50, project=p, db=db)
        assert manual_only["total"] == 7  # six explicit Manual cases plus one rejected case, which is not automation eligible
        rejected = next(row for row in manual_only["items"] if row["case_id"] == "TC-FLT-059")
        assert rejected["approval_status"] == "rejected"

        # Historical revisions may be queried for audit, but never for automation.
        historical_id = "TC-FLT-HIST-001"
        db.add(
            TestCase(
                project_id=p.id,
                case_id=historical_id,
                title="Superseded historical case",
                module="Sign Up",
                approval_status="approved",
                automation_tag="Automatable",
                automation_readiness="superseded|TC-GEN-UNIV-001",
                test_data=json.dumps({"metadata": {"superseded_by_rule": "TC-GEN-UNIV-001"}}),
            )
        )
        db.commit()
        historical = list_test_cases(
            lifecycle="all", automation_eligible=True, page=1, page_size=100,
            project=p, db=db,
        )
        assert historical_id not in {row["case_id"] for row in historical["items"]}
        assert historical["total"] == 53  # rejected TC-FLT-059 and superseded history are both excluded

        # 5. Sequence status unsequenced & has_script filters
        unseq = list_test_cases(sequence_status="unsequenced", page=1, page_size=50, project=p, db=db)
        assert [r["case_id"] for r in unseq["items"]] == ["TC-FLT-060"]

        scripted = list_test_cases(has_script=True, page=1, page_size=50, project=p, db=db)
        assert [r["case_id"] for r in scripted["items"]] == ["TC-FLT-001", "TC-FLT-002"]


def test_locators_server_side_screen_filter_and_approve_eligibility_refresh() -> None:
    with SessionLocal() as db:
        p = _project(db, "LocAndAppr")
        sc1 = Screen(project_id=p.id, screen_code="ON_03A", name="Log In", figma_node_id="20:1")
        sc2 = Screen(project_id=p.id, screen_code="ON_04A", name="Forgot Password", figma_node_id="20:2")
        db.add_all([sc1, sc2])
        db.flush()

        db.add(
            QAClarification(
                project_id=p.id,
                question_key=LAUNCH_SCREEN_QUESTION_KEY,
                category="navigation",
                question="Launch screen?",
                status="approved",
                answer="Log In",
                answer_meta_json=json.dumps({"to_screen_id": sc1.id}),
            )
        )

        tc = TestCase(
            project_id=p.id,
            screen_id=sc1.id,
            case_id="TC-ELIG-001",
            title="Verify Log In submit button",
            module="Login",
            approval_status="draft",
            automation_tag="Manual",
            sequence_index=7,
            steps="1. Clean app state and launch app to ON_03A Log In\n2. Verify ON_03A Log In screen\n3. Tap auth_login_btn_submit",
            expected_result="Submits login form",
        )
        db.add(tc)
        db.flush()

        db.add_all(
            [
                Locator(
                    project_id=p.id,
                    screen_id=sc1.id,
                    case_id="TC-ELIG-001",
                    element_key="auth_login_btn_submit",
                    platform="android",
                    strategy="ACCESSIBILITY_ID",
                    value="auth_login_btn_submit",
                    source="figma_extracted",
                    verification_status="figma_extracted",
                    provenance_status="figma_extracted",
                ),
                Locator(
                    project_id=p.id,
                    screen_id=sc2.id,
                    case_id="TC-OTHER",
                    element_key="auth_fp_btn_send",
                    platform="android",
                    strategy="ACCESSIBILITY_ID",
                    value="auth_fp_btn_send",
                    source="figma_extracted",
                    verification_status="figma_extracted",
                    provenance_status="figma_extracted",
                ),
                Locator(
                    project_id=p.id,
                    screen_id=None,
                    case_id="TC-UNLINKED",
                    element_key="loose_btn",
                    platform="android",
                    strategy="ACCESSIBILITY_ID",
                    value="loose_btn",
                    source="figma_extracted",
                    verification_status="figma_extracted",
                    provenance_status="figma_extracted",
                ),
            ]
        )
        db.commit()

        # Server-side screen_id filter on /api/locators runs before total/pagination
        by_sc1 = list_locators(platform="android", screen_id=str(sc1.id), page=1, page_size=50, project=p, db=db)
        assert by_sc1["total"] == 1
        assert by_sc1["items"][0]["element_key"] == "auth_login_btn_submit"
        assert {o["id"] for o in by_sc1["screen_options"]} == {str(sc1.id), str(sc2.id)}
        assert by_sc1["has_unlinked_screens"] is True

        unlinked = list_locators(platform="android", screen_id="unlinked", page=1, page_size=50, project=p, db=db)
        assert unlinked["total"] == 1
        assert unlinked["items"][0]["element_key"] == "loose_btn"

        # Approving a draft case refreshes automation_tag when Figma locators exist, preserving identity & sequence
        res = approve_test_cases(db, p.id, case_ids=["TC-ELIG-001"], status="approved", user_email="qa@test")
        assert res["updated"] == 1
        db.refresh(tc)
        assert tc.approval_status == "approved"
        assert tc.automation_tag == "Automatable"
        assert tc.sequence_index == 7
        assert tc.module == "Login"
        assert is_case_manual_only(tc) is False
