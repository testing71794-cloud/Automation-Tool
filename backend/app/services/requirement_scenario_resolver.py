"""Disabled standalone non-approved categories per Final Universal Test Case Generation Standard.

Only four generation categories are permitted across ALL existing and future projects:
  1. UI Verification
  2. Positive / Negative (Functional)
  3. Field Validation
  4. Transition

Standalone Interruption, Recovery, Persistence, Connectivity, Hardware, Permission,
Integration, Edge, and Additional categories are permanently disabled. Any explicitly
required behavior from approved requirements belongs under Positive or Negative functional.
"""
from __future__ import annotations

from typing import Any


def build_requirement_driven_non_input_candidates(**_kwargs: Any) -> list[dict[str, Any]]:
    """Permanently returns [] — no standalone categories outside the 4 approved categories."""
    return []
