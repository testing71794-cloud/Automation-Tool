import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type DragEvent, type MouseEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, type FigmaFetchProgress } from '@/lib/api'
import { ClearModuleDataButton } from '@/components/ClearModuleDataButton'
import { AiActionButton } from '@/components/AiActionButton'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { AlertBanner, SectionCard } from '@/components/ui/card'
import { cn } from '@/lib/utils'

type DfdVersion = {
  id: number
  document_id: number
  version_no: number
  filename: string
  file_type: string
  size_bytes: number
  sha256: string
  sanitize_notes: string[]
  extraction_status: string
  extraction_method: string | null
  ai_model: string | null
  ai_tokens_in: number
  ai_tokens_out: number
  approval_status: string
  approved_by: string | null
  uploaded_by: string | null
  created_at: string | null
  extraction?: {
    starting_point?: string | null
    warnings?: string[]
    counts_by_type?: Record<string, number>
    figma_url?: string | null
    figma_file_key?: string | null
    figma_node_id?: string | null
    source_metadata?: Record<string, any>
    diagnostics?: Record<string, any>
  } | null
}

type DfdEdge = {
  id: number
  seq: number
  source_name: string
  target_name: string
  source_screen: string | null
  target_screen: string | null
  source_code?: string | null
  target_code?: string | null
  action: string | null
  direction: string | null
  label: string | null
  edge_type: string
  outcome: string
  condition?: string | null
  is_start: boolean
  status: string
  platform?: string
  connector_node_id?: string | null
  documentation_status?: string
  direction_resolution?: string | null
  semantic_resolution_status?: string
  is_automatic?: boolean
  evidence?: Record<string, any> | null
  action_locator?: { platform?: string; strategy?: string; value?: string; element_name?: string; provenance_status?: string } | null
  comparison: string | null
  comparison_detail?: Record<string, any>
  nav_flow_id: number | null
}

type DfdMapping = {
  id: number
  dfd_screen_name: string
  screen_id: number | null
  screen_name: string | null
  status: string
  match_rule: string | null
  candidates: { screen_id: number; name: string }[]
  is_pseudo: boolean
}

type VersionDetail = {
  version: DfdVersion
  diagnostics?: Record<string, any>
  source_metadata?: Record<string, any>
  raw_evidence?: Record<string, any>
  unresolved_executable_count?: number
  edges: DfdEdge[]
  mappings: DfdMapping[]
  figma_screens: { id: number; name: string; screen_code: string }[]
}

const ACCEPT = '.png,.jpg,.jpeg,.pdf,.svg,.drawio,.xml,.json'
const IMAGE_TYPES = new Set(['png', 'jpg', 'svg'])

const STATUS_TONE: Record<string, string> = {
  confirmed: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  approved: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  match: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  kb_rule_consistent: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  suggested: 'bg-blue-50 text-blue-700 border-blue-200',
  extracted: 'bg-blue-50 text-blue-700 border-blue-200',
  dfd_only: 'bg-blue-50 text-blue-700 border-blue-200',
  ambiguous: 'bg-amber-50 text-amber-800 border-amber-200',
  pending_mapping: 'bg-amber-50 text-amber-800 border-amber-200',
  unmapped: 'bg-amber-50 text-amber-800 border-amber-200',
  conflict: 'bg-red-50 text-red-700 border-red-200',
  unresolved_qa: 'bg-red-50 text-red-700 border-red-200',
  pending_qa: 'bg-amber-50 text-amber-800 border-amber-200',
  unresolved_direction: 'bg-red-50 text-red-700 border-red-200',
  unresolved_label: 'bg-red-50 text-red-700 border-red-200',
  ai_unavailable: 'bg-red-50 text-red-700 border-red-200',
  failed: 'bg-red-50 text-red-700 border-red-200',
}

function StatusBadge({ value }: { value: string | null | undefined }) {
  if (!value) return <span className="text-muted">—</span>
  return <Badge className={STATUS_TONE[value] || 'bg-slate-50 text-slate-700 border-slate-200'}>{value.replace(/_/g, ' ')}</Badge>
}

function fmtBytes(n: number) {
  return n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`
}

function DfdPreview({ version }: { version: DfdVersion }) {
  const boxRef = useRef<HTMLDivElement>(null)
  const [zoom, setZoom] = useState(1)
  const [pan, setPan] = useState({ x: 0, y: 0 })
  const [text, setText] = useState<string | null>(null)
  const drag = useRef<{ x: number; y: number } | null>(null)
  const url = api.dfdFileUrl(version.id)
  const isImage = IMAGE_TYPES.has(version.file_type)

  useEffect(() => {
    setZoom(1)
    setPan({ x: 0, y: 0 })
    setText(null)
    if (version.file_type === 'json' || version.file_type === 'drawio') {
      fetch(url, { credentials: 'include' })
        .then((r) => r.text())
        .then((t) => setText(t.length > 60000 ? `${t.slice(0, 60000)}\n… (truncated)` : t))
        .catch(() => setText('Unable to load file preview.'))
    }
  }, [version.id, version.file_type, url])

  const onDown = (e: MouseEvent) => {
    drag.current = { x: e.clientX - pan.x, y: e.clientY - pan.y }
  }
  const onMove = (e: MouseEvent) => {
    if (drag.current) setPan({ x: e.clientX - drag.current.x, y: e.clientY - drag.current.y })
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        {isImage && (
          <>
            <Button size="sm" variant="secondary" onClick={() => setZoom((z) => Math.min(6, z * 1.25))}>Zoom +</Button>
            <Button size="sm" variant="secondary" onClick={() => setZoom((z) => Math.max(0.2, z / 1.25))}>Zoom −</Button>
            <Button size="sm" variant="ghost" onClick={() => { setZoom(1); setPan({ x: 0, y: 0 }) }}>Reset</Button>
            <span className="text-muted tabular-nums">{Math.round(zoom * 100)}% · drag to pan</span>
          </>
        )}
        <Button size="sm" variant="secondary" onClick={() => boxRef.current?.requestFullscreen?.()}>Full Screen</Button>
        <a className="text-accent underline" href={url} target="_blank" rel="noreferrer noopener">Open in new tab</a>
      </div>
      <div
        ref={boxRef}
        className="relative h-[420px] overflow-hidden rounded-lg border border-border bg-slate-50 dark:bg-slate-900/40"
        onMouseDown={isImage ? onDown : undefined}
        onMouseMove={isImage ? onMove : undefined}
        onMouseUp={() => (drag.current = null)}
        onMouseLeave={() => (drag.current = null)}
        onWheel={isImage ? (e) => setZoom((z) => Math.min(6, Math.max(0.2, z * (e.deltaY < 0 ? 1.1 : 0.9)))) : undefined}
      >
        {isImage && (
          <img
            src={url}
            alt={`DFD ${version.filename}`}
            draggable={false}
            className={cn('absolute left-0 top-0 max-w-none select-none', 'cursor-grab')}
            style={{ transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`, transformOrigin: '0 0' }}
          />
        )}
        {version.file_type === 'pdf' && (
          <iframe title="DFD PDF preview" src={url} sandbox="" className="h-full w-full bg-white" />
        )}
        {text != null && <pre className="h-full overflow-auto p-3 text-[11px] leading-snug">{text}</pre>}
      </div>
    </div>
  )
}

function NavigationGraph({ edges, startName }: { edges: DfdEdge[]; startName?: string | null }) {
  const layout = useMemo(() => {
    const names: string[] = []
    edges.forEach((e) => [e.source_name, e.target_name].forEach((n) => !names.includes(n) && names.push(n)))
    const level = new Map<string, number>()
    const root = startName && names.includes(startName) ? startName : names[0]
    if (root) {
      level.set(root, 0)
      const queue = [root]
      while (queue.length) {
        const cur = queue.shift() as string
        edges.filter((e) => e.source_name === cur).forEach((e) => {
          if (!level.has(e.target_name)) {
            level.set(e.target_name, (level.get(cur) || 0) + 1)
            queue.push(e.target_name)
          }
        })
      }
    }
    const maxLevel = Math.max(0, ...Array.from(level.values()))
    names.forEach((n) => !level.has(n) && level.set(n, maxLevel + 1))
    const columns = new Map<number, string[]>()
    names.forEach((n) => columns.set(level.get(n) as number, [...(columns.get(level.get(n) as number) || []), n]))
    const pos = new Map<string, { x: number; y: number }>()
    columns.forEach((col, lv) => col.forEach((n, i) => pos.set(n, { x: 90 + lv * 190, y: 50 + i * 80 })))
    const width = 180 + (Math.max(...Array.from(columns.keys()), 0) + 1) * 190
    const height = 100 + Math.max(1, ...Array.from(columns.values()).map((c) => c.length)) * 80
    return { pos, width, height }
  }, [edges, startName])

  if (!edges.length) return <p className="text-xs text-muted">No navigation edges extracted yet.</p>
  const color = (e: DfdEdge) =>
    e.comparison === 'conflict' ? '#dc2626' : e.outcome === 'negative' ? '#d97706' : e.status === 'approved' ? '#059669' : '#2563eb'
  return (
    <div className="overflow-auto rounded-lg border border-border bg-white dark:bg-slate-950">
      <svg width={layout.width} height={layout.height} role="img" aria-label="DFD navigation graph">
        <defs>
          <marker id="dfd-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M 0 0 L 10 5 L 0 10 z" fill="#64748b" />
          </marker>
        </defs>
        {edges.map((e) => {
          const a = layout.pos.get(e.source_name)
          const b = layout.pos.get(e.target_name)
          if (!a || !b) return null
          if (e.source_name === e.target_name) {
            return (
              <path key={e.id} d={`M ${a.x + 40} ${a.y - 14} q 30 -40 0 -40 q -30 0 -20 26`} fill="none" stroke={color(e)}
                strokeDasharray={e.edge_type === 'alternative' ? '4 3' : undefined} markerEnd="url(#dfd-arrow)">
                <title>{`${e.source_name} → ${e.target_name}: ${e.label || ''}`}</title>
              </path>
            )
          }
          return (
            <line key={e.id} x1={a.x + 60} y1={a.y} x2={b.x - 62} y2={b.y} stroke={color(e)} strokeWidth={1.5}
              strokeDasharray={e.edge_type === 'alternative' ? '4 3' : undefined} markerEnd="url(#dfd-arrow)">
              <title>{`${e.source_name} → ${e.target_name}: ${e.label || ''} (${e.comparison || e.status})`}</title>
            </line>
          )
        })}
        {Array.from(layout.pos.entries()).map(([name, p]) => (
          <g key={name}>
            <rect x={p.x - 60} y={p.y - 18} width={120} height={36} rx={8}
              fill={name === startName ? '#ecfdf5' : '#f8fafc'} stroke={name === startName ? '#059669' : '#94a3b8'} />
            <text x={p.x} y={p.y + 4} fontSize={11} textAnchor="middle" fill="#0f172a">
              {name.length > 20 ? `${name.slice(0, 19)}…` : name}
            </text>
          </g>
        ))}
      </svg>
    </div>
  )
}

const PIPELINE_STAGE_LABELS: Record<string, string> = {
  validate: 'Validate',
  extract: 'Extract navigation',
  map: 'Map screens to Figma',
  compare: 'Compare with Figma',
  approve: 'Approve DFD',
  resolve: 'Resolve questions',
  regenerate: 'Re-validate impacted cases',
  ai_suggestions: 'AI suggestions',
  summary: 'Summary',
}

function PipelineSummary({ result, onOpen }: { result: any; onOpen: (path: string) => void }) {
  const bySource: Record<string, number> = result.auto_resolution?.by_source || {}
  const mapping: Record<string, number> = result.mapping || {}
  const ai = result.ai || {}
  const link = (label: string, path: string) => (
    <button type="button" className="text-accent underline" onClick={() => onOpen(path)}>{label}</button>
  )
  return (
    <div className="rounded-lg border border-border p-3 text-xs space-y-2" data-testid="dfd-pipeline-summary">
      <div className="font-semibold text-navy-950 dark:text-white">
        DFD auto-resolution summary — v{result.version_no} ({result.status === 'pending_approval' ? 'pending approval' : result.status})
      </div>
      {result.status === 'pending_approval' && (
        <AlertBanner tone="warning" message={result.message} />
      )}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
        <div>Edges extracted: <strong>{result.edges_extracted ?? 0}</strong></div>
        <div>
          Screens mapped: <strong>{(mapping.confirmed || 0) + (mapping.pseudo || 0)}</strong> · suggested {mapping.suggested || 0} ·{' '}
          ambiguous {mapping.ambiguous || 0} · unmapped {mapping.unmapped || 0}
        </div>
        <div>Conflicts: <strong>{result.comparison?.conflicts ?? 0}</strong> (QA questions with both evidences)</div>
        <div>New QA questions: <strong>{(result.comparison?.questions_created ?? 0) + (result.comparison?.questions_discovered ?? 0)}</strong></div>
      </div>
      <div>
        Auto-resolved: <strong>{result.auto_resolution?.resolved ?? 0}</strong>
        {Object.keys(bySource).length > 0 && ' — '}
        {Object.entries(bySource).map(([src, n], i) => (
          <span key={src}>
            {i > 0 && ', '}
            {link(`${src}: ${n}`, `/clarifications?status=approved&resolution_source=${encodeURIComponent(src)}`)}
          </span>
        ))}
        {result.auto_resolution?.note && <span className="text-muted"> — {result.auto_resolution.note}</span>}
      </div>
      <div>
        AI suggestions created: <strong>{ai.created ?? 0}</strong>
        {ai.cached_reused ? ` · ${ai.cached_reused} already had one` : ''}
        {ai.tokens_in || ai.tokens_out ? ` · tokens ${ai.tokens_in} in / ${ai.tokens_out} out` : ''}
        {ai.skipped_by_batch_limit ? ` · ${ai.skipped_by_batch_limit} deferred (batch limit — run AI Suggestions on QA Clarifications)` : ''}
        {ai.status && ai.status !== 'ok' && <span className="text-muted"> · {ai.status}{ai.reason ? `: ${ai.reason}` : ai.message ? `: ${ai.message}` : ''}</span>}
        {' · '}{link('AI suggestions — need QA approval', '/clarifications?status=open&ai=pending')}
      </div>
      <div>
        Still open: <strong>{result.open_remaining ?? 0}</strong> · needing manual QA: <strong>{result.needs_manual_qa ?? 0}</strong>{' '}
        · {link('Open questions', '/clarifications?status=open')}
      </div>
      {result.regeneration && (
        <div className="text-muted">
          Impacted cases re-validated: {result.regeneration.corrected_case_ids?.length || 0} corrected (IDs kept),{' '}
          {result.regeneration.requires_reapproval_case_ids?.length || 0} sent to re-approval, {result.regeneration.scripts_regenerated || 0} script(s) regenerated.
        </div>
      )}
    </div>
  )
}

function DfdAutoResolvePanel({
  version,
  canApprove,
  canSuggest,
  approveOnUpload,
  setApproveOnUpload,
  requestAi,
  setRequestAi,
  job,
  setJob,
  onDone,
}: {
  version: DfdVersion | null
  canApprove: boolean
  canSuggest: boolean
  approveOnUpload: boolean
  setApproveOnUpload: (v: boolean) => void
  requestAi: boolean
  setRequestAi: (v: boolean) => void
  job: any | null
  setJob: (j: any | null) => void
  onDone: () => void
}) {
  const navigate = useNavigate()
  const [error, setError] = useState<string | null>(null)
  const running = job?.status === 'running'

  useEffect(() => {
    if (!job || job.status !== 'running') return
    const t = setTimeout(async () => {
      try {
        const next = await api.dfdPipelineJob(job.job_id)
        setJob(next)
        if (next.status !== 'running') onDone()
      } catch (e) {
        setError(String((e as Error).message || e))
      }
    }, 1000)
    return () => clearTimeout(t)
  }, [job, setJob, onDone])

  const start = async (approve: boolean) => {
    if (!version) return
    setError(null)
    try {
      const r = await api.dfdAutoResolve(version.id, { approve, request_ai: requestAi })
      setJob(r.job)
    } catch (e) {
      setError(String((e as Error).message || e))
    }
  }

  const cancel = async () => {
    try {
      setJob(await api.dfdPipelineCancel(job.job_id))
    } catch (e) {
      setError(String((e as Error).message || e))
    }
  }

  const done = new Set<string>((job?.log || []).map((l: any) => l.stage))
  const approved = version?.approval_status === 'approved'
  return (
    <div className="rounded-lg border border-accent/30 bg-blue-50/30 dark:bg-blue-950/10 p-3 space-y-2" data-testid="dfd-auto-resolve">
      <div className="text-xs font-semibold text-navy-950 dark:text-white">Automatic navigation-question resolution</div>
      <p className="text-[11px] text-muted">
        Every upload/replace runs: validate → extract → map screens to Figma → compare (conflicts become QA questions) → resolve
        questions from the DFD <strong>only if it is approved</strong> → Cursor AI suggestions for what is still open (never auto-approved).
      </p>
      <div className="flex flex-wrap items-center gap-3 text-xs">
        {canApprove ? (
          <label className="flex items-center gap-1.5" data-testid="dfd-approve-on-upload">
            <input type="checkbox" checked={approveOnUpload} onChange={(e) => setApproveOnUpload(e.target.checked)} />
            Approve this DFD as the navigation source (on upload)
          </label>
        ) : (
          <span className="text-muted">Only a QA Lead / Administrator can approve a DFD as the navigation source.</span>
        )}
        <label className="flex items-center gap-1.5" title={canSuggest ? undefined : 'Requires the ai:suggest permission'}>
          <input type="checkbox" checked={requestAi && canSuggest} disabled={!canSuggest} onChange={(e) => setRequestAi(e.target.checked)} />
          Request Cursor AI suggestions for remaining questions
        </label>
      </div>
      {version && (
        <div className="flex flex-wrap items-center gap-2">
          {canApprove && !approved && (
            <Button size="sm" variant="accent" disabled={running || version.extraction_status === 'failed'}
              onClick={() => start(true)} data-testid="dfd-approve-and-resolve">
              Approve &amp; Resolve Questions
            </Button>
          )}
          <Button size="sm" variant="secondary" disabled={running} onClick={() => start(false)}>
            {approved ? 'Re-run Auto-Resolution' : 'Run Pipeline (no approval)'}
          </Button>
          {running && (
            <Button size="sm" variant="ghost" onClick={cancel} disabled={job?.cancel_requested}>
              {job?.cancel_requested ? 'Cancelling…' : 'Cancel'}
            </Button>
          )}
        </div>
      )}
      {job && (
        <div className="space-y-1 text-xs" data-testid="dfd-pipeline-progress">
          <div className="flex flex-wrap gap-1.5">
            {(job.stages || []).map((s: string) => (
              <span key={s} className={cn('rounded px-1.5 py-0.5 border',
                job.stage === s && running ? 'border-accent text-accent' : done.has(s) ? 'border-emerald-300 text-emerald-700' : 'border-border text-muted')}>
                {PIPELINE_STAGE_LABELS[s] || s}
              </span>
            ))}
          </div>
          <div className={cn(job.status === 'failed' ? 'text-red-600' : 'text-muted')}>
            {running ? `Running: ${job.message}` : `${job.status}: ${job.message}`}
          </div>
        </div>
      )}
      {error && <AlertBanner tone="error" message={error} />}
      {job?.result && <PipelineSummary result={job.result} onOpen={(p) => navigate(p)} />}
    </div>
  )
}

export function DfdNavigationSection({ highlight = false }: { highlight?: boolean }) {
  const navigate = useNavigate()
  const fileRef = useRef<HTMLInputElement>(null)
  const sectionRef = useRef<HTMLDivElement>(null)
  const [state, setState] = useState<any | null>(null)
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [detail, setDetail] = useState<VersionDetail | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [dragOver, setDragOver] = useState(false)
  const [showPreview, setShowPreview] = useState(false)
  const [showHistory, setShowHistory] = useState(false)
  const [acceptSuggested, setAcceptSuggested] = useState(false)
  const [view, setView] = useState<'table' | 'graph'>('table')
  const [filters, setFilters] = useState({ edge_type: '', comparison: '', status: '', screen: '' })
  const [mapPick, setMapPick] = useState<Record<number, string>>({})
  const [compare, setCompare] = useState<any | null>(null)
  const [approveOnUpload, setApproveOnUpload] = useState(false)
  const [requestAi, setRequestAi] = useState(true)
  const [job, setJob] = useState<any | null>(null)
  const [dfdFigmaUrl, setDfdFigmaUrl] = useState('')
  const [expandedEdgeId, setExpandedEdgeId] = useState<number | null>(null)
  const [dfdProgress, setDfdProgress] = useState<(FigmaFetchProgress & { eta_seconds?: number | null }) | null>(null)
  const dfdPollRef = useRef<ReturnType<typeof setInterval> | null>(null)

  const stopDfdPoll = useCallback(() => {
    if (dfdPollRef.current !== null) {
      clearInterval(dfdPollRef.current)
      dfdPollRef.current = null
    }
  }, [])

  useEffect(() => () => stopDfdPoll(), [stopDfdPoll])

  const versions: DfdVersion[] = useMemo(
    () => (state?.documents || []).flatMap((d: any) => d.versions as DfdVersion[]),
    [state],
  )
  const selected = versions.find((v) => v.id === selectedId) || null

  const loadState = useCallback(async () => {
    try {
      const s = await api.dfdState()
      setState(s)
      const savedUrl = s?.dfd_source?.figma_url
      if (savedUrl) setDfdFigmaUrl((cur) => cur || String(savedUrl))
      const all: DfdVersion[] = (s.documents || []).flatMap((d: any) => d.versions)
      setSelectedId((cur) => (cur && all.some((v) => v.id === cur) ? cur : all[0]?.id ?? null))
    } catch (e) {
      setError(String((e as Error).message || e))
    }
  }, [])

  const loadDetail = useCallback(async () => {
    if (!selectedId) return setDetail(null)
    try {
      setDetail(await api.dfdVersion(selectedId, filters))
    } catch (e) {
      setError(String((e as Error).message || e))
    }
  }, [selectedId, filters])

  useEffect(() => {
    loadState()
  }, [loadState])
  useEffect(() => {
    loadDetail()
  }, [loadDetail])
  useEffect(() => {
    if (highlight) sectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [highlight])

  const run = async (key: string, fn: () => Promise<any>, describe: (r: any) => string) => {
    setBusy(key)
    setError(null)
    setMessage(null)
    try {
      const r = await fn()
      setMessage(describe(r))
      await loadState()
      await loadDetail()
      return r
    } catch (e) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(null)
    }
  }

  const upload = (file: File | undefined) => {
    if (!file) return
    run('upload', () => api.dfdUpload(file, undefined, { approve_as_source: approveOnUpload, request_ai: requestAi }), (r) => {
      setSelectedId(r.version.id)
      if (r.pipeline?.job) setJob(r.pipeline.job)
      return `${r.message} Automatic navigation resolution started${approveOnUpload ? ' (approved as navigation source)' : ' (pending approval — nothing will be resolved until approved)'}.`
    })
  }

  const fetchDfdFromUrl = async () => {
    if (busy) return
    const url = dfdFigmaUrl.trim()
    if (!url) {
      setError('Paste a Figma DFD file or node URL before fetching.')
      return
    }
    setBusy('fetch-url')
    setError(null)
    setMessage(null)
    stopDfdPoll()
    const startedAt = Date.now()
    setDfdProgress({
      project_id: 0,
      status: 'running',
      stage: 'validating',
      label: 'Validating Figma DFD URL & universal token…',
      detail: null,
      percent: 10,
      file_key: null,
      scope_node_id: null,
      bytes_received: 0,
      elapsed_ms: 0,
      eta_seconds: null,
      updated_at: null,
    })
    dfdPollRef.current = setInterval(async () => {
      try {
        const snap = await api.dfdFetchProgress()
        if (snap && snap.status !== 'idle') {
          setDfdProgress(snap)
        } else {
          setDfdProgress((prev) =>
            prev ? { ...prev, elapsed_ms: Date.now() - startedAt } : prev,
          )
        }
      } catch {
        // Non-fatal while primary fetch request is active
      }
    }, 600)

    try {
      const r = await api.dfdFetchUrl({
        figma_url: url,
        approve_as_source: approveOnUpload,
        request_ai: requestAi,
      })
      stopDfdPoll()
      const finalSnap = await api.dfdFetchProgress().catch(() => null)
      setDfdProgress(
        finalSnap && finalSnap.status === 'completed'
          ? finalSnap
          : {
              project_id: r.version?.project_id ?? 0,
              status: 'completed',
              stage: 'completed',
              label: r.message || 'DFD persisted to database',
              detail: null,
              percent: 100,
              file_key: r.file_key ?? null,
              scope_node_id: r.node_id ?? null,
              bytes_received: null,
              elapsed_ms: Date.now() - startedAt,
              eta_seconds: 0,
              updated_at: new Date().toISOString(),
            },
      )
      setSelectedId(r.version.id)
      if (r.pipeline?.job) setJob(r.pipeline.job)
      setMessage(
        `${r.message} Automatic navigation resolution started${approveOnUpload ? ' (approved as navigation source)' : ' (pending approval — nothing will be resolved until approved)'}.`,
      )
      await loadState()
      await loadDetail()
    } catch (e: unknown) {
      stopDfdPoll()
      const errMsg = String((e as Error)?.message || e)
      const failSnap = await api.dfdFetchProgress().catch(() => null)
      setDfdProgress(
        failSnap && failSnap.status === 'failed'
          ? failSnap
          : {
              project_id: 0,
              status: 'failed',
              stage: 'failed',
              label: 'DFD fetch failed',
              detail: errMsg,
              percent: 0,
              file_key: null,
              scope_node_id: null,
              bytes_received: null,
              elapsed_ms: Date.now() - startedAt,
              eta_seconds: null,
              updated_at: new Date().toISOString(),
            },
      )
      setError(errMsg)
    } finally {
      setBusy(null)
    }
  }

  const onPipelineDone = useCallback(() => {
    loadState()
    loadDetail()
  }, [loadState, loadDetail])

  const onDrop = (e: DragEvent) => {
    e.preventDefault()
    setDragOver(false)
    upload(e.dataTransfer.files?.[0])
  }

  const v = selected
  const pendingMappings = (detail?.mappings || []).filter((m) => ['ambiguous', 'unmapped'].includes(m.status)).length
  const suggestedMappings = (detail?.mappings || []).filter((m) => m.status === 'suggested').length
  const unresolvedExecCount = detail?.unresolved_executable_count ?? 0
  const diag = detail?.diagnostics || detail?.version?.extraction?.diagnostics || state?.dfd_source?.diagnostics || null
  const srcMeta = detail?.source_metadata || detail?.version?.extraction?.source_metadata || state?.dfd_source || null
  const mappedAppCount = (detail?.mappings || []).filter((m) => !m.is_pseudo && ['confirmed', 'suggested'].includes(m.status)).length
  const conflictCount = (detail?.edges || []).filter((e) => e.comparison === 'conflict').length
  const limits = state?.limits

  return (
    <div ref={sectionRef} id="dfd-navigation">
      <SectionCard
        className={cn(highlight && 'ring-2 ring-accent/40')}
        title="DFD & Navigation — Flow Diagrams"
        subtitle={
          <>
            Independent Figma DFD URL input (Flow Diagrams node) or file upload (SVG/draw.io/JSON/PNG/JPG).
            Fetches vector path geometry and extracts directed transitions, platform branches, solid/dashed status &amp; Gaps &amp; Questions.
            Resolution priority: Figma → approved DFD → requirements → QA answers → KB rules → AI suggestions (QA approval).
          </>
        }
        actions={
          <>
            <input ref={fileRef} type="file" accept={ACCEPT} className="hidden" onChange={(e) => { upload(e.target.files?.[0]); e.target.value = '' }} />
            <Button size="sm" variant="accent" disabled={!!busy} onClick={() => fileRef.current?.click()}>
              {busy === 'upload' ? 'Uploading…' : versions.length ? 'Replace DFD' : 'Upload DFD'}
            </Button>
            {versions.length > 0 && (
              <Button size="sm" variant="secondary" disabled={!!busy} onClick={() => fileRef.current?.click()}>Upload DFD</Button>
            )}
            <Button size="sm" variant="secondary" disabled={!v} onClick={() => setShowPreview((s) => !s)}>Preview DFD</Button>
            <Button size="sm" variant="secondary" disabled={!versions.length} onClick={() => setShowHistory((s) => !s)}>
              View Version History
            </Button>
            <ClearModuleDataButton module="dfd" />
          </>
        }
      >
        <div className="space-y-4">
          {error && <AlertBanner tone="error" message={error} />}
          {message && <AlertBanner tone="success" message={message} />}
          <div className="space-y-2 rounded-lg border border-border bg-slate-50/70 px-3 py-2.5 dark:bg-slate-900/30">
            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted">
              <span className="font-medium text-navy-900 dark:text-slate-200">Figma DFD URL — Flow Diagrams</span>
              {srcMeta?.figma_file_key ? (
                <span className="font-mono">
                  file {srcMeta.figma_file_key}
                  {srcMeta.page_name ? ` · page "${srcMeta.page_name}"` : ''}
                  {srcMeta.figma_node_id ? ` · node ${srcMeta.figma_node_id}` : ''}
                  {srcMeta.node_name ? ` (${srcMeta.node_name})` : ''}
                  {srcMeta.figma_version ? ` · rev ${String(srcMeta.figma_version).slice(0, 12)}` : ''}
                </span>
              ) : null}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Input
                aria-label="DFD Figma URL"
                value={dfdFigmaUrl}
                onChange={(e) => setDfdFigmaUrl(e.target.value)}
                placeholder="Paste Figma DFD URL (e.g. Flow Diagrams node-id=28328-57)…"
                className="h-8 min-w-[260px] flex-1 text-xs font-mono"
                disabled={!!busy}
              />
              <Button
                size="sm"
                variant="accent"
                disabled={!!busy || dfdProgress?.status === 'running' || !dfdFigmaUrl.trim()}
                onClick={fetchDfdFromUrl}
              >
                {busy === 'fetch-url' ? 'Fetching DFD…' : 'Fetch DFD'}
              </Button>
            </div>
          </div>
          {dfdProgress && dfdProgress.status !== 'idle' && (
            <div
              className="rounded-lg border border-border bg-slate-50 px-4 py-3 text-xs space-y-2 dark:bg-slate-900/40"
              data-testid="dfd-fetch-progress"
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={dfdProgress.percent}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 font-medium text-navy-900 dark:text-slate-100">
                  <span
                    className={cn(
                      'inline-block h-2 w-2 rounded-full',
                      dfdProgress.status === 'running'
                        ? 'animate-pulse bg-accent'
                        : dfdProgress.status === 'completed'
                          ? 'bg-pass'
                          : 'bg-fail',
                    )}
                  />
                  <span>{dfdProgress.label}</span>
                  {dfdProgress.scope_node_id ? (
                    <span className="rounded bg-white px-1.5 py-0.5 font-mono text-[11px] text-muted border border-border dark:bg-slate-800">
                      node {dfdProgress.scope_node_id}
                    </span>
                  ) : null}
                </div>
                <div className="flex items-center gap-3 font-mono text-[11px] text-muted">
                  {typeof dfdProgress.bytes_received === 'number' && dfdProgress.bytes_received > 0 ? (
                    <span>
                      {dfdProgress.bytes_received >= 1024 * 1024
                        ? `${(dfdProgress.bytes_received / (1024 * 1024)).toFixed(1)} MB`
                        : `${Math.max(1, Math.round(dfdProgress.bytes_received / 1024))} KB`}
                    </span>
                  ) : null}
                  <span>{(dfdProgress.elapsed_ms / 1000).toFixed(1)}s</span>
                  {dfdProgress.status === 'running' && typeof dfdProgress.eta_seconds === 'number' ? (
                    <span>ETA ~{dfdProgress.eta_seconds}s</span>
                  ) : null}
                  <span className="font-semibold text-navy-900 dark:text-slate-100">{dfdProgress.percent}%</span>
                  {dfdProgress.status !== 'running' ? (
                    <button
                      type="button"
                      className="text-muted hover:text-navy-900 underline"
                      onClick={() => setDfdProgress(null)}
                    >
                      Dismiss
                    </button>
                  ) : null}
                </div>
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
                <div
                  className={cn(
                    'h-full rounded-full transition-all duration-300',
                    dfdProgress.status === 'completed'
                      ? 'bg-pass'
                      : dfdProgress.status === 'failed'
                        ? 'bg-fail'
                        : 'bg-accent',
                  )}
                  style={{ width: `${Math.max(0, Math.min(100, dfdProgress.percent))}%` }}
                />
              </div>
              {dfdProgress.detail && (
                <div className={cn('text-[11px]', dfdProgress.status === 'failed' ? 'text-fail' : 'text-muted')}>
                  {dfdProgress.detail}
                </div>
              )}
            </div>
          )}
          <div
            onDragOver={(e) => { e.preventDefault(); setDragOver(true) }}
            onDragLeave={() => setDragOver(false)}
            onDrop={onDrop}
            className={cn(
              'rounded-lg border-2 border-dashed px-4 py-3 text-xs text-muted text-center transition-colors',
              dragOver ? 'border-accent bg-blue-50/60' : 'border-border',
            )}
          >
            Drag &amp; drop a DFD file here — PNG, JPG/JPEG, PDF, SVG, Draw.io (.drawio/.xml) or JSON · max{' '}
            {limits?.max_upload_mb ?? 20} MB · SVG scripts/handlers/external refs are stripped, XML DOCTYPE/entities rejected.
          </div>

          {v ? (
            <div className="flex flex-wrap items-center gap-3 text-xs">
              <span className="font-semibold text-navy-950 dark:text-white">
                v{v.version_no} · {v.filename}
              </span>
              <span className="text-muted">{v.file_type.toUpperCase()} · {fmtBytes(v.size_bytes)} · SHA-256 {v.sha256.slice(0, 12)}…</span>
              <StatusBadge value={v.extraction_status} />
              <StatusBadge value={v.approval_status} />
              {v.extraction_method && <span className="text-muted">method: {v.extraction_method}</span>}
              <span className="text-muted tabular-nums">AI tokens: {v.ai_tokens_in} in / {v.ai_tokens_out} out</span>
              {state?.ai && !state.ai.available && (
                <span title={state.ai.reason}><Badge className="bg-amber-50 text-amber-800 border-amber-200">AI not available</Badge></span>
              )}
            </div>
          ) : (
            <p className="text-xs text-muted">No DFD uploaded for this project yet.</p>
          )}
          {v && v.sanitize_notes.length > 0 && (
            <AlertBanner tone="warning" title="Sanitized on upload" message={v.sanitize_notes.join(' · ')} />
          )}

          {showHistory && (
            <div className="overflow-x-auto rounded-lg border border-border">
              <table className="w-full text-xs">
                <thead className="bg-slate-50 dark:bg-slate-900/40 text-left">
                  <tr>{['Version', 'File', 'Uploaded', 'By', 'Extraction', 'Approval', ''].map((h) => <th key={h} className="px-3 py-2">{h}</th>)}</tr>
                </thead>
                <tbody>
                  {versions.map((row) => (
                    <tr key={row.id} className={cn('border-t border-border', row.id === selectedId && 'bg-blue-50/50 dark:bg-blue-950/20')}>
                      <td className="px-3 py-1.5">v{row.version_no}</td>
                      <td className="px-3 py-1.5">{row.filename}</td>
                      <td className="px-3 py-1.5">{row.created_at?.slice(0, 19).replace('T', ' ')}</td>
                      <td className="px-3 py-1.5">{row.uploaded_by}</td>
                      <td className="px-3 py-1.5"><StatusBadge value={row.extraction_status} /></td>
                      <td className="px-3 py-1.5"><StatusBadge value={row.approval_status} /></td>
                      <td className="px-3 py-1.5">
                        <Button size="sm" variant="ghost" onClick={() => setSelectedId(row.id)}>Select</Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <DfdAutoResolvePanel
            version={v}
            canApprove={!!state?.can_approve}
            canSuggest={state?.can_suggest !== false}
            approveOnUpload={approveOnUpload}
            setApproveOnUpload={setApproveOnUpload}
            requestAi={requestAi}
            setRequestAi={setRequestAi}
            job={job}
            setJob={setJob}
            onDone={onPipelineDone}
          />

          {showPreview && v && <DfdPreview version={v} />}

          {v && (
            <div className="flex flex-wrap items-center gap-2">
              <Button size="sm" variant="secondary" disabled={!!busy}
                title="Pre-extraction plan: method, cache hits, AI need (no AI call)"
                onClick={() => run('analyse', () => api.dfdAction(v.id, 'analyse'), (r) => r.message)}>
                {busy === 'analyse' ? 'Analysing…' : 'Analyse DFD'}
              </Button>
              {['png', 'jpg', 'jpeg', 'pdf'].includes(String(v.file_type).toLowerCase()) && (
                <AiActionButton module="dfd_analysis" action="analyse_dfd" label="Analyse with AI" body={{ version_id: v.id }} onChanged={loadState} />
              )}
              <Button size="sm" variant="secondary" disabled={!!busy || v.approval_status === 'approved'}
                onClick={() => run('extract', () => api.dfdAction(v.id, 'extract'), (r) =>
                  r.status === 'extracted'
                    ? `Extracted ${r.edges} navigation edge(s) across ${r.screens} DFD screen(s) — status "extracted" until approved.`
                    : r.message || `Extraction ${r.status}`)}>
                {busy === 'extract' ? 'Extracting…' : 'Extract Navigation'}
              </Button>
              <Button size="sm" variant="secondary" disabled={!!busy || v.extraction_status !== 'extracted'}
                onClick={() => run('compare', () => api.dfdAction(v.id, 'compare'), (r) => {
                  setCompare(r)
                  return `Compared with Figma: ${Object.entries(r.counts || {}).map(([k, n]) => `${k.replace(/_/g, ' ')} ${n}`).join(' · ')}; ${r.questions_created} new QA question(s).`
                })}>
                {busy === 'compare' ? 'Comparing…' : 'Compare with Figma'}
              </Button>
              <Button size="sm" variant="secondary" disabled={!!busy}
                onClick={() => run('resolve', () => api.dfdResolveQuestions(), (r) =>
                  `Auto-resolved ${r.resolved} question(s) (${Object.entries(r.by_source || {}).map(([k, n]) => `${k}: ${n}`).join(', ') || 'none'}); ${r.open_remaining} still open · AI tokens 0.`)}>
                {busy === 'resolve' ? 'Resolving…' : 'Resolve Navigation Questions'}
              </Button>
              <label className="flex items-center gap-1.5 text-xs text-muted">
                <input type="checkbox" checked={acceptSuggested} onChange={(e) => setAcceptSuggested(e.target.checked)} />
                accept {suggestedMappings} suggested mapping(s)
              </label>
              <Button size="sm" variant="accent"
                disabled={!!busy || v.extraction_status !== 'extracted' || v.approval_status === 'approved' || unresolvedExecCount > 0}
                title={unresolvedExecCount > 0 ? 'Resolve unresolved arrow directions or action labels via QA before approving' : undefined}
                onClick={() => run('approve', () => api.dfdApprove(v.id, acceptSuggested), (r) => r.message)}>
                {busy === 'approve' ? 'Approving…' : 'Approve Navigation'}
              </Button>
              <a className={cn('text-xs text-accent underline', v.extraction_status !== 'extracted' && 'pointer-events-none opacity-50')}
                href={api.dfdExportUrl(v.id, 'csv')}>Download Navigation Mapping (CSV)</a>
              <a className={cn('text-xs text-accent underline', v.extraction_status !== 'extracted' && 'pointer-events-none opacity-50')}
                href={api.dfdExportUrl(v.id, 'json')}>JSON</a>
            </div>
          )}

          {unresolvedExecCount > 0 && (
            <AlertBanner
              tone="warning"
              title="Validation required before approval"
              message={`${unresolvedExecCount} extracted transition(s) still have unresolved direction or missing action labels. Fetching completed, but navigation cannot be approved until resolved via QA.`}
              action={<Button size="sm" variant="secondary" onClick={() => navigate('/clarifications?status=open')}>Open QA Clarifications</Button>}
            />
          )}

          {diag && (diag.connectors_found > 0 || diag.screen_boxes_found > 0) && (
            <div className="grid grid-cols-2 gap-2 rounded-lg border border-border bg-slate-50/60 p-3 text-xs sm:grid-cols-4 lg:grid-cols-6 dark:bg-slate-900/30" data-testid="dfd-diagnostics-panel">
              <div><div className="text-[11px] text-muted">Screen boxes</div><div className="font-semibold">{diag.screen_boxes_found ?? 0}</div></div>
              <div><div className="text-[11px] text-muted">Mapped app screens</div><div className="font-semibold">{mappedAppCount}</div></div>
              <div><div className="text-[11px] text-muted">Connectors found</div><div className="font-semibold">{diag.connectors_found ?? 0}</div></div>
              <div><div className="text-[11px] text-muted">Resolved directed</div><div className="font-semibold text-pass">{diag.resolved_transitions ?? 0}</div></div>
              <div><div className="text-[11px] text-muted">Unresolved dir / lbl</div><div className="font-semibold">{(diag.unresolved_directions ?? 0)} / {(diag.unresolved_labels ?? 0)}</div></div>
              <div><div className="text-[11px] text-muted">Platform / Cond.</div><div className="font-semibold">{diag.platform_branches ?? 0} / {diag.conditional_branches ?? 0}</div></div>
              <div><div className="text-[11px] text-muted">Solid / Dashed</div><div className="font-semibold">{diag.documented_transitions ?? 0} / {diag.inferred_transitions ?? 0}</div></div>
              <div><div className="text-[11px] text-muted">QA / Conflicts</div><div className="font-semibold">{state?.dfd_source?.qa_summary?.extracted ?? 0} / {conflictCount}</div></div>
            </div>
          )}

          {compare && (compare.questions_created > 0 || (compare.counts?.conflict || 0) > 0) && (
            <AlertBanner
              tone="warning"
              message={`${compare.counts?.conflict || 0} conflict(s) and ${pendingMappings} unconfirmed screen mapping(s) need QA — never assumed.`}
              action={<Button size="sm" variant="secondary" onClick={() => navigate('/clarifications?status=open')}>Open QA Clarifications</Button>}
            />
          )}

          {detail && detail.mappings.length > 0 && (
            <div className="space-y-2">
              <div className="text-xs font-semibold text-navy-950 dark:text-white">
                Screen mapping (DFD → Figma) · {pendingMappings} need QA · {suggestedMappings} suggested
              </div>
              <div className="overflow-x-auto rounded-lg border border-border">
                <table className="w-full text-xs">
                  <thead className="bg-slate-50 dark:bg-slate-900/40 text-left">
                    <tr>{['DFD screen', 'Figma screen', 'Status', 'Rule', 'Confirm'].map((h) => <th key={h} className="px-3 py-2">{h}</th>)}</tr>
                  </thead>
                  <tbody>
                    {detail.mappings.map((m) => (
                      <tr key={m.id} className="border-t border-border">
                        <td className="px-3 py-1.5">{m.dfd_screen_name}</td>
                        <td className="px-3 py-1.5">{m.screen_name || (m.is_pseudo ? 'start marker' : '—')}</td>
                        <td className="px-3 py-1.5"><StatusBadge value={m.status} /></td>
                        <td className="px-3 py-1.5 text-muted">{m.match_rule}</td>
                        <td className="px-3 py-1.5">
                          {m.status !== 'pseudo' && (
                            <div className="flex items-center gap-1.5">
                              <select
                                className="h-7 rounded border border-border bg-surface px-1 text-xs"
                                value={mapPick[m.id] ?? (m.screen_id ? String(m.screen_id) : '')}
                                onChange={(e) => setMapPick((p) => ({ ...p, [m.id]: e.target.value }))}
                              >
                                <option value="">Select Figma screen…</option>
                                {m.candidates.length > 0 && (
                                  <optgroup label="Candidates">
                                    {m.candidates.map((c) => <option key={`c${c.screen_id}`} value={c.screen_id}>{c.name}</option>)}
                                  </optgroup>
                                )}
                                <optgroup label="All Figma screens">
                                  {detail.figma_screens.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
                                </optgroup>
                                <option value="not_a_screen">Not a screen (start marker)</option>
                              </select>
                              <Button size="sm" variant="ghost" disabled={!!busy || !(mapPick[m.id] ?? (m.screen_id ? String(m.screen_id) : ''))}
                                onClick={() => {
                                  const pick = mapPick[m.id] ?? String(m.screen_id ?? '')
                                  run('map', () => api.dfdConfirmMapping(m.id, pick === 'not_a_screen' ? { not_a_screen: true } : { screen_id: Number(pick) }),
                                    () => `Mapping for "${m.dfd_screen_name}" confirmed by QA.`)
                                }}>
                                Confirm
                              </Button>
                            </div>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {detail && (
            <div className="space-y-2">
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="font-semibold text-navy-950 dark:text-white">Extracted navigation ({detail.edges.length})</span>
                {detail.version.extraction?.starting_point && (
                  <Badge className="bg-emerald-50 text-emerald-700 border-emerald-200">Start: {detail.version.extraction.starting_point}</Badge>
                )}
                <Button size="sm" variant={view === 'table' ? 'secondary' : 'ghost'} onClick={() => setView('table')}>Table</Button>
                <Button size="sm" variant={view === 'graph' ? 'secondary' : 'ghost'} onClick={() => setView('graph')}>Graph</Button>
                {(['edge_type', 'comparison', 'status'] as const).map((k) => (
                  <select key={k} className="h-7 rounded border border-border bg-surface px-1 text-xs" value={filters[k]}
                    onChange={(e) => setFilters((f) => ({ ...f, [k]: e.target.value }))} aria-label={`Filter ${k}`}>
                    <option value="">{k.replace('_', ' ')}: all</option>
                    {(k === 'edge_type'
                      ? ['navigation', 'conditional', 'alternative', 'error', 'auto_transition']
                      : k === 'comparison'
                        ? ['match', 'kb_rule_consistent', 'dfd_only', 'conflict', 'unmapped', 'resolved_dfd', 'resolved_figma']
                        : ['extracted', 'approved', 'pending_mapping', 'conflict']
                    ).map((o) => <option key={o} value={o}>{o.replace(/_/g, ' ')}</option>)}
                  </select>
                ))}
                <Input className="h-7 w-40 text-xs" placeholder="Filter screen…" value={filters.screen}
                  onChange={(e) => setFilters((f) => ({ ...f, screen: e.target.value }))} />
              </div>
              {(detail.version.extraction?.warnings || []).length > 0 && (
                <AlertBanner tone="warning" title="Extraction warnings" message={(detail.version.extraction?.warnings || []).join(' · ')} />
              )}
              {view === 'graph' ? (
                <NavigationGraph edges={detail.edges} startName={detail.version.extraction?.starting_point} />
              ) : (
                <div className="overflow-x-auto rounded-lg border border-border max-h-[460px]">
                  <table className="w-full text-xs">
                    <thead className="bg-slate-50 dark:bg-slate-900/40 text-left sticky top-0">
                      <tr>{['#', 'Source (DFD → App)', 'Action / Gesture', 'Destination (DFD → App)', 'Platform', 'Doc', 'Resolution', 'Figma cmp', 'Evidence'].map((h) => <th key={h} className="px-3 py-2">{h}</th>)}</tr>
                    </thead>
                    <tbody>
                      {detail.edges.map((e) => {
                        const isOpen = expandedEdgeId === e.id
                        return (
                          <Fragment key={e.id}>
                            <tr className="border-t border-border hover:bg-slate-50/60 dark:hover:bg-slate-900/20">
                              <td className="px-3 py-1.5 tabular-nums">{e.seq}{e.is_start && ' ★'}</td>
                              <td className="px-3 py-1.5">
                                <div>{e.source_name}</div>
                                {e.source_screen && <div className="text-[11px] text-muted">→ {e.source_screen}</div>}
                              </td>
                              <td className="px-3 py-1.5">
                                <div className="font-medium">{e.label || <span className="text-fail italic">missing label</span>}</div>
                                <div className="text-[11px] text-muted">{[e.action, e.direction, e.condition].filter(Boolean).join(' · ') || '—'}</div>
                              </td>
                              <td className="px-3 py-1.5">
                                <div>{e.target_name}</div>
                                {e.target_screen && <div className="text-[11px] text-muted">→ {e.target_screen}</div>}
                              </td>
                              <td className="px-3 py-1.5 uppercase text-[11px]">{e.platform || 'unknown'}</td>
                              <td className="px-3 py-1.5"><Badge className={e.documentation_status === 'inferred' ? 'bg-amber-50 text-amber-800 border-amber-200' : 'bg-slate-100 text-slate-700 border-slate-200'}>{e.documentation_status || 'documented'}</Badge></td>
                              <td className="px-3 py-1.5"><StatusBadge value={e.semantic_resolution_status || e.status} /></td>
                              <td className="px-3 py-1.5"><StatusBadge value={e.comparison} /></td>
                              <td className="px-3 py-1.5">
                                <Button size="sm" variant="ghost" onClick={() => setExpandedEdgeId(isOpen ? null : e.id)}>
                                  {isOpen ? 'Hide' : 'Inspect'}
                                </Button>
                              </td>
                            </tr>
                            {isOpen && (
                              <tr className="bg-slate-50/80 dark:bg-slate-900/50 border-t border-border">
                                <td colSpan={9} className="px-4 py-2.5 text-[11px] space-y-1 font-mono">
                                  <div>
                                    connector: {e.connector_node_id || '—'} ({e.evidence?.connector_name || '—'}) · dir_mode: {e.direction_resolution || '—'} · label_src: {e.evidence?.label_source || '—'} (node {e.evidence?.label_node_id || '—'})
                                  </div>
                                  <div>
                                    endpoints: tail {e.evidence?.tail_point ? `(${e.evidence.tail_point.map((v: number) => v.toFixed(1)).join(', ')})` : '—'} [d={e.evidence?.tail_dist_px ?? '—'}px] → tip {e.evidence?.tip_point ? `(${e.evidence.tip_point.map((v: number) => v.toFixed(1)).join(', ')})` : '—'} [d={e.evidence?.tip_dist_px ?? '—'}px]
                                  </div>
                                  <div>
                                    action locator (Main Flows): {e.action_locator ? `${e.action_locator.platform} ${e.action_locator.strategy}=${e.action_locator.value} (${e.action_locator.element_name})` : 'no matched Figma/dev action locator yet'} · nav_flow_id: {e.nav_flow_id ?? '—'}
                                  </div>
                                  {e.comparison_detail?.semantic_conflict_reason && (
                                    <div className="text-fail font-sans font-medium">Conflict: {e.comparison_detail.semantic_conflict_reason}</div>
                                  )}
                                </td>
                              </tr>
                            )}
                          </Fragment>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </div>
      </SectionCard>
    </div>
  )
}
