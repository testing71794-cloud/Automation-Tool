# Project 7 Android developer handoff

**Status:** Eight cases are blocked pending developer confirmation. The values below are proposed exact Android Automation IDs for implementation or confirmation. The current Project 7 Figma import has no usable Android mapping for these targets.

**Figma source:** File `cgBnvJNuds4wpbCVXfkWMC`, portal import version 26.

| Proposed Android Automation ID | Figma target and expected behavior | Affected cases |
|---|---|---|
| `onboarding_step_2_title` | `ON_06C`, frame `24728:94268`, **AI Editing & Generation** title at `I24728:94268;24725:46809`. Expose this title as a screen anchor specific to onboarding step 2. | `AUTO-UI-0009`, `AUTO-UI-0010`, `AUTO-UI-0011`, `AUTO-UI-0012` |
| `onboarding_link_privacy_policy` | `ON_06E`, frame `24728:94270`, disclaimer at `I24728:94270;24725:46709`. Expose the tappable text that opens `ON_02G` on approved DFD edge `1072`. The import contains the surrounding disclaimer. Confirm the tappable span and supply its own Figma node if available. | `AUTO-UI-0045`, `AUTO-UI-0046`, `AUTO-UI-0047`, `AUTO-UI-0048` |
| `auth_privacy_policy_screen` | `ON_02G`, frame `5458:34149`, **Privacy Policy** title at `I5458:34149;5227:35424;1859:6430`. Expose an anchor that verifies the destination. The identifier appears in an existing developer reference and still needs Project 7 confirmation. | `AUTO-UI-0045`, `AUTO-UI-0046`, `AUTO-UI-0047`, `AUTO-UI-0048` |

## Ready-to-send note

Hi, could you review the attached Project 7 Android handoff and confirm the exact Android `resource-id`, corresponding Figma node, and app build that exposes each of these proposed IDs?

- `onboarding_step_2_title`
- `onboarding_link_privacy_policy`
- `auth_privacy_policy_screen`

If the build uses a different value or adds a package prefix, please send the full ID as exposed to automation. The eight affected cases will stay blocked until the mappings are confirmed.

## Developer confirmation

For each target, return the exact Android `resource-id` as exposed to automation, the matching Figma node or layer, and the app build that exposes it. Include the full resource ID if the build adds a package prefix. The Privacy Policy cases require both the `ON_06E` tap locator and the `ON_02G` destination anchor.

Keep all eight cases in **Pending Developer ID Implementation** until the corresponding developer-confirmed mappings are recorded. The proposed values in this handoff carry no locator approval or runtime verification.

[Developer locator reference](../scripts/developer_locator_specs/hp-sprocket-sense.json) · [Project 7 validation evidence](VALIDATION_RESULTS.md)
