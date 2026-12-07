import { useEffect, useMemo, useState } from 'react'
import { ClearModuleDataButton } from '@/components/ClearModuleDataButton'
import {
  CheckCircle2,
  Cpu,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Smartphone,
  Square,
  Terminal,
  Upload,
  Wifi,
  X,
  XCircle,
} from 'lucide-react'
import { api } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import {
  AlertBanner,
  EmptyState,
  KpiCard,
  PageHeader,
  ProgressBar,
  SectionCard,
} from '@/components/ui/card'
import { cn, statusBadge } from '@/lib/utils'
import { selectedCasesKey, useProject } from '@/lib/project'
import { loadWorkflowContext, saveWorkflowContext } from '@/lib/workflowContext'

const ACTIVE_RUN_STATUSES = new Set(['queued', 'pending', 'running', 'cancelling'])

function isActiveRunStatus(status?: string | null) {
  return ACTIVE_RUN_STATUSES.has(String(status || '').toLowerCase())
}

function formatProgressLogs(progress: { logs?: Array<{ ts?: string; message?: string }> } | null | undefined) {
  const entries = progress?.logs
  if (!Array.isArray(entries) || !entries.length) return null
  return entries.map((e) => `${e.ts || ''} ${e.message || ''}`.trim()).slice(-400)
}

function applyExecutionDetail(
  d: any,
  setDetail: (v: any) => void,
  setRun: (fn: (prev: any) => any) => void,
  setLogs: (v: string[] | ((prev: string[]) => string[])) => void,
) {
  setDetail(d)
  if (d?.execution) setRun((prev: any) => ({ ...prev, ...d.execution }))
  const formatted = formatProgressLogs(d?.progress)
  if (formatted) setLogs(formatted)
}

export function ExecutionPage() {
  const { project } = useProject()
  const [devices, setDevices] = useState<any[]>([])
  const [apps, setApps] = useState<any[]>([])
  const [platform, setPlatform] = useState<'android' | 'ios'>('android')
  const [deviceUdid, setDeviceUdid] = useState('')
  const [appiumUrl, setAppiumUrl] = useState('http://127.0.0.1:4723')
  const [appPackage, setAppPackage] = useState(project?.app_package || '')
  const [appActivity, setAppActivity] = useState('')
  const [bundleId, setBundleId] = useState(project?.bundle_id || '')
  const [appPath, setAppPath] = useState('')
  const [caseIds, setCaseIds] = useState('')
  const [module, setModule] = useState('')
  const [resetStrategy, setResetStrategy] = useState<'clean_run_start' | 'clean_per_journey' | 'preserve_state'>(
    'clean_run_start',
  )
  const [preserveAuthorized, setPreserveAuthorized] = useState(false)
  const [execPlan, setExecPlan] = useState<any | null>(null)
  const [planBusy, setPlanBusy] = useState(false)
  const [preflight, setPreflight] = useState<any>(null)
  const [run, setRun] = useState<any>(null)
  const [detail, setDetail] = useState<any>(null)
  const [logs, setLogs] = useState<string[]>([])
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [artifactModal, setArtifactModal] = useState<any | null>(null)
  const [artifactLoading, setArtifactLoading] = useState(false)
  const [starting, setStarting] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [connectivity, setConnectivity] = useState<Record<string, unknown> | null>(null)

  const openFailLogs = async (caseId: string) => {
    if (!run?.run_id && !detail?.execution?.run_id) return
    const rid = run?.run_id || detail?.execution?.run_id
    setArtifactLoading(true)
    try {
      const data = await api.caseArtifacts(rid, caseId)
      setArtifactModal(data)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setArtifactLoading(false)
    }
  }

  const selectedIds = useMemo(() => caseIds.split(',').map((s) => s.trim()).filter(Boolean), [caseIds])

  const runStatus = String(detail?.execution?.status || run?.status || '').toLowerCase()
  const runId = detail?.execution?.run_id || run?.run_id || ''
  const isRunActive = Boolean(runId) && isActiveRunStatus(runStatus)

  const pickBestDeviceUdid = (rows: any[], current?: string) => {
    const connected = rows.filter((d) => d.status === 'connected')
    const physicalWithApp = connected.find(
      (d) => !String(d.udid).startsWith('emulator-') && d.app_installed === true,
    )
    const anyWithApp = connected.find((d) => d.app_installed === true)
    const physical = connected.find((d) => !String(d.udid).startsWith('emulator-'))
    const anyConnected = connected[0]
    const best = (physicalWithApp || anyWithApp || physical || anyConnected || rows[0])?.udid || ''

    if (!current) return best
    const currentRow = rows.find((d) => d.udid === current)
    if (!currentRow || currentRow.status !== 'connected') return best
    if (currentRow.app_installed === true) return current

    const currentIsEmu = String(current).startsWith('emulator-')
    if (currentIsEmu && physicalWithApp) return physicalWithApp.udid
    if (currentRow.app_installed === false && anyWithApp && anyWithApp.udid !== current) {
      return anyWithApp.udid
    }
    return current
  }

  const refreshConnectivity = async () => {
    try {
      const snap = await api.deviceConnectivity({
        appium_url: appiumUrl,
        app_package: platform === 'android' ? appPackage || undefined : undefined,
      })
      setConnectivity(snap)
      const unifiedDevices = (snap as any)?.devices
      if (Array.isArray(unifiedDevices) && unifiedDevices.length > 0) {
        setDevices(unifiedDevices)
        setDeviceUdid((prev) => pickBestDeviceUdid(unifiedDevices, prev))
      }
    } catch {
      setConnectivity(null)
    }
  }

  const previewExecutionPlan = async () => {
    setPlanBusy(true)
    setError(null)
    setMessage(null)
    try {
      const plan = await api.buildExecutionPlan({
        platform,
        case_ids: selectedIds.length ? selectedIds : undefined,
        module: module || undefined,
        reset_strategy: resetStrategy,
        preserve_state_authorized: preserveAuthorized,
        persist: true,
      })
      setExecPlan(plan)
      setMessage(
        `Execution plan ${plan.plan_id}: ${plan.summary?.journey_count ?? 0} journey(s), ` +
          `${plan.summary?.executable_ready_cases ?? 0} ready / ${plan.summary?.blocked_cases ?? 0} blocked case(s).`,
      )
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setPlanBusy(false)
    }
  }

  const refreshDevices = async () => {
    setError(null)
    const rows = await api.devices(platform, platform === 'android' ? appPackage : undefined)
    setDevices(rows)
    setDeviceUdid((prev) => pickBestDeviceUdid(rows, prev))
    await refreshConnectivity()
  }

  const hydrateActiveRun = async () => {
    try {
      const rows = await api.executions()
      const active = (rows || []).find((r: any) => isActiveRunStatus(r?.status))
      if (!active?.run_id) return
      setRun(active)
      const d = await api.execution(active.run_id)
      applyExecutionDetail(d, setDetail, setRun, setLogs)
    } catch {
      /* ignore */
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
    if (project?.app_package) setAppPackage(project.app_package)
    if (project?.bundle_id) setBundleId(project.bundle_id)
    refreshDevices().catch((e) => setError(String(e.message || e)))
    api.apps().then((r) => setApps(r.items)).catch(() => undefined)
    api
      .executionApps()
      .then((r) => {
        if (r.items?.length) {
          setApps((prev) => {
            const seen = new Set(prev.map((p: any) => p.path))
            const merged = [...prev]
            for (const item of r.items) {
              if (!seen.has(item.path)) merged.push({ name: item.filename, path: item.path })
            }
            return merged
          })
        }
      })
      .catch(() => undefined)
    const wf = loadWorkflowContext(project?.id)
    if (wf.appBuildPath && !appPath) setAppPath(wf.appBuildPath)
    if (wf.deviceUdid && !deviceUdid) setDeviceUdid(wf.deviceUdid)
    hydrateActiveRun()
  }, [platform, project?.id])

  useEffect(() => {
    if (platform !== 'android') return
    refreshDevices().catch(() => undefined)
  }, [appPackage])

  useEffect(() => {
    if (!run?.run_id) return
    const wsProto = location.protocol === 'https:' ? 'wss' : 'ws'
    const ws = new WebSocket(`${wsProto}://${location.host}/api/ws/execution/${run.run_id}`)
    ws.onmessage = (ev) => {
      try {
        const data = JSON.parse(ev.data)
        if (data.message) setLogs((prev) => [...prev.slice(-400), `${data.ts || ''} ${data.message}`])
        if (data.type === 'progress') {
          const formatted = formatProgressLogs(data.data)
          if (formatted) setLogs(formatted)
        }
        if (data.status || data.execution?.status) {
          const nextStatus = data.status || data.execution?.status
          setRun((prev: any) => (prev ? { ...prev, status: nextStatus } : prev))
          setDetail((prev: any) =>
            prev?.execution ? { ...prev, execution: { ...prev.execution, status: nextStatus } } : prev,
          )
        }
      } catch {
        /* ignore */
      }
    }
    const timer = setInterval(() => {
      api
        .execution(run.run_id)
        .then((d) => applyExecutionDetail(d, setDetail, setRun, setLogs))
        .catch(() => undefined)
    }, 2000)
    return () => {
      ws.close()
      clearInterval(timer)
    }
  }, [run?.run_id])

  const body = () => ({
    platform,
    case_ids: selectedIds,
    module: module || undefined,
    device_udid: deviceUdid || undefined,
    appium_url: appiumUrl,
    app_package: platform === 'android' ? appPackage : undefined,
    app_activity: platform === 'android' ? appActivity : undefined,
    bundle_id: platform === 'ios' ? bundleId : undefined,
    app_path: appPath || undefined,
  })

  const runPreflight = async () => {
    setMessage(null)
    setError(null)
    try {
      const result = await api.preflight(body())
      setPreflight(result)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    }
  }

  const start = async () => {
    if (isRunActive || starting) return
    setMessage(null)
    setError(null)
    setLogs([])
    setStarting(true)
    try {
      const execution = (await api.startExecution(body())) as any
      setRun(execution)
      setDetail({ execution, results: [], progress: {} })
      setMessage(`Started execution run ${execution.run_id}.`)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setStarting(false)
    }
  }

  const cancel = async () => {
    if (!runId || cancelling) return
    setCancelling(true)
    try {
      const execution = await api.cancelExecution(runId)
      setRun(execution)
      setDetail((prev: any) =>
        prev ? { ...prev, execution } : { execution, results: prev?.results || [], progress: prev?.progress || {} },
      )
      setMessage(`Cancel requested for ${runId}.`)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setCancelling(false)
    }
  }

  const onUploadApk = async (file?: File | null) => {
    if (!file) return
    setMessage(null)
    setError(null)
    try {
      const saved = await api.uploadExecutionApp(file)
      setAppPath(saved.path)
      setApps((prev) => [{ name: saved.filename, path: saved.path }, ...prev.filter((a) => a.path !== saved.path)])
      saveWorkflowContext(project?.id, { appBuildPath: saved.path })
      setMessage(`Uploaded build ${saved.filename} (${Math.round((saved.size_bytes || 0) / 1024)} KB)`)
    } catch (e: unknown) {
      setError(`APK/IPA upload failed: ${String((e as Error).message || e)}`)
    }
  }

  const startAdapterRun = async () => {
    setStarting(true)
    setMessage(null)
    setError(null)
    try {
      const preview = await api.startScriptAdapterExecution({
        platform,
        case_ids: selectedIds.length ? selectedIds : undefined,
        device_udid: deviceUdid || undefined,
        appium_url: appiumUrl || undefined,
        app_package: platform === 'android' ? appPackage : undefined,
        app_activity: platform === 'android' ? appActivity : undefined,
        app_build_path: appPath || undefined,
        bundle_id: platform === 'ios' ? bundleId : undefined,
        authorize_device: false,
      })
      const plan = preview.plan || {}
      if (!plan.executable_count) {
        setMessage(
          `Adapter plan: 0 executable scripts (${plan.blocked_count || 0} blocked/draft). Verify locators before device execution.`,
        )
        return
      }
      const ok = window.confirm(
        `Execute ${plan.executable_count} validated Appium Python script(s) on ${deviceUdid || 'auto-detected device'}? (${plan.blocked_count || 0} blocked scripts will be skipped)`,
      )
      if (!ok) {
        setMessage('Device execution cancelled before launch.')
        return
      }
      const started = await api.startScriptAdapterExecution({
        platform,
        case_ids: selectedIds.length ? selectedIds : undefined,
        device_udid: deviceUdid || undefined,
        appium_url: appiumUrl || undefined,
        app_package: platform === 'android' ? appPackage : undefined,
        app_activity: platform === 'android' ? appActivity : undefined,
        app_build_path: appPath || undefined,
        bundle_id: platform === 'ios' ? bundleId : undefined,
        authorize_device: true,
      })
      if (started.run_id) {
        saveWorkflowContext(project?.id, { runId: started.run_id, deviceUdid: deviceUdid || '' })
        setRun({ run_id: started.run_id, status: started.status })
        const d = await api.execution(started.run_id)
        applyExecutionDetail(d, setDetail, setRun, setLogs)
        setMessage(`Generated Script Adapter run started: ${started.run_id}`)
      }
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setStarting(false)
    }
  }

  const retryFailed = async () => {
    if (!runId) return
    const ok = window.confirm(`Retry failed/blocked cases from run ${runId} on device?`)
    if (!ok) return
    setStarting(true)
    setMessage(null)
    setError(null)
    try {
      const res = await api.retryExecution(runId, { authorize_device: true })
      if (res.started && res.run_id) {
        saveWorkflowContext(project?.id, { runId: res.run_id })
        setRun({ run_id: res.run_id, status: res.status })
        const d = await api.execution(res.run_id)
        applyExecutionDetail(d, setDetail, setRun, setLogs)
        setMessage(`Retry run started: ${res.run_id} (of ${runId})`)
      } else {
        setMessage(res.message || 'No failed/blocked cases to retry.')
      }
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setStarting(false)
    }
  }

  const adbOk = Boolean((connectivity?.adb as { available?: boolean } | undefined)?.available)
  const appiumOk = Boolean(
    (connectivity?.appium as { android?: { reachable?: boolean } } | undefined)?.android?.reachable,
  )
  const driverSummary = String(
    (connectivity as any)?.driver_info?.summary ||
      (connectivity?.appium as { android?: { readable_status?: string } } | undefined)?.android?.readable_status ||
      appiumUrl,
  )
  const workersOnline = Number((connectivity?.workers as { online?: number } | undefined)?.online ?? 0)
  const workersTotal = Number((connectivity?.workers as { total?: number } | undefined)?.total ?? 0)
  const workersLabel = String(
    (connectivity?.workers as { mode_label?: string } | undefined)?.mode_label || `${workersOnline}/${workersTotal}`,
  )
  const unifiedCounts = (connectivity as any)?.device_counts
  const connectedCount =
    unifiedCounts?.connected != null
      ? Number(unifiedCounts.connected)
      : devices.filter((d) => d.status === 'connected').length
  const totalDeviceCount = unifiedCounts?.total != null ? Number(unifiedCounts.total) : devices.length
  const execModeSummary = String(
    (connectivity as any)?.execution_mode?.summary || 'Local USB execution supported',
  )

  const progressCurrent = detail?.progress?.current || 0
  const progressTotal = detail?.execution?.total || 0
  const progressPct = progressTotal > 0 ? Math.round((progressCurrent / progressTotal) * 100) : 0

  return (
    <div className="space-y-6">
      <PageHeader
        title="Automation Execution"
        subtitle={
          <>
            Physical device Appium Python execution for{' '}
            <span className="font-semibold text-navy-950 dark:text-white">{project?.name}</span> · preflight checks,
            live logs, cancellation, retries, and failure artifacts.
          </>
        }
        badge={runId ? <Badge className={statusBadge(runStatus || 'queued')}>Run: {runStatus || 'queued'}</Badge> : null}
        actions={
          <>
            <ClearModuleDataButton module="automation_execution" />
            <div className="inline-flex rounded-lg border border-border bg-surface p-0.5 text-xs">
            <button
              type="button"
              disabled={isRunActive}
              onClick={() => setPlatform('android')}
              className={cn(
                'rounded-md px-3 py-1.5 font-semibold transition',
                platform === 'android' ? 'bg-navy-900 text-white dark:bg-accent' : 'text-muted hover:text-navy-950',
              )}
            >
              Android
            </button>
            <button
              type="button"
              disabled={isRunActive}
              onClick={() => setPlatform('ios')}
              className={cn(
                'rounded-md px-3 py-1.5 font-semibold transition',
                platform === 'ios' ? 'bg-navy-900 text-white dark:bg-accent' : 'text-muted hover:text-navy-950',
              )}
            >
              iOS
            </button>
          </div>
          </>
        }
      />

      {error && <AlertBanner tone="error" message={error} />}
      {message && <AlertBanner tone="info" message={message} />}

      {/* Connectivity KPI Cards */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <KpiCard
          label="ADB Bridge"
          value={connectivity ? (adbOk ? 'Available' : 'Missing') : '…'}
          hint={String((connectivity?.adb as { detail?: string } | undefined)?.detail || 'Read-only ADB probe')}
          tone={adbOk ? 'pass' : 'fail'}
          icon={<Terminal className="h-4 w-4" />}
        />
        <KpiCard
          label="Appium Server"
          value={connectivity ? (appiumOk ? 'Reachable' : 'Offline') : '…'}
          hint={driverSummary}
          tone={appiumOk ? 'pass' : 'blocked'}
          icon={<Wifi className="h-4 w-4" />}
        />
        <KpiCard
          label="Physical Devices"
          value={`${connectedCount}/${totalDeviceCount}`}
          hint={execModeSummary}
          tone={connectedCount > 0 ? 'pass' : 'default'}
          icon={<Smartphone className="h-4 w-4" />}
        />
        <KpiCard
          label="Execution Mode / Workers"
          value={workersTotal > 0 ? `${workersOnline}/${workersTotal}` : 'Local USB'}
          hint={workersLabel}
          tone={connectedCount > 0 || workersOnline > 0 ? 'pass' : 'default'}
          icon={<Cpu className="h-4 w-4" />}
        />
      </div>

      {/* Physical Device Cards + Run Config */}
      <div className="grid xl:grid-cols-12 gap-4">
        <SectionCard
          className="xl:col-span-8"
          title="Execution Configuration & Controls"
          subtitle="Select target build, device, and test cases. Run Preflight before starting a physical device run."
          actions={
            <Button size="sm" variant="secondary" onClick={refreshDevices} disabled={isRunActive}>
              <RefreshCw className="h-3.5 w-3.5" />
              Refresh Devices
            </Button>
          }
        >
          <div className="space-y-4">
            <div className="grid md:grid-cols-2 gap-3">
              <div className="space-y-1">
                <label className="text-xs font-semibold text-muted">Appium Server URL</label>
                <Input value={appiumUrl} onChange={(e) => setAppiumUrl(e.target.value)} disabled={isRunActive} />
              </div>
              <div className="space-y-1">
                <label className="text-xs font-semibold text-muted">Target Device</label>
                <select
                  className="h-9 w-full rounded-lg border border-border bg-surface px-3 text-sm disabled:opacity-50"
                  value={deviceUdid}
                  onChange={(e) => setDeviceUdid(e.target.value)}
                  disabled={isRunActive}
                >
                  <option value="">Auto-detect (prefer physical with app)</option>
                  {devices.map((d) => {
                    const appLabel = d.app_installed === true ? 'app ✓' : d.app_installed === false ? 'app ✗' : 'app ?'
                    const kind = String(d.udid).startsWith('emulator-') ? 'emulator' : 'device'
                    return (
                      <option key={d.udid} value={d.udid}>
                        {d.name || d.udid} · {kind} · {d.status} · {appLabel}
                      </option>
                    )
                  })}
                </select>
                {deviceUdid && devices.some((d) => d.udid === deviceUdid && d.app_installed === false) && (
                  <p className="text-[11px] text-blocked">
                    Selected device does not have {appPackage} installed yet. Upload an APK below or pick a device marked app ✓.
                  </p>
                )}
              </div>

              {platform === 'android' ? (
                <>
                  <div className="space-y-1">
                    <label className="text-xs font-semibold text-muted">Android App Package</label>
                    <Input value={appPackage} onChange={(e) => setAppPackage(e.target.value)} disabled={isRunActive} />
                  </div>
                  <div className="space-y-1">
                    <label className="text-xs font-semibold text-muted">Launch Activity</label>
                    <Input value={appActivity} onChange={(e) => setAppActivity(e.target.value)} disabled={isRunActive} />
                  </div>
                </>
              ) : (
                <div className="md:col-span-2 space-y-1">
                  <label className="text-xs font-semibold text-muted">iOS Bundle ID</label>
                  <Input value={bundleId} onChange={(e) => setBundleId(e.target.value)} disabled={isRunActive} />
                </div>
              )}

              <div className="space-y-1">
                <label className="text-xs font-semibold text-muted">APK / IPA Build (optional)</label>
                <div className="flex gap-2">
                  <select
                    className="h-9 flex-1 rounded-lg border border-border bg-surface px-3 text-sm disabled:opacity-50"
                    value={appPath}
                    onChange={(e) => setAppPath(e.target.value)}
                    disabled={isRunActive}
                  >
                    <option value="">Use already installed app</option>
                    {apps.map((a) => (
                      <option key={a.path} value={a.path}>
                        {a.name}
                      </option>
                    ))}
                  </select>
                  <label className="inline-flex items-center">
                    <input
                      type="file"
                      accept=".apk,.ipa,.zip"
                      className="hidden"
                      onChange={(e) => onUploadApk(e.target.files?.[0])}
                    />
                    <span className="inline-flex h-9 cursor-pointer items-center gap-1.5 rounded-lg border border-border bg-surface px-3 text-xs font-semibold hover:bg-slate-50 dark:hover:bg-slate-800">
                      <Upload className="h-3.5 w-3.5" />
                      Upload
                    </span>
                  </label>
                </div>
              </div>

              <div className="space-y-1">
                <label className="text-xs font-semibold text-muted">Module Filter (optional)</label>
                <Input
                  value={module}
                  onChange={(e) => setModule(e.target.value)}
                  placeholder="02 Onboarding"
                  disabled={isRunActive}
                />
              </div>

              <div className="md:col-span-2 grid md:grid-cols-2 gap-3">
                <div className="space-y-1">
                  <label className="text-xs font-semibold text-muted">Clean-State Reset Strategy</label>
                  <select
                    aria-label="Clean-state reset strategy"
                    className="h-9 w-full rounded-lg border border-border bg-surface px-3 text-sm disabled:opacity-50"
                    value={resetStrategy}
                    onChange={(e) => setResetStrategy(e.target.value as any)}
                    disabled={isRunActive}
                  >
                    <option value="clean_run_start">Clean State at Run Start — Default</option>
                    <option value="clean_per_journey">Clean State per Independent Journey</option>
                    <option value="preserve_state">Preserve App State — Explicit QA Authorization</option>
                  </select>
                  {resetStrategy === 'preserve_state' && (
                    <label className="inline-flex items-center gap-1.5 text-[11px] text-blocked pt-1">
                      <input
                        type="checkbox"
                        checked={preserveAuthorized}
                        onChange={(e) => setPreserveAuthorized(e.target.checked)}
                      />
                      I explicitly authorize preserving existing app state for this run
                    </label>
                  )}
                </div>
                <div className="space-y-1">
                  <label className="text-xs font-semibold text-muted">Case IDs (optional comma-separated)</label>
                  <Input
                    value={caseIds}
                    onChange={(e) => setCaseIds(e.target.value)}
                    placeholder="Leave blank to plan all project cases"
                    disabled={isRunActive}
                  />
                </div>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2 pt-3 border-t border-border/70">
              <Button variant="secondary" onClick={previewExecutionPlan} disabled={isRunActive || planBusy}>
                {planBusy ? 'Building Plan…' : 'Preview Execution Plan'}
              </Button>
              <Button variant="secondary" onClick={runPreflight} disabled={isRunActive}>
                <ShieldCheck className="h-4 w-4" />
                Run Preflight Checks
              </Button>
              <Button variant="accent" onClick={start} disabled={isRunActive || starting}>
                <Play className="h-4 w-4" />
                {isRunActive ? 'Execution Running…' : starting ? 'Starting…' : 'Start Execution'}
              </Button>
              <Button variant="secondary" onClick={startAdapterRun} disabled={isRunActive || starting}>
                Run Generated Scripts (Adapter)
              </Button>
              {runId && !isRunActive && (
                <Button variant="secondary" onClick={retryFailed} disabled={starting}>
                  <RotateCcw className="h-4 w-4" />
                  Retry Failed / Blocked
                </Button>
              )}
              {runId && (
                <Button variant="danger" onClick={cancel} disabled={!isRunActive || cancelling}>
                  <Square className="h-3.5 w-3.5" />
                  {cancelling ? 'Stopping…' : 'Stop Run'}
                </Button>
              )}
            </div>
          </div>
        </SectionCard>

        <SectionCard
          className="xl:col-span-4"
          title={`Detected Devices (${devices.length})`}
          subtitle="Click a device card to select it as target"
        >
          {devices.length === 0 ? (
            <EmptyState
              icon={<Smartphone className="h-7 w-7" />}
              title="No devices connected"
              description="Connect a physical Android device via USB debugging or configure an iOS Appium host, then click Refresh Devices."
            />
          ) : (
            <div className="space-y-2.5">
              {devices.map((d) => {
                const isSelected = d.udid === deviceUdid
                return (
                  <button
                    key={d.udid}
                    type="button"
                    disabled={isRunActive}
                    onClick={() => setDeviceUdid(d.udid)}
                    className={cn(
                      'w-full rounded-xl border p-3.5 text-left transition space-y-1.5',
                      isSelected
                        ? 'border-accent bg-blue-50/50 dark:bg-blue-950/20 ring-1 ring-accent/30'
                        : 'border-border bg-surface hover:border-slate-300 dark:hover:border-slate-700',
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-sm truncate">{d.name || d.udid}</span>
                      <Badge className={statusBadge(d.status)}>{d.status}</Badge>
                    </div>
                    <div className="text-xs font-mono text-muted">{d.udid}</div>
                    <div className="flex items-center justify-between text-[11px] text-muted pt-1">
                      <span>OS {d.os_version || 'n/a'}</span>
                      <span className={d.app_installed === true ? 'text-pass font-semibold' : 'text-muted'}>
                        App installed: {d.app_installed === true ? 'Yes' : d.app_installed === false ? 'No' : 'Unknown'}
                      </span>
                    </div>
                  </button>
                )
              })}
            </div>
          )}
        </SectionCard>
      </div>

      {/* Navigation-Driven Execution Plan Preview */}
      {execPlan && (
        <SectionCard
          title={`Navigation-Driven Execution Plan (${execPlan.plan_id})`}
          subtitle={`Reset strategy: ${execPlan.reset_strategy} · ${execPlan.summary?.journey_count ?? 0} journey(s) · ${execPlan.summary?.executable_ready_cases ?? 0} ready / ${execPlan.summary?.blocked_cases ?? 0} blocked`}
          actions={
            <Button size="sm" variant="ghost" onClick={() => setExecPlan(null)}>
              <X className="h-4 w-4" />
            </Button>
          }
        >
          <div className="space-y-3 text-xs">
            <div className="flex flex-wrap gap-2">
              {Object.entries(execPlan.summary?.by_classification || {}).map(([cls, count]) => (
                <Badge key={cls} className="bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-200">
                  {cls}: {String(count)}
                </Badge>
              ))}
            </div>
            <div className="grid md:grid-cols-2 gap-3">
              {(execPlan.journeys || []).map((j: any) => (
                <div key={j.journey_id} className="rounded-xl border border-border bg-slate-50/70 dark:bg-slate-900/40 p-3 space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-navy-950 dark:text-white">
                      {j.journey_id} · {j.name}
                    </span>
                    <Badge className="bg-blue-50 text-blue-700 dark:bg-blue-950/50 dark:text-blue-200">
                      {j.requires_clean_state ? 'Clean State Start' : 'Continue State'}
                    </Badge>
                  </div>
                  <div className="space-y-1">
                    {(j.steps || []).map((step: any, idx: number) => (
                      <div key={`${j.journey_id}-${step.screen_id}-${idx}`} className="flex items-center justify-between gap-2 rounded bg-surface border border-border/70 px-2.5 py-1.5">
                        <span className="font-medium truncate">
                          {idx + 1}. {step.screen_name}
                          {step.is_transient_splash ? ' (Splash)' : ''}
                        </span>
                        <span className="text-muted shrink-0 tabular-nums">
                          {step.ready_cases}/{step.total_cases} ready
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </SectionCard>
      )}

      {/* Preflight Panel */}
      {preflight && (
        <SectionCard
          title={
            <span className="inline-flex items-center gap-2">
              Preflight Results
              <Badge className={statusBadge(preflight.ok ? 'passed' : 'failed')}>
                {preflight.ok ? 'All Checks Passed' : 'Attention Required'}
              </Badge>
            </span>
          }
          subtitle="Non-destructive environment & device readiness verification"
        >
          <div className="grid md:grid-cols-2 lg:grid-cols-3 gap-2.5">
            {preflight.checks.map((c: any) => (
              <div
                key={c.name}
                className={cn(
                  'rounded-lg border p-3 text-xs space-y-1',
                  c.ok
                    ? 'border-emerald-200 bg-emerald-50/40 dark:border-emerald-900/50 dark:bg-emerald-950/20'
                    : 'border-red-200 bg-red-50/40 dark:border-red-900/50 dark:bg-red-950/20',
                )}
              >
                <div className="font-semibold flex items-center gap-1.5">
                  {c.ok ? (
                    <CheckCircle2 className="h-3.5 w-3.5 text-pass shrink-0" />
                  ) : (
                    <XCircle className="h-3.5 w-3.5 text-fail shrink-0" />
                  )}
                  <span>{c.name}</span>
                </div>
                <div className="text-muted">{c.detail}</div>
                {!c.ok && c.remediation && <div className="text-blocked font-medium pt-0.5">{c.remediation}</div>}
              </div>
            ))}
          </div>
        </SectionCard>
      )}

      {/* Live Progress & Case Results */}
      <div className="grid lg:grid-cols-2 gap-4">
        <SectionCard
          title="Live Execution Console"
          subtitle={
            detail?.execution
              ? `Run ${detail.execution.run_id} · Passed ${detail.execution.passed} · Failed ${detail.execution.failed} · Blocked ${detail.execution.blocked}`
              : 'Logs stream in real time over WebSocket once execution starts'
          }
        >
          <div className="space-y-3">
            {detail?.execution && (
              <ProgressBar
                pct={progressPct}
                tone={detail.execution.failed > 0 ? 'fail' : 'pass'}
                label={`Executed ${progressCurrent} of ${progressTotal} case(s)`}
              />
            )}
            <pre className="h-72 overflow-auto rounded-xl bg-slate-950 text-slate-100 p-3.5 font-mono text-xs leading-relaxed">
              {logs.join('\n') || 'Waiting for execution logs…'}
            </pre>
          </div>
        </SectionCard>

        <SectionCard
          title={`Live Case Results (${(detail?.results || []).length})`}
          subtitle="Click Fail logs on any failed or blocked case to view screenshots and stack traces"
          bodyClassName="p-0"
        >
          <div className="overflow-x-auto max-h-88">
            <table className="w-full text-sm">
              <thead className="bg-slate-50/80 dark:bg-slate-900/50 border-b border-border sticky top-0">
                <tr className="text-left text-xs uppercase tracking-wide text-muted">
                  <th className="py-2.5 px-4">Case ID</th>
                  <th className="py-2.5 px-3">Status</th>
                  <th className="py-2.5 px-3">Message</th>
                  <th className="py-2.5 px-4 text-right">Artifacts</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/70">
                {(detail?.results || []).map((r: any) => (
                  <tr key={r.id}>
                    <td className="py-2.5 px-4 font-mono text-xs font-semibold">{r.case_id}</td>
                    <td className="py-2.5 px-3">
                      <Badge className={statusBadge(r.status)}>{r.status}</Badge>
                    </td>
                    <td className="py-2.5 px-3 text-xs text-muted max-w-xs truncate">{r.message || '—'}</td>
                    <td className="py-2.5 px-4 text-right">
                      {(r.status === 'failed' || r.status === 'blocked' || r.status === 'error') && (
                        <Button
                          size="sm"
                          variant="secondary"
                          disabled={artifactLoading}
                          onClick={() => openFailLogs(r.case_id)}
                        >
                          Fail logs
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
                {(detail?.results || []).length === 0 && (
                  <tr>
                    <td colSpan={4} className="py-10 px-4 text-center text-xs text-muted">
                      Case outcomes will populate here during execution.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </SectionCard>
      </div>

      {/* Failure Artifacts Modal */}
      {artifactModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-navy-950/50 backdrop-blur-xs p-4"
          onClick={() => setArtifactModal(null)}
        >
          <div
            className="max-h-[88vh] w-full max-w-3xl overflow-y-auto rounded-2xl border border-border bg-surface p-6 shadow-xl space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <div className="font-display text-lg font-bold">{artifactModal.case_id} Failure Evidence</div>
                <div className="text-xs text-muted">
                  Run {artifactModal.run_id} · {artifactModal.status || 'n/a'} · {artifactModal.failure_kind || '—'}
                </div>
              </div>
              <Button size="icon" variant="ghost" onClick={() => setArtifactModal(null)}>
                <X className="h-4 w-4" />
              </Button>
            </div>
            <div className="text-xs whitespace-pre-wrap rounded-xl border border-border bg-slate-50 dark:bg-slate-900 p-3.5">
              {artifactModal.message || 'No error summary'}
            </div>
            {artifactModal.fail_log && (
              <pre className="max-h-56 overflow-auto rounded-xl bg-slate-950 text-slate-100 p-3.5 text-xs font-mono whitespace-pre-wrap">
                {artifactModal.fail_log}
              </pre>
            )}
            <div className="space-y-2">
              <div className="text-xs font-semibold uppercase tracking-wide text-muted">Screenshots &amp; Files</div>
              {(artifactModal.files || []).length === 0 ? (
                <div className="text-xs text-muted">No artifact files captured for this case.</div>
              ) : (
                (artifactModal.files || []).map((f: any) => {
                  const href = api.caseArtifactUrl(artifactModal.run_id, artifactModal.case_id, f.name)
                  const isPng = String(f.name).toLowerCase().endsWith('.png')
                  return (
                    <div key={f.name} className="rounded-xl border border-border p-3">
                      <a className="text-xs font-semibold text-accent underline" href={href} target="_blank" rel="noreferrer">
                        {f.name}
                      </a>
                      <span className="ml-2 text-[11px] text-muted">{f.size} bytes</span>
                      {isPng && (
                        <div className="mt-2">
                          <img src={href} alt={f.name} className="max-h-72 rounded-lg border border-border" />
                        </div>
                      )}
                    </div>
                  )
                })
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
