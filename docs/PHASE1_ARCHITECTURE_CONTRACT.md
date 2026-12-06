# Phase 1 Architecture Contract

Shared contracts for all later phases. **No feature work in Phase 1** — documentation and rules only.

## Shared data model (authoritative: SQLite + disk)

| Entity | Table / store | Owner module |
|--------|---------------|--------------|
| Project | `projects` | `services/projects.py` |
| Suite import | `test_suite_imports` | `services/importer.py` |
| Test case | `test_cases` | importer, `test_generator.py` |
| Element check | `element_checks` | importer |
| Locator | `locators` | importer, `locator_discovery.py` |
| Figma version | `figma_versions` | `figma_ingest.py`, `figma_client.py` |
| Screen | `screens` | `figma_ingest.py`, `locator_discovery.py` |
| Element (design) | `elements` | `figma_ingest.py` |
| Nav flow | `nav_flows` | `nav_flows.py` |
| Script | `generated_scripts` | `script_generator.py` |
| Execution | `executions`, `execution_results` | `executor.py` |
| Reports | files under `data/reports/<run_id>/` | `reports.py` |

**Disk knowledge (read-mostly):** `data/suite_build/**` — not a second DB; reconciliation via import/discover APIs.

**Project isolation:** all queries scoped by `project_id`; active project via `GET /api/projects/active`.

## API surface (integration points)

Prefix: `/api` in `backend/app/api/routes.py` (representative):

- Workflow: `/figma/*`, `/nav-flows`, `/screens`, `/test-cases/generate`, `/locators/discover`, `/scripts/generate`, `/execution/*`
- Ops: `/dashboard`, `/projects`, `/health`, `/devices`

Frontend client: `frontend/src/lib/api.ts` — single place to extend types.

## File ownership

| Concern | Primary files | May touch in later phases |
|---------|---------------|---------------------------|
| Figma ingest/fetch | `figma_client.py`, `figma_ingest.py`, `figma_changes.py` | FigmaFlowPage |
| Pipeline orchestration | `pipeline_jobs.py` | FigmaFlowPage, dashboard |
| Case generation | `test_generator.py`, `test_case_preview.py` | TestCasesPage |
| Locator discovery | `locator_discovery.py`, `locator_coverage.py` | LocatorsPage |
| Script generation | `script_generator.py` | ScriptsPage |
| **Execution (frozen core)** | `executor.py`, `automation/*`, `devices.py` | routes only for new params |
| Reporting | `reports.py`, `dashboard.py` | DashboardPage, ReportsPage |

## Protected modules policy

1. **No rewrites** of executor/session/nav/devices core behavior without explicit user approval.
2. New navigation evidence → extend `nav_flows` seed + optional `nav.py` maps; do not fork a second runner.
3. Report generation must remain **finalize-before-quit** (executor contract).

## Implementation checkpoints (for phases 2+)

| Checkpoint | Definition of done |
|------------|-------------------|
| CP-DATA | Project has cases/locators restored or re-imported; dashboard non-zero honest counts |
| CP-FIGMA | Figma fetch + ingest persists screens/elements; check-changes detects delta |
| CP-FLOW | `nav_flows` seeded; cases carry `dfd_order` / screen linkage |
| CP-CASES | Generate inserts (dry_run off) or import final suite; sequence matches DFD |
| CP-LOCATORS | Discover imports verified locators; coverage metric un-gated |
| CP-SCRIPTS | Scripts generated for acceptance set; syntax-valid |
| CP-EXEC | Onboarding 1–4 pass on physical Android via portal (existing engine) |
| CP-REPORT | Dashboard matches run reports for same `run_id` |
| CP-E2E | Automated portal smoke (API + UI) + documented device evidence |

## Migrations

- Only via `backend/app/migrations.py` — backup to `data/backups/` before structural change.
- Prefer additive columns/tables (`FIGMA_PIPELINE_TABLES` pattern).

## Token discipline

- Phase work: targeted grep/read; one architecture doc pass per phase.
- Runtime: cache Figma exports under project/version; incremental `check-changes`.