import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  api,
  type FigmaConfig,
  type FigmaVersion,
  type NavFlow,
  type NavFlowGraph,
  type PipelineJob,
  type ScreenElement,
  type ScreenPreview,
  type ScreenRow,
  type TestCaseGenerateResult,
} from '@/lib/api'
import { useProject } from '@/lib/project'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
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

export function FigmaFlowPage() {
  const { project } = useProject()
  const [versions, setVersions] = useState<FigmaVersion[]>([])
  const [screens, setScreens] = useState<ScreenRow[]>([])
  const [screenTotal, setScreenTotal] = useState(0)
  const [flows, setFlows] = useState<NavFlow[]>([])
  const [flowGraph, setFlowGraph] = useState<NavFlowGraph | null>(null)
  const [flowGraphSearch, setFlowGraphSearch] = useState('')
  const [flowGraphZoom, setFlowGraphZoom] = useState(1)
  const [config, setConfig] = useState<FigmaConfig | null>(null)
  const [figmaConn, setFigmaConn] = useState<Record<string, unknown> | null>(null)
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
  const [coverageFocus, setCoverageFocus] = useState<'navigation' | 'functional' | 'ui' | null>(null)
  const [nowTick, setNowTick] = useState(() => Date.now())
  const pollRef = useRef<number | null>(null)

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

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [v, s, f, graph, cfg, connDry] = await Promise.all([
        api.figmaVersions(),
        api.screens({ q: search || undefined, limit: 500 }),
        api.navFlows(),
        api.navFlowGraph(),
        api.figmaConfig(),
        api.figmaConnectionStatus(false),
      ])
      setVersions(v)
      setScreens(s.items)
      setScreenTotal(s.total)
      setFlows(f)
      setFlowGraph(graph)
      setConfig(cfg)
      setFigmaConn(connDry)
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

  useEffect(() => () => stopPoll(), [])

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
      setMessage(errText(e))
    } finally {
      setElementsLoading(false)
    }
  }

  const elementText = (el: ScreenElement) =>
    (el.text || el.expected_copy || '').trim() || '—'

  const saveConfig = async () => {
    setBusy('config')
    setMessage(null)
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
      setMessage(errText(e))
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
    try {
      const cfg = await api.updateFigmaConfig({ figma_access_token: value })
      setConfig(cfg)
      setFigmaToken('')
      setMessage(
        cfg.token_masked
          ? `Figma token saved (${cfg.token_masked}) · 90-day validity started`
          : 'Figma token saved · 90-day validity started',
      )
    } catch (e: unknown) {
      setMessage(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const testFigmaConnection = async () => {
    setBusy('connection')
    setMessage(null)
    setConnectionTest(null)
    try {
      const dry = await api.figmaConnectionStatus(false)
      setConnectionTest(dry)
      const ok = Boolean(dry.ok)
      if (!ok) {
        setMessage(String(dry.message || 'Connection check failed'))
        return
      }
      if (config?.token_configured && !config?.token_expired) {
        const ping = await api.figmaConnectionStatus(true)
        setConnectionTest(ping)
        setMessage(String(ping.message || (ping.ok ? 'Figma API reachable' : 'Connection check failed')))
      } else {
        setMessage(String(dry.message || 'Dry validation OK'))
      }
    } catch (e: unknown) {
      setMessage(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const clearToken = async () => {
    setBusy('token')
    setMessage(null)
    setConnectionTest(null)
    try {
      const cfg = await api.updateFigmaConfig({ clear_token: true })
      setConfig(cfg)
      setFigmaToken('')
      setMessage('Figma token removed from project config.')
    } catch (e: unknown) {
      setMessage(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const onFetch = async () => {
    setBusy('fetch')
    setMessage(null)
    try {
      if (figmaUrl.trim()) {
        await api.updateFigmaConfig({ figma_file_url: figmaUrl.trim() })
      }
      const result = await api.fetchFigma({
        file_url: figmaUrl.trim() || undefined,
        persist_config: true,
        ingest_after_fetch: true,
        seed_nav_flows: true,
      })
      const ds = result.data_source ? ` · source=${String(result.data_source)}` : ''
      const rl = result.rate_limit as Record<string, unknown> | undefined
      const rlHint =
        rl?.limited && rl.limited_until
          ? ` · rate-limited until ${String(rl.limited_until)}`
          : ''
      setMessage(String(result.message || JSON.stringify(result)) + ds + rlHint)
      await load()
    } catch (e: unknown) {
      setMessage(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const onCheckChanges = async () => {
    setBusy('check')
    setMessage(null)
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
      setMessage(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const onIngest = async () => {
    setBusy('ingest')
    setMessage(null)
    try {
      const result = await api.ingestFigma({ seed_nav_flows: true })
      setMessage(result.message)
      await load()
    } catch (e: unknown) {
      setMessage(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const onSeed = async () => {
    setBusy('seed')
    setMessage(null)
    try {
      const result = await api.seedNavFlows()
      setMessage(result.message)
      await load()
    } catch (e: unknown) {
      setMessage(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const onDiscover = async () => {
    setBusy('discover')
    setMessage(null)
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
      setMessage(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const onGeneratePreview = async () => {
    setBusy('generate')
    setMessage(null)
    setPreview(null)
    try {
      const result = await api.generateTestCases({ dry_run: true, limit: 50 })
      setPreview(result)
      setMessage(String(result.message || `Dry-run preview: ${result.candidate_count ?? 0} candidates`))
    } catch (e: unknown) {
      setMessage(errText(e))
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
      setMessage(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const onConvertInsert = async () => {
    const ids = [...checkedScreenIds]
    if (!ids.length) return
    if (!window.confirm(`Insert generated cases for ${ids.length} screen(s)? (additive only)`)) return
    setBusy('convert-insert')
    try {
      const result = await api.generateTestCases({
        dry_run: false,
        screen_ids: ids,
        categories: ['navigation', 'functional', 'ui', 'additional'],
      })
      setConvertPreview(result)
      setMessage(String(result.message || `Inserted ${result.inserted ?? 0} case(s)`))
    } catch (e: unknown) {
      setMessage(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const onFixGaps = async () => {
    const ids = [...checkedScreenIds]
    if (!ids.length) {
      setMessage('Select screens before fixing coverage gaps.')
      return
    }
    setBusy('fix-gaps')
    try {
      const result = await api.generateTestCases({
        dry_run: false,
        screen_ids: ids,
        fix_gaps_only: true,
        categories: ['navigation', 'functional', 'ui', 'additional'],
      })
      setConvertPreview(result)
      setMessage(String(result.message || `Fix gaps: inserted ${result.inserted ?? 0}`))
    } catch (e: unknown) {
      setMessage(errText(e))
    } finally {
      setBusy(null)
    }
  }

  const coverageMetrics = convertPreview?.coverage_report?.metrics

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
        setMessage(errText(e))
      }
    }, 1200)
  }

  const onPipeline = async (resume = false) => {
    setBusy('pipeline')
    setMessage(null)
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
      setMessage(errText(e))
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
    return <div className="text-muted">Loading Figma & Flow…</div>
  }

  if (error && !versions.length && !screens.length && !flows.length) {
    return (
      <div className="space-y-3">
        <div className="text-fail">{error}</div>
        <Button variant="secondary" onClick={() => load()}>
          Retry
        </Button>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="font-display text-xl font-bold">Figma & Flow</h1>
          <p className="text-sm text-muted">
            ZERO-AI Figma inventory and previews (archived export / API only — connections never inferred).
            Pipeline and dry-run for{' '}
            <span className="font-semibold text-foreground">{project?.name}</span>
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="secondary" onClick={() => load()} disabled={!!busy || loading}>
            Refresh
          </Button>
          <Button onClick={() => onPipeline(false)} disabled={!!busy}>
            {busy === 'pipeline' ? 'Pipeline…' : 'Run End-to-End Pipeline'}
          </Button>
        </div>
      </div>

      {message && (
        <div
          className={cn(
            'rounded-lg border px-3 py-2 text-sm',
            /not found|error|failed|blocked|pause/i.test(message)
              ? 'border-fail/30 bg-fail/5 text-fail'
              : 'border-accent/25 bg-accent/5 text-navy-900 dark:text-slate-100',
          )}
        >
          {message}
        </div>
      )}
      {error && (
        <div className="rounded-lg border border-fail/30 bg-fail/5 px-3 py-2 text-sm text-fail">{error}</div>
      )}

      <section className="rounded-xl border border-border bg-surface">
        <div className="border-b border-border px-4 py-3">
          <h2 className="font-display font-semibold">Figma configuration</h2>
          {(figmaConn?.rate_limit as Record<string, unknown> | undefined)?.limited ? (
            <p className="text-xs text-amber-800 dark:text-amber-200">
              Figma REST rate-limited until{' '}
              {String((figmaConn?.rate_limit as Record<string, unknown>).limited_until)} (
              tier {String((figmaConn?.rate_limit as Record<string, unknown>).plan_tier || '?')},{' '}
              {String((figmaConn?.rate_limit as Record<string, unknown>).rate_limit_type || 'low')}).
              Fetch uses cache / incremental strategy; live calls blocked until window ends.
            </p>
          ) : null}
          <p className="text-xs text-muted">
            Project URL / file_key stored in DB. Personal access token is stored in{' '}
            <span className="font-mono">app_configs</span> (masked on GET, never logged). Optional env:{' '}
            <span className="font-mono">FIGMA_ACCESS_TOKEN</span>.
            {config
              ? ` · token ${config.token_configured ? `yes (${config.token_source})` : 'not set'}`
              : ''}
          </p>
        </div>
        <div className="flex flex-wrap items-end gap-3 px-4 py-3">
          <div className="min-w-[280px] flex-1">
            <label className="mb-1 block text-xs text-muted" htmlFor="figma-url">
              Figma file URL or key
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
        <div className="border-t border-border px-4 py-3 space-y-3">
          <h3 className="text-sm font-semibold">Configure Figma token</h3>
          <p className="text-xs text-muted">
            Stored securely in the portal database only — never in browser localStorage or server logs.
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
            {config?.token_configured && config.token_source === 'app_config' ? (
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
              <div className="text-muted">No token configured — paste a personal access token and Save to enable live Figma fetch.</div>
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
              {busy === 'convert-preview' ? 'Previewing…' : 'Preview convert'}
            </Button>
            <Button onClick={onConvertInsert} disabled={!!busy || checkedScreenIds.size === 0}>
              {busy === 'convert-insert' ? 'Inserting…' : 'Convert (insert)'}
            </Button>
            <Button variant="secondary" onClick={onFixGaps} disabled={!!busy || checkedScreenIds.size === 0}>
              {busy === 'fix-gaps' ? 'Fixing…' : 'Fix gaps'}
            </Button>
          </div>
        </div>
        <div className="px-4 py-3 text-sm flex flex-wrap gap-3 items-center">
          <span className="text-muted">{checkedScreenIds.size} screen(s) selected</span>
          {(['navigation', 'functional', 'ui'] as const).map((key) => {
            const m = coverageMetrics?.[key]
            const label = key === 'navigation' ? 'N' : key === 'functional' ? 'F' : 'UI'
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
                {label}: {m ? `${m.covered}/${m.total} (${m.pct}%)` : '—'}
              </button>
            )
          })}
        </div>
        {coverageFocus && convertPreview?.coverage_report && (
          <div className="border-t border-border px-4 py-3 text-xs text-muted max-h-32 overflow-auto font-mono">
            {JSON.stringify(
              {
                focus: coverageFocus,
                uncovered: (convertPreview.coverage_report.uncovered || []).filter((id) =>
                  id.startsWith(`${coverageFocus}:`),
                ),
                clarification: convertPreview.coverage_report.clarification_required?.filter((id) =>
                  id.startsWith(`${coverageFocus}:`),
                ),
              },
              null,
              2,
            )}
          </div>
        )}
        {convertPreview && (
          <div className="border-t border-border px-4 py-3 text-xs text-muted">
            Preview {convertPreview.candidate_count} candidate(s) · inserted {convertPreview.inserted}
          </div>
        )}
      </section>

      <section className="grid gap-4 xl:grid-cols-[minmax(0,1.4fr)_minmax(280px,0.9fr)]">
        <div className="rounded-xl border border-border bg-surface min-w-0">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-3">
            <div>
              <h2 className="font-display font-semibold">Screens</h2>
              <p className="text-xs text-muted">
                {screenTotal} screen{screenTotal === 1 ? '' : 's'} · name · node id · element count
                {search ? ` matching “${search}”` : ''}
              </p>
            </div>
            <Input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search code, name, node…"
              className="max-w-xs h-9"
              aria-label="Filter screens"
            />
          </div>
          {screens.length === 0 ? (
            <div className="px-4 py-8 text-sm text-muted">
              No screens for this project. Run ingest to populate from a Figma export.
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
                  </tr>
                </thead>
                <tbody>
                  {screens.map((row) => (
                    <tr
                      key={row.id}
                      onClick={() => openScreen(row)}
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
                <div className="text-sm font-medium text-amber-700 dark:text-amber-400">
                  Clarification required — {flowGraph.unresolved_connections!.length} unresolved
                  connection(s) (not invented)
                </div>
                <ul className="max-h-40 overflow-auto space-y-1 text-xs text-muted">
                  {flowGraph.unresolved_connections!.slice(0, 40).map((u) => (
                    <li key={u.id} className="font-mono">
                      {u.flow_key}
                      {u.kind ? ` · ${u.kind}` : ''}
                      {u.locator_id ? ` · ${u.locator_id}` : ''}
                      {' — '}
                      {u.message || 'Missing source/destination screen'}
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
            <p className="text-xs text-muted">{flows.length} flow(s) · seeded from DFD map when available</p>
          </div>
          <Button variant="secondary" onClick={onSeed} disabled={!!busy}>
            {busy === 'seed' ? 'Seeding…' : 'Seed from DFD'}
          </Button>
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
