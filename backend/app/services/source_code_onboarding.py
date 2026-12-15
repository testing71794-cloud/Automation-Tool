"""Project-scoped source-code archive onboarding (no Figma / external DFD).

Uses namespaced synthetic design node IDs (`src:leavly:<screen>`) so existing Screen/Element/Locator
schema is satisfied without fabricating Figma file keys. Locators from `qa/locators.json` are stored
as developer-provided with provisional QA status. Idempotent on archive SHA-256 + project id.
"""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import DATA_DIR
from app.models import (
    Element,
    KnowledgeRecord,
    Locator,
    NavFlow,
    Project,
    QAClarification,
    Screen,
    TestCase,
    TestSuiteImport,
)
from app.services.developer_locators import PLATFORM_STRATEGY, PROV, SOURCE as DEV_SOURCE, STATUS as DEV_STATUS

LEAVLY_ARCHIVE_SHA256 = "8fbd1c0f6d75635bb871fc611a2b439651c2a546db6732a438737a568c7679e2"
DEFAULT_STAGED_ZIP = (
    DATA_DIR
    / "source_imports"
    / "leavly"
    / "8fbd1c0f6d75635b"
    / "LEAVLY-fd3c2d3dfbe6265c09e3e2e04885ba39efccf709.zip"
)
DEFAULT_MANIFEST = DEFAULT_STAGED_ZIP.parent / "artifact_manifest.json"
ZIP_INNER_PREFIX = "LEAVLY-fd3c2d3dfbe6265c09e3e2e04885ba39efccf709/LEAVLY_Native_Initial/"
SOURCE_NODE_PREFIX = "src:leavly:"
EVIDENCE_KB_SEED = "kb:leavly:source-code-evidence-mode"
NAV_QA_KEY = "source:nav:extracted:leavly"
LOC_QA_KEY = "source:locator:provisional:leavly"
MISSING_LOC_QA_KEY = "locator:missing:common_action_status_message:leavly"

SCREEN_ORDER = (
    "app_entry",
    "dashboard",
    "marketplace",
    "sell",
    "purchase_review",
    "wallet",
    "transfer_review",
    "activity",
    "settings",
    "reset_confirmation",
    "operation_status",
)


class SourceOnboardingError(ValueError):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _dumps(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, default=str)


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_archive_path(zip_path: str | Path | None) -> Path:
    path = Path(zip_path) if zip_path else DEFAULT_STAGED_ZIP
    if not path.is_file():
        raise SourceOnboardingError(f"Archive not found: {path}")
    digest = sha256_file(path)
    if digest != LEAVLY_ARCHIVE_SHA256:
        raise SourceOnboardingError(
            f"Archive SHA-256 mismatch (expected {LEAVLY_ARCHIVE_SHA256}, got {digest}). "
            "Use the supplied LEAVLY source ZIP only."
        )
    return path


def load_source_inventory(manifest_path: Path | None = None) -> dict[str, Any]:
    mp = manifest_path or DEFAULT_MANIFEST
    if not mp.is_file():
        raise SourceOnboardingError(f"Missing artifact manifest: {mp}")
    data = json.loads(mp.read_text(encoding="utf-8"))
    inv = data.get("source_inventory")
    if not isinstance(inv, dict):
        raise SourceOnboardingError("artifact_manifest.json missing source_inventory")
    return inv


def _read_locators_from_zip(z: zipfile.ZipFile) -> list[dict[str, Any]]:
    path = ZIP_INNER_PREFIX + "qa/locators.json"
    if path not in z.namelist():
        raise SourceOnboardingError("qa/locators.json missing from archive")
    rows = json.loads(z.read(path))
    if not isinstance(rows, list):
        raise SourceOnboardingError("qa/locators.json must be a JSON array")
    return [r for r in rows if isinstance(r, dict)]


def _android_package_and_ios_bundle(z: zipfile.ZipFile) -> tuple[str | None, str | None]:
    pkg: str | None = None
    bundle: str | None = None
    gradle = ZIP_INNER_PREFIX + "android/app/build.gradle.kts"
    if gradle in z.namelist():
        text = z.read(gradle).decode("utf-8", errors="replace")
        m = re.search(r'applicationId\s*=\s*"([^"]+)"', text)
        if m:
            pkg = m.group(1)
    plist_candidates = [n for n in z.namelist() if n.endswith(".xcodeproj/project.pbxproj")]
    for p in plist_candidates:
        text = z.read(p).decode("utf-8", errors="replace")
        m = re.search(r"PRODUCT_BUNDLE_IDENTIFIER\s*=\s*([^\s;]+);", text)
        if m:
            bundle = m.group(1).strip('"')
            break
    return pkg, bundle


def _screen_node_id(screen_id: str) -> str:
    return f"{SOURCE_NODE_PREFIX}{screen_id}"


def _element_node_id(screen_id: str, element_key: str) -> str:
    return f"{SOURCE_NODE_PREFIX}{screen_id}:{element_key}"


def _upsert_screen(
    db: Session,
    project_id: int,
    *,
    screen_id: str,
    name: str,
    flow_order: int,
) -> Screen:
    screen_code = screen_id.replace("-", "_")
    node_id = _screen_node_id(screen_id)
    row = db.scalar(
        select(Screen).where(Screen.project_id == project_id, Screen.screen_code == screen_code)
    )
    if row is None:
        row = db.scalar(select(Screen).where(Screen.project_id == project_id, Screen.figma_node_id == node_id))
    meta_name = name or screen_id.replace("_", " ").title()
    if row:
        row.name = meta_name
        row.figma_node_id = node_id
        row.module_name = "LEAVLY"
        row.flow_name = "Source Navigation"
        row.flow_order = 0
        row.screen_order = flow_order
        row.design_notes = (
            f"Source-code screen `{screen_id}`; evidence=source_code_only; "
            f"node={node_id}; awaiting QA navigation approval."
        )
        return row
    row = Screen(
        project_id=project_id,
        figma_version_id=None,
        screen_code=screen_code,
        figma_node_id=node_id,
        name=meta_name,
        module_name="LEAVLY",
        flow_name="Source Navigation",
        flow_order=0,
        screen_order=flow_order,
        design_notes=(
            f"Source-code screen `{screen_id}`; evidence=source_code_only; "
            f"node={node_id}; awaiting QA navigation approval."
        ),
    )
    db.add(row)
    db.flush()
    return row


def _upsert_element(
    db: Session,
    project_id: int,
    screen: Screen,
    *,
    element_key: str,
    name: str | None,
    el_type: str | None,
) -> Element:
    row = db.scalar(
        select(Element).where(
            Element.project_id == project_id,
            Element.screen_id == screen.id,
            Element.element_key == element_key,
        )
    )
    figma_node = _element_node_id(screen.screen_code, element_key)
    if row:
        row.name = name or element_key
        row.type = el_type or row.type
        row.figma_component_node = figma_node
        return row
    row = Element(
        project_id=project_id,
        screen_id=screen.id,
        element_key=element_key,
        figma_component_node=figma_node,
        name=name or element_key,
        type=el_type,
        expected_copy=None,
    )
    db.add(row)
    db.flush()
    return row


def _strategy_for(platform: str, row: dict[str, Any]) -> str:
    raw = (row.get("locatorStrategy") or "").lower()
    if "id" in raw and platform == "android":
        return "ID"
    if platform == "android":
        return PLATFORM_STRATEGY["android"]
    return PLATFORM_STRATEGY["ios"]


def _upsert_locator(
    db: Session,
    project_id: int,
    screen: Screen,
    element_key: str,
    platform: str,
    strategy: str,
    value: str,
) -> Locator:
    case_key = f"SOURCE-SCREEN-{screen.id}"
    existing = db.scalar(
        select(Locator).where(
            Locator.project_id == project_id,
            Locator.case_id == case_key,
            Locator.element_key == element_key,
            Locator.platform == platform,
        )
    )
    if existing:
        existing.strategy = strategy
        existing.value = value
        existing.screen_id = screen.id
        existing.screen_state = screen.name
        existing.source = DEV_SOURCE
        existing.provenance_status = PROV
        existing.verification_status = DEV_STATUS
        existing.figma_screen_node_id = screen.figma_node_id
        existing.figma_element_node_id = _element_node_id(screen.screen_code, element_key)
        existing.figma_element_name = element_key
        existing.notes = "Source registry (qa/locators.json); provisional pending QA approval."
        return existing
    loc = Locator(
        project_id=project_id,
        case_id=case_key,
        element_key=element_key,
        platform=platform,
        strategy=strategy,
        value=value,
        screen_id=screen.id,
        screen_state=screen.name,
        verification_status=DEV_STATUS,
        source=DEV_SOURCE,
        figma_screen_node_id=screen.figma_node_id,
        figma_element_node_id=_element_node_id(screen.screen_code, element_key),
        figma_element_name=element_key,
        provenance_status=PROV,
        notes="Source registry (qa/locators.json); provisional pending QA approval.",
    )
    db.add(loc)
    return loc


def _ensure_qa(
    db: Session,
    project_id: int,
    *,
    question_key: str,
    category: str,
    question: str,
    reason: str,
    evidence: dict[str, Any],
) -> QAClarification:
    row = db.scalar(
        select(QAClarification).where(
            QAClarification.project_id == project_id,
            QAClarification.question_key == question_key,
        )
    )
    if row:
        if row.status == "open":
            row.question = question
            row.reason = reason
            row.evidence_json = _dumps(evidence)
        return row
    row = QAClarification(
        project_id=project_id,
        question_key=question_key,
        category=category,
        question=question,
        reason=reason,
        evidence_json=_dumps(evidence),
        priority="high",
        status="open",
    )
    db.add(row)
    return row


def _ensure_kb(db: Session, project_id: int, *, seed_key: str, title: str, body: str, category: str) -> KnowledgeRecord:
    row = db.scalar(select(KnowledgeRecord).where(KnowledgeRecord.seed_key == seed_key))
    if row:
        row.title = title
        row.body = body
        row.project_id = project_id
        row.updated_at = _utcnow()
        return row
    row = KnowledgeRecord(
        project_id=project_id,
        scope="project",
        source="source_code_onboarding",
        version="1",
        category=category,
        title=title,
        body=body,
        approval_status="draft",
        seed_key=seed_key,
        kb_category="project_requirements",
    )
    db.add(row)
    return row


def _parse_checklist_md(text: str, *, prefix: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for line in text.splitlines():
        if not line.startswith("|") or line.count("|") < 4:
            continue
        parts = [p.strip() for p in line.strip("|").split("|")]
        if len(parts) < 3 or parts[0] in {"ID", "---", ""} or parts[0].startswith("---"):
            continue
        cid, title, expected = parts[0], parts[1], parts[2]
        if not re.match(r"^[A-Z0-9]+-\d+", cid):
            continue
        out.append({"source_id": cid, "case_id": f"{prefix}-{cid}", "title": title, "expected": expected})
    return out


def _import_checklist_cases(
    db: Session,
    project_id: int,
    z: zipfile.ZipFile,
    *,
    dry_run: bool,
) -> int:
    inserted = 0
    specs = [
        ("qa/BUILD_2_CHECKLIST.md", "SRC"),
        ("qa/BUILD_3_CHECKLIST.md", "SRC"),
    ]
    for rel, prefix in specs:
        path = ZIP_INNER_PREFIX + rel
        if path not in z.namelist():
            continue
        rows = _parse_checklist_md(z.read(path).decode("utf-8", errors="replace"), prefix=prefix)
        for idx, row in enumerate(rows, 1):
            existing = db.scalar(
                select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == row["case_id"])
            )
            if existing:
                continue
            if dry_run:
                inserted += 1
                continue
            tc = TestCase(
                project_id=project_id,
                case_id=row["case_id"],
                module="LEAVLY Source QA",
                scenario=row["title"],
                title=row["title"],
                preconditions="Demo reset per source README; source-derived manual checklist row.",
                steps=f"1. Execute: {row['title']}",
                expected_result=row["expected"],
                test_type="Manual",
                priority="medium",
                automation_tag="Manual Only",
                automation_readiness="Manual Only",
                source_trace=_dumps(
                    {"archive": LEAVLY_ARCHIVE_SHA256, "source_checklist": rel, "source_row_id": row["source_id"]}
                ),
                sequence_index=1000 + idx,
                sequence_source="source_checklist",
                sequence_status="extracted",
                approval_status="draft",
                android_status="pending",
                ios_status="pending",
            )
            db.add(tc)
            inserted += 1
    return inserted


def _import_nav_flows(
    db: Session,
    project_id: int,
    edges: list[dict[str, Any]],
    screens_by_id: dict[str, Screen],
) -> int:
    count = 0
    for idx, edge in enumerate(edges):
        if not isinstance(edge, dict):
            continue
        src = str(edge.get("from") or "")
        dst = str(edge.get("to") or "")
        if not src or not dst:
            continue
        from_scr = screens_by_id.get(src)
        to_scr = screens_by_id.get(dst)
        flow_key = f"source.nav.{src}->{dst}.{idx}"
        steps = {
            "kind": "source_extracted_edge",
            "from_code": src,
            "to_code": dst,
            "trigger": edge.get("trigger"),
            "evidence": "source_code",
            "platforms": edge.get("platforms") or ["android", "ios"],
            "resolution_status": "extracted_awaiting_qa",
            "source_ref": edge.get("evidence"),
        }
        existing = db.scalar(
            select(NavFlow).where(NavFlow.project_id == project_id, NavFlow.flow_key == flow_key)
        )
        if existing:
            existing.from_screen_id = from_scr.id if from_scr else None
            existing.to_screen_id = to_scr.id if to_scr else None
            existing.steps_json = _dumps(steps)
            continue
        db.add(
            NavFlow(
                project_id=project_id,
                flow_key=flow_key,
                from_screen_id=from_scr.id if from_scr else None,
                to_screen_id=to_scr.id if to_scr else None,
                steps_json=_dumps(steps),
                case_ids_json="[]",
            )
        )
        count += 1
    return count


def import_leavly_source(
    db: Session,
    project_id: int,
    *,
    zip_path: str | Path | None = None,
    manifest_path: str | Path | None = None,
    dry_run: bool = False,
    generate_cases: bool = True,
    run_generation_dry_run: bool = False,
) -> dict[str, Any]:
    """Import LEAVLY source archive into an existing project (default id=8). Idempotent on archive hash."""
    project = db.get(Project, project_id)
    if not project:
        raise SourceOnboardingError(f"Project {project_id} not found")
    if (project.slug or "").lower() != "leavly" and project.name.strip().upper() != "LEAVLY":
        raise SourceOnboardingError(
            f"Refusing import: project_id={project_id} is '{project.name}' (expected LEAVLY slug/name)."
        )

    archive = resolve_archive_path(zip_path)
    inventory = load_source_inventory(Path(manifest_path) if manifest_path else None)
    digest = LEAVLY_ARCHIVE_SHA256

    prior = db.scalar(
        select(TestSuiteImport).where(TestSuiteImport.project_id == project_id, TestSuiteImport.source_hash == digest)
    )

    def _cnt(model) -> int:
        return len(db.scalars(select(model).where(model.project_id == project_id)).all())

    before = {
        "screens": _cnt(Screen),
        "elements": _cnt(Element),
        "locators": _cnt(Locator),
        "test_cases": _cnt(TestCase),
        "qa_clarifications": _cnt(QAClarification),
        "nav_flows": _cnt(NavFlow),
    }

    if prior and before["screens"] > 0 and before["test_cases"] > 0 and not dry_run:
        return {
            "idempotent": True,
            "project_id": project_id,
            "archive_sha256": digest,
            "before": before,
            "after": before,
            "message": "Import already applied for this archive; counts unchanged.",
        }

    result: dict[str, Any] = {
        "dry_run": dry_run,
        "project_id": project_id,
        "archive_sha256": digest,
        "before": before,
        "skipped_template_locators": 0,
        "imported_locators": 0,
    }

    with zipfile.ZipFile(archive) as z:
        loc_rows = _read_locators_from_zip(z)
        pkg, bundle = _android_package_and_ios_bundle(z)
        if not dry_run:
            if pkg:
                project.app_package = pkg
            if bundle:
                project.bundle_id = bundle

        screen_defs = {str(s.get("screen_id")): s for s in inventory.get("screens") or [] if s.get("screen_id")}
        # Ensure auxiliary screens referenced only in navigation still exist.
        for edge in inventory.get("navigation_edges") or []:
            for key in ("from", "to"):
                sid = str((edge or {}).get(key) or "")
                if sid and sid not in screen_defs:
                    screen_defs[sid] = {"screen_id": sid, "name": sid.replace("_", " ").title()}

        screens_by_id: dict[str, Screen] = {}
        order_map = {sid: i for i, sid in enumerate(SCREEN_ORDER)}
        for sid, meta in sorted(
            screen_defs.items(),
            key=lambda kv: (order_map.get(kv[0], 999), kv[0]),
        ):
            name = str(meta.get("name") or sid)
            fo = order_map.get(sid, 500)
            if dry_run:
                screens_by_id[sid] = None  # type: ignore[assignment]
                continue
            scr = _upsert_screen(db, project_id, screen_id=sid, name=name, flow_order=fo)
            screens_by_id[sid] = scr

        elements_touched = 0
        locators_touched = 0
        skipped_templates = 0
        seen_el: set[tuple[int, str]] = set()
        seen_el_dry: set[tuple[str, str]] = set()
        for row in loc_rows:
            screen_id = str(row.get("screenId") or "").strip()
            automation = str(row.get("automationId") or row.get("locatorValue") or "").strip()
            platform = str(row.get("platform") or "").strip().lower()
            if not screen_id or not automation or platform not in {"android", "ios"}:
                continue
            if "{" in automation or "*" in automation:
                skipped_templates += 1
                continue
            if dry_run:
                locators_touched += 1
                sig_d = (screen_id, automation)
                if sig_d not in seen_el_dry:
                    seen_el_dry.add(sig_d)
                    elements_touched += 1
                continue
            scr = screens_by_id.get(screen_id)
            if scr is None:
                scr = _upsert_screen(
                    db,
                    project_id,
                    screen_id=screen_id,
                    name=screen_id.replace("_", " ").title(),
                    flow_order=order_map.get(screen_id, 600),
                )
                screens_by_id[screen_id] = scr
            el_key = automation[:256]
            el_sig = (scr.id, el_key)
            if el_sig not in seen_el:
                _upsert_element(
                    db,
                    project_id,
                    scr,
                    element_key=el_key,
                    name=automation,
                    el_type=str(row.get("elementType") or "control"),
                )
                seen_el.add(el_sig)
                elements_touched += 1
            strat = _strategy_for(platform, row)
            val = str(row.get("locatorValue") or automation)
            _upsert_locator(db, project_id, scr, el_key, platform, strat, val)
            locators_touched += 1

        nav_imported = 0
        if not dry_run:
            nav_imported = _import_nav_flows(
                db, project_id, list(inventory.get("navigation_edges") or []), screens_by_id
            )
        else:
            nav_imported = len(inventory.get("navigation_edges") or [])

        checklist_cases = _import_checklist_cases(db, project_id, z, dry_run=dry_run)

        req_path = ZIP_INNER_PREFIX + "qa/requirements.txt"
        req_body = ""
        if req_path in z.namelist():
            req_body = z.read(req_path).decode("utf-8", errors="replace")[:12000]

        if not dry_run:
            _ensure_kb(
                db,
                project_id,
                seed_key=EVIDENCE_KB_SEED,
                title="LEAVLY source-code evidence mode",
                category="project_requirements",
                body=(
                    "This project is onboarded from native source only (no Figma file). "
                    "Screens use synthetic node IDs under `src:leavly:*`. Locators originate from "
                    "`qa/locators.json` as developer-provided provisional IDs pending QA approval. "
                    "Navigation edges are source-extracted and require QA approval before automation-ready."
                ),
            )
            if req_body.strip():
                _ensure_kb(
                    db,
                    project_id,
                    seed_key="kb:leavly:qa-requirements",
                    title="LEAVLY source QA requirements (archive)",
                    category="project_requirements",
                    body=req_body,
                )
            _ensure_qa(
                db,
                project_id,
                question_key=NAV_QA_KEY,
                category="navigation",
                question="Approve the source-derived LEAVLY navigation graph for test sequence and NAV-PATH generation?",
                reason="No Figma/DFD; transitions were inferred from MainActivity/RootView and section views in the supplied archive.",
                evidence={"edges": len(inventory.get("navigation_edges") or []), "archive_sha256": digest},
            )
            _ensure_qa(
                db,
                project_id,
                question_key=LOC_QA_KEY,
                category="locator",
                question="Approve provisional automation IDs from qa/locators.json for LEAVLY (pending runtime verification)?",
                reason="Registry rows are source-provisional per archive README; not runtime-verified.",
                evidence={"locator_rows": len(loc_rows), "archive_sha256": digest},
            )
            _ensure_qa(
                db,
                project_id,
                question_key=MISSING_LOC_QA_KEY,
                category="locator",
                question="Provide or approve locator for common_action_status_message (present in code, absent from registry)?",
                reason="Status/error alert identifier used in native code but missing from qa/locators.json.",
                evidence={"identifier": "common_action_status_message", "archive_sha256": digest},
            )

            imp = prior
            if imp is None:
                imp = TestSuiteImport(
                    project_id=project_id,
                    filename=archive.name,
                    source_hash=digest,
                    test_case_count=0,
                    notes="LEAVLY source_code_onboarding",
                )
                db.add(imp)
            db.flush()

    gen_summary: dict[str, Any] | None = None
    if generate_cases and not dry_run:
        from app.services.test_generator import generate_test_cases

        gen_summary = generate_test_cases(
            db, project_id, dry_run=run_generation_dry_run, fix_gaps_only=False
        )
        if not run_generation_dry_run and gen_summary.get("inserted"):
            db.flush()
        if prior:
            prior.test_case_count = _cnt(TestCase)
            prior.notes = (prior.notes or "") + f"; regenerated_cases={gen_summary.get('inserted', 0)}"

    if not dry_run:
        db.commit()

    after = {
        "screens": _cnt(Screen),
        "elements": _cnt(Element),
        "locators": _cnt(Locator),
        "test_cases": _cnt(TestCase),
        "qa_clarifications": _cnt(QAClarification),
        "nav_flows": _cnt(NavFlow),
    }
    result.update(
        {
            "after": after,
            "elements_touched": elements_touched,
            "imported_locators": locators_touched,
            "skipped_template_locators": skipped_templates,
            "nav_flows": nav_imported,
            "checklist_cases": checklist_cases,
            "app_package": pkg,
            "bundle_id": bundle,
            "generation": gen_summary,
        }
    )
    return result


def main() -> None:
    import argparse

    from app.database import SessionLocal

    parser = argparse.ArgumentParser(description="Import LEAVLY source archive into project 8")
    parser.add_argument("--project-id", type=int, default=8)
    parser.add_argument("--zip", type=str, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--skip-generation", action="store_true")
    parser.add_argument("--generation-preview", action="store_true")
    args = parser.parse_args()
    with SessionLocal() as db:
        out = import_leavly_source(
            db,
            args.project_id,
            zip_path=args.zip,
            dry_run=args.dry_run,
            generate_cases=not args.skip_generation,
            run_generation_dry_run=args.generation_preview or args.dry_run,
        )
    print(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()