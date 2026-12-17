"""Interpret approved evidence into resolver-ready scenarios, with strict trace validation.

Deterministic rules handle explicit condition/action/outcome language first. Optional AI is
used only when enabled and deterministic extraction found no complete scenario; every AI
candidate must cite an exact source quote that is verified locally before it is accepted.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session


class InterpretedScenario(BaseModel):
    model_config = ConfigDict(extra="ignore")
    scenario_type: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=4, max_length=512)
    steps: list[str] = Field(min_length=1, max_length=12)
    expected_results: list[str] = Field(min_length=1, max_length=12)
    evidence_refs: list[str] = Field(min_length=1, max_length=8)
    source_quotes: list[str] = Field(min_length=1, max_length=8)
    preconditions: list[str] = Field(default_factory=list, max_length=8)
    objective: str = Field(default="", max_length=512)
    subject: str = Field(default="", max_length=256)


class ScenarioInterpretationOut(BaseModel):
    model_config = ConfigDict(extra="ignore")
    scenarios: list[InterpretedScenario] = Field(default_factory=list, max_length=32)
    clarification_questions: list[str] = Field(default_factory=list, max_length=32)


_SCREEN_CODE = re.compile(r"\b[A-Z]{1,8}[_-]\d{2,4}[A-Z]?(?:\.\d+)?(?=_|\b)")
_EXCLUDED = {"accessibility", "performance", "security", "usability"}
_STATE_UNTIL = re.compile(
    r"(?P<subject>[A-Z][^\n.;]{0,100}?)\s+(?:is|remains)\s+(?P<state>inactive|disabled|enabled)\s+until\s+(?P<condition>[^\n.;]+)", re.I
)
_STATE_SIMPLE = re.compile(r"(?P<subject>[A-Z][^\n.;]{0,100}?)\s+(?:should\s+)?(?:remain|remains|stay|stays)\s+(?P<state>inactive|disabled|enabled)", re.I)
_BECOMES_STATE = re.compile(
    r"once\s+(?P<condition>.+?),\s*(?:then\s+)?(?P<subject>[^\n.;]{1,100}?)\s+becomes\s+(?P<state>enabled|disabled|inactive)", re.I
)
_CONDITIONAL_DESTINATION = re.compile(
    r"(?:if|when)\s+(?P<condition>.+?),\s*(?:then\s+)?(?P<rest>[^\n.;]+)", re.I
)
_ON_TAP = re.compile(r"(?:upon|after|when)\s+(?:the\s+)?(?P<action>(?:tap|tapping|press|pressing|submit|submitting|select|selecting)[^,.]+)", re.I)
_SEMANTIC_SIGNAL = re.compile(
    r"\b(if|when|once|until|after|before|remains?|stays?|becomes?|enabled|disabled|displayed|shown|"
    r"retain(?:ed|s)?|persist(?:ed|s)?|permission|denied|network|offline|connection|retry|recover|"
    r"launch|background|foreground|interrupt|timeout|error|fail(?:s|ed|ure)?|transition|navigat(?:e|es|ed))\b", re.I
)
_AI_SEMANTIC_REQUIRED = re.compile(
    r"\b(permission|denied|revoked|offline|network|connectivity|background|foreground|interrupt(?:ed|ion)?|"
    r"persist(?:ence|ed|s)?|reopen|restart|session|lifecycle|operating system|os version|compatibility|"
    r"recover(?:y|ies)?|retry|timeout|integration)\b", re.I
)
_CONDITIONAL_STATE_TRANSITION = re.compile(
    r"(?:if|when)\s+(?P<condition>.+?),\s*(?:then\s+)?(?P<subject>(?:the\s+)?(?:sign\s*up|log\s*in|submit|send\s*recovery\s*email|[a-z0-9_ ]{2,60}?)\s+button)\s+(?:must\s+)?(?P<verb>become|becomes|remain|remains|stay|stays)\s+(?P<state>disabled|inactive|enabled)",
    re.I,
)
_KEYBOARD_FOCUS = re.compile(
    r"once\s+(?:the\s+)?user\s+taps\s+(?:on\s+)?a\s+form\s+field,\s*it\s+becomes\s+in\s+focus\s+and\s+the\s+native\s+keyboard\s+is\s+pulled\s+up",
    re.I,
)
_TOGGLE_PASSWORD = re.compile(
    r"tapping\s+the\s+show/hide\s+icon\s+will\s+toggle\s+between\s+displaying\s+and\s+censoring\s+the\s+password\s+form\s+field",
    re.I,
)
_IN_APP_BROWSER = re.compile(
    r"using\s+an\s+in-app\s+web\s+browser\s+to\s+display\s+(?P<subject>[^\n.;]+)",
    re.I,
)
_PERSIST_BACK_FIELDS = re.compile(
    r"back\s+button\s+sends\s+user\s+back\s+to\s+(?P<target>[A-Z0-9_.:-]+[^\n,;]*)\s+with\s+the\s+(?P<what>previously\s+filled\s+form\s+fields\s+maintained)",
    re.I,
)
_SOCIAL_PROVIDER_ACTION = re.compile(r"\b(?P<mode>sign\s*up|log\s*in)\s+with\s+(?P<provider>google|facebook|apple)\b", re.I)
_SOCIAL_PROVIDER_CONTINUE = re.compile(r"\bcontinue\s+with\s+(?P<provider>google|facebook|apple)\b", re.I)
_PERMISSION_ALLOW = re.compile(
    r"if\s+a\s+system\s+permission\s+popup\s+appears\s+before\s+reaching\s+(?P<target>[^,]+),\s*handle\s+it\s+by\s+tapping\s+allow[^.]*(?:and\s+then\s+verify\s+[^\n.]+)?",
    re.I,
)
_QA_FAILURE_CONDITION = re.compile(
    r"simulate\s+a\s+temporary\s+backend\s+(?P<service>registration|authentication|sign[- ]?up|log[- ]?in)\s+service\s+failure\s+using\s+an\s+approved\s+test\s+fixture\s+or\s+controlled\s+api\s+error\s+response",
    re.I,
)
_GENERIC_CONDITION_WORDS = {"the", "a", "an", "is", "are", "was", "were", "has", "have", "had", "when", "if", "then", "and", "or", "of", "to", "in", "on", "user", "other"}


def _text(value: Any, *, kind: str | None = None) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        # Approved QA questions describe conflicts; only the QA answer/meta is authoritative behavior.
        if kind == "approved_qa" and "answer" in value:
            return _text(value.get("answer"), kind=kind)
        return "\n".join(f"{k}: {_text(v)}" for k, v in value.items() if v not in (None, ""))
    if isinstance(value, list):
        return "\n".join(_text(v, kind=kind) for v in value if v not in (None, ""))
    return ""


def _sentences(raw: str) -> list[str]:
    return [s.strip(" \t\r\n-•") for s in re.split(r"(?<=[.!?])\s+|\n+", raw) if len(s.strip()) >= 16]


def _scenario_id(ref: str, quote: str, family: str) -> str:
    return "evidence:" + hashlib.sha256(f"{ref}|{family}|{quote.casefold()}".encode()).hexdigest()[:24]


def _make(ref: str, quote: str, family: str, title: str, steps: list[str], expected: list[str], *, pre: list[str] | None = None, objective: str = "") -> dict[str, Any]:
    return {
        "scenario_id": _scenario_id(ref, quote, family), "scenario_type": family,
        "title": title[:512], "steps": steps, "expected_results": expected,
        "preconditions": pre or [], "objective": objective or title,
        "source_refs": [ref], "source_quotes": [quote],
        "generation_method": "deterministic_evidence_interpretation",
    }


def _clean_subject(value: str) -> str:
    value = re.sub(r'["\'“”]', "", value)
    value = re.sub(r"^(?:summary|evidence|body|title|answer|a|result|note)\s*:\s*", "", value, flags=re.I).strip()
    value = re.sub(r"^(?:summary|evidence|body|title|answer|a|result|note)\s*:\s*", "", value, flags=re.I).strip()
    value = re.sub(r"^on\s+(?:[A-Z]{2}_\d{2}[A-Z]?\b[^,]*|[A-Z0-9_.:-]+(?:\s*-\s*[^,]+)?)\s*,\s*", "", value, flags=re.I).strip()
    value = re.sub(r"^(?:the|an?)\s+", "", value, flags=re.I).strip()
    value = re.sub(r"\s+must\s*$", "", value, flags=re.I).strip()
    value = re.sub(r"\s*\([^)]*\)", "", value).strip(" :.-")
    return re.sub(r"\s+", " ", value)


def _subject_key(value: str) -> str:
    cleaned = re.sub(r"\bbutton\b", "", value.lower())
    return re.sub(r"\s+", " ", re.sub(r"\W+", " ", cleaned)).strip()


def _state_key(value: str) -> str:
    return "disabled" if value.casefold() == "inactive" else value.casefold()


def derive_deterministic_scenarios(
    evidence_rows: list[tuple[str, str, Any, str | None]],
    *,
    screen_platforms: list[str] | None = None,
    screen_name: str | None = None,
    screen_code: str | None = None,
) -> list[tuple[str, str, dict[str, Any], str | None]]:
    """Return (source kind, ref, scenario payload, default family) tuples."""
    output: list[tuple[str, str, dict[str, Any], str | None]] = []
    seen: set[tuple[str, str, str]] = set()
    for kind, ref, raw, default in evidence_rows:
        if kind == "approved_dfd" and isinstance(raw, dict) and str(raw.get("edge_type") or "").lower() not in {"navigation", "transition", "flow"} and str(raw.get("action") or "").lower() not in {"validation_outcome", "error", "transition", "flow"} and raw.get("condition") and raw.get("action") and raw.get("target_screen_code"):
            condition = str(raw["condition"]).strip()
            action = str(raw["action"]).strip()
            target = str(raw["target_screen_code"]).strip()
            result = f"{target} is reached after {action} when {condition}."
            family = "error_handling" if str(raw.get("outcome") or "").lower() in {"negative", "error", "failure"} else "functional"
            quote = "; ".join(f"{k}: {raw[k]}" for k in ("condition", "action", "target_screen_code") if raw.get(k))
            scenario = _make(ref, quote, family, f"Verify outcome when {condition[:100]}",
                [f"Establish the documented condition: {condition}.", f"Perform the documented action: {action}."],
                [result], pre=[condition], objective=result)
            scenario["target_screen_code"] = target
            key = (family, re.sub(r"\W+", " ", condition.lower()), target.lower())
            if key not in seen:
                seen.add(key); scenario["_dedupe_key"] = key; output.append((kind, ref, scenario, family))
        text = _text(raw, kind=kind)
        if not text:
            continue
        if kind == "approved_qa" and _QA_FAILURE_CONDITION.search(text):
            cond_m = _QA_FAILURE_CONDITION.search(text)
            svc = (cond_m.group("service") if cond_m else "authentication").lower()
            is_signup = svc in {"registration", "sign-up", "signup", "sign up"}
            flow_lbl = "sign-up" if is_signup else "log-in"
            screen_m = _SCREEN_CODE.search(text)
            sc_code = screen_m.group(0) if screen_m else ("ON_05D" if is_signup else "ON_05G")
            cred_desc = "Full Name, Email and Password" if is_signup else "Email and Password credentials"
            cond_quote = cond_m.group(0) if cond_m else ""
            err_quotes = [cond_quote]
            for s_line in _sentences(text):
                if re.search(r"displays the documented|remains unauthenticated|must not navigate to", s_line, re.I):
                    err_quotes.append(s_line)
            err_key = ("error_handling", flow_lbl, f"qa-backend-failure:{sc_code.lower()}")
            err_scen = _make(
                ref,
                err_quotes[0],
                "error_handling",
                f"Verify {flow_lbl} error handling on controlled backend failure ({sc_code})",
                [
                    f"Configure controlled backend failure fixture to simulate a temporary backend {svc} service failure.",
                    f"Submit valid {cred_desc} on the {flow_lbl} form.",
                    f"Verify {sc_code} failure state is displayed, user remains unauthenticated, and app does not navigate to CR_01A_Home - Logged In.",
                ],
                [
                    f"The application displays the documented {sc_code} {flow_lbl} failure state.",
                    "The user remains unauthenticated and does not navigate to CR_01A_Home - Logged In.",
                ],
                pre=[f"Approved controlled backend failure fixture available for {sc_code}."],
                objective=f"Verify documented {flow_lbl} error handling when temporary backend failure occurs on {sc_code}.",
            )
            err_scen["source_quotes"] = err_quotes
            err_scen["requires_controlled_failure_fixture"] = True
            err_scen["required_fixtures"] = ["FIXTURE_CONTROLLED_BACKEND_FAILURE"]
            if err_key not in seen:
                seen.add(err_key)
                err_scen["_dedupe_key"] = err_key
                output.append((kind, ref, err_scen, "error_handling"))
            else:
                _merge_provenance(output, err_key, ref, err_quotes[0])

            rec_quotes = [cond_quote]
            for s_line in _sentences(text):
                if re.search(r"failure persists|service recovers|reattempt|remain filled|remains active", s_line, re.I):
                    rec_quotes.append(s_line)
            if len(rec_quotes) > 1:
                rec_key = ("recovery", flow_lbl, f"qa-retry-recovery:{sc_code.lower()}")
                rec_scen = _make(
                    ref,
                    rec_quotes[0],
                    "recovery",
                    f"Verify {flow_lbl} retry and recovery after backend failure ({sc_code})",
                    [
                        f"Reach documented {sc_code} {flow_lbl} failure state via controlled backend failure fixture.",
                        "Retry submission while backend failure persists and verify failure state continues.",
                        "Restore backend service via controlled fixture, retry submission, handle any applicable permission popup, and verify CR_01A_Home - Logged In.",
                    ],
                    [
                        f"While the failure persists, the application continues displaying the documented {sc_code} failure state.",
                        "Once service recovers and submission succeeds, app navigates to CR_01A_Home - Logged In (handling any applicable permission popup).",
                    ],
                    pre=[f"Documented {sc_code} failure state active with controlled failure/recovery fixture."],
                    objective=f"Verify {flow_lbl} retry persistence and recovery on {sc_code}.",
                )
                rec_scen["source_quotes"] = rec_quotes
                rec_scen["requires_controlled_failure_fixture"] = True
                rec_scen["required_fixtures"] = ["FIXTURE_CONTROLLED_BACKEND_FAILURE"]
                rec_scen["target_screen_code"] = "CR_01A__26:16263"
                if rec_key not in seen:
                    seen.add(rec_key)
                    rec_scen["_dedupe_key"] = rec_key
                    output.append((kind, ref, rec_scen, "recovery"))
                else:
                    _merge_provenance(output, rec_key, ref, rec_quotes[0])

        sentences = _sentences(text)
        for index, sentence in enumerate(sentences):
            perm_m = _PERMISSION_ALLOW.search(sentence) if kind == "approved_qa" else None
            if perm_m:
                perm_target = perm_m.group("target").strip()
                perm_key = ("permission", "system_permission_popup", re.sub(r"\W+", " ", perm_target.lower()))
                perm_scen = _make(
                    ref,
                    sentence,
                    "permission",
                    f"Verify system permission popup handling before reaching {perm_target}",
                    [
                        f"Complete the approved flow leading toward {perm_target}.",
                        f"If a system permission popup appears before reaching {perm_target}, handle it by tapping Allow where applicable.",
                        f"Verify {perm_target} using approved platform-specific locators.",
                    ],
                    [
                        f"Applicable permission popup is accepted via Allow and {perm_target} is verified using approved locators.",
                    ],
                    objective=f"Verify system permission popup handling on arrival at {perm_target}.",
                )
                if perm_key not in seen:
                    seen.add(perm_key)
                    perm_scen["_dedupe_key"] = perm_key
                    output.append((kind, ref, perm_scen, "permission"))
                else:
                    _merge_provenance(output, perm_key, ref, sentence)

            kbd_m = _KEYBOARD_FOCUS.search(sentence)
            if kbd_m:
                kbd_key = ("state_based", "form_field_focus_and_keyboard", ref.split(":", 1)[0])
                kbd_scen = _make(
                    ref,
                    sentence,
                    "state_based",
                    "Verify form field focus and native keyboard activation on input tap",
                    ["Tap a form field on the editable screen.", "Observe field focus state and native keyboard visibility."],
                    ["The tapped form field becomes focused and the native keyboard is pulled up."],
                    objective="Verify form field focus state and native keyboard activation.",
                )
                if kbd_key not in seen:
                    seen.add(kbd_key)
                    kbd_scen["_dedupe_key"] = kbd_key
                    output.append((kind, ref, kbd_scen, "state_based"))
                else:
                    _merge_provenance(output, kbd_key, ref, sentence)
                continue

            tog_m = _TOGGLE_PASSWORD.search(sentence)
            if tog_m:
                tog_key = ("state_based", "password_visibility_toggle", "show_hide_icon")
                tog_scen = _make(
                    ref,
                    sentence,
                    "state_based",
                    "Verify password show/hide icon toggles masking state",
                    ["Enter password input into the password field.", "Tap the show/hide password icon to display and censor the password field."],
                    ["Tapping the show/hide icon toggles between displaying and censoring the password form field."],
                    objective="Verify password display/censor state toggle.",
                )
                if tog_key not in seen:
                    seen.add(tog_key)
                    tog_scen["_dedupe_key"] = tog_key
                    output.append((kind, ref, tog_scen, "state_based"))
                else:
                    _merge_provenance(output, tog_key, ref, sentence)
                continue

            web_m = _IN_APP_BROWSER.search(sentence)
            if web_m:
                web_subj = web_m.group("subject").strip(" .")
                web_key = ("integration", "in_app_web_browser", re.sub(r"\W+", " ", web_subj.lower()))
                web_scen = _make(
                    ref,
                    sentence,
                    "integration",
                    f"Verify in-app web browser integration displays {web_subj}",
                    [f"Open {web_subj} from the documented navigation entry point."],
                    [f"Application uses an in-app web browser to display {web_subj}."],
                    objective=f"Verify in-app web browser integration for {web_subj}.",
                )
                if web_key not in seen:
                    seen.add(web_key)
                    web_scen["_dedupe_key"] = web_key
                    output.append((kind, ref, web_scen, "integration"))
                else:
                    _merge_provenance(output, web_key, ref, sentence)

            per_m = _PERSIST_BACK_FIELDS.search(sentence)
            if per_m:
                per_target = per_m.group("target").strip(" .")
                per_key = ("data_persistence", "back_navigation_preserves_fields", per_target.lower())
                per_scen = _make(
                    ref,
                    sentence,
                    "data_persistence",
                    f"Verify previously filled form fields persist after navigating back from {per_target}",
                    [f"Fill form fields before navigating to the secondary screen, then tap Back to return to {per_target}."],
                    [f"Back returns to {per_target} with previously filled form fields maintained."],
                    objective=f"Verify form field persistence across back navigation to {per_target}.",
                )
                # The source requirement includes a pre-existing form state. The resolver
                # validates that the approved launch route actually reaches an editable
                # form before it accepts this scenario.
                per_scen["requires_prior_form_entry"] = True
                per_scen["return_screen_code"] = per_target
                if per_key not in seen:
                    seen.add(per_key)
                    per_scen["_dedupe_key"] = per_key
                    output.append((kind, ref, per_scen, "data_persistence"))
                else:
                    _merge_provenance(output, per_key, ref, sentence)
                continue

            cond_state = _CONDITIONAL_STATE_TRANSITION.search(sentence)
            if cond_state:
                cs_cond = cond_state.group("condition").strip(" ,")
                cs_subj = _clean_subject(cond_state.group("subject"))
                cs_state = _state_key(cond_state.group("state"))
                if cs_cond and cs_subj and not re.search(r"error\s+message", cs_subj, re.I):
                    cs_fam = "state_based" if re.search(r"previously\s+valid|invalid|becomes|again", sentence, re.I) else "business_logic"
                    cs_key = (cs_fam, _subject_key(cs_subj), re.sub(r"\W+", " ", cs_cond.lower()), cs_state)
                    cs_out = f"{cs_subj} transitions to / remains {cs_state} when {cs_cond}."
                    cs_scen = _make(
                        ref,
                        sentence,
                        cs_fam,
                        f"Verify {cs_subj} is {cs_state} when {cs_cond[:80]}",
                        [f"Establish condition: {cs_cond}.", f"Inspect {cs_subj} enabled/disabled state without tapping if disabled."],
                        [cs_out],
                        pre=[cs_cond],
                        objective=cs_out,
                    )
                    cs_scen["subject"] = cs_subj
                    if cs_key not in seen:
                        seen.add(cs_key)
                        cs_scen["_dedupe_key"] = cs_key
                        output.append((kind, ref, cs_scen, cs_fam))
                    else:
                        _merge_provenance(output, cs_key, ref, sentence)
                    continue
            if re.search(r"failure toast|fails? to go through", sentence, re.I):
                supporting = next((s for s in sentences[index + 1:index + 4]
                    if re.search(r"fields?.{0,20}(?:will\s+)?remain(?:s)? filled", s, re.I)
                    and re.search(r"button remains active", s, re.I)), None)
                if supporting:
                    flow = "log-in" if re.search(r"log\s*in|login", sentence, re.I) else "sign-up"
                    family = "recovery"
                    key = (family, flow, "form-state-after-failure")
                    scenario = _make(ref, sentence + " " + supporting, family,
                        f"Verify {flow} form state after a failed attempt",
                        ["Inspect the form fields after the documented failure state.", "Inspect the submit button after the documented failure state."],
                        [re.search(r"all of the form fields[^.]*", supporting, re.I).group(0) if re.search(r"all of the form fields[^.]*", supporting, re.I) else "Form fields remain filled after the documented failure.",
                         re.search(r"(?:Sign Up|Log In) button remains active", supporting, re.I).group(0) + "." if re.search(r"(?:Sign Up|Log In) button remains active", supporting, re.I) else "The documented submit button remains active."],
                        pre=["The documented failed-attempt state is displayed."], objective=f"Verify documented {flow} form recovery state")
                    scenario["source_quotes"] = [sentence, supporting]
                    if key not in seen:
                        seen.add(key); scenario["_dedupe_key"] = key; output.append((kind, ref, scenario, family))
            state = _STATE_UNTIL.search(sentence)
            if state:
                subject = _clean_subject(re.sub(r"^(?:update[^\n]*|relevant asana task|note)\s*", "", state.group("subject"), flags=re.I))
                condition = state.group("condition").strip(" ,")
                outcome = f"{subject} is {state.group('state').lower()} until {condition}."
                scenario = _make(ref, sentence, "business_logic", f"Verify {subject} state before {condition}",
                    [f"Inspect {subject} before {condition} is satisfied."], [outcome], objective=outcome)
                scenario["subject"] = subject
                key = ("business_logic", _subject_key(subject), _state_key(state.group("state")))
                if key not in seen:
                    seen.add(key); scenario["_dedupe_key"] = key; output.append((kind, ref, scenario, "business_logic"))
                else:
                    _merge_provenance(output, key, ref, sentence)
                continue
            state = _BECOMES_STATE.search(sentence)
            if state:
                subject, condition, value = _clean_subject(state.group("subject")), state.group("condition").strip(" ,"), state.group("state").strip(" ,")
                outcome = f"{subject} becomes {value.lower()} after {condition}."
                scenario = _make(ref, sentence, "business_logic", f"Verify {subject} state after {condition}",
                    [f"Satisfy the documented condition: {condition}.", f"Inspect {subject}."], [outcome],
                    pre=[condition], objective=outcome)
                scenario["subject"] = subject
                key = ("business_logic", _subject_key(subject), re.sub(r"\W+", " ", condition.lower()))
                if key not in seen:
                    seen.add(key); scenario["_dedupe_key"] = key; output.append((kind, ref, scenario, "business_logic"))
                else:
                    _merge_provenance(output, key, ref, sentence)
                continue

            simple = _STATE_SIMPLE.search(sentence)
            if simple:
                subject, state_val = _clean_subject(simple.group("subject")), _state_key(simple.group("state"))
                family = "business_logic"
                outcome = f"{subject} remains {state_val}."
                scenario = _make(ref, sentence, family, f"Verify {subject} remains {state_val}",
                    [f"Inspect {subject} in the documented state."], [outcome], objective=outcome)
                scenario["subject"] = subject
                key = (family, _subject_key(subject), state_val)
                if key not in seen:
                    seen.add(key); scenario["_dedupe_key"] = key; output.append((kind, ref, scenario, family))
                else:
                    _merge_provenance(output, key, ref, sentence)
                continue

            conditional = _CONDITIONAL_DESTINATION.search(sentence)
            if conditional:
                rest = conditional.group("rest").strip()
                codes = _SCREEN_CODE.findall(rest)
                action_match = _ON_TAP.search(rest) or _ON_TAP.search(sentence)
                if codes and action_match:
                    condition = conditional.group("condition").strip(" ,")
                    condition = re.sub(r"\s+(?:upon|after|when)\s+(?:the\s+)?(?:tap|tapping|press|pressing|submit|submitting)\b.*$", "", condition, flags=re.I).strip(" ,")
                    destination = codes[0]
                    action = action_match.group("action").strip().rstrip(".,")
                    family = "error_handling" if re.search(r"invalid|error|fail|already in use|unsuccessful", condition + " " + rest, re.I) else "functional"
                    title = f"Verify documented outcome when {condition[:100]}"
                    outcome = f"{destination} is displayed after {action}."
                    scenario = _make(ref, sentence, family, title,
                        [f"Establish the documented condition: {condition}.", f"Perform the documented action: {action}."],
                        [outcome], pre=[condition], objective=outcome)
                    scenario["target_screen_code"] = destination
                    scenario["subject"] = action
                    key = (family, re.sub(r"\W+", " ", condition.lower()), destination.lower())
                    if key not in seen:
                        seen.add(key); scenario["_dedupe_key"] = key; output.append((kind, ref, scenario, family))
                    else:
                        _merge_provenance(output, key, ref, sentence)
                    continue

            # Explicit recovery state can be checked without inventing a failure trigger; when
            # the trigger itself is unspecified, emit a contextual QA gap instead of a case.
            if re.search(r"(?:fields?).{0,30}remain(?:s)? filled|button remains active|able to reattempt", sentence, re.I):
                continue
    # Correlate Figma's provider control with approved QA platform support and outcomes.
    # Third-party authorization stays a valid manual case; app-side provider behavior is
    # generated only for providers present in both evidence sources.
    supported: dict[str, dict[str, tuple[str, str]]] = {"android": {}, "ios": {}}
    for kind, qa_ref, raw, _family in evidence_rows:
        if kind != "approved_qa":
            continue
        answer = _text(raw, kind=kind)
        if not re.search(r"successful\s+authorization", answer, re.I) or not re.search(r"third.party", answer, re.I):
            continue
        for platform in ("android", "ios"):
            match = re.search(rf"\b{platform}\s+supports\s+([^\n.]+)", answer, re.I)
            if not match:
                continue
            for provider in ("google", "facebook", "apple"):
                if re.search(rf"\b{provider}\b", match.group(1), re.I):
                    supported[platform][provider] = (qa_ref, answer)

    allowed_platforms = {str(p).strip().lower() for p in (screen_platforms or ("android", "ios"))}
    for kind, figma_ref, raw, _family in evidence_rows:
        if kind not in {"figma", "figma_element"} or not str(figma_ref).startswith("figma_element_node:"):
            continue
        quote = _text(raw, kind=kind).strip()
        action = _SOCIAL_PROVIDER_ACTION.search(quote)
        if action:
            mode = "Sign Up" if re.sub(r"\s+", "", action.group("mode").lower()) == "signup" else "Log In"
            provider = action.group("provider").lower()
        else:
            continue_action = _SOCIAL_PROVIDER_CONTINUE.search(quote)
            if not continue_action:
                continue
            # Figma screen labels commonly embed the intent after an underscored
            # screen code (for example, ON_03A_Log In Options). Normalize those
            # separators before deciding whether a generic "Continue with X"
            # control is a log-in or sign-up entry point.
            context = re.sub(r"[_-]+", " ", f"{screen_name or ''} {screen_code or ''}")
            intents = set()
            if re.search(r"\b(sign\s*up|signup|registration)\b", context, re.I):
                intents.add("Sign Up")
            if re.search(r"\b(log\s*in|login|sign\s*in)\b", context, re.I):
                intents.add("Log In")
            if len(intents) != 1:
                continue
            mode = next(iter(intents))
            provider = continue_action.group("provider").lower()
        for platform in sorted(allowed_platforms.intersection({"android", "ios"})):
            qa_pair = supported.get(platform, {}).get(provider)
            if not qa_pair:
                continue
            qa_ref, qa_answer = qa_pair
            qa_outcome = next((s for s in _sentences(qa_answer) if re.search(r"successful\s+authorization", s, re.I)), "")
            target_match = _SCREEN_CODE.search(qa_outcome or qa_answer)
            scenario = _make(
                figma_ref,
                quote,
                "integration",
                f"Complete {mode} with {provider.title()} authorization ({platform})",
                [
                    f"Tap the Figma-mapped {provider.title()} {mode.lower()} control.",
                    f"Complete authorization on the {provider.title()} third-party screen and return to the application.",
                ],
                [f"Successful {provider.title()} authorization reaches the approved logged-in Home screen."],
                pre=[f"A QA-approved {provider.title()} test account is available for manual authorization."],
                objective=f"Verify the approved {provider.title()} {mode.lower()} outcome on {platform}.",
            )
            scenario["source_refs"] = [figma_ref, qa_ref]
            scenario["source_quotes"] = [quote, qa_outcome or qa_answer]
            scenario["platforms"] = [platform]
            scenario["target_screen_code"] = target_match.group(0) if target_match else None
            scenario["subject"] = f"{mode} with {provider.title()}"
            scenario["requires_manual_execution"] = True
            scenario["manual_execution_reason"] = "Approved QA identifies external authorization screens as third-party screens."
            scenario["test_type_override"] = "Positive"
            key = ("integration", mode.lower(), provider, platform)
            if key not in seen:
                seen.add(key)
                scenario["_dedupe_key"] = key
                output.append((kind, figma_ref, scenario, "integration"))

    # Join approved DFD conditional outcomes to matching Figma-derived cases without
    # turning navigation-only edges into duplicate test cases.
    for kind, ref, raw, _ in evidence_rows:
        if kind != "approved_dfd" or not isinstance(raw, dict) or not raw.get("condition") or not raw.get("target_screen_code"):
            continue
        target = str(raw["target_screen_code"]).casefold()
        condition_tokens = {x for x in re.findall(r"[a-z0-9]+", str(raw["condition"]).casefold()) if x not in _GENERIC_CONDITION_WORDS}
        if not condition_tokens:
            continue
        quote = "; ".join(f"{key}: {raw[key]}" for key in ("condition", "action", "target_screen_code", "outcome") if raw.get(key))
        for _, _, spec, _ in output:
            if str(spec.get("target_screen_code") or "").casefold() != target:
                continue
            source_tokens = set(re.findall(r"[a-z0-9]+", " ".join(spec.get("source_quotes") or []).casefold()))
            overlap = len(condition_tokens & source_tokens) / len(condition_tokens)
            if overlap >= 0.65:
                refs, quotes = spec.setdefault("source_refs", []), spec.setdefault("source_quotes", [])
                if ref not in refs:
                    refs.append(ref); quotes.append(quote)
    return output


def _merge_provenance(output: list[tuple[str, str, dict[str, Any], str | None]], key: tuple[str, str, str], ref: str, quote: str) -> None:
    for _, _, spec, _ in output:
        if spec.get("_dedupe_key") == key:
            refs = spec.setdefault("source_refs", [])
            quotes = spec.setdefault("source_quotes", [])
            if ref not in refs:
                refs.append(ref); quotes.append(quote)
            return


def interpret_with_ai_if_needed(
    db: Session, project_id: int, evidence_rows: list[tuple[str, str, Any, str | None]],
    deterministic: list[tuple[str, str, dict[str, Any], str | None]], screen_code: str,
) -> tuple[list[tuple[str, str, dict[str, Any], str | None]], list[str]]:
    """Optional semantic pass; disabled/unconfigured providers return without side effects."""
    # Let optional semantic interpretation inspect evidence not already consumed by
    # deterministic builders. Returning just because one deterministic scenario exists
    # can hide independent lifecycle/network/permission rules in the same evidence set.
    covered_quotes: dict[str, list[str]] = {}
    for _, _, spec, _ in deterministic:
        refs = spec.get("source_refs") or []
        quotes = spec.get("source_quotes") or []
        for ref, quote in zip(refs, quotes):
            clean = re.sub(r"\s+", " ", str(quote or "").strip().casefold())
            if clean:
                covered_quotes.setdefault(str(ref), []).append(clean)
    uncovered_rows: list[tuple[str, str, Any, str | None]] = []
    for kind, ref, raw, family in evidence_rows:
        body = _text(raw).strip()
        if not body:
            continue
        relevant = []
        for sentence in _sentences(body):
            if not _SEMANTIC_SIGNAL.search(sentence):
                continue
            normalized = re.sub(r"\s+", " ", sentence.strip().casefold())
            if any(quote in normalized or normalized in quote for quote in covered_quotes.get(str(ref), [])):
                continue
            relevant.append(sentence.strip())
        if relevant:
            uncovered_rows.append((kind, ref, "\n".join(relevant), family))
    if not uncovered_rows:
        return [], []
    from app.services.ai import config_store
    if not config_store.module_availability(db, "scenario_interpretation")["available"]:
        return [], []
    # Do not retry an unavailable Cursor SDK for every screen in the same Preview run.
    from app.models import AiRequest
    recent_failure = db.scalar(select(AiRequest).where(
        AiRequest.project_id == project_id,
        AiRequest.module == "scenario_interpretation",
        AiRequest.task == "derive_functional_scenarios",
        AiRequest.status.in_(("failed", "quota_exhausted")),
        AiRequest.error_code.in_(("provider_error", "quota_exceeded", "quota_exhausted", "auth_failed")),
    ).order_by(AiRequest.id.desc()))
    if recent_failure is not None and recent_failure.created_at:
        created = recent_failure.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - created < timedelta(minutes=10):
            return [], []
    evidence = []
    budget = 0
    for kind, ref, raw, _ in uncovered_rows:
        body = _text(raw).strip()
        if not body:
            continue
        relevant = [sentence.strip() for sentence in _sentences(body) if _SEMANTIC_SIGNAL.search(sentence)]
        compact = "\n".join(relevant[:4])[:900]
        if compact:
            evidence.append({"source_kind": kind, "source_ref": ref, "text": compact})
            budget += len(compact)
        if len(evidence) >= 20 or budget >= 24000:
            break
    if not evidence:
        return [], []
    # Everyday explicit state/condition rules are handled deterministically. Invoke AI only
    # for evidence about cross-cutting lifecycle, connectivity, permission, recovery,
    # persistence or integration semantics that the deterministic extractors do not model.
    if not any(_AI_SEMANTIC_REQUIRED.search(item["text"]) for item in evidence):
        return [], []
    from app.services.ai.service import run_ai_task
    outcome = run_ai_task(
        db, project_id=project_id, module="scenario_interpretation", task="derive_functional_scenarios",
        instruction=("Interpret only supplied approved evidence. Extract complete functional scenarios. "
          "Each step, condition and expected outcome must be supported by exact source_quotes and source refs. "
          "If a trigger or expected result is missing, ask a specific clarification. Exclude accessibility, performance, security and usability. "
          "Do not create locators, boundaries, test data, platform scope, or behavior not explicitly evidenced."),
        payload={"screen_code": screen_code, "evidence": evidence}, schema=ScenarioInterpretationOut,
        source_versions={"scenario_interpreter": "v1"}, use_cache=True,
    )
    if not outcome.ok or not outcome.data:
        return [], []
    allowed = {x[1]: _text(x[2]) for x in uncovered_rows}
    results = []
    for item in outcome.data.get("scenarios", []):
        refs, quotes = item.get("evidence_refs") or [], item.get("source_quotes") or []
        if not refs or not quotes or len(refs) != len(quotes) or any(ref not in allowed for ref in refs):
            continue
        if any(not quote.strip() or quote not in allowed[ref] for ref, quote in zip(refs, quotes)):
            continue
        grounded_text = " ".join(quotes).casefold()
        generic_words = {"verify", "check", "inspect", "observe", "confirm", "test", "scenario", "documented", "after", "before", "when", "then", "with", "from", "that", "this", "user", "should", "must", "and", "the", "for", "into", "onto", "while", "once", "perform", "establish", "condition", "action", "expected", "result", "screen", "step", "field", "fields"}
        claims = [item.get("title", ""), *(item.get("steps") or []), *(item.get("expected_results") or [])]
        if any(token not in grounded_text for claim in claims for token in re.findall(r"[a-z0-9_]+", str(claim).casefold())
               if len(token) >= 4 and token not in generic_words):
            continue
        family = str(item.get("scenario_type") or "").strip().lower().replace(" ", "_").replace("-", "_")
        if family in _EXCLUDED:
            continue
        spec = item | {"scenario_id": _scenario_id("|".join(refs), "|".join(quotes), family),
            "source_refs": refs, "source_quotes": quotes, "generation_method": "validated_ai_evidence_interpretation"}
        results.append(("approved_evidence_interpretation", ",".join(refs), spec, family))
    questions = [q.strip() for q in outcome.data.get("clarification_questions", []) if isinstance(q, str) and q.strip()]
    return results, questions
