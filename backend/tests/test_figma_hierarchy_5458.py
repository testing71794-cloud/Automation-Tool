"""End-to-end regression tests for Generic Hierarchical Figma Extraction (5458:34133).

Validates:
- Module board container excluded as screen (retained as module metadata only)
- Individual flow sections detected in exact visual order from Section Header text
- Hidden/obsolete frames excluded
- Screen card wrappers unwrapped (Screen Name -> canonical name, Notes -> design_notes, viewport -> elements)
- Exact Dev Mode Automation IDs mapped to their individual screens (0 false same-screen duplicates)
- Safe reconciliation of previously misclassified container screens without losing approved test cases
- Idempotent reimport (0 duplicate screens/elements/locators)
- Hierarchy API, Automation ID review & feedback API, CSV export, and PostgreSQL DDL compatibility
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.database import SessionLocal
from app.migrations import compile_postgresql_ddl
from app.models import Element, Locator, Project, QAClarification, Screen, TestCase
from app.services.figma_api_parse import normalize_figma_rest_file
from app.services.figma_hierarchy import (
    apply_automation_id_feedback,
    build_automation_id_review,
    build_project_hierarchy,
    export_automation_id_review_csv,
)
from app.services.figma_ingest import ingest_figma_export

REAL_5458_SNAPSHOT = Path(
    r"d:\NEW AUTOMATED PORTAL\data\figma\test-demo-application\figma_raw_cgBnvJNuds4wpbCVXfkWMC_node_5458-34133_b9b1697282761f6f.selected.json"
)


def _make_card(
    node_id: str,
    wrapper_name: str,
    card_title: str,
    x: float,
    y: float,
    *,
    automation_ids: list[tuple[str, str]],
    notes: str = "Spec note for screen",
    visible: bool = True,
) -> dict:
    children = [
        {
            "id": f"{node_id}-title",
            "name": "Screen Name",
            "type": "TEXT",
            "characters": card_title,
            "visible": True,
            "absoluteBoundingBox": {"x": x, "y": y, "width": 375, "height": 30},
        },
        {
            "id": f"{node_id}-viewport",
            "name": "Screen",
            "type": "FRAME",
            "visible": True,
            "absoluteBoundingBox": {"x": x, "y": y + 40, "width": 375, "height": 812},
            "children": [
                {
                    "id": f"{node_id}-el-{i}",
                    "name": el_name,
                    "type": "INSTANCE",
                    "visible": True,
                    "annotations": [{"label": f"Automation ID: {aid}"}],
                    "absoluteBoundingBox": {"x": x + 16, "y": y + 100 + i * 60, "width": 343, "height": 48},
                    "children": [],
                }
                for i, (el_name, aid) in enumerate(automation_ids)
            ],
        },
        {
            "id": f"{node_id}-notes",
            "name": "Notes",
            "type": "TEXT",
            "characters": notes,
            "visible": True,
            "absoluteBoundingBox": {"x": x, "y": y + 870, "width": 375, "height": 80},
        },
    ]
    return {
        "id": node_id,
        "name": wrapper_name,
        "type": "INSTANCE",
        "visible": visible,
        "absoluteBoundingBox": {"x": x, "y": y, "width": 375, "height": 960},
        "children": children,
    }


def _make_flow_section(
    node_id: str,
    layer_name: str,
    prefix: str,
    title: str,
    release: str,
    y: float,
    cards: list[dict],
) -> dict:
    return {
        "id": node_id,
        "name": layer_name,
        "type": "FRAME",
        "visible": True,
        "absoluteBoundingBox": {"x": 0, "y": y, "width": 4000, "height": 1200},
        "children": [
            {
                "id": f"{node_id}-hdr",
                "name": "Section Header",
                "type": "INSTANCE",
                "visible": True,
                "absoluteBoundingBox": {"x": 0, "y": y, "width": 4000, "height": 120},
                "children": [
                    {
                        "id": f"{node_id}-hdr-p",
                        "name": "Num",
                        "type": "TEXT",
                        "characters": prefix,
                        "visible": True,
                        "absoluteBoundingBox": {"x": 10, "y": y + 10, "width": 60, "height": 40},
                    },
                    {
                        "id": f"{node_id}-hdr-t",
                        "name": "Title",
                        "type": "TEXT",
                        "characters": title,
                        "visible": True,
                        "absoluteBoundingBox": {"x": 80, "y": y + 10, "width": 400, "height": 40},
                    },
                    {
                        "id": f"{node_id}-hdr-r",
                        "name": "Release",
                        "type": "TEXT",
                        "characters": release,
                        "visible": True,
                        "absoluteBoundingBox": {"x": 10, "y": y + 60, "width": 300, "height": 30},
                    },
                ],
            },
            {
                "id": f"{node_id}-content",
                "name": "Content",
                "type": "FRAME",
                "visible": True,
                "absoluteBoundingBox": {"x": 0, "y": y + 150, "width": 4000, "height": 1000},
                "children": cards,
            },
        ],
    }


def _synthetic_module_board_payload() -> dict:
    flow_sense = _make_flow_section(
        "100:1",
        "ON_02_CopyPastedName",
        "06",
        "Sense",
        "Aug 11, 2026",
        500,
        [
            _make_card(
                "101:1",
                "ON_06A_Splash Screen (Sense)",
                "ON_06A_Splash Screen (Sense)",
                0,
                650,
                automation_ids=[("Logo", "launch_splash_logo_sense")],
            ),
            _make_card(
                "101:2",
                "ON_06B_Onboarding Step 1 (Sense)",
                "ON_06B_Onboarding Step 1 (Sense)",
                500,
                650,
                automation_ids=[
                    ("Progress", "onboarding_progress_indicator"),
                    ("Get Started", "onboarding_btn_get_started"),
                ],
            ),
            # Hidden obsolete frame must be excluded
            _make_card(
                "101:99",
                "ON_01A_Obsolete Splash",
                "ON_01A_Obsolete Splash",
                1000,
                650,
                automation_ids=[("Old Logo", "obsolete_logo")],
                visible=False,
            ),
        ],
    )
    flow_login = _make_flow_section(
        "200:1",
        "ON_02_CopyPastedName",
        "03",
        "Log In",
        "Delivery 4 | Sep 5, 2025",
        2000,
        [
            # Deliberately copy-pasted wrapper name with true Screen Name text
            _make_card(
                "201:1",
                "ON_03A_Log In Options (iOS)",
                "ON_03B_Log In Options (Android)",
                0,
                2150,
                automation_ids=[
                    ("Email Button", "auth_login_btn_email"),
                    ("Progress", "onboarding_progress_indicator"),  # Legitimate cross-screen reuse
                ],
            ),
        ],
    )
    return {
        "name": "Test App Figma",
        "version": "1",
        "document": {
            "id": "0:0",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "0:1",
                    "name": "Ready for Dev",
                    "type": "CANVAS",
                    "children": [
                        {
                            "id": "5458:34133",
                            "name": "[ON] Onboarding",
                            "type": "FRAME",
                            "visible": True,
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 5400, "height": 5000},
                            "children": [
                                {
                                    "id": "5458:34134",
                                    "name": "Section Header",
                                    "type": "FRAME",
                                    "visible": True,
                                    "absoluteBoundingBox": {"x": 0, "y": 0, "width": 5000, "height": 400},
                                    "children": [
                                        {
                                            "id": "5458:34135",
                                            "name": "Module Title",
                                            "type": "TEXT",
                                            "characters": "[ON] Onboarding",
                                            "visible": True,
                                            "absoluteBoundingBox": {"x": 20, "y": 20, "width": 800, "height": 100},
                                        }
                                    ],
                                },
                                flow_sense,
                                flow_login,
                            ],
                        }
                    ],
                }
            ],
        },
    }


def test_generic_hierarchy_reconciliation_idempotency_and_review(tmp_path: Path) -> None:
    payload = _synthetic_module_board_payload()
    parsed = normalize_figma_rest_file(payload, file_key="TESTKEY")
    summary = parsed["applicationFlow"]["summary"]

    assert summary["moduleCount"] == 1
    assert summary["flowCount"] == 2
    assert summary["screenCount"] == 3
    assert summary["hiddenExcludedCount"] == 1
    assert summary["duplicateIdCount"] == 0
    assert summary["sharedAcrossScreensIdCount"] == 1

    screens = parsed["analysis"]["screens"]
    assert [s["name"] for s in screens] == [
        "ON_06A_Splash Screen (Sense)",
        "ON_06B_Onboarding Step 1 (Sense)",
        "ON_03B_Log In Options (Android)",
    ]
    assert all(s["moduleName"] == "[ON] Onboarding" for s in screens)
    assert [s["flowName"] for s in screens] == ["06 – Sense", "06 – Sense", "03 – Log In"]
    assert all(s["designNotes"] == "Spec note for screen" for s in screens)

    # Save fixture to temp file and test full DB reconciliation + idempotency
    raw_file = tmp_path / "figma_board.json"
    raw_file.write_text(json.dumps(payload), encoding="utf-8")

    db = SessionLocal()
    try:
        proj = Project(name="Hierarchy Test Project", slug="hierarchy-test-proj")
        db.add(proj)
        db.commit()
        db.refresh(proj)

        # Simulate previously misclassified flattened container screen 5458:34133 with an approved case
        bad_screen = Screen(
            project_id=proj.id,
            screen_code="ON_BOARD",
            figma_node_id="5458:34133",
            name="[ON] Onboarding",
        )
        db.add(bad_screen)
        db.flush()
        db.add(
            Element(
                project_id=proj.id,
                screen_id=bad_screen.id,
                element_key="stale_el",
                name="Stale",
            )
        )
        db.add(
            TestCase(
                project_id=proj.id,
                case_id="TC-APPROVED-001",
                screen_id=bad_screen.id,
                title="Approved Case on Container",
                approval_status="approved",
                scope="in_scope",
            )
        )
        db.commit()

        # First ingest: reconciles container screen cleanly and creates 3 real screens
        res1 = ingest_figma_export(db, proj.id, project_slug=proj.slug, path=raw_file, seed_nav_flows=True)
        assert res1["screens_upserted"] == 3
        assert len(res1["reconciled_containers"]) == 1
        assert res1["reconciled_containers"][0]["figma_node_id"] == "5458:34133"

        # Approved test case preserved and flagged for review (never deleted!)
        preserved_tc = db.scalar(
            select(TestCase).where(TestCase.project_id == proj.id, TestCase.case_id == "TC-APPROVED-001")
        )
        assert preserved_tc is not None
        assert preserved_tc.approval_status == "approved"
        assert preserved_tc.scope == "needs_revalidation"

        active_screens = list(db.scalars(select(Screen).where(Screen.project_id == proj.id)).all())
        assert len(active_screens) == 3
        assert all(s.figma_node_id != "5458:34133" for s in active_screens)

        # Second ingest (idempotent reimport): 0 duplicate screens, elements, or locators
        elems_before = len(list(db.scalars(select(Element).where(Element.project_id == proj.id)).all()))
        locs_before = len(list(db.scalars(select(Locator).where(Locator.project_id == proj.id)).all()))
        res2 = ingest_figma_export(db, proj.id, project_slug=proj.slug, path=raw_file, seed_nav_flows=True)
        assert res2["screens_upserted"] == 3
        assert len(list(db.scalars(select(Screen).where(Screen.project_id == proj.id)).all())) == 3
        assert len(list(db.scalars(select(Element).where(Element.project_id == proj.id)).all())) == elems_before
        assert len(list(db.scalars(select(Locator).where(Locator.project_id == proj.id)).all())) == locs_before

        # Verify hierarchy service
        hier = build_project_hierarchy(db, proj.id)
        assert hier["summary"]["module_count"] == 1
        assert hier["summary"]["flow_count"] == 2
        assert hier["summary"]["screen_count"] == 3
        assert [f["flow_name"] for f in hier["modules"][0]["flows"]] == ["06 – Sense", "03 – Log In"]

        # Verify Automation ID review + feedback + CSV export
        review = build_automation_id_review(db, proj.id, platform="android")
        assert review["summary"]["total"] == 5
        assert review["summary"]["same_screen_duplicates"] == 0
        assert review["summary"]["shared_across_screens"] == 1
        assert review["summary"]["runtime_verified"] == 0

        loc_ids = [r["locator_id"] for r in review["items"]]
        fb = apply_automation_id_feedback(
            db,
            proj.id,
            [
                {"locator_id": loc_ids[0], "decision": "approved"},
                {
                    "locator_id": loc_ids[1],
                    "decision": "change_requested",
                    "replacement_id": "onboarding_indicator_v2",
                    "notes": "Align with Android build",
                },
                {
                    "locator_id": loc_ids[2],
                    "decision": "needs_clarification",
                    "notes": "Confirm ID with dev",
                    "create_clarification": True,
                },
            ],
            actor="qa@test.local",
        )
        assert fb["updated"] == 3
        assert fb["clarifications_created"] == 1
        assert not fb["errors"]

        review_after = build_automation_id_review(db, proj.id, platform="android")
        assert review_after["summary"]["approved"] == 1
        assert review_after["summary"]["change_requested"] == 1
        assert review_after["summary"]["needs_clarification"] == 1
        assert review_after["summary"]["runtime_verified"] == 0  # Still never falsely runtime verified

        csv_out = export_automation_id_review_csv(db, proj.id, platform="android")
        assert "onboarding_indicator_v2" in csv_out
        assert "launch_splash_logo_sense" in csv_out

        qa_rows = list(db.scalars(select(QAClarification).where(QAClarification.project_id == proj.id)).all())
        assert len(qa_rows) == 1
    finally:
        db.close()


@pytest.mark.skipif(not REAL_5458_SNAPSHOT.is_file(), reason="Real 5458:34133 snapshot not present")
def test_real_5458_snapshot_regression() -> None:
    payload = json.loads(REAL_5458_SNAPSHOT.read_text(encoding="utf-8"))
    parsed = normalize_figma_rest_file(payload, file_key="cgBnvJNuds4wpbCVXfkWMC")
    summary = parsed["applicationFlow"]["summary"]
    modules = parsed["analysis"]["hierarchy"]["modules"]
    screens = parsed["analysis"]["screens"]

    assert summary["moduleCount"] == 1
    assert summary["flowCount"] == 5
    assert summary["screenCount"] == 30
    assert summary["hiddenExcludedCount"] == 4
    assert summary["duplicateIdCount"] == 0
    assert summary["prototypeReactionCount"] == 0

    assert modules[0]["moduleName"] == "[ON] Onboarding"
    assert [f["flowName"] for f in modules[0]["flows"]] == [
        "06 – Sense",
        "02 – Sign Up",
        "03 – Log In",
        "04 – Forgot Password",
        "05 – Errors",
    ]
    assert [f["screenCount"] for f in modules[0]["flows"]] == [5, 7, 6, 4, 8]
    # Exact Automation IDs from Dev Mode annotations
    total_auto_ids = sum(1 for s in screens for el in s.get("components") or [] if el.get("automationId"))
    assert total_auto_ids == 173
    # Card wrapper Screen Name resolved correctly for 21334:86861
    android_login = next(s for s in screens if s["id"] == "21334:86861")
    assert android_login["name"] == "ON_03B_Log In Options (Android)"


def test_postgresql_ddl_compatible_with_hierarchy_schema() -> None:
    stmts = compile_postgresql_ddl()
    joined = "\n".join(stmts)
    assert "module_name" in joined
    assert "flow_order" in joined
    assert "review_replacement_id" in joined
    assert "ix_screens_project_hierarchy" in joined


def test_deterministic_workbook_reconciliation_and_api_upload(tmp_path: Path) -> None:
    import io
    import openpyxl
    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.services.figma_hierarchy import (
        parse_automation_id_workbook,
        reconcile_automation_ids_with_workbook,
        reconciliation_report_to_csv,
    )
    from tests.conftest import login_test_client

    payload = _synthetic_module_board_payload()
    raw_file = tmp_path / "board_reconcile.json"
    raw_file.write_text(json.dumps(payload), encoding="utf-8")

    with SessionLocal() as db:
        proj = Project(name="Reconcile Proj", slug="reconcile-proj")
        db.add(proj)
        db.commit()
        db.refresh(proj)
        pid = proj.id
        ingest_figma_export(db, pid, project_slug=proj.slug, path=raw_file, seed_nav_flows=False)

        # Build Excel workbook:
        # - Exact match on ON_06A (1 ID) & ON_03B (2 IDs, including cross-screen reused onboarding_progress_indicator)
        # - Missing ID on ON_06B (expects missing onboarding_link_terms alongside 2 present IDs)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Automation IDs"
        ws.append(["Screen name", "Testable element", "Automation ID", "Dev Repsonse"])
        ws.append(["ON_06A_Splash Screen (Sense)", "Logo", "launch_splash_logo_sense", ""])
        ws.append(["ON_06B_Onboarding Step 1 (Sense)", "Progress", "onboarding_progress_indicator", ""])
        ws.append(["ON_06B_Onboarding Step 1 (Sense)", "Get Started", "onboarding_btn_get_started", ""])
        ws.append(["ON_06B_Onboarding Step 1 (Sense)", "Terms Link", "onboarding_link_terms", ""])
        ws.append(["ON_03B_Log In Options (Android)", "Email Btn", "auth_login_btn_email", ""])
        ws.append(["ON_03B_Log In Options (Android)", "Progress", "onboarding_progress_indicator", ""])
        buf = io.BytesIO()
        wb.save(buf)
        xlsx_bytes = buf.getvalue()

        parsed_rows = parse_automation_id_workbook(xlsx_bytes, "ref.xlsm")
        assert len(parsed_rows) == 6
        report = reconcile_automation_ids_with_workbook(db, pid, parsed_rows, platform="android")

        # Never globally deduplicates onboarding_progress_indicator (counts both occurrences)
        assert report["summary"]["expected_occurrences"] == 6
        assert report["summary"]["fetched_occurrences"] == 5
        assert report["summary"]["matched_occurrences"] == 5
        assert report["summary"]["missing_count"] == 1
        assert report["summary"]["extra_count"] == 0
        assert report["summary"]["legitimate_reused_id_count"] == 1
        assert report["summary"]["same_screen_duplicate_count"] == 0

        on06b = next(r for r in report["screens"] if r["screen_name"] == "ON_06B_Onboarding Step 1 (Sense)")
        assert on06b["status"] == "missing_in_figma"
        assert [m["automation_id"] for m in on06b["missing_ids"]] == ["onboarding_link_terms"]

        csv_text = reconciliation_report_to_csv(report)
        assert "onboarding_link_terms" in csv_text

    client = TestClient(create_app())
    login_test_client(client)
    resp = client.post(
        f"/api/locators/automation-id-review/reconcile?project_id={pid}&platform=android",
        files={"file": ("ref.xlsm", xlsx_bytes, "application/vnd.ms-excel")},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["summary"]["matched_occurrences"] == 5
