---
description: Evidence, reporting honesty, and checkpoint handover protocol (synced with .cursor/rules/docs-metrics.mdc)
---

# Metrics, Evidence & Handover Honesty

- Dashboard and reports must derive all numerators and denominators strictly from SQLite (or explicit execution artifacts) for the active project — never fabricated or stale cached totals.
- Never fabricate locators, mark Figma-extracted IDs as `verified` without device evidence, or mark unsupported script steps as automated.
- Separate **implementation / development-verified status** (pytest, TypeScript/Vite build, SQLite fixtures) from **live-validation status** (live Figma API fetch, physical Android/iOS runs).
- Update `docs/VALIDATION_RESULTS.md` only from real executed runs.
- After each validated module, update `docs/HANDOVER.md`, `docs/CHECKPOINT.md`, `docs/IMPLEMENTATION_STATUS.md`, and `docs/REQUIREMENT_MATRIX.json` with completed work, changed files, pending tasks, blockers, and validation evidence, then release/update `docs/DEV_LOCK.json`.
