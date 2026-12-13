"""Unit tests for generic Excel developer locator reconciliation & screen-alias resolution."""
from __future__ import annotations

import io
from openpyxl import Workbook
from sqlalchemy import select

from app.database import SessionLocal
from app.models import Element, Locator, Project, Screen
from app.services.excel_locator_reconcile import reconcile_excel_locators


def _make_xlsx(rows: list[tuple[str, str, str]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Automation IDs"
    ws.append(["Screen name", "Testable element", "Automation ID", "Dev Response"])
    for r in rows:
        ws.append([r[0], r[1], r[2], ""])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_excel_reconcile_alias_repeated_ids_and_provenance() -> None:
    with SessionLocal() as db:
        proj = Project(name="Excel Reconcile Unit", slug="excel-reconcile-unit", is_active=False)
        db.add(proj)
        db.flush()

        s1 = Screen(project_id=proj.id, screen_code="ON_06B", name="ON_06B_Onboarding Step 1 (Sense)", figma_node_id="1:1")
        s2 = Screen(project_id=proj.id, screen_code="ON_06C", name="ON_06C_Onboarding Step 2 (Sense)", figma_node_id="1:2")
        s3 = Screen(project_id=proj.id, screen_code="ON_06E", name="ON_06E_Onboarding Step 4 (Sense)", figma_node_id="1:3")
        db.add_all([s1, s2, s3])
        db.flush()

        # Elements on ON_06C (Step 2) so alias 'MS_07C_Onboarding Step 2 Modified' resolves by title + content
        db.add_all([
            Element(project_id=proj.id, screen_id=s2.id, element_key="el_feat", name="Feature", type="text",
                    expected_copy="AI Editing & Generation", figma_component_node="I1:2;10"),
            Element(project_id=proj.id, screen_id=s2.id, element_key="el_desc", name="Description", type="text",
                    expected_copy="With powerful AI tools", figma_component_node="I1:2;11"),
            Element(project_id=proj.id, screen_id=s2.id, element_key="el_swipe", name="Description", type="text",
                    expected_copy="Swipe to continue.", figma_component_node="I1:2;12"),
            Element(project_id=proj.id, screen_id=s3.id, element_key="el_terms", name="Disclaimer", type="text",
                    expected_copy="By continuing, you agree to our Terms & Conditions", figma_component_node="I1:3;20"),
        ])
        # Existing Figma-authoritative locator on Step 1 + conflicting Figma locator on Step 4
        db.add_all([
            Locator(
                project_id=proj.id, screen_id=s1.id, element_key="onboarding_progress_indicator",
                platform="android", strategy="ID", value="onboarding_progress_indicator",
                source="figma_extract", provenance_status="figma_authoritative", verification_status="figma_extracted",
                figma_screen_node_id="1:1",
            ),
            Locator(
                project_id=proj.id, screen_id=s3.id, element_key="onboarding_btn_get_started",
                platform="android", strategy="ID", value="figma_get_started_btn",
                source="figma_extract", provenance_status="figma_authoritative", verification_status="figma_extracted",
                figma_screen_node_id="1:3",
            ),
        ])
        db.commit()

        xl = _make_xlsx([
            # Repeated ID across Step 1 (existing Figma) and Step 2 (aliased screen)
            ("ON_06B_Onboarding Step 1 (Sense)", "Progress indicator", "onboarding_progress_indicator"),
            ("MS_07C_Onboarding Step 2 Modified", "AI Editing & Enhancement heading", "onboarding_step_2_title"),
            ("MS_07C_Onboarding Step 2 Modified", "Progress indicator", "onboarding_progress_indicator"),
            ("MS_07C_Onboarding Step 2 Modified", "Swipe to continue hint", "onboarding_swipe_hint"),
            # Missing on matched screen
            ("ON_06E_Onboarding Step 4 (Sense)", "Terms & Conditions link", "onboarding_link_terms"),
            # Conflicting with existing Figma-authoritative locator
            ("ON_06E_Onboarding Step 4 (Sense)", "Get Started button", "onboarding_btn_get_started"),
            # Unresolved screen (not in Figma)
            ("ZZ_99Z_Nonexistent Screen", "Mystery button", "mystery_btn"),
        ])

        res = reconcile_excel_locators(
            db, proj.id, file_bytes=xl, filename="test.xlsm",
            platforms=("android",), apply=True, update_cases_and_scripts=False, actor="test",
        )
        assert res["totals"]["source_mappings"] == 7
        assert res["totals"]["matched_existing"] == 1
        assert res["totals"]["inserted_developer_provided"] == 4
        assert res["totals"]["conflicting"] == 1
        assert res["totals"]["unresolved"] == 1

        # Verify repeated ID preserved on both s1 (figma_authoritative) and s2 (developer_provided)
        s1_loc = db.scalar(select(Locator).where(Locator.project_id == proj.id, Locator.screen_id == s1.id, Locator.value == "onboarding_progress_indicator"))
        s2_loc = db.scalar(select(Locator).where(Locator.project_id == proj.id, Locator.screen_id == s2.id, Locator.value == "onboarding_progress_indicator"))
        assert s1_loc is not None and s1_loc.provenance_status == "figma_authoritative"
        assert s2_loc is not None and s2_loc.source == "developer_provided" and s2_loc.provenance_status == "developer_provided"

        # Verify ON_06E got onboarding_link_terms as developer_provided and preserved Figma's conflicting value
        terms = db.scalar(select(Locator).where(Locator.project_id == proj.id, Locator.screen_id == s3.id, Locator.value == "onboarding_link_terms"))
        assert terms is not None and terms.source == "developer_provided" and terms.figma_element_node_id == "I1:3;20"
        figma_btn = db.scalar(select(Locator).where(Locator.project_id == proj.id, Locator.screen_id == s3.id, Locator.element_key == "onboarding_btn_get_started"))
        assert figma_btn is not None and figma_btn.value == "figma_get_started_btn"
