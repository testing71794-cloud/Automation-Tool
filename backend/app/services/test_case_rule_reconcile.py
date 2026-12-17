"""Batch reconcile active cases against global portal rules (deterministic)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import NavFlow, QAClarification, Screen, TestCase
from app.services.navigation_completeness import apply_nav_path_rule
from app.services.qa_clarification_eligibility import (
    reconcile_internal_mapping_clarifications,
    reconcile_orphan_case_clarifications,
    reconcile_ordinary_locator_clarifications,
)
from app.services.test_case_canonical import reconcile_project_canonical_mappings
from app.services.universal_tc_rules import is_active_case


_NAV_DEST_CODE_RE = re.compile(
    r"\b(?:must\s+)?navigate\s+to\s+(?P<code>[A-Z]{2,5}_\d{2}[A-Z]?)(?=[_\s,.\-:;)]|$)",
    re.IGNORECASE,
)
_FORBIDDEN_DEST_RE = re.compile(
    r"\bmust\s+not\s+navigate\s+(?:back\s+)?to\s+(?P<code>[A-Z]{2,5}_\d{2}[A-Z]?)(?=[_\s,.\-:;)]|$)",
    re.IGNORECASE,
)
_EXPLICIT_CASE_ID_RE = re.compile(r"\b(?:AUTO-UI|TC)-\d{3,5}\b", re.IGNORECASE)
_PERM_POPUP_RE = re.compile(r"permission\s+popup.*?\bAllow\b", re.IGNORECASE | re.DOTALL)
_PRE_SUBMIT_STATE_RE = re.compile(
    r"\b(?:before|until|prior\s+to|without).{0,80}(?:input|enter|filled|password|email|name)"
    r"|inactive\s+until|disabled\s+until|enabled\s+only\s+when",
    re.IGNORECASE | re.DOTALL,
)
_SUBMIT_TAP_KINDS = frozenset({"tap", "submit", "trigger_validation"})


def _is_pre_submit_control_state_case(tc: TestCase, td: dict[str, Any]) -> bool:
    """Cases that verify static control state on the source screen must not inherit post-submit Home QA."""
    blob = " ".join(
        str(x or "")
        for x in (
            tc.title,
            tc.expected_result,
            td.get("objective"),
            (td.get("metadata") or {}).get("objective"),
        )
    )
    if _PRE_SUBMIT_STATE_RE.search(blob):
        return True
    assertions = [a for a in (td.get("assertions") or []) if isinstance(a, dict)]
    if not assertions:
        return False
    kinds = {str(a.get("kind") or "").strip().lower() for a in assertions}
    state_kinds = kinds.intersection({"visible_and_disabled", "visible_and_enabled", "disabled", "enabled"})
    if not state_kinds:
        return False
    actions = [a for a in (td.get("actions") or []) if isinstance(a, dict)]
    if actions and any(str(a.get("kind") or "").strip().lower() in _SUBMIT_TAP_KINDS for a in actions):
        return False
    inv = str(td.get("inventory_item_id") or "")
    if inv.startswith("functional_scenario:") and state_kinds and kinds.issubset(
        state_kinds | {"visible", "no_unintended_navigation", "stays_on_screen"}
    ):
        return True
    return bool(state_kinds) and not actions


def repair_pre_submit_destination_misapplication(
    db: Session,
    project_id: int,
    *,
    case_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Remove post-submit Home/destination oracles mistakenly merged onto pre-input state cases."""
    stmt = select(TestCase).where(TestCase.project_id == project_id)
    if case_ids:
        stmt = stmt.where(TestCase.case_id.in_(case_ids))
    updated: list[str] = []
    for tc in db.scalars(stmt).all():
        if not is_active_case(tc):
            continue
        raw_td = tc.test_data
        try:
            td = json.loads(raw_td) if isinstance(raw_td, str) and raw_td.strip() else {}
        except Exception:
            td = {}
        if not isinstance(td, dict) or not _is_pre_submit_control_state_case(tc, td):
            continue
        assertions = [a for a in (td.get("assertions") or []) if isinstance(a, dict)]
        kept: list[Any] = []
        for a in assertions:
            kind = str(a.get("kind") or "").strip().lower()
            sc = str(a.get("screen_code") or "").upper()
            if a.get("behavioral_oracle") == "approved_destination_state":
                continue
            if kind == "screen_visible" and sc.startswith("CR_"):
                continue
            kept.append(a)
        source_screen = db.get(Screen, tc.screen_id) if tc.screen_id else None
        source_code = source_screen.screen_code if source_screen else None
        changed = False
        if len(kept) != len(assertions):
            td["assertions"] = kept
            changed = True
        if source_code and list(td.get("expected_screens") or []) != [source_code]:
            td["expected_screens"] = [source_code]
            changed = True
        exp = tc.expected_result or ""
        new_exp_lines = []
        for line in exp.splitlines():
            low = line.lower()
            if re.search(r"\bnavigat(?:e|es|ion)\b.{0,30}\bcr_\d", low):
                continue
            if "permission popup" in low and "home" in low:
                continue
            if "does not navigate back to on_02" in low:
                continue
            new_exp_lines.append(line)
        new_exp = "\n".join(l.strip() for l in new_exp_lines if l.strip()).strip()
        if new_exp != exp:
            tc.expected_result = new_exp
            changed = True
        steps = tc.steps or ""
        new_steps_lines = [
            ln
            for ln in steps.splitlines()
            if not (
                (
                    "permission popup" in ln.lower()
                    and re.search(r"\b(?:home|cr_\d|logged[ -]?in)\b", ln, re.IGNORECASE)
                )
                or "verify arrival on 'cr_" in ln.lower()
                or "verify logged-in home" in ln.lower()
            )
        ]
        new_steps = "\n".join(ln.rstrip() for ln in new_steps_lines if ln.strip()).strip()
        if new_steps != steps:
            tc.steps = new_steps
            changed = True
        meta = td.get("metadata") if isinstance(td.get("metadata"), dict) else {}
        meta_popped = False
        for stale_key in ("qa_destination_rule_id", "qa_destination_resolution_source"):
            if meta.pop(stale_key, None) is not None:
                meta_popped = True
        if meta_popped:
            td["metadata"] = meta
            changed = True
        if changed:
            tc.test_data = json.dumps(td, ensure_ascii=False)
            updated.append(tc.case_id)
    if updated:
        from app.services.script_generator import mark_scripts_outdated

        mark_scripts_outdated(db, project_id, updated, reason="outdated:pre_submit_destination_repair")
        db.flush()
    return {"updated_cases": sorted(set(updated))}


def reconcile_approved_destination_clarifications(
    db: Session,
    project_id: int,
) -> dict[str, Any]:
    """Apply approved QA destination/permission clarifications to matching active cases and nav flows."""
    approved_qas = list(
        db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.status == "approved",
            ).order_by(QAClarification.id)
        ).all()
    )
    if not approved_qas:
        return {"updated_cases": [], "updated_nav_flows": [], "clarification_ids": []}

    screens = list(db.scalars(select(Screen).where(Screen.project_id == project_id)).all())
    by_id = {s.id: s for s in screens}
    by_code: dict[str, Screen] = {}
    for sc in screens:
        if sc.screen_code:
            by_code[sc.screen_code.upper()] = sc
            by_code.setdefault(sc.screen_code.split("__")[0].upper(), sc)

    active_cases = [
        tc
        for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all()
        if is_active_case(tc)
    ]
    cases_by_cid = {(tc.case_id or "").upper(): tc for tc in active_cases if tc.case_id}
    nav_flows = list(db.scalars(select(NavFlow).where(NavFlow.project_id == project_id)).all())

    updated_cases: list[str] = []
    updated_nav_flows: list[int] = []
    applied_qa_ids: list[int] = []

    for qa in approved_qas:
        ans = (qa.answer or "").strip()
        if not ans:
            continue
        dest_m = _NAV_DEST_CODE_RE.search(ans)
        if not dest_m:
            continue
        target_base = dest_m.group("code").upper()
        target_screen = by_code.get(target_base)
        if not target_screen or not target_screen.screen_code:
            continue
        forb_m = _FORBIDDEN_DEST_RE.search(ans)
        forbidden_base = forb_m.group("code").upper() if forb_m else ""
        explicit_cids = [m.upper() for m in _EXPLICIT_CASE_ID_RE.findall(ans)]
        if not explicit_cids and not forbidden_base:
            continue
        perm_needed = bool(_PERM_POPUP_RE.search(ans))

        # Identify target cases strictly from explicit QA mentions or positive cases pointing to forbidden_base
        matched_cases: list[TestCase] = []
        seen_cids: set[str] = set()
        for cid in explicit_cids:
            tc = cases_by_cid.get(cid)
            if tc is not None and tc.case_id not in seen_cids:
                raw_td = tc.test_data
                try:
                    td_probe = json.loads(raw_td) if isinstance(raw_td, str) and raw_td.strip() else {}
                except Exception:
                    td_probe = {}
                if _is_pre_submit_control_state_case(tc, td_probe if isinstance(td_probe, dict) else {}):
                    continue
                matched_cases.append(tc)
                seen_cids.add(tc.case_id)
        qa_screen = by_id.get(qa.screen_id) if qa.screen_id else None
        qa_sc_code = (qa_screen.screen_code or "").split("__")[0].upper() if qa_screen else ""
        _fg_m = re.match(r"^([A-Z]{2,5}_\d{2})", qa_sc_code)
        qa_prefix = _fg_m.group(1) if _fg_m else qa_sc_code
        for tc in active_cases:
            if tc.case_id in seen_cids:
                continue
            if not forbidden_base:
                continue
            raw_td = tc.test_data
            if isinstance(raw_td, str):
                try:
                    td = json.loads(raw_td) if raw_td.strip() else {}
                except Exception:
                    td = {}
            elif isinstance(raw_td, dict):
                td = dict(raw_td)
            else:
                td = {}
            meta = td.get("metadata") if isinstance(td.get("metadata"), dict) else {}
            scen_type = str(meta.get("scenario_type") or "").lower()
            cat = (tc.test_type or td.get("category") or "").lower()
            if cat not in {"positive", "functional"}:
                continue
            if scen_type and scen_type not in {"positive", "functional"}:
                continue
            tc_screen = by_id.get(tc.screen_id) if tc.screen_id else None
            tc_code = (tc_screen.screen_code or "").split("__")[0].upper() if tc_screen else ""
            if qa.screen_id and tc.screen_id != qa.screen_id and not (qa_prefix and tc_code.startswith(qa_prefix)):
                continue
            exp_codes = [str(x).split("__")[0].upper() for x in (td.get("expected_screens") or [])]
            asrt_codes = [
                str(a.get("screen_code") or "").split("__")[0].upper()
                for a in (td.get("assertions") or [])
                if isinstance(a, dict) and a.get("kind") == "screen_visible"
            ]
            if forbidden_base in exp_codes or forbidden_base in asrt_codes:
                if _is_pre_submit_control_state_case(tc, td):
                    continue
                matched_cases.append(tc)
                seen_cids.add(tc.case_id)

        if not matched_cases:
            continue

        # Ensure matching NavFlow edge(s) to target_screen carry QA approval metadata
        for nf in nav_flows:
            if nf.to_screen_id != target_screen.id:
                continue
            src_sc = by_id.get(nf.from_screen_id) if nf.from_screen_id else None
            src_code = (src_sc.screen_code or "").split("__")[0].upper() if src_sc else ""
            if qa.screen_id and nf.from_screen_id != qa.screen_id and not (qa_prefix and src_code.startswith(qa_prefix)):
                continue
            raw_sj = nf.steps_json
            if isinstance(raw_sj, str):
                try:
                    sj = json.loads(raw_sj) if raw_sj.strip() else {}
                except Exception:
                    sj = {}
            elif isinstance(raw_sj, dict):
                sj = dict(raw_sj)
            else:
                sj = {}
            if sj.get("superseded_by"):
                continue
            if sj.get("qa_clarification_id") != qa.id or not sj.get("approved"):
                sj["approved"] = True
                sj["status"] = "approved"
                sj["qa_clarification_id"] = qa.id
                sj.setdefault("resolution_source", "Manual QA Approval")
                nf.steps_json = json.dumps(sj, ensure_ascii=False)
                updated_nav_flows.append(nf.id)

        target_label = f"{target_screen.name} [{target_base}]" if target_screen.name else target_base
        for tc in matched_cases:
            raw_td = tc.test_data
            if isinstance(raw_td, str):
                try:
                    td = json.loads(raw_td) if raw_td.strip() else {}
                except Exception:
                    td = {}
            elif isinstance(raw_td, dict):
                td = dict(raw_td)
            else:
                td = {}
            prev_steps = tc.steps or ""
            prev_exp = tc.expected_result or ""
            changed = False

            if list(td.get("expected_screens") or []) != [target_screen.screen_code]:
                td["expected_screens"] = [target_screen.screen_code]
                changed = True

            assertions = list(td.get("assertions") or [])
            has_target_vis = False
            new_assertions: list[Any] = []
            for item in assertions:
                if not isinstance(item, dict):
                    new_assertions.append(item)
                    continue
                a = dict(item)
                if a.get("kind") == "screen_visible":
                    acode = str(a.get("screen_code") or "").split("__")[0].upper()
                    if (forbidden_base and acode == forbidden_base) or acode == target_base:
                        a["screen_code"] = target_screen.screen_code
                        if perm_needed:
                            a["handle_os_permissions"] = True
                        has_target_vis = True
                new_assertions.append(a)
            if not has_target_vis:
                new_assertions.append(
                    {
                        "kind": "screen_visible",
                        "screen_code": target_screen.screen_code,
                        **({"handle_os_permissions": True} if perm_needed else {}),
                    }
                )
            if new_assertions != assertions:
                td["assertions"] = new_assertions
                changed = True

            exp_text = tc.expected_result or ""
            if forbidden_base:
                exp_text = re.sub(
                    rf"'[^'\n]*\[{re.escape(forbidden_base)}\][^'\n]*'",
                    f"'{target_label}'",
                    exp_text,
                    flags=re.I,
                )
                exp_text = re.sub(
                    rf"(?<!not )(?<!not navigate back to )navigates\s+to\s+['\"]?{re.escape(forbidden_base)}(?:_[^\n'\"]*)?['\"]?",
                    f"navigates to '{target_label}'",
                    exp_text,
                    flags=re.I,
                )
            if target_base not in exp_text.upper():
                exp_text = (exp_text.rstrip() + f"\n- App navigates to '{target_label}'.").strip()
            if perm_needed and "permission popup" not in exp_text.lower():
                exp_text = (
                    exp_text.rstrip()
                    + "\n- If a system permission popup appears before reaching Home, handle it by tapping Allow where applicable, then verify logged-in Home with approved platform-specific locators."
                )
            if forbidden_base and f"not navigate back to {forbidden_base.lower()}" not in exp_text.lower():
                exp_text = (
                    exp_text.rstrip()
                    + f"\n- Application does not navigate back to {forbidden_base} after completion."
                )
            if exp_text != (tc.expected_result or ""):
                tc.expected_result = exp_text
                changed = True

            steps_text = tc.steps or ""
            if perm_needed and "permission popup" not in steps_text.lower():
                steps_text = (
                    steps_text.rstrip()
                    + f"\n- Handle any applicable system permission popup by tapping Allow, then verify arrival on '{target_label}'."
                )
            elif target_base not in steps_text.upper():
                steps_text = steps_text.rstrip() + f"\n- Verify arrival on '{target_label}'."
            if steps_text != (tc.steps or ""):
                tc.steps = steps_text
                changed = True

            meta = dict(td.get("metadata") or {}) if isinstance(td.get("metadata"), dict) else {}
            if meta.get("qa_destination_rule_id") != qa.id or changed:
                meta["qa_destination_rule_id"] = qa.id
                meta["qa_destination_resolution_source"] = "Manual QA Approval"
                if perm_needed:
                    meta["permission_handling_required"] = True
                log = list(meta.get("approval_change_log") or [])
                log.append(
                    {
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "rule": f"QA-{qa.id}",
                        "fields": ["test_data.expected_screens", "test_data.assertions", "steps", "expected_result"],
                        "previous_steps": prev_steps,
                        "previous_expected_result": prev_exp,
                    }
                )
                meta["approval_change_log"] = log[-10:]
                td["metadata"] = meta
                tc.test_data = json.dumps(td, ensure_ascii=False)
                changed = True

            if changed:
                updated_cases.append(tc.case_id)
                applied_qa_ids.append(qa.id)

    if updated_cases:
        from app.services.script_generator import mark_scripts_outdated

        mark_scripts_outdated(
            db,
            project_id,
            updated_cases,
            reason="outdated:qa_destination_reconciled",
        )
        db.flush()

    return {
        "updated_cases": sorted(set(updated_cases)),
        "updated_nav_flows": sorted(set(updated_nav_flows)),
        "clarification_ids": sorted(set(applied_qa_ids)),
    }


def reconcile_project_test_case_rules(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    case_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Canonical mapping, platform columns, NAV/QA auto-dismiss, optional per-case IDs."""
    canonical_changed = reconcile_project_canonical_mappings(db, project_id, platform=platform, case_ids=case_ids)
    dismissed_mapping = reconcile_internal_mapping_clarifications(db, project_id)
    dismissed_locator = reconcile_ordinary_locator_clarifications(db, project_id)
    dismissed_orphan = reconcile_orphan_case_clarifications(db, project_id)
    dest_repaired = repair_pre_submit_destination_misapplication(db, project_id, case_ids=case_ids)
    dest_reconciled = reconcile_approved_destination_clarifications(db, project_id)
    # Record platform / nav status without rewriting approved case text (preserves approvals).
    nav_results: dict[str, Any] = {}
    for plat in ("android", "ios"):
        nav_results[plat] = apply_nav_path_rule(
            db,
            project_id,
            platform=plat,
            correct=False,
            create_clarifications=False,
            case_ids=case_ids,
            actor="rule_reconcile",
        )
    from app.models import TestCase as TC
    from app.services.navigation_completeness import STATUS_NOT_APPLICABLE, validate_case, _record_status
    from app.services.portal_platform import apply_platform_status_columns
    from app.services.test_case_sequence import build_sequence_context

    from app.services.navigation_completeness import refresh_approved_nav_text

    nav_text = refresh_approved_nav_text(db, project_id, platform=platform, actor="rule_reconcile")

    for plat in ("android", "ios"):
        ctx = build_sequence_context(db, project_id, platform=plat)
        stmt = select(TC).where(TC.project_id == project_id)
        if case_ids:
            stmt = stmt.where(TC.case_id.in_(case_ids))
        for tc in db.scalars(stmt).all():
            v = validate_case(ctx, tc)
            if v["status"] == STATUS_NOT_APPLICABLE:
                apply_platform_status_columns(tc, plat, v.get("platform_applicability") or {})
            _record_status(tc, v)
    active_n = sum(
        1
        for r in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all()
        if is_active_case(r)
    )
    return {
        "project_id": project_id,
        "platform": platform,
        "active_cases": active_n,
        "canonical_mappings_updated": canonical_changed,
        "qa_dismissed_mapping": dismissed_mapping,
        "qa_dismissed_ordinary_locator": dismissed_locator,
        "qa_dismissed_orphan_case": dismissed_orphan,
        "pre_submit_destination_repair": dest_repaired,
        "destination_clarifications": dest_reconciled,
        "nav_path": nav_results,
        "nav_text_refresh": nav_text,
    }
