"""Canonical DFD edge-to-case and requirement-to-case coverage audit (per platform)."""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    DfdNavigationEdge,
    DfdVersion,
    Element,
    GeneratedScript,
    NavFlow,
    RequirementMapping,
    Screen,
    TestCase,
)
from app.services.dfd_canonical import extract_platform_tag, parse_canonical_action
from app.services.universal_tc_rules import (
    canonical_logical_form_key,
    classify_screen_state,
    detect_screen_platform,
    is_active_case,
)

_NON_APPLICABLE_BLOCKED_RE = re.compile(
    r"\b(?:tap\s+['\"](?:email already in use|invalid email format|email not tied to an account|"
    r"invalid email|invalid password|other sign up failure|other log in failure)['\"])\b",
    re.IGNORECASE,
)


def _loads(raw: str | None, default: Any = None) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _edge_behavior_category(e: DfdNavigationEdge, sem_role: str) -> str:
    low = (e.label or "").strip().lower()
    act = (e.action or "").strip().lower()
    direction = (e.direction or "").strip().lower()
    if sem_role == "external_flow":
        return "external_flow"
    if sem_role == "automatic_transition" or act == "auto":
        return "auto_transition"
    if act in ("swipe", "swipe_or_tap"):
        if direction == "right" or "swipe right" in low:
            return "backward_swipe"
        return "forward_swipe"
    if "show password" in low or "hide password" in low:
        return "show_hide_password"
    if act == "back" or low.startswith(("back", "got it / back", "got it! / back")):
        return "back_navigation"
    if sem_role == "validation_outcome" or e.edge_type == "error":
        return "validation_outcome"
    if (
        "retry" in low
        or "correct email" in low
        or "correct password" in low
        or "correct details" in low
        or "change email" in low
    ):
        return "recovery_retry"
    if sem_role == "state_change" or "sign up succeeds" in low or "log in succeeds" in low:
        return "auth_success"
    if "guest" in (e.target_name or "").lower() or "sign up later" in low or "continue without logging in" in low or "cr_01b" in (e.target_name or "").lower():
        return "guest_home"
    if sem_role in ("input", "condition") or act == "input":
        return "form_input_focus"
    return "navigation"


def _case_platform_applies(tc: TestCase, screen: Screen | None, platform: str) -> bool:
    plat = platform.lower()
    col_val = (tc.android_status if plat == "android" else tc.ios_status) or ""
    if col_val.strip().lower() == "not_applicable":
        return False
    if screen is not None:
        sp = detect_screen_platform(screen)
        if sp in ("android", "ios") and sp != plat:
            return False
    td = _loads(tc.test_data, {})
    meta = td.get("metadata") if isinstance(td, dict) and isinstance(td.get("metadata"), dict) else {}
    pvar = str(meta.get("platform_variant") or "").strip().lower()
    if pvar in ("android", "ios") and pvar != plat:
        return False
    return True


def _is_automation_pending_case(
    tc: TestCase,
    script_by_key: dict[tuple[str, str], GeneratedScript],
    platform: str,
) -> bool:
    feas = str((_loads(tc.test_data, {}) or {}).get("automation_feasible") or "").strip().lower()
    if feas in ("manual only", "partially automatable"):
        return True
    readiness = (tc.automation_readiness or "").lower()
    if "needs_locators" in readiness or "blocked" in readiness or "manual" in readiness:
        return True
    scr = script_by_key.get((tc.case_id, platform.lower()))
    if scr is None:
        return True
    sem = _loads(scr.semantic_json, {}) or {}
    if sem.get("blocked_reasons") or sem.get("missing_locators") or sem.get("unsupported_steps"):
        return True
    return False


def audit_case_validity_and_duplicates(
    screens_by_id: dict[int, Screen],
    elements_by_screen: dict[int, list[Element]],
    cases: list[TestCase],
) -> dict[str, Any]:
    """Deterministically detect misplaced visual-state Field Validation cases,
    condition-as-tap navigation defects, and semantic duplicates across all cases.
    """
    screen_states = {
        sid: classify_screen_state(scr, elements_by_screen.get(sid, []))
        for sid, scr in screens_by_id.items()
    }
    invalid_cases: list[dict[str, Any]] = []
    seen_logical_fv: dict[tuple[str, str, str, str], str] = {}
    seen_title_key: dict[tuple[int | None, str, str, str], str] = {}
    duplicates: list[dict[str, Any]] = []

    for tc in sorted(cases, key=lambda c: c.id):
        if not is_active_case(tc):
            continue
        td = _loads(tc.test_data, {}) or {}
        meta = td.get("metadata") if isinstance(td.get("metadata"), dict) else {}
        st = screen_states.get(tc.screen_id) if tc.screen_id is not None else None
        reasons: list[str] = []

        if (tc.test_type or "").strip().lower() == "field validation" and st is not None:
            if st["state"] != "editable_form":
                reasons.append(f"field_validation_on_{st['state']}_state")

        if _NON_APPLICABLE_BLOCKED_RE.search(tc.steps or ""):
            reasons.append("condition_converted_to_tap_in_steps")
        else:
            for nav_step in td.get("navigation_path") or []:
                if isinstance(nav_step, dict) and nav_step.get("kind") == "tap" and not nav_step.get("strategy"):
                    tname = str(nav_step.get("trigger_name") or "").lower()
                    if any(
                        kw in tname
                        for kw in (
                            "already in use",
                            "invalid email",
                            "invalid password",
                            "not tied to an account",
                            "failure",
                        )
                    ):
                        reasons.append("condition_converted_to_tap_in_nav_path")
                        break

        if reasons:
            invalid_cases.append(
                {
                    "case_id": tc.case_id,
                    "title": tc.title,
                    "test_type": tc.test_type,
                    "screen_id": tc.screen_id,
                    "screen_state": st["state"] if st else None,
                    "approval_status": tc.approval_status,
                    "reasons": reasons,
                }
            )

        # Duplicate detection across visual states of the same logical form
        scr = screens_by_id.get(tc.screen_id) if tc.screen_id is not None else None
        plat = str(meta.get("platform_variant") or (detect_screen_platform(scr) if scr else "both")).lower()
        tt = (tc.test_type or "").strip().lower()
        if tt == "field validation" and scr is not None:
            fkey = canonical_logical_form_key(scr)
            req_locs = td.get("required_locator_keys") or []
            ctrl = str(req_locs[0] if req_locs else meta.get("element_id") or "").lower()
            part = str(meta.get("partition") or meta.get("validation_kind") or tc.title or "").lower()
            lkey = (fkey[0], fkey[1], ctrl, part)
            if lkey in seen_logical_fv:
                duplicates.append(
                    {
                        "case_id": tc.case_id,
                        "duplicate_of": seen_logical_fv[lkey],
                        "screen_id": tc.screen_id,
                        "title": tc.title,
                        "reason": "duplicate_logical_form_field_validation",
                    }
                )
            else:
                seen_logical_fv[lkey] = tc.case_id
        else:
            nt = re.sub(r"\s+", " ", (tc.title or "").strip().lower())
            tkey = (tc.screen_id, plat, tt, nt)
            if tkey in seen_title_key:
                duplicates.append(
                    {
                        "case_id": tc.case_id,
                        "duplicate_of": seen_title_key[tkey],
                        "screen_id": tc.screen_id,
                        "title": tc.title,
                        "reason": "duplicate_screen_title_type",
                    }
                )
            else:
                seen_title_key[tkey] = tc.case_id

    return {
        "screen_states": {
            sid: {"screen_name": screens_by_id[sid].name, **info}
            for sid, info in screen_states.items()
        },
        "invalid_cases": invalid_cases,
        "invalid_case_ids": {c["case_id"] for c in invalid_cases},
        "duplicates": duplicates,
        "duplicate_case_ids": {d["case_id"] for d in duplicates},
    }


def audit_dfd_coverage(
    db: Session,
    project_id: int,
    *,
    version_id: int | None = None,
) -> dict[str, Any]:
    """Build per-platform canonical DFD edge-to-case and requirement-to-case coverage matrices."""
    if version_id is not None:
        version = db.get(DfdVersion, version_id)
    else:
        version = db.scalar(
            select(DfdVersion)
            .where(DfdVersion.project_id == project_id, DfdVersion.approval_status == "approved")
            .order_by(DfdVersion.version_no.desc(), DfdVersion.id.desc())
        )
        if version is None:
            version = db.scalar(
                select(DfdVersion)
                .where(DfdVersion.project_id == project_id)
                .order_by(DfdVersion.version_no.desc(), DfdVersion.id.desc())
            )

    screens = [
        s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
        if s.removed_at is None
    ]
    screens_by_id = {int(s.id): s for s in screens}
    elements_by_screen: dict[int, list[Element]] = {sid: [] for sid in screens_by_id}
    for el in db.scalars(select(Element).where(Element.project_id == project_id)).all():
        if el.screen_id in elements_by_screen:
            elements_by_screen[el.screen_id].append(el)

    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    active_cases = [c for c in cases if is_active_case(c)]
    scripts = list(db.scalars(select(GeneratedScript).where(GeneratedScript.project_id == project_id)).all())
    script_by_key = {(s.case_id, (s.platform or "android").lower()): s for s in scripts}

    case_audit = audit_case_validity_and_duplicates(screens_by_id, elements_by_screen, active_cases)
    invalid_cids = case_audit["invalid_case_ids"]
    dup_cids = case_audit["duplicate_case_ids"]
    valid_cases = [c for c in active_cases if c.case_id not in invalid_cids]

    edges = (
        list(
            db.scalars(
                select(DfdNavigationEdge)
                .where(DfdNavigationEdge.version_id == version.id)
                .order_by(DfdNavigationEdge.seq, DfdNavigationEdge.id)
            ).all()
        )
        if version is not None
        else []
    )

    flows_by_id = {
        int(f.id): f for f in db.scalars(select(NavFlow).where(NavFlow.project_id == project_id)).all()
    }

    # Index valid cases by transition links & navigation paths
    case_direct_pairs: dict[str, set[tuple[int, int]]] = {}
    case_direct_flow_ids: dict[str, set[int]] = {}
    case_traversed_flow_ids: dict[str, set[int]] = {}
    case_meta_by_id: dict[str, dict[str, Any]] = {}

    for tc in valid_cases:
        td = _loads(tc.test_data, {}) or {}
        meta = td.get("metadata") if isinstance(td.get("metadata"), dict) else {}
        case_meta_by_id[tc.case_id] = {"td": td, "meta": meta, "tc": tc}
        nav_path = [s for s in (td.get("navigation_path") or []) if isinstance(s, dict)]
        flow_ids_in_path = [int(s["flow_id"]) for s in nav_path if s.get("flow_id") is not None]
        case_traversed_flow_ids[tc.case_id] = set(flow_ids_in_path)
        direct_fids: set[int] = set()
        direct_pairs: set[tuple[int, int]] = set()

        tt_low = (tc.test_type or "").strip().lower()
        if tt_low == "transition" and nav_path:
            # Final transition step before sync_target directly tests that incoming edge
            for st in reversed(nav_path):
                if st.get("from_screen_id") and st.get("to_screen_id"):
                    if st.get("flow_id") is not None:
                        direct_fids.add(int(st["flow_id"]))
                    direct_pairs.add((int(st["from_screen_id"]), int(st["to_screen_id"])))
                    break
        for act in td.get("actions") or []:
            if not isinstance(act, dict):
                continue
            if act.get("flow_id") is not None:
                direct_fids.add(int(act["flow_id"]))
            if act.get("kind") == "verify_figma_transition" and tc.screen_id and act.get("destination_screen_id"):
                direct_pairs.add((int(tc.screen_id), int(act["destination_screen_id"])))
        if tc.screen_id and td.get("expected_screens"):
            # Functional / positive / negative case expecting transition to destination screen
            code_to_id = {(s.screen_code or "").upper(): int(s.id) for s in screens if s.screen_code}
            for code in td.get("expected_screens") or []:
                dst_id = code_to_id.get(str(code).upper())
                if dst_id and dst_id != tc.screen_id:
                    direct_pairs.add((int(tc.screen_id), dst_id))
        case_direct_flow_ids[tc.case_id] = direct_fids
        case_direct_pairs[tc.case_id] = direct_pairs

    def _edge_platform(e: DfdNavigationEdge) -> str:
        comp = _loads(e.comparison_json, {}) or {}
        canon = comp.get("canonical") if isinstance(comp.get("canonical"), dict) else {}
        p = str(canon.get("platform") or "").strip().lower()
        if p in ("android", "ios"):
            return p
        src_scr = screens_by_id.get(e.source_screen_id) if e.source_screen_id else None
        dst_scr = screens_by_id.get(e.target_screen_id) if e.target_screen_id else None
        sp = extract_platform_tag(src_scr.name if src_scr else e.source_name)
        dp = extract_platform_tag(dst_scr.name if dst_scr else e.target_name)
        if "android" in (sp, dp) and "ios" not in (sp, dp):
            return "android"
        if "ios" in (sp, dp) and "android" not in (sp, dp):
            return "ios"
        return "shared"

    platform_matrices: dict[str, dict[str, Any]] = {}
    for plat in ("android", "ios"):
        rows: list[dict[str, Any]] = []
        counts = {
            "total_edges": 0,
            "excluded_start_markers": 0,
            "excluded_non_applicable": 0,
            "excluded_unsupported": 0,
            "excluded_inferred_unconfirmed": 0,
            "applicable_documented_denominator": 0,
            "covered": 0,
            "automation_pending": 0,
            "missing": 0,
            "duplicate": 0,
        }
        behavior_summary: dict[str, dict[str, int]] = {}

        for e in edges:
            counts["total_edges"] += 1
            if e.is_start:
                counts["excluded_start_markers"] += 1
                continue
            comp = _loads(e.comparison_json, {}) or {}
            canon_prev = comp.get("canonical") if isinstance(comp.get("canonical"), dict) else {}
            dashed = bool(canon_prev.get("dashed") or e.edge_type == "alternative")
            parsed = parse_canonical_action(
                label=e.label,
                raw_action=e.action,
                raw_direction=e.direction,
                raw_condition=e.condition,
                raw_outcome=e.outcome,
                raw_platform=canon_prev.get("platform"),
                dashed=dashed,
                target_name=e.target_name,
                source_name=e.source_name,
            )
            sem_role = str(canon_prev.get("semantic_role") or parsed.get("semantic_role") or "user_action")
            doc_status = str(canon_prev.get("documentation_status") or ("inferred" if dashed else "documented"))
            e_plat = _edge_platform(e)
            behavior = _edge_behavior_category(e, sem_role)

            is_unsupported = (
                "not designed" in (e.target_name or "").lower()
                or "outside supplied design" in (e.target_name or "").lower()
                or e.target_screen_id is None
                or e.source_screen_id is None
            )
            is_inferred_unconfirmed = dashed and (e.status or "") != "approved"
            is_non_applicable = e_plat in ("android", "ios") and e_plat != plat

            direct_hits: list[str] = []
            traversed_hits: list[str] = []
            if not is_non_applicable and not is_unsupported:
                for tc in valid_cases:
                    scr = screens_by_id.get(tc.screen_id) if tc.screen_id else None
                    if not _case_platform_applies(tc, scr, plat):
                        continue
                    fids = case_direct_flow_ids[tc.case_id]
                    pairs = case_direct_pairs[tc.case_id]
                    tfids = case_traversed_flow_ids[tc.case_id]
                    matched_fid = e.nav_flow_id is not None and e.nav_flow_id in fids
                    matched_pair = (
                        e.source_screen_id is not None
                        and e.target_screen_id is not None
                        and (e.source_screen_id, e.target_screen_id) in pairs
                    )
                    if matched_fid or matched_pair:
                        direct_hits.append(tc.case_id)
                    elif e.nav_flow_id is not None and e.nav_flow_id in tfids:
                        traversed_hits.append(tc.case_id)

            if is_non_applicable:
                status = "non_applicable"
                counts["excluded_non_applicable"] += 1
            elif is_unsupported:
                status = "unsupported"
                counts["excluded_unsupported"] += 1
            elif is_inferred_unconfirmed:
                status = "inferred_unconfirmed"
                counts["excluded_inferred_unconfirmed"] += 1
            else:
                counts["applicable_documented_denominator"] += 1
                if not direct_hits:
                    status = "missing"
                    counts["missing"] += 1
                else:
                    non_dup_hits = [cid for cid in direct_hits if cid not in dup_cids]
                    auto_ready = [
                        cid
                        for cid in (non_dup_hits or direct_hits)
                        if not _is_automation_pending_case(case_meta_by_id[cid]["tc"], script_by_key, plat)
                    ]
                    if len(direct_hits) > 1 and any(cid in dup_cids for cid in direct_hits):
                        status = "duplicate"
                        counts["duplicate"] += 1
                    elif auto_ready:
                        status = "covered"
                        counts["covered"] += 1
                    else:
                        status = "automation_pending"
                        counts["automation_pending"] += 1

                bs = behavior_summary.setdefault(
                    behavior, {"total": 0, "covered": 0, "automation_pending": 0, "missing": 0, "duplicate": 0}
                )
                bs["total"] += 1
                bs[status] = bs.get(status, 0) + 1

            rows.append(
                {
                    "edge_id": e.id,
                    "seq": e.seq,
                    "connector_node_id": canon_prev.get("connector_node_id"),
                    "source": e.source_name,
                    "target": e.target_name,
                    "source_screen_id": e.source_screen_id,
                    "target_screen_id": e.target_screen_id,
                    "label": e.label,
                    "action": parsed["action"],
                    "semantic_role": sem_role,
                    "behavior_category": behavior,
                    "direction": e.direction,
                    "edge_type": e.edge_type,
                    "documentation_status": doc_status,
                    "dashed": dashed,
                    "edge_platform": e_plat,
                    "status": status,
                    "direct_case_ids": direct_hits,
                    "traversed_only_case_ids": traversed_hits,
                    "nav_flow_id": e.nav_flow_id,
                }
            )

        denom = counts["applicable_documented_denominator"]
        covered_design = counts["covered"] + counts["automation_pending"] + counts["duplicate"]
        counts["design_coverage_pct"] = round((100.0 * covered_design / denom), 1) if denom else 0.0
        counts["automation_ready_pct"] = round((100.0 * counts["covered"] / denom), 1) if denom else 0.0
        platform_matrices[plat] = {
            "summary": counts,
            "by_behavior": behavior_summary,
            "edges": rows,
        }

    # Per-platform Requirement-to-Case Matrix
    reqs = list(db.scalars(select(RequirementMapping).where(RequirementMapping.project_id == project_id)).all())
    req_matrices: dict[str, dict[str, Any]] = {}
    for plat in ("android", "ios"):
        req_rows: list[dict[str, Any]] = []
        rcounts = {"total": len(reqs), "covered": 0, "automation_pending": 0, "missing": 0, "non_applicable": 0}
        for req in reqs:
            r_plat = extract_platform_tag(f"{req.title or ''} {req.rule_details or ''} {req.screen_code or ''}")
            if r_plat in ("android", "ios") and r_plat != plat:
                req_rows.append({"requirement_code": req.requirement_code, "title": req.title, "status": "non_applicable", "case_ids": []})
                rcounts["non_applicable"] += 1
                continue
            hits: list[str] = []
            for tc in valid_cases:
                scr = screens_by_id.get(tc.screen_id) if tc.screen_id else None
                if not _case_platform_applies(tc, scr, plat):
                    continue
                td = case_meta_by_id[tc.case_id]["td"]
                iids = " ".join(str(x) for x in ([td.get("inventory_item_id"), *(td.get("inventory_item_ids") or [])]) if x)
                if (req.requirement_code and req.requirement_code in iids) or (
                    req.screen_code and scr and (scr.screen_code or "").lower() == req.screen_code.lower()
                ):
                    hits.append(tc.case_id)
            if not hits:
                st_r = "missing"
                rcounts["missing"] += 1
            elif any(not _is_automation_pending_case(case_meta_by_id[cid]["tc"], script_by_key, plat) for cid in hits):
                st_r = "covered"
                rcounts["covered"] += 1
            else:
                st_r = "automation_pending"
                rcounts["automation_pending"] += 1
            req_rows.append(
                {
                    "requirement_code": req.requirement_code,
                    "title": req.title,
                    "screen_code": req.screen_code,
                    "status": st_r,
                    "case_ids": hits,
                }
            )
        req_matrices[plat] = {"summary": rcounts, "requirements": req_rows}

    return {
        "project_id": project_id,
        "dfd_version": {
            "id": version.id if version else None,
            "version_no": version.version_no if version else None,
            "filename": version.filename if version else None,
            "approval_status": version.approval_status if version else None,
        },
        "screen_count": len(screens),
        "screen_state_breakdown": {
            st: sum(1 for info in case_audit["screen_states"].values() if info["state"] == st)
            for st in ("normal", "editable_form", "keyboard_input", "filled_form", "error", "transient", "end_state", "not_designed")
        },
        "case_audit": {
            "active_cases": len(active_cases),
            "valid_cases": len(valid_cases),
            "invalid_case_count": len(case_audit["invalid_cases"]),
            "duplicate_count": len(case_audit["duplicates"]),
            "invalid_cases": case_audit["invalid_cases"],
            "duplicates": case_audit["duplicates"],
        },
        "dfd_edge_matrix": platform_matrices,
        "requirement_matrix": req_matrices,
        "notes": "Screen count alone never implies edge or behavior coverage; denominators exclude only non-applicable/unsupported/inferred-unconfirmed edges with explicit counts.",
    }


def reconcile_project_dfd_cases(
    db: Session,
    project_id: int,
    *,
    dry_run: bool = True,
    extra_script_case_ids: list[str] | None = None,
    platform: str = "android",
) -> dict[str, Any]:
    """Deterministically reconcile DFD edge semantics, flag invalid/duplicate visual-state cases,
    repair affected valid NAV_PATHs, and regenerate ONLY affected scripts.

    Preserves valid case IDs, existing QA approvals (keeps approval_status independent
    of automation readiness), and all unaffected scripts.
    """
    from app.services.dfd_navigation import reapply_approved_version, reclassify_version_edges
    from app.services.script_generator import generate_script_for_case
    from app.services.test_case_rule_reconcile import reconcile_project_test_case_rules
    from app.services.universal_tc_rules import RULE_ID, invalidate_stale_scripts_for_superseded_cases

    before = audit_dfd_coverage(db, project_id)
    version = db.scalar(
        select(DfdVersion)
        .where(DfdVersion.project_id == project_id, DfdVersion.approval_status == "approved")
        .order_by(DfdVersion.version_no.desc(), DfdVersion.id.desc())
    )
    dfd_reclass = 0
    dfd_reapply = None
    if version is not None:
        if not dry_run:
            dfd_reclass = reclassify_version_edges(db, version)
            dfd_reapply = reapply_approved_version(
                db, version, actor="p0_reconcile", accept_suggested=False, create_questions=False
            )

    screens_by_id = {
        int(s.id): s
        for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
        if s.removed_at is None
    }
    elements_by_screen: dict[int, list[Element]] = {sid: [] for sid in screens_by_id}
    for el in db.scalars(select(Element).where(Element.project_id == project_id)).all():
        if el.screen_id in elements_by_screen:
            elements_by_screen[el.screen_id].append(el)
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    active_cases = [c for c in cases if is_active_case(c)]
    case_by_cid = {c.case_id: c for c in active_cases}
    case_audit = audit_case_validity_and_duplicates(screens_by_id, elements_by_screen, active_cases)

    # Misplaced / redundant cases to flag & supersede while preserving IDs + approvals:
    to_flag: dict[str, list[str]] = {}
    nav_repair_cids: set[str] = set()
    for inv in case_audit["invalid_cases"]:
        cid = inv["case_id"]
        reasons = list(inv["reasons"])
        fv_reasons = [r for r in reasons if r.startswith("field_validation_on_")]
        if fv_reasons:
            to_flag[cid] = reasons
        elif "condition_converted_to_tap_in_nav_path" in reasons or "condition_converted_to_tap_in_steps" in reasons:
            nav_repair_cids.add(cid)

    # Also catch duplicate Positive / Field Validation across sibling visual states (e.g. Positive on filled_form ON_04C)
    for tc in active_cases:
        if tc.case_id in to_flag:
            continue
        if (tc.test_type or "").strip().lower() == "positive" and tc.screen_id in screens_by_id:
            st = case_audit["screen_states"].get(tc.screen_id, {}).get("state")
            if st in {"filled_form", "keyboard_input", "error"}:
                to_flag[tc.case_id] = [f"positive_operation_on_{st}_state"]

    for dup in case_audit["duplicates"]:
        dcid = dup["case_id"]
        if dcid not in to_flag:
            to_flag[dcid] = [dup["reason"]]

    flagged_summary: list[dict[str, Any]] = []
    for cid, reasons in sorted(to_flag.items()):
        tc = case_by_cid.get(cid)
        if tc is None:
            continue
        is_approved = (tc.approval_status or "").strip().lower() == "approved"
        flagged_summary.append(
            {
                "case_id": cid,
                "title": tc.title,
                "approval_status": tc.approval_status,
                "reasons": reasons,
            }
        )
        if not dry_run:
            td = _loads(tc.test_data, {})
            if not isinstance(td, dict):
                td = {}
            meta = td.setdefault("metadata", {})
            meta["superseded_by_rule"] = RULE_ID
            meta["legacy_violation_reason"] = "; ".join(reasons)
            meta["review_required"] = True
            tc.test_data = json.dumps(td, ensure_ascii=False)
            if not is_approved:
                tc.automation_readiness = f"superseded|{RULE_ID}"

    stale_scripts_info: dict[str, Any] = {"stale_scripts_marked": 0}
    reconciled_nav: dict[str, Any] | None = None
    regenerated_scripts: list[dict[str, Any]] = []

    if not dry_run:
        db.commit()
        stale_scripts_info = invalidate_stale_scripts_for_superseded_cases(db, project_id, dry_run=False)
        affected_valid = sorted((nav_repair_cids - set(to_flag)) | set(extra_script_case_ids or []))
        # Filter to still-active valid cases only
        affected_valid = [
            cid for cid in affected_valid if cid in case_by_cid and is_active_case(case_by_cid[cid])
        ]
        if affected_valid:
            reconciled_nav = reconcile_project_test_case_rules(
                db, project_id, platform=platform, case_ids=affected_valid
            )
            for cid in affected_valid:
                tc = case_by_cid[cid]
                db.refresh(tc)
                sc = generate_script_for_case(db, tc, platform=platform, use_page_object_layout=False)
                sem = _loads(sc.semantic_json, {}) or {}
                regenerated_scripts.append(
                    {
                        "case_id": cid,
                        "script_id": sc.id,
                        "syntax_valid": sc.syntax_valid,
                        "blocked_reasons": sem.get("blocked_reasons") or [],
                        "path": sc.file_path,
                    }
                )
        db.flush()
        # Sync automation_feasible on active valid cases from latest non-stale script readiness
        latest_scripts: dict[str, GeneratedScript] = {}
        for sc_row in db.scalars(
            select(GeneratedScript)
            .where(
                GeneratedScript.project_id == project_id,
                GeneratedScript.platform == platform.lower(),
            )
            .order_by(GeneratedScript.id.desc())
        ).all():
            if sc_row.case_id and sc_row.case_id not in latest_scripts:
                sem_chk = _loads(sc_row.semantic_json, {}) or {}
                if not sem_chk.get("stale"):
                    latest_scripts[sc_row.case_id] = sc_row
        for cid, tc in case_by_cid.items():
            if cid in to_flag or not is_active_case(tc):
                continue
            sc_row = latest_scripts.get(cid)
            if sc_row is None or not sc_row.syntax_valid:
                continue
            sem_row = _loads(sc_row.semantic_json, {}) or {}
            if (
                not (sem_row.get("blocked_reasons") or [])
                and not (sem_row.get("missing_locators") or [])
                and not (sem_row.get("unsupported_steps") or [])
                and "blocked" not in (tc.automation_readiness or "").lower()
            ):
                td = _loads(tc.test_data, {}) or {}
                if not isinstance(td, dict):
                    td = {}
                cur_feas = str(td.get("automation_feasible") or "").strip().lower()
                if cur_feas in ("", "manual only", "partially automatable"):
                    td["automation_feasible"] = "Automatable"
                    meta = td.get("metadata") if isinstance(td.get("metadata"), dict) else {}
                    meta["automation_feasibility"] = "Automatable"
                    td["metadata"] = meta
                    tc.test_data = json.dumps(td, ensure_ascii=False)
        db.commit()

    after = audit_dfd_coverage(db, project_id) if not dry_run else before
    return {
        "project_id": project_id,
        "dry_run": dry_run,
        "dfd_edges_reclassified": dfd_reclass,
        "dfd_reapply": dfd_reapply,
        "flagged_invalid_or_duplicate_count": len(flagged_summary),
        "flagged_cases": flagged_summary,
        "stale_scripts_cleaned": stale_scripts_info,
        "nav_repaired_case_ids": sorted(nav_repair_cids - set(to_flag)),
        "reconciled_nav": reconciled_nav,
        "regenerated_scripts": regenerated_scripts,
        "before_summary": {
            "active_cases": before["case_audit"]["active_cases"],
            "valid_cases": before["case_audit"]["valid_cases"],
            "invalid_cases": before["case_audit"]["invalid_case_count"],
            "duplicates": before["case_audit"]["duplicate_count"],
            "android_dfd": before["dfd_edge_matrix"]["android"]["summary"],
            "ios_dfd": before["dfd_edge_matrix"]["ios"]["summary"],
        },
        "after_summary": {
            "active_cases": after["case_audit"]["active_cases"],
            "valid_cases": after["case_audit"]["valid_cases"],
            "invalid_cases": after["case_audit"]["invalid_case_count"],
            "duplicates": after["case_audit"]["duplicate_count"],
            "android_dfd": after["dfd_edge_matrix"]["android"]["summary"],
            "ios_dfd": after["dfd_edge_matrix"]["ios"]["summary"],
        },
        "after_audit": after,
    }
