# Mobile Automation Portal — Shared Agent Instructions (`AGENTS.md`)

Common instruction source for **Cursor** and **Antigravity** (and all scoped subagents) developing `d:\NEW AUTOMATED PORTAL` interchangeably from the same local workspace. Keep `.cursor/rules/*.mdc` and `.agents/rules/*.md` synchronized whenever guardrails change.

## Dual-IDE Interoperability & Shared Development Lock

1. **Shared lock (`docs/DEV_LOCK.json`)**:
   - **Before editing any file**, read `docs/DEV_LOCK.json`.
   - If `"locked": true` and `heartbeat_at` is recent (< 45 minutes) for another IDE or session, **do not modify files** — stop and notify the user to avoid conflicting edits.
   - To begin editing, set `"locked": true`, `"holder_ide"` (`"cursor"` or `"antigravity"`), `"holder_agent"`, `"branch"`, `"scope"`, `"acquired_at"`, and `"heartbeat_at"`.
   - On completion or handover, update checkpoint docs first, then release the lock (`"locked": false`, `"released_at"`, `"last_holder_ide"`, `"last_checkpoint"`).
2. **Checkpoint-first resume (minimum tokens)**:
   - On session start in either IDE, read `docs/DEV_LOCK.json`, `docs/HANDOVER.md`, `docs/CHECKPOINT.md`, and `docs/PENDING_IMPLEMENTATION.md` before touching code — never perform redundant full-repository re-audits.
3. **IDE independence**:
   - The portal (`frontend/` + `backend/` + `data/portal.db`) must operate completely independently of both Cursor and Antigravity via its own UI buttons, APIs, and `Start_Portal.bat` / Docker scripts. Never introduce runtime dependencies on IDE extensions, prompts, or workspace agent files.
4. **Synchronized rules**:
   - Mirror any rule update across `AGENTS.md`, `.cursor/rules/*.mdc`, and `.agents/rules/*.md`.

## Architecture & Stack

- **One portal, local-first**: React + Vite + TypeScript frontend (`frontend/`, `:5173`), FastAPI + SQLAlchemy backend (`backend/`, `:8000`), SQLite authoritative DB (`data/portal.db`), Appium Python mobile execution.
- **Core standalone workflow**:
  `Figma URL → Screens + Elements + Locators + Navigation → QA Clarifications → Manual Test Cases → Approvals → Locator Verification → Appium Python Scripts → Navigation-Driven Execution Plan & Clean-State Init → Physical Device Execution → Downloadable 10-Sheet Excel/HTML Reports`
- **Permanent engineering standards**:
  - **Figma navigation extraction**: Parse both Figma REST `interactions` AND Plugin `reactions` plus `flowStartingPoints`, `transitionNodeID`, `prototypeStartNodeID`, and cross-node destinations; normalize node IDs; expose Navigation Diagnostics without fabricating missing links or swipe directions.
  - **Permanent error-navigation rule (Approved Knowledge Base Rule, all projects; KB key `kb:permanent-rule:error-navigation-same-screen`)**: For validation errors, negative scenarios, or unsuccessful actions, the destination defaults to the same screen as the source; verify the expected error message and confirm no unintended navigation. Successful actions follow the Figma destination. Follow explicitly documented exceptions; if unclear, ask QA via `qa_clarifications` instead of assuming. Auto-resolutions record resolution source `Approved Knowledge Base Rule` (`nav_error_kb_rule.py`).
  - **NAV-PATH-001 self-contained navigation (Approved Knowledge Base Rule, all projects; KB key `kb:permanent-rule:nav-path-001-self-contained-launch-path`)**: Every test case starts with clean-state init + app launch and includes every intermediate screen (verified before the next action), Figma-located navigation action and expected result, followed by the case's own actions. No generic steps ("Navigate to …", "Go to …", "Open … screen"); never omit steps because another case has them. Generated scripts run the full path via `run_navigation_path`; continuous journeys may reuse verified state without trimming manual steps. Missing/ambiguous navigation (launch screen, swipe direction) → `blocked_by_qa` with QA clarification references, never assumed. Enforced deterministically by `navigation_completeness.py` gates at approval, script generation and execution readiness.
  - **TC-SEQ-001 test case sequence + full element verification (Approved Knowledge Base Rule, all projects; KB key `kb:permanent-rule:test-case-sequence-figma-dfd-qa`)**: Test cases are created and ordered in the app navigation sequence. Sequence source: Figma (prototype connections, flowStartingPoints, prototype start node, ordered flows) → approved DFD → QA answer; missing/ambiguous/conflicting order becomes a QA clarification, never assumed. Every case contains the full launch path (NAV-PATH-001) and verifies ALL elements/locators of its target screen (SoftAssertionCollector); elements without a Figma locator are listed with Figma name + node id as "locator missing in Figma — blocked for automation", never dropped or given an invented locator. Within a screen: UI → navigation → functional → positive → negative → boundary → error. Case IDs are preserved (`sequence_index` ordering field). Enforced by `test_case_sequence.py` gates at approval, script generation and execution readiness.
 - **Mandatory QA clarifications**: Never assume undocumented navigation, swipe directions, validation rules, or locator disambiguation; persist structured QA answers in `qa_clarifications` and reuse them across future generation.
  - **Single-screen comprehensive UI verification**: Group element checks into one comprehensive screen UI test case with `SoftAssertionCollector` aggregated assertions so one failed element does not abort independent checks on the same screen while failing the parent case on mandatory failure.
  - **Clean-state & navigation-driven execution**: Start runs in a verified clean app state (`clean_run_start` default, `clean_per_journey`, or QA-authorized `preserve_state`); execute in dynamic confirmed navigation order via `execution_plan_builder.py` (never arbitrary DB order).
  - **Strict Figma-based locator source of truth (supersedes auto-discovery)**: **"Figma defines. Appium verifies. QA clarifies discrepancies."** Extract and preserve exact Figma TestIDs / accessibility IDs (capitalization, spaces, special characters) with full Figma node provenance (`figma_file_key`, `figma_version_id`, `figma_screen_node_id`, `figma_element_node_id`, `figma_element_name`, `provenance_status`) and strict Figma-ancestry screen mapping (allowing identical values across different screens while flagging same-screen duplicates). Appium is restricted strictly to runtime verification and diagnostic mismatch reporting — it must NEVER auto-create production locators, replace Figma values, remap screens, or invent XPath fallbacks. Script readiness validation (`script_readiness.py`) rejects non-Figma, wrong-screen, stale/duplicate, raw-node-ID, or unapproved XPath locators.
  - **Locator source priority (LOC-PRIORITY-001, KB key `kb:permanent-rule:locator-source-priority`)**: Figma test IDs > developer-provided > QA-approved device-captured. Developer-provided identifiers (`developer_provided`, label "Provided by developer", resolution source `Developer Locator Document`) come from a versioned, project-scoped developer locator document (doc name + SHA-256 + line per row); iOS and Android are stored separately (Flutter `Semantics.identifier` → Android `resource-id` strategy `ID`, iOS `accessibilityIdentifier` strategy `ACCESSIBILITY_ID`), values preserved exactly, never XPath; they attach only to imported Figma screens/elements, ambiguous attachments and abbreviated IDs become QA clarifications, and doc screens absent from Figma are reported, never invented. A higher source supersedes a lower one for the same Figma element (rows kept, marked superseded); readiness, NAV-PATH-001, TC-SEQ-001 and script generation accept usable developer rows. Direction QA answers follow Approved DFD → Figma → Device Navigation Observation (targeted, user-authorized; never auto-approved) (`developer_locators.py`, `direction_answers.py`).
  - **DFD & AI-assisted QA resolution (Schema v12)**: Navigation resolution priority is Figma → approved DFD → approved project requirements → previous QA answers → global KB rules → AI suggestions (QA approval required). DFD uploads (PNG/JPG/PDF/SVG/draw.io/JSON) are validated (extension + magic bytes, size limit, sanitized SVG, XML DOCTYPE/ENTITY rejected), stored per project under `data/dfd/<slug>/` with SHA-256 and version history (`dfd_storage.py`). Extraction is deterministic for JSON/draw.io/SVG; AI vision (Cursor primary, Gemini fallback — PDF needs Gemini) only for raster/PDF, cached by hash (`dfd_extraction.py`). DFD edges stay `extracted` until approved; screen mappings are never silent; Figma–DFD conflicts become QA clarifications with both evidences (`dfd_navigation.py`). Figma remains the exclusive locator source. Auto-resolution sources: `Figma`, `Approved DFD`, `Approved Project Requirement`, `Approved Knowledge Base Rule`, `Previous QA Resolution`; manual approvals record `Manual QA Approval` (`navigation_resolver.py`). AI QA suggestions (Cursor primary, Gemini fallback) are batched, cached, evidence-scored and never auto-approved (`qa_ai_suggestions.py`). Every QA approval is versioned into the knowledge base with evidence/applicability/dependencies and flagged for revalidation when its screen or DFD changes (`kb_lifecycle.py`).
 - **Honest pipeline states**: Never mark an end-to-end workflow `completed` unless physical execution and reports actually finished; distinguish `partially_completed`, `awaiting_qa_clarification`, `awaiting_approval`, and `blocked`.
- Every operation must be operable from the portal UI and backend APIs with automatic stage context transfer (project, screens, cases, scripts, device, run IDs).

## Non-Negotiable Guardrails

1. **Protected execution engine (extend-only, never rewrite)**:
   - `backend/app/services/executor.py`
   - `backend/app/automation/session.py`
   - `backend/app/automation/nav.py`
   - Device lock and preflight logic in `backend/app/services/devices.py`
   - Integrate new execution features (e.g. generated script adapter) via additive services/routes without altering protected engine internals or pass/fail semantics.
2. **Appium Python only**: Never introduce Playwright or browser-automation substitutes for mobile automation.
3. **Deterministic first; Cursor AI primary, Gemini optional fallback (Schema v13)**: Use deterministic logic for parsing, navigation resolution, coverage calculation, locator matching, and reporting. Processing priority: deterministic → approved KB rules → Figma + approved DFD → previously approved QA answers → Cursor AI → Gemini fallback (only if enabled) → manual QA (`services/ai/priority.py`). All runtime AI goes through `backend/app/services/ai/` (`run_ai_task`): explicit compact JSON/image inputs only (never repo source, the DB, credentials, devices or other projects), isolated Cursor SDK local agent (empty temp cwd, `tools=[]`, no settings/MCP), pydantic-validated output, Figma locator guard, cache by input hash + source versions, bounded retries, quota → next Cursor model → Gemini. AI output is a suggestion with evidence and Accept / Edit / Reject — never auto-approved, never modifies approved cases, navigation, locators or results, never edits code or runs commands. Keys are Fernet-encrypted, masked and admin-only; tokens/cost are recorded in `ai_requests` only when the provider reports them. The Cursor SDK is a pip library with a bundled bridge — the portal runs without the Cursor/Antigravity desktop apps.
4. **Data & approval preservation**:
   - Never wipe `data/portal.db` or `data/suite_build/` without explicit user instruction.
   - Always create a timestamped backup under `data/backups/` before any schema migration.
   - Preserve existing test cases, case IDs, user clarifications, and approvals during regeneration.
   - Keep SQLite as the active database while maintaining PostgreSQL compatibility (portable SQLAlchemy models, dialect-safe migrations/indexes).
5. **Honest metrics & evidence**:
   - No fabricated locators, results, or completion percentages.
   - Figma-extracted IDs (`figma_extracted`) are never marked `verified` ("Runtime Verified") without real device verification evidence (`locator_evidence` / `POST /api/locators/verify`).
   - Always report **implementation / dev-verified status** separately from **live-validation status** (live Figma fetch, physical device runs).
6. **Restricted live operations**:
   - Never launch mobile apps, create live Appium sessions, execute physical device tests, call live Figma REST (especially while rate-limited), or run destructive migrations without explicit user authorization.
7. **Secrets & isolation**:
   - Never expose raw Figma tokens or secrets in logs, API responses, knowledge records, or git commits.
   - Enforce strict `project_id` isolation on every query, write, job, script, and report.

## Canonical References

- Architecture: `docs/ARCHITECTURE.md`
- Data contracts: `docs/DATA_CONTRACTS.md`
- Master specification: `docs/MASTER_SPECIFICATION.md`
- Implementation status: `docs/IMPLEMENTATION_STATUS.md`
- Requirement matrix: `docs/REQUIREMENT_MATRIX.json`
- Checkpoint & handover: `docs/CHECKPOINT.md`, `docs/HANDOVER.md`, `docs/PENDING_IMPLEMENTATION.md`

## Maintenance Protocol

- Work in small, validated batches with non-overlapping file ownership when delegating to subagents.
- Preserve existing uncommitted work and database records; never blindly reset or overwrite files.
- Run targeted `pytest` and `frontend` (`npx tsc --noEmit` / `npm run build`) checks after each validated module.
- Local backend command from the repo root in PowerShell is `$env:PYTHONPATH = "backend"` followed by `.venv/Scripts/python.exe -m pytest backend/tests/<module>.py -q`. The exported bundle can be checked from its platform folder with `python -m pytest --collect-only`.
- After each validated module, update `docs/HANDOVER.md`, `docs/CHECKPOINT.md`, `docs/IMPLEMENTATION_STATUS.md`, and `docs/REQUIREMENT_MATRIX.json` with completed work, changed files, pending tasks, blockers, and validation evidence, then update/release `docs/DEV_LOCK.json`.
