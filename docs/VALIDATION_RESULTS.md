# Validation Results

## Independent Validation & Offline Simulation Fix — 2026-12-10 (Antigravity)

- **Confirmed defects fixed (`0` production DB writes, `0` device runs, `0` live Figma calls):**
  - `backend/app/services/script_helpers_v2.py`: Added missing `NoSuchElementException`, `WebDriverException`, and `_is_fatal_webdriver_error` to `EXTENDED_HELPERS_MODULE`.
  - `backend/app/services/script_validator.py`: Compiled/loaded `EXTENDED_HELPERS_MODULE` into an in-memory `support.helpers` module (`_load_helpers_module()`) inside `simulate_script_offline()`, eliminating `SIM_IMPORT_ERROR` across all scripts.
  - `backend/app/services/script_generator.py`: Avoided redundant target-screen `assert_screen_loaded` after target element assertions.
- **Revalidation evidence:**
  - `pytest backend/tests -q --tb=short`: **314 passed, 1 skipped, 0 failed** (`exit code 0`, `11m36s`).
  - Frontend `npx tsc --noEmit -p tsconfig.app.json; npm run build`: **0 errors** (`4.01s`).
  - Project 7 `script_validation_report(db, 7, platform="android", simulate=True)`: `static_valid=120`, `logic_valid=120`, `offline_simulation_passed=116`, `validation_failed=4` (`AUTO-UI-0001`, `0002`, `0003`, `0026`, `0028` all `Design Ready` with positive & negative mock simulation passing; `AUTO-UI-0045..0048` on disk caught cleanly as `SIM_SKIP_TOUCHED_DRIVER` because their un-regenerated on-disk files call `launch_app(driver)` before `pytest.skip`).
  - Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 lines modified**. `PRAGMA quick_check`: `ok`. `:8000/api/health` and `:5173/` HTTP `200`. Exports verified: Excel `120` rows, ZIP `120` scripts (`126` entries, `bad_crc=None`), validation CSV `447` bytes.

## Full Regression & Read-Only Verification — 2026-12-10 (Cursor handover)

- **Full backend regression (`pytest backend/tests -q --tb=short`)**: **314 passed, 1 skipped, 0 failed** (exit code 0, 251.9s). All five previously open regression failures (`test_ai_service.py`, `test_batch2_coverage_approvals.py`, `test_production_hardening.py`, `test_signup_later_qa.py`, `test_standalone_figma_scope_regression.py`) are resolved and passing.
- **Frontend build (`npm --prefix frontend run build` / `tsc -b && vite build`)**: **0 errors** (1.93s).
- **Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`)**: **0 lines modified**.
- **Local DB & live servers (read-only)**:
  - `data/portal.db` `PRAGMA quick_check`: `ok` (6 projects, 1,398 cases, 283 approved, 460 scripts, 1,002 `knowledge_records`).
  - `http://127.0.0.1:8000/api/health` → `200`; `http://127.0.0.1:5173/` → `200`.
- **Project 7 (`Test demo New Sprocket Live`, read-only)**:
  - 30 active screens, 120/120 approved cases, 120/120 `syntax_valid=1` Android scripts, 77 approved / 2 dismissed clarifications.
  - Coverage (`coverage_report`): 752 inventory items — `navigation` 88/188 (46.8%), `functional` 27/124 (21.7%), `ui` 177/343 (51.6%), `element` 204/467 (43.6%), `requirement` 0/0.
  - Script validation (`script_validation_report`): 120 total (`static_valid=120`, `logic_valid=120`; preserved DB scripts remain at 116 `Blocked`, 4 `Pending Developer ID Implementation`, `offline_simulation_passed=0` without mutating production DB).
  - ZIP export (`write_scripts_zip` to temp archive): 120 scripts, 126 entries, `bad_crc=None`.
- **Live-validation status**: No APK execution, Appium sessions, physical device runs, live Figma calls, or production DB writes were performed.

## Project 7 editable-field approval — 2026-12-10

The user approved checking Full Name, Email, and Password on AUTO-UI-0032, 0036, 0040, 0044, 0092, 0096, 0100 and 0104. Portal records QA-1419 through QA-1426 and their versioned KB entries were verified in SQLite. The generator consumes each case's approved node list only for its recorded platform, screen and Figma version. The existing case definitions and portal script files were preserved.

The separate regenerated Project 7 Android ZIP contains 120 scripts. All compiled and collected with strict markers. The eight newly approved cases passed mock Android input checks and rejected 24 independently injected non-editable fields without writing form data. The eight missing-ID cases (AUTO-UI-0009 through 0012 and AUTO-UI-0045 through 0048) skipped before requesting a driver. The other 112 are design-ready and pending physical-device validation. No Appium or live Figma call was made.

## Project 7 locator reconciliation — 2026-12-10

Recovered 17 of 33 skipped Android scripts using same-screen Figma node provenance and existing authoritative locator values. Legacy labels now map through imported elements, and interchangeable repeated checks resolve only when they cover the entire matching field group. Legacy rows with a null removal flag remain eligible. Matched error messages use their exact design copy. Existing approved cases, scripts and production SQLite data were preserved.

The regenerated bundle has 104 design-ready cases, eight pending developer IDs (AUTO-UI-0009 through 0012 for ON_06C and AUTO-UI-0045 through 0048 for ON_02G / its ON_06E trigger) and eight pending QA (AUTO-UI-0032, 0036, 0040, 0044, 0092, 0096, 0100, 0104). QA must name the two editable fields or approve checking all three. The accepted choices have existing Android locators with exact node provenance in the report.

Offline evidence: 120 compiled and collected with strict markers; all 16 blocked cases skipped without a driver; the 17 recovered scripts passed mock-driver positive checks and rejected injected disabled-control failures. Twelve targeted backend tests and the focused locator-binding recheck passed. TypeScript and the frontend build passed. Physical runtime verification remains pending.

## Project 7 Android script package — 2026-12-10

Regenerated 120 approved Android scripts in an isolated SQLite copy and published a separate ZIP and case-level validation JSON. Existing portal script records and source files were preserved. All 120 compiled and collected with strict Pytest markers. All 33 cases with missing or unresolved mandatory Automation ID mappings skipped without requesting the Appium driver. The other 87 are design-ready and still require device validation. Optional visual assertions that could not be mapped uniquely appear as manual checks in the report.

- Blocked tests no longer request or call the Appium driver. Incomplete navigation, missing mandatory assertion targets and transitions without destination anchors are explicitly blocked.
- Assertions resolve missing target keys only from unique exact copy or Figma element label on the current screen. Validation-state checks leave field values intact. Unspecified swipes and structured inputs lack an executable fallback.
- An offline regression exercises generated app launch, input, tap and a deliberately failing enabled check on a mock driver. Locator retries propagate WebDriver transport and session exceptions. The protected execution engine has no diff.
- All 15 targeted backend tests passed across script generation, design readiness, NAV-PATH-001 and execution handoff. TypeScript and the frontend production build passed. No physical device, live Figma or AI calls were made.

## Codex continuation checkpoint — 2026-12-10

**Status: partial, development validation only.** Existing cases, approvals, projects and execution history were inspected with read-only queries. No physical device, live Figma, or AI requests were issued. The protected execution engine has no diff.

- **Coverage.** Functional verification requires an explicit interaction. Quoted locator text and category-level additional coverage claims no longer count as exact evidence. Navigation claims come from the resolved path instead of all incident edges. Gap-only generation evaluates pending inventory and skips existing titles. Unknown swipe directions in repaired drafts remain pending QA.
- **Scripts.** Compile verifies executable Python syntax, including errors that AST parsing alone accepts. Blank or partial error text no longer passes a contains assertion. Destination checks use destination-screen anchors. Validation recompiles the current on-disk file. Saves and regeneration archive prior contents, and regeneration preserves scripts identified as manually edited. Existing project script files were audited without regeneration.
- **Execution.** For future authorized adapter runs, Android resets the specified package on the selected device before the pytest/Appium subprocess and records the result. The adapter reserves a process-wide device slot and port for each subprocess. JUnit failures across multiple entries are checked, stale XML is removed, and a nonzero pytest exit cannot pass. Android failures can capture ADB diagnostics independently of the session. The current adapter executes independent pytest processes per case and does not retain verified journey state across them. Automatic crash replay and iOS clean-state verification remain open.
- **Downloads.** Test case XLSX and list share filter predicates. ZIP packages include dependent locator modules and document current CLI settings. Selected and filtered scripts can be exported as ZIP or validation CSV. Export responses use request-local data.
- **Read-only project audit.** Six projects, 1,398 cases, 283 approved cases, 460 script records, three execution records and 993 KB records. SQLite quick check returned ok. Project 7 has an approved case for all 30 screens. Exact inventory coverage is 88/188 navigation items, 0/124 functional controls, and 173/343 UI elements. No linked requirement items were available in that inventory. Its 120 existing Android scripts compile, with 112 design-ready and eight pending developer IDs. Zero were runtime verified.
- **Export evidence.** Project 7's full Android ZIP collected 120 tests offline. Full and two-case Excel and ZIP artifacts passed archive integrity checks. An in-process API with fixture auth and SQLite read-only mode returned 120 approved records across pages, 120 static checks, two selected CSV and ZIP entries, and 120 filtered Excel records.
- **Open.** Requirement-driven functional and alternative path generation, comprehensive suite semantic validation and offline simulation, full regression reconciliation, Gemini-only runtime provider configuration, and authenticated browser validation remain incomplete. Project 7's splash duration still requires approved evidence. No additional cases or duplicate removals were written to the production DB.

*Stub — last known evidence from portal history (pre-clear DB). Re-run after Phase 3 data restore.*

### Final regression evidence for this checkpoint

The full backend run reported eight failures. Follow-up runs passed the stale approved branch-order regression, approved DFD swipe action regression, and Android connectivity response regression after their fixes. The latest targeted adapter, design-time, worker and connectivity run passed 23 tests, the script revision and filtered Excel run passed four tests, and the QA, DFD and navigation sequence run passed 46 tests. TypeScript and the Vite production build passed.

The five failures without a verified fix are the AI missing-key message contract (`test_ai_service.py`), bulk approval refresh expectation (`test_batch2_coverage_approvals.py`), old connectivity snapshot test seam (`test_production_hardening.py`), named manual Figma trigger expectation (`test_signup_later_qa.py`), and speculative default Additional generation expectation (`test_standalone_figma_scope_regression.py`). The initial full run preceded the latest adapter, connectivity and branch-order edits.


## Automated

| Check | Last known | Evidence |
|-------|------------|----------|
| Backend health | Pass when portal running | `GET /api/health` |
| API workflow smoke | Partial | Ad-hoc `data/artifacts/_e2e_*.json` |
| Playwright UI | Out of scope | Appium-only portal; backend pytest + frontend build |
| pytest expansion | Partial | `backend/tests` (limited) |

## Device (HP Sprocket Sense)

| Check | Last known | Notes |
|-------|------------|-------|
| Onboarding 1–4 swipes | Intermittent passes | Requires physical Android + Appium |
| Acceptance IDs 0003–0006 | Scripts existed pre-clear | Re-verify after restore |
| Report finalize | **DONE** | Executor finalize-before-quit |
| Targeted navigation observation (not a test run) | Observed 2026-12-07 17:08 | Device `ZA222RFQ75` (Motorola Edge 50 Fusion), app `com.caglobal.hp.sprocket` 1.0.4, Appium UiAutomator2 noReset, user-authorized. Sign up options → tap "I already have an account" → Log In options (answers QA-0277 corroboration). App exposes no resource-ids (content-desc only), so developer identifiers were not device-verified. Evidence `data/device_evidence/hp-sprocket-sense/20261207-170811/`; 0 Appium sessions before/after. |

## Honesty policy

Do not update this file with fabricated pass rates. Record `run_id`, device UDID, and artifact paths only from actual runs.
## 2026-12-10 — P7 coverage / scripts / readiness audit (offline, Project 7 `test-demo-new-sprocket-live`)

Scope: offline validation only. No APK execution, no Appium session, no device reset or clean-state run, no live Figma REST call, no Figma modification.
Implementation / dev-verified status: **yes** (offline). Live-validation status: **not run** (no device evidence exists for this run).
Backups: `data/backups/portal_before_p7_coverage_audit_20261210_175216.db`, `data/backups/portal_before_p7_phase2_regen_20261210_180354.db`.

### Coverage (`coverage_report`, real portal DB, 30 screens, 752 inventory items)

| Dimension | Covered | Total | % | Meaning |
|---|---|---|---|---|
| Navigation (edges) | 88 | 188 | 46.8 | edge covered only when an approved case traverses it |
| Functional (interactive controls) | 17 | 124 | 13.7 | control counts only when an approved tap/input step exercises it |
| UI (element verification) | 173 | 343 | 50.4 | all 173 automatable elements covered; 170 text/label elements have no Figma Automation ID (blocked for automation) |
| Element (UI + functional) | 190 | 467 | 40.6 | derived from the two rows above |

Screen level: 30 of 30 screens have at least one approved case.
Approved cases: 120 (Screen Verification 53, Navigation 30, UI Verification 30, Negative 7). NAV-PATH-001 `validate_case`: 120 complete.
Honest gap: functional coverage is low because most interactive controls are only verified, not exercised. Only 7 negative cases exist.

### Scripts and readiness

- 120 scripts regenerated (`generate_scripts`, bulk_all). 120 AST-valid. `pytest --collect-only` on `data/scripts/projects/test-demo-new-sprocket-live/android/tests`: 120 collected. 0 TODO/placeholder hits.
- Script readiness: 112 `Design Ready / Pending Runtime Validation`, 8 `Pending Developer ID Implementation`, 0 `Blocked` (was 12 Blocked before regeneration).
- The 8 pending cases are skipped with reason prefix `Pending Developer ID Implementation:` (not a silent skip): AUTO-UI-0009..0012 (ON_06C Onboarding Step 2) and AUTO-UI-0045..0048 (ON_02G Privacy Policy, incl. Terms / Privacy link).
- Eligibility recalculation: capability Automatable 120; readiness Design Ready 112, Pending Developer ID Implementation 8, Blocked 0.
- Approval-preserving nav text refresh: 3 splash cases (AUTO-UI-0001/0002/0003) refreshed, approval preserved (`approval_preserved=3`), 117 unchanged, 0 blocked.

### Backend regression

- Targeted: `test_nav_path_001.py` (all pass), `test_phases_2_to_6_parallel_workers.py` (all pass), `test_design_time_pipeline.py` (pass), `test_tc_seq_001.py` (2 open, see below).
- Full `pytest backend/tests`: 308 collected, 10 failed. NOT a clean pass.

Open failures, classified:
1. Decision required (branch-ordering conflict): `test_tc_seq_001::test_unordered_branches_raise_qa_with_candidate_orders_then_answer_resolves`, `test_tc_seq_001::test_project_isolation` (expect QA for unordered branch points), `test_answer_approve_feedback::test_unreachable_case_cites_dedicated_question_and_answer_unblocks_it` (depends on the same rule). Current code orders independent Figma/QA/DFD branches by name priority with no QA question (encoded by `test_figma_evidence_repair_and_approval::test_independent_branches_never_raise_branch_order_blocker`). Project 7 has 0 branch ambiguities either way, so no live data is affected.
2. Pre-existing / unrelated to P7 work: `test_ai_service::test_ai_buttons_disabled_message_when_not_configured` (message text drift), `test_connectivity_platform::test_devices_connectivity_no_sessions` (`usb_note` key missing), `test_production_hardening::test_connectivity_uses_single_snapshot` (monkeypatches `unified_connectivity.device_connectivity_summary`; the function lives in `devices.py`).
3. Unresolved, root cause not yet isolated: `test_batch2_coverage_approvals::test_element_level_coverage_and_approvals` (new toggle element not reported as a pending functional item), `test_dfd_kb_ai_qa::test_approve_fills_gaps_and_auto_resolves_questions` (swipe edge action carries extra keys `trigger_name`/`trigger_node_id`), `test_signup_later_qa::test_approved_sign_up_later_conflict_is_not_re_raised_and_qa_edge_is_executable` (named Figma prototype trigger without Automation ID now returns a manual tap instead of None), `test_standalone_figma_scope_regression::test_standalone_prototype_scope_excludes_legacy_boards_chrome_and_extracts_reactions` (generator produces no `additional` candidates; gap model reports them covered).

### Decisions taken in this window (documented, reversible)

- Approval gate: explicitly selected cases are never rewritten by draft navigation repair; only `approve_all_drafts` (repair-and-approve) auto-corrects drafts. QA approves exactly the content it reviewed. Alternative (repair on every approval) was measured: 7 failures vs 6 on the related subset.
- New readiness state `Pending Developer ID Implementation` (never executable; skipped with reason; counted as not runnable in readiness and portal reports).
- TC-SEQ element verification scope kept as `suite_level_ui_case`: non-UI cases of a screen delegate full-element verification to that screen's comprehensive UI case (AGENTS.md single-screen rule). The generation test was updated to assert this scope.
- Plan blockers: runtime locator pre-verification stays diagnostic only (never a plan blocker), per Phase 4.
- Test expectations updated only where the product rule changed: `test_design_time_pipeline` (DT-0003 -> PENDING_DEVELOPER_ID), `test_nav_path_001` (Design Ready NP-HOME is not a plan blocker), `test_tc_seq_001` (generation scope).
