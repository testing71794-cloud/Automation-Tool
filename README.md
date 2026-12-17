# Mobile Automation Portal

Local-first portal for end-to-end mobile test management and Appium execution on real Android and iOS devices.

## Stack

- Frontend: React, TypeScript, Tailwind CSS, shadcn-style UI primitives, Recharts
- Backend: Python FastAPI + SQLite
- Automation: Appium Python Client, Selenium, Pytest
- Excel: openpyxl
- Reports: JUnit XML, HTML, Excel

## Sections

1. Dashboard
2. Test Cases
3. Locator Repository
4. Script Generation
5. Automation Execution
6. Reports

The portal is application-agnostic. HP Sprocket Sense workbook content is imported data, not hard-coded product logic.

## Projects (data is stored per project)

All portal data is stored **project-wise**: test cases, element checks, requirement mappings, locators, generated scripts, executions/results, suite imports and app configs each carry a `project_id`. Case IDs (and check IDs, requirement codes, locator identities) are unique **per project**, so two projects may reuse `SENSE-UI-0003` without clashing.

- **Current project: HP Sprocket Sense** (default/active). All pre-existing data was assigned to it.
- The sidebar shows the *Current project* and a switcher (with `+ New project…`); the header shows `Project: <name>`. Dashboard, Test Cases, Locators, Scripts, Execution and Reports only show the current project's data.
- New imports land in the active project (uploaded files are kept under `data/imports/<project-slug>/`). Generated scripts go to `data/scripts/projects/<project-slug>/<platform>/`.
- API: every data endpoint accepts an optional `?project_id=`; without it the active project is used. Project endpoints: `GET /api/projects`, `GET /api/projects/active`, `POST /api/projects`, `POST /api/projects/{id}/activate`.
- Legacy databases are migrated automatically on backend startup (`backend/app/migrations.py`): tables are rebuilt with `project_id` and per-project unique keys, every existing row is kept and assigned to HP Sprocket Sense, and a backup is written to `data/backups/` first.

## Preferred: dedicated macOS portal host

Local Android + iOS USB execution (ADB, Appium, Xcode, XCUITest, WDA) on one Mac:

1. Follow [`docs/MAC_MIGRATION_CHECKLIST.md`](docs/MAC_MIGRATION_CHECKLIST.md) when migrating from Windows (preserve `data/portal.db` and assets).
2. Run `./scripts/macos/setup_portal_host.sh`
3. Sign WebDriverAgent with your Apple Developer team; trust connected phones
4. Start with `./Start_Portal.sh` — Stop with `./Stop_Portal.sh`
5. Settings → iOS Appium Host: leave empty or `http://127.0.0.1:4723` (remote Mac URL is optional)

## Windows setup (optional)

1. Install/reuse: Python 3.11+, Node.js 20+, JDK, Android platform-tools (`adb`), Appium 2.11.x
2. Run `Setup_Windows.bat`
3. Copy test suites into `data/imports` (the HP workbook is already staged there)
4. Place APK/IPA files in `data/apps` when needed
5. Start with `Start_Portal.bat`
6. Stop with `Stop_Portal.bat`
7. For iOS from Windows: configure portal-wide Mac Appium URL (Tailscale/LAN) in Settings

Portal URLs:

- API/UI (when frontend built): http://127.0.0.1:8000
- Frontend dev server: http://127.0.0.1:5173
- Default Appium: http://127.0.0.1:4723

## iOS-only remote Mac host (optional)

When the portal stays on Windows and only Appium/iOS runs on a Mac:

```bash
chmod +x scripts/macos/*.sh
./scripts/macos/setup_ios_host.sh
./scripts/macos/start_ios_appium.sh
```

Then set the portal-wide Mac Appium URL (Settings) or `IOS_APPIUM_URL` to that Mac’s Tailscale/LAN address. Xcode signing and WebDriverAgent trust are manual. On a dedicated Mac portal host this remote URL is not required.

## Import the HP Sprocket Sense suite

Use **Test Cases → Import** and select:

`data/imports/HP_Sprocket_Sense_E2E_Automation_Ready_Test_Suite.xlsx`

Imported worksheets:

- Test Cases
- Element Checks
- Requirement Mapping
- E2E Flows
- Runtime Anchors → Android locator repository

Duplicate file hashes are skipped (per project) so execution history is preserved.

## Suggested onboarding verification path

1. Import workbook
2. Confirm locators for `SENSE-UI-0003` … `SENSE-UI-0006`
3. Generate scripts for those cases (+ `SENSE-E2E-002`)
4. Connect a physical Android device with USB debugging
5. Ensure package `com.caglobal.hp.sprocket` is installed (or select an APK)
6. Run preflight, then execute Onboarding 1–4
7. Review Reports and per-case Android status
8. Re-run to validate session cleanup/lock release
9. Restart portal and confirm SQLite persistence

## Appium reliability rules enforced by the portal

- Exclusive device lock per UDID
- Unique Android `systemPort` / iOS `wdaLocalPort`
- Page source + screenshot validation before session use
- Bounded recovery for socket hang-up / invalid session
- Session quit before lock release
- Does not kill unrelated Appium servers
- Does not clear app data automatically
- Does not mark unexecuted tests as passed
- Distinguishes assertion failures vs infrastructure errors vs blocked/missing locators

## Development commands

Backend tests run against a temporary SQLite DB and temp data folders (`backend/tests/conftest.py`); they never touch `data/portal.db`.

```bat
.venv\Scripts\pip install -r backend\requirements.txt
.venv\Scripts\python -m pytest backend\tests
cd frontend && npm install && npm run build
.venv\Scripts\python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

## Data layout

```
data/
  portal.db          # SQLite (all rows scoped by project)
  backups/           # automatic pre-migration DB backups
  imports/           # uploaded suites (per-project subfolders)
  scripts/           # generated Appium tests (scripts/projects/<slug>/<platform>)
  artifacts/         # screenshots + page source
  reports/           # Excel/HTML/JUnit
  apps/              # APK/IPA
  config/.env        # local settings
```

## Notes

- No Firebase/cloud DB/Docker/microservices required
- AI assistance is optional and disabled by default
- Dashboard statistics come only from SQLite + live device detection

## Verification results (2026-12-03, local)

| Check | Result |
|--------|--------|
| Import `HP_Sprocket_Sense_E2E_Automation_Ready_Test_Suite.xlsx` | **Pass** — 1519 test cases, 7467 element checks, 465 requirements, 38 Android runtime locators (duplicate hash skipped on re-import) |
| Preserve IDs / element checks / mappings | **Pass** — `SENSE-UI-0003`…`0006` expected results intact in SQLite |
| Script generation (Onboarding 1–4) | **Pass** — 5 scripts, syntax-valid via `ast.parse` |
| Android device detection (ADB) | **Pass** — `ZA222RFQ75` (motorola_edge_50_fusion, Android 16) |
| App installed `com.caglobal.hp.sprocket` | **Pass** — verified via `adb shell pm path` |
| Execute Onboarding 1–4 via portal API | **Pass** — latest runs `eda0ad31f49d`, `548ee9b89f05`: **4 passed / 0 failed** each (reports under `data/reports/<run_id>/`) |
| Session lifecycle / repeat runs | **Pass (after fix)** — finalize reports before `driver.quit()`; stale Appium sessions on same UDID cleared only via configured endpoint |
| Reports + per-case Android status | **Pass** — Excel/HTML/JUnit generated; case statuses updated per run |
| Backend pytest | **Pass** — `backend/tests/test_importer_and_api.py` |
| Frontend production build | **Pass** — `frontend/npm run build` |
| SQLite persistence after backend restart | **Pass** — counts and execution history retained in `data/portal.db` |
| iOS execution on physical iPhone | **Blocked (external)** — no macOS Appium host + signed WDA in this Windows-only verification session; use `scripts/macos/setup_ios_host.sh` |

**Known honest blockers**

- Full-suite automation coverage is **not** claimed: thousands of cases lack verified runtime locators (workbook gaps G01–G03).
- App must be on **Onboarding Step 1** for screen-verification runs (cold launch / fixture); otherwise assertions fail legitimately.
- Preflight can briefly report “app not installed” if ADB is busy; worker re-checks preflight once before blocking.
