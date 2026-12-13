# Architecture

Local-first **Intelligent Mobile Automation Portal** — React/Vite UI (`:5173`), FastAPI + SQLite (`:8000`), Appium execution on physical devices.

## Layers

| Layer | Location | Notes |
|-------|----------|--------|
| UI | `frontend/src/pages/*`, `AppShell.tsx`, `AutomationWorkflowPage.tsx` | Primary portal routes + centralized Workflow + execution WS |
| API | `backend/app/api/routes.py`, `auth/permissions.py` | `/api` prefix + strict RBAC route allowlist |
| Services | `backend/app/services/*` | Workflow orchestration, locator management, semantic script gen, `script_execution_adapter.py` + **protected** `executor.py`; shared gates: `portal_platform.py` (PLAT-APPLIC-001), `test_case_canonical.py` (CANON-SCREEN-001), `qa_clarification_eligibility.py` (QA-ELIG-001) before `navigation_completeness.py` NAV/QA/script approvals |
| Runtime automation | `backend/app/automation/*` | Session, **nav.py** (DFD), helpers (**protected**) |
| Data | `data/portal.db`, `data/suite_build/`, `data/uploads/`, `data/dfd/<slug>/` | SQLite active (SCHEMA_VERSION=15, Module/Flow/Screen hierarchy + Automation ID review columns, WAL + `busy_timeout=15000`, composite indexes, PostgreSQL-compatible DDL & migrations) |

## Workflow data flow

**Figma REST (`figma_api_parse.py` v4, `figma_hierarchy.py`):** Supports both full canvas / selected-node (`GET /v1/files/:key/nodes` with `force_live_fetch` cache bypass) and Starter-safe single-file fetches under `data/figma/<slug>/`. Recursively extracts `Project → Module → Flow → Screen/State → Element → Automation ID` hierarchy (preserving `module_name`, `module_node_id`, `flow_name`, `flow_node_id`, `flow_order`, `screen_order`, `design_notes`), excludes hidden/obsolete and decorative `Section Header` frames, unwraps screen card chrome, reconciles misclassified container screens safely (`figma_ingest.py`), and exposes `GET /api/figma/hierarchy` + `/api/locators/automation-id-review*` (`FigmaHierarchyTree.tsx`, `AutomationIdReviewPanel.tsx`).

```text
Figma ingest → screens/elements → figma_extracted locators (repo sync)
            → nav_flows (+ unresolved clarification)
            → test_cases (TC-GEN-UNIV-001: 1 consolidated UI/screen/platform + nav + independent functional/pos/neg/boundary/edge)
            → generated_scripts (Draft until verified locators)
            → executions → reports
```

Locator rule (**Figma defines. Appium verifies. QA clarifies discrepancies.**): All locators originate strictly from Figma ancestry (`services/figma_locator_sync.py`, `POST /api/locators/sync-figma`) preserving exact capitalization/spaces/special characters and full node provenance (`figma_file_key`, `figma_version_id`, `figma_screen_node_id`, `figma_element_node_id`, `figma_element_name`, `provenance_status`). Identical values are allowed across different screens; same-screen duplicates are flagged and raise `qa_clarifications`. Statuses: `figma_extracted` / `verified` / `unverified` / `missing` / `duplicate` / `stale` / `invalid` — Figma IDs are never Appium-verified. `verified` ("Runtime Verified") is set only by verify-only `POST /api/locators/verify` when unique & visible on a device (`match_count == 1`); mismatches never overwrite Figma values and instead log `LocatorEvidence(kind="runtime_mismatch")` + a `qa_clarifications` item surfaced at `GET /api/locators/differences`. `script_readiness.py` enforces `validate_script_figma_provenance()`. Knowledge records sit beside this chain — inform, do not replace runtime evidence.

**Universal Runtime Locator Discovery (`services/runtime_locator_discovery.py`, `GET /api/locators/runtime-discovery/targets`, `POST /api/locators/runtime-discovery/run`):**
- Complements Figma across all existing and future projects (Android & iOS kept strictly separate) without ever modifying or overwriting authoritative Figma Automation IDs.
- Reads missing/unverified target-screen & intermediate `NAV-PATH-001` targets from active cases and scripts, skips non-interactive validation/system triggers (`_is_non_interactive_trigger_label`), and caches verified mappings per `(platform, app_version)`.
- Extracts `resource-id`, `content-desc`, `text`, `hint`/`placeholderValue`, `class`, `clickable`, `enabled`, `displayed`, `bounds`, and parent context from Appium/UiAutomator2 XML.
- Strict selector priority: `ID` → `ACCESSIBILITY_ID` → `TEXT` / `HINT` (`IOS_PREDICATE` on iOS) → validated compound selector (parent context + class + attribute; **never coordinates or index-based absolute XPath**).
- Enforces uniqueness (`count == 1`), visibility, confidence (`>= 0.72`), and ambiguity margin (`>= 0.10`). Refuses to interfere with active runs (`device_busy`).
- Saves discovered alternatives separately (`source='runtime_discovered'`, `provenance_status='runtime_verified_alternative'`, `element_key='{base}__runtime'`), persists the full hierarchy XML snapshot under `data/locator_evidence/<project_id>/<platform>/`, attaches `LocatorEvidence`, refreshes affected scripts, and reports before/after readiness (`readiness_changes[]`). Unresolved items retain `Pending Developer ID Implementation` with exact `missing_attributes`.

**DFD & AI-assisted QA (Schema v12, `api/dfd_routes.py`):**

```text
DFD upload (dfd_storage: validate + sanitize + SHA-256 + versions)
  → extract (dfd_extraction: JSON / draw.io / SVG deterministic; PNG/JPG/PDF → Gemini vision, hash-cached)
  → map screens + compare with Figma (dfd_navigation: confirmed / suggested / ambiguous / unmapped; match / dfd_only / conflict)
  → QA approval → approved_dfd nav_flows (Figma edges never replaced)
  → navigation_resolver (Figma → DFD → requirements → previous QA → KB rules) → remaining questions
  → qa_ai_suggestions (Gemini batched + cached, QA decides) → kb_lifecycle (versioned answers, revalidation)
```

Tables: `dfd_documents`, `dfd_versions`, `dfd_navigation_edges`, `dfd_screen_mappings`, `ai_suggestions`; `knowledge_records` gains `kb_category`, `evidence_json`, `applicability_json`, `dependency_json`, `revalidation_status`. Metrics: `dfd_metrics.py` (SQLite only, zero AI). Gemini access (optional fallback): `gemini_client.py` (REST, key from env or encrypted portal settings, never logged); all AI calls route through `services/ai/` (below).

**Non-device reports** (`services/portal_reports.py`, SQLite only, zero AI): coverage dimensions (Navigation / Functional / UI / Element / Requirement, floored pct) built on `test_coverage_inventory.py`; locator status report; static script validation (syntax + readiness ladder) and scripts ZIP export. Convert Selected runs client-side per-screen batches over `POST /api/test-cases/generate` (progress / cancel / resume).

## Runtime AI — Cursor primary, Gemini optional fallback (Schema v13)

```
caller (module service) ─► deterministic evidence (KB / Figma / approved DFD / previous QA) ── resolved? ─► done
                                   │ unresolved
                                   ▼
services/ai/service.run_ai_task ─► availability (ai_enabled + module toggle + provider key)
   ─► guard.assert_safe_payload (no repo paths / DB / secrets / forbidden keys / size cap)
   ─► cache (ai_requests.cache_key = hash(task, instruction, payload, images, source_versions), same project)
   ─► Cursor models chain (selected or auto → listed models) ─► Gemini fallback (if enabled)
   ─► JSON parse ─► guard.reject_fabricated_locators (Figma values only) ─► pydantic schema
   ─► ai_requests row (tokens/cost only if reported) ─► suggestions (ai_suggestions) ─► QA Accept / Edit / Reject
```

Package `backend/app/services/ai/`: `config_store.py` (ai_settings, module toggles, masked public config), `keystore.py` (Fernet), `providers.py` (Cursor + Gemini), `guard.py`, `service.py`, `priority.py`, `schemas.py`, `modules.py` (module integrations), `jobs.py` (ai_jobs: batched, cancellable, resumable, quota-pause, startup recovery). Routes: `api/ai_routes.py` (`/api/ai/*`). UI: Settings → AI Configuration (`AiConfigurationPanel.tsx`), contextual `AiActionButton.tsx`.

Tables (v13, additive; SQLite rebuild of `ai_suggestions` to make `clarification_id` nullable, backup first): `ai_settings`, `ai_requests`, `ai_jobs`; `ai_suggestions` + `module`, `kind`, `target_type`, `target_ref`, `payload_json`, `provider`, `ai_request_id`.

### Cursor SDK — verified capabilities (2026-12-06, `cursor-sdk` 1.5.5 from PyPI, official docs cursor.com/docs/sdk/python + introspection)

| Capability | Status |
|---|---|
| Package / import | `pip install cursor-sdk` → `import cursor_sdk`; Python ≥ 3.10; bundles a Node bridge (`_vendor/bridge`), so no Cursor desktop app is needed |
| Auth | `api_key=` (user API key or service-account key; Team Admin keys unsupported) or `CURSOR_API_KEY` env |
| Prompting | `Agent.create(AgentOptions(model, api_key, local=LocalAgentOptions(cwd, setting_sources=[], load_parent_rules=False), tools=[]))` → `agent.send(UserMessage(text, images))` → `run.wait()` → `RunResult(status, result, model, duration_ms, usage)` |
| Structured output | **Not native** — portal prompts for JSON and validates with pydantic (retry once on invalid output) |
| Model listing | `Cursor.models.list(api_key=)` → `SDKModel(id, display_name, …)`; `"auto"` lets the server choose; `auto-smart` (Router) needs `optimize_for` and is excluded |
| Identity check | `Cursor.me(api_key=)` (used by Test Connection; no agent run, no tokens) |
| Image input | Supported (`SDKImage.from_data(bytes, mime)`) |
| PDF / document input | **Not supported** → `AiUnsupportedInput`; PDF DFDs use the Gemini fallback when enabled |
| Usage / tokens | `RunResult.usage` (`TokenUsage`) may be `None`; recorded only when present (`usage_reported`) |
| Cost | `agent.get_usage().cost.charged_cents` — may raise `feature_unavailable` for local agents; cost stays null unless reported |
| Rate limits / errors | `RateLimitError` (`retry_after`), `AuthenticationError`, `PermissionDeniedError`, `ConfigurationError`, `NetworkError`, `APITimeoutError`, `CursorAgentError.is_retryable` → mapped to quota / auth / transient / provider errors |
| Local vs cloud | Portal uses **local** agents only (text-only `tools=[]` is local-only); cloud agents would get repo access and are not used |
| Isolation | Empty `TemporaryDirectory` cwd per call (removed afterwards), no tools, no settings sources/rules/MCP; outputs validated; AI never edits code, commits or runs commands |

Live validation: **not performed** — no Cursor API key is configured on this machine (env and portal settings empty); all provider behaviour is covered by mocked tests (`tests/test_ai_service.py`).

## Protected core

Do not rewrite: `executor.py`, `automation/session.py`, `automation/nav.py`, `devices.py` preflight/lock. Extend via routes and additive services only.

## References

- Full requirements: `docs/MASTER_SPECIFICATION.md`
- Contracts: `docs/DATA_CONTRACTS.md`, `docs/PHASE1_ARCHITECTURE_CONTRACT.md`
- Status: `docs/IMPLEMENTATION_STATUS.md`