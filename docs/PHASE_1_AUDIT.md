# Phase 1 — Root-Cause Investigation Audit (`Test demo New Sprocket Live`, Project 7)

**Date:** 2026-12-10 · **Mode:** Read-only investigation (0 project data mutations, 0 physical device runs, 0 AI tokens)

## 1. Executive Summary & Confirmed Root Causes

| Area | Symptom Reported | Confirmed Root Cause (Direct Evidence) | Affected Files |
|---|---|---|---|
| **Connectivity / Infinite Loader** | ADB & Appium stuck at `"..."`, `0` detected devices | 1) `unified_connectivity.py` called `device_connectivity_summary()` which synchronously probed unreachable macOS iOS host `http://127.0.0.1:4724` even when `platform=android` (+3.3s wasted per call). 2) `ExecutionPage.tsx` chained `Promise.all([loadAppConfig, api.scripts, api.testCases, ...])` BEFORE calling `refreshDevices()`, and `GET /api/scripts` called `compute_script_readiness` 120× rebuilding nav & sequence graphs 240× (~40s!). 3) `refreshConnectivity` caught errors by setting `connectivity=null`, rendering `"..."` indefinitely with no polling or retry. | `backend/app/services/unified_connectivity.py`, `backend/app/services/script_readiness.py`, `frontend/src/pages/ExecutionPage.tsx` |
| **Eligibility (4/120 → 108+)** | Only 4 automation-eligible cases; 116 excluded | 1) Intermediate onboarding slide `ON_06C_Onboarding Step 2 (Sense)` has `0/0` Figma Automation IDs (`REQUIREMENT_MATRIX.json` line 1089), which blocked **112/120** downstream cases when traversing `ON_06B -> swipe left -> ON_06C -> swipe left -> ON_06D`. 2) `_developer_tap_for_trigger_name()` in `navigation_completeness.py` missed exact Figma Automation IDs (`auth_login_btn_open_email_form`, `auth_login_btn_toggle_password`, `auth_recovery_btn_send_email`, `auth_signup_btn_submit`) for DFD trigger labels (`Continue with Email`, `Show password`, `Send Recovery Email succeeds`, `Other signup failure`). 3) 12 cases (`ON_06B` 4 cases, `ON_06C` 4 cases, `ON_02G` 4 cases) were misclassified as `Manual` due to missing locators/nav or false `hardware_blocked` keywords on Onboarding Step 1 (which has 4 Figma IDs!). 4) DFD edge `'All inputs valid; dismiss keyboard'` on `ON_02D->ON_02E` & `ON_03D->ON_03E` fell into `kind='tap'` instead of form input + `hide_keyboard()`. | `backend/app/services/navigation_completeness.py`, `backend/app/services/script_generator.py`, `backend/app/services/automation_eligibility.py` (new), `frontend/src/pages/ExecutionPage.tsx` |
| **UiAutomator2 Instrumentation Crash** | `POST /element cannot be proxied to UiAutomator2 server because the instrumentation process is not running (probably crashed)` (confirmed in `run-c0a1bad7aff3`, `AUTO-UI-0003`, 29.62s) | 1) **Two conflicting ADB binaries installed:** `where.exe adb` → `C:\Users\HP\AppData\Local\Android\Sdk\platform-tools\adb.exe` vs active server `C:\android\platform-tools\adb.exe` (Version `37.0.3-16887417`). Version mismatch kills ADB server & drops UiAutomator2 port forwards mid-run. 2) **Android 16 (`motorola_edge_50_fusion`, OS 16) + `uiautomator2@3.5.7` (Appium `2.11.5`)** with premature app launch + mid-session `mobile: clearApp`: `conftest.py` set `appPackage` + `appActivity` WITHOUT `appium:autoLaunch=False` (`forceAppLaunch=False`), launching the app at session start and then immediately calling `terminate_app` + `mobile: clearApp` inside UiAutomator2. 3) **No unique `systemPort` allocation**: `conftest.py` lacked `--system-port` / `appium:systemPort`, causing port `8200` collisions with concurrent sessions or external workers (`C:\AppiumAutomation\Agent_Update_v321\worker.py` PIDs 11720 & 2812). 4) **Clean-state not executed before session start:** `run-c0a1bad7aff3` recorded `clean_state_json = None` despite `reset_strategy = clean_run_start`. 5) `configure_android_locator_settings()` hammered `/appium/settings` before every single `find_element`. | `backend/app/services/script_generator.py` (`_write_conftest`), `backend/app/services/script_helpers_v2.py`, `backend/app/services/script_execution_adapter.py`, `backend/app/services/clean_state_lifecycle.py`, `backend/app/services/appium_session_manager.py` (new) |
| **Missing Failure Artifacts & Crash Recovery** | No screenshots/logcat captured on UiAutomator2 crash; crash misclassified as `failed` (`error_infra=0`) | `script_execution_adapter.py` only saved `pytest.log` and `junit.xml`. It had no independent ADB fallback (`adb exec-out screencap -p`, `adb logcat -d`, `dumpsys activity`, redacted capabilities), no crash detector (`instrumentation process is not running`, `invalid session id`, `socket hang up`), and no clean-state recovery + replay-safety retry loop. | `backend/app/services/script_execution_adapter.py`, `backend/app/services/execution_recovery.py` (new) |

## 2. Environment & Infrastructure Diagnostics (Read-Only)

- **Host OS:** Windows 10.0.26300
- **ADB installations (CONFLICT CONFIRMED):**
  - PATH (`where.exe adb`): `C:\Users\HP\AppData\Local\Android\Sdk\platform-tools\adb.exe`
  - Active ADB server (`adb version`): `Android Debug Bridge version 1.0.41 / Version 37.0.3-16887417 / Installed as C:\android\platform-tools\adb.exe`
- **Connected Physical Device:** `ZA222RFQ75` (`motorola_edge_50_fusion`, Android **16**, status `device`, transport_id `295`)
- **Target App (on device):** `com.caglobal.hp.sprocket` / launch activity `com.hp.impulse.sprocket.SplashScreen`
- **Appium:** `2.11.5` running at `http://127.0.0.1:4723` (PID `14120`, `ready: true`), driver `uiautomator2@3.5.7`
- **Node.js / Java:** `v22.23.5` / OpenJDK `25.0.2`
- **External Background Workers Detected:** Two `C:\AppiumAutomation\Agent_Update_v321\worker.py` processes (PIDs `11720`, `2812`, `--poll-interval 5`) — highlights why exclusive UDID reservation + unique `systemPort` allocation is mandatory.
- **Stale Port Forwards (`adb forward --list`):** Empty at probe time.

## 3. Case-Wise Audit Summary (All 120 Approved Cases — Project 7)

Full 120-case JSON exported to `logs/p7_120_cases_audit.json`.

- **Total Cases:** 120 (all 120 `approval_status = approved`, `sequence_status = resolved`)
- **Initial State (before fixes):**
  - Executable / Design Ready: **4** (`ON_06A` Splash Screen only)
  - Blocked Automatable: **104** (112 hit `ON_06C` intermediate anchor, 48 hit `Continue with Email`, 16 hit `All inputs valid; dismiss keyboard`, 8 hit `Show password`, 4 hit `Send Recovery Email succeeds`, 4 hit `Other signup failure`, 4 hit `Terms / Privacy link`)
  - Tagged `Manual`: **12**
    - `AUTO-UI-0005..0008` (`ON_06B`, **4 Figma IDs present** — misclassified as `Manual` / `hardware_blocked` / `needs_locators`!)
    - `AUTO-UI-0009..0012` (`ON_06C`, **0 Figma IDs** — automatable once UX annotates `ON_06C`, misclassified as `Manual`)
    - `AUTO-UI-0045..0048` (`ON_02G_Privacy Policy`, **0 Figma IDs** + `onboarding_link_terms` unannotated — automatable once UX annotates `ON_02G` & `onboarding_link_terms`, misclassified as `Manual`)

## 4. Dependency Impact Matrix

| Dependency | Impacted Cases | Remediation Owner / Phase |
|---|---|---|
| `ON_06C` intermediate swipe pass-through | 112 downstream cases | Portal Phase 2–3 (pass-through swipe-to-swipe slide; keep `ON_06C` own cases blocked until Figma IDs added) |
| Deterministic Figma ID matching (`open_email_form`, `toggle_password`, `btn_send_email`, `signup_btn_submit`) | 60 cases | Portal Phase 2–3 |
| DFD form-input + `hide_keyboard()` transition (`All inputs valid; dismiss keyboard`) | 16 cases (`ON_02E/F`, `ON_03E/F`) | Portal Phase 2–3 |
| False `Manual` / `hardware_blocked` on `ON_06B` (4 Figma IDs) | 4 cases (`AUTO-UI-0005..0008`) | Portal Phase 2 (separate capability vs readiness) |
| `ON_06C` own target screen (`0/0` Figma annotations) | 4 cases (`AUTO-UI-0009..0012`) | **UX/Dev external blocker** — honestly `Blocked (missing Figma Automation IDs)` |
| `ON_02G_Privacy Policy` (`0/0` Figma annotations + `onboarding_link_terms` `annotations=None`) | 4 cases (`AUTO-UI-0045..0048`) | **UX/Dev external blocker** — honestly `Blocked (missing Figma Automation IDs)` |
| `adb` path conflict + `systemPort` + `autoLaunch=False` + pre-session clean-state + independent ADB artifacts + crash recovery | All Android runs | Portal Phases 4–6 |
