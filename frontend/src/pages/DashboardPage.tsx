import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Cell, Pie, PieChart, ResponsiveContainer, Tooltip, LineChart, Line, XAxis, YAxis, CartesianGrid, Legend } from 'recharts'
import { api, type DashboardStats, type PlatformReadiness } from '@/lib/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { cn, statusBadge } from '@/lib/utils'

const COLORS = ['#0a7a3e', '#b42318', '#b54708', '#667085', '#2f6fed']

type PipelineStep = {
  key: string
  label: string
  to: string
  active: boolean
  detail: string
  ratioLabel?: string
}

function ratioText(num: number, den: number, label: string) {
  if (!den) return `0 ${label}`
  const pct = ((num / den) * 100).toFixed(1)
  return `${num}/${den} (${pct}%)`
}

const READINESS_GATE_LABELS: Record<string, string> = {
  figma_snapshot: 'Figma snapshot',
  nav_graph: 'Nav graph',
  test_cases: 'Test cases',
  locators_verified: 'Locators verified',
  scripts_ready: 'Scripts ready',
  execution_allowed: 'Execution allowed',
}

function readinessBadgeClass(status: string) {
  if (status === 'ready') return 'bg-emerald-100 text-emerald-900 dark:bg-emerald-950 dark:text-emerald-200'
  if (status === 'blocked') return 'bg-red-100 text-red-900 dark:bg-red-950 dark:text-red-200'
  return 'bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-200'
}

export function DashboardPage() {
  const [data, setData] = useState<DashboardStats | null>(null)
  const [readiness, setReadiness] = useState<PlatformReadiness | null>(null)
  const [pipeline, setPipeline] = useState<PipelineStep[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const navigate = useNavigate()

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const [dash, ready] = await Promise.all([api.dashboard(), api.readiness().catch(() => null)])
        if (cancelled) return
        setData(dash)
        setReadiness(ready)

        const total = dash.total_cases ?? dash.total ?? 0
        const eligible = dash.automation_eligible ?? total
        const scripts = dash.scripts_generated ?? dash.automated ?? 0
        const syntaxOk = dash.scripts_syntax_valid ?? 0
        const withLoc = dash.cases_with_locators ?? 0
        const verifiedLoc = dash.locators_verified_cases ?? 0
        const screens = dash.figma_screens ?? 0
        const elements = dash.figma_elements ?? 0
        const flows = dash.nav_flows ?? 0
        const last = dash.last_run
        const lastDen =
          (last?.passed || 0) +
          (last?.failed || 0) +
          (last?.blocked || 0) +
          (last?.skipped || 0) +
          (last?.infra || 0)

        const steps: PipelineStep[] = [
          {
            key: 'figma',
            label: 'Figma',
            to: '/figma-flow',
            active: screens > 0,
            detail: screens > 0 ? `${screens} screens · ${elements} els` : 'no screens',
            ratioLabel: screens > 0 ? `${elements} elements` : undefined,
          },
          {
            key: 'flow',
            label: 'Flow',
            to: '/figma-flow',
            active: flows > 0,
            detail: flows > 0 ? `${flows} nav flows` : 'no flows',
          },
          {
            key: 'cases',
            label: 'Cases',
            to: '/test-cases',
            active: total > 0,
            detail: `${total} total · ${eligible} eligible`,
            ratioLabel: ratioText(eligible, total || 1, 'eligible'),
          },
          {
            key: 'locators',
            label: 'Locators',
            to: '/locators',
            active: withLoc > 0,
            detail: withLoc > 0
              ? `${ratioText(withLoc, total, 'mapped')} · ${verifiedLoc} verified`
              : 'none mapped',
            ratioLabel: `verified ${ratioText(verifiedLoc, total, 'of cases')}`,
          },
          {
            key: 'scripts',
            label: 'Scripts',
            to: '/scripts',
            active: scripts > 0,
            detail: `${ratioText(scripts, eligible || total || 1, 'generated')} · ${syntaxOk} syntax-ok`,
            ratioLabel: 'generated ÷ eligible — not runtime-verified',
          },
          {
            key: 'execution',
            label: 'Execution',
            to: '/execution',
            active: Boolean(last?.run_id) || (dash.recent_executions?.length || 0) > 0,
            detail: last?.run_id
              ? `last P${last.passed}/F${last.failed}/B${last.blocked}/S${last.skipped}/I${last.infra}`
              : 'no runs',
            ratioLabel: last?.run_id && lastDen
              ? `pass ${ratioText(last.passed, lastDen, 'last run')}`
              : undefined,
          },
          {
            key: 'reports',
            label: 'Reports',
            to: '/reports',
            active: (dash.recent_executions?.length || 0) > 0,
            detail:
              (dash.recent_executions?.length || 0) > 0
                ? `${dash.recent_executions.length} recent runs`
                : 'waiting on runs',
          },
        ]
        setPipeline(steps)
      } catch (e: any) {
        if (!cancelled) setError(String(e.message || e))
      }
    })()
    return () => {
      cancelled = true
    }
  }, [])

  if (error) return <div className="text-fail">{error}</div>
  if (!data) return <div className="text-muted">Loading dashboard…</div>

  const total = data.total_cases ?? data.total
  const eligible = data.automation_eligible ?? total
  const last = data.last_run || {
    passed: 0,
    failed: 0,
    blocked: 0,
    skipped: 0,
    infra: 0,
    total: 0,
  }

  const donut = [
    { name: 'Passed', value: data.passed },
    { name: 'Failed', value: data.failed },
    { name: 'Blocked', value: data.blocked },
    { name: 'Skipped', value: data.skipped },
    { name: 'Pending', value: data.pending },
  ]

  const cards = [
    { label: 'Total cases', value: total, hint: 'all suite cases', filter: {} },
    {
      label: 'Eligible',
      value: eligible,
      hint: 'non-manual tags',
      filter: {},
    },
    {
      label: 'Scripts',
      value: data.scripts_generated ?? data.automated,
      hint: `of ${eligible} eligible`,
      filter: { has_script: true },
    },
    {
      label: 'Syntax OK',
      value: data.scripts_syntax_valid ?? 0,
      hint: `of ${data.scripts_generated ?? 0} generated`,
      filter: { has_script: true },
    },
    {
      label: 'With locators',
      value: data.cases_with_locators ?? 0,
      hint: `of ${total} cases`,
      filter: {},
    },
    {
      label: 'Locators verified',
      value: data.locators_verified_cases ?? 0,
      hint: `of ${total} cases`,
      filter: {},
    },
    {
      label: 'Last run P/F',
      value: `${last.passed}/${last.failed}`,
      hint: last.run_id ? `B${last.blocked} S${last.skipped} I${last.infra}` : 'no run',
      filter: {},
      navigateTo: last.run_id ? `/reports?run=${last.run_id}` : '/reports',
    },
  ]

  const metricTiles = [
    {
      title: 'Script generation',
      value: `${data.ratios?.script_generation_pct ?? data.coverage_pct}%`,
      sub: `${data.scripts_generated ?? 0} ÷ ${eligible} eligible`,
      note: 'Not runtime-verified',
    },
    {
      title: 'Locators verified',
      value: `${data.ratios?.locators_verified_pct ?? 0}%`,
      sub: `${data.locators_verified_cases ?? 0} ÷ ${total} cases`,
      note: '≠ has_script',
    },
    {
      title: 'Suite pass rate',
      value: `${data.ratios?.suite_pass_rate_pct ?? data.pass_rate_pct}%`,
      sub: `${data.passed} passed ÷ executed (excl. pending)`,
      note: 'Cumulative platform status',
    },
    {
      title: 'Last run pass',
      value: `${data.ratios?.last_run_pass_pct ?? 0}%`,
      sub: last.run_id
        ? `${last.passed} ÷ P+F+B+S+I on ${last.run_id}`
        : 'No executions yet',
      note: 'This run only',
    },
  ]

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="font-display text-xl font-bold">Dashboard</h1>
          <p className="text-sm text-muted">
            Figures for <span className="font-semibold">{data.project_name}</span>
            {' · '}
            Figma {data.figma_screens ?? 0} screens / {data.figma_elements ?? 0} elements / {data.nav_flows ?? 0} flows
            {data.last_updated ? (
              <>
                {' · '}
                Updated{' '}
                {new Date(data.last_updated).toLocaleString(undefined, {
                  dateStyle: 'medium',
                  timeStyle: 'short',
                })}
              </>
            ) : null}
          </p>
        </div>
        <Button onClick={() => navigate('/figma-flow')}>Run End-to-End Pipeline</Button>
      </div>

      {readiness && (
        <div className="rounded-xl border border-border bg-surface px-4 py-3">
          <div className="flex flex-wrap items-baseline justify-between gap-2 mb-2.5">
            <div className="font-display text-sm font-semibold">Platform readiness</div>
            <Badge className={cn('text-[11px] font-semibold capitalize', readinessBadgeClass(readiness.overall_status))}>
              {readiness.overall_status}
            </Badge>
          </div>
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {Object.entries(readiness.gates).map(([key, gate]) => (
              <div key={key} className="rounded-md border border-border/80 bg-slate-50/60 px-3 py-2 dark:bg-slate-900/30">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-medium">{READINESS_GATE_LABELS[key] ?? key}</span>
                  <span className={cn('rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase', readinessBadgeClass(gate.status))}>
                    {gate.status}
                  </span>
                </div>
                {gate.reasons[0] ? (
                  <p className="mt-1 text-[10px] leading-snug text-muted line-clamp-2" title={gate.reasons.join(' ')}>
                    {gate.reasons[0]}
                  </p>
                ) : null}
              </div>
            ))}
          </div>
          <p className="mt-2 text-[10px] text-muted">From GET /api/readiness — deterministic SQLite evidence only.</p>
        </div>
      )}

      {pipeline && (
        <div className="rounded-xl border border-border bg-surface px-4 py-3">
          <div className="flex flex-wrap items-baseline justify-between gap-2 mb-2.5">
            <div className="font-display text-sm font-semibold">Pipeline</div>
            <div className="text-xs text-muted">
              Presence + labeled ratios — not a single coverage %.{' '}
              {pipeline.filter((s) => s.active).length}/{pipeline.length} stages have data
            </div>
          </div>
          <div className="flex items-center gap-1 overflow-x-auto pb-0.5">
            {pipeline.map((step, idx) => (
              <div key={step.key} className="flex items-center gap-1 min-w-0">
                <button
                  type="button"
                  onClick={() => navigate(step.to)}
                  title={[step.detail, step.ratioLabel].filter(Boolean).join(' · ')}
                  className={cn(
                    'rounded-md border px-2.5 py-1.5 text-left transition hover:border-accent/50',
                    step.active
                      ? 'border-accent/35 bg-accent/5 text-navy-900 dark:text-white'
                      : 'border-border bg-slate-50/80 text-muted dark:bg-slate-900/40',
                  )}
                >
                  <div className="text-[11px] font-semibold leading-tight whitespace-nowrap">{step.label}</div>
                  <div className="text-[10px] leading-tight whitespace-nowrap opacity-80">{step.detail}</div>
                </button>
                {idx < pipeline.length - 1 && (
                  <div
                    className={cn(
                      'h-px w-3 shrink-0',
                      step.active && pipeline[idx + 1]?.active ? 'bg-accent/50' : 'bg-border',
                    )}
                    aria-hidden
                  />
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="grid grid-cols-2 md:grid-cols-4 xl:grid-cols-7 gap-3">
        {cards.map((card) => (
          <button
            key={card.label}
            onClick={() =>
              navigate(
                (card as { navigateTo?: string }).navigateTo ||
                  `/test-cases?${new URLSearchParams(card.filter as Record<string, string>).toString()}`,
              )
            }
            className="rounded-xl border border-border bg-surface p-4 text-left hover:border-accent/40 hover:shadow-sm transition"
          >
            <div className="text-xs uppercase tracking-wide text-muted">{card.label}</div>
            <div className="mt-2 font-display text-2xl font-bold text-navy-900 dark:text-white">{card.value}</div>
            <div className="mt-1 text-[11px] text-muted">{card.hint}</div>
          </button>
        ))}
      </div>

      <div className="grid lg:grid-cols-4 gap-4">
        {metricTiles.map((tile) => (
          <div key={tile.title} className="rounded-xl border border-border bg-surface p-5">
            <div className="font-display font-semibold mb-1">{tile.title}</div>
            <div className="text-3xl font-bold text-navy-900 dark:text-white">{tile.value}</div>
            <div className="mt-2 text-xs text-muted">{tile.sub}</div>
            <div className="mt-1 text-[11px] text-accent">{tile.note}</div>
          </div>
        ))}
      </div>

      {(data.meta?.warnings?.length || 0) > 0 && (
        <div className="rounded-lg border border-border bg-slate-50/80 dark:bg-slate-900/40 px-3 py-2 text-xs text-muted">
          {data.meta!.warnings!.join(' · ')}
        </div>
      )}

      <div className="grid lg:grid-cols-3 gap-4">
        <div className="rounded-xl border border-border bg-surface p-5">
          <div className="font-display font-semibold mb-1">Last run breakdown</div>
          <div className="text-sm text-muted mb-4">
            {last.run_id ? (
              <>
                Run <span className="font-semibold text-navy-900 dark:text-white">{last.run_id}</span>
                {last.status ? ` · ${last.status}` : ''}
              </>
            ) : (
              'No executions yet for this project'
            )}
          </div>
          <div className="grid grid-cols-5 gap-2 text-center">
            {[
              { k: 'P', v: last.passed, c: 'text-pass' },
              { k: 'F', v: last.failed, c: 'text-fail' },
              { k: 'B', v: last.blocked, c: 'text-blocked' },
              { k: 'S', v: last.skipped, c: 'text-skipped' },
              { k: 'I', v: last.infra, c: 'text-fail' },
            ].map((x) => (
              <div key={x.k} className="rounded-lg border border-border px-1 py-2">
                <div className="text-[10px] uppercase text-muted">{x.k}</div>
                <div className={cn('text-lg font-bold', x.c)}>{x.v}</div>
              </div>
            ))}
          </div>
          <div className="mt-3 text-[11px] text-muted">
            Suite-wide status still shown in Result Mix — not equal to last-run counts.
          </div>
        </div>

        <div className="rounded-xl border border-border bg-surface p-5">
          <div className="font-display font-semibold mb-3">Result Mix (suite status)</div>
          <div className="h-48">
            <ResponsiveContainer width="100%" height="100%">
              <PieChart>
                <Pie data={donut} dataKey="value" nameKey="name" innerRadius={45} outerRadius={70} paddingAngle={2}>
                  {donut.map((_, idx) => (
                    <Cell key={idx} fill={COLORS[idx % COLORS.length]} />
                  ))}
                </Pie>
                <Tooltip />
              </PieChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className="rounded-xl border border-border bg-surface p-5">
          <div className="font-display font-semibold mb-3">Connected Devices</div>
          {data.connected_devices.length === 0 ? (
            <div className="text-sm text-muted">No devices detected. Connect a USB Android device or configure an iOS Appium host.</div>
          ) : (
            <div className="space-y-2">
              {data.connected_devices.map((d) => (
                <div key={`${d.platform}-${d.udid}`} className="flex items-center justify-between rounded-lg border border-border px-3 py-2">
                  <div>
                    <div className="text-sm font-semibold">{d.name || d.udid}</div>
                    <div className="text-xs text-muted">{d.platform} · {d.udid} · {d.os_version || 'n/a'}</div>
                  </div>
                  <Badge className={statusBadge(d.status)}>{d.status}</Badge>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      <div className="grid lg:grid-cols-2 gap-4">
        <div className="rounded-xl border border-border bg-surface p-5">
          <div className="font-display font-semibold mb-3">Execution Trends</div>
          <div className="h-56">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={data.trends}>
                <CartesianGrid strokeDasharray="3 3" stroke="#d7e0ec" />
                <XAxis dataKey="run_id" hide />
                <YAxis allowDecimals={false} />
                <Tooltip />
                <Legend />
                <Line type="monotone" dataKey="passed" stroke="#0a7a3e" strokeWidth={2} />
                <Line type="monotone" dataKey="failed" stroke="#b42318" strokeWidth={2} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className="rounded-xl border border-border bg-surface p-5">
          <div className="font-display font-semibold mb-3">Module-wise Results</div>
          <div className="max-h-56 overflow-auto space-y-2">
            {data.module_results.slice(0, 12).map((m) => (
              <button
                key={m.module}
                className="w-full text-left rounded-lg border border-border px-3 py-2 hover:border-accent/40"
                onClick={() => navigate(`/test-cases?module=${encodeURIComponent(m.module)}`)}
              >
                <div className="text-sm font-semibold">{m.module}</div>
                <div className="text-xs text-muted">
                  P {m.counts.passed || 0} · F {m.counts.failed || 0} · B {m.counts.blocked || 0} · Pend {m.counts.pending || 0}
                </div>
              </button>
            ))}
          </div>
        </div>
      </div>

      <div className="rounded-xl border border-border bg-surface p-5">
        <div className="font-display font-semibold mb-3">Recent Executions</div>
        <div className="overflow-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-muted border-b border-border">
                <th className="py-2">Run</th>
                <th>Platform</th>
                <th>Status</th>
                <th>P/F/B/S/I</th>
                <th>Device</th>
              </tr>
            </thead>
            <tbody>
              {data.recent_executions.map((e) => (
                <tr key={e.run_id} className="border-b border-border/70 hover:bg-slate-50/60 dark:hover:bg-slate-900/40 cursor-pointer" onClick={() => navigate(`/reports?run=${e.run_id}`)}>
                  <td className="py-2 font-medium">{e.run_id}</td>
                  <td>{e.platform}</td>
                  <td><Badge className={statusBadge(e.status)}>{e.status}</Badge></td>
                  <td>{e.passed}/{e.failed}/{e.blocked}/{e.skipped ?? 0}/{e.error_infra ?? 0}</td>
                  <td className="text-muted">{e.device_name || e.device_udid || '—'}</td>
                </tr>
              ))}
              {data.recent_executions.length === 0 && (
                <tr><td colSpan={5} className="py-6 text-muted">No executions yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
