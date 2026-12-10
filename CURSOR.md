# Cursor handoff

Updated 2026-12-10 on branch `feature/figma-flow-pipeline`.

## Resume point

Project 7 Android handoff and offline bundle are complete. Eight scripts await developer mappings, and physical-device validation remains pending.

- All 120 scripts compiled and collected with strict Pytest markers. The 112 design-ready scripts include the eight cases with QA approval to check Full Name, Email, and Password.
- QA approvals `QA-1419`–`QA-1426` are recorded for `AUTO-UI-0032`, `AUTO-UI-0036`, `AUTO-UI-0040`, `AUTO-UI-0044`, `AUTO-UI-0092`, `AUTO-UI-0096`, `AUTO-UI-0100`, and `AUTO-UI-0104`. Mock execution passed for all eight and detected 24 injected non-editable-field failures.
- `AUTO-UI-0009`–`AUTO-UI-0012` and `AUTO-UI-0045`–`AUTO-UI-0048` remain **Pending Developer ID Implementation**. All eight skipped without requesting an Appium driver.
- The ZIP was regenerated from an isolated copy. The portal retains its existing script files, and the approved QA records are persisted in the portal database.

## Developer confirmation required

| Proposed Android Automation ID | Figma target | Cases |
|---|---|---|
| `onboarding_step_2_title` | `ON_06C` title `I24728:94268;24725:46809` | `AUTO-UI-0009`–`AUTO-UI-0012` |
| `onboarding_link_privacy_policy` | `ON_06E` disclaimer `I24728:94270;24725:46709`. Confirm the specific tappable Figma node that opens `ON_02G`. | `AUTO-UI-0045`–`AUTO-UI-0048` |
| `auth_privacy_policy_screen` | `ON_02G` title `I5458:34149;5227:35424;1859:6430` | `AUTO-UI-0045`–`AUTO-UI-0048` |

The developer handoff includes a ready-to-send note. Keep these cases blocked until the developer confirms each exact Android resource ID, Figma mapping and build. After confirmation, use the project-scoped locator import and readiness checks. Both Privacy Policy mappings are required for that group. Preserve the case IDs and approvals, regenerate the affected Android scripts, and rerun offline validation. Live device and Figma operations require explicit authorization.

## Workspace references

- [AGENTS.md](AGENTS.md) defines the shared rules. Read [DEV_LOCK.json](docs/DEV_LOCK.json) before editing.
- [Checkpoint](docs/CHECKPOINT.md) and [handover](docs/HANDOVER.md) record the current state and history.
- [Developer handoff](docs/PROJECT_7_ANDROID_DEVELOPER_HANDOFF.md) provides exact node references and the developer message.
- [Validation results](docs/VALIDATION_RESULTS.md) documents the offline checks and remaining portal-wide regression failures. Broader portal work is tracked in [implementation status](docs/IMPLEMENTATION_STATUS.md) and [pending implementation](docs/PENDING_IMPLEMENTATION.md).
- Latest local artifacts: [Android ZIP](C:/Users/HP/.codex/visualizations/2026/12/10/01a26032-0f44-7960-a93e-4c3eb94b1ea2/project-7-android-qa-approved.zip) and [case-level validation JSON](C:/Users/HP/.codex/visualizations/2026/12/10/01a26032-0f44-7960-a93e-4c3eb94b1ea2/project-7-qa-approved-validation.json).
