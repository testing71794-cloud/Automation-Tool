/** Per-project workflow context automatically shared across all portal stage pages. */
export type WorkflowStageContext = {
  screenIds: number[]
  caseIds: string[]
  scriptIds: number[]
  deviceUdid: string
  appBuildPath: string
  runId: string
  activeJobId: string
}

/** Explicit one-time handoff payload passed via router navigation state to /execution. */
export type ExecutionHandoffState = {
  projectId: number
  platform: 'android' | 'ios'
  scope: 'selected' | 'module' | 'all'
  source: 'test_cases' | 'scripts'
  caseIds: string[]
  scriptIds?: number[]
  module?: string
  summaryMessage?: string
  nonce: number
}

export function buildExecutionNavState(
  handoff: Omit<ExecutionHandoffState, 'nonce'>,
): { executionHandoff: ExecutionHandoffState } {
  return {
    executionHandoff: {
      ...handoff,
      nonce: Date.now(),
    },
  }
}

const EMPTY_CTX: WorkflowStageContext = {
  screenIds: [],
  caseIds: [],
  scriptIds: [],
  deviceUdid: '',
  appBuildPath: '',
  runId: '',
  activeJobId: '',
}

function keyFor(projectId: number | undefined): string {
  return projectId == null ? 'map-workflow-ctx' : `map-workflow-ctx:${projectId}`
}

export function loadWorkflowContext(projectId: number | undefined): WorkflowStageContext {
  try {
    const raw = localStorage.getItem(keyFor(projectId))
    if (!raw) return { ...EMPTY_CTX }
    const parsed = JSON.parse(raw)
    return {
      ...EMPTY_CTX,
      ...(typeof parsed === 'object' && parsed ? parsed : {}),
    }
  } catch {
    return { ...EMPTY_CTX }
  }
}

export function saveWorkflowContext(
  projectId: number | undefined,
  patch: Partial<WorkflowStageContext>,
): WorkflowStageContext {
  const current = loadWorkflowContext(projectId)
  const next: WorkflowStageContext = { ...current, ...patch }
  try {
    localStorage.setItem(keyFor(projectId), JSON.stringify(next))
    if (patch.caseIds) {
      const legacyKey = projectId == null ? 'map-selected-cases' : `map-selected-cases:${projectId}`
      localStorage.setItem(legacyKey, JSON.stringify(patch.caseIds))
    }
  } catch {
    /* ignore storage quota */
  }
  return next
}
