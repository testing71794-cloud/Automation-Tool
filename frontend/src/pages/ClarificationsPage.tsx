import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import {
  CheckCircle2,
  Download,
  HelpCircle,
  Plus,
  RefreshCw,
  RotateCcw,
  Search,
  Sparkles,
  UserPlus,
  X,
} from 'lucide-react'
import { api, withProject, type ScreenPreview } from '@/lib/api'
import { useProject } from '@/lib/project'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { AiActionButton } from '@/components/AiActionButton'
import {
  AlertBanner,
  EmptyState,
  KpiCard,
  PageHeader,
  SectionCard,
} from '@/components/ui/card'
import { cn, statusBadge } from '@/lib/utils'

function statusTone(st: string) {
  if (st === 'approved') return 'passed'
  if (st === 'answered') return 'pending'
  if (st === 'dismissed') return 'skipped'
  return 'blocked'
}

const RESOLUTION_SOURCES = [
  'Figma',
  'Approved DFD',
  'Approved Project Requirement',
  'Approved Knowledge Base Rule',
  'Previous QA Resolution',
  'Manual QA Approval',
]

function SuggestionScreenPreview({ screenId }: { screenId: number }) {
  const [preview, setPreview] = useState<ScreenPreview | null>(null)
  useEffect(() => {
    api.screenPreview(screenId).then(setPreview).catch(() => setPreview(null))
  }, [screenId])
  if (!preview) return null
  return preview.preview_available && preview.preview_url ? (
    <img
      src={preview.preview_url}
      alt={`Figma screen ${preview.name || preview.screen_code}`}
      className="mt-1 max-h-56 rounded border border-border bg-white"
    />
  ) : (
    <div className="mt-1">Screen preview unavailable: {preview.preview_unavailable_reason || 'no cached image'}</div>
  )
}

export function ClarificationsPage() {
  const { project } = useProject()
  const [searchParams] = useSearchParams()
  const [items, setItems] = useState<any[]>([])
  const [summary, setSummary] = useState({ total: 0, open: 0, answered: 0, approved: 0, dismissed: 0 })
  const [statusFilter, setStatusFilter] = useState(searchParams.get('status') || '')
  const [sourceFilter, setSourceFilter] = useState(searchParams.get('resolution_source') || '')
  const [screenFilter] = useState(searchParams.get('screen_id') || '')
  const [moduleFilter, setModuleFilter] = useState(searchParams.get('module') || '')
  const [priorityFilter, setPriorityFilter] = useState(searchParams.get('priority') || '')
  const [aiPendingOnly, setAiPendingOnly] = useState(searchParams.get('ai') === 'pending')
  const [revalidationOnly, setRevalidationOnly] = useState(searchParams.get('revalidation') === '1')
  const [suggestions, setSuggestions] = useState<any[]>([])
  const [aiStatus, setAiStatus] = useState<any | null>(null)
  const [categoryFilter, setCategoryFilter] = useState('')
  const [q, setQ] = useState('')
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set())
  const [active, setActive] = useState<any | null>(null)
  const [answerText, setAnswerText] = useState('')
  const [selectedDestScreenId, setSelectedDestScreenId] = useState('')
  const [selectedSourceScreenId, setSelectedSourceScreenId] = useState('')
  const [assignEmail, setAssignEmail] = useState('')
  const [showCreate, setShowCreate] = useState(false)
  const [newForm, setNewForm] = useState({
    question: '',
    category: 'business_logic',
    priority: 'medium',
    module: '',
    reason: '',
  })
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = async (selectId?: number) => {
    setError(null)
    const [data, sugg, ai] = await Promise.all([
      api.clarifications({
        status: statusFilter || undefined,
        category: categoryFilter || undefined,
        priority: priorityFilter || undefined,
        q: q || undefined,
        resolution_source: sourceFilter || undefined,
        screen_id: screenFilter || undefined,
        module: moduleFilter || undefined,
      }),
      api.aiSuggestions().catch(() => ({ items: [] })),
      api.aiStatus().catch(() => null),
    ])
    setSuggestions(sugg.items || [])
    setAiStatus(ai)
    const pendingIds = new Set((sugg.items || []).filter((s: any) => s.status === 'pending').map((s: any) => s.clarification_id))
    data.items = (data.items || []).filter(
      (x: any) => (!aiPendingOnly || pendingIds.has(x.id)) && (!revalidationOnly || x.revalidation_required),
    )
    setItems(data.items || [])
    setSummary(data.summary || { total: 0, open: 0, answered: 0, approved: 0, dismissed: 0 })
    const targetId = selectId ?? active?.id
    const found = (data.items || []).find((x: any) => x.id === targetId) || (data.items || [])[0] || null
    setActive(found)
    if (found) {
      setAnswerText(found.answer || '')
      setAssignEmail(found.assigned_to || '')
      setSelectedDestScreenId(found.answer_meta?.to_screen_id ? String(found.answer_meta.to_screen_id) : '')
      setSelectedSourceScreenId(found.answer_meta?.from_screen_id ? String(found.answer_meta.from_screen_id) : '')
    }
  }

  useEffect(() => {
    if (!project?.id) return
    load().catch((e) => setError(String(e.message || e)))
  }, [project?.id, statusFilter, categoryFilter, q, sourceFilter, moduleFilter, priorityFilter, aiPendingOnly, revalidationOnly])

  const activeSuggestion = active ? suggestions.find((s) => s.clarification_id === active.id) || null : null

  const runAction = async (fn: () => Promise<any>, describe: (r: any) => string) => {
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      const r = await fn()
      setMessage(describe(r))
      await load(active?.id)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const onGenerateAi = (ids: number[]) =>
    runAction(
      () => api.aiGenerateSuggestions(ids),
      (r) =>
        `${r.message} ${r.auto_resolution?.resolved || 0} auto-resolved deterministically first · ${r.cached_reused || 0} cached suggestion(s) reused · AI tokens ${r.tokens_in || 0} in / ${r.tokens_out || 0} out (reported by provider).`,
    )

  const onDecideAi = (action: 'accept' | 'edit' | 'reject') => {
    if (!activeSuggestion) return
    runAction(
      () =>
        api.aiDecideSuggestion(activeSuggestion.id, {
          action,
          answer: action === 'edit' ? answerText : undefined,
          screen_id: action === 'edit' && selectedDestScreenId ? Number(selectedDestScreenId) : undefined,
        }),
      (r) =>
        r.status === 'pending'
          ? 'Approval did not complete — the suggestion stays pending; review the answer and try again.'
          : `AI suggestion ${r.status}${r.status === 'rejected' ? '' : ' — answer approved as Manual QA Approval (AI-assisted) and saved to the project knowledge base'}.`,
    )
  }

  const onSaveKnowledge = (scope: 'project' | 'global') => {
    if (!active) return
    runAction(() => api.saveClarificationKnowledge(active.id, { scope }), (r) => r.message)
  }

  const onSync = async () => {
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      const res = await api.syncClarifications()
      setMessage(`Synced QA questions: ${res.created} new, ${res.updated} refreshed (${res.open_count} open).`)
      await load()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const onCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!newForm.question.trim()) return
    setBusy(true)
    setError(null)
    try {
      const created = await api.createClarification({
        question: newForm.question.trim(),
        category: newForm.category,
        priority: newForm.priority,
        module: newForm.module.trim() || undefined,
        reason: newForm.reason.trim() || undefined,
      })
      setNewForm({ question: '', category: 'business_logic', priority: 'medium', module: '', reason: '' })
      setShowCreate(false)
      setMessage(`Created ${created.question_id}.`)
      await load(created.id)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const onAnswer = async (approve: boolean) => {
    if (!active || !answerText.trim()) return
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      const meta: Record<string, unknown> = {}
      if (selectedDestScreenId) meta.to_screen_id = Number(selectedDestScreenId)
      if (selectedSourceScreenId) meta.from_screen_id = Number(selectedSourceScreenId)
      const updated = await api.answerClarification(active.id, {
        answer: answerText.trim(),
        answer_meta: meta,
        approve,
      })
      await load(updated.id)
      if (approve && updated.propagation?.status === 'failed') {
        setError(`${updated.question_id} saved but NOT approved: ${updated.propagation.message}`)
      } else {
        setMessage(
          approve
            ? `${updated.question_id} approved and persisted for future generation.${updated.propagation?.message ? ` ${updated.propagation.message}` : ''}`
            : `${updated.question_id} answered (awaiting approval).`,
        )
      }
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const onState = async (action: 'approve' | 'reopen' | 'assign' | 'dismiss') => {
    if (!active) return
    setBusy(true)
    setError(null)
    try {
      const updated = await api.updateClarificationState(active.id, {
        action,
        assigned_to: action === 'assign' ? assignEmail : undefined,
      })
      setMessage(`${updated.question_id} updated (${updated.status}).`)
      await load(updated.id)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const onResolveSelected = async () => {
    if (selectedIds.size === 0) return
    setBusy(true)
    setError(null)
    try {
      const res = await api.resolveSelectedClarifications([...selectedIds])
      setSelectedIds(new Set())
      await load()
      setMessage(`Approved ${res.approved} clarification(s) (${res.skipped_unanswered} skipped without an answer).`)
      if (res.not_approved?.length) {
        setError(
          `Not approved: ${res.not_approved.map((n: { question_id: string; reason: string }) => `${n.question_id} — ${n.reason}`).join(' | ')}`,
        )
      }
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const onRegenerateImpacted = async () => {
    if (!active) return
    setBusy(true)
    setError(null)
    try {
      const res = await api.regenerateClarificationImpacted(active.id)
      setMessage(res.message)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const toggleSelect = (id: number) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="QA Clarifications"
        subtitle={
          <>
            Resolve ambiguous navigation, swipe directions, missing locators, and business rules for{' '}
            <span className="font-semibold text-navy-950 dark:text-white">{project?.name}</span> — never assumed
            silently; approved answers persist across regeneration.
          </>
        }
        actions={
          <>
            <Button size="sm" variant="accent" disabled={busy} onClick={onSync}>
              <RefreshCw className={cn('h-3.5 w-3.5', busy && 'animate-spin')} />
              Discover &amp; Sync Questions
            </Button>
            <Button size="sm" variant="secondary" onClick={() => setShowCreate((v) => !v)}>
              <Plus className="h-3.5 w-3.5" />
              Ask QA
            </Button>
            <Button size="sm" variant="secondary" disabled={busy || selectedIds.size === 0} onClick={onResolveSelected}>
              <CheckCircle2 className="h-3.5 w-3.5" />
              Resolve Selected ({selectedIds.size})
            </Button>
            <Button
              size="sm"
              variant="secondary"
              disabled={busy || aiStatus?.ai?.available === false}
              onClick={() => onGenerateAi(selectedIds.size ? [...selectedIds] : [])}
              title={
                aiStatus?.ai?.available === false
                  ? aiStatus.ai.reason
                  : 'Deterministic auto-resolution runs first; Cursor AI (Gemini fallback) is only asked for the remaining open questions (batched, cached).'
              }
            >
              <Sparkles className="h-3.5 w-3.5" />
              AI Suggestions {selectedIds.size ? `(${selectedIds.size})` : '(All Open)'}
            </Button>
            <a
              className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border bg-surface px-3 text-xs font-medium text-accent hover:border-accent/60"
              href={withProject('/api/clarifications/export')}
            >
              <Download className="h-3.5 w-3.5" />
              Export CSV
            </a>
          </>
        }
      />

      {error && <AlertBanner tone="error" message={error} />}
      {message && <AlertBanner tone="info" message={message} />}

      {/* Summary KPIs */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <KpiCard
          label="Total Questions"
          value={summary.total}
          hint="Persisted project clarifications"
          icon={<HelpCircle className="h-4 w-4" />}
          onClick={() => setStatusFilter('')}
          active={statusFilter === ''}
        />
        <KpiCard
          label="Open / Blocking"
          value={summary.open}
          hint="Blocks affected paths only"
          tone={summary.open > 0 ? 'blocked' : 'pass'}
          onClick={() => setStatusFilter(statusFilter === 'open' ? '' : 'open')}
          active={statusFilter === 'open'}
        />
        <KpiCard
          label="Answered (Pending Approval)"
          value={summary.answered}
          hint="Ready for QA lead sign-off"
          tone="accent"
          onClick={() => setStatusFilter(statusFilter === 'answered' ? '' : 'answered')}
          active={statusFilter === 'answered'}
        />
        <KpiCard
          label="Approved & Reused"
          value={summary.approved}
          hint="Applied to nav & generation"
          tone="pass"
          onClick={() => setStatusFilter(statusFilter === 'approved' ? '' : 'approved')}
          active={statusFilter === 'approved'}
        />
      </div>

      {/* Create Question Form */}
      {showCreate && (
        <SectionCard
          title="Ask a New QA Clarification Question"
          actions={
            <Button size="icon" variant="ghost" onClick={() => setShowCreate(false)}>
              <X className="h-4 w-4" />
            </Button>
          }
        >
          <form onSubmit={onCreate} className="grid md:grid-cols-3 gap-3">
            <div className="md:col-span-3 space-y-1">
              <label className="text-xs font-semibold text-muted">Question *</label>
              <Input
                value={newForm.question}
                onChange={(e) => setNewForm((f) => ({ ...f, question: e.target.value }))}
                placeholder="e.g. Does Onboarding Screen 1 advance via swipe left, Next button tap, or both?"
                required
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-semibold text-muted">Category</label>
              <select
                className="h-9 w-full rounded-lg border border-border bg-surface px-3 text-sm"
                value={newForm.category}
                onChange={(e) => setNewForm((f) => ({ ...f, category: e.target.value }))}
              >
                <option value="navigation">Navigation</option>
                <option value="locator">Locator / Identifier</option>
                <option value="business_logic">Business Logic</option>
                <option value="validation">Input Validation</option>
                <option value="hardware">Hardware / Printer</option>
                <option value="state_reset">State Restoration</option>
                <option value="test_case_conflict">Manual Sheet Conflict</option>
              </select>
            </div>
            <div className="space-y-1">
              <label className="text-xs font-semibold text-muted">Priority</label>
              <select
                className="h-9 w-full rounded-lg border border-border bg-surface px-3 text-sm"
                value={newForm.priority}
                onChange={(e) => setNewForm((f) => ({ ...f, priority: e.target.value }))}
              >
                <option value="high">High</option>
                <option value="medium">Medium</option>
                <option value="low">Low</option>
              </select>
            </div>
            <div className="space-y-1">
              <label className="text-xs font-semibold text-muted">Module / Screen</label>
              <Input
                value={newForm.module}
                onChange={(e) => setNewForm((f) => ({ ...f, module: e.target.value }))}
                placeholder="e.g. Onboarding"
              />
            </div>
            <div className="md:col-span-3 space-y-1">
              <label className="text-xs font-semibold text-muted">Reason / Evidence</label>
              <Input
                value={newForm.reason}
                onChange={(e) => setNewForm((f) => ({ ...f, reason: e.target.value }))}
                placeholder="Why clarification is needed before automating"
              />
            </div>
            <div className="md:col-span-3 flex justify-end gap-2">
              <Button type="button" variant="secondary" onClick={() => setShowCreate(false)}>
                Cancel
              </Button>
              <Button type="submit" disabled={busy}>
                Create Question
              </Button>
            </div>
          </form>
        </SectionCard>
      )}

      {/* Filters */}
      <SectionCard bodyClassName="p-4">
        <div className="flex flex-wrap gap-2.5">
          <div className="relative flex-1 min-w-[220px] max-w-md">
            <Search className="h-4 w-4 text-muted absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
            <Input
              className="pl-9"
              placeholder="Search questions, modules, answers…"
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          </div>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={categoryFilter}
            onChange={(e) => setCategoryFilter(e.target.value)}
          >
            <option value="">All categories</option>
            <option value="navigation">Navigation</option>
            <option value="locator">Locator</option>
            <option value="business_logic">Business Logic</option>
            <option value="validation">Validation</option>
            <option value="hardware">Hardware</option>
            <option value="state_reset">State Reset</option>
          </select>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="">All statuses</option>
            <option value="open">Open</option>
            <option value="answered">Answered</option>
            <option value="approved">Approved</option>
            <option value="dismissed">Dismissed</option>
          </select>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={sourceFilter}
            onChange={(e) => setSourceFilter(e.target.value)}
            aria-label="Resolution source"
          >
            <option value="">All resolution sources</option>
            {RESOLUTION_SOURCES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={priorityFilter}
            onChange={(e) => setPriorityFilter(e.target.value)}
            aria-label="Priority"
          >
            <option value="">All priorities</option>
            <option value="high">High</option>
            <option value="medium">Medium</option>
            <option value="low">Low</option>
          </select>
          <Input
            className="w-40"
            placeholder="Module…"
            value={moduleFilter}
            onChange={(e) => setModuleFilter(e.target.value)}
          />
          <label className="flex items-center gap-1.5 text-xs text-muted">
            <input type="checkbox" checked={aiPendingOnly} onChange={(e) => setAiPendingOnly(e.target.checked)} />
            AI suggestion pending
          </label>
          <label className="flex items-center gap-1.5 text-xs text-muted">
            <input type="checkbox" checked={revalidationOnly} onChange={(e) => setRevalidationOnly(e.target.checked)} />
            Needs revalidation
          </label>
          {screenFilter && <Badge className="bg-blue-50 text-blue-700 border-blue-200">Screen #{screenFilter}</Badge>}
        </div>
        {aiStatus && (
          <div className="mt-2 text-[11px] text-muted">
            AI suggestions{' '}
            {aiStatus.ai?.available
              ? `available via ${(aiStatus.ai.providers || []).join(' → ') || 'configured provider'}`
              : `unavailable — ${aiStatus.ai?.reason || 'AI not configured'}`}{' '}
            · project AI
            tokens used: {aiStatus.usage?.total_tokens ?? 0} (QA suggestions {aiStatus.usage?.qa_suggestion_tokens_in ?? 0} in /{' '}
            {aiStatus.usage?.qa_suggestion_tokens_out ?? 0} out · DFD vision {aiStatus.usage?.dfd_analysis_tokens_in ?? 0} in /{' '}
            {aiStatus.usage?.dfd_analysis_tokens_out ?? 0} out)
          </div>
        )}
      </SectionCard>

      {/* Split Master-Detail Workspace */}
      <div className="grid xl:grid-cols-12 gap-4">
        <SectionCard className="xl:col-span-5" title={`Clarification Queue (${items.length})`} bodyClassName="p-0">
          {items.length === 0 ? (
            <div className="p-6">
              <EmptyState
                icon={<HelpCircle className="h-8 w-8" />}
                title="No QA clarifications in queue"
                description="Click 'Discover & Sync Questions' to scan unresolved Figma navigation, missing locators, and ambiguous screen transitions."
                action={
                  <Button variant="accent" onClick={onSync} disabled={busy}>
                    Discover &amp; Sync Questions
                  </Button>
                }
              />
            </div>
          ) : (
            <div className="max-h-[68vh] overflow-y-auto divide-y divide-border/70">
              {items.map((item) => (
                <div
                  key={item.id}
                  onClick={() => {
                    setActive(item)
                    setMessage(null)
                    setError(null)
                    setAnswerText(item.answer || '')
                    setAssignEmail(item.assigned_to || '')
                    setSelectedDestScreenId(item.answer_meta?.to_screen_id ? String(item.answer_meta.to_screen_id) : '')
                    setSelectedSourceScreenId(item.answer_meta?.from_screen_id ? String(item.answer_meta.from_screen_id) : '')
                  }}
                  className={cn(
                    'px-4 py-3 cursor-pointer transition hover:bg-slate-50/70 dark:hover:bg-slate-900/40 flex items-start gap-2.5',
                    active?.id === item.id && 'bg-blue-50/60 dark:bg-blue-950/30 border-l-2 border-l-accent',
                  )}
                >
                  <input
                    type="checkbox"
                    className="mt-1"
                    checked={selectedIds.has(item.id)}
                    onClick={(e) => e.stopPropagation()}
                    onChange={() => toggleSelect(item.id)}
                  />
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-xs font-bold text-accent">{item.question_id}</span>
                      <div className="flex items-center gap-1">
                        <Badge className="text-[10px] bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-200">
                          {item.category}
                        </Badge>
                        <Badge className={statusBadge(statusTone(item.status))}>{item.status}</Badge>
                      </div>
                    </div>
                    <div className="text-xs font-medium text-navy-950 dark:text-white line-clamp-2">
                      {item.question}
                    </div>
                    <div className="text-[11px] text-muted truncate">
                      {item.screen_name || item.module || 'Project-wide'} · Priority: {item.priority}
                      {item.answer_meta?.resolution_source ? ` · ${item.answer_meta.resolution_source}` : ''}
                    </div>
                    {(item.revalidation_required ||
                      suggestions.some((s) => s.clarification_id === item.id && s.status === 'pending')) && (
                      <div className="flex gap-1">
                        {item.revalidation_required && (
                          <Badge className="text-[10px] bg-amber-50 text-amber-800 border-amber-200">Needs revalidation</Badge>
                        )}
                        {suggestions.some((s) => s.clarification_id === item.id && s.status === 'pending') && (
                          <Badge className="text-[10px] bg-violet-50 text-violet-700 border-violet-200">AI suggestion</Badge>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </SectionCard>

        <SectionCard
          className="xl:col-span-7"
          title={active ? `${active.question_id} · ${active.screen_name || active.module || active.category}` : 'Clarification Details'}
          subtitle={active ? `Category: ${active.category} · Priority: ${active.priority} · Node: ${active.figma_node_id || '—'}` : 'Select a question on the left to answer or approve'}
          actions={
            active && (
              <div className="flex flex-wrap gap-1.5">
                {active.status !== 'open' && (
                  <Button size="sm" variant="secondary" disabled={busy} onClick={() => onState('reopen')}>
                    <RotateCcw className="h-3.5 w-3.5" />
                    Reopen
                  </Button>
                )}
                <Button size="sm" variant="secondary" disabled={busy} onClick={onRegenerateImpacted}>
                  <Sparkles className="h-3.5 w-3.5" />
                  Regenerate Impacted
                </Button>
              </div>
            )
          }
        >
          {!active ? (
            <EmptyState
              icon={<HelpCircle className="h-8 w-8" />}
              title="Select a clarification"
              description="Review evidence, choose or enter the confirmed QA answer, approve it, and regenerate impacted test cases & scripts."
            />
          ) : (
            <div className="space-y-4 text-sm">
              <div className="rounded-xl border border-border bg-slate-50/70 dark:bg-slate-900/40 p-4 space-y-2">
                <div className="font-semibold text-navy-950 dark:text-white">{active.question}</div>
                {active.reason && <div className="text-xs text-muted">{active.reason}</div>}
                <div className="flex flex-wrap gap-3 text-[11px] text-muted pt-1">
                  <span>Impacted Nav Flows: {(active.impacted?.nav_flow_ids || []).length}</span>
                  <span>Impacted Test Cases: {(active.impacted?.case_ids || []).length}</span>
                  <span>Impacted Scripts: {(active.impacted?.script_ids || []).length}</span>
                </div>
              </div>

              {active.revalidation_required && (
                <AlertBanner
                  tone="warning"
                  title="Needs revalidation"
                  message="The Figma screen or approved DFD this answer depended on has changed. Re-confirm the answer to clear this flag."
                />
              )}

              {activeSuggestion ? (
                <div className="rounded-xl border border-violet-200 bg-violet-50/50 dark:border-violet-900/60 dark:bg-violet-950/20 p-4 space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Sparkles className="h-4 w-4 text-violet-600" />
                      <span className="text-xs font-semibold text-violet-800 dark:text-violet-200">{activeSuggestion.label}</span>
                      <Badge className="bg-white text-violet-700 border-violet-200">{activeSuggestion.status}</Badge>
                    </div>
                    <span className="text-[11px] text-muted tabular-nums">
                      {activeSuggestion.provider || 'ai'} · {activeSuggestion.model} · tokens {activeSuggestion.tokens_in} in /{' '}
                      {activeSuggestion.tokens_out} out
                    </span>
                  </div>
                  <div className="text-sm font-medium text-navy-950 dark:text-white">
                    Suggested answer: {activeSuggestion.suggested_answer || '—'}
                    {activeSuggestion.suggested_screen && (
                      <span className="text-xs text-muted"> → Figma screen {activeSuggestion.suggested_screen}</span>
                    )}
                  </div>
                  {activeSuggestion.reasoning && <div className="text-xs text-muted">Reasoning: {activeSuggestion.reasoning}</div>}
                  <div className="text-xs">
                    Evidence-based confidence:{' '}
                    <strong className="tabular-nums">{Math.round((activeSuggestion.confidence || 0) * 100)}%</strong>
                    {(activeSuggestion.confidence_basis || []).length > 0 && (
                      <ul className="mt-1 list-disc pl-5 text-[11px] text-muted">
                        {activeSuggestion.confidence_basis.map((b: any, i: number) => (
                          <li key={i}>{typeof b === 'string' ? b : `${b.signal}: +${b.weight}`}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                  <details className="text-[11px] text-muted">
                    <summary className="cursor-pointer">Figma / DFD evidence, KB rules and previous answers</summary>
                    {activeSuggestion.evidence?.screen?.id && (
                      <SuggestionScreenPreview screenId={activeSuggestion.evidence.screen.id} />
                    )}
                    <pre className="mt-1 max-h-48 overflow-auto rounded bg-white/70 dark:bg-slate-950/50 p-2">
                      {JSON.stringify(
                        {
                          figma: activeSuggestion.evidence?.figma,
                          dfd: activeSuggestion.evidence?.dfd,
                          kb_rules: activeSuggestion.evidence?.kb_rules,
                          previous_answers: activeSuggestion.evidence?.previous_answers,
                          impacted: activeSuggestion.evidence?.impacted,
                        },
                        null,
                        2,
                      )}
                    </pre>
                  </details>
                  {activeSuggestion.status === 'pending' && (
                    <div className="flex flex-wrap gap-2">
                      <Button size="sm" variant="accent" disabled={busy} onClick={() => onDecideAi('accept')}>
                        Accept AI Suggestion
                      </Button>
                      <Button size="sm" variant="secondary" disabled={busy || !answerText.trim()} onClick={() => onDecideAi('edit')}
                        title="Approves the answer currently in the 'Confirmed QA Answer' box">
                        Edit and Approve
                      </Button>
                      <Button size="sm" variant="secondary" disabled={busy} onClick={() => onDecideAi('reject')}>
                        Reject Suggestion
                      </Button>
                      <Button size="sm" variant="ghost" onClick={() => setAnswerText(activeSuggestion.suggested_answer || '')}>
                        Copy to answer box
                      </Button>
                    </div>
                  )}
                </div>
              ) : (
                active.status === 'open' && (
                  <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
                    <Button
                      size="sm"
                      variant="secondary"
                      disabled={busy || aiStatus?.ai?.available === false}
                      title={aiStatus?.ai?.available === false ? aiStatus.ai.reason : undefined}
                      onClick={() => onGenerateAi([active.id])}
                      data-testid="ai-suggest-answer"
                    >
                      <Sparkles className="h-3.5 w-3.5" />
                      Suggest Answer
                    </Button>
                    <AiActionButton
                      module="assistant"
                      action="explain_issue"
                      label="Explain Issue"
                      body={{ context_module: 'clarifications', title: active.question, details: JSON.stringify({ category: active.category, options: active.options, evidence: active.evidence }).slice(0, 3500) }}
                    />
                    {aiStatus?.ai?.available === false
                      ? aiStatus.ai.reason
                      : 'AI suggestions are never auto-approved; QA must accept, edit or answer manually.'}
                  </div>
                )
              )}

              {/* Supported Options (e.g. destination screens for nav questions) */}
              {Array.isArray(active.options) && active.options.length > 0 && (
                <div className="space-y-1.5">
                  <div className="text-xs font-semibold text-muted">Supported Options (click to apply)</div>
                  <div className="flex flex-wrap gap-1.5 max-h-28 overflow-y-auto">
                    {active.options.map((opt: any, idx: number) => (
                      <button
                        key={idx}
                        type="button"
                        onClick={() => {
                          setAnswerText(opt.label || String(opt.value))
                          if (opt.screen_id) setSelectedDestScreenId(String(opt.screen_id))
                        }}
                        className="rounded-lg border border-border bg-surface px-2.5 py-1 text-xs hover:border-accent transition"
                      >
                        {opt.label || opt.value}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {active.category === 'navigation' && !active.screen_id && active.evidence?.flow_id != null && (
                <div className="space-y-1.5">
                  <label className="text-xs font-semibold text-muted">
                    Source screen (Figma did not record where this connection starts — required to approve)
                  </label>
                  <select
                    className="h-8 w-full rounded-lg border border-border bg-surface px-2 text-xs"
                    value={selectedSourceScreenId}
                    onChange={(e) => setSelectedSourceScreenId(e.target.value)}
                  >
                    <option value="">Select source screen…</option>
                    {(active.options || [])
                      .filter((opt: any) => opt.screen_id)
                      .map((opt: any) => (
                        <option key={opt.screen_id} value={String(opt.screen_id)}>
                          {opt.label}
                        </option>
                      ))}
                  </select>
                </div>
              )}

              <div className="space-y-1.5">
                <label className="text-xs font-semibold text-muted">Confirmed QA Answer</label>
                <textarea
                  className="w-full min-h-24 rounded-xl border border-border bg-surface p-3 text-xs"
                  value={answerText}
                  onChange={(e) => {
                    setAnswerText(e.target.value)
                    setSelectedDestScreenId('')
                  }}
                  placeholder="Enter confirmed destination, swipe direction, expected behavior, or locator mapping…"
                />
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Input
                    className="h-8 w-52 text-xs"
                    placeholder="Assign user email…"
                    value={assignEmail}
                    onChange={(e) => setAssignEmail(e.target.value)}
                  />
                  <Button size="sm" variant="secondary" disabled={busy} onClick={() => onState('assign')}>
                    <UserPlus className="h-3.5 w-3.5" />
                    Assign
                  </Button>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Button size="sm" variant="secondary" disabled={busy || !answerText.trim()} onClick={() => onAnswer(false)}>
                    Save Answer
                  </Button>
                  <Button size="sm" variant="accent" disabled={busy || !answerText.trim()} onClick={() => onAnswer(true)}
                    title="Provide Manual Answer — approved as Manual QA Approval">
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    {busy ? 'Saving…' : 'Answer & Approve'}
                  </Button>
                </div>
              </div>
              {active.status === 'approved' && (
                <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
                  <span>Resolution source: {active.answer_meta?.resolution_source || 'Manual QA Approval'}</span>
                  <Button size="sm" variant="secondary" disabled={busy} onClick={() => onSaveKnowledge('project')}>
                    Save to Project KB
                  </Button>
                  <Button size="sm" variant="secondary" disabled={busy} onClick={() => onSaveKnowledge('global')}
                    title="QA Lead / Administrator only; screen-specific answers cannot become global rules">
                    Save as Global Knowledge Rule
                  </Button>
                  <Button size="sm" variant="ghost" disabled={busy} onClick={onRegenerateImpacted}>
                    Regenerate Impacted Records
                  </Button>
                </div>
              )}
              {!answerText.trim() && (
                <div className="text-[11px] text-muted">Enter an answer or click a supported option to enable Save / Approve.</div>
              )}
              {error && <AlertBanner tone="error" message={error} />}
              {message && <AlertBanner tone="success" message={message} />}

              {/* Resolution History */}
              {Array.isArray(active.history) && active.history.length > 0 && (
                <div className="border-t border-border pt-3 space-y-1.5">
                  <div className="text-xs font-semibold uppercase tracking-wide text-muted">Resolution History</div>
                  <div className="space-y-1 max-h-36 overflow-y-auto text-xs">
                    {active.history.map((h: any, idx: number) => (
                      <div key={idx} className="flex justify-between gap-2 text-muted">
                        <span>
                          <strong className="text-navy-950 dark:text-slate-200">{h.action}</strong> by {h.actor}
                          {h.detail ? ` — ${h.detail}` : ''}
                        </span>
                        <span className="shrink-0 text-[11px]">{h.ts ? new Date(h.ts).toLocaleString() : ''}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </SectionCard>
      </div>
    </div>
  )
}
