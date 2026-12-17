from __future__ import annotations

import pytest

from app.services.script_validator import analyze_script_semantics


@pytest.mark.parametrize(
    "assertion",
    [
        "assert_keyboard_shown(driver)",
        "assert_focused(driver, 'ID', 'email')",
        "assert_password_masked(driver, 'ID', 'password', True)",
        "assert_disabled(driver, 'ID', 'submit')",
        "assert_input_placeholder(driver, 'ID', 'email', 'Email')",
        "assert_transient_captured(driver, 'ID', 'splash')",
    ],
)
def test_supported_objective_assertions_are_counted(assertion: str) -> None:
    source = (
        "def test_objective(driver):\n"
        "    run_navigation_path(driver, [])\n"
        f"    {assertion}\n"
    )
    result = analyze_script_semantics(source)
    assert result["assertion_call_count"] == 1
    assert not any(d["code"] == "MISSING_ASSERTIONS" for d in result["defects"])


def test_empty_soft_collector_is_not_mistaken_for_an_assertion() -> None:
    source = (
        "def test_empty_ui(driver):\n"
        "    run_navigation_path(driver, [])\n"
        "    collector = SoftAssertionCollector(screen_name='Target')\n"
        "    collector.finalize()\n"
    )
    result = analyze_script_semantics(source)
    assert result["assertion_call_count"] == 0
    assert any(d["code"] == "MISSING_ASSERTIONS" for d in result["defects"])


def test_soft_collector_check_counts_as_an_assertion() -> None:
    source = (
        "def test_ui(driver):\n"
        "    run_navigation_path(driver, [])\n"
        "    collector = SoftAssertionCollector(screen_name='Target')\n"
        "    collector.check('title', assert_visible, driver, 'ID', 'title')\n"
        "    collector.finalize()\n"
    )
    result = analyze_script_semantics(source)
    assert result["assertion_call_count"] == 1
    assert not any(d["code"] == "MISSING_ASSERTIONS" for d in result["defects"])
