# Phase Plan (§29 — eleven phases)

**Phases 1–2 complete** after docs/rules agent (2026-12-05). Do not execute Phase 3+ without explicit user instruction.

| Phase | Goal | Effort | Tokens | Deps | Status |
|-------|------|--------|--------|------|--------|
| **1** | Audit, protected engine ID, architecture contracts | S | Low | — | **Done** |
| **2** | Master spec, derivative docs, Cursor rules, ignore | S | Low | 1 | **Done** |
| **3** | Authoritative data (restore `portal.pre-clear-*` or import) | S | Low | User choice | Pending |
| **4** | Knowledge base (DB, API, seed, Settings UI) | M | Low | — | Sibling |
| **5** | Nav graph / `dfd_order` / onboarding swipes | M | Med | 3 | Pending |
| **6** | Figma + durable pipeline jobs | L | Med | 3,5 | Pending |
| **7** | Locators, coverage, Figma↔runtime gates | M | Med | 3 | Pending |
| **8** | Case bulk generate/import + traceability | L | Med–High | 5–6 | Pending |
| **9** | Scripts + static validation | M | Low | 7–8 | Pending |
| **10** | Reports honesty, Dashboard, Settings | M | Low | 3,9 | Pending |
| **11** | E2E API + UI + Android acceptance evidence | M | Med | 3,9,10 | Pending |

**Recommended Phase 3 start:** confirm restore vs import → verify `projects=1` scoping → run dashboard/locator smoke with non-zero honest counts (no executor changes).