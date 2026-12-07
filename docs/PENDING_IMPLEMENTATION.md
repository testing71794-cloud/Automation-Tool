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
- Demo DFD v1 is extracted and compared (13 match / 2 dfd_only / 0 conflicts) but still `draft`: QA must approve it before DFD-based auto-resolution applies.
