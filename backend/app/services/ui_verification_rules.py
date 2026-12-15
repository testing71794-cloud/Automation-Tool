"""UI-LOC-001 — Permanent global locator-driven UI verification & scoped expectation rules.

Enforces across existing and newly generated test cases + scripts (zero hardcoding):
  - RULE 1: UI verification assertions/steps/expected results apply ONLY to elements with a
    valid Figma-sourced locator or an approved developer-provided locator.
  - RULE 2: Ordinary missing UI locators never block the script, generate QA questions, emit
    manual verification steps, or emit SKIP comments. Tracked as informational metadata only.
    When 0 applicable locatable elements exist, explicitly report no automated UI coverage.
  - RULE 3: Expected Results must NOT include intermediate screen verification from NAV-PATH-001.
  - RULE 4/5: Keep non-UI action/functional/transition/validation-oracle assertions strict.
"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Project, Screen, TestCase
from app.services.navigation_completeness import build_path_steps, resolve_launch_path
from app.services.test_case_sequence import (
    AUTOMATABLE,
    STEP_MARKER,
    build_sequence_context,
    element_coverage_breakdown,
    element_step_text,
)

UI_LOC_RULE_ID = "UI-LOC-001"
_NAV_PATH_EXPECTED_MARK = "Navigation path (NAV-PATH-001):"
_NUM_RE = re.compile(r"^\s*\d+[\.\)]\s*")
_MANUAL_UI_STEP_RE = re.compile(r"\[SoftAssert/Manual\]|locator missing in Figma", re.IGNORECASE)
_WAIT_VERIFY_NAV_RE = re.compile(r"^wait for and verify\b", re.IGNORECASE)
_LEGACY_SOFT_SUMMARY_RE = re.compile(
    r"^All documented\s+(.+?)\s+elements visible;\s*soft assertion summary recorded\.?$",
    re.IGNORECASE,
)
_UI_TYPES = frozenset({"ui", "ui verification"})


def _loads(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _dumps(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False)


def _strip_nav_expected(expected_result: str | None) -> str:
    raw = (expected_result or "").strip()
    if _NAV_PATH_EXPECTED_MARK in raw and "\n\nTest results:\n" in raw:
        return raw.split("\n\nTest results:\n", 1)[1].strip()
    return raw


def resolve_expected_control_state(
    db: Session | None,
    project_id: int,
    screen: Screen | None,
    *,
    locator_key: str | None = None,
    automation_id: str | None = None,
    label: str | None = None,
    approved_qa_rows: list[Any] | None = None,
) -> str | None:
    """Resolve documented disabled/enabled UI state from approved QA clarifications + Figma notes.

    Never invents behavior or hardcodes project/case IDs. Approved QA answers override ambiguity.
    """
    if screen is None:
        return None
    from app.models import QAClarification

    tokens = {
        str(x).strip().lower()
        for x in (locator_key, automation_id, label)
        if isinstance(x, str) and x.strip()
    }
    if not tokens:
        return None

    qa_rows = approved_qa_rows
    if qa_rows is None and db is not None:
        qa_rows = list(
            db.scalars(
                select(QAClarification).where(
                    QAClarification.project_id == project_id,
                    QAClarification.status == "approved",
                    (QAClarification.screen_id == screen.id) | (QAClarification.screen_id.is_(None)),
                )
            ).all()
        )
    sc_code = str(screen.screen_code or "").strip().lower()
    for q in qa_rows or []:
        ev_raw = getattr(q, "evidence_json", None) or ""
        ans = str(getattr(q, "answer", "") or "")
        if not ans.strip():
            continue
        blob = f"{ans}\n{ev_raw}\n{getattr(q, 'question', '') or ''}".lower()
        matches_screen = getattr(q, "screen_id", None) == screen.id or (sc_code and sc_code in blob)
        matches_ctrl = any(tok in blob for tok in tokens if len(tok) >= 4)
        if not (matches_screen and matches_ctrl):
            continue
        ans_low = ans.lower()
        if re.search(
            r"\b(?:is|must\s+(?:be|remain)|stays?|remains?)\s+(?:disabled|inactive)\b|\bdisabled\s+by\s+default\b",
            ans_low,
        ):
            return "disabled"
        if re.search(r"\b(?:remains?|is|must\s+(?:be|remain))\s+(?:active|enabled)\b", ans_low):
            return "enabled"

    notes = str(screen.design_notes or "").lower()
    if notes:
        # Check non-input controls only when design notes explicitly specify that control's state.
        btn_terms = [t for t in tokens if len(t) >= 4]
        is_submit = any("submit" in t or "send_email" in t for t in btn_terms) or "sign up" in (label or "").lower() or "log in" in (label or "").lower() or "recovery" in (label or "").lower()
        if is_submit:
            if re.search(
                r"\b(?:button|btn|send recovery email)\b.{0,40}\b(?:is\s+inactive\s+until|remains?\s+disabled|should\s+remain\s+disabled)\b",
                notes,
            ):
                return "disabled"
    return None


def _apply_control_state_to_ui_text(
    tc: TestCase,
    *,
    locator_key: str | None,
    automation_id: str | None,
    label: str | None,
    expected_state: str,
) -> bool:
    """Update corresponding Execution step and Expected Result wording for disabled/enabled control."""
    changed = False
    other_state = "enabled" if expected_state == "disabled" else "disabled"
    ids = [str(x).strip() for x in (automation_id, locator_key) if x and str(x).strip()]
    lbl = (label or "").strip()

    if tc.steps:
        new_lines: list[str] = []
        for ln in tc.steps.splitlines():
            updated_ln = ln
            matches_id = any(f"id='{cid}'" in ln or f'id="{cid}"' in ln for cid in ids)
            if matches_id and f"visible and {other_state}" in ln.lower():
                updated_ln = re.sub(
                    rf"visible and {other_state}",
                    f"visible and {expected_state}",
                    ln,
                    flags=re.IGNORECASE,
                )
            new_lines.append(updated_ln)
        joined = "\n".join(new_lines)
        if joined != tc.steps:
            tc.steps = joined
            changed = True

    if tc.expected_result and lbl:
        new_exp: list[str] = []
        lbl_q = re.escape(lbl)
        for ln in tc.expected_result.splitlines():
            updated_ln = re.sub(
                rf"('{lbl_q}'\s+is\s+visible\s+and\s+){other_state}",
                rf"\1{expected_state}",
                ln,
                flags=re.IGNORECASE,
            )
            new_exp.append(updated_ln)
        joined_exp = "\n".join(new_exp)
        if joined_exp != tc.expected_result:
            tc.expected_result = joined_exp
            changed = True
    return changed


def _is_ui_case(tc: TestCase, td: dict[str, Any]) -> bool:
    ttype = (tc.test_type or "").strip().lower()
    cat = str(td.get("category") or (td.get("metadata") or {}).get("category") or "").strip().lower()
    return ttype in _UI_TYPES or cat == "ui"


def _renumber(items: list[str]) -> list[str]:
    return [f"{i}. {text}" for i, text in enumerate(items, start=1)]


def _reconcile_nav_section(tc: TestCase, td: dict[str, Any], ctx: dict[str, Any]) -> tuple[str, list[dict[str, Any]] | None]:
    """Rewrite Navigation: section to action-oriented steps (remove Wait for and verify intermediate screens)."""
    steps_raw = tc.steps or ""
    lines = steps_raw.splitlines()
    nav_idx = next((i for i, ln in enumerate(lines) if ln.strip().lower() == "navigation:"), None)
    exec_idx = next((i for i, ln in enumerate(lines) if ln.strip().lower() == "execution:"), None)
    path_steps: list[dict[str, Any]] | None = None
    if tc.screen_id is not None and tc.screen_id in ctx.get("screens", {}):
        resolved = resolve_launch_path(ctx, tc.screen_id)
        if resolved is not None:
            path_steps = build_path_steps(ctx, resolved, tc.screen_id)
    if nav_idx is not None:
        tail = lines[exec_idx:] if exec_idx is not None else []
        if path_steps is not None:
            nav_lines = [s["text"] for s in path_steps]
        else:
            raw_nav = lines[nav_idx + 1 : exec_idx] if exec_idx is not None else lines[nav_idx + 1 :]
            nav_lines = [
                _NUM_RE.sub("", ln).strip()
                for ln in raw_nav
                if ln.strip() and not _WAIT_VERIFY_NAV_RE.search(_NUM_RE.sub("", ln).strip())
            ]
        new_head = ["Navigation:", *_renumber(nav_lines)]
        if tail:
            return "\n".join([*new_head, "", *tail]), path_steps
        return "\n".join(new_head), path_steps
    return steps_raw, path_steps


_NON_UI_FLUFF_RE = re.compile(
    r"^(?:Navigate from launch\b|Reach and verify\b|Wait for and verify\s+.+\s+with\b)",
    re.IGNORECASE,
)


def _clean_non_ui_execution(steps_raw: str) -> str:
    """Strip legacy nav/intermediate UI fluff from Execution: on non-UI functional/transition cases."""
    lines = steps_raw.splitlines()
    exec_idx = next((i for i, ln in enumerate(lines) if ln.strip().lower() == "execution:"), None)
    if exec_idx is None:
        return steps_raw
    head = lines[: exec_idx + 1]
    tail = lines[exec_idx + 1 :]
    kept: list[str] = []
    for ln in tail:
        item = _NUM_RE.sub("", ln).strip()
        if not item:
            continue
        if _NON_UI_FLUFF_RE.search(item) or _MANUAL_UI_STEP_RE.search(item):
            continue
        kept.append(item)
    if not kept:
        return steps_raw
    rebuilt = "\n".join([*head, *_renumber(kept)])
    return rebuilt


def reconcile_case_ui_rules(
    tc: TestCase,
    *,
    ctx: dict[str, Any],
    db: Session | None = None,
    approved_qa_rows: list[Any] | None = None,
) -> dict[str, Any]:
    """Idempotently align one TestCase to UI-LOC-001 (Rules 1-5) + canonical TC-SEQ-001 / NAV-PATH-001."""
    td = _loads(tc.test_data, {})
    if not isinstance(td, dict):
        td = {}
    meta = dict(td.get("metadata") or {}) if isinstance(td.get("metadata"), dict) else {}
    changed_fields: list[str] = []

    # RULE 3: rewrite Navigation: to actionable transitions (no Wait for and verify) + strip nav from Expected Results
    nav_rewritten, path_steps = _reconcile_nav_section(tc, td, ctx)
    if not _is_ui_case(tc, td):
        nav_rewritten = _clean_non_ui_execution(nav_rewritten)
    if nav_rewritten != (tc.steps or ""):
        tc.steps = nav_rewritten
        changed_fields.append("steps")
    if path_steps is not None and td.get("navigation_path") != path_steps:
        td["navigation_path"] = path_steps
        changed_fields.append("test_data.navigation_path")

    new_expected = _strip_nav_expected(tc.expected_result)
    if new_expected != (tc.expected_result or "").strip():
        tc.expected_result = new_expected
        changed_fields.append("expected_result")

    if not _is_ui_case(tc, td):
        if changed_fields or meta.get("ui_loc_rule") != UI_LOC_RULE_ID:
            meta["ui_loc_rule"] = UI_LOC_RULE_ID
            td["metadata"] = meta
            tc.test_data = _dumps(td)
            if "test_data.metadata" not in changed_fields and meta.get("ui_loc_rule") == UI_LOC_RULE_ID:
                pass
        return {"case_id": tc.case_id, "changed": bool(changed_fields), "changed_fields": changed_fields, "is_ui": False}

    # UI Verification case: canonical eligible UI element set ONLY
    bd = element_coverage_breakdown(ctx, tc.screen_id) if tc.screen_id is not None else {
        "extracted_count": 0, "eligible": [], "excluded": [], "eligible_count": 0, "excluded_count": 0,
    }
    eligible_manifest = bd["eligible"]
    excluded_manifest = bd["excluded"]
    eligible_ids = {m["element_id"] for m in eligible_manifest}
    eligible_vals = {str(m.get("value") or "").strip() for m in eligible_manifest if m.get("value")}
    eligible_keys = {str(m.get("locator_key") or "").strip() for m in eligible_manifest if m.get("locator_key")}

    raw_assertions = td.get("assertions") if isinstance(td.get("assertions"), list) else []
    kept_assertions: list[dict[str, Any]] = []
    removed_pairs: list[tuple[str, str]] = []
    removed_ids: set[str] = {
        str(x).strip()
        for m in excluded_manifest
        for x in (m.get("element_key"), m.get("locator_key"), m.get("value"))
        if x
    }
    for asrt in raw_assertions:
        if not isinstance(asrt, dict):
            continue
        method = str(asrt.get("method") or "").strip().lower()
        aid = str(asrt.get("automation_id") or "").strip()
        lkey = str(asrt.get("locator_key") or "").strip()
        eid = asrt.get("element_id")
        is_eligible = (
            method not in {"manual_missing_locator", "visual"}
            and bool(aid or lkey)
            and (eid not in {m["element_id"] for m in excluded_manifest})
            and (
                not eligible_manifest
                or eid in eligible_ids
                or aid in eligible_vals
                or lkey in eligible_keys
            )
        )
        if not is_eligible:
            lbl = str(asrt.get("element_name") or asrt.get("figma_element_label") or "").strip().lower()
            ecopy = str(asrt.get("expected_copy") or "").strip().lower()
            if lbl or ecopy:
                removed_pairs.append((lbl, ecopy))
            for k in (aid, lkey):
                if k:
                    removed_ids.add(k)
            continue
        kept_assertions.append(asrt)

    # Ensure every eligible element is covered even on legacy AI UI cases with empty assertions
    if eligible_manifest and not kept_assertions:
        for m in eligible_manifest:
            kept_assertions.append({
                "element_id": m["element_id"],
                "element_name": m["figma_element_name"] or m["element_key"],
                "element_type": m.get("type") or "element",
                "figma_node_id": m.get("figma_node_id"),
                "automation_id": m.get("value"),
                "locator_key": m.get("locator_key"),
                "kind": "visible",
                "method": "appium",
                "mandatory": True,
                "soft_assertion": True,
            })

    if kept_assertions != raw_assertions:
        td["assertions"] = kept_assertions
        changed_fields.append("test_data.assertions")

    # Apply approved QA / Figma expected control state (disabled vs enabled) on interactive controls
    sc_obj_state = ctx.get("screens", {}).get(tc.screen_id) if tc.screen_id is not None else None
    if sc_obj_state is not None and kept_assertions:
        state_flipped = False
        for asrt in kept_assertions:
            if not isinstance(asrt, dict):
                continue
            cur_kind = str(asrt.get("kind") or "").strip().lower()
            if cur_kind not in {"visible_and_enabled", "visible_and_disabled"}:
                continue
            resolved_state = resolve_expected_control_state(
                db,
                tc.project_id,
                sc_obj_state,
                locator_key=asrt.get("locator_key"),
                automation_id=asrt.get("automation_id"),
                label=asrt.get("element_name") or asrt.get("figma_element_label"),
                approved_qa_rows=approved_qa_rows,
            )
            if not resolved_state:
                continue
            want_kind = "visible_and_disabled" if resolved_state == "disabled" else "visible_and_enabled"
            if cur_kind != want_kind:
                asrt["kind"] = want_kind
                state_flipped = True
                if "test_data.assertions" not in changed_fields:
                    changed_fields.append("test_data.assertions")
            if _apply_control_state_to_ui_text(
                tc,
                locator_key=asrt.get("locator_key"),
                automation_id=asrt.get("automation_id"),
                label=asrt.get("element_name") or asrt.get("figma_element_label"),
                expected_state=resolved_state,
            ):
                if "steps" not in changed_fields:
                    changed_fields.append("steps")
                if "expected_result" not in changed_fields:
                    changed_fields.append("expected_result")
        if state_flipped:
            td["assertions"] = kept_assertions

    # Clean Execution steps: drop [SoftAssert/Manual], excluded/stale [SoftAssert/Appium], & legacy AI wording
    steps_raw = tc.steps or ""
    lines = steps_raw.splitlines()
    exec_idx = next((i for i, ln in enumerate(lines) if ln.strip().lower() == "execution:"), None)
    if exec_idx is not None:
        head = lines[: exec_idx + 1]
        tail = lines[exec_idx + 1 :]
        kept_exec: list[str] = []
        allowed_step_ids = eligible_vals | eligible_keys
        for ln in tail:
            item = _NUM_RE.sub("", ln).strip()
            if not item:
                continue
            if STEP_MARKER in item:
                continue
            if _MANUAL_UI_STEP_RE.search(item):
                continue
            if "soft-assert all meaningful figma elements" in item.lower():
                continue
            if item.startswith("[SoftAssert/Appium]"):
                m_id = re.search(r"\bid='([^']+)'", item)
                if m_id:
                    step_id = m_id.group(1).strip()
                    if step_id in removed_ids or (allowed_step_ids and step_id not in allowed_step_ids):
                        continue
                elif not eligible_manifest:
                    continue
            if not eligible_manifest and item.lower().startswith("confirm screen "):
                continue
            kept_exec.append(item)
        if tc.screen_id is not None and (eligible_manifest or excluded_manifest):
            kept_exec.append(
                element_step_text(ctx, tc.screen_id, eligible_manifest, excluded_count=bd["excluded_count"])
            )
        elif not kept_assertions:
            kept_exec = [
                "No automated UI verification coverage is available "
                "(0 applicable elements with valid Figma or approved developer-provided locators)."
            ]
        new_steps = "\n".join([*head, *_renumber(kept_exec)])
        if new_steps != steps_raw:
            tc.steps = new_steps
            changed_fields.append("steps")

    # Clean Expected Results: remove excluded missing-locator / excluded-element lines & update legacy summary wording
    exp_lines = [_NUM_RE.sub("", ln).strip() for ln in (tc.expected_result or "").splitlines() if ln.strip()]
    kept_exp: list[str] = []
    sc_obj = ctx.get("screens", {}).get(tc.screen_id) if tc.screen_id is not None else None
    sc_label = (sc_obj.screen_code if sc_obj else None) or "target screen"
    for ln in exp_lines:
        low = ln.lower()
        drop_exp = False
        for lbl, ecopy in removed_pairs:
            if ecopy and f"'{ecopy}'" in low and (not lbl or f"'{lbl}'" in low):
                drop_exp = True
                break
            if not ecopy and lbl and f"'{lbl}'" in low and (
                "displays exact text" in low or "rendered per figma" in low or "is visible" in low
            ):
                # Do not drop if another eligible element shares the same Figma label and expected text
                same_lbl_kept = any(
                    str(ka.get("element_name") or "").strip().lower() == lbl for ka in kept_assertions
                )
                if not same_lbl_kept:
                    drop_exp = True
                    break
        if drop_exp:
            continue
        m_leg = _LEGACY_SOFT_SUMMARY_RE.match(ln)
        if m_leg:
            code = m_leg.group(1).strip() or sc_label
            ln = (
                f"All {len(eligible_manifest)} applicable locator-supported {code} UI elements verified; "
                "soft assertion summary recorded."
            )
        elif "record pass/fail/skip per element" in low:
            ln = re.sub(
                r"All mandatory documented UI elements on ('.+?') match design evidence;.*",
                r"All applicable locator-supported UI elements on \1 match design evidence",
                ln,
                flags=re.IGNORECASE,
            )
        kept_exp.append(ln)
    if eligible_manifest and kept_assertions:
        exp_blob = "\n".join(kept_exp).lower()
        for ka in kept_assertions:
            lbl_k = str(ka.get("element_name") or "").strip()
            copy_k = str(ka.get("expected_copy") or "").strip()
            if ka.get("kind") == "text" and lbl_k and copy_k and f"'{copy_k.lower()}'" not in exp_blob:
                kept_exp.append(f"'{lbl_k}' displays exact text '{copy_k}'")
                exp_blob += f"\n'{copy_k.lower()}'"
    if not eligible_manifest and not kept_assertions:
        kept_exp = [
            "No automated UI verification coverage is available "
            "(0 applicable elements with valid Figma or approved developer-provided locators)."
        ]
    new_exp_full = "\n".join(_renumber(kept_exp)) if len(kept_exp) > 1 else (kept_exp[0] if kept_exp else "")
    if new_exp_full != (tc.expected_result or "").strip():
        tc.expected_result = new_exp_full
        changed_fields.append("expected_result")

    # Informational coverage metadata ONLY (never blocks scripts or triggers QA questions)
    excluded_info = [
        {
            "element_id": m.get("element_id"),
            "element_name": m.get("figma_element_name") or m.get("element_key"),
            "figma_node_id": m.get("figma_node_id"),
            "reason": m.get("note") or "no_valid_locator",
        }
        for m in excluded_manifest
    ]
    new_meta = {
        "ui_loc_rule": UI_LOC_RULE_ID,
        "soft_assertion_collector": True,
        "element_extracted_total": bd["extracted_count"],
        "excluded_elements_without_locator": excluded_info,
        "excluded_without_locator_count": len(excluded_info),
        "locator_supported_element_count": len(eligible_manifest),
        "missing_locator_count": 0,
        "coverage_status": "locators_available" if (eligible_manifest or kept_assertions) else "no_automated_ui_coverage",
    }
    if any(meta.get(k) != v for k, v in new_meta.items()):
        meta.update(new_meta)
        td["metadata"] = meta
        changed_fields.append("test_data.metadata")
    new_feasibility = "Automatable" if (eligible_manifest or kept_assertions) else "Manual Only"
    if td.get("automation_feasible") != new_feasibility:
        td["automation_feasible"] = new_feasibility
        meta["automation_feasibility"] = new_feasibility
        meta["locator_availability"] = "available" if (eligible_manifest or kept_assertions) else "missing"
        td["metadata"] = meta
        changed_fields.append("test_data.automation_feasible")
    if td.get("tc_seq_element_verification") != eligible_manifest:
        td["tc_seq_element_verification"] = eligible_manifest
        changed_fields.append("test_data.tc_seq_element_verification")
    if changed_fields:
        tc.test_data = _dumps(td)

    return {
        "case_id": tc.case_id,
        "changed": bool(changed_fields),
        "changed_fields": changed_fields,
        "is_ui": True,
        "extracted_count": bd["extracted_count"],
        "located_count": len(eligible_manifest),
        "excluded_count": len(excluded_info),
        "coverage_status": new_meta["coverage_status"],
    }


def reconcile_project_ui_verification_rules(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    regenerate_scripts: bool = True,
) -> dict[str, Any]:
    """Apply UI-LOC-001 to all test cases of ONE project and regenerate impacted scripts."""
    from app.models import QAClarification
    from app.services.dashboard_cache import invalidate_dashboard_cache
    from app.services.script_generator import generate_script_for_case
    from app.services.universal_tc_rules import is_active_case

    ctx = build_sequence_context(db, project_id, platform=platform)
    approved_qa_rows = list(
        db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.status == "approved",
            )
        ).all()
    )
    cases = [
        tc for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all()
        if is_active_case(tc)
    ]
    updated_case_ids: list[str] = []
    ui_updated_ids: list[str] = []
    no_coverage_ids: list[str] = []

    for tc in cases:
        res = reconcile_case_ui_rules(tc, ctx=ctx, db=db, approved_qa_rows=approved_qa_rows)
        if res["changed"]:
            updated_case_ids.append(tc.case_id)
        if res["is_ui"] and res["changed"]:
            ui_updated_ids.append(tc.case_id)
        if res["is_ui"] and res.get("coverage_status") == "no_automated_ui_coverage":
            no_coverage_ids.append(tc.case_id)

    db.commit()

    regenerated_ids: list[str] = []
    if regenerate_scripts and updated_case_ids:
        project = db.get(Project, project_id)
        if project is not None:
            for cid in updated_case_ids:
                tc = db.scalar(select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == cid))
                if tc is None:
                    continue
                generate_script_for_case(db, tc, platform=platform)
                regenerated_ids.append(cid)
            db.commit()

    invalidate_dashboard_cache(project_id)
    return {
        "project_id": project_id,
        "rule": UI_LOC_RULE_ID,
        "total_cases": len(cases),
        "updated_case_count": len(updated_case_ids),
        "ui_updated_count": len(ui_updated_ids),
        "no_automated_ui_coverage_case_ids": sorted(no_coverage_ids),
        "regenerated_script_count": len(regenerated_ids),
    }
