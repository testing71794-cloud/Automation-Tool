from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.automation.helpers_template import HELPERS_MODULE
from app.models import ElementCheck, GeneratedScript, Locator, Project, TestCase
from app.services.framework_scaffold import ensure_framework_layout
from app.services.projects import project_platform_dir
from app.services.test_generator import parse_structured_test_data


def _safe_name(case_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]+", "_", case_id).lower()


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _emit_locator_module(platform_root: Path, case: TestCase, locators: list[Locator]) -> str:
    """Write locators/test_<case>.py snapshot for page-object layout imports."""
    safe = _safe_name(case.case_id)
    rel_import = f"locators.test_{safe}"
    out_dir = platform_root / "locators"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"test_{safe}.py"
    lines = [
        '"""Locator bundle emitted from verified DB rows — do not hand-edit for production truth."""',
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


def _page_object_imports(case: TestCase, locators: list[Locator], *, needs_nav: bool = False) -> str:
    safe = _safe_name(case.case_id)
    lines = [
        "from support.helpers import assert_text_contains, assert_visible, launch_app",
        f"from locators.test_{safe} import LOCATORS",
    ]
    if needs_nav:
        lines.append("from support.nav import navigate_for_case")
    return "\n".join(lines)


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
    if not path.exists():
        path.write_text(HELPERS_MODULE, encoding="utf-8")
    init_path = helpers_dir / "__init__.py"
    if not init_path.exists():
        init_path.write_text("", encoding="utf-8")
    return path


def _locators_for_case(
    db: Session,
    project_id: int,
    case_id: str,
    platform: str,
    *,
    allow_figma_extracted: bool = True,
) -> list[Locator]:
    """Prefer verified/imported case locators; optionally fall back to screen Figma extracts for Draft."""
    rows = list(
        db.scalars(
            select(Locator).where(
                Locator.project_id == project_id,
                Locator.case_id == case_id,
                Locator.platform == platform,
                Locator.verification_status.in_(("verified", "imported")),
            )
        ).all()
    )
    if not rows and allow_figma_extracted:
        tc = db.scalar(
            select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == case_id)
        )
        screen_id = tc.screen_id if tc else None
        if screen_id:
            rows = list(
                db.scalars(
                    select(Locator).where(
                        Locator.project_id == project_id,
                        Locator.platform == platform,
                        Locator.screen_id == screen_id,
                        Locator.verification_status.in_(("figma_extracted", "duplicate", "unverified")),
                        Locator.case_id.like("FIGMA-SCREEN-%"),
                    )
                ).all()
            )
        if not rows:
            # Case-scoped figma_draft rows (still not execution-ready).
            rows = list(
                db.scalars(
                    select(Locator).where(
                        Locator.project_id == project_id,
                        Locator.case_id == case_id,
                        Locator.platform == platform,
                        Locator.verification_status.in_(("figma_extracted", "unverified")),
                    )
                ).all()
            )
    # Prefer ACCESSIBILITY_ID; de-dupe strategy+value so discovery clones do not bloat scripts.
    rows.sort(key=lambda loc: (0 if (loc.strategy or "").upper() == "ACCESSIBILITY_ID" else 1, loc.id or 0))
    seen: set[tuple[str, str]] = set()
    out: list[Locator] = []
    for loc in rows:
        key = ((loc.strategy or "").upper(), loc.value)
        if key in seen:
            continue
        seen.add(key)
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
        return "e2e"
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


_BLOCKED_SCRIPT_REASONS: dict[str, str] = {
    "SENSE-UI-0245": (
        "Blocked - DE_01G_No Printers Added requires Printer-tab empty state "
        "(no paired printers) and verified locators mapped in DB. "
        "No android locators are mapped yet; do not invent. Reach DE_01G with an "
        "empty-printer fixture, then import/verify locators before re-run."
    ),
    "SENSE-UI-0273": (
        "Blocked - CR_07C_Print State - In Queue requires a connected printer and "
        "an active print-queue job. No android locators are mapped yet; needs "
        "printer HW + print fixture before mapping and execution."
    ),
}

_NAV_CASES = {"SENSE-UI-0078", "SENSE-UI-0159", "SENSE-UI-0308"}


def _generate_screen_verification(
    case: TestCase,
    locators: list[Locator],
    checks: list[ElementCheck],
    *,
    use_page_object_layout: bool = False,
) -> str:
    needs_nav = case.case_id in _NAV_CASES
    if use_page_object_layout:
        import_helpers = _page_object_imports(case, locators, needs_nav=needs_nav)
    else:
        import_helpers = "from support.helpers import assert_text_contains, assert_visible, launch_app"
        if needs_nav:
            import_helpers = (
                "from support.helpers import assert_text_contains, assert_visible, launch_app\n"
                "from support.nav import navigate_for_case"
            )
    lines = [
        '"""Auto-generated screen verification test.',
        f"Case ID: {case.case_id}",
        f"Title: {case.title or ''}",
        "Deterministic template — locators must exist in repository; none are fabricated.",
        '"""',
        "from __future__ import annotations",
        "",
        "import os",
        "import pytest",
        "",
        import_helpers,
        "",
        f"CASE_ID = {case.case_id!r}",
        f"EXPECTED = {case.expected_result!r}",
        "",
        "",
        "@pytest.mark.screen_verification",
        f"def test_{_safe_name(case.case_id)}(driver):",
        "    launch_app(driver)",
    ]
    if not locators:
        skip_msg = _BLOCKED_SCRIPT_REASONS.get(
            case.case_id,
            "No imported/verified locators for this case. Mapping required before execution.",
        )
        lines += [
            f"    pytest.skip({skip_msg!r})",
            f"    assert False, 'Blocked: missing locators for {case.case_id}'",
        ]
    else:
        if needs_nav:
            lines += [
                "    ok, msg = navigate_for_case(driver, CASE_ID)",
                "    assert ok, f'DFD navigation failed: {msg}'",
            ]
        if use_page_object_layout:
            lines.append("    for loc in LOCATORS:")
            lines.append("        label = loc['element_key']")
            lines.append("        strategy, value = loc['strategy'], loc['value']")
            lines.append("        assert_visible(driver, strategy, value, label=label)")
        else:
            for loc in locators:
                label = loc.element_key
                if loc.observed_content:
                    lines.append(
                        f"    assert_text_contains(driver, {loc.strategy!r}, {loc.value!r}, {loc.observed_content!r}, label={label!r})"
                    )
                else:
                    lines.append(
                        f"    assert_visible(driver, {loc.strategy!r}, {loc.value!r}, label={label!r})"
                    )
        if checks:
            lines.append(f"    # Documented element checks preserved: {len(checks)}")
            for check in checks[:50]:
                lines.append(
                    f"    # CHECK {check.check_id}: {check.element_name} | expected={check.expected_copy or check.expected_state}"
                )
    lines.append("")
    return "\n".join(lines)


def _comment_block(prefix: str, text: str | None) -> list[str]:
    """Emit safe single-line Python comments for multiline oracle text."""
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return [f"    # {prefix}: n/a"]
    out: list[str] = []
    for i, line in enumerate(raw.split("\n")):
        label = prefix if i == 0 else "..."
        out.append(f"    # {label}: {line}")
    return out


def _generate_e2e_onboarding(case: TestCase, db: Session, platform: str) -> str:
    """Journey from structured nav + screen Figma locators (no invented SENSE page IDs)."""
    structured = parse_structured_test_data(case) or {}
    nav_struct = structured.get("navigation_steps_structured") or []
    required_keys = list(structured.get("required_locator_keys") or [])
    locators = _locators_for_case(db, case.project_id, case.case_id, platform, allow_figma_extracted=True)
    by_key = {(l.element_key or ""): l for l in locators}
    # Prefer onboarding tid anchors when present on the case screen / repo.
    title_loc = (
        by_key.get("tid:onboarding_title_txt")
        or next((l for l in locators if "title" in (l.element_key or "").lower()), None)
    )
    next_loc = by_key.get("tid:onboarding_next_btn") or by_key.get("tid:onboarding_skip_btn")
    root_loc = by_key.get("tid:onboarding_root") or (locators[0] if locators else None)

    lines = [
        '"""Auto-generated end-to-end test.',
        f"Case ID: {case.case_id}",
        f"Title: {case.title or ''}",
        f"Steps: {case.steps or ''}",
        "Uses repository locators only — Draft until runtime verified.",
        '"""',
        "from __future__ import annotations",
        "",
        "import pytest",
        "",
        "from support.helpers import assert_visible, cold_launch_android, launch_app, swipe_left, tap",
        "",
        f"CASE_ID = {case.case_id!r}",
        "",
        "",
        "@pytest.mark.e2e",
        f"def test_{_safe_name(case.case_id)}(driver):",
        "    package = driver.capabilities.get('appPackage')",
        "    if package:",
        "        cold_launch_android(driver, package)",
        "    else:",
        "        launch_app(driver)",
    ]
    if not locators:
        lines += [
            "    pytest.skip('Blocked: no verified/imported/figma_extracted locators for journey')",
            f"    assert False, 'Blocked: missing locators for {case.case_id}'",
        ]
        lines.append("")
        return "\n".join(lines)

    if root_loc:
        lines.append(
            f"    assert_visible(driver, {root_loc.strategy!r}, {root_loc.value!r}, label={root_loc.element_key!r})"
        )
    if title_loc and title_loc is not root_loc:
        lines.append(
            f"    assert_visible(driver, {title_loc.strategy!r}, {title_loc.value!r}, label={title_loc.element_key!r})"
        )
    for step in nav_struct[:12]:
        if isinstance(step, dict) and step.get("text"):
            lines.append(f"    # Nav evidence: {step.get('text')}")
    if next_loc:
        lines.append(
            f"    tap(driver, {next_loc.strategy!r}, {next_loc.value!r}, label={next_loc.element_key!r})"
        )
    else:
        lines.append("    swipe_left(driver)")
    # Assert remaining required keys when present in repo (never invent).
    for key in required_keys[:20]:
        loc = by_key.get(key)
        if not loc:
            lines.append(f"    # Missing locator key (blocked for Ready): {key}")
            continue
        if loc in {root_loc, title_loc, next_loc}:
            continue
        lines.append(
            f"    assert_visible(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
        )
    lines.extend(_comment_block("Expected", case.expected_result or "documented journey assertions"))
    lines.append("")
    return "\n".join(lines)


def _generate_functional(case: TestCase, locators: list[Locator]) -> str:
    expected_one_line = " | ".join(
        ln.strip() for ln in (case.expected_result or "").replace("\r", "\n").split("\n") if ln.strip()
    )
    lines = [
        '"""Auto-generated functional/negative test.',
        f"Case ID: {case.case_id}",
        f"Title: {case.title or ''}",
        f"Type: {case.test_type or ''}",
        f"Expected: {expected_one_line}",
        '"""',
        "from __future__ import annotations",
        "",
        "import pytest",
        "",
        "from support.helpers import assert_visible, launch_app, tap",
        "",
        f"CASE_ID = {case.case_id!r}",
        "",
        "",
        f"@pytest.mark.{_script_kind(case)}",
        f"def test_{_safe_name(case.case_id)}(driver):",
        "    launch_app(driver)",
        f"    # Preconditions: {(case.preconditions or 'n/a').replace(chr(10), ' ').replace(chr(13), ' ')}",
    ]
    if not locators:
        lines += [
            "    pytest.skip('Locators not mapped for this case')",
        ]
    else:
        for step_no, loc in enumerate(locators, start=1):
            lines.append(f"    # Step {step_no}: verify/interact {loc.element_key}")
            lines.append(
                f"    assert_visible(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
            )
        lines.extend(_comment_block("Manual oracle preserved", case.expected_result))
    lines.append("")
    return "\n".join(lines)


def generate_script_for_case(
    db: Session,
    case: TestCase,
    platform: str = "android",
    *,
    use_page_object_layout: bool = False,
) -> GeneratedScript:
    project = db.get(Project, case.project_id)
    assert project is not None
    _structured = parse_structured_test_data(case)  # reserved for structured actions/nav emission
    platform_root = project_platform_dir(project, platform)
    ensure_helpers(platform_root)
    if use_page_object_layout:
        ensure_framework_layout(platform_root)
        if locators := _locators_for_case(db, project.id, case.case_id, platform):
            _emit_locator_module(platform_root, case, locators)
    locators = _locators_for_case(db, project.id, case.case_id, platform)
    checks = _element_checks_for_case(db, project.id, case.case_id)
    kind = _script_kind(case)

    title_l = (case.title or "").lower()
    module_l = (case.module or "").lower()
    use_journey = (
        kind == "e2e"
        or "navigat" in (case.test_type or "").lower()
        or "onboarding" in title_l
        or "onboarding" in module_l
        or any(
            (l.element_key or "").startswith("tid:onboarding_")
            for l in locators
        )
    )

    if kind == "screen_verification":
        content = _generate_screen_verification(
            case, locators, checks, use_page_object_layout=use_page_object_layout
        )
    elif use_journey:
        # Journey from structured nav + repository locators (Moments tids or legacy SENSE).
        content = _generate_e2e_onboarding(case, db, platform)
        kind = "e2e"
    else:
        content = _generate_functional(case, locators)

    # Legacy SENSE onboarding screen cases keep rich screen verification when not journey-tagged.
    if case.case_id in {"SENSE-UI-0003", "SENSE-UI-0004", "SENSE-UI-0005", "SENSE-UI-0006"} and not use_journey:
        content = _generate_screen_verification(
            case, locators, checks, use_page_object_layout=use_page_object_layout
        )
        kind = "screen_verification"

    valid, message = _validate_syntax(content)
    out_dir = platform_root / "tests"
    out_dir.mkdir(parents=True, exist_ok=True)
    file_path = out_dir / f"test_{_safe_name(case.case_id)}.py"
    file_path.write_text(content, encoding="utf-8")

    # Ensure package imports work when running pytest from scripts/projects/<slug>/<platform>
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

    existing = db.scalar(
        select(GeneratedScript).where(
            GeneratedScript.project_id == project.id,
            GeneratedScript.case_id == case.case_id,
            GeneratedScript.platform == platform,
            GeneratedScript.script_kind == kind,
        )
    )
    content_hash = _hash_text(content)
    if existing:
        existing.file_path = str(file_path)
        existing.content_hash = content_hash
        existing.syntax_valid = valid
        existing.syntax_message = message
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
