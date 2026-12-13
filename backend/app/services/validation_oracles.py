"""Generic validation-oracle QA clarification lifecycle (zero AI, zero app hardcoding).

Closes the loop between:
  1. ``script_generator.py`` failing closed on ``validation_error_displayed`` / ``boundary_rejected``
     when no authoritative error locator exists on the screen or sibling flow screens.
  2. Grouping equivalent unresolved validation requirements into actionable
     ``QAClarification`` rows (key: ``validation:<partition>:<flow_group>``) showing affected
     fields, screens, validation rules, and linked blocked scripts/cases.
  3. Resolving approved ``validation:*`` QA answers back into real Appium assertions
     (``disabled_control``, ``error_locator``, or ``stay_no_error``) without fabricating
     locators or expected error copy.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import GeneratedScript, Locator, QAClarification, Screen, TestCase

VALIDATION_QUESTION_PREFIX = "validation:"
_PAREN_ID_RE = re.compile(r"\(([a-zA-Z][a-zA-Z0-9_.:-]{2,})\)")
_QUOTED_TEXT_RE = re.compile(r"""['"]([^'"]{3,})['"]""")
_SUPPRESSED_PROVENANCE = frozenset({"superseded_by_figma", "superseded_by_sheet"})
_SUBMIT_RE = re.compile(r"(btn_submit|submit|send_email|btn_save|btn_continue|btn_next|confirm)", re.IGNORECASE)
_ERR_RE = re.compile(r"(error|invalid|validation|alert|warning)", re.IGNORECASE)
_ORACLE_ASSERTION_KINDS = frozenset({"validation_error_displayed", "boundary_rejected"})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _loads(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _dumps(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False)


def _is_active_locator(loc: Locator) -> bool:
    return (
        (loc.provenance_status or "") not in _SUPPRESSED_PROVENANCE
        and (loc.verification_status or "") != "superseded"
        and bool((loc.value or "").strip())
    )


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_") or "general"


def flow_group_for_case(
    *,
    locator_key: str | None = None,
    screen_locs: list[Locator] | None = None,
    screen: Screen | None = None,
    module: str | None = None,
) -> str:
    """Derive a generic flow group prefix from Figma locator keys (never hardcoded to an app)."""
    counts: Counter[str] = Counter()
    for loc in (screen_locs or []):
        if not _is_active_locator(loc):
            continue
        parts = [p for p in (loc.value or loc.element_key or "").strip().lower().split("_") if p]
        if len(parts) >= 2:
            counts[f"{parts[0]}_{parts[1]}"] += 1
    if counts:
        best, cnt = counts.most_common(1)[0]
        if cnt >= 2:
            return best
    if locator_key:
        parts = [p for p in locator_key.strip().lower().split("_") if p]
        if len(parts) >= 2:
            return f"{parts[0]}_{parts[1]}"
    if module:
        return _slug(module)
    if screen is not None:
        return f"screen_{screen.id}"
    return "general"


def _pick_option(row: QAClarification) -> dict[str, Any] | None:
    answer = (row.answer or "").strip().lower()
    if not answer:
        return None
    for opt in _loads(row.options_json, []):
        if not isinstance(opt, dict):
            continue
        label = str(opt.get("label") or "").strip().lower()
        value = str(opt.get("value") or "").strip().lower()
        if answer in {label, value} and (label or value):
            return opt
    return None


def _locator_from_value(
    value: str,
    *,
    own_screen_locs: list[Locator] | None,
    all_active_by_value: dict[str, list[Locator]],
) -> Locator | None:
    key = (value or "").strip().lower()
    if not key:
        return None
    for loc in (own_screen_locs or []):
        if _is_active_locator(loc) and (loc.value or "").strip().lower() == key:
            return loc
    cands = all_active_by_value.get(key) or []
    return cands[0] if cands else None


def parse_validation_oracle_answer(
    row: QAClarification,
    *,
    own_screen_locs: list[Locator] | None = None,
    all_active_by_value: dict[str, list[Locator]] | None = None,
) -> dict[str, Any] | None:
    """Resolve an approved ``validation:*`` QAClarification into a concrete oracle descriptor.

    Returns ``None`` whenever the approved answer does not identify a real, verifiable
    locator or an explicit ``stay_no_error`` expectation (never fabricates locators or copy).
    """
    if (row.status or "").lower() != "approved":
        return None
    answer = (row.answer or "").strip()
    if not answer:
        return None

    meta = _loads(row.answer_meta_json, {}) if isinstance(_loads(row.answer_meta_json, {}), dict) else {}
    by_val = all_active_by_value or {}
    picked = _pick_option(row)
    picked_val = str(picked.get("value") or "").strip() if picked else ""
    picked_low = picked_val.lower()
    answer_low = answer.lower()

    # 1. Explicit structured metadata takes precedence
    oracle_kind = str(meta.get("oracle_kind") or "").strip().lower()
    meta_loc_val = str(meta.get("locator_value") or "").strip()
    meta_copy = str(meta.get("expected_text") or meta.get("expected_copy") or "").strip()
    if oracle_kind == "disabled_control" and meta_loc_val:
        loc = _locator_from_value(meta_loc_val, own_screen_locs=own_screen_locs, all_active_by_value=by_val)
        if loc is not None:
            return {
                "kind": "disabled_control",
                "locator": loc,
                "locator_value": loc.value,
                "expected_copy": "",
                "clarification_id": row.id,
                "question_key": row.question_key,
                "answer": answer,
            }
    if oracle_kind == "error_locator" and meta_loc_val:
        loc = _locator_from_value(meta_loc_val, own_screen_locs=own_screen_locs, all_active_by_value=by_val)
        if loc is not None:
            return {
                "kind": "error_locator",
                "locator": loc,
                "locator_value": loc.value,
                "expected_copy": meta_copy or str(loc.observed_content or "").strip(),
                "clarification_id": row.id,
                "question_key": row.question_key,
                "answer": answer,
            }
    if oracle_kind == "stay_no_error" or picked_low == "stay_no_error":
        return {
            "kind": "stay_no_error",
            "locator": None,
            "locator_value": None,
            "expected_copy": "",
            "clarification_id": row.id,
            "question_key": row.question_key,
            "answer": answer,
        }

    # 2. Disabled submit / action control option (e.g. "Button (locator_id) stays disabled")
    if picked_low == "disabled_submit" or "stays disabled" in answer_low or "remains disabled" in answer_low:
        for candidate in _PAREN_ID_RE.findall(answer) + ([meta_loc_val] if meta_loc_val else []):
            loc = _locator_from_value(candidate, own_screen_locs=own_screen_locs, all_active_by_value=by_val)
            if loc is not None:
                return {
                    "kind": "disabled_control",
                    "locator": loc,
                    "locator_value": loc.value,
                    "expected_copy": "",
                    "clarification_id": row.id,
                    "question_key": row.question_key,
                    "answer": answer,
                }
        return None

    # 3. Real project error locator named by option value or in answer text
    candidates: list[str] = []
    if picked_val and picked_low not in {"inline_error", "separate_format_error", "disabled_submit", "stay_no_error"}:
        candidates.append(picked_val)
    if meta_loc_val:
        candidates.append(meta_loc_val)
    # Also scan identifier-like tokens in the approved answer that exist in the project locator set
    for tok in re.findall(r"[a-zA-Z][a-zA-Z0-9_.:-]{3,}", answer):
        if tok.lower() in by_val and tok not in candidates:
            candidates.append(tok)
    for candidate in candidates:
        loc = _locator_from_value(candidate, own_screen_locs=own_screen_locs, all_active_by_value=by_val)
        if loc is not None:
            quoted = _QUOTED_TEXT_RE.findall(answer)
            expected_copy = meta_copy or (quoted[0].strip() if quoted else str(loc.observed_content or "").strip())
            return {
                "kind": "error_locator",
                "locator": loc,
                "locator_value": loc.value,
                "expected_copy": expected_copy,
                "clarification_id": row.id,
                "question_key": row.question_key,
                "answer": answer,
            }
    return None


def _build_active_locator_index(
    all_locators: list[Locator],
) -> dict[str, list[Locator]]:
    idx: dict[str, list[Locator]] = {}
    for loc in all_locators:
        if _is_active_locator(loc):
            idx.setdefault((loc.value or "").strip().lower(), []).append(loc)
    return idx


def find_approved_validation_oracle(
    *,
    approved_rows: list[QAClarification],
    case_id: str,
    partition: str,
    flow_group: str,
    own_screen_locs: list[Locator] | None,
    all_active_by_value: dict[str, list[Locator]],
) -> dict[str, Any] | None:
    """Find the best approved validation oracle matching a case + partition + flow group."""
    part_low = (partition or "").strip().lower()
    exact_key = f"{VALIDATION_QUESTION_PREFIX}{part_low}:{flow_group}".lower()

    # Priority 1: exact (partition, flow_group) key match
    for row in approved_rows:
        if (row.question_key or "").strip().lower() == exact_key:
            parsed = parse_validation_oracle_answer(
                row, own_screen_locs=own_screen_locs, all_active_by_value=all_active_by_value
            )
            if parsed is not None:
                return parsed

    # Priority 2: explicit case_id link + matching partition in key
    for row in approved_rows:
        key_low = (row.question_key or "").strip().lower()
        if not key_low.startswith(VALIDATION_QUESTION_PREFIX):
            continue
        if part_low and part_low not in key_low:
            continue
        impacted = _loads(row.impacted_json, {})
        cids = impacted.get("case_ids") if isinstance(impacted, dict) else []
        if isinstance(cids, list) and case_id in cids:
            parsed = parse_validation_oracle_answer(
                row, own_screen_locs=own_screen_locs, all_active_by_value=all_active_by_value
            )
            if parsed is not None:
                return parsed

    return None


def load_approved_validation_clarifications(db: Session, project_id: int) -> list[QAClarification]:
    """Load all approved ``validation:*`` clarifications for a single project."""
    return list(
        db.scalars(
            select(QAClarification)
            .where(
                QAClarification.project_id == project_id,
                QAClarification.status == "approved",
                QAClarification.question_key.like(f"{VALIDATION_QUESTION_PREFIX}%"),
            )
            .order_by(QAClarification.id)
        ).all()
    )


def ensure_validation_oracle_clarifications(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    actor: str = "system:validation-oracle-sync",
) -> dict[str, Any]:
    """Idempotently group blocked ``validation_error_displayed`` / ``boundary_rejected`` scripts
    into actionable ``validation:<partition>:<flow_group>`` QA clarifications.

    - Never duplicates an existing open/approved clarification for the same group.
    - Never reopens an approved clarification that already resolves to a real locator / rule.
    - Never fabricates error messages or locators.
    """
    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    cases_by_id = {
        tc.case_id: tc
        for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all()
    }
    all_locs = list(
        db.scalars(
            select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
        ).all()
    )
    by_screen: dict[int, list[Locator]] = {}
    for loc in all_locs:
        if loc.screen_id is not None:
            by_screen.setdefault(loc.screen_id, []).append(loc)
    by_value = _build_active_locator_index(all_locs)

    existing_rows = {
        (r.question_key or ""): r
        for r in db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.question_key.like(f"{VALIDATION_QUESTION_PREFIX}%"),
            )
        ).all()
    }
    approved_rows = [r for r in existing_rows.values() if (r.status or "").lower() == "approved"]

    scripts = list(
        db.scalars(
            select(GeneratedScript).where(
                GeneratedScript.project_id == project_id,
                GeneratedScript.platform == platform,
            )
        ).all()
    )

    groups: dict[str, dict[str, Any]] = {}
    resolved_by_existing_qa: list[dict[str, Any]] = []
    for script in scripts:
        sem = _loads(script.semantic_json, {})
        if not isinstance(sem, dict) or not sem.get("blocked"):
            continue
        unsupported = sem.get("unsupported_steps") or []
        if not any(
            ("validation_error_displayed" in str(u) or "boundary_rejected" in str(u))
            for u in unsupported
        ):
            continue
        tc = cases_by_id.get(script.case_id)
        if tc is None:
            continue
        td = _loads(tc.test_data, {})
        assertions = td.get("assertions") if isinstance(td, dict) else []
        if not isinstance(assertions, list):
            continue
        screen = screens.get(tc.screen_id) if tc.screen_id is not None else None
        screen_locs = by_screen.get(tc.screen_id, []) if tc.screen_id is not None else []
        for asrt in assertions:
            if not isinstance(asrt, dict) or asrt.get("kind") not in _ORACLE_ASSERTION_KINDS:
                continue
            partition = str(asrt.get("expected_partition") or asrt.get("partition") or asrt.get("kind")).strip()
            lkey = str(asrt.get("locator_key") or asrt.get("element_key") or "").strip()
            flow_group = flow_group_for_case(
                locator_key=lkey,
                screen_locs=screen_locs,
                screen=screen,
                module=tc.module,
            )
            existing_oracle = find_approved_validation_oracle(
                approved_rows=approved_rows,
                case_id=tc.case_id,
                partition=partition,
                flow_group=flow_group,
                own_screen_locs=screen_locs,
                all_active_by_value=by_value,
            )
            if existing_oracle is not None:
                resolved_by_existing_qa.append(
                    {
                        "case_id": tc.case_id,
                        "script_id": script.id,
                        "clarification_id": existing_oracle["clarification_id"],
                        "oracle_kind": existing_oracle["kind"],
                        "locator_value": existing_oracle.get("locator_value"),
                    }
                )
                continue
            key = f"{VALIDATION_QUESTION_PREFIX}{_slug(partition)}:{flow_group}"
            grp = groups.setdefault(
                key,
                {
                    "key": key,
                    "partition": partition,
                    "flow_group": flow_group,
                    "module": tc.module,
                    "screen_ids": set(),
                    "screen_names": set(),
                    "fields": set(),
                    "case_ids": set(),
                    "script_ids": set(),
                    "submit_locators": set(),
                    "error_locators": set(),
                },
            )
            if tc.screen_id is not None:
                grp["screen_ids"].add(tc.screen_id)
            if screen is not None:
                grp["screen_names"].add(screen.name or screen.screen_code)
            if lkey:
                grp["fields"].add(lkey)
            grp["case_ids"].add(tc.case_id)
            grp["script_ids"].add(script.id)
            for loc in screen_locs:
                if not _is_active_locator(loc):
                    continue
                if _SUBMIT_RE.search(loc.value or loc.element_key or ""):
                    grp["submit_locators"].add(loc.value)
                if _ERR_RE.search(f"{loc.element_key or ''} {loc.figma_element_name or ''}"):
                    grp["error_locators"].add(loc.value)

    created_ids: list[int] = []
    updated_ids: list[int] = []
    for key, grp in sorted(groups.items()):
        screen_list = sorted(grp["screen_names"])
        field_list = sorted(grp["fields"])
        case_list = sorted(grp["case_ids"])
        script_list = sorted(grp["script_ids"])
        evidence = {
            "validation_rule": grp["partition"],
            "flow_group": grp["flow_group"],
            "affected_fields": field_list,
            "affected_screens": screen_list,
            "affected_case_ids": case_list,
            "linked_script_ids": script_list,
            "count": len(case_list),
            "platform": platform,
        }
        impacted = {
            "case_ids": case_list,
            "script_ids": script_list,
            "nav_flow_ids": [],
        }
        if key in existing_rows:
            row = existing_rows[key]
            # Never overwrite/reopen an approved question — just keep script/case links current if missing
            old_imp = _loads(row.impacted_json, {})
            merged_cids = sorted(set(old_imp.get("case_ids") or []) | set(case_list))
            merged_sids = sorted(set(old_imp.get("script_ids") or []) | set(script_list))
            if merged_cids != sorted(old_imp.get("case_ids") or []) or merged_sids != sorted(old_imp.get("script_ids") or []):
                old_imp["case_ids"] = merged_cids
                old_imp["script_ids"] = merged_sids
                row.impacted_json = _dumps(old_imp)
                row.evidence_json = _dumps({**_loads(row.evidence_json, {}), **evidence})
                updated_ids.append(row.id)
            continue

        options: list[dict[str, Any]] = []
        for err_val in sorted(grp["error_locators"]):
            loc_obj = by_value.get(err_val.lower(), [None])[0]
            copy = str(loc_obj.observed_content or "").strip() if loc_obj else ""
            label = f"Shows {err_val}" + (f" ('{copy}')" if copy else "")
            options.append({"label": label, "value": err_val})
        for sub_val in sorted(grp["submit_locators"]):
            options.append({"label": f"Submit button ({sub_val}) stays disabled", "value": "disabled_submit"})
        options.append({"label": "Inline error message is displayed (specify exact text / locator ID)", "value": "inline_error"})
        options.append({"label": "No-op / remains on screen with no error text", "value": "stay_no_error"})

        rule_label = grp["partition"].replace("_", " ")
        screens_txt = ", ".join(screen_list[:4]) + (f" (+{len(screen_list) - 4} more)" if len(screen_list) > 4 else "")
        fields_txt = ", ".join(field_list[:4]) + (f" (+{len(field_list) - 4} more)" if len(field_list) > 4 else "")
        row = QAClarification(
            project_id=project_id,
            question_key=key,
            module=grp["module"],
            screen_id=sorted(grp["screen_ids"])[0] if len(grp["screen_ids"]) == 1 else None,
            category="business_logic",
            question=(
                f"For validation rule '{rule_label}' on {screens_txt or grp['flow_group']} "
                f"(field(s): {fields_txt or 'form input'}), what is the expected app behavior / validation oracle?"
            ),
            reason=(
                f"No approved KB rule or Figma error locator defines '{grp['partition']}' behavior "
                f"({len(case_list)} blocked script(s))."
            ),
            evidence_json=_dumps(evidence),
            options_json=_dumps(options),
            priority="medium",
            status="open",
            impacted_json=_dumps(impacted),
            history_json=_dumps(
                [{"ts": _utcnow().isoformat(), "action": "created", "actor": actor, "detail": f"Grouped {len(case_list)} blocked validation script(s)."}]
            ),
        )
        db.add(row)
        db.flush()
        existing_rows[key] = row
        created_ids.append(row.id)

    return {
        "project_id": project_id,
        "platform": platform,
        "created_count": len(created_ids),
        "created_ids": created_ids,
        "updated_count": len(updated_ids),
        "updated_ids": updated_ids,
        "resolved_by_existing_qa_count": len(resolved_by_existing_qa),
        "resolved_by_existing_qa": resolved_by_existing_qa,
    }


def reconcile_validation_oracle_scripts(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    regenerate: bool = True,
    actor: str = "system:validation-oracle-reconcile",
) -> dict[str, Any]:
    """Reconcile blocked validation-oracle scripts without full project regeneration.

    1. Links any unresolved blocked validation scripts to grouped ``validation:*`` QA questions.
    2. Regenerates ONLY the scripts that already have an approved resolvable QA oracle.
    """
    from app.models import Project
    from app.services.dashboard_cache import invalidate_dashboard_cache
    from app.services.script_generator import generate_script_for_case

    audit = ensure_validation_oracle_clarifications(db, project_id, platform=platform, actor=actor)
    db.commit()

    regenerated: list[str] = []
    still_blocked: list[dict[str, Any]] = []
    if regenerate and audit["resolved_by_existing_qa"]:
        project = db.get(Project, project_id)
        if project is not None:
            case_ids = sorted({item["case_id"] for item in audit["resolved_by_existing_qa"]})
            for cid in case_ids:
                tc = db.scalar(select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == cid))
                if tc is None:
                    continue
                script = generate_script_for_case(db, tc, platform=platform)
                sem = _loads(script.semantic_json, {})
                regenerated.append(cid)
                if sem.get("blocked"):
                    still_blocked.append({"case_id": cid, "blocked_reasons": sem.get("blocked_reasons") or []})
            db.commit()
    invalidate_dashboard_cache(project_id)
    return {
        **audit,
        "regenerated_count": len(regenerated),
        "regenerated_case_ids": regenerated,
        "unblocked_count": len(regenerated) - len(still_blocked),
        "still_blocked_after_regenerate": still_blocked,
    }
