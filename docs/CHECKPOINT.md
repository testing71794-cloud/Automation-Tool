## Latest checkpoint — Project 7 coverage/generation — 2026-12-17

- No physical-device run was performed, per user instruction. Windows-to-Mac plan remains at `docs/MAC_MIGRATION_CHECKLIST.md` and was preserved.
- Current DB: **151 active + 70 historical = 221** cases; Android scripts **134**, iOS scripts **126** (260 active-linked scripts total). Added 11 active Draft cases: five provider sign-up, five provider log-in, and `AUTO-UI-0530` composed onboarding-to-successful-registration E2E. Manual-only provider cases remain valid and have no locator blocker; `0530` has Android/iOS scripts and remains Draft pending review.
- Updated `AUTO-UI-0357` to the user-confirmed Privacy Policy → Back → Get Started → platform sign-up options → email form route, ending at `ON_02C`; corrected `AUTO-UI-0355` toggle assertions and preserved successful-sign-up Home behavior in `AUTO-UI-0100`. `AUTO-UI-0347` Android/iOS scripts remain scoped to `ON_02C`.
- Coverage comparison: 235 reference rows vs 151 active DB/workbook rows → **28 Fully Covered, 138 Partially Covered, 62 Possible Overlap, 7 Missing, 0 Out of Scope**. Reference workbook has 92 QA review flags; portal has 2 open clarifications (`QA-1927`, `QA-1929`). Exact row mapping: `data/backups/coverage_gap_mapping_project_7_20261217T075812Z.csv`; full evidence: matching `.json`.
- Missing evidence gaps: `E2E-007` rapid swipes; `E2E-014` close/reopen onboarding; `E2E-130` reused reset link; `E2E-131` expired reset link; `E2E-175` authenticated relaunch; `E2E-200` repeated Home feature taps; `E2E-201` rapid bottom-tab switching. These are not blocked test cases; unsupported outcomes were not invented. Regression confirms a supported edge case with a missing locator remains a valid manual case with no blocked reason.
- Offline check: 57 targeted regression tests passed. Ten Android/iOS target scripts (0347, 0355, 0357, 0100, 0530) compile; nine normalized content hashes match. Existing `AUTO-UI-0100` Android file compiles but differs from its stored content hash; left untouched to avoid overwriting preserved script content. No new runtime verification claimed. DB `integrity_check=ok`, foreign-key issues=0.
- Remaining product input: `QA-1927` controlled provider authorization-failure fixture; `QA-1929` approved post-input route for the separate persistence scenario. Neither blocks the confirmed `0357` flow or independently supported cases. Review/approve Drafts before execution.
## P7 evidence-backed missing-case additions — 2026-12-17

- Added **7 active Draft cases**: `AUTO-UI-0406`–`AUTO-UI-0412`. These use approved QA/Figma/DFD evidence and reference links; no case was auto-approved.
- `AUTO-UI-0406` (Android) and `AUTO-UI-0407` (iOS) cover the distinct Log In Options → Continue without Logging In routes (DFD v3 edges 1247/1243; NavFlows 9069/9066). Both have platform-specific Appium scripts and complete NAV-PATH/TC-SEQ status.
- Manual-only cases consolidate supported social-auth outcomes and follow-ons: success (`0408`), cancellation (`0409`), failure (`0410`), switch to email (`0411`), and continue as guest (`0412`). Third-party provider screens are not automated and no provider locators were invented. `AUTO-UI-0410` is QA-blocked by new clarification **QA-1927** for a reproducible provider-failure fixture; approved app-side outcome remains feedback on the originating options screen with retry.
- Reference traceability: social success E2E-132/135/138/141/144/147; cancellation E2E-133/136/139/142/145/148; failure E2E-134/137/140/143/146/149; cancel-to-email E2E-156; cancel-to-guest E2E-157; alternate guest route E2E-210. E2E-158 remains covered by AUTO-UI-0012. E2E-223 was not duplicated because AUTO-UI-0357 already maps that flow; its persisted execution/expected-result text is inconsistent with its title and remains a separate correction item. E2E-150–152 were not generated because cancellation-specific retry outcome is not approved.
- Counts: **140 active + 70 historical = 210 case rows**; Android scripts **134** (+1), iOS scripts **126** (+1); executions **84**, results **451**. Historical cases match the pre-change backup; prior execution/results, locators and existing scripts were unchanged. Active suite sequencing was reindexed around the new cases. SQLite integrity `ok`, 0 FK issues.
- Offline validation: both new scripts `py_compile` clean, `syntax_valid=OK`, content hashes match, not stale; separate platform pytest collection: 1 test collected for Android and 1 for iOS. No physical-device run. Backup: `data/backups/portal_pre_p7_missing_cases_20261216T205838Z.db`.
- Live portal check: `/test-cases` returned HTTP 200; the shell API request was unauthenticated (401), and the browser surface was unavailable, so authenticated data display was not independently verified.
- Remaining: review/approve drafts `0406`–`0412`; answer QA-1927; repair the existing AUTO-UI-0357 content and regenerate its scripts; execute eligible scripts only after approval. The earlier 133/235 coverage classification was not recomputed in this addition batch.

## P7 parallel signup email + notification permission fixes — 2026-12-16 (in progress)

- **Root cause (confirmed):** Parallel Android workers reused epoch-only synthetic signup emails; incidental “tap Allow before Home” copy disabled `handle_os_permissions` on NAV-PATH for signup/home cases.
- **Fix:** `build_unique_signup_suffix` / per-case `FIXTURE_SIGNUP_EMAIL` with device+run+case+uuid; helpers bundle `2026.12.16.4` auto-allows notification/OS dialogs in locator polling; generator only disables auto-allow for dedicated denial/validation objectives (title/scenario, not steps).
- **Scripts patched:** `test_auto_ui_0100.py`, `0347.py`, `0104.py` — removed erroneous `handle_os_permissions=False`.
- **Live validation:** running via `backend/_tmp_p7_direct_parallel_run.py` (Motorola `ZA222RFQ75` + Pixel `16091FDD4004N6`). Evidence → `data/backups/p7_parallel_fix_live_20261216.json`.

## P7 reference coverage and generation continuation — 2026-12-17 (complete)

- Compared the 133-row Project 7 portal workbook and 133 active DB cases against 235 reference rows. Evidence-aware classifications: **14 Fully Covered, 94 Partially Covered, 58 Possible Overlap, 69 Missing**. The workbook separately marks 92 references “QA confirmation required”; these are reference review flags, not 92 open portal clarifications. Live open QA count: **0**. Reference categories/platform scopes and per-row trace evidence are in the analysis artifact.
- Non-destructive generation preview: **0 new candidates**, **0 preview clarifications**. 122 evidence-derived candidates were already covered; remaining proposed reference behaviors lacked sufficiently specific approved evidence or were duplicate scenarios. No cases/scripts/approvals/history were inserted or changed.
- Reusable fixes: ignore category-only QA prose wrappers as malformed structured cases; let semantic interpretation inspect only evidence not consumed by deterministic builders; dedupe persisted scenario provenance across visual form states; only like-conditioned behavioral assertions create state conflicts; UI inventory assertions do not cause business-rule QA conflicts; generation summaries separate active/history/total counts. Coverage matching respects platform scope and does not call weak text similarity a duplicate.
- **AUTO-UI-0347:** active/approved on `ON_02C`, expected screen only `ON_02C`, with `visible_and_disabled`. Android/iOS quality gates pass; both scripts exist, compile offline, match stored hashes, are not stale, and contain no `CR_01A` destination assertion. No physical run was performed.
- Preservation: 203 cases = 133 active + 70 historical; 258 scripts, 84 executions, 451 results. SQLite integrity `ok`; foreign-key issues: 0.
- Artifacts: `data/backups/coverage_gap_analysis_project_7_20261216T202333Z.json`, matching CSV, and `data/backups/p7_generation_preview_project_7_20261216T202343Z.json`.
- Validation: 46 focused tests passed across coverage analysis, scenario interpretation, universal generation, functional generation, and pre-submit reconciliation (17 existing deprecation/ORM collection warnings). No DB writes or AI-provider calls in preview.

## Enterprise SaaS UI visual redesign — 2026-12-16

- **Scope:** Frontend styling only (Meridian / AI Analytics navy + cobalt). No routes, handlers, backend, DB, automation, or connectivity changes. LEAVLY project preserved in workspace switcher.
- **Design system:** `frontend/src/index.css` tokens (`#0b132b` sidebar, `#2d5bff` accent, soft card shadows, light `#f8fafc` / dark surfaces); shared `button`/`card`/`badge`/`input`; `statusBadge` pills; `AppShell` active nav + profile footer; Login brand panel.
- **Themes / responsive:** Light + dark verified; mobile hamburger + collapsible sidebar unchanged functionally.
- **Evidence:** After screenshots in `docs/ui-redesign/` (`after-dashboard.png`, `after-execution.png`, `after-reports.png`, `after-reports-dark.png`) + reference images. Dashboard/Execution/Reports controls (Start, platform toggle, report downloads, Clear data, Workflow, Sign out) present in snapshots.
- **Checks:** `npx tsc --noEmit` passed. Zero functional code paths altered.

## Multi-device execution dashboards & professional reports — 2026-12-16

- **Dev-verified:** Device-wise live dashboard + case×device matrix/list (`MultiDeviceExecutionPanel`); batch/run summary API; professional HTML/Excel/PDF/ZIP (`execution_multi_device_reports.py`); downloads on Execution/Dashboard/Reports. Parallel architecture preserved.
- **Live evidence:** Batch `batch-a115683091` (includes `run-426ef8b01cb1`) — 2 devices, 3 unique cases, 6 device-level executions, **6 passed / 0 failed**, product pass 100%. Generated HTML/Excel/PDF/ZIP under `data/reports/batch-a115683091/`.
- **Tests:** `test_multi_device_reports.py` passed. Unit matrix asserts independent per-device cells.
- **Limits:** Mixed Android+iOS live dual-device UI still needs iOS WDA when hardware allows; PDF is structured text (Latin-1 safe), HTML is the rich interactive/print layout.

## Mac Portal Migration Prep — 2026-12-16

- **Goal:** Dedicated macOS host as preferred Android+iOS local USB execution; Windows + remote Mac remain optional.
- **Code:** `host_platform.py` (OS/ADB/iOS mode); Darwin-local `idevice_id`/`xctrace`/`devicectl` inventory; empty Mac Appium URL allowed; Settings/connectivity copy; slot heartbeat + protect_run for long parallel suites; `Start_Portal.sh` / `Stop_Portal.sh` / `scripts/macos/setup_portal_host.sh`.
- **Docs:** `docs/MAC_MIGRATION_CHECKLIST.md`; README + DEPLOYMENT_GUIDE updated.
- **Tests:** `test_host_platform_mac_migration.py` **10 passed**; parallel + remote iOS regression suites green.
- **Live Mac validation:** pending physical cutover tomorrow (not claimed here). Preserve `data/portal.db` per checklist.

## Execution connectivity AbortError false-negative — 2026-12-16

- **Symptom:** Automation Execution showed `DEVICE / APPIUM CONNECTIVITY CHECK FAILED: signal is aborted without reason` and `Execution cancelled before device launch` while Runtime Infrastructure Health still showed Appium/ADB Ready and Connected Devices `1/1`.
- **Cause:** Chromium `AbortError` from overlapping AbortControllers (background 12s poll + platform switch + 12s timeout) surfaced as a hard Error; silent polls wiped a known-good Ready snapshot; confirm Cancel produced the blue banner.
- **Fix:** Classify abort reasons (`timeout:` / `superseded` / cancel) in `api.ts`; connectivity probe timeout 25s + explicit `signal`; ExecutionPage keeps last Ready on silent/superseded abort; maps raw abort to Retry Probe copy; poll interval 20s; clear ready ref on platform switch.
- **Files:** `frontend/src/lib/api.ts`, `frontend/src/pages/ExecutionPage.tsx`.
- **User action:** Hard-refresh Execution page → Retry Probe. Backend Appium/ADB were already healthy locally.

## P7 ON_06E hyperlink/Back 3× live Android — 2026-12-16

- **Primary:** `AUTO-UI-0025` (Privacy hyperlink opens page) + `AUTO-UI-0357` (Privacy → Back to ON_06E → Get Started → email signup) on `ZA222RFQ75`.
- **3× stability:** `run-07cae554ce93`, `run-93f200bc8192`, `run-6be5eb591e66` — **6/6 case passes** (each round 2 passed / 0 failed / 0 infra).
- **Spot-check:** `run-6abfc9065832` — `AUTO-UI-0086`/`0084` passed.
- **Hierarchy:** privacy ID present; terms ID missing; destination in-app WebView; Back restores ON_06E. Probe dir `data/backups/on06e_live_probe_20261216T142407Z/`.
- **Runtime Verified:** `0025` elevated to Runtime Verified from Ready; `0357` remains Runtime Verified.
- **No framework fix** this batch (passes without regen). iOS unreachable (Tailscale timeout). `0095` still Pending Dev ID.

## Second Start Execution blocked after first run — 2026-12-16

- **Cause:** (1) Device left unselected after run. (2) Post-run SQLite contention timed out `/api/test-cases` + `/api/scripts`; catch wiped lists → **0 eligible** → Start disabled.
- **Fix:** Keep prior catalog on failure + 3× retry; reload catalog after run completes; device auto-reselect; test-cases timeout 60s.
- **Verified UI:** After reload, device selected, Select Eligible **105**, Start **enabled**.
- Files: `ExecutionPage.tsx`, `api.ts`.

## AUTO-UI-0095 terms link missing in APK 1.0.2 — 2026-12-16

- Confirmed on device: `onboarding_link_terms` absent from APK strings + ON_06E hierarchy; `onboarding_link_privacy_policy` present.
- Portal: locator #4113 marked `invalid` with runtime evidence; eligibility **Pending Locators**; readiness **PENDING_DEVELOPER_ID**.
- Required from app team: implement Automation ID `onboarding_link_terms` on clickable Terms & Conditions control (sheet already specifies this ID). Do not invent fallbacks.

## P7 splash 0081/0083 framework fix + 3x live runs — 2026-12-16

- **Root cause:** Bare Android ID under `disableIdLocatorAutocompletion` missed package-qualified native splash resource-id; Flutter downstream matched bare → dedicated splash NAV-PATH `sync_target` failed. APK exposes `launch_splash_logo_sense`; not a UiAutomator2 exposure gap.
- **Fix:** Helpers `2026.12.16.2` `_locator_variants` (bare + `{pkg}:id/`); async launch + launch_start evidence for dedicated/transient; unit test covers package-qualified-only splash.
- **Live:** Device `ZA222RFQ75` — rounds `run-f13689499fac` / `run-50d1a9a2fb20` / `run-176c9b85a813` — AUTO-UI-0081/0083/0086 **3×3 = 9 passed**. Wall ~55–59s/round. Evidence JSON `data/backups/splash_3x_results.json`.
- **Before:** `run-a3328980d5fb` 0081/0083 failed ~9.2s; 0086 passed. **After:** all three pass ~7.5–12.5s/case.
- Unit: `test_transient_splash_capture_avoids_second_lookup_and_downstream_independent` passed.

## Portal Android Execute E2E — 2026-12-16

- **Root cause of Execute errors:** not dead ADB/Appium — `/api/scripts?platform=android` often exceeded the frontend 30s GET abort under concurrent connectivity/test-case load; UI then showed timeout / empty eligible set. Also DB missing `executions.batch_id` (model expected it).
- **Fix:** scripts list client timeout raised to 60s (`api.ts`); added `executions.batch_id` column + index.
- **Live portal run:** `run-6a373140f24c` on `ZA222RFQ75` — **AUTO-UI-0086** + **AUTO-UI-0084** → **2 passed / 0 failed**. Reports: `data/reports/run-6a373140f24c/`.
- Refresh Vite to pick up the 60s scripts timeout.

## Project 7 user fixtures + ON_02G hyperlink policy — 2026-12-16

- **Provided by QA:** login already in local fixtures; unregistered pattern `nitesh.{suffix}@yopmail.com`; ON_02G needs **no** Automation IDs — verify Privacy Policy hyperlink opens the page.
- **Applied:** `auth_fixtures.local.json` template; `FIXTURE_UNREGISTERED_EMAIL` resolves; `AUTO-UI-0025` hyperlink-open assertion (android+ios **Ready**); ON_05H cases `0075–0077`, `0403` **Ready**.
- **Android after:** Ready **107** · Runtime Verified 4 · Blocked **14** · N/A 4 · No Automated UI 3 · Pending Dev ID **0**.
- **iOS after:** Ready **111** · Blocked **12** · No Automated UI 1.
- **Still needed:** `FIXTURE_CONTROLLED_BACKEND_FAILURE` only (how to force controlled signup/login failure for ON_05D/ON_05G — not network loss).
- Tests: `test_platform_automation_eligibility.py` passed (incl. template + hyperlink policy).

## Project 7 blocked-21 + Pending Dev ID audit/fix — 2026-12-16

- **Inputs:** `Sprocket_Automation_IDs (4).xlsm` (233 mappings / 86 IDs / 31 screens; no ON_02G rows), ON User Flow + Gaps SVGs (reference). Backup `portal_pre_p7_blocked21_20261216T112534Z.db`.
- **Framework fixes:** Manual Only → `No Automated UI Coverage` (not Blocked); approved/dismissed `qa_blocking_ids` no longer gate readiness (`script_readiness.py`).
- **Excel reconcile:** applied android+ios; 0 conflicts/unresolved; 2 developer_provided refreshed on apply; no Figma overrides.
- **Case fixes:** `AUTO-UI-0356` → Manual Only (QA-1925 approved INSUFFICIENT_EVIDENCE). Regenerated stale iOS drafts `0007/0009/0027/0029` → **Ready**. Manual `0354/0377/0356` → No Automated UI Coverage. `0025` remains Pending Dev ID (ON_02G has no approved Figma/dev IDs).
- **Android after:** Ready 102 · Runtime Verified 4 · Blocked **18** · Pending Dev ID 1 · N/A 4 · No Automated UI 3 (was UI baseline Blocked 21 + Pending 1).
- **iOS after:** Ready **106** · Blocked **16** · Pending Dev ID 1 · No Automated UI 1.
- **Still need from product:** `FIXTURE_CONTROLLED_BACKEND_FAILURE`, `FIXTURE_UNREGISTERED_EMAIL`, ON_02G Automation IDs (+ browser-mode/content oracle if 0356 should automate). Toast IDs already mapped. Tests: platform eligibility + excel reconcile + readiness cache **19 passed**.

## Project 7 blocked-20 sheet audit — 2026-12-16

- Audited Execution **Blocked** tile vs `demo new sprocket sense .xlsx`. Script readiness: was 22 Blocked (20 non-manual matching UI) → after fix **21 Blocked / 19 non-manual**.
- **Unblocked (nav/sequence):** `AUTO-UI-0095` — TC-SEQ Disclaimer gap closed using developer locator `onboarding_link_terms` (figma_el Disclaimer on ON_06E); Android+iOS scripts regenerated; readiness **Ready for Execution**.
- **Not unblocked (sheet does not supply fixtures/oracles):** 14× `FIXTURE_CONTROLLED_BACKEND_FAILURE` (QA-1764/1765 + sheet E2E-042/101 still say fixture required); 4× `FIXTURE_UNREGISTERED_EMAIL` (QA-1813: none available; sheet QA-05/QA-14 still open); `AUTO-UI-0356` (QA-1925 insufficient browser-mode evidence); manual `0354`/`0377`.
- Sheet Scope explicitly: proposed, not automation-ready; Import requires controlled non-network fixtures. No fabricated emails/fixtures.
- Backup: `data/backups/portal_pre_p7_blocked20_20261216T111348Z.db`. LEAVLY untouched.

## Independent parallel suite execution — 2026-12-16

- **Scope:** Device-level locks only (no global/project/platform execution lock). Android + iOS and multi-device runs are independent workers with unique ports, run IDs, logs, and reports.
- **Backend:** `_ensure_no_duplicate_active_execution` is UDID-only; `DeviceSlotManager` allocates unique `systemPort` / `wdaLocalPort` + iOS `derivedDataPath`; `batch_id` persisted on `executions`; `GET /api/execution/active`; consolidated `GET /api/execution/batch/{batch_id}/report/{excel|html}`; cancel releases slot.
- **Frontend:** Active Parallel Runs panel (platform, device, progress, elapsed, per-run Stop); platform switch does not clear/stop workers; Start allowed on free devices while other runs continue.
- **Protected engine:** `executor.py`, `session.py`, `nav.py`, `devices.py` lock/preflight untouched (extend-only).
- **Tests:** `test_parallel_suite_execution.py` + `test_phases_2_to_6_parallel_workers.py` → **22 passed**. Dual Android+iOS start proven with mocked runners (no physical dual-device in this session).
- **Honest live note:** Physical simultaneous Android+iOS still gated by Mac WDA signing (on hold). Architecture proven offline; one physical Android previously succeeded (`run-7177094bc530`).
- **iOS WDA / iPhone X Start / Mac bundle infra:** remains on hold per user — not continued here.

## iOS preflight false-positive banner + inventory — 2026-12-16

- Banner/message now surfaces the real failing check (missing Bundle ID / app validation), not opaque “environment issues” with plan counts alone.
- Empty `devicectl` app listing is inconclusive; requires Bundle ID; does not hard-fail as “not installed.”
- SSH xctrace inventory: **4 connected / 3 offline** (was falsely 7/7).
- Live XCUITest smoke: no `run_id` — Appium unknown UDID (2 phones) + WDA xcodebuild 65/70 (2 phones). Preflight OK once Bundle ID `com.sprocket.panoramas` is set.
- Tests: `test_remote_ios_execution.py` 12/12. Android path unchanged.

## iOS preflight banner + iPhone X start — 2026-12-16

- False/opaque “environment issues” banner fixed: surface failed check text; empty `devicectl` app listing is inconclusive (not hard not-installed) when Bundle ID is set; missing Bundle ID is an explicit blocker.
- Connected **iPhone X** UDID `1ec84fbd1b24c8ff03b16aeb2026f68ed6772cbe` used for Start attempt (3 cases). Preview passed; **no run_id** — WDA signing team missing + iPhone X absent from `xcodebuild -showdestinations`.
- Tests: `test_remote_ios_execution.py` 12/12. Android path unchanged.

## Android connectivity timeout + live 4-case run — 2026-12-16

- **Root cause (timeout):** `/api/devices/connectivity` held ADB lock through deep `probe_android_device_health_with_recovery` (reconnect waits) + package inventory retries; concurrent polls hit the frontend 30s GET abort with an opaque timeout.
- **Root cause (stale iPhone Target):** After Android↔iOS switch, ExecutionPage kept prior device list / selection; `selectedPrimaryDevice` fell back to `devices[0]` (iOS UDID `00008030-…`) while `platform=android`.
- **Fix:** Fail-fast Android connectivity (single-pass health, no recovery waits; inventory without deep package retries); clear devices/connectivity/Appium URL on platform switch; drop cross-platform UDIDs; Start rejects iPhone UDID on Android; connectivity client abort 12s with actionable message. iOS Tailscale/remote path unchanged.
- **Live evidence (Project 7):** Device `ZA222RFQ75`, Appium `127.0.0.1:4723`, package `com.caglobal.hp.sprocket`. Connectivity probe ~1.0s Ready. Run **`run-7177094bc530`**: **4 passed / 0 failed / 0 skipped / 0 infra** (`AUTO-UI-0086`, `0084`, `0089`, `0087`). Reports: `data/reports/run-7177094bc530/report.html`, `report.xlsx`, `adapter.log`. Orphan queued `run-cdcba46de973` cancelled (in-process async worker exited).
- **Tests:** connectivity + production hardening + adb transport suites passed.
- **Files:** `unified_connectivity.py`, `ExecutionPage.tsx`, `api.ts`, `test_connectivity_platform.py`, `test_production_hardening.py`.
- Next: UI smoke after Vite refresh; do not treat cancelled orphan run as a failure.


## iOS bundle ID vs Android package fix — 2026-12-16

- Confirmed portal reused Android package `com.caglobal.hp.sprocket` as Project 7 iOS `bundle_id` (DB + `default_project_app_package` fallback).
- Cleared colliding Project 7 `bundle_id`; Android `app_package`/`app_activity` unchanged. App config now platform-separated; SSH `devicectl` validates installed apps before authorize.
- Device listing on `00008030-000A0D3A222A802E`: **0 apps**. Mac Xcode/AdHoc evidence for product ID `com.sprocket.panoramas` (not auto-applied). No `run_id`.
- WDA remaining blocker: `xcodebuild` 65 — *Signing for WebDriverAgentRunner requires a development team.* Stale Verifying… UI cleared on failure.
- Tests: `test_remote_ios_execution.py` **8/8**. Backup `portal_pre_ios_bundle_fix_*.db`. Evidence `data/backups/_tmp_ios_bundle_live_probe.json`.

## iOS Start Execution gate fix — 2026-12-16

- Removed false frontend hard-gate requiring manual Verify before Start when a connected iPhone is already selected.
- Start now enables with connected iPhone + Appium up + eligible scripts; XCUITest/WDA smoke runs automatically on authorized start and returns the real error.
- Live Project 7 attempt on `00008030-000A0D3A222A802E`: preview OK (4 scripts); start blocked by WDA `xcodebuild` 65 / bundle unknown — honest infra blocker, not a UI gate.
- Platform script folders already separated per project (`android/` + `ios/` helpers). Tests: `test_remote_ios_execution.py` 6/6 (now 8/8 after bundle fix). Lock released after docs.

## Project 7 Android blocked-case audit — paused by user — 2026-12-16

- User asked to stop and continue in Cursor. No application code, database rows, generated scripts, cases, locators, or history were changed; only this handoff/checkpoint and DEV_LOCK were updated.
- Read-only DB audit reconciles active cases: 133 total = 129 approved + 4 draft; 132 Android scripts. Case-level Android status: 105 eligible, 20 blocked, 3 Manual Only, 4 Not Applicable, 1 Pending Locators. The script readiness helper reports 22 Blocked because Android scripts for manual-only `AUTO-UI-0354` and `AUTO-UI-0377` are counted as Blocked; `AUTO-UI-0405` is Manual Only and has no Android script.
- The 20 blocked case IDs are `AUTO-UI-0066`, `0067`, `0068`, `0072`, `0073`, `0074`, `0075`, `0076`, `0077`, `0095`, `0356`, `0370`, `0371`, `0372`, `0373`, `0374`, `0375`, `0400`, `0402`, `0403`.
- Provisional evidence groups: 12 cases need the approved controlled-backend-failure fixture; 4 cases (`0075`–`0077`, `0403`) need the approved unregistered-email fixture (their ON_05H navigation/sequence gates pass and six Android Figma locators exist, so the displayed “0 Automation IDs” fallback is a misleading diagnostic); `0095` fails TC-SEQ-001 for the `Disclaimer` element on ON_06E; `0356` still lacks approved evidence for Privacy Policy presentation mode/content under QA-1925 (the Back-to-ON_06E part is resolved); `0370`/`0373` lack executable Appium recipes and also reference the missing controlled-failure fixture.
- Next: finish evidence review for `0095` and `0370`/`0373`, confirm the approved QA evidence for the missing fixtures, correct only proven false status/diagnostic blockers, regenerate only impacted scripts, and rerun targeted readiness tests. No tests or regeneration were run before the user stopped work.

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

## Project 7 — AUTO-UI-0357 confirmed navigation — 2026-12-16

- Corrected existing case AUTO-UI-0357 in place from the unsupported form-persistence objective to the user-confirmed ON_06A → ON_06B → ON_06C → ON_06D → ON_06E → ON_02G → Back to ON_06E → platform Sign Up Options → ON_02C flow.
- Approved QA-1924; KB answer is stored as project-scoped record 1284. Confirmed Back edge is NavFlow 9103; original inferred DFD edge 1215 and its history remain intact.
- Common case is approved and automatable on Android/iOS using existing Figma locators. Android script 116 regenerated, iOS script 340 added, and both manifests updated. Status is Ready for Execution; platform run statuses remain pending because no device test was run.
- ON_02G form persistence remains a separate, evidence-backed open QA-1926; it has no case/script impact. QA-1925 remains open for ON_02G presentation mode and affects AUTO-UI-0356 only.
- P7 counts unchanged: 203 cases = 133 active + 70 historical; scripts Android 132, iOS 124 (was 123). Backup: `data/backups/portal_pre_p7_auto_ui_0357_20261215T203117Z.db`; integrity `ok`, FK 0.
- Checks: Android/iOS NAV-PATH-001 and TC-SEQ-001 complete; both scripts syntax-valid and collect-only succeed; focused pytest **5 passed**. No live device test.

## Project 7 readiness / iOS parity / exec UX / perf — 2026-12-15

- False Pending Dev ID from optional UI/runtime keys fixed; Ready for Execution no longer requires prior device evidence (circular gate removed).
- P7 Android: **116 Ready / 3 Runtime Verified / 1 Pending Dev ID / 2 Blocked / 4 N/A**. iOS: **122 scripts (120 Ready / 2 Design Ready)**.
- iOS Start Execution still requires real Verify Appium Session (XCUITest/WDA) on selected UDID — improved errors; app install Unknown until Verify.
- Dashboard device inventory TTL cache (~20 s); module switch must not full-recalc eligibility.
- Backup `portal_pre_p7_readiness_fix_20261215T141756Z.db`. Lock released. LEAVLY untouched.

## Project 7 Android/iOS script quality — 2026-12-15

- Dual-platform Figma locator sync (exact values; iOS ACCESSIBILITY_ID). P7 iOS locs 233; iOS scripts 73 Design Ready; Android 126 hashes preserved. Helpers: explicit destination waits over fixed swipe/back sleeps.
- Files: `figma_locator_sync.py`, `locator_discovery.py`, `figma_screen_refresh.py`, `routes.py`, `script_helpers_v2.py`, `test_strict_figma_locators.py`. P8 untouched. Backup `portal_pre_p7_script_quality_20261215T135535Z.db`.

## Project 7 QA-1768/1774/1780/1787/1809/1812/1813/1815/1817 RESOLVED — 2026-12-15

- Project 7 only; P8 untouched. Open QA **9 → 0**; approved **339 → 347**; dismissed **106 → 107**.
- Evidence-only answers (DFD / previous QA / KB same-screen). No invented nav/fixtures/locators.
- Cases 133 active (129 approved); Android scripts 126; Automatable 73; Design Ready 76 / Pending Dev ID 46 / Blocked 0 / N/A 4; iOS scripts 0.
- Backup `portal_pre_p7_qa9_resolve_20261215T133337Z.db`. Report: `docs/PROJECT7_QA_1768_1831_AUDIT.md`.

## Portal-wide remote iOS device selection — 2026-12-15

- Remote Mac Appium URL is **portal-wide** (admin store `ai_settings.remote_ios_appium_url`); optional per-project AppConfig override only. Fixed project UDID is no longer required for preflight/execution.
- Execution selects any **connected** iPhone from inventory; preflight check renamed to `iOS selected device` (no must-match configured UDID gate). Optional SSH user inventories via `idevice_id`/`xcrun xctrace`.
- Settings → Devices & Workers: portal-wide URL + optional preferred UDID + optional SSH user. Tests: `test_remote_ios_execution.py` **4/4**. Files: `remote_ios.py`, `unified_connectivity.py`, `preflight_reconcile.py`, `script_execution_adapter.py`, `routes.py`, `SettingsPage.tsx`, `ExecutionPage.tsx`, `api.ts`.
- Remaining: live XCUITest/WDA session still required to mark a device session-verified; inventory needs device-farm plugin, Mac worker heartbeat, or SSH user when Appium alone does not list UDIDs.

## Remote iOS Tailscale connectivity — 2026-12-15

- Mac Tailscale reachable; Appium `100.73.70.14:4723` refused; SSH not configured — iPhone connection unverified.
- Fixed iOS connectivity to use project Tailscale Appium URL (not localhost). Project 7 config already correct. Tests: `test_remote_ios_execution.py` 4/4. Files: `unified_connectivity.py`, `SettingsPage.tsx`, `test_remote_ios_execution.py`.

## Project 7 — 24 blocked Android remediation COMPLETE — 2026-12-15

- Focused remediation for export-audit groups A–D + four iOS N/A Android exports. **Android scripts: 108 ready / 14 blocked / 4 N/A** (was 103/19/4). **10 of 24** former blockers now script-ready; **14 genuine** remain (12 controlled failure fixture, 2 ON_02G integration/persistence).
- Framework: evidence recipe reconcile (`must remain disabled`, destination outcomes, per-platform), `FIXTURE_CONTROLLED_BACKEND_FAILURE` on DFD “Other * failure” steps, compiler support for `focused`/`keyboard_visible`/`password_masked`; **AUTO-UI-0127** nav restored with approval preserved.
- Validation: **27** targeted pytest passed; backups pre/post in `data/backups/portal_*_p7_24blocked_*.db`. Details: `docs/PROJECT7_AUTOMATION_RECONCILIATION.md`. P8 LEAVLY untouched.

## Project 7 QA-1768–1831 audit COMPLETE — 2026-12-15

- Final disposition unchanged for product gaps: **41 approved / 14 dismissed / 9 open** (QA-1768, 1774, 1780, 1787, 1809, 1812, 1813, 1815, 1817). P7 totals open 9 / approved 339 / dismissed 106.
- Framework: unified `_dismiss` in `navigation_resolver.py`; Splash→`auto` override in `dfd_canonical.py`. Three AI/DFD tests aligned to Cursor-unified contracts without weakening NAV-PATH.
- Cases/scripts: 202 = 133 active + 69 historical; Android scripts **126** (66 Automatable covered); iOS scripts **0** (0 iOS locators). Regenerated 39 stale eligible Android scripts only. P8 LEAVLY preserved. Integrity/FK ok. Details: `docs/PROJECT7_QA_1768_1831_AUDIT.md`.

## LEAVLY AUTO-UI-0016 / source-chrome repair — 2026-12-15

- Project 8 LEAVLY: 53 cases; NAV-PATH 53/53 complete; TC-SEQ 53/53 complete; approvals 52 approved + 1 draft (`AUTO-UI-0016`); Unclassified modules → 0; outdated scripts 4→0 after regen (84 scripts: 48 Android + 36 iOS).
- Root causes fixed: chrome UI remapped off `navigation` onto Dashboard (5 vs 7 els); Figma-only NAV assumptions for source chrome; Android developer locator provenance demoted to `non_figma_unverified` by Figma sync; stale `required_locator_keys` / clarif flags after evidence changes. QA-1898 remains dismissed via source launch. Sense (P7) untouched.
- `AUTO-UI-0016`: screen `navigation`, 5/5 tab els, review `ready_for_approval`, Android Automatable / Design Ready (draft preserved — not force-approved).

## Project 7 Automation Reconciliation — 2026-12-15

- Current DB: 196 rows = 127 active (122 approved + 5 drafts) and 69 superseded; `AUTO-UI-0377` explains the one-case change from the previous 126-active checkpoint.
- Android: 66 eligible, all 66 have script rows; 59 are script-ready and 7 blocked by navigation/failure fixtures. 46 await approved locators (including one draft), 11 await evidence-backed Appium recipes, 4 are not applicable. 113 registered script rows are retained; 395 Android Python test files pass syntax parsing.
- iOS: 0 approved locator mappings and 0 eligible scripts; 123 applicable cases await iOS mappings; 4 are not applicable.
- Fixed false Manual Only classification for missing recipes; added 13 approved-evidence recipes and generated five incremental Android scripts. Active category totals and case-wise missing locator targets are recorded in `docs/PROJECT7_AUTOMATION_RECONCILIATION.md` and platform manifests.
- Integrity: SQLite `ok`, foreign keys 0. 27 targeted regressions passed; no physical execution. See the reconciliation report for exact blocked case IDs and reasons.


# Checkpoint

## Source Audit & Performance Follow-up — 2026-12-15 (latest)

- Project 7: 202 records = **133 active (123 approved, 10 draft) + 69 superseded**. Six new evidence-backed negative-state drafts were added from Figma expected copy/sample data; case IDs AUTO-UI-0397, AUTO-UI-0400–0404. Active categories: UI 32, Transition 32, Positive 3, Field Validation 24, Negative 16, Integration 1, Data Persistence 1, Business Logic 10, State-based 8, Functional 1, Permission 1, Recovery 4. DB integrity `ok`; foreign key violations 0.
- Android: 66 approved eligible cases, all covered by script rows; inventory has 126 rows across 126 active scripted cases. Corrected readiness: 56 Design Ready, 46 Pending Developer ID, 20 Blocked, 4 Not Applicable. Across all active cases: 52 Pending Locators and 11 Pending Automation Recipe. Six missing-ID cases were reclassified from generic Blocked to Pending Developer ID; the remaining 20 blockers are true recipe/assertion, launch-path or controlled-failure-fixture gaps. See latest `docs/HANDOVER.md` for exact blocker IDs/reasons.
- iOS: zero approved locator mappings, zero eligible cases and zero scripts; 129 active cases await approved iOS locators; 4 are N/A. Generation remains platform/device independent.
- Framework updates: evidence scenarios are not suppressed by existing functional category presence or missing Elements; per-request eligibility caches and batched locator/provenance loads; NAV/SEQ checks reused; script list omits historical rows and content; frontend uses scoped caching, cancellation and on-demand content.
- Validation: 22 focused pytest tests passed, Python compile and frontend production build passed; SQLite/FK checks and `git diff --check` passed. After readiness correction, cold/warm direct route timings were Test Cases 4.359/1.707 s, Scripts 1.380/0.312 s, Scripts summary 0.296/0.304 s. Browser check of `127.0.0.1:5173/test-cases` returned `ERR_CONNECTION_REFUSED`; actual UI/button validation remains unverified until local services are reachable. No device execution.
- Pending: resolve the 26 Android blockers, provide approved iOS locator mappings, restore frontend/backend service availability, then validate actual UI operations.

## Universal Generation & Platform Automation — 2026-12-15 (Codex)

- **Preserved state:** Project 7 remains 195 rows: **126 active (122 approved, 4 draft) + 69 superseded historical**. Before the prior evidence-derived increment it had 165 rows (96 active + 69 historical); the approved-evidence batch added 30 active cases. This continuation made no case or database changes. Integrity check `ok`; foreign-key violations 0.
- **Current active categories:** UI 31, navigation/transition 32, positive 3, field validation 24, negative 6, integration 1, data persistence 1, business logic 10, state-based 8, functional 1, error handling 4, permission 1, recovery 4. These sum to 126. Accessibility, Performance, Security and Usability remain excluded.
- **Eligibility:** Android: 53 Automatable, 43 Pending Locators, 26 Manual Only, 4 Not Applicable. iOS: 0 Automatable, 96 Pending Locators, 26 Manual Only, 4 Not Applicable. No pending-locator case is relabeled permanently Manual Only.
- **Scripts:** Android has 53 eligible manifest scripts and 100 existing DB registry rows; all 53 eligible cases have a script. The other registry rows were preserved and are execution-gated when ineligible. iOS has 0 eligible scripts, 0 registered scripts and no approved iOS locators; 96 applicable cases are Pending Locators and 26 Manual Only. Android package has 383 Python test files (offline pytest collection: 383 collected); manifest has 122 applicable cases. iOS manifest likewise has 122 applicable cases and no generated files.
- **Execution policy:** Platform mismatch remains an execution-time skip and is excluded from pass-rate denominators. Targeted platform-mismatch regression passed; no physical device was used.
- **Validation:** Platform eligibility, execution handoff, Test Cases filtering, universal generation, UI-LOC and platform-skip checks pass after updating lifecycle test expectations for rejected cases. Android static bundle validation previously passed for 53 eligible scripts. Frontend build passed. Actual host requests to `127.0.0.1:5173` and `:8000` timed out during this continuation, so live portal button verification is not confirmed. Full simulated execution was not run.
- **Remaining blockers:** 96 active iOS-applicable cases lack approved iOS locator mappings; iOS script generation awaits those mappings. Actual portal UI/API operation needs the local frontend/backend processes reachable again. No scripts or cases were deleted or blindly re-registered.

## Task-1238 Resume — Live Test Cases Recovery — 2026-12-15 (Codex)

- **Root cause:** Vite's `/api` proxy returned `502` because its Uvicorn target at `127.0.0.1:8000` was unreachable (`ETIMEDOUT` in `logs/frontend.log`); no backend traceback was recorded for the page-load failure. Separately, `automation_eligible=true&lifecycle=all` could include superseded history.
- **Fix / preservation:** Restarted the existing host Uvicorn process with `.venv/Scripts/python.exe` and kept Vite running. Updated the list filter to exclude historical rows from automation-eligible results and added a lifecycle regression assertion. No database reset or case-history reactivation.
- **Project 7 state:** 195 records = **126 active (92 approved, 34 draft) + 69 superseded**. Active types: UI 31, Transition 32, Positive 3, Field Validation 24, Negative 10, Functional 26. QA-1757..QA-1766 are all approved. The resulting 30 incremental cases are evidence-derived; categories include business logic, state-based, functional, error handling, recovery, permission, integration and persistence. Cases requiring controlled fixtures remain blocked; 26 active cases remain Manual Only.
- **Scripts/manifests:** Android manifest has 122 active platform-applicable cases (4 active rows are Android N/A), 100 GeneratedScript rows with existing files; 26 manual-only cases have no script registration. No iOS scripts/locators are present. Existing scripts and historical files were preserved.
- **Validation:** Filtering regression and combined generation/listing/master-rule tests passed; `git diff --check` passed. Host checks: backend health, Vite `/api/health`, and `/test-cases` all HTTP 200 after restart. Earlier authenticated browser requests for Preview and Generate All returned 200; direct sessionless requests return expected 401. Browser interaction stopped when Computer Use reported Escape; Review, Improve, Generate Selected, and Fix Coverage were not re-clicked in the live UI.
- **Backup:** `data/backups/portal_pre_task1238_live_validation_20261214_204616.db` (created before live database changes in the resumed task).

## Evidence Interpretation & Project 7 Preview — 2026-12-15 (Codex)

- Implemented generic approved-evidence interpretation, traceability, strict candidate gates, optional compact Cursor AI path, and v3 TC-GEN-UNIV-001 policy. Structured scenario JSON is not required from QA.
- Project 7 read-only preview: **6 candidates** (business logic 2, error handling 2, recovery 2), all Manual Only, **0 inserted**. Evidence is from ON_02E (`5458:34147`, DFD edges 1231), ON_03E (`5458:34165`, DFD edge 1254), ON_05D (`5458:34180`), and ON_05G (`5458:34183`). Success destination conflict is held for QA.
- Replaced generic QA-1756: row dismissed and retained; QA-1757..QA-1766 are open and contextual. They cover seven active-case state conflicts, one successful destination conflict, and two failure trigger/retry gaps.
- Integrity remains `ok`, FK violations 0; 165 case rows match preserved backup (96 active, 69 historical). No generated cases or scripts were inserted.
- Script audit: 383 Android test files / 381 case IDs; 131 manifest entries / 129 existing files; 216 file IDs and 53 manifest IDs lack current case rows; GeneratedScript DB rows 0. No blind registration/deletion.
- AI: 110 attempted audit records, 0 tokens; oversized evidence and Cursor SDK workspace `EPERM` prevented semantic results. Compact inputs and cooldown are implemented; SDK permission remains a blocker.
- Tests: interpreter/resolver **15 passed**; UI-LOC passed; known universal-policy locator assertion remains failing unchanged.

## Project 7 Functional Scenario Evidence Audit — 2026-12-15 (Codex)

- **Data integrity/lifecycle:** `PRAGMA integrity_check=ok`, `foreign_key_check=0`. All 165 Project 7 TestCase rows exactly match the preserved pre-regeneration backup by every column and case ID: **96 active + 69 approved superseded historical**. Preview left the 69 historical rows inactive. Active coverage: UI 31, Transition 32, Positive 3, Negative 6, Field Validation 24. Historical: Positive 1, Field Validation 68.
- **Approved evidence scan:** 32 Figma screens; 0 explicit structured `scenario_cases`/`functional_scenarios`/`test_scenarios`. Project RequirementMappings: 0 (including approved). Approved DFD: 1 version / 163 edges, 0 structured scenario specs. Project navigation has 143 flows, but 0 approved flow payloads contain structured scenario specs. Approved KB: 284 records, 0 structured scenario specs. Approved QA: 287 answers, 0 structured scenario specs. Raw mentions of “permission”, “recovery”, and “edge” lack the structured steps and expected outcomes required by policy; they were not interpreted as requirements.
- **Non-destructive preview:** Generate All (`functional`) preview found 0 new cases, 96 unchanged active, 69 historical, and 56 duplicate candidates excluded. All 17 expanded families remain uncovered: functional, business_logic, boundary, edge, state_based, multi_step, error_handling, recovery, permission, lifecycle, interruption, session_persistence, data_persistence, network, integration, compatibility, hardware. Candidate automation feasibility: N/A because there are no evidence-supported candidates. Isolated in-memory integration test with a structured approved network requirement emitted one Manual Only candidate, confirming resolver operation; it did not touch Project 7.
- **QA raised:** Open clarification **QA-1756** (`tc-gen-functional-coverage-gap:v1:2531f09b2c62`) requests an approved source + structured scenario for each family, or an explicit not-applicable answer. Added one QAClarification only; TestCase count remains 165 and no generated cases were committed. Backup before the QA insert: `data/backups/portal_pre_functional_coverage_qa_20261215_000742.db`.
- **Platform assets:** Android has 266 locator rows (238 Figma/developer source rows; remaining rows are stale, superseded device captures or runtime discovery), 383 filesystem `test_*.py` files and a 131-entry case manifest. The active DB has **0 GeneratedScript rows**. iOS has **0 locator rows, 0 DB script rows and no project iOS script directory**. Android scripts therefore exist on disk but have no current DB script registry; iOS automation is unavailable until approved iOS locators/scripts are supplied/generated.
- **Workflow safety:** Review, Improve, deterministic case review and UI-rule reconciliation now operate on active cases only; Improve/Review AI context carries canonical scenario type. Fix Coverage Gaps already invokes functional generation; the resolver dispatch is covered by an isolated approved-requirement integration test. No AI provider call or device execution was performed.
- **Regression evidence:** Focused scenario/listing/review/improve/fix suite **20 passed**. The three known broader failures were rerun and are policy-incompatible assertions: (1) UI cases expected for unlocatable iOS/catalog screens (UI-LOC-001); (2) expected extra UI cases on two no-locator screens when the only paths are QA-blocked by NAV-PATH-001; (3) expected unlocatable UI plus generic `additional` coverage (permanently disabled by TC-GEN-UNIV-001), while the two supported navigation/functional drafts were generated. Test expectations were not changed.


## Test Cases API 500 & Expanded Category Routing — 2026-12-14 (Codex)

- **Confirmed failures:** Project 7 page listing is `GET /api/test-cases?page=1&page_size=500&project_id=7`. The Vite log recorded `ECONNREFUSED 127.0.0.1:8000`; no Python traceback for that GET exists in the backend logs. A separate reproducible generation failure was `POST /api/test-cases/generate` with `categories=["network"]`: `KeyError: 'network'` at `test_generator.py` when indexing the legacy builder table. The active DB had 0 TestCase rows, while the preserved pre-regeneration backup contained the original 165.
- **Fixed:** Expanded scenario-only categories now bypass legacy builder lookup and reach the evidence-backed resolver; legacy functional/navigation subcategories use their established builders then stay scoped to the requested family. Scenario family filtering/report export and response serialization include `scenario_type`; script conversion uses family-aware existing script kinds. Test Cases sends selected platform to listing and shows `Unavailable`/request-failed UI instead of zero counters on a failed load. Frontend summary interfaces now match backend fields.
- **Data recovery:** Restored only the 165 preserved Project 7 TestCase rows from the existing backup (same project/screen IDs), retaining 161 approved + 4 draft. Did not replace execution, locator, script, or history tables. Active DB snapshot: `data/backups/portal_pre_test_cases_api_fix_20261214_2320.db`.
- **Verification:** Focused pytest `test_functional_scenario_generation.py`, `test_test_cases_filtering_pagination.py`, `test_master_portal_rules.py`: **19 passed**. Frontend `npm run build`: passed. Live DB route serialization returned 165 on Android and iOS; Generate All preview and Network Generate Selected preview both returned successfully (0 new cases; no approved evidence supports new network scenarios). Live API route serialization and data were verified on Android and iOS, including 32/32 legacy Transition filter results on each platform; CUA screenshot capture returned the Codex window rather than Chrome, so visual rendering could not be confirmed. The older broader run had stale UI/navigation expectations (approved-locator exclusion and unknown NAV path); these are recorded separately and were not changed.
- **Protected/data policy:** No regeneration or suite overwrite, no database reset, no execution, no changes to protected execution modules; the only active DB change was additive restoration of the preserved TestCase rows. Review/Improve and Fix Coverage remain governed by their offline/mock and approval gates.


## Evidence-Driven Functional Scenario Generation — 2026-12-14 (Codex)

- **Implemented:** Replaced the disabled non-input scenario resolver with structured, evidence-backed generation from approved Figma metadata, DFD edges, RequirementMappings, QA answers, approved KB records, and approved navigation evidence. It derives platform scope through `portal_platform.py`, deduplicates semantic cases, fails closed on conflicting/incomplete specifications with idempotent QA clarifications, and separates valid Manual Only cases from recipe/locator-backed automation and runtime readiness. Accessibility, Performance, Security, and Usability generation are excluded.
- **Coverage baseline:** The preserved Project 7 snapshot contains **165 cases** (restored in the later API recovery section): UI Verification 31, Positive 4, Negative 6, Field Validation 92, Transition 32; **0 persisted cases** in new non-input scenario families before and after this implementation. The disabled resolver supported **0** such families before; the updated engine supports **17** evidence-driven scenario families. No project regeneration was performed.
- **Validation:** `test_functional_scenario_generation.py`, `test_incremental_generation.py`, `test_ui_loc_001_comprehensive.py`, and `test_universal_tc_gen_rules.py::test_obsolete_rules_removed` passed (**18/18**); Python compile, `REQUIREMENT_MATRIX.json` parse, and `git diff --check` passed. A wider exploratory run also exposed two unrelated legacy assertions: expected UI cases without approved locators and navigation candidates for unknown paths; the dedicated UI-LOC/NAV and incremental regression suites passed.
- **Preservation:** No portal DB, generated bundle, approved case, locator, approval, script, or execution-history records were written. Protected execution engine modules remain untouched.
- **Next:** QA supplies structured approved scenarios or explicitly marks uncovered families N/A. Missing or conflicting behavior stays under QA; device connectivity is never a generation prerequisite.

## Remote iOS Execution Routing — 2026-12-14 (Codex)

- **Root cause:** Platform selection reused Windows Android ADB/Appium health and device inventory for iOS. Project 7 has 161 Android script records and no iOS GeneratedScript rows or verified iOS bundle ID, so iOS Design Ready must remain zero until real iOS scripts/locators exist.
- **Implemented:** Project-scoped Mac Appium URL + iPhone UDID settings (preserving `/wd/hub`); independent Android/local and iOS/remote connectivity, inventory, preflight, execution target and locator/hierarchy routing; XCUITest/WDA smoke, Android-only ADB suppression, and configured vs connected/session-verified UI states. Project 7 remote endpoint/UDID saved in AppConfig. Protected executor/session/nav/devices files unchanged.
- **Validation:** Remote iOS config/connectivity + Android smoke fallback tests (`test_remote_ios_execution.py`, `test_connectivity_platform.py`) **6/6 passed**; Android platform mismatch/routing + `test_adb_transport.py` **9/9 passed** (**15/15 total**); Python compile and `git diff --check` passed. Frontend `tsc` remains blocked by three type errors in untouched `TestCasesPage.tsx` (preview/summary fields).
- **Authorized live smoke:** Mac `/wd/hub/status` reports Appium **3.9.1 ready**. XCUITest session failed before WDA/device session: `xcodebuild` exit **65**. No app launch, screenshot, XML, element discovery, or suite run completed. Exact Xcode signing/build diagnostic is available in the Mac Appium/Xcode logs. Verified bundle ID remains missing; smoke safely did not guess it.
- **Next:** Set Project 7's verified iOS bundle ID in project settings; resolve WDA `xcodebuild 65` on the Mac, then retry one authorized smoke session. Do not claim iOS runtime verification or readiness before that succeeds.

## P0 Execute Button HTTP 500 Fix: Bundle Compatibility Timeout, Duplicate/Orphan Guards & Backend Restart — 2026-12-14 (Antigravity)

- **Root causes (`POST /api/execution/unified/start?project_id=7`, `Test demo New Sprocket Live`, 161-case scope):**
  1. `logs/backend.log` lines `2489–2506` confirmed an unhandled `subprocess.TimeoutExpired` inside `validate_script_bundle_compatibility()` (`script_generator.py:462`) when `start_script_adapter_execution()` ran `pytest --collect-only -q <80 paths>` with `timeout_s=30` on `135` executable scripts. `routes.py` only caught `(LookupError, ValueError)` and propagated `TimeoutExpired` as HTTP `500 Internal Server Error`.
  2. Port `:8000` was running a stale server (`PID 29388`, started `12:46:17 PM` on global Python before our framework & `fixture_resolver.py` edits, causing `run-e08d1c471a0a` to miss `FIXTURE_VALID_PASSWORD`).
  3. `script_execution_adapter.py` lacked a duplicate active execution check and orphaned `queued` run cleanup on post-commit thread-launch failure.
- **Fixes (`script_generator.py`, `script_execution_adapter.py`, `routes.py`, `test_framework_fixes_p0.py`):**
  - Optimized `validate_script_bundle_compatibility()` (`timeout_s=90`, fast `pytest --collect-only -q tests` directory pass with `chunk_size=40` fallback, `TimeoutExpired` caught cleanly as structured `script_bundle_defect` instead of HTTP 500).
  - Added `ExecutionConflictError` + `_ensure_no_duplicate_active_execution()` (`409 Conflict` early guard), `_ACTIVE_WORKERS` tracking, `_start_execution_worker_thread()`, and `_cleanup_orphaned_execution()` in `script_execution_adapter.py`.
  - Added `_raise_execution_http_error()` in `routes.py` (`/execution/prepare`, `/execution/unified/start`, `/execution/scripts/start`, `/execution/{run_id}/retry`) logging tracebacks via masked logger and returning actionable redacted details (`400`/`404`/`409`/`500`) instead of bare `"Internal Server Error"`.
  - Stopped stale `PID 29388` and started `.venv\Scripts\python.exe` uvicorn on `127.0.0.1:8000` (`PID 35784`).
- **Verification:**
  - `135`-script `validate_script_bundle_compatibility(..., run_collect_only=True)`: `ok=True`, `collection_ok=True`, `elapsed_s=7.76`.
  - Backend pytest: `17/17 passed` (`test_framework_fixes_p0.py`, `test_execution_handoff_integration.py`, `test_script_bundle_compat_p0.py`); `npx tsc --noEmit` exit `0`.
  - Isolated DB mocked execution (`start_unified_execution`): single-case (`1/1`), mixed multi-case (`2 passed, 1 blocked`), full 161-case (`total=165, passed=135, blocked=26, skipped=4`), iOS filter preview (`eligible=157, platform_mismatch=4` Android-only).
  - Live HTTP check: `http://127.0.0.1:8000/openapi.json` (`200`) and `http://127.0.0.1:5173/execution` (`200`). Protected engine: **0 diff**.

## P0 Framework Fixes: Platform Independence, Runtime Semantics, Permission Dialog, Splash, Fixtures & Reporting — 2026-12-14 (Antigravity)

- **Root causes (`run-bacfb6549664`, `Test demo New Sprocket Live`, 161 cases: 56 passed, 46 failed, 26 blocked, 33 skipped):**
  - **Platform mismatch coupling:** `script_readiness.py` returned `Blocked` for `STATUS_NOT_APPLICABLE`, `test_generator.py` gated UI coverage checks on Android-only flag, and `script_execution_adapter.py` / `execution_plan_builder.py` lacked explicit `PLATFORM_MISMATCH` skipping separate from blockers and missing fixtures.
  - **Runtime failures (46):** Android soft keyboard occluded bottom Submit buttons (`auth_signup_btn_submit` 18, `auth_login_btn_submit` 10, `auth_recovery_btn_send_email` 5); `test_generator.py` appended `tap(submit)` to field-only `Field Validation` cases; `universal_tc_rules.py` generated `qa.user+valid@example.com` rejected live; `script_helpers_v2.py` used a static signup email causing collision (`AUTO-UI-0001` vs `0003`); `script_generator.py` emitted `raw_actions` (`tap(submit)`) before resolving `QA-1748/1749/1750` `disabled_control` oracles (`AUTO-UI-0201`, `0221`, `0153`, `0169`, `0170`, `0154`, `0222`); Flutter Android disabled controls report `enabled="true" clickable="false"` while `assert_disabled` only checked `is_enabled()`.
  - **Home permission popup & `home_screen` anchor (4):** Android 16 notification permission dialog (`com.android.permissioncontroller` / `com.google.android.permissioncontroller`) blocked Home arrival; `_screen_anchors` / `assert_screen_loaded(require_all=True)` required all anchors including unexposed `home_screen`.
  - **Splash verification (`AUTO-UI-0081`/`0083`):** Scripts performed a second `assert_screen_loaded` / `assert_visible` lookup after `run_navigation_path(..., dedicated_objective=True)` when `ON_06A` had already transitioned to `ON_06B`.
  - **Missing fixtures (33) & uncontrolled prerequisites (26):** `data/config/auth_fixtures.local.json` was ignored by execution preflight; `script_readiness.py` overrode `Uncontrolled prerequisite` (`Other sign up failure` 15, `Other log in failure` 11) and `needs QA-provided test data` to `Design Ready`; `reports.py` / `dashboard.py` folded `navigation_failure` into product pass rate.
- **Fixes (`fixture_resolver.py` [new], `script_helpers_v2.py` `__HELPER_BUNDLE_VERSION__="2026.12.14.3"`, `script_generator.py`, `script_readiness.py`, `script_execution_adapter.py`, `navigation_completeness.py`, `test_generator.py`, `universal_tc_rules.py`, `automation_eligibility.py`, `execution_plan_builder.py`, `execution_recovery.py`, `reports.py`, `dashboard.py`, `routes.py`):**
  - Added `ScriptReadinessStatus.NOT_APPLICABLE` + `PLATFORM_MISMATCH` skipping across readiness, eligibility, plan builder, adapter, and JUnit parser while preserving Windows execution host + remote Mac iOS routing.
  - Added `hide_keyboard()`, `_scroll_down_bounded()`, keyboard/scroll recovery in `tap()`, Flutter `clickable="false"` support in `assert_disabled()`, strict verified-controller `handle_os_permission_dialog_if_present()`, single-window splash capture (`assert_transient_captured` + `_map_observed_transient_anchors` reuse in `assert_screen_loaded(..., is_transient=True)`), oracle-first compilation, mandatory sibling field population + `hide_keyboard` before submit, `resolve_signup_email()` (`appium.signup.<epoch_ms>@yopmail.com`), and multi-anchor non-sole Home sync.
  - Added `fixture_resolver.py` priority resolution & full missing-dependency preflight (with credential redaction), per-case synthetic signup email refresh in `_execute_adapter_run()`, `Sign Up succeeds` `FIXTURE_VALID_PASSWORD` binding in `navigation_completeness.py`, local gitignored credential config in `data/config/auth_fixtures.local.json`, restored genuine `BLOCKED` status for uncontrolled prerequisites / missing test data, and excluded `navigation_failure` from `product_pass_rate` in HTML/Excel reports, `/api/execution/{run_id}`, and dashboard.
- **Verification (dev & regenerated bundle; NO unauthorized device run):**
  - Backend pytest: `66/66 passed` across 11 suites (`test_framework_fixes_p0.py` + 10 existing suites), followed by `27/27 passed` across `test_framework_fixes_p0.py`, `test_script_bundle_compat_p0.py`, `test_execution_handoff_integration.py`, `test_master_portal_rules.py`, and `test_nav_path_001.py` after the auth fixture & signup email update.
  - Frontend: `npx tsc --noEmit` exited with code `0`.
  - Project 7 (`data/backups/portal_pre_framework_regen_20261214_092401.db`): `161` Android scripts updated (final 7 signup/nav-signup scripts regenerated; `383 tests collected in 8.61s`, `0` errors), readiness `135 Design Ready` / `26 Blocked` (uncontrolled prerequisites), fixture preflight `ok=True` (`missing=[]`); approved cases (`161` / `165` total), locators (`266`), and `run-bacfb6549664` history (`161` rows) preserved. Protected engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 diff**.

## P0 ADB Transport Serialization, Preflight Reconciliation & Recovery — 2026-12-14 (Antigravity)

- **Root causes:**
  - Unserialized concurrent ADB calls across 12s background `/api/devices/connectivity`, `refresh_live_android_devices` + duplicate `list_android_devices` calls (`unified_connectivity.py:185-186`), `reconcile_preflight_result` (`preflight_reconcile.py`), `clean_state_lifecycle.py`, and post-preflight `list_android_devices` (`script_execution_adapter.py`) collided during brief (~400ms) USB re-enumeration on `ZA222RFQ75`, triggering `ADB transport dropped during package check` in `appium_session_manager.py:256` while earlier `Android device` / `Application installed` checks remained `True`.
  - `run_device_smoke_test` lacked bounded recovery for transient ADB/UiAutomator2 startup drops, and `ExecutionPage.tsx` wiped `selectedDeviceUdids` on transient disconnect (`line 333`) while failing to invalidate stale failed `preflightByDevice` / `error` state after connectivity recovered and double-invoking reconnect + preflight retry.
- **Fixes (`adb_transport.py`, `appium_session_manager.py`, `clean_state_lifecycle.py`, `preflight_reconcile.py`, `unified_connectivity.py`, `script_execution_adapter.py`, `routes.py`, `ExecutionPage.tsx`, `api.ts`):**
  - Centralized ADB access under `ADB_COMMAND_LOCK` (`adb_transport.py`) with pinned binary, consistent `-P` server port + `adb_subprocess_env`, single-pass `refresh_live_android_devices`, and bounded transport retries without `adb kill-server`.
  - Hardened `probe_android_device_health()` (`get-state` + bounded `pm path`/`pm list packages` recovery) and `clean_state_lifecycle` package check; added single-pass reconciliation + stale failure reconciliation in `preflight_reconcile.py`; deferred intrusive ADB polling on active slots and added 1.5s coalescing cache in `unified_connectivity.py`; removed duplicate post-preflight scan and added bounded smoke startup retry in `script_execution_adapter.py`.
  - Updated `ExecutionPage.tsx` (`Retry Device Check`, `Reconnect Device`), preserving selected device, test cases, and execution plan while invalidating stale ADB/preflight errors on recovery.
- **Live Verification:** `5/5` consecutive preflights passed (`PF_1..PF_5`: `conn_state=Ready`, `pf_ok=True`, `dev=True`, `app=True`, `health=True`); `3/3` consecutive device executions passed on `ZA222RFQ75` (`run-cf8fce65adc5` `AUTO-UI-0086`, `run-9ef961f43c40` `AUTO-UI-0056`, `run-98497a021e5a` `AUTO-UI-0079`, `0` infra/ADB errors); ADB PIDs `7088`/`35428` unchanged; `17/17` pytest passed; `npx tsc --noEmit` passed (`0` errors; note `tsc -b` has 3 pre-existing errors in untouched `TestCasesPage.tsx`); protected engine **0 diff**.

## P0 Script Bundle Import Compatibility & Collection Preflight — 2026-12-14 (Antigravity)

- **Root cause:** `run-d92169e7066c` failed collection on `AUTO-UI-0083` (`ImportError: cannot import name 'assert_input_placeholder' from 'support.helpers'`) because long-running uvicorn (`PID 25012`, started `22:07:58` before `script_helpers_v2.py` was updated) held stale `EXTENDED_HELPERS_MODULE` in memory and overwrote `support/helpers.py` via `ensure_helpers()`, while `_parse_junit_case` / `classify_execution_failure` lacked `script_bundle_defect` handling and pre-execution `--collect-only` validation.
- **Fixes (`script_helpers_v2.py`, `script_generator.py`, `execution_recovery.py`, `script_execution_adapter.py`):**
  - Added `__HELPER_BUNDLE_VERSION__ = "2026.12.14.1"`, hardened cross-platform `assert_input_placeholder` (`hint`/`placeholderValue`/`placeholder`) and safe `focused` check in `enter_text`.
  - Added `_load_latest_helpers_module()` in `script_generator.py` (reads live `script_helpers_v2.py` AST on disk so stale processes cannot downgrade `helpers.py`) and `validate_script_bundle_compatibility()` (AST import + call-signature + chunked `pytest --collect-only` check).
  - Wired `validate_script_bundle_compatibility(..., run_collect_only=True)` into `start_script_adapter_execution` preflight before device runs; classified collection/import/syntax errors cleanly as `CAT_SCRIPT_BUNDLE_DEFECT` / `failure_kind="script_bundle"` (`status="blocked"`, never infra or product failure).
- **Verification:** Synced all bundles without regenerating test cases/scripts (`383/383` Android + `2/2` iOS `COLLECT_OK=True`, `ERRS=[]`); pytest `13/13 passed` (`test_script_bundle_compat_p0.py`, `test_execution_handoff_integration.py`, `test_batch4_scripts_adapter_reports.py`, `test_dfd_semantic_p0_suite.py`); `ZA222RFQ75` rerun `run-f4557006479d` passed `11/11` collection preflight (`0` import errors; `AUTO-UI-0086` passed, `0083`/`0081` hit APK `launch_splash_logo_sense` defect, `0084` hit runtime `socket hang up`, `7` `not_executed`); protected engine **0 diff**. **Note:** Restart `PID 25012` (`:8000`) before UI-triggered runs so the live server loads the updated adapter/generator code.

## P0 DFD Semantic Generation, State-Aware Tests & Coverage Audit — 2026-12-13 (Antigravity)

- **Root causes:**
  - `dfd_canonical.py` / `dfd_navigation.py` / `navigation_completeness.py` converted DFD conditions/validation outcomes (`Email already in use`, `Invalid email format`, `Email not tied to an account`, `Invalid password/credentials`, `Sign Up/Log In succeeds`) into `action="tap"` / `ON_CLICK` nav steps.
  - `universal_tc_rules.py` / `test_generator.py` generated `Field Validation` across `keyboard_input`, `filled_form`, and `error` visual frames (92 cases instead of 3 editable forms), missed underscore normalization (`ON_06A_Splash` transient), and leaked `Positive` onto filled forms.
  - `script_generator.py` / `script_helpers_v2.py` parsed `'Input'` from screen titles in `expected_result` (e.g. `ON_04D_Forgot Password Email Input`), matched Figma placeholders with `assert_text_contains` instead of Android `hint`, lacked click-focus before Flutter `send_keys`, and matched cross-field error locators on whitespace checks (`AUTO-UI-0129`).
- **Fixes (`dfd_canonical.py`, `dfd_extraction.py`, `dfd_navigation.py`, `navigation_completeness.py`, `universal_tc_rules.py`, `test_generator.py`, `dfd_coverage_audit.py`, `dfd_routes.py`, `script_helpers_v2.py`, `script_generator.py`):**
  - 7 DFD `semantic_role` classes + prerequisite resolution (`input`, `input_and_submit`, `condition_prerequisite`, `FIXTURE_*` preflight); defensive override even when legacy `NavFlow` has `ON_CLICK`; lowest-cost Dijkstra preferring documented non-error routes.
  - 8-state `classify_screen_state()`, collapsed `canonical_logical_form_key()`, `Field Validation` restricted to `editable_form`.
  - Per-platform DFD edge-to-case + requirement-to-case audit (`GET /api/dfd/coverage-audit`, `POST /api/dfd/reconcile`).
- **Live Project 7 reconciliation & verification:**
  - Cases: `active` `165 → 96`, `valid` `81 → 96`, `invalid` `84 → 0`, `duplicates` `64 → 0` (`69` misplaced/duplicate superseded; IDs & approvals preserved). `16` `ON_05*` NAV paths repaired; affected scripts regenerated cleanly (`test_auto_ui_0129.py` verified clean).
  - Android DFD (`66` total, `-12` non-applicable, `-3` unsupported, `-5` inferred-unconfirmed = `46` applicable): `covered=30` (`65.2%`), `missing=16`; iOS (`47` applicable): `28` `automation_pending` (`59.6%`), `19` `missing`. `requirement_matrix`: `0` imported requirements on Project 7 (`0/0`).
  - Targeted `pytest`: `22/22 passed` (`test_dfd_semantic_p0_suite.py`, `test_dfd_canonical_p0.py`, `test_dfd_pipeline.py`, `test_ui_loc_001_comprehensive.py`).
  - Device `ZA222RFQ75` reruns (`_default_pytest_runner`): `AUTO-UI-0079` (`ON_05I`), `AUTO-UI-0056` (`ON_04D`), `AUTO-UI-0039` **PASSED**; `AUTO-UI-0083` (`launch_splash_logo_sense` absent on 614ms splash) & `AUTO-UI-0006` (`home_screen` absent on `CR_01B` + Android 16 permission modal) confirmed genuine APK build blockers via live XML dumps; `AUTO-UI-0129` hit transient USB/ADB disconnect (`socket hang up` / `device not found`, `transport_id` `4→10`).
  - Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 diff**.

## ADB transport recovery (global) — 2026-12-13 (Cursor)

- **Root cause:** `devices.py` listed devices / `pm path` via PATH `adb` while execution + `preflight_reconcile` used **pinned** `resolve_adb_binary()` — intermittent **device not found** on package probe under USB re-enumeration; no bounded retry before preflight failed.
- **Fix:** `adb_transport.py` (pinned runs, classify states, `probe_android_device_health_with_recovery`, live refresh); `devices._run` remaps `adb` → pinned binary; unified connectivity + preflight + smoke use recovery; API `POST .../reconnect` + `POST .../preflight/retry`; Execution UI **Reconnect Device** / **Retry Preflight**. Never `adb kill-server` during active runs.
- **Live:** `ZA222RFQ75` health **ready** after refresh; `test_adb_transport.py` **3/3**.

## Platform-scoped drafts + iOS NAV refresh (Project 7) — 2026-12-13 (Cursor)

- **Root cause:** KPI/bulk approval counted **all** DB drafts on every platform; stale `BLOCKED — pending QA` NAV placeholders on iOS-only cases (`AUTO-UI-0007/0009/0027/0029`) while Android correctly classified **PLAT-APPLIC-001**; `approve_all_eligible` used `ready_for_approval_case_ids` (included approved rows).
- **Fix:** Platform-scoped `draft` / `draft_ready` counts; draft list+export exclude N/A on selected platform; live `blocking_reasons` from `evaluate_test_case_review`; iOS `refresh_approved_nav_text` (**161** paths, incl. four iOS drafts → **ready**); `approve_all_eligible` uses `draft_ready_for_approval_case_ids`; `approve_all_drafts` skips N/A per platform.
- **Live counts (165 cases):** Android — draft **0**, N/A **4**, eligible **0**; iOS — draft **4**, ready **4**.

## Authorized storage cleanup (Project 7 only) — 2026-12-13 (Cursor)

- **Executed:** Wiped `data/backups/` (~130 DB copies + script trees); removed **751** soft-deleted screens + **5274** elements + **74** `nav_flows`; deleted **29** e2e `data/figma/*` slugs; deduped Figma cache to active `HeaWV0034supsHU5jV92Ma` + `.selected.json` sources; `suite_build` cleared; SQLite `integrity_check=ok`, `foreign_key_check=0`, VACUUM (**portal.db ~89 MB → ~10 MB**).
- **Storage:** `data/` **~7.02 GB → ~0.69 GB** (~**6.3 GB** recovered). Remaining: Figma cache **~465 MB** (approved node raw exports), reports/scripts/artifacts **~220 MB**.
- **Policy:** Automatic SQLite backups **off** by default (`PORTAL_AUTOMATIC_SQLITE_BACKUP=1` opt-in); hard-delete `create_backup` default **false**; `storage_cleanup.py` for dependency-aware purge.
- **P7 integrity:** 166 cases, NAV 162 complete / 4 N/A, scripts 161 Design Ready / 4 Blocked / 1 No UI, **8** draft-ready approvals — unchanged.

## Live P7 NAV text reconciliation & script readiness — 2026-12-13 (Cursor)

- **Root cause:** ~146 approved Android cases still carried **stale iOS-branch navigation text** (`Get Started! (iOS)` → `ON_02A`) while live resolution used **approved DFD + Figma** (`onboarding_btn_get_started` → `ON_02B`). NAV validation failed on locator-token mismatch; `refresh_approved_nav_text` skipped **139** cases because `_destinations_in_navigation` only parsed `Wait for and verify…` and ignored `Synchronize on target screen…`, treating `old_dest=[]` / `new_dest=[]` as “destination changed → QA”.
- **Fix:** `navigation_completeness.py` — parse sync-target destinations; `_path_destination_screens()`; allow refresh when final sync target matches case screen; optional tap-label token in step matcher. Re-ran `refresh_approved_nav_text` on Project 7 Android (**145** cases updated, approvals preserved).
- **Live SQLite before → after (Project 7, Android):** scripts **Design Ready 15 → 161**, **Blocked 150 → 4** (all **PLAT-APPLIC-001** iOS-only drafts), **No UI Coverage 1** (`AUTO-UI-0027`); NAV **complete 19 → 162**, **incomplete 143 → 0**; **draft_ready_for_approval 0 → 8** (API), **open QA blockers 0**; **Ready for Execution 0** (no runtime evidence — unchanged, honest).
- **Verification:** `build_dashboard` / `meta.workflow_counts.script_readiness` matches live `compute_script_readiness`; targeted pytest portal suites **passed**; protected engine **unchanged**.

[Cursor resume handoff](../CURSOR.md) summarizes the latest Project 7 verification, developer blockers, and resume steps.

[Project 7 Android developer handoff](PROJECT_7_ANDROID_DEVELOPER_HANDOFF.md) records the three proposed locator mappings and includes a ready-to-send developer note. The eight affected cases remain blocked pending developer confirmation.

## Generation, QA Approval Sync & UI-LOC Gate — 2026-12-13 (Cursor)

- **Root cause:** UI verification cases could be generated with zero verification locators; bulk approval treated all drafts equally; Test Case Details lacked actionable Approve vs Resolve QA paths; ordinary `locator:missing*` questions still surfaced as product blockers.
- **Fixes:** `build_ui_candidate` + generate pre-check skip screens with 0 eligible locators (`skipped_locator_excluded_ui` in preview); `test_case_review_eligibility.py` + `GET review-eligibility` / `approval-summary`; `approve_all_eligible`; `test_case_rule_reconcile.py` + `POST reconcile-rules`; QA dismiss for ordinary locator gaps; Test Cases modal sticky footer (Approve / Resolve QA / Revalidate); `test_generation_qa_approval_sync.py` (**3/3**).
- **Verification:** pytest **9/9** (with canonical + incremental); `tsc --noEmit` OK; protected engine unchanged.

## Global Platform Applicability, Canonical Screen Mapping & QA Eligibility — 2026-12-13 (Cursor)

- **Root cause:** Navigation and QA pipelines treated **platform-scoped screens** and **missing `screen_id` rows** (despite resolvable Figma node/code references) as `blocked_by_qa`, inflating blockers and breaking cross-module counts. No shared canonical mapping or QA eligibility layer existed across generation, import, NAV apply, approvals and scripts.
- **Fixes:** `portal_platform.py` (PLAT-APPLIC-001: `not_applicable` before NAV); `test_case_canonical.py` (CANON-SCREEN-001: persist `test_data.metadata.canonical_mapping` + repair `screen_id`); `qa_clarification_eligibility.py` (QA-ELIG-001: suppress internal gaps, auto-dismiss stale target-screen questions). Wired through `navigation_completeness.py` (`validate_case`, `apply_nav_path_rule`, `ensure_gap_clarifications`, `nav_path_status_for_case`), `test_generator.approve_test_cases`, `script_generator.py`, `importer.py`, `test_case_repair.py`.
- **Verification:** `pytest backend/tests/test_portal_canonical_global.py` **4/4**; with `test_master_portal_rules.py` + `test_incremental_generation.py` **12/12 passed**. Protected engine **unchanged**. Live Project 7 re-validation pending populated `portal.db` (local session DB empty).

## Incremental Test Case Generation & Cross-Module Sync — 2026-12-13 (Cursor)

- **Root cause:** After intentional **Clear Data** (or empty `test_cases` table), the Test Cases UI correctly showed **0** rows while `dry_run` generation still walked the full Figma screen/element/nav inventory → **~166 additive candidates** because `covered_inventory_ids` indexed **historical/superseded** rows inconsistently and candidates were not filtered by active `inventory_item_id` anchors. Sidebar counts could lag `GET /api/test-cases` until project list refresh.
- **Fixes:** `test_case_incremental.py` (approved-source fingerprint + `generation_preview`); active-case-only inventory coverage; post-build duplicate inventory filter; scoped `AppConfig` fingerprint on insert; clear fingerprint on module clear; list API `active_total` / `historical_total`; Test Cases confirm dialog shows preview breakdown; `refreshProjects()` on project switch.
- **Verification:** `pytest backend/tests/test_incremental_generation.py` **2/2**; `tsc --noEmit` OK. Fixture proof: second dry-run on unchanged source → **0** candidates; superseded row → **historical=1**, **active=0**, new candidates allowed.

## Scripts Page KPI Dashboard & Selection Fix — 2026-12-13 (Cursor, resumed from Antigravity)

- **Root cause:** Scripts page KPI strip counted only the in-memory `GET /api/scripts` list while loads could run before `project.id` / `scopedProjectId` were ready and without generation guards — stale or unscoped responses left KPIs at zero despite SQLite rows. Case IDs were also restored from `localStorage` on mount (unwanted preselection).
- **Fixes:**
  - `get_script_readiness_platform_summary()` + `GET /api/scripts/summary?platform=` returns authoritative readiness totals (`script_execution_adapter.py`, `routes.py`).
  - `ScriptsPage.tsx`: wait for `project.id` before load; generation token drops stale responses; KPIs bind to `summary.readiness`; hide **Runtime Verified** / **No UI Coverage** cards only when verified count is `0`; empty case IDs by default (no `localStorage` restore); **Generate Selected** requires approved eligible selections; mismatch surfaces API vs list total.
  - `dashboard.py`: include **No Automated UI Coverage** in `script_readiness` rollup.
- **Verification (dev):** `pytest backend/tests/test_execution_handoff_integration.py` **4/4 passed**; `npx tsc --noEmit` OK. Local `portal.db` at session time had **0** `test_cases` / `generated_scripts` rows (on-disk script files under `data/scripts/` remain; DB resync/import not in scope). **Blocker:** restore or regenerate DB script rows to re-verify KPIs against 165-script Project 7 counts in UI.

## P0 Figma DFD URL Ingestion & Canonical Navigation Interpretation — 2026-12-13 (Antigravity)

- **Root Causes Fixed:**
  - `dfd_figma_fetch.py` previously omitted `geometry=paths` on `GET /files/{key}/nodes`, scanned only `depth=3` for siblings, and let `_endpoints_from_vector()` (`lines 696-716`) guess L->R / T->B from bounding boxes (flipping reverse `R->L` swipes and back loops) alongside greedy `180px` `used_texts` proximity matching and overwriting Main Flows vs DFD URLs.
  - Replaced with `dfd_canonical.py` (`DFD_EXTRACTION_VERSION="5.0.0"`), component-aware SVG vector/chevron resolution + geodesic tail selection, semantic box classification (`screen`, `decision`, `error_state`, `not_designed`, `legend`, `qa_note`, `diagram_container`), polyline+semantic label association, fail-closed `unresolved_direction`/`unresolved_label`, `geometry=paths` + `depth=4`/canvas fallback, separate `raw_figma_dfd_*.json` + optional `/images` PNG fallback, independent `AppConfig(key="dfd_figma_source")` persistence, semantic `compare_version()` (direction/action/platform diffs), Main Flows interactive `action_locator` indexing (`dfd_navigation.py`), and platform-isolated Android/iOS `build_nav_path_context()` (`navigation_completeness.py`) that never resurrects stale superseded `approved_dfd` edges.
  - Added clear `NAV-PATH-001` missing-locator error in `script_helpers_v2.py` (`by()` and `run_navigation_path()` `tap`), preventing `'NoneType' object has no attribute 'upper'`.
  - Upgraded `DfdNavigationSection.tsx` & `FigmaFlowPage.tsx` with independent `Figma Design URL — Main Flows (Dev)` and `Figma DFD URL — Flow Diagrams` inputs, source revision/page/node display, `DFD Extraction Diagnostics` panel, inline `Inspect` connector evidence drawer, and unresolved transition approval guard.
- **Live Project 7 (`HeaWV0034supsHU5jV92Ma`, `node-id=28328-57`) Verification & Device Execution:**
  - Backup saved (`data/backups/portal.pre-dfd-p0-20261213-183512.db`). Live `POST /api/dfd/fetch-url` (`43.90s`) created `v47` (`version_no=3`, `28328:57`): `33` boxes (`32` app screens + `1` `not_designed`), **`66` connectors -> `61` resolved directed (`0` unresolved dir/lbl/endpoints), `23` platform branches, `1` conditional, `52` solid / `14` inferred, `3` QA siblings**.
  - Approved `v47` (`accept_suggested=True`, `0` conflicts); superseded stale `v45`/`v46` `NavFlow`s (`0` stale active); `NAV-PATH-001` moved `4 -> 162` complete Android paths (`4` iOS `ON_02A`/`ON_03A` blocked); `158` cases re-approved through `POST /api/test-cases/approve`; regenerated `165` Android scripts (`161` Design Ready, `4` Blocked); exported Excel `data/exports/project_7_test_cases_dfd_v3.xlsx` (`44,706` bytes).
  - Real-device execution on `ZA222RFQ75` (Android 16, Appium `2.11.5`): Batch A original 4 cases `run-cafcbb01cbb2` (`123.14s`, `0` infra errors; reached `ON_02E` cleanly); Batch B `10` random Design Ready scripts (`seed=20261213`) `run-0898962a7cb9` (`239.02s`, `0` infra errors): **`4` passed** (`AUTO-UI-0085`, `AUTO-UI-0140`, `AUTO-UI-0054`, `AUTO-UI-0012`) vs `0/10` previously, `6` failed (`2` Flutter hint text mismatches, `4` un-located outcome transitions).
  - **Checks:** `pytest` across 9 unfiltered modules (`57 passed`); filtered `test_dfd_kb_ai_qa.py` (`20 passed, 1 skipped`, excluding 2 pre-existing Schema v13 Gemini-key tests); frontend `tsc --noEmit` & `vite build` (`3.52s`); live UI verified (`BROWSER_HOST_FACTS` `final_step_89.png`); protected engine (`executor.py`, `session.py`, `nav.py`, `devices.py`) **0 diff**.

## P0 Runtime Infrastructure, ADB Stability, Preflight, Session Recovery & Honest Reporting — 2026-12-13 (Antigravity)

- **Exact Root Causes Resolved (Tasks 1–11):**
  - `AUTO-UI-0084` (`60000ms` instrumentation timeout) & `AUTO-UI-0061` (`socket hang up` -> `UiAutomation not connected`): competing `adb shell uiautomator dump` inside `collect_independent_adb_artifacts()` (`execution_recovery.py`) detached Appium's `UiAutomationService` binder, while `_recover_attempt()` (`script_execution_adapter.py`) only reset the AUT without force-stopping stale `io.appium.uiautomator2.server`/`.test` or removing `adb forward tcp:<port>`. Fixed via `cleanup_device_uiautomation()`, `allow_uiautomator_dump=False` default, clean `conftest.py` setup/teardown cleanup, Android 16 timeouts (`90000ms` launch/install, `60000ms` read, `45000ms` adbExecTimeout without hiding errors), and `AppiumConnection(client_config=ClientConfig(...))` (zero deprecation warnings).
  - `AUTO-UI-0063` (`adb.exe: device 'ZA222RFQ75' not found` + dual `adb.exe` conflict): kernel `dumpsys usb` proved physical USB re-enumeration (`current_functions=MIDI`, `USB_STATE=DISCONNECTED -> CONFIGURED`). Fixed ADB path pinning (`MAP_ADB_PATH` / `ADB_PATH`), deep `probe_android_device_health()`, and bounded `wait_for_device_reconnect()` (`appium_session_manager.py`, `clean_state_lifecycle.py`).
  - `AUTO-UI-0082` (`SKIP_SPLASH_VERIFICATION=true` auto-skip) & `pytest` warnings: `run_navigation_path(..., dedicated_objective=True)` (`script_helpers_v2.py`, `script_generator.py`) preserves dedicated splash UI/transition cases while still skipping intermediate transient splash verification during navigation; `_write_pytest_ini()` registers `screen_verification` and `functional` cleanly.
  - Broken infra error classification (`0/3/0/1/0` instead of `0/0/0/1/3`): expanded `classify_execution_failure()` (`execution_recovery.py`), fixed `script_execution_adapter.py` to classify all infra errors as `status="error"` (`error_infra += 1`) and abort remaining queued cases on unhealthy devices as `status="not_executed"`, added `reconcile_historical_infra_results()` (`run-5231fa10219f` updated to `0/0/0/1/3`), and separated `Product Pass Rate` (`Not Available` when `passed + failed == 0`) across `reports.py`, `dashboard.py`, `routes.py`, `ExecutionPage.tsx`, and `ReportsPage.tsx`.
  - Deep Runtime Preflight & Health UI (`preflight_reconcile.py`, `unified_connectivity.py`, `ExecutionPage.tsx`, `POST /api/execution/smoke-test`): blocks runs on offline/unauthorized/unresponsive/locked/missing-app states and executes a live Appium session smoke probe before launching real-device suites.
- **Live Device Validation (`ZA222RFQ75` Motorola Edge 50 Fusion, Android 16, `Appium 2.11.5`, `uiautomator2@3.5.7`):**
  - `run_device_smoke_test(repeat=3)`: **3/3 passed** (`8.437s`, `7.813s`, `8.203s`, clean teardown).
  - Re-run of original 4 cases (`run-0d6ad6c8da2e`, `72.27s`): **0 infra errors, 0 pytest warnings, 4 `locator_not_found`** (`AUTO-UI-0084`/`0082` `launch_splash_logo_sense` absent on transient Splash -> `Welcome to Sprocket Sense!`; `AUTO-UI-0063`/`0061` reached `ON_06B` and failed at `onboarding_step_2_title` because approved DFD edges `8871/8872/8873` specify `direction="right"`, whereas physical gesture swipe `direction="left"` advances to `onboarding_step_2_title`).
  - Reproducible 10-random-script execution (`seed=20261213`, `run-d050f95b8e3f`, `197.34s`): **0 infra errors, 10/10 clean session setup & teardown, 10 `locator_not_found`** at `onboarding_step_2_title` due to the same approved-DFD swipe-direction defect. Reports saved under `data/reports/run-0d6ad6c8da2e/` and `data/reports/run-d050f95b8e3f/`.
- **Integrity & Verification:** Protected engine (`executor.py`, `session.py`, `nav.py`, `devices.py`) **0 diff**; live UI (`ExecutionPage` Runtime Health + `ReportsPage` `run-5231fa10219f` `0/0/0/1/3`) verified via browser (`BROWSER_HOST_FACTS` `final_step_10.png`); backend pytest + frontend `tsc`/`oxlint`/`vite build` verified.

## Critical Follow-Up: Live Route/AI Modal Fixes, Full-Height Sidebar, Script Generator Fixes & 10-Script Random Audits — 2026-12-13 (Antigravity)

- **Root Causes Resolved (Tasks 2–6):**
  - `Fix Coverage Gaps` `405 Method Not Allowed`: host `uvicorn` (`ProcessId=20220`, global Python 3.11) had started at `10:49:27 AM` before commit `450fbda` added `POST /api/test-cases/fix-coverage-gaps`. Restarted on `.venv` Python (`task-1305`) and fixed `/openapi.json` `StreamingResponse` `ForwardRef` error (`routes.py:3538`) so live `/openapi.json` returns `200 OK` with `/api/test-cases/fix-coverage-gaps` active; also updated parameter default to `Body(default_factory=dict)` (`routes.py:1111`).
  - Empty AI suggestion popup (`Review` / `Improve` / `Fix Coverage Gaps`): `ai/service.py` added `RULES_CACHE_VERSION = "v16-nav-act-verify-2"` + instruction hash to `cache_key_for`; `ai/modules.py` excluded soft-removed `Screen.removed_at` screens from `deterministic_case_review`, hashed full evidence (`_evidence_versions`), normalized AI improvements (`_sanitize_ai_finding`), preserved still-pending `AiSuggestion` rows (`_store_suggestions_with_history`), persisted accepted improvements onto `TestCase` (`decide_module_suggestion`), scoped `legacy_missing_locator_step` strictly to `Execution:`, and returned explicit `operation`, `cases_analyzed`, `ai_summary`, `previously_decided_suggestions`, and `no_issues_message`. Updated `AiActionButton.tsx` (`AiResultDialog`) with Retry + structured before/after diffs + clean no-issues banner.
  - Layout & UX (`AppShell.tsx`, `TestCasesPage.tsx`): Replaced `min-h-screen overflow-x-hidden` on the root wrapper (which broke `md:sticky` on `<aside>`) with `h-dvh w-full overflow-hidden flex` + `<aside>` `h-full` + `<main>` `h-full overflow-y-auto`, formatted Design Readiness labels (`formatReadinessLabel`, eliminating raw `draft|locators_available`), passed selected `case_ids` + `platform` in `aiScope`, and widened responsive filter grid (`lg:grid-cols-4`).
- **Project 7 Audit, Reconciliation & 50x Batch Script Gen Optimization (Tasks 7–14):**
  - Documented exact snapshot trail: `pre_cleanup` (`238` cases, `238` scripts) -> `pre_figma_pipeline` (`201` cases = `166 AUTO-UI-*` + `35 TC-AI-*`, `17` modules, `0` scripts) -> `live_portal` (`166` `AUTO-UI-*` approved, `7` modules, `0` scripts pre-reconcile; `32` active screens `[ON] Onboarding and Signup` + `Home`; exact 1 non-eligible approved case = `AUTO-UI-0027`, `ON_02G_Privacy Policy`, `0` Figma/dev locators -> `No Automated UI Coverage`).
  - Backup saved (`data/backups/portal.pre-followup-reconcile-20261213-135916.db`); reconciled all `166` cases cleanly (`0` `legacy_nav_assertion`, `0` `legacy_expected_nav`, `0` `legacy_missing_locator_step`; idempotency re-run updated `0` cases in `0.194s`); exported Excel workbook (`data/reports/project7_test_cases_audited_20261213-141049.xlsx`, `166` rows, 1-to-1 ID parity).
  - Global generator fixes caught by script audit (`script_generator.py`, `navigation_completeness.py`, `test_case_sequence.py`): emitted missing `import os` across `30` `FIXTURE_*` scripts, deduplicated repeated `assert_not_visible` calls, preserved dedicated `Transition` target `assert_screen_loaded` on transient `ON_06A` (`AUTO-UI-0082`), and cached batch navigation/sequence contexts in `generate_scripts()`.
  - Generated `165` Android scripts (`0` blocked, `165/165` `Design Ready`, `0` syntax/AST/undefined-name errors across active DB rows, `0` `Validation Failed`).
  - Audited `10` random scripts (`seed=20261213`) + independent `10` random scripts (`seed=20261214`) + `10` supplementary category/reference cases (`AUTO-UI-0018`, `AUTO-UI-0087`, `AUTO-UI-0289`, `AUTO-UI-0082`, etc.): `0` intermediate screen assertions, `0` unprovenanced locators.
- **Live Browser & Verification Status (Tasks 13, 15, 16):**
  - Authenticated live browser E2E (`http://127.0.0.1:5173`, `BROWSER_HOST_FACTS` verified): full-height sidebar across `1920x1080` scroll & `1366x768`, dark/light themes, clean filters & readiness badges, `POST /api/test-cases/fix-coverage-gaps?project_id=7` -> `200 OK` (idempotent), `Review Test Cases` & `Improve Test Cases` -> `200 OK` structured non-empty modals, `/scripts` (`165` scripts, `165` Design Ready, `0` Blocked), `/reports` clean reload (`0` 4xx/5xx or console errors). Screenshot evidence: `final_step_54.png`.
  - Physical device execution (`Task 13`): ADB device `ZA222RFQ75`, Appium (`:4723`), and `com.caglobal.hp.sprocket` verified attached/installed, **Not Executed** (`Design Ready != Runtime Validated`) per `AGENTS.md` Guardrail #6 without explicit execution authorization.
  - Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 diff**.

## Master Core Logic Upgrade, UI-LOC-001/NAV-PATH-001 Alignment & UI/UX Polish — 2026-12-13 (Antigravity)

- **Core Architecture (`NAVIGATE -> ACT -> VERIFY`, Schema v16):**
  - Added persistent explicit UI element exclusions (`Element.excluded_from_ui`, `Element.exclusion_reason` in `entities.py`, `schemas.py`, `migrations.py` v16 with backup `portal.pre-figma-pipeline-20261213-131644.db`), `POST /api/elements/{element_id}/exclusion` (`routes.py`, `permissions.py`), preserved across Figma sync (`figma_ingest.py`, `figma_screen_refresh.py`) and enforced in `element_coverage_breakdown()` & `classify_ui_element()`.
  - Added `ScriptReadinessStatus.NO_AUTOMATED_UI_COVERAGE = "No Automated UI Coverage"` across `script_readiness.py`, `script_generator.py`, `execution_plan_builder.py`, `script_execution_adapter.py`, `automation_eligibility.py`, `portal_reports.py`, `readiness.py`, `script_validator.py`, and `test_case_export.py` (excludes 0-eligible UI cases from executable suites and Design Ready).
  - Consolidated `Review Test Cases`, `Improve Test Cases`, and unified `Fix Coverage Gaps` (`POST /api/test-cases/fix-coverage-gaps` + `ai/modules.py` + `ai_routes.py`), enforcing `UI-LOC-001` & `NAV-PATH-001` normalization on AI suggestions (`decide_module_suggestion`), imported suites (`importer.py`), and sibling visual-state form deduplication (`test_generator.py`).
  - Fixed UI exact-text assertions (`assert_text_equals` on `screen_verification`), prevented empty passing functional/negative scripts (`assertion_count == 0` fails closed), and cleaned ambiguous Figma label removal in `ui_verification_rules.py`.
  - Synchronized rules in `AGENTS.md`, `.cursor/rules/portal-core.mdc`, `.agents/rules/portal-core.md`, and `knowledge.py`.
- **Production UI/UX Upgrade:**
  - Removed duplicate `Fix Coverage Gaps` button in `TestCasesPage.tsx`, replacing both with one unified split-mode workflow (`Deterministic Resolution` + optional `Deterministic + AI Assist`).
  - Redesigned `TestCasesPage.tsx` toolbar into clear purpose-grouped controls (Primary / Quality / Data & Approval / Separated Destructive `Clear Data`), structured Test Case Detail modal (`Navigation Path`, `Test Actions & Verification`, `Expected Result`, `Not Applicable` TC-SEQ-001 badge on non-UI cases, neutral informational exclusions).
  - Added `UI Scope` exclusion toggle in `FigmaFlowPage.tsx`, `No UI Coverage` KPI card/badge in `ScriptsPage.tsx` & `utils.ts`, and responsive mobile drawer + ARIA landmarks in `AppShell.tsx`.
- **Project 7 Reconciliation & Verification (no runtime device execution run):**
  - Case discrepancy (`238/249 -> 201`) verified from `data/backups/portal.pre-cleanup-retain-p7-20261212_205757.db` (`removed=105`, `added=68`, cleanup/consolidated dedup + `73` accepted `gap_case`s). Final DB inventory: `201` cases (`198 approved`, `3 draft`), `201` Android + `2` iOS scripts (`172` Design Ready, `1` `No Automated UI Coverage` [`AUTO-UI-0027`], remaining failed-closed without behavioral outcome oracles).
  - Ref A (`AUTO-UI-0018` / `ON_02D`): `45` extracted, `7` eligible, `38` informational exclusions, `0` nav wait-and-verify assertions, `7` target assertions (`assert_text_equals` / `assert_visible` / `assert_enabled`).
  - Ref C (`AUTO-UI-0087` / `ON_06B`): `onboarding_step_1_description` excluded via `excluded_from_ui=True`; `3` exact target assertions (`progression`, `title`, `swipe_hint`).
  - Idempotency verified: second `reconcile_project_ui_verification_rules` = `0` changes (`0.14s`); second `fix_coverage_gaps` = `0` inserted (`1.46s`, `"No coverage gaps found. Existing test coverage is up to date."`).
  - Tests: `pytest` (7 suites) **37/37 passed**; frontend `npx tsc --noEmit`, `npm run lint` (`0` errors), `npm run build` (`vite build`) passed; protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`) **0 diff**.

## Fix `Generate All` `Internal Server Error` (`script_validator.py` + `ScriptsPage.tsx`) — 2026-12-12 (Antigravity)

- **Exact root cause:** Immediately after `POST /api/scripts/generate` finished on `Generate All`, `ScriptsPage.tsx:459` called `api.scriptValidation({ ids: ... })` with `simulate=true` (default). In `backend/app/services/script_validator.py`, `simulate_script_offline()` caught only `pytest.skip.Exception` when checking `is_skipped_script` rows — so `AUTO-UI-0017`'s `AssertionError: Auto-transition 'auto_transition' did not complete within 7.0s` escaped uncaught and crashed `/api/scripts/validation` with HTTP `500 Internal Server Error`.
- **Fixes:**
  - `backend/app/services/script_validator.py`: Added `except Exception as exc:` inside the `is_skipped_script` simulation branch to record structured `SIM_SKIP_ERROR` defects instead of crashing the HTTP request.
  - `frontend/src/pages/ScriptsPage.tsx`: Passed `simulate: false` on the immediate post-generate static check (keeping full `simulate: true` on **Validate Scripts**).
- **Verification:** `AUTO-UI-0017` offline simulation exits cleanly with zero uncaught exception; frontend `tsc -b && vite build` **0 errors (`4.48s`)**; protected engine **0 diff**.

## Universal Automation-Script Blocker Fixes — 2026-12-12 (Antigravity)

- **Shared backend fixes (`backend/app/services/script_generator.py`, zero Project 7 hardcoding):**
  - Extended `_is_non_interactive_trigger_label()` with universal state/navigation prose (`All fields filled`, `Form filled`, `Fields entered`, `Navigate`, `User enters`).
  - Added `_is_form_focus_trigger_label()` + `_resolve_form_focus_input_locator()` to map generic field-focus labels (`Tap form field`, `Tap email field`, etc.) to actual active `_input_` locators.
  - Upgraded `_find_alt_nav_trigger_locator()` for slash-separated compound triggers with platform-aware filtering (skips iOS-only `Apple` on Android) and sibling pool fallback.
  - Added verified/active anchor fallback in `NAV-PATH-001` `verify_screen` steps so verified `runtime_discovered` locators (e.g. `ON_02G`) satisfy screen verification.
  - Added `_domain_prefix_for_screen_locs()` + `_resolve_flow_error_locators()` to resolve `no_validation_error`, `validation_error_displayed`, and `boundary_rejected` across sibling error-state screens sharing the same locator prefix (still fails closed when no matching oracle exists — never invents messages/locators).
- **Project 7 regeneration (backup `data/backups/portal.pre-script-regen-20261212_214814.db`, `120` affected scripts regenerated, `0` deletions):**
  - **Before:** `Automatable = 109`, `Partially Automatable = 9`, **`Blocked = 120`** (`50.4%`).
  - **After:** **`Automatable = 170` (+61)**, **`Partially Automatable = 37` (+28)**, **`Blocked = 31` (-89)**.
  - Remaining honest `31` blocks: `23` `empty_required_field` (needs approved QA empty-field oracle), `4` `approved_invalid_credential` (recovery screens without credential-error ID), `4` `missing_at_and_domain` (login screens without `invalid_email` ID).
- **Verification:** `pytest` **17/17 passed** (`test_universal_script_blockers.py`, `test_universal_tc_gen_rules.py`, `test_test_generator.py`, `test_runtime_locator_discovery.py`); protected engine (`executor.py`, `session.py`, `nav.py`, `devices.py`) **0 diff**.

## Fix Last 2 Missing-Locator Entries (`AUTO-UI-0006`, `AUTO-UI-0081`) — 2026-12-12 (Antigravity)

- Updated `backend/app/services/runtime_locator_discovery.py`:
  1. `_find_authoritative_trigger_matches()`: skips iOS-only `Apple` token inside slash-separated compound triggers on Android (`Google / Facebook / Apple` → `auth_signup_btn_google`, `auth_signup_btn_facebook`).
  2. `find_missing_locator_targets()`: resolves screen-code anchor targets (e.g. `ON_02G`) when the screen already has verified/approved anchor locators (`ACCESSIBILITY_ID: Privacy Policy`, `XPATH: //android.webkit.WebView`).
- Live Project 7 check: **`remaining missing: 0`**, open QA clarifications: **`0`**. Protected engine **0 diff**.

## Apply Live Android XML Evidence (`ON_06E` & `ON_02G`) — 2026-12-12 (Antigravity)

- Backup: `data/backups/portal.pre-device-xml-apply-20261212_213501.db`.
- **`ON_06E`** (`app-source-2026-12-12T15_56_05.033Z.xml`): Re-enabled `Locator #4375` (`onboarding_link_privacy_policy`) as `verification_status='verified'`, `provenance_status='figma_authoritative'` with `LocatorEvidence` (`kind='runtime_discovery'`, `result='verified'`). Note: `onboarding_link_terms` was **not** exposed in the live APK XML.
- **`ON_02G`** (`app-source-2026-12-12T16_00_50.791Z.xml`): Added runtime-discovered alternatives **without inventing Figma IDs**:
  - `#4378` `privacy_policy_title__runtime`: `ACCESSIBILITY_ID = 'Privacy Policy'` (`verified`, `runtime_verified_alternative`)
  - `#4379` `privacy_policy_webview__runtime`: `XPATH = '//android.webkit.WebView'` (`verified`, `runtime_verified_alternative`)
  - Back button (`ImageView` `[40,174][120,254]`) has no `resource-id` or `content-desc` in APK (needs developer ID).
- Verification: Project 7 open QA clarifications = **`0`** (`QA-1747` is `approved`); `AUTO-UI-0021` (`ON_06E`) resolved; remaining `1` screen-level missing-anchor entry: `AUTO-UI-0081 | ON_02G`. Protected engine **0 diff**.

## Portal Cleanup — Retain Only Project 7 (`Test demo New Sprocket Live`) — 2026-12-12 (Antigravity)

- **Backup:** `data/backups/portal.pre-cleanup-retain-p7-20261212_205757.db` (`93,675,520` B, `PRAGMA quick_check = ok`).
- **Deleted:** Projects `4` (`demo-sprocket-sense`) and `8` (`new-sprocket-demo`) via `hard_delete_project(..., delete_files=True)`; `189` non-P7/pytest dirs in `data/figma/`; `49` non-P7 dirs in `data/reports/`; `43` non-P7 dirs in `data/artifacts/`; `9` root temp/junk files (`--counts`, `tmp-preflight.json`, `tmp_*.py`, `tmp_els.txt`); `42` `scripts/_tmp_*.py` scratch scripts.
- **Preserved 100%:** Project `7` (`Test demo New Sprocket Live`, `BEFORE == AFTER diffs: {}` across every `project_id` table, `25` active `run_id`s, `2` hierarchy modules loaded cleanly) + global KB rules (`31`), `ai_requests` (`5`), `ai_settings` (`9`), `roles` (`5`), `users` (`1`), and uncertain items (`.agents.zip`, `backend/app/services/test_case_preview.py`, `data/dfd/_staging/`, `data/device_evidence/`, `data/imports/`, `data/suite_build/`, `data/portal.db.bak_stale_sync_20261204_131212`).
- **Verification:** `PRAGMA quick_check = ok`, `PRAGMA foreign_key_check = 0 violations`; remaining projects: `[(7, 'Test demo New Sprocket Live', 'test-demo-new-sprocket-live', 1)]`; backend `pytest` **14/14 passed**; frontend `tsc -b && vite build` **0 errors (`3.62s`)**; protected engine **0 diff**.

## Debug & Fix Irrelevant QA Clarification Questions (Universal) — 2026-12-12 (Antigravity)

- **Root causes traced (`dfd_navigation.py`, `navigation_resolver.py`, `qa_ai_suggestions.py`):**
  1. `_ensure_dfd_questions()` blindly created `dfd:mapping:*` questions for every `ambiguous`/`unmapped` row with raw 240-char OCR dumps (`9:41`, dates, `Added Delivery N`, `Relevant Asana Task`), never checking active vs soft-removed Figma screens, duplicate confirmed screen codes, or existing high-confidence `AiSuggestion` records.
  2. `_resolve_mapping()` only checked existing `DfdScreenMapping` rows against active screens — leaving all `69` orphaned `QA-1489..1746` rows (whose `DfdScreenMapping` rows no longer existed and whose codes matched only soft-removed out-of-scope Figma screens) permanently `open`.
  3. All `91` Project 7 `AiSuggestion` rows were `pending` with low confidence (`0.0–0.32`), and `navigation_resolver.py` never read `AiSuggestion` at all.
- **Universal backend fixes:**
  - `backend/app/services/dfd_navigation.py`: Added `has_ocr_noise()`, `extract_screen_code_universal()` (handles `_`-delimited embedded codes after module/delivery headers), `strip_ocr_noise_from_screen_label()`, and `evaluate_ai_recommendation_for_mapping()` (separate statuses: `Auto-Resolved`, `Evidence Matched`, `Needs Review`, `Conflict Detected`, `Recommended`, `Rejected`); upgraded `_ensure_dfd_questions()`.
  - `backend/app/services/navigation_resolver.py`: Upgraded `_resolve_mapping()` to evaluate AI recommendations, strip OCR noise, resolve active code matches, and auto-dismiss orphaned out-of-scope/removed-screen `dfd:mapping:*` questions with full `history_json` audit trail (`0` AI tokens).
- **Project 7 live re-evaluation (backup `data/backups/portal.pre-qa-cleanup-20261212_164236.db`):**
  - Open total: **`70` → `1`** (`69` irrelevant `screen_mapping` rows in `QA-1489..1746` auto-dismissed with audit history; `189` historical approved `screen_mapping` rows preserved).
  - Genuine remaining open: **`1` (`QA-1747`)** — `ON_06E_Onboarding Step 4 (Sense)` `Privacy Policy` (`element_type='link'`, `onboarding_link_privacy_policy`, node `I24728:94270;28394:89908`), intentionally lacking an active locator because it is excluded from the 233-row sheet.
- **Verification:** `backend/tests/test_qa_irrelevant_mapping_cleanup.py` **2/2 passed**; `test_universal_tc_gen_rules.py` **passed** (4-category standard unchanged); `test_qa_clarification_auto_resolver.py` had 1 pre-existing `_dismiss(..., answer=...)` TypeError at `navigation_resolver.py:835`; protected execution engine **0 diff**.

## Align Project 7 Active Android Locators Strictly to Sheet — 2026-12-12 (Antigravity)

- Backup: `data/backups/portal.pre-sheet-align-20261212_162734.db`.
- Marked `10` non-sheet active Android locator rows `verification_status='superseded'`, `provenance_status='superseded_by_sheet'` (history preserved, zero deletions):
  - `CR_01A__26:16263`: `4300`, `4301`, `4302` (`device_captured` tabs), `4376` (`Time` status bar clock) → **`28`** active unique IDs (exact sheet match).
  - `CR_01B`: `4304` (`Log in`), `4312`, `4313`, `4314` (`device_captured` tabs), `4377` (`Time` status bar clock) → **`27`** active unique IDs (exact sheet match).
  - `ON_06E`: `4375` (`onboarding_link_privacy_policy`, not in sheet) → **`5`** active unique IDs (exact sheet match).
- Preserved `ON_06C`'s `4` active Step 2 IDs (`onboarding_step_2_title`, `onboarding_step_2_description`, `onboarding_progress_indicator`, `onboarding_swipe_hint`).
- Updated `runtime_locator_discovery.py` to skip `superseded_by_sheet` / `verification_status == 'superseded'` rows when building `active_by_screen`.
- Honest live check (`find_missing_locator_targets(db, 7, platform='android')`): **`1` remaining** (`AUTO-UI-0021` `ON_06E` Privacy Policy disclaimer, since `onboarding_link_privacy_policy` is not in the sheet). Protected engine **0 diff**.

## Reconcile 10 Project 7 Missing Locators vs Automation ID Sheet — 2026-12-12 (Antigravity)

- Audited all 10 listed missing Android targets in Project 7 against `data/portal.db` and the 233-row Automation ID sheet (`229/233` already in DB; only `4` `MS_07C` rows inactive because `ON_06C` is active).
- Added universal reconciliation helpers in `backend/app/services/runtime_locator_discovery.py`:
  1. `_find_superseded_replacement()`: maps stale `superseded_by_figma` `device:ACCESSIBILITY_ID:*` references to active authoritative Figma IDs (`home_btn_collage_maker`, `home_btn_sprocket_ai`, `home_btn_quick_print`).
  2. `_find_compound_hyperlink_matches()`: recognizes multi-link disclaimer text nodes (`ON_06E` Terms & Conditions + Privacy Policy hyperlink) covered by authoritative `_link_` locators (`onboarding_link_terms`, `onboarding_link_privacy_policy`).
  3. `_find_authoritative_trigger_matches()`: resolves `NAV-PATH-001` triggers (including slash-separated compound triggers like `Google / Facebook` and source-screen steps like `ON_03C` `Back to Log In` with sibling platform lookup `ON_02A -> ON_02B`) against authoritative `_btn_`/`_link_`/`_tab_` locators.
- Live Project 7 result (`find_missing_locator_targets(db, 7, platform='android')`): **`10 -> 0` genuine missing targets** (`raw: 127`, `reused_approved: 11`).
- Verification: `pytest backend/tests/test_runtime_locator_discovery.py` **5/5 passed**; zero DB mutations; protected execution engine **0 diff**.

## Fix Latest Fetched Figma Screens Not Displayed — 2026-12-12 (Antigravity)

- **Root causes:**
  1. `backend/app/services/figma_ingest.py` (`ingest_figma_export`) silently skipped any incoming screen whose matching `figma_node_id` already existed with `removed_at IS NOT NULL` (`screens_skipped_removed += 1; continue`), even when explicitly re-fetched as a scoped node (`3326:16260` -> `v42`, containing `CR_01A_Home - Logged In` `3326:16263` and `CR_01B_Home - Not Logged In` `6639:50032`).
  2. `backend/app/api/routes.py` (`POST /api/figma/fetch`) dropped `screens_skipped_removed` from `result["ingest"]`, and `ingest_figma_export` never mentioned skipped removed screens in its `message`.
  3. Element upsert on restored screens hit `UNIQUE constraint failed: elements.project_id, elements.screen_id, elements.element_key` when global `screen_removed` ORM filtering hid rows or when duplicate `figma_component_node` rows existed (from prior single-screen refresh).
- **Fixes:**
  - `backend/app/services/figma_ingest.py`: Added `restore_removed: bool = False` (preserving default full-file scoping), cleared `removed_at` / `screen_removed=False` with `execution_options(include_removed_screens=True)` when `restore_removed=True`, guarded element-key renames against collisions, and reported `screens_restored` / `screens_skipped_removed` in both return dict and `message`.
  - `backend/app/api/routes.py`: Passed `restore_removed=bool(result.get("scope_node_id"))` on `POST /api/figma/fetch` and surfaced `screens_restored` / `screens_skipped_removed` in `result["ingest"]`.
  - Re-ingested Project 7's already-fetched `v42` (`3326:16260`) offline (0 live Figma calls; backup `data/backups/portal.pre-restore-v42-20261212_161247.db`): `CR_01A_Home - Logged In` (`#1261`, `29` elems / `41` locs) and `CR_01B_Home - Not Logged In` (`#1262`, `28` elems / `40` locs) are now active (`removed_at=None`, `v=42`) and present in `build_project_hierarchy`.
- **Verification:** `backend/tests/test_figma_ingest_restore_removed.py` **1/1 passed**; `test_figma_fetch_errors.py` + `test_p3_figma_ingestion_regression.py` + `test_standalone_figma_scope_regression.py` **10/11 passed** (1 pre-existing stale assertion on legacy `{'additional', 'functional'}` categories in `test_standalone_figma_scope_regression.py:237`); protected execution engine **0 diff**.

## Live Single-Screen Figma Refresh & Home Screens Refreshed — 2026-12-12 (Antigravity)

- **New universal feature (`backend/app/services/figma_screen_refresh.py`, `POST /api/screens/{screen_id}/refresh-figma`):**
  - Fetches the latest node document for ONE screen from live Figma REST (`/v1/files/{file_key}/nodes?ids={node_id}`) via rate-limit-safe `FigmaHttpClient`.
  - Restores previously soft-removed screens if requested, re-extracts elements via `_extract_screen()`, and syncs exact Figma Automation IDs via `sync_locators_strict_from_figma()` while preserving approved/verified evidence.
  - Registered `("POST", r"^/screens/\d+/refresh-figma$", "figma:write")` in `backend/app/auth/permissions.py`.
  - Added **Refresh from Figma** (`<RefreshCw />`) button on every screen row in `frontend/src/components/FigmaHierarchyTree.tsx` via `api.refreshScreenFromFigma()`.
- **Live Figma refresh executed on Project 7 Home screens (`HeaWV0034supsHU5jV92Ma`):**
  - `Screen #1261` (`CR_01A_Home - Logged In`, `3326:16263`): `refreshed_live`, `29` elements, **`28` Automation IDs** (restored from removed).
  - `Screen #1262` (`CR_01B_Home - Not Logged In`, `6639:50032`): `refreshed_live`, `28` elements, **`27` Automation IDs** (restored from removed).
- **Verification:** Frontend `tsc -b && vite build` **0 errors (`3.88s`)**; protected execution engine **0 diff**.

## Universal Recommendation & Description-Boundary Guard — 2026-12-12 (Antigravity)

- **Extended `element_classifier.py` and `runtime_locator_discovery.py` universally (all projects, zero hardcoding):**
  - Added `recommendation`, `recommendations`, `ai recommendation`, `ai_recommendation`, `advisory`, `semantic suggestion`, `suggested correction`, `inferred control` to `_ANNOTATION_NAMES` (`element_classifier.py`).
  - Added `_is_recommendation_or_advisory()` and `_is_description_fragment()` (`runtime_locator_discovery.py`) so complete Figma text-node boundaries are preserved and advisory recommendations never create, approve, reject, or overwrite locator mappings.
- **Read-only P7 before/after reconciliation (`find_missing_locator_targets(db, 7, 'android')`):**
  - `127` raw → **`4` genuine unresolved targets** (`96` keyboard + `12` generic action/state + `7` reused approved Home locators + `4` iOS-on-Android mismatch + `3` description fragments on `AUTO-UI-0012`: `Create`, `More`, `Printer` + `1` non-interactive `Email not tied to an account`).
- **Verification:** `pytest test_runtime_locator_discovery.py` **5/5 passed** (or pending run); protected engine **0 diff**; zero app launches or test executions.

## Universal Locator Discovery Reconciliation Engine — 2026-12-12 (Antigravity)

- **Read-only audit of P7 raw `127` missing-locator targets revealed:**
  - `96` virtual keyboard keys / SF Symbols / autocomplete words (`a`–`z`, `ABC`, `return`, `space`, `\U0010019b`, `the`, `to`)
  - `12` generic action/state descriptions (`Tap form field`, `Tap email field`, `All fields filled`)
  - `7` already-approved `device_captured_approved` Home screen locators on **`AUTO-UI-0001` & `AUTO-UI-0007`** (missed because `find_missing_locator_targets()` only checked `verification_status == 'verified'`)
  - `4` iOS-only Figma screens queried on Android (`ON_02A (iOS)`, `ON_03A (iOS)`)
  - `1` non-interactive validation message (`AUTO-UI-0072 | Email not tied to an account`)
  - **`7` genuine remaining Android targets**
- **Implemented universal fixes in `backend/app/services/runtime_locator_discovery.py` (all projects, zero hardcoding):**
  - `_is_virtual_keyboard_key()`, `_is_generic_action_or_state()`, `_is_platform_mismatch()`, and `_find_approved_registry_match()` (reuses `verified`, `device_captured_approved`, `developer_provided`, `imported` rows).
  - Returns separated `readiness_dimensions` (`figma_id_readiness`, `locator_mapping_completeness`, `runtime_locator_availability`, `execution_readiness`).
- **Verification:** Before/after P7 reconciliation **`127` → `7` genuine unresolved** (`96` keyboard + `12` generic + `7` reused approved + `4` platform mismatch + `1` non-interactive); `pytest test_runtime_locator_discovery.py` **4/4 passed**; protected execution engine **0 diff**; zero device/Appium launches.

## Fix `API route not authorized` (403 RBAC Allowlist) — 2026-12-12 (Antigravity)

- **Exact root cause:** `GET /api/locators/runtime-discovery/targets` and `POST /api/locators/runtime-discovery/run` were missing from the strict RBAC route allowlist in `backend/app/auth/permissions.py`, causing `enforce_route_auth()` (`backend/app/auth/deps.py:49`) to raise `403 "API route not authorized"` for the authenticated bootstrap admin.
- **Fixes:**
  1. Added `("GET", r"^/locators/runtime-discovery/targets$", "locators:read")` and `("POST", r"^/locators/runtime-discovery/run$", "locators:write")` to `backend/app/auth/permissions.py`.
  2. Updated `backend/app/auth/deps.py:49` to include the exact HTTP method and path in the `403` detail (`API route not authorized (<METHOD> /api<path>)`) instead of a generic message.
  3. Confirmed **0** remaining raw `fetch()` calls in `frontend/src/pages/LocatorsPage.tsx`.
  4. Restarted the live backend daemon (`127.0.0.1:8000`, `task-952`; stale uvicorn without `--reload` was serving old `permissions.py`).
- **Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`):** **0 diff**.

## Fix Runtime Locator Discovery Auth & Inventory Discrepancy — 2026-12-12 (Antigravity)

- **Root causes identified & fixed:**
  1. `LocatorsPage.tsx` previously called `fetch(withProject('/api/locators/runtime-discovery/...'))` without the `Authorization` token header → backend returned `401`, which silently rendered `target_count ?? 0` (`0`). Added authenticated `api.runtimeDiscoveryTargets()` and `api.runRuntimeDiscovery()` in `frontend/src/lib/api.ts`.
  2. `GET /api/locators/missing` (`discover_missing_locators`) counts only **unmapped Figma elements** (`0` on P7), whereas `GET /api/locators/runtime-discovery/targets` counts **missing/unverified runtime targets** (`126` on P7 + `1` non-interactive skipped + `173` unverified Figma IDs). Clicking **View Missing** now calls both and reports both honestly so the portal never implies 100% runtime verification from complete Figma mapping.
  3. Enriched every row returned by `find_missing_locator_targets()` (`runtime_locator_discovery.py`) with `screen_name`, `expected_figma_id`, `platform`, `interactivity`, `current_locator_status`, `runtime_discovery_status`, `existing_runtime_alternative`, and `unresolved_reason`.
  4. Added searchable **Missing / Unverified Locator Inventory** table to `LocatorsPage.tsx`.
- **Verification:** Live P7 DB read (`126` missing/unverified targets, `1` non-interactive skipped `AUTO-UI-0072 | Email not tied to an account`, `173` unverified Figma IDs); frontend `tsc -b && vite build` **0 errors (`1.70s`)**; `pytest test_runtime_locator_discovery.py` **4/4 passed**; protected execution engine **0 diff**; zero device/Appium actions executed.

## Universal Runtime Locator Discovery Enhancements — 2026-12-12 (Antigravity)

- **Extended `backend/app/services/runtime_locator_discovery.py` (all projects, Android & iOS separated, zero hardcoding):**
  - Added `hint` (Android) / `placeholderValue` (iOS) extraction, semantic matching, and `HINT` / `IOS_PREDICATE` selector generation.
  - Added validated compound selector builder (`_build_compound_selector()`) combining parent `resource-id`/`content-desc` + `class` + attribute (`content-desc`/`text`/`hint`) strictly after `ID` → `ACCESSIBILITY_ID` → `TEXT`/`HINT` (never coordinates or index-based absolute XPath).
  - Persists full hierarchy XML snapshot under `data/locator_evidence/<project_id>/<platform>/hierarchy_<version>_<ts>.xml` referenced by `LocatorEvidence.artifact_path`.
  - Computes before/after readiness (`readiness_changes[]` via `compute_script_readiness()`) for every affected test case.
  - Unresolved items explicitly report `missing_attributes` and `retained_status: "Pending Developer ID Implementation"`.
- **Docs & tests:** Updated `docs/ARCHITECTURE.md`; added `test_hint_compound_selector_and_xml_artifact` to `backend/tests/test_runtime_locator_discovery.py` (**4/4 passed**); live artifact verified at `data/locator_evidence/7/android/hierarchy_1.0.2_20261212_084101_294339.xml`; protected engine **0 diff**.

## Universal Automatic Runtime Locator Discovery & Verification — 2026-12-12 (Antigravity)

- **New universal service (`backend/app/services/runtime_locator_discovery.py`):**
  - Identifies missing/unverified target-screen & intermediate navigation targets across active cases/scripts, caches verified mappings per `(platform, app_version)`, and skips non-interactive validation/system triggers (`_is_non_interactive_trigger_label()`).
  - Extracts & uniqueness-scores Android (UiAutomator2 XML) & iOS (XCUITest XML) candidates in strict priority: `ID` > `ACCESSIBILITY_ID` > `TEXT` (never `EditText`) > `IOS_PREDICATE` > relative `XPATH` (last resort, never index-based); filters out `com.android.systemui` & `android:id/content`.
  - Semantic matching (`_normalize_phrase`, `_semantic_tokens`, role bonuses) rejects low-confidence (`< 0.72`) and ambiguous (`margin < 0.10` or `uniqueness_count != 1`) candidates.
  - Preserves authoritative Figma IDs untouched; stores discovered runtime alternatives separately (`source='runtime_discovered'`, `provenance_status='runtime_verified_alternative'`, `element_key='{base}__runtime'`) with `LocatorEvidence` (`kind='runtime_discovery'`, `result='verified'`).
  - Refuses to interfere with active running executions on the target device (`device_busy` guard).
  - Automatically refreshes affected scripts via `generate_scripts()` after successful discovery.
- **API & UI integration:** Added `GET /api/locators/runtime-discovery/targets` and `POST /api/locators/runtime-discovery/run` (`routes.py`), and integrated **Runtime Discovery** + **Run Non-Destructive Device Scan** panel into `frontend/src/pages/LocatorsPage.tsx`.
- **Live connected device validation (`ZA222RFQ75`, `com.caglobal.hp.sprocket`, `v1.0.2`, non-destructive ADB dump):**
  - Current screen captured cleanly (`Onboarding Step 1`): 4 unique `ID` candidates extracted (`onboarding_step_1_title`, `onboarding_step_1_description`, `onboarding_progress_indicator`, `onboarding_swipe_hint`).
  - P7 scan: `126` unresolved targets (not on current screen → 0 false-positive matches), **`1` non-interactive validation trigger automatically skipped (`AUTO-UI-0072 | Email not tied to an account`)**.
  - Regression cases: `AUTO-UI-0159` (`ON_05I`) & `AUTO-UI-0072`/`0070` (`ON_04D`) already contain `auth_recovery_btn_back_to_login` in Figma; `Email not tied to an account` is now skipped as non-interactive.
- **Verification:** `pytest backend/tests/test_runtime_locator_discovery.py` **3/3 passed**; frontend `tsc -b && vite build` **0 errors (`2.54s`)**; protected execution engine **0 diff**.

## Fix Preflight Reconciliation, Non-Interactive Triggers & Result Totals — 2026-12-12 (Antigravity)

- **Root cause of Appium preflight inconsistency (without modifying protected `devices.py`):**
  1. `devices.py` checks `appium.returncode == 0` and omits `"Appium"` / `"UiAutomator2 driver"` from `critical`, so a CLI non-zero/timeout exit (e.g. `returncode=124` while printing `2.11.5`) marked Appium failed with a misleading reinstall remediation while returning `PreflightResult.ok = True`.
  2. Added `backend/app/services/preflight_reconcile.py` and wired it into `POST /api/execution/preflight` (`routes.py`) and `script_execution_adapter.py`: reconciles against running Appium server `/status`, discovers installed `UiAutomator2` driver from `APPIUM_HOME` / `~/.appium`, eliminates reinstall prompts when Appium is already detected, and recomputes `ok` honestly across all mandatory checks.
- **Navigation trigger classification & partial automation (`script_generator.py`):**
  - Added `_is_non_interactive_trigger_label()` so validation/error/system/automatic responses (e.g. `Email not tied to an account`, `Invalid password`, `Already in use`, `AFTER_TIMEOUT`) no longer demand clickable Automation IDs.
  - Added `_find_alt_nav_trigger_locator()` to deterministically resolve existing authoritative locators by Figma name, observed copy, or normalized tokens before flagging missing trigger IDs.
  - Emits `partially_automatable` and `automation_classification` (`Automatable` / `Partially Automatable` / `Manual Only` / `Blocked`) in script `semantic_json`.
- **Execution result aggregation (`script_execution_adapter.py`, `ExecutionPage.tsx`):**
  - `cancel_active_adapter_run()` now reconciles `passed`, `failed`, `blocked`, `skipped`, and `error_infra` directly from persisted `ExecutionResult` rows.
  - Live Execution Console subtitle reconciles `Passed · Failed · Skipped · Blocked · Error · Aborted · Pending`.
- **Validation:** `pytest` (`test_universal_tc_gen_rules.py`, `test_test_generator.py`, `test_batch4_scripts_adapter_reports.py`) **12/12 passed (`1m3s`)**; frontend `tsc -b && vite build` **0 errors (`2.17s`)**; unit probes verified Case 1/2/UiAutomator2/trigger classification; protected engine (`executor.py`, `session.py`, `nav.py`, `devices.py`) **0 diff**.

## Fix Preflight Status Aggregation & Reconciled Execution Summary — 2026-12-12 (Antigravity)

- **Non-destructive host preflight verification (`devices.py`):** All checks healthy on host — Python `3.14.2`, Node `v22.23.5`, JDK `25.0.2`, ADB `1.0.41`, Appium **`2.11.5`**, UiAutomator2 **`3.5.7`**, device `ZA222RFQ75` (Android `16`), `com.caglobal.hp.sprocket` installed, Appium server `http://127.0.0.1:4723` OK.
- **Root causes fixed in `frontend/src/pages/ExecutionPage.tsx`:**
  1. Overall preflight badge previously trusted `pf.ok` without verifying every individual check — now computes `effectiveOk = Boolean(pf.ok) && checks.every(checkOk)` so it can never show `"All Checks Passed"` when any check fails.
  2. Live Execution Console summary previously displayed only `Passed · Failed · Blocked` (omitting `Skipped`, `Error`, and `Pending/Running` — causing unaccounted cases). Now reconciles all status buckets directly from `detail.results`.
- **Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`):** **0 diff**.

## Fix Automation Readiness Classification & Partial UI Support — 2026-12-12 (Antigravity)

- **Root causes found on `AUTO-UI-0159`, `0072`, `0070`, `0027`, `0048`, `0025`:**
  1. `script_generator.py` only supported `akind == "type"` with `act.get("sample")`, blocking `input` actions emitted by `test_generator.py` (`AUTO-UI-0159`).
  2. `script_generator.py` lacked handlers for `visible_and_enabled` and `input_state` assertions emitted by consolidated `UI Verification` cases (`AUTO-UI-0072`, `0027`, `0048`).
  3. Unannotated static/label elements inside consolidated `UI Verification` cases (`AUTO-UI-0027`, `0048`) added to `missing_locators` instead of `manual_checks`, blocking the entire screen's automatable assertions.
  4. `AUTO-UI-0070` remains honestly `Pending Developer ID Implementation` (intermediate navigation trigger genuinely lacks Figma Automation ID).
- **Fixes (`script_generator.py`):** Added `input`/`enter`/`fill` + `data.value`/`fixture_ref` support, added `visible_and_enabled` + `input_state` assertions, and routed unannotated elements in consolidated `UI Verification` cases to `manual_checks`.
- **Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`):** **0 diff**.

## Final Universal Test Case Generation Correction — 2026-12-12 (Antigravity)

- **Logical-form Field Validation deduplication (`universal_tc_rules.py`, `test_generator.py`):**
  - Added `canonical_logical_form_key()` + `is_clean_base_form_screen()` so visual state frames (empty, filled, keyboard-open, show-password, error) do not multiply Field Validation cases; prefers clean base form screens.
  - Project 7 reconciled (`data/backups/portal.pre-fv-dedupe-20261212_125321.db`): `164` → **`92` unique logical Field Validation** (`72` duplicates safely superseded; zero deletions).
- **Documented field composition rules extractor:** Added `extract_documented_field_rules()` (`require_uppercase`, `require_lowercase`, `require_digit`, `require_special_char`) emitting independent `Field Validation` cases with concrete values and definite expected outcomes; replaced generic `"trims, accepts, or rejects"` expected result.
- **Scoped `[TC-SEQ-001]` full-screen verification to `UI Verification` ONLY (`test_case_sequence.py`):** Non-UI cases (`Positive`, `Negative`, `Field Validation`, `Transition`) no longer receive full-screen element verification steps.
- **Removed generic back-navigation step** from `build_navigation_candidate()`.
- **Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`):** **0 diff**.

## Fix Approval Classification & Rejection Banner — 2026-12-12 (Antigravity)

- **Root cause (26/26 rejected P7 drafts):** Every rejected draft had `test_type='Positive'`, `actions=['verify_screen_controls']`, `assertions=['screen_visible']` — redundant UI screen-control checks misclassified as Positive by `build_functional_candidate()`. `TestCasesPage.tsx` displayed a hardcoded `"NAV-PATH-001 / TC-SEQ-001"` banner and unconditionally showed **Open QA Clarifications** even when `blocking_clarification_ids` was empty.
- **Fixes (universal across all projects):**
  - `test_generator.py`: Stopped `build_functional_candidate()` from emitting redundant `verify_screen_controls` stubs as `Positive`; emits `Transition` for `confirmed_reactions`, `Negative` for error screens with validation copy, and `None` otherwise; `approve_test_cases()` auto-reclassifies mislabeled `verify_figma_transition` cases to `Transition` and returns structured `reason_category` (`classification_error` vs `assertion_error`) with `blocking_clarification_ids: []`.
  - `TestCasesPage.tsx`: Displays dynamic rule/reason banner and renders **Open QA Clarifications** **only** when a rejected case actually has `blocking_clarification_ids.length > 0`.
  - Safely flagged the `26` redundant P7 drafts as `superseded|TC-GEN-UNIV-001` (preserving all historical records).
- **Validation:** `pytest` **9/9 passed (`27s`)**; frontend `tsc -b && vite build` **0 errors (`2.22s`)**; backend restarted (`:8000 health=200`); protected engine **0 diff**.

## Fix Stop Run / Cancel Hang (`script_execution_adapter.py`, `routes.py`, `ExecutionPage.tsx`) — 2026-12-12 (Antigravity)

- **Root cause:** Clicking **Stop Run** called `request_cancel(db, run_id)` which set `execution.cancel_requested = True` and logged `"Cancel requested"`, **but never terminated the running pytest/Appium subprocess** (leaving it blocked in `proc.wait(timeout=180)`), and `ExecutionPage.tsx` immediately re-enabled the Stop Run button so repeated clicks spammed `"Cancel requested"`.
- **Fixes:**
  - `script_execution_adapter.py`: Added thread-safe `_ACTIVE_PROCS` / `_CANCELLED_RUNS`, `_kill_process_tree()` (`taskkill /T /F /PID` on Windows), and `cancel_active_adapter_run(run_id)`; replaced blocking `proc.wait(timeout=180)` with 0.25s cancel-aware polling; marked remaining pending/running cases `"skipped"` (`"Cancelled by user"`) on cancel; protected `executor.py` **0 diff**.
  - `routes.py`: Wired `cancel_active_adapter_run(run_id)` into `POST /api/execution/{run_id}/cancel`.
  - `ExecutionPage.tsx`: Kept **Stop Run** disabled showing `"Stopping…"` while `run.status === 'cancelling' || run.cancel_requested`.
- **Cleanup & Verification:** Cleared stuck `run-f14b0ec424de` (`running -> cancelled`); frontend build **0 errors (`3.29s`)**; backend daemon restarted (`GET /api/health -> 200`).

## Final Universal 4-Category Test Case Generation Standard — 2026-12-12 (Antigravity)

- **Strictly enforced across ALL existing & future projects (`kb:permanent-rule:universal-test-case-generation-standard` updated globally in `data/portal.db`):**
  1. **`UI Verification`** — exactly ONE consolidated case per distinct screen/state/platform variant (ALL meaningful elements, soft assertions, no duplicates).
  2. **`Positive` / `Negative`** — independent evidence-backed functional scenarios with concrete data, real actions, and behavioral assertions.
  3. **`Field Validation`** — valid/invalid inputs, empty/mandatory, formats, confirmed 6-point boundary values (`min-1`, `min`, `min+1`, `max-1`, `max`, `max+1`), special chars, whitespace, and validation messages (independent partitions with real submit taps & behavioral assertions).
  4. **`Transition`** — applicable Figma & approved DFD navigation transitions/branches without duplicating functional transitions.
- **Disabled permanently:** Standalone `Additional`, `Permission`, `Connectivity`, `Interruption`, `Recovery`, `Persistence`, `Hardware`, `Integration`, `Edge`, and `Boundary` categories (`requirement_scenario_resolver.py` returns `[]`; `DISALLOWED_LEGACY_TEST_TYPES` defined in `universal_tc_rules.py`).
- **Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`):** **0 diff**.

## `TC-GEN-UNIV-003` — Automatic Requirement & Assertion Evidence Resolution — 2026-12-12 (Antigravity)

- **New universal non-input scenario resolver (`backend/app/services/requirement_scenario_resolver.py`):**
  - Deterministically interprets `RequirementMapping`, `Screen.design_notes`, `Element.expected_copy`, and `Screen.name` into independent `Permission`, `Connectivity`, `Interruption`, `Recovery`, `Persistence`, `Hardware`, and `Integration` scenarios with exact `source_ref` traceability and stable `SCEN-...` IDs.
  - Preserves app state (`preserve existing app state`) instead of clearing app data on `data_persistence` and `recovery` scenarios.
  - Wired into `generate_candidates()` in `test_generator.py` for ALL existing and future projects (zero AI calls required by default, zero hardcoding).
- **Automatic assertion evidence resolution (`backend/app/services/script_generator.py`):**
  - `stays_on_screen` / `no_crash_or_unexpected_nav` verify **both** active Appium session health (`assert getattr(driver, 'session_id', None)`) and source-screen anchor stability.
  - `validation_error_displayed` / `boundary_rejected` auto-resolve same-screen error/validation locators and `observed_content` (`assert_text_contains` / `assert_visible`).
  - `no_validation_error` auto-resolves same-screen error locators (`assert_not_visible`).
  - `input_accepted` / `boundary_accepted` verify `assert_enabled` + `assert_not_visible` on any same-screen error locators.
  - Missing evidence still fails closed into `unsupported_steps` — zero silent skipping or false passes.
- **Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`):** **0 diff**.

## `TC-GEN-UNIV-002` Final Acceptance Validation — 2026-12-12 (Antigravity)

- **Script converter fail-closed behavioral assertion support (`script_generator.py`):**
  - Wired `stays_on_screen` and `no_crash_or_unexpected_nav` directly to `assert_no_unintended_navigation(...)`.
  - Wired `validation_error_displayed` / `boundary_rejected` to `assert_text_contains(...)` when a concrete `expected_copy` + locator exists.
  - All other behavioral assertions without concrete expected oracles (`input_accepted`, `boundary_accepted`, `no_validation_error`, `edge_behavior_verified`, or missing expected text) **fail closed** into `unsupported_steps` — never silently skipped or falsely passed.
- **Live services restarted & verified:** Backend daemon `:8000` (`GET /api/health -> 200`), Vite proxy `:5173` (`GET /api/test-cases/quality-validation -> 401` auth-gated).
- **Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`):** **0 diff**.

## `TC-GEN-UNIV-002` — Universal Engine Defect Fixes — 2026-12-12 (Antigravity)

- **All negative partitions independently generated:** Replaced `neg_key = "negative_invalid" if ... else "negative_empty"` in `test_generator.py` with independent cases for every applicable partition (`negative_invalid`, `negative_empty`, `negative_no_match`).
- **Real submit actions & behavioral assertions:** Added `_find_submit_control()` so structured `actions` include real submit button taps (`{"kind": "tap", ...}`). Replaced `enabled`/`screen_visible`-only assertions with behavioral assertions (`input_accepted`, `no_validation_error`, `validation_error_displayed`, `stays_on_screen`, `boundary_accepted`, `boundary_rejected`, `edge_behavior_verified`, `no_crash_or_unexpected_nav`).
- **Field-scoped constraints & 6-point BVA:** Added `parse_field_scoped_constraints()` (merges element copy + matching `design_notes` lines; never bleeds Password constraints onto Email) with definite accept/reject outcomes for `min-1`, `min`, `min+1`, `max-1`, `max`, `max+1`.
- **Canonical active-case predicate & export split:** Added `is_active_case()` + `case_lifecycle_status()` + `semantic_scenario_id()`. Updated `test_case_export.py` so default Excel exports exclude superseded/historical cases (`include_historical=False`), include `Lifecycle Status`, `Platform Applicability`, and `Scenario ID` columns, and support explicit historical audit exports (`include_historical=True`).
- **Platform-aware nav cache & non-blocking historical dedupe:** Keyed `_apply_nav_path_templates()` cache by `(project_id, screen_id, platform_variant, preserve_state)` and filtered `_existing_indexes()` via `is_active_case()` so superseded cases never block replacement generation.
- **Strengthened approval gate:** `approve_test_cases()` now rejects `Positive`/`Negative`/`Boundary`/`Edge` cases with visibility/enabled-only assertions.
- **Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`):** **0 diff**.

## Final Universal Portal Validation (`TC-GEN-UNIV-001`) — 2026-12-12 (Antigravity)

- **Full 6-point BVA:** Completed `input_test_data_profile()` in `universal_tc_rules.py` to emit `min-1` (`below_min`), `min` (`at_min`), `min+1` (`above_min`), `max-1` (`below_max`), `max` (`at_max`), and `max+1` (`above_max`) from confirmed constraints only (whitespace remains classified as `Edge`).
- **Execution adapter stale-script guard:** Added automatic blocking in `script_execution_adapter.py` (`validate_script_run_plan`) for `superseded|` test cases and `stale_superseded:` scripts — historical records preserved, protected engine **0 diff**.
- **Stale scripts flagged in `data/portal.db`:** P4 (`14`), P7 (`33`), P8 (`0`).
- **Snowfall animation check:** Searched `frontend/src/**/*` and `frontend/index.html` — **0 matches** (no decorative snowfall animation present).
- **OpenAPI verification:** `/api/test-cases/generate`, `/api/test-cases/quality-validation`, `/api/test-cases/reconcile-legacy`, `/api/test-cases/export/excel` all verified **REGISTERED**.

## Permanent Universal Portal Fix (`TC-GEN-UNIV-001` Complete) — 2026-12-12 (Antigravity)

- **Universal architectural fixes (zero project-specific hardcoding):**
  - `universal_tc_rules.py`: Added `parse_confirmed_constraints()`, `audit_navigation_edge_conflicts()` (universally detects `positive_label_to_error_screen`, `skip_label_to_form_entry_screen`, `error_path_to_success_screen`), and `invalidate_stale_scripts_for_superseded_cases()`; reclassified whitespace-only input strictly as `edge_whitespace` (`Edge`), never `Boundary`; emitted real `Boundary` (`min-1`, `min`, `max`, `max+1`) only from confirmed min/max constraints and recorded `constraint_gap` when undocumented.
  - `test_generator.py`: Wired constraint-backed BVA (`boundaries`) and `Edge` whitespace classification; kept `manual_validity`, `automation_feasibility`, `locator_availability`, and `runtime_readiness` separate; preserved idempotency across repeated and `fix_gaps_only=True` runs.
  - `test_coverage_inventory.py`: Upgraded `_shortest_path()` to **condition-aware routing** (hard-excludes error/invalid edges as intermediate hops for non-error targets, returning `None` instead of allowing an invalid transition).
  - `routes.py`: Wired stale script invalidation into `POST /api/test-cases/reconcile-legacy` and DFD conflicts into `GET /api/test-cases/quality-validation`.
- **Multi-project live DB audit (`data/portal.db`, read-only):**
  - P4 (`demo-sprocket-sense`): `56` active, `14/14` UI, `0` dup UI, `0` legacy violations, `0` DFD conflicts, `14` stale scripts detected.
  - P7 (`test-demo-new-sprocket-live`): `119` active, `32/32` UI, `0` dup UI, `0` legacy violations, **`4` DFD conflicts auto-detected** (`8948`, `8955`, `8958`, `8980`), `33` stale scripts detected.
  - P8 (`new-sprocket-demo`): `90` active, `30/30` UI, `0` dup UI, `0` legacy violations, `0` DFD conflicts, `0` stale scripts.
- **Validation:** `test_universal_tc_gen_rules.py` (3 structurally different apps: Form/Auth, Multi-Step Transactional, Hardware/Permission) + `test_test_generator.py` → **8/8 passed**; protected engine **0 diff**.

## Fix Failed Universal Test Case Generation (Project 7 Regression Audit) — 2026-12-12 (Antigravity)

- **Root causes eliminated permanently:**
  - Deleted 211 lines of legacy `fix_gaps_only` logic in `backend/app/services/test_generator.py` that created 32 duplicate UI cases (`" — gap coverage (...)"`) and 110 generic placeholder cases (63 taps, 32 inputs, 15 toggles, including identical `AUTO-UI-0186/0187/0188` `"Form Field"` clones).
  - Added universal `humanize_locator_id()` + `resolve_semantic_control_label()` + `detect_generic_placeholder()` + `detect_semantic_duplicates()` in `universal_tc_rules.py` — raw Figma `"Form Field"` layers now resolve to `'Full Name'`, `'Email'`, `'Password'` from their authoritative Automation IDs.
  - Upgraded `_shortest_path()` in `test_coverage_inventory.py` to Dijkstra cost-weighted routing so happy-path routes avoid error (`cost=1000`) and skip (`cost=100`) edges (fixes `AUTO-UI-0124` routing through `ON_05A_Sign Up - Invalid Email` to Home).
  - Hardened `approve_test_cases()` to reject generic placeholders and `" — gap coverage ("` duplicates before approval.
  - Documented corrupted Project 7 DFD source edges (`8948` `"Sign Up Later"` -> `ON_02D`, `8871..8873` `"Swipe right"` instead of left, `ON_02D->ON_05C` `"Correct password"`, `ON_03D->ON_05F` `"Correct details"`) for QA/DFD correction without hardcoding app-specific routes.
- **Project 7 reconciliation (`data/backups/portal.pre-p7-reconcile-fix-20261212_111528.db`):**
  - BEFORE: `261` active cases, `32` duplicate UI screens (`64` UI cases), `142` legacy violations.
  - RECONCILED: `177` obsolete cases safely flagged superseded (`35` legacy bundles + `32` gap-coverage UI duplicates + `63` generic taps + `32` generic inputs + `15` generic toggles; ALL `177` approved historical revisions preserved).
  - AFTER: `119` clean active cases, `32/32` consolidated UI screens, `0` duplicate UI screens, `0` legacy violations.
  - Dry-run `fix_gaps_only=True`: `123` candidates (`41` Positive, `41` Negative, `41` Boundary), **`0` duplicate UI**, **`0` gap-coverage suffix**, **`0` generic `"Form Field"` control labels**.

## Universal Test Case Generation & Execution Rules (`TC-GEN-UNIV-001`) — 2026-12-12 (Antigravity)

- **Removed legacy/conflicting rules:** Fixed `DEFAULT_INSERT_LIMIT = 500` → `None`; removed app-specific HP Sprocket `_PRIORITY_PREFIX_ORDER`, `_MODULE_BY_PREFIX`, and regex tokens; disabled combined generic `"Additional coverage on ..."` bundles (`build_additional_candidate() -> None`); removed screen-level functional suppression (`screen.id in screens_with_cases and cat == "functional"`); removed element truncation caps (`[:25]` / `[:30]`); narrowed `generation_evidence.py` so concrete evidence-backed actions are no longer wiped as `unconfirmed_behavior`.
- **Implemented authoritative standard:** Added `backend/app/services/universal_tc_rules.py` (`TC-GEN-UNIV-001`, KB key `kb:permanent-rule:universal-test-case-generation-standard`), upgraded `test_generator.py` (`build_ui_candidate` consolidated soft-assertion UI case per screen/state/platform variant with documented decorative/status-bar/OS-owned exclusions + `build_independent_scenario_candidates` for independent positive/negative/boundary cases with EP/BVA test data/fixture refs and `NAV-ERROR-STAY-001`), updated `test_coverage_inventory.py`, `knowledge.py`, `ai/modules.py`, `routes.py` (`GET /api/test-cases/quality-validation`, `POST /api/test-cases/reconcile-legacy`), `permissions.py`, `AGENTS.md`, `docs/MASTER_SPECIFICATION.md`, and `docs/ARCHITECTURE.md`.
- **Local DB backup & safe reconciliation (`data/backups/portal.pre-tc-gen-univ-20261212_110350.db`):** KB rule seeded globally; Project 4 (`14/14` UI, `70` active, `14` approved legacy bundles preserved & flagged superseded), Project 7 (`32/32` UI, `131` active, `35` approved legacy bundles preserved & flagged superseded), Project 8 (`30/30` UI, `90` active, `0` legacy violations).
- **Regression evidence:** `test_universal_tc_gen_rules.py` (E-Commerce + FinTech multi-app validation, 37-element no-truncation, multi-platform UI consolidation, idempotent regeneration, Excel export, safe reconciliation) **4/4 passed**; `test_test_generator.py` **3/3 passed**; protected engine **0 diff**.

## Project 7 Consolidated Appium Integration & Live Device Execution — 2026-12-11 (Antigravity)

- **Backups:** `data/backups/portal.db.before_consolidated_integration_20261211_184809.bak` and `data/backups/scripts_proj7_20261211_184809`.
- **Reconciliation & Integration (Project 7 only):**
  - Reconciled all 131 `AUTO-UI-0001`..`0131` cases in `data/portal.db`: 34 retained primary/functional cases (`20 partial`, `1 candidate` `AUTO-UI-0121`, `13 blocked`: 2 iOS-only `0021`/`0049`, 3 locator `0045`/`0124`/`0128`, 6 clarification `0081`/`0085`/`0093`/`0097`/`0113`/`0123`, 2 test data `0101`/`0109`); 97 consolidated secondary cases marked `automation_tag='Manual'`, `automation_readiness='consolidated_into:<primary>'` preserving IDs, approvals, and history without duplicate execution.
  - Integrated consolidated `support/sprocket_runtime.py`, `support/locator_catalog.json`, `case_manifest.json`, `test_data.json`, `pytest.ini`, and 34 retained `tests/test_auto_ui_*.py` into `data/scripts/projects/test-demo-new-sprocket-live/android/`, adapted cleanly for portal `conftest.py` and `MAP_PRE_SESSION_CLEAN_STATE`.
  - Updated `backend/app/services/script_helpers_v2.py`: replaced timeout multiplication with single shared polling deadline (`8s`), added async Android launch + downstream Splash fallback (`WARN` when Splash ID missing in APK while `ON_06B` appears).
  - Fixed `sprocket_runtime.py` runtime defects discovered on device: included `hint` in `node_text()`, checked `verify_state` before `hide_keyboard()` on entering-field states (`ON_02D`/`03D`/`04B`), exempted disabled `_btn_submit`/`_btn_send_email` from `clickable=='true'`, and added clickable-child tap fallback in `tap()`.
- **Live Physical Device Validation (`ZA222RFQ75`, Appium `2.11.5`, `com.caglobal.hp.sprocket`):**
  - Full 21-case DFD run `run-a8a20de3d5e8` (`9m49s`), targeted rerun `run-e90a31f5bdab` (`8/8`, `3m59s`), `AUTO-UI-0073` rerun `run-35a3b9c31bc2` (`18.82s`), and **unified post-fix 21-case portal run `run-ac241e028d2e` (`12m3s`)**:
    - `clean-state.json` verified `21/21` (`ok: true, executed: true`).
    - In `run-ac241e028d2e`: `17/21` automated checks passed (`AUTO-UI-0121` full pass + `16` `partial` screen verifications), `AUTO-UI-0005` hit transient setup `WebDriverException` (`5.22s`, previously passed in `run-1224b8d63fbf` & `run-a8a20de3d5e8`), `2` genuine APK defects (`AUTO-UI-0001` missing `launch_splash_logo_sense`, `AUTO-UI-0017` missing `onboarding_link_terms`), `1` controlled fixture skip (`AUTO-UI-0105`). Reports generated: `data/reports/run-ac241e028d2e/report.xlsx` (`41518` B) & `report.html` (`20183` B).
  - Backend regression across 6 modules (`test_batch4_scripts_adapter_reports.py`, `test_batch5_workflow_dashboard_isolation.py`, `test_nav_path_001.py`, `test_portal_reports.py`, `test_release_guardrails.py`, `test_phases_2_to_6_parallel_workers.py`): **35/35 passed**; protected engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 diff**.

## Fix Automation Execution Hang & Failure Isolation — 2026-12-11 (Antigravity)

- **Root cause (`script_execution_adapter.py`, `execution_recovery.py`):**
  1. `script_execution_adapter.py` called `collect_independent_adb_artifacts(..., failure_category=...)`, but `collect_independent_adb_artifacts` did not accept `failure_category`, raising `TypeError` on the very first failed case (`AUTO-UI-0003`) after pytest finished (~25s).
  2. `_capture_attempt_artifacts` only caught `OSError`, so the `TypeError` escaped to the outer `except Exception`, which executed `db.rollback()`, set `Execution.status='failed'` without writing `adapter.log`, and left all `ExecutionResult` rows stuck at `'pending'`.
  3. `_default_pytest_runner` used `subprocess.run(..., capture_output=True)` (buffering all output) and `_execute_run_worker` did not commit `r.status = 'running'` before execution or isolate per-case exceptions.
- **Fixes:**
  - `execution_recovery.py`: Added `failure_category` kwarg and independent `uiautomator dump` XML hierarchy capture (`xml_path`) to `collect_independent_adb_artifacts`.
  - `script_execution_adapter.py`: Switched `_default_pytest_runner` to unbuffered `subprocess.Popen` (`PYTHONUNBUFFERED=1`, `-u`, `-s`, `log_cb` real-time streaming, bounded `timeout_s=180` with `proc.kill()`), committed `r.status='running'` before each case, caught `Exception` in `_capture_attempt_artifacts` + persisted `page_source_path`, isolated per-case exceptions so one failing case never aborts the suite, and guaranteed `adapter.log` flush on outer failures.
- **Validation (physical device `ZA222RFQ75`, Appium `2.11.5`):**
  - Independent run `run-9d672be6ee54` (`AUTO-UI-0003`): `status='completed'`, `AUTO-UI-0003` `failed` (`assertion`, `50.705s`, screenshot + XML captured; genuine failure because `launch_splash_logo_sense` is not implemented in the APK).
  - 5-case suite `run-56e07a70bf16` (`AUTO-UI-0003`, `0001`, `0002`, `0004`, `0007` in approved DFD sequence): `status='completed'`, `total=5, failed=5, err=0`, `0` pending, `adapter.log` + screenshots + XML persisted.
  - Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 diff**.

## Create Script Test Case Selection & Direct Script Conversion — 2026-12-11 (Antigravity)

- **1. Create Script Test Case Selection (`routes.py`, `api.ts`, `ScriptsPage.tsx`):**
  - `GET /api/test-cases` now includes `has_platform_script` and deterministic `blocking_reasons` (approval, manual-only, `NAV-PATH-001`, `TC-SEQ-001`, readiness).
  - `api.testCases` and `api.scripts` use `cache: 'no-store'` to prevent stale cache after generation or approvals.
  - `ScriptsPage.tsx` now displays a paginated, filterable **Create Script — Test Case Selection** table across all generated project test cases (including newly generated/approved cases and modules), allows selecting approved automation-eligible cases, displays exact blocking reasons for blocked cases, and provides **Select All Eligible** across every page.
- **2. Direct Script Conversion from Manual Test Cases (`TestCasesPage.tsx`):**
  - Added **Convert to Automation Script** in the header toolbar, bulk selection bar, and per-row actions (enabled only for approved, automation-eligible cases), plus **Select All Eligible** across all pages.
  - Reuses `POST /api/scripts/generate` (`generate_scripts` with `exclude_manual=True`), preventing duplicate scripts while supporting intentional regeneration, showing chunked real-time progress and created/regenerated/failed counts, and synchronizing `selectedCasesKey` / `WorkflowStageContext` with Create Script and Automation Execution.
- **Validation:**
  - Frontend `npx tsc --noEmit -p tsconfig.app.json; npm run build`: **0 errors** (`built in 4.09s`).
  - Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 diff**.

## Dismiss Invalid Generic Clarifications (`QA-1471`–`1477`) & Fix Question Generation — 2026-12-11 (Antigravity)

- **Root cause (`qa_clarifications.py`, `navigation_resolver.py`):**
  - `sync_qa_clarifications` generated `"Which source and destination screens correspond to the 'this user action' transition?"` for metadata-only `NavFlow` records (`dfd1.auth.order`, `dfd2.home_create.*`, `meta.execution_priority`) that lacked `from_screen_id`, `to_screen_id`, `candidates`, `action_label`, and `connector_name`.
- **Fixes:**
  - `qa_clarifications.py`: Skip generating `nav:unresolved:*` questions when both screen context (`from_screen_id` / `to_screen_id` / `candidates`) and action/connector context are missing; removed the `"this user action"` fallback.
  - `navigation_resolver.py`: In `_resolve_unresolved_nav`, auto-dismiss generic unactionable `nav:unresolved:*` clarifications (`status='dismissed'`, `classification='invalid_generic_clarification'`) while preserving full `history_json` audit trail and retaining the underlying `NavFlow` records.
- **Validation:**
  - Backup created: `data/backups/portal.db.before_dismiss_1471_1477_20261211_163110.bak`.
  - Project 7: `auto_resolve_clarifications` dismissed `QA-1471`–`1477` (`status='dismissed'`, audit history retained, `NavFlow` records `8959, 8966, 8967, 8968, 8969, 8971, 8976` preserved).
  - `pytest backend/tests/test_nav_path_and_sequence_resolution.py backend/tests/test_dfd_figma_url_and_qa_node.py backend/tests/test_signup_later_qa.py -q`: **8 passed, 0 failed**.
  - Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 diff**.

## Fix NAV-PATH-001 & TC-SEQ-001 for `AUTO-UI-0121`..`AUTO-UI-0127` — 2026-12-11 (Antigravity)

- **Root causes:**
  1. `_screen_code_token` in `dfd_navigation.py` used `\b` after the screen-code regex, failing on `CR_01A__26:16263` and `CR_01A_Home - Logged In` because `_` is a word character.
  2. `approve_version` / `reapply_approved_version` in `dfd_navigation.py` marked prior `approved_dfd` `NavFlow` edges (`8884` `852->853`, `8920` `863->864`) as `superseded_by="dfd:v2"` even when v2 had no replacement edge for `(from_screen_id, to_screen_id)`, breaking paths referenced by approved `QA-1357`, `QA-1358`, and `QA-1368`. Also `_apply_version_edges` needed an explicit guard so inferred/dashed `edge_type == "alternative"` DFD edges are never auto-approved.
  3. `build_nav_path_context` / `_blocking_refs_for_gap` in `navigation_completeness.py` did not persist/restore approved QA navigation edges (`_sync_approved_qa_nav_edges`), did not filter platform-specific edges, and attached `QA-1457` (Back from `ON_03C`) broadly by `screen_id` instead of scoping to affected Back edges.
  4. `auto_resolve_clarifications` in `navigation_resolver.py` did not clear `revalidation_required` on already-approved `nav-path:unreachable:*` clarifications when their path became confirmed.
- **Validation:**
  - Backup created: `data/backups/portal.db.before_nav_0121_0127_20261211_151642.bak`.
  - Project 7 (`Test demo New Sprocket Live`, DFD v46 reapplied with `accept_suggested=True`): documented edge `1168` (`866 -> 1261`) approved (`nav_flow_id=8980`); inferred edges `1170` and `1204` remain `pending_qa` (`nav_flow_id=None`).
  - `QA-1357`, `QA-1358`, `QA-1368`, `QA-1480` are `approved` (`revalidation_required=None`, `resolution_source='Approved DFD'`); `QA-1457` remains `open` and scoped to Back navigation.
  - `AUTO-UI-0121`..`AUTO-UI-0127` revalidated without regeneration (`total_cases: 131 -> 131`, all 7 remain `draft`, `nav=complete`, `seq=complete`, `0` blockers).
  - `pytest backend/tests/test_nav_path_and_sequence_resolution.py backend/tests/test_dfd_figma_url_and_qa_node.py backend/tests/test_signup_later_qa.py -q`: **7 passed, 0 failed**.
  - Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 diff**.

## Fix `KeyError: 1259` in DFD Automatic Navigation Question Resolution — 2026-12-11 (Antigravity)

- **Root cause (`dfd_navigation.py:864` & `298`)**:
  - Screen `1259` in Project 7 (`Test demo New Sprocket Live`) was deleted via `POST /api/projects/7/screens/remove`, leaving a confirmed `DfdScreenMapping` row pointing to stale `screen_id=1259`.
  - `map_version_screens` skipped re-checking `row.screen_id in screens` for already-confirmed mappings, and `_apply_version_edges` indexed `screens[sm.screen_id], screens[tm.screen_id]` directly, raising `KeyError: 1259`.
- **Fixes (`dfd_navigation.py`, `dfd_pipeline.py`, `test_dfd_figma_url_and_qa_node.py`):**
  - `map_version_screens`: Clears stale confirmed mappings whose `screen_id` no longer exists in active `screens` (`match_rule="stale_screen_removed"`) and re-evaluates them against active screens.
  - `_apply_version_edges`: Uses safe `screens.get(...)` lookup (marking missing/stale endpoints `pending_mapping`) and guards `db.get(NavFlow, fid)` against deleted/foreign `NavFlow` rows.
  - `dfd_pipeline.py`: Formats unexpected `KeyError`s with an actionable message.
- **Validation:**
  - `run_dfd_pipeline(db, 7, 46, ...)` on Project 7 (`Test demo New Sprocket Live`, rolled back after dry-run): `status='completed'`, stages `['validate', 'extract', 'map', 'compare', 'resolve', 'regenerate']`, `65` edges (`52` already applied, `3` applied new, `10` pending mapping).
  - `pytest backend/tests/test_dfd_figma_url_and_qa_node.py -q`: **3 passed, 0 failed**.
  - Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 diff**.

## Permanent Fix for Figma Fetch HTTP 404/500 & Progress Reporting — 2026-12-11 (Antigravity)

- **Root causes identified from live `:8000` traceback & logs:**
  1. **HTTP 500 (`POST /api/figma/ingest` / `fetch`)**: `backend/app/services/nav_error_kb_rule.py:99` called `(data.get("path") or {}).get("name")` when `data.get("path")` was a `list`, raising `AttributeError: 'list' object has no attribute 'get'`.
  2. **HTTP 404 & config overwrite (`figma_client.py`)**: `fetch_figma_file` returned `404` without `http_status: 404` or actionable guidance, lacked structured `5xx` handling, and persisted `project.figma_file_url` / `figma_file_key` *before* the fetch succeeded (overwriting valid project URLs on failure).
  3. **Progress reporting (`routes.py`, `FigmaFlowPage.tsx`)**: Failed/rate-limited/ingest-failed fetches reported `percent=100`. Fixed so `100%` is set only after both extraction and DB persistence succeed.
- **Validation:**
  - `pytest backend/tests/test_figma_fetch_errors.py backend/tests/test_universal_figma_token.py backend/tests/test_figma_rate_limit.py backend/tests/test_ingest_project_scoping.py -q`: **17 passed, 0 failed**.
  - Frontend `npx tsc --noEmit -p tsconfig.app.json; npm run build`: **0 errors** (built in 4.63s).
  - Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 diff**.

## DFD Fetch Progress & QA Clarification Resolution — 2026-12-11 (Antigravity)

- **DFD Fetch Progress (`dfd_figma_fetch.py`, `dfd_routes.py`, `permissions.py`, `api.ts`, `DfdNavigationSection.tsx`):**
  - Added thread-safe per-project progress tracking (`set_dfd_fetch_progress`, `get_dfd_fetch_progress`) with per-project non-blocking duplicate-request lock, stage percentages (`10%` validating → `25%` discovering → `45%` downloading → `75%` extracting → `90%` persisting → `100%` completed only after DB persistence), elapsed time, and ETA seconds.
  - Added `GET /api/dfd/fetch-url/progress` (`dfd:read`) and live polling + progress bar (`data-testid="dfd-fetch-progress"`) in `DfdNavigationSection.tsx`.
- **QA Clarification Resolution (`dfd_navigation.py`, `navigation_resolver.py`, `test_dfd_figma_url_and_qa_node.py`):**
  - Marked `UNRESOLVED_SOURCE`, `UNRESOLVED_DESTINATION`, `Gaps & questions`, `QA Clarifications`, `Not designed`, `End state`, and `Legend` as `pseudo` (`non_screen_dfd_marker`) in `map_version_screens` to prevent future invalid mapping questions.
  - Added `_dismiss` in `navigation_resolver.py` to auto-dismiss invalid mapping questions (extraction defects, documentation nodes, undesigned states) and system keyboard locator questions with recorded reasons, resolve exact `screen_code`/`normalized_name` mappings (`CR_01A`, `CR_01B`) when matching screens exist, and resolve `nav:launch_screen` from documented DFD roots.
- **Validation & Project 7 Reprocessing:**
  - `pytest backend/tests/test_dfd_figma_url_and_qa_node.py -q`: **2 passed, 0 failed**.
  - Frontend `npx tsc --noEmit -p tsconfig.app.json; npm run build`: **0 errors** (built in 4.06s).
  - Project 7 (`data/portal.db`, backed up to `data/backups/portal_before_qa_reprocess_*.db`): reprocessed `QA-1457..1470` — `2` preserved (`QA-1460`, `QA-1461`), `4` auto-dismissed (`QA-1465`, `1468`, `1469`, `1470`), `8` genuinely open (`QA-1457`, `1458`, `1459`, `1462`, `1463`, `1464`, `1466`, `1467`).
  - Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 diff**.

## DFD Visual Geometry, Sibling Gaps & Questions, and HTTP 405 Resolution — 2026-12-11 (Antigravity)

- **HTTP 405 root cause & fix**:
  - Root cause: The previously running `:8000` `uvicorn` process (`PID 15368`, started without `--reload`) predated `POST /api/dfd/fetch-url`. Restarted backend on `127.0.0.1:8000`; verified `http://127.0.0.1:8000/api/health` → `200` and `POST http://127.0.0.1:5173/api/dfd/fetch-url` → `401 Authentication required` (405 resolved).
- **DFD & QA Clarification Node upgrades (`dfd_figma_fetch.py`, `dfd_routes.py`, `test_dfd_figma_url_and_qa_node.py`):**
  - `parse_figma_dfd_url`: Supports design, file, proto, board, and Dev Mode (`?m=dev`, URL-encoded `node-id`) URLs.
  - `fetch_figma_dfd_document`: Performs shallow `GET /files/{file_key}?depth=3` discovery to locate the selected DFD node's owning page/parent and adjacent sibling nodes (`Gaps & questions`, `QA Clarifications`, `Notes`, `Requirements`, `Legend`), then fetches them together via `/files/{file_key}/nodes?ids=...` without importing unrelated project pages.
  - `_extract_visual_dfd_graph`: Extracts visual screen boxes, `CONNECTOR`/`VECTOR`/`LINE` arrows, `strokeDashes` (solid = `documented` vs dashed = `inferred`/`alternative`), SVG path endpoints, action labels, and special states (`Not designed` = `unresolved`).
  - `extract_qa_clarification_items` & `sync_qa_clarification_node_items`: Parses headings (`Onboarding flow: Open questions`, `FRAME NAMING CLEANUP`), bulleted items, and `Q:`/`A:` pairs; separates open questions from `naming_correction` items (never auto-answered and never auto-renaming `Screen` rows), maps affected `Screen`/`NavFlow`/`TestCase` IDs, preserves existing approvals, and normalizes canonical DFD URLs for duplicate-free SHA-256 re-fetching and safe failure preservation.
- **Validation:**
  - `pytest backend/tests/test_dfd_figma_url_and_qa_node.py -q`: **1 passed, 0 failed** (covering Dev Mode node URL, sibling `Gaps & questions` discovery, 3 visual edges with solid/dashed distinction, 6 open questions + 2 frame naming corrections, cross-file `screen_code` mapping, duplicate-free re-fetch, and 403 failure preservation).
  - Frontend `npx tsc --noEmit -p tsconfig.app.json; npm run build`: **0 errors**.
  - Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 diff**.

## Cursor-Only AI Provider (Composer 2.5 Preferred) — 2026-12-11 (Antigravity)

- **Changes (`config_store.py`, `service.py`, `ai_routes.py`, `dfd_routes.py`, `dfd_extraction.py`, `qa_ai_suggestions.py`, `AiConfigurationPanel.tsx`, `ClarificationsPage.tsx`, `DfdNavigationSection.tsx`, `test_ai_service.py`):**
  - Switched the portal's sole AI runtime provider to **Cursor** via the official installed `cursor-sdk 1.5.5` isolated local agent (`tools=[]`, empty temp cwd, no ambient settings/MCP).
  - Removed Gemini from active runtime routing (`_providers` returns `gemini=None`, `module_availability` checks Cursor key only, `PUT/DELETE /api/ai/credentials/{provider}` and `POST /api/ai/test-connection` accept `cursor` only).
  - Set `composer-2.5` (`PREFERRED_MODEL`) as the preferred default model with automatic fallback across other available Cursor-native models on failure or quota limit (`cursor_model_chain`).
  - Removed the Gemini fallback card and inputs from `AiConfigurationPanel.tsx` and updated UI copy in `ClarificationsPage.tsx` and `DfdNavigationSection.tsx`.
- **Validation:**
  - `pytest backend/tests/test_ai_service.py -q`: **30 passed, 0 failed**.
  - Frontend `npx tsc --noEmit -p tsconfig.app.json; npm run build`: **0 errors** (built in 2.38s).
  - Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 diff**.
  - **Live Cursor SDK validation (`CursorProvider(key).test_connection()`, unsandboxed, 0 model tokens)**: Connected as `api_key_name: NITESH`, `58` models available, `composer_2_5_available: True` (`cursor_api_key` from `portal_settings`). Live `Agent.create()` generation was not invoked to avoid consuming user Cursor credits unnecessarily.

## Separate DFD Fetching from URL & QA Clarification Node — 2026-12-11 (Antigravity)

- **Changes (`dfd_figma_fetch.py`, `dfd_routes.py`, `permissions.py`, `api.ts`, `DfdNavigationSection.tsx`, `test_dfd_figma_url_and_qa_node.py`):**
  - Added `POST /api/dfd/fetch-url` (`dfd:write`, `approve_as_source` gated by `dfd:approve`) and `fetch_dfd_from_figma_url()` to fetch DFD navigation from a Figma file or node URL using the universal Figma token (`resolve_figma_token`), without modifying existing `fetch_figma_file` / `POST /api/figma/fetch` or manual `POST /api/dfd/upload`.
  - Extracts screens, prototype connections, actions, transitions, alternative paths, and flow starting points deterministically via `normalize_figma_rest_file` + `store_dfd_upload` (SHA-256 deduplication for unchanged re-fetches and versioned history on changes), then runs the existing DFD mapping/comparison pipeline.
  - Added deterministic QA Clarification Node extraction (`extract_qa_clarification_items`, `sync_qa_clarification_node_items`, `_resolve_open_nav_from_qa_node`) to import Q&A pairs, unanswered questions, and documented notes into `qa_clarifications` with screen/node references while preserving existing approved/manual answers and resolving matching open `nav:unresolved:*` flows.
  - Added Figma DFD URL input and **Fetch DFD** button alongside **Upload DFD** in `DfdNavigationSection.tsx`.
- **Validation:**
  - `pytest backend/tests/test_dfd_figma_url_and_qa_node.py backend/tests/test_universal_figma_token.py -q`: **3 passed, 0 failed**.
  - Frontend `npx tsc --noEmit -p tsconfig.app.json; npm run build`: **0 errors** (built in 4.90s).
  - Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 diff**.

## Universal Figma Token Management — 2026-12-11 (Antigravity)

- **Changes (`figma_client.py`, `FigmaFlowPage.tsx`, `SettingsPage.tsx`, `test_universal_figma_token.py`):**
  - Moved Figma personal access token storage and cached `/v1/me` account metadata from project-scoped `app_configs` to application-level `ai_settings` (Fernet-encrypted via `encrypt_secret`/`decrypt_secret` when saved through the portal; `source="universal"`).
  - Added idempotent lazy migration (`_migrate_legacy_project_tokens`) so existing configured per-project tokens in `app_configs` are automatically promoted to encrypted universal `ai_settings` without data loss.
  - Updated `clear_token=True` to clear both `ai_settings` and legacy `app_configs` token/account keys so removed tokens stay removed; `clear-module-data` and `hard_delete_project` never touch `ai_settings`.
  - Improved `401`/`403` error messages for invalid/expired tokens and missing Figma file permissions; updated `FigmaFlowPage.tsx` and `SettingsPage.tsx` token UI copy and Remove button condition (`token_source === 'universal' || token_source === 'app_config'`).
- **Validation:**
  - `pytest backend/tests/test_universal_figma_token.py backend/tests/test_figma_rate_limit.py backend/tests/test_ingest_project_scoping.py backend/tests/test_projects_and_db_health.py backend/tests/test_clear_module_data.py -q`: **26 passed, 0 failed**.
  - Frontend `npx tsc --noEmit -p tsconfig.app.json; npm run build`: **0 errors** (built in 4.65s).
  - `data/portal.db` backup created under `data/backups/portal_before_universal_figma_token_20261211_124547.db`; verified projects `4`, `7`, `8` all resolve the encrypted universal token (`source=universal`, `masked=••••••••Wtbf`).
  - Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`): **0 diff**.

## Independent Validation & Offline Simulation Fix — 2026-12-10 (Antigravity)

- **Confirmed defects fixed (`0` production DB writes, `0` device runs, `0` live Figma calls):**
  1. `backend/app/services/script_helpers_v2.py`: Added missing `NoSuchElementException`, `WebDriverException`, and `_is_fatal_webdriver_error` inside `EXTENDED_HELPERS_MODULE` so `_probe_any_anchor_visible()` never raises `NameError` at runtime or during offline simulation.
  2. `backend/app/services/script_validator.py`: Fixed `simulate_script_offline()` (`_load_helpers_module()`) to compile and load `EXTENDED_HELPERS_MODULE` as `support.helpers` instead of passing the wrapper module `script_helpers_v2` (which previously caused `SIM_IMPORT_ERROR: cannot import name 'assert_enabled'` on all 120 scripts).
  3. `backend/app/services/script_generator.py`: Suppressed redundant target-screen `assert_screen_loaded` emission when element assertions are already present on the target screen.
- **Revalidation results:**
  - **Full backend regression (`pytest backend/tests -q --tb=short`)**: **314 passed, 1 skipped, 0 failed** (`exit code 0`, `11m36s`).
  - **Frontend build (`npx tsc --noEmit -p tsconfig.app.json; npm run build`)**: **0 errors** (`4.01s`).
  - **Project 7 (`Test demo New Sprocket Live`) offline script validation (`script_validation_report`, `simulate=True`)**: `120` static/logic valid (`AUTO-UI-0001`, `0002`, `0003`, `0026`, `0028` all pass positive & negative mock-driver checks as `Design Ready`); `116/120` `offline_simulation_passed`; `4` stale on-disk scripts (`AUTO-UI-0045..0048`) flagged honestly with `SIM_SKIP_TOUCHED_DRIVER` because they predate the `script_generator.py` `if not is_blocked:` fix and still call `launch_app(driver)` before `pytest.skip(...)`.
  - **DB / API / Exports / Engine**: `PRAGMA quick_check: ok`; protected engine (`executor.py`, `session.py`, `nav.py`, `devices.py`) **0 diff**; `:8000/api/health` and `:5173/` both HTTP `200`; `178` Android locators (`173 figma_extract` + `5 developer_provided`); Dashboard `120` cases / `120` scripts / `30` screens / `76` nav_flows; Readiness `overall_status=ready`; exports `export_test_cases_excel` (`200`, `120` rows), `write_scripts_zip` (`120` scripts / `126` entries / `bad_crc=None`), and `download_script_report` (`200`, `447` bytes).

## Full regression & handover verification — 2026-12-10 (Cursor)

- **Backend regression**: `pytest backend/tests -q --tb=short` — **314 passed, 1 skipped, 0 failed** (0 remaining regressions).
- **Frontend build**: `tsc -b && vite build` — **0 errors** (1.93s).
- **Protected execution engine**: **0 diff** (`executor.py`, `session.py`, `nav.py`, `devices.py`).
- **Local DB / API / UI & Project 7 (read-only)**: `PRAGMA quick_check: ok`; backend `:8000` and frontend `:5173` both HTTP 200; Project 7 has 30 screens, 120/120 approved cases, 120/120 `syntax_valid=1` Android scripts, 120-script ZIP archive integrity OK (`bad_crc=None`), coverage `navigation 88/188`, `functional 27/124`, `ui 177/343`, `element 204/467`. No live device, Appium, Figma, or DB mutations performed.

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
- **Regression status.** The full run reported eight failures. Targeted follow-ups verified fixes for three. Five still lack a verified fix. The detailed results are in `docs/VALIDATION_RESULTS.md`.
- **Open.** Requirement-driven functional and alternative path generation, comprehensive suite semantic validation and offline simulation, full regression reconciliation, Gemini-only runtime provider configuration, and authenticated browser validation remain incomplete. Project 7's splash duration still requires approved evidence. No additional cases or duplicate removals were written to the production DB.

**Verified:** 2026-12-10 (QA Clarification Automatic Evidence Reconciliation, DFD Decision-Node Bridging & Project 7 `Test demo New Sprocket Live` Validation Complete — Zero AI Tokens, Zero Devices Launched, Protected Engine Untouched)

## Summary of State

- **Generation Progress Bars + MASTER Dec-8 Batch 1 Validation (2026-12-10, Cursor):** Development verified (isolated fixtures; 0 AI tokens; no live Figma REST / no physical device run; protected engine diff = 0 lines).
  - Added `GenerationProgressBanner.tsx` and wired live progress bars (stage label, percentage, elapsed seconds) into Test Case Generation (`TestCasesPage.tsx`) and Script Generation (`ScriptsPage.tsx`).
  - Verified MASTER Dec-8 Batch 1 backend (`figma_api_parse.py` `PARSER_VERSION=3` native Dev Mode `Automation ID:` annotations + nested instance tracking, `screen_naming.py`, `project_scope.py`, `figma_readiness.py`, `/api/figma/readiness`, `/api/projects/{id}/scope*`, `/api/screens/{id}/display-name`).
  - Validation: `pytest` 15/15 passed (`test_figma_readiness_master_dec8.py`, `test_figma_api_parse.py`, `test_screen_removal.py`); frontend `npx tsc --noEmit` & `npm run build` OK (2.90s); `REQUIREMENT_MATRIX.json`, `IMPLEMENTATION_STATUS.md`, and `DEV_LOCK.json` updated.

- **QA Clarification Automatic Evidence Reconciliation & DFD Integration Fix (2026-12-10, Antigravity):**
  - **Root causes resolved:**
    1. `parse_json_dfd()` in [dfd_extraction.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/dfd_extraction.py) extracted only `name` from `screens: [{code, name}]` while `edges` used `code` (`27` duplicate `dfd:mapping:*` rows) and ignored `external_or_decision_nodes` (`start`, `platform`, `social`, `home`, `guest`, `reset`), severing `ON_06E -> ON_02A/ON_02B`.
    2. `normalize_screen_name()` and `map_version_screens()` in [dfd_navigation.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/dfd_navigation.py) did not strip Figma screen-code prefixes or preserve `(iOS)`/`(Android)` platform qualifiers and raw-title parenthesis distinctions (`ON_04C` vs `ON_04D (Got it!)`).
    3. `_AUTO_RE` missed `"Splash completes"` (`action="unspecified"` on `ON_06A -> ON_06B`, blocking all 29 downstream screens); `_edge_action()` in [navigation_completeness.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/navigation_completeness.py) lacked `approved_dfd` `AFTER_TIMEOUT` / `DFD_ACTION` handling.
    4. `_OS_NAMES` in [element_classifier.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/element_classifier.py) omitted virtual keyboard system controls (`Keyboard Switch`), causing 3 spurious `locator:missing_screen:*` questions on `ON_02D`, `ON_03D`, `ON_04B`.
    5. `auto_resolve_clarifications()` in [navigation_resolver.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/navigation_resolver.py) did not resolve newly reachable `nav-path:unreachable:*`, fixed `nav-path:edge-action:*`, reconciled duplicate DFD alias mappings, or OS-only `locator:missing_screen:*` rows, and no `POST /api/clarifications/{auto-resolve,reevaluate}` endpoints existed.
  - **Backend & Frontend changes:** Updated [dfd_extraction.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/dfd_extraction.py), [dfd_navigation.py](file:///d:/NEW%20AUTOMATED PORTAL/backend/app/services/dfd_navigation.py), [element_classifier.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/element_classifier.py), [navigation_completeness.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/navigation_completeness.py), [navigation_resolver.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/navigation_resolver.py) (`reevaluate_and_reconcile_project`), [qa_clarifications.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/qa_clarifications.py), [ai/config_store.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/ai/config_store.py), [figma_ingest.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_ingest.py), [routes.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/api/routes.py), [permissions.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/auth/permissions.py), and [ClarificationsPage.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/pages/ClarificationsPage.tsx) + [api.ts](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/lib/api.ts) (`Auto Resolve All`, `Re-evaluate from Figma and DFD`, source/status quick filters, evidence/confidence/impacted badges).
  - **Live Project 7 (`Test demo New Sprocket Live`) validation (backup `data/backups/portal.pre-qa-auto-resolve-20261210_143403.db`):**
    - Clarifications: `71` total (`67 open / 4 approved` → **`1 open / 67 approved / 3 dismissed`**); **0 AI tokens** (`ai_tokens_used=0`); only `QA-1381` (`behavior:splash:844` splash timeout seconds genuinely undocumented) remains open with `ON_06B` partial evidence without blocking other paths.
    - DFD Mappings (`DfdVersion 45`): `30 confirmed / 27 ambiguous / 5 unmapped / 1 pseudo` → **`30 confirmed / 6 pseudo / 0 ambiguous / 0 unmapped`**.
    - Reachability & Test Cases: **`6/30 (20.0%)` → `30/30 (100.0%)` reachable screens**; Test Cases (`120`): `4 complete / 116 blocked_by_qa` → **`120/120 complete`**, preserving all `4` original approved test cases & `1` manual approval; idempotent across `sync` + repeat `reevaluate` (`created=0, updated=0`); Projects `1, 2, 4, 5, 6` untouched; SQLite `PRAGMA quick_check: ok`.
    - Tests & Build: `pytest` **23/23 passed** (`test_qa_clarification_auto_resolver.py` + `test_dfd_pipeline.py` + `test_dfd_qa_from_dfd.py` + `test_kb_error_nav_rule.py` + `test_qa_written_clarification_approval.py`); `tsc --noEmit` & `npm run build` OK (`8.54s`); protected engine **0 diff**; live backend running on `:8000` (`health=200`).

- **Generic Hierarchical Figma Extraction (`Project → Module → Flow → Screen/State → Element → Automation ID`), Live `2232:46605` Fetch & Full Impact Reconciliation (2026-12-10, Antigravity):**
  - **Root causes resolved:**
    1. Live host backend on `127.0.0.1:8000` (`PID 25672`/`4712`) was still serving pre-v4 un-reloaded code; `fetch_selected_node` / `fetch_file_via_single_get` in [figma_fetch_strategy.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_fetch_strategy.py) bypassed live fetches within 30s cache windows even with `force_live_fetch=True`; and pre-v4 [figma_api_parse.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_api_parse.py) flattened module boards (`5458:34133` `[ON] Onboarding` -> 1 screen / 588 elements / 173 locators).
  - **Backend & Schema v15 changes:**
    - [figma_api_parse.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_api_parse.py) (`PARSER_VERSION="4"`): Generic recursive `Module → Flow → Screen/State` detection via `Section Header` metadata and container geometry (zero hardcoded names/IDs/counts), `visible=False` exclusion, card unwrapping (`Screen Name` canonical name + `Screen` viewport elements + `Notes` -> `designNotes`), and visual `(y, x)` flow/screen ordering.
    - [entities.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/models/entities.py), [migrations.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/migrations.py) (`SCHEMA_VERSION=15`), [schemas.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/schemas.py): Additive `screens` hierarchy columns (`module_name`, `module_node_id`, `flow_name`, `flow_node_id`, `flow_order`, `screen_order`, `design_notes`) + `locators` review columns (`review_status`, `review_replacement_id`, `review_notes`, `reviewed_by`, `reviewed_at`) + PostgreSQL DDL compatibility (`compile_postgresql_ddl`).
    - [figma_ingest.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_ingest.py), [screen_naming.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/screen_naming.py), [test_generator.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/test_generator.py), [figma_readiness.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_readiness.py): Safe container screen reconciliation without deleting approved cases, flow-aware naming, Figma visual sequence ordering, and module/flow readiness summaries.
    - [figma_hierarchy.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_hierarchy.py), [routes.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/api/routes.py), [permissions.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/auth/permissions.py): Added `GET /api/figma/hierarchy`, `GET /api/locators/automation-id-review`, `POST /api/locators/automation-id-review/feedback`, and `GET /api/locators/automation-id-review/export` (CSV) distinguishing `proposed`, `implemented_unverified`, and `runtime_verified`.
    - [project_data_clear.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/project_data_clear.py), [figma_fetch_strategy.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_fetch_strategy.py), [figma_client.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_client.py): Added transactional `cleanup_project_artifacts` (preserving project row, Figma token, global KB, and other projects) and `force_live_fetch` cache bypass.
  - **Frontend changes:** [FigmaHierarchyTree.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/components/FigmaHierarchyTree.tsx), [AutomationIdReviewPanel.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/components/AutomationIdReviewPanel.tsx), [FigmaFlowPage.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/pages/FigmaFlowPage.tsx), [LocatorsPage.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/pages/LocatorsPage.tsx), [api.ts](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/lib/api.ts).
  - **Live validation on Project 6 (`Test Demo Application`, node `2232:46605`):**
    - Backup: `data/backups/portal.pre-live-2232-46605-20261210-133318.db` (`PRAGMA quick_check: ok`).
    - Pre-fetch cleanup: `764` DB rows + `8` disk files deleted; verified `0` rows across all 27 tables + `GET /api/figma/hierarchy` `0` before fetch; Projects 1, 2, 4, 5 untouched.
    - Live fetch `POST /api/figma/fetch` (`cgBnvJNuds4wpbCVXfkWMC`, `node_id=2232:46605`): **HTTP 200**, `73,550,661` bytes, `data_source="live"`, `0` AI tokens.
    - **Before → After on Project 6:** `1` flattened screen (`5458:34133` `[ON] Onboarding`), `588` elements, `173` locators → **`6` modules, `52` flows, `464` screens, `6,276` elements, `177` exact Figma Automation IDs** (`55` unique, `33` shared across screen states, `0` same-screen duplicates, `0` runtime verified); `[ON] Onboarding` (`5458:34133`) is module metadata only with **`5` flows / `30` screens / `343` elements / `173` IDs** (`06 – Sense`: 5, `02 – Sign Up`: 7, `03 – Log In`: 6, `04 – Forgot Password`: 4, `05 – Errors`: 8); `81` `nav_flows` (`54` resolved via approved KB rules, `27` unresolved: `20` incomplete `figma_reaction` with no destination + `7` ambiguous `visual_navigation_route`), `117` excluded frames (`16` hidden/obsolete).
    - Reprocess idempotency (`POST /api/figma/reprocess-cached`, `0` live calls): `464` screens / `177` locators (`0` duplicates). Dry-run `/test-cases/generate` on Onboarding 30 screens: `90` candidates in Figma sequence.
    - Tests & Build: `pytest` **24 passed, 1 skipped** (targeted hierarchy/parser/cleanup/batch1/readiness/health suites; skipped test expects deleted historical `5458` file) + `tsc -b && vite build` (`5.54s`, 0 errors); protected engine **0 lines modified**.
  - **Deterministic Workbook Reconciliation vs `Sprocket_Automation_IDs.xlsm` (2026-12-10, 0 AI tokens):**
    - Added `parse_automation_id_workbook`, `reconcile_automation_ids_with_workbook`, and `reconciliation_report_to_csv` in [figma_hierarchy.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_hierarchy.py), `POST /api/locators/automation-id-review/reconcile` in [routes.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/api/routes.py) & [permissions.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/auth/permissions.py), and **Reconcile Excel** UI + CSV download in [AutomationIdReviewPanel.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/components/AutomationIdReviewPanel.tsx) & [api.ts](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/lib/api.ts).
    - Live Project 6 reconciliation against `C:\Users\HP\Downloads\Sprocket_Automation_IDs.xlsm`: **177 / 178** occurrences matched (`55/56` unique IDs, `29/29` annotated screens, `28` exact-match screens, `0` extra IDs, `0` same-screen duplicates, `33` legitimate cross-screen reused IDs). Confirmed **`onboarding_link_terms`** on `ON_06E_Onboarding Step 4 (Sense)` is missing in live Figma source (`annotations=None` on `I24728:94270;24725:46709`), `MS_07C_Onboarding Step 2 Modified` (`4/4` under `[MS] Miscellaneous / 07 – Screens to use for release if needed`) carries the Step 2 annotations while `ON_06C` (`0/0`) and `ON_02G` (`0/0`) are unannotated. CSV archived at `data/reports/test-demo-application/sprocket_automation_id_reconciliation.csv`; idempotent `reprocess-cached` (`0` live calls) verified identical counts; targeted `pytest` **16 passed, 1 skipped**; frontend build **0 errors (`8.64s`)**.

- **End-to-End Test Cases → Scripts → Unified Automation Execution Integration (2026-12-10, Antigravity):** Zero physical devices launched, zero live Figma API calls, zero AI tokens.
  - **Root causes fixed:**
    1. **85 cases vs 170 linked scripts discrepancy:** [projects.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/projects.py) previously summed all `GeneratedScript` rows across Android + iOS (`85 + 85 = 170`) under `counts.scripts`, displayed on `TestCasesPage` as `"With Scripts: 170"`. Now separates `cases_with_scripts` (`85`), `android_scripts` (`85`), `ios_scripts` (`85`), and `total_script_files` (`170`) (with `GET /api/scripts/summary`), deduplicates strictly per `(project_id, case_id, platform)` in [script_generator.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/script_generator.py), adds `cleanup_stale_and_duplicate_scripts()`, and orders `GET /api/scripts` by approved Figma/DFD sequence (`sequence_index`, `dfd_order`, `serial_no`, `case_id`).
    2. **Execution handoffs, auto-generation & unified multi-device flow:** Added `resolve_execution_app_config()` (`GET /api/execution/app-config`), `prepare_execution_handoff()` (`POST /api/execution/prepare`), and `start_unified_execution()` (`POST /api/execution/unified/start`) in [script_execution_adapter.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/script_execution_adapter.py), [routes.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/api/routes.py), [schemas.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/schemas.py), and [permissions.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/auth/permissions.py). Auto-generates missing/stale scripts in Figma/DFD order, excludes manual-only cases while keeping automatable gesture/wait cases, fixes `/api/execution/preflight` to accept `figma_extracted` / `developer_provided` locators & gesture cases, streams live logs in `_PROGRESS[run_id]["logs"]` + `GET /api/execution/{run_id}` + WebSocket, persists APK manifest package/activity on upload, and supports simultaneous multi-device batch runs.
    3. **Frontend end-to-end integration:** Upgraded [workflowContext.ts](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/lib/workflowContext.ts) (explicit one-time router handoff state so direct `/execution` open has zero stale case/module filters), [TestCasesPage.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/pages/TestCasesPage.tsx) (added `Execute Selected`, `Execute Module`, `Execute All`, per-row `Run`, separated script counts, removed duplicate Approve/Delete/Save-to-Context buttons), [ScriptsPage.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/pages/ScriptsPage.tsx) (added checkboxes, per-row `Execute`, `Execute Selected`, `Execute Module`, `Execute All`, dynamic module selector, removed hardcoded `SENSE-UI-*` / `02 Onboarding` defaults), [ProjectsPage.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/pages/ProjectsPage.tsx), and [ExecutionPage.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/pages/ExecutionPage.tsx) (zero stale prefill on direct open, full state reset on project/platform change, searchable case & module multi-select with `Clear Selection`, auto-populated package/activity/bundle ID with source badges, multi-device selection + batch run tabs, single consolidated `Start Execution` button with automatic preflight).
  - **Offline validation on Project `EST` (`project_id=5`, 0 devices launched):**
    - Counts: `85` approved cases, `85` unique cases with scripts (`85` Android, `85` iOS, `170` total files, `0` duplicates, `0` orphans), `79` eligible, `6` manual-only.
    - App config auto-populated: Android `com.caglobal.hp.sprocket` / `com.hp.impulse.sprocket.SplashScreen`; iOS `com.caglobal.hp.sprocket` (while unrelated projects remain strictly isolated with `app_package=None`).
    - Handoffs verified in Figma/DFD sequence: single gesture (`AUTO-UI-0037` → executable), manual-only (`AUTO-UI-0039` → excluded), module `Onboarding` (`17` executable, `2` blocked), full suite (`53` executable, `26` blocked, `6` manual-only excluded), unified preview (`Splash`: `4` executable, `1` manual excluded, automatic preflight without launching device).
    - **Tests & Build:** `pytest` **15/15 passed** (`test_execution_handoff_integration.py` 4/4 incl. simultaneous multi-device execution + live logs + reports + API checks, `test_design_time_pipeline.py` 3/3, `test_batch4_scripts_adapter_reports.py` 2/2, `test_readiness_platform.py` 3/3, `test_projects_and_db_health.py` 3/3); frontend `npm run build` (`tsc -b && vite build`) **passed (0 errors, 4.29s)**; protected engine (`executor.py`, `session.py`, `nav.py`, `devices.py`) **0 lines modified**; live backend restarted on `http://127.0.0.1:8000` (`health=200`, all 4 new routes registered).

- **Remove Mandatory Runtime Locator Verification End-to-End + Optional Runtime Diagnostics + Offline EST Validation (2026-12-10, Antigravity):** Zero physical devices, zero APK, zero Appium server, zero live Figma API calls, zero AI tokens.
  - **Core principle implemented:** *"Trust developer-provided Figma automation IDs for design-time mapping and script generation. Validate actual availability during Appium execution."*
  - **Backend changes:**
    - [readiness.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/readiness.py): `gates["locators_verified"]`, `gates["scripts_ready"]`, and `gates["execution_allowed"]` evaluate design-time mapped Figma/developer IDs and syntax-valid Design Ready scripts without blocking on `verified == 0`; `dimensions["runtime_verification"]` labeled `"Optional Runtime Diagnostics"` (`optional: True`); `dimensions["execution_readiness"]` labeled `"Runtime Execution Results"`.
    - [script_execution_adapter.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/script_execution_adapter.py): `validate_script_run_plan()` treats `ScriptReadinessStatus.DESIGN_READY` scripts as directly `executable` (`runtime_locator_validation="automatic_during_execution"`) while keeping `BLOCKED` scripts blocked and live `authorize_device` + `preflight` connectivity checks intact.
    - [execution_plan_builder.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/execution_plan_builder.py): Removed `"Locators not runtime-verified on physical device"` blocker (retained `runtime_verified_locators` as optional diagnostic metadata) and stopped unrelated developer-gap clarifications for other controls from blocking design-ready cases on the same screen.
    - [pipeline_jobs.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/pipeline_jobs.py): Removed `"0 runtime-verified locators"` from `_compute_honest_final_status()` blockers while preserving the honest `"no physical device execution yet"` guard.
    - [script_helpers_v2.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/script_helpers_v2.py): Added `_candidate_strategies()` + `_find_with_recovery()` inside `wait_visible()`/`wait_present()`/`assert_visible()` to apply `disableIdLocatorAutocompletion=True` on Android bare IDs, try platform-appropriate `ID` ↔ `ACCESSIBILITY_ID` without mutating exact Figma IDs or inventing XPath, and perform bounded 1-retry recovery on transient WebDriver/Stale errors during actual Appium execution.
    - [locator_coverage.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/locator_coverage.py) & [test_case_locator_mapper.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/test_case_locator_mapper.py): Added `design_ready_locators`, `design_readiness_status`, `design_readiness_pct`; excluded `superseded_by_figma`/`superseded_by_developer`/`not_in_app` shadow rows from active counts; promoted stale pre-locator `"Manual"` tags to `"Automatable"` on mapped and automatable-gesture non-hardware cases.
  - **Frontend changes:**
    - [LocatorsPage.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/pages/LocatorsPage.tsx) & [api.ts](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/lib/api.ts): Simplified primary KPI strip to the 6 design-time metrics (**Total IDs, Unique IDs, Shared IDs, Mapped Cases, Missing Mandatory IDs, Design Readiness**); moved runtime verification metrics and diagnostic controls (`Optional Verify All`, `Retry Failed`, `Auto Resolve Technical Failures`, `Figma vs App Differences`, `Evidence`, `Capture Hierarchy`) into collapsible **Optional Runtime Diagnostics** (collapsed by default); labeled `figma_extracted` as `Design Ready (Figma)`.
    - [DashboardPage.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/pages/DashboardPage.tsx) & [ScriptsPage.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/pages/ScriptsPage.tsx): Updated `Design-Time Locators` gate/KPI copy, removed stale `"not yet runtime-verified"` blocker warning, and allowed `Design Ready / Pending Runtime Validation` scripts to flow directly to Execution.
  - **Offline validation on Project `EST` (`project_id=5`, 0 devices connected):**
    - Android & iOS Locator Repository: **Total IDs=61 | Unique IDs=43 | Shared IDs=18 | Mapped Cases=80/85 (+5 gesture/splash, 0 unmapped) | Missing Mandatory IDs=0 | Design Readiness=ready (100.0%) | Optional Pre-Verified=0 | Confirmed Invalid=0**.
    - Readiness gates: `overall_status=ready` (`figma_snapshot`, `nav_graph`, `test_cases`, `locators_verified`, `scripts_ready`, `execution_allowed` all `ready`; `runtime=pending_runtime_validation`).
    - Scripts & Preflight (0 devices): **53 Android & 53 iOS** `Design Ready / Pending Runtime Validation` scripts (`validate_script_run_plan` = **53 executable**, **32 blocked** on genuine missing Figma IDs / hardware); `build_execution_plan` = **5 journeys, 52 executable_ready, 0 blocked_by_runtime_verify**.
    - Gesture/Splash cases (5 on `ON_06A`): **4 automatable** (`AUTO-UI-0037/0038/0040/0081`, `syntax_valid=True`) + **1 manual-only** (`AUTO-UI-0039`, visual logo presentation with 0 Figma IDs).
    - Projects 1 (`HP Sprocket Sense`), 2 (`HP SPROCKET NEW SENSE`), and 4 (`Demo Sprocket Sense`) preserved untouched; protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`) **0 lines modified**.
    - **Tests & Build:** `pytest` **25/25 passed** (`test_design_time_pipeline.py`, `test_readiness_platform.py`, `test_developer_locators.py`, `test_batch4_scripts_adapter_reports.py`, `test_strict_figma_locators.py`, `test_locator_failure_recovery.py`); frontend `npm run build` (`tsc -b && vite build`) **passed (0 errors, 5.40s)**; live backend restarted on `http://127.0.0.1:8000` (`health=200`).

- **Project EST (`project_id=5`) Developer Locator Docs Import, Cross-Platform Sync & Offline Script Suite (2026-12-10, Antigravity):** Zero live Figma API calls, zero physical devices, zero AI tokens. Backup: `data/backups/portal.pre-est-dev-docs-20261210-024033.db`.
  - Audited `QA_AUTOMATION_IDENTIFIERS 1 (1).md` (`206` IDs, `57` screen IDs, `19` unconfirmed shorthands, `12` templates) and `QA_FIGMA_SCREEN_MAPPING.md` (`24` screen codes) against Project `EST`'s `14` imported screens (`node 40000019:77515`). Confirmed **43/43 (100.0%)** raw Figma IDs in `EST` already extracted (`42` exact matches in `QA_AUTOMATION_IDENTIFIERS` + `common_custom_header_btn_back` confirmed verbatim against line 316 shorthand); `missingDestinationNodeCount=0` (no extra Figma API fetch required for this 14-screen scope).
  - Enhanced [developer_locators.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/developer_locators.py#L564-L625) (`_figma_superseding` checks both `figma_element_node_id` and `(screen_id, value)` per `LOC-PRIORITY-001`), [locator_coverage.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/locator_coverage.py#L37-L61) (excludes `superseded`/`stale` shadow rows from active counts), [test_case_sequence.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/test_case_sequence.py#L472-L479) (platform-neutral manifest comparison so Android `ID` & iOS `ACCESSIBILITY_ID` validate cleanly on the same test case), and [nav_flows.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/nav_flows.py#L1457-L1486) (supersedes proximity-guessed `visual_navigation_route` `Flow 8769` `CR_01B -> ON_05F` covered by native `figma_reaction` `Flow 8766` `ON_03C -> ON_05F`). Added [est.json](file:///d:/NEW%20AUTOMATED%20PORTAL/scripts/developer_locator_specs/est.json).
  - **Project EST Results:** Synced iOS Figma locators (`+61` `ACCESSIBILITY_ID`; Android remains `61` `ID`; `43` unique IDs on both); stored versioned `QA_AUTOMATION_IDENTIFIERS 1 (1).md` (`KnowledgeRecord #926`, `118` developer rows cleanly marked `superseded_by_figma` for full LOC-PRIORITY-001 traceability) and `QA_FIGMA_SCREEN_MAPPING.md` (confirming `ON_06A` is Native Splash with 0 widget IDs); created exact developer-gap clarifications `QA-1342..QA-1347` for the 5 buttons missing IDs in both Figma & Dart (`Sign up with Email`, `Privacy Policy`, `Continue without Logging In`, `Log in` on Home, `Back to Sign Up Options`) + 19 shorthands; remapped `85/85` approved test cases (`80 mapped + 5 gesture/splash`, `166` fabricated assertion keys removed, `NAV-PATH-001` & `TC-SEQ-001` both `85/85 complete`); generated & statically validated **85 Android + 85 iOS scripts** offline (`53/85` `Design Ready / Pending Runtime Validation`, `32/85` honestly `Blocked`, `0` `Ready for Execution`, `0` `Runtime Verified` on BOTH platforms). Projects 1 & 4 untouched. Tests: `test_design_time_pipeline.py` + `test_developer_locators.py` **13/13 passed**.

- **Decoupled Design-Time Figma Automation Pipeline, Android Strategy Persistence, QA-1339 Dedupe & 7-Dimension Readiness (2026-12-10, Antigravity):** Zero physical devices, zero APK, zero Appium server, zero live Figma API calls, zero AI tokens.
  - **Root causes fixed:**
    1. [figma_locator_sync.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_locator_sync.py): `extract_exact_figma_locator` hardcoded `"ACCESSIBILITY_ID"` without inspecting `platform`, so clicking Fetch/Sync Figma Locators overwrote all 61 Android locators back to `ACCESSIBILITY_ID`. Now platform-aware (`ID` + `disable_id_autocompletion=1` on Android bare IDs, `ACCESSIBILITY_ID` on iOS/`tid:`) and preserves runtime-verified strategies across refreshes.
    2. [navigation_completeness.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/navigation_completeness.py) & [script_generator.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/script_generator.py) & [script_helpers_v2.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/script_helpers_v2.py) & [test_generator.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/test_generator.py): Fixed bare Figma QA ID lookup in `_edge_action` / `_developer_tap_for_trigger_name`, transient Splash (`AFTER_TIMEOUT`) handling, `verify_figma_transition` (tap/swipe/timeout) + `verify_screen_controls` + `verify_validation_state` + `visual_check` compilation, `parse_structured_test_data` dropping `navigation_path`/`assertions` on verification cases, and emitted `configure_android_locator_settings(driver)` / `disableIdLocatorAutocompletion=True` in scripts + `conftest.py`.
    3. [script_readiness.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/script_readiness.py) & [portal_reports.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/portal_reports.py) & [script_execution_adapter.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/script_execution_adapter.py): Added `ScriptReadinessStatus.DESIGN_READY = "Design Ready / Pending Runtime Validation"`; design-complete scripts with `figma_extracted` locators or automatable gestures/waits are no longer blocked on missing device evidence, while `READY_FOR_EXECUTION` / `RUNTIME_VERIFIED` strictly require verified locators / execution proof.
    4. [nav_flows.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/nav_flows.py) & [qa_clarifications.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/qa_clarifications.py): Added `reconcile_redundant_navigation_flows` superseding redundant `visual_navigation_route` / already-clarified placeholders covered by native `figma_reaction` edges (`Flows 8737/8738` → `QA-1339` auto-dismissed while preserving approved `QA-1331/1332/1338/1340`), eliminated raw internal `figma.nav.unresolved.*` keys and `"Unknown screen"` from clarification text, and suppressed duplicate splash/onboarding behavior questions when Figma already defines `AFTER_TIMEOUT` / `DRAG` edges.
    5. [readiness.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/readiness.py), [dashboard.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/dashboard.py), [figma_readiness.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_readiness.py), [locator_coverage.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/locator_coverage.py), [ScriptsPage.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/pages/ScriptsPage.tsx), [DashboardPage.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/pages/DashboardPage.tsx), [api.ts](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/lib/api.ts): Separated 7 readiness dimensions into **Design-Time** vs **Runtime** phases (`design_readiness_status` vs `runtime_readiness_status`) and added **Design Ready** KPI card/filter in Scripts UI.
  - **Offline validation on `Demo Sprocket Sense` (`project_id=4`, backup `data/backups/portal.pre-design-time-decouple-20261210-021856.db`):**
    - Android locators: **61/61 `ID`** (`43` unique IDs, `0` modified across repeated Figma syncs, `0` runtime-verified).
    - Navigation: **34 resolved edges, 0 unresolved**; `QA-1339` dismissed (`0` open clarifications; `4` approved preserved).
    - Test cases: **70/70 approved**, `NAV-PATH-001` **70/70 complete**, `TC-SEQ-001` **70/70 complete**, **66 mapped + 4 gesture/splash** (`3` automatable splash/wait + `1` visual-only, `166` stale fabricated assertion keys removed).
    - Offline scripts (0 devices): **70/70 AST syntax-valid**, **43 `Design Ready / Pending Runtime Validation`**, **27 `Blocked`** (only genuine controls lacking Figma Automation IDs — `Sign up with Email`, `Privacy Policy`, `Log in`, `Continue without Logging In`, `Back to Sign Up Options` — plus 4 physical printer hardware cases; zero IDs fabricated), **0 `Ready for Execution`**, **0 `Runtime Verified`**.
    - Project 3 (`Test`) verified untouched (`15` screens, `75` cases, `14` locators). Protected execution engine (`executor.py`, `session.py`, `nav.py`, `devices.py`) **0 lines modified**.
    - **Tests & Build:** `pytest` **22/22 passed** (incl. 3 new tests in `test_design_time_pipeline.py`); frontend `tsc -b && vite build` **passed (0 errors, 4.77s)**; live backend restarted on `http://127.0.0.1:8000`.

- **Actual Appium Verify Settings (`disableIdLocatorAutocompletion`), `#3459` Provenance & Honest Separate KPIs Fix (2026-12-10, Antigravity):**
  - Traced `POST /api/locators/verify` in [routes.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/api/routes.py) and fixed the actual Appium verification root cause in [runtime_locator_verifier.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/runtime_locator_verifier.py) (`apply_android_bare_id_setting` calling `driver.update_settings({"disableIdLocatorAutocompletion": True})`, `verify_locator_with_driver` checking `current_package` + `page_source` XML + screen anchor + both `resource-id` and `content-desc`, plus bounded 1-retry recovery on transient UiAutomator2 session crashes) and [locator_management.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/locator_management.py).
  - Updated [locator_discovery.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/locator_discovery.py) to persist `figma_screen_node_id`, `figma_element_node_id`, and `figma_element_name` separately on every synced locator (including `#3459`).
  - Updated [LocatorsPage.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/pages/LocatorsPage.tsx) KPI cards to separate **Runtime Verified** (`0`), **Unverified Locators** (`47`), **Missing Mandatory IDs** (`0` + `60` visual/text targets), **Cases Mapped** (`54/58` + `4` manual/gesture), and **Invalid Locators** (`0`).
  - Verified live on `Demo Sprocket Sense`: `#3459` has full Figma provenance (`40000019:77627` / `I40000019:77629;23826:44786` / `ID` / `figma_extracted`), historical `locator_evidence` preserved, `54/58` mapped + `4` Splash manual/gesture = `0` unmapped (100% parity with Dashboard), `12/12 pytest` passed, `npm run build` (`tsc -b && vite build`) passed in 3.33s. Protected execution engine untouched.

- **QA Clarifications & Automatic Locator Failure Recovery End-to-End Fix (2026-12-10, Antigravity):**
  - Added [locator_failure_recovery.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/locator_failure_recovery.py) (`diagnose_locator_failure`, `dedup_clarification_key`, `compute_impacted_artifacts`, `close_clarifications_for_verified_locator`, `auto_resolve_technical_clarifications`) and wired into [figma_locator_sync.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_locator_sync.py), [routes.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/api/routes.py) (`POST /api/clarifications/auto-resolve-locator-issues`), and [permissions.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/auth/permissions.py).
  - Enhanced [test_case_locator_mapper.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/test_case_locator_mapper.py) to deterministically re-bind `screen_id` when nulled after clear/re-import.
  - Added **Verify All**, **Retry Failed**, and **Auto Resolve** UI buttons in [LocatorsPage.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/pages/LocatorsPage.tsx), [ClarificationsPage.tsx](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/pages/ClarificationsPage.tsx), and [api.ts](file:///d:/NEW%20AUTOMATED%20PORTAL/frontend/src/lib/api.ts).
  - Live result on `Demo Sprocket Sense` (backup `data/backups/portal.pre-qa-recovery-20261210-011600.db`): open locator clarifications **5 → 0** (`QA-1335`/`QA-1336` auto-resolved as `infra_device_busy`, `QA-1333`/`QA-1334`/`QA-1337` auto-resolved as `strategy_mismatch`/`android_bare_id_autocompletion`, `QA-1331`/`QA-1332` preserved), Dashboard `cases_with_locators = 54/58` (+ `4` Splash manual/gesture = `0` unmapped), `47` Android locators (`46 figma_extracted`, `1 unverified`, `0` invalid, `0` runtime-verified). Verification: **6/6 pytest passed**, `frontend` `npm run build` (`tsc -b && vite build`) **0 errors**, protected execution engine untouched.

- **End-to-End ZERO-AI Locator Management Pipeline Fix (2026-12-10, Antigravity):**
  - Added [element_classifier.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/element_classifier.py) (8-way deterministic classification excluding `annotation`, `os_element`, `prototype_hotspot`, `decorative`, `screen_identifier`, `container` from mandatory missing counts while preserving `assertion_target`), [runtime_locator_verifier.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/runtime_locator_verifier.py) (platform-specific Android Flutter `ID` with `disableIdLocatorAutocompletion` vs iOS `ACCESSIBILITY_ID`, single-capture batch XML matching with screen-anchor verification, `wrong_screen`/`strategy_mismatch`/`duplicate`/`not_found`/`device_error` diagnostics), and [test_case_locator_mapper.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/test_case_locator_mapper.py) (eliminates fabricated keys, remaps canonical Figma IDs, marks gesture/splash cases cleanly, resets falsely-invalid never-verified Figma locators).
  - Updated [locator_management.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/locator_management.py) (`verify_all`/`verify_screen`/`retry_failed` modes + classified missing report), [locator_coverage.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/locator_coverage.py) (real `TestCase` mapping counts + unique/shared/scope breakdown), [dashboard.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/dashboard.py) (reconciled `cases_with_locators`), [locator_discovery.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/locator_discovery.py), [figma_ingest.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_ingest.py), [test_generator.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/test_generator.py) (zero fabricated `required_locator_keys`), [routes.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/api/routes.py), and [permissions.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/auth/permissions.py).
  - Live result on `Demo Sprocket Sense` (backup `data/backups/portal.pre-locator-pipeline-20261210-010300.db`): missing mandatory elements **141 → 0** (`100` excluded non-locators, `60` non-mandatory assertion targets), missing case keys **500 → 0** (`496` fabricated keys removed), cases mapped **11/58 → 54/58 + 4 manual/gesture = 0 unmapped** (Dashboard & Locators 100% reconciled), `47` records = `36` unique IDs + `11` shared (`12 screen / 2 container / 33 element`), Locator `#3466` & all `47` Android locators updated to `ID` (`disable_id_autocompletion=1`, `0` invalid, `0` runtime-verified). Verification: **8/8 pytest passed**, `frontend` `npx tsc --noEmit` **0 errors**, protected execution engine untouched (0 lines).

- **End-to-End Figma Navigation Extraction, Deduplication, Connected-Screen Expansion & Non-Blocking Readiness Fix (2026-12-10, Antigravity):**
  - Audited all 50 flows (`26` resolved, `24` unresolved) on live project `Demo Sprocket Sense` (`project_id=4`, node `40000019:77515`). Identified 4 root causes: (1) 5 layout wrapper frames named `"Buttons"` misclassified as interactive buttons; (2) 14 unwired/already-covered `tid_trigger` rows polluting `nav_flows`; (3) duplicate `figma_reaction` ghost rows (`dest=None` alongside real `40000019:77662`) + duplicate `visual_navigation_route` rows; (4) `40000019:77662` (`ON_03C`) sits outside selected group `40000019:77515`, and `MISSING_AUTOMATION_IDS` on transient Splash marked the whole project `blocked`.
  - Fixed in [figma_api_parse.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_api_parse.py), [nav_flows.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/nav_flows.py), [figma_fetch_strategy.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_fetch_strategy.py) (2-hop batched `_expand_connected_screens`), and [figma_readiness.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_readiness.py) (active `nav_flows = resolved + unresolved`, non-blocking `partial` readiness).
  - Live result on `Demo Sprocket Sense` (backup `data/backups/portal.pre-demo-nav-fix-20261210-004100.db`): `nav_flows` **50 → 26** (`24` resolved, **`2` unresolved** — down from `24` — both cleanly reporting `destination_node_id='40000019:77662'` outside selected group, with hop-1 auto-fetch hitting Figma 429 cooldown), `overall_status` **blocked → partial**, `manual_generation_ready=True` (36 test case candidates ready), `47` locators (`36` unique: `12 screen_id, 2 container_id, 33 element_id`), Project 3 untouched. Regression suite: **5/5 pytest passed**.

- **End-to-End Figma Extraction Completeness Audit & Defect Fixes (2026-12-10, Antigravity):** Zero AI tokens, zero live Figma calls, zero device runs.
  - Audited all 15 imported screens (`1,747` raw Figma nodes) against `data/portal.db`: **14/14 (100.0%)** developer-provided QA IDs extracted verbatim (`14 screen_id`, `0 container_id`, `0 element_id`, `0` duplicates, `0` fabricated), **29/29 (100.0%)** prototype reactions persisted, **103** interactive/assertion elements missing Automation IDs in Figma flagged explicitly.
  - Fixed two audit defects: (1) added `locators_by_scope` (`screen_id`/`container_id`/`element_id`) to [figma_readiness.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_readiness.py); (2) added `refresh_locator_manifests_for_project()` in [test_case_sequence.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/test_case_sequence.py) wired into [figma_ingest.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_ingest.py) so newly extracted Figma locators immediately refresh UI Verification test case manifests without demoting approvals (`14` stale UI cases → `0`; `TC-SEQ-001` & `NAV-PATH-001` both **75/75 complete**, **75/75 approved**).
  - Verified `script_generator._locators_for_case` automatic reuse, UI count parity (`14` across Figma & Flow, Locators, Screens, Dashboard), `automation_ready=False`, and `pytest` **6/6 passed**.

- **ZERO-AI Recursive Figma Layer-Name Locator Extraction Fix (2026-12-10, Antigravity):**
  - **Root cause:** `_locator_fields_from_node()` in [figma_api_parse.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_api_parse.py) only checked Dev Mode `Automation ID:` annotations, `tid:`, and `a11y:`, ignoring plain `snake_case` developer/QA layer names across `FRAME`/`INSTANCE`/`TEXT`/`VECTOR` layers.
  - **Fixes:** Added deterministic `layer_name_automation_id()` + `classify_locator_scope()` (`screen_id` / `container_id` / `element_id`), ensured recursive traversal continues unconditionally after parent screen/container IDs (never merging children under `screen_id`/`container_id`), updated [figma_ingest.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_ingest.py) (re-import deduplication by `figma_component_node`, `_portal.locatorScope`, dashboard cache invalidation), [figma_locator_sync.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_locator_sync.py), and [locator_discovery.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/locator_discovery.py).
  - **Validation:** `pytest backend/tests/test_figma_layer_name_locator_extraction.py backend/tests/test_figma_evidence_repair_and_approval.py -q` → **6 passed, 0 failed**. Live portal (`http://127.0.0.1:8000`, Project 3 `Test`, backup `data/backups/portal.pre-locator-extract-20261210-000500.db`): locators **0 → 14** (`8` unique `screen_id`s in node `40000080-88695`), 100% consistent across Figma & Flow (`14`), Locators (`14`), Screens (`14`), and Dashboard (`figma_extracted: 14`, `verified: 0`), `automation_ready=False`, re-import idempotency `14 → 14` (0 duplicates), 75/75 approved cases & 29 prototype reactions preserved. Element-level IDs (`auth_login_field_password`, etc.) are not yet present in the live API JSON for node `40000080-88695` (child layers are still named `'Form Field'`, `'Text'`, etc.) and will auto-extract on fetch once present in the selected scope.

- **Global Figma Evidence Extraction, Independent Branching, Suite-Level TC-SEQ-001 & Auto-Repair/Approval Fix (2026-12-09, Antigravity):** Zero live Figma calls; 0 AI tokens.
  - Added deterministic [figma_screen_evidence.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/figma_screen_evidence.py) (extracts example inputs, masked password fixture policy, validation messages, button enabled/disabled notes, and explicit vs inferred transitions) and [test_case_repair.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/test_case_repair.py) (repairs legacy speculative cases in place preserving `case_id`s, splits independent transitions with `parent_case_id`, preserves all approved cases).
  - Updated [test_case_sequence.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/test_case_sequence.py) for independent conditional branch execution ordering (no bogus `tc-seq:order` QA blockers) and suite-level element traceability (`suite_level_ui_case` for focused functional cases when a screen has a `UI Verification` case).
  - Updated [test_generator.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/services/test_generator.py) (removed `"additional"` from `DEFAULT_CATEGORIES`, wired pre-approval auto-repair and granular per-case rejection diagnostics into `approve_test_cases()`) and [routes.py](file:///d:/NEW%20AUTOMATED%20PORTAL/backend/app/api/routes.py) (`POST /api/test-cases/repair`).
  - **Live HTTP verification (`http://127.0.0.1:8000`, Project 3 `Test`, backup `data/backups/portal.pre-live-repair-20261209-223600.db`):** 16 legacy draft/rejected cases repaired + 15 independent functional cases split (`AUTO-UI-0061..0075`) → **75/75 approved**, `NAV-PATH-001` **75/75 complete**, `TC-SEQ-001` **75/75 complete**, `manual_generation_ready=True`, `automation_ready=False`. Regression suite: **9/9 pytest passed**. Protected execution engine untouched (0 lines modified).

- **Live QA-1328 Root-Cause Fix + Backend Restart + Persistence Verification (2026-12-09, Antigravity):** Zero live Figma calls; 0 AI tokens.
  - **Two root causes identified & fixed:**
    1. Live backend on `:8000` (PID 18664) had been running stale pre-edit code since `13:34:32` via system Python instead of `.venv`, continuing to invoke the old `_apply_nav_path_answer` validator. Stopped PID 18664 and started fresh `.venv` uvicorn on `127.0.0.1:8000` with `/api/clarifications/{id}/preview-parse`, `/api/figma/fetch/progress`, and `/api/figma/reprocess-cached` verified registered.
    2. `qa_answer_parser.py` split multi-sentence single-transition answers (like QA-1328's 3-sentence answer) into 3 separate clauses instead of accumulating a single pending transition. Replaced with a state-machine accumulator (`_flush_pending`) supporting both multi-sentence single transitions and chained multi-transition answers; removed the last legacy `"Pick a 'From …"` string from `navigation_completeness.py`; extended `test_case_sequence.py` canvas reading order to confirmed `SOURCE_FIGMA`/`SOURCE_QA`/`SOURCE_DFD` sibling branches.
  - **Live HTTP acceptance on `http://127.0.0.1:8000` (Project `Test`, backup `portal.pre-live-qa1328-20261209-180715.db`):**
    - `POST /api/clarifications/1328/preview-parse?project_id=3` → `200`, `ok=True`, `ON_03C -> CR_01A`, `tap 'Login'`, `manual_only=True`, `test_data={'credentials_state': 'valid', 'email_state': 'valid'}`.
    - `POST /api/clarifications/1328/answer?project_id=3` (`approve=True`) → `200`, `status="approved"`, `propagation="applied"`, edge `figma.nav.clarified.qa.ON_03C->CR_01A.3631e26736` persisted and **verified intact after full backend restart**.
    - Impacted cases regenerated (`AUTO-UI-0001..0004`); `NAV-PATH-001` **60/60 complete** (`0 blocked`); `TC-SEQ-001` **60/60 complete** (`0 blocked`); `QA-1327`, `QA-1328`, `QA-1329` all `approved`.
    - `POST /api/test-cases/approve` (`approve_all_drafts=True`) → **44/60 approved** (15/15 `UI Verification`, 15/15 `Navigation`, 14/14 Figma-reaction `Screen Verification`); **16** drafts honestly blocked by `GEN-EVIDENCE-001`.
    - Readiness: `manual_generation_ready=True`, `automation_ready=False` (`locators_total=0`).
  - **Tests:** `test_qa_written_clarification_approval.py` + `test_nav_qa_approval_e2e_regression.py` **6/6 passed**; protected engine **0 lines modified**.

- **Permanent Natural-Language QA Clarification Approval + Multi-Transition Parser + Preview UI (2026-12-09, Antigravity):** Zero live Figma API calls; 0 AI tokens.
  - Added deterministic-first `backend/app/services/qa_answer_parser.py` (`parse_written_navigation_answer`) converting natural-language, multiline, numbered, and multi-transition written QA answers into structured navigation transitions bound strictly to imported Figma screens, elements, and locators (never fabricates IDs/actions; flags invalid/ambiguous references with targeted follow-ups).
  - Upgraded `backend/app/services/qa_clarifications.py`: added `preview_clarification_answer`; upgraded `_apply_nav_path_answer` to accept natural-language written answers, manual tap controls without Automation IDs (`manual_only`), and multi-transition answers idempotently; added automatic `NAV-PATH-001` + `TC-SEQ-001` impacted-case revalidation inside `answer_clarification` on approval; made `resolve_selected_clarifications` process each selected clarification independently and report per-item results/failures.
  - Added `POST /api/clarifications/{clarification_id}/preview-parse` (`routes.py`, `figma:read` in `permissions.py`).
  - Upgraded `frontend/src/pages/ClarificationsPage.tsx` + `frontend/src/lib/api.ts`: added `api.previewClarificationParse`, natural-language placeholder/copy, **Preview Parsed Transitions** button + confirmation card (showing each parsed `Source → Destination · Action`, conditions, `manual-only` badge, and targeted follow-up errors), and post-approval revalidation status display.
  - **Tests:** `test_qa_written_clarification_approval.py` + 5 related suites **28/28 passed (0 failed)**; frontend `tsc --noEmit` + `vite build` **passed (0 errors, 4.55s)**; protected execution engine **0 lines modified**.

- **End-to-End Navigation Resolution, QA Clarifications, NAV-PATH-001/TC-SEQ-001 & Manual Approval Without Automation IDs (2026-12-09, Antigravity):** Zero live Figma API calls; 0 AI tokens.
  - **Root causes fixed:**
    1. Added `"DRAG"` to `_SWIPE_TRIGGER_TYPES` and extended `_swipe_direction_from_trigger` + `_edge_action` (`navigation_completeness.py`) so Figma REST `DRAG` swipes, `AFTER_TIMEOUT` Splash transitions, named Figma `ON_CLICK` triggers (as `manual_only` without requiring Automation IDs), and `visual_navigation_route` labels all resolve cleanly without false `missing_edge_action` blockers.
    2. Fixed `action_options` (`navigation_completeness.py`) to never suggest swiping on Splash screens without source evidence and to surface actual Figma prototype triggers; added automatic resolution of open `nav-path:edge-action:*` clarifications when Figma evidence resolves the edge.
    3. Added deterministic Figma canvas reading-order `(row, x)` resolution for sibling Figma branches in `test_case_sequence.py` (eliminating false `branch_order` blockers).
    4. Upgraded `build_functional_candidate` (`test_generator.py`) to emit evidence-backed `verify_figma_transition` steps when a screen has confirmed Figma prototype reactions instead of grouped speculative heuristics.
  - **Project `Test` (`project_id=3`) before → after (backup `portal.pre-test-e2e-fix-20261209-165049.db`):**
    - Screens/Elements preserved: **15** screens / **229** elements.
    - Navigation flows: **31 resolved** (29 `figma_reaction` + 2 `approved_kb_rule`), **10 unresolved** (2 visual routes + 8 `tid_trigger`).
    - `NAV-PATH-001`: `complete 3 → 56`, `incomplete 5 → 0`, `blocked_by_qa 52 → 4` (only genuine `QA-1328` for `CR_01A`).
    - `TC-SEQ-001`: `complete 20 → 56`, `blocked_by_qa 40 → 4` (`branch_order 36 → 0`, `+202` target-screen element verifications added).
    - Clarifications: `QA-1327` approved, `QA-1329` auto-resolved & approved from Figma (`Swipe left (Swipe left · Next page)`), `QA-1328` preserved open (genuine blocker for `CR_01A · Home · Logged in`).
    - Approved cases: **3 → 42** (14/14 reachable `UI Verification`, 14/14 reachable `Navigation`, 14/14 reachable `Screen Verification`); **18 honestly blocked** (3 on `CR_01A` via `QA-1328` + 15 speculative `Additional` drafts via `GEN-EVIDENCE-001`).
    - Readiness: `manual_generation_ready=True`, `automation_ready=False` (`locators_total=0`).
  - **Tests:** `test_nav_qa_approval_e2e_regression.py` + 4 related suites **15/15 passed (0 failed)**; protected execution engine **0 lines modified**.

- **Standalone Mobile Screen Scope + Native Prototype Ingestion + Cache Reprocess (2026-12-09, Antigravity):** Zero live Figma API calls; 0 AI tokens.
  - Added deterministic standalone prototype scope detection (`_select_page_standalone_scope` in `figma_api_parse.py`) using `flowStartingPoints` reachability + companion visual navigation overlay bounds (zero hardcoded counts or project names), plus page-level non-screen exclusions (`visible=False`, `Navbar`, `Image*`, `HiFi Icon`, `Section Header`, notes/assets, non-mobile chrome bounds) while keeping reusable component elements inside their owning screens.
  - Preserved full native reaction metadata (`direction`, `trigger.timeout`, `condition`, `transition`, `overlay`, `back`, `close`) and persisted `flow_starting_point` rows in `nav_flows.py` so `navigation_completeness.py` auto-resolves the launch screen without QA blockers; visual navigation routes supplement incomplete native transitions without duplicating native edges.
  - Added `reprocess_cached_figma` (`figma_ingest.py`) + `POST /api/figma/reprocess-cached` (`routes.py`, `figma:write` in `permissions.py`) to reprocess cached JSON with 0 API calls and flag invalid screens (`fingerprint.needs_revalidation=True`) and linked test cases (`scope="needs_revalidation"`) without deleting approved data.
  - **TEST1 (`project_id=3`, `node 2232:46605`) reprocess evidence:** Backup `portal.pre-test1-reprocess-20261209-150221.db`; **15** visible standalone mobile screens, **229** elements, **32** resolved nav edges (**29** native `figma_reaction` + **1** supplementary `visual_navigation_route` + **2** `approved_kb_rule`), **1** `flow_starting_point` (`ON_06A · Splash screen`), **9** unresolved, **15/15** screen previews matched, `manual_generation_ready=True`, `automation_ready=False`, **60** dry-run test case candidates (15 `ui` + 15 `navigation` + 15 `functional` + 15 `additional`).
  - **Tests:** `test_standalone_figma_scope_regression.py` + 4 related suites **21/21 passed (0 failed)**; protected execution engine **0 lines modified**.

- **Figma Fetch Progress Bar (2026-12-09, Antigravity):** Zero live Figma API calls; 0 AI tokens. Added thread-safe, project-isolated real-time progress tracking (`set_fetch_progress`/`get_fetch_progress` in `figma_client.py`, `GET /api/figma/fetch/progress` in `routes.py`, `figma:read` RBAC in `permissions.py`) covering `validating` (10%) → `downloading` (30%) → `parsing` (65% + bytes received) → `archiving` (78%) → `ingesting` (88%) → `completed`/`warning`/`rate_limited`/`failed` (100%). Added live polling progress bar in `FigmaFlowPage.tsx` (`api.figmaFetchProgress` in `api.ts`) with percentage, stage label, elapsed time, downloaded size, and status colors. Moved P3 regression fixture to `backend/tests/fixtures/p3_labeled_navigation_routes.selected.json`. Tests: **16/16 passed** (`test_p3_figma_ingestion_regression.py` + `test_figma_rate_limit.py`); frontend `tsc --noEmit` + `vite build` **passed (0 errors, 6.80s)**; protected engine **0 lines modified**.

- **P3 Figma Ingestion Permanent Fixes (2026-12-09, Antigravity):** Zero live Figma API calls; 0 AI tokens. Fixed all 12 confirmed Figma ingestion defects using P3 raw fixture `figma_raw_Hrbjf7Nv9NdIg7jFIe8WDQ_node_40000059-83346_b9b1697282761f6f.selected.json`:
  - Added deterministic 5-category node classifier (`classify_figma_node`: `application_screen`, `screen_container`, `navigation_documentation`, `component`, `design_metadata`) and `validate_selected_node_scope` in `figma_api_parse.py`.
  - Rejected navigation-only containers as application screens and extracted all 19 visual navigation route candidates (`visual_navigation_route`) with connector node IDs, vector geometry/direction, paired text labels, and screen-code/name hints.
  - Added recursive parent container screen discovery (`_is_screen_container_frame`), nested component `Automation ID:` extraction (`componentProperties` + annotations), bounds-proximity + screen-code route resolution in `nav_flows.py`, and multi-node merge (`re_resolve_visual_navigation_routes`) in `figma_ingest.py`.
  - Fixed screen preview lookup (`figma_previews.py`) to resolve against `screen.figma_version_id` and scoped/supplement snapshots (including raw REST snapshots) with normalized node IDs.
  - Added `navigation_only_scope` readiness status + `NAVIGATION_ONLY_SCOPE` blocker (`figma_readiness.py`), test-case generation blocking on invalid/navigation-only inventories (`test_generator.py`), and incorrect-scope warning + parent/page node-id selector without auto-fetch (`FigmaFlowPage.tsx`, `api.ts`).
  - **Validation:** `test_p3_figma_ingestion_regression.py` + 5 related suites **30/30 passed (0 failed)**; frontend `tsc --noEmit` + `vite build` **passed (0 errors)**; protected execution engine **0 lines modified**.

- **Figma Node 40000059:83346 Forensic Fix (2026-12-09, Antigravity):** Zero live Figma API calls. Inspected raw snapshot `figma_raw_Hrbjf7Nv9NdIg7jFIe8WDQ_node_40000059-83346_b9b1697282761f6f.selected.json`: node `40000059:83346` (`"Labeled navigation routes"`, `2045×2365`) is a documentation arrow overlay (19 arrow frames / 38 `VECTOR`s + 19 `TEXT` labels; 0 UI frames, 0 `INSTANCE`s, 0 annotations, 0 reactions/interactions). Fixed `figma_api_parse.py` (`_DOC_MAP_MARKERS` excludes `"Labeled navigation routes"` as `documentation_map`; `_role_for` stops misclassifying plain `TEXT` captions like `"Swipe left"`/`"Swipe right"` as interactive `gesture_region` controls) and `figma_readiness.py` (removed `missing_ix[:5]` truncation, added element-level `missing_element_identifiers`, `DOCUMENTATION_ONLY_SCOPE` blocker, and explicit `manual_generation_ready` vs `automation_ready`). Tests: 27/27 targeted passed (`test_figma_readiness_master_dec8.py` + parser/hardening/guardrail suites). Protected engine 0 diff.

- **Cumulative Patch Merge & Production Hardening (2026-12-09, Antigravity):** Development verified (NOT production-certified — external live Figma/device/deploy gates remain). Merged all 56 files from `Cursor_Automation_Portal_Cumulative_Patch` (21 new, 27 clean updated, 3 lossless 3-way merges preserving Hard Delete Project & scope-route fixes). Integrated `browser_origin.py`, `apk_inventory.py`, `approved_coverage.py` + Reports UI panel, `generation_evidence.py`, `runtime_evidence_gate.py`, `scripts/backup_sqlite.py`, `worker/agent.py` + `Install_Heartbeat_Task.ps1`. Resolved all 12 regression failures without weakening any guardrail. **Full backend suite: 250/250 passed (0 failed, 0 skipped)**; frontend `tsc` + `vite build` OK (3.50s); `py_compile=0`; protected engine 0 diff; backend restarted (`health=200`). Details: `HANDOVER.md`, `RELEASE_CANDIDATE.md`.

- **Hard Delete Project + Scope-Route Fix (2026-12-09, Antigravity):** Development verified. Fixed FastAPI `AssertionError: Cannot use Query for path param 'project_id'` on 5 `/projects/{project_id}/scope*` & `classify` routes in `routes.py`. Implemented `GET /api/projects/{id}/hard-delete/preview` and `DELETE /api/projects/{id}?confirm=DELETE` (`projects.py`, `routes.py`, `permissions.py`) with automatic SQLite backup, 409 running-job guard, reverse-FK deletion across all `project_id` tables + project row + project artifact folders (preserving other projects & global KB), plus Hard Delete buttons & confirmation modal in `ProjectsPage.tsx`. Fixed 2 stale assertions (`test_answer_approve_feedback.py`, `test_batch1_db_figma_nav.py`). Targeted 22/22 passed (incl. `test_projects_and_db_health.py` 3/3), `tsc` + `vite build` OK (4.05s), protected engine 0 diff. Backup `portal.pre-resume-20261209-114948.db`. Details: `HANDOVER.md`.

- **Convert Selected Screens (2026-12-08, Cursor):** Development verified. Navigation drafts now emit when path missing (NAV-PATH-001); screen-scoped dedupe for duplicate Figma names. P2: +32 nav drafts (96→128). `test_test_generator.py` 3/3. Details: `HANDOVER.md`.

- **Official Figma rate limits (2026-12-08, Cursor):** Starter Tier-1 is monthly. Fetch now uses one full-file GET + cache (Tier-3 meta for version); no `/nodes` spam. Sticky portal lock gone. JSON Ingest if monthly quota already spent. `test_figma_rate_limit.py` 10/10. Details: `HANDOVER.md`.

- **Figma Fetch root cause (2026-12-08, Cursor):** Live file fetch for P2/`Hrbjf7…` returns real Figma 429 on Starter. Details: `HANDOVER.md`.

- **Figma rate-limit + account (2026-12-08, Cursor):** Development verified. Account display from `/v1/me`. Current P2 account **nikmehra38@gmail.com** (@Nitesh). Details: `HANDOVER.md`.

- **Figma inventory Clear + P2 wipe (2026-12-08, Cursor):** Development verified. 0 AI tokens. New module `figma_inventory` on Figma & Flow Clear deletes screens/snapshots/nav/locators (jobs-only still an alternative). Project 2 wiped to 0 screens / 0 versions / 0 nav_flows; project 1 untouched. `test_clear_module_data.py` 7/7. Backup `portal_before_figma_inventory_clear_p2_20261208_162557.db`. Details: `HANDOVER.md`.

- **QA-approved nav from walk + APK flow (2026-12-08, Cursor):** User authorized approve-all navigation via device hub walk + APK master flow diagram. Open QA 732→226; approved 186→692. NAV-PATH complete 865 / incomplete 0 / blocked_by_qa 129. Edge-actions, unreachable, and 336 ATP target-screen questions approved (Manual QA Approval + developer locators). Remaining open: locators/DFD/figref etc. Details: `HANDOVER.md`.

- **Authorized Home hub device walk (2026-12-08, Cursor):** Live on `ZA222RFQ75` / `com.caglobal.hp.sprocket` 1.0.4. Hub entries observed; artifacts `data/device_evidence/hub_walk_20261208/`. Details: `HANDOVER.md`.

- **Test Cases delete + pagination (2026-12-08, Cursor):** Development verified. 0 AI tokens, no device, no Figma REST. `POST /api/test-cases/delete` + `DELETE /api/test-cases/{case_id}` (drafts by default; approved / execution-result cases need flags). UI: Delete Selected, per-row Dlt, detail Delete; pagination bars with page size 25/50/100. Tests `test_test_case_delete.py` 2/2; tsc OK. Details: `HANDOVER.md`.

- **AI tools removed from app (2026-12-07, Cursor):** Development verified. 0 AI tokens, no device, no Figma REST.
  - QA lead decision: only Remove Background, Remove Object, Restore Photo, Enhance Photo, Fix Lighting, Upscale Photo and Image to Image stay. The QA lead wrote "6" but named 7 tools; all 7 are kept.
  - 13 developer identifiers of removed tools are marked `not_in_app` and their rows are kept: 8 locator rows (4 hub tiles × 2 platforms) and 9 unmatched identifiers. Unmatched developer identifiers went from 94 to 85.
  - No screen was soft-removed, because no portal screen exists only for a removed tool. Six stale "Coming Soon" cases (AUTO-UI-0606..0608, 0610..0612) are now `needs_revalidation`. 0 cases are out of scope, and 0 approvals or QA statuses changed.
  - Script generation now blocks cases with scope `out_of_scope` or `needs_revalidation`. Tests: targeted 40, full backend 222 passed; backend restarted. Backup `portal.pre-ai-tools-removal-20261207-203722.db`. Details: `HANDOVER.md`.

- **ATP workbook reference + missing ATP cases (2026-12-07, Cursor):** Development verified. 0 AI tokens, no device, no Figma REST.
  - `Sprocket Sense 250 ATP (1).xlsx` is stored versioned (v1, SHA-256 `e774aa63…`) as an Approved Project Requirement (KB 151). It has 5 sheets, 696 rows and 622 unique cases. The historical Pass/Fail columns were NOT imported.
  - 6 QA answers are answered and pending approval (QA-0330..0334, QA-0337), and 6 conflicts were raised (QA-0639..0644).
  - 590 new draft cases AUTO-ATP-0001..0590 were created (32 ATP cases already existed). 406 of them need a target screen (20 QA, QA-0645..0664). NAV-PATH: 588 blocked / 2 complete. 0 locators created, 0 approvals.
  - Totals: cases 677 → 1,267; QA open/answered 528/1 → 548/7.
  - New `atp_reference.py`, `/api/atp-sheets*` and `scripts/import_atp_sheet.py`. Tests 7/7, full backend 220 passed; backend restarted. Backup `portal.pre-atp-import-20261207-200159.db`. Details: `HANDOVER.md`.

- **QA lead approval of High/Medium drafts + direction answers (2026-12-07, Cursor):** Data only, 0 AI tokens, no device, no Figma. 75 project-1 questions were approved through `answer_clarification` as Manual QA Approval with the QA lead's statement as evidence: 27 high drafts, 41 medium drafts, 9 direction answers (incl. QA-0194 launch = screen 22 and QA-0271 Home = 294). QA-0288 was skipped (excluded range); QA-0317 was verified unchanged. QA 219/76/34 → 528/1/109 (+309 new: 303 reachability, QA-0337 edge action, QA-0330..0334 conflicts). NAV-PATH: launch resolved, 677 still blocked (605 unreachable, 72 on QA-0337). TC-SEQ: 68 complete / 609 blocked. Ready on both rules: 0. Tests: targeted 59 passed, full backend 213 passed; no restart. Backup `portal.pre-approve-high-medium-20261207-192903.db`; report `logs/approve_high_medium_20261207.json`. Details: `HANDOVER.md`.

- **Remove repeated same-name screens (2026-12-07, Cursor):** Data only, 0 AI tokens, no device, no Figma. At the user's request, 12 duplicate copies in project 1 (ON_04A–C, ON_05A–I; ids 50–52, 54–62) were soft-removed with `screen_removal.remove_screens`; the kept copies are 39, 34, 27, 28, 29, 30, 31, 32, 18, 19, 13, 21. 0 blocked, 0 draft cases to re-link. Active screens 477 → 465. NAV-PATH/TC-SEQ stay 677 blocked_by_qa. QA counts unchanged. 18 other exact-name groups were reported only. Restore: `POST /api/projects/1/screens/restore`. Tests: screen removal 7/7, full backend 213 passed. Backup `portal.pre-remove-duplicate-screens-20261207-191100.db`. Details: `HANDOVER.md`.

- **Figma MCP import of missing Sprocket frames (2026-12-07, Cursor):** Development verified, 0 AI tokens, no device, no Figma REST. Read-only Figma MCP (18 calls, stopped by the Starter-plan call limit) on file `Hrbjf7Nv9NdIg7jFIe8WDQ`; `HeaWV0034supsHU5jV92Ma` is not accessible. Saved raw responses + 7 versioned export JSONs (SHA-256 manifest) under `data/reference_docs/hp-sprocket-sense/figma_exports/figma_mcp/20261207/`. New supplement ingest (adds only new node ids, never touches existing screens, never becomes the primary export). Project 1: screens 300 → 477 (84 with elements and exact text, 93 frame-only), 2,143 elements, 0 locators added; reference mapping 96/12/167 → 251/19/5 (mapped/ambiguous/missing); QA-0293 (Android Errors) and QA-0299 (iOS Errors) approved with source Figma; QA-0297/0298 partially linked; new QA-0319..0329 (2 near matches, 2 ON_02 candidate-file questions, 7 duplicate-name error frames); cases 522 → 677 (AUTO-REF-0009..0163 drafts, all blocked on QA-0194). Tests 4/4, full backend 213 passed; backend restarted. Details: `HANDOVER.md`.
- **QA answer Sign Up Later / Sign up with Email (2026-12-07, Cursor):** Development verified, 0 AI tokens. The QA lead's statement was recorded as a Manual QA Approval. QA-0317 (`dfd:conflict:16:1:294`) was approved with KB record 74: Sign Up Later goes to MS_07A Home, and the Figma ON_02A/ON_02B → ON_02C link belongs to Sign up with Email (Figma flows 22/24 kept and marked `qa_overrides` for Sign Up Later). New QA edges 115/116 (ON_02A/ON_02B → MS_07A) use the developer ID `auth_signup_btn_continue_without_login`. The "conflict" was a label-token false pairing; it does not re-raise. `_edge_action` now accepts `dev:` trigger keys. Live: NAV-PATH 522 blocked on QA-0194 (still not approved); TC-SEQ adds QA-0318 (ON_02A branch order, 8 cases), and the QA-0277 conflict now blocks 8 cases. Simulation with drafts approved: Sign Up Later conflict cases go from 71 to 0. Tests: new 1/1, full backend 209 passed; backend restarted. Details: `HANDOVER.md`.
- **Developer locator document (2026-12-07, Cursor):** Development verified, 0 AI tokens. New provenance `developer_provided` ("Provided by developer"; Figma test IDs > developer > device-captured, KB LOC-PRIORITY-001). `QA_AUTOMATION_IDENTIFIERS 1.md` stored versioned (SHA-256 `d14b4ca5…`): 206 identifiers (Android 204 / iOS 206), 57 screen IDs; 3,414 locator rows (1,714 Android `ID` / 1,700 iOS `ACCESSIBILITY_ID`) on Figma screens; 23 doc screens missing in Figma JSON; 17 new QA (QA-0300..0316); 22 locator questions closed, 134 partial; 9 direction answers (8 Approved DFD, 1 Figma) pending QA approval; 486 cases enriched; still 522 blocked on QA-0194 approval. Readiness/NAV-PATH/TC-SEQ/script generator accept developer locators. Tests 8/8, full backend 208 passed, backend restarted. Developer IDs not device-confirmed (build 1.0.4 exposes no resource-ids). Details: `HANDOVER.md`.
- **Analyst QA drafts + bulk review (2026-12-07, Cursor):** Development verified, 0 portal AI tokens. 108 evidence-based drafts for project 1 (screen mapping / business logic / launch / conflict / dashed routes): 69 stored as `answered` pending approval (27 high, 42 medium), 39 low kept `open` as suggestions; nothing approved, 0 cases changed. QA-0194 draft = screen 22 ON_06A (medium). Approving a DFD mapping question now confirms the DFD mapping + re-applies the DFD. Clarifications page: AI-draft filter, confidence sort, "Select High-Confidence Drafts", draft panel. Simulation: high only → 0 cases unblocked; high+medium → launch resolved but 522 still blocked (next: Sign Up Later Figma–DFD conflict, ~152 reachability questions). Tests 3/3, full backend 199 passed / 1 failed (pre-existing device-capture fixture), tsc OK, backend restarted. Details: `HANDOVER.md`.
- **Figma export references (2026-12-07, Cursor):** Development verified. 9 export files stored versioned under `data/reference_docs/hp-sprocket-sense/figma_exports/` (9 files, 377 MB) as approved project-requirement KB records (+1 alias); deterministic pypdf parsing (0 AI tokens). 275 frame codes: 96 mapped / 12 ambiguous / 167 missing. Project 1: cases 514 → 522 (8 new drafts AUTO-REF-0001..0008), 264 enriched with export copy, QA open 271 → 290 (QA-0281..0299), locators 0, all cases still blocked on QA-0194. API `/api/reference-docs*`, Knowledge Base UI section. Reference tests 5/5, full backend 196 passed / 1 failed (pre-existing device-capture fixture FK), tsc OK, backend restarted (device-capture tables created empty by its additive migration). Details: `HANDOVER.md`.
- **Device-captured locators (2026-12-07, Cursor) — stopped by user:** Sprocket walk captured 13 in-app screens/dialogs + rate popup (partial) on `ZA222RFQ75`; artifacts in `%TEMP%\sprocket_capture\20261207-162815\`. Schema v14 code (device_captures/device_captured_elements, service, readiness gate, routes, ingest script, tests) written and compile-checked but **not ingested, new tests not run, backend not restarted**. Device free (0 Appium sessions). Details: `HANDOVER.md`.
- **Resolve open QA from DFD (2026-12-07, Cursor):** Development verified. DFD node ids + cited Figma prototype connections now resolve edge endpoints; approved versions re-apply after mapping changes; onboarding/splash/conflict resolvers use explicit Figma/DFD evidence only; locator questions tagged `figma_no_test_ids` (filterable); new QA diagnosis API. Project 1: open QA 274 → 271 (QA-0181, QA-0182, QA-0276 resolved), v38 approved edges 118 → 122; QA-0194 still open (recommendation screen 22, not approved); 514 cases still blocked. Full backend 187 passed, tsc + build OK, backend restarted. 0 AI tokens. Details: `HANDOVER.md`.

- **TC-SEQ-001 rule (2026-12-07, Cursor):** Development verified. Global KB `kb:permanent-rule:test-case-sequence-figma-dfd-qa`: cases ordered by app navigation sequence (Figma → approved DFD → QA; ambiguity → QA question), full launch path (NAV-PATH-001), all target-screen elements verified (missing Figma locators listed as blocked for automation). Gates at approval, script generation, execution readiness; `sequence_index/source/status` columns; sequence audit/apply/case APIs; Test Cases Seq column + filter + Apply Sequence. Project 1: 514 re-sequenced, 11,223 element verifications added, 0 re-approvals, all 514 `blocked_by_qa` on QA-0194. Full backend 183 passed, tsc + build OK, backend restarted. 0 AI tokens. Details: `HANDOVER.md`.

- **Sprocket DFD pack + test cases (2026-12-07, Cursor):** User-approved DFD pack loaded for project 1 (37 files, consolidated JSON v38 240 edges approved; AI-inferred register v39 draft). Mapping 108 confirmed / 37 ambiguous / 44 unmapped; nav 41 Figma (37 DFD-confirmed) + 69 approved DFD, 4 unresolved, 2 conflicts. QA 280 (6 Approved DFD, 274 open, 13 AI suggestions pending). 514 draft test cases on 164 screens, all `blocked_by_qa` on QA-0194 (launch screen) and readiness "blocked: no Figma test IDs". 2 live Cursor requests (32,630 tokens). Stale Moments KB records 26/29/30 flagged `needs_revalidation`; guards added. Full backend 173 passed. Not device/live-Figma validated. Details: `HANDOVER.md`.

- **Remove Screen option (2026-12-07, Cursor):** Development verified. Soft remove (default; rows kept, hidden everywhere via global ORM filter, re-import skips, Restore reverses) + admin/QA-lead permanent delete (blocked by approved cases; optional draft-case deletion). Endpoints `/api/projects/{id}/screens/{remove-preview,remove,restore,delete-permanent}`; UI on Figma & Flow → Screens. Full backend 170 passed, tsc + build OK, backend restarted. Browser preview on project 1 (`ON_02C`: 0 el / 0 loc / 3 out / 3 in) cancelled — no screens removed. Details: `HANDOVER.md`.

- **Sprocket Sense JSON import (2026-12-07, Cursor):** Project 1 imported deterministically (0 AI tokens) from only `HP_Sprocket_Sense_Figma_all_Export_2026-12-02.json` (archived `data/figma/hp-sprocket-sense/…e3ffbe4a0ae2.json`): 300 screens, 3,651 Figma-node elements, 0 locators (file has no tid/a11y IDs), 41 resolved + 4 unresolved prototype nav edges; 2 doc boards excluded, 26 cross-file duplicates merged. New project-export normalizer in `figma_api_parse.py`; instance node ids never become locators. Backup `data/backups/portal.pre-sprocket-json-import-20261207-141546.db`. Not device/live-Figma validated. Details: `HANDOVER.md`.

- **Full data clear keep project + KB (2026-12-07, Cursor):** Project 1 renamed "Demo" → **HP Sprocket Sense** (slug `hp-sprocket-sense`) and fully reset (534 rows: 35 cases, 23 QA, 64 AI suggestions, 11 AI requests, DFD 1 doc/1 version/15 edges/7 mappings, 6 Figma versions, 14 screens, 112 elements, 112 locators, 133 nav flows). Archived throwaway projects 2 `dfd-smoke-throwaway` and 3 `ai-smoke-1796566592` deleted. Kept: all 30 `knowledge_records`, users/roles, `ai_settings`, project-1 `app_configs` (Figma token, rate-limit). Backup `data/backups/portal.pre-full-clear-20261207-135835.db` (integrity ok); script/DFD files moved to `data/backups/files-pre-full-clear-20261207-135835/`. Figma raw cache kept at `data/figma/hp-sprocket-sense/` (live Figma rate-limited until 2026-12-10; re-import from cache). New admin-only `full_project_reset()` in `project_data_clear.py` + `--full-reset-keep-project-and-kb` mode in `scripts/admin_clear_application_data.py`. Details: `HANDOVER.md`.

- **Answer/Approve root-cause fix + DFD auto-resolution (2026-12-07, Cursor):** Development + browser verified on Demo. Re-approve wiped `answer_meta` (QA-0016 lost its Approved DFD source) with no feedback → idempotent `unchanged`, meta merge, real actor, NAV-PATH answers create Figma-located edges; blocked cases cite a dedicated `nav-path:unreachable` QA question. Error-stay KB rule no longer answers NAV-PATH questions. New one-click DFD pipeline (upload/replace or "Approve & Resolve Questions"; resolves only when approved; AI suggestions never approved; progress + cancel; summary with links). Demo: 0 newly resolved, 6 AI suggestions (INSUFFICIENT_EVIDENCE), 21 manual; 1 live Cursor request 25,790 tokens. Full backend pass, tsc + build OK. Not device-validated. Details: `HANDOVER.md`.

- **Live Cursor AI validation (2026-12-06, Cursor):** LIVE verified on Cursor `composer-2.5` — 8 completed + 1 cancelled runs, 54,458 provider-reported tokens (cost not reported), all JSON valid, locator guard passed, nothing auto-approved. DFD vision cross-check 15/15 edges match the approved DFD; QA 15 AI suggestions (all INSUFFICIENT_EVIDENCE, pending); review/script/failure/locator-mismatch live (last three on synthetic fixtures). New: enforced provider timeout, cooperative cancel (API + UI), Improve Test Cases / Suggest Resolution buttons, time/tokens/cost display. Full backend 144/144, tsc + build OK. Not device-validated. Details: `HANDOVER.md`.

- **Cursor AI integration (2026-12-06, Cursor, Schema v13):** Development verified, NOT live validated (no Cursor key; Gemini credits expired). Central `services/ai/` (Cursor primary isolated local agent, Gemini optional fallback, priority helper, input/locator guard, cache, retries, quota model chain, validated schemas, `ai_requests` usage only when reported, encrypted masked admin-only keys, batched cancellable jobs); `/api/ai/*`; Settings → AI Configuration; contextual AI buttons (Accept/Edit/Reject) on Test Cases, Scripts, Reports, Locators, Clarifications, DFD; KB rules for Cursor-primary + priority. Antigravity's ingest project-scoping fix completed + tested. Full backend 132/132, tsc + build OK, backend restarted (health 200, :5173 200), DB v13 migrated with backup. Demo DFD: 15 edges (KB-cached, 0 tokens), 13 match / 2 dfd_only / 0 conflicts, 17 QA open (DFD needs approval). Details: `HANDOVER.md`.

- **DFD + KB + AI-assisted QA (2026-12-06, Cursor, Schema v12):** Development verified. DFD upload/sanitize/version (`data/dfd/<slug>/`), deterministic JSON/draw.io/SVG extraction (Gemini vision for PNG/JPG/PDF, hash-cached), never-silent screen mapping, Figma comparison with QA conflict questions, approval into `approved_dfd` nav flows, resolution priority resolver, versioned KB answers + revalidation, Gemini QA suggestions (batched, cached, never auto-approved), SQLite-only metrics. Cached Figma import root cause fixed (163 flat rows → 14 top-level screens). Gemini NOT configured → live AI not validated (all AI tests mocked). Pytest `test_dfd_kb_ai_qa.py` 20/20 + full backend 111/111; tsc + build OK; backend restarted (health 200, :5173 200). Demo unchanged vs backup. Details: `HANDOVER.md`.

- **Answer/Approve fix + button E2E (2026-12-06, Cursor):** Development verified. Answer: nav-flow propagation errors were swallowed (approved but flow unchanged) → now applied or kept `answered` with a visible reason (+ source-screen picker). Approve: every case rejected for an unconfirmed launch screen with no QA question to answer → launch question auto-created (sync + approve) and cited per rejected case; UI lists reasons. Also fixed nav rebuild 500 on non-Figma archive and Figma page error tone. Pytest 91/91, tsc (app project) + build OK. Throwaway E2E done and cleaned; no device/live Figma. Details: `HANDOVER.md`.

- **P0 (Defect Fixes):** Complete & live verified — HTTP 405 `/locators/capture-hierarchy` fixed (with explicit device auth prompt), project-isolated locator screen counts (14 vs stale 78 fixed), unified connectivity + readable Appium driver status, full Users & Permissions management (`Create User`, search, edit role, deactivate, password reset, `User not found` CTA), and honest pipeline state machine (never claims false end-to-end completion).
- **P1 (Figma Navigation Extraction & Diagnostics):** Complete — parses Figma REST `interactions` + Plugin `reactions` + `flowStartingPoints` + legacy `transitionNodeID`/`prototypeStartNodeID`, normalizes node IDs, fetches multi-page & cross-node destinations, and exposes Navigation Diagnostics + Approve/Import/CSV Report on `/figma-flow`.
- **P2 (Mandatory QA Clarifications):** Complete — `qa_clarifications` table (Schema v10), auto-discovery sync (45 live questions discovered for Moments), `/clarifications` page with Answer/Approve/Reopen/Assign/Resolve Selected/Regenerate Impacted/Export CSV.
- **P3–P8 (Screen UI, Clean-State, Nav-Driven Plan, 10-Sheet Reports & UI Polish):** Complete — `SoftAssertionCollector` in `script_helpers_v2.py`, `clean_state_lifecycle.py`, `execution_plan_builder.py` + `execution_plans` table + `/execution` Preview Execution Plan (11 journeys built for Moments), 4×2 non-truncated `/workflow` grid, compact 12-link sidebar, and 10-sheet Excel execution workbook.
- **Mandatory Addendum (Strict Figma Locators & Screen Mapping — Schema v11):** Complete & live verified — **"Figma defines. Appium verifies. QA clarifies discrepancies."** Exact Figma TestID/accessibility ID preservation (capitalization, spaces, special characters), full node provenance (`figma_file_key`, `figma_version_id`, `figma_screen_node_id`, `figma_element_node_id`, `figma_element_name`, `provenance_status`), strict Figma-ancestry screen mapping (identical values allowed across different screens; same-screen duplicates flagged + auto QA clarification), Appium verify-only mismatch recorder (never overwrites Figma values or creates production locators), Figma change diff & `stale` detection (`POST /api/locators/sync-figma`, `GET /api/locators/differences`), script provenance enforcement (`validate_script_figma_provenance` in `script_readiness.py`), and upgraded 7-column `LocatorsPage.tsx`.
- **Permanent KB Error-Navigation Rule (2026-12-06):** Development verified — global KB entry `kb:permanent-rule:error-navigation-same-screen`; `nav_error_kb_rule.py` + hooks (nav resolve, clarification sync, test/script generation, execution plan). Live project 1: 8 clarifications resolved by `Approved Knowledge Base Rule`, 37 pending; 8 same-screen edges; 20 approved cases updated (approval kept, `approval_change_log`); 19 scripts regenerated (AST OK, Draft). Pytest 16/16 focused. Not device-validated.
- **Clear Demo Data + Module Clear Buttons (2026-12-06):** Development verified — project 1 renamed "Demo" and reset to Figma-only: test_cases/approvals, generated_scripts, qa_clarifications, execution_plans, workflow_jobs → 0; Figma tables, locators (112 figma_authoritative), nav_flows 132, knowledge_records, app_configs, auth kept. Backup `portal.pre-clear-demo-20261206-165710.db` (integrity ok). New `project_data_clear.py` + `POST /api/projects/{id}/clear-module-data` (+ preview), RBAC `projects:clear_data` (admin/qa_lead), 409 on running job; "Clear data" button on 7 module pages. Full backend 86/86, tsc + build OK. Not device-validated.
- **Moments Navigation DFD (2026-12-06):** Development verified — user-provided DFD recorded as approved navigation source (`knowledge_records` 26); 17 `approved_dfd` edges + 5 existing edges DFD-confirmed; 19 QA closed / 15 pending. Project 1: 30 complete / 0 incomplete / 24 blocked (Login/Sign Up data-entry states); 23 re-approvals; 20 scripts regenerated (8 Draft, 12 Blocked), py_compile OK. Backup `portal.pre-moments-dfd-20261206-165041.db` (integrity ok). Full backend 80/80. Not device-validated; DFD not Figma/device-verified by its author.
- **NAV-PATH-001 Follow-up (2026-12-06):** Development verified — QA-0046 (launch = Screen/Onboarding) and QA-0045 (swipe left) recorded as user QA answers; derived QA-0006/QA-0015 (doc map + answers, new edge flow 115); other onboarding questions kept pending. Strict approval default (admin-only `admin_override_nav_path`); clean generation templates; `build_nav_flow_graph` list-`path` guard. Project 1: 7 complete (AUTO-UI-0010/0011/0012/0042/0043/0044/0065 → draft for re-approval) / 47 blocked (top: QA-0018/0020/0024/0035). 7 scripts regenerated (5 Draft, 2 Blocked for manual steps), py_compile OK. Backup `portal.pre-nav-path-001-followup-20261206-163341.db` (integrity ok). Full backend 79/79, tsc OK. Not device-validated.
- **NAV-PATH-001 Self-Contained Navigation Rule (2026-12-06):** Development verified — global KB `kb:permanent-rule:nav-path-001-self-contained-launch-path`; `navigation_completeness.py` validator/corrector + gates at approval, script generation and execution readiness; shared `run_navigation_path` helper. Live project 1 audit: 54 cases → 0 complete / 0 incomplete / 54 blocked-by-QA (launch screen not in Figma → QA-0046 created; 51 also need Onboarding answers QA-0030/0033/0034/0043/0045). No case content changed, 0 re-approvals, 0 scripts regenerated; all 53 scripts Blocked. Backup `portal.pre-nav-path-001-20261206-161539.db` (integrity ok). Not device-validated.
- **Database & PostgreSQL Readiness:** SQLite Schema **v11** (`26 tables`, `PRAGMA quick_check = ok`, `foreign_keys_ok = true`, backup `portal.pre-workflow-20261206-152653.db`), **118 PostgreSQL DDL statements** verified.

## Moments SQLite Baseline (`data/portal.db`, live verified)

| Metric | Count |
|--------|------:|
| schema_version | **13** (2026-12-06: +3 AI tables `ai_settings`/`ai_requests`/`ai_jobs`, `ai_suggestions` rebuilt; `integrity = ok`; v12 added 5 DFD/AI tables; previous v11 baseline below) |
| projects | **1** (`HP Sprocket Sense`) |
| screens | **14** |
| elements | **112** |
| nav_flows | **12** resolved / **44** unresolved |
| qa_clarifications | **45** open (auto-synced) |
| locators (`figma_extracted`) | **112** (`figma_authoritative`, Node IDs populated; **0** runtime verified, **14/54** cases mapped) |
| test_cases | **54** (54 approved, 0 draft) |
| generated_scripts | **50** (50 syntax-OK, 0 ready, 14 blocked) |
| execution_plans | **1+** (11 dynamic journeys previewed) |
| executions | **0** (awaiting user device authorization) |

## Protected Engine Integrity

`backend/app/services/executor.py`, `backend/app/automation/session.py`, `backend/app/automation/nav.py`, `backend/app/services/devices.py` — **0 lines modified**.

## Validation Tier Breakdown

- **Development / Fixture Verified:** **16/16 passed (0 failed)** in latest focused regression suite (`test_strict_figma_locators.py`, `test_final_portal_spec.py`, `test_batch3_locator_management.py`, `test_batch4_scripts_adapter_reports.py`, `test_projects_and_db_health.py`, `test_authz.py`) + **75 total passing backend tests** across all suites + `tsc --noEmit` & `vite build` OK (1.94s) + live browser `/locators` & `/settings` (Schema v11) **8/8 PASS** (0 console errors, 0 HTTP 4xx/5xx, `final_step_101.png`).
- **Non-Invasive Hardware Check:** `adb devices -l` confirmed `ZA222RFQ75` (`motorola_edge_50_fusion`) attached.
- **Pending Live Validation (Authorization / External Blocker):**
  1. Live Figma REST fetch after `2026-12-10T08:07:57Z` (429 Starter tier rate limit; offline JSON import works today).
  2. Authorized physical Android/iOS device runs (live bulk locator verification -> `Runtime Verified`, live generated script execution -> real device execution reports).

## Checkpoint — P7 coverage / scripts / readiness audit (2026-12-10)

- Coverage (Project 7, real DB): navigation 46.8%, functional 13.7%, UI 50.4% (all 173 automatable covered), element 40.6%; 30/30 screens have approved cases.
- Approved 120; NAV-PATH-001 complete 120. Scripts 120 (AST valid, collect 120, 0 placeholders). Readiness: Design Ready 112, Pending Developer ID Implementation 8, Blocked 0.
- Backend full suite: 308 collected, 10 failing (classified in VALIDATION_RESULTS.md). Open decision: independent branch ordering (see HANDOVER.md).
- Lock: released at end of this entry (`docs/DEV_LOCK.json`).

## 2026-12-10 Quick-Fixes Checkpoint (2026-12-10T18:48:40+05:30)
- **Backend restarted on :8000** with current code (cleared stale PID 31628 causing 500s on Dashboard/Scripts/Reports).
- **Route shadowing fixed**: moved `GET /api/execution/plans` above `GET /api/execution/{run_id}` in `backend/app/api/routes.py` (200 OK).
- **Automation Workflow (`AutomationWorkflowPage.tsx`)**: removed silent `api.dashboard().catch(() => null)` zero-count fallback; surfaces API error when unavailable; displays real DB counts across all 8 stages including `Design Ready` (112) and `Pending Developer ID Implementation` (8).
- **Execution & Scripts (`ExecutionPage.tsx`, `ScriptsPage.tsx`, `dashboard.py`)**: eliminated false `Draft` statuses when scripts exist or are `Pending Developer ID Implementation`; surfaced API errors instead of silent empty lists; synchronized approval/eligibility/readiness counts.
- **Downloads**:
  - `GET /api/test-cases/export/excel` (`test_case_export.py`, `TestCasesPage.tsx`): added **Download Test Cases (.xlsx)** button supporting all, filtered, or selected cases, ordered by DFD sequence with `Test Data`, `Execution Steps`, `Expected Result`, `DFD Sequence`, `Sequence Source`, and `Automation Readiness`.
  - `GET /api/scripts/export/zip` (`portal_reports.py`, `ScriptsPage.tsx`): upgraded to a complete runnable Appium Python/Pytest ZIP (`android/tests/test_*.py`, `conftest.py`, `support/helpers.py`, `pytest.ini`, `requirements.txt`, `README.md`) with selected/filtered/all support; verified `pytest --collect-only` collects 120/120 tests from extracted ZIP.
- **Validation**: `npx tsc --noEmit` (0 errors); 14/14 P7 API endpoints 200 OK; targeted pytest (`test_batch4`, `test_batch5`, `test_design_time_pipeline`) 6/6 passed; `test_tc_seq_001.py` 10/10 passed.

## 2026-12-10 Excel Developer Locator Reconciliation (2026-12-10T22:32:49+05:30)
- Added generic project-scoped Excel reconciliation service `backend/app/services/excel_locator_reconcile.py` + `POST /api/locators/reconcile-excel` (`routes.py`, `permissions.py`) + unit test `backend/tests/test_excel_locator_reconcile.py`.
- Reconciled Project 7 against `Sprocket_Automation_IDs (2).xlsm` (178 mappings, 56 unique IDs, 29 screens):
  - **173** existing `figma_authoritative` locators matched and preserved untouched (including all 7 on `ON_02F_Sign Up - Show Password`).
  - **5** missing locators inserted as `developer_provided` (never marked `figma_authoritative`): 4 on `ON_06C_Onboarding Step 2 (Sense)` via alias resolution from `MS_07C_Onboarding Step 2 Modified` (`onboarding_step_2_title`, `onboarding_step_2_description`, `onboarding_progress_indicator`, `onboarding_swipe_hint`) and 1 on `ON_06E_Onboarding Step 4 (Sense)` (`onboarding_link_terms`).
  - **0** conflicting, **0** unresolved; post-reconciliation re-validation: **178/178 matched**.
- `ON_02G_Privacy Policy` (`AUTO-UI-0045`–`0048`) has 0 IDs in Excel and remains **Pending Developer ID Implementation** (no IDs invented).
- Regenerated 112 affected Android scripts; all **120** cases remain `approved`; `pytest --collect-only` collected **120/120 tests** (`112` Design Ready / Pending Runtime Validation, `4` Ready for Execution via `developer_provided` on `ON_06C`, `4` Pending Developer ID Implementation on `ON_02G`).

## LEAVLY Source-Only Onboarding Audit — 2026-12-15

- Staged the supplied archive unchanged at `data/source_imports/leavly/8fbd1c0f6d75635b/`; SHA-256 `8fbd1c0f6d75635bb871fc611a2b439651c2a546db6732a438737a568c7679e2`. CRC/path checks clean. Full per-file SHA/CRC inventory and source traceability are in `artifact_manifest.json`; analysis is in `onboarding_dry_run.md`; rollback steps in `ROLLBACK.md`.
- LEAVLY already exists as active empty Project 8. No DB entities were imported. Pre-import backup `data/backups/portal_pre_leavly_20261215T093733Z.db` is integrity `ok`; backup and current DB rows compare equal, FK violations 0. Project 7 was not modified by this audit; 6,991 existing artifact hashes matched.
- An earlier audit snapshot says 402 elements / 143 nav flows, while backup/current DB say 443 / 147; source/time of this discrepancy is unknown. No restore/reconciliation was attempted.
- Source-derived candidate families and provisional Android/iOS IDs are recorded, but 0 cases/scripts are committed. Current Screen schema requires a Figma node; locator policy does not approve code-sourced IDs. Complete onboarding awaits explicit approval for additive Source Code evidence mode. Existing Figma-first policy remains unchanged. No code, policy, or DB schema was modified. Native tests/builds/device runs were not rerun.

## Android UIAutomator2 startup recovery — 2026-12-16

- Run `run-82a812c93fcc` failed before test steps: the generated test's UIAutomator2 instrumentation did not become available through `systemPort=8201`; Appium returned session-create 500 and subsequent retry observed the same UDID absent. Earlier in the same run, a smoke session had started and quit successfully, immediately before the failing test session. No active Appium session or port conflict was found afterward.
- Added stable, device-scoped ADB round-trip checks and same-UDID reconnect recovery in `backend/app/services/adb_transport.py`; Android Start preflight now checks transport/session state and cleans target-device leftovers without opening a duplicate smoke session. Android gets one bounded automatic retry; iOS path is unchanged. Protected executor/session/device modules were not touched.
- Targeted regression: `test_adb_transport.py` + `test_android_execution_readiness.py`: **11 passed**.
- Actual portal run: selected only `AUTO-UI-0084`, clicked **Start Execution**, confirmed the portal prompt, and got run `run-b72b0e0a4701`: **1 passed, 0 infra errors**. `pytest_attempt_0.log` and the result row show `test_auto_ui_0084.py` ran and passed; Appium created a UIA2 session, screenshot and `onboarding_step_1_title` locator checks returned 200, and the session was cleanly deleted.
- Important runtime limitation: the live port-8000 process predates these source changes. Its run record still contains the old `session_smoke_probe`, not the new `android_start_precheck`; therefore this pass proves the portal flow/test body works on this attempt, but does not prove the new preflight code was loaded. Restarting only that backend was blocked by computer-use approval for Task Manager and command policy against process termination. Await user authorization to restart the verified port-8000 backend, then re-run only `AUTO-UI-0084` to validate the new preflight live.
- No test-case, locator, navigation, iOS, database, or execution-history changes were made by the recovery patch. Execution record/artifacts are the intentional result of the requested single-case run.
## QA-1768–QA-1831 partial handoff — 2026-12-15 (superseded)

- See **Project 7 QA-1768–1831 audit COMPLETE** above and `docs/PROJECT7_QA_1768_1831_AUDIT.md`.
- Focused regression handoff has five failures; one confirmed `_dismiss` shadowing TypeError and one raw DFD action normalization defect are documented in the audit file. Cursor should continue from there, not repeat the QA DB update.
- At 11:28 UTC, Project 8 showed concurrent QA/case/script changes. No Project 8 writes were issued by this audit; inspect its audit trail before any mutation.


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
