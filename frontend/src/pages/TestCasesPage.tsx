import { useEffect, useMemo, useState } from 'react'
import { ClearModuleDataButton } from '@/components/ClearModuleDataButton'
import { AiActionButton } from '@/components/AiActionButton'
import { useNavigate, useSearchParams } from 'react-router-dom'
import {
  CheckCircle2,
  FileSpreadsheet,
  Filter,
  ListChecks,
  Pencil,
  Search,
  Sparkles,
  Wrench,
  X,
  ArrowRight,
  Layers,
  ShieldCheck,
  Clock,
} from 'lucide-react'
import { api, type TestCase } from '@/lib/api'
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
import { selectedCasesKey, useProject } from '@/lib/project'
import { loadWorkflowContext, saveWorkflowContext } from '@/lib/workflowContext'

export function TestCasesPage() {
  const { project, refresh: refreshProjects } = useProject()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const [items, setItems] = useState<TestCase[]>([])
  const [modules, setModules] = useState<string[]>([])
  const [total, setTotal] = useState(0)
  const [coverageSummary, setCoverageSummary] = useState<any | null>(null)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [approvalFilter, setApprovalFilter] = useState<string>('')
  const [busy, setBusy] = useState(false)
  const [generating, setGenerating] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [rejections, setRejections] = useState<{ case_id: string; reasons: string[] }[]>([])

  const [detail, setDetail] = useState<TestCase | null>(null)
  const [editMode, setEditMode] = useState(false)
  const [editForm, setEditForm] = useState<Partial<TestCase>>({})
  const [checks, setChecks] = useState<any[]>([])

  const filters = useMemo(
    () => ({
      q: params.get('q') || '',
      module: params.get('module') || '',
      status: params.get('status') || '',
      has_script: params.get('has_script') || '',
      page: Number(params.get('page') || 1),
    }),
    [params],
  )

  const load = async () => {
    setError(null)
    const [data, cov] = await Promise.all([
      api.testCases({
        q: filters.q || undefined,
        module: filters.module || undefined,
        status: filters.status || undefined,
        has_script: filters.has_script === '' ? undefined : filters.has_script === 'true',
        page: filters.page,
        page_size: 50,
      }),
      api.coverageReport().catch(() => null),
    ])
    setItems(data.items)
    setModules(data.modules)
    setTotal(data.total)
    setCoverageSummary(cov)
  }

  useEffect(() => {
    load().catch((e) => setError(String(e.message || e)))
  }, [project?.id, filters.q, filters.module, filters.status, filters.has_script, filters.page])

  const visibleItems = useMemo(() => {
    if (!approvalFilter) return items
    return items.filter((row) => (row.approval_status || 'draft') === approvalFilter)
  }, [items, approvalFilter])

  const pageStats = useMemo(() => {
    const approved = items.filter((i) => i.approval_status === 'approved').length
    const draft = items.filter((i) => (i.approval_status || 'draft') === 'draft').length
    const scripted = items.filter((i) => i.has_script).length
    return { approved, draft, scripted }
  }, [items])

  const updateParam = (key: string, value: string) => {
    const next = new URLSearchParams(params)
    if (!value) next.delete(key)
    else next.set(key, value)
    if (key !== 'page') next.set('page', '1')
    setParams(next)
  }

  const openDetail = async (row: TestCase) => {
    setDetail(row)
    setEditMode(false)
    setEditForm({
      title: row.title || '',
      module: row.module || '',
      priority: row.priority || '',
      test_type: row.test_type || '',
      preconditions: row.preconditions || '',
      steps: row.steps || '',
      expected_result: row.expected_result || '',
    })
    setChecks([])
    try {
      const ch = await api.elementChecks(row.case_id)
      setChecks(ch || [])
    } catch {
      setChecks([])
    }
  }

  const onSaveEdit = async () => {
    if (!detail) return
    setBusy(true)
    setError(null)
    try {
      const updated = await api.updateTestCase(detail.case_id, editForm)
      setDetail(updated)
      setEditMode(false)
      setMessage(`Updated test case ${updated.case_id}.`)
      await load()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const onImport = async (file?: File | null) => {
    if (!file) return
    setBusy(true)
    setMessage(null)
    setError(null)
    try {
      const result = await api.importSuite(file)
      setMessage(
        result.duplicate
          ? `${project?.name}: ${result.message}`
          : `Imported into ${project?.name}: ${result.test_cases_upserted} test cases, ${result.element_checks_upserted} checks, ${result.locators_imported} locators`,
      )
      await load()
      await refreshProjects()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const onGeneratePreview = async () => {
    setGenerating(true)
    setMessage(null)
    setError(null)
    try {
      const result = await api.generateTestCases({ dry_run: true, limit: 25 })
      const sample = result.candidates[0]
      setMessage(
        sample
          ? `${result.message} · preview sample ${sample.case_id}: ${sample.title} (${sample.target_screen})`
          : result.message,
      )
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setGenerating(false)
    }
  }

  const onGenerateApply = async () => {
    setGenerating(true)
    setMessage(null)
    setError(null)
    try {
      const preview = await api.generateTestCases({ dry_run: true })
      const count = preview.candidate_count
      if (count === 0) {
        setMessage(preview.message || 'No new draft candidates to insert.')
        return
      }
      const capNote = count >= 500 ? ' (capped at 500 per run when limit omitted)' : ''
      const ok = window.confirm(
        `Insert ${count} additive draft test case(s) from Figma screens/elements/nav flows?${capNote} Existing cases, IDs, and approvals are never overwritten.`,
      )
      if (!ok) {
        setMessage(`Cancelled — preview had ${count} candidate(s).`)
        return
      }
      const result = await api.generateTestCases({ dry_run: false })
      const sampleId = result.inserted_case_ids[0]
      setMessage(sampleId ? `${result.message} · sample ${sampleId}` : result.message)
      await load()
      await refreshProjects()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setGenerating(false)
    }
  }

  const contextScreenIds = loadWorkflowContext(project?.id).screenIds
  const aiScope = contextScreenIds.length === 1 ? { screen_id: contextScreenIds[0] } : {}

  const onGenerateSelected = async () => {
    const saved = loadWorkflowContext(project?.id)
    setGenerating(true)
    setMessage(null)
    setError(null)
    try {
      const result = await api.generateTestCases({
        dry_run: false,
        screen_ids: saved.screenIds.length ? saved.screenIds : undefined,
        categories: ['navigation', 'functional', 'ui', 'additional'],
      })
      setMessage(result.message)
      await load()
      await refreshProjects()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setGenerating(false)
    }
  }

  const onFixGaps = async () => {
    setGenerating(true)
    setMessage(null)
    setError(null)
    try {
      const result = await api.generateTestCases({
        dry_run: false,
        fix_gaps_only: true,
        categories: ['navigation', 'functional', 'ui', 'additional'],
      })
      setMessage(result.message)
      await load()
      await refreshProjects()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setGenerating(false)
    }
  }

  const onApprove = async (approveAll: boolean) => {
    setBusy(true)
    setMessage(null)
    setError(null)
    setRejections([])
    try {
      const res = await api.approveTestCases(
        approveAll ? { approve_all_drafts: true, status: 'approved' } : { case_ids: [...selected], status: 'approved' },
      )
      const rejected = res.nav_path_rejected ?? []
      setMessage(res.message)
      setRejections(rejected.map((r) => ({ case_id: r.case_id, reasons: r.reasons })))
      if (!approveAll) setSelected(new Set(rejected.map((r) => r.case_id)))
      await load()
      await refreshProjects()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const toggle = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const toggleAll = () => {
    if (selected.size === visibleItems.length && visibleItems.length > 0) setSelected(new Set())
    else setSelected(new Set(visibleItems.map((i) => i.case_id)))
  }

  const transferSelection = (goToScripts = false) => {
    const ids = [...selected]
    localStorage.setItem(selectedCasesKey(project?.id), JSON.stringify(ids))
    saveWorkflowContext(project?.id, { caseIds: ids })
    setMessage(`Transferred ${ids.length} test case(s) to Scripts & Execution workflow context.`)
    if (goToScripts) navigate('/scripts')
  }

  const totalProjectCases = project?.counts?.test_cases ?? total
  const totalProjectApproved = project?.counts?.approved_cases ?? pageStats.approved

  return (
    <div className="space-y-6">
      <PageHeader
        title="Test Cases"
        subtitle={
          <>
            Suite repository for <span className="font-semibold text-navy-950 dark:text-white">{project?.name}</span> ·
            additive generation preserves existing IDs, approvals, and execution history.
          </>
        }
        actions={
          <>
            <AiActionButton module="test_case_review" action="review_test_cases" label="Review Test Cases" body={aiScope} onChanged={() => load()} />
            <AiActionButton module="test_case_review" action="improve_test_cases" label="Improve Test Cases" body={aiScope} onChanged={() => load()} />
            <AiActionButton module="test_case_review" action="fix_coverage_gaps" label="Fix Coverage Gaps" body={aiScope} onChanged={() => load()} />
            <ClearModuleDataButton module="test_cases" />
            <label className="inline-flex items-center">
              <input
                type="file"
                accept=".xlsx,.csv,.json"
                className="hidden"
                onChange={(e) => onImport(e.target.files?.[0])}
              />
              <span className="inline-flex h-9 cursor-pointer items-center gap-1.5 rounded-lg border border-border bg-surface px-3.5 text-xs font-semibold text-navy-900 dark:text-slate-100 hover:bg-slate-50 dark:hover:bg-slate-800 transition">
                <FileSpreadsheet className="h-3.5 w-3.5" />
                {busy ? 'Importing…' : 'Import Suite'}
              </span>
            </label>
            <Button size="sm" variant="secondary" disabled={generating || busy} onClick={onGeneratePreview}>
              Preview
            </Button>
            <Button size="sm" variant="secondary" disabled={generating || busy} onClick={onGenerateSelected}>
              Generate Selected
            </Button>
            <Button size="sm" variant="accent" disabled={generating || busy} onClick={onGenerateApply}>
              <Sparkles className="h-3.5 w-3.5" />
              Generate All
            </Button>
            <Button size="sm" variant="secondary" disabled={generating || busy} onClick={onFixGaps}>
              <Wrench className="h-3.5 w-3.5" />
              Fix Coverage Gaps
            </Button>
            <Button size="sm" disabled={busy || generating} onClick={() => onApprove(selected.size === 0)}>
              <CheckCircle2 className="h-3.5 w-3.5" />
              {selected.size ? `Approve Selected (${selected.size})` : 'Approve All Drafts'}
            </Button>
          </>
        }
      />

      {error && <AlertBanner tone="error" message={error} />}
      {message && <AlertBanner tone={rejections.length ? 'warning' : 'info'} message={message} />}
      {rejections.length > 0 && (
        <AlertBanner
          tone="warning"
          title={`${rejections.length} case(s) not approved — NAV-PATH-001 needs a complete launch-to-target path with no pending QA navigation questions`}
          message={
            <ul className="mt-1 max-h-40 overflow-y-auto space-y-0.5 text-xs">
              {rejections.slice(0, 50).map((r) => (
                <li key={r.case_id}>
                  <strong>{r.case_id}</strong>: {r.reasons.join('; ')}
                </li>
              ))}
              {rejections.length > 50 && <li>+{rejections.length - 50} more</li>}
            </ul>
          }
          action={
            <Button size="sm" variant="secondary" onClick={() => navigate('/clarifications')}>
              Open QA Clarifications
            </Button>
          }
        />
      )}

      {/* KPI Summary Strip */}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        <KpiCard
          label="Total Cases"
          value={totalProjectCases}
          hint={`${total} matching current filter`}
          icon={<ListChecks className="h-4 w-4" />}
          onClick={() => {
            setApprovalFilter('')
            updateParam('status', '')
          }}
        />
        <KpiCard
          label="Approved"
          value={totalProjectApproved}
          hint="Cleared for automation pipeline"
          tone="pass"
          icon={<ShieldCheck className="h-4 w-4" />}
          onClick={() => setApprovalFilter(approvalFilter === 'approved' ? '' : 'approved')}
          active={approvalFilter === 'approved'}
        />
        <KpiCard
          label="Draft (Page)"
          value={pageStats.draft}
          hint="Pending QA review"
          tone={pageStats.draft > 0 ? 'blocked' : 'default'}
          icon={<Clock className="h-4 w-4" />}
          onClick={() => setApprovalFilter(approvalFilter === 'draft' ? '' : 'draft')}
          active={approvalFilter === 'draft'}
        />
        <KpiCard
          label="With Scripts"
          value={project?.counts?.scripts ?? pageStats.scripted}
          hint="Linked Appium Python files"
          tone="accent"
          onClick={() => updateParam('has_script', filters.has_script === 'true' ? '' : 'true')}
          active={filters.has_script === 'true'}
        />
        <KpiCard
          label="Modules"
          value={modules.length}
          hint={
            coverageSummary?.total_screens != null
              ? `${coverageSummary.screens_with_cases ?? 0}/${coverageSummary.total_screens} screens covered`
              : 'Distinct feature modules'
          }
          icon={<Layers className="h-4 w-4" />}
        />
      </div>

      {/* Filters & Bulk Action Bar */}
      <SectionCard bodyClassName="p-4 space-y-3">
        <div className="grid sm:grid-cols-2 lg:grid-cols-5 gap-2.5">
          <div className="relative lg:col-span-2">
            <Search className="h-4 w-4 text-muted absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
            <Input
              className="pl-9"
              placeholder="Search Case ID, title, module…"
              value={filters.q}
              onChange={(e) => updateParam('q', e.target.value)}
            />
          </div>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={filters.module}
            onChange={(e) => updateParam('module', e.target.value)}
          >
            <option value="">All modules ({modules.length})</option>
            {modules.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </select>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={filters.status}
            onChange={(e) => updateParam('status', e.target.value)}
          >
            <option value="">All execution statuses</option>
            {['pending', 'passed', 'failed', 'blocked', 'skipped', 'error'].map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={filters.has_script}
            onChange={(e) => updateParam('has_script', e.target.value)}
          >
            <option value="">Script: Any</option>
            <option value="true">Has script</option>
            <option value="false">No script yet</option>
          </select>
        </div>

        {selected.size > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-blue-200 bg-blue-50/70 dark:border-blue-900/60 dark:bg-blue-950/30 px-3.5 py-2 text-xs">
            <span className="font-semibold text-blue-950 dark:text-blue-100">
              {selected.size} test case(s) selected
            </span>
            <div className="flex flex-wrap items-center gap-2">
              <Button size="sm" variant="secondary" disabled={busy} onClick={() => onApprove(false)}>
                Approve Selected
              </Button>
              <Button size="sm" variant="secondary" onClick={() => transferSelection(false)}>
                Save to Context
              </Button>
              <Button size="sm" variant="accent" onClick={() => transferSelection(true)}>
                Generate Scripts for Selection
                <ArrowRight className="h-3.5 w-3.5" />
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setSelected(new Set())}>
                Clear
              </Button>
            </div>
          </div>
        )}
      </SectionCard>

      {/* Table */}
      <SectionCard bodyClassName="p-0">
        {visibleItems.length === 0 ? (
          <div className="p-6">
            <EmptyState
              icon={<Filter className="h-7 w-7" />}
              title="No test cases match these filters"
              description="Clear your search filters, import an Excel/CSV suite, or generate cases from Figma screens."
              action={
                <Button variant="accent" onClick={onGenerateApply} disabled={generating}>
                  Generate Test Cases from Figma
                </Button>
              }
            />
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-slate-50/80 dark:bg-slate-900/50 border-b border-border">
                <tr className="text-left text-xs uppercase tracking-wide text-muted">
                  <th className="p-3 w-10">
                    <input
                      type="checkbox"
                      aria-label="Select all visible test cases"
                      checked={selected.size === visibleItems.length && visibleItems.length > 0}
                      onChange={toggleAll}
                    />
                  </th>
                  <th className="py-3 pr-3">Case ID</th>
                  <th className="py-3 pr-3">Module</th>
                  <th className="py-3 pr-3">Title</th>
                  <th className="py-3 pr-3">Type / Priority</th>
                  <th className="py-3 pr-3">Approval</th>
                  <th className="py-3 pr-3">Readiness</th>
                  <th className="py-3 pr-3">Android</th>
                  <th className="py-3 pr-4 text-right">Script</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/70">
                {visibleItems.map((row) => (
                  <tr
                    key={row.case_id}
                    className={cn(
                      'hover:bg-slate-50/80 dark:hover:bg-slate-900/40 transition',
                      selected.has(row.case_id) && 'bg-blue-50/40 dark:bg-blue-950/20',
                    )}
                  >
                    <td className="p-3">
                      <input
                        type="checkbox"
                        aria-label={`Select ${row.case_id}`}
                        checked={selected.has(row.case_id)}
                        onChange={() => toggle(row.case_id)}
                      />
                    </td>
                    <td className="py-3 pr-3 font-mono text-xs font-semibold whitespace-nowrap">
                      <button
                        type="button"
                        onClick={() => openDetail(row)}
                        className="text-accent hover:underline"
                      >
                        {row.case_id}
                      </button>
                    </td>
                    <td className="py-3 pr-3 text-xs text-muted whitespace-nowrap">{row.module || '—'}</td>
                    <td className="py-3 pr-3 max-w-md">
                      <button
                        type="button"
                        onClick={() => openDetail(row)}
                        className="text-left font-medium text-navy-950 dark:text-white hover:text-accent line-clamp-1"
                      >
                        {row.title || 'Untitled case'}
                      </button>
                    </td>
                    <td className="py-3 pr-3 text-xs whitespace-nowrap">
                      <span className="text-muted">{row.test_type || '—'}</span>
                      {row.priority && (
                        <span className="ml-1.5 rounded bg-slate-100 dark:bg-slate-800 px-1.5 py-0.5 text-[10px] font-semibold">
                          {row.priority}
                        </span>
                      )}
                    </td>
                    <td className="py-3 pr-3 whitespace-nowrap">
                      <Badge
                        className={statusBadge(
                          row.approval_status === 'approved'
                            ? 'passed'
                            : row.approval_status === 'rejected'
                              ? 'failed'
                              : 'pending',
                        )}
                      >
                        {row.approval_status || 'draft'}
                      </Badge>
                    </td>
                    <td className="py-3 pr-3 text-xs text-muted whitespace-nowrap">
                      {row.automation_readiness || (row.has_script ? 'Scripted' : 'Pending')}
                    </td>
                    <td className="py-3 pr-3 whitespace-nowrap">
                      <Badge className={statusBadge(row.android_status)}>{row.android_status}</Badge>
                    </td>
                    <td className="py-3 pr-4 text-right whitespace-nowrap">
                      <Badge className={statusBadge(row.has_script ? 'passed' : 'skipped')}>
                        {row.has_script ? 'Yes' : 'No'}
                      </Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </SectionCard>

      {/* Pagination */}
      <div className="flex items-center justify-between text-xs text-muted">
        <div>
          Showing page <span className="font-semibold text-navy-950 dark:text-white">{filters.page}</span> ·{' '}
          {total} total matching records
        </div>
        <div className="flex gap-2">
          <Button
            size="sm"
            variant="secondary"
            disabled={filters.page <= 1}
            onClick={() => updateParam('page', String(filters.page - 1))}
          >
            Previous
          </Button>
          <Button
            size="sm"
            variant="secondary"
            disabled={filters.page * 50 >= total}
            onClick={() => updateParam('page', String(filters.page + 1))}
          >
            Next
          </Button>
        </div>
      </div>

      {/* Test Case Detail & Editor Modal */}
      {detail && (
        <div
          className="fixed inset-0 bg-navy-950/50 backdrop-blur-xs z-50 grid place-items-center p-4"
          onClick={() => setDetail(null)}
        >
          <div
            className="max-w-3xl w-full max-h-[88vh] overflow-y-auto rounded-2xl bg-surface border border-border shadow-xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="sticky top-0 z-10 flex items-center justify-between gap-3 border-b border-border bg-surface px-6 py-4">
              <div className="min-w-0">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="font-mono text-sm font-bold text-accent">{detail.case_id}</span>
                  <Badge
                    className={statusBadge(
                      detail.approval_status === 'approved' ? 'passed' : detail.approval_status === 'rejected' ? 'failed' : 'pending',
                    )}
                  >
                    {detail.approval_status || 'draft'}
                  </Badge>
                  <Badge className={statusBadge(detail.android_status)}>Android: {detail.android_status}</Badge>
                </div>
                <div className="text-sm font-semibold text-navy-950 dark:text-white truncate mt-0.5">
                  {detail.title}
                </div>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                {!editMode ? (
                  <Button size="sm" variant="secondary" onClick={() => setEditMode(true)}>
                    <Pencil className="h-3.5 w-3.5" />
                    Edit
                  </Button>
                ) : (
                  <>
                    <Button size="sm" variant="secondary" onClick={() => setEditMode(false)}>
                      Cancel
                    </Button>
                    <Button size="sm" disabled={busy} onClick={onSaveEdit}>
                      {busy ? 'Saving…' : 'Save Changes'}
                    </Button>
                  </>
                )}
                <Button size="icon" variant="ghost" onClick={() => setDetail(null)} aria-label="Close modal">
                  <X className="h-4 w-4" />
                </Button>
              </div>
            </div>

            <div className="p-6 space-y-5 text-sm">
              {editMode ? (
                <div className="grid md:grid-cols-2 gap-4">
                  <div className="md:col-span-2 space-y-1">
                    <label className="text-xs font-semibold text-muted">Title</label>
                    <Input
                      value={editForm.title || ''}
                      onChange={(e) => setEditForm((f) => ({ ...f, title: e.target.value }))}
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-xs font-semibold text-muted">Module</label>
                    <Input
                      value={editForm.module || ''}
                      onChange={(e) => setEditForm((f) => ({ ...f, module: e.target.value }))}
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <div className="space-y-1">
                      <label className="text-xs font-semibold text-muted">Type</label>
                      <Input
                        value={editForm.test_type || ''}
                        onChange={(e) => setEditForm((f) => ({ ...f, test_type: e.target.value }))}
                      />
                    </div>
                    <div className="space-y-1">
                      <label className="text-xs font-semibold text-muted">Priority</label>
                      <Input
                        value={editForm.priority || ''}
                        onChange={(e) => setEditForm((f) => ({ ...f, priority: e.target.value }))}
                      />
                    </div>
                  </div>
                  <div className="md:col-span-2 space-y-1">
                    <label className="text-xs font-semibold text-muted">Preconditions</label>
                    <textarea
                      className="w-full min-h-20 rounded-lg border border-border bg-surface p-2.5 text-xs"
                      value={editForm.preconditions || ''}
                      onChange={(e) => setEditForm((f) => ({ ...f, preconditions: e.target.value }))}
                    />
                  </div>
                  <div className="md:col-span-2 space-y-1">
                    <label className="text-xs font-semibold text-muted">Execution Steps</label>
                    <textarea
                      className="w-full min-h-32 rounded-lg border border-border bg-surface p-2.5 text-xs font-mono"
                      value={editForm.steps || ''}
                      onChange={(e) => setEditForm((f) => ({ ...f, steps: e.target.value }))}
                    />
                  </div>
                  <div className="md:col-span-2 space-y-1">
                    <label className="text-xs font-semibold text-muted">Expected Result</label>
                    <textarea
                      className="w-full min-h-24 rounded-lg border border-border bg-surface p-2.5 text-xs"
                      value={editForm.expected_result || ''}
                      onChange={(e) => setEditForm((f) => ({ ...f, expected_result: e.target.value }))}
                    />
                  </div>
                </div>
              ) : (
                <div className="space-y-4">
                  <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-xs">
                    <div className="rounded-lg border border-border p-3">
                      <div className="text-muted">Module</div>
                      <div className="font-semibold mt-0.5">{detail.module || '—'}</div>
                    </div>
                    <div className="rounded-lg border border-border p-3">
                      <div className="text-muted">Type</div>
                      <div className="font-semibold mt-0.5">{detail.test_type || '—'}</div>
                    </div>
                    <div className="rounded-lg border border-border p-3">
                      <div className="text-muted">Priority</div>
                      <div className="font-semibold mt-0.5">{detail.priority || '—'}</div>
                    </div>
                    <div className="rounded-lg border border-border p-3">
                      <div className="text-muted">Readiness</div>
                      <div className="font-semibold mt-0.5">{detail.automation_readiness || 'Standard'}</div>
                    </div>
                  </div>

                  <div>
                    <div className="text-xs font-semibold uppercase tracking-wide text-muted mb-1">Preconditions</div>
                    <div className="rounded-lg border border-border bg-slate-50/70 dark:bg-slate-900/40 p-3 text-xs whitespace-pre-wrap">
                      {detail.preconditions || 'None specified'}
                    </div>
                  </div>

                  <div>
                    <div className="text-xs font-semibold uppercase tracking-wide text-muted mb-1">Steps</div>
                    <div className="rounded-lg border border-border bg-slate-50/70 dark:bg-slate-900/40 p-3 text-xs whitespace-pre-wrap font-mono leading-relaxed">
                      {detail.steps || 'No steps recorded'}
                    </div>
                  </div>

                  <div>
                    <div className="text-xs font-semibold uppercase tracking-wide text-muted mb-1">Expected Result</div>
                    <div className="rounded-lg border border-border bg-slate-50/70 dark:bg-slate-900/40 p-3 text-xs whitespace-pre-wrap">
                      {detail.expected_result || 'No expected result recorded'}
                    </div>
                  </div>

                  {checks.length > 0 && (
                    <div>
                      <div className="text-xs font-semibold uppercase tracking-wide text-muted mb-1.5">
                        Linked Element Traceability ({checks.length})
                      </div>
                      <div className="space-y-1.5">
                        {checks.map((c, idx) => (
                          <div
                            key={c.id || idx}
                            className="rounded-lg border border-border px-3 py-2 text-xs flex items-center justify-between gap-2"
                          >
                            <span className="font-medium">{c.element_name || c.element_key || `Check #${idx + 1}`}</span>
                            <span className="text-muted font-mono">{c.expected_behavior || c.assertion || 'visible'}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
