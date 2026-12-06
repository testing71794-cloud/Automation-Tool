# Phase 1 Audit — Portal vs Master Specification

Evidence date: **2026-12-05**. DB counts from `data/portal.db`: `projects=1`; `test_cases`, `locators`, `screens`, `elements`, `nav_flows`, `executions`, `generated_scripts`, `figma_versions` = **0**.

## Summary matrix

| Area | Status | Evidence |
|------|--------|----------|
| Dashboard | **PARTIAL** | `backend/app/services/dashboard.py`, `GET /api/dashboard`, `frontend/src/pages/DashboardPage.tsx` — pipeline stage UI exists; metrics empty until DB repopulated |
| Figma & Flow | **IMPLEMENTED** | `frontend/src/pages/FigmaFlowPage.tsx`, `AppShell` route `/figma-flow`; APIs `GET/PUT /figma/config`, `POST /figma/fetch`, `POST /figma/ingest`, screens/elements |
| Figma token + 90d | **IMPLEMENTED** | `FigmaFlowPage.tsx` countdown; `PUT /figma/config` token fields in `schemas.py` |
| Check Changes | **IMPLEMENTED** | `backend/app/services/figma_changes.py`, `POST /figma/check-changes` |
| Pipeline | **PARTIAL** | `backend/app/services/pipeline_jobs.py` steps `ingest,seed,discover,generate_dry_run`; JSON under `data/artifacts/pipeline_jobs/`; UI poll on FigmaFlowPage — no DB-persisted job table; scripts/execution/run not in pipeline steps |
| Test Cases | **PARTIAL** | `TestCasesPage.tsx`, `GET/POST /test-cases`, `POST /import`, `backend/app/services/importer.py` — **0 rows** after clear; import path proven historically (README, pre-clear backup counts) |
| Generate drafts | **IMPLEMENTED** | `POST /test-cases/generate` (`test_generator.py`, default `dry_run=true`); UI "Generate drafts (preview)" on `TestCasesPage.tsx` |
| Locators + discover | **PARTIAL** | `LocatorsPage.tsx`, `locator_discovery.py`, `POST /locators/discover`; `locator_coverage.py` gates suite_build cache when DB empty |
| Scripts | **PARTIAL** | `ScriptsPage.tsx`, `script_generator.py`, `/scripts/*` — **0** `generated_scripts` in DB; on-disk scripts remain under `data/scripts/projects/hp-sprocket-sense/` |
| Automation Execution | **IMPLEMENTED (PROTECTED)** | `ExecutionPage.tsx`, `executor.py` (~1.2k LOC), `session.py`, `nav.py`; APIs `/execution/preflight|start|{run_id}|cancel|report` |
| Reports | **IMPLEMENTED** | `reports.py`, `ReportsPage.tsx`, `GET /execution/{run_id}/report/{kind}`; sample outputs under `data/reports/` |
| NavFlow / nav.py | **IMPLEMENTED** | `nav_flows.py`, `NavFlow` model, `/nav-flows`, `/nav-flows/seed` → `dfd_nav_map.json`; runtime **`backend/app/automation/nav.py`** (PROTECTED) |
| DB schema (screens/elements/nav_flows) | **IMPLEMENTED** | `backend/app/models/entities.py`, `migrations.py` `FIGMA_PIPELINE_TABLES`, `SCHEMA_VERSION=3` |
| Knowledge base on disk | **IMPLEMENTED** | `data/suite_build/` (ledger, fragments, `automation_cache/`, `automation_pipeline/`) |
| UI sidebar (7 sections) | **IMPLEMENTED** | `frontend/src/components/layout/AppShell.tsx` nav order matches spec |
| Settings section | **MISSING** | Figma config lives on Figma & Flow page only; no `/settings` route |
| E2E validation / Playwright | **MISSING** | Ad-hoc artifacts `data/artifacts/_e2e_*.json`; no committed Playwright suite in repo root |
| Canonical nav graph generation | **PARTIAL** | Seed from DFD JSON + nav flows table; full Figma-prototype graph builder not evident as single service |
| Figma a11y curated export | **PARTIAL** | Artifacts `data/artifacts/FIGMA_A11Y_LOCATORS_*`; not clearly wired as first-class API beyond ingest/locators |

## PROTECTED execution engine — do not rebuild

| Module | Path | Role |
|--------|------|------|
| Pytest/Appium worker | `backend/app/services/executor.py` | Runs cases, DFD nav integration, recovery, report finalization |
| Appium session lifecycle | `backend/app/automation/session.py` | `SessionRequest`, lock, recreate, soft recover |
| DFD runtime navigation | `backend/app/automation/nav.py` | Swipe onboarding, Create tab, case navigation maps |
| Device preflight/lock | `backend/app/services/devices.py` | ADB discovery, preflight, ports, package resolve |
| Report writers | `backend/app/services/reports.py` | JUnit/HTML/Excel generation |

**Supporting (extend carefully):** `backend/app/services/script_generator.py`, `backend/app/automation/helpers_template.py`.

## Pre-clear baseline (restorable)

From `data/backups/portal.pre-clear-20261205-164916.README.txt`: 1076 cases, 11892 locators, 357 screens, 10001 elements, 18 nav_flows, 1087 scripts, 31 executions — restorable from backup if user requests.