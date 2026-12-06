# Architecture

Local-first **Intelligent Mobile Automation Portal** — React/Vite UI (`:5173`), FastAPI + SQLite (`:8000`), Appium execution on physical devices.

## Layers

| Layer | Location | Notes |
|-------|----------|--------|
| UI | `frontend/src/pages/*`, `AppShell.tsx` | Seven primary routes + execution WS |
| API | `backend/app/api/routes.py` | `/api` prefix |
| Services | `backend/app/services/*` | Workflow + **protected** `executor.py` |
| Runtime automation | `backend/app/automation/*` | Session, **nav.py** (DFD), helpers |
| Data | `data/portal.db`, `data/suite_build/` | DB per-project; disk knowledge retained |

## Workflow data flow

**Figma REST:** incremental `depth=1/2` + batched `/nodes` (not full-file GET); per-token spacing, `Retry-After` persistence, single-flight per `file_key`, version/ETag cache under `data/figma/<slug>/`.

```text
Figma ingest → screens/elements → figma_extracted locators (repo sync)
            → nav_flows (+ unresolved clarification)
            → test_cases (nav/functional/ui/additional)
            → generated_scripts (Draft until verified locators)
            → executions → reports
```

Locator statuses: `figma_extracted` / `verified` / `unverified` / `missing` / `duplicate` / `stale` — Figma IDs are never Appium-verified. `verified` (UI label "Runtime Verified") is set only by `POST /api/locators/verify` on a device; manual create/edit/import rejects it. Knowledge records sit beside this chain — inform, do not replace runtime evidence.

**Non-device reports** (`services/portal_reports.py`, SQLite only, zero AI): coverage dimensions (Navigation / Functional / UI / Element / Requirement, floored pct) built on `test_coverage_inventory.py`; locator status report; static script validation (syntax + readiness ladder) and scripts ZIP export. Convert Selected runs client-side per-screen batches over `POST /api/test-cases/generate` (progress / cancel / resume).

## Protected core

Do not rewrite: `executor.py`, `automation/session.py`, `automation/nav.py`, `devices.py` preflight/lock. Extend via routes and additive services only.

## References

- Full requirements: `docs/MASTER_SPECIFICATION.md`
- Contracts: `docs/DATA_CONTRACTS.md`, `docs/PHASE1_ARCHITECTURE_CONTRACT.md`
- Status: `docs/IMPLEMENTATION_STATUS.md`