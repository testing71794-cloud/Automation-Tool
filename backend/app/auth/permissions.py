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
    ("POST", re.compile(r"^/projects/\d+/activate$"), "projects:write"),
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
    ("GET", re.compile(r"^/test-cases/[^/]+$"), "test_cases:read"),
    ("PATCH", re.compile(r"^/test-cases/[^/]+$"), "test_cases:write"),
    ("GET", re.compile(r"^/test-cases/[^/]+/element-checks$"), "test_cases:read"),
    ("POST", re.compile(r"^/import$"), "test_cases:write"),
    ("GET", re.compile(r"^/locators$"), "locators:read"),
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
    ("GET", re.compile(r"^/execution$"), "execution:read"),
    ("GET", re.compile(r"^/execution/[^/]+$"), "execution:read"),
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
    ("GET", re.compile(r"^/nav-flows/[^/]+$"), "figma:read"),
    ("GET", re.compile(r"^/knowledge$"), "knowledge:read"),
    ("POST", re.compile(r"^/knowledge$"), "knowledge:write"),
    ("PATCH", re.compile(r"^/knowledge/\d+$"), "knowledge:write"),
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
    if p and p not in ("projects:read", "projects:write")
)