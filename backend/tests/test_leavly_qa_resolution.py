"""LEAVLY QA resolution answers and Sense contamination sanitizer."""
from __future__ import annotations

from app.services.leavly_qa_resolution import ANSWERS, _sanitize_evidence, SENSE_CONTAMINATION_MARKERS
from app.models import QAClarification


def test_answers_cover_all_sixty_six_ids():
    assert len(ANSWERS) == 66
    assert min(ANSWERS) == 1832 and max(ANSWERS) == 1897
    assert sum(1 for v in ANSWERS.values() if v["kind"] == "na") == 22
    assert sum(1 for v in ANSWERS.values() if v["kind"] == "answered") == 44


def test_sanitize_removes_sense_knowledge_refs():
    row = QAClarification(
        project_id=8,
        question_key="scenario-evidence-qa:test",
        category="navigation",
        question="demo",
        evidence_json=(
            '{"screen_code":"dashboard","evidence_refs":['
            '"figma_screen_node:src:leavly:dashboard",'
            '"knowledge:data/artifacts/APP_KNOWLEDGE.md#printer",'
            '"knowledge:data/suite_build/automation_cache/dfd_nav_map.md#overview"]}'
        ),
        reason="printer connectivity",
        status="open",
    )
    assert _sanitize_evidence(row) is True
    import json

    payload = json.loads(row.evidence_json or "{}")
    refs = " ".join(payload.get("evidence_refs") or [])
    assert "APP_KNOWLEDGE" not in refs
    assert "dfd_nav_map" not in refs
    assert "src:leavly:dashboard" in refs
    assert payload.get("contamination_removed") is True
    assert "APP_KNOWLEDGE.md" in SENSE_CONTAMINATION_MARKERS
