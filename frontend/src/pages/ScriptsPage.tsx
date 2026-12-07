import { useEffect, useMemo, useState } from 'react'
import { ClearModuleDataButton } from '@/components/ClearModuleDataButton'
import { AiActionButton } from '@/components/AiActionButton'
import { useNavigate } from 'react-router-dom'
import {
  AlertTriangle,
  CheckCircle2,
  Code2,
  Download,
  FileCode2,
  Pencil,
  Play,
  RefreshCw,
  Save,
  Search,
  ShieldAlert,
  Sparkles,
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
import { selectedCasesKey, useProject } from '@/lib/project'
import { saveWorkflowContext } from '@/lib/workflowContext'

const PY_KEYWORDS = new Set([
  'import',
  'from',
  'as',
  'def',
  'class',
  'return',
  'if',
  'elif',
  'else',
  'for',
  'while',
  'in',
  'not',
  'and',
  'or',
  'try',
  'except',
  'finally',
  'with',
  'raise',
  'assert',
  'pass',
  'True',
  'False',
  'None',
  'pytest',
])

function HighlightedPython({ code }: { code: string }) {
  const lines = code.split('\n')
  return (
    <div className="rounded-xl border border-slate-800 bg-[#0d1321] text-slate-100 font-mono text-xs overflow-auto max-h-[56vh]">
      <table className="w-full border-collapse">
        <tbody>
          {lines.map((line, idx) => {
            const commentIdx = line.indexOf('#')
            const codePart = commentIdx >= 0 ? line.slice(0, commentIdx) : line
            const commentPart = commentIdx >= 0 ? line.slice(commentIdx) : ''
            const tokens = codePart.split(/("[^"]*"|'[^']*'|\b[A-Za-z_][A-Za-z0-9_]*\b|\b\d+\b)/g)
            return (
              <tr key={idx} className="hover:bg-white/5">
                <td className="select-none px-3 py-0.5 text-right text-slate-500 w-10 border-r border-slate-800/80">
                  {idx + 1}
                </td>
                <td className="px-3 py-0.5 whitespace-pre">
                  {tokens.map((tok, tIdx) => {
                    if (!tok) return null
                    if ((tok.startsWith('"') && tok.endsWith('"')) || (tok.startsWith("'") && tok.endsWith("'"))) {
                      return (
                        <span key={tIdx} className="text-emerald-300">
                          {tok}
                        </span>
                      )
                    }
                    if (/^\d+$/.test(tok)) {
                      return (
                        <span key={tIdx} className="text-amber-300">
                          {tok}
                        </span>
                      )
                    }
                    if (PY_KEYWORDS.has(tok)) {
                      return (
                        <span key={tIdx} className="text-sky-400 font-semibold">
                          {tok}
                        </span>
                      )
                    }
                    if (tok.startsWith('@')) {
                      return (
                        <span key={tIdx} className="text-purple-300">
                          {tok}
                        </span>
                      )
                    }
                    return <span key={tIdx}>{tok}</span>
                  })}
                  {commentPart && <span className="text-slate-400 italic">{commentPart}</span>}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

export function ScriptsPage() {
  const { project } = useProject()
  const navigate = useNavigate()
  const [platform, setPlatform] = useState<'android' | 'ios'>('android')
  const [scripts, setScripts] = useState<any[]>([])
  const [selected, setSelected] = useState<any | null>(null)
  const [content, setContent] = useState('')
  const [editorMode, setEditorMode] = useState<'preview' | 'edit'>('preview')
  const [search, setSearch] = useState('')
  const [readinessFilter, setReadinessFilter] = useState('')
  const [caseIds, setCaseIds] = useState('SENSE-UI-0003,SENSE-UI-0004,SENSE-UI-0005,SENSE-UI-0006')
  const [module, setModule] = useState('02 Onboarding')
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [validation, setValidation] = useState<any | null>(null)

  const load = async (plat = platform) => {
    setError(null)
    const rows = await api.scripts({ platform: plat })
    setScripts(rows)
    if (rows.length > 0 && !selected) {
      setSelected(rows[0])
      setContent(rows[0].content || '')
    }
  }

  useEffect(() => {
    const stored = localStorage.getItem(selectedCasesKey(project?.id))
    if (stored) {
      try {
        const ids = JSON.parse(stored)
        if (Array.isArray(ids) && ids.length) setCaseIds(ids.join(','))
      } catch {
        /* ignore */
      }
    }
    load(platform).catch((e) => setError(String(e.message || e)))
  }, [project?.id, platform])

  const counts = useMemo(() => {
    let ready = 0
    let draft = 0
    let blocked = 0
    let runtimeVerified = 0
    for (const s of scripts) {
      if (s.readiness_status === 'Runtime Verified') runtimeVerified += 1
      else if (s.readiness_status === 'Ready for Execution') ready += 1
      else if (s.readiness_status === 'Blocked' || !s.syntax_valid) blocked += 1
      else draft += 1
    }
    return { total: scripts.length, ready, draft, blocked, runtimeVerified }
  }, [scripts])

  const filteredScripts = useMemo(() => {
    const q = search.trim().toLowerCase()
    return scripts.filter((s) => {
      if (readinessFilter && (s.readiness_status || 'Draft') !== readinessFilter) return false
      if (!q) return true
      return (
        String(s.case_id || '').toLowerCase().includes(q) ||
        String(s.script_kind || '').toLowerCase().includes(q) ||
        String(s.file_path || '').toLowerCase().includes(q)
      )
    })
  }, [scripts, search, readinessFilter])

  const generate = async (mode: 'selected' | 'module' | 'bulk' | 'invalid') => {
    setBusy(true)
    setMessage(null)
    setError(null)
    try {
      const body: any = { platform }
      if (mode === 'selected') body.case_ids = caseIds.split(',').map((s) => s.trim()).filter(Boolean)
      if (mode === 'module') body.module = module
      if (mode === 'bulk') body.bulk_all = true
      if (mode === 'invalid') {
        const invalidIds = scripts.filter((s) => !s.syntax_valid).map((s) => s.case_id)
        if (!invalidIds.length) {
          setMessage('No invalid scripts to regenerate.')
          return
        }
        body.case_ids = invalidIds
      }
      const rows = await api.generateScripts(body)
      setMessage(`Generated ${rows.length} script(s) (${rows.filter((r) => r.syntax_valid).length} syntax-valid).`)
      await load(platform)
      if (rows[0]) {
        setSelected(rows[0])
        setContent(rows[0].content || '')
      }
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const validateAll = async () => {
    setBusy(true)
    setError(null)
    try {
      const report = await api.scriptValidation({ platform })
      setValidation(report)
      const summary = Object.entries(report.by_readiness || {})
        .map(([k, v]) => `${k}: ${v}`)
        .join(' · ')
      setMessage(`Static validation of ${report.total} script(s) · ${summary} · ${report.with_issues} with issues`)
      await load(platform)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const validateSelected = async () => {
    if (!selected) return
    setError(null)
    try {
      const report = await api.scriptValidation({ ids: [selected.id] })
      const item = report.items?.[0]
      setValidation(report)
      setMessage(
        item?.issues?.length
          ? `${selected.case_id} (${item.readiness_status}) · issues: ${item.issues.join('; ')}`
          : `${selected.case_id} · Validation OK (${item?.readiness_status ?? selected.readiness_status})`,
      )
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    }
  }

  const viewScript = (s: any) => {
    setSelected(s)
    setContent(s.content || '')
    setEditorMode('preview')
  }

  const issuesById = new Map<number, string[]>((validation?.items || []).map((i: any) => [i.script_id, i.issues]))

  const sendToExecution = () => {
    const ready = scripts.filter(
      (s) => s.syntax_valid && (s.readiness_status === 'Ready for Execution' || s.readiness_status === 'Runtime Verified'),
    )
    const target = ready.length ? ready : scripts.filter((s) => s.syntax_valid)
    saveWorkflowContext(project?.id, {
      caseIds: target.map((s) => s.case_id),
      scriptIds: target.map((s) => s.id),
    })
    navigate('/execution')
  }

  const parseSemantic = (raw?: string | null) => {
    if (!raw) return null
    try {
      return JSON.parse(raw)
    } catch {
      return null
    }
  }

  const save = async () => {
    if (!selected) return
    setBusy(true)
    setError(null)
    try {
      const updated = (await api.updateScript(selected.id, content)) as any
      setSelected(updated)
      setMessage(updated.syntax_valid ? 'Saved edits — Python AST syntax valid.' : `Saved — ${updated.syntax_message}`)
      await load(platform)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const selectedSemantic = selected ? parseSemantic(selected.semantic_json) : null
  const selectedIssues = selected ? issuesById.get(selected.id) || [] : []

  return (
    <div className="space-y-6">
      <PageHeader
        title="Automation Scripts"
        subtitle={
          <>
            Executable Appium Python suite for{' '}
            <span className="font-semibold text-navy-950 dark:text-white">{project?.name}</span> · deterministic
            actions, real assertions, and explicit blocker tracking.
          </>
        }
        actions={
          <>
            <ClearModuleDataButton module="scripts" />
            <select
              aria-label="Script platform"
              className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
              value={platform}
              onChange={(e) => setPlatform(e.target.value as 'android' | 'ios')}
            >
              <option value="android">Android</option>
              <option value="ios">iOS</option>
            </select>
            <Button size="sm" variant="secondary" disabled={busy} onClick={validateAll}>
              <CheckCircle2 className="h-3.5 w-3.5" />
              Validate All
            </Button>
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => generate('invalid')}>
              <RefreshCw className="h-3.5 w-3.5" />
              Regenerate Invalid
            </Button>
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => generate('bulk')}>
              <Sparkles className="h-3.5 w-3.5" />
              Generate All
            </Button>
            <Button size="sm" variant="accent" disabled={busy || scripts.length === 0} onClick={sendToExecution}>
              <Play className="h-3.5 w-3.5" />
              Send to Execution
            </Button>
          </>
        }
      />

      {error && <AlertBanner tone="error" message={error} />}
      {message && <AlertBanner tone="info" message={message} />}

      {/* Readiness KPI Strip */}
      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3">
        <KpiCard
          label="Total Scripts"
          value={counts.total}
          hint={`${platform.toUpperCase()} Appium Python`}
          icon={<FileCode2 className="h-4 w-4" />}
          onClick={() => setReadinessFilter('')}
          active={readinessFilter === ''}
        />
        <KpiCard
          label="Ready for Execution"
          value={counts.ready}
          hint="Syntax OK + verified/mapped locators"
          tone="accent"
          onClick={() => setReadinessFilter(readinessFilter === 'Ready for Execution' ? '' : 'Ready for Execution')}
          active={readinessFilter === 'Ready for Execution'}
        />
        <KpiCard
          label="Runtime Verified"
          value={counts.runtimeVerified}
          hint="Passed on physical device"
          tone="pass"
          onClick={() => setReadinessFilter(readinessFilter === 'Runtime Verified' ? '' : 'Runtime Verified')}
          active={readinessFilter === 'Runtime Verified'}
        />
        <KpiCard
          label="Draft"
          value={counts.draft}
          hint="Unverified locators"
          onClick={() => setReadinessFilter(readinessFilter === 'Draft' ? '' : 'Draft')}
          active={readinessFilter === 'Draft'}
        />
        <KpiCard
          label="Blocked"
          value={counts.blocked}
          hint="Missing locators or syntax error"
          tone={counts.blocked > 0 ? 'fail' : 'default'}
          onClick={() => setReadinessFilter(readinessFilter === 'Blocked' ? '' : 'Blocked')}
          active={readinessFilter === 'Blocked'}
        />
      </div>

      {/* Targeted Generation Controls */}
      <SectionCard
        title="Targeted Script Generation & Exports"
        actions={
          <div className="flex items-center gap-2 text-xs">
            <a
              className="inline-flex items-center gap-1 rounded-lg border border-border bg-surface px-2.5 py-1 font-medium text-accent hover:border-accent/60"
              href={withProject(`/api/scripts/export/zip?platform=${platform}`)}
            >
              <Download className="h-3.5 w-3.5" />
              Download ZIP
            </a>
            <a
              className="inline-flex items-center gap-1 rounded-lg border border-border bg-surface px-2.5 py-1 font-medium text-accent hover:border-accent/60"
              href={withProject(`/api/reports/scripts/download?platform=${platform}`)}
            >
              <Download className="h-3.5 w-3.5" />
              Validation CSV
            </a>
          </div>
        }
        bodyClassName="p-4"
      >
        <div className="grid md:grid-cols-2 gap-3">
          <div className="flex items-end gap-2">
            <div className="flex-1 space-y-1">
              <label className="text-xs font-semibold text-muted">Case IDs (comma-separated)</label>
              <Input value={caseIds} onChange={(e) => setCaseIds(e.target.value)} />
            </div>
            <Button disabled={busy} onClick={() => generate('selected')}>
              Generate Selected
            </Button>
          </div>
          <div className="flex items-end gap-2">
            <div className="flex-1 space-y-1">
              <label className="text-xs font-semibold text-muted">Module Name</label>
              <Input value={module} onChange={(e) => setModule(e.target.value)} />
            </div>
            <Button variant="secondary" disabled={busy} onClick={() => generate('module')}>
              Generate Module
            </Button>
          </div>
        </div>
      </SectionCard>

      {/* Master-Detail Code Workspace */}
      <div className="grid xl:grid-cols-12 gap-4">
        <SectionCard
          className="xl:col-span-5"
          title={`Scripts (${filteredScripts.length})`}
          actions={
            <div className="relative w-44">
              <Search className="h-3.5 w-3.5 text-muted absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
              <Input
                className="h-8 pl-8 text-xs"
                placeholder="Filter scripts…"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            </div>
          }
          bodyClassName="p-0"
        >
          {filteredScripts.length === 0 ? (
            <div className="p-6">
              <EmptyState
                icon={<Code2 className="h-7 w-7" />}
                title="No scripts available"
                description="Generate Appium Python scripts from your approved test cases above."
              />
            </div>
          ) : (
            <div className="max-h-[68vh] overflow-y-auto divide-y divide-border/70">
              {filteredScripts.map((s) => {
                const sem = parseSemantic(s.semantic_json)
                const isSelected = selected?.id === s.id
                const issueCount = issuesById.get(s.id)?.length
                return (
                  <button
                    key={s.id}
                    type="button"
                    onClick={() => viewScript(s)}
                    className={cn(
                      'w-full px-4 py-3 text-left transition flex items-center justify-between gap-3 hover:bg-slate-50/70 dark:hover:bg-slate-900/40',
                      isSelected && 'bg-blue-50/60 dark:bg-blue-950/30 border-l-2 border-l-accent',
                    )}
                  >
                    <div className="min-w-0 space-y-1">
                      <div className="flex items-center gap-2">
                        <span className="font-mono text-xs font-bold text-navy-950 dark:text-white">{s.case_id}</span>
                        <span className="text-[11px] text-muted">{s.script_kind}</span>
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted tabular-nums">
                        <span>{sem ? `${sem.action_count ?? 0} actions · ${sem.assertion_count ?? 0} assertions` : '—'}</span>
                        {sem?.blocked && (
                          <span className="inline-flex items-center gap-0.5 text-fail font-semibold">
                            <AlertTriangle className="h-3 w-3" />
                            Blocked
                          </span>
                        )}
                        {issueCount != null && issueCount > 0 && (
                          <span className="text-blocked font-semibold">· {issueCount} issue(s)</span>
                        )}
                      </div>
                    </div>
                    <div className="flex flex-col items-end gap-1 shrink-0">
                      <Badge className={statusBadge(s.syntax_valid ? 'passed' : 'failed')}>
                        {s.syntax_valid ? 'AST OK' : 'Invalid'}
                      </Badge>
                      <Badge
                        className={statusBadge(
                          s.readiness_status === 'Ready for Execution' || s.readiness_status === 'Runtime Verified'
                            ? 'passed'
                            : s.readiness_status === 'Blocked'
                              ? 'failed'
                              : 'blocked',
                        )}
                      >
                        {s.readiness_status || 'Draft'}
                      </Badge>
                    </div>
                  </button>
                )
              })}
            </div>
          )}
        </SectionCard>

        <SectionCard
          className="xl:col-span-7"
          title={
            selected ? (
              <span className="inline-flex items-center gap-2">
                <span className="font-mono">{selected.case_id}</span>
                <Badge className={statusBadge(selected.syntax_valid ? 'passed' : 'failed')}>
                  {selected.syntax_valid ? 'Syntax Valid' : 'Syntax Error'}
                </Badge>
              </span>
            ) : (
              'Appium Python Code Preview'
            )
          }
          subtitle={
            selected
              ? `${selected.file_path || ''}${selected.updated_at ? ` · Updated ${new Date(selected.updated_at).toLocaleString()}` : ''}`
              : 'Select a script from the list to inspect its syntax-highlighted Python code and blockers'
          }
          actions={
            selected && (
              <div className="flex flex-wrap items-center gap-1.5">
                <AiActionButton key={selected.id} module="script_review" action="validate_script" label="Validate Script" body={{ script_id: selected.id }} />
                <AiActionButton
                  key={`resolve-${selected.id}`}
                  module="assistant"
                  action="suggest_resolution"
                  label="Suggest Resolution"
                  body={{
                    context_module: 'scripts',
                    title: `Suggest a resolution for script ${selected.case_id} (${selected.readiness_status || 'Draft'})`,
                    details: JSON.stringify({
                      case_id: selected.case_id,
                      readiness_status: selected.readiness_status,
                      syntax_valid: selected.syntax_valid,
                      syntax_message: selected.syntax_message,
                    }),
                  }}
                />
                <div className="inline-flex rounded-lg border border-border bg-surface p-0.5 text-xs">
                  <button
                    type="button"
                    onClick={() => setEditorMode('preview')}
                    className={cn(
                      'rounded px-2.5 py-1 font-medium inline-flex items-center gap-1',
                      editorMode === 'preview' ? 'bg-navy-900 text-white dark:bg-accent' : 'text-muted',
                    )}
                  >
                    <Code2 className="h-3 w-3" />
                    Preview
                  </button>
                  <button
                    type="button"
                    onClick={() => setEditorMode('edit')}
                    className={cn(
                      'rounded px-2.5 py-1 font-medium inline-flex items-center gap-1',
                      editorMode === 'edit' ? 'bg-navy-900 text-white dark:bg-accent' : 'text-muted',
                    )}
                  >
                    <Pencil className="h-3 w-3" />
                    Edit
                  </button>
                </div>
                <Button size="sm" variant="secondary" onClick={validateSelected}>
                  Validate
                </Button>
                <a
                  className="inline-flex h-8 items-center gap-1 rounded-lg border border-border bg-surface px-2.5 text-xs font-medium text-accent hover:border-accent/60"
                  href={withProject(`/api/scripts/${selected.id}/download`)}
                >
                  <Download className="h-3.5 w-3.5" />
                  .py
                </a>
                {editorMode === 'edit' && (
                  <Button size="sm" disabled={busy} onClick={save}>
                    <Save className="h-3.5 w-3.5" />
                    Save
                  </Button>
                )}
              </div>
            )
          }
        >
          {!selected ? (
            <EmptyState
              icon={<FileCode2 className="h-8 w-8" />}
              title="No script selected"
              description="Click any script row on the left to inspect its Appium Python source code, semantic actions, and explicit readiness blockers."
            />
          ) : (
            <div className="space-y-4">
              {/* Explicit Blocker & Semantic Info */}
              {(selectedSemantic?.blocked || selectedIssues.length > 0 || !selected.syntax_valid) && (
                <div className="rounded-xl border border-amber-300 bg-amber-50/70 dark:border-amber-800 dark:bg-amber-950/30 p-3.5 text-xs space-y-1.5">
                  <div className="font-semibold text-amber-950 dark:text-amber-200 flex items-center gap-1.5">
                    <ShieldAlert className="h-4 w-4 shrink-0" />
                    Explicit Script Blockers &amp; Validation Issues
                  </div>
                  {!selected.syntax_valid && selected.syntax_message && (
                    <div className="text-fail font-mono">Syntax: {selected.syntax_message}</div>
                  )}
                  {selectedSemantic?.blocked_reason && (
                    <div className="text-amber-900 dark:text-amber-200">
                      Semantic Blocker: {selectedSemantic.blocked_reason}
                    </div>
                  )}
                  {selectedIssues.map((iss, idx) => (
                    <div key={idx} className="text-amber-900 dark:text-amber-200">
                      • {iss}
                    </div>
                  ))}
                </div>
              )}

              {editorMode === 'preview' ? (
                <HighlightedPython code={content || '# Empty script'} />
              ) : (
                <textarea
                  className="w-full h-[56vh] font-mono text-xs rounded-xl border border-border bg-slate-950 text-slate-100 p-4 leading-relaxed"
                  value={content}
                  onChange={(e) => setContent(e.target.value)}
                />
              )}
            </div>
          )}
        </SectionCard>
      </div>
    </div>
  )
}
