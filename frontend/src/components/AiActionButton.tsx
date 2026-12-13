import { useEffect, useState } from 'react'
import { Sparkles, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { AlertBanner } from '@/components/ui/card'
import { api, type AiActionResult, type AiAvailability, type AiModuleSuggestion } from '@/lib/api'

const errText = (e: unknown) => (e instanceof Error ? e.message : String(e))

/** Contextual AI action (deterministic first; AI output is a suggestion with Accept / Edit / Reject). */
export function AiActionButton({
  module,
  action,
  label,
  body = {},
  size = 'sm',
  onChanged,
}: {
  module: string
  action: string
  label: string
  body?: Record<string, unknown>
  size?: 'sm' | 'default'
  onChanged?: () => void
}) {
  const [avail, setAvail] = useState<AiAvailability | null>(null)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<AiActionResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [token, setToken] = useState<string | null>(null)
  const [elapsed, setElapsed] = useState(0)
  const [cancelling, setCancelling] = useState(false)

  useEffect(() => {
    api.aiAvailability(module).then(setAvail).catch(() => setAvail(null))
  }, [module])

  useEffect(() => {
    if (!busy) return
    const started = Date.now()
    const timer = window.setInterval(() => setElapsed(Math.floor((Date.now() - started) / 1000)), 1000)
    return () => window.clearInterval(timer)
  }, [busy])

  const run = async () => {
    const clientToken = `${action}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
    setToken(clientToken)
    setElapsed(0)
    setCancelling(false)
    setBusy(true)
    setError(null)
    try {
      setResult(await api.aiAnalyse({ action, ...body, client_token: clientToken }))
    } catch (e) {
      setError(errText(e))
    } finally {
      setBusy(false)
      setToken(null)
    }
  }

  const cancel = async () => {
    if (!token) return
    setCancelling(true)
    try {
      await api.aiCancelAnalyse(token)
    } catch (e) {
      setError(errText(e))
    }
  }

  const disabled = !avail?.available
  return (
    <>
      <Button
        size={size}
        variant="secondary"
        onClick={run}
        disabled={busy || disabled}
        title={disabled ? avail?.reason || 'AI unavailable' : `${label} (AI suggestion — requires QA approval)`}
        data-testid={`ai-${action}`}
      >
        <Sparkles className="h-3.5 w-3.5" /> {busy ? `Analysing… ${elapsed}s` : label}
      </Button>
      {busy && (
        <Button size={size} variant="ghost" onClick={cancel} disabled={cancelling} data-testid={`ai-cancel-${action}`}>
          {cancelling ? 'Cancelling…' : 'Cancel'}
        </Button>
      )}
      {error && (
        <span className="inline-flex items-center gap-1.5 text-xs text-fail">
          <span>{error}</span>
          <Button size="sm" variant="ghost" onClick={run}>
            Retry
          </Button>
        </span>
      )}
      {result && (
        <AiResultDialog
          result={result}
          onClose={() => setResult(null)}
          onChanged={onChanged}
          onRetry={() => {
            setResult(null)
            void run()
          }}
        />
      )}
    </>
  )
}

function SuggestionStructuredBody({ s }: { s: AiModuleSuggestion }) {
  const p = s.payload || {}
  const origSteps: string[] = Array.isArray(p.original_steps) ? p.original_steps : []
  const impSteps: string[] = Array.isArray(p.improved_steps) ? p.improved_steps : Array.isArray(p.steps) ? p.steps : []
  const origExp = typeof p.original_expected === 'string' ? p.original_expected : ''
  const impExp = typeof p.improved_expected === 'string' ? p.improved_expected : typeof p.expected === 'string' ? p.expected : ''
  const origObj = typeof p.original_objective === 'string' ? p.original_objective : ''
  const ev = typeof p.evidence === 'string' ? p.evidence : ''
  const impact = typeof p.approval_impact === 'string' && p.approval_impact && p.approval_impact !== 'none' ? p.approval_impact : ''

  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-2">
        <Badge className="text-[10px]">{s.kind}</Badge>
        {p.severity && (
          <Badge className="text-[10px] uppercase">
            {String(p.severity)}
          </Badge>
        )}
        {(p.case_id || s.target_ref) && (
          <span className="font-mono font-semibold text-navy-950 dark:text-white">
            {p.case_id || `${s.target_type}: ${s.target_ref}`}
          </span>
        )}
        {impact && (
          <Badge className="text-[10px] bg-amber-100 text-amber-800 dark:bg-amber-950/50 dark:text-amber-200">
            Approval impact: {impact.replace(/_/g, ' ')}
          </Badge>
        )}
        <Badge className="text-[10px] ml-auto">{s.status}</Badge>
      </div>
      {origObj && (
        <div className="text-[11px] text-muted">
          <span className="font-semibold">Objective:</span> {origObj}
        </div>
      )}
      {s.summary && <div className="text-navy-950 dark:text-slate-100">{s.summary}</div>}
      {(origSteps.length > 0 || impSteps.length > 0) && (
        <div className="grid sm:grid-cols-2 gap-2 pt-1">
          {origSteps.length > 0 && (
            <div className="rounded border border-border bg-slate-50/70 dark:bg-slate-900/50 p-2">
              <div className="font-semibold text-[11px] text-muted mb-1">Original Steps</div>
              <ul className="space-y-0.5 text-[11px] list-disc pl-4">
                {origSteps.slice(0, 12).map((st, idx) => (
                  <li key={idx}>{st}</li>
                ))}
              </ul>
            </div>
          )}
          {impSteps.length > 0 && (
            <div className="rounded border border-emerald-300/60 dark:border-emerald-800/60 bg-emerald-50/40 dark:bg-emerald-950/20 p-2">
              <div className="font-semibold text-[11px] text-emerald-800 dark:text-emerald-200 mb-1">
                {s.kind === 'gap_case' ? 'Proposed Steps' : 'Improved Steps'}
              </div>
              <ul className="space-y-0.5 text-[11px] list-disc pl-4">
                {impSteps.slice(0, 12).map((st, idx) => (
                  <li key={idx}>{st}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
      {(origExp || impExp) && (
        <div className="grid sm:grid-cols-2 gap-2">
          {origExp && (
            <div className="rounded border border-border bg-slate-50/70 dark:bg-slate-900/50 p-2">
              <div className="font-semibold text-[11px] text-muted mb-0.5">Original Expected</div>
              <div className="text-[11px]">{origExp}</div>
            </div>
          )}
          {impExp && (
            <div className="rounded border border-emerald-300/60 dark:border-emerald-800/60 bg-emerald-50/40 dark:bg-emerald-950/20 p-2">
              <div className="font-semibold text-[11px] text-emerald-800 dark:text-emerald-200 mb-0.5">
                {s.kind === 'gap_case' ? 'Proposed Expected Result' : 'Improved Expected Result'}
              </div>
              <div className="text-[11px]">{impExp}</div>
            </div>
          )}
        </div>
      )}
      {s.reasoning && <div className="text-muted">Recommendation: {s.reasoning}</div>}
      {ev && <div className="text-[11px] text-muted">Supporting evidence: {ev}</div>}
    </div>
  )
}

export function AiResultDialog({
  result,
  onClose,
  onChanged,
  onRetry,
}: {
  result: AiActionResult
  onClose: () => void
  onChanged?: () => void
  onRetry?: () => void
}) {
  const [items, setItems] = useState<AiModuleSuggestion[]>(result.suggestions)
  const [editing, setEditing] = useState<number | null>(null)
  const [draft, setDraft] = useState('')
  const [msg, setMsg] = useState<{ tone: 'success' | 'error'; text: string } | null>(null)
  const ai = result.ai
  const det = result.deterministic || {}
  const detFindings: Record<string, any>[] = Array.isArray(det.findings) ? det.findings : []
  const priorDecided = result.previously_decided_suggestions || []
  const casesAnalyzed = result.cases_analyzed ?? (typeof det.cases === 'number' ? det.cases : null)
  const isAiFailure = Boolean(ai && !['ok', 'cached'].includes(ai.status))
  const noIssues =
    result.no_issues_message ||
    (!isAiFailure &&
    detFindings.length === 0 &&
    items.length === 0 &&
    priorDecided.length === 0 &&
    !result.explanation &&
    !result.diff
      ? 'No issues found. The selected test cases comply with the current portal rules.'
      : null)

  const decide = async (s: AiModuleSuggestion, act: 'accept' | 'edit' | 'reject') => {
    try {
      let payload: Record<string, unknown> | undefined
      if (act === 'edit') payload = JSON.parse(draft)
      const res = await api.aiDecideModuleSuggestion(s.id, { action: act, payload })
      setItems((prev) => prev.map((x) => (x.id === s.id ? res.suggestion : x)))
      setEditing(null)
      const affected = res.affected_records.map((a) => `${a.change} ${a.case_id ?? ''}`).join(', ')
      setMsg({ tone: 'success', text: `Suggestion ${res.suggestion.status}${affected ? ` — ${affected}` : ' (recorded; no records modified)'}` })
      onChanged?.()
    } catch (e) {
      setMsg({ tone: 'error', text: errText(e) })
    }
  }
  return (
    <div className="fixed inset-0 z-50 bg-black/40 flex items-start justify-center p-6 overflow-y-auto" role="dialog" aria-label="AI result">
      <div className="w-full max-w-3xl rounded-xl bg-surface border border-border shadow-xl">
        <div className="flex items-center justify-between border-b border-border px-5 py-3">
          <div className="space-y-0.5">
            <div className="font-semibold text-sm flex items-center gap-2">
              <span>{result.operation || result.label}</span>
              {casesAnalyzed != null && (
                <Badge className="text-[10px]">{casesAnalyzed} case(s) analyzed</Badge>
              )}
            </div>
            <div className="text-xs text-muted">
              Resolved by <strong>{result.resolved_by}</strong>
              {result.provider && (
                <>
                  {' '}
                  · provider <strong>{result.provider}</strong> · model <strong>{result.model}</strong>
                  {ai?.duration_ms != null && ` · ${(ai.duration_ms / 1000).toFixed(1)}s`}
                  {ai?.status === 'cached'
                    ? ' · cached (0 tokens)'
                    : ai?.usage_reported
                      ? ` · ${ai.tokens_total} tokens (${ai.tokens_in} in / ${ai.tokens_out} out)`
                      : ' · tokens not reported'}
                  {ai?.cost_cents != null ? ` · cost $${(ai.cost_cents / 100).toFixed(4)}` : ' · cost not reported'}
                </>
              )}
            </div>
          </div>
          <Button size="sm" variant="ghost" onClick={onClose} aria-label="Close">
            <X className="h-4 w-4" />
          </Button>
        </div>
        <div className="p-5 space-y-3 text-xs">
          {msg && <AlertBanner tone={msg.tone} message={msg.text} />}
          {!result.availability.available && <AlertBanner tone="warning" message={result.availability.reason || 'AI unavailable'} />}
          {isAiFailure && ai && (
            <AlertBanner
              tone="warning"
              title={`AI ${ai.status}`}
              message={ai.message || 'No AI output — manual QA required.'}
              action={
                onRetry ? (
                  <Button size="sm" variant="secondary" onClick={onRetry}>
                    Retry
                  </Button>
                ) : undefined
              }
            />
          )}
          {noIssues && <AlertBanner tone="success" message={noIssues} />}
          {result.ai_summary && (
            <div className="rounded-lg border border-border bg-slate-50/60 dark:bg-slate-900/50 p-3 space-y-1">
              <div className="font-semibold">Summary</div>
              <p>{result.ai_summary}</p>
            </div>
          )}
          {detFindings.length > 0 && (
            <div className="rounded-lg border border-border p-3 space-y-1.5">
              <div className="font-semibold">Deterministic findings ({detFindings.length})</div>
              <ul className="space-y-1 max-h-48 overflow-y-auto">
                {detFindings.slice(0, 30).map((f, idx) => (
                  <li key={idx} className="flex flex-wrap items-start gap-1.5">
                    <Badge className="text-[10px]">{f.issue_type || 'finding'}</Badge>
                    {f.case_id && <span className="font-mono font-semibold">{f.case_id}</span>}
                    {f.screen && <span className="text-muted">[{f.screen}]</span>}
                    <span>{f.description}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <details>
            <summary className="cursor-pointer font-semibold">Deterministic evidence (priority 1–4)</summary>
            <pre className="mt-2 max-h-56 overflow-auto rounded bg-slate-50 dark:bg-slate-900 p-2 whitespace-pre-wrap">
              {JSON.stringify(det, null, 2)}
            </pre>
          </details>
          {result.diff?.counts && (
            <div className="rounded-lg border border-border p-3" data-testid="ai-dfd-diff">
              <div className="font-semibold mb-1">AI vs reference DFD edges</div>
              {Object.entries(result.diff.counts)
                .map(([k, n]) => `${k.replace(/_/g, ' ')}: ${n}`)
                .join(' · ')}
            </div>
          )}
          <div className="text-muted">Priority trace: {result.priority_trace.map((t) => `${t.layer}=${t.result}`).join(' → ')}</div>
          {result.explanation && (
            <div className="rounded-lg border border-border p-3 space-y-1">
              <div className="font-semibold">Explanation</div>
              <p>{result.explanation.explanation}</p>
              {(result.explanation.suggested_resolution || []).map((s: string, i: number) => (
                <div key={i}>• {s}</div>
              ))}
            </div>
          )}
          {items.length > 0 && <div className="font-semibold">Actionable suggestions ({items.length})</div>}
          {items.map((s) => (
            <div key={s.id} className="rounded-lg border border-border p-3 space-y-2">
              <SuggestionStructuredBody s={s} />
              {editing === s.id ? (
                <div className="space-y-1.5">
                  <textarea
                    className="w-full h-40 font-mono rounded border border-border bg-surface p-2"
                    value={draft}
                    onChange={(e) => setDraft(e.target.value)}
                    aria-label="Edit suggestion JSON"
                  />
                  <div className="flex gap-2">
                    <Button size="sm" onClick={() => decide(s, 'edit')}>
                      Save edit &amp; accept
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => setEditing(null)}>
                      Cancel
                    </Button>
                  </div>
                </div>
              ) : (
                s.status === 'pending' && (
                  <div className="flex gap-2">
                    <Button size="sm" onClick={() => decide(s, 'accept')}>
                      Accept
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => {
                        setEditing(s.id)
                        setDraft(JSON.stringify(s.payload, null, 2))
                      }}
                    >
                      Edit
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => decide(s, 'reject')}>
                      Reject
                    </Button>
                  </div>
                )
              )}
            </div>
          ))}
          {priorDecided.length > 0 && (
            <details open={items.length === 0}>
              <summary className="cursor-pointer font-semibold text-muted">
                Previously reviewed suggestions ({priorDecided.length})
              </summary>
              <div className="mt-2 space-y-2 max-h-56 overflow-y-auto">
                {priorDecided.slice(0, 20).map((s) => (
                  <div key={s.id} className="rounded-lg border border-border p-2.5">
                    <SuggestionStructuredBody s={s} />
                  </div>
                ))}
              </div>
            </details>
          )}
          <p className="text-[11px] text-muted">
            AI suggestions are not approved requirements. Accepting a missing test case creates a new draft (new ID) that still
            passes NAV-PATH-001 and approval gates; accepted test improvements normalize via UI-LOC-001/NAV-PATH-001 before saving. Locators are never changed by AI.
          </p>
        </div>
      </div>
    </div>
  )
}
