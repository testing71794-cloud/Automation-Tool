# Cursor Portal — production-hardening candidate (8 December 2026)

## Scope and deployment status

Source baseline: `New folder (3).zip` (Cursor). Reference implementation: `ai-test-case-generator (23)(1).zip` (Gemini), especially its direct-node Figma strategy, static APK inventory and device-connectivity principles.
This is a modified source release candidate, NOT a certified production deployment. No original archive, live Figma, device, production database, or provider account was modified. Source-only; no original `data/` directory was provided.

## Changes and evidence

| Module | Changes in this release | Remaining gate |
|---|---|---|
| Figma fetching | Selected node URL → one direct nodes call; scoped raw cache; 30-second burst reuse; full-file metadata cache; persistent Retry-After, no manual bypass; no repeated calls after 429; metadata atomic writes; no cache fallback on access denied; successful live pipeline fetch ingests snapshot | Real Figma node, full-file, multisection and concurrent cross-project tests; shared account-level/multi-process quota coordination; no entitlement change |
| Automation ID extraction | Strict sync consumes `_portal.automationId`/`locatorId` instead of synthetic duplicate key; modern annotations take precedence; failed runtime checks invalidate verified state | Real native/nested annotation exposure, developer-confirmed Android/iOS strategy mapping, stale element reconciliation, strict provenance across all execution paths |
| Screen classification | Specific functional names take priority over parent/prefix; preserve locked display names; generation uses functional module | Confirm project-specific taxonomy, ambiguous names and release scope |
| Scenario/manual generation | Existing deterministic navigation/sequence engine retained; unresolved path flagged as non-automatable; annotated icons/images not silently treated as decorative; generation uses functional module | Real project case inventory, scenario quality and complete expected outcomes; dedicated new scenario-generation engine not implemented |
| Coverage | Blocked/clarification items cannot count as covered; category-only legacy cases no longer blanket-cover individual requirements; blocked drafts excluded; dimension accounting corrected | Reconcile actual case IDs and approved requirements with restored database; no 100% claim |
| Appium Python generation | Duplicate/discovered candidate statuses excluded from compiler candidate selection, conflicting same-key selector mappings excluded; existing gates retained | Verify per-case all required selectors against real build, check all runtime provenance paths, validate generated scripts on devices |
| APK | Bounded read-only upload/static archive inventory with SHA256, DEX, layouts, native ABIs, Flutter marker; optional Android SDK badging and UI status | Autonomous dynamic exploration, traversal/checkpoints, APK→test-case conversion and complete APK-only path still pending |
| Device connectivity | Single authoritative snapshot avoids duplicate ADB enumeration; local execution readiness now requires Appium; stale/disabled workers do not appear available; metadata-only heartbeat does not mark all devices offline | Windows permanent agent/service and remote job dispatch/recovery integration from Gemini not ported; physical validation pending |
| Startup & RBAC | Separate path-project dependency; authorize resource path before query | Full production RBAC/security review, staged deployment |

## Important scope decisions

- A selected node snapshot is scoped and archived separately from the primary file export. It does not supersede navigation outside the scope. Partial snapshots are not full-file versions. Unavailable parent page names are marked unknown.
- A plain Automation ID is an accessibility-ID candidate under the agreed contract, not proof of runtime accessibility. Figma remains the source of truth; Appium verification and developer mapping are still mandatory.
- Provider cooldown is persisted per project. A changed credential may clear project-local diagnostics; that does not reset Figma's actual seat quota. Figma `/me` success does not reset a cooldown. Provider quota cannot be increased by this code.
- No database schema migration added. Do not replace or clear your current data folder. Make a backup before applying.
- The protected execution files `backend/app/services/executor.py` and `backend/app/automation/session.py` are identical byte-for-byte to the uploaded Cursor archive.
- No new runtime framework or second backend. Existing SQLite and existing APIs retained.
- No new AI provider calls. No APK was installed or executed. Existing provider configuration and generation routes retained.
- Full deployment, all scenario quality, frontend build, physical device execution, Windows service integration, security and throughput benchmarks are not certified. The full test suite has not been independently rerun.
- Source ZIP excludes `.git`, `.venv`, `node_modules`, build outputs, logs, environment secrets, temporary/debugging scripts and project data. Reinstall dependencies using original requirements and lockfile. Original archive remains unchanged.

## Safe installation

1. Close the running portal and stop current generation/execution jobs. Make a copy of the current repository and `data/` (especially the SQLite DB, config, APKs, artifacts and generated scripts). Do not run destructive cleanup commands.
2. Extract the patch ZIP into a **separate working copy** of the existing repository. Review the changed-file manifest before overlaying. Keep the original data folder in place. The full source ZIP is an alternative clean source copy, not a replacement for the database.
3. Run existing `Setup_Windows.bat` if dependencies are missing. Verify environment configuration and secrets; never embed credentials in source.
4. Run regression tests from backend with `python -m pytest`; tests create isolated temporary DBs via `tests/conftest.py`. Run `npm ci` and `npm run build` in frontend. Review remaining failures before deployment.
5. Start via `Start_Portal.bat`, log in and validate with an authorized Figma JSON fixture. Verify that existing projects, approvals, locators and reports remain.
6. Once authorized, use one actual Figma node and compare API calls/response against the Gemini baseline. If Figma returns 429, use a compatible JSON export or wait for provider cooldown, not repeated retries.
7. Validate the Splash→Onboarding→Sign Up/Login→Home POC with actual build and device when authorized, then test all remaining modules. Only promote to production when the readiness gates are met.

## Test results

- Final targeted run: **51 passed**, 19 warnings, 8.10 seconds (isolated SQLite DB; no live calls). The warnings are existing Pydantic deprecations and pytest collection warnings.
- Initial collection failed for missing Appium/Selenium in the sandbox and then the original path/query collision. For the final run, pure Python dependency modules already present in the uploaded Windows environment were extracted into a temporary test-only location. No test doubles were used for import dependencies; external provider/device behavior was mocked by tests.
- Commands: `python -m pytest tests/test_figma_rate_limit.py tests/test_figma_api_parse.py tests/test_figma_readiness_master_dec8.py tests/test_strict_figma_locators.py tests/test_test_generator.py tests/test_connectivity_platform.py tests/test_worker_registry.py tests/test_nav_path_001.py tests/test_tc_seq_001.py tests/test_convert_selected_coverage.py tests/test_production_hardening.py --tb=short -p no:cacheprovider`.
- Frontend production build not run; production readiness remains conditional.
