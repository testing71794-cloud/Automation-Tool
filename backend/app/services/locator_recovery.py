"""Assisted locator recovery (§13) — deterministic suggestions only; never auto-approve."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

_APPROVAL_DISCLAIMER = (
    "Suggestions are advisory only. Approve a candidate via locator verify/update APIs; "
    "execution and script_generator never substitute locators silently."
)

_STRATEGY_ATTR: dict[str, tuple[str, ...]] = {
    "ACCESSIBILITY_ID": ("content-desc", "name", "contentDescription"),
    "ID": ("resource-id", "resourceId"),
    "ANDROID_UIAUTOMATOR": ("resource-id", "content-desc", "text", "class"),
    "CLASS_NAME": ("class",),
    "XPATH": (),
}

_ATTR_NORMALIZE = {
    "resource-id": "resource_id",
    "content-desc": "content_desc",
    "contentDescription": "content_desc",
    "resourceId": "resource_id",
}


@dataclass(frozen=True)
class HierarchyNode:
    attrs: dict[str, str]
    path: str

    def locator_pairs(self, platform: str) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        rid = self.attrs.get("resource-id") or self.attrs.get("resourceId")
        if rid:
            out.append(("ID", rid))
        desc = self.attrs.get("content-desc") or self.attrs.get("name") or self.attrs.get("contentDescription")
        if desc:
            out.append(("ACCESSIBILITY_ID", desc))
        text = self.attrs.get("text", "")
        if text.strip():
            out.append(("ACCESSIBILITY_ID", text.strip()))
        cls = self.attrs.get("class", "")
        if cls:
            out.append(("CLASS_NAME", cls))
        if platform == "android" and (rid or desc or self.attrs.get("text")):
            parts = []
            if cls:
                parts.append(f'new UiSelector().className("{cls}")')
            if rid:
                parts.append(f'new UiSelector().resourceId("{rid}")')
            if desc:
                parts.append(f'new UiSelector().description("{desc}")')
            if parts:
                out.append(("ANDROID_UIAUTOMATOR", "".join(parts)))
        return out


def _normalize_strategy(strategy: str) -> str:
    s = (strategy or "").strip().upper().replace("-", "_")
    if s in {"CONTENT_DESC", "ACCESSIBILITYID"}:
        return "ACCESSIBILITY_ID"
    if s in {"RESOURCE_ID", "RESOURCEID"}:
        return "ID"
    return s


def _parse_hierarchy(hierarchy_xml: str) -> list[HierarchyNode]:
    root = ET.fromstring(hierarchy_xml.strip())
    nodes: list[HierarchyNode] = []

    def walk(el: ET.Element, prefix: str) -> None:
        idx = el.attrib.get("index", "0")
        path = f"{prefix}/{el.tag}[{idx}]"
        attrs = {k: v for k, v in el.attrib.items() if v}
        nodes.append(HierarchyNode(attrs=attrs, path=path))
        for child in el:
            walk(child, path)

    walk(root, "")
    return nodes


def _stale_attributes(strategy: str, value: str) -> dict[str, str]:
    strategy = _normalize_strategy(strategy)
    value = (value or "").strip()
    out: dict[str, str] = {"strategy": strategy, "value": value}
    if strategy == "ACCESSIBILITY_ID":
        out["content_desc"] = value
    elif strategy == "ID":
        out["resource_id"] = value
    elif strategy == "CLASS_NAME":
        out["class"] = value
    return out


def _tokenize(text: str) -> set[str]:
    return {t for t in re.split(r"[^A-Za-z0-9_]+", text.lower()) if len(t) > 1}


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    al, bl = a.lower(), b.lower()
    if al in bl or bl in al:
        return 0.85
    ta, tb = _tokenize(a), _tokenize(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    return inter / max(len(ta), len(tb))


def _count_value_occurrences(nodes: list[HierarchyNode], strategy: str, value: str) -> int:
    n = 0
    for node in nodes:
        for st, val in node.locator_pairs("android"):
            if st == strategy and val == value:
                n += 1
    return n


def suggest_recovery_candidates(
    *,
    hierarchy_xml: str,
    stale_strategy: str,
    stale_value: str,
    element_key: str | None = None,
    platform: str = "android",
) -> dict[str, Any]:
    """Return ranked locator candidates; always requires human approval."""
    platform = (platform or "android").lower()
    stale_strategy = _normalize_strategy(stale_strategy)
    stale_value = (stale_value or "").strip()
    if not hierarchy_xml.strip():
        raise ValueError("hierarchy_xml is required")
    if not stale_value:
        raise ValueError("stale_value is required")

    nodes = _parse_hierarchy(hierarchy_xml)
    stale_attrs = _stale_attributes(stale_strategy, stale_value)
    attr_keys = _STRATEGY_ATTR.get(stale_strategy, ())

    scored: dict[tuple[str, str], dict[str, Any]] = {}

    def add_candidate(strategy: str, value: str, score: int, rationale: str) -> None:
        if not value:
            return
        key = (strategy, value)
        prev = scored.get(key)
        if prev is None or score > prev["score"]:
            unique = _count_value_occurrences(nodes, strategy, value) == 1
            scored[key] = {
                "strategy": strategy,
                "value": value,
                "score": score,
                "rationale": rationale,
                "unique": unique,
                "hierarchy_path": prev["hierarchy_path"] if prev else None,
            }

    # Exact attribute matches for stale strategy
    for node in nodes:
        for attr in attr_keys:
            raw = node.attrs.get(attr)
            if not raw:
                continue
            if raw == stale_value:
                for st, val in node.locator_pairs(platform):
                    if val == stale_value or (st == stale_strategy and val == stale_value):
                        add_candidate(st, val, 100, f"Exact match on @{attr} at {node.path}")
            else:
                sim = _similarity(raw, stale_value)
                if sim >= 0.85:
                    for st, val in node.locator_pairs(platform):
                        if st == stale_strategy or (st == "ACCESSIBILITY_ID" and stale_strategy == "ACCESSIBILITY_ID"):
                            add_candidate(
                                st,
                                val,
                                int(70 + sim * 25),
                                f"Near match on @{attr} ({raw!r}) at {node.path}",
                            )
                        elif sim >= 0.9:
                            add_candidate(st, val, int(60 + sim * 20), f"Related node @{attr} at {node.path}")

    if element_key:
        ek = element_key.lower()
        for node in nodes:
            for attr in ("resource-id", "content-desc", "text", "class"):
                raw = node.attrs.get(attr, "")
                if ek in raw.lower():
                    for st, val in node.locator_pairs(platform):
                        add_candidate(st, val, 55, f"element_key {element_key!r} hinted by @{attr}")

    # Fallback: fuzzy match on primary stale attribute
    for node in nodes:
        for st, val in node.locator_pairs(platform):
            sim = _similarity(val, stale_value)
            if sim >= 0.75:
                add_candidate(st, val, int(50 + sim * 30), f"Fuzzy value match at {node.path}")

    ordered = sorted(scored.values(), key=lambda c: (-c["score"], c["strategy"], c["value"]))
    # Deterministic cap
    candidates = ordered[:20]

    return {
        "stale": {"strategy": stale_strategy, "value": stale_value, "element_key": element_key},
        "candidates": candidates,
        "requires_approval": True,
        "auto_substitute": False,
        "disclaimer": _APPROVAL_DISCLAIMER,
        "parsed_node_count": len(nodes),
    }