"""Knowledge base: deterministic seed from on-disk docs, keyword search (no AI)."""
from __future__ import annotations

import json
import re
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import DATA_DIR, ROOT_DIR, settings
from app.models import KnowledgeRecord

RESOLUTION_SOURCE_KB_RULE = "Approved Knowledge Base Rule"
PERMANENT_NAV_ERROR_RULE_KEY = "kb:permanent-rule:error-navigation-same-screen"
PERMANENT_NAV_ERROR_RULE_TITLE = (
    "Permanent Navigation Rule — Validation Errors & Unsuccessful Actions Remain on Source Screen"
)
PERMANENT_NAV_ERROR_RULE_BODY = (
    "Permanent cross-project navigation rules governing navigation mapping, QA clarifications, "
    "test case generation, Appium Python scripts, and automation execution:\n\n"
    "- For validation errors, negative scenarios, or unsuccessful actions, the destination screen "
    "must remain the same as the source screen by default.\n"
    "- Verify the expected error message and confirm that no unintended navigation occurs.\n"
    "- Successful actions must follow the destination defined in Figma.\n"
    "- If an exception is explicitly documented, follow the documented behavior. "
    "If unclear, ask QA instead of assuming.\n\n"
    "Resolution Source: Approved Knowledge Base Rule"
)

NAV_PATH_RULE_ID = "NAV-PATH-001"
NAV_PATH_RULE_KEY = "kb:permanent-rule:nav-path-001-self-contained-launch-path"
NAV_PATH_RULE_TITLE = (
    "NAV-PATH-001 — Every Test Case Is Self-Contained with the Complete Launch-to-Target Navigation Path"
)
NAV_PATH_RULE_BODY = (
    "Permanent rule NAV-PATH-001 (all current and future projects) governing manual test cases, "
    "Appium Python scripts, and execution planning:\n\n"
    "- Every individual test case is self-contained: it includes the complete navigation path from "
    "application launch to the target screen, followed by the test actions and expected results.\n"
    "- Start every case with clean-state app initialization and app launch.\n"
    "- Reach the target screen through approved actionable transitions (tap, swipe, input, select, back, "
    "automatic transitions) and minimum necessary synchronization — do NOT verify intermediate screen UI elements.\n"
    "- Follow the exact navigation sequence from Figma and QA-approved requirements; locators and screen "
    "mappings come strictly from Figma.\n"
    "- Never use generic steps such as 'Navigate to Login', 'Open Sign Up screen' or 'Go to Settings'; never "
    "omit navigation steps because another case already contains them.\n"
    "- Generated Appium Python scripts implement or reference the complete executable navigation path.\n"
    "- Continuous journey execution may reuse the current verified app state to avoid needless relaunches, "
    "without removing navigation steps from the manual cases.\n"
    "- Missing or ambiguous navigation (including swipe direction) is asked to QA, never assumed; affected "
    "cases are blocked with a pending QA clarification reference.\n"
    "- Unsuccessful actions verify the expected error and that the destination stays on the source screen "
    "unless explicitly documented otherwise (kb:permanent-rule:error-navigation-same-screen).\n\n"
    "Resolution Source: Approved Knowledge Base Rule"
)

TC_SEQ_RULE_ID = "TC-SEQ-001"
TC_SEQ_RULE_KEY = "kb:permanent-rule:test-case-sequence-figma-dfd-qa"
TC_SEQ_RULE_TITLE = (
    "TC-SEQ-001 — Test Cases Follow the Application Navigation Sequence (Figma → Approved DFD → QA) "
    "and Verify Every Screen Element"
)
TC_SEQ_RULE_BODY = (
    "Permanent rule TC-SEQ-001 (all current and future projects/applications) governing test case "
    "generation, approval, Appium Python script generation and execution planning:\n\n"
    "- Test cases are created and ordered in the application's navigation sequence, from the launch screen "
    "through the confirmed navigation graph (sequence_index per case; case IDs are never renumbered).\n"
    "- Sequence source priority: Figma (prototype connections, flowStartingPoints, prototype start node) → "
    "approved DFD (start edge, edge order) → QA clarification. Missing, ambiguous or conflicting order is asked "
    "to QA with the candidate orders and evidence — never assumed.\n"
    "- Within a screen: comprehensive UI case first, then navigation, functional, positive, negative, boundary "
    "and error cases.\n"
    "- Every case contains the actionable launch-to-target transition path "
    "(NAV-PATH-001, kb:permanent-rule:nav-path-001-self-contained-launch-path); intermediate screens are "
    "traversed via approved actions and minimum sync without independent intermediate assertions.\n"
    "- UI Verification cases verify ONLY applicable target-screen elements that have a valid Figma-sourced or "
    "approved developer-provided locator (SoftAssertionCollector, UI-LOC-001). Ordinary elements without valid "
    "locators are tracked separately as informational exclusions and never block automation or readiness.\n"
    "- Unsuccessful actions stay on the source screen (NAV-ERROR-STAY-001, "
    "kb:permanent-rule:error-navigation-same-screen).\n"
    "- Navigation resolution priority: Figma → approved DFD → approved project requirements → previous QA "
    "answers → global KB rules → AI suggestions (QA approval required) → manual QA.\n"
    "- Enforced at approval, script generation and execution readiness.\n\n"
    "Resolution Source: Approved Knowledge Base Rule"
)

TC_GEN_UNIV_RULE_ID = "TC-GEN-UNIV-001"
TC_GEN_UNIV_RULE_KEY = "kb:permanent-rule:universal-test-case-generation-standard"
TC_GEN_UNIV_RULE_TITLE = (
    "TC-GEN-UNIV-001 — Single Authoritative Universal Test Case Generation & Execution Standard"
)
TC_GEN_UNIV_RULE_BODY = (
    "TC-GEN-UNIV-001 v4 — evidence-driven universal mobile functional scenario generation and platform automation for all projects. "
    "Preserve UI Verification (one consolidated case per screen/state/platform), Positive, Negative, Field Validation, "
    "and Transition coverage. Also generate independent Functional/Business Logic, Boundary, Edge, State-based, "
    "Multi-step, Error Handling, Recovery, Permission, Lifecycle, Interruption, Session/Data Persistence, Network, "
    "Integration, Device/OS Compatibility, and evidence-backed Hardware scenarios. These are scenario_type families; "
    "keep canonical test_type labels stable.\n\n"
    "Read both structured scenario_cases and approved structured or unstructured evidence from Figma screens/elements, "
    "approved DFD edges, approved/verified RequirementMapping, approved QA answers, applicable approved/verified KB, "
    "and confirmed navigation flows. Deterministically extract explicit conditions, actions, outcomes, states, "
    "constraints and dependencies first; correlate references across sources. When semantic interpretation is needed, "
    "the optional scenario_interpretation AI module may use only compact evidence through run_ai_task. AI output is "
    "accepted only with locally verified source references and exact supporting quotes, then checked deterministically; "
    "it never supplies a locator, platform scope, boundary, test value, action, or expected outcome absent from evidence. "
    "Structured scenario payloads are an output contract, not a user prerequisite. Every candidate needs a stable ID, "
    "type, title, steps, expected results, and source trace. Ask contextual, idempotent QA questions only when an "
    "approved source documents behavior but omits a trigger/outcome or conflicts with another approved source. Do not "
    "ask generic family-wide questions or require users to author structured scenario JSON. Never emit a candidate "
    "while its evidence is conflicting or insufficient.\n\n"
    "Use confirmed requirements only for equivalence partitions and min/max boundaries. Never invent business rules, "
    "test values, expected outcomes, or locators. Deduplicate by normalized scenario fingerprint and existing active "
    "inventory while preserving approved history. Derive Android/iOS applicability before navigation. Automation "
    "requires a complete supported Appium recipe and exact usable platform-specific Figma/developer/QA-approved "
    "locators for that platform; missing required locators are Pending Locators and must be reassessed when mappings "
    "change, not permanently Manual Only. Keep Android and iOS eligibility independent. Generate scripts for every "
    "eligible platform regardless of selected execution platform, device, or Appium availability; execution alone "
    "skips opposite-platform cases. Manual validity, automation feasibility, locator presence, and runtime readiness "
    "remain independent. Generation never depends on a connected device.\n\n"
    "Accessibility, Performance, Security, and Usability test case generation are explicitly excluded. No specialist "
    "tools or assertions are introduced for those categories.\n\nResolution Source: Approved Knowledge Base Rule"
)

AI_PROVIDER_RULE_KEY = "kb:permanent-rule:ai-provider-cursor-primary"
AI_PRIORITY_RULE_KEY = "kb:permanent-rule:ai-processing-priority"
AI_KB_RULES = (
    (
        AI_PROVIDER_RULE_KEY,
        "AI Provider Rule — Cursor AI Primary, Gemini Optional Fallback",
        "Permanent rule for all projects and modules:\n\n"
        "- Cursor AI (Cursor SDK, configured in Settings → AI Configuration) is the primary runtime AI provider; "
        "Google Gemini is an optional fallback used only when enabled and Cursor is unavailable or out of quota.\n"
        "- Runtime AI receives only explicit, authorized, compact analysis inputs (JSON / images) — never repository "
        "source, the database, credentials, devices or other projects — and runs isolated (empty working directory, "
        "no tools, no MCP, no shell). Outputs are schema-validated; AI never edits code, commits or runs commands.\n"
        "- AI output is a suggestion with evidence that requires QA Accept / Edit / Reject. AI never fabricates, "
        "replaces or infers locators, and never silently modifies approved cases, navigation or execution results.\n"
        "- Tokens and cost are recorded only when reported by the provider; API keys are stored encrypted and masked.",
    ),
    (
        AI_PRIORITY_RULE_KEY,
        "AI Processing Priority — Deterministic First, AI Last Before Manual QA",
        "Permanent processing order for every portal decision:\n\n"
        "1. Deterministic logic\n2. Approved Knowledge Base rules\n3. Figma data and approved DFD\n"
        "4. Previously approved QA answers\n5. Cursor AI\n6. Gemini fallback (if enabled)\n"
        "7. Manual QA clarification\n\n"
        "AI is invoked only when layers 1–4 cannot resolve the item; the resolving layer is recorded with each result.",
    ),
)

_BODY_MAX = 4000
_SUMMARY_MAX = 280

_BLOCKED_STORE = re.compile(
    r"(figma_access_token|api[_-]?key\s*[:=]|bearer\s+[a-z0-9._-]{20,}|"
    r"secret\s*[:=]|password\s*[:=]\s*\S+|sk-[a-z0-9]{20,})",
    re.IGNORECASE,
)

_REDACT_LINE = re.compile(
    r"(password|passwd|token|secret|api[_-]?key|figma_access)",
    re.IGNORECASE,
)


def _truncate(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:120] or "section"


def _rel_source(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT_DIR.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _sanitize_seed_body(text: str) -> str:
    lines: list[str] = []
    for line in text.splitlines():
        if _REDACT_LINE.search(line) and ("/" in line or "=" in line or "`" in line):
            lines.append("[redacted — sensitive line omitted from knowledge seed]")
        else:
            lines.append(line)
    return _truncate("\n".join(lines), _BODY_MAX)


def contains_blocked_secrets(text: str) -> bool:
    return bool(_BLOCKED_STORE.search(text or ""))


def split_markdown_sections(raw: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    title = "Overview"
    buf: list[str] = []
    for line in raw.splitlines():
        if line.startswith("## "):
            if buf:
                sections.append((title, "\n".join(buf)))
            title = line[3:].strip()
            buf = []
        else:
            buf.append(line)
    if buf:
        sections.append((title, "\n".join(buf)))
    return sections


def _seed_sources() -> list[tuple[Path, str]]:
    paths: list[tuple[Path, str]] = [
        (settings.artifacts_dir / "APP_KNOWLEDGE.md", "app"),
        (DATA_DIR / "suite_build" / "automation_cache" / "dfd_nav_map.md", "dfd"),
        (DATA_DIR / "artifacts" / "conflicts" / "REQUIREMENT_CONFLICTS.md", "requirements"),
    ]
    locator_note = DATA_DIR / "suite_build" / "automation_cache" / "locator_strategy.md"
    if locator_note.is_file():
        paths.append((locator_note, "locators"))
    return paths


def ensure_permanent_navigation_kb_rules(db: Session, *, commit: bool = True) -> KnowledgeRecord:
    """Idempotently persist the permanent global error-navigation rule in the shared knowledge base."""
    existing = db.scalar(
        select(KnowledgeRecord).where(KnowledgeRecord.seed_key == PERMANENT_NAV_ERROR_RULE_KEY)
    )
    summary = _truncate(re.sub(r"\s+", " ", PERMANENT_NAV_ERROR_RULE_BODY), _SUMMARY_MAX)
    fields = {
        "project_id": None,
        "scope": "global",
        "source": "docs/PROJECT_RULES.md",
        "version": "1",
        "category": "navigation:permanent-rules",
        "title": PERMANENT_NAV_ERROR_RULE_TITLE,
        "body": PERMANENT_NAV_ERROR_RULE_BODY,
        "summary": summary,
        "approval_status": "verified",
        "confidence": 1.0,
        "evidence_ref": "docs/MASTER_SPECIFICATION.md#permanent-navigation-rules",
        "seed_key": PERMANENT_NAV_ERROR_RULE_KEY,
    }
    if existing:
        changed = False
        for k, v in fields.items():
            if k != "seed_key" and getattr(existing, k) != v:
                setattr(existing, k, v)
                changed = True
        if changed and commit:
            db.commit()
            db.refresh(existing)
        return existing
    row = KnowledgeRecord(**fields)
    db.add(row)
    if commit:
        db.commit()
        db.refresh(row)
    else:
        db.flush()
    return row


def ensure_nav_path_kb_rule(db: Session, *, commit: bool = True) -> KnowledgeRecord:
    """Idempotently persist permanent global rule NAV-PATH-001 in the shared knowledge base."""
    existing = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == NAV_PATH_RULE_KEY))
    fields = {
        "project_id": None,
        "scope": "global",
        "source": "docs/PROJECT_RULES.md",
        "version": "1",
        "category": "navigation:permanent-rules",
        "title": NAV_PATH_RULE_TITLE,
        "body": NAV_PATH_RULE_BODY,
        "summary": _truncate(re.sub(r"\s+", " ", NAV_PATH_RULE_BODY), _SUMMARY_MAX),
        "approval_status": "verified",
        "confidence": 1.0,
        "evidence_ref": "docs/MASTER_SPECIFICATION.md#nav-path-001",
    }
    if existing:
        changed = False
        for k, v in fields.items():
            if getattr(existing, k) != v:
                setattr(existing, k, v)
                changed = True
        if changed and commit:
            db.commit()
            db.refresh(existing)
        return existing
    row = KnowledgeRecord(seed_key=NAV_PATH_RULE_KEY, **fields)
    db.add(row)
    if commit:
        db.commit()
        db.refresh(row)
    else:
        db.flush()
    return row


def ensure_tc_seq_kb_rule(db: Session, *, commit: bool = True) -> KnowledgeRecord:
    """Idempotently persist permanent global rule TC-SEQ-001 (linked to NAV-PATH-001 / NAV-ERROR-STAY-001)."""
    existing = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == TC_SEQ_RULE_KEY))
    fields = {
        "project_id": None,
        "scope": "global",
        "source": "docs/PROJECT_RULES.md",
        "version": "1",
        "category": "navigation:permanent-rules",
        "title": TC_SEQ_RULE_TITLE,
        "body": TC_SEQ_RULE_BODY,
        "summary": _truncate(re.sub(r"\s+", " ", TC_SEQ_RULE_BODY), _SUMMARY_MAX),
        "approval_status": "verified",
        "confidence": 1.0,
        "evidence_ref": "docs/MASTER_SPECIFICATION.md#tc-seq-001",
        "applicability_json": json.dumps({"projects": "all", "rule_id": TC_SEQ_RULE_ID}),
        "dependency_json": json.dumps(
            {
                "rules": [
                    {"rule_id": NAV_PATH_RULE_ID, "kb_key": NAV_PATH_RULE_KEY},
                    {"rule_id": "NAV-ERROR-STAY-001", "kb_key": PERMANENT_NAV_ERROR_RULE_KEY},
                    {"rule_id": "AI-PRIORITY", "kb_key": AI_PRIORITY_RULE_KEY},
                ],
                "sequence_source_priority": ["Figma", "Approved DFD", "QA"],
                "navigation_resolution_priority": [
                    "Figma", "Approved DFD", "Approved Project Requirement", "Previous QA Resolution",
                    "Approved Knowledge Base Rule", "AI suggestion (QA approval required)", "Manual QA",
                ],
            }
        ),
    }
    if existing:
        changed = False
        for k, v in fields.items():
            if getattr(existing, k) != v:
                setattr(existing, k, v)
                changed = True
        if changed and commit:
            db.commit()
            db.refresh(existing)
        return existing
    row = KnowledgeRecord(seed_key=TC_SEQ_RULE_KEY, **fields)
    db.add(row)
    if commit:
        db.commit()
        db.refresh(row)
    else:
        db.flush()
    return row


def ensure_universal_tc_gen_kb_rule(db: Session, *, commit: bool = True) -> KnowledgeRecord:
    """Idempotently persist permanent global rule TC-GEN-UNIV-001."""
    existing = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == TC_GEN_UNIV_RULE_KEY))
    fields = {
        "project_id": None,
        "scope": "global",
        "source": "docs/MASTER_SPECIFICATION.md",
        "version": "4",
        "category": "test-generation:permanent-rules",
        "title": TC_GEN_UNIV_RULE_TITLE,
        "body": TC_GEN_UNIV_RULE_BODY,
        "summary": _truncate(re.sub(r"\s+", " ", TC_GEN_UNIV_RULE_BODY), _SUMMARY_MAX),
        "approval_status": "verified",
        "confidence": 1.0,
        "evidence_ref": "docs/MASTER_SPECIFICATION.md#tc-gen-univ-001",
        "applicability_json": json.dumps({"projects": "all", "rule_id": TC_GEN_UNIV_RULE_ID}),
        "dependency_json": json.dumps(
            {
                "rules": [
                    {"rule_id": NAV_PATH_RULE_ID, "kb_key": NAV_PATH_RULE_KEY},
                    {"rule_id": TC_SEQ_RULE_ID, "kb_key": TC_SEQ_RULE_KEY},
                    {"rule_id": "NAV-ERROR-STAY-001", "kb_key": PERMANENT_NAV_ERROR_RULE_KEY},
                ]
            }
        ),
    }
    if existing:
        changed = False
        for k, v in fields.items():
            if getattr(existing, k) != v:
                setattr(existing, k, v)
                changed = True
        if changed and commit:
            db.commit()
            db.refresh(existing)
        return existing
    row = KnowledgeRecord(seed_key=TC_GEN_UNIV_RULE_KEY, **fields)
    db.add(row)
    if commit:
        db.commit()
        db.refresh(row)
    else:
        db.flush()
    return row


UI_LOC_RULE_KEY = "kb:permanent-rule:locator-driven-ui-verification"
UI_LOC_RULE_ID = "UI-LOC-001"
UI_LOC_RULE_TITLE = "Permanent Rule: Locator-driven UI verification & scoped expectations (UI-LOC-001)"
UI_LOC_RULE_BODY = (
    "Approved Knowledge Base Rule (all projects, zero hardcoding): "
    "(1) Generate valid manual screen checks and expected results from approved Figma evidence for meaningful in-scope "
    "elements even when a locator is absent; never invent selectors. For automated UI assertions, use only applicable "
    "elements with valid Figma or approved developer locators, and never emit an empty passing UI test. "
    "(2) Missing required platform locators are Pending Locators, reassessed independently for Android and iOS when "
    "mappings are added or approved; they are not permanently Manual Only. Exclude out-of-scope elements. "
    "(3) Never fabricate locators using visible text, layer names, XPath, coordinates, or AI guesses. "
    "(4) Navigation must use approved actionable transition locators. Do not require locator assertions for optional "
    "intermediate screen synchronization; verify only the actual case objective and required behavioral oracles. "
    "(5) Missing navigation action locators and missing required functional assertions continue to fail closed with "
    "an actionable resolution path."
)


def ensure_ui_loc_kb_rule(db: Session, *, commit: bool = True) -> KnowledgeRecord:
    """Idempotently persist permanent global rule UI-LOC-001."""
    existing = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == UI_LOC_RULE_KEY))
    fields = {
        "project_id": None,
        "scope": "global",
        "source": "AGENTS.md",
        "version": "2",
        "category": "test-generation:permanent-rules",
        "title": UI_LOC_RULE_TITLE,
        "body": UI_LOC_RULE_BODY,
        "summary": _truncate(re.sub(r"\s+", " ", UI_LOC_RULE_BODY), _SUMMARY_MAX),
        "approval_status": "verified",
        "confidence": 1.0,
        "evidence_ref": "AGENTS.md#ui-loc-001",
        "applicability_json": json.dumps({"projects": "all", "rule_id": UI_LOC_RULE_ID}),
        "dependency_json": json.dumps(
            {"rules": [{"rule_id": TC_GEN_UNIV_RULE_ID, "kb_key": TC_GEN_UNIV_RULE_KEY}]}
        ),
    }
    if existing:
        changed = False
        for k, v in fields.items():
            if getattr(existing, k) != v:
                setattr(existing, k, v)
                changed = True
        if changed and commit:
            db.commit()
            db.refresh(existing)
        return existing
    row = KnowledgeRecord(seed_key=UI_LOC_RULE_KEY, **fields)
    db.add(row)
    if commit:
        db.commit()
        db.refresh(row)
    else:
        db.flush()
    return row


def ensure_ai_kb_rules(db: Session, *, commit: bool = True) -> None:
    """Idempotently persist the permanent AI provider and processing-priority rules."""
    for key, title, body in AI_KB_RULES:
        fields = {
            "project_id": None,
            "scope": "global",
            "source": "docs/PROJECT_RULES.md",
            "version": "1",
            "category": "ai:permanent-rules",
            "title": title,
            "body": body,
            "summary": _truncate(re.sub(r"\s+", " ", body), _SUMMARY_MAX),
            "approval_status": "verified",
            "confidence": 1.0,
            "evidence_ref": "docs/MASTER_SPECIFICATION.md#runtime-ai",
        }
        existing = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == key))
        if existing:
            for k, v in fields.items():
                if getattr(existing, k) != v:
                    setattr(existing, k, v)
        else:
            db.add(KnowledgeRecord(seed_key=key, **fields))
    if commit:
        db.commit()
    else:
        db.flush()


def seed_global_knowledge(db: Session) -> dict[str, int]:
    inserted = 0
    updated = 0
    ensure_permanent_navigation_kb_rules(db, commit=False)
    ensure_nav_path_kb_rule(db, commit=False)
    ensure_tc_seq_kb_rule(db, commit=False)
    ensure_universal_tc_gen_kb_rule(db, commit=False)
    ensure_ai_kb_rules(db, commit=False)
    for path, category_prefix in _seed_sources():
        if not path.is_file():
            continue
        rel = _rel_source(path)
        raw = path.read_text(encoding="utf-8", errors="replace")
        for title, body in split_markdown_sections(raw):
            body_clean = _sanitize_seed_body(body)
            if not body_clean.strip():
                continue
            seed_key = f"{rel}#{_slug(title)}"
            existing = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == seed_key))
            summary = _truncate(re.sub(r"\s+", " ", body_clean), _SUMMARY_MAX)
            fields = {
                "project_id": None,
                "scope": "global",
                "source": rel,
                "version": "1",
                "category": f"{category_prefix}:{_slug(title)[:64]}",
                "title": _truncate(title, 500),
                "body": body_clean,
                "summary": summary,
                "approval_status": "verified",
                "confidence": 1.0,
                "evidence_ref": rel,
                "seed_key": seed_key,
            }
            if existing:
                for k, v in fields.items():
                    if k != "seed_key":
                        setattr(existing, k, v)
                updated += 1
            else:
                db.add(KnowledgeRecord(**fields))
                inserted += 1
    if inserted or updated:
        db.commit()
    else:
        db.commit()
    global_count = len(db.scalars(select(KnowledgeRecord).where(KnowledgeRecord.project_id.is_(None))).all())
    return {"inserted": inserted, "updated": updated, "global_total": global_count}


def list_knowledge_records(
    db: Session,
    *,
    project_id: int,
    q: str | None = None,
    scope: str | None = None,
    category: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[KnowledgeRecord], int]:
    ensure_permanent_navigation_kb_rules(db, commit=True)
    visibility = or_(
        KnowledgeRecord.project_id.is_(None),
        KnowledgeRecord.project_id == project_id,
    )
    query = select(KnowledgeRecord).where(visibility)
    count_base = select(KnowledgeRecord).where(visibility)

    if scope == "global":
        query = select(KnowledgeRecord).where(KnowledgeRecord.project_id.is_(None))
        count_base = query
    elif scope == "project":
        query = select(KnowledgeRecord).where(KnowledgeRecord.project_id == project_id)
        count_base = query

    if category:
        query = query.where(KnowledgeRecord.category.ilike(f"%{category}%"))
        count_base = count_base.where(KnowledgeRecord.category.ilike(f"%{category}%"))

    if q:
        term = f"%{q.strip()}%"
        kw = or_(
            KnowledgeRecord.title.ilike(term),
            KnowledgeRecord.summary.ilike(term),
            KnowledgeRecord.body.ilike(term),
            KnowledgeRecord.category.ilike(term),
            KnowledgeRecord.source.ilike(term),
        )
        query = query.where(kw)
        count_base = count_base.where(kw)

    total = len(db.scalars(count_base).all())
    rows = db.scalars(query.order_by(KnowledgeRecord.updated_at.desc()).offset(offset).limit(limit)).all()
    return list(rows), total


def get_knowledge_record(db: Session, record_id: int, project_id: int) -> KnowledgeRecord | None:
    row = db.get(KnowledgeRecord, record_id)
    if not row:
        return None
    if row.project_id is not None and row.project_id != project_id:
        return None
    return row
