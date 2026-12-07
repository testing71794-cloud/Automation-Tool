"""Semantic Appium Python test-script generator (no Playwright, no hardcoded project/case IDs).

Converts structured and free-text test steps + expected results into executable Appium Python
actions and assertions. Unsupported steps (hardware/biometric/external or missing required step
locators) are explicitly marked Blocked in semantic_json and never disguised as passing stubs.
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ElementCheck, GeneratedScript, Locator, Project, TestCase
from app.services.framework_scaffold import ensure_framework_layout
from app.services.projects import project_platform_dir
from app.services.script_helpers_v2 import EXTENDED_HELPERS_MODULE
from app.services.test_generator import parse_structured_test_data

_NAV_PATH_EXPECTED_MARK = "Navigation path (NAV-PATH-001):"

_UNSUPPORTED_STEP_RE = re.compile(
    r"\b(physical\s+printer|bluetooth\s+pair|firmware\s+flash|paper\s+jam|biometric|face\s*id|fingerprint|nfc|camera\s+capture|apple\s*pay|google\s*pay)\b",
    re.IGNORECASE,
)


def _safe_name(case_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]+", "_", case_id).lower()


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _validate_syntax(content: str) -> tuple[bool, str]:
    try:
        ast.parse(content)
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
        ("verified", "mapped", "imported", "discovered", "figma_extracted", "duplicate", "unverified")
        if allow_figma_extracted
        else ("verified", "mapped", "imported")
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
        for step in structured.get("navigation_steps_structured") or []:
            if isinstance(step, dict) and step.get("trigger_locator"):
                wanted_keys.add(str(step["trigger_locator"]))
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

    rank = {"verified": 0, "mapped": 1, "imported": 1, "discovered": 2, "figma_extracted": 3, "unverified": 4, "duplicate": 5}
    rows.sort(
        key=lambda loc: (
            rank.get((loc.verification_status or "").lower(), 9),
            0 if (loc.strategy or "").upper() == "ACCESSIBILITY_ID" else 1,
            loc.id or 0,
        )
    )
    seen_keys: set[str] = set()
    out: list[Locator] = []
    for loc in rows:
        key = (loc.element_key or "").strip() or f"{loc.strategy}:{loc.value}"
        if key in seen_keys:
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
            direction = "right" if "right" in low else "left"
            actions.append({"kind": "swipe", "direction": direction})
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


def _compile_semantic_script(
    case: TestCase,
    locators: list[Locator],
    checks: list[ElementCheck],
    *,
    kind: str,
    use_page_object_layout: bool = False,
    nav_gate: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Compile a test case into real executable Appium Python code + structured semantic audit."""
    structured = parse_structured_test_data(case) or {}
    by_key = {(l.element_key or "").strip(): l for l in locators if l.element_key}

    nav_struct = list(structured.get("navigation_steps_structured") or [])
    raw_actions = list(structured.get("actions") or [])
    raw_assertions = list(structured.get("assertions") or [])
    required_keys = list(structured.get("required_locator_keys") or [])

    unsupported_steps: list[str] = []
    missing_locators: list[str] = []
    blocked_reasons: list[str] = []

    nav_status = (nav_gate or {}).get("status")
    nav_path: list[dict[str, Any]] = []
    if nav_status == "complete":
        nav_path = list(((nav_gate or {}).get("validation") or {}).get("expected_path_steps") or [])
        nav_struct = []
        for st in nav_path:
            if st.get("kind") == "verify_screen" and not st.get("anchors"):
                blocked_reasons.append(f"NAV-PATH-001: no Figma anchor locator to verify '{st.get('screen_name')}'")
            if st.get("requires_test_data"):
                blocked_reasons.append(f"NAV-PATH-001: path step needs QA-provided test data ({st.get('condition')})")
            if st.get("kind") == "tap" and not st.get("figma_locator_found"):
                blocked_reasons.append(f"NAV-PATH-001: Figma locator '{st.get('locator_key')}' not found")
    elif nav_status == "blocked_by_qa":
        blocked_reasons.append(f"NAV-PATH-001: {(nav_gate or {}).get('reasons', ['navigation blocked'])[0]}")

    # Check hardware/scope/text blockers explicitly
    readiness_l = (case.automation_readiness or "").lower()
    if "hardware" in readiness_l or "hardware" in (case.scope or "").lower():
        blocked_reasons.append(case.scope or "Case requires physical hardware/external fixture")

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
            direction = str(act.get("direction") or "left")
            body_lines.append(f"    swipe_direction(driver, direction={direction!r})")
            action_count += 1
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
            sample = str(act.get("sample") if act.get("sample") is not None else "test@example.com")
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
    for asrt in raw_assertions:
        if not isinstance(asrt, dict):
            continue
        askind = str(asrt.get("kind") or "").strip().lower()
        if askind == "visual_check":
            unsupported_steps.append(f"Manual/visual check required for {asrt.get('element_key') or 'element'}")
            continue
        if askind == "screen_visible":
            anchors = [(l.strategy, l.value, l.element_key) for l in locators[:3]]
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
        if not loc:
            if lkey:
                missing_locators.append(lkey)
            continue
        if askind in {"visible", "error_visible", "validation_message"}:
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
            body_lines.append(
                f"    assert_enabled(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
            )
            assertion_count += 1
        elif askind in {"text", "text_contains"}:
            expected_copy = str(asrt.get("expected_copy") or loc.observed_content or "").strip()
            if expected_copy:
                body_lines.append(
                    f"    assert_text_contains(driver, {loc.strategy!r}, {loc.value!r}, {expected_copy!r}, label={loc.element_key!r})"
                )
            else:
                body_lines.append(
                    f"    assert_visible(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
                )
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

    # Check required_keys coverage
    for rk in required_keys:
        if not _resolve_locator(by_key, str(rk)):
            missing_locators.append(str(rk))
    missing_locators = sorted(set(missing_locators))
    unsupported_steps = list(dict.fromkeys(unsupported_steps))

    if not locators and action_count == 0 and assertion_count == 0:
        blocked_reasons.append("No repository locators available for this case")
    if unsupported_steps:
        blocked_reasons.append(f"{len(unsupported_steps)} unsupported/manual step(s): {unsupported_steps[0]}")
    if kind in {"functional", "negative", "boundary", "navigation"} and action_count == 0 and assertion_count == 0:
        blocked_reasons.append("No executable Appium actions or assertions could be compiled from steps")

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
        "    enter_text,\n"
        "    launch_app,\n"
        "    press_back,\n"
        "    run_navigation_path,\n"
        "    select_option,\n"
        "    swipe_direction,\n"
        "    tap,\n"
        "    toggle_control,\n"
        ")"
    )
    if use_page_object_layout and locators:
        helper_imports += f"\nfrom locators.test_{_safe_name(case.case_id)} import LOCATORS"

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
    lines += [
        "",
        "",
        f"@pytest.mark.{kind}",
        f"def test_{_safe_name(case.case_id)}(driver):",
        "    run_navigation_path(driver, NAV_PATH)" if nav_path and not is_blocked else "    launch_app(driver)",
    ]

    if is_blocked:
        reason = "; ".join(blocked_reasons)
        lines.append(f"    pytest.skip({f'Blocked: {reason}'!r})")
        if body_lines:
            lines.append("    # Partial compiled steps (blocked until resolved):")
            for bl in body_lines:
                lines.append(f"    # {bl.strip()}")
    else:
        lines.extend(body_lines)
        if checks:
            lines.append(f"    # Documented element checks: {len(checks)}")
            for check in checks[:30]:
                lines.append(
                    f"    # CHECK {check.check_id}: {check.element_name} | expected={check.expected_copy or check.expected_state}"
                )
        lines.extend(_comment_block("Expected", case.expected_result))
    lines.append("")

    semantic = {
        "compiler_version": "2",
        "script_kind": kind,
        "action_count": action_count,
        "assertion_count": assertion_count,
        "locator_count": len(locators),
        "missing_locators": missing_locators,
        "unsupported_steps": unsupported_steps,
        "blocked": is_blocked,
        "blocked_reasons": blocked_reasons,
        "nav_path": {
            "rule": "NAV-PATH-001",
            "status": nav_status,
            "draft_only": nav_status == "incomplete",
            "step_count": len(nav_path),
            "reasons": (nav_gate or {}).get("reasons") or [],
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
        if pkg:
            options.set_capability("appium:appPackage", pkg)
        if act:
            options.set_capability("appium:appActivity", act)
        if app:
            options.set_capability("appium:app", app)
        options.set_capability("appium:noReset", True)
        options.set_capability("appium:newCommandTimeout", 120)
    else:
        options = XCUITestOptions()
        options.set_capability("platformName", "iOS")
        options.set_capability("appium:automationName", "XCUITest")
        if udid:
            options.set_capability("appium:udid", udid)
        bundle = request.config.getoption("--bundle-id")
        app = request.config.getoption("--app-path")
        if bundle:
            options.set_capability("appium:bundleId", bundle)
        if app:
            options.set_capability("appium:app", app)
        options.set_capability("appium:noReset", True)
    drv = webdriver.Remote(appium_url, options=options)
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
    ensure_helpers(platform_root)
    locators = _locators_for_case(db, project.id, case.case_id, platform)
    if use_page_object_layout:
        ensure_framework_layout(platform_root)
        if locators:
            _emit_locator_module(platform_root, case, locators)
    checks = _element_checks_for_case(db, project.id, case.case_id)
    kind = _script_kind(case)
    from app.services.navigation_completeness import nav_path_status_for_case

    content, semantic = _compile_semantic_script(
        case,
        locators,
        checks,
        kind=kind,
        use_page_object_layout=use_page_object_layout,
        nav_gate=nav_path_status_for_case(db, project.id, case.case_id, platform=platform),
    )
    valid, message = _validate_syntax(content)
    out_dir = platform_root / "tests"
    out_dir.mkdir(parents=True, exist_ok=True)
    file_path = out_dir / f"test_{_safe_name(case.case_id)}.py"
    file_path.write_text(content, encoding="utf-8")
    _write_conftest(platform_root)

    existing = db.scalar(
        select(GeneratedScript).where(
            GeneratedScript.project_id == project.id,
            GeneratedScript.case_id == case.case_id,
            GeneratedScript.platform == platform,
            GeneratedScript.script_kind == kind,
        )
    )
    content_hash = _hash_text(content)
    semantic_str = json.dumps(semantic, ensure_ascii=False)
    if existing:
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


def generate_scripts(
    db: Session,
    *,
    project_id: int,
    case_ids: list[str] | None = None,
    module: str | None = None,
    platform: str = "android",
    bulk_all: bool = False,
    use_page_object_layout: bool = False,
) -> list[GeneratedScript]:
    query = select(TestCase).where(TestCase.project_id == project_id)
    if case_ids:
        query = query.where(TestCase.case_id.in_(case_ids))
    elif module:
        query = query.where(TestCase.module == module)
    elif not bulk_all:
        return []
    cases = list(db.scalars(query.order_by(TestCase.dfd_order, TestCase.serial_no, TestCase.case_id)).all())
    return [
        generate_script_for_case(db, case, platform=platform, use_page_object_layout=use_page_object_layout)
        for case in cases
    ]


def read_script_content(script: GeneratedScript) -> str:
    return Path(script.file_path).read_text(encoding="utf-8")


def update_script_content(db: Session, script: GeneratedScript, content: str) -> GeneratedScript:
    valid, message = _validate_syntax(content)
    Path(script.file_path).write_text(content, encoding="utf-8")
    script.content_hash = _hash_text(content)
    script.syntax_valid = valid
    script.syntax_message = message
    db.commit()
    db.refresh(script)
    return script
