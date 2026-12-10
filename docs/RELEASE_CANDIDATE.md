# Cursor Automation Portal — production hardening release candidate

## Release decision: NOT production-certified

This source release builds on the earlier hardened Cursor project. The original Cursor ZIP and its data are not modified. It preserves the protected execution engine; there are no live Figma, Gemini/Cursor API, device, or production database calls.

## Implemented in this pass

- Figma: preserve duplicate element occurrences and node provenance; block incomplete/shallow live snapshots from replacing the existing complete project; correct image API route; restrict token-bearing requests to the official HTTPS Figma API. Retains previous scoped node fetch, cached snapshots and provider cooldown improvements.
- Scenario and manual generation: block speculative grouped functional actions and generic additional scenarios; retain proposed action evidence for human review. Approval rejects these unresolved drafts. Retains full navigation path and sequencing gates. **This is a fail-closed safeguard, not a new complete scenario generation engine.** Approved business rules and distinct test cases still need to be supplied/generated.
- Coverage: separate proposed from actually linked items, exclude rejected/blocked candidates, provide a new read-only approved-linkage API and Reports page panel. Unmapped requirements remain in the denominator. Approval linkage is not proof of test quality or runtime pass.
- Appium Python: check all structured required selector keys against latest runtime evidence before readiness; no prior successful run is accepted for a newly generated script without a subsequent result. Retains the existing script compiler and protected execution engine.
- APK: retain static inventory from the previous release; tighten device-capture session ID and XML/PNG input validation. No autonomous exploration engine or new APK-only end-to-end pipeline in this pass.
- Device connectivity: outbound authenticated heartbeat monitor, read-only ADB/Appium probes, optional Windows logon task, metadata-only heartbeat on ADB failure, degraded worker availability and conditional reservation/release writes. **Monitor only, not a remote job dispatcher, Windows service or automatic ADB/Appium restarter.**
- Deployment: Secure session cookies outside local mode, exact trusted browser origin checking, consistent SQLite backup with integrity check, source manifest and test evidence.

## Validation

- Earlier hardened input baseline: 230 passed, 10 failed, 1 skipped (241 collected).
- This release's targeted suite: 68 passed (including eight new tests).
- This release's full suite: 236 passed, 12 failed, 1 skipped (249 collected). Ten failures recur from baseline. Two additional failures are older expectations incompatible with stricter checks: script readiness with no runtime evidence; workflow expectation that all drafts are automatically approved. They are retained as failures, not suppressed. The suite is not green.
- Python syntax: 122 inspected application/agent/backup source files parsed successfully.
- Frontend build blocked: offline npm install could not retrieve uncached Vite dependency. The new UI is not build-certified.
- Physical-device, live annotation extraction, iOS mapping, load/security testing, production deployment, data migration/restore rehearsal and full POC not performed.
- Protected executor.py, session.py and nav.py are byte-for-byte identical to the hardened input.
- Test environment differs from locked production requirements; pypdf import errors and missing original workbook/data are among baseline failures. See included logs.

## Safe upgrade
1. Stop the running portal, generation jobs and execution. Back up repository and **entire** data directory (including secrets securely). Do not replace data.
2. Create a separate staging copy. Overlay the cumulative patch from the original Cursor ZIP, or use the complete source archive with a copy of your existing data. Never overwrite newer local changes blindly. Review manifest.
3. For SQLite database backup, run `python scripts/backup_sqlite.py data/portal.db <new-backup-file>` in the staging/approved environment. Verify restore separately; this only backs up the DB, not artifact files.
4. Install locked dependencies via existing setup; run backend `python -m pytest` and frontend `npm ci` then `npm run build`. Resolve all failures before production.
5. For staging/production use actual HTTPS, a strong AUTH_SECRET_KEY, and TRUSTED_WEB_ORIGINS (exact public origin). Never enable local bootstrap outside local. No secrets in this package.
6. Use `Start_Portal.bat` for local/staging acceptance; verify existing project records, approvals, locator mappings and reports. See worker/README.md for optional monitored connectivity setup. Do not run device actions until authorized.
7. Validate updated Figma and corresponding APK, then perform full Splash/Onboarding/Auth/Home POC; measure coverage of the approved scope and actual runtime evidence.

## Remaining production gates

Full autonomous APK discovery, approved requirements-driven scenario generation (separate distinct cases with evidence), complete native/nested Figma annotation validation and exporter, cross-project/multi-process Figma quota handling, change-impact revalidation, remote dispatch/worker recovery, server database migration, durable multi-worker orchestration, Gemini-only routing if required, complete frontend build and full regression, load/security/backup-restore and physical device POC. Existing SQLite and AI configuration retained in this release. No coverage percentage or production sign-off is claimed.

See `RELEASE_TEST_EVIDENCE/` and `RELEASE_CHANGE_MANIFEST.csv`.
