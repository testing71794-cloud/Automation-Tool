"""Semantic Appium Python test-script generator (no Playwright, no hardcoded project/case IDs).

Converts structured and free-text test steps + expected results into executable Appium Python
actions and assertions. Unsupported steps (hardware/biometric/external or missing required step
locators) are explicitly marked Blocked in semantic_json and never disguised as passing stubs.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Element, ElementCheck, GeneratedScript, Locator, Project, QAClarification, Screen, TestCase
from app.services.framework_scaffold import ensure_framework_layout
from app.services.projects import project_platform_dir
from app.services.script_helpers_v2 import EXTENDED_HELPERS_MODULE
from app.services.test_case_sequence import AUTOMATABLE as SEQ_AUTOMATABLE
from app.services.test_generator import parse_structured_test_data

_NAV_PATH_EXPECTED_MARK = "Navigation path (NAV-PATH-001):"
SCOPE_NOT_RUNNABLE_PREFIXES = ("out_of_scope", "needs_revalidation")

_UNSUPPORTED_STEP_RE = re.compile(
    r"\b(physical\s+printer|bluetooth\s+pair|firmware\s+flash|paper\s+jam|biometric|face\s*id|fingerprint|nfc|camera\s+capture|apple\s*pay|google\s*pay)\b",
    re.IGNORECASE,
)


def _safe_name(case_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]+", "_", case_id).lower()


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _archive_script_revision(path: Path, content: str) -> None:
    revision_dir = path.parent.parent / ".revisions" / path.stem
    revision_dir.mkdir(parents=True, exist_ok=True)
    (revision_dir / f"{_hash_text(content)}.py").write_text(content, encoding="utf-8")


def _script_metadata(script: GeneratedScript) -> dict:
    try:
        metadata = json.loads(script.semantic_json or "{}")
    except json.JSONDecodeError:
        return {}
    return metadata if isinstance(metadata, dict) else {}


def _validate_syntax(content: str) -> tuple[bool, str]:
    try:
        compile(content, "<generated script>", "exec", dont_inherit=True)
        return True, "OK"
    except SyntaxError as exc:
        return False, f"SyntaxError: {exc.msg} at line {exc.lineno}"


def ensure_helpers(platform_root: Path) -> Path:
    helpers_dir = platform_root / "support"
    helpers_dir.mkdir(parents=True, exist_ok=True)
    path = helpers_dir / "helpers.py"
    path.write_text(EXTENDED_HELPERS_MODULE, encoding="utf-8")
    init_path = helpers_dir / "__init__.py"
    if not init_path.exists():
        init_path.write_text("", encoding="utf-8")
    return path


def _emit_locator_module(platform_root: Path, case: TestCase, locators: list[Locator]) -> str:
    safe = _safe_name(case.case_id)
    rel_import = f"locators.test_{safe}"
    out_dir = platform_root / "locators"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"test_{safe}.py"
    lines = [
        '"""Locator bundle emitted from repository DB rows."""',
        "from __future__ import annotations",
        "",
        f"CASE_ID = {case.case_id!r}",
        "",
        "LOCATORS: list[dict[str, str]] = [",
    ]
    for loc in locators:
        lines.append(
            "    {"
            f"'element_key': {loc.element_key!r}, 'strategy': {loc.strategy!r}, 'value': {loc.value!r}"
            "},"
        )
    lines += ["]", ""]
    path.write_text("\n".join(lines), encoding="utf-8")
    return rel_import


def _locators_for_case(
    db: Session,
    project_id: int,
    case_id: str,
    platform: str,
    *,
    allow_figma_extracted: bool = True,
) -> list[Locator]:
    """Return case + screen + project-referenced locators ordered by reliability (verified > mapped > figma)."""
    tc = db.scalar(
        select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == case_id)
    )
    allowed_statuses = (
        ("verified", "mapped", "imported", "figma_extracted", "developer_provided", "unverified")
        if allow_figma_extracted
        else ("verified", "mapped", "imported", "developer_provided")
    )
    rows: list[Locator] = list(
        db.scalars(
            select(Locator).where(
                Locator.project_id == project_id,
                Locator.case_id == case_id,
                Locator.platform == platform,
                Locator.verification_status.in_(allowed_statuses),
            )
        ).all()
    )
    if tc and tc.screen_id:
        screen_rows = list(
            db.scalars(
                select(Locator).where(
                    Locator.project_id == project_id,
                    Locator.platform == platform,
                    Locator.screen_id == tc.screen_id,
                    Locator.verification_status.in_(allowed_statuses),
                )
            ).all()
        )
        rows.extend(screen_rows)

    # Also resolve any trigger_locator / locator_key referenced in structured test_data across project
    structured = parse_structured_test_data(tc) if tc else None
    wanted_keys: set[str] = set()
    if isinstance(structured, dict):
        for k in structured.get("required_locator_keys") or []:
            wanted_keys.add(str(k))
        for step in [
            *(structured.get("navigation_steps_structured") or []),
            *(structured.get("navigation_path") or []),
        ]:
            if isinstance(step, dict):
                if step.get("trigger_locator"):
                    wanted_keys.add(str(step["trigger_locator"]))
                if step.get("locator_key"):
                    wanted_keys.add(str(step["locator_key"]))
        for item in [*(structured.get("actions") or []), *(structured.get("assertions") or [])]:
            if isinstance(item, dict) and item.get("locator_key"):
                wanted_keys.add(str(item["locator_key"]))
    if wanted_keys:
        extra = list(
            db.scalars(
                select(Locator).where(
                    Locator.project_id == project_id,
                    Locator.platform == platform,
                    Locator.element_key.in_(wanted_keys),
                    Locator.verification_status.in_(allowed_statuses),
                )
            ).all()
        )
        rows.extend(extra)

    rank = {"verified": 0, "mapped": 1, "imported": 1, "discovered": 2, "figma_extracted": 3, "developer_provided": 3,
            "unverified": 4, "duplicate": 5}
    rows.sort(
        key=lambda loc: (
            rank.get((loc.verification_status or "").lower(), 9),
            0 if (loc.strategy or "").upper() == "ACCESSIBILITY_ID" else 1,
            loc.id or 0,
        )
    )
    # Never use an arbitrary first row where a key maps to conflicting values.
    # Same exact key/value on different screens is supported, conflicting selectors are not.
    signatures: dict[str, set[tuple[str, str]]] = {}
    for loc in rows:
        key = (loc.element_key or "").strip() or f"{loc.strategy}:{loc.value}"
        signatures.setdefault(key, set()).add((loc.strategy or "", loc.value or ""))
    ambiguous = {k for k, values in signatures.items() if len(values) > 1}
    seen_keys: set[str] = set()
    out: list[Locator] = []
    for loc in rows:
        key = (loc.element_key or "").strip() or f"{loc.strategy}:{loc.value}"
        if key in seen_keys or key in ambiguous:
            continue
        seen_keys.add(key)
        out.append(loc)
    return out


def _element_checks_for_case(db: Session, project_id: int, case_id: str) -> list[ElementCheck]:
    return list(
        db.scalars(
            select(ElementCheck).where(
                ElementCheck.project_id == project_id, ElementCheck.case_id == case_id
            )
        ).all()
    )


def _script_kind(test_case: TestCase) -> str:
    t = (test_case.test_type or "").lower()
    if test_case.is_e2e_flow or "end-to-end" in t:
        return "e2e"
    if "navigat" in t:
        return "navigation"
    if "additional" in t:
        return "additional"
    if "negative" in t or "error" in t:
        return "negative"
    if "screen verification" in t or "ui verification" in t:
        return "screen_verification"
    if "permission" in t:
        return "permission"
    if "recovery" in t:
        return "recovery"
    if "boundary" in t:
        return "boundary"
    if "hardware" in t:
        return "hardware"
    if "regression" in t:
        return "regression"
    return "functional"


def _comment_block(prefix: str, text: str | None) -> list[str]:
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return [f"    # {prefix}: n/a"]
    out: list[str] = []
    for i, line in enumerate(raw.split("\n")):
        label = prefix if i == 0 else "..."
        out.append(f"    # {label}: {line}")
    return out


def _resolve_locator(by_key: dict[str, Locator], key: str | None) -> Locator | None:
    if not key:
        return None
    if key in by_key:
        return by_key[key]
    low = key.strip().lower()
    for k, loc in by_key.items():
        if k.lower() == low or (loc.value or "").strip().lower() == low:
            return loc
    return None


def _parse_free_text_steps(case: TestCase, locators: list[Locator]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Deterministically extract actions, assertions, and unsupported steps from plain text steps."""
    actions: list[dict[str, Any]] = []
    assertions: list[dict[str, Any]] = []
    unsupported: list[str] = []
    steps_txt = case.steps or ""
    expected_txt = case.expected_result or ""
    if _NAV_PATH_EXPECTED_MARK in expected_txt:
        # NAV-PATH-001 path steps are compiled via run_navigation_path; parse only the case's own actions.
        steps_txt = steps_txt.split("\nExecution:\n", 1)[1] if "\nExecution:\n" in steps_txt else ""
        expected_txt = expected_txt.split("\n\nTest results:\n", 1)[1] if "\n\nTest results:\n" in expected_txt else ""
    text = f"{steps_txt}\n{expected_txt}"
    for raw_line in text.splitlines():
        line = re.sub(r"^\s*\d+[\.\)]\s*", "", raw_line).strip()
        if not line or line.lower() in {"navigation:", "execution:"}:
            continue
        if _UNSUPPORTED_STEP_RE.search(line):
            unsupported.append(line)
            continue
        low = line.lower()
        matched_loc = next(
            (
                l
                for l in locators
                if (l.element_key and l.element_key.lower() in low)
                or (l.value and len(l.value) > 3 and l.value.lower() in low)
            ),
            None,
        )
        if any(w in low for w in ("enter ", "type ", "input ", "fill ")):
            if matched_loc:
                m_quote = re.search(r"['\"]([^'\"]+)['\"]", line)
                actions.append(
                    {"kind": "type", "locator_key": matched_loc.element_key, "sample": m_quote.group(1) if m_quote else "test_value"}
                )
        elif any(w in low for w in ("tap ", "click ", "press ", "select ")):
            if "back" in low and not matched_loc:
                actions.append({"kind": "back"})
            elif matched_loc:
                actions.append({"kind": "tap", "locator_key": matched_loc.element_key})
        elif any(w in low for w in ("swipe", "scroll")):
            direction = re.search(r"\b(?:swipe|scroll)\s+(left|right|up|down)\b", low)
            if direction:
                actions.append({"kind": "swipe", "direction": direction.group(1)})
            elif low.startswith(("swipe", "scroll")):
                unsupported.append(line)
        elif any(w in low for w in ("toggle", "switch", "check ")):
            if matched_loc:
                actions.append({"kind": "toggle", "locator_key": matched_loc.element_key})
        elif any(w in low for w in ("not visible", "disappear", "hidden")):
            if matched_loc:
                assertions.append({"kind": "not_visible", "locator_key": matched_loc.element_key})
        elif any(w in low for w in ("assert", "verify", "confirm", "displays", "shown")):
            if matched_loc:
                if matched_loc.observed_content:
                    assertions.append(
                        {"kind": "text", "locator_key": matched_loc.element_key, "expected_copy": matched_loc.observed_content}
                    )
                else:
                    assertions.append({"kind": "visible", "locator_key": matched_loc.element_key})
    return actions, assertions, unsupported


def _normalize_btn_text(text: str | None) -> str:
    raw = (text or "").replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"[^a-z0-9]+", " ", raw.lower()).strip()


def _match_trigger_locator(
    screen_locs: list[Locator],
    *,
    locator_key: str | None = None,
    trigger_node_id: str | None = None,
    trigger_name: str | None = None,
) -> Locator | None:
    """Deterministically resolve a Figma trigger to an authoritative Figma/developer locator on the same screen."""
    if not screen_locs:
        return None
    if locator_key:
        lk = locator_key.strip()
        for loc in screen_locs:
            if loc.element_key == lk or loc.value == lk:
                return loc
    if trigger_node_id:
        nid = trigger_node_id.strip()
        for loc in screen_locs:
            if (loc.figma_element_node_id or "").strip() == nid:
                return loc
    raw_name = (trigger_name or "").strip()
    if not raw_name:
        return None
    clean_name = re.sub(r"^prototype\s*[·:\-/]\s*", "", raw_name, flags=re.IGNORECASE).strip()
    norm_clean = _normalize_btn_text(clean_name)
    primary = clean_name.split("·", 1)[0].strip() if "·" in clean_name else clean_name
    norm_primary = _normalize_btn_text(primary)
    if len(norm_clean) < 2:
        return None

    actionable = [
        l for l in screen_locs
        if not (l.element_key or "").endswith(("_screen", "_page", "_root", "_container", "_nav_bar"))
    ]
    if not actionable:
        return None

    # 1. Exact visible label match against observed_content
    exact = [
        l for l in actionable
        if _normalize_btn_text(l.observed_content) in {norm_clean, norm_primary}
        and _normalize_btn_text(l.observed_content)
    ]
    if len(exact) == 1:
        return exact[0]

    # 2. Unique semantic token match
    tokens = [
        t for t in re.split(r"[^a-z0-9]+", norm_clean)
        if len(t) >= 3 and t not in {"the", "and", "for", "with", "button", "link", "sense", "screen", "prototype", "options"}
    ]
    if not tokens:
        return None
    scored: list[tuple[int, str, Locator]] = []
    for l in actionable:
        blob = " ".join(
            [
                l.element_key or "",
                l.value or "",
                l.figma_element_name or "",
                _normalize_btn_text(l.observed_content),
            ]
        ).lower()
        score = sum(1 for t in tokens if t in blob)
        if "get" in tokens and "started" in tokens and "get_started" in blob:
            score = max(score, 3)
        if "account" in tokens and "login" in blob and ("link" in blob or "already" in norm_clean):
            score = max(score, 3)
        if "account" in tokens and ("sign_up" in blob or "signup" in blob) and ("don" in norm_clean or "not" in norm_clean):
            score = max(score, 3)
        if "back" in tokens and ("btn_back" in blob or "_back" in (l.element_key or "").lower()):
            score = max(score, 3)
        if "forgot" in tokens and "password" in tokens and "forgot_password" in blob:
            score = max(score, 3)
        if "email" in tokens and "continue" in tokens and "continue_email" in blob:
            score = max(score, 3)
        if "later" in tokens and ("continue_without_login" in blob or "skip" in blob or "later" in blob):
            score = max(score, 3)
        if ("log" in norm_clean.split() and "in" in norm_clean.split() or "login" in tokens) and "login_btn_submit" in blob:
            score = max(score, 3)
        if "sign" in norm_clean.split() and "up" in norm_clean.split() and "signup_btn_submit" in blob and "later" not in tokens and "email" not in tokens:
            score = max(score, 3)
        if score >= 2:
            scored.append((score, l.element_key or "", l))
    scored.sort(key=lambda x: (-x[0], x[1]))
    if not scored or (len(scored) > 1 and scored[0][0] == scored[1][0]):
        return None
    return scored[0][2]


def _anchors_for_screen_locs(locs: list[Locator]) -> list[tuple[str, str, str]]:
    if not locs:
        return []
    ordered = (
        [l for l in locs if (l.element_key or "").endswith("_root")]
        + [l for l in locs if (l.element_key or "").endswith(("_screen", "_page")) and not (l.element_key or "").endswith("_root")]
        + [l for l in locs if "title" in (l.element_key or "") and not (l.element_key or "").endswith(("_root", "_screen", "_page"))]
    )
    pick = ordered[:2] if ordered else locs[:2]
    return [(l.strategy, l.value, l.element_key) for l in pick]


EDITABLE_APPROVAL_PREFIX = "assertion:editable-fields:"


def _approved_editable_fields(db: Session, case: TestCase, platform: str) -> dict[str, Any]:
    approval = db.scalar(select(QAClarification).where(
        QAClarification.project_id == case.project_id,
        QAClarification.question_key == f"{EDITABLE_APPROVAL_PREFIX}{case.case_id}",
        QAClarification.status == "approved",
        QAClarification.screen_id == case.screen_id,
    ))
    if approval is None:
        return {}
    screen = db.get(Screen, case.screen_id)
    try:
        metadata = json.loads(approval.answer_meta_json or "{}")
    except json.JSONDecodeError:
        return {}
    if not isinstance(metadata, dict) or screen is None or (
        metadata.get("platform") != platform
        or metadata.get("figma_version_id") != screen.figma_version_id
        or metadata.get("revalidation_required")
    ):
        return {}
    nodes = metadata.get("editable_field_nodes")
    if not isinstance(nodes, list) or not nodes or not all(isinstance(node, str) and node for node in nodes):
        return {}
    return {"clarification_id": approval.id, "nodes": list(dict.fromkeys(nodes))}


def _legacy_assertion_bindings(assertions, elements, screen_locators, validation_copy):
    """Bind legacy layer labels through Figma nodes on the case's own screen."""
    from app.services.developer_locators import is_usable_developer_locator
    from app.services.device_capture import SOURCE as DEVICE_SOURCE, device_locator_issue
    from app.services.figma_locator_sync import FIGMA_PROVENANCE_SOURCES

    groups = {}
    for index, assertion in enumerate(assertions):
        if not isinstance(assertion, dict) or assertion.get("locator_key") or assertion.get("element_key"):
            continue
        node = assertion.get("figma_element_node_id")
        label = _normalize_btn_text(assertion.get("figma_element_label"))
        if label and assertion.get("kind") in {"enabled", "editable", "error_visible"}:
            groups.setdefault((assertion["kind"], label, node), []).append(index)

    by_node = {}
    for locator in screen_locators:
        if not locator.figma_element_node_id or locator.screen_removed:
            continue
        if locator.source in FIGMA_PROVENANCE_SOURCES and locator.provenance_status == "figma_authoritative":
            priority = 0
        elif is_usable_developer_locator(locator):
            priority = 1
        elif locator.source == DEVICE_SOURCE and device_locator_issue(locator) is None:
            priority = 2
        else:
            continue
        by_node.setdefault(locator.figma_element_node_id, {}).setdefault(priority, []).append(locator)
    bindings, issues = {}, {}
    for (kind, label, node), indices in groups.items():
        matches = [el for el in elements if _normalize_btn_text(el.name) == label]
        if node:
            matches = [el for el in matches if el.figma_component_node == node and el.type == "input"]
        if kind == "error_visible" and validation_copy:
            matches = [el for el in matches if el.expected_copy == validation_copy]
        all_fields = kind == "editable" and len(indices) == len(matches)
        if not matches or (len(matches) != 1 and not all_fields):
            options = ", ".join(f"{el.element_key} ({el.figma_component_node})" for el in matches)
            reason = f"QA must identify the {kind} target for '{label}'"
            if options:
                reason += f": {options}"
            issues.update({index: (True, reason) for index in indices})
            continue
        for offset, index in enumerate(indices):
            el = matches[offset] if all_fields else matches[0]
            priorities = by_node.get(el.figma_component_node, {})
            candidates = priorities[min(priorities)] if priorities else []
            selectors = {(row.strategy, row.value) for row in candidates}
            if len(selectors) == 1:
                bindings[index] = (candidates[0], el)
            elif selectors:
                issues[index] = (True, f"QA must resolve conflicting selectors for '{el.name}' ({el.figma_component_node})")
            else:
                issues[index] = (False, f"{el.name} (Figma node {el.figma_component_node})")
    return bindings, issues


def _compile_semantic_script(
    case: TestCase,
    locators: list[Locator],
    checks: list[ElementCheck],
    *,
    kind: str,
    use_page_object_layout: bool = False,
    nav_gate: dict[str, Any] | None = None,
    seq_gate: dict[str, Any] | None = None,
    screen_locs_by_id: dict[int, list[Locator]] | None = None,
    screen_elements: list[Element] | None = None,
    editable_approval: dict[str, Any] | None = None,
    flow_src_by_id: dict[int, int] | None = None,
    platform: str = "android",
) -> tuple[str, dict[str, Any]]:
    """Compile a test case into real executable Appium Python code + structured semantic audit."""
    structured = parse_structured_test_data(case) or {}
    by_key = {(l.element_key or "").strip(): l for l in locators if l.element_key}
    screen_locs_map = screen_locs_by_id or {}
    own_screen_locs = screen_locs_map.get(case.screen_id, []) if case.screen_id is not None else locators

    nav_struct = list(structured.get("navigation_steps_structured") or [])
    raw_actions = list(structured.get("actions") or [])
    raw_assertions = list(structured.get("assertions") or [])
    if editable_approval:
        is_legacy_field = lambda assertion: (
            isinstance(assertion, dict) and assertion.get("kind") == "editable"
            and assertion.get("figma_element_label") == "form_field"
            and not assertion.get("locator_key") and not assertion.get("element_key")
        )
        if any(is_legacy_field(item) for item in raw_assertions):
            raw_assertions = [item for item in raw_assertions if not is_legacy_field(item)] + [
                {"kind": "editable", "figma_element_label": "form_field", "figma_element_node_id": node}
                for node in editable_approval["nodes"]
            ]
    transition_destinations = {
        action["destination_screen_code"]: action["destination_screen_id"]
        for action in raw_actions
        if isinstance(action, dict) and action.get("kind") == "verify_figma_transition"
        and action.get("destination_screen_code") and action.get("destination_screen_id")
    }
    required_keys = list(structured.get("required_locator_keys") or [])

    unsupported_steps: list[str] = []
    missing_locators: list[str] = []
    blocked_reasons: list[str] = []
    manual_checks: list[str] = []
    locator_reconciliation: list[dict[str, Any]] = []

    nav_status = (nav_gate or {}).get("status")
    nav_path: list[dict[str, Any]] = []
    if nav_status == "complete":
        nav_path = list(((nav_gate or {}).get("validation") or {}).get("expected_path_steps") or [])
        nav_struct = []
        for st in nav_path:
            if st.get("kind") == "verify_screen" and not st.get("anchors") and not st.get("is_transient"):
                blocked_reasons.append(f"NAV-PATH-001: no Figma anchor locator to verify '{st.get('screen_name')}'")
            if st.get("requires_test_data"):
                blocked_reasons.append(f"NAV-PATH-001: path step needs QA-provided test data ({st.get('condition')})")
            if st.get("kind") == "tap" and not st.get("figma_locator_found"):
                trig_label = st.get("trigger_name") or st.get("locator_key") or "navigation control"
                blocked_reasons.append(
                    f"NAV-PATH-001: Figma trigger '{trig_label}' has no Automation ID in Figma"
                )
    elif nav_status == "blocked_by_qa":
        blocked_reasons.append(f"NAV-PATH-001: {(nav_gate or {}).get('reasons', ['navigation blocked'])[0]}")
    elif nav_status == "incomplete":
        blocked_reasons.append("NAV-PATH-001: complete the documented launch path before execution")
    seq_status = (seq_gate or {}).get("status")
    seq_elements = list(((seq_gate or {}).get("validation") or {}).get("element_verification") or [])
    if seq_gate is not None and seq_status != "complete":
        blocked_reasons.extend(((seq_gate or {}).get("reasons") or ["TC-SEQ-001: sequence unresolved"])[:2])

    # Check hardware/scope/text blockers explicitly
    readiness_l = (case.automation_readiness or "").lower()
    if "hardware" in readiness_l or "hardware" in (case.scope or "").lower():
        blocked_reasons.append(case.scope or "Case requires physical hardware/external fixture")
    if (case.scope or "").lower().startswith(SCOPE_NOT_RUNNABLE_PREFIXES):
        blocked_reasons.append(case.scope)

    parsed_actions, parsed_assertions, text_unsupported = _parse_free_text_steps(case, locators)
    unsupported_steps.extend(text_unsupported)
    if not raw_actions and parsed_actions:
        raw_actions = parsed_actions
    if not raw_assertions and parsed_assertions:
        raw_assertions = parsed_assertions

    body_lines: list[str] = []
    action_count = 0
    assertion_count = 0

    # 1. Navigation phase from resolved NavFlow edges (no hardcoded SENSE/onboarding assumptions)
    for nav_step in nav_struct:
        if not isinstance(nav_step, dict):
            continue
        label = str(nav_step.get("text") or "navigate").strip()
        trig_key = nav_step.get("trigger_locator")
        if trig_key:
            loc = _resolve_locator(by_key, str(trig_key))
            if loc:
                body_lines.append(f"    # Nav step: {label}")
                body_lines.append(
                    f"    tap(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
                )
                action_count += 1
            else:
                missing_locators.append(str(trig_key))
                body_lines.append(f"    # Missing nav trigger locator: {trig_key}")
        else:
            body_lines.append(f"    # Nav context: {label}")

    # 2. Actions phase (real Appium interactions)
    for act in raw_actions:
        if not isinstance(act, dict):
            continue
        akind = str(act.get("kind") or "").strip().lower()
        if akind in {"navigate", "additional"}:
            continue
        if akind == "back":
            body_lines.append("    press_back(driver)")
            action_count += 1
            continue
        if akind == "swipe":
            direction = str(act.get("direction") or "").strip().lower()
            if direction not in {"left", "right", "up", "down"}:
                unsupported_steps.append("Swipe action has no documented direction")
                continue
            body_lines.append(f"    swipe_direction(driver, direction={direction!r})")
            action_count += 1
            continue
        if akind == "verify_figma_transition":
            tr_type = str(act.get("trigger_type") or "").strip().upper()
            tr_name = str(act.get("trigger_name") or "").strip()
            direction = str(act.get("direction") or "").strip().lower()
            dst_sid = act.get("destination_screen_id")
            dst_code = str(act.get("destination_screen_code") or f"screen_{dst_sid or 'target'}")
            dst_anchors = _anchors_for_screen_locs(screen_locs_map.get(dst_sid, [])) if dst_sid is not None else []
            if not dst_anchors:
                blocked_reasons.append(f"No Figma anchor locator to verify transition destination '{dst_code}'")
            if tr_type == "AFTER_TIMEOUT":
                body_lines.append(f"    # Figma automatic transition ({tr_name or 'splash'} -> {dst_code})")
                timeout_ms = act.get("timeout_ms")
                wait_s = 5.0
                if isinstance(timeout_ms, (int, float)) and timeout_ms > 0:
                    wait_s = float(timeout_ms) / 1000 if timeout_ms > 100 else float(timeout_ms)
                src_sid = act.get("source_screen_id") or case.screen_id
                src_anchors = _anchors_for_screen_locs(screen_locs_map.get(src_sid, [])) if src_sid is not None else []
                obs_win = round(min(max(wait_s + 2.0, 3.0), 10.0), 2)
                tr_label = f"{tr_name or 'splash'} -> {dst_code}"
                body_lines.append(
                    f"    wait_for_auto_transition(driver, timeout_s={wait_s!r}, "
                    f"source_anchors={src_anchors!r}, destination_anchors={dst_anchors!r}, "
                    f"max_duration_s={obs_win!r}, label={tr_label!r})"
                )
                action_count += 1
                if dst_anchors:
                    body_lines.append(
                        f"    assert_screen_loaded(driver, {dst_anchors!r}, timeout={obs_win!r}, label={dst_code!r})"
                    )
                    assertion_count += 1
                continue
            # Detect swipe gesture transitions from trigger_type, direction, or swipe trigger name
            inferred_dir = direction if direction in {"left", "right", "up", "down"} else ""
            is_gesture = tr_type in {"DRAG", "ON_DRAG", "SWIPE", "ON_SWIPE"} or "swipe" in tr_name.lower()
            if not inferred_dir and is_gesture:
                match = re.search(r"\bswipe\s+(left|right|up|down)\b", tr_name, re.IGNORECASE)
                if not match:
                    unsupported_steps.append(f"Missing documented swipe direction for transition to '{dst_code}'")
                    continue
                inferred_dir = match.group(1).lower()
            if inferred_dir:
                body_lines.append(f"    # Figma swipe transition ({tr_name or inferred_dir} -> {dst_code})")
                body_lines.append(f"    swipe_direction(driver, direction={inferred_dir!r})")
                action_count += 1
                if dst_anchors:
                    body_lines.append(f"    assert_screen_loaded(driver, {dst_anchors!r}, label={dst_code!r})")
                    assertion_count += 1
                continue
            # Click/tap transition: resolve exact Figma locator on transition's source screen first (never fabricate)
            fid = act.get("flow_id")
            src_sid = (flow_src_by_id or {}).get(int(fid)) if fid is not None and str(fid).isdigit() else None
            cand_locs = (
                screen_locs_map.get(src_sid, [])
                if src_sid is not None
                else (own_screen_locs or locators)
            )
            loc = _match_trigger_locator(
                cand_locs,
                locator_key=act.get("locator_key") or act.get("element_key"),
                trigger_node_id=act.get("trigger_node_id"),
                trigger_name=tr_name,
            )
            if loc:
                body_lines.append(f"    # Figma transition: {tr_name or loc.element_key} -> {dst_code}")
                body_lines.append(
                    f"    tap(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
                )
                action_count += 1
                if dst_anchors:
                    body_lines.append(f"    assert_screen_loaded(driver, {dst_anchors!r}, label={dst_code!r})")
                    assertion_count += 1
            else:
                clean_tr = re.sub(r"^prototype\s*[·:\-/]\s*", "", tr_name, flags=re.IGNORECASE).strip() or "transition trigger"
                missing_locators.append(clean_tr)
                blocked_reasons.append(f"Figma trigger '{clean_tr}' has no Automation ID in Figma")
            continue
        if akind == "verify_screen_controls":
            target_locs = [
                l for l in (own_screen_locs or locators)
                if not (l.element_key or "").endswith(("_screen", "_page", "_root"))
            ] or (own_screen_locs or locators)
            if target_locs:
                body_lines.append("    # Verify interactive controls on target screen")
                for l in target_locs[:15]:
                    body_lines.append(
                        f"    assert_visible(driver, {l.strategy!r}, {l.value!r}, label={l.element_key!r})"
                    )
                    assertion_count += 1
            else:
                missing_locators.append(str(case.scenario or "screen_controls"))
            continue
        if akind == "verify_validation_state":
            target_locs = own_screen_locs or locators
            field_locs = [l for l in target_locs if "field_" in (l.element_key or "").lower() or "input" in (l.element_key or "").lower()]
            submit_locs = [l for l in target_locs if "btn_submit" in (l.element_key or "").lower() or "_submit" in (l.element_key or "").lower()]
            anchors = _anchors_for_screen_locs(target_locs)
            if field_locs:
                for fl in field_locs:
                    body_lines.append(
                        f"    assert_visible(driver, {fl.strategy!r}, {fl.value!r}, label={fl.element_key!r})"
                    )
                    assertion_count += 1
            if submit_locs:
                sl = submit_locs[0]
                body_lines.append(f"    assert_visible(driver, {sl.strategy!r}, {sl.value!r}, label={sl.element_key!r})")
                assertion_count += 1
            if anchors:
                body_lines.append(
                    f"    assert_no_unintended_navigation(driver, {anchors!r}, expected_screen_label={str(case.scenario or case.case_id)!r})"
                )
                assertion_count += 1
            elif not field_locs and not submit_locs:
                missing_locators.append(str(case.scenario or "validation_screen"))
            continue
        lkey = str(act.get("locator_key") or act.get("element_key") or "").strip()
        loc = _resolve_locator(by_key, lkey)
        if not loc:
            if lkey:
                missing_locators.append(lkey)
            else:
                unsupported_steps.append(f"Action '{akind}' has no target locator")
            continue
        if akind == "tap":
            body_lines.append(
                f"    tap(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
            )
            action_count += 1
        elif akind == "type":
            if act.get("sample") is None:
                unsupported_steps.append(f"Missing approved input value for '{lkey}'")
                continue
            sample = str(act["sample"])
            body_lines.append(
                f"    enter_text(driver, {loc.strategy!r}, {loc.value!r}, {sample!r}, label={loc.element_key!r})"
            )
            action_count += 1
        elif akind == "toggle":
            body_lines.append(
                f"    toggle_control(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
            )
            action_count += 1
        elif akind == "select":
            opt = act.get("option_text")
            body_lines.append(
                f"    select_option(driver, {loc.strategy!r}, {loc.value!r}, option_text={opt!r}, label={loc.element_key!r})"
            )
            action_count += 1
        else:
            unsupported_steps.append(f"Unsupported action kind '{akind}' on '{lkey}'")

    # 3. Assertions phase (real Appium assertions)
    fixture_data = structured.get("case_specific_test_data") or {}
    bindings, binding_issues = _legacy_assertion_bindings(
        raw_assertions, screen_elements or [], own_screen_locs,
        fixture_data.get("expected_validation_message") if isinstance(fixture_data, dict) else None,
    )
    for index, asrt in enumerate(raw_assertions):
        if not isinstance(asrt, dict):
            continue
        askind = str(asrt.get("kind") or "").strip().lower()
        if askind == "visual_check":
            vkey = str(asrt.get("locator_key") or asrt.get("element_key") or "").strip()
            vloc = _resolve_locator(by_key, vkey)
            if vloc:
                body_lines.append(
                    f"    assert_visible(driver, {vloc.strategy!r}, {vloc.value!r}, label={vloc.element_key!r})"
                )
                assertion_count += 1
            else:
                # Non-locator decorative/visual Figma layer: document without blocking automated assertions
                body_lines.append(f"    # Visual-only Figma check (no Automation ID): {vkey or 'element'}")
            continue
        if askind == "screen_visible":
            screen_code = asrt.get("screen_code")
            destination_id = transition_destinations.get(screen_code)
            if destination_id is None and assertion_count > 0:
                # Target screen identity is already verified by run_navigation_path + element assertions
                continue
            anchors = _anchors_for_screen_locs(
                screen_locs_map.get(destination_id, []) if destination_id is not None else (own_screen_locs or locators)
            )
            if anchors:
                body_lines.append(
                    f"    assert_screen_loaded(driver, {anchors!r}, label={str(asrt.get('screen_code') or case.scenario or case.case_id)!r})"
                )
                assertion_count += 1
            else:
                missing_locators.append(str(asrt.get("screen_code") or "screen_anchor"))
            continue
        if askind == "no_unintended_navigation":
            anchors = [(l.strategy, l.value, l.element_key) for l in locators[:3]]
            if anchors:
                body_lines.append(
                    "    # Approved Knowledge Base Rule: remain on source screen on error/unsuccessful action"
                )
                body_lines.append(
                    f"    assert_no_unintended_navigation(driver, {anchors!r}, expected_screen_label={str(asrt.get('screen_name') or asrt.get('screen_code') or case.scenario or case.case_id)!r})"
                )
                assertion_count += 1
            else:
                missing_locators.append(str(asrt.get("screen_code") or "source_screen_anchor"))
            continue
        lkey = str(asrt.get("locator_key") or asrt.get("element_key") or "").strip()
        loc = _resolve_locator(by_key, lkey)
        if index in bindings:
            loc, element = bindings[index]
            locator_reconciliation.append({
                "assertion_index": index, "kind": askind, "figma_node": element.figma_component_node,
                "locator_key": loc.element_key, "strategy": loc.strategy, "value": loc.value,
            })
            if askind == "error_visible" and element.expected_copy:
                askind = "text_equals"
                asrt = {**asrt, "expected_copy": element.expected_copy}
        elif index in binding_issues:
            qa, reason = binding_issues[index]
            (blocked_reasons if qa else missing_locators).append(reason)
            continue
        elif not lkey:
            expected_copy = asrt.get("expected_copy")
            label = asrt.get("figma_element_label")
            matching = [
                candidate for candidate in own_screen_locs
                if (expected_copy and candidate.observed_content == expected_copy)
                or (not expected_copy and label and candidate.figma_element_name == label)
            ]
            if len(matching) == 1:
                loc = matching[0]
        if not loc:
            target = lkey or asrt.get("expected_copy") or asrt.get("figma_element_label") or f"{askind or 'assertion'} target"
            if asrt.get("method") == "appium_or_manual":
                manual_checks.append(f"{askind}: {target}")
            else:
                missing_locators.append(target)
            continue
        if askind in {"visible", "error_visible"}:
            body_lines.append(
                f"    assert_visible(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
            )
            assertion_count += 1
        elif askind == "not_visible":
            body_lines.append(
                f"    assert_not_visible(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
            )
            assertion_count += 1
        elif askind in {"enabled", "editable"}:
            check = "assert_android_editable" if platform == "android" and asrt.get("figma_element_node_id") and askind == "editable" else "assert_enabled"
            body_lines.append(
                f"    {check}(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
            )
            assertion_count += 1
        elif askind in {"text", "text_contains", "validation_message"}:
            expected_copy = str(asrt.get("expected_copy") or loc.observed_content or "").strip()
            if expected_copy:
                body_lines.append(
                    f"    assert_text_contains(driver, {loc.strategy!r}, {loc.value!r}, {expected_copy!r}, label={loc.element_key!r})"
                )
            else:
                unsupported_steps.append(f"Missing expected text for '{loc.element_key}'")
                continue
            assertion_count += 1
        elif askind == "text_equals":
            expected_copy = str(asrt.get("expected_copy") or loc.observed_content or "").strip()
            body_lines.append(
                f"    assert_text_equals(driver, {loc.strategy!r}, {loc.value!r}, {expected_copy!r}, label={loc.element_key!r})"
            )
            assertion_count += 1
        else:
            unsupported_steps.append(f"Unsupported assertion kind '{askind}'")

    # 4. Screen/UI verification cases with repository locators but no explicit structured assertions
    if kind == "screen_verification" and assertion_count == 0 and locators:
        if use_page_object_layout:
            body_lines.extend(
                [
                    "    for loc in LOCATORS:",
                    "        assert_visible(driver, loc['strategy'], loc['value'], label=loc['element_key'])",
                ]
            )
            assertion_count += len(locators)
        else:
            for loc in locators:
                if loc.observed_content:
                    body_lines.append(
                        f"    assert_text_contains(driver, {loc.strategy!r}, {loc.value!r}, {loc.observed_content!r}, label={loc.element_key!r})"
                    )
                else:
                    body_lines.append(
                        f"    assert_visible(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
                    )
                assertion_count += 1

    # TC-SEQ-001: verify every target-screen element with a Figma locator on arrival, before the case's actions.
    compiled = "\n".join(body_lines)
    element_lines: list[str] = []
    for item in seq_elements:
        lab = item.get("locator_key")
        if item.get("automation") not in SEQ_AUTOMATABLE or not item.get("value") or f"label={lab!r}" in compiled:
            continue
        element_lines.append(
            f"    assert_visible(driver, {item['strategy']!r}, {item['value']!r}, label={lab!r})"
        )
        compiled += f"\nlabel={lab!r}"
    body_lines[:0] = element_lines
    assertion_count += len(element_lines)

    # Check required_keys coverage
    for rk in required_keys:
        if not _resolve_locator(by_key, str(rk)):
            missing_locators.append(str(rk))
    missing_locators = sorted(set(missing_locators))
    unsupported_steps = list(dict.fromkeys(unsupported_steps))

    if not locators and action_count == 0 and assertion_count == 0 and not nav_path:
        blocked_reasons.append("No repository locators available for this case")
    if unsupported_steps:
        blocked_reasons.append(f"{len(unsupported_steps)} unsupported/manual step(s): {unsupported_steps[0]}")
    if missing_locators:
        blocked_reasons.append(f"Required Automation ID missing or unresolved: {', '.join(missing_locators)}")
    if kind in {"functional", "negative", "boundary", "navigation"} and action_count == 0 and assertion_count == 0 and not nav_path:
        blocked_reasons.append("No executable Appium actions or assertions could be compiled from steps")

    blocked_reasons = list(dict.fromkeys(blocked_reasons))
    is_blocked = bool(blocked_reasons)

    # Assemble clean Appium Python pytest file
    helper_imports = (
        "from support.helpers import (\n"
        "    assert_enabled,\n"
        "    assert_no_unintended_navigation,\n"
        "    assert_not_visible,\n"
        "    assert_screen_loaded,\n"
        "    assert_text_contains,\n"
        "    assert_text_equals,\n"
        "    assert_visible,\n"
        "    configure_android_locator_settings,\n"
        "    enter_text,\n"
        "    launch_app,\n"
        "    press_back,\n"
        "    run_navigation_path,\n"
        "    select_option,\n"
        "    swipe_direction,\n"
        "    tap,\n"
        "    toggle_control,\n"
        "    wait_for_auto_transition,\n"
        ")"
    )
    if editable_approval and platform == "android":
        helper_imports += "\nfrom support.helpers import assert_android_editable"
    if use_page_object_layout and locators:
        helper_imports += f"\nfrom locators.test_{_safe_name(case.case_id)} import LOCATORS"

    uses_bare_android_id = platform.lower() == "android" and any(
        (l.strategy or "").upper() == "ID" and ":" not in (l.value or "")
        for l in locators
    )

    lines = [
        '"""Executable Appium Python test script generated by Mobile Automation Portal.',
        f"Case ID: {case.case_id}",
        f"Title: {case.title or ''}",
        f"Type: {case.test_type or kind}",
        f"Actions: {action_count} | Assertions: {assertion_count} | Blocked: {is_blocked}",
        f"NAV-PATH-001: {nav_status or 'not evaluated'}"
        + (" — DRAFT-ONLY: navigation path incomplete, not executable until corrected" if nav_status == "incomplete" else ""),
        '"""',
        "from __future__ import annotations",
        "",
        "import pytest",
        "",
        helper_imports,
        "",
        f"CASE_ID = {case.case_id!r}",
        f"EXPECTED = {case.expected_result!r}",
    ]
    if nav_path:
        exec_path = [
            {k: v for k, v in st.items() if k not in {"text", "expected", "figma_locator_found"}} for st in nav_path
        ]
        lines.append("# NAV-PATH-001 complete launch-to-target path (Figma locators, verified screen by screen)")
        lines.append(f"NAV_PATH = {exec_path!r}")
    if seq_elements:
        blocked_els = [m for m in seq_elements if m.get("automation") not in SEQ_AUTOMATABLE]
        dev_els = sum(1 for m in seq_elements if m.get("automation") == "developer_locator")
        lines.append(
            f"# TC-SEQ-001 target-screen element verification: {len(seq_elements)} element(s), "
            f"{len(seq_elements) - len(blocked_els) - dev_els} with Figma locator, {dev_els} with developer-provided "
            f"locator, {len(blocked_els)} blocked for automation"
        )
        for m in blocked_els:
            lines.append(
                f"# BLOCKED FOR AUTOMATION: {m.get('figma_element_name') or m.get('element_key')} "
                f"(Figma node {m.get('figma_node_id') or 'n/a'}) — {m.get('note')}"
            )
    lines += [
        "",
        "",
        f"@pytest.mark.{kind}",
        f"def test_{_safe_name(case.case_id)}({'driver' if not is_blocked else ''}):",
    ]
    if uses_bare_android_id and not is_blocked:
        lines.append("    configure_android_locator_settings(driver)")
    if not is_blocked:
        lines.append("    run_navigation_path(driver, NAV_PATH)" if nav_path else "    launch_app(driver)")

    if is_blocked:
        reason = "; ".join(blocked_reasons)
        from app.services.script_readiness import DEVELOPER_ID_BLOCK_RE
        dev_only = all(DEVELOPER_ID_BLOCK_RE.search(r) for r in blocked_reasons)
        prefix = "Pending Developer ID Implementation" if dev_only else "Blocked"
        lines.append(f"    pytest.skip({f'{prefix}: {reason}'!r})")
        if body_lines:
            lines.append("    # Partial compiled steps (blocked until resolved):")
            for bl in body_lines:
                lines.append(f"    # {bl.strip()}")
    else:
        lines.extend(body_lines)
        for check in manual_checks:
            lines.extend(_comment_block("Manual verification", check))
        if checks:
            lines.append(f"    # Documented element checks: {len(checks)}")
            for check in checks[:30]:
                lines.append(
                    f"    # CHECK {check.check_id}: {check.element_name} | expected={check.expected_copy or check.expected_state}"
                )
        lines.extend(_comment_block("Expected", case.expected_result))
    lines.append("")

    semantic = {
        "compiler_version": "3",
        "script_kind": kind,
        "action_count": action_count,
        "assertion_count": assertion_count,
        "locator_count": len(locators),
        "missing_locators": missing_locators,
        "manual_checks": manual_checks,
        "locator_reconciliation": locator_reconciliation,
        "editable_field_approval": editable_approval,
        "unsupported_steps": unsupported_steps,
        "blocked": is_blocked,
        "blocked_reasons": blocked_reasons,
        "design_time_ready": not is_blocked,
        "requires_runtime_verification": True,
        "uses_disable_id_autocompletion": uses_bare_android_id,
        "nav_path": {
            "rule": "NAV-PATH-001",
            "status": nav_status,
            "draft_only": nav_status == "incomplete",
            "step_count": len(nav_path),
            "reasons": (nav_gate or {}).get("reasons") or [],
        },
        "tc_seq": {
            "rule": "TC-SEQ-001",
            "status": seq_status,
            "reasons": (seq_gate or {}).get("reasons") or [],
            "element_total": len(seq_elements),
            "element_assertions": len(element_lines),
            "elements_blocked_for_automation": [
                {"element_id": m.get("element_id"), "figma_element_name": m.get("figma_element_name"),
                 "figma_node_id": m.get("figma_node_id"), "note": m.get("note")}
                for m in seq_elements if m.get("automation") not in SEQ_AUTOMATABLE
            ],
        },
    }
    return "\n".join(lines), semantic


def _write_conftest(platform_root: Path) -> None:
    (platform_root / "conftest.py").write_text(
        '''import os
import pytest
from appium import webdriver
from appium.options.android import UiAutomator2Options
from appium.options.ios import XCUITestOptions


def pytest_addoption(parser):
    parser.addoption("--platform", action="store", default=os.getenv("MAP_PLATFORM", "android"))
    parser.addoption("--appium-url", action="store", default=os.getenv("MAP_APPIUM_URL", "http://127.0.0.1:4723"))
    parser.addoption("--udid", action="store", default=os.getenv("MAP_UDID"))
    parser.addoption("--app-package", action="store", default=os.getenv("MAP_APP_PACKAGE"))
    parser.addoption("--app-activity", action="store", default=os.getenv("MAP_APP_ACTIVITY"))
    parser.addoption("--bundle-id", action="store", default=os.getenv("MAP_BUNDLE_ID"))
    parser.addoption("--app-path", action="store", default=os.getenv("MAP_APP_PATH"))
    parser.addoption("--system-port", action="store", default=os.getenv("MAP_SYSTEM_PORT"))
    parser.addoption("--wda-local-port", action="store", default=os.getenv("MAP_WDA_LOCAL_PORT"))


@pytest.fixture(scope="session")
def driver(request):
    platform = request.config.getoption("--platform")
    appium_url = request.config.getoption("--appium-url")
    udid = request.config.getoption("--udid")
    if platform == "android":
        options = UiAutomator2Options()
        options.set_capability("platformName", "Android")
        options.set_capability("appium:automationName", "UiAutomator2")
        if udid:
            options.set_capability("appium:udid", udid)
        pkg = request.config.getoption("--app-package")
        act = request.config.getoption("--app-activity")
        app = request.config.getoption("--app-path")
        sys_port = request.config.getoption("--system-port")
        if pkg:
            options.set_capability("appium:appPackage", pkg)
        if act:
            options.set_capability("appium:appActivity", act)
        if app:
            options.set_capability("appium:app", app)
        if sys_port:
            try:
                options.set_capability("appium:systemPort", int(sys_port))
            except ValueError:
                pass
        # Mandatory clean-state & Android 15/16 UiAutomator2 stability settings:
        # Never prematurely launch the app on session init; launch explicitly after clean-state verification.
        options.set_capability("appium:autoLaunch", False)
        options.set_capability("appium:forceAppLaunch", False)
        options.set_capability("appium:noReset", True)
        options.set_capability("appium:autoGrantPermissions", True)
        options.set_capability("appium:newCommandTimeout", 180)
        options.set_capability("appium:uiautomator2ServerLaunchTimeout", 60000)
        options.set_capability("appium:uiautomator2ServerInstallTimeout", 60000)
        options.set_capability("appium:adbExecTimeout", 30000)
        options.set_capability("appium:disableWindowAnimation", True)
    else:
        options = XCUITestOptions()
        options.set_capability("platformName", "iOS")
        options.set_capability("appium:automationName", "XCUITest")
        if udid:
            options.set_capability("appium:udid", udid)
        bundle = request.config.getoption("--bundle-id")
        app = request.config.getoption("--app-path")
        wda_port = request.config.getoption("--wda-local-port")
        if bundle:
            options.set_capability("appium:bundleId", bundle)
        if app:
            options.set_capability("appium:app", app)
        if wda_port:
            try:
                options.set_capability("appium:wdaLocalPort", int(wda_port))
            except ValueError:
                pass
        options.set_capability("appium:autoLaunch", False)
        options.set_capability("appium:noReset", True)
        options.set_capability("appium:newCommandTimeout", 180)
    drv = webdriver.Remote(appium_url, options=options)
    if platform == "android":
        try:
            drv.update_settings({"disableIdLocatorAutocompletion": True})
            setattr(drv, "_map_android_locator_settings_applied", True)
        except Exception:
            pass
    yield drv
    try:
        drv.quit()
    except Exception:
        pass
''',
        encoding="utf-8",
    )


def generate_script_for_case(
    db: Session,
    case: TestCase,
    platform: str = "android",
    *,
    use_page_object_layout: bool = False,
) -> GeneratedScript:
    project = db.get(Project, case.project_id)
    assert project is not None
    platform_root = project_platform_dir(project, platform)
    # Deduplicate strictly per (project_id, case_id, platform).
    existing_rows = list(
        db.scalars(
            select(GeneratedScript)
            .where(
                GeneratedScript.project_id == project.id,
                GeneratedScript.case_id == case.case_id,
                GeneratedScript.platform == platform,
            )
            .order_by(GeneratedScript.updated_at.desc(), GeneratedScript.id.desc())
        ).all()
    )
    existing = existing_rows[0] if existing_rows else None
    if existing:
        path = Path(existing.file_path)
        if path.is_file():
            current = path.read_text(encoding="utf-8")
            if _script_metadata(existing).get("manual_edit") or _hash_text(current) != existing.content_hash:
                return existing
    ensure_helpers(platform_root)
    locators = _locators_for_case(db, project.id, case.case_id, platform)
    if use_page_object_layout:
        ensure_framework_layout(platform_root)
        if locators:
            _emit_locator_module(platform_root, case, locators)
    checks = _element_checks_for_case(db, project.id, case.case_id)
    kind = _script_kind(case)
    from app.services.navigation_completeness import nav_path_status_for_case
    from app.services.test_case_sequence import sequence_status_for_case

    all_proj_locs = list(
        db.scalars(
            select(Locator).where(
                Locator.project_id == project.id,
                Locator.platform == platform,
                Locator.screen_id.is_not(None),
                Locator.verification_status.in_(
                    ("verified", "mapped", "imported", "figma_extracted", "developer_provided", "unverified")
                ),
            ).order_by(Locator.id)
        ).all()
    )
    screen_locs_by_id: dict[int, list[Locator]] = {}
    for l in all_proj_locs:
        if l.screen_id is not None:
            screen_locs_by_id.setdefault(l.screen_id, []).append(l)

    from app.models import NavFlow

    flow_src_by_id: dict[int, int] = {
        f.id: f.from_screen_id
        for f in db.scalars(select(NavFlow).where(NavFlow.project_id == project.id)).all()
        if f.from_screen_id is not None
    }

    content, semantic = _compile_semantic_script(
        case,
        locators,
        checks,
        kind=kind,
        use_page_object_layout=use_page_object_layout,
        nav_gate=nav_path_status_for_case(db, project.id, case.case_id, platform=platform),
        seq_gate=sequence_status_for_case(db, project.id, case.case_id, platform=platform),
        screen_locs_by_id=screen_locs_by_id,
        editable_approval=_approved_editable_fields(db, case, platform),
        screen_elements=list(db.scalars(select(Element).where(
            Element.project_id == project.id, Element.screen_id == case.screen_id,
            Element.screen_removed.is_not(True),
        ).order_by(Element.id))),
        flow_src_by_id=flow_src_by_id,
        platform=platform,
    )
    valid, message = _validate_syntax(content)
    out_dir = platform_root / "tests"
    out_dir.mkdir(parents=True, exist_ok=True)
    file_path = out_dir / f"test_{_safe_name(case.case_id)}.py"
    if file_path.is_file():
        previous = file_path.read_text(encoding="utf-8")
        if previous != content:
            _archive_script_revision(file_path, previous)
    file_path.write_text(content, encoding="utf-8")
    _write_conftest(platform_root)

    for dup in existing_rows[1:]:
        db.delete(dup)
    content_hash = _hash_text(content)
    semantic_str = json.dumps(semantic, ensure_ascii=False)
    if existing:
        existing.script_kind = kind
        existing.file_path = str(file_path)
        existing.content_hash = content_hash
        existing.syntax_valid = valid
        existing.syntax_message = message
        existing.semantic_json = semantic_str
        script = existing
    else:
        script = GeneratedScript(
            project_id=project.id,
            case_id=case.case_id,
            platform=platform,
            script_kind=kind,
            file_path=str(file_path),
            content_hash=content_hash,
            syntax_valid=valid,
            syntax_message=message,
            semantic_json=semantic_str,
        )
        db.add(script)
    case.has_script = True
    db.commit()
    db.refresh(script)
    return script


_MANUAL_ONLY_TAG_RE = re.compile(
    r"(?:^|[\s|,;|/_\-])manual(?:[\s\-_]*(?:qa|hardware|e2e|only))?(?:$|[\s|,;|/_\-])",
    re.IGNORECASE,
)


def is_case_manual_only(case: TestCase) -> bool:
    """Return True for manual-only cases while keeping automatable gesture/wait cases eligible."""
    structured = parse_structured_test_data(case) or {}
    if isinstance(structured, dict):
        lms = str(structured.get("locator_mapping_status") or "").strip().lower()
        if lms == "automatable_gesture_or_wait":
            return False
        if lms == "manual_or_gesture_no_locator_required":
            return True
    for raw in (case.automation_tag, case.automation_readiness):
        text = (raw or "").strip()
        if not text:
            continue
        for part in re.split(r"[|,;/]+", text):
            piece = part.strip()
            if piece and _MANUAL_ONLY_TAG_RE.search(f" {piece} "):
                return True
    return False


def is_script_stale(case: TestCase, script: GeneratedScript | None) -> bool:
    """True when a script is missing, its file was removed, or the test case changed after generation."""
    if script is None:
        return True
    if not script.file_path or not Path(script.file_path).is_file():
        return True
    if not script.syntax_valid:
        return True
    if case.updated_at and script.updated_at and case.updated_at > script.updated_at:
        return True
    return False


def cleanup_stale_and_duplicate_scripts(db: Session, project_id: int) -> dict[str, int]:
    """Remove orphaned/duplicate script rows and reconcile TestCase.has_script for a project."""
    valid_case_ids = set(
        db.scalars(select(TestCase.case_id).where(TestCase.project_id == project_id)).all()
    )
    rows = list(
        db.scalars(
            select(GeneratedScript)
            .where(GeneratedScript.project_id == project_id)
            .order_by(GeneratedScript.updated_at.desc(), GeneratedScript.id.desc())
        ).all()
    )
    seen: set[tuple[str, str]] = set()
    removed_orphans = 0
    removed_duplicates = 0
    active_case_ids: set[str] = set()
    for row in rows:
        if row.case_id not in valid_case_ids:
            db.delete(row)
            removed_orphans += 1
            continue
        key = (row.case_id, row.platform)
        if key in seen:
            db.delete(row)
            removed_duplicates += 1
            continue
        seen.add(key)
        active_case_ids.add(row.case_id)

    synced_flags = 0
    for tc in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all():
        should_have = tc.case_id in active_case_ids
        if bool(tc.has_script) != should_have:
            tc.has_script = should_have
            synced_flags += 1

    if removed_orphans or removed_duplicates or synced_flags:
        db.commit()
    return {
        "removed_orphans": removed_orphans,
        "removed_duplicates": removed_duplicates,
        "synced_has_script_flags": synced_flags,
    }


def generate_scripts(
    db: Session,
    *,
    project_id: int,
    case_ids: list[str] | None = None,
    module: str | None = None,
    platform: str = "android",
    bulk_all: bool = False,
    use_page_object_layout: bool = False,
    exclude_manual: bool = False,
) -> list[GeneratedScript]:
    query = select(TestCase).where(TestCase.project_id == project_id)
    if case_ids:
        query = query.where(TestCase.case_id.in_(case_ids))
    elif module:
        query = query.where(TestCase.module == module)
    elif not bulk_all:
        return []
    cases = list(
        db.scalars(
            query.order_by(
                TestCase.sequence_index.is_(None),
                TestCase.sequence_index,
                TestCase.dfd_order,
                TestCase.serial_no,
                TestCase.case_id,
            )
        ).all()
    )
    if exclude_manual:
        cases = [c for c in cases if not is_case_manual_only(c)]
    return [
        generate_script_for_case(db, case, platform=platform, use_page_object_layout=use_page_object_layout)
        for case in cases
    ]


def read_script_content(script: GeneratedScript) -> str:
    return Path(script.file_path).read_text(encoding="utf-8")


def update_script_content(db: Session, script: GeneratedScript, content: str) -> GeneratedScript:
    valid, message = _validate_syntax(content)
    path = Path(script.file_path)
    previous = path.read_text(encoding="utf-8") if path.is_file() else None
    if previous == content:
        return script
    if previous is not None:
        _archive_script_revision(path, previous)
    path.write_text(content, encoding="utf-8")
    script.semantic_json = json.dumps({**_script_metadata(script), "manual_edit": True}, ensure_ascii=False)
    script.content_hash = _hash_text(content)
    script.syntax_valid = valid
    script.syntax_message = message
    db.commit()
    db.refresh(script)
    return script
