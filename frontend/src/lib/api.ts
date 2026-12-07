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
  priority?: string | null
  android_status: string
  ios_status: string
  has_script: boolean
  automation_readiness?: string | null
  approval_status?: string | null
  approved_by?: string | null
  approved_at?: string | null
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

export type TestCaseGenerateResult = {
  dry_run: boolean
  project_id: number
  existing_case_count: number
  candidates: TestCaseGenerateCandidate[]
  candidate_count: number
  inserted: number
  skipped_existing: number
  inserted_case_ids: string[]
  skipped_existing_title: number
  skipped_existing_screen: number
  skipped_decorative_only: number
  skipped_no_elements: number
  skipped_gaps_already_covered?: number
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

export type PlatformReadiness = {
  project_id: number
  project_name: string
  overall_status: string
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
  by_status: Record<string, number>
  verified: number
  discovered: number
  imported: number
  invalid: number
  screens_covered: number
  cache_screens: number
  suite_screens: number
  total_pages: number
  cases_with_locators: number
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
  fingerprint?: string | null
  created_at: string
  updated_at: string
  element_count?: number | null
  locator_count?: number | null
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
    return `Backend API is unreachable (HTTP ${status}). Verify the FastAPI server is running on http://127.0.0.1:8000 or restart via Start_Portal.bat.`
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

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(withProject(path), { credentials: 'include', ...init })
  } catch {
    throw new ApiError(
      'Cannot reach the portal backend API (network error). Verify http://127.0.0.1:8000 is running.',
      0,
    )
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
  deploymentGates: () => request<DeploymentGatesResponse>('/api/deployment/gates'),
  acceptanceChecklist: () => request<AcceptanceChecklist>('/api/acceptance/checklist'),
  testCases: (params: Record<string, string | number | boolean | undefined>) => {
    const q = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== '') q.set(k, String(v))
    })
    return request<{ project_id: number; project_name: string; total: number; items: TestCase[]; modules: string[] }>(
      `/api/test-cases?${q}`,
    )
  },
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
  approveTestCases: (body: { case_ids?: string[]; approve_all_drafts?: boolean; status?: string; admin_override_nav_path?: boolean }) =>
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
      items: any[]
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
  bulkVerifyLocators: (body: {
    locator_ids?: number[]
    platform?: string
    device_udid?: string
    app_package?: string
    dry_run?: boolean
    authorize_device?: boolean
  }) =>
    request<any>('/api/locators/verify-bulk', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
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
  scripts: (params: Record<string, string | undefined> = {}) => {
    const q = new URLSearchParams()
    Object.entries(params).forEach(([k, v]) => v && q.set(k, v))
    return request<any[]>(`/api/scripts?${q}`)
  },
  updateScript: (id: number, content: string) =>
    request(`/api/scripts/${id}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ content }) }),
  scriptValidation: (params: { platform?: string; ids?: number[] } = {}) => {
    const q = new URLSearchParams()
    if (params.platform) q.set('platform', params.platform)
    if (params.ids?.length) q.set('ids', params.ids.join(','))
    return request<any>(`/api/scripts/validation?${q}`)
  },
  importLocators: (items: any[]) =>
    request<{ inserted: number; skipped_existing: string[]; errors: string[] }>('/api/locators/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items }),
    }),
  coverageReport: () => request<any>('/api/reports/coverage'),
  locatorReport: () => request<any>('/api/reports/locators'),
  scriptReport: () => request<any>('/api/reports/scripts'),
  generationReport: () => request<any>('/api/reports/generation'),
  devices: (platform = 'android', appPackage?: string) =>
    request<any[]>(`/api/devices?platform=${platform}${appPackage ? `&app_package=${encodeURIComponent(appPackage)}` : ''}`),
  preflight: (body: any) =>
    request('/api/execution/preflight', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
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
  execution: (runId: string) => request<any>(`/api/execution/${runId}`),
  cancelExecution: (runId: string) => request(`/api/execution/${runId}/cancel`, { method: 'POST' }),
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
  deviceConnectivity: (params: { appium_url?: string; app_package?: string } = {}) => {
    const q = new URLSearchParams()
    if (params.appium_url) q.set('appium_url', params.appium_url)
    if (params.app_package) q.set('app_package', params.app_package)
    const qs = q.toString()
    return request<Record<string, unknown>>(`/api/devices/connectivity${qs ? `?${qs}` : ''}`)
  },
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
  screens: (params: { q?: string; figma_version_id?: number; limit?: number; offset?: number } = {}) => {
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
  dfdUpload: (file: File, documentName?: string) => {
    const form = new FormData()
    form.append('file', file)
    if (documentName) form.append('document_name', documentName)
    return request<any>('/api/dfd/upload', { method: 'POST', body: form })
  },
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
