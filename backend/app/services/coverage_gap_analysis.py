"""Semantic coverage gap analysis: reference workbooks vs portal test cases (reusable)."""
from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import QAClarification, Screen, TestCase
from app.services.universal_tc_rules import is_active_case

_SPECIALIST_TYPES = {"accessibility", "performance", "security", "usability"}
_NETWORK_INTERRUPTION_RE = re.compile(
    r"\b(?:network|connectivity)\s+(?:interruption|loss|drop(?:ped)?|outage|disconnect(?:ed|ion)?|unavailable)\b|\bairplane\s+mode\b",
    re.I,
)
_EXPLICIT_QA_RE = re.compile(
    r"\b(?:qa\s+(?:confirmation|decision|answer)\s+(?:is\s+)?required|"
    r"requires?\s+(?:an?\s+)?approved\s+fixture|controlled\s+fixture\s+required)\b",
    re.I,
)
_SCREEN_CODE_RE = re.compile(r"\b([A-Z]{2,5}_\d{2}[A-Z]?)\b")
_TOKEN_RE = re.compile(r"[a-z0-9]+", re.I)
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "from", "into", "that", "this", "when", "then",
        "after", "before", "only", "must", "verify", "confirm", "observe", "check",
        "screen", "state", "page", "app", "application", "user", "test", "case",
        "expected", "result", "outcome", "current", "form", "see", "applicable",
        "approved", "documented", "navigation", "execution", "step", "steps",
    }
)
_SYNONYM_REPLACEMENTS = (
    (re.compile(r"\bsign[\s\-]*up\b", re.I), "signup"),
    (re.compile(r"\blog[\s\-]*in\b", re.I), "login"),
    (re.compile(r"\bsign[\s\-]*in\b", re.I), "login"),
    (re.compile(r"\bregistration\b|\bregister(?:ed|ing)?\b", re.I), "signup"),
    (re.compile(r"\bvisibility\b", re.I), "show hide"),
    (re.compile(r"\btoggles?\b", re.I), "toggle"),
    (re.compile(r"\brepeated\b", re.I), "repeat"),
    (re.compile(r"\binactive\b", re.I), "disabled"),
    (re.compile(r"\bmalformed\b", re.I), "invalid"),
    (re.compile(r"\bunregistered\b", re.I), "not_found"),
    (re.compile(r"\bnot\s+tied\s+to\s+an\s+account\b", re.I), "not_found"),
    (re.compile(r"\bno\s+account\s+found\b", re.I), "not_found"),
    (re.compile(r"\bcontinue\s+without\s+logging\s+in\b", re.I), "guest_skip"),
)


def _normalize_text(text: str) -> str:
    out = str(text or "")
    for pat, repl in _SYNONYM_REPLACEMENTS:
        out = pat.sub(repl, out)
    return out


def _tokens(text: str) -> set[str]:
    norm = _normalize_text(text)
    return {
        t.lower()
        for t in _TOKEN_RE.findall(norm)
        if len(t) > 2 and t.lower() not in _STOPWORDS
    }


def _extract_screen_codes(text: str) -> set[str]:
    return {m.upper() for m in _SCREEN_CODE_RE.findall(str(text or "").upper())}


def _norm_row_text(*parts: str | None) -> str:
    return " ".join(str(p or "").strip() for p in parts if p and str(p).strip())


def _extract_execution_only(steps_text: str) -> str:
    raw = str(steps_text or "").strip()
    if not raw:
        return ""
    m = re.split(r"(?im)^\s*Execution\s*:\s*$", raw, maxsplit=1)
    if len(m) == 2:
        return m[1].strip()
    return raw


def load_workbook_rows(path: Path) -> list[dict[str, Any]]:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb["Test Cases"] if "Test Cases" in wb.sheetnames else wb.active
    first_row = next(ws.iter_rows(min_row=1, max_row=1), None)
    if not first_row:
        wb.close()
        return []
    headers = [re.sub(r"\s+", " ", str(c.value or "").strip().lower()) for c in first_row]
    col = {h: i for i, h in enumerate(headers) if h}
    aliases = {
        "title": (
            "scenario / journey",
            "scenario/journey",
            "test case title",
            "title",
            "test case",
            "scenario",
            "summary",
        ),
        "objective": ("objective", "description", "test objective"),
        "steps": (
            "test execution steps",
            "execution steps",
            "steps",
            "test steps",
            "procedure",
        ),
        "reach_android": ("android steps to reach",),
        "reach_ios": ("ios steps to reach",),
        "expected": ("expected result", "expected", "expected results", "expected outcome"),
        "module": ("module", "feature / module", "feature/module", "feature", "screen", "area"),
        "target_screen": (
            "target screen / state",
            "requirement / figma reference",
            "target screen",
            "screen",
        ),
        "case_id": ("test id", "test case id", "case id", "id", "tc id"),
        "type": ("type", "test type", "category"),
        "platform": ("platform",),
        "prerequisites": ("prerequisites / test data", "preconditions", "test data"),
        "review": ("requirement review",),
    }

    def pick(row: tuple, keys: tuple[str, ...]) -> str:
        for k in keys:
            if k in col and col[k] < len(row):
                val = row[col[k]]
                if val is not None:
                    return str(val).strip()
        return ""

    out: list[dict[str, Any]] = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not any(row):
            continue
        title = pick(row, aliases["title"])
        if not title:
            continue
        steps_raw = pick(row, aliases["steps"])
        exec_only = _extract_execution_only(steps_raw)
        expected = pick(row, aliases["expected"])
        module = pick(row, aliases["module"])
        target_screen = pick(row, aliases["target_screen"])
        reach_android = pick(row, aliases["reach_android"])
        reach_ios = pick(row, aliases["reach_ios"])
        prereq = pick(row, aliases["prerequisites"])
        blob = _norm_row_text(title, pick(row, aliases["objective"]), exec_only, expected, module, target_screen)
        screen_codes = sorted(_extract_screen_codes(_norm_row_text(title, target_screen, expected, exec_only, reach_android, reach_ios)))
        out.append(
            {
                "source_file": path.name,
                "reference_id": pick(row, aliases["case_id"]),
                "title": title,
                "objective": pick(row, aliases["objective"]),
                "steps": exec_only or steps_raw,
                "expected": expected,
                "module": module,
                "target_screen": target_screen,
                "platform": pick(row, aliases["platform"]),
                "prerequisites": prereq,
                "requirement_review": pick(row, aliases["review"]),
                "test_type": pick(row, aliases["type"]),
                "screen_codes": screen_codes,
                "blob": blob,
            }
        )
    wb.close()
    return out


def portal_case_rows(db: Session, project_id: int) -> list[dict[str, Any]]:
    screens = {s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    test_cases = db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all()
    cases_by_case_id = {str(tc.case_id): tc for tc in test_cases if tc.case_id}
    rows: list[dict[str, Any]] = []
    for tc in test_cases:
        if not is_active_case(tc):
            continue
        sc = screens.get(tc.screen_id) if tc.screen_id else None
        sc_code = ((sc.screen_code if sc else "") or "").split("__")[0].upper()
        try:
            td = json.loads(tc.test_data or "{}") if isinstance(tc.test_data, str) else (tc.test_data or {})
        except Exception:
            td = {}
        if not isinstance(td, dict):
            td = {}
        meta = td.get("metadata") if isinstance(td.get("metadata"), dict) else {}
        exp_screens = [str(x).split("__")[0].upper() for x in (td.get("expected_screens") or []) if x]
        exec_only = _extract_execution_only(tc.steps or "")
        module = tc.module or (sc.name if sc else "")
        obj = str(td.get("objective") or meta.get("objective") or "")
        route_codes: set[str] = set()
        route_ids: set[int] = set()

        def add_route_value(value: Any) -> None:
            if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
                route_ids.add(int(value))
            elif isinstance(value, str):
                route_codes.update(_extract_screen_codes(value))

        required_by_platform = meta.get("required_navigation_screen_ids_by_platform")
        if isinstance(required_by_platform, dict):
            for values in required_by_platform.values():
                if isinstance(values, list):
                    for value in values:
                        add_route_value(value)
        navigation_paths = meta.get("navigation_paths_by_platform")
        if isinstance(navigation_paths, dict):
            for path_data in navigation_paths.values():
                if not isinstance(path_data, dict):
                    continue
                for value in path_data.get("screen_ids") or []:
                    add_route_value(value)
                for step in path_data.get("steps") or []:
                    if isinstance(step, dict):
                        for key in ("screen_id", "from_screen_id", "to_screen_id", "screen_code", "from_screen_code", "to_screen_code", "text"):
                            add_route_value(step.get(key))
        raw_nav = td.get("navigation_path") or td.get("navigation_steps_structured") or []
        if isinstance(raw_nav, list):
            for step in raw_nav:
                if isinstance(step, dict):
                    for key in ("screen_id", "from_screen_id", "to_screen_id", "screen_code", "from_screen_code", "to_screen_code", "text"):
                        add_route_value(step.get(key))
        for route_id in route_ids:
            route_screen = screens.get(route_id)
            if route_screen and route_screen.screen_code:
                route_codes.add(str(route_screen.screen_code).split("__")[0].upper())

        action_parts: list[str] = []
        action_counts: dict[tuple[str, str], int] = {}
        for action in td.get("actions") or []:
            if isinstance(action, dict):
                action_parts.extend(str(action.get(key) or "") for key in (
                    "kind", "label", "locator_key", "automation_id", "text", "direction", "screen_code"
                ))
                action_key = str(action.get("locator_key") or action.get("automation_id") or action.get("label") or "").strip()
                action_kind = str(action.get("kind") or "").strip().lower()
                if action_key and action_kind:
                    action_counts[(action_kind, action_key)] = action_counts.get((action_kind, action_key), 0) + 1
        for (action_kind, action_key), count in action_counts.items():
            if count > 1:
                action_parts.append(f"repeat {action_kind} {action_key} {count} times")
        assertion_parts: list[str] = []
        for assertion in td.get("assertions") or []:
            if isinstance(assertion, dict):
                assertion_parts.extend(str(assertion.get(key) or "") for key in (
                    "kind", "screen_code", "locator_key", "expected", "behavioral_oracle"
                ))
        all_codes = sorted({c for c in ([sc_code] + exp_screens + sorted(route_codes)) if c})
        canonical = meta.get("canonical_mapping") if isinstance(meta.get("canonical_mapping"), dict) else {}
        raw_scope = canonical.get("platform_scope") or meta.get("platform_scope") or meta.get("platform_variant")
        if isinstance(raw_scope, list):
            platform_scope = sorted({str(x).strip().lower() for x in raw_scope if str(x).strip()})
        elif raw_scope:
            platform = str(raw_scope).strip().lower()
            platform_scope = ["android", "ios"] if platform in {"both", "all"} else [platform]
        else:
            platform_scope = ["android", "ios"]
        evidence = meta.get("source_evidence") or td.get("source_evidence") or []
        if isinstance(evidence, dict):
            evidence = [evidence]
        evidence_refs = sorted({
            str(item.get("reference") or item.get("ref") or "").strip()
            for item in evidence if isinstance(item, dict) and (item.get("reference") or item.get("ref"))
        }) if isinstance(evidence, list) else []
        reference_case_ids = sorted({
            str(value).strip()
            for value in (meta.get("reference_case_ids") or [])
            if str(value).strip()
        }) if isinstance(meta.get("reference_case_ids"), list) else []
        composed_from_case_ids = [
            str(value).strip()
            for value in (meta.get("composed_from_case_ids") or [])
            if str(value).strip()
        ] if isinstance(meta.get("composed_from_case_ids"), list) else []
        composed_component_titles = [
            str(cases_by_case_id[case_id].title or "").strip()
            for case_id in composed_from_case_ids
            if case_id in cases_by_case_id and is_active_case(cases_by_case_id[case_id])
            and str(cases_by_case_id[case_id].title or "").strip()
        ]
        title_s = tc.title or ""
        exp_s = tc.expected_result or ""
        navigation_only = ""
        if (tc.test_type or "").strip().casefold() in {"e2e", "end to end", "end-to-end"} or meta.get("composed_from_case_ids"):
            sections = str(tc.steps or "").split("Navigation:", 1)
            if len(sections) == 2:
                navigation_only = re.split(r"(?im)^\s*Execution\s*:\s*$", sections[1], maxsplit=1)[0]
        blob_s = _norm_row_text(
            title_s, obj, navigation_only, exec_only, exp_s, module, " ".join(all_codes),
            " ".join(action_parts), " ".join(assertion_parts),
        )
        rows.append(
            {
                "case_id": tc.case_id,
                "title": title_s,
                "objective": obj,
                "steps": exec_only,
                "expected": exp_s,
                "module": module or "",
                "screen_code": sc_code,
                "expected_screens": exp_screens,
                "screen_codes": all_codes,
                "approval_status": tc.approval_status,
                "test_type": tc.test_type or "",
                "category": str(meta.get("scenario_type") or td.get("category") or tc.test_type or ""),
                "platform_scope": platform_scope,
                "reference_case_ids": reference_case_ids,
                "composed_from_case_ids": composed_from_case_ids,
                "composed_component_text": " ".join(composed_component_titles),
                "automation_tag": tc.automation_tag or "",
                "automation_readiness": tc.automation_readiness or "",
                "source_evidence_refs": evidence_refs,
                "blob": blob_s,
                "_tok_title": _tokens(title_s),
                "_tok_blob": _tokens(blob_s),
                "_tok_exp": _tokens(_norm_row_text(title_s, exp_s)),
            }
        )
    return rows


def _tok_similarity(ta: set[str], tb: set[str]) -> float:
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    if not inter:
        return 0.0
    jaccard = inter / len(ta | tb)
    overlap = inter / min(len(ta), len(tb))
    return 0.55 * jaccard + 0.45 * overlap


def _similarity(a: str, b: str) -> float:
    return _tok_similarity(_tokens(a), _tokens(b))


def _reference_platforms(value: str | None) -> set[str]:
    raw = str(value or "").strip().lower()
    if not raw or raw in {"both", "all", "any", "cross platform", "cross-platform"}:
        return {"android", "ios"}
    detected: set[str] = set()
    if re.search(r"\b(android|droid)\b", raw):
        detected.add("android")
    if re.search(r"\b(ios|iphone|ipad)\b", raw):
        detected.add("ios")
    if detected:
        return detected
    return {"android", "ios"}


def _specialist_scope(ref: dict[str, Any]) -> str | None:
    """Exclude only explicitly classified specialist work, not incidental wording."""
    for value in (ref.get("test_type"), ref.get("module")):
        label = re.sub(r"[^a-z]+", " ", str(value or "").casefold()).strip()
        if label in _SPECIALIST_TYPES:
            return label.title()
        for category in _SPECIALIST_TYPES:
            if re.search(rf"\b{category}\s+(?:test|testing|validation)\b", label):
                return category.title()
    if _NETWORK_INTERRUPTION_RE.search(
        _norm_row_text(ref.get("title"), ref.get("module"), ref.get("test_type"))
    ):
        return "Network Interruption"
    return None


def _case_platforms(row: dict[str, Any]) -> set[str]:
    raw = row.get("platform_scope") or []
    if isinstance(raw, str):
        return _reference_platforms(raw)
    values = {str(value).strip().lower() for value in raw if str(value).strip()}
    return values or {"android", "ios"}


def classify_reference(
    ref: dict[str, Any],
    portal_rows: list[dict[str, Any]],
    *,
    portal_portal_path: str,
) -> dict[str, Any]:
    blob = ref.get("blob") or ""
    specialist = _specialist_scope(ref)
    if specialist:
        return {
            "classification": "Out of Scope",
            "best_match": None,
            "score": 0.0,
            "notes": f"Explicit specialist category ({specialist}); excluded by generation scope",
            "portal_source": portal_portal_path,
            "reference_platforms": sorted(_reference_platforms(ref.get("platform"))),
            "matched_platforms": [],
            "supporting_case_evidence": [],
            "review_status": ref.get("requirement_review") or "",
        }

    ref_codes = set(ref.get("screen_codes") or _extract_screen_codes(blob))
    ref_type = (ref.get("test_type") or "").strip().lower()
    ref_title = ref.get("title") or ""
    ref_exp = ref.get("expected") or ""
    ref_steps = ref.get("steps") or ""
    ref_platforms = _reference_platforms(ref.get("platform"))
    tok_title = _tokens(ref_title)
    tok_blob = _tokens(blob)
    tok_exp = _tokens(_norm_row_text(ref_title, ref_exp))

    best = None
    best_score = 0.0
    best_screen_match = False
    best_platforms: set[str] = set()
    incompatible_best = None
    incompatible_score = 0.0
    for prow in portal_rows:
        p_codes = set(prow.get("screen_codes") or [])
        s_title = _tok_similarity(tok_title, prow["_tok_title"] if "_tok_title" in prow else _tokens(prow.get("title") or ""))
        s_blob = _tok_similarity(tok_blob, prow["_tok_blob"] if "_tok_blob" in prow else _tokens(prow.get("blob") or ""))
        s_exp = _tok_similarity(tok_exp, prow["_tok_exp"] if "_tok_exp" in prow else _tokens(_norm_row_text(prow.get("title"), prow.get("expected"))))
        score = max(s_title, s_blob, s_exp)
        if ref_type in {"e2e", "end to end", "end-to-end"} and prow.get("composed_component_text"):
            # Long composed-case steps dilute token similarity. Compare an E2E
            # reference with the concise titles of the already-linked source
            # cases (approved path + approved operation) as a separate signal.
            score = max(score, _tok_similarity(tok_title, _tokens(prow["composed_component_text"])))

        screen_match = bool(ref_codes & p_codes) if ref_codes and p_codes else False
        if ref_codes and p_codes:
            shared = ref_codes & p_codes
            if shared:
                score = min(1.0, score + 0.14)
            else:
                score = max(0.0, score - 0.10)

        p_type = (prow.get("test_type") or "").strip().lower()
        if ref_type and p_type:
            if (ref_type in {"navigation", "transition"} and p_type == "transition") or (ref_type == p_type):
                score = min(1.0, score + 0.06)

        platforms = _case_platforms(prow)
        if platforms.isdisjoint(ref_platforms):
            if score > incompatible_score:
                incompatible_score, incompatible_best = score, prow
            continue
        if score > best_score:
            best_score, best, best_screen_match, best_platforms = score, prow, screen_match, platforms

    review_text = str(ref.get("requirement_review") or "")
    qa_gated = bool(_EXPLICIT_QA_RE.search(_norm_row_text(ref_title, ref_exp, ref_steps, ref.get("target_screen"), review_text)))

    if best is None and incompatible_best is not None and incompatible_score >= 0.34:
        cls = "Platform Gap"
        best, best_score = incompatible_best, incompatible_score
        notes = f"Nearest match {best.get('case_id')} is scoped to {', '.join(sorted(_case_platforms(best)))}; reference requires {', '.join(sorted(ref_platforms))}"
        best_platforms = _case_platforms(best)
    elif best is None or best_score < 0.34:
        cls = "Missing"
        notes = "No evidence-supported platform-compatible portal match was found."
    elif best_score >= 0.72 and (best_screen_match or not ref_codes):
        cls = "Fully Covered"
        notes = f"Strong match to {best.get('case_id')} ({best_score:.2f})"
    elif best_score >= 0.46 and (best_screen_match or not ref_codes):
        cls = "Partially Covered"
        notes = f"Nearest platform-compatible case {best.get('case_id')} ({best_score:.2f}); compare trigger, objective, and expected outcome."
    else:
        cls = "Possible Overlap"
        notes = f"Weak text overlap with {best.get('case_id')} ({best_score:.2f}); not sufficient to claim duplicate or coverage."
    if qa_gated:
        notes = (notes + " " if notes else "") + f"Reference review flag: {review_text}. This flag is not treated as a live portal QA blocker."

    return {
        "classification": cls,
        "best_match": best.get("case_id") if best else None,
        "score": round(best_score, 3),
        "notes": notes,
        "portal_source": portal_portal_path,
        "reference_platforms": sorted(ref_platforms),
        "matched_platforms": sorted(best_platforms),
        "supporting_case_evidence": list(best.get("source_evidence_refs") or []) if best else [],
        "review_status": review_text,
        "explicit_qa_review_flag": qa_gated,
    }


def run_project_gap_analysis(
    db: Session,
    project_id: int,
    portal_workbook: Path,
    reference_workbook: Path,
    output_dir: Path,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    portal_refs = load_workbook_rows(portal_workbook)
    sense_refs = load_workbook_rows(reference_workbook)
    portal_db = portal_case_rows(db, project_id)

    sense_results: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    type_counts: dict[str, int] = {}
    type_classifications: dict[str, dict[str, int]] = {}
    platform_counts: dict[str, int] = {}
    for ref in sense_refs:
        verdict = classify_reference(ref, portal_db, portal_portal_path=str(portal_workbook))
        row = {**ref, **verdict}
        sense_results.append(row)
        counts[verdict["classification"]] = counts.get(verdict["classification"], 0) + 1
        test_type = str(ref.get("test_type") or "Unclassified").strip() or "Unclassified"
        type_counts[test_type] = type_counts.get(test_type, 0) + 1
        per_type = type_classifications.setdefault(test_type, {})
        per_type[verdict["classification"]] = per_type.get(verdict["classification"], 0) + 1
        platform_key = "+".join(sorted(_reference_platforms(ref.get("platform"))))
        platform_counts[platform_key] = platform_counts.get(platform_key, 0) + 1

    portal_export_match: list[dict[str, Any]] = []
    for ref in portal_refs:
        verdict = classify_reference(ref, portal_db, portal_portal_path="db")
        portal_export_match.append({**ref, **verdict})

    qa_open = [
        {
            "id": q.id,
            "question_key": q.question_key,
            "status": q.status,
            "category": q.category,
        }
        for q in db.scalars(
            select(QAClarification).where(
                QAClarification.project_id == project_id,
                QAClarification.status.in_(("open", "pending")),
            )
        ).all()
    ]

    summary = {
        "project_id": project_id,
        "generated_at": ts,
        "portal_db_active_cases": len(portal_db),
        "portal_workbook_rows": len(portal_refs),
        "sense_workbook_rows": len(sense_refs),
        "sense_classification_counts": counts,
        "reference_test_type_counts": type_counts,
        "classification_by_test_type": type_classifications,
        "reference_platform_scope_counts": platform_counts,
        "explicit_qa_review_flag_count": sum(1 for row in sense_results if row.get("explicit_qa_review_flag")),
        "out_of_scope_count": counts.get("Out of Scope", 0),
        "open_qa_count": len(qa_open),
    }
    json_path = output_dir / f"coverage_gap_analysis_project_{project_id}_{ts}.json"
    csv_path = output_dir / f"coverage_gap_mapping_project_{project_id}_{ts}.csv"
    with json_path.open("w", encoding="utf-8") as fh:
        json.dump(
            {
                "summary": summary,
                "sense_reference_rows": sense_results,
                "portal_workbook_vs_db": portal_export_match,
                "open_qa": qa_open,
                "engine_miss_hypotheses": [
                    "Locator availability must not gate manual functional generation (TC-GEN-UNIV-001 Section 0).",
                    "Scenario families only emit when approved Requirement/KB/QA specs exist (requirement_scenario_resolver).",
                    "Non-launch approved DFD/NavFlow transitions (backward swipes, Back to Options/Log In, option switches, error-correction recovery) require explicit transition generation.",
                    "Destination QA reconcile previously mis-merged Home oracles onto pre-submit state cases (fixed in test_case_rule_reconcile).",
                    "Post-Home feature taps and social/external reset/session flows remain QA Required until DFD destinations & specs are approved.",
                    "Fixture-gated scenarios (controlled backend failure) remain blocked/QA Required until fixtures configured.",
                ],
            },
            fh,
            indent=2,
            ensure_ascii=False,
        )
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "source_file",
                "reference_id",
                "title",
                "module",
                "target_screen",
                "test_type",
                "platform",
                "classification",
                "best_match",
                "score",
                "reference_platforms",
                "matched_platforms",
                "supporting_case_evidence",
                "review_status",
                "explicit_qa_review_flag",
                "notes",
            ],
        )
        writer.writeheader()
        for row in sense_results:
            writer.writerow({k: row.get(k) for k in writer.fieldnames})
    summary["json_path"] = str(json_path)
    summary["csv_path"] = str(csv_path)
    summary["payload_sha256"] = hashlib.sha256(json_path.read_bytes()).hexdigest()
    return summary
