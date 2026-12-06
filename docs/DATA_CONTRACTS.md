# Data Contracts

Authoritative store: **SQLite** `data/portal.db` (`SCHEMA_VERSION=3`). Disk knowledge: `data/suite_build/**` (reconcile via APIs, not second DB).

## Entity chain

```text
Project → FigmaVersion → Screen → Element → NavFlow → TestCase → Locator → GeneratedScript → Execution → ExecutionResult → Report (files)
```

**Phase 4 addendum:** `knowledge_records` (optional `project_id` for GLOBAL rows).

## Isolation

- Every domain row has `project_id` (except global knowledge).
- Active project: `GET /api/projects/active`.
- Unique keys per project for case IDs and locator identities.

## Key paths

| Artifact | Path |
|----------|------|
| Imports | `data/imports/<project-slug>/` |
| Scripts | `data/scripts/projects/<project-slug>/<platform>/` |
| Reports | `data/reports/<run_id>/` |
| Pipeline jobs (current) | `data/artifacts/pipeline_jobs/` |
| DFD nav map | `data/suite_build/automation_cache/dfd_nav_map.json` |
| Backups | `data/backups/portal.*.db` |

## Migration policy

- Additive via `backend/app/migrations.py` only.
- Backup to `data/backups/` before structural change.
- Do not auto-restore backups unless user instructs.

## Current DB state (2026-12-05)

`projects=1`; `test_cases`, `locators`, `screens`, `elements`, `nav_flows`, `executions`, `generated_scripts`, `figma_versions` = **0**. Pre-clear backup: `portal.pre-clear-20261205-164916.db`.