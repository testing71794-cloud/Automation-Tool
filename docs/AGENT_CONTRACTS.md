# Agent Contracts

Master agent coordinates specialized work with **non-overlapping file ownership** and shared contracts (`docs/DATA_CONTRACTS.md`).

## Roles (from Master Spec §2)

| Agent | Owns (primary) | Must not |
|-------|----------------|----------|
| Architecture / audit | `docs/*`, rules | Feature code without phase gate |
| Figma | `figma_client.py`, `figma_ingest.py`, `figma_changes.py`, `FigmaFlowPage.tsx` | Executor |
| Nav / sequence | `nav_flows.py`, seed data, minimal `nav.py` maps | Rewrite `nav.py` |
| Cases | `test_generator.py`, `importer.py`, `TestCasesPage.tsx` | Wipe approved suite |
| Locators | `locator_discovery.py`, `locator_coverage.py`, `LocatorsPage.tsx` | Figma node IDs as locators |
| Scripts | `script_generator.py`, `ScriptsPage.tsx` | Duplicate runner |
| Execution | **Read-only** on protected modules | Rewrite executor/session |
| DB/API | `migrations.py`, `entities.py`, `routes.py` | Destructive migration without backup |
| UI/UX | `AppShell`, pages, Settings/KB UI | Eighth sidebar module for KB |
| Reporting | `dashboard.py`, `reports.py`, Dashboard/Reports pages | Fabricated percentages |
| E2E QA | `backend/tests`, Playwright (when added), artifacts | Claim device pass without run |
| Token / perf | Caching, incremental Figma | Premium models by default |

## Handoffs

- Define schema/API types before parallel UI + backend.
- Protected execution integrates only through existing `/execution/*` and script/locator inputs.
- Reject mocked or unverified implementations at merge review.

## Phase scope

This agent completed **Phase 1–2 (docs/rules) only**. KB implementation is a sibling (Phase 4).