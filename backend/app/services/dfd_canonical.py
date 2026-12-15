"""Canonical DFD transition schema, parser, visual geometry & label resolver (zero AI).

Single source of truth shared across:
- Figma REST visual DFD extraction (``dfd_figma_fetch.py``)
- Uploaded JSON / SVG / draw.io / raster extraction (``dfd_extraction.py``)
- DFD comparison, screen mapping, approval & NavFlow propagation (``dfd_navigation.py``)
- NAV-PATH-001 & script generation consumers (``navigation_completeness.py``)
"""
from __future__ import annotations

import math
import re
from collections import defaultdict, deque
from typing import Any

# Bump whenever canonical DFD extraction semantics change so unchanged raw SHA
# or normalized extraction can cleanly report revision differences.
DFD_EXTRACTION_VERSION = "5.0.0"

_SVG_CMD_RE = re.compile(r"([MLCQHVZmlcqhvz])([^MLCQHVZmlcqhvz]*)")
_SVG_NUM_RE = re.compile(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")

_SCREEN_CODE_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2,4}_\d{2}[A-Z](?:\.\d+)?)(?![A-Za-z0-9])")
_GENERIC_LAYER_RE = re.compile(
    r"^(?:vector|line|arrow|connector|shape|path|group|frame|label)\s*[\d_#-]*$",
    re.IGNORECASE,
)
_LABEL_PREFIX_RE = re.compile(r"^(?:Arrow|Connector|Transition|Label)\s*/\s*", re.IGNORECASE)

_ARROW_STROKE_CAPS = frozenset({
    "ARROW_LINES",
    "ARROW_EQUILATERAL",
    "TRIANGLE_FILLED",
    "LINE_ARROW",
    "TRIANGLE_ARROW",
    "DIAMOND_FILLED",
    "CIRCLE_FILLED",
})

_NEGATIVE_TRIGGER_RE = re.compile(
    r"(?:invalid|incorrect|wrong|error|fail|already in use|already exists|already registered|"
    r"not tied|no account found|unknown account|expired|locked|rejected|denied|mismatch|empty|missing)",
    re.IGNORECASE,
)
_EXPLICIT_BUTTON_ACTION_RE = re.compile(
    r"^(?:tap|click|press|select|retry|dismiss|back|go back|show|hide|forgot|continue|"
    r"sign\s*(?:up|in)|log\s*(?:in|out)|get started|send(?:\s+recovery\s+email)?|submit|terms|privacy)\b",
    re.IGNORECASE,
)
_BACK_TRIGGER_RE = re.compile(r"^(?:back|go back|return|previous|got it\s*/\s*back)\b|\bback to\b", re.IGNORECASE)
_AUTO_TRIGGER_RE = re.compile(r"\b(?:auto[- ]?advance|after[- ]?timeout|automatic|auto[- ]?transition|timed?|splash\s+completes)\b", re.IGNORECASE)
_STATE_CHANGE_TRIGGER_RE = re.compile(r"\bsucceeds?\b", re.IGNORECASE)
_INPUT_TRIGGER_RE = re.compile(
    r"\b(?:enter|type|input|fill\s+(?:in\s+)?field|fields?\s+filled|email\s+entered|"
    r"correct\s+(?:email|password|details|format)|change\s+email|edit\s+(?:email|password|field)|"
    r"(?:tap|focus)\s+(?:the\s+)?(?:form|email|password|input)?\s*field|focus\s+field)\b",
    re.IGNORECASE,
)
_CONDITIONAL_TRIGGER_RE = re.compile(
    r"\b(?:if|when|unless|valid\s+(?:credentials?|inputs?|email|password|token|code|otp|session)|"
    r"all\s+(?:fields?\s+filled|inputs?\s+valid)|authorization\s+succeeds|authenticated|logged\s+in)\b",
    re.IGNORECASE,
)
_CONDITION_PARENS_RE = re.compile(r"\(([^)]+)\)")
_DIRECT_SWIPE_RE = re.compile(r"\bswipe\s+(left|right|up|down)(?:\s*/\s*(left|right|up|down))?\b", re.IGNORECASE)
_SWIPE_ONLY_RE = re.compile(r"\bswipe\b", re.IGNORECASE)
_PRESERVE_FIELDS_RE = re.compile(r"preserve\s+entered\s+fields?", re.IGNORECASE)
_NO_LABEL_RE = re.compile(r"^(?:|unlabeled|none|unknown|null|n/a)$", re.IGNORECASE)


def _clean_space(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def normalize_figma_node_id(raw: Any) -> str | None:
    s = str(raw or "").strip()
    if not s:
        return None
    if ":" not in s and "-" in s and re.fullmatch(r"\d+-\d+", s):
        return s.replace("-", ":", 1)
    return s


def extract_screen_code(text: Any) -> str | None:
    m = _SCREEN_CODE_RE.search(str(text or ""))
    return m.group(1) if m else None


def extract_platform_tag(text: Any) -> str:
    """Extract explicit platform scope from a label, box name, or metadata.

    Returns one of ``"android"``, ``"ios"``, ``"shared"``, or ``"unknown"``.
    Never converts ``unknown`` silently into ``shared``.
    """
    low = _clean_space(text).lower()
    if not low:
        return "unknown"
    has_and = bool(re.search(r"\bandroid\b", low))
    has_ios = bool(re.search(r"\bios\b|\bapple\b", low))
    if has_and and has_ios:
        return "shared"
    if has_and:
        return "android"
    if has_ios:
        return "ios"
    if re.search(r"\b(?:all platforms|both|cross[- ]?platform|shared)\b", low):
        return "shared"
    return "unknown"


def parse_canonical_action(
    *,
    label: Any = None,
    raw_action: Any = None,
    raw_direction: Any = None,
    raw_condition: Any = None,
    raw_outcome: Any = None,
    raw_platform: Any = None,
    trigger_type: Any = None,
    dashed: bool = False,
    target_name: Any = None,
    source_name: Any = None,
    target_box_kind: Any = None,
    source_box_kind: Any = None,
) -> dict[str, Any]:
    """Single canonical action/gesture/platform/condition parser used across the portal.

    Classifies connectors cleanly into semantic roles:
    ``user_action``, ``input``, ``condition``, ``validation_outcome``,
    ``automatic_transition``, ``state_change``, or ``external_flow``.
    Conditions and validation outcomes are NEVER converted into executable button taps.
    """
    lbl = _clean_space(label)
    act_in = _clean_space(raw_action).lower()
    ttype = _clean_space(trigger_type).upper()
    tgt = _clean_space(target_name)
    src = _clean_space(source_name)
    tbox = _clean_space(target_box_kind).lower()
    is_external = (
        tbox in ("not_designed", "end_state", "external")
        or bool(_NOT_DESIGNED_RE.search(tgt))
        or "outside supplied design" in tgt.lower()
        or "recovery email link" in lbl.lower()
    )

    if _NO_LABEL_RE.match(lbl) and not act_in and not ttype:
        return {
            "label": "",
            "action": "unresolved",
            "semantic_role": "external_flow" if is_external else "user_action",
            "direction": None,
            "platform": extract_platform_tag(raw_platform) if raw_platform else "unknown",
            "condition": _clean_space(raw_condition) or None,
            "outcome": _clean_space(raw_outcome).lower() or "positive",
            "is_automatic": False,
            "is_external": is_external,
            "override_raw_action": False,
            "semantic_resolution_status": "unresolved_label",
            "documentation_status": "inferred" if dashed else "documented",
        }

    # Documentation tags like "(dashed)"/"(solid)" set dashed state, never conditional branch expression
    if re.search(r"\(\s*dashed\s*\)", lbl, re.IGNORECASE):
        dashed = True

    # Condition parsing: preserve explicit condition, else extract "(preserve ...)" or outcome condition
    cond = _clean_space(raw_condition) or None
    if cond is None and lbl:
        if _PRESERVE_FIELDS_RE.search(lbl):
            cond = "preserve_entered_fields"
        else:
            for m in _CONDITION_PARENS_RE.finditer(lbl):
                inner = _clean_space(m.group(1))
                if inner and inner.lower() not in ("dashed", "solid", "inferred", "documented") and extract_platform_tag(inner) == "unknown":
                    cond = inner
                    break

    # Outcome parsing
    outcome = _clean_space(raw_outcome).lower()
    if outcome not in ("positive", "negative"):
        outcome = (
            "negative"
            if (_NEGATIVE_TRIGGER_RE.search(lbl) or _NEGATIVE_TRIGGER_RE.search(tgt))
            else "positive"
        )

    # Platform applicability: explicit platform > label tag > source/target unambiguous tag > unknown
    plat = str(raw_platform or "").strip().lower()
    if plat not in ("android", "ios", "shared", "unknown") or plat == "unknown":
        plat = extract_platform_tag(lbl)
    if plat == "unknown":
        sp = extract_platform_tag(src)
        tp = extract_platform_tag(tgt)
        if sp != "unknown" and tp != "unknown":
            plat = sp if sp == tp else "conflict"
        elif sp != "unknown":
            plat = sp
        elif tp != "unknown":
            plat = tp

    # Physical gesture / action type classification (preserving existing compatibility with DfdNavigationEdge.action)
    direction: str | None = _clean_space(raw_direction).lower() or None
    if direction not in ("left", "right", "up", "down"):
        direction = None

    action = "action"
    semantic_role = "user_action"
    is_auto = False
    override_raw_action = False
    explicit_button = bool(_EXPLICIT_BUTTON_ACTION_RE.match(lbl))

    swipe_m = _DIRECT_SWIPE_RE.search(lbl)
    if swipe_m:
        action = "swipe_or_tap" if ("next" in lbl.lower() or "tap" in lbl.lower() or act_in == "swipe_or_tap") else "swipe"
        semantic_role = "user_action"
        if swipe_m.group(2):
            # Compound swipe e.g. "Swipe left / right": keep explicit condition so semantics stay distinct
            direction = swipe_m.group(1).lower()
            cond = cond or f"compound:{swipe_m.group(1).lower()}/{swipe_m.group(2).lower()}"
        else:
            direction = swipe_m.group(1).lower()
    elif ttype in ("ON_DRAG", "DRAG", "SWIPE", "ON_SWIPE", "SWIPE_LEFT", "SWIPE_RIGHT", "SWIPE_UP", "SWIPE_DOWN") or _SWIPE_ONLY_RE.search(lbl) or act_in == "swipe":
        action = "swipe"
        semantic_role = "user_action"
        if not direction:
            for d in ("left", "right", "up", "down"):
                if re.search(rf"\b{d}\b", f"{lbl} {ttype}", re.IGNORECASE):
                    direction = d
                    break
        if "tap" in f"{lbl} {act_in}".lower():
            action = "swipe_or_tap"
    elif (
        ttype == "AFTER_TIMEOUT"
        or act_in == "auto"
        or (_AUTO_TRIGGER_RE.search(lbl) and not _STATE_CHANGE_TRIGGER_RE.search(lbl))
        or (_AUTO_TRIGGER_RE.search(act_in) and not _STATE_CHANGE_TRIGGER_RE.search(act_in))
    ):
        action = "auto"
        semantic_role = "automatic_transition"
        is_auto = True
        # Prefer canonical "auto" over raw phrases such as "Splash completes".
        override_raw_action = True
    elif _STATE_CHANGE_TRIGGER_RE.search(lbl):
        # e.g. "Sign Up succeeds" / "Log In succeeds" / "Authorization succeeds"
        semantic_role = "state_change"
        action = "conditional" if dashed else "action"
        is_auto = False
        if act_in in ("tap", "click", "press", "select", "unspecified", ""):
            override_raw_action = True
    elif _BACK_TRIGGER_RE.search(lbl) or act_in == "back":
        action = "back"
        semantic_role = "user_action"
    elif (outcome == "negative" or _NEGATIVE_TRIGGER_RE.search(lbl)) and not explicit_button:
        # Conditions & validation outcomes ("Invalid email", "Email already in use",
        # "Email not tied to an account", "Other sign up failure") must NEVER become taps.
        outcome = "negative"
        action = "validation_outcome"
        semantic_role = "validation_outcome"
        cond = cond or lbl
        if act_in in ("tap", "click", "press", "select", "unspecified", "action", ""):
            override_raw_action = True
    elif _CONDITIONAL_TRIGGER_RE.search(lbl) and not explicit_button:
        # Form-ready condition guards like "All fields filled", "All inputs valid; dismiss keyboard"
        semantic_role = "condition"
        action = "input" if ("field" in lbl.lower() or "input" in lbl.lower()) else "conditional"
        cond = cond or lbl
        if act_in in ("tap", "click", "press", "select", "unspecified", "action", ""):
            override_raw_action = True
    elif _INPUT_TRIGGER_RE.search(lbl) or act_in == "input":
        action = "input"
        semantic_role = "input"
        if act_in in ("tap", "click", "press", "select", "unspecified", ""):
            override_raw_action = True
    elif act_in in ("conditional", "condition") or (cond and not explicit_button and act_in not in ("tap", "click", "press", "select")):
        action = "conditional"
        semantic_role = "condition"
        cond = cond or lbl
    elif act_in in ("tap", "click", "press", "select") or ttype in ("ON_CLICK", "ON_PRESS") or lbl.lower().startswith(("tap ", "click ", "select ", "press ")):
        action = "tap"
        semantic_role = "external_flow" if is_external else "user_action"
    elif lbl:
        # Actionable UI labels like "Get Started!", "Sign up with Email", "Show password", "Forgot Password?"
        action = "tap"
        semantic_role = "external_flow" if is_external else "user_action"

    if is_external and semantic_role not in ("validation_outcome", "condition", "automatic_transition", "state_change"):
        semantic_role = "external_flow"

    if ttype == "AFTER_TIMEOUT" or _clean_space(lbl).lower().startswith("auto"):
        is_auto = True

    return {
        "label": lbl,
        "action": action,
        "semantic_role": semantic_role,
        "direction": direction,
        "platform": plat,
        "condition": cond,
        "outcome": outcome,
        "is_automatic": is_auto,
        "is_external": is_external,
        "override_raw_action": override_raw_action,
        "dashed": dashed,
        "semantic_resolution_status": "resolved",
        "documentation_status": "inferred" if dashed else "documented",
    }


def classify_edge_type(*, dashed: bool, action: str, outcome: str, condition: str | None, is_automatic: bool) -> str:
    if dashed:
        return "alternative"
    if is_automatic or action == "auto":
        return "auto_transition"
    if outcome == "negative":
        return "error"
    if condition and action == "conditional":
        return "conditional"
    return "navigation"


# ---------------------------------------------------------------------------
# DFD Semantic Screen Box Classifier (Task 4)
# ---------------------------------------------------------------------------

_LEGEND_RE = re.compile(r"\blegend\b", re.IGNORECASE)
_QA_NODE_RE = re.compile(r"(?:gaps?\s*(?:&|and)?\s*questions?|qa[\s_-]*clarifications?|open\s*questions?|naming\s*corrections?)", re.IGNORECASE)
_CONTAINER_NAME_RE = re.compile(r"^(?:group|section|container|cluster|flow\s*group)\s*/", re.IGNORECASE)
_END_EXIT_RE = re.compile(r"\b(?:end\s*state|exit)\b", re.IGNORECASE)
_NOT_DESIGNED_RE = re.compile(r"\bnot\s*designed\b", re.IGNORECASE)
_DECISION_RE = re.compile(r"^(?:decision|branch|if\s+|check\s+)|[?]$", re.IGNORECASE)
_ERROR_BOX_RE = re.compile(r"\b(?:error\s*state|error\s*toast|invalid\b|failure|already\s*in\s*use|not\s*tied)", re.IGNORECASE)
_PSEUDO_START_RE = re.compile(r"^(?:start|app\s*launch|launch|entry|begin)$", re.IGNORECASE)


def classify_dfd_box(
    *,
    name: str,
    joined_text: str,
    node_type: str,
    has_child_boxes: bool = False,
) -> dict[str, Any]:
    """Classify a candidate DFD box deterministically (never stop at container parents).

    Categories:
    - ``diagram_container``: Group / Section wrapper around screens (recurse inside!)
    - ``legend``: Legend key
    - ``qa_note``: Gaps & Questions / QA notes
    - ``not_designed``: External or undesigned flow target (non-executable destination)
    - ``end_state``: Flow exit / termination marker
    - ``decision_node``: Conditional decision diamond / branch
    - ``error_state``: Error screen / error state box (may map to a Screen like ON_05A!)
    - ``application_screen``: Screen box (e.g. ON_06A_Splash Screen (Sense), CR_01A_Home - Logged In)
    """
    n_clean = _clean_space(name)
    j_clean = _clean_space(joined_text)
    combined = f"{n_clean} {j_clean}".strip()
    codes = list(dict.fromkeys(_SCREEN_CODE_RE.findall(combined)))

    if _LEGEND_RE.search(n_clean):
        return {"kind": "legend", "is_screen_candidate": False, "is_special": True, "screen_code": None, "platform": "unknown"}
    if _QA_NODE_RE.search(n_clean):
        return {"kind": "qa_note", "is_screen_candidate": False, "is_special": True, "screen_code": None, "platform": "unknown"}
    if _CONTAINER_NAME_RE.match(n_clean) or (node_type == "RECTANGLE" and not joined_text and not codes):
        return {"kind": "diagram_container", "is_screen_candidate": False, "is_special": False, "screen_code": None, "platform": "unknown"}
    if has_child_boxes and len(codes) != 1:
        return {"kind": "diagram_container", "is_screen_candidate": False, "is_special": False, "screen_code": None, "platform": "unknown"}
    if _NOT_DESIGNED_RE.search(combined):
        return {
            "kind": "not_designed",
            "is_screen_candidate": True,
            "is_special": True,
            "screen_code": codes[0] if codes else None,
            "platform": extract_platform_tag(combined),
        }
    if _END_EXIT_RE.search(combined) and not codes:
        return {"kind": "end_state", "is_screen_candidate": True, "is_special": True, "screen_code": None, "platform": "unknown"}
    if not codes and _DECISION_RE.search(n_clean):
        return {"kind": "decision_node", "is_screen_candidate": True, "is_special": True, "screen_code": None, "platform": extract_platform_tag(combined)}
    if codes:
        kind = "error_state" if _ERROR_BOX_RE.search(combined) else "application_screen"
        return {
            "kind": kind,
            "is_screen_candidate": True,
            "is_special": False,
            "screen_code": codes[0],
            "platform": extract_platform_tag(combined),
        }
    return {"kind": "other", "is_screen_candidate": False, "is_special": False, "screen_code": None, "platform": "unknown"}


# ---------------------------------------------------------------------------
# SVG Path & Directed Vector/Connector Geometry Resolver (Task 3)
# ---------------------------------------------------------------------------

def _compose_rt(parent_rt: list[list[float]], child_rt: list[list[float]] | None) -> list[list[float]]:
    if not child_rt or len(child_rt) < 2:
        return parent_rt
    a0, b0, c0 = parent_rt[0]
    a1, b1, c1 = parent_rt[1]
    x0, y0, z0 = child_rt[0]
    x1, y1, z1 = child_rt[1]
    return [
        [a0 * x0 + b0 * x1, a0 * y0 + b0 * y1, a0 * z0 + b0 * z1 + c0],
        [a1 * x0 + b1 * x1, a1 * y0 + b1 * y1, a1 * z0 + b1 * z1 + c1],
    ]


def _apply_rt(rt: list[list[float]], x: float, y: float) -> tuple[float, float]:
    return (
        float(rt[0][0]) * x + float(rt[0][1]) * y + float(rt[0][2]),
        float(rt[1][0]) * x + float(rt[1][1]) * y + float(rt[1][2]),
    )


def _parse_svg_subpaths(d: str) -> list[dict[str, Any]]:
    """Parse SVG path commands into closed/open subpaths preserving intermediate curve samples."""
    subs: list[dict[str, Any]] = []
    pts: list[tuple[float, float]] = []
    cmds: list[str] = []
    closed = False
    cx = cy = sx = sy = 0.0

    def _flush() -> None:
        nonlocal pts, cmds, closed
        if pts:
            subs.append({"pts": pts, "cmds": cmds, "closed": closed})
        pts = []
        cmds = []
        closed = False

    for m in _SVG_CMD_RE.finditer(d or ""):
        cmd = m.group(1)
        rel = cmd.islower()
        u = cmd.upper()
        nums = [float(x) for x in _SVG_NUM_RE.findall(m.group(2))]
        if u == "M":
            _flush()
            for k in range(0, len(nums) - 1, 2):
                nx, ny = (cx + nums[k], cy + nums[k + 1]) if rel else (nums[k], nums[k + 1])
                cx, cy = nx, ny
                if k == 0:
                    sx, sy = cx, cy
                pts.append((cx, cy))
                cmds.append("M")
        elif u == "L":
            for k in range(0, len(nums) - 1, 2):
                nx, ny = (cx + nums[k], cy + nums[k + 1]) if rel else (nums[k], nums[k + 1])
                cx, cy = nx, ny
                pts.append((cx, cy))
                cmds.append("L")
        elif u == "H":
            for x in nums:
                cx = (cx + x) if rel else x
                pts.append((cx, cy))
                cmds.append("L")
        elif u == "V":
            for y in nums:
                cy = (cy + y) if rel else y
                pts.append((cx, cy))
                cmds.append("L")
        elif u == "C":
            for k in range(0, len(nums) - 5, 6):
                x1, y1, x2, y2, x3, y3 = nums[k : k + 6]
                if rel:
                    x1, y1, x2, y2, x3, y3 = cx + x1, cy + y1, cx + x2, cy + y2, cx + x3, cy + y3
                # Cubic midpoint sample for curved strokes & intersections
                mx = 0.125 * cx + 0.375 * x1 + 0.375 * x2 + 0.125 * x3
                my = 0.125 * cy + 0.375 * y1 + 0.375 * y2 + 0.125 * y3
                pts.append((mx, my))
                pts.append((x3, y3))
                cmds.extend(["C_MID", "C"])
                cx, cy = x3, y3
        elif u == "Q":
            for k in range(0, len(nums) - 3, 4):
                x1, y1, x2, y2 = nums[k : k + 4]
                if rel:
                    x1, y1, x2, y2 = cx + x1, cy + y1, cx + x2, cy + y2
                mx = 0.25 * cx + 0.5 * x1 + 0.25 * x2
                my = 0.25 * cy + 0.5 * y1 + 0.25 * y2
                pts.append((mx, my))
                pts.append((x2, y2))
                cmds.extend(["Q_MID", "Q"])
                cx, cy = x2, y2
        elif u == "Z":
            closed = True
            cx, cy = sx, sy
            _flush()
    _flush()
    return subs


def _point_to_seg_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    vx, vy = bx - ax, by - ay
    dx, dy = px - ax, py - ay
    denom = vx * vx + vy * vy
    if denom <= 1e-9:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, (dx * vx + dy * vy) / denom))
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


def _dist_pt_to_box(px: float, py: float, b: dict[str, float]) -> float:
    dx = max(float(b["x"]) - px, 0.0, px - (float(b["x"]) + float(b["w"])))
    dy = max(float(b["y"]) - py, 0.0, py - (float(b["y"]) + float(b["h"])))
    return math.hypot(dx, dy)


def _subpath_ends(pts: list[tuple[float, float]]) -> tuple[tuple[float, float], tuple[float, float]]:
    """Estimate centerline endpoints of a stroked capsule subpath without collapsing short dashes."""
    if len(pts) == 1:
        return pts[0], pts[0]
    p_a = pts[0]
    p_b = max(pts, key=lambda p: math.hypot(p[0] - p_a[0], p[1] - p_a[1]))
    chord = math.hypot(p_b[0] - p_a[0], p_b[1] - p_a[1])
    if chord <= 3.0:
        return p_a, p_b
    tol = min(1.8, chord * 0.25)
    near_a = [p for p in pts if math.hypot(p[0] - p_a[0], p[1] - p_a[1]) <= tol]
    near_b = [p for p in pts if math.hypot(p[0] - p_b[0], p[1] - p_b[1]) <= tol]
    ca = (sum(p[0] for p in near_a) / len(near_a), sum(p[1] for p in near_a) / len(near_a))
    cb = (sum(p[0] for p in near_b) / len(near_b), sum(p[1] for p in near_b) / len(near_b))
    return ca, cb


def _transform_to_frame(node: dict[str, Any], frame_origin: tuple[float, float] | None = None) -> list[list[float]]:
    """Derive 2x3 transform from node local space into the owning DFD document space."""
    rt = node.get("relativeTransform")
    box = node.get("absoluteBoundingBox") or {}
    if isinstance(rt, list) and len(rt) >= 2 and isinstance(rt[0], list) and len(rt[0]) >= 3:
        # When Figma node has parent-relative coordinates at root DFD level (like children of 28328:57),
        # check whether rt translation matches absoluteBoundingBox relative to frame_origin; if frame is offset
        # in canvas space, absoluteBoundingBox already accounts for frame offset while rt is parent-local!
        ox = float(frame_origin[0]) if frame_origin else 0.0
        oy = float(frame_origin[1]) if frame_origin else 0.0
        if "x" in box and "y" in box and (abs(ox) > 1e-3 or abs(oy) > 1e-3):
            # Shift rt translation only when ancestor offset isn't baked into rt
            return [[rt[0][0], rt[0][1], rt[0][2] + ox], [rt[1][0], rt[1][1], rt[1][2] + oy]]
        return [[float(v) for v in row[:3]] for row in rt[:2]]
    return [[1.0, 0.0, float(box.get("x") or 0.0)], [0.0, 1.0, float(box.get("y") or 0.0)]]


def resolve_connector_geometry(
    node: dict[str, Any],
    *,
    frame_transform: list[list[float]] | None = None,
) -> dict[str, Any]:
    """Resolve tail point, tip point, polyline segments, and direction confidence for a connector.

    Priority:
    1. Native Figma ``CONNECTOR`` endpoint IDs & stroke caps (``connectorStart`` / ``connectorEnd``).
    2. Vector path geometry (``strokeGeometry`` / ``fillGeometry`` / ``vectorPaths``):
       detects rounded chevron subpath, filled triangle arrowhead, or split V-barbs at deg-3 junction,
       and finds the tail by **geodesic distance along the stroke graph** (never confused by U-bends!).
    3. Vector centerline ``vectorPaths`` + ``strokeCap`` arrowheads (`ARROW_LINES` etc.).
    4. Fails closed with ``direction_resolution = "unresolved"`` when undirected or ambiguous —
       NEVER assumes horizontal=left-to-right or vertical=top-to-bottom.
    """
    box = node.get("absoluteBoundingBox") or {}
    rt = node.get("relativeTransform")
    if frame_transform is not None and isinstance(rt, list) and len(rt) >= 2:
        world_rt = _compose_rt(frame_transform, rt)
    elif isinstance(rt, list) and len(rt) >= 2:
        world_rt = [[float(v) for v in row[:3]] for row in rt[:2]]
    else:
        world_rt = [[1.0, 0.0, float(box.get("x") or 0.0)], [0.0, 1.0, float(box.get("y") or 0.0)]]

    ntype = str(node.get("type") or "").upper()
    # Priority 1: Native CONNECTOR metadata
    if ntype == "CONNECTOR":
        cs = node.get("connectorStart") or {}
        ce = node.get("connectorEnd") or {}
        s_cap = str(node.get("connectorStartStrokeCap") or cs.get("strokeCap") or "NONE").upper()
        e_cap = str(node.get("connectorEndStrokeCap") or ce.get("strokeCap") or "NONE").upper()
        s_id = normalize_figma_node_id(cs.get("endpointNodeId"))
        e_id = normalize_figma_node_id(ce.get("endpointNodeId"))
        if s_id and e_id:
            if s_cap in _ARROW_STROKE_CAPS and e_cap in _ARROW_STROKE_CAPS:
                return {"mode": "bidirectional", "resolved": False, "polyline_pts": [], "tail": None, "tip": None, "from_endpoint_id": s_id, "to_endpoint_id": e_id}
            if s_cap in _ARROW_STROKE_CAPS and e_cap not in _ARROW_STROKE_CAPS:
                return {"mode": "connector_metadata", "resolved": True, "polyline_pts": [], "tail": None, "tip": None, "from_endpoint_id": e_id, "to_endpoint_id": s_id}
            return {"mode": "connector_metadata", "resolved": True, "polyline_pts": [], "tail": None, "tip": None, "from_endpoint_id": s_id, "to_endpoint_id": e_id}

    # Gather paths in priority order: strokeGeometry -> fillGeometry -> vectorPaths
    path_entries: list[tuple[str, str]] = []
    for key in ("strokeGeometry", "fillGeometry", "vectorPaths"):
        items = node.get(key)
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict):
                    p = it.get("path") or it.get("data")
                    if isinstance(p, str) and p.strip():
                        path_entries.append((key, p))

    if not path_entries:
        return {"mode": "unresolved", "resolved": False, "polyline_pts": [], "tail": None, "tip": None}

    # Parse stroke subpaths & check fillGeometry for separate solid arrowhead polygons
    primary_key, primary_path = path_entries[0]
    subs = _parse_svg_subpaths(primary_path)
    world_subs: list[dict[str, Any]] = []
    all_poly_pts: list[tuple[float, float]] = []
    for idx, s in enumerate(subs):
        wpts = [_apply_rt(world_rt, x, y) for x, y in s["pts"]]
        xs = [p[0] for p in wpts]
        ys = [p[1] for p in wpts]
        w = max(xs) - min(xs)
        h = max(ys) - min(ys)
        span = math.hypot(w, h)
        world_subs.append({
            "idx": idx,
            "pts": wpts,
            "cmds": s["cmds"],
            "closed": s["closed"],
            "w": w,
            "h": h,
            "span": span,
            "center": ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0),
        })
        all_poly_pts.extend(wpts)

    # Also collect potential filled triangle/chevron arrowheads from fillGeometry if strokeGeometry was primary
    filled_arrowheads: list[tuple[float, float]] = []
    for key, path_str in path_entries:
        if key == "fillGeometry" and primary_key == "strokeGeometry":
            for s in _parse_svg_subpaths(path_str):
                wpts = [_apply_rt(world_rt, x, y) for x, y in s["pts"]]
                xs = [p[0] for p in wpts]
                ys = [p[1] for p in wpts]
                span = math.hypot(max(xs) - min(xs), max(ys) - min(ys))
                if 4.0 <= span <= 28.0 and (max(xs) - min(xs)) >= 3.0 and (max(ys) - min(ys)) >= 3.0:
                    filled_arrowheads.append(((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0))

    # For raw centerline vectorPaths (`vectorPaths` / simple open stroke):
    # - strokeCap in _ARROW_STROKE_CAPS -> high-confidence arrow direction (pts[0] -> pts[-1])
    # - explicit non-cap vectorPaths open polyline when no explicit NONE/SQUARE/ROUND cap -> follow M->L path order (never bbox fallback!)
    # - explicit NONE/undirected cap without arrowheads -> fail closed as unresolved!
    if primary_key == "vectorPaths":
        open_subs = [ws for ws in world_subs if not ws["closed"] and len(ws["pts"]) >= 2]
        scap = str(node.get("strokeCap") or "").upper()
        if len(open_subs) == 1:
            pts = open_subs[0]["pts"]
            psegs = [(pts[k], pts[k + 1]) for k in range(len(pts) - 1)]
            if scap in _ARROW_STROKE_CAPS:
                return {"mode": "stroke_cap", "resolved": True, "polyline_pts": pts, "polyline_segs": psegs, "tail": pts[0], "tip": pts[-1]}
            if not scap and not filled_arrowheads:
                # Open vectorPath polyline preserves explicit SVG M -> L vertex ordering (supports R->L and B->T too)
                if math.hypot(pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1]) >= 1.5:
                    return {"mode": "vector_path", "resolved": True, "polyline_pts": pts, "polyline_segs": psegs, "tail": pts[0], "tip": pts[-1]}

    # Collect stem extremes first so corner arcs bridging two stem segments are NEVER misclassified as chevrons.
    all_poly_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    chevron_centers: list[tuple[float, float]] = list(filled_arrowheads)
    segs: list[tuple[tuple[float, float], tuple[float, float], float]] = []

    sub_meta: list[dict[str, Any]] = []
    for ws in world_subs:
        wpts = ws["pts"]
        for k in range(len(wpts) - 1):
            all_poly_segs.append((wpts[k], wpts[k + 1]))
        if ws["span"] < 2.0:
            continue
        ca, cb = _subpath_ends(wpts)
        seg_len = math.hypot(cb[0] - ca[0], cb[1] - ca[1])
        perp_spread = 0.0
        if seg_len >= 1e-6:
            ux, uy = (cb[0] - ca[0]) / seg_len, (cb[1] - ca[1]) / seg_len
            projs = [((p[0] - ca[0]) * (-uy) + (p[1] - ca[1]) * ux) for p in wpts]
            perp_spread = max(projs) - min(projs)
        c_cmds = sum(1 for c in ws["cmds"] if c == "C")
        cand_chevron = (
            ws["closed"]
            and perp_spread >= 3.2
            and 4.5 <= ws["span"] <= 28.0
            and (c_cmds >= 4 or (len(wpts) <= 5 and c_cmds == 0))
        )
        sub_meta.append({
            "ws": ws,
            "ca": ca,
            "cb": cb,
            "seg_len": seg_len,
            "cand_chevron": cand_chevron,
        })

    for i, sm in enumerate(sub_meta):
        is_chev = sm["cand_chevron"] and len(world_subs) >= 2
        if is_chev and sm["seg_len"] >= 4.0:
            ca, cb = sm["ca"], sm["cb"]
            other_pts = []
            for j, om in enumerate(sub_meta):
                if j != i:
                    other_pts.extend((om["ca"], om["cb"]))
            touches_a = any(math.hypot(op[0] - ca[0], op[1] - ca[1]) <= 2.6 for op in other_pts)
            touches_b = any(math.hypot(op[0] - cb[0], op[1] - cb[1]) <= 2.6 for op in other_pts)
            if touches_a and touches_b:
                # Corner elbow arc bridging two stem subpaths — keep as a stem segment!
                is_chev = False
        if is_chev:
            chevron_centers.append(sm["ws"]["center"])
        elif sm["seg_len"] >= 1.5:
            segs.append((sm["ca"], sm["cb"], sm["seg_len"]))

    # Build centerline graph and cluster proximate segment junctions
    graph_nodes: list[tuple[float, float]] = []

    def _get_node(pt: tuple[float, float], tol: float = 2.6) -> int:
        for i, gp in enumerate(graph_nodes):
            if math.hypot(gp[0] - pt[0], gp[1] - pt[1]) <= tol:
                return i
        graph_nodes.append(pt)
        return len(graph_nodes) - 1

    # Build segments' graph first, then initialize Union-Find components so _get_node indices stay valid
    adj: dict[int, dict[int, float]] = defaultdict(dict)
    raw_links: list[tuple[int, int]] = []
    for ca, cb, seg_len in segs:
        u = _get_node(ca)
        v = _get_node(cb)
        if u != v:
            w = min(adj[u].get(v, 1e18), seg_len)
            adj[u][v] = w
            adj[v][u] = w
            raw_links.append((u, v))

    parent = list(range(len(graph_nodes)))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for u, v in raw_links:
        ru, rv = _find(u), _find(v)
        if ru != rv:
            parent[ru] = rv

    # Bridge dash gaps iteratively across distinct components' degree-1 endpoints up to 14px
    while True:
        deg1 = [i for i in range(len(graph_nodes)) if len(adj[i]) == 1]
        best_pair: tuple[int, int, float] | None = None
        for i, u in enumerate(deg1):
            ru = _find(u)
            for v in deg1[i + 1 :]:
                if _find(v) == ru or v in adj[u]:
                    continue
                d = math.hypot(graph_nodes[u][0] - graph_nodes[v][0], graph_nodes[u][1] - graph_nodes[v][1])
                if d <= 14.0 and (best_pair is None or d < best_pair[2]):
                    best_pair = (u, v, d)
        if best_pair is None:
            break
        u, v, d = best_pair
        adj[u][v] = d
        adj[v][u] = d
        parent[_find(u)] = _find(v)

    deg1 = [i for i in range(len(graph_nodes)) if len(adj[i]) == 1]
    deg3 = [i for i in range(len(graph_nodes)) if len(adj[i]) >= 3]

    def _geodesic_farthest(start_idx: int, candidates: list[int]) -> int:
        dist: dict[int, float] = {start_idx: 0.0}
        q: deque[int] = deque([start_idx])
        # Shortest-path/BFS over tree-like stroke graph
        while q:
            cur = q.popleft()
            for nxt, w in adj[cur].items():
                nd = dist[cur] + w
                if nd < dist.get(nxt, 1e18):
                    dist[nxt] = nd
                    q.append(nxt)
        best_c = start_idx
        best_d = -1.0
        for c in candidates:
            if c in dist and dist[c] > best_d:
                best_d = dist[c]
                best_c = c
        return best_c

    # Case A: Single-piece chevron / filled arrowhead near one endpoint
    if chevron_centers and deg1:
        # Check whether distinct arrowheads appear at BOTH opposing ends (bidirectional)
        near_arrow_deg1: set[int] = set()
        for ac in chevron_centers:
            closest = min(deg1, key=lambda i: math.hypot(graph_nodes[i][0] - ac[0], graph_nodes[i][1] - ac[1]))
            if math.hypot(graph_nodes[closest][0] - ac[0], graph_nodes[closest][1] - ac[1]) <= 22.0:
                near_arrow_deg1.add(closest)
        if len(near_arrow_deg1) >= 2 and len(deg1) == 2:
            # True double-headed bidirectional vector -> preserve ambiguity / bidirectional flag
            return {
                "mode": "bidirectional",
                "resolved": False,
                "polyline_pts": all_poly_pts,
                "polyline_segs": all_poly_segs,
                "tail": None,
                "tip": None,
            }
        if len(near_arrow_deg1) == 1:
            tip_idx = next(iter(near_arrow_deg1))
            tail_cands = [i for i in deg1 if i != tip_idx]
            tail_idx = _geodesic_farthest(tip_idx, tail_cands) if tail_cands else tip_idx
            return {
                "mode": "chevron_subpath",
                "resolved": tail_idx != tip_idx,
                "polyline_pts": all_poly_pts,
                "polyline_segs": all_poly_segs,
                "tail": graph_nodes[tail_idx],
                "tip": graph_nodes[tip_idx],
            }

    # Case B: Split V-barbs (two short ~6-20px segments meeting at a deg-3 junction at the tip!)
    if deg3 and deg1:
        barb_junctions: list[tuple[int, list[int]]] = []
        for j in deg3:
            barbs = [
                i for i in deg1
                if math.hypot(graph_nodes[i][0] - graph_nodes[j][0], graph_nodes[i][1] - graph_nodes[j][1]) <= 22.0
                and j in adj[i]
            ]
            if len(barbs) >= 2:
                barb_junctions.append((j, barbs))
        if len(barb_junctions) >= 2:
            return {"mode": "bidirectional", "resolved": False, "polyline_pts": all_poly_pts, "polyline_segs": all_poly_segs, "tail": None, "tip": None}
        if len(barb_junctions) == 1:
            tip_j, barbs = barb_junctions[0]
            non_barbs = [i for i in deg1 if i not in barbs]
            if non_barbs:
                tail_idx = _geodesic_farthest(tip_j, non_barbs)
                return {
                    "mode": "split_v_barbs",
                    "resolved": True,
                    "polyline_pts": all_poly_pts,
                    "polyline_segs": all_poly_segs,
                    "tail": graph_nodes[tail_idx],
                    "tip": graph_nodes[tip_j],
                }

    # Case C: Non-dashed single-path outline without arrowhead metadata -> fail closed as unresolved!
    return {
        "mode": "unresolved",
        "resolved": False,
        "polyline_pts": all_poly_pts,
        "polyline_segs": all_poly_segs,
        "tail": None,
        "tip": None,
    }


# ---------------------------------------------------------------------------
# Evidence-Based Order-Independent Label Association (Task 5)
# ---------------------------------------------------------------------------

def semantic_connector_name(name: Any) -> str:
    s = _LABEL_PREFIX_RE.sub("", _clean_space(name))
    if not s or _GENERIC_LAYER_RE.match(s):
        return ""
    return s


def _norm_tok_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def min_box_to_polyline_dist(
    box: dict[str, float],
    pts: list[tuple[float, float]],
    segs: list[tuple[tuple[float, float], tuple[float, float]]] | None = None,
) -> float:
    """Minimum Euclidean distance from a label box to a connector's true contour segments."""
    if not pts and not segs:
        return 1e9
    bx, by = float(box["x"]), float(box["y"])
    bw, bh = float(box["w"]), float(box["h"])
    cx, cy = bx + bw / 2.0, by + bh / 2.0
    sample_box_pts = [(cx, cy), (bx, cy), (bx + bw, cy), (cx, by), (cx, by + bh)]
    best = 1e9
    for p in pts or []:
        d_pt = _dist_pt_to_box(p[0], p[1], box)
        if d_pt < best:
            best = d_pt
    seg_list = segs if segs is not None else [
        (pts[idx], pts[idx + 1])
        for idx in range(max(0, len(pts) - 1))
        if math.hypot(pts[idx + 1][0] - pts[idx][0], pts[idx + 1][1] - pts[idx][1]) <= 350.0
    ]
    for p, q in seg_list:
        for sx, sy in sample_box_pts:
            d_s = _point_to_seg_dist(sx, sy, p[0], p[1], q[0], q[1])
            if d_s < best:
                best = d_s
    return best


def associate_connector_labels(
    connectors: list[dict[str, Any]],
    labels: list[dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """Globally, symmetrically match connectors to text labels (traversal-order independent).

    Signals combined:
    1. Explicit ``CONNECTOR`` text / shared group text (already extracted before calling).
    2. Actual transformed polyline-to-label distance (not bbox center alone!).
    3. Non-generic layer-name affinity (``Arrow / <action>`` matching ``Label / <action>`` / text).
    4. Parallel separation via global sorted pairing (never mutates by traversal order!).
    5. Falls back to meaningful semantic connector layer name ONLY when ``Arrow / <action>``
       is explicitly non-generic AND no conflicting text is nearby; otherwise leaves label empty
       so unlabeled arrows fail closed.
    """
    candidates: list[tuple[float, float, bool, int, int]] = []
    for ci, conn in enumerate(connectors):
        if conn.get("explicit_label"):
            continue
        pts = conn.get("polyline_pts") or []
        psegs = conn.get("polyline_segs")
        if not pts and not psegs:
            box = conn.get("box")
            if box:
                pts = [
                    (box["x"], box["y"] + box["h"] / 2.0),
                    (box["x"] + box["w"] / 2.0, box["y"] + box["h"] / 2.0),
                    (box["x"] + box["w"], box["y"] + box["h"] / 2.0),
                ]
        sem_conn = _norm_tok_key(semantic_connector_name(conn.get("name")))
        for li, lbl in enumerate(labels):
            d = min_box_to_polyline_dist(lbl["box"], pts, psegs)
            sem_lbl_txt = _norm_tok_key(lbl.get("text") or "")
            sem_lbl_name = _norm_tok_key(semantic_connector_name(lbl.get("name")))
            sem_match = bool(sem_conn) and (sem_conn == sem_lbl_txt or sem_conn == sem_lbl_name)
            max_r = 220.0 if sem_match else 85.0
            if d <= max_r:
                # Strong semantic bonus so parallel crossing arrows never steal each other's labels
                cost = d - (1000.0 if sem_match else 0.0)
                # Deterministic tiebreak by distance then connector/label IDs (not traversal index)
                candidates.append((cost, d, sem_match, ci, li))

    candidates.sort(key=lambda item: (item[0], item[1], str(connectors[item[3]].get("id") or ""), str(labels[item[4]].get("id") or "")))

    matched_conn: dict[int, dict[str, Any]] = {}
    used_labels: set[int] = set()
    for _cost, d, sem_match, ci, li in candidates:
        if ci in matched_conn or li in used_labels:
            continue
        used_labels.add(li)
        matched_conn[ci] = {
            "label": labels[li]["text"],
            "label_node_id": labels[li].get("id"),
            "label_source": "semantic_polyline_match" if sem_match else "polyline_proximity",
            "distance_px": round(d, 2),
        }

    # Explicit semantic connector layer fallback only when no label box exists nearby
    for ci, conn in enumerate(connectors):
        if conn.get("explicit_label"):
            matched_conn[ci] = {
                "label": conn["explicit_label"],
                "label_node_id": conn.get("id"),
                "label_source": "connector_text",
                "distance_px": 0.0,
            }
        elif ci not in matched_conn:
            layer_sem = semantic_connector_name(conn.get("name"))
            if layer_sem:
                matched_conn[ci] = {
                    "label": layer_sem,
                    "label_node_id": conn.get("id"),
                    "label_source": "connector_layer_name",
                    "distance_px": 0.0,
                }
            else:
                matched_conn[ci] = {
                    "label": "",
                    "label_node_id": None,
                    "label_source": "missing",
                    "distance_px": None,
                }
    return matched_conn
