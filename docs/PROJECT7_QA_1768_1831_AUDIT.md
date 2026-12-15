# Project 7 QA-1768–QA-1831 — RESOLVED (9 remaining) — 2026-12-15

## Checkpoint (verified)

- Scope: Project 7 (`Test demo New Sprocket Live`, id=7) only. LEAVLY Project 8 untouched (53 cases; QA answered 43 / dismissed 49).
- Backup before this resolve: `data/backups/portal_pre_p7_qa9_resolve_20261215T133337Z.db`.
- Integrity: `PRAGMA quick_check = ok`; foreign-key violations `0`.

## Disposition (QA-1768–1831 range)

| Status | Count |
|---|---|
| Approved from existing evidence (prior batch) | **41** |
| Approved this batch (8 of 9 former opens) | **8** |
| Dismissed (prior) | **14** |
| Dismissed this batch (QA-1787 N/A) | **1** |
| Open | **0** |
| Range total | **64** |

Project 7 QA totals after resolve: **open 0 / approved 347 / dismissed 107**.

### Resolutions for the former 9 opens

| QA ID | Status | Source | Classification / outcome |
|---|---|---|---|
| 1768 | approved | Approved DFD | No outgoing CR_01A DFD edges → feature tiles UI-only; do not invent destinations; do not block home UI/arrival cases. |
| 1774 | approved | Approved DFD | `home_btn_log_in` present (QA-1777) but no CR_01B→login-options edge → destination undefined; UI verify only; do not invent ON_03A/B. |
| 1780 | approved | Previous QA Resolution | Failed social auth: stay on originating options + feedback/retry (QA-1459) + error-nav same-screen; DFD provider routes “Not designed”; no CR_02F.2 invent. |
| 1787 | dismissed | Approved DFD | CR_02G.3/4 not applicable to ON_02B social (no edges; 1222 Not designed). |
| 1809 | approved | Approved DFD | Forgot Password approved only ON_03C→ON_04A (1251); no ON_05F→ON_04A invent; ON_05F control UI-only. |
| 1812 | approved | Approved DFD | No-account shown after **Send Recovery Email** submit (1266 validation_outcome), not blur/input (QA-1797/1799). |
| 1813 | approved | Previous QA Resolution | **No approved unregistered-email fixture exists** — honest answer; ON_04C→ON_05H automation remains fixture-blocked. |
| 1815 | approved | Previous QA Resolution | Clean launch only (QA-1348/1381); returning-session restore undefined; clean_run_start default. |
| 1817 | approved | Previous QA Resolution | Uninterrupted 5s splash only (QA-1381); interrupt/background timing unspecified — do not invent. |

No locators, fixtures, destinations, or expected copy were fabricated.

## Cases / scripts (after resolve)

| Metric | Before | After |
|---|---|---|
| Open QA | 9 | **0** |
| Active cases | 133 | **133** |
| Approved / draft | 129 / 4 | **129 / 4** |
| Android Automatable (active elig) | 66 | **73** |
| Android Pending Locators | 52 | **52** |
| Android Pending Automation Recipe | 11→4 (elig snapshot) | **4** |
| Android N/A | 4 | **4** |
| iOS Automatable | 0 | **0** |
| iOS Pending Locators | 129 | **129** |
| Android scripts (active) | 126 | **126** (0 missing for Automatable) |
| iOS scripts | 0 | **0** (0 iOS locator rows) |
| Design Ready | 76 | **76** |
| Pending Developer ID | 46 | **46** |
| Blocked (readiness tile) | 0 | **0** |
| Manual Only | 0 | **0** |
| Platform N/A scripts | 4 | **4** |

Impacted cases re-applied NAV/SEQ (no new clarifications) and targeted Android script regen for linked approved cases.

### Remaining genuine residual blockers (not open QA)

1. **FIXTURE_CONTROLLED_BACKEND_FAILURE** (12): `AUTO-UI-0066`–`0074` (subset), `0370`–`0375` — pending controlled backend failure fixture (QA-1764/1765).
2. **ON_02G recipe/locators** (2): `AUTO-UI-0356`, `0357` — no executable assertions; runtime_discovered WebView/title not Figma/developer-approved.
3. **Unregistered-email fixture**: QA-1813 closed with “none available”; path ON_04C→ON_05H stays non-automatable until fixture provisioned.

## Validation

- Focused pytest: `test_leavly_qa_resolution.py`, `test_dfd_kb_ai_qa.py`, `test_functional_scenario_generation.py`, `test_master_portal_rules.py` — **exit 0** (1 skipped in suite).
- P8 LEAVLY unchanged: 53 cases; QA answered 43 / dismissed 49.
- No physical device run; no live Figma fetch.

## Modified artifacts

- DB only (Project 7 QA rows + eligibility/script touch for impacted cases). Backup retained.
- Docs: this file, `HANDOVER.md`, `CHECKPOINT.md`, `PENDING_IMPLEMENTATION.md`, `DEV_LOCK.json`.
