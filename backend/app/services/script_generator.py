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
import subprocess
import sys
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


def _is_non_interactive_trigger_label(label: str, *, trigger_type: str = "") -> bool:
    """Return True when a transition trigger describes an automatic, system, or validation response
    rather than a clickable UI control — such transitions must NOT demand a clickable Automation ID."""
    tt = (trigger_type or "").strip().upper()
    if tt in {"AFTER_TIMEOUT", "AUTO", "SYSTEM", "TIMER", "TIMEOUT", "ON_LOAD", "AUTOMATIC"}:
        return True
    text = re.sub(r"^prototype\s*[·:\-/]\s*", "", (label or "").strip(), flags=re.IGNORECASE).lower()
    if not text:
        return False
    # Error / validation / status message patterns (universal across apps, zero app-specific hardcoding)
    non_interactive_patterns = (
        r"\bnot tied to an account\b",
        r"\balready in use\b",
        r"\balready exists\b",
        r"\balready registered\b",
        r"\binvalid\b",
        r"\bincorrect\b",
        r"\bnot found\b",
        r"\bfailed to\b",
        r"\bunable to\b",
        r"\berror\b",
        r"\bvalidation\b",
        r"\bmust be\b",
        r"\brequired\b",
        r"\bauto[\s_-]?transition\b",
        r"\bafter timeout\b",
        r"\btimeout\b",
        r"\bsystem[\s_-]?(?:response|message|prompt|alert)\b",
        r"^all\s+fields?\s+filled$",
        r"^form\s+filled$",
        r"^fields?\s+entered$",
        r"^navigate$",
        r"^user\s+enters?\b",
    )
    return any(re.search(pat, text) for pat in non_interactive_patterns)


def _is_form_focus_trigger_label(label: str) -> bool:
    """Return True for generic field-focus prose like 'Tap form field' or 'Tap email field'."""
    text = re.sub(r"^prototype\s*[·:\-/]\s*", "", (label or "").strip(), flags=re.IGNORECASE).strip().lower()
    return bool(re.match(r"^(?:tap|click|focus|select)\s+(?:the\s+)?(?:[a-z]+\s+)?(?:form\s+)?field$", text))


def _resolve_form_focus_input_locator(candidates: list[Locator], label: str) -> Locator | None:
    """Map generic form-focus transition prose to an actual active input locator on the screen."""
    active = [
        loc for loc in candidates
        if (loc.provenance_status or "") not in {"superseded_by_figma", "superseded_by_sheet"}
        and (loc.verification_status or "") != "superseded"
    ]
    inputs = [
        loc for loc in active
        if "_input_" in (loc.element_key or "").lower()
        or "_input_" in (loc.value or "").lower()
        or "input" in (loc.figma_element_name or "").lower()
        or "field" in (loc.figma_element_name or "").lower()
    ]
    if not inputs:
        return None
    text = (label or "").strip().lower()
    for kw in ("email", "password", "phone", "username", "name"):
        if kw in text:
            hits = [loc for loc in inputs if kw in f"{loc.element_key or ''} {loc.value or ''} {loc.figma_element_name or ''}".lower()]
            if hits:
                return hits[0]
    return inputs[0]


def _find_alt_nav_trigger_locator(
    candidates: list[Locator],
    label: str,
    *,
    platform: str = "android",
) -> Locator | None:
    """Deterministically resolve an existing authoritative locator by Figma name, observed copy,
    or normalized key tokens when the exact trigger key wasn't attached directly.
    Supports slash-separated compound triggers with platform-aware filtering (e.g. skips iOS-only
    'Apple' on Android). Never fabricates a locator or XPath."""
    active = [
        loc for loc in candidates
        if (loc.provenance_status or "") not in {"superseded_by_figma", "superseded_by_sheet"}
        and (loc.verification_status or "") != "superseded"
    ]
    if _is_form_focus_trigger_label(label):
        return _resolve_form_focus_input_locator(active, label)
    raw_label = re.sub(r"^prototype\s*[·:\-/]\s*", "", (label or "").strip(), flags=re.IGNORECASE).strip()
    parts = [p.strip() for p in re.split(r"\s*/\s*", raw_label) if p.strip()]
    if (platform or "").strip().lower() == "android" and len(parts) > 1:
        android_parts = [p for p in parts if not re.search(r"\bapple\b", p, re.IGNORECASE)]
        if android_parts:
            parts = android_parts
    for part in parts:
        norm_tokens = re.sub(r"[^a-z0-9]+", " ", part.lower()).strip()
        if not norm_tokens or len(norm_tokens) < 2:
            continue
        exact_matches: list[Locator] = []
        for loc in active:
            fields = [
                (loc.element_key or ""),
                (loc.figma_element_name or ""),
                (loc.observed_content or ""),
            ]
            for raw in fields:
                cleaned = re.sub(r"[^a-z0-9]+", " ", raw.lower()).strip()
                if cleaned and cleaned == norm_tokens:
                    exact_matches.append(loc)
                    break
        if len(exact_matches) == 1:
            return exact_matches[0]
        # Token match on interactive controls for concise trigger names (e.g. 'Google', 'Privacy Policy')
        ptoks = {t for t in norm_tokens.split() if t not in {"tap", "click", "on", "the", "button", "link", "control"}}
        if ptoks:
            tok_hits = [
                loc for loc in active
                if ("_btn_" in (loc.value or "").lower() or "_link_" in (loc.value or "").lower() or "_tab_" in (loc.value or "").lower())
                and ptoks <= set(re.findall(r"[a-z0-9]+", f"{loc.value or ''} {loc.figma_element_name or ''}".lower()))
            ]
            if len(tok_hits) >= 1:
                return tok_hits[0]
    return None


def _domain_prefix_for_screen_locs(locs: list[Locator]) -> str | None:
    """Derive a universal flow/domain prefix (e.g. 'auth_signup', 'auth_login', 'auth_recovery') from
    a screen's own authoritative locator values without hardcoding any project-specific IDs."""
    counts: dict[str, int] = {}
    for loc in locs:
        val = (loc.value or "").strip().lower()
        parts = [p for p in val.split("_") if p]
        if len(parts) >= 3:
            pref = "_".join(parts[:2])
            counts[pref] = counts.get(pref, 0) + 1
    if not counts:
        return None
    best, cnt = max(counts.items(), key=lambda kv: kv[1])
    return best if cnt >= 2 else None


def _resolve_flow_error_locators(
    own_screen_locs: list[Locator],
    screen_locs_map: dict[int, list[Locator]],
) -> list[Locator]:
    """Return authoritative error/validation locators on the current screen, or on sibling
    error-state screens sharing the exact same flow locator prefix (never inventing locators)."""
    _err_re = re.compile(r"(error|invalid|validation|alert|warning)", re.IGNORECASE)
    own_errs = [
        c for c in own_screen_locs
        if (c.provenance_status or "") not in {"superseded_by_figma", "superseded_by_sheet"}
        and (c.verification_status or "") != "superseded"
        and _err_re.search(f"{c.element_key or ''} {c.figma_element_name or ''}")
    ]
    if own_errs:
        return own_errs
    pref = _domain_prefix_for_screen_locs(own_screen_locs)
    if not pref:
        return []
    seen_vals: set[str] = set()
    sibling_errs: list[Locator] = []
    for slist in screen_locs_map.values():
        for loc in slist:
            if (loc.provenance_status or "") in {"superseded_by_figma", "superseded_by_sheet"} or (loc.verification_status or "") == "superseded":
                continue
            val = (loc.value or "").strip()
            if not val or val in seen_vals:
                continue
            if val.lower().startswith(f"{pref}_") and _err_re.search(f"{loc.element_key or ''} {loc.figma_element_name or ''}"):
                seen_vals.add(val)
                sibling_errs.append(loc)
    return sibling_errs


def _validate_syntax(content: str) -> tuple[bool, str]:
    try:
        compile(content, "<generated script>", "exec", dont_inherit=True)
        return True, "OK"
    except SyntaxError as exc:
        return False, f"SyntaxError: {exc.msg} at line {exc.lineno}"


_HELPERS_CACHE: dict[str, Any] = {"sig": None, "source": EXTENDED_HELPERS_MODULE}


def _load_latest_helpers_module() -> str:
    """Read the canonical EXTENDED_HELPERS_MODULE from script_helpers_v2.py on disk if updated.

    Prevents long-running backend processes from overwriting newer script bundles with stale
    in-memory helper templates after updates.
    """
    src_path = Path(__file__).with_name("script_helpers_v2.py")
    try:
        st = src_path.stat()
        sig = (st.st_mtime_ns, st.st_size)
        if _HELPERS_CACHE["sig"] == sig and isinstance(_HELPERS_CACHE["source"], str):
            return _HELPERS_CACHE["source"]
        tree = ast.parse(src_path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and tgt.id == "EXTENDED_HELPERS_MODULE":
                        val = ast.literal_eval(node.value)
                        if isinstance(val, str) and val.strip():
                            _HELPERS_CACHE["sig"] = sig
                            _HELPERS_CACHE["source"] = val
                            return val
    except Exception:
        pass
    return EXTENDED_HELPERS_MODULE


def ensure_helpers(platform_root: Path) -> Path:
    helpers_dir = platform_root / "support"
    helpers_dir.mkdir(parents=True, exist_ok=True)
    path = helpers_dir / "helpers.py"
    canonical = _load_latest_helpers_module()
    existing = path.read_text(encoding="utf-8") if path.is_file() else None
    if existing != canonical:
        path.write_text(canonical, encoding="utf-8")
    init_path = helpers_dir / "__init__.py"
    if not init_path.exists():
        init_path.write_text("", encoding="utf-8")
    return path


def _extract_helper_signatures(helpers_source: str) -> dict[str, dict[str, Any]]:
    """Parse top-level functions and classes from support/helpers.py into callable signatures."""
    tree = ast.parse(helpers_source)
    symbols: dict[str, dict[str, Any]] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            pos_args = [a.arg for a in getattr(node.args, "posonlyargs", [])] + [a.arg for a in node.args.args]
            kwonly_args = [a.arg for a in getattr(node.args, "kwonlyargs", [])]
            num_defaults = len(node.args.defaults)
            min_pos = max(0, len(pos_args) - num_defaults)
            symbols[node.name] = {
                "kind": "function",
                "min_pos": min_pos,
                "max_pos": len(pos_args),
                "has_varargs": node.args.vararg is not None,
                "has_varkw": node.args.kwarg is not None,
                "kw_names": set(pos_args + kwonly_args),
            }
        elif isinstance(node, ast.ClassDef):
            init_min, init_max, init_kw, init_var, init_varkw = 0, 0, set(), False, False
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == "__init__":
                    p_args = [a.arg for a in getattr(item.args, "posonlyargs", [])] + [a.arg for a in item.args.args]
                    if p_args and p_args[0] == "self":
                        p_args = p_args[1:]
                    kw_only = [a.arg for a in getattr(item.args, "kwonlyargs", [])]
                    init_min = max(0, len(p_args) - len(item.args.defaults))
                    init_max = len(p_args)
                    init_kw = set(p_args + kw_only)
                    init_var = item.args.vararg is not None
                    init_varkw = item.args.kwarg is not None
                    break
            symbols[node.name] = {
                "kind": "class",
                "min_pos": init_min,
                "max_pos": init_max,
                "has_varargs": init_var,
                "has_varkw": init_varkw,
                "kw_names": init_kw,
            }
    return symbols


def _check_call_signature(fn_name: str, args: list[ast.expr], keywords: list[ast.keyword], sig: dict[str, Any]) -> str | None:
    if any(isinstance(a, ast.Starred) for a in args):
        return None
    has_kwargs = any(kw.arg is None for kw in keywords)
    explicit_kw = {kw.arg for kw in keywords if kw.arg is not None}
    n_pos = len(args)
    min_req = sig["min_pos"]
    # Named keyword arguments can satisfy positional parameters
    if not sig["has_varkw"]:
        unknown = sorted(k for k in explicit_kw if k not in sig["kw_names"])
        if unknown:
            return f"{fn_name}() received unexpected keyword argument(s): {', '.join(unknown)}"
    if n_pos + len(explicit_kw) < min_req and not has_kwargs:
        return f"{fn_name}() missing required argument(s) (got {n_pos} positional, needs >= {min_req})"
    if not sig["has_varargs"] and n_pos > sig["max_pos"]:
        return f"{fn_name}() passed {n_pos} positional args, accepts at most {sig['max_pos']}"
    return None


def validate_script_bundle_compatibility(
    platform_root: Path,
    script_paths: list[Path] | None = None,
    *,
    sync_helpers: bool = True,
    run_collect_only: bool = False,
    timeout_s: int = 90,
) -> dict[str, Any]:
    """Validate script imports, callable signatures, and optional pytest --collect-only compatibility."""
    if sync_helpers:
        helpers_path = ensure_helpers(platform_root)
    else:
        helpers_path = platform_root / "support" / "helpers.py"

    errors: list[dict[str, str]] = []
    if not helpers_path.is_file():
        errors.append({"script": str(helpers_path), "kind": "script_bundle_defect", "detail": "Missing support/helpers.py"})
        return {
            "ok": False,
            "checked_scripts": 0,
            "errors": errors,
            "collection_ok": False,
            "helper_version": None,
        }

    helpers_src = helpers_path.read_text(encoding="utf-8")
    ver_m = re.search(r'__HELPER_BUNDLE_VERSION__\s*=\s*["\']([^"\']+)["\']', helpers_src)
    helper_ver = ver_m.group(1) if ver_m else None
    try:
        signatures = _extract_helper_signatures(helpers_src)
    except SyntaxError as exc:
        errors.append({"script": str(helpers_path), "kind": "script_bundle_defect", "detail": f"SyntaxError in helpers.py: {exc}"})
        return {
            "ok": False,
            "checked_scripts": 0,
            "errors": errors,
            "collection_ok": False,
            "helper_version": helper_ver,
        }

    tests_dir = platform_root / "tests"
    targets = list(script_paths) if script_paths is not None else sorted(tests_dir.glob("test_*.py"))
    valid_targets: list[Path] = []
    for sp in targets:
        if not sp.is_file():
            errors.append({"script": str(sp), "kind": "script_bundle_defect", "detail": f"Script file not found: {sp}"})
            continue
        valid_targets.append(sp)
        try:
            tree = ast.parse(sp.read_text(encoding="utf-8"), filename=str(sp))
        except SyntaxError as exc:
            errors.append({"script": str(sp), "kind": "script_bundle_defect", "detail": f"SyntaxError: {exc.msg} at line {exc.lineno}"})
            continue

        imported_helpers: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.module == "support.helpers":
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        if alias.name not in signatures:
                            errors.append(
                                {
                                    "script": str(sp),
                                    "kind": "script_bundle_defect",
                                    "detail": f"ImportError: cannot import name '{alias.name}' from 'support.helpers'",
                                }
                            )
                        else:
                            imported_helpers[alias.asname or alias.name] = alias.name
                elif node.module and node.module.startswith("locators."):
                    rel_mod = platform_root.joinpath(*node.module.split(".")).with_suffix(".py")
                    if not rel_mod.is_file():
                        errors.append(
                            {
                                "script": str(sp),
                                "kind": "script_bundle_defect",
                                "detail": f"ModuleNotFoundError: No module named '{node.module}'",
                            }
                        )

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name) and node.func.id in imported_helpers:
                orig_name = imported_helpers[node.func.id]
                sig = signatures.get(orig_name)
                if sig:
                    msg = _check_call_signature(orig_name, node.args, node.keywords, sig)
                    if msg:
                        errors.append({"script": str(sp), "kind": "script_bundle_defect", "detail": msg})
            elif (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "check"
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Name)
                and node.args[1].id in imported_helpers
            ):
                orig_name = imported_helpers[node.args[1].id]
                sig = signatures.get(orig_name)
                if sig:
                    msg = _check_call_signature(orig_name, node.args[2:], node.keywords, sig)
                    if msg:
                        errors.append({"script": str(sp), "kind": "script_bundle_defect", "detail": msg})

    collection_ok = True
    collection_output_parts: list[str] = []
    if run_collect_only and valid_targets and not errors:
        eff_timeout = max(30, int(timeout_s))
        all_under_tests_dir = (
            tests_dir.is_dir()
            and len(valid_targets) >= 20
            and all(p.parent == tests_dir for p in valid_targets)
        )
        rel_args = []
        for p in valid_targets:
            try:
                rel_args.append(str(p.relative_to(platform_root)))
            except ValueError:
                rel_args.append(str(p))

        fast_ok = False
        if all_under_tests_dir:
            try:
                proc_fast = subprocess.run(
                    [sys.executable, "-m", "pytest", "--collect-only", "-q", "tests"],
                    cwd=str(platform_root),
                    capture_output=True,
                    text=True,
                    timeout=eff_timeout,
                    check=False,
                )
                fast_out = ((proc_fast.stdout or "") + "\n" + (proc_fast.stderr or "")).strip()
                if proc_fast.returncode == 0:
                    fast_ok = True
                    if fast_out:
                        collection_output_parts.append(fast_out)
            except subprocess.TimeoutExpired:
                pass

        if not fast_ok:
            chunk_size = 40
            chunks = [rel_args[idx : idx + chunk_size] for idx in range(0, len(rel_args), chunk_size)]
            for chunk in chunks:
                try:
                    proc = subprocess.run(
                        [sys.executable, "-m", "pytest", "--collect-only", "-q", *chunk],
                        cwd=str(platform_root),
                        capture_output=True,
                        text=True,
                        timeout=eff_timeout,
                        check=False,
                    )
                except subprocess.TimeoutExpired as exc:
                    collection_ok = False
                    errors.append(
                        {
                            "script": str(platform_root),
                            "kind": "script_bundle_defect",
                            "detail": f"pytest --collect-only timed out after {int(exc.timeout or eff_timeout)}s for {len(valid_targets)} script(s)",
                        }
                    )
                    break
                chunk_out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
                if chunk_out:
                    collection_output_parts.append(chunk_out)
                if proc.returncode != 0:
                    collection_ok = False
                    errors.append(
                        {
                            "script": str(platform_root),
                            "kind": "script_bundle_defect",
                            "detail": f"pytest --collect-only failed (exit={proc.returncode}): {chunk_out[-600:]}",
                        }
                    )
    collection_output = "\n".join(collection_output_parts).strip()

    return {
        "ok": len(errors) == 0 and collection_ok,
        "checked_scripts": len(valid_targets),
        "errors": errors,
        "collection_ok": collection_ok,
        "collection_output": collection_output[:1000] if collection_output else "",
        "helper_version": helper_ver,
    }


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
    """Return case + screen + project-referenced locators ordered by reliability (verified > mapped > figma).
    Uses a session-scoped bulk preload in ``db.info`` to avoid N+1 SQLite queries."""
    bulk_key = (int(project_id), str(platform or "android"))
    bulk_store: dict = db.info.setdefault("_locators_for_case_bulk", {})
    bulk = bulk_store.get(bulk_key)
    if bulk is None:
        tc_map = {
            t.case_id: t
            for t in db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all()
        }
        all_locs = list(
            db.scalars(
                select(Locator).where(Locator.project_id == project_id, Locator.platform == platform)
            ).all()
        )
        by_case: dict[str, list[Locator]] = {}
        by_screen: dict[int, list[Locator]] = {}
        by_key_map: dict[str, list[Locator]] = {}
        for l in all_locs:
            if l.case_id:
                by_case.setdefault(l.case_id, []).append(l)
            if l.screen_id is not None:
                by_screen.setdefault(l.screen_id, []).append(l)
            if l.element_key:
                by_key_map.setdefault(l.element_key, []).append(l)
        bulk = {"tc_map": tc_map, "by_case": by_case, "by_screen": by_screen, "by_key": by_key_map}
        bulk_store[bulk_key] = bulk

    tc = bulk["tc_map"].get(case_id)
    allowed_statuses = (
        {"verified", "mapped", "imported", "figma_extracted", "developer_provided", "unverified"}
        if allow_figma_extracted
        else {"verified", "mapped", "imported", "developer_provided"}
    )
    rows: list[Locator] = [l for l in bulk["by_case"].get(case_id, []) if (l.verification_status or "") in allowed_statuses]
    if tc and tc.screen_id is not None:
        rows.extend(l for l in bulk["by_screen"].get(tc.screen_id, []) if (l.verification_status or "") in allowed_statuses)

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
        for wk in wanted_keys:
            rows.extend(l for l in bulk["by_key"].get(wk, []) if (l.verification_status or "") in allowed_statuses)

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
    try:
        payload = json.loads(test_case.test_data or "{}")
        metadata = payload.get("metadata") if isinstance(payload, dict) else {}
        scenario_type = str((metadata or {}).get("scenario_type") or "").strip().lower()
    except (TypeError, json.JSONDecodeError):
        scenario_type = ""
    scenario_kinds = {
        "negative": "negative", "error_handling": "negative", "boundary": "boundary",
        "edge": "boundary", "permission": "permission", "recovery": "recovery",
        "hardware": "hardware",
    }
    if scenario_type in scenario_kinds:
        return scenario_kinds[scenario_type]
    t = (test_case.test_type or "").lower()
    if test_case.is_e2e_flow or "end-to-end" in t:
        return "e2e"
    if "navigat" in t:
        return "navigation"
    if "additional" in t:
        return "additional"
    if "negative" in t or "error" in t:
        return "negative"
    if t.strip() == "ui" or "screen verification" in t or "ui verification" in t:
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
    if _NAV_PATH_EXPECTED_MARK in expected_txt or re.search(r"^\s*Navigation:\s*$", steps_txt, re.IGNORECASE | re.MULTILINE):
        # NAV-PATH-001 path steps are compiled via run_navigation_path; parse only the case's own Execution actions.
        m_exec = re.search(r"^\s*Execution:\s*$", steps_txt, re.IGNORECASE | re.MULTILINE)
        steps_txt = steps_txt[m_exec.end():] if m_exec else ""
        if _NAV_PATH_EXPECTED_MARK in expected_txt and "\n\nTest results:\n" in expected_txt:
            expected_txt = expected_txt.split("\n\nTest results:\n", 1)[1]
    steps_line_set = {
        re.sub(r"^\s*\d+[\.\)]\s*", "", rl).strip()
        for rl in steps_txt.splitlines()
        if rl.strip()
    }
    text_items: list[tuple[bool, str]] = [
        (True, rl) for rl in steps_txt.splitlines()
    ] + [
        (False, rl) for rl in expected_txt.splitlines()
    ]
    for is_step_line, raw_line in text_items:
        line = re.sub(r"^\s*\d+[\.\)]\s*", "", raw_line).strip()
        if not line or line.lower() in {"navigation:", "execution:"}:
            continue
        if line.startswith(("[SoftAssert/", "[TC-SEQ-001]")):
            continue
        if line.lower().startswith("confirm screen "):
            continue
        if re.match(
            r"^(?:Navigate from launch|Reach and verify|Wait for and verify|All applicable locator-supported)\b",
            line,
            re.IGNORECASE,
        ):
            continue
        if _UNSUPPORTED_STEP_RE.search(line):
            unsupported.append(line)
            continue
        # Strip quoted screen titles before checking action verbs so '... Email Input ...' never emits enter_text.
        line_no_quotes = re.sub(r"['\"][^'\"]*['\"]", "", line)
        low = line.lower()
        low_unquoted = line_no_quotes.lower()
        matched_loc = next(
            (
                l
                for l in locators
                if (l.element_key and l.element_key.lower() in low)
                or (l.value and len(l.value) > 3 and l.value.lower() in low)
            ),
            None,
        )
        if matched_loc is None:
            exact_label_matches = [
                l
                for l in locators
                if (
                    l.observed_content
                    and len(l.observed_content.strip()) >= 3
                    and re.search(rf"\b{re.escape(l.observed_content.strip().lower())}\b", low)
                )
                or (
                    l.figma_element_name
                    and len(l.figma_element_name.strip()) >= 3
                    and re.search(rf"\b{re.escape(l.figma_element_name.strip().lower())}\b", low)
                )
            ]
            if len(exact_label_matches) == 1:
                matched_loc = exact_label_matches[0]
        if is_step_line and any(w in low_unquoted for w in ("enter ", "type ", "input ", "fill ")):
            if matched_loc:
                m_quote = re.search(r"['\"]([^'\"]+)['\"]", line)
                actions.append(
                    {"kind": "type", "locator_key": matched_loc.element_key, "sample": m_quote.group(1) if m_quote else "test_value"}
                )
        elif is_step_line and any(w in low_unquoted for w in ("tap ", "click ", "press ", "select ")):
            if "back" in low_unquoted and not matched_loc:
                actions.append({"kind": "back"})
            elif matched_loc:
                actions.append({"kind": "tap", "locator_key": matched_loc.element_key})
        elif is_step_line and any(w in low_unquoted for w in ("swipe", "scroll")):
            direction = re.search(r"\b(?:swipe|scroll)\s+(left|right|up|down)\b", low_unquoted)
            if direction:
                actions.append({"kind": "swipe", "direction": direction.group(1)})
            elif low_unquoted.startswith(("swipe", "scroll")):
                unsupported.append(line)
        elif is_step_line and any(w in low_unquoted for w in ("toggle", "switch", "check ")):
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
    titles = [l for l in locs if "title" in (l.element_key or "") and not (l.element_key or "").endswith(("_root", "_screen", "_page"))]
    tabs_btns = [
        l for l in locs
        if l not in titles
        and not (l.element_key or "").endswith(("_root", "_screen", "_page"))
        and any(tok in (l.element_key or "") for tok in ("_tab_", "_btn_", "_heading", "_label"))
    ]
    roots = [l for l in locs if (l.element_key or "").endswith("_root")]
    containers = [l for l in locs if (l.element_key or "").endswith(("_screen", "_page")) and not (l.element_key or "").endswith("_root")]
    ordered: list[Locator] = []
    seen_ids: set[int] = set()
    for l in [*titles, *tabs_btns[:2], *roots, *containers, *locs[:2]]:
        if id(l) not in seen_ids:
            seen_ids.add(id(l))
            ordered.append(l)
    pick = ordered[:4] if ordered else locs[:4]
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
    approved_validation_rows: list[QAClarification] | None = None,
    screen_id_by_code: dict[str, int] | None = None,
    platform: str = "android",
) -> tuple[str, dict[str, Any]]:
    """Compile a test case into real executable Appium Python code + structured semantic audit."""
    structured = parse_structured_test_data(case) or {}
    by_key = {(l.element_key or "").strip(): l for l in locators if l.element_key}
    screen_locs_map = screen_locs_by_id or {}
    own_screen_locs = screen_locs_map.get(case.screen_id, []) if case.screen_id is not None else locators
    validation_oracles_used: list[dict[str, Any]] = []
    excluded_ui_elements: list[dict[str, Any]] = []
    _all_active_by_val: dict[str, list[Locator]] = {}
    if approved_validation_rows:
        for _slist in screen_locs_map.values():
            for _l in _slist:
                if (
                    (_l.provenance_status or "") not in {"superseded_by_figma", "superseded_by_sheet"}
                    and (_l.verification_status or "") != "superseded"
                    and (_l.value or "").strip()
                ):
                    _all_active_by_val.setdefault((_l.value or "").strip().lower(), []).append(_l)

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
    if nav_status == "not_applicable":
        from app.services.portal_platform import platform_scope_export_label
        plat_info = (nav_gate or {}).get("platform_applicability") or {}
        scope_lbl = platform_scope_export_label(plat_info.get("screen_scope") or [])
        skip_msg = f"PLATFORM_MISMATCH: Case {case.case_id} is scoped to {scope_lbl} and not applicable on {platform}"
        content = "\n".join(
            [
                '"""Platform-scoped Appium Python test stub generated by Mobile Automation Portal.',
                f"Case ID: {case.case_id}",
                f"Title: {case.title or ''}",
                f"Type: {case.test_type or kind}",
                f"Platform Scope: {scope_lbl} (not applicable on {platform})",
                '"""',
                "from __future__ import annotations",
                "",
                "import pytest",
                "",
                f"CASE_ID = {case.case_id!r}",
                "",
                "",
                f"@pytest.mark.{kind}",
                f"def test_{_safe_name(case.case_id)}():",
                f"    pytest.skip({skip_msg!r})",
                "",
            ]
        )
        semantic = {
            "compiler_version": "3",
            "script_kind": kind,
            "action_count": 0,
            "assertion_count": 0,
            "locator_count": len(locators),
            "missing_locators": [],
            "manual_checks": [],
            "excluded_ui_elements": [],
            "coverage_status": "platform_not_applicable",
            "platform_not_applicable": True,
            "platform_scope": plat_info.get("screen_scope") or [],
            "partially_automatable": False,
            "automation_classification": "Not Applicable",
            "blocked": False,
            "blocked_reasons": [],
            "design_time_ready": False,
            "requires_runtime_verification": False,
            "nav_path": {"rule": "NAV-PATH-001", "status": "not_applicable", "step_count": 0, "reasons": []},
            "tc_seq": {"rule": "TC-SEQ-001", "status": "not_applicable", "reasons": []},
        }
        return content, semantic

    nav_path: list[dict[str, Any]] = []
    if nav_status == "complete":
        nav_path = list(((nav_gate or {}).get("validation") or {}).get("expected_path_steps") or [])
        nav_struct = []
        for st in nav_path:
            if st.get("kind") in {"verify_screen", "sync_target"} and not st.get("anchors") and not st.get("is_transient"):
                v_sid = st.get("screen_id")
                v_pool = screen_locs_map.get(v_sid, []) if v_sid is not None else []
                verified_anchors = [
                    [l.strategy, l.value, l.element_key]
                    for l in v_pool
                    if (l.provenance_status or "") not in {"superseded_by_figma", "superseded_by_sheet"}
                    and (l.verification_status or "") in {"verified", "device_captured_approved", "figma_extracted", "developer_provided"}
                ]
                if verified_anchors:
                    st["anchors"] = verified_anchors[:3]
                # Intermediate navigation screens are synchronized by approved actions and
                # minimum waits. Missing optional anchors do not block the case objective.
            if st.get("requires_test_data"):
                blocked_reasons.append(f"NAV-PATH-001: path step needs QA-provided test data ({st.get('condition')})")
            if st.get("kind") == "condition_prerequisite":
                cond_lbl = st.get("condition") or st.get("trigger_name") or "uncontrolled condition"
                fixture_ref = str(st.get("fixture_ref") or "").strip()
                if fixture_ref:
                    blocked_reasons.append(
                        f"NAV-PATH-001: Controlled failure fixture '{fixture_ref}' required for '{cond_lbl}' "
                        f"(approved QA); unavailable — retain as blocked missing fixture"
                    )
                else:
                    blocked_reasons.append(
                        f"NAV-PATH-001: Uncontrolled prerequisite condition '{cond_lbl}' requires approved fixture or fault injection"
                    )
            if st.get("kind") == "tap" and not st.get("figma_locator_found"):
                trig_label = st.get("trigger_name") or st.get("locator_key") or "navigation control"
                trig_type = str(st.get("trigger_type") or "")
                if _is_non_interactive_trigger_label(trig_label, trigger_type=trig_type):
                    blocked_reasons.append(
                        f"NAV-PATH-001: Condition/validation outcome '{trig_label}' cannot execute as a tap step"
                    )
                else:
                    src_sid = st.get("screen_id") or st.get("source_screen_id")
                    cand_pool = list(screen_locs_map.get(src_sid, []) if src_sid is not None else locators)
                    # For platform-aware compound triggers (e.g. 'Google / Facebook / Apple' on Android), also search sibling pool
                    if " / " in str(trig_label) or _is_form_focus_trigger_label(str(trig_label)):
                        for sl in screen_locs_map.values():
                            if sl is not cand_pool:
                                cand_pool.extend(sl)
                    alt_loc = _find_alt_nav_trigger_locator(cand_pool, str(trig_label), platform=platform)
                    if alt_loc is not None:
                        st["figma_locator_found"] = True
                        st["strategy"] = alt_loc.strategy
                        st["value"] = alt_loc.value
                        st["locator_key"] = alt_loc.element_key
                    else:
                        blocked_reasons.append(
                            f"NAV-PATH-001: Figma trigger '{trig_label}' has no Automation ID in Figma"
                        )
    elif nav_status == "not_applicable":
        pass  # Platform N/A — do not treat as QA-blocked navigation.
    elif nav_status == "blocked_by_qa":
        blocked_reasons.append(f"NAV-PATH-001: {(nav_gate or {}).get('reasons', ['navigation blocked'])[0]}")
    elif nav_status == "incomplete":
        blocked_reasons.append("NAV-PATH-001: complete the documented launch path before execution")
    seq_status = (seq_gate or {}).get("status")
    seq_val = (seq_gate or {}).get("validation") or {}
    seq_elements = list(seq_val.get("element_verification") or [])
    seq_excluded = list(seq_val.get("excluded_elements") or [])
    seq_extracted_total = int(seq_val.get("element_extracted_total") or (len(seq_elements) + len(seq_excluded)))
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
    if not raw_actions and parsed_actions and kind != "screen_verification":
        raw_actions = parsed_actions
    if not raw_assertions and parsed_assertions:
        raw_assertions = parsed_assertions

    # Pre-resolve approved QA validation oracles BEFORE emitting actions so disabled-control
    # oracles (e.g. QA-1748/1749/1750) suppress tapping the disabled submit button, and
    # field-only validation cases never emit unnecessary Submit taps.
    pre_resolved_oracles: dict[int, dict[str, Any]] = {}
    pre_whitespace_disabled_oracle: dict[str, Any] | None = None
    if approved_validation_rows:
        from app.services.validation_oracles import find_approved_validation_oracle, flow_group_for_case

        for _idx_a, _asrt_a in enumerate(raw_assertions):
            if not isinstance(_asrt_a, dict):
                continue
            _ak_a = str(_asrt_a.get("kind") or "").strip().lower()
            _lkey_a = str(_asrt_a.get("locator_key") or _asrt_a.get("element_key") or "").strip()
            _part_a = str(_asrt_a.get("expected_partition") or _asrt_a.get("partition") or _ak_a).strip()
            _fg_a = flow_group_for_case(
                locator_key=_lkey_a,
                screen_locs=own_screen_locs or locators,
                module=case.module,
            )
            if _ak_a in {"validation_error_displayed", "boundary_rejected"}:
                _or_a = find_approved_validation_oracle(
                    approved_rows=approved_validation_rows,
                    case_id=case.case_id,
                    partition=_part_a,
                    flow_group=_fg_a,
                    own_screen_locs=own_screen_locs or locators,
                    all_active_by_value=_all_active_by_val,
                )
                if _or_a is not None:
                    pre_resolved_oracles[_idx_a] = _or_a
            elif _ak_a == "edge_behavior_verified" and "whitespace" in _part_a.lower():
                _or_ws = find_approved_validation_oracle(
                    approved_rows=approved_validation_rows,
                    case_id=case.case_id,
                    partition=_part_a,
                    flow_group=_fg_a,
                    own_screen_locs=own_screen_locs or locators,
                    all_active_by_value=_all_active_by_val,
                )
                if _or_ws is not None:
                    pre_resolved_oracles[_idx_a] = _or_ws
                else:
                    _or_empty = find_approved_validation_oracle(
                        approved_rows=approved_validation_rows,
                        case_id=case.case_id,
                        partition="empty_required_field",
                        flow_group=_fg_a,
                        own_screen_locs=own_screen_locs or locators,
                        all_active_by_value=_all_active_by_val,
                    )
                    if _or_empty is not None and _or_empty.get("kind") == "disabled_control":
                        pre_whitespace_disabled_oracle = _or_empty
                        pre_resolved_oracles[_idx_a] = _or_empty

    has_disabled_oracle = any(
        o.get("kind") == "disabled_control" for o in pre_resolved_oracles.values()
    )
    meta_td = structured.get("metadata") if isinstance(structured.get("metadata"), dict) else {}
    val_kind = str(meta_td.get("validation_kind") or "").lower()
    is_field_only_validation = (
        not has_disabled_oracle
        and (
            val_kind in {"valid_input", "edge_edge_special_chars"}
            or (
                (case.test_type or "").strip().lower() == "field validation"
                and bool(raw_assertions)
                and all(
                    str(a.get("kind") or "").lower()
                    in {"input_accepted", "boundary_accepted", "no_validation_error", "no_crash_or_unexpected_nav", "edge_behavior_verified"}
                    for a in raw_assertions
                    if isinstance(a, dict)
                )
                and "whitespace" not in val_kind
            )
        )
    )
    suppress_submit_tap = has_disabled_oracle or is_field_only_validation

    body_lines: list[str] = []
    action_count = 0
    assertion_count = 0
    inline_assertion_indices: set[int] = set()

    def _is_submit_action_dict(act: dict[str, Any]) -> bool:
        if str(act.get("kind") or "").strip().lower() != "tap":
            return False
        lk = str(act.get("locator_key") or act.get("automation_id") or "").lower()
        lbl = str(act.get("label") or "").lower()
        return any(tok in lk for tok in ("btn_submit", "btn_send_email", "_submit")) or lbl in {"submit", "sign up", "log in", "send recovery email", "send email"}

    effective_actions: list[dict[str, Any]] = [
        act for act in raw_actions
        if isinstance(act, dict) and not (suppress_submit_tap and _is_submit_action_dict(act))
    ]
    has_submit_tap = any(_is_submit_action_dict(a) for a in effective_actions)
    entered_input_keys: set[str] = {
        str(a.get("locator_key") or a.get("element_key") or "").strip()
        for a in effective_actions
        if str(a.get("kind") or "").strip().lower() in {"type", "input", "enter", "fill"}
    }
    sibling_inputs_emitted = False
    _preflight_extra_fixtures: list[str] = []

    def _emit_missing_sibling_inputs() -> None:
        nonlocal sibling_inputs_emitted, action_count
        if sibling_inputs_emitted or not has_submit_tap:
            return
        sibling_inputs_emitted = True
        screen_inputs = [
            l for l in (own_screen_locs or [])
            if "_input_" in (l.element_key or "").lower()
            and (l.element_key or "").strip() not in entered_input_keys
            and (l.provenance_status or "") not in {"superseded_by_figma", "superseded_by_sheet"}
        ]
        for sloc in screen_inputs:
            skey = (sloc.element_key or "").lower()
            if "email" in skey:
                if "signup" in skey or "register" in skey:
                    fref = "FIXTURE_SIGNUP_EMAIL"
                else:
                    fref = "FIXTURE_VALID_EMAIL"
                if fref not in _preflight_extra_fixtures:
                    _preflight_extra_fixtures.append(fref)
                if fref == "FIXTURE_SIGNUP_EMAIL":
                    body_lines.append(
                        f"    _sib_email = resolve_signup_email(driver)"
                    )
                    body_lines.append(
                        f"    enter_text(driver, {sloc.strategy!r}, {sloc.value!r}, _sib_email, label={sloc.element_key!r})"
                    )
                else:
                    body_lines.append(
                        f"    _sib_email = os.getenv('FIXTURE_VALID_EMAIL') or os.getenv('FIXTURE_EXISTING_EMAIL')"
                    )
                    body_lines.append(
                        f"    if _sib_email is None: pytest.skip('Missing approved fixture env var FIXTURE_VALID_EMAIL')"
                    )
                    body_lines.append(
                        f"    enter_text(driver, {sloc.strategy!r}, {sloc.value!r}, _sib_email, label={sloc.element_key!r})"
                    )
            elif "password" in skey or "pass" in skey:
                fref = "FIXTURE_VALID_PASSWORD"
                if fref not in _preflight_extra_fixtures:
                    _preflight_extra_fixtures.append(fref)
                body_lines.append(f"    _sib_pw = os.getenv('FIXTURE_VALID_PASSWORD')")
                body_lines.append(
                    f"    if _sib_pw is None: pytest.skip('Missing approved fixture env var FIXTURE_VALID_PASSWORD')"
                )
                body_lines.append(
                    f"    enter_text(driver, {sloc.strategy!r}, {sloc.value!r}, _sib_pw, label={sloc.element_key!r})"
                )
            elif "name" in skey:
                body_lines.append(
                    f"    enter_text(driver, {sloc.strategy!r}, {sloc.value!r}, 'QA Test User', label={sloc.element_key!r})"
                )
            else:
                body_lines.append(
                    f"    enter_text(driver, {sloc.strategy!r}, {sloc.value!r}, 'ValidInput123', label={sloc.element_key!r})"
                )
            entered_input_keys.add(sloc.element_key or "")
            action_count += 1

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
    did_enter_text = False
    def _emit_after_action_assertions(action_index: int) -> None:
        """Emit objective assertions immediately after their referenced action."""
        nonlocal assertion_count
        for assertion_index, assertion in enumerate(raw_assertions):
            if not isinstance(assertion, dict):
                continue
            if str(assertion.get("phase") or "").strip().lower() != "after_action":
                continue
            try:
                target_index = int(assertion.get("after_action_index"))
            except (TypeError, ValueError):
                continue
            if target_index != action_index:
                continue
            kind = str(assertion.get("kind") or "").strip().lower()
            key = str(assertion.get("locator_key") or assertion.get("element_key") or "").strip()
            locator = _resolve_locator(by_key, key)
            if locator is None:
                missing_locators.append(key or f"after-action {kind} locator")
                inline_assertion_indices.add(assertion_index)
                continue
            if kind == "password_masked":
                body_lines.append(
                    f"    assert_password_masked(driver, {locator.strategy!r}, {locator.value!r}, "
                    f"expected={bool(assertion.get('expected'))!r}, label={locator.element_key!r})"
                )
            elif kind in {"visible", "error_visible"}:
                body_lines.append(
                    f"    assert_visible(driver, {locator.strategy!r}, {locator.value!r}, label={locator.element_key!r})"
                )
            elif kind in {"not_visible", "hidden"}:
                body_lines.append(
                    f"    assert_not_visible(driver, {locator.strategy!r}, {locator.value!r}, label={locator.element_key!r})"
                )
            elif kind in {"enabled", "editable"}:
                body_lines.append(
                    f"    assert_enabled(driver, {locator.strategy!r}, {locator.value!r}, label={locator.element_key!r})"
                )
            elif kind in {"disabled", "visible_and_disabled", "disabled_control"}:
                if kind == "visible_and_disabled":
                    body_lines.append(
                        f"    assert_visible(driver, {locator.strategy!r}, {locator.value!r}, label={locator.element_key!r})"
                    )
                body_lines.append(
                    f"    assert_disabled(driver, {locator.strategy!r}, {locator.value!r}, label={locator.element_key!r})"
                )
            else:
                unsupported_steps.append(f"Unsupported after-action assertion kind '{kind}'")
                inline_assertion_indices.add(assertion_index)
                continue
            assertion_count += 1
            inline_assertion_indices.add(assertion_index)

    for action_index, act in enumerate(effective_actions, start=1):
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
                if _is_non_interactive_trigger_label(clean_tr, trigger_type=tr_type):
                    body_lines.append(
                        f"    # Non-interactive transition/validation response: {clean_tr} -> {dst_code}"
                    )
                    if dst_anchors:
                        body_lines.append(f"    assert_screen_loaded(driver, {dst_anchors!r}, label={dst_code!r})")
                        assertion_count += 1
                    manual_checks.append(
                        f"non_interactive_transition: Confirm '{clean_tr}' triggers transition to '{dst_code}'"
                    )
                else:
                    alt_loc = _find_alt_nav_trigger_locator(cand_locs, clean_tr)
                    if alt_loc is not None:
                        body_lines.append(f"    # Figma transition (resolved alt label match): {clean_tr} -> {dst_code}")
                        body_lines.append(
                            f"    tap(driver, {alt_loc.strategy!r}, {alt_loc.value!r}, label={alt_loc.element_key!r})"
                        )
                        action_count += 1
                        if dst_anchors:
                            body_lines.append(f"    assert_screen_loaded(driver, {dst_anchors!r}, label={dst_code!r})")
                            assertion_count += 1
                    else:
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
            if _is_submit_action_dict(act):
                _emit_missing_sibling_inputs()
                if did_enter_text or entered_input_keys:
                    body_lines.append("    hide_keyboard(driver)")
                    did_enter_text = False
                for assertion_index, pre_assertion in enumerate(raw_assertions):
                    if not isinstance(pre_assertion, dict) or str(pre_assertion.get("phase") or "").lower() != "before_submit":
                        continue
                    before_key = str(pre_assertion.get("before_action_locator_key") or pre_assertion.get("locator_key") or "").strip()
                    action_key = str(act.get("locator_key") or act.get("automation_id") or "").strip()
                    if before_key and before_key != action_key:
                        continue
                    assertion_kind = str(pre_assertion.get("kind") or "").strip().lower()
                    assertion_key = str(pre_assertion.get("locator_key") or before_key).strip()
                    assertion_locator = _resolve_locator(by_key, assertion_key)
                    if assertion_locator is None:
                        missing_locators.append(assertion_key or "pre-submit assertion locator")
                        inline_assertion_indices.add(assertion_index)
                        continue
                    if assertion_kind == "enabled":
                        body_lines.append(
                            f"    assert_enabled(driver, {assertion_locator.strategy!r}, {assertion_locator.value!r}, label={assertion_locator.element_key!r})"
                        )
                    elif assertion_kind == "visible":
                        body_lines.append(
                            f"    assert_visible(driver, {assertion_locator.strategy!r}, {assertion_locator.value!r}, label={assertion_locator.element_key!r})"
                        )
                    elif assertion_kind == "visible_and_enabled":
                        body_lines.append(
                            f"    assert_visible(driver, {assertion_locator.strategy!r}, {assertion_locator.value!r}, label={assertion_locator.element_key!r})"
                        )
                        body_lines.append(
                            f"    assert_enabled(driver, {assertion_locator.strategy!r}, {assertion_locator.value!r}, label={assertion_locator.element_key!r})"
                        )
                    elif assertion_kind in {"input_accepted", "boundary_accepted"}:
                        body_lines.append(
                            f"    assert_enabled(driver, {assertion_locator.strategy!r}, {assertion_locator.value!r}, label={assertion_locator.element_key!r})"
                        )
                        error_locs = _resolve_flow_error_locators(own_screen_locs or locators, screen_locs_map)
                        for error_locator in error_locs[:3]:
                            body_lines.append(
                                f"    assert_not_visible(driver, {error_locator.strategy!r}, {error_locator.value!r}, label={error_locator.element_key!r})"
                            )
                    else:
                        unsupported_steps.append(
                            f"Unsupported before-submit assertion kind '{assertion_kind}'"
                        )
                    if assertion_kind in {"enabled", "visible", "visible_and_enabled", "input_accepted", "boundary_accepted"}:
                        assertion_count += 1
                    inline_assertion_indices.add(assertion_index)
            body_lines.append(
                f"    tap(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
            )
            action_count += 1
            _emit_after_action_assertions(action_index)
        elif akind in {"type", "input", "enter", "fill"}:
            data_obj = act.get("data") if isinstance(act.get("data"), dict) else {}
            sample_val = act.get("sample")
            if sample_val is None and "value" in data_obj:
                sample_val = data_obj.get("value")
            if sample_val is None and data_obj.get("fixture_ref"):
                fref = str(data_obj["fixture_ref"])
                if fref == "FIXTURE_SIGNUP_EMAIL":
                    body_lines.append(
                        "    _fixture_val = resolve_signup_email(driver)"
                    )
                else:
                    body_lines.append(
                        f"    _fixture_val = os.getenv({fref!r})"
                    )
                    body_lines.append(
                        f"    if _fixture_val is None: pytest.skip('Missing approved fixture env var {fref}')"
                    )
                body_lines.append(
                    f"    enter_text(driver, {loc.strategy!r}, {loc.value!r}, _fixture_val, label={loc.element_key!r})"
                )
                did_enter_text = True
                action_count += 1
                continue
            if sample_val is None:
                unsupported_steps.append(f"Missing approved input value for '{lkey}'")
                continue
            sample = str(sample_val)
            # Normalize legacy '+' subaddressed email example (rejected by apps forbidding '+')
            # and avoid static email collisions on Positive Sign Up objectives.
            lkey_low = (loc.element_key or "").lower()
            if sample == "qa.user+valid@example.com":
                if ("signup" in lkey_low or "register" in lkey_low) and str(case.test_type or "").lower() == "positive":
                    if "FIXTURE_SIGNUP_EMAIL" not in _preflight_extra_fixtures:
                        _preflight_extra_fixtures.append("FIXTURE_SIGNUP_EMAIL")
                    body_lines.append(
                        "    _valid_email = resolve_signup_email(driver)"
                    )
                    body_lines.append(
                        f"    enter_text(driver, {loc.strategy!r}, {loc.value!r}, _valid_email, label={loc.element_key!r})"
                    )
                else:
                    if "FIXTURE_VALID_EMAIL" not in _preflight_extra_fixtures:
                        _preflight_extra_fixtures.append("FIXTURE_VALID_EMAIL")
                    body_lines.append(
                        "    _valid_email = os.getenv('FIXTURE_VALID_EMAIL') or 'qa.user.valid@example.com'"
                    )
                    body_lines.append(
                        f"    enter_text(driver, {loc.strategy!r}, {loc.value!r}, _valid_email, label={loc.element_key!r})"
                    )
                did_enter_text = True
                action_count += 1
                continue
            body_lines.append(
                f"    enter_text(driver, {loc.strategy!r}, {loc.value!r}, {sample!r}, label={loc.element_key!r})"
            )
            did_enter_text = True
            action_count += 1
        elif akind == "toggle":
            body_lines.append(
                f"    toggle_control(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
            )
            action_count += 1
            _emit_after_action_assertions(action_index)
        elif akind == "select":
            opt = act.get("option_text")
            body_lines.append(
                f"    select_option(driver, {loc.strategy!r}, {loc.value!r}, option_text={opt!r}, label={loc.element_key!r})"
            )
            action_count += 1
            _emit_after_action_assertions(action_index)
        else:
            unsupported_steps.append(f"Unsupported action kind '{akind}' on '{lkey}'")

    if did_enter_text:
        body_lines.append("    hide_keyboard(driver)")
        did_enter_text = False

    for assertion_index, pre_assertion in enumerate(raw_assertions):
        if (
            isinstance(pre_assertion, dict)
            and str(pre_assertion.get("phase") or "").lower() == "before_submit"
            and assertion_index not in inline_assertion_indices
        ):
            unsupported_steps.append(
                f"Pre-submit assertion '{pre_assertion.get('kind')}' has no matching executable submit action"
            )
            inline_assertion_indices.add(assertion_index)
        elif (
            isinstance(pre_assertion, dict)
            and str(pre_assertion.get("phase") or "").lower() == "after_action"
            and assertion_index not in inline_assertion_indices
        ):
            unsupported_steps.append(
                f"After-action assertion '{pre_assertion.get('kind')}' has no matching executable action"
            )
            inline_assertion_indices.add(assertion_index)

    # 3. Assertions phase (real Appium assertions)
    fixture_data = structured.get("case_specific_test_data") or {}
    bindings, binding_issues = _legacy_assertion_bindings(
        raw_assertions, screen_elements or [], own_screen_locs,
        fixture_data.get("expected_validation_message") if isinstance(fixture_data, dict) else None,
    )
    for index, asrt in enumerate(raw_assertions):
        if not isinstance(asrt, dict):
            continue
        if index in inline_assertion_indices:
            continue
        askind = str(asrt.get("kind") or "").strip().lower()
        if askind == "keyboard_visible":
            body_lines.append("    assert_keyboard_shown(driver)")
            assertion_count += 1
            continue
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
        if askind == "handle_os_permission_popup":
            body_lines.append(
                f"    handle_os_permission_dialog_if_present(driver, timeout_s=4.0, label={str(asrt.get('before_screen') or 'post_submit')!r})"
            )
            assertion_count += 1
            continue
        if askind in {"hyperlink_opened", "hyperlink_open_success", "destination_opened"}:
            body_lines.append(
                f"    assert_hyperlink_destination_opened(driver, timeout=12, label={str(asrt.get('label') or asrt.get('screen_code') or case.case_id)!r})"
            )
            assertion_count += 1
            continue
        if askind == "screen_visible":
            # QA-approved hyperlink-open cases verify page-open success without destination IDs.
            dest_policy = str(
                (structured.get("metadata") or {}).get("destination_verification")
                or structured.get("destination_verification")
                or ""
            ).strip().casefold()
            if dest_policy in {"hyperlink_open_success", "hyperlink_opened", "no_target_screen_ids", "link_opens_page"}:
                body_lines.append(
                    f"    assert_hyperlink_destination_opened(driver, timeout=12, label={str(asrt.get('screen_code') or case.case_id)!r})"
                )
                assertion_count += 1
                continue
            screen_code = asrt.get("screen_code")
            code_map = screen_id_by_code or {}
            base_code = str(screen_code or "").split("__")[0]
            destination_id = (
                transition_destinations.get(screen_code)
                or code_map.get(str(screen_code or ""))
                or (code_map.get(base_code) if base_code else None)
            )
            if destination_id is None and assertion_count > 0:
                # Target screen identity is already verified by run_navigation_path + element assertions
                continue
            dest_locs = screen_locs_map.get(destination_id, []) if destination_id is not None else (own_screen_locs or locators)
            anchors = _anchors_for_screen_locs(dest_locs)
            is_home_dest = (
                bool(asrt.get("handle_os_permissions"))
                or bool((structured.get("metadata") or {}).get("permission_handling_required"))
                or str(screen_code or "").upper().startswith("CR_01")
                or any(str(getattr(l, "value", "") or getattr(l, "element_key", "")).startswith("home_") for l in dest_locs)
            )
            if anchors:
                if is_home_dest and destination_id is not None and destination_id != case.screen_id:
                    body_lines.append(
                        f"    handle_os_permission_dialog_if_present(driver, timeout_s=4.0, label={str(screen_code or case.case_id)!r})"
                    )
                body_lines.append(
                    f"    assert_screen_loaded(driver, {anchors!r}, label={str(asrt.get('screen_code') or case.scenario or case.case_id)!r})"
                )
                assertion_count += 1
            else:
                # Screen codes are not Automation IDs. Arrival is covered by NAV-PATH sync_target
                # when anchors are absent; do not invent Pending Dev ID from the screen_code token.
                unsupported_steps.append(
                    f"optional informational: no approved screen-anchor locators for {screen_code or 'target screen'}"
                )
            continue
        if askind in {"no_unintended_navigation", "stays_on_screen", "no_crash_or_unexpected_nav"}:
            anchors = [(l.strategy, l.value, l.element_key) for l in (own_screen_locs or locators)[:3]]
            if anchors:
                body_lines.append(
                    "    # TC-GEN-UNIV-003: verify BOTH active Appium session health AND source screen stability"
                )
                body_lines.append(
                    "    assert getattr(driver, 'session_id', None), 'Appium session terminated unexpectedly (possible crash)'"
                )
                body_lines.append(
                    f"    assert_no_unintended_navigation(driver, {anchors!r}, expected_screen_label={str(asrt.get('screen_name') or asrt.get('screen_code') or case.scenario or case.case_id)!r})"
                )
                assertion_count += 1
            else:
                missing_locators.append(str(asrt.get("screen_code") or "source_screen_anchor"))
            continue
        if askind in {
            "input_accepted",
            "boundary_accepted",
            "no_validation_error",
            "validation_error_displayed",
            "boundary_rejected",
            "edge_behavior_verified",
        }:
            expected_copy = str(asrt.get("expected_copy") or "").strip()
            lkey_b = str(asrt.get("locator_key") or asrt.get("element_key") or "").strip()
            loc_b = _resolve_locator(by_key, lkey_b) if lkey_b else None
            # Auto-resolve authoritative error/validation locators on the same screen or sibling flow error screens (TC-GEN-UNIV-003)
            error_locs = _resolve_flow_error_locators(own_screen_locs or locators, screen_locs_map)
            if askind in {"validation_error_displayed", "boundary_rejected"}:
                # Consult approved QA validation oracles FIRST so explicit QA decisions
                # (e.g. disabled_control on empty required fields) are never overridden by heuristics.
                _oracle = pre_resolved_oracles.get(index)
                if _oracle is None and approved_validation_rows:
                    from app.services.validation_oracles import find_approved_validation_oracle, flow_group_for_case

                    _part_raw = str(asrt.get("expected_partition") or asrt.get("partition") or askind).strip()
                    _fg = flow_group_for_case(
                        locator_key=lkey_b,
                        screen_locs=own_screen_locs or locators,
                        module=case.module,
                    )
                    _oracle = find_approved_validation_oracle(
                        approved_rows=approved_validation_rows,
                        case_id=case.case_id,
                        partition=_part_raw,
                        flow_group=_fg,
                        own_screen_locs=own_screen_locs or locators,
                        all_active_by_value=_all_active_by_val,
                    )
                if _oracle is not None:
                    _oloc = _oracle.get("locator")
                    _okey = _oracle.get("question_key")
                    _oid = _oracle.get("clarification_id")
                    validation_oracles_used.append({
                        "clarification_id": _oid,
                        "question_key": _okey,
                        "kind": _oracle["kind"],
                        "locator_value": _oracle.get("locator_value"),
                        "expected_copy": _oracle.get("expected_copy") or None,
                    })
                    if _oracle["kind"] == "disabled_control" and _oloc is not None:
                        body_lines.append(
                            f"    # Approved QA oracle QA-{_oid} ({_okey}): control stays disabled"
                        )
                        body_lines.append(
                            f"    assert_disabled(driver, {_oloc.strategy!r}, {_oloc.value!r}, label={_oloc.element_key!r})"
                        )
                        assertion_count += 1
                        continue
                    if _oracle["kind"] == "error_locator" and _oloc is not None:
                        _ocopy = str(_oracle.get("expected_copy") or "").strip()
                        body_lines.append(
                            f"    # Approved QA oracle QA-{_oid} ({_okey}): expected validation error locator"
                        )
                        if _ocopy:
                            body_lines.append(
                                f"    assert_text_contains(driver, {_oloc.strategy!r}, {_oloc.value!r}, {_ocopy!r}, label={_oloc.element_key!r})"
                            )
                        else:
                            body_lines.append(
                                f"    assert_visible(driver, {_oloc.strategy!r}, {_oloc.value!r}, label={_oloc.element_key!r})"
                            )
                        assertion_count += 1
                        continue
                    if _oracle["kind"] == "stay_no_error":
                        body_lines.append(
                            f"    # Approved QA oracle QA-{_oid} ({_okey}): remain on screen with no error text"
                        )
                        for _eloc in error_locs[:2]:
                            body_lines.append(
                                f"    assert_not_visible(driver, {_eloc.strategy!r}, {_eloc.value!r}, label={_eloc.element_key!r})"
                            )
                        assertion_count += 1
                        continue
                part_low = str(asrt.get("expected_partition") or asrt.get("partition") or "").lower()
                target_err = loc_b if (loc_b and loc_b in error_locs) else None
                if target_err is None and error_locs:
                    if len(error_locs) == 1:
                        target_err = error_locs[0]
                    elif part_low in {"missing_at_and_domain", "invalid_email", "malformed_email"}:
                        target_err = next((e for e in error_locs if "invalid_email" in (e.value or "").lower()), None)
                    elif part_low in {"approved_invalid_credential", "invalid_credentials", "wrong_password"}:
                        target_err = next((e for e in error_locs if "invalid_credentials" in (e.value or "").lower() or "wrong" in (e.figma_element_name or "").lower()), None)
                    if target_err is None and ("password" in part_low or "password" in lkey_b.lower()):
                        target_err = next((e for e in error_locs if "password" in (e.value or "").lower()), None)
                resolved_copy = expected_copy or (str(target_err.observed_content or "").strip() if target_err else "")
                if target_err and resolved_copy:
                    body_lines.append(
                        f"    assert_text_contains(driver, {target_err.strategy!r}, {target_err.value!r}, {resolved_copy!r}, label={target_err.element_key!r})"
                    )
                    assertion_count += 1
                    continue
                if target_err:
                    body_lines.append(
                        f"    assert_visible(driver, {target_err.strategy!r}, {target_err.value!r}, label={target_err.element_key!r})"
                    )
                    assertion_count += 1
                    continue
            elif askind == "no_validation_error":
                if error_locs:
                    for eloc in error_locs[:3]:
                        body_lines.append(
                            f"    assert_not_visible(driver, {eloc.strategy!r}, {eloc.value!r}, label={eloc.element_key!r})"
                        )
                        assertion_count += 1
                    continue
            elif askind in {"input_accepted", "boundary_accepted"}:
                if loc_b:
                    body_lines.append(
                        f"    assert_enabled(driver, {loc_b.strategy!r}, {loc_b.value!r}, label={loc_b.element_key!r})"
                    )
                    assertion_count += 1
                    for eloc in error_locs[:2]:
                        body_lines.append(
                            f"    assert_not_visible(driver, {eloc.strategy!r}, {eloc.value!r}, label={eloc.element_key!r})"
                        )
                        assertion_count += 1
                    continue
            elif askind == "edge_behavior_verified":
                part_edge = str(asrt.get("expected_partition") or asrt.get("partition") or "").lower()
                # Never assert Figma placeholder text (loc_b.observed_content) as entered input value!
                if expected_copy and loc_b:
                    body_lines.append(
                        f"    assert_text_contains(driver, {loc_b.strategy!r}, {loc_b.value!r}, {expected_copy!r}, label={loc_b.element_key!r})"
                    )
                    assertion_count += 1
                    continue
                if "whitespace" in part_edge:
                    _ws_oracle = pre_resolved_oracles.get(index) or pre_whitespace_disabled_oracle
                    if _ws_oracle is not None and _ws_oracle.get("kind") == "disabled_control" and _ws_oracle.get("locator") is not None:
                        _oloc = _ws_oracle["locator"]
                        _okey = _ws_oracle.get("question_key")
                        _oid = _ws_oracle.get("clarification_id")
                        validation_oracles_used.append({
                            "clarification_id": _oid,
                            "question_key": _okey,
                            "kind": "disabled_control",
                            "locator_value": _ws_oracle.get("locator_value"),
                            "expected_copy": None,
                        })
                        body_lines.append(
                            f"    # Approved QA oracle QA-{_oid} ({_okey}): whitespace-only blank input keeps submit disabled"
                        )
                        body_lines.append(
                            f"    assert_disabled(driver, {_oloc.strategy!r}, {_oloc.value!r}, label={_oloc.element_key!r})"
                        )
                        if loc_b:
                            body_lines.append(
                                f"    assert_visible(driver, {loc_b.strategy!r}, {loc_b.value!r}, label={loc_b.element_key!r})"
                            )
                        assertion_count += 1
                        continue
                    field_tokens = [
                        tok for tok in ("email", "password", "phone", "name")
                        if tok in lkey_b.lower()
                    ]
                    target_err = None
                    if field_tokens:
                        target_err = next(
                            (e for e in error_locs if any(ft in (e.value or "").lower() for ft in field_tokens)),
                            None,
                        )
                    elif len(error_locs) == 1:
                        target_err = error_locs[0]
                    if target_err:
                        resolved_err = str(target_err.observed_content or "").strip()
                        if resolved_err:
                            body_lines.append(
                                f"    assert_text_contains(driver, {target_err.strategy!r}, {target_err.value!r}, {resolved_err!r}, label={target_err.element_key!r})"
                            )
                        else:
                            body_lines.append(
                                f"    assert_visible(driver, {target_err.strategy!r}, {target_err.value!r}, label={target_err.element_key!r})"
                            )
                        assertion_count += 1
                        continue
                    if loc_b:
                        # Input control remains visible/active and placeholder stays uncorrupted (hint != text) while staying on screen
                        body_lines.append(
                            f"    assert_visible(driver, {loc_b.strategy!r}, {loc_b.value!r}, label={loc_b.element_key!r})"
                        )
                        assertion_count += 1
                        continue
                if loc_b and ("punctuation" in part_edge or "special" in part_edge or "unicode" in part_edge):
                    body_lines.append(
                        f"    assert_enabled(driver, {loc_b.strategy!r}, {loc_b.value!r}, label={loc_b.element_key!r})"
                    )
                    assertion_count += 1
                    for eloc in error_locs[:2]:
                        body_lines.append(
                            f"    assert_not_visible(driver, {eloc.strategy!r}, {eloc.value!r}, label={eloc.element_key!r})"
                        )
                        assertion_count += 1
                    continue
            # Fail closed: NEVER silently skip or emit a false-pass assertion without concrete evidence!
            part = asrt.get("expected_partition") or asrt.get("partition") or askind
            unsupported_steps.append(
                f"Behavioral assertion '{askind}' ({part}) requires approved expected oracle/validation message locator for automated execution"
            )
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
            is_ui_partial = (
                kind == "screen_verification"
                or asrt.get("method") in {"appium_or_manual", "manual_missing_locator", "visual"}
            )
            if is_ui_partial:
                # RULE 1 & RULE 2: ordinary UI verification elements without a valid locator
                # must NOT block the script, generate manual verification comments, or trigger SKIP.
                # Track them separately as informational coverage metadata only.
                excluded_ui_elements.append({
                    "target": target,
                    "kind": askind,
                    "figma_node_id": asrt.get("figma_node_id"),
                    "reason": "no_valid_locator",
                })
            else:
                # RULE 5: critical action / functional / validation locators still fail closed!
                missing_locators.append(target)
            continue
        if askind in {"visible", "error_visible"}:
            body_lines.append(
                f"    assert_visible(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
            )
            assertion_count += 1
        elif askind == "focused":
            body_lines.append(
                f"    assert_focused(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
            )
            assertion_count += 1
        elif askind == "password_masked":
            body_lines.append(
                f"    assert_password_masked(driver, {loc.strategy!r}, {loc.value!r}, expected={bool(asrt.get('expected'))!r}, label={loc.element_key!r})"
            )
            assertion_count += 1
        elif askind in {"visible_and_disabled", "disabled", "disabled_control"}:
            if askind == "visible_and_disabled":
                body_lines.append(
                    f"    assert_visible(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
                )
            body_lines.append(
                f"    assert_disabled(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
            )
            assertion_count += 1
        elif askind == "visible_and_enabled":
            body_lines.append(
                f"    assert_visible(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
            )
            body_lines.append(
                f"    assert_enabled(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
            )
            assertion_count += 1
        elif askind == "input_state":
            body_lines.append(
                f"    assert_visible(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
            )
            body_lines.append(
                f"    assert_enabled(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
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
        elif askind == "input_placeholder":
            expected_copy = str(asrt.get("expected_copy") or loc.observed_content or "").strip()
            if expected_copy:
                body_lines.append(
                    f"    assert_input_placeholder(driver, {loc.strategy!r}, {loc.value!r}, {expected_copy!r}, label={loc.element_key!r})"
                )
            else:
                body_lines.append(
                    f"    assert_visible(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
                )
            assertion_count += 1
        elif askind in {"text", "text_contains", "validation_message"}:
            expected_copy = str(asrt.get("expected_copy") or loc.observed_content or "").strip()
            if expected_copy:
                el_type = str(asrt.get("element_type") or "").strip().lower()
                is_input_el = el_type in {"input", "textfield", "text_field", "edittext", "search"} or "_input_" in (loc.element_key or "").lower()
                if is_input_el and askind == "text" and kind == "screen_verification":
                    fn = "assert_input_placeholder"
                else:
                    fn = "assert_text_equals" if (kind == "screen_verification" and askind == "text") else "assert_text_contains"
                body_lines.append(
                    f"    {fn}(driver, {loc.strategy!r}, {loc.value!r}, {expected_copy!r}, label={loc.element_key!r})"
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

    # UI Verification (RULE 1/2/4): use SoftAssertionCollector ONLY over eligible locator-supported elements.
    # Non-UI cases verify ONLY their actual functional/validation/transition objective.
    if kind == "screen_verification":
        if assertion_count == 0 and own_screen_locs and seq_elements:
            eligible_vals = {str(m.get("value") or "") for m in seq_elements if m.get("value")}
            for loc in own_screen_locs:
                if eligible_vals and loc.value not in eligible_vals:
                    continue
                if loc.observed_content:
                    body_lines.append(
                        f"    assert_text_contains(driver, {loc.strategy!r}, {loc.value!r}, {loc.observed_content!r}, label={loc.element_key!r})"
                    )
                else:
                    body_lines.append(
                        f"    assert_visible(driver, {loc.strategy!r}, {loc.value!r}, label={loc.element_key!r})"
                    )
                assertion_count += 1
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
        body_lines.extend(element_lines)
        assertion_count += len(element_lines)
        # Wrap UI verification assertions in SoftAssertionCollector so one failure doesn't abort siblings.
        if body_lines:
            wrapped: list[str] = [
                f"    collector = SoftAssertionCollector(screen_name={str(case.scenario or case.title or case.case_id)!r}, case_id=CASE_ID)"
            ]
            for idx_b, bl in enumerate(body_lines):
                stripped = bl.strip()
                m_call = re.match(r"^(assert_visible|assert_enabled|assert_input_placeholder|assert_text_contains|assert_text_equals)\((.+)\)$", stripped)
                if m_call:
                    fn_name, arg_str = m_call.group(1), m_call.group(2)
                    m_lbl = re.search(r"label=('[^']*'|\"[^\"]*\")", arg_str)
                    el_key_expr = m_lbl.group(1) if m_lbl else repr(f"el_{idx_b + 1}")
                    clean_args = re.sub(r",\s*label=(?:'[^']*'|\"[^\"]*\")", "", arg_str).strip()
                    wrapped.append(
                        f"    collector.check({el_key_expr}, {fn_name}, {clean_args}, label={el_key_expr})"
                    )
                else:
                    wrapped.append(bl)
            wrapped.append("    collector.finalize()")
            body_lines = wrapped

    # Check required_keys coverage
    for rk in required_keys:
        if not _resolve_locator(by_key, str(rk)):
            missing_locators.append(str(rk))
    missing_locators = sorted(set(missing_locators))
    unsupported_steps = list(dict.fromkeys(unsupported_steps))

    if not locators and action_count == 0 and assertion_count == 0 and not nav_path:
        blocked_reasons.append("No repository locators available for this case")
    # Optional notes must not block independently supported executable assertions.
    blocking_unsupported = [
        step for step in unsupported_steps
        if not re.search(r"\boptional\b|\bvisual-only\b|\binformational\b", str(step), re.I)
    ]
    if blocking_unsupported:
        blocked_reasons.append(f"{len(blocking_unsupported)} unsupported/manual step(s): {blocking_unsupported[0]}")
    if missing_locators:
        # Native keyboard visibility is driver-level and must never require a fabricated locator key.
        # Optional/runtime/status-chrome keys are informational (UI-LOC-001) — never hard blockers.
        from app.services.automation_eligibility import _key_is_non_mandatory_locator_gap

        missing_locators = [
            m for m in missing_locators
            if "keyboard_visible" not in str(m).casefold()
            and "native keyboard" not in str(m).casefold()
            and not _key_is_non_mandatory_locator_gap(m)
        ]
    if missing_locators:
        blocked_reasons.append(f"Required Automation ID missing or unresolved: {', '.join(missing_locators)}")

    real_blockers = [r for r in blocked_reasons if r != "No repository locators available for this case"]
    no_ui_coverage = (
        kind == "screen_verification"
        and not seq_elements
        and action_count == 0
        and assertion_count == 0
    )
    if no_ui_coverage:
        # RULE 2: Never generate an empty passing UI verification test when 0 eligible UI elements exist.
        # Keep genuine NAV-PATH-001 / TC-SEQ-001 blockers first when present.
        blocked_reasons = [
            r for r in blocked_reasons if r != "No repository locators available for this case"
        ]
        blocked_reasons.append(
            "No automated UI verification coverage is available (0 applicable elements with valid Figma or approved developer-provided locators)"
        )
    elif (
        kind in {"functional", "negative", "boundary"}
        and assertion_count == 0
        and not real_blockers
        and not nav_path
    ):
        blocked_reasons.append(
            "No executable functional/outcome assertions could be compiled from steps (missing approved oracle or assertion locator)"
        )
    elif kind == "navigation" and action_count == 0 and assertion_count == 0 and not nav_path:
        blocked_reasons.append("No executable Appium actions or assertions could be compiled from steps")

    blocked_reasons = list(dict.fromkeys(blocked_reasons))
    is_blocked = bool(blocked_reasons)

    # Assemble clean Appium Python pytest file
    helper_imports = (
        "from support.helpers import (\n"
        "    SoftAssertionCollector,\n"
        "    assert_disabled,\n"
        "    assert_enabled,\n"
        "    assert_focused,\n"
        "    assert_input_placeholder,\n"
        "    assert_keyboard_shown,\n"
        "    assert_no_unintended_navigation,\n"
        "    assert_not_visible,\n"
        "    assert_hyperlink_destination_opened,\n"
        "    assert_password_masked,\n"
        "    assert_screen_loaded,\n"
        "    assert_text_contains,\n"
        "    assert_text_equals,\n"
        "    assert_transient_captured,\n"
        "    assert_visible,\n"
        "    configure_android_locator_settings,\n"
        "    enter_text,\n"
        "    handle_os_permission_dialog_if_present,\n"
        "    hide_keyboard,\n"
        "    launch_app,\n"
        "    press_back,\n"
        "    resolve_signup_email,\n"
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

    # RULE 3: strip intermediate NAV-PATH-001 verification block from script EXPECTED comment
    _raw_expected = case.expected_result or ""
    if _NAV_PATH_EXPECTED_MARK in _raw_expected and "\n\nTest results:\n" in _raw_expected:
        _clean_expected = _raw_expected.split("\n\nTest results:\n", 1)[1].strip()
    else:
        _clean_expected = _raw_expected

    # Deduplicate identical non-comment assertion lines (keeps order clean without double asserts)
    _seen_body_asserts: set[str] = set()
    _deduped_body: list[str] = []
    for _bl in body_lines:
        _stripped = _bl.strip()
        if _stripped.startswith(("assert_", "collector.check(")):
            if _stripped in _seen_body_asserts:
                continue
            _seen_body_asserts.add(_stripped)
        _deduped_body.append(_bl)
    body_lines = _deduped_body

    _preflight_fixtures: list[str] = []
    for _act in effective_actions:
        if isinstance(_act, dict):
            _d = _act.get("data") if isinstance(_act.get("data"), dict) else {}
            if _d.get("fixture_ref") and str(_d["fixture_ref"]) not in _preflight_fixtures:
                _preflight_fixtures.append(str(_d["fixture_ref"]))
    for _nst in nav_path:
        if isinstance(_nst, dict):
            if _nst.get("fixture_ref") and str(_nst["fixture_ref"]) not in _preflight_fixtures:
                _preflight_fixtures.append(str(_nst["fixture_ref"]))
            for _fld in _nst.get("input_fields") or []:
                if isinstance(_fld, dict) and _fld.get("fixture_ref") and str(_fld["fixture_ref"]) not in _preflight_fixtures:
                    _preflight_fixtures.append(str(_fld["fixture_ref"]))
    for _xf in _preflight_extra_fixtures:
        if _xf not in _preflight_fixtures and _xf not in {"FIXTURE_SIGNUP_EMAIL", "FIXTURE_VALID_EMAIL"}:
            _preflight_fixtures.append(_xf)
    _preflight_fixtures = [f for f in _preflight_fixtures if f != "FIXTURE_SIGNUP_EMAIL"]

    _needs_os = bool(_preflight_fixtures) or any("os.getenv(" in bl or "os.environ" in bl for bl in body_lines)
    _std_imports = ["import os", "import pytest"] if _needs_os else ["import pytest"]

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
        *_std_imports,
        "",
        helper_imports,
        "",
        f"CASE_ID = {case.case_id!r}",
        f"EXPECTED = {_clean_expected!r}",
    ]
    exec_path: list[dict[str, Any]] = []
    if nav_path:
        exec_path = [
            {k: v for k, v in st.items() if k not in {"text", "expected", "figma_locator_found"}} for st in nav_path
        ]
        lines.append("# NAV-PATH-001 launch-to-target transition path")
        lines.append(f"NAV_PATH = {exec_path!r}")
    if seq_elements or seq_excluded:
        dev_els = sum(1 for m in seq_elements if m.get("automation") == "developer_locator")
        located_els = len(seq_elements)
        lines.append(
            f"# UI verification coverage (UI-LOC-001): {located_els} locator-supported element(s) to verify "
            f"({located_els - dev_els} Figma, {dev_els} developer-provided); "
            f"{len(seq_excluded)} elements excluded without locators (informational)"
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
        for _fref in _preflight_fixtures:
            lines.append(f"    if not os.getenv({_fref!r}):")
            lines.append(f"        pytest.skip('Missing approved fixture env var {_fref}')")
        _is_dedicated_transient = bool(
            exec_path
            and isinstance(exec_path[-1], dict)
            and exec_path[-1].get("kind") in {"verify_screen", "sync_target"}
            and exec_path[-1].get("is_transient")
        )
        _objective_text = f"{case.title or ''} {case.scenario or ''}"
        _is_permission_objective = bool(
            re.search(
                r"\b(deny|denied|don'?t\s+allow|do\s+not\s+allow|reject|refuse|without\s+granting|permission\s+denied|decline)\b",
                _objective_text,
                re.IGNORECASE,
            )
            or re.search(
                r"\b(verify|validate|test).{0,50}\b(notification|permissions?)\s+(prompt|dialog|popup|denial)\b",
                _objective_text,
                re.IGNORECASE,
            )
            or re.search(r"\bpermission\s+(denial|denied|negative|validation)\b", _objective_text, re.IGNORECASE)
        )
        if nav_path:
            _nav_kwargs: list[str] = []
            if _is_dedicated_transient:
                _nav_kwargs.append("dedicated_objective=True")
            if _is_permission_objective:
                _nav_kwargs.append("handle_os_permissions=False")
            _nav_arg_str = f", {', '.join(_nav_kwargs)}" if _nav_kwargs else ""
            lines.append(f"    run_navigation_path(driver, NAV_PATH{_nav_arg_str})")
        else:
            lines.append("    launch_app(driver)")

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
        last_verify = exec_path[-1] if exec_path and exec_path[-1].get("kind") in {"verify_screen", "sync_target"} else None
        if last_verify and last_verify.get("is_transient") and last_verify.get("anchors"):
            transient_vals = {str(a[1]) for a in last_verify["anchors"] if len(a) >= 2}
            first_anchor = last_verify["anchors"][0]
            rewritten_body: list[str] = []
            for bl in body_lines:
                if "collector.check(" in bl and "assert_visible," in bl and any(repr(v) in bl for v in transient_vals):
                    rewritten_body.append(bl.replace("assert_visible,", "assert_transient_captured,", 1))
                elif bl.lstrip().startswith("assert_visible(") and any(repr(v) in bl for v in transient_vals):
                    rewritten_body.append(bl.replace("assert_visible(", "assert_transient_captured(", 1))
                elif bl.lstrip().startswith("assert_screen_loaded(") and any(repr(v) in bl for v in transient_vals):
                    if "is_transient=" not in bl and bl.rstrip().endswith(")"):
                        rewritten_body.append(f"{bl.rstrip()[:-1]}, is_transient=True)")
                    else:
                        rewritten_body.append(bl)
                else:
                    rewritten_body.append(bl)
            lines.extend(rewritten_body)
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
        lines.extend(_comment_block("Expected", _clean_expected))
    lines.append("")

    has_auto = action_count > 0 or assertion_count > 0
    is_partial = bool(manual_checks and has_auto)
    if is_blocked:
        auto_class = "Blocked"
    elif is_partial:
        auto_class = "Partially Automatable"
    elif manual_checks and not has_auto:
        auto_class = "Manual Only"
    else:
        auto_class = "Automatable"

    semantic = {
        "compiler_version": "3",
        "script_kind": kind,
        "action_count": action_count,
        "assertion_count": assertion_count,
        "locator_count": len(locators),
        "missing_locators": missing_locators,
        "manual_checks": manual_checks,
        "excluded_ui_elements": excluded_ui_elements,
        "coverage_status": "no_automated_ui_coverage" if no_ui_coverage else ("design_ready" if not is_blocked else "blocked"),
        "partially_automatable": is_partial,
        "automation_classification": auto_class,
        "locator_reconciliation": locator_reconciliation,
        "editable_field_approval": editable_approval,
        "validation_oracles_used": validation_oracles_used,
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
            "element_extracted_total": seq_extracted_total,
            "element_total": len(seq_elements),
            "elements_excluded_without_locator": len(seq_excluded),
            "element_assertions": assertion_count if kind == "screen_verification" else 0,
            "elements_blocked_for_automation": 0,
            "excluded_elements": [
                {"element_id": m.get("element_id"), "figma_element_name": m.get("figma_element_name"),
                 "figma_node_id": m.get("figma_node_id"), "note": m.get("note")}
                for m in seq_excluded
            ],
        },
    }
    return "\n".join(lines), semantic


def _write_pytest_ini(platform_root: Path) -> None:
    (platform_root / "pytest.ini").write_text(
        "[pytest]\n"
        "testpaths = tests\n"
        "pythonpath = .\n"
        "markers =\n"
        "    candidate: automatable test script candidate\n"
        "    partial: partially automatable test script\n"
        "    blocked: blocked until locator or flow clarification\n"
        "    screen_verification: consolidated screen UI verification\n"
        "    functional: functional/transition/validation scenario\n"
        "    e2e: end-to-end journey\n"
        "    navigation: navigation behavior\n"
        "    negative: negative behavior\n"
        "    boundary: boundary values\n"
        "    regression: regression coverage\n"
        "    smoke: runtime infrastructure smoke test\n",
        encoding="utf-8",
    )


def _write_conftest(platform_root: Path) -> None:
    _write_pytest_ini(platform_root)
    (platform_root / "conftest.py").write_text(
        '''import os
import subprocess
import pytest
from appium import webdriver
from appium.options.android import UiAutomator2Options
from appium.options.ios import XCUITestOptions

try:
    from appium.webdriver.appium_connection import AppiumConnection
    from selenium.webdriver.remote.client_config import ClientConfig
except Exception:  # pragma: no cover - fallback for older clients
    AppiumConnection = None
    ClientConfig = None


def _cleanup_android_uiautomation(udid: str | None, sys_port: str | None) -> None:
    """Device-scoped cleanup of stale UiAutomator2 instrumentation and forwarded port."""
    if not udid:
        return
    adb_bin = os.getenv("MAP_ADB_PATH") or os.getenv("ADB_PATH") or "adb"
    for pkg in ("io.appium.uiautomator2.server", "io.appium.uiautomator2.server.test"):
        try:
            subprocess.run([adb_bin, "-s", udid, "shell", "am", "force-stop", pkg], capture_output=True, timeout=6, check=False)
        except Exception:
            pass
    if sys_port:
        try:
            subprocess.run([adb_bin, "-s", udid, "forward", "--remove", f"tcp:{int(sys_port)}"], capture_output=True, timeout=5, check=False)
        except Exception:
            pass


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
    parser.addoption("--derived-data-path", action="store", default=os.getenv("MAP_DERIVED_DATA_PATH"))


@pytest.fixture(scope="session")
def driver(request):
    platform = request.config.getoption("--platform")
    appium_url = request.config.getoption("--appium-url")
    udid = request.config.getoption("--udid")
    sys_port = request.config.getoption("--system-port") if platform == "android" else None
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
        if sys_port:
            try:
                options.set_capability("appium:systemPort", int(sys_port))
            except ValueError:
                pass
        # Clean-state & Android 15/16 UiAutomator2 stability settings (never hides init failures):
        options.set_capability("appium:autoLaunch", False)
        options.set_capability("appium:forceAppLaunch", False)
        options.set_capability("appium:noReset", True)
        options.set_capability("appium:autoGrantPermissions", True)
        options.set_capability("appium:newCommandTimeout", 180)
        options.set_capability("appium:uiautomator2ServerLaunchTimeout", 90000)
        options.set_capability("appium:uiautomator2ServerInstallTimeout", 90000)
        options.set_capability("appium:uiautomator2ServerReadTimeout", 60000)
        options.set_capability("appium:adbExecTimeout", 45000)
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
        derived_data = request.config.getoption("--derived-data-path")
        if bundle:
            options.set_capability("appium:bundleId", bundle)
        if app:
            options.set_capability("appium:app", app)
        if wda_port:
            try:
                options.set_capability("appium:wdaLocalPort", int(wda_port))
            except ValueError:
                pass
        if derived_data:
            options.set_capability("appium:derivedDataPath", str(derived_data))
        options.set_capability("appium:autoLaunch", False)
        # XCUITest resets app data for the default clean-state run. Preserve state
        # only when the QA-authorized adapter explicitly sets the environment flag.
        options.set_capability("appium:noReset", os.getenv("MAP_PRESERVE_APP_STATE") == "1")
        options.set_capability("appium:newCommandTimeout", 180)

    drv = None
    try:
        if AppiumConnection is not None and ClientConfig is not None:
            conn = AppiumConnection(client_config=ClientConfig(remote_server_addr=appium_url))
            drv = webdriver.Remote(conn, options=options)
        else:
            drv = webdriver.Remote(appium_url, options=options)
    except Exception:
        if platform == "android":
            _cleanup_android_uiautomation(udid, sys_port)
        raise

    if platform == "android":
        try:
            drv.update_settings({"disableIdLocatorAutocompletion": True})
            setattr(drv, "_map_android_locator_settings_applied", True)
        except Exception:
            pass
    try:
        yield drv
    finally:
        try:
            if drv is not None:
                drv.quit()
        except Exception:
            pass
        if platform == "android":
            _cleanup_android_uiautomation(udid, sys_port)
''',
        encoding="utf-8",
    )


def generate_script_for_case(
    db: Session,
    case: TestCase,
    platform: str = "android",
    *,
    use_page_object_layout: bool = False,
    _batch_cache: dict[str, Any] | None = None,
) -> GeneratedScript:
    cache = _batch_cache
    project = (cache.get("project") if cache else None) or db.get(Project, case.project_id)
    assert project is not None
    platform_root = project_platform_dir(project, platform)
    # Deduplicate strictly per (project_id, case_id, platform).
    if cache is not None and "existing_by_case" in cache:
        existing_rows = list(cache["existing_by_case"].get(case.case_id) or [])
    else:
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
    if cache is None or not cache.get("helpers_ready"):
        ensure_helpers(platform_root)
        if cache is not None:
            cache["helpers_ready"] = True
    locators = _locators_for_case(db, project.id, case.case_id, platform)
    if use_page_object_layout:
        if cache is None or not cache.get("framework_ready"):
            ensure_framework_layout(platform_root)
            if cache is not None:
                cache["framework_ready"] = True
        if locators:
            _emit_locator_module(platform_root, case, locators)
    checks = _element_checks_for_case(db, project.id, case.case_id) if cache is None else list(cache["checks_by_case"].get(case.case_id) or [])
    kind = _script_kind(case)
    from app.services.navigation_completeness import build_nav_path_context, nav_path_status_for_case
    from app.services.test_case_sequence import build_sequence_context, sequence_status_for_case
    from app.models import NavFlow
    from app.services.validation_oracles import load_approved_validation_clarifications

    if cache is not None:
        nav_ctx = cache["nav_ctx"]
        seq_ctx = cache["seq_ctx"]
        screen_locs_by_id = cache["screen_locs_by_id"]
        flow_src_by_id = cache["flow_src_by_id"]
        approved_validation_rows = cache["approved_validation_rows"]
        screen_id_by_code = cache.get("screen_id_by_code") or {}
        screen_elements = list(cache["elements_by_screen"].get(case.screen_id) or []) if case.screen_id is not None else []
        editable_cache = cache.setdefault("editable_cache", {})
        if case.screen_id not in editable_cache:
            editable_cache[case.screen_id] = _approved_editable_fields(db, case, platform)
        editable_approval = editable_cache[case.screen_id]
    else:
        nav_ctx = None
        seq_ctx = None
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
        screen_locs_by_id = {}
        for l in all_proj_locs:
            if l.screen_id is not None:
                screen_locs_by_id.setdefault(l.screen_id, []).append(l)
        flow_src_by_id = {
            f.id: f.from_screen_id
            for f in db.scalars(select(NavFlow).where(NavFlow.project_id == project.id)).all()
            if f.from_screen_id is not None
        }
        approved_validation_rows = load_approved_validation_clarifications(db, project.id)
        screen_elements = list(db.scalars(select(Element).where(
            Element.project_id == project.id, Element.screen_id == case.screen_id,
            Element.screen_removed.is_not(True),
        ).order_by(Element.id)))
        editable_approval = _approved_editable_fields(db, case, platform)
        screen_id_by_code: dict[str, int] = {}
        for sc in db.scalars(select(Screen).where(Screen.project_id == project.id)).all():
            if sc.screen_code:
                screen_id_by_code[sc.screen_code] = sc.id
                base = sc.screen_code.split("__")[0]
                screen_id_by_code.setdefault(base, sc.id)

    content, semantic = _compile_semantic_script(
        case,
        locators,
        checks,
        kind=kind,
        use_page_object_layout=use_page_object_layout,
        nav_gate=nav_path_status_for_case(db, project.id, case.case_id, platform=platform, ctx=nav_ctx, case=case),
        seq_gate=sequence_status_for_case(db, project.id, case.case_id, platform=platform, ctx=seq_ctx, case=case),
        screen_locs_by_id=screen_locs_by_id,
        editable_approval=editable_approval,
        screen_elements=screen_elements,
        flow_src_by_id=flow_src_by_id,
        approved_validation_rows=approved_validation_rows,
        screen_id_by_code=screen_id_by_code,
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
    if cache is None or not cache.get("conftest_ready"):
        _write_conftest(platform_root)
        if cache is not None:
            cache["conftest_ready"] = True

    for dup in existing_rows[1:]:
        db.delete(dup)
    content_hash = _hash_text(content)
    semantic = dict(semantic or {})
    semantic["outdated"] = False
    semantic["case_content_sig"] = _hash_text(
        f"{case.title or ''}|{case.steps or ''}|{case.expected_result or ''}|{case.test_data or ''}"
    )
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


def _case_content_sig(case: TestCase) -> str:
    return _hash_text(
        f"{case.title or ''}|{case.steps or ''}|{case.expected_result or ''}|{case.test_data or ''}"
    )


def mark_scripts_outdated(
    db: Session,
    project_id: int,
    case_ids: list[str] | set[str],
    *,
    reason: str = "outdated:case_revised",
) -> int:
    """Flag existing GeneratedScript rows outdated without deleting historical script files."""
    cids = {str(c).strip() for c in case_ids if str(c).strip()}
    if not cids:
        return 0
    rows = list(
        db.scalars(
            select(GeneratedScript).where(
                GeneratedScript.project_id == project_id,
                GeneratedScript.case_id.in_(cids),
            )
        ).all()
    )
    marked = 0
    for sc in rows:
        sem = _script_metadata(sc)
        if sem.get("outdated") is True and (sc.syntax_message or "").startswith("outdated:"):
            continue
        sem["outdated"] = True
        sem["outdated_reason"] = reason
        sc.semantic_json = json.dumps(sem, ensure_ascii=False)
        sc.syntax_message = reason
        marked += 1
    if marked:
        db.flush()
    return marked


def reconcile_project_scripts_and_manifests(
    db: Session,
    project_id: int,
    *,
    platforms: tuple[str, ...] = ("android", "ios"),
    register_disk_active: bool = True,
) -> dict[str, Any]:
    """Reconcile GeneratedScript DB rows, TestCase.has_script flags, and platform case_manifest.json.

    - Strictly separates Android and iOS.
    - Never activates superseded cases and never deletes historical `.py` artifacts on disk.
    - Marks modified/superseded scripts outdated without wiping revision history.
    """
    from datetime import datetime, timezone

    from app.services.portal_platform import evaluate_case_platform_applicability
    from app.services.universal_tc_rules import RULE_ID, is_active_case

    project = db.get(Project, project_id)
    if project is None:
        raise LookupError(f"Project {project_id} not found")

    all_cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    screens_by_id = {
        s.id: s for s in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()
    }
    active_cases = [c for c in all_cases if is_active_case(c)]
    active_by_cid = {c.case_id: c for c in active_cases}
    superseded_by_cid = {c.case_id: c for c in all_cases if c.case_id not in active_by_cid}

    registered_by_plat: dict[str, int] = {p: 0 for p in platforms}
    outdated_by_plat: dict[str, list[str]] = {p: [] for p in platforms}
    superseded_flagged = 0
    manifests_written: dict[str, str] = {}

    for plat in platforms:
        pnorm = str(plat or "android").strip().lower()
        existing_rows = list(
            db.scalars(
                select(GeneratedScript).where(
                    GeneratedScript.project_id == project_id,
                    GeneratedScript.platform == pnorm,
                )
            ).all()
        )
        by_cid: dict[str, GeneratedScript] = {}
        for row in existing_rows:
            if row.case_id not in by_cid:
                by_cid[row.case_id] = row

        platform_root = project_platform_dir(project, pnorm)
        tests_dir = platform_root / "tests"
        unlinked_historical: list[str] = []

        if tests_dir.is_dir():
            known_filenames = {f"test_{_safe_name(cid)}.py": cid for cid in active_by_cid}
            for pyf in sorted(tests_dir.glob("test_*.py")):
                cid = known_filenames.get(pyf.name)
                if not cid:
                    unlinked_historical.append(pyf.name)
                    continue
                tc = active_by_cid[cid]
                sc_obj = screens_by_id.get(tc.screen_id) if tc.screen_id is not None else None
                plat_eval = evaluate_case_platform_applicability(tc, sc_obj, platform=pnorm)
                if plat_eval.get("status") == "not_applicable":
                    continue
                if cid not in by_cid and register_disk_active:
                    if is_case_manual_only(tc) or (tc.approval_status or "").strip().lower() != "approved":
                        continue
                    content = pyf.read_text(encoding="utf-8", errors="replace")
                    valid, msg = _validate_syntax(content)
                    mtime = datetime.fromtimestamp(pyf.stat().st_mtime, tz=timezone.utc)
                    tc_upd = tc.updated_at
                    if tc_upd is not None and tc_upd.tzinfo is None:
                        tc_upd = tc_upd.replace(tzinfo=timezone.utc)
                    stale_disk = bool(tc_upd and tc_upd > mtime)
                    sem = {
                        "reconciled_from_disk": True,
                        "outdated": stale_disk,
                        **({"outdated_reason": "outdated:case_revised_after_disk_script"} if stale_disk else {}),
                    }
                    new_row = GeneratedScript(
                        project_id=project_id,
                        case_id=cid,
                        platform=pnorm,
                        script_kind=_script_kind(tc),
                        file_path=str(pyf),
                        content_hash=_hash_text(content),
                        syntax_valid=valid,
                        syntax_message="outdated:case_revised_after_disk_script" if stale_disk else msg,
                        semantic_json=json.dumps(sem, ensure_ascii=False),
                    )
                    db.add(new_row)
                    by_cid[cid] = new_row
                    registered_by_plat[pnorm] = registered_by_plat.get(pnorm, 0) + 1

        # Evaluate outdated / superseded scripts in DB for this platform
        for cid, srow in by_cid.items():
            if cid in superseded_by_cid:
                sem = _script_metadata(srow)
                if not sem.get("stale_superseded"):
                    sem["stale_superseded"] = True
                    sem["outdated"] = True
                    sem["superseded_by_rule"] = RULE_ID
                    srow.semantic_json = json.dumps(sem, ensure_ascii=False)
                    srow.syntax_message = f"stale_superseded:{RULE_ID}"
                    superseded_flagged += 1
                continue
            tc = active_by_cid.get(cid)
            if tc is None:
                continue
            sem = _script_metadata(srow)
            sig_cur = _case_content_sig(tc)
            sig_prev = sem.get("case_content_sig")
            sig_mismatch = bool(sig_prev and sig_prev != sig_cur)
            stale_ts = is_script_stale(tc, srow)
            if sig_mismatch or stale_ts or sem.get("outdated") is True or (srow.syntax_message or "").startswith("outdated:"):
                outdated_by_plat.setdefault(pnorm, []).append(cid)
                if sem.get("outdated") is not True:
                    sem["outdated"] = True
                    sem.setdefault("outdated_reason", "outdated:case_revised")
                    srow.semantic_json = json.dumps(sem, ensure_ascii=False)
                    if not (srow.syntax_message or "").startswith("outdated:"):
                        srow.syntax_message = "outdated:case_revised"

        # Reconcile platform case_manifest.json cleanly when tests_dir or scripts exist for this platform
        manifest_path = platform_root / "case_manifest.json"
        if by_cid or manifest_path.is_file():
            if manifest_path.is_file():
                try:
                    _archive_script_revision(manifest_path, manifest_path.read_text(encoding="utf-8", errors="replace"))
                except Exception:
                    pass
            manifest_entries: list[dict[str, Any]] = []
            for tc in sorted(active_cases, key=lambda c: (c.sequence_index is None, c.sequence_index or 10**9, c.case_id)):
                sc_obj = screens_by_id.get(tc.screen_id) if tc.screen_id is not None else None
                plat_eval = evaluate_case_platform_applicability(tc, sc_obj, platform=pnorm)
                if plat_eval.get("status") == "not_applicable":
                    continue
                srow = by_cid.get(tc.case_id)
                is_out = tc.case_id in outdated_by_plat.get(pnorm, [])
                manifest_entries.append({
                    "case_id": tc.case_id,
                    "screen": sc_obj.screen_code if sc_obj else tc.figma_reference,
                    "type": tc.test_type,
                    "title": tc.title,
                    "platform": pnorm,
                    "lifecycle": "active",
                    "approval_status": tc.approval_status,
                    "automation_readiness": tc.automation_readiness,
                    "script_registered": srow is not None,
                    "script_file": Path(srow.file_path).name if srow and srow.file_path else None,
                    "outdated": is_out,
                    "status": "outdated_needs_regen" if is_out else ("script_ready" if srow else "pending_script"),
                })
            manifest_payload = {
                "project_id": project_id,
                "platform": pnorm,
                "reconciled_at": datetime.now(timezone.utc).isoformat(),
                "active_case_count": len(manifest_entries),
                "outdated_case_ids": sorted(set(outdated_by_plat.get(pnorm, []))),
                "superseded_case_ids": sorted(superseded_by_cid.keys()),
                "historical_unlinked_files_preserved": unlinked_historical,
                "cases": manifest_entries,
            }
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(json.dumps(manifest_payload, indent=2, ensure_ascii=False), encoding="utf-8")
            manifests_written[pnorm] = str(manifest_path)

    db.flush()
    cleanup = cleanup_stale_and_duplicate_scripts(db, project_id)
    # Re-enforce has_script = False for superseded cases without disturbing historical script files
    superseded_has_script_cleared = 0
    for tc in all_cases:
        if tc.case_id in superseded_by_cid and tc.has_script:
            tc.has_script = False
            superseded_has_script_cleared += 1
    if superseded_has_script_cleared:
        db.commit()
    return {
        "project_id": project_id,
        "active_cases": len(active_cases),
        "superseded_cases": len(superseded_by_cid),
        "registered_from_disk": registered_by_plat,
        "outdated_by_platform": outdated_by_plat,
        "superseded_scripts_flagged": superseded_flagged,
        "superseded_has_script_cleared": superseded_has_script_cleared,
        "manifests_written": manifests_written,
        "cleanup": cleanup,
    }


def is_script_stale(case: TestCase, script: GeneratedScript | None) -> bool:
    """True when a script is missing, its file was removed, or the test case changed after generation."""
    if script is None:
        return True
    if not script.file_path or not Path(script.file_path).is_file():
        return True
    if not script.syntax_valid:
        return True
    # A case row's updated_at changes for metadata and workflow bookkeeping too.
    # When a generator recorded a content signature, compare the executable case
    # fields directly so unrelated row updates do not stale an otherwise current script.
    recorded_sig = _script_metadata(script).get("case_content_sig")
    if recorded_sig:
        return str(recorded_sig) != _case_content_sig(case)
    if case.updated_at and script.updated_at and case.updated_at > script.updated_at:
        return True
    return False


def cleanup_stale_and_duplicate_scripts(db: Session, project_id: int) -> dict[str, int]:
    """Remove orphaned/duplicate script rows and reconcile TestCase.has_script (active cases only)."""
    from app.services.universal_tc_rules import is_active_case

    all_tcs = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    valid_case_ids = {tc.case_id for tc in all_tcs}
    active_valid_ids = {tc.case_id for tc in all_tcs if is_active_case(tc)}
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
        if row.case_id in active_valid_ids:
            active_case_ids.add(row.case_id)

    synced_flags = 0
    for tc in all_tcs:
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
    from app.services.universal_tc_rules import is_active_case

    cases = [
        c
        for c in db.scalars(
            query.order_by(
                TestCase.sequence_index.is_(None),
                TestCase.sequence_index,
                TestCase.dfd_order,
                TestCase.serial_no,
                TestCase.case_id,
            )
        ).all()
        if is_active_case(c)
    ]
    if exclude_manual:
        cases = [c for c in cases if not is_case_manual_only(c)]
    from app.services.automation_eligibility import evaluate_platform_locator_eligibility
    cases = [
        c for c in cases
        if evaluate_platform_locator_eligibility(db, c, platform=platform).get("status") == "Automatable"
    ]
    if not cases:
        return []
    from app.models import NavFlow
    from app.services.navigation_completeness import build_nav_path_context
    from app.services.test_case_sequence import build_sequence_context
    from app.services.validation_oracles import load_approved_validation_clarifications

    existing_by_case: dict[str, list[GeneratedScript]] = {}
    for row in db.scalars(
        select(GeneratedScript)
        .where(GeneratedScript.project_id == project_id, GeneratedScript.platform == platform)
        .order_by(GeneratedScript.updated_at.desc(), GeneratedScript.id.desc())
    ).all():
        existing_by_case.setdefault(row.case_id, []).append(row)
    checks_by_case: dict[str, list[ElementCheck]] = {}
    for chk in db.scalars(
        select(ElementCheck).where(ElementCheck.project_id == project_id).order_by(ElementCheck.id)
    ).all():
        checks_by_case.setdefault(chk.case_id, []).append(chk)
    screen_locs_by_id: dict[int, list[Locator]] = {}
    for l in db.scalars(
        select(Locator)
        .where(
            Locator.project_id == project_id,
            Locator.platform == platform,
            Locator.screen_id.is_not(None),
            Locator.verification_status.in_(
                ("verified", "mapped", "imported", "figma_extracted", "developer_provided", "unverified")
            ),
        )
        .order_by(Locator.id)
    ).all():
        if l.screen_id is not None:
            screen_locs_by_id.setdefault(l.screen_id, []).append(l)
    elements_by_screen: dict[int, list[Element]] = {}
    for el in db.scalars(
        select(Element)
        .where(Element.project_id == project_id, Element.screen_removed.is_not(True))
        .order_by(Element.id)
    ).all():
        if el.screen_id is not None:
            elements_by_screen.setdefault(el.screen_id, []).append(el)
    screen_id_by_code: dict[str, int] = {}
    for sc in db.scalars(select(Screen).where(Screen.project_id == project_id)).all():
        if sc.screen_code:
            screen_id_by_code[sc.screen_code] = sc.id
            screen_id_by_code.setdefault(sc.screen_code.split("__")[0], sc.id)
    batch_cache = {
        "project": db.get(Project, project_id),
        "existing_by_case": existing_by_case,
        "checks_by_case": checks_by_case,
        "nav_ctx": build_nav_path_context(db, project_id, platform=platform),
        "seq_ctx": build_sequence_context(db, project_id, platform=platform),
        "screen_locs_by_id": screen_locs_by_id,
        "screen_id_by_code": screen_id_by_code,
        "flow_src_by_id": {
            f.id: f.from_screen_id
            for f in db.scalars(select(NavFlow).where(NavFlow.project_id == project_id)).all()
            if f.from_screen_id is not None
        },
        "approved_validation_rows": load_approved_validation_clarifications(db, project_id),
        "elements_by_screen": elements_by_screen,
    }
    return [
        generate_script_for_case(
            db,
            case,
            platform=platform,
            use_page_object_layout=use_page_object_layout,
            _batch_cache=batch_cache,
        )
        for case in cases
    ]


def write_project_platform_manifests(
    db: Session, project_id: int, platforms: tuple[str, ...] = ("android", "ios")
) -> dict[str, str]:
    """Refresh platform manifests from current active cases and registered scripts without cleanup/deletion."""
    from datetime import datetime, timezone
    from app.services.portal_platform import evaluate_case_platform_applicability
    from app.services.universal_tc_rules import is_active_case

    project = db.get(Project, project_id)
    if project is None:
        raise LookupError(f"Project {project_id} not found")
    all_cases = list(db.scalars(select(TestCase).where(TestCase.project_id == project_id)).all())
    active = [case for case in all_cases if is_active_case(case)]
    screens = {screen.id: screen for screen in db.scalars(select(Screen).where(Screen.project_id == project_id)).all()}
    outputs: dict[str, str] = {}
    for platform in platforms:
        plat = str(platform).strip().lower()
        root = project_platform_dir(project, plat)
        path = root / "case_manifest.json"
        prior: dict[str, Any] = {}
        if path.is_file():
            try:
                prior = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                prior = {}
        scripts = {
            row.case_id: row for row in db.scalars(
                select(GeneratedScript).where(GeneratedScript.project_id == project_id, GeneratedScript.platform == plat)
            ).all()
        }
        entries = []
        for case in sorted(active, key=lambda c: (c.sequence_index is None, c.sequence_index or 10**9, c.case_id)):
            screen = screens.get(case.screen_id) if case.screen_id else None
            if evaluate_case_platform_applicability(case, screen, platform=plat).get("status") == "not_applicable":
                continue
            from app.services.automation_eligibility import evaluate_platform_locator_eligibility
            locator_state = evaluate_platform_locator_eligibility(db, case, platform=plat, screen=screen)
            script = scripts.get(case.case_id)
            outdated = False
            script_blockers: list[str] = []
            if script:
                semantic = _script_metadata(script)
                outdated = is_script_stale(case, script) or bool(semantic.get("outdated"))
                script_blockers = [str(x) for x in (semantic.get("blocked_reasons") or []) if str(x).strip()]
            entries.append({
                "case_id": case.case_id,
                "screen": screen.screen_code if screen else case.figma_reference,
                "type": case.test_type,
                "title": case.title,
                "platform": plat,
                "lifecycle": "active",
                "approval_status": case.approval_status,
                "automation_readiness": case.automation_readiness,
                "automation_eligibility": locator_state.get("status"),
                "automation_reason": locator_state.get("reason"),
                "missing_locator_targets": locator_state.get("missing_locator_targets") or [],
                "required_locator_count": locator_state.get("required_locator_count", 0),
                "available_locator_count": locator_state.get("available_locator_count", 0),
                "script_registered": script is not None,
                "script_file": Path(script.file_path).name if script and script.file_path else None,
                "script_blockers": script_blockers,
                "outdated": outdated,
                "status": (
                    "draft_not_approved" if (case.approval_status or "").strip().lower() != "approved"
                    else ("pending_locators" if locator_state.get("status") == "Pending Locators"
                    else ("manual_only" if locator_state.get("status") == "Manual Only"
                          else ("pending_automation_recipe" if locator_state.get("status") == "Pending Automation Recipe"
                                else ("outdated_needs_regen" if outdated
                                      else ("blocked_execution" if script_blockers
                                            else ("script_ready" if script else "pending_script"))))))
                ),
            })
        payload = {
            "project_id": project_id,
            "platform": plat,
            "reconciled_at": datetime.now(timezone.utc).isoformat(),
            "active_case_count": len(entries),
            "outdated_case_ids": [entry["case_id"] for entry in entries if entry["outdated"]],
            "superseded_case_ids": sorted({c.case_id for c in all_cases if not is_active_case(c)}),
            "historical_unlinked_files_preserved": prior.get("historical_unlinked_files_preserved", []),
            "cases": entries,
        }
        root.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        outputs[plat] = str(path)
    return outputs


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
