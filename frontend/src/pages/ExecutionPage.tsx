import { useEffect, useMemo, useState } from 'react'
import { api } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { statusBadge } from '@/lib/utils'
import { selectedCasesKey, useProject } from '@/lib/project'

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
  const [appPackage, setAppPackage] = useState(project?.app_package || 'com.caglobal.hp.sprocket')
  const [appActivity, setAppActivity] = useState('com.hp.impulse.sprocket.SplashScreen')
  const [bundleId, setBundleId] = useState(project?.bundle_id || '')
  const [appPath, setAppPath] = useState('')
  const [caseIds, setCaseIds] = useState('SENSE-UI-0003,SENSE-UI-0004,SENSE-UI-0005,SENSE-UI-0006')
  const [module, setModule] = useState('')
  const [preflight, setPreflight] = useState<any>(null)
  const [run, setRun] = useState<any>(null)
  const [detail, setDetail] = useState<any>(null)
  const [logs, setLogs] = useState<string[]>([])
  const [message, setMessage] = useState<string | null>(null)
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
    } catch (e: any) {
      setMessage(String(e.message || e))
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

    // Sticky selection is fine when the chosen device already has the app.
    if (currentRow.app_installed === true) return current

    // Upgrade away from an empty emulator when a physical phone with the app appears.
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
        app_package: platform === 'android' ? appPackage : undefined,
      })
      setConnectivity(snap)
    } catch {
      setConnectivity(null)
    }
  }

  const refreshDevices = async () => {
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
    refreshDevices().catch((e) => setMessage(String(e.message || e)))
    api.apps().then((r) => setApps(r.items)).catch(() => undefined)
    hydrateActiveRun()
  }, [platform, project?.id])

  useEffect(() => {
    // Re-probe install status when package changes (avoid stale "App installed: no").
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
      api.execution(run.run_id)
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
    const result = await api.preflight(body())
    setPreflight(result)
  }

  const start = async () => {
    if (isRunActive || starting) return
    setMessage(null)
    setLogs([])
    setStarting(true)
    try {
      const execution = (await api.startExecution(body())) as any
      setRun(execution)
      setDetail({ execution, results: [], progress: {} })
      setMessage(`Started ${execution.run_id}`)
    } catch (e: any) {
      setMessage(String(e.message || e))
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
      setDetail((prev: any) => (prev ? { ...prev, execution } : { execution, results: prev?.results || [], progress: prev?.progress || {} }))
      setMessage(`Cancel requested for ${runId}`)
    } catch (e: any) {
      setMessage(String(e.message || e))
    } finally {
      setCancelling(false)
    }
  }

  const appInstalledLabel = (value: boolean | null | undefined) => {
    if (value === true) return 'yes'
    if (value === false) return 'no'
    return 'unknown'
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap justify-between gap-3">
        <div>
          <h1 className="font-display text-xl font-bold">Automation Execution</h1>
          <p className="text-sm text-muted">
            Runs are recorded under <span className="font-semibold">{project?.name}</span> · separate Android / iOS runs with preflight, live logs and cancellation
          </p>
        </div>
        <div className="flex gap-2">
          <Button variant={platform === 'android' ? 'default' : 'secondary'} onClick={() => setPlatform('android')} disabled={isRunActive}>Run on Android</Button>
          <Button variant={platform === 'ios' ? 'default' : 'secondary'} onClick={() => setPlatform('ios')} disabled={isRunActive}>Run on iOS</Button>
        </div>
      </div>

      {message && <div className="rounded-lg border border-border bg-surface px-4 py-3 text-sm">{message}</div>}

      <div className="grid lg:grid-cols-3 gap-4">
        <div className="rounded-xl border border-border bg-surface p-4 space-y-3 lg:col-span-2">
          <div className="grid md:grid-cols-2 gap-3">
            <div>
              <label className="text-xs text-muted">Appium URL</label>
              <Input value={appiumUrl} onChange={(e) => setAppiumUrl(e.target.value)} disabled={isRunActive} />
            </div>
            <div>
              <label className="text-xs text-muted">Device UDID</label>
              <select
                className="h-10 w-full rounded-md border border-border bg-surface px-3 text-sm disabled:opacity-50"
                value={deviceUdid}
                onChange={(e) => setDeviceUdid(e.target.value)}
                disabled={isRunActive}
              >
                <option value="">Auto-detect (prefer physical with app)</option>
                {devices.map((d) => {
                  const appLabel =
                    d.app_installed === true ? 'app ✓' : d.app_installed === false ? 'app ✗' : 'app ?'
                  const kind = String(d.udid).startsWith('emulator-') ? 'emulator' : 'device'
                  return (
                    <option key={d.udid} value={d.udid}>
                      {d.name || d.udid} · {kind} · {d.status} · {appLabel}
                    </option>
                  )
                })}
              </select>
              {deviceUdid && devices.some((d) => d.udid === deviceUdid && d.app_installed === false) && (
                <p className="mt-1 text-xs text-blocked">
                  Selected device does not have {appPackage}. Prefer a physical UDID marked app ✓, or use Auto-detect.
                </p>
              )}
            </div>
            {platform === 'android' ? (
              <>
                <div>
                  <label className="text-xs text-muted">App package</label>
                  <Input value={appPackage} onChange={(e) => setAppPackage(e.target.value)} disabled={isRunActive} />
                </div>
                <div>
                  <label className="text-xs text-muted">App activity</label>
                  <Input value={appActivity} onChange={(e) => setAppActivity(e.target.value)} disabled={isRunActive} />
                </div>
              </>
            ) : (
              <div>
                <label className="text-xs text-muted">Bundle ID</label>
                <Input value={bundleId} onChange={(e) => setBundleId(e.target.value)} disabled={isRunActive} />
              </div>
            )}
            <div>
              <label className="text-xs text-muted">APK/IPA path (optional)</label>
              <select
                className="h-10 w-full rounded-md border border-border bg-surface px-3 text-sm disabled:opacity-50"
                value={appPath}
                onChange={(e) => setAppPath(e.target.value)}
                disabled={isRunActive}
              >
                <option value="">Use installed app</option>
                {apps.map((a) => <option key={a.path} value={a.path}>{a.name}</option>)}
              </select>
            </div>
            <div>
              <label className="text-xs text-muted">Module (optional)</label>
              <Input value={module} onChange={(e) => setModule(e.target.value)} placeholder="02 Onboarding" disabled={isRunActive} />
            </div>
          </div>
          <div>
            <label className="text-xs text-muted">Case IDs (comma-separated)</label>
            <Input value={caseIds} onChange={(e) => setCaseIds(e.target.value)} disabled={isRunActive} />
            <p className="text-xs text-muted mt-1">
              Or pick rows on <span className="font-medium">Test Cases</span> and click <span className="font-medium">Use selection</span>, then open this page (IDs load from your last saved selection for {project?.name || 'this project'}).
            </p>
          </div>
          <div className="flex flex-wrap gap-2 items-center">
            <Button variant="secondary" onClick={refreshDevices} disabled={isRunActive}>Refresh Devices</Button>
            <Button variant="secondary" onClick={runPreflight} disabled={isRunActive}>Preflight Checks</Button>
            <Button onClick={start} disabled={isRunActive || starting}>
              {isRunActive ? 'Running…' : starting ? 'Starting…' : 'Start Execution'}
            </Button>
            {runId && (
              <Button variant="danger" onClick={cancel} disabled={!isRunActive || cancelling}>
                {cancelling ? 'Cancelling…' : 'Cancel'}
              </Button>
            )}
            {runId && (
              <Badge className={statusBadge(runStatus || 'queued')}>{runStatus || 'queued'}</Badge>
            )}
          </div>
        </div>

        <div className="rounded-xl border border-border bg-surface p-4 space-y-3">
          <div className="font-semibold">Device connectivity</div>
          <p className="text-xs text-muted">
            Read-only snapshot (ADB + Appium /status). No Appium sessions. After USB reconnect, use Refresh
            Devices.
          </p>
          {connectivity ? (
            <div className="space-y-2 text-sm">
              <div>
                ADB:{' '}
                <Badge className={statusBadge((connectivity.adb as { available?: boolean })?.available ? 'connected' : 'failed')}>
                  {(connectivity.adb as { available?: boolean })?.available ? 'available' : 'missing'}
                </Badge>
                <span className="ml-2 text-xs text-muted">{String((connectivity.adb as { detail?: string })?.detail || '')}</span>
              </div>
              <div>
                Appium (Android):{' '}
                <Badge
                  className={statusBadge(
                    (connectivity.appium as { android?: { reachable?: boolean } })?.android?.reachable
                      ? 'connected'
                      : 'failed',
                  )}
                >
                  {(connectivity.appium as { android?: { reachable?: boolean } })?.android?.reachable
                    ? 'reachable'
                    : 'unreachable'}
                </Badge>
                <span className="ml-2 text-xs text-muted">
                  {String((connectivity.appium as { android?: { detail?: string } })?.android?.detail || '')}
                </span>
              </div>
              <div className="text-xs">
                iOS:{' '}
                {(connectivity.ios as { host_ready?: boolean })?.host_ready ? (
                  <span className="text-pass font-medium">host_ready</span>
                ) : (
                  <span className="text-muted font-medium">not available on this host</span>
                )}
                <span className="text-muted"> — {String((connectivity.ios as { message?: string })?.message || '')}</span>
              </div>
              <div className="text-xs text-muted">
                Workers: {String((connectivity.workers as { online?: number })?.online ?? 0)} online /{' '}
                {String((connectivity.workers as { total?: number })?.total ?? 0)} registered
                {((connectivity.workers as { reservations?: unknown[] })?.reservations?.length ?? 0) > 0
                  ? ` · ${(connectivity.workers as { reservations?: unknown[] }).reservations?.length} reservation(s)`
                  : ''}
              </div>
            </div>
          ) : (
            <div className="text-sm text-muted">Loading connectivity…</div>
          )}
        </div>

        <div className="rounded-xl border border-border bg-surface p-4 space-y-3">
          <div className="font-semibold">Devices</div>
          {devices.length === 0 && <div className="text-sm text-muted">No devices detected.</div>}
          {devices.map((d) => (
            <div key={d.udid} className="rounded-lg border border-border p-3">
              <div className="font-medium text-sm">{d.name || d.udid}</div>
              <div className="text-xs text-muted">{d.udid}</div>
              <div className="text-xs text-muted">OS {d.os_version || 'n/a'}</div>
              <div className="mt-1"><Badge className={statusBadge(d.status)}>{d.status}</Badge></div>
              <div className="text-xs mt-1">App installed: {appInstalledLabel(d.app_installed)}</div>
            </div>
          ))}
        </div>
      </div>

      {preflight && (
        <div className="rounded-xl border border-border bg-surface p-4">
          <div className="font-semibold mb-2">Preflight {preflight.ok ? 'passed' : 'failed'}</div>
          <div className="grid md:grid-cols-2 gap-2">
            {preflight.checks.map((c: any) => (
              <div key={c.name} className="rounded-lg border border-border px-3 py-2 text-sm">
                <div className="font-medium">{c.ok ? '✓' : '✗'} {c.name}</div>
                <div className="text-xs text-muted">{c.detail}</div>
                {!c.ok && c.remediation && <div className="text-xs text-blocked mt-1">{c.remediation}</div>}
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="grid lg:grid-cols-2 gap-4">
        <div className="rounded-xl border border-border bg-surface p-4">
          <div className="font-semibold mb-2">Live progress</div>
          {!detail?.execution && (
            <p className="text-xs text-muted mb-2">Logs and per-case results stay empty until you click Start Execution (Preflight alone does not run tests).</p>
          )}
          {detail?.execution && (
            <div className="text-sm mb-3">
              {detail.execution.run_id} · <Badge className={statusBadge(detail.execution.status)}>{detail.execution.status}</Badge>
              {' '}· {detail.execution.passed}/{detail.execution.failed}/{detail.execution.blocked} · {detail.progress?.current || 0}/{detail.execution.total}
            </div>
          )}
          <pre className="h-72 overflow-auto text-xs bg-slate-50 dark:bg-slate-950 rounded-lg p-3">{logs.join('\n') || 'Waiting for logs…'}</pre>
        </div>
        <div className="rounded-xl border border-border bg-surface p-4 overflow-auto">
          <div className="font-semibold mb-2">Case results</div>
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-muted border-b border-border">
                <th className="py-2">Case</th>
                <th>Status</th>
                <th>Message</th>
                <th>Logs</th>
              </tr>
            </thead>
            <tbody>
              {(detail?.results || []).map((r: any) => (
                <tr key={r.id} className="border-b border-border/70">
                  <td className="py-2 font-medium">{r.case_id}</td>
                  <td><Badge className={statusBadge(r.status)}>{r.status}</Badge></td>
                  <td className="text-xs text-muted max-w-xs truncate">{r.message}</td>
                  <td>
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
            </tbody>
          </table>
        </div>
      </div>

      {artifactModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={() => setArtifactModal(null)}>
          <div
            className="max-h-[85vh] w-full max-w-3xl overflow-auto rounded-xl border border-border bg-surface p-4 shadow-xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="mb-3 flex items-start justify-between gap-3">
              <div>
                <div className="font-display text-lg font-bold">{artifactModal.case_id} fail logs</div>
                <div className="text-xs text-muted">
                  {artifactModal.run_id} · {artifactModal.status || 'n/a'} · {artifactModal.failure_kind || '—'}
                </div>
              </div>
              <Button size="sm" variant="secondary" onClick={() => setArtifactModal(null)}>Close</Button>
            </div>
            <div className="mb-3 text-sm whitespace-pre-wrap rounded-lg border border-border bg-slate-50 dark:bg-slate-950 p-3">
              {artifactModal.message || 'No message'}
            </div>
            {artifactModal.fail_log && (
              <pre className="mb-3 max-h-56 overflow-auto rounded-lg bg-slate-50 dark:bg-slate-950 p-3 text-xs whitespace-pre-wrap">
                {artifactModal.fail_log}
              </pre>
            )}
            <div className="space-y-2">
              <div className="text-sm font-semibold">Artifacts</div>
              {(artifactModal.files || []).length === 0 && (
                <div className="text-xs text-muted">No artifact files under data/artifacts for this case yet.</div>
              )}
              {(artifactModal.files || []).map((f: any) => {
                const rid = artifactModal.run_id
                const href = api.caseArtifactUrl(rid, artifactModal.case_id, f.name)
                const isPng = String(f.name).toLowerCase().endsWith('.png')
                return (
                  <div key={f.name} className="rounded-lg border border-border p-3">
                    <a className="text-sm font-medium underline" href={href} target="_blank" rel="noreferrer">
                      {f.name}
                    </a>
                    <span className="ml-2 text-xs text-muted">{f.size} bytes</span>
                    {isPng && (
                      <div className="mt-2">
                        <img src={href} alt={f.name} className="max-h-72 rounded border border-border" />
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
