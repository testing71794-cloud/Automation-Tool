import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  Play,
  ChevronLeft,
  ChevronRight,
  CheckCircle2,
  AlertTriangle,
  Clock,
  PauseCircle,
  XCircle,
  ExternalLink,
  Download,
  RefreshCw,
  ShieldAlert,
} from 'lucide-react'
import { api, withProject, type DashboardStats } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import {
  AlertBanner,
  PageHeader,
  ProgressBar,
  SectionCard,
} from '@/components/ui/card'
import { cn, statusBadge } from '@/lib/utils'
import { useProject } from '@/lib/project'
import { loadWorkflowContext, saveWorkflowContext } from '@/lib/workflowContext'

const STAGE_META: Array<{
  key: string
  stepNum: number
  shortLabel: string
  label: string
  description: string
  route: string
  routeLabel: string
  dependsOn?: string
}> = [
  {
    key: 'figma_fetch',
    stepNum: 1,
    shortLabel: 'Figma Fetch',
    label: 'Figma Extraction',
    description: 'Extract screens, sub-screens, UI elements, TestIDs, accessibility IDs & prototype interactions.',
    route: '/figma-flow',
    routeLabel: 'Open Figma & Flow',
  },
  {
    key: 'navigation_resolve',
    stepNum: 2,
    shortLabel: 'Navigation',
    label: 'Screens, Locators & Navigation',
    description: 'Resolve source → trigger → destination edges, alternative paths & flag unresolved flows.',
    route: '/figma-flow',
    routeLabel: 'Inspect Navigation',
    dependsOn: 'Requires extracted Figma screens',
  },
  {
    key: 'test_cases_generate',
    stepNum: 3,
    shortLabel: 'Test Cases',
    label: 'Test Case Generation',
    description: 'Generate element & navigation-path UI, functional, positive, negative & boundary cases.',
    route: '/test-cases',
    routeLabel: 'Review Test Cases',
    dependsOn: 'Requires screens & navigation flows',
  },
  {
    key: 'locator_readiness',
    stepNum: 4,
    shortLabel: 'Locators',
    label: 'Locator Verification & Readiness',
    description: 'Audit Figma-extracted, mapped & runtime-verified locators; detect missing & conflicting IDs.',
    route: '/locators',
    routeLabel: 'Manage Locators',
    dependsOn: 'Requires extracted elements & test cases',
  },
  {
    key: 'script_generate',
    stepNum: 5,
    shortLabel: 'Scripts',
    label: 'Appium Python Scripts',
    description: 'Compile executable Appium Python actions & assertions with explicit blocker tracking.',
    route: '/scripts',
    routeLabel: 'Inspect Scripts',
    dependsOn: 'Requires approved test cases & mapped locators',
  },
  {
    key: 'script_validate',
    stepNum: 6,
    shortLabel: 'Validation',
    label: 'Static & Semantic Validation',
    description: 'Verify Python AST syntax, locator readiness ladder & semantic step coverage.',
    route: '/scripts',
    routeLabel: 'View Validation',
    dependsOn: 'Requires generated Appium Python scripts',
  },
  {
    key: 'device_execution',
    stepNum: 7,
    shortLabel: 'Execution',
    label: 'Physical Device Execution',
    description: 'Run validated Appium Python scripts on physical devices via compatible adapter (authorization-gated).',
    route: '/execution',
    routeLabel: 'Open Execution',
    dependsOn: 'Requires authorized device, preflight & validated scripts',
  },
  {
    key: 'report_generate',
    stepNum: 8,
    shortLabel: 'Reports',
    label: 'Downloadable Reports',
    description: 'Compile HTML/Excel execution reports plus CSV coverage, locator & script readiness exports.',
    route: '/reports',
    routeLabel: 'Open Reports',
    dependsOn: 'Uses live SQLite metrics & latest run artifacts',
  },
]

function stageBadgeTone(status: string) {
  if (status === 'completed' || status === 'ready') return 'passed'
  if (status === 'failed') return 'failed'
  if (
    status === 'paused' ||
    status === 'blocked' ||
    status === 'partially_completed' ||
    status === 'awaiting_qa_clarification' ||
    status === 'awaiting_approval'
  )
    return 'blocked'
  if (status === 'running' || status === 'in_progress') return 'pending'
  return 'skipped'
}

function stageIcon(status: string) {
  if (status === 'completed') return <CheckCircle2 className="h-4 w-4 text-pass" />
  if (status === 'failed') return <XCircle className="h-4 w-4 text-fail" />
  if (status === 'paused') return <PauseCircle className="h-4 w-4 text-blocked" />
  if (status === 'running') return <RefreshCw className="h-4 w-4 text-accent animate-spin" />
  return <Clock className="h-4 w-4 text-muted" />
}

export function AutomationWorkflowPage() {
  const { project } = useProject()
  const [jobs, setJobs] = useState<any[]>([])
  const [activeJob, setActiveJob] = useState<any | null>(null)
  const [dash, setDash] = useState<DashboardStats | null>(null)
  const [selectedIdx, setSelectedIdx] = useState(0)
  const [platform, setPlatform] = useState<'android' | 'ios'>('android')
  const [pauseAtApproval, setPauseAtApproval] = useState(true)
  const [deviceUdid, setDeviceUdid] = useState('')
  const [appBuildPath, setAppBuildPath] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const syncContextFromJob = (job: any) => {
    if (!job?.context || !project?.id) return
    const ctx = job.context
    saveWorkflowContext(project.id, {
      activeJobId: job.job_id || '',
      screenIds: Array.isArray(ctx.screen_ids) ? ctx.screen_ids : undefined,
      caseIds: Array.isArray(ctx.case_ids) ? ctx.case_ids : undefined,
      scriptIds: Array.isArray(ctx.script_ids) ? ctx.script_ids : undefined,
      deviceUdid: ctx.device_udid || deviceUdid || '',
      appBuildPath: ctx.app_build_path || appBuildPath || '',
      runId: ctx.run_id || '',
    })
  }

  const refresh = async (selectJobId?: string) => {
    try {
      setError(null)
      const [jobsRes, dashRes] = await Promise.allSettled([api.workflowJobs(), api.dashboard(platform)])
      if (dashRes.status === 'fulfilled') {
        setDash(dashRes.value)
      } else {
        setDash(null)
        setError(`Dashboard stats unavailable: ${String((dashRes.reason as Error)?.message || dashRes.reason)}`)
      }
      if (jobsRes.status === 'fulfilled') {
        const list = jobsRes.value.items || []
        setJobs(list)
        const targetId = selectJobId || activeJob?.job_id || loadWorkflowContext(project?.id).activeJobId
        const chosen = list.find((j: any) => j.job_id === targetId) || list[0] || null
        setActiveJob(chosen)
        if (chosen) syncContextFromJob(chosen)
      } else {
        setError(`Workflow jobs unavailable: ${String((jobsRes.reason as Error)?.message || jobsRes.reason)}`)
      }
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    }
  }

  useEffect(() => {
    const saved = loadWorkflowContext(project?.id)
    if (saved.deviceUdid) setDeviceUdid(saved.deviceUdid)
    if (saved.appBuildPath) setAppBuildPath(saved.appBuildPath)
    refresh()
  }, [project?.id])

  useEffect(() => {
    if (!activeJob?.job_id) return
    if (activeJob.status !== 'running' && activeJob.status !== 'pending') return
    const timer = window.setInterval(() => {
      api
        .workflowJob(activeJob.job_id)
        .then((j) => {
          setActiveJob(j)
          syncContextFromJob(j)
          if (j.status !== 'running' && j.status !== 'pending') {
            refresh(j.job_id)
          }
        })
        .catch(() => undefined)
    }, 1500)
    return () => window.clearInterval(timer)
  }, [activeJob?.job_id, activeJob?.status])

  const startPipeline = async (stages?: string[], label?: string) => {
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      const saved = loadWorkflowContext(project?.id)
      const job = await api.startWorkflowJob({
        stages: stages || [],
        job_type: stages?.length === 1 ? `stage_${stages[0]}` : 'end_to_end',
        context: {
          platform,
          screen_ids: saved.screenIds.length ? saved.screenIds : undefined,
          case_ids: saved.caseIds.length ? saved.caseIds : undefined,
          script_ids: saved.scriptIds.length ? saved.scriptIds : undefined,
          device_udid: deviceUdid || saved.deviceUdid || undefined,
          app_build_path: appBuildPath || saved.appBuildPath || undefined,
          pause_at_approval_gate: pauseAtApproval,
          authorize_device: false,
        },
      })
      setActiveJob(job)
      syncContextFromJob(job)
      setMessage(
        label
          ? `${label} started (job ${job.job_id.slice(0, 8)})`
          : `End-to-end pipeline started (job ${job.job_id.slice(0, 8)})`,
      )
      await refresh(job.job_id)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const onApproveGate = async (opts: { approve_draft_cases?: boolean; authorize_device?: boolean }) => {
    if (!activeJob?.job_id) return
    if (opts.authorize_device) {
      const confirmed = window.confirm(
        'Authorize live physical device execution? This will launch Appium scripts against the selected device after preflight.',
      )
      if (!confirmed) return
    }
    setBusy(true)
    setError(null)
    try {
      const updated = await api.approveWorkflowGate(activeJob.job_id, {
        ...opts,
        device_udid: deviceUdid || undefined,
        app_build_path: appBuildPath || undefined,
        resume: true,
      })
      setActiveJob(updated)
      syncContextFromJob(updated)
      setMessage(`Gate approved and workflow resumed (${updated.status})`)
      await refresh(updated.job_id)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const onResume = async () => {
    if (!activeJob?.job_id) return
    setBusy(true)
    setError(null)
    try {
      const updated = await api.resumeWorkflowJob(activeJob.job_id, {
        device_udid: deviceUdid || undefined,
        app_build_path: appBuildPath || undefined,
      })
      setActiveJob(updated)
      syncContextFromJob(updated)
      setMessage(`Resumed workflow job (${updated.status})`)
      await refresh(updated.job_id)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const onCancel = async () => {
    if (!activeJob?.job_id) return
    setBusy(true)
    try {
      const updated = await api.cancelWorkflowJob(activeJob.job_id)
      setActiveJob(updated)
      setMessage('Workflow job cancelled')
      await refresh(updated.job_id)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const stageByKey = new Map<string, any>((activeJob?.stages || []).map((s: any) => [s.name, s]))
  const ctx = activeJob?.context || {}
  const gate = activeJob?.gate
  const wf = (dash?.meta as any)?.workflow_counts || {}

  // Actual DB counts & blocker hints per stage (never fabricate 0s when dashboard API failed)
  const stageStats = (key: string): { countText: string; pct: number; blocker?: string } => {
    if (!dash) {
      return {
        countText: error ? 'Unavailable (API error)' : 'Loading…',
        pct: 0,
        blocker: error ? 'Failed to load project metrics from backend.' : undefined,
      }
    }
    const screens = dash.figma_screens ?? 0
    const elements = dash.figma_elements ?? 0
    const resolvedNav = wf.resolved_nav_edges ?? dash.nav_flows ?? 0
    const unresolvedNav = wf.unresolved_nav_connections ?? 0
    const totalCases = dash.total_cases ?? dash.total ?? 0
    const approvedCases = wf.approved_test_cases ?? 0
    const draftCases = wf.draft_test_cases ?? Math.max(0, totalCases - approvedCases)
    const verifiedLoc = wf.locator_tiers?.runtime_verified ?? 0
    const mappedLoc = wf.locator_tiers?.mapped ?? 0
    const figmaLoc = wf.locator_tiers?.figma_extracted ?? 0
    const totalLoc = verifiedLoc + mappedLoc + figmaLoc
    const scripts = dash.scripts_generated ?? 0
    const validScripts = dash.scripts_syntax_valid ?? 0
    const designReadyScripts = wf.script_readiness?.['Design Ready / Pending Runtime Validation'] ?? 0
    const pendingDevIdScripts = wf.script_readiness?.['Pending Developer ID Implementation'] ?? 0
    const readyExecScripts =
      (wf.script_readiness?.['Ready for Execution'] ?? 0) +
      (wf.script_readiness?.['Runtime Verified'] ?? 0)
    const readyScripts = designReadyScripts + readyExecScripts
    const blockedScripts = wf.script_readiness?.Blocked ?? 0
    const runs = wf.total_executions ?? dash.recent_executions?.length ?? 0

    switch (key) {
      case 'figma_fetch':
        return {
          countText: `${screens} screens · ${elements} elements`,
          pct: screens > 0 ? 100 : 0,
          blocker: screens === 0 ? 'Import a Figma file or JSON snapshot first.' : undefined,
        }
      case 'navigation_resolve':
        return {
          countText: `${resolvedNav} resolved · ${unresolvedNav} unresolved`,
          pct: resolvedNav + unresolvedNav > 0 ? Math.round((resolvedNav / (resolvedNav + unresolvedNav)) * 100) : 0,
          blocker: unresolvedNav > 0 ? `${unresolvedNav} navigation path(s) need destination clarification.` : undefined,
        }
      case 'test_cases_generate':
        return {
          countText: `${totalCases} cases (${approvedCases} approved, ${draftCases} draft)`,
          pct: totalCases > 0 ? Math.round((approvedCases / totalCases) * 100) : 0,
          blocker: draftCases > 0 ? `${draftCases} draft case(s) pending QA approval.` : undefined,
        }
      case 'locator_readiness':
        return {
          countText: `${verifiedLoc} verified · ${mappedLoc} mapped · ${figmaLoc} Figma`,
          pct: totalLoc > 0 ? Math.round(((verifiedLoc + figmaLoc + mappedLoc) / totalLoc) * 100) : 0,
          blocker: totalLoc > 0 && verifiedLoc === 0 ? 'No locators runtime-verified on physical device yet (Design Ready).' : undefined,
        }
      case 'script_generate':
        return {
          countText: `${scripts} scripts generated`,
          pct: totalCases > 0 ? Math.min(100, Math.round((scripts / totalCases) * 100)) : 0,
          blocker: scripts === 0 ? 'Generate Appium Python scripts from approved test cases.' : undefined,
        }
      case 'script_validate':
        return {
          countText: `${validScripts} syntax-OK · ${readyScripts} ready · ${pendingDevIdScripts} pending dev ID · ${blockedScripts} blocked`,
          pct: scripts > 0 ? Math.round((validScripts / scripts) * 100) : 0,
          blocker:
            blockedScripts > 0
              ? `${blockedScripts} script(s) have unresolved locator or step blockers.`
              : pendingDevIdScripts > 0
                ? `${pendingDevIdScripts} script(s) pending developer Automation ID implementation.`
                : undefined,
        }
      case 'device_execution':
        return {
          countText: `${runs} execution run(s) · ${dash.connected_devices?.length ?? 0} device(s) online`,
          pct: runs > 0 ? 100 : 0,
          blocker: (dash.connected_devices?.length ?? 0) === 0
            ? ['checking', 'refreshing'].includes(dash.meta?.device_inventory?.status || '')
              ? 'Device inventory is being checked; refresh readiness after it completes.'
              : 'Connect a physical Android/iOS device & authorize execution.'
            : undefined,
        }
      case 'report_generate':
        return {
          countText: `${runs} run report(s) · ${totalCases} cases exportable`,
          pct: runs > 0 || totalCases > 0 ? 100 : 0,
        }
      default:
        return { countText: '—', pct: 0 }
    }
  }

  const activeStageMeta = STAGE_META[selectedIdx]
  const activeStageRun = stageByKey.get(activeStageMeta.key)
  const activeStageStats = stageStats(activeStageMeta.key)

  return (
    <div className="space-y-6">
      <PageHeader
        title="Automation Workflow"
        subtitle={
          <>
            Visually guided 8-stage orchestration for{' '}
            <span className="font-semibold text-navy-950 dark:text-white">{project?.name}</span> with automatic context
            transfer and persistent approval &amp; device gates.
          </>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="Workflow platform"
              className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
              value={platform}
              onChange={(e) => setPlatform(e.target.value as 'android' | 'ios')}
            >
              <option value="android">Android</option>
              <option value="ios">iOS</option>
            </select>
            <label className="inline-flex items-center gap-1.5 text-xs text-muted px-2 py-1.5 rounded-lg border border-border bg-surface">
              <input
                type="checkbox"
                checked={pauseAtApproval}
                onChange={(e) => setPauseAtApproval(e.target.checked)}
              />
              Approval gate
            </label>
            <Button variant="accent" disabled={busy} onClick={() => startPipeline()}>
              <Play className="h-4 w-4" />
              {busy ? 'Starting…' : 'Run Complete End-to-End Pipeline'}
            </Button>
          </div>
        }
      />

      {error && <AlertBanner tone="error" message={error} />}
      {message && <AlertBanner tone="success" message={message} />}

      {/* Horizontal Guided Stepper — 4x2 spacious grid so counts never truncate */}
      <SectionCard
        title="Guided Workflow Stages"
        subtitle="Select any stage to view its live SQLite metrics, blockers, and independent execution controls. Open QA Clarifications anytime to resolve ambiguities."
        actions={
          <Link
            to="/clarifications"
            className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-surface px-3 py-1.5 text-xs font-semibold text-accent hover:border-accent/60"
          >
            QA Clarifications ({wf.open_clarifications ?? 0} open)
            <ExternalLink className="h-3.5 w-3.5" />
          </Link>
        }
        bodyClassName="p-4"
      >
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
          {STAGE_META.map((stage, idx) => {
            const runStage = stageByKey.get(stage.key)
            const st = runStage?.status || 'idle'
            const stats = stageStats(stage.key)
            const selected = idx === selectedIdx
            return (
              <button
                key={stage.key}
                type="button"
                onClick={() => setSelectedIdx(idx)}
                className={cn(
                  'rounded-xl border p-3.5 text-left transition flex flex-col justify-between gap-2.5',
                  selected
                    ? 'border-accent bg-blue-50/50 dark:bg-blue-950/30 ring-1 ring-accent/30'
                    : 'border-border bg-surface hover:border-slate-300 dark:hover:border-slate-700',
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11px] font-bold uppercase tracking-wide text-muted">
                    Stage 0{stage.stepNum}
                  </span>
                  {stageIcon(st)}
                </div>
                <div>
                  <div className="text-sm font-semibold text-navy-950 dark:text-white leading-tight">
                    {stage.shortLabel}
                  </div>
                  <div className="mt-1 text-xs text-muted leading-snug">{stats.countText}</div>
                </div>
                <ProgressBar
                  pct={st === 'completed' && !stats.blocker ? 100 : stats.pct}
                  tone={st === 'failed' ? 'fail' : stats.blocker ? 'blocked' : 'accent'}
                />
              </button>
            )
          })}
        </div>

        {/* Focused Stage Inspector with Previous / Next Navigation */}
        <div className="mt-4 rounded-xl border border-border bg-slate-50/70 dark:bg-slate-900/40 p-4 space-y-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="space-y-1 min-w-0">
              <div className="flex items-center gap-2 flex-wrap">
                <span className="inline-flex h-6 w-6 items-center justify-center rounded-full bg-navy-900 text-xs font-bold text-white dark:bg-accent">
                  {activeStageMeta.stepNum}
                </span>
                <h3 className="font-display text-base font-bold text-navy-950 dark:text-white">
                  {activeStageMeta.label}
                </h3>
                <Badge className={statusBadge(stageBadgeTone(activeStageRun?.status || 'idle'))}>
                  {activeStageRun?.status || 'idle'}
                </Badge>
              </div>
              <p className="text-xs text-muted">{activeStageMeta.description}</p>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <Button
                size="sm"
                variant="secondary"
                disabled={selectedIdx === 0}
                onClick={() => setSelectedIdx((i) => Math.max(0, i - 1))}
              >
                <ChevronLeft className="h-3.5 w-3.5" />
                Previous
              </Button>
              <Button
                size="sm"
                variant="secondary"
                disabled={selectedIdx === STAGE_META.length - 1}
                onClick={() => setSelectedIdx((i) => Math.min(STAGE_META.length - 1, i + 1))}
              >
                Next
                <ChevronRight className="h-3.5 w-3.5" />
              </Button>
            </div>
          </div>

          <div className="grid md:grid-cols-3 gap-3 text-xs">
            <div className="rounded-lg border border-border bg-surface p-3">
              <div className="text-[11px] uppercase font-semibold text-muted">Live Database Count</div>
              <div className="mt-1 font-semibold text-navy-950 dark:text-white">{activeStageStats.countText}</div>
            </div>
            <div className="rounded-lg border border-border bg-surface p-3">
              <div className="text-[11px] uppercase font-semibold text-muted">Dependencies &amp; Blockers</div>
              <div className="mt-1 text-navy-950 dark:text-slate-200">
                {activeStageStats.blocker ? (
                  <span className="inline-flex items-start gap-1.5 text-blocked">
                    <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5" />
                    <span>{activeStageStats.blocker}</span>
                  </span>
                ) : (
                  <span className="text-pass font-medium">{activeStageMeta.dependsOn || 'Ready to run'}</span>
                )}
              </div>
            </div>
            <div className="rounded-lg border border-border bg-surface p-3">
              <div className="text-[11px] uppercase font-semibold text-muted">Last Stage Message</div>
              <div className="mt-1 text-muted truncate" title={activeStageRun?.message || ''}>
                {activeStageRun?.message ||
                  (dash?.last_updated
                    ? `Project updated ${new Date(dash.last_updated).toLocaleString()}`
                    : 'Not executed in active job yet')}
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-border/70">
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                disabled={busy}
                onClick={() => startPipeline([activeStageMeta.key], activeStageMeta.label)}
              >
                <Play className="h-3.5 w-3.5" />
                Run Stage {activeStageMeta.stepNum} Independently
              </Button>
              <Link
                to={activeStageMeta.route}
                className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-surface px-3 py-1.5 text-xs font-medium text-navy-950 dark:text-white hover:border-accent/60 transition"
              >
                {activeStageMeta.routeLabel}
                <ExternalLink className="h-3.5 w-3.5 text-muted" />
              </Link>
            </div>
            <span className="text-[11px] text-muted">
              Stage {activeStageMeta.stepNum} of {STAGE_META.length}
            </span>
          </div>
        </div>
      </SectionCard>

      {/* Active Persistent Workflow Job */}
      {activeJob && (
        <SectionCard
          title={
            <span className="inline-flex items-center gap-2">
              Active Pipeline Job
              <code className="rounded bg-slate-100 dark:bg-slate-900 px-2 py-0.5 text-xs font-mono">
                {activeJob.job_id.slice(0, 12)}
              </code>
              <Badge className={statusBadge(stageBadgeTone(activeJob.status))}>{activeJob.status}</Badge>
            </span>
          }
          subtitle={activeJob.message || 'Persistent SQLite workflow job state'}
          actions={
            <div className="flex items-center gap-2">
              {(activeJob.status === 'paused' || activeJob.status === 'failed') && (
                <Button size="sm" variant="secondary" disabled={busy} onClick={onResume}>
                  Resume Job
                </Button>
              )}
              {(activeJob.status === 'running' || activeJob.status === 'paused') && (
                <Button size="sm" variant="danger" disabled={busy} onClick={onCancel}>
                  Cancel
                </Button>
              )}
            </div>
          }
        >
          <div className="space-y-4">
            <ProgressBar
              pct={Number(activeJob.progress_pct || 0)}
              tone={activeJob.status === 'failed' ? 'fail' : activeJob.status === 'completed' ? 'pass' : 'accent'}
              label="Overall Pipeline Progress"
            />

            {gate && activeJob.status === 'paused' && (
              <div className="rounded-xl border border-amber-300 bg-amber-50/80 dark:border-amber-800 dark:bg-amber-950/40 p-4 space-y-3">
                <div className="flex items-start gap-2.5">
                  <ShieldAlert className="h-5 w-5 text-amber-700 dark:text-amber-300 shrink-0 mt-0.5" />
                  <div>
                    <div className="text-sm font-semibold text-amber-950 dark:text-amber-100">
                      Approval Gate Paused: {gate.kind}
                    </div>
                    <div className="text-xs text-amber-800 dark:text-amber-300 mt-0.5">{gate.message}</div>
                  </div>
                </div>
                <div className="flex flex-wrap gap-2 items-center">
                  {gate.kind === 'test_case_approval' && (
                    <Button size="sm" disabled={busy} onClick={() => onApproveGate({ approve_draft_cases: true })}>
                      Approve Draft Test Cases &amp; Continue
                    </Button>
                  )}
                  {gate.kind === 'device_execution_authorization' && (
                    <>
                      <Input
                        className="h-8 w-44 text-xs"
                        placeholder="Device UDID (optional)"
                        value={deviceUdid}
                        onChange={(e) => setDeviceUdid(e.target.value)}
                      />
                      <Input
                        className="h-8 w-56 text-xs"
                        placeholder="APK/IPA path (optional)"
                        value={appBuildPath}
                        onChange={(e) => setAppBuildPath(e.target.value)}
                      />
                      <Button size="sm" disabled={busy} onClick={() => onApproveGate({ authorize_device: true })}>
                        Authorize Live Device Run &amp; Continue
                      </Button>
                      <Button
                        size="sm"
                        variant="secondary"
                        disabled={busy}
                        onClick={() => startPipeline(['report_generate'], 'Generate Reports')}
                      >
                        Skip Device &amp; Generate Reports
                      </Button>
                    </>
                  )}
                  {gate.kind !== 'test_case_approval' && gate.kind !== 'device_execution_authorization' && (
                    <Button size="sm" disabled={busy} onClick={() => onApproveGate({})}>
                      Acknowledge Gate &amp; Resume
                    </Button>
                  )}
                </div>
              </div>
            )}

            {/* Context Transfer Summary */}
            <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5 text-xs">
              {[
                { label: 'Screens', val: (ctx.screen_ids || []).length },
                { label: 'Resolved Nav', val: ctx.resolved_nav_edges ?? '—' },
                { label: 'Test Cases', val: (ctx.case_ids || []).length },
                { label: 'Scripts', val: (ctx.script_ids || []).length },
                { label: 'Device', val: ctx.device_udid || deviceUdid || 'Not selected' },
                { label: 'Run ID', val: ctx.run_id || 'None yet' },
              ].map((c) => (
                <div key={c.label} className="rounded-lg border border-border bg-slate-50/70 dark:bg-slate-900/40 px-3 py-2">
                  <div className="text-[10px] uppercase font-semibold text-muted">{c.label}</div>
                  <div className="mt-0.5 font-semibold truncate tabular-nums">{c.val}</div>
                </div>
              ))}
            </div>

            {ctx.report_links && (
              <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-border/70 text-xs">
                <span className="font-semibold text-muted inline-flex items-center gap-1">
                  <Download className="h-3.5 w-3.5" />
                  Downloads:
                </span>
                {[
                  { label: 'Coverage CSV', href: ctx.report_links.coverage_csv },
                  { label: 'Locators CSV', href: ctx.report_links.locators_csv },
                  { label: 'Scripts CSV', href: ctx.report_links.scripts_csv },
                  ...(ctx.report_links.execution?.html
                    ? [{ label: 'Execution HTML', href: ctx.report_links.execution.html }]
                    : []),
                  ...(ctx.report_links.execution?.excel
                    ? [{ label: 'Execution Excel', href: ctx.report_links.execution.excel }]
                    : []),
                ].map((link) => (
                  <a
                    key={link.label}
                    href={withProject(link.href)}
                    className="rounded-md border border-border bg-surface px-2.5 py-1 font-medium text-accent hover:border-accent/60 transition"
                  >
                    {link.label}
                  </a>
                ))}
              </div>
            )}
          </div>
        </SectionCard>
      )}

      {/* Recent Persistent Workflow Jobs */}
      <SectionCard
        title={`Recent Persistent Workflow Jobs (${jobs.length})`}
        subtitle="Click a job row to inspect its stage results and transferred context"
        bodyClassName="p-0"
      >
        {jobs.length === 0 ? (
          <div className="p-8 text-center text-xs text-muted">
            No workflow jobs recorded for this project yet. Click Run Complete End-to-End Pipeline or run any individual stage above.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-left uppercase tracking-wide text-muted border-b border-border bg-slate-50/70 dark:bg-slate-900/30">
                  <th className="py-2.5 px-4">Job ID</th>
                  <th className="py-2.5 px-3">Type</th>
                  <th className="py-2.5 px-3">Status</th>
                  <th className="py-2.5 px-3">Current Stage</th>
                  <th className="py-2.5 px-3">Message</th>
                  <th className="py-2.5 px-4">Updated</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/70">
                {jobs.map((j) => (
                  <tr
                    key={j.job_id}
                    className={cn(
                      'cursor-pointer hover:bg-slate-50/70 dark:hover:bg-slate-900/40 transition',
                      activeJob?.job_id === j.job_id && 'bg-blue-50/40 dark:bg-blue-950/20',
                    )}
                    onClick={() => {
                      setActiveJob(j)
                      syncContextFromJob(j)
                    }}
                  >
                    <td className="py-2.5 px-4 font-mono font-semibold">{j.job_id.slice(0, 8)}</td>
                    <td className="py-2.5 px-3">{j.job_type}</td>
                    <td className="py-2.5 px-3">
                      <Badge className={statusBadge(stageBadgeTone(j.status))}>{j.status}</Badge>
                    </td>
                    <td className="py-2.5 px-3">{j.current_stage || '—'}</td>
                    <td className="py-2.5 px-3 max-w-md truncate text-muted">{j.message || '—'}</td>
                    <td className="py-2.5 px-4 text-muted whitespace-nowrap">
                      {j.updated_at ? new Date(j.updated_at).toLocaleString() : '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </SectionCard>
    </div>
  )
}
