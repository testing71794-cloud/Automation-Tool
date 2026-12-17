## Current Project 7 handoff — 2026-12-17 (supersedes older Project 7 notes below)

- Current state: 151 active + 70 historical = 221 cases; 134 Android and 126 iOS scripts. Eleven new Draft cases are present; do not auto-approve. Windows-to-Mac plan: `docs/MAC_MIGRATION_CHECKLIST.md`.
- Latest 235-reference coverage: 28 Fully Covered, 138 Partially Covered, 62 Possible Overlap, 7 Missing, 0 Out of Scope. Full case-wise mapping: `data/backups/coverage_gap_mapping_project_7_20261217T075812Z.csv` and companion JSON.
- Remaining evidence gaps: E2E-007 rapid swipes (no approved outcome), E2E-014 relaunch during onboarding, E2E-130 reused reset link, E2E-131 expiry behavior, E2E-175 authenticated relaunch (QA-1815 unresolved), E2E-200 Home feature transitions, E2E-201 bottom-tab transitions. Do not block supported edge cases for missing locators; do not invent outcomes.
- Open portal clarifications: QA-1927 (controlled provider authorization-failure fixture), QA-1929 (separate post-input privacy/persistence route). Neither blocks AUTO-UI-0357 or independent supported scenarios.
- Physical execution is not requested. Targeted offline regressions passed (57); DB integrity is clean. One preserved AUTO-UI-0100 Android script has a file/registry hash discrepancy and needs review before regeneration.
## Pending — Project 7 evidence-backed cases — 2026-12-17

- Review and approve Draft cases `AUTO-UI-0406`–`AUTO-UI-0412`. The generated scripts for `0406` Android and `0407` iOS are offline-valid but not eligible for execution until case approval.
- Answer QA-1927 with a reproducible provider authorization-failure test fixture/trigger. Then update and validate `AUTO-UI-0410`; do not substitute a network failure.
- Reconcile pre-existing `AUTO-UI-0357`: its title maps to the confirmed Privacy Policy → Back → email-sign-up path, but persisted steps/expected result still include an unrelated registration submission and CR01A result. The case was not duplicated or edited in this batch. Regenerate its platform scripts after correction.
- Perform physical Android/iOS validation only after approval and when the corresponding device/WDA is available. No runtime result was claimed.

## Pending — Physical Mac cutover validation — 2026-12-16

- Migration prep shipped (host detection, local iOS inventory, Start_Portal.sh, checklist). After copying `data/` to the dedicated Mac: run `docs/MAC_MIGRATION_CHECKLIST.md` sections C–D with physical Android + iOS USB devices; capture `run_id`s; WDA Apple team signing still required for iOS smoke.
- Do not claim Runtime Verified from prep alone.

## Completed — Project 7 coverage and generation continuation — 2026-12-17

- 133 active portal cases and 133 exported cases were compared with 235 reference cases. Coverage statuses: 14 full, 94 partial, 58 possible overlap, 69 missing. 92 rows carry a reference workbook QA-review flag; portal open QA count is 0.
- Offline universal-generation preview produced no new candidate or clarification. Evidence-derived candidates were duplicates/already covered or lacked an approved, specific behavior. No case, script, approval, or execution-history data was changed.
- AUTO-UI-0347 is approved and valid for Android+iOS; both current scripts passed offline syntax/hash/staleness checks and remain scoped to ON_02C. No physical device run was requested or performed.
- Remaining product decision: approve requirement evidence/expected outcomes for reference cases classified Missing or Possible Overlap before creating cases. See matching artifacts and details in `docs/CHECKPOINT.md` and `docs/HANDOVER.md`.

## Pending — AUTO-UI-0095 Terms Automation ID in APK — 2026-12-16

- Re-confirmed live after ON_06E hyperlink batch (`on06e_live_probe_20261216T142407Z`): `onboarding_link_terms` still absent (ID+ACCESSIBILITY_ID=0); privacy ID present. Android readiness **PENDING_DEVELOPER_ID**. App team must ship clickable Terms with exact ID; then re-verify + regen 0095. No invented XPath/text fallbacks.
- **Done this batch:** `AUTO-UI-0025`/`0357` Android 3× pass + Runtime Verified; spot `0086`/`0084` pass. iOS Mac Appium/SSH timed out — retry when Tailscale/WDA available.

## Pending — Project 7 remaining after user fixtures — 2026-12-16

- Only remaining product ask: **`FIXTURE_CONTROLLED_BACKEND_FAILURE`** for Android Blocked **14** / iOS Blocked **12**: `0066–0068`, `0072–0074`, `0370–0375`, `0400`, `0402`. Need an approved way to force controlled signup/login failure (test flag, mock account, or backend hook) — not network interruption.
- Unregistered email + login credentials applied locally. ON_02G (`0025`) Ready via hyperlink-open verification (no destination IDs). Manual Only remain: `0354`, `0377`, `0356`.
- iOS WDA/Mac signing still on hold separately. `AUTO-UI-0095` blocked on APK Terms ID (above).

## Pending — Project 7 remaining blocked after sheet audit — 2026-12-16

- Superseded by blocked-21 section above (`0095` already Ready; manuals separated; fixtures still required).

## Pending — after parallel suite execution — 2026-12-16

- Parallel architecture shipped (device-level locks, active runs API/UI, port/`derivedDataPath` isolation, consolidated batch reports). Restart backend + Vite to load.
- Optional live proof: simultaneous Android+iOS or two Android UDIDs when hardware allows. Offline dual-start API evidence already in `test_parallel_suite_execution.py`.
- iOS WDA / iPhone X / Mac signing remains on hold (below) — not required for parallel architecture.

## Pending — Mac WDA / Appium UDID for portal iOS runs — 2026-12-16

- Portal preflight false-positive + actionable banner fixes shipped; refresh Vite/backend to load them.
- Connected **iPhone X** UDID `1ec84fbd1b24c8ff03b16aeb2026f68ed6772cbe` — portal preview OK for `AUTO-UI-0083/0081/0084` with bundle `com.sprocket.panoramas` (product ID; enter in Execution Bundle ID field).
- **Genuine Mac blockers (no portal bypass / no run_id yet):** (1) WDA activity log — *Signing for WebDriverAgentRunner requires a development team*; (2) iPhone X UDID absent from `xcodebuild -showdestinations` for WebDriverAgentRunner (xctrace online ≠ WDA destination); (3) confirm Sprocket IPA install via successful session/`activate_app` once WDA works (`devicectl` app listing remains inconclusive).
- After WDA team + destination recognition: Start 3+ cases and capture `run_id`. Android path OK (`run-7177094bc530`). Project 7 blocked-case fixture audit remains paused separately.

## Pending — after Android connectivity + 4-case pass — 2026-12-16

- Connectivity / cross-platform device selection fix shipped; live Android run `run-7177094bc530` **4/4 passed**.
- Refresh Execution page (Vite) so UI picks up platform-clear + 12s connectivity abort.
- iOS Mac/WDA blockers supersede the older “0 apps hard block” note — see section above.

## Pending — iOS bundle install + WDA signing — 2026-12-16

- Superseded by Mac WDA / Appium UDID pending above (portal empty-listing false positive fixed; Bundle ID path clear).

## Pending — iOS Start Execution after gate fix — 2026-12-16

- UI/backend gate fixed: Start no longer requires a prior manual Verify when a connected iPhone is selected.
- Superseded by bundle-install + WDA signing pending above.

## Pending — Project 7 Android blocked-case audit — 2026-12-16

- User paused work for Cursor continuation. No application code, DB, case, locator, or generated script was changed; no regression suite was run.
- Read-only baseline: 129 approved of 133 active cases; 132 Android scripts; 105 case-level eligible; 20 case-level blocked; 3 Manual Only; 4 Android Not Applicable; 1 Pending Locators. Two manual-only scripts (`AUTO-UI-0354`, `AUTO-UI-0377`) explain why script-only readiness shows 22 blocked.
- Remaining: verify the locator classification for ON_06E `Disclaimer` / `AUTO-UI-0095`; determine whether `AUTO-UI-0370/0373` can be compiled from their approved steps without assumptions; verify fixture and QA evidence for the 12 backend-failure and 4 unregistered-email cases; then fix confirmed false blockers and regenerate only affected scripts.
- Exact case list and provisional evidence are in the top section of `docs/HANDOVER.md` and `docs/CHECKPOINT.md`.

## Android Start Execution repeat — 2026-12-16

- The prior live portal click reached the unified-start API and created `run-96512102adc3`. I reran one existing Android case through the same backend adapter used by that route: `AUTO-UI-0084`, run `run-82a812c93fcc`.
- Result: 1 case started, 0 passed, 0 failed, 1 infrastructure error. The test body did not run. Fresh `logs/appium.log` shows Appium `POST /session` returned 500 after 97.345 seconds: `am instrument ... AndroidJUnitRunner` never brought up UiAutomator2 on forwarded port 8201 (`ECONNREFUSED`); instrumentation exited 255 and Appium hit the 90-second launch timeout. The automatic retry then received `adb: device 'ZA222RFQ75' not found`.
- Afterward, ADB showed the phone online again (Android API 36); Appium 2.11.5 `/status` was ready, UiAutomator2 3.5.7 was installed, and `appium driver doctor uiautomator2` reported 0 required fixes. The old `appium_hub.log` is stale; the diagnosis uses current `logs/appium.log` and run artifacts.
- No source-code changes. The generated test script hash is unchanged; adapter startup refreshed the generated Android `conftest.py` helper. One intended execution record was added (Project 7 count 47 → 48); no case, locator, approval, iOS or history data was edited. No full-suite run.
- Conclusion: the Start Execution dispatch works; this repeat is blocked before test steps by a UiAutomator2 instrumentation startup failure and a transient ADB device disappearance. The captured logs do not identify the underlying Android process crash, so no code workaround or timeout increase is justified. Device-level UIA2/ADB stability remains the blocker. This follow-up supersedes the earlier no-new-run note below.

## Android execution-start diagnosis — 2026-12-16

- In the current frontend, the execution control is labelled **Start Execution**. Its `startUnified` handler posts a non-authorized plan/preflight request to `/api/execution/unified/start`, requires the browser confirmation, then posts the authorized request. The backend route dispatches `start_unified_execution` → `start_script_adapter_execution` → asynchronous Appium worker.
- Live request logs show both portal POSTs returned HTTP 200. The latest Project 7 execution is `run-96512102adc3` (`completed`, Android, `ZA222RFQ75`): 5 scripts started, 3 passed, 2 failed, 0 infrastructure errors. `AUTO-UI-0083` and `AUTO-UI-0081` failed after worker start because the transient splash anchor `launch_splash_logo_sense` was not observed before the downstream screen appeared. `AUTO-UI-0084`, `AUTO-UI-0089`, and `AUTO-UI-0087` passed. This is runtime case failure, not a button/ADB/Appium session-init failure.
- ADB lists `ZA222RFQ75` connected; Appium `/status` returns ready (2.11.5); UiAutomator2 and installed package `com.caglobal.hp.sprocket` pass. A non-launching readiness check for `AUTO-UI-0084` reports 1 executable, 0 blocked, and preflight OK.
- No code or application records were changed; no new duplicate run was launched. The user asked to preserve cases, locators, navigation, scripts, database history, and iOS behavior. The UI computer-use capture was inconsistent (accessibility state identified Chrome but screenshot showed another app), so no new click was sent. The live portal logs and completed DB execution verify that the authorized button flow did start execution.
- No source/test changes. No fresh physical execution was run in this diagnostic; the existing completed device run is the runtime evidence. Do not change the two failing navigation assertions under this task's scope.

## Project 7 — execution blocker repair and locator reconciliation — 2026-12-16

- Root cause: many generated scripts were stale (`outdated:case_revised` / `outdated:p7_latest_source_reconciliation`) after approved case/source changes, so readiness rejected otherwise supported cases. The locator workbook importer also failed to restore an exact-match developer mapping after a runtime diagnostic downgraded its provenance. Fixed the generic reconcile/sync behavior and regenerated only stale eligible Android/iOS scripts.
- Readiness fix: stale scripts whose only remaining semantic issue is a missing required approved ID now remain **Pending Developer ID**; NAV/SEQ, fixture, QA, stale-content and approval gates remain enforced.
- Backup: `data/backups/portal_pre_p7_exec_blocker_repair_20261215T222707Z.db`; DB and backup integrity `ok`. Case/history totals preserved: 203 records = 133 active (129 approved) + 70 superseded. Executions 47 and results 5 unchanged.
- Current offline counts: Android 132 active scripts = 102 Ready + 3 Runtime Verified + 1 Pending Developer ID + 22 Blocked + 4 Not Applicable. iOS 124 active scripts = 101 Ready + 1 Pending Developer ID + 22 Blocked. Eligible coverage: Android has 122 approved eligible cases; iOS has 118 approved eligible cases plus 4 draft eligible cases (pending approval). Every active eligible case on both platforms has a script row. All 256 active platform script files parse offline; 2 historical script rows remain excluded.
- Pending Dev ID: `AUTO-UI-0025` (required ON_02G Privacy Policy action mapping remains incomplete per platform). Blockers: controlled-backend-failure fixture needed by `AUTO-UI-0066, 0067, 0068, 0072, 0073, 0074, 0370, 0371, 0372, 0373, 0374, 0375, 0400, 0402`; unregistered-email fixture needed by `AUTO-UI-0075, 0076, 0077, 0403`; `AUTO-UI-0095` needs approved case review for the newly mapped ON_06E Disclaimer element; `AUTO-UI-0356` awaits QA-1925; `AUTO-UI-0354` (native notification permission variants) and `AUTO-UI-0377` (ON_02G text UI check without a usable approved locator) remain manual-only; iOS drafts `AUTO-UI-0007, 0009, 0027, 0029` remain unapproved.
- Live portal check: the selected execution page displayed 118 eligible / 118 Ready, 5 Blocked, 3 Manual Only and 132 Android scripts, which does not match the current direct DB readiness counts above (122 eligible cases/platform; 22 blocked Android). A backend restart was needed to reconcile the running process, but the process-stop action was rejected by the execution policy (“blocked by policy”); no alternate process-control action was attempted. Live aggregate counters therefore remain unverified until the existing portal is restarted.
- Validation: focused pytest batch **25 passed**; Android/iOS offline AST check **256/256 passed**; 122/122 eligible cases have scripts on each platform. No physical test execution or full suite run. Android and iOS existing run history was preserved.
- Changed implementation/tests: `excel_locator_reconcile.py`, `figma_locator_sync.py`, `script_readiness.py`; `test_excel_locator_reconcile.py`, `test_locator_failure_recovery.py`, `test_design_time_pipeline.py`. Generated script content/manifests were refreshed only for affected eligible scripts.

## Project 7 — current follow-up after AUTO-UI-0357 — 2026-12-16

- AUTO-UI-0357 is resolved, approved and Ready for Execution on Android/iOS. Android script 116 and iOS script 340 are generated. No physical execution was performed; run statuses remain pending.
- QA-1926 remains open only for the separate Figma-backed persistence behavior: confirm which approved post-input path opens ON_02G. It does not block AUTO-UI-0357.
- QA-1925 remains open for ON_02G presentation mode and continues to affect AUTO-UI-0356. No ON_02G content or container-mode assertion was added to 0357.
- The original inferred DFD edge 1215 is preserved. Do not treat QA-1926 as a blocker for the confirmed onboarding-to-signup flow.

## Project 7 — post readiness/iOS parity fix — 2026-12-15

- Live **Verify Appium Session** on a selected connected iPhone (Mac Appium + WDA signing) to enable Start Execution — inventory alone is insufficient.
- Genuine residual: `AUTO-UI-0095` usable Automation ID for `onboarding_link_terms`; `0356`/`0357` Privacy Policy recipe/oracle; optional iOS locators for Design Ready `0025`/`0377`.
- Do **not** re-run full eligibility on every module switch (expensive ~2.5 s); rely on cached readiness + targeted invalidation after locator/QA/DFD/script changes.
- Triage unrelated `test_keyboard_obstruction_field_only_vs_submission_semantics` if still failing.

## Project 7 — post script-quality dual-platform sync — 2026-12-15

- Superseded by readiness fix above for Ready/Pending Dev ID/iOS script counts.
- Still needed historically noted: controlled failure fixtures; ON_02G recipes; live XCUITest verify.

## Project 7 — post QA-1768–1817 resolve — 2026-12-15

- Open product QAs for this batch: **none** (all nine closed).
- Still needed for automation: provision `FIXTURE_CONTROLLED_BACKEND_FAILURE` (12 cases); approve Figma/developer ON_02G locators + recipes for `0356`/`0357`; provision unregistered-email fixture (QA-1813 answered “none available”).
- Optional: soft-refresh Execution so Blocked tile matches live readiness (0 Blocked).

## Portal-wide remote iOS — live follow-up — 2026-12-15

- Save portal-wide Appium URL in Settings → Devices & Workers (seeded from any existing project URL on first read). Optionally set Mac SSH user (e.g. `pratima`) with key-based SSH so inventory lists connected UDIDs.
- On Mac: keep Appium on `0.0.0.0:4723` `/wd/hub`; trust/connect the iPhone to use (e.g. Xr `00008020-…`). Execution: select that connected device — do not require the old Project 7 offline UDID.
- Session-verified status still needs a successful XCUITest/WDA smoke/run; inventory alone is not session proof.

## Project 7 — 24 blocked remediation follow-up — 2026-12-15

- **Provision** approved controlled backend failure fixture `FIXTURE_CONTROLLED_BACKEND_FAILURE` per QA-1764/1765 for **12** Android cases (`0066`–`0074`, `0370`–`0375`).
- **ON_02G**: approve Figma/developer locators for in-app Privacy Policy webview (`0356`) and clarify persistence evidence screen for back-navigation (`0357`).
- Former open product QAs **1768–1817 resolved** — see latest section above and `docs/PROJECT7_QA_1768_1831_AUDIT.md`.
- iOS: still **0** approved locator rows — no iOS scripts until mappings supplied. Android readiness live: **76 Design Ready / 46 Pending Dev ID / 0 Blocked / 4 N/A** (fixture/ON_02G residuals remain in semantic_json).

## Project 7 QA-1768–1831 follow-up — 2026-12-15 (historical)

- Obtain approved iOS locator mappings before generating iOS scripts. Do not reactivate 69 superseded cases.


# Pending implementation

## Latest source audit — 2026-12-15

- Restore reachable local services and verify the Test Cases and Scripts pages/buttons in the browser; last check returned `ERR_CONNECTION_REFUSED` on Vite `127.0.0.1:5173`.
- Resolve Android readiness blockers by case: missing executable recipes (9), controlled failure fixtures (6), required locators (6), unsupported/missing focus/keyboard assertions (3), unsupported password-mask assertions (2), plus the remaining path prerequisite. Exact 26 IDs are listed in the latest source-audit section of `docs/HANDOVER.md`.
- Obtain approved iOS Automation IDs for the 123 applicable cases. Current Project 7 has zero approved iOS locator rows, so no iOS scripts are eligible.
- Current counts supersede older snapshots below: 202 records = 133 active (123 approved, 10 draft) + 69 superseded. Six Figma-evidence-backed drafts AUTO-UI-0397, AUTO-UI-0400–0404 were added. Android 66 approved eligible / 126 active script rows / 56 Design Ready / 46 Pending Developer ID / 20 Blocked / 4 N/A; overall active eligibility is 52 Pending Locators and 11 Pending Automation Recipe. iOS 0 eligible / 0 scripts / 129 Pending Locators / 4 N/A. Preserve historical state.

## Current continuation — Universal generation/platform automation — 2026-12-15

- Project 7 remains 195 rows: 126 active (122 approved, 4 draft) and 69 superseded historical. No case or DB writes were made in this continuation; integrity and FK checks pass. Do not reactivate historical rows.
- Current active categories: UI 31, navigation/transition 32, positive 3, field validation 24, negative 6, integration 1, data persistence 1, business logic 10, state-based 8, functional 1, error handling 4, permission 1, recovery 4.
- Android: 53 eligible scripts, 43 pending locators, 26 manual only, 4 N/A; 100 historical/current registry rows retained. iOS: 96 pending locators, 26 manual only, 4 N/A; 0 eligible scripts/locators.
- Android offline collection and static validation succeeded; UI build and targeted backend tests pass. No physical device run.
- **Next:** restore reachable local processes on ports 5173 and 8000, then verify the actual portal operations (Generate Selected, Review, Improve, Fix Coverage). Obtain approved iOS mappings before creating iOS scripts.

The preceding task-1238 status below is retained as historical evidence; its host-health statements do not describe the current continuation.

## Current Project 7 task-1238 handoff — 2026-12-15

- QA-1757..QA-1766 are approved and reflected in the updated cases; QA-1756 remains dismissed with history. Project 7 has 195 TestCase records: 126 active and 69 superseded historical. Do not reactivate the 69 historical rows.
- Vite `/api` proxy and backend health are 200 after restarting the existing `.venv` Uvicorn service. Root cause was a stopped/unreachable backend target (`ETIMEDOUT`), with no backend traceback for page load.
- Regression fix: superseded cases are excluded from `automation_eligible=true`, including `lifecycle=all` queries. Targeted pytest and diff checks pass.
- Android manifest has 122 active platform-applicable cases and 100 registered scripts with existing files. 26 active cases remain Manual Only; controlled-fixture cases remain blocked. iOS project scripts/locators remain unavailable.
- Authenticated Preview and Generate All had live 200 responses before this resume; current host health/page checks return 200. Computer Use stopped on Escape, so live UI clicks for Generate Selected, Review, Improve and Fix Coverage are still pending. API mutations without the portal auth session return 401.
- AI semantic calls remain gated by available provider credits/workspace permissions. No broader suite run or iOS generation was performed.

Verbatim requirement (do not treat this file as authorization to run device tests or live Figma calls):

---
Act as Master Agent and complete the existing Mobile Automation Portal as a standalone, production-ready platform.

Core workflow: Figma URL → Fetch screens, elements, locators and navigation → Generate test cases → Verify/map locators → Generate Appium Python scripts → Execute generated scripts on physical devices → Generate downloadable reports. Every operation must work independently and sequentially through portal UI buttons, without Cursor, terminal commands or manual data transfer during normal usage.

Fix identified defects:
1. figma_api_parse.py: Recursively extract screens/sub-screens, all testable elements, TestIDs, accessibility IDs, text, bounds and prototype interactions. Report duplicate/missing IDs. Do not restrict extraction to Screen/State frames or tid: layers only.
2. nav_flows.py: Resolve actual source/trigger/destination navigation, preserve alternative paths and sequence, prioritize Figma navigation, flag unresolved connections. Current DB has 50 navigation records but zero resolved edges.
3. test_generator.py: Generate complete UI, functional, navigation, positive, negative and applicable boundary cases from element/path-level coverage. Preserve existing cases, IDs and approvals. Add Generate All, Generate Selected, Preview, Fix Gaps and Approve buttons.
4. Locator management: Separate Figma-extracted, mapped and device-verified locators. Add bulk verification, missing locator discovery, conflict resolution and evidence.
5. script_generator.py: Convert every supported test step and expected result into executable Appium Python actions/assertions. Remove onboarding-specific assumptions and visibility-only functional placeholders. Unsupported steps must be explicitly blocked, not marked automated.
6. Preserve the protected execution engine. Add a compatible adapter to execute actual validated generated Python scripts, with device selection, APK upload, installation checks, preflight, live progress, cancellation, retry and failure evidence. Avoid hardcoded project/test case IDs.
7. pipeline_jobs.py: Replace preview-only pipeline with persistent, resumable orchestration covering live fetch, navigation, case generation, locator readiness, script generation, validation, execution and reports. Pause at approval/device/blocker gates.
8. Add a centralized Automation Workflow page with prominent stage-specific buttons and Run Complete End-to-End Pipeline. Automatically transfer selected project, screens, cases, scripts, device and run IDs between stages.
9. Generate real execution reports with Excel/HTML downloads, device/OS/build details, step outcomes, screenshots and logs. Dashboard must reflect actual DB state.
10. Secure Figma credentials, enforce project isolation, eliminate silent errors, implement loading/progress states and prevent duplicate jobs.

Constraints: Appium Python only. Preserve existing data, working functionality, protected engine and report compatibility. No Playwright, unnecessary AI calls, fabricated locators, false passes or unnecessary rewrites. Use deterministic processing and existing services wherever possible.

Validation: Test every UI button and corresponding backend API, fresh-project workflow, navigation resolution, full coverage, script semantics, persistence, resume, project isolation and report generation. Verify physical device connectivity non-invasively. Do not launch the app or execute live device tests until authorized.

Fix defects rather than merely documenting them. Run applicable builds/tests, update the requirement matrix and checkpoint, and report actual verified functionality, blockers and remaining live-validation requirements. Completion means the entire workflow is operable from the portal alone.
---

## Status of each defect

Updated **2026-12-06** after Master Agent safe takeover & Phase 1–3 completion. **Implementation / Dev-Verified** status is reported separately from **Live-Validation** status.

| # | Defect | Implementation / Dev-Verified Status | Live-Validation Status |
|---|--------|--------------------------------------|------------------------|
| 1 | Parser (`figma_api_parse.py`) | **IMPLEMENTED & DEV-VERIFIED** (`test_batch1_db_figma_nav.py`, `test_figma_api_parse.py`, `test_figma_rate_limit.py`; cached Moments dry-run: 14 screens, 117 elements, 31 unique IDs, 6 missing). | Live Figma REST blocked by 429 until `2026-12-10T08:07:57Z` (JSON import operational). |
| 2 | Navigation (`nav_flows.py`) | **IMPLEMENTED & DEV-VERIFIED** (dead wrapper removed; priority resolution + alternative paths + `/api/nav-flows/{rebuild,clarify,paths}` + `FigmaFlowPage.tsx` clarification UI; cached dry-run: 12 resolved / 44 unresolved). | User clarification on remaining unresolved edges & live Figma re-fetch pending. |
| 3 | Test generator & coverage | **IMPLEMENTED & DEV-VERIFIED** (strict element-level & nav-path coverage, UI/functional/nav/positive/negative/boundary generation, approval persistence & Excel `TC Status`, `/api/test-cases/approve`, `TestCasesPage.tsx` buttons). | Project-specific review & approval pending. |
| 4 | Locator management | **IMPLEMENTED & DEV-VERIFIED** (`locator_management.py`: strict tiers, `/api/locators/{missing,conflicts,conflicts/resolve,evidence,verify-bulk}`, `locator_evidence` table, `LocatorsPage.tsx` controls). | Live device bulk verification requires explicit device authorization. |
| 5 | `script_generator.py` step semantics | **IMPLEMENTED & DEV-VERIFIED** (`script_helpers_v2.py`, semantic action/assertion compiler, removed hardcoded SENSE/onboarding assumptions, explicit `Blocked` in `semantic_json` + `script_readiness.py`). | Runtime verification requires authorized device run. |
| 6 | Execution adapter (protected engine preserved) | **IMPLEMENTED & DEV-VERIFIED** (`script_execution_adapter.py`, `/api/execution/{scripts/start,run_id/retry,run_id/progress,apps,apps/upload}`, `ExecutionPage.tsx`; protected engine 0 diff; mocked pytest runner verified). | Live physical device run on `ZA222RFQ75` requires explicit user authorization. |
| 7 | `pipeline_jobs.py` persistent orchestration | **IMPLEMENTED & DEV-VERIFIED** (`workflow_jobs` table, 8-stage resumable orchestration, approval/locator/blocker/device gates, independent stage execution, duplicate active job guard 409, `/api/workflow/*`). | Live end-to-end execution with physical device pending authorization. |
| 8 | Automation Workflow page | **IMPLEMENTED & DEV-VERIFIED** (`AutomationWorkflowPage.tsx` at `/workflow`, `workflowContext.ts` automatic stage context transfer, **Run Complete End-to-End Pipeline** + 8 stage cards + gate controls; `tsc` & `vite build` OK). | Live browser E2E against running servers pending. |
| 9 | Real execution reports + dashboard from DB | **IMPLEMENTED & DEV-VERIFIED** (`reports.py` device/OS/build/step outcomes/evidence/logs in HTML & Excel; `dashboard.py` & `DashboardPage.tsx` real SQLite `workflow_counts`). | Live physical device execution reports pending authorized run. |
| 10 | Credentials, isolation, errors, progress, duplicate jobs | **IMPLEMENTED & DEV-VERIFIED** (masked Figma credentials, RBAC route allowlist in `permissions.py`, strict `project_id` isolation across APIs & jobs, duplicate-job 409 prevention, explicit UI error/loading states). | Multi-user production rollout gates 5–6 require admin approval. |

## Live-validation prerequisites

- Figma live fetch only after **2026-12-10T08:07Z** (Starter tier 429; status doc records `2026-12-10T08:07:57Z`), or use the Import Figma JSON fallback. Cached file has 0 real prototype reactions.
- Device execution needs explicit user authorization. Do not launch the app or run live device tests until authorized. `ZA222RFQ75` was previously seen connected and was not rechecked for this document.
- Cursor AI (2026-12-06, Schema v13): implemented and dev-verified with mocks only. Live validation needs a Cursor API key with credits in Settings → AI Configuration → Test Connection, then one AI action (e.g. Review Test Cases). Gemini fallback needs its own key (credits currently expired). PDF DFDs need the Gemini fallback (Cursor SDK has no document input).
- AI modules still planned (toggles exist, no backend): unresolved navigation-path analysis, KB improvement suggestions, Figma/requirements analysis, execution-planning suggestions.
- Figma export references (updated 2026-12-07 after the Figma MCP import): reference mapping is now 251 mapped / 19 ambiguous / 5 missing (was 96 / 12 / 167). Android + iOS Errors are fully imported with text (QA-0293, QA-0299 approved, source Figma). Still to fetch (Figma MCP Starter-plan call limit reached; resume with `scripts/import_figma_mcp_frames.py` after saving new raw responses): element data for 15 Bluetooth Firmware + 63 Devices + 21 Hamburger Menu frames that were imported frame-only from file `Hrbjf7Nv9NdIg7jFIe8WDQ` (QA-0294, QA-0297, QA-0298 stay open and list them). Not found in the mapped pages: DE_08A_Update Available, DE_08D_Firmware Update Navbar, HM_02E_Current Password Incorrect. Near matches for QA: QA-0319 (DE_02K "Update Installing" vs Figma "DE_02K_Update Downloading" 5463:73358), QA-0320 (DE_06H "Turn on Precise Location" vs "DE_06H_Connect Printer to WiFi" 5413:22137). ON_02A–G / ON_04D: file `HeaWV0034supsHU5jV92Ma` is not accessible to the Figma MCP; same-name frames exist in Hrbjf7 Main Flows (QA-0321, QA-0322 ask whether to use them). Duplicate-name error frames: QA-0323..0329 (AD_16, AD_17, AD_33A, AD_35, iOS_17, iOS_19, iOS_28). HP600 Errors section 7089:84424 not fetched (portal already has HP600_01A–L from the primary export). QA-0281..0292 (ambiguous ON_04*/ON_05* duplicates) unchanged.
- Repeated screens (2026-12-07): 12 duplicate ON_04A–C / ON_05A–I copies were soft-removed (restore: `POST /api/projects/1/screens/restore`, ids 50–52, 54–62). QA should decide on the 18 other exact-name groups (AD_16, AD_17, AD_33A, CR_02A, CR_02G.3, CR_06G, CR_09G, ON_01A, ON_01B.1, ON_03B, ON_06A–E, iOS_17, iOS_19, iOS_28; see `HANDOVER.md`). The `figref:ambiguous:ON_05A..I` questions and the suggested DFD mappings on the removed copies should be answered against the kept copies.
- Analyst QA drafts (2026-12-07): 69 drafts await QA approval on Clarifications (filter Status = Answered, AI draft = high, Sort = confidence → Select High-Confidence Drafts → Resolve Selected); 39 low-confidence suggestions need a QA decision. QA-0194 (launch, drafted medium = screen 22) gates all 522 cases. After launch approval the simulated next blockers are the "Tap Sign Up Later" Figma–DFD conflict (71 cases) and ~152 generated reachability questions; 168 locator questions still gate automation.
- QA approval batch (2026-12-07): the 69 High/Medium drafts (minus QA-0288, excluded) and the 9 direction answers are now approved (Manual QA Approval, QA lead statement). Launch is resolved (screen 22). The next QA work is QA-0337 (ON_06B → ON_06C action, 72 cases; the approved swipe answers are on duplicate onboarding copies 20/44–48/298, not on 23/24/25/35), QA-0318 (ON_02A branch order), the new Figma–DFD conflicts QA-0330..0334, and 303 generated `nav-path:unreachable:*` questions. Still pending: QA-0288, 39 low drafts, QA-0313, QA-0319..0329, `figref:missing:*`, locator questions. 0 cases are ready on both NAV-PATH and TC-SEQ.
- AI tools removal (2026-12-07): QA follow-ups.
  - Confirm the tool count. The statement says "6" but names 7 tools; all 7 were kept.
  - Confirm two judgement calls. `ai_prompt_field` was marked not in app; restore it if Image to Image takes a prompt. AUTO-ATP-0211 ("Video Frame – AI Edit", disabled AI icon for video) was kept in scope.
  - Edit the expected results of AUTO-ATP-0358 and 0359. They still list removed tools.
  - Revalidate AUTO-UI-0606..0608 and 0610..0612 once the MS_07A/MS_07B frames are updated in Figma.
  - Decide the QA questions left open: QA-0311 (only about the removed Text-to-Image tile; no "out of scope" QA status exists), QA-0306, QA-0310, QA-0313 (includes shorthand IDs of removed tools), QA-0643 and QA-0645.
  - Undo per identifier: remove it from `not_in_app` in `scripts/developer_locator_specs/hp-sprocket-sense.json` and re-import, or restore the backup.
- ATP workbook (2026-12-07): QA needs to review a set of items on Clarifications. None of them are approved yet.
  - The 6 answers taken from the ATP (QA-0330..0334, QA-0337), which are answered and pending approval.
  - The 6 ATP conflicts (QA-0639..0644).
  - The 20 `atp:target-screen:*` questions (QA-0645..0664), which give a target screen to 406 AUTO-ATP drafts.
  - The 590 AUTO-ATP drafts stay draft and blocked until QA approves them. 49 of them also need `auth_signup_btn_continue_without_login` on the iOS ON_02A copy.
  - Re-run `scripts/import_atp_sheet.py --apply` after QA answers; it is idempotent and will not duplicate drafts.
- ~~`tests/test_device_capture.py` FK failure~~ fixed 2026-12-07 (fixture now creates the parent test case and calls `link_approved_capture`).
- Developer locator document (2026-12-07): QA must approve the 9 direction answers (QA-0194 launch first; 176, 187–191, 193 onboarding; 277 conflict) and answer QA-0300..0316. Developer must confirm 19 multi-token shorthand identifiers (QA-0313) and give IDs for 3 device-visible elements (QA-0314..0316). 23 doc screens (More menu, settings, printer setup/settings/firmware, AI tool flows) have no Figma JSON frame — their developer IDs cannot be attached until those frames are imported. Developer IDs are not device-verified: installed build 1.0.4 exposes no app resource-ids; a QA build with `Semantics.identifier` enabled is required. Still-open direction-type questions: QA-0001..0004 (animation prototypes, AI drafts), splash durations QA-0177/0183..0186/0192, QA-0278 (signup failure — needs real form submission), QA-0279 (video frames — open), QA-0280 (printer connection prompt — needs a printer).
- Demo DFD v1 is extracted and compared (13 match / 2 dfd_only / 0 conflicts) but still `draft`: QA must approve it before DFD-based auto-resolution applies.

## LEAVLY Source-Only Onboarding Audit — 2026-12-15

- Staged the supplied archive unchanged at `data/source_imports/leavly/8fbd1c0f6d75635b/`; SHA-256 `8fbd1c0f6d75635bb871fc611a2b439651c2a546db6732a438737a568c7679e2`. CRC/path checks clean. Full per-file SHA/CRC inventory and source traceability are in `artifact_manifest.json`; analysis is in `onboarding_dry_run.md`; rollback steps in `ROLLBACK.md`.
- LEAVLY already exists as active empty Project 8. No DB entities were imported. Pre-import backup `data/backups/portal_pre_leavly_20261215T093733Z.db` is integrity `ok`; backup and current DB rows compare equal, FK violations 0. Project 7 was not modified by this audit; 6,991 existing artifact hashes matched.
- An earlier audit snapshot says 402 elements / 143 nav flows, while backup/current DB say 443 / 147; source/time of this discrepancy is unknown. No restore/reconciliation was attempted.
- Source-derived candidate families and provisional Android/iOS IDs are recorded, but 0 cases/scripts are committed. Current Screen schema requires a Figma node; locator policy does not approve code-sourced IDs. Complete onboarding awaits explicit approval for additive Source Code evidence mode. Existing Figma-first policy remains unchanged. No code, policy, or DB schema was modified. Native tests/builds/device runs were not rerun.
## Cursor handoff — Project 7 QA-1768–QA-1831 — 2026-12-15

- Finish the partial audit in `docs/PROJECT7_QA_1768_1831_AUDIT.md`; leave the nine evidence gaps open until QA supplies product decisions. Do not rerun the one-time helper or regenerate the suite.
- Fix/verify the two confirmed framework defects and investigate the three policy/API-contract test mismatches listed in the audit report. Re-run focused tests, integrity/idempotency, project isolation, performance and current Android/iOS script coverage.
- Verify Project 8's concurrent audit trail before further DB operations. Current P7 counts and backup are in the report; refresh all live counts before completion.

## Android UIAutomator2 recovery — pending live reload approval — 2026-12-16

- Recovery source and targeted tests are complete; 11 focused tests pass. Portal run `run-b72b0e0a4701` passed AUTO-UI-0084 and reached the generated test body.
- The live port-8000 backend still runs old startup code (`session_smoke_probe` present, `android_start_precheck` absent). Approval is required because computer-use policy rejected Task Manager and process termination command execution. After approval, restart only the verified :8000 portal backend, leave :8001/Vite untouched, then run AUTO-UI-0084 once and verify the persisted new preflight details.


## Project 7 AUTO-UI-0104 positive login flow — 2026-12-16

- Root defects fixed at framework level: positive auth generation used the wrong form/navigation target and duplicated form-entry steps; success was weakly asserted using generic top-bar chrome; and Approve All preview and approval used mismatched quality gates. The shared quality gate now requires an approved, Figma-backed semantic destination-state locator and evidence, without weakening TC-GEN-UNIV-001.
- Verified evidence: QA-1458 and approved DFD v3 edge 1256 support ON_03C email login → CR_01A. The common master case retains separately resolved Android and iOS launch paths. `home_username` is the approved logged-in state indicator.
- Project 7 case AUTO-UI-0104 remains a single common, Positive case; it ends Navigation at ON_03C and performs valid registered credential entry, pre-submit enabled assertion, submit, conditional OS permission handling, CR_01A synchronization and `home_username` assertion during execution. Case approved after review; no form-entry path is duplicated in Navigation.
- GeneratedScript 67 (Android) and 252 (iOS) were regenerated and are current, syntax-valid, NAV/sequence complete and `Ready for Execution`. Android flow IDs: 8870, 9048, 9050, 9052, 8931, 8882, 9068. iOS: 8870, 9048, 9050, 9052, 8930, 8881, 8899. Offline pytest collection: 1 test per platform. No physical device or Appium session was run; runtime status is not claimed.
- Validation: `test_universal_tc_gen_rules.py` + `test_batch4_scripts_adapter_reports.py`: 11 passed; changed Python modules and generated scripts compile; Android/iOS collection each 1 passed; DB `integrity_check=ok`, FK violations 0. Combined collection across both platform roots is not supported because each root registers the same `--platform` pytest option; separate collection succeeds.
- Backup before the DB case/script update: `data/backups/portal_pre_auto_ui_0104_commit_20261215T215725Z.db` (integrity ok). Existing unrelated cases, approvals and execution history were preserved.
- Source changes: `backend/app/services/{case_quality.py,test_case_review_eligibility.py,test_generator.py,script_generator.py,navigation_completeness.py,test_case_locator_mapper.py,test_case_repair.py,requirement_scenario_resolver.py}`; regression tests `backend/tests/{test_universal_tc_gen_rules.py,test_batch4_scripts_adapter_reports.py}`. Data updates are limited to AUTO-UI-0104 and its two platform script records/artifacts.

## Live Test Cases and Scripts page recovery — 2026-12-17
- Reproduced authenticated Android/iOS `GET /api/test-cases` failures as HTTP 500. Exact traceback: `ImportError: cannot import name '_is_pre_submit_control_state_case' from app.services.test_case_rule_reconcile` while `evaluate_case_quality` was invoked by approval summary. `case_quality.py` had been loaded with a newer import while the long-running Uvicorn process retained an older cached `test_case_rule_reconcile` module; the backend had not been restarted after source edits.
- Scripts page errors were downstream: its loader also requests `/api/test-cases`; `/api/scripts` itself was 200. No UI, script, case, locator or DB code was changed. No active execution runs were present before restart.
- Restarted only the verified Project portal backend on `127.0.0.1:8000`; Vite on `:5173` stayed running. Authenticated live checks: Android cases 200 (140 total), iOS cases 200 (140 total), Android scripts 200 (133), iOS scripts 200 (125), scripts summary 200 (258 files). `/test-cases` and `/scripts` SPA routes both return 200.
- Validation: `test_universal_tc_gen_rules.py` — 7 passed; SQLite integrity `ok`, FK violations 0. Existing browser tabs need refresh to clear their prior API error. Browser DOM inspection was unavailable in this session.
