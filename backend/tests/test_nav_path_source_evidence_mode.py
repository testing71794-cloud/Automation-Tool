"""NAV-PATH-001 evidence-mode awareness for source-only projects."""
from __future__ import annotations

import json

from sqlalchemy import select

from app.database import SessionLocal
from app.models import NavFlow, Project, Screen
from app.services.navigation_completeness import (
    EVIDENCE_MODE_DESIGN,
    EVIDENCE_MODE_SOURCE,
    build_nav_path_context,
    detect_project_evidence_mode,
    resolve_entry_screen,
)
from app.services.projects import create_project


def test_detect_source_vs_design_mode():
    with SessionLocal() as db:
        design = create_project(db, name="Nav Mode Design Probe", figma_file_key="Abc123Key", activate=False)
        source = create_project(db, name="Nav Mode Source Probe", activate=False)
        db.add(
            Screen(
                project_id=source.id,
                screen_code="dashboard",
                figma_node_id="src:demo:dashboard",
                name="Home",
            )
        )
        db.commit()
        assert detect_project_evidence_mode(db, design.id) == EVIDENCE_MODE_DESIGN
        assert detect_project_evidence_mode(db, source.id) == EVIDENCE_MODE_SOURCE


def test_source_launch_edge_resolves_entry_without_figma():
    with SessionLocal() as db:
        project = create_project(db, name="Nav Source Launch Probe", activate=False)
        entry = Screen(
            project_id=project.id,
            screen_code="app_entry",
            figma_node_id="src:demo:app_entry",
            name="App Entry",
        )
        home = Screen(
            project_id=project.id,
            screen_code="dashboard",
            figma_node_id="src:demo:dashboard",
            name="Home / Dashboard",
        )
        db.add_all([entry, home])
        db.flush()
        db.add(
            NavFlow(
                project_id=project.id,
                flow_key="source.nav.app_entry->dashboard.0",
                from_screen_id=entry.id,
                to_screen_id=home.id,
                steps_json=json.dumps(
                    {
                        "kind": "source_extracted_edge",
                        "evidence": "source_code",
                        "trigger": "launch",
                        "resolution_status": "extracted_awaiting_qa",
                    }
                ),
            )
        )
        db.commit()
        ctx = build_nav_path_context(db, project.id)
        assert ctx["evidence_mode"] == EVIDENCE_MODE_SOURCE
        assert ctx["entry"]["screen_id"] == home.id
        assert ctx["entry"]["source"] == "source_code_launch"
        # Design projects still require Figma/QA when no start point exists.
        design = create_project(db, name="Nav Design Unresolved Probe", figma_file_key="DesignKey99", activate=False)
        db.add(
            Screen(
                project_id=design.id,
                screen_code="ON_01",
                figma_node_id="1:1",
                name="Splash",
            )
        )
        db.commit()
        dctx = build_nav_path_context(db, design.id)
        assert dctx["evidence_mode"] == EVIDENCE_MODE_DESIGN
        assert dctx["entry"]["source"] == "unresolved"


def test_source_chrome_navigation_reachable_without_figma_edge():
    """Tab-bar chrome is present after launch; NAV-PATH must not invent edges or block as unreachable."""
    from app.models import Element, Locator, TestCase
    from app.services.navigation_completeness import (
        STATUS_COMPLETE,
        map_source_checklist_case_screens,
        resolve_launch_path,
        validate_case,
    )
    from app.services.test_case_sequence import build_sequence_context, element_manifest

    with SessionLocal() as db:
        project = create_project(db, name="Nav Source Chrome Probe", activate=False)
        entry = Screen(
            project_id=project.id,
            screen_code="app_entry",
            figma_node_id="src:demo:app_entry",
            name="App Entry",
            module_name="Demo",
        )
        home = Screen(
            project_id=project.id,
            screen_code="dashboard",
            figma_node_id="src:demo:dashboard",
            name="Home / Dashboard",
            module_name="Home",
        )
        nav = Screen(
            project_id=project.id,
            screen_code="navigation",
            figma_node_id="src:demo:navigation",
            name="Navigation",
            module_name="Navigation",
        )
        db.add_all([entry, home, nav])
        db.flush()
        db.add(
            NavFlow(
                project_id=project.id,
                flow_key="source.nav.app_entry->dashboard.0",
                from_screen_id=entry.id,
                to_screen_id=home.id,
                steps_json=json.dumps(
                    {
                        "kind": "source_extracted_edge",
                        "evidence": "source_code",
                        "trigger": "launch",
                        "resolution_status": "extracted_awaiting_qa",
                    }
                ),
            )
        )
        el = Element(
            project_id=project.id,
            screen_id=nav.id,
            element_key="navigation_main_tab_dashboard",
            name="navigation_main_tab_dashboard",
            type="tab",
            figma_component_node="src:demo:navigation:navigation_main_tab_dashboard",
        )
        db.add(el)
        db.flush()
        db.add(
            Locator(
                project_id=project.id,
                case_id="AUTO-UI-CHROME-01",
                screen_id=nav.id,
                element_key="navigation_main_tab_dashboard",
                platform="android",
                strategy="ID",
                value="navigation_main_tab_dashboard",
                source="developer_provided",
                verification_status="developer_provided",
                provenance_status="developer_provided",
                figma_element_node_id="src:demo:navigation:navigation_main_tab_dashboard",
            )
        )
        tc = TestCase(
            project_id=project.id,
            case_id="AUTO-UI-CHROME-01",
            title="Verify consolidated UI elements on Navigation",
            module="Unclassified",
            screen_id=home.id,  # wrong remap: dashboard instead of navigation
            approval_status="draft",
            android_status="pending",
            ios_status="pending",
            steps=(
                "1. Initialize clean app state (clean_run_start: terminate the app and clear app data)\n"
                "2. Launch the application\n"
                "3. Synchronize on target screen 'Home / Dashboard'\n"
                "4. [TC-SEQ-001] Verify navigation_main_tab_dashboard"
            ),
            test_data=json.dumps(
                {
                    "category": "ui",
                    "assertions": [
                        {
                            "automation_id": "navigation_main_tab_dashboard",
                            "locator_key": "navigation_main_tab_dashboard",
                            "mandatory": True,
                            "soft_assertion": True,
                        }
                    ],
                    "tc_seq_element_verification": [
                        {
                            "element_id": el.id,
                            "element_key": "navigation_main_tab_dashboard",
                            "locator_key": "navigation_main_tab_dashboard",
                            "value": "navigation_main_tab_dashboard",
                            "automation": "developer_locator",
                        }
                    ],
                }
            ),
        )
        db.add(tc)
        db.commit()

        mapped = map_source_checklist_case_screens(db, project.id)
        db.commit()
        assert mapped["restored_chrome"] >= 1
        assert mapped["modules_fixed"] >= 1
        db.refresh(tc)
        assert tc.screen_id == nav.id
        assert tc.module == "Navigation"

        ctx = build_nav_path_context(db, project.id)
        assert resolve_launch_path(ctx, nav.id) == []
        v = validate_case(ctx, tc)
        assert v["status"] == STATUS_COMPLETE
        assert v["path_screen_ids"] == [home.id]
        steps = v["expected_path_steps"]
        assert any(s.get("kind") == "sync_target" and s.get("screen_id") == home.id for s in steps)
        assert any(s.get("kind") == "sync_target" and s.get("screen_id") == nav.id for s in steps)

        seq_ctx = build_sequence_context(db, project.id)
        assert nav.id in seq_ctx["sequence"]["screens"]
        # Element manifest must be the 1 navigation tab, not dashboard widgets.
        manifest = element_manifest(seq_ctx, tc.screen_id)
        assert len(manifest) == 1
        assert manifest[0]["locator_key"] == "navigation_main_tab_dashboard"
