from __future__ import annotations

import json
import sys
from pathlib import Path

from app.services.execution_recovery import CAT_SCRIPT_BUNDLE_DEFECT, classify_execution_failure
from app.services.script_execution_adapter import _parse_junit_case
from app.services.script_generator import (
    _write_conftest,
    ensure_helpers,
    validate_script_bundle_compatibility,
)


def test_bundle_validator_catches_missing_helper_and_bad_signature(tmp_path: Path):
    proot = tmp_path / "android"
    tests_dir = proot / "tests"
    tests_dir.mkdir(parents=True)
    _write_conftest(proot)
    ensure_helpers(proot)

    bad_sig = tests_dir / "test_bad_sig.py"
    bad_sig.write_text(
        "from support.helpers import assert_input_placeholder\n"
        "def test_ok(driver):\n"
        "    assert_input_placeholder(driver, 'ID', 'foo')\n",
        encoding="utf-8",
    )
    res_sig = validate_script_bundle_compatibility(proot, [bad_sig], sync_helpers=False, run_collect_only=False)
    assert res_sig["ok"] is False
    assert any("missing required argument" in e["detail"] for e in res_sig["errors"])

    # Simulate stale helpers.py lacking assert_input_placeholder
    helpers_p = proot / "support" / "helpers.py"
    helpers_p.write_text("def tap(driver, strategy, value, timeout=20, label=''):\n    pass\n", encoding="utf-8")
    good_script = tests_dir / "test_good.py"
    good_script.write_text(
        "from support.helpers import assert_input_placeholder\n"
        "def test_ok(driver):\n"
        "    assert_input_placeholder(driver, 'ID', 'foo', 'Email')\n",
        encoding="utf-8",
    )
    res_imp = validate_script_bundle_compatibility(proot, [good_script], sync_helpers=False, run_collect_only=False)
    assert res_imp["ok"] is False
    assert any("assert_input_placeholder" in e["detail"] for e in res_imp["errors"])

    # Syncing helpers resolves the import and passes pytest --collect-only
    res_fixed = validate_script_bundle_compatibility(proot, [good_script], sync_helpers=True, run_collect_only=True)
    assert res_fixed["ok"] is True
    assert res_fixed["collection_ok"] is True
    assert res_fixed["helper_version"]


def test_collection_and_import_errors_classified_as_script_bundle_defect(tmp_path: Path):
    junit = tmp_path / "junit.xml"
    junit.write_text(
        '<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest" errors="1">'
        '<testcase classname="" name="tests.test_auto_ui_0083" time="0.0">'
        '<error message="collection failure">ImportError: cannot import name \'assert_input_placeholder\' from \'support.helpers\'</error>'
        "</testcase></testsuite></testsuites>",
        encoding="utf-8",
    )
    st, fk, msg, _ = _parse_junit_case(junit)
    assert st == "error"
    assert fk == "script_bundle"
    assert "assert_input_placeholder" in (msg or "")

    cls = classify_execution_failure(msg, exit_code=2)
    assert cls["category"] == CAT_SCRIPT_BUNDLE_DEFECT
    assert cls["failure_kind"] == "script_bundle"
    assert cls["is_infrastructure_failure"] is False
    assert cls["recoverable"] is False


def test_assert_input_placeholder_real_hint_semantics(tmp_path: Path):
    proot = tmp_path / "android"
    helpers_path = ensure_helpers(proot)
    sys.path.insert(0, str(proot))
    try:
        import importlib
        import support.helpers as mod

        mod = importlib.reload(mod)

        class _El:
            def __init__(self, attrs, text=""):
                self._attrs = attrs
                self.text = text

            def is_displayed(self):
                return True

            def get_attribute(self, name):
                if name == "hint" and "throw_hint" in self._attrs:
                    raise RuntimeError("unsupported attr")
                return self._attrs.get(name)

        class _Driver:
            capabilities = {"platformName": "Android"}

            def __init__(self, el):
                self._el = el

            def find_element(self, by, val):
                return self._el

            def execute_script(self, *args, **kwargs):
                pass

            def update_settings(self, *args, **kwargs):
                pass

        # Android hint match succeeds
        drv_ok = _Driver(_El({"hint": "Email"}, text=""))
        assert mod.assert_input_placeholder(drv_ok, "ACCESSIBILITY_ID", "email_in", "Email") == "Email"

        # Mismatch fails loudly (never silent pass)
        drv_bad = _Driver(_El({"hint": "Password"}, text=""))
        failed = False
        try:
            mod.assert_input_placeholder(drv_bad, "ACCESSIBILITY_ID", "email_in", "Email", timeout=0.6)
        except AssertionError:
            failed = True
        assert failed is True

        # Empty expected rejected loudly
        empty_failed = False
        try:
            mod.assert_input_placeholder(drv_ok, "ACCESSIBILITY_ID", "email_in", "", timeout=0.6)
        except AssertionError:
            empty_failed = True
        assert empty_failed is True
    finally:
        if str(proot) in sys.path:
            sys.path.remove(str(proot))
