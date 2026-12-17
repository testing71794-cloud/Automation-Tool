import { useEffect, useMemo, useState } from 'react'
import { ClearModuleDataButton } from '@/components/ClearModuleDataButton'
import { AiActionButton } from '@/components/AiActionButton'
import { ExecutionDownloadActions } from '@/components/MultiDeviceExecutionPanel'
import { useSearchParams } from 'react-router-dom'
import {
  BarChart3,
  Download,
  FileSpreadsheet,
  FileText,
  Search,
  X,
  CheckCircle2,
  XCircle,
  AlertTriangle,
} from 'lucide-react'
import { api, withProject } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import {
  AlertBanner,
  EmptyState,
  KpiCard,
  PageHeader,
  SectionCard,
} from '@/components/ui/card'
import { cn, statusBadge } from '@/lib/utils'
import { useProject } from '@/lib/project'

function ReportCard({
  title,
  href,
  rows,
  note,
}: {
  title: string
  href: string
  rows: [string, unknown][]
  note?: string
}) {
  return (
    <div className="rounded-xl border border-border bg-surface p-4 shadow-2xs flex flex-col justify-between gap-3">
      <div className="space-y-2.5">
        <div className="flex items-center justify-between gap-2">
          <div className="font-display font-semibold text-xs uppercase tracking-wide text-navy-950 dark:text-white">
            {title}
          </div>
          <a
            className="inline-flex items-center gap-1 rounded-md border border-border px-2 py-0.5 text-[11px] font-medium text-accent hover:border-accent/60 transition"
            href={withProject(href)}
          >
            <Download className="h-3 w-3" />
            CSV
          </a>
        </div>
        <dl className="text-xs space-y-1">
          {rows.map(([k, v]) => (
            <div key={k} className="flex justify-between gap-2">
              <dt className="text-muted truncate">{k}</dt>
              <dd className="tabular-nums font-semibold text-navy-950 dark:text-slate-100">
                {v == null ? '—' : String(v)}
              </dd>
            </div>
          ))}
        </dl>
      </div>
      {note && <div className="text-[11px] text-muted border-t border-border/60 pt-2">{note}</div>}
    </div>
  )
}

function PortalReports({ projectId, runCount }: { projectId?: number; runCount: number }) {
  const [approved, setApproved] = useState<Awaited<ReturnType<typeof api.approvedCoverageReport>> | null>(null)
  const [gen, setGen] = useState<any>(null)
  const [cov, setCov] = useState<any>(null)
  const [loc, setLoc] = useState<any>(null)
  const [scr, setScr] = useState<any>(null)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    if (!projectId) return
    let current = true
    setApproved(null)
    setErr(null)
    Promise.allSettled([api.generationReport(), api.coverageReport(), api.locatorReport(), api.scriptReport(), api.approvedCoverageReport()])
      .then(([g, c, l, s, a]) => {
        if (!current) return
        if (g.status === 'fulfilled') setGen(g.value)
        if (c.status === 'fulfilled') setCov(c.value)
        if (l.status === 'fulfilled') setLoc(l.value)
        if (s.status === 'fulfilled') setScr(s.value)
        if (a.status === 'fulfilled') setApproved(a.value)
        const firstErr = [g, c, l, s, a].find((x) => x.status === 'rejected') as PromiseRejectedResult | undefined
        if (firstErr) setErr(String(firstErr.reason?.message || firstErr.reason))
      })
    return () => { current = false }
  }, [projectId])

  const dim = (k: string) => {
    const m = cov?.dimension_metrics?.[k]
    return m ? `${m.covered}/${m.total} (${m.pct}%)` : '—'
  }
  const genSummary = { source: gen?.source, ...(gen?.coverage?.after ?? {}) }

  return (
    <div className="space-y-3">
      {err && <AlertBanner tone="error" message={err} />}
      {approved && approved.project_id === projectId && (
        <div className="rounded-xl border border-border bg-surface p-4 space-y-2">
          <div className="font-semibold">Approved coverage linkage — {approved.approved_link_pct == null ? 'No inventory' : `${approved.approved_link_pct}%`}</div>
          <div className="text-sm">Approved: {approved.approved_link}/{approved.total} · Draft/unvalidated: {approved.draft_or_unvalidated} · Blocked: {approved.blocked} · Uncovered: {approved.uncovered}</div>
          <div className="text-xs text-muted">{approved.scope}</div>
          <a className="text-sm text-accent underline" href={withProject('/api/reports/approved-coverage')} target="_blank" rel="noreferrer">View item-level evidence and gaps (JSON)</a>
        </div>
      )}
      <div className="grid sm:grid-cols-2 xl:grid-cols-5 gap-3">
        <ReportCard
          title="Generation"
          href="/api/reports/generation/download"
          rows={Object.entries(genSummary).slice(0, 6) as [string, unknown][]}
          note="From orchestration jobs + test_cases."
        />
        <ReportCard
          title="Coverage"
          href="/api/reports/coverage/download"
          rows={[
            ['Screens', cov?.screen_count],
            ['Navigation', dim('navigation')],
            ['Functional', dim('functional')],
            ['UI', dim('ui')],
            ['Element', dim('element')],
            ['Unresolved', cov?.unresolved_total],
          ]}
          note={cov && !cov.fully_covered ? 'Unresolved coverage items remain.' : 'Deterministic SQLite coverage.'}
        />
        <ReportCard
          title="Locators"
          href="/api/reports/locators/download"
          rows={[
            ['Total', loc?.total],
            ...(Object.entries(loc?.by_status_label ?? {}).slice(0, 4) as [string, unknown][]),
            ['Screen-mapped', loc?.screen_mapped],
          ]}
          note="Separates Figma, mapped & runtime verified."
        />
        <ReportCard
          title="Scripts"
          href="/api/reports/scripts/download"
          rows={[
            ['Total', scr?.total],
            ...(Object.entries(scr?.by_readiness ?? {}) as [string, unknown][]),
            ['With issues', scr?.with_issues],
          ]}
          note="Static AST & readiness validation."
        />
        <div className="rounded-xl border border-border bg-surface p-4 shadow-2xs flex flex-col justify-between gap-2">
          <div>
            <div className="font-display font-semibold text-xs uppercase tracking-wide text-navy-950 dark:text-white">
              Device Executions
            </div>
            <div className="mt-2 font-display text-3xl font-bold tabular-nums">{runCount}</div>
            <div className="text-xs text-muted mt-1">Recorded physical-device runs in SQLite</div>
          </div>
          <div className="text-[11px] text-muted border-t border-border/60 pt-2">
            Select any run below for Excel, HTML &amp; JUnit downloads.
          </div>
        </div>
      </div>
    </div>
  )
}

export function ReportsPage() {
  const { project } = useProject()
  const [params] = useSearchParams()
  const [runs, setRuns] = useState<any[]>([])
  const [search, setSearch] = useState('')
  const [platformFilter, setPlatformFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [selected, setSelected] = useState<string | null>(params.get('run'))
  const [detail, setDetail] = useState<any>(null)
  const [compareId, setCompareId] = useState<string>('')
  const [compare, setCompare] = useState<any>(null)
  const [artifactModal, setArtifactModal] = useState<any | null>(null)
  const [artifactLoading, setArtifactLoading] = useState(false)

  const openFailLogs = async (caseId: string) => {
    if (!selected) return
    setArtifactLoading(true)
    try {
      const data = await api.caseArtifacts(selected, caseId)
      setArtifactModal(data)
    } catch {
      setArtifactModal({
        run_id: selected,
        case_id: caseId,
        message: 'Could not load artifacts for this case.',
        files: [],
        fail_log: '',
      })
    } finally {
      setArtifactLoading(false)
    }
  }

  useEffect(() => {
    const runFromUrl = params.get('run')
    setDetail(null)
    setCompareId('')
    api.executions().then((rows) => {
      setRuns(rows)
      if (runFromUrl && rows.some((r) => r.run_id === runFromUrl)) setSelected(runFromUrl)
      else if (rows[0]) setSelected(rows[0].run_id)
      else setSelected(null)
    })
  }, [project?.id])

  useEffect(() => {
    if (!selected) return
    api.execution(selected).then(setDetail)
  }, [selected])

  useEffect(() => {
    if (!compareId) {
      setCompare(null)
      return
    }
    api.execution(compareId).then(setCompare)
  }, [compareId])

  const filteredRuns = useMemo(() => {
    const q = search.trim().toLowerCase()
    return runs.filter((r) => {
      if (platformFilter && r.platform !== platformFilter) return false
      if (statusFilter && r.status !== statusFilter) return false
      if (!q) return true
      return (
        String(r.run_id || '').toLowerCase().includes(q) ||
        String(r.device_name || '').toLowerCase().includes(q) ||
        String(r.device_udid || '').toLowerCase().includes(q)
      )
    })
  }, [runs, search, platformFilter, statusFilter])

  return (
    <div className="space-y-6">
      <PageHeader
        title="Reports & Evidence"
        subtitle={
          <>
            Quality reports and execution history for{' '}
            <span className="font-semibold text-navy-950 dark:text-white">{project?.name}</span> · mapped to original
            case IDs with downloadable Excel, HTML, CSV, and JUnit artifacts.
          </>
        }
        actions={
          <>
            <AiActionButton module="report_summary" action="generate_summary" label="Generate Summary" />
            <ClearModuleDataButton module="reports" />
          </>
        }
      />

      <PortalReports projectId={project?.id} runCount={runs.length} />

      {/* Execution Filters */}
      <SectionCard bodyClassName="p-4">
        <div className="grid sm:grid-cols-3 gap-2.5">
          <div className="relative">
            <Search className="h-4 w-4 text-muted absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
            <Input
              className="pl-9"
              placeholder="Search Run ID or device…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={platformFilter}
            onChange={(e) => setPlatformFilter(e.target.value)}
          >
            <option value="">All platforms</option>
            <option value="android">Android</option>
            <option value="ios">iOS</option>
          </select>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="">All statuses</option>
            {['completed', 'passed', 'failed', 'running', 'cancelled', 'error'].map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </div>
      </SectionCard>

      {/* Runs Master-Detail */}
      <div className="grid xl:grid-cols-12 gap-4">
        <SectionCard
          className="xl:col-span-4"
          title={`Execution Runs (${filteredRuns.length})`}
          bodyClassName="p-0"
        >
          {filteredRuns.length === 0 ? (
            <div className="p-6">
              <EmptyState
                icon={<BarChart3 className="h-7 w-7" />}
                title="No execution runs found"
                description="Start a physical device execution from Automation Execution to generate downloadable HTML, Excel, and JUnit reports."
              />
            </div>
          ) : (
            <div className="max-h-[70vh] overflow-y-auto divide-y divide-border/70">
              {filteredRuns.map((r) => (
                <button
                  key={r.run_id}
                  type="button"
                  onClick={() => setSelected(r.run_id)}
                  className={cn(
                    'w-full px-4 py-3 text-left transition flex items-center justify-between gap-2 hover:bg-slate-50/70 dark:hover:bg-slate-900/40',
                    selected === r.run_id && 'bg-blue-50/60 dark:bg-blue-950/30 border-l-2 border-l-accent',
                  )}
                >
                  <div className="min-w-0">
                    <div className="font-mono text-xs font-bold truncate">{r.run_id}</div>
                    <div className="text-[11px] text-muted truncate mt-0.5">
                      {r.platform} · {r.device_name || r.device_udid || 'n/a'}
                    </div>
                  </div>
                  <div className="flex flex-col items-end gap-1 shrink-0">
                    <Badge className={statusBadge(r.status)}>{r.status}</Badge>
                    <span className="text-[11px] tabular-nums">
                      <span className="text-pass font-semibold">{r.passed}P</span> /{' '}
                      <span className="text-fail font-semibold">{r.failed}F</span>
                    </span>
                  </div>
                </button>
              ))}
            </div>
          )}
        </SectionCard>

        <div className="xl:col-span-8 space-y-4">
          {!detail?.execution ? (
            <SectionCard>
              <EmptyState
                icon={<FileText className="h-8 w-8" />}
                title={runs.length === 0 ? 'Waiting for first execution' : 'Select a run to inspect'}
                description="Detailed per-case outcomes, expected vs actual comparisons, failure screenshots, and downloadable Excel/HTML/JUnit reports appear here."
              />
            </SectionCard>
          ) : (
            <SectionCard
              title={
                <span className="inline-flex items-center gap-2">
                  <span className="font-mono">{detail.execution.run_id}</span>
                  <Badge className={statusBadge(detail.execution.status)}>{detail.execution.status}</Badge>
                </span>
              }
              subtitle={`${detail.execution.platform} · ${detail.execution.device_name || detail.execution.device_udid || 'n/a'} · Duration ${detail.execution.duration_s?.toFixed?.(1) || 0}s`}
              actions={
                <div className="flex flex-wrap gap-1.5">
                  <AiActionButton
                    module="report_summary"
                    action="generate_summary"
                    label="Generate Summary"
                    body={{ execution_id: detail.execution.id }}
                  />
                  <a href={withProject(`/api/execution/${detail.execution.run_id}/report/excel`)}>
                    <Button size="sm" variant="secondary">
                      <FileSpreadsheet className="h-3.5 w-3.5" />
                      Excel
                    </Button>
                  </a>
                  <a href={withProject(`/api/execution/${detail.execution.run_id}/report/html`)}>
                    <Button size="sm" variant="secondary">
                      <FileText className="h-3.5 w-3.5" />
                      HTML
                    </Button>
                  </a>
                  <a href={withProject(`/api/execution/${detail.execution.run_id}/report/junit`)}>
                    <Button size="sm" variant="secondary">
                      <Download className="h-3.5 w-3.5" />
                      JUnit
                    </Button>
                  </a>
                  <ExecutionDownloadActions
                    runId={detail.execution.run_id}
                    batchId={detail.execution.batch_id}
                  />
                </div>
              }
            >
              <div className="space-y-4">
                <div className="grid grid-cols-2 sm:grid-cols-6 gap-2.5">
                  <KpiCard label="Passed" value={detail.execution.passed} tone="pass" icon={<CheckCircle2 className="h-3.5 w-3.5" />} />
                  <KpiCard label="Test Failed" value={detail.execution.failed} tone="fail" icon={<XCircle className="h-3.5 w-3.5" />} />
                  <KpiCard label="Infra Errors" value={detail.execution.error_infra} tone={detail.execution.error_infra > 0 ? 'fail' : 'default'} />
                  <KpiCard label="Blocked" value={detail.execution.blocked} tone="blocked" icon={<AlertTriangle className="h-3.5 w-3.5" />} />
                  <KpiCard label="Skipped" value={detail.execution.skipped} />
                  <KpiCard
                    label="Not Executed"
                    value={
                      detail.summary_metrics?.not_executed ??
                      (detail.results || []).filter((r: any) => r.status === 'not_executed').length
                    }
                  />
                </div>
                <div className="text-xs text-muted flex flex-wrap gap-4">
                  <span>
                    Product Pass Rate:{' '}
                    <strong className="text-navy-950 dark:text-white">
                      {(detail.execution.passed || 0) + (detail.execution.failed || 0) > 0
                        ? `${Math.round(((detail.execution.passed || 0) / ((detail.execution.passed || 0) + (detail.execution.failed || 0))) * 1000) / 10}%`
                        : 'Not Available (0 valid product assertions)'}
                    </strong>
                  </span>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <div className="flex items-center gap-2">
                    <span className="text-muted font-medium">Compare against previous run:</span>
                    <select
                      className="h-8 rounded-lg border border-border bg-surface px-2.5 text-xs"
                      value={compareId}
                      onChange={(e) => setCompareId(e.target.value)}
                    >
                      <option value="">None</option>
                      {runs
                        .filter((r) => r.run_id !== selected)
                        .map((r) => (
                          <option key={r.run_id} value={r.run_id}>
                            {r.run_id}
                          </option>
                        ))}
                    </select>
                  </div>
                  <span className="text-muted">{(detail.results || []).length} test case outcome(s)</span>
                </div>

                <div className="overflow-x-auto rounded-xl border border-border">
                  <table className="w-full text-sm">
                    <thead className="bg-slate-50/80 dark:bg-slate-900/50 border-b border-border">
                      <tr className="text-left text-xs uppercase tracking-wide text-muted">
                        <th className="py-2.5 px-3">Case ID</th>
                        <th className="py-2.5 px-3">Status</th>
                        <th className="py-2.5 px-3">Reason / Expected vs Actual</th>
                        <th className="py-2.5 px-3">Duration</th>
                        <th className="py-2.5 px-3 text-right">Evidence</th>
                        {compare && <th className="py-2.5 px-3">Prev</th>}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border/70">
                      {detail.results.map((r: any) => {
                        const prev = compare?.results?.find((x: any) => x.case_id === r.case_id)
                        return (
                          <tr key={r.id} className="align-top hover:bg-slate-50/50 dark:hover:bg-slate-900/30">
                            <td className="py-2.5 px-3 font-mono text-xs font-semibold whitespace-nowrap">
                              {r.case_id}
                            </td>
                            <td className="py-2.5 px-3 whitespace-nowrap">
                              <Badge className={statusBadge(r.status)}>{r.status}</Badge>
                              {r.failure_kind && (
                                <div className="text-[10px] text-muted mt-0.5">{r.failure_kind}</div>
                              )}
                            </td>
                            <td className="py-2.5 px-3 text-xs max-w-md space-y-0.5">
                              {r.expected && <div className="text-muted">Expected: {r.expected}</div>}
                              <div className="text-navy-950 dark:text-slate-100">
                                Actual: {r.actual || r.message || '—'}
                              </div>
                            </td>
                            <td className="py-2.5 px-3 text-xs tabular-nums whitespace-nowrap">
                              {r.duration_s ? `${r.duration_s.toFixed(1)}s` : '—'}
                            </td>
                            <td className="py-2.5 px-3 text-right whitespace-nowrap">
                              {(r.status === 'failed' || r.status === 'blocked' || r.status === 'error') && (
                                <span className="inline-flex gap-1.5">
                                <AiActionButton
                                  module="failure_analysis"
                                  action="analyse_failure"
                                  label="Analyse Failure"
                                  body={{ result_id: r.id }}
                                />
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  disabled={artifactLoading}
                                  onClick={() => openFailLogs(r.case_id)}
                                >
                                  Logs &amp; Shots
                                </Button>
                                </span>
                              )}
                            </td>
                            {compare && (
                              <td className="py-2.5 px-3 whitespace-nowrap">
                                {prev ? <Badge className={statusBadge(prev.status)}>{prev.status}</Badge> : '—'}
                              </td>
                            )}
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            </SectionCard>
          )}
        </div>
      </div>

      {/* Failure Artifacts Modal */}
      {artifactModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-navy-950/50 backdrop-blur-xs p-4"
          onClick={() => setArtifactModal(null)}
        >
          <div
            className="max-h-[88vh] w-full max-w-3xl overflow-y-auto rounded-2xl border border-border bg-surface p-6 shadow-xl space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <div className="font-display text-lg font-bold">{artifactModal.case_id} Evidence</div>
                <div className="text-xs text-muted">
                  Run {artifactModal.run_id} · {artifactModal.status || 'n/a'} · {artifactModal.failure_kind || '—'}
                </div>
              </div>
              <Button size="icon" variant="ghost" onClick={() => setArtifactModal(null)}>
                <X className="h-4 w-4" />
              </Button>
            </div>
            <div className="text-xs whitespace-pre-wrap rounded-xl border border-border bg-slate-50 dark:bg-slate-900 p-3.5">
              {artifactModal.message || 'No message'}
            </div>
            {artifactModal.fail_log && (
              <pre className="max-h-56 overflow-auto rounded-xl bg-slate-950 text-slate-100 p-3.5 text-xs font-mono whitespace-pre-wrap">
                {artifactModal.fail_log}
              </pre>
            )}
            <div className="space-y-2">
              <div className="text-xs font-semibold uppercase tracking-wide text-muted">Artifacts</div>
              {(artifactModal.files || []).length === 0 ? (
                <div className="text-xs text-muted">No artifact files captured for this case.</div>
              ) : (
                (artifactModal.files || []).map((f: any) => {
                  const href = api.caseArtifactUrl(artifactModal.run_id, artifactModal.case_id, f.name)
                  const isPng = String(f.name).toLowerCase().endsWith('.png')
                  return (
                    <div key={f.name} className="rounded-xl border border-border p-3">
                      <a className="text-xs font-semibold text-accent underline" href={href} target="_blank" rel="noreferrer">
                        {f.name}
                      </a>
                      <span className="ml-2 text-[11px] text-muted">{f.size} bytes</span>
                      {isPng && (
                        <div className="mt-2">
                          <img src={href} alt={f.name} className="max-h-72 rounded-lg border border-border" />
                        </div>
                      )}
                    </div>
                  )
                })
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
