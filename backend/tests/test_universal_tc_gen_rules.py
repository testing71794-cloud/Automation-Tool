"""Universal regression validation for TC-GEN-UNIV-001 across 3 structurally different apps.

App 1: Form & Authentication (multi-platform Android/iOS, confirmed min/max constraint,
       raw 'Form Field' layer resolution from Automation IDs, corrupted DFD edge detection).
App 2: Multi-Step Transactional (Cart -> Checkout -> Payment, condition-aware routing
       refusing error-edge intermediates, confirmed numeric range constraint, idempotency).
App 3: Hardware & Permission-Dependent (Permission prompt, Bluetooth Pairing, Connected state,
       hardware-blocked Manual Only feasibility, Excel export).

Zero AI tokens, zero live Figma calls, zero physical device runs.
"""
from __future__ import annotations

import json
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Element, Locator, NavFlow, Project, Screen, TestCase
from app.services.knowledge import TC_GEN_UNIV_RULE_KEY, ensure_universal_tc_gen_kb_rule
from app.services.test_case_export import write_test_cases_workbook
from app.services.test_coverage_inventory import _shortest_path
from app.services.test_generator import (
    DEFAULT_INSERT_LIMIT,
    _select_destination_state_indicator,
    approve_test_cases,
    build_additional_candidate,
    generate_test_cases,
)
from app.services.universal_tc_rules import (
    FEASIBILITY_AUTOMATABLE,
    FEASIBILITY_MANUAL,
    FEASIBILITY_PARTIAL,
    RULE_ID,
    audit_navigation_edge_conflicts,
    parse_confirmed_constraints,
    reconcile_legacy_generated_cases,
    validate_coverage_quality,
    validate_mandatory_case_structure,
)


def _fresh_db(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'univ_test.db'}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _seed_auth_app(db):
    """App Type 1: Form & Authentication."""
    proj = Project(slug="authguard-app", name="AuthGuard Mobile")
    db.add(proj)
    db.flush()

    login_and = Screen(
        project_id=proj.id,
        screen_code="AG_01_AND",
        figma_node_id="1:1",
        name="Login (Android)",
        flow_order=1,
        screen_order=1,
        design_notes="Password minimum length 8 characters maximum length 32 characters",
    )
    login_ios = Screen(project_id=proj.id, screen_code="AG_01_IOS", figma_node_id="1:2", name="Login (iOS)", flow_order=1, screen_order=2)
    catalog = Screen(project_id=proj.id, screen_code="AG_02", figma_node_id="1:3", name="Account Home", flow_order=2, screen_order=1)
    err_scr = Screen(project_id=proj.id, screen_code="AG_03", figma_node_id="1:4", name="Login - Invalid Password", flow_order=3, screen_order=1)
    db.add_all([login_and, login_ios, catalog, err_scr])
    db.flush()

    # Raw Figma layer name "Form Field" must resolve to "Email" / "Password" via Automation ID!
    elems_and = [
        Element(project_id=proj.id, screen_id=login_and.id, element_key="email_input", name="Form Field", type="input", expected_copy="Enter email"),
        Element(project_id=proj.id, screen_id=login_and.id, element_key="password_input", name="Form Field", type="input", expected_copy="Password minimum 8 characters"),
        Element(project_id=proj.id, screen_id=login_and.id, element_key="sign_in_btn", name="Sign In", type="button", expected_copy="Sign In"),
        Element(project_id=proj.id, screen_id=login_and.id, element_key="status_time", name="9:41", type="text", expected_copy="9:41"),
        Element(project_id=proj.id, screen_id=login_and.id, element_key="bg_rect", name="Background", type="rectangle"),
    ]
    elems_ios = [
        Element(project_id=proj.id, screen_id=login_ios.id, element_key="ios_email_input", name="Email Address", type="input"),
        Element(project_id=proj.id, screen_id=login_ios.id, element_key="ios_signin_btn", name="Sign In", type="button"),
    ]
    # 36 meaningful elements to verify zero truncation cap
    elems_cat = [
        Element(project_id=proj.id, screen_id=catalog.id, element_key=f"card_{i}", name=f"Card {i}", type="text", expected_copy=f"Item {i}")
        for i in range(1, 37)
    ]
    elems_cat.append(Element(project_id=proj.id, screen_id=catalog.id, element_key="search_input", name="Search", type="input"))
    db.add_all(elems_and + elems_ios + elems_cat)
    db.flush()

    for el, val in [
        (elems_and[0], "auth_login_input_email"),
        (elems_and[1], "auth_login_input_password"),
        (elems_and[2], "auth_login_btn_submit"),
    ]:
        el.figma_component_node = f"node:{el.id}"
        db.add(
            Locator(
                project_id=proj.id,
                screen_id=login_and.id,
                element_key=el.element_key,
                strategy="id",
                value=val,
                source="figma_extract",
                verification_status="figma_extracted",
                figma_element_node_id=el.figma_component_node,
                platform="android",
            )
        )

    db.add(
        NavFlow(
            project_id=proj.id,
            flow_key="ag:login_to_home",
            from_screen_id=login_and.id,
            to_screen_id=catalog.id,
            steps_json=json.dumps({"evidence": "figma_reaction", "trigger": {"type": "ON_CLICK", "name": "Sign In", "locatorId": "auth_login_btn_submit"}}),
        )
    )
    # Intentionally corrupted DFD edge to test universal conflict detector!
    db.add(
        NavFlow(
            project_id=proj.id,
            flow_key="ag:corrupt_pos_to_err",
            from_screen_id=login_and.id,
            to_screen_id=err_scr.id,
            steps_json=json.dumps({"evidence": "approved_dfd", "trigger": {"type": "DFD_ACTION", "label": "Correct password"}}),
        )
    )
    db.commit()
    return proj, login_and, login_ios, catalog, err_scr


def _seed_transactional_app(db):
    """App Type 2: Multi-Step Transactional."""
    proj = Project(slug="payflow-tx", name="PayFlow Checkout")
    db.add(proj)
    db.flush()

    cart = Screen(project_id=proj.id, screen_code="PF_01", figma_node_id="2:1", name="Shopping Cart", flow_order=1, screen_order=1)
    checkout = Screen(project_id=proj.id, screen_code="PF_02", figma_node_id="2:2", name="Payment Amount", flow_order=2, screen_order=1)
    confirm = Screen(project_id=proj.id, screen_code="PF_03", figma_node_id="2:3", name="Order Confirmation", flow_order=3, screen_order=1)
    db.add_all([cart, checkout, confirm])
    db.flush()

    db.add_all([
        Element(project_id=proj.id, screen_id=cart.id, element_key="subtotal_lbl", name="Subtotal", type="text", expected_copy="$50.00"),
        Element(project_id=proj.id, screen_id=cart.id, element_key="checkout_btn", name="Proceed to Checkout", type="button"),
        Element(project_id=proj.id, screen_id=checkout.id, element_key="amount_input", name="Payment Amount", type="input", expected_copy="Range 1 to 10000"),
        Element(project_id=proj.id, screen_id=checkout.id, element_key="pay_btn", name="Pay Now", type="button"),
        Element(project_id=proj.id, screen_id=confirm.id, element_key="order_id_lbl", name="Order Confirmed", type="text", expected_copy="Thank you"),
    ])
    db.add_all([
        NavFlow(
            project_id=proj.id,
            flow_key="pf:cart_to_checkout",
            from_screen_id=cart.id,
            to_screen_id=checkout.id,
            steps_json=json.dumps({"evidence": "approved_dfd", "trigger": {"type": "ON_CLICK", "name": "Proceed to Checkout"}}),
        ),
        NavFlow(
            project_id=proj.id,
            flow_key="pf:checkout_to_confirm",
            from_screen_id=checkout.id,
            to_screen_id=confirm.id,
            steps_json=json.dumps({"evidence": "approved_dfd", "trigger": {"type": "ON_CLICK", "name": "Pay Now"}}),
        ),
    ])
    db.commit()
    return proj, cart, checkout, confirm


def _seed_hardware_permission_app(db):
    """App Type 3: Hardware & Permission-Dependent."""
    proj = Project(slug="scansync-hw", name="ScanSync Hardware")
    db.add(proj)
    db.flush()

    perm = Screen(project_id=proj.id, screen_code="SS_01", figma_node_id="3:1", name="Bluetooth Permission", flow_order=1, screen_order=1)
    pair = Screen(project_id=proj.id, screen_code="SS_02", figma_node_id="3:2", name="Pair Printer Setup", flow_order=2, screen_order=1)
    db.add_all([perm, pair])
    db.flush()

    db.add_all([
        Element(project_id=proj.id, screen_id=perm.id, element_key="allow_btn", name="Allow Bluetooth", type="button"),
        Element(project_id=proj.id, screen_id=perm.id, element_key="deny_btn", name="Don't Allow", type="button"),
        Element(project_id=proj.id, screen_id=pair.id, element_key="scan_btn", name="Scan Devices", type="button"),
    ])
    db.add(
        NavFlow(
            project_id=proj.id,
            flow_key="ss:perm_to_pair",
            from_screen_id=perm.id,
            to_screen_id=pair.id,
            steps_json=json.dumps({"evidence": "approved_dfd", "trigger": {"type": "ON_CLICK", "name": "Allow Bluetooth"}}),
        )
    )
    db.commit()
    return proj, perm, pair


def test_obsolete_rules_removed():
    assert DEFAULT_INSERT_LIMIT is None
    assert build_additional_candidate() is None
    assert parse_confirmed_constraints("minimum 8 characters maximum 32 characters") == {"min": 8, "max": 32}
    assert parse_confirmed_constraints("no constraint here") == {}


def test_authenticated_destination_oracle_ignores_status_bar_and_uses_user_state():
    target = Screen(project_id=1, screen_code="CR_01A", figma_node_id="3:10", name="Home - Logged In")
    top_bar = Element(
        project_id=1,
        screen_id=10,
        element_key="home_state_logged_in",
        name="Top Bar",
        type="container",
        expected_copy="9:41",
        bounds=json.dumps({"_portal": {"automationId": "home_state_logged_in"}}),
    )
    username = Element(
        project_id=1,
        screen_id=10,
        element_key="home_username",
        name="Username",
        type="text",
        expected_copy="Username",
        bounds=json.dumps({"_portal": {"automationId": "home_username"}}),
    )

    selected, locator = _select_destination_state_indicator(target, [top_bar, username])
    assert selected is username
    assert locator == "home_username"


def test_condition_aware_routing_refuses_error_intermediate():
    # Even when NO other path exists, error intermediate edges are hard-excluded!
    edges = [
        {"from_screen_id": 1, "to_screen_id": 2, "action": "Invalid email", "flow_key": "err"},
        {"from_screen_id": 2, "to_screen_id": 3, "action": "Submit", "flow_key": "ok"},
    ]
    assert _shortest_path(edges, roots={1}, target_id=3) is None
    # When target itself IS the error screen, direct edge IS allowed:
    direct = _shortest_path(edges, roots={1}, target_id=2)
    assert direct is not None and len(direct) == 1


def test_app1_auth_semantic_labels_constraints_and_conflict_detection(tmp_path: Path):
    db = _fresh_db(tmp_path)
    proj, login_and, login_ios, catalog, err_scr = _seed_auth_app(db)

    res = generate_test_cases(db, proj.id, dry_run=False)
    assert res["inserted"] > 0

    cases = db.query(TestCase).filter(TestCase.project_id == proj.id).all()
    # Zero raw "Form Field" clones — resolved to semantic Email / Password labels!
    assert not any("'form field'" in (c.title or "").lower() for c in cases)
    assert any("email" in (c.title or "").lower() for c in cases)
    assert any("password" in (c.title or "").lower() for c in cases)

    positive_flow = next(c for c in cases if c.test_type == "Positive")
    positive_td = json.loads(positive_flow.test_data)
    assert positive_flow.screen_id == login_and.id
    assert not any(
        step.get("kind") in {"input", "input_and_submit"}
        for step in positive_td.get("navigation_path", [])
        if isinstance(step, dict)
    )
    assert any(a.get("kind") == "input_accepted" and a.get("phase") == "before_submit" for a in positive_td.get("assertions", []))
    assert any(
        a.get("kind") == "tap" and (a.get("automation_id") == "auth_login_btn_submit" or a.get("locator_key") == "sign_in_btn")
        for a in positive_td.get("actions", [])
    )

    # Exactly 1 consolidated UI verification case per screen/platform with NO truncation
    ui_cases = [c for c in cases if (c.test_type or "").lower() == "ui verification"]
    assert len(ui_cases) == 3
    ui_by_screen = {c.screen_id: c for c in ui_cases}
    and_td = json.loads(ui_by_screen[login_and.id].test_data)
    assert and_td["metadata"]["excluded_element_count"] == 2
    assert json.loads(ui_by_screen[catalog.id].test_data)["metadata"]["included_element_count"] == 37

    # Preserve core categories and allow evidence-backed Functional scenarios.
    allowed_types = {"UI Verification", "Positive", "Negative", "Field Validation", "Transition", "Functional"}
    assert {c.test_type for c in cases}.issubset(allowed_types)

    # Whitespace-only must be under Field Validation (with validation_kind=edge_edge_whitespace), NEVER standalone Edge/Boundary!
    for c in cases:
        if "whitespace" in (c.title or "").lower():
            assert c.test_type == "Field Validation"
            assert json.loads(c.test_data)["metadata"]["validation_kind"] == "edge_edge_whitespace"

    # Confirmed min=8/max=32 constraints on PASSWORD emit FULL 6-point BVA under Field Validation!
    bva_cases = [
        c for c in cases
        if c.test_type == "Field Validation"
        and str(json.loads(c.test_data)["metadata"].get("validation_kind") or "").startswith("boundary_")
    ]
    assert len(bva_cases) >= 6
    # Field-scoped: Password gets min=8/max=32 BVA, Email MUST NOT inherit Password's constraint!
    assert any("password" in (c.title or "").lower() for c in bva_cases)
    assert not any("email" in (c.title or "").lower() for c in bva_cases)
    bva_titles = " ".join((c.title or "").lower() for c in bva_cases)
    for key in ("below_min", "at_min", "above_min", "below_max", "at_max", "above_max"):
        assert key in bva_titles, f"Missing boundary point {key}"

    # BOTH invalid AND empty negative partitions generated independently under Field Validation!
    neg_cases = [
        c for c in cases
        if c.test_type == "Field Validation"
        and "email" in (c.title or "").lower()
        and str(json.loads(c.test_data)["metadata"].get("validation_kind") or "").startswith("negative_")
    ]
    neg_titles = " ".join((c.title or "").lower() for c in neg_cases)
    assert "invalid" in neg_titles and "empty" in neg_titles

    # Structured actions include REAL submit button tap, and assertions are BEHAVIORAL (not just enabled/visible)!
    for c in cases:
        td = json.loads(c.test_data)
        if c.test_type == "Field Validation":
            act_kinds = {a.get("kind") for a in (td.get("actions") or []) if isinstance(a, dict)}
            asrt_kinds = {a.get("kind") for a in (td.get("assertions") or []) if isinstance(a, dict)}
            assert "input" in act_kinds
            if c.screen_id == login_and.id:
                assert "tap" in act_kinds, f"{c.case_id} missing submit tap action"
            assert not asrt_kinds.issubset({"visible", "screen_visible", "enabled"}), (
                f"{c.case_id} ({c.test_type}) has weak assertions: {asrt_kinds}"
            )
            assert td["metadata"].get("scenario_id", "").startswith("SCEN-")
            assert "nav_path_cache_key" in td["metadata"]

    # Default Excel export excludes superseded cases; include_historical=True includes them!
    sup = TestCase(
        project_id=proj.id,
        case_id="AUTO-UI-8888",
        module="Legacy",
        title="Legacy superseded case",
        test_type="Additional",
        steps="Old",
        expected_result="Old",
        automation_readiness=f"superseded|{RULE_ID}",
        test_data=json.dumps({"metadata": {"superseded_by_rule": RULE_ID}}),
        approval_status="approved",
        screen_id=login_and.id,
    )
    db.add(sup)
    db.commit()
    active_xlsx = tmp_path / "active.xlsx"
    hist_xlsx = tmp_path / "historical.xlsx"
    write_test_cases_workbook(db, proj.id, active_xlsx, include_historical=False)
    write_test_cases_workbook(db, proj.id, hist_xlsx, include_historical=True)
    wb_act = load_workbook(active_xlsx)
    wb_hist = load_workbook(hist_xlsx)
    headers = [cell.value for cell in wb_act.active[1]]
    assert "Lifecycle Status" in headers and "Platform Applicability" in headers and "Scenario ID" in headers
    assert wb_act.active.max_row == len(cases) + 1
    assert wb_hist.active.max_row == len(cases) + 2

    # Universal DFD conflict detector catches corrupted "Correct password -> Invalid Password"
    qv = validate_coverage_quality(db, proj.id)
    assert qv["navigation_coverage"]["dfd_conflict_count"] == 1
    assert qv["navigation_coverage"]["dfd_conflicts"][0]["conflict_type"] == "positive_label_to_error_screen"

    # Idempotent regeneration (0 duplicates on second run, including fix_gaps_only=True!)
    res2 = generate_test_cases(db, proj.id, dry_run=False, fix_gaps_only=True)
    assert res2["inserted"] == 0

    # Excel export matches persisted cases and contains complete Navigation: steps
    xlsx = tmp_path / "auth_export.xlsx"
    write_test_cases_workbook(db, proj.id, xlsx)
    wb = load_workbook(xlsx)
    assert wb.active.max_row == len(cases) + 1


def test_app2_transactional_and_approval_gate(tmp_path: Path):
    db = _fresh_db(tmp_path)
    ensure_universal_tc_gen_kb_rule(db)
    proj, _cart, checkout, _confirm = _seed_transactional_app(db)

    res = generate_test_cases(db, proj.id, dry_run=False)
    assert res["inserted"] > 0

    # Inject a forbidden generic placeholder draft — approval gate MUST reject it!
    bad = TestCase(
        project_id=proj.id,
        case_id="AUTO-UI-9999",
        module="Checkout",
        title="Verify input interaction on 'Amount' (Payment Amount)",
        test_type="Functional",
        steps="Execution:\n1. Enter valid value into 'Amount' on 'Payment Amount'",
        expected_result="Handles empty/invalid validation cleanly",
        approval_status="draft",
        screen_id=checkout.id,
    )
    db.add(bad)
    db.commit()

    ap = approve_test_cases(db, proj.id, case_ids=["AUTO-UI-9999"], status="approved")
    assert ap["updated"] == 0
    assert any(r["rule"] == RULE_ID for r in ap["nav_path_rejected"])

    # Weak visibility-only assertion on Negative case MUST also be rejected by approval gate!
    weak = TestCase(
        project_id=proj.id,
        case_id="AUTO-UI-9998",
        module="Checkout",
        title="Verify negative amount rejected on Payment Amount",
        test_type="Negative",
        steps="Execution:\n1. Attempt invalid amount",
        expected_result="Rejected",
        test_data=json.dumps({"assertions": [{"kind": "screen_visible", "screen_code": "PF_02"}]}),
        approval_status="draft",
        screen_id=checkout.id,
    )
    db.add(weak)
    db.commit()
    ap2 = approve_test_cases(db, proj.id, case_ids=["AUTO-UI-9998"], status="approved")
    assert ap2["updated"] == 0
    assert any(r["nav_path_status"] == "rejected_weak_assertion" for r in ap2["nav_path_rejected"])
    from app.services.test_case_review_eligibility import approval_eligibility_summary

    preview = approval_eligibility_summary(db, proj.id, case_ids=["AUTO-UI-9998"])
    assert "AUTO-UI-9998" not in preview["draft_ready_for_approval_case_ids"]
    assert preview["counts"]["technical_blocker"] >= 1


def test_app3_hardware_permission_app(tmp_path: Path):
    db = _fresh_db(tmp_path)
    proj, perm, pair = _seed_hardware_permission_app(db)

    res = generate_test_cases(db, proj.id, dry_run=False)
    assert res["inserted"] > 0

    cases = db.query(TestCase).filter(TestCase.project_id == proj.id).all()
    pair_cases = [c for c in cases if c.screen_id == pair.id]
    assert pair_cases
    for pc in pair_cases:
        td = json.loads(pc.test_data)
        assert td["automation_feasible"] == FEASIBILITY_MANUAL
        assert validate_mandatory_case_structure(pc)["valid"]
    # Final 4-category standard: NO standalone Permission or Hardware categories!
    allowed_types = {"UI Verification", "Positive", "Negative", "Field Validation", "Transition"}
    assert {c.test_type for c in cases}.issubset(allowed_types)
    # Second run is idempotent
    assert generate_test_cases(db, proj.id, dry_run=False)["inserted"] == 0


def test_final_4_category_standard_blocks_standalone_non_approved_categories(tmp_path: Path):
    from app.models import RequirementMapping

    db = _fresh_db(tmp_path)
    proj = Project(slug="syncnotes-app", name="SyncNotes")
    db.add(proj)
    db.flush()
    editor = Screen(
        project_id=proj.id,
        screen_code="SN_01",
        figma_node_id="9:1",
        name="Document Workspace",
        design_notes="Drafts persist after app relaunch. Show retry option on offline network timeout.",
    )
    db.add(editor)
    db.flush()
    db.add(Element(project_id=proj.id, screen_id=editor.id, element_key="save_btn", name="Save", type="button"))
    db.add(
        RequirementMapping(
            project_id=proj.id,
            requirement_code="REQ-SN-01",
            title="Offline & Interruption Handling",
            screen="SN_01",
            description="When app is backgrounded or offline, saved state persists and retry recovers.",
        )
    )
    db.commit()

    res = generate_test_cases(db, proj.id, dry_run=False)
    assert res["inserted"] > 0
    cases = db.query(TestCase).filter(TestCase.project_id == proj.id).all()
    types = {c.test_type for c in cases}
    allowed_types = {"UI Verification", "Positive", "Negative", "Field Validation", "Transition"}
    assert types.issubset(allowed_types), f"Found disallowed standalone categories: {types - allowed_types}"
