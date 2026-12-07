"""Shared processing-priority helper used by every AI call site.

Order (strict): 1 deterministic → 2 approved KB → 3 Figma + approved DFD → 4 previous approved QA
answers → 5 Cursor AI → 6 optional Gemini fallback → 7 manual QA. AI is only invoked when every
evidence layer returned ``None`` (unresolved); providers 5/6 are ordered inside ``run_ai_task``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from app.services.ai.service import AiOutcome

Layer = Callable[[], Any]

EVIDENCE_LAYERS = ("deterministic", "approved_kb", "figma_dfd", "previous_qa")


@dataclass
class PriorityResult:
    resolved_by: str
    result: Any = None
    ai: AiOutcome | None = None
    trace: list[dict[str, Any]] = field(default_factory=list)

    @property
    def needs_manual_qa(self) -> bool:
        return self.resolved_by == "manual_qa"

    def to_dict(self) -> dict[str, Any]:
        return {
            "resolved_by": self.resolved_by,
            "result": self.result,
            "ai": self.ai.to_dict() if self.ai else None,
            "trace": self.trace,
            "needs_manual_qa": self.needs_manual_qa,
        }


def resolve_with_priority(
    *,
    deterministic: Layer | None = None,
    approved_kb: Layer | None = None,
    figma_dfd: Layer | None = None,
    previous_qa: Layer | None = None,
    ai: Callable[[], AiOutcome] | None = None,
) -> PriorityResult:
    layers = {"deterministic": deterministic, "approved_kb": approved_kb, "figma_dfd": figma_dfd, "previous_qa": previous_qa}
    trace: list[dict[str, Any]] = []
    for name in EVIDENCE_LAYERS:
        fn = layers[name]
        if fn is None:
            trace.append({"layer": name, "result": "not_applicable"})
            continue
        value = fn()
        if value is not None:
            trace.append({"layer": name, "result": "resolved"})
            return PriorityResult(resolved_by=name, result=value, trace=trace)
        trace.append({"layer": name, "result": "unresolved"})
    if ai is not None:
        outcome = ai()
        trace.append({"layer": "ai", "result": outcome.status, "provider": outcome.provider, "model": outcome.model})
        if outcome.ok:
            source = "gemini_ai" if outcome.provider == "gemini" else "cursor_ai"
            return PriorityResult(resolved_by=source, result=outcome.data, ai=outcome, trace=trace)
        return PriorityResult(resolved_by="manual_qa", ai=outcome, trace=trace)
    trace.append({"layer": "ai", "result": "not_applicable"})
    return PriorityResult(resolved_by="manual_qa", trace=trace)
