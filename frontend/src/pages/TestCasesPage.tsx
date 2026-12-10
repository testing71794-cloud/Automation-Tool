import { useEffect, useMemo, useRef, useState } from 'react'
import { ClearModuleDataButton } from '@/components/ClearModuleDataButton'
import { AiActionButton } from '@/components/AiActionButton'
import { GenerationProgressBanner } from '@/components/GenerationProgressBanner'
import { useNavigate, useSearchParams } from 'react-router-dom'
import {
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Download,
  FileSpreadsheet,
  Filter,
  ListChecks,
  Pencil,
  Play,
  Search,
  Sparkles,
  Trash2,
  Wrench,
  X,
  ArrowRight,
  Layers,
  ShieldCheck,
  Clock,
} from 'lucide-react'
import { api, withProject, type CaseSequenceStatus, type TestCase, type TestCasesSummary } from '@/lib/api'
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
import { buildExecutionNavState, loadWorkflowContext, saveWorkflowContext } from '@/lib/workflowContext'

export function TestCasesPage() {
  const { project, refresh: refreshProjects } = useProject()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const [items, setItems] = useState<TestCase[]>([])
  const [modules, setModules] = useState<string[]>([])
  const [total, setTotal] = useState(0)
  const [projectSummary, setProjectSummary] = useState<TestCasesSummary | null>(null)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [execPlatform, setExecPlatform] = useState<'android' | 'ios'>('android')
  const [busy, setBusy] = useState(false)
  const [generating, setGenerating] = useState(false)
  const [genProgress, setGenProgress] = useState<{ label: string; detail?: string } | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [rejections, setRejections] = useState<{ case_id: string; reasons: string[] }[]>([])
  const [loadingCases, setLoadingCases] = useState(true)
  const prevProjectIdRef = useRef<number | undefined>(undefined)
  const loadSeqRef = useRef(0)

  const [detail, setDetail] = useState<TestCase | null>(null)
  const [editMode, setEditMode] = useState(false)
  const [editForm, setEditForm] = useState<Partial<TestCase>>({})
  const [checks, setChecks] = useState<any[]>([])

  const filters = useMemo(
    () => ({
      q: params.get('q') || '',
      module: params.get('module') || '',
      figma_flow: params.get('figma_flow') || '',
      approval_status: params.get('approval_status') || '',
      status: params.get('status') || '',
      has_script: params.get('has_script') || '',
      sequence_status: params.get('sequence_status') || '',
      automation_eligible: params.get('automation_eligible') || '',
      page: Math.max(1, Number(params.get('page') || 1) || 1),
      page_size: Number(params.get('page_size') || 50),
    }),
    [params],
  )
  const pageSize = [25, 50, 100].includes(filters.page_size) ? filters.page_size : 50
  const totalPages = Math.max(1, Math.ceil(total / pageSize) || 1)
  const [seqDetail, setSeqDetail] = useState<CaseSequenceStatus | null>(null)

  const load = async () => {
    const seq = ++loadSeqRef.current
    setLoadingCases(true)
    setError(null)
    try {
      const data = await api.testCases({
        q: filters.q || undefined,
        module: filters.module || undefined,
        figma_flow: filters.figma_flow || undefined,
        approval_status: filters.approval_status || undefined,
        status: filters.status || undefined,
        has_script: filters.has_script === '' ? undefined : filters.has_script === 'true',
        sequence_status: filters.sequence_status || undefined,
        automation_eligible: filters.automation_eligible === '' ? undefined : filters.automation_eligible === 'true',
        page: filters.page,
        page_size: pageSize,
      })
      if (seq !== loadSeqRef.current) return
      setItems(data.items)
      setModules(data.modules)
      setTotal(data.total)
      setProjectSummary(data.summary ?? null)
    } finally {
      if (seq === loadSeqRef.current) setLoadingCases(false)
    }
  }

  useEffect(() => {
    setSelected(new Set())
    setDetail(null)
    if (project?.id != null && prevProjectIdRef.current !== undefined && prevProjectIdRef.current !== project.id) {
      // Clear stale project filters & reset pagination when switching projects
      const next = new URLSearchParams()
      if (params.get('page_size')) next.set('page_size', params.get('page_size')!)
      setParams(next, { replace: true })
    }
    prevProjectIdRef.current = project?.id
  }, [project?.id])

  useEffect(() => {
    if (!project?.id) return
    load().catch((e) => setError(String(e.message || e)))
  }, [
    project?.id,
    filters.q,
    filters.module,
    filters.figma_flow,
    filters.approval_status,
    filters.status,
    filters.has_script,
    filters.sequence_status,
    filters.automation_eligible,
    filters.page,
    pageSize,
  ])

  useEffect(() => {
    if (total > 0 && filters.page > totalPages) {
      const next = new URLSearchParams(params)
      next.set('page', '1')
      setParams(next, { replace: true })
    }
  }, [total, filters.page, totalPages])

  const onApplySequence = async () => {
    setBusy(true)
    setMessage(null)
    setError(null)
    try {
      const res = await api.applySequence()
      const blocked = res.after?.blocked_by_qa ?? 0
      const incomplete = res.after?.incomplete ?? 0
      setMessage(
        `TC-SEQ-001: ${res.total_cases} case(s) sequenced (${res.resequenced} re-ordered), ` +
          `${res.element_verifications_added} element verification(s) added, ` +
          `${res.requires_reapproval_case_ids.length} sent to re-approval; ${blocked} blocked by QA, ` +
          `${incomplete} incomplete; ${res.created_clarification_ids.length} new QA question(s).`,
      )
      await load()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const visibleItems = items

  const updateParam = (key: string, value: string) => {
    const next = new URLSearchParams(params)
    if (!value) next.delete(key)
    else next.set(key, value)
    if (key !== 'page') next.set('page', '1')
    setParams(next)
  }

  const clearAllFilters = () => {
    const next = new URLSearchParams()
    if (params.get('page_size')) next.set('page_size', params.get('page_size')!)
    setParams(next)
  }

  const activeFilterChips: { key: string; label: string; clear: () => void }[] = [
    filters.q && { key: 'q', label: `Search: "${filters.q}"`, clear: () => updateParam('q', '') },
    filters.approval_status && {
      key: 'approval_status',
      label: `Approval: ${filters.approval_status}`,
      clear: () => updateParam('approval_status', ''),
    },
    filters.module && { key: 'module', label: `Module: ${filters.module}`, clear: () => updateParam('module', '') },
    filters.figma_flow && {
      key: 'figma_flow',
      label: `Figma Flow: ${filters.figma_flow}`,
      clear: () => updateParam('figma_flow', ''),
    },
    filters.status && { key: 'status', label: `Execution: ${filters.status}`, clear: () => updateParam('status', '') },
    filters.has_script && {
      key: 'has_script',
      label: `Script: ${filters.has_script === 'true' ? 'Has script' : 'No script'}`,
      clear: () => updateParam('has_script', ''),
    },
    filters.sequence_status && {
      key: 'sequence_status',
      label: `Sequence: ${filters.sequence_status}`,
      clear: () => updateParam('sequence_status', ''),
    },
    filters.automation_eligible && {
      key: 'automation_eligible',
      label: `Eligibility: ${filters.automation_eligible === 'true' ? 'Automatable' : 'Manual only'}`,
      clear: () => updateParam('automation_eligible', ''),
    },
  ].filter(Boolean) as { key: string; label: string; clear: () => void }[]
  const hasActiveFilters = activeFilterChips.length > 0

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
    setSeqDetail(null)
    try {
      const ch = await api.elementChecks(row.case_id)
      setChecks(ch || [])
    } catch {
      setChecks([])
    }
    api.caseSequence(row.case_id).then(setSeqDetail).catch(() => setSeqDetail(null))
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
    setGenProgress({
      label: 'Generating test case preview…',
      detail: 'Analyzing Figma screens, elements, and navigation flows (dry run)',
    })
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
      setGenProgress(null)
    }
  }

  const onGenerateApply = async () => {
    setGenerating(true)
    setGenProgress({
      label: 'Scanning candidate test cases…',
      detail: 'Computing coverage from Figma screens, elements, and navigation flows',
    })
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
      setGenProgress({
        label: `Generating ${count} draft test case(s)…`,
        detail: 'Writing steps, navigation paths, and element checks to database',
      })
      const result = await api.generateTestCases({ dry_run: false })
      const sampleId = result.inserted_case_ids[0]
      setMessage(sampleId ? `${result.message} · sample ${sampleId}` : result.message)
      await load()
      await refreshProjects()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setGenerating(false)
      setGenProgress(null)
    }
  }

  const contextScreenIds = loadWorkflowContext(project?.id).screenIds
  const aiScope = contextScreenIds.length === 1 ? { screen_id: contextScreenIds[0] } : {}

  const onGenerateSelected = async () => {
    const saved = loadWorkflowContext(project?.id)
    setGenerating(true)
    setGenProgress({
      label: saved.screenIds.length
        ? `Generating test cases for ${saved.screenIds.length} selected screen(s)…`
        : 'Generating test cases for selected scope…',
      detail: 'Building UI, functional, and navigation test cases',
    })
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
      setGenProgress(null)
    }
  }

  const onFixGaps = async () => {
    setGenerating(true)
    setGenProgress({
      label: 'Generating missing test cases (Fix Gaps)…',
      detail: 'Detecting uncovered screens, elements, and navigation branches',
    })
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
      setGenProgress(null)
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
      if (res.updated === 0 && rejected.length === 0) setError(res.message)
      else setMessage(res.message)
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

  const onDeleteCases = async (caseIds: string[]) => {
    const ids = [...new Set(caseIds.map((id) => id.trim()).filter(Boolean))]
    if (!ids.length) return
    if (
      !window.confirm(
        `Delete ${ids.length} test case(s)? Linked scripts and element checks are removed. Locators are unlinked, not wiped. Approved cases and cases with execution results stay blocked unless you confirm the follow-up prompt.`,
      )
    ) {
      return
    }
    setBusy(true)
    setMessage(null)
    setError(null)
    try {
      let res = await api.deleteTestCases({ case_ids: ids })
      if (res.blocked_case_ids.length) {
        const force = window.confirm(
          `${res.blocked_case_ids.length} case(s) blocked (approved and/or have execution results): ${res.blocked_case_ids.slice(0, 8).join(', ')}${res.blocked_case_ids.length > 8 ? '…' : ''}.\n\nDelete those too (including their execution result rows)?`,
        )
        if (force) {
          res = await api.deleteTestCases({
            case_ids: res.blocked_case_ids,
            include_approved: true,
            include_with_results: true,
          })
        }
      }
      setMessage(res.message)
      setSelected((prev) => {
        const next = new Set(prev)
        for (const id of res.deleted_case_ids) next.delete(id)
        return next
      })
      if (detail && res.deleted_case_ids.includes(detail.case_id)) setDetail(null)
      if (res.blocked_case_ids.length && !res.deleted_case_ids.length) {
        setError(res.message)
      }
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

  const transferToScripts = () => {
    const ids = [...selected]
    localStorage.setItem(selectedCasesKey(project?.id), JSON.stringify(ids))
    saveWorkflowContext(project?.id, { caseIds: ids })
    navigate('/scripts')
  }

  const executeCases = async (
    scope: 'selected' | 'module' | 'all',
    explicitIds?: string[],
    explicitModule?: string,
  ) => {
    if (!project) return
    const targetIds = scope === 'selected' ? explicitIds || [...selected] : undefined
    const targetModule = scope === 'module' ? explicitModule || filters.module : undefined
    if (scope === 'selected' && (!targetIds || targetIds.length === 0)) {
      setError('Select at least one test case to execute.')
      return
    }
    if (scope === 'module' && !targetModule) {
      setError('Select a module filter before running Execute Module.')
      return
    }
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      const prepared = await api.prepareExecution({
        scope,
        platform: execPlatform,
        case_ids: targetIds,
        module: targetModule,
        auto_generate_missing: true,
        require_approved: true,
      })
      if (prepared.auto_generated_case_ids?.length) {
        await refreshProjects()
      }
      if (!prepared.executable_case_ids.length) {
        setMessage(
          `${prepared.message} No eligible Design Ready scripts are available for this selection yet.`,
        )
        return
      }
      navigate(
        '/execution',
        {
          state: buildExecutionNavState({
            projectId: project.id,
            platform: execPlatform,
            scope,
            source: 'test_cases',
            caseIds: prepared.executable_case_ids,
            scriptIds: prepared.executable_script_ids,
            module: targetModule,
            summaryMessage: prepared.message,
          }),
        },
      )
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const totalProjectCases = projectSummary?.total ?? project?.counts?.test_cases ?? total
  const totalProjectApproved = projectSummary?.approved ?? project?.counts?.approved_cases ?? 0
  const totalProjectDraft = projectSummary?.draft ?? Math.max(0, totalProjectCases - totalProjectApproved)
  const totalProjectWithScripts =
    projectSummary?.with_scripts ?? project?.counts?.cases_with_scripts ?? project?.counts?.scripts ?? 0
  const totalProjectModules = projectSummary?.modules_count ?? modules.length
  const figmaFlows = projectSummary?.figma_flows ?? []
  const automatableApproved = projectSummary?.automatable_approved ?? 0
  const rangeStart = total === 0 ? 0 : (Math.min(filters.page, totalPages) - 1) * pageSize + 1
  const rangeEnd = total === 0 ? 0 : Math.min(Math.min(filters.page, totalPages) * pageSize, total)

  const PaginationBar = ({ className }: { className?: string }) => (
    <div className={cn('flex flex-wrap items-center justify-between gap-3 text-xs text-muted', className)}>
      <div>
        Showing{' '}
        <span className="font-semibold text-navy-950 dark:text-white">
          {rangeStart}–{rangeEnd}
        </span>{' '}
        of <span className="font-semibold text-navy-950 dark:text-white">{total}</span> matching · page{' '}
        <span className="font-semibold text-navy-950 dark:text-white">
          {Math.min(filters.page, totalPages)}
        </span>{' '}
        of <span className="font-semibold text-navy-950 dark:text-white">{totalPages}</span>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <label className="inline-flex items-center gap-1.5">
          <span>Rows</span>
          <select
            className="h-8 rounded-lg border border-border bg-surface px-2 text-xs"
            value={pageSize}
            onChange={(e) => updateParam('page_size', e.target.value)}
            aria-label="Rows per page"
          >
            {[25, 50, 100].map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>
        <Button
          size="sm"
          variant="secondary"
          disabled={filters.page <= 1}
          onClick={() => updateParam('page', String(filters.page - 1))}
          aria-label="Previous page"
        >
          <ChevronLeft className="h-3.5 w-3.5" />
          Previous
        </Button>
        <Button
          size="sm"
          variant="secondary"
          disabled={filters.page >= totalPages}
          onClick={() => updateParam('page', String(filters.page + 1))}
          aria-label="Next page"
        >
          Next
          <ChevronRight className="h-3.5 w-3.5" />
        </Button>
      </div>
    </div>
  )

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
            {(() => {
              const qp = new URLSearchParams()
              if (selected.size > 0) {
                qp.set('case_ids', [...selected].join(','))
              } else {
                if (filters.module) qp.set('module', filters.module)
                if (filters.approval_status) qp.set('approval_status', filters.approval_status)
                if (filters.q) qp.set('q', filters.q)
              }
              const qs = qp.toString()
              const href = withProject(`/api/test-cases/export/excel${qs ? `?${qs}` : ''}`)
              const label =
                selected.size > 0
                  ? `Download Selected (${selected.size}) .xlsx`
                  : filters.module || filters.approval_status || filters.q
                    ? 'Download Filtered .xlsx'
                    : 'Download Test Cases (.xlsx)'
              return (
                <a
                  href={href}
                  className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-border bg-surface px-3.5 text-xs font-semibold text-accent hover:border-accent/60 hover:bg-slate-50 dark:hover:bg-slate-800 transition"
                >
                  <Download className="h-3.5 w-3.5" />
                  {label}
                </a>
              )
            })()}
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
            <Button
              size="sm"
              variant="secondary"
              disabled={busy || generating}
              onClick={onApplySequence}
              title="TC-SEQ-001: order cases by navigation sequence (Figma → approved DFD → QA) and verify every target-screen element"
            >
              <Layers className="h-3.5 w-3.5" />
              Apply Sequence
            </Button>
            {selected.size === 0 && (
              <Button size="sm" disabled={busy || generating} onClick={() => onApprove(true)}>
                <CheckCircle2 className="h-3.5 w-3.5" />
                Approve All Drafts
              </Button>
            )}
            <select
              aria-label="Execution target platform"
              className="h-8 rounded-lg border border-border bg-surface px-2 text-xs font-medium"
              value={execPlatform}
              onChange={(e) => setExecPlatform(e.target.value as 'android' | 'ios')}
            >
              <option value="android">Android</option>
              <option value="ios">iOS</option>
            </select>
            <Button
              size="sm"
              variant="accent"
              disabled={busy || generating || totalProjectApproved === 0}
              onClick={() => executeCases('all')}
              title="Validate eligible approved cases, auto-generate missing/stale scripts, and hand off to Automation Execution"
            >
              <Play className="h-3.5 w-3.5" />
              Execute All
            </Button>
          </>
        }
      />

      <GenerationProgressBanner
        active={generating && !!genProgress}
        label={genProgress?.label || 'Generating test cases…'}
        detail={genProgress?.detail}
      />
      {error && <AlertBanner tone="error" message={error} />}
      {message && <AlertBanner tone={rejections.length ? 'warning' : 'info'} message={message} />}
      {rejections.length > 0 && (
        <AlertBanner
          tone="warning"
          title={`${rejections.length} case(s) not approved — NAV-PATH-001 / TC-SEQ-001 need a complete launch-to-target path, a resolved navigation sequence and verification of every target-screen element`}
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
          onClick={clearAllFilters}
          active={!hasActiveFilters}
        />
        <KpiCard
          label="Approved"
          value={totalProjectApproved}
          hint={`${automatableApproved} eligible for Appium scripts`}
          tone="pass"
          icon={<ShieldCheck className="h-4 w-4" />}
          onClick={() => updateParam('approval_status', filters.approval_status === 'approved' ? '' : 'approved')}
          active={filters.approval_status === 'approved'}
        />
        <KpiCard
          label="Draft"
          value={totalProjectDraft}
          hint="Pending QA review"
          tone={totalProjectDraft > 0 ? 'blocked' : 'default'}
          icon={<Clock className="h-4 w-4" />}
          onClick={() => updateParam('approval_status', filters.approval_status === 'draft' ? '' : 'draft')}
          active={filters.approval_status === 'draft'}
        />
        <KpiCard
          label="With Scripts"
          value={totalProjectWithScripts}
          hint={`${projectSummary?.android_scripts ?? project?.counts?.android_scripts ?? 0} Android · ${projectSummary?.ios_scripts ?? project?.counts?.ios_scripts ?? 0} iOS · ${projectSummary?.total_script_files ?? project?.counts?.total_script_files ?? 0} total files`}
          tone="accent"
          onClick={() => updateParam('has_script', filters.has_script === 'true' ? '' : 'true')}
          active={filters.has_script === 'true'}
        />
        <KpiCard
          label="Modules"
          value={totalProjectModules}
          hint={`${figmaFlows.length} Figma flows · Distinct feature modules`}
          icon={<Layers className="h-4 w-4" />}
        />
      </div>

      {/* Filters & Bulk Action Bar */}
      <SectionCard bodyClassName="p-4 space-y-3">
        <div className="grid sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-8 gap-2.5">
          <div className="relative sm:col-span-2">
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
            value={filters.approval_status}
            onChange={(e) => updateParam('approval_status', e.target.value)}
            aria-label="Filter by approval status"
          >
            <option value="">All approvals</option>
            <option value="approved">Approved ({totalProjectApproved})</option>
            <option value="draft">Draft ({totalProjectDraft})</option>
            <option value="rejected">Rejected ({projectSummary?.rejected ?? 0})</option>
          </select>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={filters.module}
            onChange={(e) => updateParam('module', e.target.value)}
            aria-label="Filter by module"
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
            value={filters.figma_flow}
            onChange={(e) => updateParam('figma_flow', e.target.value)}
            aria-label="Filter by Figma flow"
          >
            <option value="">All Figma flows ({figmaFlows.length})</option>
            {figmaFlows.map((fl) => (
              <option key={fl} value={fl}>
                {fl}
              </option>
            ))}
          </select>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={filters.status}
            onChange={(e) => updateParam('status', e.target.value)}
            aria-label="Filter by execution status"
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
            aria-label="Filter by script presence"
          >
            <option value="">Script: Any</option>
            <option value="true">Has script</option>
            <option value="false">No script yet</option>
          </select>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={filters.sequence_status}
            onChange={(e) => updateParam('sequence_status', e.target.value)}
            aria-label="Filter by navigation sequence status"
          >
            <option value="">Sequence: Any</option>
            <option value="resolved">Sequence resolved</option>
            <option value="blocked_by_qa">Sequence blocked by QA</option>
            <option value="unsequenced">Not sequenced yet</option>
          </select>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex flex-wrap items-center gap-1.5">
            <select
              className="h-7 rounded-md border border-border bg-surface px-2 text-xs"
              value={filters.automation_eligible}
              onChange={(e) => updateParam('automation_eligible', e.target.value)}
              aria-label="Filter by script generation eligibility"
            >
              <option value="">Script eligibility: All ({totalProjectCases})</option>
              <option value="true">Automation-eligible only</option>
              <option value="false">Manual-only</option>
            </select>
            {activeFilterChips.map((chip) => (
              <button
                key={chip.key}
                type="button"
                onClick={chip.clear}
                className="inline-flex items-center gap-1 rounded-full border border-accent/40 bg-accent/10 px-2.5 py-0.5 text-[11px] font-medium text-accent hover:bg-accent/20 transition"
                title={`Remove ${chip.label} filter`}
              >
                <span>{chip.label}</span>
                <X className="h-3 w-3" />
              </button>
            ))}
          </div>
          {hasActiveFilters && (
            <Button size="sm" variant="ghost" onClick={clearAllFilters}>
              <X className="h-3.5 w-3.5" />
              Clear All Filters
            </Button>
          )}
        </div>

        {filters.module && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-200 bg-emerald-50/70 dark:border-emerald-900/60 dark:bg-emerald-950/20 px-3.5 py-2 text-xs">
            <span className="font-semibold text-emerald-950 dark:text-emerald-100">
              Filtered by module: <span className="font-mono">{filters.module}</span> ({total} case(s))
            </span>
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                variant="accent"
                disabled={busy || generating}
                onClick={() => executeCases('module', undefined, filters.module)}
              >
                <Play className="h-3.5 w-3.5" />
                Execute Module ({filters.module})
              </Button>
              <Button size="sm" variant="ghost" onClick={() => updateParam('module', '')}>
                Clear Module
              </Button>
            </div>
          </div>
        )}

        {selected.size > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-blue-200 bg-blue-50/70 dark:border-blue-900/60 dark:bg-blue-950/30 px-3.5 py-2 text-xs">
            <span className="font-semibold text-blue-950 dark:text-blue-100">
              {selected.size} test case(s) selected
            </span>
            <div className="flex flex-wrap items-center gap-2">
              <Button size="sm" variant="accent" disabled={busy || generating} onClick={() => executeCases('selected')}>
                <Play className="h-3.5 w-3.5" />
                Execute Selected ({selected.size})
              </Button>
              <Button size="sm" variant="secondary" disabled={busy} onClick={() => onApprove(false)}>
                <CheckCircle2 className="h-3.5 w-3.5" />
                Approve Selected
              </Button>
              <Button size="sm" variant="secondary" disabled={busy} onClick={transferToScripts}>
                Open in Scripts
                <ArrowRight className="h-3.5 w-3.5" />
              </Button>
              <Button size="sm" variant="danger" disabled={busy} onClick={() => onDeleteCases([...selected])}>
                <Trash2 className="h-3.5 w-3.5" />
                Delete Selected
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setSelected(new Set())}>
                Clear
              </Button>
            </div>
          </div>
        )}
      </SectionCard>

      <PaginationBar />

      {/* Table */}
      <SectionCard bodyClassName="p-0">
        {loadingCases && visibleItems.length === 0 ? (
          <div className="p-8 text-center text-sm text-muted">Loading test cases…</div>
        ) : visibleItems.length === 0 ? (
          <div className="p-6">
            {totalProjectCases > 0 && hasActiveFilters ? (
              <EmptyState
                icon={<Filter className="h-7 w-7" />}
                title="No test cases match these filters"
                description={`Showing 0 of ${totalProjectCases} existing test case(s) in ${project?.name || 'this project'} because active filters (${activeFilterChips.map((c) => c.label).join(', ')}) exclude all rows.`}
                action={
                  <Button variant="accent" onClick={clearAllFilters}>
                    <X className="h-3.5 w-3.5" />
                    Clear All Filters
                  </Button>
                }
              />
            ) : (
              <EmptyState
                icon={<Filter className="h-7 w-7" />}
                title="No test cases in this project yet"
                description="Import an Excel/CSV suite or generate test cases from your imported Figma screens."
                action={
                  <Button variant="accent" onClick={onGenerateApply} disabled={generating}>
                    Generate Test Cases from Figma
                  </Button>
                }
              />
            )}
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
                  <th className="py-3 pr-3" title="TC-SEQ-001 navigation sequence (default sort)">Seq</th>
                  <th className="py-3 pr-3">Case ID</th>
                  <th className="py-3 pr-3">Module</th>
                  <th className="py-3 pr-3">Title</th>
                  <th className="py-3 pr-3">Type / Priority</th>
                  <th className="py-3 pr-3">Approval</th>
                  <th className="py-3 pr-3">Readiness</th>
                  <th className="py-3 pr-3">Android</th>
                  <th className="py-3 pr-3 text-right">Script</th>
                  <th className="py-3 pr-4 text-right">Actions</th>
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
                    <td className="py-3 pr-3 text-xs whitespace-nowrap">
                      <div className="font-mono font-semibold">{row.sequence_index ?? '—'}</div>
                      {row.sequence_status && (
                        <Badge className={statusBadge(row.sequence_status === 'resolved' ? 'passed' : 'blocked')}>
                          {row.sequence_status === 'resolved' ? row.sequence_source : 'Blocked by QA'}
                        </Badge>
                      )}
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
                    <td className="py-3 pr-3 text-xs text-muted whitespace-nowrap">
                      <div>{row.module || '—'}</div>
                      {row.figma_flow_name && (
                        <div className="text-[10px] text-slate-500">{row.figma_flow_name}</div>
                      )}
                    </td>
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
                      <div>{row.automation_readiness || (row.has_script ? 'Scripted' : 'Pending')}</div>
                      {row.automation_tag && (
                        <span
                          className={cn(
                            'text-[10px] font-medium',
                            row.is_manual_only ? 'text-amber-700 dark:text-amber-300' : 'text-emerald-700 dark:text-emerald-300',
                          )}
                        >
                          {row.is_manual_only ? 'Manual only' : row.automation_tag}
                        </span>
                      )}
                    </td>
                    <td className="py-3 pr-3 whitespace-nowrap">
                      <Badge className={statusBadge(row.android_status)}>{row.android_status}</Badge>
                    </td>
                    <td className="py-3 pr-3 text-right whitespace-nowrap">
                      <Badge className={statusBadge(row.has_script ? 'passed' : 'skipped')}>
                        {row.has_script ? 'Yes' : 'No'}
                      </Badge>
                    </td>
                    <td className="py-3 pr-4 text-right whitespace-nowrap">
                      <div className="inline-flex items-center gap-1">
                        {row.approval_status === 'approved' && (
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={busy || generating}
                            onClick={() => executeCases('selected', [row.case_id])}
                            title={`Execute ${row.case_id} on ${execPlatform.toUpperCase()}`}
                            aria-label={`Execute ${row.case_id}`}
                          >
                            <Play className="h-3.5 w-3.5 text-accent" />
                            Run
                          </Button>
                        )}
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={busy}
                          onClick={() => onDeleteCases([row.case_id])}
                          title={`Delete ${row.case_id}`}
                          aria-label={`Delete ${row.case_id}`}
                        >
                          <Trash2 className="h-3.5 w-3.5 text-fail" />
                          Dlt
                        </Button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </SectionCard>

      <PaginationBar />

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
                <Button
                  size="sm"
                  variant="danger"
                  disabled={busy}
                  onClick={() => onDeleteCases([detail.case_id])}
                  title="Delete this test case"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  Delete
                </Button>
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

                  {seqDetail?.validation && (
                    <div>
                      <div className="text-xs font-semibold uppercase tracking-wide text-muted mb-1.5">
                        TC-SEQ-001 — Sequence #{detail.sequence_index ?? '—'} ({seqDetail.validation.sequence_source}) ·{' '}
                        {seqDetail.validation.element_total} element(s) to verify,{' '}
                        {seqDetail.validation.elements_blocked_for_automation} blocked for automation
                      </div>
                      {seqDetail.reasons.length > 0 && (
                        <ul className="mb-2 rounded-lg border border-amber-200 bg-amber-50/70 dark:border-amber-900/60 dark:bg-amber-950/30 p-2.5 text-xs space-y-0.5">
                          {seqDetail.reasons.map((r) => (
                            <li key={r}>{r}</li>
                          ))}
                        </ul>
                      )}
                      <div className="max-h-56 overflow-y-auto space-y-1">
                        {seqDetail.validation.element_verification.map((m) => (
                          <div
                            key={m.element_id}
                            className="rounded-lg border border-border px-3 py-1.5 text-xs flex items-center justify-between gap-2"
                          >
                            <span className="font-medium truncate">
                              {m.figma_element_name || m.element_key}
                              <span className="ml-1.5 text-muted font-mono">{m.figma_node_id || ''}</span>
                            </span>
                            {m.automation === 'figma_locator' ? (
                              <span className="font-mono text-muted truncate">{m.locator_key}</span>
                            ) : (
                              <Badge className={statusBadge('blocked')}>{m.note}</Badge>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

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
