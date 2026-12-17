"""Automatic Static, Semantic, Traceability & Offline Mock-Driver Script Validator (Zero AI).

Validates generated Appium Python / Pytest scripts without touching physical devices:
1. Static validation: Python AST + compile(), required imports, forbidden placeholders.
2. Semantic & traceability validation: TestCase linkage, NAV-PATH-001 launch path, transient timing,
   duplicate/missing assertions, false-pass patterns (`assert True`, empty expected text, swallowed errors).
3. Offline mock-driver positive AND negative simulation: executes generated test functions against a
   deterministic in-memory mock driver (with fast patched sleep) to verify:
   - Positive path succeeds cleanly without NameError/TypeError/signature defects.
   - Negative injected failure (missing/disabled/wrong-text control) actually raises an assertion/failure
     (catches false-pass scripts!).
   - Explicitly skipped (`Pending Developer ID Implementation` / `Blocked`) tests skip without requesting
     or invoking the driver.

Never claims offline simulation as proof of physical device execution.
"""
from __future__ import annotations

import ast
import importlib.util
import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from selenium.common.exceptions import NoSuchElementException, TimeoutException, WebDriverException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import GeneratedScript, TestCase
from app.services import script_helpers_v2
from app.services.script_readiness import ScriptReadinessStatus


_CACHED_HELPERS_MOD: types.ModuleType | None = None


def _load_helpers_module() -> types.ModuleType:
    """Compile EXTENDED_HELPERS_MODULE into an in-memory `support.helpers` module for offline simulation."""
    global _CACHED_HELPERS_MOD
    if _CACHED_HELPERS_MOD is not None:
        return _CACHED_HELPERS_MOD
    mod = types.ModuleType("support.helpers")
    mod.__file__ = "<support.helpers>"
    exec(compile(script_helpers_v2.EXTENDED_HELPERS_MODULE, "<support.helpers>", "exec"), mod.__dict__)
    _CACHED_HELPERS_MOD = mod
    return mod


def _defect(
    code: str,
    message: str,
    *,
    severity: str = "error",
    line: int | None = None,
    recommendation: str = "",
) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "line": line,
        "message": message,
        "recommendation": recommendation or "Regenerate script via Fix & Revalidate.",
    }


class _MockWebElement:
    def __init__(
        self,
        locator_value: str,
        *,
        displayed: bool = True,
        enabled: bool = True,
        editable: bool = True,
        text: str | None = None,
    ) -> None:
        self.locator_value = locator_value
        self._displayed = displayed
        self._enabled = enabled
        self._editable = editable
        self._text = text if text is not None else locator_value
        self.clicked = 0
        self.sent_keys: list[str] = []

    def is_displayed(self) -> bool:
        return self._displayed

    def is_enabled(self) -> bool:
        return self._enabled

    def click(self) -> None:
        if not self._enabled:
            raise AssertionError(f"Element disabled: {self.locator_value}")
        self.clicked += 1

    def clear(self) -> None:
        self._text = ""

    def send_keys(self, value: str) -> None:
        self.sent_keys.append(str(value))
        self._text = str(value)

    @property
    def text(self) -> str:
        return self._text

    def get_attribute(self, name: str) -> str:
        low = (name or "").lower()
        if low == "input-type":
            return "1" if self._editable else "0"
        if low in {"contentdescription", "content-desc", "name", "label"}:
            return self._text
        if low in {"checked", "value"}:
            return "false"
        return ""


class _OfflineMockDriver:
    """Deterministic in-memory Appium driver stub for positive and negative offline simulation."""

    def __init__(
        self,
        *,
        platform: str = "android",
        expected_texts: dict[str, str] | None = None,
        fail_locator: str | None = None,
        fail_mode: str = "missing",
        transient_sources: set[str] | None = None,
    ) -> None:
        self.capabilities = {
            "platformName": "iOS" if platform == "ios" else "Android",
            "appPackage": "com.example.mockapp",
            "appActivity": "com.example.mockapp.MainActivity",
            "bundleId": "com.example.mockapp",
        }
        self._expected_texts = dict(expected_texts or {})
        self._fail_locator = fail_locator
        self._fail_mode = fail_mode
        self._transient_sources = set(transient_sources or set())
        self._probe_counts: dict[str, int] = {}
        self.calls: list[tuple[str, Any]] = []

    def update_settings(self, settings_map: dict[str, Any]) -> None:
        self.calls.append(("update_settings", settings_map))

    def terminate_app(self, pkg: str) -> None:
        self.calls.append(("terminate_app", pkg))

    def activate_app(self, pkg: str) -> None:
        self.calls.append(("activate_app", pkg))

    def start_activity(self, pkg: str, act: str) -> None:
        self.calls.append(("start_activity", (pkg, act)))

    def execute_script(self, script: str, args: Any = None) -> None:
        self.calls.append(("execute_script", script))

    def get_window_size(self) -> dict[str, int]:
        return {"width": 1080, "height": 2400}

    def hide_keyboard(self) -> None:
        self.calls.append(("hide_keyboard", None))

    def back(self) -> None:
        self.calls.append(("back", None))

    def get_screenshot_as_png(self) -> bytes:
        return b"\x89PNG\r\n\x1a\n"

    def _make_element(self, value: str) -> _MockWebElement:
        if self._fail_locator and value == self._fail_locator:
            if self._fail_mode == "missing":
                raise NoSuchElementException(f"Injected missing locator: {value}")
            if self._fail_mode == "disabled":
                return _MockWebElement(value, displayed=True, enabled=False, editable=False, text="")
            if self._fail_mode == "wrong_text":
                return _MockWebElement(value, displayed=True, enabled=True, editable=True, text="UNEXPECTED_MUTATED_TEXT")
        # Simulate transient source disappearing after first poll in wait_for_auto_transition
        if value in self._transient_sources:
            cnt = self._probe_counts.get(value, 0) + 1
            self._probe_counts[value] = cnt
            if cnt > 1:
                raise NoSuchElementException(f"Transient screen disappeared: {value}")
        txt = self._expected_texts.get(value, value)
        return _MockWebElement(value, displayed=True, enabled=True, editable=True, text=txt)

    def find_element(self, by_strategy: str, value: str) -> _MockWebElement:
        self.calls.append(("find_element", (by_strategy, value)))
        return self._make_element(value)

    def find_elements(self, by_strategy: str, value: str) -> list[_MockWebElement]:
        self.calls.append(("find_elements", (by_strategy, value)))
        try:
            return [self._make_element(value)]
        except NoSuchElementException:
            return []


def _extract_expected_texts_and_targets(tree: ast.AST) -> tuple[dict[str, str], list[str], set[str]]:
    """Inspect AST calls to seed mock element text expectations and locate a target for negative mutation."""
    expected_texts: dict[str, str] = {}
    targets: list[str] = []
    transient_sources: set[str] = set()

    def _str_val(node: ast.AST | None) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        return None

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn_name = ""
        if isinstance(node.func, ast.Name):
            fn_name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            fn_name = node.func.attr

        if fn_name in {"assert_text_contains", "assert_text_equals"} and len(node.args) >= 4:
            val = _str_val(node.args[2])
            exp = _str_val(node.args[3])
            if val:
                targets.append(val)
                if exp:
                    expected_texts[val] = exp
        elif fn_name in {"assert_visible", "assert_enabled", "assert_android_editable", "tap", "enter_text", "toggle_control"} and len(node.args) >= 3:
            val = _str_val(node.args[2])
            if val:
                targets.append(val)
        elif fn_name == "check" and len(node.args) >= 4:
            # SoftAssertionCollector.check(key, fn, driver, strategy, value, [expected])
            inner_fn = node.args[1].id if isinstance(node.args[1], ast.Name) else ""
            if len(node.args) >= 5:
                val = _str_val(node.args[4])
                if val:
                    targets.append(val)
                    if inner_fn in {"assert_text_contains", "assert_text_equals"} and len(node.args) >= 6:
                        exp = _str_val(node.args[5])
                        if exp:
                            expected_texts[val] = exp
        elif fn_name == "assert_screen_loaded" and len(node.args) >= 2:
            if isinstance(node.args[1], ast.List):
                for elt in node.args[1].elts:
                    if isinstance(elt, (ast.Tuple, ast.List)) and len(elt.elts) >= 2:
                        val = _str_val(elt.elts[1])
                        if val:
                            targets.append(val)
        elif fn_name == "wait_for_auto_transition":
            for kw in node.keywords:
                if kw.arg == "source_anchors" and isinstance(kw.value, ast.List):
                    for elt in kw.value.elts:
                        if isinstance(elt, (ast.Tuple, ast.List)) and len(elt.elts) >= 2:
                            val = _str_val(elt.elts[1])
                            if val:
                                transient_sources.add(val)

    # Also capture any transient source_anchors embedded in NAV_PATH literal dicts
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for k_node, v_node in zip(node.keys, node.values):
                if _str_val(k_node) == "source_anchors" and isinstance(v_node, ast.List):
                    for elt in v_node.elts:
                        if isinstance(elt, (ast.Tuple, ast.List)) and len(elt.elts) >= 2:
                            val = _str_val(elt.elts[1])
                            if val:
                                transient_sources.add(val)

    return expected_texts, list(dict.fromkeys(targets)), transient_sources


def analyze_script_semantics(
    content: str,
    *,
    case: TestCase | None = None,
    readiness_status: str | None = None,
) -> dict[str, Any]:
    """Run deterministic static + semantic AST audit on a generated script."""
    defects: list[dict[str, Any]] = []
    static_valid = True
    try:
        tree = ast.parse(content)
        compile(tree, "<script>", "exec")
    except SyntaxError as exc:
        static_valid = False
        defects.append(
            _defect(
                "SYNTAX_ERROR",
                f"Python syntax error: {exc.msg}",
                line=exc.lineno,
                recommendation="Regenerate or fix invalid Python syntax.",
            )
        )
        return {
            "static_valid": False,
            "logic_valid": False,
            "defects": defects,
            "is_skipped_script": False,
            "ast_tree": None,
            "test_func_names": [],
            "assertion_call_count": 0,
            "action_call_count": 0,
        }

    test_funcs = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
    if not test_funcs:
        defects.append(
            _defect(
                "MISSING_TEST_FUNCTION",
                "No pytest `test_*` function found in script.",
                line=1,
                recommendation="Regenerate script so pytest can collect a valid test function.",
            )
        )

    # Detect module-level or test-level pytest.mark.skip / pytest.skip
    is_skipped = False
    skip_reason = ""
    for fn in test_funcs:
        for dec in fn.decorator_list:
            dec_src = ast.unparse(dec)
            if "pytest.mark.skip" in dec_src:
                is_skipped = True
                skip_reason = dec_src
        for node in ast.walk(fn):
            if isinstance(node, ast.Call):
                call_src = ast.unparse(node.func)
                if call_src in {"pytest.skip", "skip"}:
                    is_skipped = True
                    if node.args and isinstance(node.args[0], ast.Constant):
                        skip_reason = str(node.args[0].value)

    if is_skipped and not skip_reason.strip():
        defects.append(
            _defect(
                "SILENT_SKIP",
                "Test is skipped without an explicit Pending Developer ID or Blocker reason.",
                line=test_funcs[0].lineno if test_funcs else 1,
                recommendation="Include an explicit blocker or Pending Developer ID reason on pytest.skip.",
            )
        )

    # Check for forbidden placeholders / false-pass patterns / swallowed exceptions
    assertion_calls = 0
    action_calls = 0
    seen_call_sigs: dict[str, int] = {}
    has_nav_init = False
    uses_20s_on_transient = False
    has_raw_sleep_gt10 = False

    is_transient_case = bool(
        case and ("splash" in (case.title or "").lower() or "splash" in (case.module or "").lower())
    )

    for fn in test_funcs:
        # Empty / pass-only body check
        real_stmts = [
            s for s in fn.body
            if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str))
        ]
        if len(real_stmts) == 1 and isinstance(real_stmts[0], ast.Pass):
            defects.append(
                _defect(
                    "EMPTY_TEST_BODY",
                    f"Test `{fn.name}` contains only `pass` (placeholder).",
                    line=fn.lineno,
                )
            )

        collector_vars = {
            target.id
            for node in ast.walk(fn)
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "SoftAssertionCollector"
            for target in node.targets
            if isinstance(target, ast.Name)
        }

        for node in ast.walk(fn):
            if isinstance(node, ast.Assert):
                if isinstance(node.test, ast.Constant) and node.test.value is True:
                    defects.append(
                        _defect(
                            "FALSE_PASS_ASSERT_TRUE",
                            "Found `assert True` false-pass placeholder.",
                            line=node.lineno,
                            recommendation="Replace with an actual UI/functional/navigation assertion.",
                        )
                    )
                else:
                    assertion_calls += 1
            elif isinstance(node, ast.ExceptHandler):
                if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                    defects.append(
                        _defect(
                            "SWALLOWED_EXCEPTION",
                            "Bare `except: pass` swallows runtime/reset/assertion failures.",
                            line=node.lineno,
                            recommendation="Propagate exceptions or record failure explicitly.",
                        )
                    )
            elif isinstance(node, ast.Call):
                fn_name = (
                    node.func.id
                    if isinstance(node.func, ast.Name)
                    else (node.func.attr if isinstance(node.func, ast.Attribute) else "")
                )
                if fn_name in {"run_navigation_path", "clean_state_init", "launch_app", "cold_launch_android"}:
                    has_nav_init = True
                if fn_name in {
                    "assert_visible",
                    "assert_not_visible",
                    "assert_enabled",
                    "assert_android_editable",
                    "assert_text_contains",
                    "assert_text_equals",
                    "assert_screen_loaded",
                    "assert_hyperlink_destination_opened",
                    "assert_no_unintended_navigation",
                    # Keep the semantic assertion inventory aligned with all
                    # supported helpers. These objective checks were present in
                    # generated scripts but were incorrectly reported as zero.
                    "assert_keyboard_shown",
                    "assert_focused",
                    "assert_password_masked",
                    "assert_disabled",
                    "assert_input_placeholder",
                    "assert_transient_captured",
                }:
                    assertion_calls += 1
                    sig = ast.unparse(node)
                    if sig in seen_call_sigs:
                        defects.append(
                            _defect(
                                "DUPLICATE_ASSERTION",
                                f"Duplicate assertion `{sig[:90]}` (first at line {seen_call_sigs[sig]}).",
                                severity="warning",
                                line=node.lineno,
                                recommendation="Deduplicate repeated locator assertions.",
                            )
                        )
                    else:
                        seen_call_sigs[sig] = node.lineno
                    # False-pass empty expected text
                    if fn_name in {"assert_text_contains", "assert_text_equals"} and len(node.args) >= 4:
                        exp_arg = node.args[3]
                        if isinstance(exp_arg, ast.Constant) and not str(exp_arg.value or "").strip():
                            defects.append(
                                _defect(
                                    "EMPTY_EXPECTED_TEXT",
                                    f"`{fn_name}` passes empty expected string (false-pass risk).",
                                    line=node.lineno,
                                )
                            )
                    if is_transient_case and fn_name in {"assert_visible", "assert_screen_loaded"}:
                        for kw in node.keywords:
                            if kw.arg == "timeout" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, (int, float)) and kw.value.value >= 20:
                                uses_20s_on_transient = True
                elif (
                    fn_name == "check"
                    and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in collector_vars
                ):
                    # Finalizing an empty collector is not an assertion.
                    assertion_calls += 1
                elif fn_name in {
                    "tap",
                    "enter_text",
                    "toggle_control",
                    "select_option",
                    "swipe_direction",
                    "swipe_left",
                    "swipe_right",
                    "press_back",
                    "wait_for_auto_transition",
                    "fill_input_fields",
                    "run_navigation_path",
                }:
                    action_calls += 1
                elif fn_name == "sleep" and node.args and isinstance(node.args[0], ast.Constant):
                    if isinstance(node.args[0].value, (int, float)) and node.args[0].value > 10:
                        has_raw_sleep_gt10 = True
                        defects.append(
                            _defect(
                                "EXCESSIVE_SLEEP",
                                f"Raw sleep({node.args[0].value}) exceeds bounded wait policy.",
                                line=node.lineno,
                                recommendation="Use bounded wait_for_auto_transition or explicit waits.",
                            )
                        )

    if not is_skipped:
        if not has_nav_init:
            defects.append(
                _defect(
                    "MISSING_NAV_INIT",
                    "Executable script lacks clean-state/launch navigation initialization (`run_navigation_path` or `clean_state_init`).",
                    line=test_funcs[0].lineno if test_funcs else 1,
                    recommendation="Regenerate script with NAV-PATH-001 launch path.",
                )
            )
        if assertion_calls == 0:
            defects.append(
                _defect(
                    "MISSING_ASSERTIONS",
                    "Executable script performs zero assertions.",
                    line=test_funcs[0].lineno if test_funcs else 1,
                    recommendation="Add explicit screen/element/outcome assertions.",
                )
            )
        if uses_20s_on_transient:
            defects.append(
                _defect(
                    "TRANSIENT_TIMEOUT_TOO_LARGE",
                    "Transient/Splash screen uses >=20s timeout instead of bounded observation window.",
                    line=test_funcs[0].lineno if test_funcs else 1,
                    recommendation="Use bounded observation_window_s (<= 8s) for transient screens.",
                )
            )
        if "TODO" in content or "FIXME" in content:
            defects.append(
                _defect(
                    "PLACEHOLDER_MARKER",
                    "Script contains TODO/FIXME placeholder markers.",
                    severity="error",
                )
            )
        if case is not None and case.case_id and case.case_id not in content:
            defects.append(
                _defect(
                    "MISSING_CASE_TRACEABILITY",
                    f"Script does not reference Case ID `{case.case_id}` for traceability.",
                    severity="warning",
                    line=1,
                )
            )

    has_errors = any(d["severity"] == "error" for d in defects)
    return {
        "static_valid": static_valid,
        "logic_valid": static_valid and not has_errors,
        "defects": defects,
        "is_skipped_script": is_skipped,
        "skip_reason": skip_reason,
        "ast_tree": tree,
        "test_func_names": [f.name for f in test_funcs],
        "assertion_call_count": assertion_calls,
        "action_call_count": action_calls,
    }


def simulate_script_offline(
    content: str,
    *,
    platform: str = "android",
    semantic_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute generated script against an offline mock driver (positive + negative mutation checks)."""
    info = semantic_info or analyze_script_semantics(content)
    if not info.get("static_valid") or info.get("ast_tree") is None:
        return {
            "executed": False,
            "passed": False,
            "positive_passed": False,
            "negative_caught": False,
            "skipped_without_driver": False,
            "defects": [_defect("SIM_SKIPPED_SYNTAX", "Cannot simulate script with syntax errors.")],
        }

    expected_texts, targets, transient_sources = _extract_expected_texts_and_targets(info["ast_tree"])
    defects: list[dict[str, Any]] = []

    # Provide an isolated `support.helpers` module compiled from EXTENDED_HELPERS_MODULE
    support_pkg = types.ModuleType("support")
    support_pkg.__path__ = []  # type: ignore[attr-defined]
    helpers_mod = _load_helpers_module()

    mod_name = f"_map_sim_script_{abs(hash(content)) % 10_000_000}"
    ns: dict[str, Any] = {"__name__": mod_name, "__file__": "<offline-sim>"}

    old_support = sys.modules.get("support")
    old_helpers = sys.modules.get("support.helpers")
    sys.modules["support"] = support_pkg
    sys.modules["support.helpers"] = helpers_mod

    try:
        try:
            exec(compile(info["ast_tree"], "<offline-sim>", "exec"), ns)
        except Exception as exc:
            defects.append(_defect("SIM_IMPORT_ERROR", f"Script failed to load during offline simulation: {exc}"))
            return {
                "executed": True,
                "passed": False,
                "positive_passed": False,
                "negative_caught": False,
                "skipped_without_driver": False,
                "defects": defects,
            }

        test_fns = [ns[name] for name in info.get("test_func_names") or [] if callable(ns.get(name))]
        if not test_fns:
            defects.append(_defect("SIM_NO_TEST_FN", "No callable test_* function loaded for simulation."))
            return {
                "executed": True,
                "passed": False,
                "positive_passed": False,
                "negative_caught": False,
                "skipped_without_driver": False,
                "defects": defects,
            }
        test_fn = test_fns[0]
        # Check pytest.mark.skip decorator on function
        marks = getattr(test_fn, "pytestmark", []) or []
        if not isinstance(marks, list):
            marks = [marks]
        has_skip_mark = any(getattr(m, "name", "") == "skip" for m in marks)
        if has_skip_mark or info.get("is_skipped_script"):
            # Verify calling without driver (or with sentinel driver) skips cleanly without invoking driver!
            sentinel = _OfflineMockDriver(platform=platform)
            if has_skip_mark:
                return {
                    "executed": True,
                    "passed": True,
                    "positive_passed": True,
                    "negative_caught": True,
                    "skipped_without_driver": True,
                    "defects": [],
                }
            try:
                import inspect
                sig = inspect.signature(test_fn)
                if len(sig.parameters) == 0:
                    test_fn()
                else:
                    test_fn(sentinel)
                defects.append(
                    _defect("SIM_SKIP_NOT_RAISED", "Blocked/skipped script executed without raising pytest.skip.")
                )
                return {
                    "executed": True,
                    "passed": False,
                    "positive_passed": False,
                    "negative_caught": False,
                    "skipped_without_driver": False,
                    "defects": defects,
                }
            except pytest.skip.Exception:
                if sentinel.calls:
                    defects.append(
                        _defect("SIM_SKIP_TOUCHED_DRIVER", "Blocked/skipped script invoked Appium driver before skipping.")
                    )
                    return {
                        "executed": True,
                        "passed": False,
                        "positive_passed": False,
                        "negative_caught": False,
                        "skipped_without_driver": False,
                        "defects": defects,
                    }
                return {
                    "executed": True,
                    "passed": True,
                    "positive_passed": True,
                    "negative_caught": True,
                    "skipped_without_driver": True,
                    "defects": [],
                }
            except Exception as exc:  # noqa: BLE001
                defects.append(
                    _defect("SIM_SKIP_ERROR", f"Offline simulation raised {type(exc).__name__}: {exc}")
                )
                return {
                    "executed": True,
                    "passed": False,
                    "positive_passed": False,
                    "negative_caught": False,
                    "skipped_without_driver": False,
                    "defects": defects,
                }

        # Fast-forward time.sleep & shorten WebDriverWait timeout during offline mock execution
        class _FastWait:
            def __init__(self, drv: Any, timeout: float, poll_frequency: float = 0.01) -> None:
                self._drv = drv

            def until(self, method: Any, message: str = "") -> Any:
                try:
                    val = method(self._drv)
                    if val:
                        return val
                except NoSuchElementException:
                    pass
                raise TimeoutException(message or "Offline mock element wait timed out")

        with (
            patch.object(helpers_mod.time, "sleep", lambda _s: None),
            patch.object(helpers_mod, "WebDriverWait", _FastWait),
        ):
            # 1) Positive mock-driver simulation
            pos_driver = _OfflineMockDriver(
                platform=platform,
                expected_texts=expected_texts,
                transient_sources=transient_sources,
            )
            positive_passed = False
            try:
                test_fn(pos_driver)
                positive_passed = True
            except Exception as exc:
                defects.append(
                    _defect(
                        "SIM_POSITIVE_FAILED",
                        f"Offline positive simulation failed: {type(exc).__name__}: {exc}",
                        recommendation="Inspect helper calls, locator strategies, or assertions and regenerate.",
                    )
                )

            # 2) Negative mutation simulation: inject missing/disabled control on target locator & verify failure!
            negative_caught = True
            if positive_passed and targets:
                mut_target = targets[-1]
                neg_driver = _OfflineMockDriver(
                    platform=platform,
                    expected_texts=expected_texts,
                    fail_locator=mut_target,
                    fail_mode="missing",
                    transient_sources=transient_sources,
                )
                try:
                    test_fn(neg_driver)
                    negative_caught = False
                    defects.append(
                        _defect(
                            "SIM_FALSE_PASS",
                            f"Offline negative simulation falsely passed when locator `{mut_target}` was injected as missing.",
                            recommendation="Ensure mandatory assertions fail when target controls are absent.",
                        )
                    )
                except (AssertionError, TimeoutException, WebDriverException):
                    negative_caught = True
                except Exception:
                    negative_caught = True

        return {
            "executed": True,
            "passed": positive_passed and negative_caught and not defects,
            "positive_passed": positive_passed,
            "negative_caught": negative_caught,
            "skipped_without_driver": False,
            "defects": defects,
        }
    finally:
        if old_support is not None:
            sys.modules["support"] = old_support
        else:
            sys.modules.pop("support", None)
        if old_helpers is not None:
            sys.modules["support.helpers"] = old_helpers
        else:
            sys.modules.pop("support.helpers", None)


def validate_script_full(
    db: Session,
    row: GeneratedScript,
    *,
    readiness_status: str,
    static_issues: list[str],
    simulate: bool = True,
) -> dict[str, Any]:
    """Run static + semantic + offline mock-driver validation for one GeneratedScript row."""
    from app.services.script_generator import _hash_text, _script_metadata

    case = db.scalar(
        select(TestCase).where(TestCase.project_id == row.project_id, TestCase.case_id == row.case_id)
    )
    meta = _script_metadata(row)
    issues = list(static_issues)
    defects: list[dict[str, Any]] = []

    try:
        content = Path(row.file_path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return {
            "script_id": row.id,
            "case_id": row.case_id,
            "platform": row.platform,
            "static_valid": False,
            "syntax_valid": False,
            "syntax_message": "Script file could not be read as UTF-8",
            "logic_valid": False,
            "offline_simulation_passed": False,
            "offline_simulation": {"executed": False, "passed": False, "positive_passed": False, "negative_caught": False},
            "readiness_status": ScriptReadinessStatus.BLOCKED.value,
            "validation_status": "Validation Failed",
            "pending_developer_id": False,
            "pending_runtime_validation": False,
            "runtime_verified": False,
            "manual_edit_preserved": False,
            "issues": [*issues, "Script file could not be read as UTF-8"],
            "defects": [_defect("FILE_UNREADABLE", "Script file could not be read as UTF-8")],
            "assertion_count": 0,
            "action_count": 0,
        }

    manual_edit = bool(_hash_text(content) != row.content_hash or meta.get("manual_edit"))
    if manual_edit:
        issues.append("Manual edits detected. Review the changed logic and correct syntax in the editor.")
    for check in meta.get("manual_checks") or []:
        issues.append(f"Manual verification: {check}")

    sem = analyze_script_semantics(content, case=case, readiness_status=readiness_status)
    defects.extend(sem["defects"])
    for d in sem["defects"]:
        if d["severity"] == "error" and d["message"] not in issues:
            issues.append(d["message"])

    sim_res: dict[str, Any] = {
        "executed": False,
        "passed": None,
        "positive_passed": None,
        "negative_caught": None,
        "skipped_without_driver": False,
        "defects": [],
    }
    if simulate and sem["static_valid"]:
        sim_res = simulate_script_offline(content, platform=row.platform or "android", semantic_info=sem)
        defects.extend(sim_res.get("defects") or [])
        for d in sim_res.get("defects") or []:
            if d["message"] not in issues:
                issues.append(d["message"])

    static_ok = bool(sem["static_valid"])
    logic_ok = bool(sem["logic_valid"])
    sim_ok = bool(sim_res["passed"]) if simulate else None

    # Never promote incomplete or semantically/simulation-failing scripts to Design Ready!
    eff_readiness = readiness_status
    pending_dev = readiness_status == ScriptReadinessStatus.PENDING_DEVELOPER_ID.value
    no_ui_cov = readiness_status == ScriptReadinessStatus.NO_AUTOMATED_UI_COVERAGE.value
    runtime_verified = readiness_status == ScriptReadinessStatus.RUNTIME_VERIFIED.value
    if no_ui_cov and static_ok:
        validation_status = "No Automated UI Coverage"
    elif not static_ok or not logic_ok or (simulate and sim_ok is False):
        validation_status = "Validation Failed"
        if eff_readiness in {
            ScriptReadinessStatus.DESIGN_READY.value,
            ScriptReadinessStatus.READY_FOR_EXECUTION.value,
        }:
            eff_readiness = ScriptReadinessStatus.BLOCKED.value
    elif runtime_verified:
        validation_status = "Runtime Verified"
    elif pending_dev:
        validation_status = "Pending Developer ID Implementation"
    elif eff_readiness == ScriptReadinessStatus.BLOCKED.value:
        validation_status = "Blocked"
    else:
        validation_status = "Design Ready"

    return {
        "script_id": row.id,
        "case_id": row.case_id,
        "platform": row.platform,
        "static_valid": static_ok,
        "syntax_valid": static_ok,
        "syntax_message": "OK" if static_ok else (defects[0]["message"] if defects else "Syntax error"),
        "logic_valid": logic_ok,
        "offline_simulation_passed": sim_ok,
        "offline_simulation": {
            "executed": sim_res["executed"],
            "passed": sim_res["passed"],
            "positive_passed": sim_res["positive_passed"],
            "negative_caught": sim_res["negative_caught"],
            "skipped_without_driver": sim_res["skipped_without_driver"],
        },
        "readiness_status": eff_readiness,
        "validation_status": validation_status,
        "pending_developer_id": pending_dev,
        "pending_runtime_validation": validation_status == "Design Ready",
        "runtime_verified": runtime_verified,
        "manual_edit_preserved": manual_edit,
        "issues": issues,
        "defects": defects,
        "assertion_count": sem["assertion_call_count"],
        "action_count": sem["action_call_count"],
    }


def fix_and_revalidate_scripts(
    db: Session,
    project_id: int,
    *,
    platform: str = "android",
    script_ids: list[int] | None = None,
    force_overwrite_manual: bool = False,
) -> dict[str, Any]:
    """Deterministically fix syntax, semantic, or simulation-failing scripts and revalidate.

    Not restricted to syntax-invalid scripts; preserves manual edits unless force_overwrite_manual=True.
    """
    from app.services.portal_reports import script_validation_report
    from app.services.script_generator import generate_scripts

    before = script_validation_report(db, project_id, platform=platform, script_ids=script_ids, simulate=True)
    to_fix_cases: list[str] = []
    skipped_manual: list[str] = []
    for item in before["items"]:
        needs_fix = (
            not item.get("static_valid")
            or not item.get("logic_valid")
            or item.get("offline_simulation_passed") is False
            or item.get("validation_status") == "Validation Failed"
        )
        if not needs_fix:
            continue
        if item.get("manual_edit_preserved") and not force_overwrite_manual:
            skipped_manual.append(item["case_id"])
            continue
        to_fix_cases.append(item["case_id"])

    regenerated_ids: list[str] = []
    if to_fix_cases:
        regen = generate_scripts(
            db,
            project_id,
            case_ids=to_fix_cases,
            platform=platform,
            preserve_manual_edits=not force_overwrite_manual,
        )
        regenerated_ids = [r.case_id for r in regen]

    after = script_validation_report(db, project_id, platform=platform, script_ids=script_ids, simulate=True)
    return {
        "project_id": project_id,
        "platform": platform,
        "inspected": before["total"],
        "fixed_case_ids": regenerated_ids,
        "fixed_count": len(regenerated_ids),
        "skipped_manual_edit_case_ids": skipped_manual,
        "before_failed": before["validation_summary"]["validation_failed"],
        "after_failed": after["validation_summary"]["validation_failed"],
        "report": after,
    }
