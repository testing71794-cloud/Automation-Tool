import { useCallback, useEffect, useState } from 'react'
import { Bot, KeyRound, PlugZap, RefreshCw, Trash2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { AlertBanner, SectionCard } from '@/components/ui/card'
import { api, type AiConfig, type AiModel, type AiRequestRow } from '@/lib/api'

const errText = (e: unknown) => (e instanceof Error ? e.message : String(e))
const fmt = (v: number | null | undefined) => (v === null || v === undefined ? '—' : v.toLocaleString())

export function AiConfigurationPanel({ isAdmin }: { isAdmin: boolean }) {
  const [cfg, setCfg] = useState<AiConfig | null>(null)
  const [models, setModels] = useState<AiModel[]>([])
  const [modelsSource, setModelsSource] = useState('')
  const [usage, setUsage] = useState<any>(null)
  const [history, setHistory] = useState<AiRequestRow[]>([])
  const [cursorKey, setCursorKey] = useState('')
  const [geminiKey, setGeminiKey] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [msg, setMsg] = useState<{ tone: 'success' | 'error' | 'info'; text: string } | null>(null)

  const load = useCallback(async () => {
    try {
      const c = await api.aiConfig()
      setCfg(c)
      const [u, h] = await Promise.all([api.aiUsage('all').catch(() => null), api.aiRequests(30).catch(() => ({ items: [] }))])
      setUsage(u)
      setHistory(h.items)
      if (isAdmin) {
        const m = await api.aiModels().catch(() => null)
        if (m) {
          setModels(m.models)
          setModelsSource(m.message ? `${m.source} — ${m.message}` : m.source)
        }
      }
    } catch (e) {
      setMsg({ tone: 'error', text: errText(e) })
    }
  }, [isAdmin])

  useEffect(() => {
    load()
  }, [load])

  const run = async (label: string, fn: () => Promise<unknown>, success?: string) => {
    setBusy(label)
    setMsg(null)
    try {
      const res: any = await fn()
      if (res && typeof res === 'object' && 'ok' in res) {
        setMsg({ tone: res.ok ? 'success' : 'error', text: res.message })
      } else if (success) {
        setMsg({ tone: 'success', text: success })
      }
      await load()
    } catch (e) {
      setMsg({ tone: 'error', text: errText(e) })
    } finally {
      setBusy(null)
    }
  }

  if (!cfg) return <div className="text-sm text-muted">Loading AI configuration…</div>
  const modelOptions = models.length ? models : [{ id: 'auto', display_name: 'Auto — Best Available Model' }]
  if (!modelOptions.some((m) => m.id === cfg.cursor_model)) modelOptions.push({ id: cfg.cursor_model, display_name: cfg.cursor_model })

  return (
    <div className="space-y-4" data-testid="ai-configuration">
      {msg && <AlertBanner tone={msg.tone} message={msg.text} />}
      {!isAdmin && (
        <AlertBanner tone="info" message="AI credentials, model and module toggles can only be changed by an Administrator." />
      )}
      <div className="grid lg:grid-cols-2 gap-4">
        <SectionCard
          title="Cursor AI (primary provider)"
          subtitle="Cursor SDK local agent — isolated, text-only (no tools, no repository, no shell)"
          actions={
            <Badge className={cfg.cursor.configured ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-800'}>
              {cfg.cursor.configured ? `Configured (${cfg.cursor.key_masked})` : 'Not configured'}
            </Badge>
          }
        >
          <div className="space-y-3 text-xs">
            <div className="flex justify-between">
              <span className="text-muted">Key source</span>
              <span className="font-mono">{cfg.cursor.key_source}</span>
            </div>
            <div className="flex justify-between">
              <span className="text-muted">cursor-sdk installed</span>
              <span>{cfg.cursor_sdk_installed ? 'Yes' : 'No — pip install cursor-sdk'}</span>
            </div>
            {isAdmin && (
              <>
                <div className="flex gap-2">
                  <Input
                    type="password"
                    autoComplete="off"
                    placeholder="Paste Cursor API key (crsr_… / service account key)"
                    value={cursorKey}
                    onChange={(e) => setCursorKey(e.target.value)}
                    aria-label="Cursor API key"
                  />
                  <Button
                    size="sm"
                    disabled={!cursorKey.trim() || !!busy}
                    onClick={() =>
                      run('save-cursor', async () => {
                        await api.aiSaveKey('cursor', cursorKey.trim())
                        setCursorKey('')
                      }, 'Cursor API key saved (encrypted, masked).')
                    }
                  >
                    <KeyRound className="h-3.5 w-3.5" /> Save
                  </Button>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Button size="sm" variant="secondary" disabled={!!busy} onClick={() => run('test', () => api.aiTestConnection('cursor'))}>
                    <PlugZap className="h-3.5 w-3.5" /> {busy === 'test' ? 'Testing…' : 'Test Connection'}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={!cfg.cursor.configured || cfg.cursor.key_source !== 'portal_settings' || !!busy}
                    onClick={() => run('clear-cursor', () => api.aiClearKey('cursor'), 'Cursor API key cleared.')}
                  >
                    <Trash2 className="h-3.5 w-3.5" /> Clear
                  </Button>
                </div>
                <label className="block space-y-1">
                  <span className="text-muted">Model ({modelsSource || 'documented default'})</span>
                  <select
                    className="w-full rounded-md border border-border bg-surface px-2 py-1.5"
                    value={cfg.cursor_model}
                    disabled={!!busy}
                    onChange={(e) => run('model', () => api.aiUpdateConfig({ cursor_model: e.target.value }), 'Model updated.')}
                  >
                    {modelOptions.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.display_name || m.id}
                      </option>
                    ))}
                  </select>
                </label>
              </>
            )}
            {!isAdmin && (
              <div className="flex justify-between">
                <span className="text-muted">Model</span>
                <span className="font-mono">{cfg.cursor_model}</span>
              </div>
            )}
            <p className="text-muted leading-relaxed">
              Test Connection checks the key identity and model catalog only — no agent run, no model tokens. Images are supported;
              PDFs are not (they use the Gemini fallback when enabled).
            </p>
          </div>
        </SectionCard>

        <SectionCard
          title="Gemini (optional fallback)"
          subtitle="Used only when Cursor is unavailable/out of quota and the fallback is enabled"
          actions={
            <Badge className={cfg.gemini.configured ? 'bg-emerald-100 text-emerald-800' : 'bg-slate-100 text-slate-700'}>
              {cfg.gemini.configured ? `Configured (${cfg.gemini.key_masked})` : 'Not configured'}
            </Badge>
          }
        >
          <div className="space-y-3 text-xs">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={cfg.gemini_fallback_enabled}
                disabled={!isAdmin || !!busy}
                onChange={(e) => run('fallback', () => api.aiUpdateConfig({ gemini_fallback_enabled: e.target.checked }), 'Fallback setting saved.')}
              />
              Enable Gemini fallback
            </label>
            {isAdmin && (
              <div className="flex gap-2">
                <Input
                  type="password"
                  autoComplete="off"
                  placeholder="Paste Gemini API key"
                  value={geminiKey}
                  onChange={(e) => setGeminiKey(e.target.value)}
                  aria-label="Gemini API key"
                />
                <Button
                  size="sm"
                  disabled={!geminiKey.trim() || !!busy}
                  onClick={() =>
                    run('save-gemini', async () => {
                      await api.aiSaveKey('gemini', geminiKey.trim())
                      setGeminiKey('')
                    }, 'Gemini API key saved (encrypted, masked).')
                  }
                >
                  Save
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={!cfg.gemini.configured || cfg.gemini.key_source !== 'portal_settings' || !!busy}
                  onClick={() => run('clear-gemini', () => api.aiClearKey('gemini'), 'Gemini API key cleared.')}
                >
                  Clear
                </Button>
              </div>
            )}
            <div className="flex justify-between">
              <span className="text-muted">Key source / model</span>
              <span className="font-mono">
                {cfg.gemini.key_source} / {cfg.gemini.model}
              </span>
            </div>
          </div>
        </SectionCard>
      </div>

      <div className="grid lg:grid-cols-2 gap-4">
        <SectionCard title="Module-wise AI" subtitle="Disable AI per module; buttons are hidden/disabled with a reason">
          <div className="space-y-2 text-xs">
            <label className="flex items-center gap-2 font-semibold">
              <input
                type="checkbox"
                checked={cfg.ai_enabled}
                disabled={!isAdmin || !!busy}
                onChange={(e) => run('enabled', () => api.aiUpdateConfig({ ai_enabled: e.target.checked }), 'AI master switch saved.')}
              />
              AI enabled (master switch)
            </label>
            {Object.entries(cfg.module_labels).map(([key, label]) => (
              <label key={key} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={cfg.modules[key] ?? true}
                  disabled={!isAdmin || !!busy}
                  onChange={(e) => run(`m-${key}`, () => api.aiUpdateConfig({ modules: { [key]: e.target.checked } }), `${label}: saved.`)}
                />
                {label}
              </label>
            ))}
          </div>
        </SectionCard>
        <SectionCard title="Processing priority" subtitle="Enforced by one shared helper at every AI call site">
          <ol className="space-y-1 text-xs list-decimal pl-4">
            {cfg.processing_priority.map((p) => (
              <li key={p.rank}>{p.label}</li>
            ))}
          </ol>
          <p className="text-[11px] text-muted mt-2">
            AI output is always a suggestion with evidence that needs QA approval. AI never creates/replaces locators or modifies
            approved cases, navigation or execution results.
          </p>
        </SectionCard>
      </div>

      <SectionCard
        title="Usage & request history"
        subtitle="Tokens/cost shown only when the provider reported them (never estimated)"
        actions={
          <Button size="sm" variant="ghost" onClick={load}>
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </Button>
        }
      >
        <div className="space-y-3 text-xs">
          <div className="grid sm:grid-cols-3 gap-2">
            {(usage?.by_model ?? []).length === 0 && <div className="text-muted">No AI requests recorded yet.</div>}
            {(usage?.by_model ?? []).map((r: any) => (
              <div key={`${r.provider}-${r.model}`} className="rounded-lg border border-border p-2.5">
                <div className="font-semibold flex items-center gap-1.5">
                  <Bot className="h-3.5 w-3.5" /> {r.provider || '—'} · {r.model || '—'}
                </div>
                <div className="text-muted">
                  {r.requests} requests · tokens {fmt(r.tokens_total)} · cost {r.cost_cents == null ? '—' : `$${(r.cost_cents / 100).toFixed(4)}`}
                </div>
              </div>
            ))}
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left">
              <thead className="text-muted">
                <tr>
                  <th className="py-1 pr-2">#</th>
                  <th className="pr-2">Module / task</th>
                  <th className="pr-2">Provider · model</th>
                  <th className="pr-2">Status</th>
                  <th className="pr-2">Time</th>
                  <th className="pr-2">Tokens (in/out)</th>
                  <th className="pr-2">Cost</th>
                  <th>Diagnostics</th>
                </tr>
              </thead>
              <tbody>
                {history.map((h) => (
                  <tr key={h.id} className="border-t border-border/60 align-top">
                    <td className="py-1 pr-2 font-mono">{h.id}</td>
                    <td className="pr-2">
                      {h.module} / {h.task}
                    </td>
                    <td className="pr-2">
                      {h.provider || '—'} · {h.model || '—'}
                    </td>
                    <td className="pr-2">
                      <Badge className="text-[10px]">{h.cache_hit ? 'cached' : h.status}</Badge>
                    </td>
                    <td className="pr-2 tabular-nums">{h.duration_ms != null ? `${(h.duration_ms / 1000).toFixed(1)}s` : '—'}</td>
                    <td className="pr-2 tabular-nums">
                      {h.usage_reported ? `${fmt(h.tokens_total)} (${fmt(h.tokens_in)}/${fmt(h.tokens_out)})` : h.cache_hit ? '0 (cached)' : 'not reported'}
                    </td>
                    <td className="pr-2 tabular-nums">{h.cost_cents != null ? `$${(h.cost_cents / 100).toFixed(4)}` : 'not reported'}</td>
                    <td className="text-muted break-words max-w-xs">
                      {h.error_message || (h.fallback_trail.length ? h.fallback_trail.map((t) => `${t.provider}:${t.model ?? ''}=${t.result}`).join(' → ') : '')}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </SectionCard>
    </div>
  )
}
