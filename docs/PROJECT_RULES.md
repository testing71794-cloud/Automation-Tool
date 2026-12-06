# Project Rules

1. **One portal** — enhance in place; no parallel app or full rebuild of working modules.
2. **Execution engine sacred** — `executor.py`, `session.py`, `nav.py`, device lock/preflight: extend only with evidence.
3. **Data preservation** — no wipe of `portal.db` or `data/suite_build/` without explicit user request; backup before migrations (`data/backups/`).
4. **Honest metrics** — dashboard/reports use SQLite denominators; empty DB shows zero, not cached suite_build totals.
5. **DFD order** — cases, queues, exports follow navigation graph — never alphabetical sort.
6. **Phase gates** — implementation Phases 3–11 only when user (or scoped sibling task) authorizes; see `docs/PHASE_PLAN.md`.
7. **Token discipline** — targeted reads/greps; no repeated full-repo audits; deterministic first, AI only when needed.
8. **Secrets** — tokens masked in API; never in git, logs, or knowledge bodies.
9. **Device truth** — mock/API tests ≠ physical-device pass; state iOS limits honestly.

Cursor always-apply rules: `.cursor/rules/portal-core.mdc`, `docs-metrics.mdc`.