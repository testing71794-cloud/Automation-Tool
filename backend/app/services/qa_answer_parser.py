"""Deterministic natural-language QA clarification parser (zero AI tokens; never fabricates).

Converts written QA answers — single-line, multiline, numbered steps, or multi-transition
descriptions — into validated structured navigation transitions bound strictly to the
project's imported Figma screens, elements, and locators.
"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Element, Locator, Screen

_SWIPE_DIR_RE = re.compile(
    r"\b(?:swipe|drag|slide|scroll)\s+(left|right|up|down)\b"
    r"|\b(left|right|up|down)\s+swipe\b",
    re.IGNORECASE,
)
_AUTO_RE = re.compile(
    r"\b(?:auto(?:matic(?:ally)?)?\s+(?:transition|navigat|advance|redirect)|after\s+timeout|splash\s+timeout|automatically\s+opens?)\b",
    re.IGNORECASE,
)
_TAP_ACTION_RE = re.compile(
    r"\b(?:tap|click|press|select|hit|choose|submit|open\s+via)\s+(?:on\s+)?(?:the\s+)?['\"`]?([^'\"`,.;\n]+?)['\"`]?(?=\s+(?:button|btn|link|tab|tile|icon|option|cta)?\s*(?:to\s+(?:open|go\s+to|navigate\s+to|reach|view|show|enter)|->|→|$|,|;|\.|with\b|when\b|using\b|if\b))",
    re.IGNORECASE,
)
_CONDITION_RE = re.compile(
    r"\b((?:with|using|when|if|after\s+(?:entering|successful|valid|invalid)|entering|enter)\s+[^.;\n]{3,160})",
    re.IGNORECASE,
)
_SCREEN_CODE_TOKEN_RE = re.compile(r"\b([A-Z]{2,3}_\d{2}[A-Z](?:\.\d+)?)\b")
_ORDINAL_ONBOARDING_RE = re.compile(r"\bonboarding\s*(\d+)\b", re.IGNORECASE)
_CLAUSE_SPLIT_RE = re.compile(r"(?:;|(?<=[a-z0-9\)])\.\s+|\bthen\b|\band\s+then\b|\bafter\s+that\b)", re.IGNORECASE)
_NUMBER_PREFIX_RE = re.compile(r"^\s*(?:step\s*)?\d+\s*[\.\):\-]\s*|^\s*[-*•]\s*", re.IGNORECASE)


def _loads_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {}
    except (TypeError, ValueError):
        return {}


def _norm(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _tokens(text: str | None) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", (text or "").lower()) if t]


class _ProjectInventory:
    """In-memory index of a project's actual imported Figma screens, elements, and locators."""

    def __init__(self, db: Session, project_id: int) -> None:
        self.screens = list(db.scalars(select(Screen).where(Screen.project_id == project_id)).all())
        self.by_id: dict[int, Screen] = {s.id: s for s in self.screens}
        self.by_code: dict[str, Screen] = {
            (s.screen_code or "").strip().lower(): s for s in self.screens if s.screen_code
        }
        self.elements_by_screen: dict[int, list[Element]] = {s.id: [] for s in self.screens}
        for el in db.scalars(select(Element).where(Element.project_id == project_id)).all():
            if el.screen_id in self.elements_by_screen:
                self.elements_by_screen[el.screen_id].append(el)
        self.locators_by_screen: dict[int, list[Locator]] = {s.id: [] for s in self.screens}
        for loc in db.scalars(select(Locator).where(Locator.project_id == project_id)).all():
            if loc.screen_id in self.locators_by_screen and loc.value:
                self.locators_by_screen[loc.screen_id].append(loc)

        # Build deterministic aliases for every actual screen (never fabricated)
        self.aliases: dict[int, set[str]] = {}
        self.screen_tokens: dict[int, set[str]] = {}
        onboarding_screens: list[Screen] = []
        for s in self.screens:
            fp = _loads_dict(s.fingerprint)
            names = {
                s.screen_code or "",
                s.name or "",
                str(fp.get("display_name") or ""),
                str(fp.get("original_name") or ""),
            }
            # Split "ON_02B · Sign Up Options · Android" -> also index "Sign Up Options"
            for raw_n in list(names):
                for part in re.split(r"[·|—–\-/]+", raw_n):
                    p = part.strip()
                    if len(p) >= 3:
                        names.add(p)
            cleaned = {_norm(n) for n in names if _norm(n)}
            self.aliases[s.id] = cleaned
            tok_set: set[str] = set()
            for n in cleaned:
                tok_set.update(_tokens(n))
            self.screen_tokens[s.id] = tok_set
            low = _norm(s.name)
            code_low = _norm(s.screen_code)
            if (
                "onboarding" in low
                or re.match(r"^on_06[b-z]$", code_low)
                or re.match(r"^on_01[b-z]$", code_low)
            ) and "splash" not in low:
                onboarding_screens.append(s)
        onboarding_screens.sort(key=lambda sc: (sc.screen_code or "", sc.id))
        self.onboarding_ordered = onboarding_screens

    def resolve_screen_phrase(self, phrase: str | None) -> tuple[Screen | None, str, list[dict[str, Any]]]:
        """Resolve a written screen phrase to a unique Screen in this project.

        Returns (screen_or_None, match_rule, candidates). Never fabricates a screen.
        """
        raw = (phrase or "").strip(" \t\r\n'\".,;:()[]")
        if not raw:
            return None, "empty", []
        low = _norm(raw)

        # 1. Explicit screen code token (e.g. ON_03C, CR_01A)
        codes = _SCREEN_CODE_TOKEN_RE.findall(raw)
        if len(codes) == 1:
            hit = self.by_code.get(codes[0].lower())
            if hit:
                return hit, "screen_code_exact", [{"screen_id": hit.id, "name": hit.name}]

        # 2. Ordinal onboarding reference ("Onboarding 1", "Onboarding 2", ...)
        m_ord = _ORDINAL_ONBOARDING_RE.search(raw)
        if m_ord:
            idx = int(m_ord.group(1)) - 1
            if 0 <= idx < len(self.onboarding_ordered):
                hit = self.onboarding_ordered[idx]
                return hit, "onboarding_ordinal", [{"screen_id": hit.id, "name": hit.name}]

        # 3. Exact normalized name or alias match
        exact = [s for s in self.screens if low in self.aliases[s.id]]
        if len(exact) == 1:
            return exact[0], "exact_alias", [{"screen_id": exact[0].id, "name": exact[0].name}]
        if len(exact) > 1:
            return None, "ambiguous_exact", [{"screen_id": s.id, "name": s.name} for s in exact[:6]]

        # 4. Contained phrase match (phrase appears as whole substring in screen name, or vice versa)
        want_toks = set(_tokens(raw)) - {"screen", "page", "the", "app", "to", "from", "on", "in", "of", "and"}
        if not want_toks:
            return None, "no_tokens", []
        subset = [s for s in self.screens if want_toks <= self.screen_tokens[s.id]]
        if len(subset) == 1:
            return subset[0], "token_subset_unique", [{"screen_id": subset[0].id, "name": subset[0].name}]
        if len(subset) > 1:
            # Prefer shortest extra tokens (most specific screen) only if uniquely best
            scored = sorted(subset, key=lambda s: len(self.screen_tokens[s.id] - want_toks))
            if len(self.screen_tokens[scored[0].id] - want_toks) < len(self.screen_tokens[scored[1].id] - want_toks):
                return scored[0], "token_subset_best", [{"screen_id": scored[0].id, "name": scored[0].name}]
            return None, "ambiguous", [{"screen_id": s.id, "name": s.name} for s in scored[:6]]

        # 5. Partial overlap candidates for targeted follow-up (never guessed)
        overlap = [
            (len(want_toks & self.screen_tokens[s.id]), s)
            for s in self.screens
            if want_toks & self.screen_tokens[s.id]
        ]
        overlap.sort(key=lambda item: item[0], reverse=True)
        return None, "not_found", [{"screen_id": s.id, "name": s.name} for _, s in overlap[:5]]

    def find_mentioned_screens_in_order(self, clause: str) -> list[tuple[int, Screen]]:
        """Find unambiguous screen mentions in a clause ordered by character offset."""
        hits: list[tuple[int, int, Screen]] = []
        low_clause = clause.lower()

        # Check explicit screen codes first
        for m in _SCREEN_CODE_TOKEN_RE.finditer(clause):
            sc = self.by_code.get(m.group(1).lower())
            if sc:
                hits.append((m.start(), m.end(), sc))

        # Check "Onboarding N"
        for m in _ORDINAL_ONBOARDING_RE.finditer(clause):
            idx = int(m.group(1)) - 1
            if 0 <= idx < len(self.onboarding_ordered):
                hits.append((m.start(), m.end(), self.onboarding_ordered[idx]))

        # Check longest aliases that are unique to one screen
        alias_owners: dict[str, list[Screen]] = {}
        for s in self.screens:
            for al in self.aliases[s.id]:
                if len(al) >= 4:
                    alias_owners.setdefault(al, []).append(s)
        unique_aliases = sorted(
            ((al, owners[0]) for al, owners in alias_owners.items() if len(owners) == 1),
            key=lambda item: len(item[0]),
            reverse=True,
        )
        for al, sc in unique_aliases:
            pat = r"(?<![a-z0-9_])" + re.escape(al) + r"(?![a-z0-9_])"
            for m in re.finditer(pat, low_clause):
                # Skip if overlapping a longer already-recorded match
                if any(not (m.end() <= s0 or m.start() >= e0) for s0, e0, _ in hits):
                    continue
                hits.append((m.start(), m.end(), sc))

        hits.sort(key=lambda item: item[0])
        deduped: list[tuple[int, Screen]] = []
        for pos, _end, sc in hits:
            if deduped and deduped[-1][1].id == sc.id:
                continue
            deduped.append((pos, sc))
        return deduped

    def match_element_on_screen(self, screen_id: int, label: str | None) -> dict[str, Any]:
        """Match a written control label to a Figma element / locator on the source screen (never invent)."""
        raw = (label or "").strip()
        if not raw:
            return {"locator_key": None, "figma_element_node_id": None, "element_name": None, "manual_only": True}
        low = _norm(raw)
        want = set(_tokens(raw)) - {"button", "btn", "link", "tab", "the", "on"}

        # 1. Check exact / unique locator on this screen
        loc_hits = [
            loc
            for loc in self.locators_by_screen.get(screen_id, [])
            if low in {_norm(loc.element_key), _norm(loc.value), _norm(loc.figma_element_name)}
            or (want and want <= set(_tokens(f"{loc.element_key} {loc.value} {loc.figma_element_name or ''}")))
        ]
        if len(loc_hits) == 1:
            loc = loc_hits[0]
            return {
                "locator_key": loc.element_key,
                "locator_value": loc.value,
                "locator_strategy": loc.strategy,
                "figma_element_node_id": loc.figma_element_node_id,
                "element_name": loc.figma_element_name or raw,
                "manual_only": False,
            }

        # 2. Check imported Figma Element on this screen (manual evidence without Automation ID)
        el_hits = [
            el
            for el in self.elements_by_screen.get(screen_id, [])
            if low in {_norm(el.name), _norm(el.expected_copy)}
            or (want and want <= set(_tokens(f"{el.name or ''} {el.expected_copy or ''}")))
        ]
        if el_hits:
            el = el_hits[0]
            return {
                "locator_key": None,
                "figma_element_node_id": el.figma_component_node,
                "element_name": el.name or raw,
                "manual_only": True,
            }

        return {
            "locator_key": None,
            "figma_element_node_id": None,
            "element_name": raw,
            "manual_only": True,
        }


def _extract_action_from_clause(clause: str) -> tuple[str | None, str | None, str | None]:
    """Return (action_kind, gesture_direction, target_element_label)."""
    if _AUTO_RE.search(clause):
        return "auto", None, None
    m_sw = _SWIPE_DIR_RE.search(clause)
    if m_sw:
        direction = (m_sw.group(1) or m_sw.group(2) or "").lower()
        return "swipe", direction, None
    m_tap = _TAP_ACTION_RE.search(clause)
    if m_tap:
        lbl = m_tap.group(1).strip(" '\"`.,;:-")
        # Strip trailing generic word "button"/"link" if it follows a real label
        lbl_clean = re.sub(r"\s+(?:button|btn|link|tab|cta|option)$", "", lbl, flags=re.IGNORECASE).strip() or lbl
        if lbl_clean:
            return "tap", None, lbl_clean
    # Implicit submit/login/sign up phrasing: "enter valid credentials and submit/log in/sign up"
    m_sub = re.search(
        r"\b(?:tap|click|press|select|submit(?:\s+the)?)\s+['\"`]?([A-Za-z0-9 ]{2,40})['\"`]?",
        clause,
        re.IGNORECASE,
    )
    if m_sub:
        lbl = m_sub.group(1).strip()
        return "tap", None, lbl
    if re.search(r"\b(?:valid|invalid)\s+(?:credentials|login|email|password)\b", clause, re.IGNORECASE):
        if re.search(r"\bsign\s*up\b", clause, re.IGNORECASE):
            return "tap", None, "Sign Up"
        if re.search(r"\blog\s*in\b", clause, re.IGNORECASE):
            return "tap", None, "Log In"
    return None, None, None


def _extract_condition_and_test_data(clause: str) -> tuple[str | None, dict[str, Any] | None]:
    m = _CONDITION_RE.search(clause)
    if not m:
        return None, None
    cond = m.group(1).strip(" .,;")
    low = cond.lower()
    td: dict[str, Any] = {}
    if "invalid credentials" in low or "wrong password" in low:
        td["credentials_state"] = "invalid"
    elif (
        "valid credentials" in low
        or "valid email and password" in low
        or "valid registered email" in low
        or "valid login" in low
        or "successful authentication" in low
    ):
        td["credentials_state"] = "valid"
    if "invalid email" in low:
        td["email_state"] = "invalid"
    elif "valid email" in low or "valid registered email" in low:
        td["email_state"] = "valid"
    return cond, (td or None)


def _split_clauses(answer_text: str) -> list[str]:
    clauses: list[str] = []
    for line in answer_text.strip().splitlines():
        line_clean = _NUMBER_PREFIX_RE.sub("", line).strip()
        if not line_clean:
            continue
        for part in _CLAUSE_SPLIT_RE.split(line_clean):
            cleaned = _NUMBER_PREFIX_RE.sub("", part).strip(" ,;.")
            if cleaned:
                clauses.append(cleaned)
    return clauses


def parse_written_navigation_answer(
    db: Session,
    project_id: int,
    answer_text: str,
    *,
    default_source_screen_id: int | None = None,
    default_target_screen_id: int | None = None,
) -> dict[str, Any]:
    """Deterministically parse a natural-language QA clarification into structured navigation transitions."""
    text = (answer_text or "").strip()
    if not text:
        return {
            "ok": False,
            "transitions": [],
            "errors": ["Answer is empty."],
            "follow_up_questions": ["Please describe the source screen, user action, and destination screen."],
            "manual_only_count": 0,
            "parser_source": "deterministic",
        }

    inv = _ProjectInventory(db, project_id)
    clauses = _split_clauses(text)
    transitions: list[dict[str, Any]] = []
    errors: list[str] = []
    follow_ups: list[str] = []

    current_screen_id: int | None = default_source_screen_id
    pending: dict[str, Any] | None = None

    def _emit_transition(
        *,
        src_sc: Screen,
        dst_sc: Screen,
        action_kind: str,
        gesture_dir: str | None,
        target_el_label: str | None,
        conditions: list[str],
        test_data: dict[str, Any],
        source_clause: str,
    ) -> None:
        el_match = (
            inv.match_element_on_screen(src_sc.id, target_el_label)
            if action_kind == "tap"
            else {"locator_key": None, "figma_element_node_id": None, "element_name": None, "manual_only": False}
        )
        cond_str = "; ".join(dict.fromkeys(c for c in conditions if c)) or None
        transitions.append(
            {
                "index": len(transitions) + 1,
                "source_screen_id": src_sc.id,
                "source_screen_code": src_sc.screen_code,
                "source_screen_name": src_sc.name,
                "destination_screen_id": dst_sc.id,
                "destination_screen_code": dst_sc.screen_code,
                "destination_screen_name": dst_sc.name,
                "action_kind": action_kind,
                "gesture_direction": gesture_dir,
                "target_element": el_match.get("element_name") or target_el_label,
                "locator_key": el_match.get("locator_key"),
                "locator_value": el_match.get("locator_value"),
                "locator_strategy": el_match.get("locator_strategy"),
                "figma_element_node_id": el_match.get("figma_element_node_id"),
                "manual_only": bool(el_match.get("manual_only")) if action_kind == "tap" else False,
                "condition": cond_str,
                "test_data": test_data or None,
                "expected_result": (
                    f"App remains on '{src_sc.name}' and displays expected feedback"
                    if src_sc.id == dst_sc.id
                    else f"App navigates from '{src_sc.name}' to '{dst_sc.name}'"
                ),
                "source_clause": source_clause,
            }
        )

    def _flush_pending(*, allow_default_target: bool = True) -> None:
        nonlocal pending, current_screen_id
        if pending is None:
            return
        p = pending
        pending = None
        src_sc = p["src_sc"]
        dst_sc = p["dst_sc"]
        if dst_sc is None and allow_default_target and default_target_screen_id is not None:
            cand_dst = inv.by_id.get(default_target_screen_id)
            if cand_dst is not None and (src_sc is None or cand_dst.id != src_sc.id):
                dst_sc = cand_dst
        full_clause = " . ".join(p["clauses"])
        if src_sc is None:
            errors.append(f"'{full_clause}': could not identify a valid source screen from imported Figma screens.")
            follow_ups.append(f"Which imported Figma screen does '{full_clause}' start from?")
            return
        if dst_sc is None:
            errors.append(f"'{full_clause}': could not identify a valid destination screen from imported Figma screens.")
            follow_ups.append(f"Which imported Figma screen does '{full_clause}' navigate to?")
            return
        if p["action_kind"] is None:
            errors.append(
                f"'{full_clause}': missing user action (tap control name, swipe direction, or automatic transition)."
            )
            follow_ups.append(
                f"On '{src_sc.name}', what exact user action (tap control name, swipe direction, or auto timeout) opens '{dst_sc.name}'?"
            )
            return
        _emit_transition(
            src_sc=src_sc,
            dst_sc=dst_sc,
            action_kind=p["action_kind"],
            gesture_dir=p["gesture_dir"],
            target_el_label=p["target_el_label"],
            conditions=p["conditions"],
            test_data=p["test_data"],
            source_clause=full_clause,
        )
        current_screen_id = dst_sc.id

    for idx, clause in enumerate(clauses):
        action_kind, gesture_dir, target_el_label = _extract_action_from_clause(clause)
        condition, test_data = _extract_condition_and_test_data(clause)
        mentioned = inv.find_mentioned_screens_in_order(clause)

        explicit_from_to = re.search(
            r"\bfrom\s+(.+?)\s+(?:to|->|→)\s+(.+?)(?=$|,|\s+(?:with|when|using|by|and\s+tap|and\s+swipe)\b)",
            clause,
            re.IGNORECASE,
        )
        explicit_arrow = re.search(r"(.+?)\s*(?:->|→)\s*(.+)", clause)

        # Handle chained targets like "swipe left to Onboarding 3 and Onboarding 4"
        if action_kind == "swipe" and len(mentioned) >= 2:
            _flush_pending()
            has_from_prefix = bool(re.search(r"\bfrom\b", clause, re.IGNORECASE))
            if has_from_prefix:
                chain_screens = [sc for _, sc in mentioned]
            else:
                start_sc = inv.by_id.get(current_screen_id) if current_screen_id else None
                chain_screens = ([start_sc] if start_sc else []) + [sc for _, sc in mentioned]
            if len(chain_screens) >= 2:
                for i in range(len(chain_screens) - 1):
                    src_sc, dst_sc = chain_screens[i], chain_screens[i + 1]
                    _emit_transition(
                        src_sc=src_sc,
                        dst_sc=dst_sc,
                        action_kind="swipe",
                        gesture_dir=gesture_dir,
                        target_el_label=None,
                        conditions=[condition] if condition else [],
                        test_data=dict(test_data or {}),
                        source_clause=clause,
                    )
                    current_screen_id = dst_sc.id
                continue

        # Classify any screen mentions in this clause
        clause_src: Screen | None = None
        clause_dst: Screen | None = None
        if len(mentioned) >= 2:
            clause_src, clause_dst = mentioned[0][1], mentioned[-1][1]
        elif len(mentioned) == 1:
            only_sc = mentioned[0][1]
            before_txt = clause[: mentioned[0][0]]
            has_to_before = bool(
                re.search(
                    r"\b(?:to|open|opens|reach|reaches|navigate\s+to|go\s+to|shows?|lands?\s+on)\b",
                    before_txt,
                    re.IGNORECASE,
                )
            )
            has_from_before = bool(re.search(r"\b(?:from|on)\b", before_txt, re.IGNORECASE))
            if has_to_before and not has_from_before:
                clause_dst = only_sc
            elif has_from_before:
                clause_src = only_sc
            elif pending is not None and pending["src_sc"] is not None and pending["dst_sc"] is None:
                clause_dst = only_sc
            elif current_screen_id and current_screen_id != only_sc.id:
                clause_src = inv.by_id.get(current_screen_id)
                clause_dst = only_sc
            else:
                clause_src = only_sc
        else:
            if explicit_from_to:
                _flush_pending()
                s_try, s_rule, _ = inv.resolve_screen_phrase(explicit_from_to.group(1))
                d_try, d_rule, _ = inv.resolve_screen_phrase(explicit_from_to.group(2))
                if s_try is None:
                    errors.append(
                        f"Source screen '{explicit_from_to.group(1).strip()}' not found or ambiguous ({s_rule}) in imported Figma screens."
                    )
                    follow_ups.append(f"Which imported Figma screen matches '{explicit_from_to.group(1).strip()}'?")
                    continue
                if d_try is None:
                    errors.append(
                        f"Destination screen '{explicit_from_to.group(2).strip()}' not found or ambiguous ({d_rule}) in imported Figma screens."
                    )
                    follow_ups.append(f"Which imported Figma screen matches '{explicit_from_to.group(2).strip()}'?")
                    continue
                clause_src, clause_dst = s_try, d_try
            elif explicit_arrow:
                _flush_pending()
                s_try, s_rule, _ = inv.resolve_screen_phrase(explicit_arrow.group(1))
                d_try, d_rule, _ = inv.resolve_screen_phrase(explicit_arrow.group(2))
                if s_try is None or d_try is None:
                    errors.append(f"Could not resolve screens in '{clause}' against imported Figma inventory.")
                    follow_ups.append(f"Please specify exact imported screen names for '{clause}'.")
                    continue
                clause_src, clause_dst = s_try, d_try

        # Merge into incomplete pending transition when this clause continues the same step
        # (e.g. "From ON_03C, enter valid email." + "Tap the Login button." + "After successful auth, navigate to CR_01A.")
        can_merge = (
            pending is not None
            and (pending["action_kind"] is None or pending["dst_sc"] is None)
            and (clause_src is None or pending["src_sc"] is None or clause_src.id == pending["src_sc"].id)
            and not (pending["action_kind"] is not None and action_kind is not None and clause_dst is None)
        )
        if can_merge and pending is not None:
            if pending["src_sc"] is None and clause_src is not None:
                pending["src_sc"] = clause_src
            if pending["dst_sc"] is None and clause_dst is not None:
                pending["dst_sc"] = clause_dst
            if pending["action_kind"] is None and action_kind is not None:
                pending["action_kind"] = action_kind
                pending["gesture_dir"] = gesture_dir
                pending["target_el_label"] = target_el_label
            if condition:
                pending["conditions"].append(condition)
            if test_data:
                pending["test_data"].update(test_data)
            pending["clauses"].append(clause)
            if pending["src_sc"] is not None and pending["dst_sc"] is not None and pending["action_kind"] is not None:
                _flush_pending(allow_default_target=False)
            continue

        # Otherwise flush any prior pending transition and start a new one
        _flush_pending()
        eff_src = clause_src or (inv.by_id.get(current_screen_id) if current_screen_id else None)
        pending = {
            "src_sc": eff_src,
            "dst_sc": clause_dst,
            "action_kind": action_kind,
            "gesture_dir": gesture_dir,
            "target_el_label": target_el_label,
            "conditions": [condition] if condition else [],
            "test_data": dict(test_data or {}),
            "clauses": [clause],
        }
        if pending["src_sc"] is not None and pending["dst_sc"] is not None and pending["action_kind"] is not None:
            _flush_pending(allow_default_target=False)

    _flush_pending(allow_default_target=True)

    manual_only_count = sum(1 for t in transitions if t.get("manual_only"))
    return {
        "ok": len(transitions) > 0 and len(errors) == 0,
        "transitions": transitions,
        "errors": errors,
        "follow_up_questions": follow_ups,
        "manual_only_count": manual_only_count,
        "parser_source": "deterministic",
    }
