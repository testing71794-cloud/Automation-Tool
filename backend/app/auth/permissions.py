from __future__ import annotations

import re
from re import Pattern

ROLE_SLUGS = (
    "administrator",
    "qa_lead",
    "qa_engineer",
    "developer",
    "viewer",
)

ROLE_DISPLAY = {
    "administrator": "Administrator",
    "qa_lead": "QA Lead",
    "qa_engineer": "QA Engineer",
    "developer": "Developer",
    "viewer": "Viewer",
}

READ_BUNDLE = (
    "projects:read",
    "dashboard:read",
    "test_cases:read",
    "locators:read",
    "scripts:read",
    "execution:read",
    "workers:read",
    "figma:read",
    "knowledge:read",
    "orchestrator:read",
    "exports:read",
    "reports:read",
    "dfd:read",
)

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "administrator": frozenset({"*"}),
    "qa_lead": frozenset(
        {
            *READ_BUNDLE,
            "test_cases:write",
            "locators:write",
            "scripts:write",
            "execution:start",
            "workers:register",
            "figma:write",
            "knowledge:write",
            "orchestrator:start",
            "projects:clear_data",
            "dfd:write",
            "dfd:approve",
            "ai:suggest",
            "knowledge:global_write",
        }
    ),
    "qa_engineer": frozenset(
        {
            *READ_BUNDLE,
            "test_cases:write",
            "locators:write",
            "scripts:write",
            "execution:start",
            "workers:register",
            "dfd:write",
            "ai:suggest",
        }
    ),
    "developer": frozenset(
        {
            "projects:read",
            "dashboard:read",
            "test_cases:read",
            "locators:read",
            "scripts:read",
            "execution:read",
            "figma:read",
            "figma:write",
            "knowledge:read",
            "orchestrator:read",
            "exports:read",
            "reports:read",
            "dfd:read",
            "dfd:write",
        }
    ),
    "viewer": frozenset(READ_BUNDLE),
}


def role_has_permission(role_slug: str, permission: str) -> bool:
    perms = ROLE_PERMISSIONS.get(role_slug)
    if not perms:
        return False
    if "*" in perms:
        return True
    if permission in perms:
        return True
    if ":" in permission:
        bucket = permission.split(":", 1)[0] + ":*"
        if bucket in perms:
            return True
    return False


# (method, path_regex, permission or None for auth-only no extra perm)
ROUTE_AUTH_RULES: list[tuple[str, Pattern[str], str | None]] = [
    ("GET", re.compile(r"^/health$"), None),
    ("GET", re.compile(r"^/health/dependencies$"), None),
    ("GET", re.compile(r"^/projects$"), "projects:read"),
    ("GET", re.compile(r"^/projects/active$"), "projects:read"),
    ("POST", re.compile(r"^/projects$"), "projects:write"),
    ("PATCH", re.compile(r"^/projects/\d+$"), "projects:write"),
    ("POST", re.compile(r"^/projects/\d+/activate$"), "projects:write"),
    # projects:clear_data is checked in the route against the path project_id.
    ("GET", re.compile(r"^/projects/\d+/clear-module-data/preview$"), None),
    ("POST", re.compile(r"^/projects/\d+/clear-module-data$"), None),
    ("GET", re.compile(r"^/system/database-health$"), "dashboard:read"),
    ("GET", re.compile(r"^/dashboard$"), "dashboard:read"),
    ("GET", re.compile(r"^/readiness$"), "dashboard:read"),
    ("GET", re.compile(r"^/deployment/gates$"), "dashboard:read"),
    ("POST", re.compile(r"^/deployment/gates/[56]/approve$"), None),
    ("GET", re.compile(r"^/acceptance/checklist$"), "dashboard:read"),
    ("GET", re.compile(r"^/requirements/matrix$"), "exports:read"),
    ("GET", re.compile(r"^/requirements/matrix/excel$"), "exports:read"),
    ("GET", re.compile(r"^/traceability/matrix$"), "exports:read"),
    ("GET", re.compile(r"^/traceability/matrix/excel$"), "exports:read"),
    ("GET", re.compile(r"^/reports/generation$"), "reports:read"),
    ("GET", re.compile(r"^/reports/generation/download$"), "reports:read"),
    ("GET", re.compile(r"^/reports/(coverage|locators|scripts)$"), "reports:read"),
    ("GET", re.compile(r"^/reports/(coverage|locators|scripts)/download$"), "reports:read"),
    ("GET", re.compile(r"^/test-cases$"), "test_cases:read"),
    ("GET", re.compile(r"^/test-cases/export/excel$"), "exports:read"),
    ("POST", re.compile(r"^/test-cases/generate$"), "test_cases:write"),
    ("POST", re.compile(r"^/test-cases/approve$"), "test_cases:write"),
    ("GET", re.compile(r"^/test-cases/nav-path/audit$"), "test_cases:read"),
    ("POST", re.compile(r"^/test-cases/nav-path/apply$"), "test_cases:write"),
    ("GET", re.compile(r"^/test-cases/[^/]+/nav-path$"), "test_cases:read"),
    ("GET", re.compile(r"^/test-cases/[^/]+$"), "test_cases:read"),
    ("PATCH", re.compile(r"^/test-cases/[^/]+$"), "test_cases:write"),
    ("GET", re.compile(r"^/test-cases/[^/]+/element-checks$"), "test_cases:read"),
    ("POST", re.compile(r"^/import$"), "test_cases:write"),
    ("GET", re.compile(r"^/locators$"), "locators:read"),
    ("POST", re.compile(r"^/locators/sync-figma$"), "locators:write"),
    ("GET", re.compile(r"^/locators/differences$"), "locators:read"),
    ("GET", re.compile(r"^/locators/missing$"), "locators:read"),
    ("GET", re.compile(r"^/locators/conflicts$"), "locators:read"),
    ("POST", re.compile(r"^/locators/conflicts/resolve$"), "locators:write"),
    ("GET", re.compile(r"^/locators/evidence$"), "locators:read"),
    ("GET", re.compile(r"^/locators/\d+/evidence$"), "locators:read"),
    ("POST", re.compile(r"^/locators/verify-bulk$"), "locators:write"),
    ("POST", re.compile(r"^/locators$"), "locators:write"),
    ("PATCH", re.compile(r"^/locators/\d+$"), "locators:write"),
    ("DELETE", re.compile(r"^/locators/\d+$"), "locators:write"),
    ("POST", re.compile(r"^/locators/discover$"), "locators:write"),
    ("POST", re.compile(r"^/locators/import$"), "locators:write"),
    ("POST", re.compile(r"^/locators/capture-hierarchy$"), "locators:write"),
    ("POST", re.compile(r"^/locators/verify$"), "locators:write"),
    ("POST", re.compile(r"^/locators/recovery/suggest$"), "locators:read"),
    ("POST", re.compile(r"^/scripts/generate$"), "scripts:write"),
    ("GET", re.compile(r"^/scripts$"), "scripts:read"),
    ("GET", re.compile(r"^/scripts/validation$"), "scripts:read"),
    ("GET", re.compile(r"^/scripts/export/zip$"), "exports:read"),
    ("GET", re.compile(r"^/scripts/\d+$"), "scripts:read"),
    ("PUT", re.compile(r"^/scripts/\d+$"), "scripts:write"),
    ("GET", re.compile(r"^/scripts/\d+/download$"), "exports:read"),
    ("GET", re.compile(r"^/devices$"), "execution:read"),
    ("GET", re.compile(r"^/devices/connectivity$"), "execution:read"),
    ("GET", re.compile(r"^/devices/[^/]+/packages$"), "execution:read"),
    ("POST", re.compile(r"^/execution/preflight$"), "execution:read"),
    ("POST", re.compile(r"^/execution/start$"), "execution:start"),
    ("POST", re.compile(r"^/execution/scripts/start$"), "execution:start"),
    ("GET", re.compile(r"^/execution/apps$"), "execution:read"),
    ("POST", re.compile(r"^/execution/apps/upload$"), "execution:start"),
    ("GET", re.compile(r"^/execution$"), "execution:read"),
    ("GET", re.compile(r"^/execution/[^/]+$"), "execution:read"),
    ("GET", re.compile(r"^/execution/[^/]+/progress$"), "execution:read"),
    ("POST", re.compile(r"^/execution/[^/]+/retry$"), "execution:start"),
    ("POST", re.compile(r"^/execution/[^/]+/cancel$"), "execution:start"),
    ("GET", re.compile(r"^/execution/[^/]+/report/[^/]+$"), "reports:read"),
    ("GET", re.compile(r"^/execution/[^/]+/cases/[^/]+/artifacts$"), "execution:read"),
    ("GET", re.compile(r"^/execution/[^/]+/cases/[^/]+/artifacts/[^/]+$"), "execution:read"),
    ("GET", re.compile(r"^/apps$"), "scripts:read"),
    ("POST", re.compile(r"^/apps/upload$"), "scripts:write"),
    ("GET", re.compile(r"^/figma/versions$"), "figma:read"),
    ("POST", re.compile(r"^/figma/versions$"), "figma:write"),
    ("POST", re.compile(r"^/figma/ingest$"), "figma:write"),
    ("GET", re.compile(r"^/figma/config$"), "figma:read"),
    ("GET", re.compile(r"^/figma/connection-status$"), "figma:read"),
    ("PUT", re.compile(r"^/figma/config$"), "figma:write"),
    ("POST", re.compile(r"^/figma/fetch$"), "figma:write"),
    ("POST", re.compile(r"^/figma/check-changes$"), "figma:read"),
    ("POST", re.compile(r"^/figma/pipeline/run$"), "figma:write"),
    ("GET", re.compile(r"^/figma/pipeline/jobs$"), "figma:read"),
    ("GET", re.compile(r"^/figma/pipeline/[^/]+$"), "figma:read"),
    ("GET", re.compile(r"^/workflow/stages$"), "orchestrator:read"),
    ("GET", re.compile(r"^/workflow/jobs$"), "orchestrator:read"),
    ("POST", re.compile(r"^/workflow/jobs$"), "orchestrator:start"),
    ("GET", re.compile(r"^/workflow/jobs/[^/]+$"), "orchestrator:read"),
    ("POST", re.compile(r"^/workflow/jobs/[^/]+/resume$"), "orchestrator:start"),
    ("POST", re.compile(r"^/workflow/jobs/[^/]+/approve-gate$"), "orchestrator:start"),
    ("POST", re.compile(r"^/workflow/jobs/[^/]+/cancel$"), "orchestrator:start"),
    ("GET", re.compile(r"^/figma/preview-file$"), "figma:read"),
    ("POST", re.compile(r"^/orchestrator/jobs$"), "orchestrator:start"),
    ("GET", re.compile(r"^/orchestrator/jobs/[^/]+$"), "orchestrator:read"),
    ("POST", re.compile(r"^/orchestrator/jobs/[^/]+/cancel$"), "orchestrator:start"),
    ("GET", re.compile(r"^/screens$"), "figma:read"),
    ("GET", re.compile(r"^/screens/\d+/elements$"), "figma:read"),
    ("GET", re.compile(r"^/screens/\d+/preview$"), "figma:read"),
    ("GET", re.compile(r"^/nav-flows$"), "figma:read"),
    ("POST", re.compile(r"^/nav-flows$"), "figma:write"),
    ("POST", re.compile(r"^/nav-flows/seed$"), "figma:write"),
    ("POST", re.compile(r"^/nav-flows/rebuild$"), "figma:write"),
    ("POST", re.compile(r"^/nav-flows/clarify$"), "figma:write"),
    ("GET", re.compile(r"^/nav-flows/diagnostics$"), "figma:read"),
    ("POST", re.compile(r"^/nav-flows/approve$"), "figma:write"),
    ("POST", re.compile(r"^/nav-flows/import$"), "figma:write"),
    ("GET", re.compile(r"^/nav-flows/report/download$"), "reports:read"),
    ("GET", re.compile(r"^/nav-flows/paths$"), "figma:read"),
    ("GET", re.compile(r"^/nav-flows/[^/]+$"), "figma:read"),
    ("GET", re.compile(r"^/clarifications$"), "figma:read"),
    ("POST", re.compile(r"^/clarifications/sync$"), "figma:write"),
    ("POST", re.compile(r"^/clarifications/apply-kb-rules$"), "figma:write"),
    ("POST", re.compile(r"^/clarifications$"), "figma:write"),
    ("POST", re.compile(r"^/clarifications/resolve-selected$"), "figma:write"),
    ("GET", re.compile(r"^/clarifications/export$"), "exports:read"),
    ("POST", re.compile(r"^/clarifications/\d+/answer$"), "figma:write"),
    ("POST", re.compile(r"^/clarifications/\d+/state$"), "figma:write"),
    ("POST", re.compile(r"^/clarifications/\d+/regenerate$"), "scripts:write"),
    ("POST", re.compile(r"^/execution/plan$"), "execution:read"),
    ("GET", re.compile(r"^/execution/plans$"), "execution:read"),
    ("POST", re.compile(r"^/execution/clean-state$"), "execution:start"),
    ("GET", re.compile(r"^/knowledge$"), "knowledge:read"),
    ("POST", re.compile(r"^/knowledge$"), "knowledge:write"),
    ("PATCH", re.compile(r"^/knowledge/\d+$"), "knowledge:write"),
    ("GET", re.compile(r"^/knowledge/categories$"), "knowledge:read"),
    ("POST", re.compile(r"^/knowledge/revalidation/check$"), "knowledge:write"),
    # Global scope additionally requires knowledge:global_write (checked in the route).
    ("POST", re.compile(r"^/clarifications/\d+/save-knowledge$"), "knowledge:write"),
    ("GET", re.compile(r"^/dfd$"), "dfd:read"),
    ("GET", re.compile(r"^/dfd/metrics$"), "dfd:read"),
    ("POST", re.compile(r"^/dfd/upload$"), "dfd:write"),
    ("GET", re.compile(r"^/dfd/versions/\d+$"), "dfd:read"),
    ("GET", re.compile(r"^/dfd/versions/\d+/file$"), "dfd:read"),
    ("GET", re.compile(r"^/dfd/versions/\d+/export$"), "exports:read"),
    ("POST", re.compile(r"^/dfd/versions/\d+/(analyse|extract|compare|accept-suggested)$"), "dfd:write"),
    ("POST", re.compile(r"^/dfd/mappings/\d+/confirm$"), "dfd:write"),
    ("POST", re.compile(r"^/dfd/versions/\d+/approve$"), "dfd:approve"),
    ("POST", re.compile(r"^/dfd/resolve-questions$"), "figma:write"),
    ("GET", re.compile(r"^/ai/status$"), "figma:read"),
    ("GET", re.compile(r"^/ai/suggestions$"), "figma:read"),
    ("POST", re.compile(r"^/ai/suggestions/generate$"), "ai:suggest"),
    ("POST", re.compile(r"^/ai/suggestions/\d+/decide$"), "figma:write"),
    # AI Configuration: credentials/model/toggles are administrator-only (ai:admin); keys never returned.
    ("GET", re.compile(r"^/ai/config$"), None),
    ("GET", re.compile(r"^/ai/availability$"), None),
    ("PUT", re.compile(r"^/ai/config$"), "ai:admin"),
    ("PUT", re.compile(r"^/ai/credentials/(cursor|gemini)$"), "ai:admin"),
    ("DELETE", re.compile(r"^/ai/credentials/(cursor|gemini)$"), "ai:admin"),
    ("POST", re.compile(r"^/ai/test-connection$"), "ai:admin"),
    ("GET", re.compile(r"^/ai/models$"), "ai:admin"),
    ("GET", re.compile(r"^/ai/usage$"), "figma:read"),
    ("GET", re.compile(r"^/ai/requests$"), "figma:read"),
    ("POST", re.compile(r"^/ai/analyse$"), "ai:suggest"),
    ("POST", re.compile(r"^/ai/analyse/cancel$"), "ai:suggest"),
    ("GET", re.compile(r"^/ai/module-suggestions$"), "figma:read"),
    ("POST", re.compile(r"^/ai/module-suggestions/\d+/decide$"), "test_cases:write"),
    ("POST", re.compile(r"^/ai/jobs$"), "ai:suggest"),
    ("GET", re.compile(r"^/ai/jobs$"), "figma:read"),
    ("GET", re.compile(r"^/ai/jobs/\d+$"), "figma:read"),
    ("POST", re.compile(r"^/ai/jobs/\d+/(cancel|resume)$"), "ai:suggest"),
]


def lookup_route_permission(method: str, path: str) -> str | None | bool:
    """Return permission string, None (authenticated only), or False if unmatched."""
    for rule_method, pattern, perm in ROUTE_AUTH_RULES:
        if rule_method == method and pattern.match(path):
            return perm
    return False


PROJECT_SCOPED_PERMS = frozenset(
    p
    for _, _, p in ROUTE_AUTH_RULES
    if p and p not in ("projects:read", "projects:write", "ai:admin")
)