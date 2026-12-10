import { useEffect, useMemo, useRef, useState } from 'react'
import { Check, Download, Edit3, FileSpreadsheet, HelpCircle, RefreshCw, Trash2 } from 'lucide-react'
import {
  api,
  withProject,
  type AutomationIdReconcileReport,
  type AutomationIdReviewItem,
  type AutomationIdReviewResponse,
} from '@/lib/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { AlertBanner } from '@/components/ui/card'

type Props = {
  platform: string
  projectId: number | undefined
  onChanged?: () => void
}

const STAGE_LABEL: Record<string, { label: string; tone: string }> = {
  runtime_verified: { label: 'Runtime Verified', tone: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300' },
  implemented_unverified: { label: 'Figma / Dev (Unverified)', tone: 'bg-sky-500/15 text-sky-700 dark:text-sky-300' },
  proposed: { label: 'Proposed', tone: 'bg-amber-500/15 text-amber-700 dark:text-amber-300' },
}

const REVIEW_LABEL: Record<string, string> = {
  pending_review: 'Pending Review',
  approved: 'Approved',
  change_requested: 'Change Requested',
  removed: 'Removed',
  needs_clarification: 'Needs Clarification',
}

export function AutomationIdReviewPanel({ platform, projectId, onChanged }: Props) {
  const [data, setData] = useState<AutomationIdReviewResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [busyId, setBusyId] = useState<number | null>(null)
  const [search, setSearch] = useState('')
  const [flowFilter, setFlowFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [changeTarget, setChangeTarget] = useState<AutomationIdReviewItem | null>(null)
  const [replacementId, setReplacementId] = useState('')
  const [reviewNotes, setReviewNotes] = useState('')
  const [reconcileReport, setReconcileReport] = useState<AutomationIdReconcileReport | null>(null)
  const [reconciling, setReconciling] = useState(false)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = async () => {
    if (!projectId) return
    setLoading(true)
    setError(null)
    try {
      const res = await api.automationIdReview(platform)
      setData(res)
    } catch (e: any) {
      setError(String(e?.message || e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    setReconcileReport(null)
    load()
  }, [projectId, platform])

  const handleReconcileUpload = async (file: File | undefined) => {
    if (!file) return
    setReconciling(true)
    setError(null)
    setMessage(null)
    try {
      const rep = await api.reconcileAutomationIds(file, platform)
      setReconcileReport(rep)
      setMessage(
        `Reconciled ${file.name}: ${rep.summary.matched_occurrences}/${rep.summary.expected_occurrences} ID occurrences matched (${rep.summary.missing_count} missing, ${rep.summary.extra_count} extra).`,
      )
    } catch (e: any) {
      setError(String(e?.message || e))
    } finally {
      setReconciling(false)
      if (fileInputRef.current) fileInputRef.current.value = ''
    }
  }

  const downloadReconcileCsv = () => {
    if (!reconcileReport) return
    const esc = (v: unknown) => `"${String(v ?? '').replaceAll('"', '""')}"`
    const header = [
      'Module',
      'Flow',
      'Screen Name',
      'Figma Node ID',
      'Expected',
      'Fetched',
      'Matched',
      'Missing IDs',
      'Extra IDs',
      'Same-Screen Duplicates',
      'Status',
      'Mismatch Reason',
    ].join(',')
    const lines = reconcileReport.screens.map((r) =>
      [
        r.module_name || '',
        r.flow_name || '',
        r.screen_name,
        r.figma_node_id || '',
        r.expected_count,
        r.fetched_count,
        r.matched_count,
        r.missing_ids.map((m) => m.automation_id).join('; '),
        r.extra_ids.map((e) => e.automation_id).join('; '),
        r.same_screen_duplicates.join('; '),
        r.status,
        r.mismatch_reasons.join(' | '),
      ]
        .map(esc)
        .join(','),
    )
    const blob = new Blob([`\uFEFF${header}\n${lines.join('\n')}`], { type: 'text/csv;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `automation_id_reconciliation_${platform}.csv`
    a.click()
    URL.revokeObjectURL(url)
  }

  const flowOptions = useMemo(() => {
    const set = new Set<string>()
    for (const item of data?.items || []) {
      if (item.flow_name) set.add(item.flow_name)
    }
    return [...set]
  }, [data])

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return (data?.items || []).filter((r) => {
      if (flowFilter && r.flow_name !== flowFilter) return false
      if (statusFilter && r.review_status !== statusFilter) return false
      if (!q) return true
      return (
        r.automation_id.toLowerCase().includes(q) ||
        (r.screen_name || '').toLowerCase().includes(q) ||
        (r.figma_element_name || '').toLowerCase().includes(q) ||
        (r.flow_name || '').toLowerCase().includes(q)
      )
    })
  }, [data, search, flowFilter, statusFilter])

  const submitDecision = async (
    item: AutomationIdReviewItem,
    decision: 'approved' | 'change_requested' | 'removed' | 'needs_clarification',
    opts?: { replacement_id?: string; notes?: string; create_clarification?: boolean },
  ) => {
    setBusyId(item.locator_id)
    setError(null)
    setMessage(null)
    try {
      const res = await api.submitAutomationIdFeedback([
        {
          locator_id: item.locator_id,
          decision,
          replacement_id: opts?.replacement_id,
          notes: opts?.notes,
          create_clarification: opts?.create_clarification,
        },
      ])
      if (res.errors?.length) {
        setError(res.errors.map((e: any) => e.error).join('; '))
      } else {
        setMessage(
          `Saved "${REVIEW_LABEL[decision]}" for ${item.automation_id}` +
            (res.clarifications_created ? ' (QA clarification opened).' : '.'),
        )
        setChangeTarget(null)
        setReplacementId('')
        setReviewNotes('')
        await load()
        onChanged?.()
      }
    } catch (e: any) {
      setError(String(e?.message || e))
    } finally {
      setBusyId(null)
    }
  }

  return (
    <div className="rounded-xl border border-border bg-card p-4 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-foreground">
            Dev Mode Automation ID Review (Spreadsheet Feedback)
          </h3>
          <p className="text-xs text-muted-foreground">
            Review exact Figma Dev Mode annotations (<code className="font-mono">Automation ID: ...</code>).
            Approve, request an exact replacement ID, mark removed, or flag for QA clarification — without
            claiming Appium runtime verification.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={fileInputRef}
            type="file"
            accept=".xlsm,.xlsx,.csv"
            className="hidden"
            onChange={(e) => handleReconcileUpload(e.target.files?.[0])}
          />
          <Button
            size="sm"
            variant="accent"
            disabled={reconciling}
            onClick={() => fileInputRef.current?.click()}
          >
            <FileSpreadsheet className="h-3.5 w-3.5 mr-1.5" />
            {reconciling ? 'Reconciling...' : 'Reconcile Excel'}
          </Button>
          <Button size="sm" variant="secondary" onClick={load} disabled={loading}>
            <RefreshCw className="h-3.5 w-3.5 mr-1.5" />
            Refresh
          </Button>
          <a
            href={withProject(`/api/locators/automation-id-review/export?platform=${encodeURIComponent(platform)}`)}
            className="inline-flex items-center rounded-md border border-border bg-background px-3 py-1.5 text-xs font-medium hover:bg-muted"
          >
            <Download className="h-3.5 w-3.5 mr-1.5" />
            Export CSV
          </a>
        </div>
      </div>

      {message && <AlertBanner tone="success" message={message} />}
      {error && <AlertBanner tone="error" message={error} />}

      {reconcileReport && (
        <div className="rounded-lg border border-sky-500/30 bg-sky-500/5 p-3 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-semibold text-foreground">
              Screen-Wise Excel Reconciliation Report ({reconcileReport.summary.matched_occurrences}/
              {reconcileReport.summary.expected_occurrences} Matched ·{' '}
              {reconcileReport.summary.fetched_unique_ids}/{reconcileReport.summary.expected_unique_ids}{' '}
              Unique IDs)
            </div>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="secondary" onClick={downloadReconcileCsv}>
                <Download className="h-3.5 w-3.5 mr-1" />
                Download Reconciliation CSV
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setReconcileReport(null)}>
                Close
              </Button>
            </div>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-2 text-xs">
            <div className="rounded border border-border bg-card p-2">
              <div className="text-muted-foreground">Expected IDs</div>
              <div className="font-semibold">{reconcileReport.summary.expected_occurrences}</div>
            </div>
            <div className="rounded border border-border bg-card p-2">
              <div className="text-muted-foreground">Fetched IDs</div>
              <div className="font-semibold">{reconcileReport.summary.fetched_occurrences}</div>
            </div>
            <div className="rounded border border-border bg-card p-2">
              <div className="text-muted-foreground">Matched</div>
              <div className="font-semibold text-emerald-600 dark:text-emerald-400">
                {reconcileReport.summary.matched_occurrences}
              </div>
            </div>
            <div className="rounded border border-border bg-card p-2">
              <div className="text-muted-foreground">Missing IDs</div>
              <div className="font-semibold text-rose-600 dark:text-rose-400">
                {reconcileReport.summary.missing_count}
              </div>
            </div>
            <div className="rounded border border-border bg-card p-2">
              <div className="text-muted-foreground">Extra IDs</div>
              <div className="font-semibold">{reconcileReport.summary.extra_count}</div>
            </div>
            <div className="rounded border border-border bg-card p-2">
              <div className="text-muted-foreground">Same-Screen Dup</div>
              <div className="font-semibold">{reconcileReport.summary.same_screen_duplicate_count}</div>
            </div>
            <div className="rounded border border-border bg-card p-2">
              <div className="text-muted-foreground">Reused States</div>
              <div className="font-semibold">{reconcileReport.summary.legitimate_reused_id_count}</div>
            </div>
            <div className="rounded border border-border bg-card p-2">
              <div className="text-muted-foreground">Discrepancies</div>
              <div className="font-semibold">{reconcileReport.summary.discrepancy_screens}</div>
            </div>
          </div>

          <div className="overflow-x-auto max-h-72 overflow-y-auto rounded border border-border bg-card">
            <table className="w-full text-xs">
              <thead className="bg-muted/60 sticky top-0 text-left">
                <tr>
                  <th className="p-2 font-medium">Screen / Flow</th>
                  <th className="p-2 font-medium">Node</th>
                  <th className="p-2 font-medium text-right">Expected</th>
                  <th className="p-2 font-medium text-right">Fetched</th>
                  <th className="p-2 font-medium text-right">Matched</th>
                  <th className="p-2 font-medium">Status</th>
                  <th className="p-2 font-medium">Missing / Extra / Mismatch Reason</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/60">
                {reconcileReport.screens.map((sc, idx) => (
                  <tr key={`${sc.screen_id ?? sc.screen_name}-${idx}`} className="hover:bg-muted/20">
                    <td className="p-2">
                      <div className="font-medium">{sc.screen_name}</div>
                      {sc.flow_name && (
                        <div className="text-[11px] text-muted-foreground">{sc.flow_name}</div>
                      )}
                    </td>
                    <td className="p-2 font-mono text-[11px]">{sc.figma_node_id || '—'}</td>
                    <td className="p-2 text-right">{sc.expected_count}</td>
                    <td className="p-2 text-right">{sc.fetched_count}</td>
                    <td className="p-2 text-right font-medium">{sc.matched_count}</td>
                    <td className="p-2">
                      <Badge className="text-[10px]">{sc.status}</Badge>
                    </td>
                    <td className="p-2 text-[11px]">
                      {sc.mismatch_reasons.length > 0 ? sc.mismatch_reasons.join('; ') : '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {data && (
        <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-2 text-xs">
          <div className="rounded-lg border border-border p-2">
            <div className="text-muted-foreground">Total IDs</div>
            <div className="text-base font-semibold">{data.summary.total}</div>
          </div>
          <div className="rounded-lg border border-border p-2">
            <div className="text-muted-foreground">Unique IDs</div>
            <div className="text-base font-semibold">{data.summary.unique_ids}</div>
          </div>
          <div className="rounded-lg border border-border p-2">
            <div className="text-muted-foreground">Shared States</div>
            <div className="text-base font-semibold text-sky-600 dark:text-sky-400">
              {data.summary.shared_across_screens}
            </div>
          </div>
          <div className="rounded-lg border border-border p-2">
            <div className="text-muted-foreground">Same-Screen Dup</div>
            <div className="text-base font-semibold text-rose-600 dark:text-rose-400">
              {data.summary.same_screen_duplicates}
            </div>
          </div>
          <div className="rounded-lg border border-border p-2">
            <div className="text-muted-foreground">Approved</div>
            <div className="text-base font-semibold text-emerald-600 dark:text-emerald-400">
              {data.summary.approved}
            </div>
          </div>
          <div className="rounded-lg border border-border p-2">
            <div className="text-muted-foreground">Change Req</div>
            <div className="text-base font-semibold text-amber-600 dark:text-amber-400">
              {data.summary.change_requested}
            </div>
          </div>
          <div className="rounded-lg border border-border p-2">
            <div className="text-muted-foreground">Clarification</div>
            <div className="text-base font-semibold">{data.summary.needs_clarification}</div>
          </div>
          <div className="rounded-lg border border-border p-2">
            <div className="text-muted-foreground">Runtime Verified</div>
            <div className="text-base font-semibold">{data.summary.runtime_verified}</div>
          </div>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <Input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search Automation ID, screen, element..."
          className="h-8 w-64 text-xs"
        />
        <select
          value={flowFilter}
          onChange={(e) => setFlowFilter(e.target.value)}
          className="h-8 rounded-md border border-border bg-background px-2 text-xs"
        >
          <option value="">All Flows</option>
          {flowOptions.map((f) => (
            <option key={f} value={f}>
              {f}
            </option>
          ))}
        </select>
        <select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="h-8 rounded-md border border-border bg-background px-2 text-xs"
        >
          <option value="">All Review Statuses</option>
          <option value="pending_review">Pending Review</option>
          <option value="approved">Approved</option>
          <option value="change_requested">Change Requested</option>
          <option value="removed">Removed</option>
          <option value="needs_clarification">Needs Clarification</option>
        </select>
        <span className="text-xs text-muted-foreground ml-auto">
          Showing {filtered.length} of {data?.items.length || 0}
        </span>
      </div>

      {changeTarget && (
        <div className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 space-y-2">
          <div className="text-xs font-semibold">
            Request Exact Replacement ID for{' '}
            <code className="font-mono text-primary">{changeTarget.automation_id}</code> (
            {changeTarget.screen_name})
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Input
              value={replacementId}
              onChange={(e) => setReplacementId(e.target.value)}
              placeholder="Exact replacement Automation ID..."
              className="h-8 w-64 text-xs font-mono"
            />
            <Input
              value={reviewNotes}
              onChange={(e) => setReviewNotes(e.target.value)}
              placeholder="Reason / dev note (optional)"
              className="h-8 flex-1 min-w-48 text-xs"
            />
            <Button
              size="sm"
              disabled={!replacementId.trim() || busyId === changeTarget.locator_id}
              onClick={() =>
                submitDecision(changeTarget, 'change_requested', {
                  replacement_id: replacementId.trim(),
                  notes: reviewNotes.trim() || undefined,
                })
              }
            >
              Save Replacement
            </Button>
            <Button size="sm" variant="secondary" onClick={() => setChangeTarget(null)}>
              Cancel
            </Button>
          </div>
        </div>
      )}

      <div className="overflow-x-auto max-h-[420px] overflow-y-auto border border-border rounded-lg">
        <table className="w-full text-xs">
          <thead className="bg-muted/60 sticky top-0 text-left">
            <tr>
              <th className="p-2 font-medium">Flow / Screen</th>
              <th className="p-2 font-medium">Element</th>
              <th className="p-2 font-medium">Exact Automation ID</th>
              <th className="p-2 font-medium">Lifecycle</th>
              <th className="p-2 font-medium">Reuse / Conflict</th>
              <th className="p-2 font-medium">Review Status</th>
              <th className="p-2 font-medium text-right">Feedback</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border/60">
            {filtered.map((r) => {
              const stage = STAGE_LABEL[r.lifecycle_stage] || STAGE_LABEL.proposed
              const isBusy = busyId === r.locator_id
              return (
                <tr key={r.locator_id} className="hover:bg-muted/20">
                  <td className="p-2">
                    <div className="font-medium">{r.screen_name || '—'}</div>
                    {r.flow_name && (
                      <div className="text-[11px] text-muted-foreground">{r.flow_name}</div>
                    )}
                  </td>
                  <td className="p-2">
                    <div>{r.figma_element_name || r.element_key}</div>
                    {r.figma_element_node_id && (
                      <div className="text-[10px] font-mono text-muted-foreground">
                        {r.figma_element_node_id}
                      </div>
                    )}
                  </td>
                  <td className="p-2 font-mono text-[11px]">
                    <div className="font-semibold text-foreground">{r.automation_id}</div>
                    {r.review_replacement_id && (
                      <div className="text-amber-600 dark:text-amber-400">
                        → {r.review_replacement_id}
                      </div>
                    )}
                  </td>
                  <td className="p-2">
                    <span className={`inline-flex rounded px-1.5 py-0.5 text-[10px] font-medium ${stage.tone}`}>
                      {stage.label}
                    </span>
                  </td>
                  <td className="p-2">
                    {r.same_screen_duplicate ? (
                      <Badge className="text-[10px] bg-rose-500/15 text-rose-700 dark:text-rose-300 border-rose-500/30">
                        Same-Screen Dup
                      </Badge>
                    ) : r.shared_across_screens ? (
                      <Badge className="text-[10px]">
                        Shared ({r.shared_screen_count} states)
                      </Badge>
                    ) : (
                      <span className="text-muted-foreground">Unique</span>
                    )}
                  </td>
                  <td className="p-2">
                    <Badge className="text-[10px]">
                      {REVIEW_LABEL[r.review_status] || r.review_status}
                    </Badge>
                  </td>
                  <td className="p-2 text-right">
                    <div className="inline-flex items-center gap-1">
                      <Button
                        size="sm"
                        variant="ghost"
                        className="h-6 px-1.5"
                        title="Approve"
                        disabled={isBusy}
                        onClick={() => submitDecision(r, 'approved')}
                      >
                        <Check className="h-3.5 w-3.5 text-emerald-600" />
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        className="h-6 px-1.5"
                        title="Change with exact replacement ID"
                        disabled={isBusy}
                        onClick={() => {
                          setChangeTarget(r)
                          setReplacementId(r.review_replacement_id || r.automation_id)
                          setReviewNotes(r.review_notes || '')
                        }}
                      >
                        <Edit3 className="h-3.5 w-3.5 text-amber-600" />
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        className="h-6 px-1.5"
                        title="Remove"
                        disabled={isBusy}
                        onClick={() => submitDecision(r, 'removed')}
                      >
                        <Trash2 className="h-3.5 w-3.5 text-rose-600" />
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        className="h-6 px-1.5"
                        title="Needs clarification (opens QA clarification)"
                        disabled={isBusy}
                        onClick={() =>
                          submitDecision(r, 'needs_clarification', { create_clarification: true })
                        }
                      >
                        <HelpCircle className="h-3.5 w-3.5 text-sky-600" />
                      </Button>
                    </div>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}
