"""Validated JSON output schemas for every AI task (no locator fields anywhere by design)."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class _Out(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class DfdEdgeOut(_Out):
    from_: str = Field(alias="from", min_length=1, max_length=512)
    to: str = Field(min_length=1, max_length=512)
    label: str = ""
    dashed: bool = False


class DfdExtractionOut(_Out):
    starting_point: str | None = None
    screens: list[str] = Field(default_factory=list)
    edges: list[DfdEdgeOut] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class QaSuggestionItem(_Out):
    id: int
    answer: str = Field(max_length=2000)
    screen_id: int | None = None
    reasoning: str = Field(default="", max_length=4000)
    model_confidence: float | None = None


class QaSuggestionBatchOut(_Out):
    suggestions: list[QaSuggestionItem] = Field(default_factory=list)


class TestCaseFinding(_Out):
    case_id: str | None = None
    issue_type: str = Field(description="duplicate|conflict|missing_negative|missing_boundary|missing_ui|nav_path|quality|improvement|other")
    severity: str = Field(default="medium", description="low|medium|high")
    description: str = Field(max_length=2000)
    recommendation: str = Field(default="", max_length=2000)
    original_objective: str = Field(default="", max_length=1000)
    original_steps: list[str] = Field(default_factory=list)
    improved_steps: list[str] = Field(default_factory=list)
    original_expected: str = Field(default="", max_length=2000)
    improved_expected: str = Field(default="", max_length=2000)
    evidence: str = Field(default="", max_length=1000)
    approval_impact: str = Field(default="none", max_length=200)


class GapCase(_Out):
    screen: str = Field(max_length=512)
    title: str = Field(max_length=512)
    case_type: str = Field(description="positive|negative|boundary|functional|ui")
    preconditions: str = Field(default="", max_length=2000)
    steps: list[str] = Field(default_factory=list)
    expected: str = Field(default="", max_length=2000)
    evidence: str = Field(default="", max_length=1000, description="Which supplied evidence supports this case")


class TestCaseReviewOut(_Out):
    summary: str = Field(default="", max_length=4000)
    findings: list[TestCaseFinding] = Field(default_factory=list)
    gap_cases: list[GapCase] = Field(default_factory=list)


class ScriptIssue(_Out):
    severity: str = "medium"
    line_hint: str | None = Field(default=None, max_length=300)
    description: str = Field(max_length=2000)
    recommendation: str = Field(default="", max_length=2000)


class ScriptReviewOut(_Out):
    verdict: str = Field(description="pass|issues")
    summary: str = Field(default="", max_length=4000)
    issues: list[ScriptIssue] = Field(default_factory=list)


class FailureAnalysisOut(_Out):
    root_cause_category: str = Field(description="product_bug|locator_mismatch|navigation|timing|environment|test_data|script_defect|unknown")
    explanation: str = Field(max_length=4000)
    evidence: list[str] = Field(default_factory=list)
    suggested_resolution: list[str] = Field(default_factory=list)
    confidence: float | None = None


class ReportSummaryOut(_Out):
    summary: str = Field(max_length=6000)
    highlights: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    next_actions: list[str] = Field(default_factory=list)


class ExplanationOut(_Out):
    explanation: str = Field(max_length=6000)
    likely_causes: list[str] = Field(default_factory=list)
    suggested_resolution: list[str] = Field(default_factory=list)
    qa_questions: list[str] = Field(default_factory=list)
