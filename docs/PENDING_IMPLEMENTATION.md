# Pending implementation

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
