import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api, withProject } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { statusBadge } from '@/lib/utils'
import { useProject } from '@/lib/project'

function ReportCard({ title, href, rows, note }: { title: string; href: string; rows: [string, unknown][]; note?: string }) {
  return (
    <div className="rounded-xl border border-border bg-surface p-4 space-y-2">
      <div className="flex items-center justify-between gap-2">
        <div className="font-semibold text-sm">{title}</div>
        <a className="text-xs text-accent underline" href={withProject(href)}>Download</a>
      </div>
      <dl className="text-xs space-y-1">
        {rows.map(([k, v]) => (
          <div key={k} className="flex justify-between gap-2">
            <dt className="text-muted">{k}</dt>
            <dd className="tabular-nums font-medium">{v == null ? '—' : String(v)}</dd>
          </div>
        ))}
      </dl>
      {note ? <div className="text-[11px] text-muted">{note}</div> : null}
    </div>
  )
}

function PortalReports({ projectId, runCount }: { projectId?: number; runCount: number }) {
  const [gen, setGen] = useState<any>(null)
  const [cov, setCov] = useState<any>(null)
  const [loc, setLoc] = useState<any>(null)
  const [scr, setScr] = useState<any>(null)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    if (!projectId) return
    setErr(null)
    Promise.all([api.generationReport(), api.coverageReport(), api.locatorReport(), api.scriptReport()])
      .then(([g, c, l, s]) => {
        setGen(g)
        setCov(c)
        setLoc(l)
        setScr(s)
      })
      .catch((e) => setErr(String(e.message || e)))
  }, [projectId])

  const dim = (k: string) => {
    const m = cov?.dimension_metrics?.[k]
    return m ? `${m.covered}/${m.total} (${m.pct}%)` : '—'
  }
  const genSummary = { source: gen?.source, ...(gen?.coverage?.after ?? {}) }

  return (
    <div className="space-y-2">
      {err && <div className="text-sm text-fail">{err}</div>}
      <div className="grid md:grid-cols-2 xl:grid-cols-5 gap-3">
        <ReportCard
          title="Generation report"
          href="/api/reports/generation/download"
          rows={Object.entries(genSummary).slice(0, 6) as [string, unknown][]}
          note="From orchestration jobs + test_cases (SQLite)."
        />
        <ReportCard
          title="Coverage report"
          href="/api/reports/coverage/download"
          rows={[
            ['Screens', cov?.screen_count],
            ['Navigation', dim('navigation')],
            ['Functional', dim('functional')],
            ['UI', dim('ui')],
            ['Element', dim('element')],
            ['Requirement', dim('requirement')],
            ['Unresolved items', cov?.unresolved_total],
          ]}
          note={cov && !cov.fully_covered ? 'Not fully covered — unresolved items remain.' : undefined}
        />
        <ReportCard
          title="Locator verification"
          href="/api/reports/locators/download"
          rows={[
            ['Total', loc?.total],
            ...(Object.entries(loc?.by_status_label ?? {}) as [string, unknown][]),
            ['Screen-mapped', loc?.screen_mapped],
          ]}
        />
        <ReportCard
          title="Script validation"
          href="/api/reports/scripts/download"
          rows={[['Total', scr?.total], ...(Object.entries(scr?.by_readiness ?? {}) as [string, unknown][]), ['With issues', scr?.with_issues]]}
          note="Static validation only; Runtime Verified requires a passed device run."
        />
        <div className="rounded-xl border border-border bg-surface p-4 space-y-2">
          <div className="font-semibold text-sm">Device execution</div>
          <div className="text-xs text-muted">
            {runCount} run(s) in SQLite. Per-run Excel / HTML / JUnit downloads are below.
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

  return (
    <div className="space-y-4">
      <div>
        <h1 className="font-display text-xl font-bold">Reports</h1>
        <p className="text-sm text-muted">
          Execution history for <span className="font-semibold">{project?.name}</span>, mapped to original case IDs with Excel, HTML and JUnit downloads
        </p>
      </div>

      <PortalReports projectId={project?.id} runCount={runs.length} />

      <div className="grid lg:grid-cols-3 gap-4">
        <div className="rounded-xl border border-border bg-surface overflow-auto max-h-[75vh]">
          <table className="w-full text-sm">
            <thead className="sticky top-0 bg-slate-50 dark:bg-slate-900/60">
              <tr className="text-left text-muted border-b border-border">
                <th className="p-3">Run</th>
                <th>Status</th>
                <th>P/F</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.run_id} className="border-b border-border/70 cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-900/40" onClick={() => setSelected(r.run_id)}>
                  <td className="p-3">
                    <div className="font-medium">{r.run_id}</div>
                    <div className="text-xs text-muted">{r.platform} · {r.device_name || r.device_udid || 'n/a'}</div>
                  </td>
                  <td><Badge className={statusBadge(r.status)}>{r.status}</Badge></td>
                  <td>{r.passed}/{r.failed}</td>
                </tr>
              ))}
              {runs.length === 0 && (
                <tr>
                  <td className="p-4 text-sm text-muted" colSpan={3}>
                    No runs for this project yet. Open <span className="font-medium text-foreground">Automation Execution</span> in the sidebar, configure Android/device, then click <span className="font-medium text-foreground">Start Execution</span>. Finished runs appear here.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        <div className="lg:col-span-2 space-y-4">
          {!detail?.execution && (
            <div className="rounded-xl border border-border bg-surface p-6 text-sm text-muted">
              {runs.length === 0
                ? 'Reports are generated after each run completes. Start a run from Automation Execution first.'
                : 'Select a run in the list on the left to view case results and download Excel, HTML, or JUnit.'}
            </div>
          )}
          {detail?.execution && (
            <div className="rounded-xl border border-border bg-surface p-4 space-y-3">
              <div className="flex flex-wrap justify-between gap-3">
                <div>
                  <div className="font-display font-bold text-lg">{detail.execution.run_id}</div>
                  <div className="text-sm text-muted">
                    {detail.execution.platform} · {detail.execution.device_name || detail.execution.device_udid || 'n/a'} · {detail.execution.duration_s?.toFixed?.(1) || 0}s
                  </div>
                </div>
                <div className="flex gap-2">
                  <a href={withProject(`/api/execution/${detail.execution.run_id}/report/excel`)}><Button size="sm" variant="secondary">Excel</Button></a>
                  <a href={withProject(`/api/execution/${detail.execution.run_id}/report/html`)}><Button size="sm" variant="secondary">HTML</Button></a>
                  <a href={withProject(`/api/execution/${detail.execution.run_id}/report/junit`)}><Button size="sm" variant="secondary">JUnit</Button></a>
                </div>
              </div>
              <div className="grid grid-cols-2 md:grid-cols-5 gap-2 text-sm">
                <div className="rounded-lg border border-border p-3"><div className="text-muted">Passed</div><div className="font-bold text-pass">{detail.execution.passed}</div></div>
                <div className="rounded-lg border border-border p-3"><div className="text-muted">Failed</div><div className="font-bold text-fail">{detail.execution.failed}</div></div>
                <div className="rounded-lg border border-border p-3"><div className="text-muted">Blocked</div><div className="font-bold text-blocked">{detail.execution.blocked}</div></div>
                <div className="rounded-lg border border-border p-3"><div className="text-muted">Skipped</div><div className="font-bold">{detail.execution.skipped}</div></div>
                <div className="rounded-lg border border-border p-3"><div className="text-muted">Infra</div><div className="font-bold">{detail.execution.error_infra}</div></div>
              </div>

              <div className="flex items-center gap-2">
                <span className="text-sm text-muted">Compare with</span>
                <select className="h-9 rounded-md border border-border bg-surface px-3 text-sm" value={compareId} onChange={(e) => setCompareId(e.target.value)}>
                  <option value="">None</option>
                  {runs.filter((r) => r.run_id !== selected).map((r) => <option key={r.run_id} value={r.run_id}>{r.run_id}</option>)}
                </select>
              </div>

              <div className="overflow-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-left text-muted border-b border-border">
                      <th className="py-2">Case ID</th>
                      <th>Status</th>
                      <th>Kind</th>
                      <th>Blocked / failure reason</th>
                      <th>Expected vs Actual</th>
                      <th>Duration</th>
                      <th>Logs</th>
                      {compare && <th>Previous</th>}
                    </tr>
                  </thead>
                  <tbody>
                    {detail.results.map((r: any) => {
                      const prev = compare?.results?.find((x: any) => x.case_id === r.case_id)
                      const blockedReason =
                        ['blocked', 'skipped', 'failed', 'error'].includes(String(r.status || '').toLowerCase())
                          ? [r.failure_kind, r.message].filter(Boolean).join(' — ') || '—'
                          : '—'
                      return (
                        <tr key={r.id} className="border-b border-border/70 align-top">
                          <td className="py-2 font-medium">{r.case_id}</td>
                          <td><Badge className={statusBadge(r.status)}>{r.status}</Badge></td>
                          <td className="text-xs">{r.failure_kind || '—'}</td>
                          <td className="text-xs max-w-xs whitespace-pre-wrap">{blockedReason}</td>
                          <td className="text-xs max-w-md">
                            <div className="text-muted">E: {r.expected || '—'}</div>
                            <div>A: {r.actual || r.message || '—'}</div>
                          </td>
                          <td>{r.duration_s ? `${r.duration_s.toFixed(1)}s` : '—'}</td>
                          <td>
                            {(r.status === 'failed' || r.status === 'blocked' || r.status === 'error') && (
                              <Button size="sm" variant="secondary" disabled={artifactLoading} onClick={() => openFailLogs(r.case_id)}>
                                Fail logs
                              </Button>
                            )}
                          </td>
                          {compare && (
                            <td>{prev ? <Badge className={statusBadge(prev.status)}>{prev.status}</Badge> : '—'}</td>
                          )}
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      </div>

      {artifactModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={() => setArtifactModal(null)}>
          <div
            className="max-h-[85vh] w-full max-w-3xl overflow-auto rounded-xl border border-border bg-surface p-4 shadow-xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="mb-3 flex items-start justify-between gap-3">
              <div>
                <div className="font-display text-lg font-bold">{artifactModal.case_id} fail logs</div>
                <div className="text-xs text-muted">
                  {artifactModal.run_id} · {artifactModal.status || 'n/a'} · {artifactModal.failure_kind || '—'}
                </div>
              </div>
              <Button size="sm" variant="secondary" onClick={() => setArtifactModal(null)}>Close</Button>
            </div>
            <div className="mb-3 text-sm whitespace-pre-wrap rounded-lg border border-border bg-slate-50 dark:bg-slate-950 p-3">
              {artifactModal.message || 'No message'}
            </div>
            {artifactModal.fail_log && (
              <pre className="mb-3 max-h-56 overflow-auto rounded-lg bg-slate-50 dark:bg-slate-950 p-3 text-xs whitespace-pre-wrap">
                {artifactModal.fail_log}
              </pre>
            )}
            <div className="space-y-2">
              <div className="text-sm font-semibold">Artifacts</div>
              {(artifactModal.files || []).length === 0 && (
                <div className="text-xs text-muted">No artifact files under data/artifacts for this case yet.</div>
              )}
              {(artifactModal.files || []).map((f: any) => {
                const href = api.caseArtifactUrl(artifactModal.run_id, artifactModal.case_id, f.name)
                const isPng = String(f.name).toLowerCase().endsWith('.png')
                return (
                  <div key={f.name} className="rounded-lg border border-border p-3">
                    <a className="text-sm font-medium underline" href={href} target="_blank" rel="noreferrer">
                      {f.name}
                    </a>
                    <span className="ml-2 text-xs text-muted">{f.size} bytes</span>
                    {isPng && (
                      <div className="mt-2">
                        <img src={href} alt={f.name} className="max-h-72 rounded border border-border" />
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
