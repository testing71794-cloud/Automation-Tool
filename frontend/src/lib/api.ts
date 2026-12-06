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
      const parsed = JSON.parse(trimmed) as { detail?: string }
      if (typeof parsed.detail === 'string' && parsed.detail) return parsed.detail
    } catch {
      /* ignore */
    }
  }
  if (status === 401) return 'Authentication required'
  if (status === 403) return 'Insufficient permissions'
  return trimmed || `HTTP ${status}`
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(withProject(path), { credentials: 'include', ...init })
  if (res.status === 401 && !path.startsWith('/api/auth/login')) {
    unauthorizedHandler?.()
    throw new Error('Authentication required')
  }
  if (!res.ok) {
    const text = await res.text()
    throw new Error(apiErrorMessage(res.status, text))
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
  authUsers: () => request<UserSummary[]>('/api/auth/users'),
  workers: () => request<{ total: number; items: WorkerSummary[] }>('/api/workers'),
  projectMemberships: (projectId: number) =>
    request<ProjectMembership[]>(`/api/auth/projects/${projectId}/memberships`),
  addProjectMembership: (projectId: number, body: { user_email: string; role_slug: string }) =>
    request<ProjectMembership>(`/api/auth/projects/${projectId}/memberships`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  projects: () => request<Project[]>('/api/projects'),
  activeProject: () => request<Project>('/api/projects/active'),
  createProject: (body: { name: string; description?: string; app_package?: string; bundle_id?: string; activate?: boolean }) =>
    request<Project>('/api/projects', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  activateProject: (id: number) => request<Project>(`/api/projects/${id}/activate`, { method: 'POST' }),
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
    }>(`/api/locators?${q}`)
  },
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
  ingestFigma: (body: { path?: string | null; seed_nav_flows?: boolean } = {}) =>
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
