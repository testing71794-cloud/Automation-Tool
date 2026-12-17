import { useEffect, useState } from 'react'
import { ClearModuleDataButton } from '@/components/ClearModuleDataButton'
import { DfdNavigationMetricsCard } from '@/components/DfdNavigationMetricsCard'
import { ExecutionDownloadActions } from '@/components/MultiDeviceExecutionPanel'
import { useNavigate } from 'react-router-dom'
import {
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Legend,
} from 'recharts'
import {
  FolderKanban,
  GitBranch,
  ListChecks,
  Crosshair,
  FileCode2,
  Smartphone,
  Activity,
  Database,
  Workflow,
  ArrowRight,
  AlertTriangle,
  CheckCircle2,
  Clock,
  RefreshCw,
} from 'lucide-react'
import { api, type DashboardStats, type PlatformReadiness } from '@/lib/api'
import { useProject } from '@/lib/project'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  AlertBanner,
  KpiCard,
  LoadingSkeleton,
  PageHeader,
  ProgressBar,
  SectionCard,
} from '@/components/ui/card'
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
  figma_snapshot: 'Figma Snapshot',
  nav_graph: 'Navigation Graph',
  test_cases: 'Test Cases',
  locators_verified: 'Design-Time Locators',
  scripts_ready: 'Scripts Ready',
  execution_allowed: 'Execution Preflight',
}

const GATE_ROUTES: Record<string, string> = {
  figma_snapshot: '/figma-flow',
  nav_graph: '/figma-flow',
  test_cases: '/test-cases',
  locators_verified: '/locators',
  scripts_ready: '/scripts',
  execution_allowed: '/execution',
}

function readinessBadgeClass(status: string) {
  if (status === 'ready') return 'bg-emerald-100 text-emerald-900 dark:bg-emerald-950 dark:text-emerald-200'
  if (status === 'blocked') return 'bg-red-100 text-red-900 dark:bg-red-950 dark:text-red-200'
  return 'bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-200'
}

export function DashboardPage() {
  const { project, projects, refresh: refreshProjects } = useProject()
  const [data, setData] = useState<DashboardStats | null>(null)
  const [readiness, setReadiness] = useState<PlatformReadiness | null>(null)
  const [dbHealth, setDbHealth] = useState<Record<string, any> | null>(null)
  const [pipeline, setPipeline] = useState<PipelineStep[] | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const navigate = useNavigate()

  const loadAll = async () => {
    setLoading(true)
    setError(null)
    try {
      const [dash, ready, db] = await Promise.all([
        api.dashboard(),
        api.readiness().catch(() => null),
        api.databaseHealth().catch(() => null),
      ])
      refreshProjects().catch(() => undefined)
      setData(dash)
      setReadiness(ready)
      setDbHealth(db)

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

      setPipeline([
        {
          key: 'figma',
          label: '1. Figma',
          to: '/figma-flow',
          active: screens > 0,
          detail: screens > 0 ? `${screens} screens · ${elements} els` : 'No screens',
        },
        {
          key: 'flow',
          label: '2. Navigation',
          to: '/figma-flow',
          active: flows > 0,
          detail: flows > 0 ? `${flows} nav flows` : 'No flows',
        },
        {
          key: 'cases',
          label: '3. Test Cases',
          to: '/test-cases',
          active: total > 0,
          detail: `${total} total · ${eligible} eligible`,
          ratioLabel: ratioText(eligible, total || 1, 'eligible'),
        },
        {
          key: 'locators',
          label: '4. Locators',
          to: '/locators',
          active: withLoc > 0,
          detail: withLoc > 0 ? `${withLoc}/${total} mapped · ${verifiedLoc} verified` : 'None mapped',
        },
        {
          key: 'scripts',
          label: '5. Scripts',
          to: '/scripts',
          active: scripts > 0,
          detail: `${scripts}/${eligible || total || 0} generated · ${syntaxOk} valid`,
        },
        {
          key: 'execution',
          label: '6. Execution',
          to: '/execution',
          active: Boolean(last?.run_id) || (dash.recent_executions?.length || 0) > 0,
          detail: last?.run_id ? `P${last.passed}/F${last.failed}/B${last.blocked}/S${last.skipped}` : 'No runs',
          ratioLabel: last?.run_id && lastDen ? `Pass ${ratioText(last.passed, lastDen, 'last run')}` : undefined,
        },
        {
          key: 'reports',
          label: '7. Reports',
          to: '/reports',
          active: (dash.recent_executions?.length || 0) > 0,
          detail: (dash.recent_executions?.length || 0) > 0 ? `${dash.recent_executions.length} runs` : 'Ready on run',
        },
      ])
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    loadAll()
  }, [project?.id])

  if (error) {
    return (
      <div className="space-y-4">
        <PageHeader title="Dashboard" subtitle="Executive overview of mobile automation readiness and execution health." />
        <AlertBanner
          tone="error"
          title="Unable to load dashboard"
          message={error}
          action={
            <Button size="sm" variant="secondary" onClick={loadAll}>
              Retry
            </Button>
          }
        />
      </div>
    )
  }

  if (loading || !data) {
    return (
      <div className="space-y-6">
        <PageHeader title="Dashboard" subtitle="Loading live database metrics…" />
        <LoadingSkeleton rows={6} />
      </div>
    )
  }

  const total = data.total_cases ?? data.total
  const deviceInventoryPending = ['checking', 'refreshing'].includes(data.meta?.device_inventory?.status || '')
  const deviceInventoryFailed = data.meta?.device_inventory?.status === 'check_failed'
  const eligible = data.automation_eligible ?? total
  const wf = (data.meta as any)?.workflow_counts || {}
  const activeProjectCount = projects.filter((p) => (p.counts?.archived ?? 0) === 0).length
  const resolvedNav = wf.resolved_nav_edges ?? data.nav_flows ?? 0
  const unresolvedNav = wf.unresolved_nav_connections ?? 0
  const navTotal = resolvedNav + unresolvedNav
  const navCoveragePct = navTotal > 0 ? Math.round((resolvedNav / navTotal) * 100) : 0

  const approvedCases = wf.approved_test_cases ?? 0
  const draftCases = wf.draft_test_cases ?? Math.max(0, total - approvedCases)

  const verifiedLocators = wf.locator_tiers?.runtime_verified ?? data.locators_verified_cases ?? 0
  const mappedLocators = wf.locator_tiers?.mapped ?? 0
  const figmaLocators = wf.locator_tiers?.figma_extracted ?? 0

  const designReadyScripts = wf.script_readiness?.['Design Ready / Pending Runtime Validation'] ?? 0
  const readyScripts =
    (wf.script_readiness?.['Ready for Execution'] ?? 0) + (wf.script_readiness?.['Runtime Verified'] ?? 0)
  const blockedScripts = wf.script_readiness?.Blocked ?? 0
  const scriptsGenerated = data.scripts_generated ?? data.automated ?? 0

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

  const pendingActions: Array<{ title: string; detail: string; to: string; tone: 'warning' | 'info' }> = []
  if (unresolvedNav > 0) {
    pendingActions.push({
      title: `${unresolvedNav} unresolved navigation path(s)`,
      detail: 'Clarify missing Figma destinations before finalizing end-to-end test paths.',
      to: '/figma-flow',
      tone: 'warning',
    })
  }
  if (draftCases > 0) {
    pendingActions.push({
      title: `${draftCases} test case(s) awaiting approval`,
      detail: 'Review and approve draft cases to unlock pipeline gates.',
      to: '/test-cases',
      tone: 'info',
    })
  }
  if (blockedScripts > 0) {
    pendingActions.push({
      title: `${blockedScripts} generated script(s) blocked`,
      detail: 'Inspect explicit locator or step blockers in Automation Scripts.',
      to: '/scripts',
      tone: 'warning',
    })
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Dashboard"
        subtitle={
          <>
            Live SQLite metrics for <span className="font-semibold text-navy-950 dark:text-white">{data.project_name}</span>
            {data.last_updated && (
              <>
                {' · Updated '}
                {new Date(data.last_updated).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })}
              </>
            )}
          </>
        }
        badge={
          readiness && (
            <div className="flex flex-wrap items-center gap-1.5">
              {readiness.design_readiness_status && (
                <Badge className={cn('capitalize', readinessBadgeClass(readiness.design_readiness_status))}>
                  Design: {readiness.design_readiness_status.replace(/_/g, ' ')}
                </Badge>
              )}
              {readiness.runtime_readiness_status && (
                <Badge className={cn('capitalize', readinessBadgeClass(readiness.runtime_readiness_status))}>
                  Runtime: {readiness.runtime_readiness_status.replace(/_/g, ' ')}
                </Badge>
              )}
            </div>
          )
        }
        actions={
          <>
            <ClearModuleDataButton module="dashboard" alternatives={['all_non_figma']} />
            <Button variant="secondary" size="sm" onClick={loadAll}>
              <RefreshCw className="h-3.5 w-3.5" />
              Refresh
            </Button>
            <Button variant="accent" size="sm" onClick={() => navigate('/workflow')}>
              <Workflow className="h-3.5 w-3.5" />
              Run Complete End-to-End Pipeline
            </Button>
          </>
        }
      />

      {/* Primary Clickable KPI Grid */}
      <div className="grid grid-cols-2 md:grid-cols-4 xl:grid-cols-7 gap-3">
        <KpiCard
          label="Projects"
          value={`${activeProjectCount}/${projects.length}`}
          hint="Active / total workspaces"
          icon={<FolderKanban className="h-4 w-4" />}
          onClick={() => navigate('/projects')}
        />
        <KpiCard
          label="Figma & Nav"
          value={data.figma_screens ?? 0}
          hint={`${resolvedNav} resolved · ${unresolvedNav} unresolved (${navCoveragePct}%)`}
          icon={<GitBranch className="h-4 w-4" />}
          tone={unresolvedNav > 0 ? 'blocked' : 'default'}
          onClick={() => navigate('/figma-flow')}
        />
        <KpiCard
          label="Test Cases"
          value={total}
          hint={`${approvedCases} approved · ${draftCases} draft`}
          icon={<ListChecks className="h-4 w-4" />}
          tone={approvedCases > 0 ? 'pass' : 'default'}
          onClick={() => navigate('/test-cases')}
        />
        <KpiCard
          label="Locators"
          value={figmaLocators + mappedLocators + verifiedLocators}
          hint={`${data.cases_with_locators ?? 0}/${total} cases mapped · validated on run`}
          icon={<Crosshair className="h-4 w-4" />}
          tone={figmaLocators + mappedLocators + verifiedLocators > 0 ? 'pass' : 'default'}
          onClick={() => navigate('/locators')}
        />
        <KpiCard
          label="Appium Scripts"
          value={scriptsGenerated}
          hint={`${designReadyScripts + readyScripts} design-ready · ${readyScripts} exec-ready · ${blockedScripts} blocked`}
          icon={<FileCode2 className="h-4 w-4" />}
          tone={designReadyScripts + readyScripts > 0 ? 'accent' : 'default'}
          onClick={() => navigate('/scripts')}
        />
        <KpiCard
          label="Devices"
          value={data.connected_devices.length}
          hint={data.connected_devices.length ? 'Physical device(s) online' : deviceInventoryPending ? 'Checking device inventory…' : deviceInventoryFailed ? 'Device inventory unavailable' : 'No device returned by last check'}
          icon={<Smartphone className="h-4 w-4" />}
          tone={data.connected_devices.length > 0 ? 'pass' : 'default'}
          onClick={() => navigate('/execution')}
        />
        <KpiCard
          label="Last Execution"
          value={`${last.passed}P / ${last.failed}F`}
          hint={last.run_id ? `B${last.blocked} · S${last.skipped} · I${last.infra}` : 'No runs recorded'}
          icon={<Activity className="h-4 w-4" />}
          tone={last.failed > 0 ? 'fail' : last.passed > 0 ? 'pass' : 'default'}
          onClick={() => navigate(last.run_id ? `/reports?run=${last.run_id}` : '/reports')}
        />
      </div>

      {/* Pipeline Overview Strip */}
      {pipeline && (
        <SectionCard
          title="End-to-End Automation Pipeline"
          subtitle={`${pipeline.filter((s) => s.active).length} of ${pipeline.length} stages populated with SQLite evidence — click any stage to inspect.`}
          actions={
            <Button size="sm" variant="secondary" onClick={() => navigate('/workflow')}>
              Open Guided Workflow
              <ArrowRight className="h-3.5 w-3.5" />
            </Button>
          }
          bodyClassName="p-4"
        >
          <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-2">
            {pipeline.map((step) => (
              <button
                key={step.key}
                type="button"
                onClick={() => navigate(step.to)}
                className={cn(
                  'rounded-lg border p-3 text-left transition flex flex-col justify-between gap-1.5',
                  step.active
                    ? 'border-accent/40 bg-blue-50/40 dark:bg-blue-950/20 hover:border-accent'
                    : 'border-border bg-slate-50/60 dark:bg-slate-900/30 hover:border-slate-400',
                )}
              >
                <div className="flex items-center justify-between gap-1">
                  <span className="text-xs font-semibold text-navy-950 dark:text-white">{step.label}</span>
                  <span
                    className={cn(
                      'h-2 w-2 rounded-full shrink-0',
                      step.active ? 'bg-pass' : 'bg-slate-300 dark:bg-slate-700',
                    )}
                  />
                </div>
                <div className="text-[11px] text-muted leading-snug">{step.detail}</div>
              </button>
            ))}
          </div>
        </SectionCard>
      )}

      {/* Honest Coverage Ratios */}
      <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-3">
        <button
          type="button"
          onClick={() => navigate('/scripts')}
          className="rounded-xl border border-border bg-surface p-4 text-left hover:border-accent/50 transition space-y-2"
        >
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-muted">Script Generation</span>
            <span className="font-display text-lg font-bold tabular-nums">
              {data.ratios?.script_generation_pct ?? data.coverage_pct}%
            </span>
          </div>
          <ProgressBar pct={Number(data.ratios?.script_generation_pct ?? data.coverage_pct ?? 0)} tone="accent" />
          <div className="text-[11px] text-muted">
            {scriptsGenerated} ÷ {eligible} eligible (not runtime-verified)
          </div>
        </button>

        <button
          type="button"
          onClick={() => navigate('/locators')}
          className="rounded-xl border border-border bg-surface p-4 text-left hover:border-accent/50 transition space-y-2"
        >
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-muted">Locators Verified</span>
            <span className="font-display text-lg font-bold tabular-nums">
              {data.ratios?.locators_verified_pct ?? 0}%
            </span>
          </div>
          <ProgressBar pct={Number(data.ratios?.locators_verified_pct ?? 0)} tone="pass" />
          <div className="text-[11px] text-muted">
            {data.locators_verified_cases ?? 0} ÷ {total} cases with device-verified locators
          </div>
        </button>

        <button
          type="button"
          onClick={() => navigate('/reports')}
          className="rounded-xl border border-border bg-surface p-4 text-left hover:border-accent/50 transition space-y-2"
        >
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-muted">Suite Pass Rate</span>
            <span className="font-display text-lg font-bold tabular-nums">
              {data.ratios?.suite_pass_rate_pct ?? data.pass_rate_pct}%
            </span>
          </div>
          <ProgressBar pct={Number(data.ratios?.suite_pass_rate_pct ?? data.pass_rate_pct ?? 0)} tone="pass" />
          <div className="text-[11px] text-muted">
            {data.passed} passed ÷ executed (excl. {data.pending} pending)
          </div>
        </button>

        <button
          type="button"
          onClick={() => navigate(last.run_id ? `/reports?run=${last.run_id}` : '/reports')}
          className="rounded-xl border border-border bg-surface p-4 text-left hover:border-accent/50 transition space-y-2"
        >
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-muted">Last Run Pass Rate</span>
            <span className="font-display text-lg font-bold tabular-nums">
              {data.ratios?.last_run_pass_pct ?? 0}%
            </span>
          </div>
          <ProgressBar pct={Number(data.ratios?.last_run_pass_pct ?? 0)} tone="pass" />
          <div className="text-[11px] text-muted">
            {last.run_id ? `Run ${last.run_id}` : 'No physical device run executed yet'}
          </div>
        </button>
      </div>

      <DfdNavigationMetricsCard projectId={project?.id} />

      {/* Decoupled Design-Time vs Runtime Readiness Matrix */}
      {readiness?.dimensions && (
        <SectionCard
          title="Design-Time vs Runtime Readiness"
          subtitle="Design preparation (Figma → Mapping → Cases → Scripts) is evaluated independently from device runtime verification and execution."
          bodyClassName="p-4"
        >
          <div className="grid md:grid-cols-2 gap-4">
            <div className="space-y-2.5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-bold uppercase tracking-wide text-sky-700 dark:text-sky-300">
                  Design-Time Pipeline (No Device Required)
                </span>
                <Badge className={cn('capitalize', readinessBadgeClass(readiness.design_readiness_status || 'pending'))}>
                  {(readiness.design_readiness_status || 'pending').replace(/_/g, ' ')}
                </Badge>
              </div>
              {Object.entries(readiness.dimensions)
                .filter(([, d]) => d.phase === 'design_time')
                .map(([key, dim]) => (
                  <div key={key} className="rounded-lg border border-border bg-slate-50/70 dark:bg-slate-900/40 p-2.5 space-y-1">
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-semibold text-navy-950 dark:text-white">{dim.label}</span>
                      <span className="font-mono font-bold tabular-nums">{dim.pct}%</span>
                    </div>
                    <ProgressBar pct={dim.pct} tone={dim.status === 'ready' ? 'pass' : 'accent'} />
                    <div className="text-[11px] text-muted">{dim.detail}</div>
                  </div>
                ))}
            </div>
            <div className="space-y-2.5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-bold uppercase tracking-wide text-amber-700 dark:text-amber-300">
                  Runtime Pipeline (Authorized Device Only)
                </span>
                <Badge className={cn('capitalize', readinessBadgeClass(readiness.runtime_readiness_status || 'pending'))}>
                  {(readiness.runtime_readiness_status || 'pending_runtime_validation').replace(/_/g, ' ')}
                </Badge>
              </div>
              {Object.entries(readiness.dimensions)
                .filter(([, d]) => d.phase === 'runtime')
                .map(([key, dim]) => (
                  <div key={key} className="rounded-lg border border-border bg-slate-50/70 dark:bg-slate-900/40 p-2.5 space-y-1">
                    <div className="flex items-center justify-between text-xs">
                      <span className="font-semibold text-navy-950 dark:text-white">{dim.label}</span>
                      <span className="font-mono font-bold tabular-nums">{dim.pct}%</span>
                    </div>
                    <ProgressBar pct={dim.pct} tone={dim.status === 'ready' ? 'pass' : 'blocked'} />
                    <div className="text-[11px] text-muted">{dim.detail}</div>
                  </div>
                ))}
            </div>
          </div>
        </SectionCard>
      )}

      {/* Pending Actions + System Connectivity + Platform Readiness */}
      <div className="grid lg:grid-cols-12 gap-4">
        <SectionCard
          className="lg:col-span-7"
          title="Platform Readiness Gates"
          subtitle="Deterministic SQLite checks from GET /api/readiness"
        >
          {readiness ? (
            <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-2.5">
              {Object.entries(readiness.gates).map(([key, gate]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => navigate(GATE_ROUTES[key] || '/workflow')}
                  className="rounded-lg border border-border bg-slate-50/70 dark:bg-slate-900/40 p-3 text-left hover:border-accent/50 transition"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-navy-950 dark:text-white">
                      {READINESS_GATE_LABELS[key] ?? key}
                    </span>
                    <span
                      className={cn(
                        'rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase',
                        readinessBadgeClass(gate.status),
                      )}
                    >
                      {gate.status}
                    </span>
                  </div>
                  {gate.reasons[0] && (
                    <p className="mt-1.5 text-[11px] leading-snug text-muted line-clamp-2" title={gate.reasons.join(' ')}>
                      {gate.reasons[0]}
                    </p>
                  )}
                </button>
              ))}
            </div>
          ) : (
            <div className="text-xs text-muted">Readiness check unavailable.</div>
          )}
        </SectionCard>

        <SectionCard
          className="lg:col-span-5"
          title="Pending Actions & System Health"
          subtitle="Actionable blockers and local runtime connectivity"
        >
          <div className="space-y-3">
            {/* System Connectivity Row */}
            <div className="grid grid-cols-3 gap-2 text-xs">
              <button
                type="button"
                onClick={() => navigate('/settings')}
                className="rounded-lg border border-border p-2.5 text-left hover:border-accent/40"
              >
                <div className="flex items-center gap-1.5 text-muted text-[10px] uppercase font-semibold">
                  <Database className="h-3 w-3 text-pass" />
                  Database
                </div>
                <div className="mt-1 font-semibold truncate">
                  {dbHealth ? `SQLite v${dbHealth.schema_version}` : 'Connected'}
                </div>
                <div className="text-[10px] text-muted">
                  {dbHealth?.foreign_keys_ok ? 'Integrity OK' : 'Active'}
                </div>
              </button>
              <button
                type="button"
                onClick={() => navigate('/execution')}
                className="rounded-lg border border-border p-2.5 text-left hover:border-accent/40"
              >
                <div className="flex items-center gap-1.5 text-muted text-[10px] uppercase font-semibold">
                  <Smartphone className="h-3 w-3 text-accent" />
                  Devices
                </div>
                <div className="mt-1 font-semibold">{data.connected_devices.length} online</div>
                <div className="text-[10px] text-muted">ADB / Appium</div>
              </button>
              <button
                type="button"
                onClick={() => navigate('/workflow')}
                className="rounded-lg border border-border p-2.5 text-left hover:border-accent/40"
              >
                <div className="flex items-center gap-1.5 text-muted text-[10px] uppercase font-semibold">
                  <Clock className="h-3 w-3 text-blocked" />
                  Jobs
                </div>
                <div className="mt-1 font-semibold">{wf.active_workflow_jobs ?? 0} active</div>
                <div className="text-[10px] text-muted">{wf.total_executions ?? 0} runs total</div>
              </button>
            </div>

            {/* Pending Actions List */}
            {pendingActions.length === 0 ? (
              <div className="rounded-lg border border-emerald-200 bg-emerald-50/70 dark:border-emerald-900/60 dark:bg-emerald-950/20 p-3 flex items-center gap-2 text-xs text-emerald-900 dark:text-emerald-200">
                <CheckCircle2 className="h-4 w-4 shrink-0" />
                No pending workflow blockers detected for this project.
              </div>
            ) : (
              <div className="space-y-1.5">
                {pendingActions.slice(0, 4).map((item) => (
                  <button
                    key={item.title}
                    type="button"
                    onClick={() => navigate(item.to)}
                    className="w-full rounded-lg border border-border px-3 py-2 text-left hover:border-accent/50 hover:bg-slate-50/60 dark:hover:bg-slate-900/40 transition flex items-start justify-between gap-2"
                  >
                    <div className="flex items-start gap-2 min-w-0">
                      <AlertTriangle
                        className={cn(
                          'h-3.5 w-3.5 mt-0.5 shrink-0',
                          item.tone === 'warning' ? 'text-blocked' : 'text-accent',
                        )}
                      />
                      <div className="min-w-0">
                        <div className="text-xs font-semibold text-navy-950 dark:text-white truncate">{item.title}</div>
                        <div className="text-[11px] text-muted truncate">{item.detail}</div>
                      </div>
                    </div>
                    <ArrowRight className="h-3.5 w-3.5 text-muted shrink-0 mt-0.5" />
                  </button>
                ))}
              </div>
            )}
          </div>
        </SectionCard>
      </div>

      {/* Charts + Devices */}
      <div className="grid lg:grid-cols-3 gap-4">
        <SectionCard
          title="Suite Result Mix"
          subtitle="Cumulative pass, fail, blocked, skipped, and pending counts"
        >
          <div className="h-48">
            <ResponsiveContainer width="100%" height="100%">
              <PieChart>
                <Pie data={donut} dataKey="value" nameKey="name" innerRadius={46} outerRadius={72} paddingAngle={2}>
                  {donut.map((_, idx) => (
                    <Cell key={idx} fill={COLORS[idx % COLORS.length]} />
                  ))}
                </Pie>
                <Tooltip />
              </PieChart>
            </ResponsiveContainer>
          </div>
          <div className="grid grid-cols-5 gap-1.5 text-center pt-2">
            {[
              { k: 'Pass', v: data.passed, c: 'text-pass', q: 'passed' },
              { k: 'Fail', v: data.failed, c: 'text-fail', q: 'failed' },
              { k: 'Block', v: data.blocked, c: 'text-blocked', q: 'blocked' },
              { k: 'Skip', v: data.skipped, c: 'text-skipped', q: 'skipped' },
              { k: 'Pend', v: data.pending, c: 'text-accent', q: 'pending' },
            ].map((x) => (
              <button
                key={x.k}
                type="button"
                onClick={() => navigate(`/test-cases?status=${x.q}`)}
                className="rounded-md border border-border/80 px-1 py-1.5 hover:border-accent/50 transition"
              >
                <div className="text-[10px] text-muted">{x.k}</div>
                <div className={cn('text-sm font-bold tabular-nums', x.c)}>{x.v}</div>
              </button>
            ))}
          </div>
        </SectionCard>

        <SectionCard title="Execution Trends" subtitle="Historical pass vs. fail trend across recent runs">
          <div className="h-56">
            {data.trends.length === 0 ? (
              <div className="h-full grid place-items-center text-xs text-muted text-center px-4">
                No historical runs recorded yet. Execute a suite on a physical device to populate trends.
              </div>
            ) : (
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
            )}
          </div>
        </SectionCard>

        <SectionCard
          title="Connected Physical Devices"
          subtitle="USB Android & iOS devices discovered via ADB/Appium"
          actions={
            <Button size="sm" variant="ghost" onClick={() => navigate('/execution')}>
              Manage
            </Button>
          }
        >
          {data.connected_devices.length === 0 ? (
            <div className="rounded-lg border border-dashed border-border p-5 text-center space-y-2">
              <Smartphone className="h-6 w-6 mx-auto text-muted" />
              <div className="text-xs font-medium">{deviceInventoryPending ? 'Checking device inventory' : deviceInventoryFailed ? 'Device inventory unavailable' : 'No device returned by last check'}</div>
              <p className="text-[11px] text-muted">
                {deviceInventoryPending ? 'ADB and the configured remote iOS host are being checked in the background.' : 'Connect an Android device with USB debugging enabled or configure an iOS Appium host in Execution.'}
              </p>
            </div>
          ) : (
            <div className="space-y-2">
              {data.connected_devices.map((d) => (
                <button
                  key={`${d.platform}-${d.udid}`}
                  type="button"
                  onClick={() => navigate('/execution')}
                  className="w-full flex items-center justify-between rounded-lg border border-border px-3 py-2.5 text-left hover:border-accent/50 transition"
                >
                  <div className="min-w-0">
                    <div className="text-sm font-semibold truncate">{d.name || d.udid}</div>
                    <div className="text-xs text-muted truncate">
                      {d.platform} · {d.udid} · OS {d.os_version || 'n/a'}
                    </div>
                  </div>
                  <Badge className={statusBadge(d.status)}>{d.status}</Badge>
                </button>
              ))}
            </div>
          )}
        </SectionCard>
      </div>

      {/* Module Breakdown + Recent Executions */}
      <div className="grid lg:grid-cols-12 gap-4">
        <SectionCard
          className="lg:col-span-5"
          title="Module-wise Results"
          subtitle="Click a module to open filtered test cases"
        >
          <div className="max-h-64 overflow-y-auto space-y-2 pr-1">
            {data.module_results.length === 0 ? (
              <div className="text-xs text-muted py-6 text-center">No test case modules generated yet.</div>
            ) : (
              data.module_results.slice(0, 15).map((m) => (
                <button
                  key={m.module}
                  type="button"
                  className="w-full text-left rounded-lg border border-border px-3 py-2 hover:border-accent/50 hover:bg-slate-50/70 dark:hover:bg-slate-900/40 transition flex items-center justify-between gap-3"
                  onClick={() => navigate(`/test-cases?module=${encodeURIComponent(m.module)}`)}
                >
                  <div className="min-w-0">
                    <div className="text-sm font-semibold truncate">{m.module}</div>
                    <div className="text-[11px] text-muted tabular-nums">
                      P {m.counts.passed || 0} · F {m.counts.failed || 0} · B {m.counts.blocked || 0} · Pend{' '}
                      {m.counts.pending || 0}
                    </div>
                  </div>
                  <ArrowRight className="h-3.5 w-3.5 text-muted shrink-0" />
                </button>
              ))
            )}
          </div>
        </SectionCard>

        <SectionCard
          className="lg:col-span-7"
          title="Recent Executions"
          subtitle="Click any execution run to open its full report, logs, and screenshots"
          actions={
            <Button size="sm" variant="ghost" onClick={() => navigate('/reports')}>
              All Reports
            </Button>
          }
          bodyClassName="p-0"
        >
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs uppercase tracking-wide text-muted border-b border-border bg-slate-50/60 dark:bg-slate-900/30">
                  <th className="py-2.5 px-4">Run ID</th>
                  <th className="py-2.5 px-3">Platform</th>
                  <th className="py-2.5 px-3">Status</th>
                  <th className="py-2.5 px-3">P / F / B / S / I</th>
                  <th className="py-2.5 px-4">Device</th>
                  <th className="py-2.5 px-4">Reports</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/70">
                {data.recent_executions.map((e) => (
                  <tr
                    key={e.run_id}
                    className="hover:bg-slate-50/70 dark:hover:bg-slate-900/40 transition"
                  >
                    <td
                      className="py-2.5 px-4 font-mono text-xs font-semibold cursor-pointer"
                      onClick={() => navigate(`/reports?run=${e.run_id}`)}
                    >
                      {e.run_id}
                    </td>
                    <td className="py-2.5 px-3 capitalize text-xs">{e.platform}</td>
                    <td className="py-2.5 px-3">
                      <Badge className={statusBadge(e.status)}>{e.status}</Badge>
                    </td>
                    <td className="py-2.5 px-3 tabular-nums text-xs">
                      <span className="text-pass font-semibold">{e.passed}</span> /{' '}
                      <span className="text-fail font-semibold">{e.failed}</span> /{' '}
                      <span className="text-blocked">{e.blocked}</span> / {e.skipped ?? 0} / {e.error_infra ?? 0}
                    </td>
                    <td className="py-2.5 px-4 text-xs text-muted truncate max-w-[180px]">
                      {e.device_name || e.device_udid || '—'}
                    </td>
                    <td className="py-2.5 px-4" onClick={(ev) => ev.stopPropagation()}>
                      <ExecutionDownloadActions runId={e.run_id} batchId={(e as any).batch_id} />
                    </td>
                  </tr>
                ))}
                {data.recent_executions.length === 0 && (
                  <tr>
                    <td colSpan={6} className="py-8 px-4 text-center text-xs text-muted">
                      No device executions recorded for this project yet.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </SectionCard>
      </div>
    </div>
  )
}
