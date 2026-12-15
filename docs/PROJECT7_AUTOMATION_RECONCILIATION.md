# Project 7 Automation Reconciliation — 24 blocked + 4 N/A — 2026-12-15

Scope: **Test demo New Sprocket Live** (project 7) only. Preserves LEAVLY P8 and QA-1768–1831 audit work.

## Before / after (Android script inventory, `semantic_json`)

| Metric | Before remediation | After remediation |
|---|---:|---:|
| Script rows (android) | 126 | 126 |
| Ready (no `blocked_reasons`, not N/A) | 103 | **108** |
| Execution-blocked (`blocked_reasons`) | 19 | **14** |
| Platform N/A (`platform_not_applicable`) | 4 | **4** |
| Executable Android count (excl. N/A) | 122 | **122** |

Backup: `data/backups/portal_pre_p7_24blocked_20261215T120532Z.db` (pre-work); `data/backups/portal_post_p7_24blocked_20261215T124500Z.db` (post-work). SQLite integrity: `ok`.

## Root causes fixed (generator/readiness, not per-script patches)

1. **`_derive_observable_state_recipe`** — did not match approved QA phrasing (`must remain disabled`, generic `button`), destination-outcome cases (`ON_05B`/`ON_05F`/`CR_01A` after tap), or android-only locator scope when screen metadata included iOS.
2. **`reconcile_evidence_backed_state_recipes`** — did not fold case title/expected into quotes; did not retry per-platform recipe resolution.
3. **`navigation_completeness`** — `Other sign up|log in failure` steps lacked named `FIXTURE_CONTROLLED_BACKEND_FAILURE` ref from QA-1764/1765.
4. **`script_generator`** — `focused` / `password_masked` / `keyboard_visible` were compiled in code but stale exports blocked on unsupported-kind or fabricated keyboard locator; missing-locator filter now excludes keyboard driver checks.

## Per-case final status (28 IDs)

### A — Backend failure prerequisites (12)

All remain **genuine execution blockers** until `FIXTURE_CONTROLLED_BACKEND_FAILURE` (or equivalent approved fault injection) is provisioned per QA-1764/1765. Scripts regenerated with explicit blocker text (not Manual Only).

| Case | Final Android script status | Blocker |
|---|---|---|
| AUTO-UI-0066 | Blocked | `FIXTURE_CONTROLLED_BACKEND_FAILURE` for Other sign up failure |
| AUTO-UI-0067 | Blocked | same |
| AUTO-UI-0068 | Blocked | same |
| AUTO-UI-0072 | Blocked | `FIXTURE_CONTROLLED_BACKEND_FAILURE` for Other log in failure |
| AUTO-UI-0073 | Blocked | same |
| AUTO-UI-0074 | Blocked | same |
| AUTO-UI-0370 | Blocked | sign-up failure fixture |
| AUTO-UI-0371 | Blocked | sign-up failure fixture |
| AUTO-UI-0372 | Blocked | sign-up failure fixture |
| AUTO-UI-0373 | Blocked | log-in failure fixture |
| AUTO-UI-0374 | Blocked | log-in failure fixture |
| AUTO-UI-0375 | Blocked | log-in failure fixture |

### B — Missing executable assertions (9)

| Case | Final status | Notes |
|---|---|---|
| AUTO-UI-0348 | **Ready** | `visible_and_disabled` on `auth_signup_btn_submit` |
| AUTO-UI-0349 | **Ready** | same recipe pattern |
| AUTO-UI-0352 | **Ready** | submit + existing-email fixtures → `screen_visible` ON_05B |
| AUTO-UI-0353 | **Ready** | valid signup path → destination assertion |
| AUTO-UI-0356 | **Blocked** | ON_02G: Figma locators absent; only runtime webview keys — in-app browser oracle needs approved Figma/developer locators or QA device capture |
| AUTO-UI-0357 | **Blocked** | field-persistence/back-nav recipe not evidenced on ON_02G screen scope (evidence references ON_02A); genuine gap |
| AUTO-UI-0361 | **Ready** | invalid credentials → ON_05F |
| AUTO-UI-0366 | **Ready** | disabled submit on ON_05A |
| AUTO-UI-0368 | **Ready** | disabled submit on ON_05B (email in use) |

### C — Unsupported assertions (2)

| Case | Final status | Notes |
|---|---|---|
| AUTO-UI-0350 | **Ready** | `focused` + `keyboard_visible` (no locator for keyboard) |
| AUTO-UI-0355 | **Ready** | `password_masked` toggle via existing helpers |

### D — Incomplete navigation (1)

| Case | Final status | Notes |
|---|---|---|
| AUTO-UI-0127 | **Ready** | Full ON_02C launch path restored; **approval preserved** (`approved`) |

### Platform mismatch exports (4)

| Case | Final status | Notes |
|---|---|---|
| AUTO-UI-0007 | **N/A (android)** | iOS-only screen scope; excluded from executable Android counts |
| AUTO-UI-0009 | **N/A (android)** | same |
| AUTO-UI-0027 | **N/A (android)** | same |
| AUTO-UI-0029 | **N/A (android)** | same |

## Remaining genuine blockers / QA decisions

- **Provision** `FIXTURE_CONTROLLED_BACKEND_FAILURE` (or approved API fault-injection hook) for ON_05D/ON_05G failure and recovery flows — **12 cases** (Group A).
- **ON_02G automation**: approve Figma TestIDs for Privacy Policy / in-app webview, or QA-approved device locators; clarify ON_02G vs ON_02A for field-persistence case **0357** — **2 cases** (0356, 0357).

## Validation (dev-verified)

- Targeted pytest: **27 passed** (`test_platform_automation_eligibility`, `test_functional_scenario_generation`, `test_scenario_interpretation` including new `must remain disabled` recipe test).
- DB eligibility after regen: Android **73 Automatable**, **4 Not Applicable**, **4 Pending Automation Recipe** (0356/0357 + unrelated drafts), **52 Pending Locators**.
- No full-project regeneration, no destructive DB ops, no forced approvals, P8 untouched.

## Modified files

- `backend/app/services/requirement_scenario_resolver.py`
- `backend/app/services/navigation_completeness.py`
- `backend/app/services/script_generator.py`
- `backend/tests/test_platform_automation_eligibility.py`
- `backend/tests/test_scenario_interpretation.py`
- `docs/PROJECT7_AUTOMATION_RECONCILIATION.md`, `docs/CHECKPOINT.md`, `docs/HANDOVER.md`, `docs/PENDING_IMPLEMENTATION.md`, `docs/DEV_LOCK.json`