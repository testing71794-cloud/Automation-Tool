"""Master Spec §31 — deployment gates 1–6 with evidence (gates 5–6 require human sign-off)."""
from __future__ import annotations

from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.migrations import SCHEMA_VERSION
from app.models import DeploymentGateApproval, ProjectMembership, User
from app.services.acceptance import build_acceptance_checklist
from app.services.requirement_matrix import build_requirement_matrix

GateStatus = Literal["ready", "pending", "blocked", "passed"]


def _gate(
    gate: int,
    title: str,
    status: GateStatus,
    *,
    evidence: list[str] | None = None,
    reasons: list[str] | None = None,
    approval: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "gate": gate,
        "title": title,
        "status": status,
        "evidence": evidence or [],
        "reasons": reasons or [],
        "approval": approval,
    }


def _latest_approvals(db: Session) -> dict[int, DeploymentGateApproval]:
    rows = db.scalars(
        select(DeploymentGateApproval)
        .where(DeploymentGateApproval.gate_number.in_((5, 6)))
        .order_by(DeploymentGateApproval.approved_at.desc())
    ).all()
    out: dict[int, DeploymentGateApproval] = {}
    for row in rows:
        if row.gate_number not in out:
            out[row.gate_number] = row
    return out


def _gate1_status(matrix: dict[str, Any], acceptance: dict[str, Any]) -> dict[str, Any]:
    rows = matrix.get("rows", [])
    not_impl = [r for r in rows if r.get("status") == "NOT IMPLEMENTED"]
    failed_checks = [
        c for c in acceptance.get("checks", []) if c.get("mandatory") and c.get("status") == "failed"
    ]
    if failed_checks:
        return _gate(
            1,
            "Local implementation complete",
            "blocked",
            evidence=[f"matrix_rows:{len(rows)}", f"not_implemented:{len(not_impl)}"],
            reasons=[c["title"] for c in failed_checks],
        )
    if not_impl:
        return _gate(
            1,
            "Local implementation complete",
            "pending",
            evidence=[f"matrix_rows:{len(rows)}"],
            reasons=[f"{len(not_impl)} spec rows still NOT IMPLEMENTED"],
        )
    return _gate(
        1,
        "Local implementation complete",
        "passed",
        evidence=[f"matrix_rows:{len(rows)}", "docs/REQUIREMENT_MATRIX.json"],
        reasons=[],
    )


def _gate2_status(acceptance: dict[str, Any]) -> dict[str, Any]:
    blocking = [
        c
        for c in acceptance.get("checks", [])
        if c.get("mandatory") and c.get("status") in {"failed", "blocked"}
    ]
    if blocking:
        return _gate(
            2,
            "Local end-to-end verification successful",
            "blocked",
            evidence=["backend/tests (fixture tier)"],
            reasons=[c["title"] for c in blocking],
        )
    pending = [
        c for c in acceptance.get("checks", []) if c.get("mandatory") and c.get("status") == "actual_project_pending"
    ]
    if pending:
        return _gate(
            2,
            "Local end-to-end verification successful",
            "pending",
            evidence=[
                "backend/tests/test_readiness_platform.py",
                "backend/tests/test_acceptance_platform.py",
            ],
            reasons=["Fixture/dev tier green; project device validation still pending"],
        )
    return _gate(
        2,
        "Local end-to-end verification successful",
        "passed",
        evidence=["acceptance checklist fixture_dev_verified"],
        reasons=[],
    )


def _gate3_status() -> dict[str, Any]:
    env = settings.app_env
    if env == "local":
        return _gate(
            3,
            "Isolated staging deployment and migration rehearsal",
            "pending",
            evidence=[f"app_env={env}", f"schema_version={SCHEMA_VERSION}"],
            reasons=["APP_ENV still local — run staging rehearsal before external exposure"],
        )
    return _gate(
        3,
        "Isolated staging deployment and migration rehearsal",
        "ready",
        evidence=[f"app_env={env}", "docker-compose.yml", f"schema_version={SCHEMA_VERSION}"],
        reasons=["Confirm backup/restore drill and migration log in staging runbook"],
    )


def _gate4_status(db: Session, acceptance: dict[str, Any]) -> dict[str, Any]:
    user_count = db.scalar(select(func.count()).select_from(User).where(User.is_active.is_(True))) or 0
    membership_count = db.scalar(select(func.count()).select_from(ProjectMembership)) or 0
    auth_ok = acceptance.get("summary", {}).get("failed", 0) == 0
    evidence = [
        f"active_users:{user_count}",
        f"project_memberships:{membership_count}",
        "GET /api/workers",
        "docs/DEPLOYMENT_GUIDE.md",
    ]
    if not auth_ok:
        return _gate(4, "Multi-user, worker, performance and security acceptance", "blocked", evidence=evidence, reasons=["Acceptance checklist has failures"])
    if user_count < 2 or membership_count < 1:
        return _gate(
            4,
            "Multi-user, worker, performance and security acceptance",
            "pending",
            evidence=evidence,
            reasons=["Add project memberships and load/perf evidence before production"],
        )
    if settings.app_env == "local":
        return _gate(
            4,
            "Multi-user, worker, performance and security acceptance",
            "pending",
            evidence=evidence,
            reasons=["Security acceptance in non-local environment still required"],
        )
    return _gate(
        4,
        "Multi-user, worker, performance and security acceptance",
        "ready",
        evidence=evidence,
        reasons=["Capture perf/security run artifacts in staging"],
    )


def _approval_out(row: DeploymentGateApproval | None) -> dict[str, Any] | None:
    if not row:
        return None
    return {
        "approved_at": row.approved_at.isoformat(),
        "approved_by_user_id": row.approved_by_user_id,
        "notes": row.notes,
        "evidence_ref": row.evidence_ref,
    }


def _gate5_status(approval: DeploymentGateApproval | None, gate4: dict[str, Any]) -> dict[str, Any]:
    if approval:
        return _gate(
            5,
            "Explicit production deployment approval",
            "passed",
            evidence=[approval.evidence_ref or "deployment_gate_approvals"],
            reasons=[],
            approval=_approval_out(approval),
        )
    reasons = ["Administrator sign-off required — POST /api/deployment/gates/5/approve"]
    if gate4["status"] in {"blocked", "pending"}:
        reasons.append("Gate 4 must reach ready/passed before production approval")
    return _gate(
        5,
        "Explicit production deployment approval",
        "blocked",
        evidence=["Never auto-pass production"],
        reasons=reasons,
    )


def _gate6_status(approval: DeploymentGateApproval | None, gate5: dict[str, Any]) -> dict[str, Any]:
    if approval:
        return _gate(
            6,
            "Controlled team rollout",
            "passed",
            evidence=[approval.evidence_ref or "deployment_gate_approvals"],
            reasons=[],
            approval=_approval_out(approval),
        )
    reasons = ["Administrator sign-off required — POST /api/deployment/gates/6/approve"]
    if gate5["status"] != "passed":
        reasons.append("Gate 5 production approval required first")
    return _gate(
        6,
        "Controlled team rollout",
        "blocked",
        evidence=["Never auto-pass controlled rollout"],
        reasons=reasons,
    )


def build_deployment_gates(db: Session) -> dict[str, Any]:
    matrix = build_requirement_matrix()
    acceptance = build_acceptance_checklist(db)
    approvals = _latest_approvals(db)

    g1 = _gate1_status(matrix, acceptance)
    g2 = _gate2_status(acceptance)
    g3 = _gate3_status()
    g4 = _gate4_status(db, acceptance)
    g5 = _gate5_status(approvals.get(5), g4)
    g6 = _gate6_status(approvals.get(6), g5)

    gates = [g1, g2, g3, g4, g5, g6]
    if any(g["status"] == "blocked" for g in gates):
        overall: GateStatus = "blocked"
    elif all(g["status"] == "passed" for g in gates):
        overall = "passed"
    elif any(g["status"] == "pending" for g in gates):
        overall = "pending"
    else:
        overall = "ready"

    return {
        "app_env": settings.app_env,
        "overall_status": overall,
        "gates": gates,
        "references": ["docs/DEPLOYMENT_GUIDE.md", "docs/MASTER_SPECIFICATION.md §31"],
    }


def record_gate_approval(
    db: Session,
    *,
    gate_number: int,
    approved_by_user_id: int,
    notes: str | None,
    evidence_ref: str | None,
) -> DeploymentGateApproval:
    row = DeploymentGateApproval(
        gate_number=gate_number,
        approved_by_user_id=approved_by_user_id,
        notes=(notes or "").strip() or None,
        evidence_ref=(evidence_ref or "").strip() or None,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row