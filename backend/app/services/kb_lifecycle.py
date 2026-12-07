"""Knowledge-base lifecycle: categories, QA-answer persistence, global rules, revalidation (zero AI).

* Every approved QA answer is stored as knowledge (scope, evidence, version, applicability and the
  Figma/DFD dependency fingerprints it was approved against).
* Project-scoped knowledge never leaves its project; global rules require an authorized approver
  and never carry project-specific screen answers.
* When Figma or the approved DFD changes, only answers whose own screen fingerprint / DFD edges
  changed are flagged ``needs_revalidation``.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import DfdNavigationEdge, KnowledgeRecord, QAClarification, Screen

KB_CATEGORIES = {
    "global_automation_standards": "Global automation standards",
    "project_requirements": "Project-specific requirements",
    "navigation_rules": "Navigation rules",
    "application_behavior": "Application behavior",
    "validation_rules": "Validation rules",
    "qa_answers": "Previously answered QA questions",
    "automation_execution_standards": "Automation execution standards",
    "figma_locator_standards": "Figma locator standards",
}
_CLARIFICATION_TO_KB = {
    "navigation": "navigation_rules",
    "screen_mapping": "navigation_rules",
    "locator": "figma_locator_standards",
    "business_logic": "application_behavior",
    "validation": "validation_rules",
    "input_validation": "validation_rules",
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        val = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default
    return val if isinstance(val, type(default)) else default


def _dumps(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False, default=str)


def kb_category_for(record: KnowledgeRecord) -> str:
    if record.kb_category:
        return record.kb_category
    cat = (record.category or "").lower()
    if cat.startswith("navigation") or cat.startswith("dfd"):
        return "navigation_rules"
    if cat.startswith("locators") or "locator" in cat:
        return "figma_locator_standards"
    if cat.startswith("requirements"):
        return "project_requirements" if record.project_id else "global_automation_standards"
    if cat.startswith("app"):
        return "application_behavior"
    if "execution" in cat:
        return "automation_execution_standards"
    if "validation" in cat:
        return "validation_rules"
    return "global_automation_standards" if record.project_id is None else "project_requirements"


def screen_fingerprint(db: Session, screen_id: int | None) -> str | None:
    if screen_id is None:
        return None
    s = db.get(Screen, screen_id)
    if s is None:
        return None
    return hashlib.sha256(f"{s.figma_node_id}|{s.name}|{s.fingerprint or ''}".encode("utf-8")).hexdigest()[:24]


def dfd_edges_hash(db: Session, project_id: int, screen_id: int | None) -> str | None:
    from app.services.dfd_navigation import approved_version

    v = approved_version(db, project_id)
    if v is None or screen_id is None:
        return None
    rows = db.scalars(
        select(DfdNavigationEdge).where(
            DfdNavigationEdge.version_id == v.id,
            or_(DfdNavigationEdge.source_screen_id == screen_id, DfdNavigationEdge.target_screen_id == screen_id),
        )
    ).all()
    sig = sorted(f"{e.source_screen_id}>{e.target_screen_id}|{e.label or ''}|{e.edge_type}" for e in rows)
    return hashlib.sha256("\n".join(sig).encode("utf-8")).hexdigest()[:24]


def _dependencies(db: Session, row: QAClarification) -> dict[str, Any]:
    from app.services.dfd_navigation import approved_version

    v = approved_version(db, row.project_id)
    return {
        "screen_id": row.screen_id,
        "screen_fingerprint": screen_fingerprint(db, row.screen_id),
        "dfd_version_id": v.id if v else None,
        "dfd_sha256": v.sha256 if v else None,
        "dfd_edges_hash": dfd_edges_hash(db, row.project_id, row.screen_id),
    }


def record_qa_answer_knowledge(db: Session, row: QAClarification, *, actor: str) -> KnowledgeRecord:
    """Upsert the project-scoped knowledge record for an approved QA answer (flushes; caller commits)."""
    from app.services.navigation_resolver import question_hash

    meta = _loads(row.answer_meta_json, {})
    seed_key = f"project:{row.project_id}:qa:{row.question_key}"[:512]
    rec = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == seed_key))
    answer = (row.answer or "").strip()
    evidence = {
        "answer": answer,
        "resolution_source": meta.get("resolution_source") or "Manual QA Approval",
        "clarification_evidence": _loads(row.evidence_json, {}),
        "resolution_evidence": meta.get("resolution_evidence"),
        "ai_suggestion_id": meta.get("ai_suggestion_id"),
        "approved_by": row.approved_by or actor,
        "approved_at": (row.approved_at or _utcnow()).isoformat(),
    }
    applicability = {
        "project_id": row.project_id,
        "clarification_id": row.id,
        "question_key": row.question_key,
        "question_hash": question_hash(row.question),
        "category": row.category,
        "screen_id": row.screen_id,
        "figma_node_id": row.figma_node_id,
        "to_screen_id": meta.get("to_screen_id"),
    }
    body = f"Q: {row.question}\nA: {answer}\nResolution source: {evidence['resolution_source']}"
    if rec is None:
        rec = KnowledgeRecord(
            project_id=row.project_id,
            scope="project",
            source=f"qa_clarifications:QA-{row.id:04d}",
            version="1",
            category="qa:answers",
            kb_category="qa_answers",
            title=f"QA-{row.id:04d}: {row.question[:480]}",
            body=body[:4000],
            summary=answer[:280],
            approval_status="approved",
            confidence=1.0,
            evidence_ref=f"QA-{row.id:04d}",
            seed_key=seed_key,
        )
        db.add(rec)
    elif rec.body != body[:4000]:
        rec.version = str(int(rec.version or "1") + 1) if (rec.version or "1").isdigit() else "2"
        rec.body = body[:4000]
        rec.summary = answer[:280]
    rec.evidence_json = _dumps(evidence)
    rec.applicability_json = _dumps(applicability)
    rec.dependency_json = _dumps(_dependencies(db, row))
    rec.revalidation_status = "current"
    db.flush()
    return rec


def save_answer_as_knowledge(
    db: Session,
    row: QAClarification,
    *,
    scope: str,
    actor: str,
    kb_category: str | None = None,
    title: str | None = None,
) -> KnowledgeRecord:
    """Explicit 'Save to Project KB' / 'Save as Global Knowledge Rule' (caller enforces RBAC)."""
    from app.services.knowledge import contains_blocked_secrets
    from app.services.navigation_resolver import question_hash

    if row.status != "approved" or not (row.answer or "").strip():
        raise ValueError("Only approved QA answers can be saved to the knowledge base.")
    cat = kb_category or _CLARIFICATION_TO_KB.get(row.category, "application_behavior")
    if cat not in KB_CATEGORIES:
        raise ValueError(f"Unknown knowledge category '{cat}'.")
    text = f"{row.question}\n{row.answer}"
    if contains_blocked_secrets(text):
        raise ValueError("Refusing to store content that looks like secrets or credentials.")
    if scope == "project":
        rec = record_qa_answer_knowledge(db, row, actor=actor)
        rec.kb_category = "qa_answers"
        db.commit()
        return rec
    if scope != "global":
        raise ValueError("scope must be 'project' or 'global'")
    meta = _loads(row.answer_meta_json, {})
    if meta.get("to_screen_id") is not None or row.category in ("screen_mapping",):
        raise ValueError(
            "Screen-specific answers cannot become global rules (they would leak project data); save to the project KB instead."
        )
    qh = question_hash(row.question)
    seed_key = f"global:qa-rule:{qh}"
    rec = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == seed_key))
    body = f"Rule: {row.answer.strip()}\nOriginating question: {row.question}"
    if rec is None:
        rec = KnowledgeRecord(project_id=None, scope="global", seed_key=seed_key, version="1", category=f"global:{cat}")
        db.add(rec)
    else:
        rec.version = str(int(rec.version) + 1) if (rec.version or "").isdigit() else "2"
    rec.source = f"Approved by {actor} from project {row.project_id} QA-{row.id:04d}"
    rec.kb_category = cat
    rec.title = (title or f"Global rule: {row.question[:200]}")[:512]
    rec.body = body[:4000]
    rec.summary = row.answer.strip()[:280]
    rec.approval_status = "approved"
    rec.confidence = 1.0
    rec.evidence_ref = f"QA-{row.id:04d}"
    rec.evidence_json = _dumps({"answer": row.answer.strip(), "resolution_source": meta.get("resolution_source"), "approved_by": actor})
    rec.applicability_json = _dumps({"question_hash": qh, "category": row.category, "scope": "global"})
    rec.revalidation_status = "current"
    db.commit()
    db.refresh(rec)
    return rec


def detect_outdated_answers(db: Session, project_id: int) -> dict[str, Any]:
    """Flag project QA answers whose own Figma screen or approved-DFD edges changed since approval."""
    from app.services.qa_clarifications import _append_history

    flagged: list[int] = []
    checked = 0
    for rec in db.scalars(
        select(KnowledgeRecord).where(KnowledgeRecord.project_id == project_id, KnowledgeRecord.kb_category == "qa_answers")
    ).all():
        dep = _loads(rec.dependency_json, {})
        sid = dep.get("screen_id")
        if sid is None:
            continue
        checked += 1
        reasons = []
        fp_now = screen_fingerprint(db, sid)
        if dep.get("screen_fingerprint") and fp_now != dep.get("screen_fingerprint"):
            reasons.append("Figma screen changed")
        dfd_now = dfd_edges_hash(db, project_id, sid)
        if dep.get("dfd_edges_hash") is not None and dfd_now is not None and dfd_now != dep.get("dfd_edges_hash"):
            reasons.append("Approved DFD navigation for this screen changed")
        if not reasons or rec.revalidation_status == "needs_revalidation":
            continue
        rec.revalidation_status = "needs_revalidation"
        flagged.append(rec.id)
        cid = _loads(rec.applicability_json, {}).get("clarification_id")
        q = db.get(QAClarification, cid) if cid else None
        if q is not None and q.project_id == project_id:
            meta = _loads(q.answer_meta_json, {})
            meta["revalidation_required"] = True
            meta["revalidation_reasons"] = reasons
            q.answer_meta_json = _dumps(meta)
            _append_history(q, "revalidation_requested", "system", "; ".join(reasons))
    db.commit()
    return {"checked": checked, "flagged": len(flagged), "flagged_knowledge_ids": flagged}


def list_kb_categories(db: Session, project_id: int) -> dict[str, Any]:
    counts = {k: 0 for k in KB_CATEGORIES}
    needs_reval = 0
    for rec in db.scalars(
        select(KnowledgeRecord).where(or_(KnowledgeRecord.project_id.is_(None), KnowledgeRecord.project_id == project_id))
    ).all():
        counts[kb_category_for(rec)] = counts.get(kb_category_for(rec), 0) + 1
        if rec.revalidation_status == "needs_revalidation":
            needs_reval += 1
    return {
        "categories": [{"key": k, "label": v, "count": counts.get(k, 0)} for k, v in KB_CATEGORIES.items()],
        "needs_revalidation": needs_reval,
    }
