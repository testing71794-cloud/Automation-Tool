import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ClearModuleDataButton } from '@/components/ClearModuleDataButton'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { DfdNavigationSection } from '@/components/DfdNavigationSection'
import { FigmaHierarchyTree } from '@/components/FigmaHierarchyTree'
import { ScreenRemovalDialog, type ScreenRemovalMode, useScreenRemovalAccess } from '@/components/ScreenRemovalDialog'
import {
  api,
  type FigmaConfig,
  type FigmaFetchProgress,
  type FigmaHierarchyResponse,
  type FigmaVersion,
  type NavFlow,
  type NavFlowGraph,
  type PipelineJob,
  type ScreenElement,
  type ScreenPreview,
  type ScreenRow,
  type TestCaseGenerateResult,
  withProject,
} from '@/lib/api'
import { useProject } from '@/lib/project'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { AlertBanner, KpiCard, LoadingSkeleton, PageHeader } from '@/components/ui/card'
import { cn } from '@/lib/utils'

function parseCaseIds(raw?: string | null): string[] {
  if (!raw) return []
  try {
    const parsed = JSON.parse(raw)
    if (Array.isArray(parsed)) return parsed.map(String).filter(Boolean)
  } catch {
    /* ignore */
  }
  return []
}

function formatWhen(value?: string | null) {
  if (!value) return '—'
  try {
    return new Date(value).toLocaleString()
  } catch {
    return value
  }
}

function errText(e: unknown) {
  return String((e as { message?: string })?.message || e)
}

function formatCountdown(secondsRemaining: number | null | undefined, expired?: boolean) {
  if (expired) return 'Expired — paste a new token and Save to renew'
  if (secondsRemaining == null) return null
  if (secondsRemaining <= 0) return 'Expired — paste a new token and Save to renew'
  const days = Math.floor(secondsRemaining / 86400)
  const hours = Math.floor((secondsRemaining % 86400) / 3600)
  const mins = Math.floor((secondsRemaining % 3600) / 60)
  if (days > 0) return `${days}d ${hours}h remaining`
  if (hours > 0) return `${hours}h ${mins}m remaining`
  return `${mins}m remaining`
}

const COVERAGE_DIMENSIONS = ['navigation', 'functional', 'ui', 'element', 'requirement'] as const
type CoverageDimension = (typeof COVERAGE_DIMENSIONS)[number]
const DIMENSION_LABEL: Record<CoverageDimension, string> = {
  navigation: 'Navigation',
  functional: 'Functional',
  ui: 'UI',
  element: 'Element',
  requirement: 'Requirement',
}

type ConvertJob = {
  status: 'running' | 'cancelled' | 'completed' | 'failed'
  screenIds: number[]
  doneIds: number[]
  inserted: number
  candidates: number
  insertedCaseIds: string[]
  log: { screen_id: number; inserted: number; candidates: number; message: string }[]
  error?: string
  startedAt: string
  finishedAt?: string
}

function screenModule(row: ScreenRow): string {
  const code = (row.screen_code || '').trim().toUpperCase()
  return code ? code.split('_', 1)[0] : '—'
}

function downloadJson(filename: string, data: unknown) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

export function FigmaFlowPage() {
  const { project } = useProject()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const dfdFocus = searchParams.get('section') === 'dfd'
  const [versions, setVersions] = useState<FigmaVersion[]>([])
  const [screens, setScreens] = useState<ScreenRow[]>([])
  const [screenTotal, setScreenTotal] = useState(0)
  const [removedScreens, setRemovedScreens] = useState<ScreenRow[]>([])
  const [removedTotal, setRemovedTotal] = useState(0)
  const [showRemoved, setShowRemoved] = useState(false)
  const [removal, setRemoval] = useState<{ mode: ScreenRemovalMode; ids: number[] } | null>(null)
  const { canRemove, canDelete } = useScreenRemovalAccess()
  const [flows, setFlows] = useState<NavFlow[]>([])
  const [flowGraph, setFlowGraph] = useState<NavFlowGraph | null>(null)
  const [navDiag, setNavDiag] = useState<any | null>(null)
  const [showNavImport, setShowNavImport] = useState(false)
  const [navImportText, setNavImportText] = useState('')
  const [flowGraphSearch, setFlowGraphSearch] = useState('')
  const [flowGraphZoom, setFlowGraphZoom] = useState(1)
  const [config, setConfig] = useState<FigmaConfig | null>(null)
  const [figmaConn, setFigmaConn] = useState<Record<string, unknown> | null>(null)
  const [figmaReadiness, setFigmaReadiness] = useState<Record<string, unknown> | null>(null)
  const [figmaHierarchy, setFigmaHierarchy] = useState<FigmaHierarchyResponse | null>(null)
  const [fetchProgress, setFetchProgress] = useState<FigmaFetchProgress | null>(null)
  const [parentNodeInput, setParentNodeInput] = useState('')
  const [figmaUrl, setFigmaUrl] = useState('')
  const [figmaToken, setFigmaToken] = useState('')
  const [connectionTest, setConnectionTest] = useState<Record<string, unknown> | null>(null)
  const [query, setQuery] = useState('')
  const [search, setSearch] = useState('')
  const [selectedScreen, setSelectedScreen] = useState<ScreenRow | null>(null)
  const [elements, setElements] = useState<ScreenElement[]>([])
  const [screenPreview, setScreenPreview] = useState<ScreenPreview | null>(null)
  const [elementsLoading, setElementsLoading] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [pipelineJob, setPipelineJob] = useState<PipelineJob | null>(null)
  const [preview, setPreview] = useState<Record<string, unknown> | null>(null)
  const [checkedScreenIds, setCheckedScreenIds] = useState<Set<number>>(() => new Set())
  const [convertPreview, setConvertPreview] = useState<TestCaseGenerateResult | null>(null)
  const [coverageFocus, setCoverageFocus] = useState<CoverageDimension | null>(null)
  const [coverageStateFilter, setCoverageStateFilter] = useState<'all' | 'covered' | 'unresolved'>('all')
  const [moduleFilter, setModuleFilter] = useState('')
  const [convertJob, setConvertJob] = useState<ConvertJob | null>(null)
  const cancelConvertRef = useRef(false)
  const [nowTick, setNowTick] = useState(() => Date.now())
  const pollRef = useRef<number | null>(null)
  const fetchPollRef = useRef<number | null>(null)

  const screenById = useMemo(() => {
    const map = new Map<number, ScreenRow>()
    for (const s of screens) map.set(s.id, s)
    return map
  }, [screens])

  const stopPoll = () => {
    if (pollRef.current != null) {
      window.clearInterval(pollRef.current)
      pollRef.current = null
    }
  }

  const stopFetchPoll = () => {
    if (fetchPollRef.current != null) {
      window.clearInterval(fetchPollRef.current)
      fetchPollRef.current = null
    }
  }

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [v, s, f, graph, cfg, connDry, diag, removedList, readyRep, hierData] = await Promise.all([
        api.figmaVersions(),
        api.screens({ q: search || undefined, limit: 500 }),
        api.navFlows(),
        api.navFlowGraph(),
        api.figmaConfig(),
        api.figmaConnectionStatus(false),
        api.navFlowDiagnostics().catch(() => null),
        api.screens({ q: search || undefined, limit: 100, removed: true }).catch(() => ({ total: 0, items: [] })),
        api.figmaReadiness(false).catch(() => null),
        api.figmaHierarchy().catch(() => null),
      ])
      setVersions(v)
      setScreens(s.items)
      setScreenTotal(s.total)
      setRemovedScreens(removedList.items)
      setRemovedTotal(removedList.total)
      setFlows(f)
      setFlowGraph(graph)
      setNavDiag(diag)
      setConfig(cfg)
      setFigmaConn(connDry)
      setFigmaReadiness(readyRep)
      setFigmaHierarchy(hierData)
      setFigmaUrl((prev) => prev || cfg.figma_file_url || cfg.figma_file_key || '')
      setSelectedScreen((prev) => {
        if (!prev) return null
        return s.items.find((row) => row.id === prev.id) ?? null
      })
    } catch (e: unknown) {
      setError(errText(e))
    } finally {
      setLoading(false)
    }
  }, [search])

  useEffect(() => {
    load()
  }, [load, project?.id])

  useEffect(() => {
    const t = window.setTimeout(() => setSearch(query.trim()), 250)
    return () => window.clearTimeout(t)
  }, [query])

  useEffect(
    () => () => {
      stopPoll()
      stopFetchPoll()
    },
    [],
  )

  // Tick every 60s so the 90-day reverse countdown stays fresh without refetching.
  useEffect(() => {
    const id = window.setInterval(() => setNowTick(Date.now()), 60_000)
    return () => window.clearInterval(id)
  }, [])

  const tokenCountdown = useMemo(() => {
    void nowTick
    if (!config?.token_expires_at) {
      return formatCountdown(config?.token_seconds_remaining, config?.token_expired)
    }
    const expiresMs = new Date(config.token_expires_at).getTime()
    if (Number.isNaN(expiresMs)) {
      return formatCountdown(config.token_seconds_remaining, config.token_expired)
    }
    const secs = Math.floor((expiresMs - Date.now()) / 1000)
    return formatCountdown(secs, secs <= 0)
  }, [config, nowTick])

  const openScreen = async (row: ScreenRow) => {
    setSelectedScreen(row)
    setElements([])
    setScreenPreview(null)
    setElementsLoading(true)
    try {
      const detail = await api.screenPreview(row.id)
      setScreenPreview(detail)
      setElements(detail.elements)
    } catch (e: unknown) {
      setError(errText(e))
    } finally {
      setElementsLoading(false)
    }
  }

  const elementText = (el: ScreenElement) =>
    (el.text || el.expected_copy || '').trim() || '—'

  const toggleElementExclusion = async (el: ScreenElement) => {
    const nextExcluded = !Boolean(el.excluded_from_ui)
    setBusy(`el-excl-${el.id}`)
    setError(null)
    try {
      const res = await api.setElementUiExclusion(el.id, {
        excluded_from_ui: nextExcluded,
        exclusion_reason: nextExcluded ? 'Excluded from UI verification (UI-LOC-001)' : null,
      })
      setElements((prev) =>
        prev.map((item) => (item.id === el.id ? { ...item, ...res.element } : item)),
      )
      setMessage(
        nextExcluded
          ? `Excluded '${el.name || el.element_key}' from UI verification.`
          : `Included '${el.name || el.element_key}' in UI verification.`,
      )
    } catch (e: unknown) {
      setError(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const saveConfig = async () => {
    setBusy('config')
    setMessage(null)
    setError(null)
    try {
      const cfg = await api.updateFigmaConfig({
        figma_file_url: figmaUrl.trim() || null,
        figma_file_key: null,
      })
      setConfig(cfg)
      setMessage(
        cfg.figma_file_key
          ? `Saved Figma config · file_key=${cfg.figma_file_key}`
          : 'Saved Figma URL (no file_key parsed — paste a full Figma file/design URL).',
      )
    } catch (e: unknown) {
      setError(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const saveToken = async () => {
    const value = figmaToken.trim()
    if (!value) {
      setMessage('Paste a Figma personal access token before saving.')
      return
    }
    setBusy('token')
    setMessage(null)
    setError(null)
    try {
      const cfg = await api.updateFigmaConfig({ figma_access_token: value })
      setConfig(cfg)
      setFigmaToken('')
      const acct = cfg.account?.email || cfg.account?.handle || null
      setMessage(
        [
          cfg.token_masked ? `Figma token saved (${cfg.token_masked})` : 'Figma token saved',
          '90-day validity started',
          'Provider rate limits remain applicable',
          acct ? `account ${acct}` : null,
        ]
          .filter(Boolean)
          .join(' · '),
      )
      const conn = await api.figmaConnectionStatus(false)
      setFigmaConn(conn)
    } catch (e: unknown) {
      setError(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const testFigmaConnection = async () => {
    setBusy('connection')
    setMessage(null)
    setError(null)
    setConnectionTest(null)
    try {
      const dry = await api.figmaConnectionStatus(false)
      setConnectionTest(dry)
      setFigmaConn(dry)
      const ok = Boolean(dry.ok)
      if (!ok) {
        setMessage(String(dry.message || 'Connection check failed'))
        return
      }
      if (config?.token_configured && !config?.token_expired) {
        const ping = await api.figmaConnectionStatus(true)
        setConnectionTest(ping)
        setFigmaConn(ping)
        const cfg = await api.figmaConfig()
        setConfig(cfg)
        setMessage(String(ping.message || (ping.ok ? 'Figma API reachable' : 'Connection check failed')))
      } else {
        setMessage(String(dry.message || 'Dry validation OK'))
      }
    } catch (e: unknown) {
      setError(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const clearToken = async () => {
    setBusy('token')
    setMessage(null)
    setError(null)
    setConnectionTest(null)
    try {
      const cfg = await api.updateFigmaConfig({ clear_token: true })
      setConfig(cfg)
      setFigmaToken('')
      setMessage('Universal Figma token removed.')
    } catch (e: unknown) {
      setError(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const onFetch = async () => {
    setBusy('fetch')
    setMessage(null)
    setError(null)
    stopFetchPoll()
    const fetchStartedAt = Date.now()
    setFetchProgress({
      project_id: project?.id ?? 0,
      status: 'running',
      stage: 'starting',
      label: 'Starting Figma fetch…',
      percent: 5,
      elapsed_ms: 0,
    })
    fetchPollRef.current = window.setInterval(async () => {
      try {
        const snap = await api.figmaFetchProgress()
        if (snap && snap.status !== 'idle') {
          setFetchProgress({
            ...snap,
            elapsed_ms: snap.elapsed_ms || Date.now() - fetchStartedAt,
          })
        } else {
          setFetchProgress((prev) =>
            prev ? { ...prev, elapsed_ms: Date.now() - fetchStartedAt } : prev,
          )
        }
      } catch {
        setFetchProgress((prev) =>
          prev ? { ...prev, elapsed_ms: Date.now() - fetchStartedAt } : prev,
        )
      }
    }, 600)
    try {
      // Explicit Fetch honors the provider cooldown and reuses a matching snapshot.
      const result = await api.fetchFigma({
        file_url: figmaUrl.trim() || undefined,
        persist_config: true,
        ingest_after_fetch: true,
        seed_nav_flows: true,
        force_live_fetch: false,
      })
      const ds = result.data_source ? ` · source=${String(result.data_source)}` : ''
      const rl = result.rate_limit as Record<string, unknown> | undefined
      const rlHint =
        rl?.limited && rl.limited_until
          ? ` · Figma retry after ${new Date(String(rl.limited_until)).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata' })} IST`
          : ''
      const ok = Boolean(result.ok)
      const scopeHint = result.scope_node_id ? ` · selected node ${String(result.scope_node_id)}` : ''
      const msg = String(result.message || JSON.stringify(result)) + ds + scopeHint + rlHint
      if (ok) {
        setMessage(msg)
      } else {
        setError(msg)
      }
      const finalProgress = await api.figmaFetchProgress().catch(() => null)
      if (finalProgress && finalProgress.status !== 'idle') {
        setFetchProgress(finalProgress)
      } else {
        setFetchProgress((prev) => ({
          project_id: project?.id ?? 0,
          status: ok ? 'completed' : 'failed',
          stage: ok ? 'completed' : 'failed',
          label: ok ? 'Figma fetch complete' : 'Figma fetch did not complete',
          detail: msg,
          percent: ok ? 100 : (prev?.percent && prev.percent < 100 ? prev.percent : 0),
          elapsed_ms: Date.now() - fetchStartedAt,
        }))
      }
      const cfg = await api.figmaConfig()
      setConfig(cfg)
      const conn = await api.figmaConnectionStatus(false)
      setFigmaConn(conn)
      await load()
    } catch (e: unknown) {
      const errMsg = errText(e)
      setError(errMsg)
      setFetchProgress({
        project_id: project?.id ?? 0,
        status: 'failed',
        stage: 'failed',
        label: 'Figma fetch failed',
        detail: errMsg,
        percent: 100,
        elapsed_ms: Date.now() - fetchStartedAt,
      })
    } finally {
      stopFetchPoll()
      setBusy(null)
    }
  }

  const onCheckChanges = async () => {
    setBusy('check')
    setMessage(null)
    setError(null)
    try {
      const result = await api.checkFigmaChanges({ compare_to: 'last_export' })
      const diff = (result.diff || {}) as Record<string, number>
      setMessage(
        `${result.message || 'Check complete'}` +
          (diff.changed_screen_count != null
            ? ` · screens +${diff.screens_added ?? 0}/-${diff.screens_removed ?? 0}/~${diff.screens_changed ?? 0}`
            : ''),
      )
    } catch (e: unknown) {
      setError(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const onIngest = async () => {
    setBusy('ingest')
    setMessage(null)
    setError(null)
    try {
      let result
      try {
        result = await api.ingestFigma({ seed_nav_flows: true })
      } catch (e: unknown) {
        const status = (e as { status?: number })?.status
        if (
          status !== 409 ||
          !window.confirm(
            `${errText(e)}\n\nLoad the shared legacy Figma source into this project anyway?`,
          )
        )
          throw e
        result = await api.ingestFigma({ seed_nav_flows: true, allow_global_legacy: true })
      }
      setMessage(result.message)
      await load()
    } catch (e: unknown) {
      setError(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const onSeed = async () => {
    setBusy('seed')
    setMessage(null)
    setError(null)
    try {
      const result = await api.seedNavFlows()
      setMessage(result.message)
      await load()
    } catch (e: unknown) {
      setError(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const onRebuildNav = async () => {
    setBusy('rebuild-nav')
    setMessage(null)
    setError(null)
    try {
      const result = await api.rebuildNavFlows()
      setMessage(result.message || `Rebuilt navigation: ${result.resolved_edges ?? 0} resolved`)
      await load()
    } catch (e: unknown) {
      setError(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const onClarifyNav = async (flowId: number, fromScreenId: number | null | undefined, toScreenId: number, locatorId?: string | null) => {
    if (!toScreenId) return
    const fallbackFrom = fromScreenId || screens.find((s) => s.id !== toScreenId)?.id
    if (!fallbackFrom) return
    setBusy('clarify-nav')
    setMessage(null)
    setError(null)
    try {
      await api.clarifyNavFlow({
        flow_id: flowId,
        from_screen_id: fallbackFrom,
        to_screen_id: toScreenId,
        trigger_locator: locatorId || undefined,
      })
      setMessage(`Clarified navigation connection #${flowId}`)
      await load()
    } catch (e: unknown) {
      setError(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const onDiscover = async () => {
    setBusy('discover')
    setMessage(null)
    setError(null)
    try {
      const result = await api.discoverLocators({})
      const before = (result.before || {}) as Record<string, number>
      const after = (result.after || {}) as Record<string, number>
      setMessage(
        `Discover done · cases ${before.cases ?? '?'}→${after.cases ?? '?'} (unchanged expected) · ` +
          `locators ${before.locators ?? '?'}→${after.locators ?? '?'}`,
      )
      await load()
    } catch (e: unknown) {
      setError(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const onGeneratePreview = async () => {
    setBusy('generate')
    setMessage(null)
    setError(null)
    setPreview(null)
    try {
      const result = await api.generateTestCases({ dry_run: true, limit: 50 })
      setPreview(result)
      setMessage(String(result.message || `Dry-run preview: ${result.candidate_count ?? 0} candidates`))
    } catch (e: unknown) {
      setError(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const toggleScreenChecked = (id: number) => {
    setCheckedScreenIds((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const onConvertPreview = async () => {
    const ids = [...checkedScreenIds]
    if (!ids.length) {
      setMessage('Select one or more screens to convert.')
      return
    }
    setBusy('convert-preview')
    setMessage(null)
    setError(null)
    setConvertPreview(null)
    setCoverageFocus(null)
    try {
      const result = await api.generateTestCases({
        dry_run: true,
        screen_ids: ids,
        categories: ['navigation', 'functional', 'ui', 'additional'],
      })
      setConvertPreview(result)
      setMessage(String(result.message || `Convert preview: ${result.candidate_count ?? 0} candidates`))
    } catch (e: unknown) {
      setError(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const refreshCoverage = async (ids: number[]) => {
    const result = await api.generateTestCases({
      dry_run: true,
      screen_ids: ids,
      categories: ['navigation', 'functional', 'ui', 'additional'],
    })
    setConvertPreview(result)
  }

  const runConvertJob = async (job: ConvertJob, fixGapsOnly: boolean) => {
    cancelConvertRef.current = false
    setBusy(fixGapsOnly ? 'fix-gaps' : 'convert-insert')
    let current: ConvertJob = { ...job, status: 'running', error: undefined }
    setConvertJob(current)
    try {
      for (const sid of current.screenIds) {
        if (current.doneIds.includes(sid)) continue
        if (cancelConvertRef.current) {
          current = { ...current, status: 'cancelled', finishedAt: new Date().toISOString() }
          setConvertJob(current)
          setMessage(`Conversion cancelled after ${current.doneIds.length}/${current.screenIds.length} screen(s). Resume continues remaining.`)
          return
        }
        const result = await api.generateTestCases({
          dry_run: false,
          screen_ids: [sid],
          fix_gaps_only: fixGapsOnly,
          categories: ['navigation', 'functional', 'ui', 'additional'],
        })
        current = {
          ...current,
          doneIds: [...current.doneIds, sid],
          inserted: current.inserted + (result.inserted ?? 0),
          candidates: current.candidates + (result.candidate_count ?? 0),
          insertedCaseIds: [...current.insertedCaseIds, ...(result.inserted_case_ids ?? [])],
          log: [
            ...current.log,
            { screen_id: sid, inserted: result.inserted ?? 0, candidates: result.candidate_count ?? 0, message: result.message },
          ],
        }
        setConvertJob(current)
      }
      current = { ...current, status: 'completed', finishedAt: new Date().toISOString() }
      setConvertJob(current)
      const skipHint =
        current.inserted === 0 && current.candidates === 0
          ? ' · no new drafts (categories already covered, screens lack elements, or navigation still needs QA path)'
          : ''
      setMessage(
        `${fixGapsOnly ? 'Fix coverage gaps' : 'Convert'} complete · inserted ${current.inserted} case(s) · ${current.candidates} candidate(s) across ${current.screenIds.length} screen(s)${skipHint}`,
      )
      await refreshCoverage(current.screenIds)
    } catch (e: unknown) {
      current = { ...current, status: 'failed', error: errText(e), finishedAt: new Date().toISOString() }
      setConvertJob(current)
      setError(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const fixGapsJobRef = useRef(false)

  const startConvert = (fixGapsOnly: boolean) => {
    const ids = [...checkedScreenIds]
    if (!ids.length) {
      setMessage(fixGapsOnly ? 'Select screens before fixing coverage gaps.' : 'Select one or more screens to convert.')
      return
    }
    const verb = fixGapsOnly ? 'Generate only missing cases' : 'Insert generated cases'
    if (!window.confirm(`${verb} for ${ids.length} screen(s)? (additive only)`)) return
    fixGapsJobRef.current = fixGapsOnly
    void runConvertJob(
      { status: 'running', screenIds: ids, doneIds: [], inserted: 0, candidates: 0, insertedCaseIds: [], log: [], startedAt: new Date().toISOString() },
      fixGapsOnly,
    )
  }

  const onConvertInsert = () => startConvert(false)
  const onFixGaps = () => startConvert(true)
  const onCancelConvert = () => {
    cancelConvertRef.current = true
  }
  const onResumeConvert = () => {
    if (convertJob) void runConvertJob(convertJob, fixGapsJobRef.current)
  }
  const onDownloadConvertReport = () => {
    if (!convertJob) return
    downloadJson(`generation-report-${convertJob.startedAt.replace(/[:.]/g, '-')}.json`, {
      project_id: project?.id,
      project_name: project?.name,
      mode: fixGapsJobRef.current ? 'fix_gaps_only' : 'convert',
      ...convertJob,
      coverage_report: convertPreview?.coverage_report ?? null,
    })
  }

  const dimensionMetrics = convertPreview?.coverage_report?.dimension_metrics
  const dimensionItems = coverageFocus ? convertPreview?.coverage_report?.dimension_items?.[coverageFocus] ?? [] : []
  const focusedItems = dimensionItems.filter((it) =>
    coverageStateFilter === 'all'
      ? true
      : coverageStateFilter === 'covered'
        ? it.state === 'covered'
        : it.state !== 'covered',
  )

  const listedScreens = showRemoved ? removedScreens : screens
  const modules = useMemo(() => [...new Set(listedScreens.map(screenModule))].sort(), [listedScreens])
  const visibleScreens = useMemo(
    () => (moduleFilter ? listedScreens.filter((s) => screenModule(s) === moduleFilter) : listedScreens),
    [listedScreens, moduleFilter],
  )
  const checkedListedIds = listedScreens.filter((s) => checkedScreenIds.has(s.id)).map((s) => s.id)
  const toggleRemovedView = (next: boolean) => {
    setShowRemoved(next)
    setModuleFilter('')
    clearSelection()
  }
  const closeRemoval = async (changed: boolean) => {
    setRemoval(null)
    if (changed) {
      clearSelection()
      setSelectedScreen(null)
      await load()
    }
  }
  const selectedRows = useMemo(() => screens.filter((s) => checkedScreenIds.has(s.id)), [screens, checkedScreenIds])
  const selectedElementCount = selectedRows.reduce((n, s) => n + (s.element_count ?? 0), 0)
  const selectedLocatorCount = selectedRows.reduce((n, s) => n + (s.locator_count ?? 0), 0)
  const selectAllVisible = () =>
    setCheckedScreenIds((prev) => {
      const next = new Set(prev)
      for (const s of visibleScreens) next.add(s.id)
      return next
    })
  const clearSelection = () => setCheckedScreenIds(new Set())

  const pollJob = (jobId: string) => {
    stopPoll()
    pollRef.current = window.setInterval(async () => {
      try {
        const job = await api.figmaPipelineJob(jobId)
        setPipelineJob(job)
        if (job.status === 'completed' || job.status === 'failed' || job.status === 'paused') {
          stopPoll()
          setBusy(null)
          setMessage(job.blocker?.message || job.message || `Pipeline ${job.status}`)
          if (job.status === 'completed') await load()
        }
      } catch (e: unknown) {
        stopPoll()
        setBusy(null)
        setError(errText(e))
      }
    }, 1200)
  }

  const onPipeline = async (resume = false) => {
    setBusy('pipeline')
    setMessage(null)
    setError(null)
    try {
      const job = await api.runFigmaPipeline({
        include_generate_dry_run: true,
        resume_job_id: resume && pipelineJob?.job_id ? pipelineJob.job_id : undefined,
        run_async: true,
      })
      setPipelineJob(job)
      setMessage(job.message || `Pipeline ${job.status}`)
      if (job.status === 'running') pollJob(job.job_id)
      else setBusy(null)
    } catch (e: unknown) {
      setBusy(null)
      setError(errText(e))
    }
  }

  const screenLabel = (id?: number | null) => {
    if (id == null) return '—'
    const row = screenById.get(id)
    if (!row) return `#${id}`
    return row.name || row.screen_code || `#${id}`
  }

  const graphNodeById = useMemo(() => {
    const map = new Map<number, { label: string; code: string }>()
    for (const n of flowGraph?.nodes ?? []) {
      map.set(n.id, {
        label: n.name || n.screen_code,
        code: n.screen_code,
      })
    }
    return map
  }, [flowGraph])

  const graphLabel = (id: number) => {
    const g = graphNodeById.get(id)
    if (g) return g.label
    return screenLabel(id)
  }

  const filteredGraphEdges = useMemo(() => {
    const edges = flowGraph?.edges ?? []
    const q = flowGraphSearch.trim().toLowerCase()
    if (!q) return edges
    return edges.filter((e) => {
      const parts = [
        e.flow_key,
        e.action ?? '',
        graphLabel(e.from_screen_id),
        graphLabel(e.to_screen_id),
        graphNodeById.get(e.from_screen_id)?.code ?? '',
        graphNodeById.get(e.to_screen_id)?.code ?? '',
      ]
      return parts.some((p) => p.toLowerCase().includes(q))
    })
  }, [flowGraph, flowGraphSearch, graphNodeById, screenById])

  if (loading && !versions.length && !screens.length && !flows.length) {
    return (
      <div className="space-y-6">
        <PageHeader title="Figma & Flow" subtitle="Loading Figma screens, elements, and navigation graph…" />
        <LoadingSkeleton rows={6} />
      </div>
    )
  }

  if (error && !versions.length && !screens.length && !flows.length) {
    return (
      <div className="space-y-4">
        <PageHeader title="Figma & Flow" subtitle="Figma design inventory and prototype navigation graph." />
        <AlertBanner
          tone="error"
          title="Unable to load Figma data"
          message={error}
          action={
            <Button size="sm" variant="secondary" onClick={() => load()}>
              Retry
            </Button>
          }
        />
      </div>
    )
  }

  // KPI must count Figma prototype / clarified navigation edges only — not DFD seed stubs
  // (dfd1.*, dfd2.*, meta.*, runtime.*) that lack endpoints and inflate "Unresolved Flows".
  const prototypeFlows = flows.filter((f) => {
    const key = (f.flow_key || '').toLowerCase()
    if (key.startsWith('figma.nav.') || key.startsWith('figma.nav')) return true
    let kind = ''
    try {
      const body = f.steps_json ? (JSON.parse(f.steps_json) as { kind?: string; evidence?: string }) : null
      kind = String(body?.kind || body?.evidence || '')
    } catch {
      kind = ''
    }
    if (['resolved_edge', 'unresolved', 'interaction', 'reaction'].includes(kind)) return true
    if (['figma_reaction', 'rest_interactions', 'plugin_reactions', 'qa_clarification', 'human_clarification'].includes(kind))
      return true
    return false
  })
  const resolvedFlowCount = prototypeFlows.filter((f) => f.from_screen_id != null && f.to_screen_id != null).length
  const unresolvedFlowCount = Math.max(0, prototypeFlows.length - resolvedFlowCount)
  const stubFlowCount = Math.max(0, flows.length - prototypeFlows.length)

  return (
    <div className="space-y-6">
      <PageHeader
        title="Figma & Flow"
        subtitle={
          <>
            Deterministic Figma inventory, screen previews, and prototype navigation graph for{' '}
            <span className="font-semibold text-navy-950 dark:text-white">{project?.name}</span> · connections are
            extracted strictly from Figma data and explicit QA clarifications.
          </>
        }
        badge={
          config?.token_configured ? (
            <Badge className="bg-emerald-50 text-emerald-700 border border-emerald-200 dark:bg-emerald-950/50 dark:text-emerald-200 dark:border-emerald-900">
              {config.account?.email || config.account?.handle
                ? `Token · ${config.account.email || config.account.handle}`
                : 'Token Configured'}
            </Badge>
          ) : (
            <Badge className="bg-amber-50 text-amber-800 border border-amber-200 dark:bg-amber-950/50 dark:text-amber-200">
              Token Not Set
            </Badge>
          )
        }
        actions={
          <>
            <Button size="sm" variant="secondary" onClick={() => load()} disabled={!!busy || loading}>
              Refresh
            </Button>
            <Button size="sm" variant="accent" onClick={() => onPipeline(false)} disabled={!!busy}>
              {busy === 'pipeline' ? 'Running Pipeline…' : 'Run End-to-End Pipeline'}
            </Button>
            <ClearModuleDataButton module="figma_inventory" alternatives={['figma_flow']} />
          </>
        }
      />

      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3">
        <KpiCard label="Extracted Screens" value={screenTotal} hint={`${screens.length} loaded in workspace`} />
        <KpiCard
          label="Resolved Nav Flows"
          value={resolvedFlowCount}
          hint={
            prototypeFlows.length > 0
              ? `of ${prototypeFlows.length} Figma prototype flows${stubFlowCount ? ` · ${stubFlowCount} DFD/meta stubs excluded` : ''}`
              : stubFlowCount > 0
                ? `No Figma prototype edges yet · ${stubFlowCount} DFD/meta stubs not counted`
                : 'No navigation flows yet — Fetch/Ingest full Figma file'
          }
          tone={resolvedFlowCount > 0 ? 'pass' : 'default'}
        />
        <KpiCard
          label="Unresolved Flows"
          value={unresolvedFlowCount}
          hint={
            unresolvedFlowCount > 0
              ? 'Needs destination clarification'
              : prototypeFlows.length === 0
                ? 'Ingest full Figma (not screens-summary) to extract prototype nav'
                : 'All Figma prototype flows resolved'
          }
          tone={unresolvedFlowCount > 0 ? 'blocked' : 'pass'}
        />
        <KpiCard label="Figma Snapshots" value={versions.length} hint="Tracked version history" />
        <KpiCard
          label="Graph Edges"
          value={flowGraph?.edges?.length ?? 0}
          hint={`${flowGraph?.nodes?.length ?? 0} graph nodes`}
          tone="accent"
        />
      </div>

      {message && (
        <AlertBanner
          tone={/not found|error|failed|blocked|pause/i.test(message) ? 'warning' : 'info'}
          message={message}
        />
      )}
      {error && <AlertBanner tone="error" message={error} />}

      <DfdNavigationSection key={project?.id ?? 0} highlight={dfdFocus} />

      {/* Navigation Diagnostics Panel (§2.4) */}
      {navDiag?.counts && (
        <section className="rounded-xl border border-border bg-surface overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-3 bg-slate-50/50 dark:bg-slate-900/30">
            <div>
              <h2 className="font-display text-sm font-semibold">Navigation Diagnostics</h2>
              <p className="text-xs text-muted">{navDiag.source_note}</p>
            </div>
            <div className="flex flex-wrap gap-1.5">
              <Button
                size="sm"
                variant="secondary"
                disabled={!!busy}
                onClick={async () => {
                  setBusy('nav-rebuild')
                  try {
                    const res = await api.rebuildNavFlows()
                    setMessage(
                      `Navigation refreshed: ${res.resolved_edges ?? 0} resolved edge(s), ${res.unresolved ?? 0} unresolved.`,
                    )
                    await load()
                  } catch (e: unknown) {
                    setError(errText(e))
                  } finally {
                    setBusy(null)
                  }
                }}
              >
                {busy === 'nav-rebuild' ? 'Resolving…' : 'Resolve / Refresh Navigation'}
              </Button>
              <Button
                size="sm"
                variant="secondary"
                disabled={!!busy}
                onClick={async () => {
                  setBusy('nav-approve')
                  try {
                    const res = await api.approveNavFlows({ approve_all_resolved: true })
                    setMessage(res.message)
                    await load()
                  } catch (e: unknown) {
                    setError(errText(e))
                  } finally {
                    setBusy(null)
                  }
                }}
              >
                Approve Navigation
              </Button>
              <Button size="sm" variant="secondary" onClick={() => setShowNavImport((v) => !v)}>
                Import Navigation Mapping
              </Button>
              <Button
                size="sm"
                variant="accent"
                disabled={!!busy}
                onClick={async () => {
                  setBusy('ask-qa')
                  try {
                    await api.syncClarifications()
                    navigate('/clarifications')
                  } catch (e: unknown) {
                    setError(errText(e))
                  } finally {
                    setBusy(null)
                  }
                }}
              >
                Ask QA ({navDiag.counts.pending_qa_clarifications ?? 0} open)
              </Button>
              <a
                href={withProject('/api/nav-flows/report/download')}
                className="inline-flex h-8 items-center rounded-lg border border-border bg-surface px-3 text-xs font-medium text-accent hover:border-accent/60"
              >
                Download Navigation Report
              </a>
            </div>
          </div>
          <div className="p-4 space-y-3">
            <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-2 text-xs">
              {[
                { k: 'Raw Interactions', v: navDiag.counts.total_raw_interactions },
                { k: 'Valid Edges', v: navDiag.counts.valid_navigation_edges },
                { k: 'Prototype Edges', v: navDiag.counts.prototype_edges },
                { k: 'Doc-Only', v: navDiag.counts.documentation_only_connections },
                { k: 'Missing Dests', v: navDiag.counts.missing_destination_nodes },
                { k: 'Unsupported', v: navDiag.counts.unsupported_interactions },
                { k: 'Duplicates', v: navDiag.counts.duplicate_connections },
                { k: 'Unresolved', v: navDiag.counts.unresolved_transitions },
              ].map((stat) => (
                <div key={stat.k} className="rounded-lg border border-border bg-slate-50/70 dark:bg-slate-900/40 px-2.5 py-2">
                  <div className="text-[10px] uppercase text-muted truncate">{stat.k}</div>
                  <div className="font-display text-base font-bold tabular-nums mt-0.5">{stat.v ?? 0}</div>
                </div>
              ))}
            </div>
            {showNavImport && (
              <div className="rounded-lg border border-border bg-slate-50/70 dark:bg-slate-900/40 p-3 space-y-2 text-xs">
                <div className="font-semibold">Optional Figma Plugin / JSON Navigation Mapping Import</div>
                <textarea
                  className="w-full h-24 rounded border border-border bg-surface p-2 font-mono text-xs"
                  placeholder='[{"from_screen":"Screen/Onboarding","to_screen":"Screen/Login","trigger_locator":"tid:onboarding_skip_btn","action":"tap"}]'
                  value={navImportText}
                  onChange={(e) => setNavImportText(e.target.value)}
                />
                <div className="flex justify-end gap-2">
                  <Button size="sm" variant="ghost" onClick={() => setShowNavImport(false)}>
                    Cancel
                  </Button>
                  <Button
                    size="sm"
                    disabled={!navImportText.trim() || !!busy}
                    onClick={async () => {
                      setBusy('nav-import')
                      try {
                        const parsed = JSON.parse(navImportText)
                        const edges = Array.isArray(parsed) ? parsed : parsed.edges || []
                        const res = await api.importNavMapping({ edges })
                        setMessage(res.message)
                        setNavImportText('')
                        setShowNavImport(false)
                        await load()
                      } catch (e: unknown) {
                        setError(`Import failed: ${errText(e)}`)
                      } finally {
                        setBusy(null)
                      }
                    }}
                  >
                    Import Edges
                  </Button>
                </div>
              </div>
            )}
          </div>
        </section>
      )}

      <section className="rounded-xl border border-border bg-surface">
        <div className="border-b border-border px-4 py-3">
          <h2 className="font-display font-semibold">Figma Design URL — Main Flows (Dev)</h2>
          <p className="text-xs text-muted">
            Main Flows design screens, elements, TestIDs &amp; locators (independent from the Flow Diagrams DFD URL below).
            {config?.figma_file_key ? ` · file ${config.figma_file_key}` : ''}
            {versions[0]?.version_id ? ` · active v${versions[0].version_id}` : ''}
            {' · '}Universal token{' '}
            {config
              ? config.token_configured
                ? `yes (${config.token_source})`
                : 'not set'
              : ''}
            {config?.account?.email || config?.account?.handle
              ? ` · Figma account ${config.account.email || config.account.handle}${
                  config.account.handle && config.account.email ? ` (@${config.account.handle})` : ''
                }`
              : config?.token_configured
                ? ' · Figma account unknown — click Test connection'
                : ''}
          </p>
          <p className="text-xs text-muted mt-1">
            Fetch follows{' '}
            <a
              className="underline"
              href="https://developers.figma.com/docs/rest-api/rate-limits/"
              target="_blank"
              rel="noreferrer"
            >
              Figma official rate limits
            </a>
            : Starter file reads are Tier-1 <span className="font-semibold">monthly</span> quotas. This portal
            uses <span className="font-semibold">one full-file GET + disk cache</span> (never dozens of{' '}
            <span className="font-mono">/nodes</span> calls). No sticky portal lock. If Figma still returns
            429, use <span className="font-semibold">Ingest</span> with a JSON export or upgrade the Figma
            seat (Dev/Full on Pro+).
          </p>
        </div>
        <div className="flex flex-wrap items-end gap-3 px-4 py-3">
          <div className="min-w-[280px] flex-1">
            <label className="mb-1 block text-xs text-muted" htmlFor="figma-url">
              Figma Design URL — Main Flows (Dev) or file key
            </label>
            <Input
              id="figma-url"
              value={figmaUrl}
              onChange={(e) => setFigmaUrl(e.target.value)}
              placeholder="https://www.figma.com/design/XXXX/…"
              className="h-9"
            />
          </div>
          <Button variant="secondary" onClick={saveConfig} disabled={!!busy}>
            {busy === 'config' ? 'Saving…' : 'Save URL'}
          </Button>
          <Button variant="secondary" onClick={onFetch} disabled={!!busy}>
            {busy === 'fetch' ? 'Fetching…' : 'Fetch'}
          </Button>
          <Button variant="secondary" onClick={onCheckChanges} disabled={!!busy}>
            {busy === 'check' ? 'Checking…' : 'Check Changes'}
          </Button>
          <Button onClick={onIngest} disabled={!!busy}>
            {busy === 'ingest' ? 'Ingesting…' : 'Ingest'}
          </Button>
        </div>
        {fetchProgress && fetchProgress.status !== 'idle' && (
          <div
            className="mx-4 mb-3 rounded-lg border border-border bg-slate-50 px-4 py-3 text-xs space-y-2"
            data-testid="figma-fetch-progress"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={fetchProgress.percent}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 font-medium text-navy-900">
                <span
                  className={cn(
                    'inline-block h-2 w-2 rounded-full',
                    fetchProgress.status === 'running'
                      ? 'animate-pulse bg-navy-700'
                      : fetchProgress.status === 'completed'
                        ? 'bg-pass'
                        : fetchProgress.status === 'warning' || fetchProgress.status === 'rate_limited'
                          ? 'bg-amber-500'
                          : 'bg-fail',
                  )}
                />
                <span>{fetchProgress.label}</span>
                {fetchProgress.scope_node_id ? (
                  <span className="rounded bg-white px-1.5 py-0.5 font-mono text-[11px] text-muted border border-border">
                    node {fetchProgress.scope_node_id}
                  </span>
                ) : null}
              </div>
              <div className="flex items-center gap-3 font-mono text-[11px] text-muted">
                {typeof fetchProgress.bytes_received === 'number' && fetchProgress.bytes_received > 0 ? (
                  <span>
                    {fetchProgress.bytes_received >= 1024 * 1024
                      ? `${(fetchProgress.bytes_received / (1024 * 1024)).toFixed(1)} MB`
                      : `${Math.max(1, Math.round(fetchProgress.bytes_received / 1024))} KB`}
                  </span>
                ) : null}
                <span>{(fetchProgress.elapsed_ms / 1000).toFixed(1)}s</span>
                <span className="font-semibold text-navy-900">{fetchProgress.percent}%</span>
                {fetchProgress.status !== 'running' ? (
                  <button
                    type="button"
                    className="text-muted hover:text-navy-900 underline"
                    onClick={() => setFetchProgress(null)}
                  >
                    Dismiss
                  </button>
                ) : null}
              </div>
            </div>
            <div className="h-2 w-full overflow-hidden rounded-full bg-slate-200">
              <div
                className={cn(
                  'h-full rounded-full transition-all duration-300',
                  fetchProgress.status === 'running'
                    ? 'bg-navy-700 animate-pulse'
                    : fetchProgress.status === 'completed'
                      ? 'bg-pass'
                      : fetchProgress.status === 'warning' || fetchProgress.status === 'rate_limited'
                        ? 'bg-amber-500'
                        : 'bg-fail',
                )}
                style={{ width: `${Math.max(0, Math.min(100, fetchProgress.percent))}%` }}
              />
            </div>
            {fetchProgress.detail && fetchProgress.status !== 'running' ? (
              <p className="text-[11px] text-muted truncate" title={fetchProgress.detail}>
                {fetchProgress.detail}
              </p>
            ) : null}
          </div>
        )}
        {(() => {
          const sv = (figmaReadiness?.scope_validation || null) as Record<string, unknown> | null
          const overall = String(figmaReadiness?.overall_status || '')
          const isBadScope =
            overall === 'navigation_only_scope' ||
            sv?.status === 'navigation_only_scope' ||
            sv?.status === 'invalid_scope'
          if (!isBadScope) return null
          const routeCount = Number(
            sv?.navigationRouteCandidates ??
              ((figmaReadiness?.summary as Record<string, unknown> | undefined)?.navigation_route_candidates ?? 0),
          )
          const applyParentNode = () => {
            const raw = parentNodeInput.trim()
            if (!raw) return
            const normalized = raw.replace(':', '-')
            try {
              const u = new URL(figmaUrl.trim())
              u.searchParams.set('node-id', normalized)
              setFigmaUrl(u.toString())
              setMessage(
                `Updated Figma URL to parent node ${normalized.replace('-', ':')}. Click Fetch when ready (no automatic API call was made).`,
              )
            } catch {
              if (config?.figma_file_key) {
                setFigmaUrl(`https://www.figma.com/design/${config.figma_file_key}/?node-id=${encodeURIComponent(normalized)}`)
                setMessage(
                  `Updated Figma URL to parent node ${normalized.replace('-', ':')}. Click Fetch when ready (no automatic API call was made).`,
                )
              }
            }
          }
          const clearNodeScope = () => {
            try {
              const u = new URL(figmaUrl.trim())
              u.searchParams.delete('node-id')
              setFigmaUrl(u.toString())
              setMessage(
                'Removed node-id from URL (full file scope). Click Save URL / Fetch only when you want to use a Tier-1 API call, or use Ingest JSON.',
              )
            } catch {
              if (config?.figma_file_key) {
                setFigmaUrl(`https://www.figma.com/design/${config.figma_file_key}/`)
              }
            }
          }
          return (
            <div
              className="mx-4 mb-3 rounded-lg border border-amber-400/60 bg-amber-50 px-4 py-3 text-xs text-amber-950 space-y-2"
              data-testid="figma-scope-warning"
            >
              <div className="font-semibold">
                {sv?.status === 'navigation_only_scope' || overall === 'navigation_only_scope'
                  ? `Navigation-only scope detected (${routeCount} visual navigation route candidate${routeCount === 1 ? '' : 's'} preserved; 0 mobile screens)`
                  : 'Invalid Figma node scope (0 mobile screens)'}
              </div>
              <p>
                {String(
                  sv?.warning ||
                    'Navigation-only scope; import actual screen frames. Select the parent section or page containing actual mobile screens. Full file is never auto-fetched to preserve API quota.',
                )}
              </p>
              <div className="flex flex-wrap items-center gap-2 pt-1">
                <Input
                  value={parentNodeInput}
                  onChange={(e) => setParentNodeInput(e.target.value)}
                  placeholder="Parent section / page node-id (e.g. 40000059:12345)"
                  className="h-8 max-w-xs bg-white font-mono text-xs"
                />
                <Button variant="secondary" onClick={applyParentNode} disabled={!parentNodeInput.trim()}>
                  Select parent / page node
                </Button>
                <Button variant="secondary" onClick={clearNodeScope}>
                  Use full file URL (no auto-fetch)
                </Button>
              </div>
            </div>
          )
        })()}
        <div className="border-t border-border px-4 py-3 space-y-3">
          <h3 className="text-sm font-semibold">Configure universal Figma token</h3>
          <p className="text-xs text-muted">
            Stored encrypted at application level and reused across all projects — never in browser localStorage or server logs.
          </p>
          <div className="flex flex-wrap items-end gap-3">
            <div className="min-w-[280px] flex-1">
              <label className="mb-1 block text-xs text-muted" htmlFor="figma-token">
                Personal access token (masked)
              </label>
              <Input
                id="figma-token"
                type="password"
                autoComplete="off"
                value={figmaToken}
                onChange={(e) => setFigmaToken(e.target.value)}
                placeholder={
                  config?.token_masked
                    ? `Stored: ${config.token_masked} — paste to replace`
                    : 'figd_… paste token then Save'
                }
                className="h-9 font-mono"
              />
            </div>
            <Button variant="secondary" onClick={saveToken} disabled={!!busy || !figmaToken.trim()}>
              {busy === 'token' ? 'Saving…' : config?.token_configured ? 'Update token' : 'Save token'}
            </Button>
            {config?.token_configured && (config.token_source === 'universal' || config.token_source === 'app_config') ? (
              <Button variant="secondary" onClick={clearToken} disabled={!!busy}>
                Remove token
              </Button>
            ) : null}
            <Button variant="secondary" onClick={testFigmaConnection} disabled={!!busy}>
              {busy === 'connection' ? 'Testing…' : 'Test connection'}
            </Button>
          </div>
          {connectionTest && (
            <div
              className={cn(
                'rounded-lg border px-3 py-2 text-xs',
                connectionTest.ok
                  ? 'border-pass/30 bg-pass/5 text-navy-900'
                  : 'border-fail/30 bg-fail/5 text-fail',
              )}
            >
              {String(connectionTest.message || '')}
              {connectionTest.ping_mode ? ` · mode: ${String(connectionTest.ping_mode)}` : ''}
            </div>
          )}
          <div
            className={cn(
              'rounded-lg border px-3 py-2 text-sm',
              config?.token_expired
                ? 'border-fail/30 bg-fail/5 text-fail'
                : 'border-border bg-slate-50/80 text-navy-900 dark:bg-slate-900/40 dark:text-slate-100',
            )}
          >
            {config?.token_configured ? (
              <div className="space-y-1">
                <div>
                  Token {config.token_masked ? `(${config.token_masked})` : 'configured'}
                  {config.token_source ? ` · source ${config.token_source}` : ''}
                  {config.token_validity_days ? ` · ${config.token_validity_days}-day validity` : ''}
                </div>
                <div className="font-medium">
                  Figma account:{' '}
                  {config.account?.email || config.account?.handle
                    ? [
                        config.account.email || null,
                        config.account.handle ? `@${config.account.handle}` : null,
                        config.account.id ? `id ${config.account.id}` : null,
                      ]
                        .filter(Boolean)
                        .join(' · ')
                    : 'not resolved yet — click Test connection'}
                </div>
                {tokenCountdown ? (
                  <div className={cn('font-medium', config.token_expired || tokenCountdown.startsWith('Expired') ? 'text-fail' : '')}>
                    {tokenCountdown}
                  </div>
                ) : config.token_source === 'env' ? (
                  <div className="text-xs text-muted">Env token has no portal expiry clock — save via this form to start a 90-day countdown.</div>
                ) : null}
                {config.token_saved_at || config.token_expires_at ? (
                  <div className="text-xs text-muted">
                    {config.token_saved_at ? `Saved ${formatWhen(config.token_saved_at)}` : null}
                    {config.token_saved_at && config.token_expires_at ? ' · ' : null}
                    {config.token_expires_at ? `Expires ${formatWhen(config.token_expires_at)}` : null}
                  </div>
                ) : null}
              </div>
            ) : (
              <div className="text-muted">No universal token configured — paste a personal access token and Save to enable live Figma fetch across all projects.</div>
            )}
          </div>
        </div>
        {config?.token_hint && (
          <div className="border-t border-border px-4 py-2 text-xs text-muted">{config.token_hint}</div>
        )}
      </section>

      <section className="rounded-xl border border-border bg-surface">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-3">
          <div>
            <h2 className="font-display font-semibold">Pipeline actions</h2>
            <p className="text-xs text-muted">
              Seed DFD → Discover locators → Generate test cases (dry_run). E2E pauses on blockers.
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" onClick={onSeed} disabled={!!busy}>
              {busy === 'seed' ? 'Seeding…' : 'Seed DFD'}
            </Button>
            <Button variant="secondary" onClick={onDiscover} disabled={!!busy}>
              {busy === 'discover' ? 'Discovering…' : 'Discover Locators'}
            </Button>
            <Button variant="secondary" onClick={onGeneratePreview} disabled={!!busy}>
              {busy === 'generate' ? 'Previewing…' : 'Generate Test Cases preview'}
            </Button>
            {pipelineJob?.status === 'paused' || pipelineJob?.status === 'failed' ? (
              <Button onClick={() => onPipeline(true)} disabled={!!busy}>
                Resume Pipeline
              </Button>
            ) : null}
          </div>
        </div>
        {pipelineJob && (
          <div className="space-y-2 px-4 py-3 text-sm">
            <div className="flex flex-wrap gap-2 text-xs text-muted">
              <span className="font-mono">{pipelineJob.job_id.slice(0, 8)}</span>
              <Badge className="bg-slate-100 text-navy-900 dark:bg-slate-800 dark:text-slate-100">
                {pipelineJob.status}
              </Badge>
              {pipelineJob.current_step && <span>step: {pipelineJob.current_step}</span>}
            </div>
            <div className="flex flex-wrap gap-2">
              {(pipelineJob.steps || []).map((step) => (
                <div
                  key={step.name}
                  className={cn(
                    'rounded-md border px-2 py-1 text-xs',
                    step.status === 'completed'
                      ? 'border-accent/35 bg-accent/5'
                      : step.status === 'failed' || step.status === 'paused'
                        ? 'border-fail/30 bg-fail/5 text-fail'
                        : 'border-border text-muted',
                  )}
                >
                  {step.name}: {step.status}
                </div>
              ))}
            </div>
            {pipelineJob.blocker?.message && (
              <div className="text-fail text-xs">Blocker: {pipelineJob.blocker.message}</div>
            )}
          </div>
        )}
        {preview && (
          <div className="border-t border-border px-4 py-3 text-sm">
            <div className="font-medium text-navy-900 dark:text-slate-100">
              Dry-run · {String(preview.candidate_count ?? 0)} candidates · existing{' '}
              {String(preview.existing_case_count ?? '—')} (untouched)
            </div>
            <div className="mt-2 max-h-40 overflow-auto text-xs text-muted font-mono whitespace-pre-wrap">
              {JSON.stringify(
                {
                  candidate_count: preview.candidate_count,
                  inserted: preview.inserted,
                  skipped_existing: preview.skipped_existing,
                  message: preview.message,
                  sample: Array.isArray(preview.candidates)
                    ? (preview.candidates as unknown[]).slice(0, 5)
                    : undefined,
                },
                null,
                2,
              )}
            </div>
          </div>
        )}
      </section>

      <section className="rounded-xl border border-border bg-surface">
        <div className="flex items-center justify-between border-b border-border px-4 py-3">
          <div>
            <h2 className="font-display font-semibold">Figma versions</h2>
            <p className="text-xs text-muted">{versions.length} archived version(s)</p>
          </div>
        </div>
        {versions.length === 0 ? (
          <div className="px-4 py-8 text-sm text-muted">
            No Figma versions yet. Place an export where the backend expects it, then click{' '}
            <span className="font-medium text-foreground">Ingest</span>, or configure a token and{' '}
            <span className="font-medium text-foreground">Fetch</span>.
          </div>
        ) : (
          <div className="overflow-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border text-left text-muted">
                  <th className="px-4 py-2 font-medium">ID</th>
                  <th className="px-4 py-2 font-medium">File key</th>
                  <th className="px-4 py-2 font-medium">Version</th>
                  <th className="px-4 py-2 font-medium">Fetched</th>
                  <th className="px-4 py-2 font-medium">Notes</th>
                </tr>
              </thead>
              <tbody>
                {versions.map((v) => (
                  <tr key={v.id} className="border-b border-border/70">
                    <td className="px-4 py-2 font-medium">{v.id}</td>
                    <td className="px-4 py-2 font-mono text-xs">{v.file_key}</td>
                    <td className="px-4 py-2">{v.version_id || '—'}</td>
                    <td className="px-4 py-2 text-muted">{formatWhen(v.fetched_at)}</td>
                    <td className="px-4 py-2 text-muted">{v.notes || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="rounded-xl border border-border bg-surface">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-3">
          <div>
            <h2 className="font-display font-semibold">Convert selected screens to test cases</h2>
            <p className="text-xs text-muted">
              Deterministic N / F / UI coverage from nav_flows + elements (dry_run default). Suite Excel export
              unchanged (19 columns).
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" onClick={onConvertPreview} disabled={!!busy}>
              {busy === 'convert-preview' ? 'Previewing…' : 'Preview coverage'}
            </Button>
            <Button onClick={onConvertInsert} disabled={!!busy || checkedScreenIds.size === 0}>
              {busy === 'convert-insert' ? 'Converting…' : 'Convert Selected Screens to Test Cases'}
            </Button>
            <Button variant="secondary" onClick={onFixGaps} disabled={!!busy || checkedScreenIds.size === 0}>
              {busy === 'fix-gaps' ? 'Fixing…' : 'Fix Coverage Gaps'}
            </Button>
          </div>
        </div>
        <div className="px-4 py-3 text-sm flex flex-wrap gap-3 items-center">
          <span className="text-muted tabular-nums">
            Selected: {checkedScreenIds.size} screen(s) · {selectedElementCount} element(s) · {selectedLocatorCount} locator(s)
          </span>
        </div>
        {convertJob && (
          <div className="border-t border-border px-4 py-3 text-sm space-y-2">
            <div className="flex flex-wrap items-center gap-3">
              <Badge className="bg-slate-100 text-navy-900 dark:bg-slate-800 dark:text-slate-100">{convertJob.status}</Badge>
              <span className="tabular-nums text-muted">
                {convertJob.doneIds.length}/{convertJob.screenIds.length} screen(s) · inserted {convertJob.inserted} ·
                candidates {convertJob.candidates}
              </span>
              {convertJob.status === 'running' ? (
                <Button size="sm" variant="secondary" onClick={onCancelConvert}>
                  Cancel
                </Button>
              ) : null}
              {(convertJob.status === 'cancelled' || convertJob.status === 'failed') &&
              convertJob.doneIds.length < convertJob.screenIds.length ? (
                <Button size="sm" onClick={onResumeConvert} disabled={!!busy}>
                  Resume
                </Button>
              ) : null}
              <Button size="sm" variant="secondary" onClick={onDownloadConvertReport} disabled={convertJob.status === 'running'}>
                Download generation report (JSON)
              </Button>
              <a className="text-xs text-accent underline" href={withProject('/api/reports/generation/download')}>
                Project generation report (Excel)
              </a>
            </div>
            <div className="h-2 w-full rounded bg-slate-100 dark:bg-slate-800 overflow-hidden">
              <div
                className="h-full bg-accent transition-all"
                style={{
                  width: `${convertJob.screenIds.length ? (100 * convertJob.doneIds.length) / convertJob.screenIds.length : 0}%`,
                }}
              />
            </div>
            {convertJob.error ? <div className="text-xs text-fail">Error: {convertJob.error}</div> : null}
          </div>
        )}
        <div className="border-t border-border px-4 py-3 text-sm space-y-2">
          <div className="text-xs text-muted">
            Coverage inventory (deterministic, from SQLite). Covered = existing test cases; proposed = dry-run candidates
            not yet inserted. Percentages are floored — never 100% while items remain unresolved.
            {!dimensionMetrics ? ' Click Preview coverage to load metrics for the current selection.' : ''}
          </div>
          <div className="flex flex-wrap gap-2">
            {COVERAGE_DIMENSIONS.map((key) => {
              const m = dimensionMetrics?.[key]
              return (
                <button
                  key={key}
                  type="button"
                  className={cn(
                    'rounded-md border px-2 py-1 text-xs tabular-nums',
                    coverageFocus === key ? 'border-accent bg-accent/10' : 'border-border text-muted',
                  )}
                  disabled={!m}
                  onClick={() => setCoverageFocus((f) => (f === key ? null : key))}
                >
                  {DIMENSION_LABEL[key]}:{' '}
                  {m ? `${m.covered}/${m.total} (${m.pct}%) · +${m.proposed} proposed · ${m.unresolved} unresolved` : '—'}
                </button>
              )
            })}
          </div>
        </div>
        {coverageFocus && convertPreview?.coverage_report && (
          <div className="border-t border-border px-4 py-3 text-xs space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium">{DIMENSION_LABEL[coverageFocus]} items</span>
              {(['all', 'covered', 'unresolved'] as const).map((f) => (
                <button
                  key={f}
                  type="button"
                  className={cn(
                    'rounded border px-2 py-0.5',
                    coverageStateFilter === f ? 'border-accent bg-accent/10' : 'border-border text-muted',
                  )}
                  onClick={() => setCoverageStateFilter(f)}
                >
                  {f}
                </button>
              ))}
            </div>
            <ul className="max-h-48 overflow-auto space-y-1">
              {focusedItems.length === 0 ? (
                <li className="text-muted">No items.</li>
              ) : (
                focusedItems.map((it) => (
                  <li key={`${coverageFocus}-${it.item_id}`} className="flex gap-2">
                    <Badge
                      className={cn(
                        it.state === 'covered'
                          ? 'bg-pass/10 text-pass'
                          : it.state === 'proposed'
                            ? 'bg-accent/10 text-accent'
                            : 'bg-fail/10 text-fail',
                      )}
                    >
                      {it.state}
                    </Badge>
                    <button
                      type="button"
                      className="text-left hover:underline"
                      onClick={() => {
                        const row = it.screen_id != null ? screenById.get(it.screen_id) : undefined
                        if (row) void openScreen(row)
                      }}
                    >
                      {screenLabel(it.screen_id)} · {it.label}
                    </button>
                    <span className="ml-auto font-mono text-muted">{it.item_id}</span>
                  </li>
                ))
              )}
            </ul>
          </div>
        )}
        {convertPreview && (
          <div className="border-t border-border px-4 py-3 text-xs text-muted">
            Last result: {convertPreview.candidate_count} candidate(s) · inserted {convertPreview.inserted}
          </div>
        )}
      </section>

      {!showRemoved && figmaHierarchy && figmaHierarchy.modules.length > 0 && (
        <FigmaHierarchyTree
          hierarchy={figmaHierarchy}
          selectedScreenId={selectedScreen?.id ?? null}
          checkedScreenIds={[...checkedScreenIds]}
          onSelectScreen={(id) => {
            const row = screenById.get(id)
            if (row) openScreen(row)
          }}
          onToggleScreenCheck={(id) => {
            setCheckedScreenIds((prev) => {
              const next = new Set(prev)
              if (next.has(id)) next.delete(id)
              else next.add(id)
              return next
            })
          }}
          onSelectFlowScreens={(ids) => {
            setCheckedScreenIds((prev) => {
              const next = new Set(prev)
              const allIn = ids.length > 0 && ids.every((id) => next.has(id))
              for (const id of ids) {
                if (allIn) next.delete(id)
                else next.add(id)
              }
              return next
            })
          }}
        />
      )}

      <section className="grid gap-4 xl:grid-cols-[minmax(0,1.4fr)_minmax(280px,0.9fr)]">
        <div className="rounded-xl border border-border bg-surface min-w-0">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-3">
            <div>
              <h2 className="font-display font-semibold">{showRemoved ? 'Removed screens' : 'Screens'}</h2>
              <p className="text-xs text-muted">
                {showRemoved
                  ? `${removedTotal} removed screen${removedTotal === 1 ? '' : 's'} · hidden everywhere until restored`
                  : `${screenTotal} screen${screenTotal === 1 ? '' : 's'} · name · node id · element count`}
                {search ? ` matching “${search}”` : ''}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <select
                className="h-9 rounded-md border border-border bg-surface px-2 text-sm"
                value={showRemoved ? 'removed' : 'active'}
                onChange={(e) => toggleRemovedView(e.target.value === 'removed')}
                aria-label="Screen status filter"
              >
                <option value="active">Active screens</option>
                <option value="removed">Removed screens ({removedTotal})</option>
              </select>
              <Input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search code, name, node…"
                className="max-w-xs h-9"
                aria-label="Filter screens"
              />
              <select
                className="h-9 rounded-md border border-border bg-surface px-2 text-sm"
                value={moduleFilter}
                onChange={(e) => setModuleFilter(e.target.value)}
                aria-label="Filter by module"
              >
                <option value="">All modules</option>
                {modules.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
              <Button size="sm" variant="secondary" onClick={selectAllVisible} disabled={!visibleScreens.length}>
                Select All
              </Button>
              <Button size="sm" variant="secondary" onClick={clearSelection} disabled={checkedScreenIds.size === 0}>
                Clear Selection
              </Button>
              {canRemove && !showRemoved && (
                <Button
                  size="sm"
                  variant="danger"
                  disabled={!checkedListedIds.length}
                  onClick={() => setRemoval({ mode: 'remove', ids: checkedListedIds })}
                >
                  Remove selected ({checkedListedIds.length})
                </Button>
              )}
              {canRemove && showRemoved && (
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={!checkedListedIds.length}
                  onClick={() => setRemoval({ mode: 'restore', ids: checkedListedIds })}
                >
                  Restore selected ({checkedListedIds.length})
                </Button>
              )}
              {canDelete && showRemoved && (
                <Button
                  size="sm"
                  variant="danger"
                  disabled={!checkedListedIds.length}
                  onClick={() => setRemoval({ mode: 'delete', ids: checkedListedIds })}
                >
                  Delete permanently ({checkedListedIds.length})
                </Button>
              )}
            </div>
          </div>
          {removal && project && (
            <ScreenRemovalDialog
              projectId={project.id}
              projectName={project.name}
              screenIds={removal.ids}
              mode={removal.mode}
              onClose={closeRemoval}
            />
          )}
          {listedScreens.length === 0 ? (
            <div className="px-4 py-8 text-sm text-muted">
              {showRemoved
                ? 'No removed screens.'
                : 'No screens for this project. Run ingest to populate from a Figma export.'}
            </div>
          ) : (
            <div className="overflow-auto max-h-[420px]">
              <table className="w-full text-sm">
                <thead className="sticky top-0 bg-surface">
                  <tr className="border-b border-border text-left text-muted">
                    <th className="px-2 py-2 w-8" aria-label="Select for convert" />
                    <th className="px-4 py-2 font-medium">Name</th>
                    <th className="px-4 py-2 font-medium">Node id</th>
                    <th className="px-4 py-2 font-medium">Code</th>
                    <th className="px-4 py-2 font-medium text-right">Elements</th>
                    <th className="px-4 py-2 font-medium text-right">Locators</th>
                    {canRemove && <th className="px-4 py-2 font-medium text-right">Actions</th>}
                  </tr>
                </thead>
                <tbody>
                  {visibleScreens.map((row) => (
                    <tr
                      key={row.id}
                      onClick={() => !showRemoved && openScreen(row)}
                      className={cn(
                        'border-b border-border/70 cursor-pointer hover:bg-slate-50/70 dark:hover:bg-slate-900/40',
                        selectedScreen?.id === row.id && 'bg-accent/5',
                      )}
                    >
                      <td className="px-2 py-2" onClick={(e) => e.stopPropagation()}>
                        <input
                          type="checkbox"
                          aria-label={`Select ${row.screen_code}`}
                          checked={checkedScreenIds.has(row.id)}
                          onChange={() => toggleScreenChecked(row.id)}
                        />
                      </td>
                      <td className="px-4 py-2 font-medium">{row.name || row.screen_code || '—'}</td>
                      <td className="px-4 py-2 font-mono text-xs text-muted">{row.figma_node_id || '—'}</td>
                      <td className="px-4 py-2 text-muted">{row.screen_code}</td>
                      <td className="px-4 py-2 text-right tabular-nums">{row.element_count ?? 0}</td>
                      <td className="px-4 py-2 text-right tabular-nums">{row.locator_count ?? 0}</td>
                      {canRemove && (
                        <td className="px-4 py-2 text-right" onClick={(e) => e.stopPropagation()}>
                          <Button
                            size="sm"
                            variant="ghost"
                            aria-label={`${showRemoved ? 'Restore' : 'Remove'} ${row.screen_code}`}
                            title={row.removed_reason ? `Reason: ${row.removed_reason}` : undefined}
                            onClick={() => setRemoval({ mode: showRemoved ? 'restore' : 'remove', ids: [row.id] })}
                          >
                            {showRemoved ? 'Restore' : 'Remove'}
                          </Button>
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <div className="rounded-xl border border-border bg-surface min-w-0 space-y-0">
          <div className="border-b border-border px-4 py-3">
            <h2 className="font-display font-semibold">Screen preview (ZERO-AI)</h2>
            <p className="text-xs text-muted">
              {selectedScreen
                ? `${selectedScreen.name || selectedScreen.screen_code} · node ${selectedScreen.figma_node_id}`
                : 'Select a screen'}
            </p>
          </div>
          {!selectedScreen ? (
            <div className="px-4 py-6 text-sm text-muted">Click a screen row to load export-backed preview and elements.</div>
          ) : elementsLoading ? (
            <div className="px-4 py-6 text-sm text-muted">Loading screen detail…</div>
          ) : screenPreview?.preview_available && screenPreview.preview_url ? (
            <div className="border-b border-border px-4 py-3">
              <img
                src={screenPreview.preview_url}
                alt={`Preview ${selectedScreen.name || selectedScreen.screen_code}`}
                className="max-h-48 w-full rounded-lg border border-border object-contain bg-slate-50 dark:bg-slate-950"
              />
              {screenPreview.preview_field ? (
                <div className="mt-1 text-xs text-muted">Source: export field {screenPreview.preview_field}</div>
              ) : null}
            </div>
          ) : (
            <div className="border-b border-border px-4 py-6 text-sm text-muted">
              {screenPreview?.preview_unavailable_reason ||
                'No preview image available for this screen in archived export data.'}
            </div>
          )}
          {selectedScreen && screenPreview && !elementsLoading ? (
            <div className="border-b border-border px-4 py-3 text-xs text-muted space-y-2">
              <div className="font-medium text-foreground text-sm">Prototype connections</div>
              {(screenPreview.prototype_connections?.length ?? 0) > 0 ? (
                <ul className="space-y-1 list-disc pl-4">
                  {screenPreview.prototype_connections.map((conn, idx) => (
                    <li key={idx} className="font-mono">
                      {JSON.stringify(conn)}
                    </li>
                  ))}
                </ul>
              ) : (
                <p>
                  {screenPreview.prototype_connections_note ||
                    'No Figma prototype connections in archived export (never inferred).'}
                </p>
              )}
            </div>
          ) : null}
          {selectedScreen?.design_notes ? (
            <div className="border-b border-border px-4 py-3 text-xs bg-amber-500/5 space-y-1">
              <div className="font-medium text-foreground text-sm">Figma UX Design Notes</div>
              <p className="whitespace-pre-wrap text-muted leading-relaxed">{selectedScreen.design_notes}</p>
            </div>
          ) : null}
          <div className="border-b border-border px-4 py-3">
            <h3 className="font-display font-semibold text-sm">Elements</h3>
            <p className="text-xs text-muted">
              {selectedScreen ? `${elements.length} element(s) · type and text` : '—'}
            </p>
          </div>
          {!selectedScreen ? null : elements.length === 0 ? (
            <div className="px-4 py-6 text-sm text-muted">No elements stored for this screen.</div>
          ) : (
            <div className="overflow-auto max-h-[320px]">
              <table className="w-full text-sm">
                <thead className="sticky top-0 bg-surface">
                  <tr className="border-b border-border text-left text-muted">
                    <th className="px-4 py-2 font-medium">Name / key</th>
                    <th className="px-4 py-2 font-medium">Type</th>
                    <th className="px-4 py-2 font-medium">Text</th>
                    <th className="px-4 py-2 font-medium">UI Scope</th>
                    <th className="px-4 py-2 font-medium">Preview</th>
                  </tr>
                </thead>
                <tbody>
                  {elements.map((el) => (
                    <tr key={el.id} className="border-b border-border/70 align-top">
                      <td className="px-4 py-2">
                        <div>{el.name || '—'}</div>
                        <div className="font-mono text-xs text-muted">{el.element_key}</div>
                      </td>
                      <td className="px-4 py-2 text-muted">{el.type || '—'}</td>
                      <td className="px-4 py-2 text-muted max-w-[200px] break-words">{elementText(el)}</td>
                      <td className="px-4 py-2">
                        <Button
                          size="sm"
                          variant={el.excluded_from_ui ? 'secondary' : 'ghost'}
                          disabled={!!busy}
                          title={el.exclusion_reason || 'Toggle explicit UI verification exclusion (UI-LOC-001)'}
                          onClick={() => void toggleElementExclusion(el)}
                        >
                          {el.excluded_from_ui ? 'Excluded (Re-include)' : 'Exclude from UI'}
                        </Button>
                      </td>
                      <td className="px-4 py-2">
                        {el.preview_url ? (
                          <img
                            src={el.preview_url}
                            alt=""
                            className="h-10 w-10 rounded border border-border object-cover"
                          />
                        ) : (
                          <span className="text-xs text-muted">—</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>

      <section className="rounded-xl border border-border bg-surface">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-3">
          <div>
            <h2 className="font-display font-semibold">Navigation flow graph</h2>
            <p className="text-xs text-muted">
              From <span className="font-mono">GET /api/nav-flows/graph</span> — edges only when both screen
              endpoints exist in DB (never inferred).
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Input
              value={flowGraphSearch}
              onChange={(e) => setFlowGraphSearch(e.target.value)}
              placeholder="Search from, to, action, flow key…"
              className="h-9 w-56"
              aria-label="Filter flow graph connections"
            />
            <Button
              type="button"
              variant="secondary"
              className="h-9 px-2"
              onClick={() => setFlowGraphZoom((z) => Math.max(0.6, +(z - 0.1).toFixed(2)))}
              aria-label="Zoom out"
            >
              −
            </Button>
            <span className="text-xs text-muted tabular-nums w-10 text-center">
              {Math.round(flowGraphZoom * 100)}%
            </span>
            <Button
              type="button"
              variant="secondary"
              className="h-9 px-2"
              onClick={() => setFlowGraphZoom((z) => Math.min(1.6, +(z + 0.1).toFixed(2)))}
              aria-label="Zoom in"
            >
              +
            </Button>
          </div>
        </div>
        {!flowGraph ||
        (flowGraph.nodes.length === 0 &&
          flowGraph.edges.length === 0 &&
          !(flowGraph.unresolved_connections?.length)) ? (
          <div className="px-4 py-8 text-sm text-muted">
            No navigation graph for this project yet. Seed DFD / ingest with nav flows, or POST a flow with
            from and to screen ids.
          </div>
        ) : (
          <>
            <div
              className="overflow-auto border-b border-border px-4 py-4"
              style={{ maxHeight: 'min(360px, 50vh)' }}
            >
              <div
                className="min-w-max space-y-4 origin-top-left transition-transform"
                style={{ transform: `scale(${flowGraphZoom})` }}
              >
                {flowGraph.nodes.length > 0 && (
                  <div className="flex flex-wrap gap-2">
                    {flowGraph.nodes.map((n) => (
                      <div
                        key={n.id}
                        className="rounded-lg border border-border bg-slate-50/80 px-3 py-2 text-xs dark:bg-slate-900/40"
                      >
                        <div className="font-medium">{n.name || n.screen_code}</div>
                        <div className="font-mono text-muted">{n.screen_code}</div>
                      </div>
                    ))}
                  </div>
                )}
                <div className="space-y-2">
                  {filteredGraphEdges.length === 0 ? (
                    <p className="text-sm text-muted">
                      {flowGraph.edges.length === 0
                        ? 'No complete from→to edges in nav_flows (partial rows are listed below).'
                        : 'No connections match your search.'}
                    </p>
                  ) : (
                    filteredGraphEdges.map((e) => (
                      <div
                        key={e.id}
                        className="flex flex-wrap items-center gap-2 rounded-lg border border-border/80 px-3 py-2 text-sm"
                      >
                        <span className="font-medium">{graphLabel(e.from_screen_id)}</span>
                        <span className="text-muted">→</span>
                        <span className="rounded bg-accent/10 px-2 py-0.5 text-xs font-mono">
                          {e.action || '—'}
                        </span>
                        <span className="text-muted">→</span>
                        <span className="font-medium">{graphLabel(e.to_screen_id)}</span>
                        <span className="text-xs text-muted font-mono ml-auto">{e.flow_key}</span>
                      </div>
                    ))
                  )}
                </div>
              </div>
            </div>
            <div className="overflow-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-border text-left text-muted">
                    <th className="px-4 py-2 font-medium">From</th>
                    <th className="px-4 py-2 font-medium">Action</th>
                    <th className="px-4 py-2 font-medium">To</th>
                    <th className="px-4 py-2 font-medium">Flow key</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredGraphEdges.map((e) => (
                    <tr key={`tbl-${e.id}`} className="border-b border-border/70">
                      <td className="px-4 py-2">{graphLabel(e.from_screen_id)}</td>
                      <td className="px-4 py-2 font-mono text-xs">{e.action || '—'}</td>
                      <td className="px-4 py-2">{graphLabel(e.to_screen_id)}</td>
                      <td className="px-4 py-2 font-mono text-xs">{e.flow_key}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {(flowGraph.unresolved_connections?.length ?? 0) > 0 ? (
              <div className="border-t border-border px-4 py-3 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-sm font-medium text-amber-700 dark:text-amber-400">
                    Clarification required — {flowGraph.unresolved_connections!.length} unresolved
                    connection(s) (not invented)
                  </div>
                  <Button size="sm" variant="secondary" disabled={!!busy} onClick={onRebuildNav}>
                    {busy === 'rebuild-nav' ? 'Rebuilding…' : 'Rebuild Nav from Figma'}
                  </Button>
                </div>
                <ul className="max-h-56 overflow-auto space-y-1.5 text-xs text-muted">
                  {flowGraph.unresolved_connections!.slice(0, 40).map((u) => (
                    <li key={u.id} className="flex flex-wrap items-center justify-between gap-2 border-b border-border/50 pb-1">
                      <span className="font-mono">
                        {u.flow_key}
                        {u.kind ? ` · ${u.kind}` : ''}
                        {u.locator_id ? ` · ${u.locator_id}` : ''}
                        {' — '}
                        {u.message || 'Missing source/destination screen'}
                      </span>
                      {screens.length >= 2 && (
                        <select
                          aria-label={`Clarify destination for ${u.flow_key}`}
                          className="h-7 rounded border border-border bg-surface px-2 text-xs text-foreground"
                          defaultValue=""
                          disabled={!!busy}
                          onChange={(e) => {
                            const dst = Number(e.target.value)
                            if (dst) onClarifyNav(u.id, u.from_screen_id, dst, u.locator_id)
                          }}
                        >
                          <option value="">Clarify destination…</option>
                          {screens
                            .filter((s) => s.id !== u.from_screen_id)
                            .map((s) => (
                              <option key={s.id} value={s.id}>
                                → {s.name || s.screen_code}
                              </option>
                            ))}
                        </select>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </>
        )}
      </section>

      <section className="rounded-xl border border-border bg-surface">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-3">
          <div>
            <h2 className="font-display font-semibold">Nav flows</h2>
            <p className="text-xs text-muted">{flows.length} flow(s) · prioritized from Figma reactions/maps &amp; DFD</p>
          </div>
          <div className="flex gap-2">
            <Button variant="secondary" onClick={onRebuildNav} disabled={!!busy}>
              {busy === 'rebuild-nav' ? 'Rebuilding…' : 'Rebuild from Figma'}
            </Button>
            <Button variant="secondary" onClick={onSeed} disabled={!!busy}>
              {busy === 'seed' ? 'Seeding…' : 'Seed from DFD'}
            </Button>
          </div>
        </div>
        {flows.length === 0 ? (
          <div className="px-4 py-8 text-sm text-muted">
            No nav flows yet. Click <span className="font-medium text-foreground">Seed DFD</span> or run
            ingest with nav seeding enabled.
          </div>
        ) : (
          <div className="overflow-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border text-left text-muted">
                  <th className="px-4 py-2 font-medium">Flow key</th>
                  <th className="px-4 py-2 font-medium">From</th>
                  <th className="px-4 py-2 font-medium">To</th>
                  <th className="px-4 py-2 font-medium">Case links</th>
                </tr>
              </thead>
              <tbody>
                {flows.map((flow) => {
                  const cases = parseCaseIds(flow.case_ids_json)
                  return (
                    <tr key={flow.id} className="border-b border-border/70 align-top">
                      <td className="px-4 py-2 font-medium font-mono text-xs">{flow.flow_key}</td>
                      <td className="px-4 py-2">{screenLabel(flow.from_screen_id)}</td>
                      <td className="px-4 py-2">{screenLabel(flow.to_screen_id)}</td>
                      <td className="px-4 py-2">
                        {cases.length === 0 ? (
                          <span className="text-muted">—</span>
                        ) : (
                          <div className="flex flex-wrap gap-1">
                            {cases.slice(0, 6).map((c) => (
                              <Badge key={c} className="bg-slate-100 text-navy-900 dark:bg-slate-800 dark:text-slate-100">
                                {c}
                              </Badge>
                            ))}
                            {cases.length > 6 && (
                              <span className="text-xs text-muted">+{cases.length - 6}</span>
                            )}
                          </div>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  )
}
