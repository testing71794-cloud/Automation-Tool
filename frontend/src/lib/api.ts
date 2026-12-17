export type UserSummary = {
  id: number
  email: string
  display_name: string
  is_active: boolean
  platform_role?: string | null
  platform_role_slug?: string | null
  created_at: string
}

export type AuthSession = {
  user: UserSummary
  role_slug?: string | null
  role_label?: string
}

export type ClearDataModule =
  | 'figma_flow'
  | 'figma_inventory'
  | 'test_cases'
  | 'locators'
  | 'scripts'
  | 'automation_execution'
  | 'reports'
  | 'dfd'
  | 'dashboard'
  | 'all_non_figma'

export type ClearModuleDataPreview = {
  project_id: number
  module: ClearDataModule
  description: string
  counts: Record<string, number>
  active_job: { table: string; job_id: string } | null
}

export type ClearModuleDataResult = {
  project_id: number
  module: ClearDataModule
  deleted: Record<string, number>
  updated: Record<string, number>
  total_deleted: number
}

export type RoleOption = {
  id: number
  slug: string
  display_name: string
}

export type WorkerDeviceSummary = {
  udid: string
  worker_id: string
  platform: string
  device_name?: string | null
  status: string
  reserved_holder?: string | null
  last_heartbeat?: string | null
}

export type WorkerSummary = {
  id: string
  display_name: string
  owner_user_id?: number | null
  status: string
  last_heartbeat?: string | null
  devices: WorkerDeviceSummary[]
}

export type ProjectMembership = {
  id: number
  project_id: number
  user_id: number
  user_email: string
  user_display_name: string
  role_slug: string
  role_label: string
}

export type Project = {
  id: number
  name: string
  slug: string
  description?: string | null
  app_package?: string | null
  bundle_id?: string | null
  figma_file_url?: string | null
  figma_file_key?: string | null
  is_active: boolean
  created_at: string
  counts: Record<string, number>
}

export type FigmaAccount = {
  id?: string | null
  email?: string | null
  handle?: string | null
  checked_at?: string | null
}

export type FigmaFetchProgress = {
  project_id: number
  status: 'idle' | 'running' | 'completed' | 'warning' | 'rate_limited' | 'failed'
  stage: string
  label: string
  detail?: string | null
  percent: number
  file_key?: string | null
  scope_node_id?: string | null
  bytes_received?: number | null
  elapsed_ms: number
  updated_at?: string | null
}

export type FigmaConfig = {
  project_id: number
  figma_file_url?: string | null
  figma_file_key?: string | null
  token_configured: boolean
  token_source?: string | null
  token_hint?: string | null
  token_masked?: string | null
  token_saved_at?: string | null
  token_expires_at?: string | null
  token_days_remaining?: number | null
  token_seconds_remaining?: number | null
  token_expired?: boolean
  token_validity_days?: number
  account?: FigmaAccount | null
  rate_limit_limited?: boolean
  rate_limit_until?: string | null
}

export type PipelineJob = {
  job_id: string
  project_id: number
  status: string
  message?: string | null
  current_step?: string | null
  blocker?: { step?: string | null; message?: string } | null
  steps?: { name: string; status: string; message?: string | null; result?: unknown }[]
  include_generate_dry_run?: boolean
  created_at?: string
  updated_at?: string
}

export type TestCase = {
  id: number
  project_id: number
  case_id: string
  module?: string | null
  scenario?: string | null
  title?: string | null
  preconditions?: string | null
  steps?: string | null
  expected_result?: string | null
  test_type?: string | null
  scenario_type?: string | null
  priority?: string | null
  android_status: string
  ios_status: string
  has_script: boolean
  automation_tag?: string | null
  automation_readiness?: string | null
  platform_automation?: Record<string, { status: string; reason?: string | null; eligible?: boolean }>
  approval_status?: string | null
  approved_by?: string | null
  approved_at?: string | null
  screen_id?: number | null
  screen_code?: string | null
  screen_name?: string | null
  figma_module_name?: string | null
  figma_flow_name?: string | null
  is_manual_only?: boolean
  has_platform_script?: boolean
  script_outdated?: boolean
  is_superseded?: boolean
  blocking_reasons?: string[]
  sequence_index?: number | null
  sequence_source?: string | null
  sequence_status?: string | null
}

export type ElementVerificationItem = {
  element_id: number
  element_key: string
  figma_element_name?: string | null
  figma_node_id?: string | null
  type?: string | null
  locator_key?: string | null
  strategy?: string | null
  value?: string | null
  automation:
    | 'figma_locator'
    | 'developer_locator'
    | 'excluded_no_locator'
    | 'excluded_out_of_scope'
    | 'excluded_explicit'
    | 'blocked_missing_locator'
  note?: string | null
}

export type CaseSequenceStatus = {
  status: string
  reasons: string[]
  validation: {
    sequence_status: string
    sequence_source: string
    screen_position: number | null
    sequence_path_screen_ids: number[]
    element_extracted_total?: number
    element_total: number
    elements_excluded_without_locator?: number
    elements_blocked_for_automation: number
    blocking_clarification_ids: number[]
    element_verification: ElementVerificationItem[]
    excluded_elements?: ElementVerificationItem[]
  } | null
}

export type SequenceApplyResult = {
  rule: string
  total_cases: number
  after: Record<string, number>
  resequenced: number
  element_verifications_added: number
  requires_reapproval_case_ids: string[]
  created_clarification_ids: number[]
  failing_by_gap: Record<string, number>
  by_sequence_source: Record<string, number>
}

export type TestCaseCoverageReport = {
  covered: string[]
  uncovered: string[]
  duplicates: string[]
  unsupported: string[]
  blocked: string[]
  clarification_required: string[]
  metrics?: Record<string, { total: number; covered: number; pct: number }>
  dimension_metrics?: Record<string, CoverageDimensionMetric>
  dimension_items?: Record<string, CoverageDimensionItem[]>
}

export type CoverageDimensionMetric = {
  total: number
  covered: number
  proposed: number
  unresolved: number
  pct: number
  pct_with_proposed: number
}

export type CoverageDimensionItem = {
  item_id: string
  screen_id: number | null
  label: string
  state: 'covered' | 'proposed' | 'uncovered' | 'blocked' | 'clarification_required' | string
}

export type TestCaseGenerateCandidate = {
  case_id: string
  category?: string | null
  module?: string | null
  flow_id?: string | null
  flow_sequence?: number | null
  target_screen?: string | null
  screen_id?: number | null
  screen_code?: string | null
  title?: string | null
  preconditions?: string | null
  navigation_steps: string[]
  execution_steps: string[]
  expected_results: string[]
  required_locator_keys: string[]
  android: boolean
  ios: boolean
  automation_readiness?: string | null
  blocked_reason?: string | null
  automation_feasible?: string | null
  test_type?: string | null
  priority?: string | null
  element_count?: number | null
  decorative_skipped?: number | null
}

export type TestCaseGenerationPreview = {
  existing_total?: number
  existing_active?: number
  existing_historical?: number
  unchanged_active_cases?: number
  new_cases_to_generate?: number
  existing_cases_requiring_review?: number
  duplicate_candidates_excluded?: number
  blocked_by_requirements_or_qa?: number
  locator_excluded_ui_screens?: number
  obsolete_for_review?: number
  source_fingerprint_current?: string
  source_fingerprint_stored?: string | null
  source_unchanged_since_last_insert?: boolean
}

export type TestCaseGenerateResult = {
  dry_run: boolean
  project_id: number
  existing_case_count: number
  existing_active_case_count?: number
  generation_preview?: TestCaseGenerationPreview
  candidates: TestCaseGenerateCandidate[]
  scenario_qa_clarifications?: Array<Record<string, unknown>>
  candidate_count: number
  inserted: number
  skipped_existing: number
  inserted_case_ids: string[]
  skipped_existing_title: number
  skipped_existing_screen: number
  skipped_decorative_only: number
  skipped_no_elements: number
  skipped_gaps_already_covered?: number
  skipped_duplicate_inventory?: number
  coverage_inventory?: Record<string, unknown>
  coverage_report?: TestCaseCoverageReport
  message: string
}

export type LastRunStats = {
  run_id?: string | null
  status?: string | null
  platform?: string | null
  passed: number
  failed: number
  blocked: number
  skipped: number
  infra: number
  total: number
  created_at?: string | null
}

export type DashboardStats = {
  project_id: number
  project_name: string
  total: number
  automated: number
  pending: number
  passed: number
  failed: number
  blocked: number
  skipped: number
  /** Script generation % only — not verified automation coverage. */
  coverage_pct: number
  pass_rate_pct: number
  total_cases: number
  automation_eligible: number
  scripts_generated: number
  scripts_syntax_valid: number
  locators_verified_cases: number
  cases_with_locators: number
  figma_screens: number
  figma_elements: number
  nav_flows: number
  last_run: LastRunStats
  ratios: Record<string, number>
  meta?: {
    definitions?: Record<string, string>
    denominators?: Record<string, string>
    warnings?: string[]
    device_inventory?: { status?: string; checked_at?: string | null }
  }
  connected_devices: any[]
  recent_executions: any[]
  module_results: { module: string; counts: Record<string, number> }[]
  trends: any[]
  locator_summary: Record<string, number>
  last_updated?: string
}

export type ReadinessGate = {
  status: 'ready' | 'blocked' | 'pending' | string
  reasons: string[]
}

export type ReadinessDimension = {
  label: string
  phase: 'design_time' | 'runtime'
  status: string
  ready_count: number
  total_count: number
  pct: number
  detail: string
}

export type PlatformReadiness = {
  project_id: number
  project_name: string
  overall_status: string
  design_readiness_status?: string
  runtime_readiness_status?: string
  dimensions?: Record<string, ReadinessDimension>
  gates: Record<string, ReadinessGate>
  counts: Record<string, number>
}

export type DeploymentGate = {
  gate: number
  title: string
  status: string
  evidence: string[]
  reasons: string[]
}

export type DeploymentGatesResponse = {
  app_env: string
  overall_status: string
  gates: DeploymentGate[]
}

export type AcceptanceCheck = {
  id: string
  title: string
  mandatory: boolean
  status: string
  evidence: string[]
  reasons: string[]
}

export type AcceptanceChecklist = {
  overall_status: string
  check_count: number
  mandatory_count: number
  checks: AcceptanceCheck[]
  summary: Record<string, number>
}

export type LocatorCoverage = {
  total: number
  unique_locator_ids?: number
  shared_locator_occurrences?: number
  locators_by_scope?: Record<string, number>
  by_status: Record<string, number>
  design_ready_locators?: number
  design_readiness_status?: string
  design_readiness_pct?: number
  verified: number
  unverified?: number
  discovered: number
  imported: number
  figma_extracted?: number
  invalid: number
  screens_covered: number
  cache_screens: number
  suite_screens: number
  total_pages: number
  cases_with_locators: number
  cases_manual_or_gesture?: number
  cases_with_verified_locators?: number
  cases_without_locators?: number
  missing_element_count?: number
  assertion_targets_without_id_count?: number
  excluded_non_locator_count?: number
  missing_case_key_count?: number
  total_cases: number
}

export type FigmaVersion = {
  id: number
  project_id: number
  file_key: string
  version_id?: string | null
  fetched_at: string
  source_hash: string
  export_path?: string | null
  notes?: string | null
}

export type FigmaIngestResult = {
  project_id: number
  source_path: string
  source_kind: string
  archived_path: string
  source_hash: string
  figma_version_id: number
  file_key: string
  version_id?: string | null
  screens_upserted: number
  elements_upserted: number
  nav_flows?: Record<string, unknown> | null
  message: string
}

export type ScreenRow = {
  id: number
  project_id: number
  figma_version_id?: number | null
  screen_code: string
  figma_node_id: string
  name?: string | null
  original_name?: string | null
  display_name?: string | null
  functional_module?: string | null
  module_status?: string | null
  page_name?: string | null
  module_name?: string | null
  module_node_id?: string | null
  flow_name?: string | null
  flow_node_id?: string | null
  flow_order?: number | null
  screen_order?: number | null
  design_notes?: string | null
  fingerprint?: string | null
  created_at: string
  updated_at: string
  element_count?: number | null
  locator_count?: number | null
  removed_at?: string | null
  removed_by?: string | null
  removed_reason?: string | null
}

export type HierarchyScreenNode = {
  id: number
  screen_code: string
  figma_node_id: string
  viewport_node_id?: string | null
  name?: string | null
  original_name?: string | null
  display_name?: string | null
  functional_module?: string | null
  module_status?: string | null
  screen_order?: number | null
  has_design_notes: boolean
  design_notes?: string | null
  element_count: number
  locator_count: number
  verified_locator_count: number
  test_case_count: number
  approved_case_count: number
  nav_out_count: number
  needs_revalidation: boolean
}

export type HierarchyFlowNode = {
  flow_key: string
  flow_name: string
  flow_node_id?: string | null
  flow_order: number
  release_tag?: string | null
  screen_count: number
  element_count: number
  locator_count: number
  verified_locator_count: number
  test_case_count: number
  approved_case_count: number
  screens: HierarchyScreenNode[]
}

export type HierarchyModuleNode = {
  module_key: string
  module_name: string
  module_node_id?: string | null
  flow_count: number
  screen_count: number
  element_count: number
  locator_count: number
  verified_locator_count: number
  test_case_count: number
  approved_case_count: number
  flows: HierarchyFlowNode[]
}

export type FigmaHierarchyResponse = {
  project_id: number
  summary: {
    module_count: number
    flow_count: number
    screen_count: number
    element_count: number
    locator_count: number
    verified_locator_count: number
    test_case_count: number
    approved_case_count: number
  }
  modules: HierarchyModuleNode[]
}

export type AutomationIdReviewItem = {
  locator_id: number
  screen_id?: number | null
  screen_name?: string | null
  screen_code?: string | null
  module_name?: string | null
  flow_name?: string | null
  flow_order?: number | null
  screen_order?: number | null
  element_key: string
  figma_element_name?: string | null
  figma_element_node_id?: string | null
  figma_screen_node_id?: string | null
  automation_id: string
  strategy: string
  platform: string
  source: string
  provenance_status?: string | null
  verification_status: string
  lifecycle_stage: 'proposed' | 'implemented_unverified' | 'runtime_verified'
  shared_across_screens: boolean
  shared_screen_count: number
  same_screen_duplicate: boolean
  review_status: 'pending_review' | 'approved' | 'change_requested' | 'removed' | 'needs_clarification'
  review_replacement_id?: string | null
  review_notes?: string | null
  reviewed_by?: string | null
  reviewed_at?: string | null
}

export type AutomationIdReviewResponse = {
  project_id: number
  platform: string
  summary: {
    total: number
    unique_ids: number
    shared_across_screens: number
    same_screen_duplicates: number
    approved: number
    change_requested: number
    removed: number
    needs_clarification: number
    pending_review: number
    proposed: number
    implemented_unverified: number
    runtime_verified: number
  }
  items: AutomationIdReviewItem[]
}

export type AutomationIdReconcileScreenRow = {
  screen_id?: number | null
  screen_name: string
  screen_code: string
  figma_node_id?: string | null
  module_name?: string | null
  flow_name?: string | null
  match_method?: string | null
  expected_count: number
  fetched_count: number
  matched_count: number
  missing_count: number
  extra_count: number
  missing_ids: { automation_id: string; element_name?: string; reason?: string }[]
  extra_ids: { automation_id: string; element_name?: string; element_node_id?: string | null }[]
  same_screen_duplicates: string[]
  mismatch_reasons: string[]
  status: string
}

export type AutomationIdReconcileReport = {
  project_id: number
  platform: string
  summary: {
    expected_occurrences: number
    fetched_occurrences: number
    matched_occurrences: number
    expected_unique_ids: number
    fetched_unique_ids: number
    annotated_screens_expected: number
    annotated_screens_fetched: number
    missing_count: number
    extra_count: number
    same_screen_duplicate_count: number
    legitimate_reused_id_count: number
    unlinked_locator_count: number
    exact_match_screens: number
    discrepancy_screens: number
  }
  flow_totals: {
    flow_name: string
    screens: number
    expected: number
    fetched: number
    matched: number
    missing: number
    extra: number
  }[]
  reused_ids: { automation_id: string; screen_count: number; screens: string[] }[]
  screens: AutomationIdReconcileScreenRow[]
}

export type ScreenRemovePreview = {
  project_id: number
  screens: { id: number; name?: string | null; screen_code: string; figma_node_id: string; removed: boolean }[]
  element_count: number
  locator_count: number
  nav_edges_out: number
  nav_edges_in: number
  test_case_count: number
  approved_test_cases: string[]
  draft_test_cases: string[]
  open_qa_clarifications: number
  dfd_screen_mappings: number
  active_job: { table: string; job_id: string } | null
  can_delete_permanently: boolean
}

export type ScreenElement = {
  id: number
  project_id: number
  screen_id: number
  element_key: string
  figma_component_node?: string | null
  name?: string | null
  type?: string | null
  expected_copy?: string | null
  text?: string | null
  bounds?: string | null
  preview_url?: string | null
  preview_field?: string | null
  excluded_from_ui?: boolean
  exclusion_reason?: string | null
  created_at: string
  updated_at: string
}

export type ScreenPreview = {
  screen_id: number
  figma_node_id: string
  screen_code: string
  name?: string | null
  export_matched: boolean
  export_source?: string | null
  preview_url?: string | null
  preview_field?: string | null
  preview_available: boolean
  preview_unavailable_reason?: string | null
  prototype_connections: Record<string, unknown>[]
  prototype_connections_source?: string | null
  prototype_connections_note?: string | null
  elements: ScreenElement[]
}

export type NavFlow = {
  id: number
  project_id: number
  flow_key: string
  from_screen_id?: number | null
  to_screen_id?: number | null
  steps_json?: string | null
  case_ids_json?: string | null
  created_at: string
  updated_at: string
}

export type NavFlowSeedResult = {
  source_path: string
  upserted: number
  message: string
  missing?: boolean
}

export type NavFlowGraphNode = {
  id: number
  screen_code: string
  name?: string | null
  figma_node_id: string
}

export type NavFlowGraphEdge = {
  id: number
  flow_key: string
  from_screen_id: number
  to_screen_id: number
  action?: string | null
}

export type NavFlowGraphUnresolved = {
  id: number
  flow_key: string
  from_screen_id?: number | null
  to_screen_id?: number | null
  kind?: string | null
  locator_id?: string | null
  clarification_required?: boolean
  message?: string
}

export type NavFlowGraph = {
  project_id: number
  nodes: NavFlowGraphNode[]
  edges: NavFlowGraphEdge[]
  unresolved_connections?: NavFlowGraphUnresolved[]
  clarification_required?: boolean
}

export type KnowledgeRecord = {
  id: number
  project_id: number | null
  scope: string
  source: string
  version: string
  category: string
  title: string
  body: string
  summary?: string | null
  approval_status: string
  confidence?: number | null
  evidence_ref?: string | null
  updated_at: string
}

export type ReferenceDoc = {
  id: number
  project_id: number
  document: string
  version_no: number
  current: boolean
  filename: string
  aliases: { filename: string; sha256: string }[]
  file_type: string
  size_bytes: number | null
  sha256: string | null
  content_sha256: string | null
  parse_status: string
  parse_error: string | null
  frame_count: number
  error_message_count: number
  approval_status: string
  revalidation_status: string | null
}

export type ReferenceFrameRef = {
  code: string
  title: string
  screen_id: number | null
  platforms: string[]
  removed_in_design?: boolean
}

export type ReferenceReport = {
  frames_total: number
  counts: { mapped: number; ambiguous: number; missing: number }
  mapped_without_element_data: number
  mapped_without_locators: number
  by_document: {
    document: string
    file: string
    frames: number
    mapped: ReferenceFrameRef[]
    ambiguous: ReferenceFrameRef[]
    missing: ReferenceFrameRef[]
    no_element_data: ReferenceFrameRef[]
  }[]
  referenced_but_absent: { code: string; documents: string[] }[]
}

let scopedProjectId: number | null = null

export function setScopedProject(id: number | null) {
  scopedProjectId = id
}

/** Adds the current project scope to an API URL (also used for plain download links). */
export function withProject(path: string): string {
  if (
    scopedProjectId == null ||
    !path.startsWith('/api/') ||
    path.startsWith('/api/projects') ||
    path.startsWith('/api/auth/')
  ) {
    return path
  }
  const url = new URL(path, window.location.origin)
  if (!url.searchParams.has('project_id')) url.searchParams.set('project_id', String(scopedProjectId))
  return url.pathname + url.search
}

const dashboardInflight = new Map<string, Promise<DashboardStats>>()

let unauthorizedHandler: (() => void) | null = null

/** Clears client session and redirects to login when a protected API returns 401. */
export function setUnauthorizedHandler(handler: (() => void) | null) {
  unauthorizedHandler = handler
}

function apiErrorMessage(status: number, body: string): string {
  const trimmed = body.trim()
  if (trimmed.startsWith('{')) {
    try {
      const parsed = JSON.parse(trimmed) as { detail?: string | { message?: string } }
      if (typeof parsed.detail === 'string' && parsed.detail) return parsed.detail
      if (parsed.detail && typeof parsed.detail === 'object' && parsed.detail.message) {
        return parsed.detail.message
      }
    } catch {
      /* ignore */
    }
  }
  if (status === 401) return 'Authentication required — please sign in.'
  if (status === 403) return 'Insufficient permissions for this action.'
  if (status === 502 || status === 503 || status === 504) {
    return `Backend API is unreachable (HTTP ${status}). Verify the FastAPI server is running on http://127.0.0.1:8000 or restart via Start_Portal.sh (macOS) / Start_Portal.bat (Windows).`
  }
  return trimmed || `Request failed (HTTP ${status})`
}

export interface AiProviderState {
  configured: boolean
  key_masked: string | null
  key_source: 'portal_settings' | 'environment' | 'none'
  model?: string
}

export interface AiConfig {
  ai_enabled: boolean
  cursor_model: string
  gemini_fallback_enabled: boolean
  modules: Record<string, boolean>
  module_labels: Record<string, string>
  cursor: AiProviderState
  gemini: AiProviderState
  cursor_sdk_installed: boolean
  processing_priority: { rank: number; source: string; label: string }[]
}

export interface AiModel {
  id: string
  display_name: string
  description?: string
}

export interface AiAvailability {
  module: string
  available: boolean
  reason: string | null
  providers?: string[]
}

export interface AiRequestRow {
  id: number
  module: string
  task: string
  provider: string | null
  model: string | null
  status: string
  cache_hit: boolean
  attempts: number
  tokens_in: number | null
  tokens_out: number | null
  tokens_total: number | null
  cost_cents: number | null
  usage_reported: boolean
  duration_ms: number | null
  error_code: string | null
  error_message: string | null
  fallback_trail: { provider: string; model: string | null; result: string }[]
  created_at: string | null
}

export interface AiModuleSuggestion {
  id: number
  label: string
  module: string
  kind: string
  target_type: string | null
  target_ref: string | null
  status: string
  summary: string | null
  reasoning: string | null
  payload: Record<string, any>
  evidence: Record<string, any>
  provider: string | null
  model: string | null
  final_answer: string | null
  decided_by: string | null
}

export interface AiActionResult {
  module: string
  task: string
  action: string
  label: string
  availability: AiAvailability
  deterministic: Record<string, any>
  resolved_by: string
  priority_trace: { layer: string; result: string; provider?: string | null; model?: string | null }[]
  ai: {
    status: string
    provider: string | null
    model: string | null
    message: string
    data: any
    tokens_in: number | null
    tokens_out: number | null
    tokens_total: number | null
    cost_cents: number | null
    usage_reported: boolean
    duration_ms: number | null
    request_id: number | null
  } | null
  provider: string | null
  model: string | null
  suggestions: AiModuleSuggestion[]
  operation?: string
  cases_analyzed?: number
  ai_summary?: string | null
  no_issues_message?: string | null
  previously_decided_suggestions?: AiModuleSuggestion[]
  explanation?: any
  diff?: { counts: Record<string, number>; [k: string]: any } | null
  summary?: any
  review?: any
}

export interface AiJobRow {
  id: number
  task: string
  status: string
  total: number
  done: number
  remaining: number
  error: string | null
  resumable: boolean
  created_at: string | null
}

export class ApiError extends Error {
  status: number
  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

const _inflightGets = new Map<string, Promise<unknown>>()
const DEFAULT_GET_TIMEOUT_MS = 30_000

function _isAbortError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false
  const name = String((err as { name?: string }).name || '')
  if (name === 'AbortError') return true
  const msg = String((err as { message?: string }).message || err)
  // Chromium abort() without reason: "signal is aborted without reason"
  return /signal is aborted|aborted without reason|The operation was aborted/i.test(msg)
}

function _normalizeAbortReason(reason: unknown): string | null {
  if (typeof reason === 'string' && reason.trim()) return reason.trim()
  if (reason && typeof reason === 'object' && 'message' in reason) {
    const nested = String((reason as { message?: string }).message || '').trim()
    if (nested) return nested
  }
  return null
}

function _abortReasonMessage(err: unknown, signal?: AbortSignal | null): string | null {
  if (!_isAbortError(err)) return null
  const fromSignal = _normalizeAbortReason(
    signal && 'reason' in signal ? (signal as AbortSignal & { reason?: unknown }).reason : undefined,
  )
  if (fromSignal) return fromSignal
  const fromCause = _normalizeAbortReason((err as { cause?: unknown }).cause)
  if (fromCause) return fromCause
  const msg = String((err as { message?: string }).message || '').trim()
  if (/^(superseded|cancelled|timeout:\d+)$/i.test(msg)) return msg
  return null
}

async function _executeFetch<T>(
  url: string,
  path: string,
  init?: RequestInit,
  timeoutMs: number = DEFAULT_GET_TIMEOUT_MS,
): Promise<T> {
  const method = (init?.method || 'GET').toUpperCase()
  const useTimeout = method === 'GET' && !init?.signal
  const controller = useTimeout ? new AbortController() : null
  const activeSignal = init?.signal ?? controller?.signal ?? null
  const timer = controller
    ? window.setTimeout(() => {
        try {
          controller.abort(`timeout:${timeoutMs}`)
        } catch {
          controller.abort()
        }
      }, timeoutMs)
    : null
  let res: Response
  try {
    res = await fetch(url, {
      credentials: 'include',
      ...init,
      signal: activeSignal ?? undefined,
    })
  } catch (err) {
    if (_isAbortError(err)) {
      const reason = _abortReasonMessage(err, activeSignal)
      if (reason === 'superseded' || reason === 'cancelled') {
        throw new ApiError(`Request ${reason} (${path}).`, 499)
      }
      const secs = Math.round(timeoutMs / 1000)
      throw new ApiError(
        `Request timed out after ${secs}s (${path}). Please retry.`,
        408,
      )
    }
    throw new ApiError(
      'Cannot reach the portal backend API (network error). Verify http://127.0.0.1:8000 is running.',
      0,
    )
  } finally {
    if (timer !== null) window.clearTimeout(timer)
  }
  if (res.status === 401 && !path.startsWith('/api/auth/login')) {
    unauthorizedHandler?.()
    throw new ApiError('Authentication required — please sign in.', 401)
  }
  if (!res.ok) {
    const text = await res.text()
    throw new ApiError(apiErrorMessage(res.status, text), res.status)
  }
  if (res.status === 204) return undefined as T
  const contentType = res.headers.get('content-type') || ''
  if (contentType.includes('application/json')) return res.json()
  return (await res.blob()) as T
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const url = withProject(path)
  const method = (init?.method || 'GET').toUpperCase()
  // Deduplicate concurrent identical GET requests (e.g., StrictMode double-mount & sibling widgets)
  if (method === 'GET' && !init?.signal) {
    const existing = _inflightGets.get(url)
    if (existing) return existing as Promise<T>
    const promise = _executeFetch<T>(url, path, init).finally(() => {
      _inflightGets.delete(url)
    })
    _inflightGets.set(url, promise)
    return promise
  }
  return _executeFetch<T>(url, path, init)
}

export type TestCasesSummary = {
  total: number
  active_total?: number
  superseded_total?: number
  historical_total?: number
  all_rows_total?: number
  approved: number
  superseded_approved?: number
  draft: number
  draft_platform_applicable?: number
  not_applicable_on_platform?: number
  ready_for_approval?: number
  platform?: string
  rejected: number
  with_scripts: number
  with_scripts_platform?: number
  android_scripts: number
  ios_scripts: number
  total_script_files: number
  outdated_scripts?: number
  automatable_approved: number
  manual_only?: number
  by_category?: Record<string, number>
  by_scenario_type?: Record<string, number>
  approval_summary?: { counts?: { blocked_by_qa?: number }; [key: string]: any }
  modules_count: number
  figma_flows: string[]
}

export const api = {
  authLogin: (email: string, password: string) =>
    request<AuthSession>('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password }),
    }),
  authLogout: () => request<{ status: string }>('/api/auth/logout', { method: 'POST' }),
  authMe: () => request<AuthSession>('/api/auth/me'),
  authRoles: () => request<RoleOption[]>('/api/auth/roles'),
  authUsers: (q?: string) => request<UserSummary[]>(`/api/auth/users${q ? `?q=${encodeURIComponent(q)}` : ''}`),
  createUser: (body: { email: string; password: string; display_name?: string; platform_role_slug?: string | null }) =>
    request<UserSummary>('/api/auth/users', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  updateUser: (
    userId: number,
    body: { display_name?: string; is_active?: boolean; platform_role_slug?: string | null; new_password?: string },
  ) =>
    request<UserSummary>(`/api/auth/users/${userId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  workers: () => request<{ total: number; items: WorkerSummary[] }>('/api/workers'),
  iosExecutionConfig: (projectId?: number) =>
    request<{
      project_id: number
      scope: string
      url_scope?: string
      appium_url: string
      device_udid: string
      preferred_device_udid?: string
      ssh_user?: string
      global_appium_url?: string
      project_appium_url?: string
    }>(`/api/execution/ios-config${projectId ? `?project_id=${projectId}` : ''}`),
  saveIosExecutionConfig: (
    projectId: number,
    body: {
      appium_url: string
      device_udid?: string
      preferred_device_udid?: string
      ssh_user?: string
      project_override?: boolean
    },
  ) =>
    request<{
      project_id: number
      scope: string
      url_scope?: string
      appium_url: string
      device_udid: string
      preferred_device_udid?: string
      ssh_user?: string
      global_appium_url?: string
      project_appium_url?: string
    }>(`/api/execution/ios-config?project_id=${projectId}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  projectMemberships: (projectId: number) =>
    request<ProjectMembership[]>(`/api/auth/projects/${projectId}/memberships`),
  addProjectMembership: (projectId: number, body: { user_email: string; role_slug: string }) =>
    request<ProjectMembership>(`/api/auth/projects/${projectId}/memberships`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  updateProjectMembership: (projectId: number, userId: number, body: { role_slug: string }) =>
    request<ProjectMembership>(`/api/auth/projects/${projectId}/memberships/${userId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  removeProjectMembership: (projectId: number, userId: number) =>
    request<{ status: string }>(`/api/auth/projects/${projectId}/memberships/${userId}`, {
      method: 'DELETE',
    }),
  projects: () => request<Project[]>('/api/projects'),
  activeProject: () => request<Project>('/api/projects/active'),
  createProject: (body: { name: string; description?: string; app_package?: string; bundle_id?: string; figma_file_url?: string; activate?: boolean }) =>
    request<Project>('/api/projects', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  activateProject: (id: number) => request<Project>(`/api/projects/${id}/activate`, { method: 'POST' }),
  previewClearModuleData: (projectId: number, module: ClearDataModule) =>
    request<ClearModuleDataPreview>(
      `/api/projects/${projectId}/clear-module-data/preview?module=${encodeURIComponent(module)}`,
    ),
  clearModuleData: (projectId: number, module: ClearDataModule) =>
    request<ClearModuleDataResult>(`/api/projects/${projectId}/clear-module-data`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ module, confirm: 'CLEAR' }),
    }),
  screenRemovePreview: (projectId: number, screenIds: number[]) =>
    request<ScreenRemovePreview>(
      `/api/projects/${projectId}/screens/remove-preview?screen_ids=${screenIds.join(',')}`,
    ),
  removeScreens: (projectId: number, screenIds: number[], reason?: string) =>
    request<{ removed: number; already_removed: number }>(`/api/projects/${projectId}/screens/remove`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ screen_ids: screenIds, reason: reason || null }),
    }),
  restoreScreens: (projectId: number, screenIds: number[]) =>
    request<{ restored: number; not_removed: number }>(`/api/projects/${projectId}/screens/restore`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ screen_ids: screenIds }),
    }),
  deleteScreensPermanently: (projectId: number, screenIds: number[], includeDraftCases: boolean) =>
    request<{ deleted_screens: number; deleted: Record<string, number>; deleted_draft_cases: string[] }>(
      `/api/projects/${projectId}/screens/delete-permanent`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ screen_ids: screenIds, confirm: 'DELETE', include_draft_cases: includeDraftCases }),
      },
    ),
  updateProject: (
    id: number,
    body: {
      name?: string
      description?: string | null
      app_package?: string | null
      bundle_id?: string | null
      figma_file_url?: string | null
      figma_file_key?: string | null
      archived?: boolean
    },
  ) =>
    request<Project>(`/api/projects/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  previewHardDeleteProject: (id: number) =>
    request<{
      project_id: number
      project_name: string
      slug: string
      is_active: boolean
      row_counts: Record<string, number>
      total_rows: number
      disk_dirs: string[]
      active_job: { table: string; job_id: string } | null
    }>(`/api/projects/${id}/hard-delete/preview`),
  hardDeleteProject: (id: number, confirm: string, deleteFiles = true) =>
    request<{
      deleted_project_id: number
      deleted_project_name: string
      slug: string
      deleted_rows: Record<string, number>
      total_deleted_rows: number
      removed_dirs: string[]
      backup_path: string | null
      next_active_project_id: number | null
      message: string
    }>(`/api/projects/${id}?confirm=${encodeURIComponent(confirm)}&delete_files=${deleteFiles ? 'true' : 'false'}`, {
      method: 'DELETE',
    }),
  databaseHealth: () =>
    request<{
      dialect: string
      schema_version: number
      table_count: number
      tables: string[]
      foreign_keys_ok: boolean
      integrity: string
      backup_count: number
      latest_backup: string | null
      postgresql_ddl_ready: boolean
      postgresql_ddl_statements: number
      project_count: number
    }>('/api/system/database-health'),
  dashboard: (platform = 'android') => {
    const path = withProject(`/api/dashboard?platform=${encodeURIComponent(platform)}`)
    const existing = dashboardInflight.get(path)
    if (existing) return existing
    const pending = request<DashboardStats>(path).finally(() => {
      dashboardInflight.delete(path)
    })
    dashboardInflight.set(path, pending)
    return pending
  },
  readiness: () => request<PlatformReadiness>('/api/readiness'),
  figmaReadiness: (refresh = false) =>
    request<Record<string, unknown>>(`/api/figma/readiness?refresh=${refresh ? 'true' : 'false'}`),
  figmaHierarchy: () => request<FigmaHierarchyResponse>('/api/figma/hierarchy'),
  deploymentGates: () => request<DeploymentGatesResponse>('/api/deployment/gates'),
  acceptanceChecklist: () => request<AcceptanceChecklist>('/api/acceptance/checklist'),
  testCases: (params: Record<string, string | number | boolean | undefined>, signal?: AbortSignal) => {
    const q = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== '') q.set(k, String(v))
    })
    const path = `/api/test-cases?${q}`
    // Large projects (P7 readiness join) can exceed the default 30s GET abort.
    if (signal) {
      return request<{
        project_id: number
        project_name: string
        total: number
        page?: number
        page_size?: number
        items: TestCase[]
        modules: string[]
        summary?: TestCasesSummary
      }>(path, { cache: 'no-store', signal })
    }
    const controller = new AbortController()
    const timer = window.setTimeout(() => controller.abort(), 60_000)
    return _executeFetch<{
      project_id: number
      project_name: string
      total: number
      page?: number
      page_size?: number
      items: TestCase[]
      modules: string[]
      summary?: TestCasesSummary
    }>(withProject(path), path, { cache: 'no-store', signal: controller.signal }, 60_000).finally(() =>
      window.clearTimeout(timer),
    )
  },
  caseSequence: (caseId: string) =>
    request<CaseSequenceStatus>(`/api/test-cases/${encodeURIComponent(caseId)}/sequence`),
  applySequence: () =>
    request<SequenceApplyResult>(`/api/test-cases/sequence/apply`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    }),
  updateTestCase: (caseId: string, body: Partial<TestCase>) =>
    request<TestCase>(`/api/test-cases/${caseId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  generateTestCases: (
    body: {
      dry_run?: boolean
      screen_ids?: number[]
      limit?: number
      categories?: string[]
      fix_gaps_only?: boolean
    } = {},
  ) =>
    request<TestCaseGenerateResult>('/api/test-cases/generate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dry_run: true, ...body }),
    }),
  fixCoverageGaps: (
    body: {
      screen_id?: number
      case_ids?: string[]
      use_ai?: boolean
      platform?: string
    } = {},
  ) =>
    request<
      AiActionResult & {
        message: string
        inserted_count: number
        updated_count: number
        ai_suggestions_created: number
        remaining_gap_count: number
      }
    >('/api/test-cases/fix-coverage-gaps', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  setElementUiExclusion: (
    elementId: number,
    body: { excluded_from_ui: boolean; exclusion_reason?: string | null },
  ) =>
    request<{ element: ScreenElement; excluded_from_ui: boolean; exclusion_reason: string | null }>(
      `/api/elements/${elementId}/exclusion`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      },
    ),
  deleteTestCases: (body: {
    case_ids: string[]
    include_approved?: boolean
    include_with_results?: boolean
  }) =>
    request<{
      deleted_case_ids: string[]
      deleted: Record<string, number>
      blocked_case_ids: string[]
      missing_case_ids: string[]
      message: string
    }>('/api/test-cases/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  testCaseReviewEligibility: (caseId: string, platform = 'android') =>
    request<{
      case_id: string
      review_status: string
      platform: string
      can_approve: boolean
      can_resolve_qa: boolean
      can_revalidate: boolean
      rule_ids: string[]
      reasons: string[]
      blocking_clarification_ids: number[]
      qa_clarifications: {
        id: number
        question_key: string
        status: string
        question: string
        answer?: string | null
        category?: string | null
      }[]
    }>(withProject(`/api/test-cases/review-eligibility/${encodeURIComponent(caseId)}?platform=${platform}`)),
  testCaseApprovalSummary: (platform = 'android') =>
    request<{
      platform: string
      total: number
      counts: Record<string, number>
      ready_for_approval_case_ids: string[]
      draft_ready_for_approval_case_ids?: string[]
      draft_ready_for_approval_count?: number
      platform_applicable_draft_count?: number
      not_applicable_on_platform_count?: number
      blocked_by_qa_case_ids: string[]
    }>(withProject(`/api/test-cases/approval-summary?platform=${platform}`)),
  reconcileTestCaseRules: (body?: { platform?: string; case_ids?: string[] }) =>
    request<any>(withProject('/api/test-cases/reconcile-rules'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    }),
  approveTestCases: (body: {
    case_ids?: string[]
    approve_all_drafts?: boolean
    approve_all_eligible?: boolean
    platform?: string
    status?: string
    admin_override_nav_path?: boolean
  }) =>
    request<{
      updated: number
      status: string
      case_ids: string[]
      message: string
      nav_path_rejected?: { case_id: string; nav_path_status: string; reasons: string[]; blocking_clarification_ids: number[] }[]
      nav_path_warnings?: { case_id: string; nav_path_status: string; reasons: string[]; blocking_clarification_ids: number[] }[]
    }>('/api/test-cases/approve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  elementChecks: (caseId: string) => request<any[]>(`/api/test-cases/${caseId}/element-checks`),
  importSuite: async (file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return request<any>('/api/import', { method: 'POST', body: fd })
  },
  locators: (params: Record<string, string | number | undefined>) => {
    const q = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== '') q.set(k, String(v))
    })
    return request<{
      total: number
      page?: number
      page_size?: number
      items: any[]
      screen_options?: { id: string; label: string }[]
      has_unlinked_screens?: boolean
      coverage?: LocatorCoverage
      tier_summary?: {
        total: number
        tiers: Record<string, number>
        by_status: Record<string, number>
        evidence_count: number
      }
    }>(`/api/locators?${q}`)
  },
  missingLocators: (platform = 'android') =>
    request<any>(`/api/locators/missing?platform=${encodeURIComponent(platform)}`),
  refreshScreenFromFigma: (screenId: number, payload?: { file_key?: string; platform?: string }) =>
    request<any>(`/api/screens/${screenId}/refresh-figma`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {}),
    }),
  runtimeDiscoveryTargets: (platform = 'android', appVersion?: string) =>
    request<any>(
      `/api/locators/runtime-discovery/targets?platform=${encodeURIComponent(platform)}${appVersion ? `&app_version=${encodeURIComponent(appVersion)}` : ''}`,
    ),
  runRuntimeDiscovery: (payload: {
    platform?: string
    device_udid?: string
    app_package?: string
    app_version?: string
    case_ids?: string[]
    authorize_device?: boolean
    refresh_scripts?: boolean
  }) =>
    request<any>('/api/locators/runtime-discovery/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  syncFigmaLocators: (platform = 'android') =>
    request<any>('/api/locators/sync-figma', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ platform }),
    }),
  locatorDifferences: (platform = 'android') =>
    request<any>(`/api/locators/differences?platform=${encodeURIComponent(platform)}`),
  locatorConflicts: (platform?: string) =>
    request<any>(`/api/locators/conflicts${platform ? `?platform=${encodeURIComponent(platform)}` : ''}`),
  automationIdReview: (platform = 'android') =>
    request<AutomationIdReviewResponse>(
      `/api/locators/automation-id-review?platform=${encodeURIComponent(platform)}`,
    ),
  submitAutomationIdFeedback: (
    items: {
      locator_id: number
      decision: 'approved' | 'change_requested' | 'removed' | 'needs_clarification'
      replacement_id?: string | null
      notes?: string | null
      create_clarification?: boolean
    }[],
  ) =>
    request<{ updated: number; clarifications_created: number; errors: any[] }>(
      '/api/locators/automation-id-review/feedback',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ items }),
      },
    ),
  reconcileAutomationIds: async (file: File, platform = 'android') => {
    const fd = new FormData()
    fd.append('file', file)
    return request<AutomationIdReconcileReport>(
      `/api/locators/automation-id-review/reconcile?platform=${encodeURIComponent(platform)}`,
      { method: 'POST', body: fd },
    )
  },
  resolveLocatorConflict: (body: {
    keep_locator_id: number
    deprecate_locator_ids: number[]
    strategy?: string
    value?: string
    notes?: string
  }) =>
    request<any>('/api/locators/conflicts/resolve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  locatorEvidence: (locatorId?: number) =>
    request<{ total: number; items: any[] }>(
      locatorId != null ? `/api/locators/${locatorId}/evidence` : '/api/locators/evidence',
    ),
  bulkVerifyLocators: (
    body: {
      locator_ids?: number[]
      platform?: string
      device_udid?: string
      app_package?: string
      dry_run?: boolean
      authorize_device?: boolean
    },
    opts?: { mode?: 'verify_all' | 'verify_screen' | 'retry_failed'; screen_id?: number },
  ) => {
    const qs = new URLSearchParams()
    if (opts?.mode) qs.set('mode', opts.mode)
    if (opts?.screen_id != null) qs.set('screen_id', String(opts.screen_id))
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return request<any>(`/api/locators/verify-bulk${suffix}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
  },
  remapCaseLocators: (platform = 'android') =>
    request<any>(`/api/locators/remap-cases?platform=${encodeURIComponent(platform)}`, {
      method: 'POST',
    }),
  autoResolveLocatorClarifications: (platform = 'android') =>
    request<any>(`/api/clarifications/auto-resolve-locator-issues?platform=${encodeURIComponent(platform)}`, {
      method: 'POST',
    }),
  createLocator: (body: any) =>
    request('/api/locators', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  updateLocator: (id: number, body: any) =>
    request(`/api/locators/${id}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  captureHierarchy: (body: any) =>
    request('/api/locators/capture-hierarchy', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  discoverLocators: (body: Record<string, unknown> = {}) =>
    request<any>('/api/locators/discover', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  verifyLocator: (body: any) =>
    request('/api/locators/verify', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  generateScripts: (body: any) =>
    request<any[]>('/api/scripts/generate', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  scriptsSummary: (params: { platform?: string; signal?: AbortSignal } = {}) => {
    const q = new URLSearchParams()
    if (params.platform) q.set('platform', params.platform)
    const qs = q.toString()
    return request<{
      project_id: number
      total_cases: number
      approved_cases: number
      eligible_cases: number
      manual_only_cases: number
      unique_cases_with_scripts: number
      android_scripts: number
      ios_scripts: number
      total_script_files: number
      duplicates_found: number
      orphans_found: number
      readiness?: {
        platform: string
        total: number
        design_ready: number
        ready_for_execution: number
        runtime_verified: number
        pending_developer_id: number
        blocked: number
        no_ui_coverage: number
        draft: number
        by_status: Record<string, number>
      }
    }>(`/api/scripts/summary${qs ? `?${qs}` : ''}`, { cache: 'no-store', signal: params.signal })
  },
  scripts: (params: { platform?: string; case_id?: string; module?: string; signal?: AbortSignal } = {}) => {
    const q = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => typeof v === 'string' && v && q.set(k, v))
    // Script list computes readiness for every row; allow longer than default 30s GET timeout
    // so Execution page bootstrap does not fail under SQLite contention with connectivity probes.
    const path = `/api/scripts?${q}`
    if (params.signal) {
      return request<any[]>(path, { cache: 'no-store', signal: params.signal })
    }
    const controller = new AbortController()
    const timer = window.setTimeout(() => controller.abort(), 60_000)
    return _executeFetch<any[]>(withProject(path), path, { cache: 'no-store', signal: controller.signal }, 60_000)
      .finally(() => window.clearTimeout(timer))
  },
  script: (id: number, signal?: AbortSignal) =>
    request<any>(`/api/scripts/${id}`, { cache: 'no-store', signal }),
  updateScript: (id: number, content: string) =>
    request(`/api/scripts/${id}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ content }) }),
  scriptValidation: (params: { platform?: string; ids?: number[]; simulate?: boolean } = {}) => {
    const q = new URLSearchParams()
    if (params.platform) q.set('platform', params.platform)
    if (params.ids?.length) q.set('ids', params.ids.join(','))
    if (params.simulate !== undefined) q.set('simulate', String(params.simulate))
    return request<any>(`/api/scripts/validation?${q}`)
  },
  fixRevalidateScripts: (body: { platform?: string; script_ids?: number[]; force_overwrite_manual?: boolean }) =>
    request<any>('/api/scripts/fix-revalidate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  importLocators: (items: any[]) =>
    request<{ inserted: number; skipped_existing: string[]; errors: string[] }>('/api/locators/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items }),
    }),
  coverageReport: () => request<any>('/api/reports/coverage'),
  approvedCoverageReport: () =>
    request<{
      project_id: number
      total: number
      approved_link: number
      draft_or_unvalidated: number
      blocked: number
      uncovered: number
      approved_link_pct: number | null
      scope: string
      items: {
        item_id: string
        state: string
        screen_id: number | null
        requirement_code: string | null
        approved_case_ids: string[]
      }[]
    }>('/api/reports/approved-coverage'),
  locatorReport: () => request<any>('/api/reports/locators'),
  scriptReport: () => request<any>('/api/reports/scripts'),
  generationReport: () => request<any>('/api/reports/generation'),
  devices: (platform = 'android', appPackage?: string) =>
    request<any[]>(`/api/devices?platform=${platform}${appPackage ? `&app_package=${encodeURIComponent(appPackage)}` : ''}`),
  preflight: (body: any) =>
    request('/api/execution/preflight', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  preflightRetry: (body: any) =>
    request('/api/execution/preflight/retry', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  androidReconnectDevice: (udid: string, params: { app_package?: string; timeout_s?: number } = {}) => {
    const q = new URLSearchParams()
    if (params.app_package) q.set('app_package', params.app_package)
    if (params.timeout_s != null) q.set('timeout_s', String(params.timeout_s))
    const qs = q.toString()
    return request<Record<string, unknown>>(
      `/api/devices/android/${encodeURIComponent(udid)}/reconnect${qs ? `?${qs}` : ''}`,
      { method: 'POST' },
    )
  },
  executionSmokeTest: (
    body: {
      platform: string
      device_udid?: string
      appium_url?: string
      app_package?: string
      app_activity?: string
      bundle_id?: string
      app_path?: string
    },
    repeat = 1,
  ) =>
    request<any>(`/api/execution/smoke-test?repeat=${encodeURIComponent(String(repeat))}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  executionAppConfig: (params: { platform?: string; device_udid?: string; app_build_path?: string } = {}) => {
    const q = new URLSearchParams()
    if (params.platform) q.set('platform', params.platform)
    if (params.device_udid) q.set('device_udid', params.device_udid)
    if (params.app_build_path) q.set('app_build_path', params.app_build_path)
    const qs = q.toString()
    return request<{
      project_id: number
      project_name: string
      platform: string
      app_package?: string | null
      app_activity?: string | null
      bundle_id?: string | null
      device_udid?: string | null
      app_build_path?: string | null
      appium_url?: string | null
      sources: Record<string, string | null>
      builds: any[]
      installed_candidates: string[]
    }>(`/api/execution/app-config${qs ? `?${qs}` : ''}`)
  },
  prepareExecution: (body: {
    scope: 'selected' | 'module' | 'all'
    platform: 'android' | 'ios'
    case_ids?: string[]
    script_ids?: number[]
    module?: string
    auto_generate_missing?: boolean
    require_approved?: boolean
  }) =>
    request<{
      project_id: number
      platform: string
      scope: string
      module?: string | null
      eligible_case_ids: string[]
      executable_case_ids: string[]
      executable_script_ids: number[]
      blocked_case_ids: string[]
      excluded_manual_cases: any[]
      excluded_unapproved_cases: any[]
      auto_generated_case_ids: string[]
      plan: any
      message: string
    }>('/api/execution/prepare', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  startUnifiedExecution: (body: {
    platform: string
    case_ids?: string[]
    script_ids?: number[]
    module?: string
    run_all?: boolean
    device_udid?: string
    device_udids?: string[]
    appium_url?: string
    appium_urls_by_device?: Record<string, string>
    app_package?: string
    app_activity?: string
    app_build_path?: string
    bundle_id?: string
    reset_strategy?: string
    preserve_state_authorized?: boolean
    auto_generate_scripts?: boolean
    allow_draft?: boolean
    authorize_device?: boolean
  }) =>
    request<any>('/api/execution/unified/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  startExecution: (body: any) =>
    request('/api/execution/start', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  startScriptAdapterExecution: (body: {
    platform: string
    case_ids?: string[]
    script_ids?: number[]
    device_udid?: string
    appium_url?: string
    app_package?: string
    app_activity?: string
    app_build_path?: string
    bundle_id?: string
    allow_draft?: boolean
    authorize_device?: boolean
  }) =>
    request<any>('/api/execution/scripts/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  retryExecution: (runId: string, body: { statuses?: string[]; authorize_device?: boolean; allow_draft?: boolean } = {}) =>
    request<any>(`/api/execution/${encodeURIComponent(runId)}/retry`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  executionProgress: (runId: string) => request<any>(`/api/execution/${encodeURIComponent(runId)}/progress`),
  executionApps: () => request<{ total: number; items: any[] }>('/api/execution/apps'),
  uploadExecutionApp: async (file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return request<any>('/api/execution/apps/upload', { method: 'POST', body: fd })
  },
  executions: () => request<any[]>('/api/execution'),
  activeExecutions: (includeAllProjects = true) =>
    request<{ total_active: number; items: any[]; active_device_slots: any[] }>(
      `/api/execution/active?include_all_projects=${includeAllProjects ? 'true' : 'false'}`,
    ),
  execution: (runId: string) => request<any>(`/api/execution/${runId}`),
  cancelExecution: (runId: string) => request(`/api/execution/${runId}/cancel`, { method: 'POST' }),
  batchReportUrl: (batchId: string, kind: 'excel' | 'html' | 'pdf' | 'zip') =>
    withProject(`/api/execution/batch/${encodeURIComponent(batchId)}/report/${kind}`),
  batchSummary: (batchId: string) =>
    request<any>(`/api/execution/batch/${encodeURIComponent(batchId)}/summary`),
  executionSummary: (runId: string) =>
    request<any>(`/api/execution/${encodeURIComponent(runId)}/summary`),
  executionReportUrl: (
    runId: string,
    kind: 'excel' | 'html' | 'junit' | 'pdf' | 'zip' | 'professional-html' | 'professional-excel',
  ) => withProject(`/api/execution/${encodeURIComponent(runId)}/report/${kind}`),
  caseArtifacts: (runId: string, caseId: string) =>
    request<any>(`/api/execution/${runId}/cases/${encodeURIComponent(caseId)}/artifacts`),
  caseArtifactUrl: (runId: string, caseId: string, filename: string) =>
    withProject(`/api/execution/${runId}/cases/${encodeURIComponent(caseId)}/artifacts/${encodeURIComponent(filename)}`),
  apps: () => request<{ items: any[] }>('/api/apps'),
  healthDeps: () => request<any[]>('/api/health/dependencies'),

  figmaVersions: () => request<FigmaVersion[]>('/api/figma/versions'),
  createFigmaVersion: (body: {
    file_key: string
    version_id?: string | null
    source_hash?: string | null
    export_path?: string | null
    notes?: string | null
  }) =>
    request<FigmaVersion>('/api/figma/versions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  figmaConfig: () => request<FigmaConfig>('/api/figma/config'),
  updateFigmaConfig: (body: {
    figma_file_url?: string | null
    figma_file_key?: string | null
    figma_access_token?: string | null
    clear_token?: boolean
    clear_rate_limit?: boolean
  }) =>
    request<FigmaConfig>('/api/figma/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  figmaConnectionStatus: (ping = false) =>
    request<Record<string, unknown>>(
      `/api/figma/connection-status${ping ? '?ping=true' : ''}`,
    ),
  deviceConnectivity: (
    params: {
      platform?: string
      appium_url?: string
      app_package?: string
      force?: boolean
      signal?: AbortSignal
      timeoutMs?: number
    } = {},
  ) => {
    const q = new URLSearchParams()
    if (params.platform) q.set('platform', params.platform)
    if (params.appium_url) q.set('appium_url', params.appium_url)
    if (params.app_package) q.set('app_package', params.app_package)
    if (params.force) q.set('force', 'true')
    const qs = q.toString()
    const path = `/api/devices/connectivity${qs ? `?${qs}` : ''}`
    // Allow enough time for ADB + Appium health; map raw AbortError to a clear timeout message.
    // Always enforce timeout even when the caller passes an AbortSignal (compose signals).
    const timeoutMs = Math.max(5_000, Number(params.timeoutMs) || 25_000)
    const controller = new AbortController()
    const onExternalAbort = () => {
      const externalReason =
        params.signal && 'reason' in params.signal
          ? (params.signal as AbortSignal & { reason?: unknown }).reason
          : 'cancelled'
      try {
        controller.abort(externalReason ?? 'cancelled')
      } catch {
        controller.abort()
      }
    }
    if (params.signal) {
      if (params.signal.aborted) onExternalAbort()
      else params.signal.addEventListener('abort', onExternalAbort, { once: true })
    }
    const timer = window.setTimeout(() => {
      try {
        controller.abort(`timeout:${timeoutMs}`)
      } catch {
        controller.abort()
      }
    }, timeoutMs)
    return _executeFetch<Record<string, unknown>>(
      withProject(path),
      path,
      { signal: controller.signal },
      timeoutMs,
    )
      .catch((err) => {
        if (err instanceof ApiError && err.status === 408) {
          throw new ApiError(
            `Connectivity check timed out after ${Math.round(timeoutMs / 1000)}s. Check Appium on port 4723, run adb devices, then Retry Probe.`,
            408,
          )
        }
        throw err
      })
      .finally(() => {
        window.clearTimeout(timer)
        if (params.signal) params.signal.removeEventListener('abort', onExternalAbort)
      })
  },
  figmaFetchProgress: () => request<FigmaFetchProgress>('/api/figma/fetch/progress'),
  fetchFigma: (body: {
    file_url?: string | null
    file_key?: string | null
    persist_config?: boolean
    ingest_after_fetch?: boolean
    seed_nav_flows?: boolean
    force_live_fetch?: boolean
  } = {}) =>
    request<Record<string, unknown>>('/api/figma/fetch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  checkFigmaChanges: (body: { path?: string | null; compare_to?: string } = {}) =>
    request<Record<string, unknown>>('/api/figma/check-changes', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  ingestFigma: (
    body: { path?: string | null; seed_nav_flows?: boolean; allow_global_legacy?: boolean } = {},
  ) =>
    request<FigmaIngestResult>('/api/figma/ingest', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  runFigmaPipeline: (body: {
    path?: string | null
    include_generate_dry_run?: boolean
    resume_job_id?: string | null
    run_async?: boolean
  } = {}) =>
    request<PipelineJob>('/api/figma/pipeline/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  figmaPipelineJob: (jobId: string) => request<PipelineJob>(`/api/figma/pipeline/${jobId}`),
  figmaPipelineJobs: () => request<{ items: PipelineJob[] }>('/api/figma/pipeline/jobs'),
  screens: (params: { q?: string; figma_version_id?: number; limit?: number; offset?: number; removed?: boolean } = {}) => {
    const q = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== '') q.set(k, String(v))
    })
    const qs = q.toString()
    return request<{ total: number; items: ScreenRow[] }>(`/api/screens${qs ? `?${qs}` : ''}`)
  },
  screenElements: (screenId: number) => request<ScreenElement[]>(`/api/screens/${screenId}/elements`),
  screenPreview: (screenId: number) => request<ScreenPreview>(`/api/screens/${screenId}/preview`),
  navFlows: () => request<NavFlow[]>('/api/nav-flows'),
  navFlowGraph: () => request<NavFlowGraph>('/api/nav-flows/graph'),
  navFlow: (flowKey: string) => request<NavFlow>(`/api/nav-flows/${encodeURIComponent(flowKey)}`),
  createNavFlow: (body: {
    flow_key: string
    from_screen_id?: number | null
    to_screen_id?: number | null
    steps?: unknown
    case_ids?: string[]
  }) =>
    request<NavFlow>('/api/nav-flows', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  seedNavFlows: () => request<NavFlowSeedResult>('/api/nav-flows/seed', { method: 'POST' }),
  rebuildNavFlows: () => request<any>('/api/nav-flows/rebuild', { method: 'POST' }),
  navFlowPaths: () => request<{ project_id: number; path_count: number; paths: any[] }>('/api/nav-flows/paths'),
  clarifyNavFlow: (body: {
    flow_id: number
    to_screen_id: number
    from_screen_id?: number | null
    trigger_locator?: string | null
  }) =>
    request<NavFlow>('/api/nav-flows/clarify', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  navFlowDiagnostics: () => request<any>('/api/nav-flows/diagnostics'),
  approveNavFlows: (body: { flow_ids?: number[]; approve_all_resolved?: boolean }) =>
    request<any>('/api/nav-flows/approve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  importNavMapping: (body: { edges: any[]; source?: string }) =>
    request<any>('/api/nav-flows/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  dfdState: () => request<any>('/api/dfd'),
  dfdUpload: (
    file: File,
    documentName?: string,
    opts: { approve_as_source?: boolean; auto_run?: boolean; request_ai?: boolean } = {},
  ) => {
    const form = new FormData()
    form.append('file', file)
    if (documentName) form.append('document_name', documentName)
    form.append('approve_as_source', String(!!opts.approve_as_source))
    form.append('auto_run', String(opts.auto_run ?? true))
    form.append('request_ai', String(opts.request_ai ?? true))
    return request<any>('/api/dfd/upload', { method: 'POST', body: form })
  },
  dfdFetchProgress: () => request<FigmaFetchProgress>('/api/dfd/fetch-url/progress'),
  dfdFetchUrl: (body: {
    figma_url: string
    document_name?: string
    approve_as_source?: boolean
    auto_run?: boolean
    request_ai?: boolean
    background?: boolean
  }) =>
    request<any>('/api/dfd/fetch-url', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  dfdAutoResolve: (versionId: number, body: { approve?: boolean; request_ai?: boolean }) =>
    request<any>(`/api/dfd/versions/${versionId}/auto-resolve`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ background: true, ...body }),
    }),
  dfdPipelineJob: (jobId: string) => request<any>(`/api/dfd/pipeline/${jobId}`),
  dfdPipelineCancel: (jobId: string) => request<any>(`/api/dfd/pipeline/${jobId}/cancel`, { method: 'POST' }),
  dfdVersion: (id: number, filters: Record<string, string> = {}) => {
    const q = new URLSearchParams(Object.entries(filters).filter(([, v]) => v))
    const qs = q.toString()
    return request<any>(`/api/dfd/versions/${id}${qs ? `?${qs}` : ''}`)
  },
  dfdFileUrl: (id: number) => withProject(`/api/dfd/versions/${id}/file`),
  dfdExportUrl: (id: number, format: 'csv' | 'json') => withProject(`/api/dfd/versions/${id}/export?format=${format}`),
  dfdAction: (id: number, action: 'analyse' | 'extract' | 'compare' | 'accept-suggested') =>
    request<any>(`/api/dfd/versions/${id}/${action}`, { method: 'POST' }),
  dfdApprove: (id: number, acceptSuggested: boolean) =>
    request<any>(`/api/dfd/versions/${id}/approve`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ accept_suggested: acceptSuggested }),
    }),
  dfdConfirmMapping: (mappingId: number, body: { screen_id?: number | null; not_a_screen?: boolean }) =>
    request<any>(`/api/dfd/mappings/${mappingId}/confirm`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  dfdResolveQuestions: () => request<any>('/api/dfd/resolve-questions', { method: 'POST' }),
  dfdMetrics: () => request<any>('/api/dfd/metrics'),
  aiStatus: () => request<any>('/api/ai/status'),
  aiSuggestions: (status?: string) => request<any>(`/api/ai/suggestions${status ? `?status=${status}` : ''}`),
  aiGenerateSuggestions: (clarificationIds: number[]) =>
    request<any>('/api/ai/suggestions/generate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ clarification_ids: clarificationIds }),
    }),
  aiDecideSuggestion: (id: number, body: { action: 'accept' | 'edit' | 'reject'; answer?: string; screen_id?: number | null }) =>
    request<any>(`/api/ai/suggestions/${id}/decide`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  aiConfig: () => request<AiConfig>('/api/ai/config'),
  aiUpdateConfig: (body: Partial<Pick<AiConfig, 'ai_enabled' | 'cursor_model' | 'gemini_fallback_enabled' | 'modules'>>) =>
    request<AiConfig>('/api/ai/config', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  aiSaveKey: (provider: 'cursor' | 'gemini', apiKey: string) =>
    request<AiConfig>(`/api/ai/credentials/${provider}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ api_key: apiKey }),
    }),
  aiClearKey: (provider: 'cursor' | 'gemini') => request<AiConfig>(`/api/ai/credentials/${provider}`, { method: 'DELETE' }),
  aiTestConnection: (provider: 'cursor' | 'gemini') =>
    request<any>('/api/ai/test-connection', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider }),
    }),
  aiModels: () => request<{ source: string; models: AiModel[]; message?: string }>('/api/ai/models'),
  aiAvailability: (module: string) => request<AiAvailability>(`/api/ai/availability?module=${encodeURIComponent(module)}`),
  aiUsage: (scope: 'project' | 'all' = 'project') => request<any>(`/api/ai/usage?scope=${scope}`),
  aiRequests: (limit = 50) => request<{ items: AiRequestRow[] }>(`/api/ai/requests?limit=${limit}`),
  aiAnalyse: (body: Record<string, unknown> & { action: string }) =>
    request<AiActionResult>('/api/ai/analyse', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  aiCancelAnalyse: (clientToken: string) =>
    request<{ cancelled: boolean }>('/api/ai/analyse/cancel', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ client_token: clientToken }),
    }),
  aiModuleSuggestions: (module?: string, status?: string) => {
    const q = new URLSearchParams()
    if (module) q.set('module', module)
    if (status) q.set('status', status)
    const qs = q.toString()
    return request<{ total: number; items: AiModuleSuggestion[] }>(`/api/ai/module-suggestions${qs ? `?${qs}` : ''}`)
  },
  aiDecideModuleSuggestion: (id: number, body: { action: 'accept' | 'edit' | 'reject'; payload?: Record<string, unknown> }) =>
    request<{ suggestion: AiModuleSuggestion; affected_records: { type: string; case_id?: string; change: string }[] }>(
      `/api/ai/module-suggestions/${id}/decide`,
      { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) },
    ),
  aiStartJob: (task: 'qa_suggestions' | 'test_case_review', items?: number[]) =>
    request<AiJobRow>('/api/ai/jobs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ task, items }),
    }),
  aiJobs: () => request<{ items: AiJobRow[] }>('/api/ai/jobs'),
  aiCancelJob: (id: number) => request<AiJobRow>(`/api/ai/jobs/${id}/cancel`, { method: 'POST' }),
  aiResumeJob: (id: number) => request<AiJobRow>(`/api/ai/jobs/${id}/resume`, { method: 'POST' }),
  saveClarificationKnowledge: (id: number, body: { scope: 'project' | 'global'; kb_category?: string; title?: string }) =>
    request<any>(`/api/clarifications/${id}/save-knowledge`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  knowledgeCategories: () => request<any>('/api/knowledge/categories'),
  knowledgeRevalidationCheck: () => request<any>('/api/knowledge/revalidation/check', { method: 'POST' }),
  clarifications: (
    params: {
      status?: string
      category?: string
      priority?: string
      q?: string
      resolution_source?: string
      screen_id?: string
      module?: string
      blocked_category?: string
    } = {},
  ) => {
    const q = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => {
      if (v) q.set(k, v)
    })
    const qs = q.toString()
    return request<any>(`/api/clarifications${qs ? `?${qs}` : ''}`)
  },
  syncClarifications: () => request<any>('/api/clarifications/sync', { method: 'POST' }),
  autoResolveClarifications: (reevaluateDfd = false) =>
    request<any>('/api/clarifications/auto-resolve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reevaluate_dfd: reevaluateDfd }),
    }),
  reevaluateClarifications: () => request<any>('/api/clarifications/reevaluate', { method: 'POST' }),
  createClarification: (body: {
    question: string
    category?: string
    reason?: string
    module?: string
    screen_id?: number | null
    priority?: string
    assigned_to?: string
  }) =>
    request<any>('/api/clarifications', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  previewClarificationParse: (
    id: number,
    body: { answer: string; answer_meta?: Record<string, unknown> },
  ) =>
    request<any>(`/api/clarifications/${id}/preview-parse`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  answerClarification: (
    id: number,
    body: { answer: string; answer_meta?: Record<string, unknown>; approve?: boolean; actor?: string },
  ) =>
    request<any>(`/api/clarifications/${id}/answer`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  updateClarificationState: (
    id: number,
    body: { action: 'approve' | 'reopen' | 'assign' | 'dismiss'; assigned_to?: string; priority?: string },
  ) =>
    request<any>(`/api/clarifications/${id}/state`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  resolveSelectedClarifications: (ids: number[]) =>
    request<any>('/api/clarifications/resolve-selected', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ids }),
    }),
  regenerateClarificationImpacted: (id: number, platform = 'android') =>
    request<any>(`/api/clarifications/${id}/regenerate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ platform }),
    }),
  buildExecutionPlan: (body: {
    platform?: string
    case_ids?: string[]
    module?: string
    reset_strategy?: string
    preserve_state_authorized?: boolean
    persist?: boolean
  } = {}) =>
    request<any>('/api/execution/plan', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  executionPlans: () => request<{ total: number; items: any[] }>('/api/execution/plans'),
  prepareCleanState: (body: {
    platform?: string
    device_udid?: string
    app_package?: string
    bundle_id?: string
    reset_strategy?: string
    preserve_state_authorized?: boolean
    authorize_device?: boolean
  }) =>
    request<any>('/api/execution/clean-state', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  workflowJobs: () => request<{ project_id: number; total: number; items: any[] }>('/api/workflow/jobs'),
  workflowJob: (jobId: string) => request<any>(`/api/workflow/jobs/${encodeURIComponent(jobId)}`),
  startWorkflowJob: (body: {
    stages?: string[]
    job_type?: string
    idempotency_key?: string
    context?: Record<string, unknown>
  }) =>
    request<any>('/api/workflow/jobs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  resumeWorkflowJob: (jobId: string, context_updates: Record<string, unknown> = {}) =>
    request<any>(`/api/workflow/jobs/${encodeURIComponent(jobId)}/resume`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ context_updates }),
    }),
  approveWorkflowGate: (
    jobId: string,
    body: {
      approve_draft_cases?: boolean
      authorize_device?: boolean
      device_udid?: string
      app_build_path?: string
      resume?: boolean
    },
  ) =>
    request<any>(`/api/workflow/jobs/${encodeURIComponent(jobId)}/approve-gate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  cancelWorkflowJob: (jobId: string) =>
    request<any>(`/api/workflow/jobs/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' }),
  knowledge: (params: { q?: string; scope?: string; category?: string; limit?: number; offset?: number } = {}) => {
    const q = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== '') q.set(k, String(v))
    })
    const qs = q.toString()
    return request<{ project_id: number; total: number; items: KnowledgeRecord[] }>(
      `/api/knowledge${qs ? `?${qs}` : ''}`,
    )
  },
  referenceDocs: () => request<{ items: ReferenceDoc[]; total: number; max_upload_mb: number }>('/api/reference-docs'),
  referenceReport: () => request<ReferenceReport>('/api/reference-docs/report'),
  uploadReferenceDoc: async (file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return request<{ status: string; message: string; document: ReferenceDoc }>('/api/reference-docs/upload', {
      method: 'POST',
      body: fd,
    })
  },
  applyReferenceDocs: () =>
    request<{
      enriched: { updated_case_ids: string[]; requires_reapproval_case_ids: string[] }
      created: { inserted: number | null; inserted_case_ids: string[] | null }
      qa_clarifications: { created_ids: number[]; existing_ids: number[] }
    }>('/api/reference-docs/apply', { method: 'POST' }),
  referenceDocFileUrl: (id: number) => withProject(`/api/reference-docs/${id}/file`),
  createKnowledge: (body: {
    title: string
    body: string
    category?: string
    summary?: string
    approval_status?: string
  }) =>
    request<KnowledgeRecord>('/api/knowledge', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  patchKnowledge: (
    id: number,
    body: Partial<{
      title: string
      body: string
      category: string
      summary: string
      approval_status: string
    }>,
  ) =>
    request<KnowledgeRecord>(`/api/knowledge/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
}
