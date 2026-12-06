# Validation Results

*Stub — last known evidence from portal history (pre-clear DB). Re-run after Phase 3 data restore.*

## Automated

| Check | Last known | Evidence |
|-------|------------|----------|
| Backend health | Pass when portal running | `GET /api/health` |
| API workflow smoke | Partial | Ad-hoc `data/artifacts/_e2e_*.json` |
| Playwright UI | Out of scope | Appium-only portal; backend pytest + frontend build |
| pytest expansion | Partial | `backend/tests` (limited) |

## Device (HP Sprocket Sense)

| Check | Last known | Notes |
|-------|------------|-------|
| Onboarding 1–4 swipes | Intermittent passes | Requires physical Android + Appium |
| Acceptance IDs 0003–0006 | Scripts existed pre-clear | Re-verify after restore |
| Report finalize | **DONE** | Executor finalize-before-quit |

## Honesty policy

Do not update this file with fabricated pass rates. Record `run_id`, device UDID, and artifact paths only from actual runs.