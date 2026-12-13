from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    ElementCheck,
    Locator,
    RequirementMapping,
    TestCase,
    TestSuiteImport,
)
from app.schemas import ImportResult


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


def _int_or_none(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _module_order(module: str | None) -> int | None:
    if not module:
        return None
    match = re.match(r"^(\d+)", module.strip())
    return int(match.group(1)) if match else None


_CASE_CACHE: dict[tuple[int, int], dict[str, TestCase]] = {}


def _cache_for(db: Session, project_id: int) -> dict[str, TestCase]:
    return _CASE_CACHE.setdefault((id(db), project_id), {})


def _upsert_test_case(
    db: Session, project_id: int, payload: dict[str, Any], *, is_e2e: bool = False
) -> TestCase:
    case_id = payload["case_id"]
    cache = _cache_for(db, project_id)
    existing = cache.get(case_id) or db.scalar(
        select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == case_id)
    )
    if existing:
        for key, value in payload.items():
            if key in {"android_status", "ios_status", "has_script"}:
                continue
            if value is not None:
                setattr(existing, key, value)
        existing.is_e2e_flow = existing.is_e2e_flow or is_e2e
        cache[case_id] = existing
        return existing
    row = TestCase(**payload, project_id=project_id, is_e2e_flow=is_e2e)
    db.add(row)
    cache[case_id] = row
    return row


def _final_suite_source_trace(row: dict[str, Any]) -> str | None:
    """Map Final Production Excel Comments / Requirement Ref into source_trace."""
    parts: list[str] = []
    req = _clean(row.get("Requirement Ref") or row.get("Requirement Reference"))
    comments = _clean(row.get("Comments") or row.get("Comment"))
    legacy = _clean(row.get("Source trace") or row.get("Trace") or row.get("Source"))
    if req:
        parts.append(f"REQ:{req}")
    if comments:
        parts.append(comments)
    if legacy and legacy not in parts:
        parts.append(legacy)
    return " | ".join(parts) if parts else None


def _import_test_cases_sheet(db: Session, project_id: int, rows: list[dict[str, Any]]) -> int:
    """Import Test Cases sheet.

    Supports both legacy multi-sheet workbooks and the Final Production suite
    (17 headers including Screen Name, Execution Steps, Figma Ref, Sequence Number).
    """
    count = 0
    for row in rows:
        case_id = _clean(row.get("Test Case ID") or row.get("case_id") or row.get("Case ID"))
        if not case_id:
            continue
        module = _clean(row.get("Module") or row.get("module"))
        # Final suite uses Screen Name; legacy uses Test Scenario. Prefer Screen Name.
        scenario = _clean(
            row.get("Screen Name")
            or row.get("Test Scenario")
            or row.get("scenario")
            or row.get("screen_name")
        )
        steps = _clean(
            row.get("Execution Steps")
            or row.get("Test Steps")
            or row.get("steps")
            or row.get("DFD route / actions")
        )
        seq = _int_or_none(
            row.get("Sequence Number") or row.get("S.No.") or row.get("serial_no") or row.get("sequence_number")
        )
        # Prefer numeric module prefix for DFD order; fall back to Sequence Number.
        dfd_order = _module_order(module)
        if dfd_order is None:
            dfd_order = seq
        payload = {
            "case_id": case_id,
            "module": module,
            "scenario": scenario,
            "title": _clean(row.get("Test Case Title") or row.get("title") or row.get("Journey / branch")),
            "preconditions": _clean(row.get("Preconditions") or row.get("Precondition")),
            "steps": steps,
            "test_data": _clean(row.get("Test Data") or row.get("Test data / dependencies")),
            "expected_result": _clean(row.get("Expected Result") or row.get("expected_result")),
            "test_type": _clean(row.get("Test Type") or row.get("test_type")),
            "priority": _clean(row.get("Priority") or row.get("priority")),
            "automation_tag": _clean(row.get("Automation Tag") or row.get("Readiness")),
            "dfd_reference": _clean(
                row.get("DFD Reference")
                or row.get("DFD route / actions")
                or scenario  # Screen Name doubles as DFD/screen reference in final suite
            ),
            "figma_reference": _clean(
                row.get("Figma Ref") or row.get("Figma Reference") or row.get("figma_reference")
            ),
            "scope": _clean(
                row.get("Platform")
                or row.get("Scope / applicability")
                or row.get("Scope")
            ),
            "automation_readiness": _clean(
                row.get("Automation readiness")
                or row.get("Automation Tag")
                or row.get("Readiness")
                or row.get("Execution Status")
            ),
            "source_trace": _final_suite_source_trace(row),
            "serial_no": seq,
            "dfd_order": dfd_order,
        }
        is_e2e = (
            "end-to-end" in (_clean(row.get("Test Type") or row.get("test_type")) or "").lower()
            or "e2e" in (_clean(row.get("Automation Tag") or "") or "").lower()
        )
        _upsert_test_case(db, project_id, payload, is_e2e=is_e2e)
        count += 1
    return count


def _import_element_checks(db: Session, project_id: int, rows: list[dict[str, Any]]) -> int:
    count = 0
    seen: dict[str, ElementCheck] = {}
    known_cases: set[str] = set()
    for idx, row in enumerate(rows, start=1):
        case_id = _clean(row.get("Case ID") or row.get("case_id"))
        if not case_id:
            continue
        if case_id not in known_cases and case_id not in _cache_for(db, project_id) and not db.scalar(
            select(TestCase.id).where(TestCase.project_id == project_id, TestCase.case_id == case_id)
        ):
            _upsert_test_case(
                db,
                project_id,
                {
                    "case_id": case_id,
                    "module": None,
                    "title": f"Auto-created from element checks ({case_id})",
                    "test_type": "Screen verification",
                },
            )
        known_cases.add(case_id)
        check_id = _clean(row.get("Check ID") or row.get("check_id")) or f"{case_id}-E{idx:04d}"
        existing = seen.get(check_id) or db.scalar(
            select(ElementCheck).where(ElementCheck.project_id == project_id, ElementCheck.check_id == check_id)
        )
        payload = {
            "project_id": project_id,
            "case_id": case_id,
            "check_id": check_id,
            "screen_state": _clean(row.get("Screen / state") or row.get("screen_state")),
            "source_screen_id": _clean(row.get("Source screen ID")),
            "figma_file_key": _clean(row.get("Figma file key")),
            "frame_node": _clean(row.get("Frame node")),
            "component_node": _clean(row.get("Component node / ID")),
            "element_name": _clean(row.get("Element") or row.get("element_name")),
            "element_type": _clean(row.get("Type") or row.get("element_type")),
            "expected_copy": _clean(row.get("Expected copy / value") or row.get("expected_copy")),
            "expected_state": _clean(row.get("Expected state / behavior") or row.get("expected_state")),
            "hierarchy_path": _clean(row.get("Hierarchy path")),
            "design_bounds": _clean(row.get("Design bounds (%)")),
            "verification_method": _clean(row.get("Verification method")),
            "disposition": _clean(row.get("Disposition")),
            "runtime_mapping_status": _clean(row.get("Runtime mapping status")),
        }
        if existing:
            for key, value in payload.items():
                setattr(existing, key, value)
            seen[check_id] = existing
        else:
            obj = ElementCheck(**payload)
            db.add(obj)
            seen[check_id] = obj
        count += 1
    return count


def _import_requirements(db: Session, project_id: int, rows: list[dict[str, Any]]) -> int:
    count = 0
    seen: dict[str, RequirementMapping] = {}
    for row in rows:
        code = _clean(row.get("Requirement code") or row.get("requirement_code"))
        if not code:
            continue
        existing = seen.get(code) or db.scalar(
            select(RequirementMapping).where(
                RequirementMapping.project_id == project_id,
                RequirementMapping.requirement_code == code,
            )
        )
        payload = {
            "project_id": project_id,
            "requirement_code": code,
            "requirement_id": _clean(row.get("Requirement ID")),
            "screen": _clean(row.get("Screen")),
            "figma_node": _clean(row.get("Figma node")),
            "category": _clean(row.get("Category")),
            "title": _clean(row.get("Requirement title") or row.get("title")),
            "description": _clean(row.get("Description")),
            "rule_details": _clean(row.get("Rule details")),
            "scope": _clean(row.get("Scope")),
            "screen_case_ids": _clean(row.get("Screen case IDs")),
            "manual_case_ids": _clean(row.get("Manual / source case IDs")),
            "mapping_status": _clean(row.get("Mapping status")),
        }
        if existing:
            for key, value in payload.items():
                setattr(existing, key, value)
            seen[code] = existing
        else:
            obj = RequirementMapping(**payload)
            db.add(obj)
            seen[code] = obj
        count += 1
    return count


def _import_e2e_flows(db: Session, project_id: int, rows: list[dict[str, Any]]) -> int:
    count = 0
    for row in rows:
        case_id = _clean(row.get("Case ID") or row.get("case_id"))
        if not case_id:
            continue
        module = _clean(row.get("Module"))
        payload = {
            "case_id": case_id,
            "module": module,
            "scenario": _clean(row.get("Journey / branch")),
            "title": _clean(row.get("Journey / branch") or row.get("title")),
            "preconditions": _clean(row.get("Precondition")),
            "steps": _clean(row.get("Test steps") or row.get("DFD route / actions")),
            "test_data": _clean(row.get("Test data / dependencies")),
            "expected_result": _clean(row.get("Expected result")),
            "test_type": _clean(row.get("Test type") or "End-to-end / branch"),
            "priority": _clean(row.get("Priority")),
            "automation_tag": _clean(row.get("Readiness")),
            "dfd_reference": _clean(row.get("DFD route / actions")),
            "scope": _clean(row.get("Scope")),
            "automation_readiness": _clean(row.get("Readiness")),
            "source_trace": _clean(row.get("Trace") or row.get("Source")),
            "dfd_order": _module_order(module),
        }
        _upsert_test_case(db, project_id, payload, is_e2e=True)
        count += 1
    return count


def _import_runtime_anchors(db: Session, project_id: int, rows: list[dict[str, Any]]) -> int:
    count = 0
    seen: dict[tuple[str, str, str], Locator] = {}
    for row in rows:
        case_id = _clean(row.get("UI Case ID") or row.get("case_id"))
        element_key = _clean(row.get("Element") or row.get("element_key"))
        strategy = _clean(row.get("Appium strategy") or row.get("strategy"))
        value = _clean(row.get("Locator") or row.get("value"))
        if not (case_id and element_key and strategy and value):
            continue
        identity = (case_id, element_key, "android")
        existing = seen.get(identity) or db.scalar(
            select(Locator).where(
                Locator.project_id == project_id,
                Locator.case_id == case_id,
                Locator.element_key == element_key,
                Locator.platform == "android",
            )
        )
        payload = {
            "project_id": project_id,
            "case_id": case_id,
            "element_key": element_key,
            "platform": "android",
            "strategy": strategy.upper(),
            "value": value,
            "page_index": _int_or_none(row.get("Page")),
            "observed_content": _clean(row.get("Observed content-desc") or row.get("observed_content")),
            "xml_evidence": _clean(row.get("XML evidence")),
            "verification_status": "imported",
            "notes": _clean(row.get("Prior live evidence") or row.get("Static check")),
            "source": "runtime_anchors",
        }
        if existing:
            for key, value_ in payload.items():
                setattr(existing, key, value_)
            seen[identity] = existing
        else:
            obj = Locator(**payload)
            db.add(obj)
            seen[identity] = obj
        count += 1
    return count


def _rows_from_xlsx(path: Path) -> dict[str, list[dict[str, Any]]]:
    wb = load_workbook(path, data_only=True, read_only=True)
    sheets: dict[str, list[dict[str, Any]]] = {}
    for name in wb.sheetnames:
        ws = wb[name]
        rows_iter = ws.iter_rows(values_only=True)
        try:
            headers = [str(h).strip() if h is not None else f"col_{i}" for i, h in enumerate(next(rows_iter))]
        except StopIteration:
            sheets[name] = []
            continue
        data: list[dict[str, Any]] = []
        for values in rows_iter:
            if all(v is None or str(v).strip() == "" for v in values):
                continue
            data.append({headers[i]: values[i] if i < len(values) else None for i in range(len(headers))})
        sheets[name] = data
    wb.close()
    return sheets


def _rows_from_csv(content: bytes) -> list[dict[str, Any]]:
    text = content.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    return [dict(row) for row in reader]


def import_suite_bytes(db: Session, *, project_id: int, filename: str, content: bytes) -> ImportResult:
    source_hash = _sha256_bytes(content)
    existing_import = db.scalar(
        select(TestSuiteImport).where(
            TestSuiteImport.project_id == project_id, TestSuiteImport.source_hash == source_hash
        )
    )
    if existing_import:
        return ImportResult(
            project_id=project_id,
            filename=filename,
            source_hash=source_hash,
            duplicate=True,
            test_cases_upserted=0,
            element_checks_upserted=0,
            requirements_upserted=0,
            e2e_flows_upserted=0,
            locators_imported=0,
            message="Duplicate import skipped. Existing execution history preserved.",
        )

    lower = filename.lower()
    test_cases = element_checks = requirements = e2e_flows = locators = 0
    pid = project_id

    try:
        if lower.endswith((".xlsx", ".xlsm")):
            sheets = _rows_from_xlsx_bytes(content)
            if "Test Cases" in sheets:
                test_cases = _import_test_cases_sheet(db, pid, sheets["Test Cases"])
            if "Element Checks" in sheets:
                element_checks = _import_element_checks(db, pid, sheets["Element Checks"])
            if "Requirement Mapping" in sheets:
                requirements = _import_requirements(db, pid, sheets["Requirement Mapping"])
            if "E2E Flows" in sheets:
                e2e_flows = _import_e2e_flows(db, pid, sheets["E2E Flows"])
            if "Runtime Anchors" in sheets:
                locators = _import_runtime_anchors(db, pid, sheets["Runtime Anchors"])
            # Generic single-sheet fallback
            if test_cases == 0 and sheets:
                first = next(iter(sheets.values()))
                test_cases = _import_test_cases_sheet(db, pid, first)
        elif lower.endswith(".csv"):
            rows = _rows_from_csv(content)
            if rows and ("Check ID" in rows[0] or "Element" in rows[0]):
                element_checks = _import_element_checks(db, pid, rows)
            else:
                test_cases = _import_test_cases_sheet(db, pid, rows)
        elif lower.endswith(".json"):
            payload = json.loads(content.decode("utf-8"))
            if isinstance(payload, dict):
                test_cases = _import_test_cases_sheet(db, pid, payload.get("test_cases", []))
                element_checks = _import_element_checks(db, pid, payload.get("element_checks", []))
                requirements = _import_requirements(db, pid, payload.get("requirements", []))
                e2e_flows = _import_e2e_flows(db, pid, payload.get("e2e_flows", []))
                locators = _import_runtime_anchors(db, pid, payload.get("runtime_anchors", []))
            elif isinstance(payload, list):
                test_cases = _import_test_cases_sheet(db, pid, payload)
        else:
            raise ValueError("Unsupported file type. Use .xlsx, .csv, or .json")

        db.add(
            TestSuiteImport(
                project_id=pid,
                filename=filename,
                source_hash=source_hash,
                test_case_count=test_cases,
                element_check_count=element_checks,
                requirement_count=requirements,
                e2e_flow_count=e2e_flows,
                notes="Import completed",
            )
        )
        db.commit()
        if test_cases > 0:
            from app.services.test_case_canonical import reconcile_project_canonical_mappings
            from app.services.test_case_sequence import build_sequence_context
            from app.services.ui_verification_rules import reconcile_case_ui_rules

            reconcile_project_canonical_mappings(db, pid)
            seq_ctx = build_sequence_context(db, pid)
            for tc_row in db.scalars(select(TestCase).where(TestCase.project_id == pid)).all():
                reconcile_case_ui_rules(tc_row, ctx=seq_ctx)
            db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        _CASE_CACHE.pop((id(db), pid), None)
    return ImportResult(
        project_id=pid,
        filename=filename,
        source_hash=source_hash,
        duplicate=False,
        test_cases_upserted=test_cases,
        element_checks_upserted=element_checks,
        requirements_upserted=requirements,
        e2e_flows_upserted=e2e_flows,
        locators_imported=locators,
        message="Import completed successfully.",
    )


def _rows_from_xlsx_bytes(content: bytes) -> dict[str, list[dict[str, Any]]]:
    bio = io.BytesIO(content)
    wb = load_workbook(bio, data_only=True, read_only=True)
    sheets: dict[str, list[dict[str, Any]]] = {}
    for name in wb.sheetnames:
        ws = wb[name]
        rows_iter = ws.iter_rows(values_only=True)
        try:
            headers = [str(h).strip() if h is not None else f"col_{i}" for i, h in enumerate(next(rows_iter))]
        except StopIteration:
            sheets[name] = []
            continue
        data: list[dict[str, Any]] = []
        for values in rows_iter:
            if all(v is None or str(v).strip() == "" for v in values):
                continue
            data.append({headers[i]: values[i] if i < len(values) else None for i in range(len(headers))})
        sheets[name] = data
    wb.close()
    return sheets
