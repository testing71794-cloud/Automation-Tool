from app.services.scenario_interpretation import derive_deterministic_scenarios
from types import SimpleNamespace


def test_interprets_documented_state_and_conditional_navigation_with_exact_provenance():
    evidence = [
        ("figma", "figma_screen_node:signup", "Sign Up Button is inactive until name, email and password have input.", None),
        ("figma", "figma_screen_node:filled", "Once all of the form fields are filled in with valid info, then the Sign Up button becomes enabled.", None),
        ("figma", "figma_screen_node:submit", "If the email is already in use, then ON_05B_Sign Up - Email already in use will be displayed upon tapping the Sign Up button.", None),
    ]

    result = derive_deterministic_scenarios(evidence)

    assert [row[3] for row in result] == ["business_logic", "business_logic", "error_handling"]
    assert result[0][2]["source_quotes"] == [evidence[0][2]]
    assert result[0][2]["subject"] == "Sign Up Button"
    assert result[1][2]["expected_results"] == [
        "Sign Up button becomes enabled after all of the form fields are filled in with valid info."
    ]
    assert result[2][2]["target_screen_code"] == "ON_05B"
    assert result[2][2]["source_refs"] == ["figma_screen_node:submit"]


def test_interprets_success_destination_from_conditional_action():
    quote = "If the user passes all checks upon tapping the Sign Up button, go to CR_01A_Home - Logged In."
    result = derive_deterministic_scenarios([("figma", "figma_screen_node:success", quote, None)])

    assert len(result) == 1
    assert result[0][3] == "functional"
    assert result[0][2]["target_screen_code"] == "CR_01A"
    assert result[0][2]["steps"] == [
        "Establish the documented condition: the user passes all checks.",
        "Perform the documented action: tapping the Sign Up button.",
    ]


def test_deduplicates_repeated_rules_and_keeps_all_source_refs():
    quote = "The Log In button remains disabled until both fields have valid input."
    result = derive_deterministic_scenarios([
        ("figma", "screen:1", quote, None),
        ("approved_qa", "qa:1", quote, None),
    ])

    assert len(result) == 1
    assert result[0][2]["source_refs"] == ["screen:1", "qa:1"]
    assert result[0][2]["source_quotes"] == [quote, quote]


def test_derives_dfd_conditional_only_when_condition_action_and_target_are_present():
    result = derive_deterministic_scenarios([
        ("approved_dfd", "dfd_edge:12", {
            "condition": "account is already registered", "action": "submit registration",
            "target_screen_code": "ERR_02A", "outcome": "negative",
        }, None),
        ("approved_dfd", "dfd_edge:13", {
            "action": "tap continue", "target_screen_code": "HOME_01A", "outcome": "positive",
        }, None),
    ])

    assert len(result) == 1
    assert result[0][3] == "error_handling"
    assert result[0][2]["expected_results"] == [
        "ERR_02A is reached after submit registration when account is already registered."
    ]


def test_derives_provider_login_from_continue_label_only_with_unambiguous_screen_context():
    evidence = [
        ("figma", "figma_element_node:login-facebook", "Continue with Facebook", None),
        ("approved_qa", "qa:social", {
            "answer": "iOS supports Google, Facebook and Apple. Successful authorization reaches CR_01A Home. "
                      "External authorization screens are third-party screens."
        }, None),
    ]

    login = derive_deterministic_scenarios(
        evidence, screen_platforms=["ios"],
        screen_name="ON_03A_Log In Options (iOS)", screen_code="ON_03A",
    )
    ambiguous = derive_deterministic_scenarios(
        evidence, screen_platforms=["ios"], screen_name="Provider Options", screen_code="ON_03A",
    )

    assert len(login) == 1
    assert login[0][2]["title"] == "Complete Log In with Facebook authorization (ios)"
    assert login[0][2]["requires_manual_execution"] is True
    assert ambiguous == []


def test_ai_interpretation_requires_exact_local_quote_and_returns_resolver_payload(monkeypatch):
    import app.services.ai.config_store as config_store
    import app.services.ai.service as ai_service
    from app.services.scenario_interpretation import interpret_with_ai_if_needed

    quote = "When the service rejects the request, the form remains available for retry."
    monkeypatch.setattr(config_store, "module_availability", lambda *_: {"available": True})
    monkeypatch.setattr(ai_service, "run_ai_task", lambda *_args, **_kwargs: SimpleNamespace(
        ok=True, data={"scenarios": [{
            "scenario_type": "recovery", "title": "Verify form remains available for retry",
            "steps": ["Observe the form after the service rejects the request."],
            "expected_results": ["The form remains available for retry."],
            "evidence_refs": ["qa:recovery"], "source_quotes": [quote],
        }], "clarification_questions": []},
    ))

    result, questions = interpret_with_ai_if_needed(
        SimpleNamespace(scalar=lambda *_: None), 1, [("approved_qa", "qa:recovery", quote, None)], [], "FORM_01A"
    )

    assert questions == []
    assert len(result) == 1
    assert result[0][2]["generation_method"] == "validated_ai_evidence_interpretation"
    assert result[0][2]["source_refs"] == ["qa:recovery"]


def test_ai_interprets_only_uncovered_cross_cutting_evidence(monkeypatch):
    import app.services.ai.config_store as config_store
    import app.services.ai.service as ai_service
    from app.services.scenario_interpretation import interpret_with_ai_if_needed

    covered = "The Log In button remains disabled until email is present."
    uncovered = "When network is offline, the app shows a Retry option before another submission."
    captured = {}
    monkeypatch.setattr(config_store, "module_availability", lambda *_: {"available": True})

    def fake_ai(*_args, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(ok=True, data={
            "scenarios": [{
                "scenario_type": "recovery",
                "title": "Verify Retry option shows when network is offline",
                "steps": ["Observe the documented network offline condition and the Retry option."],
                "expected_results": ["The app shows a Retry option before another submission."],
                "evidence_refs": ["qa:network"],
                "source_quotes": [uncovered],
            }],
            "clarification_questions": [],
        })

    monkeypatch.setattr(ai_service, "run_ai_task", fake_ai)
    deterministic = [("approved_qa", "qa:auth", {
        "scenario_type": "business_logic", "source_refs": ["qa:auth"], "source_quotes": [covered],
    }, "business_logic")]
    rows = [
        ("approved_qa", "qa:auth", covered, None),
        ("approved_qa", "qa:network", uncovered, None),
    ]

    result, _questions = interpret_with_ai_if_needed(
        SimpleNamespace(scalar=lambda *_: None), 1, rows, deterministic, "LOGIN_01A"
    )

    assert len(result) == 1
    assert result[0][2]["source_refs"] == ["qa:network"]
    assert [item["source_ref"] for item in captured["payload"]["evidence"]] == ["qa:network"]
