import { useEffect, useMemo, useState } from 'react'
import { Download, Eye, Filter, LayoutGrid, List, Smartphone } from 'lucide-react'
import { api } from '../lib/api'
import { cn, statusBadge } from '../lib/utils'
import { Badge } from './ui/badge'
import { Button } from './ui/button'
import { SectionCard } from './ui/card'

type Cell = {
  status?: string
  message?: string
  failure_kind?: string
  duration_s?: number | null
  run_id?: string
  device_udid?: string
  platform?: string
  screenshot_path?: string | null
  expected?: string | null
  actual?: string | null
}

type Summary = {
  group_id?: string
  batch_id?: string | null
  report_id?: string
  project?: { id?: number; name?: string }
  overall?: Record<string, any>
  android_summary?: Record<string, any> | null
  ios_summary?: Record<string, any> | null
  devices?: any[]
  comparison_matrix?: Array<{
    case_id: string
    title?: string
    category?: string
    cells: Cell[]
  }>
  formulas?: Record<string, string>
  unresolved_blockers?: any[]
}

function formatElapsed(seconds?: number | null) {
  const s = Math.max(0, Math.floor(Number(seconds) || 0))
  const m = Math.floor(s / 60)
  const r = s % 60
  return m > 0 ? `${m}m ${r}s` : `${r}s`
}

function Kpi({ label, value, tone }: { label: string; value: string | number; tone?: string }) {
  return (
    <div className={cn('rounded-xl border border-border bg-surface px-3 py-2.5', tone)}>
      <div className="text-[10px] font-semibold uppercase tracking-wide text-muted">{label}</div>
      <div className="mt-0.5 text-lg font-bold tabular-nums text-navy-950 dark:text-white">{value}</div>
    </div>
  )
}

export function MultiDeviceExecutionPanel({
  batchId,
  runId,
  activeRuns = [],
  onFocusRun,
  onOpenCaseArtifacts,
}: {
  batchId?: string | null
  runId?: string | null
  activeRuns?: any[]
  onFocusRun?: (runId: string) => void
  onOpenCaseArtifacts?: (runId: string, caseId: string) => void
}) {
  const [summary, setSummary] = useState<Summary | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [view, setView] = useState<'matrix' | 'list'>('matrix')
  const [statusFilter, setStatusFilter] = useState('all')
  const [platformFilter, setPlatformFilter] = useState('all')
  const [deviceFilter, setDeviceFilter] = useState('all')
  const [categoryFilter, setCategoryFilter] = useState('all')
  const [caseQuery, setCaseQuery] = useState('')
  const [selectedCell, setSelectedCell] = useState<{ caseId: string; title?: string; cell: Cell } | null>(null)

  const loadKey = batchId || runId || ''

  useEffect(() => {
    if (!loadKey) {
      setSummary(null)
      return
    }
    let cancelled = false
    const load = async () => {
      try {
        const data = batchId
          ? await api.batchSummary(batchId)
          : await api.executionSummary(String(runId))
        if (!cancelled) {
          setSummary(data)
          setError(null)
        }
      } catch (e: unknown) {
        if (!cancelled) setError(String((e as Error)?.message || e))
      }
    }
    load()
    const timer = window.setInterval(load, 4000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [batchId, runId, loadKey])

  const devices = summary?.devices || []
  const overall = summary?.overall || {}
  const categories = useMemo(() => {
    const set = new Set<string>()
    for (const row of summary?.comparison_matrix || []) {
      if (row.category) set.add(row.category)
    }
    return Array.from(set).sort()
  }, [summary])

  const filteredMatrix = useMemo(() => {
    const q = caseQuery.trim().toLowerCase()
    return (summary?.comparison_matrix || []).filter((row) => {
      if (categoryFilter !== 'all' && row.category !== categoryFilter) return false
      if (q && !(`${row.case_id} ${row.title || ''}`.toLowerCase().includes(q))) return false
      if (statusFilter === 'all' && platformFilter === 'all' && deviceFilter === 'all') return true
      return (row.cells || []).some((cell, idx) => {
        const dev = devices[idx]
        if (statusFilter !== 'all' && String(cell.status || '') !== statusFilter) return false
        if (platformFilter !== 'all' && String(dev?.platform || cell.platform || '').toLowerCase() !== platformFilter)
          return false
        if (deviceFilter !== 'all' && String(dev?.device_udid || cell.device_udid || '') !== deviceFilter) return false
        return true
      })
    })
  }, [summary, caseQuery, categoryFilter, statusFilter, platformFilter, deviceFilter, devices])

  const downloadGroup = batchId || (summary?.batch_id as string | undefined)
  const downloadRun = runId || devices[0]?.run_id

  if (!loadKey && !(activeRuns || []).length) return null

  return (
    <div className="space-y-4">
      {(activeRuns || []).filter((r) => ['running', 'queued', 'pending', 'cancelling'].includes(String(r.status || ''))).length >
        0 && (
        <SectionCard
          title="Device-wise Live Dashboard"
          subtitle="Independent Android/iOS workers — results are keyed by run ID + UDID and never overwrite each other"
        >
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
            {activeRuns
              .filter((r) => ['running', 'queued', 'pending', 'cancelling'].includes(String(r.status || '')))
              .map((r) => {
                const pct = typeof r.progress_pct === 'number' ? r.progress_pct : 0
                return (
                  <button
                    key={r.run_id}
                    type="button"
                    onClick={() => onFocusRun?.(r.run_id)}
                    className="rounded-xl border border-border bg-slate-50/80 p-3 text-left dark:bg-slate-900/40"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge className={statusBadge(r.platform)}>{String(r.platform || '').toUpperCase()}</Badge>
                      <Badge className={statusBadge(r.status)}>{r.status}</Badge>
                      <span className="text-sm font-semibold">{r.device_name || r.device_udid}</span>
                    </div>
                    <div className="mt-1 font-mono text-[11px] text-muted">{r.run_id}</div>
                    <div className="mt-2 h-2 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
                      <div className="h-full bg-blue-600" style={{ width: `${Math.min(100, pct)}%` }} />
                    </div>
                    <div className="mt-2 flex flex-wrap gap-2 text-[11px] text-muted">
                      <span>
                        {r.completed ?? 0}/{r.total ?? 0} ({pct}%)
                      </span>
                      <span>P{r.passed ?? 0}</span>
                      <span>F{r.failed ?? 0}</span>
                      <span>B{r.blocked ?? 0}</span>
                      <span>S{r.skipped ?? 0}</span>
                      <span>I{r.error_infra ?? 0}</span>
                      <span>{formatElapsed(r.elapsed_s)}</span>
                      {r.current_case ? <span>Case {r.current_case}</span> : null}
                    </div>
                  </button>
                )
              })}
          </div>
        </SectionCard>
      )}

      {summary && (
        <>
          <SectionCard
            title="Consolidated Execution Summary"
            subtitle={
              <>
                {summary.project?.name || 'Project'} · Report {summary.report_id} · Group {summary.group_id}
                {error ? <span className="text-fail"> · {error}</span> : null}
              </>
            }
            actions={
              <div className="flex flex-wrap gap-1.5">
                {downloadGroup ? (
                  <>
                    <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold text-accent" href={api.batchReportUrl(downloadGroup, 'html')} target="_blank" rel="noreferrer">
                      <Eye className="h-3.5 w-3.5" /> Preview HTML
                    </a>
                    <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold" href={api.batchReportUrl(downloadGroup, 'pdf')}>
                      <Download className="h-3.5 w-3.5" /> PDF
                    </a>
                    <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold" href={api.batchReportUrl(downloadGroup, 'excel')}>
                      <Download className="h-3.5 w-3.5" /> Excel
                    </a>
                    <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold" href={api.batchReportUrl(downloadGroup, 'zip')}>
                      <Download className="h-3.5 w-3.5" /> ZIP
                    </a>
                  </>
                ) : downloadRun ? (
                  <>
                    <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold text-accent" href={api.executionReportUrl(downloadRun, 'professional-html')} target="_blank" rel="noreferrer">
                      <Eye className="h-3.5 w-3.5" /> Preview HTML
                    </a>
                    <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold" href={api.executionReportUrl(downloadRun, 'pdf')}>
                      <Download className="h-3.5 w-3.5" /> PDF
                    </a>
                    <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold" href={api.executionReportUrl(downloadRun, 'professional-excel')}>
                      <Download className="h-3.5 w-3.5" /> Excel
                    </a>
                    <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold" href={api.executionReportUrl(downloadRun, 'zip')}>
                      <Download className="h-3.5 w-3.5" /> ZIP
                    </a>
                  </>
                ) : null}
              </div>
            }
          >
            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-8">
              <Kpi label="Devices" value={overall.device_count ?? devices.length} tone="border-blue-200" />
              <Kpi label="Unique Cases" value={overall.unique_test_cases ?? 0} />
              <Kpi label="Passed" value={overall.passed ?? 0} tone="border-emerald-200" />
              <Kpi label="Failed" value={overall.failed ?? 0} tone="border-red-200" />
              <Kpi label="Blocked" value={overall.blocked ?? 0} tone="border-amber-200" />
              <Kpi label="Skipped" value={overall.skipped ?? 0} tone="border-amber-200" />
              <Kpi label="Infra" value={overall.error_infra ?? 0} tone="border-rose-200" />
              <Kpi
                label="Product Pass %"
                value={overall.product_pass_rate != null ? `${overall.product_pass_rate}%` : 'n/a'}
                tone="border-emerald-200"
              />
            </div>
            <div className="mt-3 grid gap-2 md:grid-cols-3 text-xs text-muted">
              <div className="rounded-lg border border-border p-2.5">
                <div className="font-semibold text-navy-950 dark:text-white">Android</div>
                {summary.android_summary ? (
                  <div>
                    P{summary.android_summary.passed ?? 0} / F{summary.android_summary.failed ?? 0} · Pass{' '}
                    {summary.android_summary.product_pass_rate != null
                      ? `${summary.android_summary.product_pass_rate}%`
                      : 'n/a'}
                  </div>
                ) : (
                  <div>No Android runs in this group</div>
                )}
              </div>
              <div className="rounded-lg border border-border p-2.5">
                <div className="font-semibold text-navy-950 dark:text-white">iOS</div>
                {summary.ios_summary ? (
                  <div>
                    P{summary.ios_summary.passed ?? 0} / F{summary.ios_summary.failed ?? 0} · Pass{' '}
                    {summary.ios_summary.product_pass_rate != null ? `${summary.ios_summary.product_pass_rate}%` : 'n/a'}
                  </div>
                ) : (
                  <div>No iOS runs in this group</div>
                )}
              </div>
              <div className="rounded-lg border border-border p-2.5">
                <div className="font-semibold text-navy-950 dark:text-white">Formulas</div>
                <div>Product pass = passed/(passed+failed)</div>
                <div>Completion = finished outcomes / device executions</div>
              </div>
            </div>
            <div className="mt-3 grid gap-2 md:grid-cols-2 xl:grid-cols-3">
              {devices.map((d) => (
                <button
                  key={d.run_id}
                  type="button"
                  className="rounded-xl border border-border p-3 text-left hover:border-accent/50"
                  onClick={() => onFocusRun?.(d.run_id)}
                >
                  <div className="flex items-center gap-2">
                    <Smartphone className="h-3.5 w-3.5 text-muted" />
                    <span className="font-semibold">{d.device_name}</span>
                    <Badge className={statusBadge(d.platform)}>{String(d.platform || '').toUpperCase()}</Badge>
                  </div>
                  <div className="mt-1 font-mono text-[11px] text-muted">{d.device_udid}</div>
                  <div className="mt-1 text-[11px] text-muted">
                    OS {d.os_version || 'n/a'} · {d.app_package || 'app n/a'} · {d.status}
                  </div>
                  <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
                    <div className="h-full bg-blue-600" style={{ width: `${Math.min(100, Number(d.progress_pct) || 0)}%` }} />
                  </div>
                  <div className="mt-1 text-[11px] text-muted">
                    {d.passed}P/{d.failed}F/{d.blocked}B/{d.skipped}S/{d.error_infra}I ·{' '}
                    {d.product_pass_rate != null ? `${d.product_pass_rate}%` : 'n/a'} · run {d.run_id}
                  </div>
                </button>
              ))}
            </div>
          </SectionCard>

          <SectionCard
            title={`Live Case Results — Device Comparison (${filteredMatrix.length})`}
            subtitle="Matrix and list views keep per-device cells independent · click a cell for that device's evidence"
            actions={
              <div className="flex items-center gap-1 rounded-lg border border-border p-0.5">
                <Button size="sm" variant={view === 'matrix' ? 'accent' : 'ghost'} onClick={() => setView('matrix')}>
                  <LayoutGrid className="h-3.5 w-3.5" /> Matrix
                </Button>
                <Button size="sm" variant={view === 'list' ? 'accent' : 'ghost'} onClick={() => setView('list')}>
                  <List className="h-3.5 w-3.5" /> List
                </Button>
              </div>
            }
          >
            <div className="mb-3 flex flex-wrap items-center gap-2 text-xs">
              <Filter className="h-3.5 w-3.5 text-muted" />
              <input
                className="h-8 rounded-lg border border-border bg-surface px-2.5"
                placeholder="Filter case ID / name"
                value={caseQuery}
                onChange={(e) => setCaseQuery(e.target.value)}
              />
              <select className="h-8 rounded-lg border border-border bg-surface px-2" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
                <option value="all">All statuses</option>
                {['passed', 'failed', 'blocked', 'skipped', 'running', 'pending', 'error', 'not_applicable'].map((s) => (
                  <option key={s} value={s}>{s}</option>
                ))}
              </select>
              <select className="h-8 rounded-lg border border-border bg-surface px-2" value={platformFilter} onChange={(e) => setPlatformFilter(e.target.value)}>
                <option value="all">All platforms</option>
                <option value="android">android</option>
                <option value="ios">ios</option>
              </select>
              <select className="h-8 rounded-lg border border-border bg-surface px-2" value={deviceFilter} onChange={(e) => setDeviceFilter(e.target.value)}>
                <option value="all">All devices</option>
                {devices.map((d) => (
                  <option key={d.device_udid || d.run_id} value={d.device_udid || ''}>
                    {d.device_name || d.device_udid}
                  </option>
                ))}
              </select>
              <select className="h-8 rounded-lg border border-border bg-surface px-2" value={categoryFilter} onChange={(e) => setCategoryFilter(e.target.value)}>
                <option value="all">All categories</option>
                {categories.map((c) => (
                  <option key={c} value={c}>{c}</option>
                ))}
              </select>
            </div>

            {view === 'matrix' ? (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[640px] text-sm">
                  <thead className="bg-slate-50/80 dark:bg-slate-900/50">
                    <tr className="text-left text-xs uppercase tracking-wide text-muted">
                      <th className="px-3 py-2">Case ID</th>
                      <th className="px-3 py-2">Test Case</th>
                      {devices.map((d) => (
                        <th key={d.run_id} className="px-3 py-2">
                          {d.device_name || d.device_udid}
                          <div className="font-normal normal-case text-[10px]">{String(d.platform || '').toUpperCase()}</div>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/70">
                    {filteredMatrix.map((row) => (
                      <tr key={row.case_id}>
                        <td className="px-3 py-2 font-mono text-xs font-semibold">{row.case_id}</td>
                        <td className="px-3 py-2 text-xs">{row.title}</td>
                        {(row.cells || []).map((cell, idx) => (
                          <td key={`${row.case_id}-${devices[idx]?.run_id || idx}`} className="px-3 py-2">
                            <button
                              type="button"
                              className="text-left"
                              onClick={() => {
                                setSelectedCell({ caseId: row.case_id, title: row.title, cell })
                                if (cell.run_id && onOpenCaseArtifacts && ['failed', 'blocked', 'error', 'error_infra'].includes(String(cell.status || ''))) {
                                  onOpenCaseArtifacts(cell.run_id, row.case_id)
                                }
                              }}
                            >
                              <Badge className={statusBadge(cell.status)}>{cell.status || 'pending'}</Badge>
                            </button>
                          </td>
                        ))}
                      </tr>
                    ))}
                    {filteredMatrix.length === 0 && (
                      <tr>
                        <td colSpan={2 + devices.length} className="px-3 py-8 text-center text-xs text-muted">
                          No cases match the current filters.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="space-y-2 max-h-96 overflow-auto">
                {filteredMatrix.flatMap((row) =>
                  (row.cells || []).map((cell, idx) => (
                    <button
                      key={`${row.case_id}-${devices[idx]?.run_id || idx}`}
                      type="button"
                      className="flex w-full flex-wrap items-center justify-between gap-2 rounded-lg border border-border px-3 py-2 text-left text-xs"
                      onClick={() => setSelectedCell({ caseId: row.case_id, title: row.title, cell })}
                    >
                      <div>
                        <span className="font-mono font-semibold">{row.case_id}</span>
                        <span className="ml-2 text-muted">{row.title}</span>
                      </div>
                      <div className="flex items-center gap-2">
                        <span className="text-muted">{devices[idx]?.device_name || cell.device_udid}</span>
                        <Badge className={statusBadge(cell.status)}>{cell.status || 'pending'}</Badge>
                      </div>
                    </button>
                  )),
                )}
              </div>
            )}
          </SectionCard>
        </>
      )}

      {selectedCell && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-navy-950/50 p-4 backdrop-blur-xs" onClick={() => setSelectedCell(null)}>
          <div className="max-h-[88vh] w-full max-w-2xl overflow-y-auto rounded-2xl border border-border bg-surface p-5 shadow-xl" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-start justify-between gap-3">
              <div>
                <div className="font-display text-lg font-bold">{selectedCell.caseId}</div>
                <div className="text-xs text-muted">{selectedCell.title}</div>
              </div>
              <Button size="sm" variant="ghost" onClick={() => setSelectedCell(null)}>Close</Button>
            </div>
            <div className="mt-3 flex flex-wrap gap-2">
              <Badge className={statusBadge(selectedCell.cell.status)}>{selectedCell.cell.status}</Badge>
              <Badge className={statusBadge(selectedCell.cell.platform)}>{selectedCell.cell.platform}</Badge>
            </div>
            <div className="mt-3 space-y-2 text-xs">
              <div><span className="font-semibold">Device:</span> {selectedCell.cell.device_udid || '—'}</div>
              <div><span className="font-semibold">Run:</span> {selectedCell.cell.run_id || '—'}</div>
              <div><span className="font-semibold">Duration:</span> {selectedCell.cell.duration_s != null ? `${selectedCell.cell.duration_s}s` : '—'}</div>
              <div><span className="font-semibold">Failure kind:</span> {selectedCell.cell.failure_kind || '—'}</div>
              <div className="rounded-lg border border-border bg-slate-50 p-3 dark:bg-slate-900 whitespace-pre-wrap">{selectedCell.cell.message || 'No message'}</div>
              {(selectedCell.cell.expected || selectedCell.cell.actual) && (
                <div className="grid gap-2 md:grid-cols-2">
                  <div className="rounded-lg border border-border p-2"><div className="font-semibold">Expected</div>{selectedCell.cell.expected || '—'}</div>
                  <div className="rounded-lg border border-border p-2"><div className="font-semibold">Actual</div>{selectedCell.cell.actual || '—'}</div>
                </div>
              )}
              {selectedCell.cell.run_id && onOpenCaseArtifacts && (
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => onOpenCaseArtifacts(selectedCell.cell.run_id!, selectedCell.caseId)}
                >
                  Open device artifacts / stack / screenshots
                </Button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

export function ExecutionDownloadActions({
  runId,
  batchId,
  className,
}: {
  runId?: string | null
  batchId?: string | null
  className?: string
}) {
  if (!runId && !batchId) return null
  return (
    <div className={cn('flex flex-wrap gap-1.5', className)}>
      {batchId ? (
        <>
          <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold" href={api.batchReportUrl(batchId, 'html')} target="_blank" rel="noreferrer">HTML</a>
          <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold" href={api.batchReportUrl(batchId, 'excel')}>Excel</a>
          <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold" href={api.batchReportUrl(batchId, 'pdf')}>PDF</a>
          <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold" href={api.batchReportUrl(batchId, 'zip')}>ZIP</a>
        </>
      ) : null}
      {runId ? (
        <>
          <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold" href={api.executionReportUrl(runId, 'professional-html')} target="_blank" rel="noreferrer">Run HTML</a>
          <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold" href={api.executionReportUrl(runId, 'pdf')}>Run PDF</a>
          <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold" href={api.executionReportUrl(runId, 'zip')}>Run ZIP</a>
          <a className="inline-flex h-8 items-center gap-1 rounded-lg border border-border px-2.5 text-[11px] font-semibold" href={api.executionReportUrl(runId, 'excel')}>Run Excel</a>
        </>
      ) : null}
    </div>
  )
}
