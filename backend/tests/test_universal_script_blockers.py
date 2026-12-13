"""Universal regression tests for generic/form-focus DFD triggers, platform filtering, and sibling error oracles."""
from __future__ import annotations

from types import SimpleNamespace

from app.services.script_generator import (
    _domain_prefix_for_screen_locs,
    _find_alt_nav_trigger_locator,
    _is_form_focus_trigger_label,
    _is_non_interactive_trigger_label,
    _resolve_flow_error_locators,
)


def _loc(key: str, value: str, name: str, *, strat: str = "ID", prov: str = "figma_authoritative", status: str = "figma_extracted"):
    return SimpleNamespace(
        element_key=key,
        value=value,
        figma_element_name=name,
        observed_content="",
        strategy=strat,
        provenance_status=prov,
        verification_status=status,
    )


def test_generic_non_interactive_and_form_focus_triggers() -> None:
    assert _is_non_interactive_trigger_label("All fields filled") is True
    assert _is_non_interactive_trigger_label("Navigate") is True
    assert _is_non_interactive_trigger_label("After timeout", trigger_type="AFTER_TIMEOUT") is True
    assert _is_non_interactive_trigger_label("Submit") is False

    assert _is_form_focus_trigger_label("Tap form field") is True
    assert _is_form_focus_trigger_label("Tap email field") is True
    assert _is_form_focus_trigger_label("Submit") is False

    form_locs = [
        _loc("checkout_input_name", "checkout_input_name", "Full Name input"),
        _loc("checkout_input_email", "checkout_input_email", "Email input"),
    ]
    assert _find_alt_nav_trigger_locator(form_locs, "Tap email field").value == "checkout_input_email"
    assert _find_alt_nav_trigger_locator(form_locs, "Tap form field").value == "checkout_input_name"


def test_platform_aware_compound_trigger_skips_ios_only_on_android() -> None:
    android_locs = [
        _loc("acct_btn_google", "acct_btn_google", "Continue with Google"),
        _loc("acct_btn_facebook", "acct_btn_facebook", "Continue with Facebook"),
    ]
    hit = _find_alt_nav_trigger_locator(android_locs, "Google / Facebook / Apple", platform="android")
    assert hit is not None
    assert hit.value in {"acct_btn_google", "acct_btn_facebook"}


def test_sibling_error_oracle_resolution_is_domain_generic() -> None:
    base_locs = [
        _loc("pay_card_input_number", "pay_card_input_number", "Card Number"),
        _loc("pay_card_btn_submit", "pay_card_btn_submit", "Pay Now"),
    ]
    err_locs = [
        _loc("pay_card_error_invalid_number", "pay_card_error_invalid_number", "Invalid card number"),
        _loc("other_flow_error_banner", "other_flow_error_banner", "Unrelated error"),
    ]
    assert _domain_prefix_for_screen_locs(base_locs) == "pay_card"
    resolved = _resolve_flow_error_locators(base_locs, {1: base_locs, 2: err_locs})
    assert [r.value for r in resolved] == ["pay_card_error_invalid_number"]
